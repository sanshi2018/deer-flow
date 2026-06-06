"""
错误恢复 4 道防线 + LoopDetection 双层算法实测.

跑法:  PYTHONPATH=backend uv run python scripts/error_recovery_walkthrough.py

5 个场景:
1. DanglingToolCall 修补 — AIMessage 有 tool_calls 但缺 ToolMessage
2. DanglingToolCall 重排 — ToolMessage 顺序错乱
3. LLMError 分类 — 验证 4 种错误分类的正则匹配
4. LoopDetection Layer 1 — 同 hash 触发警告→ hard stop
5. LoopDetection Layer 2 — 不同 args 同工具累计触发
"""
import sys, os
from pathlib import Path

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/packages/harness")
os.chdir(Path(__file__).resolve().parents[1])

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from deerflow.agents.middlewares.dangling_tool_call_middleware import DanglingToolCallMiddleware
from deerflow.agents.middlewares.llm_error_handling_middleware import LLMErrorHandlingMiddleware
from deerflow.agents.middlewares.loop_detection_middleware import LoopDetectionMiddleware, _hash_tool_calls
from deerflow.config.app_config import get_app_config


# ============== CASE 1: DanglingToolCall 修补 ==============
print("\n" + "=" * 70)
print("CASE 1 · DanglingToolCall 修补缺失 ToolMessage")
print("=" * 70)

dt = DanglingToolCallMiddleware()
messages = [
    HumanMessage(content="搜索一下"),
    AIMessage(content="", tool_calls=[
        {"id": "call-1", "name": "web_search", "args": {"query": "hello"}},
        {"id": "call-2", "name": "web_search", "args": {"query": "world"}},
    ]),
    # ⚠️ 故意只有 call-1 的 ToolMessage,call-2 dangling
    ToolMessage(content="result for hello", tool_call_id="call-1", name="web_search"),
]

patched = dt._build_patched_messages(messages)
print(f"  原始 messages 长度: {len(messages)}")
print(f"  修补后 messages 长度: {len(patched)}")
for i, m in enumerate(patched):
    kind = type(m).__name__
    extra = f" tool_call_id={m.tool_call_id}" if isinstance(m, ToolMessage) else ""
    print(f"    [{i}] {kind}{extra}")
print(f"  ✅ call-2 应该有一条 synthetic ToolMessage(status='error')")


# ============== CASE 2: DanglingToolCall 重排 ==============
print("\n" + "=" * 70)
print("CASE 2 · DanglingToolCall 重排错位的 ToolMessage")
print("=" * 70)

# AIMessage1, AIMessage2, ToolMsg2, ToolMsg1 — 故意错位
messages = [
    HumanMessage(content="先 A 再 B"),
    AIMessage(content="A", id="ai-1", tool_calls=[{"id": "c-A", "name": "tool_a", "args": {}}]),
    AIMessage(content="B", id="ai-2", tool_calls=[{"id": "c-B", "name": "tool_b", "args": {}}]),
    ToolMessage(content="B done", tool_call_id="c-B", name="tool_b"),
    ToolMessage(content="A done", tool_call_id="c-A", name="tool_a"),
]

patched = dt._build_patched_messages(messages)
print(f"  修补后顺序:")
for i, m in enumerate(patched):
    kind = type(m).__name__
    if isinstance(m, AIMessage):
        tc = m.tool_calls[0]["id"] if m.tool_calls else "—"
        print(f"    [{i}] {kind} tool_call.id={tc}")
    elif isinstance(m, ToolMessage):
        print(f"    [{i}] {kind} tool_call_id={m.tool_call_id}")
    else:
        print(f"    [{i}] {kind}")
print(f"  ✅ 预期顺序:Human → AI(c-A) → ToolMsg(c-A) → AI(c-B) → ToolMsg(c-B)")


# ============== CASE 3: LLMError 错误分类 ==============
print("\n" + "=" * 70)
print("CASE 3 · LLMError 4 种错误分类")
print("=" * 70)

mw = LLMErrorHandlingMiddleware(app_config=get_app_config())
samples = [
    ("BUSY (rate limit)", Exception("Rate limit exceeded, please retry")),
    ("BUSY (中文)", Exception("服务繁忙,请稍后重试")),
    ("QUOTA", Exception("insufficient_quota: please upgrade")),
    ("QUOTA (中文)", Exception("您的账户余额不足")),
    ("AUTH", Exception("Invalid API key, unauthorized")),
    ("AUTH (中文)", Exception("未授权访问")),
    ("Generic 500", Exception("Internal server error")),
    ("Non-retriable", Exception("Malformed input field 'foo'")),
]
for label, exc in samples:
    retriable, reason = mw._classify_error(exc)
    print(f"  {label:<30}  retriable={retriable}  reason={reason}")


# ============== CASE 4: LoopDetection Layer 1 ==============
print("\n" + "=" * 70)
print("CASE 4 · LoopDetection Layer 1 (hash-based)")
print("=" * 70)

cfg = get_app_config().loop_detection
mw = LoopDetectionMiddleware.from_config(cfg)
thread_id = "test-loop-layer1"

# 模拟 LLM 反复发同样 tool_calls
fake_tool_calls = [{"id": "c-x", "name": "web_search", "args": {"query": "stuck"}}]
hash_val = _hash_tool_calls(fake_tool_calls)
print(f"  tool_call hash: {hash_val}")

# 模拟 6 次相同调用,看 warn / hard_stop 触发点
for i in range(1, 7):
    last = AIMessage(content="", tool_calls=fake_tool_calls)
    state = {"messages": [HumanMessage("?"), last]}

    class FakeRuntime:
        context = {"thread_id": thread_id}
    msg, stop = mw._evaluate_tool_calls(state, FakeRuntime())
    status = "STOP" if stop else ("WARN" if msg else "ok")
    print(f"    第 {i} 次:{status}  msg={msg[:50] if msg else None!r}")


# ============== CASE 5: LoopDetection Layer 2 ==============
print("\n" + "=" * 70)
print("CASE 5 · LoopDetection Layer 2 (per-tool-type frequency)")
print("=" * 70)
mw2 = LoopDetectionMiddleware.from_config(cfg)
thread_id2 = "test-loop-layer2"

# 每次调 web_search 但 query 不同 → hash 都不同 → Layer 1 不抓
# 但 Layer 2 按工具名累计
warns = 0
stops = 0
for i in range(1, 35):
    tc = [{"id": f"c-{i}", "name": "web_search", "args": {"query": f"q_{i}"}}]
    state = {"messages": [HumanMessage("?"), AIMessage(content="", tool_calls=tc)]}
    class FakeRuntime:
        context = {"thread_id": thread_id2}
    msg, stop = mw2._evaluate_tool_calls(state, FakeRuntime())
    if stop:
        stops += 1
        print(f"    第 {i} 次:HARD STOP")
        break
    if msg:
        warns += 1
        print(f"    第 {i} 次:WARN")

print(f"  ✅ 触发了 {warns} 次 warn,{stops} 次 hard_stop")
print(f"  ✅ 默认 tool_freq_warn=30 / tool_freq_hard_limit=50,中等敏感度")