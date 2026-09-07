-- Supplier defaults are master data, independent of recognized flow codes.
-- Empty automatic results and explicit manual clearing are distinct states.
alter table public.cloud_vendor_master
  add column if not exists scope_cost_codes text not null default '',
  add column if not exists scope_codes_manual boolean not null default false;

-- Recognition bookkeeping must not update an OCC-protected user record.
create table if not exists public.business_supplier_scope_code_cache (
  org_id text not null,
  vendor_id text not null,
  input_hash text not null,
  scope_cost_codes text not null,
  updated_at timestamptz not null default now(),
  primary key (org_id, vendor_id)
);
alter table public.business_supplier_scope_code_cache enable row level security;
revoke all on public.business_supplier_scope_code_cache from public, anon, authenticated;
grant select, insert, update, delete on public.business_supplier_scope_code_cache to costflow_business;
create policy costflow_business_supplier_scope_cache on public.business_supplier_scope_code_cache
  for all to costflow_business using(org_id='local') with check(org_id='local');
