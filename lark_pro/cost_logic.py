"""Shared cost-calculation rules for analysis views.

The functions in this module deliberately keep each business rule separate:
classification, signed-contract detection, and metric division are not folded
into one opaque calculation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple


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
