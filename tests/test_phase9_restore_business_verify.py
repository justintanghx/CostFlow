from __future__ import annotations

import hashlib
import json
import re
import sys
from io import StringIO
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_restore_business_verify as mod  # noqa: E402

TABLE_NAMES = mod.EXPECTED_BUSINESS_TABLES
TABLE_COUNT = len(TABLE_NAMES)


def _sha256_lines(lines: list[str]) -> str:
    canonical = []
    for line in lines:
        canonical.append(
            json.dumps(json.loads(line), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
    return hashlib.sha256("\n".join(sorted(canonical)).encode("utf-8")).hexdigest()


def _sha256_contract(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _policy_contract() -> list[dict[str, Any]]:
    first_table = TABLE_NAMES[0]
    return [
        {
            "schema": "public",
            "table": first_table,
            "name": f"{first_table}_scope",
            "permissive": "PERMISSIVE",
            "roles": ["costflow_business"],
            "command": "ALL",
            "using": "(project_id IS NOT NULL)",
            "check": "(project_id IS NOT NULL)",
        }
    ]


def _manifest_payload(release_version: str = "2.2.2") -> dict[str, Any]:
    table_names, schema_contract = mod.restore_contract(release_version)
    tables = []
    for index, table_name in enumerate(table_names):
        row = json.dumps({"id": index}, separators=(",", ":"))
        tables.append(
            {
                "name": table_name,
                "row_count": 1,
                "content_sha256": _sha256_lines([row]),
                "rls_enabled": True,
                "rls_forced": False,
            }
        )
    policies = _policy_contract()
    return {
        "schema_version": 1,
        "evidence_type": "costflow.business_restore_expected.v1",
        "business_table_manifest": schema_contract,
        "business_tables": tables,
        "roles": [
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
        ],
        "role_memberships": [],
        "policies": {
            "count": len(policies),
            "contract_sha256": _sha256_contract(policies),
        },
        "permission_probes": [
            {
                "role": "costflow_business",
                "object_type": "table",
                "schema": "public",
                "object": TABLE_NAMES[0],
                "privilege": "SELECT",
                "allowed": True,
            }
        ],
        "accounts": {
            "uuid_count": 1,
            "uuid_sha256": _sha256_lines(['"11111111-1111-1111-1111-111111111111"']),
            "mfa_count": 1,
            "mfa_sha256": _sha256_lines(
                [
                    json.dumps(
                        [
                            "11111111-1111-1111-1111-111111111111",
                            "22222222-2222-2222-2222-222222222222",
                            "totp",
                            "verified",
                        ],
                        separators=(",", ":"),
                    )
                ]
            ),
        },
    }


def _write_manifest(tmp_path: Path, payload: dict[str, Any] | None = None) -> Path:
    path = tmp_path / "expected-business-restore.json"
    path.write_text(
        json.dumps(payload or _manifest_payload(), ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return path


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
        changed_table: str | None = None,
        role_can_login: bool = True,
        role_is_superuser: bool = False,
        role_can_create_role: bool = False,
        role_can_create_database: bool = False,
        role_can_replicate: bool = False,
        role_bypasses_rls: bool = False,
        permission_allowed: bool = True,
        runtime_permission_allowed: bool = True,
        account_uuid: str = "11111111-1111-1111-1111-111111111111",
        inventory_identity_mismatch: bool = False,
        policy_using: str = "(project_id IS NOT NULL)",
        mfa_status: str = "verified",
        unexpected_membership: bool = False,
        unrelated_public_tables: tuple[str, ...] = (),
    ) -> None:
        self.changed_table = changed_table
        self.role_can_login = role_can_login
        self.role_is_superuser = role_is_superuser
        self.role_can_create_role = role_can_create_role
        self.role_can_create_database = role_can_create_database
        self.role_can_replicate = role_can_replicate
        self.role_bypasses_rls = role_bypasses_rls
        self.permission_allowed = permission_allowed
        self.runtime_permission_allowed = runtime_permission_allowed
        self.account_uuid = account_uuid
        self.inventory_identity_mismatch = inventory_identity_mismatch
        self.policy_using = policy_using
        self.mfa_status = mfa_status
        self.unexpected_membership = unexpected_membership
        self.unrelated_public_tables = unrelated_public_tables

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] | None = None):
        if "costflow:table_inventory" in sql:
            assert params is None
            names = list(TABLE_NAMES)
            if self.inventory_identity_mismatch:
                names[-1] = "unexpected_business_table"
            names.extend(self.unrelated_public_tables)
            return _Result([(name,) for name in names])
        del params
        if "costflow:table_rows" in sql:
            match = re.search(r'FROM "public"\."([a-z0-9_]+)" AS t', sql)
            assert match is not None
            table = match.group(1)
            index = TABLE_NAMES.index(table)
            row_id = 999 if table == self.changed_table else index
            return _Result([(json.dumps({"id": row_id}, separators=(",", ":")),)])
        if "costflow:roles" in sql:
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
        if "costflow:role_memberships" in sql:
            if self.unexpected_membership:
                return _Result([("costflow_business", "postgres", False)])
            return _Result([])
        if "costflow:row_security" in sql:
            return _Result([(name, True, False) for name in TABLE_NAMES])
        if "costflow:policies" in sql:
            return _Result(
                [
                    (
                        "public",
                        TABLE_NAMES[0],
                        f"{TABLE_NAMES[0]}_scope",
                        "PERMISSIVE",
                        ["costflow_business"],
                        "ALL",
                        self.policy_using,
                        "(project_id IS NOT NULL)",
                    )
                ]
            )
        if "costflow:permission_probe" in sql:
            return _Result([(self.permission_allowed,)])
        if "costflow:runtime_permission_contract" in sql:
            return _Result([(self.runtime_permission_allowed,) * 22])
        if "costflow:business_api_role_probe:" in sql or sql.strip() in {
            "set local role costflow_business",
            "reset role",
        }:
            return _Result([])
        if "costflow:account_uuids" in sql:
            return _Result([(self.account_uuid,)])
        if "costflow:mfa_identities" in sql:
            return _Result(
                [
                    (
                        "11111111-1111-1111-1111-111111111111",
                        "22222222-2222-2222-2222-222222222222",
                        "totp",
                        self.mfa_status,
                    )
                ]
            )
        raise AssertionError(f"unexpected query: {sql}")


def _environ(manifest: Path) -> dict[str, str]:
    return {
        "COSTFLOW_RESTORE_DSN": "postgresql://restore:private@127.0.0.1:54321/costflow_restore",
        "COSTFLOW_RESTORE_EXPECTED_MANIFEST": str(manifest),
    }


def test_exact_application_restore_contract_passes_without_rendering_sensitive_facts(
    tmp_path: Path,
) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(),
        stdout=output,
    )

    assert result == 0
    evidence = json.loads(output.getvalue())
    assert evidence["evidence_type"] == "costflow.business_restore_verify.v2"
    assert evidence["status"] == "passed"
    assert evidence["target"] == {
        "transport": "loopback",
        "loopback_target_verified": True,
    }
    assert evidence["business_tables"]["actual_count"] == TABLE_COUNT
    assert evidence["business_tables"]["counts_match"] is True
    assert evidence["business_tables"]["content_hashes_match"] is True
    assert evidence["roles"]["costflow_business_login_least_privilege"] is True
    assert evidence["rls"]["verified"] is True
    assert evidence["accounts"]["account_uuid_mfa_verified"] is True
    assert evidence["permissions"]["verified"] is True
    assert evidence["summary"] == {
        "business_table_count": TABLE_COUNT,
        "business_table_manifest_sha256": mod.EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"],
        "migration_last": "042",
        "all_table_data_match": True,
        "costflow_roles_verified": True,
        "costflow_business_login_least_privilege": True,
        "row_security_contract_verified": True,
        "account_uuid_mfa_verified": True,
        "permissions_verified": True,
        "loopback_target_verified": True,
    }
    rendered = output.getvalue()
    assert "private" not in rendered
    assert "11111111-1111-1111-1111-111111111111" not in rendered
    assert TABLE_NAMES[0] not in rendered


def test_changed_business_content_fails_closed(tmp_path: Path) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(changed_table=TABLE_NAMES[17]),
        stdout=output,
    )

    assert result == 5
    evidence = json.loads(output.getvalue())
    assert evidence["status"] == "failed"
    assert evidence["business_tables"]["content_hashes_match"] is False
    assert "business_table_content_mismatch" in evidence["failure_codes"]


def test_costflow_business_login_is_required(tmp_path: Path) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(role_can_login=False),
        stdout=output,
    )

    assert result == 5
    evidence = json.loads(output.getvalue())
    assert evidence["roles"]["costflow_business_login_least_privilege"] is False
    assert "costflow_business_login_least_privilege_required" in evidence["failure_codes"]


@pytest.mark.parametrize(
    "connection_kwargs",
    (
        {"role_is_superuser": True},
        {"role_can_create_role": True},
        {"role_can_create_database": True},
        {"role_can_replicate": True},
        {"role_bypasses_rls": True},
    ),
)
def test_costflow_business_forbidden_capability_fails_closed(
    tmp_path: Path,
    connection_kwargs: dict[str, bool],
) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(**connection_kwargs),
        stdout=output,
    )

    assert result == 5
    evidence = json.loads(output.getvalue())
    assert evidence["roles"]["costflow_business_login_least_privilege"] is False
    assert "costflow_business_login_least_privilege_required" in evidence["failure_codes"]


def test_permission_contract_mismatch_fails_closed(tmp_path: Path) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(permission_allowed=False),
        stdout=output,
    )

    assert result == 0
    evidence = json.loads(output.getvalue())
    assert evidence["permissions"]["verified"] is True
    assert evidence["permissions"]["historical_capture"] == {
        "classification": "INVALID_HISTORICAL_CAPTURE",
        "probe_count": 1,
        "expected_contract_sha256": evidence["permissions"]["historical_capture"][
            "expected_contract_sha256"
        ],
        "actual_contract_sha256": evidence["permissions"]["historical_capture"][
            "actual_contract_sha256"
        ],
        "matched": False,
    }
    assert evidence["permissions"]["runtime_contract"]["business_api_paths"] == {
        "query": True,
        "mutation": True,
        "import": True,
        "session": True,
    }

    output = StringIO()
    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(runtime_permission_allowed=False),
        stdout=output,
    )
    evidence = json.loads(output.getvalue())
    assert result == 5
    assert evidence["permissions"]["verified"] is False
    assert "runtime_permission_contract_mismatch" in evidence["failure_codes"]


def test_account_uuid_mismatch_fails_closed_without_rendering_uuid(tmp_path: Path) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()
    changed_uuid = "33333333-3333-3333-3333-333333333333"

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(account_uuid=changed_uuid),
        stdout=output,
    )

    assert result == 5
    evidence = json.loads(output.getvalue())
    assert evidence["accounts"]["uuid_verified"] is False
    assert "account_uuid_mismatch" in evidence["failure_codes"]
    assert changed_uuid not in output.getvalue()


def test_business_table_inventory_missing_one_and_adding_one_fails_closed(
    tmp_path: Path,
) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(inventory_identity_mismatch=True),
        stdout=output,
    )

    assert result == 5
    evidence = json.loads(output.getvalue())
    assert evidence["business_tables"]["actual_count"] == TABLE_COUNT - 1
    assert evidence["business_tables"]["unexpected_public_count"] == 1
    assert evidence["business_tables"]["identity_match"] is False
    assert "business_table_identity_mismatch" in evidence["failure_codes"]
    assert "unexpected_public_table" in evidence["failure_codes"]
    assert "unexpected_business_table" not in output.getvalue()


def test_unrelated_public_tables_fail_closed_without_expanding_business_scope(
    tmp_path: Path,
) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(
            unrelated_public_tables=("later_application_history",),
        ),
        stdout=output,
    )

    assert result == 5
    evidence = json.loads(output.getvalue())
    assert evidence["business_tables"]["actual_count"] == TABLE_COUNT
    assert evidence["business_tables"]["identity_match"] is True
    assert evidence["business_tables"]["unexpected_public_count"] == 1
    assert "unexpected_public_table" in evidence["failure_codes"]
    assert "later_application_history" not in output.getvalue()


def test_rls_policy_definition_mismatch_fails_closed(tmp_path: Path) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(policy_using="(project_id IS NULL)"),
        stdout=output,
    )

    assert result == 5
    evidence = json.loads(output.getvalue())
    assert evidence["rls"]["verified"] is False
    assert "policy_contract_mismatch" in evidence["failure_codes"]
    assert "project_id" not in output.getvalue()


def test_mfa_identity_mismatch_fails_closed_without_rendering_identity(
    tmp_path: Path,
) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(mfa_status="unverified"),
        stdout=output,
    )

    assert result == 5
    evidence = json.loads(output.getvalue())
    assert evidence["accounts"]["mfa_verified"] is False
    assert "mfa_identity_mismatch" in evidence["failure_codes"]
    assert "unverified" not in output.getvalue()


def test_unexpected_costflow_role_membership_fails_closed(tmp_path: Path) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: _Connection(unexpected_membership=True),
        stdout=output,
    )

    assert result == 5
    evidence = json.loads(output.getvalue())
    assert evidence["roles"]["verified"] is False
    assert "costflow_role_contract_mismatch" in evidence["failure_codes"]
    assert "postgres" not in output.getvalue()


def test_missing_expected_manifest_fails_before_connecting() -> None:
    output = StringIO()

    result = mod.main(
        environ={"COSTFLOW_RESTORE_DSN": "postgresql://restore@127.0.0.1:54321/costflow_restore"},
        connector=lambda _dsn: (_ for _ in ()).throw(AssertionError("must not connect")),
        stdout=output,
    )

    assert result == 2
    assert json.loads(output.getvalue())["error_code"] == "expected_manifest_missing"


def test_non_loopback_dsn_fails_before_connecting(tmp_path: Path) -> None:
    manifest = _write_manifest(tmp_path)
    output = StringIO()

    result = mod.main(
        environ={
            "COSTFLOW_RESTORE_DSN": "postgresql://restore:private@prod.example:5432/costflow",
            "COSTFLOW_RESTORE_EXPECTED_MANIFEST": str(manifest),
        },
        connector=lambda _dsn: (_ for _ in ()).throw(AssertionError("must not connect")),
        stdout=output,
    )

    assert result == 2
    evidence = json.loads(output.getvalue())
    assert evidence["error_code"] == "restore_target_not_loopback"
    assert "prod.example" not in output.getvalue()


def test_manifest_without_exact_dynamic_table_set_fails_before_connecting(
    tmp_path: Path,
) -> None:
    payload = _manifest_payload()
    payload["business_tables"].pop()
    manifest = _write_manifest(tmp_path, payload)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: (_ for _ in ()).throw(AssertionError("must not connect")),
        stdout=output,
    )

    assert result == 2
    assert json.loads(output.getvalue())["error_code"] == "expected_manifest_invalid"


def test_manifest_with_drifted_migration_table_hash_fails_before_connecting(
    tmp_path: Path,
) -> None:
    payload = _manifest_payload()
    payload["business_table_manifest"]["sha256"] = "f" * 64
    manifest = _write_manifest(tmp_path, payload)
    output = StringIO()

    result = mod.main(
        environ=_environ(manifest),
        connector=lambda _dsn: (_ for _ in ()).throw(AssertionError("must not connect")),
        stdout=output,
    )

    assert result == 2
    assert json.loads(output.getvalue())["error_code"] == "expected_manifest_invalid"


@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_expected_schema_keeps_all_business_invariants(tmp_path, monkeypatch, release_version):
    tables, contract = mod.restore_contract(release_version)
    assert contract["migration_last"] == "086"
    assert "business_retired_worker_master" in tables
    assert "cloud_worker_master" not in tables
    monkeypatch.setitem(globals(), "TABLE_NAMES", tables)
    manifest = _write_manifest(tmp_path, _manifest_payload(release_version))
    env = {**_environ(manifest), "COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION": release_version}
    env["COSTFLOW_RESTORE_DSN"] = "postgresql://restore:unit@127.0.0.1:54321/costflow_staging_current01"
    output = StringIO()
    assert mod.main(environ=env, connector=lambda _: _Connection(), stdout=output) == 0
    result = json.loads(output.getvalue())
    assert result["expected_manifest"]["migration_last"] == "086"
    assert result["summary"]["business_table_count"] == 119
    for key in ("all_table_data_match", "row_security_contract_verified", "permissions_verified",
                "account_uuid_mfa_verified", "costflow_business_login_least_privilege"):
        assert result["summary"][key] is True
    output = StringIO()
    assert mod.main(environ=env, connector=lambda _: _Connection(runtime_permission_allowed=False), stdout=output) != 0


@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_release_rejects_historical_schema_before_connection(tmp_path, release_version):
    manifest = _write_manifest(tmp_path)
    env = {**_environ(manifest), "COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION": release_version}
    env["COSTFLOW_RESTORE_DSN"] = "postgresql://restore:unit@127.0.0.1:54321/costflow_staging_current01"
    assert mod.main(environ=env, connector=lambda _: (_ for _ in ()).throw(
        AssertionError("must not connect")), stdout=StringIO()) == 2
