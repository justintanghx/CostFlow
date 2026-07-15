-- Revision-fenced changed-only Cost Code dictionary projection scans.

create table if not exists public.business_cost_code_projection_scan_outputs (
  job_id text primary key references business_compute_jobs(job_id) on delete cascade,
  output_revision bigint not null default 0,
  scanned_records integer not null default 0,
  changed_records integer not null default 0,
  affected_project_ids jsonb not null default '[]'::jsonb,
  candidate_revision bigint not null,
  candidate_hash text not null,
  master_revision bigint not null,
  master_hash text not null,
  rules_version text not null,
  superseded boolean not null default false,
  created_at timestamptz not null default now()
);

do $$
begin
  if exists (select 1 from pg_roles where rolname='anon') then
    revoke all privileges on table business_cost_code_projection_scan_outputs from anon;
  end if;
  if exists (select 1 from pg_roles where rolname='authenticated') then
    revoke all privileges on table business_cost_code_projection_scan_outputs from authenticated;
  end if;
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select,insert on business_cost_code_projection_scan_outputs to costflow_business;
  end if;
end
$$;
