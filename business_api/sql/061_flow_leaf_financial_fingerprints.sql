-- Compact comparison baseline, transactionally published with FLOW leaves.
-- Historical/source payloads remain in their existing authority stores.
create table public.business_flow_leaf_financial_fingerprints (
    org_id text not null,
    row_id text not null,
    source_key text not null,
    record_key text not null,
    project_id text not null,
    financial_hash text not null check (financial_hash ~ '^[0-9a-f]{64}$'),
    primary key (org_id, row_id)
);
create index flow_leaf_financial_source_idx
    on public.business_flow_leaf_financial_fingerprints (org_id, source_key, record_key);
alter table public.business_flow_leaf_financial_fingerprints enable row level security;
revoke all on public.business_flow_leaf_financial_fingerprints from public,anon,authenticated;
grant select,insert,update,delete on public.business_flow_leaf_financial_fingerprints to costflow_business;
create policy costflow_flow_leaf_financial_fingerprints on public.business_flow_leaf_financial_fingerprints
    for all to costflow_business using(org_id='local') with check(org_id='local');
