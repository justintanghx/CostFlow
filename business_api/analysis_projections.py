"""Bounded query-time server analysis projections."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from .read_models import InvalidReadModelCursor, ReadModelUnavailable

ANALYSIS_VIEW_KEYS = frozenset({"cost_code", "fee_category", "metrics", "supplier", "payment"})
SCHEMA_VERSION = "analysis_projection.v1"
FEE_CATEGORY_LABELS = {
    "labor": "人工费",
    "material": "材料费",
    "other": "其他费用",
}

QueryRunner = Callable[[str, tuple[Any, ...]], Sequence[Mapping[str, Any]]]


def read_analysis_projection(
    fetchall: QueryRunner,
    *,
    org_id: str,
    view_key: str,
    project_ids: tuple[str, ...],
    limit: int,
    cursor: str,
    granularity: str = "month",
    record_keys: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Return one authorized, revision-bound keyset page."""
    if view_key not in ANALYSIS_VIEW_KEYS:
        raise ReadModelUnavailable(f"unknown analysis projection {view_key!r}")
    clean_projects = tuple(sorted({_text(item) for item in project_ids if _text(item)}))
    clean_limit = max(1, min(int(limit or 100), 250))
    clean_granularity = _payment_granularity(granularity)
    clean_record_keys = tuple(sorted({_text(item) for item in record_keys if _text(item)}))
    if len(clean_record_keys) > 250:
        raise ValueError("payment record_keys exceeds 250")
    metadata = _metadata(
        fetchall,
        org_id=org_id,
        view_key=view_key,
        project_ids=clean_projects,
    )
    projection_revision = _projection_revision(view_key, metadata)
    scope_hash = _scope_hash(clean_projects, clean_granularity, clean_record_keys)
    cursor_key = _decode_cursor(
        cursor,
        view_key=view_key,
        projection_revision=projection_revision,
        scope_hash=scope_hash,
    )

    fetched: list[dict[str, Any]] = []
    if clean_projects:
        if view_key == "cost_code":
            fetched = _cost_code_rows(
                fetchall,
                org_id=org_id,
                project_ids=clean_projects,
                cursor_key=cursor_key,
                limit=clean_limit + 1,
            )
        elif view_key == "fee_category":
            fetched = _fee_category_rows(
                fetchall,
                org_id=org_id,
                project_ids=clean_projects,
                cursor_key=cursor_key,
                limit=clean_limit + 1,
            )
        elif view_key == "metrics":
            fetched = _metric_rows(
                fetchall,
                org_id=org_id,
                project_ids=clean_projects,
                cursor_key=cursor_key,
                limit=clean_limit + 1,
            )
        elif view_key == "supplier":
            fetched = _supplier_rows(
                fetchall,
                org_id=org_id,
                project_ids=clean_projects,
                cursor_key=cursor_key,
                limit=clean_limit + 1,
            )
        elif view_key == "payment":
            fetched = _payment_rows(
                fetchall,
                org_id=org_id,
                project_ids=clean_projects,
                record_keys=clean_record_keys,
                granularity=clean_granularity,
                cursor_key=cursor_key,
                limit=clean_limit + 1,
            )
        else:
            raise ReadModelUnavailable(f"analysis projection {view_key!r} is unavailable")
    has_more = len(fetched) > clean_limit
    page = fetched[:clean_limit]
    next_cursor = ""
    if has_more and page:
        next_cursor = _encode_cursor(
            view_key=view_key,
            projection_revision=projection_revision,
            scope_hash=scope_hash,
            key=_text(page[-1].get("_sort_key")),
        )
    for row in page:
        row.pop("_sort_key", None)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "view_key": view_key,
        "projection_revision": projection_revision,
        "component_revisions": metadata["component_revisions"],
        "generated_at": metadata["generated_at"],
        "project_ids": list(clean_projects),
        "rows": page,
        "limit": clean_limit,
        "granularity": clean_granularity if view_key == "payment" else "",
        "record_keys": list(clean_record_keys) if view_key == "payment" else [],
        "has_more": has_more,
        "next_cursor": next_cursor,
    }
    payload["canonical_hash"] = _canonical_hash(payload)
    return payload


def _metadata(
    fetchall: QueryRunner,
    *,
    org_id: str,
    view_key: str,
    project_ids: tuple[str, ...],
) -> dict[str, Any]:
    if view_key == "supplier":
        rows = fetchall(
            """
            select output.output_revision,output.created_at as generated_at,
              output.vendor_resolution_revision,
              (select count(*) from cloud_vendor_master vendor
               where vendor.org_id=%s and coalesce(vendor.is_deleted,0)=0)
               as vendor_master_count,
              (select coalesce(sum(coalesce(vendor.revision,0)),0)
               from cloud_vendor_master vendor
               where vendor.org_id=%s and coalesce(vendor.is_deleted,0)=0)
               as vendor_master_revision_sum,
              (select count(*) from cloud_project_master project
               where project.org_id=%s and project.project_id=any(%s)
                 and coalesce(project.is_deleted,0)=0) as project_count,
              (select coalesce(sum(coalesce(project.revision,0)),0)
               from cloud_project_master project
               where project.org_id=%s and project.project_id=any(%s)
                 and coalesce(project.is_deleted,0)=0)
               as project_revision_sum
            from business_supplier_rollup_outputs output
            order by output.output_revision desc
            limit 1
            """,
            (org_id, org_id, org_id, list(project_ids), org_id, list(project_ids)),
        )
        if not rows:
            raise ReadModelUnavailable("supplier rollup output is unavailable")
        row = dict(rows[0])
        output_revision = _int(row.get("output_revision"))
        generated_at = _text(row.get("generated_at"))
        if output_revision <= 0 or not generated_at:
            raise ReadModelUnavailable("supplier rollup revision is unavailable")
        return {
            "generated_at": generated_at,
            "component_revisions": {
                "supplier_rollup": output_revision,
                "vendor_resolution": _int(row.get("vendor_resolution_revision")),
                "vendor_master_count": _int(row.get("vendor_master_count")),
                "vendor_master_revision_sum": _int(
                    row.get("vendor_master_revision_sum")
                ),
                "project_count": _int(row.get("project_count")),
                "project_revision_sum": _int(row.get("project_revision_sum")),
            },
        }
    if view_key == "metrics":
        rows = fetchall(
            """
            select output.output_revision, output.created_at as generated_at,
              (select count(*) from cloud_project_master project
               where project.org_id=%s and project.project_id=any(%s)
                 and coalesce(project.is_deleted,0)=0) as project_count,
              (select coalesce(sum(coalesce(project.revision,0)),0)
               from cloud_project_master project
               where project.org_id=%s and project.project_id=any(%s)
                 and coalesce(project.is_deleted,0)=0)
               as project_revision_sum
            from business_project_rollup_outputs output
            order by output.output_revision desc
            limit 1
            """,
            (org_id, list(project_ids), org_id, list(project_ids)),
        )
        if not rows:
            raise ReadModelUnavailable("project rollup output is unavailable")
        row = dict(rows[0])
        output_revision = _int(row.get("output_revision"))
        generated_at = _text(row.get("generated_at"))
        if output_revision <= 0 or not generated_at:
            raise ReadModelUnavailable("project rollup revision is unavailable")
        return {
            "generated_at": generated_at,
            "component_revisions": {
                "project_rollup": output_revision,
                "project_count": _int(row.get("project_count")),
                "project_revision_sum": _int(row.get("project_revision_sum")),
            },
        }
    if view_key == "payment":
        rows = fetchall(
            """select flow.output_revision,flow.created_at as generated_at,
              coalesce(project.output_revision,0) as project_rollup_revision
            from business_flow_projection_outputs flow
            left join lateral (select output_revision from business_project_rollup_outputs
              order by output_revision desc limit 1) project on true
            order by flow.output_revision desc limit 1""",
            (),
        )
        if not rows:
            raise ReadModelUnavailable("payment flow projection output is unavailable")
        row = dict(rows[0])
        revision = _int(row.get("output_revision"))
        generated_at = _text(row.get("generated_at"))
        if revision <= 0 or not generated_at:
            raise ReadModelUnavailable("payment flow projection revision is unavailable")
        return {
            "generated_at": generated_at,
            "component_revisions": {"flow": revision, "project_rollup": _int(row.get("project_rollup_revision"))},
        }
    if view_key not in {"cost_code", "fee_category"}:
        raise ReadModelUnavailable(f"analysis projection {view_key!r} is unavailable")
    rows = fetchall(
        """
        select output.output_revision, output.created_at as generated_at,
          (select count(*) from cloud_cost_code_dict dict
           where dict.org_id=%s and coalesce(dict.is_deleted,0)=0) as cost_code_count,
          (select coalesce(sum(coalesce(dict.revision,0)),0)
           from cloud_cost_code_dict dict
           where dict.org_id=%s and coalesce(dict.is_deleted,0)=0) as cost_code_revision_sum,
          (select count(*) from cloud_project_master project
           where project.org_id=%s and project.project_id=any(%s)
             and coalesce(project.is_deleted,0)=0) as project_count,
          (select coalesce(sum(coalesce(project.revision,0)),0)
           from cloud_project_master project
           where project.org_id=%s and project.project_id=any(%s)
             and coalesce(project.is_deleted,0)=0) as project_revision_sum
        from business_flow_projection_outputs output
        order by output.output_revision desc
        limit 1
        """,
        (org_id, org_id, org_id, list(project_ids), org_id, list(project_ids)),
    )
    if not rows:
        raise ReadModelUnavailable("flow projection output is unavailable")
    row = dict(rows[0])
    output_revision = _int(row.get("output_revision"))
    generated_at = _text(row.get("generated_at"))
    if output_revision <= 0 or not generated_at:
        raise ReadModelUnavailable("flow projection revision is unavailable")
    return {
        "generated_at": generated_at,
        "component_revisions": {
            "flow": output_revision,
            "cost_code_count": _int(row.get("cost_code_count")),
            "cost_code_revision_sum": _int(row.get("cost_code_revision_sum")),
            "project_count": _int(row.get("project_count")),
            "project_revision_sum": _int(row.get("project_revision_sum")),
        },
    }


def _cost_code_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    cursor_key: str,
    limit: int,
) -> list[dict[str, Any]]:
    rows = fetchall(
        """
        with scoped as (
          select flow.recognized_cost_code, flow.split_amount,
                 coalesce(scope.code,'') as scope_cost_code
          from business_flow_projection_rows flow
          join cloud_project_master project
            on project.org_id=flow.org_id
           and project.project_id=flow.recognized_project_id
           and coalesce(project.is_deleted,0)=0
          left join lateral (
            select dict.code
            from unnest(string_to_array(coalesce(flow.recognized_cost_code,''),'|'))
                 with ordinality token(code,position)
            join cloud_cost_code_dict dict
              on dict.org_id=flow.org_id
             and dict.code=trim(token.code)
             and coalesce(dict.is_deleted,0)=0
            order by token.position
            limit 1
          ) scope on true
          where flow.org_id=%s and flow.recognized_project_id=any(%s)
        ), grouped as (
          select case when scope_cost_code='' then '1:__unmatched__'
                      else '0:' || scope_cost_code end as sort_key,
                 scope_cost_code,
                 count(*) as flow_count,
                 round(sum(split_amount)::numeric,2) as split_amount,
                 string_agg(distinct recognized_cost_code,' | '
                            order by recognized_cost_code) as flow_cost_codes
          from scoped
          group by scope_cost_code
        )
        select sort_key,scope_cost_code,flow_count,split_amount,flow_cost_codes
        from grouped
        where (%s='' or sort_key>%s)
        order by sort_key
        limit %s
        """,
        (org_id, list(project_ids), cursor_key, cursor_key, limit),
    )
    return [_cost_code_row(row) for row in rows]


def _cost_code_row(row: Mapping[str, Any]) -> dict[str, Any]:
    scope_code = _text(row.get("scope_cost_code"))
    unmatched = not scope_code
    return {
        "_sort_key": _text(row.get("sort_key")),
        "row_key": f"scope:{scope_code or '__unmatched__'}",
        "section": "unmatched_scope" if unmatched else "confirmed",
        "group_key": scope_code or "__unmatched__",
        "values": {
            "scope_cost_code": scope_code,
            "flow_count": _int(row.get("flow_count")),
            "split_amount": _to_float(row.get("split_amount")),
            "flow_cost_codes": _text(row.get("flow_cost_codes")),
        },
    }


def _fee_category_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    cursor_key: str,
    limit: int,
) -> list[dict[str, Any]]:
    rows = fetchall(
        """
        with scoped as (
          select flow.split_amount,
                 coalesce(scope.code,'') as scope_cost_code,
                 coalesce(scope.description,'') as scope_description
          from business_flow_projection_rows flow
          join cloud_project_master project
            on project.org_id=flow.org_id
           and project.project_id=flow.recognized_project_id
           and coalesce(project.is_deleted,0)=0
          left join lateral (
            select dict.code,coalesce(dict.description,'') as description
            from unnest(string_to_array(coalesce(flow.recognized_cost_code,''),'|'))
                 with ordinality token(code,position)
            join cloud_cost_code_dict dict
              on dict.org_id=flow.org_id
             and dict.code=trim(token.code)
             and coalesce(dict.is_deleted,0)=0
            order by token.position
            limit 1
          ) scope on true
          where flow.org_id=%s and flow.recognized_project_id=any(%s)
        ), categorized as (
          select case
                   when regexp_replace(scope_cost_code,'^.*-','')='0010'
                    and position('labor' in lower(scope_description))>0 then 'labor'
                   when regexp_replace(scope_cost_code,'^.*-','')='0020'
                    and position('material' in lower(scope_description))>0 then 'material'
                   else 'other'
                 end as fee_category_key,
                 split_amount
          from scoped
        ), grouped as (
          select case fee_category_key
                   when 'material' then '0:material'
                   when 'labor' then '1:labor'
                   else '3:other'
                 end as sort_key,
                 fee_category_key,
                 count(*) as flow_count,
                 round(sum(split_amount)::numeric,2) as split_amount
          from categorized
          group by fee_category_key
        )
        select sort_key,fee_category_key,flow_count,split_amount
        from grouped
        where (%s='' or sort_key>%s)
        order by sort_key
        limit %s
        """,
        (org_id, list(project_ids), cursor_key, cursor_key, limit),
    )
    return [_fee_category_row(row) for row in rows]


def _fee_category_row(row: Mapping[str, Any]) -> dict[str, Any]:
    category_key = _text(row.get("fee_category_key"))
    category = FEE_CATEGORY_LABELS.get(category_key, FEE_CATEGORY_LABELS["other"])
    return {
        "_sort_key": _text(row.get("sort_key")),
        "row_key": f"fee:{category}",
        "section": "confirmed",
        "group_key": category,
        "values": {
            "fee_category": category,
            "flow_count": _int(row.get("flow_count")),
            "split_amount": _to_float(row.get("split_amount")),
        },
    }


def _metric_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    cursor_key: str,
    limit: int,
) -> list[dict[str, Any]]:
    rows = fetchall(
        """
        select 'metrics:' || rollup.project_id as sort_key,
               rollup.project_id,
               coalesce(nullif(project.project_name,''),
                        rollup.values->>'summary_project_name','') as project_name,
               rollup.values->>'summary_area' as area,
               rollup.values->>'summary_budget_amount' as budget_amount,
               rollup.values->>'summary_dynamic_cost' as dynamic_cost,
               rollup.values->>'summary_budget_unit_metric' as budget_unit_metric,
               rollup.values->>'summary_dynamic_unit_metric' as dynamic_unit_metric
        from business_project_rollup_rows rollup
        join cloud_project_master project
          on project.org_id=rollup.org_id
         and project.project_id=rollup.project_id
         and coalesce(project.is_deleted,0)=0
        where rollup.org_id=%s and rollup.project_id=any(%s)
          and (%s='' or 'metrics:' || rollup.project_id>%s)
        order by rollup.project_id
        limit %s
        """,
        (org_id, list(project_ids), cursor_key, cursor_key, limit),
    )
    return [_metric_row(row) for row in rows]


def _metric_row(row: Mapping[str, Any]) -> dict[str, Any]:
    project_id = _text(row.get("project_id"))
    return {
        "_sort_key": _text(row.get("sort_key")),
        "row_key": f"metrics:{project_id}",
        "section": "confirmed",
        "group_key": project_id,
        "values": {
            "project_id": project_id,
            "project_name": _text(row.get("project_name")),
            "area": _to_float(row.get("area")),
            "budget_amount": _to_float(row.get("budget_amount")),
            "dynamic_cost": _to_float(row.get("dynamic_cost")),
            "budget_unit_metric": _optional_float(row.get("budget_unit_metric")),
            "dynamic_unit_metric": _optional_float(row.get("dynamic_unit_metric")),
        },
    }


def _supplier_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    cursor_key: str,
    limit: int,
) -> list[dict[str, Any]]:
    rows = fetchall(
        """
        with scoped as (
          select rollup.group_key,rollup.section,rollup.vendor_id,
                 rollup.vendor_number,rollup.vendor_name,
                 rollup.vendor_scope_of_work,rollup.is_master,
                 rollup.is_unmatched,rollup.flow_count,rollup.split_amount
          from business_supplier_rollup_rows rollup
          where rollup.org_id=%s
            and (rollup.project_id='' or rollup.project_id=any(%s))
        ), grouped as (
          select case when bool_or(is_unmatched) then '1:' || lower(max(vendor_name))
                      else '0:' || lower(max(vendor_name)) || ':' || max(vendor_id)
                 end as sort_key,
                 group_key,
                 case when bool_or(is_unmatched) then 'unconfirmed'
                      else 'confirmed' end as section,
                 max(vendor_id) as vendor_id,
                 max(vendor_number) as vendor_number,
                 max(vendor_name) as vendor_name,
                 max(vendor_scope_of_work) as vendor_scope_of_work,
                 sum(flow_count) as flow_count,
                 round(sum(split_amount)::numeric,2) as split_amount
          from scoped
          group by group_key
        )
        select sort_key,group_key,section,vendor_id,vendor_number,vendor_name,
               vendor_scope_of_work,flow_count,split_amount
        from grouped
        where (%s='' or sort_key>%s)
        order by sort_key
        limit %s
        """,
        (org_id, list(project_ids), cursor_key, cursor_key, limit),
    )
    return [_supplier_row(row) for row in rows]


def _supplier_row(row: Mapping[str, Any]) -> dict[str, Any]:
    group_key = _text(row.get("group_key"))
    return {
        "_sort_key": _text(row.get("sort_key")),
        "row_key": f"supplier:{group_key}",
        "section": _text(row.get("section")),
        "group_key": group_key,
        "values": {
            "vendor_id": _text(row.get("vendor_id")),
            "vendor_number": _text(row.get("vendor_number")),
            "vendor_name": _text(row.get("vendor_name")),
            "vendor_scope_of_work": _text(row.get("vendor_scope_of_work")),
            "flow_count": _int(row.get("flow_count")),
            "split_amount": _to_float(row.get("split_amount")),
        },
    }


def _payment_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    record_keys: tuple[str, ...],
    granularity: str,
    cursor_key: str,
    limit: int,
) -> list[dict[str, Any]]:
    flow_rows = fetchall(
        """select leaf.recognized_project_id as project_id,leaf.recognized_cost_code as cost_code,
          leaf.split_amount,source.record_key,source.flow_type,source.status,source.request_no,
          cell.value as dynamic_override,project.project_name,dict.description as cost_code_description,
          dict.desc_zh as cost_code_description_zh,rollup.values->>'summary_budget_amount' as budget_amount,
          rollup.values->>'summary_dynamic_cost' as dynamic_cost,
          rollup.values->>'summary_incurred_cost' as incurred_cost
        from business_flow_projection_leaf_rows leaf
        join source_transactions source on source.source_key=leaf.source_key and source.record_key=leaf.record_key
        join cloud_project_master project on project.org_id=leaf.org_id and project.project_id=leaf.recognized_project_id
          and coalesce(project.is_deleted,0)=0
        left join cell_state cell on cell.record_id=leaf.record_id and cell.column='include_in_dynamic'
          and coalesce(cell.is_deleted,0)=0
        left join cloud_cost_code_dict dict on dict.org_id=leaf.org_id and dict.code=leaf.recognized_cost_code
          and coalesce(dict.is_deleted,0)=0
        left join business_project_rollup_rows rollup on rollup.org_id=leaf.org_id and rollup.project_id=leaf.recognized_project_id
        where leaf.org_id=%s and leaf.is_leaf=true
          and coalesce(source.is_deleted,0)=0 and leaf.recognized_project_id=any(%s)
          and (%s::text[] = '{}'::text[] or source.record_key=any(%s))""",
        (org_id, list(project_ids), list(record_keys), list(record_keys)),
    )
    off_process = fetchall(
        """select project_id,cost_code,amount,pay_date,project_name from cloud_off_process_cost
        where org_id=%s and coalesce(is_deleted,0)=0 and project_id=any(%s)
          and lower(coalesce(include_in_dynamic,'')) in ('yes','true','1','是')""",
        (org_id, list(project_ids)),
    )
    grouped: dict[tuple[str, str, date], dict[str, Any]] = {}
    ranges: dict[str, tuple[date, date]] = {}
    for raw in flow_rows:
        row = dict(raw)
        if not _payment_dynamic(row):
            continue
        _payment_add(grouped, ranges, row, _payment_date(row.get("request_no")), granularity)
    for raw in off_process:
        row = dict(raw)
        _payment_add(grouped, ranges, row, _payment_date(row.get("pay_date")), granularity)
    rows: list[dict[str, Any]] = []
    for project_id, (first, last) in ranges.items():
        codes = sorted({code for pid, code, _period in grouped if pid == project_id})
        for code in codes:
            for period in _payment_periods(first, last, granularity):
                item = grouped.get((project_id, code, period), {})
                sort_key = f"{project_id}\x1f{code}\x1f{period.isoformat()}"
                if cursor_key and sort_key <= cursor_key:
                    continue
                rows.append(
                    {
                        "_sort_key": sort_key,
                        "row_key": f"payment:{sort_key}",
                        "section": "confirmed",
                        "group_key": project_id,
                        "values": {
                            "project_id": project_id,
                            "project_name": _text(item.get("project_name")),
                            "cost_code": code,
                            "cost_code_description": _text(item.get("cost_code_description")),
                            "cost_code_description_zh": _text(item.get("cost_code_description_zh")),
                            "budget_amount": _to_float(item.get("budget_amount")),
                            "dynamic_cost": _to_float(item.get("dynamic_cost")),
                            "incurred_cost": _to_float(item.get("incurred_cost")),
                            "period_start": period.isoformat(),
                            "period_label": _payment_label(period, granularity),
                            "payment_amount": round(_to_float(item.get("payment_amount")), 2),
                        },
                    }
                )
    return sorted(rows, key=lambda row: row["_sort_key"])[:limit]


def _payment_add(grouped, ranges, row: Mapping[str, Any], paid: date | None, granularity: str) -> None:
    project_id = _text(row.get("project_id"))
    if not project_id or paid is None:
        return
    code = _text(row.get("cost_code")) or "(未识别)"
    period = _payment_period_start(paid, granularity)
    key = (project_id, code, period)
    target = grouped.setdefault(key, dict(row, payment_amount=0.0))
    target["payment_amount"] = _to_float(target.get("payment_amount")) + _to_float(row.get("split_amount", row.get("amount")))
    old = ranges.get(project_id)
    ranges[project_id] = (paid, paid) if old is None else (min(old[0], paid), max(old[1], paid))


def _payment_dynamic(row: Mapping[str, Any]) -> bool:
    status = _text(row.get("status"))
    if status in {"Rejected", "Recalled"}:
        return False
    override = _text(row.get("dynamic_override"))
    if override == "是":
        return True
    if override == "否":
        return False
    return _text(row.get("flow_type")) in {"Speed Lark", "Ramp", "Payment - Project Expense (Hard Cost)"} and status in {"Approved", "Under Review", "Ramp"}


def _payment_date(value: Any) -> date | None:
    digits = re.sub(r"\D", "", _text(value))[:8]
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError:
        return None


def _payment_granularity(value: str) -> str:
    clean = _text(value) or "month"
    if clean not in {"month", "week", "half_month", "quarter"}:
        raise ValueError("payment granularity is invalid")
    return clean


def _payment_period_start(value: date, granularity: str) -> date:
    if granularity == "week":
        return value - timedelta(days=value.weekday())
    if granularity == "half_month":
        return value.replace(day=1 if value.day <= 15 else 16)
    if granularity == "quarter":
        return value.replace(month=((value.month - 1) // 3) * 3 + 1, day=1)
    return value.replace(day=1)


def _payment_periods(first: date, last: date, granularity: str) -> list[date]:
    out: list[date] = []
    current = _payment_period_start(first, granularity)
    final = _payment_period_start(last, granularity)
    while current <= final:
        out.append(current)
        if granularity == "week":
            current += timedelta(days=7)
        elif granularity == "half_month":
            current = current.replace(day=16) if current.day == 1 else (current.replace(day=1) + timedelta(days=32)).replace(day=1)
        elif granularity == "quarter":
            current = date(current.year + (current.month == 10), (current.month + 2) % 12 + 1, 1)
        else:
            current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
    return out


def _payment_label(period: date, granularity: str) -> str:
    if granularity == "week":
        iso = period.isocalendar()
        return f"{iso.year % 100}W{iso.week:02d}"
    if granularity == "half_month":
        return f"{period.year % 100}M{period.month}{'上' if period.day == 1 else '下'}"
    if granularity == "quarter":
        return f"{period.year % 100}Q{(period.month - 1) // 3 + 1}"
    return f"{period.year % 100}M{period.month}"


def _projection_revision(view_key: str, metadata: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        [view_key, metadata.get("component_revisions") or {}],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def _scope_hash(
    project_ids: tuple[str, ...], granularity: str = "", record_keys: tuple[str, ...] = ()
) -> str:
    canonical = json.dumps([list(project_ids), granularity, list(record_keys)], separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _encode_cursor(
    *,
    view_key: str,
    projection_revision: str,
    scope_hash: str,
    key: str,
) -> str:
    raw = json.dumps(
        [SCHEMA_VERSION, view_key, projection_revision, scope_hash, key],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(
    cursor: str,
    *,
    view_key: str,
    projection_revision: str,
    scope_hash: str,
) -> str:
    clean = _text(cursor)
    if not clean:
        return ""
    try:
        padded = clean + "=" * (-len(clean) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error, json.JSONDecodeError) as exc:
        raise InvalidReadModelCursor("analysis projection cursor is invalid") from exc
    if (
        not isinstance(value, list)
        or len(value) != 5
        or _text(value[0]) != SCHEMA_VERSION
        or _text(value[1]) != view_key
        or _text(value[2]) != projection_revision
        or _text(value[3]) != scope_hash
        or not _text(value[4])
    ):
        raise InvalidReadModelCursor(
            "analysis projection cursor does not match this view, revision, or scope"
        )
    return _text(value[4])


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _to_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _optional_float(value: Any) -> float | None:
    if value is None or _text(value) == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
