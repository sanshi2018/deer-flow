"""
make_lead_agent 三分支对照 + 各种回退行为实测.

跑法:  PYTHONPATH=backend uv run python scripts/lead_agent_factory_walkthrough.py
"""
import logging
import os
import sys
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/packages/harness")
os.chdir(Path(__file__).resolve().parents[1])

from deerflow.agents import make_lead_agent
from deerflow.agents.lead_agent.agent import _resolve_model_name
from deerflow.config.app_config import get_app_config
from deerflow.skills.tool_policy import filter_tools_by_skill_allowed_tools, allowed_tool_names_for_skills
from deerflow.skills.types import Skill, SkillCategory


# ====== Case 1: 三分支创建对比 ======
print("\n" + "=" * 70)
print("CASE 1 · 三分支创建对比 (default / bootstrap / custom)")
print("=" * 70)

base_config = {
    "configurable": {"thread_id": "factory-demo-thread"},
    "context": {},
}


# 1b · bootstrap
bootstrap_cfg = {**base_config, "metadata": {}, "configurable": {**base_config["configurable"], "is_bootstrap": True}}
agent_boot = make_lead_agent(bootstrap_cfg)
print(f"\n[bootstrap] agent={type(agent_boot).__name__}")
print(f"            tools 末尾: {[t.name for t in agent_boot.tools_by_name.values()][-5:]}")
print(f"            注意:'setup_agent' 应该在工具列表里")
print(f"            有 setup_agent? {'setup_agent' in agent_boot.tools_by_name}")
print(f"            有 update_agent? {'update_agent' in agent_boot.tools_by_name}  (期望 False)")

# 1a · default agent
agent_default = make_lead_agent({**base_config, "metadata": {}, "configurable": {**base_config["configurable"]}})
print(f"\n[default]  agent={type(agent_default).__name__}")
print(f"           tools: {[t.name for t in agent_default.tools_by_name.values()]}")
print(f"           # of nodes: {len(list(agent_default.get_graph().nodes))}")


# 1c · custom agent (仅当你本地有 .deer-flow/users/default/agents/X 才生效)
# 演示:即使没有真实 custom agent,通过 cfg 设置 agent_name 也能看到行为
custom_cfg = {**base_config, "metadata": {}, "configurable": {**base_config["configurable"], "agent_name": "DEMO_NONEXISTENT_AGENT"}}
try:
    agent_custom = make_lead_agent(custom_cfg)
    print(f"\n[custom]   agent={type(agent_custom).__name__}")
    print(f"           有 update_agent? {'update_agent' in agent_custom.tools_by_name}")
    print(f"           有 setup_agent? {'setup_agent' in agent_custom.tools_by_name}  (期望 False)")
except Exception as e:
    print(f"\n[custom]   ⚠️ {type(e).__name__}: {e}")
    print(f"           (如果没真实 custom agent 目录,这里可能优雅退化或抛错)")


# ====== Case 2: _resolve_model_name 三级回退 ======
print("\n" + "=" * 70)
print("CASE 2 · _resolve_model_name 三级回退")
print("=" * 70)

app = get_app_config()
default_name = app.models[0].name if app.models else None
print(f"\n  app_config.models[0].name = {default_name!r}")

# 2a · 请求合法名
if len(app.models) >= 1:
    legal = app.models[0].name
    resolved = _resolve_model_name(legal)
    print(f"\n  [2a] 请求合法名 {legal!r} → 解析 {resolved!r}")

# 2b · 请求未知名 → fallback + warning
resolved = _resolve_model_name("MODEL_DOES_NOT_EXIST_X")
print(f"\n  [2b] 请求未知 'MODEL_DOES_NOT_EXIST_X' → 解析 {resolved!r}  (期望 = default)")
print(f"       检查日志,应该有 'Model ... not found in config; fallback to default' warning")

# 2c · 请求 None → 走默认
resolved = _resolve_model_name(None)
print(f"\n  [2c] 请求 None → 解析 {resolved!r}  (期望 = default)")


# ====== Case 3: filter_tools_by_skill_allowed_tools 白名单 ======
print("\n" + "=" * 70)
print("CASE 3 · skill allowed-tools 白名单语义")
print("=" * 70)

# 构造 3 个假 skill 用于测试
def make_skill(name: str, allowed: list[str] | None) -> Skill:
    return Skill(
        name=name,
        description=f"Skill {name}",
        category=SkillCategory.public,
        path=Path(f"/tmp/{name}"),
        allowed_tools=allowed,
    )

class FakeTool:
    def __init__(self, name):
        self.name = name

tools = [FakeTool(n) for n in ["bash", "read_file", "write_file", "web_search", "view_image"]]

# 3a · 没有 skill 声明 allowed-tools → 全放行
case_a_skills = [make_skill("legacy_a", None), make_skill("legacy_b", None)]
allowed = allowed_tool_names_for_skills(case_a_skills)
filtered = filter_tools_by_skill_allowed_tools(tools, case_a_skills)
print(f"\n  [3a] 无声明 → allowed_set = {allowed}  → 全放行 {len(filtered)} 个工具")

# 3b · 一个 skill 声明了,其他没声明 → 严格白名单激活
case_b_skills = [
    make_skill("new_skill", ["bash", "read_file"]),
    make_skill("legacy_b", None),
]
allowed = allowed_tool_names_for_skills(case_b_skills)
filtered = filter_tools_by_skill_allowed_tools(tools, case_b_skills)
print(f"\n  [3b] 1 个声明 + 1 个没声明 → allowed_set = {allowed}")
print(f"       filtered tools: {[t.name for t in filtered]}")
print(f"       注意:'web_search' / 'write_file' / 'view_image' 被砍掉,legacy_b 不再贡献")

# 3c · 两个 skill 都声明,allowed-tools 是并集
case_c_skills = [
    make_skill("research", ["web_search", "read_file"]),
    make_skill("editor", ["read_file", "write_file"]),
]
allowed = allowed_tool_names_for_skills(case_c_skills)
filtered = filter_tools_by_skill_allowed_tools(tools, case_c_skills)
print(f"\n  [3c] 2 个都声明 → allowed_set = {allowed}  (并集)")
print(f"       filtered tools: {[t.name for t in filtered]}")