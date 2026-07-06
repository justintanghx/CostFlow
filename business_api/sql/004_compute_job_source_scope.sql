alter table business_compute_jobs
  add column if not exists source_key text not null default '';

alter table business_compute_jobs
  add column if not exists source_batch_id text not null default '';

create index if not exists idx_business_compute_jobs_source_scope_created
  on business_compute_jobs(source_key, source_batch_id, created_at desc);
