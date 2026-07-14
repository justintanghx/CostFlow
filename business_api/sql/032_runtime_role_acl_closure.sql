-- CostFlow 2.2.2 runtime-role ACL closure.
-- Additive/idempotent upgrade for production databases whose earlier numbered
-- migrations are already present in phase9_shadow_migrations.

alter table if exists public.cloud_sessions
  add column if not exists revoked_at timestamptz;
alter table if exists public.cloud_sessions
  add column if not exists revoked_by text not null default '';
alter table if exists public.cloud_sessions
  add column if not exists revoked_reason text not null default '';
create index if not exists idx_cloud_sessions_revoked
  on public.cloud_sessions (session_id, user_id, revoked_at);

alter table if exists public.cloud_sessions enable row level security;
alter table if exists public.cloud_project_master enable row level security;
alter table if exists public.cloud_vendor_master enable row level security;

do $do$
begin
  if exists (select 1 from pg_roles where rolname = 'costflow_business') then
    if to_regclass('public.cloud_sessions') is not null then
      revoke all privileges on table public.cloud_sessions from costflow_business;
      grant select (session_id, user_id, revoked_at, login_at)
        on table public.cloud_sessions to costflow_business;
      grant update (revoked_at)
        on table public.cloud_sessions to costflow_business;
      drop policy if exists costflow_business_session_select
        on public.cloud_sessions;
      create policy costflow_business_session_select on public.cloud_sessions
        for select to costflow_business using (true);
      drop policy if exists costflow_business_session_update
        on public.cloud_sessions;
      create policy costflow_business_session_update on public.cloud_sessions
        for update to costflow_business using (true) with check (true);
    end if;

    if to_regclass('public.cloud_project_master') is not null then
      grant select, insert, update on public.cloud_project_master
        to costflow_business;
      revoke delete on public.cloud_project_master from costflow_business;
      drop policy if exists costflow_business_master_insert
        on public.cloud_project_master;
      create policy costflow_business_master_insert
        on public.cloud_project_master
        for insert to costflow_business with check (true);
      drop policy if exists costflow_business_master_update
        on public.cloud_project_master;
      create policy costflow_business_master_update
        on public.cloud_project_master
        for update to costflow_business using (true) with check (true);
    end if;

    if to_regclass('public.cloud_vendor_master') is not null then
      grant select, insert, update on public.cloud_vendor_master
        to costflow_business;
      revoke delete on public.cloud_vendor_master from costflow_business;
      drop policy if exists costflow_business_master_insert
        on public.cloud_vendor_master;
      create policy costflow_business_master_insert
        on public.cloud_vendor_master
        for insert to costflow_business with check (true);
      drop policy if exists costflow_business_master_update
        on public.cloud_vendor_master;
      create policy costflow_business_master_update
        on public.cloud_vendor_master
        for update to costflow_business using (true) with check (true);
    end if;
  end if;
end
$do$;

-- Close the remaining typed-mutation tables that migration 009 intentionally
-- exposed as read-only. The runtime role receives only the DML used by the
-- registered Business API handlers; direct DELETE remains denied except for
-- the three tables used by the explicit project-budget hard-delete operation.
do $do$
declare
  target text;
  runtime_write_tables text[] := array[
    'cloud_budget_rows',
    'cloud_contract_ledger',
    'cloud_contract_ledger_lines',
    'cloud_contract_row_overrides',
    'cloud_cost_code_dict',
    'cloud_off_process_cost',
    'cloud_worker_master'
  ];
begin
  if exists (select 1 from pg_roles where rolname = 'costflow_business') then
    foreach target in array runtime_write_tables loop
      if to_regclass('public.' || target) is not null then
        execute format(
          'grant select, insert, update on table public.%I to costflow_business',
          target
        );
        execute format(
          'revoke delete on table public.%I from costflow_business',
          target
        );
        execute format(
          'drop policy if exists costflow_business_runtime_write on public.%I',
          target
        );
        execute format(
          'create policy costflow_business_runtime_write on public.%I for all to costflow_business using (true) with check (true)',
          target
        );
      end if;
    end loop;

    foreach target in array array[
      'cloud_budget_rows',
      'cloud_project_budget_versions',
      'cloud_project_budget_tabs',
      'business_source_fingerprint_rows',
      'business_contract_rollup_rows'
    ] loop
      if to_regclass('public.' || target) is not null then
        execute format(
          'grant delete on table public.%I to costflow_business',
          target
        );
      end if;
    end loop;
  end if;
end
$do$;
