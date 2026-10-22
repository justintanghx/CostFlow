"""付款视角(需求1)的列/行构建 —— 大改造III C1b。

把 ``services.payment_timeline.MonthlyPaymentTimeline`` 整理成网格列(静态列 + 按项目时间轴的
动态月份列)与逐 Cost Code 行。月份列是**运行时列**(随项目时间轴变化), 由控制器以矩阵模式注入;
预算/动态成本两列(需走科目视角口径的刷新管线汇总)在控制器接线步骤补充, 本模块先出 Cost Code/
描述/累计已付款 + 各月列, 纯数据、可单测。
"""

from __future__ import annotations

from costflow.services.i18n import t_for_language as _ui_t_for_language

from .. import ui_colors
from ..constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from ..cost_rollup import (
    budget_frontier_codes,
    code_ancestors,
    code_level,
    hierarchy_rollup,
)
from ..services.grid_amounts import (
    highest_visible_cost_code_rows,
    parse_amount_decimal,
)
from ..services.outline import classify_cost_code_level
from ..services.payment_timeline import MonthlyPaymentTimeline, period_label_for_language
from .grid import GridRow
from .grid_columns import GridColumn

# 付款视角列分组 id（矩阵模式下由控制器提供对应 GridGroup）。
G_PAY_INFO = "pay_info_band"  # Cost Code / 描述 / 累计已付款
G_PAY_MONTH = "pay_month_band"  # 按月支付额（动态）

# 底部「合计」行的 row_id 前缀(widget 据此加粗、永不折叠)。条18。
PAYMENT_TOTAL_ROW_PREFIX = "__pay_total__"


def is_payment_total_row(row: GridRow) -> bool:
    """该行是否付款视角底部合计行(供 widget 加粗渲染)。条18。"""
    return str(getattr(row, "row_id", "") or "").startswith(PAYMENT_TOTAL_ROW_PREFIX)


def payment_filtered_total_cells(
    rows: list[GridRow], columns: list[GridColumn]
) -> dict[str, str]:
    """Aggregate the currently visible payment scopes without hierarchy overlap."""

    scope_rows = highest_visible_cost_code_rows(rows)
    totals: dict[str, str] = {}
    for column in columns:
        if not bool(getattr(column, "is_amount", False)):
            continue
        value = 0
        has_value = False
        for row in scope_rows:
            parsed = parse_amount_decimal((getattr(row, "cells", {}) or {}).get(column.key))
            if parsed is None:
                continue
            value += parsed
            has_value = True
        totals[column.key] = _fmt_amount(value) if has_value else ""
    return totals


def _fmt_amount(x: float) -> str:
    """金额显示: 0/空 → 空串(稀疏表更干净), 否则千分位两位小数。"""
    try:
        v = float(x or 0.0)
    except (TypeError, ValueError):
        return ""
    return f"{v:,.2f}" if v else ""


def month_column_key(month: str) -> str:
    return f"pay_m_{month}"


def payment_column_title_for_language(column: GridColumn, language: str) -> str:
    """Translate a static payment column by key; preserve dynamic months."""

    if str(column.key).startswith("pay_m_"):
        return str(column.label)
    from costflow.services.i18n import t_for_language

    return t_for_language(
        f"wd.payment.column.{column.key}", language, str(column.label)
    )


def build_payment_columns(
    months: list[str], language: str | None = None, granularity: str = "month"
) -> list[GridColumn]:
    """静态信息列(含预算/动态成本, 走科目口径) + 每个月一列(动态)。"""
    cols = [
        GridColumn("pay_code", "Cost Code", G_PAY_INFO, width=170),
        GridColumn("pay_desc", "科目中文描述", G_PAY_INFO, width=200),
        GridColumn("pay_budget", "预算金额", G_PAY_INFO, is_amount=True, align="right", width=110),
        GridColumn("pay_dynamic", "动态成本", G_PAY_INFO, is_amount=True, align="right", width=110),
        # owner 2026-06-24 大改造: 预算超支 = 严格 动态 > 预算 时显, 否则空白; 父级 = Σ 叶子(从科目口径)。
        GridColumn("pay_overrun", "预算超支", G_PAY_INFO, is_amount=True, align="right", width=110),
        # owner 2026-06-24 大改造规则 6: 新增「预算结余」列, 严格 预算 > 动态 时显; 父级 = Σ 叶子。
        GridColumn("pay_surplus", "预算结余", G_PAY_INFO, is_amount=True, align="right", width=110),
        GridColumn("pay_paid", "累计已付款", G_PAY_INFO, is_amount=True, align="right", width=110),
    ]
    if language is None:
        from costflow.services.i18n import current_language

        language = current_language()
    for m in months:
        cols.append(
            GridColumn(
                month_column_key(m),
                period_label_for_language(m, granularity, language),
                G_PAY_MONTH,
                is_amount=True,
                align="right",
                width=88,
            )
        )
    return cols


def build_payment_rows(
    timeline: MonthlyPaymentTimeline,
    desc_by_code: dict[str, str] | None = None,
    amounts_by_code: dict[str, dict] | None = None,
    combined_by_code: dict[str, str] | None = None,
    all_codes: list[str] | None = None,
    budget_total: float | None = None,
    incurred_total: float | None = None,
    language: str | None = None,
) -> list[GridRow]:
    """逐 Cost Code 一行 + **科目层级折叠树**(L1/L2/L3 父子小计) + 底部合计行。条18。

    付款视角原先是扁平叶子表(owner 反馈「科目展示不对、缺合计行」)。改为像科目视角:
    - 月份列 / 累计已付款 / 动态成本 按 Cost Code 层级**纯求和**卷出父级小计
      (复用 ``cost_rollup.hierarchy_rollup``, 各列独立、不双计); 父级行(层级小计)自动出现,
      即便本期父级无自身付款。
    - **预算金额保持 own 不卷**(owner 锁定「预算不参与层级汇总」, 与科目视角父级行同口径)。
    - 行带 ``cost_code_level`` 供 widget 左上角「行」折叠; Code 列按层级缩进显出树形。
    - 末行 = 合计行(``cost_code_level=0`` 永不参与折叠): 各月/已付款/动态 = Σ 各码 own;
      预算优先用来源项目汇总；缺汇总时只作非重叠范围检查，不把父子相加。

    ``amounts_by_code`` = ``subject_amounts_by_code`` 该项目输出(``{code:{budget,dynamic,desc}}``),
    给预算/动态两列(科目视角口径, 跨视图一致); 缺省则两列空。
    """
    desc_by_code = desc_by_code or {}
    amounts_by_code = amounts_by_code or {}
    combined_by_code = combined_by_code or {}
    from costflow.services.i18n import current_language

    lang = language or current_language()
    months = list(timeline.months)
    mkeys = [month_column_key(m) for m in months]
    PAID, DYN = "__paid", "__dynamic"

    # 每码「自己的」可卷列(月份 + 累计已付款 + 动态成本); 预算单独保留 own(不卷)。只有真有付款/
    # 动态/预算的码才进树(避免把字典里成百上千的空叶子全灌进来)。
    own: dict[str, dict[str, float]] = {}
    for code, mmap in (timeline.by_code or {}).items():
        d = own.setdefault(str(code), {})
        for m in months:
            d[month_column_key(m)] = float((mmap or {}).get(m, 0.0) or 0.0)
        d[PAID] = float(timeline.code_total.get(code, 0.0) or 0.0)
    for code, amt in amounts_by_code.items():
        dyn = float((amt or {}).get("dynamic") or 0.0)
        bud = float((amt or {}).get("budget") or 0.0)
        if dyn or bud or str(code) in own:
            own.setdefault(str(code), {})[DYN] = dyn
    budget_own = {
        code: float((amounts_by_code.get(code) or {}).get("budget") or 0.0) for code in own
    }

    rolled = hierarchy_rollup(own, columns=mkeys + [PAID, DYN])  # 含父级(祖先)层级小计行

    # 动态成本直接取科目视角的层级 display 事实，本视角不自行卷动；超支/结余
    # 只在一级科目显示。父级集合仍留作合计行的已发生去重。
    _parent_set: set[str] = set()
    for _c in own:
        for _anc in code_ancestors(_c):
            _parent_set.add(_anc)

    def _desc(code: str) -> str:
        return desc_by_code.get(code, "") or str(
            (amounts_by_code.get(code) or {}).get("desc") or ""
        )

    def _code_display(code: str) -> tuple[str, bool]:
        """Return the canonical visible code and whether English source data exists."""

        candidate = str(combined_by_code.get(code) or "").strip()
        if not candidate:
            return code, False
        english = (
            candidate[len(code) :].strip()
            if candidate == code or candidate.startswith(f"{code} ")
            else candidate
        )
        has_english = bool(
            english and any(ch.isascii() and ch.isalpha() for ch in english)
        )
        return (f"{code} {english}" if has_english else code), has_english

    # owner 2026-06-15: 与科目视角口径一致 —— 排**整套科目释义**(all_codes, 字典顺序), 没金额的码也
    # 显示(空); 字典里没有的码(非标/未识别)按码序接在后面(= 科目视角 iter_order)。all_codes 缺省时
    # 退回旧行为(只排有数据的码), 保证纯函数单测/无字典场景不破。
    if all_codes:
        dict_order = [str(c) for c in all_codes]
        dict_set = set(dict_order)
        iter_codes = dict_order + sorted(c for c in rolled if c not in dict_set)
    else:
        iter_codes = sorted(rolled)  # 码零填充 → 字典序即层级树序(父先于子)
    rows: list[GridRow] = []
    for code in iter_codes:
        vals = rolled.get(code, {})
        lvl = classify_cost_code_level(code)
        indent = "  " * (lvl - 1) if lvl > 1 else ""  # 按层级缩进显出树形
        _ainfo = amounts_by_code.get(code, {}) if amounts_by_code else {}
        _row_budget = (
            _ainfo.get("budget_display")
            if lvl in {1, 2, 3} and "budget_display" in _ainfo
            else budget_own.get(code, 0.0)
        )
        _ovr_disp = _ainfo.get("overrun_display") if lvl in {1, 2} else None
        _sur_disp = _ainfo.get("surplus_display") if lvl in {1, 2} else None
        if code == UNCATEGORIZED_COST_CODE_BUCKET_ID:
            code_display = _ui_t_for_language("bucket.cost_code.uncategorized", lang)
            code_matched = True
        else:
            code_display, code_matched = _code_display(code)
        cells = {
            # item6: Code 列显 combined(code␠英文描述), 与科目视角一致(不再只显数字码)。
            "pay_code": indent + code_display,
            "pay_desc": _desc(code),
            # L1/L2/L3 都显示科目视角已经算好的本级范围预算；各级范围
            # 相互重叠，因此底部合计仍只取 L1 一次。
            "pay_budget": _fmt_amount(_row_budget),
            # 动态取层级口径；超支/结余仅一级显示。
            "pay_dynamic": _fmt_amount(_ainfo.get("dynamic_display", 0.0)),
            "pay_overrun": _fmt_amount(_ovr_disp) if _ovr_disp is not None else "",
            "pay_surplus": _fmt_amount(_sur_disp) if _sur_disp is not None else "",
            "pay_paid": _fmt_amount(vals.get(PAID, 0.0)),
        }
        for m in months:
            cells[month_column_key(m)] = _fmt_amount(vals.get(month_column_key(m), 0.0))
        row = GridRow(
            row_id=f"pay-{timeline.project_id}-{code}",
            record_id=-1,
            level=0,
            cells=cells,
            cost_code_level=lvl,
            # 与科目视角一致: 按 Cost Code 层级上清爽底色(L1深/L2中/L3浅, 共享调色板)。
            background=ui_colors.COST_CODE_LEVEL_BG.get(lvl, "#FFFFFF"),
            raw_cells={"cost_code": code},
        )
        if code and not code_matched:
            row.cell_backgrounds["pay_code"] = ui_colors.RECOGNITION_UNMATCHED
        rows.append(row)
    if rows:  # 底部合计行(永不折叠): 各列 Σ own; 预算叶子去重和。
        leaves = budget_frontier_codes(
            code for code, values in (amounts_by_code or {}).items()
            if values.get("has_budget", bool(budget_own.get(code)))
        )
        # owner 2026-06-24 大改造: 旧 #7 总额级 max(已发生总, 预算总) 退役。新铁律: 合计 = Σ 叶子 own。
        # 已发生/动态 = Σ 叶子 own(amounts_by_code); 预算 = budget_leaf_codes 去重和(或 Excel 锚 budget_total)。
        # 超支/结余 = Σ 叶子 own (None-aware: 全 None 显空白)。owner 默许合计可能 != max(已发生,预算)。
        _tot_budget = (
            budget_total if budget_total is not None else sum(budget_own[c] for c in leaves)
        )
        # 合计已发生 = Σ 各码 own 已发生(各码不重叠, 含挂在二级/一级的 own; 不排父级——own 本身去重了)。
        _tot_incurred = (
            float(incurred_total)
            if incurred_total is not None
            else sum(
                float((_a or {}).get("incurred") or 0.0)
                for _a in (amounts_by_code or {}).values()
            )
        )
        # Consume the current financial contract's L1 footer facts without
        # recalculating their upstream hierarchy in the payment view.
        _tot_un = _tot_ovr = _tot_sur = 0.0
        _tot_un_has = _tot_ovr_has = _tot_sur_has = False
        for _c, _ai in (amounts_by_code or {}).items():
            _lvl = code_level(_c)
            if _lvl != 1:
                continue
            _u, _o, _s = (
                _ai.get("unincurred_display"),
                _ai.get("overrun_display"),
                _ai.get("surplus_display"),
            )
            if _u is not None:
                _tot_un += float(_u)
                _tot_un_has = True
            if _o is not None:
                _tot_ovr += float(_o)
                _tot_ovr_has = True
            if _s is not None:
                _tot_sur += float(_s)
                _tot_sur_has = True
        _tot_dynamic = round(_tot_incurred + _tot_un, 2)
        total_cells = {
            "pay_code": _ui_t_for_language("grid.column.collapsed_total", lang),
            "pay_desc": "",
            "pay_budget": _fmt_amount(_tot_budget),
            "pay_dynamic": _fmt_amount(_tot_dynamic),
            "pay_overrun": _fmt_amount(_tot_ovr) if _tot_ovr_has else "",
            "pay_surplus": _fmt_amount(_tot_sur) if _tot_sur_has else "",
            "pay_paid": _fmt_amount(sum(d.get(PAID, 0.0) for d in own.values())),
        }
        for mk in mkeys:
            total_cells[mk] = _fmt_amount(sum(d.get(mk, 0.0) for d in own.values()))
        rows.append(
            GridRow(
                row_id=f"{PAYMENT_TOTAL_ROW_PREFIX}{timeline.project_id}",
                record_id=-1,
                level=0,
                cells=total_cells,
                cost_code_level=0,
            )
        )
    return rows
