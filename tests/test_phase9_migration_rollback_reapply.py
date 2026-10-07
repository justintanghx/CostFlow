from __future__ import annotations

import copy
import hashlib
import json
import sys
from contextlib import AbstractContextManager
from io import StringIO
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_migration_rollback_reapply as mod  # noqa: E402
from phase9_shadow_gate import MIGRATION_VERSIONS, Migration  # noqa: E402

COMMIT = "a" * 40
TREE = "b" * 40
ARCHIVE_SHA256 = "c" * 64
DATABASE = "costflow_rollback_probe_20260714"
SECRET = "migration-secret-never-render"
DSN = f"postgresql://admin:{SECRET}@127.0.0.1:55432/{DATABASE}"


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _Transaction(AbstractContextManager[None]):
    def __init__(self, connection: _Connection) -> None:
        self.connection = connection
        self.before: tuple[str, dict[str, tuple[str, str]]] | None = None

    def __enter__(self) -> None:
        self.before = (self.connection.schema_state, copy.deepcopy(self.connection.ledger))
        return None

    def __exit__(self, exc_type, _exc, _traceback) -> bool:
        if exc_type is not None:
            assert self.before is not None
            self.connection.schema_state, self.connection.ledger = self.before
            if self.connection.rollback_mismatch:
                self.connection.schema_state = "rollback-drift"
        return False


class _Connection:
    def __init__(
        self,
        *,
        database: str = DATABASE,
        rollback_mismatch: bool = False,
        reapply_mismatch: bool = False,
        ledger_mismatch: bool = False,
    ) -> None:
        self.database = database
        self.rollback_mismatch = rollback_mismatch
        self.reapply_mismatch = reapply_mismatch
        self.ledger_mismatch = ledger_mismatch
        self.schema_state = "base"
        self.ledger: dict[str, tuple[str, str]] = {}
        self.apply_calls = 0
        self.closed = False

    def transaction(self) -> _Transaction:
        return _Transaction(self)

    def execute(self, sql: str, _params: Any = None) -> _Result:
        if "costflow:migration_target_database" in sql:
            return _Result([(self.database,)])
        if "costflow:migration_schema_contract" in sql:
            return _Result(
                [
                    ("relation", "public.business_table", self.schema_state),
                    ("function", "public.apply_business_mutation", self.schema_state),
                ]
            )
        if "costflow:migration_ledger_exists" in sql:
            return _Result([("public.phase9_shadow_migrations" if self.ledger else None,)])
        if "costflow:migration_ledger_contract" in sql:
            return _Result(
                [
                    (version, filename, checksum)
                    for version, (filename, checksum) in sorted(self.ledger.items())
                ]
            )
        raise AssertionError(f"unexpected SQL marker: {sql}")

    def close(self) -> None:
        self.closed = True


class _SnapshotTransaction(_Transaction):
    def __enter__(self):
        self.times = dict(self.connection.ledger_times)
        self.changed_table = self.connection.business.changed_table
        return super().__enter__()

    def __exit__(self, exc_type, exc, traceback):
        result = super().__exit__(exc_type, exc, traceback)
        if exc_type is not None:
            self.connection.ledger_times = self.times
            self.connection.business.changed_table = self.changed_table
        if exc_type is mod._RollbackProbe and self.connection.fault == "rollback_drift":
            self.connection.schema_state = "rollback-drift"
        if exc_type is mod._SnapshotRollback and self.connection.fault == "outer_timestamp_drift":
            self.connection.ledger_times["086"] = "changed-original-timestamp"
        return result


class _SnapshotConnection(_Connection):
    """Mock SQL transport; migration runner, apply logic and business verifier are real."""

    def __init__(self, *, fault=None, database="costflow_staging_current01"):
        from test_phase9_restore_business_verify import _Connection as BusinessConnection

        super().__init__(database=database)
        self.business = BusinessConnection()
        self.fault = fault
        self.schema_state = "current-086"
        self.selected = mod.discover_migrations(ROOT)
        self.ledger = {item.version: (item.filename, item.sha256) for item in self.selected}
        self.ledger_times = {item.version: "original-timestamp" for item in self.selected}
        self.preparation_calls = 0
        if fault == "missing_ledger":
            self.ledger.clear()
        elif fault == "wrong_ledger":
            self.ledger["086"] = (self.selected[-1].filename, "0" * 64)
        elif fault == "extra_ledger":
            self.ledger["999"] = ("999_forged.sql", "f" * 64)
        elif fault == "initial_data":
            self.business.changed_table = "business_flow_content_nodes"

    def transaction(self):
        return _SnapshotTransaction(self)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def execute(self, sql, params=None):
        normalized = " ".join(sql.split())
        if normalized == "select current_database() as database_name":
            return _Result([(self.database,)])
        if "as restricted_role" in normalized:
            return _Result([(False, True)])
        if normalized == "select current_setting('server_version_num')::int":
            return _Result([(150008 if self.fault != "postgres_version" else 170011,)])
        if "pg_try_advisory_xact_lock" in normalized:
            return _Result([(True,)])
        if normalized.startswith(("set ", "lock table ", "create table if not exists public.phase9_shadow_migrations")):
            return _Result([])
        if "costflow:current_constraint" in sql:
            expression = mod.CURRENT_CONSTRAINT_EXPR if self.fault != "constraint_drift" else "true"
            return _Result([(True, False, False, False, expression)])
        if "costflow:current_full_ledger" in sql:
            return _Result([(version, *entry, self.ledger_times[version]) for version, entry in sorted(self.ledger.items())])
        if normalized == "select migration_version, filename, sha256 from public.phase9_shadow_migrations order by migration_version":
            return _Result([(version, *entry) for version, entry in sorted(self.ledger.items())])
        if sql == mod.PREPARE_CURRENT_SQL:
            self.preparation_calls += 1
            assert sql.index("validate constraint") < sql.index("drop constraint")
            self.schema_state = "predecessor-078"
            return _Result([])
        if normalized.startswith("delete from public.phase9_shadow_migrations"):
            assert params == ("086",)
            del self.ledger["086"]
            del self.ledger_times["086"]
            return _Result([("086",)])
        if sql == self.selected[-1].sql:
            self.apply_calls += 1
            if self.fault == "apply_noop":
                return _Result([])
            self.schema_state = "current-086"
            if self.apply_calls == 2 and self.fault == "reapply_drift":
                self.schema_state = "reapply-drift"
            if self.apply_calls == 2 and self.fault == "reapply_data_drift":
                self.business.changed_table = "business_flow_content_nodes"
            return _Result([])
        if normalized.startswith("insert into public.phase9_shadow_migrations"):
            if self.fault == "apply_noop":
                return _Result([])
            version, filename, checksum = params
            self.ledger[version] = (filename, checksum)
            self.ledger_times[version] = "new-rehearsal-timestamp"
            return _Result([])
        if "costflow:migration_" in sql:
            return super().execute(sql, params)
        return self.business.execute(sql, params)


def _migrations() -> tuple[Migration, ...]:
    return tuple(
        Migration(
            version=f"{version:03d}",
            filename=f"{version:03d}_migration.sql",
            sha256=f"{version:064x}",
            sql=f"select {version}",
        )
        for version in map(int, MIGRATION_VERSIONS)
    )


def test_ledger_match_accepts_only_declared_legacy_line_ending_hashes() -> None:
    legacy = Migration(
        version="013",
        filename="013_legacy.sql",
        sha256="1" * 64,
        sql="select 13",
        compatible_sha256=("2" * 64,),
    )
    current = Migration(
        version="034",
        filename="034_current.sql",
        sha256="3" * 64,
        sql="select 32",
    )
    connection = _Connection()
    connection.ledger = {
        legacy.version: (legacy.filename, "2" * 64),
        current.version: (current.filename, current.sha256),
    }

    assert mod._ledger_matches(connection, (legacy, current)) is True
    connection.ledger[current.version] = (current.filename, "4" * 64)
    assert mod._ledger_matches(connection, (legacy, current)) is False
    connection.ledger[current.version] = (current.filename, current.sha256)
    connection.ledger["999"] = ("999_extra.sql", "9" * 64)
    assert mod._ledger_matches(connection, (legacy, current)) is False


def _args(*extra: str, database: str = DATABASE) -> list[str]:
    return [
        "--apply",
        "--dsn-env",
        "TEST_MIGRATION_DSN",
        "--expected-database",
        database,
        "--expected-commit",
        COMMIT,
        "--expected-tree",
        TREE,
        "--expected-source-archive-sha256",
        ARCHIVE_SHA256,
        *extra,
    ]


def _install_catalog_and_apply(
    monkeypatch: pytest.MonkeyPatch,
    *,
    migration_failure: bool = False,
) -> tuple[Migration, ...]:
    migrations = _migrations()
    should_fail = migration_failure
    monkeypatch.setattr(mod, "discover_migrations", lambda _root: migrations)

    def apply(connection, selected, *, database, migration_failure=None):
        assert selected == migrations
        assert database == DATABASE
        connection.apply_calls += 1
        if should_fail:
            assert migration_failure is not None
            migration_failure.update(
                {
                    "migration_version": "031",
                    "migration_basename": "031_cloud_authority_gap_closure.sql",
                    "sqlstate": "42703",
                    "exception_class": "UndefinedColumn",
                    "operation_category": "migration_sql_apply",
                }
            )
            raise RuntimeError(f"cannot apply with {SECRET}")
        connection.schema_state = "migrated"
        connection.ledger = {item.version: (item.filename, item.sha256) for item in selected}
        if connection.ledger_mismatch:
            filename, _checksum = connection.ledger["031"]
            connection.ledger["031"] = (filename, "f" * 64)
        if connection.reapply_mismatch and connection.apply_calls == 2:
            connection.schema_state = "reapply-drift"
        return {"applied": [item.version for item in selected], "already_applied": []}

    monkeypatch.setattr(mod, "_apply_migrations", apply)
    return migrations


def _run(
    monkeypatch: pytest.MonkeyPatch,
    connection: _Connection,
    *,
    args: list[str] | None = None,
    dsn: str = DSN,
    migration_failure: bool = False,
) -> tuple[int, dict[str, Any], str]:
    _install_catalog_and_apply(monkeypatch, migration_failure=migration_failure)
    output = StringIO()
    exit_code = mod.main(
        args or _args(),
        root=ROOT,
        environ={"TEST_MIGRATION_DSN": dsn},
        connector=lambda _dsn: connection,
        stdout=output,
    )
    rendered = output.getvalue()
    return exit_code, json.loads(rendered), rendered


def test_real_rollback_then_reapply_emits_only_bound_sanitized_hashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection()

    exit_code, evidence, rendered = _run(monkeypatch, connection)

    assert exit_code == 0
    assert evidence["evidence_type"] == "costflow.migration_rollback_reapply.v1"
    assert evidence["status"] == "passed"
    assert evidence["binding"] == {
        "commit": COMMIT,
        "tree": TREE,
        "source_archive_sha256": ARCHIVE_SHA256,
    }
    assert evidence["target"] == {
        "transport": "loopback",
        "database": DATABASE,
        "database_exact_match": True,
    }
    assert evidence["migration_catalog"]["versions"] == {
        "first": MIGRATION_VERSIONS[0], "last": MIGRATION_VERSIONS[-1],
    }
    assert evidence["migration_catalog"]["count"] == len(MIGRATION_VERSIONS)
    assert evidence["rollback_succeeded"] is True
    assert evidence["reapply_succeeded"] is True
    assert evidence["ledger_verified"] is True
    assert connection.apply_calls == 2
    assert connection.schema_state == "migrated"
    assert len(connection.ledger) == len(MIGRATION_VERSIONS)
    assert connection.closed is True
    hashes = evidence["contract_sha256"]
    assert set(hashes) == {
        "pre_apply",
        "pre_rollback",
        "post_rollback",
        "post_reapply",
    }
    assert hashes["pre_apply"] == hashes["post_rollback"]
    assert hashes["pre_rollback"] == hashes["post_reapply"]
    assert all(len(value) == 64 for value in hashes.values())
    assert SECRET not in rendered
    assert "postgresql://" not in rendered


@pytest.mark.parametrize(
    ("dsn", "expected_error"),
    [
        (
            f"postgresql://admin:{SECRET}@db.internal:5432/{DATABASE}",
            "target_not_loopback",
        ),
        (
            f"postgresql://admin:{SECRET}@127.0.0.1:55432/wrong_database",
            "dsn_database_mismatch",
        ),
    ],
)
def test_nonloopback_or_wrong_dsn_database_fails_before_connect(
    monkeypatch: pytest.MonkeyPatch,
    dsn: str,
    expected_error: str,
) -> None:
    _install_catalog_and_apply(monkeypatch)
    connected = False
    output = StringIO()

    def connector(_dsn: str):
        nonlocal connected
        connected = True
        return _Connection()

    exit_code = mod.main(
        _args(),
        root=ROOT,
        environ={"TEST_MIGRATION_DSN": dsn},
        connector=connector,
        stdout=output,
    )

    assert exit_code != 0
    assert json.loads(output.getvalue())["error_code"] == expected_error
    assert connected is False
    assert SECRET not in output.getvalue()


@pytest.mark.parametrize(
    "database",
    ["postgres", "template0", "template1", "costflow_prod", "costflow_staging", "costflow_shadow"],
)
def test_protected_database_names_are_rejected_before_connect(
    monkeypatch: pytest.MonkeyPatch,
    database: str,
) -> None:
    _install_catalog_and_apply(monkeypatch)
    output = StringIO()

    exit_code = mod.main(
        _args(database=database),
        root=ROOT,
        environ={"TEST_MIGRATION_DSN": f"postgresql://admin:{SECRET}@127.0.0.1:55432/{database}"},
        connector=lambda _dsn: pytest.fail("protected DB must fail before connect"),
        stdout=output,
    )

    assert exit_code != 0
    assert json.loads(output.getvalue())["error_code"] == "protected_database_rejected"


def test_connected_database_must_equal_explicit_expected_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection(database="other_disposable_database")

    exit_code, evidence, _rendered = _run(monkeypatch, connection)

    assert exit_code != 0
    assert evidence["error_code"] == "connected_database_mismatch"
    assert connection.apply_calls == 0


def test_rollback_state_mismatch_fails_closed_without_reapply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection(rollback_mismatch=True)

    exit_code, evidence, _rendered = _run(monkeypatch, connection)

    assert exit_code != 0
    assert evidence["error_code"] == "rollback_state_mismatch"
    assert evidence["rollback_succeeded"] is False
    assert connection.apply_calls == 1


def test_first_apply_requires_complete_checksum_bound_ledger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection(ledger_mismatch=True)

    exit_code, evidence, _rendered = _run(monkeypatch, connection)

    assert exit_code != 0
    assert evidence["error_code"] == "first_apply_ledger_mismatch"
    assert evidence["ledger_verified"] is False
    assert connection.apply_calls == 1


def test_reapply_state_mismatch_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection(reapply_mismatch=True)

    exit_code, evidence, _rendered = _run(monkeypatch, connection)

    assert exit_code != 0
    assert evidence["error_code"] == "reapply_state_mismatch"
    assert evidence["rollback_succeeded"] is True
    assert evidence["reapply_succeeded"] is False
    assert connection.apply_calls == 2


def test_migration_failure_is_sanitized_and_closes_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection()

    exit_code, evidence, rendered = _run(
        monkeypatch,
        connection,
        migration_failure=True,
    )

    assert exit_code != 0
    assert evidence["error_code"] == "migration_apply_failed"
    assert evidence["migration_failure"] == {
        "migration_version": "031",
        "migration_basename": "031_cloud_authority_gap_closure.sql",
        "sqlstate": "42703",
        "exception_class": "UndefinedColumn",
        "operation_category": "migration_sql_apply",
    }
    assert SECRET not in rendered
    assert "RuntimeError" not in rendered
    assert connection.closed is True


def test_historical_real_runner_retains_first_apply_noop_failure():
    connection = _SnapshotConnection(database=DATABASE)
    original = dict(connection.ledger)
    output = StringIO()
    assert mod.main(_args(), environ={"TEST_MIGRATION_DSN": DSN},
                    connector=lambda _dsn: connection, stdout=output) == mod.EXIT_MIGRATION
    evidence = json.loads(output.getvalue())
    assert evidence["error_code"] == "first_apply_noop"
    assert evidence["rollback_succeeded"] is False
    assert connection.preparation_calls == connection.apply_calls == 0
    assert connection.ledger == original


@pytest.mark.parametrize("fault", ["missing_approval", "wrong_approval", "missing_manifest_pin",
    "wrong_manifest_pin", "production", "query_routing", "service_routing"])
def test_standalone_current_snapshot_refuses_unapproved_or_unpinned_inputs_before_connect(tmp_path, fault):
    from test_phase9_restore_business_verify import _manifest_payload

    manifest = tmp_path / "expected.json"
    manifest.write_text(json.dumps(_manifest_payload("2.4.6")))
    database = "costflow_staging_current01"
    args = _args(database=database) + ["--mode", mod.CURRENT_SNAPSHOT_MODE,
        "--approve-disposable-target", database, "--expected-manifest", str(manifest),
        "--expected-manifest-sha256", hashlib.sha256(manifest.read_bytes()).hexdigest()]
    environment = {"TEST_MIGRATION_DSN": f"postgresql://admin:unit@127.0.0.1:55432/{database}"}
    if fault in ("missing_approval", "missing_manifest_pin"):
        flag = "--approve-disposable-target" if fault == "missing_approval" else "--expected-manifest-sha256"
        index = args.index(flag)
        del args[index:index + 2]
    elif fault in ("wrong_approval", "wrong_manifest_pin"):
        flag = "--approve-disposable-target" if fault == "wrong_approval" else "--expected-manifest-sha256"
        args[args.index(flag) + 1] = "0" * 64
    elif fault == "production":
        args[args.index("--expected-database") + 1] = "production"
        environment["TEST_MIGRATION_DSN"] = "postgresql://admin:unit@127.0.0.1:55432/production"
    elif fault == "query_routing":
        environment["TEST_MIGRATION_DSN"] += "?hostaddr=192.0.2.1"
    else:
        environment["PGSERVICE"] = "forbidden"
    output = StringIO()
    assert mod.main(args, environ=environment,
        connector=lambda _dsn: pytest.fail("invalid input must refuse before connect"), stdout=output) == mod.EXIT_CONFIG
    assert json.loads(output.getvalue())["status"] == "failed"


def test_current_rehearsal_rejects_changed_sql_bytes(tmp_path):
    sql_dir = tmp_path / "business_api/sql"
    sql_dir.mkdir(parents=True)
    for filename in ("078_flow_content_indexes.sql", "086_flow_digest_check_cost.sql"):
        (sql_dir / filename).write_bytes((ROOT / "business_api/sql" / filename).read_bytes())
    assert mod.current_rehearsal_contract(tmp_path)["migration_versions"] == ["086"]
    with (sql_dir / "086_flow_digest_check_cost.sql").open("a") as stream:
        stream.write("\nselect 1;\n")
    with pytest.raises(mod.GateFailure, match="current_rehearsal_source_changed"):
        mod.current_rehearsal_contract(tmp_path)


@pytest.mark.parametrize("mutation", ["changed_013", "missing_001", "added_087"])
def test_release_candidate_migration_checks_complete_root_before_connect(tmp_path, mutation):
    import shutil

    from test_phase9_restore_business_verify import _manifest_payload

    root = tmp_path / "source"
    sql = root / "business_api/sql"
    shutil.copytree(ROOT / "business_api/sql", sql)
    if mutation == "changed_013":
        path = sorted(sql.glob("013_*.sql"))[0]
        path.write_text(path.read_text() + "\n-- unreviewed SQL change\n")
    elif mutation == "missing_001":
        sorted(sql.glob("001_*.sql"))[0].unlink()
    else:
        (sql / "087_unreviewed.sql").write_text("select 1;\n")
    manifest = tmp_path / "expected.json"
    manifest.write_text(json.dumps(_manifest_payload("2.4.7-rc.1")))
    database = "costflow_staging_current01"
    args = _args(database=database) + ["--mode", mod.CURRENT_SNAPSHOT_MODE,
        "--approve-disposable-target", database, "--expected-manifest", str(manifest),
        "--expected-manifest-sha256", hashlib.sha256(manifest.read_bytes()).hexdigest()]
    environment = {"TEST_MIGRATION_DSN": f"postgresql://admin:unit@127.0.0.1:55432/{database}",
                   "COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION": "2.4.7-rc.1"}
    output = StringIO()
    assert mod.main(args, root=root, environ=environment,
        connector=lambda _dsn: pytest.fail("unreviewed SQL must not connect"), stdout=output) == mod.EXIT_CONFIG
    assert json.loads(output.getvalue())["status"] == "failed"
