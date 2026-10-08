-- CostFlow 注册申请表 (account requests) — run once on the server during deploy.
--
-- Where: Supabase Studio → SQL Editor (or `psql`), paste & run. PostgREST reloads
-- its schema automatically after this.
--
-- Security: RLS is ON with NO policies, so PostgREST refuses anon/user access to
-- this table entirely. Only the master key (service_role, which bypasses RLS)
-- reaches it — and that lives only inside the admin helper (admin_service). Public
-- applicants submit through the helper's POST /account-requests endpoint, never
-- here directly.

-- CREATE TABLE IF NOT EXISTS cannot reconcile a restored legacy text-ID table.
-- Check before any DDL, so incompatible baselines stop without partial setup.
do $baseline$
begin
  if to_regclass('public.cloud_sessions') is not null and (
    select count(*) from pg_attribute
    where attrelid = to_regclass('public.cloud_sessions')
      and attname in ('session_id', 'user_id') and not attisdropped
      and atttypid = 'uuid'::regtype
  ) <> 2 then
    raise exception using errcode = '42804',
      message = 'Admin session baseline requires UUID session_id and user_id';
  end if;
end
$baseline$;

create table if not exists public.cloud_account_requests (
    id           uuid primary key default gen_random_uuid(),
    username     text not null,
    display_name text default '',
    department   text default '',
    note         text default '',
    status       text not null default 'pending',  -- pending | approved | rejected
    created_at   timestamptz not null default now(),
    decided_by   text default ''
);

create index if not exists idx_account_requests_status
    on public.cloud_account_requests (status, created_at);

alter table public.cloud_account_requests enable row level security;
-- (intentionally no policies — service_role only)


-- CostFlow 在线会话/设备表 (Phase 3 在线用户). One row per running app instance.
-- Heartbeated by the client through the admin helper; "online" = last_seen recent.
create table if not exists public.cloud_sessions (
    session_id   uuid primary key,
    user_id      uuid not null,
    username     text default '',
    device_name  text default '',
    machine_id   text default '',
    app_version  text default '',
    login_at     timestamptz not null default now(),
    last_seen_at timestamptz not null default now(),
    revoked_at   timestamptz,
    revoked_by   text default '',
    revoked_reason text default ''
);

alter table public.cloud_sessions
    add column if not exists revoked_at timestamptz;
alter table public.cloud_sessions
    add column if not exists revoked_by text default '';
alter table public.cloud_sessions
    add column if not exists revoked_reason text default '';

create index if not exists idx_cloud_sessions_seen
    on public.cloud_sessions (last_seen_at);
create index if not exists idx_cloud_sessions_revoked
    on public.cloud_sessions (session_id, user_id, revoked_at);

alter table public.cloud_sessions enable row level security;

-- The Business API keeps costflow_business as its LOGIN runtime role in 2.2.2.
-- It needs only the session read/update surface used to reject unknown, revoked,
-- and expired sessions and to end the current session. Session creation and
-- deletion remain service_role/admin-service responsibilities.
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
