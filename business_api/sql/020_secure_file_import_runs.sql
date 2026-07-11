-- Durable metadata for authorization-first file imports. Do not apply from this lane.
create table if not exists public.file_import_runs (
  run_id uuid primary key,
  org_id text not null,
  user_id text not null,
  actor_session_id text not null,
  import_type text not null,
  project_ids jsonb not null default '[]'::jsonb,
  idempotency_key text not null,
  base_revision bigint not null,
  file_hash text not null,
  file_bytes bigint not null,
  parser_version text not null,
  status text not null check (status in ('uploaded','validating','awaiting_confirmation','applying','succeeded','failed','cancelled')),
  result jsonb,
  error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (org_id, user_id, import_type, idempotency_key)
);

create index if not exists file_import_runs_org_status_created_idx
  on public.file_import_runs (org_id, status, created_at desc);
