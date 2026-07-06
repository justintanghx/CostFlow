alter table business_compute_jobs
  add column if not exists source_detail text not null default '';

alter table business_compute_jobs
  add column if not exists rows_imported integer not null default 0;

alter table business_compute_jobs
  add column if not exists rows_skipped integer not null default 0;
