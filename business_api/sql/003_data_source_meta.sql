create table if not exists data_source_meta (
  source_key text primary key,
  updated_at double precision not null default 0,
  status text not null default '',
  detail text not null default '',
  excel_path text not null default ''
);
