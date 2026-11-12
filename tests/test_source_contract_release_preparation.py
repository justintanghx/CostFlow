from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from business_api import source_contract_schema as schema

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import phase9_business_api_deploy as deploy  # noqa: E402


def preparation():
    return deploy._source_contract_preparation()


def ledger(applied=True):
    plan = preparation()
    return [{"migration_version": x["version"], "filename": x["filename"],
             "sha256": x["ledger_sha256"]}
            for x in plan["baseline"] + (plan["migrations"] if applied else [])]


def test_fixed_preparation_is_not_release_authority():
    plan = preparation()
    assert plan["ready"] is plan["release_authorized"] is False
    assert plan["release_version"] is None
    assert [x["version"] for x in plan["migrations"]] == ["091", "092"]
    assert plan["database_migration"] == {
        "version": "092", "filename": "092_source_contract_rebuilds.sql"}
    assert plan["rollback"]["qualified"] is False
    assert plan["rollback"]["destructive_down_migration"] is False
    assert plan["scheduler_093"] == {"included": False, "activation_authorized": False}
    assert "where" not in plan["ledger_readback_sql"].lower()


@pytest.mark.parametrize("version", ["2.4.27", "2.4.28", "999.0.0"])
def test_no_new_version_or_migration_profile_is_authorized(version):
    with pytest.raises(ValueError):
        deploy._migration_contracts(version)
    with pytest.raises(ValueError):
        deploy._migration_contracts(deploy.release_226_tail.RELEASE_VERSION,
                                   candidate_migration_profile=schema.PROFILE)


def test_existing_release_ceiling_remains_086():
    contracts = deploy._migration_contracts(deploy.release_226_tail.RELEASE_VERSION)
    assert contracts[-1]["version"] == "086"
    assert all(x["version"] not in {"090", "091", "092", "093"} for x in contracts)


@pytest.mark.parametrize("applied", [True, False])
def test_exact_ledger_before_and_after(applied):
    schema.validate_ledger(ledger(applied), preparation()["baseline"], applied=applied)


@pytest.mark.parametrize("fault", ["093", "087", "duplicate", "missing", "hash", "name", "partial"])
def test_ledger_fails_closed(fault):
    rows = ledger()
    if fault in {"093", "087"}:
        rows.append({"migration_version": fault, "filename": fault + "_unknown.sql", "sha256": "0" * 64})
    elif fault == "duplicate":
        rows.append(dict(rows[-1]))
    elif fault == "missing":
        rows.pop(0)
    elif fault == "partial":
        rows.pop()
    elif fault == "hash":
        rows[-1]["sha256"] = "0" * 64
    else:
        rows[-1]["filename"] = "092_different.sql"
    with pytest.raises(ValueError):
        schema.validate_ledger(rows, preparation()["baseline"], applied=True)


def test_migration_bytes_are_pinned_but_crlf_is_supported(tmp_path):
    target = tmp_path / "business_api" / "sql"
    target.mkdir(parents=True)
    for _, name, _ in schema.MIGRATIONS:
        raw = (ROOT / "business_api" / "sql" / name).read_bytes().replace(b"\r\n", b"\n")
        (target / name).write_bytes(raw.replace(b"\n", b"\r\n"))
    assert schema.migration_contracts(tmp_path)[-1]["version"] == "092"
    with (target / schema.MIGRATIONS[-1][1]).open("ab") as out:
        out.write(b"-- altered\n")
    with pytest.raises(ValueError):
        schema.migration_contracts(tmp_path)


def valid_readback():
    body = schema.migration_contracts(ROOT)[1]["sql"].split("language plpgsql as $$", 1)[1].split("$$;", 1)[0]
    return {key: True for key in schema.schema_checks()}, body


@pytest.mark.parametrize("key", list(schema.schema_checks()))
def test_each_schema_failure_blocks_readiness(key):
    row, body = valid_readback()
    row[key] = False
    with pytest.raises(ValueError):
        schema.validate_schema_readback(row, trigger_body=body, root=ROOT)


def test_exact_trigger_protection_and_boolean_evidence_required():
    row, body = valid_readback()
    schema.validate_schema_readback(row, trigger_body=body, root=ROOT)
    with pytest.raises(ValueError):
        schema.validate_schema_readback(row, trigger_body="begin return new; end;", root=ROOT)
    row["journal_trigger"] = 1
    with pytest.raises(ValueError):
        schema.validate_schema_readback(row, trigger_body=body, root=ROOT)


def test_journal_trigger_must_cover_updates_to_every_column():
    # UPDATE OF status has the same tgtype and body but would not protect an
    # edit of before_snapshot. This is a static guard, not a real-PG negative test.
    assert "t.tgattr::text=''" in schema.schema_checks()["journal_trigger"]
    # An extra later BEFORE trigger could change NEW after the trusted guard.
    inventory = schema.schema_checks()["journal_trigger_inventory"]
    assert "count(*)=1" in inventory and "not tgisinternal" in inventory


def test_trigger_body_only_normalizes_crlf_not_other_changes():
    row, body = valid_readback()
    schema.validate_schema_readback(row, trigger_body=body.replace("\n", "\r\n"), root=ROOT)
    with pytest.raises(ValueError):
        schema.validate_schema_readback(row, trigger_body=body.replace("\n", "\r"), root=ROOT)


def test_journal_closure_keeps_runtime_identity_and_acl_scope_explicit():
    checks = schema.schema_checks()
    assert "pg_rewrite" in checks["journal_no_rewrite_rules"]
    assert "current_user='costflow_business'" in checks["journal_runtime_rls_active"]
    assert "row_security_active" in checks["journal_runtime_rls_active"]
    for name in ("journal_table_acl", "journal_column_acl"):
        assert "acl.grantee<>c.relowner" in checks[name]
        assert "('SELECT','INSERT','UPDATE')" in checks[name]
        assert "not acl.is_grantable" in checks[name]


def test_ready_probe_uses_same_readonly_contract():
    row, body = valid_readback()

    class Cursor:
        def __init__(self):
            self.commands = []
            self.rows = iter([row, {"prosrc": body}])

        async def execute(self, sql):
            self.commands.append(sql)

        async def fetchone(self):
            return next(self.rows)

    cursor = Cursor()
    asyncio.run(schema.require_schema_ready(cursor, root=ROOT))
    assert cursor.commands[0] == preparation()["schema_readback_sql"]
    assert all(command.startswith("select ") for command in cursor.commands)


def test_synthetic_readback_does_not_qualify_rollback_or_release():
    row, body = valid_readback()
    schema.validate_schema_readback(row, trigger_body=body, root=ROOT)
    schema.validate_ledger(ledger(), preparation()["baseline"], applied=True)
    assert preparation()["rollback"]["qualified"] is False
    assert preparation()["ready"] is False


def test_existing_single_lock_entry_still_rejects_migrations():
    import image_only_controller as controller

    plan = dict(candidate_image=controller.CANDIDATE, recovery_image=controller.RECOVERY,
                source=controller.SOURCE, recovery_source=controller.RECOVERY_SOURCE,
                artifact_sha256=controller.ARTIFACT_SHA256,
                operation="deployment", migration_free=False,
                source_contract_preparation=preparation())
    with pytest.raises(RuntimeError, match="migration-free"):
        controller.validate_production_plan(plan)


def test_shadow_catalog_expansion_cannot_silently_enable_093(monkeypatch):
    from types import SimpleNamespace

    import phase9_shadow_gate

    original = phase9_shadow_gate.discover_migrations(ROOT)
    monkeypatch.setattr(phase9_shadow_gate, "discover_migrations",
                        lambda root: (*original, SimpleNamespace(version="093")))
    with pytest.raises(ValueError, match="baseline"):
        preparation()


def test_real_catalog_filters_unadmitted_093_file(monkeypatch, tmp_path):
    # Exercise actual discover_migrations filtering, not a fabricated return.
    extra = tmp_path / "093_source_schedule_persistence.sql"
    extra.write_text("-- must not be selected\n", encoding="utf-8")
    original = Path.glob

    def glob(path, pattern):
        found = list(original(path, pattern))
        if path == ROOT / "business_api" / "sql" and pattern == "*.sql":
            found.append(extra)
        return iter(found)

    monkeypatch.setattr(Path, "glob", glob)
    plan = preparation()
    assert plan["database_migration"]["version"] == "092"
    assert [item["version"] for item in plan["migrations"]] == ["091", "092"]
    assert plan["ready"] is False


def test_column_acl_absence_does_not_pass_zero_dimensional_array_to_aclexplode():
    # PostgreSQL rejects aclexplode('{}'::aclitem[]); NULL means no explicit ACL.
    query = schema.schema_checks()["journal_column_acl"]
    assert "case when cardinality(a.attacl)>0 then a.attacl else null end" in query
    assert "'{}'::aclitem[]" not in query


def test_revised_092_only_revokes_inherited_grants_on_the_new_journal():
    sql = schema.migration_contracts(ROOT)[1]['sql']
    assert 'revoke all on public.business_source_contract_rebuilds from anon, authenticated, service_role;' in sql
    assert 'alter default privileges' not in sql.lower()
    assert 'grant select, insert, update on public.business_source_contract_rebuilds to costflow_business;' in sql
