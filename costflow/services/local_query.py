"""本地结构化问答(大改造III F-M7, 免LLM): 常见统计问题直接从结构化事实用代码答。

owner req4: 对话框查 预算/动态成本/超预算 等。很多问题(超预算科目、预算合计、动态成本合计)是
纯统计 —— **代码秒答更准更快、且不需要 Ollama**; 答不了的开放式问题再交模型。

吃 ``facts``(控制器 _v2_ai_chat_facts 算好的结构化事实, 形如
``{"按项目按科目": {项目: {code: {desc, budget, dynamic, incurred}}}}``)+ 问题文本 → 直接答案
或 ``None``(交模型)。递归找"叶子行"对各种嵌套都稳。纯函数, 可单测。
"""

from __future__ import annotations

import re
from typing import Optional

# 一个"行"至少含这些键之一(预算/动态/已发生), 据此在嵌套事实里认出叶子行。
_ROW_KEYS = {"budget", "dynamic", "incurred", "occurred", "预算", "动态成本", "已发生"}


def _num(x):
    try:
        return float(str(x).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError, AttributeError):
        return None


def _iter_rows(node, path=()):
    """递归找叶子行(含 _ROW_KEYS 的 dict), 顺带记到达它的键路径(末尾常是 code, 倒数第二是项目)。"""
    if not isinstance(node, dict):
        return
    if _ROW_KEYS & set(node.keys()):
        yield path, node
        return
    for k, v in node.items():
        yield from _iter_rows(v, path + (str(k),))


def _budget(row):
    return _num(row.get("budget")) or _num(row.get("预算"))


def _actual(row):
    return (
        _num(row.get("dynamic"))
        or _num(row.get("incurred"))
        or _num(row.get("occurred"))
        or _num(row.get("动态成本"))
        or _num(row.get("已发生"))
    )


def answer_locally(question: str, facts) -> Optional[str]:
    """常见统计问题用代码直接答(免 LLM); 答不了返回 ``None``(交模型)。"""
    q = str(question or "")
    rows = list(_iter_rows(facts))
    if not rows:
        return None
    if re.search(r"超预算|超出预算|超支|over\s*budget", q, re.I):
        over = []
        for path, row in rows:
            b, a = _budget(row), _actual(row)
            if b and a and a > b + 0.05:
                code = path[-1] if path else ""
                proj = path[-2] if len(path) >= 2 else ""
                over.append((proj, code, b, a))
        if not over:
            return "按当前事实，没有发现超预算的科目。"
        over.sort(key=lambda x: x[3] - x[2], reverse=True)
        lines = ["超预算科目（实际 > 预算，按超支额排序）："]
        for proj, code, b, a in over[:40]:
            tag = f"{proj} " if proj else ""
            lines.append(f"  · {tag}{code}: 预算 {b:,.2f} / 实际 {a:,.2f}（超 {a - b:,.2f}）")
        return "\n".join(lines)
    if re.search(r"预算.*(合计|总额|总共|多少)|总预算", q):
        total = sum(_budget(row) or 0 for _, row in rows)
        return f"按当前事实，预算合计约 {total:,.2f}。"
    if re.search(r"(动态成本|已发生|实际成本).*(合计|总额|总共|多少)|总动态成本", q):
        total = sum(_actual(row) or 0 for _, row in rows)
        return f"按当前事实，动态成本/已发生合计约 {total:,.2f}。"
    return None
