-- Durable account-security state. Applied only by the controlled migration gate.
create table if not exists business_login_lockouts (
  scope_type text not null,
  scope_key text not null,
  failure_count integer not null default 0,
  window_started_at timestamptz not null default now(),
  lock_until timestamptz,
  lock_count integer not null default 0,
  updated_at timestamptz not null default now(),
  primary key (scope_type, scope_key)
);

create table if not exists business_user_security (
  user_id text primary key,
  force_password_change boolean not null default false,
  updated_at timestamptz not null default now()
);

create table if not exists business_auth_audit (
  audit_id bigserial primary key,
  user_id text not null,
  event_type text not null,
  operation_id text not null,
  diagnostics_id text not null,
  created_at timestamptz not null default now()
);

create index if not exists idx_business_auth_audit_user_created
  on business_auth_audit(user_id, created_at desc);

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'costflow_business') then
    grant select, insert, update, delete on business_login_lockouts to costflow_business;
    grant select, insert, update on business_user_security to costflow_business;
    grant select, insert on business_auth_audit to costflow_business;
    grant usage, select on sequence business_auth_audit_audit_id_seq to costflow_business;
  end if;
end
$$;
