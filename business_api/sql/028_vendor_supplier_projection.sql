-- Typed vendor resolution and supplier rollup projections.

insert into business_projection_revisions(projection_key, revision)
values('vendor_resolution', 0)
on conflict(projection_key) do nothing;

insert into business_projection_revisions(projection_key, revision)
values('supplier_rollup', 0)
on conflict(projection_key) do nothing;

create table if not exists public.business_vendor_resolution_rows (
  org_id text not null,
  source_key text not null,
  record_key text not null,
  record_id bigint not null,
  raw_payee text not null default '',
  recognized_vendor_id text not null default '',
  vendor_number text not null default '',
  recognized_vendor_name text not null default '',
  recognized_vendor_state text not null default 'unmatched',
  recognized_vendor_method text not null default '',
  recognized_vendor_score double precision not null default 0,
  is_user_override boolean not null default false,
  source_batch_id text not null default '',
  flow_output_revision bigint not null,
  output_revision bigint not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key(org_id, source_key, record_key)
);

create index if not exists business_vendor_resolution_rows_record_idx
  on public.business_vendor_resolution_rows(org_id, record_id);
create index if not exists business_vendor_resolution_rows_revision_idx
  on public.business_vendor_resolution_rows(output_revision, source_key, record_key);

create table if not exists public.business_vendor_resolution_outputs (
  output_revision bigint primary key,
  job_id text not null unique,
  job_type text not null check(job_type = 'rebuild_vendor_resolution'),
  source_key text not null default '',
  source_batch_id text not null default '',
  row_count integer not null default 0,
  flow_output_revision bigint not null,
  created_at timestamptz not null default now()
);

create table if not exists public.business_supplier_rollup_rows (
  org_id text not null,
  project_id text not null default '',
  group_key text not null,
  section text not null,
  vendor_id text not null default '',
  vendor_number text not null default '',
  vendor_name text not null default '',
  vendor_scope_of_work text not null default '',
  is_master boolean not null default false,
  is_unmatched boolean not null default false,
  flow_count integer not null default 0,
  split_amount numeric not null default 0,
  vendor_resolution_revision bigint not null,
  leaf_output_revision bigint not null,
  output_revision bigint not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key(org_id, project_id, group_key)
);

create index if not exists business_supplier_rollup_rows_scope_idx
  on public.business_supplier_rollup_rows(org_id, project_id, group_key);
create index if not exists business_supplier_rollup_rows_revision_idx
  on public.business_supplier_rollup_rows(output_revision, project_id, group_key);

create table if not exists public.business_supplier_rollup_outputs (
  output_revision bigint primary key,
  job_id text not null unique,
  job_type text not null check(job_type = 'recalculate_supplier_rollups'),
  project_ids jsonb not null default '[]'::jsonb,
  row_count integer not null default 0,
  vendor_resolution_revision bigint not null,
  leaf_output_revision bigint not null,
  created_at timestamptz not null default now()
);

do $$
declare
  role_name text;
  table_name text;
  projection_tables text[] := array[
    'business_vendor_resolution_rows',
    'business_vendor_resolution_outputs',
    'business_supplier_rollup_rows',
    'business_supplier_rollup_outputs'
  ];
begin
  foreach role_name in array array['anon', 'authenticated'] loop
    if exists (select 1 from pg_roles where rolname=role_name) then
      foreach table_name in array projection_tables loop
        execute format(
          'revoke all privileges on table public.%I from %I',
          table_name,
          role_name
        );
      end loop;
    end if;
  end loop;
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select, insert, update, delete on
      business_vendor_resolution_rows,
      business_vendor_resolution_outputs,
      business_supplier_rollup_rows,
      business_supplier_rollup_outputs
    to costflow_business;
  end if;
end
$$;
