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
