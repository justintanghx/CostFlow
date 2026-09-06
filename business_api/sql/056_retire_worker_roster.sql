-- Preserve original rows for audited rollback; the retired table has no writers.
alter table public.cloud_worker_master rename to business_retired_worker_master;
revoke all on public.business_retired_worker_master from public,anon,authenticated,costflow_business;
grant select on public.business_retired_worker_master to costflow_business;

alter table public.cloud_vendor_master
  add column if not exists retirement_notes jsonb not null default '[]'::jsonb;

create table public.business_supplier_retirement (
  org_id text primary key,
  completed_at timestamptz not null default now(),
  summary jsonb not null
);
create table public.business_supplier_retirement_links (
  org_id text not null,
  worker_id text not null,
  vendor_id text not null,
  details jsonb not null,
  primary key(org_id,worker_id)
);
create table public.business_retained_flow_recognition (
  org_id text not null,
  source_key text not null,
  record_key text not null,
  row_id text not null,
  project_id text not null,
  cost_code text not null,
  input_hash text not null check(length(input_hash)=64),
  primary key(org_id,source_key,record_key,row_id)
);
do $$
declare target text;
begin
  foreach target in array array['business_supplier_retirement','business_supplier_retirement_links','business_retained_flow_recognition'] loop
    execute format('alter table public.%I enable row level security', target);
    execute format('revoke all on public.%I from public,anon,authenticated', target);
    execute format('grant select,insert on public.%I to costflow_business', target);
    execute format('create policy costflow_supplier_retirement on public.%I for all to costflow_business using(org_id=''local'') with check(org_id=''local'')', target);
  end loop;
end $$;
