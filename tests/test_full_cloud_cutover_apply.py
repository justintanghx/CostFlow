from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from costflow.services.full_cloud_cutover import load_table_policy, write_cutover_bundle
from costflow.services.full_cloud_cutover_apply import (
    CutoverApplyTablePlan,
    CutoverTargetTableResult,
    TargetTableSchema,
    active_cutover_rows_count,
    apply_cutover_plan,
    build_cutover_apply_plan,
    canonical_target_rows_hash,
    cutover_parity_columns,
    transform_cutover_row,
)


def _bundle(tmp_path: Path, *, extra_source_column: bool = False) -> tuple[Path, str, object]:
    database = tmp_path / "authority.db"
    connection = sqlite3.connect(database)
    try:
        extra_definition = ", local_only TEXT NOT NULL DEFAULT ''" if extra_source_column else ""
        extra_value = ", 'unmapped'" if extra_source_column else ""
        connection.executescript(
            f"""
            CREATE TABLE cloud_project_master(
                org_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                project_name TEXT NOT NULL
                {extra_definition},
                PRIMARY KEY(org_id, project_id)
            );
            INSERT INTO cloud_project_master VALUES ('local', 'p1', 'Alpha'{extra_value});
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
                    "cloud_project_master": {
                        "disposition": "durable_business",
                        "target_table": "cloud_project_master",
                        "cloud_absent_action": "tombstone",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    policy = load_table_policy(policy_path)
    bundle = write_cutover_bundle(
        database,
        expected_sha256=digest,
        policy=policy,
        output_dir=tmp_path / "bundle",
    )
    return Path(bundle.manifest_path), digest, policy


def _schema() -> TargetTableSchema:
    return TargetTableSchema(
        table_name="cloud_project_master",
        columns=(
            "org_id",
            "project_id",
            "project_name",
            "revision",
            "is_deleted",
            "deleted_at",
        ),
        primary_key=("org_id", "project_id"),
        required_insert_columns=("org_id", "project_id", "project_name"),
    )


def test_apply_plan_rewrites_only_the_explicit_source_org(tmp_path: Path) -> None:
    manifest, digest, policy = _bundle(tmp_path)

    plan = build_cutover_apply_plan(
        manifest,
        expected_source_sha256=digest,
        expected_policy=policy,
        target_schemas={"cloud_project_master": _schema()},
        authoritative_org_id="org-prod",
    )

    assert plan.ready is True
    table = plan.tables[0]
    transformed = transform_cutover_row(
        table,
        {"org_id": "local", "project_id": "p1", "project_name": "Alpha"},
        authoritative_org_id="org-prod",
    )
    assert transformed == {
        "org_id": "org-prod",
        "project_id": "p1",
        "project_name": "Alpha",
        "is_deleted": 0,
        "deleted_at": None,
    }
    assert table.constant_columns == (("is_deleted", 0), ("deleted_at", None))
    with pytest.raises(ValueError, match="unexpected organization identity"):
        transform_cutover_row(
            table,
            {"org_id": "other-org", "project_id": "p1", "project_name": "Alpha"},
            authoritative_org_id="org-prod",
        )


def test_apply_plan_blocks_every_unmapped_source_column(tmp_path: Path) -> None:
    manifest, digest, policy = _bundle(tmp_path, extra_source_column=True)

    plan = build_cutover_apply_plan(
        manifest,
        expected_source_sha256=digest,
        expected_policy=policy,
        target_schemas={"cloud_project_master": _schema()},
        authoritative_org_id="org-prod",
    )

    assert plan.ready is False
    assert "source columns have no target mapping: local_only" in plan.issues[0]


@pytest.mark.parametrize(
    ("schema", "issue"),
    [
        (
            TargetTableSchema(
                "cloud_project_master",
                ("org_id", "project_id", "project_name"),
                ("org_id", "project_id"),
            ),
            "target does not support reversible tombstones",
        ),
        (
            TargetTableSchema(
                "cloud_project_master",
                (
                    "org_id",
                    "project_id",
                    "project_name",
                    "revision",
                    "is_deleted",
                    "deleted_at",
                ),
                (),
            ),
            "target table has no primary key",
        ),
    ],
)
def test_apply_plan_requires_primary_key_and_reversible_tombstones(
    tmp_path: Path,
    schema: TargetTableSchema,
    issue: str,
) -> None:
    manifest, digest, policy = _bundle(tmp_path)

    plan = build_cutover_apply_plan(
        manifest,
        expected_source_sha256=digest,
        expected_policy=policy,
        target_schemas={"cloud_project_master": schema},
        authoritative_org_id="org-prod",
    )

    assert plan.ready is False
    assert any(issue in value for value in plan.issues)


class _FakeTarget:
    def __init__(self, *, corrupt: bool = False) -> None:
        self.corrupt = corrupt
        self.actions: list[str] = []

    def begin(self, **_kwargs: object) -> None:
        self.actions.append("begin+journal")

    def apply_table(
        self,
        *,
        cutover_run_id: str,
        table: CutoverApplyTablePlan,
        rows: Iterable[dict[str, object]],
    ) -> CutoverTargetTableResult:
        assert cutover_run_id == "run-1"
        self.actions.append(f"apply:{table.target_table}")
        verified = [dict(row) for row in rows]
        if self.corrupt:
            verified[0]["project_name"] = "Wrong"
        return CutoverTargetTableResult(
            source_table=table.source_table,
            target_table=table.target_table,
            upserted_rows=len(verified),
            tombstoned_rows=1,
            active_scope_rows=len(verified),
            verified_content_hash=canonical_target_rows_hash(
                verified,
                primary_key=table.primary_key,
                columns=cutover_parity_columns(table),
            ),
        )

    def finish(self, **_kwargs: object) -> None:
        self.actions.append("finish")

    def commit(self) -> None:
        self.actions.append("commit")

    def rollback(self) -> None:
        self.actions.append("rollback")


def test_apply_plan_commits_only_after_roundtrip_parity(tmp_path: Path) -> None:
    manifest, digest, policy = _bundle(tmp_path)
    plan = build_cutover_apply_plan(
        manifest,
        expected_source_sha256=digest,
        expected_policy=policy,
        target_schemas={"cloud_project_master": _schema()},
        authoritative_org_id="org-prod",
    )
    target = _FakeTarget()

    result = apply_cutover_plan(
        plan,
        target,
        cutover_run_id="run-1",
        operator_identity="release-operator",
    )

    assert result.committed is True
    assert target.actions == [
        "begin+journal",
        "apply:cloud_project_master",
        "finish",
        "commit",
    ]


def test_apply_plan_rolls_back_when_roundtrip_parity_differs(tmp_path: Path) -> None:
    manifest, digest, policy = _bundle(tmp_path)
    plan = build_cutover_apply_plan(
        manifest,
        expected_source_sha256=digest,
        expected_policy=policy,
        target_schemas={"cloud_project_master": _schema()},
        authoritative_org_id="org-prod",
    )
    target = _FakeTarget(corrupt=True)

    with pytest.raises(RuntimeError, match="target parity failed"):
        apply_cutover_plan(
            plan,
            target,
            cutover_run_id="run-1",
            operator_identity="release-operator",
        )

    assert target.actions[-1] == "rollback"
    assert "commit" not in target.actions


def test_apply_plan_rejects_bundle_file_change_before_target_begin(tmp_path: Path) -> None:
    manifest, digest, policy = _bundle(tmp_path)
    plan = build_cutover_apply_plan(
        manifest,
        expected_source_sha256=digest,
        expected_policy=policy,
        target_schemas={"cloud_project_master": _schema()},
        authoritative_org_id="org-prod",
    )
    table_file = manifest.parent / plan.tables[0].file_name
    table_file.write_text('{"tampered":true}\n', encoding="utf-8")
    target = _FakeTarget()

    with pytest.raises(ValueError, match="bundle file changed after planning"):
        apply_cutover_plan(
            plan,
            target,
            cutover_run_id="run-1",
            operator_identity="release-operator",
        )

    assert target.actions == []


def test_cutover_active_count_preserves_source_tombstones() -> None:
    rows = [
        {"id": "active", "is_deleted": 0},
        {"id": "deleted", "is_deleted": 1},
        {"id": "legacy-active"},
    ]

    assert active_cutover_rows_count(rows) == 2
    with pytest.raises(ValueError, match="invalid is_deleted"):
        active_cutover_rows_count([{"id": "bad", "is_deleted": "yes"}])


def test_cutover_parity_hash_includes_injected_organization_identity() -> None:
    table = CutoverApplyTablePlan(
        source_table="knowledge_base_entries",
        target_table="cloud_knowledge_base_entries",
        file_name="knowledge_base_entries.jsonl",
        file_sha256="0" * 64,
        source_columns=("id", "content"),
        target_columns=("id", "content"),
        primary_key=("org_id", "id"),
        selected_rows=1,
        cloud_absent_action="tombstone",
        transform="direct",
        constant_columns=(("org_id", "org-a"),),
        status="ready",
        issues=(),
    )
    first = {"org_id": "org-a", "id": "1", "content": "same"}
    second = {"org_id": "org-b", "id": "1", "content": "same"}

    assert cutover_parity_columns(table) == ("id", "content", "org_id")
    assert canonical_target_rows_hash(
        [first], primary_key=table.primary_key, columns=cutover_parity_columns(table)
    ) != canonical_target_rows_hash(
        [second], primary_key=table.primary_key, columns=cutover_parity_columns(table)
    )


def test_cutover_parity_hash_normalizes_postgres_numeric_and_timestamp_types() -> None:
    source = {
        "id": "1",
        "amount": 12.5,
        "updated_at": "2026-07-13T08:00:00Z",
        "payload": {"count": 2},
    }
    persisted = {
        "id": "1",
        "amount": Decimal("12.5000"),
        "updated_at": datetime(2026, 7, 13, 8, 0, tzinfo=UTC),
        "payload": {"count": Decimal("2.0")},
    }

    assert canonical_target_rows_hash(
        [source], primary_key=("id",), columns=tuple(source)
    ) == canonical_target_rows_hash(
        [persisted], primary_key=("id",), columns=tuple(source)
    )

    with pytest.raises(ValueError, match="non-finite"):
        canonical_target_rows_hash(
            [{"id": "1", "amount": float("nan")}],
            primary_key=("id",),
            columns=("id", "amount"),
        )
