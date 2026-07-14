"""Hard wall-clock deadlines for synchronous network operations."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TypeVar

_T = TypeVar("_T")


class RequestDeadlineExceeded(TimeoutError):
    """Raised when a synchronous operation exceeds its wall-clock budget."""


def run_with_deadline(  # noqa: UP047 - production runtime remains Python 3.11
    operation: Callable[[], _T],
    *,
    timeout_seconds: float,
    label: str,
    cancel: Callable[[], None] | None = None,
) -> _T:
    """Run ``operation`` without allowing socket progress to renew its deadline.

    Standard urllib/httpx timeouts apply to individual socket operations.  A
    peer that keeps producing small chunks can therefore keep a synchronous
    call alive indefinitely.  This boundary uses a daemon worker so the caller
    regains control at the configured wall-clock deadline.  ``cancel`` is
    best-effort and also daemonized so transport cleanup cannot extend that
    deadline.
    """

    timeout = max(0.01, float(timeout_seconds))
    completed = threading.Event()
    result: list[_T] = []
    errors: list[BaseException] = []

    def invoke() -> None:
        try:
            result.append(operation())
        except BaseException as exc:  # noqa: BLE001 - re-raise on the caller thread
            errors.append(exc)
        finally:
            completed.set()

    worker = threading.Thread(
        target=invoke,
        name="costflow-request-deadline",
        daemon=True,
    )
    worker.start()
    if not completed.wait(timeout):
        if cancel is not None:
            threading.Thread(
                target=_best_effort_cancel,
                args=(cancel,),
                name="costflow-request-cancel",
                daemon=True,
            ).start()
        raise RequestDeadlineExceeded(f"{label} timed out after {timeout:.2f}s")
    if errors:
        raise errors[0]
    return result[0]


def _best_effort_cancel(cancel: Callable[[], None]) -> None:
    try:
        cancel()
    except Exception:
        pass


__all__ = ["RequestDeadlineExceeded", "run_with_deadline"]
