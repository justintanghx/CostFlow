"""Bounded event-loop responsiveness measurements for the cloud desktop runtime."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class UiEventLoopGapStats:
    """One immutable event-loop gap summary in milliseconds."""

    sample_count: int
    p95_ms: float
    maximum_ms: float
    p95_limit_ms: float
    maximum_limit_ms: float
    within_budget: bool


class UiEventLoopGapProbe:
    """Record timer intervals without I/O and report the 2.2.2 hard gates."""

    def __init__(
        self,
        *,
        p95_limit_ms: float = 50,
        maximum_limit_ms: float = 150,
        max_samples: int = 2048,
    ) -> None:
        self._p95_limit_ms = float(p95_limit_ms)
        self._maximum_limit_ms = float(maximum_limit_ms)
        self._samples: deque[float] = deque(maxlen=max(1, int(max_samples)))
        self._previous: float | None = None
        self._lock = threading.Lock()

    def record(self, now: float | None = None) -> None:
        """Record one event-loop timer tick using a monotonic timestamp."""
        observed = time.perf_counter() if now is None else float(now)
        with self._lock:
            if self._previous is not None:
                self._samples.append(max(0.0, (observed - self._previous) * 1000))
            self._previous = observed

    def reset(self) -> None:
        with self._lock:
            self._samples.clear()
            self._previous = None

    def snapshot(self) -> UiEventLoopGapStats:
        with self._lock:
            samples = tuple(self._samples)
        if not samples:
            p95_ms = 0.0
            maximum_ms = 0.0
        else:
            ordered = sorted(samples)
            nearest_rank = max(1, math.ceil(0.95 * len(ordered)))
            p95_ms = ordered[nearest_rank - 1]
            maximum_ms = ordered[-1]
        return UiEventLoopGapStats(
            sample_count=len(samples),
            p95_ms=p95_ms,
            maximum_ms=maximum_ms,
            p95_limit_ms=self._p95_limit_ms,
            maximum_limit_ms=self._maximum_limit_ms,
            within_budget=(
                p95_ms <= self._p95_limit_ms
                and maximum_ms <= self._maximum_limit_ms
            ),
        )


__all__ = ["UiEventLoopGapProbe", "UiEventLoopGapStats"]
