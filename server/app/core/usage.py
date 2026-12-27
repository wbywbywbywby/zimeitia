"""每次节点执行独立收集用量，节点内并发的模型调用共享同一份列表。"""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar

token_counts = ContextVar[list[int | None] | None]("token_counts", default=None)
stream_preview = ContextVar[Callable[[str], Awaitable[None]] | None]("stream_preview", default=None)


def record_usage(data: dict) -> None:
    counts = token_counts.get()
    if counts is None:
        return
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        counts.append(None)
        return
    total = usage.get("total_tokens")
    if total is None:
        for first, second in [("prompt_tokens", "completion_tokens"), ("input_tokens", "output_tokens")]:
            if isinstance(usage.get(first), int) and isinstance(usage.get(second), int):
                total = usage[first] + usage[second]
                break
    counts.append(total if isinstance(total, int) and total >= 0 else None)
