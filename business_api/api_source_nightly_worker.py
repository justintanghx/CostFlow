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
    ApiSourceNightlySchedule,
    original_import_key,
    source_import_protocol,
    source_import_type,
)
from .api_source_staging import digest
from .auth import AuthBackendUnavailable, ScheduledSfhActorRevoked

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
    """Use the original durable file import for the two registered master sources.

    The caller supplies a real cloud session or the app-owned explicit source
    authorizer, plus the original preview protection. This grants no identity.
    """

    def __init__(self, repository, *, user, source_id, import_service,
                 session_checker, actor_session_id, capture_excel, verify_preview,
                 impact_graph, schedule=None, scheduled_authorizer=None):
        if source_id not in {"project_master", "vendor_master", "sfh_contracts"}:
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
        self.scheduled_authorizer = scheduled_authorizer
        self.repository, self.user, self.source_id = repository, user, source_id
        self.import_type = source_import_type(source_id)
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
                or origin.get("protocol") != source_import_protocol(self.source_id)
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
        if self.source_id == "sfh_contracts":
            from .source_contract_authorization import require_source_binding
            require_source_binding(binding)
        elif not rows or {item.get("source_sheet") for item in rows} != {binding["worksheet_title"]}:
            raise SourceQualificationError("api_original_file_target_sheet_changed")
        return request

    async def _capture_source(self, claim):
        return await self.capture_excel(self.source_id)

    async def collect(self, claim):
        from dataclasses import replace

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
            payload = capture["payload"]
            request = self._capture_request(claim, capture, key)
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
        recovering_apply = (self.source_id == "vendor_master" and self.scheduled_authorizer is not None
                            and row.get("status") == "applying")
        if row.get("status") not in {"awaiting_confirmation", "succeeded"} and not recovering_apply:
            # Unknown applies never re-export. The durable owner/lease CAS must
            # separately authorize any scheduled same-run recovery.
            raise SourceQualificationError("api_original_file_run_unresolved")
        if row["status"] != "succeeded" and await self.verify_preview(claim=claim, run=row) is not True:
            raise SourceQualificationError("api_original_file_preview_unverified")
        return self._captured_run(claim, row, request)


    def _capture_request(self, claim, capture, key):
        from .secure_file_imports import ImportRequest
        binding = capture["source_binding"]
        return ImportRequest(
            import_type=self.import_type,
            filename=("sfh-contracts.json" if self.source_id == "sfh_contracts" else
                      capture.get("filename", f"{self.source_id}-{binding['registered_sheet_id']}.xlsx")),
            org_id=self.user.org_id, actor_session_id=self.session_id,
            idempotency_key=key, source_binding=binding,
            scheduled_authorization=({"protocol": source_import_protocol(self.source_id),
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
        recovering_apply = (self.source_id == "vendor_master" and self.scheduled_authorizer is not None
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
            impact = self._impact(parsed.entity_type)
            if impact.operation == "*":
                raise SourceQualificationError("api_original_file_impact_unapproved")

            async def validate(cur):
                await self._active(claim=claim, request=request, cursor=cur, job_types=impact.compute_jobs)
                if await self.verify_preview(claim=claim, run=row, cursor=cur) is not True:
                    raise SourceQualificationError("api_original_file_preview_unverified")

            async def finalize(cur, result):
                effective = impact
                if self.source_id == "project_master" and result.get("business_changed"):
                    from .flow_contract_scope import with_project_contract_refresh

                    effective = await with_project_contract_refresh(cur, impact)
                    if result.get("impacted") != effective.model_dump():
                        raise SourceQualificationError("api_original_file_jobs_unverified")
                self._job_ids(result, effective.compute_jobs)
                await self._active(claim=claim, request=request, cursor=cur, job_types=effective.compute_jobs)
                await self.store.mark_succeeded_in_transaction(
                    cur, run_id=run.run_id, org_id=user.org_id, user_id=user.user_id,
                    claim_id=run.apply_claim_id, result=result)
                await mark_published(cur, claim, user=user, receipt=receipt)
                await self._active(claim=claim, request=request, cursor=cur, job_types=effective.compute_jobs)

            return await apply_business_file_import(
                self.repository, parsed, user=user, impact=impact,
                operation_id=request.operation_id, diagnostics_id=request.diagnostics_id,
                idempotency_key=idempotency_key, actor_session_id=request.actor_session_id,
                base_revision=request.base_revision,
                finalize_in_transaction=finalize, validate_in_transaction=validate,
                **self._apply_options(claim, request, run, parsed))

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

    def _apply_options(self, claim, request, run, parsed):
        options = {"source_binding": request.source_binding}
        if self.source_id == "project_master" and parsed.source_kind == "project_directory_json":
            options.update(project_directory=self.project_directory, import_run_id=run.run_id)
        return options

    def _impact(self, entity_type):
        return self.impact_graph.resolve("import", entity_type)

    def _receipt_impact(self, result):
        impact = self._impact(result.get("entity_type"))
        if self.source_id == "project_master" and result.get("business_changed"):
            from .flow_contract_scope import project_contract_impact

            # The ledger may have changed since commit. Accept only the exact
            # recorded graph, with or without the original contract stage.
            expanded = project_contract_impact(impact)
            if result.get("impacted") == expanded.model_dump():
                return expanded
        return impact

    @staticmethod
    def _job_ids(result, allowed_types):
        import re

        jobs = result.get("queued_jobs")
        if not isinstance(jobs, list):
            raise SourceQualificationError("api_original_file_jobs_unverified")
        expected = set(allowed_types) if result.get("business_changed") is not False else set()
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
        # This context can be supplied only by the already verified scheduled receipt path.
        sfh_publication = (claim, receipt) if self.source_id == "sfh_contracts" else None
        return await self._consume_committed_import_jobs(
            row=row, user=self.user, authorize=authorize, sfh_publication=sfh_publication)

    async def _consume_committed_import_jobs(self, *, row, user, authorize, sfh_publication=None):
        """Shared exact-run consumer for original scheduled and human-review commits."""
        from .compute_projection_jobs import (
            compute_job_dependency_rank,
            run_compute_projection_jobs,
        )
        from .job_control import PostgresJobRuntimeControl

        if (row.get("status") != "succeeded" or row.get("org_id") != user.org_id
                or row.get("user_id") != user.user_id
                or (self.source_id == "sfh_contracts" and user.org_id != "local")):
            raise SourceQualificationError("api_original_file_commit_unbound")
        result = dict(row.get("result") or {})
        self.last_import_result = result
        impact = self._receipt_impact(result)
        ids = self._job_ids(result, impact.compute_jobs)
        await authorize(job_types=impact.compute_jobs)
        receipt_types = ({job["job_id"]: job["job_type"] for job in result["queued_jobs"]}
                         if self.source_id == "sfh_contracts" else None)

        async def bound_job(job_id):
            job = await self.repository.get_compute_job(job_id, user=user)
            if (job.audit_id != result.get("audit_id")
                    or job.operation_id != result.get("operation_id")
                    or job.diagnostics_id != result.get("diagnostics_id")
                    or receipt_types is not None and (job.job_id != job_id or job.job_type != receipt_types[job_id])):
                raise SourceQualificationError("api_original_file_job_owner_changed")
            return job

        # Old receipts retain their original order, including interleaved FLOW/
        # vendor batches. Validate every original ID before ordering by persisted
        # type; never let unverified receipt metadata reorder authorized work.
        ranks = {}
        if receipt_types is not None:
            for job_id in ids:
                job = await bound_job(job_id)
                ranks[job_id] = compute_job_dependency_rank(job.job_type)
        scheduled_marker = None
        if self.source_id == "sfh_contracts":
            from .secure_file_imports import _request_from_durable
            request = _request_from_durable(row)
            scheduled_marker = {"source_id": self.source_id,
                "run_id": request.scheduled_authorization["run_id"], "import_run_id": str(row["run_id"])}

        async def authorize_job(cur, job):
            if job is not None and (str(job.get("job_id")) not in ids
                    or job.get("job_type") not in impact.compute_jobs
                    or (receipt_types is not None
                        and job.get("job_type") != receipt_types.get(str(job.get("job_id"))))
                    or job.get("audit_id") != result.get("audit_id")
                    or job.get("operation_id") != result.get("operation_id")
                    or job.get("diagnostics_id") != result.get("diagnostics_id")):
                raise SourceQualificationError("api_original_file_job_owner_changed")
            if (scheduled_marker is not None and job is not None
                    and (job.get("request_scope") or {}).get("source_schedule_import") != scheduled_marker):
                raise SourceQualificationError("api_original_file_job_owner_changed")
            await authorize(cursor=cur,job_types=(job["job_type"],) if job is not None else impact.compute_jobs)

        async def close_revoked_owned_sfh_claim(cur, job, revocation):
            """Terminal metadata for the exact previously authorized lease, never business output."""
            from psycopg.types.json import Jsonb
            if (type(revocation) is not ScheduledSfhActorRevoked or revocation.actor_id != user.user_id
                    or sfh_publication is None or scheduled_marker is None or receipt_types is None
                    or self.source_id != "sfh_contracts"
                    or user.org_id != "local" or row.get("org_id") != "local"
                    or row.get("user_id") != user.user_id or job.get("lease_owner") != "original-file-sfh_contracts"
                    or not job.get("lease_token") or type(job.get("attempts")) is not int or job["attempts"] < 1
                    or receipt_types.get(job.get("job_id")) != job.get("job_type")
                    or any(job.get(k) != result.get(k) for k in ("audit_id", "operation_id", "diagnostics_id"))
                    or (job.get("request_scope") or {}).get("source_schedule_import") != scheduled_marker):
                raise PermissionError("revoked SFH lease ownership not established")
            claim, receipt = sfh_publication
            if (claim.source_id != "sfh_contracts" or claim.run_id != scheduled_marker["run_id"]
                    or receipt.get("batch_id") != scheduled_marker["import_run_id"]):
                raise PermissionError("revoked SFH slot ownership not established")

            # A single write touches only job state and the existing audit-linked error.
            # Lock read-only owner records in this transaction; row predicates are the CAS.
            await cur.execute("""
                with slot as materialized (
                  select 1 from business_api_source_schedule_slots
                  where org_id='local' and source_id='sfh_contracts' and run_id=%s
                    and slot_date=%s and config_revision=%s and generation=%s and claim_id=%s
                    and state='published' and publication_receipt=%s
                  for share
                ), imported as materialized (
                  select 1 from file_import_runs
                  where run_id=%s and org_id='local' and user_id=%s and import_type=%s
                    and status='succeeded' and result=%s
                  for share
                )
                update business_compute_jobs j
                set status='dead',finished_at=clock_timestamp(),heartbeat_at=clock_timestamp(),
                    last_error='source_actor_revoked',
                    progress_stage='source_actor_revoked',progress_current=1,progress_total=1,
                    progress_updated_at=clock_timestamp(),lease_owner=null,lease_token=null,lease_expires_at=null
                where j.job_id=%s and j.job_type=%s and j.audit_id=%s and j.operation_id=%s and j.diagnostics_id=%s
                  and j.request_scope->'source_schedule_import'=%s
                  and not (coalesce(j.request_scope,'{}'::jsonb) ? 'isolated_native_rule_watermark')
                  and j.status in ('leased','running') and j.lease_owner='original-file-sfh_contracts'
                  and j.lease_token=%s and j.attempts=%s and j.lease_expires_at>clock_timestamp()
                  and j.cancel_requested_at is null and j.output_revision is null
                  and exists (select 1 from slot) and exists (select 1 from imported)
                  and exists (select 1 from business_mutations m where m.audit_id=j.audit_id
                    and m.operation_id=j.operation_id and m.diagnostics_id=j.diagnostics_id
                    and m.user_id=%s and m.operation='import')
                """, (claim.run_id, claim.slot_date, claim.config_revision, claim.generation, claim.claim_id,
                      Jsonb(receipt), row["run_id"], user.user_id, self.import_type, Jsonb(result),
                      job["job_id"], job["job_type"], job["audit_id"], job["operation_id"], job["diagnostics_id"],
                      Jsonb(scheduled_marker), job["lease_token"], job["attempts"], user.user_id))
            if cur.rowcount != 1:
                raise PermissionError("revoked SFH lease no longer owned")

        self.last_compute = {"status": "running", "jobs": []}
        if not ids:
            self.last_compute["status"] = "succeeded"
            return self.last_compute
        async with self.repository._pool.connection() as conn:
            if receipt_types is not None:
                # Same-type global batches share transaction timestamps. Their UUID
                # tie-break, and retry not_before changes, must match claim fairness.
                ordered = await (await conn.execute(
                    "select job.job_id,job.job_type from business_compute_jobs job "
                    "join business_mutations mutation on mutation.audit_id=job.audit_id "
                    "where job.job_id=any(%s::text[]) and job.audit_id=%s "
                    "and job.operation_id=%s and job.diagnostics_id=%s and mutation.user_id=%s "
                    "order by job.not_before,job.created_at,job.job_id",
                    (list(ids), result.get("audit_id"), result.get("operation_id"),
                     result.get("diagnostics_id"), user.user_id))).fetchall()
                ordered_ids = tuple(job["job_id"] for job in ordered)
                if (len(ordered_ids) != len(ids) or set(ordered_ids) != set(ids)
                        or any(job["job_type"] != receipt_types[job["job_id"]] for job in ordered)):
                    raise SourceQualificationError("api_original_file_job_owner_changed")
                ids = tuple(sorted(ordered_ids, key=ranks.__getitem__))
            for job_id in ids:
                job = await bound_job(job_id)
                if job.status in {"succeeded", "done"}:
                    continue
                if job.status not in {"queued", "ready", "failed", "leased", "running"}:
                    self.last_compute["status"] = "pending"
                    break
                await authorize(job_types=(job.job_type,) if hasattr(job,"job_type") else impact.compute_jobs)
                response = await run_compute_projection_jobs(
                    conn,max_jobs=1,worker_id=f"original-file-{self.source_id}",
                    target_job_ids=(job_id,),control=PostgresJobRuntimeControl(self.repository._pool),
                    authorize_job=authorize_job,
                    close_revoked_sfh_claim=close_revoked_owned_sfh_claim if sfh_publication is not None else None)
                self.last_compute["jobs"].append(response.model_dump())
                if response.attempted != 1 or response.completed != 1 or response.failed:
                    self.last_compute["status"] = "pending"
                    break
        if self.last_compute["status"] == "running":
            self.last_compute["status"] = "succeeded"
        return self.last_compute


def build_original_master_import_factory(*, user, actor_session_id, scheduled_authorizer=None, schedule=None):
    """Wire original capture/import/guard for an explicitly authorized caller.

    Human sessions and app-owned scheduled authority remain distinct. This
    factory creates no user, token, grant, cloud session or DB access.
    """
    if (not isinstance(actor_session_id, str)
            or (not actor_session_id.strip() and not callable(scheduled_authorizer))):
        raise ValueError("api_original_file_import_unwired")

    def factory(*, app, source_id):
        if source_id not in {"project_master", "vendor_master"}:
            raise ValueError("api_original_file_source_unapproved")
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


async def resolve_registered_master(registered):
    """Resolve the registered source freshly, shared by independent master runtimes."""
    from costflow.integrations.lark_live_capture import LarkLiveCapture
    from costflow.integrations.lark_read_transport import LarkReadTransport

    async with LarkReadTransport() as transport:
        return await LarkLiveCapture(transport).resolve(registered)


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
    # This app-owned dependency performs a fresh registered Wiki resolution for
    # every durable request check, including the final write and cold recovery.
    schedule.registered_master_resolver = resolve_registered_master
    return build_original_master_import_factory(user=None, actor_session_id="",
        scheduled_authorizer=authorizer, schedule=schedule)(app=app, source_id=source_id)


def install_vendor_master_runtime(app):
    """Run the registered vendor schedule with its own actor and durable claims."""
    if any(os.environ.get(key, "0") != "1" for key in (
        FEATURE, "BUSINESS_API_LARK_API_SYNC_ENABLED", "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED",
    )):
        return
    adapter = build_scheduled_original_master_import_factory(app=app, source_id="vendor_master")
    worker = ApiSourceNightlyWorker(
        app.state.repository, user=None, source_id=adapter.source_id, schedule=adapter.schedule,
        collector=adapter.collect, publisher=adapter.publish, actor_resolver=adapter.resolve_actor,
        reconcile=adapter.reconcile_pending,
    )
    app.state.vendor_master_worker = worker
    app.state.vendor_master_task = None
    stop = asyncio.Event()

    async def start():
        if app.state.vendor_master_task is not None:
            raise RuntimeError("vendor_master_worker_already_started")
        app.state.vendor_master_task = asyncio.create_task(worker.run(stop), name="api-source-vendor-master")

    async def shutdown():
        stop.set()
        if app.state.vendor_master_task is not None:
            await app.state.vendor_master_task

    app.router.add_event_handler("startup", start)
    app.router.add_event_handler("shutdown", shutdown)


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
    def __init__(self, repository, *, user, source_id, collector, publisher, schedule=None,
                 actor_resolver=None, reconcile=None):
        self.repo = repository
        self.user = user
        self.source_id = source_id
        self.collector = collector
        self.publisher = publisher
        self.actor_resolver, self.reconcile = actor_resolver, reconcile
        self.last_result = {"status": "not_started"}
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
        if self.actor_resolver is not None:
            self.user = await self.actor_resolver()
            if self.user is None:
                return {"status": "not_configured"}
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
            elif (phase == "capture" and self.source_id in {"payment", "speed_lark"}
                  and isinstance(exc, AuthBackendUnavailable)
                  and exc.code == "backend_current_identity_unavailable"):
                # Abort the page. The next bounded claim must resolve the actor
                # again, with no identity cached across capture attempts.
                code, retryable = "capture_failed", True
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
                    self.last_result = running.result()
                    if (self.reconcile is not None and self.user is not None
                            and self.last_result.get("status") != "disabled"):
                        await self.reconcile()
                except Exception:
                    self.last_result = {"status": "blocked", "error": "source_worker_check_failed"}
                    LOGGER.error("api_source_nightly_loop_error source=%s", self.source_id)
                    if self.actor_resolver is None:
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
