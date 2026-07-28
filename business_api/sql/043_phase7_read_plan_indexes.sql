-- Phase 7 recovery: materialize Python-bound matching keys and bound read plans.

alter table public.business_flow_projection_leaf_rows
  add column if not exists contract_match_code text
  generated always as (
    coalesce(
      nullif(btrim(recognized_cost_code), ''),
      btrim(cost_code),
      ''
    )
  ) stored;

alter table public.business_flow_projection_leaf_rows
  add column if not exists contract_match_section_code text
  generated always as (
    case
      when array_length(
        string_to_array(
          coalesce(
            nullif(btrim(recognized_cost_code), ''),
            btrim(cost_code),
            ''
          ),
          '-'
        ),
        1
      ) = 3
      then
        split_part(
          coalesce(
            nullif(btrim(recognized_cost_code), ''),
            btrim(cost_code),
            ''
          ),
          '-',
          1
        )
        || '-'
        || split_part(
          coalesce(
            nullif(btrim(recognized_cost_code), ''),
            btrim(cost_code),
            ''
          ),
          '-',
          2
        )
        || '-0000'
      else ''
    end
  ) stored;

alter table public.business_flow_projection_leaf_rows
  add column if not exists contract_match_division_code text
  generated always as (
    case
      when array_length(
        string_to_array(
          coalesce(
            nullif(btrim(recognized_cost_code), ''),
            btrim(cost_code),
            ''
          ),
          '-'
        ),
        1
      ) = 3
      then
        split_part(
          coalesce(
            nullif(btrim(recognized_cost_code), ''),
            btrim(cost_code),
            ''
          ),
          '-',
          1
        )
        || '-00-0000'
      else ''
    end
  ) stored;

create index if not exists idx_business_flow_leaf_global_contract_row
  on public.business_flow_projection_leaf_rows(org_id, row_id)
  where level in (0, 3);

create index if not exists idx_business_flow_leaf_global_contract_code
  on public.business_flow_projection_leaf_rows(
    org_id,
    contract_match_code,
    row_id
  )
  where level in (0, 3);

create index if not exists idx_business_flow_leaf_global_contract_section
  on public.business_flow_projection_leaf_rows(
    org_id,
    contract_match_section_code,
    row_id
  )
  where level in (0, 3);

create index if not exists idx_business_flow_leaf_global_contract_division
  on public.business_flow_projection_leaf_rows(
    org_id,
    contract_match_division_code,
    row_id
  )
  where level in (0, 3);

create index if not exists idx_business_flow_leaf_active_source_identity
  on public.business_flow_projection_leaf_rows(
    org_id,
    source_key,
    record_key,
    output_revision desc
  )
  where is_leaf = true;

create index if not exists idx_source_transactions_active_identity
  on public.source_transactions(source_key, record_key)
  include(source_batch_id)
  where coalesce(is_deleted, 0) = 0;

alter table public.business_vendor_resolution_rows
  add column if not exists effective_match_key text;

create index if not exists idx_business_vendor_resolution_coverage_identity
  on public.business_vendor_resolution_rows(
    org_id,
    source_key,
    record_key
  )
  include(source_batch_id, flow_output_revision, effective_match_key);

create index if not exists idx_business_vendor_resolution_effective_match
  on public.business_vendor_resolution_rows(
    org_id,
    effective_match_key,
    source_key,
    record_key
  );
