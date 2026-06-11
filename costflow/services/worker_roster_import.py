"""工人名单 Excel 导入解析(大改造III req#7) —— 纯函数, 无 Qt / 无 openpyxl。

owner 要工人名单视角能像项目信息/供应商那样「从 Excel 导入」。本模块只做**解析**: 把一张
二维单元格表(``rows`` = 每行一个 cell 列表, openpyxl 读出后传入)按表头映射成工人记录列表。
列名中英皆可(工人姓名/姓名/Name、工种/Trade、日薪/Day Rate、时薪/Hour Rate、Cost Code)。
落库(去重/识别工种→Cost Code/upsert)在控制器, 保持本层可单测。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence

# 各字段的候选表头(规范化后小写比对)。
_NAME_HEADERS = {"工人姓名", "姓名", "工人", "name", "worker", "worker name", "工人名称"}
_TRADE_HEADERS = {"工种", "labor trade", "trade", "工种类别", "工种名称", "labortrade"}
_DAY_HEADERS = {"日薪", "day rate", "dayrate", "日工资", "日单价"}
_HOUR_HEADERS = {"时薪", "hour rate", "hourrate", "时工资", "小时工资", "时单价"}
_CODE_HEADERS = {"cost code", "costcode", "科目", "科目代码", "工人对应cost code", "对应cost code"}


def _norm(value: object) -> str:
    return " ".join(str(value if value is not None else "").split()).strip().lower()


@dataclass
class WorkerImportRow:
    worker_name: str
    labor_trade: str = ""
    scope_cost_code: str = ""
    day_rate: Optional[float] = None
    hour_rate: Optional[float] = None


def _to_rate(value: object) -> Optional[float]:
    text = str(value if value is not None else "").replace(",", "").replace("$", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _find_header(rows: Sequence[Sequence[object]]) -> Optional[int]:
    """找含「姓名」类列的表头行(前 10 行内); 找不到返回 None。"""
    for i, row in enumerate(rows[:10]):
        cells = {_norm(c) for c in (row or [])}
        if cells & _NAME_HEADERS:
            return i
    return None


def parse_worker_rows(rows: Sequence[Sequence[object]]) -> List[WorkerImportRow]:
    """解析工人名单表 → ``[WorkerImportRow]``(跳过姓名为空的行)。

    需要一行表头含「工人姓名/姓名/Name」之一; 其余列(工种/日薪/时薪/Cost Code)按表头识别, 缺则空。
    无表头 → 返回空列表(让控制器提示「未识别到工人姓名列」)。
    """
    rows = list(rows or [])
    h = _find_header(rows)
    if h is None:
        return []
    header = [_norm(c) for c in (rows[h] or [])]
    col_name = col_trade = col_day = col_hour = col_code = None
    for idx, label in enumerate(header):
        if col_name is None and label in _NAME_HEADERS:
            col_name = idx
        elif col_trade is None and label in _TRADE_HEADERS:
            col_trade = idx
        elif col_day is None and label in _DAY_HEADERS:
            col_day = idx
        elif col_hour is None and label in _HOUR_HEADERS:
            col_hour = idx
        elif col_code is None and label in _CODE_HEADERS:
            col_code = idx
    if col_name is None:
        return []

    def _cell(row, idx):
        if idx is None or idx >= len(row):
            return ""
        return row[idx]

    out: List[WorkerImportRow] = []
    for row in rows[h + 1 :]:
        row = list(row or [])
        name = str(_cell(row, col_name) or "").strip()
        if not name:
            continue
        out.append(
            WorkerImportRow(
                worker_name=name,
                labor_trade=str(_cell(row, col_trade) or "").strip(),
                scope_cost_code=str(_cell(row, col_code) or "").strip(),
                day_rate=_to_rate(_cell(row, col_day)),
                hour_rate=_to_rate(_cell(row, col_hour)),
            )
        )
    return out
