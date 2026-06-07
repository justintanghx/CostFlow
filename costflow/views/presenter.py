"""Build ``GridRow`` payloads for the grid (item 8).

Two view modes:

* **科目视角 (cost_code)** — group records by Explanation-of-Scope Cost Code.
  Inserts phantom "科目行" rows for each Cost Code level, with budget cells
  pulled from the SQLite ``budgets`` table.
* **合约视角 (contract)** — group records by contract name (from SQLite
  ``contracts``). Records without a contract fall under "(无合同)".

Both modes share the same per-row column population for the 动态成本栏
sub-bands (合同 / 付款信息 / 付款比例 / 剩余未付款 / 下载信息).
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..cost_logic import (
    FEE_CATEGORIES, METRIC_MODE_AREA, classify_fee_category,
    compute_area_metric, compute_unit_price_metric, is_signed_contract_amount,
)
from .. import cost_rollup
from .. import ui_colors
from ..constants import EMPTY_PROJECT_LABEL, EMPTY_VENDOR_LABEL
from ..cost_code import CostCodeIndex, LEVEL_BG
from ..schema import Record, split_multi_token
from ..split_engine import (
    COLOR_L1, COLOR_L2, COLOR_L3, COLOR_NONE, COLOR_WARN, SplitEngine, SplitRow,
)
from ..project_map import normalize_address_core
from .grid import GridRow
from .grid_columns import (
    MATRIX_TOTAL_FLOW_KEY, MATRIX_TOTAL_SPLIT_KEY, ViewMode,
    matrix_project_column_key,
)


# Status -> short text for the download_info cell.
_DEFAULT_DOWNLOAD_TEXT = "0 / —"
_NO_CONTRACT_LABEL = "(无合同)"
_NO_COST_CODE_LABEL = "(未分类)"

# ③b 用户手动编辑色：经 CellStateDAO 持久化的流程级数据列(schema key → grid 列 key)。
# 命中 user_modified_cells 即上 USER_EDITED 色。payee 另用补充绿；项目名/科目/拆分金额走
# 拆分引擎(不经 CellStateDAO)，由「拆分金额依据=人工拆分」体现，不在此表。
_USER_EDITED_SCHEMA_TO_COL = {
    "amount": "flow_amount",
    "payer": "payer",
    "remark": "remark",
}
_PROJECT_INFO_FIELD_MAP = {
    "project_id": "project_info_project_id",
    "project_name": "project_info_project_name",
    "project_type": "project_info_project_type",
    "project_cost_owner": "project_info_cost_owner",
    "project_latest_progress": "project_info_latest_progress",
    "area_type": "project_info_area_type",
    "house_type": "project_info_house_type",
    "floor_count": "project_info_floor_count",
    "main_living_area": "project_info_main_living_area",
    "main_floor_1_area": "project_info_main_floor_1_area",
    "main_floor_2_area": "project_info_main_floor_2_area",
    "main_garage_area": "project_info_main_garage_area",
    "main_porch_area": "project_info_main_porch_area",
    "main_balcony_deck_area": "project_info_main_balcony_deck_area",
    "main_exterior_wall_area": "project_info_main_exterior_wall_area",
    "main_roof_area": "project_info_main_roof_area",
    "adu_living_area": "project_info_adu_living_area",
    "adu_garage_area": "project_info_adu_garage_area",
    "adu_porch_area": "project_info_adu_porch_area",
    "adu_balcony_deck_area": "project_info_adu_balcony_deck_area",
    "main_building_area": "project_info_main_building_area",
    "adu_building_area": "project_info_adu_building_area",
    "building_area": "project_info_building_area",
    "living_area": "project_info_living_area",
    "garage_area": "project_info_garage_area",
    "porch_balcony_deck_area": "project_info_porch_balcony_deck_area",
    "exterior_wall_area": "project_info_exterior_wall_area",
    "roof_area": "project_info_roof_area",
}

_PROJECT_INFO_EDITABLE_GRID_KEYS = {
    "project_info_project_type",
    "project_info_cost_owner",
    "project_info_latest_progress",
    "project_info_area_type",
    "project_info_house_type",
    "project_info_floor_count",
    "project_info_main_living_area",
    "project_info_main_floor_1_area",
    "project_info_main_floor_2_area",
    "project_info_main_garage_area",
    "project_info_main_porch_area",
    "project_info_main_balcony_deck_area",
    "project_info_main_exterior_wall_area",
    "project_info_main_roof_area",
    "project_info_adu_living_area",
    "project_info_adu_garage_area",
    "project_info_adu_porch_area",
    "project_info_adu_balcony_deck_area",
}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def build_project_info_rows(db) -> List[GridRow]:
    """Adapt ``ProjectInfoPresenter`` rows to the shared PyQt grid."""
    from costflow.services.project_views import ProjectInfoPresenter

    view = ProjectInfoPresenter(db).build_view()
    custom_columns = list(view.custom_columns or ())
    hidden_columns = tuple(view.hidden_columns or ())
    custom_values = {
        (str(row["row_key"]), str(row["column_key"])): str(row["value"] or "")
        for row in db.fetchall(
            """
            SELECT row_key, column_key, value FROM cloud_custom_cell_values
            WHERE org_id='local' AND view_key='project_info' AND is_deleted=0
            """
        )
    }
    rows: List[GridRow] = []
    for presented in view.rows:
        values = dict(presented.values)
        project_id = str(values.get("project_id") or presented.row_key or "")
        row = GridRow(
            row_id=f"project-info-{project_id}",
            record_id=-1,
            level=0,
            is_group=False,
            background="#FFFFFF",
        )
        for source_key, grid_key in _PROJECT_INFO_FIELD_MAP.items():
            value = values.get(source_key)
            if isinstance(value, (int, float)):
                row.cells[grid_key] = _fmt_amount(value)
            else:
                row.cells[grid_key] = "" if value is None else str(value)
        for custom_col in custom_columns:
            column_key = str(custom_col.get("column_key") or "")
            if not column_key:
                continue
            row.cells[column_key] = custom_values.get((project_id, column_key), "")
            row.editable_override.add(column_key)
        row.editable_override.update(_PROJECT_INFO_EDITABLE_GRID_KEYS)
        lineage = dict(presented.lineage or {})
        for source_key, grid_key in _PROJECT_INFO_FIELD_MAP.items():
            if source_key in lineage:
                lineage[grid_key] = lineage[source_key]
        row.raw_cells.update({
            "project_id": project_id,
            "project_name": values.get("project_name") or "",
            "view_key": "project_info",
            "lineage": lineage,
            "hidden_columns": hidden_columns,
            "custom_columns": custom_columns,
        })
        row.cell_bold.update({"project_info_project_id", "project_info_project_name"})
        rows.append(row)
    return rows


def build_cost_summary_rows(
    db,
    *,
    filters=None,
    user_id: str = "local",
    include_unconfirmed: bool = True,
) -> List[GridRow]:
    """Adapt the redesign ``CostSummaryPresenter`` rows to the shared PyQt grid."""
    from costflow.services.project_views import CostSummaryPresenter

    view = CostSummaryPresenter(db).build_view(
        filters=filters,
        user_id=user_id,
        include_unconfirmed=include_unconfirmed,
    )
    custom_columns = list(view.custom_columns or ())
    hidden_columns = tuple(view.hidden_columns or ())
    custom_values = {
        (str(row["row_key"]), str(row["column_key"])): str(row["value"] or "")
        for row in db.fetchall(
            """
            SELECT row_key, column_key, value FROM cloud_custom_cell_values
            WHERE org_id='local' AND view_key='cost_summary' AND is_deleted=0
            """
        )
    }
    confirmed = sorted(
        (row for row in view.rows if row.section == "confirmed"),
        key=lambda row: (
            str(row.values.get("summary_cost_owner") or "").casefold(),
            str(row.values.get("summary_project_type") or "").casefold(),
            str(row.values.get("summary_project_id") or "").casefold(),
            str(row.values.get("summary_project_name") or "").casefold(),
        ),
    )
    unconfirmed = [row for row in view.rows if row.section != "confirmed"]
    rows: List[GridRow] = []
    for presented in [*confirmed, *unconfirmed]:
        values = dict(presented.values)
        project_id = str(values.get("summary_project_id") or "")
        project_name = str(values.get("summary_project_name") or "")
        source_tokens = [
            token.strip()
            for token in str(values.get("summary_source_project_tokens") or "").split("|")
            if token.strip()
        ]
        filter_names = list(dict.fromkeys([*source_tokens, project_name] if project_name else source_tokens))
        row_key = str(presented.row_key or project_id or project_name)
        row = GridRow(
            row_id=f"summary-{row_key}",
            record_id=-1,
            level=0,
            is_group=False,
            background=ui_colors.UNCONFIRMED_BG if presented.section == "unconfirmed" else ui_colors.LEVEL_L0,
        )
        for key, value in values.items():
            if key == "summary_paid_dynamic_ratio":
                row.cells[key] = "" if value in (None, "") else f"{float(value) * 100:.1f}%"
            elif key.startswith("summary_") and any(
                marker in key
                for marker in (
                    "_amount",
                    "_cost",
                    "_metric",
                    "_overrun",
                    "_payment",
                    "_area",
                    "_budget",
                    "_paid",
                    "_remaining",
                )
            ):
                row.cells[key] = _fmt_amount(value)
            else:
                row.cells[key] = "" if value is None else str(value)
        for custom_col in custom_columns:
            column_key = str(custom_col.get("column_key") or "")
            if not column_key:
                continue
            row.cells[column_key] = custom_values.get((row_key, column_key), "")
            row.editable_override.add(column_key)
        if project_id:
            row.editable_override.update(
                {
                    "summary_project_type",
                    "summary_cost_owner",
                    "summary_latest_progress",
                    "summary_area_type",
                    "summary_pending_cost",
                    "summary_pending_cost_note",
                }
            )
            row.cells.setdefault("summary_weekly_report", "打开周报")
        row.raw_cells.update(values)
        row.raw_cells.update(
            {
                "project_id": project_id,
                "project_key": project_id or row_key,
                "project_name": project_name,
                "row_key": row_key,
                "filter_names": filter_names,
                "raw_tokens": source_tokens,
                "view_key": "cost_summary",
                "section": presented.section,
                "lineage": presented.lineage,
                "hidden_columns": hidden_columns,
                "custom_columns": custom_columns,
            }
        )
        mapping_status = row.cells.get("summary_mapping_status", "")
        if mapping_status:
            row.tooltips["summary_mapping_status"] = " | ".join(
                str(part).strip()
                for part in mapping_status.split("|")
                if str(part).strip()
            )
        row.cell_bold.update({"summary_project_id", "summary_project_name"})
        if presented.section == "unconfirmed":
            row.cell_fg["summary_project_name"] = ui_colors.UNCONFIRMED_FG
            row.tooltips["summary_project_name"] = "SQL 项目 token 未确认或未匹配 Project master。"
        rows.append(row)
    return rows


# item 1C-2: project_id → current master name, refreshed per build_rows() call and
# read by _populate() so 识别项目名称 reflects a live master rename without re-recognising.
_RECOGNITION_NAME_BY_ID: Dict[str, str] = {}


def _set_recognition_name_map(project_resolver) -> None:
    global _RECOGNITION_NAME_BY_ID
    idx = getattr(project_resolver, "index", None)
    all_projects = getattr(idx, "all", None) or []
    _RECOGNITION_NAME_BY_ID = {
        str(p.project_id): str(p.name) for p in all_projects if getattr(p, "project_id", "")
    }


def _recognized_leaf_display(sr: SplitRow) -> str:
    """叶子行(L0/L2)的识别项目显示名：按冻结 id 取主数据现名 → 退回快照名 → ''。"""
    rid = sr.recognized_project_id or ""
    live = _RECOGNITION_NAME_BY_ID.get(rid, "") if rid else ""
    return (live or (sr.recognized_project_name or "")).strip()


# C1: 一级行(L1) row_id → (识别项目名称合成串, 背景色)。一级行本身不识别，其识别项目集
# = 各二级子行识别名去重保序后 | 连接。供 _populate 显示一级行识别格 + 给多选编辑器预勾。
# 与 _RECOGNITION_NAME_BY_ID 一样：单次 build_rows 内的模块级 handoff(单线程，安全)。
_L1_RECOGNIZED_BY_ROW: Dict[str, Tuple[str, str]] = {}
# 方案甲: 拆分科目行(L3) row_id → 其父拆分项目行(L2)。项目识别在 L2; L3 的识别项目名称格
# 回显父项目行的识别(只读), 否则用户会看到一堆空白(项目其实已识别在父行)。
_L3_PARENT_BY_ROW: Dict[str, SplitRow] = {}


def _set_l1_recognized_map(records: Sequence[Record], split_engine: SplitEngine) -> None:
    global _L1_RECOGNIZED_BY_ROW, _L3_PARENT_BY_ROW
    by_parent: Dict[str, List[SplitRow]] = defaultdict(list)
    l3_parent: Dict[str, SplitRow] = {}
    by_record = split_engine.rows_by_record
    for rec in records:
        rows = by_record.get(rec.record_id) or ()
        by_id = {r.row_id: r for r in rows}
        for sr in rows:
            if sr.level == 2 and sr.parent_row_id:
                by_parent[sr.parent_row_id].append(sr)
            elif sr.level == 3 and sr.parent_row_id in by_id:
                l3_parent[sr.row_id] = by_id[sr.parent_row_id]
    out: Dict[str, Tuple[str, str]] = {}
    for pid, kids in by_parent.items():
        names: List[str] = []
        for k in kids:
            disp = _recognized_leaf_display(k)
            if disp and disp not in names:
                names.append(disp)
        text = " | ".join(names)
        if not text:
            bg = ui_colors.RECOGNITION_EMPTY
        elif all((k.recognized_project_state or "") == "user" for k in kids):
            bg = ui_colors.USER_MODIFIED
        else:
            bg = ""
        out[pid] = (text, bg)
    _L1_RECOGNIZED_BY_ROW = out
    _L3_PARENT_BY_ROW = l3_parent


def build_rows(
    records: Sequence[Record],
    split_engine: SplitEngine,
    cost_codes: CostCodeIndex,
    *,
    view_mode: ViewMode,
    contracts_by_row: Optional[Dict[str, dict]] = None,  # row_id -> contract dict
    budgets: Optional[Dict[Tuple[str, str], dict]] = None,  # (project, code) -> budget dict
    external_costs: Optional[Dict[str, dict]] = None,  # cost_code -> imported online snapshot
    download_status: Optional[Dict[int, dict]] = None,
    hide_split_row_ids: Optional[Set[str]] = None,
    flow_group_by_cost_code: bool = False,
    user_modified_cells: Optional[Set[Tuple[int, str]]] = None,
    adjustment_logs: Optional[Dict[str, str]] = None,
    analysis_overrides: Optional[Dict[str, Dict[str, str]]] = None,
    metric_mode: str = "unit_price",
    project_resolver=None,
    vendor_resolver=None,
    cost_summary_token_overrides: Optional[Dict[str, str]] = None,
) -> List[GridRow]:
    """Produce a flat ordered list of ``GridRow`` for the grid.

    The presenter is read-only over its inputs — it never mutates the
    SplitEngine; that's reserved for ``on_cell_changed`` after a user edit.
    """
    contracts_by_row = contracts_by_row or {}
    budgets = budgets or {}
    external_costs = external_costs or {}
    download_status = download_status or {}
    hide_split_row_ids = hide_split_row_ids or set()
    # item 1C-2: build-scoped map project_id → CURRENT master name so 识别项目名称
    # follows a master rename live (the row stores only the frozen id). Single
    # build_rows pass, single thread, so a module-level handoff to _populate is safe.
    _set_recognition_name_map(project_resolver)
    user_modified_cells = user_modified_cells or set()
    adjustment_logs = adjustment_logs or {}
    analysis_overrides = analysis_overrides or {}

    # Flatten: one entry per record per split row, ordered.
    flat: List[Tuple[Record, SplitRow]] = []
    by_record = split_engine.rows_by_record
    for rec in records:
        rows = by_record.get(rec.record_id) or split_engine.auto_split(rec)
        for sr in rows:
            if sr.row_id in hide_split_row_ids:
                continue
            flat.append((rec, sr))
    # C1: 一级行识别格 = 子行识别名合成(用全部子行，不受筛选隐藏影响)。
    _set_l1_recognized_map(records, split_engine)

    if view_mode == ViewMode.COST_SUMMARY:
        rows = _build_cost_summary_view(flat, budgets, contracts_by_row, analysis_overrides,
                                        external_costs, project_resolver,
                                        token_overrides=cost_summary_token_overrides,
                                        split_engine=split_engine)
    elif view_mode == ViewMode.COST_CODE:
        rows = _build_cost_code_view(flat, cost_codes, budgets, contracts_by_row, download_status,
                                     user_modified_cells, adjustment_logs, analysis_overrides,
                                     external_costs)
    elif view_mode == ViewMode.FLOW:
        if flow_group_by_cost_code:
            rows = _build_flow_cost_code_view(flat, cost_codes, contracts_by_row, download_status,
                                              user_modified_cells, adjustment_logs)
        else:
            # Phase 2.1 — flat list, one row per (record, split). No group
            # headers or vertical merges; the column model already drops
            # contract/budget columns in FLOW mode.
            rows = [_populate(rec, sr, contracts_by_row.get(sr.row_id),
                              download_status.get(rec.record_id),
                              user_modified_cells, adjustment_logs)
                    for rec, sr in flat]
    elif view_mode == ViewMode.SUPPLIER:
        rows = _build_supplier_view(flat, contracts_by_row, download_status,
                                    user_modified_cells, adjustment_logs, vendor_resolver)
    elif view_mode == ViewMode.METRICS:
        rows = _build_metrics_view(flat, cost_codes, budgets, contracts_by_row, download_status,
                                   user_modified_cells, adjustment_logs, analysis_overrides,
                                   external_costs, metric_mode)
    elif view_mode == ViewMode.FEE_CATEGORY:
        rows = _build_fee_category_view(flat, cost_codes, budgets, contracts_by_row,
                                        analysis_overrides, external_costs)
    else:
        rows = _build_contract_view(flat, contracts_by_row, download_status,
                                    user_modified_cells, adjustment_logs)

    return rows


def build_footer_row(rows: Sequence[GridRow], columns: Sequence[object], view_mode: ViewMode) -> Optional[GridRow]:
    """Build a footer total from the rows currently visible in the grid."""
    if not rows:
        return None
    amount_keys = {
        getattr(c, "key", "")
        for c in columns
        if getattr(c, "is_amount", False) and not getattr(c, "is_percent", False)
    }
    if not amount_keys:
        return None
    footer = GridRow(
        row_id="__totals__",
        record_id=-1,
        level=0,
        is_group=True,
        background=ui_colors.FOOTER_BG,
    )
    first_key = getattr(columns[0], "key", "") if columns else ""
    if first_key:
        footer.cells[first_key] = "合计（当前筛选）"
        footer.cell_bold.add(first_key)
        footer.cell_fg[first_key] = ui_colors.FOOTER_FG
    parent_row_ids: Set[str] = set()
    row_ids = {str(r.row_id or "") for r in rows}
    for row in rows:
        rid = str(row.row_id or "")
        if row.record_id >= 0 and row.level > 1:
            l1 = f"{row.record_id}-L1"
            if l1 in row_ids:
                parent_row_ids.add(l1)
        m = re.match(r"^(\d+)-L3-(\d+)-\d+$", rid)
        if m:
            parent = f"{m.group(1)}-L2-{m.group(2)}"
            if parent in row_ids:
                parent_row_ids.add(parent)
    for key in amount_keys:
        total = 0.0
        has_value = False
        seen_flow_records: Set[int] = set()
        seen_split_rows: Set[str] = set()
        for row in rows:
            if row.row_id == "__totals__":
                continue
            if view_mode == ViewMode.COST_CODE:
                if key in {"split_amount", "flow_amount"}:
                    if row.is_group:
                        continue
                elif key in {"subject_incurred_dynamic_cost", "subject_dynamic_cost"}:
                    continue
                elif key.startswith("subject_") or key.startswith("bg_"):
                    if not row.is_group:
                        continue
                elif row.is_group:
                    continue
            elif view_mode == ViewMode.FLOW:
                if row.is_group:
                    continue
            elif view_mode == ViewMode.CONTRACT:
                if not row.is_group and key in {"contract_planned", "contract_amount", "incurred_dynamic_cost", "paid_total", "remain_amount"}:
                    continue
            if key == "flow_amount":
                if row.record_id < 0 or row.record_id in seen_flow_records:
                    continue
                seen_flow_records.add(row.record_id)
            if key == "split_amount":
                split_key = str(row.row_id or "")
                # 合计只数"叶子"行：无需拆分行 + 各项目最子级拆分行。排除一级/上级汇总
                # 行(parent_row_ids)避免重复加 (owner #4, 各视角统一, 原先仅 COST_CODE
                # 排除导致流程视角把一级行也加进去 → 翻倍)。
                if split_key in parent_row_ids:
                    continue
                if not split_key or split_key in seen_split_rows:
                    continue
                seen_split_rows.add(split_key)
            text = row.cells.get(key, "")
            if text in ("", None):
                continue
            total += _to_float(text)
            has_value = True
        if has_value:
            footer.cells[key] = _fmt_amount(total)
            footer.cell_bold.add(key)
            footer.cell_fg[key] = ui_colors.FOOTER_FG
    if view_mode == ViewMode.COST_CODE and footer.cells.get("split_amount"):
        incurred = _to_float(footer.cells.get("split_amount"))
        unincurred = _to_float(footer.cells.get("subject_unincurred_dynamic_cost"))
        footer.cells["subject_incurred_dynamic_cost"] = _fmt_amount(incurred)
        footer.cells["subject_dynamic_cost"] = _fmt_amount(incurred + unincurred)
        footer.cell_bold.update({"subject_incurred_dynamic_cost", "subject_dynamic_cost"})
        footer.cell_fg["subject_incurred_dynamic_cost"] = ui_colors.FOOTER_FG
        footer.cell_fg["subject_dynamic_cost"] = ui_colors.FOOTER_FG
    return footer


# ---------------------------------------------------------------------------
# Per-row population
# ---------------------------------------------------------------------------

def _populate(
    rec: Record,
    sr: SplitRow,
    contract: Optional[dict],
    download: Optional[dict],
    user_modified_cells: Optional[Set[Tuple[int, str]]] = None,
    adjustment_logs: Optional[Dict[str, str]] = None,
) -> GridRow:
    user_modified_cells = user_modified_cells or set()
    adjustment_logs = adjustment_logs or {}
    grow = GridRow(
        row_id=sr.row_id,
        record_id=rec.record_id,
        level=sr.level,
        background=sr.background,
    )

    # Payment band -----------------------------------------------------------
    cells = grow.cells
    cells["flow_detail"] = _compose_detail(rec)
    cells["flow_amount"] = rec.get("amount")
    split_display, split_compare_total = _display_split_amount(rec, sr)
    cells["split_amount"] = split_display
    cells["payer"] = rec.get("payer")
    cells["payee"] = rec.get("payee")
    cells["project_name"] = sr.project_name
    cells["flow_type"] = rec.display_flow_type
    cells["request_no"] = rec.get("request_no")
    cells["flow_status"] = rec.status_text
    cells["attachment"] = _compose_attachment(rec)
    cells["split_row_type"] = sr.level_label
    cells["split_basis"] = sr.split_basis
    cells["remark"] = rec.get("remark")
    cells["sw_cost_code"] = sr.cost_code
    cells["adjustment_log"] = adjustment_logs.get(sr.row_id, adjustment_logs.get(str(rec.record_id), ""))

    # item 1C-2: 识别项目名称 / 识别收款单位 — 仅二级行(2)与无需拆分行(0)，不含一级汇总行。
    if sr.level in (0, 2):
        rid = sr.recognized_project_id or ""
        live = _RECOGNITION_NAME_BY_ID.get(rid, "") if rid else ""
        _disp = live or (sr.recognized_project_name or "")
        # owner ①: 识别项目名称为空 → 统一显示「空项目名称」(仅叶子行; L1 汇总行见 else 分支)。
        _proj_empty = not _disp.strip()
        cells["recognized_project_name"] = _disp if not _proj_empty else EMPTY_PROJECT_LABEL
        # 统一色规则(owner): 用户改过→紫; 为空→灰; 有误(无法对应/多义)→黄。
        _pstate = sr.recognized_project_state or ""
        if _pstate == "user":
            grow.cell_backgrounds["recognized_project_name"] = ui_colors.USER_MODIFIED
            grow.tooltips["recognized_project_name"] = "识别项目由用户人工确认/修改。"
        elif _proj_empty:
            grow.cell_backgrounds["recognized_project_name"] = ui_colors.RECOGNITION_EMPTY
            grow.tooltips["recognized_project_name"] = "识别项目名称为空。"
        elif _pstate in ("ambiguous", "unmatched"):
            grow.cell_backgrounds["recognized_project_name"] = ui_colors.RECOGNITION_UNMATCHED
            grow.tooltips["recognized_project_name"] = "项目无法对应标准库(多义/识别不出)，请确认。"
        # 识别收款单位 per-flow(loader 存 Record.derived)。同一套色规则。
        _vd = getattr(rec, "derived", None) or {}
        _vname = str(_vd.get("recognized_vendor_name") or "").strip()
        _vstate = str(_vd.get("recognized_vendor_state") or "")
        _vid = str(_vd.get("recognized_vendor_id") or "").strip()
        if _vname:
            cells["recognized_vendor_name"] = _vname
        else:
            _payee = str(rec.get("payee") or "").strip()
            cells["recognized_vendor_name"] = _payee or EMPTY_VENDOR_LABEL
        _vendor_empty = cells["recognized_vendor_name"] == EMPTY_VENDOR_LABEL
        if _vstate == "user":
            grow.cell_backgrounds["recognized_vendor_name"] = ui_colors.USER_MODIFIED
            grow.tooltips["recognized_vendor_name"] = "收款单位由用户人工确认/修改。"
        elif _vendor_empty:
            grow.cell_backgrounds["recognized_vendor_name"] = ui_colors.RECOGNITION_EMPTY
            grow.tooltips["recognized_vendor_name"] = "识别收款单位为空。"
        elif not _vid:
            grow.cell_backgrounds["recognized_vendor_name"] = ui_colors.RECOGNITION_UNMATCHED
            grow.tooltips["recognized_vendor_name"] = "收款单位无法对应标准供应商，请确认。"
    elif sr.level == 1:
        # C1: 一级行识别格显示其二级子行识别名的 | 合成(也是多选编辑器的预勾来源)。
        _l1text, _l1bg = _L1_RECOGNIZED_BY_ROW.get(sr.row_id, ("", ui_colors.RECOGNITION_EMPTY))
        cells["recognized_project_name"] = _l1text or EMPTY_PROJECT_LABEL
        if _l1bg:
            grow.cell_backgrounds["recognized_project_name"] = _l1bg
        cells["recognized_vendor_name"] = ""
    elif sr.level == 3:
        # 方案甲: 拆分科目行(L3)项目识别在父拆分项目行(L2) → 回显父行的识别项目名(只读),
        # 否则用户看到一片空白(其实项目已在父行识别)。色同父(user→紫/空→灰/有误→黄)。
        _parent = _L3_PARENT_BY_ROW.get(sr.row_id)
        if _parent is not None:
            _pdisp = _recognized_leaf_display(_parent)
            _pempty = not _pdisp.strip()
            cells["recognized_project_name"] = _pdisp if not _pempty else EMPTY_PROJECT_LABEL
            _ps = _parent.recognized_project_state or ""
            if _ps == "user":
                grow.cell_backgrounds["recognized_project_name"] = ui_colors.USER_MODIFIED
            elif _pempty:
                grow.cell_backgrounds["recognized_project_name"] = ui_colors.RECOGNITION_EMPTY
            elif _ps in ("ambiguous", "unmatched"):
                grow.cell_backgrounds["recognized_project_name"] = ui_colors.RECOGNITION_UNMATCHED
            grow.tooltips["recognized_project_name"] = "项目识别在父「拆分项目行」, 此处回显(只读)。"
        else:
            cells["recognized_project_name"] = ""
        cells["recognized_vendor_name"] = ""
    else:
        cells["recognized_project_name"] = ""
        cells["recognized_vendor_name"] = ""

    if not (rec.get("payee") or "").strip():
        grow.editable_override.add("payee")
    if (rec.record_id, "payee") in user_modified_cells:
        grow.cell_backgrounds["payee"] = ui_colors.USER_SUPPLEMENT
        grow.tooltips["payee"] = "此付款单位由用户手动补充"

    # ③b 用户手动修改过的数据单元格 → 专属"已编辑"色（区别于补充绿/识别黄/复核红）。
    # 这些都是经 CellStateDAO 持久化的流程级编辑（payee 仍用补充绿；拆分行金额/科目走
    # 拆分引擎、由「拆分金额依据=人工拆分」体现）。复核红警告在后面设置，优先级更高。
    for _schema_key, _col in _USER_EDITED_SCHEMA_TO_COL.items():
        if (rec.record_id, _schema_key) in user_modified_cells:
            grow.cell_backgrounds[_col] = ui_colors.USER_EDITED
            grow.tooltips.setdefault(_col, "此单元格由用户手动修改。")

    # Contract band ----------------------------------------------------------
    if contract:
        cells["contract_name"] = contract.get("name", "")
        cells["contract_total"] = _fmt_amount(contract.get("total_amount", 0.0))
        cells["contract_amount"] = _fmt_amount(contract.get("amount", 0.0))
        cells["contract_split_subject"] = contract.get("split_subject", contract.get("cost_code", ""))
        cells["contract_split_amount"] = _fmt_amount(contract.get("split_amount", contract.get("amount", 0.0)))
        cells["contract_kind"] = contract.get("kind", "主合同")
        cells["contract_standalone"] = "是" if contract.get("standalone_change") else "否"
        # 项目 8.4 — 合约规划金额（per-contract，跨行合并）。
        cells["contract_planned_no"] = contract.get("planned_no", "")
        cells["contract_planned_name"] = contract.get("planned_name", "")
        cells["contract_planned"] = _fmt_amount(contract.get("planned_amount"))
        cells["incurred_dynamic_cost"] = _fmt_amount(contract.get("amount", 0.0))
        # Phase 5.3 — show 主/变更合同金额 in red+bold until the user confirms.
        # The right-click "确认正确" action toggles ``amount_confirmed`` in
        # the contract record.
        if not contract.get("amount_confirmed", False):
            grow.cell_fg["contract_amount"] = ui_colors.DANGER_FG
            grow.cell_bold.add("contract_amount")

    # Payment ratio + remain -------------------------------------------------
    if contract:
        paid = float(contract.get("paid", 0.0))
        total = float(contract.get("amount", 0.0))
        cells["paid_total"] = _fmt_amount(paid)
        # Phase 5.4 — prefer engine-supplied ratios when available so values
        # stay in sync with ContractAggregate semantics (which already handle
        # amount_override / standalone_change).
        ratio = float(contract.get("cum_ratio", paid / total if total else 0.0))
        remaining = float(contract.get("remaining", total - paid))
        if total:
            cells["paid_ratio"] = f"{ratio * 100:.2f}%"
            cells["remain_amount"] = _fmt_amount(remaining)
            cells["remain_ratio"] = f"{max(0.0, (1 - ratio)) * 100:.2f}%"
            if contract.get("overpaid", paid > total):
                cells["over_paid"] = "是"
                grow.cell_backgrounds["over_paid"] = ui_colors.OVERPAID_BG
                grow.cell_fg["over_paid"] = ui_colors.OVERPAID_FG
                grow.cell_bold.add("over_paid")
            else:
                cells["over_paid"] = "否"
        else:
            cells["paid_ratio"] = ""
            cells["remain_amount"] = ""
            cells["remain_ratio"] = ""
            cells["over_paid"] = ""
    else:
        cells["incurred_dynamic_cost"] = _fmt_amount(sr.split_amount)

    # Download band ----------------------------------------------------------
    if download:
        cells["download_info"] = (
            f"{download.get('actual', 0)}/{download.get('expected', '?')} "
            f"{download.get('status', '')}"
        ).strip()
    else:
        cells["download_info"] = _DEFAULT_DOWNLOAD_TEXT

    # Inherit-shared-columns (二级/三级 inherit from 一级)
    if sr.level in (2, 3):
        grow.shared_columns.update({
            "flow_detail", "payer", "payee", "flow_type", "request_no",
            "flow_status", "attachment", "download_info",
            # 项目 8.4 — 合约规划金额跨同合同的多行合并显示。
            "contract_planned",
        })
        grow.merge_group = f"rec-{rec.record_id}"

    # Per-bullet warnings ----------------------------------------------------
    if "cost_code_count_mismatch" in (sr.warning_flags or []):
        grow.cell_backgrounds["sw_cost_code"] = COLOR_WARN
        grow.tooltips["sw_cost_code"] = "Cost Code 数量与项目数量不一致，请检查。"
    if "unknown_cost_code" in (sr.warning_flags or []):
        grow.cell_backgrounds["sw_cost_code"] = COLOR_WARN
        grow.tooltips["sw_cost_code"] = "动态成本 Cost Code 与科目释义 Excel 不匹配，请检查或更换科目释义版本。"
    if "split_amount_total_mismatch" in (sr.warning_flags or []):
        grow.cell_backgrounds["split_amount"] = COLOR_WARN
        grow.tooltips["split_amount"] = "明细项目金额合计与流程 Amount 不一致，请复核。"
    if "amount_assumed_average" in (sr.warning_flags or []):
        grow.cell_backgrounds["split_amount"] = COLOR_WARN
        grow.tooltips["split_amount"] = "源数据未给出各项目工天/金额，已按项目数平均分配，请确认或手动修改。"
    if "amount_needs_user" in (sr.warning_flags or []):
        grow.cell_backgrounds["split_amount"] = COLOR_WARN
        grow.tooltips["split_amount"] = "新增项目行，请填写金额。"
    if sr.level == 1:
        flow_amount = _to_float(rec.get("amount"))
        if abs(float(split_compare_total or 0.0) - flow_amount) > 0.01:
            grow.cell_backgrounds["split_amount"] = COLOR_WARN
            grow.tooltips["split_amount"] = (
                f"流程行拆分金额合计 {split_compare_total:,.2f} "
                f"与流程金额 {flow_amount:,.2f} 不一致，请复核。"
            )

    grow.raw_cells["url"] = rec.get("url")
    grow.raw_cells["attachment_count"] = rec.get("attachment_count")
    grow.raw_cells["split_amount"] = sr.split_amount

    return grow


def _compose_detail(rec: Record) -> str:
    """Merge Reason + Details + PROJECT into one read-only cell.

    The grid column uses word-wrap so multi-line content stays legible. We
    label each section so users can tell them apart at a glance.
    """
    project = (rec.get("desc_project") or "").strip()
    reason = (rec.get("desc_reason") or "").strip()
    detail = (rec.get("desc_details") or "").strip()
    parts: List[str] = []
    if reason:
        parts.append(f"【原因】{reason}")
    if detail:
        parts.append(f"【明细】{detail}")
    if project:
        parts.append(f"【归属】{project}")
    return "\n".join(parts)


def _compose_attachment(rec: Record) -> str:
    """Phase 3.4 — display 有/N or 无 (URL hidden, double-click opens it).

    ``attachment_count`` and ``has_attachment`` are pulled from the workbook
    cache columns. Both can be missing for older sheets, so we treat any
    non-empty hint as "有".
    """
    cnt_raw = (rec.get("attachment_count") or "").strip()
    has_raw = (rec.get("has_attachment") or "").strip().casefold()
    try:
        cnt_int = int(float(cnt_raw)) if cnt_raw else 0
    except ValueError:
        cnt_int = 0
    if has_raw in {"yes", "是", "有", "true", "1"} or cnt_int > 0:
        return f"有/{cnt_int}" if cnt_int > 0 else "有"
    return "无"


def _fmt_amount(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v or "")
    if not f:
        return ""
    return f"{f:,.2f}"


def _to_float(v) -> float:
    try:
        return float(str(v or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _split_amount_tokens(text: str) -> List[float]:
    values: List[float] = []
    for token in split_multi_token(text):
        amount = _to_float(token)
        values.append(amount)
    return values


def _display_split_amount(rec: Record, sr: SplitRow) -> Tuple[str, float]:
    """统一流程拆分金额：所有视角都以 ``sr.split_amount``（拆分行金额）为准。

    返回 (展示文本, 用于比对的合计数值)。比对数值仍取一级行的原始
    ``flow_split_amount`` 合计，以便校验“一级行流程拆分金额合计与流程金额”是否一致。
    """
    if sr.level == 1:
        raw = (rec.get("flow_split_amount") or "").strip()
        vals = _split_amount_tokens(raw)
        if vals:
            return _fmt_amount(sr.split_amount), round(sum(vals), 2)
    return _fmt_amount(sr.split_amount), float(sr.split_amount or 0.0)


def _rollup_cost_code_keys(code: str, cost_codes: CostCodeIndex) -> List[str]:
    """Return direct + descendant cost-code keys for a group header."""
    if code == _NO_COST_CODE_LABEL:
        return [code]
    ent = cost_codes.get(code)
    if not ent:
        return [code]
    parts = code.split("-")
    if len(parts) != 3:
        return [code]
    if ent.level == 1:
        prefix = f"{parts[0]}-"
        return [e.code for e in cost_codes.ordered if e.code.startswith(prefix)]
    if ent.level == 2:
        prefix = f"{parts[0]}-{parts[1]}-"
        return [e.code for e in cost_codes.ordered if e.code.startswith(prefix)]
    return [code]


def _sum_leaf_split_amount(bucket: Sequence[Tuple[Record, SplitRow]]) -> float:
    """Sum visible leaf split rows once, avoiding parent/child double-counting."""
    return cost_rollup.split_amount(bucket)


def _sum_unique_flow_amount(bucket: Sequence[Tuple[Record, SplitRow]]) -> float:
    return cost_rollup.flow_amount(bucket)


def _leaf_items(bucket: Sequence[Tuple[Record, SplitRow]]) -> List[Tuple[Record, SplitRow]]:
    """Return leaf rows from a visible bucket, avoiding parent double counts."""
    return cost_rollup.leaf_items(bucket)


def _contract_subject_matches(contract: dict, codes) -> bool:
    subjects = split_multi_token(str(contract.get("split_subject", "") or ""))
    if not subjects:
        subjects = split_multi_token(str(contract.get("cost_code", "") or ""))
    if not subjects:
        return False
    code_set = {str(c or "").casefold() for c in (codes if isinstance(codes, (list, tuple, set)) else [codes])}
    for subject in subjects:
        subject_cf = subject.casefold()
        for code_cf in code_set:
            if subject_cf == code_cf or subject_cf.startswith(f"{code_cf} "):
                return True
    return False


def _subject_matches_codes(subject: str, codes) -> bool:
    code_set = {str(c or "").casefold() for c in (codes if isinstance(codes, (list, tuple, set)) else [codes])}
    subject_cf = str(subject or "").casefold()
    return any(subject_cf == code or subject_cf.startswith(f"{code} ") for code in code_set)


def _contract_split_amount_for_codes(contract: dict, codes) -> float:
    """Return only the explicit contract split amount mapped to ``codes``."""
    splits = contract.get("splits") or []
    if splits:
        total = 0.0
        for subject, amount in splits:
            if _subject_matches_codes(str(subject or ""), codes):
                total += _to_float(amount)
        return round(total, 2)
    if _contract_subject_matches(contract, codes):
        split_amount = contract.get("split_amount")
        if split_amount is None:
            split_amount = contract.get("amount", 0.0)
        return round(_to_float(split_amount), 2)
    return 0.0


def _incurred_dynamic_for_code(
    bucket: Sequence[Tuple[Record, SplitRow]],
    contracts_by_row: Dict[str, dict],
    codes,
) -> float:
    """科目视角已发生成本.

    Contract rows contribute once per contract split subject. Uncontracted
    payment rows contribute their own flow split amount.
    """
    total = 0.0
    seen_contracts: Set[str] = set()
    for _rec, sr in _leaf_items(bucket):
        contract = contracts_by_row.get(sr.row_id)
        if contract:
            cid = str(contract.get("contract_id") or "")
            if cid and cid in seen_contracts:
                continue
            amount = _contract_split_amount_for_codes(contract, codes)
            if not amount:
                continue
            seen_contracts.add(cid)
            total += amount
        else:
            total += _to_float(sr.split_amount)
    return round(total, 2)


# ---------------------------------------------------------------------------
# Cost-code view
# ---------------------------------------------------------------------------

def _group_flat_by_cost_code(
    flat: Sequence[Tuple[Record, SplitRow]],
    cost_codes: CostCodeIndex,
) -> Tuple[Dict[str, List[Tuple[Record, SplitRow]]], List[str]]:
    """Group split rows by dynamic Cost Code and return display order."""
    grouped: Dict[str, List[Tuple[Record, SplitRow]]] = defaultdict(list)
    for rec, sr in flat:
        code_tokens = split_multi_token(sr.cost_code) or [_NO_COST_CODE_LABEL]
        for t in code_tokens:
            ent = cost_codes.get(t)
            key = ent.code if ent else t
            grouped[key].append((rec, sr))

    ordered = [e.code for e in cost_codes.ordered]
    ordered_set = set(ordered)
    extras = sorted(k for k in grouped if k not in ordered_set and k != _NO_COST_CODE_LABEL)
    if _NO_COST_CODE_LABEL in grouped:
        extras.append(_NO_COST_CODE_LABEL)
    return grouped, ordered + extras


def _snapshot_for_rollup(rollup_keys: Sequence[str], external_costs: Dict[str, dict]) -> Optional[dict]:
    """Return one imported snapshot, summing children when needed."""
    hits = [external_costs[k] for k in rollup_keys if k in external_costs]
    if not hits:
        return None
    if len(hits) == 1:
        return hits[0]
    incurred = sum(_to_float(h.get("incurred_cost")) for h in hits)
    pending_values = [h.get("pending_cost") for h in hits if h.get("pending_cost") is not None]
    dynamic_values = [h.get("dynamic_cost") for h in hits if h.get("dynamic_cost") is not None]
    return {
        "incurred_cost": round(incurred, 2),
        "pending_cost": round(sum(_to_float(v) for v in pending_values), 2) if pending_values else None,
        "dynamic_cost": round(sum(_to_float(v) for v in dynamic_values), 2) if dynamic_values else None,
    }


def _build_flow_cost_code_view(
    flat: Sequence[Tuple[Record, SplitRow]],
    cost_codes: CostCodeIndex,
    contracts_by_row: Dict[str, dict],
    download_status: Dict[int, dict],
    user_modified_cells: Optional[Set[Tuple[int, str]]] = None,
    adjustment_logs: Optional[Dict[str, str]] = None,
) -> List[GridRow]:
    """FLOW-mode-only grouping by dynamic Cost Code order."""
    grouped, iter_order = _group_flat_by_cost_code(flat, cost_codes)
    out: List[GridRow] = []
    seen = set()
    for code in iter_order:
        if code in seen:
            continue
        seen.add(code)
        bucket = grouped.get(code) or []
        if not bucket:
            continue
        ent = cost_codes.get(code)
        header = GridRow(
            row_id=f"flow-cc-{code}",
            record_id=-1,
            level=0,
            is_group=True,
            background=LEVEL_BG.get(ent.level if ent else 3, "#ECEFF1"),
        )
        header.cells["sw_cost_code"] = code
        header.cells["flow_detail"] = ent.description if ent else ""
        header.cells["flow_amount"] = _fmt_amount(_sum_unique_flow_amount(bucket))
        header.cells["split_amount"] = _fmt_amount(_sum_leaf_split_amount(bucket))
        header.cell_bold.update({"sw_cost_code", "flow_amount", "split_amount"})
        out.append(header)
        for rec, sr in bucket:
            out.append(_populate(rec, sr, contracts_by_row.get(sr.row_id),
                                 download_status.get(rec.record_id),
                                 user_modified_cells, adjustment_logs))
    return out


def _build_cost_code_view(
    flat: Sequence[Tuple[Record, SplitRow]],
    cost_codes: CostCodeIndex,
    budgets: Dict[Tuple[str, str], dict],
    contracts_by_row: Dict[str, dict],
    download_status: Dict[int, dict],
    user_modified_cells: Optional[Set[Tuple[int, str]]] = None,
    adjustment_logs: Optional[Dict[str, str]] = None,
    analysis_overrides: Optional[Dict[str, Dict[str, str]]] = None,
    external_costs: Optional[Dict[str, dict]] = None,
) -> List[GridRow]:
    # Group rows by their leaf cost code (taking the first token if multi-coded).
    grouped, iter_order = _group_flat_by_cost_code(flat, cost_codes)

    out: List[GridRow] = []
    # Iterate by Explanation-of-Scope order
    seen = set()
    for code in iter_order:
        if code in seen:
            continue
        seen.add(code)
        bucket = grouped.get(code) or []
        if not bucket and code == _NO_COST_CODE_LABEL:
            continue
        ent = cost_codes.get(code)
        cc_desc = ent.description if ent else ""
        cc_desc_zh = ent.desc_zh if ent else ""
        # Group header row
        header = GridRow(
            row_id=f"cc-{code}",
            record_id=-1,
            level=0,
            is_group=True,
            background=LEVEL_BG.get(ent.level if ent else 3, "#ECEFF1"),
        )
        header.cells["cc_code"] = code
        header.cells["cc_desc"] = cc_desc
        header.cells["cc_desc_zh"] = cc_desc_zh
        # Budget cells (Phase 6.3 — auto-evaluate ``=qty*price`` when budget blank)
        if ent:
            b = budgets.get(("*", code)) or {}
            qty = b.get("quantity")
            unit_price = b.get("unit_price")
            budget_val = b.get("budget")
            if budget_val is None and qty is not None and unit_price is not None:
                try:
                    from costflow.services.formula_engine import safe_eval
                    budget_val = safe_eval(
                        "=quantity*unit_price",
                        {"quantity": qty, "unit_price": unit_price},
                    )
                except Exception:
                    budget_val = None
            header.cells["bg_item"] = b.get("item", "")
            header.cells["bg_desc"] = b.get("description", "")
            header.cells["bg_qty"] = str(qty) if qty is not None else ""
            header.cells["bg_unit"] = b.get("unit", "")
            header.cells["bg_price"] = _fmt_amount(unit_price)
            header.cells["bg_amount"] = _fmt_amount(budget_val)
            header.cells["bg_remark"] = b.get("remark", "")
        # Aggregate row total = sum of descendant leaf split_amounts. Parent
        # split rows are excluded so L1/L2 rows do not double-count children.
        header.cells["sw_cost_code"] = code
        total_bucket: List[Tuple[Record, SplitRow]] = []
        rollup_keys = _rollup_cost_code_keys(code, cost_codes)
        for rollup_key in rollup_keys:
            total_bucket.extend(grouped.get(rollup_key) or [])
        total_amt = _sum_leaf_split_amount(total_bucket)
        header.cells["flow_amount"] = _fmt_amount(_sum_unique_flow_amount(total_bucket))
        header.cells["split_amount"] = _fmt_amount(total_amt)
        snapshot = _snapshot_for_rollup(rollup_keys, external_costs or {})
        incurred = cost_rollup.contract_incurred_amount(total_bucket, contracts_by_row)
        budget_amount = _to_float(header.cells.get("bg_amount"))
        has_budget = bool(header.cells.get("bg_amount"))
        unincurred = max(0.0, budget_amount - incurred) if has_budget else 0.0
        header.cells["subject_incurred_dynamic_cost"] = _fmt_amount(incurred)
        override = (analysis_overrides or {}).get(header.row_id, {}).get("subject_unincurred_dynamic_cost")
        if override is not None:
            header.cells["subject_unincurred_dynamic_cost"] = override
            unincurred = _to_float(override)
        else:
            header.cells["subject_unincurred_dynamic_cost"] = _fmt_amount(unincurred)
        header.cells["subject_unincurred_remark"] = (
            (analysis_overrides or {}).get(header.row_id, {}).get("subject_unincurred_remark", "")
        )
        dynamic_total = incurred + (unincurred if unincurred is not None else 0.0)
        header.cells["subject_dynamic_cost"] = _fmt_amount(dynamic_total)
        header.cell_bold.add("split_amount")
        out.append(header)
        # Children — inherit the cost-code subject columns so they don't read
        # as blank under the group header.
        merge_group = f"cc-{code}"
        for rec, sr in bucket:
            grow = _populate(rec, sr, contracts_by_row.get(sr.row_id),
                             download_status.get(rec.record_id),
                             user_modified_cells, adjustment_logs)
            grow.cells["cc_code"] = code
            grow.cells["cc_desc"] = cc_desc
            grow.cells["cc_desc_zh"] = cc_desc_zh
            for dyn_key in (
                "subject_dynamic_cost",
                "subject_incurred_dynamic_cost",
                "subject_unincurred_dynamic_cost",
                "subject_unincurred_remark",
            ):
                grow.cells[dyn_key] = header.cells.get(dyn_key, "")
            grow.shared_columns.update({
                "cc_code", "cc_desc", "cc_desc_zh",
                "subject_dynamic_cost", "subject_incurred_dynamic_cost",
                "subject_unincurred_dynamic_cost", "subject_unincurred_remark",
            })
            # Keep any existing per-record merge group (e.g. rec-<id>) but also
            # attach to the cost-code group so the subject columns vertical-
            # merge across all child rows in the bucket.
            if not grow.merge_group:
                grow.merge_group = merge_group
            out.append(grow)
    return out


# ---------------------------------------------------------------------------
# Contract view
# ---------------------------------------------------------------------------

def _build_contract_view(
    flat: Sequence[Tuple[Record, SplitRow]],
    contracts_by_row: Dict[str, dict],
    download_status: Dict[int, dict],
    user_modified_cells: Optional[Set[Tuple[int, str]]] = None,
    adjustment_logs: Optional[Dict[str, str]] = None,
) -> List[GridRow]:
    # Bucket by contract name (None for unlinked).
    buckets: Dict[str, List[Tuple[Record, SplitRow]]] = defaultdict(list)
    for rec, sr in flat:
        c = contracts_by_row.get(sr.row_id)
        key = c.get("name") if c and c.get("name") else _NO_CONTRACT_LABEL
        buckets[key].append((rec, sr))

    out: List[GridRow] = []
    # Sort: real contracts by name first; unassigned rows are sorted by Cost Code.
    keys = sorted([k for k in buckets if k != _NO_CONTRACT_LABEL]) + (
        [_NO_CONTRACT_LABEL] if _NO_CONTRACT_LABEL in buckets else []
    )

    for key in keys:
        bucket = buckets[key]
        if key == _NO_CONTRACT_LABEL:
            bucket = sorted(bucket, key=lambda item: (
                (item[1].cost_code or "").casefold(),
                str(item[0].get("request_no") or "").casefold(),
            ))
        paid = _sum_leaf_split_amount(bucket)
        total = 0.0
        planned_total = 0.0
        planned_nos: List[str] = []
        planned_names: List[str] = []
        seen_contracts: Set[str] = set()
        for _, sr in bucket:
            c = contracts_by_row.get(sr.row_id)
            cid = str(c.get("contract_id") or "") if c else ""
            if c and cid not in seen_contracts:
                seen_contracts.add(cid)
                total += _to_float(c.get("amount", 0.0))
                planned_total += _to_float(c.get("planned_amount"))
                if c.get("planned_no"):
                    planned_nos.append(str(c.get("planned_no")))
                if c.get("planned_name"):
                    planned_names.append(str(c.get("planned_name")))
        if key == _NO_CONTRACT_LABEL:
            total = paid
        header = GridRow(
            row_id=f"contract-{key}",
            record_id=-1,
            level=0,
            is_group=True,
            background="#FFF4E0" if key != _NO_CONTRACT_LABEL else "#ECEFF1",
        )
        header.cells["contract_name"] = key
        header.cells["contract_planned_no"] = " | ".join(dict.fromkeys(planned_nos))
        header.cells["contract_planned_name"] = " | ".join(dict.fromkeys(planned_names))
        header.cells["contract_amount"] = _fmt_amount(total)
        header.cells["contract_planned"] = _fmt_amount(planned_total)
        header.cells["incurred_dynamic_cost"] = _fmt_amount(total if key != _NO_CONTRACT_LABEL else paid)
        header.cells["paid_total"] = _fmt_amount(paid)
        if key != _NO_CONTRACT_LABEL:
            split_total = 0.0
            split_seen: Set[str] = set()
            for _, sr in bucket:
                c = contracts_by_row.get(sr.row_id)
                cid = str(c.get("contract_id") or "") if c else ""
                if not c or cid in split_seen:
                    continue
                split_seen.add(cid)
                split_total += sum(_to_float(amount) for _subject, amount in c.get("splits", []) or [])
            if total and split_total < total - 0.01:
                header.tooltips["contract_amount"] = (
                    f"合同金额 {total:,.2f}，已拆分到科目 {split_total:,.2f}，"
                    f"未分配 {total - split_total:,.2f}。未分配金额不会自动平摊到任何科目。"
                )
                header.cell_backgrounds["contract_amount"] = COLOR_WARN
        header.cell_bold.update({"contract_name", "contract_amount", "incurred_dynamic_cost", "paid_total"})
        if total:
            ratio = paid / total
            header.cells["paid_ratio"] = f"{ratio * 100:.2f}%"
            header.cells["remain_amount"] = _fmt_amount(total - paid)
            header.cells["remain_ratio"] = f"{(1 - ratio) * 100:.2f}%"
            if paid > total:
                header.cells["over_paid"] = "是"
                header.cell_backgrounds["over_paid"] = ui_colors.OVERPAID_BG
                header.cell_fg["over_paid"] = ui_colors.OVERPAID_FG
                header.cell_bold.add("over_paid")
            else:
                header.cells["over_paid"] = "否"
        out.append(header)
        if key != _NO_CONTRACT_LABEL:
            split_rows = []
            seen_contract_split_ids: Set[str] = set()
            for _, sr in bucket:
                c = contracts_by_row.get(sr.row_id)
                cid = str(c.get("contract_id") or "") if c else ""
                if not c or not cid or cid in seen_contract_split_ids:
                    continue
                seen_contract_split_ids.add(cid)
                for idx, (subject, amount) in enumerate(c.get("splits", []) or [], start=1):
                    split_row = GridRow(
                        row_id=f"contractsplit-{cid}-{idx}",
                        record_id=-1,
                        level=0,
                        is_group=False,
                        background="#EAF3FF",
                    )
                    split_row.cells["contract_name"] = c.get("name", key)
                    split_row.cells["contract_kind"] = c.get("kind", "")
                    split_row.cells["contract_split_subject"] = subject
                    split_row.cells["contract_split_amount"] = _fmt_amount(amount)
                    split_row.cells["incurred_dynamic_cost"] = _fmt_amount(amount)
                    split_row.cell_bold.update({"contract_split_subject", "contract_split_amount"})
                    split_rows.append(split_row)
            out.extend(split_rows)
        for rec, sr in bucket:
            grow = _populate(rec, sr, contracts_by_row.get(sr.row_id),
                             download_status.get(rec.record_id),
                             user_modified_cells, adjustment_logs)
            out.append(grow)
    return out


# ---------------------------------------------------------------------------
# Cross-project cost summary view
# ---------------------------------------------------------------------------

def _budget_total_for_project(project_id: str, budgets: Dict[Tuple[str, str], dict]) -> float:
    total = 0.0
    for (project_key, _code), budget in budgets.items():
        if project_key == project_id:
            total += _to_float(budget.get("budget"))
    return round(total, 2)


def _project_area_from_overrides(project_id: str, project_name: str, analysis_overrides: Dict[str, Dict[str, str]]) -> float:
    keys = {
        str(project_id or ""),
        str(project_name or ""),
        f"summary-{project_id}",
        f"summary-{project_name}",
    }
    for key in keys:
        row = analysis_overrides.get(key) or {}
        value = row.get("summary_area") or row.get("metric_area") or row.get("area")
        if value not in (None, ""):
            return _to_float(value)
    return 0.0


def _build_cost_summary_view(
    flat: Sequence[Tuple[Record, SplitRow]],
    budgets: Dict[Tuple[str, str], dict],
    contracts_by_row: Dict[str, dict],
    analysis_overrides: Optional[Dict[str, Dict[str, str]]] = None,
    external_costs: Optional[Dict[str, dict]] = None,
    project_resolver=None,
    token_overrides: Optional[Dict[str, str]] = None,
    split_engine=None,
) -> List[GridRow]:
    """Build cost-summary rows.

    ``token_overrides`` 把 sw_project_addr 拆分后的 token (casefold) 重路由到
    指定 project_key (bucket id); 值为空字符串表示"从所有 bucket 中排除该
    token"。
    """
    analysis_overrides = analysis_overrides or {}
    token_overrides = {
        str(k or "").strip().casefold(): str(v or "")
        for k, v in (token_overrides or {}).items()
    }
    buckets: Dict[str, dict] = {}
    index = getattr(project_resolver, "index", None)
    # item 1C-2/Step B: project_id → CURRENT master name, so a bucket's label
    # follows a master rename and rows stay grouped by the frozen id.
    name_by_id = (
        {str(p.project_id): str(p.name) for p in getattr(index, "all", []) if getattr(p, "project_id", "")}
        if index is not None
        else {}
    )
    if index is not None:
        for project in index.parent_projects():
            buckets.setdefault(project.project_id, {
                "project_id": project.project_id,
                "project_key": project.project_id,
                "project_name": project.name,
                "raw_tokens": set(),
                "mapped_tokens": set(),
                "states": set(),
                "methods": set(),
                "incurred": 0.0,
                "paid": 0.0,
                "contract_total": 0.0,
                "seen_contracts": set(),
            })
    for rec, sr in _leaf_items(flat):
        # 方案甲: 叶子可能是拆分科目行(L3,无项目识别)→爬到父拆分项目行(L2)取项目识别+名。
        prow = cost_rollup.project_recognition_row(sr, split_engine)
        raw_project = (prow.project_name or rec.get("sw_project_addr") or rec.get("desc_project_addr") or "").strip()
        source_tokens = split_multi_token(raw_project) or ([raw_project] if raw_project else ["(未填写项目)"])
        token_share = 1.0 / max(1, len(source_tokens))
        for source_token in source_tokens:
            token_key = source_token.strip().casefold()
            override_target = token_overrides.get(token_key) if token_overrides else None
            if override_target == "":
                # 用户显式排除此 token, 不归入任何 bucket
                continue
            resolution = project_resolver.resolve_token(source_token) if project_resolver is not None else None
            rec_state = (prow.recognized_project_state or "").strip()
            if override_target:
                # 用户强制重路由到指定 bucket; 使用其 project_id 作为 key
                project_id = override_target
                # 名称仍用 resolver 推断, 找不到就用 override key 兜底
                if resolution is not None and getattr(resolution, "project_name", ""):
                    project_name = resolution.project_name
                else:
                    project_name = override_target if not override_target.startswith("raw:") else override_target[4:]
                match_state = "user_override"
                match_method = "用户手动映射"
            elif rec_state and len(source_tokens) == 1 and name_by_id:
                # Step B: 行已带"冻结识别"且主数据已加载 → 按 recognized_project_id
                # 聚合(与识别项目名称列同源)；标签用该 id 的当前主数据名(改名跟随)；
                # 未识别/空 → 单一桶。(无主数据时退回按原始地址分桶。)
                rid = (prow.recognized_project_id or "").strip()
                if rid:
                    project_id = rid
                    project_name = name_by_id.get(rid) or (prow.recognized_project_name or source_token)
                    match_state = rec_state
                    match_method = "识别"
                else:
                    project_id = "raw:未识别/空"
                    project_name = "未识别/空"
                    match_state = rec_state
                    match_method = ""
            elif resolution is not None and getattr(resolution, "project_id", ""):
                project_id = resolution.project_id
                project_name = resolution.project_name
                match_state = resolution.state
                match_method = resolution.method
            else:
                raw_core = normalize_address_core(source_token)
                raw_key = raw_core or source_token or "(未填写项目)"
                project_id = f"raw:{raw_key}"
                project_name = raw_key if raw_core else (source_token or "(未填写项目)")
                match_state = getattr(resolution, "state", "unmatched") if resolution is not None else "unmatched"
                match_method = getattr(resolution, "method", "") if resolution is not None else ""
            bucket = buckets.setdefault(project_id, {
                "project_id": project_id if not project_id.startswith("raw:") else "",
                "project_key": project_id,
                "project_name": project_name,
                "raw_tokens": set(),
                "mapped_tokens": set(),
                "record_ids": set(),
                "states": set(),
                "methods": set(),
                "incurred": 0.0,
                "paid": 0.0,
                "contract_total": 0.0,
                "seen_contracts": set(),
            })
            bucket.setdefault("mapped_tokens", set()).add(source_token)
            bucket.setdefault("record_ids", set()).add(rec.record_id)
            bucket["raw_tokens"].add(source_token)
            bucket["states"].add(match_state)
            if match_method:
                bucket["methods"].add(match_method)
            contract = contracts_by_row.get(sr.row_id)
            if contract:
                cid = str(contract.get("contract_id") or "")
                contract_seen_key = f"{cid}:{project_id}"
                if cid and contract_seen_key not in bucket["seen_contracts"]:
                    bucket["seen_contracts"].add(contract_seen_key)
                    amount = _to_float(contract.get("amount")) * token_share
                    paid = _to_float(contract.get("paid")) * token_share
                    bucket["contract_total"] += amount
                    bucket["incurred"] += amount
                    bucket["paid"] += paid
            else:
                amount = _to_float(sr.split_amount) * token_share
                bucket["incurred"] += amount
                bucket["paid"] += amount

    def _summary_sort_key(item) -> tuple:
        key, bucket = item
        project_id = str(bucket.get("project_id") or "")
        raw = str(bucket.get("project_key") or key).startswith("raw:")
        if raw:
            return (1, "", str(bucket.get("project_name") or "").casefold())
        parts = re.split(r"(\d+)", project_id.casefold())
        natural = tuple(int(p) if p.isdigit() else p for p in parts)
        return (0, natural, str(bucket.get("project_name") or "").casefold())

    out: List[GridRow] = []
    for key, bucket in sorted(buckets.items(), key=_summary_sort_key):
        project_id = bucket["project_id"]
        project_name = bucket["project_name"]
        # #7: 隐藏没发生过流程的空标准项目(无任何叶子行映射进来) (owner 2026-06-06)。
        if not bucket.get("record_ids"):
            continue
        budget = _budget_total_for_project(project_id or bucket["project_key"], budgets)
        incurred = round(bucket["incurred"], 2)
        override = (analysis_overrides.get(f"summary-{bucket['project_key']}") or {})
        dyn = cost_rollup.dynamic_cost(incurred, budget, override.get("summary_unincurred_cost"))
        unincurred = dyn.unincurred
        dynamic = dyn.dynamic
        area = _project_area_from_overrides(project_id or bucket["project_key"], project_name, analysis_overrides)
        paid = round(bucket["paid"], 2)
        remain = max(0.0, dynamic - paid)
        over_budget = dynamic - budget if budget else 0.0
        states = set(bucket["states"])
        if not states:
            status = "Project清单"
            bg = ui_colors.LEVEL_L0
        elif "ambiguous" in states or "unmatched" in states:
            status = "未确认项目"
            bg = ui_colors.UNCONFIRMED_BG
        elif "suggested" in states:
            status = "自动建议，待确认"
            bg = ui_colors.SUGGESTION
        else:
            status = "已确认"
            bg = ui_colors.LEVEL_L0
        row = GridRow(
            row_id=f"summary-{bucket['project_key']}",
            record_id=-1,
            level=0,
            is_group=False,
            background=bg,
        )
        row.cells["summary_project_id"] = project_id
        row.cells["summary_project_name"] = project_name
        row.cells["summary_project_type"] = override.get("summary_project_type", "")
        row.cells["summary_cost_owner"] = override.get("summary_cost_owner", "")
        row.cells["summary_latest_progress"] = override.get("summary_latest_progress", "")
        row.cells["summary_area_type"] = override.get("summary_area_type", "")
        row.cells["summary_area"] = f"{area:,.2f}" if area else ""
        row.cells["summary_budget_amount"] = _fmt_amount(budget)
        row.cells["summary_budget_unit_metric"] = f"{budget / area:,.2f}" if area else ""
        row.cells["summary_dynamic_cost"] = _fmt_amount(dynamic)
        row.cells["summary_dynamic_unit_metric"] = f"{dynamic / area:,.2f}" if area else ""
        row.cells["summary_incurred_cost"] = _fmt_amount(incurred)
        row.cells["summary_pending_cost"] = _fmt_amount(unincurred)
        row.cells["summary_pending_cost_note"] = override.get("summary_pending_cost_note", "")
        row.cells["summary_budget_overrun"] = _fmt_amount(over_budget) if over_budget > 0 else ""
        row.cells["summary_paid_amount"] = _fmt_amount(paid)
        row.cells["summary_paid_dynamic_ratio"] = f"{(paid / dynamic) * 100:.2f}%" if dynamic else ""
        row.cells["summary_remaining_payment"] = _fmt_amount(remain)
        row.cells["summary_weekly_report"] = "双击查看" if project_id else ""
        mapped_tokens = sorted(bucket.get("mapped_tokens") or bucket["raw_tokens"], key=str.casefold)
        row.cells["summary_source_project_tokens"] = " | ".join(mapped_tokens)
        row.cells["summary_mapping_status"] = status
        # Backward-compatible aliases kept for filters/drilldowns that may still
        # read older keys while the UI displays the redesign field names.
        row.cells["summary_budget"] = row.cells["summary_budget_amount"]
        row.cells["summary_unincurred_cost"] = row.cells["summary_pending_cost"]
        row.cells["summary_area_unit_cost"] = row.cells["summary_dynamic_unit_metric"]
        row.cells["summary_paid"] = row.cells["summary_paid_amount"]
        row.cells["summary_remain"] = row.cells["summary_remaining_payment"]
        row.cells["summary_payment_ratio"] = row.cells["summary_paid_dynamic_ratio"]
        row.cells["summary_over_budget"] = row.cells["summary_budget_overrun"]
        row.cells["summary_mapped_projects"] = row.cells["summary_source_project_tokens"]
        row.raw_cells.update({
            "project_id": project_id,
            "project_key": bucket["project_key"],
            "project_name": project_name,
            "match_state": status,
            "raw_tokens": sorted(bucket["raw_tokens"]),
            "filter_names": mapped_tokens,
            "record_ids": sorted(bucket.get("record_ids") or []),
        })
        if status != "已确认":
            row.tooltips["summary_mapping_status"] = (
                f"原始项目名：{' | '.join(sorted(bucket['raw_tokens']))}\n"
                f"匹配方式：{' / '.join(sorted(bucket['methods'])) or '未匹配'}"
            )
            row.cell_bold.add("summary_mapping_status")
        if over_budget > 0:
            row.cell_backgrounds["summary_budget_overrun"] = ui_colors.UNCONFIRMED_BG
            row.cell_fg["summary_budget_overrun"] = ui_colors.DANGER_FG
            row.cell_bold.add("summary_budget_overrun")
        row.cell_bold.update({"summary_project_name", "summary_dynamic_cost"})
        out.append(row)
    return out


def _build_supplier_view(
    flat: Sequence[Tuple[Record, SplitRow]],
    contracts_by_row: Dict[str, dict],
    download_status: Dict[int, dict],
    user_modified_cells: Optional[Set[Tuple[int, str]]] = None,
    adjustment_logs: Optional[Dict[str, str]] = None,
    vendor_resolver=None,
) -> List[GridRow]:
    clusters_by_key: Dict[str, dict] = {}
    vendor_index = getattr(vendor_resolver, "index", None)
    if vendor_index is not None:
        for vendor in vendor_index.all:
            key = vendor.vendor_id or f"vendor:{vendor.name.casefold()}"
            clusters_by_key.setdefault(key, {
                "vendor_id": vendor.vendor_id,
                "supplier": vendor.name,
                "profiles": [_supplier_profile(vendor.name)],
                "bucket": [],
                "variants": set(),
                "mapped_names": set(),
                "counts": defaultdict(int),
                "states": set(),
                "methods": set(),
            })
    clusters: List[dict] = list(clusters_by_key.values())
    for rec, sr in flat:
        raw_supplier = (rec.get("payee") or "").strip() or "(未填写收款单位)"
        resolution = vendor_resolver.resolve(raw_supplier) if vendor_resolver is not None else None
        target = None
        if resolution is not None and getattr(resolution, "vendor_id", ""):
            key = resolution.vendor_id
            target = clusters_by_key.setdefault(key, {
                "vendor_id": resolution.vendor_id,
                "supplier": resolution.vendor_name,
                "profiles": [_supplier_profile(resolution.vendor_name)],
                "bucket": [],
                "variants": set(),
                "mapped_names": set(),
                "counts": defaultdict(int),
                "states": set(),
                "methods": set(),
            })
            target["states"].add(resolution.state)
            if resolution.method:
                target["methods"].add(resolution.method)
        else:
            profile = _supplier_profile(raw_supplier)
            for cluster in clusters:
                if cluster.get("vendor_id"):
                    continue
                if any(_supplier_profiles_match(profile, existing) for existing in cluster["profiles"]):
                    target = cluster
                    break
        if target is None:
            target = {
                "vendor_id": "",
                "supplier": raw_supplier,
                "profiles": [],
                "bucket": [],
                "variants": set(),
                "mapped_names": set(),
                "counts": defaultdict(int),
                "states": {"unmatched"},
                "methods": set(),
            }
            clusters.append(target)
        target["profiles"].append(_supplier_profile(raw_supplier))
        target["bucket"].append((rec, sr))
        target["variants"].add(raw_supplier)
        target.setdefault("mapped_names", set()).add(raw_supplier)
        target["counts"][raw_supplier] += 1
    out: List[GridRow] = []
    for idx, cluster in enumerate(sorted(clusters, key=lambda c: (str(c.get("supplier") or _supplier_display_name(c)).casefold(), str(c.get("vendor_id") or ""))), start=1):
        supplier = cluster.get("supplier") or _supplier_display_name(cluster)
        supplier_key = cluster.get("vendor_id") or _supplier_profile(supplier)["key"] or f"supplier-{idx}"
        bucket = cluster["bucket"]
        if not bucket and not _to_float(cluster.get("amount", 0.0)):
            continue
        flow_ids = {rec.record_id for rec, _ in bucket}
        header = GridRow(
            row_id=f"supplier-{supplier_key}-{idx}",
            record_id=-1,
            level=0,
            is_group=True,
            background="#E8F0FE",
        )
        header.cells["vendor_id"] = cluster.get("vendor_id", "")
        header.cells["supplier_name"] = supplier
        mapped_names = sorted(cluster.get("mapped_names") or cluster["variants"], key=str.casefold)
        header.cells["supplier_mapped_names"] = " | ".join(mapped_names)
        project_summary = _supplier_project_summary(bucket)
        header.cells.update(project_summary)
        variants = sorted(v for v in cluster["variants"] if v and v != supplier)
        if variants:
            state_note = ""
            states = set(cluster.get("states") or set())
            if "suggested" in states:
                state_note = "\n匹配状态：自动建议，待确认"
                header.cell_backgrounds["vendor_id"] = ui_colors.SUGGESTION
            elif "unmatched" in states or "ambiguous" in states:
                state_note = "\n匹配状态：未确认供应商"
                header.cell_backgrounds["vendor_id"] = ui_colors.UNCONFIRMED_BG
            header.tooltips["supplier_name"] = "已合并识别名称：" + " / ".join([supplier] + variants) + state_note
        header.cells["supplier_flow_count"] = str(len(flow_ids))
        header.cells["flow_amount"] = _fmt_amount(sum(_to_float(rec.get("amount")) for rec in {rec.record_id: rec for rec, _ in bucket}.values()))
        split_total = _sum_leaf_split_amount(bucket)
        if not split_total and not header.cells.get("flow_amount"):
            continue
        header.cells["split_amount"] = _fmt_amount(split_total)
        statuses = sorted({rec.status_text for rec, _ in bucket if rec.status_text})
        header.cells["flow_status"] = " / ".join(statuses[:4])
        header.cell_bold.update({
            "vendor_id", "supplier_name", "supplier_flow_count", "flow_amount", "split_amount",
            "supplier_projects", "supplier_project_amounts", "supplier_project_split_amounts",
        })
        out.append(header)
        for rec, sr in bucket:
            grow = _populate(rec, sr, contracts_by_row.get(sr.row_id),
                             download_status.get(rec.record_id),
                             user_modified_cells, adjustment_logs)
            grow.cells["vendor_id"] = cluster.get("vendor_id", "")
            grow.cells["supplier_name"] = supplier
            grow.cells["supplier_mapped_names"] = " | ".join(mapped_names)
            grow.cells["supplier_projects"] = _supplier_project_name(rec, sr)
            grow.cells["supplier_project_flow_counts"] = "1"
            grow.cells["supplier_project_amounts"] = _fmt_amount(rec.get("amount"))
            grow.cells["supplier_project_split_amounts"] = _fmt_amount(sr.split_amount)
            out.append(grow)
    return out


def _supplier_project_name(rec: Record, sr: SplitRow) -> str:
    name = str(getattr(sr, "project_name", "") or "").strip()
    if name:
        return name
    return str(rec.get("sw_project_addr") or rec.get("desc_project_addr") or "(未填写项目)").strip()


def _supplier_project_summary(bucket: Sequence[Tuple[Record, SplitRow]]) -> Dict[str, str]:
    by_project: Dict[str, List[Tuple[Record, SplitRow]]] = defaultdict(list)
    for rec, sr in bucket:
        by_project[_supplier_project_name(rec, sr)].append((rec, sr))
    names = sorted(by_project.keys(), key=str.casefold)
    flow_counts: List[str] = []
    flow_amounts: List[str] = []
    split_amounts: List[str] = []
    for name in names:
        rows = by_project[name]
        flow_ids = {rec.record_id for rec, _ in rows}
        unique_records = {rec.record_id: rec for rec, _ in rows}
        flow_counts.append(str(len(flow_ids)))
        flow_amounts.append(_fmt_amount(sum(_to_float(rec.get("amount")) for rec in unique_records.values())))
        split_amounts.append(_fmt_amount(_sum_leaf_split_amount(rows)))
    return {
        "supplier_projects": " | ".join(names),
        "supplier_project_flow_counts": " | ".join(flow_counts),
        "supplier_project_amounts": " | ".join(flow_amounts),
        "supplier_project_split_amounts": " | ".join(split_amounts),
    }


_SUPPLIER_STOP_WORDS = {
    "the", "inc", "incorporated", "llc", "ltd", "co", "corp", "corporation",
    "company", "limited", "services", "service",
}


def _supplier_profile(name: str) -> dict:
    """Build a normalized supplier-name profile used for automatic grouping."""
    raw = str(name or "").strip()
    if not raw:
        raw = "(未填写收款单位)"
    folded = raw.casefold()
    folded = folded.replace("&", " and ")
    words = [
        w for w in re.split(r"[^0-9a-z]+", folded)
        if w and w not in _SUPPLIER_STOP_WORDS
    ]
    compact = "".join(words) or re.sub(r"[^0-9a-z]+", "", folded)
    acronym = "".join(w[0] for w in words if w)
    token_key = " ".join(sorted(words))
    return {
        "raw": raw,
        "key": compact,
        "words": set(words),
        "word_count": len(words),
        "acronym": acronym,
        "token_key": token_key,
    }


def _supplier_profiles_match(a: dict, b: dict) -> bool:
    if not a.get("key") or not b.get("key"):
        return False
    if a["key"] == b["key"]:
        return True
    # Abbreviation match: "PGE" <-> "Pacific Gas Electric", "HD" <-> "Home Depot".
    for short, long in ((a, b), (b, a)):
        if (
            len(short.get("key", "")) >= 2
            and short.get("word_count", 0) <= 2
            and short.get("key") == long.get("acronym")
            and long.get("word_count", 0) >= 2
        ):
            return True
    words_a = a.get("words", set())
    words_b = b.get("words", set())
    if len(words_a) >= 2 and len(words_b) >= 2:
        overlap = len(words_a & words_b)
        if overlap / min(len(words_a), len(words_b)) >= 0.8:
            return True
    key_a = a["key"]
    key_b = b["key"]
    min_len = min(len(key_a), len(key_b))
    max_len = max(len(key_a), len(key_b))
    if min_len >= 6 and min_len / max_len >= 0.75:
        if SequenceMatcher(None, key_a, key_b).ratio() >= 0.92:
            return True
    token_a = a.get("token_key", "")
    token_b = b.get("token_key", "")
    if token_a and token_b and SequenceMatcher(None, token_a, token_b).ratio() >= 0.94:
        return True
    return False


def _supplier_display_name(cluster: dict) -> str:
    counts = cluster.get("counts") or {}
    if not counts:
        return "(未填写收款单位)"
    # Prefer the most frequent real spelling; ties keep the cleaner/shorter display.
    return sorted(
        counts,
        key=lambda name: (-counts[name], len(re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", name)), name.casefold()),
    )[0]


# ---------------------------------------------------------------------------
# Fee-category view
# ---------------------------------------------------------------------------

def _normalise_scope_code(value: str, cost_codes: CostCodeIndex) -> str:
    ent = cost_codes.get(str(value or ""))
    return ent.code if ent else str(value or "").strip()


def _contract_split_amounts_by_code(
    contracts_by_row: Dict[str, dict],
    cost_codes: CostCodeIndex,
) -> Dict[str, float]:
    totals: Dict[str, float] = defaultdict(float)
    seen_contracts: Set[str] = set()
    for contract in contracts_by_row.values():
        cid = str(contract.get("contract_id") or "")
        if not cid or cid in seen_contracts:
            continue
        seen_contracts.add(cid)
        if not is_signed_contract_amount(contract.get("amount")):
            continue
        for subject, amount in contract.get("splits", []) or []:
            code = _normalise_scope_code(str(subject or ""), cost_codes)
            if code:
                totals[code] += _to_float(amount)
    return {code: round(amount, 2) for code, amount in totals.items()}


def _uncontracted_split_amounts_by_code(
    flat: Sequence[Tuple[Record, SplitRow]],
    contracts_by_row: Dict[str, dict],
    cost_codes: CostCodeIndex,
) -> Dict[str, float]:
    totals: Dict[str, float] = defaultdict(float)
    for _rec, sr in _leaf_items(flat):
        if contracts_by_row.get(sr.row_id):
            continue
        for token in split_multi_token(sr.cost_code):
            code = _normalise_scope_code(token, cost_codes)
            if code:
                totals[code] += _to_float(sr.split_amount)
    return {code: round(amount, 2) for code, amount in totals.items()}


def _build_fee_category_view(
    flat: Sequence[Tuple[Record, SplitRow]],
    cost_codes: CostCodeIndex,
    budgets: Dict[Tuple[str, str], dict],
    contracts_by_row: Dict[str, dict],
    analysis_overrides: Optional[Dict[str, Dict[str, str]]] = None,
    external_costs: Optional[Dict[str, dict]] = None,
) -> List[GridRow]:
    contract_by_code = _contract_split_amounts_by_code(contracts_by_row, cost_codes)
    uncontracted_by_code = _uncontracted_split_amounts_by_code(flat, contracts_by_row, cost_codes)
    selected_projects = sorted({
        (sr.project_name or rec.get("sw_project_addr") or rec.get("desc_project_addr") or "").strip()
        for rec, sr in flat
        if (sr.project_name or rec.get("sw_project_addr") or rec.get("desc_project_addr") or "").strip()
    })
    buckets = {
        category: {
            "budget": 0.0,
            "contract": 0.0,
            "incurred": 0.0,
            "unincurred": 0.0,
            "dynamic": 0.0,
            "codes": 0,
            "snapshot_codes": 0,
            "rows": [],
        }
        for category in FEE_CATEGORIES
    }

    for ent in cost_codes.ordered:
        code = ent.code
        project_budgets = [
            budgets[(project, code)]
            for project in selected_projects
            if (project, code) in budgets
        ]
        if project_budgets:
            budget_amount = sum(_to_float(b.get("budget")) for b in project_budgets)
            has_budget = True
        else:
            budget = budgets.get(("*", code)) or {}
            budget_amount = _to_float(budget.get("budget"))
            has_budget = bool(budget)
        contract_amount = contract_by_code.get(code, 0.0)
        uncontracted_amount = uncontracted_by_code.get(code, 0.0)
        incurred = round(contract_amount + uncontracted_amount, 2)
        snapshot = _snapshot_for_rollup([code], external_costs or {})
        override = (analysis_overrides or {}).get(f"cc-{code}", {}).get("subject_unincurred_dynamic_cost")
        if snapshot is not None and snapshot.get("pending_cost") is not None:
            unincurred = _to_float(snapshot.get("pending_cost"))
        elif override is not None:
            unincurred = _to_float(override)
        elif snapshot is not None and snapshot.get("dynamic_cost") is not None:
            unincurred = _to_float(snapshot.get("dynamic_cost")) - incurred
        else:
            unincurred = budget_amount - incurred if has_budget else 0.0
        dynamic = (
            _to_float(snapshot.get("dynamic_cost"))
            if snapshot is not None and snapshot.get("dynamic_cost") is not None
            else incurred + unincurred
        )
        category = classify_fee_category(code, ent.description, contract_amount)
        bucket = buckets[category]
        bucket["budget"] += budget_amount
        bucket["contract"] += contract_amount
        bucket["incurred"] += incurred
        bucket["unincurred"] += unincurred
        bucket["dynamic"] += dynamic
        bucket["codes"] += 1
        if snapshot is not None:
            bucket["snapshot_codes"] += 1
        bucket["rows"].append({
            "code": code,
            "desc": ent.description,
            "desc_zh": ent.desc_zh,
            "budget": budget_amount,
            "contract": contract_amount,
            "incurred": incurred,
            "unincurred": unincurred,
            "dynamic": dynamic,
            "snapshot": snapshot is not None,
        })

    out: List[GridRow] = []
    for category in FEE_CATEGORIES:
        bucket = buckets[category]
        row = GridRow(
            row_id=f"fee-{category}",
            record_id=-1,
            level=0,
            is_group=True,
            background="#F1F8FE",
        )
        row.cells["fee_category"] = category
        row.cells["fee_budget_amount"] = _fmt_amount(round(bucket["budget"], 2))
        row.cells["fee_contract_amount"] = _fmt_amount(round(bucket["contract"], 2))
        row.cells["fee_incurred_dynamic_cost"] = _fmt_amount(round(bucket["incurred"], 2))
        row.cells["fee_unincurred_dynamic_cost"] = _fmt_amount(round(bucket["unincurred"], 2))
        row.cells["fee_dynamic_cost"] = _fmt_amount(round(bucket["dynamic"], 2))
        row.cells["fee_notes"] = (
            f"科目释义 Cost Code {int(bucket['codes'])} 项；"
            f"线上动态成本 {int(bucket['snapshot_codes'])} 项。"
        )
        row.cell_bold.update({
            "fee_category", "fee_budget_amount", "fee_contract_amount",
            "fee_incurred_dynamic_cost", "fee_unincurred_dynamic_cost",
            "fee_dynamic_cost",
        })
        out.append(row)
        for item in bucket["rows"]:
            detail = GridRow(
                row_id=f"fee-{category}-{item['code']}",
                record_id=-1,
                level=0,
                is_group=False,
                background="#FFFFFF",
            )
            detail.cells["fee_category"] = category
            detail.cells["fee_cc_code"] = item["code"]
            detail.cells["fee_cc_desc"] = item["desc"]
            detail.cells["fee_cc_desc_zh"] = item["desc_zh"]
            detail.cells["fee_budget_amount"] = _fmt_amount(round(item["budget"], 2))
            detail.cells["fee_contract_amount"] = _fmt_amount(round(item["contract"], 2))
            detail.cells["fee_incurred_dynamic_cost"] = _fmt_amount(round(item["incurred"], 2))
            detail.cells["fee_unincurred_dynamic_cost"] = _fmt_amount(round(item["unincurred"], 2))
            detail.cells["fee_dynamic_cost"] = _fmt_amount(round(item["dynamic"], 2))
            detail.cells["fee_notes"] = "线上动态成本" if item["snapshot"] else "本地预算/合同/付款拆分"
            out.append(detail)
    return out


def _build_metrics_view(
    flat: Sequence[Tuple[Record, SplitRow]],
    cost_codes: CostCodeIndex,
    budgets: Dict[Tuple[str, str], dict],
    contracts_by_row: Dict[str, dict],
    download_status: Dict[int, dict],
    user_modified_cells: Optional[Set[Tuple[int, str]]] = None,
    adjustment_logs: Optional[Dict[str, str]] = None,
    analysis_overrides: Optional[Dict[str, Dict[str, str]]] = None,
    external_costs: Optional[Dict[str, dict]] = None,
    metric_mode: str = "unit_price",
) -> List[GridRow]:
    grouped_by_code, iter_order = _group_flat_by_cost_code(flat, cost_codes)
    grouped: Dict[str, List[Tuple[Record, SplitRow]]] = defaultdict(list)
    selected_projects = sorted({
        (sr.project_name or rec.get("sw_project_addr") or rec.get("desc_project_addr") or "(未分项目)").strip()
        for rec, sr in flat
    }) or ["*"]
    for code, bucket in grouped_by_code.items():
        grouped[code].extend(bucket)
    out: List[GridRow] = []
    base_order = [e.code for e in cost_codes.ordered] or iter_order
    extras = [code for code in iter_order if code not in set(base_order)]
    for code in base_order + extras:
        bucket = grouped.get(code) or []
        project_budgets = [
            budgets[(project, code)]
            for project in selected_projects
            if (project, code) in budgets
        ]
        if project_budgets:
            budget = {}
            budget_amount = sum(_to_float(b.get("budget")) for b in project_budgets)
            qty = sum(_to_float(b.get("quantity")) for b in project_budgets)
            metric_unit_text = next((str(b.get("unit") or "") for b in project_budgets if b.get("unit")), "")
        else:
            budget = budgets.get(("*", code)) or {}
            budget_amount = _to_float(budget.get("budget"))
            qty = _to_float(budget.get("quantity"))
            metric_unit_text = budget.get("unit", "")
        rollup_keys = _rollup_cost_code_keys(code, cost_codes)
        snapshot = _snapshot_for_rollup(rollup_keys, external_costs or {})
        total_dynamic = (
            _to_float(snapshot.get("dynamic_cost"))
            if snapshot is not None and snapshot.get("dynamic_cost") is not None
            else _incurred_dynamic_for_code(bucket, contracts_by_row, rollup_keys)
        )
        ent = cost_codes.get(code)
        header = GridRow(
            row_id=f"metric-{code}",
            record_id=-1,
            level=0,
            is_group=True,
            background=LEVEL_BG.get(ent.level if ent else 3, "#ECEFF1"),
        )
        header.cells["metric_cc_code"] = code
        header.cells["metric_cc_desc"] = ent.description if ent else ""
        header.cells["metric_cc_desc_zh"] = ent.desc_zh if ent else ""
        header.cells["flow_detail"] = ent.description if ent else ""
        overrides = (analysis_overrides or {}).get(header.row_id, {})
        metric_qty_text = overrides.get("metric_qty", str(budget.get("quantity") or ""))
        if project_budgets and overrides.get("metric_qty") is None:
            metric_qty_text = _fmt_amount(qty)
        metric_unit_text = overrides.get("metric_unit", metric_unit_text)
        if overrides.get("metric_qty") is not None:
            qty = _to_float(overrides.get("metric_qty"))
        area_text = overrides.get("metric_area", "")
        area = _to_float(area_text)
        area_type = overrides.get("metric_area_type", "")
        header.cells["metric_qty"] = metric_qty_text
        header.cells["metric_unit"] = metric_unit_text
        header.cells["metric_area_type"] = area_type
        header.cells["metric_area"] = area_text
        header.cells["metric_budget_amount"] = _fmt_amount(budget_amount)
        header.cells["metric_dynamic_cost"] = _fmt_amount(total_dynamic)
        budget_unit = compute_unit_price_metric(budget_amount, qty)
        dynamic_unit = compute_unit_price_metric(total_dynamic, qty)
        budget_area = compute_area_metric(budget_amount, area)
        dynamic_area = compute_area_metric(total_dynamic, area)
        header.cells["budget_unit_metric"] = _fmt_amount(budget_unit.value) if budget_unit.value is not None else ""
        header.cells["dynamic_unit_metric"] = _fmt_amount(dynamic_unit.value) if dynamic_unit.value is not None else ""
        header.cells["budget_area_metric"] = _fmt_amount(budget_area.value) if budget_area.value is not None else ""
        header.cells["dynamic_area_metric"] = _fmt_amount(dynamic_area.value) if dynamic_area.value is not None else ""
        if metric_mode == METRIC_MODE_AREA and budget_area.reason:
            header.tooltips["budget_area_metric"] = budget_area.reason
            header.tooltips["dynamic_area_metric"] = dynamic_area.reason
        elif metric_mode != METRIC_MODE_AREA and budget_unit.reason:
            header.tooltips["budget_unit_metric"] = budget_unit.reason
            header.tooltips["dynamic_unit_metric"] = dynamic_unit.reason
        header.cell_bold.update({"metric_cc_code", "metric_budget_amount", "metric_dynamic_cost"})
        out.append(header)
    return out


# ---------------------------------------------------------------------------
# 多项目矩阵视图 (Matrix mode)
# ---------------------------------------------------------------------------
#
# 当用户在 ProjectFilterWidget 选了 >=2 个项目并切到 SUPPLIER / METRICS /
# CONTRACT / COST_CODE 视角时,grid_columns.build_matrix_columns() 会生成
# 「锚定列 + 每个项目一组关键金额列 + 合计列」的运行时列,本模块的
# build_matrix_rows() 负责把同一行(供应商/指标/合约/科目)在不同项目下的
# 数据填到对应的 matrix__<idx>__<leaf_key> 单元里。

def _project_match_keys(rec: Record, sr: SplitRow) -> Set[str]:
    """返回这条 (rec, sr) 隶属的项目名称集合(已 casefold)。"""
    raw_project = (
        sr.project_name
        or rec.get("sw_project_addr")
        or rec.get("desc_project_addr")
        or ""
    ).strip()
    tokens = split_multi_token(raw_project) or ([raw_project] if raw_project else [])
    keys: Set[str] = set()
    for tok in tokens:
        cleaned = (tok or "").strip()
        if cleaned:
            keys.add(cleaned.casefold())
    return keys


def build_matrix_rows(
    records: Sequence[Record],
    split_engine: SplitEngine,
    cost_codes: CostCodeIndex,
    *,
    view_mode: ViewMode,
    project_names: Sequence[str],
    contracts_by_row: Optional[Dict[str, dict]] = None,
    budgets: Optional[Dict[Tuple[str, str], dict]] = None,
    analysis_overrides: Optional[Dict[str, Dict[str, str]]] = None,
    external_costs: Optional[Dict[str, dict]] = None,
    hide_split_row_ids: Optional[Set[str]] = None,
    vendor_resolver=None,
    project_resolver=None,
    project_groups: Optional[Sequence[Tuple[str, Set[str]]]] = None,
) -> List[GridRow]:
    """构造多项目矩阵行(行=主实体,列=每个项目分组+合计)。

    与 build_rows() 的核心差异:
    - 不再生成 group header / split children 嵌套结构,每个主实体只占一行。
    - 用 matrix__<idx>__<leaf_key> 写每个项目的数值,合计写到
      MATRIX_TOTAL_FLOW_KEY / MATRIX_TOTAL_SPLIT_KEY。
    """
    contracts_by_row = contracts_by_row or {}
    budgets = budgets or {}
    analysis_overrides = analysis_overrides or {}
    external_costs = external_costs or {}
    hide_split_row_ids = hide_split_row_ids or set()

    flat: List[Tuple[Record, SplitRow]] = []
    by_record = split_engine.rows_by_record
    for rec in records:
        rows = by_record.get(rec.record_id) or split_engine.auto_split(rec)
        for sr in rows:
            if sr.row_id in hide_split_row_ids:
                continue
            flat.append((rec, sr))

    project_order = [str(n or "").strip() for n in project_names if str(n or "").strip()]
    if not project_order:
        return []

    if view_mode == ViewMode.SUPPLIER:
        return _build_supplier_matrix(
            flat, project_order, contracts_by_row, vendor_resolver,
            project_resolver=project_resolver,
            project_groups=project_groups,
        )
    if view_mode == ViewMode.METRICS:
        return _build_metrics_matrix(
            flat, project_order, cost_codes, budgets, contracts_by_row,
            analysis_overrides, external_costs,
            project_resolver=project_resolver,
            project_groups=project_groups,
        )
    if view_mode == ViewMode.CONTRACT:
        return _build_contract_matrix(
            flat, project_order, contracts_by_row,
            project_resolver=project_resolver,
            project_groups=project_groups,
        )
    if view_mode == ViewMode.COST_CODE:
        return _build_cost_code_matrix(
            flat, project_order, cost_codes, budgets, contracts_by_row,
            analysis_overrides, external_costs,
            project_resolver=project_resolver,
            project_groups=project_groups,
        )
    return []


def _matrix_assign_to_projects(
    flat: Sequence[Tuple[Record, SplitRow]],
    project_order: Sequence[str],
    *,
    project_resolver=None,
    project_groups: Optional[Sequence[Tuple[str, Set[str]]]] = None,
) -> Dict[str, List[Tuple[Record, SplitRow]]]:
    """按项目把 flat 分桶,一条记录可分到多个列(命中即归入)。

    优先级:
    1. ``project_groups`` 非空时, 每个列对应一个用户在 ProjectFilter 里点
       「添加筛选项目」固化的 FilterGroup; 列名 = group.label, 列下的数据 =
       record/split 的项目 token 命中该 group.members 集合的所有行。
       project_order 必须与 project_groups 的 label 顺序一致。
    2. 否则按 ``project_resolver`` 的 canonical key 分桶 (旧逻辑兼容)。
    """
    # ---- 模式 1: chip group ----
    if project_groups:
        # 把 group members 全部 casefold 以便和 _project_match_keys 的输出比较
        members_by_label: Dict[str, Set[str]] = {}
        for label, members in project_groups:
            members_by_label[label] = {str(m or "").strip().casefold() for m in members}
        buckets: Dict[str, List[Tuple[Record, SplitRow]]] = {
            label: [] for label, _ in project_groups
        }
        for rec, sr in flat:
            matches = _project_match_keys(rec, sr)
            if not matches:
                continue
            for label, member_keys in members_by_label.items():
                if matches & member_keys:
                    buckets[label].append((rec, sr))
        return buckets

    # ---- 模式 2: canonical resolver ----
    def _canonical(token: str) -> str:
        token = (token or "").strip()
        if not token:
            return ""
        if project_resolver is not None:
            try:
                res = project_resolver.resolve_token(token)
                if res and getattr(res, "project_id", ""):
                    return res.project_id.upper()
                if res and getattr(res, "project_name", ""):
                    return res.project_name.casefold()
            except Exception:
                pass
        return token.casefold()

    column_by_canonical: Dict[str, str] = {}
    buckets = {}
    for name in project_order:
        canon = _canonical(name) or name.casefold()
        column_by_canonical.setdefault(canon, name)
        buckets.setdefault(name, [])
    for rec, sr in flat:
        matches = _project_match_keys(rec, sr)
        if not matches:
            continue
        seen_columns: Set[str] = set()
        for cf in matches:
            canon = _canonical(cf) or cf
            target = column_by_canonical.get(canon)
            if target is not None and target not in seen_columns:
                buckets[target].append((rec, sr))
                seen_columns.add(target)
    return buckets


def _matrix_cell_amount(value: float) -> str:
    return _fmt_amount(value) if value else ""


def _build_supplier_matrix(
    flat: Sequence[Tuple[Record, SplitRow]],
    project_order: Sequence[str],
    contracts_by_row: Dict[str, dict],
    vendor_resolver=None,
    *,
    project_resolver=None,
    project_groups: Optional[Sequence[Tuple[str, Set[str]]]] = None,
) -> List[GridRow]:
    # 先按供应商聚类(沿用 _build_supplier_view 同款逻辑的精简版)。
    clusters_by_key: Dict[str, dict] = {}
    clusters: List[dict] = []
    vendor_index = getattr(vendor_resolver, "index", None)
    if vendor_index is not None:
        for vendor in vendor_index.all:
            key = vendor.vendor_id or f"vendor:{vendor.name.casefold()}"
            cluster = {
                "vendor_id": vendor.vendor_id,
                "supplier": vendor.name,
                "profiles": [_supplier_profile(vendor.name)],
                "items": [],
                "variants": set(),
            }
            clusters_by_key[key] = cluster
            clusters.append(cluster)
    for rec, sr in flat:
        raw_supplier = (rec.get("payee") or "").strip() or "(未填写收款单位)"
        resolution = vendor_resolver.resolve(raw_supplier) if vendor_resolver is not None else None
        target = None
        if resolution is not None and getattr(resolution, "vendor_id", ""):
            key = resolution.vendor_id
            cluster = clusters_by_key.get(key)
            if cluster is None:
                cluster = {
                    "vendor_id": resolution.vendor_id,
                    "supplier": resolution.vendor_name,
                    "profiles": [_supplier_profile(resolution.vendor_name)],
                    "items": [],
                    "variants": set(),
                }
                clusters_by_key[key] = cluster
                clusters.append(cluster)
            target = cluster
        else:
            profile = _supplier_profile(raw_supplier)
            for cluster in clusters:
                if cluster.get("vendor_id"):
                    continue
                if any(_supplier_profiles_match(profile, existing) for existing in cluster["profiles"]):
                    target = cluster
                    break
        if target is None:
            target = {
                "vendor_id": "",
                "supplier": raw_supplier,
                "profiles": [_supplier_profile(raw_supplier)],
                "items": [],
                "variants": set(),
            }
            clusters.append(target)
        target["items"].append((rec, sr))
        target["variants"].add(raw_supplier)
        target["profiles"].append(_supplier_profile(raw_supplier))
    out: List[GridRow] = []
    for idx, cluster in enumerate(sorted(
        clusters,
        key=lambda c: (str(c.get("supplier") or "").casefold(), str(c.get("vendor_id") or "")),
    ), start=1):
        items = cluster.get("items") or []
        if not items:
            continue
        bucket_by_proj = _matrix_assign_to_projects(
            items, project_order, project_resolver=project_resolver,
            project_groups=project_groups,
        )
        if not any(bucket_by_proj.values()):
            continue
        supplier = cluster.get("supplier") or "(未识别)"
        supplier_key = cluster.get("vendor_id") or f"supplier-{idx}"
        row = GridRow(
            row_id=f"matrix-supplier-{supplier_key}-{idx}",
            record_id=-1,
            level=0,
            is_group=False,
            background="#FFFFFF",
        )
        row.cells["vendor_id"] = cluster.get("vendor_id", "")
        row.cells["supplier_name"] = supplier
        row.cell_bold.update({"vendor_id", "supplier_name"})
        total_flow = 0.0
        total_split = 0.0
        for pidx, name in enumerate(project_order):
            sub_bucket = bucket_by_proj.get(name, [])
            flow_amt = _sum_unique_flow_amount(sub_bucket)
            split_amt = _sum_leaf_split_amount(sub_bucket)
            row.cells[matrix_project_column_key(pidx, "flow_amount")] = _matrix_cell_amount(flow_amt)
            row.cells[matrix_project_column_key(pidx, "split_amount")] = _matrix_cell_amount(split_amt)
            row.cells[matrix_project_column_key(pidx, "supplier_flow_count")] = (
                str(len({r.record_id for r, _ in sub_bucket})) if sub_bucket else ""
            )
            statuses = sorted({r.status_text for r, _ in sub_bucket if r.status_text})
            row.cells[matrix_project_column_key(pidx, "flow_status")] = " / ".join(statuses[:3])
            flow_types = sorted({r.display_flow_type for r, _ in sub_bucket if r.display_flow_type})
            row.cells[matrix_project_column_key(pidx, "flow_type")] = " / ".join(flow_types[:3])
            payers = sorted({(r.get("payer") or "").strip() for r, _ in sub_bucket if r.get("payer")})
            row.cells[matrix_project_column_key(pidx, "payer")] = " / ".join(payers[:2])
            total_flow += flow_amt
            total_split += split_amt
        row.cells[MATRIX_TOTAL_FLOW_KEY] = _matrix_cell_amount(total_flow)
        row.cells[MATRIX_TOTAL_SPLIT_KEY] = _matrix_cell_amount(total_split)
        row.cell_bold.update({MATRIX_TOTAL_FLOW_KEY, MATRIX_TOTAL_SPLIT_KEY})
        out.append(row)
    return out


def _build_contract_matrix(
    flat: Sequence[Tuple[Record, SplitRow]],
    project_order: Sequence[str],
    contracts_by_row: Dict[str, dict],
    *,
    project_resolver=None,
    project_groups: Optional[Sequence[Tuple[str, Set[str]]]] = None,
) -> List[GridRow]:
    by_contract: Dict[str, List[Tuple[Record, SplitRow]]] = defaultdict(list)
    for rec, sr in flat:
        c = contracts_by_row.get(sr.row_id)
        name = (c.get("name") if c and c.get("name") else _NO_CONTRACT_LABEL)
        by_contract[str(name)].append((rec, sr))
    out: List[GridRow] = []
    contract_keys = sorted([k for k in by_contract if k != _NO_CONTRACT_LABEL]) + (
        [_NO_CONTRACT_LABEL] if _NO_CONTRACT_LABEL in by_contract else []
    )
    for cname in contract_keys:
        bucket = by_contract[cname]
        bucket_by_proj = _matrix_assign_to_projects(
            bucket, project_order, project_resolver=project_resolver,
            project_groups=project_groups,
        )
        if not any(bucket_by_proj.values()):
            continue
        kinds = sorted({(contracts_by_row.get(sr.row_id) or {}).get("kind", "") for _, sr in bucket if contracts_by_row.get(sr.row_id)})
        row = GridRow(
            row_id=f"matrix-contract-{cname}",
            record_id=-1,
            level=0,
            is_group=False,
            background="#FFFFFF" if cname != _NO_CONTRACT_LABEL else "#ECEFF1",
        )
        row.cells["contract_name"] = cname
        row.cells["contract_kind"] = " / ".join(k for k in kinds if k)
        row.cell_bold.update({"contract_name"})
        total_flow = 0.0
        total_split = 0.0
        for pidx, name in enumerate(project_order):
            sub_bucket = bucket_by_proj.get(name, [])
            flow_amt = _sum_unique_flow_amount(sub_bucket)
            split_amt = _sum_leaf_split_amount(sub_bucket)
            row.cells[matrix_project_column_key(pidx, "flow_amount")] = _matrix_cell_amount(flow_amt)
            row.cells[matrix_project_column_key(pidx, "split_amount")] = _matrix_cell_amount(split_amt)
            # contract_amount / paid_total / remain_amount 取该项目下命中合同的金额聚合。
            contract_amount = 0.0
            planned_total = 0.0
            paid_total = 0.0
            seen_contracts: Set[str] = set()
            for _, sr in sub_bucket:
                c = contracts_by_row.get(sr.row_id)
                if not c:
                    continue
                cid = str(c.get("contract_id") or "")
                if not cid or cid in seen_contracts:
                    continue
                seen_contracts.add(cid)
                contract_amount += _to_float(c.get("amount", 0.0))
                planned_total += _to_float(c.get("planned_amount", 0.0))
                paid_total += _to_float(c.get("paid", 0.0))
            row.cells[matrix_project_column_key(pidx, "contract_amount")] = _matrix_cell_amount(contract_amount)
            row.cells[matrix_project_column_key(pidx, "contract_planned")] = _matrix_cell_amount(planned_total)
            row.cells[matrix_project_column_key(pidx, "paid_total")] = _matrix_cell_amount(paid_total)
            remain = max(0.0, contract_amount - paid_total)
            row.cells[matrix_project_column_key(pidx, "remain_amount")] = _matrix_cell_amount(remain)
            if contract_amount:
                row.cells[matrix_project_column_key(pidx, "paid_ratio")] = (
                    f"{(paid_total / contract_amount) * 100:.2f}%"
                )
                row.cells[matrix_project_column_key(pidx, "remain_ratio")] = (
                    f"{(remain / contract_amount) * 100:.2f}%"
                )
            total_flow += flow_amt
            total_split += split_amt
        row.cells[MATRIX_TOTAL_FLOW_KEY] = _matrix_cell_amount(total_flow)
        row.cells[MATRIX_TOTAL_SPLIT_KEY] = _matrix_cell_amount(total_split)
        row.cell_bold.update({MATRIX_TOTAL_FLOW_KEY, MATRIX_TOTAL_SPLIT_KEY})
        out.append(row)
    return out


def _build_cost_code_matrix(
    flat: Sequence[Tuple[Record, SplitRow]],
    project_order: Sequence[str],
    cost_codes: CostCodeIndex,
    budgets: Dict[Tuple[str, str], dict],
    contracts_by_row: Dict[str, dict],
    analysis_overrides: Dict[str, Dict[str, str]],
    external_costs: Dict[str, dict],
    *,
    project_resolver=None,
    project_groups: Optional[Sequence[Tuple[str, Set[str]]]] = None,
) -> List[GridRow]:
    grouped, iter_order = _group_flat_by_cost_code(flat, cost_codes)
    out: List[GridRow] = []
    seen: Set[str] = set()
    for code in iter_order:
        if code in seen:
            continue
        seen.add(code)
        bucket = grouped.get(code) or []
        if not bucket and code == _NO_COST_CODE_LABEL:
            continue
        bucket_by_proj = _matrix_assign_to_projects(
            bucket, project_order, project_resolver=project_resolver,
            project_groups=project_groups,
        )
        if not any(bucket_by_proj.values()):
            continue
        ent = cost_codes.get(code)
        row = GridRow(
            row_id=f"matrix-cc-{code}",
            record_id=-1,
            level=0,
            is_group=False,
            background="#FFFFFF",
        )
        row.cells["cc_code"] = code
        row.cells["cc_desc"] = ent.description if ent else ""
        row.cells["cc_desc_zh"] = ent.desc_zh if ent else ""
        row.cell_bold.update({"cc_code"})
        total_flow = 0.0
        total_split = 0.0
        rollup_keys = _rollup_cost_code_keys(code, cost_codes)
        # group 模式下: label -> 该 group 的预算/数量查询 keys (members + "*")
        group_budget_keys: Dict[str, List[str]] = {}
        if project_groups:
            for label, members in project_groups:
                keys = list(members) + ["*"]
                group_budget_keys[label] = keys
        for pidx, name in enumerate(project_order):
            sub_bucket = bucket_by_proj.get(name, [])
            # 取该项目下汇总到当前 code 及其子节点的所有 flat 行(展开 rollup)。
            sub_bucket_rollup: List[Tuple[Record, SplitRow]] = list(sub_bucket)
            for rk in rollup_keys:
                if rk == code:
                    continue
                rk_bucket = grouped.get(rk) or []
                rk_by_proj = _matrix_assign_to_projects(
                    rk_bucket, project_order, project_resolver=project_resolver,
                    project_groups=project_groups,
                )
                sub_bucket_rollup.extend(rk_by_proj.get(name, []))
            flow_amt = _sum_unique_flow_amount(sub_bucket_rollup)
            split_amt = _sum_leaf_split_amount(sub_bucket_rollup)
            row.cells[matrix_project_column_key(pidx, "flow_amount")] = _matrix_cell_amount(flow_amt)
            row.cells[matrix_project_column_key(pidx, "split_amount")] = _matrix_cell_amount(split_amt)
            # 该项目下当前 code 的预算 / 已发生 / 待发生。
            # group 模式下 keys = group 所有 members + "*"; 否则 keys = [name, "*"]
            budget_keys = group_budget_keys.get(name) if project_groups else [name, "*"]
            project_budgets = [
                budgets.get((proj_key, code), {})
                for proj_key in budget_keys
                if budgets.get((proj_key, code))
            ]
            budget_amount = sum(_to_float(b.get("budget")) for b in project_budgets)
            incurred = _incurred_dynamic_for_code(sub_bucket_rollup, contracts_by_row, rollup_keys)
            override_key = f"matrix-cc-{code}"
            unincurred_override = (analysis_overrides.get(override_key) or {}).get("subject_unincurred_dynamic_cost")
            unincurred = (
                _to_float(unincurred_override)
                if unincurred_override is not None
                else max(0.0, budget_amount - incurred) if budget_amount else 0.0
            )
            dynamic_total = incurred + unincurred
            row.cells[matrix_project_column_key(pidx, "bg_amount")] = _matrix_cell_amount(budget_amount)
            row.cells[matrix_project_column_key(pidx, "subject_incurred_dynamic_cost")] = _matrix_cell_amount(incurred)
            row.cells[matrix_project_column_key(pidx, "subject_unincurred_dynamic_cost")] = _matrix_cell_amount(unincurred)
            row.cells[matrix_project_column_key(pidx, "subject_dynamic_cost")] = _matrix_cell_amount(dynamic_total)
            total_flow += flow_amt
            total_split += split_amt
        row.cells[MATRIX_TOTAL_FLOW_KEY] = _matrix_cell_amount(total_flow)
        row.cells[MATRIX_TOTAL_SPLIT_KEY] = _matrix_cell_amount(total_split)
        row.cell_bold.update({MATRIX_TOTAL_FLOW_KEY, MATRIX_TOTAL_SPLIT_KEY})
        out.append(row)
    return out


def _build_metrics_matrix(
    flat: Sequence[Tuple[Record, SplitRow]],
    project_order: Sequence[str],
    cost_codes: CostCodeIndex,
    budgets: Dict[Tuple[str, str], dict],
    contracts_by_row: Dict[str, dict],
    analysis_overrides: Dict[str, Dict[str, str]],
    external_costs: Dict[str, dict],
    *,
    project_resolver=None,
    project_groups: Optional[Sequence[Tuple[str, Set[str]]]] = None,
) -> List[GridRow]:
    grouped, iter_order = _group_flat_by_cost_code(flat, cost_codes)
    out: List[GridRow] = []
    base_order = [e.code for e in cost_codes.ordered] or iter_order
    extras = [code for code in iter_order if code not in set(base_order)]
    # group 模式下: label -> 该 group 的预算/数量查询 keys (members + "*")
    group_budget_keys_m: Dict[str, List[str]] = {}
    if project_groups:
        for label, members in project_groups:
            group_budget_keys_m[label] = list(members) + ["*"]
    for code in base_order + extras:
        bucket = grouped.get(code) or []
        bucket_by_proj = _matrix_assign_to_projects(
            bucket, project_order, project_resolver=project_resolver,
            project_groups=project_groups,
        )
        if not any(bucket_by_proj.values()):
            continue
        ent = cost_codes.get(code)
        row = GridRow(
            row_id=f"matrix-metric-{code}",
            record_id=-1,
            level=0,
            is_group=False,
            background="#FFFFFF",
        )
        row.cells["metric_cc_code"] = code
        row.cells["metric_cc_desc"] = ent.description if ent else ""
        row.cells["metric_cc_desc_zh"] = ent.desc_zh if ent else ""
        row.cell_bold.update({"metric_cc_code"})
        rollup_keys = _rollup_cost_code_keys(code, cost_codes)
        total_flow = 0.0
        total_split = 0.0
        for pidx, name in enumerate(project_order):
            sub_bucket = bucket_by_proj.get(name, [])
            flow_amt = _sum_unique_flow_amount(sub_bucket)
            split_amt = _sum_leaf_split_amount(sub_bucket)
            row.cells[matrix_project_column_key(pidx, "flow_amount")] = _matrix_cell_amount(flow_amt)
            row.cells[matrix_project_column_key(pidx, "split_amount")] = _matrix_cell_amount(split_amt)
            # 取该项目下当前 code 的预算 / 动态成本 / 单价指标 / 单方指标。
            budget_keys = group_budget_keys_m.get(name) if project_groups else [name, "*"]
            project_budgets = [
                budgets.get((proj_key, code), {})
                for proj_key in budget_keys
                if budgets.get((proj_key, code))
            ]
            budget_amount = sum(_to_float(b.get("budget")) for b in project_budgets)
            qty = sum(_to_float(b.get("quantity")) for b in project_budgets)
            dynamic_total = _incurred_dynamic_for_code(sub_bucket, contracts_by_row, rollup_keys)
            row.cells[matrix_project_column_key(pidx, "metric_budget_amount")] = _matrix_cell_amount(budget_amount)
            row.cells[matrix_project_column_key(pidx, "metric_dynamic_cost")] = _matrix_cell_amount(dynamic_total)
            budget_unit = compute_unit_price_metric(budget_amount, qty)
            dynamic_unit = compute_unit_price_metric(dynamic_total, qty)
            row.cells[matrix_project_column_key(pidx, "budget_unit_metric")] = (
                _fmt_amount(budget_unit.value) if budget_unit.value is not None else ""
            )
            row.cells[matrix_project_column_key(pidx, "dynamic_unit_metric")] = (
                _fmt_amount(dynamic_unit.value) if dynamic_unit.value is not None else ""
            )
            area_text = (analysis_overrides.get(f"metric-{code}") or {}).get("metric_area", "")
            area = _to_float(area_text)
            budget_area = compute_area_metric(budget_amount, area)
            dynamic_area = compute_area_metric(dynamic_total, area)
            row.cells[matrix_project_column_key(pidx, "budget_area_metric")] = (
                _fmt_amount(budget_area.value) if budget_area.value is not None else ""
            )
            row.cells[matrix_project_column_key(pidx, "dynamic_area_metric")] = (
                _fmt_amount(dynamic_area.value) if dynamic_area.value is not None else ""
            )
            total_flow += flow_amt
            total_split += split_amt
        row.cells[MATRIX_TOTAL_FLOW_KEY] = _matrix_cell_amount(total_flow)
        row.cells[MATRIX_TOTAL_SPLIT_KEY] = _matrix_cell_amount(total_split)
        row.cell_bold.update({MATRIX_TOTAL_FLOW_KEY, MATRIX_TOTAL_SPLIT_KEY})
        out.append(row)
    return out
