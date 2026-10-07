#!/usr/bin/env python3
"""Verify a disposable CostFlow business restore against frozen safe facts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from phase9_capture_business_restore_expected import (  # noqa: E402
    CURRENT_RESTORE_VERSIONS,
    CaptureInputError,
    restore_contract,
)
from phase9_capture_business_restore_expected import (  # noqa: E402
    EXPECTED_BUSINESS_TABLE_MANIFEST as EXPECTED_BUSINESS_TABLE_MANIFEST,
)
from phase9_capture_business_restore_expected import (  # noqa: E402
    EXPECTED_BUSINESS_TABLES as EXPECTED_BUSINESS_TABLES,
)

EXPECTED_MANIFEST_TYPE = "costflow.business_restore_expected.v1"
EVIDENCE_TYPE = "costflow.business_restore_verify.v2"
MAX_MANIFEST_BYTES = 4 * 1024 * 1024

_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_IDENTIFIER_RE = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
RESTORE_INFRASTRUCTURE_TABLE_ALLOWLIST = ("phase9_shadow_migrations",)
RESTORE_FORBIDDEN_PUBLIC_TABLES = ("external_cost_snapshots",)
_ROLE_FIELDS = (
    "name",
    "can_login",
    "is_superuser",
    "inherits",
    "can_create_role",
    "can_create_database",
    "can_replicate",
    "bypasses_rls",
)
_ROLE_BOOL_FIELDS = _ROLE_FIELDS[1:]
_PERMISSION_PRIVILEGES = {
    "database": {"CONNECT", "CREATE", "TEMP", "TEMPORARY"},
    "function": {"EXECUTE"},
    "schema": {"CREATE", "USAGE"},
    "sequence": {"SELECT", "UPDATE", "USAGE"},
    "table": {
        "DELETE",
        "INSERT",
        "REFERENCES",
        "SELECT",
        "TRIGGER",
        "TRUNCATE",
        "UPDATE",
    },
}
_PRIVILEGE_FUNCTIONS = {
    "database": "has_database_privilege",
    "function": "has_function_privilege",
    "schema": "has_schema_privilege",
    "sequence": "has_sequence_privilege",
    "table": "has_table_privilege",
}


class ExpectedManifestError(ValueError):
    """Raised when frozen expected facts are absent or structurally unsafe."""


def _default_connector(dsn: str):
    import psycopg

    return psycopg.connect(dsn)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _contract_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _canonical_row(value: Any) -> str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            pass
    return _canonical_json(value)


def _rows_sha256(values: Sequence[Any]) -> str:
    lines = sorted(_canonical_row(value) for value in values)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _write_error(output: TextIO, error_code: str) -> int:
    output.write(
        json.dumps(
            {
                "schema_version": 2,
                "evidence_type": EVIDENCE_TYPE,
                "status": "failed",
                "error_code": error_code,
            },
            separators=(",", ":"),
        )
        + "\n"
    )
    return 2


def _require_identifier(value: Any) -> str:
    text = str(value or "")
    if _IDENTIFIER_RE.fullmatch(text) is None:
        raise ExpectedManifestError("identifier_invalid")
    return text


def _require_sha256(value: Any) -> str:
    text = str(value or "").lower()
    if _HEX64_RE.fullmatch(text) is None:
        raise ExpectedManifestError("sha256_invalid")
    return text


def _require_nonnegative_int(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ExpectedManifestError("integer_invalid")
    return value


def _require_bool(value: Any) -> bool:
    if type(value) is not bool:
        raise ExpectedManifestError("boolean_invalid")
    return value


def _exact_keys(value: Mapping[str, Any], expected: set[str]) -> None:
    if set(value) != expected:
        raise ExpectedManifestError("fields_invalid")


def _normalize_business_table_manifest(raw: Any, release_version: str = "2.2.2") -> dict[str, Any]:
    try:
        _, expected_manifest = restore_contract(release_version)
    except CaptureInputError as exc:
        raise ExpectedManifestError("business_table_manifest_invalid") from exc
    if not isinstance(raw, Mapping):
        raise ExpectedManifestError("business_table_manifest_invalid")
    expected_keys = {
        "migration_last",
        "migration_catalog_sha256",
        "business_table_count",
        "table_names_sha256",
        "sha256",
    }
    _exact_keys(raw, expected_keys)
    contract = {
        "migration_last": str(raw.get("migration_last") or ""),
        "migration_catalog_sha256": _require_sha256(raw.get("migration_catalog_sha256")),
        "business_table_count": _require_nonnegative_int(raw.get("business_table_count")),
        "table_names_sha256": _require_sha256(raw.get("table_names_sha256")),
    }
    normalized = {
        **contract,
        "sha256": _require_sha256(raw.get("sha256")),
    }
    if normalized != expected_manifest or normalized["sha256"] != _contract_sha256(
        contract
    ):
        raise ExpectedManifestError("business_table_manifest_invalid")
    return normalized


def _normalize_business_tables(
    raw: Any,
    *,
    table_manifest: Mapping[str, Any],
    release_version: str = "2.2.2",
) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) != table_manifest["business_table_count"]:
        raise ExpectedManifestError("business_tables_invalid")
    normalized = []
    names: set[str] = set()
    required = {
        "name",
        "row_count",
        "content_sha256",
        "rls_enabled",
        "rls_forced",
    }
    for item in raw:
        if not isinstance(item, Mapping):
            raise ExpectedManifestError("business_table_invalid")
        _exact_keys(item, required)
        name = _require_identifier(item.get("name"))
        if name in names:
            raise ExpectedManifestError("business_table_duplicate")
        names.add(name)
        normalized.append(
            {
                "name": name,
                "row_count": _require_nonnegative_int(item.get("row_count")),
                "content_sha256": _require_sha256(item.get("content_sha256")),
                "rls_enabled": _require_bool(item.get("rls_enabled")),
                "rls_forced": _require_bool(item.get("rls_forced")),
            }
        )
    normalized.sort(key=lambda item: item["name"])
    names = [item["name"] for item in normalized]
    if (
        tuple(names) != restore_contract(release_version)[0]
        or _contract_sha256(names) != table_manifest["table_names_sha256"]
    ):
        raise ExpectedManifestError("business_table_manifest_invalid")
    return normalized


def _normalize_roles(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise ExpectedManifestError("roles_invalid")
    normalized = []
    names: set[str] = set()
    expected_keys = set(_ROLE_FIELDS)
    for item in raw:
        if not isinstance(item, Mapping):
            raise ExpectedManifestError("role_invalid")
        _exact_keys(item, expected_keys)
        name = _require_identifier(item.get("name"))
        if name in names:
            raise ExpectedManifestError("role_duplicate")
        names.add(name)
        role = {"name": name}
        role.update({field: _require_bool(item.get(field)) for field in _ROLE_BOOL_FIELDS})
        normalized.append(role)
    costflow_role = next(
        (item for item in normalized if item["name"] == "costflow_business"),
        None,
    )
    if costflow_role is None or costflow_role["can_login"] is not True:
        raise ExpectedManifestError("costflow_business_login_required")
    forbidden_fields = (
        "is_superuser",
        "can_create_role",
        "can_create_database",
        "can_replicate",
        "bypasses_rls",
    )
    if any(costflow_role[field] for field in forbidden_fields):
        raise ExpectedManifestError("costflow_business_least_privilege_required")
    return sorted(normalized, key=lambda item: item["name"])


def _normalize_memberships(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ExpectedManifestError("role_memberships_invalid")
    normalized = []
    identities: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise ExpectedManifestError("role_membership_invalid")
        _exact_keys(item, {"role", "member", "admin_option"})
        role = _require_identifier(item.get("role"))
        member = _require_identifier(item.get("member"))
        identity = (role, member)
        if identity in identities:
            raise ExpectedManifestError("role_membership_duplicate")
        identities.add(identity)
        normalized.append(
            {
                "role": role,
                "member": member,
                "admin_option": _require_bool(item.get("admin_option")),
            }
        )
    return sorted(normalized, key=lambda item: (item["role"], item["member"]))


def _normalize_policies(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ExpectedManifestError("policies_invalid")
    _exact_keys(raw, {"count", "contract_sha256"})
    return {
        "count": _require_nonnegative_int(raw.get("count")),
        "contract_sha256": _require_sha256(raw.get("contract_sha256")),
    }


def _permission_identity(item: Mapping[str, Any]) -> str:
    object_type = str(item["object_type"])
    schema = str(item.get("schema") or "")
    object_name = str(item["object"])
    if object_type in {"table", "sequence", "function"}:
        return f"{schema}.{object_name}"
    return object_name


def _normalize_permission_probes(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise ExpectedManifestError("permission_probes_invalid")
    normalized = []
    identities: set[tuple[str, str, str, str]] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise ExpectedManifestError("permission_probe_invalid")
        if set(item) not in (
            {"role", "object_type", "object", "privilege", "allowed"},
            {"role", "object_type", "schema", "object", "privilege", "allowed"},
        ):
            raise ExpectedManifestError("permission_probe_fields_invalid")
        role = _require_identifier(item.get("role"))
        object_type = str(item.get("object_type") or "")
        if object_type not in _PERMISSION_PRIVILEGES:
            raise ExpectedManifestError("permission_object_type_invalid")
        schema = item.get("schema")
        if object_type in {"table", "sequence", "function"}:
            schema = _require_identifier(schema)
        elif schema is not None:
            raise ExpectedManifestError("permission_schema_invalid")
        object_name = str(item.get("object") or "")
        if object_type == "function":
            if (
                len(object_name) > 512
                or re.fullmatch(r"[a-z_][a-z0-9_]*(\([^;]*\))?", object_name) is None
            ):
                raise ExpectedManifestError("permission_function_invalid")
        else:
            object_name = _require_identifier(object_name)
        privilege = str(item.get("privilege") or "").upper()
        if privilege not in _PERMISSION_PRIVILEGES[object_type]:
            raise ExpectedManifestError("permission_privilege_invalid")
        normalized_item = {
            "role": role,
            "object_type": object_type,
            "object": object_name,
            "privilege": privilege,
            "allowed": _require_bool(item.get("allowed")),
        }
        if schema is not None:
            normalized_item["schema"] = schema
        identity = (role, object_type, _permission_identity(normalized_item), privilege)
        if identity in identities:
            raise ExpectedManifestError("permission_probe_duplicate")
        identities.add(identity)
        normalized.append(normalized_item)
    return sorted(
        normalized,
        key=lambda item: (
            item["role"],
            item["object_type"],
            _permission_identity(item),
            item["privilege"],
        ),
    )


def _normalize_accounts(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ExpectedManifestError("accounts_invalid")
    _exact_keys(raw, {"uuid_count", "uuid_sha256", "mfa_count", "mfa_sha256"})
    return {
        "uuid_count": _require_nonnegative_int(raw.get("uuid_count")),
        "uuid_sha256": _require_sha256(raw.get("uuid_sha256")),
        "mfa_count": _require_nonnegative_int(raw.get("mfa_count")),
        "mfa_sha256": _require_sha256(raw.get("mfa_sha256")),
    }


def _load_expected_manifest(path_text: str, release_version: str = "2.2.2") -> tuple[dict[str, Any], str]:
    if not path_text.strip():
        raise ExpectedManifestError("expected_manifest_missing")
    try:
        path = Path(path_text).expanduser().resolve(strict=True)
        if not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ExpectedManifestError("expected_manifest_invalid")
        raw = path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except ExpectedManifestError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ExpectedManifestError("expected_manifest_invalid") from exc
    if not isinstance(payload, Mapping):
        raise ExpectedManifestError("expected_manifest_invalid")
    _exact_keys(
        payload,
        {
            "schema_version",
            "evidence_type",
            "business_table_manifest",
            "business_tables",
            "roles",
            "role_memberships",
            "policies",
            "permission_probes",
            "accounts",
        },
    )
    if payload.get("schema_version") != 1 or payload.get("evidence_type") != EXPECTED_MANIFEST_TYPE:
        raise ExpectedManifestError("expected_manifest_invalid")
    table_manifest = _normalize_business_table_manifest(payload.get("business_table_manifest"), release_version)
    normalized = {
        "business_table_manifest": table_manifest,
        "business_tables": _normalize_business_tables(
            payload.get("business_tables"),
            table_manifest=table_manifest,
            release_version=release_version,
        ),
        "roles": _normalize_roles(payload.get("roles")),
        "role_memberships": _normalize_memberships(payload.get("role_memberships")),
        "policies": _normalize_policies(payload.get("policies")),
        "permission_probes": _normalize_permission_probes(payload.get("permission_probes")),
        "accounts": _normalize_accounts(payload.get("accounts")),
    }
    return normalized, hashlib.sha256(raw).hexdigest()


def _is_loopback_dsn(dsn: str) -> bool:
    try:
        parsed = urlsplit(dsn)
        return (
            parsed.scheme in {"postgres", "postgresql"}
            and parsed.hostname is not None
            and parsed.hostname.lower() in _LOOPBACK_HOSTS
            and parsed.port is not None
            and bool(parsed.path.strip("/"))
        )
    except ValueError:
        return False


def _query_rows(
    connection: Any, sql: str, params: Sequence[Any] | None = None
) -> list[tuple[Any, ...]]:
    result = (
        connection.execute(sql, tuple(params)) if params is not None else connection.execute(sql)
    )
    return list(result)


def _table_facts(
    connection: Any, expected: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    expected_names = [str(item["name"]) for item in expected]
    inventory_rows = _query_rows(
        connection,
        """
        select c.relname
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where c.relkind in ('r', 'p')
           and n.nspname = 'public'
         order by c.relname
        /* costflow:table_inventory */
        """,
    )
    actual_public_names = sorted(str(row[0]) for row in inventory_rows)
    expected_set = set(expected_names)
    actual_names = [name for name in actual_public_names if name in expected_set]
    allowed_infrastructure = set(RESTORE_INFRASTRUCTURE_TABLE_ALLOWLIST)
    unexpected_names = sorted(set(actual_public_names) - expected_set - allowed_infrastructure)
    forbidden_present = sorted(
        set(actual_public_names).intersection(RESTORE_FORBIDDEN_PUBLIC_TABLES)
    )
    actual_facts = []
    if actual_names == expected_names:
        for name in expected_names:
            rows = _query_rows(
                connection,
                f'''SELECT to_jsonb(t)::text
                      FROM "public"."{name}" AS t
                    /* costflow:table_rows */''',
            )
            values = [row[0] for row in rows]
            actual_facts.append(
                {
                    "name": name,
                    "row_count": len(values),
                    "content_sha256": _rows_sha256(values),
                }
            )
    expected_facts = [
        {
            "name": item["name"],
            "row_count": item["row_count"],
            "content_sha256": item["content_sha256"],
        }
        for item in expected
    ]
    identity_match = actual_names == expected_names
    counts_match = (
        identity_match
        and len(actual_facts) == len(expected_facts)
        and all(
            actual["row_count"] == frozen["row_count"]
            for actual, frozen in zip(actual_facts, expected_facts, strict=True)
        )
    )
    content_match = (
        identity_match
        and len(actual_facts) == len(expected_facts)
        and all(
            actual["content_sha256"] == frozen["content_sha256"]
            for actual, frozen in zip(actual_facts, expected_facts, strict=True)
        )
    )
    failures = []
    expected_count = len(expected_names)
    if len(actual_names) != expected_count:
        failures.append("business_table_count_mismatch")
    if not identity_match:
        failures.append("business_table_identity_mismatch")
    if not counts_match:
        failures.append("business_table_row_count_mismatch")
    if not content_match:
        failures.append("business_table_content_mismatch")
    if unexpected_names:
        failures.append("unexpected_public_table")
    if forbidden_present:
        failures.append("forbidden_public_table_present")
    return (
        {
            "expected_count": expected_count,
            "actual_count": len(actual_names),
            "actual_public_count": len(actual_public_names),
            "expected_identity_sha256": _contract_sha256(expected_names),
            "actual_identity_sha256": _contract_sha256(actual_names),
            "unexpected_public_count": len(unexpected_names),
            "unexpected_public_sha256": _contract_sha256(unexpected_names),
            "forbidden_public_count": len(forbidden_present),
            "forbidden_public_sha256": _contract_sha256(forbidden_present),
            "infrastructure_allowlist_sha256": _contract_sha256(
                list(RESTORE_INFRASTRUCTURE_TABLE_ALLOWLIST)
            ),
            "expected_aggregate_sha256": _contract_sha256(expected_facts),
            "actual_aggregate_sha256": _contract_sha256(actual_facts),
            "identity_match": identity_match,
            "counts_match": counts_match,
            "content_hashes_match": content_match,
        },
        failures,
    )


def _role_facts(
    connection: Any,
    expected_roles: list[dict[str, Any]],
    expected_memberships: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    relevant_names = sorted(
        {
            *(item["name"] for item in expected_roles),
            *(item["role"] for item in expected_memberships),
            *(item["member"] for item in expected_memberships),
        }
    )
    rows = _query_rows(
        connection,
        """
        select rolname, rolcanlogin, rolsuper, rolinherit, rolcreaterole,
               rolcreatedb, rolreplication, rolbypassrls
          from pg_roles
         where rolname = any(%s)
         order by rolname
        /* costflow:roles */
        """,
        [relevant_names],
    )
    actual_roles = []
    for row in rows:
        actual_roles.append(
            {
                "name": str(row[0]),
                **{field: bool(row[index]) for index, field in enumerate(_ROLE_BOOL_FIELDS, 1)},
            }
        )
    actual_roles.sort(key=lambda item: item["name"])
    membership_rows = _query_rows(
        connection,
        """
        select parent.rolname, child.rolname, membership.admin_option
          from pg_auth_members membership
          join pg_roles parent on parent.oid = membership.roleid
          join pg_roles child on child.oid = membership.member
         where parent.rolname = any(%s) or child.rolname = any(%s)
         order by parent.rolname, child.rolname
        /* costflow:role_memberships */
        """,
        [relevant_names, relevant_names],
    )
    actual_memberships = [
        {"role": str(row[0]), "member": str(row[1]), "admin_option": bool(row[2])}
        for row in membership_rows
    ]
    expected_contract = {"roles": expected_roles, "memberships": expected_memberships}
    actual_contract = {"roles": actual_roles, "memberships": actual_memberships}
    roles_verified = actual_contract == expected_contract
    costflow_role = next(
        (item for item in actual_roles if item["name"] == "costflow_business"),
        None,
    )
    login_least_privilege = (
        costflow_role is not None
        and costflow_role["can_login"] is True
        and costflow_role["is_superuser"] is False
        and costflow_role["can_create_role"] is False
        and costflow_role["can_create_database"] is False
        and costflow_role["can_replicate"] is False
        and costflow_role["bypasses_rls"] is False
    )
    failures = []
    if not roles_verified:
        failures.append("costflow_role_contract_mismatch")
    if not login_least_privilege:
        failures.append("costflow_business_login_least_privilege_required")
    return (
        {
            "expected_count": len(expected_roles),
            "actual_count": len(actual_roles),
            "expected_contract_sha256": _contract_sha256(expected_contract),
            "actual_contract_sha256": _contract_sha256(actual_contract),
            "verified": roles_verified,
            "costflow_business_login_least_privilege": login_least_privilege,
        },
        failures,
    )


def _policy_roles(value: Any) -> list[str]:
    if isinstance(value, list):
        return sorted(str(item) for item in value)
    text = str(value or "")
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1]
        return sorted(part.strip('"') for part in inner.split(",") if part)
    return [text] if text else []


def _rls_facts(
    connection: Any,
    expected_tables: list[dict[str, Any]],
    expected_policies: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    names = [item["name"] for item in expected_tables]
    row_security_rows = _query_rows(
        connection,
        """
        select c.relname, c.relrowsecurity, c.relforcerowsecurity
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where n.nspname = 'public' and c.relname = any(%s)
         order by c.relname
        /* costflow:row_security */
        """,
        [names],
    )
    actual_row_security = [
        {
            "name": str(row[0]),
            "rls_enabled": bool(row[1]),
            "rls_forced": bool(row[2]),
        }
        for row in row_security_rows
    ]
    expected_row_security = [
        {
            "name": item["name"],
            "rls_enabled": item["rls_enabled"],
            "rls_forced": item["rls_forced"],
        }
        for item in expected_tables
    ]
    policy_rows = _query_rows(
        connection,
        """
        select schemaname, tablename, policyname, permissive, roles,
               cmd, qual, with_check
          from pg_policies
         where schemaname = 'public' and tablename = any(%s)
         order by tablename, policyname
        /* costflow:policies */
        """,
        [names],
    )
    policies = [
        {
            "schema": str(row[0]),
            "table": str(row[1]),
            "name": str(row[2]),
            "permissive": str(row[3]),
            "roles": _policy_roles(row[4]),
            "command": str(row[5]),
            "using": None if row[6] is None else str(row[6]),
            "check": None if row[7] is None else str(row[7]),
        }
        for row in policy_rows
    ]
    actual_policy_sha = _contract_sha256(policies)
    row_security_verified = actual_row_security == expected_row_security
    policy_verified = (
        len(policies) == expected_policies["count"]
        and actual_policy_sha == expected_policies["contract_sha256"]
    )
    failures = []
    if not row_security_verified:
        failures.append("row_security_contract_mismatch")
    if not policy_verified:
        failures.append("policy_contract_mismatch")
    return (
        {
            "expected_table_contract_sha256": _contract_sha256(expected_row_security),
            "actual_table_contract_sha256": _contract_sha256(actual_row_security),
            "expected_policy_count": expected_policies["count"],
            "actual_policy_count": len(policies),
            "expected_policy_contract_sha256": expected_policies["contract_sha256"],
            "actual_policy_contract_sha256": actual_policy_sha,
            "verified": row_security_verified and policy_verified,
        },
        failures,
    )


def _permission_facts(
    connection: Any,
    expected: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    actual = []
    for probe in expected:
        function = _PRIVILEGE_FUNCTIONS[probe["object_type"]]
        row = connection.execute(
            f"select {function}(%s, %s, %s) /* costflow:permission_probe */",
            (
                probe["role"],
                _permission_identity(probe),
                probe["privilege"],
            ),
        ).fetchone()
        actual_probe = dict(probe)
        actual_probe["allowed"] = bool(row[0]) if row is not None else None
        actual.append(actual_probe)
    historical_verified = actual == expected
    contract_row = connection.execute(
        """
        select
          has_database_privilege('costflow_business', current_database(), 'CONNECT'),
          not has_database_privilege('costflow_business', current_database(), 'CREATE'),
          has_schema_privilege('costflow_business', 'public', 'USAGE'),
          not has_schema_privilege('costflow_business', 'public', 'CREATE'),
          has_table_privilege('costflow_business', 'public.source_transactions', 'SELECT'),
          has_table_privilege('costflow_business', 'public.cloud_project_master', 'SELECT'),
          has_table_privilege('costflow_business', 'public.cloud_project_master', 'INSERT'),
          has_table_privilege('costflow_business', 'public.cloud_project_master', 'UPDATE'),
          not has_table_privilege('costflow_business', 'public.cloud_project_master', 'DELETE'),
          has_table_privilege('costflow_business', 'public.business_revisions', 'SELECT'),
          has_table_privilege('costflow_business', 'public.business_revisions', 'INSERT'),
          has_table_privilege('costflow_business', 'public.business_revisions', 'UPDATE'),
          has_table_privilege('costflow_business', 'public.business_mutations', 'SELECT'),
          has_table_privilege('costflow_business', 'public.business_mutations', 'INSERT'),
          has_table_privilege('costflow_business', 'public.business_mutations', 'UPDATE'),
          not has_table_privilege('costflow_business', 'public.business_mutations', 'DELETE'),
          has_table_privilege('costflow_business', 'public.business_compute_jobs', 'SELECT'),
          has_table_privilege('costflow_business', 'public.business_compute_jobs', 'INSERT'),
          has_table_privilege('costflow_business', 'public.business_compute_jobs', 'UPDATE'),
          has_column_privilege('costflow_business', 'public.cloud_sessions', 'session_id', 'SELECT'),
          has_column_privilege('costflow_business', 'public.cloud_sessions', 'revoked_at', 'UPDATE'),
          not has_table_privilege('costflow_business', 'public.cloud_sessions', 'DELETE')
        /* costflow:runtime_permission_contract */
        """
    ).fetchone()
    runtime_contract = [bool(value) for value in contract_row] if contract_row else []
    runtime_contract_verified = len(runtime_contract) == 22 and all(runtime_contract)
    business_api_paths = {
        "query": False,
        "mutation": False,
        "import": False,
        "session": False,
    }
    if runtime_contract_verified:
        connection.execute("set local role costflow_business")
        connection.execute(
            "select project_id from cloud_project_master where false "
            "/* costflow:business_api_role_probe:query */"
        )
        business_api_paths["query"] = True
        connection.execute(
            "update cloud_project_master set project_name=project_name where false "
            "/* costflow:business_api_role_probe:mutation */"
        )
        business_api_paths["mutation"] = True
        connection.execute(
            "update business_revisions set revision=revision where false "
            "/* costflow:business_api_role_probe:import */"
        )
        business_api_paths["import"] = True
        connection.execute(
            "update cloud_sessions set revoked_at=revoked_at where false "
            "/* costflow:business_api_role_probe:session */"
        )
        business_api_paths["session"] = True
        connection.execute("reset role")
    verified = runtime_contract_verified and all(business_api_paths.values())
    return (
        {
            "historical_capture": {
                "classification": "INVALID_HISTORICAL_CAPTURE",
                "probe_count": len(expected),
                "expected_contract_sha256": _contract_sha256(expected),
                "actual_contract_sha256": _contract_sha256(actual),
                "matched": historical_verified,
            },
            "runtime_contract": {
                "source_migrations": [
                    "030_business_runtime_write_contract.sql",
                    "032_runtime_role_acl_closure.sql",
                ],
                "check_count": len(runtime_contract),
                "verified": runtime_contract_verified,
                "business_api_paths": business_api_paths,
                "ddl_create_denied": bool(runtime_contract[1]) if runtime_contract else False,
                "schema_create_denied": bool(runtime_contract[3]) if runtime_contract else False,
                "unauthorized_direct_delete_denied": (
                    bool(runtime_contract[8] and runtime_contract[15] and runtime_contract[21])
                    if runtime_contract
                    else False
                ),
            },
            "verified": verified,
        },
        [] if verified else ["runtime_permission_contract_mismatch"],
    )


def _account_facts(
    connection: Any,
    expected: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    uuid_rows = _query_rows(
        connection,
        """
        select id::text from auth.users order by id::text
        /* costflow:account_uuids */
        """,
    )
    uuid_values = [row[0] for row in uuid_rows]
    mfa_rows = _query_rows(
        connection,
        """
        select user_id::text, id::text, factor_type::text, status::text
          from auth.mfa_factors
         order by user_id::text, id::text, factor_type::text, status::text
        /* costflow:mfa_identities */
        """,
    )
    mfa_values = [list(row) for row in mfa_rows]
    uuid_sha = _rows_sha256(uuid_values)
    mfa_sha = _rows_sha256(mfa_values)
    uuid_verified = (
        len(uuid_values) == expected["uuid_count"] and uuid_sha == expected["uuid_sha256"]
    )
    mfa_verified = len(mfa_values) == expected["mfa_count"] and mfa_sha == expected["mfa_sha256"]
    failures = []
    if not uuid_verified:
        failures.append("account_uuid_mismatch")
    if not mfa_verified:
        failures.append("mfa_identity_mismatch")
    return (
        {
            "expected_uuid_count": expected["uuid_count"],
            "actual_uuid_count": len(uuid_values),
            "expected_uuid_sha256": expected["uuid_sha256"],
            "actual_uuid_sha256": uuid_sha,
            "uuid_verified": uuid_verified,
            "expected_mfa_count": expected["mfa_count"],
            "actual_mfa_count": len(mfa_values),
            "expected_mfa_sha256": expected["mfa_sha256"],
            "actual_mfa_sha256": mfa_sha,
            "mfa_verified": mfa_verified,
            "account_uuid_mfa_verified": uuid_verified and mfa_verified,
        },
        failures,
    )


def _verify(connection: Any, expected: dict[str, Any], manifest_sha256: str) -> dict[str, Any]:
    tables, table_failures = _table_facts(connection, expected["business_tables"])
    roles, role_failures = _role_facts(
        connection,
        expected["roles"],
        expected["role_memberships"],
    )
    rls, rls_failures = _rls_facts(
        connection,
        expected["business_tables"],
        expected["policies"],
    )
    permissions, permission_failures = _permission_facts(
        connection,
        expected["permission_probes"],
    )
    accounts, account_failures = _account_facts(connection, expected["accounts"])
    failures = sorted(
        {
            *table_failures,
            *role_failures,
            *rls_failures,
            *permission_failures,
            *account_failures,
        }
    )
    summary = {
        "business_table_count": tables["actual_count"],
        "business_table_manifest_sha256": expected["business_table_manifest"]["sha256"],
        "migration_last": expected["business_table_manifest"]["migration_last"],
        "all_table_data_match": (
            tables["identity_match"] and tables["counts_match"] and tables["content_hashes_match"]
        ),
        "costflow_roles_verified": roles["verified"],
        "costflow_business_login_least_privilege": roles["costflow_business_login_least_privilege"],
        "row_security_contract_verified": rls["verified"],
        "account_uuid_mfa_verified": accounts["account_uuid_mfa_verified"],
        "permissions_verified": permissions["verified"],
        "loopback_target_verified": True,
    }
    return {
        "schema_version": 2,
        "evidence_type": EVIDENCE_TYPE,
        "status": "passed" if not failures else "failed",
        "target": {"transport": "loopback", "loopback_target_verified": True},
        "expected_manifest": {
            "evidence_type": EXPECTED_MANIFEST_TYPE,
            "sha256": manifest_sha256,
            "business_table_count": expected["business_table_manifest"]["business_table_count"],
            "business_table_manifest_sha256": expected["business_table_manifest"]["sha256"],
            "migration_last": expected["business_table_manifest"]["migration_last"],
        },
        "business_tables": tables,
        "roles": roles,
        "rls": rls,
        "accounts": accounts,
        "permissions": permissions,
        "failure_codes": failures,
        "summary": summary,
    }


def main(
    *,
    environ: Mapping[str, str] | None = None,
    connector: Callable[[str], Any] | None = None,
    stdout: TextIO | None = None,
) -> int:
    environment = os.environ if environ is None else environ
    output = sys.stdout if stdout is None else stdout
    dsn = str(environment.get("COSTFLOW_RESTORE_DSN") or "").strip()
    if not dsn:
        return _write_error(output, "restore_dsn_missing")
    if not _is_loopback_dsn(dsn):
        return _write_error(output, "restore_target_not_loopback")
    release_version = str(environment.get("COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION") or "2.2.2")
    if release_version in CURRENT_RESTORE_VERSIONS:
        if not re.fullmatch(r"/costflow_staging_[a-z0-9_]{8,40}", unquote(urlsplit(dsn).path)):
            return _write_error(output, "current_restore_requires_isolated_staging_database")
        if (urlsplit(dsn).query or urlsplit(dsn).fragment
                or any(environment.get(name) for name in ("PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGOPTIONS"))):
            return _write_error(output, "current_restore_alternate_routing_forbidden")
    try:
        expected, manifest_sha256 = _load_expected_manifest(
            str(environment.get("COSTFLOW_RESTORE_EXPECTED_MANIFEST") or ""),
            release_version,
        )
    except (ExpectedManifestError, CaptureInputError) as exc:
        error_code = (
            str(exc) if str(exc) == "expected_manifest_missing" else "expected_manifest_invalid"
        )
        return _write_error(output, error_code)
    try:
        connection = (connector or _default_connector)(dsn)
        with connection:
            evidence = _verify(connection, expected, manifest_sha256)
    except Exception:
        output.write(
            json.dumps(
                {
                    "schema_version": 2,
                    "evidence_type": EVIDENCE_TYPE,
                    "status": "failed",
                    "error_code": "restore_query_failed",
                },
                separators=(",", ":"),
            )
            + "\n"
        )
        return 3
    output.write(json.dumps(evidence, ensure_ascii=False, separators=(",", ":")) + "\n")
    return 0 if evidence["status"] == "passed" else 5


if __name__ == "__main__":
    raise SystemExit(main())
