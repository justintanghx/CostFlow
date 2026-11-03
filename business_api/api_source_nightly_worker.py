"""Default-off source nightly entry; collector and publisher are injected.

The publisher must use its existing source transaction and call
schedule.mark_published(cur, claim, user=user, receipt=receipt) in that same
transaction. It must recheck captured base_version and dependency_versions
under that transaction's input fence. This module creates no collector, API
client, database, or timer.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Mapping

from psycopg.errors import LockNotAvailable, QueryCanceled

from .api_source_nightly_failure import persist_nightly_failure
from .api_source_nightly_schedule import (
    BACKEND_IMPORT_PROTOCOL,
    ApiSourceNightlySchedule,
    original_import_key,
)
from .api_source_staging import digest

LOGGER = logging.getLogger(__name__)
FEATURE = "BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED"
CAPTURE_SECONDS = 3600
PUBLISH_SECONDS = 300
HEARTBEAT_SECONDS = 15
RETRYABLE_CODES = {"capture_failed", "inputs_changed", "publication_failed"}
INPUT_CHANGE_ERRORS = {"api_master_inputs_changed", "api_master_source_head_changed"}
BUSY_ERRORS = {"api_interactive_inputs_busy"}
QUALIFICATION_ERRORS = {
    "api_master_packet_shape_invalid", "api_master_packet_byte_bound",
    "api_master_packet_hash_changed", "api_master_run_id_invalid",
    "api_master_scope_unapproved", "api_master_source_version_invalid",
    "api_master_complete_receipt_invalid", "api_master_candidate_count_invalid",
    "api_master_candidate_invalid", "api_master_business_receipt_invalid",
    "api_master_financial_dependency_requires_full_publication",
    "api_master_source_version_conflict", "api_master_batch_byte_bound",
    "api_master_inbox_qualification_failed", "api_master_inbox_response_untrusted",
    "api_master_inbox_response_changed", "api_master_inbox_response_invalid",
    "api_master_inbox_claim_changed", "api_master_inbox_source_changed",
}


class SourceQualificationError(ValueError):
    """A source or business contract failed; another poll must not override it."""


class SourceRetryableError(RuntimeError):
    def __init__(self, code="capture_failed"):
        if code not in RETRYABLE_CODES:
            raise ValueError("api_source_nightly_retry_code_invalid")
        self.code = code
        super().__init__(code)


def _receipt(claim, captured):
    """Bind one complete source capture and its dependency versions to claim."""
    if not isinstance(captured, Mapping):
        raise SourceQualificationError("api_source_capture_incomplete")
    if captured.get("source_id") != claim.source_id or captured.get("claim_id") != claim.claim_id:
        raise SourceQualificationError("api_source_capture_scope_changed")
    batch_id = captured.get("batch_id")
    source_hash = captured.get("source_hash")
    base_version = captured.get("base_version")
    dependencies = captured.get("dependency_versions")
    if (not isinstance(batch_id, str) or not batch_id or len(batch_id) > 128
            or not isinstance(source_hash, str) or len(source_hash) != 64
            or any(ch not in "0123456789abcdef" for ch in source_hash)
            or not isinstance(base_version, str) or not 1 <= len(base_version) <= 128
            or not isinstance(dependencies, dict) or len(dependencies) > 20
            or any(not isinstance(k, str) or not 1 <= len(k) <= 100
                   or not isinstance(v, str) or not 1 <= len(v) <= 128
                   for k, v in dependencies.items())):
        raise SourceQualificationError("api_source_capture_incomplete")
    versions = {"base_version": base_version, "dependency_versions": dependencies}
    dependency_hash = digest(versions)
    return {
        "source_id": claim.source_id,
        "slot_date": claim.slot_date.isoformat(),
        "claim_id": claim.claim_id,
        "batch_id": batch_id,
        "source_hash": source_hash,
        "dependency_hash": dependency_hash,
    }



class OriginalMasterImportAdapter:
    """Use the original durable import for registered master and FLOW sources.

    The caller supplies a real cloud session or the app-owned explicit source
    authorizer, plus the original preview protection. This grants no identity.
    """

    def __init__(self, repository, *, user, source_id, import_service,
                 session_checker, actor_session_id, capture_excel, verify_preview,
                 impact_graph, schedule=None, scheduled_authorizer=None):
        if source_id not in {"project_master", "vendor_master", "payment", "speed_lark"}:
            raise ValueError("api_original_file_source_unapproved")
        if ((not actor_session_id and not callable(scheduled_authorizer)) or not callable(verify_preview)
                or import_service._durable_lifecycle is None
                or import_service._current_revision is None):
            raise ValueError("api_original_file_import_unwired")
        if scheduled_authorizer is not None and (
                not callable(scheduled_authorizer) or actor_session_id != ""
                or (user is not None and (user.role not in {"admin", "super_admin"} or user.org_id != "local"))
                or import_service._scheduled_authorizer is not scheduled_authorizer):
            raise ValueError("api_original_file_service_binding_changed")
        self.flow_import = source_id in {"payment", "speed_lark"}
        self.import_type = {"payment": "source_payment_lark", "speed_lark": "source_speed_lark"}.get(source_id, source_id)
        if self.flow_import and scheduled_authorizer is None:
            raise ValueError("api_original_file_import_unwired")
        self.scheduled_authorizer = scheduled_authorizer
        self.repository, self.user, self.source_id = repository, user, source_id
        self.service, self.store = import_service, import_service._durable_lifecycle
        self.sessions, self.session_id = session_checker, actor_session_id
        self.capture_excel, self.verify_preview = capture_excel, verify_preview
        self.impact_graph = impact_graph
        self.schedule = schedule or ApiSourceNightlySchedule(repository._pool, repository=repository)
        self.last_import_result = None
        self._published = None
        self.last_compute = {"status": "not_started", "jobs": []}

    async def resolve_actor(self):
        """Resolve the authenticated configurer for the next background tick, not a synthetic role."""
        if self.scheduled_authorizer is None:
            return self.user
        actor = await self.schedule.configured_import_actor(self.source_id)
        self.user = actor
        return actor

    async def _active(self, *, claim=None, request=None, cursor=None, job_types=()):
        if self.scheduled_authorizer is not None:
            if self.user is None and await self.resolve_actor() is None:
                raise SourceQualificationError("api_original_file_source_disabled")
            return await self.scheduled_authorizer(self.source_id, user=self.user,
                claim=claim, request=request, cursor=cursor, job_types=job_types)
        await self.sessions.require_active(user=self.user, session_id=self.session_id)

    def _key(self, claim):
        if claim.source_id != self.source_id:
            raise SourceQualificationError("api_original_file_claim_changed")
        return original_import_key(self.user.org_id, self.user.user_id, self.source_id,
                                   claim.slot_date.isoformat(), claim.config_revision,
                                   claim.run_id)

    async def _run(self, claim):
        return await self.store.find_idempotent_preview(
            org_id=self.user.org_id, user_id=self.user.user_id,
            import_type=self.import_type, idempotency_key=self._key(claim))

    def _verify_run(self, claim, row):
        import hashlib

        from .secure_file_imports import _request_from_durable

        if not isinstance(row, dict):
            raise SourceQualificationError("api_original_file_run_missing")
        request = _request_from_durable(row)
        binding = request.source_binding
        if (row.get("org_id") != self.user.org_id or row.get("user_id") != self.user.user_id
                or request.import_type != self.import_type
                or request.actor_session_id != self.session_id
                or request.idempotency_key != self._key(claim)
                or request.org_id != self.user.org_id or request.project_ids
                or request.import_mode != "incremental" or not isinstance(binding, dict)
                or binding.get("source_id") != self.source_id
                or binding.get("file_hash") != row.get("file_hash")):
            raise SourceQualificationError("api_original_file_run_binding_changed")
        origin = request.scheduled_authorization
        if self.scheduled_authorizer is None:
            if origin is not None:
                raise SourceQualificationError("api_original_file_service_binding_changed")
        elif (not isinstance(origin, dict)
                or set(origin) != {"protocol", "source_id", "slot_date", "config_revision", "generation",
                                   "claim_id", "run_id", "configured_by", "backend_actor"}
                or origin.get("protocol") != BACKEND_IMPORT_PROTOCOL
                or origin.get("configured_by") != self.user.user_id
                or origin.get("backend_actor") != "api-source-nightly:" + self.source_id.replace("_", "-")
                or origin.get("run_id") != claim.run_id
                or origin.get("source_id") != claim.source_id
                or origin.get("slot_date") != claim.slot_date.isoformat()
                or origin.get("config_revision") != claim.config_revision
                or type(origin.get("generation")) is not int or not 1 <= origin["generation"] <= claim.generation
                or (origin["generation"] == claim.generation and origin.get("claim_id") != claim.claim_id)):
            raise SourceQualificationError("api_original_file_service_binding_changed")
        payload = row.get("upload_payload")
        if (not isinstance(payload, bytes)
                or hashlib.sha256(payload).hexdigest() != row.get("file_hash")
                or len(payload) != row.get("file_bytes")):
            raise SourceQualificationError("api_original_file_bytes_changed")
        parsed = row.get("parsed_state") or {}
        rows = parsed.get("rows") or []
        if self.flow_import:
            from dataclasses import asdict

            from .file_imports import ParsedImportFile, parse_flow_source_json
            from .secure_file_imports import _verify_durable_preview_binding
            parsed_file = ParsedImportFile(**parsed)
            _verify_durable_preview_binding(row, parsed=parsed_file)
            verified = parse_flow_source_json(payload, source_binding=binding)
            if (asdict(verified) != asdict(parsed_file) or request.base_revision != verified.source_delta["base_revision"]
                    or binding.get("capture_session_id") != "api-source:" + claim.run_id):
                raise SourceQualificationError("api_original_file_run_binding_changed")
        elif not rows or {item.get("source_sheet") for item in rows} != {binding["worksheet_title"]}:
            raise SourceQualificationError("api_original_file_target_sheet_changed")
        return request

    async def _capture_source(self, claim):
        if self.flow_import:
            return await self.capture_excel(self.source_id, claim=claim, user=self.user)
        return await self.capture_excel(self.source_id)

    async def collect(self, claim):
        from dataclasses import replace

        from .secure_file_imports import ImportRequest

        await self._active(claim=claim)
        key = self._key(claim)
        row = await self._run(claim)
        if row is None:
            if self.scheduled_authorizer is not None and await self.store.has_unresolved_prior_import(
                    org_id=self.user.org_id, user_id=self.user.user_id,
                    import_type=self.import_type, idempotency_key=key):
                raise SourceQualificationError("api_original_file_prior_run_unresolved")
            from costflow.integrations.lark_api_capture import CaptureError
            from costflow.integrations.lark_read_transport import LarkReadError

            try:
                capture = await self._capture_source(claim)
            except LarkReadError as error:
                if str(error) in {"lark_read_retry_exhausted", "lark_read_transport_timeout",
                                  "lark_read_transport_protocol", "lark_read_transport_network"}:
                    raise SourceRetryableError("capture_failed") from None
                raise SourceQualificationError("api_original_file_capture_unverified") from None
            except CaptureError as error:
                if str(error) == "lark_master_excel_export_timeout":
                    raise SourceRetryableError("capture_failed") from None
                raise SourceQualificationError("api_original_file_capture_unverified") from None
            payload, binding = capture["payload"], capture["source_binding"]
            request = ImportRequest(
                import_type=self.import_type,
                filename=capture.get("filename") or f"{self.source_id}-{binding['registered_sheet_id']}.xlsx",
                org_id=self.user.org_id, actor_session_id=self.session_id,
                idempotency_key=key, source_binding=binding,
                scheduled_authorization=({"protocol": BACKEND_IMPORT_PROTOCOL,
                    "source_id": claim.source_id, "slot_date": claim.slot_date.isoformat(),
                    "config_revision": claim.config_revision, "generation": claim.generation,
                    "claim_id": claim.claim_id, "run_id": claim.run_id,
                    "configured_by": self.user.user_id,
                    "backend_actor": "api-source-nightly:" + self.source_id.replace("_", "-")}
                    if self.scheduled_authorizer is not None else None),
                operation_id=digest([key, "operation"])[:32],
                diagnostics_id=digest([key, "diagnostics"])[:32],
                column_mapping=({"sheet": binding["worksheet_title"], "header_row": 1,
                                 "columns": {"vendor_id": 0, "vendor_name": 1}}
                                if self.source_id == "vendor_master" else None))
            if self.flow_import:
                from .file_imports import parse_flow_source_json
                parsed_capture = parse_flow_source_json(payload, source_binding=binding)
                request = replace(request, base_revision=parsed_capture.source_delta["base_revision"])
            else:
                request = replace(request, base_revision=await self.service._current_revision(request))

            async def stream():
                yield payload

            await self._active(claim=claim, request=request)
            await self.service.preview_async_stream(
                user=self.user, request=request, stream=stream(), apply=self._apply_unused)
            row = await self._run(claim)
        request = self._verify_run(claim, row)
        await self._active(claim=claim, request=request)
        await self.service.authorize(user=self.user, request=request)
        recovering_apply = ((self.source_id == "vendor_master" or self.flow_import) and self.scheduled_authorizer is not None
                            and row.get("status") == "applying")
        if row.get("status") not in {"awaiting_confirmation", "succeeded"} and not recovering_apply:
            # Unknown applies never re-export. The durable owner/lease CAS must
            # separately authorize any scheduled same-run recovery.
            raise SourceQualificationError("api_original_file_run_unresolved")
        if row["status"] != "succeeded" and await self.verify_preview(claim=claim, run=row) is not True:
            raise SourceQualificationError("api_original_file_preview_unverified")
        return self._captured_run(claim, row, request)

    def _captured_run(self, claim, row, request):
        return {"source_id": self.source_id, "claim_id": claim.claim_id,
                "batch_id": str(row["run_id"]), "source_hash": str(row["file_hash"]),
                "base_version": str(request.base_revision),
                "dependency_versions": {
                    "registration": request.source_binding["registration_hash"],
                    "input": digest({"binding": request.source_binding,
                                     "mapping": request.column_mapping,
                                     "parser": row["parser_version"]})}}

    @staticmethod
    async def _apply_unused(*_args):
        raise RuntimeError("api_original_file_preview_must_not_apply")

    async def publish(self, *, claim, captured, receipt, user, mark_published):
        from .file_imports import apply_business_file_import

        await self._active(claim=claim)
        if user != self.user or receipt != _receipt(claim, captured):
            raise SourceQualificationError("api_original_file_receipt_changed")
        row = await self._run(claim)
        request = self._verify_run(claim, row)
        await self._active(claim=claim, request=request)
        await self.service.authorize(user=user, request=request)
        if (str(row["run_id"]) != receipt["batch_id"]
                or row["file_hash"] != receipt["source_hash"]
                or str(request.base_revision) != captured["base_version"]):
            raise SourceQualificationError("api_original_file_capture_changed")
        if row["status"] == "succeeded":
            if await self.schedule.published_receipt(claim, user=user) != receipt:
                raise SourceQualificationError("api_original_file_commit_unbound")
            self.last_import_result = dict(row.get("result") or {})
            self._published = (claim, receipt)
            return self.last_import_result
        recovering_apply = ((self.source_id == "vendor_master" or self.flow_import) and self.scheduled_authorizer is not None
                            and row["status"] == "applying")
        if row["status"] != "awaiting_confirmation" and not recovering_apply:
            raise SourceQualificationError("api_original_file_run_unresolved")
        if await self.verify_preview(claim=claim, run=row) is not True:
            raise SourceQualificationError("api_original_file_preview_unverified")
        preview = await self.service.resume_preview(user=user, request=request,
            **({"allow_expired_apply": True} if recovering_apply else {}))
        if preview.get("status") not in ({"awaiting_confirmation", "applying"} if recovering_apply
                                         else {"awaiting_confirmation"}):
            raise SourceQualificationError("api_original_file_preview_changed")

        async def apply(parsed, run, idempotency_key):
            await self._active(claim=claim, request=request)
            if (run.run_id != str(row["run_id"]) or run.file_hash != row["file_hash"]
                    or run.user_id != user.user_id or run.request != request
                    or not run.apply_claim_id):
                raise SourceQualificationError("api_original_file_apply_changed")
            impact = self.impact_graph.resolve("import", parsed.entity_type)
            if impact.operation == "*":
                raise SourceQualificationError("api_original_file_impact_unapproved")

            async def validate(cur):
                await self._active(claim=claim, request=request, cursor=cur, job_types=impact.compute_jobs)
                if await self.verify_preview(claim=claim, run=row, cursor=cur) is not True:
                    raise SourceQualificationError("api_original_file_preview_unverified")

            async def finalize(cur, result):
                self._job_ids(result, impact.compute_jobs)
                await self._active(claim=claim, request=request, cursor=cur, job_types=impact.compute_jobs)
                await self.store.mark_succeeded_in_transaction(
                    cur, run_id=run.run_id, org_id=user.org_id, user_id=user.user_id,
                    claim_id=run.apply_claim_id, result=result)
                await mark_published(cur, claim, user=user, receipt=receipt)
                await self._active(claim=claim, request=request, cursor=cur, job_types=impact.compute_jobs)

            if self.flow_import:
                from .models import SourceDeltaCommitRequest
                if parsed.source_delta is None:
                    raise SourceQualificationError("api_original_file_capture_changed")
                body = SourceDeltaCommitRequest.model_validate({**parsed.source_delta, "rows": parsed.rows})
                committed_result = {}

                async def finalize_source(cur, result):
                    await finalize(cur, result)
                    committed_result.update(result)

                await self.repository.import_source(
                    body, user=user, impact=impact, operation_id=request.operation_id,
                    diagnostics_id=request.diagnostics_id, api_complete_source=True,
                    validate_in_transaction=validate, finalize_in_transaction=finalize_source)
                if not committed_result:
                    raise SourceQualificationError("api_original_file_commit_unbound")
                return committed_result
            return await apply_business_file_import(
                self.repository, parsed, user=user, impact=impact,
                operation_id=request.operation_id, diagnostics_id=request.diagnostics_id,
                idempotency_key=idempotency_key, actor_session_id=request.actor_session_id,
                base_revision=request.base_revision, source_binding=request.source_binding,
                finalize_in_transaction=finalize, validate_in_transaction=validate,
                **({"project_directory": self.project_directory, "import_run_id": run.run_id}
                   if self.source_id == "project_master" and parsed.source_kind == "project_directory_json" else {}))

        try:
            result = await self.service.confirm(
                run_id=str(row["run_id"]), token=preview["preview_token"],
                base_revision=request.base_revision, user=user, org_id=user.org_id, apply=apply)
        except Exception:
            committed = await self._run(claim)
            if (not committed or committed.get("status") != "succeeded"
                    or await self.schedule.published_receipt(claim, user=user) != receipt):
                raise
            self._verify_run(claim, committed)
            result = dict(committed.get("result") or {})
        if await self.schedule.published_receipt(claim, user=user) != receipt:
            raise SourceQualificationError("api_original_file_commit_unbound")
        self.last_import_result = dict(result)
        self._published = (claim, receipt)
        return result

    @staticmethod
    def _job_ids(result, allowed_types):
        import re

        jobs = result.get("queued_jobs")
        if not isinstance(jobs, list):
            raise SourceQualificationError("api_original_file_jobs_unverified")
        expected = set(allowed_types) if result.get("business_changed") is not False else set()
        if result.get("entity_type") == "source_rows" and result.get("business_changed") is False and jobs:
            repair = {"rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"}
            if ({job.get("job_type") for job in jobs} != repair
                    or any(job.get("request_scope", {}).get("vendor_input_repair") is not True for job in jobs)):
                raise SourceQualificationError("api_original_file_jobs_unverified")
            expected = repair
        ids = tuple(job.get("job_id", "") for job in jobs)
        if (len(ids) != len(set(ids))
                or any(not re.fullmatch(r"[a-f0-9]{32}", value) for value in ids)
                or {job.get("job_type") for job in jobs} != expected):
            raise SourceQualificationError("api_original_file_jobs_unverified")
        return ids

    async def reconcile_pending(self):
        # Recover durable publications each time: a newer import must not hide
        # unfinished jobs belonging to an older publication under the current configuration.
        from datetime import date

        from .api_source_nightly_schedule import SourceClaim

        await self._active()
        slots = await self.schedule.recoverable_publications(self.source_id, user=self.user)
        if not slots:
            return {"status": "not_loaded", "jobs": []}
        runs = []
        latest = None
        for slot in slots:
            receipt = slot.get("publication_receipt")
            expected = {"source_id", "slot_date", "claim_id", "batch_id",
                        "source_hash", "dependency_hash"}
            if (slot.get("state") != "published"
                    or not isinstance(receipt, dict) or set(receipt) != expected
                    or receipt.get("source_id") != self.source_id
                    or not isinstance(slot.get("slot_date"), date)
                    or receipt.get("slot_date") != slot["slot_date"].isoformat()
                    or type(slot.get("config_revision")) is not int
                    or type(slot.get("generation")) is not int
                    or not isinstance(receipt.get("claim_id"), str)
                    or not receipt["claim_id"]):
                raise SourceQualificationError("api_original_file_commit_unbound")
            if slot.get("trigger_kind") not in {"legacy", "nightly", "request"}:
                raise SourceQualificationError("api_original_file_commit_unbound")
            run_id = None if slot["trigger_kind"] == "legacy" else str(slot.get("run_id"))
            if run_id is not None:
                import uuid
                try:
                    if str(uuid.UUID(run_id)) != run_id:
                        raise ValueError
                except (ValueError, TypeError, AttributeError):
                    raise SourceQualificationError("api_original_file_commit_unbound") from None
            claim = SourceClaim(self.source_id, slot["slot_date"],
                                slot["config_revision"], slot["generation"], receipt["claim_id"], run_id)
            await self._active(claim=claim)
            if await self.schedule.published_receipt(claim, user=self.user) != receipt:
                raise SourceQualificationError("api_original_file_commit_unbound")
            self._published = (claim, dict(receipt))
            try:
                result = await self.consume_published_jobs(claim, receipt)
            except asyncio.CancelledError:
                raise
            except (LockNotAvailable, QueryCanceled, TimeoutError) as exc:
                # Only known operational contention may defer this run. Every
                # later run repeats its own configuration permission and immutable identity.
                LOGGER.warning("api_original_file_compute_deferred source=%s error_type=%s",
                               self.source_id, type(exc).__name__)
                result = {"status": "pending", "jobs": [], "error": "publication_failed"}
            latest = dict(result)
            runs.append({"run_id": str(slot.get("run_id")), "result": dict(result)})
        if len(runs) > 1:
            latest["runs"] = runs
            if any(run["result"].get("status") != "succeeded" for run in runs):
                latest["status"] = "pending"
        self.last_compute = latest
        return latest

    async def consume_published_jobs(self, claim, receipt):
        """Consume only the original committed receipt's job IDs; no queue drain."""
        await self._active(claim=claim)
        row = await self._run(claim)
        request = self._verify_run(claim, row)
        if (row.get("status") != "succeeded"
                or _receipt(claim, self._captured_run(claim, row, request)) != receipt
                or await self.schedule.published_receipt(claim, user=self.user) != receipt):
            raise SourceQualificationError("api_original_file_commit_unbound")
        async def authorize(cursor=None, job_types=()):
            await self._active(claim=claim,request=request,cursor=cursor,job_types=job_types)
        return await self._consume_committed_import_jobs(row=row,user=self.user,authorize=authorize)

    async def _consume_committed_import_jobs(self, *, row, user, authorize):
        """Shared exact-run consumer for original scheduled and human-review commits."""
        from .compute_projection_jobs import run_compute_projection_jobs
        from .job_control import PostgresJobRuntimeControl

        if row.get("status")!="succeeded" or row.get("org_id")!=user.org_id or row.get("user_id")!=user.user_id:
            raise SourceQualificationError("api_original_file_commit_unbound")
        result = dict(row.get("result") or {})
        self.last_import_result = result
        impact = self.impact_graph.resolve("import", result.get("entity_type"))
        ids = self._job_ids(result, impact.compute_jobs)
        await authorize(job_types=impact.compute_jobs)

        async def authorize_job(cur, job):
            if job is not None and (str(job.get("job_id")) not in ids
                    or job.get("job_type") not in impact.compute_jobs
                    or job.get("audit_id") != result.get("audit_id")
                    or job.get("operation_id") != result.get("operation_id")
                    or job.get("diagnostics_id") != result.get("diagnostics_id")):
                raise SourceQualificationError("api_original_file_job_owner_changed")
            await authorize(cursor=cur,job_types=(job["job_type"],) if job is not None else impact.compute_jobs)

        self.last_compute = {"status": "running", "jobs": []}
        if not ids:
            self.last_compute["status"] = "succeeded"
            return self.last_compute
        async with self.repository._pool.connection() as conn:
            for job_id in ids:
                job = await self.repository.get_compute_job(job_id, user=user)
                if (job.audit_id != result.get("audit_id")
                        or job.operation_id != result.get("operation_id")
                        or job.diagnostics_id != result.get("diagnostics_id")):
                    raise SourceQualificationError("api_original_file_job_owner_changed")
                if job.status in {"succeeded", "done"}:
                    continue
                if job.status not in {"queued", "ready", "failed", "leased", "running"}:
                    self.last_compute["status"] = "pending"
                    break
                await authorize(job_types=(job.job_type,) if hasattr(job,"job_type") else impact.compute_jobs)
                response = await run_compute_projection_jobs(
                    conn,max_jobs=1,worker_id=f"original-file-{self.source_id}",
                    target_job_ids=(job_id,),control=PostgresJobRuntimeControl(self.repository._pool),
                    authorize_job=authorize_job)
                self.last_compute["jobs"].append(response.model_dump())
                if response.attempted != 1 or response.completed != 1 or response.failed:
                    self.last_compute["status"] = "pending"
                    break
        if self.last_compute["status"] == "running":
            self.last_compute["status"] = "succeeded"
        return self.last_compute



def build_scheduled_original_flow_import_factory(*, app, source_id, user, capture_file):
    """Wire only the two registered FLOW sources to the original durable import."""
    from dataclasses import asdict

    from .api_source_nightly_schedule import ApiSourceNightlySchedule
    from .file_imports import ParsedImportFile, parse_flow_source_json
    from .secure_file_imports import _request_from_durable, _verify_durable_preview_binding

    authorizer = getattr(app.state, "scheduled_original_import_authorizer", None)
    schedule = getattr(authorizer, "__self__", None)
    if (source_id not in {"payment", "speed_lark"} or not callable(capture_file)
            or not isinstance(schedule, ApiSourceNightlySchedule)
            or getattr(authorizer, "__func__", None) is not ApiSourceNightlySchedule.require_backend_import_authorization
            or schedule.repository is not app.state.repository
            or schedule.pool is not app.state.repository._pool
            or schedule.pool is not app.state.async_postgres_pool):
        raise ValueError("api_original_file_service_binding_changed")

    async def verify_preview(*, claim, run, cursor=None):
        request = _request_from_durable(run)
        await authorizer(source_id, user=user, claim=claim, request=request, cursor=cursor)
        parsed = ParsedImportFile(**run["parsed_state"])
        _verify_durable_preview_binding(run, parsed=parsed)
        verified = parse_flow_source_json(bytes(run["upload_payload"]), source_binding=request.source_binding)
        return asdict(parsed) == asdict(verified)

    return OriginalMasterImportAdapter(
        app.state.repository, user=user, source_id=source_id,
        import_service=app.state.secure_import_service, session_checker=None,
        actor_session_id="", capture_excel=capture_file, verify_preview=verify_preview,
        impact_graph=app.state.impact_graph, schedule=schedule, scheduled_authorizer=authorizer)


def build_original_master_import_factory(*, user, actor_session_id, scheduled_authorizer=None, schedule=None):
    """Wire original capture/import/guard for an explicitly authorized caller.

    Human sessions and app-owned scheduled authority remain distinct. This
    factory creates no user, token, grant, cloud session or DB access.
    """
    if (not isinstance(actor_session_id, str)
            or (not actor_session_id.strip() and not callable(scheduled_authorizer))):
        raise ValueError("api_original_file_import_unwired")

    def factory(*, app, source_id):
        repository = app.state.repository

        async def capture(source):
            from costflow.integrations.lark_live_capture import LarkLiveCapture
            from costflow.integrations.lark_read_transport import LarkReadTransport

            async with LarkReadTransport() as transport:
                return await LarkLiveCapture(transport).master_excel(source)

        async def check(*, claim, run, cursor=None):
            from .file_imports import ParsedImportFile
            from .secure_file_imports import _verify_durable_preview_binding

            request = adapter._verify_run(claim, run)
            parsed = ParsedImportFile(**dict(run.get("parsed_state") or {}))
            _verify_durable_preview_binding(run, parsed=parsed)
            report = run.get("preview_report") or {}
            if (parsed.import_type != source_id or parsed.entity_type != source_id
                    or report.get("rows") != len(parsed.rows) or parsed.rows_skipped
                    or not parsed.rows):
                raise SourceQualificationError("api_original_file_preview_unverified")
            if cursor is not None:
                # The original writer already holds its input/revision fence.
                if adapter.scheduled_authorizer is None:
                    await adapter.schedule._locked(cursor, claim, user=adapter.user)
                else:
                    await adapter._active(claim=claim, request=request, cursor=cursor)
                return await _check_original_master_rows(cursor, parsed, request.source_binding)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    return await _check_original_master_rows(cur, parsed, request.source_binding)

        adapter = OriginalMasterImportAdapter(repository, user=user, source_id=source_id,
            import_service=app.state.secure_import_service,
            session_checker=app.state.session_checker, actor_session_id=actor_session_id,
            capture_excel=capture, verify_preview=check, impact_graph=app.state.impact_graph,
            scheduled_authorizer=scheduled_authorizer, schedule=schedule)
        return adapter

    return factory


def build_scheduled_original_master_import_factory(*, app, source_id):
    """Use the current real configurer; create no user, grant, session or role alias."""
    authorizer = app.state.scheduled_original_import_authorizer
    schedule = getattr(authorizer, "__self__", None)
    if (not callable(authorizer) or not isinstance(schedule, ApiSourceNightlySchedule)
            or schedule.pool is not app.state.repository._pool
            or schedule.repository is not app.state.repository
            or not callable(schedule.current_actor_resolver)
            or getattr(authorizer, "__func__", None) is not ApiSourceNightlySchedule.require_backend_import_authorization):
        raise ValueError("api_original_file_import_unwired")
    async def resolve_registered_master(registered):
        from costflow.integrations.lark_live_capture import LarkLiveCapture
        from costflow.integrations.lark_read_transport import LarkReadTransport

        async with LarkReadTransport() as transport:
            return await LarkLiveCapture(transport).resolve(registered)

    # This app-owned dependency performs a fresh registered Wiki resolution for
    # every durable request check, including the final write and cold recovery.
    schedule.registered_master_resolver = resolve_registered_master
    return build_original_master_import_factory(user=None, actor_session_id="",
        scheduled_authorizer=authorizer, schedule=schedule)(app=app, source_id=source_id)


async def _check_original_master_rows(cur, parsed, source_binding):
    """Reuse original identity/parent checks; refuse unattended manual overwrites."""
    if parsed.import_type == "project_master":
        from .api_project_directory_publication import apply_project_parent_uids
        from .file_imports import _project_import_parent_uids, _resolve_project_import_bindings

        allowed = {"project_name", "project_number", "project_id", "parent_source_id",
                   "source_sheet", "source_row"}
        if any(not set(row) <= allowed for row in parsed.rows):
            raise SourceQualificationError("api_original_file_columns_unapproved")
        selected = await _resolve_project_import_bindings(cur, parsed.rows, source_binding=source_binding)
        desired = _project_import_parent_uids(parsed.rows, tuple(row["entity_id"] for row in selected))
        if desired:
            await apply_project_parent_uids(cur, desired, validate_only=True)
        return True
    if parsed.import_type != "vendor_master":
        raise SourceQualificationError("api_original_file_source_unapproved")
    from .supplier_master import supplier_import_identities

    allowed = {"vendor_id", "vendor_number", "vendor_name", "source_sheet", "source_row"}
    if any(not set(row) <= allowed for row in parsed.rows):
        raise SourceQualificationError("api_original_file_columns_unapproved")
    identities = await supplier_import_identities(cur, parsed.rows, trusted_master_source=True)
    ids = [row[0] for row in identities]
    if len(ids) != len(set(ids)):
        raise SourceQualificationError("api_original_file_identity_merge")
    await cur.execute("select vendor_id,vendor_number,vendor_name,source,is_deleted from cloud_vendor_master "
                      "where org_id='local' order by vendor_id for update")
    masters = {row["vendor_id"]: dict(row) for row in await cur.fetchall()}
    # The original file importer also runs without the optional legacy JSON
    # provenance feature. Missing provenance storage cannot hide a saved binding:
    # if that table exists, its original checks and any permission error remain.
    await cur.execute("select to_regclass('public.business_api_entity_bindings') is not null as present")
    catalog = await cur.fetchone()
    if not isinstance(catalog, dict) or type(catalog.get("present")) is not bool:
        raise SourceQualificationError("api_original_file_binding_changed")
    bindings = {}
    if catalog["present"]:
        await cur.execute("select entity_id,manual_values,effective_values,provider_identity "
                          "from business_api_entity_bindings where org_id='local' "
                          "and entity_type='vendor_master' order by entity_id for update")
        bindings = {row["entity_id"]: dict(row) for row in await cur.fetchall()}
    for uid, number, name in identities:
        current = masters.get(uid)
        if current is None:
            continue  # New names still follow the original importer; duplicate UIDs were rejected.
        if current["is_deleted"]:
            raise SourceQualificationError("api_original_file_deleted_identity")
        saved_number = str(current.get("vendor_number") or "").strip()
        if saved_number and str(number or "").strip() != saved_number:
            raise SourceQualificationError("api_original_file_number_conflict")
        binding = bindings.get(uid)
        manual_name = current["vendor_name"] if current["source"] == "manual" else None
        if binding:
            if binding["provider_identity"][:4] != source_binding["provider_namespace"]:
                raise SourceQualificationError("api_original_file_binding_changed")
            manual_name = binding["manual_values"].get("vendor_name", manual_name)
            if current["vendor_name"] != binding["effective_values"].get("vendor_name"):
                manual_name = current["vendor_name"]
        if manual_name is not None and name != manual_name:
            raise SourceQualificationError("api_original_file_manual_name_conflict")
    return True


class ApiSourceNightlyWorker:
    def __init__(self, repository, *, user, source_id, collector, publisher, schedule=None):
        self.repo = repository
        self.user = user
        self.source_id = source_id
        self.collector = collector
        self.publisher = publisher
        self.schedule = (ApiSourceNightlySchedule(repository._pool)
                         if schedule is None else schedule)

    async def _renew(self, claim):
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            await self.schedule.heartbeat(claim, user=self.user)

    async def _guarded(self, operation, claim, *, seconds):
        work = asyncio.create_task(operation)
        renewal = asyncio.create_task(self._renew(claim))
        try:
            done, _ = await asyncio.wait(
                {work, renewal}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED
            )
            if work in done:
                return work.result()
            if renewal in done:
                renewal.result()
                raise SourceRetryableError("inputs_changed")
            raise TimeoutError("api_source_nightly_deadline")
        finally:
            for task in (work, renewal):
                if not task.done():
                    task.cancel()
            await asyncio.gather(work, renewal, return_exceptions=True)

    async def run_once(self):
        if (os.environ.get(FEATURE, "0") != "1"
                or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"):
            return {"status": "disabled"}
        if self.collector is None or self.publisher is None:
            raise ValueError("api_source_nightly_unwired")
        claim = await self.schedule.claim(self.source_id, user=self.user)
        if claim is None:
            return {"status": "not_due"}
        expected = None
        phase = "capture"
        try:
            captured = await self._guarded(self.collector(claim), claim, seconds=CAPTURE_SECONDS)
            expected = _receipt(claim, captured)
            phase = "publication"
            await self._guarded(
                self.publisher(claim=claim, captured=captured, receipt=expected,
                               user=self.user, mark_published=self.schedule.mark_published),
                claim, seconds=PUBLISH_SECONDS,
            )
            saved = await self.schedule.published_receipt(claim, user=self.user)
            if saved != expected:
                raise SourceRetryableError("publication_failed")
            return {"status": "published", "source_id": claim.source_id,
                    "batch_id": expected["batch_id"], "generation": claim.generation}
        except Exception as exc:
            persist_nightly_failure(exc, claim, phase=phase, stage="primary")
            # A lost response after commit is success only after exact readback.
            if expected is not None:
                try:
                    saved = await self.schedule.published_receipt(claim, user=self.user)
                except Exception as resolution_exc:
                    persist_nightly_failure(resolution_exc, claim, phase=phase, stage="readback")
                    raise
                if saved == expected:
                    return {"status": "published", "source_id": claim.source_id,
                            "batch_id": expected["batch_id"], "generation": claim.generation}
            if isinstance(exc, SourceQualificationError):
                code, retryable = "qualification_failed", False
            elif isinstance(exc, SourceRetryableError):
                code, retryable = exc.code, True
            elif isinstance(exc, ValueError) and str(exc) in INPUT_CHANGE_ERRORS:
                code, retryable = "inputs_changed", True
            elif isinstance(exc, ValueError) and str(exc) in BUSY_ERRORS:
                code, retryable = "publication_failed", True
            elif isinstance(exc, (LockNotAvailable, QueryCanceled)):
                code, retryable = "publication_failed", True
            elif isinstance(exc, ValueError) and str(exc) in QUALIFICATION_ERRORS:
                code, retryable = "qualification_failed", False
            elif isinstance(exc, TimeoutError):
                code, retryable = ("capture_failed" if phase == "capture" else "publication_failed"), True
            else:
                code, retryable = "unexpected_failure", False
            try:
                state = await self.schedule.fail(
                    claim, user=self.user, failure_code=code, retryable=retryable
                )
            except Exception as resolution_exc:
                persist_nightly_failure(resolution_exc, claim, phase=phase, stage="schedule_fail")
                if not isinstance(resolution_exc, (ValueError, RuntimeError)):
                    raise
                # A later generation or disabled configuration owns the slot.
                state = "failed"
            LOGGER.warning("api_source_nightly_%s source=%s code=%s generation=%s",
                           state, claim.source_id, code, claim.generation)
            return {"status": state, "source_id": claim.source_id,
                    "error": code, "generation": claim.generation}

    async def run(self, stop: asyncio.Event, *, poll_seconds=60):
        """Poll only when an application explicitly starts this default-off loop."""
        if not 1 <= poll_seconds <= 60:
            raise ValueError("api_source_nightly_poll_bound")
        while not stop.is_set():
            running = asyncio.create_task(self.run_once())
            stopping = asyncio.create_task(stop.wait())
            try:
                done, _ = await asyncio.wait(
                    {running, stopping}, return_when=asyncio.FIRST_COMPLETED
                )
                if stopping in done:
                    if not running.done():
                        running.cancel()
                    await asyncio.gather(running, return_exceptions=True)
                    return
                try:
                    running.result()
                except Exception:
                    LOGGER.error("api_source_nightly_loop_error source=%s", self.source_id)
                    raise
            finally:
                if not stopping.done():
                    stopping.cancel()
                await asyncio.gather(stopping, return_exceptions=True)
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
            except TimeoutError:
                pass


async def source_nightly_tick(repository, *, user, source_id, collector=None, publisher=None):
    """Explicit application entry. No operating-system schedule is installed."""
    if (os.environ.get(FEATURE, "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"):
        return {"status": "disabled"}
    return await ApiSourceNightlyWorker(
        repository, user=user, source_id=source_id, collector=collector, publisher=publisher
    ).run_once()


async def source_nightly_loop(repository, *, user, source_id, stop: asyncio.Event,
                              collector=None, publisher=None, poll_seconds=60):
    """Explicit loop entry; default off and no operating-system registration."""
    if (os.environ.get(FEATURE, "0") != "1"
            or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"):
        return {"status": "disabled"}
    if collector is None or publisher is None:
        raise ValueError("api_source_nightly_unwired")
    await ApiSourceNightlyWorker(
        repository, user=user, source_id=source_id, collector=collector, publisher=publisher
    ).run(stop, poll_seconds=poll_seconds)
    return {"status": "stopped"}
