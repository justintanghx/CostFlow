-- Source sequence allocation is not commit order. Publish only committed rows
-- under a separate, short transaction; business writers never take this lock.
alter table public.business_change_events add column if not exists delivery_sequence bigint;
create table if not exists public.business_event_delivery_counter (
  org_id text primary key,
  last_sequence bigint not null check(last_sequence>=0)
);
do $$
begin
  insert into public.business_event_delivery_counter(org_id,last_sequence)
    select 'local',coalesce(max(event_sequence),0) from public.business_change_events
    where org_id='local' on conflict(org_id) do nothing;
  if found then
    -- Preserve existing client cursors once. Reapplying this migration must
    -- never assign a source allocation number to later, undelivered events.
    update public.business_change_events set delivery_sequence=event_sequence where org_id='local';
  end if;
end $$;
create unique index if not exists idx_business_events_delivery_sequence
  on public.business_change_events(delivery_sequence) where delivery_sequence is not null;
create index if not exists idx_business_events_delivery_pending
  on public.business_change_events(org_id,event_sequence) where delivery_sequence is null;
create index if not exists idx_business_events_scope_delivery
  on public.business_change_events(scope_key,delivery_sequence) where delivery_sequence is not null;
alter table public.business_event_delivery_counter enable row level security;
revoke all on public.business_event_delivery_counter from public,anon,authenticated;
grant select,update on public.business_event_delivery_counter to costflow_business;
grant update(delivery_sequence) on public.business_change_events to costflow_business;
drop policy if exists costflow_business_event_delivery on public.business_event_delivery_counter;
create policy costflow_business_event_delivery on public.business_event_delivery_counter
  for all to costflow_business using(org_id='local') with check(org_id='local');

-- Keep compact interactive receipts for as long as their immutable mutation
-- audit. Notification payloads may expire independently after 180 days.
create table if not exists public.business_mutation_event_receipts (
  event_sequence bigint primary key,
  org_id text not null,
  audit_id text not null references public.business_mutations(audit_id),
  delivery_sequence bigint not null check(delivery_sequence>0)
);
create index if not exists idx_mutation_event_receipts_audit
  on public.business_mutation_event_receipts(audit_id,event_sequence desc);
insert into public.business_mutation_event_receipts
  select event.event_sequence,event.org_id,event.audit_id,event.delivery_sequence
  from public.business_change_events event join public.business_mutations mutation
    on mutation.audit_id=event.audit_id and mutation.operation=event.operation
    and mutation.entity_type=event.entity_type and mutation.revision=event.revision
  where event.delivery_sequence is not null and event.org_id='local'
  on conflict(event_sequence) do nothing;
alter table public.business_mutation_event_receipts enable row level security;
revoke all on public.business_mutation_event_receipts from public,anon,authenticated;
grant select,insert on public.business_mutation_event_receipts to costflow_business;
drop policy if exists costflow_business_receipts on public.business_mutation_event_receipts;
create policy costflow_business_receipts on public.business_mutation_event_receipts
  for all to costflow_business using(org_id='local') with check(org_id='local');
