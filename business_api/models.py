"""Shared request and response contracts for the CostFlow business API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, NonNegativeInt, computed_field, model_validator

from .currency import normalize_currency_mapping, validate_explicit_currency_mapping
from .source_identity import SOURCE_RAMP, validate_source_import_contract


class ApiError(BaseModel):
    ok: Literal[False] = False
    code: str
    message: str
    operation_id: str
    diagnostics_id: str
    retryable: bool = False


class VersionInfo(BaseModel):
    service: str
    api_version: str
    min_client_version: str
    features: list[str]
    offline_mode: Literal["read_only"] = "read_only"


class HealthInfo(BaseModel):
    ok: bool
    service: str
    configured: bool
    api_version: str


class LoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str = ""
    expires_in: int = 0
    token_type: str = "bearer"
    user_id: str = ""
    username: str = ""
    role: str = "editor"
    display_name: str = ""
    org_id: str = "local"
    project_ids: list[str] = Field(default_factory=list)
    force_password_change: bool = False
    password_policy_version: str = ""


class UserContext(BaseModel):
    user_id: str
    role: str = "editor"
    display_name: str = ""
    avatar_url: str = ""
    org_id: str = "local"
    project_ids: list[str] = Field(default_factory=list)
    force_password_change: bool = False


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=8)


class ImpactRule(BaseModel):
    operation: str
    entity_type: str
    direct_tables: list[str]
    read_models: list[str]
    compute_jobs: list[str]
    cache_scopes: list[str]


class ImpactManifest(BaseModel):
    rules: list[ImpactRule]


class MutationDryRunRequest(BaseModel):
    operation: str = Field(min_length=1)
    entity_type: str = Field(min_length=1)
    entity_id: str | None = None
    base_revision: int = Field(default=0, ge=0)
    expected_revision: NonNegativeInt | None = None
    revision_scope: Literal["field", "row", "collection", "projection"] = "row"
    field_key: str | None = None
    guard_revisions: dict[str, NonNegativeInt] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)
    client_mutation_id: str = Field(min_length=1)
    actor_session_id: str = ""
    idempotency_key: str = ""

    @model_validator(mode="after")
    def validate_currency_authority(self) -> MutationDryRunRequest:
        validate_explicit_currency_mapping(self.payload)
        if self.entity_type == "split_row" and any(
                key in self.payload for key in ("__amount_origin_v1", "amount_origin", "leaf_overrides_json")):
            raise ValueError("split amount provenance is server-owned")
        return self


class MutationDryRunResponse(BaseModel):
    ok: Literal[True] = True
    accepted: bool
    operation_id: str
    diagnostics_id: str
    impacted: ImpactRule
    queued: bool
    reason: str = ""


class EditHistoryMoveRequest(BaseModel):
    model_config = {"extra": "forbid"}

    direction: Literal["undo", "redo"]
    target_action_id: str = Field(min_length=1, max_length=100)
    expected_revision: NonNegativeInt
    idempotency_key: str = Field(min_length=1, max_length=200)
    actor_session_id: str = Field(default="", max_length=200)


class MutationBatchRequest(BaseModel):
    model_config = {"extra": "forbid"}

    idempotency_key: str = Field(min_length=1, max_length=200)
    commands: list[MutationDryRunRequest] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def unique_commands(self):
        identities = [command.idempotency_key or command.client_mutation_id for command in self.commands]
        if len(set(identities)) != len(identities):
            raise ValueError("batch commands require distinct retry identities")
        return self


class MutationReceiptRequest(MutationBatchRequest):
    """Read-only confirmation of an exact original interactive request."""

    kind: Literal["mutation_single", "mutation_batch"]

    @model_validator(mode="after")
    def single_command(self):
        if self.kind == "mutation_single" and (len(self.commands) != 1
                or self.idempotency_key != self.commands[0].idempotency_key):
            raise ValueError("single receipt requires the exact original identity")
        return self


class CompactReceiptCommand(BaseModel):
    model_config = {"extra": "forbid"}

    idempotency_key: str = Field(min_length=1, max_length=200)
    client_mutation_id: str = Field(min_length=1, max_length=200)


class CompactMutationReceiptRequest(BaseModel):
    """Versioned identity-only query; never accepts business input values."""
    model_config = {"extra": "forbid"}

    kind: Literal["mutation_single", "mutation_batch"]
    idempotency_key: str = Field(min_length=1, max_length=200)
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    commands: list[CompactReceiptCommand] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def exact_identities(self):
        keys = [command.idempotency_key for command in self.commands]
        if len(set(keys)) != len(keys):
            raise ValueError("receipt requires distinct command identities")
        if self.kind == "mutation_single" and (len(keys) != 1 or keys[0] != self.idempotency_key):
            raise ValueError("single receipt requires the original identity")
        return self


class QueuedJob(BaseModel):
    job_id: str
    job_type: str
    status: Literal[
        "queued",
        "leased",
        "running",
        "succeeded",
        "failed",
        "dead",
        "done",
        "cancelled",
    ] = "queued"
    cache_scopes: list[str]
    project_ids: list[str] = Field(default_factory=list)
    source_key: str = ""
    source_batch_id: str = ""
    request_scope: dict[str, Any] = Field(default_factory=dict)


class MutationScopeEvent(BaseModel):
    scope_key: str
    event_sequence: int = Field(ge=1)
    previous_scope_sequence: int | None = Field(default=None, ge=0)


class MutationCommitResponse(BaseModel):
    ok: Literal[True] = True
    revision: int
    audit_id: str
    operation_id: str
    diagnostics_id: str
    impacted: ImpactRule
    queued_jobs: list[QueuedJob]
    authoritative: dict[str, Any] = Field(default_factory=dict)
    entity_key: str = ""
    revision_scope: Literal["field", "row", "collection"] = "row"
    field_key: str = ""
    event_sequence: int = 0
    scope_events: list[MutationScopeEvent] = Field(default_factory=list)
    content_hash: str = ""


class RecoverableMutationItem(BaseModel):
    """Latest authoritative delete that may be restored through the mutation API."""

    audit_id: str
    operation_id: str
    diagnostics_id: str
    user_id: str
    entity_key: str
    entity_type: str
    entity_id: str
    expected_revision: NonNegativeInt
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""


class RecoverableMutationListResponse(BaseModel):
    ok: Literal[True] = True
    items: list[RecoverableMutationItem] = Field(default_factory=list)
    limit: int
    offset: int
    has_more: bool = False


class SourceCaptureBinding(BaseModel):
    model_config = {"extra": "forbid"}
    run_id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    generation: int = Field(ge=1)
    export_scope_id: str = Field(min_length=1, max_length=128)
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    artifact_bytes: int = Field(gt=0, le=100 * 1024 * 1024)


class SourceImportRequest(BaseModel):
    source_kind: Literal["source_rows"]
    source_key: str = Field(min_length=1)
    base_revision: int = Field(ge=0)
    client_import_id: str = ""
    actor_session_id: str = ""
    idempotency_key: str = ""
    source_detail: str = ""
    source_columns: list[str] = Field(default_factory=list)
    matched_columns: dict[str, str] = Field(default_factory=dict)
    rows: list[dict[str, Any]] = Field(default_factory=list, min_length=1)
    rows_skipped: int = Field(default=0, ge=0)
    import_mode: Literal["incremental", "snapshot"] = "incremental"
    form_key: str = ""
    snapshot_mode: str = ""
    identity_version: str = ""
    file_sha256: str = ""
    reconciliation_plan_hash: str = ""
    ramp_resolutions: list[dict[str, Any]] = Field(default_factory=list)
    capture: SourceCaptureBinding | None = None
    lark_import_intent: Literal["manual_file"] | None = None

    @model_validator(mode="after")
    def inherit_currency_authority(self) -> SourceImportRequest:
        if self.lark_import_intent is not None and (
                self.source_key not in {"speed_lark", "payment_lark"} or self.capture is not None):
            raise ValueError("manual Lark intent requires an uncaptured Lark import")
        (
            self.import_mode,
            self.form_key,
            self.snapshot_mode,
            self.identity_version,
        ) = validate_source_import_contract(
            import_type="source_ramp" if self.source_key == SOURCE_RAMP else self.source_key,
            import_mode=self.import_mode,
            form_key=self.form_key,
            snapshot_mode=self.snapshot_mode,
            identity_version=self.identity_version,
        )
        if self.ramp_resolutions and self.identity_version != "ramp.identity.v2":
            raise ValueError(
                "ramp_resolutions require a Ramp identity.v2 source import"
            )
        self.rows = [normalize_currency_mapping(row) for row in self.rows]
        return self


class SourceInventoryItem(BaseModel):
    model_config = {"extra": "forbid"}
    record_key: str = Field(min_length=1, max_length=2048)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class SourceInventoryRequest(BaseModel):
    model_config = {"extra": "forbid"}
    protocol: Literal["source.delta.v1", "source.delta.lark.v2"] = "source.delta.v1"
    source_key: str = Field(min_length=1, max_length=128)
    base_revision: int = Field(ge=0)
    import_mode: Literal["incremental", "snapshot"]
    items: list[SourceInventoryItem] = Field(max_length=100000)
    capture: SourceCaptureBinding | None = None
    lark_import_intent: Literal["manual_file"] | None = None

    @model_validator(mode="after")
    def validate_identity_set(self):
        if self.lark_import_intent is not None and (
                self.source_key not in {"speed_lark", "payment_lark"} or self.capture is not None):
            raise ValueError("manual Lark intent requires an uncaptured Lark inventory")
        if self.capture and (self.protocol != "source.delta.lark.v2" or self.import_mode != "incremental"):
            raise ValueError("collection generations require incremental Lark inventory")
        if self.protocol == "source.delta.lark.v2" and self.source_key not in {"speed_lark", "payment_lark"}:
            raise ValueError("Lark inventory protocol requires a Lark source")
        keys = [item.record_key for item in self.items]
        if self.source_key != self.source_key.strip() or any(key != key.strip() or not key for key in keys):
            raise ValueError("source inventory identities must be nonblank and normalized")
        if len(keys) != len(set(keys)):
            raise ValueError("source inventory has duplicate record identities")
        return self


class SourceInventoryResponse(BaseModel):
    protocol: Literal["source.delta.v1"] = "source.delta.v1"
    commit_encoding: Literal["source.delta.gzip.v1"] = "source.delta.gzip.v1"
    source_key: str
    base_revision: int
    inventory_hash: str
    upload_record_keys: list[str]
    removed_record_keys: list[str]
    unchanged_count: int
    preview_supported: bool = False


class SourceDeltaPreviewResponse(BaseModel):
    status: Literal["awaiting_confirmation"] = "awaiting_confirmation"
    source_key: str
    base_revision: int
    preview_hash: str
    counts: dict[str, int]
    source_conflicts: list[dict[str, Any]] = Field(default_factory=list)


class SourceDeltaResultRequest(BaseModel):
    model_config = {"extra": "forbid"}
    source_key: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=256)


class SourceDeltaCommitRequest(SourceImportRequest):
    model_config = {"extra": "forbid"}
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=100000)
    inventory: SourceInventoryRequest
    inventory_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    removed_record_keys: list[str] = Field(default_factory=list, max_length=100000)
    preview_hash: str = Field(default="", pattern=r"^$|^[0-9a-f]{64}$")
    preview_only: bool = False

    @model_validator(mode="after")
    def validate_inventory_binding(self):
        if self.lark_import_intent != self.inventory.lark_import_intent:
            raise ValueError("manual Lark intent does not match the inventory")
        if self.capture != self.inventory.capture:
            raise ValueError("source capture does not match the inventory")
        if self.capture is not None and not self.preview_only and not self.preview_hash:
            raise ValueError("automatic collection requires its bound preview before confirmation")
        if (self.source_key, self.base_revision, self.import_mode) != (
            self.inventory.source_key, self.inventory.base_revision, self.inventory.import_mode
        ):
            raise ValueError("source delta inventory scope does not match the commit")
        return self


class SourceDeltaCompressedRequest(BaseModel):
    model_config = {"extra": "forbid"}
    encoding: Literal["source.delta.gzip.v1"]
    payload: str = Field(min_length=1, max_length=8 * 1024 * 1024)


class SourceRevisionResponse(BaseModel):
    ok: Literal[True] = True
    source_kind: Literal["source_rows", "file_import"]
    source_key: str
    revision: int


class SourceMetaRecord(BaseModel):
    source_key: str
    updated_at: float = 0.0
    status: str = ""
    detail: str = ""
    excel_path: str = ""


class SourceImportResponse(BaseModel):
    ok: Literal[True] = True
    revision: int
    source_kind: Literal["source_rows"]
    source_key: str
    source_batch_id: str
    rows_imported: int
    rows_skipped: int = 0
    source_meta: SourceMetaRecord
    operation_id: str
    diagnostics_id: str
    impacted: ImpactRule
    queued_jobs: list[QueuedJob] = Field(default_factory=list)
    business_changed: bool = True
    receipt_status: str = "applied"
    ramp_reconciliation: dict[str, Any] = Field(default_factory=dict)
    authoritative_readback: dict[str, Any] = Field(default_factory=dict)
    source_conflicts: list[dict[str, Any]] = Field(default_factory=list)
    source_identity_mappings: list[dict[str, Any]] = Field(default_factory=list)
    changed_record_keys: list[str] = Field(default_factory=list)
    original_form_record_keys: list[str] = Field(default_factory=list)


class ClientDiagnosticRequest(BaseModel):
    severity: Literal["debug", "info", "warning", "error", "critical"]
    component: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=1000)
    context: dict[str, Any] = Field(default_factory=dict)
    redacted: bool = True


class ClientDiagnosticResponse(BaseModel):
    ok: Literal[True] = True
    diagnostics_id: str
    accepted: bool = True


class ClientDiagnosticItem(BaseModel):
    diagnostics_id: str
    operation_id: str
    user_id: str
    severity: str
    component: str
    message: str
    context: dict[str, Any] = Field(default_factory=dict)
    redacted: bool = True
    created_at: str = ""


class ClientDiagnosticListResponse(BaseModel):
    ok: Literal[True] = True
    items: list[ClientDiagnosticItem] = Field(default_factory=list)
    limit: int = 100
    offset: int = 0
    has_more: bool = False


class QueueCounts(BaseModel):
    queued: int = 0
    leased: int = 0
    running: int = 0
    failed: int = 0
    succeeded: int = 0
    dead: int = 0
    done: int = 0
    cancelled: int = 0


class QueueStatus(BaseModel):
    ok: Literal[True] = True
    counts: QueueCounts
    max_worker_count: int
    max_inline_compute_ms: int
    default_queue_timeout_seconds: int


class ComputeJobSummary(BaseModel):
    job_id: str
    audit_id: str
    operation_id: str
    diagnostics_id: str
    job_type: str
    status: Literal[
        "queued", "leased", "running", "succeeded", "failed", "dead", "done", "cancelled"
    ] = "queued"
    cache_scopes: list[str] = Field(default_factory=list)
    project_ids: list[str] = Field(default_factory=list)
    invalidation: dict[str, Any] | None = None
    source_key: str = ""
    source_batch_id: str = ""
    source_detail: str = ""
    rows_imported: int = 0
    rows_skipped: int = 0
    attempts: int = 0
    output_revision: int | None = None
    progress_stage: str = "queued"
    progress_current: int = Field(default=0, ge=0)
    progress_total: int = Field(default=1, ge=1)
    progress_updated_at: str = ""
    cancel_requested_at: str = ""
    cancelled_at: str = ""
    started_at: str = ""
    heartbeat_at: str = ""
    finished_at: str = ""
    created_at: str = ""

    @computed_field
    @property
    def progress(self) -> float:
        if self.status in {"succeeded", "done"}:
            return 1.0
        return min(1.0, max(0.0, self.progress_current / self.progress_total))


class ComputeJobResponse(ComputeJobSummary):
    ok: Literal[True] = True


class ComputeJobListResponse(BaseModel):
    ok: Literal[True] = True
    items: list[ComputeJobSummary] = Field(default_factory=list)
    limit: int = 50
    offset: int = 0
    has_more: bool = False


class ComputeJobRunItem(BaseModel):
    job_id: str
    job_type: str
    status: Literal["failed", "dead", "succeeded", "done", "cancelled"]
    detail: str = ""
    output_revision: int | None = None


class ComputeJobRunResponse(BaseModel):
    ok: Literal[True] = True
    attempted: int = 0
    completed: int = 0
    failed: int = 0
    items: list[ComputeJobRunItem] = Field(default_factory=list)


class SplitCompensationRecord(BaseModel):
    model_config = {"extra": "forbid", "strict": True, "str_strip_whitespace": True}

    source_key: Literal["payment_lark", "speed_lark", "ramp"]
    record_key: str = Field(min_length=1, max_length=512)


class SplitCompensationRequest(BaseModel):
    model_config = {"extra": "forbid", "strict": True, "str_strip_whitespace": True}

    compensates_job_id: str = Field(min_length=1, max_length=128)
    expected_output_revision: int = Field(ge=1)
    predecessor_job_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_predecessor_output_revision: int | None = Field(default=None, ge=1)
    source_records: list[SplitCompensationRecord] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def unique_records(self):
        if (self.predecessor_job_id is None) != (self.expected_predecessor_output_revision is None):
            raise ValueError("split compensation predecessor identity and revision are required together")
        if self.predecessor_job_id == self.compensates_job_id:
            raise ValueError("split compensation predecessor must differ from its native root")
        pairs = [(record.source_key, record.record_key) for record in self.source_records]
        if len(set(pairs)) != len(pairs):
            raise ValueError("split compensation records must be unique")
        return self


class ComputeJobStartRequest(BaseModel):
    split_compensation: SplitCompensationRequest | None = None

    @model_validator(mode="before")
    @classmethod
    def reject_compensation_extra(cls, value):
        if isinstance(value, dict) and value.get("split_compensation") is not None:
            if set(value) - set(cls.model_fields):
                raise ValueError("unknown split compensation request field")
        return value

    job_type: str = Field(min_length=1)
    scope: dict[str, str] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)
    client_job_id: str = ""
    project_ids: list[str] = Field(default_factory=list)
    source_key: str = ""
    source_batch_id: str = ""
    idempotency_key: str = Field(min_length=1)

    @model_validator(mode="after")
    def exact_split_compensation(self):
        if self.split_compensation is not None and (
            self.job_type != "rebuild_split_rows" or self.scope or self.payload
            or self.project_ids or self.source_key or self.source_batch_id
            or not self.idempotency_key.strip()
        ):
            raise ValueError("split compensation accepts only its typed exact record scope")
        return self

    def resolved_project_ids(self) -> tuple[str, ...]:
        values = list(self.project_ids)
        values.append(str(self.scope.get("project_id") or ""))
        return tuple(dict.fromkeys(value.strip() for value in values if value.strip()))

    def resolved_source_key(self) -> str:
        return str(self.source_key or self.payload.get("source_key") or "").strip()

    def resolved_source_batch_id(self) -> str:
        return str(
            self.source_batch_id or self.payload.get("source_batch_id") or ""
        ).strip()


class ChangeEventItem(BaseModel):
    event_sequence: int = Field(ge=1)
    previous_scope_sequence: int | None = Field(default=None, ge=0)
    event_id: str
    scope_key: str
    audit_id: str
    operation_id: str
    diagnostics_id: str
    client_mutation_id: str = ""
    operation: str
    entity_type: str
    entity_id: str = ""
    field_key: str = ""
    revision_scope: Literal["field", "row", "collection"] = "row"
    revision: int = Field(ge=1)
    actor_id: str
    actor_display_name: str = ""
    authoritative: dict[str, Any] = Field(default_factory=dict)
    content_hash: str
    is_deleted: bool = False
    created_at: str = ""


class ChangeEventPage(BaseModel):
    ok: Literal[True] = True
    scope_key: str
    items: list[ChangeEventItem] = Field(default_factory=list)
    last_event_id: int = 0
    has_more: bool = False


class RuntimeProjectionManifest(BaseModel):
    preferences: dict[str, Any] = Field(default_factory=dict)
    view_key: str
    revision: str
    content_hash: str
    event_sequence: int = 0
    state: Literal["ready", "verified_empty", "building", "incomplete", "failed"]
    presentation_contract_version: str
    missing_requirements: list[str] = Field(default_factory=list)
    total_count: int = 0
    full_content_hash: str = ""
    logical_hash: str = ""
    next_cursor: str = ""
    authoritative_footer: dict[str, Any] = Field(default_factory=dict)


class RuntimeSnapshotManifest(BaseModel):
    preferences: dict[str, Any] = Field(default_factory=dict)
    ok: Literal[True] = True
    scope_key: str
    revision: str
    content_hash: str
    event_sequence: int = 0
    generated_at: str = ""
    state: Literal["ready", "verified_empty", "building", "incomplete", "failed"]
    presentation_contract_version: str
    missing_requirements: list[str] = Field(default_factory=list)
    total_count: int = 0
    full_content_hash: str = ""
    logical_hash: str = ""
    next_cursor: str = ""
    authoritative_footer: dict[str, Any] = Field(default_factory=dict)
    projections: list[RuntimeProjectionManifest] = Field(default_factory=list)


class RuntimeSnapshotEnvelope(BaseModel):
    ok: Literal[True] = True
    view_key: str
    scope_key: str
    revision: str
    content_hash: str
    event_sequence: int = 0
    generated_at: str = ""
    state: Literal["ready", "verified_empty", "building", "incomplete", "failed"]
    presentation_contract_version: str
    missing_requirements: list[str] = Field(default_factory=list)
    total_count: int = 0
    full_content_hash: str = ""
    logical_hash: str = ""
    next_cursor: str = ""
    authoritative_footer: dict[str, Any] = Field(default_factory=dict)
    payload: Any


class ReportSnapshotCreateRequest(BaseModel):
    report_type: Literal["dynamic", "post_eval"]
    title: str = Field(min_length=1)
    client_snapshot_id: str = ""
    actor_session_id: str = ""
    idempotency_key: str = ""
    scope_type: str = "project"
    scope_key: str = ""
    project_ids: list[str] = Field(default_factory=list)
    generated_at: str = ""
    source_snapshot_versions: dict[str, str] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)


class ReportSnapshotResponse(BaseModel):
    ok: Literal[True] = True
    report_id: str
    report_type: Literal["dynamic", "post_eval"]
    title: str
    snapshot_version: str
    generated_at: str
    generated_by: str
    scope_type: str = "project"
    scope_key: str = ""
    project_ids: list[str] = Field(default_factory=list)
    source_snapshot_versions: dict[str, str] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)


class ReportSnapshotSummary(BaseModel):
    report_id: str
    report_type: Literal["dynamic", "post_eval"]
    title: str
    snapshot_version: str
    generated_at: str
    generated_by: str
    scope_type: str = "project"
    scope_key: str = ""
    project_ids: list[str] = Field(default_factory=list)
    source_snapshot_versions: dict[str, str] = Field(default_factory=dict)


class ReportSnapshotListResponse(BaseModel):
    ok: Literal[True] = True
    items: list[ReportSnapshotSummary] = Field(default_factory=list)
    limit: int = 50
    offset: int = 0
    has_more: bool = False


class ProjectMappingsBatchRequest(BaseModel):
    source_project_tokens: list[str] = Field(min_length=1, max_length=50_000)


class ReadModelEnvelope(BaseModel):
    ok: Literal[True] = True
    read_model: str
    snapshot_version: str
    generated_at: str
    scope: dict[str, Any] = Field(default_factory=dict)
    payload: Any
