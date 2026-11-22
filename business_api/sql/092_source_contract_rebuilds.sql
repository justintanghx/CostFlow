-- Transaction-local recovery journal for an explicitly requested full ledger
-- replacement. No source or business rows are mutated by this migration.
create table if not exists public.business_source_contract_rebuilds (
  rebuild_id text primary key,
  org_id text not null,
  actor_user_id text not null,
  source_hash text not null,
  before_hash text not null,
  before_snapshot jsonb not null,
  after_hash text,
  after_snapshot jsonb,
  result jsonb not null default '{}'::jsonb,
  status text not null default 'prepared' check(status in ('prepared','applied','restored')),
  created_at timestamptz not null default now(),
  completed_at timestamptz
);

revoke all on public.business_source_contract_rebuilds from public;
revoke all on public.business_source_contract_rebuilds from anon, authenticated, service_role;
grant select, insert, update on public.business_source_contract_rebuilds to costflow_business;
revoke delete on public.business_source_contract_rebuilds from costflow_business;
alter table public.business_source_contract_rebuilds enable row level security;
create policy source_contract_rebuild_local on public.business_source_contract_rebuilds
  for all to costflow_business using(org_id='local') with check(org_id='local');

create function public.protect_source_contract_recovery() returns trigger
language plpgsql as $$
begin
  if (new.rebuild_id,new.org_id,new.actor_user_id,new.source_hash,new.before_hash,new.before_snapshot,new.created_at)
     is distinct from
     (old.rebuild_id,old.org_id,old.actor_user_id,old.source_hash,old.before_hash,old.before_snapshot,old.created_at) then
    raise exception 'source contract recovery original snapshot is immutable';
  end if;
  if not ((old.status='prepared' and new.status='applied' and new.after_snapshot is not null and new.after_hash is not null)
       or (old.status='applied' and new.status='restored' and
          (new.after_snapshot,new.after_hash,new.result) is not distinct from (old.after_snapshot,old.after_hash,old.result))) then
    raise exception 'source contract recovery transition is invalid';
  end if;
  return new;
end;
$$;
create trigger protect_source_contract_recovery before update on public.business_source_contract_rebuilds
  for each row execute function public.protect_source_contract_recovery();
