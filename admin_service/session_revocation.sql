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

-- The Admin helper authenticates to PostgREST as service_role and must own the
-- full session lifecycle. costflow_business remains limited to the SELECT/UPDATE
-- surface used by PostgresSessionChecker and password-change revocation.
do $do$
begin
  if exists (select 1 from pg_roles where rolname = 'service_role') then
    execute 'grant usage on schema public to service_role';
    execute 'grant all privileges on table public.cloud_sessions to service_role';
  end if;
  if exists (select 1 from pg_roles where rolname = 'costflow_business') then
    execute 'revoke all privileges on table public.cloud_sessions from costflow_business';
    execute 'grant select (session_id, user_id, revoked_at, login_at) on table public.cloud_sessions to costflow_business';
    execute 'grant update (revoked_at) on table public.cloud_sessions to costflow_business';
    execute 'drop policy if exists costflow_business_session_select on public.cloud_sessions';
    execute 'create policy costflow_business_session_select on public.cloud_sessions for select to costflow_business using (true)';
    execute 'drop policy if exists costflow_business_session_update on public.cloud_sessions';
    execute 'create policy costflow_business_session_update on public.cloud_sessions for update to costflow_business using (true) with check (true)';
  end if;
end
$do$;
