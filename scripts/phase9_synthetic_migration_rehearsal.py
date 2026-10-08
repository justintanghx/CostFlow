#!/usr/bin/env python3
"""Rehearse 086 on a fresh synthetic PG15.8 instance; dry-run unless --execute.

Requires the existing locked dependencies and cached immutable image. No pull,
production backup, external DSN, legacy oracle or formal BUSINESS acceptance.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_local_dump_restore as local  # noqa: E402
import phase9_migration_rollback_reapply as rehearsal  # noqa: E402

IMAGE = "registry-1.docker.io/library/postgres@sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb"
IMAGE_ID = "sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d"
LEGACY_FIXTURE = "tests/fixtures/synthetic_migration_086_legacy.sql"
MAX_SECONDS = 300
ROUTING = ("PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGOPTIONS")


class SmokeFailure(RuntimeError):
    pass


def require(condition, code):
    if not condition:
        raise SmokeFailure(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def sanitized(value, credentials=()):
    rendered = str(value)
    for credential in credentials:
        rendered = rendered.replace(credential, "<redacted>")
    return re.sub(r"postgres(?:ql)?://\S+", "postgresql://<redacted>", rendered)


def evidence_json(value, credentials=()):
    def redact(item):
        if isinstance(item, str):
            return sanitized(item, credentials)
        if isinstance(item, dict):
            return {key: redact(child) for key, child in item.items()}
        if isinstance(item, (tuple, list)):
            return [redact(child) for child in item]
        return item

    return json.dumps(redact(value), indent=2, default=str) + "\n"


def docker_runner(command, **kwargs):
    argv = list(command)
    if argv[0] == "docker":
        argv[1:1] = ["--host", "unix:///var/run/docker.sock"]
        if argv[3] == "run":
            require(argv[-1] == IMAGE, "immutable_image_mismatch")
            argv[-1:-1] = [
                "--pull=never",
                "--platform",
                "linux/amd64",
                "--tmpfs",
                "/var/lib/postgresql/data:rw,size=512m",
                "--memory",
                "768m",
                "--cpus",
                "1",
            ]
    return subprocess.run(argv, **kwargs)


def baseline_declarations(root=ROOT):
    """Tracked synthetic inputs only, including the two retained legacy declarations."""
    sources = [
        ("business_report_snapshots", "business_api/sql/002_report_snapshots.sql"),
        ("cloud_account_requests", "costflow/db.py"),
        ("cloud_rescue_requests", "costflow/db.py"),
        ("cloud_user_project_permissions", "costflow/db.py"),
        ("cloud_audit_log", "admin_service/audit_sync.sql"),
        ("cloud_source_batches", LEGACY_FIXTURE),
        ("cloud_source_rows", LEGACY_FIXTURE),
    ]
    result = []
    for table, source in sources:
        raw = (root / source).read_bytes()
        match = re.search(
            r"^[ \t]*create table if not exists (?:public\.)?" + table + r"\s*\(.*?\n\s*\);",
            raw.decode(),
            re.I | re.S | re.M,
        )
        require(match is not None, "baseline_declaration_missing:" + table)
        declaration = match.group()
        result.append(
            (
                declaration,
                {
                    "table": table,
                    "source": source,
                    "source_sha256": hashlib.sha256(raw).hexdigest(),
                    "declaration_sha256": hashlib.sha256(declaration.encode()).hexdigest(),
                },
            )
        )
    return result


def cleanup_owned(*, runner, container_id, container_name, image_id, run_id, marker_sha):
    """Delete only the exact owned instance and positively verify its absence."""
    if container_id is None:
        lookup = runner(
            ["docker", "inspect", "--format", "{{.Id}}", container_name],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if lookup.returncode:
            require(
                "No such object:" in lookup.stderr or "No such container:" in lookup.stderr,
                "container_cleanup_lookup_unavailable",
            )
            return {"attempted": False, "container_absent": True}
        container_id = lookup.stdout.strip()
    require(local.CONTAINER_ID_RE.fullmatch(container_id), "cleanup_container_id_invalid")
    local._verify_container_identity(
        runner=runner,
        container_id=container_id,
        container_name=container_name,
        image_id=image_id,
        run_id=run_id,
        dump_sha256=marker_sha,
        timeout=20,
    )
    removed = runner(
        ["docker", "rm", "--force", "--volumes", container_id],
        capture_output=True,
        text=True,
        timeout=30,
    )
    require(
        removed.returncode == 0 and removed.stdout.strip() == container_id,
        "owned_container_remove_failed",
    )
    listing = runner(
        [
            "docker",
            "container",
            "ls",
            "--all",
            "--no-trunc",
            "--filter",
            "id=" + container_id,
            "--format",
            "{{.ID}}",
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    require(
        listing.returncode == 0 and not listing.stdout.strip(), "owned_container_absence_unverified"
    )
    return {"attempted": True, "container_absent": True, "owned_tmpfs_data_removed": True}


def verify_readback(before, after, receipt, manifest_sha):
    require(before == after, "independent_snapshot_drift")
    require(
        rehearsal.current_snapshot_proof_valid(receipt, manifest_sha),
        "current_snapshot_proof_invalid",
    )


def snapshot(dsn, spec):
    import phase9_capture_business_restore_expected as capture
    import psycopg

    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as connection:
        capture._begin_read_only_snapshot(connection)
        connection.execute("set local statement_timeout='15s'")
        manifest, counts = capture._capture_manifest(connection, spec)
        schema = rehearsal._capture_state(connection)
        ledger = connection.execute(rehearsal.FULL_LEDGER_SQL).fetchall()
        objects = connection.execute("""select n.nspname,c.relname,r.rolname,c.relacl::text,
            c.relrowsecurity,c.relforcerowsecurity from pg_class c
            join pg_namespace n on n.oid=c.relnamespace join pg_roles r on r.oid=c.relowner
            where n.nspname in ('public','auth') and c.relkind in ('r','p','S','v') order by 1,2""").fetchall()
        namespaces = connection.execute("""select n.nspname,r.rolname,n.nspacl::text
            from pg_namespace n join pg_roles r on r.oid=n.nspowner
            where n.nspname in ('public','auth') order by 1""").fetchall()
        functions = connection.execute("""select n.nspname,p.proname,
            pg_get_function_identity_arguments(p.oid),r.rolname,p.proacl::text
            from pg_proc p join pg_namespace n on n.oid=p.pronamespace
            join pg_roles r on r.oid=p.proowner where n.nspname in ('public','auth') order by 1,2,3""").fetchall()
        constraint = connection.execute("""select c.oid,c.conname,c.convalidated,c.condeferrable,
            c.condeferred,c.connoinherit,pg_get_expr(c.conbin,c.conrelid) from pg_constraint c
            where c.conrelid='public.business_flow_content_nodes'::regclass order by c.conname""").fetchall()
        roles = connection.execute("""select rolname,rolcanlogin,rolsuper,rolinherit,rolcreaterole,
            rolcreatedb,rolreplication,rolbypassrls,rolconfig::text from pg_roles
            where rolname in ('supabase_admin','costflow_business','anon','authenticated') order by 1""").fetchall()
        identity = connection.execute("""select current_database(),current_user,
            current_setting('server_version_num'),system_identifier::text from pg_control_system()""").fetchone()
        database_acl = connection.execute("""select r.rolname,d.datacl::text from pg_database d
            join pg_roles r on r.oid=d.datdba where d.datname=current_database()""").fetchone()
        connection.rollback()
    return {
        "manifest": manifest,
        "counts": counts,
        "schema": schema,
        "ledger": ledger,
        "object_owner_acl_rls": objects,
        "schema_owner_acl": namespaces,
        "function_owner_acl": functions,
        "constraints_with_oid": constraint,
        "roles": roles,
        "identity": identity,
        "database_acl": database_acl,
    }


def seed_database(admin_dsn, runtime_dsn, declarations, *, canonical_sessions=False):
    """Reuse the retained CI fixture sequence with the helper's actual admin role."""
    from unittest.mock import patch

    import psycopg

    from scripts.phase9_shadow_gate import LEDGER_SQL, _apply_migrations, discover_migrations
    from tests import test_business_api_postgres_roundtrip as seed

    with psycopg.connect(admin_dsn) as connection:
        require(
            connection.execute(
                "select count(*) from pg_tables where schemaname='public'"
            ).fetchone()[0]
            == 0,
            "seed_database_not_empty",
        )
        for declaration, _ in declarations:
            connection.execute(declaration)
    # Only namespace selection is adapted, as in prepare_ci_postgres.py; SQL is real.
    with patch.dict(
        os.environ,
        COSTFLOW_TEST_POSTGRES_DSN=runtime_dsn,
        COSTFLOW_TEST_POSTGRES_ADMIN_DSN=admin_dsn,
        COSTFLOW_TEST_POSTGRES_TARGET="shadow",
    ):
        with patch.object(seed, "_postgres_test_target", return_value=("public", True)):
            lifecycle = seed.postgres_dsn.__wrapped__(SimpleNamespace(param="060_uuid" if canonical_sessions else "060"))
            try:
                next(lifecycle)
                with psycopg.connect(admin_dsn) as connection:
                    migrations = discover_migrations(ROOT)
                    executed = {
                        "001",
                        "003",
                        "007",
                        "009",
                        "010",
                        "013",
                        "015",
                        "016",
                        "017",
                        "019",
                        "025",
                        "026",
                        "027",
                        "028",
                        *[f"{v:03d}" for v in range(31, 61)],
                    }
                    connection.execute(LEDGER_SQL)
                    for migration in migrations:
                        if migration.version in executed:
                            connection.execute(
                                "insert into public.phase9_shadow_migrations(migration_version,filename,sha256) values (%s,%s,%s)",
                                (migration.version, migration.filename, migration.sha256),
                            )
                    return _apply_migrations(connection, migrations, database="costflow_shadow")
            finally:
                lifecycle.close()


def execute(output):
    import phase9_capture_business_restore_expected as capture
    import phase9_restore_business_verify as verify
    import psycopg
    from psycopg import sql

    stage = "source_preflight"
    run_id = "synthetic-086-" + uuid.uuid4().hex
    name = "costflow-" + run_id
    password, runtime_password = secrets.token_hex(24), secrets.token_hex(24)
    credentials = (password, runtime_password)
    container_id = image_id = None
    create_attempted = False
    report = {
        "evidence_type": "costflow.synthetic_migration_smoke.v1",
        "synthetic": True,
        "scope": "086 SQL rehearsal only; no formal BUSINESS or production-backup acceptance",
        "status": "running",
        "image": IMAGE,
        "run_id": run_id,
        "restore_role": local.RESTORE_ROLE,
        "incremental_monetary_spending_usd": 0,
        "production_access": False,
        "business_gate_executed": False,
        "cleanup": {"attempted": False},
    }

    def save(filename, value):
        (output / filename).write_text(evidence_json(value, credentials))

    def ownership():
        local._verify_container_identity(
            runner=docker_runner,
            container_id=container_id,
            container_name=name,
            image_id=image_id,
            run_id=run_id,
            dump_sha256=marker_sha,
            timeout=20,
        )

    def dsn(role, credential, database):
        return f"postgresql://{role}:{quote(credential, safe='')}@127.0.0.1:{port}/{database}?connect_timeout=5"

    # Current child forbids query parameters: keep connect_timeout at the libpq default here.
    def target_dsn_for(database):
        return f"postgresql://{local.RESTORE_ROLE}:{quote(password, safe='')}@127.0.0.1:{port}/{database}"

    def invoke(filename, *, changed_dsn=None, changes=None):
        argv = [
            "--apply",
            "--mode",
            "current-snapshot-086",
            "--dsn-env",
            "COSTFLOW_SYNTHETIC_MIGRATION_DSN",
            "--expected-database",
            database,
            "--approve-disposable-target",
            database,
            "--expected-commit",
            report["head"],
            "--expected-tree",
            report["tree"],
            "--expected-source-archive-sha256",
            archive_sha,
            "--expected-manifest",
            str(manifest_path),
            "--expected-manifest-sha256",
            manifest_sha,
        ]
        for key, value in (changes or {}).items():
            argv[argv.index(key) + 1] = value
        env = dict(
            os.environ,
            COSTFLOW_SYNTHETIC_MIGRATION_DSN=changed_dsn or target_dsn,
            PYTHONDONTWRITEBYTECODE="1",
        )
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "scripts/phase9_migration_rollback_reapply.py"),
                *argv,
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        receipt = json.loads(child.stdout)
        save(filename, {"exit_code": child.returncode, "receipt": receipt, "stderr": child.stderr})
        return child.returncode, receipt

    def expire(signum, _frame):
        raise SmokeFailure(
            "bounded_runtime_timeout" if signum == signal.SIGALRM else "execution_interrupted"
        )

    previous_handlers = {
        signum: signal.signal(signum, expire)
        for signum in (signal.SIGALRM, signal.SIGTERM, signal.SIGINT)
    }
    signal.alarm(MAX_SECONDS)
    try:
        require(not any(os.environ.get(k) for k in ROUTING), "alternate_libpq_routing_forbidden")
        require(
            not subprocess.check_output(
                ["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT
            ),
            "checkout_must_be_clean",
        )
        for key, args in (
            ("head", ["HEAD"]),
            ("tree", ["HEAD^{tree}"]),
            ("branch", ["--abbrev-ref", "HEAD"]),
        ):
            report[key] = subprocess.check_output(
                ["git", "rev-parse", *args], cwd=ROOT, text=True
            ).strip()
        archive_sha = hashlib.sha256(
            subprocess.check_output(["git", "archive", "--format=tar", report["head"]], cwd=ROOT)
        ).hexdigest()
        declarations = baseline_declarations()
        save("baseline-declarations.json", [metadata for _, metadata in declarations])
        report["source_archive_sha256"] = archive_sha
        rehearsal.current_rehearsal_contract(ROOT)
        marker = ROOT / "business_api/sql/086_flow_digest_check_cost.sql"
        marker_sha = hashlib.sha256(marker.read_bytes()).hexdigest()
        report.update(fixture_marker_sha256=marker_sha, fixture_marker_is_backup=False)
        stage = "cached_image_identity"
        image_id, digests = local._image_provenance(runner=docker_runner, image=IMAGE, timeout=20)
        require(image_id == IMAGE_ID, "image_config_digest_mismatch")
        report.update(image_id=image_id, repo_digests=digests)
        stage = "container_create"
        create_attempted = True
        container_id = local._create_container(
            runner=docker_runner,
            dump_path=marker,
            dump_sha256=marker_sha,
            image=IMAGE,
            container_name=name,
            run_id=run_id,
            password=password,
            timeout=30,
        )
        report["container_id"] = container_id
        ownership()
        port = local._loopback_port(runner=docker_runner, container_id=container_id, timeout=20)
        report["loopback_port"] = port
        stage = "postgres_ready"
        attempts, _ = local._wait_ready(
            runner=docker_runner,
            container_id=container_id,
            database=local.ADMIN_DATABASE,
            timeout=20,
            sleeper=time.sleep,
        )
        report["ready_attempts"] = attempts
        local._verify_restore_role(
            runner=docker_runner,
            container_id=container_id,
            database=local.ADMIN_DATABASE,
            timeout=20,
        )
        stage = "synthetic_seed"
        admin_dsn = dsn(local.RESTORE_ROLE, password, local.ADMIN_DATABASE)
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            require(
                connection.execute(
                    "select current_database(),current_user,current_setting('server_version_num')"
                ).fetchone()
                == (local.ADMIN_DATABASE, local.RESTORE_ROLE, "150008"),
                "server_identity_mismatch",
            )
            connection.execute(
                sql.SQL(
                    "create role costflow_business login nosuperuser nocreatedb nocreaterole noreplication nobypassrls password {}"
                ).format(sql.Literal(runtime_password))
            )
            for role in ("anon", "authenticated"):
                connection.execute(
                    sql.SQL("create role {} nologin nosuperuser nobypassrls").format(
                        sql.Identifier(role)
                    )
                )
            connection.execute(
                sql.SQL("create database costflow_shadow owner {}").format(
                    sql.Identifier(local.RESTORE_ROLE)
                )
            )
        report["seed_actual_migration_result"] = seed_database(
            dsn(local.RESTORE_ROLE, password, "costflow_shadow"),
            dsn("costflow_business", runtime_password, "costflow_shadow"),
            declarations,
        )
        database = "costflow_staging_" + uuid.uuid4().hex[:16]
        report["database"] = database
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            connection.execute(
                sql.SQL("create database {} template costflow_shadow owner {}").format(
                    sql.Identifier(database), sql.Identifier(local.RESTORE_ROLE)
                )
            )
        target_dsn = target_dsn_for(database)
        local._ensure_restore_schemas(
            runner=docker_runner,
            container_id=container_id,
            database=database,
            schemas=["auth"],
            timeout=20,
        )
        with psycopg.connect(target_dsn, connect_timeout=5) as connection:
            connection.execute(
                "insert into public.cloud_project_master(org_id,project_id,project_name) values ('local','synthetic-086','Disposable synthetic migration smoke')"
            )
            connection.execute(
                "insert into public.business_flow_content_heads(org_id,scope_hash,scope_identity,revision,event_sequence,manifest) values ('local',%s,'{}','synthetic-086',0,'{\"schema\":\"flow_bucket_root.v1\"}')",
                ("1" * 64,),
            )
            connection.execute(
                "insert into public.business_flow_content_nodes(org_id,scope_hash,row_id,bucket_id,row_hash) values ('local',%s,'synthetic-086-node',get_byte(sha256(convert_to('synthetic-086-node','UTF8')),0),%s)",
                ("1" * 64, "a" * 64),
            )
            connection.execute(
                "insert into auth.users(id) values ('00000000-0000-4000-8000-000000000086')"
            )
            connection.execute(
                "insert into auth.mfa_factors(user_id,id,factor_type,status) values ('00000000-0000-4000-8000-000000000086','00000000-0000-4000-8000-000000000087','totp','verified')"
            )
        tables, contract = capture.restore_contract("2.4.6")
        spec = capture.CaptureSpec(
            tables,
            contract,
            capture.CAPTURE_SPEC.role,
            capture.CAPTURE_SPEC.table_privileges,
            capture.CAPTURE_SPEC.schema_privileges,
        )
        capture._validate_spec(spec, "2.4.6")
        stage = "before_snapshot"
        before = snapshot(target_dsn, spec)
        save("before.json", before)
        report["capture_counts"] = before["counts"]
        manifest_path = output / "synthetic-expected-manifest.json"
        manifest_path.write_bytes(capture._artifact_bytes(before["manifest"]))
        manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        report["expected_manifest_sha256"] = manifest_sha
        expected, actual_sha = verify._load_expected_manifest(str(manifest_path), "2.4.6")
        with psycopg.connect(target_dsn, connect_timeout=5) as connection:
            validation = verify._verify(connection, expected, actual_sha)
            save("synthetic-contract-check.json", validation)
            connection.rollback()
        require(validation["status"] == "passed", "synthetic_baseline_contract_failed")
        stage = "negative_controls"
        negatives = []
        for filename, changes, error, changed in [
            (
                "negative-approval.json",
                {"--approve-disposable-target": "costflow_staging_wrongtarget"},
                "current_snapshot_disposable_approval_required",
                None,
            ),
            (
                "negative-manifest.json",
                {"--expected-manifest-sha256": "0" * 64},
                "current_snapshot_manifest_changed",
                None,
            ),
            (
                "negative-routing.json",
                {},
                "current_snapshot_alternate_routing_forbidden",
                target_dsn + "?options=-csearch_path=public",
            ),
        ]:
            code, receipt = invoke(filename, changes=changes, changed_dsn=changed)
            require(
                code != 0 and receipt.get("error_code") == error, "negative_control_failed:" + error
            )
            negatives.append(error)
        with psycopg.connect(target_dsn, connect_timeout=5) as connection:
            old = connection.execute(
                "select sha256 from public.phase9_shadow_migrations where migration_version='086'"
            ).fetchone()[0]
            connection.execute(
                "update public.phase9_shadow_migrations set sha256=%s where migration_version='086'",
                ("0" * 64,),
            )
        try:
            code, receipt = invoke("negative-ledger.json")
            require(
                code != 0 and receipt.get("error_code") == "current_snapshot_ledger_mismatch",
                "ledger_negative_control_failed",
            )
            negatives.append(receipt["error_code"])
        finally:
            with psycopg.connect(target_dsn, connect_timeout=5) as connection:
                connection.execute(
                    "update public.phase9_shadow_migrations set sha256=%s where migration_version='086'",
                    (old,),
                )
        with psycopg.connect(target_dsn, autocommit=True, connect_timeout=5) as connection:
            for invalid in ("A" * 64, "a" * 63, "a" * 65, "g" * 64):
                try:
                    with connection.transaction():
                        connection.execute(
                            "update public.business_flow_content_nodes set row_hash=%s where row_id='synthetic-086-node'",
                            (invalid,),
                        )
                    raise SmokeFailure("invalid_digest_accepted")
                except psycopg.errors.CheckViolation as error:
                    require(error.sqlstate == "23514", "digest_negative_control_wrong_sqlstate")
        negatives.append("four_invalid_digests_rejected_23514")
        report["negative_controls"] = negatives
        stage = "current_snapshot_086_rehearsal"
        ownership()
        code, receipt = invoke("current-snapshot-rehearsal.json")
        report.update(
            smoke_exit_code=code,
            smoke_status=receipt.get("status"),
            smoke_error_code=receipt.get("error_code"),
        )
        stage = "after_snapshot"
        after = snapshot(target_dsn, spec)
        save("after.json", after)
        report.update(
            before_sha256=digest(before),
            after_sha256=digest(after),
            independent_before_after_equal=before == after,
        )
        require(code == 0 and receipt.get("status") == "passed", "current_snapshot_child_failed")
        verify_readback(before, after, receipt, manifest_sha)
        report.update(current_snapshot_proof_valid=True, status="passed")
    except Exception as error:
        report.update(
            status="failed",
            failure_stage=stage,
            sanitized_error=sanitized(str(error), credentials)[-3000:],
        )
    finally:
        signal.alarm(0)
        if create_attempted:
            try:
                report["cleanup"] = cleanup_owned(
                    runner=docker_runner,
                    container_id=container_id,
                    container_name=name,
                    image_id=image_id,
                    run_id=run_id,
                    marker_sha=marker_sha,
                )
            except Exception as error:
                report.update(status="failed", cleanup_error=sanitized(str(error), credentials))
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        report["final_git_status"] = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT, text=True
        )
        if report["final_git_status"]:
            report.update(status="failed", source_error="checkout_changed")
        save("result.json", report)
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute", action="store_true", help="Create one owned disposable synthetic instance"
    )
    parser.add_argument("--output", type=Path, help="New evidence directory outside the checkout")
    args = parser.parse_args(argv)
    if not args.execute:
        print(
            json.dumps(
                {
                    "status": "dry_run",
                    "synthetic": True,
                    "image": IMAGE,
                    "image_pull": False,
                    "max_runtime_seconds": MAX_SECONDS,
                    "resources": {"cpus": 1, "memory_mib": 768, "tmpfs_mib": 512},
                    "execute_command": "python -B scripts/phase9_synthetic_migration_rehearsal.py --execute --output <new-external-directory>",
                    "formal_business_qualified": False,
                },
                indent=2,
            )
        )
        return 0
    if not sys.platform.startswith("linux"):
        parser.error("This bounded runtime entry requires Linux")
    if not args.output:
        parser.error("--execute requires --output")
    if Path.cwd().resolve() != ROOT:
        parser.error("Run --execute from the repository root; retained seed inputs use that cwd")
    output = args.output.resolve()
    if output == ROOT or ROOT in output.parents or output.exists():
        parser.error("--output must be a new directory outside the checkout")
    output.mkdir(parents=True, exist_ok=False)
    sys.dont_write_bytecode = True
    return execute(output)


if __name__ == "__main__":
    raise SystemExit(main())
