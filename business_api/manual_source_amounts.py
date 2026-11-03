"""Field-level money provenance; historical row-wide edits remain conservative."""
import json
import os
from decimal import Decimal

from costflow.services.source_values import effective_value

AMOUNT_ORIGIN = "__amount_origin_v1"


def enabled():
    """Independent money rollout unit; disabled retains row-wide protection."""
    return os.environ.get("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "0") == "1"


def _overrides(row):
    value = row.get("leaf_overrides_json") or {}
    return dict(json.loads(value) if isinstance(value, str) else value)


def amount_origin(row):
    legacy = "legacy_unknown" if row.get("is_user_modified") else "auto"
    if not enabled():
        return legacy
    value = _overrides(row).get(AMOUNT_ORIGIN)
    if value in {"auto", "manual", "legacy_unknown"}:
        return value
    return legacy


def edited_overrides(row, field):
    values = _overrides(row)
    if enabled():
        values[AMOUNT_ORIGIN] = "manual" if field == "split_amount" else amount_origin(row)
    elif field == "split_amount":
        # Invalidate any earlier auto tag while this unit is disabled, so a
        # later re-enable cannot erase a manual amount edited in the meantime.
        values.pop(AMOUNT_ORIGIN, None)
    return values


def effective_amount(automatic, manual, origin):
    return effective_value(automatic, manual, overridden=not (enabled() and origin == "auto"))


def split_difference(source_amount, leaf_amounts):
    source = Decimal(str(source_amount or 0)).quantize(Decimal("0.01"))
    total = sum((Decimal(str(value or 0)) for value in leaf_amounts), Decimal(0)).quantize(Decimal("0.01"))
    difference = source - total
    return (str(source), str(total), str(difference)) if difference else None
