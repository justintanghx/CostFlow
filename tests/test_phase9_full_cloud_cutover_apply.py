from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

from costflow.services.full_cloud_cutover import load_table_policy, write_cutover_bundle
from costflow.services.full_cloud_cutover_apply import (
    CutoverApplyTablePlan,
    CutoverTargetTableResult,
    TargetTableSchema,
    canonical_target_rows_hash,
    cutover_parity_columns,
)
from scripts import phase9_full_cloud_cutover_apply as cli


def _bundle(tmp_path: Path) -> tuple[Path, Path, str]:
    source = tmp_path / "authority.db"
    connection = sqlite3.connect(source)
    try:
        connection.executescript(
            """
            create table cloud_project_master(
                org_id text not null,
                project_id text not null,
                project_name text not null,
                primary key(org_id, project_id)
            );
            insert into cloud_project_master values ('local', 'p1', 'Alpha');
            """
        )
        connection.commit()
    finally:
        connection.close()
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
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
        source,
        expected_sha256=source_hash,
        policy=policy,
        output_dir=tmp_path / "bundle",
    )
    return Path(bundle.manifest_path), policy_path, source_hash


def _schemas() -> dict[str, TargetTableSchema]:
    return {
        "cloud_project_master": TargetTableSchema(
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
    }


class _Target:
    def __init__(self) -> None:
        self.actions: list[str] = []

    def begin(self, **_kwargs: Any) -> None:
        self.actions.append("begin")

    def apply_table(
        self,
        *,
        cutover_run_id: str,
        table: CutoverApplyTablePlan,
        rows: Iterable[dict[str, Any]],
    ) -> CutoverTargetTableResult:
        assert cutover_run_id == "run-1"
        persisted = list(rows)
        self.actions.append("apply")
        return CutoverTargetTableResult(
            source_table=table.source_table,
            target_table=table.target_table,
            upserted_rows=len(persisted),
            tombstoned_rows=0,
            active_scope_rows=len(persisted),
            verified_content_hash=canonical_target_rows_hash(
                persisted,
                primary_key=table.primary_key,
                columns=cutover_parity_columns(table),
            ),
        )

    def finish(self, **_kwargs: Any) -> None:
        self.actions.append("finish")

    def commit(self) -> None:
        self.actions.append("commit")

    def rollback(self) -> None:
        self.actions.append("rollback")


def _args(
    manifest: Path,
    policy: Path,
    source_hash: str,
    report: Path,
) -> list[str]:
    return [
        "--manifest",
        str(manifest),
        "--source-sha256",
        source_hash,
        "--policy",
        str(policy),
        "--authoritative-org-id",
        "org-prod",
        "--target",
        "staging",
        "--json-out",
        str(report),
    ]


def test_cli_builds_target_bound_plan_without_mutating_target(tmp_path: Path) -> None:
    manifest, policy, source_hash = _bundle(tmp_path)
    report = tmp_path / "plan.json"

    exit_code = cli.main(
        _args(manifest, policy, source_hash, report),
        target_schemas=_schemas(),
    )

    assert exit_code == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["target"] == "staging"
    assert payload["applied"] is False
    assert payload["plan"]["ready"] is True


def test_cli_apply_writes_terminal_report_only_after_adapter_commit(tmp_path: Path) -> None:
    manifest, policy, source_hash = _bundle(tmp_path)
    report = tmp_path / "result.json"
    target = _Target()
    args = _args(manifest, policy, source_hash, report) + [
        "--apply",
        "--cutover-run-id",
        "run-1",
        "--operator-identity",
        "release-operator",
    ]

    exit_code = cli.main(
        args,
        target_adapter=target,
        target_schemas=_schemas(),
    )

    assert exit_code == 0
    assert target.actions == ["begin", "apply", "finish", "commit"]
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["applied"] is True
    assert payload["result"]["committed"] is True


def test_cli_requires_explicit_production_apply_confirmation(tmp_path: Path) -> None:
    manifest, policy, source_hash = _bundle(tmp_path)
    report = tmp_path / "result.json"
    args = _args(manifest, policy, source_hash, report)
    target_index = args.index("staging")
    args[target_index] = "prod"
    args += [
        "--apply",
        "--cutover-run-id",
        "run-1",
        "--operator-identity",
        "release-operator",
    ]

    with pytest.raises(SystemExit, match="requires --i-understand-production"):
        cli.main(args, target_adapter=_Target(), target_schemas=_schemas())
