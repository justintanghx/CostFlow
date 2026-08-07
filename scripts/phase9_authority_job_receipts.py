#!/usr/bin/env python3
"""Collect real lease/retry/dead-letter/output receipts for all compute jobs.

The driver consumes the same manifest as the full-cloud authority terminal.  It
queues each registered job through the loopback Business API, executes the
shipping PostgreSQL worker once for a successful persisted-output receipt, and
then executes a separate deterministic failure probe through that same worker
until its durable retry budget reaches ``dead``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.change_events import canonical_content_hash  # noqa: E402
from business_api.compute_projection_jobs import (  # noqa: E402
    PERSISTED_OUTPUT_HANDLERS,
    TERMINAL_JOB_RECEIPT_LOCK,
    run_compute_projection_jobs,
)
from business_api.cost_code_projection_jobs import (  # noqa: E402
    cost_code_dictionary_snapshot,
    flow_projection_authority_snapshot,
)
from business_api.jobs import KNOWN_JOB_TYPES  # noqa: E402
from costflow.schema import record_id_for_key  # noqa: E402
from scripts.phase9_full_cloud_authority_terminal import (  # noqa: E402
    RealHttp,
    Scenario,
    load_scenario,
)
from scripts.phase9_terminal_credentials import (  # noqa: E402
    TerminalCredentialError,
    complete_red_evidence,
    load_terminal_dsn,
    safe_error_payload,
)

SCHEMA = "costflow.authority_job_receipts.v1"
_FAULT_MARKER = "authority_terminal_deterministic_fault"
_AI_ANALYSIS_ID = "authority-terminal-ai-analysis"
_AUTHORITY_SOURCE_KEY = "authority-source"
_DEFAULT_JOB_TIMEOUT_SECONDS = 120.0
_CLEANUP_DSN_ENV = "COSTFLOW_SEMANTIC_CLEANUP_DSN"


class JobTerminalError(RuntimeError):
    """A stable fail-closed error that is safe to include in terminal evidence."""

    def __init__(
        self,
        code: str,
        *,
        diagnostic: Mapping[str, Any] | None = None,
        first_failure_code_location: str = "",
    ) -> None:
        self.code = str(code)
        self.diagnostic = dict(diagnostic or {})
        self.first_failure_code_location = str(first_failure_code_location)
        super().__init__(self.code)


def _job_red_evidence(
    item_id: str,
    error: BaseException,
    *,
    field: str,
    expected: Any,
    actual: Any,
    provenance: Mapping[str, Any],
    stable_error_code: str | None = None,
) -> dict[str, object]:
    return complete_red_evidence(
        item_id,
        error,
        field=field,
        expected=expected,
        actual=actual,
        provenance=provenance,
        first_failure_code_location=(
            "scripts/phase9_authority_job_receipts.py:"
            f"{provenance.get('producer', 'job_terminal')}"
        ),
        stable_error_code=stable_error_code,
    )


def _receipt_passed(row: dict[str, Any]) -> bool:
    success = row.get("success") if isinstance(row.get("success"), dict) else {}
    fault = row.get("fault_probe") if isinstance(row.get("fault_probe"), dict) else {}
    leases = fault.get("lease_receipts") if isinstance(fault.get("lease_receipts"), list) else []
    max_attempts = int(fault.get("max_attempts") or 0)
    return bool(
        row.get("passed")
        and success.get("status") == "succeeded"
        and int(success.get("attempts") or 0) >= 1
        and int(success.get("output_revision") or 0) >= 1
        and success.get("lease_verified") is True
        and success.get("audit_verified") is True
        and max_attempts >= 2
        and int(fault.get("attempts") or 0) == max_attempts
        and fault.get("retry_verified") is True
        and fault.get("dead_letter_verified") is True
        and len(leases) == max_attempts
        and all(
            isinstance(item, dict) and item.get("lease_verified") is True for item in leases
        )
    )


def verify_job_matrix(rows: list[dict[str, Any]]) -> dict[str, int | bool]:
    """Verify exact source-derived job coverage without trusting caller counts."""
    expected = set(KNOWN_JOB_TYPES)
    identities = [str(row.get("job_type") or "").strip() for row in rows]
    unique = {identity for identity in identities if identity in expected}
    duplicates = len(identities) != len(set(identities))
    passed = sum(
        1
        for row in rows
        if str(row.get("job_type") or "").strip() in expected and _receipt_passed(row)
    )
    implemented = len(unique)
    missing = len(expected - unique)
    failed = max(0, implemented - passed)
    return {
        "implemented": implemented,
        "missing": missing,
        "passed": passed,
        "failed": failed,
        "ready": not duplicates and missing == 0 and failed == 0 and len(rows) == len(expected),
    }


def _queue_job(http: Any, scenario: Scenario, fixture: dict[str, Any], *, key: str) -> str:
    job_type = str(fixture.get("job_type") or "").strip()
    body = dict(fixture.get("request") or {})
    if job_type not in KNOWN_JOB_TYPES or body.get("job_type") != job_type:
        raise JobTerminalError("job_manifest_identity_invalid")
    body["idempotency_key"] = key
    status, payload = http.request(
        "POST",
        "/jobs",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=body,
        idempotency_key=key,
    )
    job_id = str(payload.get("job_id") or "").strip()
    if status != 200 or not job_id:
        raise JobTerminalError("job_queue_failed")
    return job_id


async def _prepare_job_fixture(
    connection: Any,
    fixture: dict[str, Any],
    *,
    authority_project_id: str = "",
) -> dict[str, Any]:
    """Seed only the exact server reference required by the AI job contract."""
    job_type = str(fixture.get("job_type") or "")
    if job_type == "fingerprint_source_rows":
        async with connection.cursor() as cur:
            await cur.execute(
                "select coalesce(max(output_revision),0) as revision "
                "from business_source_fingerprint_outputs"
            )
            revision = int((await cur.fetchone() or {}).get("revision") or 0)
            await cur.execute(
                """insert into business_projection_revisions(
                  projection_key,revision,updated_at
                ) values('source_fingerprint:__all__',%s,now())
                on conflict(projection_key) do update set
                  revision=greatest(business_projection_revisions.revision,
                                    excluded.revision),updated_at=now()""",
                (revision,),
            )
        await connection.commit()
        return fixture
    if job_type == "scan_cost_code_projection_changes":
        async with connection.cursor() as cur:
            dictionary = await cost_code_dictionary_snapshot(cur)
            master = await flow_projection_authority_snapshot(cur)
        prepared = dict(fixture)
        prepared["_terminal_request_scope"] = {
            "cost_code_dictionary": dictionary,
            "flow_projection_authority": master,
        }
        return prepared
    if job_type == "rebuild_vendor_resolution":
        await _prepare_vendor_fixture(connection)
        async with connection.cursor() as cur:
            await cur.execute(
                """select count(distinct source.record_key) as row_count
                from source_transactions source
                join business_flow_projection_leaf_rows leaf
                  on leaf.org_id='local' and leaf.source_key=source.source_key
                 and leaf.record_key=source.record_key and leaf.is_leaf=true
                where source.source_key=%s and coalesce(source.is_deleted,0)=0""",
                (_AUTHORITY_SOURCE_KEY,),
            )
            row_count = int((await cur.fetchone() or {}).get("row_count") or 0)
        if row_count != 1:
            raise JobTerminalError("job_vendor_source_fixture_invalid")
        prepared = dict(fixture)
        prepared["request"] = {
            **dict(fixture.get("request") or {}),
            "source_key": _AUTHORITY_SOURCE_KEY,
        }
        return prepared
    if job_type == "capture_cost_report_snapshot":
        project_id = str(authority_project_id or "").strip()
        if not project_id:
            raise JobTerminalError("job_snapshot_project_fixture_missing")
        prepared = dict(fixture)
        prepared["request"] = {
            **dict(fixture.get("request") or {}),
            "scope": {"project_id": project_id},
            "project_ids": [project_id],
            "payload": {"project_id": project_id},
        }
        return prepared
    if job_type != "apply_ai_cost_analysis":
        return fixture
    project_id = str(authority_project_id or "").strip()
    if not project_id:
        raise JobTerminalError("job_ai_project_fixture_missing")
    async with connection.cursor() as cur:
        await cur.execute(
            """select source_key,record_key,amount from source_transactions
            where org_id='local' and coalesce(is_deleted,0)=0
              and coalesce(record_key,'')<>'' order by source_key,record_key limit 1"""
        )
        source = await cur.fetchone()
        if source is None:
            raise JobTerminalError("job_ai_source_fixture_missing")
        record_id = record_id_for_key(str(source["record_key"]))
        if record_id <= 0:
            raise JobTerminalError("job_ai_source_fixture_invalid")
        amount = float(source.get("amount") or 1)
        await cur.execute(
            """update source_transactions set source_record_id=%s
            where source_key=%s and record_key=%s""",
            (str(record_id), source["source_key"], source["record_key"]),
        )
        await cur.execute(
            """insert into ai_cost_analysis(
              id,org_id,record_id,project_id,status,reported_total,rows_json,
              created_by,created_at,updated_at,revision,is_deleted,deleted_at
            ) values(%s,'local',%s,%s,'pending',%s,%s,'authority-terminal',
                     extract(epoch from now())::text,extract(epoch from now())::text,1,0,null)
            on conflict(id) do update set record_id=excluded.record_id,
              project_id=excluded.project_id,status='pending',
              reported_total=excluded.reported_total,rows_json=excluded.rows_json,
              updated_at=excluded.updated_at,revision=ai_cost_analysis.revision+1,
              is_deleted=0,deleted_at=null
            returning revision""",
            (
                _AI_ANALYSIS_ID,
                record_id,
                project_id,
                amount,
                json.dumps(
                    [{"project": "", "code": "", "amount": amount}],
                    separators=(",", ":"),
                ),
            ),
        )
        prepared_analysis = await cur.fetchone()
        prepared_revision = int((prepared_analysis or {}).get("revision") or 0)
        if prepared_revision <= 0:
            raise JobTerminalError("job_ai_fixture_revision_missing")
    await connection.commit()
    prepared = dict(fixture)
    prepared["request"] = {
        **dict(fixture.get("request") or {}),
        "scope": {"project_id": project_id},
        "project_ids": [project_id],
        "payload": {
            "analysis_id": _AI_ANALYSIS_ID,
            "expected_analysis_revision": prepared_revision,
        },
    }
    return prepared


async def _capture_job_fixture_state(connection: Any, *, run_id: str) -> dict[str, Any]:
    """Capture the exact committed rows that this run's fixtures may replace."""

    clean_run_id = str(run_id or "").strip()
    if not clean_run_id:
        raise JobTerminalError("job_fixture_run_id_missing")
    async with connection.cursor() as cur:
        await cur.execute(
            """select to_jsonb(source) as payload from source_transactions source
            where source.org_id='local' and (
              source.source_key=%s or (source.source_key,source.record_key) in (
                select first_source.source_key,first_source.record_key
                from source_transactions first_source
                where first_source.org_id='local'
                  and coalesce(first_source.is_deleted,0)=0
                  and first_source.source_key<>%s
                order by first_source.source_key,first_source.record_key limit 1
              )
            ) order by source.source_key,source.record_key""",
            (_AUTHORITY_SOURCE_KEY, _AUTHORITY_SOURCE_KEY),
        )
        source_rows = [dict(row["payload"]) for row in await cur.fetchall()]
        await cur.execute(
            """select to_jsonb(leaf) as payload
            from business_flow_projection_leaf_rows leaf
            where leaf.org_id='local' and leaf.source_key=%s
            order by leaf.record_key,leaf.row_id""",
            (_AUTHORITY_SOURCE_KEY,),
        )
        leaf_rows = [dict(row["payload"]) for row in await cur.fetchall()]
        await cur.execute(
            """select to_jsonb(project) as payload from cloud_project_master project
            where project.org_id='local' and project.project_id='authority-project'"""
        )
        project_rows = [dict(row["payload"]) for row in await cur.fetchall()]
        await cur.execute(
            "select to_jsonb(analysis) as payload from ai_cost_analysis analysis where id=%s",
            (_AI_ANALYSIS_ID,),
        )
        analysis_rows = [dict(row["payload"]) for row in await cur.fetchall()]
    payload = {
        "run_id": clean_run_id,
        "source_transactions": source_rows,
        "business_flow_projection_leaf_rows": leaf_rows,
        "cloud_project_master": project_rows,
        "ai_cost_analysis": analysis_rows,
    }
    return {
        **payload,
        "row_count": sum(len(payload[key]) for key in payload if key != "run_id"),
        "content_hash": canonical_content_hash(payload),
    }


async def _restore_job_fixture_state(
    connection: Any,
    state: Mapping[str, Any],
    *,
    run_id: str,
) -> dict[str, Any]:
    """Restore only this run's fixture identities and prove exact count/hash closure."""

    clean_run_id = str(run_id or "").strip()
    if str(state.get("run_id") or "") != clean_run_id:
        raise JobTerminalError("job_fixture_restore_run_id_mismatch")
    source_rows = [dict(row) for row in state.get("source_transactions", [])]
    leaf_rows = [dict(row) for row in state.get("business_flow_projection_leaf_rows", [])]
    project_rows = [dict(row) for row in state.get("cloud_project_master", [])]
    analysis_rows = [dict(row) for row in state.get("ai_cost_analysis", [])]
    source_identities = [
        (str(row.get("source_key") or ""), str(row.get("record_key") or ""))
        for row in source_rows
    ]
    from psycopg.types.json import Jsonb

    async with connection.cursor() as cur:
        await cur.execute("set local session_replication_role='replica'")
        await cur.execute(
            "delete from business_flow_projection_leaf_rows "
            "where org_id='local' and source_key=%s",
            (_AUTHORITY_SOURCE_KEY,),
        )
        await cur.execute(
            "delete from source_transactions where org_id='local' and source_key=%s",
            (_AUTHORITY_SOURCE_KEY,),
        )
        if source_identities:
            await cur.executemany(
                "delete from source_transactions where source_key=%s and record_key=%s",
                source_identities,
            )
        await cur.execute(
            "delete from cloud_project_master "
            "where org_id='local' and project_id='authority-project'"
        )
        await cur.execute("delete from ai_cost_analysis where id=%s", (_AI_ANALYSIS_ID,))
        for table, rows in (
            ("cloud_project_master", project_rows),
            ("source_transactions", source_rows),
            ("business_flow_projection_leaf_rows", leaf_rows),
            ("ai_cost_analysis", analysis_rows),
        ):
            await cur.execute(
                """select string_agg(quote_ident(column_name),',' order by ordinal_position)
                as columns from information_schema.columns
                where table_schema='public' and table_name=%s and is_generated='NEVER'""",
                (table,),
            )
            columns = str((await cur.fetchone() or {}).get("columns") or "")
            if not columns:
                raise JobTerminalError("job_fixture_restore_columns_missing")
            for row in rows:
                await cur.execute(
                    f"insert into public.{table} ({columns}) "
                    f"select {columns} from jsonb_populate_record(null::public.{table},%s)",
                    (Jsonb(row),),
                )
    await connection.commit()
    restored = await _capture_job_fixture_state(connection, run_id=clean_run_id)
    expected_count = int(state.get("row_count") or 0)
    expected_hash = str(state.get("content_hash") or "")
    if restored["row_count"] != expected_count or restored["content_hash"] != expected_hash:
        raise JobTerminalError(
            "job_fixture_restore_mismatch",
            diagnostic={
                "item": "authority_job_fixture",
                "field": "count_content_hash",
                "expected": {"row_count": expected_count, "content_hash": expected_hash},
                "actual": {
                    "row_count": restored["row_count"],
                    "content_hash": restored["content_hash"],
                },
                "provenance": "_capture_job_fixture_state",
                "blocked_by": [],
            },
            first_failure_code_location=(
                "scripts/phase9_authority_job_receipts.py:_restore_job_fixture_state"
            ),
        )
    return {
        "row_count": restored["row_count"],
        "content_hash": restored["content_hash"],
        "verified": True,
    }


async def _prepare_vendor_fixture(connection: Any) -> None:
    """Own the exact disposable source/leaf dependency for the vendor receipt."""
    async with connection.cursor() as cur:
        # The disposable terminal may already contain higher revisions from a
        # prior receipt. Reset this isolated fixture exactly without weakening
        # the shipping stale-write triggers used by normal API mutations.
        await cur.execute("set local session_replication_role='replica'")
        await cur.execute(
            """insert into cloud_project_master(
              org_id,project_id,project_name,updated_at,revision,is_deleted,deleted_at
            ) values('local','authority-project','Authority Project',now(),1,0,null)
            on conflict(org_id,project_id) do update set
              project_name=excluded.project_name,updated_at=now(),revision=1,
              is_deleted=0,deleted_at=null"""
        )
        await cur.execute(
            "delete from business_flow_projection_leaf_rows "
            "where org_id='local' and source_key=%s",
            (_AUTHORITY_SOURCE_KEY,),
        )
        await cur.execute(
            "delete from source_transactions where org_id='local' and source_key=%s",
            (_AUTHORITY_SOURCE_KEY,),
        )
        await cur.execute(
            """insert into source_transactions(
              source_key,record_key,source_record_id,source_batch_id,org_id,
              revision,is_deleted,updated_at,raw_json
            ) values(%s,'authority-record-920001','920001','authority-batch',
                     'local',1,0,extract(epoch from now()),'{}'::jsonb)""",
            (_AUTHORITY_SOURCE_KEY,),
        )
        await cur.execute(
            """insert into business_flow_projection_leaf_rows(
              org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
              project_name,cost_code,recognized_project_id,recognized_project_state,
              recognized_project_name,recognized_cost_code,
              recognized_cost_code_state,recognized_cost_code_desc,split_amount,
              source_batch_id,output_revision
            ) values('local',%s,'authority-record-920001',920001,
                     'authority-leaf-920001',3,1,true,'Authority Project',
                     '01-00-0010','authority-project','matched','Authority Project',
                     '01-00-0010','matched','Authority framing',100,
                     'authority-batch',1)""",
            (_AUTHORITY_SOURCE_KEY,),
        )
    await connection.commit()


async def _prepare_queued_job(
    connection: Any,
    *,
    fixture: dict[str, Any],
    job_id: str,
) -> None:
    job_type = str(fixture.get("job_type") or "")
    async with connection.cursor() as cur:
        if job_type == "scan_cost_code_projection_changes":
            request_scope = fixture.get("_terminal_request_scope")
            if not isinstance(request_scope, dict):
                raise JobTerminalError("job_cost_code_candidate_missing")
            from psycopg.types.json import Jsonb

            await cur.execute(
                "update business_compute_jobs set request_scope=%s where job_id=%s",
                (Jsonb(request_scope), job_id),
            )
        elif job_type == "recalculate_supplier_rollups":
            await cur.execute(
                """select operation_id from business_compute_jobs
                where job_type='rebuild_vendor_resolution' and status='succeeded'
                  and output_revision is not null
                order by finished_at desc,job_id limit 1"""
            )
            upstream = await cur.fetchone()
            operation_id = str((upstream or {}).get("operation_id") or "")
            if not operation_id:
                raise JobTerminalError("job_supplier_upstream_missing")
            await cur.execute(
                "update business_compute_jobs set operation_id=%s where job_id=%s",
                (operation_id, job_id),
            )
    await connection.commit()


async def _job_row(connection: Any, job_id: str) -> dict[str, Any]:
    async with connection.cursor() as cur:
        await cur.execute(
            """
            select job.job_id,job.job_type,job.status,job.attempts,job.max_attempts,
                   job.lease_owner,job.lease_token,job.lease_expires_at,
                   job.started_at,job.heartbeat_at,job.finished_at,
                   job.output_revision,job.last_error,job.audit_id,
                   mutation.audit_id as mutation_audit_id,
                   mutation.operation as mutation_operation,
                   mutation.entity_type as mutation_entity_type,
                   mutation.entity_id as mutation_entity_id
            from business_compute_jobs job
            left join business_mutations mutation on mutation.audit_id=job.audit_id
            where job.job_id=%s
            """,
            (job_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise JobTerminalError("job_postgres_receipt_missing")
    return dict(row)


async def _make_ready(connection: Any, job_id: str) -> None:
    async with connection.cursor() as cur:
        await cur.execute(
            """update business_compute_jobs set not_before=now()-interval '1 second'
            where job_id=%s and status in ('queued','failed')""",
            (job_id,),
        )
    await connection.commit()


async def _defer_other_ready(connection: Any, job_id: str) -> list[tuple[str, Any]]:
    """Temporarily isolate the target from older ready rows in disposable staging."""
    async with connection.cursor() as cur:
        await cur.execute(
            """select job_id,not_before from business_compute_jobs
            where job_id<>%s and status in ('queued','failed')
              and (not_before is null or not_before<=now())
            for update""",
            (job_id,),
        )
        rows = [(str(row["job_id"]), row.get("not_before")) for row in await cur.fetchall()]
        if rows:
            await cur.execute(
                """update business_compute_jobs set not_before=now()+interval '1 day'
                where job_id=any(%s)""",
                ([row[0] for row in rows],),
            )
    await connection.commit()
    return rows


async def _restore_deferred(connection: Any, rows: list[tuple[str, Any]]) -> None:
    if not rows:
        return
    async with connection.cursor() as cur:
        await cur.executemany(
            "update business_compute_jobs set not_before=%s where job_id=%s",
            [(not_before, job_id) for job_id, not_before in rows],
        )
    await connection.commit()


async def _run_target_worker(
    connection: Any,
    *,
    job_id: str,
    job_type: str,
    worker_id: str,
    handlers: dict[str, Any],
) -> Any:
    deferred = await _defer_other_ready(connection, job_id)
    try:
        response = await run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id=worker_id,
            lease_seconds=30,
            retry_delay_seconds=0,
            handlers=handlers,
            target_job_id=job_id,
            bypass_terminal_gate=True,
        )
        return _one_worker_item(response, job_id=job_id, job_type=job_type)
    finally:
        await _restore_deferred(connection, deferred)


async def _defer_unfinished(connection: Any, job_id: str) -> None:
    """Keep one red receipt from contaminating later matrix entries."""
    await connection.rollback()
    async with connection.cursor() as cur:
        await cur.execute(
            """update business_compute_jobs set not_before=now()+interval '1 day'
            where job_id=%s and status in ('queued','failed')""",
            (job_id,),
        )
    await connection.commit()


def _one_worker_item(response: Any, *, job_id: str, job_type: str) -> Any:
    items = list(response.items)
    if len(items) != 1:
        raise JobTerminalError("job_worker_attempt_count_invalid")
    item = items[0]
    if str(item.job_id) != job_id or str(item.job_type) != job_type:
        raise JobTerminalError("job_worker_claimed_unexpected_row")
    return item


async def _success_receipt(
    scenario: Scenario,
    http: Any,
    connection: Any,
    fixture: dict[str, Any],
    *,
    run_id: str,
) -> dict[str, Any]:
    job_type = str(fixture["job_type"])
    job_id = _queue_job(http, scenario, fixture, key=f"{run_id}:success:{job_type}")
    await _prepare_queued_job(connection, fixture=fixture, job_id=job_id)
    succeeded = False
    try:
        await _make_ready(connection, job_id)
        item = await _run_target_worker(
            connection,
            job_id=job_id,
            job_type=job_type,
            worker_id=f"authority-success-{job_type}",
            handlers=PERSISTED_OUTPUT_HANDLERS,
        )
        row = await _job_row(connection, job_id)
        audit_verified = bool(
            row.get("audit_id")
            and row.get("audit_id") == row.get("mutation_audit_id")
            and row.get("mutation_operation") == "start"
            and row.get("mutation_entity_type") == "compute_job"
            and row.get("mutation_entity_id") == job_id
        )
        output_revision = int(row.get("output_revision") or 0)
        actual = {
            "worker_status": item.status,
            "postgres_status": row.get("status"),
            "attempts": int(row.get("attempts") or 0),
            "output_revision": output_revision,
            "started_at_present": bool(row.get("started_at")),
            "heartbeat_at_present": bool(row.get("heartbeat_at")),
            "finished_at_present": bool(row.get("finished_at")),
            "audit_verified": audit_verified,
        }
        predicates = {
            "worker_status_succeeded": actual["worker_status"] == "succeeded",
            "postgres_status_succeeded": actual["postgres_status"] == "succeeded",
            "attempts_at_least": actual["attempts"] >= 1,
            "output_revision_at_least": actual["output_revision"] >= 1,
            "started_at_present": actual["started_at_present"],
            "heartbeat_at_present": actual["heartbeat_at_present"],
            "finished_at_present": actual["finished_at_present"],
            "audit_verified": actual["audit_verified"],
        }
        succeeded = all(predicates.values())
        if not succeeded:
            raise JobTerminalError(
                "job_success_receipt_incomplete",
                diagnostic={
                    "item": f"job:{job_type}:success",
                    "field": "success_receipt_predicates",
                    "expected": {
                        "worker_status": "succeeded",
                        "postgres_status": "succeeded",
                        "attempts_at_least": 1,
                        "output_revision_at_least": 1,
                        "started_at_present": True,
                        "heartbeat_at_present": True,
                        "finished_at_present": True,
                        "audit_verified": True,
                    },
                    "actual": actual,
                    "failed_predicates": [
                        name for name, passed in predicates.items() if not passed
                    ],
                    "provenance": {
                        "worker": "_run_target_worker.item",
                        "postgres": "_job_row",
                    },
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_authority_job_receipts.py:_success_receipt"
                ),
            )
        return {
            "job_id": job_id,
            "status": "succeeded",
            "attempts": int(row["attempts"]),
            "output_revision": output_revision,
            "lease_verified": True,
            "audit_verified": True,
        }
    finally:
        if not succeeded:
            await _defer_unfinished(connection, job_id)


async def _fault_receipt(
    scenario: Scenario,
    http: Any,
    connection: Any,
    fixture: dict[str, Any],
    *,
    run_id: str,
) -> dict[str, Any]:
    job_type = str(fixture["job_type"])
    job_id = _queue_job(http, scenario, fixture, key=f"{run_id}:fault:{job_type}")
    await _prepare_queued_job(connection, fixture=fixture, job_id=job_id)
    await _make_ready(connection, job_id)
    queued = await _job_row(connection, job_id)
    max_attempts = int(queued.get("max_attempts") or 0)
    if not 2 <= max_attempts <= 10:
        await _defer_unfinished(connection, job_id)
        raise JobTerminalError(
            "job_retry_budget_invalid",
            diagnostic={
                "item": f"job:{job_type}:fault",
                "field": "max_attempts",
                "expected": {"minimum": 2, "maximum": 10},
                "actual": max_attempts,
                "provenance": {"producer": "_fault_receipt", "source": "_job_row"},
                "blocked_by": [],
            },
            first_failure_code_location=(
                "scripts/phase9_authority_job_receipts.py:_fault_receipt"
            ),
        )
    lease_receipts: list[dict[str, Any]] = []
    durable_states: list[dict[str, Any]] = []

    async def deterministic_failure(cur: Any, job: dict[str, Any]) -> Any:
        await cur.execute(
            """select status,attempts,lease_owner,lease_token,lease_expires_at,
                      started_at,heartbeat_at
               from business_compute_jobs where job_id=%s""",
            (job_id,),
        )
        row = await cur.fetchone()
        current = dict(row) if row is not None else {}
        lease_verified = bool(
            current.get("status") == "running"
            and int(current.get("attempts") or 0) >= 1
            and current.get("lease_owner")
            and current.get("lease_token")
            and current.get("lease_expires_at")
            and current.get("started_at")
            and current.get("heartbeat_at")
        )
        lease_receipts.append(
            {
                "attempt": int(current.get("attempts") or 0),
                "status": str(current.get("status") or ""),
                "lease_verified": lease_verified,
            }
        )
        raise RuntimeError(f"{_FAULT_MARKER}:{job_type}")

    for expected_attempt in range(1, max_attempts + 1):
        item = await _run_target_worker(
            connection,
            job_id=job_id,
            job_type=job_type,
            worker_id=f"authority-fault-{job_type}-{expected_attempt}",
            handlers={job_type: deterministic_failure},
        )
        row = await _job_row(connection, job_id)
        expected_status = "dead" if expected_attempt == max_attempts else "failed"
        if (
            item.status != expected_status
            or row.get("status") != expected_status
            or int(row.get("attempts") or 0) != expected_attempt
            or _FAULT_MARKER not in str(row.get("last_error") or "")
        ):
            await _defer_unfinished(connection, job_id)
            raise JobTerminalError(
                "job_fault_receipt_incomplete",
                diagnostic={
                    "item": f"job:{job_type}:fault:attempt:{expected_attempt}",
                    "field": "fault_attempt_receipt",
                    "expected": {
                        "worker_status": expected_status,
                        "postgres_status": expected_status,
                        "attempts": expected_attempt,
                        "last_error_marker": _FAULT_MARKER,
                    },
                    "actual": {
                        "worker_status": item.status,
                        "postgres_status": row.get("status"),
                        "attempts": int(row.get("attempts") or 0),
                        "last_error_marker_present": (
                            _FAULT_MARKER in str(row.get("last_error") or "")
                        ),
                    },
                    "provenance": {
                        "worker": "_run_target_worker.item",
                        "postgres": "_job_row",
                    },
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_authority_job_receipts.py:_fault_receipt"
                ),
            )
        durable_states.append(
            {
                "attempt": expected_attempt,
                "status": expected_status,
                "last_error_verified": True,
            }
        )
        if expected_status == "failed":
            await _make_ready(connection, job_id)

    retry_verified = bool(
        len(durable_states) == max_attempts
        and [row["attempt"] for row in durable_states] == list(range(1, max_attempts + 1))
        and all(row["status"] == "failed" for row in durable_states[:-1])
    )
    dead_letter_verified = durable_states[-1]["status"] == "dead"
    lease_verified = bool(
        len(lease_receipts) == max_attempts
        and [row["attempt"] for row in lease_receipts] == list(range(1, max_attempts + 1))
        and all(row["lease_verified"] is True for row in lease_receipts)
    )
    if not (retry_verified and dead_letter_verified and lease_verified):
        raise JobTerminalError(
            "job_fault_receipt_incomplete",
            diagnostic={
                "item": f"job:{job_type}:fault",
                "field": "fault_receipt_predicates",
                "expected": {
                    "retry_verified": True,
                    "dead_letter_verified": True,
                    "lease_verified": True,
                },
                "actual": {
                    "retry_verified": retry_verified,
                    "dead_letter_verified": dead_letter_verified,
                    "lease_verified": lease_verified,
                },
                "provenance": {
                    "durable_states": "_fault_receipt.durable_states",
                    "lease_receipts": "_fault_receipt.lease_receipts",
                },
                "blocked_by": [],
            },
            first_failure_code_location=(
                "scripts/phase9_authority_job_receipts.py:_fault_receipt"
            ),
        )
    return {
        "job_id": job_id,
        "attempts": max_attempts,
        "max_attempts": max_attempts,
        "retry_verified": True,
        "dead_letter_verified": True,
        "lease_receipts": lease_receipts,
        "durable_states": durable_states,
    }


async def _execute_job(
    scenario: Scenario,
    http: Any,
    connection: Any,
    fixture: dict[str, Any],
    *,
    run_id: str,
    fixture_connection: Any | None = None,
) -> dict[str, Any]:
    job_type = str(fixture.get("job_type") or "").strip()
    setup_connection = fixture_connection or connection
    try:
        fixture = await _prepare_job_fixture(
            setup_connection,
            fixture,
            authority_project_id=str(getattr(scenario, "project_id", "") or ""),
        )
    except JobTerminalError as exc:
        await setup_connection.rollback()
        evidence = _job_red_evidence(
            f"job:{job_type}:prepare",
            exc,
            field="fixture_prepare",
            expected={"prepared": True},
            actual={"prepared": False, "error_code": exc.code},
            provenance={"producer": "_prepare_job_fixture", "job_type": job_type},
        )
        return {
            "job_type": job_type,
            "passed": False,
            "classification": "EVIDENCE_METHOD_RED",
            "error": evidence["stable_error_code"],
            "errors": [evidence],
        }
    except Exception as exc:
        await setup_connection.rollback()
        evidence = _job_red_evidence(
            f"job:{job_type}:prepare",
            exc,
            field="fixture_prepare",
            expected={"prepared": True},
            actual={"prepared": False, "error_type": type(exc).__name__},
            provenance={"producer": "_prepare_job_fixture", "job_type": job_type},
            stable_error_code="job_fixture_prepare_unexpected_error",
        )
        return {
            "job_type": job_type,
            "passed": False,
            "classification": "EVIDENCE_METHOD_RED",
            "error": evidence["stable_error_code"],
            "errors": [evidence],
        }
    row: dict[str, Any] = {"job_type": job_type}
    errors: list[dict[str, str]] = []
    try:
        row["success"] = await _success_receipt(
            scenario, http, connection, fixture, run_id=run_id
        )
    except JobTerminalError as exc:
        errors.append(
            _job_red_evidence(
                f"job:{job_type}:success",
                exc,
                field="success_receipt",
                expected={"status": "succeeded"},
                actual={"status": "failed", "error_code": exc.code},
                provenance={"producer": "_success_receipt", "job_type": job_type},
            )
        )
    except Exception as exc:
        errors.append(
            _job_red_evidence(
                f"job:{job_type}:success",
                exc,
                field="success_receipt",
                expected={"status": "succeeded"},
                actual={"status": "failed", "error_type": type(exc).__name__},
                provenance={"producer": "_success_receipt", "job_type": job_type},
            )
        )
    try:
        row["fault_probe"] = await _fault_receipt(
            scenario, http, connection, fixture, run_id=run_id
        )
    except JobTerminalError as exc:
        errors.append(
            _job_red_evidence(
                f"job:{job_type}:fault",
                exc,
                field="fault_receipt",
                expected={"retry_verified": True, "dead_letter_verified": True},
                actual={"status": "failed", "error_code": exc.code},
                provenance={"producer": "_fault_receipt", "job_type": job_type},
            )
        )
    except Exception as exc:
        errors.append(
            _job_red_evidence(
                f"job:{job_type}:fault",
                exc,
                field="fault_receipt",
                expected={"retry_verified": True, "dead_letter_verified": True},
                actual={"status": "failed", "error_type": type(exc).__name__},
                provenance={"producer": "_fault_receipt", "job_type": job_type},
            )
        )
    row["passed"] = not errors
    if errors:
        row.update(classification="EVIDENCE_METHOD_RED", errors=errors)
    return row


async def collect_job_matrix(
    scenario: Scenario,
    *,
    http: Any,
    connection: Any,
    fixture_connection: Any | None = None,
    run_id: str,
    job_timeout_seconds: float = _DEFAULT_JOB_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Execute every manifest job and collect the complete red/green batch."""
    receipts: list[dict[str, Any]] = []
    total = len(scenario.jobs)
    fixture_state: dict[str, Any] | None = None
    fixture_restoration: dict[str, Any] = {"verified": fixture_connection is None}
    await _acquire_worker_isolation(connection)
    try:
        if fixture_connection is not None:
            fixture_state = await _capture_job_fixture_state(
                fixture_connection,
                run_id=run_id,
            )
        for index, fixture in enumerate(scenario.jobs, start=1):
            job_type = str(fixture.get("job_type") or "")
            _emit_progress(
                job_type=job_type,
                phase="started",
                current=index,
                total=total,
            )
            try:
                execute_kwargs: dict[str, Any] = {"run_id": run_id}
                if fixture_connection is not None:
                    execute_kwargs["fixture_connection"] = fixture_connection
                row = await asyncio.wait_for(
                    _execute_job(
                        scenario,
                        http,
                        connection,
                        fixture,
                        **execute_kwargs,
                    ),
                    timeout=max(0.001, float(job_timeout_seconds)),
                )
            except TimeoutError:
                evidence = _job_red_evidence(
                    f"job:{job_type}",
                    JobTerminalError("job_terminal_timeout"),
                    field="job_terminal_completion",
                    expected={"completed_within_seconds": job_timeout_seconds},
                    actual={
                        "status": "timed_out",
                        "configured_timeout_seconds": job_timeout_seconds,
                    },
                    provenance={"producer": "collect_job_matrix", "job_type": job_type},
                    stable_error_code="job_terminal_timeout",
                )
                row = {
                    "job_type": job_type,
                    "passed": False,
                    "classification": "EVIDENCE_METHOD_RED",
                    "error": evidence["stable_error_code"],
                    "errors": [evidence],
                }
            except Exception as exc:
                evidence = _job_red_evidence(
                    f"job:{job_type}",
                    exc,
                    field="job_terminal_completion",
                    expected={"status": "completed"},
                    actual={"status": "failed", "error_type": type(exc).__name__},
                    provenance={"producer": "collect_job_matrix", "job_type": job_type},
                    stable_error_code="job_terminal_execution_failed",
                )
                row = {
                    "job_type": job_type,
                    "passed": False,
                    "classification": "EVIDENCE_METHOD_RED",
                    "error": evidence["stable_error_code"],
                    "errors": [evidence],
                }
            receipts.append(row)
            _emit_progress(
                job_type=job_type,
                phase="passed" if row.get("passed") else "failed",
                current=index,
                total=total,
            )
    finally:
        try:
            if fixture_connection is not None and fixture_state is not None:
                fixture_restoration = await _restore_job_fixture_state(
                    fixture_connection,
                    fixture_state,
                    run_id=run_id,
                )
        finally:
            await _release_worker_isolation(connection)
    return {
        "schema": SCHEMA,
        "binding": dict(scenario.binding),
        "summary": verify_job_matrix(receipts),
        "fixture_restoration": fixture_restoration,
        "receipts": receipts,
    }


async def _acquire_worker_isolation(connection: Any) -> None:
    async with connection.cursor() as cur:
        await cur.execute("select pg_advisory_lock(%s)", (TERMINAL_JOB_RECEIPT_LOCK,))
    await connection.commit()


async def _release_worker_isolation(connection: Any) -> None:
    await connection.rollback()
    async with connection.cursor() as cur:
        await cur.execute("select pg_advisory_unlock(%s)", (TERMINAL_JOB_RECEIPT_LOCK,))
    await connection.commit()


def _emit_progress(*, job_type: str, phase: str, current: int, total: int) -> None:
    """Emit only stable non-secret progress fields for bounded terminal runs."""
    print(
        json.dumps(
            {
                "schema": "costflow.authority_job_progress.v1",
                "job_type": job_type,
                "phase": phase,
                "current": current,
                "total": total,
            },
            sort_keys=True,
        ),
        flush=True,
    )


def _database_name(dsn: str) -> str:
    return urllib.parse.unquote(urllib.parse.urlsplit(dsn).path.lstrip("/"))


def _cleanup_dsn(runtime_dsn: str) -> str:
    last: TerminalCredentialError | None = None
    for prefix in ("costflow_staging", "costflow_semantic_"):
        try:
            cleanup = load_terminal_dsn(
                dsn_env=_CLEANUP_DSN_ENV,
                database_prefix=prefix,
            ).value()
            break
        except TerminalCredentialError as exc:
            last = exc
    else:
        raise JobTerminalError(
            str((last or TerminalCredentialError("cleanup_dsn_missing")).code)
        ) from None
    runtime_database = _database_name(runtime_dsn)
    cleanup_database = _database_name(cleanup)
    if not runtime_database or cleanup_database != runtime_database:
        raise JobTerminalError(
            "cleanup_database_mismatch",
            diagnostic={
                "item": "job_fixture_owner_connection",
                "field": "database",
                "expected": runtime_database,
                "actual": cleanup_database,
                "provenance": {
                    "expected": "scenario.runtime.dsn_env",
                    "actual": _CLEANUP_DSN_ENV,
                },
                "blocked_by": [],
            },
            first_failure_code_location=(
                "scripts/phase9_authority_job_receipts.py:_cleanup_dsn"
            ),
        )
    return cleanup


async def _run(
    scenario_path: Path,
    output: Path,
    *,
    job_timeout_seconds: float = _DEFAULT_JOB_TIMEOUT_SECONDS,
) -> bool:
    try:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover - terminal environment gate
        raise JobTerminalError("psycopg_unavailable") from exc
    scenario = load_scenario(
        scenario_path,
        database_prefixes=("costflow_staging", "costflow_semantic_"),
    )
    try:
        connection = await AsyncConnection.connect(scenario.dsn, row_factory=dict_row)
    except Exception:
        raise JobTerminalError("staging_postgres_connection_failed") from None
    cleanup_dsn = _cleanup_dsn(scenario.dsn)
    try:
        fixture_connection = await AsyncConnection.connect(
            cleanup_dsn,
            row_factory=dict_row,
        )
    except Exception:
        await connection.close()
        raise JobTerminalError("cleanup_postgres_connection_failed") from None
    try:
        payload = await collect_job_matrix(
            scenario,
            http=RealHttp(scenario.api_url),
            connection=connection,
            fixture_connection=fixture_connection,
            run_id=f"authority-jobs-{scenario.binding['commit'][:8]}-{int(time.time())}",
            job_timeout_seconds=job_timeout_seconds,
        )
    finally:
        await fixture_connection.close()
        await connection.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return bool(payload["summary"]["ready"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--job-timeout-seconds",
        type=float,
        default=_DEFAULT_JOB_TIMEOUT_SECONDS,
    )
    args = parser.parse_args(argv)
    try:
        if os.name == "nt":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        return (
            0
            if asyncio.run(
                _run(
                    args.scenario,
                    args.output,
                    job_timeout_seconds=args.job_timeout_seconds,
                )
            )
            else 1
        )
    except Exception as exc:
        print(json.dumps(safe_error_payload(exc), sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
