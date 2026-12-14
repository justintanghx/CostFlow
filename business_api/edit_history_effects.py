"""Domain-owned inverses for editable inputs, never database snapshot replay."""

from __future__ import annotations

import json
from copy import deepcopy
from decimal import Decimal

from .leaf_cell_overrides import LEAF_EDIT_FIELDS
from .repository import MutationRejected
from .split_edit_inputs import SPLIT_EDIT_FIELDS, SPLIT_INPUT_FIELDS, automatic_input

# Every SQL identifier below is server-owned. Only the original typed mutation
# can choose a supported field; stored history never grants a broader write.
_LABELS = {
    "amount": ("金额", "Amount"), "split_amount": ("拆分金额", "Split amount"),
    "cost_code": ("科目代码", "Cost code"), "recognized_cost_code": ("识别科目", "Recognized cost code"),
    "payee": ("收款单位", "Recipient"), "vendor_id": ("供应商", "Supplier"),
    "include_in_dynamic": ("计入动态", "Include in dynamic cost"),
    "remark": ("备注", "Note"), "unincurred": ("待发生成本", "Pending cost"),
    "unincurred_remark": ("待发生成本备注", "Pending cost note"),
    "override_pending_cost_note": ("待发生成本备注", "Pending cost note"),
    "recognized_vendor_name": ("识别供应商", "Recognized supplier"),
    "attributed_contract": ("归属合同分配行", "Assigned contract allocation"),
    "recognized_project_name": ("识别项目", "Recognized project"),
    "worker_name": ("工人名称", "Worker name"), "labor_trade": ("工种", "Trade"),
    "day_rate": ("日薪", "Daily rate"), "hour_rate": ("时薪", "Hourly rate"),
    "scope_cost_code": ("科目代码", "Cost code"), "recognized_name": ("识别收款单位", "Recognized recipient"),
    "supplier_name": ("供应商名称", "Supplier name"), "vendor_scope_of_work": ("工作范围", "Scope of work"),
    "vendor_scope_cost_codes": ("承包范围对应科目代码", "Scope cost codes"),
    "project_info_project_name": ("项目名称", "Project name"), "project_info_project_id": ("项目编号", "Project number"),
    "project_info_is_sub_row": ("是否为子行", "Is sub-row"),
    "description": ("科目释义", "Cost code description"), "desc_zh": ("中文释义", "Chinese description"),
    "scope_en": ("英文范围", "English scope"), "scope_zh": ("中文范围", "Chinese scope"),
    "contract_no": ("合同编号", "Contract number"), "contract_name": ("合同名称", "Contract name"),
    "contract_amount": ("合同金额", "Contract amount"), "signed_date": ("签订日期", "Signing date"),
    "contract_kind": ("合同类型", "Contract type"), "contracting_method": ("承包方式", "Contracting method"),
    "award_status": ("发包状态", "Award status"), "project_id": ("项目", "Project"),
    "paid_at": ("付款日期", "Payment date"), "pay_date": ("付款日期", "Payment date"),
    "source_link": ("链接", "Link"), "cost_item": ("成本事项", "Cost item"),
    "cost_desc": ("成本说明", "Cost description"), "project_name": ("项目名称", "Project name"),
}


def _json_value(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def targets_for(body):
    from .budget_edit_history import budget_tab_target, budget_update_target
    from .budget_move_history import move_targets
    from .contract_edit_history import contract_target
    from .custom_column_history import column_target
    from .master_edit_history import master_target
    from .off_process_edit_history import off_process_target
    from .postgres_mutations import (
        _canonical_entity_parts,
        _cell_state_identity,
        _descriptor_field_key,
    )
    from .project_input_history import project_input_target
    from .split_structure_history import structure_target

    field = _descriptor_field_key(body)
    moved_budget = move_targets(body)
    if moved_budget:
        return moved_budget
    structural = structure_target(body)
    if structural:
        return [structural]
    budget_tab = budget_tab_target(body) or budget_update_target(body)
    if budget_tab:
        return [budget_tab]
    column = column_target(body)
    if column:
        return [column]
    master = master_target(body)
    if master:
        return [master]
    contract = contract_target(body)
    if contract:
        return [contract]
    off_process = off_process_target(body)
    if off_process:
        return [off_process]
    project_input = project_input_target(body)
    if project_input:
        return [project_input]
    if body.entity_type == "contract_row_override" and body.operation == "upsert":
        return [{"table": "cloud_contract_row_overrides", "keys": {"row_id": body.entity_id},
                 "fields": ["contract_ids_json", "is_deleted"], "value_field": "contract_ids_json"}]
    if body.entity_type == "split_row" and body.operation == "update" and field in SPLIT_EDIT_FIELDS:
        targets = [{"table": "split_rows", "keys": {"row_id": body.entity_id},
                 "fields": [*SPLIT_INPUT_FIELDS, "leaf_overrides_json"],
                 "value_field": field}]
        if field == "attributed_contract":
            targets.append({"table": "cloud_contract_row_overrides", "keys": {"row_id": body.entity_id},
                            "fields": ["contract_ids_json", "raw_json", "is_deleted"],
                            "value_field": "contract_ids_json", "split_assignment_guard": True})
        elif field in {"split_amount", "recognized_cost_code", "recognized_project_name"}:
            targets.append({"table": "cloud_contract_row_overrides", "keys": {"row_id": body.entity_id},
                            "fields": ["contract_ids_json", "raw_json", "is_deleted"],
                            "value_field": "contract_ids_json", "split_assignment_guard": True,
                            "allocation_input_guard": True})
        return targets
    if body.entity_type == "cell_state" and body.operation == "upsert":
        record_id, column = _cell_state_identity(body)
        if column not in {"include_in_dynamic", "remark"}:
            return []
        return [{"table": "cell_state", "keys": {"record_id": record_id, "column": column},
                 "fields": ["value", "source", "is_user_modified", "is_deleted"],
                 "value_field": "value"}]
    if (body.entity_type == "vendor_resolution_override" and body.operation == "upsert"
            and field == "recognized_vendor_name"):
        return [{"table": "cell_state", "keys": {"record_id": int(body.entity_id), "column": column},
                 "fields": ["value", "source", "is_user_modified", "is_deleted"], "value_field": "value"}
                for column in ("recognized_vendor_id", "recognized_vendor_name")]
    if body.entity_type == "cost_code_override" and body.operation == "upsert":
        project_id, cost_code, field_key = _canonical_entity_parts(
            body, "project_id", "cost_code", "field_key", require_payload_keys=True,
        )
        if field_key not in {"incurred_manual", "unincurred", "unincurred_remark"}:
            return []
        return [{"table": "cloud_cost_code_overrides",
                 "keys": {"project_id": project_id, "cost_code": cost_code, "field_key": field_key},
                 "fields": ["override_value", "default_value_at_edit", "reason", "is_deleted"],
                 "value_field": "override_value"}]
    if body.entity_type == "project_cost_override" and body.operation == "upsert":
        project_id, field_key = _canonical_entity_parts(body, "project_id", "field_key")
        if field_key != "override_pending_cost_note":
            return []
        return [{"table": "cloud_project_cost_overrides",
                 "keys": {"project_id": project_id, "field_key": field_key},
                 "fields": ["override_value", "default_value_at_edit", "reason", "is_deleted"],
                 "value_field": "override_value"}]
    return []


def _where(target, org_id):
    from psycopg import sql

    keys = {"org_id": org_id, **target["keys"]}
    return sql.SQL(" and ").join(sql.SQL("{}=%s").format(sql.Identifier(key)) for key in keys), tuple(keys.values())


def recorded_effect_targets(expected, effects):
    """Accept the precise pre-allocation-guard split history, no arbitrary targets."""
    actual = [item["target"] for item in effects]
    if actual == expected:
        return expected
    if len(expected) == 2 and expected[-1].get("allocation_input_guard") and actual == expected[:1]:
        return expected[:1]
    if (len(expected) == len(actual) == 1 and expected[0]["table"] == "cloud_project_budget_versions"
            and isinstance(actual[0], dict) and isinstance(actual[0].get("keys"), dict)):
        version_id = actual[0]["keys"].get("version_id")
        keys = expected[0]["keys"]
        # A new current version changes the guarded row, not restoration rules.
        # Reject version-only drift; never replay saved inputs onto either row.
        if (isinstance(version_id, str) and version_id and "version_id" in keys
                and actual[0] == {**expected[0], "keys": {**keys, "version_id": version_id}}):
            raise MutationRejected(409, "edit_history_conflict",
                                   "current budget version changed after your edit; nothing was restored")
    raise MutationRejected(409, "edit_history_rules_changed", "this edit's restoration rules changed")


async def read_effects(cur, body, user, *, lock=False, before_forward=False, recorded_effects=None):
    from psycopg import sql

    result = []
    from .budget_edit_history import budget_current_targets
    from .contract_edit_history import contract_targets
    from .split_structure_history import read_structure_rows, structure_targets

    structural = await structure_targets(cur, body, user)
    targets = structural or await contract_targets(cur, body, user) or await budget_current_targets(cur, body, user) or targets_for(body)
    if recorded_effects is not None:
        targets = recorded_effect_targets(targets, recorded_effects)
    structural_rows = await read_structure_rows(cur, structural, user, lock=lock) if structural else {}
    for target in targets:
        if structural:
            row = structural_rows[target["table"]].get(target["keys"]["row_id"], {})
        else:
            where, values = _where(target, user.org_id)
            query = sql.SQL("select * from {} where {}{}").format(
                sql.Identifier(target["table"]), where, sql.SQL(" for update" if lock else ""),
            )
            await cur.execute(query, values)
            row = dict(await cur.fetchone() or {})
        related = []
        if target.get("budget_move"):
            from .budget_move_history import move_relations

            related = await move_relations(cur, target, user, exists=bool(row))
            if row:
                current_ids = [item["version_id"] for item in related[0]["budget_move"]["versions"]
                               if item["is_current"] and not item["is_deleted"]]
                row["current_version_id"] = current_ids[0] if len(current_ids) == 1 else None
        elif target["table"] == "cloud_project_budget_tabs":
            from .budget_edit_history import budget_versions_guard

            related = await budget_versions_guard(cur, target, user)
            current_ids = [item["version_id"] for item in related if item["is_current"] and not item["is_deleted"]]
            if body.operation == "set_current" and len(current_ids) != 1:
                raise MutationRejected(409, "edit_history_conflict", "current budget version is missing or ambiguous; refresh before editing")
            if row:
                row["current_version_id"] = current_ids[0] if len(current_ids) == 1 else None
        if row and target["table"] == "cloud_project_budget_versions":
            from .budget_edit_history import prepare_budget_inputs

            prepare_budget_inputs(row)
        if row and target["table"] == "cloud_project_master":
            from .master_edit_history import project_master_inputs

            project_master_inputs(row)
        if target["table"] == "cloud_project_profile":
            row = {key: format(value.normalize(), "f") if isinstance(value, Decimal) else value for key, value in row.items()}
        for name, column in target.get("json_fields", {}).items():
            raw = row.get(column) or {}
            if isinstance(raw, str):
                raw = json.loads(raw)
            if row:
                row[name] = raw.get(name, "")
        state = _json_value({key: row.get(key) for key in target["fields"]}) if row else None
        if target["table"] in {"cloud_project_profile", "cloud_custom_cell_values"} and row.get("is_deleted"):
            state = None
        if not row and target["table"] == "split_rows" and before_forward and not target.get("split_creation"):
            state = _json_value(await automatic_input(cur, body, user))
        if target["table"] == "split_rows" and state is not None:
            if "leaf_overrides_json" in target["fields"]:
                state.setdefault("leaf_overrides_json", "{}")
            # Projection NUMERIC and legacy input DOUBLE/TEXT can encode the
            # same amount differently; preserve one exact decimal history form.
            if state.get("split_amount") is not None:
                state["split_amount"] = str(Decimal(str(state["split_amount"])).normalize())
            if row:
                row["split_amount"] = state["split_amount"]
        if target["table"] == "cloud_project_budget_versions":
            from .budget_edit_history import budget_tab_guard

            related = await budget_tab_guard(cur, target, user)
        if target["table"] == "cloud_custom_columns":
            from .custom_column_history import column_cells_guard

            related = await column_cells_guard(cur, target, user)
        if target["table"] == "cloud_custom_cell_values":
            from .project_input_history import custom_column_guard

            related = _json_value(await custom_column_guard(cur, target, user, lock=lock))
        if target["table"] == "cloud_off_process_payments":
            from .off_process_edit_history import payment_parent_guard

            related = await payment_parent_guard(cur, body, row, user)
        if target["table"] == "cloud_contract_row_overrides" and not target.get("split_assignment_guard"):
            from .flow_history_identity import assignment_relations

            related = _json_value(await assignment_relations(cur, body.entity_id, org_id=user.org_id))
        if target["table"] == "cloud_off_process_cost" and row:
            await cur.execute(
                """select payment_id,revision,is_deleted from cloud_off_process_payments
                where org_id=%s and off_process_cost_id=%s order by payment_id""",
                (user.org_id, row["off_process_cost_id"]),
            )
            related = _json_value([dict(item) for item in await cur.fetchall()])
        if target["table"] == "split_rows" and not target.get("split_descendant"):
            from .split_structure import split_history_relations

            related = _json_value(await split_history_relations(cur, target["keys"]["row_id"], org_id=user.org_id,
                                                               lock=lock, record_id=target.get("record_id")))
        if target["table"] == "cell_state":
            # Source revisions protect same-value changes and record identity
            # replacement without binding history to disposable projections.
            from .flow_history_identity import source_relations

            related = _json_value(await source_relations(cur, target["keys"]["record_id"], org_id=user.org_id, lock=lock))
        result.append({"target": target, "state": state, "row_state": _json_value(row),
                       "revision": int(row.get("revision") or 0),
                       "related": related})
    return result


def effects_between(before, after):
    result = []
    for previous, current in zip(before, after, strict=True):
        if previous["target"] != current["target"]:
            raise MutationRejected(409, "edit_history_identity_changed", "edit identity changed")
        result.append({
            "target": previous["target"], "before": previous["state"], "after": current["state"],
            "before_revision": previous["revision"], "after_revision": current["revision"],
            "guard_revision": current["revision"], "related": current["related"],
        })
        if previous["target"]["table"] == "cloud_project_budget_tabs":
            result[-1]["before_versions"] = deepcopy(previous["related"])
            result[-1]["after_versions"] = deepcopy(current["related"])
        if previous["target"].get("split_structure") and not previous["target"].get("split_descendant"):
            result[-1]["before_related"] = deepcopy(previous["related"])
            result[-1]["after_related"] = deepcopy(current["related"])
        if previous["target"]["table"] == "cloud_project_budget_versions" and previous["state"] != current["state"]:
            from .budget_edit_history import budget_values
            from .budget_input_delta import budget_input_delta

            result[-1]["budget_delta"] = budget_input_delta(budget_values(previous["row_state"]), budget_values(current["row_state"]))
    return result if any(item["before"] != item["after"] for item in result) else []


async def describe_edit(cur, body, before, after, user, *, effects=None):
    from .postgres_mutations import _descriptor_field_key
    from .repository import _job_project_ids

    project_ids = sorted(set(_job_project_ids(body)))
    if body.entity_type == "custom_column":
        from .custom_column_history import column_description

        return column_description(body, before, after), project_ids
    if body.entity_type in {"off_process_cost", "off_process_payment"}:
        project_ids = sorted(set(project_ids) | {
            str(item["row_state"]["project_id"]) for item in (*before, *after) if item["row_state"].get("project_id")
        } | {str(related["parent"]["project_id"]) for item in (*before, *after) for related in item["related"]
             if related.get("parent", {}).get("project_id")})
    if body.entity_type == "project_master":
        project_ids = sorted(set(project_ids) | {body.entity_id})
    if body.entity_type in {"contract_ledger", "contract_ledger_line"}:
        project_ids = sorted(set(project_ids) | {str(item["state"]["project_id"]) for item in (*before, *after)
                                                if item["state"] and item["state"].get("project_id")})
    if body.entity_type == "split_row":
        project_ids = sorted(set(project_ids) | {
            str(item["state"]["recognized_project_id"]) for item in (*before, *after)
            if item["state"] and item["state"].get("recognized_project_id")
        })
    project_names = []
    if project_ids:
        await cur.execute(
            "select project_name from cloud_project_master where org_id=%s and project_id=any(%s::text[]) order by project_id",
            (user.org_id, project_ids),
        )
        project_names = [str(row["project_name"] or "") for row in await cur.fetchall()]
    if body.entity_type == "split_row" and body.operation in {"insert", "delete", "restore"}:
        from .split_structure_history import structure_description

        return await structure_description(cur, body, before, after, user, project_names), project_ids
    identity_zh, identity_en = "业务记录", "Business record"
    if body.entity_type == "project_budget_version":
        if body.operation == "rename":
            source, destination = (item["target"]["keys"]["project_id"] for item in after)
            await cur.execute("select project_id,project_name from cloud_project_master where org_id=%s and project_id=any(%s::text[])",
                              (user.org_id, [source, destination]))
            names = {row["project_id"]: row["project_name"] for row in await cur.fetchall()}
            return {"zh": f"预算工作表 · 重挂项目 {names[source]} → {names[destination]}",
                    "en": f"Budget sheet · Move project {names[source]} → {names[destination]}"}, project_ids
        if body.operation == "set_current":
            from .budget_selection_history import selection_description

            return await selection_description(cur, before, after, user, project_names), project_ids
        if body.operation == "update_current":
            from .budget_edit_history import budget_update_description

            return budget_update_description(before, after, effects, project_names), project_ids
        label = (after[0]["state"] or before[0]["state"] or {}).get("tab_alias") or " / ".join(project_names)
        return {"zh": f"预算工作表 {label} · {'删除' if body.operation == 'soft_delete' else '恢复'}",
                "en": f"Budget sheet {label} · {'Delete' if body.operation == 'soft_delete' else 'Restore'}"}, project_ids
    from .master_edit_history import master_label

    master_identity = await master_label(cur, body, user)
    if master_identity:
        identity_zh, identity_en = master_identity
    if body.entity_type in {"contract_ledger", "contract_ledger_line"}:
        state = after[0]["state"] or before[0]["state"] or {}
        if body.entity_type == "contract_ledger_line":
            await cur.execute("select contract_no,contract_name from cloud_contract_ledger where org_id=%s and id=%s",
                              (user.org_id, state.get("contract_id")))
            state = dict(await cur.fetchone() or {})
        label = " / ".join(str(state[key]) for key in ("contract_no", "contract_name") if state.get(key))
        identity_zh, identity_en = f"合同 {label}", f"Contract {label}"
        if body.entity_type == "contract_ledger_line":
            identity_zh += " · 拆分行"
            identity_en += " · Split row"
    if body.entity_type == "off_process_cost":
        await cur.execute(
            "select cost_item,payee from cloud_off_process_cost where org_id=%s and id=%s",
            (user.org_id, body.entity_id),
        )
        row = dict(await cur.fetchone() or {})
        label = " / ".join(str(row[key]) for key in ("cost_item", "payee") if row.get(key))
        identity_zh = f"无流程成本 {label}".strip()
        identity_en = f"Off-process cost {label}".strip()
    elif body.entity_type == "off_process_payment":
        state = after[0]["state"] or before[0]["state"] or {}
        label = " / ".join(str(state[key]) for key in ("payee", "paid_at") if state.get(key))
        identity_zh, identity_en = f"付款 {label}".strip(), f"Payment {label}".strip()
    elif body.entity_type in {"cell_state", "vendor_resolution_override", "split_row", "contract_row_override"}:
        identity_clause = "leaf.row_id=%s" if body.entity_type in {"split_row", "contract_row_override"} else "leaf.record_id=%s"
        identity = before[0]["target"]["keys"].get("row_id", before[0]["target"]["keys"].get("record_id"))
        await cur.execute(
            """select distinct source.request_no from business_flow_projection_leaf_rows leaf
            join source_transactions source on source.org_id=leaf.org_id and source.source_key=leaf.source_key
              and source.record_key=leaf.record_key where leaf.org_id=%s and """ + identity_clause,
            (user.org_id, identity),
        )
        numbers = " / ".join(str(row["request_no"] or "") for row in await cur.fetchall())
        identity_zh, identity_en = f"流程 {numbers}".strip(), f"Flow {numbers}".strip()
        if body.entity_type == "split_row":
            await cur.execute("select sort_order from split_rows where org_id=%s and row_id=%s",
                              (user.org_id, body.entity_id))
            split_number = int((await cur.fetchone() or {}).get("sort_order") or 0) + 1
            identity_zh += f" · 拆分行 {split_number}"
            identity_en += f" · Split row {split_number}"
    elif body.entity_type == "cost_code_override":
        code = before[0]["target"]["keys"]["cost_code"]
        identity_zh, identity_en = f"科目 {code}", f"Cost code {code}"
    field = _descriptor_field_key(body)
    labels = _LABELS.get(field, ("编辑", "Edit"))
    if body.entity_type == "project_profile":
        from .project_input_history import PROFILE_LABELS

        identity_zh, identity_en = "项目资料", "Project information"
        labels = PROFILE_LABELS[field]
    elif body.entity_type == "custom_cell_value":
        from .project_input_history import custom_cell_label

        (identity_zh, identity_en), labels = await custom_cell_label(cur, before[0]["target"], user)
    value_index = 1 if body.entity_type == "vendor_resolution_override" else 0
    value_field = before[value_index]["target"]["value_field"]
    automatic_value = ""
    contract_labels = {}
    contract_assignment = body.entity_type == "contract_row_override" or (
        body.entity_type == "off_process_cost" and field == "contract_ids"
    )

    def assigned_ids(state):
        if body.entity_type == "contract_row_override":
            return json.loads((state or {}).get("contract_ids_json") or "[]")
        raw = (state or {}).get("raw_json") or {}
        raw = json.loads(raw) if isinstance(raw, str) else raw
        return raw.get("contract_ids") or []

    if contract_assignment:
        labels = ("归属合同", "Assigned contract")
        ids = {identity for item in (before[0], after[0]) for identity in
               assigned_ids(item["state"])}
        if ids:
            await cur.execute("select id,contract_no,contract_name from cloud_contract_ledger where org_id=%s and id=any(%s::text[])",
                              (user.org_id, sorted(ids)))
            contract_labels = {row["id"]: " / ".join(str(row[key]) for key in ("contract_no", "contract_name") if row[key])
                               for row in await cur.fetchall()}
    if body.entity_type == "vendor_resolution_override":
        from .leaf_cell_overrides import recognized_vendor_caption_sql

        record_id = before[0]["target"]["keys"]["record_id"]
        await cur.execute(
            f"""select distinct {recognized_vendor_caption_sql()} as name
            from business_flow_projection_leaf_rows leaf join source_transactions source
              on source.org_id=leaf.org_id and source.source_key=leaf.source_key and source.record_key=leaf.record_key
            left join business_vendor_resolution_rows vendor on vendor.org_id=source.org_id
              and vendor.source_key=source.source_key and vendor.record_key=source.record_key
            where leaf.org_id=%s and leaf.record_id=%s""", (user.org_id, record_id),
        )
        vendor_names = [row["name"] for row in await cur.fetchall()]
        automatic_value = vendor_names[0] if len(vendor_names) == 1 else ""

    def value(snapshot, language):
        state = snapshot["state"]
        if not state or state.get("is_deleted"):
            if automatic_value:
                return f"{automatic_value}（自动）" if language == "zh" else f"{automatic_value} (automatic)"
            return "自动/未设置" if language == "zh" else "Automatic / unset"
        if contract_assignment:
            return " / ".join(contract_labels.get(identity) or ("合同已不可用" if language == "zh" else "Unavailable contract")
                              for identity in assigned_ids(state)) or ("未归属" if language == "zh" else "Unassigned")
        if field == "project_info_is_sub_row":
            return (("是" if state[value_field] else "否") if language == "zh"
                    else ("Yes" if state[value_field] else "No"))
        if body.entity_type == "split_row" and field in LEAF_EDIT_FIELDS:
            overrides = json.loads(state.get("leaf_overrides_json") or "{}")
            return str(overrides[field]) if field in overrides else ("自动" if language == "zh" else "Automatic")
        return str(state.get(value_field) if state.get(value_field) is not None else "")

    result = {}
    for language, identity, label in (("zh", identity_zh, labels[0]), ("en", identity_en, labels[1])):
        prefix = " · ".join(name or ("未命名项目" if language == "zh" else "Unnamed project")
                            for name in project_names)
        action = (("删除" if language == "zh" else "Delete") if body.operation == "delete"
                  else ("恢复" if language == "zh" else "Restore") if body.operation == "restore"
                  else ("新增" if language == "zh" else "Add") if before[value_index]["state"] is None
                  and body.entity_type in {"off_process_cost", "off_process_payment"}
                  else f"{label} {value(before[value_index], language)} → {value(after[value_index], language)}")
        if (body.entity_type in {"off_process_cost", "off_process_payment"} and body.operation == "upsert"
                and not field and before[0]["state"] is not None):
            from .off_process_edit_history import COST_FIELDS, PAYMENT_FIELDS

            fields = COST_FIELDS if body.entity_type == "off_process_cost" else PAYMENT_FIELDS
            previous, current = before[0]["state"], after[0]["state"] or {}
            changes = [f"{_LABELS[key][0 if language == 'zh' else 1]} {previous.get(key) or ''} → {current.get(key) or ''}"
                       for key in fields if key in _LABELS and previous.get(key) != current.get(key)]
            if changes:
                action = "; ".join(changes)
        result[language] = " · ".join(part for part in (prefix, identity, action) if part)[:1200]
    return result, project_ids


def inverse_command(body, effects, *, side):
    from .budget_move_history import move_inverse
    from .budget_selection_history import selection_inverse
    from .split_structure_history import structure_inverse

    moved_budget = move_inverse(body, effects, side=side)
    if moved_budget is not None:
        return moved_budget
    structural = structure_inverse(body, effects, side=side)
    if structural is not None:
        return structural

    selection = selection_inverse(body, effects, side=side)
    if selection is not None:
        return selection
    """Make the audit command describe the value actually being restored."""
    from .budget_edit_history import budget_tab_inverse
    from .contract_edit_history import contract_inverse
    from .custom_column_history import column_inverse
    from .master_edit_history import master_inverse
    from .off_process_edit_history import off_process_inverse

    budget_tab = budget_tab_inverse(body, effects, side=side)
    if budget_tab is not None:
        return budget_tab
    if body.entity_type == "project_budget_version" and body.operation == "update_current":
        return body.model_copy(update={"payload": {"project_id": effects[0]["target"]["keys"]["project_id"],
            "budget_amount": effects[0][side]["budget_amount"], "restored_input_count": len(effects[0]["budget_delta"])}})
    column = column_inverse(body, effects, side=side)
    if column is not None:
        return column
    master = master_inverse(body, effects, side=side)
    if master is not None:
        return master
    contract = contract_inverse(body, effects, side=side)
    if contract is not None:
        return contract
    off_process = off_process_inverse(body, effects, side=side)
    if off_process is not None:
        return off_process
    value_index = 1 if body.entity_type == "vendor_resolution_override" else 0
    target_state = effects[value_index][side]
    payload = deepcopy(body.payload)
    operation = body.operation
    if body.entity_type == "contract_row_override":
        value = json.loads((target_state or {}).get("contract_ids_json") or "[]")
        payload.update(contract_ids=value, new_value=value)
    elif body.entity_type == "split_row" and body.payload.get("field_key") in LEAF_EDIT_FIELDS:
        overrides = json.loads((target_state or {}).get("leaf_overrides_json") or "{}")
        field = body.payload["field_key"]
        # Typed validation precedes exact input-mode restoration below.
        payload["new_value"] = overrides.get(field, "no" if field == "include_in_dynamic" else "")
    else:
        field = effects[value_index]["target"]["value_field"]
        payload["new_value"] = target_state.get(field) if target_state else (
            None if body.entity_type == "project_profile" else
            body.payload["new_value"] if body.entity_type == "vendor_resolution_override" else
            "0" if body.entity_type == "cost_code_override" else
            "no" if body.entity_type == "cell_state" and body.payload.get("column") == "include_in_dynamic" else ""
        )
    return body.model_copy(update={"operation": operation, "payload": payload})


async def apply_inverse(cur, body, user, effects, *, side):
    """Validate through the typed path, then restore its precise input mode."""
    from psycopg import sql

    from .budget_edit_history import apply_budget_update_inverse, budget_current_targets
    from .contract_edit_history import CONTRACT_INPUTS, apply_contract_inverse, contract_targets
    from .postgres_mutations import apply_typed_mutation
    from .split_structure_history import (
        apply_structure_inverse,
        structure_target,
        structure_targets,
    )

    expected_targets = await structure_targets(cur, body, user) or await contract_targets(cur, body, user) or await budget_current_targets(cur, body, user) or targets_for(body)
    recorded_effect_targets(expected_targets, effects)
    if body.entity_type == "project_budget_version" and body.operation == "rename":
        from .budget_move_history import apply_move_inverse

        await apply_move_inverse(cur, body, user, effects, side=side)
        return
    if structure_target(body):
        await apply_structure_inverse(cur, body, user, effects, side=side)
        return
    if body.entity_type == "project_budget_version" and body.operation == "set_current":
        from .budget_selection_history import selection_inverse

        await apply_typed_mutation(cur, selection_inverse(body, effects, side=side), user)
        return
    if body.entity_type == "project_budget_version" and body.operation == "update_current":
        await apply_budget_update_inverse(cur, body, user, effects, side=side)
        return
    if body.entity_type in CONTRACT_INPUTS:
        await apply_contract_inverse(cur, body, user, effects, side=side)
        return
    if body.entity_type == "project_master":
        from .master_edit_history import restore_project_master_inputs

        await restore_project_master_inputs(cur, body, user, effects, side=side)
        return
    replay = inverse_command(body, effects, side=side)
    from .master_edit_history import prepare_master_inverse

    await prepare_master_inverse(cur, replay, user, effects, side=side)
    if body.entity_type == "split_row":
        target = effects[0][side]
        mode = {"recognized_project_name": "recognized_project_state",
                "recognized_cost_code": "recognized_cost_code_state"}.get(effects[0]["target"]["value_field"])
        if target and mode and target.get(mode) not in {"user", "manual_override"}:
            # Returning to automatic/unknown is not selecting that old text in
            # today's master dropdown. Validate the existing typed row through
            # its amount setter; restore only the guarded recognized inputs.
            replay = replay.model_copy(update={
                "field_key": "split_amount",
                "payload": {**replay.payload, "field_key": "split_amount", "new_value": target["split_amount"]},
            })
    if body.entity_type in {"contract_row_override", "cell_state", "vendor_resolution_override", "split_row"}:
        from .postgres_mutations import (
            apply_cell_state_mutation,
            apply_contract_row_override_mutation,
            apply_split_row_mutation,
            apply_vendor_resolution_override_mutation,
        )

        handler = {"contract_row_override": apply_contract_row_override_mutation,
                   "cell_state": apply_cell_state_mutation,
                   "vendor_resolution_override": apply_vendor_resolution_override_mutation,
                   "split_row": apply_split_row_mutation}[body.entity_type]
        await handler(cur, replay, user, restoring_history=True)
    else:
        await apply_typed_mutation(cur, replay, user)
    if body.entity_type == "custom_column":
        return  # Typed column upsert/deletion restores exactly its input fields.
    # The typed handler already advanced the row revision and validated present
    # permissions, dictionary/parent identity, values and deletion state.
    for effect in effects:
        target = effect["target"]
        desired = effect[side]
        if target.get("allocation_input_guard") and effect["before"] == effect["after"]:
            continue  # The typed edit did not invalidate this assignment.
        values = dict(desired) if desired is not None else {"is_deleted": 1}
        if desired is None and target["table"] == "cell_state":
            values.update(source="auto", is_user_modified=0)
        if "is_deleted" in values:
            deleted = bool(values["is_deleted"])
            deleted_expression = sql.SQL("now()" if deleted else "null")
        else:
            deleted_expression = sql.SQL("null")
        json_fields = target.get("json_fields", {})
        assignments = []
        parameters = []
        for key, value in values.items():
            if key in json_fields:
                assignments.append(sql.SQL("{}=jsonb_set(coalesce(nullif({},''),'{{}}')::jsonb,%s,%s::jsonb,true)::text").format(
                    sql.Identifier(json_fields[key]), sql.Identifier(json_fields[key])))
                parameters.extend(([key], json.dumps(value)))
            else:
                assignments.append(sql.SQL("{}=%s").format(sql.Identifier(key)))
                if key in target.get("jsonb_fields", ()):
                    from psycopg.types.json import Jsonb

                    value = Jsonb(value)
                parameters.append(value)
        assignments.append(sql.SQL("deleted_at={}").format(deleted_expression))
        if target["table"].startswith("cloud_"):
            # Every physical mirror write obeys production OCC. The public edit
            # token advances once in business_revisions for the whole command.
            assignments.append(sql.SQL("revision=revision+1,updated_at=now()"))
        where, keys = _where(target, user.org_id)
        await cur.execute(
            sql.SQL("update {} set {} where {}").format(
                sql.Identifier(target["table"]), sql.SQL(",").join(assignments), where,
            ), (*parameters, *keys),
        )


def check_effect_guards(current, effects, *, side):
    if len(current) != len(effects):
        raise MutationRejected(409, "edit_history_rules_changed", "this edit's scope changed")
    for row, effect in zip(current, effects, strict=True):
        desired = effect[side]
        actual = row["state"]
        # Undo of first creation preserves a tombstone and its revision.
        equivalent = actual == desired or desired is None and bool(actual and actual.get("is_deleted"))
        if (row["target"] != effect["target"] or row["revision"] != effect["guard_revision"]
                or not equivalent or row["related"] != effect["related"]):
            changed_fields = [key for key in effect["target"]["fields"]
                              if (actual or {}).get(key) != (desired or {}).get(key)]
            raise MutationRejected(409, "edit_history_conflict",
                                   "a record or its related inputs changed after your edit; nothing was restored"
                                   f" (fields={','.join(changed_fields)}, revision={row['revision']},"
                                   f" expected={effect['guard_revision']})")
