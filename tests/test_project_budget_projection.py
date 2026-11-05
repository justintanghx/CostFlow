from __future__ import annotations

from costflow.services.project_budget_projection import (
    budget_contribution_rows,
    budget_rows_by_project_and_code,
    code_budget_amount,
    reconciled_budget_allocation,
)


def _version(*, budget_amount: float = 7378.82) -> dict:
    return {
        "project_id": "P1",
        "budget_amount": budget_amount,
        "summary_row_index": 3,
        "summary_row_manual": 1,
        "is_deleted": 0,
        "snapshot_json": {
            "values": [
                ["Cost Code", "Item", "Qty", "Unit", "Price", "Budget", "Remark"],
                ["12-30-0020", "Cabinet Materials", "", "", "", "7378.82", ""],
                ["", "Material", "1", "SET", "7201.09", "7201.09", ""],
                ["", "Hardware", "65", "SET", "2.50", "177.73", ""],
                ["99-99-9999", "Below manual total", "1", "EA", "500", "500", ""],
            ]
        },
        "column_label_map_json": {
            "0": "cost_code",
            "1": "item",
            "2": "quantity",
            "3": "unit",
            "4": "unit_price",
            "5": "budget",
            "6": "remark",
        },
        "recognized_json": {
            "1": {"cost_code": "12-30-0020 Cabinet Materials"},
            "2": {"cost_code": "12-30-0020 Cabinet Materials"},
            "3": {"cost_code": "12-30-0020 Cabinet Materials"},
            "4": {"cost_code": "99-99-9999 Excluded"},
        },
    }


def test_budget_diagnostics_keep_offsetting_parent_differences_and_source_rows():
    version = _version(budget_amount=200)
    version.update(version_id="V7", source_sheet_name="Budget", summary_row_index=-1,
                   summary_row_manual=0)
    version["snapshot_json"] = {
        "values": [["Code", "Item", "", "", "", "Budget"],
                   ["01-10-0000", "Parent A", "", "", "", 100],
                   ["01-10-0010", "Child A", "", "", "", 80],
                   ["02-10-0000", "Parent B", "", "", "", 100],
                   ["02-10-0010", "Child B", "", "", "", 120]],
        "outline": [0, 1, 2, 1, 2],
    }
    version["recognized_json"] = {
        str(row): {"cost_code": cells[0]}
        for row, cells in enumerate(version["snapshot_json"]["values"]) if row
    }
    rows = budget_rows_by_project_and_code([version])["P1"]
    result = reconciled_budget_allocation(rows, authoritative_total=200)
    diagnostics = result.diagnostics
    assert diagnostics["difference"] == 0
    assert [item["difference"] for item in diagnostics["parent_differences"]] == [-20, 20]
    assert diagnostics["parent_differences"][0]["source"]["row_index"] == 1
    assert diagnostics["parent_differences"][0]["children"][0]["row_index"] == 2
    contributions = [row for row in diagnostics["rows"] if row["contributes"]]
    assert sum(row["amount"] for row in contributions) == result.authoritative_total
    assert all(row["version_id"] == "V7" and row["sheet_name"] == "Budget"
               for row in contributions)


def test_budget_diagnostics_do_not_guess_a_wrong_row_from_only_total_difference():
    result = reconciled_budget_allocation(
        {"01-10-0010": [{"budget": 80, "row_index": 4, "version_id": "V7"}]},
        authoritative_total=100,
    )
    assert result.diagnostics["difference"] == -20
    assert result.diagnostics["parent_differences"] == []
    assert result.diagnostics["rows"][0]["contributes"] is True


def test_normalizes_actual_version_snapshot_and_preserves_manual_cutoff() -> None:
    by_project = budget_rows_by_project_and_code(
        [_version()],
        resolve_cost_code=lambda value: value.split()[0],
    )

    rows = by_project["P1"]["12-30-0020"]
    assert [row["is_breakdown"] for row in rows] == [False, True]
    assert "99-99-9999" not in by_project["P1"]
    assert code_budget_amount(rows) == 7378.82
    assert len(budget_contribution_rows(rows)) == 1


def test_rolled_rows_do_not_double_count_an_existing_own_total() -> None:
    rows = [
        {"budget": "1000", "is_breakdown": False, "is_rolled": False},
        {"budget": "600", "is_breakdown": False, "is_rolled": True},
    ]

    assert code_budget_amount(rows) == 1000.0


def test_explicit_zero_own_budget_does_not_fall_back_to_a_rolled_amount() -> None:
    rows = [
        {"budget": "0", "is_breakdown": False, "is_rolled": False},
        {"budget": "600", "is_breakdown": False, "is_rolled": True},
    ]
    blank_rows = [
        {"budget": "", "is_breakdown": False, "is_rolled": False},
        {"budget": "600", "is_breakdown": False, "is_rolled": True},
    ]

    assert code_budget_amount(rows) == 0.0
    assert code_budget_amount(blank_rows) == 600.0


def test_outline_child_rows_do_not_double_count_the_same_code_parent_total() -> None:
    version = _version(budget_amount=1000)
    version["summary_row_index"] = -1
    version["summary_row_manual"] = 0
    version["snapshot_json"] = {
        "values": [
            ["Cost Code", "Item", "Qty", "Unit", "Price", "Budget", "Remark"],
            ["26-05-0000", "Electrical", "", "", "", "1000", ""],
            ["26-05-0000", "Material", "1", "EA", "600", "600", ""],
            ["", "Labor", "1", "EA", "400", "400", ""],
        ],
        "outline": [0, 0, 1, 1],
    }
    version["recognized_json"] = {
        "1": {"cost_code": "26-05-0000 Electrical"},
        "2": {"cost_code": "26-05-0000 Electrical"},
        "3": {"cost_code": "26-05-0000 Electrical"},
    }

    by_project = budget_rows_by_project_and_code(
        [version],
        resolve_cost_code=lambda value: value.split()[0],
    )

    rows = by_project["P1"]["26-05-0000"]
    assert [row["is_shadowed_by_outline_detail"] for row in rows] == [
        False,
        False,
        False,
    ]
    assert code_budget_amount(rows) == 1000.0


def test_equal_uncoded_breakdown_does_not_double_count_its_coded_subtotal() -> None:
    rows = [
        {
            "budget": "1000",
            "quantity": "1",
            "unit_price": "1000",
            "is_breakdown": False,
            "is_rolled": False,
        },
        {
            "budget": "600",
            "is_breakdown": True,
            "is_rolled": False,
        },
        {
            "budget": "400",
            "is_breakdown": True,
            "is_rolled": False,
        },
    ]

    assert code_budget_amount(rows) == 1000.0


def test_auto_summary_row_never_contributes_to_a_cost_code_budget() -> None:
    version = _version(budget_amount=1000)
    version["summary_row_index"] = 3
    version["summary_row_manual"] = 0
    version["snapshot_json"]["values"][3][5] = "1000"

    by_project = budget_rows_by_project_and_code(
        [version],
        resolve_cost_code=lambda value: value.split()[0],
    )

    assert code_budget_amount(by_project["P1"]["12-30-0020"]) == 7378.82


def test_outline_detail_does_not_replace_different_code_source_parent() -> None:
    version = _version(budget_amount=1000)
    version["summary_row_index"] = -1
    version["summary_row_manual"] = 0
    version["snapshot_json"] = {
        "values": [
            ["Cost Code", "Item", "Qty", "Unit", "Price", "Budget", "Remark"],
            ["11-31-0010", "Equipment", "", "", "", "1200", ""],
            ["11-31-0020", "Material", "1", "EA", "600", "600", ""],
            ["", "Labor", "1", "EA", "400", "400", ""],
        ],
        "outline": [0, 1, 2, 2],
    }
    version["recognized_json"] = {
        "1": {"cost_code": "11-31-0010 Equipment"},
        "2": {"cost_code": "11-31-0020 Material"},
        "3": {"cost_code": "11-31-0020 Material"},
    }

    by_project = budget_rows_by_project_and_code(
        [version],
        resolve_cost_code=lambda value: value.split()[0],
    )

    assert code_budget_amount(by_project["P1"]["11-31-0010"]) == 1200.0
    assert code_budget_amount(by_project["P1"]["11-31-0020"]) == 600.0
    assert [row["budget"] for row in by_project["P1"]["11-31-0020"]] == ["600", "400"]


def test_manual_cutoff_does_not_assign_an_earlier_uncoded_grand_total() -> None:
    version = _version(budget_amount=1000)
    version["summary_row_index"] = 4
    version["summary_row_manual"] = 1
    version["snapshot_json"] = {
        "values": [
            ["Cost Code", "Item", "Qty", "Unit", "Price", "Budget", "Remark"],
            ["33-10-0000", "Finish", "", "", "", "1000", ""],
            ["", "Project Total", "", "", "", "1000", ""],
            ["", "Note", "", "", "", "", ""],
            ["", "Manual cutoff", "", "", "", "", ""],
        ],
        "outline": [0, 1, 0, 0, 0],
    }
    version["recognized_json"] = {
        "1": {"cost_code": "33-10-0000 Finish"},
        "2": {"cost_code": "33-10-0000 Finish"},
    }

    by_project = budget_rows_by_project_and_code(
        [version],
        resolve_cost_code=lambda value: value.split()[0],
    )

    assert code_budget_amount(by_project["P1"]["33-10-0000"]) == 1000.0


def test_budget_allocation_preserves_parent_child_and_source_total() -> None:
    version = _version(budget_amount=1000)
    version["summary_row_index"] = -1
    version["summary_row_manual"] = 0
    version["snapshot_json"] = {
        "values": [
            ["Cost Code", "Item", "Qty", "Unit", "Price", "Budget", "Remark"],
            ["01-10-0000", "General", "", "", "", "400", ""],
            ["01-10-0010", "General detail", "", "", "", "450", ""],
            ["02-10-0000", "Site", "", "", "", "600", ""],
            ["02-10-0010", "Site detail", "", "", "", "570", ""],
        ],
        "outline": [0, 0, 1, 0, 1],
    }
    version["recognized_json"] = {
        "1": {"cost_code": "01-10-0000 General"},
        "2": {"cost_code": "01-10-0010 General detail"},
        "3": {"cost_code": "02-10-0000 Site"},
        "4": {"cost_code": "02-10-0010 Site detail"},
    }
    rows_by_code = budget_rows_by_project_and_code(
        [version], resolve_cost_code=lambda value: value.split()[0]
    )["P1"]

    allocation = reconciled_budget_allocation(
        rows_by_code,
        authoritative_total=version["budget_amount"],
    )

    assert allocation.state == "verified"
    assert allocation.strategy == "source_preserved"
    assert allocation.amounts == {
        "01-10-0000": 400.0,
        "01-10-0010": 450.0,
        "02-10-0000": 600.0,
        "02-10-0010": 570.0,
    }
    assert allocation.source_declared_total == 1000.0
    assert allocation.allocated_total == 1020.0  # diagnostic only
    assert allocation.authoritative_total == 1000.0


def test_budget_allocation_keeps_mismatched_source_total() -> None:
    version = _version(budget_amount=1000)
    version["summary_row_index"] = -1
    version["summary_row_manual"] = 0
    version["snapshot_json"]["values"][1][5] = "1200"

    rows_by_code = budget_rows_by_project_and_code(
        [version], resolve_cost_code=lambda value: value.split()[0]
    )["P1"]
    allocation = reconciled_budget_allocation(
        rows_by_code,
        authoritative_total=version["budget_amount"],
    )

    assert allocation.state == "verified"
    assert allocation.strategy == "source_preserved"
    assert allocation.source_declared_total == 1000.0
    assert allocation.authoritative_total == 1000.0
    assert allocation.allocated_total == 1700.0  # diagnostic only
    assert allocation.amounts == {
        "12-30-0020": 1200.0,
        "99-99-9999": 500.0,
    }


def test_zero_detail_rows_do_not_replace_source_project_total() -> None:
    version = _version(budget_amount=1000)
    version["summary_row_index"] = -1
    version["summary_row_manual"] = 0
    version["snapshot_json"] = {
        "values": [
            ["Cost Code", "Item", "Qty", "Unit", "Price", "Budget", "Remark"],
            ["01-10-0010", "Recognized zero detail", "", "", "", "0", ""],
        ],
        "outline": [0, 0],
    }
    version["recognized_json"] = {
        "1": {"cost_code": "01-10-0010 Recognized zero detail"},
    }
    rows_by_code = budget_rows_by_project_and_code(
        [version], resolve_cost_code=lambda value: value.split()[0]
    )["P1"]

    allocation = reconciled_budget_allocation(
        rows_by_code,
        authoritative_total=version["budget_amount"],
    )

    assert allocation.state == "verified"
    assert allocation.strategy == "source_preserved"
    assert allocation.amounts == {"01-10-0010": 0.0}
    assert allocation.source_declared_total == 1000.0
    assert allocation.authoritative_total == 1000.0
    assert allocation.allocated_total == 0.0


def test_explicit_zero_and_blank_details_both_preserve_source_parent() -> None:
    def allocation_for(child_budget: str):
        version = _version(budget_amount=1000)
        version["summary_row_index"] = -1
        version["summary_row_manual"] = 0
        version["snapshot_json"] = {
            "values": [
                ["Cost Code", "Item", "Qty", "Unit", "Price", "Budget", "Remark"],
                ["01-10-0000", "Stale parent", "", "", "", "1000", ""],
                ["01-10-0010", "Detail", "", "", "", child_budget, ""],
            ],
            "outline": [0, 1, 2],
        }
        version["recognized_json"] = {
            "1": {"cost_code": "01-10-0000 Stale parent"},
            "2": {"cost_code": "01-10-0010 Detail"},
        }
        rows_by_code = budget_rows_by_project_and_code(
            [version], resolve_cost_code=lambda value: value.split()[0]
        )["P1"]
        return rows_by_code, reconciled_budget_allocation(
            rows_by_code,
            authoritative_total=version["budget_amount"],
        )

    zero_rows, zero_allocation = allocation_for("0")
    assert zero_rows["01-10-0000"][0]["is_shadowed_by_outline_detail"] is False
    assert zero_allocation.amounts == {"01-10-0000": 1000.0, "01-10-0010": 0.0}
    assert zero_allocation.authoritative_total == 1000.0
    assert zero_allocation.strategy == "source_preserved"

    blank_rows, blank_allocation = allocation_for("")
    assert blank_rows["01-10-0000"][0]["is_shadowed_by_outline_detail"] is False
    assert blank_allocation.amounts == {"01-10-0000": 1000.0}
    assert blank_allocation.authoritative_total == 1000.0
