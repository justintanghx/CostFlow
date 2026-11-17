"""Fixed read-only preflight metadata; no credentials, role switching or CLI."""

from __future__ import annotations


def metadata_sql() -> str:
    """Run on the eventual migration session, not a guessed creator identity.

    Role membership does not make another role's default privileges apply to
    CREATE TABLE. Report that graph separately, including INHERIT attributes.
    This observes facts only and never authorizes a migration or an ACL remedy.
    """
    return """with recursive role_closure(oid) as (
        select oid from pg_roles where rolname in (current_user,session_user,'costflow_business','postgres')
        union select m.roleid from pg_auth_members m join role_closure c on m.member=c.oid
    ) select json_build_object(
        'session',json_build_object('current_user',current_user,'session_user',session_user,
            'database',current_database(),'server_version',current_setting('server_version'),
            'row_security',current_setting('row_security')),
        'roles',(select coalesce(json_agg(json_build_object('oid',r.oid,'name',r.rolname,
            'superuser',r.rolsuper,'bypassrls',r.rolbypassrls,'inherit',r.rolinherit,
            'createrole',r.rolcreaterole,'createdb',r.rolcreatedb) order by r.oid),'[]'::json)
            from pg_roles r join role_closure c on c.oid=r.oid),
        'memberships',(select coalesce(json_agg(json_build_object('member',m.member,
            'role',m.roleid,'admin_option',m.admin_option) order by m.member,m.roleid),'[]'::json)
            from pg_auth_members m where m.member in (select oid from role_closure)),
        'creator_defaults',(select coalesce(json_agg(json_build_object(
            'creator',d.defaclrole,'namespace',d.defaclnamespace,'object_type',d.defaclobjtype,
            'acl',d.defaclacl::text,'entries',(select json_agg(json_build_object(
                'grantee',x.grantee,'privilege',x.privilege_type,'grantable',x.is_grantable)
                order by x.grantee,x.privilege_type,x.is_grantable)
                from aclexplode(case when cardinality(d.defaclacl)>0 then d.defaclacl else null end) x))
            order by d.defaclnamespace,d.defaclobjtype),'[]'::json)
            from pg_default_acl d where d.defaclrole=(select oid from pg_roles where rolname=current_user)
            and d.defaclnamespace in (0,(select oid from pg_namespace where nspname='public'))
            and d.defaclobjtype in ('r','f')),
        'journal',(select json_build_object('oid',c.oid,'owner',c.relowner,
            'table_acl',c.relacl::text,'rls',c.relrowsecurity,'force_rls',c.relforcerowsecurity,
            'columns',(select json_agg(json_build_object('name',a.attname,'acl',a.attacl::text)
                order by a.attnum) from pg_attribute a where a.attrelid=c.oid
                and a.attnum>0 and not a.attisdropped),
            'noninternal_triggers',(select count(*) from pg_trigger t where t.tgrelid=c.oid and not t.tgisinternal),
            'rewrite_rules',(select count(*) from pg_rewrite r where r.ev_class=c.oid))
            from pg_class c where c.oid=to_regclass('public.business_source_contract_rebuilds')),
        'ledger',(select coalesce(json_agg(json_build_object('version',migration_version,
            'filename',filename,'sha256',sha256) order by migration_version),'[]'::json)
            from public.phase9_shadow_migrations),
        'runtime_rls_proven',false,
        'migration_authorized',false
    );"""


def validate_metadata_shape(value):
    required = {'session', 'roles', 'memberships', 'creator_defaults', 'journal',
                'ledger', 'runtime_rls_proven', 'migration_authorized'}
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError('Unexpected fixed contract metadata fields')
    if value['runtime_rls_proven'] is not False or value['migration_authorized'] is not False:
        raise ValueError('Metadata cannot confer runtime proof or migration authority')
    if set(value['session']) != {'current_user', 'session_user', 'database', 'server_version', 'row_security'}:
        raise ValueError('Unexpected session metadata fields')
    if not all(isinstance(value[key], list) for key in ('roles', 'memberships', 'creator_defaults', 'ledger')):
        raise ValueError('Metadata inventories must be explicit lists')
    return value


def readonly_packet() -> str:
    return ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
            "SET LOCAL statement_timeout='10s';\n"
            "SET LOCAL lock_timeout='2s';\n"
            "SET LOCAL idle_in_transaction_session_timeout='15s';\n"
            + metadata_sql() + "\nROLLBACK;\n")
