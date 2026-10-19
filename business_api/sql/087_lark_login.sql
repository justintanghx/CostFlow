-- Staged schema only. Apply with the existing administrator migration process.
-- No changes to GoTrue users, password auth or direct cloud_sessions privileges.
create table if not exists public.business_lark_identities (
    provider text not null check (provider = 'lark'),
    tenant_key text not null,
    app_id text not null,
    open_id text not null,
    user_id uuid not null unique,
    binding_method text not null default 'new_identity'
        check (binding_method in ('new_identity', 'administrator_verified')),
    primary key (provider, tenant_key, app_id, open_id)
);

create table if not exists public.business_lark_attempts (
    state_hash text primary key,
    poll_hash text not null unique,
    verifier text not null,
    status text not null default 'waiting'
        check (status in ('waiting', 'processing', 'ready', 'failed')),
    identity jsonb,
    error_code text not null default '',
    expires_at double precision not null
);
create index if not exists business_lark_attempts_expiry on public.business_lark_attempts(expires_at);

create table if not exists public.business_lark_sessions (
    token_hash text primary key,
    session_id uuid not null unique references public.cloud_sessions(session_id),
    user_id uuid not null references public.business_lark_identities(user_id),
    identity jsonb not null,
    proof_hash text not null,
    expires_at double precision not null,
    revoked boolean not null default false
);
create index if not exists business_lark_sessions_expiry on public.business_lark_sessions(expires_at);

alter table public.business_lark_identities enable row level security;
alter table public.business_lark_attempts enable row level security;
alter table public.business_lark_sessions enable row level security;
revoke all on public.business_lark_identities, public.business_lark_attempts,
    public.business_lark_sessions from public, anon, authenticated;

grant select, insert, update on public.business_lark_identities to costflow_business;
grant select, insert, update, delete on public.business_lark_attempts,
    public.business_lark_sessions to costflow_business;
drop policy if exists lark_identity_runtime on public.business_lark_identities;
create policy lark_identity_runtime on public.business_lark_identities
    for all to costflow_business using (true) with check (true);
drop policy if exists lark_attempt_runtime on public.business_lark_attempts;
create policy lark_attempt_runtime on public.business_lark_attempts
    for all to costflow_business using (true) with check (true);
drop policy if exists lark_session_runtime on public.business_lark_sessions;
create policy lark_session_runtime on public.business_lark_sessions
    for all to costflow_business using (true) with check (true);

-- The existing runtime role still cannot INSERT cloud_sessions. This fixed,
-- narrow function registers only a known Lark identity; the opaque session row
-- is inserted in the same backend transaction. Existing revocation checks and
-- the Admin helper's force-offline action then apply to both login methods.
create or replace function public.register_lark_session(actor uuid, session uuid)
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
    if not exists (select 1 from public.business_lark_identities where user_id=actor) then
        raise exception 'unknown Lark identity';
    end if;
    insert into public.cloud_sessions(session_id,user_id,username)
        values (session,actor,'Lark employee');
end;
$$;
revoke all on function public.register_lark_session(uuid,uuid) from public, anon, authenticated;
grant execute on function public.register_lark_session(uuid,uuid) to costflow_business;

-- Keep the existing Admin online-session view accurate without granting broad
-- column writes or ever clearing revoked_at. A revoke wins any heartbeat race.
create or replace function public.touch_lark_session(actor_session uuid, actor uuid)
returns boolean language plpgsql security definer set search_path = pg_catalog as $$
begin
    update public.cloud_sessions set last_seen_at=clock_timestamp()
      where session_id=actor_session and user_id=actor and revoked_at is null
        and exists (select 1 from public.business_lark_sessions lark
            where lark.session_id=actor_session and lark.user_id=actor
              and not lark.revoked and lark.expires_at>extract(epoch from clock_timestamp()));
    return found;
end;
$$;
revoke all on function public.touch_lark_session(uuid,uuid) from public, anon, authenticated;
grant execute on function public.touch_lark_session(uuid,uuid) to costflow_business;
