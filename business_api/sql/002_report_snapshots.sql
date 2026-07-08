create table if not exists business_report_snapshots (
  report_id text primary key,
  client_snapshot_id text not null default '',
  actor_session_id text not null default '',
  idempotency_key text not null default '',
  report_type text not null,
  title text not null,
  scope_type text not null default 'project',
  scope_key text not null default '',
  project_ids jsonb not null default '[]'::jsonb,
  generated_by text not null,
  generated_at text not null,
  snapshot_version text not null,
  source_snapshot_versions jsonb not null default '{}'::jsonb,
  payload jsonb not null default '{}'::jsonb,
  operation_id text not null,
  diagnostics_id text not null,
  created_at timestamptz not null default now()
);

create index if not exists idx_business_report_snapshots_generated
  on business_report_snapshots(created_at desc);

create index if not exists idx_business_report_snapshots_scope
  on business_report_snapshots(scope_type, scope_key, created_at desc);
