"""流程识别Cost Code: 原码格式与字典不一致时, 用单元格内嵌描述识别(owner bug)。

流程Cost Code 单元格常是 "<原码> <英文描述>"(如 "006-1110 Framing Labor"), 其原码
格式与科目释义字典(06-11-0010)不同 → ① 码匹配失败; 但描述 "Framing Labor" 与字典完全
一致 → 应经描述匹配识别出来。回归"流程视角很多明显能识别的 Cost Code 没识别"。
"""

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.budget_recognition import recognize_split_cost_code


def _index():
    return CostCodeIndex(
        [
            CostCodeEntry("06-00-0000", "Framing", desc_zh="框架"),  # 短描述, 不应抢长描述
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架 人工"),
            CostCodeEntry("06-11-0020", "Framing Material", desc_zh="框架 材料"),
            CostCodeEntry("33-70-0000", "Electrical Utilities", desc_zh="供电设施"),
        ]
    )


def test_recognized_via_embedded_description_when_code_format_differs():
    idx = _index()
    code, _desc, state = recognize_split_cost_code(
        "006-1110 Framing Labor", "Daniel Espino w2 payroll", idx
    )
    assert code == "06-11-0010"
    assert state == "suggested"  # 非码直命中 → 建议态(已识别, 不再黄底未匹配)

    code2, _d2, _s2 = recognize_split_cost_code("033-7000 Electrical Utilities", "temp pole", idx)
    assert code2 == "33-70-0000"


def test_longer_description_wins_tie():
    idx = _index()
    # "Framing" 与 "Framing Labor" 都是单元格文本子串 → 同 0.9 分; 偏好更长更具体者。
    code, _d, _s = recognize_split_cost_code("006-1110 Framing Labor", "", idx)
    assert code == "06-11-0010"  # 不是 06-00-0000 (Framing)


def test_truly_unknown_stays_unmatched():
    idx = _index()
    code, _d, state = recognize_split_cost_code("99-99-9999 Totally Unknown Thing", "x", idx)
    assert code == ""
    assert state == "unmatched"  # 描述对不上 → 不乱猜


def test_code_first_still_wins_when_format_matches():
    idx = _index()
    # 原码已是字典格式 → 走 ① 码匹配, confirmed。
    code, _d, state = recognize_split_cost_code("33-70-0000", "anything", idx)
    assert code == "33-70-0000"
    assert state == "confirmed"

    compact_code, _compact_desc, compact_state = recognize_split_cost_code(
        "033-7000", "anything", idx
    )
    assert compact_code == "33-70-0000"
    assert compact_state == "confirmed"
