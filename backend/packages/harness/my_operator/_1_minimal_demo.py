# scripts/harness_minimal_demo.py
"""
脱离 HTTP 服务的最小 Harness demo。
跑法:  PYTHONPATH=backend uv run python scripts/harness_minimal_demo.py
"""
import asyncio
from deerflow.client import DeerFlowClient


async def main():
    client = DeerFlowClient()

    # 1. 看看 Harness 默认装了哪些能力（不需要 HTTP，是嵌入式 SDK）
    print("=== Models ===", client.list_models())
    print("=== Skills ===", client.list_skills())

    # 2. 跑一轮带流式的对话,thread_id 是 Harness "工位" 的标识
    print("\n=== Chat 流式输出 ===")
    for event in client.stream(
            "帮我创建一个叫游戏测试的 agent，专门测试2d游戏的各个功能模块，模拟真人测试，无需关注底层引擎",
            thread_id="demo-thread-002",
    ):
        # if event.type == "values":
        #     # print("STATE keys:", list(event.data.keys()))
        #     # print("artifacts:", event.data.get("artifacts"))
        #     print("Role:"+event.data.get("messages")[0].get("type"))
        #     print("Msg:"+event.data.get("messages")[0].get("content"))

        if event.type == "messages-tuple":
            data = event.data
            if data.get("type") == "ai":
                # delta 文本(注意:这是增量,不是全量,需自己拼)
                print(data.get("content", ""), end="", flush=True)
            elif data.get("type") == "tool":
                # 工具结果(完整,不是 delta)
                print(f"\n[TOOL] {data.get('name')} → {data.get('content')[:120]}...")
        elif event.type == "end":
            print(f"\n=== END usage={event.data.get('usage')} ===")

    # for event in client.stream(
    #         "刚才你做了什么？",
    #         thread_id="demo-thread-001",
    # ):
    #     if event.type == "messages-tuple":
    #         data = event.data
    #         if data.get("type") == "ai":
    #             # delta 文本(注意:这是增量,不是全量,需自己拼)
    #             print(data.get("content", ""), end="", flush=True)
    #         elif data.get("type") == "tool":
    #             # 工具结果(完整,不是 delta)
    #             print(f"\n[TOOL] {data.get('name')} → {data.get('content')[:120]}...")
    #     elif event.type == "end":
    #         print(f"\n=== END usage={event.data.get('usage')} ===")


if __name__ == "__main__":
    asyncio.run(main())