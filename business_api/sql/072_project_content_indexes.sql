-- Current derived hash indexes; business values remain in their existing stores.
create table public.business_project_content_heads (
  org_id text not null,
  project_id text not null,
  publication_revision bigint not null check(publication_revision>0),
  transfer_content_hash text not null check(transfer_content_hash ~ '^[0-9a-f]{64}$'),
  manifest jsonb not null check(jsonb_typeof(manifest)='object'
    and coalesce(manifest->>'schema'='project_bucket_root.v1',false)),
  primary key(org_id,project_id)
);
create table public.business_project_content_nodes (
  org_id text not null,
  project_id text not null,
  node_key text not null check(length(node_key)>0),
  bucket_id smallint not null check(bucket_id between 0 and 255
    and bucket_id=get_byte(sha256(convert_to(node_key,'UTF8')),0)),
  node_hash text not null check(node_hash ~ '^[0-9a-f]{64}$'),
  primary key(org_id,project_id,node_key),
  foreign key(org_id,project_id) references public.business_project_content_heads(org_id,project_id) on delete cascade
);
create index project_content_nodes_bucket on public.business_project_content_nodes(org_id,project_id,bucket_id,node_key);
alter table public.business_project_content_heads enable row level security;
alter table public.business_project_content_nodes enable row level security;
revoke all on public.business_project_content_heads,public.business_project_content_nodes from public,anon,authenticated;
grant select,insert,update,delete on public.business_project_content_heads,public.business_project_content_nodes to costflow_business;
create policy project_content_heads_local on public.business_project_content_heads
  for all to costflow_business using(org_id='local') with check(org_id='local');
create policy project_content_nodes_local on public.business_project_content_nodes
  for all to costflow_business using(org_id='local') with check(org_id='local');
