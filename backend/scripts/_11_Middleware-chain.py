"""
中间件链 introspection demo.

跑法:  PYTHONPATH=backend uv run python scripts/middleware_chain_introspect.py

5 个分析:
1. 默认配置下的链:每个中间件 + 挂的钩子 + 序号
2. 改 RunnableConfig(打开 subagent / plan_mode / loop_detection),链怎么变
3. 验证 ClarificationMiddleware 始终最后
4. 把 lead 链与 subagent 链对比,看共享/差异
5. 算每个中间件实际产出的 graph 节点数
"""
import sys, os
from pathlib import Path

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/packages/harness")
os.chdir(Path(__file__).resolve().parents[1])

from langchain.agents.middleware import AgentMiddleware

from deerflow.agents.lead_agent.agent import _build_middlewares
from deerflow.agents.middlewares.tool_error_handling_middleware import (
    build_lead_runtime_middlewares,
    build_subagent_runtime_middlewares,
)
from deerflow.config.app_config import get_app_config


HOOK_NAMES = ["before_agent", "before_model", "wrap_model_call",
              "after_model", "after_agent", "wrap_tool_call"]


def overridden_hooks(m: AgentMiddleware) -> list[str]:
    """返回这个 middleware 实际覆盖(非默认空实现)的钩子."""
    overridden = []
    for hook in HOOK_NAMES:
        sync_fn = getattr(type(m), hook, None)
        async_fn = getattr(type(m), f"a{hook}", None)
        base_sync = getattr(AgentMiddleware, hook, None)
        base_async = getattr(AgentMiddleware, f"a{hook}", None)
        if sync_fn is not base_sync or async_fn is not base_async:
            overridden.append(hook)
    return overridden


def print_chain(label: str, chain: list[AgentMiddleware]) -> None:
    print(f"\n=== {label} (共 {len(chain)} 个中间件) ===")
    total_nodes = 0
    for i, m in enumerate(chain, 1):
        hooks = overridden_hooks(m)
        total_nodes += len(hooks)
        hook_str = ", ".join(hooks) or "(no hooks!?)"
        print(f"  {i:>2}. {type(m).__name__:<32}  hooks: {hook_str}")
    # +2 for "model" and "tools" node
    print(f"   ⇒ 估算 graph 节点数(中间件 hook 节点 + model + tools): {total_nodes + 2}")


app_config = get_app_config()


# ====== 1. 默认配置 ======
print("\n" + "=" * 70)
print("CASE 1 · 默认配置(不开 plan / subagent / token_usage / loop_detection)")
print("=" * 70)
chain = _build_middlewares({"configurable": {}}, model_name=None, app_config=app_config)
print_chain("默认", chain)


# ====== 2. 打开多个可选中间件 ======
print("\n" + "=" * 70)
print("CASE 2 · 打开 is_plan_mode + subagent_enabled")
print("=" * 70)
chain = _build_middlewares(
    {"configurable": {"is_plan_mode": True, "subagent_enabled": True}},
    model_name=None,
    app_config=app_config,
)
print_chain("plan + subagent", chain)


# ====== 3. 验证 ClarificationMiddleware 始终最后 ======
print("\n" + "=" * 70)
print("CASE 3 · ClarificationMiddleware MUST be last (不变量)")
print("=" * 70)
configs = [
    {"label": "默认", "cfg": {}},
    {"label": "plan_mode", "cfg": {"is_plan_mode": True}},
    {"label": "subagent_enabled", "cfg": {"subagent_enabled": True}},
    {"label": "+ custom",  # 测试 custom_middlewares 注入
     "cfg": {},
     "custom": True},
]

class DummyAuditMiddleware(AgentMiddleware):
    def after_model(self, state, runtime):
        return None

for c in configs:
    custom = [DummyAuditMiddleware()] if c.get("custom") else None
    chain = _build_middlewares({"configurable": c["cfg"]}, model_name=None,
                               custom_middlewares=custom, app_config=app_config)
    last = type(chain[-1]).__name__
    ok = "✅" if last == "ClarificationMiddleware" else "❌"
    print(f"  [{c['label']:<24}] 末位 = {last:<28} {ok}")


# ====== 4. lead 链 vs subagent 链对比 ======
print("\n" + "=" * 70)
print("CASE 4 · lead 链 vs subagent 链 对比")
print("=" * 70)

lead_runtime = build_lead_runtime_middlewares(app_config=app_config)
sub_runtime = build_subagent_runtime_middlewares(app_config=app_config)

lead_names = {type(m).__name__ for m in lead_runtime}
sub_names = {type(m).__name__ for m in sub_runtime}

print(f"  lead 阶段 1 (runtime base): {[type(m).__name__ for m in lead_runtime]}")
print(f"  sub  阶段 1 (runtime base): {[type(m).__name__ for m in sub_runtime]}")

print(f"\n  仅 lead 独有: {lead_names - sub_names}  (应含 Uploads)")
print(f"  仅 sub  独有: {sub_names - lead_names}  (可能含 ViewImage,如果当前模型有 vision)")


# ====== 5. 节点数估算对比 ======
print("\n" + "=" * 70)
print("CASE 5 · 不同配置下 graph 节点数对比")
print("=" * 70)

configs = [
    ({}, "最小"),
    ({"is_plan_mode": True}, "+ plan"),
    ({"subagent_enabled": True}, "+ subagent"),
    ({"is_plan_mode": True, "subagent_enabled": True}, "+ plan + subagent"),
]
for cfg, label in configs:
    chain = _build_middlewares({"configurable": cfg}, model_name=None, app_config=app_config)
    nodes = sum(len(overridden_hooks(m)) for m in chain) + 2
    print(f"  {label:<22}  {len(chain)} 中间件 → 约 {nodes} 个 graph 节点")