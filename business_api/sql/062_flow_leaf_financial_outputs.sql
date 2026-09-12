-- Keep the previous resolved output while the next FLOW input is being built.
alter table public.business_flow_leaf_financial_fingerprints
    add column input_active boolean not null default true,
    add column published_project_id text,
    add column output_hash text,
    add constraint flow_leaf_output_fingerprint_shape check (
        (published_project_id is null and output_hash is null)
        or (published_project_id is not null and output_hash ~ '^[0-9a-f]{64}$')
    );
