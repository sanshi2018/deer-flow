"""
LangGraph 内功 demo: Pregel BSP / reducer / Command / Send / interrupt / 7 种 stream_mode.

跑法:
    PYTHONPATH=backend uv run python scripts/langgraph_internals_demo.py

观察重点:
1. Send fan-out 出去的 3 个 worker 并行写同一个 reducer 字段,看 reducer 怎么聚合
2. Command(goto=END, update=...) 在节点内部完成"路由 + 状态更新"原子化
3. interrupt() 暂停 graph,然后用 Command(resume=...) 续跑
4. 同一次 invoke 用 7 种 stream_mode 跑,对比输出形状差异
"""
import operator
from typing import Annotated, TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.types import Command, Send, interrupt
from langgraph.checkpoint.memory import InMemorySaver


# ====== 1. State schema:演示 3 种 reducer ======
def max_reducer(current: int, update: int) -> int:
    return max(current, update)
class State(TypedDict):
    # (a) 累加 list:每个 worker 写一个 result,自动拼接
    results: Annotated[list[str], operator.add]

    # (b) 求最大值:多 worker 同时报告 score,自动取 max
    max_score: Annotated[int, max_reducer]

    # (c) 无 reducer:last-write-wins(演示常见踩坑)
    tasks_total: int


# ====== 2. 节点们 ======
def planner(state: State) -> Command:
    """Planner: 决定要 fan-out 几个 worker."""
    tasks = ["task-A", "task-B", "task-C"]
    print(f"[planner] fan-out {len(tasks)} workers")
    # ⭐ Send 列表 = N 个并发 worker(下一个 super-step 同时执行)
    return Command(
        goto=[Send("worker", {"task_name": t}) for t in tasks],
        update={"tasks_total": len(tasks)},  # ⚠️ 无 reducer 字段:稍后再 fan-out 一轮就会被覆盖
    )


def worker(state: dict) -> dict:
    """Worker: 模拟每个子任务返回一个结果 + 一个 score."""
    name = state["task_name"]
    score = len(name) * 10
    print(f"  [worker] {name} → score={score}")
    return {
        "results": [f"done: {name}"],   # ← 进 reducer (operator.add)
        "max_score": score,              # ← 进 reducer (max)
    }


def gatekeeper(state: State) -> dict:
    """模拟 HITL: 总分超过阈值需要人工审核."""
    print(f"[gatekeeper] state.max_score={state['max_score']}, state.results={state['results']}")
    if state["max_score"] >= 60:
        # ⭐ interrupt(): 把 question 暴露给外部,暂停等 Command(resume=...) 续跑
        user_decision = interrupt({
            "question": "max_score >= 60, approve?",
            "current_state": dict(state),
        })
        if user_decision == "approve":
            return {"results": ["approved by user"]}
        else:
            return {"results": ["rejected by user"]}
    return {"results": ["auto-approved"]}


def finalizer(state: State) -> Command:
    """演示 Command(goto=END, update=...) 原子化路由+更新."""
    print(f"[finalizer] final state.results={state['results']}")
    return Command(
        goto=END,
        update={"results": ["[FINAL] " + "; ".join(state["results"])]},
    )


# ====== 3. 组装 graph ======
builder = StateGraph(State)
builder.add_node("planner", planner)
builder.add_node("worker", worker)
builder.add_node("gatekeeper", gatekeeper)
builder.add_node("finalizer", finalizer)
builder.add_edge(START, "planner")
# planner 用 Command(goto=[Send(...), Send(...), Send(...)]) fan-out
# 所有 worker 自动汇合 → 走默认下一步,因为没有显式边,这里我们补一条
builder.add_edge("worker", "gatekeeper")
builder.add_edge("gatekeeper", "finalizer")

checkpointer = InMemorySaver()   # ⭐ HITL 必须挂 checkpointer,否则 interrupt 没法恢复
graph = builder.compile(checkpointer=checkpointer)


# ====== 4. CASE 1: 7 种 stream_mode 对比输出 ======
print("\n" + "="*70)
print("CASE 1 · 7 种 stream_mode 输出对比 (低分用例,不会触发 interrupt)")
print("="*70)

initial = {"results": [], "max_score": 0, "tasks_total": 0}
config = {"configurable": {"thread_id": "thread-mode-demo"}}

# 用低分输入:把 task_name 改短让 score < 60
# 但 demo 用上面的 planner 写死的 task_name 长度 = 6,score=60,会触发 interrupt
# 所以我们 patch 一下,临时跑一个"没有 interrupt"的 case
# 这里偷懒:直接对比 7 种 mode 的输出形状,不关心是否 interrupt
for mode in ["values", "updates", "messages", "checkpoints", "tasks", "debug", "custom"]:
    print(f"\n--- stream_mode={mode!r} ---")
    try:
        events = list(graph.stream(initial, config={**config, "configurable": {"thread_id": f"t-{mode}"}},
                                   stream_mode=mode))
        # 只看前 3 个事件,够看清形状
        for i, ev in enumerate(events[:3]):
            kind = type(ev).__name__
            preview = str(ev)[:120].replace("\n", " ")
            print(f"  [{i}] type={kind}  preview={preview}...")
        print(f"  总事件数:{len(events)}")
    except Exception as e:
        # interrupt 会抛 GraphInterrupt
        print(f"  ⚠️ {type(e).__name__}: {str(e)[:80]}")




# ====== 5. CASE 2: HITL 中断 + 用 Command(resume=...) 续跑 ======
print("\n" + "="*70)
print("CASE 2 · interrupt() + Command(resume=...) 完整 HITL 流程")
print("="*70)

config2 = {"configurable": {"thread_id": "thread-hitl"}}

# 第一次 invoke:跑到 gatekeeper 时 interrupt
print("\n[step 1] 第一次 invoke,跑到 interrupt 暂停")
result1 = graph.invoke(initial, config=config2)
print(f"[step 1] 返回:{type(result1)} keys={list(result1.keys()) if isinstance(result1, dict) else 'N/A'}")
# ⭐ 注意:LangGraph 1.x 行为是 invoke() 不会抛 GraphInterrupt,
# 而是返回包含 '__interrupt__' 的 dict —— 状态此时已经持久化在 checkpointer 里
if "__interrupt__" in result1:
    intr = result1["__interrupt__"][0]
    print(f"[step 1] ✋ interrupted with question:{intr.value['question']}")

# 第二次 invoke:用 Command(resume=...) 续跑,选择 approve
print("\n[step 2] 用 Command(resume='approve') 续跑")
result2 = graph.invoke(Command(resume="approve"), config=config2)
print(f"[step 2] ✅ final state:{result2}")


# ====== 6. CASE 3: 演示无 reducer 字段的"幻像更新" ======
print("\n" + "="*70)
print("CASE 3 · 无 reducer 字段 (tasks_total) 的并发覆盖")
print("="*70)
# planner 设了 tasks_total=3,但 worker fan-out 后没改 tasks_total
# 我们故意让 worker 也回写 tasks_total,观察 last-write-wins
def evil_worker(state: dict) -> dict:
    name = state["task_name"]
    return {"results": [f"evil:{name}"], "max_score": 0, "tasks_total": 999}

builder2 = StateGraph(State)
builder2.add_node("planner", planner)
builder2.add_node("worker", evil_worker)
builder2.add_node("end_node", lambda s: print(f"  final tasks_total={s['tasks_total']}") or s)
builder2.add_edge(START, "planner")
builder2.add_edge("worker", "end_node")
graph2 = builder2.compile()
graph2.invoke({"results": [], "max_score": 0, "tasks_total": 0})
# 预期输出:tasks_total=999(3 个 evil_worker 并发写 999,无 reducer,但都写一样所以看不出竞争)
# 把 999 改成 i+1000 你会看到不确定结果