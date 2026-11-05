"""Real restricted-login correction transactions in a disposable local schema.

Source/audit evidence is synthetic. PostgreSQL authentication, SQL, rollback,
events, revisions and job receipts are real; this is not production acceptance.
"""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from psycopg import Connection, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from business_api import reviewed_contract_correction as correction
from business_api.impact import ImpactGraph
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.reviewed_contract_import import (
    digest,
    parse_reviewed_contract_manifest,
    target_project_hash,
)
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_reviewed_contract_import import registration_manifest
from tests.test_reviewed_contract_import_postgres import reviewed_dsn as _reviewed_dsn
from tests.test_server_database_principal import principal_dsn as _principal_dsn

postgres_dsn = _postgres_dsn
reviewed_dsn = _reviewed_dsn
principal_dsn = _principal_dsn
pytestmark = [pytest.mark.gate_c, pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)]


def _snapshot(conn):
    return {key: [dict(row) for row in conn.execute(f"select * from {table}")]
            for key, table in (("heads", "cloud_contract_ledger"), ("lines", "cloud_contract_ledger_lines"),
                               ("overrides", "cloud_contract_row_overrides"))}


def _state(dsn):
    tables = ("cloud_contract_ledger", "cloud_contract_ledger_lines", "cloud_contract_row_overrides",
              "business_mutations", "business_revisions", "business_dependency_revisions",
              "business_compute_jobs", "business_change_events")
    with Connection.connect(dsn, row_factory=dict_row) as conn:
        return {name: [row["value"] for row in conn.execute(sql.SQL(
            "select to_jsonb(t) as value from {} t order by to_jsonb(t)::text").format(sql.Identifier(name)))]
                for name in tables}


def _seed(dsn):
    manifest = registration_manifest()
    first = manifest["rows"][0]
    first["source_identity"][-1] = first["source_record"]["record_id"] = "recvaj91f21LyO"
    second = deepcopy(first)
    second["source_identity"][-1] = second["source_record"]["record_id"] = "recvbak4jCz2dI"
    second.update(project_id="test-project", project_name="123 Test Street", project_revision=1,
                  contract_amount="120.00", amount_field="Negotiated / Final Amount",
                  allocations=[{"cost_code": "06-11-0000", "cost_code_revision": 1, "split_amount": "120.00"}])
    second["source_record"]["fields"].update({"PROJECT": "123 Test Street", "Cost Code": "06-11-0000",
                                             "Negotiated / Final Amount": 120})
    manifest["rows"] = [first, second]
    rows = parse_reviewed_contract_manifest(manifest)
    mappings = []
    with Connection.connect(dsn, row_factory=dict_row) as conn:
        for row in rows:
            source = row["source_record"]["record_id"]
            new_id, old_id = correction.REVIEWED_IDENTITIES[source]
            assert row["contract_id"] == new_id
            raw = {"source_identity": row["source_identity"], "source_record": row["source_record"],
                   "source_record_sha256": row["source_record_sha256"], "source_snapshot_sha256": row["source_snapshot_sha256"],
                   "source_provider_key": row["provider_key"], "source_binding_mode": "contract_raw_and_mutation_audit",
                   "user_edited": False}
            conn.execute("""insert into cloud_contract_ledger(id,org_id,contract_name,vendor_id,vendor_name,
                project_id,contract_amount,revision,is_deleted,raw_json) values(%s,'local',%s,%s,%s,%s,%s,1,0,%s)""",
                         (new_id, row["contract_name"], row["vendor_id"], row["vendor_name"], row["project_id"],
                          row["final_amount"], json.dumps(raw)))
            conn.execute("""insert into cloud_contract_ledger(id,org_id,contract_name,project_id,contract_amount,
                revision,is_deleted,raw_json) values(%s,'local','Retained historical contract','',120,8,0,'{}')""", (old_id,))
            if row["line_id"]:
                conn.execute("""insert into cloud_contract_ledger_lines(id,org_id,contract_id,scope_cost_code,
                    split_amount,project_id,revision,is_deleted,raw_json) values(%s,'local',%s,%s,%s,%s,1,0,%s)""",
                             (row["line_id"], new_id, row["cost_code"], row["final_amount"], row["project_id"],
                              json.dumps({"source_identity": row["source_identity"], "user_edited": False})))
            mappings.append({"source_record_id": source, "contract_id": new_id, "provider_key": row["provider_key"],
                             "source_record_sha256": row["source_record_sha256"]})
        receipt = {"audit_id": correction.ORIGINAL_AUDIT_ID, "operation_id": correction.ORIGINAL_OPERATION_ID,
                   "created_contract_ids": [row["contract_id"] for row in rows],
                   "created_line_ids": [row["line_id"] for row in rows if row["line_id"]],
                   "source_snapshot_sha256": rows[0]["source_snapshot_sha256"], "created_source_contracts": mappings}
        conn.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,
            client_mutation_id,actor_session_id,idempotency_key,operation,entity_type,entity_id,
            base_revision,revision,guard_revisions,payload,impact)
            values(%s,%s,'fixture','postgres-role:costflow_business','fixture','fixture','fixture','fixture',
            'import','contract_ledger','contract_ledger',0,1,'{}',%s,'{}')""",
                     (correction.ORIGINAL_AUDIT_ID, correction.ORIGINAL_OPERATION_ID,
                      Jsonb({"reviewed_contract_result": receipt})))
        snapshot = _snapshot(conn)
    heads = {head["id"]: head for head in snapshot["heads"]}
    command = {"schema": correction.SCHEMA, "original_audit_id": correction.ORIGINAL_AUDIT_ID,
               "original_operation_id": correction.ORIGINAL_OPERATION_ID,
               "evidence_sha256": correction.CERTIFICATE_SHA256, "expected_ledger_hash": target_project_hash(snapshot),
               "items": []}
    for row in rows:
        source = row["source_record"]["record_id"]
        new_id, old_id = correction.REVIEWED_IDENTITIES[source]
        command["items"].append({"source_record_id": source, "contract_id": new_id, "retained_contract_id": old_id,
                                 "head_sha256": digest(heads[new_id]), "line_sha256": {
                                     line["id"]: digest(line) for line in snapshot["lines"] if line["contract_id"] == new_id},
                                 "retained_snapshot_sha256": digest({"head": heads[old_id], "lines": []})})
    return rows, command


def _app(dsn):
    return SimpleNamespace(state=SimpleNamespace(repository=PostgresBusinessRepository(dsn), impact_graph=ImpactGraph()))


def test_correction_real_transaction_keeps_old_and_replays_without_extra_work(principal_dsn):
    rows, command = _seed(principal_dsn)
    before = _state(principal_dsn)

    async def scenario():
        app = _app(principal_dsn)
        try:
            first = await correction.correct_reviewed_contracts_via_existing_app_state(app, command=command, original_rows=rows)
            committed = _state(principal_dsn)
            second = await correction.correct_reviewed_contracts_via_existing_app_state(
                app, command=command, original_rows=rows, recover_only=True)
            assert first == second and _state(principal_dsn) == committed
            return first, committed
        finally:
            await app.state.repository._pool.close()

    receipt, state = _run_async(scenario())
    assert receipt["heads_soft_deleted"] == 2 and receipt["lines_soft_deleted"] == 1
    assert receipt["rows_imported"] == 0 and receipt["publication_status"] == "pending"
    assert len(state["business_compute_jobs"]) == 2
    assert len(state["business_change_events"]) == 3
    assert len(state["business_mutations"]) == 2
    audit = next(a for a in state["business_mutations"] if a["audit_id"] == receipt["audit_id"])
    assert audit["operation"] == "delete" and audit["user_id"] == "postgres-role:costflow_business"
    assert audit["payload"]["database_authority"]["current_user"] == "costflow_business"
    assert audit["actor_session_id"].startswith("postgres-backend:")
    old_ids = {item["retained_contract_id"] for item in command["items"]}
    assert [head for head in state["cloud_contract_ledger"] if head["id"] in old_ids] == [
        head for head in before["cloud_contract_ledger"] if head["id"] in old_ids]
    assert next(a for a in state["business_mutations"] if a["audit_id"] == correction.ORIGINAL_AUDIT_ID) == before["business_mutations"][0]
    assert all(row["revision"] == 2 and row["is_deleted"] == 1
               for row in state["cloud_contract_ledger"] if row["id"] not in old_ids)


def test_correction_late_job_failure_rolls_back_heads_events_audit_and_revisions(principal_dsn, monkeypatch):
    from business_api import file_imports

    rows, command = _seed(principal_dsn)
    before = _state(principal_dsn)
    original_queue = file_imports._queue_jobs

    async def fail_after_real_jobs(*args, **kwargs):
        await original_queue(*args, **kwargs)
        raise RuntimeError("synthetic_late_failure")

    monkeypatch.setattr(file_imports, "_queue_jobs", fail_after_real_jobs)

    async def scenario():
        app = _app(principal_dsn)
        try:
            with pytest.raises(RuntimeError, match="synthetic_late_failure"):
                await correction.correct_reviewed_contracts_via_existing_app_state(app, command=command, original_rows=rows)
        finally:
            await app.state.repository._pool.close()

    _run_async(scenario())
    assert _state(principal_dsn) == before


def test_correction_manual_revision_even_with_refreshed_hash_is_preserved(principal_dsn):
    rows, command = _seed(principal_dsn)
    item = command["items"][0]
    with Connection.connect(principal_dsn, row_factory=dict_row) as conn:
        conn.execute("update cloud_contract_ledger set revision=2,remark='manual edit' where id=%s", (item["contract_id"],))
        snapshot = _snapshot(conn)
        command["expected_ledger_hash"] = target_project_hash(snapshot)
        item["head_sha256"] = digest(next(head for head in snapshot["heads"] if head["id"] == item["contract_id"]))
    before = _state(principal_dsn)

    async def scenario():
        app = _app(principal_dsn)
        try:
            with pytest.raises(correction.CorrectionError, match="head_edited_or_deleted"):
                await correction.correct_reviewed_contracts_via_existing_app_state(app, command=command, original_rows=rows)
        finally:
            await app.state.repository._pool.close()

    _run_async(scenario())
    assert _state(principal_dsn) == before
