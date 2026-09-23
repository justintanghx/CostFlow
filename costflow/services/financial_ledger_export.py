"""One ledger review snapshot rendered by the shared workbook exporter."""

import json
from copy import deepcopy
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .excel_workbook_export import ExportCell, ExportColumn, ExportSheet, export_views
from .financial_ledger import ZERO, FlowGroup, money
from .financial_ledger_adjustments import review_payments
from .financial_ledger_decisions import CATEGORIES, category, decision_comparisons, effective_lines
from .i18n import t

MONEY_FORMAT = '#,##0.00;[Red](#,##0.00);0.00'
COLORS = dict(zip(CATEGORIES, ("E2F0D9", "FFF2CC", "FCE4D6", "DDEBF7", "E4DFEC", "E7E6E6", "F8CBAD", "D9E1F2"), strict=True))


def _cell(value, color=None):
    if isinstance(value, Decimal):
        return ExportCell(value, bg=color, number_format=MONEY_FORMAT)
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return ExportCell(value, bg=color, literal=True)


def _sheet(name, columns, rows, *, color=None):
    return ExportSheet(name, [ExportColumn(key, label, 24) for key, label in columns],
        [[_cell(row.get(key, ""), color) for key, _label in columns] for row in rows], auto_filter=True)


def ledger_export_sheets(draft, *, exported_at=None):
    """Copy before reading; export never changes decisions or cloud state."""
    draft = deepcopy(draft)
    if not draft.get("complete") or draft.get("accounting_command"):
        raise ValueError(t("ledger.scope_incomplete"))
    review = review_payments(draft)
    lines, resolved = effective_lines(draft)
    groups = tuple(FlowGroup(**{**g, "amount": money(g["amount"])}) for g in draft.get("groups", []))
    decisions = {draft.get("prior_links", {}).get(k, k): v for k, v in (draft.get("decisions") or {}).items()}
    results = decision_comparisons(draft, lines, groups,
        complete=bool(draft.get("complete")) and resolved, legacy_decisions=decisions)
    reviewed = resolved and draft.get("complete") and all(d.get("status") == "confirmed" for d in draft.get("match_decisions", []))
    state = "published" if draft.get("phase") == "saved" and reviewed else "review" if not reviewed else "draft"
    timestamp = exported_at or datetime.now(UTC).isoformat()
    metadata = {"snapshot_state": t("ledger.export_state_" + state), "project_id": draft["project_id"],
        "exported_at_utc": timestamp, "published_revision": draft.get("published_revision", 0),
        "candidate_revision": draft.get("candidate_revision", ""), "flow_content_hash": draft.get("flow_content_hash", ""),
        "rule_version": draft.get("rule_version", ""), "file_name": draft.get("file_name", ""),
        "file_sha256": draft.get("file_sha256", ""), "currency": draft.get("currency", "USD"),
        "currency_confirmed": bool(draft.get("currency_confirmed")), "payment_row_count": len(lines),
        "payment_signed_total": sum((money(line.raw_amount) for line in lines if not line.issues), ZERO),
        "flow_leaf_count": len(draft.get("candidate_rows", [])),
        "totals_note": t("ledger.export_totals_note")}
    sheets = [_sheet(t("ledger.export_overview"), (("key", t("ledger.export_key")), ("value", t("ledger.export_value"))),
                     [{"key": k, "value": v} for k, v in metadata.items()])]
    columns = [("line_ids", t("ledger.export_line_ids")), ("leaf_ids", t("ledger.field.leaf_id")),
        ("ledger_amount", t("ledger.field.cost")), ("flow_amount", t("ledger.field.flow_amount")),
        ("difference", t("ledger.field.difference")), ("reason", t("ledger.decision_reason"))]
    for key in CATEGORIES:
        sheets.append(_sheet(t("ledger.category." + key), columns,
            [{**asdict(r), "difference": r.difference} for r in results if category(r.status) == key], color=COLORS[key]))
        sheets[0].rows.append([_cell(t("ledger.category." + key), COLORS[key]),
            _cell(sum(category(r.status) == key for r in results), COLORS[key])])
    payments = []
    effective_by_id = {line.line_id: line for line in lines}
    for original in review.originals:
        line = effective_by_id.get(original.line_id, original)
        decisions_for_line = [d for d in draft.get("match_decisions", []) if line.line_id in d["line_ids"]]
        payments.append({**asdict(original), "amount": money(line.raw_amount) if not line.issues else "",
            "cost": line.cost if not line.issues and line.line_id in effective_by_id else ZERO, "decisions": decisions_for_line,
            "effective_amount": line.raw_amount,
            "deleted": line.line_id not in effective_by_id, "overrides": review.adjustments.get(line.line_id, {})})
    sheets.append(_sheet(t("ledger.export_payments"), [(key, t("ledger.field." + key)) for key in
        ("line_id", "sheet", "row_number", "payment_date", "ledger_type", "flow_no", "payee", "raw_amount", "amount", "cost",
         "raw_cost_code", "category", "category2", "bank_card", "other", "other2", "raw_values", "decisions", "overrides", "deleted", "effective_amount")], payments))
    leaves = [{**row, "amount": money(row["split_amount"]),
        "decisions": [d for d in draft.get("match_decisions", []) if row["row_id"] in d.get("leaf_ids", [])]}
        for row in draft.get("candidate_rows", [])]
    sheets.append(_sheet(t("ledger.export_leaves"), [(key, t("ledger.field." + key)) for key in
        ("row_id", "source_key", "record_key", "recognized_project_id", "recognized_cost_code", "payee", "source_amount", "split_amount", "amount", "include_in_dynamic", "output_revision", "decisions")], leaves))
    history = [{"kind": "decision", "record": d} for d in draft.get("decision_history", [])]
    history.extend({"kind": "adjustment", "record": d} for d in draft.get("adjustment_log", []))
    history.extend({"kind": "private_adjustment", "record": d} for d in draft.get("private_base", {}).get("audit", []))
    history.extend({"kind": "private_adjustment", "record": d} for d in draft.get("payment_changes", []))
    history.extend({"kind": "current_decision", "record": d} for d in draft.get("match_decisions", []))
    sheets.append(_sheet(t("ledger.export_adjustments"), (("kind", t("ledger.export_key")), ("record", t("ledger.export_value"))), history))
    return sheets


def export_ledger(draft, path):
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise ValueError(t("ledger.export_xlsx"))
    sheets = ledger_export_sheets(draft)
    # Exclusive creation protects every input workbook, including renamed or
    # hard-linked sources, and avoids a check/save race.
    with path.open("xb") as stream:
        export_views(sheets, stream)
    return str(path)
