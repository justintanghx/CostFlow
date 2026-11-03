"""Authorization-first file import service for the cloud API boundary."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import secrets
import tempfile
import uuid
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from io import BytesIO
from typing import Any, BinaryIO

from psycopg import OperationalError
from psycopg_pool import PoolTimeout

from .diagnostics_events import sanitize_exception_message
from .file_imports import (
    BUSINESS_IMPORT_ENTITY_TYPES,
    MAX_IMPORT_FILE_BYTES,
    PARSER_VERSION,
    SOURCE_IMPORT_TYPES,
    ParsedImportFile,
    parse_import_path,
)
from .import_lifecycle import (
    ImportLifecycleStore,
    PostgresImportLifecycleStore,
    _scheduled_preview_identity,
    inspect_archive,
)
from .models import UserContext
from .permissions import ACTION_IMPORT_SOURCE_DATA, check_business_permission
from .ramp_legacy_migration import (
    PHASE3_RAMP_STAGING_CONTRACT_ID,
    validate_phase3_ramp_staging_binding,
)
from .source_identity import validate_source_import_contract

FLOW_SOURCE_IMPORTS = {"source_payment_lark": "payment", "source_speed_lark": "speed_lark"}


IMPORT_ACTIONS = {
    "contract_ledger": "import_contract_ledger",
    "cost_code_dict": "import_cost_code_dict",
    "off_process_cost": "import_off_process_cost",
    "project_area": "import_project_area",
    "project_budget": "import_budget",
    "project_master": "import_project_master",
    "vendor_master": "import_vendor_master",
}


@dataclass(frozen=True)
class ImportSpec:
    import_type: str
    entity_type: str
    permission_action: str
    policy_required: bool = False


IMPORT_MANIFEST = {
    **{
        import_type: ImportSpec(import_type, "source_rows", ACTION_IMPORT_SOURCE_DATA)
        for import_type in SOURCE_IMPORT_TYPES
    },
    **{
        import_type: ImportSpec(
            import_type,
            entity_type,
            IMPORT_ACTIONS[import_type],
        )
        for import_type, entity_type in BUSINESS_IMPORT_ENTITY_TYPES.items()
    },
}
POLICY_REQUIRED_IMPORT_TYPES = tuple(
    import_type for import_type, spec in IMPORT_MANIFEST.items() if spec.policy_required
)


class ImportAuthorizationError(PermissionError):
    """Raised before a request is allowed to consume any upload bytes."""


class ImportConflictError(ValueError):
    """Raised for duplicate keys with different content or stale base revisions."""


@dataclass(frozen=True)
class ImportRequest:
    import_type: str
    filename: str
    org_id: str
    project_ids: tuple[str, ...] = ()
    actor_session_id: str = ""
    idempotency_key: str = ""
    base_revision: int = 0
    operation_id: str = ""
    diagnostics_id: str = ""
    import_mode: str = "incremental"
    form_key: str = ""
    snapshot_mode: str = ""
    identity_version: str = ""
    column_mapping: dict | None = None
    source_binding: dict | None = None
    scheduled_authorization: dict | None = None
    project_directory_review: dict | None = None


@dataclass
class ImportRun:
    run_id: str
    user_id: str
    request: ImportRequest
    parser_version: str
    status: str = "uploaded"
    file_hash: str = ""
    content_fingerprint: str = ""
    bytes_received: int = 0
    result: dict[str, Any] | None = None
    ramp_resolutions: list[dict[str, Any]] = field(default_factory=list)
    reconciliation_plan_hash: str = ""
    error: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    apply_claim_id: str = ""


class InMemoryImportRunStore:
    """Local contract store; migration 020 provides the durable production schema."""

    def __init__(self) -> None:
        self.runs: dict[str, ImportRun] = {}
        self._keys: dict[tuple[str, str, str, str], str] = {}

    def start(
        self,
        *,
        user_id: str,
        request: ImportRequest,
        file_hash: str,
        byte_count: int,
        content_fingerprint: str = "",
    ) -> ImportRun:
        key = (request.org_id, user_id, request.import_type, request.idempotency_key)
        existing_id = self._keys.get(key)
        if existing_id:
            existing = self.runs[existing_id]
            if existing.content_fingerprint != (content_fingerprint or file_hash):
                raise ImportConflictError(
                    "idempotency key was already used for different import content"
                )
            return existing
        run = ImportRun(
            run_id=uuid.uuid4().hex,
            user_id=user_id,
            request=request,
            parser_version=PARSER_VERSION,
            file_hash=file_hash,
            content_fingerprint=content_fingerprint or file_hash,
            bytes_received=byte_count,
            status="validating",
        )
        self.runs[run.run_id] = run
        self._keys[key] = run.run_id
        return run


class SecureImportService:
    def __init__(
        self,
        *,
        repository: Any,
        org_id: str,
        run_store: InMemoryImportRunStore | None = None,
        lifecycle_store: PostgresImportLifecycleStore | None = None,
        current_revision: Callable[[ImportRequest], Awaitable[int]] | None = None,
        max_bytes: int = MAX_IMPORT_FILE_BYTES,
        ramp_staging_contract: Mapping[str, Any] | None = None,
        scheduled_authorizer=None,
    ) -> None:
        self._repository = repository
        self._org_id = str(org_id).strip()
        self._runs = run_store or InMemoryImportRunStore()
        self._current_revision = current_revision
        self._max_bytes = int(max_bytes)
        self._lifecycle = ImportLifecycleStore()
        self._durable_lifecycle = lifecycle_store
        self._scheduled_authorizer = scheduled_authorizer
        self._ramp_staging_contract = dict(
            _phase3_ramp_staging_contract_from_environment()
            if ramp_staging_contract is None
            else ramp_staging_contract
        )
        self._pending: dict[
            str,
            tuple[
                ParsedImportFile,
                ImportRun,
                Callable[..., Awaitable[dict[str, Any]]],
                bytes,
            ],
        ] = {}

    def _parse_staged(self, request, staged):
        if (request.scheduled_authorization is not None
                and request.import_type in FLOW_SOURCE_IMPORTS
                and request.filename.casefold().endswith(".json")):
            from .file_imports import parse_flow_source_json

            with open(staged, "rb") as source:
                return parse_flow_source_json(source.read(), source_binding=request.source_binding)
        if request.import_type == "project_master" and request.filename.endswith(".json"):
            if (request.scheduled_authorization is None and request.project_directory_review is None) or request.source_binding is None:
                raise ImportAuthorizationError("project_json_requires_backend_capture")
            from .api_project_directory_publication import parse_project_directory_json
            with open(staged,"rb") as source:
                return parse_project_directory_json(source.read(),source_binding=request.source_binding)
        return parse_import_path(
            import_type=request.import_type, filename=request.filename, upload_path=staged,
            form_key=request.form_key, snapshot_mode=request.snapshot_mode,
            identity_version=request.identity_version, import_mode=request.import_mode,
            **({"column_mapping":request.column_mapping} if request.column_mapping is not None else {}))

    async def preview_async_stream(self, *, user: UserContext, request: ImportRequest, stream: AsyncIterable[bytes], apply: Callable[..., Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        await self.authorize(user=user, request=request)
        with tempfile.TemporaryDirectory(prefix="costflow_secure_import_") as tmp_dir:
            staged = os.path.join(tmp_dir, "upload" + os.path.splitext(request.filename)[1])
            file_hash, byte_count = await _stage_async_and_hash(stream, staged, max_bytes=self._max_bytes)
            _verify_source_binding_file_hash(request, file_hash)
            if self._durable_lifecycle is not None:
                return await self._preview_durable(
                    user=user,
                    request=request,
                    staged=staged,
                    file_hash=file_hash,
                    byte_count=byte_count,
                )
            run = None
            try:
                parsed = await asyncio.to_thread(self._parse_staged, request, staged)
                run = self._runs.start(
                    user_id=user.user_id,
                    request=request,
                    file_hash=file_hash,
                    byte_count=byte_count,
                    content_fingerprint=_parsed_fingerprint(parsed),
                )
                if run.status == "succeeded" and run.result is not None:
                    return dict(run.result)
                existing = self._pending.get(run.run_id)
                if existing is not None:
                    lifecycle = self._lifecycle.runs.get(run.run_id)
                    if lifecycle is not None and lifecycle.status == "awaiting_confirmation":
                        return {
                            "run_id": lifecycle.run_id,
                            "status": lifecycle.status,
                            "preview_token": lifecycle.preview_token,
                            "report": lifecycle.report,
                        }
                with open(staged, "rb") as source:
                    payload = source.read()
                report = await self._preview_report(
                    user=user, request=request,
                    parsed=parsed,
                    payload=payload,
                )
                run.reconciliation_plan_hash = _ramp_plan_hash_from_report(
                    request=request,
                    report=report,
                )
                lifecycle = self._lifecycle.preview(
                    payload=payload,
                    base_revision=request.base_revision,
                    report=report,
                )
                run.run_id = lifecycle.run_id
                run.status = "awaiting_confirmation"
                self._pending[lifecycle.run_id] = (
                    parsed,
                    run,
                    apply,
                    payload,
                )
                return {"run_id": lifecycle.run_id, "status": lifecycle.status, "preview_token": lifecycle.preview_token, "report": lifecycle.report}
            except Exception as exc:
                if run is not None:
                    run.status = "failed"
                    run.error = str(exc)
                raise

    async def resume_preview(
        self, *, user: UserContext, request: ImportRequest, allow_expired_apply: bool = False
    ) -> dict[str, Any]:
        """Recover an owned durable preview without reading its upload again."""
        if type(allow_expired_apply) is not bool or allow_expired_apply and (
                request.import_type not in {"vendor_master", "source_payment_lark", "source_speed_lark"}
                or request.scheduled_authorization is None):
            raise ImportAuthorizationError("scheduled expired apply recovery is required")
        await self.authorize(user=user, request=request)
        if self._durable_lifecycle is None:
            raise KeyError(request.idempotency_key)
        existing = await self._durable_lifecycle.find_idempotent_preview(
            org_id=request.org_id,
            user_id=user.user_id,
            import_type=request.import_type,
            idempotency_key=request.idempotency_key,
        )
        if existing is None:
            raise KeyError(request.idempotency_key)
        if (existing.get("preview_metadata") or {}).get("request",{}).get("project_directory_review") != request.project_directory_review:
            raise ImportConflictError("idempotency key was already used for different project review decisions")
        status = str(existing.get("status") or "")
        if status in {"validating", "failed", "cancelled", "succeeded"}:
            return {
                "run_id": str(existing["run_id"]),
                "status": status,
                "report": dict(existing.get("preview_report") or {}),
                "result": dict(existing.get("result") or {}),
                "error": str(existing.get("error") or ""),
            }
        if status != "awaiting_confirmation" and not (allow_expired_apply and status == "applying"):
            raise ImportConflictError(f"import preview cannot resume from {status}")
        if allow_expired_apply and _request_from_durable(existing) != request:
            raise ImportConflictError("owned preview request changed before recovery")
        replacement_token = secrets.token_urlsafe(24)
        resumed = await self._durable_lifecycle.resume_preview(
            org_id=request.org_id,
            user_id=user.user_id,
            import_type=request.import_type,
            idempotency_key=request.idempotency_key,
            replacement_token=replacement_token,
            **({"allow_expired_apply": True} if allow_expired_apply else {}),
        )
        if allow_expired_apply:
            if resumed.get("status") == "succeeded":
                return {"run_id": str(resumed["run_id"]), "status": "succeeded",
                        "result": dict(resumed.get("result") or {})}
            if not secrets.compare_digest(str(resumed.get("preview_token_hash") or ""),
                    self._durable_lifecycle._token_hash(replacement_token)):
                raise ImportConflictError("owned preview has an active apply lease or changed state")
        return {
            "run_id": str(resumed["run_id"]),
            "status": str(resumed["status"]),
            "preview_token": replacement_token,
            "report": dict(resumed.get("preview_report") or {}),
        }

    async def cancel_preview_identity(
        self, *, user: UserContext, request: ImportRequest
    ) -> dict[str, Any]:
        await self.authorize(user=user, request=request)
        if self._durable_lifecycle is None:
            raise KeyError(request.idempotency_key)
        return await self._durable_lifecycle.cancel_idempotent_preview(
            org_id=request.org_id,
            user_id=user.user_id,
            import_type=request.import_type,
            idempotency_key=request.idempotency_key,
        )

    async def confirm(
        self,
        *,
        run_id: str,
        token: str,
        base_revision: int,
        user: UserContext | None = None,
        org_id: str = "",
        apply: Callable[..., Awaitable[dict[str, Any]]] | None = None,
        ramp_resolutions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        resolutions = _validated_ramp_resolutions(ramp_resolutions)
        if resolutions:
            return await self._replace_ramp_resolution_preview(
                run_id=run_id,
                token=token,
                base_revision=base_revision,
                resolutions=resolutions,
                user=user,
                org_id=org_id,
            )
        if self._durable_lifecycle is not None:
            if user is None or apply is None or not org_id:
                raise RuntimeError("durable import confirmation requires owner and apply callback")
            owned = await self._durable_lifecycle.load(run_id, org_id=org_id, user_id=user.user_id)
            owned_request = _request_from_durable(owned)
            if owned_request.scheduled_authorization is not None:
                await self.authorize(user=user, request=owned_request)
            claimed = await self._durable_lifecycle.claim_confirmation(
                run_id=run_id,
                org_id=org_id,
                user_id=user.user_id,
                token=token,
                base_revision=base_revision,
            )
            if claimed["status"] == "succeeded" and claimed["result"] is not None:
                return dict(claimed["result"])
            claim_id = str(claimed.get("apply_claim_id") or "")
            if not claim_id:
                raise RuntimeError("durable import claim did not return a claim id")
            try:
                request = _request_from_durable(claimed)
                preview_report = dict(
                    claimed.get("preview_report") or {}
                )
                parsed = ParsedImportFile(
                    **dict(claimed["parsed_state"] or {})
                )
                _verify_durable_preview_binding(claimed, parsed=parsed)
                _require_confirmable_ramp_preview(
                    request=request,
                    report=preview_report,
                )
                _require_phase3_ramp_staging_preview(
                    request=request,
                    report=preview_report,
                    contract=self._ramp_staging_contract,
                )
                run = ImportRun(
                    run_id=str(claimed["run_id"]),
                    user_id=str(claimed["user_id"]),
                    request=request,
                    parser_version=str(claimed["parser_version"]),
                    status="applying",
                    file_hash=str(claimed["file_hash"]),
                    bytes_received=int(claimed["file_bytes"]),
                    ramp_resolutions=_ramp_resolutions_from_durable(
                        claimed
                    ),
                    reconciliation_plan_hash=_ramp_plan_hash_from_report(
                        request=request,
                        report=preview_report,
                    ),
                    created_at=str(claimed.get("created_at") or ""),
                    apply_claim_id=claim_id,
                )
                result = await _invoke_apply_with_lease(
                    store=self._durable_lifecycle,
                    run_id=run_id,
                    org_id=org_id,
                    user_id=user.user_id,
                    claim_id=claim_id,
                    apply=apply,
                    parsed=parsed,
                    run=run,
                    idempotency_key=request.idempotency_key,
                )
                result = _attach_phase3_ramp_staging_binding(
                    request=request,
                    report=preview_report,
                    result=result,
                    contract=self._ramp_staging_contract,
                )
            except Exception as exc:
                await self._durable_lifecycle.mark_failed(
                    run_id=run_id,
                    org_id=org_id,
                    user_id=user.user_id,
                    claim_id=claim_id,
                    error=sanitize_exception_message(exc),
                )
                raise
            persisted = await self._durable_lifecycle.mark_succeeded(
                run_id=run_id,
                org_id=org_id,
                user_id=user.user_id,
                claim_id=claim_id,
                result=dict(result),
            )
            return dict(persisted["result"] or {})

        parsed, run, apply, _payload = self._pending[run_id]
        lifecycle = self._lifecycle.runs[run_id]
        if lifecycle.status == "succeeded" and lifecycle.result is not None:
            return dict(lifecycle.result)
        if lifecycle.status == "cancelled":
            raise RuntimeError("import was cancelled before apply")
        if lifecycle.preview_token != token or lifecycle.base_revision != base_revision:
            raise RuntimeError("preview confirmation token is invalid")
        _require_confirmable_ramp_preview(
            request=run.request,
            report=dict(lifecycle.report or {}),
        )
        _require_phase3_ramp_staging_preview(
            request=run.request,
            report=dict(lifecycle.report or {}),
            contract=self._ramp_staging_contract,
        )
        lifecycle.status = "applying"
        try:
            result = await _invoke_apply(apply, parsed, run, run.request.idempotency_key)
            result = _attach_phase3_ramp_staging_binding(
                request=run.request,
                report=dict(lifecycle.report or {}),
                result=result,
                contract=self._ramp_staging_contract,
            )
            lifecycle.result = dict(result)
            lifecycle.status = "succeeded"
            run.status = "succeeded"
            run.result = dict(result)
            return dict(result)
        except Exception as exc:
            lifecycle.status = "failed"
            lifecycle.error = str(exc)
            run.status = "failed"
            run.error = str(exc)
            raise

    async def _replace_ramp_resolution_preview(
        self,
        *,
        run_id: str,
        token: str,
        base_revision: int,
        resolutions: list[dict[str, Any]],
        user: UserContext | None,
        org_id: str,
    ) -> dict[str, Any]:
        """Resolve ambiguity read-only and require a fresh explicit confirm."""

        replacement_token = secrets.token_urlsafe(24)
        if self._durable_lifecycle is not None:
            if user is None or not org_id:
                raise RuntimeError(
                    "durable Ramp preview resolution requires an owner"
                )
            current = await self._durable_lifecycle.load(
                run_id,
                org_id=org_id,
                user_id=user.user_id,
            )
            if (
                str(current.get("status") or "")
                != "awaiting_confirmation"
            ):
                raise RuntimeError(
                    "only an awaiting import preview can be replaced"
                )
            if int(current.get("base_revision") or 0) != int(
                base_revision
            ):
                raise RuntimeError("base revision is stale")
            expected_token_hash = str(
                current.get("preview_token_hash") or ""
            )
            actual_token_hash = hashlib.sha256(
                str(token or "").encode("utf-8")
            ).hexdigest()
            if (
                not expected_token_hash
                or not secrets.compare_digest(
                    expected_token_hash,
                    actual_token_hash,
                )
            ):
                raise RuntimeError(
                    "preview confirmation token is invalid"
                )
            request = _request_from_durable(current)
            if request.identity_version != "ramp.identity.v2":
                raise ImportConflictError(
                    "Ramp resolutions are only valid for a Ramp identity.v2 preview"
                )
            parsed = ParsedImportFile(
                **dict(current.get("parsed_state") or {})
            )
            _verify_durable_preview_binding(current, parsed=parsed)
            report = await self._preview_report(
                user=user, request=request,
                parsed=parsed,
                payload=bytes(current.get("upload_payload") or b""),
                ramp_resolutions=resolutions,
            )
            _require_confirmable_ramp_preview(
                request=request,
                report=report,
            )
            _require_phase3_ramp_staging_preview(
                request=request,
                report=report,
                contract=self._ramp_staging_contract,
            )
            plan_hash = _ramp_plan_hash_from_report(
                request=request,
                report=report,
            )
            metadata = dict(current.get("preview_metadata") or {})
            metadata["ramp_resolutions"] = resolutions
            metadata["reconciliation_plan_hash"] = plan_hash
            replaced = await self._durable_lifecycle.replace_preview(
                run_id=run_id,
                org_id=org_id,
                user_id=user.user_id,
                token=token,
                base_revision=base_revision,
                replacement_token=replacement_token,
                preview_report=report,
                preview_metadata=metadata,
            )
            return {
                "run_id": str(replaced["run_id"]),
                "status": str(replaced["status"]),
                "preview_token": replacement_token,
                "report": dict(replaced.get("preview_report") or {}),
            }

        parsed, run, _apply, payload = self._pending[run_id]
        lifecycle = self._lifecycle.runs[run_id]
        if lifecycle.status != "awaiting_confirmation":
            raise RuntimeError(
                "only an awaiting import preview can be replaced"
            )
        if (
            lifecycle.preview_token != token
            or lifecycle.base_revision != base_revision
        ):
            raise RuntimeError("preview confirmation token is invalid")
        if run.request.identity_version != "ramp.identity.v2":
            raise ImportConflictError(
                "Ramp resolutions are only valid for a Ramp identity.v2 preview"
            )
        report = await self._preview_report(
            user=user, request=run.request,
            parsed=parsed,
            payload=payload,
            ramp_resolutions=resolutions,
        )
        _require_confirmable_ramp_preview(
            request=run.request,
            report=report,
        )
        _require_phase3_ramp_staging_preview(
            request=run.request,
            report=report,
            contract=self._ramp_staging_contract,
        )
        run.ramp_resolutions = resolutions
        run.reconciliation_plan_hash = _ramp_plan_hash_from_report(
            request=run.request,
            report=report,
        )
        lifecycle.preview_token = replacement_token
        lifecycle.report = report
        return {
            "run_id": lifecycle.run_id,
            "status": lifecycle.status,
            "preview_token": replacement_token,
            "report": dict(report),
        }

    async def cancel(
        self,
        run_id: str,
        *,
        user: UserContext | None = None,
        org_id: str = "",
    ) -> dict[str, Any]:
        if self._durable_lifecycle is not None:
            if user is None or not org_id:
                raise RuntimeError("durable import cancellation requires owner")
            return await self._durable_lifecycle.cancel(
                run_id,
                org_id=org_id,
                user_id=user.user_id,
            )
        self._lifecycle.cancel(run_id)
        run = self._lifecycle.runs[run_id]
        return {"run_id": run_id, "status": run.status}

    async def authorize(self, *, user: UserContext, request: ImportRequest) -> None:
        if request.source_binding is not None:
            if request.import_type in FLOW_SOURCE_IMPORTS:
                from costflow.integrations.lark_api_registry import registered_sources

                from .api_source_staging import digest
                from .models import SourceCaptureBinding

                binding = request.source_binding
                source_id = FLOW_SOURCE_IMPORTS[request.import_type]
                expected = {"payment"} if source_id == "payment" else {"speed_1", "speed_2", "speed_3"}
                registrations = sorted((item for item in registered_sources() if item.source_id in expected),
                                       key=lambda item: item.source_id)
                registration_hash = digest([{"source_id": item.source_id,
                    "registered_sheet_id": item.sheet_id, "registration_hash": item.registration_hash}
                    for item in registrations])
                origin = request.scheduled_authorization
                if (not isinstance(binding, dict) or set(binding) != {"source_id", "registration_hash",
                        "file_hash", "capture_session_id", "capture"}
                        or {item.source_id for item in registrations} != expected
                        or request.actor_session_id != "" or not isinstance(origin, dict)
                        or not request.filename.casefold().endswith(".json")
                        or binding["source_id"] != source_id
                        or binding["registration_hash"] != registration_hash
                        or binding["capture_session_id"] != "api-source:" + str(origin.get("run_id", ""))
                        or not isinstance(binding["file_hash"], str) or len(binding["file_hash"]) != 64
                        or any(character not in "0123456789abcdef" for character in binding["file_hash"])):
                    raise ValueError("import_source_binding_invalid")
                if not isinstance(binding["capture"], dict):
                    raise ValueError("import_source_binding_invalid")
                SourceCaptureBinding(**binding["capture"])
            else:
                from costflow.integrations.lark_api_registry import _identifier, registered_sources

                binding = request.source_binding
                keys = {"source_id", "registered_sheet_id", "worksheet_title", "registration_hash", "file_hash",
                        "provider_namespace"}
                if (not isinstance(binding, dict) or set(binding) != keys
                        or request.import_type not in {"project_master", "vendor_master"}
                        or binding["source_id"] != request.import_type
                        or not isinstance(binding["worksheet_title"], str)
                        or not binding["worksheet_title"].strip() or len(binding["worksheet_title"]) > 128
                        or any(not isinstance(binding[key], str) or len(binding[key]) != 64
                               or any(c not in "0123456789abcdef" for c in binding[key])
                               for key in ("registration_hash", "file_hash"))):
                    raise ValueError("import_source_binding_invalid")
                registration = next((row for row in registered_sources()
                                     if row.source_id == request.import_type), None)
                if (registration is None or binding["registered_sheet_id"] != registration.sheet_id
                        or binding["registration_hash"] != registration.registration_hash
                        or not isinstance(binding["provider_namespace"], list)
                        or len(binding["provider_namespace"]) != 4
                        or binding["provider_namespace"][:2] != [registration.tenant, "international"]
                        or binding["provider_namespace"][3] != registration.sheet_id):
                    raise ValueError("import_source_binding_changed")
                for part in binding["provider_namespace"]:
                    _identifier(part)
        if request.column_mapping is not None:
            from costflow.services.supplier_import_mapping import validate_supplier_mapping

            if request.import_type != "vendor_master":
                raise ValueError("column_mapping_only_supported_for_suppliers")
            validate_supplier_mapping(request.column_mapping)
        validate_source_import_contract(
            import_type=request.import_type,
            import_mode=request.import_mode,
            form_key=request.form_key,
            snapshot_mode=request.snapshot_mode,
            identity_version=request.identity_version,
        )
        scheduled = request.scheduled_authorization is not None
        if scheduled:
            if (not callable(self._scheduled_authorizer) or self._durable_lifecycle is None
                    or request.actor_session_id != "" or user.org_id != self._org_id
                    or not request.source_binding or request.import_type not in {
                        "project_master", "vendor_master", *FLOW_SOURCE_IMPORTS}
                    or not isinstance(request.scheduled_authorization, dict)
                    or request.scheduled_authorization.get("protocol") != "source-config-import-v1"
                    or request.project_ids or request.import_mode != "incremental"
                    or not _scheduled_preview_identity(asdict(request), user_id=user.user_id,
                        import_type=request.import_type, org_id=self._org_id,
                        idempotency_key=request.idempotency_key)):
                raise ImportAuthorizationError("scheduled_import_authorization_required")
        elif not str(user.user_id or "").strip() or not str(request.actor_session_id or "").strip():
            raise ImportAuthorizationError("actor and actor_session_id are required before upload")
        if not self._org_id or request.org_id != self._org_id:
            raise ImportAuthorizationError("import org is not authorized")
        spec = IMPORT_MANIFEST.get(request.import_type)
        if spec is None or not request.idempotency_key:
            raise ImportAuthorizationError(
                "import_type and idempotency_key are required before upload"
            )
        if request.project_ids and user.role not in {"admin", "super_admin"}:
            if not set(request.project_ids).issubset(set(user.project_ids)):
                raise ImportAuthorizationError("import project scope is not authorized")
        decision = await check_business_permission(
            self._repository,
            user,
            action=spec.permission_action,
            project_ids=list(request.project_ids),
        )
        if not decision.allowed:
            raise ImportAuthorizationError(decision.reason)
        if request.project_directory_review is not None:
            from .api_project_directory_publication import ApiProjectDirectoryPublication
            await ApiProjectDirectoryPublication(self._repository).validate_review_origin(user=user,request=request)
        if scheduled:
            await self._scheduled_authorizer(
                FLOW_SOURCE_IMPORTS.get(request.import_type, request.import_type), user=user, request=request)
        has_existing_run = await self._has_existing_run(
            user_id=user.user_id, request=request
        )
        if self._current_revision is not None and not has_existing_run:
            revision = await self._current_revision(request)
            if request.base_revision != revision:
                raise ImportConflictError(
                    f"base_revision {request.base_revision} is stale; current revision is {revision}"
                )

    async def _has_existing_run(self, *, user_id: str, request: ImportRequest) -> bool:
        if self._durable_lifecycle is not None:
            existing = await self._durable_lifecycle.find_idempotent_preview(
                org_id=request.org_id,
                user_id=user_id,
                import_type=request.import_type,
                idempotency_key=request.idempotency_key,
            )
            return existing is not None
        key = (request.org_id, user_id, request.import_type, request.idempotency_key)
        return key in self._runs._keys

    async def _preview_durable(
        self,
        *,
        user: UserContext,
        request: ImportRequest,
        staged: str,
        file_hash: str,
        byte_count: int,
    ) -> dict[str, Any]:
        with open(staged, "rb") as source:
            payload = source.read()
        request_metadata = asdict(request)
        # Keep existing human preview metadata unchanged when these optional fields are absent.
        for key in ("source_binding", "scheduled_authorization", "project_directory_review"):
            if request_metadata[key] is None:
                request_metadata.pop(key)
        try:
            reserved = await self._durable_lifecycle.reserve_preview(
                org_id=request.org_id,
                user_id=user.user_id,
                actor_session_id=request.actor_session_id,
                import_type=request.import_type,
                project_ids=request.project_ids,
                idempotency_key=request.idempotency_key,
                base_revision=request.base_revision,
                file_hash=file_hash,
                file_bytes=byte_count,
                request_metadata=request_metadata,
            )
        except RuntimeError as exc:
            if str(exc) == "idempotency key was already used for different preview input":
                raise ImportConflictError(str(exc)) from exc
            raise
        if not reserved.pop("_created", False):
            if (reserved.get("preview_metadata") or {}).get("request",{}).get("project_directory_review") != request.project_directory_review:
                raise ImportConflictError("idempotency key was already used for different project review decisions")
            status = str(reserved.get("status") or "")
            if status == "succeeded" and reserved["result"] is not None:
                return {"run_id": reserved["run_id"], "status": status, **dict(reserved["result"])}
            return {
                "run_id": str(reserved["run_id"]),
                "status": status,
                "report": dict(reserved.get("preview_report") or {}),
                "error": str(reserved.get("error") or ""),
            }
        try:
            parsed = await asyncio.to_thread(self._parse_staged, request, staged)
            report = await self._preview_report(
                user=user, request=request,
                parsed=parsed,
                payload=payload,
            )
            _ramp_plan_hash_from_report(request=request, report=report)
            if request.project_directory_review is not None:
                from .api_project_directory_publication import ApiProjectDirectoryPublication
                policy=ApiProjectDirectoryPublication(self._repository)
                async with self._repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("select project_id,project_name,project_number,raw_json,revision,is_deleted "
                                          "from cloud_project_master where org_id=%s",(user.org_id,))
                        masters={row["project_id"]:row for row in await cur.fetchall()}
                        head=await policy.current_head(cur,user)
                        accepted,_,pending=await policy._directory_selection(cur,user=user,
                            payload={"source_version":request.project_directory_review["source_version"]},
                            rows=policy.candidate_rows(parsed),masters=masters,head=head,
                            plan={"source_version":request.project_directory_review["source_version"],
                                  "entries":request.project_directory_review["entries"]})
                from .api_source_staging import digest
                selected={digest(row["identity"]) for row in accepted}
                if not {digest(row["identity"]) for row in request.project_directory_review["entries"]} <= selected:
                    raise ValueError("api_project_directory_review_unit_unresolved")
                report["project_directory_review"]={"origin_run_id":request.project_directory_review["origin_run_id"],
                    "captured_count":len(parsed.rows),"applied_count":len(accepted),"pending_count":len(pending),
                    "pending_review":pending}
            preview_token = secrets.token_urlsafe(24)
            persisted = await self._durable_lifecycle.complete_reserved_preview(
                run_id=str(reserved["run_id"]),
                org_id=request.org_id,
                user_id=user.user_id,
                preview_token=preview_token,
                parser_version=PARSER_VERSION,
                preview_report=report,
                preview_metadata={
                    "request": request_metadata,
                    "parsed_fingerprint": _parsed_fingerprint(parsed),
                },
                upload_payload=payload,
                parsed_state=_parsed_state(parsed),
            )
        except Exception as exc:
            await self._durable_lifecycle.fail_reserved_preview(
                run_id=str(reserved["run_id"]),
                org_id=request.org_id,
                user_id=user.user_id,
                error=sanitize_exception_message(exc),
            )
            raise
        if str(persisted.get("status") or "") == "cancelled":
            return {
                "run_id": str(persisted["run_id"]),
                "status": "cancelled",
                "report": {},
            }
        return {
            "run_id": persisted["run_id"],
            "status": persisted["status"],
            "preview_token": preview_token,
            "report": dict(persisted["preview_report"] or {}),
        }

    async def _preview_report(
        self,
        *,
        request: ImportRequest,
        parsed: ParsedImportFile,
        payload: bytes,
        ramp_resolutions: list[dict[str, Any]] | None = None,
        user: UserContext | None = None,
    ) -> dict[str, Any]:
        if request.import_type == "vendor_master":
            validator = getattr(self._repository, "validate_supplier_import", None)
            if callable(validator):
                if request.source_binding is not None:
                    await validator(parsed.rows, trusted_master_source=True)
                else:
                    await validator(parsed.rows)
        suffix = os.path.splitext(request.filename)[1].casefold()
        if suffix in {".xlsx", ".xlsm", ".zip"}:
            report = await asyncio.to_thread(inspect_archive, payload)
        else:
            report = {
                "sha256": hashlib.sha256(payload).hexdigest(),
                "expanded_bytes": len(payload),
                "sheets": 0,
                "columns": len(parsed.source_columns),
            }
        if parsed.source_delta is not None:
            wire = json.loads(payload)
            if isinstance(wire, dict) and wire.get("encoding") == "source.delta.gzip.v1":
                from costflow.services.source_delta_wire import decode_source_delta
                report["expanded_bytes"] = len(decode_source_delta(wire["payload"]))
        report.update(
            {
                "rows": len(parsed.rows),
                "rows_skipped": int(parsed.rows_skipped),
                "source_columns": list(parsed.source_columns),
                "matched_columns": dict(parsed.matched_columns),
                "warnings": list(parsed.warnings),
                "import_mode": request.import_mode,
            }
        )
        if request.column_mapping is not None:
            report["column_mapping"] = request.column_mapping
        if request.form_key:
            report["form_key"] = request.form_key
            report["snapshot_mode"] = request.snapshot_mode
            report["identity_version"] = request.identity_version
        if request.import_type in FLOW_SOURCE_IMPORTS and request.scheduled_authorization is not None:
            from .models import SourceDeltaCommitRequest

            state = getattr(parsed, "source_delta", None)
            binding = request.source_binding
            if (not isinstance(user, UserContext) or not isinstance(state, dict)
                    or not isinstance(binding, dict)):
                raise ImportAuthorizationError("scheduled_flow_preview_identity_required")
            body = SourceDeltaCommitRequest(**{**state, "rows": parsed.rows, "preview_only": True})
            expected_source_key = "payment_lark" if FLOW_SOURCE_IMPORTS[request.import_type] == "payment" else "speed_lark"
            if (body.source_key != expected_source_key or parsed.source_key != expected_source_key
                    or parsed.import_type != request.import_type or parsed.source_kind != "source_rows"
                    or parsed.rows_skipped != 0
                    or body.base_revision != request.base_revision or body.import_mode != "incremental"
                    or body.actor_session_id != binding["capture_session_id"]
                    or body.capture is None or body.capture.model_dump() != binding["capture"]
                    or body.lark_import_intent is not None):
                raise ImportConflictError("scheduled_flow_preview_binding_changed")
            preview = await self._repository.preview_source_delta(body, user=user, api_complete_source=True)
            if (preview.source_key != body.source_key or preview.base_revision != body.base_revision
                    or preview.status != "awaiting_confirmation"
                    or body.preview_hash != preview.preview_hash
                    or len(preview.preview_hash) != 64
                    or any(character not in "0123456789abcdef" for character in preview.preview_hash)):
                raise ImportConflictError("scheduled_flow_preview_binding_changed")
            report["source_inventory_rows"] = len(body.inventory.items)
            report["delta_upload_rows"] = len(parsed.rows)
            report["source_change_counts"] = dict(preview.counts)
            report["source_conflicts"] = list(preview.source_conflicts)
            report["preview_hash"] = preview.preview_hash
            if preview.source_conflicts:
                raise ImportConflictError("scheduled_flow_source_conflict")
            return report
        if parsed.source_kind == "source_rows" and parsed.source_key:
            if parsed.identity_version == "ramp.identity.v2":
                preview_arguments: dict[str, Any] = {
                    "source_key": parsed.source_key,
                    "incoming_rows": tuple(
                        dict(row) for row in parsed.rows
                    ),
                    "import_mode": request.import_mode,
                    "form_key": request.form_key,
                    "ramp_resolutions": tuple(
                        dict(item)
                        for item in list(ramp_resolutions or ())
                    ),
                }
                if self._ramp_staging_contract:
                    preview_arguments.update(
                        {
                            "file_sha256": hashlib.sha256(
                                payload
                            ).hexdigest(),
                            "staging_contract": dict(
                                self._ramp_staging_contract
                            ),
                        }
                    )
                reconciliation = await self._repository.preview_source_import(
                    **preview_arguments,
                )
            else:
                reconciliation = await self._repository.preview_source_import(
                    source_key=parsed.source_key,
                    incoming_record_keys=tuple(
                        str(row.get("record_key") or "") for row in parsed.rows
                    ),
                    import_mode=request.import_mode,
                )
            report["identity_reconciliation"] = reconciliation
            if parsed.identity_version == "ramp.identity.v2":
                counts = reconciliation.get("counts")
                counts = counts if isinstance(counts, dict) else {}
                report.update(
                    {
                        "file_sha256": report["sha256"],
                        "form_key": request.form_key,
                        "input_row_count": int(
                            reconciliation.get("input_row_count")
                            or len(parsed.rows)
                        ),
                        "exact_existing_count": int(
                            reconciliation.get("exact_existing_count")
                            or counts.get("exact_existing")
                            or 0
                        ),
                        "new_count": int(
                            reconciliation.get("new_count")
                            or counts.get("new")
                            or 0
                        ),
                        "amount_only_change_count": int(
                            reconciliation.get("amount_only_change_count")
                            or counts.get("amount_only_change")
                            or 0
                        ),
                        "retire_count": int(
                            reconciliation.get("retire_count")
                            or counts.get("retire")
                            or 0
                        ),
                        "reactivate_count": int(
                            reconciliation.get("reactivate_count")
                            or counts.get("reactivate")
                            or 0
                        ),
                        "duplicate_multiset": list(
                            reconciliation.get("duplicate_multiset") or []
                        ),
                        "ambiguous_matches": list(
                            reconciliation.get("ambiguous_matches") or []
                        ),
                        "manual_overlay_impacts": list(
                            reconciliation.get("manual_overlay_impacts") or []
                        ),
                        "raw_multiset_hash": str(
                            reconciliation.get("raw_multiset_hash") or ""
                        ),
                        "canonical_multiset_hash": str(
                            reconciliation.get("canonical_multiset_hash") or ""
                        ),
                        "current_collection_revision": int(
                            reconciliation.get("current_collection_revision") or 0
                        ),
                        "confirm_allowed": (
                            reconciliation.get("confirm_allowed") is True
                        ),
                    }
                )
                staging_binding = dict(
                    reconciliation.get("phase3_staging_binding") or {}
                )
                if staging_binding:
                    report["phase3_staging_binding"] = staging_binding
        return report

    async def process(
        self,
        *,
        user: UserContext,
        request: ImportRequest,
        stream: BinaryIO,
        apply: Callable[[ParsedImportFile, ImportRun, str], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        if request.scheduled_authorization is not None:
            raise ImportAuthorizationError("scheduled_import_requires_durable_preview")
        await self.authorize(user=user, request=request)
        with tempfile.TemporaryDirectory(prefix="costflow_secure_import_") as tmp_dir:
            staged = os.path.join(tmp_dir, "upload" + os.path.splitext(request.filename)[1])
            file_hash, byte_count = _stage_and_hash(stream, staged, max_bytes=self._max_bytes)
            run = self._runs.start(
                user_id=user.user_id, request=request, file_hash=file_hash, byte_count=byte_count
            )
            if run.status == "succeeded" and run.result is not None:
                return dict(run.result)
            try:
                parsed = await asyncio.to_thread(
                    parse_import_path,
                    import_type=request.import_type,
                    filename=request.filename,
                    upload_path=staged,
                    form_key=request.form_key,
                    snapshot_mode=request.snapshot_mode,
                    identity_version=request.identity_version,
                    import_mode=request.import_mode,
                    **({"column_mapping": request.column_mapping} if request.column_mapping is not None else {}),
                )
                run.status = "awaiting_confirmation"
                result = await _invoke_apply(apply, parsed, run, request.idempotency_key)
                run.status = "succeeded"
                run.result = dict(result)
                return dict(result)
            except Exception as exc:
                run.status = "failed"
                run.error = str(exc)
                raise

    async def process_bytes(
        self,
        *,
        user: UserContext,
        request: ImportRequest,
        data: bytes,
        apply: Callable[[ParsedImportFile, ImportRun, str], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        return await self.process(user=user, request=request, stream=BytesIO(data), apply=apply)

    async def process_async_stream(
        self,
        *,
        user: UserContext,
        request: ImportRequest,
        stream: AsyncIterable[bytes],
        apply: Callable[[ParsedImportFile, ImportRun, str], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        if request.scheduled_authorization is not None:
            raise ImportAuthorizationError("scheduled_import_requires_durable_preview")
        await self.authorize(user=user, request=request)
        with tempfile.TemporaryDirectory(prefix="costflow_secure_import_") as tmp_dir:
            staged = os.path.join(tmp_dir, "upload" + os.path.splitext(request.filename)[1])
            file_hash, byte_count = await _stage_async_and_hash(
                stream, staged, max_bytes=self._max_bytes
            )
            run = self._runs.start(
                user_id=user.user_id, request=request, file_hash=file_hash, byte_count=byte_count
            )
            if run.status == "succeeded" and run.result is not None:
                return dict(run.result)
            try:
                parsed = await asyncio.to_thread(
                    parse_import_path,
                    import_type=request.import_type,
                    filename=request.filename,
                    upload_path=staged,
                    form_key=request.form_key,
                    snapshot_mode=request.snapshot_mode,
                    identity_version=request.identity_version,
                    import_mode=request.import_mode,
                    **({"column_mapping": request.column_mapping} if request.column_mapping is not None else {}),
                )
                run.status = "awaiting_confirmation"
                result = await _invoke_apply(apply, parsed, run, request.idempotency_key)
                run.status = "succeeded"
                run.result = dict(result)
                return dict(result)
            except Exception as exc:
                run.status = "failed"
                run.error = str(exc)
                raise


def _ramp_plan_hash_from_report(
    *,
    request: ImportRequest,
    report: dict[str, Any],
) -> str:
    if request.identity_version != "ramp.identity.v2":
        return ""
    reconciliation = report.get("identity_reconciliation")
    reconciliation = (
        reconciliation if isinstance(reconciliation, dict) else {}
    )
    plan_hash = str(
        reconciliation.get("reconciliation_plan_hash") or ""
    ).strip().lower()
    if (
        len(plan_hash) != 64
        or any(character not in "0123456789abcdef" for character in plan_hash)
        or int(reconciliation.get("source_revision") or 0)
        != int(request.base_revision)
    ):
        raise ImportConflictError(
            "Ramp preview reconciliation binding is missing or stale"
        )
    return plan_hash


def _require_confirmable_ramp_preview(
    *,
    request: ImportRequest,
    report: dict[str, Any],
) -> None:
    if request.identity_version != "ramp.identity.v2":
        return
    reconciliation = report.get("identity_reconciliation")
    reconciliation = (
        reconciliation if isinstance(reconciliation, dict) else {}
    )
    if (
        reconciliation.get("confirm_allowed") is not True
        or list(reconciliation.get("ambiguous_matches") or ())
    ):
        raise ImportConflictError(
            "Ramp ambiguity resolution requires a new confirmable preview"
        )
    _ramp_plan_hash_from_report(request=request, report=report)


def _ramp_resolutions_from_durable(
    row: dict[str, Any],
) -> list[dict[str, Any]]:
    metadata = dict(row.get("preview_metadata") or {})
    return _validated_ramp_resolutions(
        metadata.get("ramp_resolutions")
    )


def _phase3_ramp_staging_contract_from_environment() -> dict[str, str]:
    contract_id = os.environ.get(
        "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT",
        "",
    ).strip()
    if not contract_id:
        return {}
    if contract_id != PHASE3_RAMP_STAGING_CONTRACT_ID:
        raise RuntimeError("phase3_ramp_staging_contract_identity_mismatch")
    legacy_snapshot_sha256 = os.environ.get(
        "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256",
        "",
    ).strip().lower()
    if (
        len(legacy_snapshot_sha256) != 64
        or any(
            character not in "0123456789abcdef"
            for character in legacy_snapshot_sha256
        )
    ):
        raise RuntimeError("phase3_ramp_legacy_snapshot_hash_invalid")
    return {
        "contract_id": contract_id,
        "legacy_snapshot_sha256": legacy_snapshot_sha256,
    }


def _require_phase3_ramp_staging_preview(
    *,
    request: ImportRequest,
    report: dict[str, Any],
    contract: Mapping[str, Any],
) -> None:
    if not contract or request.identity_version != "ramp.identity.v2":
        return
    reconciliation = report.get("identity_reconciliation")
    reconciliation = (
        reconciliation if isinstance(reconciliation, dict) else {}
    )
    top_level = report.get("phase3_staging_binding")
    nested = reconciliation.get("phase3_staging_binding")
    if not isinstance(top_level, dict) or not isinstance(nested, dict):
        raise RuntimeError("phase3_ramp_staging_binding_missing")
    if top_level != nested:
        raise RuntimeError("phase3_ramp_staging_binding_mismatch")
    validated = validate_phase3_ramp_staging_binding(
        contract=contract,
        binding=top_level,
    )
    if (
        str(report.get("file_sha256") or "").strip().lower()
        != str(validated.get("file_sha256") or "").strip().lower()
    ):
        raise RuntimeError("phase3_ramp_staging_file_binding_mismatch")


def _attach_phase3_ramp_staging_binding(
    *,
    request: ImportRequest,
    report: dict[str, Any],
    result: dict[str, Any],
    contract: Mapping[str, Any],
) -> dict[str, Any]:
    if not contract or request.identity_version != "ramp.identity.v2":
        return dict(result)
    _require_phase3_ramp_staging_preview(
        request=request,
        report=report,
        contract=contract,
    )
    binding = dict(report["phase3_staging_binding"])
    attached = dict(result)
    attached["phase3_staging_binding"] = binding
    reconciliation = attached.get("ramp_reconciliation")
    if isinstance(reconciliation, dict):
        attached["ramp_reconciliation"] = {
            **reconciliation,
            "phase3_staging_binding": binding,
        }
    return attached


def _verify_source_binding_file_hash(request: ImportRequest, file_hash: str) -> None:
    if (request.source_binding is not None
            and not secrets.compare_digest(request.source_binding["file_hash"], file_hash)):
        raise ValueError("import_source_file_hash_mismatch")


def _request_from_durable(row: dict[str, Any]) -> ImportRequest:
    metadata = dict(row.get("preview_metadata") or {})
    request_state = dict(metadata.get("request") or {})
    request_state["project_ids"] = tuple(request_state.get("project_ids") or ())
    return ImportRequest(**request_state)


def _parsed_state(parsed: ParsedImportFile) -> dict:
    state = asdict(parsed)
    if state.get("source_delta") is None:
        state.pop("source_delta", None)
    return state


def _parsed_fingerprint(parsed: ParsedImportFile) -> str:
    state = _parsed_state(parsed)
    for row in state.get("rows", []):
        if isinstance(row, dict):
            for key in ("source_artifact_path", "imported_at", "updated_at"):
                row.pop(key, None)
    canonical = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _verify_durable_preview_binding(
    row: dict[str, Any],
    *,
    parsed: ParsedImportFile,
) -> None:
    """Recompute immutable upload and parser bindings before any apply write."""

    payload = bytes(row.get("upload_payload") or b"")
    expected_file_hash = str(row.get("file_hash") or "").strip().lower()
    actual_file_hash = hashlib.sha256(payload).hexdigest()
    if (
        len(expected_file_hash) != 64
        or not secrets.compare_digest(expected_file_hash, actual_file_hash)
    ):
        raise RuntimeError("durable_import_payload_hash_mismatch")
    if len(payload) != int(row.get("file_bytes") or 0):
        raise RuntimeError("durable_import_payload_size_mismatch")
    metadata = dict(row.get("preview_metadata") or {})
    expected_parsed_fingerprint = str(
        metadata.get("parsed_fingerprint") or ""
    ).strip().lower()
    actual_parsed_fingerprint = _parsed_fingerprint(parsed)
    if (
        len(expected_parsed_fingerprint) != 64
        or not secrets.compare_digest(
            expected_parsed_fingerprint,
            actual_parsed_fingerprint,
        )
    ):
        raise RuntimeError("durable_import_parsed_fingerprint_mismatch")


def _stage_and_hash(
    stream: BinaryIO, path: str, *, max_bytes: int = MAX_IMPORT_FILE_BYTES
) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with open(path, "wb") as target:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("uploaded import file exceeds 50 MB")
            digest.update(chunk)
            target.write(chunk)
    return digest.hexdigest(), total


async def _stage_async_and_hash(
    stream: AsyncIterable[bytes], path: str, *, max_bytes: int = MAX_IMPORT_FILE_BYTES
) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with open(path, "wb") as target:
        async for chunk in stream:
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("uploaded import file exceeds 50 MB")
            digest.update(chunk)
            target.write(chunk)
    return digest.hexdigest(), total


def _validated_ramp_resolutions(
    value: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 1000:
        raise ImportConflictError("Ramp resolution payload is invalid")
    allowed = {
        "ambiguity_id",
        "pairs",
        "as_new_incoming_indexes",
        "retire_existing_record_keys",
    }
    normalized: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict) or set(item) - allowed:
            raise ImportConflictError("Ramp resolution payload is invalid")
        ambiguity_id = str(item.get("ambiguity_id") or "").strip().lower()
        pairs = item.get("pairs") or []
        as_new = item.get("as_new_incoming_indexes") or []
        retire = item.get("retire_existing_record_keys") or []
        if (
            len(ambiguity_id) != 64
            or any(character not in "0123456789abcdef" for character in ambiguity_id)
            or not isinstance(pairs, list)
            or not isinstance(as_new, list)
            or not isinstance(retire, list)
        ):
            raise ImportConflictError("Ramp resolution payload is invalid")
        normalized_pairs: list[dict[str, Any]] = []
        for pair in pairs:
            if not isinstance(pair, dict) or set(pair) != {
                "existing_record_key",
                "incoming_index",
            }:
                raise ImportConflictError("Ramp resolution payload is invalid")
            record_key = str(pair["existing_record_key"] or "").strip()
            index = pair["incoming_index"]
            if not record_key or isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ImportConflictError("Ramp resolution payload is invalid")
            normalized_pairs.append(
                {
                    "existing_record_key": record_key,
                    "incoming_index": index,
                }
            )
        if any(
            isinstance(index, bool) or not isinstance(index, int) or index < 0
            for index in as_new
        ) or any(not str(record_key or "").strip() for record_key in retire):
            raise ImportConflictError("Ramp resolution payload is invalid")
        normalized.append(
            {
                "ambiguity_id": ambiguity_id,
                "pairs": normalized_pairs,
                "as_new_incoming_indexes": list(as_new),
                "retire_existing_record_keys": [
                    str(record_key).strip() for record_key in retire
                ],
            }
        )
    if len(json.dumps(normalized, separators=(",", ":"))) > 1_000_000:
        raise ImportConflictError("Ramp resolution payload is too large")
    return normalized


async def _invoke_apply(
    apply: Callable[..., Awaitable[dict[str, Any]]],
    parsed: ParsedImportFile,
    run: ImportRun,
    idempotency_key: str,
) -> dict[str, Any]:
    parameters = tuple(inspect.signature(apply).parameters.values())
    accepts_key = len(parameters) >= 3 or any(
        parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters
    )
    if accepts_key:
        return await apply(parsed, run, idempotency_key)
    return await apply(parsed, run)


async def _invoke_apply_with_lease(
    *,
    store: PostgresImportLifecycleStore,
    run_id: str,
    org_id: str,
    user_id: str,
    claim_id: str,
    apply: Callable[..., Awaitable[dict[str, Any]]],
    parsed: ParsedImportFile,
    run: ImportRun,
    idempotency_key: str,
) -> dict[str, Any]:
    apply_task = asyncio.create_task(_invoke_apply(apply, parsed, run, idempotency_key))
    heartbeat_task = asyncio.create_task(
        _renew_apply_lease(
            store=store,
            run_id=run_id,
            org_id=org_id,
            user_id=user_id,
            claim_id=claim_id,
        )
    )
    try:
        done, _pending = await asyncio.wait(
            {apply_task, heartbeat_task}, return_when=asyncio.FIRST_COMPLETED
        )
    except BaseException:
        apply_task.cancel()
        heartbeat_task.cancel()
        await asyncio.gather(apply_task, heartbeat_task, return_exceptions=True)
        raise
    if apply_task in done:
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        return await apply_task

    apply_task.cancel()
    try:
        await apply_task
    except asyncio.CancelledError:
        pass
    heartbeat_error = heartbeat_task.exception()
    raise RuntimeError("import apply lease heartbeat failed") from heartbeat_error


async def _renew_apply_lease(
    *,
    store: PostgresImportLifecycleStore,
    run_id: str,
    org_id: str,
    user_id: str,
    claim_id: str,
) -> None:
    interval = max(0.25, store.lease_seconds / 3)
    retry_interval = min(1.0, max(0.05, interval / 4))
    loop = asyncio.get_running_loop()
    lease_deadline = loop.time() + store.lease_seconds
    while True:
        await asyncio.sleep(interval)
        while True:
            try:
                await store.renew_claim(
                    run_id=run_id,
                    org_id=org_id,
                    user_id=user_id,
                    claim_id=claim_id,
                )
            except (ConnectionError, OSError, TimeoutError, OperationalError, PoolTimeout):
                if loop.time() + retry_interval >= lease_deadline:
                    raise
                await asyncio.sleep(retry_interval)
                continue
            lease_deadline = loop.time() + store.lease_seconds
            break
