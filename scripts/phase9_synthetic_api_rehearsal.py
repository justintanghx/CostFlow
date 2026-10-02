#!/usr/bin/env python3
"""Run a tiny cached-image synthetic API/source/worker/readback flow, dry-run by default.

Uses tracked seed inputs and existing dependencies. No registry access, installs,
real auth/backup/provenance, external DSNs or production acceptance.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import textwrap
import time
import uuid
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import httpx  # noqa: E402
import phase9_synthetic_migration_rehearsal as smoke  # noqa: E402
import psutil  # noqa: E402
import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.conninfo import conninfo_to_dict  # noqa: E402

from costflow.services.source_delta import (  # noqa: E402
    build_source_inventory,
    normalized_source_row,
)


def verify_owned_process(process, created, run_id, *, check_resources=True):
    smoke.require(process.poll() is None, "owned_process_not_running")
    identity = psutil.Process(process.pid)
    smoke.require(
        identity.create_time() == created
        and identity.cmdline() == process.args
        and identity.environ().get("COSTFLOW_SYNTHETIC_RUN_ID") == run_id,
        "process_ownership_mismatch",
    )
    if check_resources:
        smoke.require(
            identity.memory_info().rss < 768 * 1024 * 1024, "process_memory_bound_exceeded"
        )
    return identity


def stop_owned_process(process, created, run_id):
    if process.poll() is None:
        verify_owned_process(process, created, run_id, check_resources=False)
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            verify_owned_process(process, created, run_id, check_resources=False)
            process.kill()
            process.wait(timeout=5)
    smoke.require(not psutil.pid_exists(process.pid), "process_absence_unverified")
    return {"exit_code": process.returncode, "process_absent": True}


def verify_import_jobs(jobs, expected_ids):
    smoke.require(
        len(expected_ids) == 5 and len(set(expected_ids)) == 5, "expected_five_distinct_import_jobs"
    )
    actual = {job["job_id"]: job for job in jobs if job["job_id"] in expected_ids}
    smoke.require(set(actual) == set(expected_ids), "import_job_missing")
    smoke.require(
        all(
            job["status"] == "succeeded"
            and job["output_revision"] is not None
            and job["output_revision"] > 0
            and job["finished_at"] is not None
            and not job["last_error"]
            for job in actual.values()
        ),
        "import_jobs_without_successful_persisted_output",
    )


def verify_cold_start_jobs(jobs):
    smoke.require(
        len(jobs) == 4
        and {job["job_type"] for job in jobs}
        == {
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
            "recalculate_contract_rollups",
        },
        "automatic_cold_start_job_types_mismatch",
    )
    smoke.require(
        all(
            job["status"] == "succeeded"
            and job["output_revision"] is not None
            and job["output_revision"] > 0
            and job["finished_at"] is not None
            and not job["last_error"]
            for job in jobs
        ),
        "automatic_cold_start_without_successful_persisted_output",
    )


def verify_cold_start_readback(payload):
    rows = payload["rows"]
    smoke.require(
        payload["source_complete"] is True
        and payload["projection_revision"] == "cost_summary:1"
        and len(rows) == 1
        and rows[0]["row_key"] == "project-1"
        and str(rows[0]["values"]["summary_dynamic_cost"]) in ("0", "0.0"),
        "automatic_cold_start_api_readback_mismatch",
    )


def validate_synthetic_binding(dsn, expected_port):
    smoke.require(bool(dsn), "synthetic_runtime_configuration_missing")
    parts = conninfo_to_dict(dsn)
    smoke.require(
        set(parts) <= {"host", "port", "dbname", "user", "password", "connect_timeout"}
        and parts.get("host") == "127.0.0.1"
        and parts.get("port") == str(expected_port)
        and parts.get("dbname") == "costflow_shadow"
        and parts.get("user") == "costflow_business"
        and bool(parts.get("password")),
        "synthetic_runtime_binding_refused",
    )


def require_schema_inventory(actual, expected):
    smoke.require(
        set(actual) == set(expected) | {"phase9_shadow_migrations"},
        "synthetic_schema_inventory_mismatch",
    )


def require_empty_projection_inputs(counts):
    smoke.require(
        all(value == 0 for value in counts.values()), "synthetic_initializer_requires_empty_inputs"
    )


async def initialize_owned_empty_flow(dsn, expected_port):
    """Use the retained staging builder, never synthetic output/status INSERTs."""
    validate_synthetic_binding(dsn, expected_port)
    from scripts.phase9_capture_business_restore_expected import restore_contract

    async with await psycopg.AsyncConnection.connect(
        dsn, row_factory=psycopg.rows.dict_row
    ) as conn:
        async with conn.cursor() as cursor:
            await cursor.execute(
                "select current_database() as db,current_user as role,current_setting('server_version_num') as version,(select datdba::regrole::text from pg_database where datname=current_database()) as owner,(select rolsuper or rolcreatedb or rolcreaterole or rolreplication or rolbypassrls from pg_roles where rolname=current_user) as privileged"
            )
            identity = await cursor.fetchone()
            smoke.require(
                identity
                == {
                    "db": "costflow_shadow",
                    "role": "costflow_business",
                    "version": "150008",
                    "owner": "supabase_admin",
                    "privileged": False,
                },
                "synthetic_initializer_identity_refused",
            )
            await cursor.execute("select tablename from pg_tables where schemaname='public'")
            require_schema_inventory(
                [row["tablename"] for row in await cursor.fetchall()], restore_contract("2.4.6")[0]
            )
            counts = {}
            for table in (
                "source_transactions",
                "source_import_batches",
                "business_source_snapshot_manifests",
                "business_flow_projection_leaf_rows",
                "business_flow_projection_outputs",
                "business_compute_jobs",
            ):
                await cursor.execute(
                    sql.SQL("select count(*) as count from {}").format(sql.Identifier(table))
                )
                counts[table] = (await cursor.fetchone())["count"]
            await cursor.execute(
                "select revision from business_projection_revisions where projection_key='flow'"
            )
            counts["flow_projection_revision"] = (await cursor.fetchone())["revision"]
            require_empty_projection_inputs(counts)
            from business_api.flow_projection_jobs import rebuild_flow_projection

            result = await rebuild_flow_projection(
                cursor, {"job_id": uuid.uuid4().hex, "job_type": "rebuild_split_rows"}
            )
            smoke.require(
                result.output_revision > 0
                and (result.detail_rows, result.rollup_rows, result.leaf_rows) == (0, 0, 0),
                "empty_flow_builder_result_mismatch",
            )
            await cursor.execute(
                "select output_revision,detail_rows,rollup_rows,leaf_rows from business_flow_projection_outputs"
            )
            outputs = await cursor.fetchall()
            smoke.require(
                outputs
                == [
                    {
                        "output_revision": result.output_revision,
                        "detail_rows": 0,
                        "rollup_rows": 0,
                        "leaf_rows": 0,
                    }
                ],
                "empty_flow_builder_readback_mismatch",
            )
            return {
                "method": "shipping rebuild_flow_projection on owned empty schema, same retained staging initialization contract",
                "before_counts": counts,
                "identity": identity,
                "persisted_output": outputs[0],
                "no_manual_bootstrap_job_queue": True,
            }


def execute(output, *, expected_commit=None, expected_tree=None):
    RUN = "synthetic-api-" + uuid.uuid4().hex
    OUT = output.resolve()
    smoke.require(Path.cwd() == ROOT, "unexpected_cwd")
    smoke.require(OUT != ROOT and ROOT not in OUT.parents, "output_must_be_outside_checkout")
    OUT.mkdir(parents=True, exist_ok=False)
    os.chmod(OUT, 0o700)
    password, runtime_password, token = [secrets.token_hex(24) for _ in range(3)]
    credentials = (password, runtime_password, token)
    report = {
        "classification": "transient synthetic HTTP/PostgreSQL functional rehearsal; no TLS/persistent staging/restore/BUSINESS acceptance",
        "run_id": RUN,
        "output": str(OUT),
        "incremental_spending": 0,
    }
    stage = "preflight"
    container = None
    create_attempted = False
    api = None
    api_identity = None
    listener = None
    api_log = None
    worker = None
    worker_identity = None
    worker_log = None
    archive_before = None
    port = None
    api_port = None
    name = "costflow-" + RUN
    marker = ROOT / "business_api/sql/086_flow_digest_check_cost.sql"
    marker_sha = hashlib.sha256(marker.read_bytes()).hexdigest()

    def save(filename, value):
        (OUT / filename).write_text(smoke.evidence_json(value, credentials))

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    def archive_state():
        directory = ROOT / "docs/qualification/archive/2026-10-02-cloud-chain-checkpoint"
        return {
            str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob("*")
            if p.is_file()
        }

    def expire(signum, frame):
        raise RuntimeError(
            "bounded_runtime_timeout" if signum == signal.SIGALRM else "execution_interrupted"
        )

    def dsn(role, secret, database):
        return f"postgresql://{role}:{quote(secret, safe='')}@127.0.0.1:{port}/{database}?connect_timeout=5"

    def integrity(connection):
        tables = (
            "source_transactions",
            "business_mutations",
            "business_compute_jobs",
            "business_source_snapshot_manifests",
        )
        counts = {
            table: connection.execute(
                sql.SQL("select count(*) from {}").format(sql.Identifier(table))
            ).fetchone()[0]
            for table in tables
        }
        return {"counts": counts}

    def protected_state():
        with psycopg.connect(admin_dsn) as connection:
            connection.execute("set transaction isolation level repeatable read read only")
            identity = connection.execute(
                "select current_database(),current_user,current_setting('server_version_num')"
            ).fetchone()
            smoke.require(
                identity == ("costflow_shadow", "supabase_admin", "150008"),
                "admin_verifier_identity_mismatch",
            )
            ledger = connection.execute(smoke.rehearsal.FULL_LEDGER_SQL).fetchall()
            objects = connection.execute(
                "select n.nspname,c.relname,r.rolname,c.relacl::text,c.relrowsecurity,c.relforcerowsecurity from pg_class c join pg_namespace n on n.oid=c.relnamespace join pg_roles r on r.oid=c.relowner where n.nspname in ('public','auth') order by 1,2"
            ).fetchall()
            roles = connection.execute(
                "select rolname,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolcanlogin from pg_roles where rolname in ('costflow_business','supabase_admin','anon','authenticated') order by 1"
            ).fetchall()
            policies = connection.execute(
                "select schemaname,tablename,policyname,permissive,roles,cmd,qual,with_check from pg_policies where schemaname in ('public','auth') order by 1,2,3"
            ).fetchall()
            namespaces = connection.execute(
                "select nspname,nspowner,nspacl::text from pg_namespace where nspname in ('public','auth') order by 1"
            ).fetchall()
            functions = connection.execute(
                "select n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),p.proowner,p.proacl::text from pg_proc p join pg_namespace n on n.oid=p.pronamespace where n.nspname in ('public','auth') order by 1,2,3"
            ).fetchall()
            database = connection.execute(
                "select datname,datdba,datacl::text from pg_database where datname=current_database()"
            ).fetchall()
            return {
                "admin_identity": identity,
                "ledger_sha256": smoke.digest(ledger),
                "ledger_count": len(ledger),
                "owners_acl_rls_policies_roles_sha256": smoke.digest(
                    [objects, roles, policies, namespaces, functions, database]
                ),
                "roles": roles,
            }

    def api_owned(*, check_resources=True):
        return verify_owned_process(api, api_identity, RUN, check_resources=check_resources)

    CHILD = """
    import os,sys,socket,resource
    sys.path[:0]=[os.environ['COSTFLOW_SYNTHETIC_SOURCE']]
    resource.setrlimit(resource.RLIMIT_CPU,(120,120))
    resource.setrlimit(resource.RLIMIT_NOFILE,(256,256))
    os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
    from business_api.app import create_app
    from business_api.auth import AuthError
    from business_api.config import Settings
    from business_api.models import UserContext
    import uvicorn
    class SyntheticAuth:
        async def user_from_bearer(self,token):
            if token != os.environ['COSTFLOW_SYNTHETIC_TOKEN']:
                raise AuthError('synthetic bearer rejected')
            return UserContext(user_id='user-1',role='super_admin')
    settings=Settings(supabase_url='',business_db_dsn=os.environ['COSTFLOW_SYNTHETIC_DSN'],runtime_environment='development',postgres_read_pool_max_size=2,postgres_async_pool_max_size=2,max_worker_count=1)
    app=create_app(settings,auth_backend=SyntheticAuth())
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=int(os.environ['COSTFLOW_SYNTHETIC_PORT']),workers=1,limit_concurrency=8,timeout_keep_alive=1,access_log=False,log_level='warning'))
    server.run(sockets=[socket.socket(fileno=int(os.environ['COSTFLOW_SYNTHETIC_FD']))])
    """

    old_handlers = {
        sig: signal.signal(sig, expire) for sig in (signal.SIGALRM, signal.SIGTERM, signal.SIGINT)
    }
    signal.alarm(300)
    try:
        smoke.require(Path.cwd() == ROOT, "unexpected_cwd")
        smoke.require(not git("status", "--porcelain", "--untracked-files=all"), "dirty_checkout")
        report.update(
            cwd=str(Path.cwd()),
            head=git("rev-parse", "HEAD"),
            tree=git("rev-parse", "HEAD^{tree}"),
            branch=git("branch", "--show-current"),
            python=sys.executable,
            python_version=sys.version.split()[0],
        )
        smoke.require(
            len(report["head"]) == 40 and len(report["tree"]) == 40, "source_identity_invalid"
        )
        smoke.require(
            report["head"] == expected_commit and report["tree"] == expected_tree,
            "expected_source_identity_mismatch",
        )
        smoke.require(
            not any(os.environ.get(k) for k in smoke.ROUTING), "alternate_routing_forbidden"
        )
        archive_before = archive_state()
        report["archive_file_count"] = len(archive_before)
        report["archive_evidence_count"] = json.loads(
            (
                ROOT / "docs/qualification/archive/2026-10-02-cloud-chain-checkpoint/INDEX.json"
            ).read_text()
        )["evidence_file_count"]
        stage = "cached_image_identity"
        image_id, digests = smoke.local._image_provenance(
            runner=smoke.docker_runner, image=smoke.IMAGE, timeout=20
        )
        smoke.require(image_id == smoke.IMAGE_ID, "cached_image_mismatch")
        report.update(image=smoke.IMAGE, image_id=image_id, repo_digests=digests)
        stage = "container_create"
        create_attempted = True
        container = smoke.local._create_container(
            runner=smoke.docker_runner,
            dump_path=marker,
            dump_sha256=marker_sha,
            image=smoke.IMAGE,
            container_name=name,
            run_id=RUN,
            password=password,
            timeout=30,
        )
        report["container_id"] = container
        smoke.local._verify_container_identity(
            runner=smoke.docker_runner,
            container_id=container,
            container_name=name,
            image_id=image_id,
            run_id=RUN,
            dump_sha256=marker_sha,
            timeout=20,
        )
        port = smoke.local._loopback_port(
            runner=smoke.docker_runner, container_id=container, timeout=20
        )
        report["database_endpoint"] = f"127.0.0.1:{port}/costflow_shadow"
        stage = "postgres_ready"
        ready, _ = smoke.local._wait_ready(
            runner=smoke.docker_runner,
            container_id=container,
            database="postgres",
            timeout=20,
            sleeper=time.sleep,
        )
        smoke.local._verify_restore_role(
            runner=smoke.docker_runner, container_id=container, database="postgres", timeout=20
        )
        stage = "synthetic_database_seed"
        with psycopg.connect(dsn("supabase_admin", password, "postgres"), autocommit=True) as conn:
            conn.execute(
                sql.SQL(
                    "create role costflow_business login nosuperuser nocreatedb nocreaterole noreplication nobypassrls password {}"
                ).format(sql.Literal(runtime_password))
            )
            for role in ("anon", "authenticated"):
                conn.execute(
                    sql.SQL("create role {} nologin nosuperuser nobypassrls").format(
                        sql.Identifier(role)
                    )
                )
            conn.execute("create database costflow_shadow owner supabase_admin")
        runtime_dsn = dsn("costflow_business", runtime_password, "costflow_shadow")
        admin_dsn = dsn("supabase_admin", password, "costflow_shadow")
        stage = "negative_missing_configuration_and_schema"
        negatives = {}
        for label, binding, error in (
            ("missing_configuration", "", "synthetic_runtime_configuration_missing"),
            ("missing_schema", runtime_dsn, "synthetic_schema_inventory_mismatch"),
        ):
            try:
                asyncio.run(initialize_owned_empty_flow(binding, port))
            except smoke.SmokeFailure as exc:
                smoke.require(str(exc) == error, "unexpected_initializer_negative_failure")
                negatives[label] = {"rejected": True, "error": error}
            else:
                raise smoke.SmokeFailure("initializer_negative_unexpected_success")
        with psycopg.connect(admin_dsn) as conn:
            conn.execute("set transaction read only")
            smoke.require(
                conn.execute("select count(*) from pg_tables where schemaname='public'").fetchone()[
                    0
                ]
                == 0,
                "missing_schema_negative_mutated_database",
            )
        report["initialization_negatives"] = negatives
        report["seed_migration_result"] = smoke.seed_database(
            admin_dsn, runtime_dsn, smoke.baseline_declarations()
        )
        with psycopg.connect(runtime_dsn) as conn:
            conn.execute(
                "update cloud_project_master set project_name='Synthetic Project' where org_id='local' and project_id='project-1'"
            )
            conn.execute(
                "insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) values ('local','project-1','yes')"
            )
            conn.execute(
                "insert into cloud_cost_code_dict(org_id,code,description,level) values ('local','01-00-0000','Synthetic General',1),('local','01-01-0010','Synthetic Cost',3)"
            )
        stage = "runtime_role_security_negative_control"
        try:
            with psycopg.connect(runtime_dsn) as negative:
                negative.execute("set transaction read only")
                negative.execute(smoke.rehearsal.FULL_LEDGER_SQL)
        except psycopg.errors.InsufficientPrivilege as exc:
            smoke.require(exc.sqlstate == "42501", "ledger_denial_sqlstate_mismatch")
            report["ledger_runtime_security_negative"] = {
                "role": "costflow_business",
                "denied": True,
                "sqlstate": exc.sqlstate,
                "error": "permission denied for table phase9_shadow_migrations",
                "extra_grants_added": False,
            }
        else:
            raise RuntimeError("security_boundary_failure:runtime_can_read_admin_ledger")
        stage = "admin_only_protected_verification"
        protected_before = protected_state()
        report["protected_before"] = protected_before
        from scripts.phase9_shadow_gate import discover_migrations

        with psycopg.connect(admin_dsn) as conn:
            conn.execute("set transaction read only")
            ledger_source = conn.execute(
                "select migration_version,filename,sha256 from public.phase9_shadow_migrations order by migration_version"
            ).fetchall()
            smoke.require(
                ledger_source
                == [(m.version, m.filename, m.sha256) for m in discover_migrations(ROOT)],
                "initialized_schema_source_ledger_mismatch",
            )
        stage = "runtime_data_verification"
        with psycopg.connect(runtime_dsn) as conn:
            conn.execute("set transaction read only")
            report["database_identity"] = conn.execute(
                "select current_database(),current_user,current_setting('server_version_num'),(select rolsuper from pg_roles where rolname=current_user),(select rolbypassrls from pg_roles where rolname=current_user)"
            ).fetchone()
            before = integrity(conn)
        smoke.require(
            report["database_identity"]
            == ("costflow_shadow", "costflow_business", "150008", False, False),
            "runtime_database_identity_mismatch",
        )
        stage = "approved_empty_flow_initialization"
        smoke.local._verify_container_identity(
            runner=smoke.docker_runner,
            container_id=container,
            container_name=name,
            image_id=image_id,
            run_id=RUN,
            dump_sha256=marker_sha,
            timeout=20,
        )
        report["empty_flow_initialization"] = asyncio.run(
            initialize_owned_empty_flow(runtime_dsn, port)
        )
        stage = "api_start"
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        api_port = listener.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ")}
        env.update(
            COSTFLOW_SYNTHETIC_RUN_ID=RUN,
            COSTFLOW_SYNTHETIC_SOURCE=str(ROOT),
            COSTFLOW_SYNTHETIC_DSN=runtime_dsn,
            COSTFLOW_SYNTHETIC_TOKEN=token,
            COSTFLOW_SYNTHETIC_PORT=str(api_port),
            COSTFLOW_SYNTHETIC_FD=str(listener.fileno()),
            PYTHONDONTWRITEBYTECODE="1",
            QT_QPA_PLATFORM="offscreen",
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
        )
        stage = "actual_repository_worker_start"
        worker_env = {
            **env,
            "BUSINESS_DB_DSN": runtime_dsn,
            "BUSINESS_COMPUTE_CONCURRENCY": "1",
            "BUSINESS_API_POSTGRES_ASYNC_POOL_MAX_SIZE": "2",
        }
        worker_env.pop("COSTFLOW_SYNTHETIC_TOKEN")
        worker_env.pop("COSTFLOW_SYNTHETIC_FD")
        worker_code = "import os,sys,resource\nsys.path[:0]=[os.environ['COSTFLOW_SYNTHETIC_SOURCE']]\nresource.setrlimit(resource.RLIMIT_CPU,(120,120))\nresource.setrlimit(resource.RLIMIT_NOFILE,(256,256))\nos.sched_setaffinity(0,{min(os.sched_getaffinity(0))})\nfrom business_api.compute_projection_jobs import main\nraise SystemExit(main(['--loop','--max-jobs','5','--poll-interval-seconds','0.1','--retry-delay-seconds','1']))"
        worker_log = (OUT / "worker.log").open("w")
        worker = subprocess.Popen(
            [sys.executable, "-B", "-c", worker_code],
            cwd=ROOT,
            env=worker_env,
            stdout=worker_log,
            stderr=subprocess.STDOUT,
        )
        worker_identity = psutil.Process(worker.pid).create_time()
        report["worker_pid"] = worker.pid
        api_log = (OUT / "api.log").open("w")
        api = subprocess.Popen(
            [sys.executable, "-B", "-c", textwrap.dedent(CHILD)],
            cwd=ROOT,
            env=env,
            pass_fds=(listener.fileno(),),
            stdout=api_log,
            stderr=subprocess.STDOUT,
        )
        api_identity = psutil.Process(api.pid).create_time()
        listener.close()
        listener = None
        report.update(
            api_pid=api.pid,
            endpoints={
                "api": f"http://127.0.0.1:{api_port}",
                "postgres": f"127.0.0.1:{port}/costflow_shadow",
            },
            resources={
                "postgres_memory_bytes": 768 * 1024 * 1024,
                "postgres_cpus": 1,
                "postgres_tmpfs_bytes": 512 * 1024 * 1024,
                "api_processes": 1,
                "api_cpu_affinity_count": 1,
                "api_cpu_seconds_limit": 120,
                "api_rss_guard_bytes": 768 * 1024 * 1024,
                "api_pool_max_each": 2,
                "api_concurrency": 8,
                "overall_deadline_seconds": 300,
            },
        )
        headers = {
            "Authorization": "Bearer " + token,
            "X-CostFlow-Client-Version": "2.4.6",
            "X-CostFlow-Actor-Session-Id": "session-1",
            "Idempotency-Key": RUN,
            "X-CostFlow-Expected-User-Id": "user-1",
        }
        with httpx.Client(
            base_url=report["endpoints"]["api"], timeout=30, trust_env=False
        ) as client:
            stage = "api_ready"
            for _attempt in range(60):
                api_owned()
                try:
                    if client.get("/ready").status_code == 200:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError("api_readiness_timeout")
            connections = api_owned().net_connections(kind="tcp")
            smoke.require(
                any(
                    c.status == "LISTEN" and tuple(c.laddr) == ("127.0.0.1", api_port)
                    for c in connections
                ),
                "api_loopback_listener_not_owned",
            )

            def request(method, path, **kwargs):
                api_owned()
                response = client.request(method, path, headers=headers, **kwargs)
                save(
                    "last-response.json",
                    {"path": path, "status": response.status_code, "body": response.json()},
                )
                smoke.require(
                    response.status_code == 200,
                    "http_failed:" + path + ":" + str(response.status_code),
                )
                return response.json()

            report["readiness"] = {
                path: request("GET", path) for path in ("/health", "/ready", "/meta/version")
            }
            unauth = client.get(
                "/source/revisions?source_kind=source_rows&source_key=speed_lark",
                headers={"X-CostFlow-Client-Version": "2.4.6"},
            )
            smoke.require(unauth.status_code == 401, "missing_bearer_not_rejected")
            bad = client.get(
                "/source/revisions?source_kind=source_rows&source_key=speed_lark",
                headers={**headers, "Authorization": "Bearer rejected-synthetic-token"},
            )
            smoke.require(bad.status_code == 401, "invalid_bearer_not_rejected")
            wrong_session = client.get(
                "/source/revisions?source_kind=source_rows&source_key=speed_lark",
                headers={**headers, "X-CostFlow-Actor-Session-Id": "unknown-synthetic-session"},
            )
            smoke.require(wrong_session.status_code == 401, "wrong_session_not_rejected")
            report["auth_assertions"] = {
                "missing_bearer_status": 401,
                "wrong_bearer_status": 401,
                "real_postgres_unknown_session_status": 401,
                "synthetic_auth_only": True,
            }
            stage = "automatic_worker_cold_start"
            cold_deadline = time.monotonic() + 90
            while True:
                verify_owned_process(worker, worker_identity, RUN)
                with psycopg.connect(runtime_dsn, row_factory=psycopg.rows.dict_row) as conn:
                    conn.execute("set transaction read only")
                    cold_jobs = conn.execute(
                        "select job_id,job_type,status,last_error,output_revision,finished_at from business_compute_jobs order by created_at,job_id"
                    ).fetchall()
                    save("automatic-cold-start-jobs.json", cold_jobs)
                    smoke.require(
                        not any(
                            job["status"] == "failed" or job["last_error"] for job in cold_jobs
                        ),
                        "automatic_cold_start_worker_error",
                    )
                    if len(cold_jobs) == 4 and all(
                        job["status"] == "succeeded" for job in cold_jobs
                    ):
                        verify_cold_start_jobs(cold_jobs)
                        smoke.require(
                            conn.execute(
                                "select count(*) as count from source_transactions"
                            ).fetchone()["count"]
                            == 0,
                            "cold_start_has_user_source_data",
                        )
                        break
                smoke.require(time.monotonic() < cold_deadline, "automatic_cold_start_timeout")
                time.sleep(0.1)
            report["automatic_cold_start_jobs"] = cold_jobs
            cold_read = request("GET", "/read-models/cost-summary?project_ids=project-1")
            save("automatic-cold-start-api-readback.json", cold_read)
            verify_cold_start_readback(cold_read["payload"])
            report["automatic_cold_start_result"] = {
                "status": "passed",
                "source_rows_before_import": 0,
                "bootstrap_jobs_queued_by_real_worker": 4,
                "manual_job_queue_calls": 0,
                "api_computed_revision": "cost_summary:1",
                "empty_project_dynamic_cost": 0,
                "initializer": "retained shipping empty-FLOW builder; test/staging prerequisite",
            }
            report["resources"].update(
                worker_processes=1,
                worker_cpu_affinity_count=1,
                worker_cpu_seconds_limit=120,
                worker_pool_max=2,
                worker_concurrency=1,
            )
            stage = "source_inventory"
            revision = request(
                "GET", "/source/revisions?source_kind=source_rows&source_key=speed_lark"
            )
            smoke.require(revision["revision"] == 0, "unexpected_initial_revision")
            rows = [
                normalized_source_row(
                    {
                        "record_key": "synthetic:" + RUN + ":" + str(i),
                        "request_no": "SYNTHETIC-" + str(i),
                        "amount": amount,
                        "flow_split_amount": amount,
                        "flow_type": "Speed Lark",
                        "payee": "Acme",
                        "desc_project": "Synthetic Project",
                        "sw_project_addr": "Synthetic Project",
                        "sw_cost_code": "01-01-0010",
                        "status": "Approved",
                        "currency": "USD",
                    }
                )
                for i, amount in enumerate(("12.34", "56.78"))
            ]
            inventory = build_source_inventory(
                rows, source_key="speed_lark", base_revision=0, import_mode="incremental"
            )
            checked = request("POST", "/source/inventory", json=inventory)
            smoke.require(
                set(checked["upload_record_keys"]) == {r["record_key"] for r in rows},
                "inventory_row_mismatch",
            )
            body = {
                "source_kind": "source_rows",
                "source_key": "speed_lark",
                "base_revision": 0,
                "import_mode": "incremental",
                "client_import_id": RUN,
                "actor_session_id": "session-1",
                "rows": rows,
                "inventory": inventory,
                "inventory_hash": checked["inventory_hash"],
                "removed_record_keys": [],
            }
            save("synthetic-request.json", body)
            stage = "source_delta_commit"
            committed = request("POST", "/source/delta", json=body)
            save("commit-response.json", committed)
            smoke.require(committed["business_changed"] is True, "source_commit_no_business_change")
            stage = "idempotent_replay"
            replay = request("POST", "/source/delta", json=body)
            smoke.require(replay == committed, "idempotent_response_mismatch")
            result = request(
                "POST",
                "/source/delta/result",
                json={"source_key": "speed_lark", "idempotency_key": RUN},
            )
            smoke.require(result == committed, "delta_result_readback_mismatch")
            revision = request(
                "GET", "/source/revisions?source_kind=source_rows&source_key=speed_lark"
            )
            smoke.require(revision["revision"] == 1, "source_revision_not_one")
            stage = "api_snapshot_readback"
            readback = request(
                "GET", "/read-models/source-transactions?source_keys=speed_lark&limit=10"
            )
            save("api-readback.json", readback)
            payload = readback["payload"]
            smoke.require(
                payload["source_complete"] is True
                and payload["has_more"] is False
                and len(payload["rows"]) == 2
                and payload["projection_revision"] == "source_transactions:1",
                "snapshot_readback_contract_mismatch",
            )
            got = {r["record_key"]: str(r["amount"]) for r in payload["rows"]}
            from decimal import Decimal

            smoke.require(
                {k: Decimal(v) for k, v in got.items()}
                == {r["record_key"]: Decimal(r["amount"]) for r in rows},
                "api_amount_readback_mismatch",
            )
            stage = "independent_sql_readback"
            with psycopg.connect(runtime_dsn) as conn:
                conn.execute("set transaction read only")
                after = integrity(conn)
                stored = conn.execute(
                    "select record_key,amount,source_key from source_transactions order by record_key"
                ).fetchall()
                smoke.require(
                    len(stored) == 2
                    and {key: Decimal(amount) for key, amount, source in stored}
                    == {r["record_key"]: Decimal(r["amount"]) for r in rows}
                    and all(source == "speed_lark" for key, amount, source in stored),
                    "sql_row_readback_mismatch",
                )
                smoke.require(
                    after["counts"]["source_transactions"]
                    == before["counts"]["source_transactions"] + 2,
                    "row_count_mismatch",
                )
            expected_job_ids = [job["job_id"] for job in committed["queued_jobs"]]
            smoke.require(len(expected_job_ids) == 5, "unexpected_source_import_job_count")
            stage = "worker_terminal_success"
            worker_deadline = time.monotonic() + 120
            while True:
                verify_owned_process(worker, worker_identity, RUN)
                api_owned()
                with psycopg.connect(runtime_dsn, row_factory=psycopg.rows.dict_row) as conn:
                    conn.execute("set transaction read only")
                    worker_jobs = conn.execute(
                        "select job_id,job_type,status,last_error,output_revision,finished_at from business_compute_jobs order by created_at,job_id"
                    ).fetchall()
                    save("worker-jobs.json", worker_jobs)
                    smoke.require(
                        not any(
                            job["status"] == "failed" or job["last_error"] for job in worker_jobs
                        ),
                        "worker_reported_error",
                    )
                    if len(worker_jobs) >= 5 and all(
                        job["status"] == "succeeded" for job in worker_jobs
                    ):
                        verify_import_jobs(worker_jobs, expected_job_ids)
                        break
                smoke.require(time.monotonic() < worker_deadline, "worker_terminal_timeout")
                time.sleep(0.1)
            # Stop the real loop only after persisted terminal states are verified.
            report["worker_stop"] = stop_owned_process(worker, worker_identity, RUN)
            report["worker_jobs"] = worker_jobs
            report["import_job_ids"] = expected_job_ids
            stage = "computed_published_revision_readback"
            with psycopg.connect(runtime_dsn, row_factory=psycopg.rows.dict_row) as conn:
                conn.execute("set transaction read only")
                outputs = conn.execute(
                    "select job_id,output_revision,row_count from business_project_rollup_outputs order by output_revision"
                ).fetchall()
                flow_outputs = conn.execute(
                    "select output_revision,source_key,source_batch_id,leaf_rows from business_flow_projection_outputs order by output_revision"
                ).fetchall()
                published = conn.execute(
                    "select output_revision,project_id,values from business_project_financial_snapshot_read where project_id='project-1' order by output_revision"
                ).fetchall()
                smoke.require(
                    outputs and published and flow_outputs, "worker_persisted_publication_missing"
                )
                published_revision = outputs[-1]["output_revision"]
                import_project_job = next(
                    job
                    for job in worker_jobs
                    if job["job_id"] in expected_job_ids
                    and job["job_type"] == "recalculate_project_rollups"
                )
                import_flow_job = next(
                    job
                    for job in worker_jobs
                    if job["job_id"] in expected_job_ids and job["job_type"] == "rebuild_split_rows"
                )
                smoke.require(
                    outputs[-1]["job_id"] == import_project_job["job_id"]
                    and published_revision == import_project_job["output_revision"],
                    "project_publication_not_bound_to_import_job",
                )
                smoke.require(
                    any(
                        row["output_revision"] == import_flow_job["output_revision"]
                        and row["source_batch_id"] == committed["source_batch_id"]
                        and row["leaf_rows"] == 2
                        for row in flow_outputs
                    ),
                    "flow_publication_not_bound_to_import_batch",
                )
                leaves = conn.execute(
                    "select record_key,recognized_project_id,split_amount from business_flow_projection_leaf_rows where is_leaf and source_key='speed_lark' order by record_key"
                ).fetchall()
                smoke.require(
                    len(leaves) == 2
                    and {row["record_key"] for row in leaves} == {row["record_key"] for row in rows}
                    and all(row["recognized_project_id"] == "project-1" for row in leaves)
                    and sum(Decimal(str(row["split_amount"])) for row in leaves)
                    == Decimal("69.12"),
                    "computed_flow_leaf_content_mismatch",
                )
                smoke.require(
                    published[-1]["output_revision"] == published_revision
                    and published_revision > 0,
                    "published_revision_mismatch",
                )
            report.update(
                persisted_project_outputs=outputs,
                persisted_flow_outputs=flow_outputs,
                published_project_snapshots=published,
                computed_flow_leaves=leaves,
                published_revision=published_revision,
            )
            computed = request("GET", "/read-models/cost-summary?project_ids=project-1")
            save("computed-api-readback.json", computed)
            smoke.require(
                computed["payload"]["projection_revision"] == f"cost_summary:{published_revision}"
                and computed["payload"]["source_complete"] is True
                and len(computed["payload"]["rows"]) == 1,
                "computed_api_publication_mismatch",
            )
            actual_values = computed["payload"]["rows"][0]["values"]
            stored_values = published[-1]["values"]
            smoke.require(
                computed["payload"]["rows"][0]["row_key"] == "project-1"
                and Decimal(str(actual_values["summary_dynamic_cost"])) == Decimal("69.12")
                and actual_values["summary_dynamic_cost"] == stored_values["summary_dynamic_cost"],
                "computed_project_content_readback_mismatch",
            )
            post_worker = request(
                "GET", "/read-models/source-transactions?source_keys=speed_lark&limit=10"
            )
            save("post-worker-source-readback.json", post_worker)
            smoke.require(post_worker["payload"] == payload, "source_snapshot_changed_after_worker")
            with psycopg.connect(runtime_dsn) as conn:
                conn.execute("set transaction read only")
                after = integrity(conn)
            report.update(
                worker_jobs=worker_jobs,
                import_job_ids=expected_job_ids,
                worker_actual_entry="business_api.compute_projection_jobs.main --loop --max-jobs 5",
                published_revision=published_revision,
                persisted_project_outputs=outputs,
                persisted_flow_outputs=flow_outputs,
                published_project_snapshots=published,
                computed_api_projection_revision=computed["payload"]["projection_revision"],
                expected_computed_dynamic_cost="69.12",
                computed_flow_leaves=leaves,
            )
            protected_after = protected_state()
            smoke.require(
                protected_after == protected_before, "protected_ledger_owner_acl_rls_role_drift"
            )
            report.update(
                before=before,
                after=after,
                protected_after=protected_after,
                sql_rows=stored,
                assertions={
                    "http_delta_wrote_two_synthetic_rows": True,
                    "idempotent_replay_identical": True,
                    "stored_result_identical": True,
                    "revision_zero_to_one": True,
                    "api_snapshot_complete_two_rows_exact_amounts": True,
                    "independent_sql_readback_identical": True,
                    "migration_ledger_unchanged": True,
                    "owners_acl_rls_policies_roles_unchanged": True,
                    "five_import_jobs_actually_succeeded": True,
                    "computed_publication_readback": True,
                    "source_snapshot_unchanged_after_worker": True,
                },
                api_observed_rss=api_owned().memory_info().rss,
            )
        smoke.require(archive_state() == archive_before, "archive_changed")
        report.update(
            status="passed",
            stage="completed",
            archives_unchanged=True,
            git_status=git("status", "--porcelain", "--untracked-files=all"),
        )
    except BaseException as exc:
        report.update(
            status="failed",
            stage=stage,
            error=smoke.sanitized(type(exc).__name__ + ": " + str(exc), credentials),
        )
    finally:
        signal.alarm(0)
        cleanup = {}
        try:
            if worker is not None:
                cleanup["worker"] = stop_owned_process(worker, worker_identity, RUN)
        except BaseException as exc:
            report.update(
                status="failed", worker_cleanup_error=smoke.sanitized(str(exc), credentials)
            )
        try:
            if worker_log is not None:
                worker_log.close()
                raw = (OUT / "worker.log").read_text()
                (OUT / "worker.log").write_text(smoke.sanitized(raw, credentials))
        except BaseException as exc:
            report.update(status="failed", worker_log_error=smoke.sanitized(str(exc), credentials))
        try:
            if listener is not None:
                listener.close()
            if api is not None:
                if api.poll() is None:
                    api_owned(check_resources=False)
                    api.terminate()
                    try:
                        api.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        api_owned(check_resources=False)
                        api.kill()
                        api.wait(timeout=5)
                cleanup["api_exit_code"] = api.returncode
                cleanup["api_process_absent"] = not psutil.pid_exists(api.pid)
                smoke.require(cleanup["api_process_absent"], "api_process_absence_unverified")
            if api_log is not None:
                api_log.close()
                raw = (OUT / "api.log").read_text()
                (OUT / "api.log").write_text(smoke.sanitized(raw, credentials))
            for key, endpoint in (("api", api_port),):
                if endpoint is not None:
                    with socket.socket() as probe:
                        probe.settimeout(1)
                        cleanup[key + "_port_closed"] = (
                            probe.connect_ex(("127.0.0.1", endpoint)) != 0
                        )
                    smoke.require(cleanup[key + "_port_closed"], key + "_port_still_open")
            cleanup["git_status"] = git("status", "--porcelain", "--untracked-files=all")
            cleanup["archives_unchanged"] = (
                archive_before is None or archive_state() == archive_before
            )
        except BaseException as exc:
            report.update(status="failed", cleanup_error=smoke.sanitized(str(exc), credentials))
        try:
            if create_attempted:
                cleanup.update(
                    smoke.cleanup_owned(
                        runner=smoke.docker_runner,
                        container_id=container,
                        container_name=name,
                        image_id=smoke.IMAGE_ID,
                        run_id=RUN,
                        marker_sha=marker_sha,
                    )
                )
            if port is not None:
                with socket.socket() as probe:
                    probe.settimeout(1)
                    cleanup["postgres_port_closed"] = probe.connect_ex(("127.0.0.1", port)) != 0
                smoke.require(cleanup["postgres_port_closed"], "postgres_port_still_open")
        except BaseException as exc:
            report.update(
                status="failed", container_cleanup_error=smoke.sanitized(str(exc), credentials)
            )
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        report["cleanup"] = cleanup
        save("result.json", report)
        (OUT / "rehearsal-harness.py").write_bytes(Path(__file__).read_bytes())
        print(smoke.evidence_json(report, credentials))
    return 0 if report["status"] == "passed" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--expected-commit")
    parser.add_argument("--expected-tree")
    args = parser.parse_args(argv)
    if not args.execute:
        print(
            json.dumps(
                {
                    "mode": "dry-run",
                    "image": smoke.IMAGE,
                    "registry_requests": 0,
                    "entry": "tiny synthetic API/source/worker/readback; no formal qualification",
                }
            )
        )
        return 0
    if args.output is None:
        parser.error("--execute requires --output outside the checkout")
    if not all(
        value and re.fullmatch(r"[0-9a-f]{40}", value)
        for value in (args.expected_commit, args.expected_tree)
    ):
        parser.error("--execute requires exact --expected-commit and --expected-tree")
    return execute(
        args.output, expected_commit=args.expected_commit, expected_tree=args.expected_tree
    )


if __name__ == "__main__":
    raise SystemExit(main())
