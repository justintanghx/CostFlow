-- Full provider documents stay with the business backend. Desktop projections
-- expose financial fields separately using the existing authorized read paths.
create table public.business_native_approval_instances (
    org_id text not null check (org_id = 'local'),
    tenant_key text not null check (tenant_key <> ''),
    instance_code uuid not null,
    approval_code uuid not null,
    serial_number text not null,
    instance jsonb not null check (jsonb_typeof(instance) = 'object'),
    observed_at timestamptz not null,
    primary key (org_id, tenant_key, instance_code)
);
create index native_approval_serial on public.business_native_approval_instances
    (org_id, tenant_key, approval_code, serial_number);
revoke all on public.business_native_approval_instances from public, anon, authenticated, service_role, costflow_business;
grant select, insert, update on public.business_native_approval_instances to costflow_business;
alter table public.business_native_approval_instances enable row level security;
create policy native_approval_org on public.business_native_approval_instances
    for all to costflow_business using (org_id = 'local') with check (org_id = 'local');
