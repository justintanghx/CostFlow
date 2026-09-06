-- One small derived-generation marker, never a user ledger or a cost input.
create table if not exists public.business_ledger_comparison_generation (
  org_id text primary key,
  input_hash text not null check(length(input_hash)=64),
  updated_at timestamptz not null default now()
);
alter table public.business_ledger_comparison_generation enable row level security;
revoke all on public.business_ledger_comparison_generation from public,anon,authenticated;
grant select,insert,update on public.business_ledger_comparison_generation to costflow_business;
drop policy if exists costflow_business_ledger_generation on public.business_ledger_comparison_generation;
create policy costflow_business_ledger_generation on public.business_ledger_comparison_generation
  for all to costflow_business using(org_id='local') with check(org_id='local');
