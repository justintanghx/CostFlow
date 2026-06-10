"""中→英筛选同义词（动态成本大改造 II, 需求 R14）。

组合筛选 / 单元格下拉支持中文搜：用户**输中文** → 同时搜「中文原词」+「该中文词的多个
英文同义词」；**输英文** → 只搜英文(英文不扩展)。同义词来源 = 代码内置种子
``SEED_SYNONYMS``(随版本发布、稳定、覆盖建筑常见词) 与用户增量
(``db.FilterSynonymDAO``) 合并。

本模块**纯函数、无 Qt/无 DB**：DB 合并由调用方把 ``FilterSynonymDAO.all_synonyms(org)``
经 ``merged_synonyms(extra=...)`` 传入，再交给 ``expand_query(text, synonyms=...)``。
接线点(M11)：``views/grid.py`` 的 ``FilterDropdownEditor._filter`` /
``MultiFilterDropdownEditor._filter``、组合筛选谓词、``filter_terms``。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

# 内置种子：覆盖建筑业常见工种 / 材料 / 状态。一个中文词 → 多个英文词(尽量丰富)。
# 用户可经 FilterSynonymDAO 继续增量，无需改码。
SEED_SYNONYMS: Dict[str, List[str]] = {
    # —— 工种 / 人工 ——
    "木工": ["carpenter", "carpentry", "framing", "framer", "wood"],
    "钢筋": ["rebar", "reinforcement", "reinforcing steel", "steel bar"],
    "混凝土": ["concrete", "cast in place", "cip"],
    "水泥": ["cement", "concrete"],
    "水电": ["plumbing", "electrical", "mep", "mechanical electrical plumbing"],
    "水管": ["plumbing", "plumber", "pipe", "piping"],
    "管道": ["plumbing", "pipe", "piping"],
    "电工": ["electrical", "electrician", "electric"],
    "油漆": ["paint", "painting", "painter"],
    "粉刷": ["paint", "painting", "plaster"],
    "屋顶": ["roof", "roofing"],
    "屋面": ["roof", "roofing"],
    "门窗": ["door", "window", "doors and windows"],
    "地板": ["floor", "flooring"],
    "瓷砖": ["tile", "tiling", "ceramic tile"],
    "保温": ["insulation", "insulating"],
    "石膏板": ["drywall", "gypsum board", "sheetrock"],
    "框架": ["framing", "frame"],
    "基础": ["foundation", "footing"],
    "土方": ["excavation", "earthwork", "grading"],
    "暖通": ["hvac", "heating ventilation air conditioning", "mechanical"],
    "空调": ["air conditioning", "hvac", "ac"],
    "防水": ["waterproofing", "waterproof", "moisture"],
    "外墙": ["exterior wall", "siding", "facade"],
    "内墙": ["interior wall", "partition"],
    "橱柜": ["cabinet", "cabinetry", "casework"],
    "台面": ["countertop", "counter"],
    "楼梯": ["stair", "staircase", "stairway"],
    "栏杆": ["railing", "guardrail", "handrail"],
    "景观": ["landscape", "landscaping"],
    "围栏": ["fence", "fencing"],
    "车库": ["garage"],
    "门廊": ["porch"],
    "阳台": ["balcony", "deck"],
    "甲板": ["deck"],
    "清洁": ["cleaning", "clean up", "janitorial"],
    "拆除": ["demolition", "demo"],
    # —— 材料 / 通用 ——
    "材料": ["material", "materials"],
    "人工": ["labor", "labour"],
    "分包": ["subcontractor", "sub", "subcontract"],
    "分包商": ["subcontractor", "sub", "subcontract"],
    "管理费": ["overhead", "management fee", "general conditions"],
    "许可": ["permit"],
    "设计": ["design", "architectural"],
    "检测": ["inspection", "testing"],
    "其他": ["other", "misc", "miscellaneous"],
    # —— 状态 ——
    "完成": ["complete", "completed", "done", "finished"],
    "进行中": ["in progress", "ongoing", "wip"],
    "待定": ["pending", "tbd"],
}


# 用户增量同义词(来自 FilterSynonymDAO), 由 app 在加载/字典变更时经 set_user_synonyms 注入;
# 与 SEED 合并后缓存, 供单元格下拉/组合筛选直接调用(无 DB 依赖)。
_USER_SYNONYMS: Dict[str, List[str]] = {}
_ACTIVE_CACHE: Optional[Dict[str, List[str]]] = None


def set_user_synonyms(extra: Optional[Dict[str, Sequence[str]]] = None) -> None:
    """注入用户增量同义词(通常 ``FilterSynonymDAO.all_synonyms(org)``)并清缓存。"""
    global _USER_SYNONYMS, _ACTIVE_CACHE
    _USER_SYNONYMS = {
        str(k).strip(): [str(x).strip() for x in (v or []) if str(x).strip()]
        for k, v in (extra or {}).items()
        if str(k or "").strip()
    }
    _ACTIVE_CACHE = None


def _active_synonyms() -> Dict[str, List[str]]:
    """当前生效的合并同义词(SEED + 用户增量), 缓存。"""
    global _ACTIVE_CACHE
    if _ACTIVE_CACHE is None:
        _ACTIVE_CACHE = merged_synonyms(_USER_SYNONYMS)
    return _ACTIVE_CACHE


def matches(haystack, query) -> bool:
    """选项/单元格文本 ``haystack`` 是否命中用户输入 ``query``。

    输中文 → 同时按中文原词 + 其英文同义词匹配; 输英文 → 按英文匹配; 空输入 → 全部命中。
    供 ``FilterDropdownEditor`` / ``MultiFilterDropdownEditor`` / 组合筛选统一调用(R14)。"""
    terms = expand_query(query)
    if not terms:
        return True
    low = str(haystack or "").casefold()
    return any(t in low for t in terms)


def _has_cjk(text: str) -> bool:
    return any("一" <= ch <= "鿿" for ch in (text or ""))


def merged_synonyms(
    extra: Optional[Dict[str, Sequence[str]]] = None,
) -> Dict[str, List[str]]:
    """种子 + 用户增量(``extra``, 通常来自 ``FilterSynonymDAO.all_synonyms``)合并。

    用户行追加到种子同义词之后；不覆盖、只扩充(去重)。"""
    merged: Dict[str, List[str]] = {k: list(v) for k, v in SEED_SYNONYMS.items()}
    for zh, ens in (extra or {}).items():
        z = str(zh or "").strip()
        if not z:
            continue
        bucket = merged.setdefault(z, [])
        for en in ens or ():
            e = str(en or "").strip()
            if e and e not in bucket:
                bucket.append(e)
    return merged


def expand_query(
    text: str, *, synonyms: Optional[Dict[str, Sequence[str]]] = None
) -> List[str]:
    """把一个搜索词扩展成「待匹配词」列表(全部小写)。

    - **含中文**：返回 ``[原词]`` + 文本中出现的每个中文同义词条目对应的英文词。
    - **纯英文**：返回 ``[原词]``，不扩展(英文按原样搜)。

    调用方对每个返回词做 substring 命中即可(任一命中即算匹配)。``synonyms`` 省略时用
    内置种子；通常调用方传 ``merged_synonyms(dao.all_synonyms(org))``。最长中文词优先
    迭代，仅影响返回顺序(全部命中词都会加入，刻意求「广」)。"""
    raw = str(text or "").strip()
    if not raw:
        return []
    low = raw.casefold()
    if not _has_cjk(raw):
        return [low]
    table = synonyms if synonyms is not None else _active_synonyms()
    terms: List[str] = [low]
    for zh in sorted(table.keys(), key=len, reverse=True):
        if zh and zh in raw:
            for en in table[zh]:
                e = str(en or "").strip().casefold()
                if e and e not in terms:
                    terms.append(e)
    return terms
