-- Cost-code override mutations read the previous row FOR UPDATE before writing.
-- Migration 009 granted this runtime role SELECT only, so the history read
-- failed with InsufficientPrivilege before the mutation transaction could run.
do $cost_code_override_write$
begin
  if to_regclass('public.cloud_cost_code_overrides') is null then
    raise exception 'cloud_cost_code_overrides is required for cost-code writes';
  end if;
  if not exists (select 1 from pg_roles where rolname = 'costflow_business') then
    raise exception 'costflow_business role is required for cost-code writes';
  end if;

  grant select, insert, update on public.cloud_cost_code_overrides to costflow_business;
  revoke delete on public.cloud_cost_code_overrides from costflow_business;
  alter table public.cloud_cost_code_overrides enable row level security;

  drop policy if exists costflow_business_cost_code_override_insert
    on public.cloud_cost_code_overrides;
  create policy costflow_business_cost_code_override_insert
    on public.cloud_cost_code_overrides for insert to costflow_business
    with check (org_id = 'local');

  drop policy if exists costflow_business_cost_code_override_update
    on public.cloud_cost_code_overrides;
  create policy costflow_business_cost_code_override_update
    on public.cloud_cost_code_overrides for update to costflow_business
    using (org_id = 'local') with check (org_id = 'local');
end
$cost_code_override_write$;
