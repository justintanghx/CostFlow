"""项目面积导入(owner #2 / M8): 解析「竖排」面积表 → 按 Project 列聚合到标准项目。

样表(导入面积.xlsx «Project Details»)列 = Name(属性名) | Notes(数值) | Remarks |
Parent items(子分组: Property/Building Summary / Lot N / Unit N) | Scope of Work | Project(项目名)。
每个项目下有若干属性行, 命名有两套写法(如 "First Floor (SF)" 与 "First Floor Area (SF)" 并存)。

owner 锁定规则:
  * 按 **Project** 列匹配标准项目; 同一 Project 下多个 Unit/Lot 的**面积求和**(sum);
  * 属性类(Construction Type / Zone / Occupancy Group / 项目类型)取非空值(take);
  * 项目类型 ← "Construction" 行(值如 SFH, 原样存);
  * 楼层数按最高有面积的楼层推导(三层有面积=3 / 二层=2 / 否则 1); 值可为 "No Second Floor" 等文本(忽略)。
纯函数、无 Qt / 无 DB(控制层 _v2_import_project_areas 选文件/匹配项目/写 ProjectProfile)。
"""

from __future__ import annotations

import re
from typing import Dict, List, Tuple

# 表头列别名: name=属性名列, value=数值/文本列, project=项目名列。
AREA_COL_ALIASES = {
    "name": ["name", "属性", "名称", "item"],
    "value": ["notes", "value", "面积", "数值", "值"],
    "project": ["project", "项目", "标准项目"],
}

# 属性名前缀 → (ProjectProfile 字段, 模式)。mode: "sum"=跨 Unit/Lot 求和; "take"=取非空值。
# 顺序即匹配优先级(更具体的前缀在前: "construction type" 必须先于 "construction")。
AREA_FIELD_RULES: List[Tuple[str, str, str]] = [
    ("construction type", "construction_type", "take"),
    ("construction", "project_type", "take"),
    ("occupancy group", "occupancy_group", "take"),
    ("zone", "zone", "take"),
    ("lot size", "plot_area", "sum"),
    ("total main house floor area", "main_living_area", "sum"),
    ("main house living area", "main_living_area", "sum"),
    ("first floor", "main_floor_1_area", "sum"),
    ("second floor", "main_floor_2_area", "sum"),
    ("third floor", "main_floor_3_area", "sum"),
    ("garage", "main_garage_area", "sum"),
    ("front porch", "main_porch_area", "sum"),
    ("covered porch", "main_porch_area", "sum"),
    ("covered patio", "main_porch_area", "sum"),
    ("porch", "main_porch_area", "sum"),
    ("adu", "adu_living_area", "sum"),
]

_TEXT_TAKE_FIELDS = {"construction_type", "project_type", "occupancy_group", "zone"}
_NUM_RE = re.compile(r"-?\d[\d,]*\.?\d*")


def _norm(v) -> str:
    return str(v or "").strip().casefold()


def detect_area_columns(header: List) -> Dict[str, int]:
    """表头行 → ``{name/value/project: 列号}``(子串匹配, 每项取最先命中)。"""
    out: Dict[str, int] = {}
    cells = [_norm(h) for h in header]
    for field, aliases in AREA_COL_ALIASES.items():
        na = [_norm(a) for a in aliases]
        for i, c in enumerate(cells):
            if c and any(a in c for a in na):
                out[field] = i
                break
    return out


def field_and_mode(name) -> Tuple[str, str]:
    """属性名 → (字段, 模式)。无对应=("", "")。前缀匹配, 避免「Total Building Area」「Lot
    Coverage」「Total Area Incl. Garage」「Proposed FAR」等无关属性被误入。"""
    n = _norm(name)
    for prefix, field, mode in AREA_FIELD_RULES:
        if n.startswith(prefix):
            return field, mode
    return "", ""


def _to_float(v):
    """从单元格提取首个数字: "9615 SF"→9615 / "1,234.5"→1234.5 / "No Garage"→None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = _NUM_RE.search(str(v))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def parse_area_rows(values: List[List], name_col, value_col, project_col) -> Dict[str, Dict]:
    """竖排面积表 → ``{Project名: {字段: 值}}``。面积字段跨 Unit/Lot 求和、文本属性取非空值,
    并派生 floor_count(楼层数)。"""
    acc: Dict[str, Dict] = {}
    for row in values or []:

        def cell(i, _row=row):
            return _row[i] if (i is not None and 0 <= i < len(_row)) else None

        proj = str(cell(project_col) or "").strip()
        if not proj:
            continue
        field, mode = field_and_mode(cell(name_col))
        if not field:
            continue
        bucket = acc.setdefault(proj, {})
        if mode == "take" and field in _TEXT_TAKE_FIELDS:
            txt = str(cell(value_col) or "").strip()
            if txt:
                bucket[field] = txt
            continue
        num = _to_float(cell(value_col))  # sum 字段(含 plot_area)
        if num is None:
            continue
        bucket[field] = round(float(bucket.get(field) or 0.0) + num, 2)
    # 派生 floor_count: 最高有面积的楼层。
    for bucket in acc.values():
        f3 = float(bucket.get("main_floor_3_area") or 0.0)
        f2 = float(bucket.get("main_floor_2_area") or 0.0)
        f1 = float(bucket.get("main_floor_1_area") or 0.0)
        if f3 > 0:
            bucket["floor_count"] = 3
        elif f2 > 0:
            bucket["floor_count"] = 2
        elif f1 > 0 or float(bucket.get("main_living_area") or 0.0) > 0:
            bucket["floor_count"] = 1
    return acc
