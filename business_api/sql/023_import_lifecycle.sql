-- Preview/confirm durable state contract; apply only through the environment gate.
alter table if exists public.file_import_runs
  add column if not exists preview_token_hash text,
  add column if not exists preview_report jsonb not null default '{}'::jsonb,
  add column if not exists confirmed_at timestamptz,
  add column if not exists cancelled_at timestamptz;
do $$ begin
  if to_regclass('public.file_import_runs') is not null and not exists (
    select 1 from pg_constraint where conname = 'file_import_runs_lifecycle_status_check'
  ) then
    alter table public.file_import_runs add constraint file_import_runs_lifecycle_status_check
      check (status in ('uploaded','validating','awaiting_confirmation','applying','succeeded','failed','cancelled')) not valid;
  end if;
end;
$$;
