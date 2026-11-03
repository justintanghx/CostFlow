"""Cost summary presentation only; authoritative values remain untouched."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

SUMMARY_NUMBER_KEYS = frozenset({
    "summary_area", "summary_budget_amount", "summary_budget_unit_metric",
    "summary_dynamic_cost", "summary_dynamic_unit_metric", "summary_incurred_cost",
    "summary_pending_cost", "summary_budget_overrun", "summary_budget_surplus",
    "summary_paid_amount", "summary_remaining_payment", "summary_area_unit_cost",
})
SUMMARY_EXCEL_FORMAT = '[>=0.005]#,##0.00;[<=-0.005]-#,##0.00;0.00'


def summary_decimal(value):
    """Parse a display/raw numeric value without converting a missing cell to zero."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().replace(",", "").replace("$", "")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def summary_number_text(value):
    """Group thousands and show two decimals, including area and unit-area cost."""
    number = summary_decimal(value)
    if number is None:
        return "" if value is None else str(value)
    # Excel uses half-away-from-zero for its two-decimal number format.
    with localcontext() as context:
        context.rounding = ROUND_HALF_UP
        rendered = f"{number:,.2f}"
    return "0.00" if rendered == "-0.00" else rendered


def summary_export_value(row, key, display):
    """Keep intentionally blank cells blank; export full numeric facts with a style."""
    if display is None or not str(display).strip():
        return None
    number = summary_decimal(row.raw_cells.get(key)) if row is not None else None
    if number is not None:
        return number
    parsed = summary_decimal(display)
    return parsed if parsed is not None else display
