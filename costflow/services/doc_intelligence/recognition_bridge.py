"""文档智能 —— 字面识别桥(大改造III F-M3)。

把既有的 ``budget_recognition.recognize_split_cost_code``(码精确 + 描述模糊 + 关键词)包成
"一行明细文字 → (code, desc_zh, state)", 作为语义映射的 ① 字面层(不依赖任何模型)。

单独成桥便于 SemanticMapper 单测时替换/mock; 缺 index/异常一律降级到 ("","",""), 绝不抛。
"""

from __future__ import annotations

from typing import Tuple


def literal_cost_code(text: str, index) -> Tuple[str, str, str]:
    """对一行明细文字做字面 Cost Code 识别, 返回 ``(code, desc_zh, state)``。

    line item 文字既可能内嵌码("06-12-0010 Framing"), 也可能纯描述("2x6 Lumber");
    故把整段文字同时当 code 单元格(走 ①码精确/peel)和详情(走 ②描述模糊 / ③关键词)。
    """
    if index is None:
        return ("", "", "")
    try:
        from costflow.services.budget_recognition import recognize_split_cost_code

        return recognize_split_cost_code(text, text, index)
    except Exception:  # noqa: BLE001 — 识别不崩铁律: 任何异常降级为"识别不出"
        return ("", "", "")
