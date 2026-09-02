"""Read-model contracts and snapshot envelopes for the business API."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from .models import ReadModelEnvelope, UserContext


class ReadModelUnavailable(Exception):
    """Raised when no read-model backend is configured."""


class InvalidReadModelCursor(ValueError):
    """Raised when an opaque keyset cursor is invalid for the requested scope."""


class ReadModelProvider(Protocol):
    def source_projection_coverage(self) -> dict[str, Any]:
        """Prove source snapshots reached every required derived projection."""

    def project_master(self) -> list[dict[str, Any]]:
        """Return the current project master rows."""

    def vendor_master(self) -> list[dict[str, Any]]:
        """Return the current vendor master rows."""

    def permission_self(self, *, user: UserContext, project_uid: str = "") -> dict[str, Any]:
        """Return the caller's effective permission snapshot."""

    def project_info(self) -> dict[str, Any]:
        """Return the project-info read model."""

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
        """Return the cost-summary read model."""

    def financial_summary(
        self,
        *,
        project_ids: tuple[str, ...],
        scope_key: str,
    ) -> dict[str, Any]:
        """Return the revision-bound financial definition shared by all views."""

    def off_process_costs(self) -> dict[str, Any]:
        """Return off-process cost rows for the staged desktop views."""

    def cost_code_dict(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        """Return one keyset page of the shared cost-code dictionary."""

    def worker_roster(
        self,
        *,
        project_ids: tuple[str, ...] = (),
        limit: int = 200,
        cursor: str = "",
    ) -> dict[str, Any]:
        """Return one keyset page of the worker roster for the requested scope."""

    def source_transactions(
        self,
        *,
        source_keys: tuple[str, ...] = (),
        limit: int = 500,
        offset: int = 0,
        cursor: str = "",
    ) -> dict[str, Any]:
        """Return source workflow rows for the staged desktop flow view."""

    def project_mapping(self, *, source_project_token: str) -> dict[str, Any]:
        """Return one authoritative mapping decision and its projection refresh identity."""

    def project_mappings(self, *, source_project_tokens: tuple[str, ...]) -> dict[str, Any]:
        """Return one revision-bound mapping metadata snapshot for the exact token scope."""

    def flow_projection(
        self,
        *,
        project_ids: tuple[str, ...],
        limit: int = 200,
        cursor: str = "",
    ) -> dict[str, Any]:
        """Return authorized persisted flow detail and rollups using keyset pagination."""

    def flow_record(self, *, source_key: str, record_key: str) -> dict[str, Any]:
        """Return one source workflow and every current persisted leaf."""

    def analysis_projection(
        self,
        *,
        view_key: str,
        project_ids: tuple[str, ...],
        limit: int = 100,
        cursor: str = "",
        granularity: str = "month",
        record_keys: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Return one authorized server analysis-projection page."""

    def project_budget(
        self, *, project_id: str, limit: int = 100, cursor: str = ""
    ) -> dict[str, Any]:
        """Return the project budget history used by the desktop budget view."""

    def contract_ledger(
        self, *, project_ids: tuple[str, ...], limit: int = 200, cursor: str = ""
    ) -> dict[str, Any]:
        """Return project-scoped contract headers and their active split lines."""

    def cost_report(
        self, *, project_ids: tuple[str, ...], limit: int = 100, cursor: str = ""
    ) -> dict[str, Any]:
        """Return project-scoped cost-report snapshots for desktop rendering."""

    def source_metadata(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        """Return cloud-authoritative source metadata."""

    def knowledge_base(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        """Return shared knowledge-base entries."""

    def reconciliation_results(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        """Return shared reconciliation results."""

    def ai_cost_analysis(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        """Return shared AI cost-analysis results."""

    def source_versions(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        """Return durable source-version records."""

    def source_import_versions(
        self, *, limit: int = 200, cursor: str = ""
    ) -> dict[str, Any]:
        """Return durable source-import version records."""

    def user_column_preferences(self, *, user_id: str, view_key: str) -> dict[str, Any]:
        """Return one authenticated user's cloud-authoritative view preferences."""


def _normalize(value: Any) -> Any:
    if is_dataclass(value):
        return _normalize(asdict(value))
    if isinstance(value, dict):
        return {str(key): _normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    return value


def build_read_model_envelope(
    read_model: str,
    *,
    payload: Any,
    scope: dict[str, Any] | None = None,
    generated_at: str = "",
    snapshot_version: str = "",
) -> ReadModelEnvelope:
    normalized_payload = _normalize(payload)
    normalized_scope = _normalize(scope or {})
    canonical = json.dumps(
        {"read_model": read_model, "scope": normalized_scope, "payload": normalized_payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return ReadModelEnvelope(
        read_model=read_model,
        snapshot_version=str(snapshot_version or "").strip()
        or f"{read_model}:{digest}",
        generated_at=str(generated_at or "").strip() or datetime.now(UTC).isoformat(),
        scope=normalized_scope,
        payload=normalized_payload,
    )


class UnavailableReadModelProvider:
    def __init__(self, message: str) -> None:
        self._message = message

    def _raise(self):
        raise ReadModelUnavailable(self._message)

    def source_projection_coverage(self) -> dict[str, Any]:
        self._raise()

    def project_master(self) -> list[dict[str, Any]]:
        self._raise()

    def vendor_master(self) -> list[dict[str, Any]]:
        self._raise()

    def permission_self(self, *, user: UserContext, project_uid: str = "") -> dict[str, Any]:
        self._raise()

    def project_info(self) -> dict[str, Any]:
        self._raise()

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
        self._raise()

    def financial_summary(
        self,
        *,
        project_ids: tuple[str, ...],
        scope_key: str,
    ) -> dict[str, Any]:
        del project_ids, scope_key
        self._raise()

    def off_process_costs(self) -> dict[str, Any]:
        self._raise()

    def cost_code_dict(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        self._raise()

    def worker_roster(
        self,
        *,
        project_ids: tuple[str, ...] = (),
        limit: int = 200,
        cursor: str = "",
    ) -> dict[str, Any]:
        del project_ids, limit, cursor
        self._raise()

    def source_transactions(
        self,
        *,
        source_keys: tuple[str, ...] = (),
        limit: int = 500,
        offset: int = 0,
        cursor: str = "",
    ) -> dict[str, Any]:
        del source_keys, limit, offset, cursor
        self._raise()

    def project_mapping(self, *, source_project_token: str) -> dict[str, Any]:
        self._raise()

    def project_mappings(self, *, source_project_tokens: tuple[str, ...]) -> dict[str, Any]:
        del source_project_tokens
        self._raise()

    def flow_projection(
        self,
        *,
        project_ids: tuple[str, ...],
        limit: int = 200,
        cursor: str = "",
    ) -> dict[str, Any]:
        self._raise()

    def flow_record(self, *, source_key: str, record_key: str) -> dict[str, Any]:
        del source_key, record_key
        self._raise()

    def analysis_projection(
        self,
        *,
        view_key: str,
        project_ids: tuple[str, ...],
        limit: int = 100,
        cursor: str = "",
        granularity: str = "month",
        record_keys: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        self._raise()

    def project_budget(self, *, project_id: str, limit: int = 100, cursor: str = "") -> dict[str, Any]:
        del project_id, limit, cursor
        self._raise()

    def contract_ledger(
        self, *, project_ids: tuple[str, ...], limit: int = 200, cursor: str = ""
    ) -> dict[str, Any]:
        del project_ids, limit, cursor
        self._raise()

    def cost_report(
        self, *, project_ids: tuple[str, ...], limit: int = 100, cursor: str = ""
    ) -> dict[str, Any]:
        del project_ids, limit, cursor
        self._raise()

    def source_metadata(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        self._raise()

    def knowledge_base(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        self._raise()

    def reconciliation_results(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        self._raise()

    def ai_cost_analysis(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        self._raise()

    def source_versions(self, *, limit: int = 200, cursor: str = "") -> dict[str, Any]:
        del limit, cursor
        self._raise()

    def source_import_versions(
        self, *, limit: int = 200, cursor: str = ""
    ) -> dict[str, Any]:
        del limit, cursor
        self._raise()

    def user_column_preferences(self, *, user_id: str, view_key: str) -> dict[str, Any]:
        del user_id, view_key
        self._raise()
