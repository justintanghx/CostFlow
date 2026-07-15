-- Normalize off-process expenses into one parent fact and zero-or-more payment facts.
-- Existing rows have ambiguous parent/payment semantics, so production migration is
-- deliberately fail-closed until the acceptance preflight proves the count is zero.
do $$
declare
  off_process_preflight_nonzero bigint := 0;
  off_process_preflight_active bigint := 0;
  off_process_preflight_deleted bigint := 0;
begin
  if to_regclass('public.cloud_off_process_cost') is not null then
    select count(*) into off_process_preflight_nonzero
    from cloud_off_process_cost;
    select count(*) filter(where coalesce(is_deleted,0)=0),
           count(*) filter(where coalesce(is_deleted,0)<>0)
      into off_process_preflight_active,off_process_preflight_deleted
    from cloud_off_process_cost;
  end if;
  if off_process_preflight_nonzero <> 0 then
    raise exception
      'off_process_preflight_nonzero: total=% active=% deleted=%; run the batch evidence preflight',
      off_process_preflight_nonzero,off_process_preflight_active,off_process_preflight_deleted;
  end if;
end
$$;

alter table cloud_off_process_cost
  add column if not exists off_process_cost_id uuid not null default gen_random_uuid();

create unique index if not exists uq_off_process_cost_stable_id
  on cloud_off_process_cost(off_process_cost_id);

create table if not exists cloud_off_process_payments (
  payment_id uuid primary key default gen_random_uuid(),
  org_id text not null,
  off_process_cost_id uuid not null
    references cloud_off_process_cost(off_process_cost_id),
  amount numeric not null,
  paid_at date,
  payee text not null default '',
  source_link text not null default '',
  idempotency_key text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  revision bigint not null default 1,
  is_deleted integer not null default 0,
  deleted_at timestamptz,
  raw_json jsonb not null default '{}'::jsonb,
  unique(org_id, off_process_cost_id, idempotency_key)
);

create index if not exists idx_off_process_payments_parent_active
  on cloud_off_process_payments(org_id, off_process_cost_id)
  where is_deleted = 0;

alter table cloud_off_process_payments enable row level security;

do $do$
begin
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select,insert,update on table cloud_off_process_payments to costflow_business;
    revoke delete on table cloud_off_process_payments from costflow_business;
    drop policy if exists costflow_business_off_process_payments
      on cloud_off_process_payments;
    create policy costflow_business_off_process_payments
      on cloud_off_process_payments for all to costflow_business
      using (org_id='local') with check (org_id='local');
  end if;
end
$do$;
