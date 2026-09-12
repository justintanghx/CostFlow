-- Readers support legacy JSONB and canonical compressed-only snapshots.
-- Preserve historical bodies; cleanup is a separate reviewed operation.
alter table public.business_project_runtime_snapshots alter column payload drop not null;
alter table public.business_project_runtime_snapshots add constraint project_runtime_body_present
    check (payload is not null or (payload_gzip is not null and octet_length(payload_gzip)>0));
