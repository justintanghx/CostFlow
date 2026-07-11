-- Typed persisted output for the project cost-summary rollup worker.

insert into business_projection_revisions(projection_key, revision)
values('project_rollup', 0)
on conflict(projection_key) do nothing;

create table if not exists public.business_project_rollup_rows (
  org_id text not null,
  project_id text not null,
  values jsonb not null,
  output_revision bigint not null,
  updated_at timestamptz not null default now(),
  primary key(org_id, project_id)
);

create index if not exists business_project_rollup_rows_revision_idx
  on public.business_project_rollup_rows(output_revision, project_id);

create table if not exists public.business_project_rollup_outputs (
  output_revision bigint primary key,
  job_id text not null unique,
  job_type text not null check(job_type = 'recalculate_project_rollups'),
  project_ids jsonb not null default '[]'::jsonb,
  row_count integer not null default 0,
  created_at timestamptz not null default now()
);

do $$
declare
  role_name text;
  table_name text;
  projection_tables text[] := array[
    'business_project_rollup_rows',
    'business_project_rollup_outputs'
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
      business_project_rollup_rows,
      business_project_rollup_outputs
    to costflow_business;
  end if;
end
$$;
