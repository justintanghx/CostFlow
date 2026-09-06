-- Desktop payloads are published with the project generation, not built on
-- login. The small manifest is a separate column so checks never detoast rows.
create table if not exists public.business_project_runtime_snapshots (
  org_id text not null,
  project_id text not null,
  revision bigint not null,
  view_key text not null,
  contract_version text not null,
  payload jsonb not null,
  manifest jsonb not null,
  content_hash text not null check(length(content_hash)=64),
  included_terminal_jobs jsonb not null default '[]'::jsonb,
  primary key(org_id,project_id,revision,view_key,contract_version),
  foreign key(org_id,project_id) references public.business_project_analysis_heads(org_id,project_id) on delete cascade
);
alter table public.business_project_runtime_snapshots enable row level security;
revoke all on public.business_project_runtime_snapshots from public,anon,authenticated;
grant select,insert,delete on public.business_project_runtime_snapshots to costflow_business;
drop policy if exists costflow_business_runtime_snapshot on public.business_project_runtime_snapshots;
create policy costflow_business_runtime_snapshot on public.business_project_runtime_snapshots
  for all to costflow_business using(org_id='local') with check(org_id='local');
create index if not exists idx_business_project_runtime_unfinished
  on public.business_compute_jobs(job_type,status)
  where status in ('queued','leased','running','failed','dead','cancelled');
