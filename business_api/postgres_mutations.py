"""Typed PostgreSQL business mutations for cloud-authoritative writes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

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
        project_id = str(body.payload.get("project_id") or body.entity_id or "")
        version_id = str(
            body.payload.get("version_id")
            or (body.payload.get("version") or {}).get("version_id")
            or ""
        )
        await cur.execute(
            "select * from cloud_project_budget_versions where org_id=%s and project_id=%s and (%s='' or version_id=%s) order by updated_at desc limit 1",
            (ORG_ID, project_id, version_id, version_id),
        )
        return dict(await cur.fetchone() or {})
    return {}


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
    mapping = {
        "project_info_project_name": "project_name",
        "project_info_project_id": "project_number",
    }
    column = mapping.get(field)
    if column is None:
        raise MutationRejected(400, "unsupported_field", "unsupported project master field")
    if field == "project_info_project_name" and not value:
        raise MutationRejected(400, "project_name_required", "project name is required")
    await cur.execute(
        f"""update cloud_project_master set {column} = %s, updated_at = now(),
            revision = revision + 1, is_deleted = 0, deleted_at = null
            where org_id = %s and project_id = %s and coalesce(is_deleted, 0) = 0""",
        (value, ORG_ID, project_id),
    )
    if cur.rowcount != 1:
        raise MutationRejected(404, "entity_not_found", "project master row no longer exists")


async def apply_vendor_master_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    if user.role not in {"super_admin", "admin"}:
        raise MutationRejected(403, "vendor_access_denied", "user cannot edit supplier master data")
    vendor_id = str(body.entity_id or "").strip()
    if not vendor_id:
        raise MutationRejected(400, "entity_id_required", "vendor_id is required")
    field = str(body.payload.get("field_key") or "").strip()
    value = str(body.payload.get("new_value") or "").strip()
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
    project_id = (
        str(body.payload.get("project_id") or body.entity_id or "").split(":", 1)[0].strip()
    )
    field_key = str(
        body.payload.get("field_key") or str(body.entity_id or "").rpartition(":")[2]
    ).strip()
    if field_key not in {"override_pending_cost", "override_pending_cost_note"}:
        raise MutationRejected(400, "unsupported_field", "unsupported project cost override field")
    await _require_project(cur, project_id, user)
    await cur.execute(
        """insert into cloud_project_cost_overrides(org_id, project_id, field_key, override_value, default_value_at_edit, reason, raw_json, revision, is_deleted, created_at, updated_at)
        values (%s,%s,%s,%s,%s,%s,%s,1,0,now(),now())
        on conflict(org_id,project_id,field_key) do update set override_value=excluded.override_value, default_value_at_edit=excluded.default_value_at_edit, reason=excluded.reason, raw_json=excluded.raw_json, revision=cloud_project_cost_overrides.revision+1, updated_at=now(), is_deleted=0""",
        (
            ORG_ID,
            project_id,
            field_key,
            str(body.payload.get("new_value") or ""),
            str(body.payload.get("default_value_at_edit") or ""),
            str(body.payload.get("reason") or ""),
            body.payload,
        ),
    )


async def apply_custom_column_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    if user.role not in {"super_admin", "admin"}:
        raise MutationRejected(
            403, "custom_column_access_denied", "user cannot manage custom column definitions"
        )
    view_key = str(
        body.payload.get("view_key") or str(body.entity_id or "").partition(":")[0]
    ).strip()
    column_key = str(
        body.payload.get("column_key") or str(body.entity_id or "").partition(":")[2]
    ).strip()
    if view_key not in {"project_info", "cost_summary"} or not column_key.startswith("custom_"):
        raise MutationRejected(400, "unsupported_field", "invalid custom column payload")
    await cur.execute(
        """insert into cloud_custom_columns(org_id,view_key,column_key,label,value_type,order_index,created_by,revision,is_deleted,created_at,updated_at)
        values (%s,%s,%s,%s,%s,%s,%s,1,%s,now(),now())
        on conflict(org_id,view_key,column_key) do update set label=excluded.label,value_type=excluded.value_type,order_index=excluded.order_index,is_deleted=excluded.is_deleted,revision=cloud_custom_columns.revision+1,updated_at=now()""",
        (
            ORG_ID,
            view_key,
            column_key,
            str(body.payload.get("label") or ""),
            str(body.payload.get("value_type") or "text"),
            int(body.payload.get("order_index") or 0),
            str(body.payload.get("created_by") or user.user_id),
            bool(body.payload.get("is_deleted")),
        ),
    )


async def apply_custom_cell_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    parts = str(body.entity_id or "").split(":", 2)
    view_key = str(body.payload.get("view_key") or (parts[0] if len(parts) == 3 else "")).strip()
    row_key = str(body.payload.get("row_key") or (parts[1] if len(parts) == 3 else "")).strip()
    column_key = str(
        body.payload.get("column_key") or (parts[2] if len(parts) == 3 else "")
    ).strip()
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
    await cur.execute(
        """insert into cloud_custom_cell_values(org_id,view_key,row_key,column_key,value,project_id,revision,is_deleted,created_at,updated_at)
        values (%s,%s,%s,%s,%s,%s,1,0,now(),now()) on conflict(org_id,view_key,row_key,column_key) do update set value=excluded.value,project_id=excluded.project_id,revision=cloud_custom_cell_values.revision+1,updated_at=now(),is_deleted=0""",
        (
            ORG_ID,
            view_key,
            row_key,
            column_key,
            str(body.payload.get("new_value") or ""),
            project_id,
        ),
    )


async def apply_budget_mutation(cur, body: MutationDryRunRequest, user: UserContext) -> None:
    project_id = str(body.payload.get("project_id") or body.entity_id or "").strip()
    await _require_project(cur, project_id, user)
    operation = body.operation
    if operation == "set_current":
        version_id = str(body.payload.get("version_id") or "").strip()
        await cur.execute(
            "update cloud_project_budget_versions set is_current=0,revision=revision+1,updated_at=now() where org_id=%s and project_id=%s",
            (ORG_ID, project_id),
        )
        await cur.execute(
            "update cloud_project_budget_versions set is_current=1,revision=revision+1,updated_at=now() where org_id=%s and project_id=%s and version_id=%s and coalesce(is_deleted,0)=0",
            (ORG_ID, project_id, version_id),
        )
        if cur.rowcount != 1:
            raise MutationRejected(404, "entity_not_found", "budget version row no longer exists")
        return
    if operation in {"soft_delete", "restore"}:
        await cur.execute(
            "update cloud_project_budget_versions set is_deleted=%s,revision=revision+1,updated_at=now() where org_id=%s and project_id=%s",
            (operation == "soft_delete", ORG_ID, project_id),
        )
        return
    version = body.payload.get("version")
    if not isinstance(version, dict) or not str(version.get("version_id") or "").strip():
        raise MutationRejected(400, "version_payload_required", "version payload is required")
    await cur.execute(
        """insert into cloud_project_budget_versions(org_id,project_id,version_id,is_current,raw_json,revision,is_deleted,created_at,updated_at)
        values (%s,%s,%s,%s,%s,1,0,now(),now()) on conflict(org_id,project_id,version_id) do update set raw_json=excluded.raw_json,is_current=excluded.is_current,revision=cloud_project_budget_versions.revision+1,updated_at=now(),is_deleted=0""",
        (ORG_ID, project_id, str(version["version_id"]), bool(version.get("is_current")), version),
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


MUTATION_HANDLERS: dict[tuple[str, str], MutationHandler] = {
    ("upsert", "project_profile"): apply_project_profile_mutation,
    ("upsert", "project_master"): apply_project_master_mutation,
    ("upsert", "vendor_master"): apply_vendor_master_mutation,
    ("upsert", "project_cost_override"): apply_project_cost_override_mutation,
    ("upsert", "custom_column"): apply_custom_column_mutation,
    ("upsert", "custom_cell_value"): apply_custom_cell_mutation,
    ("upsert", "project_budget_version"): apply_budget_mutation,
    ("set_current", "project_budget_version"): apply_budget_mutation,
    ("soft_delete", "project_budget_version"): apply_budget_mutation,
    ("restore", "project_budget_version"): apply_budget_mutation,
}


def _normalize_area_type(value: Any) -> str:
    text = str(value or "").strip()
    if text in {"生活面积", "living", "living_area"}:
        return "living_area"
    if text in {"建筑面积", "总建筑面积", "building", "building_area", ""}:
        return "building_area"
    return text
