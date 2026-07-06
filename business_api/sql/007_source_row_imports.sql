create table if not exists source_import_batches (
  source_batch_id text primary key,
  source_key text not null,
  source_kind text not null default 'source_rows',
  source_detail text not null default '',
  rows_imported integer not null default 0,
  rows_skipped integer not null default 0,
  imported_at double precision not null default 0,
  raw_json jsonb not null default '{}'::jsonb
);

create index if not exists idx_source_import_batches_source_imported
  on source_import_batches(source_key, imported_at desc);

create table if not exists source_transactions (
  source_key text not null,
  record_key text not null,
  flow_type text not null default '',
  request_no text not null default '',
  status text not null default '',
  desc_project text not null default '',
  has_attachment text not null default '',
  url text not null default '',
  attachment_count text not null default '',
  desc_reason text not null default '',
  desc_details text not null default '',
  desc_cost_code text not null default '',
  sw_cost_code text not null default '',
  payer text not null default '',
  payee text not null default '',
  amount text not null default '',
  flow_split_amount text not null default '',
  sw_split_amount text not null default '',
  d_door_numbers text not null default '',
  fg_door_numbers text not null default '',
  desc_project_addr text not null default '',
  sw_project_addr text not null default '',
  split_row_type text not null default '',
  split_basis text not null default '',
  remark text not null default '',
  source_artifact_path text not null default '',
  source_sheet text not null default '',
  source_row integer,
  source_record_id text not null default '',
  imported_at double precision not null default 0,
  updated_at double precision not null default 0,
  raw_json jsonb not null default '{}'::jsonb,
  source_batch_id text not null default '',
  primary key (source_key, record_key)
);

create index if not exists idx_source_transactions_source_imported
  on source_transactions(source_key, imported_at desc);
