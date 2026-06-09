"""预算工作簿公式计算器回归 (owner bug 1/2/3 同一根因)。

无缓存的预算模板里, 合计公式 = 多个分项小计公式之和(=G8+G40+...), 而每个小计本身
又是公式。原 _SheetFormulaCalc 把解析器状态(_toks/_i)放实例上, 求值单元格引用时会
递归回调 _eval 冲掉外层 token 流 → 外层公式只算到第一个引用就提前结束, 合计塌成第一项
(常为 0)。这进而让 auto_summary_row 误把某分项小计当合计行, 连环导致预算总额错(bug1)、
合计行所在科目漏识别(bug2)、末尾非科目段继承上一码(bug3)。本测试守住计算器:
① 引用了公式格的求和必须完整(可重入); ② 空单元格在加减乘中按 0 计(Excel 语义);
③ 整格皆空仍留 None(显示空白, 不误显 0)。
"""

import openpyxl
from openpyxl.utils.cell import coordinate_to_tuple

from costflow.services.project_budget_workbook import _SheetFormulaCalc


def _calc(cells):
    wb = openpyxl.Workbook()
    ws = wb.active
    for coord, val in cells.items():
        ws[coord] = val
    # ws 同时作 data 与 form: 缓存查到的是公式串(以 '=' 开头)→ 强制走求值分支(模拟无缓存)。
    return _SheetFormulaCalc(ws, ws)


def _v(calc, coord):
    r, c = coordinate_to_tuple(coord)
    return calc.value(r, c)


def test_sum_referencing_formula_cells_is_reentrant():
    # A4 先引用公式格 A3, 再引用 A1/A2 —— 不可在第一个引用后提前结束。
    calc = _calc({"A1": 10, "A2": 20, "A3": "=A1+A2", "A4": "=A3+A1+A2"})
    assert _v(calc, "A3") == 30
    assert _v(calc, "A4") == 60  # 修复前 = 30 (只算到 A3)


def test_grand_total_of_section_subtotals():
    # 复刻真实 bug 形态: 合计 = 各分项小计(本身是公式)之和。
    calc = _calc({"A1": 100, "A2": 200, "B1": "=A1+A2", "C1": 300, "B2": "=C1", "B3": "=B1+B2"})
    assert _v(calc, "B1") == 300
    assert _v(calc, "B3") == 600  # 修复前 = 300 (只算到 B1)


def test_deep_nested_chain():
    calc = _calc({"A1": 1, "A2": 2, "A3": "=A1+A2", "A4": "=A3+A1", "A5": "=A4+A3+A2"})
    # A3=3, A4=4, A5=4+3+2=9
    assert _v(calc, "A5") == 9


def test_empty_operand_treated_as_zero_in_add():
    calc = _calc({"A1": 10, "A3": "=A1+A2"})  # A2 空
    assert _v(calc, "A3") == 10  # Excel: 10 + 空 = 10


def test_sum_range_skips_blanks():
    calc = _calc({"A1": 5, "A3": 7, "B1": "=SUM(A1:A3)"})  # A2 空
    assert _v(calc, "B1") == 12


def test_multiply_empty_is_zero():
    calc = _calc({"A1": 5, "B1": "=A1*A2"})  # A2 空
    assert _v(calc, "B1") == 0  # Excel: 5 * 空 = 0


def test_all_empty_stays_none_not_zero():
    calc = _calc({"A3": "=A1+A2"})  # A1/A2 皆空
    assert _v(calc, "A3") is None  # 整格为空 → 留空(不误显 0)
