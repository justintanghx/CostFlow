-- Phase 9S: server-side session revocation for admin force-offline.
-- Apply on production Postgres after admin_service/schema.sql, before
-- deploying business_api session enforcement.
--
-- Usage:
--   docker compose exec -T db psql -U postgres -d postgres < admin_service/session_revocation.sql

alter table public.cloud_sessions
    add column if not exists revoked_at timestamptz;

alter table public.cloud_sessions
    add column if not exists revoked_by text not null default '';

alter table public.cloud_sessions
    add column if not exists revoked_reason text not null default '';

create index if not exists idx_cloud_sessions_revoked
    on public.cloud_sessions (session_id, user_id, revoked_at);
