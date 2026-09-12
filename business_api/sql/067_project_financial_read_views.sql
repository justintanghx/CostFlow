-- Compatible read layer: old immutable snapshots remain available by revision.
alter table public.business_project_rollup_outputs add column storage_schema text not null default 'legacy'
  check(storage_schema in ('legacy','project_versions.v1'));
create view public.business_project_financial_snapshot_read with (security_invoker=true) as
select publication.output_revision,publication.org_id,publication.project_id,version.values,
       version.created_at,version.input_proof,version.input_hash
from public.business_project_financial_publications publication
join public.business_project_financial_versions version using(org_id,project_id,financial_revision)
join public.business_project_rollup_outputs output using(output_revision)
where output.storage_schema='project_versions.v1'
union all
select snapshot.output_revision,snapshot.org_id,snapshot.project_id,snapshot.values,
       snapshot.created_at,snapshot.input_proof,snapshot.input_hash
from public.business_project_rollup_snapshot_rows snapshot
where not exists(select 1 from public.business_project_rollup_outputs output
  where output.output_revision=snapshot.output_revision and output.storage_schema='project_versions.v1');
create view public.business_project_financial_current_read with (security_invoker=true) as
select snapshot.org_id,snapshot.project_id,snapshot.values,snapshot.output_revision,snapshot.created_at as updated_at
from public.business_project_financial_snapshot_read snapshot
join public.business_project_rollup_outputs output using(output_revision)
where output.storage_schema='project_versions.v1'
  and output.output_revision=(select max(output_revision) from public.business_project_rollup_outputs)
union all
select current.org_id,current.project_id,current.values,current.output_revision,current.updated_at
from public.business_project_rollup_rows current
where not exists(select 1 from public.business_project_rollup_outputs output
  where output.storage_schema='project_versions.v1'
    and output.output_revision=(select max(output_revision) from public.business_project_rollup_outputs));
revoke all on public.business_project_financial_snapshot_read,public.business_project_financial_current_read
  from public,anon,authenticated;
grant select on public.business_project_financial_snapshot_read,public.business_project_financial_current_read to costflow_business;
