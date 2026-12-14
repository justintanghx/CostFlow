"""Typed PostgreSQL business mutations for cloud-authoritative writes."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from costflow.schema import split_multi_token
from costflow.services.permission_contract import ROLE_SUPER_ADMIN, canonical_role

from .models import MutationDryRunRequest, UserContext
from .repository import (
    MutationRejected,
    _normalize_financial_decimal,
    _validate_typed_mutation_revision_contract,
)

ORG_ID = "local"
PROJECT_PROFILE_FIELDS = frozenset(
    {
        "project_type",
        "cost_owner",
        "latest_progress",
        "area_type",
        "house_type",
        "construction_type",
        "zone",
        "occupancy_group",
        "plot_area",
        "floor_count",
        "main_living_area",
        "main_floor_1_area",
        "main_floor_2_area",
        "main_floor_3_area",
        "main_garage_area",
        "main_porch_area",
        "main_balcony_deck_area",
        "main_exterior_wall_area",
        "main_roof_area",
        "adu_living_area",
        "adu_garage_area",
        "adu_porch_area",
        "adu_balcony_deck_area",
        "adu_exterior_wall_area",
        "adu_roof_area",
        "show_in_cost_summary",
    }
)
MutationHandler = Callable[[Any, MutationDryRunRequest, UserContext], Awaitable[None]]


async def apply_typed_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    _validate_typed_mutation_revision_contract(body)
    handler = MUTATION_HANDLERS.get((body.operation, body.entity_type))
    if handler is None:
        raise MutationRejected(
            400, "unregistered_typed_mutation", "mutation is not implemented for PostgreSQL"
        )
    await handler(cur, body, user)


async def read_authoritative_mutation(
    cur,
    body: MutationDryRunRequest,
    *,
    user: UserContext | None = None,
) -> dict[str, Any]:
    if body.entity_type == "project_profile":
        return await read_project_profile(cur, str(body.entity_id or ""))
    if body.entity_type == "project_master":
        return await _read_project_master(cur, str(body.entity_id or ""))
    if body.entity_type == "vendor_master":
        return await _read_vendor_master(cur, str(body.entity_id or ""))
    if body.entity_type == "project_cost_override":
        project_id = str(body.payload.get("project_id") or body.entity_id or "").split(":", 1)[0]
        field_key = str(
            body.payload.get("field_key") or str(body.entity_id or "").rpartition(":")[2]
        )
        await cur.execute(
            "select * from cloud_project_cost_overrides where org_id=%s and project_id=%s and field_key=%s",
            (ORG_ID, project_id, field_key),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "custom_column":
        view_key, _, column_key = str(body.entity_id or "").partition(":")
        await cur.execute(
            "select * from cloud_custom_columns where org_id=%s and view_key=%s and column_key=%s",
            (
                ORG_ID,
                str(body.payload.get("view_key") or view_key),
                str(body.payload.get("column_key") or column_key),
            ),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "custom_cell_value":
        view_key, row_key, column_key = str(body.entity_id or "").split(":", 2)
        await cur.execute(
            "select * from cloud_custom_cell_values where org_id=%s and view_key=%s and row_key=%s and column_key=%s",
            (ORG_ID, view_key, row_key, column_key),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "project_budget_version":
        project_id = (
            str(body.payload.get("new_project_id") or "").strip()
            if body.operation == "rename"
            else _canonical_project_id(body)
        )
        version_id = str(
            body.payload.get("version_id")
            or (body.payload.get("version") or {}).get("version_id")
            or ""
        )
        await cur.execute(
            """select * from cloud_project_budget_versions
            where org_id=%s and project_id=%s and (%s='' or version_id=%s)
            order by coalesce(is_current,0) desc, updated_at desc
            limit 1""",
            (ORG_ID, project_id, version_id, version_id),
        )
        authoritative = dict(await cur.fetchone() or {})
        await cur.execute(
            "select * from cloud_project_budget_tabs where org_id=%s and project_id=%s",
            (ORG_ID, project_id),
        )
        authoritative["budget_tab"] = dict(await cur.fetchone() or {})
        return authoritative
    if body.entity_type == "contract_row_override":
        row_id = str(body.entity_id or "").strip()
        await cur.execute(
            "select * from cloud_contract_row_overrides where org_id=%s and row_id=%s",
            (ORG_ID, row_id),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "user_column_pref":
        if user is None:
            raise MutationRejected(
                500,
                "authenticated_user_required",
                "user preference reread requires the authenticated user",
            )
        view_key = str(body.payload.get("view_key") or body.entity_id or "").strip()
        await cur.execute(
            """select * from cloud_user_column_preferences
            where org_id=%s and user_id=%s and view_key=%s""",
            (ORG_ID, user.user_id, view_key),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "cell_state":
        record_id, column = _cell_state_identity(body)
        await cur.execute(
            """select * from cell_state
            where org_id=%s and record_id=%s and "column"=%s""",
            (ORG_ID, record_id, column),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "cost_code_override":
        project_id, cost_code, field_key = _canonical_entity_parts(
            body,
            "project_id",
            "cost_code",
            "field_key",
            require_payload_keys=True,
        )
        await cur.execute(
            """select * from cloud_cost_code_overrides
            where org_id=%s and project_id=%s and cost_code=%s and field_key=%s""",
            (ORG_ID, project_id, cost_code, field_key),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "contract_vendor_resolution_override":
        contract_id = str(body.entity_id or "").strip()
        await cur.execute(
            """select custom.*,contract.vendor_name as source_vendor_name,
              array(
                select distinct project_id from (
                  select contract.project_id as project_id
                  union all
                  select line.project_id
                  from cloud_contract_ledger_lines line
                  where line.org_id=contract.org_id
                    and line.contract_id=contract.id
                    and coalesce(line.is_deleted,0)=0
                ) contract_projects
                where nullif(btrim(project_id),'') is not null
                order by project_id
              ) as project_ids
            from cloud_contract_ledger contract
            left join cloud_custom_cell_values custom
              on custom.org_id=contract.org_id
             and custom.view_key='contract_ledger'
             and custom.row_key=contract.id
             and custom.column_key='recognized_vendor_id'
             and coalesce(custom.is_deleted,0)=0
            where contract.org_id=%s and contract.id=%s
              and coalesce(contract.is_deleted,0)=0""",
            (ORG_ID, contract_id),
        )
        authoritative = dict(await cur.fetchone() or {})
        vendor_id = str(authoritative.get("value") or "").strip()
        if vendor_id:
            await cur.execute(
                """select vendor_name from cloud_vendor_master
                where org_id=%s and vendor_id=%s and coalesce(is_deleted,0)=0""",
                (ORG_ID, vendor_id),
            )
            vendor = dict(await cur.fetchone() or {})
            authoritative["recognized_vendor_id"] = vendor_id
            authoritative["recognized_vendor_name"] = str(
                vendor.get("vendor_name") or ""
            ).strip()
        return authoritative
    if body.entity_type == "vendor_resolution_override":
        record_id = _required_int(body.entity_id, field="record_id")
        await cur.execute(
            """select "column",coalesce(value,'') as value
            from cell_state where org_id=%s and record_id=%s
              and "column"=any(%s::text[]) and coalesce(is_deleted,0)=0
            order by "column"
            """,
            (ORG_ID, record_id, ["recognized_vendor_id", "recognized_vendor_name"]),
        )
        values = {
            str(row.get("column") or ""): str(row.get("value") or "")
            for row in await cur.fetchall()
        }
        await cur.execute(
            """select distinct leaf.source_key,leaf.record_key,
            leaf.recognized_project_id as project_id
            from business_flow_projection_leaf_rows leaf
            join source_transactions source
              on source.source_key=leaf.source_key and source.record_key=leaf.record_key
            where leaf.org_id=%s and leaf.record_id=%s and leaf.is_leaf=true
              and coalesce(source.is_deleted,0)=0
            order by leaf.source_key,leaf.record_key,leaf.recognized_project_id""",
            (ORG_ID, record_id),
        )
        identities = [dict(row) for row in await cur.fetchall()]
        if not identities:
            from .flow_history_identity import retained_flow_identities

            identities = await retained_flow_identities(cur, record_id, org_id=user.org_id if user else ORG_ID)
        await cur.execute(
            "select revision from business_revisions where entity_key=%s",
            (f"vendor_resolution_override:{record_id}",),
        )
        revision_row = dict(await cur.fetchone() or {})
        source_records = sorted(
            {
                (
                    str(row.get("source_key") or "").strip(),
                    str(row.get("record_key") or "").strip(),
                )
                for row in identities
                if str(row.get("source_key") or "").strip()
                and str(row.get("record_key") or "").strip()
            }
        )
        return {
            "record_id": record_id,
            "recognized_vendor_id": values.get("recognized_vendor_id", ""),
            "recognized_vendor_name": values.get("recognized_vendor_name", ""),
            "source_records": [
                {"source_key": source_key, "record_key": record_key}
                for source_key, record_key in source_records
            ],
            "project_ids": sorted(
                {
                    str(row.get("project_id") or "").strip()
                    for row in identities
                    if str(row.get("project_id") or "").strip()
                }
            ),
            "authoritative_revision": int(revision_row.get("revision") or 0),
        }
    if body.entity_type == "flow_amount_override":
        record_id = _required_int(body.entity_id, field="record_id")
        await cur.execute(
            """select distinct leaf.source_key,leaf.record_key,
            leaf.recognized_project_id as project_id,source.amount as source_amount
            from business_flow_projection_leaf_rows leaf
            join source_transactions source
              on source.org_id=leaf.org_id
             and source.source_key=leaf.source_key and source.record_key=leaf.record_key
            where leaf.org_id=%s and leaf.record_id=%s and leaf.is_leaf=true
              and coalesce(source.is_deleted,0)=0
            order by leaf.source_key,leaf.record_key,leaf.recognized_project_id""",
            (ORG_ID, record_id),
        )
        identities = [dict(row) for row in await cur.fetchall()]
        await cur.execute(
            """select coalesce(value,'') as value from cell_state
            where org_id=%s and record_id=%s and "column"='amount'
              and coalesce(is_deleted,0)=0""",
            (ORG_ID, record_id),
        )
        amount_row = dict(await cur.fetchone() or {})
        await cur.execute(
            "select revision from business_revisions where entity_key=%s",
            (f"flow_amount_override:{record_id}",),
        )
        revision_row = dict(await cur.fetchone() or {})
        source_records = sorted(
            {
                (
                    str(row.get("source_key") or "").strip(),
                    str(row.get("record_key") or "").strip(),
                )
                for row in identities
                if str(row.get("source_key") or "").strip()
                and str(row.get("record_key") or "").strip()
            }
        )
        source_amounts = {
            str(row.get("source_amount") or "").strip() for row in identities
        }
        source_amount = next(iter(source_amounts)) if len(source_amounts) == 1 else ""
        effective_amount = str(amount_row.get("value") or source_amount)
        return {
            "record_id": record_id,
            "source_amount": source_amount,
            "flow_amount": effective_amount,
            "source_records": [
                {"source_key": source_key, "record_key": record_key}
                for source_key, record_key in source_records
            ],
            "project_ids": sorted(
                {
                    str(row.get("project_id") or "").strip()
                    for row in identities
                    if str(row.get("project_id") or "").strip()
                }
            ),
            "authoritative_revision": int(revision_row.get("revision") or 0),
        }
    if body.entity_type == "cost_report_snapshot":
        await cur.execute(
            "select * from cloud_cost_snapshots where org_id=%s and id=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "financial_ledger":
        from .financial_ledger_accounting import read_ledger

        ledger = await read_ledger(cur, str(body.entity_id or ""), org_id=user.org_id)
        if ledger:
            ledger["financial_changed"] = bool(ledger.get("import_context", {}).get("financial_changed"))
        return ledger
    if body.entity_type == "off_process_cost":
        row_id = str(body.entity_id or "").strip()
        await cur.execute(
            "select * from cloud_off_process_cost where org_id=%s and id=%s",
            (ORG_ID, row_id),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "off_process_payment":
        payment_id = str(body.entity_id or "").strip()
        if body.operation == "upsert":
            await cur.execute(
                """select * from cloud_off_process_payments
                where org_id=%s and off_process_cost_id=%s and idempotency_key=%s""",
                (
                    ORG_ID,
                    str(body.payload.get("off_process_cost_id") or "").strip(),
                    str(body.payload.get("idempotency_key") or body.client_mutation_id).strip(),
                ),
            )
        else:
            await cur.execute(
                "select * from cloud_off_process_payments where org_id=%s and payment_id=%s",
                (ORG_ID, payment_id),
            )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "split_row":
        from .leaf_cell_overrides import LEAF_EDIT_FIELDS

        await cur.execute(
            "select * from split_rows where org_id=%s and row_id=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        persisted = dict(await cur.fetchone() or {})
        if persisted:
            overrides = json.loads(persisted.get("leaf_overrides_json") or "{}")
            persisted.update({field: overrides[field] for field in LEAF_EDIT_FIELDS if field in overrides})
            return persisted
        if body.operation != "delete" and (body.operation != "update" or _descriptor_field_key(body) not in {
            "recognized_project_name",
            "recognized_cost_code",
            "split_amount",
        }.union(LEAF_EDIT_FIELDS)):
            return {}
        await cur.execute(
            """select leaf.*,leaf.output_revision as revision,
              leaf.output_revision as authoritative_revision
            from business_flow_projection_leaf_rows leaf
            where leaf.org_id=%s and leaf.row_id=%s and (%s or leaf.is_leaf=true)
            order by leaf.source_key,leaf.record_key""",
            (ORG_ID, str(body.entity_id or "").strip(), body.operation == "delete"),
        )
        projected = [dict(row) for row in await cur.fetchall()]
        if len(projected) > 1:
            raise MutationRejected(
                409,
                "ambiguous_projection_row",
                "flow projection row identity is ambiguous",
            )
        return projected[0] if projected else {}
    if body.entity_type == "contract_ledger":
        await cur.execute(
            "select contract.*,coalesce(r.revision,contract.revision) as authoritative_revision "
            "from cloud_contract_ledger contract left join business_revisions r on r.entity_key='contract_ledger:'||contract.id "
            "where contract.org_id=%s and contract.id=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "contract_ledger_line":
        await cur.execute(
            "select line.*,coalesce(r.revision,line.revision) as authoritative_revision "
            "from cloud_contract_ledger_lines line left join business_revisions r on r.entity_key='contract_ledger_line:'||line.id "
            "where line.org_id=%s and line.id=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "cost_code_dict":
        await cur.execute(
            "select * from cloud_cost_code_dict where org_id=%s and code=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "knowledge_base_entry":
        await cur.execute(
            "select * from cloud_knowledge_base_entries where org_id=%s and id=%s",
            (ORG_ID, _required_int(body.entity_id, field="id")),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "reconciliation_result":
        await cur.execute(
            "select * from cloud_reconciliation_results where org_id=%s and record_id=%s",
            (ORG_ID, _required_int(body.entity_id, field="record_id")),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "ai_cost_analysis":
        await cur.execute(
            "select * from ai_cost_analysis where org_id=%s and id=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "source_version_record":
        source_key, version_id = _canonical_entity_parts(body, "source_key", "version_id")
        await cur.execute(
            """select * from cloud_source_version_records
            where org_id=%s and source_key=%s and version_id=%s""",
            (ORG_ID, source_key, version_id),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "project_mapping":
        token = _canonical_mapping_token(body)
        await cur.execute(
            "select * from cloud_project_mapping where org_id=%s and source_project_token=%s",
            (ORG_ID, token),
        )
        mapping = dict(await cur.fetchone() or {})
        await cur.execute(
            """select source_key,record_key,desc_project,desc_project_addr,
            sw_project_addr,raw_json from source_transactions
            where coalesce(is_deleted,0)=0 order by source_key,record_key"""
        )
        affected = [
            {"source_key": _stringify(row.get("source_key")), "record_key": _stringify(row.get("record_key"))}
            for row in (dict(item) for item in await cur.fetchall())
            if token in source_project_tokens(row)
        ]
        return {"mapping": mapping, "affected_sources": affected}
    return {}


async def apply_project_mapping_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    """Persist one mapping decision; the queued flow job performs re-recognition."""
    token = _canonical_mapping_token(body)
    await cur.execute(
        "select * from cloud_project_mapping where org_id=%s and source_project_token=%s for update",
        (ORG_ID, token),
    )
    existing = dict(await cur.fetchone() or {})
    operation = str(body.operation or "").strip()
    if operation == "bind":
        project_id = str(body.payload.get("project_id") or "").strip()
        await _require_project(cur, project_id, user)
        await cur.execute(
            """insert into cloud_project_mapping(org_id,source_project_token,project_id,mapping_state,
            mapping_method,confidence,flow_count,split_amount_total,created_at,updated_at,revision,is_deleted,deleted_at)
            values(%s,%s,%s,'manual_override','manual',1,0,0,now(),now(),1,0,null)
            on conflict(org_id,source_project_token) do update set project_id=excluded.project_id,
            mapping_state=excluded.mapping_state,mapping_method=excluded.mapping_method,
            confidence=excluded.confidence,updated_at=now(),revision=cloud_project_mapping.revision+1,
            is_deleted=0,deleted_at=null""",
            (ORG_ID, token, project_id),
        )
        return
    if not existing:
        raise MutationRejected(404, "entity_not_found", "project mapping no longer exists")
    if operation == "unbind":
        await cur.execute(
            """update cloud_project_mapping set project_id='',mapping_state='unmatched',
            mapping_method='manual',confidence=0,updated_at=now(),revision=revision+1,
            is_deleted=0,deleted_at=null where org_id=%s and source_project_token=%s""",
            (ORG_ID, token),
        )
        return
    if operation == "restore_automatic":
        await cur.execute(
            """update cloud_project_mapping set mapping_state='suggested',mapping_method='automatic',
            is_deleted=1,deleted_at=now(),updated_at=now(),revision=revision+1
            where org_id=%s and source_project_token=%s""",
            (ORG_ID, token),
        )
        return
    raise MutationRejected(400, "unsupported_operation", "unsupported project mapping operation")


async def apply_project_profile_mutation(
    cur, body: MutationDryRunRequest, user: UserContext
) -> None:
    """Apply one validated project-profile field update inside the caller's transaction."""
    project_id = str(body.entity_id or "").strip()
    if not project_id:
        raise MutationRejected(400, "entity_id_required", "project_id is required")
    await cur.execute(
        """
        select 1 from cloud_project_master
        where org_id = %s and project_id = %s and coalesce(is_deleted, 0) = 0
        for update
        """,
        (ORG_ID, project_id),
    )
    if await cur.fetchone() is None:
        raise MutationRejected(404, "entity_not_found", "project row no longer exists")
    field_key = str(body.payload.get("field_key") or "").strip()
    if field_key not in PROJECT_PROFILE_FIELDS:
        raise MutationRejected(400, "unsupported_field", "unsupported project profile field")
    value: Any = body.payload.get("new_value")
    if field_key == "area_type":
        value = _normalize_area_type(value)
    unset = value is None or value == ""
    deleted = "1" if unset else "0"
    cleared = ",".join(
        f"{field}=case when cloud_project_profile.is_deleted=1 then null else cloud_project_profile.{field} end"
        for field in sorted(PROJECT_PROFILE_FIELDS - {field_key})
    )
    # A retained history tombstone has no active profile inputs. Starting a new
    # edit must not resurrect fields from the undone creation. An initial empty
    # save retains only an OCC tombstone and is not a user-visible edit.
    await cur.execute(
        f"""insert into cloud_project_profile(org_id,project_id,{field_key},created_at,updated_at,revision,is_deleted,deleted_at)
        values(%s,%s,%s,now(),now(),1,{deleted},case when {deleted}=1 then now() else null end)
        on conflict(org_id,project_id) do update set {field_key}=excluded.{field_key},{cleared},
        updated_at=excluded.updated_at,revision=cloud_project_profile.revision+1,
        is_deleted=case when cloud_project_profile.is_deleted=1 then {deleted} else 0 end,
        deleted_at=case when cloud_project_profile.is_deleted=1 and {deleted}=1 then now() else null end""",
        (ORG_ID, project_id, value),
    )


async def apply_project_master_mutation(
    cur, body: MutationDryRunRequest, user: UserContext, *, restoring_inputs=None
) -> None:
    project_id = str(body.entity_id or "").strip()
    if not project_id:
        raise MutationRejected(400, "entity_id_required", "project_id is required")
    field = str(body.payload.get("field_key") or "").strip()
    value = str(body.payload.get("new_value") or "").strip()
    await cur.execute(
        "select * from cloud_project_master where org_id=%s and project_id=%s for update",
        (ORG_ID, project_id),
    )
    existing = await cur.fetchone()
    if restoring_inputs is not None:
        # Only guarded personal-history replay supplies this keyword; public
        # payload fields cannot opt into restoring the complete editable input.
        if existing is None or (body.operation == "restore" and not existing["is_deleted"]):
            raise MutationRejected(404, "entity_not_found", "project master row no longer exists")
        deleted = bool(restoring_inputs["is_deleted"])
        if deleted != (body.operation == "delete"):
            raise MutationRejected(409, "edit_history_rules_changed", "project deletion state changed")
        if body.operation == "delete" and existing["is_deleted"]:
            raise MutationRejected(404, "entity_not_found", "project master row no longer exists")
        if not deleted:
            for column in ("project_name", "project_number"):
                value = str(restoring_inputs[column] or "")
                if body.operation == "upsert" and field == "project_info_project_name" and column == "project_name" and not value.strip():
                    raise MutationRejected(400, "project_name_required", "project name is required")
                await _reject_duplicate_master_value(cur, table="cloud_project_master", id_column="project_id",
                    entity_id=project_id, value_column=column, value=value,
                    code="duplicate_project_name" if column == "project_name" else "duplicate_project_number")
        # Imported JSON remains current; history owns only these two legacy
        # child markers. The final state and OCC revision are written together.
        await cur.execute(
            """update cloud_project_master set project_name=%s,project_number=%s,
            is_deleted=%s,deleted_at=case when %s then now() else null end,
            raw_json=(coalesce(raw_json,'{}'::jsonb) - 'is_sub_row' - 'parent_id') || %s::jsonb,
            updated_at=now(),revision=revision+1 where org_id=%s and project_id=%s""",
            (restoring_inputs["project_name"], restoring_inputs["project_number"], int(deleted), deleted,
             _json_payload({key: value for key, value in restoring_inputs["sub_row_inputs"].items()
                            if key in {"is_sub_row", "parent_id"}}), ORG_ID, project_id),
        )
        return
    if body.operation == "delete":
        if existing is None or bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "project master row no longer exists")
        await cur.execute(
            """update cloud_project_master set is_deleted=1, deleted_at=now(),
            updated_at=now(), revision=revision+1 where org_id=%s and project_id=%s
            and coalesce(is_deleted,0)=0""",
            (ORG_ID, project_id),
        )
        return
    if body.operation == "restore":
        if existing is None or not bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "deleted project row no longer exists")
        for column in ("project_name", "project_number"):
            await _reject_duplicate_master_value(cur, table="cloud_project_master", id_column="project_id",
                entity_id=project_id, value_column=column, value=str(existing.get(column) or ""),
                code="duplicate_project_name" if column == "project_name" else "duplicate_project_number")
        await cur.execute(
            """update cloud_project_master set is_deleted=0, deleted_at=null,
            updated_at=now(), revision=revision+1 where org_id=%s and project_id=%s
            and coalesce(is_deleted,0)=1""",
            (ORG_ID, project_id),
        )
        return
    mapping = {
        "project_info_project_name": "project_name",
        "project_info_project_id": "project_number",
    }
    if field == "project_info_is_sub_row":
        if existing is None:
            raise MutationRejected(404, "entity_not_found", "project master row no longer exists")
        raw = existing.get("raw_json") or {}
        if isinstance(raw, str):
            raw = json.loads(raw or "{}")
        raw = dict(raw) if isinstance(raw, dict) else {}
        from .postgres_read_models import _project_is_sub_row

        desired = _is_sub_row(value)
        if desired != _project_is_sub_row({"project_raw_json": raw}):
            # This edit owns the flag and its legacy child marker only.
            # Equal saves preserve encoding and do not create an undo step.
            raw["is_sub_row"] = desired
            if not str(raw.get("parent_id") or "").strip() or raw.get("parent_id") == "__child__":
                raw.pop("parent_id", None)
        await cur.execute(
            """update cloud_project_master set raw_json=%s::jsonb, updated_at=now(),
            revision=revision+1, is_deleted=0, deleted_at=null where org_id=%s and project_id=%s""",
            (_json_payload(raw), ORG_ID, project_id),
        )
        return
    column = mapping.get(field)
    if column is None:
        raise MutationRejected(400, "unsupported_field", "unsupported project master field")
    if field == "project_info_project_name" and not value:
        raise MutationRejected(400, "project_name_required", "project name is required")
    await _reject_duplicate_master_value(
        cur,
        table="cloud_project_master",
        id_column="project_id",
        entity_id=project_id,
        value_column=column,
        value=value,
        code="duplicate_project_name" if column == "project_name" else "duplicate_project_number",
    )
    if existing is None:
        if field != "project_info_project_name":
            raise MutationRejected(404, "entity_not_found", "project master row no longer exists")
        project_number = str(body.payload.get("project_number") or project_id).strip()
        raw = {
            "project_id": project_id,
            "project_number": project_number,
            "project_name": value,
            "parent_id": "",
        }
        await cur.execute(
            """insert into cloud_project_master(org_id,project_id,project_number,project_name,
            raw_json,updated_at,revision,is_deleted,deleted_at)
            values(%s,%s,%s,%s,%s::jsonb,now(),1,0,null)""",
            (ORG_ID, project_id, project_number, value, _json_payload(raw)),
        )
        return
    await cur.execute(
        f"""update cloud_project_master set {column}=%s, updated_at=now(),
        revision=revision+1, is_deleted=0, deleted_at=null where org_id=%s and project_id=%s""",
        (value, ORG_ID, project_id),
    )


async def apply_vendor_master_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    vendor_id = str(body.entity_id or "").strip()
    if not vendor_id:
        raise MutationRejected(400, "entity_id_required", "vendor_id is required")
    field = str(body.payload.get("field_key") or "").strip()
    value = str(body.payload.get("new_value") or "").strip()
    await cur.execute(
        "select * from cloud_vendor_master where org_id=%s and vendor_id=%s for update",
        (ORG_ID, vendor_id),
    )
    existing = await cur.fetchone()
    if body.operation == "delete":
        if existing is None or bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "vendor master row no longer exists")
        await cur.execute(
            """update cloud_vendor_master set is_deleted=1, deleted_at=now(), updated_at=now(),
            revision=revision+1 where org_id=%s and vendor_id=%s and coalesce(is_deleted,0)=0""",
            (ORG_ID, vendor_id),
        )
        return
    if body.operation == "restore":
        if existing is None or not bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "deleted vendor row no longer exists")
        for column in ("vendor_name", "vendor_number"):
            await _reject_duplicate_master_value(cur, table="cloud_vendor_master", id_column="vendor_id",
                entity_id=vendor_id, value_column=column, value=str(existing.get(column) or ""),
                code="duplicate_vendor_name" if column == "vendor_name" else "duplicate_vendor_number")
        await cur.execute(
            """update cloud_vendor_master set is_deleted=0, deleted_at=null, updated_at=now(),
            revision=revision+1 where org_id=%s and vendor_id=%s and coalesce(is_deleted,0)=1""",
            (ORG_ID, vendor_id),
        )
        return
    mapping = {
        "supplier_name": "vendor_name",
        "vendor_id": "vendor_number",
        "vendor_scope_of_work": "scope_of_work",
        "vendor_scope_cost_codes": "scope_cost_codes",
    }
    column = mapping.get(field)
    if column is None:
        raise MutationRejected(400, "unsupported_field", "unsupported vendor master field")
    if field == "supplier_name" and not value:
        raise MutationRejected(400, "vendor_name_required", "vendor name is required")
    if column in {"vendor_name", "vendor_number"}:
        await _reject_duplicate_master_value(
            cur,
            table="cloud_vendor_master",
            id_column="vendor_id",
            entity_id=vendor_id,
            value_column=column,
            value=value,
            code=(
                "duplicate_vendor_name" if column == "vendor_name" else "duplicate_vendor_number"
            ),
        )
    if existing is None:
        if field not in {"supplier_name", "vendor_id"}:
            raise MutationRejected(404, "entity_not_found", "vendor master row no longer exists")
        number = str(
            body.payload.get("vendor_number") or (value if field == "vendor_id" else "")
        ).strip()
        name = value if field == "supplier_name" else ""
        await cur.execute(
            """insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name,
            updated_at,revision,is_deleted,deleted_at)
            values(%s,%s,%s,%s,now(),1,0,null)""",
            (ORG_ID, vendor_id, number, name),
        )
        return
    if field in {"vendor_scope_of_work", "vendor_scope_cost_codes"}:
        from .supplier_scope_codes import supplier_codes

        manual = field == "vendor_scope_cost_codes" or bool(existing.get("scope_codes_manual"))
        try:
            codes = (await supplier_codes(cur, body.payload.get("new_value", ""), manual=True)
                     if field == "vendor_scope_cost_codes" else
                     str(existing.get("scope_cost_codes") or "") if manual else
                     await supplier_codes(cur, value, manual=False))
        except ValueError as exc:
            raise MutationRejected(400, "cost_code_not_in_dictionary", str(exc)) from exc
        await cur.execute(
            """update cloud_vendor_master set scope_of_work=%s,scope_cost_codes=%s,
            scope_codes_manual=%s,updated_at=now(),revision=revision+1
            where org_id=%s and vendor_id=%s and coalesce(is_deleted,0)=0""",
            (value if field == "vendor_scope_of_work" else existing.get("scope_of_work") or "",
             codes, manual, ORG_ID, vendor_id),
        )
        if cur.rowcount != 1:
            raise MutationRejected(404, "entity_not_found", "vendor master row no longer exists")
        return
    alias_assignment = ""
    parameters = [value]
    if field == "supplier_name" and existing.get("vendor_name") != value:
        from psycopg.types.json import Jsonb

        aliases = list(dict.fromkeys([*(existing.get("recognition_aliases") or []), str(existing.get("vendor_name") or "")]))
        alias_assignment = "recognition_aliases=%s,"
        parameters.append(Jsonb([alias for alias in aliases if alias]))
    await cur.execute(
        f"""update cloud_vendor_master set {column} = %s, {alias_assignment} updated_at = now(),
            revision = revision + 1, is_deleted = 0, deleted_at = null
            where org_id = %s and vendor_id = %s and coalesce(is_deleted, 0) = 0""",
        (*parameters, ORG_ID, vendor_id),
    )
    if cur.rowcount != 1:
        raise MutationRejected(404, "entity_not_found", "vendor master row no longer exists")


async def read_project_profile(cur, project_id: str) -> dict[str, Any]:
    await cur.execute(
        """
        select pp.*, coalesce(r.revision, pp.revision, 0) as authoritative_revision
        from cloud_project_profile pp
        left join business_revisions r on r.entity_key = 'project_profile:' || pp.project_id
        where pp.org_id = %s and pp.project_id = %s and coalesce(pp.is_deleted, 0) = 0
        """,
        (ORG_ID, str(project_id or "").strip()),
    )
    row = await cur.fetchone()
    return dict(row or {})


async def _read_project_master(cur, project_id: str) -> dict[str, Any]:
    await cur.execute(
        "select * from cloud_project_master where org_id = %s and project_id = %s",
        (ORG_ID, project_id),
    )
    return dict(await cur.fetchone() or {})


async def _read_vendor_master(cur, vendor_id: str) -> dict[str, Any]:
    await cur.execute(
        "select * from cloud_vendor_master where org_id = %s and vendor_id = %s",
        (ORG_ID, vendor_id),
    )
    return dict(await cur.fetchone() or {})


async def apply_project_cost_override_mutation(
    cur, body: MutationDryRunRequest, user: UserContext
) -> None:
    project_id, field_key = _canonical_entity_parts(body, "project_id", "field_key")
    if field_key != "override_pending_cost_note":
        raise MutationRejected(400, "unsupported_field", "unsupported project cost override field")
    await _require_project(cur, project_id, user)
    await cur.execute(
        """insert into cloud_project_cost_overrides(
            org_id, project_id, field_key, override_value, default_value_at_edit, reason,
            raw_json, revision, is_deleted, created_at, updated_at, deleted_at
        ) values (%s,%s,%s,%s,%s,%s,%s,1,0,now(),now(),null)
        on conflict(org_id,project_id,field_key) do update set
            override_value=excluded.override_value,
            default_value_at_edit=excluded.default_value_at_edit,
            reason=excluded.reason,
            raw_json=excluded.raw_json,
            revision=cloud_project_cost_overrides.revision+1,
            updated_at=now(),
            is_deleted=0,
            deleted_at=null""",
        (
            ORG_ID,
            project_id,
            field_key,
            _stringify(body.payload.get("new_value")),
            _stringify(body.payload.get("default_value_at_edit")),
            _stringify(body.payload.get("reason")),
            _json_payload(body.payload),
        ),
    )


async def apply_custom_column_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    view_key, column_key = _canonical_entity_parts(body, "view_key", "column_key")
    if view_key not in {"project_info", "cost_summary"} or not column_key.startswith("custom_"):
        raise MutationRejected(400, "unsupported_field", "invalid custom column payload")
    await cur.execute(
        """select label, value_type, order_index, created_by, is_fixed, created_at
        from cloud_custom_columns
        where org_id=%s and view_key=%s and column_key=%s
        for update""",
        (ORG_ID, view_key, column_key),
    )
    existing = await cur.fetchone()
    if existing is not None and bool(existing["is_fixed"]):
        raise MutationRejected(
            400, "fixed_column", f"{column_key} is a fixed column and cannot be edited"
        )
    if bool(body.payload.get("is_deleted")):
        if existing is None:
            raise MutationRejected(404, "column_not_found", "custom column no longer exists")
        metadata = _custom_column_metadata(
            view_key=view_key,
            column_key=column_key,
            existing=existing,
            is_deleted=True,
        )
        await cur.execute(
            """update cloud_custom_columns set
                updated_at=now(),
                revision=revision+1,
                is_deleted=1,
                deleted_at=now(),
                raw_json=%s
            where org_id=%s and view_key=%s and column_key=%s""",
            (_json_payload(metadata), ORG_ID, view_key, column_key),
        )
        return

    if "label" in body.payload:
        label = str(body.payload.get("label") or "").strip()
    else:
        label = str(existing["label"] or "").strip() if existing is not None else ""
    if not label:
        raise MutationRejected(400, "label_required", "label is required")
    value_type = str(
        body.payload.get("value_type")
        if body.payload.get("value_type") is not None
        else (existing["value_type"] if existing is not None else "text")
    ).strip() or "text"
    order_value = (
        body.payload.get("order_index")
        if body.payload.get("order_index") is not None
        else (existing["order_index"] if existing is not None else 1000)
    )
    try:
        order_index = int(order_value)
    except (TypeError, ValueError) as exc:
        raise MutationRejected(
            400, "invalid_order_index", "order_index must be an integer"
        ) from exc
    created_by = str(
        (existing["created_by"] if existing is not None else "")
        or body.payload.get("created_by")
        or user.user_id
        or "system"
    ).strip()
    metadata = {
        "view_key": view_key,
        "column_key": column_key,
        "label": label,
        "value_type": value_type,
        "order_index": order_index,
        "created_by": created_by,
        "is_deleted": False,
    }
    await cur.execute(
        """insert into cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index, created_by,
            is_fixed, created_at, updated_at, revision, is_deleted, deleted_at, raw_json
        ) values (%s,%s,%s,%s,%s,%s,%s,0,now(),now(),1,0,null,%s)
        on conflict(org_id,view_key,column_key) do update set
            label=excluded.label,
            value_type=excluded.value_type,
            order_index=excluded.order_index,
            updated_at=now(),
            revision=cloud_custom_columns.revision+1,
            is_deleted=0,
            deleted_at=null,
            raw_json=excluded.raw_json""",
        (
            ORG_ID,
            view_key,
            column_key,
            label,
            value_type,
            order_index,
            created_by,
            _json_payload(metadata),
        ),
    )


def _custom_cell_project_id(body: MutationDryRunRequest) -> str:
    """Bind project cells to their canonical row, independent of client claims."""
    view_key, row_key, column_key = _canonical_entity_parts(
        body, "view_key", "row_key", "column_key"
    )
    is_metrics_override = view_key == "metrics" and column_key in {
        "mx_benchmark",
        "mc_benchmark",
    }
    is_custom_project_cell = view_key in {"project_info", "cost_summary"} and column_key.startswith(
        "custom_"
    )
    if not is_metrics_override and not is_custom_project_cell:
        raise MutationRejected(400, "unsupported_field", "invalid custom cell payload")
    if is_metrics_override:
        expected_prefix = "code-" if column_key == "mx_benchmark" else "contract-"
        if not row_key.startswith(expected_prefix) or not row_key.removeprefix(expected_prefix):
            raise MutationRejected(400, "invalid_entity_id", "metrics override row key is invalid")
        return ""
    claimed = str(body.payload.get("project_id") or row_key).strip()
    if claimed != row_key:
        raise MutationRejected(400, "project_scope_mismatch", "custom cell project must match its row")
    return row_key


async def apply_custom_cell_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    view_key, row_key, column_key = _canonical_entity_parts(body, "view_key", "row_key", "column_key")
    project_id = _custom_cell_project_id(body)
    if not project_id:
        _require_global_editor(user)
    else:
        await _require_project(cur, project_id, user)
        await cur.execute(
            "select 1 from cloud_custom_columns where org_id=%s and view_key=%s and column_key=%s and coalesce(is_deleted,0)=0 for share",
            (ORG_ID, view_key, column_key),
        )
        if await cur.fetchone() is None:
            raise MutationRejected(404, "column_not_found", "custom column is unavailable")
    metadata = {
        "view_key": view_key,
        "row_key": row_key,
        "column_key": column_key,
        "project_id": project_id,
        "value": _stringify(body.payload.get("new_value")),
        "source_window": str(body.payload.get("source_window") or view_key).strip(),
    }
    deleted = "1" if metadata["value"] == "" else "0"
    await cur.execute(
        f"""insert into cloud_custom_cell_values(
            org_id, view_key, row_key, column_key, value, created_at, updated_at,
            revision, is_deleted, deleted_at, raw_json
        ) values (%s,%s,%s,%s,%s,now(),now(),1,{deleted},case when {deleted}=1 then now() else null end,%s)
        on conflict(org_id,view_key,row_key,column_key) do update set
            value=excluded.value,
            revision=cloud_custom_cell_values.revision+1,
            updated_at=now(),
            is_deleted=case when cloud_custom_cell_values.is_deleted=1 then {deleted} else 0 end,
            deleted_at=case when cloud_custom_cell_values.is_deleted=1 and {deleted}=1 then now() else null end,
            raw_json=excluded.raw_json""",
        (
            ORG_ID,
            view_key,
            row_key,
            column_key,
            _stringify(body.payload.get("new_value")),
            _json_payload(metadata),
        ),
    )


async def apply_user_column_pref_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
) -> None:
    view_key = str(body.payload.get("view_key") or body.entity_id or "").strip()
    if not view_key or view_key != str(body.entity_id or "").strip():
        raise MutationRejected(400, "invalid_entity_id", "view_key must match entity_id")
    supplied_user_id = str(body.payload.get("user_id") or "").strip()
    if supplied_user_id and supplied_user_id != user.user_id:
        raise MutationRejected(
            403,
            "user_preference_scope_denied",
            "user preferences can only be changed for the authenticated user",
        )
    await cur.execute(
        """select revision from cloud_user_column_preferences
        where org_id=%s and user_id=%s and view_key=%s for update""",
        (ORG_ID, user.user_id, view_key),
    )
    existing = await cur.fetchone()
    if body.operation in {"delete", "restore"}:
        if existing is None:
            raise MutationRejected(404, "entity_not_found", "column preference no longer exists")
        deleted = body.operation == "delete"
        await cur.execute(
            """update cloud_user_column_preferences
            set updated_at=now()::text,revision=revision+1,is_deleted=%s,
                deleted_at=case when %s then now()::text else null end
            where org_id=%s and user_id=%s and view_key=%s""",
            (1 if deleted else 0, deleted, ORG_ID, user.user_id, view_key),
        )
        return
    preferences = body.payload.get("preferences")
    if not isinstance(preferences, dict):
        raise MutationRejected(400, "preferences_required", "preferences must be an object")
    raw = {
        "view_key": view_key,
        "user_id": user.user_id,
        "preferences": preferences,
    }
    await cur.execute(
        """insert into cloud_user_column_preferences(
            org_id,user_id,view_key,preferences_json,created_at,updated_at,
            revision,is_deleted,deleted_at,raw_json
        ) values(%s,%s,%s,%s,now()::text,now()::text,1,0,null,%s)
        on conflict(org_id,user_id,view_key) do update set
            preferences_json=excluded.preferences_json,updated_at=excluded.updated_at,
            revision=cloud_user_column_preferences.revision+1,is_deleted=0,
            deleted_at=null,raw_json=excluded.raw_json""",
        (
            ORG_ID,
            user.user_id,
            view_key,
            _json_payload_value(preferences, default={}),
            _json_payload(raw),
        ),
    )


async def apply_cell_state_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
    *,
    provenance: str = "user",
    restoring_history: bool = False,
) -> None:
    if provenance not in {"user", "financial_ledger"}:
        raise ValueError("invalid internal cell provenance")
    record_id, column = _cell_state_identity(body)
    if column not in {"include_in_dynamic", "remark"}:
        raise MutationRejected(
            400,
            "unsupported_field",
            "unsupported flow cell override",
        )
    await cur.execute(
        """select distinct leaf.row_id,leaf.recognized_project_id as project_id
        from business_flow_projection_leaf_rows leaf
        join source_transactions source
          on source.source_key=leaf.source_key and source.record_key=leaf.record_key
        where leaf.org_id=%s and leaf.record_id=%s and leaf.is_leaf=true
          and coalesce(source.is_deleted,0)=0
        order by leaf.recognized_project_id""",
        (ORG_ID, record_id),
    )
    identity_rows = [dict(row) for row in await cur.fetchall()]
    if not identity_rows and restoring_history:
        from .flow_history_identity import retained_flow_identities

        identity_rows = await retained_flow_identities(cur, record_id, org_id=user.org_id)
    if not identity_rows:
        raise MutationRejected(404, "entity_not_found", "flow record is unavailable")
    project_ids = sorted(
        {
            str(row.get("project_id") or "").strip()
            for row in identity_rows
            if str(row.get("project_id") or "").strip()
        }
    )
    raw_claimed_project_ids = body.payload.get("project_ids")
    if raw_claimed_project_ids is None:
        raw_claimed_project_ids = []
    if not isinstance(raw_claimed_project_ids, (list, tuple)):
        raise MutationRejected(
            400,
            "invalid_project_scope",
            "flow project_ids must be a list",
        )
    claimed_project_ids = {
        str(project_id or "").strip()
        for project_id in raw_claimed_project_ids
        if str(project_id or "").strip()
    }
    claimed_project_id = str(body.payload.get("project_id") or "").strip()
    if claimed_project_id:
        claimed_project_ids.add(claimed_project_id)
    if claimed_project_ids != set(project_ids):
        raise MutationRejected(
            409,
            "flow_project_scope_changed",
            "flow project scope changed; refresh and retry",
        )
    for project_id in project_ids:
        await _require_project(cur, project_id, user)
    if provenance == "user" and not restoring_history:
        from .leaf_cell_overrides import require_explicit_flow_scope

        require_explicit_flow_scope(body.payload, identity_rows)
    await cur.execute(
        """select revision from cell_state
        where org_id=%s and record_id=%s and "column"=%s for update""",
        (ORG_ID, record_id, column),
    )
    existing = await cur.fetchone()
    if body.operation in {"delete", "restore"}:
        if existing is None:
            raise MutationRejected(404, "entity_not_found", "cell override no longer exists")
        deleted = body.operation == "delete"
        await cur.execute(
            """update cell_state set updated_at=extract(epoch from now()),
                revision=revision+1,is_deleted=%s,
                deleted_at=case when %s then now() else null end
            where org_id=%s and record_id=%s and "column"=%s""",
            (1 if deleted else 0, deleted, ORG_ID, record_id, column),
        )
        return
    value = _stringify(body.payload.get("new_value"))
    if column == "include_in_dynamic" and value not in {
        "是",
        "否",
        "yes",
        "no",
        "true",
        "false",
        "1",
        "0",
    }:
        raise MutationRejected(400, "invalid_value", "include_in_dynamic must be a boolean choice")
    raw = {
        "record_id": record_id,
        "column": column,
        "value": value,
        "project_ids": project_ids,
        "actor_id": user.user_id,
    }
    content_hash = hashlib.sha256(
        json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    await cur.execute(
        """insert into cell_state(
            org_id,record_id,"column",value,source,updated_at,is_user_modified,
            revision,is_deleted,deleted_at,raw_json,content_hash
        ) values(%s,%s,%s,%s,%s,extract(epoch from now()),%s,1,0,null,%s,%s)
        on conflict(record_id,"column") do update set
            org_id=excluded.org_id,value=excluded.value,source=excluded.source,
            updated_at=excluded.updated_at,is_user_modified=excluded.is_user_modified,
            revision=cell_state.revision+1,
            is_deleted=0,deleted_at=null,raw_json=excluded.raw_json,
            content_hash=excluded.content_hash""",
        (ORG_ID, record_id, column, value, provenance, int(provenance == "user"), _json_payload(raw), content_hash),
    )


async def apply_cost_code_override_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
) -> None:
    from costflow.cost_rollup import code_level

    project_id, cost_code, field_key = _canonical_entity_parts(
        body,
        "project_id",
        "cost_code",
        "field_key",
        require_payload_keys=True,
    )
    if field_key not in {"incurred_manual", "unincurred", "unincurred_remark"}:
        raise MutationRejected(400, "unsupported_field", "unsupported cost-code override field")
    await _require_project(cur, project_id, user)
    await cur.execute(
        """select code,description,level from cloud_cost_code_dict
        where org_id=%s and code=%s and coalesce(is_deleted,0)=0
          and nullif(btrim(coalesce(description,'')),'') is not null
        for update""",
        (ORG_ID, cost_code),
    )
    dictionary_row = await cur.fetchone()
    if dictionary_row is None:
        raise MutationRejected(
            404,
            "cost_code_not_found",
            "cost code and English description are not authoritative",
        )
    authoritative_level = int(
        dictionary_row.get("level") or code_level(cost_code) or 0
    )
    try:
        claimed_level = int(body.payload.get("cost_code_level") or 0)
    except (TypeError, ValueError) as exc:
        raise MutationRejected(
            400, "invalid_cost_code_level", "cost code level must be an integer"
        ) from exc
    if claimed_level != authoritative_level:
        raise MutationRejected(
            409,
            "cost_code_level_changed",
            "cost code level changed; refresh and retry",
        )
    if field_key in {"incurred_manual", "unincurred"} and authoritative_level not in {1, 2, 3}:
        raise MutationRejected(
            400,
            "unsupported_cost_code_level",
            "pending cost is editable only on standard level 1, 2, or 3 headers",
        )
    if field_key == "unincurred" and authoritative_level not in {1, 2}:
        raise MutationRejected(400, "unsupported_cost_code_level", "pending cost is editable only on level 1 or 2 headers")

    value = _stringify(body.payload.get("new_value"))
    restore_auto = body.payload.get("restore_auto") is True
    if restore_auto and field_key != "incurred_manual":
        raise MutationRejected(400, "unsupported_field", "restore automatic is only valid for manual incurred cost")
    if restore_auto:
        value = ""
    elif field_key in {"incurred_manual", "unincurred"}:
        if not value.strip():
            value = "0"
        else:
            try:
                value = _normalize_financial_decimal(value)
            except ValueError as exc:
                raise MutationRejected(400, "invalid_amount", str(exc)) from exc

    raw = {
        "project_id": project_id,
        "cost_code": cost_code,
        "field_key": field_key,
        "cost_code_level": authoritative_level,
        "value": value,
        "cascaded_codes": [],
        "actor_id": user.user_id,
    }
    params = (
        ORG_ID,
        project_id,
        cost_code,
        field_key,
        value,
        _stringify(body.payload.get("default_value_at_edit")),
        _stringify(body.payload.get("reason")),
        _json_payload(raw),
    )
    if value.strip():
        await cur.execute(
            """insert into cloud_cost_code_overrides(
                org_id,project_id,cost_code,field_key,override_value,
                default_value_at_edit,reason,created_at,updated_at,revision,
                is_deleted,deleted_at,raw_json
            ) values(%s,%s,%s,%s,%s,%s,%s,now(),now(),1,0,null,%s)
            on conflict(org_id,project_id,cost_code,field_key) do update set
                override_value=excluded.override_value,
                default_value_at_edit=excluded.default_value_at_edit,
                reason=excluded.reason,updated_at=now(),revision=cloud_cost_code_overrides.revision+1,
                is_deleted=0,deleted_at=null,raw_json=excluded.raw_json""",
            params,
        )
        return

    # Blank pending cost is normalized to an explicit active numeric-zero lock.
    # A blank remark or explicit restore-auto follows the target-only tombstone branch.
    await cur.execute(
        """insert into cloud_cost_code_overrides(
            org_id,project_id,cost_code,field_key,override_value,
            default_value_at_edit,reason,created_at,updated_at,revision,
            is_deleted,deleted_at,raw_json
        ) values(%s,%s,%s,%s,%s,%s,%s,now(),now(),1,1,now(),%s)
        on conflict(org_id,project_id,cost_code,field_key) do update set
            override_value=excluded.override_value,
            default_value_at_edit=excluded.default_value_at_edit,
            reason=excluded.reason,updated_at=now(),revision=cloud_cost_code_overrides.revision+1,
            is_deleted=1,deleted_at=now(),raw_json=excluded.raw_json""",
        params,
    )


async def apply_vendor_resolution_override_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
    *,
    restoring_history: bool = False,
) -> None:
    record_id = _required_int(body.entity_id, field="record_id")
    if "record_id" in body.payload and _required_int(
        body.payload.get("record_id"), field="record_id"
    ) != record_id:
        raise MutationRejected(400, "entity_id_mismatch", "record_id does not match entity_id")
    if _descriptor_field_key(body) != "recognized_vendor_name":
        raise MutationRejected(400, "unsupported_field", "supplier recognition field is not editable")
    requested_name = str(body.payload.get("new_value") or "").strip()
    if not requested_name:
        raise MutationRejected(400, "vendor_name_required", "supplier name is required")

    await cur.execute(
        """select vendor_id,vendor_name from cloud_vendor_master
        where org_id=%s and lower(btrim(vendor_name))=lower(btrim(%s))
          and coalesce(is_deleted,0)=0
        order by vendor_id limit 2 for update""",
        (ORG_ID, requested_name),
    )
    matches = [dict(row) for row in await cur.fetchall()]
    if not matches:
        raise MutationRejected(404, "vendor_name_not_found", "supplier name is not authoritative")
    if len(matches) != 1:
        raise MutationRejected(409, "ambiguous_vendor_name", "supplier name is ambiguous")
    vendor_id = str(matches[0].get("vendor_id") or "").strip()
    vendor_name = str(matches[0].get("vendor_name") or requested_name).strip()

    await cur.execute(
        """select distinct leaf.row_id,leaf.source_key,leaf.record_key,
        leaf.recognized_project_id as project_id
        from business_flow_projection_leaf_rows leaf
        join source_transactions source
          on source.source_key=leaf.source_key and source.record_key=leaf.record_key
        where leaf.org_id=%s and leaf.record_id=%s and leaf.is_leaf=true
          and coalesce(source.is_deleted,0)=0
        order by leaf.source_key,leaf.record_key,leaf.recognized_project_id""",
        (ORG_ID, record_id),
    )
    identities = [dict(row) for row in await cur.fetchall()]
    if not identities and restoring_history:
        from .flow_history_identity import retained_flow_identities

        identities = await retained_flow_identities(cur, record_id, org_id=user.org_id)
    if not identities:
        raise MutationRejected(404, "entity_not_found", "flow record is unavailable")
    source_records = {
        (
            str(row.get("source_key") or "").strip(),
            str(row.get("record_key") or "").strip(),
        )
        for row in identities
    }
    if len(source_records) != 1 or not all(next(iter(source_records))):
        raise MutationRejected(409, "ambiguous_record_identity", "flow record identity is ambiguous")
    source_key, record_key = next(iter(source_records))
    supplied_source_key = str(body.payload.get("source_key") or source_key).strip()
    supplied_record_key = str(body.payload.get("record_key") or record_key).strip()
    if (supplied_source_key, supplied_record_key) != (source_key, record_key):
        raise MutationRejected(400, "source_scope_mismatch", "flow source identity does not match payload")
    project_ids = sorted(
        {
            str(row.get("project_id") or "").strip()
            for row in identities
            if str(row.get("project_id") or "").strip()
        }
    )
    raw_claimed_project_ids = body.payload.get("project_ids")
    if raw_claimed_project_ids is None:
        raw_claimed_project_ids = []
    if not isinstance(raw_claimed_project_ids, (list, tuple)):
        raise MutationRejected(
            400,
            "invalid_project_scope",
            "flow project_ids must be a list",
        )
    claimed_project_ids = {
        str(project_id or "").strip()
        for project_id in raw_claimed_project_ids
        if str(project_id or "").strip()
    }
    claimed_project_id = str(body.payload.get("project_id") or "").strip()
    if claimed_project_id:
        claimed_project_ids.add(claimed_project_id)
    if claimed_project_ids != set(project_ids):
        raise MutationRejected(
            409,
            "flow_project_scope_changed",
            "flow project scope changed; refresh and retry",
        )
    for project_id in project_ids:
        await _require_project(cur, project_id, user)

    if not restoring_history:
        from .leaf_cell_overrides import require_explicit_flow_scope

        require_explicit_flow_scope(body.payload, identities)
    for column, value in (
        ("recognized_vendor_id", vendor_id),
        ("recognized_vendor_name", vendor_name),
    ):
        raw = {
            "record_id": record_id,
            "column": column,
            "value": value,
            "source_key": source_key,
            "record_key": record_key,
            "project_ids": project_ids,
            "actor_id": user.user_id,
        }
        content_hash = hashlib.sha256(
            json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()
        await cur.execute(
            """insert into cell_state(
                org_id,record_id,"column",value,source,updated_at,is_user_modified,
                revision,is_deleted,deleted_at,raw_json,content_hash
            ) values(%s,%s,%s,%s,'user',extract(epoch from now()),1,1,0,null,%s,%s)
            on conflict(record_id,"column") do update set
                org_id=excluded.org_id,value=excluded.value,source='user',
                updated_at=excluded.updated_at,is_user_modified=1,
                revision=cell_state.revision+1,is_deleted=0,deleted_at=null,
                raw_json=excluded.raw_json,content_hash=excluded.content_hash""",
            (ORG_ID, record_id, column, value, _json_payload(raw), content_hash),
    )


async def apply_contract_vendor_resolution_override_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
) -> None:
    """Persist a contract recognition override without touching source vendor text."""

    contract_id = str(body.entity_id or "").strip()
    if not contract_id or str(body.payload.get("contract_id") or contract_id).strip() != contract_id:
        raise MutationRejected(400, "invalid_entity_id", "contract id is not canonical")
    if _descriptor_field_key(body) != "recognized_vendor_name":
        raise MutationRejected(
            400,
            "unsupported_field",
            "contract supplier recognition field is not editable",
        )
    requested_name = str(body.payload.get("new_value") or "").strip()
    if not requested_name:
        raise MutationRejected(400, "vendor_name_required", "supplier name is required")

    await cur.execute(
        """select id,project_id,vendor_name from cloud_contract_ledger
        where org_id=%s and id=%s and coalesce(is_deleted,0)=0 for update""",
        (ORG_ID, contract_id),
    )
    contract = dict(await cur.fetchone() or {})
    if not contract:
        raise MutationRejected(404, "entity_not_found", "contract row no longer exists")
    await cur.execute(
        """select distinct coalesce(nullif(project_id,''),%s) as project_id
        from cloud_contract_ledger_lines
        where org_id=%s and contract_id=%s and coalesce(is_deleted,0)=0
        order by project_id""",
        (str(contract.get("project_id") or "").strip(), ORG_ID, contract_id),
    )
    project_ids = {
        str(row.get("project_id") or "").strip() for row in await cur.fetchall()
    }
    project_ids.add(str(contract.get("project_id") or "").strip())
    project_ids = {project_id for project_id in project_ids if project_id}
    raw_claimed_project_ids = body.payload.get("project_ids")
    if raw_claimed_project_ids is None:
        raw_claimed_project_ids = []
    if not isinstance(raw_claimed_project_ids, (list, tuple)):
        raise MutationRejected(
            400,
            "invalid_project_scope",
            "contract project_ids must be a list",
        )
    claimed_project_ids = {
        str(project_id or "").strip()
        for project_id in raw_claimed_project_ids
        if str(project_id or "").strip()
    }
    claimed_header_project_id = str(body.payload.get("project_id") or "").strip()
    if claimed_header_project_id:
        claimed_project_ids.add(claimed_header_project_id)
    if claimed_project_ids != project_ids:
        # The API permission gate checked the claimed project scope before the
        # transaction.  Requiring it to match the locked contract + lines
        # closes both stale-snapshot drift and project-scope omission attacks.
        raise MutationRejected(
            409,
            "contract_project_scope_changed",
            "contract project scope changed; refresh and retry",
        )
    for project_id in sorted(project_ids):
        await _require_project(cur, project_id, user)

    await cur.execute(
        """select vendor_id,vendor_name from cloud_vendor_master
        where org_id=%s and lower(btrim(vendor_name))=lower(btrim(%s))
          and coalesce(is_deleted,0)=0
        order by vendor_id limit 2 for update""",
        (ORG_ID, requested_name),
    )
    matches = [dict(row) for row in await cur.fetchall()]
    if not matches:
        raise MutationRejected(404, "vendor_name_not_found", "supplier name is not authoritative")
    if len(matches) != 1:
        raise MutationRejected(409, "ambiguous_vendor_name", "supplier name is ambiguous")
    vendor_id = str(matches[0].get("vendor_id") or "").strip()
    vendor_name = str(matches[0].get("vendor_name") or "").strip()
    raw = {
        "contract_id": contract_id,
        "recognized_vendor_id": vendor_id,
        "recognized_vendor_name": vendor_name,
        "source_vendor_name": str(contract.get("vendor_name") or ""),
        "actor_id": user.user_id,
    }
    await cur.execute(
        """insert into cloud_custom_cell_values(
            org_id,view_key,row_key,column_key,value,created_at,updated_at,
            revision,is_deleted,deleted_at,raw_json
        ) values(%s,%s,%s,%s,%s,now(),now(),1,0,null,%s)
        on conflict(org_id,view_key,row_key,column_key) do update set
            value=excluded.value,updated_at=now(),
            revision=cloud_custom_cell_values.revision+1,is_deleted=0,
            deleted_at=null,raw_json=excluded.raw_json""",
        (
            ORG_ID,
            "contract_ledger",
            contract_id,
            "recognized_vendor_id",
            vendor_id,
            _json_payload(raw),
        ),
    )


async def apply_flow_amount_override_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
) -> None:
    if canonical_role(user.role) != ROLE_SUPER_ADMIN:
        raise MutationRejected(
            403,
            "flow_amount_admin_required",
            "only an administrator can edit flow amount",
        )
    required_identity_keys = ("record_id", "source_key", "record_key", "project_ids")
    missing_identity_keys = [key for key in required_identity_keys if key not in body.payload]
    if missing_identity_keys:
        raise MutationRejected(
            400,
            "missing_identity",
            "flow amount payload is missing required identity fields",
        )
    record_id = _required_int(body.entity_id, field="record_id")
    if _required_int(body.payload.get("record_id"), field="record_id") != record_id:
        raise MutationRejected(400, "entity_id_mismatch", "record_id does not match entity_id")
    if not str(body.payload.get("source_key") or "").strip() or not str(
        body.payload.get("record_key") or ""
    ).strip():
        raise MutationRejected(
            400,
            "missing_identity",
            "flow amount source identity fields must be non-empty",
        )
    if _descriptor_field_key(body) != "amount":
        raise MutationRejected(400, "unsupported_field", "flow amount field is not editable")
    try:
        amount_text = _normalize_financial_decimal(body.payload.get("new_value"))
    except ValueError as exc:
        raise MutationRejected(400, "invalid_amount", str(exc)) from exc

    await cur.execute(
        """select distinct leaf.row_id,leaf.source_key,leaf.record_key,
        leaf.recognized_project_id as project_id
        from business_flow_projection_leaf_rows leaf
        join source_transactions source
          on source.org_id=leaf.org_id
         and source.source_key=leaf.source_key and source.record_key=leaf.record_key
        where leaf.org_id=%s and leaf.record_id=%s and leaf.is_leaf=true
          and coalesce(source.is_deleted,0)=0
        order by leaf.source_key,leaf.record_key,leaf.recognized_project_id""",
        (ORG_ID, record_id),
    )
    identities = [dict(row) for row in await cur.fetchall()]
    if not identities:
        raise MutationRejected(404, "entity_not_found", "flow record is unavailable")
    source_records = {
        (
            str(row.get("source_key") or "").strip(),
            str(row.get("record_key") or "").strip(),
        )
        for row in identities
    }
    if len(source_records) != 1 or not all(next(iter(source_records))):
        raise MutationRejected(409, "ambiguous_record_identity", "flow record identity is ambiguous")
    source_key, record_key = next(iter(source_records))
    if (
        str(body.payload.get("source_key") or source_key).strip(),
        str(body.payload.get("record_key") or record_key).strip(),
    ) != (source_key, record_key):
        raise MutationRejected(400, "source_scope_mismatch", "flow source identity does not match payload")
    project_ids = sorted(
        {
            str(row.get("project_id") or "").strip()
            for row in identities
            if str(row.get("project_id") or "").strip()
        }
    )
    raw_claimed_project_ids = body.payload.get("project_ids")
    if raw_claimed_project_ids is None:
        raw_claimed_project_ids = []
    if not isinstance(raw_claimed_project_ids, (list, tuple)):
        raise MutationRejected(
            400,
            "invalid_project_scope",
            "flow project_ids must be a list",
        )
    claimed_project_ids = {
        str(project_id or "").strip()
        for project_id in raw_claimed_project_ids
        if str(project_id or "").strip()
    }
    claimed_project_id = str(body.payload.get("project_id") or "").strip()
    if claimed_project_id:
        claimed_project_ids.add(claimed_project_id)
    if claimed_project_ids != set(project_ids):
        raise MutationRejected(
            409,
            "flow_project_scope_changed",
            "flow project scope changed; refresh and retry",
        )
    for project_id in project_ids:
        await _require_project(cur, project_id, user)
    from .leaf_cell_overrides import require_explicit_flow_scope

    require_explicit_flow_scope(body.payload, identities)
    raw = {
        "record_id": record_id,
        "column": "amount",
        "value": amount_text,
        "source_key": source_key,
        "record_key": record_key,
        "project_ids": project_ids,
        "actor_id": user.user_id,
    }
    content_hash = hashlib.sha256(
        json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    await cur.execute(
        """insert into cell_state(
            org_id,record_id,"column",value,source,updated_at,is_user_modified,
            revision,is_deleted,deleted_at,raw_json,content_hash
        ) values(%s,%s,'amount',%s,'user',extract(epoch from now()),1,1,0,null,%s,%s)
        on conflict(record_id,"column") do update set
            org_id=excluded.org_id,value=excluded.value,source='user',
            updated_at=excluded.updated_at,is_user_modified=1,
            revision=cell_state.revision+1,is_deleted=0,deleted_at=null,
            raw_json=excluded.raw_json,content_hash=excluded.content_hash""",
        (ORG_ID, record_id, amount_text, _json_payload(raw), content_hash),
    )


async def apply_cost_report_snapshot_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
) -> None:
    snapshot_id = str(body.entity_id or "").strip()
    if not snapshot_id:
        raise MutationRejected(400, "invalid_entity_id", "report snapshot id is required")
    await cur.execute(
        """select project_id from cloud_cost_snapshots
        where org_id=%s and id=%s for update""",
        (ORG_ID, snapshot_id),
    )
    existing = await cur.fetchone()
    if existing is None:
        raise MutationRejected(404, "entity_not_found", "report snapshot no longer exists")
    project_id = str(existing.get("project_id") or "").strip()
    requested_project = str(body.payload.get("project_id") or project_id).strip()
    if requested_project != project_id:
        raise MutationRejected(400, "project_scope_mismatch", "snapshot project does not match payload")
    await _require_project(cur, project_id, user)
    deleted = body.operation == "delete"
    await cur.execute(
        """update cloud_cost_snapshots set updated_at=now()::text,
            revision=revision+1,is_deleted=%s,
            deleted_at=case when %s then now()::text else null end
        where org_id=%s and id=%s""",
        (1 if deleted else 0, deleted, ORG_ID, snapshot_id),
    )


async def apply_contract_row_override_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
    *,
    restoring_history: bool = False,
) -> None:
    row_id = str(body.entity_id or "").strip()
    if not row_id or str(body.payload.get("row_id") or row_id).strip() != row_id:
        raise MutationRejected(400, "invalid_entity_id", "row_id must match entity_id")
    project_id = str(body.payload.get("project_id") or "").strip()
    await _require_project(cur, project_id, user)
    await cur.execute("""select leaf.recognized_project_id,coalesce(manual.is_deleted,0) as split_deleted,
        case when manual.row_id is not null and coalesce(manual.is_deleted,0)=0 then manual.recognized_project_id
             else leaf.recognized_project_id end as current_project_id,
        case when manual.row_id is not null and coalesce(manual.is_deleted,0)=0
             then coalesce(nullif(manual.recognized_cost_code,''),manual.cost_code)
             else coalesce(nullif(leaf.recognized_cost_code,''),leaf.cost_code) end as current_cost_code
        from business_flow_projection_leaf_rows leaf join source_transactions source
          on source.org_id=leaf.org_id and source.source_key=leaf.source_key and source.record_key=leaf.record_key
          and source.is_deleted=0
        left join split_rows manual on manual.org_id=leaf.org_id and manual.row_id=leaf.row_id
        where leaf.org_id=%s and leaf.row_id=%s and leaf.is_leaf""", (user.org_id, row_id))
    leaves = await cur.fetchall()
    if not leaves and restoring_history:
        from .flow_history_identity import retained_flow_identities

        await cur.execute("""select record_id,
            coalesce(nullif(recognized_cost_code,''),cost_code) as current_cost_code
            from split_rows where org_id=%s and row_id=%s""", (user.org_id, row_id))
        retained = await cur.fetchone()
        if retained is not None:
            identities = await retained_flow_identities(cur, retained["record_id"], org_id=user.org_id)
            leaves = [{"current_project_id": row["project_id"], "split_deleted": 0,
                       "current_cost_code": retained["current_cost_code"]}
                      for row in identities if row["row_id"] == row_id]
    if len(leaves) != 1 or leaves[0]["split_deleted"]:
        raise MutationRejected(409, "contract_flow_changed", "the flow split is no longer available; refresh before assigning a contract")
    if leaves[0]["current_project_id"] != project_id:
        raise MutationRejected(409, "contract_flow_project_changed", "the flow split belongs to a different project")
    raw_contract_ids = body.payload.get("contract_ids")
    if raw_contract_ids is None and _descriptor_field_key(body) == "contract_ids":
        raw_contract_ids = body.payload.get("new_value")
    if not isinstance(raw_contract_ids, list):
        raise MutationRejected(400, "contract_ids_required", "contract_ids must be a list")
    contract_ids = list(
        dict.fromkeys(str(item or "").strip() for item in raw_contract_ids if str(item or "").strip())
    )
    if len(contract_ids) > 1:
        raise MutationRejected(400, "invalid_contract_scope", "select one contract for each flow split row")
    if contract_ids:
        await cur.execute(
            """select contract.id,contract.project_id,line.id as line_id,
                      coalesce(nullif(line.project_id,''),contract.project_id) as line_project_id,
                      line.scope_cost_code
               from cloud_contract_ledger contract
               left join cloud_contract_ledger_lines line
                 on line.org_id=contract.org_id and line.contract_id=contract.id
                and coalesce(line.is_deleted,0)=0
               where contract.org_id=%s and contract.id=any(%s::text[])
                 and coalesce(contract.is_deleted,0)=0""",
            (ORG_ID, contract_ids),
        )
        from .contract_candidates import applicable_contract

        contracts = {}
        for row in await cur.fetchall():
            cid = str(row.get("id") or "")
            entry = contracts.setdefault(cid, {"project_id": row.get("project_id"), "lines": []})
            if row.get("line_id"):
                entry["lines"].append({"project_id": row.get("line_project_id"),
                                       "scope_cost_code": row.get("scope_cost_code")})
        code = str(leaves[0].get("current_cost_code") or "")
        existing = {cid for cid, entry in contracts.items()
                    if applicable_contract(entry, project_id, code)}
        if existing != set(contract_ids):
            raise MutationRejected(
                400,
                "invalid_contract_scope",
                "all contract_ids must be active contracts in the requested project and cost-code scope",
            )
    payload = {
        "row_id": row_id,
        "project_id": project_id,
        "contract_ids": contract_ids,
        "source_window": str(body.payload.get("source_window") or "flow").strip() or "flow",
    }
    await cur.execute(
        """insert into cloud_contract_row_overrides(
            org_id,row_id,contract_ids_json,created_at,updated_at,revision,
            is_deleted,deleted_at,raw_json
        ) values(%s,%s,%s,now(),now(),1,0,null,%s)
        on conflict(org_id,row_id) do update set
            contract_ids_json=excluded.contract_ids_json,
            updated_at=now(),revision=cloud_contract_row_overrides.revision+1,
            is_deleted=0,deleted_at=null,raw_json=excluded.raw_json""",
        (ORG_ID, row_id, _json_payload_value(contract_ids, default=[]), _json_payload(payload)),
    )


async def _validated_off_process_contracts(cur, value, project_id, cost_code):
    """Use the same project/child-code contract scope as flow assignments."""
    from .contract_candidates import applicable_contract

    if value is None:
        value = []
    if isinstance(value, str):
        value = [value] if value.strip() else []
    if not isinstance(value, list) or len(value) > 1:
        raise MutationRejected(400, "invalid_contract_scope", "select one contract or clear the assignment")
    ids = [str(item).strip() for item in value if str(item or "").strip()]
    if not ids:
        return []
    await cur.execute(
        """select contract.project_id,line.id as line_id,
          coalesce(nullif(line.project_id,''),contract.project_id) as line_project_id,
          line.scope_cost_code from cloud_contract_ledger contract
          left join cloud_contract_ledger_lines line on line.org_id=contract.org_id
            and line.contract_id=contract.id and coalesce(line.is_deleted,0)=0
          where contract.org_id=%s and contract.id=%s and coalesce(contract.is_deleted,0)=0""",
        (ORG_ID, ids[0]),
    )
    rows = await cur.fetchall()
    entry = {"project_id": rows[0]["project_id"], "lines": [
        {"project_id": row["line_project_id"], "scope_cost_code": row["scope_cost_code"]}
        for row in rows if row.get("line_id")
    ]} if rows else {}
    if not entry or not applicable_contract(entry, project_id, cost_code):
        raise MutationRejected(400, "invalid_contract_scope", "contract must belong to this project and cost-code scope")
    return ids


async def apply_off_process_cost_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
) -> None:
    from costflow.services.off_process_cost import normalised_in_dynamic

    row_id = str(body.entity_id or "").strip()
    if not row_id or str(body.payload.get("row_id") or row_id).strip() != row_id:
        raise MutationRejected(400, "invalid_entity_id", "row_id must match entity_id")
    await cur.execute(
        "select project_id,cost_code,raw_json from cloud_off_process_cost where org_id=%s and id=%s for update",
        (ORG_ID, row_id),
    )
    existing = await cur.fetchone()
    project_id = str(
        body.payload.get("project_id")
        or ((existing or {}).get("project_id") if existing is not None else "")
        or ""
    ).strip()
    await _require_project(cur, project_id, user)
    if existing and existing["project_id"] != project_id:
        await _require_project(cur, existing["project_id"], user)
    stored_raw = (existing or {}).get("raw_json") or {}
    if isinstance(stored_raw, str):
        stored_raw = json.loads(stored_raw)
    stored_raw = dict(stored_raw)
    if body.operation == "delete" or bool(body.payload.get("is_deleted")):
        if existing is None:
            raise MutationRejected(404, "entity_not_found", "off-process cost row no longer exists")
        await cur.execute(
            """update cloud_off_process_cost set updated_at=now(),revision=revision+1,
            is_deleted=1,deleted_at=now() where org_id=%s and id=%s""",
            (ORG_ID, row_id),
        )
        return
    if body.operation == "restore":
        if existing is None:
            raise MutationRejected(404, "entity_not_found", "off-process cost row no longer exists")
        await cur.execute(
            """update cloud_off_process_cost set updated_at=now(),revision=revision+1,
            is_deleted=0,deleted_at=null where org_id=%s and id=%s""",
            (ORG_ID, row_id),
        )
        return
    field_key = _descriptor_field_key(body)
    if field_key and "new_value" in body.payload:
        if existing is None:
            raise MutationRejected(404, "entity_not_found", "off-process cost row no longer exists")
        if field_key == "contract_ids":
            stored_raw["contract_ids"] = await _validated_off_process_contracts(
                cur, body.payload["new_value"], project_id, existing["cost_code"],
            )
            await cur.execute(
                """update cloud_off_process_cost set raw_json=%s,updated_at=now(),
                revision=revision+1 where org_id=%s and id=%s""",
                (_json_payload(stored_raw), ORG_ID, row_id),
            )
            return
        field_columns = {
            "project_id": "project_id",
            "project_name": "project_name",
            "cost_code": "cost_code",
            "amount": "amount",
            "cost_item": "cost_item",
            "cost_desc": "cost_desc",
            "vendor_id": "vendor_id",
            "payee": "payee",
            "pay_date": "pay_date",
            "include_in_dynamic": "include_in_dynamic",
        }
        column = field_columns.get(field_key)
        if column is None:
            raise MutationRejected(400, "unsupported_field", "off-process field is not editable")
        value = body.payload.get("new_value")
        if field_key == "project_id":
            value = str(value or "").strip()
            await _require_project(cur, value, user)
        elif field_key == "include_in_dynamic":
            value = normalised_in_dynamic(value)
        elif field_key == "cost_code":
            value = (await _cost_code_identity_for_value(cur, str(value)))[0] if str(value or "").strip() else ""
        elif field_key == "amount":
            try:
                value = _normalize_financial_decimal(value)
            except ValueError as exc:
                raise MutationRejected(400, "invalid_amount", "amount must be a finite number") from exc
        else:
            value = _stringify(value)
        if field_key in {"project_id", "cost_code"} and stored_raw.get("contract_ids"):
            await _validated_off_process_contracts(
                cur, stored_raw["contract_ids"], value if field_key == "project_id" else project_id,
                value if field_key == "cost_code" else existing["cost_code"],
            )
        await cur.execute(
            f"""update cloud_off_process_cost set {column}=%s,updated_at=now(),
            revision=revision+1 where org_id=%s and id=%s""",
            (value, ORG_ID, row_id),
        )
        return
    payload = {
        "row_id": row_id,
        "project_id": project_id,
        "project_name": _stringify(body.payload.get("project_name")),
        "cost_code": _stringify(body.payload.get("cost_code")),
        "amount": _stringify(body.payload.get("amount")),
        "cost_item": _stringify(body.payload.get("cost_item")),
        "cost_desc": _stringify(body.payload.get("cost_desc")),
        "vendor_id": _stringify(body.payload.get("vendor_id")),
        "payee": _stringify(body.payload.get("payee")),
        "pay_date": _stringify(body.payload.get("pay_date")),
        "include_in_dynamic": normalised_in_dynamic(body.payload.get("include_in_dynamic")),
        "source_window": str(body.payload.get("source_window") or "off_process_cost").strip()
        or "off_process_cost",
    }
    contract_ids = body.payload.get("contract_ids", stored_raw.get("contract_ids", []))
    payload["contract_ids"] = await _validated_off_process_contracts(
        cur, contract_ids, project_id, payload["cost_code"],
    )
    stored_raw.update(payload)
    await cur.execute(
        """insert into cloud_off_process_cost(
            id,org_id,project_name,cost_code,amount,cost_item,cost_desc,vendor_id,
            payee,pay_date,include_in_dynamic,project_id,created_at,updated_at,
            revision,is_deleted,deleted_at,raw_json
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now(),1,0,null,%s)
        on conflict(id) do update set
            project_name=excluded.project_name,cost_code=excluded.cost_code,
            amount=excluded.amount,cost_item=excluded.cost_item,cost_desc=excluded.cost_desc,
            vendor_id=excluded.vendor_id,payee=excluded.payee,pay_date=excluded.pay_date,
            include_in_dynamic=excluded.include_in_dynamic,project_id=excluded.project_id,
            updated_at=now(),revision=cloud_off_process_cost.revision+1,
            is_deleted=0,deleted_at=null,raw_json=excluded.raw_json""",
        (
            row_id,
            ORG_ID,
            payload["project_name"],
            payload["cost_code"],
            payload["amount"],
            payload["cost_item"],
            payload["cost_desc"],
            payload["vendor_id"],
            payload["payee"],
            payload["pay_date"],
            payload["include_in_dynamic"],
            project_id,
            _json_payload(stored_raw),
        ),
    )


async def apply_off_process_payment_mutation(
    cur: Any,
    body: MutationDryRunRequest,
    user: UserContext,
) -> None:
    off_process_cost_id = str(body.payload.get("off_process_cost_id") or "").strip()
    if body.operation == "upsert":
        if not off_process_cost_id:
            raise MutationRejected(
                400, "off_process_cost_id_required", "off_process_cost_id is required"
            )
        await cur.execute(
            """select project_id from cloud_off_process_cost
            where org_id=%s and off_process_cost_id=%s and coalesce(is_deleted,0)=0
            for update""",
            (ORG_ID, off_process_cost_id),
        )
        parent = await cur.fetchone()
        if parent is None:
            raise MutationRejected(404, "entity_not_found", "off-process parent no longer exists")
        await _require_project(cur, str(parent.get("project_id") or "").strip(), user)
        idempotency_key = str(
            body.payload.get("idempotency_key") or body.client_mutation_id or ""
        ).strip()
        if not idempotency_key:
            raise MutationRejected(400, "idempotency_key_required", "idempotency key is required")
        from costflow.services.off_process_cost import payment_id_for

        payment_id = payment_id_for(off_process_cost_id, idempotency_key)
        requested_payment_id = str(body.entity_id or "").strip()
        if requested_payment_id not in {"", "new", payment_id}:
            raise MutationRejected(
                400,
                "payment_identity_mismatch",
                "entity_id does not match the canonical payment identity",
            )
        await cur.execute(
            """insert into cloud_off_process_payments(
                payment_id,org_id,off_process_cost_id,amount,paid_at,payee,source_link,
                idempotency_key,created_at,updated_at,revision,is_deleted,deleted_at,raw_json
            ) values(%s,%s,%s,%s,%s,%s,%s,%s,now(),now(),1,0,null,%s)
            on conflict(org_id,off_process_cost_id,idempotency_key) do update set
                amount=excluded.amount,paid_at=excluded.paid_at,payee=excluded.payee,
                source_link=excluded.source_link,updated_at=now(),
                revision=cloud_off_process_payments.revision+1,is_deleted=0,
                deleted_at=null,raw_json=excluded.raw_json""",
            (
                payment_id,
                ORG_ID,
                off_process_cost_id,
                body.payload.get("amount"),
                str(body.payload.get("paid_at") or "").strip() or None,
                _stringify(body.payload.get("payee")),
                _stringify(body.payload.get("source_link")),
                idempotency_key,
                _json_payload(body.payload),
            ),
        )
        return

    payment_id = str(body.entity_id or "").strip()
    try:
        uuid.UUID(payment_id)
    except ValueError as exc:
        raise MutationRejected(400, "invalid_entity_id", "payment_id must be a UUID") from exc
    await cur.execute(
        """select payment.payment_id,parent.project_id,payment.is_deleted
        from cloud_off_process_payments payment
        join cloud_off_process_cost parent
          on parent.off_process_cost_id=payment.off_process_cost_id
        where payment.org_id=%s and payment.payment_id=%s for update""",
        (ORG_ID, payment_id),
    )
    existing = await cur.fetchone()
    if existing is None:
        raise MutationRejected(404, "entity_not_found", "off-process payment no longer exists")
    await _require_project(cur, str(existing.get("project_id") or "").strip(), user)
    target_deleted = body.operation == "delete"
    if bool(existing.get("is_deleted", 0)) == target_deleted:
        raise MutationRejected(404, "entity_not_found", "payment is not in the required state")
    deleted_sql = (
        "is_deleted=1,deleted_at=now()" if target_deleted else "is_deleted=0,deleted_at=null"
    )
    await cur.execute(
        f"""update cloud_off_process_payments set {deleted_sql},updated_at=now(),
        revision=revision+1 where org_id=%s and payment_id=%s""",
        (ORG_ID, payment_id),
    )


_FIRST_EDITABLE_AUTOMATIC_SPLIT_FIELDS = frozenset(
    {"recognized_project_name", "recognized_cost_code", "split_amount", "include_in_dynamic", "remark", "recognized_vendor_name", "attributed_contract"}
)


async def _materialize_automatic_projection_tree(
    cur: Any,
    body: MutationDryRunRequest,
    *,
    row_id: str,
    allow_parent: bool = False,
) -> dict[str, Any]:
    """Persist one version-bound automatic flow tree before its first edit."""
    from .split_structure import MAX_SPLIT_SUBTREE_ROWS

    await cur.execute(
        """select leaf.*
        from business_flow_projection_leaf_rows leaf
        where leaf.org_id=%s and leaf.row_id=%s and (%s or leaf.is_leaf=true)
        order by leaf.source_key,leaf.record_key""",
        (ORG_ID, row_id, allow_parent),
    )
    targets = [dict(row) for row in await cur.fetchall()]
    if not targets:
        raise MutationRejected(404, "entity_not_found", "split row no longer exists")
    if len(targets) != 1:
        raise MutationRejected(
            409,
            "ambiguous_projection_row",
            "flow projection row identity is ambiguous",
        )
    target = targets[0]
    output_revision = int(target.get("output_revision") or 0)
    expected_revision = int(
        body.expected_revision if body.expected_revision is not None else body.base_revision
    )
    if output_revision <= 0 or expected_revision != output_revision:
        raise MutationRejected(
            409,
            "flow_projection_revision_conflict",
            "flow projection changed; refresh and retry",
        )
    source_key = str(target.get("source_key") or "").strip()
    record_key = str(target.get("record_key") or "").strip()
    record_id = int(target.get("record_id") or 0)
    if not source_key or not record_key or record_id <= 0:
        raise MutationRejected(
            409,
            "incomplete_projection_identity",
            "flow projection identity is incomplete",
        )

    await cur.execute(
        """select leaf.*
        from business_flow_projection_leaf_rows leaf
        where leaf.org_id=%s and leaf.source_key=%s and leaf.record_key=%s
          and leaf.record_id=%s and leaf.output_revision=%s
        order by leaf.sort_order,leaf.row_id
        limit %s
        for update""",
        (ORG_ID, source_key, record_key, record_id, output_revision, MAX_SPLIT_SUBTREE_ROWS + 1),
    )
    tree = [dict(row) for row in await cur.fetchall()]
    if len(tree) > MAX_SPLIT_SUBTREE_ROWS:
        raise MutationRejected(409, "split_structure_capacity", "split tree exceeds the 1000-row editing limit")
    if not tree or row_id not in {str(row.get("row_id") or "") for row in tree}:
        raise MutationRejected(
            409,
            "incomplete_projection_tree",
            "flow projection tree is incomplete",
        )

    from .split_edit_inputs import require_current_automatic_source

    await require_current_automatic_source(cur, tree, org_id=ORG_ID)
    await cur.execute(
        """insert into split_rows(
          row_id,record_id,record_key,parent_row_id,level,sort_order,
          project_name,cost_code,split_amount,split_basis,warning_flags,
          is_user_modified,updated_at,recognized_project_id,
          recognized_project_state,recognized_project_name,recognized_cost_code,
          recognized_cost_code_state,recognized_cost_code_desc,org_id,revision,
          is_deleted,deleted_at,raw_json
        )
        select leaf.row_id,leaf.record_id,leaf.record_key,leaf.parent_row_id,
          leaf.level,leaf.sort_order,leaf.project_name,leaf.cost_code,
          leaf.split_amount,leaf.split_basis,leaf.warning_flags::text,
          case when leaf.is_user_modified then 1 else 0 end,
          extract(epoch from now()),leaf.recognized_project_id,
          leaf.recognized_project_state,leaf.recognized_project_name,
          leaf.recognized_cost_code,leaf.recognized_cost_code_state,
          leaf.recognized_cost_code_desc,leaf.org_id,leaf.output_revision,
          0,null,
          jsonb_build_object(
            'materialized_from','flow_projection',
            'source_key',leaf.source_key,
            'record_key',leaf.record_key,
            'output_revision',leaf.output_revision,
            'contract_allocation',leaf.contract_allocation
          )::text
        from business_flow_projection_leaf_rows leaf
        where leaf.org_id=%s and leaf.source_key=%s and leaf.record_key=%s
          and leaf.record_id=%s and leaf.output_revision=%s
        order by leaf.sort_order,leaf.row_id
        on conflict(org_id,row_id) do nothing""",
        (ORG_ID, source_key, record_key, record_id, output_revision),
    )
    projected_by_id = {
        str(row.get("row_id") or ""): row
        for row in tree
        if str(row.get("row_id") or "")
    }
    await cur.execute(
        """select * from split_rows
        where org_id=%s and row_id=any(%s::text[])
        order by row_id for update""",
        (ORG_ID, sorted(projected_by_id)),
    )
    materialized_by_id = {
        str(row.get("row_id") or ""): dict(row) for row in await cur.fetchall()
    }
    if set(materialized_by_id) != set(projected_by_id):
        raise MutationRejected(
            409,
            "projection_materialization_failed",
            "flow projection tree could not be materialized",
        )
    if any(
        int(materialized.get("record_id") or 0) != record_id
        or str(materialized.get("record_key") or "").strip() != record_key
        or bool(materialized.get("is_deleted", 0))
        for materialized in materialized_by_id.values()
    ):
        raise MutationRejected(
            409,
            "projection_materialization_conflict",
            "persisted split tree conflicts with the current flow projection",
        )
    materialized = materialized_by_id[row_id]
    if (
        int(materialized.get("record_id") or 0) != record_id
        or str(materialized.get("record_key") or "").strip() != record_key
        or int(materialized.get("revision") or 0) != output_revision
    ):
        raise MutationRejected(
            409,
            "projection_materialization_conflict",
            "persisted split row conflicts with the current flow projection",
        )
    from .split_edit_inputs import retire_superseded_automatic_inputs

    await retire_superseded_automatic_inputs(cur, org_id=ORG_ID, record_id=record_id, record_key=record_key)
    return materialized


async def apply_split_row_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext, *, restoring_history: bool = False
) -> None:
    from .split_structure import advance_split_structure

    row_id = str(body.entity_id or "").strip()
    if not row_id or str(body.payload.get("row_id") or row_id).strip() != row_id:
        raise MutationRejected(400, "invalid_entity_id", "split row_id is not canonical")
    await cur.execute(
        "select * from split_rows where org_id=%s and row_id=%s for update",
        (ORG_ID, row_id),
    )
    existing = dict(await cur.fetchone() or {})
    creation = None
    if body.operation == "insert":
        from .split_creation import prepare_split_creation

        creation = await prepare_split_creation(cur, body, user)
    field_key = _descriptor_field_key(body)
    if body.operation == "delete" and not existing:
        existing = await _materialize_automatic_projection_tree(cur, body, row_id=row_id, allow_parent=True)
    if (
        body.operation == "update"
        and not existing
        and field_key in _FIRST_EDITABLE_AUTOMATIC_SPLIT_FIELDS
        and "new_value" in body.payload
    ):
        existing = await _materialize_automatic_projection_tree(
            cur,
            body,
            row_id=row_id,
        )
    project_id = str(
        body.payload.get("recognized_project_id")
        or existing.get("recognized_project_id")
        or ""
    ).strip()
    if project_id:
        await _require_project(cur, project_id, user)
    if body.operation == "delete":
        if not existing or bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "split row no longer exists")
        from .split_structure import (
            publish_split_child_revisions,
            retain_split_source_identity,
            split_subtree,
            split_subtree_projects,
        )

        rows = await split_subtree(cur, row_id, org_id=user.org_id)
        for affected_project in sorted(await split_subtree_projects(cur, rows, org_id=user.org_id)):
            await _require_project(cur, affected_project, user)
        await retain_split_source_identity(cur, rows, org_id=user.org_id)
        await cur.execute(
            """update split_rows set is_deleted=1,updated_at=extract(epoch from now()),
                revision=revision+1
            where org_id=%s and row_id=any(%s::text[]) and coalesce(is_deleted,0)=0
            returning row_id,revision""",
            (ORG_ID, [row["row_id"] for row in rows]),
        )
        await publish_split_child_revisions(cur, await cur.fetchall(), root_id=row_id)
        await advance_split_structure(cur, existing["record_id"], org_id=user.org_id)
        return
    if body.operation == "insert" and existing and not bool(existing.get("is_deleted", 0)):
        raise MutationRejected(409, "entity_exists", "split row already exists")
    if body.operation == "update" and (not existing or bool(existing.get("is_deleted", 0))):
        raise MutationRejected(404, "entity_not_found", "split row no longer exists")
    if body.operation == "restore" and (not existing or not bool(existing.get("is_deleted", 0))):
        raise MutationRejected(404, "entity_not_found", "deleted split row no longer exists")
    if body.operation == "restore":
        from .split_structure import split_subtree, split_subtree_projects

        rows = await split_subtree(cur, row_id, org_id=user.org_id)
        for affected_project in sorted(await split_subtree_projects(cur, rows, org_id=user.org_id)):
            await _require_project(cur, affected_project, user)
        await cur.execute(
            """update split_rows set is_deleted=0,deleted_at=null,
            updated_at=extract(epoch from now()),revision=revision+1
            where org_id=%s and row_id=%s""",
            (ORG_ID, row_id),
        )
        await advance_split_structure(cur, existing["record_id"], org_id=user.org_id)
        return
    if field_key and "new_value" in body.payload:
        if not existing or bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "split row no longer exists")
        from .manual_source_amounts import edited_overrides

        if field_key in {"split_amount", "recognized_project_name", "recognized_cost_code",
                         "remark", "include_in_dynamic", "recognized_vendor_name", "attributed_contract"}:
            existing["leaf_overrides_json"] = json.dumps(edited_overrides(existing, field_key),
                ensure_ascii=False, sort_keys=True)
            await cur.execute("update split_rows set leaf_overrides_json=%s where org_id=%s and row_id=%s",
                              (existing["leaf_overrides_json"], user.org_id, row_id))
        value = body.payload.get("new_value")
        from .leaf_cell_overrides import LEAF_EDIT_FIELDS

        if field_key == "attributed_contract":
            from .contract_allocation import apply_leaf_contract_allocation

            await apply_leaf_contract_allocation(cur, body, user, existing, restoring_history=restoring_history)
            return
        if field_key in LEAF_EDIT_FIELDS:
            await cur.execute("select is_leaf from business_flow_projection_leaf_rows where org_id=%s and row_id=%s",
                              (user.org_id, row_id))
            leaf = await cur.fetchone()
            if not leaf or not leaf["is_leaf"]:
                raise MutationRejected(409, "leaf_required", "select one current leaf row")
            overrides = json.loads(existing.get("leaf_overrides_json") or "{}")
            if field_key == "include_in_dynamic":
                normalized = str(value).strip().lower()
                if normalized not in {"true", "false", "yes", "no", "1", "0", "是", "否"}:
                    raise MutationRejected(400, "invalid_value", "include_in_dynamic must be a boolean choice")
                value = "yes" if normalized in {"true", "yes", "1", "是"} else "no"
            elif field_key == "recognized_vendor_name":
                vendor_id, value = await _vendor_identity_for_name(cur, _stringify(value)) if value else ("", "")
                overrides["recognized_vendor_id"] = vendor_id
            overrides[field_key] = _stringify(value)
            await cur.execute("""update split_rows set leaf_overrides_json=%s,is_user_modified=1,
                updated_at=extract(epoch from now()),revision=revision+1 where org_id=%s and row_id=%s""",
                              (json.dumps(overrides, ensure_ascii=False, sort_keys=True), user.org_id, row_id))
            return
        if field_key == "recognized_project_name":
            recognized_project_id, recognized_project_name = (
                await _project_identity_for_name(cur, _stringify(value), user)
            )
            if not restoring_history:
                from .contract_allocation_edits import retain_invalidated_manual_allocation

                await retain_invalidated_manual_allocation(cur, org_id=user.org_id, row_id=row_id,
                    field=field_key, before=existing.get("recognized_project_id"), after=recognized_project_id)
            await cur.execute(
                """update split_rows set recognized_project_id=%s,
                recognized_project_state='user',recognized_project_name=%s,
                is_user_modified=1,updated_at=extract(epoch from now()),
                revision=revision+1 where org_id=%s and row_id=%s""",
                (recognized_project_id, recognized_project_name, ORG_ID, row_id),
            )
            return
        if field_key == "recognized_cost_code":
            recognized_cost_code, description = (
                await _cost_code_identity_for_value(cur, _stringify(value))
                if _stringify(value).strip() else ("", "")
            )
            if not restoring_history:
                from .contract_allocation_edits import retain_invalidated_manual_allocation

                await retain_invalidated_manual_allocation(cur, org_id=user.org_id, row_id=row_id,
                    field=field_key, before=existing.get("recognized_cost_code"), after=recognized_cost_code)
            await cur.execute(
                """update split_rows set recognized_cost_code=%s,
                recognized_cost_code_state='user',recognized_cost_code_desc=%s,
                is_user_modified=1,updated_at=extract(epoch from now()),
                revision=revision+1 where org_id=%s and row_id=%s""",
                (recognized_cost_code, description, ORG_ID, row_id),
            )
            return
        if field_key != "split_amount":
            raise MutationRejected(400, "unsupported_field", "split field is not editable")
        if not restoring_history:
            from .contract_allocation_edits import retain_invalidated_manual_allocation

            await retain_invalidated_manual_allocation(cur, org_id=user.org_id, row_id=row_id,
                field=field_key, before=existing.get("split_amount"), after=value)
        await cur.execute(
            """update split_rows set split_amount=%s,is_user_modified=1,
            updated_at=extract(epoch from now()),revision=revision+1
            where org_id=%s and row_id=%s""",
            (value, ORG_ID, row_id),
        )
        return
    required = ("record_id", "level", "sort_order")
    if any(key not in body.payload for key in required):
        raise MutationRejected(400, "split_payload_required", "split row payload is incomplete")
    if existing and int(body.payload["record_id"]) != int(existing["record_id"]):
        raise MutationRejected(400, "split_record_identity_immutable", "a split row cannot move to a different source record")
    await cur.execute(
        """insert into split_rows(
            row_id,record_id,record_key,parent_row_id,level,sort_order,project_name,cost_code,
            split_amount,split_basis,warning_flags,is_user_modified,updated_at,
            recognized_project_id,recognized_project_state,recognized_project_name,
            recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc,
            org_id,revision,is_deleted
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,extract(epoch from now()),
                 %s,%s,%s,%s,%s,%s,%s,1,0)
        on conflict(org_id,row_id) do update set
            record_id=excluded.record_id,parent_row_id=excluded.parent_row_id,
            level=excluded.level,sort_order=excluded.sort_order,
            project_name=excluded.project_name,cost_code=excluded.cost_code,
            split_amount=excluded.split_amount,split_basis=excluded.split_basis,
            warning_flags=excluded.warning_flags,is_user_modified=excluded.is_user_modified,
            recognized_project_id=excluded.recognized_project_id,
            recognized_project_state=excluded.recognized_project_state,
            recognized_project_name=excluded.recognized_project_name,
            recognized_cost_code=excluded.recognized_cost_code,
            recognized_cost_code_state=excluded.recognized_cost_code_state,
            recognized_cost_code_desc=excluded.recognized_cost_code_desc,
            updated_at=extract(epoch from now()),revision=split_rows.revision+1,is_deleted=0""",
        (
            row_id,
            int(body.payload["record_id"]),
            creation["record_key"] if creation else str(existing.get("record_key") or ""),
            str(body.payload.get("parent_row_id") or "") or None,
            int(body.payload["level"]),
            int(body.payload["sort_order"]),
            _stringify(body.payload.get("project_name")),
            _stringify(body.payload.get("cost_code")),
            body.payload.get("split_amount"),
            _stringify(body.payload.get("split_basis")),
            _json_payload_value(body.payload.get("warning_flags"), default=[]),
            1,  # Explicit user structure writes always own the resulting amount.
            project_id,
            _stringify(body.payload.get("recognized_project_state")),
            _stringify(body.payload.get("recognized_project_name")),
            _stringify(body.payload.get("recognized_cost_code")),
            _stringify(body.payload.get("recognized_cost_code_state")),
            _stringify(body.payload.get("recognized_cost_code_desc")),
            ORG_ID,
        ),
    )
    from .manual_source_amounts import edited_overrides

    await cur.execute("update split_rows set leaf_overrides_json=%s where org_id=%s and row_id=%s",
                      (json.dumps(edited_overrides(existing, "split_amount"), sort_keys=True), user.org_id, row_id))
    await advance_split_structure(cur, int(body.payload["record_id"]), org_id=user.org_id)


async def apply_contract_ledger_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    contract_id = str(body.entity_id or "").strip()
    if not contract_id or str(body.payload.get("id") or contract_id).strip() != contract_id:
        raise MutationRejected(400, "invalid_entity_id", "contract id is not canonical")
    await cur.execute(
        "select * from cloud_contract_ledger where org_id=%s and id=%s for update",
        (ORG_ID, contract_id),
    )
    existing = dict(await cur.fetchone() or {})
    project_id = str(body.payload.get("project_id") or existing.get("project_id") or "").strip()
    project_name = str(body.payload.get("project_name") or "").strip()
    if project_name:
        project_id = await _project_id_for_name(cur, project_name, user)
    else:
        await _require_project(cur, project_id, user)
    if body.operation in {"delete", "restore"}:
        target_deleted = body.operation == "delete"
        if not existing or bool(existing.get("is_deleted", 0)) == target_deleted:
            raise MutationRejected(404, "entity_not_found", "contract row is not in the required state")
        deleted_sql = "is_deleted=1,deleted_at=now()" if target_deleted else "is_deleted=0,deleted_at=null"
        await cur.execute(
            f"""update cloud_contract_ledger set {deleted_sql},updated_at=now(),revision=revision+1
            where org_id=%s and id=%s""",
            (ORG_ID, contract_id),
        )
        await cur.execute(
            f"""update cloud_contract_ledger_lines set {deleted_sql},updated_at=now(),revision=revision+1
            where org_id=%s and contract_id=%s and is_deleted<>%s returning id,revision""",
            (ORG_ID, contract_id, int(target_deleted)),
        )
        from .contract_edit_history import publish_cascade_line_revisions

        await publish_cascade_line_revisions(cur, await cur.fetchall())
        return
    async def recognized_identity(name):
        from costflow.services.supplier_directory import resolve_ordinary_contract_supplier

        from .flow_leaf_projection import _vendor_authority_rows, _vendor_resolver_from_rows

        resolver = _vendor_resolver_from_rows(await _vendor_authority_rows(cur))
        _, identity, _ = resolve_ordinary_contract_supplier(name, resolver)
        return identity

    field_key = _descriptor_field_key(body)
    if existing and field_key:
        if existing.get("is_deleted"):
            raise MutationRejected(404, "entity_not_found", "contract row no longer exists")
        field_columns = {
            "contract_no": "contract_no",
            "contract_name": "contract_name",
            "vendor_id": "vendor_id",
            "vendor_name": "vendor_name",
            "contract_amount": "contract_amount",
            "signed_date": "signed_date",
            "remark": "remark",
            "contract_kind": "contract_kind",
            "contracting_method": "contracting_method",
            "award_status": "award_status",
            "project_id": "project_id",
        }
        column = field_columns.get(field_key)
        if column is None:
            raise MutationRejected(400, "unsupported_field", "contract field is not editable")
        value = body.payload.get("new_value")
        if field_key == "project_id":
            value = await _project_id_for_name(cur, str(value or ""), user)
        from .contract_edit_history import ORDINARY_IMPORT_HEADER_FIELDS

        raw_json = existing.get("raw_json")
        if field_key in ORDINARY_IMPORT_HEADER_FIELDS:
            try:
                raw = json.loads(raw_json or "{}")
            except ValueError:
                raw = None
            if isinstance(raw, dict) and "_source_contract" not in raw:
                if raw.get("_ordinary_contract_file") or "source_sheet" in raw:
                    fields = set(raw.get("_manual_contract_fields") or ())
                    raw["_manual_contract_fields"] = sorted(fields | {field_key})
                if field_key == "award_status":
                    raw["_manual_award_status"] = " ".join(_stringify(value).casefold().split())
                raw_json = _json_payload_value(raw, default={})
        if field_key == "vendor_name":
            await cur.execute(
                """update cloud_contract_ledger set vendor_name=%s,vendor_id=%s,raw_json=%s,updated_at=now(),
                revision=revision+1 where org_id=%s and id=%s""",
                (value, await recognized_identity(value), raw_json, ORG_ID, contract_id),
            )
            return
        await cur.execute(
            f"""update cloud_contract_ledger set {column}=%s,raw_json=%s,updated_at=now(),
            revision=revision+1 where org_id=%s and id=%s""",
            (value, raw_json, ORG_ID, contract_id),
        )
        return
    contract_name = str(body.payload.get("contract_name") or "").strip()
    if not contract_name:
        raise MutationRejected(400, "contract_name_required", "contract name is required")
    raw = body.payload.get("raw_json", existing.get("raw_json"))
    raw_json = _json_payload_value(raw, default={}) if not isinstance(raw, str) else raw
    vendor_id = _stringify(body.payload.get("vendor_id"))
    if not vendor_id and body.payload.get("vendor_name"):
        vendor_id = await recognized_identity(body.payload["vendor_name"])
    await cur.execute(
        """insert into cloud_contract_ledger(
            id,org_id,contract_no,contract_name,vendor_id,vendor_name,contract_amount,
            signed_date,remark,project_id,contract_kind,contracting_method,award_status,
            preview_url,download_url,raw_json,created_at,updated_at,revision,is_deleted,deleted_at
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,now(),now(),1,0,null)
        on conflict(id) do update set
            contract_no=excluded.contract_no,contract_name=excluded.contract_name,
            vendor_id=excluded.vendor_id,vendor_name=excluded.vendor_name,
            contract_amount=excluded.contract_amount,signed_date=excluded.signed_date,
            remark=excluded.remark,project_id=excluded.project_id,
            contract_kind=excluded.contract_kind,contracting_method=excluded.contracting_method,
            award_status=excluded.award_status,
            preview_url=case when excluded.preview_url<>'' then excluded.preview_url else cloud_contract_ledger.preview_url end,
            download_url=case when excluded.download_url<>'' then excluded.download_url else cloud_contract_ledger.download_url end,
            raw_json=excluded.raw_json,updated_at=now(),revision=cloud_contract_ledger.revision+1,
            is_deleted=0,deleted_at=null""",
        (
            contract_id,
            ORG_ID,
            _stringify(body.payload.get("contract_no")),
            contract_name,
            vendor_id,
            _stringify(body.payload.get("vendor_name")),
            body.payload.get("contract_amount"),
            _stringify(body.payload.get("signed_date")),
            _stringify(body.payload.get("remark")),
            project_id,
            _stringify(body.payload.get("contract_kind")),
            _stringify(body.payload.get("contracting_method")),
            _stringify(body.payload.get("award_status")),
            _stringify(body.payload.get("preview_url")),
            _stringify(body.payload.get("download_url")),
            raw_json,
        ),
    )


async def apply_contract_ledger_line_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    line_id = str(body.entity_id or "").strip()
    if not line_id or str(body.payload.get("id") or line_id).strip() != line_id:
        raise MutationRejected(400, "invalid_entity_id", "contract line id is not canonical")
    await cur.execute(
        "select * from cloud_contract_ledger_lines where org_id=%s and id=%s for update",
        (ORG_ID, line_id),
    )
    existing = dict(await cur.fetchone() or {})
    try:
        existing_raw = json.loads(existing.get("raw_json") or "{}")
    except ValueError:
        existing_raw = None
    edited_file_line = isinstance(existing_raw, dict) and "_contract_file_line" in existing_raw
    edited_raw_json = existing.get("raw_json")
    if edited_file_line:
        existing_raw["user_edited"] = True
        edited_raw_json = _json_payload_value(existing_raw, default={})
    contract_id = str(body.payload.get("contract_id") or existing.get("contract_id") or "").strip()
    if not contract_id:
        raise MutationRejected(400, "contract_id_required", "contract_id is required")
    await cur.execute(
        "select project_id from cloud_contract_ledger where org_id=%s and id=%s and coalesce(is_deleted,0)=0 for update",
        (ORG_ID, contract_id),
    )
    contract = dict(await cur.fetchone() or {})
    if not contract:
        raise MutationRejected(404, "entity_not_found", "parent contract no longer exists")
    field_key = _descriptor_field_key(body)
    is_field_update = bool(field_key and "new_value" in body.payload)
    project_id = str(
        body.payload.get("project_id")
        or existing.get("project_id")
        or contract.get("project_id")
        or ""
    ).strip()
    project_name = str(body.payload.get("project_name") or "").strip()
    if project_name:
        project_id = await _project_id_for_name(cur, project_name, user)
    if body.operation == "upsert" and not is_field_update and project_id != str(contract.get("project_id") or "").strip():
        raise MutationRejected(400, "project_mismatch", "contract line project differs from parent")
    await _require_project(cur, project_id, user)
    if body.operation in {"delete", "restore"}:
        target_deleted = body.operation == "delete"
        if not existing or bool(existing.get("is_deleted", 0)) == target_deleted:
            raise MutationRejected(404, "entity_not_found", "contract line is not in the required state")
        deleted_sql = "is_deleted=1,deleted_at=now()" if target_deleted else "is_deleted=0,deleted_at=null"
        await cur.execute(
            f"""update cloud_contract_ledger_lines set {deleted_sql},raw_json=%s,updated_at=now(),revision=revision+1
            where org_id=%s and id=%s""",
            (edited_raw_json, ORG_ID, line_id),
        )
        return
    if is_field_update:
        if not existing or bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "contract line no longer exists")
        field_columns = {
            "project_id": "project_id",
            "scope_cost_code": "scope_cost_code",
            "split_amount": "split_amount",
        }
        column = field_columns.get(field_key)
        if column is None:
            raise MutationRejected(400, "unsupported_field", "contract line field is not editable")
        value = body.payload.get("new_value")
        if field_key == "project_id":
            value = await _project_id_for_name(cur, str(value or ""), user)
        elif field_key == "scope_cost_code":
            value = await _contract_allocation_code_value(cur, value)
        await cur.execute(
            f"""update cloud_contract_ledger_lines set {column}=%s,raw_json=%s,updated_at=now(),
            revision=revision+1 where org_id=%s and id=%s""",
            (value, edited_raw_json, ORG_ID, line_id),
        )
        return
    raw = existing_raw if edited_file_line else body.payload.get("raw_json", existing.get("raw_json"))
    raw_json = _json_payload_value(raw, default={}) if not isinstance(raw, str) else raw
    scope_cost_code = await _contract_allocation_code_value(cur, body.payload.get("scope_cost_code"))
    await cur.execute(
        """insert into cloud_contract_ledger_lines(
            id,org_id,contract_id,scope_cost_code,split_amount,project_id,raw_json,
            created_at,updated_at,revision,is_deleted,deleted_at
        ) values(%s,%s,%s,%s,%s,%s,%s::jsonb,now(),now(),1,0,null)
        on conflict(id) do update set contract_id=excluded.contract_id,
            scope_cost_code=excluded.scope_cost_code,split_amount=excluded.split_amount,
            project_id=excluded.project_id,raw_json=excluded.raw_json,updated_at=now(),
            revision=cloud_contract_ledger_lines.revision+1,is_deleted=0,deleted_at=null""",
        (
            line_id,
            ORG_ID,
            contract_id,
            scope_cost_code,
            body.payload.get("split_amount"),
            project_id,
            raw_json,
        ),
    )




async def apply_cost_code_dict_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    _require_global_editor(user)
    code = str(body.entity_id or "").strip()
    if not code or str(body.payload.get("code") or code).strip() != code:
        raise MutationRejected(400, "invalid_entity_id", "cost code must match entity_id")
    await cur.execute(
        "select * from cloud_cost_code_dict where org_id=%s and code=%s for update",
        (ORG_ID, code),
    )
    existing = dict(await cur.fetchone() or {})
    if body.operation in {"delete", "restore"}:
        if not existing:
            raise MutationRejected(404, "entity_not_found", "cost code row no longer exists")
        is_deleted = 1 if body.operation == "delete" else 0
        await cur.execute(
            """update cloud_cost_code_dict set is_deleted=%s,
            deleted_at=case when %s=1 then now() else null end,
            updated_at=now(),revision=revision+1 where org_id=%s and code=%s""",
            (is_deleted, is_deleted, ORG_ID, code),
        )
        return
    field_key = _descriptor_field_key(body)
    if field_key and "new_value" in body.payload:
        if not existing or bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "cost code row no longer exists")
        field_columns = {
            "description": "description",
            "desc_zh": "desc_zh",
            "scope_en": "scope_en",
            "scope_zh": "scope_zh",
        }
        column = field_columns.get(field_key)
        if column is None:
            raise MutationRejected(400, "unsupported_field", "cost code field is not editable")
        await cur.execute(
            f"""update cloud_cost_code_dict set {column}=%s,updated_at=now(),
            revision=revision+1 where org_id=%s and code=%s""",
            (_stringify(body.payload.get("new_value")), ORG_ID, code),
        )
        return
    await cur.execute(
        """insert into cloud_cost_code_dict(
            org_id,code,description,desc_zh,scope_en,scope_zh,level,sort_index,
            source,created_at,updated_at,revision,is_deleted,deleted_at,raw_json
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now(),1,0,null,%s)
        on conflict(org_id,code) do update set
            description=excluded.description,desc_zh=excluded.desc_zh,
            scope_en=excluded.scope_en,scope_zh=excluded.scope_zh,
            level=excluded.level,sort_index=excluded.sort_index,source=excluded.source,
            updated_at=now(),revision=cloud_cost_code_dict.revision+1,
            is_deleted=0,deleted_at=null,raw_json=excluded.raw_json""",
        (
            ORG_ID,
            code,
            _stringify(body.payload.get("description")),
            _stringify(body.payload.get("desc_zh")),
            _stringify(body.payload.get("scope_en")),
            _stringify(body.payload.get("scope_zh")),
            _optional_int(body.payload.get("level"), default=3),
            _optional_int(body.payload.get("sort_index"), default=0),
            _stringify(body.payload.get("source") or "manual"),
            _json_payload(body.payload),
        ),
    )


async def apply_knowledge_base_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    _require_global_editor(user)
    entry_id = _required_int(body.entity_id, field="id")
    await cur.execute(
        "select * from cloud_knowledge_base_entries where org_id=%s and id=%s for update",
        (ORG_ID, entry_id),
    )
    existing = dict(await cur.fetchone() or {})
    if body.operation in {"delete", "restore"}:
        if not existing:
            raise MutationRejected(404, "entity_not_found", "knowledge entry no longer exists")
        is_deleted = 1 if body.operation == "delete" else 0
        await cur.execute(
            """update cloud_knowledge_base_entries set is_deleted=%s,
            deleted_at=case when %s=1 then now() else null end,
            updated_at=extract(epoch from now()),revision=revision+1
            where org_id=%s and id=%s""",
            (is_deleted, is_deleted, ORG_ID, entry_id),
        )
        return
    content = str(body.payload.get("content") or "")
    if not content:
        raise MutationRejected(400, "content_required", "knowledge content is required")
    embedding = _decode_optional_base64(body.payload.get("embedding"), field="embedding")
    await cur.execute(
        """insert into cloud_knowledge_base_entries(
            org_id,id,title,content,tags,embedding,embed_model,author,created_at,updated_at,
            revision,is_deleted,deleted_at
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,extract(epoch from now()),
          extract(epoch from now()),1,0,null)
        on conflict(org_id,id) do update set
            title=excluded.title,content=excluded.content,tags=excluded.tags,
            embedding=excluded.embedding,embed_model=excluded.embed_model,
            author=excluded.author,updated_at=extract(epoch from now()),
            revision=cloud_knowledge_base_entries.revision+1,is_deleted=0,deleted_at=null""",
        (
            ORG_ID,
            entry_id,
            _optional_text(body.payload.get("title")),
            content,
            _optional_text(body.payload.get("tags")),
            embedding,
            _optional_text(body.payload.get("embed_model")),
            _optional_text(body.payload.get("author") or user.display_name or user.user_id),
        ),
    )


async def apply_reconciliation_result_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    _require_global_editor(user)
    record_id = _required_int(body.entity_id, field="record_id")
    await cur.execute(
        """select * from cloud_reconciliation_results
        where org_id=%s and record_id=%s for update""",
        (ORG_ID, record_id),
    )
    existing = dict(await cur.fetchone() or {})
    if body.operation in {"delete", "restore"}:
        if not existing:
            raise MutationRejected(404, "entity_not_found", "reconciliation row no longer exists")
        is_deleted = 1 if body.operation == "delete" else 0
        await cur.execute(
            """update cloud_reconciliation_results set is_deleted=%s,
            deleted_at=case when %s=1 then now() else null end,
            updated_at=extract(epoch from now()),revision=revision+1
            where org_id=%s and record_id=%s""",
            (is_deleted, is_deleted, ORG_ID, record_id),
        )
        return
    status = str(body.payload.get("status") or "").strip()
    if not status:
        raise MutationRejected(400, "status_required", "reconciliation status is required")
    payload = body.payload.get("payload")
    payload_text = payload if isinstance(payload, str) else _json_payload_value(payload, default={})
    await cur.execute(
        """insert into cloud_reconciliation_results(
            org_id,record_id,status,confidence,payload,source_file,updated_at,
            revision,is_deleted,deleted_at
        ) values(%s,%s,%s,%s,%s,%s,extract(epoch from now()),1,0,null)
        on conflict(org_id,record_id) do update set
            status=excluded.status,confidence=excluded.confidence,payload=excluded.payload,
            source_file=excluded.source_file,updated_at=extract(epoch from now()),
            revision=cloud_reconciliation_results.revision+1,is_deleted=0,deleted_at=null""",
        (
            ORG_ID,
            record_id,
            status,
            body.payload.get("confidence"),
            payload_text,
            _optional_text(body.payload.get("source_file")),
        ),
    )


async def apply_ai_cost_analysis_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    analysis_id = str(body.entity_id or "").strip()
    if not analysis_id or str(body.payload.get("id") or analysis_id).strip() != analysis_id:
        raise MutationRejected(400, "invalid_entity_id", "analysis id must match entity_id")
    await cur.execute(
        "select * from ai_cost_analysis where org_id=%s and id=%s for update",
        (ORG_ID, analysis_id),
    )
    existing = dict(await cur.fetchone() or {})
    project_id = str(body.payload.get("project_id") or existing.get("project_id") or "").strip()
    if project_id:
        await _require_project(cur, project_id, user)
    else:
        _require_global_editor(user)
    if body.operation in {"delete", "restore"}:
        if not existing:
            raise MutationRejected(404, "entity_not_found", "AI analysis row no longer exists")
        is_deleted = 1 if body.operation == "delete" else 0
        await cur.execute(
            """update ai_cost_analysis set is_deleted=%s,
            deleted_at=case when %s=1 then now()::text else null end,
            updated_at=now()::text,revision=revision+1 where org_id=%s and id=%s""",
            (is_deleted, is_deleted, ORG_ID, analysis_id),
        )
        return
    await cur.execute(
        """insert into ai_cost_analysis(
            id,org_id,record_id,project_id,status,reported_total,rows_json,advice,
            warnings_json,created_by,created_at,updated_at,revision,is_deleted,deleted_at,
            content_hash,raw_json
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now()::text,now()::text,1,0,null,%s,%s)
        on conflict(id) do update set
            record_id=excluded.record_id,project_id=excluded.project_id,status=excluded.status,
            reported_total=excluded.reported_total,rows_json=excluded.rows_json,
            advice=excluded.advice,warnings_json=excluded.warnings_json,
            updated_at=now()::text,revision=ai_cost_analysis.revision+1,
            is_deleted=0,deleted_at=null,content_hash=excluded.content_hash,
            raw_json=excluded.raw_json""",
        (
            analysis_id,
            ORG_ID,
            _optional_int(body.payload.get("record_id"), default=0) or None,
            project_id or None,
            _stringify(body.payload.get("status")),
            body.payload.get("reported_total"),
            _json_or_text(body.payload.get("rows_json"), default=[]),
            _optional_text(body.payload.get("advice")),
            _json_or_text(body.payload.get("warnings_json"), default=[]),
            _stringify(body.payload.get("created_by") or user.user_id),
            _payload_content_hash(body.payload),
            _json_payload(body.payload),
        ),
    )


async def apply_source_version_record_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    _require_global_editor(user)
    source_key, version_id = _canonical_entity_parts(body, "source_key", "version_id")
    await cur.execute(
        """select * from cloud_source_version_records
        where org_id=%s and source_key=%s and version_id=%s for update""",
        (ORG_ID, source_key, version_id),
    )
    existing = dict(await cur.fetchone() or {})
    if body.operation in {"delete", "restore"}:
        if not existing:
            raise MutationRejected(404, "entity_not_found", "source version no longer exists")
        is_deleted = 1 if body.operation == "delete" else 0
        await cur.execute(
            """update cloud_source_version_records set is_deleted=%s,
            deleted_at=case when %s=1 then now()::text else null end,
            updated_at=now()::text,revision=revision+1
            where org_id=%s and source_key=%s and version_id=%s""",
            (is_deleted, is_deleted, ORG_ID, source_key, version_id),
        )
        return
    await cur.execute(
        """insert into cloud_source_version_records(
            org_id,source_key,version_id,source_updated_at,artifact_name,artifact_hash,
            row_count,insert_count,update_count,delete_or_missing_count,row_fingerprint_hash,
            created_by,created_at,updated_at,revision,is_deleted,deleted_at,raw_json
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now()::text,now()::text,1,0,null,%s)
        on conflict(org_id,source_key,version_id) do update set
            source_updated_at=excluded.source_updated_at,artifact_name=excluded.artifact_name,
            artifact_hash=excluded.artifact_hash,row_count=excluded.row_count,
            insert_count=excluded.insert_count,update_count=excluded.update_count,
            delete_or_missing_count=excluded.delete_or_missing_count,
            row_fingerprint_hash=excluded.row_fingerprint_hash,
            updated_at=now()::text,revision=cloud_source_version_records.revision+1,
            is_deleted=0,deleted_at=null,raw_json=excluded.raw_json""",
        (
            ORG_ID,
            source_key,
            version_id,
            _optional_text(body.payload.get("source_updated_at")),
            _optional_text(body.payload.get("artifact_name")),
            _optional_text(body.payload.get("artifact_hash")),
            _optional_int(body.payload.get("row_count"), default=0),
            _optional_int(body.payload.get("insert_count"), default=0),
            _optional_int(body.payload.get("update_count"), default=0),
            _optional_int(body.payload.get("delete_or_missing_count"), default=0),
            _optional_text(body.payload.get("row_fingerprint_hash")),
            _stringify(body.payload.get("created_by") or user.user_id),
            _json_payload(body.payload),
        ),
    )


async def apply_budget_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    project_id = _canonical_project_id(body)
    await _require_project(cur, project_id, user)
    operation = body.operation
    if operation == "set_current":
        version_id = str(body.payload.get("version_id") or "").strip()
        if not version_id:
            raise MutationRejected(400, "version_id_required", "version_id is required")
        await cur.execute(
            """select version_id from cloud_project_budget_versions
            where org_id=%s and project_id=%s and version_id=%s
              and coalesce(is_deleted,0)=0
            for update""",
            (ORG_ID, project_id, version_id),
        )
        if await cur.fetchone() is None:
            raise MutationRejected(404, "entity_not_found", "budget version row no longer exists")
        await cur.execute(
            """update cloud_project_budget_versions
            set is_current=0, revision=revision+1, updated_at=now()
            where org_id=%s and project_id=%s and version_id<>%s and is_current=1""",
            (ORG_ID, project_id, version_id),
        )
        await cur.execute(
            """update cloud_project_budget_versions
            set is_current=1, revision=revision+1, updated_at=now()
            where org_id=%s and project_id=%s and version_id=%s
              and coalesce(is_deleted,0)=0""",
            (ORG_ID, project_id, version_id),
        )
        await cur.execute("update cloud_project_budget_tabs set revision=revision+1,updated_at=now() where org_id=%s and project_id=%s",
                          (ORG_ID, project_id))
        return
    if operation == "update_current":
        await cur.execute(
            """select version_id from cloud_project_budget_versions
            where org_id=%s and project_id=%s and is_current=1
              and coalesce(is_deleted,0)=0 for update""",
            (ORG_ID, project_id),
        )
        current = await cur.fetchone()
        if current is None:
            raise MutationRejected(
                404, "entity_not_found", "current budget version row no longer exists"
            )
        assignments: list[str] = ["updated_at=now()", "revision=revision+1"]
        params: list[Any] = []
        json_fields = {
            "snapshot": "snapshot_json",
            "recognized": "recognized_json",
            "column_label_map": "column_label_map_json",
        }
        scalar_fields = {
            "summary_row_index": "summary_row_index",
            "summary_row_manual": "summary_row_manual",
            "budget_amount": "budget_amount",
            "header_row_number": "header_row_number",
        }
        for payload_key, column in json_fields.items():
            if payload_key in body.payload:
                assignments.append(f"{column}=%s")
                params.append(_json_payload_value(body.payload.get(payload_key), default={}))
        for payload_key, column in scalar_fields.items():
            if payload_key in body.payload:
                assignments.append(f"{column}=%s")
                value = body.payload.get(payload_key)
                if payload_key == "summary_row_manual":
                    value = int(bool(value))
                elif payload_key in {"summary_row_index", "header_row_number"}:
                    value = _optional_int(value, default=0)
                params.append(value)
        params.extend([ORG_ID, project_id, str(current.get("version_id") or "")])
        await cur.execute(
            f"""update cloud_project_budget_versions set {', '.join(assignments)}
            where org_id=%s and project_id=%s and version_id=%s
              and coalesce(is_deleted,0)=0""",
            tuple(params),
        )
        return
    if operation == "hard_delete":
        await cur.execute(
            """select project_id from cloud_project_budget_tabs
            where org_id=%s and project_id=%s for update""",
            (ORG_ID, project_id),
        )
        if await cur.fetchone() is None:
            raise MutationRejected(404, "entity_not_found", "budget tab row no longer exists")
        await cur.execute(
            "delete from cloud_budget_rows where org_id=%s and project_id=%s",
            (ORG_ID, project_id),
        )
        await cur.execute(
            "delete from cloud_project_budget_versions where org_id=%s and project_id=%s",
            (ORG_ID, project_id),
        )
        await cur.execute(
            "delete from cloud_project_budget_tabs where org_id=%s and project_id=%s",
            (ORG_ID, project_id),
        )
        return
    if operation == "rename":
        new_project_id = str(body.payload.get("new_project_id") or "").strip()
        if not new_project_id:
            raise MutationRejected(400, "new_project_id_required", "new_project_id is required")
        if new_project_id == project_id:
            raise MutationRejected(
                400, "invalid_target_project", "target project must differ from source project"
            )
        await _require_project(cur, new_project_id, user)
        await cur.execute("select project_id from cloud_project_budget_tabs where org_id=%s and project_id=%s for update",
                          (ORG_ID, project_id))
        if await cur.fetchone() is None:
            raise MutationRejected(404, "entity_not_found", "source budget tab no longer exists")
        await cur.execute(
            """select 1 from cloud_project_budget_tabs
            where org_id=%s and project_id=%s
            union all
            select 1 from cloud_project_budget_versions
            where org_id=%s and project_id=%s
            limit 1""",
            (ORG_ID, new_project_id, ORG_ID, new_project_id),
        )
        if await cur.fetchone() is not None:
            raise MutationRejected(
                409,
                "target_budget_not_empty",
                "target project already has budget data",
            )
        await cur.execute(
            """update cloud_project_budget_versions set project_id=%s,
            updated_at=now(),revision=revision+1
            where org_id=%s and project_id=%s""",
            (new_project_id, ORG_ID, project_id),
        )
        await cur.execute(
            """update cloud_budget_rows set project_id=%s,
            updated_at=now(),revision=revision+1
            where org_id=%s and project_id=%s""",
            (new_project_id, ORG_ID, project_id),
        )
        await cur.execute(
            """update cloud_project_budget_tabs set project_id=%s,tab_alias=%s,
            updated_at=now(),revision=revision+1
            where org_id=%s and project_id=%s""",
            (
                new_project_id,
                str(body.payload.get("new_alias") or "").strip(),
                ORG_ID,
                project_id,
            ),
        )
        return
    if operation in {"soft_delete", "restore"}:
        current_deleted = 0 if operation == "soft_delete" else 1
        await cur.execute(
            f"""select project_id from cloud_project_budget_tabs
            where org_id=%s and project_id=%s and coalesce(is_deleted,0)={current_deleted}
            for update""",
            (ORG_ID, project_id),
        )
        if await cur.fetchone() is None:
            raise MutationRejected(404, "entity_not_found", "budget tab row no longer exists")
        if operation == "soft_delete":
            deleted_sql = "is_deleted=1, deleted_at=now()"
        else:
            deleted_sql = "is_deleted=0, deleted_at=null"
        await cur.execute(
            f"""update cloud_project_budget_tabs
            set {deleted_sql}, revision=revision+1, updated_at=now()
            where org_id=%s and project_id=%s""",
            (ORG_ID, project_id),
        )
        return
    version = body.payload.get("version")
    if not isinstance(version, dict) or not str(version.get("version_id") or "").strip():
        raise MutationRejected(400, "version_payload_required", "version payload is required")
    version_id = str(version["version_id"]).strip()
    await cur.execute(
        """update cloud_project_budget_versions
        set is_current=0, updated_at=now()
        where org_id=%s and project_id=%s and version_id<>%s and is_current=1""",
        (ORG_ID, project_id, version_id),
    )
    await cur.execute(
        """insert into cloud_project_budget_versions(
            org_id, project_id, version_id, imported_at, imported_by, budget_amount,
            source_file_name, source_sheet_name, header_row_number, summary_row_index,
            summary_row_manual, original_columns_json, snapshot_json,
            column_label_map_json, recognized_json, is_current, created_at, updated_at,
            revision, is_deleted, deleted_at, raw_json
        ) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,now(),now(),1,0,null,%s)
        on conflict(org_id,project_id,version_id) do update set
            imported_at=excluded.imported_at,
            imported_by=excluded.imported_by,
            budget_amount=excluded.budget_amount,
            source_file_name=excluded.source_file_name,
            source_sheet_name=excluded.source_sheet_name,
            header_row_number=excluded.header_row_number,
            summary_row_index=excluded.summary_row_index,
            summary_row_manual=excluded.summary_row_manual,
            original_columns_json=excluded.original_columns_json,
            snapshot_json=excluded.snapshot_json,
            column_label_map_json=excluded.column_label_map_json,
            recognized_json=excluded.recognized_json,
            is_current=1,
            updated_at=now(),
            revision=cloud_project_budget_versions.revision+1,
            is_deleted=0,
            deleted_at=null,
            raw_json=excluded.raw_json""",
        (
            ORG_ID,
            project_id,
            version_id,
            _optional_text(version.get("imported_at")),
            _stringify(version.get("imported_by")),
            version.get("budget_amount"),
            _stringify(version.get("source_file_name")),
            _stringify(version.get("source_sheet_name")),
            _optional_int(version.get("header_row_number"), default=0),
            _optional_int(version.get("summary_row_index"), default=-1),
            int(bool(version.get("summary_row_manual", False))),
            _json_payload_value(version.get("original_columns"), default=[]),
            _json_payload_value(version.get("snapshot"), default=[]),
            _json_payload_value(version.get("column_label_map"), default={}),
            _json_payload_value(version.get("recognized"), default={}),
            _json_payload(version),
        ),
    )
    await cur.execute(
        """select project_id, tab_alias, tab_order, is_deleted
        from cloud_project_budget_tabs
        where org_id=%s and project_id=%s
        for update""",
        (ORG_ID, project_id),
    )
    existing_tab = await cur.fetchone()
    tab_alias = version.get("tab_alias")
    if existing_tab is None:
        await cur.execute(
            "select coalesce(max(tab_order),-1)+1 as nxt from cloud_project_budget_tabs where org_id=%s",
            (ORG_ID,),
        )
        order_row = await cur.fetchone()
        tab_order = int(order_row["nxt"] if order_row is not None else 0)
        await cur.execute(
            """insert into cloud_project_budget_tabs(
                org_id, project_id, tab_alias, tab_order, is_deleted,
                deleted_at, created_at, updated_at, revision
            ) values (%s,%s,%s,%s,0,null,now(),now(),1)""",
            (ORG_ID, project_id, _stringify(tab_alias), tab_order),
        )
        return
    if tab_alias is None:
        await cur.execute(
            """update cloud_project_budget_tabs
            set is_deleted=0, deleted_at=null, updated_at=now(), revision=revision+1
            where org_id=%s and project_id=%s""",
            (ORG_ID, project_id),
        )
    else:
        await cur.execute(
            """update cloud_project_budget_tabs
            set tab_alias=%s, is_deleted=0, deleted_at=null,
                updated_at=now(), revision=revision+1
            where org_id=%s and project_id=%s""",
            (_stringify(tab_alias), ORG_ID, project_id),
        )


async def _require_project(cur, project_id: str, user: UserContext, *, allow_deleted=False, lock=True) -> None:
    if not project_id:
        raise MutationRejected(400, "project_id_required", "project_id is required")
    allowed_projects = {
        str(candidate or "").strip()
        for candidate in user.project_ids
        if str(candidate or "").strip()
    }
    if canonical_role(user.role) != ROLE_SUPER_ADMIN and project_id not in allowed_projects:
        raise MutationRejected(
            403,
            "project_access_denied",
            "user cannot edit the requested project",
        )
    await cur.execute(
        "select 1 from cloud_project_master where org_id=%s and project_id=%s"
        + ("" if allow_deleted else " and coalesce(is_deleted,0)=0") + (" for update" if lock else ""),
        (ORG_ID, project_id),
    )
    if await cur.fetchone() is None:
        raise MutationRejected(404, "entity_not_found", "project row no longer exists")


async def _project_identity_for_name(
    cur, project_name: str, user: UserContext
) -> tuple[str, str]:
    clean_name = str(project_name or "").strip()
    if not clean_name:
        raise MutationRejected(400, "project_name_required", "project name is required")
    await cur.execute(
        """select project_id,project_name from cloud_project_master
        where org_id=%s and lower(btrim(project_name))=lower(btrim(%s))
          and coalesce(is_deleted,0)=0
        order by project_id limit 2 for update""",
        (ORG_ID, clean_name),
    )
    matches = [dict(row) for row in await cur.fetchall()]
    if not matches:
        raise MutationRejected(404, "project_name_not_found", "project name is not authoritative")
    if len(matches) != 1:
        raise MutationRejected(409, "ambiguous_project_name", "project name is ambiguous")
    project_id = str(matches[0].get("project_id") or "").strip()
    await _require_project(cur, project_id, user)
    canonical_name = str(matches[0].get("project_name") or clean_name).strip()
    return project_id, canonical_name


async def _project_id_for_name(cur, project_name: str, user: UserContext) -> str:
    project_id, _project_name = await _project_identity_for_name(cur, project_name, user)
    return project_id


async def _vendor_identity_for_name(cur, vendor_name: str) -> tuple[str, str]:
    clean_name = str(vendor_name or "").strip()
    if not clean_name:
        raise MutationRejected(400, "vendor_name_required", "supplier name is required")
    await cur.execute(
        """select vendor_id,vendor_name from cloud_vendor_master
        where org_id=%s and lower(btrim(vendor_name))=lower(btrim(%s))
          and coalesce(is_deleted,0)=0
        order by vendor_id limit 2 for update""",
        (ORG_ID, clean_name),
    )
    matches = [dict(row) for row in await cur.fetchall()]
    if not matches:
        raise MutationRejected(404, "vendor_name_not_found", "supplier name is not authoritative")
    if len(matches) != 1:
        raise MutationRejected(409, "ambiguous_vendor_name", "supplier name is ambiguous")
    return (
        str(matches[0].get("vendor_id") or "").strip(),
        str(matches[0].get("vendor_name") or clean_name).strip(),
    )


async def _contract_allocation_code_value(cur, value: object) -> str:
    """Keep explicit unknown allocation inputs for unclassified accounting."""
    clean_value = _stringify(value).strip()
    if not clean_value:
        return ""
    try:
        return (await _cost_code_identity_for_value(cur, clean_value))[0]
    except MutationRejected as exc:
        if exc.code != "cost_code_not_found":
            raise
        return clean_value


async def _cost_code_identity_for_value(cur, value: str) -> tuple[str, str]:
    from costflow.services.cost_code_utils import explicit_cost_code

    clean_value = str(value or "").strip()
    if not clean_value:
        raise MutationRejected(400, "cost_code_required", "cost code is required")
    clean_value = explicit_cost_code(clean_value) or clean_value
    await cur.execute(
        """select code,description from cloud_cost_code_dict
        where org_id=%s and coalesce(is_deleted,0)=0
          and nullif(btrim(coalesce(description,'')),'') is not null
          and (
            lower(btrim(code))=lower(btrim(%s))
            or lower(btrim(code || ' ' || description))=lower(btrim(%s))
            or lower(btrim(code || ' ' || desc_zh))=lower(btrim(%s))
          )
        order by code limit 2 for update""",
        (ORG_ID, clean_value, clean_value, clean_value),
    )
    matches = [dict(row) for row in await cur.fetchall()]
    if not matches:
        raise MutationRejected(
            404,
            "cost_code_not_found",
            "cost code and English description are not authoritative",
        )
    if len(matches) != 1:
        raise MutationRejected(409, "ambiguous_cost_code", "cost code is ambiguous")
    return (
        str(matches[0].get("code") or "").strip(),
        str(matches[0].get("description") or "").strip(),
    )


def _canonical_entity_parts(
    body: MutationDryRunRequest,
    *payload_keys: str,
    require_payload_keys: bool = False,
) -> tuple[str, ...]:
    entity_id = str(body.entity_id or "").strip()
    parts = tuple(part.strip() for part in entity_id.split(":"))
    if len(parts) != len(payload_keys) or any(not part for part in parts):
        raise MutationRejected(400, "invalid_entity_id", "entity_id is not canonical")
    for payload_key, canonical_value in zip(payload_keys, parts, strict=True):
        if payload_key not in body.payload:
            if require_payload_keys:
                raise MutationRejected(
                    400,
                    "missing_identity",
                    f"payload {payload_key} is required",
                )
            continue
        payload_value = str(body.payload.get(payload_key) or "").strip()
        if payload_value != canonical_value:
            raise MutationRejected(
                400,
                "entity_id_mismatch",
                f"payload {payload_key} does not match canonical entity_id",
            )
    return parts


def _canonical_project_id(body: MutationDryRunRequest) -> str:
    project_id = str(body.entity_id or "").strip()
    if not project_id or ":" in project_id:
        raise MutationRejected(400, "invalid_entity_id", "entity_id is not canonical")
    if "project_id" in body.payload:
        payload_project_id = str(body.payload.get("project_id") or "").strip()
        if payload_project_id != project_id:
            raise MutationRejected(
                400,
                "entity_id_mismatch",
                "payload project_id does not match canonical entity_id",
            )
    return project_id


def _stringify(value: Any) -> str:
    return "" if value is None else str(value)


def _descriptor_field_key(body: MutationDryRunRequest) -> str:
    return str(body.payload.get("field_key") or body.field_key or "").strip()


def _json_payload(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _payload_content_hash(payload: dict[str, Any]) -> str:
    business_payload = {key: value for key, value in payload.items() if key != "content_hash"}
    canonical = json.dumps(
        business_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _json_payload_value(value: Any, *, default: Any) -> str:
    return json.dumps(
        default if value is None else value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _optional_int(value: Any, *, default: int) -> int:
    if value is None:
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise MutationRejected(400, "invalid_integer", "integer field is invalid") from exc


def _required_int(value: Any, *, field: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise MutationRejected(400, "invalid_entity_id", f"{field} must be an integer") from exc
    if parsed < 0:
        raise MutationRejected(400, "invalid_entity_id", f"{field} must be non-negative")
    return parsed


def _require_global_editor(user: UserContext) -> None:
    # The app/repository permission boundary has already evaluated the exact
    # operation, edit scope, and per-user allow/deny rules.  Rechecking only the
    # coarse JWT role here would incorrectly reject an explicitly authorized
    # guest and would bypass project-type/cost-owner edit scopes.
    del user


def _decode_optional_base64(value: Any, *, field: str) -> bytes | None:
    if value is None or value == "":
        return None
    if isinstance(value, bytes):
        return value
    try:
        return base64.b64decode(str(value), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise MutationRejected(400, "invalid_base64", f"{field} must be valid base64") from exc


def _json_or_text(value: Any, *, default: Any) -> str:
    if isinstance(value, str):
        return value
    return _json_payload_value(value, default=default)


def _custom_column_metadata(
    *, view_key: str, column_key: str, existing: Any, is_deleted: bool
) -> dict[str, Any]:
    order_index = existing["order_index"]
    return {
        "view_key": view_key,
        "column_key": column_key,
        "label": str(existing["label"] or column_key),
        "value_type": str(existing["value_type"] or "text"),
        "order_index": int(order_index if order_index is not None else 1000),
        "created_by": str(existing["created_by"] or ""),
        "is_deleted": bool(is_deleted),
    }


async def apply_financial_ledger_mutation(cur, body, user):
    from .financial_ledger_accounting import apply_financial_ledger_mutation as apply_ledger

    await apply_ledger(cur, body, user)


MUTATION_HANDLERS: dict[tuple[str, str], MutationHandler] = {
    ("upsert", "financial_ledger"): apply_financial_ledger_mutation,
    ("bind", "project_mapping"): apply_project_mapping_mutation,
    ("unbind", "project_mapping"): apply_project_mapping_mutation,
    ("restore_automatic", "project_mapping"): apply_project_mapping_mutation,
    ("upsert", "project_profile"): apply_project_profile_mutation,
    ("upsert", "project_master"): apply_project_master_mutation,
    ("upsert", "vendor_master"): apply_vendor_master_mutation,
    ("delete", "project_master"): apply_project_master_mutation,
    ("delete", "vendor_master"): apply_vendor_master_mutation,
    ("restore", "project_master"): apply_project_master_mutation,
    ("restore", "vendor_master"): apply_vendor_master_mutation,
    ("upsert", "project_cost_override"): apply_project_cost_override_mutation,
    ("upsert", "cost_code_override"): apply_cost_code_override_mutation,
    ("upsert", "custom_column"): apply_custom_column_mutation,
    ("upsert", "custom_cell_value"): apply_custom_cell_mutation,
    ("upsert", "user_column_pref"): apply_user_column_pref_mutation,
    ("delete", "user_column_pref"): apply_user_column_pref_mutation,
    ("restore", "user_column_pref"): apply_user_column_pref_mutation,
    ("upsert", "cell_state"): apply_cell_state_mutation,
    ("delete", "cell_state"): apply_cell_state_mutation,
    ("restore", "cell_state"): apply_cell_state_mutation,
    ("upsert", "vendor_resolution_override"): apply_vendor_resolution_override_mutation,
    (
        "upsert",
        "contract_vendor_resolution_override",
    ): apply_contract_vendor_resolution_override_mutation,
    ("upsert", "flow_amount_override"): apply_flow_amount_override_mutation,
    ("delete", "cost_report_snapshot"): apply_cost_report_snapshot_mutation,
    ("restore", "cost_report_snapshot"): apply_cost_report_snapshot_mutation,
    ("upsert", "contract_row_override"): apply_contract_row_override_mutation,
    ("upsert", "off_process_cost"): apply_off_process_cost_mutation,
    ("delete", "off_process_cost"): apply_off_process_cost_mutation,
    ("restore", "off_process_cost"): apply_off_process_cost_mutation,
    ("upsert", "off_process_payment"): apply_off_process_payment_mutation,
    ("delete", "off_process_payment"): apply_off_process_payment_mutation,
    ("restore", "off_process_payment"): apply_off_process_payment_mutation,
    ("insert", "split_row"): apply_split_row_mutation,
    ("update", "split_row"): apply_split_row_mutation,
    ("delete", "split_row"): apply_split_row_mutation,
    ("restore", "split_row"): apply_split_row_mutation,
    ("upsert", "contract_ledger"): apply_contract_ledger_mutation,
    ("delete", "contract_ledger"): apply_contract_ledger_mutation,
    ("restore", "contract_ledger"): apply_contract_ledger_mutation,
    ("upsert", "contract_ledger_line"): apply_contract_ledger_line_mutation,
    ("delete", "contract_ledger_line"): apply_contract_ledger_line_mutation,
    ("restore", "contract_ledger_line"): apply_contract_ledger_line_mutation,
    ("upsert", "cost_code_dict"): apply_cost_code_dict_mutation,
    ("delete", "cost_code_dict"): apply_cost_code_dict_mutation,
    ("restore", "cost_code_dict"): apply_cost_code_dict_mutation,
    ("upsert", "knowledge_base_entry"): apply_knowledge_base_mutation,
    ("delete", "knowledge_base_entry"): apply_knowledge_base_mutation,
    ("restore", "knowledge_base_entry"): apply_knowledge_base_mutation,
    ("upsert", "reconciliation_result"): apply_reconciliation_result_mutation,
    ("delete", "reconciliation_result"): apply_reconciliation_result_mutation,
    ("restore", "reconciliation_result"): apply_reconciliation_result_mutation,
    ("upsert", "ai_cost_analysis"): apply_ai_cost_analysis_mutation,
    ("delete", "ai_cost_analysis"): apply_ai_cost_analysis_mutation,
    ("restore", "ai_cost_analysis"): apply_ai_cost_analysis_mutation,
    ("upsert", "source_version_record"): apply_source_version_record_mutation,
    ("delete", "source_version_record"): apply_source_version_record_mutation,
    ("restore", "source_version_record"): apply_source_version_record_mutation,
    ("upsert", "project_budget_version"): apply_budget_mutation,
    ("set_current", "project_budget_version"): apply_budget_mutation,
    ("soft_delete", "project_budget_version"): apply_budget_mutation,
    ("restore", "project_budget_version"): apply_budget_mutation,
    ("update_current", "project_budget_version"): apply_budget_mutation,
    ("hard_delete", "project_budget_version"): apply_budget_mutation,
    ("rename", "project_budget_version"): apply_budget_mutation,
}


def _canonical_mapping_token(body: MutationDryRunRequest) -> str:
    token = str(body.entity_id or "").strip()
    if not token or ":" in token:
        raise MutationRejected(400, "invalid_entity_id", "entity_id must be one project token")
    if "source_project_token" in body.payload and str(
        body.payload.get("source_project_token") or ""
    ).strip() != token:
        raise MutationRejected(400, "entity_id_mismatch", "payload token does not match entity_id")
    return token


def _cell_state_identity(body: MutationDryRunRequest) -> tuple[int, str]:
    record_id = _required_int(body.payload.get("record_id"), field="record_id")
    column = str(body.payload.get("column") or body.field_key or "").strip()
    if not column:
        raise MutationRejected(400, "column_required", "column is required")
    expected_id = f"{record_id}:{column}"
    if str(body.entity_id or "").strip() != expected_id:
        raise MutationRejected(
            400,
            "invalid_entity_id",
            "cell_state entity_id must be '<record_id>:<column>'",
        )
    return record_id, column


def source_project_tokens(source: dict[str, Any]) -> set[str]:
    raw = source.get("raw_json")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except json.JSONDecodeError:
            raw = {}
    raw = raw if isinstance(raw, dict) else {}
    values = [
        source.get("desc_project"),
        source.get("desc_project_addr"),
        source.get("sw_project_addr"),
        raw.get("source_project_token"),
        raw.get("source_project_text"),
    ]
    return {
        str(token or "").strip()
        for value in values
        for token in split_multi_token(str(value or ""))
        if str(token or "").strip()
    }


async def _reject_duplicate_master_value(
    cur: Any,
    *,
    table: str,
    id_column: str,
    entity_id: str,
    value_column: str,
    value: str,
    code: str,
) -> None:
    if not value:
        return
    if value_column in {"project_name", "vendor_name"}:
        normalized = " ".join(str(value or "").casefold().split())
        await cur.execute(
            f"select 1 from {table} where org_id=%s and {id_column}<>%s "
            f"and lower(regexp_replace(trim({value_column}), '\\s+', ' ', 'g'))=%s "
            "and coalesce(is_deleted,0)=0",
            (ORG_ID, entity_id, normalized),
        )
    else:
        await cur.execute(
            f"select 1 from {table} where org_id=%s and {id_column}<>%s and {value_column}=%s and coalesce(is_deleted,0)=0",
            (ORG_ID, entity_id, value),
        )
    if await cur.fetchone() is not None:
        raise MutationRejected(409, code, f"{value_column} already exists")


def _is_sub_row(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "子行"}


def _normalize_area_type(value: Any) -> str:
    text = str(value or "").strip()
    if text in {"生活面积", "living", "living_area"}:
        return "living_area"
    if text in {"建筑面积", "总建筑面积", "building", "building_area", ""}:
        return "building_area"
    return text
