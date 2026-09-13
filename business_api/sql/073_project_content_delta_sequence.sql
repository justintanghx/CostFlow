-- The transfer hash/revision anchor a full snapshot; the manifest may advance
-- through committed deltas without pretending a new full transfer exists.
alter table public.business_project_content_heads add column delta_sequence bigint not null default 0 check(delta_sequence>=0);
alter table public.business_project_content_heads add column last_operation_id text;
alter table public.business_project_content_heads add constraint project_content_delta_operation
  check((delta_sequence=0 and last_operation_id is null)
    or (delta_sequence>0 and last_operation_id is not null and length(last_operation_id)>0));
