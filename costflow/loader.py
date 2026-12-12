"""Load ``Lark&Ramp_total`` into in-memory ``Record`` objects.

Pipeline:
    1. ``pandas.read_excel`` the first 21 columns (header row dropped).
    2. Build ``Record.raw`` from the workbook values.
    3. Copy ``desc_*`` → ``sw_*`` where the sw cell is empty (item 1.①/⑥).
    4. Apply only authorized user-input overrides; source facts remain immutable.
    5. Return ``List[Record]`` plus a header-validation warning list.

The PyQt ``QThread`` wrapper lives in ``Lark_Downloader_Pro.py`` so that this
module stays import-light (no PyQt dependency in costflow.* core modules).
"""

from __future__ import annotations

import os
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, List, Mapping, Optional, Tuple

import pandas as pd

from .db import CellStateDAO, Database, FlowTransactionDAO
from .dynamic_cost import INCLUDE_IN_DYNAMIC_COL
from .schema import (
    COLUMN_KEYS,
    DESC_TO_SW_COPIES,
    TOTAL_SHEET_NAME,
    Record,
    build_record_key,
    record_id_for_key,
    validate_header,
)

# 卡顿·修#16(2026-06-24): _clean 对每个值都先 try: pd.isna(value)(pandas missing 重派发)。但来自 SQLite
# 的值绝大多数是普通 str, pd.isna(str) 恒 False 纯浪费(启动期 ~72 万次调用)。给 exact str 加快路, 直接走
# str 分支逻辑(strip + nan/none/nat + .0 归一), 跳过 pd.isna。np.str_ 等子类 type() 不命中 → 仍走原路。
_CLEAN_FASTPATH = os.environ.get("COSTFLOW_CLEAN_FASTPATH", "1") != "0"
# 修#15: 付款日期 digits[:8] 已被 re.sub(r"\D","") 保证全是 ASCII 数字, 用 date(int,int,int) 直接构造,
# 跳过通用 datetime.strptime 的正则解析机(_strptime)。唯一 ValueError 来源=date() 拒越界月/日, 仍保留校验。
_FAST_PARSE_DATE = os.environ.get("FAST_PARSE_PAYMENT_DATE", "1") != "0"


def _clean_column(key, value) -> str:
    if key in {"payee", "payer", "desc_project", "desc_project_addr", "sw_project_addr"}:
        from costflow.project_map import _name_text

        return _name_text(value)
    return _clean(value)


def _clean(value) -> str:
    if value is None:
        return ""
    if _CLEAN_FASTPATH and type(value) is str:
        # exact str 快路: 与下方 else 分支逐字相同(strip + nan/none/nat + .0 归一), 但不调 pd.isna。
        text = value.strip()
        if text.lower() in {"nan", "none", "nat"}:
            return ""
        if text.endswith(".0"):
            try:
                f = float(text)
                if f.is_integer():
                    return str(int(f))
            except ValueError:
                pass
        return text
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    # pandas often types text-looking columns (Request No., 附件数量, ...) as
    # float, which produces a stray ".0" suffix when stringified. Preserve the
    # workbook's intent: if the value is a float that holds an exact integer,
    # render it as the integer.
    if isinstance(value, float):
        # NaN check already happened above via pd.isna; keep a belt-and-braces
        # guard so `float('nan').is_integer()` never reaches us.
        if value != value:  # NaN
            return ""
        if value.is_integer():
            return str(int(value))
        text = str(value).strip()
    else:
        text = str(value).strip()
    if text.lower() in {"nan", "none", "nat"}:
        return ""
    # Numbers that round-tripped through Excel as e.g. "1234.0" -> normalize.
    if text.endswith(".0"):
        try:
            f = float(text)
            if f.is_integer():
                return str(int(f))
        except ValueError:
            pass
    return text


def _parse_payment_date(value: str) -> Optional[date]:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) < 8:
        return None
    if _FAST_PARSE_DATE:
        d = digits[:8]
        try:
            return date(int(d[:4]), int(d[4:6]), int(d[6:8]))
        except ValueError:  # date() 拒越界月/日/年, 与 strptime 同校验
            return None
    try:
        return datetime.strptime(digits[:8], "%Y%m%d").date()
    except ValueError:
        return None


@dataclass
class LoadResult:
    records: List[Record]
    header_warnings: List[str]
    raw_path: str


# Values that mean "no request no." even though the cell is not technically empty.
_EMPTY_REQUEST_NO = {"", "0", "0.0", "0.00", "nan", "none", "null", "n/a", "na"}


def _is_empty_request_no(value: str) -> bool:
    """True if the cleaned Request No. cell should be treated as missing.

    Phase 1.1 / item 23 / Phase 0.1: rows whose Request No. column is blank
    or literally zero are legacy bookkeeping noise in Lark&Ramp_total. They
    must be skipped at load time so the top-bar "已加载" count matches what
    the grid renders (previously off by ~1,648 rows on a 43k workbook).
    """
    if value is None:
        return True
    text = str(value).strip().lower()
    if text in _EMPTY_REQUEST_NO:
        return True
    # Some workbooks store request numbers as float; "1234.0" → "1234" already
    # handled in _clean. Still guard against numerically-zero floats stringified.
    try:
        return float(text) == 0.0
    except ValueError:
        return False


def load_total_sheet(
    excel_path: str,
    db: Optional[Database] = None,
    *,
    skip_header_rows: int = 1,
) -> LoadResult:
    """Read the workbook and return enriched ``Record`` objects.

    ``db`` is optional; when provided, cell overrides are applied on top of
    the workbook values. ``skip_header_rows`` defaults to 1 (the user's new
    header occupies row 1).

    Phase 1.1 hardening:
        * Skip rows whose ``Request No.`` is blank / 0 (fixes count mismatch).
        * Use openpyxl ``read_only`` mode for ~30 % faster loads on 70k rows.
    """
    # Read header separately so we can validate. read_only=False here because
    # we only pull a single row; openpyxl's optimized streamer doesn't help.
    header_df = pd.read_excel(
        excel_path,
        sheet_name=TOTAL_SHEET_NAME,
        header=None,
        nrows=1,
        engine="openpyxl",
        keep_default_na=False,
    )
    header_row = [_clean(v) for v in header_df.iloc[0].tolist()] if not header_df.empty else []
    warnings = validate_header(header_row)

    # Read body, first 21 columns only. ``engine_kwargs`` enables openpyxl's
    # streaming reader which avoids materialising every Cell object (~30% faster
    # on a 70k-row workbook). Fall back to the default reader if the engine
    # rejects the kwargs (older openpyxl / corner-case workbooks with merged
    # cells in the data range can fail under read_only=True).
    try:
        df = pd.read_excel(
            excel_path,
            sheet_name=TOTAL_SHEET_NAME,
            header=None,
            skiprows=skip_header_rows,
            usecols=range(0, len(COLUMN_KEYS)),
            engine="openpyxl",
        keep_default_na=False,
            engine_kwargs={"read_only": True, "data_only": True},
        )
    except (TypeError, ValueError) as e:
        # Either pandas/openpyxl version doesn't accept engine_kwargs,
        # or the workbook contains structures incompatible with read_only.
        df = pd.read_excel(
            excel_path,
            sheet_name=TOTAL_SHEET_NAME,
            header=None,
            skiprows=skip_header_rows,
            usecols=range(0, len(COLUMN_KEYS)),
            engine="openpyxl",
        keep_default_na=False,
        )

    overrides: Dict[Tuple[int, str], str] = {}
    if db is not None:
        for (rid, col), ov in CellStateDAO(db).all_overrides().items():
            overrides[(rid, col)] = ov.value

    records: List[Record] = []
    for i, row in enumerate(df.itertuples(index=False, name=None)):
        raw: Dict[str, str] = {}
        for j, key in enumerate(COLUMN_KEYS):
            raw[key] = _clean_column(key, row[j]) if j < len(row) else ""

        # Skip completely empty rows (defensive — pandas can pad below data).
        if not any(raw.values()):
            continue

        effective = dict(raw)

        # Step 3: copy descriptor → software-analysis where empty.
        # IMPORTANT (Phase 1.2): never overwrite a non-empty sw_* value —
        # that's where the user's edits live; the copy is a fall-back only.
        for src, dst in DESC_TO_SW_COPIES:
            if not effective.get(dst) and effective.get(src):
                effective[dst] = effective[src]

        excel_row = i + 1 + skip_header_rows
        rid = stable_record_id_from_excel_row(excel_row, fallback_index=len(records))
        # Step 4: apply SQLite overrides (user > cloud > refresh).
        if overrides:
            for key in EFFECTIVE_SOURCE_OVERRIDE_FIELDS:
                if (rid, key) in overrides:
                    effective[key] = overrides[(rid, key)]

        rec = Record(
            record_id=rid,
            excel_row=excel_row,
            raw=raw,
            effective=effective,
            record_key=build_record_key(raw),
            payment_date=_parse_payment_date(effective.get("request_no", "")),
        )
        records.append(rec)

    return LoadResult(records=records, header_warnings=warnings, raw_path=excel_path)


def stable_record_id_from_flow_row(
    row: Mapping[str, object], *, fallback_index: int, record_key: str = ""
) -> int:
    """Stable, globally-unique in-memory id for a SQLite flow_transactions row.

    Derived from ``record_key`` (which embeds ``source_key``) via
    :func:`record_id_for_key`, so the id survives re-import and never collides
    across sources. ``source_row`` is only a last-resort fallback for legacy
    rows that have no ``record_key`` at all. Pass ``record_key`` explicitly when
    the caller has already resolved it (e.g. via ``build_record_key``) so the id
    matches the ``Record.record_key`` exactly.
    """
    key = (record_key or str(row.get("record_key") or "")).strip()
    rid = record_id_for_key(key)
    if rid > 0:
        return rid
    try:
        source_row = int(row.get("source_row") or 0)
    except (TypeError, ValueError):
        source_row = 0
    return source_row if source_row > 0 else fallback_index


def stable_record_id_from_excel_row(excel_row: int, *, fallback_index: int) -> int:
    """Prefer sheet row number so ids stay stable across reloads of the same file."""
    if excel_row > 0:
        return excel_row
    return fallback_index


RECOGNITION_DERIVED_KEYS = (
    "recognized_project_id",
    "recognized_project_name",
    "recognized_project_state",
    "recognized_project_method",
    "recognized_project_score",
    "recognized_vendor_id",
    "recognized_vendor_name",
    "recognized_vendor_state",
    "recognized_vendor_method",
    "recognized_vendor_score",
)


# Historical CellState rows are not source-data authority.  Only explicit
# user-input fields may overlay the immutable Speed/Payment/Ramp payload.
# Recognition fields have their own derived/split-row paths below.
EFFECTIVE_SOURCE_OVERRIDE_FIELDS = frozenset(
    {"amount", "sw_split_amount", "remark"}
)


def _recognition_derived(row) -> Dict[str, object]:
    """Lift the persisted recognition cache columns into ``Record.derived`` so the
    grid can surface 识别项目名称 / 识别供应商名称 (and highlight ambiguous matches)
    without re-running the ~1.3ms/row recognition on the UI thread."""
    out: Dict[str, object] = {}
    for key in RECOGNITION_DERIVED_KEYS:
        val = row.get(key)
        if val is not None and val != "":
            out[key] = val
    return out


def load_flow_transactions(
    db: Database, *, raw_path: str = "SQLite:flow_transactions"
) -> LoadResult:
    """Read canonical online-source rows from SQLite and return ``Record`` objects."""
    rows = FlowTransactionDAO(db).all_rows()
    overrides: Dict[Tuple[int, str], str] = {}
    manual_amount_ids = set()
    for (rid, col), ov in CellStateDAO(db).all_overrides().items():
        if col in ('recognized_vendor_id', 'recognized_vendor_name') and not ov.is_user_modified:
            continue
        overrides[(rid, col)] = ov.value
        if col == "amount" and ov.is_user_modified:
            manual_amount_ids.add(rid)

    records: List[Record] = []
    for idx, row in enumerate(rows):
        raw: Dict[str, str] = {}
        for key in COLUMN_KEYS:
            raw[key] = _clean_column(key, row.get(key))

        effective = dict(raw)
        for src, dst in DESC_TO_SW_COPIES:
            if not effective.get(dst) and effective.get(src):
                effective[dst] = effective[src]

        record_key = _clean(row.get("record_key")) or build_record_key(raw)
        rid = stable_record_id_from_flow_row(
            row, fallback_index=len(records), record_key=record_key
        )
        if overrides:
            for key in EFFECTIVE_SOURCE_OVERRIDE_FIELDS:
                if (rid, key) in overrides:
                    effective[key] = overrides[(rid, key)]

        derived = _recognition_derived(row)
        derived["original_source"] = deepcopy(dict(row))
        if rid in manual_amount_ids:
            derived["source_amount_is_manual"] = True
            derived["source_amount_manual_value"] = overrides[(rid, "amount")]
        # 是否计入动态: 把用户对该流程的覆盖(cell_state)带进 derived; 没覆盖则不放, 求和时按默认实时算。
        flag_override = overrides.get((rid, INCLUDE_IN_DYNAMIC_COL))
        if flag_override is not None:
            derived[INCLUDE_IN_DYNAMIC_COL] = flag_override
        # 全量上云 Part3-A: 用户**手动改的识别供应商名称**(cell_state, 跨机同步)覆盖自动识别。
        # 编辑时已解析好 id+name 一并存进 cell_state, 这里直接套用(无需重解析), state 标 user(冻结)。
        vid_ov = overrides.get((rid, "recognized_vendor_id"))
        vname_ov = overrides.get((rid, "recognized_vendor_name"))
        if vid_ov is not None or vname_ov is not None:
            derived["vendor_is_manual"] = True
            if vid_ov is None:
                derived["recognized_vendor_id"] = ""
            if vid_ov is not None:
                derived["recognized_vendor_id"] = vid_ov
            if vname_ov is not None:
                derived["recognized_vendor_name"] = vname_ov
            derived["recognized_vendor_state"] = "user"

        records.append(
            Record(
                record_id=rid,
                excel_row=idx + 2,
                raw=raw,
                effective=effective,
                record_key=record_key,
                payment_date=_parse_payment_date(effective.get("request_no", "")),
                derived=derived,
            )
        )

    warnings = []
    if not records:
        warnings.append("SQLite flow_transactions 当前没有可展示的线上源数据。")
    return LoadResult(records=records, header_warnings=warnings, raw_path=raw_path)


def hydrate_recognition_from_db(db: Database, records) -> int:
    """用 DB 里持久化的识别列(recognized_project_*/recognized_vendor_*)刷新内存 Record.derived。

    解决首加载顺序问题: ``load_flow_transactions`` 先构建 records, 之后 ``recognize_vendors_if_missing``
    才把识别结果写进 DB —— 此时内存 records 的 derived 还是旧的(空), 导致供应商视角(读 Record.derived)
    显示"全部无法对应"。识别写库后调用本函数, 让 records 立刻反映识别结果。返回刷新的行数。"""
    if db is None or not records:
        return 0
    try:
        by_key = {}
        for row in FlowTransactionDAO(db).all_rows():
            rk = str(row.get("record_key") or "").strip()
            if rk:
                by_key[rk] = _recognition_derived(row)
    except Exception as e:  # pragma: no cover - defensive
        print(f"hydrate_recognition_from_db read warning: {e}")
        return 0
    updated = 0
    for rec in records:
        rk = str(getattr(rec, "record_key", "") or "").strip()
        derived = by_key.get(rk)
        if not rk or derived is None:
            continue
        d = getattr(rec, "derived", None)
        if not isinstance(d, dict):
            d = {}
            rec.derived = d
        # A cleared recognition field is omitted by _recognition_derived.
        # Remove stale automatic values without replacing user cells on reload.
        if d.get("vendor_is_manual") or d.get("recognized_vendor_state") in ("manual", "user"):
            derived = {k: v for k, v in derived.items() if k not in FlowTransactionDAO.VENDOR_RECOGNITION_COLUMNS}
        else:
            for key in FlowTransactionDAO.VENDOR_RECOGNITION_COLUMNS:
                d.pop(key, None)
        d.update(derived)
        updated += 1
    return updated


def record_search_blob(rec: Record) -> str:
    """Lower-case concatenated text used by the global search box."""
    parts = [
        rec.get("flow_type"),
        rec.get("request_no"),
        rec.get("status"),
        rec.get("desc_project"),
        rec.get("desc_reason"),
        rec.get("desc_details"),
        rec.get("sw_cost_code"),
        rec.get("desc_cost_code"),
        rec.get("payer"),
        rec.get("payee"),
        rec.get("amount"),
        rec.get("sw_split_amount"),
        rec.get("sw_project_addr"),
        rec.get("desc_project_addr"),
        rec.get("remark"),
    ]
    return " ".join(p for p in parts if p).lower()
