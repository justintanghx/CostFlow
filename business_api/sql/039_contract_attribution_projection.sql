-- Persist shared canonical contract matching output for cloud-authoritative reads.
create table if not exists public.business_contract_attribution_rows (
  org_id text not null default 'local',
  row_id text not null,
  project_id text not null default '',
  contract_ids_json text not null default '[]',
  output_revision bigint not null,
  updated_at timestamptz not null default now(),
  primary key (org_id, row_id)
);

create index if not exists idx_business_contract_attribution_project
  on public.business_contract_attribution_rows(org_id, project_id, output_revision);

alter table public.business_contract_attribution_rows enable row level security;

do $$
begin
  if exists (select 1 from pg_roles where rolname='costflow_business') then
    grant select,insert,update,delete on public.business_contract_attribution_rows
      to costflow_business;
    if not exists (
      select 1 from pg_policies
      where schemaname='public' and tablename='business_contract_attribution_rows'
        and policyname='costflow_business_contract_attribution'
    ) then
      create policy costflow_business_contract_attribution
        on public.business_contract_attribution_rows for all to costflow_business
        using (true) with check (true);
    end if;
  end if;
end $$;
