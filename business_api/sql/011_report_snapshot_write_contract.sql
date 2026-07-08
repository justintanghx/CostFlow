alter table if exists business_report_snapshots
  add column if not exists client_snapshot_id text not null default '';

alter table if exists business_report_snapshots
  add column if not exists actor_session_id text not null default '';

alter table if exists business_report_snapshots
  add column if not exists idempotency_key text not null default '';

create unique index if not exists idx_business_report_snapshots_idempotency_key
  on business_report_snapshots(idempotency_key)
  where idempotency_key <> '';
