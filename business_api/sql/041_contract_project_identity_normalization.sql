-- Replace legacy contract project-name identities with the exact cloud project UUID/key.

with unique_projects as (
  select org_id, project_name, min(project_id) as project_id
  from public.cloud_project_master
  where coalesce(is_deleted,0)=0 and coalesce(project_name,'')<>''
  group by org_id, project_name
  having count(*)=1
)
update public.cloud_contract_ledger contract
set project_id=project.project_id,
    updated_at=now(),
    revision=contract.revision+1
from unique_projects project
where contract.org_id=project.org_id
  and contract.project_id=project.project_name
  and contract.project_id<>project.project_id;

update public.cloud_contract_ledger_lines line
set project_id=contract.project_id,
    updated_at=now(),
    revision=line.revision+1
from public.cloud_contract_ledger contract
where line.org_id=contract.org_id
  and line.contract_id=contract.id
  and line.project_id is distinct from contract.project_id;
