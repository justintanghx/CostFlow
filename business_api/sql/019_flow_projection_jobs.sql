-- Durable leased execution and authoritative output for rebuild_split_rows.
alter table business_compute_jobs add column if not exists lease_owner text;
alter table business_compute_jobs add column if not exists lease_token text;
alter table business_compute_jobs add column if not exists lease_expires_at timestamptz;
alter table business_compute_jobs add column if not exists heartbeat_at timestamptz;
alter table business_compute_jobs add column if not exists started_at timestamptz;
alter table business_compute_jobs add column if not exists not_before timestamptz not null default now();
alter table business_compute_jobs add column if not exists max_attempts integer not null default 3;
alter table business_compute_jobs add column if not exists output_revision bigint;
alter table business_compute_jobs add column if not exists output_detail jsonb not null default '{}'::jsonb;

create index if not exists idx_business_compute_jobs_ready_lease
  on business_compute_jobs(job_type, status, not_before, lease_expires_at, created_at);

create table if not exists business_projection_revisions (
  projection_key text primary key,
  revision bigint not null,
  updated_at timestamptz not null default now()
);

insert into business_projection_revisions(projection_key, revision)
values('flow', 0)
on conflict(projection_key) do nothing;

create table if not exists business_flow_projection_rows (
  org_id text not null,
  source_key text not null,
  record_key text not null,
  recognized_project_id text not null default '',
  recognized_cost_code text not null default '',
  split_amount numeric not null default 0,
  source_batch_id text not null default '',
  output_revision bigint not null,
  raw_json jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key(org_id, source_key, record_key)
);

create table if not exists business_flow_projection_rollups (
  org_id text not null,
  source_key text not null,
  recognized_project_id text not null default '',
  split_amount numeric not null default 0,
  row_count integer not null default 0,
  output_revision bigint not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key(org_id, source_key, recognized_project_id)
);

create table if not exists business_flow_projection_outputs (
  output_revision bigint primary key,
  source_key text not null default '',
  source_batch_id text not null default '',
  detail_rows integer not null default 0,
  rollup_rows integer not null default 0,
  created_at timestamptz not null default now()
);

do $$
declare
  role_name text;
  table_name text;
  projection_tables text[] := array[
    'business_projection_revisions',
    'business_flow_projection_rows',
    'business_flow_projection_rollups',
    'business_flow_projection_outputs'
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
    grant select, insert, update, delete on business_projection_revisions,
      business_flow_projection_rows, business_flow_projection_rollups,
      business_flow_projection_outputs to costflow_business;
  end if;
end
$$;
