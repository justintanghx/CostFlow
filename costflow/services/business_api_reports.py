"""Desktop helpers for storing generated reports in the business API."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .business_api_client import build_business_api_client_from_cloud
from .business_api_read_models import business_api_read_models_enabled

if TYPE_CHECKING:
    from .cloud import CloudClient


@dataclass(frozen=True)
class ReportSnapshotPushResult:
    report_id: str
    report_type: str
    title: str
    snapshot_version: str
    generated_at: str
    generated_by: str
    scope_type: str
    scope_key: str
    project_ids: tuple[str, ...]
    source_snapshot_versions: dict[str, str]
    payload: dict[str, Any]


@dataclass(frozen=True)
class ReportSnapshotSummaryResult:
    report_id: str
    report_type: str
    title: str
    snapshot_version: str
    generated_at: str
    generated_by: str
    scope_type: str
    scope_key: str
    project_ids: tuple[str, ...]
    source_snapshot_versions: dict[str, str]


@dataclass(frozen=True)
class ReportSnapshotHistoryResult:
    items: tuple[ReportSnapshotSummaryResult, ...]
    limit: int
    offset: int
    has_more: bool
    from_installed_edition: bool = False


def _snapshot_meta(response: dict[str, Any]) -> dict[str, Any]:
    return {
        "report_id": str(response.get("report_id") or ""),
        "report_type": str(response.get("report_type") or ""),
        "title": str(response.get("title") or ""),
        "snapshot_version": str(response.get("snapshot_version") or ""),
        "generated_at": str(response.get("generated_at") or ""),
        "generated_by": str(response.get("generated_by") or ""),
        "scope_type": str(response.get("scope_type") or ""),
        "scope_key": str(response.get("scope_key") or ""),
        "project_ids": [str(project_id) for project_id in response.get("project_ids") or []],
        "source_snapshot_versions": {
            str(key): str(value)
            for key, value in dict(response.get("source_snapshot_versions") or {}).items()
        },
    }


def _decorate_payload(response: dict[str, Any]) -> dict[str, Any]:
    payload = dict(response.get("payload") or {})
    payload["report_snapshot_meta"] = _snapshot_meta(response)
    return payload


def _result_from_response(response: dict[str, Any]) -> ReportSnapshotPushResult:
    return ReportSnapshotPushResult(
        report_id=str(response.get("report_id") or ""),
        report_type=str(response.get("report_type") or ""),
        title=str(response.get("title") or ""),
        snapshot_version=str(response.get("snapshot_version") or ""),
        generated_at=str(response.get("generated_at") or ""),
        generated_by=str(response.get("generated_by") or ""),
        scope_type=str(response.get("scope_type") or ""),
        scope_key=str(response.get("scope_key") or ""),
        project_ids=tuple(str(project_id) for project_id in response.get("project_ids") or []),
        source_snapshot_versions={
            str(key): str(value)
            for key, value in dict(response.get("source_snapshot_versions") or {}).items()
        },
        payload=_decorate_payload(response),
    )


def _summary_from_response(response: dict[str, Any]) -> ReportSnapshotSummaryResult:
    return ReportSnapshotSummaryResult(
        report_id=str(response.get("report_id") or ""),
        report_type=str(response.get("report_type") or ""),
        title=str(response.get("title") or ""),
        snapshot_version=str(response.get("snapshot_version") or ""),
        generated_at=str(response.get("generated_at") or ""),
        generated_by=str(response.get("generated_by") or ""),
        scope_type=str(response.get("scope_type") or ""),
        scope_key=str(response.get("scope_key") or ""),
        project_ids=tuple(str(project_id) for project_id in response.get("project_ids") or []),
        source_snapshot_versions={
            str(key): str(value)
            for key, value in dict(response.get("source_snapshot_versions") or {}).items()
        },
    )


def collect_report_source_snapshot_versions(report: dict[str, Any]) -> dict[str, str]:
    out = {
        str(key): str(value)
        for key, value in dict(report.get("source_snapshot_versions") or {}).items()
        if str(key).strip() and str(value).strip()
    }
    for index, project in enumerate(report.get("projects") or []):
        snapshot = dict(project.get("snapshot") or {})
        project_id = str(snapshot.get("project_id") or project.get("project_id") or "").strip()
        prefix = project_id or f"project_{index}"
        meta = dict(project.get("snapshot_meta") or {})
        current_id = str(meta.get("current_snapshot_id") or "").strip()
        previous_id = str(meta.get("previous_snapshot_id") or "").strip()
        captured_budget_version = str(meta.get("budget_version_id") or "").strip()
        override_budget_version = str(meta.get("budget_version_override_id") or "").strip()
        if current_id:
            out[f"cost_snapshot:{prefix}:current"] = current_id
        if previous_id:
            out[f"cost_snapshot:{prefix}:previous"] = previous_id
        if captured_budget_version:
            out[f"budget_version:{prefix}:captured"] = captured_budget_version
        if override_budget_version:
            out[f"budget_version:{prefix}:override"] = override_budget_version
    return out


def push_report_snapshot_to_business_api(
    db,
    cloud: CloudClient | None,
    *,
    report_type: str,
    title: str,
    report: dict[str, Any],
    project_ids: list[str] | tuple[str, ...],
    scope_type: str | None = None,
    scope_key: str | None = None,
) -> ReportSnapshotPushResult | None:
    if not business_api_read_models_enabled(db):
        return None
    client = build_business_api_client_from_cloud(db, cloud)
    if not client.is_available():
        return None
    clean_project_ids = tuple(str(project_id) for project_id in project_ids if str(project_id))
    payload = {
        "report_type": str(report_type or "dynamic"),
        "title": str(title or ""),
        "scope_type": str(scope_type or ("multi" if len(clean_project_ids) > 1 else "project")),
        "scope_key": str(scope_key or ",".join(clean_project_ids)),
        "project_ids": list(clean_project_ids),
        "generated_at": str(report.get("generated_at") or ""),
        "source_snapshot_versions": collect_report_source_snapshot_versions(report),
        "payload": dict(report or {}),
    }
    response = client.generate_report_snapshot(payload)
    return _result_from_response(response)


def load_report_snapshot_from_business_api(
    db,
    cloud: CloudClient | None,
    *,
    report_id: str,
    runtime=None,
) -> ReportSnapshotPushResult | None:
    reader = getattr(runtime, "read_installed_report", None)
    if callable(reader):
        local = reader(report_id)
        if local is not None:
            return _result_from_response(local)
        if getattr(runtime, "offline_read_identity", None):
            return None
    if not business_api_read_models_enabled(db):
        return None
    client = build_business_api_client_from_cloud(db, cloud)
    if not client.is_available():
        return None
    response = client.read_report_snapshot(report_id)
    return _result_from_response(response)


def load_report_snapshot_history_from_business_api(
    db,
    cloud: CloudClient | None,
    *,
    report_type: str = "",
    project_ids: list[str] | tuple[str, ...] = (),
    scope_type: str = "",
    scope_key: str = "",
    limit: int = 50,
    offset: int = 0,
    runtime=None,
) -> ReportSnapshotHistoryResult | None:
    reader = getattr(runtime, "read_installed_report", None)
    if callable(reader):
        local = reader()
        if local is not None:
            selected = set(project_ids)
            matches = [entry for entry in local
                       if (not report_type or entry["report_type"] == report_type)
                       and (not scope_type or entry["scope_type"] == scope_type)
                       and (not scope_key or entry["scope_key"] == scope_key)
                       and selected.issubset(entry["project_ids"])]
            limit, offset = max(1, min(int(limit or 50), 200)), max(0, int(offset or 0))
            return ReportSnapshotHistoryResult(tuple(_summary_from_response(r) for r in matches[offset:offset+limit]),
                                               limit, offset, len(matches) > offset+limit, from_installed_edition=True)
        if getattr(runtime, "offline_read_identity", None):
            return None
    if not business_api_read_models_enabled(db):
        return None
    client = build_business_api_client_from_cloud(db, cloud)
    if not client.is_available():
        return None
    response = client.list_report_snapshots(
        report_type=report_type,
        project_ids=tuple(str(project_id) for project_id in project_ids if str(project_id)),
        scope_type=scope_type,
        scope_key=scope_key,
        limit=limit,
        offset=offset,
    )
    return ReportSnapshotHistoryResult(
        items=tuple(_summary_from_response(item) for item in response.get("items") or []),
        limit=int(response.get("limit") or limit),
        offset=int(response.get("offset") or offset),
        has_more=bool(response.get("has_more")),
    )


def report_snapshot_extra(result: ReportSnapshotPushResult | None) -> dict[str, Any]:
    if result is None:
        return {}
    return {
        "business_report_snapshot": {
            "report_id": result.report_id,
            "report_type": result.report_type,
            "title": result.title,
            "snapshot_version": result.snapshot_version,
            "generated_at": result.generated_at,
            "generated_by": result.generated_by,
            "scope_type": result.scope_type,
            "scope_key": result.scope_key,
            "project_ids": list(result.project_ids),
            "source_snapshot_versions": dict(result.source_snapshot_versions),
        }
    }
