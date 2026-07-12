-- Least-privilege runtime writes for the Phase 9 server contracts.
-- Migrations/admin setup retain DDL and direct DELETE; costflow_business does not.
do $$
declare
  role_name text := 'costflow_business';
  table_name text;
  runtime_write_tables text[] := array[
    'business_mutations',
    'business_compute_jobs',
    'business_flow_projection_outputs',
    'business_diagnostics_events',
    'business_audit_history',
    'business_adjustment_history',
    'business_conflict_history'
  ];
begin
  if not exists (select 1 from pg_roles where rolname = role_name) then
    return;
  end if;

  foreach table_name in array runtime_write_tables loop
    if to_regclass('public.' || table_name) is not null then
      execute format('grant select, insert, update on table public.%I to %I', table_name, role_name);
      execute format('revoke delete on table public.%I from %I', table_name, role_name);
    end if;
  end loop;

  if to_regprocedure('public.prune_business_diagnostics_events(timestamp with time zone)') is not null then
    grant execute on function public.prune_business_diagnostics_events(timestamp with time zone)
      to costflow_business;
  end if;
end
$$;
