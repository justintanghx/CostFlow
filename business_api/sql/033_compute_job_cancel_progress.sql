-- Durable compute-job cancellation and observable real-stage progress.
-- Additive/idempotent; domain outputs remain transactional and immutable.

alter table public.business_compute_jobs
  add column if not exists cancel_requested_at timestamptz;
alter table public.business_compute_jobs
  add column if not exists cancel_requested_by text not null default '';
alter table public.business_compute_jobs
  add column if not exists cancelled_at timestamptz;
alter table public.business_compute_jobs
  add column if not exists progress_stage text not null default 'queued';
alter table public.business_compute_jobs
  add column if not exists progress_current bigint not null default 0;
alter table public.business_compute_jobs
  add column if not exists progress_total bigint not null default 1;
alter table public.business_compute_jobs
  add column if not exists progress_updated_at timestamptz not null default now();

create index if not exists idx_business_compute_jobs_cancellable
  on public.business_compute_jobs(job_id, status)
  where status in ('queued','failed','leased','running');

do $do$
begin
  if exists (select 1 from pg_roles where rolname = 'costflow_business') then
    grant select, update on table public.business_compute_jobs to costflow_business;
  end if;
end
$do$;
