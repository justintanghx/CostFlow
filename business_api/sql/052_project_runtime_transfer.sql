-- Encoded desktop rows are produced by publication jobs. HTTP readers retain
-- these compact bytes, not one large decoded Python graph per active project.
-- Existing generations remain available for rollback; schema v4 queues a new
-- generation through the existing bootstrap mechanism before desktop reads.
alter table public.business_project_runtime_snapshots add column if not exists payload_gzip bytea;
