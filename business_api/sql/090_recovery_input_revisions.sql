-- Input submissions and computation both advance the existing OCC revision.
-- Recovery budgets need a separate counter, written ONLY by input commit paths.
-- Zero is an unknown pre-migration generation, not proof of current inputs.
-- Keep existing RLS, grants and OCC semantics unchanged.
alter table public.business_dependency_revisions
  add column input_revision bigint not null default 0 check (input_revision >= 0);
create index business_dependency_input_revisions
  on public.business_dependency_revisions(org_id,scope_key) where input_revision>0;
create index business_projection_recovery_targets
  on public.business_mutations using gin ((payload->'recovery_targets') jsonb_path_ops)
  where entity_type='compute_projection' and operation='bootstrap';
