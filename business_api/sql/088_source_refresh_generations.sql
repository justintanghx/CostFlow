-- Collection coordination only. Apply in the reviewed migration lane, never from desktop.
create table public.business_source_refresh_heads (
  org_id text not null,
  source_key text not null check(source_key in ('speed_lark','payment_lark')),
  issued_generation bigint not null default 0,
  committed_generation bigint not null default 0,
  active_run_id uuid,
  lease_until double precision not null default 0,
  primary key(org_id,source_key),
  check(committed_generation <= issued_generation)
);
create table public.business_source_refresh_runs (
  run_id uuid primary key,
  org_id text not null,
  source_key text not null,
  generation bigint not null check(generation>0),
  user_id text not null,
  begin_key text not null check(length(begin_key)>0),
  state jsonb not null,
  created_at timestamptz not null default now(),
  unique(org_id,source_key,generation),
  unique(org_id,user_id,source_key,begin_key),
  foreign key(org_id,source_key) references public.business_source_refresh_heads(org_id,source_key)
);
alter table public.business_source_refresh_heads enable row level security;
alter table public.business_source_refresh_runs enable row level security;
revoke all on public.business_source_refresh_heads,public.business_source_refresh_runs from public,anon,authenticated,costflow_business;
grant select,insert,update on public.business_source_refresh_heads,public.business_source_refresh_runs to costflow_business;
create policy refresh_heads_local on public.business_source_refresh_heads for all to costflow_business
  using(org_id='local') with check(org_id='local');
create policy refresh_runs_local on public.business_source_refresh_runs for all to costflow_business
  using(org_id='local') with check(org_id='local');
comment on table public.business_source_refresh_heads is 'costflow.lark-refresh.schema.v2';
comment on table public.business_source_refresh_runs is 'costflow.lark-refresh.schema.v2';
