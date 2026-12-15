"""Business API persistence port and in-memory contract implementation."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Protocol

from .ai_analysis_jobs import (
    APPLY_AI_COST_ANALYSIS_JOB_TYPE,
    ApplyAiCostAnalysisRequestError,
    validate_apply_ai_request_payload,
)
from .jobs import KNOWN_JOB_TYPES, execute_compute_job
from .models import (
    ClientDiagnosticItem,
    ClientDiagnosticListResponse,
    ClientDiagnosticRequest,
    ClientDiagnosticResponse,
    ComputeJobListResponse,
    ComputeJobResponse,
    ComputeJobRunItem,
    ComputeJobRunResponse,
    ComputeJobStartRequest,
    ComputeJobSummary,
    ImpactRule,
    MutationCommitResponse,
    MutationDryRunRequest,
    QueueCounts,
    QueuedJob,
    RecoverableMutationItem,
    RecoverableMutationListResponse,
    ReportSnapshotCreateRequest,
    ReportSnapshotListResponse,
    ReportSnapshotResponse,
    ReportSnapshotSummary,
    SourceImportRequest,
    SourceImportResponse,
    SourceMetaRecord,
    UserContext,
)
from .permissions import PermissionRule
from .ramp_legacy_migration import (
    RampLegacyMigrationError,
    plan_initial_ramp_v2_migration,
    verify_phase3_ramp_staging_binding,
)
from .ramp_reconciliation import (
    RampReconciliationError,
    bind_ramp_reconciliation_plan,
    build_ramp_authoritative_readback,
    plan_ramp_reconciliation,
    scale_manual_leaf_amounts,
    verify_ramp_reconciliation_plan,
)
from .source_identity import RAMP_IDENTITY_VERSION, SOURCE_RAMP

RAMP_RECEIPT_APPLIED = "applied"
RAMP_RECEIPT_AUDIT_ONLY = "audit_only"


class RevisionConflict(Exception):
    def __init__(
        self,
        current_revision: int,
        *,
        entity_key: str = "",
        expected_revision: int | None = None,
        current_value: object = None,
        current_actor: str = "",
        current_modified_at: str = "",
    ) -> None:
        clean_entity_key = str(entity_key or "").strip()
        if clean_entity_key:
            expected_text = (
                str(int(expected_revision)) if expected_revision is not None else "the requested"
            )
            message = (
                f"revision guard {expected_text} for {clean_entity_key} is stale; "
                f"current revision is {current_revision}"
            )
        else:
            message = f"current revision is {current_revision}"
        super().__init__(message)
        self.current_revision = current_revision
        self.entity_key = clean_entity_key
        self.expected_revision = expected_revision
        self.current_value = current_value
        self.current_actor = str(current_actor or "")
        self.current_modified_at = str(current_modified_at or "")


class UnknownImpact(Exception):
    """Raised when a mutation has no approved impact rule."""


class MutationRejected(Exception):
    """Raised when a mutation is structurally valid but not allowed."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)


_FIELD_REVISION_MUTATIONS = frozenset(
    {
        ("upsert", "project_profile"),
        ("upsert", "project_master"),
        ("upsert", "vendor_master"),
        ("upsert", "project_cost_override"),
        ("upsert", "cell_state"),
        ("update", "split_row"),
    }
)
_ROW_ONLY_SECURITY_MUTATIONS = frozenset(
    {"cost_code_override", "flow_amount_override"}
)
_TWO_DECIMAL_PLACES = Decimal("0.01")
_FINANCIAL_DECIMAL_PRECISION = 28
_MAX_FINANCIAL_INPUT_CHARS = 128
_MAX_FINANCIAL_ABS_EXPONENT = 100


def _validate_typed_mutation_revision_contract(body: MutationDryRunRequest) -> None:
    """Reject client-selected revision namespaces not owned by the mutation."""

    scope = str(body.revision_scope or "row").strip()
    mutation = (str(body.operation or "").strip(), str(body.entity_type or "").strip())
    if scope == "collection":
        raise MutationRejected(
            400,
            "invalid_revision_contract",
            "collection revision scope is not valid for a typed mutation",
        )
    if body.entity_type in _ROW_ONLY_SECURITY_MUTATIONS and scope != "row":
        raise MutationRejected(
            400,
            "invalid_revision_contract",
            f"{body.entity_type} requires row revision scope",
        )
    if scope == "field":
        if mutation not in _FIELD_REVISION_MUTATIONS:
            raise MutationRejected(
                400,
                "invalid_revision_contract",
                "field revision scope is not valid for this typed mutation",
            )
        descriptor_field = str(body.field_key or "").strip()
        payload_field = str(
            body.payload.get("field_key") or body.payload.get("column") or ""
        ).strip()
        if not descriptor_field or not payload_field or descriptor_field != payload_field:
            raise MutationRejected(
                400,
                "invalid_revision_contract",
                "field revision scope must use the mutation's authoritative field key",
            )

    descriptor_field = str(body.field_key or "").strip()
    payload_field = str(body.payload.get("field_key") or "").strip()
    if body.entity_type == "cost_code_override" and descriptor_field:
        allowed = {
            "incurred_manual": {"incurred_manual", "subject_incurred_dynamic_cost"},
            "unincurred": {"unincurred", "subject_unincurred_dynamic_cost"},
            "unincurred_remark": {
                "unincurred_remark",
                "subject_unincurred_remark",
            },
        }.get(payload_field, set())
        if descriptor_field not in allowed:
            raise MutationRejected(
                400,
                "invalid_revision_contract",
                "cost-code override field key does not match the authoritative payload field",
            )
    if body.entity_type == "flow_amount_override" and descriptor_field not in {
        "",
        "amount",
        "flow_amount",
    }:
        raise MutationRejected(
            400,
            "invalid_revision_contract",
            "flow amount override field key is not authoritative",
        )


def _normalize_financial_decimal(value: object) -> str:
    """Validate the fixed two-decimal storage envelope while preserving input scale."""

    text = str(value if value is not None else "").replace(",", "").strip()
    if len(text) > _MAX_FINANCIAL_INPUT_CHARS:
        raise ValueError("amount exceeds the two-decimal storage boundary")
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("amount must be numeric") from exc
    if not amount.is_finite():
        raise ValueError("amount must be finite")
    if abs(int(amount.as_tuple().exponent)) > _MAX_FINANCIAL_ABS_EXPONENT:
        raise ValueError("amount exceeds the two-decimal storage boundary")
    try:
        with localcontext() as context:
            context.prec = _FINANCIAL_DECIMAL_PRECISION
            context.traps[InvalidOperation] = True
            amount.quantize(_TWO_DECIMAL_PLACES)
    except InvalidOperation as exc:
        raise ValueError("amount exceeds the two-decimal storage boundary") from exc
    return format(amount, "f")


def _mutation_request_digest(
    *,
    user_id: object,
    operation: object,
    entity_type: object,
    entity_id: object,
    payload: object,
) -> str:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except json.JSONDecodeError:
            payload = {"__invalid_json__": payload}
    canonical = json.dumps(
        {
            "user_id": str(user_id or "").strip(),
            "operation": str(operation or "").strip(),
            "entity_type": str(entity_type or "").strip(),
            "entity_id": str(entity_id or "").strip(),
            "payload": payload if isinstance(payload, Mapping) else {},
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _stored_mutation_value(
    stored: object,
    key: str,
    default: object = "",
) -> object:
    if isinstance(stored, Mapping):
        return stored.get(key, default)
    try:
        return stored[key]  # type: ignore[index]
    except (KeyError, IndexError, TypeError):
        return getattr(stored, key, default)


def _assert_idempotent_request_matches(
    stored: object,
    *,
    user_id: object,
    operation: object,
    entity_type: object,
    entity_id: object,
    payload: object,
    stored_payload: object | None = None,
    entity_key: str = "",
) -> None:
    if stored_payload is None:
        stored_payload = _stored_mutation_value(stored, "payload", None)
    if stored_payload is None:
        stored_payload = _stored_mutation_value(stored, "payload_json", {})
    clean_entity_key = str(entity_key or "").strip()
    current_digest = _mutation_request_digest(
        user_id=user_id,
        operation=operation,
        entity_type=entity_type,
        entity_id=clean_entity_key or entity_id,
        payload=payload,
    )
    stored_digest = _mutation_request_digest(
        user_id=_stored_mutation_value(stored, "user_id"),
        operation=_stored_mutation_value(stored, "operation"),
        entity_type=_stored_mutation_value(stored, "entity_type"),
        entity_id=(
            _stored_mutation_value(stored, "entity_key")
            if clean_entity_key
            else _stored_mutation_value(stored, "entity_id")
        ),
        payload=stored_payload,
    )
    if current_digest != stored_digest:
        raise MutationRejected(
            409,
            "idempotency_key_reused",
            "idempotency key was already used for a different mutation request",
        )


def _assert_idempotent_replay_matches(
    stored: object,
    body: MutationDryRunRequest,
    *,
    user: UserContext,
) -> None:
    _assert_idempotent_request_matches(
        stored,
        user_id=user.user_id,
        operation=body.operation,
        entity_type=body.entity_type,
        entity_id=body.entity_id,
        payload=body.payload,
    )


_SOURCE_IMPORT_RESULT_PAYLOAD_KEYS = frozenset(
    {
        "source_batch_id",
        "rows_imported",
        "business_changed",
        "receipt_status",
        "ramp_reconciliation",
        "source_import_response",
        "source_change_counts",
        "source_conflicts",
        "source_identity_mappings",
    }
)

_SOURCE_IMPORT_RESPONSE_SNAPSHOT_VERSION = 1


def _source_import_request_payload(body: SourceImportRequest) -> dict[str, object]:
    return _compact_source_inventory(dict(body.model_dump(mode="python")))


def _compact_source_inventory(payload: dict[str, object]) -> dict[str, object]:
    """Bind delta replay to the server-hashed manifest without storing it twice.

    Changed source bodies remain in the audit. Unchanged manifest identities
    already belong to the versioned source inventory and are not business edits.
    The same normalization accepts historical audits containing the full list.
    """
    # Keep historical request identities byte-compatible when the optional
    # collection protocol is absent; old receipts did not contain null capture.
    for optional in ("capture", "lark_import_intent"):
        if payload.get(optional) is None:
            payload = {key: value for key, value in payload.items() if key != optional}
        if isinstance(payload.get("inventory"), Mapping) and payload["inventory"].get(optional) is None:
            payload = {**payload, "inventory": {key: value for key, value in payload["inventory"].items()
                                               if key != optional}}
    if not payload.get("preview_hash"):
        payload = {key: value for key, value in payload.items() if key != "preview_hash"}
    if payload.get("preview_only") is False:
        payload = {key: value for key, value in payload.items() if key != "preview_only"}
    inventory = payload.get("inventory")
    if isinstance(inventory, Mapping) and isinstance(inventory.get("items"), list):
        items = inventory["items"]
        encoded = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        payload = {**payload, "inventory": {key: value for key, value in inventory.items() if key != "items"}}
        payload["inventory"].update(item_count=len(items), items_hash_schema="sha256.canonical_json.v1",
                                    items_hash=hashlib.sha256(encoded.encode("utf-8")).hexdigest())
    return payload


def _source_import_payload_with_response(
    payload: Mapping[str, object],
    response: SourceImportResponse,
) -> dict[str, object]:
    stored = dict(payload)
    stored["source_import_response"] = {
        "version": _SOURCE_IMPORT_RESPONSE_SNAPSHOT_VERSION,
        "response": response.model_dump(mode="json"),
    }
    return stored


def _source_import_response_from_payload(
    payload: object,
) -> SourceImportResponse | None:
    if isinstance(payload, str):
        payload = json.loads(payload or "{}")
    if not isinstance(payload, Mapping) or "source_import_response" not in payload:
        return None
    snapshot = payload["source_import_response"]
    if not isinstance(snapshot, Mapping):
        raise ValueError("source import response snapshot must be an object")
    version = snapshot.get("version")
    if (
        type(version) is not int
        or version != _SOURCE_IMPORT_RESPONSE_SNAPSHOT_VERSION
    ):
        raise ValueError("source import response snapshot version is unsupported")
    response = snapshot.get("response")
    if not isinstance(response, Mapping):
        raise ValueError("source import response snapshot body must be an object")
    return SourceImportResponse.model_validate(dict(response))


def _stored_source_import_request_payload(payload: object) -> dict[str, object]:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except json.JSONDecodeError:
            return {"__invalid_json__": payload}
    clean = dict(payload) if isinstance(payload, Mapping) else {}
    for key in _SOURCE_IMPORT_RESULT_PAYLOAD_KEYS:
        clean.pop(key, None)
    return _compact_source_inventory(clean)


class ReportSnapshotNotFound(Exception):
    """Raised when a requested report snapshot does not exist."""


class ComputeJobNotFound(Exception):
    """Raised when a requested compute job does not exist."""


class BusinessRepository(Protocol):
    async def commit_mutation(
        self,
        body: MutationDryRunRequest,
        *,
        user: UserContext,
        impact: ImpactRule,
        operation_id: str,
        diagnostics_id: str,
    ) -> MutationCommitResponse:
        """Persist a business mutation and enqueue required compute work."""

    async def list_recoverable_mutations(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> RecoverableMutationListResponse:
        """List latest delete mutations that have not been superseded by a restore."""

    async def record_client_diagnostic(
        self,
        body: ClientDiagnosticRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ClientDiagnosticResponse:
        """Store a redacted client diagnostic event."""

    async def list_client_diagnostics(
        self,
        *,
        user_id: str = "",
        component: str = "",
        severity: str = "",
        machine_id: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> ClientDiagnosticListResponse:
        """List redacted client diagnostic events for admin troubleshooting."""

    async def import_source(
        self,
        body: SourceImportRequest,
        *,
        user: UserContext,
        impact: ImpactRule,
        operation_id: str,
        diagnostics_id: str,
    ) -> SourceImportResponse:
        """Persist one source-import payload and enqueue follow-up compute work."""

    async def source_revision(self, *, source_kind: str, source_key: str) -> int:
        """Return the current authoritative revision for one source scope."""

    async def preview_source_import(
        self,
        *,
        source_key: str,
        import_mode: str,
        incoming_record_keys: tuple[str, ...] = (),
        incoming_rows: tuple[dict[str, object], ...] = (),
        form_key: str = "",
        ramp_resolutions: tuple[dict[str, object], ...] = (),
        file_sha256: str = "",
        staging_contract: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Compare an import candidate with cloud authority without mutating it."""

    async def permission_rules(self, *, user_id: str, action: str) -> list[PermissionRule]:
        """Return active user permission rules for one business action."""

    async def project_type(self, *, project_id: str) -> str:
        """Return the project type for a project id, or an empty string."""

    async def project_cost_owner(self, *, project_id: str) -> str:
        """Return the cost owner for a project id, or an empty string."""

    async def queue_counts(self) -> QueueCounts:
        """Return compute queue counts by status."""

    async def get_compute_job(
        self,
        job_id: str,
        *,
        user: UserContext,
    ) -> ComputeJobResponse:
        """Load one queued/running/failed/done compute job."""

    async def queue_compute_job(
        self,
        body: ComputeJobStartRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ComputeJobResponse:
        """Idempotently queue one explicit server-owned compute job."""

    async def cancel_compute_job(
        self,
        job_id: str,
        *,
        user: UserContext,
    ) -> ComputeJobResponse:
        """Cancel owned queued work or durably request cancellation of active work."""

    async def list_compute_jobs(
        self,
        *,
        user: UserContext,
        status: str = "",
        job_type: str = "",
        project_ids: tuple[str, ...] = (),
        source_key: str = "",
        source_batch_id: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> ComputeJobListResponse:
        """List compute jobs visible to the caller."""

    async def run_queued_compute_jobs(
        self,
        *,
        max_jobs: int = 50,
        target_job_ids: tuple[str, ...] = (),
    ) -> ComputeJobRunResponse:
        """Execute a bounded batch of queued server-side compute jobs."""

    async def create_report_snapshot(
        self,
        body: ReportSnapshotCreateRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ReportSnapshotResponse:
        """Persist one immutable report snapshot payload."""

    async def get_report_snapshot(
        self,
        report_id: str,
        *,
        user: UserContext,
    ) -> ReportSnapshotResponse:
        """Load one immutable report snapshot payload."""

    async def list_report_snapshots(
        self,
        *,
        user: UserContext,
        report_type: str = "",
        project_ids: tuple[str, ...] = (),
        scope_type: str = "",
        scope_key: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> ReportSnapshotListResponse:
        """List immutable report snapshots visible to the caller."""


@dataclass(frozen=True)
class StoredMutation:
    audit_id: str
    operation_id: str
    diagnostics_id: str
    user_id: str
    entity_key: str
    base_revision: int
    revision: int
    impact: ImpactRule
    client_mutation_id: str = ""
    actor_session_id: str = ""
    idempotency_key: str = ""
    guard_revisions: tuple[tuple[str, int], ...] = field(default_factory=tuple)
    revision_scope: str = "row"
    field_key: str = ""
    current_value: object = None
    actor: str = ""
    modified_at: str = ""
    operation: str = ""
    entity_type: str = ""
    entity_id: str = ""
    payload: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class StoredDiagnostic:
    diagnostics_id: str
    operation_id: str
    user_id: str
    severity: str
    component: str
    message: str
    context: dict[str, object] = field(default_factory=dict)
    redacted: bool = True
    created_at: str = ""
    context_keys: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class StoredComputeJob:
    job_id: str
    audit_id: str
    operation_id: str
    diagnostics_id: str
    job_type: str
    status: str
    cache_scopes: tuple[str, ...] = field(default_factory=tuple)
    project_ids: tuple[str, ...] = field(default_factory=tuple)
    source_key: str = ""
    source_batch_id: str = ""
    source_detail: str = ""
    rows_imported: int = 0
    rows_skipped: int = 0
    created_at: str = ""
    idempotency_key: str = ""
    request_payload: dict[str, object] = field(default_factory=dict)
    owner_user_id: str = ""
    progress_stage: str = "queued"
    progress_current: int = 0
    progress_total: int = 1
    progress_updated_at: str = ""
    cancel_requested_at: str = ""
    cancelled_at: str = ""


@dataclass(frozen=True)
class StoredReportSnapshot:
    report_id: str
    report_type: str
    title: str
    snapshot_version: str
    generated_at: str
    generated_by: str
    scope_type: str
    scope_key: str
    project_ids: tuple[str, ...] = field(default_factory=tuple)
    source_snapshot_versions: dict[str, str] = field(default_factory=dict)
    payload: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class StoredSourceImport:
    source_kind: str
    source_key: str
    source_batch_id: str = ""
    rows_by_record_key: dict[str, dict[str, object]] = field(default_factory=dict)
    source_meta: SourceMetaRecord = field(default_factory=lambda: SourceMetaRecord(source_key=""))


def _ramp_repository_plan(
    *,
    existing_rows: list[dict[str, object]],
    incoming_rows: list[dict[str, object]],
    form_key: str,
    resolutions: list[dict[str, object]] | tuple[dict[str, object], ...] = (),
    file_sha256: str = "",
    staging_contract: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Choose the initial legacy transition or normal Ramp v2 reconciliation."""

    if not incoming_rows:
        raise RampReconciliationError("ramp_incoming_rows_required")
    active_legacy = [
        dict(row)
        for row in existing_rows
        if str(row.get("identity_version") or "").strip() != RAMP_IDENTITY_VERSION
        and not bool(row.get("is_deleted"))
    ]
    v2_rows = [
        dict(row)
        for row in existing_rows
        if str(row.get("identity_version") or "").strip() == RAMP_IDENTITY_VERSION
    ]
    if active_legacy and v2_rows:
        raise RampLegacyMigrationError("mixed_active_ramp_identity_versions")
    if not active_legacy:
        plan = plan_ramp_reconciliation(
            existing_rows=v2_rows,
            incoming_rows=incoming_rows,
            form_key=form_key,
            resolutions=resolutions,
        )
        plan["legacy_migration"] = False
        if staging_contract is not None:
            plan["phase3_staging_binding"] = (
                verify_phase3_ramp_staging_binding(
                    contract=staging_contract,
                    form_key=form_key,
                    file_sha256=file_sha256,
                    existing_rows=existing_rows,
                    incoming_rows=incoming_rows,
                    plan=plan,
                )
            )
        return plan
    if str(form_key or "").strip() != "other_ramp":
        raise RampLegacyMigrationError(
            "initial_ramp_v2_migration_requires_other_ramp"
        )

    migration = plan_initial_ramp_v2_migration(
        legacy_rows=active_legacy,
        incoming_rows=incoming_rows,
        resolutions=resolutions,
    )
    multiset = plan_ramp_reconciliation(
        existing_rows=[],
        incoming_rows=incoming_rows,
        form_key=form_key,
    )
    actions: list[dict[str, object]] = [
        dict(action) for action in migration["mappings"]
    ]
    actions.extend(dict(action) for action in migration["new_rows"])
    actions.extend(dict(action) for action in migration["retired_legacy_rows"])
    counts = {
        "exact_existing": int(migration["migrated_count"]),
        "new": int(migration["new_count"]),
        "amount_only_change": 0,
        "content_change": 0,
        "retire": int(migration["retire_count"]),
        "reactivate": 0,
        "ambiguous": int(migration["ambiguous_count"]),
    }
    legacy_by_key = {
        str(row.get("record_key") or ""): row for row in active_legacy
    }
    manual_impacts = [
        {
            "kind": str(action.get("kind") or ""),
            "record_key": str(action.get("legacy_record_key") or ""),
            "manual_overlay_hash": str(
                action.get("manual_overlay_hash") or ""
            ),
            "manual_overlay_becomes_inactive": bool(
                action.get("manual_overlay_becomes_inactive")
            ),
        }
        for action in actions
        if bool(action.get("has_manual_overlay"))
        or str(action.get("manual_overlay_hash") or "").strip()
        or bool(action.get("manual_overlay_becomes_inactive"))
    ]
    for ambiguity in migration["ambiguous_matches"]:
        for record_key in ambiguity.get("existing_record_keys", ()):
            legacy_row = legacy_by_key.get(str(record_key))
            if not legacy_row or not (
                bool(legacy_row.get("has_manual_overlay"))
                or str(
                    legacy_row.get("manual_overlay_hash") or ""
                ).strip()
            ):
                continue
            manual_impacts.append(
                {
                    "kind": "ambiguous_legacy",
                    "record_key": str(record_key),
                    "manual_overlay_hash": str(
                        legacy_row.get("manual_overlay_hash") or ""
                    ),
                    "manual_overlay_becomes_inactive": False,
                }
            )
    plan = {
        "identity_version": RAMP_IDENTITY_VERSION,
        "form_key": str(form_key),
        "input_row_count": len(incoming_rows),
        "confirm_allowed": bool(migration["confirm_allowed"]),
        "business_changed": bool(actions),
        "counts": counts,
        "actions": actions,
        "ambiguous_matches": list(migration["ambiguous_matches"]),
        "resolved_ambiguities": list(
            migration.get("resolved_ambiguities") or []
        ),
        "duplicate_multiset": list(multiset["duplicate_multiset"]),
        "manual_overlay_impacts": manual_impacts,
        "raw_multiset_hash": str(multiset["raw_multiset_hash"]),
        "canonical_multiset_hash": str(multiset["canonical_multiset_hash"]),
        "legacy_migration": True,
    }
    if staging_contract is not None:
        plan["phase3_staging_binding"] = (
            verify_phase3_ramp_staging_binding(
                contract=staging_contract,
                form_key=form_key,
                file_sha256=file_sha256,
                existing_rows=existing_rows,
                incoming_rows=incoming_rows,
                plan=plan,
            )
        )
    return plan


def _ramp_preview_payload(
    *,
    plan: dict[str, object],
    existing_rows: list[dict[str, object]],
    current_revision: int,
) -> dict[str, object]:
    """Expose the complete Ramp preview while retaining legacy report keys."""

    plan = bind_ramp_reconciliation_plan(
        plan=plan,
        source_revision=current_revision,
    )
    counts = dict(plan.get("counts") or {})
    actions = [dict(item) for item in list(plan.get("actions") or [])]
    ambiguous = [
        dict(item) for item in list(plan.get("ambiguous_matches") or [])
    ]
    retired_keys = [
        str(
            action.get("record_key")
            or action.get("legacy_record_key")
            or ""
        )
        for action in actions
        if str(action.get("kind") or "") in {"retire", "retire_legacy"}
    ]
    unsafe = sorted(
        {
            str(key)
            for item in ambiguous
            for key in list(item.get("existing_record_keys") or [])
            + list(item.get("legacy_record_keys") or [])
            if str(key)
        }
    )
    reliable = sum(
        int(counts.get(name) or 0)
        for name in (
            "exact_existing",
            "amount_only_change",
            "content_change",
            "reactivate",
        )
    )
    return {
        "existing_rows": sum(
            1 for row in existing_rows if not bool(row.get("is_deleted"))
        ),
        "reliable_matches": reliable,
        "new_rows": int(counts.get("new") or 0),
        "missing_rows": int(counts.get("retire") or 0),
        "missing_record_keys": retired_keys,
        "unsafe_manual_state_migrations": unsafe,
        "identity_version": str(plan.get("identity_version") or ""),
        "form_key": str(plan.get("form_key") or ""),
        "input_row_count": int(plan.get("input_row_count") or 0),
        "confirm_allowed": bool(plan.get("confirm_allowed")),
        "business_changed": bool(plan.get("business_changed")),
        "exact_existing_count": int(counts.get("exact_existing") or 0),
        "new_count": int(counts.get("new") or 0),
        "amount_only_change_count": int(
            counts.get("amount_only_change") or 0
        ),
        "content_change_count": int(counts.get("content_change") or 0),
        "retire_count": int(counts.get("retire") or 0),
        "reactivate_count": int(counts.get("reactivate") or 0),
        "ambiguous_matches": ambiguous,
        "resolved_ambiguities": list(
            plan.get("resolved_ambiguities") or []
        ),
        "duplicate_multiset": list(plan.get("duplicate_multiset") or []),
        "manual_overlay_impacts": list(
            plan.get("manual_overlay_impacts") or []
        ),
        "raw_multiset_hash": str(plan.get("raw_multiset_hash") or ""),
        "canonical_multiset_hash": str(
            plan.get("canonical_multiset_hash") or ""
        ),
        "legacy_migration": bool(plan.get("legacy_migration")),
        "phase3_staging_binding": dict(
            plan.get("phase3_staging_binding") or {}
        ),
        "current_collection_revision": int(current_revision),
        "source_revision": int(plan.get("source_revision") or 0),
        "affected_record_keys": list(
            plan.get("affected_record_keys") or []
        ),
        "manual_overlay_hashes": list(
            plan.get("manual_overlay_hashes") or []
        ),
        "reconciliation_plan_hash": str(
            plan.get("reconciliation_plan_hash") or ""
        ),
    }


def _ramp_plan_receipt(plan: dict[str, object]) -> dict[str, object]:
    return {
        "identity_version": str(plan.get("identity_version") or ""),
        "form_key": str(plan.get("form_key") or ""),
        "input_row_count": int(plan.get("input_row_count") or 0),
        "source_revision": int(plan.get("source_revision") or 0),
        "confirm_allowed": bool(plan.get("confirm_allowed")),
        "business_changed": bool(plan.get("business_changed")),
        "counts": dict(plan.get("counts") or {}),
        "ambiguous_matches": list(plan.get("ambiguous_matches") or []),
        "resolved_ambiguities": list(
            plan.get("resolved_ambiguities") or []
        ),
        "duplicate_multiset": list(plan.get("duplicate_multiset") or []),
        "manual_overlay_impacts": list(
            plan.get("manual_overlay_impacts") or []
        ),
        "raw_multiset_hash": str(plan.get("raw_multiset_hash") or ""),
        "canonical_multiset_hash": str(
            plan.get("canonical_multiset_hash") or ""
        ),
        "affected_record_keys": list(
            plan.get("affected_record_keys") or []
        ),
        "manual_overlay_hashes": list(
            plan.get("manual_overlay_hashes") or []
        ),
        "reconciliation_plan_hash": str(
            plan.get("reconciliation_plan_hash") or ""
        ),
        "preview_reconciliation_plan_hash": str(
            plan.get("preview_reconciliation_plan_hash") or ""
        ),
        "legacy_migration": bool(plan.get("legacy_migration")),
    }


def _entity_key(body: MutationDryRunRequest, *, user_id: str = "") -> str:
    entity_id = (body.entity_id or "__global__").strip() or "__global__"
    if body.entity_type == "off_process_payment" and body.operation == "upsert":
        from .off_process_edit_history import payment_identity

        entity_id = payment_identity(body)
    if body.entity_type == "user_column_pref":
        clean_user_id = str(user_id or "").strip()
        if not clean_user_id:
            raise ValueError("user_id is required for user column preference revisions")
        entity_id = f"{clean_user_id}:{entity_id}"
    scope = str(body.revision_scope or "row").strip()
    if scope == "projection":
        raise ValueError("projection revision is read-only and cannot guard a mutation")
    if scope == "field":
        field_key = str(body.field_key or body.payload.get("field_key") or "").strip()
        if not field_key:
            raise ValueError("field_key is required for field revision scope")
        return f"field:{body.entity_type}:{entity_id}:{field_key}"
    if scope == "collection":
        return f"collection:{body.entity_type}:{entity_id}"
    return f"{body.entity_type}:{entity_id}"


def _expected_revision_value(body: MutationDryRunRequest) -> int:
    if body.expected_revision is not None:
        return int(body.expected_revision)
    return int(body.base_revision)


def _guard_revisions(
    body: MutationDryRunRequest,
    *,
    primary_entity_key: str | None = None,
) -> tuple[tuple[str, int], ...]:
    primary = str(primary_entity_key or _entity_key(body)).strip()
    clean: list[tuple[str, int]] = []
    seen = {primary} if primary else set()
    raw = body.guard_revisions if isinstance(body.guard_revisions, dict) else {}
    for key, value in sorted(raw.items(), key=lambda item: str(item[0] or "")):
        clean_key = str(key or "").strip()
        if not clean_key or clean_key in seen:
            continue
        seen.add(clean_key)
        clean.append((clean_key, int(value)))
    return tuple(clean)


def _expected_revisions(
    body: MutationDryRunRequest,
    *,
    primary_entity_key: str | None = None,
) -> tuple[tuple[str, int], ...]:
    primary = str(primary_entity_key or _entity_key(body)).strip()
    guards = _guard_revisions(body, primary_entity_key=primary)
    if body.entity_type == "project_budget_version" and body.operation == "rename":
        payload = body.payload if isinstance(body.payload, dict) else {}
        new_project_id = str(payload.get("new_project_id") or "").strip()
        required_key = f"project_budget_version:{new_project_id}" if new_project_id else ""
        if required_key and required_key not in {key for key, _ in guards}:
            raise ValueError(f"guard_revisions[{required_key!r}] is required for rename")
    expected: list[tuple[str, int]] = []
    if primary:
        expected.append((primary, _expected_revision_value(body)))
    expected.extend(guards)
    return tuple(expected)


def _report_generated_at(body: ReportSnapshotCreateRequest) -> str:
    value = str(body.generated_at or "").strip()
    return value or datetime.now(UTC).isoformat()


def _report_snapshot_version(
    body: ReportSnapshotCreateRequest,
    *,
    generated_by: str,
    generated_at: str,
) -> str:
    canonical = json.dumps(
        {
            "report_type": body.report_type,
            "title": body.title,
            "scope_type": body.scope_type,
            "scope_key": body.scope_key,
            "project_ids": [str(pid) for pid in body.project_ids],
            "generated_by": generated_by,
            "generated_at": generated_at,
            "source_snapshot_versions": {
                str(key): str(value) for key, value in sorted(body.source_snapshot_versions.items())
            },
            "payload": body.payload,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"report_snapshot:{digest}"


def _report_response(stored: StoredReportSnapshot) -> ReportSnapshotResponse:
    return ReportSnapshotResponse(
        report_id=stored.report_id,
        report_type=stored.report_type,  # type: ignore[arg-type]
        title=stored.title,
        snapshot_version=stored.snapshot_version,
        generated_at=stored.generated_at,
        generated_by=stored.generated_by,
        scope_type=stored.scope_type,
        scope_key=stored.scope_key,
        project_ids=list(stored.project_ids),
        source_snapshot_versions=dict(stored.source_snapshot_versions),
        payload=dict(stored.payload),
    )


def _report_summary(stored: StoredReportSnapshot) -> ReportSnapshotSummary:
    return ReportSnapshotSummary(
        report_id=stored.report_id,
        report_type=stored.report_type,  # type: ignore[arg-type]
        title=stored.title,
        snapshot_version=stored.snapshot_version,
        generated_at=stored.generated_at,
        generated_by=stored.generated_by,
        scope_type=stored.scope_type,
        scope_key=stored.scope_key,
        project_ids=list(stored.project_ids),
        source_snapshot_versions=dict(stored.source_snapshot_versions),
    )


def _compute_job_summary(stored: StoredComputeJob) -> ComputeJobSummary:
    return ComputeJobSummary(
        job_id=stored.job_id,
        audit_id=stored.audit_id,
        operation_id=stored.operation_id,
        diagnostics_id=stored.diagnostics_id,
        job_type=stored.job_type,
        status=stored.status,  # type: ignore[arg-type]
        cache_scopes=list(stored.cache_scopes),
        project_ids=list(stored.project_ids),
        source_key=stored.source_key,
        source_batch_id=stored.source_batch_id,
        source_detail=stored.source_detail,
        rows_imported=stored.rows_imported,
        rows_skipped=stored.rows_skipped,
        progress_stage=stored.progress_stage,
        progress_current=stored.progress_current,
        progress_total=stored.progress_total,
        progress_updated_at=stored.progress_updated_at,
        cancel_requested_at=stored.cancel_requested_at,
        cancelled_at=stored.cancelled_at,
        created_at=stored.created_at,
    )


def _compute_job_response(stored: StoredComputeJob) -> ComputeJobResponse:
    return ComputeJobResponse(**_compute_job_summary(stored).model_dump())


def _source_meta_record(
    *,
    source_key: str,
    source_detail: str,
    rows_imported: int,
    updated_at: float,
    source_kind: str = "source_rows",
) -> SourceMetaRecord:
    return SourceMetaRecord(
        source_key=str(source_key or "").strip(),
        updated_at=float(updated_at),
        status="success",
        detail=f"imported {int(rows_imported)} source rows",
        excel_path=str(source_detail or "").strip(),
    )


def _user_can_access_report(project_ids: tuple[str, ...], user: UserContext) -> bool:
    # Authentication/session enforcement happens before repository access.
    # Project grants are edit-scope metadata and must never hide a non-hidden
    # report snapshot from another active user.
    del project_ids, user
    return True


def _user_can_access_compute_job(project_ids: tuple[str, ...], user: UserContext) -> bool:
    clean_project_ids = tuple(
        str(project_id or "").strip() for project_id in project_ids if str(project_id).strip()
    )
    if str(user.role or "").strip() in {"super_admin", "admin"}:
        return True
    if not clean_project_ids:
        return False
    allowed = {
        str(project_id or "").strip() for project_id in user.project_ids if str(project_id).strip()
    }
    return set(clean_project_ids).issubset(allowed)


def _user_can_observe_compute_job(
    project_ids: tuple[str, ...],
    user: UserContext,
    *,
    owner_user_id: str,
) -> bool:
    """Allow the creator to observe source-scoped jobs with no project ids."""
    clean_project_ids = tuple(
        str(project_id or "").strip() for project_id in project_ids if str(project_id).strip()
    )
    if not clean_project_ids and str(owner_user_id or "") == str(user.user_id or ""):
        return True
    return _user_can_access_compute_job(clean_project_ids, user)


def _user_can_cancel_compute_job(
    project_ids: tuple[str, ...],
    user: UserContext,
    *,
    owner_user_id: str,
) -> bool:
    """Allow the owner, a super-admin, or a project-scoped admin to cancel."""
    role = str(user.role or "").strip()
    if role == "super_admin":
        return True
    clean_project_ids = {
        str(project_id or "").strip() for project_id in project_ids if str(project_id).strip()
    }
    allowed = {
        str(project_id or "").strip() for project_id in user.project_ids if str(project_id).strip()
    }
    owns_job = str(owner_user_id or "") == str(user.user_id or "")
    if owns_job:
        return not clean_project_ids or clean_project_ids.issubset(allowed)
    return role == "admin" and bool(clean_project_ids) and clean_project_ids.issubset(allowed)


def _trusted_compute_job_project_ids(
    body: ComputeJobStartRequest,
    user: UserContext,
) -> tuple[str, ...]:
    """Use authenticated grants, never client scope, for AI analysis writes."""
    if str(body.job_type or "").strip() != APPLY_AI_COST_ANALYSIS_JOB_TYPE:
        return body.resolved_project_ids()
    authorized = tuple(
        dict.fromkeys(
            str(project_id or "").strip()
            for project_id in user.project_ids
            if str(project_id or "").strip()
        )
    )
    if authorized:
        return authorized
    if str(user.role or "").strip() in {"super_admin", "admin"}:
        return ("__all__",)
    return ()


def _job_project_ids(body: MutationDryRunRequest) -> tuple[str, ...]:
    payload = body.payload if isinstance(body.payload, dict) else {}
    entity_type = str(body.entity_type or "").strip()
    values: list[str] = []

    raw_project_ids = payload.get("project_ids")
    if isinstance(raw_project_ids, (list, tuple)):
        values.extend(str(project_id or "").strip() for project_id in raw_project_ids)

    for key in ("project_id", "project_uid", "new_project_id", "target_project_id"):
        value = str(payload.get(key) or "").strip()
        if value:
            values.append(value)

    if entity_type in {"project_master", "project_profile", "project_budget_version"}:
        value = str(body.entity_id or "").strip()
        if value:
            values.append(value)
    elif entity_type == "project_cost_override":
        entity_id = str(body.entity_id or "").strip()
        if ":" in entity_id:
            values.append(entity_id.split(":", 1)[0].strip())
    elif entity_type == "cost_code_override":
        entity_parts = tuple(
            part.strip() for part in str(body.entity_id or "").split(":")
        )
        if len(entity_parts) == 3 and all(entity_parts):
            values.append(entity_parts[0])
    elif entity_type == "project_mapping":
        value = str(payload.get("project_id") or "").strip()
        if value:
            values.append(value)
    elif entity_type == "custom_cell_value":
        parts = str(body.entity_id or "").split(":", 2)
        if len(parts) == 3 and parts[0] in {"project_info", "cost_summary"}:
            values.append(parts[1])

    clean: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        clean.append(value)
    return tuple(clean)


def _job_source_scope(body: MutationDryRunRequest) -> tuple[str, str]:
    payload = body.payload if isinstance(body.payload, dict) else {}
    source_key = str(payload.get("source_key") or "").strip()
    source_batch_id = str(
        payload.get("source_batch_id") or payload.get("import_batch_id") or ""
    ).strip()
    return source_key, source_batch_id


class InMemoryBusinessRepository:
    """Small deterministic repository for API contract tests and local demos.

    Production wiring will replace this with a Postgres-backed implementation;
    the API layer should not change when that happens.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.revisions: dict[str, int] = {}
        self.mutations: list[StoredMutation] = []
        self.diagnostics: list[StoredDiagnostic] = []
        self.jobs: list[StoredComputeJob] = []
        self.report_snapshots: dict[str, StoredReportSnapshot] = {}
        self.source_imports: dict[str, StoredSourceImport] = {}
        self._mutation_responses_by_idempotency_key: dict[str, MutationCommitResponse] = {}
        self._idempotency_digests_by_key: dict[str, str] = {}
        self._source_import_responses_by_idempotency_key: dict[str, SourceImportResponse] = {}
        self._report_responses_by_idempotency_key: dict[str, ReportSnapshotResponse] = {}
        self.user_permission_rules: dict[tuple[str, str], list[PermissionRule]] = {}
        self.project_types: dict[str, str] = {}
        self.project_cost_owners: dict[str, str] = {}

    async def commit_mutation(
        self,
        body: MutationDryRunRequest,
        *,
        user: UserContext,
        impact: ImpactRule,
        operation_id: str,
        diagnostics_id: str,
    ) -> MutationCommitResponse:
        if impact.operation == "*":
            raise UnknownImpact
        _validate_typed_mutation_revision_contract(body)
        entity_key = _entity_key(body, user_id=user.user_id)
        expected_revisions = _expected_revisions(body, primary_entity_key=entity_key)
        idempotency_key = str(body.idempotency_key or body.client_mutation_id or "").strip()
        request_digest = _mutation_request_digest(
            user_id=user.user_id,
            operation=body.operation,
            entity_type=body.entity_type,
            entity_id=body.entity_id,
            payload=body.payload,
        )
        async with self._lock:
            if idempotency_key and idempotency_key in self._idempotency_digests_by_key:
                if self._idempotency_digests_by_key[idempotency_key] != request_digest:
                    raise MutationRejected(
                        409,
                        "idempotency_key_reused",
                        "idempotency key was already used for a different mutation request",
                    )
                return self._mutation_responses_by_idempotency_key[idempotency_key]
            current_revisions: dict[str, int] = {}
            for revision_key, expected_revision in expected_revisions:
                current_revision = self.revisions.get(revision_key, 0)
                if expected_revision != current_revision:
                    latest = next(
                        (
                            item
                            for item in reversed(self.mutations)
                            if item.entity_key == revision_key
                        ),
                        None,
                    )
                    raise RevisionConflict(
                        current_revision,
                        entity_key=revision_key,
                        expected_revision=expected_revision,
                        current_value=latest.current_value if latest else None,
                        current_actor=latest.actor if latest else "",
                        current_modified_at=latest.modified_at if latest else "",
                    )
                current_revisions[revision_key] = current_revision
            for revision_key, current_revision in current_revisions.items():
                self.revisions[revision_key] = current_revision + 1
            next_revision = current_revisions.get(entity_key, 0) + 1
            audit_id = uuid.uuid4().hex
            created_at = datetime.now(UTC).isoformat()
            source_key, source_batch_id = _job_source_scope(body)
            queued_jobs = [
                QueuedJob(
                    job_id=uuid.uuid4().hex,
                    job_type=job_type,
                    cache_scopes=list(impact.cache_scopes),
                    project_ids=list(_job_project_ids(body)),
                    source_key=source_key,
                    source_batch_id=source_batch_id,
                )
                for job_type in impact.compute_jobs
            ]
            self.jobs.extend(
                StoredComputeJob(
                    job_id=job.job_id,
                    audit_id=audit_id,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                    job_type=job.job_type,
                    status=job.status,
                    cache_scopes=tuple(job.cache_scopes),
                    project_ids=tuple(job.project_ids),
                    source_key=job.source_key,
                    source_batch_id=job.source_batch_id,
                    source_detail="",
                    rows_imported=0,
                    rows_skipped=0,
                    created_at=created_at,
                    owner_user_id=user.user_id,
                    progress_updated_at=created_at,
                )
                for job in queued_jobs
            )
            self.mutations.append(
                StoredMutation(
                    audit_id=audit_id,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                    user_id=user.user_id,
                    entity_key=entity_key,
                    base_revision=body.base_revision,
                    revision=next_revision,
                    client_mutation_id=str(body.client_mutation_id or "").strip(),
                    actor_session_id=str(body.actor_session_id or "").strip(),
                    idempotency_key=idempotency_key,
                    guard_revisions=tuple(
                        (revision_key, expected_revision)
                        for revision_key, expected_revision in expected_revisions
                        if revision_key != entity_key
                    ),
                    revision_scope=str(body.revision_scope or "row"),
                    field_key=str(body.field_key or body.payload.get("field_key") or ""),
                    current_value=body.payload.get("new_value"),
                    actor=str(user.display_name or user.user_id),
                    modified_at=created_at,
                    impact=impact,
                    operation=body.operation,
                    entity_type=body.entity_type,
                    entity_id=str(body.entity_id or ""),
                    payload=dict(body.payload),
                )
            )
            response = MutationCommitResponse(
                revision=next_revision,
                audit_id=audit_id,
                operation_id=operation_id,
                diagnostics_id=diagnostics_id,
                impacted=impact,
                queued_jobs=queued_jobs,
                entity_key=entity_key,
                revision_scope=str(body.revision_scope or "row"),
                field_key=str(body.field_key or body.payload.get("field_key") or ""),
            )
            if idempotency_key:
                self._mutation_responses_by_idempotency_key[idempotency_key] = response
                self._idempotency_digests_by_key[idempotency_key] = request_digest
        return response

    async def list_recoverable_mutations(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> RecoverableMutationListResponse:
        latest: dict[str, StoredMutation] = {}
        async with self._lock:
            for mutation in reversed(self.mutations):
                latest.setdefault(mutation.entity_key, mutation)
        recoverable = [
            mutation
            for mutation in latest.values()
            if mutation.operation == "delete" and mutation.entity_type and mutation.entity_id
        ]
        recoverable.sort(key=lambda item: item.modified_at, reverse=True)
        page = recoverable[offset : offset + limit + 1]
        return RecoverableMutationListResponse(
            items=[
                RecoverableMutationItem(
                    audit_id=item.audit_id,
                    operation_id=item.operation_id,
                    diagnostics_id=item.diagnostics_id,
                    user_id=item.user_id,
                    entity_key=item.entity_key,
                    entity_type=item.entity_type,
                    entity_id=item.entity_id,
                    expected_revision=item.revision,
                    payload=dict(item.payload),
                    created_at=item.modified_at,
                )
                for item in page[:limit]
            ],
            limit=limit,
            offset=offset,
            has_more=len(page) > limit,
        )

    async def record_client_diagnostic(
        self,
        body: ClientDiagnosticRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ClientDiagnosticResponse:
        context_keys = tuple(sorted(str(key) for key in body.context))
        async with self._lock:
            self.diagnostics.append(
                StoredDiagnostic(
                    diagnostics_id=diagnostics_id,
                    operation_id=operation_id,
                    user_id=user.user_id,
                    severity=body.severity,
                    component=body.component,
                    message=body.message,
                    context=dict(body.context),
                    redacted=body.redacted,
                    created_at=datetime.now(UTC).isoformat(),
                    context_keys=context_keys,
                )
            )
        return ClientDiagnosticResponse(diagnostics_id=diagnostics_id)

    async def list_client_diagnostics(
        self,
        *,
        user_id: str = "",
        component: str = "",
        severity: str = "",
        machine_id: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> ClientDiagnosticListResponse:
        def _matches(item: StoredDiagnostic) -> bool:
            if user_id and item.user_id != user_id:
                return False
            if component and item.component != component:
                return False
            if severity and item.severity != severity:
                return False
            if machine_id and str(item.context.get("machine_id") or "") != machine_id:
                return False
            return True

        async with self._lock:
            matching = [item for item in reversed(self.diagnostics) if _matches(item)]
            page = matching[offset : offset + limit + 1]
        return ClientDiagnosticListResponse(
            items=[
                ClientDiagnosticItem(
                    diagnostics_id=item.diagnostics_id,
                    operation_id=item.operation_id,
                    user_id=item.user_id,
                    severity=item.severity,
                    component=item.component,
                    message=item.message,
                    context=dict(item.context),
                    redacted=item.redacted,
                    created_at=item.created_at,
                )
                for item in page[:limit]
            ],
            limit=limit,
            offset=offset,
            has_more=len(page) > limit,
        )

    async def import_source(
        self,
        body: SourceImportRequest,
        *,
        user: UserContext,
        impact: ImpactRule,
        operation_id: str,
        diagnostics_id: str,
    ) -> SourceImportResponse:
        if impact.operation == "*":
            raise UnknownImpact
        source_key = str(body.source_key or "").strip()
        if not source_key:
            raise ValueError("source_key is required")
        source_kind = str(body.source_kind or "").strip()
        if source_kind != "source_rows":
            raise UnknownImpact
        entity_key = f"{source_kind}:{source_key}"
        source_batch_id = uuid.uuid4().hex
        idempotency_key = str(body.idempotency_key or body.client_import_id or "").strip()
        request_digest = _mutation_request_digest(
            user_id=user.user_id,
            operation="import",
            entity_type=source_kind,
            entity_id=source_key,
            payload=_source_import_request_payload(body),
        )
        rows_by_record_key: dict[str, dict[str, object]] = {}
        authoritative_readback: dict[str, object] = {}
        ramp_reconciliation_receipt: dict[str, object] = {}
        if source_key != SOURCE_RAMP:
            for row in body.rows:
                record_key = str(row.get("record_key") or "").strip()
                if not record_key:
                    continue
                rows_by_record_key[record_key] = dict(row)
        async with self._lock:
            if idempotency_key and idempotency_key in self._idempotency_digests_by_key:
                if self._idempotency_digests_by_key[idempotency_key] != request_digest:
                    raise MutationRejected(
                        409,
                        "idempotency_key_reused",
                        "idempotency key was already used for a different mutation request",
                    )
                return self._source_import_responses_by_idempotency_key[idempotency_key]
            current_revision = self.revisions.get(entity_key, 0)
            if int(body.base_revision) != current_revision:
                raise RevisionConflict(
                    current_revision,
                    entity_key=entity_key,
                    expected_revision=int(body.base_revision),
                )
            stored = self.source_imports.get(source_key)
            business_changed = True
            receipt_status = RAMP_RECEIPT_APPLIED
            if source_key == SOURCE_RAMP:
                existing_rows = (
                    [dict(row) for row in stored.rows_by_record_key.values()]
                    if stored is not None
                    else []
                )
                incoming_rows = [dict(row) for row in body.rows]
                preview_plan = _ramp_repository_plan(
                    existing_rows=existing_rows,
                    incoming_rows=incoming_rows,
                    form_key=str(body.form_key or ""),
                    resolutions=[
                        dict(item)
                        for item in list(
                            getattr(body, "ramp_resolutions", ()) or ()
                        )
                    ],
                )
                preview_plan = verify_ramp_reconciliation_plan(
                    expected_plan_hash=str(
                        body.reconciliation_plan_hash or ""
                    ),
                    plan=preview_plan,
                    source_revision=current_revision,
                )
                plan = preview_plan
                plan["preview_reconciliation_plan_hash"] = str(
                    preview_plan["reconciliation_plan_hash"]
                )
                if not bool(plan.get("confirm_allowed")):
                    raise RampReconciliationError(
                        "ramp_reconciliation_ambiguous"
                    )
                business_changed = bool(plan.get("business_changed"))
                receipt_status = (
                    RAMP_RECEIPT_APPLIED
                    if business_changed
                    else RAMP_RECEIPT_AUDIT_ONLY
                )
                rows_by_record_key = {
                    str(row.get("record_key") or ""): dict(row)
                    for row in existing_rows
                    if str(row.get("record_key") or "")
                }
                raw_audit_record_keys: list[str] = []
                for action in list(plan.get("actions") or []):
                    action = dict(action)
                    kind = str(action.get("kind") or "")
                    record_key = str(action.get("record_key") or "")
                    old_row: dict[str, object] = {}
                    if kind == "migrate_legacy":
                        old_key = str(action.get("legacy_record_key") or "")
                        old_row = dict(rows_by_record_key.get(old_key) or {})
                        rows_by_record_key.pop(old_key, None)
                    elif record_key:
                        old_row = dict(rows_by_record_key.get(record_key) or {})
                    if kind == "exact_existing":
                        if bool(action.get("raw_audit_changed")):
                            incoming = incoming_rows[
                                int(action["input_index"])
                            ]
                            rows_by_record_key[record_key] = {
                                **old_row,
                                "raw_row_hash": incoming.get(
                                    "raw_row_hash"
                                ),
                                "raw_json": incoming.get("raw_json"),
                                "canonical_fields": incoming["canonical_fields"],
                                "canonical_content_hash": incoming["canonical_content_hash"],
                                "source_content_hash": incoming.get("source_content_hash"),
                            }
                            raw_audit_record_keys.append(record_key)
                        continue
                    if kind in {
                        "new",
                        "migrate_legacy",
                        "amount_only_change",
                        "content_change",
                        "reactivate",
                    }:
                        input_index = int(action["input_index"])
                        row = dict(incoming_rows[input_index])
                        row.update(
                            {
                                "record_key": record_key,
                                "record_key_provisional": False,
                                "identity_authority": "repository_reconciliation",
                                "source_form_key": str(body.form_key or ""),
                                "form_key": str(body.form_key or ""),
                                "identity_version": RAMP_IDENTITY_VERSION,
                                "occurrence_ordinal": int(
                                    action["occurrence_ordinal"]
                                ),
                                "is_deleted": False,
                            }
                        )
                        for overlay_key in (
                            "manual_rows",
                            "has_manual_overlay",
                            "manual_overlay_hash",
                            "cell_state",
                            "audit_history",
                            "adjustment_history",
                            "conflict_history",
                        ):
                            if overlay_key in old_row:
                                row[overlay_key] = old_row[overlay_key]
                        if bool(action.get("manual_rebase_required")):
                            manual_rows = [
                                dict(item)
                                for item in list(old_row.get("manual_rows") or [])
                            ]
                            parent_ids = {
                                str(item.get("parent_row_id") or "").strip()
                                for item in manual_rows
                                if str(item.get("parent_row_id") or "").strip()
                            }
                            leaves = [
                                {
                                    "row_id": str(item.get("row_id") or ""),
                                    "sort_order": int(item.get("sort_order") or 0),
                                    "amount": item.get("split_amount"),
                                }
                                for item in manual_rows
                                if str(item.get("row_id") or "") not in parent_ids
                            ]
                            scaled = scale_manual_leaf_amounts(
                                old_amount=old_row.get("amount"),
                                new_amount=row.get("amount"),
                                leaves=leaves,
                            )
                            if scaled != dict(
                                action.get("manual_rebase_plan") or {}
                            ):
                                raise RampReconciliationError(
                                    "ramp_reconciliation_stale_preview"
                                )
                            amount_by_row_id = {
                                str(item["row_id"]): str(item["new_amount"])
                                for item in list(scaled["leaves"])
                            }
                            for manual_row in manual_rows:
                                row_id = str(manual_row.get("row_id") or "")
                                if row_id in amount_by_row_id:
                                    manual_row["split_amount"] = amount_by_row_id[row_id]
                            row["manual_rows"] = manual_rows
                        rows_by_record_key[record_key] = row
                    elif kind in {"retire", "retire_legacy"}:
                        old_key = str(
                            action.get("record_key")
                            or action.get("legacy_record_key")
                            or ""
                        )
                        if old_key in rows_by_record_key:
                            rows_by_record_key[old_key] = {
                                **rows_by_record_key[old_key],
                                "is_deleted": True,
                                "retirement_reason": "complete_form_omission",
                            }
                rows_imported = sum(
                    1
                    for action in list(plan.get("actions") or [])
                    if str(dict(action).get("kind") or "")
                    in {
                        "new",
                        "migrate_legacy",
                        "amount_only_change",
                        "content_change",
                        "reactivate",
                    }
                )
                authoritative_readback = build_ramp_authoritative_readback(
                    before_rows=existing_rows,
                    after_rows=list(rows_by_record_key.values()),
                    actions=[
                        dict(action)
                        for action in list(plan.get("actions") or [])
                    ],
                )
                ramp_reconciliation_receipt = {
                    **_ramp_plan_receipt(plan),
                    "raw_audit_record_keys": sorted(
                        set(raw_audit_record_keys)
                    ),
                    "authoritative_readback": authoritative_readback,
                }
            else:
                rows_imported = len(rows_by_record_key)
            next_revision = current_revision + (1 if business_changed else 0)
            if source_key == SOURCE_RAMP:
                ramp_reconciliation_receipt.update(
                    {
                        "receipt_version": "ramp.import-receipt.v2",
                        "receipt_status": receipt_status,
                        "source_key": SOURCE_RAMP,
                        "source_batch_id": source_batch_id,
                        "file_sha256": str(
                            body.file_sha256 or ""
                        ).strip(),
                        "base_revision": current_revision,
                        "result_revision": next_revision,
                        "operation_id": operation_id,
                        "diagnostics_id": diagnostics_id,
                    }
                )
            if business_changed:
                self.revisions[entity_key] = next_revision
            audit_id = uuid.uuid4().hex
            updated_at = datetime.now(UTC).timestamp()
            source_meta = (
                _source_meta_record(
                    source_key=source_key,
                    source_detail=body.source_detail,
                    rows_imported=rows_imported,
                    updated_at=updated_at,
                    source_kind=source_kind,
                )
            )
            queued_jobs = (
                [
                    QueuedJob(
                        job_id=uuid.uuid4().hex,
                        job_type=job_type,
                        cache_scopes=list(impact.cache_scopes),
                        project_ids=[],
                        source_key=source_key,
                        source_batch_id=source_batch_id,
                    )
                    for job_type in impact.compute_jobs
                ]
                if business_changed
                else []
            )
            created_at = datetime.now(UTC).isoformat()
            self.jobs.extend(
                StoredComputeJob(
                    job_id=job.job_id,
                    audit_id=audit_id,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                    job_type=job.job_type,
                    status=job.status,
                    cache_scopes=tuple(job.cache_scopes),
                    project_ids=tuple(job.project_ids),
                    source_key=job.source_key,
                    source_batch_id=job.source_batch_id,
                    source_detail=str(body.source_detail or "").strip(),
                    rows_imported=rows_imported,
                    rows_skipped=max(0, int(body.rows_skipped or 0)),
                    created_at=created_at,
                    owner_user_id=user.user_id,
                    progress_updated_at=created_at,
                )
                for job in queued_jobs
            )
            if (
                source_key != SOURCE_RAMP
                and body.import_mode == "incremental"
                and source_key in self.source_imports
            ):
                existing_rows = dict(self.source_imports[source_key].rows_by_record_key)
                existing_rows.update(rows_by_record_key)
                rows_by_record_key = existing_rows
            if business_changed or (
                source_key == SOURCE_RAMP and raw_audit_record_keys
            ):
                self.source_imports[source_key] = StoredSourceImport(
                    source_kind=body.source_kind,
                    source_key=source_key,
                    source_batch_id=(
                        source_batch_id
                        if business_changed or stored is None
                        else stored.source_batch_id
                    ),
                    rows_by_record_key=rows_by_record_key,
                    source_meta=source_meta,
                )
            response = SourceImportResponse(
                revision=next_revision,
                source_kind=body.source_kind,
                source_key=source_key,
                source_batch_id=source_batch_id,
                rows_imported=rows_imported,
                rows_skipped=body.rows_skipped,
                source_meta=source_meta,
                operation_id=operation_id,
                diagnostics_id=diagnostics_id,
                impacted=impact,
                queued_jobs=queued_jobs,
                business_changed=business_changed,
                receipt_status=receipt_status,
                ramp_reconciliation=(
                    ramp_reconciliation_receipt
                    if source_key == SOURCE_RAMP
                    else {}
                ),
                authoritative_readback=authoritative_readback,
            )
            if idempotency_key:
                self._source_import_responses_by_idempotency_key[idempotency_key] = response
                self._idempotency_digests_by_key[idempotency_key] = request_digest
            return response

    async def source_revision(self, *, source_kind: str, source_key: str) -> int:
        entity_key = f"{str(source_kind or '').strip()}:{str(source_key or '').strip()}"
        async with self._lock:
            return int(self.revisions.get(entity_key, 0))

    async def preview_source_import(
        self,
        *,
        source_key: str,
        import_mode: str,
        incoming_record_keys: tuple[str, ...] = (),
        incoming_rows: tuple[dict[str, object], ...] = (),
        form_key: str = "",
        ramp_resolutions: tuple[dict[str, object], ...] = (),
        file_sha256: str = "",
        staging_contract: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        if str(source_key) == SOURCE_RAMP:
            async with self._lock:
                stored = self.source_imports.get(SOURCE_RAMP)
                existing_rows = (
                    [dict(row) for row in stored.rows_by_record_key.values()]
                    if stored is not None
                    else []
                )
                current_revision = int(
                    self.revisions.get("source_rows:ramp", 0)
                )
            plan = _ramp_repository_plan(
                existing_rows=existing_rows,
                incoming_rows=[dict(row) for row in incoming_rows],
                form_key=form_key,
                resolutions=[
                    dict(item) for item in ramp_resolutions
                ],
                file_sha256=file_sha256,
                staging_contract=staging_contract,
            )
            return _ramp_preview_payload(
                plan=plan,
                existing_rows=existing_rows,
                current_revision=current_revision,
            )
        incoming = {str(key) for key in incoming_record_keys if str(key)}
        async with self._lock:
            stored = self.source_imports.get(str(source_key))
            existing = set(stored.rows_by_record_key) if stored is not None else set()
        missing = sorted(existing - incoming) if import_mode == "snapshot" else []
        return {
            "existing_rows": len(existing),
            "reliable_matches": len(existing & incoming),
            "new_rows": len(incoming - existing),
            "missing_rows": len(missing),
            "missing_record_keys": missing[:100],
            "unsafe_manual_state_migrations": [],
        }

    async def permission_rules(self, *, user_id: str, action: str) -> list[PermissionRule]:
        return list(self.user_permission_rules.get((str(user_id), str(action)), ()))

    async def project_type(self, *, project_id: str) -> str:
        return str(self.project_types.get(str(project_id), ""))

    async def project_cost_owner(self, *, project_id: str) -> str:
        return str(self.project_cost_owners.get(str(project_id), ""))

    async def queue_counts(self) -> QueueCounts:
        counts = QueueCounts()
        async with self._lock:
            for job in self.jobs:
                if job.status == "queued":
                    counts.queued += 1
                elif job.status == "running":
                    counts.running += 1
                elif job.status == "failed":
                    counts.failed += 1
                elif job.status == "done":
                    counts.done += 1
        return counts

    async def queue_compute_job(
        self,
        body: ComputeJobStartRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ComputeJobResponse:
        clean_job_type = str(body.job_type or "").strip()
        if clean_job_type not in KNOWN_JOB_TYPES:
            raise MutationRejected(400, "unknown_job_type", "compute job type is not registered")
        project_ids = _trusted_compute_job_project_ids(body, user)
        if clean_job_type == APPLY_AI_COST_ANALYSIS_JOB_TYPE:
            try:
                validate_apply_ai_request_payload(body.payload)
            except ApplyAiCostAnalysisRequestError as exc:
                raise MutationRejected(400, "invalid_apply_ai_payload", str(exc)) from exc
            if not project_ids:
                raise MutationRejected(
                    403,
                    "project_access_denied",
                    "authenticated user has no project grant for AI analysis apply",
                )
        if not _user_can_access_compute_job(project_ids, user):
            raise MutationRejected(403, "project_access_denied", "user cannot start this compute job")
        idempotency_key = str(body.idempotency_key or "").strip()
        source_key = body.resolved_source_key()
        entity_key = f"job:{clean_job_type}:{','.join(project_ids) or source_key or '__org__'}"
        request_digest = _mutation_request_digest(
            user_id=user.user_id,
            operation="start",
            entity_type="compute_job",
            entity_id=entity_key,
            payload=body.model_dump(mode="python"),
        )
        async with self._lock:
            existing = (
                next(
                    (job for job in self.jobs if job.idempotency_key == idempotency_key),
                    None,
                )
                if idempotency_key
                else None
            )
            if existing is not None:
                if self._idempotency_digests_by_key.get(idempotency_key) != request_digest:
                    raise MutationRejected(
                        409,
                        "idempotency_key_reused",
                        "idempotency key was already used for a different mutation request",
                    )
                return _compute_job_response(existing)
            if idempotency_key in self._idempotency_digests_by_key:
                raise MutationRejected(
                    409,
                    "idempotency_key_reused",
                    "idempotency key was already used for a different mutation request",
                )
            stored = StoredComputeJob(
                job_id=uuid.uuid4().hex,
                audit_id=uuid.uuid4().hex,
                operation_id=operation_id,
                diagnostics_id=diagnostics_id,
                job_type=clean_job_type,
                status="queued",
                project_ids=project_ids,
                source_key=source_key,
                source_batch_id=body.resolved_source_batch_id(),
                created_at=datetime.now(UTC).isoformat(),
                idempotency_key=str(body.idempotency_key),
                request_payload=dict(body.payload),
                owner_user_id=user.user_id,
                progress_updated_at=datetime.now(UTC).isoformat(),
            )
            self.jobs.append(stored)
            if idempotency_key:
                self._idempotency_digests_by_key[idempotency_key] = request_digest
        return _compute_job_response(stored)

    async def cancel_compute_job(
        self,
        job_id: str,
        *,
        user: UserContext,
    ) -> ComputeJobResponse:
        clean_job_id = str(job_id or "").strip()
        now = datetime.now(UTC).isoformat()
        async with self._lock:
            index = next(
                (idx for idx, item in enumerate(self.jobs) if item.job_id == clean_job_id),
                None,
            )
            if index is None:
                raise ComputeJobNotFound(clean_job_id)
            stored = self.jobs[index]
            if not _user_can_cancel_compute_job(
                stored.project_ids,
                user,
                owner_user_id=stored.owner_user_id,
            ):
                raise ComputeJobNotFound(clean_job_id)
            if stored.status == "cancelled":
                return _compute_job_response(stored)
            if stored.status not in {"queued", "failed", "leased", "running"}:
                raise MutationRejected(
                    409,
                    "compute_job_not_cancellable",
                    "compute job is already terminal",
                )
            if stored.status in {"queued", "failed"}:
                stored = replace(
                    stored,
                    status="cancelled",
                    cancel_requested_at=now,
                    cancelled_at=now,
                    progress_stage="cancelled",
                    progress_updated_at=now,
                )
            else:
                stored = replace(stored, cancel_requested_at=now, progress_updated_at=now)
            self.jobs[index] = stored
            return _compute_job_response(stored)

    async def get_compute_job(
        self,
        job_id: str,
        *,
        user: UserContext,
    ) -> ComputeJobResponse:
        async with self._lock:
            stored = next((job for job in self.jobs if job.job_id == str(job_id)), None)
        if stored is None or not _user_can_observe_compute_job(
            stored.project_ids,
            user,
            owner_user_id=stored.owner_user_id,
        ):
            raise ComputeJobNotFound(str(job_id))
        return _compute_job_response(stored)

    async def list_compute_jobs(
        self,
        *,
        user: UserContext,
        status: str = "",
        job_type: str = "",
        project_ids: tuple[str, ...] = (),
        source_key: str = "",
        source_batch_id: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> ComputeJobListResponse:
        clean_status = str(status or "").strip()
        clean_job_type = str(job_type or "").strip()
        clean_project_ids = tuple(
            str(project_id or "").strip() for project_id in project_ids if str(project_id).strip()
        )
        clean_source_key = str(source_key or "").strip()
        clean_source_batch_id = str(source_batch_id or "").strip()
        async with self._lock:
            items = list(reversed(self.jobs))
        if clean_status:
            items = [item for item in items if item.status == clean_status]
        if clean_job_type:
            items = [item for item in items if item.job_type == clean_job_type]
        if clean_project_ids:
            required = set(clean_project_ids)
            items = [item for item in items if required.issubset(set(item.project_ids))]
        if clean_source_key:
            items = [item for item in items if item.source_key == clean_source_key]
        if clean_source_batch_id:
            items = [item for item in items if item.source_batch_id == clean_source_batch_id]
        items = [
            item
            for item in items
            if _user_can_observe_compute_job(
                item.project_ids,
                user,
                owner_user_id=item.owner_user_id,
            )
        ]
        bounded_offset = max(0, int(offset or 0))
        bounded_limit = max(1, min(int(limit or 50), 200))
        window = items[bounded_offset : bounded_offset + bounded_limit + 1]
        return ComputeJobListResponse(
            items=[_compute_job_summary(item) for item in window[:bounded_limit]],
            limit=bounded_limit,
            offset=bounded_offset,
            has_more=len(window) > bounded_limit,
        )

    async def run_queued_compute_jobs(
        self,
        *,
        max_jobs: int = 50,
        target_job_ids: tuple[str, ...] = (),
    ) -> ComputeJobRunResponse:
        bounded_limit = max(1, min(int(max_jobs or 50), 200))
        clean_targets = tuple(
            str(job_id or "").strip() for job_id in target_job_ids
        )
        if clean_targets and (
            any(not job_id for job_id in clean_targets)
            or len(set(clean_targets)) != len(clean_targets)
            or len(clean_targets) > bounded_limit
        ):
            raise ValueError(
                "target_job_ids must be unique, non-empty and within max_jobs"
            )
        run_items: list[ComputeJobRunItem] = []
        async with self._lock:
            if clean_targets:
                queued_by_id = {
                    str(job.job_id or ""): index
                    for index, job in enumerate(self.jobs)
                    if str(job.status or "") == "queued"
                }
                if any(job_id not in queued_by_id for job_id in clean_targets):
                    return ComputeJobRunResponse()
                queued_indexes = [
                    queued_by_id[job_id] for job_id in clean_targets
                ]
            else:
                queued_indexes = [
                    index
                    for index, job in enumerate(self.jobs)
                    if str(job.status or "") == "queued"
                ][:bounded_limit]
            for index in queued_indexes:
                job = self.jobs[index]
                result = execute_compute_job(job.job_type)
                self.jobs[index] = replace(job, status=result.status)
                run_items.append(
                    ComputeJobRunItem(
                        job_id=job.job_id,
                        job_type=job.job_type,
                        status=result.status,  # type: ignore[arg-type]
                        detail=result.detail,
                    )
                )
        return ComputeJobRunResponse(
            attempted=len(run_items),
            completed=sum(1 for item in run_items if item.status == "done"),
            failed=sum(1 for item in run_items if item.status == "failed"),
            items=run_items,
        )

    async def create_report_snapshot(
        self,
        body: ReportSnapshotCreateRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ReportSnapshotResponse:
        idempotency_key = str(body.idempotency_key or body.client_snapshot_id or "").strip()
        generated_by = str(user.display_name or user.user_id or "").strip() or user.user_id
        generated_at = _report_generated_at(body)
        snapshot_version = _report_snapshot_version(
            body,
            generated_by=generated_by,
            generated_at=generated_at,
        )
        stored = StoredReportSnapshot(
            report_id=uuid.uuid4().hex,
            report_type=body.report_type,
            title=str(body.title or ""),
            snapshot_version=snapshot_version,
            generated_at=generated_at,
            generated_by=generated_by,
            scope_type=str(body.scope_type or "project"),
            scope_key=str(body.scope_key or ""),
            project_ids=tuple(str(pid) for pid in body.project_ids if str(pid)),
            source_snapshot_versions={
                str(key): str(value) for key, value in body.source_snapshot_versions.items()
            },
            payload=dict(body.payload or {}),
        )
        async with self._lock:
            if idempotency_key and idempotency_key in self._report_responses_by_idempotency_key:
                return self._report_responses_by_idempotency_key[idempotency_key]
            self.report_snapshots[stored.report_id] = stored
            response = _report_response(stored)
            if idempotency_key:
                self._report_responses_by_idempotency_key[idempotency_key] = response
            return response

    async def get_report_snapshot(
        self,
        report_id: str,
        *,
        user: UserContext,
    ) -> ReportSnapshotResponse:
        async with self._lock:
            stored = self.report_snapshots.get(str(report_id))
        if stored is None:
            raise ReportSnapshotNotFound(str(report_id))
        return _report_response(stored)

    async def list_report_snapshots(
        self,
        *,
        user: UserContext,
        report_type: str = "",
        project_ids: tuple[str, ...] = (),
        scope_type: str = "",
        scope_key: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> ReportSnapshotListResponse:
        clean_project_ids = tuple(
            str(project_id) for project_id in project_ids if str(project_id).strip()
        )
        async with self._lock:
            items = list(reversed(list(self.report_snapshots.values())))
        if report_type:
            items = [item for item in items if item.report_type == report_type]
        if scope_type:
            items = [item for item in items if item.scope_type == scope_type]
        if scope_key:
            items = [item for item in items if item.scope_key == scope_key]
        if clean_project_ids:
            required = set(clean_project_ids)
            items = [item for item in items if required.issubset(set(item.project_ids))]
        items = [item for item in items if _user_can_access_report(item.project_ids, user)]
        bounded_offset = max(0, int(offset or 0))
        bounded_limit = max(1, min(int(limit or 50), 200))
        window = items[bounded_offset : bounded_offset + bounded_limit + 1]
        return ReportSnapshotListResponse(
            items=[_report_summary(item) for item in window[:bounded_limit]],
            limit=bounded_limit,
            offset=bounded_offset,
            has_more=len(window) > bounded_limit,
        )
