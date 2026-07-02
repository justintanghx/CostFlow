-- CostFlow production patch: add OCC stale-write trigger to cloud_cost_code_overrides.
--
-- Scope:
-- - create/replace the shared public.cf_reject_stale_write() function with the
--   same body used by sync_hardening.sql
-- - drop/recreate cf_reject_stale_write only on public.cloud_cost_code_overrides
-- - leave split_rows, cell_state, cloud_source_batches and cloud_audit_log OCC
--   exclusions unchanged

\set ON_ERROR_STOP on

create or replace function public.cf_reject_stale_write()
returns trigger language plpgsql as $fn$
begin
  if NEW.revision is not null and OLD.revision is not null
     and NEW.revision <= OLD.revision then
    raise exception 'stale write (occ): table=% key has revision %, incoming %',
      TG_TABLE_NAME, OLD.revision, NEW.revision
      using errcode = 'check_violation';
  end if;
  return NEW;
end;
$fn$;

do $do$
begin
  if to_regclass('public.cloud_cost_code_overrides') is null then
    raise exception 'public.cloud_cost_code_overrides missing';
  end if;

  drop trigger if exists cf_reject_stale_write on public.cloud_cost_code_overrides;
  create trigger cf_reject_stale_write
    before update on public.cloud_cost_code_overrides
    for each row execute function public.cf_reject_stale_write();
end;
$do$;

