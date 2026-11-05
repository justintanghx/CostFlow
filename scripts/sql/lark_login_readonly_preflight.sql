-- Diagnostic only. Run through the existing private DB connection; never print
-- its DSN. This does not apply migration 087 or approve a production deployment.
-- A successful psql exit is not a ready result: every lark_schema value must be
-- true after the separately approved migration and ACL rehearsal.
begin transaction read only;
set local statement_timeout = '5s';

select json_build_object('lark_schema', json_build_object(
    'identities', to_regclass('public.business_lark_identities') is not null,
    'attempts', to_regclass('public.business_lark_attempts') is not null,
    'sessions', to_regclass('public.business_lark_sessions') is not null,
    'register_function', to_regprocedure('public.register_lark_session(uuid,uuid)') is not null,
    'touch_function', to_regprocedure('public.touch_lark_session(uuid,uuid)') is not null
));

select json_build_object('active_project_orgs', coalesce(json_agg(row_to_json(t)), '[]'::json))
from (
    select org_id, count(*) as active_project_count
    from public.cloud_project_master
    where coalesce(is_deleted, 0) = 0
    group by org_id
    order by org_id
) t;

-- Aggregate only the existing org/role/project declarations. Never select user
-- IDs, names, email, password hashes, metadata outside these fields or tokens.
select json_build_object('editor_scope_groups', coalesce(json_agg(row_to_json(t)), '[]'::json))
from (
    select coalesce(raw_app_meta_data->>'org_id', 'local') as org_id,
           raw_app_meta_data->>'role' as role,
           case when jsonb_typeof(raw_app_meta_data->'project_ids') = 'array'
                then raw_app_meta_data->'project_ids' else '[]'::jsonb end as project_ids,
           count(*) as account_count
    from auth.users
    where raw_app_meta_data->>'role' in ('editor', 'special_editor')
    group by 1, 2, 3
    order by 1, 2
) t;

rollback;
