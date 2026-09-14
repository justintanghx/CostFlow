-- Separate data identity from delivery cursors; no source bodies or task lists.
-- Existing heads remain unsealed until a fenced complete read registers them.
alter table public.business_flow_content_heads add column data_input_hash text
  check(data_input_hash is null or data_input_hash ~ '^[0-9a-f]{64}$');
