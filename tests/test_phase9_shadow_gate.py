from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import phase9_shadow_gate as mod  # noqa: E402


def _migration_root(tmp_path: Path) -> tuple[Path, list[tuple[str, str, str]]]:
    sql_dir = tmp_path / "business_api" / "sql"
    sql_dir.mkdir(parents=True)
    expected: list[tuple[str, str, str]] = []
    for version in mod.MIGRATION_VERSIONS:
        name = f"{version}_gate_test.sql"
        payload = f"select '{version}' as migration_marker;\n"
        (sql_dir / name).write_text(payload, encoding="utf-8", newline="\n")
        expected.append((version, name, hashlib.sha256(payload.encode("utf-8")).hexdigest()))
    return tmp_path, expected


def test_contract_identity_normalization_does_not_fabricate_business_revisions() -> None:
    sql = (
        ROOT / "business_api" / "sql" / "041_contract_project_identity_normalization.sql"
    ).read_text(encoding="utf-8")

    assert "project_id=project.project_id" in sql
    assert "project_id=contract.project_id" in sql
    assert "revision=contract.revision+1" not in sql
    assert "revision=line.revision+1" not in sql
    assert (
        sql.index(
            "alter table public.cloud_contract_ledger\n  disable trigger cf_reject_stale_write"
        )
        < sql.index("update public.cloud_contract_ledger contract")
        < sql.index(
            "alter table public.cloud_contract_ledger\n  enable trigger cf_reject_stale_write"
        )
    )
    assert (
        sql.index(
            "alter table public.cloud_contract_ledger_lines\n"
            "  disable trigger cf_reject_stale_write"
        )
        < sql.index("update public.cloud_contract_ledger_lines line")
        < sql.index(
            "alter table public.cloud_contract_ledger_lines\n  enable trigger cf_reject_stale_write"
        )
    )


class _Result:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)


class _Transaction(AbstractContextManager):
    def __init__(self, connection: _Connection) -> None:
        self.connection = connection

    def __enter__(self):
        self.connection.transactions += 1
        return self

    def __exit__(self, exc_type, _exc, _traceback):
        if exc_type is None:
            self.connection.commits += 1
        else:
            self.connection.rollbacks += 1
        return False


class _Connection:
    def __init__(
        self,
        *,
        database: str = "costflow_shadow",
        lock_acquired: bool = True,
        restricted_role: bool = False,
        migration_capable: bool = True,
        ledger=None,
    ) -> None:
        self.database = database
        self.lock_acquired = lock_acquired
        self.restricted_role = restricted_role
        self.migration_capable = migration_capable
        self.ledger = dict(ledger or {})
        self.calls: list[tuple[str, object]] = []
        self.migration_order: list[str] = []
        self.transactions = 0
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def transaction(self):
        return _Transaction(self)

    def execute(self, sql: str, params=None):
        normalized = " ".join(sql.lower().split())
        self.calls.append((normalized, params))
        if normalized.startswith("select current_database()"):
            return _Result([(self.database,)])
        if "as restricted_role" in normalized and "as migration_capable" in normalized:
            return _Result(
                [
                    {
                        "restricted_role": self.restricted_role,
                        "migration_capable": self.migration_capable,
                    }
                ]
            )
        if "pg_try_advisory_xact_lock" in normalized:
            return _Result([(self.lock_acquired,)])
        if normalized.startswith("select migration_version"):
            return _Result(
                [
                    {
                        "migration_version": version,
                        "filename": filename,
                        "sha256": checksum,
                    }
                    for version, (filename, checksum) in sorted(self.ledger.items())
                ]
            )
        if normalized.startswith("insert into public.phase9_shadow_migrations"):
            version, filename, checksum = params
            self.ledger[str(version)] = (str(filename), str(checksum))
            return _Result()
        if "as migration_marker" in normalized:
            self.migration_order.append(normalized.split("'")[1])
        return _Result()

    def close(self):
        self.closed = True


class _SeededMigrationError(RuntimeError):
    def __init__(self, *, secret: str, raw_sql: str, sqlstate: str) -> None:
        self.sqlstate = sqlstate
        super().__init__(f"migration failed: {secret}; {raw_sql}")


class _FailingMigrationConnection(_Connection):
    def __init__(self, error: _SeededMigrationError) -> None:
        super().__init__()
        self.error = error

    def execute(self, sql: str, params=None):
        if "as migration_marker" in " ".join(sql.lower().split()):
            raise self.error
        return super().execute(sql, params)


class _FailingTransaction(_Transaction):
    def __init__(self, connection: _Connection, error: _SeededMigrationError) -> None:
        super().__init__(connection)
        self.error = error

    def __enter__(self):
        self.connection.transactions += 1
        raise self.error


class _FailingSetupConnection(_Connection):
    def __init__(self, error: _SeededMigrationError, boundary: str) -> None:
        super().__init__()
        self.error = error
        self.boundary = boundary

    def transaction(self):
        if self.boundary == "transaction_entry":
            return _FailingTransaction(self, self.error)
        return super().transaction()

    def execute(self, sql: str, params=None):
        normalized = " ".join(sql.lower().split())
        matches = {
            "database_identity_check": normalized.startswith("select current_database()"),
            "advisory_lock_setup": "pg_try_advisory_xact_lock" in normalized,
            "set_local_setup": normalized.startswith("set local"),
            "ledger_initialization": normalized.startswith("create table if not exists"),
            "ledger_inventory_read": normalized.startswith("select migration_version"),
        }
        if matches.get(self.boundary):
            raise self.error
        return super().execute(sql, params)


def _output(capsys) -> tuple[str, dict[str, object]]:
    raw = capsys.readouterr().out
    return raw, json.loads(raw)


def _apply_args() -> list[str]:
    return [
        "--apply",
        "--runtime-dsn-env",
        "SHADOW_DSN_REF",
        "--migration-dsn-env",
        "SHADOW_MIGRATION_DSN_REF",
    ]


def _shadow_env(runtime_dsn: str) -> dict[str, str]:
    return {
        "SHADOW_DSN_REF": runtime_dsn,
        "SHADOW_MIGRATION_DSN_REF": "postgresql://migrator:separate-secret@db/costflow_shadow",
    }


def test_default_plan_lists_ordered_hashes_and_never_opens(tmp_path, capsys):
    root, expected = _migration_root(tmp_path)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("dry-run must not open a connection or subprocess")

    exit_code = mod.main(
        [],
        root=root,
        environ={"SHADOW_DSN_REF": "postgresql://u:secret@db/costflow_shadow"},
        connector=forbidden,
        test_runner=forbidden,
    )

    assert exit_code == 0
    raw, payload = _output(capsys)
    assert payload["status"] == "planned"
    assert payload["connection_opened"] is False
    assert [
        (item["version"], item["filename"], item["sha256"]) for item in payload["migrations"]
    ] == expected
    assert payload["tests"]["real_postgres"] == [
        "tests/test_business_api_postgres_roundtrip.py",
        "tests/test_phase9_shadow_postgres_gate.py",
    ]
    assert "tests/test_flow_projection_jobs.py" in payload["tests"]["local_contract"]
    assert "secret" not in raw


def test_repository_catalog_keeps_pg15_plpgsql_syntax_and_ordered_hashes():
    migrations = mod.discover_migrations()

    expected_versions = tuple(f"{number:03d}" for number in range(13, 87)) + ("090", "091", "092", "093")
    assert tuple(migration.version for migration in migrations) == expected_versions
    assert mod.MIGRATION_VERSIONS == expected_versions
    by_version = {migration.version: migration for migration in migrations}
    assert by_version["090"].filename == "090_recovery_input_revisions.sql"
    assert by_version["021"].filename == "021_unified_diagnostics_retention.sql"
    assert "get diagnostics deleted_count = row_count;" in by_version["021"].sql
    assert "get diagnostics row_count = deleted_count;" not in by_version["021"].sql
    assert by_version["023"].filename == "023_import_lifecycle.sql"
    assert "end;\n$$;" in by_version["023"].sql.replace("\r\n", "\n")
    assert by_version["030"].filename == "030_business_runtime_write_contract.sql"
    assert "grant select, insert, update" in by_version["030"].sql
    assert "revoke delete" in by_version["030"].sql
    assert "prune_business_diagnostics_events" in by_version["030"].sql
    assert by_version["031"].filename == "031_cloud_runtime_authority.sql"
    assert "business_change_events" in by_version["031"].sql
    assert "business_source_snapshot_manifests" in by_version["031"].sql
    assert by_version["032"].filename == "032_runtime_role_acl_closure.sql"
    assert "costflow_business_session_select" in by_version["032"].sql
    assert "costflow_business_master_insert" in by_version["032"].sql
    assert by_version["033"].filename == "033_compute_job_cancel_progress.sql"
    assert "cancel_requested_at" in by_version["033"].sql
    assert by_version["034"].filename == "034_flow_leaf_project_scope_index.sql"
    assert "idx_business_flow_projection_leaf_project_scope" in by_version["034"].sql
    assert by_version["035"].filename == "035_cost_code_projection_scan.sql"
    assert "business_cost_code_projection_scan_outputs" in by_version["035"].sql
    assert by_version["036"].filename == "036_project_rollup_snapshots.sql"
    assert "business_project_rollup_snapshot_rows" in by_version["036"].sql
    assert by_version["037"].filename == "037_off_process_parent_payments.sql"
    assert "cloud_off_process_payments" in by_version["037"].sql
    assert by_version["038"].filename == "038_source_fingerprint_output_identity.sql"
    assert "(source_key, output_revision)" in by_version["038"].sql
    assert by_version["039"].filename == "039_contract_attribution_projection.sql"
    assert "business_contract_attribution_rows" in by_version["039"].sql
    assert by_version["040"].filename == "040_flow_leaf_semantic_metadata.sql"
    assert "warning_flags" in by_version["040"].sql
    assert by_version["041"].filename == "041_contract_project_identity_normalization.sql"
    assert "unique_projects" in by_version["041"].sql
    assert by_version["042"].filename == "042_ramp_identity_v2.sql"
    assert "canonical_fingerprint" in by_version["042"].sql
    assert "canonical_content_hash" in by_version["042"].sql
    assert "source_form_key" in by_version["042"].sql
    assert by_version["043"].filename == "043_phase7_read_plan_indexes.sql"
    assert "idx_business_contract_attribution_contract_ids" not in by_version["043"].sql
    assert "idx_business_flow_leaf_global_contract_row" in by_version["043"].sql
    assert "idx_business_flow_leaf_global_contract_code" in by_version["043"].sql
    assert "idx_business_flow_leaf_global_contract_section" in by_version["043"].sql
    assert "idx_business_flow_leaf_global_contract_division" in by_version["043"].sql
    assert "contract_match_code text" in by_version["043"].sql
    assert "effective_match_key text" in by_version["043"].sql
    assert "idx_business_vendor_resolution_effective_match" in by_version["043"].sql
    assert "idx_source_transactions_normalized_payee" not in by_version["043"].sql
    for migration in migrations:
        sql = (mod.ROOT / "business_api" / "sql" / migration.filename).read_text(encoding="utf-8")
        assert (
            migration.sha256
            == hashlib.sha256(mod._canonical_sql_text(sql).encode("utf-8")).hexdigest()
        )


def test_catalog_normalizes_sql_line_endings_but_rejects_content_change(tmp_path):
    root, _expected = _migration_root(tmp_path)
    migration_path = root / "business_api" / "sql" / "018_gate_test.sql"
    baseline = {item.version: item.sha256 for item in mod.discover_migrations(root)}

    lf_payload = migration_path.read_text(encoding="utf-8")
    migration_path.write_bytes(lf_payload.replace("\n", "\r\n").encode("utf-8"))
    crlf = {item.version: item.sha256 for item in mod.discover_migrations(root)}
    assert crlf["018"] == baseline["018"]

    migration_path.write_text(lf_payload + "select 'changed';\n", encoding="utf-8")
    changed = {item.version: item.sha256 for item in mod.discover_migrations(root)}
    assert changed["018"] != baseline["018"]


def test_deployed_compatibility_allowlist_is_exact_and_does_not_rewrite_ledger():
    migrations = {migration.filename: migration for migration in mod.discover_migrations()}
    selected = tuple(migrations[filename] for filename in sorted(mod.DEPLOYED_COMPATIBLE_SHA256))
    ledger = {
        migration.version: (
            migration.filename,
            next(iter(mod.DEPLOYED_COMPATIBLE_SHA256[migration.filename])),
        )
        for migration in selected
    }
    original = dict(ledger)
    connection = _Connection(ledger=ledger)

    result = mod._apply_migrations(connection, selected)

    assert result == {
        "applied": [],
        "already_applied": [migration.version for migration in selected],
    }
    assert connection.ledger == original
    for migration in selected:
        deployed = mod.DEPLOYED_COMPATIBLE_SHA256[migration.filename]
        assert deployed.issubset(migration.compatible_sha256)
        assert all(migration.accepts_checksum(value) for value in deployed)
        assert not migration.accepts_checksum("0" * 64)


def test_deployed_compatibility_allowlist_is_bound_to_exact_filename(tmp_path):
    root, _expected = _migration_root(tmp_path)
    migrations = {migration.version: migration for migration in mod.discover_migrations(root)}

    for filename, checksums in mod.DEPLOYED_COMPATIBLE_SHA256.items():
        migration = migrations[filename[:3]]
        assert migration.filename != filename
        assert not any(migration.accepts_checksum(value) for value in checksums)


def test_lf_source_catalog_accepts_exact_mixed_041_deployed_checksum(tmp_path):
    sql_dir = tmp_path / "business_api" / "sql"
    sql_dir.mkdir(parents=True)
    for migration in mod.discover_migrations():
        (sql_dir / migration.filename).write_text(
            migration.sql,
            encoding="utf-8",
            newline="\n",
        )

    migrations = {migration.version: migration for migration in mod.discover_migrations(tmp_path)}
    migration_041 = migrations["041"]
    deployed_041 = next(
        iter(mod.DEPLOYED_COMPATIBLE_SHA256["041_contract_project_identity_normalization.sql"])
    )

    assert hashlib.sha256(migration_041.sql.encode("utf-8")).hexdigest() != deployed_041
    assert migration_041.accepts_checksum(deployed_041)


def test_042_remains_canonical_only():
    migration = {item.version: item for item in mod.discover_migrations()}["042"]
    crlf_sha256 = hashlib.sha256(migration.sql.replace("\n", "\r\n").encode("utf-8")).hexdigest()

    assert migration.compatible_sha256 == ()
    assert crlf_sha256 != migration.sha256
    assert not migration.accepts_checksum(crlf_sha256)


def test_historical_031_shape_has_code_owned_038_forward_convergence():
    migration_038 = {item.version: item for item in mod.discover_migrations()}["038"]
    normalized = " ".join(migration_038.sql.casefold().split())

    assert "drop constraint if exists business_source_fingerprint_outputs_pkey" in normalized
    assert "drop constraint if exists business_source_fingerprint_outputs_job_id_key" in normalized
    assert (
        "add constraint business_source_fingerprint_outputs_pkey primary key (job_id)" in normalized
    )
    assert (
        "create unique index if not exists "
        "idx_business_source_fingerprint_scope_revision on "
        "public.business_source_fingerprint_outputs(source_key, output_revision)" in normalized
    )


def test_catalog_fails_closed_when_required_035_is_missing(tmp_path):
    root, _expected = _migration_root(tmp_path)
    (root / "business_api" / "sql" / "035_gate_test.sql").unlink()

    with pytest.raises(mod.GateFailure) as failure:
        mod.discover_migrations(root)

    assert failure.value.error_code == "migration_catalog_incomplete"
    assert failure.value.exit_code == mod.EXIT_CONFIG
    assert failure.value.context == {"version": "035"}


def test_apply_orders_migrations_and_keeps_dsn_only_in_child_env(tmp_path, capsys):
    root, expected = _migration_root(tmp_path)
    runtime_secret = "postgresql://costflow_business:runtime-secret@db/costflow_shadow"
    migration_secret = "postgresql://migrator:migration-secret@db/costflow_shadow"
    connection = _Connection()
    observed: dict[str, object] = {}

    def connector(dsn: str):
        observed["connector_dsn"] = dsn
        return connection

    def test_runner(command, *, env, cwd):
        observed.update(command=command, env=env, cwd=cwd)
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=f"private output {runtime_secret}".encode(),
            stderr=b"",
        )

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ={
            "SHADOW_DSN_REF": runtime_secret,
            "SHADOW_MIGRATION_DSN_REF": migration_secret,
            "KEEP_ME": "safe",
        },
        connector=connector,
        test_runner=test_runner,
    )

    assert exit_code == 0
    raw, payload = _output(capsys)
    assert payload["status"] == "passed"
    assert payload["migration_result"]["applied"] == [item[0] for item in expected]
    assert connection.migration_order == [item[0] for item in expected]
    assert sum("pg_try_advisory_xact_lock" in sql for sql, _ in connection.calls) == 1
    assert connection.transactions == connection.commits == 1
    assert connection.closed is True
    assert observed["connector_dsn"] == migration_secret
    assert migration_secret not in observed["command"]
    assert observed["env"]["COSTFLOW_TEST_POSTGRES_DSN"] == runtime_secret
    assert observed["env"]["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"] == migration_secret
    assert "SHADOW_DSN_REF" not in observed["env"]
    assert "SHADOW_MIGRATION_DSN_REF" not in observed["env"]
    assert observed["env"]["KEEP_ME"] == "safe"
    assert runtime_secret not in raw
    assert migration_secret not in raw
    assert "runtime-secret" not in json.dumps(payload)
    assert "migration-secret" not in json.dumps(payload)
    assert payload["test_result"]["stdout_bytes"] > 0


def test_apply_accepts_historical_crlf_checksum_without_rewriting_ledger(tmp_path, capsys):
    root, expected = _migration_root(tmp_path)
    migration = mod.discover_migrations(root)[0]
    crlf_sha256 = hashlib.sha256(migration.sql.replace("\n", "\r\n").encode("utf-8")).hexdigest()
    connection = _Connection(ledger={migration.version: (migration.filename, crlf_sha256)})

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env("postgresql://costflow_business:runtime-secret@db/costflow_shadow"),
        connector=lambda _dsn: connection,
        test_runner=lambda command, **_kwargs: subprocess.CompletedProcess(
            command, 0, stdout=b"", stderr=b""
        ),
    )

    assert exit_code == 0
    _raw, payload = _output(capsys)
    assert payload["migration_result"]["already_applied"] == [migration.version]
    assert connection.ledger[migration.version] == (migration.filename, crlf_sha256)
    expected_by_version = {version: checksum for version, _filename, checksum in expected}
    assert connection.ledger["036"][1] == expected_by_version["036"]
    assert connection.ledger["037"][1] == expected_by_version["037"]
    assert connection.ledger["038"][1] == expected_by_version["038"]
    assert connection.ledger["039"][1] == expected_by_version["039"]


@pytest.mark.parametrize("version", ["036", "037", "038", "039", "040", "041", "042"])
def test_apply_rejects_noncanonical_checksum_for_current_migrations(tmp_path, capsys, version):
    root, _expected = _migration_root(tmp_path)
    migration = {item.version: item for item in mod.discover_migrations(root)}[version]
    crlf_sha256 = hashlib.sha256(migration.sql.replace("\n", "\r\n").encode("utf-8")).hexdigest()
    assert crlf_sha256 != migration.sha256
    connection = _Connection(ledger={migration.version: (migration.filename, crlf_sha256)})

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env("postgresql://costflow_business:runtime-secret@db/costflow_shadow"),
        connector=lambda _dsn: connection,
        test_runner=lambda *_args, **_kwargs: pytest.fail("tests must not run"),
    )

    assert exit_code == mod.EXIT_MIGRATION
    _raw, payload = _output(capsys)
    assert payload["error_code"] == "migration_checksum_drift"
    assert payload["error_context"] == {"version": version}


def test_apply_rejects_missing_migration_binding_without_runtime_fallback(tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("missing migration binding must fail before external access")

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ={"SHADOW_DSN_REF": "postgresql://costflow_business:runtime@db/costflow_shadow"},
        connector=forbidden,
        test_runner=forbidden,
    )

    assert exit_code == mod.EXIT_CONFIG
    raw, payload = _output(capsys)
    assert payload["error_code"] == "migration_dsn_env_missing"
    assert "costflow_business:runtime@" not in raw


def test_apply_rejects_identical_runtime_and_admin_bindings(tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)
    same_secret = "postgresql://costflow_business:runtime@db/costflow_shadow"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("identical role bindings must fail before external access")

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ={
            "SHADOW_DSN_REF": same_secret,
            "SHADOW_MIGRATION_DSN_REF": same_secret,
        },
        connector=forbidden,
        test_runner=forbidden,
    )

    assert exit_code == mod.EXIT_CONFIG
    raw, payload = _output(capsys)
    assert payload["error_code"] == "dual_role_dsn_identity_rejected"
    assert "costflow_business:runtime@" not in raw


def test_apply_rejects_migration_session_using_runtime_business_role(tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)
    runtime_secret = "postgresql://costflow_business:runtime@db/costflow_shadow"
    connection = _Connection(restricted_role=True, migration_capable=True)

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env(runtime_secret),
        connector=lambda _dsn: connection,
        test_runner=lambda *_args, **_kwargs: pytest.fail("business tests must not run"),
    )

    assert exit_code == mod.EXIT_CONFIG
    raw, payload = _output(capsys)
    assert payload["error_code"] == "migration_role_rejected"
    assert payload["migration_failure"]["operation_category"] == "migration_role_classification"
    assert connection.rollbacks == 1
    assert runtime_secret not in raw
    assert "costflow_business" not in raw


def test_apply_rejects_migration_binding_with_non_shadow_target(tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("invalid migration target must fail before connection")

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ={
            "SHADOW_DSN_REF": "postgresql://costflow_business:runtime@db/costflow_shadow",
            "SHADOW_MIGRATION_DSN_REF": "postgresql://migrator:secret@db/costflow_prod",
        },
        connector=forbidden,
        test_runner=forbidden,
    )

    assert exit_code == mod.EXIT_CONFIG
    raw, payload = _output(capsys)
    assert payload["error_code"] == "invalid_shadow_dsn"
    assert "costflow_business:runtime@" not in raw
    assert "migrator" not in raw


@pytest.mark.parametrize("target", ["production", "prod"])
def test_apply_rejects_every_production_target_before_env_or_connection(target, tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("production rejection must happen before external access")

    exit_code = mod.main(
        ["--apply", "--target", target],
        root=root,
        environ={},
        connector=forbidden,
        test_runner=forbidden,
    )

    assert exit_code == mod.EXIT_CONFIG
    _raw, payload = _output(capsys)
    assert payload["status"] == "failed"
    assert payload["error_code"] == "target_rejected"
    assert payload["connection_opened"] is False


def test_apply_accepts_staging_target_and_binds_its_database(tmp_path, capsys):
    root, expected = _migration_root(tmp_path)
    connection = _Connection(database="costflow_staging")

    exit_code = mod.main(
        [
            "--apply",
            "--target",
            "staging",
            "--runtime-dsn-env",
            "STAGING_RUNTIME_DSN",
            "--migration-dsn-env",
            "STAGING_MIGRATION_DSN",
        ],
        root=root,
        environ={
            "STAGING_RUNTIME_DSN": "postgresql://costflow_business:runtime@db/costflow_staging",
            "STAGING_MIGRATION_DSN": "postgresql://migrator:admin@db/costflow_staging",
        },
        connector=lambda _dsn: connection,
        test_runner=lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"", stderr=b""
        ),
    )

    assert exit_code == mod.EXIT_OK
    _raw, payload = _output(capsys)
    assert payload["database"] == "costflow_staging"
    assert payload["migration_result"]["applied"] == [item[0] for item in expected]


@pytest.mark.parametrize(
    ("target", "dsn", "expected"),
    (
        ("shadow", "postgresql://u:p@db/costflow_shadow", True),
        ("staging", "postgresql://u:p@db/costflow_staging", True),
        ("staging", "postgresql://u:p@db/costflow_shadow", False),
    ),
)
def test_target_dsn_validation_is_allowlisted_and_fails_closed(target, dsn, expected):
    database = mod.TARGET_DATABASES[target]
    if expected:
        mod.validate_target_dsn(dsn, database=database)
    else:
        with pytest.raises(mod.GateFailure, match="invalid_shadow_dsn"):
            mod.validate_target_dsn(dsn, database=database)


@pytest.mark.parametrize(
    "secret",
    [
        "postgresql://gate_user:secret-never-print@db/costflow_prod",
        "postgresql://gate_user:secret-never-print@[invalid/costflow_shadow",
    ],
)
def test_apply_rejects_non_shadow_dsn_without_emitting_it(secret, tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("invalid DSN must be rejected before connection")

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env(secret),
        connector=forbidden,
        test_runner=forbidden,
    )

    assert exit_code == mod.EXIT_CONFIG
    raw, payload = _output(capsys)
    assert payload["error_code"] == "invalid_shadow_dsn"
    assert payload["connection_opened"] is False
    assert secret not in raw
    assert "secret-never-print" not in raw


def test_apply_rejects_actual_non_shadow_database_before_lock(tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)
    connection = _Connection(database="costflow_prod")

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env("postgresql://costflow_business:secret@db/costflow_shadow"),
        connector=lambda _dsn: connection,
        test_runner=lambda *_args, **_kwargs: pytest.fail("tests must not run"),
    )

    assert exit_code == mod.EXIT_CONFIG
    raw, payload = _output(capsys)
    assert payload["error_code"] == "connected_database_rejected"
    assert payload["connection_opened"] is True
    assert not any("pg_try_advisory_xact_lock" in sql for sql, _ in connection.calls)
    assert connection.rollbacks == 1
    assert "secret" not in raw


def test_checksum_drift_rolls_back_before_any_migration_or_test(tmp_path, capsys):
    root, expected = _migration_root(tmp_path)
    connection = _Connection(
        ledger={"020": (expected[7][1], "0" * 64)},
    )
    test_calls: list[object] = []

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env("postgresql://costflow_business:secret@db/costflow_shadow"),
        connector=lambda _dsn: connection,
        test_runner=lambda *args, **kwargs: test_calls.append((args, kwargs)),
    )

    assert exit_code == mod.EXIT_MIGRATION
    raw, payload = _output(capsys)
    assert payload["error_code"] == "migration_checksum_drift"
    assert payload["error_context"] == {"version": "020"}
    assert connection.migration_order == []
    assert connection.rollbacks == 1
    assert test_calls == []
    assert "secret" not in raw


@pytest.mark.parametrize(
    ("sqlstate", "expected_sqlstate"),
    [("42P01", "42P01"), ("not-safe", mod.UNAVAILABLE)],
)
def test_migration_failure_re_raises_after_recording_only_sanitized_fields(
    tmp_path, sqlstate, expected_sqlstate
):
    root, _expected = _migration_root(tmp_path)
    secret = "postgresql://gate:secret-never-emit@host/costflow_shadow"
    raw_sql = "drop table private_customer_records"
    error = _SeededMigrationError(secret=secret, raw_sql=raw_sql, sqlstate=sqlstate)
    connection = _FailingMigrationConnection(error)
    failure: dict[str, str] = {}

    with pytest.raises(_SeededMigrationError) as raised:
        mod._apply_migrations(connection, mod.discover_migrations(root), migration_failure=failure)

    assert raised.value is error
    assert connection.rollbacks == 1
    assert failure == {
        "migration_version": "013",
        "migration_basename": "013_gate_test.sql",
        "sqlstate": expected_sqlstate,
        "exception_class": "_SeededMigrationError",
        "operation_category": "migration_sql_apply",
    }
    assert secret not in json.dumps(failure)
    assert raw_sql not in json.dumps(failure)
    assert str(error) not in json.dumps(failure)


def test_terminal_migration_failure_emits_only_sanitized_fields(tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)
    secret = "postgresql://gate:secret-never-emit@host/costflow_shadow"
    raw_sql = "drop table private_customer_records"
    error = _SeededMigrationError(secret=secret, raw_sql=raw_sql, sqlstate="42P01")
    connection = _FailingMigrationConnection(error)

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env(secret),
        connector=lambda _dsn: connection,
        test_runner=lambda *_args, **_kwargs: pytest.fail("tests must not run"),
    )

    assert exit_code == mod.EXIT_MIGRATION
    raw, payload = _output(capsys)
    assert payload["error_code"] == "migration_apply_failed"
    assert payload["migration_failure"] == {
        "migration_version": "013",
        "migration_basename": "013_gate_test.sql",
        "sqlstate": "42P01",
        "exception_class": "_SeededMigrationError",
        "operation_category": "migration_sql_apply",
    }
    assert connection.rollbacks == 1
    assert secret not in raw
    assert raw_sql not in raw
    assert str(error) not in raw


@pytest.mark.parametrize(
    ("boundary", "expected_rollbacks"),
    [
        ("transaction_entry", 0),
        ("database_identity_check", 1),
        ("advisory_lock_setup", 1),
        ("set_local_setup", 1),
        ("ledger_initialization", 1),
        ("ledger_inventory_read", 1),
    ],
)
def test_pre_migration_failure_re_raises_with_sanitized_setup_category(
    tmp_path, boundary, expected_rollbacks
):
    root, _expected = _migration_root(tmp_path)
    secret = "postgresql://gate:setup-secret-never-emit@host/costflow_shadow"
    raw_sql = "drop table private_setup_records"
    error = _SeededMigrationError(secret=secret, raw_sql=raw_sql, sqlstate="not-safe")
    connection = _FailingSetupConnection(error, boundary)
    failure: dict[str, str] = {}

    with pytest.raises(_SeededMigrationError) as raised:
        mod._apply_migrations(connection, mod.discover_migrations(root), migration_failure=failure)

    assert raised.value is error
    assert connection.rollbacks == expected_rollbacks
    assert failure == {
        "migration_version": mod.UNAVAILABLE,
        "migration_basename": mod.UNAVAILABLE,
        "sqlstate": mod.UNAVAILABLE,
        "exception_class": "_SeededMigrationError",
        "operation_category": boundary,
    }
    assert secret not in json.dumps(failure)
    assert raw_sql not in json.dumps(failure)
    assert str(error) not in json.dumps(failure)


@pytest.mark.parametrize(
    ("boundary", "expected_rollbacks"),
    [
        ("transaction_entry", 0),
        ("database_identity_check", 1),
        ("advisory_lock_setup", 1),
        ("set_local_setup", 1),
        ("ledger_initialization", 1),
        ("ledger_inventory_read", 1),
    ],
)
def test_terminal_pre_migration_failure_never_emits_seeded_details(
    tmp_path, capsys, boundary, expected_rollbacks
):
    root, _expected = _migration_root(tmp_path)
    secret = "postgresql://gate:terminal-secret-never-emit@host/costflow_shadow"
    raw_sql = "drop table private_terminal_records"
    error = _SeededMigrationError(secret=secret, raw_sql=raw_sql, sqlstate="42P01")
    connection = _FailingSetupConnection(error, boundary)

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env(secret),
        connector=lambda _dsn: connection,
        test_runner=lambda *_args, **_kwargs: pytest.fail("tests must not run"),
    )

    assert exit_code == mod.EXIT_MIGRATION
    raw, payload = _output(capsys)
    assert payload["error_code"] == "migration_apply_failed"
    assert payload["migration_failure"] == {
        "migration_version": mod.UNAVAILABLE,
        "migration_basename": mod.UNAVAILABLE,
        "sqlstate": "42P01",
        "exception_class": "_SeededMigrationError",
        "operation_category": boundary,
    }
    assert connection.rollbacks == expected_rollbacks
    assert secret not in raw
    assert raw_sql not in raw
    assert str(error) not in raw


def test_unavailable_advisory_lock_fails_once_without_retry(tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)
    connection = _Connection(lock_acquired=False)

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env("postgresql://costflow_business:secret@db/costflow_shadow"),
        connector=lambda _dsn: connection,
        test_runner=lambda *_args, **_kwargs: pytest.fail("tests must not run"),
    )

    assert exit_code == mod.EXIT_LOCKED
    _raw, payload = _output(capsys)
    assert payload["error_code"] == "concurrent_gate"
    assert sum("pg_try_advisory_xact_lock" in sql for sql, _ in connection.calls) == 1
    assert connection.migration_order == []
    assert connection.rollbacks == 1


def test_test_failure_returns_child_exit_without_emitting_child_output(tmp_path, capsys):
    root, _expected = _migration_root(tmp_path)
    secret = "postgresql://u:test-failure-secret@db/costflow_shadow"
    connection = _Connection()

    def failing_runner(command, *, env, cwd):
        assert env["COSTFLOW_TEST_POSTGRES_DSN"] == secret
        assert env["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"] != secret
        return subprocess.CompletedProcess(
            command,
            7,
            stdout=f"failure {secret}".encode(),
            stderr=f"password={secret}".encode(),
        )

    exit_code = mod.main(
        _apply_args(),
        root=root,
        environ=_shadow_env(secret),
        connector=lambda _dsn: connection,
        test_runner=failing_runner,
    )

    assert exit_code == 7
    raw, payload = _output(capsys)
    assert payload["status"] == "failed"
    assert payload["error_code"] == "tests_failed"
    assert payload["test_result"]["exit_code"] == 7
    assert payload["test_result"]["stdout_bytes"] > 0
    assert payload["test_result"]["stderr_bytes"] > 0
    assert secret not in raw
    assert "test-failure-secret" not in raw
