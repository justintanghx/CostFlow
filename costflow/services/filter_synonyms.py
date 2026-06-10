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
    # —— 木作 / 框架 ——
    "木工": ["carpenter", "carpentry", "framing", "framer", "wood", "woodwork"],
    "木作": ["carpentry", "woodwork", "millwork", "joinery"],
    "细木工": ["millwork", "joinery", "finish carpentry"],
    "框架": ["framing", "frame"],
    "龙骨": ["framing", "stud", "furring", "joist"],
    "木材": ["lumber", "timber", "wood"],
    "胶合板": ["plywood"],
    "夹板": ["plywood"],
    # —— 钢筋 / 混凝土 / 砌筑 ——
    "钢筋": ["rebar", "reinforcement", "reinforcing steel", "steel bar"],
    "绑扎": ["tie", "rebar tying"],
    "预埋": ["embed", "embedded", "embedment"],
    "混凝土": ["concrete", "cast in place", "cip"],
    "浇筑": ["pour", "casting", "placement", "concrete pour"],
    "养护": ["curing", "cure"],
    "模板": ["formwork", "form", "shoring"],
    "拆模": ["form removal", "stripping"],
    "水泥": ["cement"],
    "砂浆": ["mortar", "grout"],
    "砂": ["sand"],
    "碎石": ["gravel", "crushed stone", "aggregate"],
    "石材": ["stone", "stonework"],
    "大理石": ["marble"],
    "花岗岩": ["granite"],
    "砌筑": ["masonry", "bricklaying"],
    "砌砖": ["masonry", "bricklaying", "brick"],
    "砖": ["brick", "block", "cmu"],
    "钢结构": ["steel structure", "structural steel", "steelwork"],
    "焊接": ["welding", "weld"],
    "钢": ["steel"],
    "铝": ["aluminum", "aluminium"],
    # —— 抹灰 / 涂装 / 饰面 ——
    "抹灰": ["plaster", "plastering", "rendering", "render", "stucco"],
    "灰泥": ["plaster", "stucco", "render"],
    "粉刷": ["paint", "painting", "plaster"],
    "找平": ["leveling", "screed", "skim"],
    "腻子": ["putty", "skim coat", "filler"],
    "油漆": ["paint", "painting", "painter"],
    "涂料": ["coating", "paint", "finish"],
    "乳胶漆": ["latex paint", "emulsion paint"],
    "墙纸": ["wallpaper", "wall covering"],
    "墙布": ["wall covering", "wallpaper"],
    "贴砖": ["tiling", "tile setting"],
    "瓷砖": ["tile", "tiling", "ceramic tile"],
    "地砖": ["floor tile", "tile"],
    "石膏板": ["drywall", "gypsum board", "sheetrock"],
    "吊顶": ["ceiling", "suspended ceiling", "drop ceiling"],
    "天花": ["ceiling", "suspended ceiling"],
    "隔墙": ["partition", "interior wall"],
    "隔断": ["partition"],
    "幕墙": ["curtain wall", "facade"],
    "玻璃": ["glass", "glazing"],
    "防腐": ["anticorrosion", "corrosion protection"],
    # —— 防水 / 保温 / 屋面 ——
    "防水": ["waterproofing", "waterproof", "moisture"],
    "防水卷材": ["membrane", "waterproofing membrane"],
    "保温": ["insulation", "insulating"],
    "隔热": ["insulation", "thermal insulation"],
    "隔音": ["acoustic", "soundproofing", "sound insulation"],
    "沥青": ["asphalt", "bitumen"],
    "屋顶": ["roof", "roofing"],
    "屋面": ["roof", "roofing"],
    "瓦": ["tile", "shingle", "roof tile"],
    "天沟": ["gutter"],
    "落水管": ["downspout", "downpipe"],
    "烟囱": ["chimney"],
    # —— 门窗 / 五金 / 装修 ——
    "门窗": ["door", "window", "doors and windows", "fenestration"],
    "门": ["door"],
    "窗": ["window"],
    "卷帘门": ["roller door", "roller shutter"],
    "五金": ["hardware"],
    "锁": ["lock", "lockset"],
    "栏杆": ["railing", "guardrail", "handrail"],
    "扶手": ["handrail", "railing"],
    "楼梯": ["stair", "staircase", "stairway"],
    "电梯": ["elevator", "lift"],
    "橱柜": ["cabinet", "cabinetry", "casework"],
    "衣柜": ["wardrobe", "closet"],
    "台面": ["countertop", "counter"],
    "地板": ["floor", "flooring"],
    "木地板": ["hardwood floor", "wood flooring"],
    "窗帘": ["curtain", "drapery", "blinds"],
    # —— 给排水 / 暖通 / 消防 ——
    "水电": ["plumbing", "electrical", "mep", "mechanical electrical plumbing"],
    "水管": ["plumbing", "plumber", "pipe", "piping"],
    "管道": ["plumbing", "pipe", "piping", "duct"],
    "给排水": ["plumbing", "water supply and drainage"],
    "排水": ["drainage", "drain", "sewer"],
    "雨水": ["stormwater", "rainwater"],
    "洁具": ["sanitary ware", "plumbing fixture", "fixtures"],
    "马桶": ["toilet", "water closet"],
    "水龙头": ["faucet", "tap"],
    "花洒": ["shower", "shower head"],
    "浴缸": ["bathtub", "tub"],
    "暖通": ["hvac", "heating ventilation air conditioning", "mechanical"],
    "空调": ["air conditioning", "hvac", "ac"],
    "通风": ["ventilation", "vent"],
    "采暖": ["heating", "heat"],
    "地暖": ["radiant floor heating", "underfloor heating"],
    "风管": ["duct", "ductwork"],
    "消防": ["fire protection", "fire fighting", "sprinkler"],
    "喷淋": ["sprinkler"],
    # —— 电气 / 弱电 ——
    "电工": ["electrical", "electrician", "electric"],
    "电气": ["electrical", "electric"],
    "配电": ["power distribution", "distribution", "panel"],
    "照明": ["lighting", "light", "lamp"],
    "桥架": ["cable tray"],
    "线管": ["conduit"],
    "电缆": ["cable", "wire"],
    "弱电": ["low voltage", "elv"],
    "综合布线": ["structured cabling", "cabling"],
    "安防": ["security"],
    "监控": ["cctv", "surveillance", "monitoring"],
    "门禁": ["access control"],
    # —— 土建 / 基础 / 室外 ——
    "基础": ["foundation", "footing"],
    "地基": ["foundation", "subgrade"],
    "桩": ["pile", "piling"],
    "土方": ["excavation", "earthwork", "grading"],
    "挖方": ["excavation", "cut"],
    "回填": ["backfill"],
    "夯实": ["compaction", "compact"],
    "外墙": ["exterior wall", "siding", "facade"],
    "内墙": ["interior wall", "partition"],
    "阳台": ["balcony", "deck"],
    "露台": ["deck", "terrace"],
    "门廊": ["porch"],
    "车库": ["garage"],
    "围栏": ["fence", "fencing"],
    "景观": ["landscape", "landscaping"],
    "绿化": ["landscaping", "planting", "greening"],
    "铺装": ["paving", "pavement"],
    "路缘": ["curb"],
    "道路": ["road", "roadway", "paving"],
    "拆除": ["demolition", "demo"],
    "清理": ["cleanup", "clean up"],
    "清洁": ["cleaning", "clean up", "janitorial"],
    # —— 结构构件 ——
    "梁": ["beam", "girder"],
    "柱": ["column", "post"],
    "板": ["slab", "plate"],
    "楼板": ["floor slab", "slab"],
    "墙": ["wall"],
    "剪力墙": ["shear wall"],
    "过梁": ["lintel"],
    "雨棚": ["canopy"],
    "女儿墙": ["parapet"],
    "踏步": ["tread", "step"],
    "钢楼梯": ["steel stair", "steel staircase"],
    "预制": ["precast", "prefab", "prefabricated"],
    "现浇": ["cast in place", "cip"],
    "支架": ["bracket", "support", "hanger"],
    "吊架": ["hanger"],
    # —— MEP 设备 / 部件 ——
    "水泵": ["pump"],
    "阀门": ["valve"],
    "法兰": ["flange"],
    "风机": ["fan"],
    "散热器": ["radiator"],
    "锅炉": ["boiler"],
    "冷却塔": ["cooling tower"],
    "水箱": ["water tank"],
    "热水器": ["water heater"],
    "变压器": ["transformer"],
    "配电箱": ["panel", "distribution board", "panelboard"],
    "开关": ["switch"],
    "插座": ["outlet", "receptacle", "socket"],
    "接地": ["grounding", "earthing"],
    "避雷": ["lightning protection"],
    "电表": ["meter", "electric meter"],
    "排烟": ["smoke exhaust", "smoke control"],
    "新风": ["fresh air", "ventilation"],
    # —— 饰面 / 收口 ——
    "踢脚线": ["baseboard", "skirting"],
    "美缝": ["caulking", "grout"],
    "填缝": ["grout", "joint filling"],
    "勾缝": ["pointing", "joint"],
    "阴角": ["internal corner"],
    "阳角": ["external corner", "corner bead"],
    "密封": ["sealant", "seal", "caulk"],
    "胶": ["adhesive", "glue", "sealant"],
    # —— 材料(金属/塑料) ——
    "不锈钢": ["stainless steel", "ss"],
    "镀锌": ["galvanized", "galvanised"],
    "铸铁": ["cast iron"],
    "铜": ["copper"],
    "塑料": ["plastic", "pvc"],
    "橡胶": ["rubber"],
    "玻璃钢": ["frp", "fiberglass"],
    # —— 室外 / 市政 ——
    "挡土墙": ["retaining wall"],
    "边坡": ["slope", "embankment"],
    "排水沟": ["ditch", "drainage channel", "trench drain"],
    "检查井": ["manhole"],
    "化粪池": ["septic tank"],
    "管沟": ["trench"],
    "井盖": ["manhole cover"],
    # —— 动作 / 工序 ——
    "安装": ["install", "installation"],
    "拆卸": ["dismantle", "removal"],
    "维修": ["repair", "maintenance"],
    "更换": ["replace", "replacement"],
    "调试": ["commissioning", "testing"],
    "试压": ["pressure test"],
    "打磨": ["grinding", "sanding"],
    "切割": ["cutting", "cut"],
    "钻孔": ["drilling", "boring"],
    # —— 通用 / 费用 / 状态 ——
    "材料": ["material", "materials"],
    "人工": ["labor", "labour"],
    "机械": ["equipment", "machinery"],
    "分包": ["subcontractor", "sub", "subcontract"],
    "分包商": ["subcontractor", "sub", "subcontract"],
    "总包": ["general contractor", "gc", "main contractor"],
    "管理费": ["overhead", "management fee", "general conditions"],
    "措施费": ["general conditions", "preliminaries"],
    "临时设施": ["temporary facilities", "general conditions"],
    "脚手架": ["scaffold", "scaffolding"],
    "运输": ["transportation", "hauling", "freight"],
    "利润": ["profit", "fee", "markup"],
    "税": ["tax", "tax"],
    "保险": ["insurance"],
    "许可": ["permit"],
    "许可证": ["permit"],
    "设计": ["design", "architectural"],
    "图纸": ["drawing", "drawings", "plans"],
    "监理": ["supervision", "construction management"],
    "测量": ["survey", "surveying"],
    "放线": ["layout", "setting out"],
    "验收": ["inspection", "acceptance"],
    "检测": ["inspection", "testing"],
    "安全": ["safety"],
    "其他": ["other", "misc", "miscellaneous"],
    "完成": ["complete", "completed", "done", "finished"],
    "进行中": ["in progress", "ongoing", "wip"],
    "待定": ["pending", "tbd"],
}


# 用户增量同义词(FilterSynonymDAO)与 科目释义字典派生同义词(owner 建议: 借鉴科目释义),
# 由 app 在加载/字典变更时经 set_user_synonyms / set_dict_synonyms 注入; 与 SEED 合并后缓存。
_USER_SYNONYMS: Dict[str, List[str]] = {}
_DICT_SYNONYMS: Dict[str, List[str]] = {}
_ACTIVE_CACHE: Optional[Dict[str, List[str]]] = None
_ACTIVE_SORTED: Optional[List[str]] = None  # 合并表的中文键按长度降序, 缓存(避免逐键查时重排)


def _invalidate_active() -> None:
    global _ACTIVE_CACHE, _ACTIVE_SORTED
    _ACTIVE_CACHE = None
    _ACTIVE_SORTED = None


def set_user_synonyms(extra: Optional[Dict[str, Sequence[str]]] = None) -> None:
    """注入用户增量同义词(通常 ``FilterSynonymDAO.all_synonyms(org)``)并清缓存。"""
    global _USER_SYNONYMS
    _USER_SYNONYMS = {
        str(k).strip(): [str(x).strip() for x in (v or []) if str(x).strip()]
        for k, v in (extra or {}).items()
        if str(k or "").strip()
    }
    _invalidate_active()


def set_dict_synonyms(pairs) -> None:
    """从「科目释义」字典注入中→英同义词(owner 建议借鉴科目释义)。

    ``pairs`` = ``[(desc_zh, description), …]``(科目的中文描述 / 英文描述)。把每条当作一个
    中→英同义词对, 让用户输入中文(如「钢楼梯」)能命中含其英文描述的选项(如 Cost Code 下拉的
    "XX-XX-XXXX Steel Stairs")。覆盖范围随字典自动增长, 无需手工堆词。"""
    global _DICT_SYNONYMS
    out: Dict[str, List[str]] = {}
    for pair in pairs or ():
        try:
            zh, en = pair
        except (ValueError, TypeError):
            continue
        zh = str(zh or "").strip()
        en = str(en or "").strip().casefold()
        if not zh or not en or not _has_cjk(zh):
            continue
        bucket = out.setdefault(zh, [])
        if en not in bucket:
            bucket.append(en)
    _DICT_SYNONYMS = out
    _invalidate_active()


def _active_synonyms() -> Dict[str, List[str]]:
    """当前生效的合并同义词(SEED + 用户增量 + 科目释义字典派生), 缓存。"""
    global _ACTIVE_CACHE, _ACTIVE_SORTED
    if _ACTIVE_CACHE is None:
        merged = merged_synonyms(_USER_SYNONYMS)
        for zh, ens in _DICT_SYNONYMS.items():
            bucket = merged.setdefault(zh, [])
            for e in ens:
                if e and e not in bucket:
                    bucket.append(e)
        _ACTIVE_CACHE = merged
        _ACTIVE_SORTED = sorted(merged.keys(), key=len, reverse=True)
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
    if synonyms is not None:
        table = synonyms
        keys = sorted(table.keys(), key=len, reverse=True)
    else:
        table = _active_synonyms()
        keys = _ACTIVE_SORTED or sorted(table.keys(), key=len, reverse=True)
    terms: List[str] = [low]
    # 双向匹配: 词条是输入的子串(如输「钢楼梯安装」含「钢楼梯」), 或(输入≥2字时)输入是词条
    # 子串(如输「楼梯」命中字典「钢楼梯」)。后者让短词也能找到更具体的科目, 避免搜索为空。
    bidi = len(raw) >= 2
    for zh in keys:
        if not zh:
            continue
        if zh in raw or (bidi and raw in zh):
            for en in table[zh]:
                e = str(en or "").strip().casefold()
                if e and e not in terms:
                    terms.append(e)
    return terms
