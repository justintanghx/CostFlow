"""工人名单 Excel 导入解析(大改造III req#7) —— 纯函数, 无 Qt / 无 openpyxl。

owner 要工人名单视角能像项目信息/供应商那样「从 Excel 导入」。本模块只做**解析**: 把一张
二维单元格表(``rows`` = 每行一个 cell 列表, openpyxl 读出后传入)按表头映射成工人记录列表。
列名中英皆可(工人姓名/姓名/Name、工种/Trade、日薪/Day Rate、时薪/Hour Rate、Cost Code)。
落库(去重/识别工种→Cost Code/upsert)在控制器, 保持本层可单测。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Sequence

# 各字段的候选表头(规范化后小写比对)。
_NAME_HEADERS = {"工人姓名", "姓名", "工人", "name", "worker", "worker name", "工人名称"}
# 条11-1: owner 真实名单(Sheet6)的工种列表头叫「工作岗位/职责」, 不在旧同义词里→整列被丢。
# 扩同义词 + 关键词兜底, 容错各种叫法(岗位/职责/职务/专业/工作内容…)。
_TRADE_HEADERS = {
    "工种",
    "labor trade",
    "trade",
    "工种类别",
    "工种名称",
    "labortrade",
    "工作岗位/职责",
    "工作岗位",
    "岗位/职责",
    "岗位职责",
    "工作岗位/职务",
    "工作单位/职务",
    "职责",
    "职务",
    "岗位",
    "专业",
    "专业名称",
    "工种/专业",
    "工种专业",
    "工作内容",
    "position",
    "title",
    "role",
    "occupation",
    "job title",
}
# 表头里只要**含**这些关键词就当「工种」列(组合标题如"工作岗位/职责"也能命中)。
_TRADE_HEADER_KEYWORDS = (
    "工种",
    "岗位",
    "职责",
    "职务",
    "专业",
    "工作内容",
    "trade",
    "position",
    "occupation",
)
_DAY_HEADERS = {"日薪", "day rate", "dayrate", "日工资", "日单价"}
_HOUR_HEADERS = {"时薪", "hour rate", "hourrate", "时工资", "小时工资", "时单价"}
_CODE_HEADERS = {"cost code", "costcode", "科目", "科目代码", "工人对应cost code", "对应cost code"}

# 无表头名单的兜底: 这些 col0 文字不是工人姓名(避免误把表头/序号当人)。
_NOT_A_NAME = _NAME_HEADERS | {"序号", "no", "no.", "#", "项目", "合计", "总计"}
# 形如 06-11-0010 / 006-1110 / 06-11 的 Cost Code(纯位置兜底时用来认出"科目"列)。
_CODE_VALUE_RE = re.compile(r"^\d{2,3}-\d{2,4}(-\d{2,4})?$")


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


def _looks_like_code(value: object) -> bool:
    return bool(_CODE_VALUE_RE.match(str(value if value is not None else "").strip()))


def _is_trade_header(label: str) -> bool:
    """规范化表头是否为「工种」列(精确同义词 或 含关键词)。条11-1。"""
    if label in _TRADE_HEADERS:
        return True
    return any(k in label for k in _TRADE_HEADER_KEYWORDS)


def _parse_positional(rows: Sequence[Sequence[object]]) -> List[WorkerImportRow]:
    """无表头名单兜底(owner 真实「工人名单」表即首行就是数据: 姓名/工种/Cost Code)。

    规则: 第 1 列 = 工人姓名; 其余列里命中率最高的「像 Cost Code」的列 = scope_cost_code;
    余下首个有文本的列 = 工种。跳过空行、纯数字行、明显非姓名(表头/序号)的行。
    """
    data = [list(r or []) for r in rows if any(str(c or "").strip() for c in (r or []))]
    if not data:
        return []
    width = max(len(r) for r in data)
    code_col = None
    best = 0
    for c in range(1, width):
        hits = sum(1 for r in data if c < len(r) and _looks_like_code(r[c]))
        if hits > best:
            best, code_col = hits, c
    # 安全闸: 没有「像 Cost Code」的列 → 不像工人名单, 不乱猜(让控制器提示用户加表头)。
    if code_col is None:
        return []
    trade_col = None
    for c in range(1, width):
        if c == code_col:
            continue
        if any(
            str(r[c]).strip() and not isinstance(r[c], (int, float))
            for r in data
            if c < len(r) and r[c] is not None
        ):
            trade_col = c
            break

    def _cell(row, idx):
        if idx is None or idx >= len(row) or row[idx] is None:
            return ""
        return str(row[idx]).strip()

    out: List[WorkerImportRow] = []
    for row in data:
        name = _cell(row, 0)
        if not name or _norm(name) in _NOT_A_NAME or name.replace(".", "").isdigit():
            continue
        out.append(
            WorkerImportRow(
                worker_name=name,
                labor_trade=_cell(row, trade_col),
                scope_cost_code=_cell(row, code_col),
            )
        )
    return out


def parse_worker_rows(rows: Sequence[Sequence[object]]) -> List[WorkerImportRow]:
    """解析工人名单表 → ``[WorkerImportRow]``(跳过姓名为空的行)。

    需要一行表头含「工人姓名/姓名/Name」之一; 其余列(工种/日薪/时薪/Cost Code)按表头识别, 缺则空。
    条3: 无表头时(owner 真实名单首行就是数据), 回退按位置解析(姓名/工种/Cost Code), 不再返回空。
    """
    rows = list(rows or [])
    h = _find_header(rows)
    if h is None:
        return _parse_positional(rows)
    header = [_norm(c) for c in (rows[h] or [])]
    col_name = col_trade = col_day = col_hour = col_code = None
    for idx, label in enumerate(header):
        if col_name is None and label in _NAME_HEADERS:
            col_name = idx
        elif col_trade is None and _is_trade_header(label):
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
