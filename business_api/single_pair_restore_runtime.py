"""Private, fixed-engine leaf builder for an exact audited compensation job.

No connection, CLI, worker registration or global algorithm mutation. The
controlled operator pauses ordinary execution and supplies only the receipt's
job IDs to the normal job runner with a local handler override.
"""
from __future__ import annotations

import hashlib
import json
import sys
import types
from decimal import Decimal
from pathlib import Path
from weakref import WeakKeyDictionary

PREVIOUS_ENGINE_SHA256 = "947baf45a9ac2aa8e9c0937ffcba26c5ad3227811fd377f1448439e1077e7626"
_BUILDER_BINDINGS = WeakKeyDictionary()


def _job_binding(job):
    return (job.get("job_id"), job.get("job_type"), job.get("audit_id"), job.get("operation_id"), job.get("diagnostics_id"),
            json.dumps(job.get("request_scope"), sort_keys=True, separators=(",", ":")))


def single_pair_restore_builder_matches(builder, job):
    """Only a factory closure registered in this maintenance process qualifies."""
    try:
        return callable(builder) and _BUILDER_BINDINGS.get(builder) == _job_binding(job)
    except (TypeError, ValueError):
        return False


def _projection_business(rows):
    """Ignore only publication generation/timestamps, preserving all business fields."""
    result = {}
    for row in rows:
        item = {key: value for key, value in row.items() if key not in {"output_revision", "created_at", "updated_at"}}
        item["split_amount"] = str(Decimal(str(item["split_amount"])).normalize())
        if item["row_id"] in result:
            raise ValueError("single_pair_restore_runtime_conflict: duplicate projection identity")
        result[item["row_id"]] = item
    return result


def make_single_pair_restore_leaf_builder(receipt, *, previous_engine_bytes, projection_sha256):
    """Bind one normal rebuild job to trusted bytes and its persisted after image."""
    from . import flow_leaf_projection as normal_projection
    from .postgres_repository import _authoritative_json_dump

    def require(condition, reason):
        if not condition:
            raise ValueError("single_pair_restore_runtime_conflict: " + reason)

    def normalized(value):
        return json.loads(_authoritative_json_dump(value))

    receipt = normalized(receipt)
    selected = [job for job in receipt.get("queued_jobs", ()) if job.get("job_type") == "rebuild_split_rows"]
    require(len(selected) == 1, "one exact flow job required")
    expected_job = selected[0]
    expected_projection = receipt.get("projection_before")
    require(isinstance(expected_projection, list) and len(expected_projection) == 3,
            "audited previous projection is unavailable")
    request = expected_job.get("request_scope") or {}
    marker = request.get("single_pair_restore") or {}
    require(marker.get("previous_engine_sha256") == PREVIOUS_ENGINE_SHA256
            and marker.get("original_audit_id") == receipt.get("restores_audit_id"), "restore marker differs")
    require(hashlib.sha256(previous_engine_bytes).hexdigest() == PREVIOUS_ENGINE_SHA256, "old engine bytes differ")
    projection_path = Path(normal_projection.__file__).resolve()
    projection_bytes = projection_path.read_bytes()
    require(hashlib.sha256(projection_bytes).hexdigest() == projection_sha256, "projector bytes differ")
    suffix = hashlib.sha256(receipt["operation_id"].encode()).hexdigest()[:20]

    def private_module(name, package, code, filename):
        module = types.ModuleType(name)
        module.__package__, module.__file__ = package, filename
        sys.modules[name] = module
        exec(compile(code, filename, "exec"), module.__dict__)
        return module

    old = private_module("costflow._single_pair_restore_" + suffix, "costflow",
                         previous_engine_bytes, "<pinned-947-single-pair-restore>")
    private = private_module("business_api._single_pair_restore_" + suffix, "business_api",
                             projection_bytes, str(projection_path))
    private.SplitEngine = old.SplitEngine
    # No child interpreter may import the normal engine for this compensation.
    # The retained inline thread path receives private function objects and
    # their private globals, keeping its existing cancellation/drain contract.
    private._projection_worker_count = lambda source_count: 1

    async def leaf_builder(cur, *, source_key, output_revision, job=None):
        from .split_edit_inputs import (
            _read_source_code_repair_rows,
            _require_source_code_repair_inputs,
        )

        require(isinstance(job, dict) and job.get("job_id") == expected_job["job_id"]
                and job.get("job_type") == "rebuild_split_rows", "different flow job")
        require(all(job.get(k) == receipt[k] for k in ("audit_id", "operation_id", "diagnostics_id"))
                and job.get("request_scope") == request, "different compensation binding")
        require(source_key == "" and len(request.get("source_records") or ()) == 1, "different source scope")
        require(hashlib.sha256(projection_path.read_bytes()).hexdigest() == projection_sha256, "projector changed after preparation")
        await cur.execute("select payload,authoritative_result from business_mutations where audit_id=%s "
            "and idempotency_key=%s and operation='restore_source_code_display' and user_id='system:controlled-maintenance'",
            (receipt["audit_id"], receipt["idempotency_key"]))
        restored_audit = await cur.fetchone()
        require(restored_audit is not None and restored_audit["authoritative_result"] == receipt, "restore audit differs")
        await cur.execute("select payload,authoritative_result from business_mutations where audit_id=%s "
            "and operation='repair_source_code_display' and user_id='system:controlled-maintenance'", (receipt["restores_audit_id"],))
        original = await cur.fetchone()
        require(original is not None and hashlib.sha256(_authoritative_json_dump(original["authoritative_result"]).encode()).hexdigest()
                == marker["original_result_hash"], "original audit differs")
        pins = original["payload"]
        require(pins.get("projection_before") == expected_projection
                and original["authoritative_result"].get("projection_before") == expected_projection,
                "previous projection differs from original audit")
        record_id = receipt["after"][0]["record_id"]
        source = request["source_records"][0]
        require(source == original["authoritative_result"]["queued_jobs"][0]["request_scope"]["source_records"][0], "original source differs")
        await _require_source_code_repair_inputs(cur, org_id=pins["org_id"],
            source=(source["source_key"], source["record_key"]), record_id=record_id,
            source_hash=pins["source_hash"], dictionary_hash=pins["dictionary_hash"])
        current = await _read_source_code_repair_rows(cur, org_id=pins["org_id"], record_id=record_id)
        require(normalized(current) == receipt["after"], "restored inputs changed before compensation")
        await cur.execute("select project_id,project_number,project_name from cloud_project_master "
            "where org_id=%s and coalesce(is_deleted,0)=0 order by project_id", (pins["org_id"],))
        projects = [dict(row) for row in await cur.fetchall()]
        digest = hashlib.sha256(json.dumps(projects, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()
        require(digest == pins["project_dictionary_hash"], "project dictionary changed before compensation")
        count = await private.rebuild_flow_leaf_projection(cur, source_key=source_key,
            output_revision=output_revision, job=job)
        await cur.execute("select * from business_flow_projection_leaf_rows where org_id=%s "
            "and source_key=%s and record_key=%s order by sort_order,row_id",
            (pins["org_id"], source["source_key"], source["record_key"]))
        actual = normalized([dict(row) for row in await cur.fetchall()])
        require(_projection_business(actual) == _projection_business(expected_projection),
                "compensation projection differs from audited before")
        return count

    _BUILDER_BINDINGS[leaf_builder] = _job_binding({**expected_job,
        **{key: receipt[key] for key in ("audit_id", "operation_id", "diagnostics_id")}})
    return leaf_builder
