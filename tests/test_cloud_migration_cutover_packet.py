from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from costflow.services.cloud_migration_bundle_verify import canonical_file_sha256
from costflow.services.cloud_migration_cutover_packet import (
    build_cloud_migration_cutover_packet,
    write_cloud_migration_cutover_packet_report,
)

ROOT = Path(__file__).resolve().parents[1]


def test_cloud_migration_cutover_packet_marks_ready_when_cutover_and_operator_evidence_are_complete(
    tmp_path,
) -> None:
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

    report = build_cloud_migration_cutover_packet(
        str(readiness_json),
        str(authority_manifest),
        comparison_manifest_paths=(str(comparison_manifest),),
        main_local_db_backup_path="C:/backups/main.db.bak",
        server_postgres_backup_ref="postgres://backup/20260706",
        released_client_version="2.2.0",
        released_client_package_ref="CostFlow-win-Setup-2.2.0.exe",
        readonly_fallback_client_ref="CostFlow-readonly-2.1.27.exe",
    )

    assert report.cutover_ready is True
    assert report.rollback_ready is True
    assert report.release_ready is True
    assert report.packet_ready is True
    assert report.requires_manual_review is False
    assert report.operator_gaps == ()
    assert report.authority_machine_label == "main-laptop"
    assert report.comparisons[0].comparison_machine_label == "pc-02"


def test_cloud_migration_cutover_packet_flags_operator_gaps_and_cutover_blockers(tmp_path) -> None:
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
                "bundle_kind": "comparison",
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

    report = build_cloud_migration_cutover_packet(
        str(readiness_json),
        str(authority_manifest),
        comparison_manifest_paths=(str(comparison_manifest),),
    )
    json_path, markdown_path = write_cloud_migration_cutover_packet_report(
        report,
        output_dir=str(tmp_path),
        timestamp="20260706T060000Z",
    )

    payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    markdown = Path(markdown_path).read_text(encoding="utf-8")

    assert report.cutover_ready is False
    assert report.rollback_ready is False
    assert report.release_ready is False
    assert report.packet_ready is False
    assert report.requires_manual_review is True
    assert "main_local_db_backup_path is missing" in report.operator_gaps
    assert any(
        "authority manifest bundle_kind must be inventory" in item
        for item in report.blocking_reasons
    )
    assert any("operator evidence missing" in item for item in report.blocking_reasons)
    assert any(
        "authority inventory bundle is missing machine_label" in item
        for item in report.manual_review_items
    )
    assert payload["packet_ready"] is False
    assert "# Cloud Migration Cutover Packet" in markdown
    assert "## Operator Gaps" in markdown
    assert "## Release Evidence" in markdown


def test_cloud_migration_cutover_packet_script_runs_from_repo_root(tmp_path) -> None:
    readiness_json = tmp_path / "readiness.json"
    authority_manifest = tmp_path / "authority.json"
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
            str(ROOT / "scripts" / "cloud_migration_cutover_packet.py"),
            "--readiness-json",
            str(readiness_json),
            "--authority-manifest",
            str(authority_manifest),
            "--main-local-db-backup-path",
            "C:/backups/main.db.bak",
            "--server-postgres-backup-ref",
            "postgres://backup/20260706",
            "--released-client-version",
            "2.2.0",
            "--released-client-package-ref",
            "CostFlow-win-Setup-2.2.0.exe",
            "--readonly-fallback-client-ref",
            "CostFlow-readonly-2.1.27.exe",
            "--output-dir",
            str(tmp_path),
            "--timestamp",
            "20260706T070000Z",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "cloud_migration_cutover_packet_20260706T070000Z.json" in result.stdout
    assert "cloud_migration_cutover_packet_20260706T070000Z.md" in result.stdout
