-- Replaceable, shared desktop transfer cache. Business rows are never stored here.
create table if not exists public.business_runtime_query_transfers (
  org_id text not null,
  query_key text not null check(length(query_key)=64),
  generation bigint not null,
  job_id text not null,
  manifest jsonb not null,
  content_hash text not null check(length(content_hash)=64),
  payload_gzip bytea not null,
  byte_count bigint not null check(byte_count>0 and byte_count<=67108864),
  published_at timestamptz not null default clock_timestamp(),
  primary key(org_id,query_key)
);
alter table public.business_runtime_query_transfers enable row level security;
revoke all on public.business_runtime_query_transfers from public,anon,authenticated;
grant select,insert,update,delete on public.business_runtime_query_transfers to costflow_business;
drop policy if exists costflow_business_runtime_query on public.business_runtime_query_transfers;
create policy costflow_business_runtime_query on public.business_runtime_query_transfers
  for all to costflow_business using(org_id='local') with check(org_id='local');
create index if not exists idx_business_runtime_transfer_generation
  on public.business_runtime_query_transfers(org_id,generation);

-- One newest business delivery per scope; no full event-table count on reads.
create index if not exists idx_business_events_runtime_generation
  on public.business_change_events(org_id,scope_key,delivery_sequence desc)
  where delivery_sequence is not null
    and not (entity_type='compute_job' and field_key='publish_runtime_transfer')
    and entity_type not in ('user_column_preferences','edit_history','data_source_meta');
