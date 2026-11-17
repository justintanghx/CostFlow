"""Existing Supabase maintenance ACL contract; never migration authorization.

Postgres is an already privileged maintenance principal, not an application
role. This permits its existing, nondelegable seven table privileges only on
an owner-created journal. No role attributes, defaults or grants are changed.
OID resolution and role facts come from the current database, never a receipt.
"""
from __future__ import annotations

TABLE_PRIVILEGES = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"})
ROLE_FLAGS = {
    "supabase_admin": {"superuser": True, "bypassrls": True, "inherit": True, "createrole": True, "createdb": True},
    "postgres": {"superuser": False, "bypassrls": True, "inherit": True, "createrole": True, "createdb": True},
}
ROLE_COLUMNS = {"superuser": "rolsuper", "bypassrls": "rolbypassrls", "inherit": "rolinherit", "createrole": "rolcreaterole", "createdb": "rolcreatedb"}


def maintenance_default_grantee(metadata):
    """Return the live maintenance OID only for its complete existing ACL.

    The caller must still bind this same-transaction metadata to independently
    reviewed metadata and authenticate/authorize the migration owner channel.
    Absence preserves the original non-Supabase behavior.
    """
    roles = {r["name"]: r for r in metadata["roles"]}
    if len(roles) != len(metadata["roles"]):
        raise ValueError("Maintenance role identities are ambiguous")
    maintenance = roles.get("postgres")
    if maintenance is None:
        return None
    oid = str(maintenance["oid"])
    entries = [entry for default in metadata["creator_defaults"]
               if default["object_type"] == "r" for entry in (default.get("entries") or [])
               if str(entry["grantee"]) == oid]
    creator_name = metadata["session"]["current_user"]
    if not entries or creator_name == "postgres":
        return None  # Owner's own grants remain the original owner's contract.
    if (metadata["session"]["session_user"] != "supabase_admin"
            or creator_name != "supabase_admin"):
        raise ValueError("Maintenance grants require the existing Supabase owner")
    for name, flags in ROLE_FLAGS.items():
        role = roles.get(name, {})
        if (not str(role.get("oid", "")).isascii() or not str(role.get("oid", "")).isdigit()
                or any(role.get(flag) is not value for flag, value in flags.items())):
            raise ValueError("Existing maintenance role attributes differ")
    if (oid == str(roles["supabase_admin"]["oid"])
            or oid == str(roles["costflow_business"]["oid"])
            or {entry["privilege"] for entry in entries} != TABLE_PRIVILEGES
            or any(entry["grantable"] is not False for entry in entries)):
        raise ValueError("Existing maintenance table ACL differs")
    return oid


def maintenance_table_acl_clause(journal):
    """SQL predicate for an ACL entry named `acl`, using fresh catalog facts.

    If a journal has extra postgres grants, all seven must exist with no grant
    option. Other entries are still checked by the caller's original predicate.
    Column grants are intentionally NOT covered by this exception.
    """
    predicates = []
    for name, alias in (("supabase_admin", "owner_role"), ("postgres", "maintenance_role")):
        predicates.append(f"{alias}.rolname='{name}'")
        predicates.extend(f"{alias}.{ROLE_COLUMNS[flag]} is {str(value).lower()}"
                          for flag, value in ROLE_FLAGS[name].items())
    privileges = ",".join("'" + privilege + "'" for privilege in sorted(TABLE_PRIVILEGES))
    return f"""coalesce((not acl.is_grantable and acl.grantee=(
        select maintenance_role.oid from pg_class journal_table
        join pg_roles owner_role on owner_role.oid=journal_table.relowner
        cross join pg_roles maintenance_role
        where journal_table.oid={journal} and {' and '.join(predicates)}
        and (select array_agg(x.privilege_type order by x.privilege_type)
             from aclexplode(coalesce(journal_table.relacl,acldefault('r',journal_table.relowner))) x
             where x.grantee=maintenance_role.oid and not x.is_grantable)
            =array[{privileges}]::text[])
        and acl.privilege_type in ({privileges})),false)"""
