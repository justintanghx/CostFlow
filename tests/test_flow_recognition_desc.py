"""Explicit source codes require exact dictionary identities; text-only cells may suggest.

The source-code contract introduced in 9aa5bd50 supersedes compact-code repair
and description fallback for unknown explicit codes. Keep the text-only
description ranking covered without weakening that financial identity boundary.
"""

import pytest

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


@pytest.mark.parametrize(
    "cell",
    [
        "006-1110 Framing Labor",
        "033-7000 Electrical Utilities",
        "033-7000",
        "6-11-10 Framing Labor",
        "99-99-9999 Framing Labor",
    ],
)
def test_unknown_explicit_code_cannot_fall_back_to_matching_description(cell):
    assert recognize_split_cost_code(cell, "Framing Labor", _index()) == ("", "", "unmatched")


@pytest.mark.parametrize(
    "cell,detail,expected",
    [
        ("Framing Labor", "Daniel Espino w2 payroll", "06-11-0010"),
        ("Electrical Utilities", "temp pole", "33-70-0000"),
        ("", "Framing Labor", "06-11-0010"),
    ],
)
def test_text_only_description_can_still_suggest(cell, detail, expected):
    code, _desc, state = recognize_split_cost_code(cell, detail, _index())
    assert (code, state) == (expected, "suggested")


def test_longer_description_wins_tie():
    idx = _index()
    # "Framing" 与 "Framing Labor" 都是单元格文本子串 → 同 0.9 分; 偏好更长更具体者。
    code, _d, state = recognize_split_cost_code("Framing Labor on site", "", idx)
    assert (code, state) == ("06-11-0010", "suggested")  # 不是 06-00-0000 (Framing)


def test_truly_unknown_stays_unmatched():
    idx = _index()
    code, _d, state = recognize_split_cost_code("99-99-9999 Totally Unknown Thing", "x", idx)
    assert code == ""
    assert state == "unmatched"  # 描述对不上 → 不乱猜


@pytest.mark.parametrize("cell", ["33-70-0000", "33-70-0000 Framing Labor"])
def test_code_first_still_wins_when_format_matches(cell):
    idx = _index()
    # 原码已是字典格式 → 走 ① 码匹配, confirmed。
    code, _d, state = recognize_split_cost_code(cell, "Framing Labor", idx)
    assert code == "33-70-0000"
    assert state == "confirmed"


def test_compact_code_is_confirmed_only_as_its_exact_dictionary_identity():
    idx = CostCodeIndex(
        [*_index().ordered, CostCodeEntry("033-7000", "Legacy Utilities", desc_zh="原始设施")]
    )
    assert recognize_split_cost_code("033-7000 Electrical Utilities", "Framing Labor", idx) == (
        "033-7000", "原始设施", "confirmed"
    )
