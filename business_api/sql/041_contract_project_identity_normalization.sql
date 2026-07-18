-- Replace legacy contract project-name identities with the exact cloud project UUID/key.
-- This is an adapter-only identity normalization: preserve the existing business
-- revision while temporarily bypassing the stale-write guard for these two
-- migration-owned updates.  ALTER TABLE is transactional, so a failed migration
-- restores the trigger state together with the data.

alter table public.cloud_contract_ledger
  disable trigger cf_reject_stale_write;

with unique_projects as (
  select org_id, project_name, min(project_id) as project_id
  from public.cloud_project_master
  where coalesce(is_deleted,0)=0 and coalesce(project_name,'')<>''
  group by org_id, project_name
  having count(*)=1
)
update public.cloud_contract_ledger contract
set project_id=project.project_id,
    updated_at=now()
from unique_projects project
where contract.org_id=project.org_id
  and contract.project_id=project.project_name
  and contract.project_id<>project.project_id;

alter table public.cloud_contract_ledger
  enable trigger cf_reject_stale_write;

alter table public.cloud_contract_ledger_lines
  disable trigger cf_reject_stale_write;

update public.cloud_contract_ledger_lines line
set project_id=contract.project_id,
    updated_at=now()
from public.cloud_contract_ledger contract
where line.org_id=contract.org_id
  and line.contract_id=contract.id
  and line.project_id is distinct from contract.project_id;

alter table public.cloud_contract_ledger_lines
  enable trigger cf_reject_stale_write;
