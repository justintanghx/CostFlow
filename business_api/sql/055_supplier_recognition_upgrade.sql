-- Keep standard and automatically supplemented suppliers distinguishable.
alter table public.cloud_vendor_master
  add column if not exists is_supplemental boolean not null default false,
  add column if not exists recognition_aliases jsonb not null default '[]'::jsonb;

-- A preserved input identity can still require one recognition algorithm upgrade.
alter table public.business_vendor_resolution_rows
  add column if not exists recognition_schema_version text not null default '';
