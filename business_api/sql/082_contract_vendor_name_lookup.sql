-- Match the exact trim/case identity and deterministic vendor-ID tie break
-- used by the contract directory, without materializing the whole directory
-- for each assigned contract in a FLOW row.
create index cloud_vendor_master_contract_name_idx
  on public.cloud_vendor_master(org_id,lower(btrim(vendor_name)),vendor_id)
  include(vendor_name) where coalesce(is_deleted,0)=0;
