-- Source-scoped fingerprint revisions may both start at 1. Job identity is
-- globally unique; revision identity is unique only within the source scope.
alter table if exists public.business_source_fingerprint_outputs
  drop constraint if exists business_source_fingerprint_outputs_pkey;

alter table if exists public.business_source_fingerprint_outputs
  drop constraint if exists business_source_fingerprint_outputs_job_id_key;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conrelid='public.business_source_fingerprint_outputs'::regclass
      and contype='p'
  ) then
    alter table public.business_source_fingerprint_outputs
      add constraint business_source_fingerprint_outputs_pkey primary key (job_id);
  end if;
end $$;

create unique index if not exists idx_business_source_fingerprint_scope_revision
  on public.business_source_fingerprint_outputs(source_key, output_revision);
