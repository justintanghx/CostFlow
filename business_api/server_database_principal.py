"""Internal PostgreSQL identity for an explicitly authorized SFH registration.

This is not a web user or a bearer-token substitute. Only the existing restricted
database login can authenticate it, on the transaction that will do the work.
HTTP handlers continue to require their ordinary authenticated UserContext.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

_DATABASE_ROLE = "costflow_business"
_ISSUED = object()
_PRIVILEGES = {
    "cloud_contract_ledger": ("SELECT", "INSERT", "UPDATE"),
    "cloud_contract_ledger_lines": ("SELECT", "INSERT"),
    "cloud_contract_row_overrides": ("SELECT",),
    "cloud_project_master": ("SELECT", "UPDATE"),
    "cloud_vendor_master": ("SELECT", "UPDATE"),
    "cloud_cost_code_dict": ("SELECT", "UPDATE"),
    "business_api_entity_bindings": ("SELECT",),
    "business_revisions": ("SELECT", "INSERT", "UPDATE"),
    "business_dependency_revisions": ("SELECT", "INSERT", "UPDATE"),
    "business_mutations": ("SELECT", "INSERT", "UPDATE"),
    "business_compute_jobs": ("SELECT", "INSERT"),
    "business_change_events": ("SELECT", "INSERT"),
}
_RLS_REQUIRED = {
    "cloud_contract_ledger", "cloud_contract_ledger_lines",
    "cloud_contract_row_overrides", "business_api_entity_bindings", "business_change_events",
}


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _require(condition, code):
    if not condition:
        raise ValueError("server_database_principal_" + code)


def _manifest_scope(rows):
    # Reuse the strict source-bound parser, including its optional operator holds.
    from .reviewed_contract_import import (
        REGISTRATION_ROW_KEYS,
        SCHEMA_V2,
        parse_reviewed_contract_manifest,
    )

    _require(bool(rows) and all(row.get("reviewed_import_schema") == SCHEMA_V2 for row in rows), "v2_required")
    reparsed = parse_reviewed_contract_manifest({
        "schema": SCHEMA_V2, "source_snapshot_sha256": rows[0]["source_snapshot_sha256"],
        "rows": [{**{key: row[key] for key in REGISTRATION_ROW_KEYS},
                  "review_target_ids": row["review_target_ids"],
                  "review_source_reason": row["review_source_reason"],
                  **({"reviewed_source_alias_records": row["reviewed_source_alias_records"]}
                     if row.get("reviewed_source_alias_records") else {}),
                  **({"reviewed_independent_scope": row["reviewed_independent_scope"]}
                     if row.get("reviewed_independent_scope") else {})} for row in rows],
    })
    _require(reparsed == rows, "manifest_changed")
    return _digest(rows), tuple(sorted({row["project_id"] for row in rows if row["project_id"]}))


async def _database_authority(cur):
    await cur.execute("""select current_user as current_role, session_user as session_role,
        current_database() as database_name, pg_backend_pid() as backend_pid,
        txid_current() as transaction_id, current_setting('transaction_read_only') as read_only,
        pg_is_in_recovery() as in_recovery, role.rolsuper, role.rolbypassrls
        from pg_roles role where role.rolname=current_user""")
    identity = dict(await cur.fetchone() or {})
    _require(identity.get("current_role") == identity.get("session_role") == _DATABASE_ROLE,
             "restricted_login_required")
    _require(identity.get("rolsuper") is False and identity.get("rolbypassrls") is False,
             "restricted_role_required")
    _require(identity.get("database_name") and identity.get("read_only") == "off"
             and identity.get("in_recovery") is False, "writable_transaction_required")
    await cur.execute("""select requested.name as table_name, relation.oid,
        relation.relrowsecurity as rls_enabled, relation.relforcerowsecurity as rls_forced,
        row_security_active(relation.oid) as rls_effective,
        has_table_privilege(current_user,relation.oid,'SELECT') as can_select,
        has_table_privilege(current_user,relation.oid,'INSERT') as can_insert,
        has_table_privilege(current_user,relation.oid,'UPDATE') as can_update,
        coalesce((select jsonb_agg(jsonb_build_object(
            'name', policy.polname, 'command', policy.polcmd, 'permissive', policy.polpermissive,
            'roles', policy.polroles, 'using', pg_get_expr(policy.polqual,policy.polrelid),
            'check', pg_get_expr(policy.polwithcheck,policy.polrelid)) order by policy.polname)
            from pg_policy policy where policy.polrelid=relation.oid), '[]'::jsonb) as policies
        from unnest(%s::text[]) requested(name)
        left join pg_class relation on relation.oid=to_regclass(requested.name)
        order by requested.name""", (sorted(_PRIVILEGES),))
    tables = [dict(row) for row in await cur.fetchall()]
    _require(len(tables) == len(_PRIVILEGES), "tables_missing")
    for table in tables:
        name = table["table_name"]
        _require(table["oid"] is not None, "table_missing:" + name)
        for privilege in _PRIVILEGES[name]:
            _require(table["can_" + privilege.lower()] is True, "grant_missing:" + name + ":" + privilege)
        if name in _RLS_REQUIRED:
            _require(table["rls_enabled"] is True and table["rls_effective"] is True,
                     "rls_required:" + name)
    await cur.execute("""select pg_get_serial_sequence('business_change_events','event_sequence') as name,
        has_sequence_privilege(current_user,
            pg_get_serial_sequence('business_change_events','event_sequence'), 'USAGE') as can_usage""")
    sequence = dict(await cur.fetchone() or {})
    _require(sequence.get("name") and sequence.get("can_usage") is True, "event_sequence_usage_required")
    return identity, _digest({"tables": tables, "event_sequence": sequence})


@dataclass(frozen=True, slots=True)
class ServerDatabasePrincipal:
    """An internal, transaction-bound database login; never accepted from JSON."""

    role: str
    session_role: str
    database_name: str
    backend_pid: int
    transaction_id: int
    project_ids: tuple[str, ...]
    manifest_sha256: str
    authority_sha256: str
    _connection_identity: int = field(repr=False)
    _issued: object = field(repr=False)

    @property
    def user_id(self):
        return "postgres-role:" + self.role

    @property
    def org_id(self):
        return "local"

    @property
    def display_name(self):
        return "PostgreSQL service role: " + self.role

    @property
    def actor_session_id(self):
        return f"postgres-backend:{self.database_name}:{self.backend_pid}:tx:{self.transaction_id}"

    @property
    def audit_identity(self):
        return {"actor_kind": "postgres_role", "current_user": self.role, "session_user": self.session_role,
                "database": self.database_name, "backend_pid": self.backend_pid,
                "transaction_id": self.transaction_id, "org_id": self.org_id,
                "project_ids": list(self.project_ids), "source": "sfh_contracts",
                "manifest_sha256": self.manifest_sha256, "authority_sha256": self.authority_sha256}


async def authenticate_server_database_principal(cur, rows):
    """Authenticate the existing DB login without creating credentials or roles.

    The caller still owns official source verification, gates, target review,
    atomic receipts and publication hooks. This function grants no SQL privileges.
    """
    manifest_hash, projects = _manifest_scope(rows)
    identity, authority_hash = await _database_authority(cur)
    return ServerDatabasePrincipal(
        role=identity["current_role"], session_role=identity["session_role"],
        database_name=identity["database_name"], backend_pid=identity["backend_pid"],
        transaction_id=identity["transaction_id"], project_ids=projects,
        manifest_sha256=manifest_hash, authority_sha256=authority_hash,
        _connection_identity=id(cur.connection), _issued=_ISSUED,
    )


async def verify_server_database_principal(cur, principal, rows):
    """Revalidate on the same write transaction before applying any business rows."""
    _require(type(principal) is ServerDatabasePrincipal and principal._issued is _ISSUED,
             "internal_identity_required")
    _require(principal._connection_identity == id(cur.connection), "connection_changed")
    manifest_hash, projects = _manifest_scope(rows)
    _require(manifest_hash == principal.manifest_sha256 and projects == principal.project_ids,
             "manifest_changed")
    identity, authority_hash = await _database_authority(cur)
    _require((identity["current_role"], identity["session_role"], identity["database_name"],
              identity["backend_pid"], identity["transaction_id"]) ==
             (principal.role, principal.session_role, principal.database_name,
              principal.backend_pid, principal.transaction_id), "transaction_identity_changed")
    _require(authority_hash == principal.authority_sha256, "authority_changed")
