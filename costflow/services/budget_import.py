"""Strict Budget CSV/Excel import.

The importer deliberately separates reading, mapping, validation and writing:
no row reaches SQLite until the whole file has passed structural and value
checks. This avoids partial imports and keeps malformed files from polluting
the cost-accounting baseline.
"""

from __future__ import annotations

import csv
import os
import re
import time
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd

from costflow.db import Database
from costflow.services.cost_code_utils import looks_like_cost_code, normalise_cost_code


# Header aliases per target field — first match wins (existing aliases kept first
# so the tested importer's behaviour is unchanged; common real-world synonyms
# 如 Name/UoM/Amount/Price 追加在后, 以提升项目预算导入的自动识别命中率)。
ALIASES: Dict[str, Tuple[str, ...]] = {
    "cost_code":  ("cost code", "cost codes", "cost_code", "costcode", "costcodes",
                   "科目代码", "科目编码", "科目码", "成本科目", "code", "codes", "科目"),
    "item":       ("item", "budget item", "清单项", "预算清单项", "name", "项目名称", "名称"),
    "description": ("description", "desc", "清单说明", "说明", "描述"),
    "quantity":   ("quantity", "qty", "数量", "工程量"),
    "unit":       ("unit", "单位", "uom", "u/m", "计量单位"),
    "unit_price": ("unit price", "unit_price", "rate", "单价", "price"),
    "budget":     ("budget", "budget amount", "total budget", "总价", "预算", "预算金额",
                   "amount", "金额", "total", "total amount", "合计"),
    "remark":     ("remark", "note", "备注", "预算备注", "notes", "comment"),
}


@dataclass
class BudgetImportReport:
    rows_imported: int = 0
    rows_skipped: int = 0
    matched_columns: Dict[str, str] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    needs_manual_mapping: bool = False
    source_columns: List[str] = field(default_factory=list)
    preview_rows: List[Dict[str, object]] = field(default_factory=list)


def detect_columns(source_columns: List[str]) -> Dict[str, str]:
    """Best-effort header-alias detection. Returns ``{field: source_col}``.

    Missing fields are omitted, not blank, so the caller can detect if a
    required field couldn't be located.
    """
    out: Dict[str, str] = {}
    normalised = {str(c).strip().casefold(): str(c) for c in source_columns}
    for key, alias_set in ALIASES.items():
        for alias in alias_set:
            hit = normalised.get(alias.casefold())
            if hit:
                out[key] = hit
                break
    return out


def read_tabular_file(path: str) -> Tuple[Optional[pd.DataFrame], Optional[str]]:
    """Read a CSV/XLS/XLSX file and return ``(df, error)``.

    Extension checks are not trusted as validation; parser errors are surfaced
    so callers can stop before mapping or writing.
    """
    if not path or not os.path.isfile(path):
        return None, "文件不存在。"
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in {".xlsx", ".xlsm", ".xltx", ".xltm"}:
            df = pd.read_excel(path, engine="openpyxl")
        elif ext == ".xls":
            df = pd.read_excel(path)
        elif ext == ".csv":
            df = _read_csv(path)
        else:
            return None, "文件格式不支持，只允许 CSV、XLS、XLSX。"
    except Exception as e:
        return None, f"读取失败: {e}"
    if df is None or df.empty:
        return None, "文件为空或没有可读取的数据行。"
    df = df.dropna(how="all")
    if df.empty:
        return None, "文件只有空白行，未发现有效数据。"
    if not any(str(c).strip() for c in df.columns):
        return None, "文件缺少表头行。"
    return df, None


def _read_csv(path: str) -> pd.DataFrame:
    encodings = ("utf-8-sig", "utf-8", "gb18030", "gbk")
    last_error: Optional[Exception] = None
    for enc in encodings:
        try:
            with open(path, "r", encoding=enc, newline="") as fh:
                sample = fh.read(4096)
                fh.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
                    sep = dialect.delimiter
                except csv.Error:
                    sep = ","
                return pd.read_csv(fh, sep=sep)
        except UnicodeDecodeError as e:
            last_error = e
            continue
    if last_error:
        raise last_error
    return pd.read_csv(path)


def import_budget_file(
    excel_path: str,
    db: Database,
    *,
    project_key: str = "*",
    column_map: Optional[Dict[str, str]] = None,
    valid_cost_codes: Optional[Iterable[str]] = None,
) -> BudgetImportReport:
    """Read a budget file and upsert into ``budgets`` after strict validation.

    ``column_map`` overrides the auto-detected mapping (used when the user
    manually picks columns via :class:`ColumnMappingDialog`).
    """
    report = BudgetImportReport()
    df, read_error = read_tabular_file(excel_path)
    if read_error:
        report.errors.append(read_error)
        return report

    assert df is not None
    report.source_columns = [str(c) for c in df.columns]
    auto = detect_columns(report.source_columns)
    mapping = {**auto, **(column_map or {})}
    report.matched_columns = mapping

    if _mapping_needs_manual_help(mapping):
        report.needs_manual_mapping = True
        return report

    cleaned, validation_errors, skipped = _validate_budget_rows(
        df,
        mapping,
        valid_cost_codes=set(valid_cost_codes or ()),
    )
    report.rows_skipped = skipped
    report.preview_rows = cleaned[:10]
    if validation_errors:
        report.errors.extend(validation_errors)
        return report

    now = time.time()
    imported = 0
    with db.transaction() as conn:
        for cleaned_row in cleaned:
            code = str(cleaned_row["cost_code"])
            item = str(cleaned_row.get("item") or "")
            description = str(cleaned_row.get("description") or "")
            qty = cleaned_row.get("quantity")
            unit = str(cleaned_row.get("unit") or "")
            price = cleaned_row.get("unit_price")
            budget = cleaned_row.get("budget")
            remark = str(cleaned_row.get("remark") or "")
            conn.execute(
                """
                INSERT INTO budgets(project_key, cost_code, item, description,
                                    quantity, unit, unit_price, budget, remark, updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(project_key, cost_code) DO UPDATE SET
                    item=excluded.item,
                    description=excluded.description,
                    quantity=excluded.quantity,
                    unit=excluded.unit,
                    unit_price=excluded.unit_price,
                    budget=excluded.budget,
                    remark=excluded.remark,
                    updated_at=excluded.updated_at
                """,
                (project_key, code, item, description, qty, unit, price, budget, remark, now),
            )
            imported += 1

    report.rows_imported = imported
    return report


def _mapping_needs_manual_help(mapping: Dict[str, str]) -> bool:
    if "cost_code" not in mapping:
        return True
    has_budget = bool(mapping.get("budget"))
    has_calc = bool(mapping.get("quantity") and mapping.get("unit_price"))
    return not (has_budget or has_calc)


def _validate_budget_rows(
    df: pd.DataFrame,
    mapping: Dict[str, str],
    *,
    valid_cost_codes: Sequence[str],
) -> Tuple[List[Dict[str, object]], List[str], int]:
    errors: List[str] = []
    cleaned: List[Dict[str, object]] = []
    skipped = 0
    seen_codes: Dict[str, int] = {}
    valid_lookup = {str(c).strip() for c in valid_cost_codes if str(c).strip()}

    def col(name: str) -> Optional[str]:
        mapped = mapping.get(name)
        return mapped if mapped in df.columns else None

    cc_col = col("cost_code")
    if not cc_col:
        return [], ["缺少必填字段 Cost Code。"], 0

    for row_no, row in df.iterrows():
        excel_row = int(row_no) + 2
        raw_code = _as_text(row.get(cc_col))
        if not raw_code:
            skipped += 1
            continue
        code = _normalise_cost_code(raw_code)
        if not _looks_like_cost_code(code):
            errors.append(f"第 {excel_row} 行 Cost Code 格式非法: {raw_code}")
            continue
        if valid_lookup and code not in valid_lookup and raw_code not in valid_lookup:
            errors.append(f"第 {excel_row} 行 Cost Code 不在科目释义表中: {raw_code}")
            continue
        if code in seen_codes:
            errors.append(f"第 {excel_row} 行 Cost Code 与第 {seen_codes[code]} 行重复: {code}")
            continue
        seen_codes[code] = excel_row

        qty = _as_float(row.get(col("quantity"))) if col("quantity") else None
        price = _as_float(row.get(col("unit_price"))) if col("unit_price") else None
        budget = _as_float(row.get(col("budget"))) if col("budget") else None
        if budget is None and qty is not None and price is not None:
            budget = round(qty * price, 2)
        if budget is None:
            errors.append(f"第 {excel_row} 行缺少有效预算金额，且无法由 工程量 × 单价 计算。")
            continue
        if budget < 0:
            errors.append(f"第 {excel_row} 行预算金额不能为负数: {budget}")
            continue

        cleaned.append({
            "cost_code": code,
            "item": _limit_text(_as_text(row.get(col("item"))) if col("item") else ""),
            "description": _limit_text(_as_text(row.get(col("description"))) if col("description") else ""),
            "quantity": qty,
            "unit": _limit_text(_as_text(row.get(col("unit"))) if col("unit") else "", 50),
            "unit_price": price,
            "budget": budget,
            "remark": _limit_text(_as_text(row.get(col("remark"))) if col("remark") else ""),
        })

    if not cleaned and not errors:
        errors.append("未发现可导入的 Budget 数据行。")
    return cleaned, errors, skipped


def _normalise_cost_code(value: str) -> str:
    return normalise_cost_code(_as_text(value))


def _looks_like_cost_code(value: str) -> bool:
    return looks_like_cost_code(value)


def _as_float(value) -> Optional[float]:
    if value is None or (isinstance(value, float) and value != value):  # NaN
        return None
    try:
        text = str(value).replace(",", "").replace("$", "").replace("￥", "").strip()
        if text.endswith("%"):
            text = text[:-1].strip()
        if text in {"", "-", "--"}:
            return None
        return float(text)
    except (ValueError, AttributeError):
        return None


def _as_text(value) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    return "" if text.casefold() in {"nan", "none", "nat"} else text


def _limit_text(value: str, max_len: int = 1000) -> str:
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value or "").strip()
    return text[:max_len]
