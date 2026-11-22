-- Preserve each source-bound allocation through inline/process projection and
-- attribution reads. Defaults keep existing rows readable before the rebuild.
-- This additive migration does not rebuild or delete any ledger or flow data.
alter table public.business_flow_projection_leaf_rows
  add column if not exists contract_allocation jsonb not null default '{}'::jsonb;

alter table public.business_contract_attribution_rows
  add column if not exists allocations_json text not null default '[]';
