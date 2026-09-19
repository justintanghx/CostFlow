-- Preserve the exact lowercase 64-character hexadecimal domain. A quantified
-- PostgreSQL regular expression is expensive for every full-index node insert.
-- Validate the equivalent predicate before replacing the old named constraint.
-- The migration runner applies this transactionally; business rows and hashes
-- are unchanged. No foreign key, RLS policy or identity check is removed.
alter table public.business_flow_content_nodes
  add constraint flow_content_nodes_row_hash_hex_v2
  check(length(row_hash)=64 and row_hash !~ '[^0-9a-f]') not valid;
alter table public.business_flow_content_nodes
  validate constraint flow_content_nodes_row_hash_hex_v2;
alter table public.business_flow_content_nodes
  drop constraint business_flow_content_nodes_row_hash_check;
alter table public.business_flow_content_nodes
  rename constraint flow_content_nodes_row_hash_hex_v2
  to business_flow_content_nodes_row_hash_check;
