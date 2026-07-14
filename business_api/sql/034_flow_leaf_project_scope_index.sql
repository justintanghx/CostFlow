-- CostFlow 2.2.2: selective project-scoped reads over immutable flow leaves.
-- The partial key matches flow/payment/metrics predicates and stable page order.

create index if not exists idx_business_flow_projection_leaf_project_scope
  on public.business_flow_projection_leaf_rows(
    org_id,
    recognized_project_id,
    source_key,
    record_key,
    row_id
  )
  where is_leaf = true;
