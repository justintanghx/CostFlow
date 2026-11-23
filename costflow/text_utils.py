"""Pure text / record parsing helpers.

Extracted verbatim from ``CostFlow.py`` (behavior preserved). These functions
are side-effect free and Qt-free, so they can be unit tested directly and reused
by both the monolith and ``costflow`` modules.
"""

import hashlib
import os
import re
from datetime import datetime
from difflib import SequenceMatcher

import pandas as pd

from costflow.constants import (
    DISPLAY_TYPE_MAP,
    LARK_STATUSES,
    SAVE_MODE_COST_CODE,
    SAVE_MODE_FLAT,
    SAVE_MODE_SUPPLIER,
)
from costflow.filter_terms import parse_filter_terms


def clean_text(value):
    if pd.isna(value):
        return ""
    text = str(value).strip()
    if text.lower() in {"nan", "none", "nat"}:
        return ""
    return text


def classify_display_type(category_value, status_value):
    category = clean_text(category_value)
    mapped = DISPLAY_TYPE_MAP.get(category.casefold())
    if mapped:
        return mapped
    if clean_text(status_value).casefold() == "ramp":
        return "Ramp"
    return "Speed Lark" if clean_text(status_value) in LARK_STATUSES else category


def parse_int(value):
    if isinstance(value, int):
        return value
    if isinstance(value, float) and not pd.isna(value):
        return int(value)
    match = re.search(r"\d+", clean_text(value))
    return int(match.group(0)) if match else 0


def attachment_display(has_attachment, attachment_count, *, language=None):
    from functools import partial

    from costflow.services.i18n import current_language, t_for_language

    t = partial(t_for_language, lang=language or current_language())

    count = parse_int(attachment_count)
    if count > 0:
        return t("attachment.present_count").format(count=count)
    return t("attachment.present" if attachment_present(has_attachment, count) else "attachment.none")


def attachment_present(has_attachment, attachment_count=0) -> bool:
    count = parse_int(attachment_count)
    if count > 0:
        return True
    if isinstance(has_attachment, bool):
        return has_attachment
    has = clean_text(has_attachment).casefold()
    return has in {"yes", "y", "是", "有", "true", "1"}


_SEARCH_NONMATCHING = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


def normalize_for_search(value):
    # An exact str is never pandas-missing. Preserve clean_text for other
    # inputs (including str subclasses), and preserve the missing-text tokens.
    if type(value) is str:
        lowered = value.strip().lower()
        if lowered in {"nan", "none", "nat"}:
            return ""
    else:
        lowered = clean_text(value).lower()
    return _SEARCH_NONMATCHING.sub("", lowered)


def safe_folder_name(value, fallback="Unknown"):
    name = clean_text(value) or fallback
    name = re.sub(r'[\\/:*?"<>|]+', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", name, re.IGNORECASE):
        name = "_" + name
    return name or fallback


def split_multi_value(value):
    return parse_filter_terms(clean_text(value))


def split_filter_terms(value):
    return parse_filter_terms(clean_text(value), keep_empty=True)


def text_contains_term(value, term):
    return clean_text(term).casefold() in clean_text(value).casefold()


def tokenize_door_numbers(value):
    return [part for part in re.split(r"[^A-Za-z0-9]+", clean_text(value)) if part]


def contains_any_keyword(text, keywords):
    normalized_text = clean_text(text).lower()
    return any(keyword.lower() in normalized_text for keyword in keywords)


def fuzzy_match_score(query, value):
    normalized_query = normalize_for_search(query)
    normalized_value = normalize_for_search(value)
    if not normalized_query:
        return 1.0
    if normalized_query in normalized_value:
        return 1.0
    if not normalized_value:
        return 0.0
    return SequenceMatcher(None, normalized_query, normalized_value).ratio()


def build_task_dir(save_base_dir, task):
    """Build the per-task save folder.

    Item 15 naming rules:
        * Speed Lark   -> ``Speed Construction Cost Request-{request_no}``
        * Payment Lark -> ``Payment Request 2026-{request_no}``
        * Ramp         -> ``Ramp-{payer}-{YYYYMMDD pay_date}``
    """
    if task.get("save_mode") == SAVE_MODE_FLAT:
        return save_base_dir
    source_type = clean_text(task.get("source_type", "Lark"))
    task_id = safe_folder_name(task.get("process_id", ""), f"Unknown {source_type} ID")
    if source_type == "Ramp":
        payer = safe_folder_name(task.get("payer", "") or task.get("payee", ""), "UnknownPayer")
        date_token = ""
        process_id = clean_text(task.get("process_id", ""))
        digits = re.sub(r"\D", "", process_id)
        if len(digits) >= 8:
            date_token = digits[:8]
        if not date_token:
            date_token = safe_folder_name(process_id, "UnknownDate")
        task_dir = f"Ramp-{payer}-{date_token}"
        # A supplier can have several Ramp expenses on the same day. Their
        # independent receipt sets must not share the count-based skip folder.
        url = clean_text(task.get("link") or task.get("url"))
        if url:
            task_dir += "-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
    else:
        display_type = clean_text(task.get("display_type", "Speed Lark"))
        if display_type == "Speed Lark":
            prefix = "Speed Construction Cost Request"
        elif display_type.startswith("Payment"):
            prefix = "Payment Request 2026"
        else:
            prefix = display_type
        task_dir = f"{safe_folder_name(prefix, 'Lark')}-{task_id}"
    if task.get("save_mode") == SAVE_MODE_COST_CODE:
        cost_code = safe_folder_name(task.get("cost_code", ""), "Unknown Cost Code")
        return os.path.join(save_base_dir, cost_code, task_dir)
    if task.get("save_mode") == SAVE_MODE_SUPPLIER:
        supplier = task.get("supplier_folder") or safe_folder_name(
            task.get("payee", ""), "Unknown Supplier"
        )
        return os.path.join(save_base_dir, supplier, task_dir)
    return os.path.join(save_base_dir, task_dir)


def parse_amount(value):
    text = clean_text(value)
    if not text:
        return 0.0
    text = text.replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else 0.0


def parse_payment_date(value):
    digits = re.sub(r"\D", "", clean_text(value))
    if len(digits) < 8:
        return None
    try:
        return datetime.strptime(digits[:8], "%Y%m%d").date()
    except ValueError:
        return None


def parse_excel_records_from_df(df):
    records = []
    # df is read in physical order; keep this fallback aligned
    # with costflow.schema so Payment Lark columns do not shift.
    for row in df.itertuples(index=True, name=None):
        idx = row[0]
        values = row[1:]

        def value_at(pos):
            return values[pos] if pos < len(values) else ""

        col_a = clean_text(value_at(0))
        col_b = clean_text(value_at(1))
        col_c = clean_text(value_at(2))
        normalized_c = col_c.lower()
        if normalized_c == "ramp":
            source_type = "Ramp"
            lark_status = ""
        elif col_c in LARK_STATUSES:
            source_type = "Lark"
            lark_status = col_c
        else:
            continue

        display_type = classify_display_type(col_a, col_c)
        amount_text = clean_text(value_at(13))
        door_numbers = " | ".join(
            p for p in (clean_text(value_at(16)), clean_text(value_at(17))) if p
        )
        record = {
            "record_id": len(records),
            "excel_row": idx + 1,
            "source_type": source_type,
            "display_type": display_type,
            "lark_status": lark_status,
            "status_text": "Ramp" if source_type == "Ramp" else lark_status,
            "process_id": col_b,
            "payment_date": parse_payment_date(col_b),
            "name": clean_text(value_at(3)),
            "has_attachment": clean_text(value_at(4)),
            "link": clean_text(value_at(5)),
            "attachment_count": parse_int(value_at(6)),
            "attachment_count_text": clean_text(value_at(6)),
            "reason": clean_text(value_at(7)),
            "detail": clean_text(value_at(8)),
            "cost_code": clean_text(value_at(10)) or clean_text(value_at(9)),
            "payer": clean_text(value_at(11)),
            "payee": clean_text(value_at(12)),
            "amount": amount_text,
            "amount_value": parse_amount(amount_text),
            "door_numbers": door_numbers,
            "door_tokens": {token.lower() for token in tokenize_door_numbers(door_numbers)},
            "search_cache": "",
            "web_count_text": "等待扫描",
            "actual_count_text": "0",
            "validation_text": "等待校验",
            "progress_text": "0%",
            "task_status_text": "等待中",
        }
        searchable = [
            record["display_type"], record["source_type"], record["status_text"],
            record["process_id"], record["name"],
            record["door_numbers"], record["reason"], record["detail"], record["cost_code"],
            record["payer"], record["payee"], record["amount"], record["link"],
        ]
        record["search_cache"] = normalize_for_search(" ".join(searchable))
        records.append(record)
    return records
