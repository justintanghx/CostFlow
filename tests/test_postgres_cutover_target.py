from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import pytest

from costflow.services.full_cloud_cutover_apply import CutoverApplyTablePlan
from costflow.services.postgres_cutover_target import (
    PostgresCutoverTargetAdapter,
    load_target_schemas,
    rollback_committed_cutover,
)


class _Cursor:
    def __init__(self, connection: _Connection) -> None:
        self.connection = connection
        self.rowcount = 1
        self._rows: list[dict[str, Any]] = []

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.connection.calls.append((" ".join(sql.split()), params))
        if "information_schema.columns" in sql:
            self._rows = list(self.connection.column_rows)
        elif "index_definition.indisprimary" in sql:
            self._rows = list(self.connection.primary_key_rows)
        else:
            self._rows = []

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _Connection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = 0
        self.rollbacks = 0
        self.column_rows = [
            {
                "column_name": "org_id",
                "is_nullable": "NO",
                "column_default": None,
                "is_identity": "NO",
                "is_generated": "NEVER",
            },
            {
                "column_name": "project_id",
                "is_nullable": "NO",
                "column_default": None,
                "is_identity": "NO",
                "is_generated": "NEVER",
            },
            {
                "column_name": "revision",
                "is_nullable": "NO",
                "column_default": "1",
                "is_identity": "NO",
                "is_generated": "NEVER",
            },
        ]
        self.primary_key_rows = [{"column_name": "org_id"}, {"column_name": "project_id"}]

    def cursor(self) -> _Cursor:
        return _Cursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


def _table(*, with_org: bool = True) -> CutoverApplyTablePlan:
    columns = ("org_id", "project_id", "project_name") if with_org else ("project_id",)
    primary_key = ("org_id", "project_id") if with_org else ("project_id",)
    return CutoverApplyTablePlan(
        source_table="cloud_project_master",
        target_table="cloud_project_master",
        file_name="cloud_project_master.jsonl",
        file_sha256="0" * 64,
        source_columns=columns,
        target_columns=columns,
        primary_key=primary_key,
        selected_rows=1,
        cloud_absent_action="tombstone",
        transform="direct",
        constant_columns=(),
        status="ready",
        issues=(),
    )


def test_load_target_schemas_keeps_ordered_pk_and_only_required_insert_columns() -> None:
    connection = _Connection()

    schemas = load_target_schemas(connection, ["cloud_project_master"])

    schema = schemas["cloud_project_master"]
    assert schema.columns == ("org_id", "project_id", "revision")
    assert schema.primary_key == ("org_id", "project_id")
    assert schema.required_insert_columns == ("org_id", "project_id")
    with pytest.raises(ValueError, match="unsafe PostgreSQL identifier"):
        load_target_schemas(connection, ["cloud_project_master; drop table users"])


def test_begin_finish_commit_records_one_operator_only_cutover_run() -> None:
    connection = _Connection()
    adapter = PostgresCutoverTargetAdapter(connection, authoritative_org_id="org-prod")

    adapter.begin(
        cutover_run_id="run-1",
        manifest_sha256="A" * 64,
        source_sha256="B" * 64,
        operator_identity="release-operator",
    )
    adapter.finish(cutover_run_id="run-1")
    adapter.commit()

    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.calls[0] == ("set local extra_float_digits = 3", ())
    assert "pg_advisory_xact_lock" in connection.calls[1][0]
    assert "insert into public.business_cutover_runs" in connection.calls[2][0]
    assert connection.calls[2][1][0:4] == (
        "run-1",
        "a" * 64,
        "b" * 64,
        "release-operator",
    )
    assert "status = 'committed'" in connection.calls[3][0]


class _HarnessAdapter(PostgresCutoverTargetAdapter):
    def __init__(self) -> None:
        super().__init__(object(), authoritative_org_id="org-prod")
        self._active_run_id = "run-1"
        self.actions: list[str] = []
        self.persisted = [
            {"org_id": "org-prod", "project_id": "p1", "project_name": "Alpha"}
        ]

    def _create_temporary_table(self, temporary_table: str, target_table: str) -> None:
        self.actions.append(f"create:{temporary_table}:{target_table}")

    def _copy_rows(
        self,
        temporary_table: str,
        *,
        columns: tuple[str, ...],
        rows: Iterable[dict[str, Any]],
    ) -> int:
        assert temporary_table == "cf_cutover_stage_1"
        assert columns == ("org_id", "project_id", "project_name")
        assert list(rows) == self.persisted
        self.actions.append("copy")
        return 1

    def _assert_unique_primary_keys(self, *_args: Any, **_kwargs: Any) -> None:
        self.actions.append("unique")

    def _journal_staged_rows(self, **_kwargs: Any) -> None:
        self.actions.append("journal")

    def _upsert_staged_rows(self, **_kwargs: Any) -> None:
        assert _kwargs["bump_revision"] is True
        self.actions.append("upsert")

    def _tombstone_absent_rows(self, **_kwargs: Any) -> int:
        self.actions.append("tombstone")
        return 2

    def _record_applied_hashes(self, **_kwargs: Any) -> None:
        self.actions.append("applied-hash")

    def _iter_persisted_rows(self, **_kwargs: Any) -> Iterable[dict[str, Any]]:
        self.actions.append("verify")
        return iter(self.persisted)

    def _active_scope_rows(self, **_kwargs: Any) -> int:
        self.actions.append("active")
        return 1


def test_apply_table_stages_journals_upserts_tombstones_then_verifies() -> None:
    adapter = _HarnessAdapter()

    result = adapter.apply_table(
        cutover_run_id="run-1",
        table=_table(),
        rows=iter(adapter.persisted),
    )

    assert result.upserted_rows == 1
    assert result.tombstoned_rows == 2
    assert result.active_scope_rows == 1
    assert adapter.actions == [
        "create:cf_cutover_stage_1:cloud_project_master",
        "copy",
        "unique",
        "journal",
        "upsert",
        "tombstone",
        "applied-hash",
        "verify",
        "active",
    ]


def test_apply_table_refuses_unscoped_tombstones_before_target_write() -> None:
    adapter = _HarnessAdapter()

    with pytest.raises(ValueError, match="requires organization scope"):
        adapter.apply_table(
            cutover_run_id="run-1",
            table=_table(with_org=False),
            rows=[{"project_id": "p1"}],
        )

    assert adapter.actions == []


def test_upsert_restores_missing_local_tombstone_fields_and_advances_revision() -> None:
    connection = _Connection()
    adapter = PostgresCutoverTargetAdapter(connection, authoritative_org_id="org-prod")

    adapter._upsert_staged_rows(
        target_table="business_source_metadata",
        temporary_table="cf_cutover_stage_1",
        columns=("org_id", "source_key", "is_deleted", "deleted_at"),
        primary_key=("org_id", "source_key"),
        bump_revision=True,
    )

    sql = connection.calls[-1][0]
    assert '"is_deleted" = excluded."is_deleted"' in sql
    assert '"deleted_at" = excluded."deleted_at"' in sql
    assert '"revision" = target."revision" + 1' in sql


class _RollbackCursor:
    def __init__(self, connection: _RollbackConnection) -> None:
        self.connection = connection
        self.rowcount = 1
        self._rows: list[dict[str, Any]] = []

    def __enter__(self) -> _RollbackCursor:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        compact = " ".join(sql.split())
        self.connection.calls.append((compact, params))
        if "select status" in compact:
            self._rows = [{"status": "committed"}]
        elif "select journal_sequence" in compact:
            self._rows = [dict(self.connection.journal)]
        elif "select encode(sha256(convert_to(to_jsonb(target)::text" in compact:
            value = self.connection.hashes.pop(0)
            self._rows = [] if value is None else [{"content_hash": value}]
        else:
            self._rows = []

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _RollbackConnection:
    def __init__(self, *, changed: bool = False) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = 0
        self.rollbacks = 0
        self.journal = {
            "journal_sequence": 7,
            "target_table": "cloud_project_master",
            "target_primary_key": {"org_id": "org-prod", "project_id": "p1"},
            "action": "update",
            "before_image": {
                "org_id": "org-prod",
                "project_id": "p1",
                "project_name": "Before",
            },
            "before_content_hash": "before-hash",
            "applied_content_hash": "applied-hash",
        }
        self.hashes = ["changed" if changed else "applied-hash", "before-hash"]

    def cursor(self) -> _RollbackCursor:
        return _RollbackCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


def test_committed_cutover_rollback_verifies_applied_then_before_hash() -> None:
    connection = _RollbackConnection()

    restored = rollback_committed_cutover(
        connection,
        cutover_run_id="run-1",
        operator_identity="release-operator",
    )

    assert restored == 1
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert any("insert into public.\"cloud_project_master\"" in sql for sql, _ in connection.calls)
    assert any("status = 'rolled_back'" in sql for sql, _ in connection.calls)


def test_committed_cutover_rollback_refuses_post_cutover_changes() -> None:
    connection = _RollbackConnection(changed=True)

    with pytest.raises(RuntimeError, match="changed after commit"):
        rollback_committed_cutover(
            connection,
            cutover_run_id="run-1",
            operator_identity="release-operator",
        )

    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert not any("status = 'rolled_back'" in sql for sql, _ in connection.calls)
