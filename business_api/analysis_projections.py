"""Bounded query-time server analysis projections."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from costflow.cost_logic import FEE_CATEGORIES, classify_fee_category
from costflow.cost_rollup import code_ancestors, code_level, compute_three_cols
from costflow.services.runtime_presentation import (
    COST_CODE_BUDGET_SPAN_FIELDS,
    COST_CODE_SHARED_COLUMNS,
    COST_CODE_SOURCE_SHARED_COLUMNS,
)

from .financial_authority import (
    p1_effective_in_dynamic,
)
from .read_models import InvalidReadModelCursor, ReadModelUnavailable

ANALYSIS_VIEW_KEYS = frozenset({"cost_code", "fee_category", "metrics", "supplier", "payment"})
SCHEMA_VERSION = "analysis_projection.v2"
_ANALYSIS_INPUT_ROW_LIMIT = 100_000

QueryRunner = Callable[[str, tuple[Any, ...]], Sequence[Mapping[str, Any]]]
AnalysisRowsCacheKey = tuple[str, str, str, str]


class RevisionBoundAnalysisRowsCache:
    """Small derived-row cache keyed by exact authority revision and scope."""

    def __init__(self, *, max_entries: int = 4, max_rows: int = 120_000) -> None:
        self._max_entries = max(1, int(max_entries))
        self._max_rows = max(1, int(max_rows))
        self._row_count = 0
        self._entries: OrderedDict[
            AnalysisRowsCacheKey, tuple[dict[str, Any], ...]
        ] = OrderedDict()
        self._lock = threading.Lock()

    def get_or_load(
        self,
        key: AnalysisRowsCacheKey,
        loader: Callable[[], Sequence[Mapping[str, Any]]],
    ) -> tuple[dict[str, Any], ...]:
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached
        loaded = tuple(dict(row) for row in loader())
        if len(loaded) > self._max_rows:
            return loaded
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached
            self._entries[key] = loaded
            self._row_count += len(loaded)
            self._entries.move_to_end(key)
            while (
                len(self._entries) > self._max_entries
                or self._row_count > self._max_rows
            ):
                _discarded_key, discarded = self._entries.popitem(last=False)
                self._row_count -= len(discarded)
        return loaded

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._row_count = 0


def exact_metrics_widget_payload(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    project_info: Mapping[str, Any],
    payment: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the shipping metrics widget through the exact desktop pure builders."""
    from costflow import cost_logic
    from costflow.services import indicator_views
    from costflow.views import metrics_view

    profiles = {
        _text((row.get("values") or {}).get("project_id")): dict(
            row.get("values") or {}
        )
        for row in project_info.get("rows") or ()
        if isinstance(row, Mapping)
        and _text((row.get("values") or {}).get("project_id"))
    }
    names = {
        _text(key): _text(value)
        for key, value in dict(payment.get("project_names") or {}).items()
        if _text(key)
    }
    projects = [
        project_id
        for project_id in project_ids
        if project_id in names or project_id in profiles
    ]
    if not projects:
        empty_table = {
            "columns": [],
            "rows": [],
            "group_labels": {},
            "mid_labels": {},
            "project_meta": {},
        }
        return {
            "schema_version": "metrics_widget.v1",
            "building": dict(empty_table),
            "benchmark": dict(empty_table),
            "contract": dict(empty_table),
            "available_benchmarks": [],
        }
    desc_by_code = {
        _text(key): _text(value)
        for key, value in dict(payment.get("desc_by_code") or {}).items()
        if _text(key)
    }
    combined_by_code = {
        _text(key): _text(value)
        for key, value in dict(payment.get("combined_by_code") or {}).items()
        if _text(key)
    }
    code_list = [
        (_text(raw_code), code_level(_text(raw_code)))
        for raw_code in payment.get("all_codes") or ()
        if _text(raw_code)
    ]
    if not code_list:
        raise ReadModelUnavailable("metrics cost-code dictionary is unavailable")
    own_amounts = {
        _text(project_id): {
            _text(code): dict(values)
            for code, values in dict(by_code).items()
            if _text(code) and isinstance(values, Mapping)
        }
        for project_id, by_code in dict(payment.get("amounts_by_project") or {}).items()
        if _text(project_id) and isinstance(by_code, Mapping)
    }
    rolled = {
        project_id: indicator_views.rollup_subject_amounts(
            own_amounts.get(project_id, {}),
            desc_by_code,
        )
        for project_id in projects
    }
    project_meta = {
        project_id: {
            "project_type": _text(profiles.get(project_id, {}).get("project_type")),
            "cost_owner": _text(
                profiles.get(project_id, {}).get("project_cost_owner")
            ),
        }
        for project_id in projects
    }
    building = metrics_view.build_building_matrix(
        {
            project_id: indicator_views.area_unit_rates_for_project(
                rolled.get(project_id, {}),
                profiles.get(project_id, {}),
            )
            for project_id in projects
        },
        projects,
        names,
        desc_by_code,
        code_list=code_list,
        areas_by_project=profiles,
        combined_by_code=combined_by_code,
        project_meta=project_meta,
    )
    benchmark = metrics_view.build_benchmark_matrix(
        rolled,
        profiles,
        projects,
        benchmark_by_code={},
        names_by_project=names,
        desc_by_code=desc_by_code,
        code_list=code_list,
        combined_by_code=combined_by_code,
        project_meta=project_meta,
    )
    contract_inputs = _metrics_contract_inputs(
        fetchall,
        org_id=org_id,
        project_ids=tuple(projects),
    )
    contract = metrics_view.build_contract_table(
        indicator_views.contract_unit_rates(
            contract_inputs,
            profiles,
            names,
            desc_by_code,
            {},
            combined_by_code=combined_by_code,
        )
    )
    return {
        "schema_version": "metrics_widget.v1",
        "building": _serialize_metric_table(building),
        "benchmark": _serialize_metric_table(benchmark),
        "contract": _serialize_metric_table(contract),
        "available_benchmarks": cost_logic.available_area_types(
            [profiles[project_id] for project_id in projects if project_id in profiles]
        ),
    }


def _metrics_contract_inputs(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
) -> list[dict[str, Any]]:
    rows = fetchall(
        """select contract.id,contract.contract_name,contract.vendor_name,
          contract.contract_amount,contract.signed_date,contract.remark,
          contract.project_id as contract_project_id,
          line.id as line_id,line.scope_cost_code,line.split_amount,
          coalesce(nullif(line.project_id,''),contract.project_id) as line_project_id
        from cloud_contract_ledger contract
        left join cloud_contract_ledger_lines line
          on line.org_id=contract.org_id and line.contract_id=contract.id
         and coalesce(line.is_deleted,0)=0
        where contract.org_id=%s and coalesce(contract.is_deleted,0)=0
          and (
            contract.project_id=any(%s::text[])
            or line.project_id=any(%s::text[])
          )
        order by contract.id,line.id""",
        (org_id, list(project_ids), list(project_ids)),
    )
    by_id: dict[str, dict[str, Any]] = {}
    for raw in rows:
        row = dict(raw)
        contract_id = _text(row.get("id"))
        if not contract_id:
            continue
        contract = by_id.setdefault(
            contract_id,
            {
                "id": contract_id,
                "name": _text(row.get("contract_name")),
                "vendor_name": _text(row.get("vendor_name")),
                "amount": row.get("contract_amount"),
                "signed_date": _text(row.get("signed_date")),
                "remark": _text(row.get("remark")),
                "fallback_project_id": _text(row.get("contract_project_id")),
                "lines": [],
            },
        )
        if _text(row.get("line_id")):
            contract["lines"].append(
                {
                    "code": _text(row.get("scope_cost_code")),
                    "amount": row.get("split_amount"),
                    "project_id": _text(row.get("line_project_id")),
                }
            )
    return list(by_id.values())


def _serialize_metric_table(table: Any) -> dict[str, Any]:
    column_fields = (
        "key",
        "label",
        "group_id",
        "editable",
        "width",
        "align",
        "dropdown",
        "multi_select",
        "is_amount",
        "is_percent",
        "no_footer_sum",
        "description",
        "field_key",
    )
    row_scalar_fields = (
        "row_id",
        "record_id",
        "level",
        "is_group",
        "background",
        "merge_group",
        "cost_code_level",
        "default_collapsed",
    )
    row_mapping_fields = (
        "cells",
        "raw_cells",
        "cell_backgrounds",
        "cell_fg",
        "tooltips",
        "span_overrides",
    )
    row_set_fields = (
        "editable_override",
        "readonly_override",
        "cell_bold",
        "shared_columns",
    )
    return {
        "columns": [
            {field: getattr(column, field) for field in column_fields}
            for column in table.columns
        ],
        "rows": [
            {
                **{
                    field: getattr(row, field)
                    for field in row_scalar_fields
                },
                **{
                    field: dict(getattr(row, field))
                    for field in row_mapping_fields
                },
                **{
                    field: sorted(getattr(row, field))
                    for field in row_set_fields
                },
            }
            for row in table.rows
        ],
        "group_labels": dict(table.group_labels),
        "mid_labels": {
            str(key): list(value) for key, value in table.mid_labels.items()
        },
        "project_meta": {
            str(key): dict(value) for key, value in table.project_meta.items()
        },
    }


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
    derived_rows_cache: RevisionBoundAnalysisRowsCache | None = None,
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
                metadata=metadata,
                derived_rows_cache=derived_rows_cache,
                cache_key=(org_id, view_key, projection_revision, scope_hash),
            )
        elif view_key == "fee_category":
            fetched = _fee_category_rows(
                fetchall,
                org_id=org_id,
                project_ids=clean_projects,
                cursor_key=cursor_key,
                limit=clean_limit + 1,
                metadata=metadata,
                derived_rows_cache=derived_rows_cache,
                cache_key=(org_id, view_key, projection_revision, scope_hash),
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
    page = [dict(row) for row in fetched[:clean_limit]]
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
        select output.output_revision, output.created_at as flow_generated_at,
          coalesce(project_rollup.output_revision,0) as project_rollup_revision,
          coalesce(project_rollup.created_at::text,'') as project_generated_at,
          coalesce(contract_rollup.output_revision,0) as contract_rollup_revision,
          (select coalesce(sum(binding.revision_binding),0)
           from (
             select contract.id,
                    coalesce(contract.revision,0)
                      + coalesce(sum(coalesce(line.revision,0)),0)
                      as revision_binding
             from cloud_contract_ledger contract
             left join cloud_contract_ledger_lines line
               on line.org_id=contract.org_id
              and line.contract_id=contract.id
              and coalesce(line.is_deleted,0)=0
             where contract.org_id=%s
               and coalesce(contract.is_deleted,0)=0
               and (
                 contract.project_id=any(%s)
                 or coalesce(nullif(line.project_id,''),contract.project_id)=any(%s)
               )
             group by contract.id,contract.revision
           ) binding) as contract_revision_sum,
          (select coalesce(sum(coalesce(override.revision,0)),0)
           from cloud_contract_row_overrides override
           where override.org_id=%s
             and coalesce(override.is_deleted,0)=0) as contract_override_revision_sum,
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
        left join lateral (
          select project_output.output_revision,project_output.created_at
          from business_project_rollup_outputs project_output
          order by project_output.output_revision desc
          limit 1
        ) project_rollup on true
        left join lateral (
          select contract_output.output_revision
          from business_contract_rollup_outputs contract_output
          order by contract_output.output_revision desc
          limit 1
        ) contract_rollup on true
        order by output.output_revision desc
        limit 1
        """,
        (
            org_id,
            list(project_ids),
            list(project_ids),
            org_id,
            org_id,
            org_id,
            org_id,
            list(project_ids),
            org_id,
            list(project_ids),
        ),
    )
    if not rows:
        raise ReadModelUnavailable("flow projection output is unavailable")
    row = dict(rows[0])
    output_revision = _int(row.get("output_revision"))
    project_rollup_revision = _int(row.get("project_rollup_revision"))
    contract_rollup_revision = _int(row.get("contract_rollup_revision"))
    generated_at = max(
        _text(row.get("flow_generated_at") or row.get("generated_at")),
        _text(row.get("project_generated_at")),
    )
    if (
        output_revision <= 0
        or project_rollup_revision <= 0
        or contract_rollup_revision <= 0
        or not generated_at
    ):
        raise ReadModelUnavailable("flow projection revision is unavailable")
    return {
        "generated_at": generated_at,
        "component_revisions": {
            "flow": output_revision,
            "project_rollup": project_rollup_revision,
            "contract_rollup": contract_rollup_revision,
            "contract_revision_sum": _int(row.get("contract_revision_sum")),
            "contract_override_revision_sum": _int(
                row.get("contract_override_revision_sum")
            ),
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
    metadata: Mapping[str, Any],
    derived_rows_cache: RevisionBoundAnalysisRowsCache | None,
    cache_key: AnalysisRowsCacheKey,
) -> list[dict[str, Any]]:
    def load_rows() -> list[dict[str, Any]]:
        scope = _load_cost_scope(
            fetchall,
            org_id=org_id,
            project_ids=project_ids,
            metadata=metadata,
        )
        return _build_cost_code_rows(scope)

    rows = (
        derived_rows_cache.get_or_load(cache_key, load_rows)
        if derived_rows_cache is not None
        else load_rows()
    )
    return [row for row in rows if not cursor_key or row["_sort_key"] > cursor_key][
        :limit
    ]


def _fee_category_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    cursor_key: str,
    limit: int,
    metadata: Mapping[str, Any],
    derived_rows_cache: RevisionBoundAnalysisRowsCache | None,
    cache_key: AnalysisRowsCacheKey,
) -> list[dict[str, Any]]:
    def load_rows() -> list[dict[str, Any]]:
        scope = _load_cost_scope(
            fetchall,
            org_id=org_id,
            project_ids=project_ids,
            metadata=metadata,
        )
        return _build_fee_category_rows(scope)

    rows = (
        derived_rows_cache.get_or_load(cache_key, load_rows)
        if derived_rows_cache is not None
        else load_rows()
    )
    return [row for row in rows if not cursor_key or row["_sort_key"] > cursor_key][
        :limit
    ]


def _load_cost_scope(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    metadata: Mapping[str, Any],
) -> dict[str, Any]:
    revisions = metadata.get("component_revisions")
    if not isinstance(revisions, Mapping):
        raise ReadModelUnavailable("analysis projection revision binding is unavailable")
    flow_revision = _int(revisions.get("flow"))
    project_rollup_revision = _int(revisions.get("project_rollup"))
    contract_rollup_revision = _int(revisions.get("contract_rollup"))
    if min(flow_revision, project_rollup_revision, contract_rollup_revision) <= 0:
        raise ReadModelUnavailable("analysis projection revision binding is incomplete")

    project_rows = list(
        fetchall(
            """
            select project_id,values,output_revision
            from business_project_rollup_rows
            where org_id=%s and project_id=any(%s)
              and output_revision=%s
            order by project_id
            limit %s
            """,
            (
                org_id,
                list(project_ids),
                project_rollup_revision,
                len(project_ids) + 1,
            ),
        )
    )
    if len(project_rows) != len(project_ids) or {
        _text(row.get("project_id")) for row in project_rows
    } != set(project_ids):
        raise ReadModelUnavailable(
            "project rollup facts are incomplete for the analysis scope"
        )

    cost_code_rows = list(
        fetchall(
            """
            select code,description,desc_zh,scope_en,scope_zh,level,sort_index
            from cloud_cost_code_dict
            where org_id=%s and coalesce(is_deleted,0)=0
            order by sort_index,code
            limit %s
            """,
            (org_id, _ANALYSIS_INPUT_ROW_LIMIT + 1),
        )
    )
    if len(cost_code_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("cost-code dictionary exceeds the bounded analysis input")

    flow_rows = list(
        fetchall(
            """
            select scope.project_id,
                   leaf.source_key,leaf.record_key,leaf.record_id,leaf.row_id,
                   leaf.level,leaf.sort_order,leaf.recognized_project_name,
                   leaf.recognized_cost_code,leaf.recognized_cost_code_desc,
                   leaf.cost_code,leaf.split_amount,
                   leaf.output_revision,leaf.project_name,
                   source.source_row,source.amount as flow_amount,source.request_no,
                   source.flow_type,source.status as flow_status,
                   source.desc_reason as flow_reason,
                   source.desc_details as flow_details,
                   source.desc_project as flow_project,
                   source.payer,source.payee,source.has_attachment,
                   coalesce(
                     nullif(
                       substring(source.attachment_count from '[0-9]+')::integer,
                       0
                     ),
                     nullif(
                       source.raw_json::jsonb->'canonical_fields'->>'attachment_count',
                       ''
                     )::integer,
                     0
                   ) as attachment_count,
                   source.url as attachment,
                   source.split_row_type,source.split_basis,source.remark,
                   coalesce(cell.value,'') as include_in_dynamic,
                   coalesce(nullif(vendor.recognized_vendor_name,''),
                            nullif(source.payee,''),'') as vendor_name,
                   coalesce(override.contract_ids_json,
                            attribution.contract_ids_json,'[]') as contract_ids_json
            from business_flow_projection_leaf_rows leaf
            join lateral (
              select min(scoped.recognized_project_id) as project_id
              from business_flow_projection_leaf_rows scoped
              where scoped.org_id=leaf.org_id
                and scoped.source_key=leaf.source_key
                and scoped.record_key=leaf.record_key
                and scoped.recognized_project_id=any(%s)
                and scoped.is_leaf=true
            ) scope on scope.project_id is not null
            join source_transactions source
              on source.source_key=leaf.source_key
             and source.record_key=leaf.record_key
             and coalesce(source.is_deleted,0)=0
            left join business_vendor_resolution_rows vendor
              on vendor.org_id=leaf.org_id
             and vendor.source_key=leaf.source_key
             and vendor.record_key=leaf.record_key
            left join cell_state cell
              on cell.org_id=leaf.org_id and cell.record_id=leaf.record_id
             and cell.column='include_in_dynamic'
             and coalesce(cell.is_deleted,0)=0
            left join cloud_contract_row_overrides override
              on override.org_id=leaf.org_id and override.row_id=leaf.row_id
             and coalesce(override.is_deleted,0)=0
            left join business_contract_attribution_rows attribution
              on attribution.org_id=leaf.org_id
             and attribution.row_id=leaf.row_id
            where leaf.org_id=%s
            order by scope.project_id,leaf.source_key,
                     leaf.record_key,leaf.row_id
            limit %s
            """,
            (
                list(project_ids),
                org_id,
                _ANALYSIS_INPUT_ROW_LIMIT + 1,
            ),
        )
    )
    if len(flow_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("flow projection exceeds the bounded analysis input")

    contract_rows = list(
        fetchall(
            """
            select contract.id as contract_id,contract.contract_name,
                   contract.vendor_name,contract.contract_amount,
                   contract.signed_date,contract.contracting_method,
                   contract.award_status,
                   contract.project_id as contract_project_id,
                   line.id as line_id,line.project_id as line_project_id,
                   line.scope_cost_code,line.split_amount
            from cloud_contract_ledger contract
            left join cloud_contract_ledger_lines line
              on line.org_id=contract.org_id and line.contract_id=contract.id
             and coalesce(line.is_deleted,0)=0
            where contract.org_id=%s and coalesce(contract.is_deleted,0)=0
              and (
                contract.project_id=any(%s)
                or coalesce(nullif(line.project_id,''),contract.project_id)=any(%s)
              )
            order by contract.id,line.id
            limit %s
            """,
            (
                org_id,
                list(project_ids),
                list(project_ids),
                _ANALYSIS_INPUT_ROW_LIMIT + 1,
            ),
        )
    )
    if len(contract_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("contract ledger exceeds the bounded analysis input")

    entries = {
        _text(row.get("code")): {
            "code": _text(row.get("code")),
            "description": _text(row.get("description")),
            "desc_zh": _text(row.get("desc_zh")),
            "scope_en": _text(row.get("scope_en")),
            "scope_zh": _text(row.get("scope_zh")),
            "level": _int(row.get("level")) or code_level(_text(row.get("code"))),
            "sort_index": _int(row.get("sort_index")),
        }
        for row in cost_code_rows
        if _text(row.get("code"))
    }
    for row in flow_rows:
        raw_code = _text(row.get("recognized_cost_code") or row.get("cost_code"))
        description = _text(row.get("recognized_cost_code_desc"))
        if raw_code and raw_code not in entries and description:
            entries[raw_code] = {
                "code": raw_code,
                "description": description,
                "desc_zh": "",
                "scope_en": "",
                "scope_zh": "",
                "level": code_level(raw_code),
                "sort_index": _ANALYSIS_INPUT_ROW_LIMIT,
            }
    facts = _financial_facts_by_code(
        project_rows,
        project_ids=project_ids,
        entries=entries,
        expected_revision=project_rollup_revision,
    )
    normalized_flows: list[dict[str, Any]] = []
    for raw_row in flow_rows:
        row = dict(raw_row)
        raw_code = _text(row.get("recognized_cost_code") or row.get("cost_code"))
        row["scope_cost_code"] = _scope_cost_code(raw_code, entries)
        row["flow_cost_code"] = raw_code
        row["contract_ids"] = _contract_ids(row.get("contract_ids_json"))
        normalized_flows.append(row)
    contract_displays = _contract_display_by_code(
        contract_rows,
        cost_code_rows=cost_code_rows,
        flow_rows=normalized_flows,
        project_ids=project_ids,
    )
    return {
        "entries": entries,
        "facts": facts,
        "flows": normalized_flows,
        "contract_displays": contract_displays,
    }


def _financial_facts_by_code(
    project_rows: Sequence[Mapping[str, Any]],
    *,
    project_ids: tuple[str, ...],
    entries: Mapping[str, Mapping[str, Any]],
    expected_revision: int,
) -> dict[str, dict[str, Any]]:
    numeric_fields = (
        "own_budget_amount",
        "own_incurred_amount",
        "own_paid_amount",
        "own_contract_amount",
        "budget_amount",
        "incurred_amount",
        "paid_amount",
        "contract_amount",
        "dynamic_amount",
        "row_count",
    )
    optional_fields = ("pending_amount", "budget_overrun", "budget_surplus")
    required = {
        "cost_code",
        "level",
        *numeric_fields,
        *optional_fields,
    }
    out: dict[str, dict[str, Any]] = {}
    seen_projects: set[str] = set()
    for project_row in project_rows:
        project_id = _text(project_row.get("project_id"))
        if project_id not in project_ids or project_id in seen_projects:
            raise ReadModelUnavailable("project rollup scope is ambiguous")
        seen_projects.add(project_id)
        if _int(project_row.get("output_revision")) != expected_revision:
            raise ReadModelUnavailable("project rollup row revision is stale")
        values = _json_object(project_row.get("values"))
        if values.get("financial_authority_profile") != "calculation_2_2_0_p1":
            raise ReadModelUnavailable("project rollup P1 financial profile is missing")
        if not _text(values.get("budget_version_id")):
            raise ReadModelUnavailable("project rollup current budget binding is missing")
        by_code = values.get("financial_by_cost_code")
        if not isinstance(by_code, list) or not by_code:
            raise ReadModelUnavailable("project rollup cost-code financial facts are missing")
        for raw_fact in by_code:
            if not isinstance(raw_fact, Mapping) or not required.issubset(raw_fact):
                raise ReadModelUnavailable("project rollup cost-code fact is incomplete")
            raw_code = _text(raw_fact.get("cost_code"))
            code = _scope_cost_code(raw_code, entries)
            fact = out.setdefault(
                code,
                {
                    "cost_code": code,
                    "level": (
                        1
                        if code == "(unrecognized)"
                        else (_int(entries.get(code, {}).get("level")) or code_level(code))
                    ),
                    **{field: 0.0 for field in numeric_fields},
                    **{field: None for field in optional_fields},
                },
            )
            for field in numeric_fields:
                fact[field] = round(
                    _to_float(fact.get(field)) + _to_float(raw_fact.get(field)),
                    2,
                )
            for field in optional_fields:
                value = raw_fact.get(field)
                if value is not None:
                    fact[field] = round(
                        _to_float(fact.get(field)) + _to_float(value),
                        2,
                    )
    if seen_projects != set(project_ids):
        raise ReadModelUnavailable("project rollup scope is incomplete")
    return out


def _build_cost_code_rows(scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries = dict(scope.get("entries") or {})
    facts = dict(scope.get("facts") or {})
    flows = [dict(row) for row in scope.get("flows") or ()]
    contract_displays = dict(scope.get("contract_displays") or {})
    flows_by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in flows:
        flows_by_code[_text(row.get("scope_cost_code"))].append(row)
    codes = sorted(facts, key=lambda code: _cost_code_sort_key(code, entries))
    rows: list[dict[str, Any]] = []
    for index, code in enumerate(codes):
        fact = facts[code]
        entry = entries.get(code, {})
        unmatched = code == "(unrecognized)"
        display_code = "" if unmatched else code
        header_key = f"scope:{display_code or '__unmatched__'}"
        merge_group = f"cc-{display_code or '__unmatched__'}"
        outline_level = 1 if unmatched else (_int(fact.get("level")) or 3)
        parent_code = next(
            (ancestor for ancestor in code_ancestors(code) if ancestor in facts),
            "",
        )
        parent_row_key = f"scope:{parent_code}" if parent_code else ""
        budget_span = f"bgcc-{display_code or '__unmatched__'}"
        rollup_codes = {
            candidate
            for candidate in codes
            if candidate == code or code in code_ancestors(candidate)
        }
        rollup_flows = [
            flow
            for candidate in rollup_codes
            for flow in flows_by_code.get(candidate, ())
        ]
        contract = contract_displays.get(
            code,
            {"names": "", "amount": "", "commitment": 0.0},
        )
        level = _int(fact.get("level"))
        footer_pending = (
            _to_float(fact.get("pending_amount")) if level == 2 else 0.0
        )
        footer_overrun = (
            _to_float(fact.get("budget_overrun")) if level == 2 else 0.0
        )
        footer_surplus = (
            _to_float(fact.get("budget_surplus")) if level == 2 else 0.0
        )
        footer_incurred = _to_float(fact.get("own_incurred_amount"))
        common = {
            "row_kind": "header",
            "parent_row_key": parent_row_key,
            "row_id": f"cc-{display_code or '__unmatched__'}",
            "level": 0,
            "cost_code_level": outline_level,
            "is_group": True,
            "merge_group": merge_group,
            "shared_columns": sorted(COST_CODE_SHARED_COLUMNS),
            "span_overrides": {
                field: budget_span for field in sorted(COST_CODE_BUDGET_SPAN_FIELDS)
            },
            "default_collapsed": False,
            "scope_cost_code": display_code,
            "cost_code_description": _text(entry.get("description")),
            "cost_code_description_zh": _text(entry.get("desc_zh")),
            "bg_amount": _fmt_amount(fact.get("budget_amount")),
            "subject_dynamic_cost": _fmt_amount(fact.get("dynamic_amount")),
            "subject_incurred_dynamic_cost": _fmt_amount(
                fact.get("incurred_amount")
            ),
            "subject_unincurred_dynamic_cost": _fmt_optional_amount(
                fact.get("pending_amount")
            ),
            "subject_budget_overrun": _fmt_optional_amount(
                fact.get("budget_overrun")
            ),
            "subject_budget_surplus": _fmt_optional_amount(
                fact.get("budget_surplus")
            ),
            "subject_contract_names": _text(contract.get("names")),
            "subject_contract_amount": _text(contract.get("amount")),
            "subject_contract_commitment": _to_float(
                fact.get("own_contract_amount")
            ),
            "footer_own": {
                "bg_amount": _to_float(fact.get("own_budget_amount")),
                "subject_incurred_dynamic_cost": footer_incurred,
                "subject_unincurred_dynamic_cost": footer_pending,
                "subject_dynamic_cost": round(footer_incurred + footer_pending, 2),
                "subject_budget_overrun": footer_overrun,
                "subject_budget_surplus": footer_surplus,
                "subject_contract_amount": _to_float(
                    fact.get("own_contract_amount")
                ),
            },
            "flow_count": len(flows_by_code.get(code, ())),
            "flow_amount": _fmt_amount(_unique_flow_amount(rollup_flows)),
            "split_amount": _fmt_amount(
                sum(_to_float(flow.get("split_amount")) for flow in rollup_flows)
            ),
            "source_key": "",
            "record_key": "",
            "record_id": -1,
            "project_id": "",
            "project_name": "",
            "recognized_project_name": "",
            "request_no": "",
            "flow_type": "",
            "flow_status": "",
            "vendor_name": "",
            "recognized_vendor_name": "",
            "flow_reason": "",
            "flow_details": "",
            "flow_cost_code": "",
            "recognized_cost_code": "",
            "include_in_dynamic": "",
            "payer": "",
            "attachment": "",
            "split_row_type": "",
            "split_basis": "",
            "remark": "",
            "contract_ids": [],
        }
        prefix = f"{index:08d}"
        rows.append(
            {
                "_sort_key": f"{prefix}:0",
                "row_key": header_key,
                "section": "unmatched_scope" if unmatched else "confirmed",
                "group_key": display_code or "__unmatched__",
                "values": common,
            }
        )
        for detail_index, flow in enumerate(
            sorted(
                flows_by_code.get(code, ()),
                key=lambda item: (
                    _int(item.get("source_row")),
                    _int(item.get("sort_order")),
                    _text(item.get("source_key")),
                    _text(item.get("record_key")),
                    _text(item.get("row_id")),
                ),
            )
        ):
            detail_values = {
                **common,
                "row_kind": "detail",
                "parent_row_key": header_key,
                "level": _int(flow.get("level")),
                "cost_code_level": 4,
                "is_group": False,
                "shared_columns": sorted(
                    COST_CODE_SHARED_COLUMNS
                    | (
                        COST_CODE_SOURCE_SHARED_COLUMNS
                        if _int(flow.get("level")) == 3
                        else frozenset()
                    )
                ),
                "subject_contract_commitment": 0.0,
                "footer_own": {},
                "bg_amount": "",
                "flow_count": 1,
                "flow_amount": _text(flow.get("flow_amount")),
                "split_amount": _fmt_amount(flow.get("split_amount")),
                "source_key": _text(flow.get("source_key")),
                "record_key": _text(flow.get("record_key")),
                "row_id": _text(flow.get("row_id")),
                "record_id": _int(flow.get("record_id")),
                "project_id": _text(flow.get("project_id")),
                "project_name": _text(flow.get("project_name")),
                "recognized_project_name": _text(
                    flow.get("recognized_project_name") or flow.get("project_name")
                ),
                "request_no": _text(flow.get("request_no")),
                "flow_type": _text(flow.get("flow_type")),
                "flow_status": _text(flow.get("flow_status")),
                "vendor_name": _text(flow.get("vendor_name")),
                "recognized_vendor_name": _text(flow.get("vendor_name")),
                "flow_reason": _text(flow.get("flow_reason")),
                "flow_details": _text(flow.get("flow_details")),
                "flow_project": _text(flow.get("flow_project")),
                "flow_cost_code": _text(flow.get("flow_cost_code")),
                "recognized_cost_code": _text(flow.get("recognized_cost_code")),
                "recognized_cost_code_desc": _text(
                    flow.get("recognized_cost_code_desc")
                ),
                "include_in_dynamic": _text(flow.get("include_in_dynamic")),
                "payer": _text(flow.get("payer")),
                "payee": _text(flow.get("payee")),
                "has_attachment": flow.get("has_attachment"),
                "attachment_count": _int(flow.get("attachment_count")),
                "attachment": _text(flow.get("attachment")),
                "split_row_type": _text(flow.get("split_row_type")),
                "split_basis": _text(flow.get("split_basis")),
                "remark": _text(flow.get("remark")),
                "contract_ids": list(flow.get("contract_ids") or ()),
            }
            stable = ":".join(
                (
                    detail_values["source_key"],
                    detail_values["record_key"],
                    detail_values["row_id"],
                )
            )
            rows.append(
                {
                    "_sort_key": f"{prefix}:1:{detail_index:08d}:{stable}",
                    "row_key": f"detail:{stable}",
                    "section": "unmatched_scope" if unmatched else "confirmed",
                    "group_key": display_code or "__unmatched__",
                    "values": detail_values,
                }
            )
    return rows


def _build_fee_category_rows(scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries = dict(scope.get("entries") or {})
    facts = dict(scope.get("facts") or {})
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for code, fact in facts.items():
        if not any(
            _to_float(fact.get(field))
            for field in (
                "own_budget_amount",
                "own_incurred_amount",
            )
        ):
            continue
        entry = entries.get(code, {})
        category = classify_fee_category(
            "" if code == "(unrecognized)" else code,
            _text(entry.get("description")),
            fact.get("own_contract_amount"),
        )
        buckets[category].append(fact)

    rows: list[dict[str, Any]] = []
    for category_index, category in enumerate(FEE_CATEGORIES):
        code_facts = sorted(
            buckets.get(category, ()),
            key=lambda fact: _cost_code_sort_key(
                _text(fact.get("cost_code")),
                entries,
            ),
        )
        if not code_facts:
            continue
        budget = round(
            sum(_to_float(fact.get("own_budget_amount")) for fact in code_facts),
            2,
        )
        incurred = round(
            sum(_to_float(fact.get("own_incurred_amount")) for fact in code_facts),
            2,
        )
        pending, overrun, surplus = compute_three_cols(
            incurred,
            budget,
            has_budget=bool(budget),
        )
        dynamic = round(incurred + (pending if pending is not None else 0.0), 2)
        header_key = f"fee:{category}"
        prefix = f"{category_index:02d}"
        header_values = {
            "row_kind": "header",
            "parent_row_key": "",
            "row_id": f"fee-{category}",
            "record_id": -1,
            "level": 0,
            "cost_code_level": 1,
            "is_group": True,
            "merge_group": header_key,
            "shared_columns": ["fee_category"],
            "span_overrides": {},
            "default_collapsed": False,
            "footer_own": {},
            "source_key": "",
            "record_key": "",
            "fee_category": category,
            "scope_cost_code": "",
            "cost_code_description": "",
            "cost_code_description_zh": "",
            "fee_budget_amount": _fmt_amount(budget),
            "fee_incurred_dynamic_cost": _fmt_amount(incurred),
            "fee_unincurred_dynamic_cost": _fmt_optional_amount(pending),
            "fee_dynamic_cost": _fmt_amount(dynamic),
            "fee_budget_overrun": _fmt_optional_amount(overrun),
            "fee_budget_surplus": _fmt_optional_amount(surplus),
        }
        rows.append(
            {
                "_sort_key": f"{prefix}:0",
                "row_key": header_key,
                "section": "confirmed",
                "group_key": category,
                "values": header_values,
            }
        )
        for detail_index, fact in enumerate(code_facts):
            code = _text(fact.get("cost_code"))
            entry = entries.get(code, {})
            display_code = "" if code == "(unrecognized)" else code
            values = {
                **header_values,
                "row_kind": "detail",
                "parent_row_key": header_key,
                "row_id": f"fee-{category}-{display_code or '__unmatched__'}",
                "cost_code_level": 2,
                "is_group": False,
                "merge_group": header_key,
                "scope_cost_code": display_code,
                "cost_code_description": _text(entry.get("description")),
                "cost_code_description_zh": _text(entry.get("desc_zh")),
                "fee_budget_amount": _fmt_amount(
                    fact.get("own_budget_amount")
                ),
                "fee_incurred_dynamic_cost": _fmt_amount(
                    fact.get("own_incurred_amount")
                ),
                "fee_unincurred_dynamic_cost": _fmt_optional_amount(
                    fact.get("pending_amount")
                ),
                "fee_dynamic_cost": _fmt_amount(fact.get("dynamic_amount")),
                "fee_budget_overrun": _fmt_optional_amount(
                    fact.get("budget_overrun")
                ),
                "fee_budget_surplus": _fmt_optional_amount(
                    fact.get("budget_surplus")
                ),
            }
            rows.append(
                {
                    "_sort_key": f"{prefix}:1:{detail_index:08d}:{display_code}",
                    "row_key": f"fee:{category}:scope:{display_code or '__unmatched__'}",
                    "section": (
                        "unmatched_scope" if not display_code else "confirmed"
                    ),
                    "group_key": category,
                    "values": values,
                }
            )
    return rows


def _contract_display_by_code(
    contract_rows: Sequence[Mapping[str, Any]],
    *,
    cost_code_rows: Sequence[Mapping[str, Any]],
    flow_rows: Sequence[Mapping[str, Any]],
    project_ids: tuple[str, ...],
) -> dict[str, dict[str, Any]]:
    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.services.contract_index import ContractIndex, _dedup_ledger_contracts
    from costflow.services.contract_matching import LedgerContract

    index = CostCodeIndex(
        [
            CostCodeEntry(
                code=_text(row.get("code")),
                description=_text(row.get("description")),
                desc_zh=_text(row.get("desc_zh")),
                scope_en=_text(row.get("scope_en")),
                scope_zh=_text(row.get("scope_zh")),
                level=_int(row.get("level")) or 3,
                sort_index=_int(row.get("sort_index")),
            )
            for row in cost_code_rows
            if _text(row.get("code"))
        ]
    )
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for row in contract_rows:
        contract_id = _text(row.get("contract_id"))
        project_id = _text(
            row.get("line_project_id") or row.get("contract_project_id")
        )
        if not contract_id or project_id not in project_ids:
            continue
        contract = grouped.setdefault(
            (contract_id, project_id),
            {
                "contract_id": contract_id,
                "name": _text(row.get("contract_name")),
                "vendor": _text(row.get("vendor_name")),
                "project": project_id,
                "amount": _to_float(row.get("contract_amount")),
                "signed_date": _text(row.get("signed_date")),
                "contract_method": _text(row.get("contracting_method")),
                "award_status": _text(row.get("award_status")),
                "lines": [],
            },
        )
        if row.get("line_id") is not None:
            contract["lines"].append(
                (
                    _text(row.get("scope_cost_code")),
                    _to_float(row.get("split_amount")),
                )
            )
    contracts = _dedup_ledger_contracts(
        [LedgerContract(**contract) for contract in grouped.values()]
    )
    recognized = ContractIndex.build(contracts, index, None).recognized
    metadata = {
        (
            _text(getattr(contract, "contract_id", "")),
            _text(getattr(contract, "project", "")).casefold(),
        ): contract
        for contract in contracts
    }
    allocations: dict[tuple[str, str], dict[str, Any]] = {}
    for item in recognized:
        if not item.signed or not item.leaf_code:
            continue
        key = (item.contract_id, item.leaf_code)
        contract = metadata.get((item.contract_id, _text(item.project).casefold()))
        if contract is None:
            raise ReadModelUnavailable("recognized contract metadata is incomplete")
        fact = allocations.setdefault(
            key,
            {
                "contract_id": item.contract_id,
                "name": item.name,
                "vendor": _text(getattr(contract, "vendor", "")),
                "contract_method": _text(
                    getattr(contract, "contract_method", "")
                ),
                "total_amount": _to_float(getattr(contract, "amount", 0)),
                "commitment": 0.0,
                "paid": 0.0,
                "leaf_code": item.leaf_code,
            },
        )
        fact["commitment"] = round(
            _to_float(fact.get("commitment")) + _to_float(item.commitment),
            2,
        )
    paid_by_contract_code: dict[tuple[str, str], float] = {}
    for flow in flow_rows:
        contract_ids = tuple(flow.get("contract_ids") or ())
        if len(contract_ids) > 1:
            raise ReadModelUnavailable(
                "a flow leaf has ambiguous authoritative contract attribution"
            )
        if not contract_ids:
            continue
        code = _text(flow.get("scope_cost_code"))
        key = (contract_ids[0], code)
        paid_by_contract_code[key] = round(
            paid_by_contract_code.get(key, 0.0)
            + _to_float(flow.get("split_amount")),
            2,
        )

    codes = {
        fact["leaf_code"]
        for fact in allocations.values()
    }
    for code in list(codes):
        codes.update(code_ancestors(code))
    out: dict[str, dict[str, Any]] = {}
    for code in codes:
        selected: dict[str, dict[str, Any]] = {}
        for fact in sorted(
            allocations.values(),
            key=lambda item: (_text(item.get("contract_id")), _text(item.get("leaf_code"))),
        ):
            leaf_code = _text(fact.get("leaf_code"))
            if code != leaf_code and code not in code_ancestors(leaf_code):
                continue
            item = selected.setdefault(
                _text(fact.get("contract_id")),
                {
                    **fact,
                    "commitment": 0.0,
                    "paid": 0.0,
                },
            )
            item["commitment"] = round(
                _to_float(item.get("commitment"))
                + _to_float(fact.get("commitment")),
                2,
            )
        for contract_id, item in selected.items():
            item["paid"] = round(
                sum(
                    amount
                    for (paid_contract_id, paid_code), amount in paid_by_contract_code.items()
                    if paid_contract_id == contract_id
                    and (paid_code == code or code in code_ancestors(paid_code))
                ),
                2,
            )
        deduped = list(selected.values())
        commitment = round(
            sum(_to_float(item.get("commitment")) for item in deduped),
            2,
        )
        paid = round(sum(_to_float(item.get("paid")) for item in deduped), 2)
        if code_level(code) == 1 and deduped:
            names = f"{len(deduped)} 份合同"
            amount = f"{_fmt_amount(commitment)} / {_format_amount_or_dash(paid)}"
        else:
            names = "\n".join(_format_contract_scope_line(item) for item in deduped)
            amount = "\n".join(
                f"{_fmt_amount(item.get('commitment'))} / "
                f"{_format_amount_or_dash(_to_float(item.get('paid')))}"
                for item in deduped
            )
        out[code] = {
            "names": names,
            "amount": amount,
            "commitment": commitment,
        }
    return out


def _scope_cost_code(
    raw_code: str,
    entries: Mapping[str, Mapping[str, Any]],
) -> str:
    unmatched = ""
    for token in _text(raw_code).split("|"):
        clean = token.strip()
        if clean in entries:
            return clean
        if clean and not unmatched:
            unmatched = clean
    return unmatched or "(unrecognized)"


def _cost_code_sort_key(
    code: str,
    entries: Mapping[str, Mapping[str, Any]],
) -> tuple[int, int, str]:
    if code == "(unrecognized)":
        return (1, _ANALYSIS_INPUT_ROW_LIMIT, code)
    entry = entries.get(code, {})
    return (0, _int(entry.get("sort_index")), code)


def _contract_ids(value: Any) -> list[str]:
    raw = value
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except json.JSONDecodeError as exc:
            raise ReadModelUnavailable("contract attribution JSON is malformed") from exc
    if not isinstance(raw, list):
        raise ReadModelUnavailable("contract attribution is malformed")
    return list(dict.fromkeys(_text(item) for item in raw if _text(item)))


def _unique_flow_amount(rows: Sequence[Mapping[str, Any]]) -> float:
    seen: set[tuple[str, str]] = set()
    amount = 0.0
    for row in rows:
        key = (_text(row.get("source_key")), _text(row.get("record_key")))
        if key in seen:
            continue
        seen.add(key)
        amount += _to_float(row.get("flow_amount"))
    return round(amount, 2)


def _fmt_amount(value: Any) -> str:
    number = _to_float(value)
    return "" if not number else f"{number:,.2f}"


def _fmt_optional_amount(value: Any) -> str:
    return "" if value is None else _fmt_amount(value)


def _format_amount_or_dash(value: float) -> str:
    return _fmt_amount(value) if value else "—"


def _format_contract_scope_line(contract: Mapping[str, Any]) -> str:
    line = _text(contract.get("name")) or "(未命名合同)"
    if _to_float(contract.get("total_amount")):
        line += f"　　合同金额 {_fmt_amount(contract.get('total_amount'))}"
    details: list[str] = []
    if _text(contract.get("vendor")):
        details.append(f"供应商 {_text(contract.get('vendor'))}")
    if _text(contract.get("contract_method")):
        details.append(f"承包方式 {_text(contract.get('contract_method'))}")
    return line + ("\n" + "　".join(details) if details else "")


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
                 sum(split_amount) as split_amount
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
            "split_amount": round(_to_float(row.get("split_amount")), 2),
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
        left join cell_state cell on cell.org_id=leaf.org_id
          and cell.record_id=leaf.record_id and cell.column='include_in_dynamic'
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
        """select parent.project_id,parent.cost_code,payment.amount,
          payment.paid_at as pay_date,parent.project_name
        from cloud_off_process_payments payment
        join cloud_off_process_cost parent
          on parent.org_id=payment.org_id
         and parent.off_process_cost_id=payment.off_process_cost_id
        where payment.org_id=%s
          and coalesce(payment.is_deleted,0)=0
          and coalesce(parent.is_deleted,0)=0
          and parent.project_id=any(%s)
          and lower(coalesce(parent.include_in_dynamic,'')) not in
              ('no','false','0','否')""",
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
    return p1_effective_in_dynamic(
        row.get("flow_type"),
        row.get("status"),
        row.get("dynamic_override"),
    )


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


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ReadModelUnavailable("authoritative JSON object is malformed") from exc
        if isinstance(parsed, dict):
            return parsed
    raise ReadModelUnavailable("authoritative JSON object is missing")
