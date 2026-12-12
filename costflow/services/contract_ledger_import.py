"""Parse ordinary contract headers and explicitly supplied allocation cells."""

from __future__ import annotations

import math
import re
from typing import Dict, List

from .contract_award_status import award_category, file_award_category

# 目标字段 → 表头别名(子串匹配, 大小写/空白无关)。顺序即列匹配对话框的展示顺序。
CONTRACT_FIELD_ALIASES: Dict[str, List[str]] = {
    "project": ["项目名称", "项目名", "项目", "project name", "project"],
    "scope": ["合同范围", "合同名称", "承包范围", "范围", "scope of work", "scope"],
    "vendor": [
        "供应商名称", "供应商", "供应商公司", "收款单位", "vendor name", "vendor",
        "supplier", "supplier name", "供方", "供货商", "payee",
        "contractor/company", "contractor", "company",
    ],
    "method": ["承包方式", "方式", "contracting method", "contract type", "labor and/or material", "labor and"],
    # owner #7: Final Contract Price 非空时以它为准, 否则用 Proposal Amount。amount 为旧式兜底。
    "final_price": ["final contract price", "final price", "签约金额", "最终合同价", "成交价"],
    "proposal_amount": ["proposal amount", "报价金额", "报价", "投标金额"],
    "amount": ["合同金额", "金额", "amount", "总价", "合同价", "contract amount"],
    # owner #6: 投标状态(Award Status, AL homes 格式: 文字"中标/投标中/未中标")。
    "award_status": ["award status", "投标状态", "中标状态", "状态"],
    # 修复批·条2 Apex Home 格式: Awarded 列 = 1/0/空(旗标), 另有 Awarded Bidder 列(中标供应商)。
    # 注意 "awarded" 是 "awarded bidder" 的子串 → detect 里给 awarded_flag 加排除 bidder 的护栏。
    "awarded_flag": ["awarded", "是否中标"],
    "awarded_bidder": ["awarded bidder", "中标供应商", "中标单位", "中标人", "中标方"],
    "signed_date": [
        "报价/签订日期", "报价签订日期", "签订日期", "报价日期",
        "date proposed", "date requested", "signed date", "日期",
    ],
    # owner 2026-06-27: 预览链接 / 下载链接(用户导入表格自带、可空; 随合同头同步, 科目视角可点开网址)。
    "preview_link": ["预览链接", "预览", "preview link", "preview"],
    "download_link": ["下载链接", "下载", "download link", "download"],
    "remark": ["备注", "说明", "remark", "notes", "note", "quotation remarks"],
}

_DETAIL_FIELD_ALIASES = {
    "cost_code": ("cost code", "scope cost code", "contract split cost code",
                  "科目代码", "成本科目代码", "拆分科目", "合同拆分科目代码"),
    "detail_amount": ("detail amount", "line amount", "split amount", "allocated amount",
                      "contract amount split by project & cost code",
                      "明细金额", "拆分金额", "分配金额", "科目金额", "合同金额按项目与科目代码拆分"),
    "detail_description": ("detail description", "line description", "cost code description",
                           "明细说明", "科目释义", "科目说明"),
    "detail_project": ("contract split project", "split project", "合同拆分项目", "拆分项目"),
}

REQUIRED_FIELDS = ("scope", "vendor")  # 合同范围 / 供应商 任一识别不到 → 走列匹配对话框

# 「Parent items」历史上曾被当作父供应商兜底；现在显式供应商列优先，Parent 只在没有
# 显式供应商/中标方时兜底，避免项目层级文本串到供应商列。
_PARENT_ITEMS_RE = re.compile(r"parent\s*items?\s*\d*", re.IGNORECASE)
# Award Status 分类标签。
_AWARD_LABEL = {"won": "中标", "reviewing": "在投标中"}


def _norm(value) -> str:
    return str(value if value is not None else "").strip().casefold()


def detect_parent_items_columns(header: List) -> List[int]:
    """返回所有「Parent items[ N]」列号(父供应商列), 升序。"""
    return [i for i, h in enumerate(header) if _PARENT_ITEMS_RE.fullmatch(str(h or "").strip())]


def classify_award_status(text) -> str:
    """Retain the importer's existing encoding for blank fields."""
    return award_category(text) or "unknown"


def detect_contract_format(header: List) -> str:
    """识别合同台账格式: 同时有 Awarded(旗标) + Awarded Bidder 两列 → 'apex_home'; 否则 'al_homes'。"""
    cols = detect_contract_columns(header)
    if "awarded_flag" in cols and "awarded_bidder" in cols:
        return "apex_home"
    return "al_homes"


def resolve_award_category(rec: dict, fmt: str = "al_homes") -> str:
    """合同行投标状态分类(跨两种格式) → 'won'/'reviewing'/'lost'/'unknown'。

    - AL homes: 文字列 award_status → ``classify_award_status``。
    - Apex Home(owner 条2): Awarded=1 且 Awarded Bidder 非空 → won; Awarded=0 → lost;
      其余(空白, 或 1 但无中标供应商) → reviewing(投标中, 尚未确认中标)。
    """
    return file_award_category(rec, requires_bidder=fmt == "apex_home") or "unknown"


def award_label(category: str) -> str:
    """'won'/'reviewing' → 中文标签; 其它 → 空。"""
    return _AWARD_LABEL.get(category, "")


def resolve_amount(rec: dict):
    """owner #7: Final Contract Price 非空→以它为准; 否则 Proposal Amount; 再否则旧式 amount。"""
    for key in ("final_price", "proposal_amount", "amount"):
        v = parse_amount(rec.get(key))
        if v is not None:
            return v
    return None


def resolve_vendor(rec: dict) -> str:
    """供应商显式列优先；Parent items 仅在没有显式供应商/中标方时兜底。"""
    vendor = str(rec.get("vendor") or "").strip()
    if vendor:
        return vendor
    bidder = str(rec.get("awarded_bidder") or "").strip()
    if bidder:
        return bidder
    parents = [str(p).strip() for p in (rec.get("_parents") or []) if str(p).strip()]
    return parents[-1] if parents else ""


def file_contract_line(detail: dict, scope: str, dictionary) -> dict:
    """Keep the source values and any suggestion alongside the actual allocation."""
    from .budget_recognition import _explanation_matcher
    from .cost_code_utils import dictionary_cost_code

    raw_code = detail["cost_code"]
    code = dictionary_cost_code(raw_code, dictionary)
    suggested = None
    if not code:
        description = detail["detail_description"] or scope
        suggested = _explanation_matcher(dictionary).match(description)
    return {
        "scope_cost_code": code,
        "split_amount": parse_amount(detail["detail_amount"]),
        "evidence": {"_contract_file_line": detail,
                     **({"suggested_cost_code": suggested.code} if suggested else {})},
    }


_EXACT_ONLY_ALIASES = {
    "project",
    "项目",
    "scope",
    "范围",
    "vendor",
    "supplier",
    "company",
    "amount",
    "金额",
    "日期",
    "状态",
    "方式",
}


def _alias_matches(cell: str, alias: str) -> bool:
    if not cell or not alias:
        return False
    if cell == alias:
        return True
    if alias in _EXACT_ONLY_ALIASES or len(alias) < 4:
        return False
    return alias in cell


def detect_contract_columns(header: List) -> Dict[str, int]:
    """表头行 → ``{字段: 列号}``。先精确匹配，再用安全长别名子串匹配。"""
    out: Dict[str, int] = {}
    cells = [_norm(h) for h in header]
    for field, aliases in _DETAIL_FIELD_ALIASES.items():
        for i, cell in enumerate(cells):
            if cell in aliases:
                out[field] = i
                break
    detail_columns = set(out.values())
    for field, aliases in CONTRACT_FIELD_ALIASES.items():
        norm_aliases = [_norm(a) for a in aliases]
        for i, cell in enumerate(cells):
            if not cell or i in detail_columns:
                continue
            # 条2 护栏: "awarded" 旗标列不能匹配 "awarded bidder"(那是中标供应商列)。
            if field == "awarded_flag" and "bidder" in cell:
                continue
            if any(_alias_matches(cell, a) for a in norm_aliases):
                out[field] = i
                break
    return out


def detect_header_row(values: List[List], max_scan: int = 12) -> int:
    """表头行 = 前 ``max_scan`` 行里匹配到字段最多的那行(0-based; 找不到=0)。"""
    best_i, best_n = 0, 0
    for i in range(min(len(values or []), max_scan)):
        n = len(detect_contract_columns(values[i]))
        if n > best_n:
            best_i, best_n = i, n
    return best_i


def parse_contract_rows(
    values: List[List], header_idx: int, colmap: Dict[str, int], parent_cols=None
) -> List[dict]:
    """表头下每数据行 → 合同头 dict。``_parents`` = 该行各「Parent items」非空值(父供应商,
    owner #9)。合同范围+供应商+各金额+父供应商全空的行跳过。"""
    parent_cols = list(parent_cols or [])
    out: List[dict] = []
    for r in range(header_idx + 1, len(values or [])):
        row = values[r]

        def g(field, _row=row):
            i = colmap.get(field)
            if i is None or not (0 <= i < len(_row)) or _row[i] is None:
                return ""
            return str(_row[i]).strip()

        rec = {f: g(f) for f in CONTRACT_FIELD_ALIASES}
        rec.update({f: g(f) for f in _DETAIL_FIELD_ALIASES if f in colmap})
        parents = []
        for i in parent_cols:
            if 0 <= i < len(row) and row[i] is not None:
                v = str(row[i]).strip()
                if v:
                    parents.append(v)
        rec["_parents"] = parents
        if not (
            rec["scope"]
            or rec["vendor"]
            or rec["final_price"]
            or rec["proposal_amount"]
            or rec["amount"]
            or parents
            or any(rec.get(f) for f in _DETAIL_FIELD_ALIASES)
        ):
            continue
        if _DETAIL_FIELD_ALIASES.keys() & colmap.keys():
            rec["_detail_source_row"] = r
        out.append(rec)
    return out


def parse_amount(text) -> "float | None":
    """"$12,300.50" / "12300" → float; 空/非数 → None。"""
    s = str(text if text is not None else "").strip().replace(",", "").replace("$", "").replace("￥", "")
    if not s:
        return None
    try:
        amount = float(s)
        return amount if math.isfinite(amount) else None
    except ValueError:
        return None
