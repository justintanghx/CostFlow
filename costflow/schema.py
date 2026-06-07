"""Canonical physical schema for ``Lark&Ramp_total``.

All other modules import column keys from here so the layout is in exactly
one place. The workbook contains 23 physical columns: the user-facing business
columns plus the hidden ``D门牌号`` / ``FG门牌号`` cache columns at Q/R. UI
display columns are mapped separately in ``costflow.views.presenter``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# Column key -> (Excel column index 0-based, header in workbook)
# Order MUST match the actual sheet order. Headers are matched case-insensitively
# with whitespace collapsed.
TOTAL_SHEET_NAME = "Lark&Ramp_total"

COLUMNS: List[Tuple[str, str]] = [
    ("flow_type",          "流程类型"),
    ("request_no",         "Request No."),
    ("status",             "Status"),
    ("desc_project",       "流程描述PROJECT"),
    ("has_attachment",     "是否有附件"),
    ("url",                "URL"),
    ("attachment_count",   "附件数量"),
    ("desc_reason",        "流程描述Reason for payment"),
    ("desc_details",       "流程描述Details"),
    ("desc_cost_code",     "流程描述COST CODE"),
    ("sw_cost_code",       "软件分析COST CODE"),
    ("payer",              "付款人"),
    ("payee",              "收款人"),
    ("amount",             "Amount"),
    ("flow_split_amount",  "流程拆分Amount"),
    ("sw_split_amount",    "软件拆分Amount"),
    # Auxiliary door-number cache columns (computed/imported in the workbook).
    ("d_door_numbers",     "D门牌号"),
    ("fg_door_numbers",    "FG门牌号"),
    ("desc_project_addr",  "流程描述项目地址"),
    ("sw_project_addr",    "软件分析项目地址"),
    ("split_row_type",     "流程拆分行"),
    ("split_basis",        "拆分金额依据"),
    ("remark",             "备注"),
]

COLUMN_KEYS: List[str] = [k for k, _ in COLUMNS]
COLUMN_INDEX: Dict[str, int] = {k: i for i, k in enumerate(COLUMN_KEYS)}
COLUMN_HEADERS: Dict[str, str] = {k: h for k, h in COLUMNS}
HEADER_TO_KEY: Dict[str, str] = {h.casefold().replace(" ", ""): k for k, h in COLUMNS}

# Columns the user is allowed to edit in the UI grid.
EDITABLE_KEYS = {
    "sw_cost_code",
    "sw_project_addr",
    "sw_split_amount",
    "payee",
    "remark",
}

# Mapping pairs: copy descriptor -> software-analysis column when latter empty.
DESC_TO_SW_COPIES: List[Tuple[str, str]] = [
    ("desc_cost_code",    "sw_cost_code"),
    ("desc_project_addr", "sw_project_addr"),
    ("amount",            "sw_split_amount"),
]


def _record_key_part(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def build_record_key(raw: Dict[str, str]) -> str:
    """Return a stable business key for cloud sync and downloaded-file indexes.

    ``record_id`` is assigned by current load order and can shift after Excel
    refreshes. Prefer explicit business identifiers; fall back to a compact
    fingerprint of stable row fields when a source does not provide one.
    """
    request_no = _record_key_part(raw.get("request_no", ""))
    if request_no and request_no not in {"0", "0.0", "0.00", "nan", "none", "null"}:
        return f"request_no:{request_no}"

    url = _record_key_part(raw.get("url", ""))
    if url:
        return "url:" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]

    parts = [
        _record_key_part(raw.get(key, ""))
        for key in (
            "flow_type",
            "amount",
            "payee",
            "payer",
            "desc_reason",
            "desc_details",
            "desc_project",
        )
    ]
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]
    return f"fingerprint:{digest}"


def record_id_for_key(record_key: str) -> int:
    """Stable, globally-unique in-memory ``record_id`` derived from the business
    ``record_key``.

    Replaces the old ``source_row``-based id, which had two bugs:
      * it DRIFTS on re-import when rows reorder / are added / removed, and
      * it COLLIDES across sources — ``source_row`` is a per-source import
        position, so payment_lark rows 2..2477 share numbers with speed_lark
        rows 2..24103 and their split trees overwrite each other.

    ``record_key`` already embeds ``source_key`` (see
    ``source_ingestion.build_record_key``), so it is globally unique and stable
    across re-imports. We hash a 63-bit slice of its SHA-1 so the id fits a
    positive signed 64-bit int; at ~26k rows the birthday-collision probability
    is ~3e-10 (vs ~8% for crc32's 31 bits). Returns 0 for an empty key so
    callers can fall back to a positional id.
    """
    key = str(record_key or "").strip()
    if not key:
        return 0
    return int(hashlib.sha1(key.encode("utf-8")).hexdigest()[:16], 16) & 0x7FFFFFFFFFFFFFFF or 1

# Lark flow-type categories per user spec (item 1.⑦).
SPEED_LARK_LABEL = "Speed Lark"
RAMP_LABEL = "Ramp"
PAYMENT_LARK_LABEL = "Payment Lark"


def display_flow_type_of(raw_flow_type) -> str:
    """Raw 流程类型 → 6 个展示类别(与 Record.display_flow_type 同口径, 供非 Record 路径复用)。"""
    ft = str(raw_flow_type or "").strip()
    low = ft.casefold()
    if "speed request" in low:
        return SPEED_LARK_LABEL
    if low == "ramp":
        return RAMP_LABEL
    if low.startswith("payment"):
        return ft  # 已是 "Payment - Entity Expense" 等规范形
    return ft or "(未分类)"


def flow_type_group_of(raw_flow_type) -> str:
    """粗分组: Speed Lark / Ramp / Payment Lark。"""
    d = display_flow_type_of(raw_flow_type)
    return PAYMENT_LARK_LABEL if d.startswith("Payment") else d


def status_text_of(raw_flow_type, raw_status) -> str:
    """流程状态文本(Ramp 流程默认 "Ramp")。与 Record.status_text 同口径。"""
    st = str(raw_status or "").strip()
    return st or ("Ramp" if flow_type_group_of(raw_flow_type) == RAMP_LABEL else "")

# Detailed display sub-types (6 user-facing categories).
DISPLAY_FLOW_TYPES = [
    "Speed Lark",
    "Ramp",
    "Payment - Entity Expense",
    "Payment - Project Expense",
    "Payment - Project Expense (Hard Cost)",
    "Payment - Project Expense (Soft Cost)",
]

# Default combo-filter selections at startup (item 1.⑦ last sentence).
DEFAULT_FLOW_TYPE_FILTER = [
    "Speed Lark",
    "Ramp",
    "Payment - Project Expense (Hard Cost)",
]
DEFAULT_STATUS_FILTER = ["Approved", "Under Review", "Ramp"]

LARK_STATUSES = ["Approved", "Recalled", "Rejected", "Under Review"]


@dataclass
class Record:
    """A single row from ``Lark&Ramp_total`` enriched in-memory.

    ``raw`` keeps the un-overridden workbook values (used as the refresh
    baseline). ``effective`` holds the resolved value after applying the
    descriptor-to-software-analysis copy and any user/cloud overrides loaded
    from SQLite. Both are dicts keyed by ``COLUMN_KEYS``.
    """

    record_id: int
    excel_row: int
    raw: Dict[str, str]
    effective: Dict[str, str]
    record_key: str = ""
    payment_date: Optional[object] = None
    derived: Dict[str, object] = field(default_factory=dict)

    # ---- convenience accessors ------------------------------------------------
    def get(self, key: str, default: str = "") -> str:
        return self.effective.get(key, default)

    def raw_get(self, key: str, default: str = "") -> str:
        return self.raw.get(key, default)

    @property
    def display_flow_type(self) -> str:
        """One of the 6 display categories."""
        return display_flow_type_of(self.get("flow_type"))

    @property
    def flow_type_group(self) -> str:
        """Coarse grouping: Speed Lark / Ramp / Payment Lark."""
        return flow_type_group_of(self.get("flow_type"))

    @property
    def status_text(self) -> str:
        return status_text_of(self.get("flow_type"), self.get("status"))

    @property
    def link(self) -> str:
        return self.get("url")

    @property
    def has_url(self) -> bool:
        return bool(self.link)


def validate_header(header_row: List[str]) -> List[str]:
    """Return list of warnings if the workbook header does not match the
    canonical 21-column schema. Empty list = OK.
    """
    warnings: List[str] = []
    if header_row is None or len(header_row) < len(COLUMNS):
        warnings.append(
            f"Lark&Ramp_total 表头只有 {0 if header_row is None else len(header_row)} 列，"
            f"少于预期的 {len(COLUMNS)} 列。"
        )
        return warnings
    for i, (key, expected) in enumerate(COLUMNS):
        actual = (header_row[i] or "").strip() if i < len(header_row) else ""
        if actual.casefold().replace(" ", "") != expected.casefold().replace(" ", ""):
            warnings.append(f"第 {i+1} 列表头不匹配：期望「{expected}」，实际「{actual}」。")
    return warnings


def split_multi_token(value: str, sep: str = "|") -> List[str]:
    """Split a multi-value cell (project names, cost codes) on the pipe
    separator, trimming whitespace and dropping empties."""
    if not value:
        return []
    return [tok.strip() for tok in str(value).split(sep) if tok.strip()]
