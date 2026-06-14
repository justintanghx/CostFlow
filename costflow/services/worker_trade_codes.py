"""中文工种 → Cost Code 识别（修复批2·条11-2）。

owner 的工人名单「工种」列是中文口语（电工 / 框架工人 / 清洁工人 / 景观工人 / 材料配送工人…）。
只读真实词典（277 条）实测：现成的字典模糊匹配对这类口语词**不可靠**——清洁工人 / 景观工人 /
材料配送工人 全部识别不出，连英文 "Frame" 都会错配成「门框（Doors and Frames）」。

故本模块用一张**工种关键词 → Cost Code 对照表**（思路同 ``services.receipt_classify`` 的工种判断），
字典模糊识别只做兜底。owner 口径（2026-06-15）：工人＝出人工 → 命中落「人工叶子（尾段 -0010）」；
粗装 / 精装分不清的（如电工）落「大类（-0000）」，免得在子项里选错。

返回的码会先在传入的 ``CostCodeIndex`` 里**校验存在**，不存在就跳过（防止字典改动后返回死码）。
多工种文本（如「场地清洁工人、景观工人」）取**列表里第一个命中**的关键词。
"""

from __future__ import annotations

from typing import List, Tuple

# (关键词组, 目标 Cost Code)。按列表顺序匹配、命中即返回 —— 更明确 / 更优先的工种放前面。
# 关键词取**最短可判别**子串（中文口语 + 常见英文），全部转小写后比对。注释＝该码中文释义。
_TRADE_KEYWORDS: List[Tuple[Tuple[str, ...], str]] = [
    (("框架", "框工", "frame", "framing", "framer"), "06-11-0010"),  # 框架 人工
    (("拆除", "demolition", "demo"), "02-40-0000"),  # 拆除工程（无人工叶子→大类）
    (("石材", "贴石", "stone veneer"), "04-42-0010"),  # 石材饰面 人工
    (("保温", "insulation"), "07-21-0010"),  # 保温 人工
    (("屋面", "屋顶", "roofing", "roofer"), "07-40-0010"),  # 屋顶 人工
    (("瓷砖", "贴砖", "瓦工", "tile", "tiling"), "09-30-0010"),  # 瓷砖铺贴 人工
    (("油漆", "粉刷", "paint"), "09-90-0010"),  # 油漆 人工
    (("电工", "电气", "electric"), "26-00-0000"),  # 电气（粗 / 精分不清→大类）
    (("清洁", "保洁", "clean"), "01-74-0000"),  # 清洁及废弃物管理
    (("景观", "绿化", "种植", "landscap", "planting", "garden"), "32-90-0000"),  # 绿化种植
]


def _norm(text: object) -> str:
    return str(text or "").strip().lower()


def recognize_trade_code(trade_text: object, index=None) -> str:
    """中文 / 英文工种 → 裸 Cost Code（命中关键词表）；没命中返回 ``""``。

    ``index`` ＝ :class:`costflow.cost_code.CostCodeIndex`；若提供，只返回**字典里真实存在**
    的码（防死码）。本函数纯查表、无副作用，便于单测。
    """
    text = _norm(trade_text)
    if not text:
        return ""
    for keywords, code in _TRADE_KEYWORDS:
        if any(k in text for k in keywords):
            if index is not None and index.get(code) is None:
                continue  # 字典没有这个码 → 跳过, 交给后续字典兜底处理
            return code
    return ""


def recognize_worker_code(trade_text: object, index) -> str:
    """工种 → 裸 Cost Code（条11-2）：先查工种对照表，没命中再退字典模糊识别；都不中返回 ``""``。

    供工人名单导入与手改「工种」单元格共用，行为一致。``index`` ＝ CostCodeIndex。
    """
    code = recognize_trade_code(trade_text, index)
    if code:
        return code
    if index is None:
        return ""
    from costflow.services.budget_recognition import recognize_split_cost_code

    c, _desc, state = recognize_split_cost_code(str(trade_text or ""), "", index)
    if c and state != "unmatched":
        return c
    return ""
