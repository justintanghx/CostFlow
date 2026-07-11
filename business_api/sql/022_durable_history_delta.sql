-- Delta-only durable history cutover metadata. Do not apply outside the environment gate.
create table if not exists public.business_history_delta_manifest (
  target_name text primary key,
  source_count bigint not null, target_count bigint not null,
  source_hash text not null, target_hash text not null,
  reference_count bigint not null default 0, key_amount numeric not null default 0,
  verified_at timestamptz not null default now()
);
-- Runtime/cache tables (sync_queue, sync_runtime, sync_state, schema_meta) are explicitly excluded.
-- cloud_profiles/cloud_user_roles/data_source_meta converge into business user/source metadata targets.
