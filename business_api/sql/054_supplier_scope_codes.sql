-- Supplier defaults are master data, independent of recognized flow codes.
-- Empty automatic results and explicit manual clearing are distinct states.
alter table public.cloud_vendor_master
  add column if not exists scope_cost_codes text not null default '',
  add column if not exists scope_codes_manual boolean not null default false,
  add column if not exists scope_codes_input_hash text not null default '';
