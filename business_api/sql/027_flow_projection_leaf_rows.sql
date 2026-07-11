-- Durable automatic/manual leaf tree for the flow projection worker.

create table if not exists public.business_flow_projection_leaf_rows (
  org_id text not null,
  source_key text not null,
  record_key text not null,
  record_id bigint not null,
  row_id text not null,
  parent_row_id text,
  level integer not null,
  sort_order integer not null,
  is_leaf boolean not null,
  project_name text not null default '',
  cost_code text not null default '',
  recognized_project_id text not null default '',
  recognized_project_state text not null default '',
  recognized_project_name text not null default '',
  recognized_cost_code text not null default '',
  recognized_cost_code_state text not null default '',
  recognized_cost_code_desc text not null default '',
  split_amount numeric not null default 0,
  is_user_modified boolean not null default false,
  source_batch_id text not null default '',
  output_revision bigint not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key(org_id, source_key, record_key, row_id)
);

create index if not exists business_flow_projection_leaf_rows_record_idx
  on public.business_flow_projection_leaf_rows(org_id, record_id, sort_order, row_id);
create index if not exists business_flow_projection_leaf_rows_revision_idx
  on public.business_flow_projection_leaf_rows(output_revision, source_key, record_key);

alter table public.business_flow_projection_outputs
  add column if not exists leaf_rows integer not null default 0;

do $$
begin
  if exists (select 1 from pg_roles where rolname='anon') then
    revoke all privileges on table business_flow_projection_leaf_rows from anon;
  end if;
  if exists (select 1 from pg_roles where rolname='authenticated') then
    revoke all privileges on table business_flow_projection_leaf_rows from authenticated;
  end if;
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select,insert,update,delete on business_flow_projection_leaf_rows
      to costflow_business;
  end if;
end
$$;
