-- Immutable, small presentation overlays preserve note history without
-- creating another copy of the project's financial facts.
create table public.business_project_financial_presentations (
  org_id text not null,
  content_hash text not null check(content_hash ~ '^[0-9a-f]{64}$'),
  values jsonb not null check(jsonb_typeof(values)='object'),
  primary key(org_id,content_hash)
);
alter table public.business_project_financial_presentations enable row level security;
revoke all on public.business_project_financial_presentations from public,anon,authenticated;
revoke update,delete,truncate on public.business_project_financial_presentations from costflow_business;
grant select,insert on public.business_project_financial_presentations to costflow_business;
create policy financial_presentations_local on public.business_project_financial_presentations
  for all to costflow_business using(org_id='local') with check(org_id='local');
alter table public.business_project_financial_publications add column presentation_hash text;
alter table public.business_project_financial_publications add foreign key(org_id,presentation_hash)
  references public.business_project_financial_presentations(org_id,content_hash);

create function public.business_project_financial_display(body jsonb, presentation jsonb)
returns jsonb language sql immutable parallel safe as $$
  select case when presentation is null then body else
    (body - 'summary_pending_cost_note') || coalesce(presentation->'summary','{}'::jsonb)
    || case when jsonb_typeof(body->'financial_by_cost_code')='array' then
      jsonb_build_object('financial_by_cost_code',coalesce((
        select jsonb_agg((fact.value - array['pending_remark','pending_remark_override_value',
          'pending_remark_override_revision'])
          || coalesce(presentation->'cost_codes'->((fact.position-1)::text),'{}'::jsonb)
          order by fact.position)
        from jsonb_array_elements(body->'financial_by_cost_code') with ordinality fact(value,position)
      ),'[]'::jsonb)) else '{}'::jsonb end
    end
$$;
revoke all on function public.business_project_financial_display(jsonb,jsonb) from public,anon,authenticated;
grant execute on function public.business_project_financial_display(jsonb,jsonb) to costflow_business;

create or replace view public.business_project_financial_snapshot_read with (security_invoker=true) as
select publication.output_revision,publication.org_id,publication.project_id,
       public.business_project_financial_display(version.values,presentation.values) as values,
       version.created_at,coalesce(seal.input_proof,version.input_proof) as input_proof,
       coalesce(publication.input_hash,version.input_hash) as input_hash
from public.business_project_financial_publications publication
join public.business_project_financial_versions version using(org_id,project_id,financial_revision)
left join public.business_project_financial_presentations presentation
  on presentation.org_id=publication.org_id and presentation.content_hash=publication.presentation_hash
left join public.business_project_financial_seals seal on seal.org_id=publication.org_id and seal.input_hash=publication.input_hash
join public.business_project_rollup_outputs output using(output_revision)
where output.storage_schema='project_versions.v1'
union all
select snapshot.output_revision,snapshot.org_id,snapshot.project_id,snapshot.values,
       snapshot.created_at,snapshot.input_proof,snapshot.input_hash
from public.business_project_rollup_snapshot_rows snapshot
where not exists(select 1 from public.business_project_rollup_outputs output
  where output.output_revision=snapshot.output_revision and output.storage_schema='project_versions.v1');
