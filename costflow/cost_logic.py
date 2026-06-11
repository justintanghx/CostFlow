"""Shared cost-calculation rules for analysis views.

The functions in this module deliberately keep each business rule separate:
classification, signed-contract detection, and metric division are not folded
into one opaque calculation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple


FEE_LABOR = "人工费"
FEE_MATERIAL = "材料费"
FEE_SUBCONTRACTOR = "分包商费用"
FEE_OTHER = "其他费用"
FEE_CATEGORIES = (FEE_LABOR, FEE_MATERIAL, FEE_SUBCONTRACTOR, FEE_OTHER)

AREA_TYPES = (
    "总建筑面积",
    "生活面积",
    "车库面积",
    "屋面覆盖单层建筑面积",
    "屋面面积",
    "外墙面积",
    "内墙面积",
)

METRIC_MODE_UNIT_PRICE = "unit_price"
METRIC_MODE_AREA = "area"


@dataclass(frozen=True)
class MetricResult:
    value: Optional[float]
    reason: str = ""


def cost_code_tail(code: str) -> str:
    parts = str(code or "").strip().split("-")
    return parts[-1].strip() if parts else ""


def is_labor_cost_code(code: str, description: str) -> bool:
    return cost_code_tail(code) == "0010" and "labor" in str(description or "").casefold()


def is_material_cost_code(code: str, description: str) -> bool:
    return cost_code_tail(code) == "0020" and "material" in str(description or "").casefold()


def is_signed_contract_amount(amount) -> bool:
    try:
        return float(str(amount or "0").replace(",", "").strip() or 0.0) > 0
    except (TypeError, ValueError):
        return False


def classify_fee_category(scope_cost_code: str, code_description: str, signed_contract_amount=0.0) -> str:
    """Classify one Explanation-of-Scope Cost Code into a fee category.

    The input Cost Code must be the Cost Code from the scope workbook, not the
    payment split row. Contract classification wins because signed contract
    allocations represent subcontractor cost for that subject.
    """

    if is_signed_contract_amount(signed_contract_amount):
        return FEE_SUBCONTRACTOR
    if is_labor_cost_code(scope_cost_code, code_description):
        return FEE_LABOR
    if is_material_cost_code(scope_cost_code, code_description):
        return FEE_MATERIAL
    return FEE_OTHER


def _safe_denominator(value, label: str) -> Tuple[Optional[float], str]:
    try:
        number = float(str(value or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return None, f"{label}不是有效数字，无法计算指标。"
    if number == 0:
        return None, f"{label}为空或为 0，无法计算指标。"
    return number, ""


def compute_unit_price_metric(amount, quantity) -> MetricResult:
    denominator, reason = _safe_denominator(quantity, "工程量")
    if denominator is None:
        return MetricResult(None, reason)
    return MetricResult(float(amount or 0.0) / denominator)


def compute_area_metric(amount, area) -> MetricResult:
    denominator, reason = _safe_denominator(area, "面积")
    if denominator is None:
        return MetricResult(None, reason)
    return MetricResult(float(amount or 0.0) / denominator)


# 面积类型(中文)→ project_info_values 里的字段键(owner 2026-06-11 拍板)。
# 指标分析「建面/基准单方」+ 付款视角面积单方 据此取面积值, 与项目信息视角口径一致。
AREA_TYPE_FIELD: Dict[str, str] = {
    "建筑面积": "building_area",  # 主屋+ADU 面积求和
    "总建筑面积": "building_area",
    "生活面积": "living_area",  # 主屋+ADU Living 求和
    "一层建筑面积": "main_floor_1_area",
    "屋面覆盖单层建筑面积": "main_floor_1_area",
    "外墙面积": "exterior_wall_area",
    "内墙面积": "interior_wall_area",
    "地块面积": "plot_area",
    "车库面积": "garage_area",
    "屋面面积": "main_roof_area",
}


def area_value(info_values, area_type) -> Optional[float]:
    """从 ``project_info_values`` 输出里按面积类型(中文)取面积数值; 未知类型/无值返回 None。

    返回 0 表示该面积为 0(``compute_area_metric`` 会据此判定单方不可算)。供指标分析各「单方」复用。
    """
    field = AREA_TYPE_FIELD.get(str(area_type or "").strip())
    if not field or info_values is None:
        return None
    try:
        return float(str(info_values.get(field) or "0").replace(",", "").strip() or 0.0)
    except (TypeError, ValueError):
        return None
