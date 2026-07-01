"""
Tracing & Observability demo.

跑法:  PYTHONPATH=backend uv run python scripts/observability_walkthrough.py
"""
import sys, os
from pathlib import Path

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/packages/harness")
os.chdir(Path(__file__).resolve().parents[1])

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from deerflow.agents.middlewares.token_usage_middleware import TokenUsageMiddleware
from deerflow.tools.builtins.task_tool import _cache_subagent_usage, _subagent_usage_cache


# ====== Case 1: _identify_caller 模拟 ======
print("\n" + "=" * 70)
print("CASE 1 · _identify_caller 根据 tags 分类")
print("=" * 70)

class FakeJournal:
    def _identify_caller(self, tags):
        if not tags: return "lead_agent"
        for tag in tags:
            if tag.startswith("subagent:"): return tag
            if tag.startswith("middleware:"): return tag
        return "lead_agent"

j = FakeJournal()
test_cases = [
    None,
    [],
    ["custom-tag"],
    ["middleware:title"],
    ["middleware:summarize", "user-tag"],
    ["subagent:general-purpose"],
    ["random", "subagent:bash", "x"],
]
for tags in test_cases:
    caller = j._identify_caller(tags)
    print(f"  tags={tags!r:<50} → caller={caller!r}")


# ====== Case 2: subagent token 归并到 lead AIMessage ======
print("\n" + "=" * 70)
print("CASE 2 · TokenUsageMiddleware subagent 归并")
print("=" * 70)

# 模拟 lead 一次发 3 个 task
lead_ai = AIMessage(
    content="",
    id="ai-1",
    tool_calls=[
        {"id": "tc-A", "name": "task", "args": {"task": "..."}},
        {"id": "tc-B", "name": "task", "args": {"task": "..."}},
        {"id": "tc-C", "name": "task", "args": {"task": "..."}},
    ],
    usage_metadata={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
)

# 模拟 3 个 subagent 完成,各自把 usage 放入 cache
_subagent_usage_cache.clear()
_cache_subagent_usage("tc-A", {"input_tokens": 500, "output_tokens": 300, "total_tokens": 800})
_cache_subagent_usage("tc-B", {"input_tokens": 400, "output_tokens": 250, "total_tokens": 650})
_cache_subagent_usage("tc-C", {"input_tokens": 600, "output_tokens": 400, "total_tokens": 1000})

# state 包含 3 个 ToolMessage + 下一条新 AIMessage(non-tool)
messages = [
    HumanMessage("user query"),
    lead_ai,
    ToolMessage(content="result A", tool_call_id="tc-A"),
    ToolMessage(content="result B", tool_call_id="tc-B"),
    ToolMessage(content="result C", tool_call_id="tc-C"),
    AIMessage(content="final answer based on 3 tasks", id="ai-2", usage_metadata={"input_tokens": 200, "output_tokens": 80, "total_tokens": 280}),
]

mw = TokenUsageMiddleware()
result = mw._apply({"messages": messages, "todos": []})

if result:
    updated = result["messages"]
    print(f"  返回 {len(updated)} 条 update")
    for m in updated:
        if isinstance(m, AIMessage):
            usage = m.usage_metadata or {}
            print(f"  {m.id}: input={usage.get('input_tokens')}, output={usage.get('output_tokens')}, total={usage.get('total_tokens')}")

print(f"\n  ⭐ 期望 ai-1 累加 3 个 subagent:")
print(f"     input = 100 + 500+400+600 = 1600")
print(f"     output = 50 + 300+250+400 = 1000")
print(f"     total = 150 + 800+650+1000 = 2600")


# ====== Case 3: pop 后 cache 清空 (与 19 章呼应) ======
print("\n" + "=" * 70)
print("CASE 3 · cache 被 pop 后清空")
print("=" * 70)

print(f"  归并后 cache 剩余: {dict(_subagent_usage_cache)}")
print(f"  ⭐ 全部 3 个 tc-* 已被 pop,cache 应为空")


# ====== Case 4: record_external_llm_usage_records 双重去重 ======
print("\n" + "=" * 70)
print("CASE 4 · 模拟 RunJournal source_run_id 去重")
print("=" * 70)

class FakeRunJournal:
    def __init__(self):
        self._track_tokens = True
        self._counted_external_source_ids = set()
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        self._total_tokens = 0
        self._lead_agent_tokens = 0
        self._subagent_tokens = 0
        self._middleware_tokens = 0

    def record_external_llm_usage_records(self, records):
        for record in records:
            source_id = str(record.get("source_run_id", ""))
            if not source_id: continue
            if source_id in self._counted_external_source_ids:
                continue
            total_tk = record.get("total_tokens", 0)
            if total_tk <= 0:
                total_tk = (record.get("input_tokens", 0) or 0) + (record.get("output_tokens", 0) or 0)
            if total_tk <= 0:
                continue
            self._counted_external_source_ids.add(source_id)
            self._total_input_tokens += record.get("input_tokens", 0)
            self._total_output_tokens += record.get("output_tokens", 0)
            self._total_tokens += total_tk
            caller = str(record.get("caller", ""))
            if caller.startswith("subagent:"):
                self._subagent_tokens += total_tk
            elif caller.startswith("middleware:"):
                self._middleware_tokens += total_tk
            else:
                self._lead_agent_tokens += total_tk


rj = FakeRunJournal()
records_batch1 = [
    {"source_run_id": "run-100", "caller": "subagent:bash", "input_tokens": 200, "output_tokens": 100, "total_tokens": 300},
    {"source_run_id": "run-101", "caller": "middleware:title", "input_tokens": 50, "output_tokens": 20, "total_tokens": 70},
]
records_batch2 = [
    {"source_run_id": "run-100", "caller": "subagent:bash", "input_tokens": 200, "output_tokens": 100, "total_tokens": 300},  # 重复
    {"source_run_id": "run-102", "caller": "subagent:research", "input_tokens": 500, "output_tokens": 300, "total_tokens": 800},
]

rj.record_external_llm_usage_records(records_batch1)
rj.record_external_llm_usage_records(records_batch2)
print(f"  total = {rj._total_tokens}  (期望 300+70+800 = 1170,run-100 重复被忽略)")
print(f"  subagent = {rj._subagent_tokens}  (期望 300+800 = 1100)")
print(f"  middleware = {rj._middleware_tokens}  (期望 70)")
print(f"  lead = {rj._lead_agent_tokens}  (期望 0)")