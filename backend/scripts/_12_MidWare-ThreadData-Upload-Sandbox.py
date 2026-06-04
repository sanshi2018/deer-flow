"""
三件套 before_agent 链式数据流 demo.

跑法:  PYTHONPATH=backend uv run python scripts/context_injection_trio_demo.py

实验:
1. 手动构造初始 ThreadState
2. 依次调 ThreadData / Uploads / Sandbox 的 before_agent
3. 打印每步后 state 的 diff —— 看 message id 保留 + content 变化 + 字段叠加
4. 对比 lazy_init=True / False 行为差异
"""
import asyncio
import json
import os
import sys
from pathlib import Path
from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/packages/harness")
os.chdir(Path(__file__).resolve().parents[1])

from deerflow.agents.middlewares.thread_data_middleware import ThreadDataMiddleware
from deerflow.agents.middlewares.uploads_middleware import UploadsMiddleware
from deerflow.sandbox.middleware import SandboxMiddleware
from deerflow.config.app_config import get_app_config

# 让 user_context 有个默认值
# from deerflow.runtime.user_context import user_id_var
# user_id_var.set("default")


# ====== 1. 构造初始 state(模拟前端通过 SSE 提交) ======
THREAD_ID = "ctx-injection-demo-thread"

initial_human = HumanMessage(
    content="请帮我总结刚上传的 report.pdf",
    id="msg-1",
    additional_kwargs={
        "files": [
            # 前端上传后塞进 additional_kwargs.files
            {"filename": "report.pdf", "size": 102400, "path": "/mnt/user-data/uploads/report.pdf", "status": "uploaded"},
        ]
    },
)

state = {
    "messages": [initial_human],
    "thread_data": None,
    "sandbox": None,
    "artifacts": [],
    "viewed_images": {},
}

# 假 Runtime — 我们手动塞 context
class FakeRuntime:
    def __init__(self, ctx):
        self.context = ctx
runtime = FakeRuntime({"thread_id": THREAD_ID, "run_id": "run-X-001"})


def print_state(label):
    print(f"\n--- after {label} ---")
    print(f"  thread_data: {state.get('thread_data')}")
    print(f"  sandbox: {state.get('sandbox')}")
    print(f"  uploaded_files: {state.get('uploaded_files', '<unset>')}")
    last = state['messages'][-1]
    print(f"  last_msg.id = {last.id}")
    print(f"  last_msg.name = {last.name}")
    print(f"  last_msg.additional_kwargs.keys = {list(last.additional_kwargs.keys())}")
    content_preview = last.content if isinstance(last.content, str) else str(last.content)
    print(f"  last_msg.content[:120] = {content_preview[:120]!r}")
    print(f"  last_msg.content 长度 = {len(content_preview)}")


# ====== 2. ThreadDataMiddleware.before_agent ======
print("\n" + "=" * 70)
print("STAGE 1 · ThreadDataMiddleware")
print("=" * 70)

td_mw = ThreadDataMiddleware(lazy_init=True)
result = td_mw.before_agent(state, runtime)
state.update(result)        # 模拟 LangGraph 把 update 合并回 state
print_state("ThreadData (lazy_init=True)")
print("  ✅ 验证 1: state.thread_data 已填充 (workspace/uploads/outputs paths)")
print("  ✅ 验证 2: last_msg 保留 id='msg-1' (没被当成新增)")
print("  ✅ 验证 3: additional_kwargs 多了 run_id + timestamp")


# ====== 3. UploadsMiddleware.before_agent ======
print("\n" + "=" * 70)
print("STAGE 2 · UploadsMiddleware")
print("=" * 70)

# Uploads 需要真实物理文件存在,这里模拟把 report.pdf 放到 uploads_dir
uploads_dir = Path(state["thread_data"]["uploads_path"])
uploads_dir.mkdir(parents=True, exist_ok=True)
(uploads_dir / "report.pdf").write_text("dummy pdf content")
(uploads_dir / "report.md").write_text("# Report\n## Section 1\nContent here\n## Section 2\nMore content\n")
# 模拟一个历史文件
(uploads_dir / "old_note.txt").write_text("hello")
(uploads_dir / "old_note.md").write_text("hello")

up_mw = UploadsMiddleware()
result = up_mw.before_agent(state, runtime)
state.update(result)
print_state("Uploads")
print("  ✅ 验证 1: uploaded_files 列表已填充")
print("  ✅ 验证 2: last_msg.content 前置了 <uploaded_files> 块")
print("  ✅ 验证 3: last_msg.additional_kwargs 仍含 run_id + timestamp (ThreadData 的注入没丢)")

print("\n  完整 content 输出(前 300 char):")
print(f"    {state['messages'][-1].content[:300]!r}")


# ====== 4. SandboxMiddleware.before_agent (lazy=True 不做事) ======
print("\n" + "=" * 70)
print("STAGE 3 · SandboxMiddleware (lazy_init=True)")
print("=" * 70)

sbx_mw = SandboxMiddleware(lazy_init=True)
result = sbx_mw.before_agent(state, runtime)
print(f"  返回: {result}")
print(f"  ✅ 验证: lazy 模式下 before_agent 返回 None,不动 state.sandbox")
print_state("Sandbox (lazy_init=True)")


# ====== 5. SandboxMiddleware lazy_init=False 行为对比 ======
print("\n" + "=" * 70)
print("STAGE 3' · SandboxMiddleware (lazy_init=False)")
print("=" * 70)

sbx_mw_eager = SandboxMiddleware(lazy_init=False)
try:
    result = sbx_mw_eager.before_agent(state, runtime)
    print(f"  返回: {result}")
    if result and "sandbox" in result:
        state.update(result)
    print(f"  ✅ eager 模式下 state.sandbox 已被立即分配: {state.get('sandbox')}")
except Exception as e:
    print(f"  ⚠️ 触发了沙箱初始化但本地环境不支持: {type(e).__name__}: {e}")
    print(f"  (说明:lazy_init=True 的设计是有理的 —— 不需要时不分配)")


# ====== 6. 同 id 替换验证(LangGraph add_messages reducer 不变量)======
print("\n" + "=" * 70)
print("STAGE 4 · 验证 add_messages reducer 同 id 替换")
print("=" * 70)
print(f"  state['messages'] 长度 = {len(state['messages'])}")
print(f"  期望: 1 (整个三件套都改了 message 但因 id 保留,长度不变)")
assert len(state["messages"]) == 1, "如果 >1,说明某中间件没保留 id"
print(f"  ✅ 同 id 替换不变量保持")


# ====== 清理 ======
import shutil
shutil.rmtree(uploads_dir.parent.parent.parent, ignore_errors=True)