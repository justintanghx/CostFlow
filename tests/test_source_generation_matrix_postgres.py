"""Bounded real PG/API matrices. Synthetic auth, no desktop or production I/O."""
import asyncio
import json
import selectors
import socket
import threading
import time
import uuid
from contextlib import contextmanager

import pytest
from psycopg import connect, sql

from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_source_generation_lease_postgres import _install_refresh_schema, _refresh_test_admin

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.gate_c
HEADERS = {"Authorization": "Bearer user-1", "X-CostFlow-Client-Version": "2.4.7",
           "X-CostFlow-Actor-Session-Id": "session-1"}
TABLES = ("source_transactions", "source_import_batches", "business_revisions", "business_mutations",
          "business_compute_jobs", "business_change_events", "business_source_metadata",
          "business_source_refresh_heads", "business_source_refresh_runs",
          "business_source_content_fingerprints", "business_source_snapshot_manifests",
          "cloud_source_import_versions", "business_source_fingerprint_rows", "business_source_fingerprint_outputs")


def _app(dsn, coordinated=True, real_sessions=False):
    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.models import UserContext
    from business_api.postgres_repository import PostgresBusinessRepository
    from business_api.sessions import PostgresSessionChecker

    class Auth:
        async def user_from_bearer(self, token):
            return UserContext(user_id=token, role="viewer" if token == "viewer" else "super_admin",
                               org_id="other" if token == "foreign" else "local")

    repo = PostgresBusinessRepository(dsn)
    checker = PostgresSessionChecker(dsn, connection_pool=repo._pool) if real_sessions else None
    return create_app(Settings(lark_refresh_generations_enabled=coordinated),
                      auth_backend=Auth(), repository=repo, session_checker=checker)


def _begin(http, name):
    response = http.post("/source/refresh/begin", headers=HEADERS,
                         json={"source_key": "speed_lark", "begin_key": name})
    assert response.status_code == 200, response.text
    return response.json()


def _prepare(http, amount, *, lease=None, revision=0, submitted="2026-01-01", splits=None, raw_extra=None, manual=False):
    from costflow.services.source_delta import build_source_inventory, normalized_source_row
    from tests.test_lark_parent_identity_postgres import test_row

    capture = None
    if lease:
        capture = {key: lease[key] for key in ("run_id", "generation", "export_scope_id")}
        capture.update(artifact_sha256="a" * 64, artifact_bytes=20)
        revision = lease["base_revision"]
    row = test_row("matrix", amount=str(amount), submitted=submitted)
    if splits:
        from tests.test_leaf_flow_projection_jobs import _source_row
        row.update({k: v for k, v in _source_row().items()
                    if k not in {"source_key", "record_key", "source_batch_id", "revision", "amount", "flow_split_amount"}})
        row["flow_split_amount"] = splits
    if raw_extra:
        row["raw_json"] = json.dumps(json.loads(row["raw_json"]) | raw_extra)
    rows = [normalized_source_row(row)]
    inventory = build_source_inventory(rows, source_key="speed_lark", base_revision=revision,
                                       import_mode="incremental")
    if capture:
        inventory["capture"] = capture
    key = lease["commit_idempotency_key"] if lease else uuid.uuid4().hex
    actor = HEADERS | {"Idempotency-Key": key}
    if manual:
        actor["X-CostFlow-Lark-Import-Intent"] = "manual_file"
    checked = http.post("/source/inventory", headers=actor, json=inventory)
    assert checked.status_code == 200, checked.text
    needed = set(checked.json()["upload_record_keys"])
    assert needed <= {row["record_key"] for row in rows}
    body = dict(source_kind="source_rows", source_key="speed_lark", base_revision=revision,
                import_mode="incremental", client_import_id=key, inventory=inventory,
                rows=[row for row in rows if row["record_key"] in needed],
                inventory_hash=checked.json()["inventory_hash"],
                removed_record_keys=checked.json()["removed_record_keys"])
    if capture:
        body["capture"] = capture
    preview = http.post("/source/delta?preview=true", headers=actor, json=body | {"preview_only": True})
    assert preview.status_code == 200, preview.text
    return body | {"preview_hash": preview.json()["preview_hash"]}, actor


def _snapshot(dsn):
    with connect(dsn) as conn:
        return {table: conn.execute(sql.SQL("select to_jsonb(t) from {} t order by to_jsonb(t)::text")
                                    .format(sql.Identifier(table))).fetchall() for table in TABLES}


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_rls_and_untrusted_roles_cannot_read_or_write_refresh_state(postgres_dsn):
    from psycopg.errors import InsufficientPrivilege

    _install_refresh_schema(postgres_dsn)
    with _refresh_test_admin(postgres_dsn) as admin:
        schema = admin.execute("select current_schema()").fetchone()[0]
        admin.execute("insert into business_source_refresh_heads(org_id,source_key) values('other','speed_lark')")
        admin.execute(sql.SQL("grant usage on schema {} to anon,authenticated").format(sql.Identifier(schema)))
    with connect(postgres_dsn) as runtime:
        assert runtime.execute("select count(*) from business_source_refresh_heads").fetchone() == (0,)
        assert runtime.execute("update business_source_refresh_heads set lease_until=1 where org_id='other'").rowcount == 0
    with pytest.raises(InsufficientPrivilege), connect(postgres_dsn) as runtime:
        runtime.execute("insert into business_source_refresh_heads(org_id,source_key) values('other','payment_lark')")
    for role in ("anon", "authenticated"):
        with pytest.raises(InsufficientPrivilege), _refresh_test_admin(postgres_dsn) as admin:
            admin.execute(sql.SQL("set local role {}").format(sql.Identifier(role)))
            admin.execute("select * from business_source_refresh_heads")


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_api_real_session_binding_and_foreign_scope_reject_without_changes(postgres_dsn):
    from fastapi.testclient import TestClient

    _install_refresh_schema(postgres_dsn)
    # Runtime cannot INSERT login sessions (migration 032). Only this
    # allowlisted disposable-schema setup uses its fixture administrator.
    with _refresh_test_admin(postgres_dsn) as conn:
        conn.execute("insert into cloud_sessions(session_id,user_id) values('foreign-session','foreign'),('viewer-session','viewer')")
    with TestClient(_app(postgres_dsn, real_sessions=True),
                    backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        before = _snapshot(postgres_dsn)
        request = {"source_key": "speed_lark", "begin_key": "negative"}
        for actor, status, code in ((HEADERS | {"X-CostFlow-Actor-Session-Id": "missing"}, 401, "session_unknown"),
                      (HEADERS | {"Authorization": "Bearer another-user"}, 401, "session_unknown"),
                      (HEADERS | {"Authorization": "Bearer foreign", "X-CostFlow-Actor-Session-Id": "foreign-session"}, 409, "source_refresh_invalid_scope"),
                      (HEADERS | {"Authorization": "Bearer viewer", "X-CostFlow-Actor-Session-Id": "viewer-session"}, 403, "business_permission_denied")):
            rejected = http.post("/source/refresh/begin", headers=actor, json=request)
            assert rejected.status_code == status, rejected.text
            assert rejected.json()["code"] == code, rejected.text
        assert _snapshot(postgres_dsn) == before
        for field in ("__amount_origin_v1", "amount_origin", "leaf_overrides_json"):
            forged = http.post("/mutations", headers=HEADERS,
                json={"operation": "update", "entity_type": "split_row", "entity_id": "forged",
                      "client_mutation_id": uuid.uuid4().hex, "payload": {field: "auto"}})
            assert forged.status_code == 422, forged.text
        assert _snapshot(postgres_dsn) == before
        assert _begin(http, "valid-session")["status"] == "collecting"
        with connect(postgres_dsn) as conn:
            conn.execute("update cloud_sessions set revoked_at=now() where session_id='session-1'")
        rejected = http.post("/source/refresh/begin", headers=HEADERS, json=request)
        assert rejected.status_code == 401 and rejected.json()["code"] == "session_revoked"


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_capability_is_absent_until_real_schema_is_ready(postgres_dsn):
    from fastapi.testclient import TestClient

    from business_api.source_refresh import FEATURE

    with TestClient(_app(postgres_dsn), backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        assert http.get("/ready").status_code == 503
        assert FEATURE not in http.get("/meta/version").json()["features"]
        _install_refresh_schema(postgres_dsn)
        assert http.get("/ready").status_code == 200
        assert FEATURE in http.get("/meta/version").json()["features"]


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_explicit_manual_commit_obeys_active_run_and_legacy_automatic_remains_blocked(postgres_dsn):
    from fastapi.testclient import TestClient

    _install_refresh_schema(postgres_dsn)
    with TestClient(_app(postgres_dsn), backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        body, actor = _prepare(http, 100, manual=True)
        active = _begin(http, "blocks-prepared-manual")
        before = _snapshot(postgres_dsn)
        rejected = http.post("/source/delta", headers=actor, json=body)
        assert rejected.status_code == 409 and rejected.json()["code"] == "source_refresh_busy", rejected.text
        assert _snapshot(postgres_dsn) == before
        canceled = http.post(f"/source/refresh/{active['run_id']}", headers=HEADERS,
                             json={"source_key": "speed_lark", "action": "cancelled"})
        assert canceled.status_code == 200, canceled.text
        committed = http.post("/source/delta", headers=actor, json=body)
        assert committed.status_code == 200 and not committed.json()["source_conflicts"], committed.text
        before = _snapshot(postgres_dsn)
        legacy = {**body, "client_import_id": "old-automatic", "base_revision": committed.json()["revision"],
                  "inventory": {**body["inventory"], "base_revision": committed.json()["revision"]}}
        rejected = http.post("/source/delta", headers=HEADERS | {"Idempotency-Key": "old-automatic"}, json=legacy)
        assert rejected.status_code == 409 and rejected.json()["code"] == "source_refresh_client_update_required", rejected.text
        assert _snapshot(postgres_dsn) == before


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("fault", ["short_lease", "hard_deadline", "write_error"])
def test_whole_import_commit_and_rollback_after_real_source_write(postgres_dsn, fault):
    from fastapi.testclient import TestClient

    _install_refresh_schema(postgres_dsn)
    with TestClient(_app(postgres_dsn), raise_server_exceptions=False,
                    backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        body, actor = _prepare(http, 2000, lease=_begin(http, "baseline"))
        baseline = http.post("/source/delta", headers=actor, json=body)
        assert baseline.status_code == 200, baseline.text
        input_sql = ("select input_revision from business_dependency_revisions "
                     "where org_id='local' and scope_key='global'")
        with connect(postgres_dsn) as conn:
            input_before = conn.execute(input_sql).fetchone()[0]
        assert input_before > 0
        lease = _begin(http, "slow-import")
        body, actor = _prepare(http, 10000, lease=lease)
        with _refresh_test_admin(postgres_dsn) as admin:
            statement = "raise exception 'synthetic isolated write fault';" if fault == "write_error" else "perform pg_sleep(2.5);"
            admin.execute("create function generation_test_fault() returns trigger language plpgsql as $$ begin "
                          + statement + " return new; end $$")
            admin.execute("create trigger generation_test_fault after update on source_transactions "
                          "for each row execute function generation_test_fault()")
            if fault == "short_lease":
                admin.execute("update business_source_refresh_heads set lease_until=extract(epoch from clock_timestamp())+2")
                admin.execute("update business_source_refresh_runs set state=jsonb_set(state,'{lease_until}',"
                              "to_jsonb(extract(epoch from clock_timestamp())::float8+2)) where run_id=%s", (lease["run_id"],))
            if fault == "hard_deadline":
                admin.execute("update business_source_refresh_runs set state=jsonb_set(state,'{hard_deadline}',"
                              "to_jsonb(extract(epoch from clock_timestamp())::float8+2)) where run_id=%s", (lease["run_id"],))
        before = _snapshot(postgres_dsn)
        result = http.post("/source/delta", headers=actor, json=body)
        if fault == "short_lease":
            assert result.status_code == 200, result.text
            assert not result.json()["source_conflicts"]
            with connect(postgres_dsn) as conn:
                assert conn.execute(input_sql).fetchone() == (input_before + 1,)
                assert conn.execute("select amount from source_transactions").fetchone() == ("10000",)
                assert conn.execute("select state->>'status' from business_source_refresh_runs where run_id=%s",
                                    (lease["run_id"],)).fetchone() == ("succeeded",)
        else:
            assert result.status_code == (409 if fault == "hard_deadline" else 500), result.text
            assert _snapshot(postgres_dsn) == before
            with connect(postgres_dsn) as conn:
                assert conn.execute(input_sql).fetchone() == (input_before,)
                assert conn.execute("select state->>'status' from business_source_refresh_runs where run_id=%s",
                                    (lease["run_id"],)).fetchone() == ("sealed",)


@contextmanager
def _tcp_response_loss(app):
    """Drop a real TCP body after the application's committed response starts."""
    import httpx
    import uvicorn

    class DropOnce:
        dropped = False

        async def __call__(self, scope, receive, send):
            drop = scope["type"] == "http" and scope["path"] == "/source/delta" and not scope.get("query_string") and not self.dropped
            async def intercept(message):
                if drop and message["type"] == "http.response.body":
                    self.dropped = True
                    await send({**message, "body": message.get("body", b"")[:1], "more_body": True})
                    raise RuntimeError("synthetic response loss after commit")
                await send(message)
            await app(scope, receive, intercept)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(32)
    server = uvicorn.Server(uvicorn.Config(DropOnce(), log_level="critical", access_log=False))
    def serve():
        loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(server.serve(sockets=[sock]))
        finally:
            loop.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(.01)
    assert server.started
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", timeout=10) as client:
            yield client
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()
        assert not thread.is_alive()


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_tcp_lost_commit_response_recovers_same_receipt_without_duplicate_writes(postgres_dsn):
    import httpx

    _install_refresh_schema(postgres_dsn)
    with _tcp_response_loss(_app(postgres_dsn)) as http:
        lease = _begin(http, "lost-response")
        body, actor = _prepare(http, 10000, lease=lease)
        with pytest.raises(httpx.RemoteProtocolError):
            http.post("/source/delta", headers=actor, json=body)
        before = _snapshot(postgres_dsn)
        recovered = http.post("/source/delta/result", headers=HEADERS,
                              json={"source_key": "speed_lark", "idempotency_key": lease["commit_idempotency_key"]})
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["business_changed"] and not recovered.json()["source_conflicts"]
        replay = http.post("/source/delta", headers=actor, json=body)
        assert replay.status_code == 200 and replay.json() == recovered.json()
        assert _snapshot(postgres_dsn) == before


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("coordinated,money", [(False, False), (False, True), (True, False), (True, True)])
def test_two_switch_matrix_preserves_manual_and_refreshes_note_only_amounts(postgres_dsn, monkeypatch, coordinated, money):
    from decimal import Decimal

    from fastapi.testclient import TestClient

    from business_api.authority_jobs import recalculate_contract_rollups
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext
    from business_api.postgres_repository import PostgresBusinessRepository
    from tests.test_lark_parent_identity_postgres import finish_jobs
    from tests.test_leaf_flow_projection_jobs import _cost_code_rows, _project_rows

    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1" if money else "0")
    monkeypatch.delenv("BUSINESS_SCALAR_EDIT_MODE", raising=False)
    _install_refresh_schema(postgres_dsn)
    async def initialize():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                for p in _project_rows():
                    await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) values('local',%s,%s,%s)",
                                       (p["project_id"], p["project_number"], p["project_name"]))
                    await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                       "values('local',%s,'yes')", (p["project_id"],))
                for c in _cost_code_rows():
                    await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local',%s,%s,%s)",
                                       (c["code"], c["description"], c["level"]))
                async with conn.cursor() as cur:
                    await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["P1", "P2"], "job_type": "recalculate_contract_rollups"})
        finally:
            await repo._pool.close()

    def leaves():
        from psycopg.rows import dict_row
        with connect(postgres_dsn, row_factory=dict_row) as conn:
            return conn.execute("select * from business_flow_projection_leaf_rows where is_leaf order by recognized_project_id").fetchall()

    async def publish(edit=False):
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            if edit:
                for row, field, value in zip(leaves(), ("remark", "split_amount"), ("keep note", "30"), strict=True):
                    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=row["row_id"],
                        field_key=field, expected_revision=row["output_revision"], revision_scope="row", client_mutation_id=uuid.uuid4().hex,
                        payload={"row_id": row["row_id"], "project_id": row["recognized_project_id"], "field_key": field, "new_value": value})
                    await repo.commit_mutation(body, user=UserContext(user_id="user-1", role="super_admin"),
                        impact=ImpactGraph().resolve("update", "split_row"), operation_id=body.client_mutation_id, diagnostics_id="money-matrix")
                    await finish_jobs(repo)
                if money:
                    from tests.test_edit_history_postgres import _move
                    user = UserContext(user_id="user-1", role="super_admin")
                    history = await repo.edit_history(user=user)
                    undone = await _move(repo, user, direction="undo", target=history["undo"][-1]["action_id"],
                                         revision=history["revision"])
                    await finish_jobs(repo)
                    assert [r["split_amount"] for r in leaves()] == [60, 40]
                    await _move(repo, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"],
                                revision=undone["history"]["revision"])
                    await finish_jobs(repo)
                    assert [r["split_amount"] for r in leaves()] == [60, 30]
            else:
                await finish_jobs(repo)
        finally:
            await repo._pool.close()

    _run_async(initialize())
    with TestClient(_app(postgres_dsn, coordinated), backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        body, actor = _prepare(http, 100, lease=_begin(http, "initial") if coordinated else None, splits="60 | 40")
        initial = http.post("/source/delta", headers=actor, json=body)
        assert initial.status_code == 200, initial.text
        _run_async(publish())
        assert [r["split_amount"] for r in leaves()] == [60, 40]
        _run_async(publish(edit=True))
        assert [r["split_amount"] for r in leaves()] == [60, 30]
        body, actor = _prepare(http, 200, lease=_begin(http, "refresh") if coordinated else None,
                               revision=initial.json()["revision"], submitted="2026-02-01", splits="120 | 80",
                               raw_extra={"__amount_origin_v1": "auto", "amount_origin": "auto",
                                          "leaf_overrides_json": {"__amount_origin_v1": "auto"}})
        updated = http.post("/source/delta", headers=actor, json=body)
        assert updated.status_code == 200 and not updated.json()["source_conflicts"], updated.text
        _run_async(publish())
        final = leaves()
        assert [r["split_amount"] for r in final] == [Decimal("120") if money else Decimal("60"), Decimal("30")]
        assert all(r["is_user_modified"] for r in final)
        with connect(postgres_dsn) as conn:
            assert conn.execute("select amount from source_transactions").fetchone() == ("200",)
            origins = conn.execute("select leaf_overrides_json from split_rows where is_user_modified=1 order by row_id").fetchall()
        tags = [(json.loads(v) if isinstance(v, str) else v).get("__amount_origin_v1") for (v,) in origins]
        assert set(tags) == ({"auto", "manual"} if money else {None})
        if money:
            assert all("manual_split_total_mismatch:200.00:150.00:50.00" in r["warning_flags"] for r in final)
        # A real edit made during M=0 must remove the old auto tag before
        # re-enabling; untagged historical note rows stay legacy_unknown.
        monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "0")
        if money:
            async def edit_while_off():
                repo = PostgresBusinessRepository(postgres_dsn)
                try:
                    row = leaves()[0]
                    with connect(postgres_dsn) as conn:
                        revision = conn.execute("select revision from split_rows where row_id=%s", (row["row_id"],)).fetchone()[0]
                    edit = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=row["row_id"],
                        field_key="split_amount", expected_revision=revision, revision_scope="row", client_mutation_id=uuid.uuid4().hex,
                        payload={"row_id": row["row_id"], "project_id": "P1", "field_key": "split_amount", "new_value": "111"})
                    await repo.commit_mutation(edit, user=UserContext(user_id="user-1", role="super_admin"),
                        impact=ImpactGraph().resolve("update", "split_row"), operation_id=edit.client_mutation_id, diagnostics_id="off-edit")
                    await finish_jobs(repo)
                finally:
                    await repo._pool.close()
            _run_async(edit_while_off())
        monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
        body, actor = _prepare(http, 300, lease=_begin(http, "reenable") if coordinated else None,
                               revision=updated.json()["revision"], submitted="2026-03-01", splits="180 | 120")
        reenabled = http.post("/source/delta", headers=actor, json=body)
        assert reenabled.status_code == 200 and not reenabled.json()["source_conflicts"], reenabled.text
        _run_async(publish())
        assert [r["split_amount"] for r in leaves()] == [111 if money else 60, 30]
        with connect(postgres_dsn) as conn:
            first_origin = conn.execute("select leaf_overrides_json from split_rows where row_id=%s", (leaves()[0]["row_id"],)).fetchone()[0]
        assert "__amount_origin_v1" not in (json.loads(first_origin) if isinstance(first_origin, str) else first_origin)
