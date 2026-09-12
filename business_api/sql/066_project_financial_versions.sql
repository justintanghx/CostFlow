-- Add independent immutable financial versions before switching publishers.
-- No backfill or changes to historical snapshot values are performed here.
create table public.business_project_financial_versions (
  org_id text not null,
  project_id text not null,
  financial_revision bigint not null check(financial_revision>0),
  values jsonb not null check(jsonb_typeof(values)='object'),
  input_proof jsonb,
  input_hash text,
  content_hash text not null check(content_hash ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now(),
  primary key(org_id,project_id,financial_revision),
  check ((input_proof is null and input_hash is null) or
         (input_proof is not null and jsonb_typeof(input_proof)='object'
          and input_hash is not null and input_hash ~ '^[0-9a-f]{64}$'))
);
create table public.business_project_financial_heads (
  org_id text not null,
  project_id text not null,
  financial_revision bigint not null,
  primary key(org_id,project_id),
  foreign key(org_id,project_id,financial_revision)
    references public.business_project_financial_versions(org_id,project_id,financial_revision)
);
create table public.business_project_financial_publications (
  org_id text not null,
  output_revision bigint not null check(output_revision>0),
  project_id text not null,
  financial_revision bigint not null,
  primary key(org_id,output_revision,project_id),
  foreign key(org_id,project_id,financial_revision)
    references public.business_project_financial_versions(org_id,project_id,financial_revision)
);
alter table public.business_project_financial_versions enable row level security;
alter table public.business_project_financial_heads enable row level security;
alter table public.business_project_financial_publications enable row level security;
revoke all on public.business_project_financial_versions,public.business_project_financial_heads,
  public.business_project_financial_publications from public,anon,authenticated;
revoke update,delete,truncate on public.business_project_financial_versions,public.business_project_financial_publications from costflow_business;
grant select,insert on public.business_project_financial_versions,public.business_project_financial_publications to costflow_business;
grant select,insert,update,delete on public.business_project_financial_heads to costflow_business;
create policy financial_versions_local on public.business_project_financial_versions
  for all to costflow_business using(org_id='local') with check(org_id='local');
create policy financial_heads_local on public.business_project_financial_heads
  for all to costflow_business using(org_id='local') with check(org_id='local');
create policy financial_publications_local on public.business_project_financial_publications
  for all to costflow_business using(org_id='local') with check(org_id='local');
