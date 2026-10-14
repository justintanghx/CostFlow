from __future__ import annotations

import csv
import hashlib
import json
import signal
import subprocess
import sys
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_capture_business_restore_expected as mod  # noqa: E402

PRODUCTION_IDENTITY = ("7255500247156700000", "postgres", "15.8")
DISPOSABLE_IDENTITY = ("7255500247156799999", "costflow_restore", "15.8")
ACCOUNT_UUID = "11111111-1111-1111-1111-111111111111"
MFA_UUID = "22222222-2222-2222-2222-222222222222"
SECRET = "capture-secret-must-not-leak"
SOURCE_COMMIT = "a" * 40
SOURCE_TREE = "b" * 40
SOURCE_ARCHIVE_SHA256 = "c" * 64
CANONICAL_SNAPSHOT_SHA256 = "d" * 64
SNAPSHOT_ID = "00000003-0000001B-1"
EXPECTED_BUSINESS_TABLES = mod.EXPECTED_BUSINESS_TABLES
EXPECTED_BUSINESS_TABLE_COUNT = len(EXPECTED_BUSINESS_TABLES)


def _canonical_sha(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _identity_sha(identity: tuple[str, str, str]) -> str:
    return _canonical_sha(
        {
            "system_identifier": identity[0],
            "database": identity[1],
            "server_version": identity[2],
        }
    )


def _capture_spec(
    _required_dump_sha256: str,
    *,
    table_count: int | None = None,
    business_tables: tuple[str, ...] = EXPECTED_BUSINESS_TABLES,
) -> mod.CaptureSpec:
    if table_count is not None:
        business_tables = business_tables[:table_count]
    return mod.CaptureSpec(
        business_tables=business_tables,
        business_table_manifest=mod.EXPECTED_BUSINESS_TABLE_MANIFEST,
        role="costflow_business",
        table_privileges=tuple(
            sorted(
                {
                    "DELETE",
                    "INSERT",
                    "REFERENCES",
                    "SELECT",
                    "TRIGGER",
                    "TRUNCATE",
                    "UPDATE",
                }
            )
        ),
        schema_privileges=("CREATE", "USAGE"),
    )


@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_capture_selects_complete_086_inventory_and_rename(tmp_path, release_version):
    dump, digest = _dump(tmp_path)
    tables, manifest = mod.restore_contract(release_version)
    assert len(tables) == 119
    assert manifest["migration_last"] == "086"
    assert "business_retired_worker_master" in tables and "cloud_worker_master" not in tables
    spec = mod.CaptureSpec(tables, manifest, mod.CAPTURE_SPEC.role,
                           mod.CAPTURE_SPEC.table_privileges, mod.CAPTURE_SPEC.schema_privileges)
    connection = _Connection(spec=spec)
    env = {**_environ(tmp_path, dump, digest), "COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION": release_version}
    assert mod.main(environ=env, connector=lambda _: connection, stdout=StringIO()) == 0
    expected = json.loads((tmp_path / "expected.json").read_text())
    assert expected["business_table_manifest"] == manifest
    assert tuple(row["name"] for row in expected["business_tables"]) == tables
    receipt = json.loads((tmp_path / "capture-evidence.json").read_text())
    assert receipt["source"]["release_version"] == release_version
    assert receipt["binding"]["source"]["release_version"] == release_version


@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_capture_rejects_old_schema_spec_before_connection(tmp_path, release_version):
    dump, digest = _dump(tmp_path)
    env = {**_environ(tmp_path, dump, digest), "COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION": release_version}
    assert mod.main(environ=env, capture_spec=mod.CAPTURE_SPEC,
                    connector=lambda _: (_ for _ in ()).throw(AssertionError("must not connect")),
                    stdout=StringIO()) == 2


@pytest.mark.parametrize("mutation", ["changed_sql", "added_sql", "missing_sql", "renamed_sql"])
def test_release_candidate_requires_reviewed_complete_sql_catalog(tmp_path, mutation):
    import shutil

    sql = tmp_path / "business_api/sql"
    shutil.copytree(ROOT / "business_api/sql", sql)
    if mutation == "changed_sql":
        # Select an actual migration; a harmless comment must still invalidate provenance.
        path = sorted(sql.glob("013_*.sql"))[0]
        path.write_text(path.read_text() + "\n-- unreviewed SQL change\n")
    elif mutation == "added_sql":
        (sql / "087_unreviewed.sql").write_text("select 1;\n")
    elif mutation == "missing_sql":
        (sql / "086_flow_digest_check_cost.sql").unlink()
    else:
        (sql / "086_flow_digest_check_cost.sql").rename(sql / "086_renamed.sql")
    with pytest.raises(mod.CaptureInputError, match="restore_migration_catalog_changed"):
        mod.restore_contract("2.4.7-rc.1", root=tmp_path)


@pytest.mark.parametrize("version", ["2.4.5", "2.4.7", "2.4.7-rc.2", "2.4.8"])
def test_installer_baseline_and_unreviewed_product_versions_are_not_restore_profiles(version):
    with pytest.raises(mod.CaptureInputError, match="restore_release_version_unsupported"):
        mod.restore_contract(version)


def _dump(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "production.dump"
    path.write_bytes(b"PGDMP\x01capture-source")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _environ(
    tmp_path: Path,
    dump_path: Path,
    dump_sha256: str,
    *,
    identity_sha256: str | None = None,
) -> dict[str, str]:
    return {
        "COSTFLOW_AUTHORITY_DSN": (f"postgresql://capture:{SECRET}@127.0.0.1:65432/postgres"),
        "COSTFLOW_AUTHORITY_DUMP": str(dump_path),
        "COSTFLOW_AUTHORITY_DUMP_SHA256": dump_sha256,
        "COSTFLOW_EXPECTED_PRODUCTION_DB_IDENTITY_SHA256": (
            identity_sha256 or _identity_sha(PRODUCTION_IDENTITY)
        ),
        "COSTFLOW_SOURCE_COMMIT": SOURCE_COMMIT,
        "COSTFLOW_SOURCE_TREE": SOURCE_TREE,
        "COSTFLOW_SOURCE_ARCHIVE_SHA256": SOURCE_ARCHIVE_SHA256,
        "COSTFLOW_CANONICAL_SNAPSHOT_SHA256": CANONICAL_SNAPSHOT_SHA256,
        "COSTFLOW_EXPECTED_ACTIVE_SOURCE_COUNT": "30685",
        "COSTFLOW_BUSINESS_RESTORE_EXPECTED_OUT": str(tmp_path / "expected.json"),
        "COSTFLOW_BUSINESS_RESTORE_CAPTURE_EVIDENCE_OUT": str(tmp_path / "capture-evidence.json"),
    }


def _ssh_environ(
    tmp_path: Path,
    dump_path: Path,
    dump_sha256: str,
) -> dict[str, str]:
    key_path = tmp_path / "capture_ed25519"
    key_path.write_text("test-key-placeholder", encoding="utf-8")
    environment = _environ(tmp_path, dump_path, dump_sha256)
    environment.pop("COSTFLOW_AUTHORITY_DSN")
    environment.update(
        {
            "COSTFLOW_AUTHORITY_CAPTURE_MODE": "ssh_admin",
            "PHASE9_SSH_HOST": "capture.example.test",
            "PHASE9_SSH_PORT": "2222",
            "PHASE9_SSH_USER": "capture_admin",
            "PHASE9_SSH_KEY_PATH": str(key_path),
            "POSTGRES_PASSWORD": SECRET,
        }
    )
    return environment


class _Result:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _Connection:
    def __init__(
        self,
        *,
        spec: mod.CaptureSpec,
        identity: tuple[str, str, str] = PRODUCTION_IDENTITY,
        transaction_read_only: str = "on",
        transaction_isolation: str = "repeatable read",
        begin_error: Exception | None = None,
        snapshot_import_error: Exception | None = None,
        query_error: Exception | None = None,
        inventory_table_count: int | None = None,
        extra_public_tables: tuple[str, ...] = (),
        role_can_login: bool = True,
        role_is_superuser: bool = False,
        role_can_create_role: bool = False,
        role_can_create_database: bool = False,
        role_can_replicate: bool = False,
        role_bypasses_rls: bool = False,
    ) -> None:
        self.spec = spec
        actual_table_count = (
            len(spec.business_tables) if inventory_table_count is None else inventory_table_count
        )
        self.business_tables = spec.business_tables[:actual_table_count]
        self.public_tables = tuple(sorted({*self.business_tables, *extra_public_tables}))
        self.identity = identity
        self.transaction_read_only = transaction_read_only
        self.transaction_isolation = transaction_isolation
        self.begin_error = begin_error
        self.snapshot_import_error = snapshot_import_error
        self.query_error = query_error
        self.role_can_login = role_can_login
        self.role_is_superuser = role_is_superuser
        self.role_can_create_role = role_can_create_role
        self.role_can_create_database = role_can_create_database
        self.role_can_replicate = role_can_replicate
        self.role_bypasses_rls = role_bypasses_rls
        self.calls: list[tuple[str, Any]] = []
        self.rollback_count = 0
        self.commit_count = 0
        self.close_count = 0

    def execute(self, sql: str, params: Any = None):
        self.calls.append((sql, params))
        if "costflow:capture_begin" in sql:
            if self.begin_error is not None:
                raise self.begin_error
            return _Result([])
        if "costflow:capture_snapshot_import" in sql:
            if self.snapshot_import_error is not None:
                raise self.snapshot_import_error
            return _Result([])
        if "costflow:capture_transaction" in sql:
            return _Result([(self.transaction_read_only, self.transaction_isolation)])
        if self.query_error is not None:
            raise self.query_error
        if "costflow:capture_database_identity" in sql:
            return _Result([self.identity])
        if "costflow:capture_table_inventory" in sql:
            assert params is not None
            requested_tables = tuple(params[0])
            return _Result([(name,) for name in self.public_tables if name in requested_tables])
        if "costflow:capture_table_rows" in sql:
            name = next(table for table in self.business_tables if f'"{table}"' in sql)
            return _Result([(json.dumps({"id": name}, separators=(",", ":")),)])
        if "costflow:capture_role_memberships" in sql:
            return _Result([])
        if "costflow:capture_roles" in sql:
            return _Result(
                [
                    (
                        "costflow_business",
                        self.role_can_login,
                        self.role_is_superuser,
                        True,
                        self.role_can_create_role,
                        self.role_can_create_database,
                        self.role_can_replicate,
                        self.role_bypasses_rls,
                    )
                ]
            )
        if "costflow:capture_row_security" in sql:
            return _Result([(name, True, False) for name in self.business_tables])
        if "costflow:capture_policies" in sql:
            return _Result(
                [
                    (
                        "public",
                        self.business_tables[0],
                        "costflow_business_select",
                        "PERMISSIVE",
                        ["costflow_business"],
                        "SELECT",
                        "(organization_id IS NOT NULL)",
                        None,
                    )
                ]
            )
        if "costflow:capture_permission_probe" in sql:
            return _Result([(True,)])
        if "costflow:capture_account_uuids" in sql:
            return _Result([(ACCOUNT_UUID,)])
        if "costflow:capture_mfa_identities" in sql:
            return _Result([(ACCOUNT_UUID, MFA_UUID, "totp", "verified")])
        raise AssertionError(f"unexpected query: {sql}")

    def rollback(self) -> None:
        self.rollback_count += 1

    def commit(self) -> None:
        self.commit_count += 1

    def close(self) -> None:
        self.close_count += 1


class _RecordingInput(StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.flush_count = 0
        self.close_count = 0

    def flush(self) -> None:
        self.flush_count += 1

    def close(self) -> None:
        self.close_count += 1


class _ScriptedProcess:
    def __init__(self, stdout_text: str, stderr_text: str = "") -> None:
        self.stdin = _RecordingInput()
        self.stdout = StringIO(stdout_text)
        self.stderr = StringIO(stderr_text)
        self.returncode: int | None = None
        self.terminated = False

    def poll(self) -> int | None:
        if self.stdout.tell() == len(self.stdout.getvalue()) and self.returncode is not None:
            return self.returncode
        return None

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        self.returncode = 0 if self.returncode is None else self.returncode
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 1


def test_capture_allows_loopback_tunnel_but_binds_independent_production_identity(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    connection = _Connection(spec=spec)
    output = StringIO()

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda dsn: connection if SECRET in dsn else None,
        capture_spec=spec,
        stdout=output,
    )

    assert result == 0
    manifest_path = tmp_path / "expected.json"
    evidence_path = tmp_path / "capture-evidence.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert set(manifest) == {
        "schema_version",
        "evidence_type",
        "business_table_manifest",
        "business_tables",
        "roles",
        "role_memberships",
        "policies",
        "permission_probes",
        "accounts",
    }
    assert manifest["evidence_type"] == "costflow.business_restore_expected.v1"
    assert len(manifest["business_tables"]) == EXPECTED_BUSINESS_TABLE_COUNT
    assert manifest["business_table_manifest"] == mod.EXPECTED_BUSINESS_TABLE_MANIFEST
    assert manifest["roles"] == [
        {
            "name": "costflow_business",
            "can_login": True,
            "is_superuser": False,
            "inherits": True,
            "can_create_role": False,
            "can_create_database": False,
            "can_replicate": False,
            "bypasses_rls": False,
        }
    ]
    assert evidence["evidence_type"] == ("costflow.business_restore_expected_capture.v1")
    assert evidence["status"] == "passed"
    assert evidence["dump"] == {"sha256": dump_sha256, "verified": True}
    assert evidence["production_database_identity"] == {
        "expected_sha256": _identity_sha(PRODUCTION_IDENTITY),
        "actual_sha256": _identity_sha(PRODUCTION_IDENTITY),
        "verified": True,
    }
    assert evidence["source"] == {
        "commit": SOURCE_COMMIT,
        "tree": SOURCE_TREE,
        "source_archive_sha256": SOURCE_ARCHIVE_SHA256,
        "canonical_snapshot_sha256": CANONICAL_SNAPSHOT_SHA256,
        "active_source_count": 30_685,
    }
    assert evidence["transaction"] == {
        "isolation": "repeatable read",
        "read_only": True,
        "rolled_back": True,
    }
    assert evidence["capture_spec"]["business_table_count"] == EXPECTED_BUSINESS_TABLE_COUNT
    assert (
        evidence["capture_spec"]["business_table_manifest_sha256"]
        == mod.EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"]
    )
    assert evidence["capture_spec"]["migration_last"] == "042"
    assert evidence["capture_spec"]["permission_probe_count"] > 0
    assert evidence["capture_spec"]["sha256"] == _canonical_sha(
        {
            "business_tables": list(EXPECTED_BUSINESS_TABLES),
            "business_table_manifest": mod.EXPECTED_BUSINESS_TABLE_MANIFEST,
            "role": "costflow_business",
            "table_privileges": [
                "DELETE",
                "INSERT",
                "REFERENCES",
                "SELECT",
                "TRIGGER",
                "TRUNCATE",
                "UPDATE",
            ],
            "schema_privileges": ["CREATE", "USAGE"],
        }
    )
    assert evidence["expected_manifest"] == {
        "evidence_type": "costflow.business_restore_expected.v1",
        "sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
    }
    binding_contract = {
        "dump_sha256": dump_sha256,
        "production_database_identity_sha256": _identity_sha(PRODUCTION_IDENTITY),
        "capture_spec_sha256": evidence["capture_spec"]["sha256"],
        "expected_manifest_sha256": evidence["expected_manifest"]["sha256"],
        "source": evidence["source"],
    }
    assert evidence["binding"] == {
        **binding_contract,
        "sha256": _canonical_sha(binding_contract),
    }
    assert connection.rollback_count == 1
    assert connection.commit_count == 0
    assert connection.close_count == 1
    assert "repeatable read read only" in connection.calls[0][0].lower()
    assert "costflow:capture_begin" in connection.calls[0][0]
    rendered = (
        manifest_path.read_text(encoding="utf-8")
        + evidence_path.read_text(encoding="utf-8")
        + output.getvalue()
    )
    for sensitive in (
        SECRET,
        "127.0.0.1",
        ACCOUNT_UUID,
        MFA_UUID,
        "organization_id",
        json.dumps({"id": EXPECTED_BUSINESS_TABLES[0]}, separators=(",", ":")),
        PRODUCTION_IDENTITY[0],
        PRODUCTION_IDENTITY[1],
    ):
        assert sensitive not in rendered
    assert len(manifest["permission_probes"]) == (
        EXPECTED_BUSINESS_TABLE_COUNT * len(mod.CAPTURE_SPEC.table_privileges)
        + len(mod.CAPTURE_SPEC.schema_privileges)
    )
    assert {
        item["privilege"]
        for item in manifest["permission_probes"]
        if item["object_type"] == "table"
    } == {"DELETE", "INSERT", "REFERENCES", "SELECT", "TRIGGER", "TRUNCATE", "UPDATE"}
    assert {
        item["privilege"]
        for item in manifest["permission_probes"]
        if item["object_type"] == "schema"
    } == {"CREATE", "USAGE"}


def test_identity_mismatch_prevents_disposable_self_certification(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    connection = _Connection(spec=spec, identity=DISPOSABLE_IDENTITY)
    output = StringIO()

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: connection,
        capture_spec=spec,
        stdout=output,
    )

    assert result == 5
    assert json.loads(output.getvalue()) == {
        "schema_version": 1,
        "evidence_type": "costflow.business_restore_expected_capture.v1",
        "status": "failed",
        "error_code": "production_database_identity_mismatch",
    }
    assert not (tmp_path / "expected.json").exists()
    assert not (tmp_path / "capture-evidence.json").exists()
    assert connection.rollback_count == 1
    assert connection.close_count == 1
    assert DISPOSABLE_IDENTITY[0] not in output.getvalue()
    assert DISPOSABLE_IDENTITY[1] not in output.getvalue()


def test_invalid_dump_hash_fails_before_database_connection(tmp_path: Path) -> None:
    dump_path, _dump_sha256 = _dump(tmp_path)
    spec = _capture_spec("0" * 64)
    output = StringIO()
    calls: list[str] = []

    result = mod.main(
        environ=_environ(tmp_path, dump_path, "0" * 64),
        connector=lambda dsn: calls.append(dsn),
        capture_spec=spec,
        stdout=output,
    )

    assert result == 2
    assert calls == []
    assert json.loads(output.getvalue())["error_code"] == "dump_sha256_mismatch"
    assert not (tmp_path / "expected.json").exists()
    assert not (tmp_path / "capture-evidence.json").exists()


def test_incomplete_dynamic_capture_spec_fails_before_database_connection(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(
        dump_sha256,
        table_count=EXPECTED_BUSINESS_TABLE_COUNT - 1,
    )
    output = StringIO()
    calls: list[str] = []

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda dsn: calls.append(dsn),
        capture_spec=spec,
        stdout=output,
    )

    assert result == 2
    assert calls == []
    assert json.loads(output.getvalue())["error_code"] == "capture_spec_invalid"


def test_authority_inventory_must_contain_all_migration_manifest_business_tables(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    connection = _Connection(
        spec=spec,
        inventory_table_count=EXPECTED_BUSINESS_TABLE_COUNT - 1,
    )
    output = StringIO()

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: connection,
        capture_spec=spec,
        stdout=output,
    )

    assert result == 5
    assert json.loads(output.getvalue())["error_code"] == ("business_table_inventory_mismatch")
    assert connection.rollback_count == 1
    assert not (tmp_path / "expected.json").exists()
    assert not (tmp_path / "capture-evidence.json").exists()


def test_inventory_query_uses_migration_manifest_names_and_excludes_unrelated_public_table(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    connection = _Connection(
        spec=spec,
        extra_public_tables=("graphql_public", "supabase_extension_state"),
    )

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: connection,
        capture_spec=spec,
        stdout=StringIO(),
    )

    assert result == 0
    manifest = json.loads((tmp_path / "expected.json").read_text(encoding="utf-8"))
    assert tuple(item["name"] for item in manifest["business_tables"]) == (EXPECTED_BUSINESS_TABLES)
    inventory_call = next(
        (sql, params)
        for sql, params in connection.calls
        if "costflow:capture_table_inventory" in sql
    )
    assert "c.relname = any(%s)" in inventory_call[0]
    assert inventory_call[1] == (list(EXPECTED_BUSINESS_TABLES),)
    assert "graphql_public" not in inventory_call[1][0]
    assert "supabase_extension_state" not in inventory_call[1][0]


def test_capture_spec_rejects_any_change_to_migration_manifest_business_tables(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(
        dump_sha256,
        business_tables=(
            *EXPECTED_BUSINESS_TABLES[:-1],
            "unapproved_business_table",
        ),
    )
    calls: list[str] = []
    output = StringIO()

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda dsn: calls.append(dsn),
        capture_spec=spec,
        stdout=output,
    )

    assert result == 2
    assert calls == []
    assert json.loads(output.getvalue())["error_code"] == "capture_spec_invalid"


def test_capture_requires_login_capability_on_costflow_business_role(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    connection = _Connection(spec=spec, role_can_login=False)
    output = StringIO()

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: connection,
        capture_spec=spec,
        stdout=output,
    )

    assert result == 5
    assert json.loads(output.getvalue())["error_code"] == ("costflow_business_login_required")
    assert connection.rollback_count == 1
    assert not (tmp_path / "expected.json").exists()


@pytest.mark.parametrize(
    ("connection_kwargs", "error_code"),
    (
        ({"role_is_superuser": True}, "costflow_business_superuser_forbidden"),
        (
            {"role_can_create_role": True},
            "costflow_business_createrole_forbidden",
        ),
        (
            {"role_can_create_database": True},
            "costflow_business_createdb_forbidden",
        ),
        ({"role_can_replicate": True}, "costflow_business_replication_forbidden"),
        ({"role_bypasses_rls": True}, "costflow_business_bypassrls_forbidden"),
    ),
)
def test_capture_rejects_forbidden_costflow_business_capability(
    tmp_path: Path,
    connection_kwargs: dict[str, bool],
    error_code: str,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    connection = _Connection(spec=spec, **connection_kwargs)
    output = StringIO()

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: connection,
        capture_spec=spec,
        stdout=output,
    )

    assert result == 5
    assert json.loads(output.getvalue())["error_code"] == error_code
    assert connection.rollback_count == 1
    assert not (tmp_path / "expected.json").exists()


def test_transaction_must_be_repeatable_read_and_read_only(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    connection = _Connection(
        spec=spec,
        transaction_read_only="off",
        transaction_isolation="read committed",
    )
    output = StringIO()

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: connection,
        capture_spec=spec,
        stdout=output,
    )

    assert result == 3
    assert json.loads(output.getvalue())["error_code"] == "capture_transaction_not_read_only"
    assert connection.rollback_count == 1
    assert connection.commit_count == 0
    assert connection.close_count == 1
    assert not (tmp_path / "expected.json").exists()
    assert not (tmp_path / "capture-evidence.json").exists()


@pytest.mark.parametrize("flag", ["--snapshot-id", "--snapshot"])
@pytest.mark.parametrize("transport", ["dsn", "ssh_admin"])
def test_exported_snapshot_import_precedes_first_query_and_binds_sanitized_evidence(
    tmp_path: Path, flag: str, transport: str,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    connection = _Connection(spec=_capture_spec(dump_sha256))
    environment = (_ssh_environ if transport == "ssh_admin" else _environ)(
        tmp_path, dump_path, dump_sha256,
    )
    output = StringIO()
    assert mod.main(
        argv=[flag, SNAPSHOT_ID], environ=environment,
        connector=lambda _dsn: connection, ssh_connector=lambda _config: connection,
        stdout=output,
    ) == 0
    statements = [sql.strip().lower() for sql, _params in connection.calls]
    assert "costflow:capture_begin" in statements[0]
    assert statements[1] == (
        f"set transaction snapshot '{SNAPSHOT_ID.lower()}' /* costflow:capture_snapshot_import */"
    )
    assert statements[2].startswith("select ")
    assert "costflow:capture_transaction" in statements[2]
    evidence = json.loads(output.getvalue())
    snapshot_import = {
        "snapshot_id_sha256": hashlib.sha256(SNAPSHOT_ID.encode("ascii")).hexdigest(),
        "imported_before_first_query": True,
    }
    assert evidence["snapshot_import"] == snapshot_import
    assert evidence["transaction"] == {
        "isolation": "repeatable read", "read_only": True, "rolled_back": True,
    }
    assert set(evidence["binding"]) == {
        "dump_sha256", "production_database_identity_sha256", "capture_spec_sha256",
        "expected_manifest_sha256", "source", "sha256",
    }
    contract = {key: value for key, value in evidence["binding"].items() if key != "sha256"}
    assert evidence["binding"]["sha256"] == _canonical_sha(contract)
    assert SNAPSHOT_ID not in output.getvalue()
    assert connection.rollback_count == connection.close_count == 1
    assert connection.commit_count == 0


@pytest.mark.parametrize(
    "snapshot_id",
    ["", "none", " 00000003-0000001B-1", "00000003-0000001B-0", "00000003-0000001B-1\n",
     "00000003-0000001B-1'; select secret", "00000003-0000001B-1\\gexec"],
)
def test_invalid_snapshot_id_fails_before_connection_without_echoing_value(tmp_path, snapshot_id):
    dump_path, dump_sha256 = _dump(tmp_path)
    output = StringIO()
    calls = []
    assert mod.main(
        argv=["--snapshot-id", snapshot_id], environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: calls.append("connected"), stdout=output,
    ) == 2
    assert calls == []
    assert json.loads(output.getvalue())["error_code"] == "snapshot_id_invalid"
    assert not (tmp_path / "expected.json").exists()
    assert not (tmp_path / "capture-evidence.json").exists()


def test_direct_snapshot_begin_rejects_unvalidated_id_before_any_statement():
    connection = _Connection(spec=mod.CAPTURE_SPEC)
    with pytest.raises(mod.CaptureInputError, match="^snapshot_id_invalid$"):
        mod._begin_read_only_snapshot(connection, "invalid'; SELECT secret")
    assert connection.calls == []


@pytest.mark.parametrize("reason", ["expired_exporter", "different_database", "missing_snapshot"])
def test_snapshot_import_failure_prevents_all_queries_and_artifact_publication(tmp_path, reason):
    dump_path, dump_sha256 = _dump(tmp_path)
    connection = _Connection(
        spec=_capture_spec(dump_sha256),
        snapshot_import_error=RuntimeError(f"{reason} {SNAPSHOT_ID} {SECRET}"),
    )
    output = StringIO()
    assert mod.main(
        argv=["--snapshot-id", SNAPSHOT_ID], environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: connection, stdout=output,
    ) == 3
    assert json.loads(output.getvalue())["error_code"] == "capture_query_failed"
    assert SECRET not in output.getvalue() and SNAPSHOT_ID not in output.getvalue()
    assert len(connection.calls) == 2
    assert not any(sql.strip().lower().startswith("select ") for sql, _params in connection.calls)
    assert connection.rollback_count == connection.close_count == 1
    assert connection.commit_count == 0
    assert not (tmp_path / "expected.json").exists()
    assert not (tmp_path / "capture-evidence.json").exists()


@pytest.mark.parametrize("argv", [
    ["--snapshot-id"], ["--snapshot-id", SNAPSHOT_ID, "--snapshot", SNAPSHOT_ID],
    ["--unexpected", SECRET], ["--snap", SECRET],
])
def test_snapshot_cli_errors_are_sanitized_before_connection(tmp_path, argv):
    output = StringIO()
    assert mod.main(argv=argv, environ={}, stdout=output) == 2
    assert json.loads(output.getvalue())["error_code"] == "capture_arguments_invalid"
    assert SECRET not in output.getvalue()


def test_transaction_start_failure_is_sanitized_and_writes_no_artifacts(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    connection = _Connection(
        spec=spec,
        begin_error=RuntimeError(f"cannot begin for {SECRET}"),
    )
    output = StringIO()

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: connection,
        capture_spec=spec,
        stdout=output,
    )

    assert result == 3
    assert json.loads(output.getvalue())["error_code"] == "capture_query_failed"
    assert SECRET not in output.getvalue()
    assert connection.rollback_count == 1
    assert connection.close_count == 1
    assert not (tmp_path / "expected.json").exists()
    assert not (tmp_path / "capture-evidence.json").exists()


def test_query_failure_never_renders_dsn_identity_uuid_mfa_or_policy(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    sensitive_error = RuntimeError(
        f"{SECRET} {ACCOUNT_UUID} {MFA_UUID} organization_id {PRODUCTION_IDENTITY[0]}"
    )
    connection = _Connection(spec=spec, query_error=sensitive_error)
    output = StringIO()

    result = mod.main(
        environ=_environ(tmp_path, dump_path, dump_sha256),
        connector=lambda _dsn: connection,
        capture_spec=spec,
        stdout=output,
    )

    assert result == 3
    assert json.loads(output.getvalue())["error_code"] == "capture_query_failed"
    for sensitive in (
        SECRET,
        "127.0.0.1",
        ACCOUNT_UUID,
        MFA_UUID,
        "organization_id",
        PRODUCTION_IDENTITY[0],
    ):
        assert sensitive not in output.getvalue()
    assert connection.rollback_count == 1
    assert connection.close_count == 1


def test_missing_independent_identity_hash_fails_before_connecting(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    environment = _environ(tmp_path, dump_path, dump_sha256)
    environment.pop("COSTFLOW_EXPECTED_PRODUCTION_DB_IDENTITY_SHA256")
    output = StringIO()
    calls: list[str] = []

    result = mod.main(
        environ=environment,
        connector=lambda dsn: calls.append(dsn),
        capture_spec=spec,
        stdout=output,
    )

    assert result == 2
    assert calls == []
    assert json.loads(output.getvalue())["error_code"] == (
        "expected_production_database_identity_sha256_invalid"
    )


@pytest.mark.parametrize(
    ("field", "value", "error_code"),
    [
        ("COSTFLOW_SOURCE_COMMIT", "a" * 39, "source_commit_invalid"),
        ("COSTFLOW_SOURCE_TREE", "not-a-tree", "source_tree_invalid"),
        (
            "COSTFLOW_SOURCE_ARCHIVE_SHA256",
            "c" * 63,
            "source_archive_sha256_invalid",
        ),
        (
            "COSTFLOW_CANONICAL_SNAPSHOT_SHA256",
            "d" * 63,
            "canonical_snapshot_sha256_invalid",
        ),
        (
            "COSTFLOW_EXPECTED_ACTIVE_SOURCE_COUNT",
            "30141",
            "expected_active_source_count_invalid",
        ),
    ],
)
def test_invalid_source_identity_fails_before_connecting(
    tmp_path: Path,
    field: str,
    value: str,
    error_code: str,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    environment = _environ(tmp_path, dump_path, dump_sha256)
    environment[field] = value
    output = StringIO()
    calls: list[str] = []

    result = mod.main(
        environ=environment,
        connector=lambda dsn: calls.append(dsn),
        capture_spec=spec,
        stdout=output,
    )

    assert result == 2
    assert calls == []
    assert json.loads(output.getvalue())["error_code"] == error_code
    assert not (tmp_path / "expected.json").exists()
    assert not (tmp_path / "capture-evidence.json").exists()


def test_default_capture_spec_is_derived_from_migrations_through_042() -> None:
    assert mod.CAPTURE_SPEC.business_tables == EXPECTED_BUSINESS_TABLES
    assert mod.CAPTURE_SPEC.business_table_manifest == mod.EXPECTED_BUSINESS_TABLE_MANIFEST
    assert mod.EXPECTED_BUSINESS_TABLE_MANIFEST["migration_last"] == "042"
    assert (
        mod.EXPECTED_BUSINESS_TABLE_MANIFEST["business_table_count"]
        == EXPECTED_BUSINESS_TABLE_COUNT
    )
    assert mod.CAPTURE_SPEC.role == "costflow_business"
    assert not hasattr(mod.CAPTURE_SPEC, "required_dump_sha256")
    assert mod.CAPTURE_SPEC.table_privileges == (
        "DELETE",
        "INSERT",
        "REFERENCES",
        "SELECT",
        "TRIGGER",
        "TRUNCATE",
        "UPDATE",
    )
    assert mod.CAPTURE_SPEC.schema_privileges == ("CREATE", "USAGE")


def test_ssh_admin_capture_uses_one_read_only_session_for_tables_roles_and_auth(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    spec = _capture_spec(dump_sha256)
    environment = _ssh_environ(tmp_path, dump_path, dump_sha256)
    connection = _Connection(spec=spec)
    ssh_configs: list[mod.SshAdminConfig] = []
    dsn_calls: list[str] = []

    result = mod.main(
        environ=environment,
        connector=lambda dsn: dsn_calls.append(dsn),
        ssh_connector=lambda config: (
            ssh_configs.append(config),
            connection,
        )[1],
        capture_spec=spec,
        stdout=StringIO(),
    )

    assert result == 0
    assert dsn_calls == []
    assert len(ssh_configs) == 1
    assert ssh_configs[0].host == "capture.example.test"
    assert ssh_configs[0].port == 2222
    assert ssh_configs[0].user == "capture_admin"
    assert connection.rollback_count == 1
    assert connection.commit_count == 0
    assert connection.close_count == 1
    markers = [
        marker
        for sql, _params in connection.calls
        for marker in (
            "costflow:capture_begin",
            "costflow:capture_table_rows",
            "costflow:capture_roles",
            "costflow:capture_account_uuids",
            "costflow:capture_mfa_identities",
        )
        if marker in sql
    ]
    assert markers[0] == "costflow:capture_begin"
    assert markers.count("costflow:capture_table_rows") == (EXPECTED_BUSINESS_TABLE_COUNT)
    assert "costflow:capture_roles" in markers
    assert "costflow:capture_account_uuids" in markers
    assert "costflow:capture_mfa_identities" in markers
    evidence = json.loads((tmp_path / "capture-evidence.json").read_text(encoding="utf-8"))
    assert evidence["authority_transport"] == {"mode": "ssh_admin"}


def test_ssh_admin_command_is_fixed_argv_and_never_reads_postgres_password(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    environment = _ssh_environ(tmp_path, dump_path, dump_sha256)
    config = mod._load_ssh_admin_config(environment)

    argv = mod._ssh_admin_command(config)

    assert argv == [
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=2",
        "-p",
        "2222",
        "-i",
        str(config.key_path),
        "capture_admin@capture.example.test",
        "sudo",
        "-n",
        "docker",
        "exec",
        "-i",
        "supabase-db",
        "psql",
        "--no-psqlrc",
        "--no-password",
        "--quiet",
        "--tuples-only",
        "--set=ON_ERROR_STOP=1",
        "--set=VERBOSITY=sqlstate",
        "--username=postgres",
        "--dbname=postgres",
    ]
    assert SECRET not in " ".join(argv)
    assert "POSTGRES_PASSWORD" not in " ".join(argv)


def test_ssh_admin_csv_frames_return_rows_in_process_without_raw_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", SECRET)
    monkeypatch.setenv("COSTFLOW_AUTHORITY_DSN", f"postgresql://user:{SECRET}@db/x")
    dump_path, dump_sha256 = _dump(tmp_path)
    config = mod._load_ssh_admin_config(_ssh_environ(tmp_path, dump_path, dump_sha256))
    process = _ScriptedProcess(
        "\n".join(
            (
                "__COSTFLOW_CAPTURE_BEGIN_begin__",
                "__COSTFLOW_CAPTURE_END_begin__",
                "__COSTFLOW_CAPTURE_BEGIN_accounts__",
                f'"{ACCOUNT_UUID}"',
                "__COSTFLOW_CAPTURE_END_accounts__",
                "__COSTFLOW_CAPTURE_BEGIN_rollback__",
                "__COSTFLOW_CAPTURE_END_rollback__",
                "",
            )
        )
    )
    popen_calls: list[tuple[list[str], dict[str, Any]]] = []

    connection = mod.SshAdminPsqlConnection(
        config,
        process_factory=lambda argv, **kwargs: (
            popen_calls.append((argv, kwargs)),
            process,
        )[1],
        nonce_factory=iter(("begin", "accounts", "rollback")).__next__,
    )
    connection.execute(
        "begin isolation level repeatable read read only /* costflow:capture_begin */"
    )
    rows = list(
        connection.execute(
            "select id::text from auth.users order by id::text /* costflow:capture_account_uuids */"
        )
    )
    connection.rollback()
    connection.close()

    assert rows == [(ACCOUNT_UUID,)]
    assert len(popen_calls) == 1
    assert popen_calls[0][0] == mod._ssh_admin_command(config)
    assert popen_calls[0][1]["shell"] is False
    child_environment = popen_calls[0][1]["env"]
    assert "POSTGRES_PASSWORD" not in child_environment
    assert "COSTFLOW_AUTHORITY_DSN" not in child_environment
    assert SECRET not in json.dumps(child_environment, sort_keys=True)
    sent = process.stdin.getvalue()
    assert "begin isolation level repeatable read read only" in sent.lower()
    assert "COPY (" in sent
    assert "auth.users" in sent
    assert ACCOUNT_UUID not in sent


def test_ssh_snapshot_import_is_framed_statement_before_transaction_query(tmp_path):
    dump_path, dump_sha256 = _dump(tmp_path)
    config = mod._load_ssh_admin_config(_ssh_environ(tmp_path, dump_path, dump_sha256))
    process = _ScriptedProcess("\n".join((
        "__COSTFLOW_CAPTURE_BEGIN_begin__", "__COSTFLOW_CAPTURE_END_begin__",
        "__COSTFLOW_CAPTURE_BEGIN_import__", "__COSTFLOW_CAPTURE_END_import__",
        "__COSTFLOW_CAPTURE_BEGIN_transaction__", '"on","repeatable read"',
        "__COSTFLOW_CAPTURE_END_transaction__", "",
    )))
    connection = mod.SshAdminPsqlConnection(
        config, process_factory=lambda _argv, **_kwargs: process,
        nonce_factory=iter(("begin", "import", "transaction")).__next__,
    )
    mod._begin_read_only_snapshot(connection, SNAPSHOT_ID)
    connection.close()
    sent = process.stdin.getvalue()
    begin_position = sent.index("begin isolation level")
    import_position = sent.index(f"set transaction snapshot '{SNAPSHOT_ID}'")
    query_position = sent.index("COPY (")
    assert begin_position < import_position < query_position
    assert sent.count("COPY (") == 1


@pytest.mark.parametrize("statement", [
    "set transaction snapshot 'bad' /* costflow:capture_snapshot_import */",
    "set transaction snapshot '00000003-0000001B-1'",
    "set transaction snapshot '00000003-0000001B-1'; SELECT secret",
    "set transaction snapshot '00000003-0000001B-1' /* costflow:capture_snapshot_import */ SELECT secret",
])
def test_ssh_adapter_rejects_snapshot_statements_outside_fixed_grammar(statement):
    with pytest.raises(mod.CaptureRuntimeError, match="^ssh_admin_query_not_allowed$"):
        mod._validate_ssh_capture_sql(statement)


def test_ssh_admin_csv_frame_accepts_large_authority_row_and_restores_limit(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    config = mod._load_ssh_admin_config(_ssh_environ(tmp_path, dump_path, dump_sha256))
    original_limit = csv.field_size_limit()
    fixture_limit = min(original_limit, 1024 * 1024)
    csv.field_size_limit(fixture_limit)
    try:
        large_row = "x" * (fixture_limit + 1)
        process = _ScriptedProcess(
            "\n".join(
                (
                    "__COSTFLOW_CAPTURE_BEGIN_large__",
                    f'"{large_row}"',
                    "__COSTFLOW_CAPTURE_END_large__",
                    "",
                )
            )
        )
        connection = mod.SshAdminPsqlConnection(
            config,
            process_factory=lambda _argv, **_kwargs: process,
            nonce_factory=lambda: "large",
        )

        rows = list(
            connection.execute(
                "select to_jsonb(t)::text from public.large_table as t "
                "/* costflow:capture_table_rows */"
            )
        )
        connection.close()

        assert len(rows) == 1
        assert len(rows[0][0]) == len(large_row)
        assert csv.field_size_limit() == fixture_limit
    finally:
        csv.field_size_limit(original_limit)


@pytest.mark.parametrize(
    ("field", "value", "error_code"),
    [
        ("PHASE9_SSH_HOST", "host;touch-owned", "ssh_admin_host_invalid"),
        ("PHASE9_SSH_PORT", "0", "ssh_admin_port_invalid"),
        ("PHASE9_SSH_USER", "-oProxyCommand=bad", "ssh_admin_user_invalid"),
        ("PHASE9_SSH_KEY_PATH", "missing-key", "ssh_admin_key_invalid"),
    ],
)
def test_ssh_admin_invalid_command_input_fails_before_process_start(
    tmp_path: Path,
    field: str,
    value: str,
    error_code: str,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    environment = _ssh_environ(tmp_path, dump_path, dump_sha256)
    environment[field] = value
    output = StringIO()
    calls: list[Any] = []

    result = mod.main(
        environ=environment,
        connector=lambda dsn: calls.append(dsn),
        ssh_connector=lambda config: calls.append(config),
        capture_spec=_capture_spec(dump_sha256),
        stdout=output,
    )

    assert result == 2
    assert calls == []
    assert json.loads(output.getvalue())["error_code"] == error_code


def test_ssh_admin_transport_failure_is_sanitized_and_writes_no_artifacts(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    environment = _ssh_environ(tmp_path, dump_path, dump_sha256)
    output = StringIO()

    result = mod.main(
        environ=environment,
        ssh_connector=lambda _config: (_ for _ in ()).throw(
            mod.CaptureRuntimeError("ssh_admin_psql_sqlstate_42501")
        ),
        capture_spec=_capture_spec(dump_sha256),
        stdout=output,
    )

    assert result == 3
    assert json.loads(output.getvalue()) == {
        "schema_version": 1,
        "evidence_type": "costflow.business_restore_expected_capture.v1",
        "status": "failed",
        "error_code": "ssh_admin_psql_sqlstate_42501",
    }
    assert SECRET not in output.getvalue()
    assert not (tmp_path / "expected.json").exists()
    assert not (tmp_path / "capture-evidence.json").exists()


def test_ssh_admin_process_stderr_retains_only_sanitized_sqlstate(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    config = mod._load_ssh_admin_config(_ssh_environ(tmp_path, dump_path, dump_sha256))
    process = _ScriptedProcess("", f"ERROR: 42501 {SECRET}\n")
    process.returncode = 1
    connection = mod.SshAdminPsqlConnection(
        config,
        process_factory=lambda _argv, **_kwargs: process,
    )

    with pytest.raises(mod.CaptureRuntimeError) as captured:
        connection.execute("select 1 /* costflow:capture_database_identity */")
    connection.close()

    assert captured.value.error_code == "ssh_admin_psql_sqlstate_42501"
    assert SECRET not in str(captured.value)


def test_ssh_admin_transport_rejects_write_and_role_change_before_remote_io(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    config = mod._load_ssh_admin_config(_ssh_environ(tmp_path, dump_path, dump_sha256))
    process = _ScriptedProcess("")
    connection = mod.SshAdminPsqlConnection(
        config,
        process_factory=lambda _argv, **_kwargs: process,
    )

    for sql in (
        "grant select on public.source_transactions to costflow_business",
        "set role costflow_business",
        "delete from public.source_transactions",
    ):
        with pytest.raises(mod.CaptureRuntimeError) as captured:
            connection.execute(sql)
        assert captured.value.error_code == "ssh_admin_query_not_allowed"
    assert process.stdin.getvalue() == ""
    connection.close()


class _GeneratingConnection(_Connection):
    def __init__(self, *, spec, **kwargs):
        super().__init__(spec=spec, **kwargs)
        self.exported = False
        self.events = []

    def execute(self, sql, params=None):
        if "costflow:capture_snapshot_export" in sql:
            assert self.rollback_count == self.close_count == 0
            self.calls.append((sql, params))
            self.exported = True
            self.events.append("export")
            return _Result([(SNAPSHOT_ID,)])
        if "costflow:capture_table_inventory" in sql:
            assert self.exported and self.rollback_count == self.close_count == 0
            self.events.append("oracle")
        return super().execute(sql, params)

    def rollback(self):
        self.events.append("rollback")
        return super().rollback()

    def close(self):
        self.events.append("close")
        return super().close()


GENERATION_ARGS = ["--generate-dump", "--timeout-seconds", "30", "--max-dump-bytes", "65536",
                   "--reserve-disk-bytes", "1048576"]


def _generation_fixture(tmp_path):
    spec = _capture_spec(tmp_path)
    environment = _environ(tmp_path, tmp_path / "new.dump", "")
    connection = _GeneratingConnection(spec=spec)
    return spec, environment, connection


def _generation_runner(connection, environment, *, result_code=0, stderr=""):
    def run(command, **kwargs):
        assert connection.exported and connection.rollback_count == connection.close_count == 0
        assert command[0] == "pg_dump"
        assert command.count("--snapshot=" + SNAPSHOT_ID) == 1
        assert all(SECRET not in arg and PRODUCTION_IDENTITY[0] not in arg for arg in command)
        assert kwargs["env"]["PGDATABASE"] == environment["COSTFLOW_AUTHORITY_DSN"]
        assert kwargs["env"]["PGPASSFILE"] == "/dev/null"
        assert set(kwargs["env"]) == {"PGDATABASE", "PGPASSFILE", "PGCONNECT_TIMEOUT", "PATH", "LANG", "LC_ALL"}
        assert kwargs["terminate_descendants"] is True
        assert kwargs["file_size_limit"] == 65536 and 0 < kwargs["timeout"] <= 30
        assert "--format=custom" in command and "--compress=0" in command
        assert not any(arg.startswith(("--schema", "--table", "--no-owner", "--no-acl", "--jobs")) for arg in command)
        path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--file=")))
        assert path.parent.stat().st_mode & 0o777 == 0o700
        assert path.stat().st_mode & 0o777 == 0o600
        connection.events.append("dump")
        path.write_bytes(b"PGDMP\x01synthetic-unit-only")
        kwargs["check_capacity"]()
        return subprocess.CompletedProcess(command, result_code, "", stderr)
    return run


def test_generation_keeps_one_snapshot_through_dump_and_oracle_and_binds_bytes(tmp_path):
    spec, environment, connection = _generation_fixture(tmp_path)
    output = StringIO()
    code = mod.main(argv=GENERATION_ARGS, environ=environment, connector=lambda _dsn: connection,
                    capture_spec=spec, stdout=output, dump_runner=_generation_runner(connection, environment))
    assert code == 0
    assert connection.events == ["export", "dump", "oracle", "rollback", "close"]
    assert sum("costflow:capture_begin" in sql for sql, _ in connection.calls) == 1
    assert not any("capture_snapshot_import" in sql for sql, _ in connection.calls)
    assert connection.commit_count == 0
    evidence = json.loads(output.getvalue())
    dump = Path(environment["COSTFLOW_AUTHORITY_DUMP"])
    assert evidence["dump"]["sha256"] == hashlib.sha256(dump.read_bytes()).hexdigest()
    generation = evidence["generation"]
    assert generation["snapshot_id_sha256"] == hashlib.sha256(SNAPSHOT_ID.encode()).hexdigest()
    assert generation["exporter_held_through_dump_and_oracle"] is True
    assert generation["complete_recovery_qualified"] is False
    assert set(generation["unqualified"]) == {"other_databases", "cluster_globals", "external_attachments",
                                             "non_mvcc_sequence_state", "production_equivalent_runtime"}
    assert generation["capture_binding_sha256"] == evidence["binding"]["sha256"]
    assert generation["dump_sha256"] == evidence["dump"]["sha256"]
    assert generation["expected_manifest_sha256"] == evidence["expected_manifest"]["sha256"]
    assert generation["sha256"] == _canonical_sha({k: v for k, v in generation.items() if k != "sha256"})
    assert set(evidence["binding"]) == {"dump_sha256", "production_database_identity_sha256",
                                       "capture_spec_sha256", "expected_manifest_sha256", "source", "sha256"}
    assert evidence["binding"]["sha256"] == _canonical_sha({k: v for k, v in evidence["binding"].items() if k != "sha256"})
    for path in (dump, Path(environment["COSTFLOW_BUSINESS_RESTORE_EXPECTED_OUT"]),
                 Path(environment["COSTFLOW_BUSINESS_RESTORE_CAPTURE_EVIDENCE_OUT"])):
        assert path.stat().st_mode & 0o777 == 0o600
    for secret in (SECRET, SNAPSHOT_ID, PRODUCTION_IDENTITY[0], ACCOUNT_UUID, MFA_UUID):
        assert secret not in output.getvalue()
    assert not list(tmp_path.glob(".costflow-dump-*"))

    from scripts.phase9_acceptance_evidence import _validate_expected_capture
    failures = _validate_expected_capture(
        evidence, expected_binding=evidence["source"], expected_dump_sha256=evidence["dump"]["sha256"],
        expected_manifest_sha256=evidence["expected_manifest"]["sha256"],
    )
    assert "expected capture canonical binding is incomplete or mismatched" not in failures


@pytest.mark.parametrize("reason", ["dump_failure", "diagnostic_warning", "timeout", "oracle", "capacity", "size", "header"])
def test_generation_failure_never_publishes_and_cleans_owned_files(tmp_path, reason):
    spec, environment, connection = _generation_fixture(tmp_path)
    normal = _generation_runner(connection, environment)
    def runner(command, **kwargs):
        result = normal(command, **kwargs)
        path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--file=")))
        if reason == "dump_failure":
            return subprocess.CompletedProcess(command, 7, SECRET, f"{SNAPSHOT_ID} {SECRET}")
        if reason == "diagnostic_warning":
            return subprocess.CompletedProcess(command, 0, "", SECRET)
        if reason == "timeout":
            raise subprocess.TimeoutExpired(command, 1, output=SECRET, stderr=SECRET)
        if reason == "oracle":
            connection.query_error = RuntimeError(f"{SNAPSHOT_ID} {SECRET}")
        if reason == "capacity":
            space[0] = 0
            kwargs["check_capacity"]()
        if reason == "size":
            path.write_bytes(b"PGDMP" + b"x" * 65536)
            kwargs["check_capacity"]()
        if reason == "header":
            path.write_bytes(b"wrong")
        return result
    space = [10 * 1024**2]
    output = StringIO()
    assert mod.main(argv=GENERATION_ARGS, environ=environment, connector=lambda _dsn: connection,
                    capture_spec=spec, stdout=output, dump_runner=runner,
                    disk_usage=lambda _path: SimpleNamespace(free=space[0])) == 3
    assert connection.rollback_count == connection.close_count == 1
    assert connection.commit_count == 0
    assert not list(tmp_path.glob(".costflow-dump-*"))
    assert not Path(environment["COSTFLOW_AUTHORITY_DUMP"]).exists()
    assert not Path(environment["COSTFLOW_BUSINESS_RESTORE_EXPECTED_OUT"]).exists()
    assert not Path(environment["COSTFLOW_BUSINESS_RESTORE_CAPTURE_EVIDENCE_OUT"]).exists()
    assert SECRET not in output.getvalue() and SNAPSHOT_ID not in output.getvalue()


def test_generation_insufficient_initial_capacity_never_connects(tmp_path):
    spec, environment, _connection = _generation_fixture(tmp_path)
    output = StringIO()
    assert mod.main(argv=GENERATION_ARGS, environ=environment,
                    connector=lambda _dsn: pytest.fail("must not connect"), capture_spec=spec, stdout=output,
                    disk_usage=lambda _path: SimpleNamespace(free=1048576)) == 3
    assert json.loads(output.getvalue())["error_code"] == "generation_capacity_insufficient"
    assert not list(tmp_path.glob(".costflow-dump-*"))


@pytest.mark.parametrize("mutation", ["stale_hash", "existing_dump", "missing_budget", "external_snapshot", "budget_without_generation"])
def test_generation_input_refusal_precedes_connection(tmp_path, mutation):
    spec, environment, _connection = _generation_fixture(tmp_path)
    args = list(GENERATION_ARGS)
    if mutation == "stale_hash":
        environment["COSTFLOW_AUTHORITY_DUMP_SHA256"] = "a" * 64
    elif mutation == "existing_dump":
        Path(environment["COSTFLOW_AUTHORITY_DUMP"]).write_bytes(b"preserve-existing")
    elif mutation == "missing_budget":
        args = ["--generate-dump"]
    elif mutation == "external_snapshot":
        args += ["--snapshot-id", SNAPSHOT_ID]
    else:
        args.remove("--generate-dump")
    output = StringIO()
    assert mod.main(argv=args, environ=environment, connector=lambda _dsn: pytest.fail("must not connect"),
                    capture_spec=spec, stdout=output) == 2
    assert SECRET not in output.getvalue() and SNAPSHOT_ID not in output.getvalue()
    if mutation == "existing_dump":
        assert Path(environment["COSTFLOW_AUTHORITY_DUMP"]).read_bytes() == b"preserve-existing"


def test_generation_absolute_timeout_and_handler_restore(tmp_path):
    spec, environment, connection = _generation_fixture(tmp_path)
    clock = [0.0]
    normal = _generation_runner(connection, environment)
    previous = signal.getsignal(signal.SIGALRM)
    def runner(command, **kwargs):
        result = normal(command, **kwargs)
        clock[0] = 31.0
        return result
    output = StringIO()
    assert mod.main(argv=GENERATION_ARGS, environ=environment, connector=lambda _dsn: connection,
                    capture_spec=spec, stdout=output, dump_runner=runner, monotonic=lambda: clock[0]) == 3
    assert json.loads(output.getvalue())["error_code"] == "generation_timed_out"
    assert connection.rollback_count == connection.close_count == 1
    assert signal.getsignal(signal.SIGALRM) == previous
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


def test_generation_rollback_failure_still_closes_and_removes_owned_partial(tmp_path):
    spec, environment, connection = _generation_fixture(tmp_path)
    def rollback_failure():
        connection.rollback_count += 1
        raise RuntimeError(SECRET)
    connection.rollback = rollback_failure
    output = StringIO()
    assert mod.main(argv=GENERATION_ARGS, environ=environment, connector=lambda _dsn: connection,
                    capture_spec=spec, stdout=output, dump_runner=_generation_runner(connection, environment)) == 3
    assert connection.close_count == 1
    assert json.loads(output.getvalue())["error_code"] == "generation_cleanup_failed"
    assert SECRET not in output.getvalue()
    assert not list(tmp_path.glob(".costflow-dump-*"))
    assert not Path(environment["COSTFLOW_AUTHORITY_DUMP"]).exists()


def test_generation_publication_conflict_preserves_other_file_and_removes_own_links(tmp_path):
    spec, environment, connection = _generation_fixture(tmp_path)
    normal = _generation_runner(connection, environment)
    final = Path(environment["COSTFLOW_AUTHORITY_DUMP"])
    def runner(command, **kwargs):
        result = normal(command, **kwargs)
        final.write_bytes(b"independent-file")
        return result
    output = StringIO()
    assert mod.main(argv=GENERATION_ARGS, environ=environment, connector=lambda _dsn: connection,
                    capture_spec=spec, stdout=output, dump_runner=runner) == 3
    assert final.read_bytes() == b"independent-file"
    assert not Path(environment["COSTFLOW_BUSINESS_RESTORE_EXPECTED_OUT"]).exists()
    assert not Path(environment["COSTFLOW_BUSINESS_RESTORE_CAPTURE_EVIDENCE_OUT"]).exists()
    assert not list(tmp_path.glob(".costflow-dump-*"))


def test_generation_alarm_bounds_blocked_connector_and_sanitizes(tmp_path):
    spec, environment, _connection = _generation_fixture(tmp_path)
    def connector(_dsn):
        signal.getsignal(signal.SIGALRM)(signal.SIGALRM, None)
        pytest.fail("deadline handler must interrupt")
    output = StringIO()
    assert mod.main(argv=GENERATION_ARGS, environ=environment, connector=connector,
                    capture_spec=spec, stdout=output) == 3
    assert json.loads(output.getvalue())["error_code"] == "generation_timed_out"
    assert not list(tmp_path.glob(".costflow-dump-*"))


def test_generation_mismatched_database_identity_prevents_export_and_dump(tmp_path):
    spec, environment, connection = _generation_fixture(tmp_path)
    connection.identity = DISPOSABLE_IDENTITY
    output = StringIO()
    assert mod.main(argv=GENERATION_ARGS, environ=environment, connector=lambda _dsn: connection,
                    capture_spec=spec, stdout=output,
                    dump_runner=lambda *_a, **_kw: pytest.fail("wrong identity must not dump")) == 3
    assert json.loads(output.getvalue())["error_code"] == "production_database_identity_mismatch"
    assert connection.exported is False
    assert connection.rollback_count == connection.close_count == 1
    assert not list(tmp_path.glob(".costflow-dump-*"))


def test_generation_deadline_during_publication_removes_only_owned_links(tmp_path, monkeypatch):
    spec, environment, connection = _generation_fixture(tmp_path)
    original = mod.os.link
    count = [0]
    def interrupted_link(source, target):
        count[0] += 1
        if count[0] == 3:
            raise mod.CaptureRuntimeError("generation_timed_out")
        original(source, target)
    monkeypatch.setattr(mod.os, "link", interrupted_link)
    output = StringIO()
    assert mod.main(argv=GENERATION_ARGS, environ=environment, connector=lambda _dsn: connection,
                    capture_spec=spec, stdout=output, dump_runner=_generation_runner(connection, environment)) == 3
    assert json.loads(output.getvalue())["error_code"] == "generation_timed_out"
    for key in ("COSTFLOW_AUTHORITY_DUMP", "COSTFLOW_BUSINESS_RESTORE_EXPECTED_OUT",
                "COSTFLOW_BUSINESS_RESTORE_CAPTURE_EVIDENCE_OUT"):
        assert not Path(environment[key]).exists()
    assert not list(tmp_path.glob(".*.tmp")) and not list(tmp_path.glob(".costflow-dump-*"))


@pytest.mark.parametrize("output_bytes", [0, 65536])
def test_generation_capture_runner_enforces_dump_limit_and_stream_cap_without_process(tmp_path, monkeypatch, output_bytes):
    import resource

    from scripts import phase9_local_dump_restore as retained
    from scripts import real_auth_stack as owners

    limits = []
    events = []
    cleared = []
    monkeypatch.setattr(owners, "clear_child_signals", lambda: cleared.append(True))
    monkeypatch.setattr(resource, "setrlimit", lambda kind, limit: limits.append((kind, limit)))
    class Process:
        returncode = None
        def poll(self):
            self.returncode = None if output_bytes else 0
            return self.returncode
    def popen(command, **kwargs):
        assert kwargs["start_new_session"] is True
        kwargs["preexec_fn"]()
        kwargs["stderr"].write(b"x" * output_bytes)
        kwargs["stderr"].flush()
        return Process()
    monkeypatch.setattr(retained.subprocess, "Popen", popen)
    monkeypatch.setattr(retained, "_bounded_child_started", lambda *_a: events.append("start"))
    monkeypatch.setattr(retained, "_bounded_child_finished", lambda *_a: events.append("finish"))
    kwargs = dict(private_dir=tmp_path, check_capacity=lambda: None, timeout=1, env={},
                  terminate_descendants=True, file_size_limit=1048576)
    if output_bytes:
        with pytest.raises(retained.RestoreFailure, match="diagnostic_command_output_limit"):
            retained._diagnostic_run(["synthetic-never-executed"], **kwargs)
    else:
        assert retained._diagnostic_run(["synthetic-never-executed"], **kwargs).returncode == 0
    assert (resource.RLIMIT_FSIZE, (1048576, 1048576)) in limits
    assert cleared == [True]
    assert events == ["start", "finish"]


def test_default_connector_uses_autocommit_for_explicit_repeatable_read_begin(tmp_path, monkeypatch):
    import psycopg

    spec = _capture_spec(tmp_path)
    connection = _Connection(spec=spec)
    calls = []
    def connect(dsn, **kwargs):
        calls.append((dsn, kwargs))
        # psycopg's implicit BEGIN would otherwise precede the explicit RR BEGIN.
        assert kwargs == {"autocommit": True}
        return connection
    monkeypatch.setattr(psycopg, "connect", connect)
    result = mod._default_connector("postgresql://synthetic@127.0.0.1:65432/postgres")
    mod._begin_read_only_snapshot(result)
    assert result is connection and len(calls) == 1
    assert "begin isolation level repeatable read read only" in connection.calls[0][0]
    assert len(connection.calls) == 2


@pytest.mark.parametrize("fault", ["spawn", "registration", "poll", "cleanup"])
def test_generation_signal_safe_owned_client_start_and_cleanup(tmp_path, monkeypatch, fault):
    from scripts import phase7s_pytest_lanes as lanes
    from scripts import phase9_local_dump_restore as retained

    events = []
    class Process:
        pid = 42
        returncode = 0
        killed = waited = False
        def poll(self):
            if fault == "poll":
                blocked_alarm("poll")
                return None
            return 0
        def kill(self):
            self.killed = True
            events.append("kill")
        def wait(self, **_kwargs):
            self.waited = True
            events.append("wait")
            return 0
    process = Process()
    previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())

    def blocked_alarm(stage):
        assert signal.SIGALRM in signal.pthread_sigmask(signal.SIG_BLOCK, set())
        if fault == stage:
            signal.raise_signal(signal.SIGALRM)
            assert signal.SIGALRM in signal.sigpending()

    def popen(*_args, **_kwargs):
        events.append("spawn")
        blocked_alarm("spawn")
        return process

    def identity(pid):
        assert pid == process.pid
        events.append("register")
        blocked_alarm("registration")
        return {"pid": pid, "unit": True}

    def terminate(p, **kwargs):
        assert p is process and p._costflow_spawn_identity == {"pid": 42, "unit": True}
        assert kwargs == {"grace": 0.5}
        events.append("cleanup")
        blocked_alarm("cleanup")
        p.kill()
        p.wait()
        return {"cleanup_complete": True}

    monkeypatch.setattr(retained.subprocess, "Popen", popen)
    monkeypatch.setattr(lanes, "_lane_process_identity", identity)
    monkeypatch.setattr(lanes, "_terminate_lane_process", terminate)
    with mod._generation_deadline(30):
        with pytest.raises(mod.CaptureRuntimeError, match="generation_timed_out"):
            retained._diagnostic_run(["synthetic-never-executed"], private_dir=tmp_path,
                                    check_capacity=lambda: None, timeout=1, env={}, terminate_descendants=True)
    assert events == ["spawn", "register", "cleanup", "kill", "wait"]
    assert process.killed and process.waited
    assert signal.SIGALRM not in signal.sigpending()
    assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == previous_mask
