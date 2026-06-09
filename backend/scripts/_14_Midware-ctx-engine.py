"""
上下文工程四件套实测.

跑法:  PYTHONPATH=backend uv run python scripts/context_engineering_demo.py

5 个场景:
1. DynamicContext frozen-snapshot — 验证 ID-swap 后 messages 字节序列
2. DynamicContext 跨日更新 — mock 日期前移验证
3. ViewImage 4 条件门 — 各条件单独失败时的行为
4. Title 触发条件 — 首轮 vs 第二轮的 _should_generate_title
5. Summarization skill rescue — 不真调 LLM,只跑 partition 算法
"""
import sys, os
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/packages/harness")
os.chdir(Path(__file__).resolve().parents[1])

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from deerflow.agents.middlewares.dynamic_context_middleware import (
    DynamicContextMiddleware, is_dynamic_context_reminder
)
from deerflow.agents.middlewares.view_image_middleware import ViewImageMiddleware
from deerflow.agents.middlewares.title_middleware import TitleMiddleware
from deerflow.config.app_config import get_app_config


class FakeRuntime:
    def __init__(self, ctx=None):
        self.context = ctx or {"thread_id": "demo-thread"}


# ============== CASE 1: DynamicContext frozen-snapshot ==============
print("\n" + "=" * 70)
print("CASE 1 · DynamicContext frozen-snapshot 验证")
print("=" * 70)

# 启用 memory injection
app_cfg = get_app_config()
dc = DynamicContextMiddleware(app_config=app_cfg)
state = {
    "messages": [HumanMessage(content="你好", id="msg-1")]
}
result = dc.before_agent(state, FakeRuntime())
print(f"  返回 messages 数:{len(result['messages'])}")
for i, m in enumerate(result["messages"]):
    is_reminder = is_dynamic_context_reminder(m)
    preview = m.content[:80] if isinstance(m.content, str) else str(m.content)[:80]
    print(f"    [{i}] id={m.id!r}  reminder={is_reminder}  content={preview!r}")
print("  ✅ 期望:")
print("    第 0 条 id='msg-1' (占用原 ID),是 reminder,含 <current_date>")
print("    第 1 条 id='msg-1__user' (派生 ID),是原始 '你好'")


# ============== CASE 2: DynamicContext 跨日 ==============
print("\n" + "=" * 70)
print("CASE 2 · DynamicContext 跨日更新")
print("=" * 70)

# 把昨天的 reminder 放进 messages
yesterday = datetime.now() - timedelta(days=1)
yesterday_str = yesterday.strftime("%Y-%m-%d, %A")
existing_reminder = HumanMessage(
    content=f"<system-reminder>\n<current_date>{yesterday_str}</current_date>\n</system-reminder>",
    id="msg-1",
    additional_kwargs={"hide_from_ui": True, "dynamic_context_reminder": True},
)
state = {
    "messages": [
        existing_reminder,
        HumanMessage(content="你好", id="msg-1__user"),
        AIMessage(content="你好,有什么可以帮你?", id="ai-1"),
        HumanMessage(content="还在吗?", id="msg-2"),
    ]
}
print(f"  模拟昨天注入的日期:{yesterday_str}")
result = dc.before_agent(state, FakeRuntime())
if result:
    print(f"  ✅ 触发跨日注入,新 messages 数:{len(result['messages'])}")
    for m in result["messages"]:
        if is_dynamic_context_reminder(m):
            print(f"    新 reminder content: {m.content[:120]!r}")
else:
    print(f"  ❌ 没触发 (可能是同日,如果你刚跑昨天的 demo)")


# ============== CASE 3: ViewImage 4 条件门 ==============
print("\n" + "=" * 70)
print("CASE 3 · ViewImage 4 条件门验证")
print("=" * 70)

vi = ViewImageMiddleware()

# 3a: 没消息 → False
state_a = {"messages": []}
print(f"  [3a 无消息] should_inject = {vi._should_inject_image_message(state_a)}  (期望 False)")

# 3b: 有 user 无 AI → False
state_b = {"messages": [HumanMessage(content="看一下图")]}
print(f"  [3b 无 AI] should_inject = {vi._should_inject_image_message(state_b)}  (期望 False)")

# 3c: AI 无 view_image tool → False
ai_no_vi = AIMessage(content="ok", tool_calls=[{"id": "c1", "name": "bash", "args": {"command": "ls"}}])
state_c = {"messages": [HumanMessage(content="跑下 ls"), ai_no_vi]}
print(f"  [3c AI 无 view_image] should_inject = {vi._should_inject_image_message(state_c)}  (期望 False)")

# 3d: AI 有 view_image 但 tool 未完成 → False
ai_vi = AIMessage(content="", tool_calls=[{"id": "c1", "name": "view_image", "args": {"image_path": "/img.png"}}])
state_d = {"messages": [HumanMessage(content="看图"), ai_vi]}
print(f"  [3d tool 未完成] should_inject = {vi._should_inject_image_message(state_d)}  (期望 False)")

# 3e: 全部满足 → True
tool_msg = ToolMessage(content="loaded", tool_call_id="c1", name="view_image")
state_e = {
    "messages": [HumanMessage(content="看图"), ai_vi, tool_msg],
    "viewed_images": {"/img.png": {"base64": "ZmFrZWJhc2U2NA==", "mime_type": "image/png"}},
}
print(f"  [3e 全满足] should_inject = {vi._should_inject_image_message(state_e)}  (期望 True)")

# 3f: 已注入过 → False
already = HumanMessage(content=[{"type": "text", "text": "Here are the images you've viewed:..."}])
state_f = {**state_e, "messages": [*state_e["messages"], already]}
print(f"  [3f 已注入] should_inject = {vi._should_inject_image_message(state_f)}  (期望 False)")


# ============== CASE 4: Title 触发条件 ==============
print("\n" + "=" * 70)
print("CASE 4 · Title 触发条件")
print("=" * 70)

tm = TitleMiddleware(app_config=app_cfg)

# 4a: 没消息 → False
state_a = {"messages": []}
print(f"  [4a 空 state] should_generate = {tm._should_generate_title(state_a)}  (期望 False)")

# 4b: 只有 user → False
state_b = {"messages": [HumanMessage(content="hi", id="m1")]}
print(f"  [4b 只 user] should_generate = {tm._should_generate_title(state_b)}  (期望 False)")

# 4c: 1 user + 1 ai + 无 title → True
state_c = {"messages": [
    HumanMessage(content="hi", id="m1"),
    AIMessage(content="hello", id="a1"),
]}
print(f"  [4c 首轮完整] should_generate = {tm._should_generate_title(state_c)}  (期望 True)")

# 4d: 1 user + 1 ai + 已有 title → False
state_d = {**state_c, "title": "Greeting"}
print(f"  [4d 已有 title] should_generate = {tm._should_generate_title(state_d)}  (期望 False)")

# 4e: 2 user + 2 ai → False (不是首轮)
state_e = {"messages": [
    HumanMessage(content="hi", id="m1"),
    AIMessage(content="hello", id="a1"),
    HumanMessage(content="how are you?", id="m2"),
    AIMessage(content="fine", id="a2"),
]}
print(f"  [4e 第二轮] should_generate = {tm._should_generate_title(state_e)}  (期望 False)")


# ============== CASE 5: Title fallback 截断 + <think> 剥离 ==============
print("\n" + "=" * 70)
print("CASE 5 · Title fallback 截断 + <think> 剥离")
print("=" * 70)

long_msg = "这是一段非常长的用户消息" * 10
print(f"  fallback 截断:'{tm._fallback_title(long_msg)}'")

thinking_response = "<think>用户想要 ... 让我考虑 ...</think>\n机器学习入门指南"
parsed = tm._parse_title(thinking_response)
print(f"  剥离 <think>: '{parsed}'")