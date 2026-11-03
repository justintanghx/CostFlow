-- Dispatch only. Source publication and the matching receipt must commit together.
create table public.business_api_source_schedule_heads (
  org_id text not null references public.business_api_schedules(org_id),
  source_id text not null,
  primary key(org_id,source_id)
);
create table public.business_api_source_schedule_slots (
  org_id text not null,
  source_id text not null,
  slot_date date not null,
  config_revision bigint not null,
  state text not null check(state in ('ready','running','retry_wait','published','failed','cancelled')),
  generation smallint not null check(generation between 0 and 3),
  claim_id uuid not null,
  lease_until timestamptz not null,
  retry_at timestamptz,
  failure_code text,
  publication_receipt jsonb,
  primary key(org_id,source_id,slot_date),
  foreign key(org_id,source_id) references public.business_api_source_schedule_heads(org_id,source_id),
  check((state='published')=(publication_receipt is not null))
);
create index business_api_source_schedule_running_idx
  on public.business_api_source_schedule_slots(org_id,source_id) where state='running';
alter table public.business_api_source_schedule_heads enable row level security;
alter table public.business_api_source_schedule_slots enable row level security;
revoke all on public.business_api_source_schedule_heads,public.business_api_source_schedule_slots
  from public,anon,authenticated,costflow_business;
grant select,insert,update on public.business_api_source_schedule_heads,public.business_api_source_schedule_slots
  to costflow_business;
create policy api_source_schedule_heads_local on public.business_api_source_schedule_heads
  for all to costflow_business using(org_id='local') with check(org_id='local');
create policy api_source_schedule_slots_local on public.business_api_source_schedule_slots
  for all to costflow_business using(org_id='local') with check(org_id='local');
