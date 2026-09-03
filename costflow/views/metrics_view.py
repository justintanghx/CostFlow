"""指标分析(需求3)三视角的列/行构建 —— 大改造III C2e。

把 ``services.indicator_views`` 算出的逐码/逐合同单方整理成网格的列(含按项目列组) + 行, 纯数据、
可单测。金额一律走科目视角口径(``subject_amounts_by_code``), 面积走 ``cost_logic.area_value``,
保证全软件数字一致。三构建器:
- ``build_building_matrix``  建面单方矩阵(每项目 6 列, 一行一 Cost Code)
- ``build_benchmark_matrix`` 基准单方矩阵(基准指标逐行可选, 每项目 5 列)
- ``build_contract_table``   合同单方竖表(一行 = 合同×项目, 14 列)
矩阵/竖表的 Qt 渲染在 ``views.metrics_widget`` 装配; 控制器按项目 scoped 喂数据。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from costflow.services.i18n import t_for_language as _ui_t_for_language

from .. import ui_colors
from ..cost_code_display import format_cost_code_display
from ..cost_logic import area_value, compute_area_metric
from ..services.grid_amounts import (
    highest_visible_cost_code_rows,
    parse_amount_decimal,
)
from ..services.outline import classify_cost_code_level
from .grid_columns import GridColumn

G_FIXED = "mx_fixed"  # 固定信息列组(Cost Code/描述/基准指标)
G_CONTRACT = "mx_contract"  # 合同单方竖表列组


def metric_column_translation_key(column_key: str) -> str:
    """Return the stable translation key for one metrics system column."""

    key = str(column_key or "")
    if "::" in key:
        _, suffix = key.split("::", 1)
        return f"wd.metrics.column.{suffix}"
    return f"wd.metrics.column.{key}"


def metric_column_title_for_language(column: GridColumn, language: str) -> str:
    """Translate a metrics column by its canonical key, never by its text."""

    from costflow.services.i18n import t_for_language

    return t_for_language(
        metric_column_translation_key(column.key), language, str(column.label)
    )


def metric_group_title_for_language(group_id: str, default: str, language: str) -> str:
    """Translate a system group while preserving project names verbatim."""

    if str(group_id).startswith("mx_p::"):
        return str(default)
    if not str(default):
        return ""
    from costflow.services.i18n import t_for_language

    return t_for_language(f"wd.metrics.group.{group_id}", language, str(default))


def metric_mid_title_for_language(spec: tuple[str, str], language: str) -> str:
    """Render the building/living-area band from identity plus a raw number."""

    from costflow.services.i18n import t_for_language

    value, span_key = spec
    key = (
        "wd.metrics.area.building"
        if str(span_key).endswith("::b")
        else "wd.metrics.area.living"
    )
    return f"{t_for_language(key, language)} {value}".strip()


@dataclass
class _MetricRow:
    """Transport-neutral subset of the grid row contract used by metrics."""

    row_id: str
    record_id: int
    level: int
    is_group: bool = False
    background: str | None = None
    cells: dict[str, str] = field(default_factory=dict)
    raw_cells: dict[str, Any] = field(default_factory=dict)
    editable_override: set[str] = field(default_factory=set)
    readonly_override: set[str] = field(default_factory=set)
    cell_backgrounds: dict[str, str] = field(default_factory=dict)
    cell_fg: dict[str, str] = field(default_factory=dict)
    cell_bold: set[str] = field(default_factory=set)
    tooltips: dict[str, str] = field(default_factory=dict)
    merge_group: str | None = None
    shared_columns: set[str] = field(default_factory=set)
    span_overrides: dict[str, str] = field(default_factory=dict)
    cost_code_level: int = 0
    default_collapsed: bool = False


def _proj_group(pid: str) -> str:
    return f"mx_p::{pid}"


def _fmt_num(x) -> str:
    """金额/单方/面积统一显示: None 或 0/空 → 空串(稀疏表更干净), 否则千分位两位小数。"""
    if x is None:
        return ""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return ""
    return f"{v:,.2f}" if v else ""


@dataclass
class MetricTable:
    """一张指标表的渲染契约: 叶子列 + 行 + 列组顶部表头文字(项目名等)。

    ``mid_labels``(建面单方有, 基准单方空): {列key: (中间行文字, 合并跨度key)} —— 用于 Excel 式
    三级表头的中间行(建筑面积/生活面积 + 其面积值, 从项目信息抓); 相邻同跨度key 的列在表头合并。
    有 ``mid_labels`` → 三级表头(项目名/面积类型/列名); 否则两级(项目名/列名)。owner req④。
    """

    columns: list[GridColumn]
    rows: list[_MetricRow]
    group_labels: dict[str, str] = field(default_factory=dict)
    mid_labels: dict[str, tuple[str, str]] = field(default_factory=dict)
    project_meta: dict[str, dict[str, str]] = field(default_factory=dict)


def _all_codes(per_project: dict, project_order: list[str]) -> list[str]:
    """跨项目并集的 Cost Code(升序稳定), 矩阵每行一码。"""
    codes: set[str] = set()
    for pid in project_order:
        codes.update((per_project.get(pid) or {}).keys())
    return sorted(c for c in codes if c)


def _nonempty_projects(per_project: dict, project_order: list[str]) -> list[str]:
    """item#11: 只保留有数据的项目列组(任一码的预算或动态成本非 0); 全空的项目组自动隐藏。

    ``per_project`` 各码记录含 budget/dynamic。若过滤后为空(所有项目都没数据)→ 退回原顺序,
    避免矩阵只剩固定列、看不出项目结构。"""
    kept = []
    for pid in project_order:
        recs = per_project.get(pid) or {}
        if any((r.get("budget") or 0) or (r.get("dynamic") or 0) for r in recs.values()):
            kept.append(pid)
    return kept or list(project_order)


def _desc_for(code: str, per_project: dict, project_order: list[str], desc_by_code: dict) -> str:
    if desc_by_code and desc_by_code.get(code):
        return desc_by_code[code]
    for pid in project_order:
        rec = (per_project.get(pid) or {}).get(code)
        if rec and rec.get("desc"):
            return rec["desc"]
    return ""


def _level_bg(level: int) -> str:
    """按 Cost Code 级别取行底色, 与科目视角同口径(owner: 配色按科目视角 cost code 行)。"""
    from ..cost_code import LEVEL_BG

    return LEVEL_BG.get(int(level or 3), "#FFFFFF")


def _code_rows(code_list, per_project: dict, project_order: list[str]):
    """矩阵每行的 (code, level) 序列: 给了完整 code_list(从科目释义拉的全表)就按它(一行一码、含无
    数据的码); 否则退回「有数据的码并集」(旧行为)。owner: 直接拉完整 cost code 列表。"""
    if code_list:
        return [(str(c), int(lv or 3)) for c, lv in code_list if str(c or "")]
    return [(c, classify_cost_code_level(c)) for c in _all_codes(per_project, project_order)]


def _append_metric_total(rows: list, columns: list) -> None:
    """条7(owner): 指标矩阵尾部加固定合计行(只合计绝对金额列 no_footer_sum=False)。

    复用经测试的 build_footer_row(延迟导入避免 presenter↔metrics_view 循环); 合计行 is_group=True
    (widget 据此置不可编辑)、cost_code_level=0(永不折叠)。层级预算/动态是重叠的展示范围，按项目
    只取 L1 一次；无标准 L1 展示值的旧调用夹具退回最细可用科目。无金额列则不加。"""
    if not rows:
        return
    amount_keys = {
        column.key
        for column in columns
        if column.is_amount and not column.is_percent and not column.no_footer_sum
    }
    if not amount_keys:
        return
    footer = _MetricRow(
        row_id="__metric_total__",
        record_id=-1,
        level=0,
        is_group=True,
        background=ui_colors.FOOTER_BG,
    )
    first_key = columns[0].key if columns else ""
    if first_key:
        from costflow.services.i18n import current_language

        footer.cells[first_key] = _ui_t_for_language(
            "status.current_filter_total", current_language()
        )
        footer.cell_bold.add(first_key)
        footer.cell_fg[first_key] = ui_colors.FOOTER_FG

    for key, value in metric_filtered_total_cells(rows, columns).items():
        if key in amount_keys:
            footer.cells[key] = value
            footer.cell_bold.add(key)
            footer.cell_fg[key] = ui_colors.FOOTER_FG
    rows.append(footer)


def metric_filtered_total_cells(rows: list, columns: list) -> dict[str, str]:
    """Return visible-scope totals for metric matrices and contract details."""

    totals: dict[str, str] = {}
    for column in columns:
        if (
            not bool(getattr(column, "is_amount", False))
            or bool(getattr(column, "is_percent", False))
            or bool(getattr(column, "no_footer_sum", False))
        ):
            continue
        value_rows = [
            row
            for row in rows
            if str(getattr(row, "row_id", "") or "") != "__metric_total__"
            and parse_amount_decimal((getattr(row, "cells", {}) or {}).get(column.key))
            is not None
        ]
        scope_rows = highest_visible_cost_code_rows(value_rows)
        parsed_values = [
            parse_amount_decimal((getattr(row, "cells", {}) or {}).get(column.key))
            for row in scope_rows
        ]
        parsed_values = [value for value in parsed_values if value is not None]
        if parsed_values:
            totals[column.key] = f"{sum(parsed_values):,.2f}"
    return totals


def build_building_matrix(
    per_project: dict,
    project_order: list[str],
    names_by_project: dict | None = None,
    desc_by_code: dict | None = None,
    code_list: list | None = None,
    areas_by_project: dict | None = None,
    combined_by_code: dict | None = None,
    project_meta: dict | None = None,
) -> MetricTable:
    """建面单方矩阵: 固定列[Cost Code, 科目中文描述] + 每项目 6 列。

    ``per_project`` = ``{project_id: area_unit_rates_for_project 输出}``
    (即 ``{code: {desc, budget, budget_per_building, budget_per_living, dynamic,
    dynamic_per_building, dynamic_per_living}}``)。一行一 Cost Code; 给 ``code_list``
    ([(code, level), …] 科目释义全表)则按它(含无数据码), 行底色按级别(同科目视角)。
    """
    names_by_project = names_by_project or {}
    desc_by_code = desc_by_code or {}
    combined_by_code = combined_by_code or {}
    project_order = _nonempty_projects(per_project, project_order)  # item#11 隐藏空项目组
    columns = [
        GridColumn("mx_code", "Cost Code", G_FIXED, width=160),
        GridColumn("mx_desc", "科目中文描述", G_FIXED, width=200),
    ]
    group_labels = {G_FIXED: ""}
    # 每项目 6 列: 预算/预算建面单方/预算生活面积单方/动态成本/动态建面单方/动态生活面积单方。
    per_proj_specs = [
        ("budget", "预算金额", "budget"),
        ("budget_per_building", "预算建面单方", "budget_per_building"),
        ("budget_per_living", "预算生活面积单方", "budget_per_living"),
        ("dynamic", "动态成本", "dynamic"),
        ("dynamic_per_building", "动态建面单方", "dynamic_per_building"),
        ("dynamic_per_living", "动态生活面积单方", "dynamic_per_living"),
    ]
    areas_by_project = areas_by_project or {}
    mid_labels: dict[str, tuple[str, str]] = {}
    for pid in project_order:
        grp = _proj_group(pid)
        group_labels[grp] = str(names_by_project.get(pid) or pid)
        info = areas_by_project.get(pid) or {}
        b_area = area_value(info, "建筑面积")
        l_area = area_value(info, "生活面积")
        b_txt = _fmt_num(b_area)
        l_txt = _fmt_num(l_area)
        for i, (suffix, label, _src) in enumerate(per_proj_specs):
            key = f"{pid}::{suffix}"
            columns.append(
                GridColumn(
                    key,
                    label,
                    grp,
                    is_amount=True,
                    align="right",
                    width=104,
                    # 条7: 只有绝对金额(预算/动态)进合计行; 单方比率相加无意义。
                    no_footer_sum=suffix not in ("budget", "dynamic"),
                )
            )
            # 中间行(Excel 式): 前 3 列归「建筑面积」、后 3 列归「生活面积」(各显其面积值, 合并)。
            if i < 3:
                mid_labels[key] = (b_txt, f"mid::{pid}::b")
            else:
                mid_labels[key] = (l_txt, f"mid::{pid}::l")
    rows: list[_MetricRow] = []
    for code, level in _code_rows(code_list, per_project, project_order):
        code_display = format_cost_code_display(
            code,
            descriptions_by_code=combined_by_code,
        )
        cells = {
            # item6(第二验收批): Code 列显 combined「code␠英文描述」, 与科目视角完全一致(不再只显数字码)。
            "mx_code": code_display.text,
            "mx_desc": _desc_for(code, per_project, project_order, desc_by_code),
        }
        for pid in project_order:
            rec = (per_project.get(pid) or {}).get(code) or {}
            for suffix, _label, src in per_proj_specs:
                cells[f"{pid}::{suffix}"] = _fmt_num(rec.get(src))
        brow = _MetricRow(
            row_id=f"mx-build-{code}",
            record_id=-1,
            level=0,
            cells=cells,
            cost_code_level=level,
            background=_level_bg(level),
        )
        brow.raw_cells["cost_code"] = code  # 裸码(mx_code 现显 combined, 编辑/定位仍用裸码)
        if code_display.unmatched:
            brow.cell_backgrounds["mx_code"] = ui_colors.RECOGNITION_UNMATCHED
        rows.append(brow)
    _append_metric_total(rows, columns)  # 条7: 尾部固定合计行
    return MetricTable(
        columns=columns,
        rows=rows,
        group_labels=group_labels,
        mid_labels=mid_labels,
        project_meta=project_meta or {},
    )


def build_benchmark_matrix(
    per_project_amounts: dict,
    areas_by_project: dict,
    project_order: list[str],
    benchmark_by_code: dict | None = None,
    default_benchmark: str = "building_area",
    names_by_project: dict | None = None,
    desc_by_code: dict | None = None,
    code_list: list | None = None,
    combined_by_code: dict | None = None,
    project_meta: dict | None = None,
) -> MetricTable:
    """基准单方矩阵: 固定列[Cost Code, 科目中文描述, 基准指标] + 每项目 5 列。

    基准指标逐行(逐码)可选(owner 决策 16); 同一行所有项目列用该码选定的基准面积类型。
    ``per_project_amounts`` = ``{project_id: {code: {budget, dynamic, desc}}}``(科目口径原始金额);
    ``areas_by_project`` = ``{project_id: project_info_values}``; ``benchmark_by_code`` = ``{code: 面积类型}``。
    每项目 5 列 = 基准工程量/预算金额/预算基准单方/动态成本/动态基准单方。
    """
    benchmark_by_code = benchmark_by_code or {}
    names_by_project = names_by_project or {}
    desc_by_code = desc_by_code or {}
    combined_by_code = combined_by_code or {}
    project_order = _nonempty_projects(per_project_amounts, project_order)  # item#11 隐藏空项目组
    columns = [
        GridColumn("mx_code", "Cost Code", G_FIXED, width=160),
        GridColumn("mx_desc", "科目中文描述", G_FIXED, width=180),
        GridColumn(
            "mx_benchmark", "基准指标", G_FIXED, editable=True, dropdown="area_type", width=110
        ),
    ]
    group_labels = {G_FIXED: ""}
    per_proj_specs = ["qty", "budget", "budget_per_benchmark", "dynamic", "dynamic_per_benchmark"]
    per_proj_labels = ["基准工程量", "预算金额", "预算基准单方", "动态成本", "动态基准单方"]
    for pid in project_order:
        grp = _proj_group(pid)
        group_labels[grp] = str(names_by_project.get(pid) or pid)
        for suffix, label in zip(per_proj_specs, per_proj_labels, strict=True):
            columns.append(
                GridColumn(
                    f"{pid}::{suffix}",
                    label,
                    grp,
                    is_amount=True,
                    align="right",
                    width=104,
                    # 条7: 只合计绝对金额(预算/动态); 基准工程量(各码同值)与单方比率不求和。
                    no_footer_sum=suffix not in ("budget", "dynamic"),
                )
            )
    rows: list[_MetricRow] = []
    for code, level in _code_rows(code_list, per_project_amounts, project_order):
        benchmark = str(benchmark_by_code.get(code) or default_benchmark)
        code_display = format_cost_code_display(
            code,
            descriptions_by_code=combined_by_code,
        )
        cells = {
            # item6: Code 列显 combined(与科目视角一致); 裸码存 raw_cells 供基准指标编辑回写定位。
            "mx_code": code_display.text,
            "mx_desc": _desc_for(code, per_project_amounts, project_order, desc_by_code),
            "mx_benchmark": benchmark,
        }
        for pid in project_order:
            amt = (per_project_amounts.get(pid) or {}).get(code) or {}
            budget = amt.get("budget", 0.0) or 0.0
            dynamic = amt.get("dynamic", 0.0) or 0.0
            qty = area_value(areas_by_project.get(pid) or {}, benchmark)
            cells[f"{pid}::qty"] = _fmt_num(qty)
            cells[f"{pid}::budget"] = _fmt_num(budget)
            cells[f"{pid}::budget_per_benchmark"] = _fmt_num(compute_area_metric(budget, qty).value)
            cells[f"{pid}::dynamic"] = _fmt_num(dynamic)
            cells[f"{pid}::dynamic_per_benchmark"] = _fmt_num(
                compute_area_metric(dynamic, qty).value
            )
        row = _MetricRow(
            row_id=f"mx-bench-{code}",
            record_id=-1,
            level=0,
            cells=cells,
            cost_code_level=level,
            background=_level_bg(level),
        )
        row.raw_cells["cost_code"] = code  # 裸码: 基准指标编辑回写按裸码定位(mx_code 已显 combined)
        if code_display.unmatched:
            row.cell_backgrounds["mx_code"] = ui_colors.RECOGNITION_UNMATCHED
        row.editable_override.add("mx_benchmark")
        rows.append(row)
    _append_metric_total(rows, columns)  # 条7: 尾部固定合计行
    return MetricTable(
        columns=columns,
        rows=rows,
        group_labels=group_labels,
        project_meta=project_meta or {},
    )


def visible_measure_keys(columns, mode: str) -> set:
    """按「预算 / 动态 / 全部」模式返回应显示的列 key 集合(owner 2026-06-12 验收答复② 列切换)。

    - 固定列(Cost Code/科目中文描述/基准指标, ``group_id == G_FIXED``)恒显;
    - 基准工程量(基准单方的 ``::qty``)恒显——预算/动态两侧都要;
    - 预算列(key 含 ``budget``)仅在 全部 / 预算 模式;
    - 动态列(key 含 ``dynamic``)仅在 全部 / 动态 模式。
    建面单方: 预算=预算金额+预算建面单方+预算生活单方; 动态=动态成本+动态建面单方+动态生活单方。
    基准单方: 预算=基准工程量+预算金额+预算基准单方; 动态=基准工程量+动态成本+动态基准单方。
    ``mode`` ∈ {"all","budget","dynamic"}(非法值退 "all")。纯函数。"""
    mode = mode if mode in ("all", "budget", "dynamic") else "all"
    keys: set = set()
    for c in columns:
        key = c.key
        if c.group_id == G_FIXED:
            keys.add(key)
            continue
        suffix = key.split("::", 1)[1] if "::" in key else key
        if suffix == "qty":  # 基准工程量: 预算/动态都要(分母)
            keys.add(key)
            continue
        is_budget = "budget" in suffix
        is_dynamic = "dynamic" in suffix
        if mode == "all" or (mode == "budget" and is_budget) or (mode == "dynamic" and is_dynamic):
            keys.add(key)
    return keys


# 合同单方竖表 14 列: (key, label, 是否金额, 是否可编辑)。
_CONTRACT_COLS = [
    ("mc_seq", "序号", False, False),
    ("mc_scope", "合同范围", False, False),
    ("mc_code", "对应Cost Code", False, False),
    ("mc_desc", "科目中文描述", False, False),
    ("mc_amount", "合同拆分Cost Code金额", True, False),
    ("mc_per_building", "建面单方", True, False),
    ("mc_per_living", "生活面积单方", True, False),
    ("mc_per_benchmark", "其他指标单方", True, False),
    ("mc_benchmark", "指标名称", False, True),
    ("mc_project", "项目名称", False, False),
    ("mc_building", "建筑面积", True, False),
    ("mc_living", "生活面积", True, False),
    ("mc_vendor", "供应商单位", False, False),
    ("mc_signed", "签约报价时间", False, False),
    ("mc_remark", "备注", False, False),
]


def build_contract_table(contract_rows: list) -> MetricTable:
    """合同单方竖表: 一行 = 一个(合同 × 项目)。

    ``contract_rows`` = ``indicator_views.contract_unit_rates`` 输出。备注/指标名称列可编辑
    (供与合同台账双向同步 + 基准指标改选)。行带 contract_id/project_id 于 raw_cells 供回写定位。
    """
    columns = []
    for key, label, is_amt, editable in _CONTRACT_COLS:
        columns.append(
            GridColumn(
                key,
                label,
                G_CONTRACT,
                editable=editable,
                is_amount=is_amt,
                # 条7: 只「合同拆分Cost Code金额」进合计; 单方比率与各行面积(同项目重复)不求和。
                no_footer_sum=is_amt and key != "mc_amount",
                align="right" if is_amt else "left",
                dropdown="area_type" if key == "mc_benchmark" else None,
                width=130 if key in ("mc_scope", "mc_amount") else 100,
            )
        )
    rows: list[_MetricRow] = []
    for i, r in enumerate(contract_rows or []):
        cells = {
            "mc_seq": str(i + 1),
            "mc_scope": str(r.get("contract_name") or ""),
            "mc_code": str(r.get("cost_code_label") or ""),
            "mc_desc": str(r.get("desc_label") or ""),
            "mc_amount": _fmt_num(r.get("amount")),
            "mc_per_building": _fmt_num(r.get("amount_per_building")),
            "mc_per_living": _fmt_num(r.get("amount_per_living")),
            "mc_per_benchmark": _fmt_num(r.get("amount_per_benchmark")),
            "mc_benchmark": str(r.get("benchmark") or ""),
            "mc_project": str(r.get("project_name") or ""),
            "mc_building": _fmt_num(r.get("building_area")),
            "mc_living": _fmt_num(r.get("living_area")),
            "mc_vendor": str(r.get("vendor_name") or ""),
            "mc_signed": str(r.get("signed_date") or ""),
            "mc_remark": str(r.get("remark") or ""),
        }
        cid = str(r.get("contract_id") or "")
        pid = str(r.get("project_id") or "")
        contract_ids = [str(x) for x in (r.get("contract_ids") or []) if str(x or "")]
        metric_key = str(r.get("metric_key") or f"{pid}|{r.get('cost_code') or ''}")
        row = _MetricRow(
            row_id=f"mc-{metric_key}-{i}",
            record_id=-1,
            level=0,
            cells=cells,
        )
        if cells["mc_code"] and not bool(r.get("cost_code_matched")):
            row.cell_backgrounds["mc_code"] = ui_colors.RECOGNITION_UNMATCHED
        row.raw_cells.update(
            {
                "contract_id": cid,
                "contract_ids": contract_ids,
                "metric_key": metric_key,
                "project_id": pid,
                "cost_code": str(r.get("cost_code") or ""),
                "contract_code_filter_key": (
                    f"{r.get('cost_code') or ''}|{r.get('desc_label') or ''}"
                ),
                "view_key": "metrics_contract",
            }
        )
        row.editable_override.add("mc_benchmark")
        if len(contract_ids) <= 1:
            row.editable_override.add("mc_remark")
        rows.append(row)
    _append_metric_total(rows, columns)  # 条7: 尾部固定合计行(只合计合同拆分金额)
    return MetricTable(columns=columns, rows=rows, group_labels={G_CONTRACT: ""})
