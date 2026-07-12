from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from costflow.services.cloud_migration_bundle_verify import (
    canonical_file_sha256,
    verify_cloud_migration_bundle,
    write_cloud_migration_bundle_verification_report,
)

ROOT = Path(__file__).resolve().parents[1]


def test_cloud_migration_bundle_verify_accepts_matching_manifest_and_file(tmp_path) -> None:
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    table_path = tables_dir / "cloud_project_master.jsonl"
    payload = '{"project_id":"proj-1"}\n'
    table_path.write_text(payload, encoding="utf-8")
    digest = canonical_file_sha256(table_path)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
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

    report = verify_cloud_migration_bundle(str(manifest_path))

    assert report.ok is True
    assert report.bundle_kind == "inventory"
    assert report.machine_label == "main-laptop"
    assert report.tables_checked == 1
    assert report.tables_ok == 1
    assert report.table_results[0].ok is True


def test_cloud_migration_bundle_verify_reports_missing_or_mismatched_files(tmp_path) -> None:
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    bad_path = tables_dir / "cloud_vendor_master.jsonl"
    bad_path.write_text('{"vendor_id":"v-1"}\n', encoding="utf-8")
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "bundle_kind": "unknown",
                "machine_label": "",
                "tables": [
                    {
                        "table_name": "cloud_project_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_project_master",
                        "row_count": 1,
                        "file_name": "tables/missing.jsonl",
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
            }
        ),
        encoding="utf-8",
    )

    report = verify_cloud_migration_bundle(str(manifest_path))
    json_path, markdown_path = write_cloud_migration_bundle_verification_report(
        report,
        output_dir=str(tmp_path),
        timestamp="20260706T040000Z",
    )

    payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    markdown = Path(markdown_path).read_text(encoding="utf-8")

    assert report.ok is False
    assert any("bundle_kind must be one of" in item for item in report.issues)
    assert any("referenced table file is missing" in item for item in report.issues)
    assert any("row_count mismatch" in item for item in report.issues)
    assert payload["ok"] is False
    assert "# Cloud Migration Bundle Verification" in markdown
    assert "## Issues" in markdown


def test_cloud_migration_bundle_verify_script_runs_from_repo_root(tmp_path) -> None:
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    table_path = tables_dir / "cloud_project_master.jsonl"
    payload = '{"project_id":"proj-1"}\n'
    table_path.write_text(payload, encoding="utf-8")
    digest = canonical_file_sha256(table_path)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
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
                        "sha256": digest,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "cloud_migration_verify_bundle.py"),
            "--manifest",
            str(manifest_path),
            "--output-dir",
            str(tmp_path),
            "--timestamp",
            "20260706T050000Z",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "cloud_migration_bundle_verify_20260706T050000Z.json" in result.stdout
    assert "cloud_migration_bundle_verify_20260706T050000Z.md" in result.stdout


def test_bundle_verification_normalizes_line_endings_but_rejects_content_changes(tmp_path) -> None:
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    table_path = tables_dir / "cloud_project_master.jsonl"
    table_path.write_bytes(b'{"project_id":"proj-1"}\r\n')
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "bundle_kind": "inventory",
                "machine_label": "cross-platform",
                "tables": [
                    {
                        "table_name": "cloud_project_master",
                        "classification": "cloud_authoritative_now",
                        "cloud_target": "cloud_project_master",
                        "row_count": 1,
                        "file_name": "tables/cloud_project_master.jsonl",
                        "sha256": canonical_file_sha256(table_path),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    table_path.write_bytes(b'{"project_id":"proj-1"}\n')
    assert verify_cloud_migration_bundle(str(manifest_path)).ok is True
    table_path.write_bytes(b'{"project_id":"proj-2"}\r\n')
    assert verify_cloud_migration_bundle(str(manifest_path)).ok is False
