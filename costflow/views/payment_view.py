"""付款视角(需求1)的列/行构建 —— 大改造III C1b。

把 ``services.payment_timeline.MonthlyPaymentTimeline`` 整理成网格列(静态列 + 按项目时间轴的
动态月份列)与逐 Cost Code 行。月份列是**运行时列**(随项目时间轴变化), 由控制器以矩阵模式注入;
预算/动态成本两列(需走科目视角口径的刷新管线汇总)在控制器接线步骤补充, 本模块先出 Cost Code/
描述/累计已付款 + 各月列, 纯数据、可单测。
"""

from __future__ import annotations

from .. import ui_colors
from ..cost_rollup import budget_leaf_codes, hierarchy_rollup
from ..services.outline import classify_cost_code_level
from ..services.payment_timeline import MonthlyPaymentTimeline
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


def _fmt_amount(x: float) -> str:
    """金额显示: 0/空 → 空串(稀疏表更干净), 否则千分位两位小数。"""
    try:
        v = float(x or 0.0)
    except (TypeError, ValueError):
        return ""
    return f"{v:,.2f}" if v else ""


def month_column_key(month: str) -> str:
    return f"pay_m_{month}"


def build_payment_columns(months: list[str]) -> list[GridColumn]:
    """静态信息列(含预算/动态成本, 走科目口径) + 每个月一列(动态)。"""
    cols = [
        GridColumn("pay_code", "Cost Code", G_PAY_INFO, width=170),
        GridColumn("pay_desc", "科目中文描述", G_PAY_INFO, width=200),
        GridColumn("pay_budget", "预算金额", G_PAY_INFO, is_amount=True, align="right", width=110),
        GridColumn("pay_dynamic", "动态成本", G_PAY_INFO, is_amount=True, align="right", width=110),
        # G2(owner 2026-06-18): 预算超支 = 动态成本 − 预算金额(带符号)。
        GridColumn(
            "pay_overrun", "预算超支", G_PAY_INFO, is_amount=True, align="right", width=110
        ),
        GridColumn("pay_paid", "累计已付款", G_PAY_INFO, is_amount=True, align="right", width=110),
    ]
    for m in months:
        cols.append(
            GridColumn(month_column_key(m), m, G_PAY_MONTH, is_amount=True, align="right", width=88)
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
) -> list[GridRow]:
    """逐 Cost Code 一行 + **科目层级折叠树**(L1/L2/L3 父子小计) + 底部合计行。条18。

    付款视角原先是扁平叶子表(owner 反馈「科目展示不对、缺合计行」)。改为像科目视角:
    - 月份列 / 累计已付款 / 动态成本 按 Cost Code 层级**纯求和**卷出父级小计
      (复用 ``cost_rollup.hierarchy_rollup``, 各列独立、不双计); 父级行(层级小计)自动出现,
      即便本期父级无自身付款。
    - **预算金额保持 own 不卷**(owner 锁定「预算不参与层级汇总」, 与科目视角父级行同口径)。
    - 行带 ``cost_code_level`` 供 widget 左上角「行」折叠; Code 列按层级缩进显出树形。
    - 末行 = 合计行(``cost_code_level=0`` 永不参与折叠): 各月/已付款/动态 = Σ 各码 own;
      预算 = 叶子去重和(``budget_leaf_codes``, 防父子小计双计)。

    ``amounts_by_code`` = ``subject_amounts_by_code`` 该项目输出(``{code:{budget,dynamic,desc}}``),
    给预算/动态两列(科目视角口径, 跨视图一致); 缺省则两列空。
    """
    desc_by_code = desc_by_code or {}
    amounts_by_code = amounts_by_code or {}
    combined_by_code = combined_by_code or {}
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

    def _desc(code: str) -> str:
        return desc_by_code.get(code, "") or str(
            (amounts_by_code.get(code) or {}).get("desc") or ""
        )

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
        cells = {
            # item6: Code 列显 combined(code␠英文描述), 与科目视角一致(不再只显数字码)。
            "pay_code": indent + combined_by_code.get(code, code),
            "pay_desc": _desc(code),
            "pay_budget": _fmt_amount(budget_own.get(code, 0.0)),  # own, 不卷
            "pay_dynamic": _fmt_amount(vals.get(DYN, 0.0)),
            "pay_overrun": _fmt_amount(vals.get(DYN, 0.0) - budget_own.get(code, 0.0)),  # G2
            "pay_paid": _fmt_amount(vals.get(PAID, 0.0)),
        }
        for m in months:
            cells[month_column_key(m)] = _fmt_amount(vals.get(month_column_key(m), 0.0))
        rows.append(
            GridRow(
                row_id=f"pay-{timeline.project_id}-{code}",
                record_id=-1,
                level=0,
                cells=cells,
                cost_code_level=lvl,
                # 与科目视角一致: 按 Cost Code 层级上清爽底色(L1深/L2中/L3浅, 共享调色板)。
                background=ui_colors.COST_CODE_LEVEL_BG.get(lvl, "#FFFFFF"),
            )
        )
    if rows:  # 底部合计行(永不折叠): 各列 Σ own; 预算叶子去重和。
        leaves = budget_leaf_codes(budget_own)
        # #7(owner 2026-06-18, 560 报障: 付款动态≠科目): ①合计预算优先用**项目预算工作簿合计**
        # (budget_total, 与科目 footer 同一权威锚, 由控制层传入); 缺省退回叶子去重和——否则非标/归并
        # 预算项目 Σ叶子 ≠ Excel 合计, 付款动态与科目对不上。②合计动态原为 Σ各码 max(已发生,预算)(逐码
        # 取大相加, 系统性偏大), 改为**总额级** = 已发生总 + max(0, 预算总−已发生总) = max(已发生总, 预算总),
        # 与科目/费用类别合计行(presenter.build_footer_row)同一算法 → 同项目付款动态与科目完全一致。
        # 已发生总 = 范围级承诺口径(incurred_total, 与状态栏/科目 footer 同源, owner 2026-06-20 P1 唯一
        # 口径)优先; 缺省退回 Σ各码 own 已发生(amounts_by_code[c]["incurred"])。逐码相加会漏未识别码、
        # 合同跨码时虚高, 故合计直接锚定整项目桶 → 付款合计与科目/费用类别/状态栏字面一致。
        _tot_budget = (
            budget_total if budget_total is not None else sum(budget_own[c] for c in leaves)
        )
        _tot_incurred = (
            incurred_total
            if incurred_total is not None
            else sum(float((amounts_by_code.get(c) or {}).get("incurred") or 0.0) for c in own)
        )
        _tot_dynamic = _tot_incurred + max(0.0, _tot_budget - _tot_incurred)
        total_cells = {
            "pay_code": "合计",
            "pay_desc": "",
            "pay_budget": _fmt_amount(_tot_budget),
            "pay_dynamic": _fmt_amount(_tot_dynamic),
            # G2: 合计 预算超支 = 合计动态 − 合计预算(各自已去重, 不重复算)。
            "pay_overrun": _fmt_amount(_tot_dynamic - _tot_budget),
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
