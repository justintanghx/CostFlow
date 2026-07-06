create table if not exists data_source_meta (
  source_key text primary key,
  updated_at double precision not null default 0,
  status text not null default '',
  detail text not null default '',
  excel_path text not null default ''
);

create table if not exists external_cost_snapshots (
  source_key text not null,
  cost_code text not null,
  incurred_cost double precision not null default 0,
  pending_cost double precision,
  dynamic_cost double precision,
  source_record_id text not null default '',
  request_no text not null default '',
  updated_at double precision not null default 0,
  imported_at double precision not null default 0,
  raw_json jsonb not null default '{}'::jsonb,
  primary key (source_key, cost_code)
);

create index if not exists idx_external_cost_snapshots_cost_code
  on external_cost_snapshots(cost_code);
