-- Versions accompany transaction-scoped advisory guards. Missing candidate
-- identities are guarded too; zero denotes a dependency not written yet.
create table public.business_dependency_revisions (
  org_id text not null,
  scope_key text not null,
  revision bigint not null default 0,
  primary key(org_id,scope_key)
);
alter table public.business_dependency_revisions enable row level security;
revoke all on public.business_dependency_revisions from public,anon,authenticated;
grant select,insert,update,delete on public.business_dependency_revisions to costflow_business;
create policy costflow_dependency_scope on public.business_dependency_revisions
  for all to costflow_business using(org_id='local') with check(org_id='local');
