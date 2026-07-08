from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_bundle_import  # noqa: E402
from phase9_bundle_import import (  # noqa: E402
    _database_from_dsn,
    build_import_plan,
    render_import_sql,
)


def _write_bundle(tmp_path: Path, *, table_name: str = "cloud_project_master") -> Path:
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    rows = [
        {
            "org_id": "local",
            "project_id": "project-1",
            "project_name": "Alpha",
            "project_number": "P-001",
            "local_only": "skip-me",
        }
    ]
    payload = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    table_path = tables_dir / f"{table_name}.jsonl"
    table_path.write_bytes(payload.encode("utf-8"))
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "bundle_kind": "inventory",
                "machine_label": "main",
                "tables": [
                    {
                        "table_name": table_name,
                        "classification": "cloud_authoritative_now",
                        "cloud_target": table_name,
                        "row_count": len(rows),
                        "file_name": f"tables/{table_name}.jsonl",
                        "sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return manifest_path


def _write_bundle_with_entries(tmp_path: Path, entries: list[dict[str, object]]) -> Path:
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    manifest_entries = []
    for entry in entries:
        table_name = str(entry["table_name"])
        rows = list(entry.get("rows") or [{"id": 1}])
        payload = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows
        )
        table_path = tables_dir / f"{table_name}.jsonl"
        table_path.write_bytes(payload.encode("utf-8"))
        manifest_entries.append(
            {
                "table_name": table_name,
                "classification": str(
                    entry.get("classification") or "migration_required_user_data"
                ),
                "cloud_target": str(entry.get("cloud_target") or table_name),
                "row_count": len(rows),
                "file_name": f"tables/{table_name}.jsonl",
                "sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
            }
        )
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "bundle_kind": "inventory",
                "machine_label": "main",
                "tables": manifest_entries,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return manifest_path


def test_database_from_dsn_decodes_database_name() -> None:
    assert (
        _database_from_dsn("postgresql://costflow_business:secret@db:5432/costflow_shadow")
        == "costflow_shadow"
    )


def test_build_import_plan_intersects_remote_columns(tmp_path) -> None:
    manifest = _write_bundle(tmp_path)

    plan = build_import_plan(
        manifest,
        target="shadow",
        database="costflow_shadow",
        remote_columns={
            "cloud_project_master": (
                "org_id",
                "project_id",
                "project_name",
                "project_number",
            )
        },
        apply=False,
        replace=True,
    )

    assert plan.ready is True
    assert plan.tables[0].target_table == "cloud_project_master"
    assert plan.tables[0].import_columns == (
        "org_id",
        "project_id",
        "project_name",
        "project_number",
    )
    assert plan.tables[0].skipped_columns == ("local_only",)


def test_build_import_plan_blocks_missing_remote_table(tmp_path) -> None:
    manifest = _write_bundle(tmp_path)

    plan = build_import_plan(
        manifest,
        target="shadow",
        database="costflow_shadow",
        remote_columns={},
        apply=False,
        replace=True,
    )

    assert plan.ready is False
    assert "target table does not exist" in plan.issues[0]


def test_build_import_plan_can_explicitly_ignore_evidence_tables(tmp_path) -> None:
    manifest = _write_bundle_with_entries(
        tmp_path,
        [
            {
                "table_name": "sync_queue",
                "cloud_target": "migration_cutover_queue",
                "rows": [{"id": 1, "status": "pending"}],
            }
        ],
    )

    blocked = build_import_plan(
        manifest,
        target="shadow",
        database="costflow_shadow",
        remote_columns={},
        apply=False,
        replace=True,
    )
    ignored = build_import_plan(
        manifest,
        target="shadow",
        database="costflow_shadow",
        remote_columns={},
        apply=False,
        replace=True,
        ignore_non_importable_evidence_tables=True,
    )

    assert blocked.ready is False
    assert blocked.tables[0].status == "blocked"
    assert ignored.ready is True
    assert ignored.tables[0].status == "ignored"


def test_render_import_sql_uses_transaction_and_replace(tmp_path) -> None:
    manifest = _write_bundle(tmp_path)
    plan = build_import_plan(
        manifest,
        target="shadow",
        database="costflow_shadow",
        remote_columns={
            "cloud_project_master": (
                "org_id",
                "project_id",
                "project_name",
                "project_number",
            )
        },
        apply=True,
        replace=True,
    )

    sql = render_import_sql(plan)

    assert "\\set ON_ERROR_STOP on" in sql
    assert "begin;" in sql
    assert 'delete from public."cloud_project_master";' in sql
    assert 'insert into public."cloud_project_master"' in sql
    assert "'Alpha'" in sql
    assert "local_only" not in sql
    assert sql.endswith("commit;\n")


def test_render_import_sql_converts_empty_numeric_values_to_null(tmp_path) -> None:
    manifest = _write_bundle_with_entries(
        tmp_path,
        [
            {
                "table_name": "cloud_budget_rows",
                "cloud_target": "cloud_budget_rows",
                "classification": "cloud_authoritative_now",
                "rows": [{"id": "row-1", "budget_amount": ""}],
            }
        ],
    )
    plan = build_import_plan(
        manifest,
        target="shadow",
        database="costflow_shadow",
        remote_columns={"cloud_budget_rows": ("id", "budget_amount")},
        remote_column_types={
            "cloud_budget_rows": {"id": "text", "budget_amount": "double precision"}
        },
        apply=True,
        replace=True,
    )

    sql = render_import_sql(plan)

    assert "values ('row-1', NULL);" in sql


def test_render_import_sql_normalizes_grouped_numeric_values(tmp_path) -> None:
    manifest = _write_bundle_with_entries(
        tmp_path,
        [
            {
                "table_name": "cloud_budget_rows",
                "cloud_target": "cloud_budget_rows",
                "classification": "cloud_authoritative_now",
                "rows": [{"id": "row-1", "budget_amount": "36,919.68"}],
            }
        ],
    )
    plan = build_import_plan(
        manifest,
        target="shadow",
        database="costflow_shadow",
        remote_columns={"cloud_budget_rows": ("id", "budget_amount")},
        remote_column_types={
            "cloud_budget_rows": {"id": "text", "budget_amount": "double precision"}
        },
        apply=True,
        replace=True,
    )

    sql = render_import_sql(plan)

    assert "36919.68" in sql
    assert "36,919.68" not in sql


def test_main_blocks_prod_replace_without_explicit_confirmation(monkeypatch, tmp_path) -> None:
    manifest = _write_bundle(tmp_path)
    env_path = tmp_path / "phase9.env"
    env_path.write_text(
        "PHASE9_PROD_DB_DSN=postgresql://costflow_business:secret@db:5432/postgres\n",
        encoding="utf-8",
    )

    called = False

    def fake_remote_columns(*args, **kwargs):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(phase9_bundle_import, "_remote_table_columns", fake_remote_columns)

    with pytest.raises(SystemExit, match="production replace requires"):
        phase9_bundle_import.main(
            [
                "--env-file",
                str(env_path),
                "--manifest",
                str(manifest),
                "--target",
                "prod",
                "--replace",
                "--apply",
            ]
        )
    assert called is False
