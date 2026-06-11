"""指标分析(需求3)数据层 —— 大改造III C2。

各「单方」= 金额 ÷ 面积值; 金额走科目视角口径(presenter.subject_amounts_by_code), 面积走
cost_logic.area_value(owner 拍板的面积映射)。纯数据、可单测; 矩阵/竖表布局 + 控制器按项目 scoped
装配在后续步骤。
"""

from __future__ import annotations

from ..cost_logic import area_value, compute_area_metric


def area_unit_rates_for_project(code_amounts: dict, info_values: dict) -> dict:
    """单个项目「建面单方」逐码值: 预算/动态 + 建面单方(÷建筑面积) + 生活面积单方(÷生活面积)。

    ``code_amounts`` = ``{code: {budget, dynamic, desc, ...}}``(subject_amounts_by_code 输出, 已 scoped
    该项目); ``info_values`` = 该项目 project_info_values。返回 ``{code: {desc, budget,
    budget_per_building, budget_per_living, dynamic, dynamic_per_building, dynamic_per_living}}``。
    单方分母(面积)为 0/缺失时该单方为 None(不可算)。
    """
    building = area_value(info_values, "建筑面积")
    living = area_value(info_values, "生活面积")
    out: dict = {}
    for code, a in (code_amounts or {}).items():
        budget = a.get("budget", 0.0) or 0.0
        dynamic = a.get("dynamic", 0.0) or 0.0
        out[code] = {
            "desc": a.get("desc", ""),
            "budget": budget,
            "budget_per_building": compute_area_metric(budget, building).value,
            "budget_per_living": compute_area_metric(budget, living).value,
            "dynamic": dynamic,
            "dynamic_per_building": compute_area_metric(dynamic, building).value,
            "dynamic_per_living": compute_area_metric(dynamic, living).value,
        }
    return out


def benchmark_unit_rates_for_project(code_amounts: dict, info_values: dict, benchmark: str) -> dict:
    """单个项目「基准单方」逐码值(基准指标 = 用户选的面积类型, 基准工程量 = 该面积值)。

    返回 ``{code: {desc, benchmark_qty, budget, budget_per_benchmark, dynamic, dynamic_per_benchmark}}``。
    """
    qty = area_value(info_values, benchmark)
    out: dict = {}
    for code, a in (code_amounts or {}).items():
        budget = a.get("budget", 0.0) or 0.0
        dynamic = a.get("dynamic", 0.0) or 0.0
        out[code] = {
            "desc": a.get("desc", ""),
            "benchmark_qty": qty,
            "budget": budget,
            "budget_per_benchmark": compute_area_metric(budget, qty).value,
            "dynamic": dynamic,
            "dynamic_per_benchmark": compute_area_metric(dynamic, qty).value,
        }
    return out
