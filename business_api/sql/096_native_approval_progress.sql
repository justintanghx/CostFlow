-- Raw capture and the source transaction may finish in separate attempts.
alter table public.business_native_approval_instances
    add column applied_record_key text,
    add column applied boolean not null default false,
    add column processing_error text;
create unique index native_approval_business_record on public.business_native_approval_instances
    (org_id, applied_record_key) where applied_record_key is not null;
create index native_approval_retry on public.business_native_approval_instances
    (org_id, tenant_key, approval_code, observed_at) where not applied;

create table public.business_native_approval_windows (
    org_id text not null check (org_id='local'), tenant_key text not null, approval_code uuid not null,
    start_ms bigint not null, end_ms bigint not null, page_token text not null default '',
    complete boolean not null default false, last_read timestamptz,
    observed_digest text not null default '',
    listing_complete boolean not null default false,
    failed jsonb not null default '[]', listed bigint not null default 0, read_count bigint not null default 0,
    primary key(org_id,tenant_key,approval_code,start_ms,end_ms),
    check (start_ms>=0 and end_ms>start_ms and end_ms-start_ms<=2592000000)
);
revoke all on public.business_native_approval_windows from public,anon,authenticated,service_role,costflow_business;
grant select,insert,update on public.business_native_approval_windows to costflow_business;
alter table public.business_native_approval_windows enable row level security;
create policy native_approval_window_org on public.business_native_approval_windows for all
    to costflow_business using (org_id='local') with check (org_id='local');

