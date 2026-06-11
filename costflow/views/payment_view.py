"""付款视角(需求1)的列/行构建 —— 大改造III C1b。

把 ``services.payment_timeline.MonthlyPaymentTimeline`` 整理成网格列(静态列 + 按项目时间轴的
动态月份列)与逐 Cost Code 行。月份列是**运行时列**(随项目时间轴变化), 由控制器以矩阵模式注入;
预算/动态成本两列(需走科目视角口径的刷新管线汇总)在控制器接线步骤补充, 本模块先出 Cost Code/
描述/累计已付款 + 各月列, 纯数据、可单测。
"""

from __future__ import annotations

from ..services.outline import classify_cost_code_level
from ..services.payment_timeline import MonthlyPaymentTimeline
from .grid import GridRow
from .grid_columns import GridColumn

# 付款视角列分组 id（矩阵模式下由控制器提供对应 GridGroup）。
G_PAY_INFO = "pay_info_band"  # Cost Code / 描述 / 累计已付款
G_PAY_MONTH = "pay_month_band"  # 按月支付额（动态）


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
) -> list[GridRow]:
    """逐 Cost Code 一行: Cost Code / 描述 / 预算金额 / 动态成本 / 累计已付款 + 各月支付额。

    ``amounts_by_code`` = ``subject_amounts_by_code`` 该项目输出(``{code:{budget,dynamic,desc}}``),
    给预算/动态两列(科目视角口径, 跨视图一致); 缺省则两列空。行带 ``cost_code_level`` 以便复用 Excel
    式折叠; 按 Cost Code 升序稳定排列。
    """
    desc_by_code = desc_by_code or {}
    amounts_by_code = amounts_by_code or {}
    combined_by_code = combined_by_code or {}
    rows: list[GridRow] = []
    for code in sorted(timeline.by_code):
        amt = amounts_by_code.get(code) or {}
        cells = {
            # item6: Code 列显 combined(code␠英文描述), 与科目视角一致(不再只显数字码)。
            "pay_code": combined_by_code.get(code, code),
            "pay_desc": desc_by_code.get(code, "") or str(amt.get("desc") or ""),
            "pay_budget": _fmt_amount(amt.get("budget", 0.0)),
            "pay_dynamic": _fmt_amount(amt.get("dynamic", 0.0)),
            "pay_paid": _fmt_amount(timeline.code_total.get(code, 0.0)),
        }
        for month, amount in timeline.by_code[code].items():
            cells[month_column_key(month)] = _fmt_amount(amount)
        rows.append(
            GridRow(
                row_id=f"pay-{timeline.project_id}-{code}",
                record_id=-1,
                level=0,
                cells=cells,
                cost_code_level=classify_cost_code_level(code),
            )
        )
    return rows
