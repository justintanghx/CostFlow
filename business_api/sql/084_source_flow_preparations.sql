-- Transaction-owned before-images for pending source operations. One compressed
-- body per operation; no second JSONB body or per-profile snapshot copies.
-- This is preparation only, never a published head or an authorization grant.
create table public.business_source_flow_preparations (
  org_id text not null,
  operation_id text not null check(length(operation_id)>0),
  audit_id text not null references public.business_mutations(audit_id),
  content_hash text not null check(content_hash ~ '^[0-9a-f]{64}$'),
  body_gzip bytea not null check(octet_length(body_gzip)>0),
  created_at timestamptz not null default now(),
  primary key(org_id,operation_id)
);
alter table public.business_source_flow_preparations enable row level security;
revoke all on public.business_source_flow_preparations from public,anon,authenticated;
grant select,insert,delete on public.business_source_flow_preparations to costflow_business;
create policy source_flow_preparations_local on public.business_source_flow_preparations
  for all to costflow_business using(org_id='local') with check(org_id='local');
