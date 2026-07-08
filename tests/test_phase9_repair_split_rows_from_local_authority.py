from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_repair_split_rows_from_local_authority as mod  # noqa: E402


def test_build_repairs_updates_only_differing_authority_fields() -> None:
    repairs = mod.build_repairs(
        local_rows=[
            {
                "row_id": "r1",
                "record_id": 1,
                "parent_row_id": "",
                "level": 1,
                "sort_order": 1,
                "recognized_project_id": "S001",
                "recognized_cost_code": "07-40-0030",
                "split_amount": 2951,
                "cost_code": "07-40-0030",
                "project_name": "Project",
                "split_basis": "",
                "warning_flags": '["unknown_cost_code"]',
            }
        ],
        remote_rows=[
            {
                "row_id": "r1",
                "record_id": "1",
                "parent_row_id": "",
                "level": "1",
                "sort_order": "1",
                "recognized_project_id": "S001",
                "recognized_cost_code": "07-40-0000",
                "split_amount": "2951.0",
                "cost_code": "07-40-0030",
                "project_name": "Project",
                "split_basis": "",
                "warning_flags": "[]",
            }
        ],
    )

    assert len(repairs) == 1
    assert repairs[0].row_key == {"row_id": "r1"}
    assert repairs[0].differing_columns == ("recognized_cost_code", "warning_flags")
    set_clause = repairs[0].sql.split(" where ", 1)[0]
    assert '"row_id" =' not in set_clause
    assert '"recognized_cost_code" = ' in repairs[0].sql
    assert '"warning_flags" = ' in repairs[0].sql


def test_repair_sql_escapes_literals() -> None:
    repairs = mod.build_repairs(
        local_rows=[
            {
                "row_id": "r'1",
                "record_id": 1,
                "parent_row_id": "",
                "level": 1,
                "sort_order": 1,
                "recognized_project_id": "S001",
                "recognized_cost_code": "01-21-0017",
                "split_amount": 10,
                "cost_code": "Owner's Cost",
                "project_name": "Project",
                "split_basis": "",
                "warning_flags": "[]",
            }
        ],
        remote_rows=[
            {
                "row_id": "r'1",
                "record_id": "1",
                "parent_row_id": "",
                "level": "1",
                "sort_order": "1",
                "recognized_project_id": "S001",
                "recognized_cost_code": "01-21-0017",
                "split_amount": "10",
                "cost_code": "Owner Cost",
                "project_name": "Project",
                "split_basis": "",
                "warning_flags": "[]",
            }
        ],
    )

    assert "Owner''s Cost" in repairs[0].sql
    assert "row_id\" = 'r''1'" in repairs[0].sql
