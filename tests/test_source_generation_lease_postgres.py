"""Disposable PostgreSQL/API qualification; intentionally separate from fast tests."""
import asyncio

import pytest

from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.gate_c


def _refresh_test_admin(runtime_dsn):
    """Use only the already-authorized fixture's allowlisted disposable schema."""
    import os

    from psycopg import connect, conninfo

    from tests.test_business_api_postgres_roundtrip import (
        _ADMIN_DSN_ENV,
        _SHADOW_SCHEMA_RE,
        _expected_target_database,
    )

    with connect(runtime_dsn) as runtime:
        database, schema = runtime.execute("select current_database(),current_schema()").fetchone()
    assert database == _expected_target_database() and _SHADOW_SCHEMA_RE.fullmatch(schema)
    admin = connect(conninfo.make_conninfo(os.environ[_ADMIN_DSN_ENV], options=f"-c search_path={schema}"))
    assert admin.execute("select current_database(),current_user<>'costflow_business'").fetchone() == (database, True)
    admin.execute("set lock_timeout='2s'")
    admin.execute("set statement_timeout='15s'")
    return admin


def _install_refresh_schema(runtime_dsn):
    from tests.test_business_api_postgres_roundtrip import _schema_scoped_sql

    with _refresh_test_admin(runtime_dsn) as setup:
        schema = setup.execute("select current_schema()").fetchone()[0]
        setup.execute(_schema_scoped_sql("business_api/sql/088_source_refresh_generations.sql", schema))


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_api_fences_expired_collector_and_replays_success_without_new_writes(postgres_dsn, monkeypatch):
    from fastapi.testclient import TestClient
    from psycopg import connect

    from business_api import source_refresh
    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.models import UserContext
    from business_api.postgres_repository import PostgresBusinessRepository
    from costflow.services.source_delta import build_source_inventory, normalized_source_row

    # Fixture setup only; API authentication is still a test double, not SSO.
    _install_refresh_schema(postgres_dsn)
    monkeypatch.setattr(source_refresh, "LEASE_SECONDS", 60)

    class Auth:
        async def user_from_bearer(self, token):
            return UserContext(user_id=token, role="super_admin")

    settings = Settings(features=(*Settings().features, source_refresh.FEATURE))
    repo = PostgresBusinessRepository(postgres_dsn)
    app = create_app(settings, auth_backend=Auth(), repository=repo)
    headers = {"Authorization": "Bearer alice", "X-CostFlow-Client-Version": "2.4.7",
               "X-CostFlow-Actor-Session-Id": "session-a"}
    source = "speed_lark"

    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        def begin(key, actor=headers):
            return http.post("/source/refresh/begin", headers=actor,
                             json={"source_key": source, "begin_key": key})

        def prepare(lease, amount):
            capture = {key: lease[key] for key in ("run_id", "generation", "export_scope_id")}
            capture.update(artifact_sha256="a" * 64, artifact_bytes=20)
            rows = [normalized_source_row({"source_key": source, "record_key": "speed_lark:request:42",
                "request_no": "42", "amount": str(amount), "flow_split_amount": str(amount),
                "raw_json": {"__lark_source_times": {"submitted_at": "2026-01-01"}}})]
            inventory = build_source_inventory(rows, source_key=source,
                base_revision=lease["base_revision"], import_mode="incremental") | {"capture": capture}
            actor = headers | {"Idempotency-Key": lease["commit_idempotency_key"]}
            checked = http.post("/source/inventory", headers=actor, json=inventory)
            assert checked.status_code == 200, checked.text
            # Match SourceDeltaWorker: inventory is complete, but the body
            # contains only the server-requested changed records.
            needed = set(checked.json()["upload_record_keys"])
            assert needed <= {row["record_key"] for row in rows}
            body = dict(source_kind="source_rows", source_key=source, base_revision=lease["base_revision"],
                import_mode="incremental", client_import_id=lease["commit_idempotency_key"],
                capture=capture, rows=[row for row in rows if row["record_key"] in needed],
                inventory=inventory, inventory_hash=checked.json()["inventory_hash"],
                removed_record_keys=checked.json()["removed_record_keys"])
            preview = http.post("/source/delta?preview=true", headers=actor, json=body | {"preview_only": True})
            assert preview.status_code == 200, preview.text
            return body | {"preview_hash": preview.json()["preview_hash"]}, actor

        first = begin("first").json()
        assert begin("first").json() == first
        assert begin("other", headers | {"Authorization": "Bearer bob", "X-CostFlow-Actor-Session-Id": "b"}).status_code == 409
        body, actor = prepare(first, 2000)
        original = http.post("/source/delta", headers=actor, json=body)
        assert original.status_code == 200, original.text
        assert original.json()["source_conflicts"] == []
        stale = begin("stale").json()
        stale_body, stale_actor = prepare(stale, 2000)
        # Fault injection establishes an expired lease without sleeping a
        # minute. The application still uses its actual database clock/fence.
        with connect(postgres_dsn) as conn:
            conn.execute("update business_source_refresh_heads set lease_until=0 where active_run_id=%s",
                         (stale["run_id"],))
            conn.execute("update business_source_refresh_runs set state=jsonb_set(state,'{lease_until}','0'::jsonb) "
                         "where run_id=%s", (stale["run_id"],))
        current = begin("successor").json()
        body, actor = prepare(current, 10000)
        # Exercise stale close while its successor is still active. A broken
        # unconditional head clear would be invisible after successor success.
        with connect(postgres_dsn) as conn:
            active_head = conn.execute("select to_jsonb(h) from business_source_refresh_heads h").fetchall()
            assert str(active_head[0][0]["active_run_id"]) == current["run_id"]
        assert http.post("/source/delta", headers=stale_actor, json=stale_body).status_code == 409
        stale_renew = http.post(f"/source/refresh/{stale['run_id']}", headers=headers,
                               json={"source_key": source, "action": "renew"})
        assert stale_renew.status_code == 409 and stale_renew.json()["code"] == "source_refresh_expired_or_replaced"
        stale_close = http.post(f"/source/refresh/{stale['run_id']}", headers=headers,
                               json={"source_key": source, "action": "failed"})
        assert stale_close.status_code == 200, stale_close.text
        with connect(postgres_dsn) as conn:
            assert conn.execute("select to_jsonb(h) from business_source_refresh_heads h").fetchall() == active_head
            assert conn.execute("select amount from source_transactions").fetchone() == ("2000",)
        committed = http.post("/source/delta", headers=actor, json=body)
        assert committed.status_code == 200, committed.text
        assert committed.json()["source_conflicts"] == []
        assert http.post("/source/delta", headers=stale_actor, json=stale_body).status_code == 409
        assert http.post("/source/delta", headers=actor, json=body).json() == committed.json()
        with connect(postgres_dsn) as conn:
            head_before = conn.execute("select to_jsonb(h) from business_source_refresh_heads h").fetchall()
            assert conn.execute("select amount from source_transactions").fetchone() == ("10000",)
        renewed = http.post(f"/source/refresh/{stale['run_id']}", headers=headers,
                            json={"source_key": source, "action": "renew"})
        assert renewed.status_code == 409 and renewed.json()["code"] == "source_refresh_expired_or_replaced"
        closed = http.post(f"/source/refresh/{stale['run_id']}", headers=headers,
                           json={"source_key": source, "action": "failed"})
        assert closed.status_code == 200, closed.text
        with connect(postgres_dsn) as conn:
            assert conn.execute("select to_jsonb(h) from business_source_refresh_heads h").fetchall() == head_before
            assert conn.execute("select amount from source_transactions").fetchone() == ("10000",)
        state = http.post(f"/source/refresh/{current['run_id']}", headers=headers,
                          json={"source_key": source, "action": "read"}).json()
        assert state["status"] == "succeeded"
        assert state["source_batch_id"] == committed.json()["source_batch_id"]
        # No active run remains: legacy writes must still be blocked. Their
        # old automatic/manual intent cannot be inferred from the request.
        legacy = {**body, "capture": None, "client_import_id": "legacy-new", "idempotency_key": "legacy-new",
                  "inventory": {**body["inventory"], "capture": None}}
        rejected = http.post("/source/delta", headers=actor | {"Idempotency-Key": "legacy-new"}, json=legacy)
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["code"] == "source_refresh_client_update_required"
        current_revision = committed.json()["revision"]
        manual_inventory = build_source_inventory([], source_key=source,
            base_revision=current_revision, import_mode="incremental")
        assert http.post("/source/inventory", headers=headers, json=manual_inventory).status_code == 409
        manual_headers = headers | {"X-CostFlow-Lark-Import-Intent": "manual_file"}
        assert http.post("/source/inventory", headers=manual_headers, json=manual_inventory).status_code == 200
        assert begin("blocks-manual").status_code == 200
        assert http.post("/source/inventory", headers=manual_headers, json=manual_inventory).status_code == 409


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("hard_expired", [False, True])
def test_locked_admission_survives_short_lease_but_hard_deadline_rolls_back(postgres_dsn, hard_expired):
    """Real cursor/locks/clock/rollback; not a whole import or UI qualification."""
    from psycopg import connect
    from psycopg.errors import LockNotAvailable

    from business_api.dependency_scopes import lock_source_import_inputs
    from business_api.models import SourceDeltaCommitRequest, SourceInventoryRequest, UserContext
    from business_api.postgres_repository import PostgresBusinessRepository
    from business_api.source_refresh import PostgresSourceRefresh, RefreshRejected
    from tests.test_business_api_postgres_roundtrip import _run_async

    _install_refresh_schema(postgres_dsn)

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        store = PostgresSourceRefresh(repo._pool)
        user = UserContext(user_id="alice", role="super_admin")
        lease = await store.begin(user=user, session_id="a", source_key="speed_lark", begin_key="clock")
        capture = {key: lease[key] for key in ("run_id", "generation", "export_scope_id")}
        capture.update(artifact_sha256="a" * 64, artifact_bytes=1)
        inventory = SourceInventoryRequest(source_key="speed_lark", protocol="source.delta.lark.v2",
            import_mode="incremental", base_revision=0, items=[], capture=capture)
        try:
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await lock_source_import_inputs(cur, org_id="local")
                    await store.validate(cur, inventory, user=user, session_id="a", seal=True)
            body = SourceDeltaCommitRequest(source_kind="source_rows", source_key="speed_lark",
                base_revision=0, inventory=inventory, inventory_hash="b" * 64, preview_hash="c" * 64,
                capture=capture, idempotency_key=lease["commit_idempotency_key"])
            try:
                async with repo._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await lock_source_import_inputs(cur, org_id="local")
                        context = await store.validate(cur, body, user=user, session_id="a")
                        now = await store._clock(cur)
                        # Controlled fault: shorten the collection lease only
                        # after admission, then cross it using actual DB time.
                        context.lease.lease_until = context.head.lease_until = now + 0.05
                        await store._save(cur, "local", context.head, context.lease)
                        await cur.execute("insert into business_revisions(entity_key,revision) values('refresh-atomic-probe',1)")
                        with connect(postgres_dsn) as competitor:
                            with pytest.raises(LockNotAvailable):
                                competitor.execute("select * from business_source_refresh_heads for update nowait")
                        await cur.execute("select pg_sleep(0.1)")
                        assert await store._clock(cur) > context.lease.lease_until
                        if hard_expired:
                            context.lease.hard_deadline = now
                        await store.finish(cur, context, user=user, session_id="a", audit_id="probe", source_batch_id="probe")
            except RefreshRejected:
                assert hard_expired
            else:
                assert not hard_expired
            with connect(postgres_dsn) as check:
                count = check.execute("select count(*) from business_revisions where entity_key='refresh-atomic-probe'").fetchone()[0]
                assert count == (0 if hard_expired else 1)
                status = check.execute("select state->>'status' from business_source_refresh_runs where run_id=%s",
                                       (lease["run_id"],)).fetchone()[0]
                assert status == ("sealed" if hard_expired else "succeeded")
        finally:
            await repo._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("damage", ["marker", "column", "rls", "policy", "grant"])
def test_readiness_rejects_real_schema_or_security_drift(postgres_dsn, damage):
    from business_api.postgres_repository import PostgresBusinessRepository
    from business_api.source_refresh import PostgresSourceRefresh
    from tests.test_business_api_postgres_roundtrip import _run_async

    _install_refresh_schema(postgres_dsn)

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            store = PostgresSourceRefresh(repo._pool)
            assert await store.available()
            sql = {
                "marker": "comment on table business_source_refresh_heads is null",
                "column": "alter table business_source_refresh_heads drop column lease_until",
                "rls": "alter table business_source_refresh_heads disable row level security",
                "policy": "create policy unsafe_refresh on business_source_refresh_heads to costflow_business using(true)",
                "grant": "grant select on business_source_refresh_heads to authenticated",
            }[damage]
            with _refresh_test_admin(postgres_dsn) as alter:
                alter.execute(sql)
            assert not await store.available()
        finally:
            await repo._pool.close()

    _run_async(scenario())
