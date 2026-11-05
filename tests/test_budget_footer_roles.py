"""Verified 63 Irving footer shape must not inherit the communications trade."""

from copy import deepcopy

from openpyxl import Workbook

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.project_budget_projection import (
    budget_rows_by_project_and_code,
    code_budget_amount,
)
from costflow.services.project_budget_workbook import (
    build_provider_budget_payload,
    build_version_payload,
    read_styled_sheets,
    recompute_recognition,
)

LABELS = {str(i): f for i, f in enumerate(("cost_code", "description", "quantity", "unit", "unit_price", "budget", "remark"))}


def sample():
    # Only the publicly supplied failing tail plus its verified cached quantity
    # cells; blank padding is synthetic, not a copy of other project rows.
    rows = [[""] * 7 for _ in range(367)]
    rows[7] = ["Cost Code", "Description", "Quantity", "Unit", "Unit Price", "Budget", "Remark"]
    # Synthetic L1 context qualifies the amount-only trade subtotal; actual
    # cached-source replay is a separate read-only qualification receipt.
    rows[8] = ["01-00-0000", "Fixture trade A", "", "", "", "1000000", ""]
    rows[9] = ["02-00-0000", "Fixture trade B", "", "", "", "1873756.91", ""]
    rows.extend([
        ["33-80-0000", "Communications Utilities", "231", "lf", "$47.62", "$11,000", ""],
        ["", "", "", "", "", "$2,873,756.91", ""],
        ["", "Indirect Cost", "", "", "", "$143,687.85", ""],
        ["", "Contingency (5%-10%)", "", "", "", "$143,687.85", ""],
        ["", "From Material Team", "", "", "", "$764,315.78", ""],
        ["", "Management Fee (5%-10%)", "", "", "", "", ""],
        ["", "Insurance", "", "", "", "", ""],
        ["", "Total", "", "", "", "$3,017,444.75", ""],
    ])
    index = CostCodeIndex([CostCodeEntry("33-80-0000", "Communications Utilities", level=2)])
    return rows, index


def test_manual_workbook_and_api_share_footer_boundary(tmp_path):
    rows, index = sample()
    workbook = Workbook()
    workbook.active.title = "Budget"
    for row in rows:
        workbook.active.append(row)
    path = tmp_path / "footer.xlsx"
    workbook.save(path)
    sheets, errors = read_styled_sheets(str(path))
    assert not errors
    manual = build_version_payload({"grid": sheets[0][1], "column_label_map": LABELS,
                                    "header_row_number": 8}, "P1", "Fixture", index,
                                   validated_summary_row=374)
    api_rows = deepcopy(rows)
    for row in api_rows[8:]:
        for column in (4, 5):
            if row[column]:
                row[column] = float(str(row[column]).replace("$", "").replace(",", ""))
    api = build_provider_budget_payload(api_rows, column_label_map=LABELS, header_row_number=8,
                                       summary_row_index=374, project_id="P1", project_name="Fixture",
                                       index=index, currency="USD")
    assert api["recognized"] == manual["recognized"]
    for version in (manual, api):
        assert not any(str(r) in version["recognized"] for r in range(368, 375))
        normalized = budget_rows_by_project_and_code([dict(version, project_id="P1")],
                                                    resolve_cost_code=lambda code: code.split()[0])["P1"]
        assert code_budget_amount(normalized["33-80-0000"]) == 11000
        assert version["budget_amount"] == 3017444.75
        assert len(version["snapshot"]["values"]) == 375


def test_old_automatic_recognition_is_filtered_without_mutating_stored_history(qapp):
    from costflow.views.budget_sheet import BudgetSheetModel

    rows, index = sample()
    old = {"cost_code": "33-80-0000 Communications Utilities", "desc_zh": ""}
    version = {"project_id": "P1", "is_current": 1, "snapshot": {"values": rows, "recog_merges": [[367, 373]]},
               "header_row_number": 8, "summary_row_index": 374, "column_label_map": LABELS,
               "recognized": {str(r): dict(old) for r in range(367, 374)}}
    original = deepcopy(version)
    normalized = budget_rows_by_project_and_code([version], resolve_cost_code=lambda code: code.split()[0])["P1"]
    assert [row["row_index"] for row in normalized["33-80-0000"]] == [367]
    assert code_budget_amount(normalized["33-80-0000"]) == 11000
    model = BudgetSheetModel(version, index=index)
    assert "368" not in model.recognized_dict()
    assert model._levels[368] == 0
    assert model.recog_merges == []
    assert version == original
    historical = BudgetSheetModel({**version, "is_current": 0}, index=index)
    assert historical.recognized_dict() == original["recognized"]
    assert version == original


def test_manual_assignment_is_preserved_but_never_becomes_footer_inheritance():
    rows, index = sample()
    prior = {"369": {"cost_code": "33-80-0000 Communications Utilities", "desc_zh": "", "override": True}}
    recognized, merges = recompute_recognition({"values": rows}, LABELS, 8, 374, index, prior=prior)
    assert recognized["369"] == prior["369"]
    assert "370" not in recognized
    assert not any(start <= 369 <= end for start, end in merges)


def test_existing_sqlite_version_rebuild_is_derived_and_read_only(qapp, tmp_path):
    from costflow.db import ProjectBudgetVersionDAO, open_db
    from costflow.views.budget_sheet import BudgetSheetModel, parse_version_row

    rows, index = sample()
    db = open_db(str(tmp_path / "budget-history.db"))
    try:
        dao = ProjectBudgetVersionDAO(db)
        dao.add_version("local", "P1", {
            "version_id": "old", "budget_amount": 3017444.75, "snapshot": {"values": rows},
            "header_row_number": 8, "summary_row_index": 374, "column_label_map": LABELS,
            "recognized": {str(r): {"cost_code": "33-80-0000 Communications Utilities", "desc_zh": ""}
                           for r in range(367, 374)},
        })
        stored = dict(dao.current_for_project("local", "P1"))
        parsed = parse_version_row(stored)
        model = BudgetSheetModel(parsed, index=index)
        assert "368" not in model.recognized_dict()
        projected = budget_rows_by_project_and_code([stored], resolve_cost_code=lambda code: code.split()[0])["P1"]
        assert code_budget_amount(projected["33-80-0000"]) == 11000
        assert dict(dao.current_for_project("local", "P1")) == stored
    finally:
        db.close()


def test_genuine_named_breakdown_is_retained_without_footer_fee_evidence():
    rows, index = sample()
    rows = rows[:368] + [["", "Cable and fittings", "2", "lot", "10", "20", ""], rows[-1]]
    recognized, merges = recompute_recognition({"values": rows}, LABELS, 8, 369, index)
    assert recognized["368"]["cost_code"].startswith("33-80-0000")
    assert [367, 368] in merges


def test_unknown_named_or_quantified_line_prevents_footer_classification():
    from costflow.services.project_budget_projection import budget_footer_row_roles, field_index_map

    rows, _ = sample()
    rows[371] = ["", "Cable installation", "2", "lot", "10", "20", ""]
    assert budget_footer_row_roles(rows, field_index_map(LABELS), 8, 374) == {}


def test_unproven_amount_only_breakdowns_are_never_pulled_into_footer():
    rows = [["Cost Code", "Description", "Quantity", "Unit", "Unit Price", "Budget"],
            ["33-80-0000", "Communications Utilities", "", "", "", ""],
            ["", "", "", "", "", 500], ["", "", "", "", "", 600],
            ["", "Insurance", "", "", "", ""], ["", "Management Fee", "", "", "", ""],
            ["", "Total", "", "", "", 1100]]
    _, index = sample()
    recognized, _ = recompute_recognition({"values": rows}, LABELS, 1, 6, index)
    assert all(recognized[str(r)]["cost_code"].startswith("33-80-0000") for r in (2, 3))
    rows[1:1] = [["01-00-0000", "A", "", "", "", 100],
                 ["02-00-0000", "B", "", "", "", 500]]
    recognized, _ = recompute_recognition({"values": rows}, LABELS, 1, 8, index)
    assert all(recognized[str(r)]["cost_code"].startswith("33-80-0000") for r in (4, 5))


def test_explicit_zero_quantity_or_rate_is_present_not_empty():
    from costflow.services.project_budget_projection import budget_footer_row_roles, field_index_map

    for column in (2, 4):
        rows, _ = sample()
        rows[370][column] = 0
        assert budget_footer_row_roles(rows, field_index_map(LABELS), 8, 374) == {}


def test_current_model_edits_refresh_roles_groups_and_persistable_recognition(qapp):
    from costflow.views.budget_sheet import BudgetSheetModel

    rows, index = sample()
    recognized, merges = recompute_recognition({"values": rows}, LABELS, 8, 374, index)
    model = BudgetSheetModel({"snapshot": {"values": rows, "recog_merges": merges},
                              "recognized": recognized, "column_label_map": LABELS,
                              "header_row_number": 8, "summary_row_index": 374, "is_current": 1},
                             index=index, editable=True)
    assert 369 in model._footer_roles
    changes = []
    model.edited.connect(lambda changed: changes.append(changed))
    # Actual model edit path, including an explicit zero quantity. The new
    # source shape is not qualified as a project footer and must be re-read.
    assert model.setData(model.index(370, 2 + 2), "0")
    assert model._footer_roles == {}
    assert "369" in model.recognized_dict()
    assert model._levels[369] > 0
    assert changes[-1] is True
    assert model.setData(model.index(370, 2 + 2), "")
    assert model._footer_roles[369] == "project_fee"
    assert "369" not in model.recognized_dict()
    assert model._levels[369] == 0
    assert model.setData(model.index(370, 0), "33-80-0000 Communications Utilities")
    assert model.recognized_dict()["370"]["override"] is True
    assert model.setData(model.index(370, 3), "Cable installation")
    assert model._footer_roles == {}
    assert model.recognized_dict()["370"]["override"] is True
    assert "371" in model.recognized_dict()
