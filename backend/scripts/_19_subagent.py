"""
Subagent 系统 demo.

跑法:  PYTHONPATH=backend uv run python scripts/subagent_walkthrough.py
"""
import sys, os, time
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/packages/harness")
os.chdir(Path(__file__).resolve().parents[1])

from deerflow.subagents.config import SubagentConfig, resolve_subagent_model_name
from deerflow.subagents.registry import (
    get_subagent_config, list_subagents, get_subagent_names,
    get_available_subagent_names, BUILTIN_SUBAGENTS,
)
from deerflow.subagents.token_collector import SubagentTokenCollector


# ====== Case 1: BUILTIN_SUBAGENTS 注册表 ======
print("\n" + "=" * 70)
print("CASE 1 · BUILTIN_SUBAGENTS 注册表")
print("=" * 70)
print(f"  内建 subagent: {list(BUILTIN_SUBAGENTS.keys())}")
for name, cfg in BUILTIN_SUBAGENTS.items():
    print(f"  {name}:")
    print(f"    description: {cfg.description[:60]}...")
    print(f"    disallowed_tools: {cfg.disallowed_tools}")
    print(f"    timeout_seconds: {cfg.timeout_seconds}")


# ====== Case 2: 3 级 resolution ======
print("\n" + "=" * 70)
print("CASE 2 · 3 级 resolution: built-in → custom → per-agent override")
print("=" * 70)

cfg = get_subagent_config("general-purpose")
print(f"  built-in 'general-purpose': timeout={cfg.timeout_seconds}, model={cfg.model}")

# 不存在的名字
nonexistent = get_subagent_config("nonexistent-subagent")
print(f"  不存在的名字 → {nonexistent}")


# ====== Case 3: disallowed_tools 默认防套娃 ======
print("\n" + "=" * 70)
print("CASE 3 · disallowed_tools 默认防套娃")
print("=" * 70)

minimal = SubagentConfig(name="test", description="test")
print(f"  default disallowed_tools = {minimal.disallowed_tools}  (期望 ['task'])")
print(f"  ⭐ 用户必须显式覆盖才能让 subagent 套娃")


# ====== Case 4: model resolution ======
print("\n" + "=" * 70)
print("CASE 4 · model 解析:'inherit' / 显式名 / 全局默认")
print("=" * 70)

cfg_inherit = SubagentConfig(name="x", description="x", model="inherit")
cfg_explicit = SubagentConfig(name="y", description="y", model="gpt-4o-mini")

try:
    inherited = resolve_subagent_model_name(cfg_inherit, parent_model="claude-3.5-sonnet")
    print(f"  inherit + parent='claude-3.5-sonnet' → {inherited!r}")

    explicit = resolve_subagent_model_name(cfg_explicit, parent_model="claude-3.5-sonnet")
    print(f"  显式 gpt-4o-mini + parent → {explicit!r}")

    # parent 为 None,从 config 默认拿
    from deerflow.config.app_config import get_app_config
    no_parent = resolve_subagent_model_name(cfg_inherit, parent_model=None)
    default_name = get_app_config().models[0].name if get_app_config().models else None
    print(f"  inherit + parent=None → {no_parent!r}  (期望 = config.models[0] = {default_name!r})")
except Exception as e:
    print(f"  ⚠️ {type(e).__name__}: {e}")


# ====== Case 5: host bash 过滤 ======
print("\n" + "=" * 70)
print("CASE 5 · get_available_subagent_names 过滤 bash")
print("=" * 70)

all_names = get_subagent_names()
visible = get_available_subagent_names()
print(f"  all_names: {all_names}")
print(f"  visible: {visible}")
diff = set(all_names) - set(visible)
print(f"  被过滤的: {diff}  (LocalSandbox 默认时应含 'bash')")


# ====== Case 6: TokenCollector 去重 ======
print("\n" + "=" * 70)
print("CASE 6 · SubagentTokenCollector 去重")
print("=" * 70)

class FakeMessage:
    def __init__(self, in_tk, out_tk):
        self.usage_metadata = {"input_tokens": in_tk, "output_tokens": out_tk, "total_tokens": in_tk + out_tk}

class FakeGen:
    def __init__(self, in_tk, out_tk):
        self.message = FakeMessage(in_tk, out_tk)

class FakeResponse:
    def __init__(self, gens):
        # response.generations 是 list[list[Gen]] (一层是 prompt batch,内层是 generations)
        self.generations = gens

tc = SubagentTokenCollector(caller="test-agent")

# 第 1 次:run_id=r1,100 + 50 tokens
resp1 = FakeResponse([[FakeGen(100, 50)]])
tc.on_llm_end(resp1, run_id="r1")
# 第 2 次:同 run_id=r1 → 应该去重不记
resp2 = FakeResponse([[FakeGen(99, 49)]])
tc.on_llm_end(resp2, run_id="r1")
# 第 3 次:new run_id=r2 → 记
resp3 = FakeResponse([[FakeGen(200, 80)]])
tc.on_llm_end(resp3, run_id="r2")

records = tc.snapshot_records()
print(f"  records: {records}")
print(f"  ✅ 期望 2 条 (r1 一次 + r2 一次,r1 重复被忽略)")


# ====== Case 7: _subagent_usage_cache 操作 ======
print("\n" + "=" * 70)
print("CASE 7 · _subagent_usage_cache 跨抽象层桥接")
print("=" * 70)

from deerflow.tools.builtins.task_tool import (
    _cache_subagent_usage, pop_cached_subagent_usage, _subagent_usage_cache,
)

# 模拟 task_tool 写入
fake_usage = {"input_tokens": 800, "output_tokens": 700, "total_tokens": 1500}
_cache_subagent_usage("tc-001", fake_usage, enabled=True)
print(f"  写入后 cache 大小: {len(_subagent_usage_cache)}")

# 模拟 TokenUsageMiddleware pop
popped = pop_cached_subagent_usage("tc-001")
print(f"  pop 结果: {popped}")
print(f"  pop 后 cache 大小: {len(_subagent_usage_cache)}  (期望 0,pop 删除)")

# 重复 pop:已删
popped_again = pop_cached_subagent_usage("tc-001")
print(f"  重复 pop: {popped_again}  (期望 None)")

# disabled 时不写入
_cache_subagent_usage("tc-002", fake_usage, enabled=False)
print(f"  disabled 写入后 cache 大小: {len(_subagent_usage_cache)}  (期望 0)")