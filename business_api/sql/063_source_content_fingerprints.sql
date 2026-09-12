-- Transfer identity is distinct from financial fingerprints and receipt versions.
create table public.business_source_content_fingerprints (
    org_id text not null,
    source_key text not null,
    record_key text not null,
    schema_version text not null check (schema_version='source.content.v1'),
    content_hash text not null check (content_hash ~ '^[0-9a-f]{64}$'),
    source_xmin text not null,
    primary key(org_id, source_key, record_key)
);
alter table public.business_source_content_fingerprints enable row level security;
revoke all on public.business_source_content_fingerprints from public,anon,authenticated;
grant select,insert,update,delete on public.business_source_content_fingerprints to costflow_business;
create policy costflow_source_content_fingerprints on public.business_source_content_fingerprints
    for all to costflow_business using(org_id='local') with check(org_id='local');
