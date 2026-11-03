-- Additive identity bridge for old project-master relation keys. No rows are
-- moved or merged by this migration; activation needs a separate verified
-- financial publication in the same transaction.
create table if not exists public.cloud_legacy_project_owners (
  org_id text not null check (org_id='local'),
  legacy_project_id text not null check (btrim(legacy_project_id)<>''
                                    and legacy_project_id not like 'raw-project:%'),
  canonical_project_id text not null check (btrim(canonical_project_id)<>''),
  is_active boolean not null default false,
  source_name text not null check (btrim(source_name)<>''),
  source_master_revision bigint not null check (source_master_revision>0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  revision bigint not null default 1,
  primary key (org_id,legacy_project_id),
  check (legacy_project_id<>canonical_project_id)
);
create index if not exists cloud_legacy_project_owners_active_idx
  on public.cloud_legacy_project_owners(org_id,canonical_project_id)
  where is_active;
alter table public.cloud_legacy_project_owners enable row level security;
do $$ begin
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select,insert,update on public.cloud_legacy_project_owners to costflow_business;
    drop policy if exists costflow_business_legacy_project_owners
      on public.cloud_legacy_project_owners;
    create policy costflow_business_legacy_project_owners
      on public.cloud_legacy_project_owners for all to costflow_business
      using (org_id='local') with check (org_id='local');
  end if;
end $$;

-- Readers of financial source relations use one ownership contract. The old
-- provisional table and its raw-project-only constraint remain unchanged.
create or replace view public.business_project_source_owners as
  select provisional.org_id,provisional.project_id,
         coalesce(legacy.canonical_project_id,provisional.resolved_project_id)
           as resolved_project_id
  from public.cloud_provisional_project_names provisional
  left join public.cloud_legacy_project_owners legacy
    on legacy.org_id=provisional.org_id
   and legacy.legacy_project_id=provisional.resolved_project_id
   and legacy.is_active
  where provisional.resolved_project_id<>''
  union all
  select org_id,legacy_project_id as project_id,
         canonical_project_id as resolved_project_id
  from public.cloud_legacy_project_owners where is_active;
do $$ begin
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select on public.business_project_source_owners to costflow_business;
  end if;
end $$;
