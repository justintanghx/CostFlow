-- Local candidate only; formal migration requires exact reviewed authorization.
-- Reuse existing durable import runs, source schedule receipts, tasks and financial proofs.
-- One narrow original source-identity table; one separate nondelete Berlyn owner relation/view.
-- No candidate-page, atomic-batch, source-head or private-freshness tables/functions.
-- Only new-object ACLs below; existing roles/default privileges and old tables are unchanged.
BEGIN;

create table public.business_api_entity_bindings (
  org_id text not null check(org_id='local'),
  entity_type text not null check(entity_type in ('project_master')),
  provider_key text not null check(provider_key ~ '^[0-9a-f]{64}$'),
  provider_identity jsonb not null,
  entity_id text not null,
  source_values jsonb not null default '{}',
  effective_values jsonb not null default '{}',
  manual_values jsonb not null default '{}',
  aliases jsonb not null default '[]',
  revision bigint not null default 1,
  api_created boolean,
  source_active boolean not null default true,
  suspended_by uuid,
  suspended_revision bigint,
  source_origin jsonb,
  constraint api_business_origin_bound check(
    source_origin is null or (jsonb_typeof(source_origin)='object'
      and octet_length(source_origin::text)<=2048)),
  primary key(org_id,entity_type,provider_key),
  unique(org_id,entity_type,entity_id)
);

alter table public.business_api_entity_bindings enable row level security;
revoke all on public.business_api_entity_bindings from public,anon,authenticated,service_role,costflow_business;
grant select,insert,update on public.business_api_entity_bindings to costflow_business;
create policy api_bindings_local on public.business_api_entity_bindings for all to costflow_business
  using(org_id='local') with check(org_id='local');

-- Original legacy-project ownership relation, without retiring either master.
-- This migration creates no mapping; reviewed publication registers it under
-- the existing organization dependency lock and advances normal input state.
create table public.cloud_legacy_project_owners (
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
  check (legacy_project_id<>canonical_project_id),
  foreign key (org_id,legacy_project_id)
    references public.cloud_project_master(org_id,project_id),
  foreign key (org_id,canonical_project_id)
    references public.cloud_project_master(org_id,project_id)
);
create index cloud_legacy_project_owners_active_idx
  on public.cloud_legacy_project_owners(org_id,canonical_project_id) where is_active;
alter table public.cloud_legacy_project_owners enable row level security;
revoke all on public.cloud_legacy_project_owners
  from public,anon,authenticated,service_role,costflow_business;
grant select,insert,update on public.cloud_legacy_project_owners to costflow_business;
create policy costflow_business_legacy_project_owners
  on public.cloud_legacy_project_owners for all to costflow_business
  using (org_id='local') with check (org_id='local');
create view public.business_project_source_owners as
  select org_id,legacy_project_id as project_id,
         canonical_project_id as resolved_project_id
  from public.cloud_legacy_project_owners where is_active;
revoke all on public.business_project_source_owners from public,anon,authenticated,service_role,costflow_business;
grant select on public.business_project_source_owners to costflow_business;

COMMIT;
