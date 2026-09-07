-- Successful generations reference terminal-job coverage once, instead of
-- repeating the same large array for every project and every displayed view.
create table public.business_project_terminal_coverage (
  org_id text not null,
  content_hash text not null check(length(content_hash)=64),
  job_ids jsonb not null check(jsonb_typeof(job_ids)='array'),
  primary key(org_id,content_hash)
);
alter table public.business_project_terminal_coverage enable row level security;
revoke all on public.business_project_terminal_coverage from public,anon,authenticated;
grant select,insert on public.business_project_terminal_coverage to costflow_business;
create policy costflow_project_terminal_coverage on public.business_project_terminal_coverage
  for all to costflow_business using(org_id='local') with check(org_id='local');

alter table public.business_project_runtime_snapshots add column terminal_coverage_hash text;
insert into public.business_project_terminal_coverage(org_id,content_hash,job_ids)
  select distinct org_id,encode(sha256(convert_to(included_terminal_jobs::text,'UTF8')),'hex'),included_terminal_jobs
  from public.business_project_runtime_snapshots;
update public.business_project_runtime_snapshots
  set terminal_coverage_hash=encode(sha256(convert_to(included_terminal_jobs::text,'UTF8')),'hex');
alter table public.business_project_runtime_snapshots
  add constraint project_runtime_terminal_coverage_fk foreign key(org_id,terminal_coverage_hash)
    references public.business_project_terminal_coverage(org_id,content_hash);
-- The legacy column stays structurally available to the verified rollback.
-- Only after every reference is protected by its FK is duplicate data removed.
update public.business_project_runtime_snapshots set included_terminal_jobs='[]'::jsonb;
