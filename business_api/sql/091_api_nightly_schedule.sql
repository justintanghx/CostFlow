-- Local qualification only. Does not install/activate a worker or grant Lark access.
create table public.business_api_schedules (
  org_id text primary key check(org_id='local'),
  enabled boolean not null default false,
  time_zone text not null default 'Asia/Shanghai',
  local_time time not null default '02:00',
  config_revision bigint not null default 1,
  activated_at timestamptz not null default clock_timestamp()
);
create table public.business_api_schedule_slots (
  org_id text not null references public.business_api_schedules(org_id),
  slot_date date not null,
  due_at timestamptz not null,
  config_revision bigint not null,
  state text not null check(state in ('running','captured','failed','cancelled')),
  generation bigint not null check(generation between 1 and 3),
  lease_until timestamptz not null,
  claim_id uuid not null,
  failure_code text,
  capture_manifest jsonb,
  primary key(org_id,slot_date),
  check((state='captured')=(capture_manifest is not null))
);
alter table public.business_api_schedules enable row level security;
alter table public.business_api_schedule_slots enable row level security;
revoke all on public.business_api_schedules,public.business_api_schedule_slots
  from public,anon,authenticated,costflow_business;
grant select,insert,update on public.business_api_schedules,public.business_api_schedule_slots
  to costflow_business;
create policy api_schedules_local on public.business_api_schedules for all to costflow_business
  using(org_id='local') with check(org_id='local');
create policy api_schedule_slots_local on public.business_api_schedule_slots for all to costflow_business
  using(org_id='local') with check(org_id='local');
comment on table public.business_api_schedule_slots is 'Capture dispatch only, never a financial publication receipt; at most three attempts per local day';
