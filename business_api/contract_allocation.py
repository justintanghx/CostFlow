"""Atomic assignment of one current contract allocation to one flow leaf."""

import json

from .repository import MutationRejected


async def apply_leaf_contract_allocation(cur, body, user, existing, *, restoring_history=False):
    row_id = body.entity_id
    project_id = str(existing.get("recognized_project_id") or "")
    await cur.execute("select is_leaf from business_flow_projection_leaf_rows where org_id=%s and row_id=%s",
                      (user.org_id, row_id))
    leaf = await cur.fetchone()
    if not leaf or not leaf["is_leaf"]:
        raise MutationRejected(409, "leaf_required", "select one current leaf row")
    await cur.execute("select revision,is_deleted from cloud_contract_row_overrides where org_id=%s and row_id=%s for update",
                      (user.org_id, row_id))
    assignment = await cur.fetchone()
    active_assignment_revision = int(assignment["revision"]) if assignment and not assignment["is_deleted"] else 0
    expected_assignment = body.payload.get("expected_assignment_revision")
    if not restoring_history and (type(expected_assignment) is not int
            or expected_assignment != active_assignment_revision):
        raise MutationRejected(409, "contract_assignment_changed", "contract assignment changed; refresh and retry")
    line_id = str(body.payload.get("new_value") or "").strip()
    contract_ids = []
    recognized = None
    if line_id:
        await cur.execute("""select line.id,line.contract_id,line.revision,line.scope_cost_code,line.split_amount,
            coalesce(nullif(line.project_id,''),contract.project_id) as project_id
            from cloud_contract_ledger_lines line join cloud_contract_ledger contract
              on contract.org_id=line.org_id and contract.id=line.contract_id
            where line.org_id=%s and line.id=%s and coalesce(line.is_deleted,0)=0
              and coalesce(contract.is_deleted,0)=0 for update of line,contract""", (user.org_id, line_id))
        line = await cur.fetchone()
        if (not line or line["project_id"] != project_id
                or (not str(line.get("scope_cost_code") or "").strip() and line.get("split_amount") in (None, ""))):
            raise MutationRejected(409, "contract_allocation_unavailable", "select a current allocation in this project")
        expected_allocation = body.payload.get("expected_allocation_revision")
        if not restoring_history and (type(expected_allocation) is not int or expected_allocation != int(line["revision"])):
            raise MutationRejected(409, "contract_allocation_changed", "contract allocation changed; refresh and retry")
        contract_ids = [str(line["contract_id"])]
        await cur.execute("select code,description from cloud_cost_code_dict where org_id=%s and code=%s and coalesce(is_deleted,0)=0",
                          (user.org_id, str(line.get("scope_cost_code") or "")))
        dictionary = await cur.fetchone()
        recognized = (str((dictionary or {}).get("code") or ""), str((dictionary or {}).get("description") or ""))
    from .manual_source_amounts import edited_overrides

    overrides = edited_overrides(existing, "attributed_contract")
    overrides["attributed_contract"] = line_id
    if recognized is None:
        await cur.execute("""update split_rows set leaf_overrides_json=%s,is_user_modified=1,
            updated_at=extract(epoch from now()),revision=revision+1 where org_id=%s and row_id=%s""",
                          (json.dumps(overrides, ensure_ascii=False, sort_keys=True), user.org_id, row_id))
    else:
        await cur.execute("""update split_rows set leaf_overrides_json=%s,recognized_cost_code=%s,
            recognized_cost_code_desc=%s,recognized_cost_code_state='user',is_user_modified=1,
            updated_at=extract(epoch from now()),revision=revision+1 where org_id=%s and row_id=%s""",
                          (json.dumps(overrides, ensure_ascii=False, sort_keys=True), *recognized, user.org_id, row_id))
    await cur.execute("""insert into cloud_contract_row_overrides(
        org_id,row_id,contract_ids_json,created_at,updated_at,revision,is_deleted,deleted_at,raw_json)
        values(%s,%s,%s,now(),now(),1,0,null,%s)
        on conflict(org_id,row_id) do update set contract_ids_json=excluded.contract_ids_json,
        updated_at=now(),revision=cloud_contract_row_overrides.revision+1,is_deleted=0,deleted_at=null,raw_json=excluded.raw_json""",
                      (user.org_id, row_id, json.dumps(contract_ids), json.dumps({"allocation_line_id": line_id})))
