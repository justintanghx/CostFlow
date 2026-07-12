from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from costflow.services.cloud_migration_bundle_verify import canonical_file_sha256
from costflow.services.cloud_migration_cutover_evidence import (
    build_cloud_migration_cutover_evidence,
    write_cloud_migration_cutover_evidence_report,
)

ROOT = Path(__file__).resolve().parents[1]


def test_cloud_migration_cutover_evidence_marks_ready_when_artifacts_are_clean(tmp_path) -> None:
    readiness_json = tmp_path / "readiness.json"
    authority_manifest = tmp_path / "authority.json"
    comparison_manifest = tmp_path / "comparison.json"
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    table_payload = '{"project_id":"proj-1"}\n'
    table_path = tables_dir / "cloud_project_master.jsonl"
    table_path.write_text(table_payload, encoding="utf-8")
    digest = canonical_file_sha256(table_path)
    readiness_json.write_text(
        json.dumps(
            {
                "summary": {
                    "critical_tables": [],
                    "blocker_tables": {"high": [], "critical": []},
                    "pending_sync_tables": [],
                    "conflict_tables": [],
                }
            }
        ),
        encoding="utf-8",
    )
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
                        "sha256": digest,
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
                "machine_label": "pc-02",
                "tables": [
                    {
                        "table_name": "cloud_project_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_project_master",
                        "row_count": 1,
                        "file_name": "tables/cloud_project_master.jsonl",
                        "sha256": digest,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    report = build_cloud_migration_cutover_evidence(
        str(readiness_json),
        str(authority_manifest),
        comparison_manifest_paths=(str(comparison_manifest),),
    )

    assert report.cutover_ready is True
    assert report.requires_manual_review is False
    assert report.authority_bundle_kind == "inventory"
    assert report.authority_machine_label == "main-laptop"
    assert report.blocking_reasons == ()
    assert report.manual_review_items == ()
    assert report.comparisons[0].comparison_machine_label == "pc-02"
    assert report.comparisons[0].differing_table_count == 0


def test_cloud_migration_cutover_evidence_flags_blockers_and_manual_review(tmp_path) -> None:
    readiness_json = tmp_path / "readiness.json"
    authority_manifest = tmp_path / "authority.json"
    comparison_manifest = tmp_path / "comparison.json"
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    (tables_dir / "cloud_project_master.jsonl").write_text(
        '{"project_id":"proj-1"}\n', encoding="utf-8"
    )
    readiness_json.write_text(
        json.dumps(
            {
                "summary": {
                    "critical_tables": ["cell_state"],
                    "blocker_tables": {"high": ["split_rows"], "critical": ["cell_state"]},
                    "pending_sync_tables": ["sync_queue"],
                    "conflict_tables": ["conflict_log"],
                }
            }
        ),
        encoding="utf-8",
    )
    authority_manifest.write_text(
        json.dumps(
            {
                "bundle_kind": "comparison",
                "machine_label": "",
                "tables": [
                    {
                        "table_name": "cloud_project_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_project_master",
                        "row_count": 1,
                        "file_name": "tables/cloud_project_master.jsonl",
                        "sha256": "aaa",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    comparison_manifest.write_text(
        json.dumps(
            {
                "bundle_kind": "inventory",
                "machine_label": "pc-03",
                "tables": [
                    {
                        "table_name": "cloud_project_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_project_master",
                        "row_count": 2,
                        "file_name": "tables/cloud_project_master.jsonl",
                        "sha256": "bbb",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    report = build_cloud_migration_cutover_evidence(
        str(readiness_json),
        str(authority_manifest),
        comparison_manifest_paths=(str(comparison_manifest),),
    )
    json_path, markdown_path = write_cloud_migration_cutover_evidence_report(
        report,
        output_dir=str(tmp_path),
        timestamp="20260706T020000Z",
    )

    payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    markdown = Path(markdown_path).read_text(encoding="utf-8")

    assert report.cutover_ready is False
    assert report.requires_manual_review is True
    assert "authority manifest bundle_kind must be inventory" in report.blocking_reasons[0]
    assert report.authority_bundle_ok is False
    assert "authority inventory bundle is missing machine_label" in report.manual_review_items
    assert any("differs from authority" in item for item in report.manual_review_items)
    assert any("failed bundle verification" in item for item in report.manual_review_items)
    assert payload["critical_blockers"] == ["cell_state"]
    assert payload["comparisons"][0]["differing_table_count"] == 1
    assert "# Cloud Migration Cutover Evidence" in markdown
    assert "## Blocking Reasons" in markdown
    assert "## Manual Review Items" in markdown


def test_cloud_migration_cutover_evidence_script_runs_from_repo_root(tmp_path) -> None:
    readiness_json = tmp_path / "readiness.json"
    authority_manifest = tmp_path / "authority.json"
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    readiness_json.write_text(
        json.dumps(
            {
                "summary": {
                    "critical_tables": [],
                    "blocker_tables": {"high": [], "critical": []},
                    "pending_sync_tables": [],
                    "conflict_tables": [],
                }
            }
        ),
        encoding="utf-8",
    )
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

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "cloud_migration_cutover_evidence.py"),
            "--readiness-json",
            str(readiness_json),
            "--authority-manifest",
            str(authority_manifest),
            "--output-dir",
            str(tmp_path),
            "--timestamp",
            "20260706T030000Z",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "cloud_migration_cutover_evidence_20260706T030000Z.json" in result.stdout
    assert "cloud_migration_cutover_evidence_20260706T030000Z.md" in result.stdout
