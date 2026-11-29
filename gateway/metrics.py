"""End-to-end latency per class (job created -> result received), for the report.

Both times are taken on the gateway's clock, so clock differences between the
devices do not distort the numbers.
"""

from __future__ import annotations

import math
import threading
from collections import defaultdict

from common.schemas import PRIORITY_ORDER, Result, ResultStatus


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..100) of a non-empty list."""
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, math.ceil(q / 100 * len(ordered)) - 1))
    return ordered[k]


class Metrics:
    def __init__(self):
        self._lock = threading.Lock()
        self._latency: dict[str, list[float]] = defaultdict(list)
        self._failed: dict[str, int] = defaultdict(int)

    def record(self, result: Result, received_at: float) -> float:
        latency = received_at - result.created_at
        with self._lock:
            if result.status == ResultStatus.DONE:
                self._latency[result.priority.value].append(latency)
            elif result.status == ResultStatus.FAILED:
                self._failed[result.priority.value] += 1
        return latency

    def reset(self) -> None:
        with self._lock:
            self._latency.clear()
            self._failed.clear()

    def summary(self) -> dict[str, dict]:
        out = {}
        with self._lock:
            for p in PRIORITY_ORDER:
                xs = self._latency.get(p.value, [])
                out[p.value] = {
                    "done": len(xs),
                    "failed": self._failed.get(p.value, 0),
                    "p50_s": round(percentile(xs, 50), 2) if xs else None,
                    "p95_s": round(percentile(xs, 95), 2) if xs else None,
                    "max_s": round(max(xs), 2) if xs else None,
                }
        return out
