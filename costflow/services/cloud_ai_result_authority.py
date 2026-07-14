"""Cloud-authoritative persistence for shared AI cost-analysis results.

The desktop may read a user-selected attachment, but shared records, cost-code
authority, AI result lifecycle and split application stay behind ``CloudRuntime``.
In particular, the client never builds or submits ``split_row`` hierarchy: the
``apply_ai_cost_analysis`` server job owns that atomic domain transition.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from costflow.cost_code import CostCodeEntry, CostCodeIndex, classify_level

AI_RESULT_VIEW_KEY = "ai_cost_analysis"
AI_APPLY_JOB_TYPE = "apply_ai_cost_analysis"
COST_CODE_VIEW_KEY = "cost_code_dict"


@dataclass(frozen=True)
class AuthoritativeAIFlowRecord:
    """Record-shaped adapter over one already verified cloud grid row."""

    record_id: int
    values: Mapping[str, Any]

    def get(self, key: str, default: Any = "") -> Any:
        return self.values.get(key, default)

    @property
    def derived(self) -> dict[str, Any]:
        value = self.values.get("derived")
        return dict(value) if isinstance(value, Mapping) else {}


@dataclass(frozen=True)
class CloudAIApplyOutcome:
    analysis_revision: str
    output_revision: str
    status: Any


def build_ai_result_mutation(
    factory,
    *,
    analysis_id: str,
    expected_revision: str,
    record_id: int,
    project_id: str,
    rows: list[dict[str, Any]],
    result: Mapping[str, Any],
    created_by: str,
):
    """Build one pending AI result mutation; application remains a server job."""

    clean_id = _required_text(analysis_id, "analysis_id")
    clean_revision = _required_text(expected_revision, "expected_revision")
    operation_id = uuid.uuid4().hex
    payload = {
        "id": clean_id,
        "record_id": int(record_id),
        "project_id": str(project_id or "").strip(),
        "status": "pending",
        "reported_total": _number(result.get("total")),
        "rows_json": [dict(row) for row in rows],
        "advice": str(result.get("advice") or ""),
        "warnings_json": _mapping(result.get("warnings")),
        "created_by": str(created_by or "").strip(),
    }
    return factory(
        operation="upsert",
        entity_type="ai_cost_analysis",
        entity_id=clean_id,
        field_key="",
        expected_revision=clean_revision,
        payload=payload,
        idempotency_key=operation_id,
        client_mutation_id=operation_id,
    )


def build_ai_discard_mutation(
    factory,
    *,
    analysis_id: str,
    expected_revision: str,
):
    clean_id = _required_text(analysis_id, "analysis_id")
    clean_revision = _required_text(expected_revision, "expected_revision")
    operation_id = uuid.uuid4().hex
    return factory(
        operation="delete",
        entity_type="ai_cost_analysis",
        entity_id=clean_id,
        field_key="",
        expected_revision=clean_revision,
        payload={"id": clean_id},
        idempotency_key=operation_id,
        client_mutation_id=operation_id,
    )


class CloudAIResultAuthority:
    """Synchronous deep module executed by a background worker in desktop UI."""

    TERMINAL = frozenset({"succeeded", "failed", "cancelled", "dead"})

    def __init__(self, runtime, *, poll_interval_seconds: float = 0.1) -> None:
        self._runtime = runtime
        self._poll_interval = max(0.0, min(float(poll_interval_seconds), 0.5))

    def load(self, scope):
        self._ensure_ready()
        return self._runtime.load_authoritative_snapshot(scope)

    def persist(self, command):
        self._ensure_ready()
        _reject_split_command(command)
        return self._runtime.submit_mutation(command)

    def persist_many(self, commands) -> tuple[Any, ...]:
        self._ensure_ready()
        results = []
        for command in commands:
            _reject_split_command(command)
            results.append(self._runtime.submit_mutation(command))
        return tuple(results)

    def apply(
        self,
        command,
        *,
        scope,
        job_factory,
        stop_event: threading.Event | None = None,
    ) -> CloudAIApplyOutcome:
        """Persist reviewed rows, then let the server atomically apply them."""

        mutation_result = self.persist(command)
        analysis_revision = _required_text(
            getattr(mutation_result, "revision", ""),
            "authoritative analysis revision",
        )
        operation_id = uuid.uuid4().hex
        job = job_factory(
            job_type=AI_APPLY_JOB_TYPE,
            scope=scope,
            payload={
                "analysis_id": str(getattr(command, "entity_id", "") or ""),
                "expected_analysis_revision": analysis_revision,
            },
            idempotency_key=operation_id,
            client_job_id=operation_id,
        )
        status = self._runtime.start_job(job)
        while True:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("cloud AI apply was cancelled")
            state = str(getattr(status, "status", "") or "").casefold()
            if state in self.TERMINAL:
                if state != "succeeded":
                    raise RuntimeError(
                        f"cloud AI apply job {getattr(status, 'job_id', '')} ended as {state}"
                    )
                return CloudAIApplyOutcome(
                    analysis_revision=analysis_revision,
                    output_revision=str(getattr(status, "output_revision", "") or ""),
                    status=status,
                )
            if stop_event is not None:
                if stop_event.wait(self._poll_interval):
                    raise RuntimeError("cloud AI apply was cancelled")
            elif self._poll_interval:
                time.sleep(self._poll_interval)
            status = self._runtime.observe_job(str(getattr(status, "job_id", "") or ""))

    def _ensure_ready(self) -> None:
        ready = self._runtime.ensure_session_ready()
        if not bool(getattr(ready, "active", False)):
            raise RuntimeError("active cloud session is required")


def pending_entries_from_snapshot(snapshot) -> list[dict[str, Any]]:
    """Normalize pending rows from a verified AI-result snapshot for the dialog."""

    entries = []
    for raw in _snapshot_rows(snapshot, expected_view_key=AI_RESULT_VIEW_KEY):
        values = _row_values(raw)
        if str(values.get("status") or "").casefold() != "pending":
            continue
        record_id = _integer(values.get("record_id"))
        warnings = _json_mapping(values.get("warnings_json"))
        out_of_dict = _integer(warnings.get("out_of_dict"))
        warning_bits = []
        if out_of_dict:
            warning_bits.append(f"{out_of_dict} rows need manual cost-code review")
        if warnings.get("bad_json"):
            warning_bits.append("AI response parse warning")
        entries.append(
            {
                "id": str(values.get("id") or raw.get("entity_id") or raw.get("row_key") or ""),
                "record_id": record_id,
                "revision": str(raw.get("row_revision", values.get("revision", "")) or ""),
                "label": f"Flow {record_id}",
                "request_no": "",
                "desc": "",
                "payee": "",
                "flow_amount": None,
                "total": _number(values.get("reported_total")),
                "status": "pending",
                "advice": str(values.get("advice") or ""),
                "warn_text": " · ".join(warning_bits),
                "rows": _json_rows(values.get("rows_json")),
                "warnings": warnings,
                "project_id": str(values.get("project_id") or ""),
            }
        )
    return entries


def cost_code_index_from_snapshot(snapshot) -> CostCodeIndex:
    """Build the AI matcher index only from a verified cloud dictionary snapshot."""

    entries = []
    for sort_index, raw in enumerate(
        _snapshot_rows(snapshot, expected_view_key=COST_CODE_VIEW_KEY)
    ):
        values = _row_values(raw)
        code = str(values.get("code") or values.get("ccd_code") or "").strip()
        if not code:
            continue
        entries.append(
            CostCodeEntry(
                code=code,
                description=str(values.get("description") or values.get("ccd_desc") or ""),
                desc_zh=str(values.get("desc_zh") or values.get("ccd_desc_zh") or ""),
                scope_en=str(values.get("scope_en") or values.get("ccd_scope_en") or ""),
                scope_zh=str(values.get("scope_zh") or values.get("ccd_scope_zh") or ""),
                level=_integer(values.get("level"), default=classify_level(code)),
                sort_index=_integer(values.get("sort_order"), default=sort_index),
            )
        )
    entries.sort(key=lambda item: (item.sort_index, item.code))
    return CostCodeIndex(entries)


def _snapshot_rows(snapshot, *, expected_view_key: str) -> list[dict[str, Any]]:
    manifest = getattr(snapshot, "manifest", None)
    scope = getattr(manifest, "scope", None) or getattr(snapshot, "scope", None)
    actual_view = str(getattr(scope, "view_key", "") or "")
    payload = getattr(snapshot, "payload", None)
    if payload is None and isinstance(snapshot, Mapping):
        payload = snapshot
    if isinstance(payload, Mapping):
        actual_view = actual_view or str(payload.get("view_key") or "")
        rows = payload.get("rows")
    else:
        rows = getattr(snapshot, "rows", None)
    if actual_view != expected_view_key:
        raise ValueError(
            f"expected verified {expected_view_key!r} snapshot, got {actual_view!r}"
        )
    if not isinstance(rows, (list, tuple)) or any(not isinstance(row, Mapping) for row in rows):
        raise ValueError("verified cloud snapshot rows are malformed")
    return [dict(row) for row in rows]


def _row_values(row: Mapping[str, Any]) -> dict[str, Any]:
    values = row.get("values")
    return dict(values) if isinstance(values, Mapping) else dict(row)


def _json_rows(value: Any) -> list[dict[str, Any]]:
    parsed = _json_value(value, default=[])
    if not isinstance(parsed, list):
        return []
    return [dict(row) for row in parsed if isinstance(row, Mapping)]


def _json_mapping(value: Any) -> dict[str, Any]:
    parsed = _json_value(value, default={})
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def _json_value(value: Any, *, default: Any) -> Any:
    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default
    return default


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _integer(value: Any, *, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _required_text(value: Any, name: str) -> str:
    clean = str(value or "").strip()
    if not clean:
        raise ValueError(f"{name} is required")
    return clean


def _reject_split_command(command) -> None:
    if str(getattr(command, "entity_type", "") or "") == "split_row":
        raise ValueError("desktop AI authority must never submit split-row hierarchy")


__all__ = [
    "AI_APPLY_JOB_TYPE",
    "AI_RESULT_VIEW_KEY",
    "AuthoritativeAIFlowRecord",
    "CloudAIApplyOutcome",
    "CloudAIResultAuthority",
    "build_ai_discard_mutation",
    "build_ai_result_mutation",
    "cost_code_index_from_snapshot",
    "pending_entries_from_snapshot",
]
