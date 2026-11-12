"""Explicit fresh fixture target only. Does not create/start/remove containers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from business_api import source_contract_schema as schema

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809"
OWNER = "contract-schema-091092-20261111-01"


def command(args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          timeout=30, check=False, **kwargs)


@pytest.fixture(scope="module")
def isolated_target():
    cid = os.environ.get("COSTFLOW_CONTRACT_SCHEMA_CONTAINER_ID", "")
    if not cid:
        pytest.skip("explicit isolated contract schema fixture is not selected")
    assert re.fullmatch(r"[0-9a-f]{64}", cid), "full container ID required"
    result = command(["docker", "inspect", cid])
    assert result.returncode == 0, result.stderr
    target, = json.loads(result.stdout)
    assert target["Id"] == cid and target["Image"] == IMAGE
    assert target["Config"]["Labels"].get("costflow.test.owner") == OWNER
    assert target["State"]["Running"]
    host = target["HostConfig"]
    assert host["NetworkMode"] == "none" and not host["PortBindings"]
    assert host["Memory"] == host["MemorySwap"] == 512 * 1024**2
    assert host["NanoCpus"] == 1_000_000_000
    assert not host["AutoRemove"] and not host["Binds"]
    assert all(m["Type"] == "volume" and m["Destination"] == "/var/lib/postgresql/data"
               for m in target["Mounts"])
    # Refuse any target with existing public objects; never reuse a business DB.
    result = sql(cid, "select count(*) from pg_class c join pg_namespace n on n.oid=c.relnamespace "
                 "where n.nspname='public'", raw=True)
    assert result.stdout.strip() == "0", "fixture target is not empty"
    setup = """
        create role costflow_business nologin nosuperuser nobypassrls;
        create role anon nologin;
        create role authenticated nologin;
        create role service_role nologin bypassrls;
        create table business_flow_projection_leaf_rows (fixture_id text primary key);
        create table business_contract_attribution_rows (fixture_id text primary key);
        create table phase9_shadow_migrations (
            migration_version text primary key,filename text not null,sha256 text not null);
    """
    for item in schema.migration_contracts(ROOT):
        setup += item["sql"]
        setup += ("insert into phase9_shadow_migrations values ('" + item["version"] + "','"
                  + item["filename"] + "','" + item["ledger_sha256"] + "');\n")
    sql(cid, setup)
    return cid


def sql(cid, value, *, raw=False):
    result = command(["docker", "exec", "-i", cid, "psql", "-X", "-qAt",
                      "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres"], input=value)
    if not raw:
        assert result.returncode == 0, result.stderr
    return result


def readback(cid, before="", *, runtime=True):
    query = schema.schema_readback_sql()
    role = "costflow_business" if runtime else "postgres"
    result = sql(cid, "begin;" + before + ";set local role " + role + ";"
                 "select json_build_object('checks',row_to_json(checks),'body',"
                 "(select prosrc from pg_proc where oid="
                 "to_regprocedure('public.protect_source_contract_recovery()')),"
                 "'current_user',current_user,'session_user',session_user,"
                 "'row_security',current_setting('row_security')) "
                 "from (" + query + ") checks;rollback;")
    return json.loads(result.stdout)


def record_readback(case, cid, result):
    directory = os.environ.get("COSTFLOW_CONTRACT_SCHEMA_EVIDENCE_DIR")
    if not directory:
        return
    root = Path(directory).resolve()
    assert root.is_dir(), "explicit evidence directory must already exist"
    files = ("business_api/source_contract_schema.py", __file__,
             "scripts/phase9_business_api_deploy.py", "scripts/phase9_shadow_gate.py",
             *("business_api/sql/" + name for _, name, _ in schema.MIGRATIONS))
    bound = {str(name): hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in files}
    payload = {"case": case, "target": cid, "source_sha256": bound,
               "readback": result, "scope": "synthetic schema only",
               "observed_at": datetime.now(UTC).isoformat()}
    with (root / (case + ".json")).open("x", encoding="utf-8") as out:
        json.dump(payload, out, indent=2)


def test_real_schema_and_immutable_trigger(isolated_target):
    result = readback(isolated_target)
    record_readback("positive", isolated_target, result)
    schema.validate_schema_readback(result["checks"], trigger_body=result["body"], root=ROOT)
    failed = sql(isolated_target, """begin; set local role costflow_business;
        insert into business_source_contract_rebuilds
        (rebuild_id,org_id,actor_user_id,source_hash,before_hash,before_snapshot)
        values('fixture','local','actor','source','before','{}');
        update business_source_contract_rebuilds set before_snapshot='{"changed":true}'
        where rebuild_id='fixture'; rollback;""", raw=True)
    assert failed.returncode != 0 and "original snapshot is immutable" in failed.stderr


@pytest.mark.parametrize("case,change,expected_check", [
    ("missing_allocation", "alter table business_flow_projection_leaf_rows drop column contract_allocation",
     "contract_allocation"),
    ("nullable", "alter table business_contract_attribution_rows alter column allocations_json drop not null",
     "allocations_json"),
    ("default", "alter table business_contract_attribution_rows alter column allocations_json set default 'wrong'",
     "allocations_json"),
    ("rls", "alter table business_source_contract_rebuilds disable row level security", "journal_rls"),
    ("delete", "grant delete on business_source_contract_rebuilds to costflow_business", "journal_runtime_grants"),
    ("public", "grant select on business_source_contract_rebuilds to public", "journal_public_denied"),
    ("disabled_trigger", "alter table business_source_contract_rebuilds disable trigger protect_source_contract_recovery",
     "journal_trigger"),
    ("update_of", "drop trigger protect_source_contract_recovery on business_source_contract_rebuilds;"
    "create trigger protect_source_contract_recovery before update of status on "
    "business_source_contract_rebuilds for each row execute function protect_source_contract_recovery()", "journal_trigger"),
    ("body", "create or replace function protect_source_contract_recovery() returns trigger "
     "language plpgsql as $$ begin return new; end; $$", None),
])
def test_real_catalog_failures_are_rejected(isolated_target, case, change, expected_check):
    result = readback(isolated_target, change)
    expected_failures = set() if expected_check is None else {expected_check}
    if case == "rls":
        expected_failures.add("journal_runtime_rls_active")
    if case in {"delete", "public"}:
        expected_failures.add("journal_table_acl")
    result["expected_failed_checks"] = sorted(expected_failures)
    record_readback(case, isolated_target, result)
    if expected_check is None:
        assert all(value is True for value in result["checks"].values())
        expected = schema.migration_contracts(ROOT)[1]["sql"].split("language plpgsql as $$", 1)[1].split("$$;", 1)[0]
        assert result["body"].replace("\r\n", "\n") != expected
    else:
        assert {key for key, value in result["checks"].items() if value is not True} == expected_failures
        # Do not let a body encoding mismatch masquerade as this catalog test.
        schema.validate_schema_readback(dict.fromkeys(schema.schema_checks(), True),
                                        trigger_body=result["body"], root=ROOT)
    with pytest.raises(ValueError):
        schema.validate_schema_readback(result["checks"], trigger_body=result["body"], root=ROOT)


def test_update_of_status_really_would_bypass_snapshot_protection(isolated_target):
    result = sql(isolated_target, """begin;
        drop trigger protect_source_contract_recovery on business_source_contract_rebuilds;
        create trigger protect_source_contract_recovery before update of status on
        business_source_contract_rebuilds for each row execute function protect_source_contract_recovery();
        set local role costflow_business;
        insert into business_source_contract_rebuilds
        (rebuild_id,org_id,actor_user_id,source_hash,before_hash,before_snapshot)
        values('fixture','local','actor','source','before','{}');
        update business_source_contract_rebuilds set before_snapshot='{"changed":true}'
        where rebuild_id='fixture';
        select before_snapshot->>'changed' from business_source_contract_rebuilds
        where rebuild_id='fixture';rollback;""")
    assert result.stdout.strip() == "true"


def test_actual_ledger_tracks_only_fixed_fixture_migrations(isolated_target):
    result = sql(isolated_target, "select json_agg(row_to_json(t) order by migration_version) "
                 "from phase9_shadow_migrations t")
    rows = json.loads(result.stdout)
    assert rows == [{"migration_version": v, "filename": name, "sha256": sha}
                    for v, name, sha in schema.MIGRATIONS]
    # This fixture intentionally lacks the production baseline, and must never
    # pass the complete production ledger validator as a substitute for it.
    with pytest.raises(ValueError):
        schema.validate_ledger(rows, [], applied=True)


@pytest.mark.parametrize("case,change", [
    ("ledger_checksum", "update phase9_shadow_migrations set sha256=repeat('0',64) where migration_version='092'"),
    ("ledger_filename", "update phase9_shadow_migrations set filename='092_wrong.sql' where migration_version='092'"),
    ("ledger_missing", "delete from phase9_shadow_migrations where migration_version='092'"),
])
def test_real_ledger_negative_readbacks(isolated_target, case, change):
    # Only the new entries are physical here. Synthetic expected baseline rows
    # are labelled and never written, migrated, or claimed as production proof.
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    from phase9_business_api_deploy import _source_contract_preparation

    baseline = _source_contract_preparation()["baseline"]
    prefix = [{"migration_version": row["version"], "filename": row["filename"],
               "sha256": row["ledger_sha256"]} for row in baseline]
    result = sql(isolated_target, "begin;" + change + ";select json_agg(row_to_json(t) "
                 "order by migration_version) from phase9_shadow_migrations t;rollback;")
    rows = json.loads(result.stdout)
    record_readback(case, isolated_target, {"actual_new_ledger": rows,
                    "baseline": "synthetic in-memory only; not production migration proof"})
    with pytest.raises(ValueError, match="ledger mismatch"):
        schema.validate_ledger(prefix + rows, baseline, applied=True)


def test_journal_closure_positive_and_runtime_identity(isolated_target):
    # NULL/empty are absent explicit column grants, not an exemption from the
    # table ACL/runtime grants checks. Normal entries must still be inspected.
    acl_inputs = sql(isolated_target, """select json_object_agg(label,n) from (
        select label,(select count(*) from aclexplode(
            case when cardinality(value)>0 then value else null end)) n
        from (values ('null',null::aclitem[]),('empty','{}'::aclitem[]),
            ('normal',array['costflow_business=w/postgres'::aclitem])) v(label,value)
        ) checks""")
    counts = json.loads(acl_inputs.stdout)
    record_readback("column_acl_input_shapes", isolated_target, counts)
    assert counts == {"null": 0, "empty": 0, "normal": 1}
    result = readback(isolated_target)
    record_readback("closure_positive", isolated_target, result)
    assert result["current_user"] == "costflow_business" and result["session_user"] == "postgres"
    assert result["row_security"] == "on"
    schema.validate_schema_readback(result["checks"], trigger_body=result["body"], root=ROOT)
    maintenance = readback(isolated_target, runtime=False)
    record_readback("maintenance_identity_rejected", isolated_target, maintenance)
    assert maintenance["current_user"] == "postgres"
    assert {key for key, value in maintenance["checks"].items() if value is not True} == {
        "restricted_role", "journal_runtime_rls_active"}
    with pytest.raises(ValueError):
        schema.validate_schema_readback(maintenance["checks"], trigger_body=maintenance["body"], root=ROOT)


@pytest.mark.parametrize("case,change,failed_checks", [
    ("closure_extra_trigger", "create trigger zz_extra_guard before update on "
     "business_source_contract_rebuilds for each row execute function protect_source_contract_recovery()",
     {"journal_trigger_inventory"}),
    ("closure_rewrite_rule", "create rule fixture_ignore_update as on update to "
     "business_source_contract_rebuilds do instead nothing", {"journal_no_rewrite_rules"}),
    ("closure_other_table_acl", "create role costflow_fixture_acl nologin;"
     "grant truncate on business_source_contract_rebuilds to costflow_fixture_acl", {"journal_table_acl"}),
    ("closure_runtime_grant_option", "grant update on business_source_contract_rebuilds "
     "to costflow_business with grant option", {"journal_table_acl"}),
    ("closure_other_column_acl", "create role costflow_fixture_acl nologin;"
     "grant update(before_snapshot) on business_source_contract_rebuilds to costflow_fixture_acl",
     {"journal_column_acl"}),
    ("closure_inherited_owner", "create role costflow_fixture_owner nologin;"
     "alter table business_source_contract_rebuilds owner to costflow_fixture_owner;"
     "grant costflow_fixture_owner to costflow_business",
     {"journal_runtime_grants", "journal_runtime_rls_active"}),
])
def test_journal_direct_safety_closure(isolated_target, case, change, failed_checks):
    result = readback(isolated_target, change)
    result["expected_failed_checks"] = sorted(failed_checks)
    record_readback(case, isolated_target, result)
    assert result["current_user"] == "costflow_business"
    actual = {key for key, value in result["checks"].items() if value is not True}
    assert actual == failed_checks
    # Independently exclude trigger-body encoding/content as an alternate cause.
    schema.validate_schema_readback(dict.fromkeys(schema.schema_checks(), True),
                                    trigger_body=result["body"], root=ROOT)
    with pytest.raises(ValueError):
        schema.validate_schema_readback(result["checks"], trigger_body=result["body"], root=ROOT)
