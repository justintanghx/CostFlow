"""Read original-form receipt metadata without granting write or match authority."""
import json

INPUT_CATEGORIES = ("binding", "source_total_changed", "supplier", "currency", "source_fields")
SCHEMA = "costflow.original-form-input-status.v1"
TOTAL_CHANGED_REASONS = frozenset({
    "original_form:payment_source_total_changed", "original_form:speed_source_total_changed"})


def receipt_input_summary(state):
    """Missing historical metadata is unknown, not a fabricated zero-pending receipt."""
    keys = state.get("record_keys")
    if not isinstance(keys, list) or any(type(key) is not str for key in keys) or len(keys) != len(set(keys)):
        raise ValueError("original_form_input_summary_invalid")
    value = state.get("input_status")
    if value is None:
        return {"state": "unknown", "checked": 0, "unknown": len(keys), "pending": 0,
                "counts": dict.fromkeys(INPUT_CATEGORIES, 0)}
    if (not isinstance(value, dict) or set(value) != {"schema", "checked", "pending", "counts"}
            or value["schema"] != SCHEMA or type(value["checked"]) is not int or value["checked"] != len(keys)
            or type(value["pending"]) is not int or not 0 <= value["pending"] <= len(keys)
            or not isinstance(value["counts"], dict) or set(value["counts"]) != set(INPUT_CATEGORIES)
            or any(type(count) is not int or not 0 <= count <= value["pending"] for count in value["counts"].values())
            or sum(value["counts"].values()) < value["pending"]):
        raise ValueError("original_form_input_summary_invalid")
    return {"state": "pending" if value["pending"] else "ready", "checked": value["checked"],
            "unknown": 0, "pending": value["pending"], "counts": dict(value["counts"])}


def result_input_summary(result, record_keys):
    state = (result.get("authoritative_readback") or {}).get("original_form_refresh")
    if state is None:
        # Receipts from older servers retain their original, unknown semantics.
        state = {"record_keys": list(record_keys)}
    elif not isinstance(state, dict) or state.get("record_keys") != list(record_keys):
        raise ValueError("original_form_input_summary_invalid")
    return receipt_input_summary(state)


def continuation_input_summary(state):
    completed = set(state["completed"])
    counts = dict.fromkeys(INPUT_CATEGORIES, 0)
    checked = pending = 0
    seen = set()
    for chunk in state.get("input_receipts", []):
        keys = set(chunk["record_keys"])
        if not keys <= completed or seen & keys:
            raise ValueError("original_form_input_summary_invalid")
        summary = receipt_input_summary(chunk)
        seen.update(keys)
        checked += summary["checked"]
        pending += summary["pending"]
        for key, value in summary["counts"].items():
            counts[key] += value
    unknown = len(completed) - checked
    return {"schema": SCHEMA, "state": "unknown" if unknown else "pending" if pending else "ready",
            "checked": checked, "pending": pending, "unknown": unknown, "counts": counts}


def source_total_changed(flags):
    if isinstance(flags, str):
        try:
            flags = json.loads(flags)
        except (ValueError, TypeError):
            flags = [flags]
    return isinstance(flags, (list, tuple, set)) and any(flag in TOTAL_CHANGED_REASONS for flag in flags if isinstance(flag, str))


def original_form_refresh_message(value):
    from costflow.services.i18n import t
    if value.get("status") == "evidence_completed":
        summary = value.get("input_status") or {}
        counts = summary.get("counts") or {}
        return t("import.original_form.inputs_pending").format(
            pending=summary.get("pending", 0), unknown=summary.get("unknown", "unknown"),
            total=counts.get("source_total_changed", 0), binding=counts.get("binding", 0),
            supplier=counts.get("supplier", 0), currency=counts.get("currency", 0),
            fields=counts.get("source_fields", 0))
    return t("import.original_form.collection_pending").format(remaining=value.get("remaining", "unknown"))
