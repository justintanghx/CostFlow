from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_final_data_invariants as mod  # noqa: E402


def test_csv_field_limit_falls_back_to_largest_runtime_value(monkeypatch) -> None:
    accepted: list[int] = []

    def field_size_limit(value: int) -> int:
        if value > 4096:
            raise OverflowError("C long overflow")
        accepted.append(value)
        return value

    monkeypatch.setattr(mod.csv, "field_size_limit", field_size_limit)

    assert mod._configure_csv_field_size_limit(10_000) == 4096
    assert accepted[-1] == 4096


def test_compare_table_normalizes_numeric_values() -> None:
    spec = mod.TableSpec(
        "split_rows",
        ("row_id", "split_amount"),
        ("row_id",),
        numeric_columns=("split_amount",),
        amount_columns=("split_amount",),
    )

    result = mod.compare_table(
        spec,
        local_rows=[{"row_id": "r1", "split_amount": 100.0}],
        remote_rows=[{"row_id": "r1", "split_amount": "100"}],
    )

    assert result.ok is True
    assert result.amount_sums["split_amount"] == {"local": "100", "remote": "100"}


def test_compare_table_reports_business_mismatch() -> None:
    spec = mod.TableSpec(
        "cloud_project_budget_versions",
        ("project_id", "version_id", "budget_amount"),
        ("project_id", "version_id"),
        numeric_columns=("budget_amount",),
        amount_columns=("budget_amount",),
    )

    result = mod.compare_table(
        spec,
        local_rows=[{"project_id": "p1", "version_id": "v1", "budget_amount": 500}],
        remote_rows=[{"project_id": "p1", "version_id": "v1", "budget_amount": "600"}],
    )

    assert result.ok is False
    assert any("amount sum mismatch" in issue for issue in result.issues)
    assert result.local_md5 != result.remote_md5
    assert result.sample_diffs == (
        {
            "row_index": 0,
            "row_key": {"project_id": "p1", "version_id": "v1"},
            "differing_columns": ["budget_amount"],
            "local": {"budget_amount": "500"},
            "remote": {"budget_amount": "600"},
        },
    )


def test_compare_table_samples_non_numeric_field_diffs() -> None:
    spec = mod.TableSpec(
        "split_rows",
        ("row_id", "recognized_cost_code", "cost_code", "split_amount"),
        ("row_id",),
        numeric_columns=("split_amount",),
        amount_columns=("split_amount",),
    )

    result = mod.compare_table(
        spec,
        local_rows=[
            {
                "row_id": "r1",
                "recognized_cost_code": "07-40-0030",
                "cost_code": "07-40-0030",
                "split_amount": 2951,
            }
        ],
        remote_rows=[
            {
                "row_id": "r1",
                "recognized_cost_code": "07-40-0000",
                "cost_code": "07-40-0030",
                "split_amount": "2951.0",
            }
        ],
    )

    assert result.ok is False
    assert result.amount_sums["split_amount"] == {"local": "2951", "remote": "2951"}
    assert result.sample_diffs[0]["differing_columns"] == ["recognized_cost_code"]
    assert result.sample_diffs[0]["local"] == {"recognized_cost_code": "07-40-0030"}
    assert result.sample_diffs[0]["remote"] == {"recognized_cost_code": "07-40-0000"}


def test_compare_table_truncates_large_sample_values() -> None:
    spec = mod.TableSpec(
        "cloud_project_budget_versions",
        ("project_id", "version_id", "snapshot_json"),
        ("project_id", "version_id"),
    )

    result = mod.compare_table(
        spec,
        local_rows=[{"project_id": "p1", "version_id": "v1", "snapshot_json": "x" * 700}],
        remote_rows=[{"project_id": "p1", "version_id": "v1", "snapshot_json": "y" * 700}],
    )

    assert len(result.sample_diffs[0]["local"]["snapshot_json"]) < 550
    assert "<truncated 200 chars>" in result.sample_diffs[0]["local"]["snapshot_json"]


def test_compare_business_views_collects_table_issues() -> None:
    view = mod.BusinessViewSpec(
        "budgets",
        (
            mod.TableSpec(
                "cloud_project_budget_versions",
                ("project_id", "version_id", "budget_amount"),
                ("project_id", "version_id"),
                numeric_columns=("budget_amount",),
                amount_columns=("budget_amount",),
            ),
        ),
    )

    result = mod.compare_business_views(
        (view,),
        local_fetcher=lambda _spec: [
            {"project_id": "p1", "version_id": "v1", "budget_amount": 500}
        ],
        remote_fetcher=lambda _spec: [
            {"project_id": "p1", "version_id": "v1", "budget_amount": "600"}
        ],
    )

    assert result["budgets"].ok is False
    assert "cloud_project_budget_versions" in result["budgets"].issues[0]


def test_business_view_specs_cover_phase9_required_views() -> None:
    required = {
        "project_costs",
        "payments",
        "indicators",
        "budgets",
        "contracts",
        "report_snapshots",
    }

    assert {view.key for view in mod.BUSINESS_VIEW_SPECS} == required


def test_budget_business_invariants_exclude_raw_workbook_metadata() -> None:
    budget_tables = {
        table.name: table
        for view in mod.BUSINESS_VIEW_SPECS
        if view.key == "budgets"
        for table in view.tables
    }

    budget_version_columns = set(budget_tables["cloud_project_budget_versions"].columns)

    assert "budget_amount" in budget_version_columns
    assert "snapshot_json" not in budget_version_columns
    assert "recognized_json" not in budget_version_columns
    assert "column_label_map_json" not in budget_version_columns
