-- Durable missing-only history targets. Migration 024 is owned by the import lane.
-- Legacy conflict_log remains archive-only and must never be inserted here.

create table if not exists public.business_audit_history (
  source_key text primary key,
  source_name text not null,
  payload jsonb not null,
  reference_key text not null default '',
  key_amount numeric not null default 0,
  parity_approved boolean not null default true,
  migrated_at timestamptz not null default now()
);

create table if not exists public.business_adjustment_history (
  source_key text primary key,
  source_name text not null,
  payload jsonb not null,
  reference_key text not null default '',
  key_amount numeric not null default 0,
  parity_approved boolean not null default true,
  migrated_at timestamptz not null default now()
);

create table if not exists public.business_conflict_history (
  source_key text primary key,
  source_name text not null,
  payload jsonb not null,
  reference_key text not null default '',
  key_amount numeric not null default 0,
  parity_approved boolean not null default true,
  migrated_at timestamptz not null default now()
);

create table if not exists public.business_history_delta_manifest (
  target_name text primary key,
  source_count bigint not null,
  target_count bigint not null,
  source_hash text not null,
  target_hash text not null,
  reference_count bigint not null default 0,
  key_amount numeric not null default 0,
  verified_at timestamptz not null default now()
);

alter table public.business_history_delta_manifest
  add column if not exists source_name text not null default '',
  add column if not exists durable_target_name text not null default '',
  add column if not exists archive_only boolean not null default false,
  add column if not exists source_time_min text,
  add column if not exists source_time_max text,
  add column if not exists manifest_hash text not null default '';
