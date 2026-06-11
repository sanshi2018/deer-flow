from typing import Any

from langchain.tools import ToolRuntime

from deerflow.agents.thread_state import ThreadState

# 被所有 DeerFlow 工具使用的具体运行时类型。
# 在 context 参数中使用 dict[str, Any]，而不是未绑定的 ContextT
# TypeVar。这样可以防止在 LangChain 对工具自动生成的 args_schema
# 调用 model_dump() 时，触发 PydanticSerializationUnexpectedValue 警告。
Runtime = ToolRuntime[dict[str, Any], ThreadState]
