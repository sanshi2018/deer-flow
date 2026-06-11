"""
Tools system 四源装配 demo.

跑法:  PYTHONPATH=backend uv run python scripts/tools_system_walkthrough.py
"""
import sys, os
from pathlib import Path

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/packages/harness")
os.chdir(Path(__file__).resolve().parents[1])

from deerflow.tools import get_available_tools
from deerflow.config.app_config import get_app_config


def print_toolset(label, tools):
    print(f"\n--- {label} (共 {len(tools)} 个) ---")
    for t in tools:
        name = getattr(t, "name", "?")
        desc = (getattr(t, "description", "") or "")[:60].replace("\n", " ")
        print(f"  {name:<32}  {desc}...")


# ====== Case 1: 默认配置 ======
print("\n" + "=" * 70)
print("CASE 1 · 默认配置(无 subagent / 无 vision)")
print("=" * 70)
tools = get_available_tools()
print_toolset("默认", tools)


# ====== Case 2: subagent enabled ======
print("\n" + "=" * 70)
print("CASE 2 · subagent_enabled=True")
print("=" * 70)
tools = get_available_tools(subagent_enabled=True)
print_toolset("含 subagent", tools)
print(f"  ⭐ 多出 task 工具? {'task' in [t.name for t in tools]}")


# ====== Case 3: vision model ======
print("\n" + "=" * 70)
print("CASE 3 · 模型 supports_vision=True")
print("=" * 70)
app = get_app_config()
vision_model = next((m for m in app.models if m.supports_vision), None)
if vision_model:
    tools = get_available_tools(model_name=vision_model.name)
    print(f"  使用 vision 模型: {vision_model.name}")
    print(f"  ⭐ 多出 view_image 工具? {'view_image' in [t.name for t in tools]}")
else:
    print(f"  当前 config 无 vision 模型,跳过")


# ====== Case 4: tool_groups 过滤 ======
print("\n" + "=" * 70)
print("CASE 4 · 按 group 过滤 (模拟 custom agent)")
print("=" * 70)
all_groups = list({tool.group for tool in app.tools if tool.group})
print(f"  config 中所有 groups: {all_groups}")
if all_groups:
    first_group = all_groups[0]
    tools = get_available_tools(groups=[first_group])
    config_tools_in_group = [t for t in tools if t.name not in ("present_files", "ask_clarification")]
    print(f"  仅 group='{first_group}' 的工具: {[t.name for t in config_tools_in_group]}")


# ====== Case 5: host bash 加载阶段过滤 ======
print("\n" + "=" * 70)
print("CASE 5 · host bash 安全过滤")
print("=" * 70)
from deerflow.sandbox.security import is_host_bash_allowed, uses_local_sandbox_provider

is_local = uses_local_sandbox_provider()
host_bash_allowed = is_host_bash_allowed()
print(f"  uses_local_sandbox_provider: {is_local}")
print(f"  is_host_bash_allowed: {host_bash_allowed}")

tools = get_available_tools()
has_bash = any(t.name == "bash" for t in tools)
print(f"  bash 工具在 toolset 里? {has_bash}")
if is_local and not host_bash_allowed:
    print(f"  ✅ 期望:bash 不在 toolset 里(LocalSandbox 默认禁用 host bash)")


# ====== Case 6: name collision 去重 (模拟) ======
print("\n" + "=" * 70)
print("CASE 6 · name collision 去重模拟")
print("=" * 70)

from langchain.tools import tool

@tool("dup_tool")
def fake_tool_v1(x: str) -> str:
    """v1"""
    return "v1"

@tool("dup_tool")
def fake_tool_v2(x: str) -> str:
    """v2"""
    return "v2"

# 模拟"加载顺序 = [v1, v2]"
all_tools = [fake_tool_v1, fake_tool_v2]
seen = set()
unique = []
for t in all_tools:
    if t.name in seen:
        print(f"  Duplicate {t.name!r} 被忽略")
        continue
    seen.add(t.name)
    unique.append(t)
print(f"  去重后保留:{[t.name for t in unique]}  (期望只剩 v1)")
print(f"  调用结果:{unique[0].invoke({'x': 'test'})!r}  (期望 v1)")


# ====== Case 7: name mismatch 模拟 ======
print("\n" + "=" * 70)
print("CASE 7 · 验证:cfg.name vs tool.name 不一致时取哪个")
print("=" * 70)

@tool("actual_name", parse_docstring=True)
def my_tool(x: str) -> str:
    """A tool whose name is 'actual_name'."""
    return f"hello {x}"

print(f"  装饰器声明: 'actual_name'")
print(f"  tool.name = {my_tool.name!r}")
print(f"  如果 yaml 配 name: 'my_alias',启动会 warning:")
print(f"    'Tool name mismatch: config name my_alias does not match tool .name actual_name'")
print(f"  最终 LLM 看到的工具名 = {my_tool.name!r}(取 tool.name,issue #1803)")