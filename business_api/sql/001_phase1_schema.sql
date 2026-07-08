create table if not exists business_revisions (
  entity_key text primary key,
  revision bigint not null default 0,
  updated_at timestamptz not null default now()
);

create table if not exists business_mutations (
  audit_id text primary key,
  operation_id text not null,
  diagnostics_id text not null,
  user_id text not null,
  entity_key text not null,
  client_mutation_id text not null default '',
  actor_session_id text not null default '',
  idempotency_key text not null default '',
  operation text not null,
  entity_type text not null,
  entity_id text,
  base_revision bigint not null,
  revision bigint not null,
  guard_revisions jsonb not null default '{}'::jsonb,
  payload jsonb not null default '{}'::jsonb,
  impact jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists idx_business_mutations_entity_created
  on business_mutations(entity_key, created_at desc);

create index if not exists idx_business_mutations_operation
  on business_mutations(operation_id);

create table if not exists business_compute_jobs (
  job_id text primary key,
  audit_id text not null references business_mutations(audit_id) on delete cascade,
  operation_id text not null,
  diagnostics_id text not null,
  job_type text not null,
  cache_scopes jsonb not null default '[]'::jsonb,
  project_ids jsonb not null default '[]'::jsonb,
  source_key text not null default '',
  source_batch_id text not null default '',
  source_detail text not null default '',
  rows_imported integer not null default 0,
  rows_skipped integer not null default 0,
  status text not null default 'queued',
  attempts integer not null default 0,
  locked_at timestamptz,
  finished_at timestamptz,
  last_error text,
  created_at timestamptz not null default now()
);

create index if not exists idx_business_compute_jobs_status_created
  on business_compute_jobs(status, created_at);

create table if not exists business_diagnostics (
  diagnostics_id text not null,
  operation_id text not null,
  user_id text not null,
  severity text not null,
  component text not null,
  message text not null,
  context jsonb not null default '{}'::jsonb,
  redacted boolean not null default true,
  created_at timestamptz not null default now()
);

create index if not exists idx_business_diagnostics_created
  on business_diagnostics(created_at desc);

create index if not exists idx_business_diagnostics_operation
  on business_diagnostics(operation_id);
