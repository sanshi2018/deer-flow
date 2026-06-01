"""
StreamBridge 内功 demo.

跑法:  PYTHONPATH=backend uv run python scripts/stream_bridge_internals_demo.py

观察:
1. publish/subscribe 解耦 — 生产者发,消费者订阅,run_id 寻址
2. Last-Event-ID 重连 — 中断后用上次 id 续传
3. heartbeat — 长期无事件时主动发心跳
4. END_SENTINEL — 结束信号
5. ring buffer 超限 — 早期事件丢失时的 warning
"""
import asyncio
import logging
from deerflow.runtime.stream_bridge.memory import MemoryStreamBridge
from deerflow.runtime.stream_bridge.base import HEARTBEAT_SENTINEL, END_SENTINEL

logging.basicConfig(level=logging.WARNING)


async def producer(bridge, run_id, total=10):
    """模拟 worker 后台发事件."""
    for i in range(total):
        await bridge.publish(run_id, "messages", {"chunk": i, "text": f"hello-{i}"})
        await asyncio.sleep(0.1)
    await bridge.publish_end(run_id)


async def case_a_basic():
    """Case A · 基本 publish / subscribe / END."""
    print("\n========== CASE A · 基本 publish / subscribe / END ==========")
    bridge = MemoryStreamBridge()
    run_id = "run-A"

    producer_task = asyncio.create_task(producer(bridge, run_id, total=5))

    async for ev in bridge.subscribe(run_id, heartbeat_interval=10.0):
        if ev is END_SENTINEL:
            print(f"  [consumer] END received")
            break
        print(f"  [consumer] id={ev.id}  event={ev.event}  data={ev.data}")

    await producer_task
    await bridge.cleanup(run_id, delay=0)


async def case_b_reconnect():
    """Case B · 断连 → 用 Last-Event-ID 重连续传."""
    print("\n========== CASE B · 断线重连 (Last-Event-ID) ==========")
    bridge = MemoryStreamBridge()
    run_id = "run-B"

    producer_task = asyncio.create_task(producer(bridge, run_id, total=8))

    # 第一次订阅:消费前 3 个事件就主动断开
    last_seen = None
    consumed = 0
    async for ev in bridge.subscribe(run_id, heartbeat_interval=10.0):
        if ev is END_SENTINEL:
            break
        print(f"  [phase 1] id={ev.id}  event={ev.event}")
        last_seen = ev.id
        consumed += 1
        if consumed >= 3:
            print(f"  [phase 1] 🌐 断连!last_event_id={last_seen}")
            break

    # 等生产者跑完
    await producer_task

    # 第二次订阅:用 last_event_id 续传
    print(f"  [phase 2] 用 last_event_id={last_seen} 重连")
    async for ev in bridge.subscribe(run_id, last_event_id=last_seen, heartbeat_interval=10.0):
        if ev is END_SENTINEL:
            print(f"  [phase 2] END received")
            break
        print(f"  [phase 2] id={ev.id}  event={ev.event}")


async def case_c_heartbeat():
    """Case C · 长时间无事件 → 心跳."""
    print("\n========== CASE C · 心跳 (HEARTBEAT_SENTINEL) ==========")
    bridge = MemoryStreamBridge()
    run_id = "run-C"

    async def slow_producer():
        await bridge.publish(run_id, "messages", {"chunk": 0})
        await asyncio.sleep(2.5)        # 故意停 2.5 秒
        await bridge.publish(run_id, "messages", {"chunk": 1})
        await bridge.publish_end(run_id)

    asyncio.create_task(slow_producer())

    heartbeats = 0
    async for ev in bridge.subscribe(run_id, heartbeat_interval=1.0):
        if ev is HEARTBEAT_SENTINEL:
            heartbeats += 1
            print(f"  [consumer] 💓 heartbeat #{heartbeats}")
            if heartbeats >= 3:        # 防止 demo 卡死
                break
            continue
        if ev is END_SENTINEL:
            print(f"  [consumer] END received")
            break
        print(f"  [consumer] data={ev.data}")


async def case_d_buffer_overflow():
    """Case D · ring buffer 超限 → 旧事件丢失,Last-Event-ID 找不到时退化."""
    print("\n========== CASE D · ring buffer 超限 ==========")
    # 故意把 buffer 调到 5,模拟早期事件被推出
    bridge = MemoryStreamBridge(queue_maxsize=5)
    run_id = "run-D"

    # 先发 10 个事件,buffer 只留最后 5 个
    for i in range(10):
        await bridge.publish(run_id, "messages", {"chunk": i})

    # 用一个老 id 重连(应该找不到 → 退化到最早还在的)
    print(f"  尝试用 last_event_id='ancient-id' 重连 (buffer 里没有这个 id)")
    received = 0
    async def consume():
        nonlocal received
        async for ev in bridge.subscribe(run_id, last_event_id="ancient-id", heartbeat_interval=10.0):
            if ev is END_SENTINEL:
                break
            print(f"    [consumer] id={ev.id}  chunk={ev.data['chunk']}")
            received += 1
            if received >= 5:
                break

    asyncio.create_task(consume())
    await asyncio.sleep(0.3)


async def main():
    # await case_a_basic()
    # await case_b_reconnect()
    # await case_c_heartbeat()
    await case_d_buffer_overflow()


if __name__ == "__main__":
    asyncio.run(main())