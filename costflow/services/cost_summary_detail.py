"""Level-one cost comparison using published subject facts and project areas."""

from decimal import ROUND_HALF_UP, Decimal

FIELDS = ("csd_sequence", "csd_code", "csd_budget", "csd_cost", "csd_difference", "csd_rate",
          "csd_building_budget", "csd_building_cost", "csd_building_difference",
          "csd_living_budget", "csd_living_cost", "csd_living_difference")


def number(value):
    result = Decimal(str(value or 0))
    if not result.is_finite():
        raise ValueError("cost summary detail requires finite amounts")
    return result


def financial_values(budget, cost, building_area, living_area):
    budget, cost = (number(value).quantize(Decimal(".01"), rounding=ROUND_HALF_UP) for value in (budget, cost))
    difference = cost - budget
    values = {"csd_budget": float(budget), "csd_cost": float(cost), "csd_difference": float(difference),
              "csd_rate": float(difference / budget) if budget else None,
              "building_area": float(number(building_area)), "living_area": float(number(living_area))}
    for scope, area in (("building", number(building_area)), ("living", number(living_area))):
        for field, amount in (("budget", budget), ("cost", cost), ("difference", difference)):
            values[f"csd_{scope}_{field}"] = float(amount / area) if area > 0 else None
    return values


def summary_detail_totals(rows):
    """Recompute filtered totals and ratios from one project's published rows."""
    rows = list(rows)
    areas = {(number(row.get("building_area")), number(row.get("living_area"))) for row in rows}
    if len(areas) > 1:
        raise ValueError("cost summary detail rows have inconsistent project areas")
    return financial_values(
        sum(number(row.get("csd_budget")) for row in rows),
        sum(number(row.get("csd_cost")) for row in rows),
        *next(iter(areas), (0, 0)),
    )


def build_cost_summary_detail(scope, profile):
    totals = (scope["project_financial_rows"][0].get("values") or {})
    budget_total = number(totals["summary_budget_amount"])
    cost_total = number(totals["summary_dynamic_cost"])
    living = number(profile.get("main_living_area")) + number(profile.get("adu_living_area"))
    building = living + number(profile.get("main_garage_area")) + number(profile.get("adu_garage_area"))
    rows = []
    used_budget, used_cost = Decimal(0), Decimal(0)
    entries = sorted(((code, entry) for code, entry in scope["entries"].items() if int(entry.get("level") or 0) == 1),
                     key=lambda pair: (int(pair[1].get("sort_index") or 0), pair[0]))
    for code, entry in entries:
        fact = scope["facts"].get(code, {})
        budget, cost = number(fact.get("budget_amount")), number(fact.get("dynamic_amount"))
        used_budget += budget
        used_cost += cost
        values = {"csd_sequence": len(rows) + 1, "csd_code": code, "code_description": entry.get("description", ""),
                  "code_description_zh": entry.get("desc_zh", ""), **financial_values(budget, cost, building, living)}
        rows.append({"row_key": "summary-detail:" + code, "values": values})
    remaining = budget_total - used_budget, cost_total - used_cost
    if any(abs(value) >= Decimal(".01") for value in remaining):
        rows.append({"row_key": "summary-detail:unclassified", "values": {
            "csd_sequence": len(rows) + 1, "csd_code": "", "unclassified": True,
            **financial_values(*remaining, building, living)}})
    # Even a new project without a dictionary still has a readable zero total.
    if not rows:
        rows.append({"row_key": "summary-detail:unclassified", "values": {
            "csd_sequence": 1, "csd_code": "", "unclassified": True,
            **financial_values(budget_total, cost_total, building, living)}})
    return rows
