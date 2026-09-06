"""Personal history for project profile inputs and existing custom cells."""

PROFILE_LABELS = {
    "project_type": ("项目类型", "Project type"),
    "cost_owner": ("成本经办人", "Cost owner"),
    "latest_progress": ("最新进度", "Latest progress"),
    "area_type": ("面积类型", "Area type"),
    "house_type": ("户型", "House type"),
    "construction_type": ("建筑类型", "Construction type"),
    "zone": ("分区", "Zone"),
    "occupancy_group": ("使用类别", "Occupancy group"),
    "plot_area": ("地块面积", "Lot size"),
    "floor_count": ("楼层数", "Floor count"),
    "main_living_area": ("主屋生活面积", "Main living area"),
    "main_floor_1_area": ("主屋一层面积", "Main first floor area"),
    "main_floor_2_area": ("主屋二层面积", "Main second floor area"),
    "main_floor_3_area": ("主屋三层面积", "Main third floor area"),
    "main_garage_area": ("主屋车库面积", "Main garage area"),
    "main_porch_area": ("主屋门廊面积", "Main porch area"),
    "main_balcony_deck_area": ("主屋露台面积", "Main balcony/deck area"),
    "main_exterior_wall_area": ("主屋外墙面积", "Main exterior wall area"),
    "main_roof_area": ("主屋屋顶面积", "Main roof area"),
    "adu_living_area": ("ADU生活面积", "ADU living area"),
    "adu_garage_area": ("ADU车库面积", "ADU garage area"),
    "adu_porch_area": ("ADU门廊面积", "ADU porch area"),
    "adu_balcony_deck_area": ("ADU露台面积", "ADU balcony/deck area"),
    "adu_exterior_wall_area": ("ADU外墙面积", "ADU exterior wall area"),
    "adu_roof_area": ("ADU屋顶面积", "ADU roof area"),
    "show_in_cost_summary": ("计入成本汇总", "Show in cost summary"),
}


def project_input_target(body):
    from .postgres_mutations import (
        PROJECT_PROFILE_FIELDS,
        _canonical_entity_parts,
        _descriptor_field_key,
    )

    if body.operation != "upsert":
        return None
    if body.entity_type == "project_profile":
        field = _descriptor_field_key(body)
        if field not in PROJECT_PROFILE_FIELDS:
            return None
        # The first input creates a shared profile row. Undoing that creation
        # must not tombstone another user's later field, even if ours is equal.
        return {"table": "cloud_project_profile", "keys": {"project_id": body.entity_id},
                "fields": [*sorted(PROJECT_PROFILE_FIELDS), "is_deleted"], "value_field": field}
    if body.entity_type == "custom_cell_value":
        view, row, column = _canonical_entity_parts(body, "view_key", "row_key", "column_key")
        if not (view in {"project_info", "cost_summary"} and column.startswith("custom_")
                or view == "metrics" and column in {"mx_benchmark", "mc_benchmark"}):
            return None
        return {"table": "cloud_custom_cell_values",
                "keys": {"view_key": view, "row_key": row, "column_key": column},
                "fields": ["value", "is_deleted"], "value_field": "value"}
    return None


async def custom_column_guard(cur, target, user, *, lock=False):
    keys = target["keys"]
    if keys["view_key"] == "metrics":
        return []
    await cur.execute(
        """select view_key,column_key,revision,value_type,is_deleted from cloud_custom_columns
        where org_id=%s and view_key=%s and column_key=%s""" + (" for share" if lock else ""),
        (user.org_id, keys["view_key"], keys["column_key"]),
    )
    return [dict(row) for row in await cur.fetchall()]


async def custom_cell_label(cur, target, user):
    keys = target["keys"]
    if keys["view_key"] == "metrics":
        prefix = "code-" if keys["column_key"] == "mx_benchmark" else "contract-"
        identity = keys["row_key"].removeprefix(prefix)
        return ((f"指标 {identity}", f"Metric {identity}"), ("基准值", "Benchmark"))
    await cur.execute(
        "select label from cloud_custom_columns where org_id=%s and view_key=%s and column_key=%s",
        (user.org_id, keys["view_key"], keys["column_key"]),
    )
    label = str((await cur.fetchone() or {}).get("label") or keys["column_key"])
    view_label = (("项目资料", "Project information") if keys["view_key"] == "project_info"
                  else ("成本汇总", "Cost summary"))
    return view_label, (label, label)
