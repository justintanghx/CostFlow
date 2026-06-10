"""合同台账导入(owner #1): 识别 sheet 的表头行 + 列 → 解析合同头行。

纯函数、无 Qt / 无 DB(控制层 ``_v2_import_contract_ledger`` 负责选文件 / 弹列匹配 / upsert /
自动识别拆分码)。导入文件只含合同头(项目名称 / 合同范围 / 供应商 / 承包方式 / 合同金额 /
报价·签订日期 / 备注); Cost Code 拆分在导入后由 M1 识别管线自动按 项目×合同范围 生成。
"""

from __future__ import annotations

from typing import Dict, List

# 目标字段 → 表头别名(子串匹配, 大小写/空白无关)。顺序即列匹配对话框的展示顺序。
CONTRACT_FIELD_ALIASES: Dict[str, List[str]] = {
    "project": ["项目名称", "项目", "project", "项目名"],
    "scope": ["合同范围", "合同名称", "承包范围", "范围", "scope of work", "scope"],
    "vendor": ["供应商名称", "供应商", "收款单位", "vendor", "供方", "供货商", "payee"],
    "method": ["承包方式", "方式", "contracting method", "contract type"],
    "amount": ["合同金额", "金额", "amount", "总价", "合同价", "contract amount"],
    "signed_date": [
        "报价/签订日期", "报价签订日期", "签订日期", "报价日期", "日期",
        "signed date", "date", "quote",
    ],
    "remark": ["备注", "说明", "remark", "note", "notes"],
}

REQUIRED_FIELDS = ("scope", "vendor")  # 合同范围 / 供应商 任一识别不到 → 走列匹配对话框


def _norm(value) -> str:
    return str(value or "").strip().casefold()


def detect_contract_columns(header: List) -> Dict[str, int]:
    """表头行 → ``{字段: 列号}``。按别名子串匹配, 每字段取最先命中的列。"""
    out: Dict[str, int] = {}
    cells = [_norm(h) for h in header]
    for field, aliases in CONTRACT_FIELD_ALIASES.items():
        norm_aliases = [_norm(a) for a in aliases]
        for i, cell in enumerate(cells):
            if cell and any(a in cell for a in norm_aliases):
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


def parse_contract_rows(values: List[List], header_idx: int, colmap: Dict[str, int]) -> List[dict]:
    """表头下每数据行 → 合同头 dict(7 字段)。合同范围+供应商+金额全空的行跳过。"""
    out: List[dict] = []
    for r in range(header_idx + 1, len(values or [])):
        row = values[r]

        def g(field, _row=row):
            i = colmap.get(field)
            if i is None or not (0 <= i < len(_row)) or _row[i] is None:
                return ""
            return str(_row[i]).strip()

        rec = {f: g(f) for f in CONTRACT_FIELD_ALIASES}
        if not (rec["scope"] or rec["vendor"] or rec["amount"]):
            continue
        out.append(rec)
    return out


def parse_amount(text) -> "float | None":
    """"$12,300.50" / "12300" → float; 空/非数 → None。"""
    s = str(text or "").strip().replace(",", "").replace("$", "").replace("￥", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None
