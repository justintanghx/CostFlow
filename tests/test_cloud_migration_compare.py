from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from costflow.services.cloud_migration_compare import (
    compare_cloud_migration_bundles,
    write_cloud_migration_bundle_comparison_report,
)

ROOT = Path(__file__).resolve().parents[1]


def test_cloud_migration_compare_reports_changed_and_missing_tables(tmp_path) -> None:
    authority_manifest = tmp_path / "authority-manifest.json"
    comparison_manifest = tmp_path / "comparison-manifest.json"
    authority_manifest.write_text(
        json.dumps(
            {
                "bundle_kind": "inventory",
                "machine_label": "main-laptop",
                "tables": [
                    {
                        "table_name": "cloud_project_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_project_master",
                        "row_count": 1,
                        "file_name": "tables/cloud_project_master.jsonl",
                        "sha256": "aaa",
                    },
                    {
                        "table_name": "cloud_vendor_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_vendor_master",
                        "row_count": 2,
                        "file_name": "tables/cloud_vendor_master.jsonl",
                        "sha256": "bbb",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    comparison_manifest.write_text(
        json.dumps(
            {
                "bundle_kind": "comparison",
                "machine_label": "pc-02",
                "tables": [
                    {
                        "table_name": "cloud_project_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_project_master",
                        "row_count": 2,
                        "file_name": "tables/cloud_project_master.jsonl",
                        "sha256": "ccc",
                    },
                    {
                        "table_name": "cloud_budget_rows",
                        "classification": "migration_required_user_data",
                        "cloud_target": "budget_rows",
                        "row_count": 5,
                        "file_name": "tables/cloud_budget_rows.jsonl",
                        "sha256": "ddd",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    report = compare_cloud_migration_bundles(
        str(authority_manifest),
        str(comparison_manifest),
    )

    assert report.authority_bundle_kind == "inventory"
    assert report.comparison_bundle_kind == "comparison"
    assert report.authority_machine_label == "main-laptop"
    assert report.comparison_machine_label == "pc-02"
    assert report.differing_table_count == 3
    assert report.identical_table_count == 0
    statuses = {item.table_name: item.status for item in report.table_diffs}
    assert statuses["cloud_project_master"] == "different"
    assert statuses["cloud_vendor_master"] == "missing_in_comparison"
    assert statuses["cloud_budget_rows"] == "missing_in_authority"


def test_cloud_migration_compare_writes_json_and_markdown(tmp_path) -> None:
    authority_manifest = tmp_path / "authority.json"
    comparison_manifest = tmp_path / "comparison.json"
    authority_manifest.write_text(
        json.dumps(
            {
                "bundle_kind": "inventory",
                "machine_label": "main",
                "tables": [
                    {
                        "table_name": "cloud_project_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_project_master",
                        "row_count": 1,
                        "file_name": "tables/cloud_project_master.jsonl",
                        "sha256": "same",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    comparison_manifest.write_text(
        json.dumps(
            {
                "bundle_kind": "comparison",
                "machine_label": "other",
                "tables": [
                    {
                        "table_name": "cloud_project_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_project_master",
                        "row_count": 1,
                        "file_name": "tables/cloud_project_master.jsonl",
                        "sha256": "same",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    report = compare_cloud_migration_bundles(
        str(authority_manifest),
        str(comparison_manifest),
    )
    json_path, markdown_path = write_cloud_migration_bundle_comparison_report(
        report,
        output_dir=str(tmp_path),
        timestamp="20260706T000000Z",
    )

    payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    markdown = Path(markdown_path).read_text(encoding="utf-8")

    assert payload["identical_table_count"] == 1
    assert payload["differing_table_count"] == 0
    assert "# Cloud Migration Bundle Comparison" in markdown
    assert "`cloud_project_master`" in markdown


def test_cloud_migration_compare_script_runs_from_repo_root(tmp_path) -> None:
    authority_manifest = tmp_path / "authority.json"
    comparison_manifest = tmp_path / "comparison.json"
    authority_manifest.write_text(
        json.dumps(
            {
                "bundle_kind": "inventory",
                "machine_label": "main",
                "tables": [],
            }
        ),
        encoding="utf-8",
    )
    comparison_manifest.write_text(
        json.dumps(
            {
                "bundle_kind": "comparison",
                "machine_label": "other",
                "tables": [],
            }
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "cloud_migration_compare_bundles.py"),
            "--authority-manifest",
            str(authority_manifest),
            "--comparison-manifest",
            str(comparison_manifest),
            "--output-dir",
            str(tmp_path),
            "--timestamp",
            "20260706T010000Z",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "cloud_migration_bundle_compare_20260706T010000Z.json" in result.stdout
    assert "cloud_migration_bundle_compare_20260706T010000Z.md" in result.stdout
