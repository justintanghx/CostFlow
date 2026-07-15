-- Immutable, revision-bound project rollup snapshots for cloud cost summary.

create table if not exists public.business_project_rollup_snapshot_rows (
  output_revision bigint not null,
  org_id text not null,
  project_id text not null,
  values jsonb not null,
  created_at timestamptz not null default now(),
  primary key(output_revision, org_id, project_id)
);

create index if not exists business_project_rollup_snapshot_scope_idx
  on public.business_project_rollup_snapshot_rows(org_id, output_revision, project_id);

alter table public.business_project_rollup_outputs
  add column if not exists content_hash text not null default '';

alter table public.business_project_rollup_snapshot_rows enable row level security;

do $$
begin
  if exists (select 1 from pg_roles where rolname='anon') then
    revoke all privileges on table public.business_project_rollup_snapshot_rows from anon;
  end if;
  if exists (select 1 from pg_roles where rolname='authenticated') then
    revoke all privileges on table public.business_project_rollup_snapshot_rows
      from authenticated;
  end if;
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select, insert, delete on table public.business_project_rollup_snapshot_rows
      to costflow_business;
    grant select, insert on table public.business_project_rollup_outputs
      to costflow_business;
    drop policy if exists costflow_business_project_rollup_snapshots
      on public.business_project_rollup_snapshot_rows;
    create policy costflow_business_project_rollup_snapshots
      on public.business_project_rollup_snapshot_rows
      for all to costflow_business
      using (true)
      with check (true);
  end if;
end
$$;
