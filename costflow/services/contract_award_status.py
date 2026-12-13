"""Explicit award vocabulary and evidence rules for ordinary ledger contracts."""

from __future__ import annotations

import json
from collections.abc import Mapping

_CATEGORIES = {
    "won": "won", "中标": "won", "已中标": "won", "award": "won", "awarded": "won",
    "yes": "won", "y": "won", "true": "won", "1": "won", "1.0": "won", "是": "won",
    "lost": "lost", "未中标": "lost", "未获中标": "lost", "not awarded": "lost",
    "award unsuccessful": "lost", "unsuccessful": "lost", "awarded to other bidder": "lost",
    "awarded to another bidder": "lost", "no": "lost", "n": "lost", "false": "lost",
    "0": "lost", "0.0": "lost", "否": "lost",
    "reviewing": "reviewing", "under review": "reviewing", "in review": "reviewing",
    "pending": "reviewing", "bidding": "reviewing", "in bidding": "reviewing",
    "投标中": "reviewing", "在投标中": "reviewing", "评审中": "reviewing", "待定": "reviewing",
    "unknown": "unknown", "未知": "unknown", "不明": "unknown",
}


def _token(value) -> str:
    return " ".join(str(value if value is not None else "").casefold().split())


def award_category(value, *, unknown: str = "unknown") -> str:
    """Classify an observed value. An empty cell has no status."""
    token = _token(value)
    return _CATEGORIES.get(token, unknown) if token else ""


def file_award_category(row: Mapping, *, requires_bidder: bool = False) -> str:
    """Keep the paired Awarded/Awarded Bidder rule for Apex workbooks."""
    status = award_category(row.get("award_status"))
    flag = award_category(row.get("awarded_flag"))
    if requires_bidder:
        if status in {"lost", "reviewing", "unknown"}:
            return status
        if not flag or (flag == "won" and not _token(row.get("awarded_bidder"))):
            return "reviewing"
        return flag
    if status and flag and status != flag:
        return status if status != "won" else flag
    return status or flag


def ledger_award_category(value, raw=None) -> str:
    """Require original evidence for the old importer's derived affirmative code."""
    token = _token(value)
    category = award_category(value)
    if category != "won":
        return category
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return "unknown" if token == "won" else category
    if isinstance(raw, Mapping):
        if "_source_contract" in raw:
            packet = raw["_source_contract"]
            source = packet.get("source_contract") if isinstance(packet, Mapping) else None
            return category if isinstance(source, Mapping) and source.get("awarded") is True else "unknown"
        if raw.get("_manual_award_status") == token:
            return category
        original = raw.get("raw")
        imported_award = award_category(raw.get("award_status"))
        if isinstance(original, Mapping) and (not imported_award or imported_award == "won"):
            paired = bool(_token(original.get("awarded_bidder")) and _token(original.get("awarded_flag")))
            return file_award_category(original, requires_bidder=paired) or "unknown"
    return "unknown" if token == "won" else category


def is_awarded(value, raw=None) -> bool:
    return ledger_award_category(value, raw) == "won"
