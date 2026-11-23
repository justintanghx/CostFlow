"""拆分行项目名一律来自 transformer(sw_project_addr), 金额按流程详情内容匹配 (owner 2026-06-08)。

铁律: 拆分科目行(叶子)的「流程项目名称」必须是某个 sw_project_addr 干净 token, 永不是原始 desc 段(带"9 hrs");
金额按流程详情(desc_details)的工时内容归到对应项目。不动冻结转换器 legacy_lark_ramp_transformer.py。

真实案例 202508210052: sw_project_addr 5 个干净地址; desc_details 带 9/9/18/45/9 hrs; amount=2700, 单一成本码。
"""

from __future__ import annotations

from costflow.cost_code import CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine

_RAW = {
    "sw_project_addr": (
        "1049 Woodland Ave | 4173 Moreland Way | 560 Madrone Ave | "
        "20860 McClellan Rd | 16970 Cypress Way"
    ),
    "sw_cost_code": "006-1110 Framing Labor",
    "desc_details": (
        "1049 Woodland Ave 9 hrs|4173 Moreland Way 9 hrs|560 Madrone Ave 18 hrs|"
        "20860 McClellan Rd 45 hrs|16970 Cypress Way 9 hrs"
    ),
    "desc_reason": "Daniel Espino w2 payroll from July 28 to August 9, 2025",
    "amount": "2700",
    "flow_split_amount": "",
}


def _split():
    rec = Record(record_id=1, excel_row=2, raw=dict(_RAW), effective=dict(_RAW))
    eng = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    return eng.auto_split(rec)


def test_leaf_names_are_clean_transformer_tokens_no_hrs():
    leaves = [r for r in _split() if r.level == 3]
    names = [r.project_name for r in leaves]
    # 叶子流程项目名称 = sw_project_addr 干净 token(无 "9 hrs")。
    assert set(names) == {
        "1049 Woodland Ave",
        "4173 Moreland Way",
        "560 Madrone Ave",
        "20860 McClellan Rd",
        "16970 Cypress Way",
    }
    assert all("hr" not in n for n in names)


def test_amounts_matched_by_desc_hours_content():
    leaves = [r for r in _split() if r.level == 3]
    amt = {r.project_name: round(r.split_amount, 2) for r in leaves}
    # 9/9/18/45/9 hrs of 2700 → 270/270/540/1350/270.
    assert amt["1049 Woodland Ave"] == 270.0
    assert amt["4173 Moreland Way"] == 270.0
    assert amt["560 Madrone Ave"] == 540.0
    assert amt["20860 McClellan Rd"] == 1350.0
    assert amt["16970 Cypress Way"] == 270.0
    assert round(sum(r.split_amount for r in leaves), 2) == 2700.0


def test_each_leaf_keeps_single_cost_code():
    rec = Record(record_id=1, excel_row=2, raw=dict(_RAW), effective=dict(_RAW))
    rows = SplitEngine(ProjectIndex([]), CostCodeIndex([])).auto_split(rec)
    leaves = [r for r in rows if r.level == 3]
    # Split identities exclude the display label, but never repair an unknown
    # compact token or treat its matching English description as a known code.
    assert len(leaves) == 5
    assert all(r.cost_code == "006-1110" for r in leaves)
    assert all(r.recognized_cost_code == "" for r in leaves)
    assert all(r.recognized_cost_code_state == "unmatched" for r in leaves)
    assert all("unknown_cost_code" in r.warning_flags for r in leaves)
    assert round(sum(r.split_amount for r in leaves), 2) == 2700.0
    assert rec.raw == _RAW
    assert rec.effective == _RAW
