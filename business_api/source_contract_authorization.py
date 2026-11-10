"""SFH-only capability checks over the existing source configuration and import run.

These values do not grant authority. The current identity backend, configuration
audit, live source claim and owned durable apply must all authorize each write.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from costflow.integrations.lark_api_registry import registered_sources

from .source_contract_import import PROTOCOL, SOURCE_KIND, TARGET

SOURCE_ID = "sfh_contracts"
IMPORT_TYPE = "contract_ledger"
BACKEND_PROTOCOL = "source-config-contract-import-v1"
RUNTIME_FEATURE = "BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED"
COMPUTE_JOBS = (
    "rebuild_split_rows", "rebuild_vendor_resolution", "recalculate_supplier_rollups",
    "recalculate_contract_rollups", "recalculate_project_rollups",
)
DENIED = "source_contract_scheduled_authorization_denied"


def configuration_capability():
    return {"protocol": BACKEND_PROTOCOL, "import_protocol": PROTOCOL,
            "import_type": IMPORT_TYPE, "mode": "upsert", "target": asdict(TARGET),
            "compute_jobs": list(COMPUTE_JOBS)}


def source_binding(file_hash):
    registration = next(s for s in registered_sources() if s.source_id == SOURCE_ID)
    if registration.bitable_target() != TARGET:
        raise ValueError(DENIED)
    return {"source_id": SOURCE_ID, "protocol": PROTOCOL, "mode": "upsert",
            "target": asdict(TARGET), "registration_hash": registration.registration_hash,
            "file_hash": file_hash}


def require_source_binding(binding):
    if (not isinstance(binding, dict) or type(binding.get("file_hash")) is not str
            or len(binding["file_hash"]) != 64
            or any(c not in "0123456789abcdef" for c in binding["file_hash"])
            or binding != source_binding(binding["file_hash"])):
        raise ValueError(DENIED)


def require_schedule_binding(schedule, repository):
    from .api_source_nightly_schedule import ApiSourceNightlySchedule
    from .postgres_repository import PostgresBusinessRepository

    if (type(schedule) is not ApiSourceNightlySchedule
            or not isinstance(repository, PostgresBusinessRepository)
            or schedule.repository is not repository or schedule.pool is not repository._pool
            or not callable(schedule.current_actor_resolver)):
        raise ValueError(DENIED)


@dataclass(frozen=True)
class ScheduledSourceContractImport:
    schedule: object
    request: object
    claim: object
    run_id: str
    apply_claim_id: str

    async def require_authorized(self, repository, *, user, parsed, cursor=None):
        from .api_source_nightly_schedule import ApiSourceNightlySchedule, SourceClaim
        from .file_imports import ParsedImportFile
        from .import_lifecycle import PostgresImportLifecycleStore
        from .models import UserContext
        from .secure_file_imports import (
            ImportRequest,
            _request_from_durable,
            _verify_durable_preview_binding,
        )

        require_schedule_binding(self.schedule, repository)
        if (type(user) is not UserContext or user.role not in {"admin", "super_admin"}
                or user.force_password_change or user.org_id != "local" or user.user_id == "local"
                or type(self.request) is not ImportRequest or type(self.claim) is not SourceClaim
                or self.claim.source_id != SOURCE_ID or self.request.import_type != IMPORT_TYPE
                or self.request.actor_session_id != "" or not self.apply_claim_id
                or parsed.source_kind != SOURCE_KIND or parsed.source_key != SOURCE_ID
                or parsed.source_metadata.get("mode") != "upsert"):
            raise ValueError(DENIED)
        require_source_binding(self.request.source_binding)
        if cursor is None:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    return await self.require_authorized(repository, user=user, parsed=parsed, cursor=cur)
        # Invoke the concrete implementation, not an arbitrary instance callback.
        await ApiSourceNightlySchedule.require_backend_import_authorization(
            self.schedule, SOURCE_ID, user=user, claim=self.claim, request=self.request,
            cursor=cursor, job_types=COMPUTE_JOBS)
        await cursor.execute(
            f"select {PostgresImportLifecycleStore._SELECT_COLUMNS}, "
            "apply_lease_until > clock_timestamp() as apply_live from file_import_runs "
            "where run_id=%s and org_id=%s and user_id=%s for update",
            (self.run_id, user.org_id, user.user_id))
        saved = await cursor.fetchone()
        if (not saved or saved["status"] != "applying" or saved["apply_live"] is not True
                or str(saved["apply_claim_id"]) != self.apply_claim_id
                or saved["import_type"] != IMPORT_TYPE
                or _request_from_durable(saved) != self.request
                or saved["file_hash"] != self.request.source_binding["file_hash"]
                or ParsedImportFile(**saved["parsed_state"]) != parsed):
            raise ValueError(DENIED)
        _verify_durable_preview_binding(saved, parsed=parsed)
