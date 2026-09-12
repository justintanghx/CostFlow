-- A proof-only refresh must not duplicate an unchanged financial version.
create table public.business_project_financial_seals (
  org_id text not null,
  input_hash text not null check(input_hash ~ '^[0-9a-f]{64}$'),
  input_proof jsonb not null check(jsonb_typeof(input_proof)='object'),
  primary key(org_id,input_hash)
);
alter table public.business_project_financial_seals enable row level security;
revoke all on public.business_project_financial_seals from public,anon,authenticated;
revoke update,delete,truncate on public.business_project_financial_seals from costflow_business;
grant select,insert on public.business_project_financial_seals to costflow_business;
create policy financial_seals_local on public.business_project_financial_seals
  for all to costflow_business using(org_id='local') with check(org_id='local');
alter table public.business_project_financial_publications add column input_hash text;
alter table public.business_project_financial_publications add foreign key(org_id,input_hash)
  references public.business_project_financial_seals(org_id,input_hash);
create or replace view public.business_project_financial_snapshot_read with (security_invoker=true) as
select publication.output_revision,publication.org_id,publication.project_id,version.values,
       version.created_at,coalesce(seal.input_proof,version.input_proof) as input_proof,
       coalesce(publication.input_hash,version.input_hash) as input_hash
from public.business_project_financial_publications publication
join public.business_project_financial_versions version using(org_id,project_id,financial_revision)
left join public.business_project_financial_seals seal on seal.org_id=publication.org_id and seal.input_hash=publication.input_hash
join public.business_project_rollup_outputs output using(output_revision)
where output.storage_schema='project_versions.v1'
union all
select snapshot.output_revision,snapshot.org_id,snapshot.project_id,snapshot.values,
       snapshot.created_at,snapshot.input_proof,snapshot.input_hash
from public.business_project_rollup_snapshot_rows snapshot
where not exists(select 1 from public.business_project_rollup_outputs output
  where output.output_revision=snapshot.output_revision and output.storage_schema='project_versions.v1');
