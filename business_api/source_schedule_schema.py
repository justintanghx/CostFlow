"""Read-only readiness for the opt-in source scheduler; no migration authority."""

from __future__ import annotations

from collections.abc import Mapping

_TABLES = {
    "configs": (
        "org_id:text:true", "source_id:text:true", "enabled:boolean:true",
        "publish_enabled:boolean:true", "time_zone:text:true",
        "local_time:time without time zone:true", "config_revision:bigint:true",
        "activated_at:timestamp with time zone:true",
    ),
    "heads": ("org_id:text:true", "source_id:text:true"),
    "slots": (
        "org_id:text:true", "source_id:text:true", "run_id:uuid:true", "slot_date:date:true",
        "config_revision:bigint:true", "state:text:true", "generation:integer:true",
        "claim_id:uuid:true", "lease_until:timestamp with time zone:true",
        "retry_at:timestamp with time zone:false", "failure_code:text:false",
        "publication_receipt:jsonb:false", "progress:jsonb:true", "trigger_key:text:true",
        "trigger_kind:text:true", "request_hash:text:true", "requested_by:text:true",
        "actor_session_id:text:true", "grant_id:uuid:false",
        "created_at:timestamp with time zone:true",
    ),
}
_COMMENTS = {
    "configs": "disabled until explicit current-actor configuration",
    "heads": "existing source claim mutex",
    "slots": "existing durable run, claim, and atomic publication receipt",
}


def schema_checks() -> dict[str, str]:
    checks = {"restricted_role": """current_user='costflow_business' and exists(
        select 1 from pg_roles where rolname=current_user and not rolsuper and not rolbypassrls)"""}
    for suffix, columns in _TABLES.items():
        table = f"to_regclass('public.business_api_source_schedule_{suffix}')"
        expected_columns = "array[" + ",".join(f"'{value}'" for value in sorted(columns)) + "]"
        # An upgraded scheduler preserves null actors on old terminal runs. Its
        # check constraints enforce exactly the fresh schema on all new writes.
        required = "a.attnotnull"
        if suffix == "slots":
            required = """(a.attnotnull or (a.attname in ('requested_by','actor_session_id')
                and exists(select 1 from pg_constraint k where k.conrelid=a.attrelid
                    and k.contype='c' and k.conname='schedule_'||a.attname||'_present'
                    and k.conkey=array[a.attnum] and not k.connoinherit
                    and pg_get_expr(k.conbin,k.conrelid)='('||a.attname||' IS NOT NULL)')))"""
        checks[f"{suffix}_columns"] = f"""(select array_agg(a.attname::text || ':' ||
            format_type(a.atttypid,a.atttypmod) || ':' || {required}::text order by a.attname collate "C")
            from pg_attribute a where a.attrelid={table} and a.attnum>0 and not a.attisdropped)
            = {expected_columns}"""
        checks[f"{suffix}_version"] = (
            f"obj_description({table},'pg_class')='costflow.source-schedule.v1; {_COMMENTS[suffix]}'"
        )
        key = "org_id, source_id, run_id" if suffix == "slots" else "org_id, source_id"
        checks[f"{suffix}_primary_key"] = f"""exists(select 1 from pg_constraint
            where conrelid={table} and contype='p' and convalidated
            and pg_get_constraintdef(oid)='PRIMARY KEY ({key})')"""
        checks[f"{suffix}_rls"] = f"""exists(select 1 from pg_class where oid={table}
            and relrowsecurity and not relforcerowsecurity
            and relowner<>(select oid from pg_roles where rolname='costflow_business'))
            and current_user='costflow_business' and row_security_active({table})"""
        checks[f"{suffix}_policy"] = f"""(select count(*)=1 from pg_policy where polrelid={table})
            and exists(select 1 from pg_policy where polrelid={table}
            and polname='source_schedule_{suffix}_local' and polcmd='*' and polpermissive
            and polroles=array[(select oid from pg_roles where rolname='costflow_business')]
            and pg_get_expr(polqual,polrelid)='(org_id = ''local''::text)'
            and pg_get_expr(polwithcheck,polrelid)='(org_id = ''local''::text)')"""
        checks[f"{suffix}_runtime_grants"] = " and ".join(
            f"{'' if privilege in {'SELECT', 'INSERT', 'UPDATE'} else 'not '}"
            f"has_table_privilege('costflow_business',{table},'{privilege}')"
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
        )
        allowed_acl = """acl.grantee=c.relowner or (
            acl.grantee=(select oid from pg_roles where rolname='costflow_business')
            and acl.privilege_type in ('SELECT','INSERT','UPDATE') and not acl.is_grantable)"""
        checks[f"{suffix}_table_acl"] = f"""not exists(select 1 from pg_class c,
            lateral aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) acl
            where c.oid={table} and not ({allowed_acl}))"""
        checks[f"{suffix}_column_acl"] = f"""not exists(select 1 from pg_attribute a
            join pg_class c on c.oid=a.attrelid,
            lateral aclexplode(case when cardinality(a.attacl)>0 then a.attacl else null end) acl
            where c.oid={table} and a.attnum>0 and not a.attisdropped and not ({allowed_acl}))"""
        checks[f"{suffix}_no_extra_writers"] = f"""not exists(select 1 from pg_rewrite
            where ev_class={table}) and not exists(select 1 from pg_trigger
            where tgrelid={table} and not tgisinternal)"""
    configs = "to_regclass('public.business_api_source_schedule_configs')"
    for column in ("enabled", "publish_enabled"):
        checks[f"{column}_default_off"] = f"""exists(select 1 from pg_attribute a
            join pg_attrdef d on d.adrelid=a.attrelid and d.adnum=a.attnum
            where a.attrelid={configs} and a.attname='{column}' and not a.attisdropped
            and pg_get_expr(d.adbin,d.adrelid)='false')"""
    for suffix in ("heads", "slots"):
        table = f"to_regclass('public.business_api_source_schedule_{suffix}')"
        checks[f"{suffix}_config_fk"] = f"""exists(select 1 from pg_constraint
            where conrelid={table} and contype='f' and convalidated and not condeferrable
            and confrelid={configs} and confupdtype='a' and confdeltype='a'
            and conkey=array[1,2]::smallint[] and confkey=array[1,2]::smallint[])"""
    checks["slots_trigger_unique"] = """exists(select 1 from pg_constraint
        where conrelid=to_regclass('public.business_api_source_schedule_slots')
        and contype='u' and convalidated and not condeferrable
        and pg_get_constraintdef(oid)='UNIQUE (org_id, source_id, trigger_key)')"""
    return checks


def schema_readback_sql() -> str:
    return "select " + ",\n".join(
        f"coalesce(({condition}),false) as {name}" for name, condition in schema_checks().items()
    )


def validate_schema_readback(row: Mapping) -> None:
    if set(row) != set(schema_checks()) or any(value is not True for value in row.values()):
        raise ValueError("source_schedule_schema_not_ready")


async def require_schema_ready(cursor) -> None:
    """Fail closed on absent/altered candidate schema, under the real runtime role."""
    await cursor.execute(schema_readback_sql())
    validate_schema_readback(await cursor.fetchone() or {})
