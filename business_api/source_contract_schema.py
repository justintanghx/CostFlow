"""Fixed source-contract schema evidence, shared by preparation and readiness.

No environment switch, migration executor, scheduler, or release authorization
is provided here. The running API is wired only when the contract is integrated.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path

PROFILE = "source-contract-recovery-091-092"
MIGRATIONS = (
    ("091", "091_source_contract_allocations.sql",
     "ef9da379f6abaa1d995b3fdb8f7e0596eb1cc7d43e7807a8da0d7b62ca94591f"),
    ("092", "092_source_contract_rebuilds.sql",
     "fd44a76cc0ecb66a337218289fd5b42121ad9dfd9afc8276d7a9f5bfefb89d72"),
)


def migration_contracts(root: Path) -> tuple[dict, ...]:
    result = []
    for version, filename, expected in MIGRATIONS:
        raw = (root / "business_api" / "sql" / filename).read_bytes()
        sql = raw.decode("utf-8").replace("\r\n", "\n")
        if "\r" in sql or hashlib.sha256(sql.encode()).hexdigest() != expected:
            raise ValueError("source contract migration identity differs")
        result.append({"version": version, "filename": filename,
                       "raw_sha256": hashlib.sha256(raw).hexdigest(),
                       "ledger_sha256": expected, "sql": sql})
    return tuple(result)


def validate_ledger(rows: Sequence[Mapping], baseline: Sequence[Mapping], *, applied: bool) -> None:
    """Compare the entire observed ledger, not a filtered IN(091,092) view.

    The caller supplies a previously verified baseline catalog, not an observed
    database substituted for that catalog. Unknown, duplicate or altered rows
    fail closed. This function never deletes/relabels migration tracking rows.
    """
    if type(applied) is not bool:
        raise ValueError("explicit applied state required")
    allowed_baseline = {f"{n:03d}" for n in range(13, 87)} | {"090"}
    expected = {}
    for item in baseline:
        version = item["version"]
        if version not in allowed_baseline or version in expected:
            raise ValueError("invalid source contract baseline catalog")
        expected[version] = (item["filename"], item["ledger_sha256"])
    if set(expected) != allowed_baseline:
        raise ValueError("complete reviewed baseline through 090 required")
    if applied:
        expected.update({v: (name, digest) for v, name, digest in MIGRATIONS})
    observed = {}
    for item in rows:
        version = item["migration_version"]
        if version in observed:
            raise ValueError("duplicate migration ledger row")
        observed[version] = (item["filename"], item["sha256"])
    if observed != expected:
        raise ValueError("source contract migration ledger mismatch")


def schema_checks() -> dict[str, str]:
    """Read-only catalog checks; missing relations return false, not success."""
    checks = {}
    for table, column, kind, default in (
        ("business_flow_projection_leaf_rows", "contract_allocation", "jsonb", "'{}'::jsonb"),
        ("business_contract_attribution_rows", "allocations_json", "text", "'[]'::text"),
    ):
        checks[column] = f"""exists(select 1 from pg_attribute a
            join pg_attrdef d on d.adrelid=a.attrelid and d.adnum=a.attnum
            where a.attrelid=to_regclass('public.{table}') and a.attname='{column}'
            and not a.attisdropped and a.attnotnull
            and format_type(a.atttypid,a.atttypmod)='{kind}'
            and pg_get_expr(d.adbin,d.adrelid)='{default.replace(chr(39), chr(39)*2)}')"""
    journal = "to_regclass('public.business_source_contract_rebuilds')"
    checks["journal_columns"] = f"""(select array_agg(attname::text || ':' ||
        format_type(atttypid,atttypmod) || ':' || attnotnull::text order by attnum)
        from pg_attribute where attrelid={journal} and attnum>0 and not attisdropped)
        = array['rebuild_id:text:true','org_id:text:true','actor_user_id:text:true',
        'source_hash:text:true','before_hash:text:true','before_snapshot:jsonb:true',
        'after_hash:text:false','after_snapshot:jsonb:false','result:jsonb:true',
        'status:text:true','created_at:timestamp with time zone:true',
        'completed_at:timestamp with time zone:false']"""
    checks["journal_primary_key"] = f"""exists(select 1 from pg_constraint
        where conrelid={journal} and contype='p'
        and pg_get_constraintdef(oid)='PRIMARY KEY (rebuild_id)')"""
    checks["journal_status_constraint"] = f"""exists(select 1 from pg_constraint
        where conrelid={journal} and contype='c' and convalidated
        and pg_get_constraintdef(oid)=
        'CHECK ((status = ANY (ARRAY[''prepared''::text, ''applied''::text, ''restored''::text])))')"""
    for column, default in (("result", "'{}'::jsonb"), ("status", "'prepared'::text"),
                            ("created_at", "now()")):
        checks["journal_default_" + column] = f"""exists(select 1 from pg_attribute a
            join pg_attrdef d on d.adrelid=a.attrelid and d.adnum=a.attnum
            where a.attrelid={journal} and a.attname='{column}' and not a.attisdropped
            and pg_get_expr(d.adbin,d.adrelid)='{default.replace(chr(39), chr(39)*2)}')"""
    checks["journal_rls"] = f"""exists(select 1 from pg_class where oid={journal}
        and relrowsecurity and not relforcerowsecurity
        and relowner <> (select oid from pg_roles where rolname='costflow_business'))"""
    checks["journal_policy"] = f"""(select count(*)=1 from pg_policy where polrelid={journal})
        and exists(select 1 from pg_policy where polrelid={journal}
        and polname='source_contract_rebuild_local' and polcmd='*' and polpermissive
        and polroles=array[(select oid from pg_roles where rolname='costflow_business')]
        and pg_get_expr(polqual,polrelid)='(org_id = ''local''::text)'
        and pg_get_expr(polwithcheck,polrelid)='(org_id = ''local''::text)')"""
    checks["journal_runtime_grants"] = f"""coalesce(
        has_table_privilege('costflow_business',{journal},'SELECT') and
        has_table_privilege('costflow_business',{journal},'INSERT') and
        has_table_privilege('costflow_business',{journal},'UPDATE') and
        not has_table_privilege('costflow_business',{journal},'DELETE') and
        not has_table_privilege('costflow_business',{journal},'TRUNCATE') and
        not has_table_privilege('costflow_business',{journal},'TRIGGER') and
        not has_table_privilege('costflow_business',{journal},'REFERENCES'),false)"""
    checks["journal_public_denied"] = f"""not exists(select 1 from pg_class c,
        lateral aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) acl
        where c.oid={journal} and acl.grantee=0)"""
    from .contract_maintenance_acl import maintenance_table_acl_clause

    maintenance_acl = maintenance_table_acl_clause(journal)
    checks["journal_table_acl"] = f"""not exists(select 1 from pg_class c,
        lateral aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) acl
        where c.oid={journal} and acl.grantee<>c.relowner and not (
            acl.grantee=(select oid from pg_roles where rolname='costflow_business')
            and acl.privilege_type in ('SELECT','INSERT','UPDATE') and not acl.is_grantable
            or {maintenance_acl}))"""
    checks["journal_column_acl"] = f"""not exists(select 1 from pg_attribute a
        join pg_class c on c.oid=a.attrelid,
        lateral aclexplode(case when cardinality(a.attacl)>0 then a.attacl else null end) acl
        where c.oid={journal} and a.attnum>0 and not a.attisdropped
        and acl.grantee<>c.relowner and not (
            acl.grantee=(select oid from pg_roles where rolname='costflow_business')
            and acl.privilege_type in ('SELECT','INSERT','UPDATE') and not acl.is_grantable))"""
    # This is evaluated by the caller's actual restricted session. Merely
    # observing relrowsecurity from a maintenance connection does not prove RLS.
    checks["journal_runtime_rls_active"] = f"""current_user='costflow_business'
        and row_security_active({journal})"""
    checks["journal_no_rewrite_rules"] = f"""not exists(select 1 from pg_rewrite
        where ev_class={journal})"""
    checks["journal_trigger_inventory"] = f"""(select count(*)=1 from pg_trigger
        where tgrelid={journal} and not tgisinternal)"""
    checks["journal_trigger"] = f"""exists(select 1 from pg_trigger t join pg_proc p
        on p.oid=t.tgfoid where t.tgrelid={journal} and not t.tgisinternal
        and t.tgname='protect_source_contract_recovery' and t.tgenabled='O'
        and t.tgtype=19 and t.tgnargs=0 and t.tgqual is null
        and t.tgattr::text=''
        and p.oid=to_regprocedure('public.protect_source_contract_recovery()')
        and not p.prosecdef and p.prorettype='trigger'::regtype
        and p.prolang=(select oid from pg_language where lanname='plpgsql'))"""
    checks["restricted_role"] = """current_user='costflow_business' and exists(
        select 1 from pg_roles where rolname=current_user and not rolsuper and not rolbypassrls)"""
    return checks


def schema_readback_sql() -> str:
    return "select " + ",\n".join(
        f"coalesce(({condition}),false) as {name}" for name, condition in schema_checks().items())


def validate_schema_readback(row: Mapping, *, trigger_body: str, root: Path) -> None:
    if set(row) != set(schema_checks()) or any(value is not True for value in row.values()):
        raise ValueError("source contract schema is not ready")
    # Match the actual immutable-snapshot/transition function, not just its name.
    sql = migration_contracts(root)[1]["sql"]
    expected_body = sql.split("language plpgsql as $$", 1)[1].split("$$;", 1)[0]
    canonical_body = trigger_body.replace("\r\n", "\n")
    if "\r" in canonical_body or canonical_body != expected_body:
        raise ValueError("source contract recovery protection differs")


async def require_schema_ready(cursor, *, root: Path) -> None:
    await cursor.execute(schema_readback_sql())
    row = await cursor.fetchone()
    await cursor.execute("select prosrc from pg_proc where oid="
                         "to_regprocedure('public.protect_source_contract_recovery()')")
    body = await cursor.fetchone()
    validate_schema_readback(row or {}, trigger_body=(body or {}).get("prosrc", ""), root=root)
