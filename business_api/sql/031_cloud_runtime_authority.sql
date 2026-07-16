-- CostFlow 2.2.2: granular revisions, durable events and source snapshot manifests.
-- Additive/idempotent. Apply after 030_business_runtime_write_contract.sql.

alter table if exists public.cloud_sessions
  add column if not exists login_at timestamptz not null default now();

alter table if exists public.business_revisions
  add column if not exists revision_scope text not null default 'row';
alter table if exists public.business_revisions
  add column if not exists entity_type text not null default '';
alter table if exists public.business_revisions
  add column if not exists entity_id text not null default '';
alter table if exists public.business_revisions
  add column if not exists field_key text not null default '';
alter table if exists public.business_revisions
  add column if not exists current_value jsonb;
alter table if exists public.business_revisions
  add column if not exists modified_by text not null default '';
alter table if exists public.business_revisions
  add column if not exists modified_at timestamptz not null default now();
alter table if exists public.business_revisions
  add column if not exists content_hash text not null default '';

alter table if exists public.business_mutations
  add column if not exists expected_revision bigint;
alter table if exists public.business_mutations
  add column if not exists revision_scope text not null default 'row';
alter table if exists public.business_mutations
  add column if not exists field_key text not null default '';

alter table if exists public.business_compute_jobs
  add column if not exists idempotency_key text not null default '';
alter table if exists public.business_compute_jobs
  add column if not exists request_scope jsonb not null default '{}'::jsonb;
alter table if exists public.business_compute_jobs
  add column if not exists request_payload jsonb not null default '{}'::jsonb;
alter table if exists public.business_compute_jobs
  add column if not exists client_job_id text not null default '';
create unique index if not exists idx_business_compute_jobs_idempotency
  on public.business_compute_jobs(idempotency_key)
  where idempotency_key <> '';

alter table if exists public.source_transactions
  add column if not exists org_id text not null default 'local';
alter table if exists public.source_transactions
  add column if not exists revision bigint not null default 1;
alter table if exists public.source_transactions
  add column if not exists is_deleted integer not null default 0;
alter table if exists public.source_transactions
  add column if not exists deleted_at timestamptz;

alter table if exists public.source_import_batches
  add column if not exists org_id text not null default 'local';
alter table if exists public.source_import_batches
  add column if not exists revision bigint not null default 1;
alter table if exists public.source_import_batches
  add column if not exists is_deleted integer not null default 0;
alter table if exists public.source_import_batches
  add column if not exists deleted_at timestamptz;

-- Retained desktop edits and per-account presentation preferences are direct
-- cloud mutations in 2.2.2.  Legacy imported tables keep their original keys;
-- these additive columns supply server revisions and tombstones.
alter table if exists public.cell_state
  add column if not exists org_id text not null default 'local';
alter table if exists public.cell_state
  add column if not exists revision bigint not null default 1;
alter table if exists public.cell_state
  add column if not exists is_deleted integer not null default 0;
alter table if exists public.cell_state
  add column if not exists deleted_at timestamptz;
alter table if exists public.cell_state
  add column if not exists raw_json text;

create table if not exists public.split_rows (
  row_id text not null,
  record_id bigint not null,
  record_key text not null default '',
  parent_row_id text,
  level integer not null,
  sort_order integer not null,
  project_name text,
  cost_code text,
  split_amount double precision,
  split_basis text,
  warning_flags text,
  is_user_modified integer not null default 0,
  updated_at double precision not null default 0,
  recognized_project_id text not null default '',
  recognized_project_state text not null default '',
  recognized_project_name text not null default '',
  recognized_cost_code text not null default '',
  recognized_cost_code_state text not null default '',
  recognized_cost_code_desc text not null default '',
  org_id text not null default 'local',
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at timestamptz,
  raw_json text,
  primary key (org_id, row_id)
);
alter table if exists public.split_rows
  add column if not exists org_id text not null default 'local';
alter table if exists public.split_rows
  add column if not exists revision bigint not null default 1;
alter table if exists public.split_rows
  add column if not exists is_deleted integer not null default 0;
alter table if exists public.split_rows
  add column if not exists deleted_at timestamptz;
alter table if exists public.split_rows
  add column if not exists raw_json text;
alter table if exists public.split_rows
  add column if not exists record_key text not null default '';
create index if not exists idx_split_rows_record_key
  on public.split_rows(org_id, record_key, sort_order);

create table if not exists public.business_change_events (
  event_sequence bigserial primary key,
  event_id text not null unique,
  org_id text not null default 'local',
  scope_key text not null,
  audit_id text not null,
  operation_id text not null,
  diagnostics_id text not null,
  operation text not null,
  entity_type text not null,
  entity_id text not null default '',
  field_key text not null default '',
  revision_scope text not null,
  revision bigint not null,
  actor_id text not null,
  actor_display_name text not null default '',
  authoritative_result jsonb not null default '{}'::jsonb,
  content_hash text not null,
  is_deleted boolean not null default false,
  created_at timestamptz not null default now()
);

create index if not exists idx_business_change_events_scope_sequence
  on public.business_change_events(scope_key, event_sequence);
create index if not exists idx_business_change_events_created
  on public.business_change_events(created_at);

create table if not exists public.business_source_snapshot_manifests (
  source_key text primary key,
  revision bigint not null,
  content_hash text not null,
  row_count bigint not null,
  source_batch_id text not null,
  generated_at timestamptz not null default now()
);

-- Existing production source rows predate the manifest contract.  Backfill one
-- deterministic revision boundary per source before the v2 reader is enabled;
-- later imports replace these rows transactionally with the canonical SHA-256.
with active_sources as (
  select
    source_key,
    greatest(coalesce(max(revision), 0), 1) as revision,
    count(*)::bigint as row_count,
    coalesce(max(nullif(source_batch_id, '')), 'legacy-backfill') as source_batch_id,
    greatest(coalesce(max(imported_at), 0), coalesce(max(updated_at), 0), 0) as generated_epoch,
    string_agg(
      record_key || chr(31) || revision::text || chr(31) || coalesce(raw_json::text, '{}'),
      chr(30)
      order by record_key
    ) as canonical_rows
  from public.source_transactions
  where coalesce(is_deleted, 0) = 0
  group by source_key
)
insert into public.business_source_snapshot_manifests(
  source_key, revision, content_hash, row_count, source_batch_id, generated_at
)
select
  source_key,
  revision,
  md5(canonical_rows) || md5('costflow:' || canonical_rows),
  row_count,
  source_batch_id,
  to_timestamp(generated_epoch)
from active_sources
on conflict(source_key) do nothing;

-- Final 2.2.2 cloud-authority targets.  These preserve every durable column
-- from the legacy SQLite sources while adding only the scope/tombstone fields
-- required by the shared server write contract.
create table if not exists public.business_source_metadata (
  source_key text primary key,
  org_id text not null default 'local',
  updated_at double precision not null default 0,
  status text not null default '',
  detail text not null default '',
  excel_path text not null default '',
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at timestamptz
);
alter table if exists public.business_source_metadata
  add column if not exists org_id text not null default 'local';
insert into public.business_source_metadata(source_key, updated_at, status, detail, excel_path)
select source_key, updated_at, status, detail, excel_path
from public.data_source_meta
on conflict(source_key) do update set
  updated_at = excluded.updated_at,
  status = excluded.status,
  detail = excluded.detail,
  excel_path = excluded.excel_path;

create table if not exists public.cloud_knowledge_base_entries (
  org_id text not null default 'local',
  id bigint not null,
  title text,
  content text not null,
  tags text,
  embedding bytea,
  embed_model text,
  author text,
  created_at double precision not null,
  updated_at double precision not null,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at timestamptz,
  primary key (org_id, id)
);

create table if not exists public.cloud_reconciliation_results (
  org_id text not null default 'local',
  record_id bigint not null,
  status text not null,
  confidence double precision,
  payload text not null,
  source_file text,
  updated_at double precision not null,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at timestamptz,
  primary key (org_id, record_id)
);

create table if not exists public.ai_cost_analysis (
  id text primary key,
  org_id text not null default 'local',
  record_id bigint,
  project_id text,
  status text,
  reported_total double precision,
  rows_json text,
  advice text,
  warnings_json text,
  created_by text,
  created_at text,
  updated_at text,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at text,
  content_hash text,
  raw_json text
);
alter table if exists public.ai_cost_analysis
  add column if not exists content_hash text;

create table if not exists public.cloud_source_version_records (
  org_id text not null,
  source_key text not null,
  version_id text not null,
  source_updated_at text,
  artifact_name text,
  artifact_hash text,
  row_count bigint,
  insert_count bigint,
  update_count bigint,
  delete_or_missing_count bigint,
  row_fingerprint_hash text,
  created_by text,
  created_at text,
  updated_at text,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at text,
  raw_json text,
  primary key (org_id, source_key, version_id)
);
create index if not exists idx_cloud_source_version_records_source
  on public.cloud_source_version_records(org_id, source_key, created_at);

create table if not exists public.cloud_source_import_versions (
  org_id text not null,
  source_key text not null,
  version_id text not null,
  client_id text not null,
  imported_at text,
  affected_record_keys text,
  rollback_payload_ref text,
  created_at text,
  updated_at text,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at text,
  raw_json text,
  primary key (org_id, source_key, version_id, client_id)
);
create index if not exists idx_cloud_source_import_versions_source
  on public.cloud_source_import_versions(org_id, source_key, imported_at);

-- Operator-only cutover rollback ledger.  No Business API route or service-role
-- grant exposes these before-images to desktop users.
create table if not exists public.business_cutover_runs (
  cutover_run_id text primary key,
  source_manifest_hash text not null,
  source_authority text not null,
  status text not null check (status in ('prepared','applying','committed','rolled_back','failed')),
  started_at timestamptz not null default now(),
  committed_at timestamptz,
  rolled_back_at timestamptz,
  operator_identity text not null,
  detail jsonb not null default '{}'::jsonb
);

create table if not exists public.business_cutover_before_images (
  journal_sequence bigserial primary key,
  cutover_run_id text not null references public.business_cutover_runs(cutover_run_id),
  target_table text not null,
  target_primary_key jsonb not null,
  action text not null check (action in ('insert','update','tombstone')),
  before_image jsonb,
  before_content_hash text not null default '',
  applied_content_hash text not null default '',
  recorded_at timestamptz not null default now(),
  restored_at timestamptz,
  unique (cutover_run_id, target_table, target_primary_key)
);
alter table if exists public.business_cutover_before_images
  add column if not exists applied_content_hash text not null default '';
create index if not exists idx_business_cutover_before_images_run
  on public.business_cutover_before_images(cutover_run_id, journal_sequence);

create table if not exists public.business_source_fingerprint_rows (
  org_id text not null default 'local',
  source_key text not null,
  record_key text not null,
  row_fingerprint text not null,
  output_revision bigint not null,
  updated_at timestamptz not null default now(),
  primary key (org_id, source_key, record_key)
);

create table if not exists public.business_source_fingerprint_outputs (
  output_revision bigint not null,
  job_id text primary key,
  job_type text not null,
  source_key text not null default '',
  source_batch_id text not null default '',
  row_count bigint not null,
  created_at timestamptz not null default now(),
  unique (source_key, output_revision)
);

create table if not exists public.business_contract_rollup_rows (
  org_id text not null default 'local',
  contract_id text not null,
  project_id text not null default '',
  values jsonb not null default '{}'::jsonb,
  output_revision bigint not null,
  updated_at timestamptz not null default now(),
  primary key (org_id, contract_id)
);
create index if not exists idx_business_contract_rollup_project
  on public.business_contract_rollup_rows(output_revision, project_id);

create table if not exists public.business_contract_rollup_outputs (
  output_revision bigint primary key,
  job_id text not null unique,
  job_type text not null,
  project_ids jsonb not null default '[]'::jsonb,
  row_count bigint not null,
  created_at timestamptz not null default now()
);

create table if not exists public.business_report_capture_outputs (
  output_revision bigint primary key,
  job_id text not null unique,
  job_type text not null,
  project_ids jsonb not null default '[]'::jsonb,
  row_count bigint not null,
  created_at timestamptz not null default now()
);

create table if not exists public.business_ai_analysis_apply_outputs (
  job_id text primary key,
  analysis_id text not null,
  analysis_revision bigint not null,
  record_id bigint not null,
  output_revision bigint not null,
  row_count bigint not null,
  event_sequences jsonb not null default '[]'::jsonb,
  content_hash text not null,
  created_at timestamptz not null default now()
);
create unique index if not exists idx_business_ai_analysis_apply_output_revision
  on public.business_ai_analysis_apply_outputs(output_revision, job_id);

create table if not exists public.cloud_cost_snapshots (
  id text primary key,
  org_id text not null,
  project_id text,
  label text,
  snapshot_json text,
  budget_version_id text,
  author text,
  total_budget double precision,
  total_dynamic double precision,
  created_at text,
  updated_at text,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at text,
  raw_json text,
  content_hash text
);
create index if not exists idx_cloud_cost_snapshots_proj
  on public.cloud_cost_snapshots(org_id, project_id, is_deleted);
alter table if exists public.cloud_cost_snapshots
  add column if not exists content_hash text;
alter table if exists public.cloud_cost_snapshots
  add column if not exists revision bigint not null default 1;
alter table if exists public.cloud_cost_snapshots
  add column if not exists is_deleted integer not null default 0;
alter table if exists public.cloud_cost_snapshots
  add column if not exists deleted_at text;

-- These three durable authorities existed only in the retired desktop SQLite
-- schema before 2.2.2.  The cutover policy names them explicitly, so a fresh
-- approved PostgreSQL migration chain must create them rather than relying on
-- an accidental production-side table.
create table if not exists public.cloud_report_definitions (
  id text primary key,
  org_id text not null,
  report_type text,
  definition_json text,
  created_at text,
  created_by text,
  updated_at text,
  updated_by text,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at text,
  raw_json text
);

create table if not exists public.cloud_report_revision_versions (
  id text primary key,
  org_id text not null,
  report_version_id text,
  revision_label text,
  created_at text,
  created_by text,
  updated_at text,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at text,
  raw_json text
);
create index if not exists idx_cloud_report_revision_versions_org
  on public.cloud_report_revision_versions(org_id, is_deleted);

create table if not exists public.cloud_report_snapshots (
  id text primary key,
  org_id text not null,
  report_revision_id text,
  snapshot_json text,
  created_at text,
  created_by text,
  updated_at text,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at text,
  raw_json text
);
create index if not exists idx_cloud_report_snapshots_org
  on public.cloud_report_snapshots(org_id, is_deleted);

create table if not exists public.cloud_labor_recognition_rules (
  id text primary key,
  org_id text not null,
  rule_json text,
  created_at text,
  created_by text,
  updated_at text,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at text,
  raw_json text
);

create table if not exists public.cloud_labor_entries (
  id text primary key,
  org_id text not null,
  project_id text,
  worker_name text,
  labor_trade text,
  labor_total_hours double precision,
  labor_total_cost double precision,
  labor_state text,
  labor_confidence double precision,
  source_request_no text,
  created_at text,
  updated_at text,
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at text,
  raw_json text
);

create or replace function public.prune_business_change_events(
  p_before timestamptz default now() - interval '180 days'
) returns bigint
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  removed bigint;
begin
  delete from public.business_change_events where created_at < p_before;
  get diagnostics removed = row_count;
  return removed;
end;
$$;

do $$
declare
  target text;
begin
  if exists (select 1 from pg_roles where rolname = 'costflow_business') then
    grant select, insert on public.business_change_events to costflow_business;
    grant usage, select on sequence public.business_change_events_event_sequence_seq
      to costflow_business;
    grant select, insert, update on public.business_source_snapshot_manifests
      to costflow_business;
    grant select, insert, update on public.source_transactions, public.split_rows
      to costflow_business;
    revoke delete on public.source_transactions, public.split_rows from costflow_business;
    grant select on public.cloud_project_master, public.cloud_cost_code_dict
      to costflow_business;
    foreach target in array array[
      'business_source_metadata',
      'cell_state',
      'cloud_user_column_preferences',
      'cloud_knowledge_base_entries',
      'cloud_reconciliation_results',
      'ai_cost_analysis',
      'cloud_source_version_records',
      'cloud_source_import_versions',
      'cloud_cost_snapshots',
      'cloud_report_definitions',
      'cloud_report_revision_versions',
      'cloud_report_snapshots',
      'cloud_labor_recognition_rules',
      'cloud_labor_entries',
      'business_source_fingerprint_rows',
      'business_source_fingerprint_outputs',
      'business_contract_rollup_rows',
      'business_contract_rollup_outputs',
      'business_report_capture_outputs',
      'business_ai_analysis_apply_outputs'
    ] loop
      if to_regclass('public.' || target) is not null then
        execute format(
          'grant select, insert, update on public.%I to costflow_business',
          target
        );
        execute format('revoke delete on public.%I from costflow_business', target);
      end if;
    end loop;
    grant execute on function public.prune_business_change_events(timestamptz)
      to costflow_business;
  end if;
end
$$;

do $$
declare
  target text;
begin
  revoke all on sequence public.business_change_events_event_sequence_seq
    from public, anon, authenticated;
  revoke all on sequence public.business_cutover_before_images_journal_sequence_seq
    from public, anon, authenticated;
  revoke all on function public.prune_business_change_events(timestamptz)
    from public, anon, authenticated;
  revoke all on table public.business_cutover_runs,
    public.business_cutover_before_images from public, anon, authenticated;
  alter table public.business_cutover_runs enable row level security;
  alter table public.business_cutover_before_images enable row level security;
  foreach target in array array[
    'business_change_events',
    'business_source_snapshot_manifests',
    'business_source_metadata',
    'source_transactions',
    'split_rows',
    'cell_state',
    'cloud_user_column_preferences',
    'cloud_knowledge_base_entries',
    'cloud_reconciliation_results',
    'ai_cost_analysis',
    'cloud_source_version_records',
    'cloud_source_import_versions',
    'business_source_fingerprint_rows',
    'business_source_fingerprint_outputs',
    'business_contract_rollup_rows',
    'business_contract_rollup_outputs',
    'business_report_capture_outputs',
    'business_ai_analysis_apply_outputs',
    'cloud_cost_snapshots',
    'cloud_report_definitions',
    'cloud_report_revision_versions',
    'cloud_report_snapshots',
    'cloud_labor_recognition_rules',
    'cloud_labor_entries'
  ] loop
    if to_regclass('public.' || target) is not null then
      execute format('revoke all on table public.%I from public, anon, authenticated', target);
      execute format('alter table public.%I enable row level security', target);
      if exists (select 1 from pg_roles where rolname = 'costflow_business') then
        execute format('drop policy if exists costflow_business_all on public.%I', target);
        execute format(
          'create policy costflow_business_all on public.%I for all to costflow_business using (true) with check (true)',
          target
        );
      end if;
    end if;
  end loop;
end
$$;
