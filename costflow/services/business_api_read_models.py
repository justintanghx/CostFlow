"""Desktop-side helpers for business API read-model adoption.

Production desktop reads use the business API by default.  The legacy SQLite
presenters remain available only when an explicit recovery/test override turns
the API read-model mode off; API failures never opt into that override.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from costflow.db import OffProcessCostDAO, SettingsDAO
from costflow.loader import (
    _clean,
    _is_empty_request_no,
    _parse_payment_date,
    stable_record_id_from_flow_row,
)
from costflow.master_data_sync import load_projects_from_db, load_vendors_from_db
from costflow.project_map import ProjectIndex, VendorIndex, make_project, make_vendor
from costflow.schema import COLUMN_KEYS, DESC_TO_SW_COPIES, Record, build_record_key
from costflow.services.project_views import (
    CostSummaryFilter,
    CostSummaryPresenter,
    FormulaLineage,
    PresentedRow,
    PresentedView,
    ProjectInfoPresenter,
)

from .business_api_client import BusinessApiError, build_business_api_client_from_cloud
from .business_api_read_cache import BusinessApiReadCache, ReadCacheKey

if TYPE_CHECKING:
    from .cloud import CloudClient


SETTING_BUSINESS_API_READ_MODELS = "cloud.business_api_read_models"
SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK = "cloud.business_api_allow_local_fallback"
ENV_BUSINESS_API_READ_MODELS = "COSTFLOW_BUSINESS_API_READ_MODELS"
ENV_BUSINESS_API_ALLOW_LOCAL_FALLBACK = "COSTFLOW_BUSINESS_API_ALLOW_LOCAL_FALLBACK"
API_UNAVAILABLE_SOURCE = "api_unavailable"
MASTER_DATA_AFFECTED_READ_MODELS = (
    "projects",
    "vendors",
    "project_info",
    "cost_summary",
    "permissions_self",
)
_READ_CACHES: dict[str, BusinessApiReadCache] = {}


@dataclass(frozen=True)
class MasterIndexReadResult:
    projects: ProjectIndex
    vendors: VendorIndex
    source: str
    snapshot_versions: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ReadModelViewResult:
    view: PresentedView | None
    source: str
    snapshot_version: str = ""


@dataclass(frozen=True)
class EditBusinessPermissionResult:
    allowed: bool
    reason: str
    source: str
    snapshot_version: str = ""


@dataclass(frozen=True)
class OffProcessCostReadResult:
    rows: list[dict[str, Any]]
    source: str
    snapshot_version: str = ""


@dataclass(frozen=True)
class SourceTransactionsReadResult:
    records: list[Record]
    source: str
    snapshot_version: str = ""


def read_model_cache_for_desktop(db) -> BusinessApiReadCache:
    """Return the isolated encrypted cache backing desktop read models."""
    return _read_cache_for(db)


def source_transactions_cache_key_for_desktop(
    cloud: CloudClient | None,
    *,
    source_keys: tuple[str, ...] = (),
    page_size: int = 500,
    cursor: str = "",
) -> ReadCacheKey:
    return _read_cache_key(
        "source_transactions",
        scope=_source_transactions_scope(
            source_keys=source_keys,
            page_size=page_size,
            cursor=cursor,
        ),
        account_id=_cloud_account_id(cloud),
        org_id="local",
    )


def source_transactions_result_from_envelope(
    envelope: dict[str, Any], *, source: str
) -> SourceTransactionsReadResult | None:
    return _source_transactions_from_envelope(envelope, source=source)


def business_api_read_models_enabled(db) -> bool:
    raw = str(os.environ.get(ENV_BUSINESS_API_READ_MODELS, "") or "").strip()
    if raw:
        return raw.casefold() in {"1", "true", "yes", "on"}
    try:
        stored = str(SettingsDAO(db).get(SETTING_BUSINESS_API_READ_MODELS, "1") or "1").strip()
    except Exception:
        stored = "0"
    return stored.casefold() in {"1", "true", "yes", "on"}


def business_api_local_fallback_allowed(db) -> bool:
    raw = str(os.environ.get(ENV_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "") or "").strip()
    if raw:
        return raw.casefold() in {"1", "true", "yes", "on"}
    try:
        stored = str(
            SettingsDAO(db).get(SETTING_BUSINESS_API_ALLOW_LOCAL_FALLBACK, "0") or "0"
        ).strip()
    except Exception:
        stored = "0"
    return stored.casefold() in {"1", "true", "yes", "on"}


def cache_read_model_envelope(
    db,
    read_model: str,
    envelope: dict[str, Any],
    *,
    scope: dict[str, Any] | None = None,
    account_id: str = "local",
    org_id: str = "local",
) -> None:
    key = _read_cache_key(
        read_model,
        scope=scope or _scope_from_envelope(envelope),
        account_id=account_id,
        org_id=org_id,
    )
    _read_cache_for(db).put(key, dict(envelope or {}))


def load_cached_read_model_envelope(
    db,
    read_model: str,
    *,
    scope: dict[str, Any] | None = None,
    account_id: str = "local",
    org_id: str = "local",
) -> dict[str, Any] | None:
    try:
        entry = _read_cache_for(db).get(
            _read_cache_key(read_model, scope=scope, account_id=account_id, org_id=org_id)
        )
    except Exception:
        return None
    return dict(entry.envelope) if entry is not None else None


def invalidate_read_model_cache(
    db,
    read_model: str,
    *,
    scope: dict[str, Any] | None = None,
    account_id: str = "local",
    org_id: str = "local",
) -> None:
    cache = _read_cache_for(db)
    if scope:
        cache.clear(
            _read_cache_key(read_model, scope=scope, account_id=account_id, org_id=org_id)
        )
        return
    cache.clear_all()


def invalidate_all_read_model_caches(db) -> None:
    _read_cache_for(db).clear_all()


def invalidate_read_model_caches_for_refresh_hint(
    db,
    refresh_hint: str,
    *,
    changed: bool,
) -> None:
    if not changed:
        return
    hint = str(refresh_hint or "").strip()
    if not hint or hint == "status_only":
        return
    if hint in {"master_data_changed", "current_row_only"}:
        for read_model in MASTER_DATA_AFFECTED_READ_MODELS:
            invalidate_read_model_cache(db, read_model)
        return
    invalidate_all_read_model_caches(db)


def load_master_indexes_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    fallback_projects: ProjectIndex | None = None,
    fallback_vendors: VendorIndex | None = None,
) -> MasterIndexReadResult:
    account_id = _cloud_account_id(cloud)
    if not business_api_read_models_enabled(db):
        return MasterIndexReadResult(
            projects=_fallback_projects(db, fallback_projects),
            vendors=_fallback_vendors(db, fallback_vendors),
            source="local_db",
        )

    try:
        client = build_business_api_client_from_cloud(db, cloud)
        if client.is_available():
            project_envelope = client.read_projects()
            vendor_envelope = client.read_vendors()
            cache_read_model_envelope(db, "projects", project_envelope, account_id=account_id)
            cache_read_model_envelope(db, "vendors", vendor_envelope, account_id=account_id)
            return MasterIndexReadResult(
                projects=_projects_from_envelope(project_envelope),
                vendors=_vendors_from_envelope(vendor_envelope),
                source="api_live",
                snapshot_versions={
                    "projects": str(project_envelope.get("snapshot_version") or ""),
                    "vendors": str(vendor_envelope.get("snapshot_version") or ""),
                },
            )
    except BusinessApiError as exc:
        print(f"business api master-index read warning: {exc}")
    except Exception as exc:
        print(f"business api master-index unexpected warning: {exc}")

    project_envelope = load_cached_read_model_envelope(db, "projects", account_id=account_id)
    vendor_envelope = load_cached_read_model_envelope(db, "vendors", account_id=account_id)
    if project_envelope and vendor_envelope:
        return MasterIndexReadResult(
            projects=_projects_from_envelope(project_envelope),
            vendors=_vendors_from_envelope(vendor_envelope),
            source="api_cache",
            snapshot_versions={
                "projects": str(project_envelope.get("snapshot_version") or ""),
                "vendors": str(vendor_envelope.get("snapshot_version") or ""),
            },
        )

    if not business_api_local_fallback_allowed(db):
        return MasterIndexReadResult(
            projects=ProjectIndex([]),
            vendors=VendorIndex([]),
            source=API_UNAVAILABLE_SOURCE,
        )
    return MasterIndexReadResult(
        projects=_fallback_projects(db, fallback_projects),
        vendors=_fallback_vendors(db, fallback_vendors),
        source="local_db",
    )


def load_project_info_view_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    fallback_view: PresentedView | None = None,
) -> ReadModelViewResult:
    account_id = _cloud_account_id(cloud)
    enabled = business_api_read_models_enabled(db)
    local_fallback_allowed = business_api_local_fallback_allowed(db)
    local_view = None
    if not enabled or local_fallback_allowed:
        local_view = fallback_view or ProjectInfoPresenter(db).build_view()
    if not enabled:
        return ReadModelViewResult(view=local_view, source="local_db")

    try:
        client = build_business_api_client_from_cloud(db, cloud)
        if client.is_available():
            envelope = client.read_project_info()
            cache_read_model_envelope(db, "project_info", envelope, account_id=account_id)
            return ReadModelViewResult(
                view=_presented_view_from_envelope(envelope),
                source="api_live",
                snapshot_version=str(envelope.get("snapshot_version") or ""),
            )
    except BusinessApiError as exc:
        print(f"business api project-info read warning: {exc}")
    except Exception as exc:
        print(f"business api project-info unexpected warning: {exc}")

    cached = load_cached_read_model_envelope(db, "project_info", account_id=account_id)
    if cached:
        return ReadModelViewResult(
            view=_presented_view_from_envelope(cached),
            source="api_cache",
            snapshot_version=str(cached.get("snapshot_version") or ""),
        )
    if not local_fallback_allowed:
        return ReadModelViewResult(
            view=_empty_presented_view("project_info"),
            source=API_UNAVAILABLE_SOURCE,
        )
    return ReadModelViewResult(view=local_view, source="local_db")


def load_cost_summary_view_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    filters: CostSummaryFilter | None = None,
    user_id: str = "local",
    include_unconfirmed: bool = True,
    cached_only: bool = False,
    fallback_view: PresentedView | None = None,
) -> ReadModelViewResult:
    filters = filters or CostSummaryFilter.empty()
    enabled = business_api_read_models_enabled(db)
    local_fallback_allowed = business_api_local_fallback_allowed(db)
    account_id = _cloud_account_id(cloud)
    local_view = fallback_view
    if local_view is None and not cached_only and (not enabled or local_fallback_allowed):
        local_view = CostSummaryPresenter(db).build_view(
            filters=filters,
            user_id=user_id,
            include_unconfirmed=include_unconfirmed,
        )
    if local_view is None and cached_only and not enabled:
        local_view = CostSummaryPresenter(db).build_view(
            filters=filters,
            user_id=user_id,
            include_unconfirmed=include_unconfirmed,
            cached_only=True,
        )
    if not enabled:
        return ReadModelViewResult(view=local_view, source="local_db")

    scope = _cost_summary_scope(
        filters=filters,
        user_id=user_id,
        include_unconfirmed=include_unconfirmed,
        cached_only=cached_only,
    )
    try:
        client = build_business_api_client_from_cloud(db, cloud)
        if client.is_available():
            envelope = client.read_cost_summary(
                project_ids=tuple(sorted(filters.project_ids)),
                project_types=tuple(sorted(filters.project_types)),
                cost_owners=tuple(sorted(filters.cost_owners)),
                include_unconfirmed=include_unconfirmed,
                cached_only=cached_only,
            )
            cache_read_model_envelope(
                db, "cost_summary", envelope, scope=scope, account_id=account_id
            )
            view = _presented_view_from_envelope(envelope)
            if view is None and cached_only:
                return ReadModelViewResult(
                    view=None,
                    source="api_live",
                    snapshot_version=str(envelope.get("snapshot_version") or ""),
                )
            return ReadModelViewResult(
                view=view,
                source="api_live",
                snapshot_version=str(envelope.get("snapshot_version") or ""),
            )
    except BusinessApiError as exc:
        print(f"business api cost-summary read warning: {exc}")
    except Exception as exc:
        print(f"business api cost-summary unexpected warning: {exc}")

    cached = load_cached_read_model_envelope(
        db, "cost_summary", scope=scope, account_id=account_id
    )
    if cached:
        view = _presented_view_from_envelope(cached)
        if view is not None:
            return ReadModelViewResult(
                view=view,
                source="api_cache",
                snapshot_version=str(cached.get("snapshot_version") or ""),
            )
        if cached_only:
            return ReadModelViewResult(
                view=None,
                source="api_cache",
                snapshot_version=str(cached.get("snapshot_version") or ""),
            )
    if not local_fallback_allowed:
        return ReadModelViewResult(
            view=_empty_presented_view("cost_summary"),
            source=API_UNAVAILABLE_SOURCE,
        )
    return ReadModelViewResult(view=local_view, source="local_db")


def load_edit_business_permission_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    user_id: str,
    project_uid: str,
) -> EditBusinessPermissionResult:
    enabled = business_api_read_models_enabled(db)
    local_fallback_allowed = business_api_local_fallback_allowed(db)
    account_id = _cloud_account_id(cloud)
    if not enabled:
        fallback = _local_edit_business_permission(
            db,
            user_id=user_id,
            project_uid=project_uid,
        )
        return fallback

    scope = {"user_id": str(user_id or ""), "project_uid": str(project_uid or "")}
    try:
        client = build_business_api_client_from_cloud(db, cloud)
        if client.is_available():
            envelope = client.read_self_permissions(project_uid=project_uid)
            cache_read_model_envelope(
                db, "permissions_self", envelope, scope=scope, account_id=account_id
            )
            parsed = _edit_business_permission_from_envelope(
                envelope,
                source="api_live",
            )
            if parsed is not None:
                return parsed
    except BusinessApiError as exc:
        print(f"business api permission read warning: {exc}")
    except Exception as exc:
        print(f"business api permission unexpected warning: {exc}")

    cached = load_cached_read_model_envelope(
        db, "permissions_self", scope=scope, account_id=account_id
    )
    if cached:
        parsed = _edit_business_permission_from_envelope(
            cached,
            source="api_cache",
        )
        if parsed is not None:
            return parsed
    if not local_fallback_allowed:
        return EditBusinessPermissionResult(
            allowed=False,
            reason="business API permission read is unavailable",
            source=API_UNAVAILABLE_SOURCE,
        )
    fallback = _local_edit_business_permission(
        db,
        user_id=user_id,
        project_uid=project_uid,
    )
    return fallback


def load_off_process_costs_for_desktop(
    db,
    cloud: CloudClient | None,
) -> OffProcessCostReadResult:
    enabled = business_api_read_models_enabled(db)
    local_fallback_allowed = business_api_local_fallback_allowed(db)
    account_id = _cloud_account_id(cloud)
    if not enabled:
        local_fallback = _local_off_process_costs(db)
        return OffProcessCostReadResult(
            rows=local_fallback,
            source="local_db",
        )

    try:
        client = build_business_api_client_from_cloud(db, cloud)
        if client.is_available():
            envelope = client.read_off_process_costs()
            cache_read_model_envelope(db, "off_process_costs", envelope, account_id=account_id)
            parsed = _off_process_costs_from_envelope(
                envelope,
                source="api_live",
            )
            if parsed is not None:
                return parsed
    except BusinessApiError as exc:
        print(f"business api off-process read warning: {exc}")
    except Exception as exc:
        print(f"business api off-process unexpected warning: {exc}")

    cached = load_cached_read_model_envelope(db, "off_process_costs", account_id=account_id)
    if cached:
        parsed = _off_process_costs_from_envelope(
            cached,
            source="api_cache",
        )
        if parsed is not None:
            return parsed

    if not local_fallback_allowed:
        return OffProcessCostReadResult(
            rows=[],
            source=API_UNAVAILABLE_SOURCE,
        )
    local_fallback = _local_off_process_costs(db)
    return OffProcessCostReadResult(
        rows=local_fallback,
        source="local_db",
    )


def load_source_transactions_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    source_keys: tuple[str, ...] = (),
    page_size: int = 500,
) -> SourceTransactionsReadResult:
    enabled = business_api_read_models_enabled(db)
    if not enabled:
        return SourceTransactionsReadResult(
            records=[],
            source=API_UNAVAILABLE_SOURCE,
        )

    account_id = _cloud_account_id(cloud)

    scope = _source_transactions_scope(source_keys=source_keys, page_size=page_size)
    try:
        client = build_business_api_client_from_cloud(db, cloud)
        if client.is_available():
            envelopes: list[dict[str, Any]] = []
            rows: list[dict[str, Any]] = []
            offset = 0
            clean_page_size = max(1, min(int(page_size or 500), 1000))
            while True:
                envelope = client.read_source_transactions(
                    source_keys=source_keys,
                    limit=clean_page_size,
                    offset=offset,
                )
                envelopes.append(envelope)
                payload = envelope.get("payload")
                page_rows = payload.get("rows") if isinstance(payload, dict) else []
                if isinstance(page_rows, list):
                    rows.extend(row for row in page_rows if isinstance(row, dict))
                has_more = bool(payload.get("has_more")) if isinstance(payload, dict) else False
                if not has_more:
                    break
                offset += clean_page_size
            combined = _source_transactions_envelope_from_pages(
                envelopes,
                rows=rows,
                scope=scope,
            )
            cache_read_model_envelope(
                db, "source_transactions", combined, scope=scope, account_id=account_id
            )
            return SourceTransactionsReadResult(
                records=_records_from_source_transaction_rows(rows),
                source="api_live",
                snapshot_version=str(combined.get("snapshot_version") or ""),
            )
    except BusinessApiError as exc:
        print(f"business api source-transactions read warning: {exc}")
    except Exception as exc:
        print(f"business api source-transactions unexpected warning: {exc}")

    cached = load_cached_read_model_envelope(
        db, "source_transactions", scope=scope, account_id=account_id
    )
    if cached:
        parsed = _source_transactions_from_envelope(cached, source="api_cache")
        if parsed is not None:
            return parsed
    return SourceTransactionsReadResult(
        records=[],
        source=API_UNAVAILABLE_SOURCE,
    )


def _fallback_projects(db, fallback: ProjectIndex | None) -> ProjectIndex:
    return fallback if fallback is not None else load_projects_from_db(db)


def _fallback_vendors(db, fallback: VendorIndex | None) -> VendorIndex:
    return fallback if fallback is not None else load_vendors_from_db(db)


def _local_off_process_costs(db) -> list[dict[str, Any]]:
    if db is None:
        return []
    return OffProcessCostDAO(db).list("local")


def _read_cache_for(db) -> BusinessApiReadCache:
    """Use a sidecar database so read payloads never enter the business DB."""
    db_path = str(getattr(db, "path", "") or "")
    cache_path = f"{db_path}.business_api_read_cache.sqlite" if db_path else None
    key = cache_path or "default"
    cache = _READ_CACHES.get(key)
    if cache is None:
        cache = BusinessApiReadCache(cache_path)
        _READ_CACHES[key] = cache
    return cache


def _read_cache_key(
    read_model: str,
    *,
    scope: dict[str, Any] | None,
    account_id: str,
    org_id: str,
) -> ReadCacheKey:
    return ReadCacheKey(
        account_id=str(account_id or "local"),
        org_id=str(org_id or "local"),
        read_model=str(read_model or "").strip(),
        scope=_normalize_scope(scope),
    )


def _cloud_account_id(cloud: CloudClient | None) -> str:
    if cloud is None:
        return "local"
    try:
        return str(cloud.current_user_id() or "local")
    except Exception:
        return "local"


def _projects_from_envelope(envelope: dict[str, Any]) -> ProjectIndex:
    items = _payload_rows(envelope)
    projects = []
    for row in items:
        project_uid = str(row.get("project_uid") or row.get("project_id") or "").strip()
        project_name = str(row.get("project_name") or row.get("name") or "").strip()
        if not project_uid and not project_name:
            continue
        explicit_parent_uid = str(row.get("explicit_parent_uid") or "").strip() or None
        project_number = str(row.get("project_number") or project_uid).strip()
        projects.append(
            make_project(
                project_uid,
                project_name,
                explicit_parent_uid,
                project_number=project_number,
            )
        )
    return ProjectIndex(projects)


def _vendors_from_envelope(envelope: dict[str, Any]) -> VendorIndex:
    items = _payload_rows(envelope)
    vendors = []
    for row in items:
        vendor_uid = str(row.get("vendor_uid") or row.get("vendor_id") or "").strip()
        vendor_name = str(row.get("vendor_name") or row.get("name") or "").strip()
        if not vendor_uid and not vendor_name:
            continue
        vendor_number = str(row.get("vendor_number") or vendor_uid).strip()
        vendors.append(make_vendor(vendor_uid, vendor_name, vendor_number=vendor_number))
    return VendorIndex(vendors)


def _payload_rows(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    payload = envelope.get("payload")
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    return []


def _scope_from_envelope(envelope: dict[str, Any]) -> dict[str, Any]:
    scope = envelope.get("scope")
    return scope if isinstance(scope, dict) else {}


def _normalize_scope(scope: dict[str, Any] | None) -> dict[str, Any]:
    if not scope:
        return {}
    normalized: dict[str, Any] = {}
    for key, value in scope.items():
        if isinstance(value, (list, tuple, set, frozenset)):
            normalized[str(key)] = [str(item) for item in value]
        elif isinstance(value, dict):
            normalized[str(key)] = _normalize_scope(value)
        else:
            normalized[str(key)] = value
    return normalized


def _cost_summary_scope(
    *,
    filters: CostSummaryFilter,
    user_id: str,
    include_unconfirmed: bool,
    cached_only: bool,
) -> dict[str, Any]:
    return {
        "user_id": str(user_id or ""),
        "project_ids": tuple(sorted(filters.project_ids)),
        "project_types": tuple(sorted(filters.project_types)),
        "cost_owners": tuple(sorted(filters.cost_owners)),
        "include_unconfirmed": bool(include_unconfirmed),
        "cached_only": bool(cached_only),
    }


def _presented_view_from_envelope(envelope: dict[str, Any]) -> PresentedView | None:
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        return None
    return _presented_view_from_payload(payload)


def _empty_presented_view(view_key: str) -> PresentedView:
    return PresentedView(
        view_key=str(view_key or ""),
        rows=(),
        hidden_columns=(),
        custom_columns=(),
    )


def _presented_view_from_payload(payload: dict[str, Any]) -> PresentedView:
    rows = []
    for row in payload.get("rows") or ():
        if not isinstance(row, dict):
            continue
        rows.append(
            PresentedRow(
                row_key=str(row.get("row_key") or ""),
                section=str(row.get("section") or ""),
                values=dict(row.get("values") or {}),
                lineage=_lineage_map(row.get("lineage")),
            )
        )
    hidden_columns = tuple(str(item) for item in payload.get("hidden_columns") or ())
    custom_columns = tuple(
        item for item in (payload.get("custom_columns") or ()) if isinstance(item, dict)
    )
    return PresentedView(
        view_key=str(payload.get("view_key") or ""),
        rows=tuple(rows),
        hidden_columns=hidden_columns,
        custom_columns=custom_columns,
    )


def _edit_business_permission_from_envelope(
    envelope: dict[str, Any],
    *,
    source: str,
) -> EditBusinessPermissionResult | None:
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        return None
    actions = payload.get("actions")
    if not isinstance(actions, dict):
        return None
    decision = actions.get("edit_business")
    if not isinstance(decision, dict):
        return None
    return EditBusinessPermissionResult(
        allowed=bool(decision.get("allowed")),
        reason=str(decision.get("reason") or ""),
        source=source,
        snapshot_version=str(envelope.get("snapshot_version") or ""),
    )


def _off_process_costs_from_envelope(
    envelope: dict[str, Any],
    *,
    source: str,
) -> OffProcessCostReadResult | None:
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        return None
    raw_rows = payload.get("rows")
    if not isinstance(raw_rows, list):
        return None
    rows = [dict(row) for row in raw_rows if isinstance(row, dict)]
    return OffProcessCostReadResult(
        rows=rows,
        source=source,
        snapshot_version=str(envelope.get("snapshot_version") or ""),
    )


def _source_transactions_scope(
    *,
    source_keys: tuple[str, ...],
    page_size: int = 500,
    cursor: str = "",
) -> dict[str, Any]:
    return {
        "source_keys": tuple(str(item or "").strip() for item in source_keys if str(item or "").strip()),
        "page_size": max(1, min(int(page_size or 500), 1000)),
        "cursor": str(cursor or ""),
    }


def _source_transactions_envelope_from_pages(
    envelopes: list[dict[str, Any]],
    *,
    rows: list[dict[str, Any]],
    scope: dict[str, Any],
) -> dict[str, Any]:
    first = envelopes[0] if envelopes else {}
    return {
        "read_model": "source_transactions",
        "snapshot_version": str(first.get("snapshot_version") or ""),
        "generated_at": str(first.get("generated_at") or ""),
        "scope": dict(scope),
        "payload": {
            "rows": list(rows),
            "limit": len(rows),
            "offset": 0,
            "has_more": False,
            "source_keys": list(scope.get("source_keys") or ()),
        },
    }


def _source_transactions_from_envelope(
    envelope: dict[str, Any],
    *,
    source: str,
) -> SourceTransactionsReadResult | None:
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        return None
    raw_rows = payload.get("rows")
    if not isinstance(raw_rows, list):
        return None
    rows = [dict(row) for row in raw_rows if isinstance(row, dict)]
    return SourceTransactionsReadResult(
        records=_records_from_source_transaction_rows(rows),
        source=source,
        snapshot_version=str(envelope.get("snapshot_version") or ""),
    )


def _records_from_source_transaction_rows(rows: list[dict[str, Any]]) -> list[Record]:
    records: list[Record] = []
    for idx, row in enumerate(rows):
        raw = {key: _clean(row.get(key)) for key in COLUMN_KEYS}
        if _is_empty_request_no(raw.get("request_no", "")):
            continue
        effective = dict(raw)
        for src, dst in DESC_TO_SW_COPIES:
            if not effective.get(dst) and effective.get(src):
                effective[dst] = effective[src]
        record_key = _clean(row.get("record_key")) or build_record_key(raw)
        rid = stable_record_id_from_flow_row(
            row,
            fallback_index=len(records),
            record_key=record_key,
        )
        records.append(
            Record(
                record_id=rid,
                excel_row=idx + 2,
                raw=raw,
                effective=effective,
                record_key=record_key,
                payment_date=_parse_payment_date(effective.get("request_no", "")),
                derived={},
            )
        )
    return records


def _lineage_map(value: Any) -> dict[str, FormulaLineage]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, FormulaLineage] = {}
    for field_key, raw in value.items():
        if not isinstance(raw, dict):
            continue
        out[str(field_key)] = FormulaLineage(
            field_key=str(raw.get("field_key") or field_key or ""),
            label=str(raw.get("label") or ""),
            formula=str(raw.get("formula") or ""),
            value=raw.get("value"),
            inputs=dict(raw.get("inputs") or {}),
            source_filters=dict(raw.get("source_filters") or {}),
            included_record_keys=tuple(str(item) for item in raw.get("included_record_keys") or ()),
            included_split_row_ids=tuple(
                str(item) for item in raw.get("included_split_row_ids") or ()
            ),
            included_budget_row_ids=tuple(
                str(item) for item in raw.get("included_budget_row_ids") or ()
            ),
            included_contract_ids=tuple(
                str(item) for item in raw.get("included_contract_ids") or ()
            ),
            included_override_ids=tuple(
                str(item) for item in raw.get("included_override_ids") or ()
            ),
            warnings=tuple(str(item) for item in raw.get("warnings") or ()),
        )
    return out


def _local_edit_business_permission(
    db,
    *,
    user_id: str,
    project_uid: str,
) -> EditBusinessPermissionResult:
    from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService

    decision = PermissionService(db).check(
        str(user_id or ""),
        ACTION_EDIT_BUSINESS,
        scope={"project_id": str(project_uid or "")},
    )
    return EditBusinessPermissionResult(
        allowed=bool(decision.allowed),
        reason=str(decision.reason or ""),
        source="local_db",
    )
