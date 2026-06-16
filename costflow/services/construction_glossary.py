"""造价/建筑 中英术语词表(大改造III F·本地翻译) —— 给 Hy-MT2 本地翻译"钉死"专业词。

owner 要"词表做全, 避免后期漏词": 覆盖 美国住宅开发 常见 材料/工种/成本财务/缩写/单位。
两个用途:
  ① ``lookup_exact`` —— 整格正好是词表里的词 → 直接返回译文(秒级、100% 准, 不必调模型)。
  ② ``glossary_hint`` —— 文本里出现的术语 → 拼成"术语对照"塞进提示词, 让模型按词表译
     (治 mortar→"迫击炮"、stud→"钉" 这类同音/歧义错)。

纯数据 + 纯函数, 可单测。新词直接往 ``EN_ZH`` 里加即可。
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

# 英 → 中(键一律小写)。按类别分块, 方便日后补词。覆盖材料/工种/成本财务/缩写/单位。
EN_ZH: Dict[str, str] = {
    # ---- 材料·砌筑/抹灰/混凝土 ----
    "mortar": "砂浆",
    "thinset": "瓷砖胶",
    "thin-set": "瓷砖胶",
    "grout": "填缝剂",
    "caulk": "嵌缝胶",
    "sealant": "密封胶",
    "silicone": "硅胶",
    "concrete": "混凝土",
    "cement": "水泥",
    "rebar": "钢筋",
    "stucco": "外墙抹灰",
    "lath": "钢丝网/板条",
    "plaster": "抹灰/灰泥",
    "scratch coat": "底层抹灰",
    "brown coat": "中层抹灰",
    "masonry": "砌体",
    "brick": "砖",
    "block": "砌块",
    "quikrete": "速凝混凝土",
    "sakrete": "袋装混凝土",
    # ---- 材料·木作/框架 ----
    "lumber": "木材",
    "stud": "立筋",
    "joist": "搁栅",
    "rafter": "椽条",
    "beam": "梁",
    "header": "过梁",
    "truss": "桁架",
    "plywood": "胶合板",
    "osb": "定向刨花板",
    "subfloor": "毛地板",
    "2x4": "2x4 木方",
    "2x6": "2x6 木方",
    "douglas fir": "花旗松",
    "framing": "木框架",
    # ---- 材料·石膏板/保温/屋面 ----
    "drywall": "石膏板",
    "sheetrock": "石膏板",
    "gypsum": "石膏",
    "joint compound": "嵌缝膏",
    "corner bead": "护角条",
    "insulation": "保温棉",
    "fiberglass": "玻璃纤维",
    "batt": "保温棉卷",
    "foam board": "泡沫保温板",
    "shingle": "沥青瓦",
    "underlayment": "防水垫层",
    "flashing": "泛水板",
    "felt": "油毡",
    "ridge": "屋脊",
    # ---- 材料·电气 ----
    "conduit": "电线管",
    "romex": "护套电缆",
    "wire": "电线",
    "wiring": "布线",
    "breaker": "断路器",
    "outlet": "插座",
    "receptacle": "插座",
    "switch": "开关",
    "dimmer": "调光开关",
    "gfci": "漏电保护插座",
    "afci": "电弧故障保护",
    "panel": "配电箱",
    "load center": "配电中心",
    "junction box": "接线盒",
    "wall plate": "面板盖",
    "smoke detector": "烟雾报警器",
    # ---- 材料·水暖/管道 ----
    "plumbing": "给排水",
    "pipe": "管道",
    "fitting": "管件",
    "coupling": "管箍",
    "valve": "阀门",
    "faucet": "水龙头",
    "toilet": "马桶",
    "sink": "水槽",
    "drain": "排水管",
    "vent": "通气管",
    "nipple": "短接头",
    "p-trap": "存水弯",
    "pvc": "PVC 管",
    "pex": "PEX 管",
    "abs": "ABS 管",
    "cpvc": "CPVC 管",
    "water heater": "热水器",
    "shut-off": "截止阀",
    "supply line": "进水管",
    "shower pan": "淋浴底盘",
    # ---- 材料·瓷砖/饰面/门窗/油漆 ----
    "tile": "瓷砖",
    "mosaic": "马赛克",
    "backer board": "水泥背板",
    "durock": "水泥板",
    "redgard": "防水涂料",
    "schluter": "瓷砖收边条",
    "ditra": "瓷砖隔离膜",
    "paint": "油漆",
    "primer": "底漆",
    "enamel": "瓷漆",
    "stain": "着色剂",
    "door": "门",
    "window": "窗",
    "jamb": "门窗框",
    "threshold": "门槛",
    "weatherstrip": "密封条",
    "cabinet": "橱柜",
    "countertop": "台面",
    "hardware": "五金",
    # ---- 工种/分项工程 ----
    "rough plumbing": "给排水粗装",
    "rough electrical": "电气粗装",
    "rough framing": "木框架粗装",
    "electrical": "电气工程",
    "mechanical": "暖通工程",
    "hvac": "暖通空调",
    "roofing": "屋面工程",
    "waterproofing": "防水工程",
    "concrete work": "混凝土工程",
    "foundation": "基础",
    "footing": "基脚",
    "slab": "楼板/地坪",
    "grading": "场地平整",
    "excavation": "土方开挖",
    "demolition": "拆除",
    "sitework": "场地工程",
    "landscaping": "景观绿化",
    "flooring": "地面工程",
    "drywall work": "石膏板工程",
    "painting": "油漆工程",
    "finish": "精装修",
    "trim": "收边/线条",
    "punch list": "收尾整改清单",
    "scope of work": "工作范围",
    "scope": "工作范围",
    # ---- 成本/财务/合同 ----
    "reimbursement": "报销",
    "invoice": "发票",
    "receipt": "收据",
    "subtotal": "小计",
    "total": "合计",
    "sales tax": "销售税",
    "tax": "税费",
    "contract": "合同",
    "contract amount": "合同金额",
    "invoice amount": "发票金额",
    "invoice number": "发票编号",
    "change order": "变更单",
    "allowance": "暂定金额",
    "retention": "保留金",
    "retainage": "保留金",
    "draw": "进度款",
    "progress payment": "进度付款",
    "deposit": "定金",
    "balance": "余额",
    "markup": "加价",
    "overhead": "管理费",
    "profit": "利润",
    "labor": "人工",
    "material": "材料",
    "materials": "材料",
    "equipment": "设备",
    "unit price": "单价",
    "quantity": "数量",
    "percentage": "比例",
    "estimate": "预算/估价",
    "bid": "投标报价",
    "quote": "报价",
    "proposal": "报价方案",
    "purchase order": "采购单",
    "vendor": "供应商",
    "supplier": "供应商",
    "subcontractor": "分包商",
    "general contractor": "总承包商",
    "owner": "业主",
    "permit": "许可证",
    "inspection": "检查验收",
    "warranty": "保修",
    "lien": "留置权",
    "waiver": "弃权书",
    # ---- 地址/公司 缩写 ----
    "ave": "大道",
    "blvd": "大道",
    "st": "街",
    "rd": "路",
    "dr": "路",
    "ct": "巷",
    "ln": "巷",
    "way": "道",
    "inc": "股份有限公司",
    "llc": "有限责任公司",
    "corp": "公司",
    # ---- 单位 ----
    "lb": "磅",
    "lbs": "磅",
    "sf": "平方英尺",
    "sq ft": "平方英尺",
    "lf": "线性英尺",
    "cy": "立方码",
    "ea": "个",
    "pcs": "件",
    "pack": "包",
    "gal": "加仑",
    "amp": "安培",
    "volt": "伏特",
}


def _normalize(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


# 反向(中→英): 一个中文若对应多个英文, 取首个出现的(够 hint 用)。
ZH_EN: Dict[str, str] = {}
for _en, _zh in EN_ZH.items():
    ZH_EN.setdefault(_zh, _en)

# 预编译扫描正则(longest-first, 避免 "st" 抢在 "stucco" 前; 英文加词边界, 中文直接子串)。
_EN_TERMS = sorted(EN_ZH.keys(), key=len, reverse=True)
_EN_SCAN = re.compile(r"\b(" + "|".join(re.escape(t) for t in _EN_TERMS) + r")\b", re.IGNORECASE)
_ZH_TERMS = sorted(ZH_EN.keys(), key=len, reverse=True)
_ZH_SCAN = re.compile("(" + "|".join(re.escape(t) for t in _ZH_TERMS) + ")")


def lookup_exact(text: str, *, to_zh: bool) -> Optional[str]:
    """整格正好是词表里的词(忽略大小写/多余空格)→ 返回译文; 否则 None。"""
    norm = _normalize(text)
    if not norm:
        return None
    if to_zh:
        return EN_ZH.get(norm.lower())
    return ZH_EN.get(norm)


def terms_in_text(text: str, *, to_zh: bool, limit: int = 24) -> List[tuple]:
    """文本里出现的术语 → [(原词, 译文), ...](去重, 上限 limit, 长词优先)。"""
    out: List[tuple] = []
    seen = set()
    if to_zh:
        for m in _EN_SCAN.finditer(str(text or "")):
            term = m.group(1).lower()
            if term in seen:
                continue
            seen.add(term)
            out.append((m.group(1), EN_ZH[term]))
    else:
        for m in _ZH_SCAN.finditer(str(text or "")):
            term = m.group(1)
            if term in seen:
                continue
            seen.add(term)
            out.append((term, ZH_EN[term]))
        if len(out) >= limit:
            return out[:limit]
    return out[:limit]


def glossary_hint(text: str, *, to_zh: bool, limit: int = 24) -> str:
    """术语对照串, 形如 "mortar=砂浆; stud=立筋" —— 塞进提示词让模型按词表译。无命中→空串。"""
    pairs = terms_in_text(text, to_zh=to_zh, limit=limit)
    return "; ".join(f"{a}={b}" for a, b in pairs)
