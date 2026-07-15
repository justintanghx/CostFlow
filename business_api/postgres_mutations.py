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

from .models import MutationDryRunRequest, UserContext
from .repository import MutationRejected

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
            where org_id=%s and record_id=%s and column=%s""",
            (ORG_ID, record_id, column),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "cost_report_snapshot":
        await cur.execute(
            "select * from cloud_cost_snapshots where org_id=%s and id=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        return dict(await cur.fetchone() or {})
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
        await cur.execute(
            "select * from split_rows where org_id=%s and row_id=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "contract_ledger":
        await cur.execute(
            "select * from cloud_contract_ledger where org_id=%s and id=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "contract_ledger_line":
        await cur.execute(
            "select * from cloud_contract_ledger_lines where org_id=%s and id=%s",
            (ORG_ID, str(body.entity_id or "").strip()),
        )
        return dict(await cur.fetchone() or {})
    if body.entity_type == "worker_master":
        await cur.execute(
            "select * from cloud_worker_master where org_id=%s and id=%s",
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
    existing_project_id = str(existing.get("project_id") or "").strip()
    if user.role not in {"super_admin", "admin"}:
        if not existing_project_id or existing_project_id not in set(user.project_ids):
            raise MutationRejected(403, "project_access_denied", "user cannot edit this mapping")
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
    if user.role not in {"super_admin", "admin"} and project_id not in set(user.project_ids):
        raise MutationRejected(
            403, "project_access_denied", "user cannot edit the requested project"
        )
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
    await cur.execute(
        f"insert into cloud_project_profile(org_id, project_id, {field_key}, created_at, updated_at, revision, is_deleted, deleted_at) values (%s, %s, %s, now(), now(), 1, 0, null) on conflict(org_id, project_id) do update set {field_key}=excluded.{field_key}, updated_at=excluded.updated_at, revision=cloud_project_profile.revision+1, is_deleted=0, deleted_at=null",
        (ORG_ID, project_id, value),
    )


async def apply_project_master_mutation(
    cur, body: MutationDryRunRequest, user: UserContext
) -> None:
    project_id = str(body.entity_id or "").strip()
    if not project_id:
        raise MutationRejected(400, "entity_id_required", "project_id is required")
    if user.role not in {"super_admin", "admin"} and project_id not in set(user.project_ids):
        raise MutationRejected(
            403, "project_access_denied", "user cannot edit the requested project"
        )
    field = str(body.payload.get("field_key") or "").strip()
    value = str(body.payload.get("new_value") or "").strip()
    await cur.execute(
        "select * from cloud_project_master where org_id=%s and project_id=%s for update",
        (ORG_ID, project_id),
    )
    existing = await cur.fetchone()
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
        number = str(existing.get("project_number") or project_id).strip()
        raw.update(
            project_id=project_id,
            project_number=number,
            project_name=str(existing.get("project_name") or ""),
            parent_id=(_derive_parent_id(number) or "__child__") if _is_sub_row(value) else "",
        )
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
    if user.role not in {"super_admin", "admin"}:
        raise MutationRejected(403, "vendor_access_denied", "user cannot edit supplier master data")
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
    await cur.execute(
        f"""update cloud_vendor_master set {column} = %s, updated_at = now(),
            revision = revision + 1, is_deleted = 0, deleted_at = null
            where org_id = %s and vendor_id = %s and coalesce(is_deleted, 0) = 0""",
        (value, ORG_ID, vendor_id),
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
        "select * from cloud_project_master where org_id = %s and project_id = %s and coalesce(is_deleted,0)=0",
        (ORG_ID, project_id),
    )
    return dict(await cur.fetchone() or {})


async def _read_vendor_master(cur, vendor_id: str) -> dict[str, Any]:
    await cur.execute(
        "select * from cloud_vendor_master where org_id = %s and vendor_id = %s and coalesce(is_deleted,0)=0",
        (ORG_ID, vendor_id),
    )
    return dict(await cur.fetchone() or {})


async def apply_project_cost_override_mutation(
    cur, body: MutationDryRunRequest, user: UserContext
) -> None:
    project_id, field_key = _canonical_entity_parts(body, "project_id", "field_key")
    if field_key not in {"override_pending_cost", "override_pending_cost_note"}:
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
    if user.role not in {"super_admin", "admin"}:
        raise MutationRejected(
            403, "custom_column_access_denied", "user cannot manage custom column definitions"
        )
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


async def apply_custom_cell_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    view_key, row_key, column_key = _canonical_entity_parts(
        body, "view_key", "row_key", "column_key"
    )
    project_id = str(body.payload.get("project_id") or row_key).strip()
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
        _require_global_editor(user)
        expected_prefix = "code-" if column_key == "mx_benchmark" else "contract-"
        if not row_key.startswith(expected_prefix) or not row_key.removeprefix(expected_prefix):
            raise MutationRejected(400, "invalid_entity_id", "metrics override row key is invalid")
        project_id = ""
    else:
        await _require_project(cur, project_id, user)
        await cur.execute(
            "select 1 from cloud_custom_columns where org_id=%s and view_key=%s and column_key=%s and coalesce(is_deleted,0)=0",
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
    await cur.execute(
        """insert into cloud_custom_cell_values(
            org_id, view_key, row_key, column_key, value, created_at, updated_at,
            revision, is_deleted, deleted_at, raw_json
        ) values (%s,%s,%s,%s,%s,now(),now(),1,0,null,%s)
        on conflict(org_id,view_key,row_key,column_key) do update set
            value=excluded.value,
            revision=cloud_custom_cell_values.revision+1,
            updated_at=now(),
            is_deleted=0,
            deleted_at=null,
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
) -> None:
    record_id, column = _cell_state_identity(body)
    if column != "include_in_dynamic":
        raise MutationRejected(
            400,
            "unsupported_field",
            "only the retained include_in_dynamic cell override uses cell_state",
        )
    await cur.execute(
        """select leaf.recognized_project_id as project_id
        from business_flow_projection_leaf_rows leaf
        join source_transactions source
          on source.source_key=leaf.source_key and source.record_key=leaf.record_key
        where leaf.org_id=%s and leaf.record_id=%s and leaf.is_leaf=true
          and coalesce(source.is_deleted,0)=0
        order by leaf.updated_at desc limit 1""",
        (ORG_ID, record_id),
    )
    source_row = await cur.fetchone()
    project_id = str((source_row or {}).get("project_id") or "").strip()
    if not project_id:
        raise MutationRejected(404, "entity_not_found", "flow record is unavailable")
    requested_project = str(body.payload.get("project_id") or project_id).strip()
    if requested_project != project_id:
        raise MutationRejected(400, "project_scope_mismatch", "record project does not match payload")
    await _require_project(cur, project_id, user)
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
                server_updated_at=extract(epoch from now()),revision=revision+1,
                is_deleted=%s,deleted_at=case when %s then now() else null end,
                sync_dirty=0
            where org_id=%s and record_id=%s and "column"=%s""",
            (1 if deleted else 0, deleted, ORG_ID, record_id, column),
        )
        return
    value = _stringify(body.payload.get("new_value"))
    if value not in {"是", "否", "yes", "no", "true", "false", "1", "0"}:
        raise MutationRejected(400, "invalid_value", "include_in_dynamic must be a boolean choice")
    raw = {
        "record_id": record_id,
        "column": column,
        "value": value,
        "project_id": project_id,
        "actor_id": user.user_id,
    }
    content_hash = hashlib.sha256(
        json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    await cur.execute(
        """insert into cell_state(
            org_id,record_id,"column",value,source,updated_at,is_user_modified,
            sync_dirty,server_updated_at,revision,is_deleted,deleted_at,raw_json,content_hash
        ) values(%s,%s,%s,%s,'user',extract(epoch from now()),1,0,
                 extract(epoch from now()),1,0,null,%s,%s)
        on conflict(record_id,"column") do update set
            org_id=excluded.org_id,value=excluded.value,source='user',
            updated_at=excluded.updated_at,is_user_modified=1,sync_dirty=0,
            server_updated_at=excluded.server_updated_at,revision=cell_state.revision+1,
            is_deleted=0,deleted_at=null,raw_json=excluded.raw_json,
            content_hash=excluded.content_hash""",
        (ORG_ID, record_id, column, value, _json_payload(raw), content_hash),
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
) -> None:
    row_id = str(body.entity_id or "").strip()
    if not row_id or str(body.payload.get("row_id") or row_id).strip() != row_id:
        raise MutationRejected(400, "invalid_entity_id", "row_id must match entity_id")
    project_id = str(body.payload.get("project_id") or "").strip()
    await _require_project(cur, project_id, user)
    raw_contract_ids = body.payload.get("contract_ids")
    if raw_contract_ids is None and _descriptor_field_key(body) == "contract_ids":
        raw_contract_ids = body.payload.get("new_value")
    if not isinstance(raw_contract_ids, list):
        raise MutationRejected(400, "contract_ids_required", "contract_ids must be a list")
    contract_ids = list(
        dict.fromkeys(str(item or "").strip() for item in raw_contract_ids if str(item or "").strip())
    )
    if contract_ids:
        await cur.execute(
            """select id from cloud_contract_ledger
            where org_id=%s and id=any(%s::text[]) and project_id=%s
              and coalesce(is_deleted,0)=0""",
            (ORG_ID, contract_ids, project_id),
        )
        existing = {str(row.get("id") or "") for row in await cur.fetchall()}
        if existing != set(contract_ids):
            raise MutationRejected(
                400,
                "invalid_contract_scope",
                "all contract_ids must be active contracts in the requested project",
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
        "select project_id from cloud_off_process_cost where org_id=%s and id=%s for update",
        (ORG_ID, row_id),
    )
    existing = await cur.fetchone()
    project_id = str(
        body.payload.get("project_id")
        or ((existing or {}).get("project_id") if existing is not None else "")
        or ""
    ).strip()
    await _require_project(cur, project_id, user)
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
        elif field_key != "amount":
            value = _stringify(value)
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
            _json_payload(payload),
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


async def apply_split_row_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    row_id = str(body.entity_id or "").strip()
    if not row_id or str(body.payload.get("row_id") or row_id).strip() != row_id:
        raise MutationRejected(400, "invalid_entity_id", "split row_id is not canonical")
    await cur.execute(
        "select * from split_rows where org_id=%s and row_id=%s for update",
        (ORG_ID, row_id),
    )
    existing = dict(await cur.fetchone() or {})
    project_id = str(
        body.payload.get("recognized_project_id")
        or existing.get("recognized_project_id")
        or ""
    ).strip()
    if project_id:
        await _require_project(cur, project_id, user)
    elif user.role not in {"super_admin", "admin"}:
        raise MutationRejected(
            403,
            "project_access_denied",
            "split row must resolve to an authorized project",
        )
    if body.operation == "delete":
        if not existing or bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "split row no longer exists")
        await cur.execute(
            """with recursive descendants(row_id) as (
                select row_id from split_rows where org_id=%s and row_id=%s
                union all
                select child.row_id from split_rows child
                join descendants parent on child.parent_row_id=parent.row_id
                where child.org_id=%s
            )
            update split_rows set is_deleted=1,updated_at=extract(epoch from now()),
                revision=revision+1
            where org_id=%s and row_id in (select row_id from descendants)""",
            (ORG_ID, row_id, ORG_ID, ORG_ID),
        )
        return
    if body.operation == "insert" and existing and not bool(existing.get("is_deleted", 0)):
        raise MutationRejected(409, "entity_exists", "split row already exists")
    if body.operation == "update" and (not existing or bool(existing.get("is_deleted", 0))):
        raise MutationRejected(404, "entity_not_found", "split row no longer exists")
    if body.operation == "restore" and (not existing or not bool(existing.get("is_deleted", 0))):
        raise MutationRejected(404, "entity_not_found", "deleted split row no longer exists")
    if body.operation == "restore":
        await cur.execute(
            """update split_rows set is_deleted=0,deleted_at=null,
            updated_at=extract(epoch from now()),revision=revision+1
            where org_id=%s and row_id=%s""",
            (ORG_ID, row_id),
        )
        return
    field_key = _descriptor_field_key(body)
    if field_key and "new_value" in body.payload:
        if not existing or bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "split row no longer exists")
        field_columns = {
            "project_name": "project_name",
            "cost_code": "cost_code",
            "split_amount": "split_amount",
            "split_basis": "split_basis",
        }
        column = field_columns.get(field_key)
        if column is None:
            raise MutationRejected(400, "unsupported_field", "split field is not editable")
        value = body.payload.get("new_value")
        if field_key != "split_amount":
            value = _stringify(value)
        await cur.execute(
            f"""update split_rows set {column}=%s,is_user_modified=1,
            updated_at=extract(epoch from now()),revision=revision+1
            where org_id=%s and row_id=%s""",
            (value, ORG_ID, row_id),
        )
        return
    required = ("record_id", "level", "sort_order")
    if any(key not in body.payload for key in required):
        raise MutationRejected(400, "split_payload_required", "split row payload is incomplete")
    await cur.execute(
        """insert into split_rows(
            row_id,record_id,parent_row_id,level,sort_order,project_name,cost_code,
            split_amount,split_basis,warning_flags,is_user_modified,updated_at,
            recognized_project_id,recognized_project_state,recognized_project_name,
            recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc,
            org_id,revision,is_deleted
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,extract(epoch from now()),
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
            str(body.payload.get("parent_row_id") or "") or None,
            int(body.payload["level"]),
            int(body.payload["sort_order"]),
            _stringify(body.payload.get("project_name")),
            _stringify(body.payload.get("cost_code")),
            body.payload.get("split_amount"),
            _stringify(body.payload.get("split_basis")),
            _json_payload_value(body.payload.get("warning_flags"), default=[]),
            int(bool(body.payload.get("is_user_modified", True))),
            project_id,
            _stringify(body.payload.get("recognized_project_state")),
            _stringify(body.payload.get("recognized_project_name")),
            _stringify(body.payload.get("recognized_cost_code")),
            _stringify(body.payload.get("recognized_cost_code_state")),
            _stringify(body.payload.get("recognized_cost_code_desc")),
            ORG_ID,
        ),
    )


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
            where org_id=%s and contract_id=%s""",
            (ORG_ID, contract_id),
        )
        return
    field_key = _descriptor_field_key(body)
    if existing and field_key:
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
            value = str(value or "").strip()
            await _require_project(cur, value, user)
        await cur.execute(
            f"""update cloud_contract_ledger set {column}=%s,updated_at=now(),
            revision=revision+1 where org_id=%s and id=%s""",
            (value, ORG_ID, contract_id),
        )
        return
    contract_name = str(body.payload.get("contract_name") or "").strip()
    if not contract_name:
        raise MutationRejected(400, "contract_name_required", "contract name is required")
    raw = body.payload.get("raw_json")
    raw_json = _json_payload_value(raw, default={}) if not isinstance(raw, str) else raw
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
            _stringify(body.payload.get("vendor_id")),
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
    if not is_field_update and project_id != str(contract.get("project_id") or "").strip():
        raise MutationRejected(400, "project_mismatch", "contract line project differs from parent")
    await _require_project(cur, project_id, user)
    if body.operation in {"delete", "restore"}:
        target_deleted = body.operation == "delete"
        if not existing or bool(existing.get("is_deleted", 0)) == target_deleted:
            raise MutationRejected(404, "entity_not_found", "contract line is not in the required state")
        deleted_sql = "is_deleted=1,deleted_at=now()" if target_deleted else "is_deleted=0,deleted_at=null"
        await cur.execute(
            f"""update cloud_contract_ledger_lines set {deleted_sql},updated_at=now(),revision=revision+1
            where org_id=%s and id=%s""",
            (ORG_ID, line_id),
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
            value = str(value or "").strip()
            await _require_project(cur, value, user)
        elif field_key == "scope_cost_code":
            value = _stringify(value)
        await cur.execute(
            f"""update cloud_contract_ledger_lines set {column}=%s,updated_at=now(),
            revision=revision+1 where org_id=%s and id=%s""",
            (value, ORG_ID, line_id),
        )
        return
    raw = body.payload.get("raw_json")
    raw_json = _json_payload_value(raw, default={}) if not isinstance(raw, str) else raw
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
            _stringify(body.payload.get("scope_cost_code")),
            body.payload.get("split_amount"),
            project_id,
            raw_json,
        ),
    )


async def apply_worker_master_mutation(
    cur: Any, body: MutationDryRunRequest, user: UserContext
) -> None:
    if user.role not in {"super_admin", "admin"}:
        raise MutationRejected(403, "worker_access_denied", "user cannot edit worker master data")
    worker_id = str(body.entity_id or "").strip()
    if not worker_id or str(body.payload.get("id") or worker_id).strip() != worker_id:
        raise MutationRejected(400, "invalid_entity_id", "worker id is not canonical")
    await cur.execute(
        "select * from cloud_worker_master where org_id=%s and id=%s for update",
        (ORG_ID, worker_id),
    )
    existing = dict(await cur.fetchone() or {})
    if body.operation in {"delete", "restore"}:
        target_deleted = body.operation == "delete"
        if not existing or bool(existing.get("is_deleted", 0)) == target_deleted:
            raise MutationRejected(404, "entity_not_found", "worker row is not in the required state")
        deleted_sql = "is_deleted=1,deleted_at=now()" if target_deleted else "is_deleted=0,deleted_at=null"
        await cur.execute(
            f"""update cloud_worker_master set {deleted_sql},updated_at=now(),revision=revision+1
            where org_id=%s and id=%s""",
            (ORG_ID, worker_id),
        )
        return
    field_key = _descriptor_field_key(body)
    if field_key and "new_value" in body.payload:
        if not existing or bool(existing.get("is_deleted", 0)):
            raise MutationRejected(404, "entity_not_found", "worker row no longer exists")
        field_columns = {
            "worker_name": "worker_name",
            "labor_trade": "labor_trade",
            "day_rate": "day_rate",
            "hour_rate": "hour_rate",
            "scope_cost_code": "scope_cost_code",
        }
        if field_key == "recognized_name":
            await cur.execute(
                """update cloud_worker_master set
                raw_json=jsonb_set(
                    coalesce(nullif(raw_json,''),'{}')::jsonb,
                    '{recognized_name}',%s::jsonb,true
                )::text,
                updated_at=now(),revision=revision+1 where org_id=%s and id=%s""",
                (_json_payload_value(body.payload.get("new_value"), default=""), ORG_ID, worker_id),
            )
            return
        column = field_columns.get(field_key)
        if column is None:
            raise MutationRejected(400, "unsupported_field", "worker field is not editable")
        value = body.payload.get("new_value")
        if field_key not in {"day_rate", "hour_rate"}:
            value = _stringify(value)
        await cur.execute(
            f"""update cloud_worker_master set {column}=%s,updated_at=now(),
            revision=revision+1 where org_id=%s and id=%s""",
            (value, ORG_ID, worker_id),
        )
        return
    worker_name = str(body.payload.get("worker_name") or "").strip()
    if not worker_name:
        raise MutationRejected(400, "worker_name_required", "worker name is required")
    recognized_name = body.payload.get("recognized_name")
    raw_json = _json_payload({"recognized_name": _stringify(recognized_name)}) if recognized_name is not None else _json_payload({})
    await cur.execute(
        """insert into cloud_worker_master(
            id,org_id,worker_name,labor_trade,day_rate,hour_rate,scope_cost_code,raw_json,
            created_at,updated_at,revision,is_deleted,deleted_at
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,now(),now(),1,0,null)
        on conflict(id) do update set worker_name=excluded.worker_name,
            labor_trade=excluded.labor_trade,day_rate=excluded.day_rate,
            hour_rate=excluded.hour_rate,scope_cost_code=excluded.scope_cost_code,
            raw_json=case when %s then cloud_worker_master.raw_json else excluded.raw_json end,
            updated_at=now(),revision=cloud_worker_master.revision+1,is_deleted=0,deleted_at=null""",
        (
            worker_id,
            ORG_ID,
            worker_name,
            _stringify(body.payload.get("labor_trade")),
            body.payload.get("day_rate"),
            body.payload.get("hour_rate"),
            _stringify(body.payload.get("scope_cost_code")),
            raw_json,
            recognized_name is None,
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


async def _require_project(cur, project_id: str, user: UserContext) -> None:
    if not project_id:
        raise MutationRejected(400, "project_id_required", "project_id is required")
    if user.role not in {"super_admin", "admin"} and project_id not in set(user.project_ids):
        raise MutationRejected(
            403, "project_access_denied", "user cannot edit the requested project"
        )
    await cur.execute(
        "select 1 from cloud_project_master where org_id=%s and project_id=%s and coalesce(is_deleted,0)=0 for update",
        (ORG_ID, project_id),
    )
    if await cur.fetchone() is None:
        raise MutationRejected(404, "entity_not_found", "project row no longer exists")


def _canonical_entity_parts(
    body: MutationDryRunRequest, *payload_keys: str
) -> tuple[str, ...]:
    entity_id = str(body.entity_id or "").strip()
    parts = tuple(part.strip() for part in entity_id.split(":"))
    if len(parts) != len(payload_keys) or any(not part for part in parts):
        raise MutationRejected(400, "invalid_entity_id", "entity_id is not canonical")
    for payload_key, canonical_value in zip(payload_keys, parts, strict=True):
        if payload_key not in body.payload:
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
    if user.role not in {"super_admin", "admin", "editor"}:
        raise MutationRejected(403, "write_access_denied", "user cannot edit shared business data")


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


MUTATION_HANDLERS: dict[tuple[str, str], MutationHandler] = {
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
    ("upsert", "custom_column"): apply_custom_column_mutation,
    ("upsert", "custom_cell_value"): apply_custom_cell_mutation,
    ("upsert", "user_column_pref"): apply_user_column_pref_mutation,
    ("delete", "user_column_pref"): apply_user_column_pref_mutation,
    ("restore", "user_column_pref"): apply_user_column_pref_mutation,
    ("upsert", "cell_state"): apply_cell_state_mutation,
    ("delete", "cell_state"): apply_cell_state_mutation,
    ("restore", "cell_state"): apply_cell_state_mutation,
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
    ("upsert", "worker_master"): apply_worker_master_mutation,
    ("delete", "worker_master"): apply_worker_master_mutation,
    ("restore", "worker_master"): apply_worker_master_mutation,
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
    await cur.execute(
        f"select 1 from {table} where org_id=%s and {id_column}<>%s and {value_column}=%s and coalesce(is_deleted,0)=0",
        (ORG_ID, entity_id, value),
    )
    if await cur.fetchone() is not None:
        raise MutationRejected(409, code, f"{value_column} already exists")


def _derive_parent_id(project_number: str) -> str:
    import re

    matched = re.match(r"^([A-Za-z0-9]+)-(\d+)$", str(project_number or "").strip())
    if matched and int(matched.group(2)) != 0:
        return f"{matched.group(1)}-00"
    return ""


def _is_sub_row(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "子行"}


def _normalize_area_type(value: Any) -> str:
    text = str(value or "").strip()
    if text in {"生活面积", "living", "living_area"}:
        return "living_area"
    if text in {"建筑面积", "总建筑面积", "building", "building_area", ""}:
        return "building_area"
    return text
