"""Existing maintenance ACL compatibility, not authorization or live PG proof."""
import copy
import sys
from pathlib import Path

import pytest

from business_api import source_contract_schema
from business_api.contract_maintenance_acl import (
    ROLE_FLAGS,
    TABLE_PRIVILEGES,
    maintenance_default_grantee,
    maintenance_table_acl_clause,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from contract_schema_executor import safe_creator_defaults  # noqa: E402
from contract_schema_metadata import metadata_sql  # noqa: E402


def metadata():
    roles = [dict(name=name, oid=oid, **ROLE_FLAGS[name]) for name, oid in (("supabase_admin", 101), ("postgres", 202))]
    roles.append(dict(name="costflow_business", oid=303, superuser=False, bypassrls=False))
    return {"session": {"current_user": "supabase_admin", "session_user": "supabase_admin"},
            "roles": roles, "creator_defaults": [dict(creator=101, object_type="r", entries=[
                dict(grantee=202, privilege=p, grantable=False) for p in sorted(TABLE_PRIVILEGES)])]}


def test_actual_dynamic_identity_contract_not_fixed_oid():
    value = metadata()
    assert maintenance_default_grantee(value) == "202"
    safe_creator_defaults(value)
    value["roles"][1]["oid"] = 98765
    for item in value["creator_defaults"][0]["entries"]:
        item["grantee"] = 98765
    safe_creator_defaults(value)


@pytest.mark.parametrize("change", ["unknown", "public", "grantable", "partial", "super", "bypass", "owner", "session", "duplicate_role", "runtime_delete"])
def test_unsafe_extensions_rejected(change):
    value = metadata()
    entries = value["creator_defaults"][0]["entries"]
    if change == "unknown":
        entries.append(dict(grantee=999, privilege="SELECT", grantable=False))
    elif change == "public":
        entries.append(dict(grantee=0, privilege="SELECT", grantable=False))
    elif change == "grantable":
        entries[0]["grantable"] = True
    elif change == "partial":
        entries.pop()
    elif change == "super":
        value["roles"][1]["superuser"] = True
    elif change == "bypass":
        value["roles"][1]["bypassrls"] = False
    elif change == "owner":
        value["roles"][0]["superuser"] = False
    elif change == "session":
        value["session"]["session_user"] = "other"
    elif change == "duplicate_role":
        value["roles"].append(copy.deepcopy(value["roles"][1]))
    elif change == "runtime_delete":
        entries.append(dict(grantee=303, privilege="DELETE", grantable=False))
    with pytest.raises(ValueError):
        safe_creator_defaults(value)


def test_no_extra_grant_preserves_original_behavior():
    value = metadata()
    value["creator_defaults"] = []
    assert maintenance_default_grantee(value) is None
    safe_creator_defaults(value)


def test_application_grants_reclaimed_only_not_final_allowed():
    value = metadata()
    value["creator_defaults"][0]["entries"].append(dict(grantee=404, privilege="SELECT", grantable=False))
    with pytest.raises(ValueError):
        safe_creator_defaults(value)
    roles = [dict(name=n, oid=o) for n, o in (("anon",404),("authenticated",405),("service_role",406))]
    safe_creator_defaults(value, roles)
    predicate = maintenance_table_acl_clause("journal_oid")
    assert "anon" not in predicate and "authenticated" not in predicate and "service_role" not in predicate


def test_catalog_predicate_is_fail_closed_and_column_acl_unchanged():
    checks = source_contract_schema.schema_checks()
    clause = maintenance_table_acl_clause("journal_oid")
    assert clause.startswith("coalesce(") and clause.endswith(",false)")
    for name in ROLE_FLAGS:
        assert "rolname='" + name + "'" in clause
    assert "array_agg(x.privilege_type order by x.privilege_type)" in clause
    assert "not x.is_grantable" in clause and "not acl.is_grantable" in clause
    assert "maintenance_role" not in checks["journal_column_acl"]
    assert "acl.grantee=0" in checks["journal_public_denied"]
    assert "row_security_active" in checks["journal_runtime_rls_active"]
    assert "tgtype=19" in checks["journal_trigger"]
    assert "'postgres'" in metadata_sql()


def test_owned_source_hash_inventory_includes_shared_contract():
    from contract_schema_fixture_runner import SOURCES, source_hashes
    assert "business_api/contract_maintenance_acl.py" in SOURCES
    assert len(SOURCES) == len(set(SOURCES))
    assert "business_api/contract_maintenance_acl.py" in source_hashes()
