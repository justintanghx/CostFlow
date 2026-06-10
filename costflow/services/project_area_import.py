"""项目面积导入(owner #2 / M8): 解析「竖排」面积表(每行=某地块的一个面积属性)→ 按地块名聚合。

样表(导入面积.xlsx «Project Details»)列 = Name(属性名) | Notes(数值) | … | Parent items
(所属地块名) | … | Project(母项目)。每个地块(如 "20888 CHERRYLAND - Lot 1")下有若干属性行:
"Lot Size (SF)"=地块面积 / "Main House Living Area (SF)"=主屋面积 / "Garage (SF)"=主屋车库 /
"ADU (SF)"=ADU面积 …。控制层按地块名匹配系统项目后经 ProjectProfileService 写字段。纯函数。
"""

from __future__ import annotations

from typing import Dict, List

# 表头列别名: name=属性名列, value=数值列, parent=所属地块名列。
AREA_COL_ALIASES = {
    "name": ["name", "属性", "名称", "item"],
    "value": ["notes", "value", "面积", "数值", "值"],
    "parent": ["parent items", "parent", "lot", "所属", "地块", "上级"],
}


def _norm(v) -> str:
    return str(v or "").strip().casefold()


def detect_area_columns(header: List) -> Dict[str, int]:
    """表头行 → ``{name/value/parent: 列号}``(子串匹配, 每项取最先命中)。"""
    out: Dict[str, int] = {}
    cells = [_norm(h) for h in header]
    for field, aliases in AREA_COL_ALIASES.items():
        na = [_norm(a) for a in aliases]
        for i, c in enumerate(cells):
            if c and any(a in c for a in na):
                out[field] = i
                break
    return out


def field_for_attribute(name) -> str:
    """属性名 → ProjectProfile 字段(无对应=空)。用前缀匹配避免「Total Area Incl. Garage」(以
    total 开头)误入车库;无对应字段的属性(如 Percentage/Floor Area Ratio/Lot Coverage)被忽略。"""
    n = _norm(name)
    if n.startswith("lot size"):
        return "plot_area"  # 地块面积
    if n.startswith("main house living area") or n.startswith("main living area"):
        return "main_living_area"  # 主屋(生活)面积
    if n.startswith("first floor"):
        return "main_floor_1_area"  # 一层面积
    if n.startswith("second floor"):
        return "main_floor_2_area"  # 二层面积
    if n.startswith("garage"):
        return "main_garage_area"  # 主屋车库
    if n.startswith("covered patio"):
        return "main_porch_area"  # 门廊/露台
    if n.startswith("adu"):
        return "adu_living_area"  # ADU 面积
    return ""


def _to_float(v):
    s = str(v or "").strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_area_rows(values: List[List], name_col, value_col, parent_col) -> Dict[str, Dict[str, float]]:
    """竖排面积表 → ``{地块名: {profile字段: 数值}}``。只保留能映到字段且数值可解析的行。"""
    out: Dict[str, Dict[str, float]] = {}
    for row in values or []:

        def cell(i, _row=row):
            return _row[i] if (i is not None and 0 <= i < len(_row)) else None

        parent = str(cell(parent_col) or "").strip()
        field = field_for_attribute(cell(name_col))
        if not parent or not field:
            continue
        num = _to_float(cell(value_col))
        if num is None:
            continue
        out.setdefault(parent, {})[field] = num
    return out
