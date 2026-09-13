-- Preserve scoped delivery ordering independently of notification retention.
alter table public.business_event_delivery_counter add column scope_history_floor bigint not null default 0
  check(scope_history_floor>=0);
update public.business_event_delivery_counter set scope_history_floor=last_sequence;
create table public.business_event_scope_heads (
  org_id text not null,
  scope_key text not null,
  delivery_sequence bigint not null check(delivery_sequence>=0),
  primary key(org_id,scope_key)
);
insert into public.business_event_scope_heads(org_id,scope_key,delivery_sequence)
  select org_id,scope_key,max(delivery_sequence) from public.business_change_events
  where delivery_sequence is not null group by org_id,scope_key;
alter table public.business_event_scope_heads enable row level security;
revoke all on public.business_event_scope_heads from public,anon,authenticated;
grant select,insert,update on public.business_event_scope_heads to costflow_business;
create policy event_scope_heads_local on public.business_event_scope_heads
  for all to costflow_business using(org_id='local') with check(org_id='local');

alter table public.business_change_events add column previous_scope_sequence bigint
  check(previous_scope_sequence>=0);
grant update(previous_scope_sequence) on public.business_change_events to costflow_business;
alter table public.business_mutation_event_receipts add column scope_key text;
alter table public.business_mutation_event_receipts add column previous_scope_sequence bigint
  check(previous_scope_sequence>=0);
-- Old receipts remain unbound rather than inventing a predecessor from expired
-- notification history. New deliveries write their exact predecessor atomically.
-- The migration floor conservatively covers any history already expired before
-- scope heads existed. It stays fixed; independent projects do not advance it.
