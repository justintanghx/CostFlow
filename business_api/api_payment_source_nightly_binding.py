"""Default-off complete Payment capture through the original durable file import."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict

from costflow.integrations.lark_api_capture import CaptureError
from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_candidate_projection import (
    bind_candidate_fields,
    project_candidate_page,
)
from costflow.integrations.lark_live_capture import LarkLiveCapture
from costflow.integrations.lark_read_transport import LarkReadTransport

from .api_source_nightly_worker import FEATURE, ApiSourceNightlyWorker

SOURCE = "payment"


async def collect_flow_tables(reader, source_ids, *, on_page=None):
    """Retain every approved projected page from the original complete traversal."""
    from .secure_file_imports import MAX_IMPORT_FILE_BYTES

    registrations = registered_sources()
    tables = []
    captured_bytes = 0
    for source_id in source_ids:
        matches = [source for source in registrations if source.source_id == source_id]
        if len(matches) != 1:
            raise CaptureError("lark_flow_source_unregistered")
        source = matches[0]
        bound, pages = {}, []

        async def schema_observer(schema, source_id=source_id, bound=bound):
            bound.update(bind_candidate_fields(source_id, schema))

        def projector(envelope, source_id=source_id, bound=bound):
            return project_candidate_page(envelope, bound, source_id=source_id)

        async def retain_page(page, cursor, envelope, receipt, pages=pages):
            nonlocal captured_bytes
            saved = {"request_cursor": cursor, "envelope": envelope, "receipt": asdict(receipt)}
            captured_bytes += len(_canonical(saved))
            if captured_bytes > MAX_IMPORT_FILE_BYTES:
                raise CaptureError("api_flow_file_too_large")
            pages.append(saved)
            if on_page is not None:
                await on_page()

        if on_page is not None:
            await on_page()
        resolved, schema, capture, schema_hash = await reader.base(
            source, retain_page, schema_observer=schema_observer, projector=projector)
        names = {name for name, _ in bound.values()}
        tables.append({
            "source_id": source_id, "registration_hash": source.registration_hash,
            "resolved_registration_hash": resolved.registration_hash,
            "target": asdict(capture.target), "schema_hash": schema_hash,
            "selected_schema": [{key: field[key] for key in ("field_id", "field_name", "type")}
                                for field in schema if field.get("field_name") in names],
            "field_bindings": {alias: list(value) for alias, value in bound.items()},
            "unique_count": capture.unique_count, "duplicate_count": capture.duplicate_count,
            "provider_total": capture.provider_total, "semantic_hash": capture.semantic_hash,
            "started_at": capture.started_at.isoformat(), "finished_at": capture.finished_at.isoformat(),
            "pages": pages,
        })
    return tables


def mapped_table_records(table, mapper, source_key, mapper_version, *, transform=None, skip=None):
    """Map each physical provider once; retain other versions of the same request."""
    from costflow.integrations.lark_api_registry import BitableTarget

    target = BitableTarget(**table["target"])
    seen, rows = set(), []
    for page in table["pages"]:
        for record in page["envelope"]["data"]["items"]:
            identity = target.record_identity(record["record_id"])
            if identity in seen:
                continue
            seen.add(identity)
            record = transform(record) if transform is not None else record
            if skip is not None and skip(record):
                continue
            value = mapper(source_key, record)
            raw = value.get("raw_json")
            if not isinstance(raw, dict):
                raise CaptureError("api_mapping_invalid_raw_values")
            rows.append({**value, "raw_json": {**raw, "__api_provider_identity": list(identity),
                                               "__api_mapper_version": mapper_version,
                                               "__api_origin": [table["source_id"], page["receipt"]["page"]]}})
    if len(seen) != table["unique_count"]:
        raise CaptureError("api_capture_count_changed")
    return rows


def mapped_flow_artifact_rows(source_id, tables):
    if source_id == "speed_lark":
        from .api_speed_source_nightly_binding import mapped_speed_tables

        return mapped_speed_tables(tables)
    from .lark_payment_mapper import MAPPER_VERSION, map_payment_record

    if source_id != SOURCE or [table["source_id"] for table in tables] != [SOURCE]:
        raise CaptureError("lark_flow_source_unregistered")
    return mapped_table_records(tables[0], map_payment_record, "payment_lark", MAPPER_VERSION)


def coalesced_flow_rows(source_id, mapped_rows):
    if source_id == "speed_lark":
        from .api_paged_preparation import _speed_version_entry

        groups = {}
        for row in mapped_rows:
            groups.setdefault(row["record_key"], []).append(row)
        return [_speed_version_entry(groups[key])[3] for key in sorted(groups)]
    if source_id != SOURCE or len({row["record_key"] for row in mapped_rows}) != len(mapped_rows):
        raise CaptureError("api_mapping_duplicate_business_identity")
    return list(mapped_rows)


async def capture_payment_artifact(claim, *, transport=None, on_page=None):
    """Capture complete Payment evidence without the former staging tables."""
    from .lark_payment_mapper import MAPPER_VERSION

    if claim.source_id != SOURCE:
        raise CaptureError("api_payment_source_claim_changed")

    async def collect(connected):
        tables = await collect_flow_tables(LarkLiveCapture(connected), (SOURCE,), on_page=on_page)
        return {"source_id": SOURCE, "source_key": "payment_lark", "mapper_version": MAPPER_VERSION,
                "tables": tables, "mapped_rows": mapped_flow_artifact_rows(SOURCE, tables)}

    if transport is None:
        async with LarkReadTransport() as connected:
            return await collect(connected)
    return await collect(transport)


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


async def capture_flow_file(repository, source_id, *, claim, user, transport=None, refresh=None):
    """Use the original refresh/inventory/preview and durable file wire contract."""
    from costflow.services.source_delta import build_source_inventory

    from .models import SourceCaptureBinding, SourceDeltaCommitRequest, SourceInventoryRequest
    from .secure_file_imports import MAX_IMPORT_FILE_BYTES

    if source_id not in {SOURCE, "speed_lark"} or claim.source_id != source_id or not claim.run_id:
        raise CaptureError("api_flow_claim_changed")
    refresh = refresh if refresh is not None else getattr(repository, "source_refresh", None)
    if refresh is None:
        raise CaptureError("api_flow_source_refresh_unwired")
    source_key = "payment_lark" if source_id == SOURCE else source_id
    owner = "api-source:" + claim.run_id  # Internal refresh owner, never a human session.
    lease = await refresh.begin(user=user, session_id=owner, source_key=source_key, begin_key=claim.run_id)

    async def renew():
        await refresh.operate(user=user, session_id=owner, source_key=source_key,
                              run_id=lease["run_id"], action="renew")

    try:
        if source_id == SOURCE:
            core = await capture_payment_artifact(claim, transport=transport, on_page=renew)
        else:
            from .api_speed_source_nightly_binding import capture_speed_artifact

            core = await capture_speed_artifact(claim, transport=transport, on_page=renew)
        artifact = _canonical(core)
        if not 0 < len(artifact) <= MAX_IMPORT_FILE_BYTES:
            raise CaptureError("api_flow_file_too_large")
        capture = SourceCaptureBinding(
            **{key: lease[key] for key in ("run_id", "generation", "export_scope_id")},
            artifact_sha256=hashlib.sha256(artifact).hexdigest(), artifact_bytes=len(artifact))
        rows = coalesced_flow_rows(source_id, core["mapped_rows"])
        inventory = SourceInventoryRequest(**build_source_inventory(
            rows, source_key=source_key, base_revision=lease["base_revision"], import_mode="incremental"),
            capture=capture)
        await renew()
        compared = await repository.compare_source_inventory(inventory, user=user, actor_session_id=owner)
        by_key = {row["record_key"]: row for row in rows}
        if (len(by_key) != len(rows) or not set(compared.upload_record_keys) <= set(by_key)
                or compared.removed_record_keys):
            raise CaptureError("api_flow_inventory_changed")
        body = SourceDeltaCommitRequest(
            source_kind="source_rows", source_key=source_key, base_revision=lease["base_revision"],
            import_mode="incremental", actor_session_id=owner,
            client_import_id=lease["commit_idempotency_key"], idempotency_key=lease["commit_idempotency_key"],
            capture=capture, inventory=inventory, inventory_hash=compared.inventory_hash,
            rows=[by_key[key] for key in compared.upload_record_keys], removed_record_keys=[], preview_only=True)
        preview = await repository.preview_source_delta(body, user=user, api_complete_source=True)
        if preview.source_conflicts:
            raise CaptureError("api_capture_business_conflict")
        body = SourceDeltaCommitRequest(**(body.model_dump(mode="json")
                                          | {"preview_only": False, "preview_hash": preview.preview_hash}))
        packet = {"source_id": source_id, "core": core, "delta": body.model_dump(mode="json")}
        payload = _canonical(packet)
        if len(payload) > MAX_IMPORT_FILE_BYTES:
            from costflow.services.source_delta_wire import encode_compressed_source_delta
            # Reuse the original lossless bounded delta wire envelope. The
            # durable upload and parsed state retain their original limits.
            payload = encode_compressed_source_delta(packet, wire_limit=MAX_IMPORT_FILE_BYTES)
        expected = {"payment"} if source_id == SOURCE else {"speed_1", "speed_2", "speed_3"}
        registrations = sorted((item for item in registered_sources() if item.source_id in expected),
                               key=lambda item: item.source_id)
        if len(registrations) != len(expected) or {item.source_id for item in registrations} != expected:
            raise CaptureError("lark_flow_source_unregistered")
        registration_hash = hashlib.sha256(_canonical([
            {"source_id": item.source_id, "registered_sheet_id": item.sheet_id,
             "registration_hash": item.registration_hash} for item in registrations])).hexdigest()
        return {"payload": payload, "filename": f"{source_id}-{claim.run_id}.json", "source_binding": {
            "source_id": source_id, "registration_hash": registration_hash,
            "file_hash": hashlib.sha256(payload).hexdigest(), "capture_session_id": owner,
            "capture": capture.model_dump(mode="json")}}
    except BaseException:
        try:
            await refresh.operate(user=user, session_id=owner, source_key=source_key,
                                  run_id=lease["run_id"], action="failed")
        except Exception:
            pass  # The original failure remains authoritative; never replace it with cleanup failure.
        raise


def build_payment_source_worker(repository, *, user, app, transport=None, schedule):
    from .api_source_nightly_worker import build_scheduled_original_flow_import_factory

    async def capture_file(source_id, *, claim, user):
        return await capture_flow_file(repository, source_id, claim=claim, user=user, transport=transport)

    adapter = build_scheduled_original_flow_import_factory(
        app=app, source_id=SOURCE, user=user, capture_file=capture_file)
    worker = ApiSourceNightlyWorker(repository, user=user, source_id=SOURCE,
                                   collector=adapter.collect, publisher=adapter.publish, schedule=schedule)
    worker.original_import_adapter = adapter
    return worker


class ConfiguredPaymentSourceWorker(ApiSourceNightlyWorker):
    """Resolve the configuration owner afresh for each independent durable run."""

    def __init__(self, repository, *, app, transport=None, schedule):
        if (not callable(getattr(schedule, "configured_import_actor", None))
                or not callable(getattr(schedule, "require_backend_flow_import_authorization", None))):
            raise ValueError("api_payment_backend_identity_unwired")
        super().__init__(repository, user=None, source_id=SOURCE,
                         collector=None, publisher=None, schedule=schedule)
        self.app, self.transport = app, transport

    async def run_once(self):
        if (os.environ.get(FEATURE, "0") != "1"
                or os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1"):
            return {"status": "disabled"}
        user = await self.schedule.configured_import_actor(SOURCE)
        if user is None:
            return {"status": "not_configured"}
        worker = build_payment_source_worker(
            self.repo, app=self.app, user=user, transport=self.transport, schedule=self.schedule)
        await worker.original_import_adapter.reconcile_pending()
        return await worker.run_once()
