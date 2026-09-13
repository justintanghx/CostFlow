-- A display-only edit does not allocate a financial revision. Keep immutable
-- packet identities distinct even when they share that financial generation.
alter table public.business_project_runtime_snapshots
  drop constraint business_project_runtime_snapshots_pkey;
alter table public.business_project_runtime_snapshots
  add primary key(org_id,project_id,revision,view_key,contract_version,content_hash);
