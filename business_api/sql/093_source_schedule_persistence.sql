-- Persist the existing ApiSourceNightlySchedule protocol. No rows, clock,
-- identity, authorization or provider access are created by this migration.
-- Unknown pre-existing tables intentionally fail creation for operator review.
-- Candidate only: inclusion here does not extend any production migration profile.
create table public.business_api_source_schedule_configs (
  org_id text not null check(org_id='local'),
  source_id text not null check(source_id in (
    'speed_lark','payment','budget_directory','sfh_budget','sfh_contracts',
    'adu_contracts','project_master','vendor_master')),
  enabled boolean not null default false,
  publish_enabled boolean not null default false,
  time_zone text not null default 'Asia/Shanghai' check(length(time_zone) between 1 and 100),
  local_time time not null default '02:00:00',
  config_revision bigint not null default 1 check(config_revision>0),
  activated_at timestamptz not null default clock_timestamp(),
  primary key(org_id,source_id),
  check(not publish_enabled or enabled)
);

create table public.business_api_source_schedule_heads (
  org_id text not null,
  source_id text not null,
  primary key(org_id,source_id),
  foreign key(org_id,source_id) references public.business_api_source_schedule_configs(org_id,source_id)
);

create table public.business_api_source_schedule_slots (
  org_id text not null,
  source_id text not null,
  run_id uuid not null,
  slot_date date not null,
  config_revision bigint not null check(config_revision>0),
  state text not null check(state in ('ready','running','retry_wait','published','failed','cancelled')),
  generation integer not null default 0 check(generation between 0 and 3),
  claim_id uuid not null,
  lease_until timestamptz not null,
  retry_at timestamptz,
  failure_code text,
  publication_receipt jsonb,
  progress jsonb not null default '{}'::jsonb check(jsonb_typeof(progress)='object'),
  trigger_key text not null check(length(trigger_key) between 1 and 200),
  trigger_kind text not null check(trigger_kind in ('legacy','nightly','request')),
  request_hash text not null check(request_hash ~ '^[0-9a-f]{64}$'),
  requested_by text not null default '',
  actor_session_id text not null default '',
  grant_id uuid,
  created_at timestamptz not null default clock_timestamp(),
  primary key(org_id,source_id,run_id),
  unique(org_id,source_id,trigger_key),
  foreign key(org_id,source_id) references public.business_api_source_schedule_configs(org_id,source_id),
  check(publication_receipt is null or jsonb_typeof(publication_receipt)='object'),
  check(state <> 'published' or publication_receipt is not null),
  check(state <> 'retry_wait' or retry_at is not null)
);
create index source_schedule_pending_runs on public.business_api_source_schedule_slots
  (org_id,source_id,config_revision,created_at,slot_date,run_id)
  where state in ('ready','running','retry_wait');
create index source_schedule_published_runs on public.business_api_source_schedule_slots
  (org_id,source_id,config_revision,created_at desc,slot_date desc,run_id desc)
  where state='published';

revoke all on public.business_api_source_schedule_configs,
  public.business_api_source_schedule_heads,public.business_api_source_schedule_slots
  from public,costflow_business;
revoke all on public.business_api_source_schedule_configs,
  public.business_api_source_schedule_heads,public.business_api_source_schedule_slots
  from anon,authenticated,service_role;
grant select,insert,update on public.business_api_source_schedule_configs,
  public.business_api_source_schedule_heads,public.business_api_source_schedule_slots
  to costflow_business;
alter table public.business_api_source_schedule_configs enable row level security;
alter table public.business_api_source_schedule_heads enable row level security;
alter table public.business_api_source_schedule_slots enable row level security;
create policy source_schedule_configs_local on public.business_api_source_schedule_configs
  for all to costflow_business using(org_id='local') with check(org_id='local');
create policy source_schedule_heads_local on public.business_api_source_schedule_heads
  for all to costflow_business using(org_id='local') with check(org_id='local');
create policy source_schedule_slots_local on public.business_api_source_schedule_slots
  for all to costflow_business using(org_id='local') with check(org_id='local');
comment on table public.business_api_source_schedule_configs is 'costflow.source-schedule.v1; disabled until explicit current-actor configuration';
comment on table public.business_api_source_schedule_heads is 'costflow.source-schedule.v1; existing source claim mutex';
comment on table public.business_api_source_schedule_slots is 'costflow.source-schedule.v1; existing durable run, claim, and atomic publication receipt';
