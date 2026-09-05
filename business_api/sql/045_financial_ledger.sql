-- Project financial ledgers are shared authority. Import parsing stays local;
-- one typed project mutation publishes ledger, links and cost changes together.
create table if not exists public.business_financial_ledgers (
  org_id text not null,
  project_id text not null,
  revision bigint not null default 1,
  version_id text not null,
  rule_version text not null,
  ledger_lines jsonb not null default '[]'::jsonb,
  import_context jsonb not null default '{}'::jsonb,
  flow_content_hash text not null,
  updated_by text not null,
  updated_at timestamptz not null default now(),
  primary key(org_id,project_id)
);

create table if not exists public.business_financial_ledger_links (
  org_id text not null,
  project_id text not null,
  line_id text not null,
  cost_id text,
  payment_id uuid,
  applied_cost_revision bigint,
  applied_payment_revision bigint,
  retired boolean not null default false,
  preservation_reason text not null default '',
  primary key(org_id,project_id,line_id),
  foreign key(org_id,project_id) references public.business_financial_ledgers(org_id,project_id)
    deferrable initially deferred
);

create table if not exists public.business_financial_ledger_flags (
  org_id text not null,
  project_id text not null,
  record_id bigint not null,
  source_key text not null,
  record_key text not null,
  before_state jsonb not null,
  applied_revision bigint not null,
  retired boolean not null default false,
  preservation_reason text not null default '',
  primary key(org_id,project_id,record_id)
);

create table if not exists public.business_financial_ledger_comparisons (
  org_id text not null,
  project_id text not null,
  row_kind text not null check(row_kind in ('flow','off_process')),
  row_id text not null,
  ledger_revision bigint not null,
  status text not null,
  ledger_amount numeric,
  flow_amount numeric,
  line_refs jsonb not null default '[]'::jsonb,
  project_names jsonb not null default '[]'::jsonb,
  reason text not null default '',
  is_deleted integer not null default 0,
  primary key(org_id,project_id,row_kind,row_id)
);

do $ledger_security$
declare table_name text;
begin
  foreach table_name in array array[
    'business_financial_ledgers','business_financial_ledger_links',
    'business_financial_ledger_flags','business_financial_ledger_comparisons'
  ] loop
    execute format('alter table public.%I enable row level security',table_name);
    execute format('revoke all on public.%I from public,anon,authenticated',table_name);
    execute format('grant select,insert,update on public.%I to costflow_business',table_name);
    execute format('drop policy if exists costflow_business_ledger on public.%I',table_name);
    execute format(
      'create policy costflow_business_ledger on public.%I for all to costflow_business using (org_id=''local'') with check (org_id=''local'')',
      table_name
    );
  end loop;
end
$ledger_security$;
