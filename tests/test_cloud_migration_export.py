from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from costflow.db import MasterDataMirrorDAO, open_db
from costflow.services.cloud_migration_bundle_verify import verify_cloud_migration_bundle
from costflow.services.cloud_migration_export import write_cloud_migration_export_bundle

ROOT = Path(__file__).resolve().parents[1]


def test_cloud_migration_export_writes_manifest_and_jsonl(tmp_path) -> None:
    db_path = str(tmp_path / "export.db")
    db = open_db(db_path)
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project("local", "proj-1", "Alpha", "")
    dao.update_project_number("local", "proj-1", "P-001")

    bundle = write_cloud_migration_export_bundle(
        db,
        database_path=db_path,
        root=str(tmp_path),
        timestamp="20260704T030000Z",
        bundle_kind="inventory",
        machine_label="main-laptop",
    )

    assert bundle.exported_table_count >= 1
    assert bundle.exported_row_count >= 1
    assert bundle.bundle_kind == "inventory"
    assert bundle.machine_label == "main-laptop"
    assert bundle.manifest_path.endswith(
        os.path.join(
            "data",
            "diagnostics",
            "cloud_migration_export_20260704T030000Z",
            "manifest.json",
        )
    )
    manifest = json.loads(Path(bundle.manifest_path).read_text(encoding="utf-8"))
    assert manifest["bundle_kind"] == "inventory"
    assert manifest["machine_label"] == "main-laptop"
    assert "readiness_summary" in manifest
    project_entry = next(
        table for table in manifest["tables"] if table["table_name"] == "cloud_project_master"
    )
    table_path = Path(bundle.directory) / project_entry["file_name"]
    row = json.loads(table_path.read_text(encoding="utf-8").splitlines()[0])
    assert row["project_id"] == "proj-1"
    assert row["project_number"] == "P-001"
    assert verify_cloud_migration_bundle(bundle.manifest_path).ok is True


def test_cloud_migration_export_skips_do_not_migrate_tables(tmp_path) -> None:
    db_path = str(tmp_path / "skip.db")
    db = open_db(db_path)
    # An old installation may still contain this retired device-private table.
    # New databases intentionally no longer create it.
    db.execute("CREATE TABLE translation_cache(src_hash TEXT, src_text TEXT, dst_text TEXT, provider TEXT, updated_at REAL)")
    db.execute(
        """
        INSERT INTO translation_cache(src_hash, src_text, dst_text, provider, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("hash-1", "hello", "hello translated", "local", 1.0),
    )

    bundle = write_cloud_migration_export_bundle(
        db,
        database_path=db_path,
        output_dir=str(tmp_path / "bundle"),
        bundle_kind="comparison",
        machine_label="compare-01",
    )

    assert all(table.table_name != "translation_cache" for table in bundle.tables)
    assert bundle.bundle_kind == "comparison"


def test_cloud_migration_export_script_runs_from_repo_root(tmp_path) -> None:
    db_path = tmp_path / "script.db"
    db = open_db(str(db_path))
    MasterDataMirrorDAO(db).upsert_vendor(
        "local",
        "vendor-1",
        "Vendor A",
        vendor_number="V-001",
    )
    db.close()

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "cloud_migration_export_bundle.py"),
            "--db",
            str(db_path),
            "--root",
            str(tmp_path),
            "--timestamp",
            "20260704T040000Z",
            "--bundle-kind",
            "comparison",
            "--machine-label",
            "pc-02",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "cloud_migration_export_20260704T040000Z" in result.stdout
    assert "manifest.json" in result.stdout


def test_cloud_migration_export_rejects_unknown_bundle_kind(tmp_path) -> None:
    db = open_db(str(tmp_path / "invalid-kind.db"))

    try:
        write_cloud_migration_export_bundle(db, bundle_kind="unknown")
    except ValueError as exc:
        assert "bundle_kind" in str(exc)
    else:
        raise AssertionError("expected invalid bundle_kind to be rejected")
