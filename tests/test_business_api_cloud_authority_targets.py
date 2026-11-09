from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Any

import pytest

from business_api.app import create_app
from business_api.config import Settings
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_mutations import MUTATION_HANDLERS, apply_typed_mutation
from business_api.postgres_pool import AsyncPostgresPool
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.read_models import ReadModelUnavailable

ROOT = Path(__file__).resolve().parents[1]
USER = UserContext(user_id="user-1", role="editor", project_ids=["project-1"])
EXTERNAL_BUSINESS_BASELINE_TABLES = {
    "cell_state",
    "cloud_budget_import_batches",
    "cloud_budget_rows",
    "cloud_contract_ledger",
    "cloud_contract_ledger_lines",
    "cloud_contract_row_overrides",
    "cloud_cost_code_dict",
    "cloud_cost_code_overrides",
    "cloud_custom_cell_values",
    "cloud_custom_columns",
    "cloud_filter_synonyms",
    "cloud_off_process_cost",
    "cloud_project_budget_tabs",
    "cloud_project_budget_versions",
    "cloud_project_cost_overrides",
    "cloud_project_mapping",
    "cloud_project_master",
    "cloud_project_profile",
    "cloud_report_revision_versions",
    "cloud_report_snapshots",
    "cloud_report_versions",
    "cloud_vendor_mapping",
    "cloud_vendor_master",
    "split_rows",
}


class _Cursor:
    def __init__(self, fetchones: list[dict[str, Any] | None]) -> None:
        self.fetchones = list(fetchones)
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(query.split()).casefold(), tuple(params)))

    async def fetchone(self) -> dict[str, Any] | None:
        return self.fetchones.pop(0) if self.fetchones else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return []


def _body(operation: str, entity_type: str, entity_id: str, payload: dict[str, Any]):
    return MutationDryRunRequest(
        operation=operation,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=payload,
        client_mutation_id=f"{operation}-{entity_type}-{entity_id}",
    )


def test_migration_031_creates_every_missing_cloud_authority_target_with_tombstones() -> None:
    sql = (
        (ROOT / "business_api/sql/031_cloud_runtime_authority.sql")
        .read_text(encoding="utf-8")
        .casefold()
    )

    for table in (
        "business_source_metadata",
        "cloud_knowledge_base_entries",
        "cloud_reconciliation_results",
        "ai_cost_analysis",
        "cloud_source_version_records",
        "cloud_source_import_versions",
        "cloud_report_revision_versions",
        "cloud_report_snapshots",
        "cloud_report_definitions",
        "cloud_labor_recognition_rules",
        "cloud_labor_entries",
    ):
        assert f"create table if not exists public.{table}" in sql
        table_sql = sql.split(f"create table if not exists public.{table}", 1)[1].split(");", 1)[0]
        assert "revision" in table_sql
        assert "is_deleted" in table_sql
        assert "deleted_at" in table_sql

    assert "insert into public.business_source_metadata" in sql
    assert "from public.data_source_meta" in sql
    assert "create table if not exists public.business_cutover_runs" in sql
    assert "cutover_run_id text primary key" in sql
    assert "create table if not exists public.business_cutover_before_images" in sql
    assert "target_primary_key jsonb not null" in sql
    assert "before_image jsonb" in sql
    assert "applied_content_hash text not null default ''" in sql
    assert "grant select, insert, update, delete on\n      public.business_cutover" not in sql
    assert "primary key (org_id, source_key, version_id, client_id)" in sql
    assert "add column if not exists content_hash text" in sql
    assert "add column if not exists is_deleted integer not null default 0" in sql


def test_production_readiness_requires_exact_external_business_schema_baseline() -> None:
    source = (ROOT / "business_api/app.py").read_text(encoding="utf-8")
    block = source.split("from unnest(array[", 1)[1].split("])", 1)[0]
    declared = {
        line.strip().strip(",").strip("'\"")
        for line in block.splitlines()
        if line.strip().startswith("'")
    }
    assert declared == EXTERNAL_BUSINESS_BASELINE_TABLES
    assert len(declared) == 24
    assert "external_business_baseline_ready" in source


def test_migration_031_adds_cutover_scope_and_tombstones_to_bridge_targets() -> None:
    sql = (
        (ROOT / "business_api/sql/031_cloud_runtime_authority.sql")
        .read_text(encoding="utf-8")
        .casefold()
    )
    for table in (
        "source_transactions",
        "source_import_batches",
        "split_rows",
        "business_source_metadata",
    ):
        table_alters = [
            fragment
            for fragment in sql.split("alter table if exists public.")
            if fragment.startswith(table)
        ]
        combined = "\n".join(table_alters)
        assert "org_id text not null default 'local'" in combined
    for table in ("source_transactions", "source_import_batches", "split_rows"):
        table_alters = [
            fragment
            for fragment in sql.split("alter table if exists public.")
            if fragment.startswith(table)
        ]
        combined = "\n".join(table_alters)
        assert "is_deleted integer not null default 0" in combined
        assert "deleted_at" in combined


def test_every_new_cloud_authority_entity_has_upsert_delete_restore_handlers() -> None:
    for entity_type in (
        "cost_code_dict",
        "off_process_cost",
        "knowledge_base_entry",
        "reconciliation_result",
        "ai_cost_analysis",
        "source_version_record",
    ):
        assert {
            ("upsert", entity_type),
            ("delete", entity_type),
            ("restore", entity_type),
        } <= set(MUTATION_HANDLERS)


@pytest.mark.parametrize(
    ("entity_type", "entity_id", "payload", "expected_table", "fetchones"),
    [
        (
            "cost_code_dict",
            "01-100",
            {"code": "01-100", "description": "Concrete"},
            "cloud_cost_code_dict",
            [None],
        ),
        (
            "knowledge_base_entry",
            "17",
            {"id": 17, "content": "verified", "embedding": "YWJj"},
            "cloud_knowledge_base_entries",
            [None],
        ),
        (
            "reconciliation_result",
            "9",
            {"record_id": 9, "status": "matched", "payload": {"ok": True}},
            "cloud_reconciliation_results",
            [None],
        ),
        (
            "ai_cost_analysis",
            "analysis-1",
            {"id": "analysis-1", "project_id": "project-1", "status": "pending"},
            "ai_cost_analysis",
            [None, {"exists": 1}],
        ),
        (
            "source_version_record",
            "source-a:version-1",
            {"source_key": "source-a", "version_id": "version-1", "row_count": 3},
            "cloud_source_version_records",
            [None],
        ),
    ],
)
def test_cloud_authority_upserts_never_use_local_sync_or_replace(
    entity_type: str,
    entity_id: str,
    payload: dict[str, Any],
    expected_table: str,
    fetchones: list[dict[str, Any] | None],
) -> None:
    cursor = _Cursor(fetchones)

    asyncio.run(
        apply_typed_mutation(cursor, _body("upsert", entity_type, entity_id, payload), USER)
    )

    statements = " ".join(query for query, _params in cursor.calls)
    assert f"insert into {expected_table}" in statements
    assert "replace" not in statements
    assert "sync_queue" not in statements


def test_cloud_authority_read_pages_are_revision_bound_and_do_not_hide_truncation() -> None:
    calls: list[str] = []

    def runner(query: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        del params
        normalized = " ".join(query.casefold().split())
        calls.append(normalized)
        if "max(revision)" in normalized:
            return [{"revision": "7", "generated_at": "12.5"}]
        return [
            {
                "id": 1,
                "title": "A",
                "content": "one",
                "revision": 7,
                "cursor_key": "1",
            },
            {
                "id": 2,
                "title": "B",
                "content": "two",
                "revision": 7,
                "cursor_key": "2",
            },
        ]

    provider = PostgresReadModelProvider("postgresql://example", query_runner=runner)
    page = provider.knowledge_base(limit=1)

    assert page["projection_revision"] == "7"
    assert page["has_more"] is True
    assert page["next_cursor"]
    assert page["rows"] == [{"id": 1, "title": "A", "content": "one", "revision": 7}]
    assert all("offset" not in query for query in calls)
    assert provider.metrics_snapshot().query_count == 2


def test_source_import_replacement_uses_tombstones_and_distinct_import_history() -> None:
    source = (ROOT / "business_api/postgres_repository.py").read_text(encoding="utf-8").casefold()

    assert "delete from source_transactions where source_key" not in source
    assert "update source_transactions" in source
    assert "is_deleted=1,deleted_at=now()" in source
    assert "on conflict(source_key,record_key) do update set" in source
    assert "insert into cloud_source_import_versions" in source
    assert "on conflict(org_id,source_key,version_id,client_id)" in source


def test_migration_031_backfills_existing_source_snapshot_manifests() -> None:
    sql = (
        (ROOT / "business_api/sql/031_cloud_runtime_authority.sql")
        .read_text(encoding="utf-8")
        .casefold()
    )

    assert "insert into public.business_source_snapshot_manifests" in sql
    assert "from public.source_transactions" in sql
    assert "group by source_key" in sql
    assert "on conflict(source_key) do nothing" in sql


def test_source_transactions_fail_closed_when_legacy_rows_have_no_manifest() -> None:
    def runner(query: str, _params: tuple[Any, ...]) -> list[dict[str, Any]]:
        if "business_source_snapshot_manifests" in query.casefold():
            return []
        return [{"source_key": "legacy", "record_key": "row-1"}]

    provider = PostgresReadModelProvider("postgresql://example", query_runner=runner)

    with pytest.raises(ReadModelUnavailable, match="manifest is unavailable"):
        provider.source_transactions()


def test_ai_analysis_content_hash_is_server_generated_and_read_authoritatively() -> None:
    cursor = _Cursor([None, {"exists": 1}])

    asyncio.run(
        apply_typed_mutation(
            cursor,
            _body(
                "upsert",
                "ai_cost_analysis",
                "analysis-hash",
                {"id": "analysis-hash", "status": "ready", "rows_json": [{"id": 1}]},
            ),
            USER,
        )
    )

    insert = next(
        (call for call in cursor.calls if "insert into ai_cost_analysis" in call[0]), None
    )
    assert insert is not None
    assert "content_hash" in insert[0]
    assert any(isinstance(value, str) and len(value) == 64 for value in insert[1])

    read_source = (
        (ROOT / "business_api/postgres_read_models.py").read_text(encoding="utf-8").casefold()
    )
    assert '"warnings_json,created_by,created_at,updated_at,revision,content_hash,"' in read_source


def test_postgres_read_provider_uses_bounded_pool_and_reports_wait_query_metrics() -> None:
    class Cursor:
        def __iter__(self):
            return iter(self.fetchall())

        def __init__(self) -> None:
            self.query = ""

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def execute(self, query: str, _params: tuple[Any, ...]) -> None:
            self.query = " ".join(query.casefold().split())

        def fetchall(self) -> list[dict[str, Any]]:
            if "max(revision)" in self.query:
                return [{"revision": "3", "generated_at": "15"}]
            return [
                {
                    "id": 1,
                    "content": "cloud",
                    "revision": 3,
                    "cursor_key": "1",
                }
            ]

    class Connection:
        def __init__(self) -> None:
            self.active_cursor = Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def cursor(self) -> Cursor:
            self.active_cursor = Cursor()
            return self.active_cursor

    class Pool:
        def __init__(self) -> None:
            self.timeouts: list[int] = []
            self.closed = False

        def connection(self, *, timeout: int) -> Connection:
            self.timeouts.append(timeout)
            return Connection()

        def close(self) -> None:
            self.closed = True

    pool = Pool()
    provider = PostgresReadModelProvider(
        "postgresql://example",
        connection_pool=pool,
        pool_timeout_seconds=4,
    )

    assert provider.knowledge_base()["rows"][0]["content"] == "cloud"
    metrics = provider.metrics_snapshot()
    assert pool.timeouts == [4, 4]
    assert metrics.query_count == 2
    assert metrics.query_failure_count == 0
    assert metrics.pool_wait_seconds_total >= 0
    assert metrics.query_seconds_total >= 0

    provider.close()
    assert pool.closed is True


def test_source_manifest_and_rows_share_one_repeatable_read_pool_transaction() -> None:
    class Cursor:
        def __iter__(self):
            return iter(self.fetchall())

        def __init__(self, statements: list[str]) -> None:
            self._statements = statements
            self.query = ""

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def execute(self, query: str, _params: tuple = ()) -> None:
            self.query = " ".join(query.casefold().split())
            self._statements.append(self.query)

        def fetchall(self) -> list[dict[str, Any]]:
            if "business_source_snapshot_manifests" in self.query:
                return [
                    {
                        "source_key": "speed_lark",
                        "revision": 3,
                        "content_hash": "a" * 64,
                        "row_count": 1,
                        "source_batch_id": "batch-3",
                        "generated_at": "2026-07-14T00:00:00+00:00",
                    }
                ]
            if "from source_transactions" in self.query:
                return [{"source_key": "speed_lark", "record_key": "row-1"}]
            return []

    class Connection:
        def __init__(self, statements: list[str]) -> None:
            self._statements = statements

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def transaction(self):
            return self

        def cursor(self) -> Cursor:
            return Cursor(self._statements)

    class Pool:
        def __init__(self) -> None:
            self.connection_count = 0
            self.statements: list[str] = []

        def connection(self, *, timeout: int) -> Connection:
            assert timeout == 5
            self.connection_count += 1
            return Connection(self.statements)

        def close(self) -> None:
            return None

    pool = Pool()
    provider = PostgresReadModelProvider(
        "postgresql://example",
        connection_pool=pool,
    )

    page = provider.source_transactions(source_keys=("speed_lark",), limit=10)

    assert page["rows"] == [{"source_key": "speed_lark", "record_key": "row-1"}]
    assert pool.connection_count == 1
    assert pool.statements[0] == "set transaction isolation level repeatable read read only"
    assert "business_source_snapshot_manifests" in pool.statements[1]
    assert "from source_transactions" in pool.statements[2]


def test_shared_async_postgres_pool_reports_bounded_lease_wait_metrics() -> None:
    class Lease:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_args) -> None:
            return None

    class Pool:
        def __init__(self) -> None:
            self.timeouts: list[float] = []

        def connection(self, *, timeout: float) -> Lease:
            self.timeouts.append(timeout)
            return Lease()

        async def close(self) -> None:
            return None

    async def scenario() -> tuple[object, object]:
        raw_pool = Pool()
        shared = AsyncPostgresPool(
            "postgresql://example",
            pool=raw_pool,
            min_size=1,
            max_size=2,
            timeout_seconds=4,
        )
        async with shared.connection():
            async with shared.connection():
                assert shared.metrics_snapshot().in_use == 2
        metrics = shared.metrics_snapshot()
        await shared.close()
        return raw_pool, metrics

    raw_pool, metrics = asyncio.run(scenario())

    assert raw_pool.timeouts == [4, 4]
    assert metrics.acquire_count == 2
    assert metrics.acquire_failure_count == 0
    assert metrics.pool_wait_seconds_total >= 0
    assert metrics.pool_wait_seconds_max >= 0
    assert metrics.in_use == 0
    assert metrics.in_use_max == 2


def test_production_components_share_one_bounded_async_postgres_pool() -> None:
    app = create_app(
        Settings(
            runtime_environment="production",
            business_db_dsn="postgresql://costflow_business@db/costflow",
            postgres_async_pool_min_size=2,
            postgres_async_pool_max_size=6,
            postgres_async_pool_timeout_seconds=3,
        )
    )

    shared = app.state.async_postgres_pool
    assert shared is not None
    assert app.state.repository._pool is shared
    assert app.state.session_checker._pool is shared
    assert app.state.account_security._pool is shared
    assert app.state.change_event_store._pool is shared
    assert app.state.import_lifecycle_store._pool is shared
    metrics = shared.metrics_snapshot()
    assert (metrics.min_size, metrics.max_size, metrics.timeout_seconds) == (2, 6, 3)


def test_admin_metrics_endpoint_exposes_async_pool_wait_metrics_contract() -> None:
    source = (ROOT / "business_api/app.py").read_text(encoding="utf-8")

    assert '"async_pool_metrics": async_pool_metrics' in source
    for field in (
        "acquire_count",
        "acquire_failure_count",
        "pool_wait_seconds_total",
        "pool_wait_seconds_max",
        "in_use",
        "in_use_max",
        "max_size",
        "timeout_seconds",
    ):
        assert field in AsyncPostgresPool("postgresql://example").metrics_snapshot().__dict__


def test_async_database_paths_do_not_open_unbounded_direct_connections() -> None:
    paths = (
        "account_security.py",
        "app.py",
        "change_events.py",
        "diagnostics_retention_scheduler.py",
        "file_imports.py",
        "import_lifecycle.py",
        "postgres_repository.py",
        "sessions.py",
    )

    offenders = {}
    for path in paths:
        source = (ROOT / "business_api" / path).read_text(encoding="utf-8")
        tree = ast.parse(source)
        if path == "import_lifecycle.py":
            store = next(node for node in tree.body
                         if isinstance(node, ast.ClassDef) and node.name == "PostgresImportLifecycleStore")
            guard = next(node for node in store.body
                         if isinstance(node, ast.AsyncFunctionDef) and node.name == "validation_guard")
            # This session owns an advisory lock and is closed, never returned
            # to a pool. Its process-wide admission cap has behavioral tests.
            direct = [node for node in ast.walk(guard) if isinstance(node, ast.Call)
                      and ast.unparse(node.func) == "AsyncConnection.connect"]
            assert len(direct) == 1
            keywords = {kw.arg: ast.literal_eval(kw.value) for kw in direct[0].keywords
                        if kw.arg in {"autocommit", "connect_timeout"}}
            assert keywords == {"autocommit": True, "connect_timeout": 5}
            guard_source = ast.get_source_segment(source, guard)
            assert "_VALIDATION_CONNECTION_SLOTS.acquire(blocking=False)" in guard_source
            assert "_VALIDATION_CONNECTION_SLOTS.release()" in guard_source
            # Keep the no-direct-connection rule everywhere outside this one guard.
            source = source.replace(guard_source, "")
        if "AsyncConnection.connect" in source:
            offenders[path] = "AsyncConnection.connect"
    assert offenders == {}
