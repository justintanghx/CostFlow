-- Source project identities are separate from the standard project-name library.
-- The relation key is stable across reimports; canonical ownership is a reversible
-- read-side association, never a rewrite of source history or manual values.
create table if not exists public.cloud_provisional_project_names (
  org_id text not null,
  project_id text not null,
  source_project_name text not null,
  resolved_project_id text not null default '',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  revision integer not null default 1,
  primary key (org_id, project_id),
  check (project_id like 'raw-project:%'),
  check (btrim(source_project_name) <> '')
);
create index if not exists cloud_provisional_project_names_resolved_idx
  on public.cloud_provisional_project_names(org_id, resolved_project_id);
alter table public.cloud_provisional_project_names enable row level security;
do $$ begin
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select, insert, update on public.cloud_provisional_project_names to costflow_business;
    drop policy if exists costflow_business_provisional_names on public.cloud_provisional_project_names;
    create policy costflow_business_provisional_names on public.cloud_provisional_project_names
      for all to costflow_business using (org_id='local') with check (org_id='local');
  end if;
end $$;

create or replace view public.business_project_catalog as
  select p.org_id,p.project_id,p.project_number,p.project_name,
         p.raw_json::jsonb as raw_json,p.revision,p.is_deleted
  from public.cloud_project_master p
  union all
  select source.org_id,source.project_id,''::text as project_number,
         source.source_project_name as project_name,
         jsonb_build_object('source_project_name',source.source_project_name,
                            'identity_state','provisional') as raw_json,
         source.revision,0 as is_deleted
  from public.cloud_provisional_project_names source
  where source.resolved_project_id='';
do $$ begin
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select on public.business_project_catalog to costflow_business;
  end if;
end $$;
