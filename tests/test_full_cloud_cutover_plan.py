from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from costflow.services.full_cloud_cutover import (
    build_cutover_plan,
    cutover_policy_sha256,
    load_table_policy,
    verify_cutover_bundle,
    write_cutover_bundle,
)


def _make_db(path: Path) -> str:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE cloud_project_master(
                project_id TEXT PRIMARY KEY,
                project_name TEXT NOT NULL
            );
            INSERT INTO cloud_project_master VALUES ('p1', 'Project One');

            CREATE TABLE audit_log(
                id INTEGER PRIMARY KEY,
                created_at TEXT NOT NULL,
                message TEXT NOT NULL
            );
            INSERT INTO audit_log VALUES (1, '2025-01-01T00:00:00+00:00', 'old');
            INSERT INTO audit_log VALUES (2, '2026-07-01T00:00:00+00:00', 'retained');

            CREATE TABLE presenter_cache(cache_key TEXT PRIMARY KEY, payload BLOB);
            INSERT INTO presenter_cache VALUES ('stale', X'00');

            CREATE TABLE sync_queue(
                id INTEGER PRIMARY KEY,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            INSERT INTO sync_queue VALUES (1, 'pending', '{}');
            """
        )
        connection.commit()
    finally:
        connection.close()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _policy(path: Path, *, include_cache: bool = True) -> Path:
    tables: dict[str, object] = {
        "cloud_project_master": {
            "disposition": "durable_business",
            "target_table": "cloud_project_master",
            "cloud_absent_action": "tombstone",
        },
        "audit_log": {
            "disposition": "history_180d",
            "target_table": "cloud_audit_log",
            "timestamp_column": "created_at",
            "cloud_absent_action": "preserve",
        },
        "sync_queue": {
            "disposition": "sync_control_exclude",
            "pending_predicate": "status IN ('pending', 'retry', 'dead')",
            "cloud_absent_action": "preserve",
        },
    }
    if include_cache:
        tables["presenter_cache"] = {
            "disposition": "rebuildable_cache_exclude",
            "cloud_absent_action": "preserve",
        }
    path.write_text(json.dumps({"schema_version": 1, "tables": tables}), encoding="utf-8")
    return path


def test_cutover_plan_is_hash_bound_and_fail_closed_on_pending_sync(tmp_path: Path) -> None:
    database = tmp_path / "authority.db"
    digest = _make_db(database)
    policy = load_table_policy(_policy(tmp_path / "policy.json"))

    plan = build_cutover_plan(
        database,
        expected_sha256=digest,
        policy=policy,
        now=datetime(2026, 7, 13, tzinfo=UTC),
    )

    by_name = {item.table_name: item for item in plan.tables}
    assert plan.source_sha256 == digest
    assert plan.table_count == 4
    assert plan.ready is False
    assert "sync_queue has 1 unresolved control rows" in plan.blocking_issues
    assert by_name["cloud_project_master"].source_columns == (
        "project_id",
        "project_name",
    )
    assert by_name["cloud_project_master"].selected_rows == 1
    assert by_name["cloud_project_master"].cloud_absent_action == "tombstone"
    assert by_name["audit_log"].source_rows == 2
    assert by_name["audit_log"].selected_rows == 1
    assert by_name["presenter_cache"].selected_rows == 0
    assert {
        "cloud_account_requests",
        "cloud_profiles",
        "cloud_sessions",
        "cloud_user_roles",
    }.issubset(set(plan.protected_cloud_tables))
    assert plan.quarantine.runtime_read_allowed is False
    assert plan.quarantine.retention_days == 30
    assert plan.quarantine.delete_only_after_parity is True


def test_cutover_plan_blocks_unclassified_tables_before_any_target_action(tmp_path: Path) -> None:
    database = tmp_path / "authority.db"
    digest = _make_db(database)
    policy = load_table_policy(_policy(tmp_path / "policy.json", include_cache=False))

    plan = build_cutover_plan(database, expected_sha256=digest, policy=policy)

    assert plan.ready is False
    assert "unclassified local table: presenter_cache" in plan.blocking_issues
    assert plan.target_actions_authorized is False


def test_cutover_plan_can_explicitly_discard_superseded_sync_control_rows(
    tmp_path: Path,
) -> None:
    database = tmp_path / "authority.db"
    digest = _make_db(database)
    policy_path = _policy(tmp_path / "policy.json")
    payload = json.loads(policy_path.read_text(encoding="utf-8"))
    payload["tables"]["sync_queue"].update(
        {
            "unresolved_action": "discard_after_authority_capture",
            "reason": (
                "The approved cutover makes this device's durable facts authoritative; "
                "the retired delivery queue is not business data."
            ),
        }
    )
    policy_path.write_text(json.dumps(payload), encoding="utf-8")

    plan = build_cutover_plan(
        database,
        expected_sha256=digest,
        policy=load_table_policy(policy_path),
    )

    sync = next(item for item in plan.tables if item.table_name == "sync_queue")
    assert plan.ready is True
    assert sync.unresolved_control_rows == 1
    assert sync.unresolved_action == "discard_after_authority_capture"
    assert sync.upload is False


def test_cutover_plan_rejects_source_hash_mismatch_before_open(tmp_path: Path) -> None:
    database = tmp_path / "authority.db"
    _make_db(database)
    policy = load_table_policy(_policy(tmp_path / "policy.json"))

    with pytest.raises(ValueError, match="source SQLite SHA-256 mismatch"):
        build_cutover_plan(database, expected_sha256="0" * 64, policy=policy)


def test_cutover_policy_rejects_platform_identity_tombstones(tmp_path: Path) -> None:
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "tables": {
                    "cloud_profiles": {
                        "disposition": "durable_business",
                        "target_table": "cloud_profiles",
                        "cloud_absent_action": "tombstone",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="protected cloud platform table"):
        load_table_policy(policy_path)


def test_cutover_plan_exports_only_manual_rows_for_mixed_derived_table(tmp_path: Path) -> None:
    database = tmp_path / "authority.db"
    connection = sqlite3.connect(database)
    try:
        connection.executescript(
            """
            CREATE TABLE split_rows(
                row_id TEXT PRIMARY KEY,
                is_user_modified INTEGER NOT NULL,
                split_amount REAL
            );
            INSERT INTO split_rows VALUES ('auto', 0, 10.0);
            INSERT INTO split_rows VALUES ('manual', 1, 20.0);
            """
        )
        connection.commit()
    finally:
        connection.close()
    digest = hashlib.sha256(database.read_bytes()).hexdigest()
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "tables": {
                    "split_rows": {
                        "disposition": "durable_business",
                        "target_table": "split_rows",
                        "row_predicate": "COALESCE(is_user_modified, 0) = 1",
                        "cloud_absent_action": "tombstone",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    plan = build_cutover_plan(
        database,
        expected_sha256=digest,
        policy=load_table_policy(policy_path),
    )

    assert plan.ready is True
    assert plan.tables[0].source_rows == 2
    assert plan.tables[0].selected_rows == 1


def test_cutover_plan_rejects_nonempty_wal_before_inventory(tmp_path: Path) -> None:
    database = tmp_path / "authority.db"
    digest = _make_db(database)
    Path(f"{database}-wal").write_bytes(b"live-wal")

    with pytest.raises(ValueError, match="non-empty WAL"):
        build_cutover_plan(
            database,
            expected_sha256=digest,
            policy=load_table_policy(_policy(tmp_path / "policy.json")),
        )


def test_cutover_plan_blocks_two_nonempty_sources_for_one_target(tmp_path: Path) -> None:
    database = tmp_path / "authority.db"
    connection = sqlite3.connect(database)
    try:
        connection.executescript(
            """
            CREATE TABLE old_source(id INTEGER PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE new_source(id INTEGER PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO old_source VALUES (1, 'old');
            INSERT INTO new_source VALUES (1, 'new');
            """
        )
        connection.commit()
    finally:
        connection.close()
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "tables": {
                    name: {
                        "disposition": "durable_business",
                        "target_table": "business_rows",
                        "cloud_absent_action": "tombstone",
                    }
                    for name in ("old_source", "new_source")
                },
            }
        ),
        encoding="utf-8",
    )

    plan = build_cutover_plan(
        database,
        expected_sha256=hashlib.sha256(database.read_bytes()).hexdigest(),
        policy=load_table_policy(policy_path),
    )

    assert plan.ready is False
    assert plan.target_actions_authorized is False
    assert plan.blocking_issues == (
        "multiple non-empty local tables target business_rows: new_source, old_source",
    )


def test_cutover_bundle_exports_exact_selected_rows_and_plan_hashes(tmp_path: Path) -> None:
    database = tmp_path / "authority.db"
    digest = _make_db(database)
    policy_path = _policy(tmp_path / "policy.json")
    payload = json.loads(policy_path.read_text(encoding="utf-8"))
    payload["tables"]["sync_queue"].update(
        {
            "unresolved_action": "discard_after_authority_capture",
            "reason": "Approved authority capture supersedes retired delivery state.",
        }
    )
    policy_path.write_text(json.dumps(payload), encoding="utf-8")

    policy = load_table_policy(policy_path)
    bundle = write_cutover_bundle(
        database,
        expected_sha256=digest,
        policy=policy,
        output_dir=tmp_path / "bundle",
        now=datetime(2026, 7, 13, tzinfo=UTC),
    )

    manifest = json.loads(Path(bundle.manifest_path).read_text(encoding="utf-8"))
    exported = {item["source_table"]: item for item in manifest["tables"]}
    assert manifest["source_sha256"] == digest
    assert manifest["policy_sha256"] == cutover_policy_sha256(policy)
    assert manifest["ready"] is True
    assert exported["cloud_project_master"]["row_count"] == 1
    assert exported["cloud_project_master"]["source_columns"] == [
        "project_id",
        "project_name",
    ]
    assert exported["audit_log"]["row_count"] == 1
    assert exported["presenter_cache"]["exported"] is False
    assert exported["sync_queue"]["exported"] is False
    for item in manifest["tables"]:
        if item["exported"]:
            table_file = Path(bundle.directory) / item["file_name"]
            assert table_file.is_file()
            assert hashlib.sha256(table_file.read_bytes()).hexdigest() == item["sha256"]
            assert item["sha256"] == item["selected_content_hash"]

    assert verify_cutover_bundle(
        Path(bundle.manifest_path),
        expected_source_sha256=digest,
        expected_policy_sha256=cutover_policy_sha256(policy),
        expected_policy=policy,
    ).ok
    project_file = Path(bundle.directory) / exported["cloud_project_master"]["file_name"]
    project_file.write_text('{"project_id":"tampered"}\n', encoding="utf-8")
    verification = verify_cutover_bundle(
        Path(bundle.manifest_path),
        expected_source_sha256=digest,
        expected_policy_sha256=cutover_policy_sha256(policy),
        expected_policy=policy,
    )
    assert verification.ok is False
    assert any("hash mismatch" in issue for issue in verification.issues)
