"""Desktop-side helpers for business API read-model adoption.

Production desktop reads use the business API by default.  The legacy SQLite
presenters remain available only when an explicit recovery/test override turns
the API read-model mode off; API failures never opt into that override.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from costflow.db import OffProcessCostDAO, SettingsDAO
from costflow.loader import (
    _clean,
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

from .business_api_client import (
    ANALYSIS_PROJECTION_VIEW_KEYS,
    BusinessApiAuthError,
    BusinessApiError,
    ConditionalReadResult,
    build_business_api_client_from_cloud,
)
from .business_api_read_cache import BusinessApiReadCache, ReadCacheEntry, ReadCacheKey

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
ANALYSIS_PROJECTION_SCHEMA_VERSION = "analysis_projection.v2"
ANALYSIS_PROJECTION_VALUE_FIELDS = {
    "cost_code": frozenset(
        {
            "row_kind",
            "parent_row_key",
            "cost_code_level",
            "is_group",
            "merge_group",
            "scope_cost_code",
            "cost_code_description",
            "cost_code_description_zh",
            "bg_amount",
            "subject_dynamic_cost",
            "subject_incurred_dynamic_cost",
            "subject_unincurred_dynamic_cost",
            "subject_budget_overrun",
            "subject_budget_surplus",
            "subject_contract_names",
            "subject_contract_amount",
            "subject_contract_commitment",
            "footer_own",
            "flow_count",
            "flow_amount",
            "split_amount",
            "source_key",
            "record_key",
            "row_id",
            "record_id",
            "project_id",
            "project_name",
            "request_no",
            "flow_type",
            "flow_status",
            "vendor_name",
            "flow_reason",
            "flow_details",
            "flow_cost_code",
            "contract_ids",
        }
    ),
    "fee_category": frozenset(
        {
            "row_kind",
            "parent_row_key",
            "cost_code_level",
            "is_group",
            "merge_group",
            "fee_category",
            "scope_cost_code",
            "cost_code_description",
            "cost_code_description_zh",
            "fee_budget_amount",
            "fee_incurred_dynamic_cost",
            "fee_unincurred_dynamic_cost",
            "fee_dynamic_cost",
            "fee_budget_overrun",
            "fee_budget_surplus",
        }
    ),
    "metrics": frozenset(
        {
            "project_id",
            "project_name",
            "area",
            "budget_amount",
            "dynamic_cost",
            "budget_unit_metric",
            "dynamic_unit_metric",
        }
    ),
    "payment": frozenset(
        {
            "project_id", "project_name", "cost_code", "cost_code_description",
            "cost_code_description_zh", "budget_amount", "dynamic_cost", "incurred_cost",
            "period_start", "period_label", "payment_amount",
        }
    ),
}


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
class BusinessPermissionSnapshotReadResult:
    """One complete, immutable online permission snapshot for requested scopes."""

    user_id: str
    project_uids: tuple[str, ...]
    decisions: Mapping[tuple[str, str], EditBusinessPermissionResult]
    source: str
    snapshot_versions: Mapping[str, str] = field(default_factory=dict)
    diagnostic: str = ""


@dataclass(frozen=True)
class OffProcessCostReadResult:
    rows: list[dict[str, Any]]
    source: str
    snapshot_version: str = ""


@dataclass(frozen=True)
class ProjectMappingSnapshotReadResult:
    metadata: Mapping[str, Mapping[str, Any]]
    source: str
    snapshot_version: str = ""
    canonical_hash: str = ""
    diagnostic: str = ""


@dataclass(frozen=True)
class SourceTransactionsReadResult:
    records: list[Record]
    source: str
    snapshot_version: str = ""
    content_hash: str = ""
    diagnostic: str = ""


@dataclass(frozen=True)
class FlowProjectionReadResult:
    detail_rows: tuple[dict[str, Any], ...]
    rollup_rows: tuple[dict[str, Any], ...]
    source: str
    output_revision: int = 0
    generated_at: str = ""
    canonical_hashes: tuple[str, ...] = ()
    etag: str = ""
    stale: bool = False
    diagnostic: str = ""


@dataclass(frozen=True)
class AnalysisProjectionReadResult:
    rows: tuple[dict[str, Any], ...]
    source: str
    view_key: str = ""
    projection_revision: str = ""
    component_revisions: dict[str, Any] = field(default_factory=dict)
    project_ids: tuple[str, ...] = ()
    generated_at: str = ""
    canonical_hashes: tuple[str, ...] = ()
    aggregate_hash: str = ""
    etag: str = ""
    stale: bool = False
    diagnostic: str = ""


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


def flow_projection_cache_key_for_desktop(
    cloud: CloudClient | None,
    *,
    project_ids: tuple[str, ...] = (),
    page_size: int = 200,
) -> ReadCacheKey:
    """Return one cache key for a complete scoped projection, never a partial page."""
    return _read_cache_key(
        "flow_projection",
        scope=_flow_projection_scope(project_ids=project_ids, page_size=page_size),
        account_id=_cloud_account_id(cloud),
        org_id="local",
    )


def analysis_projection_cache_key_for_desktop(
    cloud: CloudClient | None,
    *,
    view_key: str,
    project_ids: tuple[str, ...] = (),
    page_size: int = 100,
) -> ReadCacheKey:
    """Return one cache key for a complete scoped analysis projection."""
    clean_view_key = _analysis_view_key(view_key)
    return _read_cache_key(
        "analysis_projection",
        scope=_analysis_projection_scope(
            view_key=clean_view_key,
            project_ids=project_ids,
            page_size=page_size,
        ),
        account_id=_cloud_account_id(cloud),
        org_id="local",
    )


def business_api_read_models_enabled(db) -> bool:
    if bool(getattr(db, "cloud_authority_guard_active", False)):
        return True
    raw = str(os.environ.get(ENV_BUSINESS_API_READ_MODELS, "") or "").strip()
    if raw:
        return raw.casefold() in {"1", "true", "yes", "on"}
    try:
        stored = str(SettingsDAO(db).get(SETTING_BUSINESS_API_READ_MODELS, "1") or "1").strip()
    except Exception:
        stored = "0"
    return stored.casefold() in {"1", "true", "yes", "on"}


def business_api_local_fallback_allowed(db) -> bool:
    if bool(getattr(db, "cloud_authority_guard_active", False)):
        return False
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
    except BusinessApiAuthError:
        raise
    except BusinessApiError as exc:
        print(f"business api master-index read warning: {exc}")
    except Exception as exc:
        print(f"business api master-index unexpected warning: {exc}")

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
    except BusinessApiAuthError:
        raise
    except BusinessApiError as exc:
        print(f"business api project-info read warning: {exc}")
    except Exception as exc:
        print(f"business api project-info unexpected warning: {exc}")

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
    except BusinessApiAuthError:
        raise
    except BusinessApiError as exc:
        print(f"business api cost-summary read warning: {exc}")
    except Exception as exc:
        print(f"business api cost-summary unexpected warning: {exc}")

    if not local_fallback_allowed:
        return ReadModelViewResult(
            view=_empty_presented_view("cost_summary"),
            source=API_UNAVAILABLE_SOURCE,
        )
    return ReadModelViewResult(view=local_view, source="local_db")


def load_business_permission_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    user_id: str,
    project_uid: str,
    action: str,
) -> EditBusinessPermissionResult:
    enabled = business_api_read_models_enabled(db)
    if not enabled:
        return _local_business_permission(
            db,
            user_id=user_id,
            project_uid=project_uid,
            action=action,
        )

    try:
        client = build_business_api_client_from_cloud(db, cloud)
        if client.is_available():
            envelope = client.read_self_permissions(project_uid=project_uid)
            parsed = _business_permission_from_envelope(
                envelope,
                source="api_live",
                action=action,
            )
            if parsed is not None:
                return parsed
    except BusinessApiAuthError:
        raise
    except BusinessApiError as exc:
        print(f"business api permission read warning: {exc}")
    except Exception as exc:
        print(f"business api permission unexpected warning: {exc}")

    return EditBusinessPermissionResult(
        allowed=False,
        reason="business API permission read is unavailable",
        source=API_UNAVAILABLE_SOURCE,
    )


def load_business_permission_snapshot_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    user_id: str,
    project_uids: tuple[str, ...] = (),
) -> BusinessPermissionSnapshotReadResult:
    """Load all effective actions for global plus requested project scopes.

    The desktop calls this only from a worker.  A partially loaded or malformed
    set is never published: every requested scope must bind to the same user and
    contain the complete server-side action contract.
    """
    clean_user_id = str(user_id or "").strip()
    clean_projects = tuple(
        sorted(
            {
                str(project_uid or "").strip()
                for project_uid in project_uids
                if str(project_uid or "").strip()
            }
        )
    )
    if not clean_user_id:
        return _unavailable_business_permission_snapshot(
            clean_user_id,
            clean_projects,
            "permission snapshot user identity is missing",
        )
    try:
        # This loader is the online permission authority itself, not an optional
        # business-view feature.  A stale device setting must not disable it
        # after a CloudRuntime session has been configured.
        client = build_business_api_client_from_cloud(db, cloud)
        if not client.is_available():
            raise BusinessApiError("business api is unavailable")
        decisions: dict[tuple[str, str], EditBusinessPermissionResult] = {}
        snapshot_versions: dict[str, str] = {}
        for project_uid in ("", *clean_projects):
            envelope = client.read_self_permissions(project_uid=project_uid)
            parsed, snapshot_version = _business_permission_snapshot_from_envelope(
                envelope,
                expected_user_id=clean_user_id,
                expected_project_uid=project_uid,
            )
            decisions.update(parsed)
            snapshot_versions[project_uid] = snapshot_version
        return BusinessPermissionSnapshotReadResult(
            user_id=clean_user_id,
            project_uids=clean_projects,
            decisions=MappingProxyType(decisions),
            source="api_live",
            snapshot_versions=MappingProxyType(snapshot_versions),
        )
    except BusinessApiAuthError:
        raise
    except BusinessApiError as exc:
        diagnostic = str(exc) or type(exc).__name__
        print(f"business api permission snapshot warning: {diagnostic}")
    except Exception as exc:  # noqa: BLE001 - complete snapshot is fail-closed
        diagnostic = str(exc) or type(exc).__name__
        print(f"business api permission snapshot unexpected warning: {diagnostic}")
    return _unavailable_business_permission_snapshot(
        clean_user_id,
        clean_projects,
        diagnostic,
    )


def load_edit_business_permission_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    user_id: str,
    project_uid: str,
) -> EditBusinessPermissionResult:
    from .permission_contract import ACTION_EDIT_BUSINESS

    return load_business_permission_for_desktop(
        db,
        cloud,
        user_id=user_id,
        project_uid=project_uid,
        action=ACTION_EDIT_BUSINESS,
    )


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
    except BusinessApiAuthError:
        raise
    except BusinessApiError as exc:
        print(f"business api off-process read warning: {exc}")
    except Exception as exc:
        print(f"business api off-process unexpected warning: {exc}")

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


def load_project_mapping_snapshot_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    source_project_tokens: tuple[str, ...],
) -> ProjectMappingSnapshotReadResult:
    """Load and verify one immutable mapping snapshot for the exact editor scope."""
    tokens = tuple(str(token or "").strip() for token in source_project_tokens)
    if (
        not tokens
        or any(not token or ":" in token for token in tokens)
        or len(set(tokens)) != len(tokens)
        or len({token.casefold() for token in tokens}) != len(tokens)
    ):
        return _unavailable_project_mapping_snapshot("project mapping request identity is invalid")
    if not business_api_read_models_enabled(db):
        return _unavailable_project_mapping_snapshot("business api read models are disabled")
    try:
        client = build_business_api_client_from_cloud(db, cloud)
        if not client.is_available():
            return _unavailable_project_mapping_snapshot("business api is unavailable")
        envelope = client.read_project_mappings(tokens)
        return _project_mapping_snapshot_from_envelope(envelope, expected_tokens=tokens)
    except BusinessApiAuthError:
        raise
    except BusinessApiError as exc:
        diagnostic = str(exc) or type(exc).__name__
        print(f"business api project-mapping snapshot warning: {diagnostic}")
    except Exception as exc:  # noqa: BLE001 - verified snapshot failure is fail-closed
        diagnostic = str(exc) or type(exc).__name__
        print(f"business api project-mapping snapshot unexpected warning: {diagnostic}")
    return _unavailable_project_mapping_snapshot(diagnostic)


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
            cursor = ""
            seen_cursors: set[str] = set()
            snapshot_version = ""
            aggregate_hash = ""
            clean_page_size = max(1, min(int(page_size or 500), 1000))
            while True:
                request = {
                    "source_keys": source_keys,
                    "limit": clean_page_size,
                }
                if cursor:
                    request["cursor"] = cursor
                envelope = client.read_source_transactions(
                    **request,
                )
                _validate_source_transactions_page(
                    envelope,
                    expected_snapshot_version=snapshot_version,
                    expected_aggregate_hash=aggregate_hash,
                    expected_source_keys=source_keys,
                    expected_limit=clean_page_size,
                )
                current_snapshot = str(envelope.get("snapshot_version") or "")
                if not snapshot_version:
                    snapshot_version = current_snapshot
                envelopes.append(envelope)
                payload = envelope.get("payload")
                if not aggregate_hash:
                    aggregate_hash = str(payload.get("aggregate_hash") or "")
                page_rows = payload.get("rows") if isinstance(payload, dict) else []
                if isinstance(page_rows, list):
                    rows.extend(row for row in page_rows if isinstance(row, dict))
                has_more = payload.get("has_more") is True
                if not has_more:
                    break
                next_cursor = str(payload.get("next_cursor") or "")
                if not next_cursor or next_cursor in seen_cursors:
                    raise BusinessApiError("source transactions cursor did not advance")
                seen_cursors.add(next_cursor)
                cursor = next_cursor
            combined = _source_transactions_envelope_from_pages(
                envelopes,
                rows=rows,
                scope=scope,
                aggregate_hash=aggregate_hash,
            )
            cache_read_model_envelope(
                db, "source_transactions", combined, scope=scope, account_id=account_id
            )
            return SourceTransactionsReadResult(
                records=_records_from_source_transaction_rows(rows),
                source="api_live",
                snapshot_version=str(combined.get("snapshot_version") or ""),
                content_hash=str(combined.get("content_hash") or ""),
            )
    except BusinessApiAuthError:
        raise
    except BusinessApiError as exc:
        print(f"business api source-transactions read warning: {exc}")
        diagnostic = str(exc)
    except Exception as exc:
        print(f"business api source-transactions unexpected warning: {exc}")
        diagnostic = str(exc)
    else:
        diagnostic = "business api is unavailable"

    return SourceTransactionsReadResult(
        records=[],
        source=API_UNAVAILABLE_SOURCE,
        diagnostic=diagnostic,
    )


def _project_mapping_snapshot_from_envelope(
    envelope: dict[str, Any],
    *,
    expected_tokens: tuple[str, ...],
) -> ProjectMappingSnapshotReadResult:
    if not isinstance(envelope, dict) or envelope.get("read_model") != "project_mappings":
        raise BusinessApiError("project mapping snapshot read model is invalid")
    scope = envelope.get("scope")
    if not isinstance(scope, dict) or tuple(scope.get("source_project_tokens") or ()) != expected_tokens:
        raise BusinessApiError("project mapping snapshot scope identity is invalid")
    payload = envelope.get("payload")
    if not isinstance(payload, dict) or payload.get("schema_version") != "project_mappings.v1":
        raise BusinessApiError("project mapping snapshot schema is invalid")
    if tuple(payload.get("source_project_tokens") or ()) != expected_tokens:
        raise BusinessApiError("project mapping snapshot payload scope identity is invalid")
    projection_revision = str(payload.get("projection_revision") or "").strip()
    if not projection_revision or str(envelope.get("snapshot_version") or "") != projection_revision:
        raise BusinessApiError("project mapping snapshot revision binding is invalid")
    declared_hash = str(payload.get("canonical_hash") or "").strip()
    canonical_payload = dict(payload)
    canonical_payload.pop("canonical_hash", None)
    if not declared_hash or declared_hash != _canonical_json_hash(canonical_payload):
        raise BusinessApiError("project mapping snapshot hash is invalid")
    rows = payload.get("mappings")
    if not isinstance(rows, list):
        raise BusinessApiError("project mapping snapshot rows are malformed")
    identities = [
        str(row.get("source_project_token") or "").strip()
        for row in rows
        if isinstance(row, dict)
    ]
    if (
        len(identities) != len(rows)
        or tuple(identities) != expected_tokens
        or len(set(identities)) != len(identities)
        or len({identity.casefold() for identity in identities}) != len(identities)
    ):
        raise BusinessApiError(
            "project mapping snapshot identity is missing, duplicated, or reordered"
        )
    metadata = MappingProxyType(
        {
            identity.casefold(): MappingProxyType(dict(row))
            for identity, row in zip(identities, rows, strict=True)
        }
    )
    return ProjectMappingSnapshotReadResult(
        metadata=metadata,
        source="api_live",
        snapshot_version=projection_revision,
        canonical_hash=declared_hash,
    )


def _unavailable_project_mapping_snapshot(
    diagnostic: str,
) -> ProjectMappingSnapshotReadResult:
    return ProjectMappingSnapshotReadResult(
        metadata=MappingProxyType({}),
        source=API_UNAVAILABLE_SOURCE,
        diagnostic=str(diagnostic or "project mapping snapshot is unavailable"),
    )


def load_flow_projection_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    project_ids: tuple[str, ...] = (),
    page_size: int = 200,
    cache: BusinessApiReadCache | None = None,
    cache_key: ReadCacheKey | None = None,
    client=None,
    read_models_enabled: bool | None = None,
) -> FlowProjectionReadResult:
    """Load the cloud flow projection without any local-flow compute fallback."""
    clean_project_ids = _clean_project_ids(project_ids)
    clean_page_size = max(1, min(int(page_size or 200), 500))
    cache = cache or _read_cache_for(db)
    key = cache_key or flow_projection_cache_key_for_desktop(
        cloud, project_ids=clean_project_ids, page_size=clean_page_size
    )
    cached = _safe_cache_entry(cache, key)
    enabled = (
        business_api_read_models_enabled(db)
        if read_models_enabled is None
        else bool(read_models_enabled)
    )
    if not enabled:
        return _unavailable_flow_projection("business api read models are disabled")

    diagnostic = ""
    try:
        client = client or build_business_api_client_from_cloud(db, cloud)
        if not client.is_available():
            raise BusinessApiError("business api is unavailable")
        response = fetch_flow_projection_for_cache(
            client,
            project_ids=clean_project_ids,
            page_size=clean_page_size,
            etag=cached.etag if cached is not None else "",
        )
        if response.not_modified:
            if cached is None:
                raise BusinessApiError("flow projection returned 304 without a complete cache")
            if not cached.etag or response.etag != cached.etag:
                raise BusinessApiError("flow projection 304 ETag does not match cache")
            validated = cache.mark_validated(key)
            if validated is None:
                raise BusinessApiError("flow projection cache disappeared during validation")
            return flow_projection_result_from_entry(validated, source="api_cache")
        if response.envelope is None:
            raise BusinessApiError("flow projection response payload is missing")
        written = cache.put(
            key,
            response.envelope,
            etag=response.etag,
            revision=str((response.envelope.get("payload") or {}).get("output_revision") or ""),
            canonical_hash=str(
                (response.envelope.get("payload") or {}).get("aggregate_hash") or ""
            ),
        )
        return flow_projection_result_from_entry(written, source="api_live")
    except BusinessApiAuthError:
        raise
    except Exception as exc:  # noqa: BLE001 - online validation is mandatory
        diagnostic = str(exc) or type(exc).__name__
    return _unavailable_flow_projection(diagnostic or "business api is unavailable")


def fetch_flow_projection_for_cache(
    client,
    *,
    project_ids: tuple[str, ...] = (),
    page_size: int = 200,
    etag: str = "",
) -> ConditionalReadResult:
    """Fetch and validate every keyset page before returning a cacheable envelope."""
    clean_project_ids = _clean_project_ids(project_ids)
    clean_page_size = max(1, min(int(page_size or 200), 500))
    first = client.read_flow_projection_page(
        project_ids=clean_project_ids,
        limit=clean_page_size,
        etag=etag,
    )
    if first.not_modified:
        return first
    if first.envelope is None:
        raise BusinessApiError("flow projection first page is missing")
    pages = [first.envelope]
    cursor = _flow_projection_next_cursor(first.envelope)
    seen_cursors: set[str] = set()
    while _flow_projection_has_more(pages[-1]):
        if not cursor or cursor in seen_cursors:
            raise BusinessApiError("flow projection cursor did not advance")
        seen_cursors.add(cursor)
        response = client.read_flow_projection_page(
            project_ids=clean_project_ids,
            limit=clean_page_size,
            cursor=cursor,
        )
        if response.not_modified or response.envelope is None:
            raise BusinessApiError("flow projection continuation page is missing")
        pages.append(response.envelope)
        cursor = _flow_projection_next_cursor(response.envelope)
    combined = combine_flow_projection_pages(
        pages,
        project_ids=clean_project_ids,
        page_size=clean_page_size,
    )
    return ConditionalReadResult(combined, first.status, first.etag, False)


def combine_flow_projection_pages(
    envelopes: list[dict[str, Any]],
    *,
    project_ids: tuple[str, ...] = (),
    page_size: int = 200,
) -> dict[str, Any]:
    """Validate pages and build the sole complete aggregate cache envelope."""
    if not envelopes:
        raise BusinessApiError("flow projection contains no pages")
    clean_project_ids = _clean_project_ids(project_ids)
    output_revision = 0
    generated_at = ""
    effective_project_ids: tuple[str, ...] | None = None
    details: list[dict[str, Any]] = []
    rollups: list[dict[str, Any]] = []
    canonical_hashes: list[str] = []
    declared_total_count: int | None = None
    detail_identities: set[tuple[str, str, str]] = set()
    for index, envelope in enumerate(envelopes):
        if str(envelope.get("read_model") or "") != "flow_projection":
            raise BusinessApiError("unexpected flow projection read model")
        payload = envelope.get("payload")
        if not isinstance(payload, dict) or payload.get("schema_version") != "flow_projection.v1":
            raise BusinessApiError("unsupported flow projection schema")
        revision = int(payload.get("output_revision") or 0)
        if revision <= 0:
            raise BusinessApiError("flow projection output revision is missing")
        if output_revision and revision != output_revision:
            raise BusinessApiError("flow projection output revision changed during pagination")
        output_revision = revision
        page_projects = _clean_project_ids(tuple(payload.get("project_ids") or ()))
        if effective_project_ids is not None and page_projects != effective_project_ids:
            raise BusinessApiError("flow projection project scope changed during pagination")
        effective_project_ids = page_projects
        generated_at = generated_at or str(payload.get("generated_at") or "")
        if str(payload.get("generated_at") or "") != generated_at:
            raise BusinessApiError("flow projection timestamp changed during pagination")
        page_details = payload.get("details")
        page_rollups = payload.get("rollups")
        if not isinstance(page_details, list) or not isinstance(page_rollups, list):
            raise BusinessApiError("flow projection rows are malformed")
        raw_total_count = payload.get("total_count")
        if isinstance(raw_total_count, bool):
            raise BusinessApiError("flow projection total count is invalid")
        try:
            page_total_count = int(raw_total_count)
        except (TypeError, ValueError) as exc:
            raise BusinessApiError("flow projection total count is invalid") from exc
        if page_total_count < 0:
            raise BusinessApiError("flow projection total count is invalid")
        if declared_total_count is not None and page_total_count != declared_total_count:
            raise BusinessApiError("flow projection total count changed during pagination")
        declared_total_count = page_total_count
        for raw_row in page_details:
            if not isinstance(raw_row, dict):
                raise BusinessApiError("flow projection detail row is malformed")
            row = dict(raw_row)
            identity = tuple(
                str(row.get(key) or "").strip()
                for key in ("source_key", "record_key", "row_id")
            )
            if not all(identity):
                raise BusinessApiError("flow projection detail identity is missing")
            if identity in detail_identities:
                raise BusinessApiError("flow projection contains a duplicate detail identity")
            detail_identities.add(identity)
            details.append(row)
        if index == 0:
            rollups = [dict(row) for row in page_rollups if isinstance(row, dict)]
        elif [dict(row) for row in page_rollups if isinstance(row, dict)] != rollups:
            raise BusinessApiError("flow projection rollups changed during pagination")
        canonical_hash = str(payload.get("canonical_hash") or "")
        if not canonical_hash:
            raise BusinessApiError("flow projection canonical hash is missing")
        canonical_hashes.append(canonical_hash)
    if declared_total_count is None or len(details) != declared_total_count:
        raise BusinessApiError(
            "flow projection total count does not match the combined detail rows"
        )
    first = envelopes[0]
    return {
        "read_model": "flow_projection",
        "snapshot_version": str(first.get("snapshot_version") or ""),
        "generated_at": generated_at,
        "scope": _flow_projection_scope(
            project_ids=clean_project_ids,
            page_size=page_size,
        ),
        "payload": {
            "schema_version": "flow_projection.v1",
            "output_revision": output_revision,
            "generated_at": generated_at,
            "project_ids": list(effective_project_ids or ()),
            "details": details,
            "rollups": rollups,
            "total_count": declared_total_count,
            "has_more": False,
            "next_cursor": "",
            "page_canonical_hashes": canonical_hashes,
        },
    }


def flow_projection_result_from_entry(
    entry: ReadCacheEntry,
    *,
    source: str,
    diagnostic: str = "",
) -> FlowProjectionReadResult:
    payload = entry.envelope.get("payload")
    if not isinstance(payload, dict):
        return _unavailable_flow_projection("cached flow projection payload is malformed")
    details = tuple(
        _flow_detail_display_row(row)
        for row in payload.get("details") or ()
        if isinstance(row, dict)
    )
    rollups = tuple(
        _flow_rollup_display_row(row)
        for row in payload.get("rollups") or ()
        if isinstance(row, dict)
    )
    return FlowProjectionReadResult(
        detail_rows=details,
        rollup_rows=rollups,
        source=source,
        output_revision=int(payload.get("output_revision") or 0),
        generated_at=str(payload.get("generated_at") or ""),
        canonical_hashes=tuple(
            str(value) for value in payload.get("page_canonical_hashes") or () if value
        ),
        etag=entry.etag,
        stale=not entry.fresh,
        diagnostic=str(diagnostic or ""),
    )


def _flow_detail_display_row(row: dict[str, Any]) -> dict[str, Any]:
    project_id = str(row.get("recognized_project_id") or "")
    cost_code = str(row.get("recognized_cost_code") or "")
    amount = row.get("split_amount")
    return {
        **row,
        "row_key": str(row.get("record_key") or ""),
        "project_id": project_id,
        "cost_code": cost_code,
        "amount": amount,
    }


def _flow_rollup_display_row(row: dict[str, Any]) -> dict[str, Any]:
    project_id = str(row.get("recognized_project_id") or "")
    amount = row.get("split_amount")
    return {
        **row,
        "row_key": project_id,
        "project_id": project_id,
        "amount": amount,
    }


def _flow_projection_scope(*, project_ids: tuple[str, ...], page_size: int) -> dict[str, Any]:
    return {
        "project_ids": _clean_project_ids(project_ids),
        "page_size": max(1, min(int(page_size or 200), 500)),
    }


def _clean_project_ids(project_ids: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        sorted({str(value or "").strip() for value in project_ids if str(value or "").strip()})
    )


def _flow_projection_payload(envelope: dict[str, Any]) -> dict[str, Any]:
    payload = envelope.get("payload")
    return payload if isinstance(payload, dict) else {}


def _flow_projection_has_more(envelope: dict[str, Any]) -> bool:
    return bool(_flow_projection_payload(envelope).get("has_more"))


def _flow_projection_next_cursor(envelope: dict[str, Any]) -> str:
    return str(_flow_projection_payload(envelope).get("next_cursor") or "")


def _safe_cache_entry(cache: BusinessApiReadCache, key: ReadCacheKey) -> ReadCacheEntry | None:
    try:
        return cache.get(key)
    except Exception:
        return None


def _unavailable_flow_projection(diagnostic: str) -> FlowProjectionReadResult:
    return FlowProjectionReadResult(
        detail_rows=(),
        rollup_rows=(),
        source=API_UNAVAILABLE_SOURCE,
        stale=False,
        diagnostic=str(diagnostic or "business api is unavailable"),
    )


def load_analysis_projection_for_desktop(
    db,
    cloud: CloudClient | None,
    *,
    view_key: str,
    project_ids: tuple[str, ...] = (),
    page_size: int = 100,
    cache: BusinessApiReadCache | None = None,
    cache_key: ReadCacheKey | None = None,
    client=None,
    read_models_enabled: bool | None = None,
) -> AnalysisProjectionReadResult:
    """Load one complete cloud analysis projection with no local compute fallback."""
    try:
        clean_view_key = _analysis_view_key(view_key)
    except BusinessApiError as exc:
        return _unavailable_analysis_projection(str(view_key or "").strip(), str(exc))
    clean_project_ids = _clean_project_ids(project_ids)
    clean_page_size = max(1, min(int(page_size or 100), 250))
    cache = cache or _read_cache_for(db)
    key = cache_key or analysis_projection_cache_key_for_desktop(
        cloud,
        view_key=clean_view_key,
        project_ids=clean_project_ids,
        page_size=clean_page_size,
    )
    cached = _safe_cache_entry(cache, key)
    cached_diagnostic = ""
    if cached is not None:
        cached_probe = analysis_projection_result_from_entry(
            cached,
            source="api_cache",
        )
        if cached_probe.source == API_UNAVAILABLE_SOURCE:
            cached_diagnostic = cached_probe.diagnostic
    enabled = (
        business_api_read_models_enabled(db)
        if read_models_enabled is None
        else bool(read_models_enabled)
    )
    if not enabled:
        return _unavailable_analysis_projection(
            clean_view_key,
            "business api read models are disabled",
        )

    diagnostic = ""
    try:
        client = client or build_business_api_client_from_cloud(db, cloud)
        if not client.is_available():
            raise BusinessApiError("business api is unavailable")
        response = fetch_analysis_projection_for_cache(
            client,
            view_key=clean_view_key,
            project_ids=clean_project_ids,
            page_size=clean_page_size,
            etag=cached.etag if cached is not None else "",
        )
        if response.not_modified:
            if cached is None:
                raise BusinessApiError(
                    "analysis projection returned 304 without a complete cache"
                )
            if not cached.etag or response.etag != cached.etag:
                raise BusinessApiError("analysis projection 304 ETag does not match cache")
            cached_result = analysis_projection_result_from_entry(
                cached,
                source="api_cache",
            )
            if cached_result.source == API_UNAVAILABLE_SOURCE:
                raise BusinessApiError(
                    "analysis projection returned 304 for an incomplete cache"
                )
            validated = cache.mark_validated(key)
            if validated is None:
                raise BusinessApiError(
                    "analysis projection cache disappeared during validation"
                )
            return analysis_projection_result_from_entry(validated, source="api_cache")
        if response.envelope is None:
            raise BusinessApiError("analysis projection response payload is missing")
        payload = _analysis_projection_payload(response.envelope)
        written = cache.put(
            key,
            response.envelope,
            etag=response.etag,
            revision=str(payload.get("projection_revision") or ""),
            canonical_hash=str(payload.get("aggregate_hash") or ""),
        )
        return analysis_projection_result_from_entry(written, source="api_live")
    except BusinessApiAuthError:
        raise
    except Exception as exc:  # noqa: BLE001 - online validation is mandatory
        diagnostic = str(exc) or type(exc).__name__
        if cached_diagnostic:
            diagnostic = f"{cached_diagnostic}; online validation failed: {diagnostic}"
    return _unavailable_analysis_projection(
        clean_view_key,
        diagnostic or "business api is unavailable",
    )


def fetch_analysis_projection_for_cache(
    client,
    *,
    view_key: str,
    project_ids: tuple[str, ...] = (),
    page_size: int = 100,
    etag: str = "",
) -> ConditionalReadResult:
    """Fetch and validate every analysis keyset page before returning a snapshot."""
    clean_view_key = _analysis_view_key(view_key)
    clean_project_ids = _clean_project_ids(project_ids)
    clean_page_size = max(1, min(int(page_size or 100), 250))
    first = client.read_analysis_projection_page(
        view_key=clean_view_key,
        project_ids=clean_project_ids,
        limit=clean_page_size,
        cursor="",
        etag=etag,
    )
    if first.not_modified:
        return first
    if first.envelope is None:
        raise BusinessApiError("analysis projection first page is missing")
    _validate_analysis_response_etag(first)
    pages = [first.envelope]
    cursor = _analysis_projection_next_cursor(first.envelope)
    seen_cursors: set[str] = set()
    while _analysis_projection_has_more(pages[-1]):
        if not cursor or cursor in seen_cursors:
            raise BusinessApiError("analysis projection cursor did not advance")
        seen_cursors.add(cursor)
        response = client.read_analysis_projection_page(
            view_key=clean_view_key,
            project_ids=clean_project_ids,
            limit=clean_page_size,
            cursor=cursor,
            etag="",
        )
        if response.not_modified or response.envelope is None:
            raise BusinessApiError("analysis projection continuation page is missing")
        _validate_analysis_response_etag(response)
        pages.append(response.envelope)
        cursor = _analysis_projection_next_cursor(response.envelope)
    combined = combine_analysis_projection_pages(
        pages,
        view_key=clean_view_key,
        project_ids=clean_project_ids,
        page_size=clean_page_size,
    )
    return ConditionalReadResult(combined, first.status, first.etag, False)


def combine_analysis_projection_pages(
    envelopes: list[dict[str, Any]],
    *,
    view_key: str,
    project_ids: tuple[str, ...] = (),
    page_size: int = 100,
) -> dict[str, Any]:
    """Validate scoped pages and build the only cacheable complete aggregate."""
    if not envelopes:
        raise BusinessApiError("analysis projection contains no pages")
    clean_view_key = _analysis_view_key(view_key)
    clean_project_ids = _clean_project_ids(project_ids)
    clean_page_size = max(1, min(int(page_size or 100), 250))
    projection_revision = ""
    component_revisions: dict[str, Any] | None = None
    generated_at = ""
    effective_project_ids: tuple[str, ...] | None = None
    expected_cursor = ""
    seen_row_keys: set[str] = set()
    rows: list[dict[str, Any]] = []
    canonical_hashes: list[str] = []

    for index, envelope in enumerate(envelopes):
        if str(envelope.get("read_model") or "") != "analysis_projection":
            raise BusinessApiError("unexpected analysis projection read model")
        scope = envelope.get("scope")
        payload = envelope.get("payload")
        if not isinstance(scope, dict) or not isinstance(payload, dict):
            raise BusinessApiError("analysis projection envelope is malformed")
        if payload.get("schema_version") != ANALYSIS_PROJECTION_SCHEMA_VERSION:
            raise BusinessApiError("unsupported analysis projection schema")
        page_view_key = str(payload.get("view_key") or "")
        if page_view_key != clean_view_key or str(scope.get("view_key") or "") != clean_view_key:
            raise BusinessApiError("analysis projection view changed during pagination")
        page_projects = _clean_project_ids(tuple(payload.get("project_ids") or ()))
        scope_projects = _clean_project_ids(tuple(scope.get("project_ids") or ()))
        if page_projects != scope_projects:
            raise BusinessApiError("analysis projection project scope changed during pagination")
        if clean_project_ids and page_projects != clean_project_ids:
            raise BusinessApiError("analysis projection project scope changed during pagination")
        if effective_project_ids is not None and page_projects != effective_project_ids:
            raise BusinessApiError("analysis projection project scope changed during pagination")
        effective_project_ids = page_projects
        if int(scope.get("limit") or 0) != clean_page_size or int(payload.get("limit") or 0) != clean_page_size:
            raise BusinessApiError("analysis projection page size changed during pagination")
        if str(scope.get("cursor") or "") != expected_cursor:
            raise BusinessApiError("analysis projection cursor scope changed during pagination")

        revision = str(payload.get("projection_revision") or "")
        if not revision:
            raise BusinessApiError("analysis projection revision is missing")
        if projection_revision and revision != projection_revision:
            raise BusinessApiError("analysis projection revision changed during pagination")
        projection_revision = revision
        page_components = payload.get("component_revisions")
        if not isinstance(page_components, dict) or not page_components:
            raise BusinessApiError("analysis projection component revisions are missing")
        if component_revisions is not None and page_components != component_revisions:
            raise BusinessApiError("analysis projection component revisions changed during pagination")
        component_revisions = dict(page_components)
        page_generated_at = str(payload.get("generated_at") or "")
        if not page_generated_at:
            raise BusinessApiError("analysis projection timestamp is missing")
        if generated_at and page_generated_at != generated_at:
            raise BusinessApiError("analysis projection timestamp changed during pagination")
        generated_at = page_generated_at

        canonical_hash = str(payload.get("canonical_hash") or "")
        if not canonical_hash or canonical_hash != _analysis_page_canonical_hash(payload):
            raise BusinessApiError("analysis projection canonical hash is invalid")
        canonical_hashes.append(canonical_hash)
        page_rows = payload.get("rows")
        if not isinstance(page_rows, list):
            raise BusinessApiError("analysis projection rows are malformed")
        for row in page_rows:
            clean_row = _analysis_projection_row(row, clean_view_key)
            row_key = clean_row["row_key"]
            if row_key in seen_row_keys:
                raise BusinessApiError("analysis projection row repeated during pagination")
            seen_row_keys.add(row_key)
            rows.append(clean_row)

        has_more = payload.get("has_more")
        next_cursor = str(payload.get("next_cursor") or "")
        if not isinstance(has_more, bool):
            raise BusinessApiError("analysis projection pagination state is malformed")
        if has_more:
            if not next_cursor:
                raise BusinessApiError("analysis projection cursor did not advance")
            if index == len(envelopes) - 1:
                raise BusinessApiError("analysis projection aggregate is incomplete")
            expected_cursor = next_cursor
        else:
            if next_cursor:
                raise BusinessApiError("analysis projection terminal cursor is not empty")
            if index != len(envelopes) - 1:
                raise BusinessApiError("analysis projection ended before the last page")
            expected_cursor = ""

    aggregate_payload = {
        "schema_version": ANALYSIS_PROJECTION_SCHEMA_VERSION,
        "view_key": clean_view_key,
        "projection_revision": projection_revision,
        "component_revisions": component_revisions or {},
        "generated_at": generated_at,
        "project_ids": list(effective_project_ids or ()),
        "rows": rows,
        "limit": clean_page_size,
        "has_more": False,
        "next_cursor": "",
        "page_canonical_hashes": canonical_hashes,
        "complete": True,
    }
    aggregate_payload["aggregate_hash"] = _canonical_json_hash(aggregate_payload)
    first = envelopes[0]
    return {
        "read_model": "analysis_projection",
        "snapshot_version": str(first.get("snapshot_version") or ""),
        "generated_at": generated_at,
        "scope": _analysis_projection_scope(
            view_key=clean_view_key,
            project_ids=clean_project_ids,
            page_size=clean_page_size,
        ),
        "payload": aggregate_payload,
    }


def analysis_projection_result_from_entry(
    entry: ReadCacheEntry,
    *,
    source: str,
    diagnostic: str = "",
) -> AnalysisProjectionReadResult:
    payload = _analysis_projection_payload(entry.envelope)
    view_key = str(payload.get("view_key") or "")
    try:
        clean_view_key = _analysis_view_key(view_key)
        if (
            payload.get("schema_version") != ANALYSIS_PROJECTION_SCHEMA_VERSION
            or payload.get("complete") is not True
            or payload.get("has_more") is not False
            or str(payload.get("next_cursor") or "")
        ):
            raise BusinessApiError("cached analysis projection is incomplete")
        aggregate_hash = str(payload.get("aggregate_hash") or "")
        check_payload = dict(payload)
        check_payload.pop("aggregate_hash", None)
        if not aggregate_hash or aggregate_hash != _canonical_json_hash(check_payload):
            raise BusinessApiError("cached analysis projection aggregate hash is invalid")
        raw_rows = payload.get("rows")
        if not isinstance(raw_rows, list):
            raise BusinessApiError("cached analysis projection rows are malformed")
        rows = tuple(_analysis_projection_row(row, clean_view_key) for row in raw_rows)
        components = payload.get("component_revisions")
        if not isinstance(components, dict) or not components:
            raise BusinessApiError("cached analysis projection component revisions are missing")
        projection_revision = str(payload.get("projection_revision") or "")
        generated_at = str(payload.get("generated_at") or "")
        if not projection_revision or not generated_at:
            raise BusinessApiError("cached analysis projection revision is missing")
    except Exception as exc:  # noqa: BLE001 - malformed cache never reaches local fallback
        return _unavailable_analysis_projection(
            view_key,
            str(exc) or "cached analysis projection payload is malformed",
        )
    return AnalysisProjectionReadResult(
        rows=rows,
        source=source,
        view_key=clean_view_key,
        projection_revision=projection_revision,
        component_revisions=dict(components),
        project_ids=_clean_project_ids(tuple(payload.get("project_ids") or ())),
        generated_at=generated_at,
        canonical_hashes=tuple(
            str(value) for value in payload.get("page_canonical_hashes") or () if value
        ),
        aggregate_hash=aggregate_hash,
        etag=entry.etag,
        stale=not entry.fresh,
        diagnostic=str(diagnostic or ""),
    )


def _analysis_view_key(view_key: str) -> str:
    clean_view_key = str(view_key or "").strip()
    if clean_view_key not in ANALYSIS_PROJECTION_VIEW_KEYS:
        raise BusinessApiError(f"unsupported analysis projection view: {clean_view_key}")
    return clean_view_key


def _analysis_projection_scope(
    *,
    view_key: str,
    project_ids: tuple[str, ...],
    page_size: int,
) -> dict[str, Any]:
    return {
        "view_key": _analysis_view_key(view_key),
        "project_ids": _clean_project_ids(project_ids),
        "page_size": max(1, min(int(page_size or 100), 250)),
    }


def _analysis_projection_payload(envelope: dict[str, Any]) -> dict[str, Any]:
    payload = envelope.get("payload")
    return payload if isinstance(payload, dict) else {}


def _analysis_projection_has_more(envelope: dict[str, Any]) -> bool:
    return _analysis_projection_payload(envelope).get("has_more") is True


def _analysis_projection_next_cursor(envelope: dict[str, Any]) -> str:
    return str(_analysis_projection_payload(envelope).get("next_cursor") or "")


def _analysis_page_canonical_hash(payload: dict[str, Any]) -> str:
    canonical_payload = dict(payload)
    canonical_payload.pop("canonical_hash", None)
    return _canonical_json_hash(canonical_payload)


def _canonical_json_hash(value: dict[str, Any]) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_analysis_response_etag(response: ConditionalReadResult) -> None:
    if response.envelope is None:
        raise BusinessApiError("analysis projection response payload is missing")
    payload = _analysis_projection_payload(response.envelope)
    canonical_hash = str(payload.get("canonical_hash") or "")
    if not canonical_hash or response.etag != f'"{canonical_hash}"':
        raise BusinessApiError("analysis projection ETag does not match canonical hash")


def _analysis_projection_row(row: Any, view_key: str) -> dict[str, Any]:
    if not isinstance(row, dict) or set(row) != {
        "row_key",
        "section",
        "group_key",
        "values",
    }:
        raise BusinessApiError("analysis projection row shape is malformed")
    row_key = str(row.get("row_key") or "")
    section = str(row.get("section") or "")
    group_key = str(row.get("group_key") or "")
    values = row.get("values")
    if not row_key or not section or not group_key or not isinstance(values, dict):
        raise BusinessApiError("analysis projection row shape is malformed")
    expected_fields = ANALYSIS_PROJECTION_VALUE_FIELDS[_analysis_view_key(view_key)]
    if set(values) != expected_fields:
        raise BusinessApiError("analysis projection display aliases are malformed")
    _validate_analysis_presentation_row(
        view_key=view_key,
        row_key=row_key,
        values=values,
    )
    return {
        "row_key": row_key,
        "section": section,
        "group_key": group_key,
        "values": dict(values),
    }


def _validate_analysis_presentation_row(
    *,
    view_key: str,
    row_key: str,
    values: dict[str, Any],
) -> None:
    if view_key not in {"cost_code", "fee_category"}:
        return
    row_kind = str(values.get("row_kind") or "")
    parent_row_key = str(values.get("parent_row_key") or "")
    merge_group = str(values.get("merge_group") or "")
    cost_code_level = values.get("cost_code_level")
    is_group = values.get("is_group")
    if (
        row_kind not in {"header", "detail"}
        or type(cost_code_level) is not int
        or int(cost_code_level) not in {1, 2, 3, 4}
        or type(is_group) is not bool
        or not merge_group
    ):
        raise BusinessApiError("analysis projection presentation metadata is malformed")
    if row_kind == "header":
        if parent_row_key or is_group is not True:
            raise BusinessApiError("analysis projection header hierarchy is malformed")
    elif (
        not parent_row_key
        or parent_row_key == row_key
        or is_group is not False
    ):
        raise BusinessApiError("analysis projection detail hierarchy is malformed")
    if view_key == "cost_code" and row_kind == "detail":
        if not all(
            str(values.get(field) or "").strip()
            for field in ("source_key", "record_key", "row_id")
        ):
            raise BusinessApiError(
                "analysis projection detail identity is incomplete"
            )
        if (
            type(values.get("record_id")) is not int
            or int(values.get("record_id") or 0) <= 0
        ):
            raise BusinessApiError(
                "analysis projection detail identity is incomplete"
            )
    if view_key == "cost_code":
        footer_own = values.get("footer_own")
        footer_fields = {
            "bg_amount",
            "subject_incurred_dynamic_cost",
            "subject_unincurred_dynamic_cost",
            "subject_dynamic_cost",
            "subject_budget_overrun",
            "subject_budget_surplus",
            "subject_contract_amount",
        }
        if row_kind == "header":
            if not isinstance(footer_own, dict) or set(footer_own) != footer_fields:
                raise BusinessApiError(
                    "analysis projection footer authority is malformed"
                )
            if any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                for value in footer_own.values()
            ):
                raise BusinessApiError(
                    "analysis projection footer authority is malformed"
                )
        elif footer_own != {}:
            raise BusinessApiError(
                "analysis projection detail contains financial footer facts"
            )


def _unavailable_analysis_projection(
    view_key: str,
    diagnostic: str,
) -> AnalysisProjectionReadResult:
    return AnalysisProjectionReadResult(
        rows=(),
        source=API_UNAVAILABLE_SOURCE,
        view_key=str(view_key or "").strip(),
        stale=False,
        diagnostic=str(diagnostic or "business api is unavailable"),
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
    supplier_rows = []
    for row in items:
        vendor_uid = str(row.get("vendor_uid") or row.get("vendor_id") or "").strip()
        vendor_name = str(row.get("vendor_name") or row.get("name") or "").strip()
        if not vendor_uid and not vendor_name:
            continue
        vendor_number = str(row.get("vendor_number") or vendor_uid).strip()
        vendors.append(make_vendor(vendor_uid, vendor_name, vendor_number=vendor_number))
        supplier_rows.append({**row, "vendor_id": vendor_uid, "vendor_name": vendor_name})
    index = VendorIndex(vendors)
    index.supplier_rows = supplier_rows
    return index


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


def _business_permission_from_envelope(
    envelope: dict[str, Any],
    *,
    source: str,
    action: str,
) -> EditBusinessPermissionResult | None:
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        return None
    actions = payload.get("actions")
    if not isinstance(actions, dict):
        return None
    clean_action = str(action or "").strip()
    decision = actions.get(clean_action)
    if decision is None and clean_action == "edit_business_data":
        decision = actions.get("edit_business")
    if not isinstance(decision, dict):
        return None
    return EditBusinessPermissionResult(
        allowed=bool(decision.get("allowed")),
        reason=str(decision.get("reason") or ""),
        source=source,
        snapshot_version=str(envelope.get("snapshot_version") or ""),
    )


def _business_permission_snapshot_from_envelope(
    envelope: dict[str, Any],
    *,
    expected_user_id: str,
    expected_project_uid: str,
) -> tuple[dict[tuple[str, str], EditBusinessPermissionResult], str]:
    from .permission_contract import RULE_OVERRIDABLE_ACTIONS

    if not isinstance(envelope, dict):
        raise BusinessApiError("permission snapshot envelope is malformed")
    read_model = str(envelope.get("read_model") or "")
    if read_model not in {"permission_self", "permissions_self"}:
        raise BusinessApiError("permission snapshot read model is invalid")
    scope = envelope.get("scope")
    if (
        not isinstance(scope, dict)
        or str(scope.get("project_uid") or "").strip() != expected_project_uid
    ):
        raise BusinessApiError("permission snapshot scope identity is invalid")
    payload = envelope.get("payload")
    if (
        not isinstance(payload, dict)
        or str(payload.get("user_id") or "").strip() != expected_user_id
        or str(payload.get("project_uid") or "").strip() != expected_project_uid
    ):
        raise BusinessApiError("permission snapshot user or project identity is invalid")
    snapshot_version = str(envelope.get("snapshot_version") or "").strip()
    canonical = json.dumps(
        {"read_model": read_model, "scope": scope, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    expected_version = (
        f"{read_model}:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:16]}"
    )
    if snapshot_version != expected_version:
        raise BusinessApiError("permission snapshot revision hash is invalid")
    actions = payload.get("actions")
    if not isinstance(actions, dict):
        raise BusinessApiError("permission snapshot actions are malformed")
    missing = sorted(set(RULE_OVERRIDABLE_ACTIONS) - set(actions))
    if missing:
        raise BusinessApiError(
            "permission snapshot is incomplete: " + ", ".join(missing)
        )
    decisions: dict[tuple[str, str], EditBusinessPermissionResult] = {}
    for action in RULE_OVERRIDABLE_ACTIONS:
        decision = actions.get(action)
        if (
            not isinstance(decision, dict)
            or not isinstance(decision.get("allowed"), bool)
            or not isinstance(decision.get("reason"), str)
        ):
            raise BusinessApiError(f"permission snapshot decision is invalid: {action}")
        decisions[(expected_project_uid, action)] = EditBusinessPermissionResult(
            allowed=decision["allowed"],
            reason=decision["reason"],
            source="api_live",
            snapshot_version=snapshot_version,
        )
    return decisions, snapshot_version


def _unavailable_business_permission_snapshot(
    user_id: str,
    project_uids: tuple[str, ...],
    diagnostic: str,
) -> BusinessPermissionSnapshotReadResult:
    return BusinessPermissionSnapshotReadResult(
        user_id=str(user_id or ""),
        project_uids=tuple(project_uids),
        decisions=MappingProxyType({}),
        source=API_UNAVAILABLE_SOURCE,
        snapshot_versions=MappingProxyType({}),
        diagnostic=str(diagnostic or "business API permission snapshot is unavailable"),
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
    aggregate_hash: str,
) -> dict[str, Any]:
    first = envelopes[0] if envelopes else {}
    projection_revision = str(first.get("snapshot_version") or "")
    page_hashes = [
        str((envelope.get("payload") or {}).get("canonical_hash") or "")
        for envelope in envelopes
    ]
    payload = {
        "schema_version": "source_transactions.v2",
        "rows": list(rows),
        "limit": int(scope.get("page_size") or 0),
        "has_more": False,
        "next_cursor": "",
        "source_keys": list(scope.get("source_keys") or ()),
        "projection_revision": projection_revision,
        "aggregate_hash": str(aggregate_hash or ""),
        "page_canonical_hashes": page_hashes,
        "complete": True,
    }
    payload["cache_hash"] = _canonical_json_hash(payload)
    return {
        "read_model": "source_transactions",
        "snapshot_version": projection_revision,
        "content_hash": str(aggregate_hash or ""),
        "generated_at": str(first.get("generated_at") or ""),
        "scope": dict(scope),
        "payload": payload,
    }


def _validate_source_transactions_page(
    envelope: dict[str, Any],
    *,
    expected_snapshot_version: str,
    expected_aggregate_hash: str,
    expected_source_keys: tuple[str, ...],
    expected_limit: int,
) -> None:
    """Fail closed before a keyset page can enter the atomic combined snapshot."""
    if not isinstance(envelope, dict):
        raise BusinessApiError("source transactions page is malformed")
    snapshot_version = str(envelope.get("snapshot_version") or "")
    if not snapshot_version:
        raise BusinessApiError("source transactions page revision is missing")
    if expected_snapshot_version and snapshot_version != expected_snapshot_version:
        raise BusinessApiError("source transactions revision changed during pagination")
    payload = envelope.get("payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
        raise BusinessApiError("source transactions page rows are malformed")
    if str(payload.get("schema_version") or "") != "source_transactions.v2":
        raise BusinessApiError("source transactions schema version is invalid")
    if str(payload.get("projection_revision") or "") != snapshot_version:
        raise BusinessApiError("source transactions projection revision mismatch")
    aggregate_hash = str(payload.get("aggregate_hash") or "")
    if not aggregate_hash:
        raise BusinessApiError("source transactions aggregate hash is missing")
    if expected_aggregate_hash and aggregate_hash != expected_aggregate_hash:
        raise BusinessApiError("source transactions aggregate hash changed during pagination")
    if tuple(payload.get("source_keys") or ()) != tuple(expected_source_keys):
        raise BusinessApiError("source transactions source scope changed during pagination")
    if int(payload.get("limit") or 0) != int(expected_limit):
        raise BusinessApiError("source transactions page size changed during pagination")
    declared_hash = str(payload.get("canonical_hash") or "")
    canonical_payload = dict(payload)
    canonical_payload.pop("canonical_hash", None)
    actual_hash = _canonical_json_hash(canonical_payload)
    if not declared_hash or declared_hash != actual_hash:
        raise BusinessApiError("source transactions canonical hash mismatch")
    has_more = payload.get("has_more")
    next_cursor = str(payload.get("next_cursor") or "")
    if not isinstance(has_more, bool):
        raise BusinessApiError("source transactions has_more flag is malformed")
    if has_more and not next_cursor:
        raise BusinessApiError("source transactions continuation cursor is missing")
    if not has_more and next_cursor:
        raise BusinessApiError("source transactions terminal cursor is not empty")


def _source_transactions_from_envelope(
    envelope: dict[str, Any],
    *,
    source: str,
) -> SourceTransactionsReadResult | None:
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        return None
    raw_rows = payload.get("rows")
    if (
        not isinstance(raw_rows, list)
        or str(payload.get("schema_version") or "") != "source_transactions.v2"
        or payload.get("complete") is not True
        or payload.get("has_more") is not False
        or str(payload.get("next_cursor") or "")
    ):
        return None
    projection_revision = str(payload.get("projection_revision") or "")
    aggregate_hash = str(payload.get("aggregate_hash") or "")
    cache_hash = str(payload.get("cache_hash") or "")
    check_payload = dict(payload)
    check_payload.pop("cache_hash", None)
    if (
        not projection_revision
        or projection_revision != str(envelope.get("snapshot_version") or "")
        or not aggregate_hash
        or aggregate_hash != str(envelope.get("content_hash") or "")
        or not cache_hash
        or cache_hash != _canonical_json_hash(check_payload)
    ):
        return None
    rows = [dict(row) for row in raw_rows if isinstance(row, dict)]
    return SourceTransactionsReadResult(
        records=_records_from_source_transaction_rows(rows),
        source=source,
        snapshot_version=str(envelope.get("snapshot_version") or ""),
        content_hash=aggregate_hash,
    )


def _records_from_source_transaction_rows(rows: list[dict[str, Any]]) -> list[Record]:
    records: list[Record] = []
    for idx, row in enumerate(rows):
        raw = {key: _clean(row.get(key)) for key in COLUMN_KEYS}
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


def _local_business_permission(
    db,
    *,
    user_id: str,
    project_uid: str,
    action: str,
) -> EditBusinessPermissionResult:
    from costflow.services.permissions import PermissionService

    decision = PermissionService(db).check(
        str(user_id or ""),
        str(action or ""),
        scope={"project_id": str(project_uid or "")},
    )
    return EditBusinessPermissionResult(
        allowed=bool(decision.allowed),
        reason=str(decision.reason or ""),
        source="local_db",
    )
