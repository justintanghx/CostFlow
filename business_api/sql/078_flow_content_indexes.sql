-- On-demand complete FLOW hash baselines. No business rows, dictionaries or
-- compressed transfer bodies are duplicated in these tables.
create table public.business_flow_content_heads (
  org_id text not null,
  scope_hash text not null check(scope_hash ~ '^[0-9a-f]{64}$'),
  scope_identity jsonb not null check(jsonb_typeof(scope_identity)='object'),
  revision text not null check(length(revision)>0),
  event_sequence bigint not null check(event_sequence>=0),
  delta_sequence bigint not null default 0 check(delta_sequence>=0),
  manifest jsonb not null check(jsonb_typeof(manifest)='object'
    and coalesce(manifest->>'schema'='flow_bucket_root.v1',false)),
  last_operation_id text,
  primary key(org_id,scope_hash),
  check((delta_sequence=0 and last_operation_id is null)
    or (delta_sequence>0 and length(last_operation_id)>0 and last_operation_id is not null))
);
create table public.business_flow_content_nodes (
  org_id text not null,
  scope_hash text not null,
  row_id text not null check(length(row_id)>0),
  bucket_id smallint not null check(bucket_id between 0 and 255
    and bucket_id=get_byte(sha256(convert_to(row_id,'UTF8')),0)),
  row_hash text not null check(row_hash ~ '^[0-9a-f]{64}$'),
  primary key(org_id,scope_hash,row_id),
  foreign key(org_id,scope_hash) references public.business_flow_content_heads(org_id,scope_hash) on delete cascade
);
create index flow_content_nodes_bucket on public.business_flow_content_nodes(org_id,scope_hash,bucket_id,row_id);
alter table public.business_flow_content_heads enable row level security;
alter table public.business_flow_content_nodes enable row level security;
revoke all on public.business_flow_content_heads,public.business_flow_content_nodes from public,anon,authenticated;
grant select,insert,update,delete on public.business_flow_content_heads,public.business_flow_content_nodes to costflow_business;
create policy flow_content_heads_local on public.business_flow_content_heads
  for all to costflow_business using(org_id='local') with check(org_id='local');
create policy flow_content_nodes_local on public.business_flow_content_nodes
  for all to costflow_business using(org_id='local') with check(org_id='local');
