-- Independent, default-off source timing. Never enables a worker by itself.
-- Migration 111 is reserved for Payment; this adds no production schedule.
create table public.business_api_source_schedule_configs (
  org_id text not null check (org_id='local'),
  source_id text not null,
  enabled boolean not null default false,
  publish_enabled boolean not null default false,
  time_zone text not null default 'UTC',
  local_time time not null default '02:00',
  config_revision bigint not null default 1,
  activated_at timestamptz not null default clock_timestamp(),
  primary key (org_id,source_id)
);
alter table public.business_api_source_schedule_configs enable row level security;
revoke all on public.business_api_source_schedule_configs
  from public,anon,authenticated,costflow_business;
grant select,insert,update on public.business_api_source_schedule_configs
  to costflow_business;
create policy api_source_schedule_configs_local
  on public.business_api_source_schedule_configs for all to costflow_business
  using (org_id='local') with check (org_id='local');

-- Migration 109 originally tied source heads to the all-source schedule.
-- Preserve any existing source head as disabled, then move only this FK.
insert into public.business_api_source_schedule_configs(org_id,source_id)
select org_id,source_id from public.business_api_source_schedule_heads
on conflict do nothing;
alter table public.business_api_source_schedule_heads
  drop constraint business_api_source_schedule_heads_org_id_fkey;
alter table public.business_api_source_schedule_heads
  add constraint business_api_source_schedule_heads_source_config_fkey
  foreign key(org_id,source_id)
  references public.business_api_source_schedule_configs(org_id,source_id);
