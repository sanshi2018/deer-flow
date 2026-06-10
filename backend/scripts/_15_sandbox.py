"""
沙箱系统全栈 demo.

跑法:  PYTHONPATH=backend uv run python scripts/sandbox_system_walkthrough.py
"""
import sys, os, threading, time
from pathlib import Path

sys.path.insert(0, "backend")
sys.path.insert(0, "backend/packages/harness")
os.chdir(Path(__file__).resolve().parents[1])

from deerflow.sandbox import get_sandbox_provider
from deerflow.sandbox.sandbox_provider import reset_sandbox_provider
from deerflow.sandbox.file_operation_lock import get_file_operation_lock
from deerflow.sandbox.tools import replace_virtual_path
from deerflow.sandbox.security import (
    uses_local_sandbox_provider, is_host_bash_allowed, LOCAL_HOST_BASH_DISABLED_MESSAGE,
)
from deerflow.config.app_config import get_app_config


# ====== Case 1: Provider 反射加载 ======
print("\n" + "=" * 70)
print("CASE 1 · Provider 反射加载")
print("=" * 70)

reset_sandbox_provider()
provider = get_sandbox_provider()
print(f"  provider type: {type(provider).__name__}")
print(f"  uses_thread_data_mounts: {provider.uses_thread_data_mounts}")
print(f"  is local sandbox provider? {uses_local_sandbox_provider()}")
print(f"  host bash allowed? {is_host_bash_allowed()}")
print(f"  如果不允许,你会看到该消息:")
print(f"    {LOCAL_HOST_BASH_DISABLED_MESSAGE[:120]}...")


# ====== Case 2: 虚拟路径双向翻译 ======
print("\n" + "=" * 70)
print("CASE 2 · 虚拟路径翻译")
print("=" * 70)

fake_thread_data = {
    "workspace_path": "/tmp/demo-user/threads/T1/user-data/workspace",
    "uploads_path": "/tmp/demo-user/threads/T1/user-data/uploads",
    "outputs_path": "/tmp/demo-user/threads/T1/user-data/outputs",
}

test_paths = [
    "/mnt/user-data/workspace/report.md",      # workspace 翻译
    "/mnt/user-data/uploads/data.csv",          # uploads 翻译
    "/mnt/user-data/outputs/summary.txt",       # outputs 翻译
    "/mnt/user-data",                            # 父目录推断
    "/mnt/user-data/",                           # 父目录 + trailing /
    "/mnt/skills/public/report-generation/SKILL.md",  # 不匹配 user-data,原样返回
    "/mnt/user-data-evil/abc",                   # ⭐ 路径前缀漏洞防御:不匹配
]

for path in test_paths:
    resolved = replace_virtual_path(path, fake_thread_data)
    is_translated = resolved != path
    print(f"  {'✅' if is_translated else '·'} {path:<55} → {resolved}")
print(f"\n  ⚠️ '/mnt/user-data-evil/abc' 应该原样返回(不是 /mnt/user-data 的子路径)")


# ====== Case 3: 文件锁 (sandbox_id, path) 双键 ======
print("\n" + "=" * 70)
print("CASE 3 · (sandbox_id, path) 文件锁")
print("=" * 70)

class FakeSandbox:
    def __init__(self, sb_id):
        self.id = sb_id

sb_A = FakeSandbox("sb-A")
sb_B = FakeSandbox("sb-B")

# 3a: 同沙箱同路径 → 同一 lock
lock_1 = get_file_operation_lock(sb_A, "/mnt/x/a.md")
lock_2 = get_file_operation_lock(sb_A, "/mnt/x/a.md")
print(f"  [3a] (sb-A, /mnt/x/a.md) × 2 → 同 lock? {lock_1 is lock_2}  (期望 True)")

# 3b: 同沙箱不同路径 → 不同 lock
lock_3 = get_file_operation_lock(sb_A, "/mnt/x/b.md")
print(f"  [3b] (sb-A, /mnt/x/b.md) vs (sb-A, /mnt/x/a.md) → 同 lock? {lock_1 is lock_3}  (期望 False)")

# 3c: 不同沙箱同路径 → 不同 lock
lock_4 = get_file_operation_lock(sb_B, "/mnt/x/a.md")
print(f"  [3c] (sb-B, /mnt/x/a.md) vs (sb-A, /mnt/x/a.md) → 同 lock? {lock_1 is lock_4}  (期望 False)")


# ====== Case 4: 文件锁并发实证 ======
print("\n" + "=" * 70)
print("CASE 4 · 并发写同文件 — 锁让 thread 串行")
print("=" * 70)

results = []
def worker(name, sb, path):
    with get_file_operation_lock(sb, path):
        start = time.time()
        time.sleep(0.5)                     # 模拟 IO 耗时
        results.append((name, time.time() - start))

# 两个 thread 同时写 (sb-A, a.md) — 必须串行
t1 = threading.Thread(target=worker, args=("T1", sb_A, "/mnt/x/a.md"))
t2 = threading.Thread(target=worker, args=("T2", sb_A, "/mnt/x/a.md"))
# 一个 thread 同时写 (sb-A, b.md) — 与上面并行
t3 = threading.Thread(target=worker, args=("T3", sb_A, "/mnt/x/b.md"))

start = time.time()
t1.start(); t2.start(); t3.start()
t1.join(); t2.join(); t3.join()
elapsed = time.time() - start
print(f"  总耗时: {elapsed:.2f}s  (期望 ≈ 1.0s)")
print(f"  T1+T2 串行(各 0.5s),T3 与它们并行(0.5s)")
print(f"  如果是 1.5s 说明 T3 也被串行了 — 锁粒度错误")


# ====== Case 5: WeakValueDictionary GC 实证 ======
print("\n" + "=" * 70)
print("CASE 5 · 文件锁 WeakValueDictionary GC")
print("=" * 70)

import gc
import weakref
from deerflow.sandbox.file_operation_lock import _FILE_OPERATION_LOCKS

def make_lock_and_drop():
    lock = get_file_operation_lock(FakeSandbox("sb-tmp"), "/mnt/tmp/x")
    return weakref.ref(lock)

before = len(_FILE_OPERATION_LOCKS)
ref = make_lock_and_drop()
gc.collect()                                # 强制 GC
after = len(_FILE_OPERATION_LOCKS)

print(f"  before: {before} keys")
print(f"  after make+drop+gc: {after} keys")
print(f"  weakref still alive? {ref() is not None}  (期望 False)")
print(f"  ✅ 弱引用条目在没人持有时自动清,防内存泄露")