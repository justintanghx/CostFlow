"""Real PostgreSQL reviewed-contract preview/apply acceptance.

Only the official network capture is replaced by synthetic source records. The
parser, durable lifecycle, target checks, transaction, bindings and receipts are
real. These tests do not establish official Lark connectivity or UI publication.
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest
from psycopg import Connection, conninfo, sql
from psycopg.rows import dict_row

from business_api import reviewed_contract_import as reviewed
from business_api.file_imports import ParsedImportFile, apply_business_file_import
from business_api.impact import ImpactGraph
from business_api.import_lifecycle import PostgresImportLifecycleStore
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.reviewed_contract_source import source_digest
from business_api.secure_file_imports import ImportRequest, SecureImportService
from costflow.services.contract_index import _is_signed
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn
pytestmark = [
    pytest.mark.gate_c,
    pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True),
]


@pytest.fixture
def reviewed_dsn(postgres_dsn):
    """Add only retained production tables omitted by the general fixture.

    Binding DDL is transcribed from the retained 092_api_atomic_batches.sql,
    100_api_source_set_ownership.sql and 103_api_business_source_origins.sql.
    It is scoped to postgres_dsn's random schema and is not a product migration.
    """
    with Connection.connect(postgres_dsn) as runtime:
        schema = runtime.execute("select current_schema()").fetchone()[0]
    assert schema.startswith("costflow_lane_a_")
    admin_dsn = conninfo.make_conninfo(
        os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
        options=f"-c search_path={schema}",
    )
    with Connection.connect(admin_dsn) as admin:
        for migration in (
            "020_secure_file_import_runs.sql", "023_import_lifecycle.sql",
            "024_import_lifecycle_payload.sql",
        ):
            admin.execute(Path("business_api/sql", migration).read_text(
                encoding="utf-8").replace("public.", f'"{schema}".'))
        admin.execute("""
            create table business_api_entity_bindings (
                org_id text not null check(org_id='local'),
                entity_type text not null check(entity_type in
                    ('project_master','vendor_master','contract_ledger','project_budget')),
                provider_key text not null check(provider_key ~ '^[0-9a-f]{64}$'),
                provider_identity jsonb not null,
                entity_id text not null,
                source_values jsonb not null default '{}',
                effective_values jsonb not null default '{}',
                manual_values jsonb not null default '{}',
                aliases jsonb not null default '[]',
                revision bigint not null default 1,
                api_created boolean,
                source_active boolean not null default true,
                suspended_by uuid,
                suspended_revision bigint,
                source_origin jsonb,
                primary key(org_id,entity_type,provider_key),
                unique(org_id,entity_type,entity_id),
                constraint api_business_origin_bound check(source_origin is null or
                    (jsonb_typeof(source_origin)='object' and octet_length(source_origin::text)<=2048))
            );
            alter table business_api_entity_bindings enable row level security;
            revoke all on business_api_entity_bindings from public,costflow_business;
            grant select,insert,update on business_api_entity_bindings to costflow_business;
            create policy api_bindings_local on business_api_entity_bindings
                for all to costflow_business using(org_id='local') with check(org_id='local');
        """)
    return postgres_dsn


def _state(dsn):
    """The whole affected business state, including job/dependency identities."""
    tables = (
        "cloud_contract_ledger", "cloud_contract_ledger_lines",
        "business_api_entity_bindings", "business_mutations", "business_compute_jobs",
        "business_revisions", "business_dependency_revisions",
    )
    with Connection.connect(dsn, row_factory=dict_row) as conn:
        return {
            name: [row["value"] for row in conn.execute(sql.SQL(
                "select to_jsonb(t) as value from {} t order by to_jsonb(t)::text"
            ).format(sql.Identifier(name))).fetchall()]
            for name in tables
        }


def _lifecycle(dsn, run_id):
    with Connection.connect(dsn, row_factory=dict_row) as conn:
        return dict(conn.execute(
            "select * from file_import_runs where run_id=%s", (run_id,),
        ).fetchone())


def _seed_manifest(dsn, monkeypatch, *, count=1, old_target=False):
    rows = []
    with Connection.connect(dsn) as conn:
        conn.execute("insert into cloud_cost_code_dict(org_id,code,description,revision) "
                     "values('local','06-11-0000','Framing',4)")
        for index in range(1, count + 1):
            project, vendor = f"reviewed-project-{index}", f"reviewed-vendor-{index}"
            address, vendor_name = f"{120 + index} Test Street", f"Synthetic Vendor {index}"
            conn.execute("insert into cloud_project_master(org_id,project_id,project_name,revision) "
                         "values('local',%s,%s,2)", (project, address))
            conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name,revision) "
                         "values('local',%s,%s,3)", (vendor, vendor_name))
            amount = f"{12000 + index}.25"
            record_id = f"recSynthetic{index}"
            rows.append({
                "source_identity": [*reviewed.SOURCE_SCOPE, record_id],
                "source_record": {"record_id": record_id, "fields": {
                    "Awarded": True, "Awarded Bidder": vendor_name, "PROJECT": address,
                    "Description": [{"text": address, "type": "text"}],
                    "Cost Code": [{"text": "06-11-0000", "type": "text"}],
                    "Negotiated / Final Amount": float(amount), "Bid Amount": 9000,
                    "Trade/Materials Needed": ["Framing", "Framing Labor", "Framing Material"],
                    "Parent items": {},
                }},
                "project_id": project, "project_name": address, "project_revision": 2,
                "vendor_id": vendor, "vendor_name": vendor_name, "vendor_revision": 3,
                "cost_code": "06-11-0000", "cost_code_revision": 4,
                "final_amount": amount, "currency": "USD",
                "expected_target_project_hash": "",
            })
        if old_target:
            conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,vendor_id,"
                         "vendor_name,contract_name,contract_amount,revision,raw_json) "
                         "values('old-head','local',%s,'old-vendor','Unrelated Vendor',"
                         "'Existing unrelated work',77,1,%s)",
                         (rows[-1]["project_id"], '{"user_edited":false}'))
            conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,"
                         "project_id,scope_cost_code,split_amount,revision,raw_json) "
                         "values('old-line','local','old-head',%s,'09-60-0000',77,1,%s)",
                         (rows[-1]["project_id"], '{"user_edited":false}'))

    async def snapshots():
        repository = PostgresBusinessRepository(dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for row in rows:
                        snapshot = await reviewed.load_project_snapshot(
                            cur, org_id="local", project_id=row["project_id"],
                        )
                        row["expected_target_project_hash"] = reviewed.target_project_hash(snapshot)
        finally:
            await repository._pool.close()

    _run_async(snapshots())
    source = {"records": [deepcopy(row["source_record"]) for row in rows], "calls": 0}

    async def synthetic_capture():
        source["calls"] += 1
        return deepcopy(source["records"]), {
            "provider_total": len(source["records"]), "unique_count": len(source["records"]),
            "duplicate_count": 0, "awarded_count": len(source["records"]),
            "synthetic_test_capture": True,
        }

    monkeypatch.setattr("business_api.reviewed_contract_source._capture_current_source", synthetic_capture)
    manifest = {"schema": reviewed.SCHEMA,
                "source_snapshot_sha256": source_digest(source["records"]), "rows": rows}
    return manifest, source


@asynccontextmanager
async def _service(dsn, manifest, *, key="reviewed-contract-test"):
    repository = PostgresBusinessRepository(dsn)
    lifecycle = PostgresImportLifecycleStore(dsn, connection_pool=repository._pool)
    user = UserContext(user_id="reviewed-import-user", org_id="local", role="super_admin")
    request = ImportRequest(
        import_type="contract_ledger", filename="reviewed-contracts.json", org_id="local",
        project_ids=tuple(sorted({row["project_id"] for row in manifest["rows"]})),
        actor_session_id="reviewed-import-session", idempotency_key=key,
        operation_id="reviewed-import-operation", diagnostics_id="reviewed-import-diagnostics",
    )

    async def current_revision(_request):
        return await repository.source_revision(source_kind="file_import", source_key="contract_ledger")

    service = SecureImportService(repository=repository, org_id="local",
                                  lifecycle_store=lifecycle, current_revision=current_revision)

    async def apply(parsed, run, idempotency_key):
        return await apply_business_file_import(
            repository, parsed, user=user, impact=ImpactGraph().resolve("import", "contract_ledger"),
            operation_id=run.request.operation_id, diagnostics_id=run.request.diagnostics_id,
            idempotency_key=idempotency_key, actor_session_id=run.request.actor_session_id,
            base_revision=run.request.base_revision,
        )

    async def preview():
        async def stream():
            yield json.dumps(manifest, ensure_ascii=False).encode("utf-8")
        return await service.preview_async_stream(user=user, request=request, stream=stream(), apply=apply)

    async def confirm(previewed):
        return await service.confirm(run_id=previewed["run_id"], token=previewed["preview_token"],
                                     base_revision=0, user=user, org_id="local", apply=apply)

    try:
        yield preview, confirm, repository, user
    finally:
        await repository._pool.close()


def test_real_pg_shared_document_holds_total_and_imports_different_document(reviewed_dsn, monkeypatch):
    manifest, source = _seed_manifest(reviewed_dsn, monkeypatch, count=3)
    manifest["schema"] = reviewed.SCHEMA_V2
    for number, row in enumerate(manifest["rows"], 1):
        amount = "100.00" if number != 2 else "200.00"
        row["source_record"]["fields"]["Negotiated / Final Amount"] = float(amount)
        document = "shared-contract" if number < 3 else "different-contract"
        row["source_record"]["fields"]["Contract"] = [{"file_token": document}]
        row.update(contract_amount=amount, amount_field="Negotiated / Final Amount", vendor_field="Awarded Bidder",
                   allocations=[], expected_target_ledger_hash=reviewed.target_project_hash({
                       "heads": [], "lines": [], "overrides": []}))
        for key in ("final_amount", "cost_code", "cost_code_revision", "expected_target_project_hash"):
            row.pop(key)
    source["records"] = [deepcopy(row["source_record"]) for row in manifest["rows"]]
    manifest["source_snapshot_sha256"] = source_digest(source["records"])

    async def capture(*, complete=False):
        assert complete is True
        return deepcopy(source["records"]), {"provider_total": 3, "unique_count": 3, "duplicate_count": 0,
                                            "awarded_count": 3, "synthetic_test_capture": True}

    monkeypatch.setattr("business_api.reviewed_contract_source._capture_current_source", capture)

    async def scenario():
        async with _service(reviewed_dsn, manifest) as (preview, confirm, _repository, _user):
            previewed = await preview()
            review = previewed["report"]["reviewed_contract_import"]
            assert (review["new_count"], review["conflict_count"]) == (1, 2)
            assert {item["reason"] for item in review["conflicts"]} == {
                "source_shared_contract_document_grain_requires_review"}
            return await confirm(previewed)

    result = _run_async(scenario())
    state = _state(reviewed_dsn)
    parsed = reviewed.parse_reviewed_contract_manifest(manifest)
    assert result["rows_imported"] == 1 and result["created_contract_ids"] == [parsed[2]["contract_id"]]
    assert len(result["conflicts"]) == 2 and result["created_line_ids"] == []
    head, = state["cloud_contract_ledger"]
    assert not state["business_api_entity_bindings"]
    assert head["id"] == parsed[2]["contract_id"]
    assert json.loads(head["raw_json"])["source_identity"] == parsed[2]["source_identity"]
    assert Decimal(str(head["contract_amount"])) == Decimal("100.00")
    assert len(state["business_mutations"]) == 1 and len(state["business_compute_jobs"]) == 2


def test_real_pg_preview_confirm_inserts_one_head_line_and_binding(reviewed_dsn, monkeypatch):
    manifest, source = _seed_manifest(reviewed_dsn, monkeypatch)
    initial = _state(reviewed_dsn)

    async def scenario():
        async with _service(reviewed_dsn, manifest) as (preview, confirm, _repository, _user):
            previewed = await preview()
            assert previewed["status"] == "awaiting_confirmation"
            assert previewed["report"]["reviewed_contract_import"]["new_count"] == 1
            assert _state(reviewed_dsn) == initial, "preview must not mutate business state"
            pending = _lifecycle(reviewed_dsn, previewed["run_id"])
            assert pending["parsed_state"]["source_kind"] == "reviewed_lark_contracts"
            assert bytes(pending["upload_payload"]) == json.dumps(manifest, ensure_ascii=False).encode()
            result = await confirm(previewed)
            assert result["rows_imported"] == 1
            assert result["publication_mode"] == "reviewed_subset_append_only"
            saved = _lifecycle(reviewed_dsn, previewed["run_id"])
            assert saved["status"] == "succeeded" and saved["apply_attempt_count"] == 1
            assert saved["result"] == result
            return result

    result = _run_async(scenario())
    state = _state(reviewed_dsn)
    head, = state["cloud_contract_ledger"]
    line, = state["cloud_contract_ledger_lines"]
    binding, = state["business_api_entity_bindings"]
    assert head["id"] == line["contract_id"] == binding["entity_id"] == result["created_contract_ids"][0]
    assert result["created_line_ids"] == [line["id"]]
    assert Decimal(str(head["contract_amount"])) == Decimal(str(line["split_amount"])) == Decimal("12001.25")
    assert line["scope_cost_code"] == "06-11-0000"
    assert _is_signed(head["award_status"]), "awarded imports must enter the existing signed-contract index"
    assert head["award_status"] == "中标" and head["revision"] == line["revision"] == 1
    assert line["project_id"] == manifest["rows"][0]["project_id"]
    parsed_row = reviewed.parse_reviewed_contract_manifest(manifest)[0]
    assert binding["provider_key"] == parsed_row["provider_key"]
    assert binding["provider_identity"] == manifest["rows"][0]["source_identity"]
    assert binding["api_created"] is True and binding["source_active"] is True
    assert binding["manual_values"] == {} and binding["source_values"] == binding["effective_values"]
    assert binding["aliases"] == [] and binding["revision"] == 1
    assert binding["source_origin"] == {
        "source": "sfh_contracts", "hash": manifest["source_snapshot_sha256"],
        "record_hash": parsed_row["source_record_sha256"], "mode": "reviewed_subset",
    }
    assert json.loads(head["raw_json"])["source_record"] == manifest["rows"][0]["source_record"]
    assert source["calls"] == 2, "preview and first apply independently recapture the source"
    assert len(state["business_compute_jobs"]) == 2
    assert {job["job_type"] for job in state["business_compute_jobs"]} == {
        "recalculate_contract_rollups", "recalculate_project_rollups",
    }
    assert {job["job_id"] for job in result["queued_jobs"]} == {
        job["job_id"] for job in state["business_compute_jobs"]
    }
    assert all(job["project_ids"] == [manifest["rows"][0]["project_id"]]
               for job in state["business_compute_jobs"])
    revisions = {row["entity_key"]: row["revision"] for row in state["business_revisions"]}
    assert revisions["file_import:contract_ledger"] == 1
    assert revisions["contract_ledger:" + head["id"]] == 1
    assert revisions["contract_ledger_line:" + line["id"]] == 1
    assert state["business_dependency_revisions"]


@pytest.mark.parametrize("intervening_change", ["manual_line", "soft_deleted_head"])
def test_real_pg_stale_target_rejects_entire_two_record_batch(reviewed_dsn, monkeypatch, intervening_change):
    manifest, _source = _seed_manifest(reviewed_dsn, monkeypatch, count=2, old_target=True)

    async def scenario():
        async with _service(reviewed_dsn, manifest) as (preview, confirm, _repository, _user):
            previewed = await preview()
            with Connection.connect(reviewed_dsn) as conn:
                if intervening_change == "manual_line":
                    conn.execute("update cloud_contract_ledger_lines set split_amount=78,revision=revision+1,"
                                 "raw_json=%s where id='old-line'", ('{"user_edited":true}',))
                else:
                    conn.execute("update cloud_contract_ledger set is_deleted=1,deleted_at='test-deletion',"
                                 "revision=revision+1 where id='old-head'")
            changed = _state(reviewed_dsn)
            with pytest.raises(ValueError, match="reviewed_contract_target_changed"):
                await confirm(previewed)
            assert _state(reviewed_dsn) == changed, "stale apply must preserve manual/deleted state and write no subset"
            failed = _lifecycle(reviewed_dsn, previewed["run_id"])
            assert failed["status"] == "failed" and failed["apply_attempt_count"] == 1
            assert not changed["business_api_entity_bindings"]
            assert len(changed["cloud_contract_ledger"]) == len(changed["cloud_contract_ledger_lines"]) == 1

    _run_async(scenario())


def test_real_pg_same_idempotency_recovers_receipt_without_business_or_job_changes(reviewed_dsn, monkeypatch):
    manifest, source = _seed_manifest(reviewed_dsn, monkeypatch)

    async def scenario():
        async with _service(reviewed_dsn, manifest) as (preview, confirm, _repository, _user):
            previewed = await preview()
            receipt = await confirm(previewed)
        committed = _state(reviewed_dsn)
        source["records"][0]["fields"]["Negotiated / Final Amount"] = 99999
        calls = source["calls"]
        async with _service(reviewed_dsn, manifest) as (preview, confirm, repository, user):
            assert await confirm(previewed) == receipt
            uploaded_again = await preview()
            assert uploaded_again["run_id"] == previewed["run_id"]
            assert all(uploaded_again[key] == value for key, value in receipt.items())
            # Also exercise business-receipt recovery below the lifecycle. This
            # is the committed-transaction/reply-loss recovery boundary.
            persisted = _lifecycle(reviewed_dsn, previewed["run_id"])
            recovered = await apply_business_file_import(
                repository, ParsedImportFile(**persisted["parsed_state"]), user=user,
                impact=ImpactGraph().resolve("import", "contract_ledger"),
                operation_id="recovery-operation", diagnostics_id="recovery-diagnostics",
                idempotency_key="reviewed-contract-test", actor_session_id="reviewed-import-session",
                base_revision=0,
            )
            assert recovered == receipt
        assert source["calls"] == calls, "committed receipt recovery must not recapture or reapply"
        assert _state(reviewed_dsn) == committed, "replay must not duplicate heads, lines, jobs, audits or revisions"
        assert _lifecycle(reviewed_dsn, previewed["run_id"])["apply_attempt_count"] == 1

    _run_async(scenario())


def test_real_pg_changed_source_rejects_confirm_without_business_writes(reviewed_dsn, monkeypatch):
    manifest, source = _seed_manifest(reviewed_dsn, monkeypatch, count=2)
    manifest["rows"] = manifest["rows"][:1]

    async def scenario():
        async with _service(reviewed_dsn, manifest) as (preview, confirm, _repository, _user):
            previewed = await preview()
            before = _state(reviewed_dsn)
            # An unselected awarded row changes: the complete capture must be
            # revalidated, not only the selected record pasted into the upload.
            source["records"][1]["fields"]["Negotiated / Final Amount"] = 55555
            with pytest.raises(ValueError, match="reviewed_contract_source_changed_repreview_required"):
                await confirm(previewed)
            assert _state(reviewed_dsn) == before
            assert _lifecycle(reviewed_dsn, previewed["run_id"])["status"] == "failed"

    _run_async(scenario())
