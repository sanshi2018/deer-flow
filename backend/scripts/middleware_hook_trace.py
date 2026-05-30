"""
Hook trace demo — 完整覆盖 AgentMiddleware 6 个钩子.

观察要点:
1. before_agent 只跑 1 次,after_agent 只跑 1 次,无论 ReAct 循环几轮
2. before_model / wrap_model_call / after_model 每轮 tool_call 循环都跑
3. wrap_tool_call 是逐 tool 拦截,可 short-circuit
4. 多个中间件的同种钩子按"列表顺序"执行 before_*,按"反序"执行 after_*
"""

import os
from typing import Any, Callable
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.types import Command


# ====== 1. 准备 2 个工具 ======
@tool
def fake_search(query: str) -> str:
    """Search the web."""
    return f"[result for '{query}': 42]"


@tool
def ask_user(question: str) -> str:
    """Ask the user a question to clarify."""
    return f"asked: {question}"   # 我们要拦它,这里返回值永远不会被使用


# ====== 2. 写一个能打印 5 个钩子的中间件 ======
class HookTracer(AgentMiddleware):
    """打印每个钩子的触发次数和调用位置."""
    def __init__(self, tag: str):
        self.tag = tag
        self.counters = {h: 0 for h in
                         ["before_agent", "before_model", "wrap_model_call",
                          "after_model", "after_agent", "wrap_tool_call"]}

    @property
    def name(self) -> str:
        return f"HookTracer[{self.tag}]"

    def before_agent(self, state, runtime):
        self.counters["before_agent"] += 1
        print(f"  📍 [{self.tag}] before_agent  (#{self.counters['before_agent']})")
        return None

    def before_model(self, state, runtime):
        self.counters["before_model"] += 1
        print(f"  📍 [{self.tag}] before_model  (#{self.counters['before_model']}, "
              f"messages={len(state['messages'])})")
        return None

    def wrap_model_call(self, request: ModelRequest,
                        handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
        self.counters["wrap_model_call"] += 1
        print(f"  🧅 [{self.tag}] wrap_model_call ENTER (#{self.counters['wrap_model_call']})")
        print(f"[{self.tag}] Call 🤖 STAR")
        result = handler(request)        # ← 千万别忘了调 handler!
        print(f"[{self.tag}] Call 🤖  END")
        print(f"  🧅 [{self.tag}] wrap_model_call EXIT")
        return result

    def after_model(self, state, runtime):
        self.counters["after_model"] += 1
        last = state["messages"][-1]
        has_tools = bool(getattr(last, "tool_calls", None))
        print(f"  📍 [{self.tag}] after_model   (#{self.counters['after_model']}, "
              f"last_has_tool_calls={has_tools})")
        return None

    def after_agent(self, state, runtime):
        self.counters["after_agent"] += 1
        print(f"  📍 [{self.tag}] after_agent   (#{self.counters['after_agent']})")
        return None

    def wrap_tool_call(self, request: ToolCallRequest,
                       handler: Callable[[ToolCallRequest], ToolMessage | Command]
                       ) -> ToolMessage | Command:
        self.counters["wrap_tool_call"] += 1
        name = request.tool_call.get("name")
        print(f"  🛠 [{self.tag}] wrap_tool_call (#{self.counters['wrap_tool_call']}, "
              f"tool='{name}')")
        # ✨ 演示 Command short-circuit:拦截 ask_user 工具,直接结束 agent
        if name == "ask_user":
            print(f"  🛑 [{self.tag}] SHORT-CIRCUIT: ask_user → Command(goto=END)")
            return Command(
                goto="__end__",
                update={"messages": [ToolMessage(
                    content="[Clarification needed — agent stopped]",
                    tool_call_id=request.tool_call["id"],
                )]},
            )
        return handler(request)


# ====== 3. 创建 agent,挂两个 tracer 看顺序 ======
from langchain_openai import ChatOpenAI

model = ChatOpenAI(
    model=os.getenv("MODEL", "gpt-4o-mini"),
    api_key="",
    openai_api_base='https://openrouter.ai/api/v1',
)


tracer1 = HookTracer("M1")
tracer2 = HookTracer("M2")

agent = create_agent(
    model=model,
    tools=[fake_search, ask_user],
    middleware=[tracer1, tracer2],
    system_prompt="You are a helpful assistant. Use tools when needed.",
)


# ====== 4. 跑两个 case 对比 ======
print("\n========== CASE 1: 触发普通工具 (fake_search) ==========")
result = agent.invoke({
    "messages": [{"role": "user", "content": "Search for the meaning of life. Just return the search result."}]
})
print(f"\n✅ 最终回复:{result['messages'][-1].content[:80]}...")

print("\n========== CASE 2: 触发 ask_user → Command short-circuit ==========")
result = agent.invoke({
    "messages": [{"role": "user", "content": "I want to book a flight. Use ask_user to ask me where I'm going."}]
})
print(f"\n✅ 最终消息:{result['messages'][-1].content[:80]}...")

print("\n========== 钩子计数总览 ==========")
for t in [tracer1, tracer2]:
    print(f"  {t.name}: {t.counters}")