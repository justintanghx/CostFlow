-- One receipt for an atomic interactive paste/batch; child audits stay retained.
create table if not exists public.business_mutation_batches (
  org_id text not null,
  user_id text not null,
  idempotency_key text not null,
  request_hash text not null,
  result jsonb not null,
  created_at timestamptz not null default now(),
  primary key(org_id,user_id,idempotency_key)
);
alter table public.business_mutation_batches enable row level security;
revoke all on public.business_mutation_batches from public,anon,authenticated;
grant select,insert on public.business_mutation_batches to costflow_business;
drop policy if exists costflow_business_batch on public.business_mutation_batches;
create policy costflow_business_batch on public.business_mutation_batches
  for all to costflow_business using (org_id='local') with check (org_id='local');
