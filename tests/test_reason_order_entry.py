"""Actual SplitEngine entry regression for explicit reason project amounts."""
import pytest

from costflow.amount_classifier import classify_and_split
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine


def split(reason, *, projects="7 Alder Dr|822", details="", total="100", flow=""):
    raw = dict(sw_project_addr=projects, sw_cost_code="01-00-0000", desc_reason=reason,
               desc_details=details, flow_split_amount=flow, amount=total)
    record = Record(record_id=1, excel_row=2, raw=dict(raw), effective=dict(raw))
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([
        CostCodeEntry(code="01-00-0000", description="General Conditions")]))
    rows = engine.auto_split(record)
    parents = {row.parent_row_id for row in rows if row.parent_row_id}
    assert record.raw == raw and record.effective == raw
    return [row for row in rows if row.row_id not in parents]


def test_reversed_reason_anchor_amounts_reach_actual_entry():
    rows = split("822 $60|7 Alder Dr $40")
    assert [(row.project_name, row.split_amount) for row in rows] == [("7 Alder Dr", 40), ("822", 60)]


@pytest.mark.parametrize("reason,total,expected", [
    ("822 $0|7 Alder Dr $100", "100", [100, 0]),
    ("822 -$60|7 Alder Dr $40", "-20", [40, -60]),
    ("822 $-60|7 Alder Dr $40", "-20", [40, -60]),
    ("822 $60|7 Alder Dr -$60", "0", [-60, 60]),
    ("822 $60|822 $10|7 Alder Dr $30", "100", [30, 70]),
])
def test_explicit_reason_preserves_zero_sign_and_repeated_projects(reason, total, expected):
    rows = split(reason, total=total)
    assert [row.split_amount for row in rows] == expected


@pytest.mark.parametrize("reason,details,projects", [
    ("822 $60|7 Alder Dr $40", "822 $40|7 Alder Dr $60", "7 Alder Dr|822"),
    ("822 $60|7 Alder Dr $40", "", "7 Alder Dr|822 Cedar|822 Birch"),
    ("822 $60|Unknown $40", "", "7 Alder Dr|822"),
    ("822 $60/hour|7 Alder Dr $40", "", "7 Alder Dr|822"),
    ("822 $60*2|7 Alder Dr $40", "", "7 Alder Dr|822"),
    ("822 $60 50%|7 Alder Dr $40", "", "7 Alder Dr|822"),
    ("822 $60.001|7 Alder Dr $40", "", "7 Alder Dr|822"),
    ("822 $6e1|7 Alder Dr $40", "", "7 Alder Dr|822"),
    ("822 $60|7 Alder Dr $50", "", "7 Alder Dr|822"),
    ("822 $60|7 Alder Dr $40.01", "", "7 Alder Dr|822"),
    ("822 $6,0|7 Alder Dr $40", "", "7 Alder Dr|822"),
    ("822 --$60|7 Alder Dr $40", "", "7 Alder Dr|822"),
    ("822 $60 + $10|7 Alder Dr $30", "", "7 Alder Dr|822"),
    ("822 $60|7 Alder Dr $40|Unknown $5", "", "7 Alder Dr|822"),
    ("822 Cedar $60|7 Alder Dr $40", "", "7 Alder Dr|822 Birch"),
    ("$60 822|$40 7 Alder Dr", "", "7 Alder Dr|822"),
    ("822 $60 ($20/hour)|7 Alder Dr $40 ($20/hour)", "", "7 Alder Dr|822"),
    ("822 $60 at 20/hour|7 Alder Dr $40 at 20/hour", "", "7 Alder Dr|822"),
])
def test_anchored_but_unproved_money_never_falls_through_to_position(reason, details, projects):
    rows = split(reason, details=details, projects=projects)
    assert len(rows) == 1
    assert rows[0].split_amount == 100
    assert "split_amount_mapping_unresolved" in rows[0].warning_flags


def test_both_fields_agree_despite_different_order():
    rows = split("822 $60|7 Alder Dr $40", details="7 Alder Dr $40|822 $60")
    assert [(row.project_name, row.split_amount) for row in rows] == [("7 Alder Dr", 40), ("822", 60)]


def test_existing_explicit_flow_count_guard_still_wins():
    rows = split("822 $60|7 Alder Dr $40", flow="100")
    assert len(rows) == 1 and rows[0].split_amount == 100
    assert "split_amount_mapping_unresolved" in rows[0].warning_flags


def test_numeric_substring_does_not_borrow_another_project_amount():
    rows = split("1822 $60|822 $40", projects="822|1822")
    assert [(row.project_name, row.split_amount) for row in rows] == [("822", 40), ("1822", 60)]


def test_duplicate_project_inputs_do_not_double_count_each_amount():
    rows = classify_and_split("A $10|A $20|B $70", "", "", ["A", "A", "B"], 100)
    assert [row.amount for row in rows] == [10, 20, 70]


def test_duplicate_project_inputs_survive_actual_entry():
    rows = split("A $10|B $70|A $20", projects="A|A|B")
    assert [(row.project_name, row.split_amount) for row in rows] == [("A", 10), ("A", 20), ("B", 70)]


@pytest.mark.parametrize("reason,details", [
    ("Salary $20/hour", "822 3 hrs|7 Alder Dr 2 hrs"),
    ("822 3 hrs $20/hour|7 Alder Dr 2 hrs $20/hour", ""),
])
def test_rate_only_evidence_keeps_existing_time_weight_path(reason, details):
    rows = split(reason, details=details)
    assert {row.project_name: row.split_amount for row in rows} == {"7 Alder Dr": 40, "822": 60}
    assert not any("split_amount_mapping_unresolved" in row.warning_flags for row in rows)


def test_complete_flow_amounts_keep_existing_priority():
    rows = split("822 $60|7 Alder Dr $40", flow="55|45")
    assert [row.split_amount for row in rows] == [55, 45]
    direct = classify_and_split("822 $60|7 Alder Dr $40", "", "55|45", ["7 Alder Dr", "822"], 100)
    assert [row.amount for row in direct] == [55, 45]


def test_explicit_cents_do_not_get_redistributed():
    rows = split("822 $0.01|7 Alder Dr $0.02", total="0.03")
    assert [row.split_amount for row in rows] == [0.02, 0.01]
