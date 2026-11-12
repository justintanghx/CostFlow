"""Readiness metadata on original receipts, never a new proof or write authority."""
from costflow.integrations.original_form_input_status import (
    INPUT_CATEGORIES,
    bind_original_form_input,
)
from costflow.services.original_form_input_summary import SCHEMA, receipt_input_summary


def make_input_summary(rows):
    counts = dict.fromkeys(INPUT_CATEGORIES, 0)
    pending = 0
    for row in rows:
        categories = bind_original_form_input(row).input_categories
        pending += bool(categories)
        for category in categories:
            counts[category] += 1
    return {"schema": SCHEMA, "checked": len(rows), "pending": pending, "counts": counts}


def progress_input_summary(progress):
    """Summarize original committed chunks without modifying their contents.

    This does not assert downstream computation or basic source-row sync has
    completed. The normal owner/receipt/source-proof checks remain separate.
    """
    from .original_form_source_state import receipt_state
    counts = dict.fromkeys(INPUT_CATEGORIES, 0)
    checked = pending = unknown = processed = 0
    seen = set()
    for chunk in progress.get("chunks", []):
        state = receipt_state(chunk["result"])
        if state["record_keys"] != chunk["record_keys"] or state["run_id"] != chunk["run_id"]:
            raise ValueError("original_form_input_summary_invalid")
        summary = receipt_input_summary(state)
        if seen.intersection(state["record_keys"]):
            raise ValueError("original_form_input_summary_invalid")
        seen.update(state["record_keys"])
        processed += len(chunk["record_keys"])
        checked += summary["checked"]
        pending += summary["pending"]
        unknown += summary["unknown"]
        for key, value in summary["counts"].items():
            counts[key] += value
    scope = progress.get("scope")
    if isinstance(scope, dict):
        keys = scope.get("record_keys", [])
        if len(keys) != len(set(keys)) or not seen <= set(keys):
            raise ValueError("original_form_input_summary_invalid")
        unprocessed = len(keys) - processed
    else:
        unprocessed = None
    status = ("not_started" if unprocessed is None else "incomplete" if unprocessed else
              "unknown" if unknown else "pending" if pending else "ready")
    return {"schema": SCHEMA, "state": status, "checked": checked, "pending": pending,
            "unknown": unknown, "unprocessed": unprocessed, "counts": counts}
