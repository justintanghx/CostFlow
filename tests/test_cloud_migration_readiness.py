from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from costflow.db import MasterDataMirrorDAO, open_db
from costflow.schema import record_id_for_key
from costflow.services.cloud_migration_readiness import (
    build_cloud_migration_readiness,
    write_cloud_migration_readiness_report,
)

ROOT = Path(__file__).resolve().parents[1]


def test_cloud_migration_readiness_reports_orphans_and_sync_state(tmp_path) -> None:
    db_path = str(tmp_path / "readiness.db")
    db = open_db(db_path)
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "proj-1", "Alpha", "")
    dao.update_project_number("local", "proj-1", "P-001")
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, project_type, cost_owner, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        ("local", "proj-orphan", "Spec", "Owner", "1", "1"),
    )
    db.execute(
        """
        INSERT INTO sync_queue(entity_type, entity_key, action, payload_json, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, 'pending', ?, ?)
        """,
        ("project_master", "proj-1", "upsert", "{}", 1.0, 1.0),
    )
    db.execute(
        """
        INSERT INTO conflict_log(entity_type, entity_key, field_key, local_value, remote_value, created_at, payload_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("project_master", "proj-1", "project_name", "Alpha Local", "Alpha Cloud", 1.0, "{}"),
    )
    db.execute(
        """
        INSERT INTO flow_transactions(
            record_key, source_key, request_no, imported_at, updated_at, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        ("flow-1", "source-A", "REQ-1", 1.0, 1.0, "{}"),
    )
    valid_record_id = record_id_for_key("flow-1")
    db.execute(
        """
        INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (valid_record_id, "recognized_project_name", "Alpha", "user", 1.0, 1),
    )
    db.execute(
        """
        INSERT INTO cell_state(record_id, column, value, source, updated_at, is_user_modified)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (999999, "recognized_project_name", "Ghost", "user", 1.0, 1),
    )

    report = build_cloud_migration_readiness(db, database_path=db_path)

    project_master = report.table("cloud_project_master")
    project_profile = report.table("cloud_project_profile")
    cell_state = report.table("cell_state")
    assert project_master is not None
    assert project_profile is not None
    assert cell_state is not None
    assert project_master.classification == "cloud_authoritative_now"
    assert project_master.pending_sync_count == 1
    assert project_master.unresolved_conflict_count == 1
    assert project_profile.orphan_reference_count == 1
    assert cell_state.orphan_reference_count == 1
    assert "cloud_project_master" in report.summary["pending_sync_tables"]
    assert "cloud_project_master" in report.summary["conflict_tables"]
    assert "cloud_project_profile" in report.summary["orphan_tables"]
    assert "cell_state" in report.summary["blocker_tables"]["critical"]


def test_cloud_migration_readiness_writes_json_and_markdown(tmp_path) -> None:
    db = open_db(str(tmp_path / "write.db"))
    db.execute(
        """
        INSERT INTO sync_queue(entity_type, entity_key, action, payload_json, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, 'pending', ?, ?)
        """,
        ("project_master", "proj-pending", "upsert", "{}", 1.0, 1.0),
    )
    db.execute(
        """
        INSERT INTO conflict_log(entity_type, entity_key, field_key, local_value, remote_value, created_at, payload_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("project_master", "proj-pending", "project_name", "Local", "Remote", 1.0, "{}"),
    )
    report = build_cloud_migration_readiness(db, database_path=str(tmp_path / "write.db"))
    json_path, markdown_path = write_cloud_migration_readiness_report(
        report,
        root=str(tmp_path),
        timestamp="20260704T000000Z",
    )
    assert json_path.endswith(
        os.path.join("data", "diagnostics", "cloud_migration_readiness_20260704T000000Z.json")
    )
    assert markdown_path.endswith(
        os.path.join("data", "diagnostics", "cloud_migration_readiness_20260704T000000Z.md")
    )
    with open(json_path, encoding="utf-8") as handle:
        payload = json.load(handle)
    assert payload["schema_version"] >= 34
    with open(markdown_path, encoding="utf-8") as handle:
        markdown = handle.read()
    assert "# Cloud Migration Readiness" in markdown
    assert "`flow_transactions`" in markdown
    assert "## Tables With Pending Sync" in markdown
    assert "## Tables With Unresolved Conflicts" in markdown


def test_cloud_migration_readiness_script_runs_from_repo_root(tmp_path) -> None:
    db_path = tmp_path / "script.db"
    open_db(str(db_path)).close()
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "cloud_migration_readiness.py"),
            "--db",
            str(db_path),
            "--root",
            str(tmp_path),
            "--timestamp",
            "20260704T020000Z",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "cloud_migration_readiness_20260704T020000Z.json" in result.stdout
    assert "cloud_migration_readiness_20260704T020000Z.md" in result.stdout
