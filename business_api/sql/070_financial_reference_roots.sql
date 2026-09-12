-- Version the integrity algorithm explicitly; historical value roots retain
-- their original meaning and are never rewritten.
alter table public.business_project_rollup_outputs add column content_hash_schema text
  not null default 'project_values.v1'
  check(content_hash_schema in ('project_values.v1','project_refs.v1'));
