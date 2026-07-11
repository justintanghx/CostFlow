"""Typed PostgreSQL business mutations for cloud-authoritative writes."""

from __future__ import annotations

import json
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


async def read_authoritative_mutation(cur, body: MutationDryRunRequest) -> dict[str, Any]:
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
        project_id = _canonical_project_id(body)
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
    if body.entity_type == "project_mapping":
        token = _canonical_mapping_token(body)
        await cur.execute(
            "select * from cloud_project_mapping where org_id=%s and source_project_token=%s",
            (ORG_ID, token),
        )
        mapping = dict(await cur.fetchone() or {})
        await cur.execute(
            "select source_key,record_key,desc_project,desc_project_addr,sw_project_addr,raw_json from source_transactions order by source_key,record_key"
        )
        affected = [
            {"source_key": _stringify(row.get("source_key")), "record_key": _stringify(row.get("record_key"))}
            for row in (dict(item) for item in await cur.fetchall())
            if token in _source_project_tokens(row)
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
    if view_key not in {"project_info", "cost_summary"} or not column_key.startswith("custom_"):
        raise MutationRejected(400, "unsupported_field", "invalid custom cell payload")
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


def _json_payload(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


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
        raise MutationRejected(400, "invalid_integer", "budget integer field is invalid") from exc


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
    ("upsert", "project_cost_override"): apply_project_cost_override_mutation,
    ("upsert", "custom_column"): apply_custom_column_mutation,
    ("upsert", "custom_cell_value"): apply_custom_cell_mutation,
    ("upsert", "project_budget_version"): apply_budget_mutation,
    ("set_current", "project_budget_version"): apply_budget_mutation,
    ("soft_delete", "project_budget_version"): apply_budget_mutation,
    ("restore", "project_budget_version"): apply_budget_mutation,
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


def _source_project_tokens(source: dict[str, Any]) -> set[str]:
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
