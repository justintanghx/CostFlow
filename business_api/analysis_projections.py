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
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import date, datetime, timedelta
from typing import Any

from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from costflow.cost_rollup import code_level
from costflow.services.contract_source_records import source_contract_packet_from_raw
from costflow.services.project_fact_views import (
    _attributed_contract_display as _attributed_contract_display,
)
from costflow.services.project_fact_views import (
    _build_cost_code_rows as _build_cost_code_rows,
)
from costflow.services.project_fact_views import (
    _build_empty_flow_cost_code_rows as _build_empty_flow_cost_code_rows,
)
from costflow.services.project_fact_views import (
    _build_empty_flow_fee_category_rows as _build_empty_flow_fee_category_rows,
)
from costflow.services.project_fact_views import (
    _build_fee_category_rows as _build_fee_category_rows,
)
from costflow.services.project_fact_views import (
    _cost_code_parent_key as _cost_code_parent_key,
)
from costflow.services.project_fact_views import (
    _cost_code_sort_key as _cost_code_sort_key,
)
from costflow.services.project_fact_views import (
    _cost_code_source_values as _cost_code_source_values,
)
from costflow.services.project_fact_views import (
    _display_text as _display_text,
)
from costflow.services.project_fact_views import (
    _empty_cost_code_source_values as _empty_cost_code_source_values,
)
from costflow.services.project_fact_views import (
    _financial_facts_by_code as _financial_facts_by_code,
)
from costflow.services.project_fact_views import (
    _fmt_amount as _fmt_amount,
)
from costflow.services.project_fact_views import (
    _fmt_optional_amount as _fmt_optional_amount,
)
from costflow.services.project_fact_views import (
    _grid_row_presentation_values as _grid_row_presentation_values,
)
from costflow.services.project_fact_views import (
    _int as _int,
)
from costflow.services.project_fact_views import (
    _legacy_fee_leaf_note as _legacy_fee_leaf_note,
)
from costflow.services.project_fact_views import (
    _p1_presenter_rows as _p1_presenter_rows,
)
from costflow.services.project_fact_views import (
    _scope_cost_code as _scope_cost_code,
)
from costflow.services.project_fact_views import (
    _string_values as _string_values,
)
from costflow.services.project_fact_views import (
    _supplier_row as _supplier_row,
)
from costflow.services.project_fact_views import (
    _text as _text,
)
from costflow.services.project_fact_views import (
    _to_float as _to_float,
)
from costflow.services.project_fact_views import (
    build_contract_displays,
    normalize_project_flow_input,
    project_contract_entries,
)

from .cache_memory import retained_payload_bytes
from .canonical_cost_facts import canonical_flow_cost_facts_cte, effective_contract_ids_sql
from .project_grouping import project_directory_sql, project_group_sql
from .read_models import InvalidReadModelCursor, ReadModelUnavailable

ANALYSIS_VIEW_KEYS = frozenset({"cost_code", "fee_category", "metrics", "supplier", "payment", "cost_summary_detail"})
SCHEMA_VERSION = "analysis_projection.v2"
_ANALYSIS_INPUT_ROW_LIMIT = 100_000
_SUPPLIER_CURSOR_ORDER_VERSION = "supplier_cursor_order.v2"
_LEGACY_UNCATEGORIZED_COST_CODE = "(未分类)"
_LEGACY_UNRECOGNIZED_PAYMENT_CODE = "(未识别)"

QueryRunner = Callable[[str, tuple[Any, ...]], Sequence[Mapping[str, Any]]]
AnalysisRowsCacheKey = tuple[str, str, str, str]


class RevisionBoundAnalysisRowsCache:
    """Small derived-row cache keyed by exact authority revision and scope."""

    def __init__(
        self,
        *,
        max_entries: int = 4,
        max_rows: int = 120_000,
        max_bytes: int = 64 * 1024 * 1024,
        max_constructions: int = 2,
        max_pending: int = 16,
        wait_seconds: float = 30.0,
    ) -> None:
        self._max_entries = max(1, int(max_entries))
        self._max_rows = max(1, int(max_rows))
        self._row_count = 0
        self._max_bytes = max(1, int(max_bytes))
        self._byte_count = 0
        self._sizes: dict[AnalysisRowsCacheKey, int] = {}
        self._generation = 0
        self._pending: dict[tuple[int, AnalysisRowsCacheKey], Future] = {}
        self._max_pending = max(1, int(max_pending))
        self._construction_slots = threading.BoundedSemaphore(max(1, max_constructions))
        self._wait_seconds = max(0.01, float(wait_seconds))
        self._entries: OrderedDict[AnalysisRowsCacheKey, tuple[dict[str, Any], ...]] = OrderedDict()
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
            generation = self._generation
            pending_key = (generation, key)
            pending = self._pending.get(pending_key)
            owner = pending is None
            if owner:
                if len(self._pending) >= self._max_pending:
                    raise ReadModelUnavailable("analysis request capacity is busy; retry")
                pending = Future()
                self._pending[pending_key] = pending
        if not owner:
            try:
                return pending.result(timeout=self._wait_seconds)
            except FutureTimeout as exc:
                raise ReadModelUnavailable("analysis read is busy; retry the same revision") from exc
        acquired = False
        try:
            acquired = self._construction_slots.acquire(timeout=self._wait_seconds)
            if not acquired:
                raise ReadModelUnavailable("analysis construction capacity is busy; retry")
            loaded = tuple(dict(row) for row in loader())
            size = retained_payload_bytes(loaded, ceiling=self._max_bytes)
            with self._lock:
                if (
                    generation == self._generation
                    and len(loaded) <= self._max_rows
                    and size <= self._max_bytes
                ):
                    self._entries[key] = loaded
                    self._sizes[key] = size
                    self._row_count += len(loaded)
                    self._byte_count += size
                    while (
                        len(self._entries) > self._max_entries
                        or self._row_count > self._max_rows
                        or self._byte_count > self._max_bytes
                    ):
                        discarded_key, discarded = self._entries.popitem(last=False)
                        self._row_count -= len(discarded)
                        self._byte_count -= self._sizes.pop(discarded_key)
            pending.set_result(loaded)
            return loaded
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._pending.pop(pending_key, None)
            if acquired:
                self._construction_slots.release()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._row_count = 0
            self._sizes.clear()
            self._byte_count = 0
            self._generation += 1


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
        _text((row.get("values") or {}).get("project_id")): dict(row.get("values") or {})
        for row in project_info.get("rows") or ()
        if isinstance(row, Mapping) and _text((row.get("values") or {}).get("project_id"))
    }
    names = {
        _text(key): _text(value)
        for key, value in dict(payment.get("project_names") or {}).items()
        if _text(key)
    }
    projects = [
        project_id for project_id in project_ids if project_id in names or project_id in profiles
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
            "semantic_contract_version": "system_identity.v1",
            "building": dict(empty_table),
            "benchmark": dict(empty_table),
            "contract": dict(empty_table),
            "available_benchmarks": [],
            "available_benchmark_keys": [],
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
            "cost_owner": _text(profiles.get(project_id, {}).get("project_cost_owner")),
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
        dictionary=desc_by_code,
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
    available_benchmark_keys = cost_logic.available_area_types(
        [profiles[project_id] for project_id in projects if project_id in profiles]
    )
    return {
        "schema_version": "metrics_widget.v1",
        "semantic_contract_version": "system_identity.v1",
        "building": _serialize_metric_table(building),
        "benchmark": _serialize_metric_table(benchmark),
        "contract": _serialize_metric_table(contract),
        "available_benchmarks": [
            cost_logic.area_type_legacy_label(value) for value in available_benchmark_keys
        ],
        "available_benchmark_keys": available_benchmark_keys,
    }


def _metrics_contract_inputs(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    dictionary=(),
) -> list[dict[str, Any]]:
    rows = fetchall(
        """select contract.id,contract.contract_name,
          coalesce(override_vendor.vendor_name,imported_vendor.vendor_name,
                   contract.vendor_name) as vendor_name,
          contract.contract_amount,contract.signed_date,contract.remark,contract.award_status,
          contract.vendor_id,contract.raw_json as contract_raw_json,
          contract.project_id as contract_project_id,
          line.id as line_id,line.scope_cost_code,line.split_amount,
          line.raw_json as line_raw_json,
          coalesce(nullif(line.project_id,''),contract.project_id) as line_project_id
        from cloud_contract_ledger contract
        left join cloud_contract_ledger_lines line
          on line.org_id=contract.org_id and line.contract_id=contract.id
         and coalesce(line.is_deleted,0)=0
        left join cloud_custom_cell_values vendor_override
          on vendor_override.org_id=contract.org_id
         and vendor_override.view_key='contract_ledger'
         and vendor_override.row_key=contract.id
         and vendor_override.column_key='recognized_vendor_id'
         and coalesce(vendor_override.is_deleted,0)=0
        left join cloud_vendor_master override_vendor
          on override_vendor.org_id=contract.org_id
         and override_vendor.vendor_id=vendor_override.value
         and coalesce(override_vendor.is_deleted,0)=0
        left join cloud_vendor_master imported_vendor
          on imported_vendor.org_id=contract.org_id
         and imported_vendor.vendor_id=contract.vendor_id
         and coalesce(imported_vendor.is_deleted,0)=0
        where contract.org_id=%s and coalesce(contract.is_deleted,0)=0
          and (contract.project_id=any(%s::text[]) or exists(
            select 1 from cloud_contract_ledger_lines selected_line
            where selected_line.org_id=contract.org_id and selected_line.contract_id=contract.id
              and coalesce(selected_line.is_deleted,0)=0
              and coalesce(nullif(selected_line.project_id,''),contract.project_id)=any(%s::text[])))
        order by contract.created_at,contract.id,line.created_at,line.id limit %s""",
        (org_id, list(project_ids), list(project_ids), _ANALYSIS_INPUT_ROW_LIMIT + 1),
    )
    rows = list(rows)
    if len(rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("metrics contract physical lines exceed bounded analysis input")
    from costflow.services.contract_ledger_split import (
        reconcile_effective_contract_line_amounts,
    )

    by_id: dict[str, dict[str, Any]] = {}
    from costflow.services.contract_source_records import cost_eligible_contract_rows

    physical = reconcile_effective_contract_line_amounts(rows)
    for raw in cost_eligible_contract_rows(physical, dictionary, complete_contract_rows=physical):
        row = dict(raw)
        if _text(row.get("line_project_id") or row.get("contract_project_id")) not in project_ids:
            continue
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
    from costflow.cost_logic import (
        area_type_legacy_label,
        canonical_area_type,
    )
    from costflow.views.metrics_view import metric_column_translation_key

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
    columns = [
        {
            **{field: getattr(column, field) for field in column_fields},
            "label_key": metric_column_translation_key(column.key),
        }
        for column in table.columns
    ]
    rows = []
    for row in table.rows:
        cells = dict(row.cells)
        semantic_cells: dict[str, str] = {}
        for field in ("mx_benchmark", "mc_benchmark"):
            if field not in cells:
                continue
            semantic = canonical_area_type(cells[field])
            if not semantic:
                continue
            semantic_cells[field] = semantic
            cells[field] = area_type_legacy_label(semantic)
        translation_cells: dict[str, str] = {}
        if row.row_id == "__metric_total__" and table.columns:
            first_key = str(table.columns[0].key)
            cells[first_key] = "合计（当前筛选）"
            translation_cells[first_key] = "status.current_filter_total"
        rows.append(
            {
                **{field: getattr(row, field) for field in row_scalar_fields},
                **{
                    field: (cells if field == "cells" else dict(getattr(row, field)))
                    for field in row_mapping_fields
                },
                **{field: sorted(getattr(row, field)) for field in row_set_fields},
                "semantic_cells": semantic_cells,
                "cell_translation_keys": translation_cells,
            }
        )
    legacy_mid_labels: dict[str, list[str]] = {}
    mid_label_semantics: dict[str, dict[str, str]] = {}
    for key, raw_value in table.mid_labels.items():
        value, span_key = raw_value
        area_type_key = "building_area" if str(span_key).endswith("::b") else "living_area"
        legacy_label = area_type_legacy_label(area_type_key)
        legacy_mid_labels[str(key)] = [
            f"{legacy_label} {value}".strip(),
            str(span_key),
        ]
        mid_label_semantics[str(key)] = {
            "area_type_key": area_type_key,
            "value": str(value),
            "span_key": str(span_key),
        }
    return {
        "semantic_contract_version": "system_identity.v1",
        "columns": columns,
        "rows": rows,
        "group_labels": dict(table.group_labels),
        "mid_labels": legacy_mid_labels,
        "mid_label_semantics": mid_label_semantics,
        "project_meta": {str(key): dict(value) for key, value in table.project_meta.items()},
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
    financial_project_ids: tuple[str, ...] | None = None,
    derived_rows_cache: RevisionBoundAnalysisRowsCache | None = None,
    max_limit: int = 250,
) -> dict[str, Any]:
    """Return one authorized, revision-bound keyset page."""
    if view_key not in ANALYSIS_VIEW_KEYS:
        raise ReadModelUnavailable(f"unknown analysis projection {view_key!r}")
    clean_projects = tuple(sorted({_text(item) for item in project_ids if _text(item)}))
    clean_limit = max(1, min(int(limit or 100), max(1, int(max_limit))))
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
    profile = {}
    if view_key == "cost_summary_detail" and len(clean_projects) == 1:
        profiles = fetchall(
            "select main_living_area,main_garage_area,adu_living_area,adu_garage_area,revision "
            "from cloud_project_profile where org_id=%s and project_id=%s and coalesce(is_deleted,0)=0",
            (org_id, clean_projects[0]),
        )
        profile = profiles[0] if profiles else {}
        metadata["component_revisions"]["project_profile"] = _int(profile.get("revision"))
    projection_revision = _projection_revision(view_key, metadata)
    cost_projects = clean_projects if financial_project_ids is None else tuple(sorted(set(financial_project_ids)))
    if cost_projects != clean_projects:
        if view_key not in {"fee_category", "cost_code"} or not cost_projects or not set(cost_projects).issubset(clean_projects):
            raise ReadModelUnavailable("invalid financial scope for analysis projection")
        projection_revision = _canonical_hash({"revision": projection_revision, "cost_projects": cost_projects})[:24]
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
                project_ids=cost_projects,
                cursor_key=cursor_key,
                limit=clean_limit + 1,
                metadata=metadata,
                derived_rows_cache=derived_rows_cache,
                cache_key=(org_id, view_key, projection_revision, scope_hash),
            )
        elif view_key == "cost_summary_detail" and len(clean_projects) == 1:
            from costflow.services.cost_summary_detail import build_cost_summary_detail

            scope = _load_cost_scope(fetchall, org_id=org_id, project_ids=clean_projects, metadata=metadata)
            detail = build_cost_summary_detail(scope, profile)
            for index, row in enumerate(detail):
                sort_key = f"{index:012d}"
                if sort_key > cursor_key:
                    fetched.append({**row, "_sort_key": sort_key})
                    if len(fetched) > clean_limit:
                        break
        elif view_key == "fee_category":
            fetched = _fee_category_rows(
                fetchall,
                org_id=org_id,
                project_ids=cost_projects,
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
                derived_rows_cache=derived_rows_cache,
                cache_key=(org_id, view_key, projection_revision, scope_hash),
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
                derived_rows_cache=derived_rows_cache,
                cache_key=(org_id, view_key, projection_revision, scope_hash),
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
        "source_complete": True,
        "empty_authority_verified": not page and not has_more and not cursor,
    }
    if view_key == "supplier":
        payload["authority"] = {
            "scope": "PROJECTS" if clean_projects else "ORG",
            "membership": "costflow.dynamic_cost.record_in_dynamic",
            "unmatched": "INCLUDE",
            "money": "numeric_decimal_round_half_up_after_aggregation",
        }
    payload["canonical_hash"] = _canonical_hash(payload)
    return payload


def _metadata(
    fetchall: QueryRunner,
    *,
    org_id: str,
    view_key: str,
    project_ids: tuple[str, ...],
    prepared_project_revision: int | None = None,
    transaction_directory=None,
) -> dict[str, Any]:
    if view_key == "supplier":
        rows = fetchall(
            f"""
            select output.output_revision,output.created_at as generated_at,
              output.vendor_resolution_revision,
              (select count(*) from cloud_vendor_master vendor
               where vendor.org_id=%s and coalesce(vendor.is_deleted,0)=0)
               as vendor_master_count,
              (select coalesce(sum(coalesce(vendor.revision,0)),0)
               from cloud_vendor_master vendor
               where vendor.org_id=%s and coalesce(vendor.is_deleted,0)=0)
               as vendor_master_revision_sum,
              (select count(*) from {project_directory_sql()} project
               where project.org_id=%s and project.project_id=any(%s)
                 and coalesce(project.is_deleted,0)=0) as project_count,
              (select coalesce(sum(coalesce(project.revision,0)),0)
               from {project_directory_sql()} project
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
                "vendor_master_revision_sum": _int(row.get("vendor_master_revision_sum")),
                "project_count": _int(row.get("project_count")),
                "project_revision_sum": _int(row.get("project_revision_sum")),
            },
        }
    if view_key == "metrics":
        rows = fetchall(
            f"""
            select output.output_revision, output.created_at as generated_at,
              (select count(*) from {project_directory_sql()} project
               where project.org_id=%s and project.project_id=any(%s)
                 and coalesce(project.is_deleted,0)=0) as project_count,
              (select coalesce(sum(coalesce(project.revision,0)),0)
               from {project_directory_sql()} project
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
            "component_revisions": {
                "flow": revision,
                "project_rollup": _int(row.get("project_rollup_revision")),
            },
        }
    if view_key not in {"cost_code", "fee_category", "cost_summary_detail"}:
        raise ReadModelUnavailable(f"analysis projection {view_key!r} is unavailable")
    directory_prefix, directory_source, directory_params = (
        transaction_directory.query_parts() if transaction_directory is not None
        else ("", project_directory_sql(), ()))
    rows = fetchall(
        f"""{directory_prefix}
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
          (select coalesce(sum(coalesce(override.revision,0)),0)
           from cloud_custom_cell_values override
           where override.org_id=%s
             and override.view_key='contract_ledger'
             and override.column_key='recognized_vendor_id'
             and coalesce(override.is_deleted,0)=0)
             as contract_vendor_override_revision_sum,
          (select count(*) from cloud_cost_code_dict dict
           where dict.org_id=%s and coalesce(dict.is_deleted,0)=0) as cost_code_count,
          (select coalesce(sum(coalesce(dict.revision,0)),0)
           from cloud_cost_code_dict dict
           where dict.org_id=%s and coalesce(dict.is_deleted,0)=0) as cost_code_revision_sum,
          (select count(*) from {directory_source} project
           where project.org_id=%s and project.project_id=any(%s)
             and coalesce(project.is_deleted,0)=0) as project_count,
          (select coalesce(sum(coalesce(project.revision,0)),0)
           from {directory_source} project
           where project.org_id=%s and project.project_id=any(%s)
             and coalesce(project.is_deleted,0)=0) as project_revision_sum,
          (select coalesce(sum(ledger.revision),0) from business_financial_ledgers ledger
           where ledger.org_id=%s and ledger.project_id=any(%s)) as ledger_revision_sum,
          (select coalesce(sum(cost.revision),0) from cloud_off_process_cost cost
           where cost.org_id=%s and cost.project_id=any(%s)) as off_process_revision_sum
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
        directory_params + (
            org_id,
            list(project_ids),
            list(project_ids),
            org_id,
            org_id,
            org_id,
            org_id,
            org_id,
            list(project_ids),
            org_id,
            list(project_ids),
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
    project_rollup_revision = (_int(prepared_project_revision) if prepared_project_revision is not None
                               else _int(row.get("project_rollup_revision")))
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
            "financial_ledger": _int(row.get("ledger_revision_sum")),
            "off_process": _int(row.get("off_process_revision_sum")),
            "contract_revision_sum": _int(row.get("contract_revision_sum")),
            "contract_override_revision_sum": _int(row.get("contract_override_revision_sum")),
            "contract_vendor_override_revision_sum": _int(
                row.get("contract_vendor_override_revision_sum")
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
    return [row for row in rows if not cursor_key or row["_sort_key"] > cursor_key][:limit]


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
    return [row for row in rows if not cursor_key or row["_sort_key"] > cursor_key][:limit]


def read_cost_scope_flow_rows(fetchall: QueryRunner, *, org_id: str,
                              project_ids: tuple[str, ...], leaf_identity=None,
                              include_non_dynamic: bool = False) -> list[dict[str, Any]]:
    """Share the project display input query with exact committed-leaf reads.

    A leaf identity is (source_key, record_key, row_id) and requires one project.
    It narrows canonical inputs and the selection to the edited row's full
    source identity, never just LIMIT. Sibling project membership is read
    separately without deriving every sibling's financial and display fields.
    """
    if leaf_identity is not None and (
        len(project_ids) != 1 or not isinstance(leaf_identity, tuple)
        or len(leaf_identity) != 3 or any(not isinstance(value, str) or not value for value in leaf_identity)
    ):
        raise ReadModelUnavailable("display leaf requires one project and a stable source identity")
    record_scoped = leaf_identity is not None
    project_scoped = len(project_ids) == 1 and not record_scoped
    canonical_parameters = (org_id, list(project_ids), org_id) if project_scoped else (org_id,)
    if record_scoped:
        canonical_parameters = (org_id, [leaf_identity[2]], org_id)
    leaf_parameters = leaf_identity if record_scoped else ()
    dynamic_filter = "" if include_non_dynamic else "and fact.include_in_dynamic='yes'"
    parent_relation = "business_flow_projection_leaf_rows"
    parent_candidates_cte = ""
    if project_scoped:
        # Every recursive edge keeps the original source/record identity. Read
        # its nodes once; retain parents and leaves belonging to other projects.
        parent_relation = "selected_parent_candidates"
        parent_candidates_cte = """
            selected_record_keys as materialized (
              select distinct org_id,source_key,record_key
              from canonical_flow_cost_facts_project_leaves
            ), selected_parent_candidates as materialized (
              select parent.org_id,parent.source_key,parent.record_key,
                     parent.row_id,parent.parent_row_id
              from business_flow_projection_leaf_rows parent
              join selected_record_keys selected
                on selected.org_id=parent.org_id
               and selected.source_key=parent.source_key
               and selected.record_key=parent.record_key
            ),
        """
    scope_ctes = f"""
            {parent_candidates_cte}
            selected_scope_rows as (
              select scoped.org_id,scoped.source_key,scoped.record_key,
                     scoped.row_id,scoped.parent_row_id,
                     scoped.row_id as origin_row_id,
                     {project_group_sql("scoped")} as project_id,
                     scoped.split_amount as selected_split_amount
              from business_flow_projection_leaf_rows scoped
              where scoped.org_id=%s and scoped.is_leaf=true
                and {project_group_sql("scoped")}=any(%s)
              union
              select parent.org_id,parent.source_key,parent.record_key,
                     parent.row_id,parent.parent_row_id,
                     selected.origin_row_id,selected.project_id,
                     selected.selected_split_amount
              from {parent_relation} parent
              join selected_scope_rows selected
                on selected.org_id=parent.org_id
               and selected.source_key=parent.source_key
               and selected.record_key=parent.record_key
               and selected.parent_row_id=parent.row_id
            ), scoped_records as materialized (
              select org_id,source_key,record_key,row_id,
                     min(project_id) as project_id,
                     sum(selected_split_amount) as scoped_split_amount
              from selected_scope_rows
              group by org_id,source_key,record_key,row_id
            )
    """
    fact_from = """from scoped_records scope join canonical_flow_cost_facts fact
              on fact.org_id=scope.org_id and fact.source_key=scope.source_key
             and fact.record_key=scope.record_key and fact.row_id=scope.row_id"""
    project_filter = "and fact.project_id=scope.project_id"
    if record_scoped:
        # The canonical row already carries these identity fields. Do not
        # scan the leaf table again solely to join that same row back to it.
        scope_ctes = """scoped_records as materialized (
            select * from canonical_flow_cost_facts
            where org_id=%s and project_id=any(%s)
              and source_key=%s and record_key=%s and row_id=%s
        )"""
        fact_from = "from scoped_records fact"
        project_filter = ""
    flow_rows = list(
        fetchall(
            f"""
            with recursive {canonical_flow_cost_facts_cte(project_scoped=project_scoped, materialized=project_scoped or record_scoped, row_scoped=record_scoped)},
            {scope_ctes}
            select fact.project_id,
                   fact.source_key,fact.record_key,fact.record_id,fact.row_id,
                   array(
                     -- Read one record before sorting its project names.  Without
                     -- this boundary the planner can use the project-order index
                     -- with no project predicate for every displayed leaf.
                     with record_projects as materialized (
                       select {project_group_sql("sibling")} as recognized_project_id
                       from business_flow_projection_leaf_rows sibling
                       where sibling.org_id=fact.org_id
                         and sibling.source_key=fact.source_key
                         and sibling.record_key=fact.record_key
                         and sibling.is_leaf=true
                         and {project_group_sql("sibling")} is not null
                     )
                     select distinct recognized_project_id from record_projects
                     order by recognized_project_id
                   ) as record_project_ids,
                   fact.parent_row_id,fact.level,fact.sort_order,
                   fact.recognized_project_id,
                   fact.recognized_project_state,
                   fact.recognized_project_name,
                   fact.recognized_cost_code,fact.recognized_cost_code_desc,
                   fact.recognized_cost_code_state,
                   fact.split_cost_code as cost_code,
                   fact.split_amount,
                   fact.projection_split_basis,
                   fact.warning_flags,fact.is_user_modified,
                   fact.output_revision,fact.flow_project as project_name,
                   coalesce(manual.revision,fact.output_revision,0) as row_revision,
                   fact.source_row,fact.flow_amount,fact.request_no,
                   fact.flow_type,fact.flow_status,
                   fact.cost_code as payment_cost_code,
                   fact.include_in_dynamic_override as payment_dynamic_override,
                   fact.flow_reason,fact.flow_details,
                   fact.flow_project,fact.flow_cost_code,
                   fact.payer,fact.payee,fact.has_attachment,
                   coalesce(
                     nullif(
                       substring(fact.attachment_count from '[0-9]+')::integer,
                       0
                     ),
                     nullif(
                       fact.raw_json::jsonb->'canonical_fields'->>'attachment_count',
                       ''
                     )::integer,
                     0
                   ) as attachment_count,
                   fact.attachment,fact.split_row_type,fact.split_basis,
                   fact.remark,
                   fact.allocation_line_id,fact.contract_allocation,
                   fact.include_in_dynamic,
                   fact.include_in_dynamic_revision as cell_state_revision,
                   fact.remark_state_revision,
                   coalesce(fact.leaf_vendor_id,vendor.recognized_vendor_id,'') as vendor_id,
                   coalesce(fact.leaf_vendor_name,nullif(vendor.recognized_vendor_name,''),
                            nullif(fact.payee,''),'') as vendor_name,
                   case when fact.leaf_vendor_name is not null then 'user'
                        else coalesce(vendor.recognized_vendor_state,'') end as vendor_state,
                   override.contract_ids_json as override_contract_ids_json,
                   coalesce(override.revision,0) as allocation_assignment_revision,
                   {effective_contract_ids_sql()} as contract_ids_json,
                   coalesce(attribution.allocations_json,'[]') as contract_allocations_json,
                   coalesce(override.revision,attribution.output_revision,0)
                     as contract_override_revision,
                   coalesce(vendor_override_revision.revision,0)
                     as vendor_override_revision,
                   coalesce(flow_amount_override_revision.revision,0)
                     as flow_amount_override_revision
            {fact_from}
            left join business_vendor_resolution_rows vendor
              on vendor.org_id=fact.org_id
             and vendor.source_key=fact.source_key
             and vendor.record_key=fact.record_key
            left join split_rows manual
              on manual.org_id=fact.org_id and manual.row_id=fact.row_id
             and coalesce(manual.is_deleted,0)=0
            left join cloud_contract_row_overrides override
              on override.org_id=fact.org_id and override.row_id=fact.row_id
             and coalesce(override.is_deleted,0)=0
            left join business_revisions vendor_override_revision
              on vendor_override_revision.entity_key=
                 'vendor_resolution_override:' || fact.record_id::text
            left join business_revisions flow_amount_override_revision
              on flow_amount_override_revision.entity_key=
                 'flow_amount_override:' || fact.record_id::text
            left join business_contract_attribution_rows attribution
              on attribution.org_id=fact.org_id
             and attribution.row_id=fact.row_id
             and attribution.project_id=fact.project_id
            where fact.org_id=%s
              {project_filter}
              {dynamic_filter}
            order by fact.project_id,fact.source_key,
                     fact.record_key,fact.row_id
            limit %s
            """,
            (
                *canonical_parameters,
                org_id,
                list(project_ids),
                *leaf_parameters,
                org_id,
                _ANALYSIS_INPUT_ROW_LIMIT + 1,
            ),
        )
    )
    if len(flow_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("flow projection exceeds the bounded analysis input")

    return flow_rows


def read_project_supplier_masters(fetchall: QueryRunner, *, org_id: str, vendor_ids):
    """Read the same bounded master representation for full and scalar facts."""
    identities = sorted(set(vendor_ids))
    if not identities:
        return []
    return list(fetchall(
        "select vendor_id,vendor_number,vendor_name,scope_of_work,scope_cost_codes,is_supplemental,retirement_notes,revision "
        "from cloud_vendor_master where org_id=%s and vendor_id=any(%s::text[]) and coalesce(is_deleted,0)=0",
        (org_id, identities)))


def read_cost_scope_contract_rows(fetchall: QueryRunner, *, org_id: str,
                                 project_ids: tuple[str, ...]) -> list[dict[str, Any]]:
    """Read the existing project contract display scope and effective amounts."""
    # Keep nullable tombstones compatible while exposing column statistics;
    # COALESCE here can misestimate both catalogs and choose a pairwise join.
    contract_rows = list(
        fetchall(
            """
            select contract.id as contract_id,contract.contract_name,
                   coalesce(override_vendor.vendor_name,imported_vendor.vendor_name,
                            contract.vendor_name) as vendor_name,
                   contract.contract_amount,
                   contract.signed_date,contract.contracting_method,
                   contract.award_status,contract.vendor_id,
                   contract.raw_json as contract_raw_json,
                   contract.project_id as contract_project_id,
                   line.id as line_id,line.project_id as line_project_id,
                   line.scope_cost_code,line.split_amount,
                   line.raw_json as line_raw_json,
                   coalesce(project.project_name,
                            nullif(line.project_id,''),
                            contract.project_id) as contract_project_name
            from cloud_contract_ledger contract
            left join cloud_contract_ledger_lines line
              on line.org_id=contract.org_id and line.contract_id=contract.id
             and (line.is_deleted=0 or line.is_deleted is null)
            left join cloud_custom_cell_values vendor_override
              on vendor_override.org_id=contract.org_id
             and vendor_override.view_key='contract_ledger'
             and vendor_override.row_key=contract.id
             and vendor_override.column_key='recognized_vendor_id'
             and coalesce(vendor_override.is_deleted,0)=0
            left join cloud_vendor_master override_vendor
              on override_vendor.org_id=contract.org_id
             and override_vendor.vendor_id=vendor_override.value
             and coalesce(override_vendor.is_deleted,0)=0
            left join cloud_vendor_master imported_vendor
              on imported_vendor.org_id=contract.org_id
             and imported_vendor.vendor_id=contract.vendor_id
             and coalesce(imported_vendor.is_deleted,0)=0
            left join cloud_project_master project
              on project.org_id=contract.org_id
             and project.project_id=coalesce(nullif(line.project_id,''),contract.project_id)
             and coalesce(project.is_deleted,0)=0
            where contract.org_id=%s and (contract.is_deleted=0 or contract.is_deleted is null)
              and coalesce(nullif(line.project_id,''),contract.project_id)=any(%s)
            order by contract.created_at,contract.id,line.created_at,line.id
            limit %s
            """,
            (
                org_id,
                list(project_ids),
                _ANALYSIS_INPUT_ROW_LIMIT + 1,
            ),
        )
    )
    if len(contract_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("contract ledger exceeds the bounded analysis input")
    from costflow.services.contract_ledger_split import (
        reconcile_effective_contract_line_amounts,
    )

    contract_rows = reconcile_effective_contract_line_amounts(contract_rows)
    source_ids = sorted({_text(row.get("contract_id")) for row in contract_rows
                         if source_contract_packet_from_raw(row.get("contract_raw_json")) is not None})
    if source_ids:
        physical = list(fetchall(
            """select line.contract_id,line.id as line_id,line.project_id as line_project_id,
              line.scope_cost_code,line.split_amount,head.project_id as contract_project_id,
              head.contract_amount,head.vendor_id,head.award_status,head.raw_json as contract_raw_json
            from cloud_contract_ledger_lines line join cloud_contract_ledger head
              on head.org_id=line.org_id and head.id=line.contract_id
            where line.org_id=%s and line.contract_id=any(%s::text[])
              and coalesce(line.is_deleted,0)=0 order by line.contract_id,line.id limit %s""",
            (org_id, source_ids, _ANALYSIS_INPUT_ROW_LIMIT + 1)))
        if len(physical) > _ANALYSIS_INPUT_ROW_LIMIT:
            raise ReadModelUnavailable("source contract physical lines exceed bounded analysis input")
        by_contract = {}
        for line in physical:
            by_contract.setdefault(line["contract_id"], []).append(dict(line))
        contract_rows = [{**row, "physical_lines": by_contract.get(_text(row.get("contract_id")), [])}
                         if _text(row.get("contract_id")) in source_ids else row for row in contract_rows]

    return contract_rows


def _complete_cost_scope_contract_rows(rows):
    complete, seen = [], set()
    for row in rows:
        if source_contract_packet_from_raw(row.get("contract_raw_json")) is None:
            complete.append(row)
            continue
        cid = _text(row.get("contract_id"))
        if cid not in seen:
            complete.extend(row.get("physical_lines") or ())
            seen.add(cid)
    return complete


def _cost_eligible_scope_contract_rows(rows, dictionary, *, complete_contract_rows=None):
    from costflow.services.contract_source_records import cost_eligible_contract_rows

    if complete_contract_rows is None:
        complete_contract_rows = _complete_cost_scope_contract_rows(rows)
    return cost_eligible_contract_rows(rows, dictionary, complete_contract_rows=complete_contract_rows)


def _load_cost_scope(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    metadata: Mapping[str, Any],
    prepared_financial_rows: Sequence[Mapping[str, Any]] | None = None,
    include_inactive_flow_baseline: bool = False,
) -> dict[str, Any]:
    revisions = metadata.get("component_revisions")
    if not isinstance(revisions, Mapping):
        raise ReadModelUnavailable("analysis projection revision binding is unavailable")
    flow_revision = _int(revisions.get("flow"))
    project_rollup_revision = _int(revisions.get("project_rollup"))
    contract_rollup_revision = _int(revisions.get("contract_rollup"))
    if min(flow_revision, project_rollup_revision, contract_rollup_revision) <= 0:
        raise ReadModelUnavailable("analysis projection revision binding is incomplete")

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

    # Cost-code header edits are intentionally a single-project authority.
    # Include tombstoned rows so a cleared/cascaded override keeps its real
    # OCC revision instead of being presented as a first write again.
    cost_code_override_revisions: dict[tuple[str, str], int] = {}
    if len(project_ids) == 1:
        override_rows = list(
            fetchall(
                """
                select cost_code,field_key,revision
                from cloud_cost_code_overrides
                where org_id=%s and project_id=%s
                  and cost_code<>'*'
                  and field_key in ('incurred','incurred_manual','unincurred','unincurred_remark')
                order by cost_code,field_key
                limit %s
                """,
                (org_id, project_ids[0], _ANALYSIS_INPUT_ROW_LIMIT + 1),
            )
        )
        if len(override_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
            raise ReadModelUnavailable("cost-code override revisions exceed the bounded input")
        for override_row in override_rows:
            identity = (
                _text(override_row.get("cost_code")),
                _text(override_row.get("field_key")),
            )
            if not all(identity) or identity in cost_code_override_revisions:
                raise ReadModelUnavailable("cost-code override revision identity is ambiguous")
            cost_code_override_revisions[identity] = _int(
                override_row.get("revision")
            )

    flow_rows = read_cost_scope_flow_rows(fetchall, org_id=org_id, project_ids=project_ids,
                                        include_non_dynamic=include_inactive_flow_baseline)

    project_rows = list(prepared_financial_rows) if prepared_financial_rows is not None else list(
        fetchall(
            """
            select project_id,values,output_revision
            from business_project_financial_current_read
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

    from costflow.services.contract_source_records import source_contract_paused_payment_lines

    scoped_contract_rows = read_cost_scope_contract_rows(fetchall, org_id=org_id, project_ids=project_ids)
    complete_contract_rows = _complete_cost_scope_contract_rows(scoped_contract_rows)
    dictionary = {_text(row.get("code")) for row in cost_code_rows}
    contract_rows = _cost_eligible_scope_contract_rows(
        scoped_contract_rows, dictionary, complete_contract_rows=complete_contract_rows,
    )

    project_master_rows = list(
        fetchall(
            """
            select project_id,project_number,project_name,raw_json
            from cloud_project_master
            where org_id=%s and coalesce(is_deleted,0)=0
            order by project_id
            limit %s
            """,
            (org_id, _ANALYSIS_INPUT_ROW_LIMIT + 1),
        )
    )
    if len(project_master_rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("project master exceeds the bounded analysis input")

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
    from costflow.services.project_budget_projection import budget_rows_by_project_and_code

    budget_versions = list(fetchall(
        """select project_id,version_id,budget_amount,snapshot_json,column_label_map_json,
                  recognized_json,summary_row_index,summary_row_manual,is_current,is_deleted
           from cloud_project_budget_versions
           where org_id=%s and project_id=any(%s) and is_current=1
             and coalesce(is_deleted,0)=0 order by project_id,version_id""",
        (org_id, list(project_ids)),
    ))
    if len({row["project_id"] for row in budget_versions}) != len(budget_versions):
        raise ReadModelUnavailable("project has multiple current budget versions")
    budgets_by_project = budget_rows_by_project_and_code(
        budget_versions, resolve_cost_code=lambda value: _scope_cost_code(value, entries),
    )
    budget_details: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for by_code in budgets_by_project.values():
        for code, details in by_code.items():
            budget_details[code].extend(details)
    contract_entries = project_contract_entries(contract_rows)
    from .ledger_projection import comparison_content_hash, load_ledger_details

    off_process_rows, ledger_annotations = load_ledger_details(
        fetchall, org_id=org_id, project_ids=project_ids, limit=_ANALYSIS_INPUT_ROW_LIMIT,
    )
    flow_rows.extend(off_process_rows)
    normalized_flows = [normalize_project_flow_input(row, entries=entries,
        contract_entries=contract_entries, ledger_annotations=ledger_annotations) for row in flow_rows]
    inactive_flows = []
    if include_inactive_flow_baseline:
        inactive_flows = [row for row in normalized_flows if not row.get("is_off_process") and row.get("include_in_dynamic") != "yes"]
        normalized_flows = [row for row in normalized_flows if row.get("is_off_process") or row.get("include_in_dynamic") == "yes"]
    facts = _financial_facts_by_code(
        project_rows,
        project_ids=project_ids,
        entries=entries,
        expected_revision=project_rollup_revision,
        presented_codes=tuple(
            sorted({_text(row.get("scope_cost_code")) for row in normalized_flows})
        ),
    )
    contract_display_inputs = _contract_display_allocations(
        contract_rows,
        cost_code_rows=cost_code_rows,
        project_ids=project_ids,
    )
    paused_payment_lines = ()
    if any(len(flow["contract_ids"]) > 1 for flow in normalized_flows):
        paused_payment_lines = source_contract_paused_payment_lines(
            scoped_contract_rows, dictionary, complete_contract_rows=complete_contract_rows,
        )
    contract_displays = build_contract_displays(
        contract_display_inputs, flow_rows=normalized_flows, contract_rows=contract_rows,
        paused_payment_lines=paused_payment_lines,
    )
    return {
        "entries": entries,
        "facts": facts,
        "flows": normalized_flows,
        **({"inactive_flows": inactive_flows} if include_inactive_flow_baseline else {}),
        "cost_code_rows": [dict(row) for row in cost_code_rows],
        "contract_rows": [dict(row) for row in contract_rows],
        "project_master_rows": [dict(row) for row in project_master_rows],
        "project_financial_rows": [dict(row) for row in project_rows],
        "project_ids": project_ids,
        "cost_code_override_revisions": cost_code_override_revisions,
        "contract_displays": contract_displays,
        "contract_display_inputs": contract_display_inputs,
        "paused_payment_lines": paused_payment_lines,
        "project_budgets_by_code": dict(budget_details),
        "ledger_comparison_hash": comparison_content_hash(ledger_annotations.values()),
        "ledger_comparisons": list(ledger_annotations.values()),
    }







def _p1_ledger_contracts(
    rows: Sequence[Mapping[str, Any]],
    *,
    project_rows: Sequence[Mapping[str, Any]],
) -> list[Any]:
    from costflow.project_map import ProjectIndex, ProjectResolver, make_project
    from costflow.services.contract_matching import LedgerContract

    projects = [
        make_project(
            _text(row.get("project_id")),
            _text(row.get("project_name")),
            project_number=_text(row.get("project_number")) or _text(row.get("project_id")),
        )
        for row in project_rows
        if _text(row.get("project_id"))
    ]
    resolver = ProjectResolver(ProjectIndex(projects))

    def canonical_project(value: Any) -> str:
        raw = _text(value)
        if not raw:
            return ""
        resolution = resolver.resolve_token(raw)
        return _text(resolution.project_name) or raw

    grouped: dict[str, dict[str, Any]] = {}
    for raw in rows:
        row = dict(raw)
        contract_id = _text(row.get("contract_id"))
        project_id = canonical_project(
            row.get("contract_project_name") or row.get("contract_project_id")
        )
        if not contract_id:
            continue
        contract = grouped.setdefault(
            contract_id,
            {
                "contract_id": contract_id,
                "name": str(row.get("contract_name") or ""),
                "vendor": str(row.get("vendor_name") or ""),
                "project_id": _text(row.get("line_project_id") or row.get("contract_project_id")),
                "vendor_id": _text(row.get("vendor_id")),
                "source_packet": source_contract_packet_from_raw(row.get("contract_raw_json")),
                "physical_lines": row.get("physical_lines"),
                "award_status": _text(row.get("award_status")) if "award_status" in row else None,
                "raw": row.get("contract_raw_json"),
                "project": project_id,
                "amount": _to_float(row.get("contract_amount")),
                "signed_date": str(row.get("signed_date") or ""),
                "contract_method": str(row.get("contracting_method") or ""),
                "lines": [],
            },
        )
        if row.get("line_id") is not None:
            contract["lines"].append(
                (
                    str(row.get("scope_cost_code") or ""),
                    _to_float(row.get("split_amount")),
                )
            )
    return [LedgerContract(**contract) for contract in grouped.values()]




















def _contract_display_by_code(contract_rows, *, cost_code_rows, flow_rows, project_ids):
    return build_contract_displays(_contract_display_allocations(contract_rows,
        cost_code_rows=cost_code_rows, project_ids=project_ids), flow_rows=flow_rows, contract_rows=contract_rows)


def _contract_display_allocations(
    contract_rows: Sequence[Mapping[str, Any]],
    *,
    cost_code_rows: Sequence[Mapping[str, Any]],
    project_ids: tuple[str, ...],
) -> list[dict[str, Any]]:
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
    physical_by_contract = defaultdict(list)
    for row in contract_rows:
        if row.get("line_id") is not None:
            physical_by_contract[_text(row.get("contract_id"))].append(dict(row))
    for row in contract_rows:
        contract_id = _text(row.get("contract_id"))
        project_id = _text(row.get("line_project_id") or row.get("contract_project_id"))
        if not contract_id or project_id not in project_ids:
            continue
        source_packet = source_contract_packet_from_raw(row.get("contract_raw_json"))
        contract = grouped.setdefault(
            (contract_id, project_id),
            {
                "contract_id": contract_id,
                "name": _text(row.get("contract_name")),
                "vendor": _text(row.get("vendor_name")),
                "project_id": project_id,
                "vendor_id": _text(row.get("vendor_id")),
                "source_packet": source_packet,
                "physical_lines": row.get("physical_lines") if source_packet is not None
                else physical_by_contract[contract_id],
                "raw": row.get("contract_raw_json"),
                "project": project_id,
                "amount": _to_float(row.get("contract_amount")),
                "signed_date": _text(row.get("signed_date")),
                "contract_method": _text(row.get("contracting_method")),
                "award_status": _text(row.get("award_status")) if "award_status" in row else None,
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
        # Complete physical rows validate a source contract across projects;
        # only the authorized project slice is displayable in this view.
        if not item.signed or not item.leaf_code or item.project not in project_ids:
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
                "contract_method": _text(getattr(contract, "contract_method", "")),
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
    return list(allocations.values())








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










def _metric_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    cursor_key: str,
    limit: int,
) -> list[dict[str, Any]]:
    rows = fetchall(
        f"""
        select 'metrics:' || rollup.project_id as sort_key,
               rollup.project_id,
               coalesce(nullif(project.project_name,''),
                        rollup.values->>'summary_project_name','') as project_name,
               rollup.values->>'summary_area' as area,
               rollup.values->>'summary_budget_amount' as budget_amount,
               rollup.values->>'summary_dynamic_cost' as dynamic_cost,
               rollup.values->>'summary_budget_unit_metric' as budget_unit_metric,
               rollup.values->>'summary_dynamic_unit_metric' as dynamic_unit_metric
        from business_project_financial_current_read rollup
        join {project_directory_sql()} project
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
    derived_rows_cache: RevisionBoundAnalysisRowsCache | None,
    cache_key: AnalysisRowsCacheKey,
) -> list[dict[str, Any]]:
    def load_rows() -> list[dict[str, Any]]:
        return _load_supplier_rows(fetchall, org_id=org_id, project_ids=project_ids)

    rows = (
        derived_rows_cache.get_or_load(cache_key, load_rows)
        if derived_rows_cache is not None
        else load_rows()
    )
    return [row for row in rows if not cursor_key or row["_sort_key"] > cursor_key][:limit]


def _load_supplier_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
) -> list[dict[str, Any]]:
    project_scope = tuple(sorted({_text(value) for value in project_ids if _text(value)}))
    masters_cte = (
        """masters as (
          select 'master:' || vendor.vendor_id as group_key,
                 'confirmed' as section,
                 vendor.vendor_id,vendor.vendor_number,vendor.vendor_name,
                 vendor.scope_of_work as vendor_scope_of_work,
                 vendor.scope_cost_codes as vendor_scope_cost_codes,
                 vendor.is_supplemental,
                 true as is_master,false as is_unmatched,
                 0::bigint as flow_count,0::numeric as split_amount
          from cloud_vendor_master vendor
          where vendor.org_id=%s and coalesce(vendor.is_deleted,0)=0
        ),"""
        if not project_scope
        else ""
    )
    scoped_rows_sql = (
        "select * from masters union all select * from leaf_groups"
        if not project_scope
        else "select * from leaf_groups"
    )
    project_scope_sql = "and fact.project_id=any(%s)" if project_scope else ""
    params: tuple[Any, ...] = (
        (org_id, org_id, org_id, _ANALYSIS_INPUT_ROW_LIMIT)
        if not project_scope
        else (org_id, list(project_scope), org_id, _ANALYSIS_INPUT_ROW_LIMIT)
    )
    rows = fetchall(
        f"""
        with {canonical_flow_cost_facts_cte()}, {masters_cte} eligible as (
          select case when master.vendor_id is not null
                      then 'master:' || master.vendor_id
                      when coalesce(fact.leaf_vendor_name,nullif(resolution.raw_payee,''),
                                    nullif(fact.payee,''),'')<>''
                      then 'unmatched:' || coalesce(
                           fact.leaf_vendor_name,nullif(resolution.raw_payee,''),nullif(fact.payee,''))
                      else 'empty:' end as group_key,
                 case when master.vendor_id is not null
                      then 'confirmed' else 'unconfirmed' end as section,
                 coalesce(master.vendor_id,'') as vendor_id,
                 coalesce(master.vendor_number,'') as vendor_number,
                 case when master.vendor_id is not null then master.vendor_name
                      else coalesce(fact.leaf_vendor_name,nullif(resolution.raw_payee,''),
                                    nullif(fact.payee,''),'') end as vendor_name,
                 coalesce(master.scope_of_work,'') as vendor_scope_of_work,
                 coalesce(master.scope_cost_codes,'') as vendor_scope_cost_codes,
                 coalesce(master.is_supplemental,false) as is_supplemental,
                 master.vendor_id is not null as is_master,
                 master.vendor_id is null as is_unmatched,
                 fact.split_amount::numeric as split_amount
          from canonical_flow_cost_facts fact
          join {project_directory_sql()} project
            on project.org_id=fact.org_id
           and project.project_id=fact.project_id
           and coalesce(project.is_deleted,0)=0
          join business_vendor_resolution_rows resolution
            on resolution.org_id=fact.org_id
           and resolution.source_key=fact.source_key
           and resolution.record_key=fact.record_key
          left join cloud_vendor_master master
            on master.org_id=resolution.org_id
           and master.vendor_id=coalesce(fact.leaf_vendor_id,resolution.recognized_vendor_id)
           and coalesce(master.is_deleted,0)=0
          where fact.include_in_dynamic='yes'
            {project_scope_sql}
        ), leaf_groups as (
          select group_key,max(section) as section,max(vendor_id) as vendor_id,
                 max(vendor_number) as vendor_number,
                 max(vendor_name) as vendor_name,
                 max(vendor_scope_of_work) as vendor_scope_of_work,
                 max(vendor_scope_cost_codes) as vendor_scope_cost_codes,
                 bool_or(is_supplemental) as is_supplemental,
                 bool_or(is_master) as is_master,
                 bool_or(is_unmatched) as is_unmatched,
                 count(*) as flow_count,sum(split_amount) as split_amount
          from eligible
          group by group_key
        ), scoped as (
          {scoped_rows_sql}
        ), grouped as (
          select case when bool_or(is_unmatched) then '2:' || lower(max(vendor_name))
                      when bool_or(is_supplemental) then '1:' || lower(max(vendor_name)) || ':' || max(vendor_id)
                      else '0:' || lower(max(vendor_name)) || ':' || max(vendor_id)
                 end as sort_key,
                 group_key,
                 case when bool_or(is_unmatched) then 'unconfirmed'
                      else 'confirmed' end as section,
                 max(vendor_id) as vendor_id,
                 max(vendor_number) as vendor_number,
                 max(vendor_name) as vendor_name,
                 max(vendor_scope_of_work) as vendor_scope_of_work,
                 max(vendor_scope_cost_codes) as vendor_scope_cost_codes,
                 sum(flow_count) as flow_count,
                 sum(split_amount) as split_amount
          from scoped
          group by group_key
        )
        select sort_key,group_key,section,vendor_id,vendor_number,vendor_name,
               vendor_scope_of_work,vendor_scope_cost_codes,flow_count,split_amount,
               coalesce((select vendor.retirement_notes from cloud_vendor_master vendor
                         where vendor.org_id=%s and vendor.vendor_id=grouped.vendor_id), '[]'::jsonb) as retirement_notes
        from grouped
        order by sort_key
        limit %s
        """,
        params,
    )
    return sorted(
        (_supplier_row(row) for row in rows),
        key=lambda row: row["_sort_key"],
    )




def _payment_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    record_keys: tuple[str, ...],
    granularity: str,
    cursor_key: str,
    limit: int,
    derived_rows_cache: RevisionBoundAnalysisRowsCache | None,
    cache_key: AnalysisRowsCacheKey,
) -> list[dict[str, Any]]:
    if derived_rows_cache is None:
        ordered_projects = tuple(sorted(project_ids))
        cursor_project = cursor_key.partition("\x1f")[0] if cursor_key else ""
        start = next(
            (
                index
                for index, project_id in enumerate(ordered_projects)
                if not cursor_project or project_id >= cursor_project
            ),
            len(ordered_projects),
        )
        page: list[dict[str, Any]] = []
        for offset in range(start, len(ordered_projects), 16):
            project_batch = ordered_projects[offset : offset + 16]
            page.extend(
                _load_payment_rows(
                    fetchall,
                    org_id=org_id,
                    project_ids=project_batch,
                    record_keys=record_keys,
                    granularity=granularity,
                    cursor_key=cursor_key,
                    limit=limit - len(page),
                )
            )
            if len(page) >= limit:
                break
        return page

    def load_rows() -> list[dict[str, Any]]:
        return _load_payment_rows(
            fetchall,
            org_id=org_id,
            project_ids=project_ids,
            record_keys=record_keys,
            granularity=granularity,
        )

    rows = (
        derived_rows_cache.get_or_load(cache_key, load_rows)
        if derived_rows_cache is not None
        else load_rows()
    )
    return [row for row in rows if not cursor_key or row["_sort_key"] > cursor_key][:limit]


def _load_payment_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    record_keys: tuple[str, ...],
    granularity: str,
    cursor_key: str = "",
    limit: int | None = None,
) -> list[dict[str, Any]]:
    return _build_payment_rows(
        *_load_payment_source_rows(fetchall, org_id=org_id, project_ids=project_ids, record_keys=record_keys),
        granularity=granularity, cursor_key=cursor_key, limit=limit,
    )


def _load_payment_source_rows(
    fetchall: QueryRunner,
    *,
    org_id: str,
    project_ids: tuple[str, ...],
    record_keys: tuple[str, ...],
) -> tuple[Sequence[Mapping[str, Any]], Sequence[Mapping[str, Any]]]:
    """Read one transaction's payment facts for all four period variants."""
    flow_rows = fetchall(
        f"""with {canonical_flow_cost_facts_cte()}
        select fact.project_id,fact.cost_code,
          sum(fact.split_amount) as split_amount,
          fact.flow_type,fact.flow_status as status,fact.request_no,
          fact.include_in_dynamic_override as dynamic_override,
          coalesce(nullif(fact.recognized_project_name,''),project.project_name) as project_name,
          dict.description as cost_code_description,
          dict.desc_zh as cost_code_description_zh,rollup.values->>'summary_budget_amount' as budget_amount,
          rollup.values->>'summary_dynamic_cost' as dynamic_cost,
          rollup.values->>'summary_incurred_cost' as incurred_cost
        from canonical_flow_cost_facts fact
        join {project_directory_sql()} project on project.org_id=fact.org_id and project.project_id=fact.project_id
          and coalesce(project.is_deleted,0)=0
        left join cloud_cost_code_dict dict on dict.org_id=fact.org_id and dict.code=fact.cost_code
          and coalesce(dict.is_deleted,0)=0
        left join business_project_financial_current_read rollup on rollup.org_id=fact.org_id and rollup.project_id=fact.project_id
        where fact.project_id=any(%s)
          and fact.include_in_dynamic='yes'
          and (%s::text[] = '{{}}'::text[] or fact.record_key=any(%s))
        group by fact.project_id,fact.cost_code,
          fact.flow_type,fact.flow_status,fact.request_no,
          fact.include_in_dynamic_override,fact.recognized_project_name,project.project_name,
          dict.description,dict.desc_zh,
          rollup.values->>'summary_budget_amount',
          rollup.values->>'summary_dynamic_cost',
          rollup.values->>'summary_incurred_cost'""",
        (org_id, list(project_ids), list(record_keys), list(record_keys)),
    )
    off_process = fetchall(
        """select parent.project_id,parent.cost_code,sum(payment.amount) as amount,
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
              ('no','false','0','否')
        group by parent.project_id,parent.cost_code,payment.paid_at,parent.project_name""",
        (org_id, list(project_ids)),
    )
    return flow_rows, off_process


def _build_payment_rows(
    flow_rows: Sequence[Mapping[str, Any]],
    off_process: Sequence[Mapping[str, Any]],
    *,
    granularity: str,
    cursor_key: str = "",
    limit: int | None = None,
    sourced_periods_only: bool = False,
) -> list[dict[str, Any]]:
    """Keep sourced zero amounts while omitting fabricated storage combinations.

    The legacy flat reader retains its dense matrix. Published rows need only
    sourced code-period groups; the independent widget owns the full timeline,
    empty period columns, dictionary rows and the user's matrix export.
    """
    grouped: dict[tuple[str, str, date], dict[str, Any]] = {}
    ranges: dict[str, tuple[date, date]] = {}
    for raw in flow_rows:
        row = dict(raw)
        _payment_add(grouped, ranges, row, _payment_date(row.get("request_no")), granularity)
    for raw in off_process:
        row = dict(raw)
        _payment_add(grouped, ranges, row, _payment_date(row.get("pay_date")), granularity)
    rows: list[dict[str, Any]] = []
    keys = sorted(grouped) if sourced_periods_only else (
        (project_id, code, period)
        for project_id in sorted(ranges)
        for code in sorted({code for pid, code, _period in grouped if pid == project_id})
        for period in _payment_periods(*ranges[project_id], granularity)
    )
    for project_id, code, period in keys:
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
                    "cost_code": (
                        _LEGACY_UNRECOGNIZED_PAYMENT_CODE
                        if code == UNCATEGORIZED_COST_CODE_BUCKET_ID
                        else code
                    ),
                    "cost_code_key": code,
                    "cost_code_description": _text(item.get("cost_code_description")),
                    "cost_code_description_zh": _text(item.get("cost_code_description_zh")),
                    "budget_amount": _to_float(item.get("budget_amount")),
                    "dynamic_cost": _to_float(item.get("dynamic_cost")),
                    "incurred_cost": _to_float(item.get("incurred_cost")),
                    "period_start": period.isoformat(),
                    "period_label": _payment_legacy_label(period, granularity),
                    "period_key": _payment_label(period, granularity),
                    "granularity": granularity,
                    "payment_amount": round(_to_float(item.get("payment_amount")), 2),
                },
            }
        )
        if limit is not None and len(rows) >= limit:
            return rows
    return rows


def _payment_add(
    grouped, ranges, row: Mapping[str, Any], paid: date | None, granularity: str
) -> None:
    project_id = _text(row.get("project_id"))
    if not project_id or paid is None:
        return
    code = _text(row.get("cost_code")) or UNCATEGORIZED_COST_CODE_BUCKET_ID
    period = _payment_period_start(paid, granularity)
    key = (project_id, code, period)
    target = grouped.setdefault(key, dict(row, payment_amount=0.0))
    target["payment_amount"] = _to_float(target.get("payment_amount")) + _to_float(
        row.get("split_amount", row.get("amount"))
    )
    old = ranges.get(project_id)
    ranges[project_id] = (paid, paid) if old is None else (min(old[0], paid), max(old[1], paid))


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
            current = (
                current.replace(day=16)
                if current.day == 1
                else (current.replace(day=1) + timedelta(days=32)).replace(day=1)
            )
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
        return f"{period.year % 100}M{period.month}H{1 if period.day == 1 else 2}"
    if granularity == "quarter":
        return f"{period.year % 100}Q{(period.month - 1) // 3 + 1}"
    return f"{period.year % 100}M{period.month}"


def _payment_legacy_label(period: date, granularity: str) -> str:
    """Return the released 2.2.3 display label for compatibility fields."""

    if granularity == "half_month":
        return f"{period.year % 100}M{period.month}{'上' if period.day == 1 else '下'}"
    return _payment_label(period, granularity)




def _projection_revision(view_key: str, metadata: Mapping[str, Any]) -> str:
    revision_contract = (
        {
            "component_revisions": metadata.get("component_revisions") or {},
            "cursor_order": _SUPPLIER_CURSOR_ORDER_VERSION,
        }
        if view_key == "supplier"
        else metadata.get("component_revisions") or {}
    )
    canonical = json.dumps(
        [view_key, revision_contract],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def _scope_hash(
    project_ids: tuple[str, ...], granularity: str = "", record_keys: tuple[str, ...] = ()
) -> str:
    canonical = json.dumps(
        [list(project_ids), granularity, list(record_keys)], separators=(",", ":")
    )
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


def _large_projection_hash(payload: Mapping[str, Any]) -> str:
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256()
    digest.update(b"{")
    for position, (name, value) in enumerate(sorted(payload.items())):
        if position:
            digest.update(b",")
        digest.update(encoder.encode(name).encode("utf-8"))
        digest.update(b":")
        if isinstance(value, list):
            digest.update(b"[")
            for index, item in enumerate(value):
                if index:
                    digest.update(b",")
                digest.update(encoder.encode(item).encode("utf-8"))
            digest.update(b"]")
        else:
            for chunk in encoder.iterencode(value):
                digest.update(chunk.encode("utf-8"))
    digest.update(b"}")
    return digest.hexdigest()


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    if isinstance(payload.get("rows"), list) and len(payload["rows"]) > 1000:
        # Full multi-project reads can cover tens of thousands of detailed rows.
        # Hash the identical sorted UTF-8 JSON a row at a time, without retaining
        # both a database-sized Unicode string and its UTF-8 encoding.
        return _large_projection_hash(payload)
    canonical = json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()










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
