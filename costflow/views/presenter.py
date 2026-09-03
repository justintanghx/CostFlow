"""Build ``GridRow`` payloads for the grid (item 8).

Main grid view modes (``build_rows`` 分派): 成本汇总 / 科目视角 / 流程视角 / 供应商 /
工人名单 / 指标 / 费用类别。例如:

* **科目视角 (cost_code)** — group records by Explanation-of-Scope Cost Code.
  Inserts phantom "科目行" rows for each Cost Code level, with budget cells
  pulled from the SQLite ``budgets`` table.

owner 2026-06-24: 旧「合约视角 (contract)」已删除(由「合同台账」CONTRACT_LEDGER 承载)。
"""

from __future__ import annotations

import os
import re
import threading
from collections import defaultdict
from collections.abc import Sequence
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

from costflow.services.i18n import t as _ui_t
from costflow.services.runtime_presentation import (
    contract_award_status_translation_key,
)

from .. import cost_rollup, ui_colors
from ..amount_classifier import BASIS_MANUAL as _BASIS_MANUAL
from ..constants import (
    EMPTY_PROJECT_LABEL,
    EMPTY_VENDOR_LABEL,
    UNCATEGORIZED_COST_CODE_BUCKET_ID,
    split_row_type_key,
)
from ..cost_code import LEVEL_BG, CostCodeIndex
from ..cost_code_display import format_cost_code_display
from ..cost_logic import (
    FEE_CATEGORIES,
    METRIC_MODE_AREA,
    classify_fee_category,
    compute_area_metric,
    compute_unit_price_metric,
    fee_category_key,
    fee_category_translation_key,
    is_signed_contract_amount,
)
from ..dynamic_cost import display_flag as _dynamic_display_flag
from ..dynamic_cost import parse_in_dynamic_override as _parse_in_dynamic_override
from ..dynamic_cost import record_in_dynamic as _record_in_dynamic
from ..schema import Record, split_multi_token
from ..services.outline import classify_cost_code_level
from ..split_engine import (
    COLOR_WARN,
    SplitEngine,
    SplitRow,
)
from ..text_utils import attachment_display
from .grid_columns import GridRow, ViewMode

if TYPE_CHECKING:
    from costflow.services.project_views import PresentedView


# Status -> short text for the download_info cell.
_DEFAULT_DOWNLOAD_TEXT = "0 / —"
_NO_COST_CODE_LABEL = UNCATEGORIZED_COST_CODE_BUCKET_ID


def _display_cost_code_identity(value: str) -> str:
    """Translate only the internal uncategorized identity for visible cells."""

    if value == _NO_COST_CODE_LABEL:
        return _ui_t("bucket.cost_code.uncategorized")
    return value


def _cost_code_display(
    code: object,
    description: object = "",
    *,
    descriptions_by_code: dict[str, object] | None = None,
) -> tuple[str, bool]:
    """Build the sole visible Cost Code form while preserving a bare join key elsewhere."""

    identity = str(code or "").strip()
    if identity == _NO_COST_CODE_LABEL:
        return _display_cost_code_identity(identity), True
    display = format_cost_code_display(
        identity,
        description,
        descriptions_by_code=descriptions_by_code,
    )
    return display.text, display.matched


def _mark_unmatched_cost_code(row: GridRow, key: str, code: object, matched: bool) -> None:
    if not str(code or "").strip() or matched:
        return
    row.cell_backgrounds[key] = ui_colors.RECOGNITION_UNMATCHED
    row.tooltips[key] = _tooltip("grid.tooltip.cost_code.unmatched")


def _download_status_text(status: dict) -> str:
    """Render semantic download state while accepting the legacy text field."""

    event = status.get("status_event")
    if isinstance(event, dict):
        key = str(event.get("message_key") or "download.event.unavailable")
        params = dict(event.get("params") or {})
        try:
            return _ui_t(key).format(**params)
        except (KeyError, ValueError):
            return _ui_t("download.event.unavailable")
    return str(status.get("status") or "")


def _award_status_display(value: object) -> str:
    """Translate the contract status enum without translating business text."""

    raw = str(value or "").strip()
    message_key = contract_award_status_translation_key(raw)
    return _ui_t(message_key) if message_key else raw


def _tooltip(message_key: str, **params: object) -> dict[str, object]:
    """Store semantic tooltip state so Grid renders it in the current language."""
    return {"message_key": message_key, "params": dict(params)}

# ③b 用户手动编辑色：经 CellStateDAO 持久化的流程级数据列(schema key → grid 列 key)。
# 命中 user_modified_cells 即上 USER_EDITED 色。payee 另用补充绿；项目名/科目/拆分金额走
# 拆分引擎(不经 CellStateDAO)，由「拆分金额依据=人工拆分」体现，不在此表。
_USER_EDITED_SCHEMA_TO_COL = {
    "amount": "flow_amount",
    "payer": "payer",
    "remark": "remark",
}
_PROJECT_INFO_FIELD_MAP = {
    "project_number": "project_info_project_id",
    "project_name": "project_info_project_name",
    "project_type": "project_info_project_type",
    "project_cost_owner": "project_info_cost_owner",
    "project_latest_progress": "project_info_latest_progress",
    "area_type": "project_info_area_type",
    "house_type": "project_info_house_type",
    "floor_count": "project_info_floor_count",
    "construction_type": "project_info_construction_type",
    "zone": "project_info_zone",
    "occupancy_group": "project_info_occupancy_group",
    "plot_area": "project_info_plot_area",
    "main_living_area": "project_info_main_living_area",
    "main_floor_1_area": "project_info_main_floor_1_area",
    "main_floor_2_area": "project_info_main_floor_2_area",
    "main_floor_3_area": "project_info_main_floor_3_area",
    "main_garage_area": "project_info_main_garage_area",
    "main_porch_area": "project_info_main_porch_area",
    "main_balcony_deck_area": "project_info_main_balcony_deck_area",
    "main_exterior_wall_area": "project_info_main_exterior_wall_area",
    "main_roof_area": "project_info_main_roof_area",
    "adu_living_area": "project_info_adu_living_area",
    "adu_garage_area": "project_info_adu_garage_area",
    "adu_porch_area": "project_info_adu_porch_area",
    "adu_balcony_deck_area": "project_info_adu_balcony_deck_area",
    "adu_exterior_wall_area": "project_info_adu_exterior_wall_area",
    "adu_roof_area": "project_info_adu_roof_area",
    "main_building_area": "project_info_main_building_area",
    "adu_building_area": "project_info_adu_building_area",
    "building_area": "project_info_building_area",
    "living_area": "project_info_living_area",
    "garage_area": "project_info_garage_area",
    "porch_balcony_deck_area": "project_info_porch_balcony_deck_area",
    "exterior_wall_area": "project_info_exterior_wall_area",
    "roof_area": "project_info_roof_area",
    "show_in_cost_summary": "project_info_show_in_cost_summary",
    "is_sub_row": "project_info_is_sub_row",
}

_PROJECT_INFO_EDITABLE_GRID_KEYS = {
    "project_info_project_id",
    "project_info_project_name",
    "project_info_is_sub_row",
    "project_info_project_type",
    "project_info_cost_owner",
    "project_info_latest_progress",
    "project_info_area_type",
    "project_info_house_type",
    "project_info_floor_count",
    "project_info_construction_type",
    "project_info_zone",
    "project_info_occupancy_group",
    "project_info_plot_area",
    "project_info_main_living_area",
    "project_info_main_floor_1_area",
    "project_info_main_floor_2_area",
    "project_info_main_floor_3_area",
    "project_info_main_garage_area",
    "project_info_main_porch_area",
    "project_info_main_balcony_deck_area",
    "project_info_main_exterior_wall_area",
    "project_info_main_roof_area",
    "project_info_adu_living_area",
    "project_info_adu_garage_area",
    "project_info_adu_porch_area",
    "project_info_adu_balcony_deck_area",
    "project_info_adu_exterior_wall_area",
    "project_info_adu_roof_area",
    "project_info_show_in_cost_summary",
}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_project_info_rows(db, *, presented_view: PresentedView | None = None) -> List[GridRow]:
    """Adapt ``ProjectInfoPresenter`` rows to the shared PyQt grid."""
    from costflow.services.project_views import ProjectInfoPresenter

    view = presented_view or ProjectInfoPresenter(db).build_view()
    custom_columns = list(view.custom_columns or ())
    hidden_columns = tuple(view.hidden_columns or ())
    custom_values = (
        {}
        if presented_view is not None
        else {
            (str(row["row_key"]), str(row["column_key"])): str(row["value"] or "")
            for row in db.fetchall(
                """
                SELECT row_key, column_key, value FROM cloud_custom_cell_values
                WHERE org_id='local' AND view_key='project_info' AND is_deleted=0
                """
            )
        }
    )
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
            row.cells[column_key] = (
                str(values.get(column_key) or "")
                if presented_view is not None
                else custom_values.get((project_id, column_key), "")
            )
            row.editable_override.add(column_key)
        row.editable_override.update(_PROJECT_INFO_EDITABLE_GRID_KEYS)
        lineage = dict(presented.lineage or {})
        for source_key, grid_key in _PROJECT_INFO_FIELD_MAP.items():
            if source_key in lineage:
                lineage[grid_key] = lineage[source_key]
        row.raw_cells.update(
            {
                "project_id": project_id,
                "project_number": values.get("project_number") or "",
                "project_name": values.get("project_name") or "",
                "view_key": "project_info",
                "lineage": lineage,
                "hidden_columns": hidden_columns,
                "custom_columns": custom_columns,
            }
        )
        row.cell_bold.update({"project_info_project_id", "project_info_project_name"})
        rows.append(row)
    return rows


def build_project_info_draft_row(draft: dict, ordinal: int) -> GridRow:
    """Build one unsaved project-info draft row for direct in-grid entry."""
    from costflow.services.project_views import project_info_values

    project = {
        "project_id": str(draft.get("project_id") or ""),
        "project_number": str(draft.get("project_number") or ""),
        "project_name": str(draft.get("project_name") or ""),
        "raw_json": "",
    }
    values = project_info_values(project, draft)
    row = GridRow(
        row_id=f"project-info-draft-{ordinal}",
        record_id=-1,
        level=0,
        is_group=False,
        background="#FFFDF2",
    )
    for source_key, grid_key in _PROJECT_INFO_FIELD_MAP.items():
        value = values.get(source_key)
        row.cells[grid_key] = _fmt_amount(value) if isinstance(value, (int, float)) else str(value or "")
    if "is_sub_row" in draft:
        row.cells["project_info_is_sub_row"] = str(draft.get("is_sub_row") or "")
    if "show_in_cost_summary" in draft:
        row.cells["project_info_show_in_cost_summary"] = str(
            draft.get("show_in_cost_summary") or ""
        )
    row.editable_override.update(_PROJECT_INFO_EDITABLE_GRID_KEYS)
    row.raw_cells.update(
        {
            "project_id": project["project_id"],
            "project_number": project["project_number"],
            "project_name": project["project_name"],
            "view_key": "project_info",
            "is_blank_add": True,
            "is_project_info_draft": True,
            "draft_index": ordinal,
        }
    )
    row.tooltips["project_info_project_id"] = _tooltip("grid.tooltip.project_info.create")
    row.cell_bold.update({"project_info_project_id", "project_info_project_name"})
    return row


_COST_CODE_DICT_GRID_KEYS = ("ccd_code", "ccd_desc", "ccd_desc_zh", "ccd_scope_en", "ccd_scope_zh")


def build_cost_code_dict_rows(db) -> List[GridRow]:
    """Rows for the editable 科目释义 dictionary view (``cloud_cost_code_dict``).

    One GridRow per dictionary entry; all five columns are editable. Rows are
    tinted by Cost Code level (一级/二级/三级) via the shared LEVEL_BG palette so the
    view reads like the 科目代码栏."""
    from costflow.db import CostCodeDictDAO
    from costflow.services.cost_code_utils import normalise_cost_code

    rows: List[GridRow] = []
    if db is None:
        return rows

    # #18(owner 2026-06-18): 新增科目按 Cost Code 自动排序——不依赖 sort_index(新行追加在末尾),
    # 而是按规范化 Cost Code(段位零填充, "06-11-0010")排序, 新增码一存即落到正确位置。
    entries = sorted(
        CostCodeDictDAO(db).list("local"),
        key=lambda r: normalise_cost_code(str(r["code"] or "")),
    )
    for r in entries:
        code = str(r["code"] or "")
        try:
            level = int(r["level"])
        except (TypeError, ValueError):
            level = 3
        row = GridRow(
            row_id=f"cost-code-dict-{code}",
            record_id=-1,
            level=0,
            is_group=False,
            background=LEVEL_BG.get(level, "#FFFFFF"),
            cost_code_level=level,  # 大改造III: 左上角行 outline 按字典 Cost Code 层级折叠
        )
        description = str(r["description"] or "")
        code_display, code_matched = _cost_code_display(code, description)
        row.cells["ccd_code"] = code_display
        row.cells["ccd_desc"] = description
        row.cells["ccd_desc_zh"] = str(r["desc_zh"] or "")
        row.cells["ccd_scope_en"] = str(r["scope_en"] or "")
        row.cells["ccd_scope_zh"] = str(r["scope_zh"] or "")
        row.editable_override.update(_COST_CODE_DICT_GRID_KEYS)
        row.semantic_edit_values["ccd_code"] = code
        row.raw_cells.update({"code": code, "view_key": "cost_code_dict"})
        _mark_unmatched_cost_code(row, "ccd_code", code, code_matched)
        row.cell_bold.add("ccd_code")
        rows.append(row)
    # 条8: 末尾空白「新增科目释义」行(code="")——在此行直接输入 Cost Code 即新建, 去掉弹窗。
    blank = GridRow(
        row_id="cost-code-dict-",
        record_id=-1,
        level=0,
        is_group=False,
        background="#FFFFFF",
        cost_code_level=0,  # 空行永不参与层级折叠
    )
    for k in _COST_CODE_DICT_GRID_KEYS:
        blank.cells[k] = ""
    blank.editable_override.update(_COST_CODE_DICT_GRID_KEYS)
    blank.raw_cells.update({"code": "", "view_key": "cost_code_dict", "is_blank_add": True})
    blank.tooltips["ccd_code"] = _tooltip("grid.tooltip.cost_code_dict.create")
    rows.append(blank)
    return rows


_OFF_PROCESS_GRID_KEYS = (
    "op_project",
    "op_cost_code",
    "op_amount",
    "op_cost_item",
    "op_cost_desc",
    "op_payee",
    "op_pay_date",
    "op_include_dynamic",
)


def build_off_process_rows(db) -> List[GridRow]:
    """无流程成本视角行(``cloud_off_process_cost``)。每行一条可编辑记录 + 末尾空「新增」行。

    项目/Cost Code/收款单位显示为可读值(下拉单选编辑); 是否计入动态默认「是」。手动录入没走
    Lark/Ramp 流程、但确实发生的费用 → 经控制器合成虚拟流程拆分计入动态成本。"""
    from costflow.cost_code import load_cost_codes_from_db
    from costflow.db import OffProcessCostDAO

    if db is None:
        return []
    return build_off_process_rows_from_source(
        OffProcessCostDAO(db).list("local"),
        load_cost_codes_from_db(db),
    )


def build_off_process_rows_from_source(
    source_rows: Sequence[dict],
    cost_codes: CostCodeIndex | None = None,
) -> list[GridRow]:
    """Build off-process grid rows from a provided row list."""
    rows: List[GridRow] = []
    for r in source_rows:
        oid = str(r["id"] or "")
        row = GridRow(
            row_id=f"offproc-{oid}",
            record_id=-1,
            level=0,
            is_group=False,
            background="#FFFFFF",
        )
        row.cells["op_project"] = str(r["project_name"] or "")
        code = str(r["cost_code"] or "").strip()
        entry = cost_codes.get(code) if cost_codes is not None else None
        code_display, code_matched = _cost_code_display(
            code,
            getattr(entry, "description", "") if entry is not None else "",
        )
        row.cells["op_cost_code"] = code_display
        row.cells["op_amount"] = str(r["amount"] or "")
        row.cells["op_paid_amount"] = str(
            round(
                sum(_to_float(payment.get("amount")) for payment in (r.get("payments") or [])),
                2,
            )
        )
        row.cells["op_cost_item"] = str(r["cost_item"] or "")
        row.cells["op_cost_desc"] = str(r["cost_desc"] or "")
        row.cells["op_payee"] = str(r["payee"] or "")
        row.cells["op_pay_date"] = str(r["pay_date"] or "")
        include_flag = _parse_in_dynamic_override(r["include_in_dynamic"])
        row.cells["op_include_dynamic"] = _dynamic_display_flag(include_flag is not False)
        row.editable_override.update(_OFF_PROCESS_GRID_KEYS)
        row.raw_cells.update(
            {
                "off_process_id": oid,
                "off_process_cost_id": str(r.get("off_process_cost_id") or ""),
                "off_process_payments": list(r.get("payments") or []),
                "cost_code": code,
                "view_key": "off_process_cost",
            }
        )
        _mark_unmatched_cost_code(row, "op_cost_code", code, code_matched)
        rows.append(row)
    # 末尾空白「新增无流程成本」行(id="")——在此行直接录入即新建一条。
    blank = GridRow(
        row_id="offproc-",
        record_id=-1,
        level=0,
        is_group=False,
        background="#FFFFFF",
    )
    for k in _OFF_PROCESS_GRID_KEYS:
        blank.cells[k] = _dynamic_display_flag(True) if k == "op_include_dynamic" else ""
    blank.cells["op_paid_amount"] = ""
    blank.editable_override.update(_OFF_PROCESS_GRID_KEYS)
    blank.raw_cells.update(
        {"off_process_id": "", "view_key": "off_process_cost", "is_blank_add": True}
    )
    blank.tooltips["op_project"] = _tooltip("grid.tooltip.off_process.create")
    rows.append(blank)
    return rows


def contract_project_ids(contract) -> List[str]:
    """合同头多选的项目清单(R1)。优先 ``raw_json['project_ids']``, 回退单 ``project_id``。"""
    import json

    out: List[str] = []
    raw = None
    try:
        raw = contract["raw_json"]
    except (KeyError, IndexError, TypeError):
        raw = None
    if raw:
        try:
            data = json.loads(raw)
            for p in data.get("project_ids") or []:
                p = str(p or "").strip()
                if p and p not in out:
                    out.append(p)
        except (ValueError, TypeError, AttributeError):
            pass
    if not out:
        single = str(contract["project_id"] or "").strip()
        if single:
            out.append(single)
    return out


def build_contract_ledger_rows(
    db, org_id: str = "local", cost_codes=None, project_resolver=None, vendor_resolver=None
) -> List[GridRow]:
    """合同台账视角行（动态成本大改造 II, R1: 两层嵌套 合同→拆分项目→Cost Code）。

    每份合同一块(merge_group)：头列(序号/项目名称/合同范围/供应商/承包方式/金额/日期/备注)
    跨整块竖向合并; 「合同拆分项目」跨其项目的码行合并(span_overrides); 码/拆分金额每行各自。
    明细由编辑时按 项目×合同范围识别码 自动生成(见 services.contract_ledger_split); 此处只读渲染。
    每份合同末尾附一条空白行(line_id="")供「插入行」: 编辑其 拆分项目/Cost Code/金额 即新建一条。
    合同各明细拆分金额合计 ≠ 合同金额时, 合同金额单元格标红提示。"""
    import json

    from costflow.db import ContractLedgerDAO
    from costflow.services.budget_recognition import recognize_contract_leaf_code

    rows: List[GridRow] = []
    if db is None:
        return rows

    vendor_names_by_id = {
        str(row["vendor_id"] or "").strip(): str(row["vendor_name"] or "").strip()
        for row in db.fetchall(
            """SELECT vendor_id,vendor_name FROM cloud_vendor_master
            WHERE org_id=? AND COALESCE(is_deleted,0)=0""",
            (org_id,),
        )
        if str(row["vendor_id"] or "").strip() and str(row["vendor_name"] or "").strip()
    }
    vendor_ids_by_name: dict[str, list[str]] = {}
    for vendor_id, vendor_name in vendor_names_by_id.items():
        vendor_ids_by_name.setdefault(vendor_name.casefold(), []).append(vendor_id)
    contract_vendor_overrides = {
        str(row["row_key"] or "").strip(): str(row["value"] or "").strip()
        for row in db.fetchall(
            """SELECT row_key,value FROM cloud_custom_cell_values
            WHERE org_id=? AND view_key='contract_ledger'
              AND column_key='recognized_vendor_id' AND COALESCE(is_deleted,0)=0""",
            (org_id,),
        )
        if str(row["row_key"] or "").strip()
    }

    def _scope_code_display(raw: str) -> tuple[str, bool]:
        # 第二验收批·本批2: 合同拆分 Cost Code 显示 "码␠描述"(同流程/科目视角), 不只裸码。
        code = str(raw or "").strip()
        if not code:
            return "", False
        if cost_codes is not None:
            ent = cost_codes.get(code)
            description = str(getattr(ent, "description", "") or "").strip()
            if ent is not None and description:
                return f"{code} {description}", True
            return code, False
        combined = _g_cost_code_combined().get(code, "")
        return (combined, True) if combined else (code, False)

    def _line_user_edited(line) -> bool:
        try:
            return bool(json.loads(line["raw_json"] or "{}").get("user_edited"))
        except (ValueError, TypeError, AttributeError):
            return False

    def _leaf_code_display(raw, method: str, name: str, user_edited: bool) -> tuple[str, bool]:
        # 合同口径(owner 2026-06-20): 合同拆分Cost Code = 识别**叶子码**(合同范围→一二级 +
        # 承包方式→三级, 同 recognize_contract_leaf_code)。**用户手改过的行(user_edited)保留原值**
        # 不再自动识别(手改安全阀)。识别不出则回退原码显示。
        code = str(raw or "").strip()
        if not user_edited and cost_codes is not None:
            leaf, _d = recognize_contract_leaf_code(code, method, name, cost_codes)
            if leaf:
                code = leaf
        return _scope_code_display(code)

    def _recognized_vendor_display(contract) -> tuple[str, str, str]:
        """Return direct master name + internal id + recognition state.

        User override identity wins, then the imported contract vendor id, then
        automatic recognition of the immutable contract supplier text.  A
        deleted/missing master identity never leaks an id into the cell: the
        original supplier text remains visible and is marked unmatched.
        """

        contract_id = str(contract["id"] or "").strip()
        raw_name = str(contract["vendor_name"] or "").strip()
        override_id = contract_vendor_overrides.get(contract_id, "")
        if override_id in vendor_names_by_id:
            return vendor_names_by_id[override_id], override_id, "user"
        imported_id = str(contract["vendor_id"] or "").strip()
        if imported_id in vendor_names_by_id:
            return vendor_names_by_id[imported_id], imported_id, "confirmed"
        exact_ids = vendor_ids_by_name.get(raw_name.casefold(), []) if raw_name else []
        if len(exact_ids) == 1:
            vendor_id = exact_ids[0]
            return vendor_names_by_id[vendor_id], vendor_id, "confirmed"
        if not raw_name:
            return "", "", "empty"
        if vendor_resolver is None:
            return raw_name, "", "unmatched"
        try:
            res = vendor_resolver.resolve(raw_name)
            if getattr(res, "state", "") in ("confirmed", "suggested") and getattr(
                res, "vendor_name", ""
            ):
                return (
                    str(res.vendor_name),
                    str(getattr(res, "vendor_id", "") or ""),
                    str(getattr(res, "state", "") or "confirmed"),
                )
        except Exception:  # noqa: BLE001 — 解析失败回退原名, 不崩渲染
            pass
        return raw_name, "", "unmatched"

    def _project_display(token: str) -> str:
        # 第二验收批·本批3: 合同项目像流程视角一样识别 → 统一显示主数据规范项目名,
        # 不再"有的带 S0042 编码前缀有的不带"。识别不出则原样显示。
        raw = str(token or "").strip()
        if not raw:
            return ""
        if project_resolver is not None:
            try:
                res = project_resolver.resolve_token(raw)
                if getattr(res, "project_name", ""):
                    return str(res.project_name)
            except Exception:
                pass
        return raw

    def _project_id(token: str) -> str:
        # #17(owner 2026-06-18): 台账库里项目以**地址串**存(如 "560 Madrone Ave…" = S0042 的项目名),
        # 而项目级范围过滤(navigation._nav_filter_master_rows)拿的是项目**编码**集合(如 {"S0042"})。
        # 这里把地址串解析成规范项目编码再写进 raw_cells(split_project_raw/projects_raw, 仅该过滤点读),
        # 否则 "地址" 永远 in 不了 {"S0042"} → 项目级合同台账恒空。解析不出(未识别)→ 回退原串。
        raw = str(token or "").strip()
        if not raw:
            return ""
        if project_resolver is not None:
            try:
                pid = getattr(project_resolver.resolve_token(raw), "project_id", "")
                if pid:
                    return str(pid)
            except Exception:
                pass
        return raw

    header_keys = {
        "led_seq",
        "led_projects",
        "led_scope",
        "led_vendor_name",
        "led_recognized_vendor",
        "led_contracting_method",
        "led_contract_amount",
        "led_award_status",
        "led_signed_date",
        "led_remark",
        "led_preview_link",
        "led_download_link",
    }
    for seq, (contract, lines) in enumerate(ContractLedgerDAO(db).list_with_lines(org_id), start=1):
        cid = str(contract["id"])
        merge = f"ledger-ct-{cid}"
        projects = contract_project_ids(contract)
        # 明细按项目分组; 行内 project_id 为空(历史单项目合同)时回退到合同首项目。
        fallback_pid = projects[0] if projects else ""
        by_project: dict = {}
        total_split = 0.0
        for ln in lines:
            pid = str(ln["project_id"] or "").strip() or fallback_pid
            by_project.setdefault(pid, []).append(ln)
            if ln["split_amount"] is not None:
                total_split += float(ln["split_amount"])
        # 项目组顺序 = 合同选中项目 + 明细里出现但未在选中项目中的(兜底)。
        ordered_projects = list(projects)
        for pid in by_project:
            if pid and pid not in ordered_projects:
                ordered_projects.append(pid)

        amount = contract["contract_amount"]
        mismatch = amount is not None and abs(total_split - float(amount)) > 0.01
        # 合同口径: 识别叶子要「合同范围(=contract_name)定一二级 + 承包方式定三级」。
        c_name = str(contract["contract_name"] or "")
        try:
            c_method = str(contract["contracting_method"] or "")
        except (KeyError, IndexError):
            c_method = ""

        block_rows: List[GridRow] = []

        def _new_line_row(line, pid: str, pidx: int) -> GridRow:
            line_id = str(line["id"]) if line is not None else ""
            row = GridRow(
                row_id=f"ledger-{cid}::{line_id}",
                record_id=-1,
                level=0,
                is_group=False,
                background="#FFFFFF",
                merge_group=merge,
            )
            row.cells["led_split_project"] = _project_display(pid)
            # #17: 存解析后的项目编码(供项目级范围过滤匹配 {"S0042"}); 显示列仍用项目名(上一行)。
            row.raw_cells["split_project_raw"] = _project_id(pid)
            # 拆分项目 仅在同项目码行间合并。
            row.span_overrides["led_split_project"] = f"ledproj-{cid}-{pidx}"
            if line is not None:
                split = line["split_amount"]
                scope_display, scope_matched = _leaf_code_display(
                    line["scope_cost_code"], c_method, c_name, _line_user_edited(line)
                )
                row.cells["led_scope_code"] = scope_display
                row.raw_cells["scope_cost_code"] = str(line["scope_cost_code"] or "")
                if scope_display and not scope_matched:
                    row.cell_backgrounds["led_scope_code"] = ui_colors.RECOGNITION_UNMATCHED
                    row.tooltips["led_scope_code"] = _tooltip(
                        "grid.tooltip.cost_code.unmatched"
                    )
                row.cells["led_scope_split_amount"] = (
                    _fmt_amount(split) if split is not None else ""
                )
            row.shared_columns.update(header_keys)
            row.raw_cells.update(
                {"contract_id": cid, "line_id": line_id, "view_key": "contract_ledger"}
            )
            return row

        real_line_count = 0
        for pidx, pid in enumerate(ordered_projects):
            plines = by_project.get(pid, [])
            if not plines:
                # 项目暂无明细(刚选项目还没识别出码) → 占位空码行, 供手填。
                block_rows.append(_new_line_row(None, pid, pidx))
                continue
            for ln in plines:
                block_rows.append(_new_line_row(ln, pid, pidx))
                real_line_count += 1
        # owner 反馈4a: 不再给每份合同恒附幽灵空白行(单项目单明细应只显示 1 行)。
        # 仅当整份合同尚无任何「真实明细」时, 留一条可编辑空行供起步(新增明细改走右键「新增明细行」)。
        if not block_rows:
            # 全新合同(没项目没明细): 一行既是头行又是可编辑插入行。
            starter = _new_line_row(None, "", 0)
            starter.editable_override.add("led_split_project")
            block_rows.append(starter)
        elif real_line_count == 0:
            # 选了项目但还没识别出明细(全是占位行): 末尾留一条可编辑插入行。
            add_row = _new_line_row(None, "", len(ordered_projects))
            add_row.editable_override.add("led_split_project")
            block_rows.append(add_row)

        # 头列只填首行(其余靠合并显示)。
        first = block_rows[0]
        first.cells["led_seq"] = str(seq)
        first.cells["led_projects"] = " | ".join(_project_display(p) for p in projects)
        # #17: 头行多项目也存解析后编码(过滤分支按 "|" 切分逐个比对范围集合)。
        first.raw_cells["projects_raw"] = " | ".join(_project_id(p) for p in projects)
        first.cells["led_scope"] = str(contract["contract_name"] or "")
        first.cells["led_vendor_name"] = str(contract["vendor_name"] or "")
        recognized_vendor, recognized_vendor_id, recognized_vendor_state = (
            _recognized_vendor_display(contract)
        )
        first.cells["led_recognized_vendor"] = recognized_vendor
        first.raw_cells["recognized_vendor_id"] = recognized_vendor_id
        first.raw_cells["recognized_vendor_state"] = recognized_vendor_state
        first.editable_override.add("led_recognized_vendor")
        if recognized_vendor_state == "user":
            first.cell_backgrounds["led_recognized_vendor"] = ui_colors.USER_MODIFIED
            first.tooltips["led_recognized_vendor"] = _tooltip(
                "grid.tooltip.vendor.user_confirmed"
            )
        elif recognized_vendor_state == "empty":
            first.cell_backgrounds["led_recognized_vendor"] = ui_colors.RECOGNITION_EMPTY
            first.tooltips["led_recognized_vendor"] = _tooltip(
                "grid.tooltip.vendor.empty"
            )
        elif recognized_vendor_state == "unmatched":
            first.cell_backgrounds["led_recognized_vendor"] = (
                ui_colors.RECOGNITION_UNMATCHED
            )
            first.tooltips["led_recognized_vendor"] = _tooltip(
                "grid.tooltip.vendor.unmatched"
            )
        try:
            first.cells["led_contracting_method"] = str(contract["contracting_method"] or "")
        except (KeyError, IndexError):
            first.cells["led_contracting_method"] = ""
        first.cells["led_contract_amount"] = _fmt_amount(amount) if amount is not None else ""
        try:
            first.cells["led_award_status"] = _award_status_display(
                contract["award_status"]
            )
        except (KeyError, IndexError):
            first.cells["led_award_status"] = ""
        first.cells["led_signed_date"] = str(contract["signed_date"] or "")
        first.cells["led_remark"] = str(contract["remark"] or "")
        # owner 2026-06-27: 预览/下载链接(只读)。try/except 兼容刚迁移、值为 NULL 的老行(同 award_status)。
        for _key, _col in (("led_preview_link", "preview_url"), ("led_download_link", "download_url")):
            try:
                first.cells[_key] = str(contract[_col] or "")
            except (KeyError, IndexError):
                first.cells[_key] = ""
        first.cell_bold.add("led_scope")
        if mismatch:
            first.cell_fg["led_contract_amount"] = "#C62828"  # 拆分合计≠合同金额, 标红提示
        rows.extend(block_rows)
    return rows


def build_cost_summary_rows(
    db,
    *,
    filters=None,
    user_id: str = "local",
    include_unconfirmed: bool = True,
    presented_view: PresentedView | None = None,
) -> List[GridRow]:
    """Adapt the redesign ``CostSummaryPresenter`` rows to the shared PyQt grid."""
    from costflow.services.project_views import CostSummaryPresenter

    view = presented_view or CostSummaryPresenter(db).build_view(
        filters=filters,
        user_id=user_id,
        include_unconfirmed=include_unconfirmed,
    )
    custom_columns = list(view.custom_columns or ())
    hidden_columns = tuple(view.hidden_columns or ())
    custom_values = (
        {}
        if presented_view is not None
        else {
            (str(row["row_key"]), str(row["column_key"])): str(row["value"] or "")
            for row in db.fetchall(
                """
                SELECT row_key, column_key, value FROM cloud_custom_cell_values
                WHERE org_id='local' AND view_key='cost_summary' AND is_deleted=0
                """
            )
        }
    )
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
        filter_names = [project_name] if project_name else []
        row_key = str(presented.row_key or project_id or project_name)
        row = GridRow(
            row_id=f"summary-{row_key}",
            record_id=-1,
            level=0,
            is_group=False,
            background=ui_colors.UNCONFIRMED_BG
            if presented.section == "unconfirmed"
            else ui_colors.LEVEL_L0,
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
            row.cells[column_key] = (
                str(values.get(column_key) or "")
                if presented_view is not None
                else custom_values.get((row_key, column_key), "")
            )
            row.editable_override.add(column_key)
        if project_id:
            row.editable_override.update(
                {
                    "summary_project_type",
                    "summary_cost_owner",
                    "summary_latest_progress",
                    "summary_area_type",
                    "summary_pending_cost_note",
                }
            )
        row.raw_cells.update(values)
        row.raw_cells.update(
            {
                "project_id": project_id,
                "project_key": project_id or row_key,
                "project_name": project_name,
                "row_key": row_key,
                "filter_names": filter_names,
                "view_key": "cost_summary",
                "section": presented.section,
                "lineage": presented.lineage,
                "hidden_columns": hidden_columns,
                "custom_columns": custom_columns,
            }
        )
        row.cell_bold.update({"summary_project_id", "summary_project_name"})
        if presented.section == "unconfirmed":
            row.cell_fg["summary_project_name"] = ui_colors.UNCONFIRMED_FG
            row.tooltips["summary_project_name"] = _tooltip(
                "grid.tooltip.project.unconfirmed"
            )
        rows.append(row)
    return rows


# ★卡顿根治(异步安全地基): 下面这些「单次 build_rows 内的模块级 handoff」原为模块全局变量。一旦
# build_rows 挪到后台线程, 前后台两个线程会抢同一块全局便签 → 数字算错/崩溃。改为 **thread-local**:
# 每个线程各持一份, 互不干扰。单线程行为完全不变(同一线程内先 set 再 build, 读到的就是自己刚 set 的)。
# 这些便签仅 presenter 内部使用(外部零引用), 故 thread-local 化安全无副作用。
_TLS = threading.local()

# 修#8 (卡顿·死代码清理·2026-06-24): build_rows 里 3 处纯浪费, flag 默认 ON 跳过浪费。
# =0 退回老行为 (全部计算, 回退用)。详见 plan 8.6/8.7/8.9。
_DEAD_CODE_CLEANUP = os.environ.get("COSTFLOW_DEAD_CODE_CLEANUP", "1") != "0"

# 场景3/4e(owner 2026-06-27 裁决 A·手改优先): 工人付款行上用户**手动**改了识别 Cost Code
# (state='user') → 以用户码为准, 跳过工人自动归集码; 工人码(owner 2026-06-15「工人码为准」)
# 只在用户没手改时生效。=0 退回老行为(工人码恒覆盖, 即裁决 B)。详见 plan 增补11/增补13。
_HONOR_USER_RECOGNIZED_CODE = os.environ.get("COSTFLOW_HONOR_USER_RECOG_CODE", "1") != "0"

# L1 流程父行在 FLOW 与 COST_CODE 明细块都会显示。两处都必须由当前子行的
# 权威项目名称合成，不能把 scoped 父行显示成“空项目名称”或旧项目快照。
_L1_MAP_VIEWS = frozenset({ViewMode.FLOW, ViewMode.COST_CODE})
# 8.7: dyn_flat 只被 COST_CODE / METRICS / FEE_CATEGORY 消费, 其余视角不用。
_DYN_FLAT_VIEWS = frozenset({ViewMode.COST_CODE, ViewMode.METRICS, ViewMode.FEE_CATEGORY})


# item 1C-2: project_id → current master name, refreshed per build_rows() call and
# read by _populate() so 识别项目名称 reflects a live master rename without re-recognising.
def _g_recognition_name() -> Dict[str, str]:
    return getattr(_TLS, "recognition_name_by_id", None) or {}


def _set_recognition_name_map(project_resolver) -> None:
    idx = getattr(project_resolver, "index", None)
    all_projects = getattr(idx, "all", None) or []
    _TLS.recognition_name_by_id = {
        str(p.project_id): str(p.name) for p in all_projects if getattr(p, "project_id", "")
    }


# 动态成本大改造 M1: bare cost code → "code␠Description"，每次 build_rows 刷新，供
# _populate 把 识别Cost Code 单元格显示成 combined 形式(随字典改名实时跟随)。
def _g_cost_code_combined() -> Dict[str, str]:
    return getattr(_TLS, "cost_code_combined", None) or {}


def _set_cost_code_combined_map(cost_codes) -> None:
    ordered = getattr(cost_codes, "ordered", None) or []
    _TLS.cost_code_combined = {
        str(e.code).strip(): f"{str(e.code).strip()} {str(e.description).strip()}"
        for e in ordered
        if str(getattr(e, "code", "") or "").strip()
        and str(getattr(e, "description", "") or "").strip()
    }


# 动态成本大改造 M5: 合同匹配上下文(由控制层 _v2_build_contracts_by_row 在调 build_rows 前注入)。
# thread-local handoff(见 _TLS 说明), 避免改 build_rows 的全部调用点、且后台线程安全。
# R6: _CONTRACT_AMOUNT_BY_CODE=各 Cost Code 合同金额(台账拆分承诺额 incurred_by_code), 供科目「合同金额」列。
# v18 承诺口径(owner 2026-06-20): _CONTRACT_COMMITMENT_BY_CODE=当前范围每叶子码「已签合同承诺额」。
# None=未提供(回退旧逐(合同,码)口径); dict(可空)=承诺口径(每码 max(承诺,实付), 已签未付计全额, 无流程合同码也计)。
def _g_contract_names() -> Dict[str, List[str]]:
    return getattr(_TLS, "contract_names_by_code", None) or {}


def _g_contract_ambiguous() -> Set[str]:
    return getattr(_TLS, "contract_ambiguous_rows", None) or set()


def _g_contract_amount() -> Dict[str, float]:
    return getattr(_TLS, "contract_amount_by_code", None) or {}


def _g_contract_commitment() -> Optional[Dict[str, float]]:
    return getattr(_TLS, "contract_commitment_by_code", None)


def _g_contract_dicts() -> Dict[str, List[dict]]:
    """★Owner 2026-06-24 科目视角合同范围列 metadata 补漏: 各 Cost Code 的合同 dict 列表(含
    vendor/contract_method/total_amount/splits, 形状同 contract_matching._contract_dict)。
    Branch B(无流程合同)用此显完整 metadata, 与 Branch A 同款。空 dict = 未提供, 退回旧 names。"""
    return getattr(_TLS, "contract_dicts_by_code", None) or {}


def set_contract_match_context(
    names_by_code=None,
    ambiguous_rows=None,
    amount_by_code=None,
    commitment_by_code=None,
    dicts_by_code=None,
) -> None:
    _TLS.contract_names_by_code = dict(names_by_code or {})
    _TLS.contract_ambiguous_rows = set(ambiguous_rows or set())
    _TLS.contract_amount_by_code = dict(amount_by_code or {})
    _TLS.contract_commitment_by_code = (
        None if commitment_by_code is None else dict(commitment_by_code)
    )
    _TLS.contract_dicts_by_code = dict(dicts_by_code or {})


def _scope_commitment(codes) -> Optional[Dict[str, float]]:
    """v18 承诺口径: 当前范围内给定码集合的「已签合同承诺额」子集, 喂 contract_incurred_amount 的
    ``commitment_by_code``(每码 max(承诺,实付))。上下文未提供承诺(None)→ 返回 None(回退旧逐(合同,码)
    口径, 零行为改变)。各码独立加性 → 逐码 own 求和的合计与成本汇总/状态栏一致(明细==合计)。"""
    commitment = _g_contract_commitment()
    if commitment is None:
        return None
    return {c: _to_float(commitment.get(c, 0.0)) for c in codes}


# R4: 工人姓名(归一化) → 其名单里的 Cost Code 列表。供科目视角在叶子无识别码且识别供应商名称
# 是工人时按工人补码(与工人名单视角同源, 单次 build_rows 内的模块级 handoff)。
def _g_worker_codes() -> Dict[str, List[str]]:
    return getattr(_TLS, "worker_codes_by_name", None) or {}


def _set_worker_codes_map(worker_codes_by_name) -> None:
    _TLS.worker_codes_by_name = {
        _norm_name(k): [str(c).strip() for c in (v or []) if str(c).strip()]
        for k, v in (worker_codes_by_name or {}).items()
        if str(k or "").strip()
    }


def _recognized_leaf_display(sr: SplitRow) -> str:
    """叶子行(L0/L2)的识别项目显示名：按冻结 id 取主数据现名 → 退回快照名 → ''。"""
    rid = sr.recognized_project_id or ""
    live = _g_recognition_name().get(rid, "") if rid else ""
    return (live or (sr.recognized_project_name or "")).strip()


# C1: 一级行(L1) row_id → (识别项目名称合成串, 背景色)。一级行本身不识别，其识别项目集
# = 各二级子行识别名去重保序后 | 连接。供 _populate 显示一级行识别格 + 给多选编辑器预勾。
# thread-local handoff(见 _TLS 说明), 后台线程安全。
def _g_l1_recognized() -> Dict[str, Tuple[str, str]]:
    return getattr(_TLS, "l1_recognized_by_row", None) or {}


def _set_l1_recognized_map(records: Sequence[Record], split_engine: SplitEngine) -> None:
    by_parent: Dict[str, List[SplitRow]] = defaultdict(list)
    by_record = split_engine.rows_by_record
    for rec in records:
        rows = by_record.get(rec.record_id) or ()
        for sr in rows:
            # 两层: 流程行(L1)识别名 = 其直接拆分科目行(level3叶子)识别名合成。
            # (兼容遗留三层: L1 的直接子为 level2 拆分项目行时, 也合成自它们。)
            if sr.level in (2, 3) and sr.parent_row_id:
                by_parent[sr.parent_row_id].append(sr)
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
    _TLS.l1_recognized_by_row = out


def build_rows(
    records: Sequence[Record],
    split_engine: SplitEngine,
    cost_codes: CostCodeIndex,
    *,
    view_mode: ViewMode,
    contracts_by_row: Optional[Dict[str, dict]] = None,  # row_id -> contract dict
    budgets: Optional[Dict[Tuple[str, str], dict]] = None,  # (project, code) -> budget dict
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
    project_budgets_by_code: Optional[Dict[str, list]] = None,
    worker_roster: Optional[List[dict]] = None,
    worker_codes_by_name: Optional[Dict[str, list]] = None,
    vendor_scope_by_id: Optional[Dict[str, str]] = None,
) -> List[GridRow]:
    """Produce a flat ordered list of ``GridRow`` for the grid.

    The presenter is read-only over its inputs — it never mutates the
    SplitEngine; that's reserved for ``on_cell_changed`` after a user edit.
    """
    contracts_by_row = contracts_by_row or {}
    budgets = budgets or {}
    download_status = download_status or {}
    hide_split_row_ids = hide_split_row_ids or set()
    # item 1C-2: build-scoped map project_id → CURRENT master name so 识别项目名称
    # follows a master rename live (the row stores only the frozen id). Single
    # build_rows pass, single thread, so a module-level handoff to _populate is safe.
    _set_recognition_name_map(project_resolver)
    _set_cost_code_combined_map(cost_codes)  # 动态成本大改造 M1: 识别Cost Code 显示映射
    _set_worker_codes_map(worker_codes_by_name)  # R4: 工人收款单位 → Cost Code 归位
    user_modified_cells = user_modified_cells or set()
    adjustment_logs = adjustment_logs or {}
    analysis_overrides = analysis_overrides or {}

    # Flatten: one entry per record per split row, ordered.
    flat: List[Tuple[Record, SplitRow]] = []
    by_record = split_engine.rows_by_record
    for rec in records:
        # 修#8.9: 原 `by_record.get(rid) or split_engine.auto_split(rec)` 把 [](空列表, falsy)
        # 和 None 当一样 → 真零拆分的 record 每次刷新都触发 auto_split 重算 (永动浪费)。改成显式
        # `is None` 判定 + 写回 cache, 让零拆分 record 只算一次。
        if _DEAD_CODE_CLEANUP:
            rows = by_record.get(rec.record_id)
            if rows is None:
                rows = split_engine.auto_split(rec)
                by_record[rec.record_id] = rows
        else:
            rows = by_record.get(rec.record_id) or split_engine.auto_split(rec)
        for sr in rows:
            if sr.row_id in hide_split_row_ids:
                continue
            flat.append((rec, sr))
    # C1: 一级行识别格 = 子行识别名合成(用全部子行，不受筛选隐藏影响)。
    # 结果在 FLOW 与 COST_CODE 的 L1 父行被 _populate 读取；其他视角跳过。
    if not _DEAD_CODE_CLEANUP or view_mode in _L1_MAP_VIEWS:
        _set_l1_recognized_map(records, split_engine)
    else:
        # 仍要清空 TLS, 防上次 build (FLOW) 的残留被本次 (别视角) 误读
        _TLS.l1_recognized_by_row = {}

    # owner 2026-06-23: 「是否计入动态成本=否」的流程不计入动态成本 → 科目/费用类别/指标(逐码动态
    # 成本口径)视角**整行隐去且不计金额**, 与状态栏/成本汇总/收款单位/付款统一口径(成本汇总
    # _build_cost_summary_view、供应商 _build_supplier_view 早按 record_in_dynamic 排除; 此前科目/费用
    # 类别/指标/成本报告漏排, 致这些视角比状态栏虚高 Recalled/Rejected 等非动态流程额)。流程视角
    # (FLOW)仍显示全部——是/否 开关就在那一列改。报告/指标矩阵在 _v2_subject_amounts_by_project 同步排除。
    # 修#8.7: dyn_flat 只被 COST_CODE / METRICS / FEE_CATEGORY 消费, 其余视角不用 → 只在需要时算
    # (省 ~120ms 每 FLOW/SUPPLIER/COST_SUMMARY/CONTRACT/WORKER_ROSTER 刷新)。
    if not _DEAD_CODE_CLEANUP or view_mode in _DYN_FLAT_VIEWS:
        dyn_flat = [pair for pair in flat if _record_in_dynamic(pair[0])]
    else:
        dyn_flat = []  # 不会被下面任何分支用到 (这些视角走 flat)

    if view_mode == ViewMode.COST_SUMMARY:
        rows = _build_cost_summary_view(
            flat,
            budgets,
            contracts_by_row,
            analysis_overrides,
            project_resolver,
            token_overrides=cost_summary_token_overrides,
            split_engine=split_engine,
            cost_codes=cost_codes,
            project_budgets_by_code=project_budgets_by_code,
        )
    elif view_mode == ViewMode.COST_CODE:
        rows = _build_cost_code_view(
            dyn_flat,  # 排除「否」流程: 整行隐去且不计动态成本(与状态栏统一)
            cost_codes,
            budgets,
            contracts_by_row,
            download_status,
            user_modified_cells,
            adjustment_logs,
            analysis_overrides,
            project_budgets_by_code,
        )
    elif view_mode == ViewMode.FLOW:
        if flow_group_by_cost_code:
            rows = _build_flow_cost_code_view(
                flat,
                cost_codes,
                contracts_by_row,
                download_status,
                user_modified_cells,
                adjustment_logs,
            )
        else:
            # Phase 2.1 — flat list, one row per (record, split). No group
            # headers or vertical merges; the column model already drops
            # contract/budget columns in FLOW mode.
            rows = [
                _populate(
                    rec,
                    sr,
                    contracts_by_row.get(sr.row_id),
                    download_status.get(rec.record_id),
                    user_modified_cells,
                    adjustment_logs,
                )
                for rec, sr in flat
            ]
    elif view_mode == ViewMode.SUPPLIER:
        rows = _build_supplier_view(
            flat,
            contracts_by_row,
            download_status,
            user_modified_cells,
            adjustment_logs,
            vendor_resolver,
            vendor_scope_by_id,
        )
    elif view_mode == ViewMode.WORKER_ROSTER:
        rows = _build_worker_roster_view(flat, worker_roster or [])
    elif view_mode == ViewMode.METRICS:
        rows = _build_metrics_view(
            dyn_flat,  # 排除「否」流程(动态成本口径)
            cost_codes,
            budgets,
            contracts_by_row,
            download_status,
            user_modified_cells,
            adjustment_logs,
            analysis_overrides,
            metric_mode,
        )
    elif view_mode == ViewMode.FEE_CATEGORY:
        rows = _build_fee_category_view(
            dyn_flat,  # 排除「否」流程: 整行隐去且不计动态成本(与状态栏统一)
            cost_codes,
            budgets,
            contracts_by_row,
            analysis_overrides,
            project_budgets_by_code,
        )
    else:
        # owner 2026-06-24: 合约视角(ViewMode.CONTRACT)已删除——此前它是 else 兜底分支。其余 view_mode
        # 各走独立渲染路径(不经 build_rows), 故此处仅作防御: 未知模式不渲染数据行, 不抛异常。
        rows = []

    return rows


def build_footer_row(
    rows: Sequence[GridRow],
    columns: Sequence[object],
    view_mode: ViewMode,
    budget_grand_total: Optional[float] = None,
    incurred_grand_total: Optional[float] = None,
) -> Optional[GridRow]:
    """Build a footer total from the rows currently visible in the grid.

    ``budget_grand_total`` (owner 2026-06-13「求和身份证」, 仅科目视角无表头筛选时由控制器传入):
    科目视角预算合计 = 锚定预算表「合计行金额」(=Excel 总额, 权威), 覆盖逐码累加值——归并到上级码
    的非标预算/尾部加价在分部层级之外, 逐码求和凑不出 Excel 总额。``None``(有筛选/别视角)→ 维持
    逐码 own 求和(只统计可见子集)。

    ``incurred_grand_total`` (P1 财务唯一口径, owner 2026-06-20): 范围级**承诺口径已发生**, 与底部
    「当前展示」状态栏完全同源(``CostSummaryPresenter`` 整项目桶, 见 grid_controller
    ``_v2_incurred_grand_total_for_records``)。不为 ``None`` 时, 科目/费用类别合计行的「已发生」直接
    用它(而非逐码行加总), 使**合计行 == 状态栏 by construction**——杜绝两条求和路径漂移(逐码路径会
    ①丢未识别/空码叶子, ②合同跨多码时 max(承诺,实付) 逐码相加虚高)。``None``(有表头筛选/别视角)→
    维持逐码求和统计可见子集。待发生/动态/超支仍按合计口径与预算总额对账(不变)。"""
    if not rows:
        return None

    # #4(owner 2026-06-18): 合计行有数据的列即便净额为 0 也显 0.00(不留空白), 便于核对(尤其预算超支
    # 列)。明细行仍用 _fmt_amount(0 留空)不变 —— 只 footer 合计单元格走 _ff。
    def _ff(v) -> str:
        return _fmt_amount(v, zero_blank=False)

    amount_keys = {
        getattr(c, "key", "")
        for c in columns
        if getattr(c, "is_amount", False)
        and not getattr(c, "is_percent", False)
        and not getattr(c, "no_footer_sum", False)  # 条7: 单价/比率列不求和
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
        footer.cells[first_key] = _ui_t("status.current_filter_total")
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
    # 指标矩阵(审计 B1, 2026-06-21): 成本列(``::dynamic``)经 hierarchy_rollup 卷出父级层级小计, 父级行带
    # 非 0 dynamic。合计若把父级小计与其叶子重复相加 → 2~3 倍虚高。预计算「父级码」= 行集内**是另一行码祖先**
    # 的码; 合计 ``::dynamic`` 列时跳过这些父级行(只加叶子, 等价 Σ叶子)。预算列(``::budget``)是 own 不卷, 照常全加。
    _metrics_parent_codes: Set[str] = set()
    if view_mode == ViewMode.METRICS:
        _mx_codes = {
            str((getattr(r, "raw_cells", None) or {}).get("cost_code") or "")
            for r in rows
            if str(r.row_id or "") != "__totals__"
        }
        _mx_codes.discard("")
        for _mc in _mx_codes:
            for _anc in cost_rollup.code_ancestors(_mc):
                if _anc in _mx_codes:
                    _metrics_parent_codes.add(_anc)
    for key in amount_keys:
        total = 0.0
        has_value = False
        seen_flow_records: Set[int] = set()
        seen_split_rows: Set[str] = set()
        seen_applied_keys: Set[str] = set()
        for row in rows:
            if row.row_id == "__totals__":
                continue
            if view_mode == ViewMode.COST_CODE:
                if key in {"split_amount", "flow_amount"}:
                    if row.is_group:
                        continue
                elif key.startswith("subject_") or key.startswith("bg_"):
                    # owner 2026-06-12: 预算/已发生/待发生/动态/超支/结余等按码列只合计小计行(is_group),
                    # 不计预算明细行/流程行; 走 __footer_own 取 own 值, 防 L1/L2/L3 双计。
                    # owner 2026-06-24 大改造: subject_dynamic_cost 也走自然求和(以前由旧 #10 合成,
                    # 现在 own 值由 _build_cost_code_view 的 __footer_own 提供 = own_incurred + own_unincurred)。
                    if not row.is_group:
                        continue
                elif row.is_group:
                    continue
            elif view_mode == ViewMode.FLOW:
                if row.is_group:
                    continue
            elif view_mode == ViewMode.FEE_CATEGORY:
                # 合计只加类别行。类别行从科目层已算好的 L1 待发生/
                # 超支/结余取数，并对 own 预算和 own 已发生分类汇总。若再加明细行，
                # 会把类别小计与科目明细重复计入。
                if not row.is_group:
                    continue
            elif view_mode == ViewMode.METRICS:
                # 审计 B1: 成本列(::dynamic, 卷父级小计)合计**只加叶子**, 跳父级层级小计行(否则 2~3 倍虚高);
                # 预算列(::budget, own 不卷)照常全加, 不在此跳。
                if str(key).endswith("::dynamic"):
                    _mc = str((getattr(row, "raw_cells", None) or {}).get("cost_code") or "")
                    if _mc and _mc in _metrics_parent_codes:
                        continue
            elif view_mode == ViewMode.WORKER_ROSTER:
                # 审计 B2: 「已申请支付金额」按**识别名/匹配键**去重——两个工人名归一到同一标准供应商时各显全额,
                # 合计若直接相加 → 双计。同一 match_key 只计一次(逐行仍各显全额, 那属主数据重复录入另一议题)。
                if key == "wk_applied_amount":
                    _mk = str((getattr(row, "raw_cells", None) or {}).get("_wk_match_key") or "")
                    if _mk:
                        if _mk in seen_applied_keys:
                            continue
                        seen_applied_keys.add(_mk)
            if key == "flow_amount" and view_mode != ViewMode.SUPPLIER:
                # 供应商视角每行已是「按收款单位去重」的聚合行(record_id=-1), 直接相加即可;
                # 其它视角按 record_id 去重避免一条流程的多个叶子重复计流程金额。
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
            if (
                view_mode == ViewMode.COST_CODE
                and row.is_group
                and (key.startswith("subject_") or key.startswith("bg_"))
            ):
                # 合计行去重(owner 2026-06-12): 用该码 own(去重)值而非 rolled 小计值, 防把
                # L1/L2/L3 小计行重复相加(Σ own = 权威总额)。__footer_own 由 _build_cost_code_view 存。
                _own = (getattr(row, "raw_cells", None) or {}).get("__footer_own")
                if isinstance(_own, dict) and key in _own:
                    text = _own[key]
            if text in ("", None):
                continue
            total += _to_float(text)
            has_value = True
        if has_value:
            footer.cells[key] = _ff(total)
            footer.cell_bold.add(key)
            footer.cell_fg[key] = ui_colors.FOOTER_FG
    # owner 2026-06-24 大改造: 旧 #10 合计待发生整范围净额对账 + P1 唯一口径 + G2/G3 带符号合计超支
    # 全部退役。新规则铁律: 合计 = Σ 所有码 own 值 (上方 amount_keys 循环已按 __footer_own[key] 算好,
    # subject_unincurred_dynamic_cost/subject_budget_overrun/subject_budget_surplus 自动跟随)。
    # owner 已默许副作用「合计待发生可能 > 预算总额」(因预算挂叶子/已发生记父级的错位是真实数据)。
    if (
        view_mode == ViewMode.COST_CODE
        and budget_grand_total is not None
        and "bg_amount" in amount_keys
    ):
        # owner 2026-06-13「求和身份证」: 科目视角预算合计锚定 Excel 合计行金额(权威), 覆盖逐码累加。
        # 此条铁律 owner 2026-06-24 大改造未动 (只有动态/待发生/超支/结余改 Σ 叶子, 预算仍锚定)。
        footer.cells["bg_amount"] = _ff(budget_grand_total)
        footer.cell_bold.add("bg_amount")
        footer.cell_fg["bg_amount"] = ui_colors.FOOTER_FG
    if (
        view_mode == ViewMode.FEE_CATEGORY
        and budget_grand_total is not None
        and "fee_budget_amount" in amount_keys
    ):
        # 同 bg_amount 思路: 费用类别 合计预算也锚 Excel 合计行 (与科目同源)。其它 fee_* 列依 row 自然求和。
        footer.cells["fee_budget_amount"] = _ff(budget_grand_total)
        footer.cell_bold.add("fee_budget_amount")
        footer.cell_fg["fee_budget_amount"] = ui_colors.FOOTER_FG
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
    # Process columns are immutable record-level source facts.  A split leaf's
    # project/cost-code fields describe its derived allocation and must never
    # replace the original process values in any view.
    cells["project_name"] = rec.get("sw_project_addr")
    cells["flow_type"] = rec.display_flow_type
    cells["request_no"] = rec.get("request_no")
    cells["flow_status"] = rec.status_text
    cells["attachment"] = _compose_attachment(rec)
    cells["split_row_type"] = _ui_t(split_row_type_key(sr.level))
    grow.raw_cells["split_row_type_key"] = split_row_type_key(sr.level)
    cells["split_basis"] = sr.split_basis
    cells["remark"] = rec.get("remark")
    _flow_code = str(rec.get("sw_cost_code") or "").strip()
    _flow_code_display, _flow_code_matched = _cost_code_display(
        _flow_code,
        descriptions_by_code=_g_cost_code_combined(),
    )
    cells["sw_cost_code"] = _flow_code_display
    grow.raw_cells["sw_cost_code"] = _flow_code
    _mark_unmatched_cost_code(
        grow,
        "sw_cost_code",
        _flow_code,
        _flow_code_matched,
    )
    # 识别Cost Code (动态成本大改造 M1): 取数叶子(L0/L3)自身识别。显示 "code␠Description"
    # (随字典改名实时跟随, 不采信历史快照说明)。D3 未识别 → 保留原流程Cost Code 文本 + 黄底提示。
    # L1 汇总行 / 遗留 L2 不识别, 仅回显原码不着色。
    if sr.level in (0, 3):
        _rcc = sr.recognized_cost_code or ""
        # K1(owner 2026-06-23): 付给工人的流程, 科目视角按「工人对应Cost Code」归集到该码行;
        # 识别Cost Code 单元格也必须显示同一码(=归集码), 否则会「归集到 B 码行、识别码却仍显 A」造成歧义。
        # _grouping_code_with_worker 即归集口径: 已有识别码先保留; 识别码为空且工人单工种时才补工人码。
        _eff = _grouping_code_with_worker(rec, sr)
        if _eff and _eff != _rcc:
            # 工人补空码(字典码→正常显示) 或 未识别回退原码(不在字典→黄底待确认)。
            _combined, _matched = _cost_code_display(
                _eff,
                descriptions_by_code=_g_cost_code_combined(),
            )
            cells["recognized_cost_code"] = _combined
            grow.raw_cells["recognized_cost_code"] = _eff
            if not _matched:
                grow.cell_backgrounds["recognized_cost_code"] = ui_colors.RECOGNITION_UNMATCHED
                grow.tooltips["recognized_cost_code"] = _tooltip(
                    "grid.tooltip.cost_code.unmatched"
                )
        elif _rcc:
            _combined, _matched = _cost_code_display(
                _rcc,
                descriptions_by_code=_g_cost_code_combined(),
            )
            cells["recognized_cost_code"] = _combined
            grow.raw_cells["recognized_cost_code"] = _rcc
            if not _matched and _rcc != _NO_COST_CODE_LABEL:
                grow.cell_backgrounds["recognized_cost_code"] = (
                    ui_colors.RECOGNITION_UNMATCHED
                )
                grow.tooltips["recognized_cost_code"] = _tooltip(
                    "grid.tooltip.cost_code.unmatched"
                )
            elif (sr.recognized_cost_code_state or "") == "user":
                grow.cell_backgrounds["recognized_cost_code"] = ui_colors.USER_MODIFIED
                grow.tooltips["recognized_cost_code"] = _tooltip(
                    "grid.tooltip.cost_code.user_confirmed"
                )
        else:
            cells["recognized_cost_code"] = _display_cost_code_identity(sr.cost_code or "")
            grow.raw_cells["recognized_cost_code"] = sr.cost_code or ""
            if (sr.cost_code or "").strip():
                grow.cell_backgrounds["recognized_cost_code"] = ui_colors.RECOGNITION_UNMATCHED
                grow.tooltips["recognized_cost_code"] = _tooltip(
                    "grid.tooltip.cost_code.unmatched"
                )
    else:
        cells["recognized_cost_code"] = _display_cost_code_identity(sr.cost_code or "")
        grow.raw_cells["recognized_cost_code"] = sr.cost_code or ""
    # 归属合同 (动态成本大改造 M5): 取数叶子匹配到的合同名; 多候选未定(歧义)→空+黄待人工指定。
    if sr.level in (0, 3):
        if sr.row_id in _g_contract_ambiguous():
            cells["attributed_contract"] = ""
            grow.cell_backgrounds["attributed_contract"] = ui_colors.RECOGNITION_UNMATCHED
            grow.tooltips["attributed_contract"] = _tooltip(
                "grid.tooltip.contract.ambiguous"
            )
        elif contract:
            cells["attributed_contract"] = str(contract.get("name") or "")
    # 是否计入动态(per-flow): 同一流程每行一致; 成本汇总/供应商求和据此过滤。
    cells["include_in_dynamic"] = _dynamic_display_flag(_record_in_dynamic(rec))
    cells["adjustment_log"] = adjustment_logs.get(
        sr.row_id, adjustment_logs.get(str(rec.record_id), "")
    )

    # 两层: 识别项目名称 / 识别供应商名称 — 取数叶子(无需拆分行0 / 拆分科目行3, 各自带识别)
    # 及遗留拆分项目行(2); 流程行(1)见下方 elif 合成, 不在此渲染自身识别。
    if sr.level in (0, 2, 3):
        rid = sr.recognized_project_id or ""
        live = _g_recognition_name().get(rid, "") if rid else ""
        _disp = live or (sr.recognized_project_name or "")
        # owner ①: 识别项目名称为空 → 统一显示「空项目名称」(仅叶子行; L1 汇总行见 else 分支)。
        _proj_empty = not _disp.strip()
        cells["recognized_project_name"] = (
            _disp if not _proj_empty else _ui_t("bucket.project.empty")
        )
        grow.raw_cells["recognized_project_bucket_id"] = (
            "" if not _proj_empty else EMPTY_PROJECT_LABEL
        )
        # 统一色规则(owner): 用户改过→紫; 为空→灰; 有误(无法对应/多义)→黄。
        _pstate = sr.recognized_project_state or ""
        if _pstate == "user":
            grow.cell_backgrounds["recognized_project_name"] = ui_colors.USER_MODIFIED
            grow.tooltips["recognized_project_name"] = _tooltip(
                "grid.tooltip.project.user_confirmed"
            )
        elif _proj_empty:
            grow.cell_backgrounds["recognized_project_name"] = ui_colors.RECOGNITION_EMPTY
            grow.tooltips["recognized_project_name"] = _tooltip(
                "grid.tooltip.project.empty"
            )
        elif _pstate in ("ambiguous", "unmatched"):
            grow.cell_backgrounds["recognized_project_name"] = ui_colors.RECOGNITION_UNMATCHED
            grow.tooltips["recognized_project_name"] = _tooltip(
                "grid.tooltip.project.unmatched"
            )
        # 识别供应商名称 per-flow(loader 存 Record.derived)。同一套色规则。
        _vd = getattr(rec, "derived", None) or {}
        _vname = str(_vd.get("recognized_vendor_name") or "").strip()
        _vstate = str(_vd.get("recognized_vendor_state") or "")
        _vid = str(_vd.get("recognized_vendor_id") or "").strip()
        if _vname:
            cells["recognized_vendor_name"] = _vname
        else:
            _payee = str(rec.get("payee") or "").strip()
            cells["recognized_vendor_name"] = _payee or _ui_t("bucket.vendor.empty")
        _vendor_empty = not _vname and not str(rec.get("payee") or "").strip()
        grow.raw_cells["recognized_vendor_bucket_id"] = (
            EMPTY_VENDOR_LABEL if _vendor_empty else ""
        )
        if _vstate == "user":
            grow.cell_backgrounds["recognized_vendor_name"] = ui_colors.USER_MODIFIED
            grow.tooltips["recognized_vendor_name"] = _tooltip(
                "grid.tooltip.vendor.user_confirmed"
            )
        elif _vendor_empty:
            grow.cell_backgrounds["recognized_vendor_name"] = ui_colors.RECOGNITION_EMPTY
            grow.tooltips["recognized_vendor_name"] = _tooltip(
                "grid.tooltip.vendor.empty"
            )
        elif not _vid:
            grow.cell_backgrounds["recognized_vendor_name"] = ui_colors.RECOGNITION_UNMATCHED
            grow.tooltips["recognized_vendor_name"] = _tooltip(
                "grid.tooltip.vendor.unmatched"
            )
    elif sr.level == 1:
        # C1: 一级行识别格显示其二级子行识别名的 | 合成(也是多选编辑器的预勾来源)。
        _l1text, _l1bg = _g_l1_recognized().get(sr.row_id, ("", ui_colors.RECOGNITION_EMPTY))
        cells["recognized_project_name"] = _l1text or _ui_t("bucket.project.empty")
        grow.raw_cells["recognized_project_bucket_id"] = (
            "" if _l1text else EMPTY_PROJECT_LABEL
        )
        if _l1bg:
            grow.cell_backgrounds["recognized_project_name"] = _l1bg
        cells["recognized_vendor_name"] = ""
    else:
        cells["recognized_project_name"] = ""
        cells["recognized_vendor_name"] = ""

    if not (rec.get("payee") or "").strip():
        grow.editable_override.add("payee")
    if (rec.record_id, "payee") in user_modified_cells:
        grow.cell_backgrounds["payee"] = ui_colors.USER_SUPPLEMENT
        grow.tooltips["payee"] = _tooltip("grid.tooltip.payee.user_supplied")

    # ③b 用户手动修改过的数据单元格 → 专属"已编辑"色（区别于补充绿/识别黄/复核红）。
    # 这些都是经 CellStateDAO 持久化的流程级编辑（payee 仍用补充绿；拆分行金额/科目走
    # 拆分引擎、由「拆分金额依据=人工拆分」体现）。复核红警告在后面设置，优先级更高。
    for _schema_key, _col in _USER_EDITED_SCHEMA_TO_COL.items():
        if (rec.record_id, _schema_key) in user_modified_cells:
            grow.cell_backgrounds[_col] = ui_colors.USER_EDITED
            grow.tooltips.setdefault(_col, _tooltip("grid.tooltip.cell.user_modified"))

    # Contract band ----------------------------------------------------------
    if contract:
        cells["contract_name"] = contract.get("name", "")
        cells["contract_total"] = _fmt_amount(contract.get("total_amount", 0.0))
        cells["contract_amount"] = _fmt_amount(contract.get("amount", 0.0))
        cells["contract_split_subject"] = contract.get(
            "split_subject", contract.get("cost_code", "")
        )
        cells["contract_split_amount"] = _fmt_amount(
            contract.get("split_amount", contract.get("amount", 0.0))
        )
        cells["contract_kind"] = contract.get("kind") or _ui_t("contract.kind.main")
        cells["contract_standalone"] = _dynamic_display_flag(
            bool(contract.get("standalone_change"))
        )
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
                cells["over_paid"] = _dynamic_display_flag(True)
                grow.cell_backgrounds["over_paid"] = ui_colors.OVERPAID_BG
                grow.cell_fg["over_paid"] = ui_colors.OVERPAID_FG
                grow.cell_bold.add("over_paid")
            else:
                cells["over_paid"] = _dynamic_display_flag(False)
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
            f"{_download_status_text(download)}"
        ).strip()
    else:
        cells["download_info"] = _DEFAULT_DOWNLOAD_TEXT

    # Inherit-shared-columns (二级/三级 inherit from 一级)
    if sr.level in (2, 3):
        grow.shared_columns.update(
            {
                "flow_detail",
                "payer",
                "payee",
                "flow_type",
                "request_no",
                "flow_status",
                "attachment",
                "download_info",
                # 项目 8.4 — 合约规划金额跨同合同的多行合并显示。
                "contract_planned",
            }
        )
        grow.merge_group = f"rec-{rec.record_id}"

    # Per-bullet warnings ----------------------------------------------------
    if "cost_code_count_mismatch" in (sr.warning_flags or []):
        grow.cell_backgrounds["sw_cost_code"] = COLOR_WARN
        grow.tooltips["sw_cost_code"] = _tooltip("grid.tooltip.split.cost_code_count_mismatch")
    if "unknown_cost_code" in (sr.warning_flags or []):
        grow.cell_backgrounds["sw_cost_code"] = ui_colors.RECOGNITION_UNMATCHED
        grow.tooltips["sw_cost_code"] = _tooltip("grid.tooltip.split.unknown_cost_code")
    if "split_amount_total_mismatch" in (sr.warning_flags or []):
        grow.cell_backgrounds["split_amount"] = COLOR_WARN
        grow.tooltips["split_amount"] = _tooltip("grid.tooltip.split.total_mismatch")
    if "amount_assumed_average" in (sr.warning_flags or []):
        grow.cell_backgrounds["split_amount"] = COLOR_WARN
        grow.tooltips["split_amount"] = _tooltip("grid.tooltip.split.average_assumed")
    if "amount_needs_user" in (sr.warning_flags or []):
        grow.cell_backgrounds["split_amount"] = COLOR_WARN
        grow.tooltips["split_amount"] = _tooltip("grid.tooltip.split.amount_required")
    if sr.level == 1:
        flow_amount = _to_float(rec.get("amount"))
        if abs(float(split_compare_total or 0.0) - flow_amount) > 0.01:
            grow.cell_backgrounds["split_amount"] = COLOR_WARN
            grow.tooltips["split_amount"] = _tooltip(
                "grid.tooltip.split.flow_total_mismatch",
                split_total=f"{split_compare_total:,.2f}",
                flow_amount=f"{flow_amount:,.2f}",
            )

    # bug D4(owner 2026-06-23): 用户手动改过「识别拆分金额」(split_basis=人工拆分) → 该格紫色
    # (全软件统一: 用户亲手改过的格=紫 USER_MODIFIED)。复核红(WARN)优先级更高(见 ui_colors),
    # 故仅在该格尚无 WARN 时上紫。识别项目名称/识别供应商名称/识别科目代码等列另由各自 state=="user" 上紫。
    if sr.split_basis == _BASIS_MANUAL and "split_amount" not in grow.cell_backgrounds:
        grow.cell_backgrounds["split_amount"] = ui_colors.USER_MODIFIED

    grow.raw_cells["url"] = rec.get("url")
    grow.raw_cells["attachment_count"] = rec.get("attachment_count")
    grow.raw_cells["split_amount"] = sr.split_amount
    # bug5(owner 2026-06-23): 携带本行项目身份, 供「归属合同」下拉只列**当前项目**台账合同。
    grow.raw_cells["recognized_project_id"] = sr.recognized_project_id or ""
    grow.raw_cells["project_name"] = sr.project_name or ""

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
        parts.append(_ui_t("flow_detail.reason").format(value=reason))
    if detail:
        parts.append(_ui_t("flow_detail.details").format(value=detail))
    if project:
        parts.append(_ui_t("flow_detail.project").format(value=project))
    return "\n".join(parts)


def _compose_attachment(rec: Record) -> str:
    """Phase 3.4 — display 有/N or 无 (URL hidden, double-click opens it).

    ``attachment_count`` and ``has_attachment`` are pulled from the workbook
    cache columns. Both can be missing for older sheets, so we treat any
    non-empty hint as "有".
    """
    return attachment_display(rec.get("has_attachment"), rec.get("attachment_count"))


def _fmt_amount(v, zero_blank: bool = True) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v or "")
    if not f:
        # #4(owner 2026-06-18): 明细行 0 留空白(默认, 防满屏 0.00 污染); 合计行传 zero_blank=False
        # 让有数据列的 0 合计显 0.00(尤其预算超支), 便于核对。
        return "" if zero_blank else "0.00"
    return f"{f:,.2f}"


def _to_float(v) -> float:
    # owner 预算 Excel 金额带 $(如 "$40,141.50") → 原版只去 ","、不去 "$" → 解析成 0 →
    # 科目视角预算列恒空(item8 提3次根因)。这里去 $/, + 会计负数括号, 与 project_budget_workbook
    # ._to_float 同口径。
    s = str(v if v is not None else "").strip().replace(",", "").replace("$", "")
    if not s:
        return 0.0
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        f = float(s)
    except (TypeError, ValueError):
        return 0.0
    return -f if neg else f


def _format_contract_scope_line(c: dict) -> str:
    """★Owner 2026-06-24 科目视角合同范围列统一 formatter: name + 合同金额 + 供应商 + 承包方式。

    供 _build_cost_code_view 两 branch(有流程/无流程合同)共用, 让无流程合同也显完整 metadata
    (此前 4a5816a B1 修复只补了 name, 漏 metadata, owner 报障)。``c`` 形状同
    contract_matching._contract_dict: {name, total_amount, vendor, contract_method, ...}。
    """
    _l1 = str(c.get("name") or _ui_t("contract.unnamed"))
    if _to_float(c.get("total_amount")):
        _l1 += "　　" + _ui_t("presenter.contract.amount").format(
            value=_fmt_amount(c.get("total_amount"))
        )
    _bits: List[str] = []
    if c.get("vendor"):
        _bits.append(_ui_t("presenter.contract.vendor").format(value=c.get("vendor")))
    if c.get("contract_method"):
        _bits.append(
            _ui_t("presenter.contract.method").format(value=c.get("contract_method"))
        )
    return _l1 + ("\n" + "　".join(_bits) if _bits else "")


def _format_amount_or_dash(v: float) -> str:
    """★Owner 2026-06-24 拍板: 已付为 0(合同未付款)→ 显「—」表「未发生」; 否则常规千分位 .2f。"""
    return _fmt_amount(v) if v else "—"


def _paid_for_contract(
    bucket: Sequence[Tuple[Record, SplitRow]],
    contracts_by_row: Dict[str, dict],
    contract_id: str,
) -> float:
    """★Owner 2026-06-24 拍板口径: 该合同的「已付」= 归属合同 = ``contract_id`` 的所有 split row 的
    split_amount 之和。``contracts_by_row`` 已是「最终生效值」(手动覆盖 + 自动识别去重后), 故包含
    覆盖行天然合规, 不另算自动识别原值。``bucket`` 是该 cost code 含 rollup 的流程行集合(presenter
    既有变量)。"""
    s = 0.0
    cid = str(contract_id or "")
    if not cid:
        return 0.0
    for _rec, _sr in bucket:
        _c = contracts_by_row.get(_sr.row_id)
        if _c and str(_c.get("contract_id") or "") == cid:
            s += _to_float(getattr(_sr, "split_amount", 0.0))
    return round(s, 2)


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
    """该码 + 其全部下级码（科目视角 小计行求和范围）。

    一级 ``aa-00-0000`` → 整个 ``aa-`` 段（全部下级二/三级 + 自身）;
    二级 ``aa-bb-0000`` → 整个 ``aa-bb-`` 段（自身 + 该段全部三级）;
    **三级 ``aa-bb-cccc`` → 只它自己**（叶子, 无下级）。

    owner 2026-06-12 bug① 修复: 旧版 ``level in (2,3)`` 让三级也返回整个 ``aa-bb-`` 段 →
    每个三级显示其二级整段合计（过算）。现三级只返回 ``[code]``, 一级=Σ二级、二级=Σ三级、
    三级=自己。"""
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
    return [code]  # 三级(叶子): 只它自己, 绝不卷入同段兄弟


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
    code_set = {
        str(c or "").casefold()
        for c in (codes if isinstance(codes, (list, tuple, set)) else [codes])
    }
    for subject in subjects:
        subject_cf = subject.casefold()
        for code_cf in code_set:
            if subject_cf == code_cf or subject_cf.startswith(f"{code_cf} "):
                return True
    return False


def _subject_matches_codes(subject: str, codes) -> bool:
    code_set = {
        str(c or "").casefold()
        for c in (codes if isinstance(codes, (list, tuple, set)) else [codes])
    }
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


def _grouping_code(sr) -> str:
    """动态成本大改造 M2: 汇总/分组用的 Cost Code = 识别裸码(join 键)。

    未识别(空)时兜底原始 ``cost_code``——保证 D3 未识别行不从科目视角消失，且 L1 汇总行
    (不带识别)沿用其合成原码、行为不变。"""
    return (getattr(sr, "recognized_cost_code", "") or "") or (getattr(sr, "cost_code", "") or "")


def _grouping_code_with_worker(rec, sr) -> str:
    """分组码: 「识别供应商名称是工人名单里的工人」时, **工人工种码优先于流程自己识别的码**
    (条11 后续·owner 2026-06-15: 部分流程源头选的 Cost Code 本身就错, 故付给工人的流程
    一律以工人码为准)。工人单工种→用其码(覆盖流程码); 多工种→歧义无法自动选, 退回流程识别码。
    非工人流程不受影响, 仍按流程识别码 → 原码。

    ★场景3/4e(owner 2026-06-27 裁决 A·手改优先): 用户在工人付款行上**手动**改了识别 Cost Code
    (state='user' 且非空)→ 以用户码为准, 短路在工人码之前返回。一处短路同时修好显示
    (presenter.py:1238 → _eff==_rcc → 走上紫分支)+ 科目归集 rollup(本函数也是 _group_flat_by_cost_code
    的归集口径)。工人自动码(2026-06-15)只在用户没手改时生效。owner 理由: 手改=深思熟虑的显式纠正,
    与「源头自动选错码」性质不同。flag COSTFLOW_HONOR_USER_RECOG_CODE=0 退回裁决 B(工人码恒覆盖)。"""
    if _HONOR_USER_RECOGNIZED_CODE and (getattr(sr, "recognized_cost_code_state", "") or "") == "user":
        _user_code = getattr(sr, "recognized_cost_code", "") or ""
        if _user_code:
            return _user_code
    recognized = getattr(sr, "recognized_cost_code", "") or ""
    if recognized:
        return recognized
    _worker_codes = _g_worker_codes()
    if _worker_codes and rec is not None:
        from costflow.services.worker_attribution import attribute_code

        wcodes = _worker_codes.get(_norm_name(_recognized_payee_name(rec)))
        if wcodes:
            code, _ambiguous = attribute_code("", wcodes)
            if code:
                return code  # 工人单工种码 → 覆盖流程码(owner: 工人码为准)
            # 多工种歧义 → 落到下面用流程识别码
    recognized = getattr(sr, "recognized_cost_code", "") or ""
    if recognized:
        return recognized
    return getattr(sr, "cost_code", "") or ""


def _group_flat_by_cost_code(
    flat: Sequence[Tuple[Record, SplitRow]],
    cost_codes: CostCodeIndex,
) -> Tuple[Dict[str, List[Tuple[Record, SplitRow]]], List[str]]:
    """Group split rows by dynamic Cost Code and return display order."""
    grouped: Dict[str, List[Tuple[Record, SplitRow]]] = defaultdict(list)
    for rec, sr in flat:
        code_tokens = split_multi_token(_grouping_code_with_worker(rec, sr)) or [
            _NO_COST_CODE_LABEL
        ]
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
        description = str(getattr(ent, "description", "") or "").strip()
        header.cells["sw_cost_code"] = (
            _ui_t("bucket.cost_code.uncategorized")
            if code == _NO_COST_CODE_LABEL
            else f"{code} {description}"
            if description
            else code
        )
        header.raw_cells["sw_cost_code"] = code
        header.cells["flow_detail"] = description
        if code != _NO_COST_CODE_LABEL and not description:
            header.cell_backgrounds["sw_cost_code"] = ui_colors.RECOGNITION_UNMATCHED
            header.tooltips["sw_cost_code"] = _tooltip("grid.tooltip.cost_code.unmatched")
        header.cells["flow_amount"] = _fmt_amount(_sum_unique_flow_amount(bucket))
        header.cells["split_amount"] = _fmt_amount(_sum_leaf_split_amount(bucket))
        header.cell_bold.update({"sw_cost_code", "flow_amount", "split_amount"})
        out.append(header)
        for rec, sr in bucket:
            out.append(
                _populate(
                    rec,
                    sr,
                    contracts_by_row.get(sr.row_id),
                    download_status.get(rec.record_id),
                    user_modified_cells,
                    adjustment_logs,
                )
            )
    return out


# 科目视角重做 Step C(清爽商务配色): L1/L2/L3 层级底色——冷灰渐隐(级别越高底色越实, 叶子近白),
# 替原 LEVEL_BG(偏蓝重)。仅 COST_CODE 用, 不动共享 LEVEL_BG(别视角零变化)。预算明细子节用中性浅灰。
# Step C 配色(owner 2026-06-13: 商务办公色系, 参考 Win11 Fluent / Apple / Google, 稳重且
# 一/二/三级一眼可分)。蓝灰单色阶, 明度分明: L1 中蓝(最重)→ L2 浅蓝 → L3 极浅近白。
# 叶子(L3)行最浅, 便于读其下大量数字; 流程行白底(由 _populate 决定)→ 与 L3 小计行又分得开。
_COST_CODE_LEVEL_BG = ui_colors.COST_CODE_LEVEL_BG  # 单一来源(付款视角上表共用, 保证两处颜色一致)
_COST_CODE_DETAIL_BG = "#F5F6F8"  # 旧预算明细子节底色; Step 2 起明细移右键弹窗, 已不再用


def _cost_code_outline_level(code: str, semantic_level: int) -> int:
    """科目视角左侧折叠层级。

    未分类不是标准三级科目；它是独立兜底组。折叠到一级/二级时小计行必须仍可见，
    否则 footer 仍含未分类金额但用户可见表格看不到对应汇总。
    """
    if code == _NO_COST_CODE_LABEL:
        return 1
    return semantic_level or 3


def _build_cost_code_view(
    flat: Sequence[Tuple[Record, SplitRow]],
    cost_codes: CostCodeIndex,
    budgets: Dict[Tuple[str, str], dict],
    contracts_by_row: Dict[str, dict],
    download_status: Dict[int, dict],
    user_modified_cells: Optional[Set[Tuple[int, str]]] = None,
    adjustment_logs: Optional[Dict[str, str]] = None,
    analysis_overrides: Optional[Dict[str, Dict[str, str]]] = None,
    project_budgets_by_code: Optional[Dict[str, list]] = None,
) -> List[GridRow]:
    # Group rows by their leaf cost code (taking the first token if multi-coded).
    grouped, iter_order = _group_flat_by_cost_code(flat, cost_codes)
    # 合计行去重(owner 2026-06-12): 各小计行(header)会按 L1/L2/L3 各出一行, 直接相加→翻倍。
    # 故在每个 header 存「该码 own(exact bucket)金额」于 raw_cells["__footer_own"], 由
    # build_footer_row 按 own 求和(Σ own = 权威总额, 不重复)。预算用 budget_leaf_codes 去重。
    _budget_values_by_code = {
        e.code: _budget_amount_for_code(
            e.code, e, project_budgets_by_code, budgets
        )
        for e in cost_codes.ordered
        if e.code
    }
    _own_budget_by_code = {
        code: value[0] for code, value in _budget_values_by_code.items()
    }
    _budget_declared_codes = {
        code for code, (_amount, present) in _budget_values_by_code.items() if present
    }
    _budget_leaves = cost_rollup.budget_leaf_codes(
        _own_budget_by_code,
        declared_codes=_budget_declared_codes,
    )
    _budget_authority_by_code = cost_rollup.hierarchy_rollup(
        {
            code: {"budget": _own_budget_by_code.get(code, 0.0), "present": 1.0}
            for code in _budget_leaves
        },
        target_codes=set(_budget_values_by_code) | set(iter_order),
    )
    # owner 2026-06-13 #2「校验复核统计」: 跨围栏识别后, 一级/二级小计按「Excel 段值 + 移入 − 移出」
    # 校正(Stucco 09→07 → 09 小计减、07 小计加), display-only。只应用到父级码(叶子码显示自己)。
    _cf_budget_adj = _crossfence_budget_adjustments(project_budgets_by_code)
    # 父级码集合: 合计去重时, 父级 own 的手改覆盖不进合计(覆盖是对 rolled 小计设的, 若当 own
    # 又与子码 own 相加会双计); 仅叶子码的覆盖才进 __footer_own(叶子 own=rolled, 一致)。
    _footer_parents = _parent_codes(cost_codes)
    # 财务权威口径：L1/L2/L3 都按各自完整范围显示待发生与动态成本；
    # 超支/结余只在 L1 显示。各层范围互相重叠，父级只能用卷起的预算/已发生
    # 自己计算，绝不能加总子级待发生或动态。主循环收集显示预算/已发生，
    # 再由 three_cols_by_level 一次回填，避免各视角重新分析。
    _overrides_by_row: dict[str, dict[str, str]] = analysis_overrides or {}
    _disp_inc_by_code: dict[str, float] = {}  # 每码显示的已发生(只来自流程与合同台账)
    _disp_bud_by_code: Dict[str, float] = {}  # 每码显示的预算(rolled/auto-roll, 与预算列字面一致)
    _un_override_by_code: Dict[str, object] = {}  # 待发生手改(键=码), 喂 three_cols_by_level
    _row_by_code: Dict[str, GridRow] = {}  # 码 → 小计行(header), 供后处理回填三列/动态
    _flow_rows_by_code: Dict[str, List[GridRow]] = {}  # 码 → 其流程明细行(合并块同步显示值)
    _own_inc_footer_by_code: Dict[
        str, float
    ] = {}  # 码 own 已发生(footer: 动态 = Σ own已发生 + Σ待发生)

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
        # 动态成本大改造 M6/需求3: Cost Code 列显示 "码␠描述"(合并); 裸码存 raw_cells 供分组/键用。
        if code == _NO_COST_CODE_LABEL:
            cc_combined, cc_matched = _ui_t("bucket.cost_code.uncategorized"), True
        else:
            cc_combined, cc_matched = _cost_code_display(code, cc_desc)
        # Group header row。科目视角重做 Step B: 给每个码的小计行打 cost_code_level(L1/L2/L3),
        # 主 Grid 的 OutlineHeader 据此画左侧 +/- 缩进树折叠(默认全展开)。
        _cc_semantic_level = classify_cost_code_level(code) or (ent.level if ent and ent.level else 0)
        _cc_outline_level = _cost_code_outline_level(code, _cc_semantic_level)
        header = GridRow(
            row_id=f"cc-{code}",
            record_id=-1,
            level=0,
            is_group=True,
            background=_COST_CODE_LEVEL_BG.get(_cc_outline_level, "#FFFFFF"),  # Step C: 清爽层级底色
            cost_code_level=_cc_outline_level,
        )
        header.cells["cc_code"] = cc_combined
        header.cells["cc_desc"] = cc_desc
        header.cells["cc_desc_zh"] = cc_desc_zh
        header.raw_cells["cc_code"] = code
        _mark_unmatched_cost_code(header, "cc_code", code, cc_matched)
        # Budget cells. 动态成本大改造 M6c-2/需求4: 预算优先取项目预算工作簿(按码多行→D8 求和),
        # 小计行金额/工程量求和、单行时透传明细; 无工作簿预算时回退旧 ``budgets`` 表(qty*price 兜底)。
        wb_rows = (project_budgets_by_code or {}).get(code) or []
        if wb_rows:
            # owner 2026-06-13 三态求和(见 _budget_contrib_rows): 清单明细科目行+其拆解都计 /
            # 纯小计行只计自己(不双计) / 码头占位计其拆解行。
            # Step 2(owner 2026-06-13): 严格「一行一码一预算」—— 小计行只显该码聚合后的一条预算,
            # 逐条明细移到右键弹窗(__budget_detail, 见 _v2_show_budget_detail_for_code)。Q1 聚合规则:
            #   预算金额 = Σ 计入行金额;
            #   工程量   = 各计入行单位一致(且都非空)才求和, 否则留空(不同单位相加无意义);
            #   单位     = 一致时的公共单位, 否则留空;
            #   单价     = 预算金额 ÷ 工程量合计 (派生, 仅工程量可加时), 绝不相加各行单价;
            #   清单项/说明/备注 = 单条透传, 多条留空(详情走右键弹窗)。
            # bug F2(owner 2026-06-23): 用 own-aware 计入行集(去重「父总计行 + 同码 rolled 子明细行」
            # 双计), 与 _own_budget_by_code/footer 同口径 → 父行显示值与子行/合计一致(Roof Truss 不再翻倍)。
            count_rows = _code_budget_contrib(wb_rows)
            from costflow.services.project_budget_projection import (
                code_budget_amount_with_presence,
            )

            amt_sum, amount_present = code_budget_amount_with_presence(wb_rows)
            single = count_rows[0] if len(count_rows) == 1 else None
            _units = [str(r.get("unit") or "").strip() for r in count_rows]
            _same_unit = bool(count_rows) and len({u.upper() for u in _units}) == 1 and all(_units)
            qty_sum = (
                round(sum(_to_float(r.get("quantity")) for r in count_rows), 4)
                if (single or _same_unit)
                else 0.0
            )
            if single:
                header.cells["bg_item"] = str(single.get("item") or "")
                header.cells["bg_desc"] = str(single.get("description") or "")
                header.cells["bg_unit"] = str(single.get("unit") or "")
                header.cells["bg_price"] = _fmt_amount(single.get("unit_price"))
                header.cells["bg_remark"] = str(single.get("remark") or "")
            else:
                # 多条计入(或零条): 清单项/说明/备注 留空(右键弹窗看明细), 小计行只给聚合数字。
                header.cells["bg_item"] = ""
                header.cells["bg_desc"] = ""
                header.cells["bg_unit"] = _units[0] if _same_unit else ""
                header.cells["bg_price"] = (
                    _fmt_amount(round(amt_sum / qty_sum, 4)) if qty_sum else ""
                )
                header.cells["bg_remark"] = ""
            header.cells["bg_qty"] = str(qty_sum) if qty_sum else ""
            header.cells["bg_amount"] = _fmt_amount(amt_sum) if amount_present else ""
            # Step 3: 该码全部预算明细行存到小计行(只读), 供右键弹窗查看, 不进表身。
            header.raw_cells["__budget_detail"] = list(wb_rows)
        elif ent:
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
        # owner 2026-06-13 #2: 父级(一级/二级)小计按跨围栏「移入−移出」校正(Stucco 09→07 后,
        # 09 小计减 43,008、07 小计加 43,008)。叶子码不校正(显示自己)。重算段头单价保持 量×价=金额
        # 一致(否则段头单价仍是旧 Excel 值、对不上校正后金额)。display-only, 不动存储预算。
        _delta = _cf_budget_adj.get(code, 0.0) if code in _footer_parents else 0.0
        if abs(_delta) > 1e-9:
            _new_amt = round(_to_float(header.cells.get("bg_amount")) + _delta, 2)
            header.cells["bg_amount"] = _fmt_amount(_new_amt) if _new_amt else ""
            _q = _to_float(header.cells.get("bg_qty"))
            header.cells["bg_price"] = _fmt_amount(round(_new_amt / _q, 4)) if _q else ""
            header.raw_cells["bg_amount_crossfence_adjusted"] = "1"
        # Aggregate row total = sum of descendant leaf split_amounts. Parent
        # split rows are excluded so L1/L2 rows do not double-count children.
        # R9: 小计行无流程信息 → 「流程Cost Code」列留空(不再误取本组码), 与流程视角一致。
        header.cells["sw_cost_code"] = ""
        total_bucket: List[Tuple[Record, SplitRow]] = []
        rollup_keys = _rollup_cost_code_keys(code, cost_codes)
        for rollup_key in rollup_keys:
            total_bucket.extend(grouped.get(rollup_key) or [])
        total_amt = _sum_leaf_split_amount(total_bucket)
        header.cells["flow_amount"] = _fmt_amount(_sum_unique_flow_amount(total_bucket))
        header.cells["split_amount"] = _fmt_amount(total_amt)
        incurred = cost_rollup.contract_incurred_amount(
            total_bucket, contracts_by_row, commitment_by_code=_scope_commitment(rollup_keys)
        )
        # 已发生是流程与合同台账的公式输出。旧覆盖值仅保留在存储/审计中，展示与汇总一律忽略。
        header.cells["subject_incurred_dynamic_cost"] = _fmt_amount(incurred)
        # Imported parent totals are advisory.  Whenever a more detailed
        # budget exists, every displayed parent is recomputed from the most
        # detailed declared rows.  This is also presence-aware, so an explicit
        # zero budget remains different from a missing budget.
        _budget_authority = _budget_authority_by_code.get(code, {})
        has_budget = bool(_budget_authority.get("present"))
        budget_amount = round(_to_float(_budget_authority.get("budget")), 2)
        header.cells["bg_amount"] = (
            _fmt_amount(budget_amount, zero_blank=False) if has_budget else ""
        )
        # 三列不在此逐码重算；收集层级预算/已发生后统一由
        # three_cols_by_level 回填。记录所有标准科目层级的待发生覆盖；空串表示恢复默认公式。
        _disp_inc_by_code[code] = round(incurred, 2)
        _disp_bud_by_code[code] = round(budget_amount, 2)
        _row_by_code[code] = header
        _ovr_un_cell = (
            (analysis_overrides or {}).get(header.row_id, {}).get("subject_unincurred_dynamic_cost")
        )
        # L1/L2/L3 待发生都允许人工输入；空串表示撤销覆盖并恢复默认公式。
        if cost_rollup.code_level(code) in {1, 2, 3} and _ovr_un_cell not in (None, ""):
            _un_override_by_code[code] = _ovr_un_cell
        header.cells["subject_unincurred_remark"] = (
            (analysis_overrides or {}).get(header.row_id, {}).get("subject_unincurred_remark", "")
        )
        # ★Owner 2026-06-24 双 bug 根治: 合同范围列(所有合同显完整 metadata, 无论有无流程) +
        # 合同金额列(显 X/Y = 合同金额/已付金额; 已付 = 该合同所属流程的识别拆分金额, 0 时显「—」)。
        # 退役旧 R6 单值 Σ承诺: header 现按合同分行 \n.join, 与合同范围列逐行严格对齐。footer
        # (__footer_own.subject_contract_amount) 仍单值 sum, 表底合计行不分 X/Y。
        # Task #45(owner 2026-06-13 合同块布局): 把该码 bucket 内流程按合同分组, 算每合同的
        # 承诺 + 已付; 无合同流程归「无合同付款」组(本批未涉, 仅做合同分行不动散付)。
        _rollup_set = set(rollup_keys)
        # J1(owner 2026-06-23): 合同信息按**合同台账拆分 cost code(合同行的 splits 码)**显示, 不随流程码
        # 重复 —— 一个合同只在它自己的拆分码下显示, 即便该码没有任何流程; 绝不因某流程归属它就在「流程
        # 所在的码」下重复出现。来源: 已归属流程带出的合同(取其**自身 splits 码** ∩ 本码 rollup) +
        # 无流程合同(B1: 签了合同即已发生, 从台账 _g_contract_dicts 按码补出完整 dict)。「归属合同」
        # attributed_contract 列另按各流程自身显示(M5), 与本「合同范围」列独立。合同范围/金额整块竖向
        # 合并成「该码一组合同」, 多 cell 用 \n 分行, 两列必须**逐行严格对齐**(单段循环写双列保证)。
        _ct_for_code: Dict[str, dict] = {}  # contract_id → 合同info(其拆分码落在本码含 rollup)
        for _c in contracts_by_row.values():
            _cid = str(_c.get("contract_id") or "")
            if not _cid or _cid in _ct_for_code:
                continue
            if {str(_sc).strip() for _sc, _ in (_c.get("splits") or [])} & _rollup_set:
                _ct_for_code[_cid] = _c
        _scope_lines: List[str] = []
        _amount_lines: List[str] = []
        _have_names: Set[str] = set()  # 同一段循环里两列共用去重集, 保证逐行对齐。
        # owner 2026-06-26 (Bug1): **一级行**(_cc_semantic_level==1)把下属各合同的合同额/已付**求和成一行**,
        # 不再逐合同分行列出(截图: 一级行原显两行 4,780/— 与 14,350/—, 应合成 19,130/19,130)。
        # 二级/三级仍逐合同显示。翻成 `code in _footer_parents` 即可扩到二级(owner 现仅要一级)。
        _aggregate_contract_row = _cc_semantic_level == 1
        _sum_x = 0.0  # Σ 下属合同合同额(去重后)
        _sum_y = 0.0  # Σ 下属合同已付
        _n_ct = 0  # 去重后合同份数
        # Branch A: 有流程合同 — 完整 metadata + 已付按 _paid_for_contract 反查**含 rollup 的** total_bucket
        # 的拆分金额(原传 bucket=本码直接流程, 父级无直接流程致已付恒 0 显「—」, 现按下级汇总)。
        for _c in _ct_for_code.values():
            _nm = str(_c.get("name") or "")
            _scope_lines.append(_format_contract_scope_line(_c))
            _x = _contract_split_amount_for_codes(_c, _rollup_set)
            _y = _paid_for_contract(total_bucket, contracts_by_row, _c.get("contract_id") or "")
            _amount_lines.append(f"{_fmt_amount(_x)} / {_format_amount_or_dash(_y)}")
            _have_names.add(_nm)
            _sum_x += _x
            _sum_y += _y
            _n_ct += 1
        # Branch B: 无流程合同 — 优先 _g_contract_dicts(完整 metadata, 含 vendor/method/total_amount);
        # 回退 _g_contract_names(只有 name, 上下文未上行 dicts 时的兼容路径——保留旧 B1 显示能力, 但
        # 缺失字段 formatter 自动跳过, 金额行显 "— / —" 表示金额未知)。已付一定为 0 → "—"。
        for _k in rollup_keys:
            _dicts = list(_g_contract_dicts().get(_k, []) or [])
            _dict_names = {str(d.get("name") or "") for d in _dicts}
            # 回退: names_by_code 里有但 dicts 没有 → 合成最小 dict 让 formatter 至少能显 name。
            for _nm in _g_contract_names().get(_k, []) or []:
                if _nm and _nm not in _dict_names:
                    _dicts.append({"name": _nm})
                    _dict_names.add(_nm)
            for _c in _dicts:
                _nm = str(_c.get("name") or "")
                if not _nm or _nm in _have_names:
                    continue
                _scope_lines.append(_format_contract_scope_line(_c))
                _x = _contract_split_amount_for_codes(_c, _rollup_set)
                # total_amount 缺/为 0 → "— / —"(金额未知, 区别于"已签 0 元已付 0"的非常态)。
                _amount_lines.append(f"{_fmt_amount(_x)} / —" if _x else "— / —")
                _have_names.add(_nm)
                _sum_x += _x  # 无流程合同已付恒 0, 只累计合同额(缺/0 计 0)
                _n_ct += 1
        if _aggregate_contract_row and _scope_lines:
            # 一级行: 两列各合并成一行(Σ合同额 / Σ已付), 保持逐行严格对齐(各 1 行)。
            header.cells["subject_contract_names"] = _ui_t(
                "presenter.contract_count"
            ).format(count=_n_ct)
            header.cells["subject_contract_amount"] = (
                f"{_fmt_amount(_sum_x)} / {_format_amount_or_dash(_sum_y)}"
            )
        else:
            header.cells["subject_contract_names"] = "\n".join(_scope_lines)
            header.cells["subject_contract_amount"] = "\n".join(_amount_lines)
        _n_flows = len(bucket)
        if _n_flows:
            header.cells["flow_detail"] = _ui_t("presenter.flow_count").format(
                count=_n_flows
            )
        header.cell_bold.add("split_amount")
        # 科目嵌套合并块(Task #45 / owner 2026-06-13 定案): 小计行(header) + 按合同分组的流程行 同属
        # merge_group=cc-{code}。左侧「一行一码」列—— Cost Code/中文 + 动态/已发生/待发生/待发生备注
        # (预算各列见下方 span)—— 经 shared_columns 跨整块竖向合并、垂直居中(每码一组值)。
        # 合同金额/合同范围 在流程行按合同(span_overrides)各自合并显「拆分合同额/已付」「合同名」。
        merge_group = f"cc-{code}"
        block_shared = {
            "cc_code",
            "cc_desc",
            "cc_desc_zh",
            "subject_dynamic_cost",
            "subject_incurred_dynamic_cost",
            "subject_unincurred_remark",
            # J1: 合同范围/合同金额 = 该码一组合同(按合同自身拆分码), 整块竖向合并, 不再按流程分段。
            "subject_contract_names",
            "subject_contract_amount",
        }
        header.merge_group = merge_group
        header.shared_columns.update(block_shared)
        # 合计行去重(owner 2026-06-12 + 2026-06-24): footer 按 __footer_own 求和 = Σ 所有码自身 own。
        # 不再加 L1/L2/L3 rolled 值(否则双计/三计)。owner 2026-06-24 大改造铁律: 合计 = Σ 全叶子, 父级
        # own (流程直接挂父级码的) 也算自己一份, 加完即整范围权威总额。预算用 budget_leaf_codes 去重。
        _own_incurred = cost_rollup.contract_incurred_amount(
            bucket, contracts_by_row, commitment_by_code=_scope_commitment([code])
        )
        _ded_budget = budget_amount if (has_budget and code in _budget_leaves) else 0.0
        _own_inc_footer_by_code[code] = round(_own_incurred, 2)
        # 三列 + 动态在主循环后由 three_cols_by_level 按 L1/L2/L3 各自完整范围回填；
        # footer 只取独立 L1 一次，不能把重叠父子范围相加。此处先占位 0/已发生。
        header.raw_cells["__footer_own"] = {
            "subject_incurred_dynamic_cost": round(_own_incurred, 2),
            "subject_unincurred_dynamic_cost": 0.0,
            "subject_dynamic_cost": round(_own_incurred, 2),
            "subject_budget_overrun": 0.0,
            "subject_budget_surplus": 0.0,
            "subject_contract_amount": round(_g_contract_amount().get(code, 0.0), 2),
            "bg_amount": round(_ded_budget, 2),
        }
        out.append(header)
        # 预算各列经 span_overrides 与整块竖向合并成「该码一个预算值」垂直居中显示(owner 2026-06-13:
        # 与 Cost Code/动态成本 同口径居中, 一行一码)。逐条预算明细不入表身, 改右键弹窗。
        _bg_keys = ("bg_item", "bg_desc", "bg_qty", "bg_unit", "bg_price", "bg_amount", "bg_remark")
        _bg_span = f"bgcc-{code}"
        for _k in _bg_keys:
            header.span_overrides[_k] = _bg_span
        # 流程明细行: 按合同分组(同合同连续)→ 合同名/合同金额列按合同合并(span_overrides), 无合同行排最后。
        for rec, sr in sorted(
            bucket,
            key=lambda item: (
                not contracts_by_row.get(item[1].row_id),
                str((contracts_by_row.get(item[1].row_id) or {}).get("contract_id") or ""),
            ),
        ):
            grow = _populate(
                rec,
                sr,
                contracts_by_row.get(sr.row_id),
                download_status.get(rec.record_id),
                user_modified_cells,
                adjustment_logs,
            )
            grow.cells["cc_code"] = cc_combined
            grow.cells["cc_desc"] = cc_desc
            grow.cells["cc_desc_zh"] = cc_desc_zh
            grow.raw_cells["cc_code"] = code
            _mark_unmatched_cost_code(grow, "cc_code", code, cc_matched)
            # 动态/已发生/待发生/待发生备注 整块竖向合并居中(owner 2026-06-13): 复制小计行值后并入
            # block_shared(合并取小计行 own 值, 复制保证非合并态也一致)。预算各列同走 _bg_span。
            for dyn_key in (
                "subject_dynamic_cost",
                "subject_incurred_dynamic_cost",
                "subject_unincurred_remark",
            ):
                grow.cells[dyn_key] = header.cells.get(dyn_key, "")
            # 待发生/超支/结余是科目汇总事实，不复制到流程或拆分明细行。
            # 明细行仍保留已发生等原子金额，避免把上级预测值误认为单条流程值。
            for summary_key in (
                "subject_unincurred_dynamic_cost",
                "subject_budget_overrun",
                "subject_budget_surplus",
            ):
                grow.cells[summary_key] = ""
            grow.shared_columns.update(block_shared)
            for _k in _bg_keys:
                grow.span_overrides[_k] = _bg_span
            # J1: 合同范围/合同金额 已并入 block_shared(整块取小计行=该码一组合同), 流程行复制小计行值,
            # 不再按流程的归属合同分段(那会让合同在流程码下重复)。归属合同列(attributed_contract)仍各行自显。
            grow.cells["subject_contract_names"] = header.cells.get("subject_contract_names", "")
            grow.cells["subject_contract_amount"] = header.cells.get("subject_contract_amount", "")
            grow.merge_group = merge_group  # 并入科目块(科目桶内通常一记录一叶, 不损失记录内合并)
            grow.cost_code_level = 4  # 流程行比叶子(≤3)更深 → 折叠该码时一并收起
            _flow_rows_by_code.setdefault(code, []).append(grow)  # 后处理回填三列/动态(合并块同步)
            out.append(grow)
        # Step 2(owner 2026-06-13): 严格一行一码 —— 去掉内联「预算明细」子节(原多条预算逐行展开)。
        # 该码全部预算明细已存到小计行 raw_cells["__budget_detail"], 改由右键弹窗只读查看
        # (_v2_show_budget_detail_for_code → BudgetDetailDialog), 不再污染表身。

    # ── 层级财务列：各级按本级完整范围计算；超支/结余只在一级显示 ──
    # 主循环已收齐每行**显示**的预算(_disp_bud)/已发生(_disp_inc)。这里统一算三列+动态并回填小计行与其
    # 流程行。L1/L2/L3 待发生均可编辑，但 footer 只取互不重叠的 L1 一次；
    # 超支和结余也只取 L1，因而不同一级科目可以分别贡献超支与结余，互不抵销。
    _budget_presence_cc = cost_rollup.hierarchy_rollup(
        {
            code: {"present": 1.0 if code in _budget_leaves else 0.0}
            for code in set(iter_order) | set(_budget_leaves)
        },
        target_codes=iter_order,
    )
    _three_cc = cost_rollup.three_cols_by_level(
        _disp_inc_by_code,
        _disp_bud_by_code,
        budget_presence_by_code={
            code: bool(values.get("present"))
            for code, values in _budget_presence_cc.items()
        },
        unincurred_override_by_code=_un_override_by_code,
        target_codes=iter_order,
    )
    for _cc, _hdr in _row_by_code.items():
        _un_v, _ov_v, _su_v, _dyn_v = _three_cc.get(
            _cc, (None, None, None, _disp_inc_by_code.get(_cc, 0.0))
        )
        _lvl_cc = cost_rollup.code_level(_cc)
        # Preserve the explicit lock separately from the displayed formula.
        # The edit controller uses this to repaint the entire ancestor chain
        # immediately, without a database read or confusing a formula value
        # with a manual lock.
        _hdr.raw_cells["pending_override_value"] = _un_override_by_code.get(_cc)
        _cells_three = {
            "subject_unincurred_dynamic_cost": _fmt_amount(_un_v) if _un_v is not None else "",
            "subject_dynamic_cost": _fmt_amount(_dyn_v),
            "subject_budget_overrun": _fmt_amount(_ov_v) if _ov_v is not None else "",
            "subject_budget_surplus": _fmt_amount(_su_v) if _su_v is not None else "",
        }
        _hdr.cells.update(_cells_three)
        for _fr in _flow_rows_by_code.get(_cc, []):
            _fr.cells["subject_dynamic_cost"] = _cells_three["subject_dynamic_cost"]
            _fr.cells["subject_unincurred_dynamic_cost"] = ""
            _fr.cells["subject_budget_overrun"] = ""
            _fr.cells["subject_budget_surplus"] = ""
        # Formula outputs are immutable.  Pending is the sole numeric forecast
        # input and is editable on every standard subject header; copied/merged
        # detail cells never become independent write targets.
        _hdr.readonly_override.add("subject_incurred_dynamic_cost")
        if _lvl_cc in {1, 2, 3}:
            _hdr.editable_override.add("subject_unincurred_dynamic_cost")
        else:
            _hdr.readonly_override.add("subject_unincurred_dynamic_cost")
        for _fr in _flow_rows_by_code.get(_cc, []):
            _fr.readonly_override.update(
                {
                    "subject_incurred_dynamic_cost",
                    "subject_unincurred_dynamic_cost",
                    "subject_budget_overrun",
                    "subject_budget_surplus",
                }
            )
        # The L1 tuple is the single footer owner for pending, overrun and
        # surplus.  Summing any descendant again would double-count the same
        # financial fact and make downstream views diverge from Cost Code.
        _foot_un = _foot_ov = _foot_su = 0.0
        if _lvl_cc == 1:
            _foot_un = float(_un_v or 0.0)
            _foot_ov = float(_ov_v or 0.0)
            _foot_su = float(_su_v or 0.0)
        _fo = _hdr.raw_cells.get("__footer_own")
        if isinstance(_fo, dict):
            _fo["subject_unincurred_dynamic_cost"] = round(_foot_un, 2)
            _fo["subject_budget_overrun"] = round(_foot_ov, 2)
            _fo["subject_budget_surplus"] = round(_foot_su, 2)
            _fo["subject_dynamic_cost"] = round(_own_inc_footer_by_code.get(_cc, 0.0) + _foot_un, 2)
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


def _project_area_from_overrides(
    project_id: str, project_name: str, analysis_overrides: Dict[str, Dict[str, str]]
) -> float:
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
    analysis_overrides: dict[str, dict[str, str]] | None = None,
    project_resolver=None,
    token_overrides: Optional[Dict[str, str]] = None,
    split_engine=None,
    cost_codes: CostCodeIndex | None = None,
    project_budgets_by_code: dict[str, list] | None = None,
) -> List[GridRow]:
    """Build cost-summary rows.

    ``token_overrides`` 把 sw_project_addr 拆分后的 token (casefold) 重路由到
    指定 project_key (bucket id); 值为空字符串表示"从所有 bucket 中排除该
    token"。
    """
    analysis_overrides = analysis_overrides or {}
    token_overrides = {
        str(k or "").strip().casefold(): str(v or "") for k, v in (token_overrides or {}).items()
    }
    buckets: Dict[str, dict] = {}
    index = getattr(project_resolver, "index", None)
    # item 1C-2/Step B: project_id → CURRENT master name, so a bucket's label
    # follows a master rename and rows stay grouped by the frozen id.
    name_by_id = (
        {
            str(p.project_id): str(p.name)
            for p in getattr(index, "all", [])
            if getattr(p, "project_id", "")
        }
        if index is not None
        else {}
    )
    if index is not None:
        for project in index.parent_projects():
            buckets.setdefault(
                project.project_id,
                {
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
                    "flat": [],
                },
            )
    for rec, sr in _leaf_items(flat):
        if not _record_in_dynamic(rec):
            continue  # owner 2026-06-07: 成本汇总只统计「是否计入动态=是」的取数叶子。
        # 两层(owner 2026-06-07): 取数叶子(拆分科目行L3 / 无需拆分行L0)自带项目识别(遗留三层
        # 则爬到父拆分项目行)。按「识别项目名称」**字面值**归桶 —— 有 id 用主数据现名(改名跟随);
        # 否则用字面识别名各自成一桶(无合成桶/无映射, 非标准名如 8172 各成一行, 与项目筛选同源)。
        prow = cost_rollup.project_recognition_row(sr, split_engine)
        rid = (prow.recognized_project_id or "").strip()
        if rid:
            project_id = rid
            project_name = name_by_id.get(rid) or (
                prow.recognized_project_name or prow.project_name or ""
            )
            bucket_key = rid
            match_state = (prow.recognized_project_state or "").strip() or "confirmed"
        else:
            disp = (
                prow.recognized_project_name or prow.project_name or ""
            ).strip() or EMPTY_PROJECT_LABEL
            project_id = ""
            project_name = disp
            bucket_key = f"raw:{disp.casefold()}"
            match_state = (prow.recognized_project_state or "").strip() or "unmatched"
        bucket = buckets.setdefault(
            bucket_key,
            {
                "project_id": project_id,
                "project_key": bucket_key,
                "project_name": project_name,
                "record_ids": set(),
                "states": set(),
                "incurred": 0.0,
                "paid": 0.0,
                "contract_total": 0.0,
                "seen_contracts": set(),
                "flat": [],
            },
        )
        bucket.setdefault("record_ids", set()).add(rec.record_id)
        bucket.setdefault("flat", []).append((rec, sr))
        bucket["states"].add(match_state)
        contract = contracts_by_row.get(sr.row_id)
        if contract:
            cid = str(contract.get("contract_id") or "")
            contract_seen_key = f"{cid}:{bucket_key}"
            if cid and contract_seen_key not in bucket["seen_contracts"]:
                bucket["seen_contracts"].add(contract_seen_key)
                amount = _to_float(contract.get("amount"))
                paid = _to_float(contract.get("paid"))
                bucket["contract_total"] += amount
                bucket["incurred"] += amount
                bucket["paid"] += paid
        else:
            amount = _to_float(sr.split_amount)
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
    populated_bucket_count = sum(
        1 for bucket in buckets.values() if bucket.get("record_ids")
    )
    for key, bucket in sorted(buckets.items(), key=_summary_sort_key):
        project_id = bucket["project_id"]
        project_name = bucket["project_name"]
        # #7: 隐藏没发生过流程的空标准项目(无任何叶子行映射进来) (owner 2026-06-06)。
        if not bucket.get("record_ids"):
            continue
        budget_key = project_id or bucket["project_key"]
        budget = _budget_total_for_project(budget_key, budgets)
        incurred = round(bucket["incurred"], 2)
        override = analysis_overrides.get(f"summary-{bucket['project_key']}") or {}
        # The legacy fallback consumes the same per-subject facts as Cost Code.
        # It must not re-run a project-total max() which can net one L1 overrun
        # against another L1 surplus and ignore manual L1/L2/L3 pending locks.
        subject_facts: dict[str, dict] = {}
        if cost_codes is not None:
            scoped_workbook: dict[str, list] = {}
            for code, rows_for_code in (project_budgets_by_code or {}).items():
                selected = [
                    row
                    for row in (rows_for_code or [])
                    if project_id
                    and (
                        not str((row or {}).get("project_id") or "")
                        or str((row or {}).get("project_id") or "") == project_id
                    )
                ]
                if selected:
                    scoped_workbook[str(code)] = selected
            scoped_legacy = {
                ("*", str(code)): value
                for (project_key, code), value in budgets.items()
                if str(project_key) in {"*", str(budget_key)}
            }
            subject_facts = subject_amounts_by_code(
                bucket.get("flat") or [],
                cost_codes,
                contracts_by_row,
                scoped_workbook,
                scoped_legacy,
                analysis_overrides if populated_bucket_count == 1 else {},
            )
        l1_facts = [
            fact
            for code, fact in subject_facts.items()
            if cost_rollup.code_level(code) == 1
        ]
        uncategorized_facts = [
            fact
            for code, fact in subject_facts.items()
            if cost_rollup.code_level(code) == 0 and fact.get("has_budget")
        ]
        has_subject_budget = any(
            bool(fact.get("has_budget_display")) for fact in l1_facts
        )
        has_subject_lock = populated_bucket_count == 1 and any(
            key.startswith("cc-")
            and (value or {}).get("subject_unincurred_dynamic_cost") not in (None, "")
            for key, value in analysis_overrides.items()
        )
        if l1_facts and (has_subject_budget or has_subject_lock):
            if has_subject_budget:
                budget = round(
                    sum(_to_float(fact.get("budget_display")) for fact in l1_facts)
                    + sum(
                        _to_float(fact.get("budget"))
                        for fact in uncategorized_facts
                    ),
                    2,
                )
            unincurred = round(
                sum(_to_float(fact.get("unincurred_display")) for fact in l1_facts),
                2,
            )
            dynamic = round(incurred + unincurred, 2)
            if has_subject_budget:
                over_budget = round(
                    sum(
                        _to_float(fact.get("overrun_display"))
                        for fact in l1_facts
                    ),
                    2,
                )
                budget_surplus = round(
                    sum(
                        _to_float(fact.get("surplus_display"))
                        for fact in l1_facts
                    ),
                    2,
                )
            else:
                over_budget = round(max(dynamic - budget, 0.0), 2)
                budget_surplus = round(max(budget - dynamic, 0.0), 2)
        else:
            dyn = cost_rollup.dynamic_cost(incurred, budget, None)
            unincurred = dyn.unincurred
            dynamic = dyn.dynamic
            over_budget = max(dynamic - budget, 0.0)
            budget_surplus = max(budget - dynamic, 0.0)
        area = _project_area_from_overrides(
            project_id or bucket["project_key"], project_name, analysis_overrides
        )
        paid = round(bucket["paid"], 2)
        remain = max(0.0, dynamic - paid)
        states = set(bucket["states"])
        if not states:
            status = "project_master"
            bg = ui_colors.LEVEL_L0
        elif "ambiguous" in states or "unmatched" in states:
            status = "unconfirmed"
            bg = ui_colors.UNCONFIRMED_BG
        elif "suggested" in states:
            status = "suggested"
            bg = ui_colors.SUGGESTION
        else:
            status = "confirmed"
            bg = ui_colors.LEVEL_L0
        row = GridRow(
            row_id=f"summary-{bucket['project_key']}",
            record_id=-1,
            level=0,
            is_group=False,
            background=bg,
        )
        row.cells["summary_project_id"] = project_id
        row.cells["summary_project_name"] = (
            _ui_t("bucket.project.empty")
            if project_name == EMPTY_PROJECT_LABEL
            else project_name
        )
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
        row.cells["summary_budget_surplus"] = (
            _fmt_amount(budget_surplus) if budget_surplus > 0 else ""
        )
        row.cells["summary_paid_amount"] = _fmt_amount(paid)
        row.cells["summary_paid_dynamic_ratio"] = (
            f"{(paid / dynamic) * 100:.2f}%" if dynamic else ""
        )
        row.cells["summary_remaining_payment"] = _fmt_amount(remain)
        # Backward-compatible aliases kept for filters/drilldowns that may still
        # read older keys while the UI displays the redesign field names.
        row.cells["summary_budget"] = row.cells["summary_budget_amount"]
        row.cells["summary_unincurred_cost"] = row.cells["summary_pending_cost"]
        row.cells["summary_area_unit_cost"] = row.cells["summary_dynamic_unit_metric"]
        row.cells["summary_paid"] = row.cells["summary_paid_amount"]
        row.cells["summary_remain"] = row.cells["summary_remaining_payment"]
        row.cells["summary_payment_ratio"] = row.cells["summary_paid_dynamic_ratio"]
        row.cells["summary_over_budget"] = row.cells["summary_budget_overrun"]
        row.raw_cells.update(
            {
                "project_id": project_id,
                "project_key": bucket["project_key"],
                "project_name": project_name,
                "match_state": status,
                "filter_names": [project_name],
                "record_ids": sorted(bucket.get("record_ids") or []),
            }
        )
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
    vendor_scope_by_id: Optional[Dict[str, str]] = None,
) -> List[GridRow]:
    """供应商视角 = 可编辑的标准供应商主数据表 + 每个收款单位的流程汇总(owner 2026-06-07)。

    每个收款单位只出 1 行(无明细行), 仅 4 列(Vendor ID / 收款单位 / 流程金额 / 流程拆分金额)。
    分组按**冻结的识别结果**(``rec.derived`` 的 recognized_vendor_*), 不再 live 重解析 payee。
    行分三类:
      ① 正常识别: 流程 recognized_vendor_id 命中标准供应商 → 归该标准供应商行。
         全部标准供应商都出行(没有流程的金额=0/0), 编号/名称可编辑(主数据)。
      ② 空收款单位: 流程 payee 为空 → 「(空收款单位)」一行, 只读。
      ③ 无法对应: payee 有值但未命中标准库 → 按原始 payee 字面值各成一行, 只读, 不写主数据。
    流程金额 = 同一收款单位下**去重流程**金额(按 record_id); 流程拆分金额 = 取数叶子拆分额之和。
    """
    EMPTY_KEY = "__empty__"
    clusters: Dict[str, dict] = {}
    order: List[str] = []

    def _cluster(
        key,
        *,
        vendor_id="",
        vendor_number="",
        name="",
        is_master=False,
        is_unmatched=False,
    ):
        c = clusters.get(key)
        if c is None:
            c = {
                "vendor_id": vendor_id,
                "vendor_number": vendor_number,
                "name": name,
                "bucket": [],
                "is_master": is_master,
                "is_unmatched": is_unmatched,
            }
            clusters[key] = c
            order.append(key)
        return c

    # 1) 标准供应商库做种子(含 0 流程的供应商也要出行)。
    vendor_index = getattr(vendor_resolver, "index", None)
    master_key_by_vid: Dict[str, str] = {}
    if vendor_index is not None:
        for vendor in vendor_index.all:
            vid = str(getattr(vendor, "vendor_id", "") or "").strip()
            vendor_number = str(getattr(vendor, "vendor_number", "") or "").strip()
            name = str(getattr(vendor, "name", "") or "")
            key = f"master:{vid}" if vid else f"mastername:{name.casefold()}"
            _cluster(key, vendor_id=vid, vendor_number=vendor_number, name=name, is_master=True)
            if vid:
                master_key_by_vid[vid] = key

    # 2) 把每条流程(按冻结识别)落到对应行。仅统计「是否计入动态=是」的取数叶子(owner 2026-06-07)。
    for rec, sr in flat:
        if not _record_in_dynamic(rec):
            continue
        vd = getattr(rec, "derived", None) or {}
        vid = str(vd.get("recognized_vendor_id") or "").strip()
        payee = str(rec.get("payee") or "").strip()
        if vid and vid in master_key_by_vid:
            target = clusters[master_key_by_vid[vid]]  # ① 正常识别
        elif not payee:
            target = _cluster(
                EMPTY_KEY,
                name=_ui_t("bucket.vendor.empty"),
                is_unmatched=True,
            )  # ② 空
        else:
            target = _cluster(
                f"na:{payee}", name=payee, is_unmatched=True
            )  # ③ 无法对应(原始 payee)
        target["bucket"].append((rec, sr))

    # 3) 每行汇总 → 一个 GridRow(无明细行)。
    def _sort_key(key: str):
        c = clusters[key]
        return (
            c["is_unmatched"],  # 标准供应商在前
            key == EMPTY_KEY,  # 空收款单位最后
            str(c["name"] or "").casefold(),
            str(c["vendor_number"] or ""),
        )

    out: List[GridRow] = []
    for key in sorted(order, key=_sort_key):
        c = clusters[key]
        bucket = c["bucket"]
        if c["is_master"]:
            row_id = f"supplier-{c['vendor_id']}" if c["vendor_id"] else f"supplier-mn-{c['name']}"
        elif key == EMPTY_KEY:
            row_id = "supplier-empty"
        else:
            row_id = f"supplier-na-{c['name']}"
        row = GridRow(
            row_id=row_id,
            record_id=-1,
            level=0,
            is_group=True,
            background="#E8F0FE" if c["is_master"] else "#FFFFFF",
        )
        row.cells["vendor_id"] = c["vendor_number"]
        row.cells["supplier_name"] = c["name"]
        # R3: 承包范围(供应商主数据); 流程金额列已删, 仅留流程拆分金额。
        row.cells["vendor_scope_of_work"] = (
            str((vendor_scope_by_id or {}).get(c["vendor_id"], "")) if c["vendor_id"] else ""
        )
        row.cells["split_amount"] = _fmt_amount(_sum_leaf_split_amount(bucket))
        row.cell_bold.update({"vendor_id", "supplier_name", "split_amount"})
        row.raw_cells.update(
            {
                "vendor_id": c["vendor_id"],
                "vendor_number": c["vendor_number"],
                "supplier_name": c["name"],
                "is_master": c["is_master"],
                "is_unmatched": c["is_unmatched"],
            }
        )
        if c["is_master"]:
            # 标准供应商行: 编号/名称/承包范围可编辑(主数据)。
            row.editable_override.update({"vendor_id", "supplier_name", "vendor_scope_of_work"})
        elif key == EMPTY_KEY:
            row.cell_backgrounds["supplier_name"] = ui_colors.RECOGNITION_EMPTY
            row.tooltips["supplier_name"] = _tooltip("grid.tooltip.vendor.empty")
        else:
            row.cell_backgrounds["supplier_name"] = ui_colors.RECOGNITION_UNMATCHED
            row.tooltips["supplier_name"] = _tooltip(
                "grid.tooltip.vendor.unmatched_showing_source"
            )
        out.append(row)
    # 条8: 末尾空白「新增标准供应商」行(vendor_id="")——在此行直接输入 Vendor ID 即新建, 去掉弹窗。
    blank = GridRow(row_id="supplier-", record_id=-1, level=0, is_group=True, background="#E8F0FE")
    blank.cells.update(
        {"vendor_id": "", "supplier_name": "", "vendor_scope_of_work": "", "split_amount": ""}
    )
    blank.editable_override.update({"vendor_id", "supplier_name", "vendor_scope_of_work"})
    blank.raw_cells.update(
        {
            "vendor_id": "",
            "vendor_number": "",
            "supplier_name": "",
            "is_master": True,
            "is_unmatched": False,
            "is_blank_add": True,
        }
    )
    blank.tooltips["vendor_id"] = _tooltip("grid.tooltip.vendor.create")
    out.append(blank)
    return out


def _recognized_payee_name(rec: Record) -> str:
    """一条流程的「识别供应商名称」: 冻结识别名(rec.derived) → 回退原始 payee。"""
    vd = getattr(rec, "derived", None) or {}
    name = str(vd.get("recognized_vendor_name") or "").strip()
    if name:
        return name
    return str(rec.get("payee") or "").strip()


def _norm_name(value) -> str:
    return str(value or "").strip().casefold()


def _build_worker_roster_view(
    flat: Sequence[Tuple[Record, SplitRow]], worker_rows: Sequence[dict]
) -> List[GridRow]:
    """工人名单视角（动态成本大改造 II, R2）。

    ``worker_rows`` = WorkerRosterDAO 行 dict(id/worker_name/labor_trade/scope_cost_code), 并由
    控制器附 ``recognized_name``(识别工人名称, 归一到标准供应商; 条11-3)。一名工人(按姓名)多工种
    → 多行 Cost Code; 「工人姓名/识别工人名称/已申请支付金额」跨其多行竖向合并。
    **已申请支付金额(owner 设计①)** = 流程取数叶子中「识别供应商名称 = 该工人的识别工人名称」的
    拆分额合计(双方都归一到标准供应商, 故非标准原名也能对上)。末尾附空白「新增工人」行
    (worker_id="")供逐格新建。"""

    def _wk_display(w: dict) -> str:
        # 识别未命中时不丢弃源姓名；呈现层用黄色明确标记
        # 这是待确认的原文回退，而不是已命中的供应商名。
        return str(w.get("recognized_name") or w.get("worker_name") or "")

    def _wk_match_key(w: dict) -> str:
        # 金额匹配键: 识别名优先; 缺则回退原始姓名(未识别到供应商的工人仍按原名统计, 不漏钱)。
        return str(w.get("recognized_name") or w.get("worker_name") or "")

    # 1) 每位工人的已申请支付金额: 按匹配键 == 流程「识别供应商名称」累加。
    name_keys = {_norm_name(_wk_match_key(w)) for w in worker_rows if _wk_match_key(w)}
    applied_by_key: Dict[str, float] = {}
    for rec, sr in cost_rollup.leaf_items(flat):
        # owner 2026-06-24: 与科目/供应商口径统一——只统计「计入动态」流程, 排除打回/撤回/手动「否」
        # (此前漏排, 致工人「已申请支付金额」含非动态流程虚高; 供应商视角 _build_supplier_view 早已此口径)。
        if not _record_in_dynamic(rec):
            continue
        payee = _norm_name(_recognized_payee_name(rec))
        if payee and payee in name_keys:
            applied_by_key[payee] = applied_by_key.get(payee, 0.0) + _to_float(
                getattr(sr, "split_amount", 0.0)
            )

    # 2) 按姓名分组(保序), 同名多行 = 多工种。
    by_name_order: List[str] = []
    by_name: Dict[str, List[dict]] = {}
    for w in worker_rows:
        nk = _norm_name(w.get("worker_name"))
        if nk not in by_name:
            by_name[nk] = []
            by_name_order.append(nk)
        by_name[nk].append(w)

    out: List[GridRow] = []
    shared = {"wk_name", "wk_recognized_name", "wk_applied_amount"}
    for nk in by_name_order:
        group_rows = by_name[nk]
        # 条11 后续(owner 2026-06-15)去空行: 该工人有真实工种行→只显真实工种行(丢掉历史导入残留的
        # 空工种行, 即工种列曾被丢留下的空行); 全无工种→留一行供填。结果: 1 工种 1 行, 2 工种 2 行, 无空行。
        real = [w for w in group_rows if str(w.get("labor_trade") or "").strip()]
        group_rows = real if real else group_rows[:1]
        merge = f"worker-person-{nk}"
        display = _wk_display(group_rows[0])
        applied = applied_by_key.get(_norm_name(_wk_match_key(group_rows[0])), 0.0)
        for i, w in enumerate(group_rows):
            wid = str(w.get("id") or "")
            row = GridRow(
                row_id=f"worker-{wid}",
                record_id=-1,
                level=0,
                is_group=False,
                background="#FFFFFF",
                merge_group=merge,
            )
            if i == 0:
                row.cells["wk_name"] = str(w.get("worker_name") or "")
                row.cells["wk_recognized_name"] = display
                row.cells["wk_applied_amount"] = _fmt_amount(applied) if applied else ""
                if not str(w.get("recognized_name") or "").strip() and display:
                    row.cell_backgrounds["wk_recognized_name"] = (
                        ui_colors.RECOGNITION_UNMATCHED
                    )
                    row.tooltips["wk_recognized_name"] = _tooltip(
                        "grid.tooltip.worker.unmatched_showing_source"
                    )
                # 审计 B2: 携带匹配键供 footer 去重——两个工人名归一到同一标准供应商时合计只计一次, 不双计。
                row.raw_cells["_wk_match_key"] = _norm_name(_wk_match_key(group_rows[0]))
                row.cell_bold.add("wk_name")
            row.cells["wk_trade"] = str(w.get("labor_trade") or "")
            code = str(w.get("scope_cost_code") or "").strip()
            code_display, code_matched = _cost_code_display(
                code,
                descriptions_by_code=_g_cost_code_combined(),
            )
            row.cells["wk_cost_code"] = code_display
            row.raw_cells["scope_cost_code"] = code
            if code and not code_matched:
                row.cell_backgrounds["wk_cost_code"] = ui_colors.RECOGNITION_UNMATCHED
                row.tooltips["wk_cost_code"] = _tooltip("grid.tooltip.cost_code.unmatched")
            row.shared_columns.update(shared)
            row.raw_cells.update({"worker_id": wid, "view_key": "worker_roster"})
            out.append(row)
    # 末尾空白新增工人行。
    add = GridRow(row_id="worker-", record_id=-1, level=0, is_group=False, background="#FFFFFF")
    add.raw_cells.update({"worker_id": "", "view_key": "worker_roster"})
    out.append(add)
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
        flow_amounts.append(
            _fmt_amount(sum(_to_float(rec.get("amount")) for rec in unique_records.values()))
        )
        split_amounts.append(_fmt_amount(_sum_leaf_split_amount(rows)))
    return {
        "supplier_projects": " | ".join(names),
        "supplier_project_flow_counts": " | ".join(flow_counts),
        "supplier_project_amounts": " | ".join(flow_amounts),
        "supplier_project_split_amounts": " | ".join(split_amounts),
    }


_SUPPLIER_STOP_WORDS = {
    "the",
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "co",
    "corp",
    "corporation",
    "company",
    "limited",
    "services",
    "service",
}


def _supplier_profile(name: str) -> dict:
    """Build a normalized supplier-name profile used for automatic grouping."""
    raw = str(name or "").strip()
    if not raw:
        raw = "(未填写收款单位)"
    folded = raw.casefold()
    folded = folded.replace("&", " and ")
    words = [w for w in re.split(r"[^0-9a-z]+", folded) if w and w not in _SUPPLIER_STOP_WORDS]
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
        key=lambda name: (
            -counts[name],
            len(re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", name)),
            name.casefold(),
        ),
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
        for token in split_multi_token(_grouping_code(sr)):
            code = _normalise_scope_code(token, cost_codes)
            if code:
                totals[code] += _to_float(sr.split_amount)
    return {code: round(amount, 2) for code, amount in totals.items()}


def _parent_codes(cost_codes: CostCodeIndex) -> Set[str]:
    """有下级的 Cost Code(父码)集合, 供费用类别叶子去重(R8): 一级码若有任何二/三级子 →
    父; 二级码若有三级子 → 父。叶子 = 不在本集合(隐藏一级/有子二级, 留无子二级+全部三级)。"""
    code_set = {str(e.code) for e in cost_codes.ordered if e.code}
    parents: Set[str] = set()
    for c in code_set:
        parts = str(c).split("-")
        if len(parts) != 3:
            continue
        aa, bb, _tail = parts
        for parent in (f"{aa}-00-0000", f"{aa}-{bb}-0000"):
            if parent != c and parent in code_set:
                parents.add(parent)
    return parents


def _budget_contrib_rows(wb_rows):
    """预算求和「计入行」: 把该码的行按「科目行」(预算表里 Cost Code 单元格非空、``is_breakdown``
    假)分段, 每段 = 一个科目行 + 其下继承该码的缩进明细拆解行(``is_breakdown`` 真)。每段按科目行
    形态三选一计入(owner 2026-06-13 两轮订正):

    1. 科目行带「工程量/单价」(本身就是一条清单明细, 如 560 Appliances 的 ``Range 1×$8,750``)
       → 科目行 **和** 它下面的拆解行都计入。它们是同一码的多条清单行(Range + Hood + Fridge…),
       合计 = 该码预算($29,750)。旧「只算科目行」会漏掉后面 7 行 → 严重少算。
    2. 科目行无工程量/单价但有金额(纯小计行, 如 850 ``Cabinet Materials $7,378.82``)
       → 只计科目行。小计行下面的拆解行只是它的细分(7,201.09 + 177.73 = 7,378.82),
       重复加会双计(850 因此曾显 341,607 而非 Excel 318,177)。
    3. 科目行无工程量/单价且无金额(只是码头占位)→ 计它下面的拆解行(预算全挂在拆解行上,
       如 61 Irving 多个码)。

    ``is_breakdown`` 未标(老路径/老测试)的行 → 每行各自成段、当作纯小计行(形态 2)→ 全部计入,
    与旧「逐行求和」行为一致(向后兼容)。真实库验证: 850 完美 / 560 99.85% / 61 Irving 96.4%。"""
    from costflow.services.project_budget_projection import budget_contribution_rows

    return budget_contribution_rows(wb_rows)


def _code_budget_contrib(wb_rows) -> list:
    """该码计入预算求和的「行集」(own-aware 去重)。金额(_code_budget_own)与科目视角显示(bg_amount)
    都用它, 保证两处口径一致 —— 否则会出现「父行显示值 ≠ 子行/合计」的不一致(owner bug F2)。

    ① 三态计入(见 :func:`_budget_contrib_rows`): 既不漏清单明细行, 也不把纯小计行与其细分双计。
    ② owner「求和身份证」: 只算**本码自己写明的行**(``is_rolled`` 假)—— 被归并/改配进来的别码行
       (``is_rolled`` 真)是该码小计的一部分, 不重复加。bug F2 真凶: 同一原始预算里「父科目(总计行)
       + 子科目(明细行)」因子科目码不在标准库都识别成同一码 → 子行 ``is_rolled`` 真; 旧显示路径用
       ``_budget_contrib_rows(全部行)`` 把总计行(形态2)与明细行(形态1)双双计入 → 翻倍(Roof Truss
       17,451.50 显成 34,903)。改用 own-aware: 有自身行(总计)就只算自身, 不再叠加 rolled 子行。
    ③ 自身行算不出金额(own≈0)→ 退回归并行之和。未标 ``is_rolled`` 的老路径 → 全部当自身行(兼容)。"""
    from costflow.services.project_budget_projection import code_budget_contribution_rows

    return code_budget_contribution_rows(wb_rows)


def _code_budget_own(wb_rows) -> float:
    """该码自己的预算金额(= ``_code_budget_contrib`` 计入行金额之和)。"""
    from costflow.services.project_budget_projection import code_budget_amount

    return code_budget_amount(wb_rows)


def _cc_strict_under(code: str, parent: str) -> bool:
    """``code`` 是否是 ``parent`` 的**严格下级**(在其分部/段内、且不等于它本身)。
    parent=一级分部(aa-00-0000)→ 同分部任意码; parent=二级段(aa-bb-0000)→ 同段任意码。"""
    pp = str(parent or "").split("-")
    cc = str(code or "").split("-")
    if len(pp) != 3 or len(cc) != 3 or code == parent:
        return False
    if pp[1] == "00" and pp[2] == "0000":  # 一级分部
        return cc[0] == pp[0]
    if pp[2] == "0000":  # 二级段
        return cc[0] == pp[0] and cc[1] == pp[1]
    return False  # 叶子码无下级


def _cc_under(code: str, parent: str) -> bool:
    """非严格: ``code`` 在 ``parent`` 之下**或等于它本身**。判断「是否仍属于 P」。"""
    return code == parent or _cc_strict_under(code, parent)


def _crossfence_budget_adjustments(project_budgets_by_code) -> Dict[str, float]:
    """owner 2026-06-13 #2「校验复核统计」: 跨围栏识别(预算行写明的码与识别码分属不同分部/段)后,
    一级/二级科目小计要反映「移出/移入」。返回 ``{父级码: 净增减}``(移入正、移出负), display-only,
    **不动存储预算**。

    每条「计入行」(:func:`_budget_contrib_rows` 口径)若写明码 != 识别码:
      * 写明码在 P 的**严格下级**、而识别码**完全不属于 P**(不在 P 之下、也不等于 P)→ 它原本算进了
        P 的 Excel 小计、现被识别移走 → P 减(``moved_out``);
      * 识别码在 P 的**严格下级**、而写明码**完全不属于 P** → 它从别处被识别移进 P → P 加(``moved_in``)。
    「进入 P 的一侧」必须是**严格下级**(识别/写明到 P **本身**的行已在 P 的 own 桶 ``amt_sum`` 里, 不重复
    加); 「离开 P 的一侧」用**非严格**判定(``_cc_under``)——这样「码归并到自己的上级」(Grading
    31-22-0030→31-22-0000 / Basement 03-30-0000→03-00-0000)被正确视为**仍在 P 内**, 不误判成移出。

    Stucco 09-24→07-24: 09-00-0000 −43,008 / 07-00-0000 +43,008 → 显示 09=136,625−43,008=93,616、
    07=75,406+43,008=118,415(真实库 S0042 验证, 与 owner 期望一致)。叶子码不在父级集合 → 不应用。"""
    adj: Dict[str, float] = {}

    def _parents(code):
        p = str(code or "").split("-")
        if len(p) != 3:
            return ()
        out = [f"{p[0]}-00-0000"]  # 一级分部
        if p[1] != "00":
            out.append(f"{p[0]}-{p[1]}-0000")  # 二级段
        return out

    for rec_code, rows in (project_budgets_by_code or {}).items():
        for r in _budget_contrib_rows(rows):
            ex = str(r.get("explicit") or "")
            if not ex or ex == rec_code:
                continue  # 没写明码 / 写明码==识别码 → 没跨围栏
            amt = _to_float(r.get("budget"))
            if abs(amt) < 1e-9:
                continue
            for P in set(_parents(ex)) | set(_parents(rec_code)):
                if _cc_strict_under(rec_code, P) and not _cc_under(ex, P):
                    adj[P] = round(adj.get(P, 0.0) + amt, 2)  # 移入(从 P 外被识别进 P 的下级)
                elif _cc_strict_under(ex, P) and not _cc_under(rec_code, P):
                    adj[P] = round(adj.get(P, 0.0) - amt, 2)  # 移出(原在 P 下级、被识别移到 P 外)
    return adj


def _budget_amount_for_code(code, ent, project_budgets_by_code, budgets) -> Tuple[float, bool]:
    """该码预算金额(与科目视角同源, 保证 R8 金额一致): 项目预算工作簿按码求和优先, 否则
    旧 ``budgets`` 表(无金额时 qty*price 兜底)。返回 ``(amount, has_budget)``。

    工作簿预算只算「科目行本身」(owner 2026-06-13), 不把科目行下面缩进的明细拆解行重复相加。"""
    wb_rows = (project_budgets_by_code or {}).get(code) or []
    if wb_rows:
        from costflow.services.project_budget_projection import (
            code_budget_amount_with_presence,
        )

        return code_budget_amount_with_presence(wb_rows)
    if ent:
        b = budgets.get(("*", code)) or {}
        bv = b.get("budget")
        if bv is None and b.get("quantity") is not None and b.get("unit_price") is not None:
            try:
                from costflow.services.formula_engine import safe_eval

                bv = safe_eval(
                    "=quantity*unit_price",
                    {"quantity": b.get("quantity"), "unit_price": b.get("unit_price")},
                )
            except Exception:
                bv = None
        has_budget = bv is not None and (
            not isinstance(bv, str) or bool(bv.strip())
        )
        return _to_float(bv), has_budget
    return 0.0, False


def subject_amounts_for_code(
    code,
    ent,
    bucket,
    contracts_by_row,
    project_budgets_by_code,
    budgets,
    analysis_overrides,
    budget_override=None,
    budget_override_present=None,
    commitment_by_code=None,
) -> Tuple[float, float, float, float, bool]:
    """单个 Cost Code 的 (预算, 已发生, 待发生, 动态, 有无预算) —— 科目视角口径单一来源(R8/R16)。

    已发生 = (承诺口径统一 owner 2026-06-20)``commitment_by_code`` 不为 None 时 = ``max(本码合同承诺额,
    本码流程实付)``(已签未付计全额; 由 ContractIndex 给承诺额); None 时维持旧逐(合同,码)取大+无合同付款。
    L1/L2/L3 待发生都默认为 ``max(本级范围预算-本级范围已发生, 0)``；
    非标码待发生为空。父子级是重叠范围，不能跨层相加。费用类别/付款/指标
    复用这一权威结果。

    ``unincurred`` 是数值版；即使结果为 0.0 也参与计算。显示层使用
    ``unincurred_display`` 并将 0 渲染为空白，不得将视觉空白当成缺失值。

    ``budget_override``(owner 2026-06-12 预算去重): 不为 None 时用它当本码预算(替 _budget_amount_for_code)。
    费用类别/合计行汇总时, 父级小计预算行经 budget_leaf_codes 判为非最细层 → 传 0.0, 防小计与
    明细预算翻倍; 最细预算码传其 own 预算。"""
    info = subject_amounts_for_code_v2(
        code,
        ent,
        bucket,
        contracts_by_row,
        project_budgets_by_code,
        budgets,
        analysis_overrides,
        budget_override=budget_override,
        budget_override_present=budget_override_present,
        commitment_by_code=commitment_by_code,
    )
    return (
        info["budget"],
        info["incurred"],
        info["unincurred"],
        info["dynamic"],
        info["has_budget"],
    )


def subject_amounts_for_code_v2(
    code,
    ent,
    bucket,
    contracts_by_row,
    project_budgets_by_code,
    budgets,
    analysis_overrides,
    budget_override=None,
    budget_override_present=None,
    commitment_by_code=None,
) -> dict:
    """owner 2026-06-24 大改造: 富版返 dict, 含「显示空白语义」三列 (unincurred/overrun/surplus)。

    返回字段:
      * ``budget`` (float): 该码预算金额 (经 budget_override 去重)。
      * ``incurred`` (float): 已发生(承诺/退款铁律保留, 见 cost_rollup.contract_incurred_amount)。
      * ``unincurred`` (float): 待发生数值版；标准 L1/L2/L3 均可非零。
      * ``unincurred_display`` (Optional[float]): 标准层级公式结果；非标码为 None。
      * ``overrun_display`` (Optional[float]): 预算超支显示版——dynamic > budget 严格时 dynamic-budget,
        否则 None(空白)。
      * ``surplus_display`` (Optional[float]): 预算结余显示版——budget > dynamic 严格时 budget-dynamic,
        否则 None(空白)。
      * ``dynamic`` (float): 动态 = 已发生 + 待发生数值版。
      * ``has_budget`` (bool): 该码是否有预算。
      * ``override`` (Optional[str]): 用户手改的待发生 raw 值(None 表无手改, 用于级联判断与 UI 高亮)。

    L1/L2/L3 的 ``subject_unincurred_dynamic_cost`` 都允许人工输入；已发生覆盖
    只保留作审计，不能进入任何展示或汇总公式。
    """
    if budget_override is not None:
        budget_amount = _to_float(budget_override)
        has_budget = (
            bool(budget_amount)
            if budget_override_present is None
            else bool(budget_override_present)
        )
    else:
        budget_amount, has_budget = _budget_amount_for_code(
            code, ent, project_budgets_by_code, budgets
        )
    incurred = cost_rollup.contract_incurred_amount(
        bucket or [],
        contracts_by_row,
        commitment_by_code=(
            {code: _to_float(commitment_by_code.get(code, 0.0))}
            if commitment_by_code is not None
            else None
        ),
    )
    ov = (analysis_overrides or {}).get(f"cc-{code}", {})
    level = cost_rollup.code_level(code)
    un_override_raw = (
        ov.get("subject_unincurred_dynamic_cost") if level in {1, 2, 3} else None
    )
    # Blank means the level override was cleared, so the default formula applies;
    # numeric zero remains a valid explicit override.
    un_override = (
        un_override_raw
        if un_override_raw is not None and str(un_override_raw).strip() != ""
        else None
    )
    if level in {1, 2, 3}:
        un_disp, overrun_disp, surplus_disp = cost_rollup.compute_three_cols(
            incurred, budget_amount, un_override, has_budget=has_budget
        )
        if level != 1:
            overrun_disp = surplus_disp = None
    else:
        un_disp, overrun_disp, surplus_disp = None, None, None
    un_numeric = float(un_disp) if un_disp is not None else 0.0
    dynamic = round(incurred + un_numeric, 2)
    return {
        "budget": round(budget_amount, 2),
        "incurred": round(incurred, 2),
        "unincurred": round(un_numeric, 2),
        "unincurred_display": un_disp,
        "overrun_display": overrun_disp,
        "surplus_display": surplus_disp,
        "dynamic": dynamic,
        "has_budget": has_budget,
        "override": (None if un_override is None else str(un_override)),
    }


def subject_amounts_by_code(
    flat,
    cost_codes,
    contracts_by_row,
    project_budgets_by_code,
    budgets,
    analysis_overrides=None,
) -> Dict[str, dict]:
    """每个叶子 Cost Code 的 (预算/已发生/待发生/动态/有无预算/描述) —— 科目视角口径的可复用聚合。

    供付款视角「预算金额/动态成本」列、指标分析「建面/基准单方」等复用同一口径, 保证全软件逐码金额
    与科目视角完全一致(单一数据源)。每码值为**该码自己的**(own, exact bucket)金额——各码互不重叠,
    Σ 全部码 = 总额(供报告/拍照按 L1 汇总 aggregate_by_l1 等)。
    返回 ``{code: {"budget","incurred","unincurred","dynamic","has_budget","desc"}}``。大改造III C2 地基。

    owner 2026-06-12 bug② 修复: **不再跳过父级码**——直接挂在一/二级的取数行(已发生/动态)也要
    出现(真实库 94 个挂父级的码原被整个丢)。叶子码一律保留(零回归); 父级码仅在有 own 数据/预算
    时加入(避免空父级灌一堆 0)。预算用 ``budget_leaf_codes`` 去重: 段小计预算码 budget 置 0,
    最细预算码计其 own; 故 Σ budget 不双计(消费方如报告 totals/aggregate_by_l1 即得权威总额)。
    """
    grouped, iter_order = _group_flat_by_cost_code(flat, cost_codes)
    parents = _parent_codes(cost_codes)
    budget_values_by_code = {
        e.code: _budget_amount_for_code(
            e.code, e, project_budgets_by_code, budgets
        )
        for e in cost_codes.ordered
        if e.code
    }
    own_budget_by_code = {
        code: value[0] for code, value in budget_values_by_code.items()
    }
    budget_declared_codes = {
        code for code, (_amount, present) in budget_values_by_code.items() if present
    }
    budget_leaves = cost_rollup.budget_leaf_codes(
        own_budget_by_code,
        declared_codes=budget_declared_codes,
    )
    budget_authority_by_code = cost_rollup.hierarchy_rollup(
        {
            code: {"budget": own_budget_by_code.get(code, 0.0), "present": 1.0}
            for code in budget_leaves
        },
        target_codes=set(iter_order) | set(own_budget_by_code),
    )
    # 费用类别 = 与费用类别视角同口径(按合同台账拆分额判分包商, 否则按码/描述判人工/材料/其他)。
    # 在此一次性算好挂到每码, 供成本报告拍照定格(报告饼图按费用类别构成, 大改造III D-M2)。
    contract_by_code = _contract_split_amounts_by_code(contracts_by_row, cost_codes)
    out: Dict[str, dict] = {}
    # 全软件共享的科目财务取数：budget/incurred 保持每码 own；用于项目合计的
    # pending 仍只让 L1 持有一次。display 字段则是各层重叠范围的展示事实，
    # L1/L2/L3 都显示本级范围已发生+待发生，绝不能跨层求和。
    _raw_own_inc: Dict[str, float] = {}
    _disp_bud_lvl: Dict[str, float] = {}
    _un_ov_lvl: Dict[str, object] = {}
    _meta_by_code: Dict[str, tuple] = {}  # 暂存每码 own 金额 + 描述, filter 推迟到层级三列算好后
    # owner 2026-06-20(P1 数据错误): 按 iter_order(字典码 + 未识别/空码 extras)迭代, 与科目/费用类别
    # 视角同口径 → 未识别码/无码叶子的金额不再从付款/指标/报告消失(extras 有数据才出, 无预算)。
    seen: Set[str] = set()
    for code in iter_order:
        if not code or code in seen:
            continue
        seen.add(code)
        ent = cost_codes.get(code)
        ded_budget = own_budget_by_code.get(code, 0.0) if code in budget_leaves else 0.0
        info = subject_amounts_for_code_v2(
            code,
            ent,
            grouped.get(code),
            contracts_by_row,
            project_budgets_by_code,
            budgets,
            analysis_overrides,
            budget_override=ded_budget,
            budget_override_present=(
                code in budget_leaves and code in budget_declared_codes
            ),
            commitment_by_code=_scope_commitment([code]),  # v18 承诺口径(付款/指标/报告同口径)
        )
        budget = info["budget"]
        incurred = info["incurred"]
        unincurred = info["unincurred"]
        dynamic = info["dynamic"]
        has_budget = info["has_budget"]
        # 层级卷动用: own 已发生(只来自流程与合同台账) + 显示预算 + 各级待发生手改。
        # **filter 之前**收集 —— 被过滤出 out 的父级/extras 仍要参与层级卷动。
        _raw_own_inc[code] = _to_float(incurred)
        _disp_bud_lvl[code] = round(
            _to_float(budget_authority_by_code.get(code, {}).get("budget")), 2
        )
        _ovc = (analysis_overrides or {}).get(f"cc-{code}", {})
        _uc = _ovc.get("subject_unincurred_dynamic_cost")
        if cost_rollup.code_level(code) in {1, 2, 3} and _uc not in (None, ""):
            _un_ov_lvl[code] = _uc
        # 暂存每码 meta；filter 推迟到 L1 财务事实算好后，以免付款/快照/
        # 报告丢失只有子级预算或已发生的 L1。
        _meta_by_code[code] = (
            budget,
            incurred,
            unincurred,
            dynamic,
            has_budget,
            info["override"],
            ent.description if ent else "",
        )
    # ── 各级展示范围独立计算；项目合计仍只取 L1 一次 —— 与科目视角同源 ──
    _rolled_inc_map = cost_rollup.hierarchy_rollup(
        {c: {"i": v} for c, v in _raw_own_inc.items()}, target_codes=iter_order
    )
    _eff_inc_lvl: dict[str, float] = {
        c: _rolled_inc_map.get(c, {}).get("i", 0.0)
        for c in set(_disp_bud_lvl) | set(_rolled_inc_map)
    }
    _budget_presence_lvl = cost_rollup.hierarchy_rollup(
        {
            code: {"present": 1.0 if code in budget_leaves else 0.0}
            for code in set(iter_order) | set(budget_leaves)
        },
        target_codes=iter_order,
    )
    _three_lvl = cost_rollup.three_cols_by_level(
        _eff_inc_lvl,
        _disp_bud_lvl,
        budget_presence_by_code={
            code: bool(values.get("present"))
            for code, values in _budget_presence_lvl.items()
        },
        unincurred_override_by_code=_un_ov_lvl,
        target_codes=iter_order,
    )
    # 组装 out：叶子码保留；父级/extras 只在有 own 数据、层级预算存在或
    # 层级已发生非零时纳入。纯空 L1 虽然公式结果为数值 0，也不用一整行 0 污染界面。
    for code in iter_order:
        if not code or code in out or code not in _meta_by_code:
            continue
        budget, incurred, unincurred, dynamic, has_budget, _override, _desc = _meta_by_code[code]
        _un, _ov, _su, _dyn = _three_lvl.get(code, (None, None, None, dynamic))
        ent = cost_codes.get(code)
        _is_parent_or_extra = (code in parents) or (ent is None)
        _has_level = bool(_to_float(_dyn)) or bool(
            _budget_presence_lvl.get(code, {}).get("present")
        )
        if (
            _is_parent_or_extra
            and not (budget or incurred or unincurred or dynamic)
            and not _has_level
        ):
            continue
        _is_l1 = cost_rollup.code_level(code) == 1
        _pending_own = float(_un or 0.0) if _is_l1 else 0.0
        out[code] = {
            "budget": budget,
            "budget_display": _disp_bud_lvl.get(code, 0.0),
            "has_budget_display": bool(
                _budget_presence_lvl.get(code, {}).get("present")
            ),
            "incurred": incurred,
            "unincurred": round(_pending_own, 2),
            "unincurred_display": _un,
            "overrun_display": _ov,
            "surplus_display": _su,
            "dynamic_display": _dyn,
            "override": _override,
            "dynamic": round(float(incurred) + _pending_own, 2),
            "has_budget": has_budget,
            "desc": _desc,
            "fee_category": classify_fee_category(code, _desc, contract_by_code.get(code, 0.0)),
        }
    return out


def _build_fee_category_view(
    flat: Sequence[Tuple[Record, SplitRow]],
    cost_codes: CostCodeIndex,
    budgets: Dict[Tuple[str, str], dict],
    contracts_by_row: Dict[str, dict],
    analysis_overrides: Optional[Dict[str, Dict[str, str]]] = None,
    project_budgets_by_code: Optional[Dict[str, list]] = None,
) -> List[GridRow]:
    """费用类别视角（动态成本大改造 II, R8）。

    Cost Code+描述合并一列; 删合同金额列; 留预算/已发生/待发生/动态(逐码金额经
    ``subject_amounts_for_code`` 与科目视角完全一致); 四项金额全为 0 的行不渲染。

    owner 2026-06-12 求和修复: **不再跳过父级码**——挂在一/二级的取数行(已发生/动态)也要计入
    (旧版跳过父级 → 真实库 94 个挂父级的码数据被丢)。预算用 ``budget_leaf_codes`` 去重:
    最细层级预算码计其预算, 段小计预算码计 0(防小计与明细翻倍), 故各码不重复、合计正确。"""
    grouped, iter_order = _group_flat_by_cost_code(flat, cost_codes)
    contract_by_code = _contract_split_amounts_by_code(contracts_by_row, cost_codes)
    budget_values_by_code = {
        ent.code: _budget_amount_for_code(
            ent.code, ent, project_budgets_by_code, budgets
        )
        for ent in cost_codes.ordered
        if ent.code
    }
    own_budget_by_code = {
        code: value[0] for code, value in budget_values_by_code.items()
    }
    budget_declared_codes = {
        code for code, (_amount, present) in budget_values_by_code.items() if present
    }
    budget_leaves = cost_rollup.budget_leaf_codes(
        own_budget_by_code,
        declared_codes=budget_declared_codes,
    )
    buckets = {
        category: {
            "budget": 0.0,
            "incurred": 0.0,
            "unincurred": 0.0,  # 数值版(展示走 unincurred_display None=空白)
            "dynamic": 0.0,
            "overrun_sum": 0.0,
            "surplus_sum": 0.0,
            "has_overrun": False,
            "has_surplus": False,
            "has_unincurred": False,
            "codes": 0,
            "rows": [],
            "pending_owner_codes": set(),
            "variance_owner_codes": set(),
        }
        for category in FEE_CATEGORIES
    }

    # 费用类别只分组科目视角已算好的事实：budget/incurred 按 own 码分类，
    # 待发生/超支/结余只取 L1 owner，不再以费用类别为单元重新计算。
    _fee_own_inc: Dict[str, float] = {}
    _fee_own_bud: Dict[str, float] = {}
    _fee_category_by_code: dict[str, str] = {}
    seen_codes: Set[str] = set()
    for code in iter_order:
        if code in seen_codes:
            continue
        seen_codes.add(code)
        ent = cost_codes.get(code)
        # 预算去重: 段小计预算码计 0, 最细预算码计其 own 预算; 防小计与明细重复(extras 不在字典→0)。
        ded_budget = own_budget_by_code.get(code, 0.0) if code in budget_leaves else 0.0
        info = subject_amounts_for_code_v2(
            code,
            ent,
            grouped.get(code),
            contracts_by_row,
            project_budgets_by_code,
            budgets,
            analysis_overrides,
            budget_override=ded_budget,
            budget_override_present=(
                code in budget_leaves and code in budget_declared_codes
            ),
            commitment_by_code=_scope_commitment([code]),
        )
        budget_amount = info["budget"]
        incurred = info["incurred"]
        unincurred = info["unincurred"]
        dynamic = info["dynamic"]
        _fee_own_inc[code] = incurred
        _fee_own_bud[code] = ded_budget
        _desc = ent.description if ent else ""
        category = classify_fee_category(code, _desc, contract_by_code.get(code, 0.0))
        _fee_category_by_code[code] = category
        if not (
            budget_amount
            or incurred
            or unincurred
            or dynamic
            or info["has_budget"]
        ):
            continue  # 金额全空且没有显式零预算的行默认隐藏
        bucket = buckets[category]
        bucket["budget"] += budget_amount
        bucket["incurred"] += incurred
        bucket["codes"] += 1
        bucket["rows"].append(
            {
                "code": code,
                "combined": _cost_code_display(
                    code,
                    ent.description if ent else "",
                )[0],
                "matched": bool(ent and str(ent.description or "").strip()),
                "desc_zh": ent.desc_zh if ent else "",
                "budget": budget_amount,
                "incurred": incurred,
            }
        )
    # 逐码层级三列(与科目视角同源同结果)。
    _fee_rolled_inc = cost_rollup.hierarchy_rollup(
        {c: {"i": v} for c, v in _fee_own_inc.items()}, target_codes=iter_order
    )
    _fee_rolled_bud = cost_rollup.hierarchy_rollup(
        {c: {"b": v} for c, v in _fee_own_bud.items()}, target_codes=iter_order
    )
    _fee_rolled_budget_presence = cost_rollup.hierarchy_rollup(
        {
            code: {"present": 1.0 if code in budget_leaves else 0.0}
            for code in set(iter_order) | set(budget_leaves)
        },
        target_codes=iter_order,
    )
    _fee_un_overrides = {
        str(key)[3:]: values.get("subject_unincurred_dynamic_cost")
        for key, values in (analysis_overrides or {}).items()
        if str(key).startswith("cc-")
        and isinstance(values, dict)
        and cost_rollup.code_level(str(key)[3:]) in {1, 2, 3}
        and values.get("subject_unincurred_dynamic_cost") not in (None, "")
    }
    _fee_three = cost_rollup.three_cols_by_level(
        {c: _fee_rolled_inc.get(c, {}).get("i", 0.0) for c in iter_order},
        {c: _fee_rolled_bud.get(c, {}).get("b", 0.0) for c in iter_order},
        budget_presence_by_code={
            code: bool(values.get("present"))
            for code, values in _fee_rolled_budget_presence.items()
        },
        unincurred_override_by_code=_fee_un_overrides,
        target_codes=iter_order,
    )

    def _category_for_code(code: str) -> str:
        category = _fee_category_by_code.get(code)
        if category:
            return category
        ent = cost_codes.get(code)
        category = classify_fee_category(
            code,
            ent.description if ent else "",
            contract_by_code.get(code, 0.0),
        )
        _fee_category_by_code[code] = category
        return category

    # Pending, overrun and surplus share one owner set: financially participating
    # L1 rows.  This is a direct aggregation of Cost Code facts, never a second
    # L2/category-level formula.  Empty dictionary-only L1 rows stay hidden.
    for code in _fee_three:
        if cost_rollup.code_level(code) != 1:
            continue
        has_financial_fact = (
            bool(_fee_rolled_budget_presence.get(code, {}).get("present"))
            or bool(_to_float(_fee_rolled_inc.get(code, {}).get("i")))
            or code in _fee_un_overrides
        )
        if not has_financial_fact:
            continue
        category_bucket = buckets[_category_for_code(code)]
        category_bucket["pending_owner_codes"].add(code)
        category_bucket["variance_owner_codes"].add(code)

    out: List[GridRow] = []
    for category in FEE_CATEGORIES:
        bucket = buckets[category]
        if not (
            bucket["rows"]
            or bucket["pending_owner_codes"]
            or bucket["variance_owner_codes"]
        ):
            continue  # 整类无叶子 → 不出空类
        category_key = fee_category_key(category)
        row = GridRow(
            row_id=f"fee-{category_key}",
            record_id=-1,
            level=0,
            is_group=True,
            background="#F1F8FE",
            cost_code_level=1,  # 大改造III: 费用类别表头行 = 一级, 左上角行 outline 可折成「只看类别」
        )
        # 类别行对 L1 权威事实分类求和；不用类别预算/已发生再算一次待发生。
        row.cells["fee_category"] = _ui_t(fee_category_translation_key(category_key))
        row.raw_cells["fee_category"] = category_key
        row.cells["fee_budget_amount"] = _fmt_amount(round(bucket["budget"], 2))
        row.cells["fee_incurred_dynamic_cost"] = _fmt_amount(round(bucket["incurred"], 2))
        _cat_un, _unused_overrun, _unused_surplus = cost_rollup.sum_three_cols(
            (_fee_three.get(code, (None, None, None, 0.0))[0], None, None)
            for code in bucket["pending_owner_codes"]
        )
        _unused_pending, _cat_ovr, _cat_sur = cost_rollup.sum_three_cols(
            (
                None,
                _fee_three.get(code, (None, None, None, 0.0))[1],
                _fee_three.get(code, (None, None, None, 0.0))[2],
            )
            for code in bucket["variance_owner_codes"]
        )
        _cat_dyn = round(bucket["incurred"] + (float(_cat_un) if _cat_un is not None else 0.0), 2)
        row.cells["fee_unincurred_dynamic_cost"] = (
            _fmt_amount(_cat_un) if _cat_un is not None else ""
        )
        row.cells["fee_dynamic_cost"] = _fmt_amount(_cat_dyn)
        row.cells["fee_budget_overrun"] = _fmt_amount(_cat_ovr) if _cat_ovr is not None else ""
        row.cells["fee_budget_surplus"] = _fmt_amount(_cat_sur) if _cat_sur is not None else ""
        row.cells["fee_notes"] = _ui_t("fee_category.notes.leaf_count").format(
            count=int(bucket["codes"])
        )
        row.raw_cells["fee_leaf_code_count"] = int(bucket["codes"])
        row.cell_bold.update(
            {
                "fee_category",
                "fee_budget_amount",
                "fee_incurred_dynamic_cost",
                "fee_unincurred_dynamic_cost",
                "fee_dynamic_cost",
                "fee_budget_overrun",
                "fee_budget_surplus",
            }
        )
        out.append(row)
        for item in bucket["rows"]:
            detail = GridRow(
                row_id=f"fee-{category_key}-{item['code']}",
                record_id=-1,
                level=0,
                is_group=False,
                background="#FFFFFF",
                cost_code_level=2,  # 大改造III: 费用类别明细行 = 二级(类别下的码)
            )
            detail.cells["fee_category"] = _ui_t(
                fee_category_translation_key(category_key)
            )
            detail.raw_cells["fee_category"] = category_key
            detail.cells["fee_cc_code"] = item["combined"]  # R8: code␠desc 合并一列
            detail.cells["fee_cc_desc_zh"] = item["desc_zh"]
            detail.cells["fee_budget_amount"] = _fmt_amount(round(item["budget"], 2))
            detail.cells["fee_incurred_dynamic_cost"] = _fmt_amount(round(item["incurred"], 2))
            # 逐码显示直接复用科目口径：各标准层级显示待发生/动态，
            # 但超支/结余仍只由 L1 拥有。
            _it_un, _it_ovr, _it_sur, _it_dyn = _fee_three.get(
                item["code"], (None, None, None, item["incurred"])
            )
            detail.cells["fee_unincurred_dynamic_cost"] = (
                _fmt_amount(_it_un) if _it_un is not None else ""
            )
            detail.cells["fee_dynamic_cost"] = _fmt_amount(_it_dyn)
            detail.cells["fee_budget_overrun"] = _fmt_amount(_it_ovr) if _it_ovr is not None else ""
            detail.cells["fee_budget_surplus"] = _fmt_amount(_it_sur) if _it_sur is not None else ""
            detail.raw_cells["fee_cc_code"] = item["code"]
            _mark_unmatched_cost_code(
                detail,
                "fee_cc_code",
                item["code"],
                bool(item["matched"]),
            )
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
    metric_mode: str = "unit_price",
) -> List[GridRow]:
    grouped_by_code, iter_order = _group_flat_by_cost_code(flat, cost_codes)
    grouped: Dict[str, List[Tuple[Record, SplitRow]]] = defaultdict(list)
    selected_projects = sorted(
        {
            (
                sr.project_name
                or rec.get("sw_project_addr")
                or rec.get("desc_project_addr")
                or EMPTY_PROJECT_LABEL
            ).strip()
            for rec, sr in flat
        }
    ) or ["*"]
    for code, bucket in grouped_by_code.items():
        grouped[code].extend(bucket)
    out: List[GridRow] = []
    base_order = [e.code for e in cost_codes.ordered] or iter_order
    extras = [code for code in iter_order if code not in set(base_order)]
    for code in base_order + extras:
        bucket = grouped.get(code) or []
        project_budgets = [
            budgets[(project, code)] for project in selected_projects if (project, code) in budgets
        ]
        if project_budgets:
            budget = {}
            budget_amount = sum(_to_float(b.get("budget")) for b in project_budgets)
            qty = sum(_to_float(b.get("quantity")) for b in project_budgets)
            metric_unit_text = next(
                (str(b.get("unit") or "") for b in project_budgets if b.get("unit")), ""
            )
        else:
            budget = budgets.get(("*", code)) or {}
            budget_amount = _to_float(budget.get("budget"))
            qty = _to_float(budget.get("quantity"))
            metric_unit_text = budget.get("unit", "")
        rollup_keys = _rollup_cost_code_keys(code, cost_codes)
        total_dynamic = _incurred_dynamic_for_code(bucket, contracts_by_row, rollup_keys)
        ent = cost_codes.get(code)
        header = GridRow(
            row_id=f"metric-{code}",
            record_id=-1,
            level=0,
            is_group=True,
            background=LEVEL_BG.get(ent.level if ent else 3, "#ECEFF1"),
        )
        metric_display, metric_matched = _cost_code_display(
            code,
            ent.description if ent else "",
        )
        header.cells["metric_cc_code"] = metric_display
        header.cells["metric_cc_desc"] = ent.description if ent else ""
        header.cells["metric_cc_desc_zh"] = ent.desc_zh if ent else ""
        header.cells["flow_detail"] = ent.description if ent else ""
        header.raw_cells["metric_cc_code"] = code
        _mark_unmatched_cost_code(
            header,
            "metric_cc_code",
            code,
            metric_matched,
        )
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
        header.cells["budget_unit_metric"] = (
            _fmt_amount(budget_unit.value) if budget_unit.value is not None else ""
        )
        header.cells["dynamic_unit_metric"] = (
            _fmt_amount(dynamic_unit.value) if dynamic_unit.value is not None else ""
        )
        header.cells["budget_area_metric"] = (
            _fmt_amount(budget_area.value) if budget_area.value is not None else ""
        )
        header.cells["dynamic_area_metric"] = (
            _fmt_amount(dynamic_area.value) if dynamic_area.value is not None else ""
        )
        if metric_mode == METRIC_MODE_AREA and budget_area.reason_code:
            header.tooltips["budget_area_metric"] = _tooltip(
                f"grid.tooltip.metric.{budget_area.reason_code}",
                denominator_key="grid.tooltip.metric.denominator.area",
            )
            header.tooltips["dynamic_area_metric"] = dict(
                header.tooltips["budget_area_metric"]
            )
        elif metric_mode != METRIC_MODE_AREA and budget_unit.reason_code:
            header.tooltips["budget_unit_metric"] = _tooltip(
                f"grid.tooltip.metric.{budget_unit.reason_code}",
                denominator_key="grid.tooltip.metric.denominator.quantity",
            )
            header.tooltips["dynamic_unit_metric"] = dict(
                header.tooltips["budget_unit_metric"]
            )
        header.cell_bold.update({"metric_cc_code", "metric_budget_amount", "metric_dynamic_cost"})
        out.append(header)
    return out
