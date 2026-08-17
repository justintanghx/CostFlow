"""SQLite-backed read-model provider for Phase 2 bring-up.

This provider is a bridge for local verification and initial migration work. It
reuses the current repository adapters and presenters so the business API can
emit stable, versioned envelopes before the cloud read tables are fully live.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from costflow.db import OffProcessCostDAO, open_db
from costflow.master_data_sync import LOCAL_ORG_ID
from costflow.services.project_views import (
    CostSummaryFilter,
    CostSummaryPresenter,
    ProjectInfoPresenter,
)
from costflow.services.repository_adapters import (
    SQLitePermissionReadAdapter,
    SQLiteProjectRepositoryAdapter,
    SQLiteVendorRepositoryAdapter,
)

from .models import UserContext
from .read_models import ReadModelUnavailable


class SQLiteReadModelProvider:
    def __init__(self, db_path: str, *, org_id: str = LOCAL_ORG_ID) -> None:
        self.db = open_db(db_path)
        self.projects = SQLiteProjectRepositoryAdapter(self.db, org_id=org_id)
        self.vendors = SQLiteVendorRepositoryAdapter(self.db, org_id=org_id)
        self.permissions = SQLitePermissionReadAdapter(self.db)
        self.project_info_presenter = ProjectInfoPresenter(self.db, org_id=org_id)
        self.cost_summary_presenter = CostSummaryPresenter(self.db, org_id=org_id)

    def source_projection_coverage(self) -> dict[str, Any]:
        """SQLite renders legacy source rows directly, without the cloud job chain."""

        return {
            "complete": True,
            "authority": "sqlite_direct_source_rows",
            "source_count": 0,
            "required_job_types": [],
            "sources": [],
        }

    def project_master(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in self.projects.list_projects():
            payload = asdict(item)
            payload["revision"] = self._revision("project_master", item.project_uid)
            rows.append(payload)
        return rows

    def vendor_master(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in self.vendors.list_vendors():
            payload = asdict(item)
            payload["revision"] = self._revision("vendor_master", item.vendor_uid)
            rows.append(payload)
        return rows

    def permission_self(self, *, user: UserContext, project_uid: str = "") -> dict[str, Any]:
        decision = self.permissions.can_edit_business(
            actor_user_id=user.user_id,
            project_uid=project_uid,
        )
        return {
            "user_id": user.user_id,
            "role": user.role,
            "display_name": user.display_name,
            "project_ids": list(user.project_ids),
            "project_uid": project_uid,
            "actions": {
                "edit_business": {
                    "allowed": decision.allowed,
                    "reason": decision.reason,
                }
            },
        }

    def project_info(self) -> dict[str, Any]:
        view = self.project_info_presenter.build_view()
        active_custom_columns = self._custom_columns("project_info")
        all_custom_columns = self._custom_columns("project_info", include_deleted=True)
        if view is None:
            return {
                "view_key": "project_info",
                "rows": [],
                "hidden_columns": [],
                "custom_columns": active_custom_columns,
                "all_custom_columns": all_custom_columns,
                "entity_revisions": {},
            }
        payload = asdict(view)
        payload["custom_columns"] = active_custom_columns
        payload["all_custom_columns"] = all_custom_columns
        entity_revisions = {
            row.row_key: self._revision("project_profile", row.row_key)
            for row in view.confirmed_rows
            if str(row.row_key or "").strip()
        }
        entity_revisions.update(
            {
                entity_id: self._revision("custom_cell_value", entity_id)
                for entity_id in self._project_info_custom_cell_entity_ids(
                    view,
                    column_rows=active_custom_columns,
                )
            }
        )
        payload["entity_revisions"] = entity_revisions
        return payload

    def cost_summary(
        self,
        *,
        user: UserContext,
        project_ids: tuple[str, ...] = (),
        project_types: tuple[str, ...] = (),
        cost_owners: tuple[str, ...] = (),
        include_unconfirmed: bool = True,
        cached_only: bool = False,
    ) -> dict[str, Any]:
        filters = CostSummaryFilter(
            cost_owners=frozenset(cost_owners),
            project_types=frozenset(project_types),
            project_ids=frozenset(project_ids),
        )
        view = self.cost_summary_presenter.build_view(
            filters=filters,
            user_id=user.user_id,
            include_unconfirmed=include_unconfirmed,
            cached_only=cached_only,
        )
        active_custom_columns = self._custom_columns("cost_summary")
        all_custom_columns = self._custom_columns("cost_summary", include_deleted=True)
        if view is None:
            return {
                "view_key": "cost_summary",
                "rows": [],
                "hidden_columns": [],
                "custom_columns": active_custom_columns,
                "all_custom_columns": all_custom_columns,
                "cached_only": True,
                "cache_hit": False,
                "entity_revisions": {},
            }
        payload = asdict(view)
        payload["custom_columns"] = active_custom_columns
        payload["all_custom_columns"] = all_custom_columns
        payload["cached_only"] = cached_only
        payload["cache_hit"] = True
        entity_revisions = {
            entity_id: self._revision("project_cost_override", entity_id)
            for entity_id in self._cost_summary_override_entity_ids(view)
        }
        entity_revisions.update(
            {
                entity_id: self._revision("custom_cell_value", entity_id)
                for entity_id in self._cost_summary_custom_cell_entity_ids(
                    view,
                    column_rows=active_custom_columns,
                )
            }
        )
        payload["entity_revisions"] = entity_revisions
        return payload

    def off_process_costs(self) -> dict[str, Any]:
        return {
            "rows": OffProcessCostDAO(self.db).list("local"),
        }

    def source_transactions(
        self,
        *,
        source_keys: tuple[str, ...] = (),
        limit: int = 500,
        offset: int = 0,
        cursor: str = "",
    ) -> dict[str, Any]:
        if str(cursor or "").strip():
            raise ReadModelUnavailable(
                "revision-bound source pagination requires the PostgreSQL provider"
            )
        clean_source_keys = tuple(
            dict.fromkeys(str(item or "").strip() for item in source_keys if str(item or "").strip())
        )
        clean_limit = max(1, min(int(limit or 500), 1000))
        clean_offset = max(0, int(offset or 0))
        where = ""
        params: list[object] = []
        if clean_source_keys:
            placeholders = ",".join("?" for _ in clean_source_keys)
            where = f"WHERE source_key IN ({placeholders})"
            params.extend(clean_source_keys)
        rows = self.db.fetchall(
            f"""
            SELECT *
            FROM source_transactions
            {where}
            ORDER BY source_key ASC, imported_at DESC, source_row ASC, record_key ASC
            LIMIT ? OFFSET ?
            """,
            tuple(params + [clean_limit + 1, clean_offset]),
        )
        page_rows = rows[:clean_limit]
        return {
            "rows": [{key: row[key] for key in row.keys()} for row in page_rows],
            "limit": clean_limit,
            "offset": clean_offset,
            "has_more": len(rows) > clean_limit,
            "source_keys": list(clean_source_keys),
        }

    def flow_projection(
        self,
        *,
        project_ids: tuple[str, ...],
        limit: int = 200,
        cursor: str = "",
    ) -> dict[str, Any]:
        del project_ids, limit, cursor
        raise ReadModelUnavailable(
            "flow projection requires migration 019 and the PostgreSQL read-model provider"
        )

    def analysis_projection(
        self,
        *,
        view_key: str,
        project_ids: tuple[str, ...],
        limit: int = 100,
        cursor: str = "",
    ) -> dict[str, Any]:
        del view_key, project_ids, limit, cursor
        raise ReadModelUnavailable(
            "analysis projections require migrations 019/026 and the PostgreSQL provider"
        )

    def project_budget(self, *, project_id: str, limit: int = 100, cursor: str = "") -> dict[str, Any]:
        del project_id, limit, cursor
        raise ReadModelUnavailable("project budget read model requires the PostgreSQL provider")

    def contract_ledger(
        self, *, project_ids: tuple[str, ...], limit: int = 200, cursor: str = ""
    ) -> dict[str, Any]:
        del project_ids, limit, cursor
        raise ReadModelUnavailable("contract ledger read model requires the PostgreSQL provider")

    def cost_report(
        self, *, project_ids: tuple[str, ...], limit: int = 100, cursor: str = ""
    ) -> dict[str, Any]:
        del project_ids, limit, cursor
        raise ReadModelUnavailable("cost report read model requires the PostgreSQL provider")

    def source_metadata(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        raise ReadModelUnavailable("source metadata requires the PostgreSQL provider")

    def knowledge_base(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        raise ReadModelUnavailable("knowledge base requires the PostgreSQL provider")

    def reconciliation_results(
        self, *, limit: int = 200, cursor: str = ""
    ) -> dict[str, Any]:
        del limit, cursor
        raise ReadModelUnavailable("reconciliation results require the PostgreSQL provider")

    def ai_cost_analysis(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        raise ReadModelUnavailable("AI cost analysis requires the PostgreSQL provider")

    def source_versions(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        raise ReadModelUnavailable("source versions require the PostgreSQL provider")

    def source_import_versions(
        self, *, limit: int = 200, cursor: str = ""
    ) -> dict[str, Any]:
        del limit, cursor
        raise ReadModelUnavailable("source import versions require the PostgreSQL provider")

    def _custom_columns(
        self, view_key: str, *, include_deleted: bool = False
    ) -> list[dict[str, Any]]:
        where_deleted = "" if include_deleted else "AND is_deleted=0"
        rows = self.db.fetchall(
            f"""
            SELECT *
            FROM cloud_custom_columns
            WHERE org_id=? AND view_key=? {where_deleted}
            ORDER BY order_index ASC, column_key ASC
            """,
            (self.projects.org_id, str(view_key or "").strip()),
        )
        return [{key: row[key] for key in row.keys()} for row in rows]

    def _revision(self, entity_type: str, entity_id: str) -> int:
        try:
            row = self.db.fetchone(
                "SELECT revision FROM business_revisions WHERE entity_key=?",
                (f"{str(entity_type or '').strip()}:{str(entity_id or '').strip()}",),
            )
        except Exception:
            return 0
        return int(row["revision"]) if row is not None else 0

    @staticmethod
    def _cost_summary_override_entity_ids(view) -> tuple[str, ...]:
        entity_ids: list[str] = []
        for row in view.confirmed_rows:
            project_uid = str(row.values.get("summary_project_id") or row.row_key or "").strip()
            if not project_uid:
                continue
            entity_ids.append(f"{project_uid}:override_pending_cost")
            entity_ids.append(f"{project_uid}:override_pending_cost_note")
        return tuple(dict.fromkeys(entity_ids))

    @staticmethod
    def _project_info_custom_cell_entity_ids(
        view, *, column_rows: list[dict[str, Any]] | None = None
    ) -> tuple[str, ...]:
        column_keys = [
            str(item.get("column_key") or "").strip()
            for item in (column_rows if column_rows is not None else view.custom_columns)
            if isinstance(item, dict) and str(item.get("column_key") or "").strip()
        ]
        entity_ids: list[str] = []
        for row in view.confirmed_rows:
            row_key = str(row.row_key or "").strip()
            if not row_key:
                continue
            for column_key in column_keys:
                entity_ids.append(f"project_info:{row_key}:{column_key}")
        return tuple(dict.fromkeys(entity_ids))

    @staticmethod
    def _cost_summary_custom_cell_entity_ids(
        view, *, column_rows: list[dict[str, Any]] | None = None
    ) -> tuple[str, ...]:
        column_keys = [
            str(item.get("column_key") or "").strip()
            for item in (column_rows if column_rows is not None else view.custom_columns)
            if isinstance(item, dict) and str(item.get("column_key") or "").strip()
        ]
        entity_ids: list[str] = []
        for row in view.confirmed_rows:
            row_key = str(row.values.get("summary_project_id") or row.row_key or "").strip()
            if not row_key:
                continue
            for column_key in column_keys:
                entity_ids.append(f"cost_summary:{row_key}:{column_key}")
        return tuple(dict.fromkeys(entity_ids))
