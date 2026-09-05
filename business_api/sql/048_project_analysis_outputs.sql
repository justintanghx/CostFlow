-- Shared project outputs: one generation across subject and derived views.
-- No user, language or column preference duplicates are persisted here.
create table if not exists public.business_project_analysis_heads (
  org_id text not null,
  project_id text not null,
  revision bigint not null check (revision>0),
  schema_version text not null,
  manifest jsonb not null,
  generated_at timestamptz not null default now(),
  primary key(org_id,project_id)
);
create table if not exists public.business_project_analysis_rows (
  org_id text not null,
  project_id text not null,
  revision bigint not null check (revision>0),
  view_key text not null,
  variant text not null default '',
  ordinal integer not null check (ordinal>=0),
  payload jsonb not null,
  content_hash text not null check(length(content_hash)=64),
  primary key(org_id,project_id,revision,view_key,variant,ordinal)
);
alter table public.business_project_analysis_heads enable row level security;
alter table public.business_project_analysis_rows enable row level security;
revoke all on public.business_project_analysis_heads,public.business_project_analysis_rows from public,anon,authenticated;
grant select,insert,update,delete on public.business_project_analysis_heads,public.business_project_analysis_rows to costflow_business;
drop policy if exists costflow_business_analysis_head on public.business_project_analysis_heads;
create policy costflow_business_analysis_head on public.business_project_analysis_heads
  for all to costflow_business using(org_id='local') with check(org_id='local');
drop policy if exists costflow_business_analysis_row on public.business_project_analysis_rows;
create policy costflow_business_analysis_row on public.business_project_analysis_rows
  for all to costflow_business using(org_id='local') with check(org_id='local');
