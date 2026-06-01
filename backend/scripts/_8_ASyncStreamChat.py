"""
跑法: PYTHONPATH=backend uv run python scripts/deerflow_stream_events_demo.py

观察 DeerFlowClient.stream() 的 6 种事件形状.
"""
from collections import Counter
from deerflow.client import DeerFlowClient


def main():
    client = DeerFlowClient()
    counter = Counter()
    payload_samples: dict[str, dict] = {}

    print("\n=== Real chat stream — 计数 + 第一例 payload ===")
    for ev in client.stream(
            "请用 写一段bash脚本，查看端口8080是否被占用，并把结果告诉我。 关键约束：一定要运行这个bash，不要自己思考得出的结果！", thread_id="stream-shape-demo"
    ):
        # 进一步细分 messages-tuple 的子类型
        kind = ev.type
        if kind == "messages-tuple":
            subtype = ev.data.get("type")
            if subtype == "ai":
                if "tool_calls" in ev.data:
                    kind = "messages-tuple/ai+tool_calls"
                elif "additional_kwargs" in ev.data:
                    kind = "messages-tuple/ai+additional_kwargs"
                else:
                    kind = "messages-tuple/ai+text"
            elif subtype == "tool":
                kind = "messages-tuple/tool"

        counter[kind] += 1
        if kind not in payload_samples:
            payload_samples[kind] = dict(ev.data) if isinstance(ev.data, dict) else {"_raw": str(ev.data)[:200]}

    print("\n=== 事件类型计数 ===")
    for kind, n in counter.most_common():
        print(f"  {kind:<40} ×{n}")

    print("\n=== 每种第一例 payload 抠出来看 ===")
    for kind, sample in payload_samples.items():
        compact = {k: (str(v)[:80] + "..." if len(str(v)) > 80 else v) for k, v in sample.items()}
        print(f"  {kind}:")
        for k, v in compact.items():
            print(f"      {k}: {v}")


if __name__ == "__main__":
    main()