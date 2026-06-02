"""Scope filtering services for independent CostFlow windows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ..db import Database
from ..master_data_sync import LOCAL_ORG_ID
from .analysis_views import AnalysisRow, AnalysisView, UnifiedAnalysisPresenter
from .permissions import ACTION_EDIT_BUSINESS, PermissionDecision, PermissionService
from .project_views import (
    CostSummaryFilter,
    CostSummaryPresenter,
    PresentedView,
    ui_analysis_overrides_by_project,
)
from .reports import ReportScope, SCOPE_COST_OWNER, SCOPE_PROJECT_ID, SCOPE_PROJECT_TYPE

SCOPE_COST_OWNER_KEY = "cost_owner"
SCOPE_PROJECT_TYPE_KEY = "project_type"
SCOPE_PROJECT_ID_KEY = "project_id"


@dataclass(frozen=True)
class Scope:
    scope_type: str
    scope_key: str
    scope_keys: tuple[str, ...] = ()

    def keys(self) -> tuple[str, ...]:
        values = self.scope_keys or (self.scope_key,)
        return tuple(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))

    def as_report_scope(self) -> ReportScope:
        return ReportScope(self.scope_type, self.scope_key)


def scoped_column_view_key(scope: Scope, mode) -> str:
    """Stable ColumnPreferenceService view_key for a scoped workbench mode."""
    keys = "|".join(sorted(scope.keys()))
    mode_value = getattr(mode, "value", str(mode))
    return f"scoped:{scope.scope_type}:{keys}:{mode_value}"


@dataclass(frozen=True)
class ScopedWindowEntry:
    scope: Scope
    project_ids: tuple[str, ...]


class ScopedViewService:
    """Applies cost_owner/project_type/project_id scopes to existing presenters."""

    def __init__(
        self,
        db: Database,
        *,
        org_id: str = LOCAL_ORG_ID,
        permission_service: PermissionService | None = None,
    ):
        self.db = db
        self.org_id = org_id
        self.permissions = permission_service or PermissionService(db, org_id=org_id)

    def open_scope(self, scope: Scope) -> ScopedWindowEntry:
        return ScopedWindowEntry(scope, tuple(sorted(self.project_ids_for_scope(scope))))

    def project_ids_for_scope(self, scope: Scope) -> set[str]:
        keys = set(scope.keys())
        if not keys:
            return set()
        if scope.scope_type == SCOPE_PROJECT_ID_KEY:
            return keys
        profile_ids = self._project_ids_from_profile(scope)
        presenter_ids = self._project_ids_from_cost_summary(scope)
        override_ids = _project_ids_from_ui_overrides(self.db, scope)
        return profile_ids | presenter_ids | override_ids

    def _project_ids_from_profile(self, scope: Scope) -> set[str]:
        keys = set(scope.keys())
        if scope.scope_type == SCOPE_COST_OWNER_KEY:
            placeholders = ",".join("?" for _ in keys)
            rows = self.db.fetchall(
                f"""
                SELECT project_id FROM cloud_project_profile
                WHERE org_id=? AND is_deleted=0 AND cost_owner IN ({placeholders})
                """,
                [self.org_id, *sorted(keys)],
            )
            return {str(row["project_id"]) for row in rows}
        if scope.scope_type == SCOPE_PROJECT_TYPE_KEY:
            placeholders = ",".join("?" for _ in keys)
            rows = self.db.fetchall(
                f"""
                SELECT project_id FROM cloud_project_profile
                WHERE org_id=? AND is_deleted=0 AND project_type IN ({placeholders})
                """,
                [self.org_id, *sorted(keys)],
            )
            return {str(row["project_id"]) for row in rows}
        raise ValueError(f"Unsupported scope type: {scope.scope_type}")

    def _project_ids_from_cost_summary(self, scope: Scope) -> set[str]:
        view = self.cost_summary(scope)
        return {
            str(row.values.get("summary_project_id") or "")
            for row in view.confirmed_rows
            if row.values.get("summary_project_id")
        }

    def cost_summary(
        self,
        scope: Scope,
        presenter: CostSummaryPresenter | None = None,
        *,
        include_unconfirmed: bool = False,
    ) -> PresentedView:
        presenter = presenter or CostSummaryPresenter(self.db, org_id=self.org_id)
        filters = self._cost_summary_filter(scope)
        return presenter.build_view(filters=filters, include_unconfirmed=include_unconfirmed)

    def filter_analysis_view(self, view: AnalysisView, scope: Scope) -> AnalysisView:
        project_ids = self.project_ids_for_scope(scope)
        rows = tuple(
            row
            for row in (_filter_analysis_row(row, project_ids) for row in view.rows)
            if row is not None
        )
        metadata = dict(view.metadata)
        metadata["scope"] = {"scope_type": scope.scope_type, "scope_key": scope.scope_key}
        return AnalysisView(view.view_key, rows, view.warnings, metadata)

    def analysis_view(self, scope: Scope, presenter: UnifiedAnalysisPresenter, build_method: str) -> AnalysisView:
        view = getattr(presenter, build_method)()
        return self.filter_analysis_view(view, scope)

    def report_scope(self, scope: Scope) -> ReportScope:
        if scope.scope_type == SCOPE_COST_OWNER_KEY:
            return ReportScope(SCOPE_COST_OWNER, scope.scope_key)
        if scope.scope_type == SCOPE_PROJECT_TYPE_KEY:
            return ReportScope(SCOPE_PROJECT_TYPE, scope.scope_key)
        if scope.scope_type == SCOPE_PROJECT_ID_KEY:
            return ReportScope(SCOPE_PROJECT_ID, scope.scope_key)
        raise ValueError(f"Unsupported scope type: {scope.scope_type}")

    def labor_entries(self, scope: Scope) -> tuple[Mapping[str, Any], ...]:
        project_ids = self.project_ids_for_scope(scope)
        if not project_ids:
            return ()
        placeholders = ",".join("?" for _ in project_ids)
        rows = self.db.fetchall(
            f"""
            SELECT * FROM cloud_labor_entries
            WHERE org_id=? AND is_deleted=0 AND project_id IN ({placeholders})
            ORDER BY worker_name, source_request_no
            """,
            [self.org_id, *sorted(project_ids)],
        )
        return tuple({key: row[key] for key in row.keys()} for row in rows)

    def contract_ledger(self, scope: Scope) -> tuple[Mapping[str, Any], ...]:
        project_ids = self.project_ids_for_scope(scope)
        if not project_ids:
            return ()
        placeholders = ",".join("?" for _ in project_ids)
        rows = self.db.fetchall(
            f"""
            SELECT * FROM cloud_contract_ledger
            WHERE org_id=? AND is_deleted=0 AND project_id IN ({placeholders})
            ORDER BY contract_no
            """,
            [self.org_id, *sorted(project_ids)],
        )
        return tuple({key: row[key] for key in row.keys()} for row in rows)

    def can_edit_scope(self, user_id: str, scope: Scope) -> PermissionDecision:
        project_ids = self.project_ids_for_scope(scope)
        for project_id in project_ids:
            decision = self.permissions.check(
                user_id,
                ACTION_EDIT_BUSINESS,
                scope={"project_id": project_id, "scope_type": scope.scope_type},
            )
            if not decision.allowed:
                return decision
        return PermissionDecision(
            True,
            "user can edit every project in scope",
            ACTION_EDIT_BUSINESS,
            user_id,
            {"scope_type": scope.scope_type, "scope_key": scope.scope_key, "scope_keys": scope.keys()},
        )

    def _cost_summary_filter(self, scope: Scope) -> CostSummaryFilter:
        keys = frozenset(scope.keys())
        if scope.scope_type == SCOPE_COST_OWNER_KEY:
            return CostSummaryFilter(cost_owners=keys)
        if scope.scope_type == SCOPE_PROJECT_TYPE_KEY:
            return CostSummaryFilter(project_types=keys)
        if scope.scope_type == SCOPE_PROJECT_ID_KEY:
            return CostSummaryFilter(project_ids=keys)
        raise ValueError(f"Unsupported scope type: {scope.scope_type}")


def _project_ids_from_ui_overrides(db: Database, scope: Scope) -> set[str]:
    """Match legacy grid override cells when profile scope columns are blank."""
    keys = set(scope.keys())
    if not keys:
        return set()
    if scope.scope_type == SCOPE_COST_OWNER_KEY:
        field = "summary_cost_owner"
    elif scope.scope_type == SCOPE_PROJECT_TYPE_KEY:
        field = "summary_project_type"
    else:
        return set()
    return {
        project_id
        for project_id, row_vals in ui_analysis_overrides_by_project(db).items()
        if str(row_vals.get(field) or "") in keys
    }


def _filter_analysis_row(row: AnalysisRow, project_ids: set[str]) -> AnalysisRow | None:
    children = tuple(
        child
        for child in (_filter_analysis_row(child, project_ids) for child in row.children)
        if child is not None
    )
    row_project_id = str(row.values.get("project_id") or "")
    row_matches = row_project_id in project_ids if row_project_id else False
    if row.children:
        if not children:
            return None
        return AnalysisRow(row.row_key, row.section, row.group_key, row.values, children)
    return row if row_matches else None
