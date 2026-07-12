from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from costflow.services.cloud_migration_bundle_verify import verify_cloud_migration_bundle
from costflow.services.cloud_migration_compare import compare_cloud_migration_bundles

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_data_authority_audit import (  # noqa: E402
    build_authority_audit,
    write_authority_audit,
)


def _write_manifest(tmp_path: Path, entries: list[dict[str, object]]) -> Path:
    tables_dir = tmp_path / "tables"
    tables_dir.mkdir()
    manifest_entries = []
    for entry in entries:
        table_name = str(entry["table_name"])
        rows = list(entry.get("rows") or [{"id": table_name}])
        payload = "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows)
        (tables_dir / f"{table_name}.jsonl").write_text(payload, encoding="utf-8")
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
        json.dumps({"bundle_kind": "inventory", "tables": manifest_entries}),
        encoding="utf-8",
    )
    return manifest_path


def _write_import_plan(tmp_path: Path, entries: list[dict[str, object]]) -> Path:
    path = tmp_path / "import_plan.json"
    path.write_text(json.dumps({"tables": entries}), encoding="utf-8")
    return path


def test_authority_audit_accepts_reused_source_and_split_facts(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path,
        [
            {"table_name": "flow_transactions", "cloud_target": "source_transactions"},
            {"table_name": "split_rows", "cloud_target": "split_rows"},
            {"table_name": "sync_queue", "cloud_target": "migration_cutover_queue"},
        ],
    )
    import_plan = _write_import_plan(
        tmp_path,
        [
            {
                "source_table": "flow_transactions",
                "target_table": "source_transactions",
                "row_count": 1,
                "status": "ready",
            },
            {
                "source_table": "split_rows",
                "target_table": "split_rows",
                "row_count": 1,
                "status": "ready",
            },
            {
                "source_table": "sync_queue",
                "target_table": "",
                "row_count": 1,
                "status": "ignored",
            },
        ],
    )

    report = build_authority_audit(manifest, import_plan_path=import_plan)

    by_table = {item.source_table: item for item in report.tables}
    assert report.ready is True
    assert report.imported_authoritative_rows == 2
    assert report.archive_only_rows == 1
    assert by_table["split_rows"].storage_policy == "reuse_across_workflow_views"
    assert "cost_summary" in by_table["split_rows"].read_models
    assert by_table["sync_queue"].storage_policy == "archive_do_not_import"


def test_authority_audit_blocks_archive_only_table_import(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path,
        [{"table_name": "sync_queue", "cloud_target": "migration_cutover_queue"}],
    )
    import_plan = _write_import_plan(
        tmp_path,
        [
            {
                "source_table": "sync_queue",
                "target_table": "migration_cutover_queue",
                "row_count": 1,
                "status": "ready",
            }
        ],
    )

    report = build_authority_audit(manifest, import_plan_path=import_plan)

    assert report.ready is False
    assert report.blocking_issues == ("sync_queue is archive-only but planned for import",)


def test_authority_audit_blocks_view_like_duplicate_fact_target(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path,
        [{"table_name": "cloud_project_profile", "cloud_target": "project_info"}],
    )
    import_plan = _write_import_plan(
        tmp_path,
        [
            {
                "source_table": "cloud_project_profile",
                "target_table": "project_info",
                "row_count": 1,
                "status": "ready",
            }
        ],
    )

    report = build_authority_audit(manifest, import_plan_path=import_plan)

    assert report.ready is False
    assert report.tables[0].duplicates_business_fact is True
    assert "use read models instead" in report.blocking_issues[0]


def test_write_authority_audit_outputs_json_and_markdown(tmp_path: Path) -> None:
    manifest = _write_manifest(
        tmp_path, [{"table_name": "split_rows", "cloud_target": "split_rows"}]
    )
    report = build_authority_audit(manifest)

    json_path, markdown_path = write_authority_audit(
        report,
        output_dir=tmp_path / "artifacts",
        timestamp="20260707T010203Z",
    )

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    markdown = markdown_path.read_text(encoding="utf-8")
    assert payload["ready"] is True
    assert "# Phase 9 Data Authority Audit" in markdown
    assert "One business fact is stored once" in markdown


def test_repository_nonproduction_authority_baseline_is_hash_verified_and_comparable() -> None:
    fixture_dir = ROOT / "tests" / "fixtures" / "phase9_nonproduction_authority"
    authority = fixture_dir / "authority_manifest.json"
    comparison = fixture_dir / "comparison_manifest.json"
    plan = fixture_dir / "import_plan.json"
    baseline = json.loads((fixture_dir / "baseline.json").read_text(encoding="utf-8"))

    assert verify_cloud_migration_bundle(str(authority)).ok is True
    assert verify_cloud_migration_bundle(str(comparison)).ok is True
    diff = compare_cloud_migration_bundles(str(authority), str(comparison))
    assert diff.differing_table_count == baseline["expected"]["authority_vs_comparison_differences"]
    report = build_authority_audit(authority, import_plan_path=plan)
    assert report.ready is True
    assert report.table_count == baseline["expected"]["five_layer_table_count"]
    assert report.imported_authoritative_rows == baseline["expected"]["five_layer_row_count"]
