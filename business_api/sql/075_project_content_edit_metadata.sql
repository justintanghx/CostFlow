-- Small mutable presentation bindings; no source/financial/candidate bodies.
-- Existing heads are populated only by a verified subsequent full publication.
alter table public.business_project_content_heads add column edit_metadata jsonb
  check(edit_metadata is null or jsonb_typeof(edit_metadata)='object');
