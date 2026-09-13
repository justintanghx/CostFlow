-- Keep existing v1 bindings readable; only newly published roots opt into v2.
alter table public.business_project_content_heads
  drop constraint business_project_content_heads_manifest_check;
alter table public.business_project_content_heads
  add constraint business_project_content_heads_manifest_check
  check(jsonb_typeof(manifest)='object'
    and coalesce(manifest->>'schema' in ('project_bucket_root.v1','project_bucket_root.v2'),false));
