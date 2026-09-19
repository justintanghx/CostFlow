"""Real worker/main-grid ownership and last-known-to-fresh installation."""

import threading

import pytest
from PyQt6.QtCore import QThread

from costflow.services.cloud_runtime import CloudScope, canonical_preferences_hash
from costflow.views.grid_columns import ViewMode
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_cloud_view_authority import _wait_until
from tests.test_project_facts_runtime import _runtime

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.gate_b


@pytest.mark.parametrize("outcome", ["ready", "context", "cancel", "failure"])
def test_flow_grid_preparation_keeps_ui_responsive_and_rejects_stale_results(
    loaded_window, qapp, monkeypatch, outcome,
):
    from PyQt6.QtCore import QTimer

    from costflow.app.controllers import cloud_authority
    from tests.test_cloud_view_authority import _envelope, _Runtime, _Scope

    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org",
        project_id="project", authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    monkeypatch.setattr(window._v2_undo_stack, "request_refresh", lambda: None)
    entered, release = threading.Event(), threading.Event()
    threads, contexts, installs, build_threads = [], [], [], []
    original = cloud_authority._prepare_cloud_grid
    original_build = cloud_authority.CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata
    original_apply = window._v2_dyn_grid.apply_authoritative_rows

    def prepare(context, snapshot, **kwargs):
        threads.append(QThread.currentThread())
        contexts.append(context)
        entered.set()
        assert release.wait(5)
        if outcome == "failure":
            raise ValueError("FLOW preparation rejected")
        return original(context, snapshot, **kwargs)

    def apply(**kwargs):
        if kwargs.get("rows"):
            installs.append(kwargs)
        return original_apply(**kwargs)

    def build(*args, **kwargs):
        build_threads.append(QThread.currentThread())
        return original_build(*args, **kwargs)

    monkeypatch.setattr(cloud_authority, "_prepare_cloud_grid", prepare)
    monkeypatch.setattr(cloud_authority.CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", build)
    monkeypatch.setattr(window._v2_dyn_grid, "apply_authoritative_rows", apply)
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, entered.is_set)
        heartbeat = []
        QTimer.singleShot(0, lambda: heartbeat.append(True))
        assert _wait_until(qapp, lambda: bool(heartbeat))
        assert not installs
        worker = window._v2_cloud_snapshot_worker
        if outcome == "context":
            hidden = window._v2_hidden_keys_for_mode(ViewMode.FLOW) | {"remark"}
            monkeypatch.setattr(window, "_v2_hidden_keys_for_mode", lambda _mode: hidden)
        elif outcome == "cancel":
            worker.cancel()
        release.set()
        if outcome == "cancel":
            assert worker.wait(5000)
            qapp.processEvents()
            assert not installs
        else:
            assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
            if outcome == "failure":
                assert not installs
                assert window._v2_cloud_publication_error
                assert window.lbl_table_hint.text()
            else:
                assert len(installs) == 1
                assert any(row.raw_cells.get("marker") == "cloud"
                           for row in window._v2_dyn_grid.grid_model().rows())
                assert not window._v2_dyn_grid.grid_model()._business_read_only
                if outcome == "context":
                    assert len(contexts) == 2
                    assert "remark" in installs[0]["hidden_keys"]
                else:
                    assert len(contexts) == 1
        assert all(thread is not qapp.thread() for thread in threads)
        assert all(thread is not qapp.thread() for thread in build_threads)
    finally:
        release.set()
        for worker in list(window.__dict__.get("_v2_cloud_workers", [])):
            worker.cancel()
            worker.wait(5000)


def test_current_grid_is_usable_while_sibling_views_prepare_then_switch_without_rebuild(
    tmp_path, loaded_window, qapp, monkeypatch,
):
    from costflow.services import project_fact_snapshot

    runtime, adapter, _, scope = _runtime(tmp_path)
    entered, release = threading.Event(), threading.Event()
    original = project_fact_snapshot.materialize_project_view
    builds = []

    def build(payload, view, **kwargs):
        builds.append((view, QThread.currentThread()))
        if view == "fee_category":
            entered.set()
            assert release.wait(5)
        return original(payload, view, **kwargs)

    monkeypatch.setattr(project_fact_snapshot, "materialize_project_view", build)
    window = loaded_window
    # This facts-only adapter does not implement the independent edit-history API.
    monkeypatch.setattr(window._v2_undo_stack, "request_refresh", lambda: None)
    window._v2_configure_cloud_runtime(runtime, account_id=scope.account_id, org_id=scope.org_id,
        project_id=scope.project_id, authorized_project_ids=(scope.project_id,), scope_factory=CloudScope)
    window._v2_view_mode = ViewMode.COST_CODE
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: entered.is_set() and window._v2_cloud_loading_scope is None)
        assert window._v2_dyn_grid.grid_model().rows()
        assert not window._v2_dyn_grid.grid_model()._business_read_only
        release.set()
        assert _wait_until(qapp, lambda: window.__dict__.get("_v2_project_preload_state", {}).get("state") == "ready")
        from costflow.services.i18n import t
        assert t("status.cloud.project_preparation.ready") in window.lbl_table_hint.text()
        assert len(builds) == 5
        assert all(thread is not qapp.thread() for _, thread in builds)
        source = window._v2_cloud_snapshot.source_manifest
        window._v2_view_mode = ViewMode.SUPPLIER
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        assert window._v2_cloud_snapshot.source_manifest == source
        assert len(builds) == 5
        assert adapter.manifest_calls == adapter.snapshot_calls == 1
        # A queued callback from the previous view must not replace current state or user feedback.
        window.lbl_table_hint.setText("selection total: 100")
        window._v2_on_project_preparation(-1, scope, source, {"state": "failed"})
        assert window.lbl_table_hint.text() == "selection total: 100"
    finally:
        release.set()
        for worker in list(window.__dict__.get("_v2_cloud_workers", [])):
            worker.cancel()
            worker.wait(5000)


@pytest.mark.parametrize("change", ["same", "preferences", "source", "context"])
def test_facts_prepare_off_thread_and_fresh_generation_respects_installed_grid(
    tmp_path, loaded_window, qapp, monkeypatch, change,
):
    from costflow.app.controllers import cloud_authority

    runtime, adapter, _, scope = _runtime(tmp_path)
    runtime.load_authoritative_snapshot(scope)
    runtime.invalidate_snapshot(scope)
    entered, release = threading.Event(), threading.Event()
    original_manifest = adapter.fetch_snapshot_manifest

    def online(selected):
        entered.set()
        assert release.wait(5)
        return original_manifest(selected)

    monkeypatch.setattr(adapter, "fetch_snapshot_manifest", online)
    prepare_threads = []
    original_prepare = cloud_authority._prepare_cloud_grid

    def prepare(*args, **kwargs):
        prepare_threads.append(QThread.currentThread())
        return original_prepare(*args, **kwargs)

    monkeypatch.setattr(cloud_authority, "_prepare_cloud_grid", prepare)
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id=scope.account_id, org_id=scope.org_id,
        project_id=scope.project_id, authorized_project_ids=(scope.project_id,), scope_factory=CloudScope)
    window._v2_view_mode = ViewMode.COST_CODE
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    grid = window._v2_dyn_grid
    installs = []
    original_apply = grid.apply_authoritative_rows

    def apply(**kwargs):
        if kwargs.get("rows"):
            installs.append(kwargs)
        return original_apply(**kwargs)

    monkeypatch.setattr(grid, "apply_authoritative_rows", apply)
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: entered.is_set() and window._v2_cloud_showing_last_known)
        assert len(installs) == 1
        assert grid.grid_model()._business_read_only
        before = tuple(grid.grid_model().rows())
        metadata = window._v2_cloud_row_metadata
        assert before and any(row.record_key for row in before)
        assert not window._v2_dispatch_authoritative_mutation(object())
        if change == "preferences":
            pref = {"view_key": "cost_code", "revision": 2, "preferences": {"hidden_keys": ["remark"]}}
            pref["content_hash"] = canonical_preferences_hash(pref)
            adapter.preferences = {"cost_code": pref}
            adapter.sequence += 1
        elif change == "source":
            adapter.bundle["source_records"][0]["flow_details"] = "new authoritative detail"
            adapter.bundle["revision"] = str(int(adapter.bundle["revision"]) + 1)
            adapter.sequence += 1
        elif change == "context":
            hidden = window._v2_hidden_keys_for_mode(ViewMode.COST_CODE) | {"remark"}
            monkeypatch.setattr(window, "_v2_hidden_keys_for_mode", lambda _mode: hidden)
        release.set()
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        assert not window._v2_cloud_showing_last_known
        assert not grid.grid_model()._business_read_only
        if change == "same":
            assert len(installs) == 1, "freshness alone must not reset selection/filter/scroll"
            assert all(left is right for left, right in zip(before, grid.grid_model().rows(), strict=True))
            assert window._v2_cloud_row_metadata is metadata
            assert len(prepare_threads) == 1
        else:
            assert len(installs) == 2, "new authority/preferences/context must not reuse an old installation"
            assert len(prepare_threads) == 2
            if change == "context":
                assert "remark" in installs[-1]["hidden_keys"]
            elif change == "preferences":
                assert window._v2_cloud_snapshot.preferences_revision == "2"
            else:
                assert any(row.raw_cells.get("flow_details") == "new authoritative detail"
                           for row in grid.grid_model().rows())
        assert all(thread is not qapp.thread() for thread in prepare_threads)
        assert window._v2_cloud_authority_state.current(window._v2_cloud_snapshot.scope) is not None
    finally:
        release.set()
        worker = window.__dict__.get("_v2_cloud_snapshot_worker")
        if worker is not None:
            worker.cancel()
            worker.wait(5000)


def test_committed_root_uses_worker_and_reconciles_current_grid_without_download(
    tmp_path, loaded_window, qapp, monkeypatch,
):
    from dataclasses import replace
    from types import SimpleNamespace

    from PyQt6.QtTest import QSignalSpy

    from costflow.services.cloud_runtime import _scope_key
    from costflow.services.flow_row_store import thaw_flow_value
    from costflow.services.project_bucket_hash import project_bucket_index
    from costflow.services.project_fact_store import ProjectFactStore

    runtime, adapter, _, scope = _runtime(tmp_path, canonical_financial_values=True)
    adapter.bundle["bucket_manifest"] = project_bucket_index(adapter.bundle).manifest()
    window = loaded_window
    monkeypatch.setattr(window._v2_undo_stack, "request_refresh", lambda: None)
    window._v2_configure_cloud_runtime(runtime, account_id=scope.account_id, org_id=scope.org_id,
        project_id=scope.project_id, authorized_project_ids=(scope.project_id,), scope_factory=CloudScope)
    window._v2_view_mode = ViewMode.COST_CODE
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None
                           and window.__dict__.get("_v2_project_preload_state", {}).get("state") == "ready")
        facts_scope = runtime._project_facts_scope(scope)
        base = runtime._memory_snapshots[_scope_key(facts_scope)]
        target = thaw_flow_value(base.payload)
        target["leaves"][0]["remark"] = "Committed display note"
        target["bucket_manifest"] = project_bucket_index(target).manifest()
        store = ProjectFactStore(target)
        # Supply an already committed generation to isolate the real worker/UI
        # handoff. PostgreSQL ACK/SSE acceptance is tested separately.
        committed = replace(base, payload=store, manifest=replace(base.manifest,
            content_hash_schema="project_bucket_root.v2", content_hash=store.bucket_index.root,
            event_sequence=base.manifest.event_sequence + 1))
        runtime._memory_snapshots[_scope_key(facts_scope)] = committed
        model = window._v2_dyn_grid.grid_model()
        resets = QSignalSpy(model.modelReset)
        before_downloads = adapter.snapshot_calls
        before_manifests = adapter.manifest_calls
        request = SimpleNamespace(financial_candidates=(SimpleNamespace(
            project_id=scope.project_id, org_id=scope.org_id, project_store=store),))
        window._v2_cloud_active_mutation = {"generation": 777, "context": {}}
        window._v2_on_authoritative_mutation_completed(777, request)
        assert window._v2_cloud_active_mutation is None
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None
                           and window._v2_cloud_snapshot.source_manifest.content_hash == store.bucket_index.root)
        assert len(resets) == 0
        assert adapter.snapshot_calls == before_downloads
        assert adapter.manifest_calls == before_manifests
        assert any(row.cells.get("remark") == "Committed display note" for row in model.rows())
    finally:
        for worker in list(window.__dict__.get("_v2_cloud_workers", [])):
            worker.cancel()
            worker.wait(5000)


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_grid_edit_commits_postgres_and_installs_root_without_reload(
    postgres_dsn, tmp_path, loaded_window, qapp, monkeypatch, record_testsuite_property,
):
    import hashlib
    import json
    import math
    import os
    import re
    import sys
    import time
    import uuid
    from contextvars import ContextVar
    from decimal import Decimal

    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QSignalSpy

    from business_api import project_analysis_outputs
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext
    from business_api.postgres_repository import PostgresBusinessRepository
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        MutationCommand,
        VerifiedSnapshotStore,
    )
    from scripts.phase9_projection_performance_collect import measure_database_roundtrip
    from tests.test_business_api_postgres_roundtrip import _run_async
    from tests.test_cloud_runtime import _Protector
    from tests.test_deferred_project_publication_postgres import (
        DEFERRED_PUBLICATION_MODE,
        _admit,
        _initial_financial,
        _read_clients,
    )
    from tests.test_project_facts_runtime import _FactsAdapter

    reader_context = ContextVar("grid_measurement_reader", default="direct")
    original_reader = project_analysis_outputs._build_with_transaction_reader

    async def traced_reader(cursor, build, **kwargs):
        # Preserve the reader identity across the worker-thread/async SQL bridge.
        # Only code locations are recorded, never closure values or SQL parameters.
        code = build.__code__
        token = reader_context.set(f"{build.__module__}:{code.co_firstlineno}:{code.co_name}")
        try:
            return await original_reader(cursor, build, **kwargs)
        finally:
            reader_context.reset(token)

    trace_sql = os.environ.get("COSTFLOW_MEASURE_SCALAR_SQL_TRACE", "1") == "1"
    if trace_sql:
        monkeypatch.setattr(project_analysis_outputs, "_build_with_transaction_reader", traced_reader)
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")

    async def prepare():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                        before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
            _admit(postgres_dsn)
            assert (await repository.run_queued_compute_jobs(max_jobs=1)).completed == 1
            return _read_clients(postgres_dsn)[0]
        finally:
            await repository._pool.close()

    facts = _run_async(prepare())
    adapter = _FactsAdapter(facts)
    adapter.user_id = "reader"
    committed = []
    measurements = []

    def submit(command, *, expected_user_id):
        assert expected_user_id == "reader"
        async def commit():
            repository = PostgresBusinessRepository(postgres_dsn)
            try:
                body = MutationDryRunRequest(operation=command.operation, entity_type=command.entity_type,
                    entity_id=command.entity_id, client_mutation_id=command.client_mutation_id,
                    expected_revision=command.expected_revision,
                    payload={**command.payload, "project_id": "project-1", "field_key": command.field_key})
                phase_ms = {}
                sql_callers = {}
                sql_shapes = {}
                sql_readers = {}
                original_transaction = repository._commit_mutation_in_transaction
                class TimedCursor:
                    def __init__(self, cursor):
                        self.cursor = cursor
                    def __getattr__(self, key):
                        return getattr(self.cursor, key)
                    async def execute(self, *args, **kwargs):
                        phase_ms["transaction_sql_statement_count"] = phase_ms.get("transaction_sql_statement_count", 0) + 1
                        if not trace_sql:
                            return await self.cursor.execute(*args, **kwargs)
                        began = time.perf_counter()
                        frame = sys._getframe(1)
                        caller = frame.f_code.co_name
                        del frame
                        entry = sql_callers.setdefault(caller, {"count": 0, "execute_ms": 0.0})
                        entry["count"] += 1
                        reader = sql_readers.setdefault(reader_context.get(), {"count": 0, "execute_ms": 0.0})
                        reader["count"] += 1
                        # Record statement identity and schema relations, never parameters
                        # or business text. The bridge's generic `query` caller otherwise
                        # hides which synchronous publication reader spends the time.
                        sql = str(args[0])
                        shape = hashlib.sha256(sql.encode("utf-8")).hexdigest()[:16]
                        statement = sql_shapes.setdefault(shape, {
                            "caller": caller,
                            "relations": sorted(set(re.findall(
                                r"\b(?:from|join)\s+([a-z_][a-z_0-9]*)", sql, re.IGNORECASE))),
                            "count": 0, "execute_ms": 0.0,
                        })
                        statement["count"] += 1
                        try:
                            return await self.cursor.execute(*args, **kwargs)
                        finally:
                            elapsed = (time.perf_counter() - began) * 1000
                            entry["execute_ms"] += elapsed
                            reader["execute_ms"] += elapsed
                            statement["execute_ms"] += elapsed
                            phase_ms["transaction_sql_execute_ms"] = phase_ms.get("transaction_sql_execute_ms", 0) + elapsed
                async def timed_transaction(cursor, *args, **kwargs):
                    began = time.perf_counter()
                    try:
                        return await original_transaction(TimedCursor(cursor), *args, **kwargs)
                    finally:
                        phase_ms["business_transaction_body_ms"] = (time.perf_counter() - began) * 1000
                repository._commit_mutation_in_transaction = timed_transaction
                pool_started = time.perf_counter()
                async with repository._pool.connection() as probe_connection:
                    phase_ms["pool_start_ms"] = (time.perf_counter() - pool_started) * 1000
                    async with probe_connection.cursor() as probe_cursor:
                        database_roundtrip = await measure_database_roundtrip(probe_cursor)
                operation_id = uuid.uuid4().hex
                started = time.perf_counter()
                result = await repository.commit_mutation(body, user=UserContext(user_id="reader", role="super_admin"),
                    impact=ImpactGraph().resolve(body.operation, body.entity_type), operation_id=operation_id,
                    diagnostics_id="grid-postgres-edit")
                finished = time.perf_counter()
                response = result.model_dump(mode="json")
                parsed = HttpxCloudRuntimeAdapter._mutation_result(response)
                measurements.append({"operation_id": operation_id, "field": command.field_key,
                    "repository_commit_warm_pool_ms": (finished - started) * 1000, **phase_ms,
                    "sql_tracing": trace_sql,
                    "sql_callers": sql_callers,
                    "sql_shapes": sql_shapes,
                    "sql_readers": sql_readers,
                    "database_roundtrip_probe": database_roundtrip,
                    "ack_parse_ms": (time.perf_counter() - finished) * 1000,
                    "request_json_bytes": len(body.model_dump_json().encode("utf-8")),
                    "response_json_bytes": len(json.dumps(response, ensure_ascii=False).encode("utf-8"))})
                committed.append(result)
                return parsed
            finally:
                await repository._pool.close()
        return _run_async(commit())

    monkeypatch.setattr(adapter, "submit_mutation", submit, raising=False)
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "grid-postgres.sqlite", protector=_Protector()),
        authorized_project_ids=("project-1",))
    window = loaded_window
    monkeypatch.setattr(window._v2_undo_stack, "request_refresh", lambda: None)
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
    window._v2_configure_cloud_runtime(runtime, account_id="reader", org_id="local", project_id="project-1",
        authorized_project_ids=("project-1",), scope_factory=CloudScope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.COST_CODE
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None
            and window.__dict__.get("_v2_project_preload_state", {}).get("state") == "ready")
        model = window._v2_dyn_grid.grid_model()
        resets = QSignalSpy(model.modelReset)
        downloads = adapter.snapshot_calls
        edit_cases = [("remark", "Real grid committed note"),
                      ("recognized_cost_code", "01-00-0000"),
                      ("recognized_vendor_name", "Recipient B"),
                      ("split_amount", "35.75")]
        measure_distribution = os.environ.get("COSTFLOW_MEASURE_SCALAR_P95") == "1"
        if measure_distribution:
            # Repeat real edits through the same Grid/runtime. Each value changes;
            # no warm-up samples are discarded from the per-field distribution.
            edit_cases += [case for index in range(20) for case in (
                ("remark", f"Measured committed note {index}"),
                ("split_amount", str(Decimal("36.25") + index / Decimal(100))))]
        for field, value in edit_cases:
            row = next(index for index, current in enumerate(model.rows()) if current.row_id.endswith(":published-1-0"))
            old_row_id = model.rows()[row].row_id
            column = next(index for index, current in enumerate(model.columns()) if current.key == field)
            count = len(committed)
            edit_started = time.perf_counter()
            assert model.setData(model.index(row, column), value, Qt.ItemDataRole.EditRole)
            feedback_done = time.perf_counter()
            assert _wait_until(qapp, lambda count=count: len(committed) > count and window._v2_cloud_active_mutation is None
                and window._v2_cloud_loading_scope is None, timeout=10.0)
            displayed = time.perf_counter()
            measurements[-1].update(grid_edit_feedback_ms=(feedback_done - edit_started) * 1000,
                grid_edit_to_authoritative_display_ms=(displayed - edit_started) * 1000)
            readers = measurements[-1]["sql_readers"]
            if trace_sql:
                assert sum(entry["count"] for entry in readers.values()) == measurements[-1]["transaction_sql_statement_count"]
                assert any(key.startswith("business_api.financial_edit:") and key.endswith(":read") for key in readers)
            record_testsuite_property("grid_postgres_operation", json.dumps(measurements[-1], sort_keys=True))
            result = committed[-1]
            root = result.authoritative["committed_delta"]["projects"]["project-1"]["content_delta"]["target_root"]
            assert window._v2_cloud_snapshot.source_manifest.content_hash == root
            current = next(current for current in model.rows() if current.row_id.endswith(":published-1-0"))
            if field == "recognized_cost_code":
                assert current.cells[field] == "01-00-0000 General"
                assert current.row_id != old_row_id
                assert current.cell_backgrounds.get(field)
            elif field == "split_amount":
                assert Decimal(str(current.cells[field]).replace(",", "")) == Decimal(value)
                assert result.authoritative["financial_commit"]["changed_project_ids"] == ["project-1"]
            else:
                assert current.cells[field] == value
            assert adapter.snapshot_calls == downloads
            assert len(resets) == 0
        if measure_distribution:
            metrics = ("business_transaction_body_ms", "repository_commit_warm_pool_ms",
                       "grid_edit_to_authoritative_display_ms", "transaction_sql_statement_count")
            distributions = {}
            for field in ("remark", "split_amount"):
                samples = [sample for sample in measurements if sample["field"] == field]
                assert len(samples) == 21
                distributions[field] = {"samples": len(samples)}
                for metric in metrics:
                    values = sorted(sample[metric] for sample in samples)
                    distributions[field][metric] = {"p50": values[math.ceil(len(values) * .5) - 1],
                        "p95": values[math.ceil(len(values) * .95) - 1], "max": values[-1]}
            record_testsuite_property("grid_postgres_distribution", json.dumps({
                "percentile_method": "nearest_rank", "warmup_excluded": False,
                "boundary": "local Grid/repository/PG; no HTTP or target-scale qualification",
                "sql_tracing": trace_sql,
                "fields": distributions}, sort_keys=True))
    finally:
        for worker in list(window.__dict__.get("_v2_cloud_workers", [])):
            worker.cancel()
            worker.wait(5000)
