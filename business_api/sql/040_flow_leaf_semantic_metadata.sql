-- Persist the SplitEngine semantic basis and warnings on every authoritative leaf.

alter table public.business_flow_projection_leaf_rows
  add column if not exists split_basis text not null default '',
  add column if not exists warning_flags jsonb not null default '[]'::jsonb;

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
