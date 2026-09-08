-- Nullable seals preserve eager publishers and the verified rollback reader.
-- Only the deferred publisher writes a seal, after checking all input scopes.
alter table public.business_project_rollup_snapshot_rows
  add column input_proof jsonb,
  add column input_hash text,
  add constraint project_financial_input_seal_shape check (
    (input_proof is null and input_hash is null)
    or (input_proof is not null and input_hash is not null
        and jsonb_typeof(input_proof)='object' and input_hash ~ '^[0-9a-f]{64}$')
  );
