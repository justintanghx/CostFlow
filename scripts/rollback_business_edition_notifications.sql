-- Stop the edition publisher before running this rollback under the migration controller.
-- Limit removal to the four notifications owned by migration 094.
do $rollback$
declare
    item record;
begin
    for item in select c.relname,t.tgname from pg_catalog.pg_trigger t
        join pg_catalog.pg_class c on c.oid=t.tgrelid
        join pg_catalog.pg_namespace n on n.oid=c.relnamespace
        where n.nspname='public' and not t.tgisinternal
          and t.tgfoid=to_regproc('public.costflow_notify_business_edition')
          and t.tgname in ('costflow_edition_insert','costflow_edition_delete',
                           'costflow_edition_content','costflow_edition_truncate')
    loop
        execute format('drop trigger %I on public.%I',item.tgname,item.relname);
    end loop;
end;
$rollback$;

drop function if exists public.costflow_notify_business_edition() restrict;
