"""Execute release recovery SQL on an identity-bound, disposable PostgreSQL 15.8.

The normal C lane DSN requirement applies, but no supplied DSN is used for a
database rename. Every destructive test operation stays in this module's own
loopback-only container; the existing restore helper proves its ownership.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_business_api_deploy as deploy  # noqa: E402
import phase9_local_dump_restore as restore  # noqa: E402

IMAGE = "supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b"
FAKE_SECRET = "synthetic-recovery-test-only=quote'value"


@dataclass(repr=False)
class RecoveryCluster:
    container_id: str
    container_name: str
    image_id: str
    run_id: str
    seed_sha256: str
    port: int
    password: str

    def verify(self) -> None:
        restore._verify_container_identity(
            runner=subprocess.run,
            container_id=self.container_id,
            container_name=self.container_name,
            image_id=self.image_id,
            run_id=self.run_id,
            dump_sha256=self.seed_sha256,
            timeout=30,
        )

    def sql(self, statement: str, *, database: str = "template1", ok: bool = True):
        self.verify()
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                self.container_id,
                "psql",
                "-X",
                "-qAt",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                restore.RESTORE_ROLE,
                "-d",
                database,
            ],
            input=statement,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=150,
            check=False,
        )
        if ok and result.returncode:
            # A failed metadata operation must not expose configuration values.
            error = next((line for line in result.stderr.splitlines() if "ERROR:" in line), "")
            error = error.replace(FAKE_SECRET, "<redacted>")
            pytest.fail(
                f"private PostgreSQL SQL failed: {error} {restore._command_summary(result)}"
            )
        return result

    def identity(self, database: str = "postgres"):
        result = self.sql(deploy._database_recovery_capture_sql(database))
        assert FAKE_SECRET not in result.stdout + result.stderr
        capture = json.loads(result.stdout)
        for key in ("oid", "owner_oid"):
            assert type(capture[key]) is int, (
                f"SQL capture {key} type is {type(capture[key]).__name__}"
            )
        return deploy._parse_database_recovery_identity(result.stdout)

    def wait_workers(self):
        """Wait for this fixture's two configured workers, then bind fresh IDs.

        Clone fencing terminates them; reopening connections permits asynchronous
        restart. Capturing an empty/partial list would race the exact SQL guard.
        Unknown connections and replication state still fail immediately.
        """
        expected = {("pg_cron launcher", "pg_cron scheduler"),
                    ("pg_net 0.14.0 worker", "pg_net 0.14.0")}
        user_oid = int(self.sql(
            f"select oid from pg_roles where rolname='{restore.RESTORE_ROLE}';"
        ).stdout.strip())
        deadline = time.monotonic() + 12
        while True:
            identity = self.identity()
            workers = identity["workers"]
            assert all(worker["usesysid"] == user_oid for worker in workers), "private PG15 worker user changed"
            if {(worker["backend_type"], worker["application_name"]) for worker in workers} == expected:
                return identity
            if time.monotonic() >= deadline:
                pytest.fail("private PG15 must run both real pg_cron and pg_net workers")
            time.sleep(0.2)

    def wait_ready(self):
        def wait_unless_exited(seconds):
            running = restore._run(
                subprocess.run,
                ["docker", "inspect", "--format", "{{.State.Running}}", self.container_id],
                timeout=10,
            )
            if running.returncode or running.stdout.strip() != "true":
                pytest.fail("identity-bound PostgreSQL test container exited during startup")
            time.sleep(seconds)

        restore._wait_ready(
            runner=subprocess.run,
            container_id=self.container_id,
            database="postgres",
            timeout=30,
            sleeper=wait_unless_exited,
        )


@pytest.fixture(scope="module")
def recovery_cluster(tmp_path_factory):
    # The dummy mounted seed is an ownership marker, never a production dump.
    seed = tmp_path_factory.mktemp("recovery-postgres") / "synthetic-seed.txt"
    seed.write_text("CostFlow recovery test " + uuid.uuid4().hex, encoding="utf-8")
    seed_sha256 = restore._sha256_file(seed)
    run_id = "recovery230-" + uuid.uuid4().hex[:20]
    container_name = restore.CONTAINER_PREFIX + run_id
    image_id, _ = restore._image_provenance(runner=subprocess.run, image=IMAGE, timeout=30)
    password = restore._default_secret()
    container_id = restore._create_container(
        runner=subprocess.run,
        dump_path=seed.resolve(),
        dump_sha256=seed_sha256,
        image=IMAGE,
        container_name=container_name,
        run_id=run_id,
        password=password,
        timeout=45,
    )
    cluster = RecoveryCluster(
        container_id,
        container_name,
        image_id,
        run_id,
        seed_sha256,
        0,
        password,
    )
    try:
        cluster.verify()
        cluster.port = restore._loopback_port(
            runner=subprocess.run,
            container_id=container_id,
            timeout=30,
        )
        cluster.wait_ready()
        cluster.sql("""
            alter system set shared_preload_libraries = 'pg_stat_statements', 'pg_cron', 'pg_net';
            alter system set cron.database_name = 'postgres';
            alter system set max_prepared_transactions = 4;
        """)
        cluster.verify()
        restarted = restore._run(
            subprocess.run,
            ["docker", "restart", container_id],
            timeout=45,
        )
        assert restarted.returncode == 0, restore._command_summary(restarted)
        cluster.wait_ready()
        # Docker may assign a new ephemeral host port when this container restarts.
        cluster.port = restore._loopback_port(
            runner=subprocess.run, container_id=container_id, timeout=30
        )
        assert cluster.sql("show server_version_num;").stdout.strip() == "150008"
        # This isolated server must support the real logical slot refusal case.
        assert cluster.sql("show wal_level;").stdout.strip() == "logical"
        cluster.sql("""
            create role recovery_owner;
            create role recovery_reader;
            create role recovery_delegate;
            create role recovery_recipient;
            do $$ begin
              if not exists(select 1 from pg_roles where rolname='costflow_business') then
                create role costflow_business;
              end if;
            end $$;
        """)
        yield cluster
    finally:
        # No name-based cleanup, shared container termination, volume prune, or
        # filesystem deletion: verify the exact ID/image/both labels again.
        cluster.verify()
        removed = restore._run(
            subprocess.run,
            ["docker", "rm", "--force", container_id],
            timeout=45,
        )
        assert removed.returncode == 0, restore._command_summary(removed)


@pytest.fixture
def recovery_db(recovery_cluster):
    cluster = recovery_cluster
    token = uuid.uuid4().hex[:20]
    rollback, failed = deploy._database_recovery_names(token)
    # Only this module-created container has a resettable postgres database.
    # Destroying it here cannot reach the normal C lane DSN or production.
    cluster.sql("drop database postgres with (force);")
    cluster.sql("create database postgres template template0 owner recovery_owner;")
    cluster.sql("create extension pg_cron; create extension pg_net;", database="postgres")
    cluster.sql(
        """
        create table public.cloud_worker_master(id text primary key, worker_name text, amount numeric);
        create table public.cloud_vendor_master(vendor_id text primary key, vendor_name text);
        insert into public.cloud_worker_master values ('worker-original','Original worker',2000);
        insert into public.cloud_vendor_master values ('vendor-original','Original vendor');
        alter table public.cloud_worker_master owner to recovery_owner;
        alter table public.cloud_vendor_master owner to recovery_owner;
        grant select on public.cloud_worker_master to costflow_business;
    """,
        database="postgres",
    )
    cluster.wait_workers()
    yield cluster, token
    # Successful cutback deliberately retains the failed database. Test cleanup
    # is limited to the two names generated for this test in our verified server.
    for name in (rollback, failed):
        cluster.sql(f'drop database if exists "{name}" with (force);')


def _metadata_digest(cluster, database="postgres"):
    statement = (
        "select metadata_sha256 from ("
        + deploy._database_metadata_rows_sql()
        + f") i where datname='{database}';"
    )
    return cluster.sql(statement).stdout.strip()


def _business_digest(cluster, database="postgres"):
    return cluster.sql(
        """
        select encode(sha256(convert_to(jsonb_build_object(
          'worker', (select jsonb_agg(to_jsonb(w) order by id) from cloud_worker_master w),
          'vendor', (select jsonb_agg(to_jsonb(v) order by vendor_id) from cloud_vendor_master v)
        )::text,'UTF8')),'hex');
    """,
        database=database,
    ).stdout.strip()


def _schema_digest(cluster):
    result = subprocess.run(
        [
            "docker",
            "exec",
            cluster.container_id,
            "pg_dump",
            "-U",
            restore.RESTORE_ROLE,
            "-d",
            "postgres",
            "--schema-only",
            "--schema=public",
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0
    return hashlib.sha256(result.stdout).hexdigest()


def _clone(cluster, token):
    source = cluster.identity()
    script = deploy._database_clone_sql(run_token=token, source_identity=source)
    assert "drop database" not in script.casefold()
    result = cluster.sql(script)
    assert FAKE_SECRET not in result.stdout + result.stderr
    clone = deploy._parse_database_recovery_identity(result.stdout)
    assert clone["metadata_sha256"] == source["metadata_sha256"]
    assert clone["oid"] != source["oid"] and not clone["datallowconn"]
    return source, clone


@pytest.mark.parametrize("explicit_acl", [False, True])
def test_real_pg15_clone_cutback_preserves_metadata_data_and_pre056_schema(
    recovery_db, explicit_acl, record_property
):
    cluster, token = recovery_db
    secret_sql = FAKE_SECRET.replace("'", "''")
    cluster.sql(f"""
        alter database postgres connection limit 17;
        alter database postgres set costflow.fake_secret to '{secret_sql}';
        alter database postgres set search_path to "synthetic, comma", public, pg_catalog;
        alter role recovery_reader in database postgres set costflow.fake_secret to '{secret_sql}';
        alter role recovery_reader in database postgres set statement_timeout to '1000';
        alter role recovery_reader in database postgres set log_statement to 'all';
        alter role recovery_reader in database postgres set log_min_duration_statement to '0';
        comment on database postgres is 'Synthetic recovery metadata';
    """)
    if explicit_acl:
        cluster.sql("""
            set role recovery_owner;
            revoke all on database postgres from public;
            grant connect on database postgres to recovery_reader with grant option;
            grant temporary on database postgres to recovery_delegate;
            reset role;
        """)
    before_metadata = _metadata_digest(cluster)
    before_business = _business_digest(cluster)
    before_schema = _schema_digest(cluster)
    source, clone = _clone(cluster, token)
    cluster.sql("alter database postgres allow_connections true;")
    migration = (ROOT / "business_api/sql/056_retire_worker_roster.sql").read_text(encoding="utf-8")
    cluster.sql("begin;\n" + migration + "\ncommit;", database="postgres")
    cluster.sql("update business_retired_worker_master set amount=1500;", database="postgres")
    cluster.sql("alter database postgres set costflow.fake_secret to 'post-migration-change';")
    current = cluster.wait_workers()
    record_property("post_reopen_workers", json.dumps(current["workers"], sort_keys=True))
    script = deploy._database_cutback_sql(
        run_token=token,
        source_identity=source,
        clone_identity=clone,
        current_source_identity=current,
    )
    assert "drop database" not in script.casefold()
    result = cluster.sql(script)
    assert FAKE_SECRET not in result.stdout + result.stderr
    restored = deploy._parse_database_recovery_identity(result.stdout)
    assert restored["oid"] == clone["oid"] and restored["datallowconn"]
    assert restored["owner_oid"] == source["owner_oid"]
    assert _metadata_digest(cluster) == before_metadata
    assert _business_digest(cluster) == before_business
    assert _schema_digest(cluster) == before_schema
    assert (
        cluster.sql(
            "select to_regclass('public.business_retired_worker_master') is null;",
            database="postgres",
        ).stdout.strip()
        == "t"
    )
    failed = deploy._database_recovery_names(token)[1]
    failed_identity = cluster.identity(failed)
    assert failed_identity["oid"] == source["oid"] and not failed_identity["datallowconn"]
    cluster.sql(f"alter database {failed} allow_connections true;")
    assert (
        cluster.sql(
            "select amount from business_retired_worker_master;", database=failed
        ).stdout.strip()
        == "1500"
    )
    cluster.verify()
    logs = restore._run(
        subprocess.run,
        ["docker", "logs", cluster.container_id],
        timeout=30,
    )
    assert logs.returncode == 0
    if any(value in logs.stdout + logs.stderr for value in (FAKE_SECRET, secret_sql)):
        pytest.fail("replayed database setting appeared in the private PostgreSQL log")


def test_real_pg15_worker_restart_invalidates_capture_without_fencing(recovery_db, record_property):
    cluster, token = recovery_db
    stale = cluster.wait_workers()
    worker = next(worker for worker in stale["workers"] if worker["backend_type"] == "pg_net 0.14.0 worker")
    # Terminate only the exact fixture-owned worker. pg_net restarts itself;
    # this is not a replacement for the recovery helper's unknown-backend gate.
    bound = json.dumps([worker]).replace("'", "''")
    result = cluster.sql(f"select pg_terminate_backend(a.pid,10000) from pg_stat_activity a "
                         f"where a.datid={stale['oid']} and '{bound}'::jsonb @> "
                         f"jsonb_build_array({deploy._database_worker_json_sql()});")
    assert result.stdout.strip() == "t"
    fresh = cluster.wait_workers()
    restarted = next(worker for worker in fresh["workers"] if worker["backend_type"] == "pg_net 0.14.0 worker")
    assert (restarted["pid"], restarted["backend_start"]) != (worker["pid"], worker["backend_start"])
    result = cluster.sql(deploy._database_clone_sql(run_token=token, source_identity=stale), ok=False)
    assert result.returncode != 0 and "unknown backend" in result.stderr
    after = cluster.identity()
    assert after == fresh and after["datallowconn"]
    rollback, _ = deploy._database_recovery_names(token)
    assert cluster.sql(f"select count(*) from pg_database where datname='{rollback}';").stdout.strip() == "0"
    record_property("restarted_worker", json.dumps({"before": worker, "after": restarted}, sort_keys=True))
    # A fresh capture can proceed, without permitting stale/unknown identities.
    _clone(cluster, token)


def test_real_pg15_second_rename_failure_rolls_back_first_rename(recovery_db):
    cluster, token = recovery_db
    source, clone = _clone(cluster, token)
    current = cluster.identity()
    script = deploy._database_cutback_sql(
        run_token=token,
        source_identity=source,
        clone_identity=clone,
        current_source_identity=current,
    )
    rollback, failed = deploy._database_recovery_names(token)
    second = f"alter database {rollback} rename to postgres;"
    assert script.count(second) == 1
    # Existing template1 makes PostgreSQL itself reject the second ALTER.
    result = cluster.sql(
        script.replace(second, f"alter database {rollback} rename to template1;"), ok=False
    )
    assert result.returncode != 0 and 'database "template1" already exists' in result.stderr
    assert cluster.identity()["oid"] == source["oid"]
    assert cluster.identity(rollback)["oid"] == clone["oid"]
    assert (
        cluster.sql(f"select count(*) from pg_database where datname='{failed}';").stdout.strip()
        == "0"
    )


@pytest.mark.parametrize("change", ["oid", "metadata", "name_collision", "source_name"])
def test_real_pg15_clone_refuses_changed_source_or_destination(recovery_db, change):
    cluster, token = recovery_db
    source = cluster.identity()
    if change == "oid":
        source["oid"] += 1
    elif change == "metadata":
        cluster.sql("alter database postgres connection limit 13;")
    elif change == "name_collision":
        rollback = deploy._database_recovery_names(token)[0]
        cluster.sql(f"create database {rollback} template template0;")
    else:
        cluster.sql(deploy._database_close_connections_sql(source))
        cluster.sql(
            f"alter database postgres rename to {deploy._database_recovery_names(token)[1]};"
        )
    result = cluster.sql(
        deploy._database_clone_sql(run_token=token, source_identity=source), ok=False
    )
    assert result.returncode != 0
    assert "identity changed" in result.stderr or "task name already exists" in result.stderr
    if change == "source_name":
        cluster.sql("create database postgres template template0;")


def test_real_pg15_unexpected_backend_is_rejected_without_terminating_it(recovery_db):
    cluster, token = recovery_db
    source = cluster.identity()
    application_name = "recovery-client-" + token
    cluster.verify()
    client = subprocess.Popen(
        [
            "docker",
            "exec",
            "-e",
            "PGAPPNAME=" + application_name,
            cluster.container_id,
            "psql",
            "-X",
            "-qAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            restore.RESTORE_ROLE,
            "-d",
            "postgres",
            "-c",
            "select pg_sleep(120);",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    backend = None
    try:
        deadline = time.monotonic() + 10
        while backend is None:
            raw = cluster.sql(
                "select jsonb_build_object('pid',pid,'started',backend_start::text) "
                "from pg_stat_activity where datname='postgres' and backend_type='client backend' "
                f"and application_name='{application_name}';"
            ).stdout.strip()
            if raw:
                backend = json.loads(raw)
            elif client.poll() is not None or time.monotonic() >= deadline:
                pytest.fail("task-owned PostgreSQL client did not reach its real backend")
            else:
                time.sleep(0.1)
        captured = cluster.sql(deploy._database_recovery_capture_sql()).stdout
        with pytest.raises(ValueError, match="unsupported connection"):
            deploy._parse_database_recovery_identity(captured)
        result = cluster.sql(
            deploy._database_clone_sql(run_token=token, source_identity=source), ok=False
        )
        assert result.returncode != 0 and "unknown backend" in result.stderr
        assert client.poll() is None
        assert (
            cluster.sql(
                f"select count(*) from pg_stat_activity where pid={backend['pid']} "
                f"and backend_start::text='{backend['started']}' and application_name='{application_name}';"
            ).stdout.strip()
            == "1"
        )
        assert (
            cluster.sql(
                "select datallowconn from pg_database where datname='postgres';"
            ).stdout.strip()
            == "t"
        )
    finally:
        if backend is not None:
            # Cancel exactly our synthetic query only after asserting the
            # production helper left the unknown backend alive.
            cluster.sql(
                f"select pg_cancel_backend(pid) from pg_stat_activity where pid={backend['pid']} "
                f"and backend_start::text='{backend['started']}' and application_name='{application_name}';"
            )
        client.communicate(timeout=15)


@pytest.mark.parametrize("blocker", ["slot", "subscription", "prepared"])
def test_real_pg15_replication_state_is_rejected_at_capture_and_execution(recovery_db, blocker):
    cluster, token = recovery_db
    source = cluster.identity()
    if blocker == "slot":
        cluster.sql(
            "select pg_create_logical_replication_slot('recovery_test_slot','test_decoding');",
            database="postgres",
        )
        cleanup = "select pg_drop_replication_slot('recovery_test_slot');"
    elif blocker == "subscription":
        cluster.sql(
            """
            create subscription recovery_test_subscription
            connection 'host=127.0.0.1 port=1 dbname=unused connect_timeout=1'
            publication recovery_test_publication
            with (connect=false, enabled=false, create_slot=false, slot_name=none);
        """,
            database="postgres",
        )
        cleanup = "drop subscription recovery_test_subscription;"
    else:
        cluster.sql(
            "begin; insert into cloud_worker_master values ('pending','Pending',99); "
            "prepare transaction 'recovery_test_prepared';",
            database="postgres",
        )
        cleanup = "rollback prepared 'recovery_test_prepared';"
    try:
        captured = cluster.sql(deploy._database_recovery_capture_sql()).stdout
        with pytest.raises(ValueError, match="unsupported connection or replication"):
            deploy._parse_database_recovery_identity(captured)
        result = cluster.sql(
            deploy._database_clone_sql(run_token=token, source_identity=source), ok=False
        )
        assert (
            result.returncode != 0
            and "replication or prepared state is unsupported" in result.stderr
        )
    finally:
        cluster.sql(cleanup, database="postgres")


def test_real_pg15_complex_acl_chain_is_rejected_before_cloning(recovery_db):
    cluster, token = recovery_db
    cluster.sql("""
        set role recovery_owner;
        grant connect on database postgres to recovery_delegate with grant option;
        reset role;
        set role recovery_delegate;
        grant connect on database postgres to recovery_recipient;
        reset role;
    """)
    source = cluster.identity()
    before = _metadata_digest(cluster)
    result = cluster.sql(
        deploy._database_clone_sql(run_token=token, source_identity=source), ok=False
    )
    assert result.returncode != 0 and "ACL chain" in result.stderr
    assert _metadata_digest(cluster) == before
    assert cluster.identity()["datallowconn"]


def test_v2_dump_restore_preserves_manual_decisions_and_command_guards(
    recovery_cluster, monkeypatch, tmp_path, record_property
):
    """Restore current ledger data, not just an empty pre-V2 schema contract."""
    from decimal import Decimal
    from types import SimpleNamespace
    from urllib.parse import quote

    import httpx
    import psycopg
    from psycopg import conninfo, sql

    from business_api.app import create_app
    from business_api.postgres_repository import PostgresBusinessRepository
    from costflow.services.financial_ledger import PaymentLine
    from costflow.services.financial_ledger_decisions import make_decision, refresh_candidates
    from scripts.phase9_migration_rollback_reapply import _capture_state
    from tests.test_business_api_contracts import FakeSessionChecker, _settings
    from tests.test_business_api_postgres_roundtrip import _run_async, postgres_dsn
    from tests.test_ledger_source_readiness_postgres import _Auth, _command, _start

    cluster = recovery_cluster
    cluster.verify()
    cluster.sql("create database costflow_shadow template template0;")
    cluster.sql("create database costflow_v2_restored template template0;")
    # Roles and credentials belong exclusively to this identity-bound container.
    cluster.sql("alter role costflow_business login password '" + cluster.password + "';")
    endpoint = f"127.0.0.1:{cluster.port}"
    secret = quote(cluster.password, safe="")
    admin = f"postgresql://{restore.RESTORE_ROLE}:{secret}@{endpoint}/costflow_shadow"
    runtime = f"postgresql://costflow_business:{secret}@{endpoint}/costflow_shadow"
    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_TARGET", "shadow")
    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_ADMIN_DSN", admin)
    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_DSN", runtime)
    monkeypatch.delenv("COSTFLOW_TEST_POSTGRES_SCHEMA", raising=False)
    fixture = postgres_dsn.__wrapped__(SimpleNamespace(param="086_production_occ"))
    dsn = next(fixture)
    schema = conninfo.conninfo_to_dict(dsn)["options"].split("search_path=", 1)[1]
    assert schema.startswith("costflow_lane_a_")
    restored_dsn = conninfo.make_conninfo(dsn, dbname="costflow_v2_restored")

    def snapshot(database):
        with psycopg.connect(conninfo.make_conninfo(admin, dbname=database)) as conn:
            conn.execute("set transaction read only")
            tables = [row[0] for row in conn.execute(
                "select tablename from pg_tables where schemaname=%s order by tablename", (schema,)
            )]
            assert len(tables) >= 110
            hashes = {}
            for table in tables:
                query = sql.SQL("select count(*),md5(coalesce(jsonb_agg(to_jsonb(t) "
                    "order by to_jsonb(t)::text),'[]'::jsonb)::text) from {}.{} t").format(
                        sql.Identifier(schema), sql.Identifier(table))
                hashes[table] = conn.execute(query).fetchone()
            sequences = {}
            for (name,) in conn.execute("select sequencename from pg_sequences where schemaname=%s", (schema,)):
                sequences[name] = conn.execute(sql.SQL("select last_value,is_called from {}.{}").format(
                    sql.Identifier(schema), sql.Identifier(name))).fetchone()
            return {"tables": hashes, "sequences": sequences, "schema": _capture_state(conn)}

    async def seed():
        repository, app, headers, request, *_ = await _start(dsn)
        try:
            original = PaymentLine(**request["lines"][0])
            request.update(payment_edit_protocol=1, base_ledger_revision=0, payment_changes=[{
                "change_id": uuid.uuid4().hex, "line_id": original.line_id, "action": "correct",
                "source_signature": original.content_signature(), "values": {"raw_amount": "-120"}}])
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                candidates = await client.post("/financial-ledgers/candidates", headers=headers, json=request)
                assert candidates.status_code == 200
                draft = refresh_candidates(request, candidates.json())
                leaf = candidates.json()["rows"][0]["row_id"]
                decision = make_decision(draft, line_ids=[original.line_id], leaf_ids=[leaf],
                    allocations=[{"leaf_id": leaf, "project_id": "project-1", "amount": "120"}])
                payload = {**request, "decision_protocol": "ledger_decisions.v1", "match_decisions": [decision],
                    "candidate_revision": candidates.json()["candidate_revision"]}
                preview = await client.post("/financial-ledgers/preview", headers=headers, json=payload)
                assert preview.status_code == 200 and not preview.json()["blocked"]
                command = _command(preview.json())
                commit_headers = {**headers, "Idempotency-Key": command["client_mutation_id"]}
                committed = await client.post("/financial-ledgers/commit", headers=commit_headers, json=command)
                assert committed.status_code == 200
                jobs = await repository.run_queued_compute_jobs(max_jobs=10)
                assert not jobs.failed
                read = await client.post("/financial-ledgers/read", headers=headers, json={"project_id": "project-1"})
                assert read.status_code == 200
                ledger = read.json()
                assert ledger["import_context"]["decision_protocol"] == "ledger_decisions.v1"
                assert ledger["import_context"]["original_lines"][0]["raw_amount"] == "-100"
                assert ledger["lines"][0]["raw_amount"] == "-120"
                assert ledger["import_context"]["payment_adjustments"][original.line_id]["values"]["raw_amount"] == "-120"
                # Queued-job status advances after draining; compare both databases
                # at the same completed snapshot, retaining the entire response.
                replay = await client.post("/financial-ledgers/commit", headers=commit_headers, json=command)
                assert replay.status_code == 200
                assert replay.json()["authoritative"] == committed.json()["authoritative"]
                assert [job["job_id"] for job in replay.json()["queued_jobs"]] == [
                    job["job_id"] for job in committed.json()["queued_jobs"]]
                return headers, request, payload, command, replay.json(), ledger
        finally:
            await repository._pool.close()

    async def verify(saved):
        headers, request, payload, command, receipt, expected = saved
        repository = PostgresBusinessRepository(restored_dsn)
        app = create_app(_settings(), auth_backend=_Auth(), repository=repository, session_checker=FakeSessionChecker())
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                read = await client.post("/financial-ledgers/read", headers=headers, json={"project_id": "project-1"})
                assert read.status_code == 200 and read.json() == expected
                replay = await client.post("/financial-ledgers/commit", headers={**headers,
                    "Idempotency-Key": command["client_mutation_id"]}, json=command)
                assert replay.status_code == 200 and replay.json() == receipt
                legacy = {key: value for key, value in request.items() if key not in {
                    "payment_edit_protocol", "payment_changes", "base_ledger_revision"}}
                denied = await client.post("/financial-ledgers/preview", headers=headers, json=legacy)
                assert denied.status_code == 409 and denied.json()["code"] == "ledger_decisions_not_supported"
                denied = await client.post("/financial-ledgers/preview", headers=headers,
                    json={**payload, "decision_protocol": "future.v99"})
                assert denied.status_code == 409 and denied.json()["code"] == "ledger_decisions_not_supported"
                stale = await client.post("/financial-ledgers/preview", headers=headers, json=payload)
                assert stale.status_code == 409 and stale.json()["code"] == "ledger_version_stale"
            async with repository._pool.connection() as conn:
                raw = await (await conn.execute("select amount from source_transactions where record_key='payment:one'")).fetchone()
                assert Decimal(raw["amount"]) == 100
        finally:
            await repository._pool.close()

    try:
        saved = _run_async(seed())
        before = snapshot("costflow_shadow")
        cluster.verify()
        dumped = subprocess.run(["docker", "exec", cluster.container_id, "pg_dump", "-U", restore.RESTORE_ROLE,
            "-d", "costflow_shadow", "-Fc", "--schema", schema], capture_output=True, timeout=60, check=False)
        assert dumped.returncode == 0, restore._command_summary(dumped)
        dump = tmp_path / "v2-ledger.dump"
        dump.write_bytes(dumped.stdout)
        dump_hash = hashlib.sha256(dumped.stdout).hexdigest()
        cluster.verify()
        restored = subprocess.run(["docker", "exec", "-i", cluster.container_id, "pg_restore", "-U", restore.RESTORE_ROLE,
            "-d", "costflow_v2_restored", "--exit-on-error"], input=dump.read_bytes(), capture_output=True, timeout=60, check=False)
        assert restored.returncode == 0, restore._command_summary(restored)
        assert snapshot("costflow_v2_restored") == before
        _run_async(verify(saved))
        assert snapshot("costflow_v2_restored") == before
        assert snapshot("costflow_shadow") == before
        record_property("restored_tables", len(before["tables"]))
        record_property("dump_sha256", dump_hash)
        record_property("schema_sha256", before["schema"]["schema_sha256"])
        record_property("migration_ceiling", "086_production_occ")
        record_property("transport", "real PostgreSQL dump/restore; ASGI API; fixed test identity")
        record_property("not_qualified", "production restore, deployed mixed versions, signed assets, real JWT")
    finally:
        fixture.close()


def test_v2_upgrade_from_060_preserves_data_rolls_back_and_reapplies(
    recovery_cluster, monkeypatch, record_property
):
    """Exercise shipping SQL on a nonempty 060 database in our own container."""
    from types import SimpleNamespace
    from urllib.parse import quote

    import psycopg
    from psycopg import sql

    from scripts.phase9_migration_rollback_reapply import _capture_state
    from scripts.phase9_shadow_gate import LEDGER_SQL, _apply_migrations, discover_migrations
    from tests import test_business_api_postgres_roundtrip as seed

    cluster = recovery_cluster
    cluster.verify()
    cluster.sql("create database costflow_staging template template0;")
    cluster.sql("alter role costflow_business login password '" + cluster.password + "';")
    endpoint = f"127.0.0.1:{cluster.port}"
    secret = quote(cluster.password, safe="")
    admin = f"postgresql://{restore.RESTORE_ROLE}:{secret}@{endpoint}/costflow_staging"
    runtime = f"postgresql://costflow_business:{secret}@{endpoint}/costflow_staging"
    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_TARGET", "staging")
    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_ADMIN_DSN", admin)
    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_DSN", runtime)
    monkeypatch.delenv("COSTFLOW_TEST_POSTGRES_SCHEMA", raising=False)
    # Reuse the CI seed's retained desktop DDL. Public is permitted only in this
    # verified module-owned container, never in the supplied C-lane database.
    with monkeypatch.context() as isolated:
        isolated.setattr(seed, "_postgres_test_target", lambda *_args, **_kwargs: ("public", True))
        fixture = seed.postgres_dsn.__wrapped__(SimpleNamespace(param="060_production_occ"))
        next(fixture)
        fixture.close()
    migrations = tuple(item for item in discover_migrations() if item.version <= "060")
    # These identities describe SQL that the fixture actually executed. Apply
    # every remaining baseline migration through the normal migration runner.
    executed_by_seed = {"013", "015", "016", "017", "019", "025", "026", "027", "028",
                        *[f"{version:03d}" for version in range(31, 61)]}
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(LEDGER_SQL)
        for migration in migrations:
            if migration.version in executed_by_seed:
                conn.execute("insert into phase9_shadow_migrations(migration_version,filename,sha256) values(%s,%s,%s)",
                             (migration.version, migration.filename, migration.sha256))
        _apply_migrations(conn, migrations, database="costflow_staging")
        # Undo the API fixture's broad UPDATE grant on these immutable legacy
        # stores, restoring the actual 036/058 migration ACL before readback.
        conn.execute("revoke update on business_project_rollup_snapshot_rows,business_project_terminal_coverage from costflow_business")
        conn.execute("""
            insert into cloud_project_master(org_id,project_id)
              select 'local','project-'||n from generate_series(2,438) n;
            insert into source_transactions(source_key,record_key,request_no,amount,raw_json)
              select 'upgrade-source','row-'||n,'request-'||n,
                case when n%2=0 then '-100.0100' else '0.0000' end,
                jsonb_build_object('original','source value '||n,'amount_text','100.0100')
              from generate_series(1,40000) n;
            insert into split_rows(org_id,row_id,record_id,record_key,level,sort_order,recognized_project_id,
                split_amount,is_user_modified,leaf_overrides_json)
              values('local','manual-a',1,'row-1',3,0,'project-1',90,1,'{"remark":"retain A"}'),
                    ('local','manual-b',1,'row-1',3,1,'project-2',10,1,'{"remark":"retain B"}');
            insert into cloud_budget_rows(id,org_id,project_id,scope_cost_code,budget_amount,remark)
              values('budget-a','local','project-1','01-00-0000',1234.56,'manual budget');
            insert into cloud_contract_ledger(id,org_id,project_id,contract_amount,remark)
              values('contract-a','local','project-1',2345.67,'manual contract');
            insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,split_amount)
              values('contract-line-a','local','contract-a','project-1',2000),
                    ('contract-line-b','local','contract-a','project-2',345.67);
            insert into business_financial_ledgers(org_id,project_id,revision,version_id,rule_version,
                ledger_lines,import_context,flow_content_hash,updated_by)
              values('local','project-1',7,'retained-ledger','retained-rule',
                '[{"line_id":"payment-a","raw_amount":"-100.0100","payee":"Original payee"}]',
                '{"manual_note":"keep this decision","source_file_name":"original.xlsx"}',
                repeat('a',64),'original-user');
            insert into business_project_rollup_snapshot_rows(output_revision,org_id,project_id,values)
              values(7,'local','project-1','{"summary_dynamic_cost":123.45,"raw_amount":"100.0100"}');
            insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,
                operation,entity_type,entity_id,base_revision,revision,idempotency_key)
              values('upgrade-audit','upgrade-operation','synthetic-diagnostic','original-user','split_row:manual-a',
                'update','split_row','manual-a',1,2,'retained-idempotency');
            insert into business_change_events(event_id,scope_key,audit_id,operation_id,diagnostics_id,
                operation,entity_type,entity_id,revision_scope,revision,actor_id,content_hash,delivery_sequence)
              values('upgrade-event','project-1','upgrade-audit','upgrade-operation','synthetic-diagnostic',
                'update','split_row','manual-a','project-1',2,'original-user',repeat('a',64),11);
            insert into business_mutation_event_receipts(event_sequence,org_id,audit_id,delivery_sequence)
              select event_sequence,'local','upgrade-audit',11 from business_change_events;
            update business_event_delivery_counter set last_sequence=100 where org_id='local';
        """)
        tables = [row[0] for row in conn.execute("select tablename from pg_tables where schemaname='public' order by tablename")]
        original_columns = {table: [row[0] for row in conn.execute(
            "select column_name from information_schema.columns where table_schema='public' and table_name=%s order by ordinal_position",
            (table,))] for table in tables if table != "phase9_shadow_migrations"}

        def data_state():
            result = {}
            for table, columns in original_columns.items():
                statement = sql.SQL("select count(*),md5(coalesce(jsonb_agg(to_jsonb(t) order by to_jsonb(t)::text),'[]'::jsonb)::text) "
                    "from (select {} from public.{}) t").format(sql.SQL(',').join(map(sql.Identifier, columns)), sql.Identifier(table))
                result[table] = conn.execute(statement).fetchone()
            return result

        def readback(contracts):
            ledger = '\n'.join(row[0] for row in conn.execute(deploy._migration_ledger_readback_sql(contracts)))
            shape = '\n'.join(row[0] for row in conn.execute(deploy._migration_schema_readback_sql(contracts)))
            return deploy._parse_migration_readback(ledger_stdout=ledger, schema_stdout=shape, contracts=contracts)

        baseline = _capture_state(conn)
        data = data_state()
        assert data['source_transactions'][0] == 40000 and data['cloud_project_master'][0] == 438
        contracts = deploy._migration_contracts(deploy.release_226_tail.RELEASE_VERSION)
        statement = deploy._upgrade_migration_sql(contracts)
        for fault in ("update phase9_shadow_migrations set sha256=repeat('0',64) where migration_version='060'",
                      "delete from phase9_shadow_migrations where migration_version='060'",
                      "insert into phase9_shadow_migrations(migration_version,filename,sha256) values('087','unknown.sql',repeat('0',64))"):
            conn.execute('begin')
            conn.execute(fault)
            with pytest.raises(psycopg.errors.RaiseException, match='installed migration ledger identity mismatch'):
                conn.execute(statement)
            conn.execute('rollback')
            assert _capture_state(conn) == baseline and data_state() == data
        failed_statement = statement.rsplit('commit;', 1)[0] + 'select 1/0;\ncommit;'
        with pytest.raises(psycopg.errors.DivisionByZero):
            conn.execute(failed_statement)
        conn.execute('rollback')
        assert _capture_state(conn) == baseline and data_state() == data
        before_bytes = conn.execute("select pg_database_size(current_database())").fetchone()[0]
        before_lsn = conn.execute('select pg_current_wal_insert_lsn()').fetchone()[0]
        started = time.perf_counter()
        conn.execute(statement)
        elapsed = time.perf_counter() - started
        wal_bytes = conn.execute('select pg_wal_lsn_diff(pg_current_wal_insert_lsn(),%s)', (before_lsn,)).fetchone()[0]
        after_bytes = conn.execute("select pg_database_size(current_database())").fetchone()[0]
        assert readback(contracts)['verified']
        conn.execute('set search_path=pg_catalog')
        assert readback(contracts)['verified']
        conn.execute('set search_path=public')
        assert data_state() == data
        assert conn.execute('select count(distinct fingerprint_input_version) from source_transactions').fetchone()[0] == 40000
        assert conn.execute("select scope_history_floor from business_event_delivery_counter where org_id='local'").fetchone()[0] == 100
        assert conn.execute("select delivery_sequence from business_event_scope_heads where org_id='local' and scope_key='project-1'").fetchone()[0] == 11
        assert conn.execute('select scope_key,previous_scope_sequence from business_mutation_event_receipts').fetchone() == (None,None)
        assert conn.execute("select values from business_project_financial_snapshot_read where output_revision=7").fetchone()[0] == {
            'summary_dynamic_cost': 123.45, 'raw_amount': '100.0100'}
        old_version = conn.execute("select fingerprint_input_version from source_transactions where record_key='row-1'").fetchone()[0]
        conn.execute("update source_transactions set remark='later authoritative source update' where record_key='row-1'")
        new_version = conn.execute("select fingerprint_input_version from source_transactions where record_key='row-1'").fetchone()[0]
        assert new_version != old_version
        later = data_state()
        conn.execute(statement)
        assert data_state() == later and readback(contracts)['verified']
        assert conn.execute("select fingerprint_input_version from source_transactions where record_key='row-1'").fetchone()[0] == new_version
        for fault in (
            'alter table business_project_financial_versions disable row level security',
            'grant update(values) on business_project_financial_versions to costflow_business',
            "create policy unexpected on business_flow_content_heads using(true) with check(true)",
            'alter table source_transactions disable trigger source_fingerprint_input_version',
            'alter table business_flow_content_nodes drop constraint business_flow_content_nodes_row_hash_check; '
            'alter table business_flow_content_nodes add constraint business_flow_content_nodes_row_hash_check check(true)',
            'drop index flow_content_nodes_bucket',
            'drop index flow_content_nodes_bucket; '
            'create index flow_content_nodes_bucket on business_flow_content_nodes(row_id)',
        ):
            conn.execute('begin')
            conn.execute(fault)
            with pytest.raises(RuntimeError, match='schema or security readback mismatch'):
                readback(contracts)
            conn.execute('rollback')
        assert readback(contracts)['verified'] and data_state() == later
        record_property('baseline', '2.3.4 / migration 060 / production OCC function')
        record_property('candidate', '2.4.0 / migration 086')
        record_property('source_rows', 40000)
        record_property('projects', 438)
        record_property('original_tables_verified', len(data))
        record_property('migration_seconds', round(elapsed, 6))
        record_property('database_bytes_before', before_bytes)
        record_property('database_bytes_after', after_bytes)
        record_property('migration_wal_bytes', int(wal_bytes))
        record_property('not_qualified', 'synthetic local PG15.8; no production clone, signed image, GUI or reference hardware')
