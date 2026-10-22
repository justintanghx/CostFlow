"""User-supplied footer shapes, with synthetic trade context (not source captures)."""

from copy import deepcopy

import pytest
from openpyxl import Workbook

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.project_budget_projection import (
    amount_value,
    budget_footer_row_roles,
    budget_rows_by_project_and_code,
    code_budget_amount,
    field_index_map,
)
from costflow.services.project_budget_workbook import (
    build_provider_budget_payload,
    build_version_payload,
    read_styled_sheets,
    recompute_recognition,
)

LABELS = {"0": "cost_code", "1": "description", "2": "budget"}
SHAPES = [
    pytest.param(1630774.02, [
        ["", "Total", 1630774.02],
        ["", "Contingency", 81538.70],
        ["", "Management Fee", 81538.70],
        ["", "Reference", ""],
        ["", "Total", 1793851.42],
    ], id="two-fees-reference"),
    pytest.param(2639040.97, [
        ["", "Total", 2639040.97],
        ["", "Construction Contingency 5%", 131952.05],
        ["", "Construction Admin 2%", 52780.82],
        ["", "", ""],
        ["", "Unclassify Cost from accounting", ""],
        ["", "Reference", ""],
        ["", "Total", 2823773.84],
    ], id="construction-fees-accounting-reference"),
    pytest.param(900606, [
        ["", "Total", 900606],
        ["01-21-0016", "Contractor Overhead 5%", 45030],
        ["01-21-0017", "Construction Contingency 5%", 45030],
        ["", "", 990667],
    ], id="coded-fees-after-interim-total-unlabelled-final"),
    pytest.param(940504.34, [
        ["", "", 940504.34],
        ["", "Indirect Cost", 47025.22],
        ["", "Contingency", 47025.22],
        ["", "Management Fee", ""],
        ["", "Insurance", ""],
        ["", "Total", 987529.56],
    ], id="indirect-parent-contingency-child"),
]


def fixture(direct, tail):
    rows = [["Cost Code", "Description", "Budget"],
            ["01-00-0000", "Fixture trade A", direct - 11000],
            ["33-00-0000", "Fixture trade B", 11000],
            ["33-80-0000", "Communications Utilities", 11000], *deepcopy(tail)]
    index = CostCodeIndex([
        CostCodeEntry("01-00-0000", "Fixture trade A", level=1),
        CostCodeEntry("33-00-0000", "Fixture trade B", level=1),
        CostCodeEntry("33-80-0000", "Communications Utilities", level=2),
        CostCodeEntry("01-21-0016", "Contractor Overhead", level=3),
        CostCodeEntry("01-21-0017", "Construction Contingency", level=3),
    ])
    return rows, index


@pytest.mark.parametrize("direct,tail", SHAPES)
def test_shared_manual_and_provider_keep_coded_fees_but_never_inherit_footer(direct, tail, tmp_path):
    rows, index = fixture(direct, tail)
    summary = len(rows) - 1  # already qualified externally; not guessed by row position
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    path = tmp_path / "footer-shape.xlsx"
    workbook.save(path)
    sheets, errors = read_styled_sheets(str(path))
    assert not errors
    manual = build_version_payload({"grid": sheets[0][1], "column_label_map": LABELS,
                                    "header_row_number": 1}, "P1", "Fixture", index,
                                   validated_summary_row=summary)
    api = build_provider_budget_payload(rows, column_label_map=LABELS, header_row_number=1,
                                       summary_row_index=summary, project_id="P1",
                                       project_name="Fixture", index=index, currency="USD")
    assert manual["recognized"] == api["recognized"]
    assert manual["snapshot"]["values"] == api["snapshot"]["values"]
    for version in (manual, api):
        by_code = budget_rows_by_project_and_code([dict(version, project_id="P1")],
                                                  resolve_cost_code=lambda code: code.split()[0])["P1"]
        assert code_budget_amount(by_code["33-80-0000"]) == 11000
        assert version["budget_amount"] == tail[-1][2]
        for offset, row in enumerate(tail):
            row_index = 4 + offset
            value = version["snapshot"]["values"][row_index][2]
            assert (value == "") if row[2] == "" else (amount_value(value) == row[2])
            if row[0]:
                assert version["recognized"][str(row_index)]["cost_code"].startswith(row[0])
                assert code_budget_amount(by_code[row[0]]) == row[2]
            else:
                assert str(row_index) not in version["recognized"]


def test_coded_fees_after_interim_total_survive_stale_recognition_and_ui(qapp):
    from costflow.views.budget_sheet import BudgetSheetModel

    direct, tail = 900606, SHAPES[2].values[1]
    rows, index = fixture(direct, tail)
    recognized, _ = recompute_recognition({"values": rows}, LABELS, 1, 7, index)
    # Older cached automatic inheritance on the interim Total must be inert.
    recognized["4"] = dict(recognized["3"])
    version = {"project_id": "P1", "is_current": 1, "snapshot": {"values": rows},
               "column_label_map": LABELS, "header_row_number": 1, "summary_row_index": 7,
               "budget_amount": 990667, "recognized": recognized}
    before = deepcopy(version)
    model = BudgetSheetModel(version, index=index)
    assert "4" not in model.recognized_dict()
    assert model._levels[4] == 0
    assert model._levels[5] == model._levels[6] == 3
    by_code = budget_rows_by_project_and_code([version], resolve_cost_code=lambda code: code.split()[0])["P1"]
    assert code_budget_amount(by_code["33-80-0000"]) == 11000
    assert code_budget_amount(by_code["01-21-0016"]) == 45030
    assert code_budget_amount(by_code["01-21-0017"]) == 45030
    assert version == before


def test_fee_words_inside_trade_detail_are_not_terminal_evidence():
    rows, _ = fixture(900606, SHAPES[2].values[1])
    rows.insert(6, ["", "Ordinary installation detail", 50])
    assert budget_footer_row_roles(rows, field_index_map(LABELS), 1, len(rows) - 1) == {}


@pytest.mark.parametrize("amount", [0, 500])
def test_unlabelled_amount_after_coded_fee_remains_a_possible_breakdown(amount):
    rows, index = fixture(900606, SHAPES[2].values[1])
    rows[6][2] = ""  # a coded fee can have uncoded amount-bearing detail below it
    rows.insert(7, ["", "", amount])
    roles = budget_footer_row_roles(rows, field_index_map(LABELS), 1, len(rows) - 1)
    assert 7 not in roles
    recognized, _ = recompute_recognition({"values": rows}, LABELS, 1, len(rows) - 1, index)
    assert recognized["7"]["cost_code"].startswith("01-21-0017")


def test_current_financial_contract_rejects_pre_variant_footer_facts():
    from costflow.services.financial_contract import (
        FinancialConsistencyError,
        build_financial_contract,
    )

    with pytest.raises(FinancialConsistencyError, match="obsolete budget policy"):
        build_financial_contract([{"project_id": "P1", "output_revision": 1, "values": {
            "financial_by_cost_code_schema_version": "costflow.project_cost_code_financial_fact.v15",
        }}], scope_key="P1")
