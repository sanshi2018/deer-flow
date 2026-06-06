"""Middleware to fix dangling tool calls in message history.

悬挂的工具调用（Dangling tool call）是指当 AIMessage 中包含了 tool_calls（工具调用），
但历史记录中却没有与之对应的 ToolMessages 的情况（例如，由于用户中断或请求取消而导致）。
这会导致消息格式不完整，从而引发大语言模型（LLM）报错。

该中间件会拦截模型调用，通过在发出工具调用的 AIMessage 之后立即插入带有错误标识的合成
 ToolMessages，来检测并修补此类缺失，从而确保正确的消息顺序。

注意： 此处使用的是 wrap_model_call 而不是 before_model。
这是为了确保修补程序能插入到正确的位置（紧跟在每个悬挂的 AIMessage 之后），
而不是像 before_model 加上 add_messages 减速器（reducer）那样，只是被追加到消息列表的末尾。
https://gemini.google.com/app/7ccebb1252793043
"""

import json
import logging
from collections.abc import Awaitable, Callable
from typing import override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest, ModelResponse
from langchain_core.messages import ToolMessage

logger = logging.getLogger(__name__)


class DanglingToolCallMiddleware(AgentMiddleware[AgentState]):
    """Inserts placeholder ToolMessages for dangling tool calls before model invocation.

    Scans the message history for AIMessages whose tool_calls lack corresponding
    ToolMessages, and injects synthetic error responses immediately after the
    offending AIMessage so the LLM receives a well-formed conversation.
    """

    @staticmethod
    def _message_tool_calls(msg) -> list[dict]:
        """从结构化字段或原生的提供商负载（payloads）中返回规范化后的工具调用。

        LangChain 会将格式错误的提供商函数调用存储在 invalid_tool_calls 中。
        虽然它们不会被执行，但提供商适配器可能仍会将足够多的调用 ID 或名称序列化回
        下一次请求中，而严格兼容 OpenAI 的验证器通常会期望有一个相匹配的 ToolMessage。
        请将它们视为“悬空调用（dangling calls）”，以便下一次模型请求能够保持正确的格式，
        并让模型看到一个可恢复的工具错误，而不是再次触发提供商的 400 错误。
        """
        normalized: list[dict] = []

        tool_calls = getattr(msg, "tool_calls", None) or []
        normalized.extend(list(tool_calls))

        raw_tool_calls = (getattr(msg, "additional_kwargs", None) or {}).get("tool_calls") or []
        if not tool_calls:
            for raw_tc in raw_tool_calls:
                if not isinstance(raw_tc, dict):
                    continue

                function = raw_tc.get("function")
                name = raw_tc.get("name")
                if not name and isinstance(function, dict):
                    name = function.get("name")

                args = raw_tc.get("args", {})
                if not args and isinstance(function, dict):
                    raw_args = function.get("arguments")
                    if isinstance(raw_args, str):
                        try:
                            parsed_args = json.loads(raw_args)
                        except (TypeError, ValueError, json.JSONDecodeError):
                            parsed_args = {}
                        args = parsed_args if isinstance(parsed_args, dict) else {}

                normalized.append(
                    {
                        "id": raw_tc.get("id"),
                        "name": name or "unknown",
                        "args": args if isinstance(args, dict) else {},
                    }
                )

        for invalid_tc in getattr(msg, "invalid_tool_calls", None) or []:
            if not isinstance(invalid_tc, dict):
                continue
            normalized.append(
                {
                    "id": invalid_tc.get("id"),
                    "name": invalid_tc.get("name") or "unknown",
                    "args": {},
                    "invalid": True,
                    "error": invalid_tc.get("error"),
                }
            )

        return normalized

    @staticmethod
    def _synthetic_tool_message_content(tool_call: dict) -> str:
        if tool_call.get("invalid"):
            error = tool_call.get("error")
            if isinstance(error, str) and error:
                return f"[Tool call could not be executed because its arguments were invalid: {error}]"
            return "[Tool call could not be executed because its arguments were invalid.]"
        return "[Tool call was interrupted and did not return a result.]"

    def _build_patched_messages(self, messages: list) -> list | None:
        """
        一个AIMsg 紧跟着他的ToolMsg
        返回将工具执行结果（tool results）紧跟在其对应工具调用（tool-call）AIMessage 之后进行分组的消息列表。

        此操作在供应商序列化（provider serialization）之前【供应商序列化。指把消息列表转换成特定大模型厂商（如 OpenAI、Anthropic）API 所要求的 JSON 格式的过程】
        规范化了模型绑定的因果顺序，同时保持原本就已经有效的对话记录（transcripts）不发生改变。
        """
        # 当前消息列表的toolMsg，id 2 Msg
        tool_messages_by_id: dict[str, ToolMessage] = {}
        for msg in messages:
            if isinstance(msg, ToolMessage):
                tool_messages_by_id.setdefault(msg.tool_call_id, msg)
        # ai消息需要调用的tool call ids
        tool_call_ids: set[str] = set()
        for msg in messages:
            if getattr(msg, "type", None) != "ai":
                continue
            for tc in self._message_tool_calls(msg):
                tc_id = tc.get("id")
                if tc_id:
                    tool_call_ids.add(tc_id)

        patched: list = []
        consumed_tool_msg_ids: set[str] = set()
        patch_count = 0
        # 这里达到：一个AIMsg 紧跟着他的ToolMsg
        for msg in messages:
            # 是工具消息 && 工具消息是 ai指定的toolCall
            # 防止 ToolMessage 被重复插入。
            if isinstance(msg, ToolMessage) and msg.tool_call_id in tool_call_ids:
                continue
            # 剩下的都是 ai msg or 多余的tool call
            patched.append(msg)
            if getattr(msg, "type", None) != "ai":
                continue

            # 只处理AI msg
            for tc in self._message_tool_calls(msg):
                tc_id = tc.get("id")
                if not tc_id or tc_id in consumed_tool_msg_ids:
                    continue

                existing_tool_msg = tool_messages_by_id.get(tc_id)
                if existing_tool_msg is not None:
                    patched.append(existing_tool_msg)
                    consumed_tool_msg_ids.add(tc_id)
                else:
                    patched.append(
                        ToolMessage(
                            content=self._synthetic_tool_message_content(tc),
                            tool_call_id=tc_id,
                            name=tc.get("name", "unknown"),
                            status="error",
                        )
                    )
                    consumed_tool_msg_ids.add(tc_id)
                    patch_count += 1

        if patched == messages:
            return None

        if patch_count:
            logger.warning(f"Injecting {patch_count} placeholder ToolMessage(s) for dangling tool calls")
        return patched

    @override
    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelCallResult:
        patched = self._build_patched_messages(request.messages)
        if patched is not None:
            request = request.override(messages=patched)
        return handler(request)

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelCallResult:
        patched = self._build_patched_messages(request.messages)
        if patched is not None:
            request = request.override(messages=patched)
        return await handler(request)
