"""
DeerFlow 配置系统完整走读 demo.

跑法 (项目根有 config.yaml 时):
    PYTHONPATH=backend uv run python scripts/config_system_walkthrough.py

5 个 case 依次演示:
1. AppConfig 切片观察 — 哪 23 个子模型 + 哪些被默认填充
2. $ENV_VAR 严格 vs 宽松 — AppConfig 与 ExtensionsConfig 不同策略实证
3. mtime 缓存失效 — 改文件后 get_app_config() 自动 reload
4. ContextVar override 栈 — 测试场景下"临时换配置"的正确姿势
5. resolve_variable/resolve_class 反射 — 成功 + 失败两条路径
"""
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

# === 准备 ===
sys.path.insert(0, "backend/packages/harness")
sys.path.insert(0, "backend")

from deerflow.config.app_config import (
    AppConfig,
    get_app_config,
    reload_app_config,
    reset_app_config,
    push_current_app_config,
    pop_current_app_config,
    set_app_config,
)
from deerflow.config.extensions_config import ExtensionsConfig
from deerflow.reflection.resolvers import resolve_variable, resolve_class


# === Case 1: AppConfig 切片观察 ===
print("\n" + "=" * 70)
print("CASE 1 · AppConfig 23 子配置切片观察")
print("=" * 70)

app = get_app_config()
sub_fields = [
    "log_level", "token_usage", "models", "sandbox", "tools", "tool_groups",
    "skills", "skill_evolution", "extensions", "tool_search", "title",
    "summarization", "memory", "agents_api", "acp_agents", "subagents",
    "guardrails", "circuit_breaker", "loop_detection", "database",
    "run_events", "checkpointer", "stream_bridge",
]
print(f"AppConfig 直接字段数:{len(sub_fields)}(预期 23)")
for name in sub_fields:
    val = getattr(app, name, None)
    kind = type(val).__name__
    extra = ""
    if isinstance(val, list):
        extra = f" len={len(val)}"
    elif val is None:
        extra = " (None - 子模块未启用)"
    print(f"  {name:<20} {kind}{extra}")


# === Case 2: $VAR 严格 vs 宽松策略实证 ===
print("\n" + "=" * 70)
print("CASE 2 · AppConfig (严格) vs ExtensionsConfig (宽松) 的 $VAR 策略")
print("=" * 70)

# 2a · 严格策略:故意制造缺失的环境变量,看 AppConfig.resolve_env_variables 报错
print("\n[2a] AppConfig.resolve_env_variables → 缺失 $VAR 直接 raise:")
sample = {"some_key": "$DEERFLOW_TEST_NONEXISTENT_VAR_xx"}
try:
    AppConfig.resolve_env_variables(sample)
except ValueError as e:
    print(f"  ✅ raised as expected: {e}")

# 2b · 宽松策略:同样输入,ExtensionsConfig.resolve_env_variables 静默置空
print("\n[2b] ExtensionsConfig.resolve_env_variables → 缺失 $VAR 静默置空:")
sample = {"some_key": "$DEERFLOW_TEST_NONEXISTENT_VAR_xx"}
result = ExtensionsConfig.resolve_env_variables(sample)
print(f"  结果:{result}  ← 注意 some_key='' (空串,而非异常)")

# 2c · 验证递归
print("\n[2c] 递归 dict + list 解析:")
os.environ["DEERFLOW_TEST_USERNAME"] = "alice"
sample = {
    "outer": {"inner_list": [{"username": "$DEERFLOW_TEST_USERNAME"}]},
    "plain": "no_dollar_no_change",
}
result = AppConfig.resolve_env_variables(sample)
print(f"  {result}")


# === Case 3: mtime 缓存失效 ===
print("\n" + "=" * 70)
print("CASE 3 · mtime 缓存失效演示")
print("=" * 70)

# 找到 config.yaml 路径
config_path = AppConfig.resolve_config_path()
print(f"配置路径:{config_path}")

# 第一次取(冷启动)
reset_app_config()
t0 = time.perf_counter()
a1 = get_app_config()
dt1 = (time.perf_counter() - t0) * 1000

# 第二次取(命中缓存)
t0 = time.perf_counter()
a2 = get_app_config()
dt2 = (time.perf_counter() - t0) * 1000
print(f"冷启动 get_app_config: {dt1:.1f}ms")
print(f"缓存命中 get_app_config: {dt2:.1f}ms (应该快 100x+)")
print(f"两次返回是同一对象? {a1 is a2}")

# 模拟"用户编辑了 config.yaml"
print("\n模拟用户 touch config.yaml(改 mtime),不动内容...")
config_path.touch()
time.sleep(0.05)
t0 = time.perf_counter()
a3 = get_app_config()
dt3 = (time.perf_counter() - t0) * 1000
print(f"mtime 变化后 get_app_config: {dt3:.1f}ms (会触发 reload,慢)")
print(f"a1 is a3? {a1 is a3}  ← 应该 False,因为 reload 创建了新实例")


# === Case 4: ContextVar override 栈 ===
print("\n" + "=" * 70)
print("CASE 4 · ContextVar override 栈:测试场景临时换配置")
print("=" * 70)

base = get_app_config()
print(f"baseline log_level={base.log_level}")

# 构造一个"假装"是测试配置的实例(model_copy 只改一个字段)
fake_config = base.model_copy(update={"log_level": "debug"})
print(f"fake_config log_level={fake_config.log_level}")


@contextmanager
def app_config_override(cfg):
    """这是教科书写法,DeerFlow 自己没封,你自己可以加."""
    push_current_app_config(cfg)
    try:
        yield
    finally:
        pop_current_app_config()


# 嵌套 override 演示
print("\n嵌套 override:")
print(f"  外层 log_level={get_app_config().log_level}")
with app_config_override(fake_config):
    print(f"    层 1 log_level={get_app_config().log_level}")
    deeper = base.model_copy(update={"log_level": "warning"})
    with app_config_override(deeper):
        print(f"      层 2 log_level={get_app_config().log_level}")
    print(f"    层 1 (pop 层 2 后) log_level={get_app_config().log_level}")
print(f"  外层 (pop 层 1 后) log_level={get_app_config().log_level}")


# === Case 5: resolve_variable / resolve_class 反射 ===
print("\n" + "=" * 70)
print("CASE 5 · 反射装配:resolve_variable / resolve_class")
print("=" * 70)

# 5a · 成功:加载 add_messages reducer
print("\n[5a] 加载 langchain 的 add_messages reducer:")
add_messages_fn = resolve_variable("langgraph.graph.message:add_messages")
print(f"  resolved: {add_messages_fn!r}")
print(f"  type: {type(add_messages_fn).__name__}")

# 5b · 成功:resolve_class 加载 ChatOpenAI 并校验是 BaseChatModel 子类
print("\n[5b] resolve_class 加载 ChatOpenAI 并校验是 BaseChatModel 子类:")
from langchain_core.language_models import BaseChatModel
cls = resolve_class("langchain_openai:ChatOpenAI", base_class=BaseChatModel)
print(f"  resolved class: {cls.__name__}")
print(f"  is subclass of BaseChatModel? {issubclass(cls, BaseChatModel)}")

# 5c · 失败:模块不存在 → actionable hint
print("\n[5c] 加载不存在的模块,看 actionable hint:")
try:
    resolve_variable("langchain_does_not_exist:Foo")
except ImportError as e:
    print(f"  ✅ {e}")

# 5d · 失败:模块存在但属性不存在
print("\n[5d] 模块存在但找不到属性:")
try:
    resolve_variable("langchain_openai:ThisDoesNotExist")
except ImportError as e:
    print(f"  ✅ {e}")

# 5e · 失败:路径少冒号
print("\n[5e] 路径写错(用了点号代替冒号):")
try:
    resolve_variable("langchain_openai.ChatOpenAI")
except ImportError as e:
    print(f"  ✅ {e}")


print("\n" + "=" * 70)
print("DONE · 所有 case 跑通即代表你对配置系统的全部核心机制有了实操级理解")
print("=" * 70)