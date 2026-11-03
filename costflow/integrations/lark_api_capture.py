"""Bounded full-table Bitable v1 capture into caller-owned, unpublished staging."""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from costflow.integrations.lark_api_registry import BitableTarget


class CaptureError(ValueError):
    """Sanitized terminal capture failure; staged rows must never be published."""


@dataclass(frozen=True)
class CaptureLimits:
    max_pages: int = 1000
    max_records: int = 100_000
    max_bytes: int = 250 * 1024 * 1024
    max_record_bytes: int = 1024 * 1024
    max_seconds: float = 1800

    def __post_init__(self):
        counts = (self.max_pages, self.max_records, self.max_bytes, self.max_record_bytes)
        if any(type(value) is not int or value <= 0 for value in counts):
            raise ValueError("invalid_capture_limits")
        if (
            type(self.max_seconds) not in (int, float)
            or not math.isfinite(self.max_seconds)
            or self.max_seconds <= 0
        ):
            raise ValueError("invalid_capture_limits")


@dataclass(frozen=True)
class PageReceipt:
    page: int
    records: int
    new_records: int
    content_hash: str


@dataclass(frozen=True)
class TableCapture:
    """Capture evidence only, not schema/financial validation or publication."""

    target: BitableTarget
    unique_count: int
    duplicate_count: int
    provider_total: int | None
    semantic_hash: str
    pages: tuple[PageReceipt, ...]
    started_at: datetime
    finished_at: datetime
    state: str = "captured"
    deletion_authorized: bool = False


def _json(value: Any) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise CaptureError("invalid_record_value") from None


class _TableTraversal:
    """One validation state machine shared by sync and async capture drivers."""

    def __init__(self, target, limits, cancelled):
        self.target, self.limits, self.cancelled = target, limits, cancelled
        self.started_at, self.started = datetime.now(UTC), time.monotonic()
        self.seen: dict[str, str] = {}
        self.cursors: set[str] = set()
        self.pages: list[PageReceipt] = []
        self.cursor = self.expected_total = None
        self.byte_count = self.duplicate_count = 0
        self.done = False

    def check_active(self):
        if self.cancelled():
            raise CaptureError("capture_cancelled")
        if time.monotonic() - self.started >= self.limits.max_seconds:
            raise CaptureError("capture_timeout")

    def request(self):
        self.check_active()
        if self.done or len(self.pages) >= self.limits.max_pages:
            raise CaptureError("page_limit_exceeded")
        params = {"page_size": 500}
        if self.cursor is not None:
            params["page_token"] = self.cursor
        return params

    def accept(self, envelope, stage_record):
        self.check_active()
        if not isinstance(envelope, dict) or type(envelope.get("code")) is not int:
            raise CaptureError("invalid_response_envelope")
        if envelope["code"] != 0:
            raise CaptureError("provider_rejected")
        data = envelope.get("data")
        if not isinstance(data, dict) or type(data.get("has_more")) is not bool:
            raise CaptureError("invalid_page_metadata")
        items = data.get("items")
        if not isinstance(items, list) or len(items) > 500:
            raise CaptureError("invalid_page_items")
        if "total" in data:
            total = data["total"]
            if type(total) is not int or total < 0:
                raise CaptureError("invalid_total")
            if self.expected_total is not None and self.expected_total != total:
                raise CaptureError("source_total_changed")
            self.expected_total = total
        next_cursor = data.get("page_token")
        if data["has_more"]:
            if not isinstance(next_cursor, str) or not next_cursor or len(next_cursor) > 8192:
                raise CaptureError("missing_cursor")
            if next_cursor in self.cursors:
                raise CaptureError("repeated_cursor")
            if not items:
                raise CaptureError("empty_nonterminal_page")
        page_hash = hashlib.sha256()
        new_records = 0
        for record in items:
            self.check_active()
            if not isinstance(record, dict) or not isinstance(record.get("fields"), dict):
                raise CaptureError("invalid_record")
            record_id = record.get("record_id")
            try:
                self.target.record_identity(record_id)
            except ValueError:
                raise CaptureError("invalid_record_identity") from None
            encoded = _json(record)
            self.byte_count += len(encoded)
            if (
                len(encoded) > self.limits.max_record_bytes
                or self.byte_count > self.limits.max_bytes
            ):
                raise CaptureError("capture_byte_limit_exceeded")
            digest = hashlib.sha256(_json(record["fields"])).hexdigest()
            page_hash.update(_json([record_id, digest]))
            if record_id in self.seen:
                if self.seen[record_id] != digest:
                    raise CaptureError("conflicting_duplicate")
                self.duplicate_count += 1
                continue
            if len(self.seen) >= self.limits.max_records:
                raise CaptureError("record_limit_exceeded")
            try:
                stage_record(json.loads(encoded))
            except Exception:
                raise CaptureError("staging_failed") from None
            self.seen[record_id] = digest
            new_records += 1
        self.pages.append(
            PageReceipt(len(self.pages) + 1, len(items), new_records, page_hash.hexdigest())
        )
        self.done = not data["has_more"]
        if not self.done:
            self.cursors.add(next_cursor)
            self.cursor = next_cursor

    def result(self):
        self.check_active()
        if not self.done:
            raise CaptureError("capture_incomplete")
        if self.expected_total is not None and len(self.seen) != self.expected_total:
            raise CaptureError("count_mismatch")
        digest = hashlib.sha256()
        for record_id in sorted(self.seen):
            digest.update(_json([self.target.record_identity(record_id), self.seen[record_id]]))
        self.check_active()
        return TableCapture(
            self.target,
            len(self.seen),
            self.duplicate_count,
            self.expected_total,
            digest.hexdigest(),
            tuple(self.pages),
            self.started_at,
            datetime.now(UTC),
        )


def capture_table(
    target: BitableTarget,
    search: Callable[..., dict],
    stage_record: Callable[[dict], None],
    *,
    limits: CaptureLimits = CaptureLimits(),
    cancelled: Callable[[], bool] = lambda: False,
) -> TableCapture:
    """Capture to unpublished staging; only a returned receipt completes traversal.

    Transport owns authorized HTTP, response bounds, timeouts and bounded retries.
    Partial sink writes must remain invisible on any failure. A capture is not an
    atomic provider snapshot and does not authorize deletion or publication.
    """
    state = _TableTraversal(target, limits, cancelled)
    while not state.done:
        params = state.request()
        try:
            envelope = search(target.search_url, params=params, body={})
        except Exception:
            raise CaptureError("transport_failed") from None
        state.accept(envelope, stage_record)
    return state.result()


async def capture_table_async(
    target: BitableTarget,
    search: Callable[..., Awaitable[dict]],
    stage_page: Callable[..., Awaitable[None]],
    *,
    limits: CaptureLimits = CaptureLimits(),
    cancelled: Callable[[], bool] = lambda: False,
) -> TableCapture:
    """Use the same traversal validation and await each durable page write."""
    state = _TableTraversal(target, limits, cancelled)
    while not state.done:
        params = state.request()
        try:
            envelope = await search(target.search_url, params=params, body={})
        except Exception:
            raise CaptureError("transport_failed") from None
        state.accept(envelope, lambda row: None)
        try:
            await stage_page(
                len(state.pages),
                params.get("page_token"),
                json.loads(_json(envelope)),
                state.pages[-1],
            )
        except CaptureError:
            raise
        except Exception:
            raise CaptureError("staging_failed") from None
    return state.result()
