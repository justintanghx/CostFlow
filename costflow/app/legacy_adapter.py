"""Compatibility bridge from v2 ``Record`` objects to legacy dict rows."""

from __future__ import annotations

import re
from typing import Any

from costflow.services.i18n import t as _ui_t


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    try:
        if value != value:
            return ""
    except Exception:
        pass
    text = str(value).strip()
    if text.lower() in {"nan", "none", "nat"}:
        return ""
    return text


def parse_int(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value == value:
        return int(value)
    match = re.search(r"\d+", clean_text(value))
    return int(match.group(0)) if match else 0


def parse_amount(value: Any) -> float:
    text = clean_text(value)
    if not text:
        return 0.0
    match = re.search(r"-?\d+(?:\.\d+)?", text.replace(",", ""))
    return float(match.group(0)) if match else 0.0


def normalize_for_search(value: Any) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", clean_text(value).lower())


def tokenize_door_numbers(value: Any):
    return [part for part in re.split(r"[^A-Za-z0-9]+", clean_text(value)) if part]


def record_to_legacy_dict(rec) -> dict[str, Any]:
    """Map a costflow ``Record`` to the legacy dict shape.

    Downloads, the hidden legacy table model, and older filters still consume
    this structure while ``CostFlow.py`` remains the orchestration shell.
    """
    ft_group = rec.flow_type_group
    source_type = "Ramp" if ft_group == "Ramp" else "Lark"
    door_text = rec.get("d_door_numbers") or rec.get("fg_door_numbers")
    if not door_text:
        door_text = rec.get("sw_project_addr") or rec.get("desc_project_addr")
    cost_code = rec.get("sw_cost_code") or rec.get("desc_cost_code")
    amount_text = rec.get("amount")
    record = {
        "record_id": rec.record_id,
        "record_key": getattr(rec, "record_key", ""),
        "source_key": rec.get("source_key"),
        "source_artifact_path": rec.get("source_artifact_path"),
        "excel_row": rec.excel_row,
        "source_type": source_type,
        "display_type": rec.display_flow_type,
        "lark_status": "" if source_type == "Ramp" else rec.get("status"),
        "status_text": rec.status_text,
        "process_id": rec.get("request_no"),
        "payment_date": rec.payment_date,
        "name": rec.get("desc_project"),
        "has_attachment": rec.get("has_attachment"),
        "link": rec.get("url"),
        "attachment_count": parse_int(rec.get("attachment_count")),
        "attachment_count_text": rec.get("attachment_count"),
        "reason": rec.get("desc_reason"),
        "detail": rec.get("desc_details"),
        "cost_code": cost_code,
        "payer": rec.get("payer"),
        "payee": rec.get("payee"),
        "amount": amount_text,
        "amount_value": parse_amount(amount_text),
        "door_numbers": door_text,
        "door_tokens": {tok.lower() for tok in tokenize_door_numbers(door_text)},
        "search_cache": "",
        "_download_status_state": {
            "scan_pending": True,
            "status_event": {"message_key": "download.task.waiting"},
            "validation_event": {"message_key": "download.validation.waiting"},
            "actual": 0,
            "expected": None,
            "progress_downloaded": 0,
            "progress_total": 0,
        },
        "web_count_text": _ui_t("download.scan.waiting"),
        "actual_count_text": "0",
        "validation_text": _ui_t("download.validation.waiting"),
        "progress_text": "0%",
        "task_status_text": _ui_t("download.task.waiting"),
    }
    searchable = [
        record["display_type"], record["source_type"], record["status_text"],
        record["process_id"], record["name"], record["door_numbers"],
        record["reason"], record["detail"], record["cost_code"],
        record["payer"], record["payee"], record["amount"], record["link"],
    ]
    record["search_cache"] = normalize_for_search(" ".join(searchable))
    return record
