"""Opt-in V2 baseline through shipping HTTP, queue, DPAPI and main-window paths.

This measures shipping paths and retains every correctness assertion. An opt-in
GUI control uses exact named methods from a recorded Git revision; both arms
otherwise run the same candidate and configuration.
The database fixture refuses production targets and owns an isolated schema.
"""

import asyncio
import contextvars
import functools
import importlib
import inspect
import json
import multiprocessing
import os
import selectors
import socket
import threading
import time
import traceback
import uuid
from datetime import UTC
from pathlib import Path

import pytest

from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn
pytestmark = [
    pytest.mark.performance_experiment,
    pytest.mark.skipif(os.environ.get("COSTFLOW_RUN_V2_BASELINE") != "1",
                       reason="explicit non-production performance run only"),
]
_LOG_LOCK = threading.Lock()


def _emit(log_path, event, **values):
    with _LOG_LOCK, open(log_path, "a", encoding="utf-8") as stream:
        stream.write(json.dumps({"event": event, "pid": os.getpid(), "at": time.perf_counter(),
                                 **values}, ensure_ascii=False, default=str) + "\n")


def _qt_wait_until(qapp, predicate, timeout=3.0):
    """Run the application event loop, including normal DeferredDelete delivery."""
    from PyQt6.QtCore import QTimer

    result, errors = [], []
    deadline = time.monotonic() + timeout
    timer = QTimer()
    timer.setInterval(5)
    def check():
        try:
            ready = bool(predicate())
            if ready or time.monotonic() >= deadline:
                result.append(ready)
                qapp.exit(0)  # quit() also closes top-level windows and their sessions.
        except BaseException as exc:
            errors.append(exc)
            qapp.exit(0)
    previous = qapp.quitOnLastWindowClosed()
    qapp.setQuitOnLastWindowClosed(False)
    timer.timeout.connect(check)
    timer.start()
    try:
        qapp.exec()
    finally:
        timer.stop()
        timer.timeout.disconnect(check)
        qapp.setQuitOnLastWindowClosed(previous)
    if errors:
        raise errors[0]
    return bool(result and result[-1])


def _instrument(path, definitions, *, enabled=lambda: True):
    parent = contextvars.ContextVar("baseline_span", default=None)
    for owner, name in definitions:
        original = getattr(owner, name)
        label = (getattr(owner, "__name__", type(owner).__name__) + "." + name)

        def state(label=label):
            identity = uuid.uuid4().hex
            previous = parent.get()
            token = parent.set(identity)
            return identity, previous, token, time.perf_counter(), time.process_time()

        def finish(saved, error, label=label):
            identity, previous, token, started, cpu = saved
            parent.reset(token)
            _emit(path, "span", name=label, span=identity, parent=previous, start=started,
                  wall_ms=(time.perf_counter() - started) * 1000,
                  process_cpu_ms=(time.process_time() - cpu) * 1000, error=error)

        if inspect.iscoroutinefunction(original):
            @functools.wraps(original)
            async def measured(*args, _original=original, _state=state, _finish=finish, **kwargs):
                if not enabled():
                    return await _original(*args, **kwargs)
                saved, error = _state(), None
                try:
                    return await _original(*args, **kwargs)
                except BaseException as exc:
                    error = type(exc).__name__
                    raise
                finally:
                    _finish(saved, error)
        else:
            @functools.wraps(original)
            def measured(*args, _original=original, _state=state, _finish=finish, **kwargs):
                if not enabled():
                    return _original(*args, **kwargs)
                saved, error = _state(), None
                try:
                    return _original(*args, **kwargs)
                except BaseException as exc:
                    error = type(exc).__name__
                    raise
                finally:
                    _finish(saved, error)
        setattr(owner, name, measured)
    return parent


def _source_row(index, projects):
    project = index % min(20, projects) if index < 200 else index % projects
    return {"record_key": f"baseline:{index:05d}", "request_no": f"20260920{index:06d}",
            "amount": "100.25", "flow_split_amount": "100.25", "payee": "Acme",
            "payer": "Baseline payer", "status": "Approved", "flow_type": "Speed Lark",
            "desc_project": f"Baseline Project {project:03d}",
            "sw_project_addr": f"Baseline Project {project:03d}",
            "desc_cost_code": "01-01-0010", "sw_cost_code": "01-01-0010",
            "desc_details": f"Baseline source detail {index:05d} / 原始文本",
            "remark": f"Source note {index:05d}"}


def _seed_process(dsn, pipe, count, projects, manual_controls=False):
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, SourceImportRequest, UserContext
    from business_api.postgres_repository import PostgresBusinessRepository

    async def seed():
        repository = PostgresBusinessRepository(dsn)
        try:
            async with repository._pool.connection() as conn:
                # The shipping worker performs this one-time migration before
                # ordinary operation. Finish it before creating measured facts.
                from business_api.supplier_retirement import ensure_supplier_retirement
                async with conn.cursor() as cur:
                    await ensure_supplier_retirement(cur)
                await conn.execute("update cloud_project_master set project_id='baseline-000',"
                                   "project_name='Baseline Project 000',revision=revision+1 where project_id='project-1'")
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                    "select 'local','baseline-'||lpad(n::text,3,'0'),'Baseline Project '||lpad(n::text,3,'0') "
                    "from generate_series(1,%s) n", (projects - 1,))
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                    "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                    "('local','01-01-0010','Original',3),('local','01-01-0020','Alternate',3)")
                await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                                   "values(1,'baseline-contracts','recalculate_contract_rollups',0)")
            body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot",
                rows=[_source_row(i, projects) for i in range(count)])
            response = await repository.import_source(body, user=UserContext(user_id="baseline-a", role="super_admin"),
                impact=ImpactGraph().resolve("import", "source_rows"), operation_id=body.client_import_id,
                diagnostics_id="unified-baseline-seed")
            result = await repository.run_queued_compute_jobs(max_jobs=10)
            assert result.completed == 5 and result.failed == 0, result.model_dump()
            async with repository._pool.connection() as conn:
                actual = await (await conn.execute("select count(*) as n from business_flow_projection_leaf_rows "
                                                  "where is_leaf")).fetchone()
                assert actual["n"] == count
                active = await (await conn.execute("select count(*) as n from cloud_project_master "
                    "where coalesce(is_deleted,0)=0")).fetchone()
                financial = await (await conn.execute("select count(*) as n from business_project_financial_current_read")).fetchone()
                assert active["n"] == financial["n"] == projects
            control_row = None
            if manual_controls:
                async with repository._pool.connection() as conn:
                    leaf = await (await conn.execute("select row_id,output_revision from business_flow_projection_leaf_rows "
                        "where record_key='baseline:00200' and is_leaf")).fetchone()
                control_row, revision = leaf["row_id"], leaf["output_revision"]
                for field, value in (("remark", "Measured user note 0"), ("split_amount", "101.25")):
                    identity = uuid.uuid4().hex
                    command = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=control_row,
                        field_key=field, expected_revision=revision, revision_scope="row", client_mutation_id=identity,
                        idempotency_key=identity, payload={"row_id": control_row, "field_key": field, "new_value": value})
                    committed = await repository.commit_mutation(command,
                        user=UserContext(user_id="baseline-a", role="super_admin"),
                        impact=ImpactGraph().resolve("update", "split_row"), operation_id=identity,
                        diagnostics_id="source-baseline-manual-control")
                    assert not committed.queued_jobs
                    revision = committed.revision
            pipe.send({"revision": response.revision, "rows": count, "projects": projects,
                       "manual_control_row": control_row})
        finally:
            await repository._pool.close()
    try:
        with asyncio.Runner(loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())) as runner:
            runner.run(seed())
    except BaseException as exc:
        pipe.send({"error": type(exc).__name__, "detail": str(exc)[:1000]})
        raise
    finally:
        pipe.close()


def _server_process(dsn, pipe, stop, log):
    import uvicorn

    from business_api.app import create_app
    from business_api.change_events import PostgresChangeEventStore
    from business_api.config import Settings
    from business_api.models import UserContext
    from business_api.postgres_pool import _AcquiredConnection
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.postgres_repository import PostgresBusinessRepository
    from costflow.services.flow_bucket_hash import FlowBucketIndex
    from scripts.phase9_staging_client_performance import _FlowProcessMemory
    from tests.test_business_api_contracts import FakeSessionChecker

    definitions = [(PostgresReadModelProvider, name) for name in (
        "read_complete_flow_projection_at_event", "project_input_coverage", "source_projection_coverage",
        "require_runtime_project_inputs", "financial_summary")]
    definitions += [(PostgresBusinessRepository, name) for name in (
        "commit_mutation", "_commit_mutation_in_transaction", "commit_source_delta", "register_flow_content_read")]
    definitions += [(FlowBucketIndex, "__init__")]
    for module, names in (
        ("business_api.runtime_snapshot_builder", ("normalize_runtime_snapshot",)),
        ("business_api.app", ("_runtime_complete_snapshot_payload",)),
        ("business_api.runtime_snapshot_transfer", ("encode_flow_bundle",)),
        ("business_api.financial_edit", ("prepare_scalar_edit", "publish_scalar_edit",
                                         "load_financial_inputs", "load_project_financial_inputs", "_read_scalar_flow_image",
                                         "compute_financial_patch")),
        ("business_api.project_publication_inputs", ("global_financial_repair_required",)),
        ("business_api.project_analysis_outputs", ("prepare_financial_publication_from_values", "_publish_project_financial_inputs")),
        ("business_api.project_financial_versions", ("publish_versions",)),
    ):
        definitions += [(importlib.import_module(module), name) for name in names]
    detailed = contextvars.ContextVar("baseline_detail", default=True)
    request_path = contextvars.ContextVar("baseline_request_path", default="")
    span_context = _instrument(log, definitions, enabled=detailed.get)
    # Aggregate SQL timing and short query templates, never bound parameters.
    # These timings are nested inside the body, never added to it.
    import psycopg
    sql_scope = contextvars.ContextVar("baseline_sql", default=None)
    execute = psycopg.AsyncCursor.execute
    async def measured_execute(self, *args, **kwargs):
        sample = sql_scope.get()
        began = time.perf_counter()
        try:
            return await execute(self, *args, **kwargs)
        finally:
            if sample is not None:
                sample["calls"] += 1
                elapsed = (time.perf_counter() - began) * 1000
                sample["execute_ms"] += elapsed
                if elapsed >= 10:
                    _emit(log, "slow_sql", parent=span_context.get(), wall_ms=elapsed,
                          statement=" ".join(str(args[0]).split())[:180])
    psycopg.AsyncCursor.execute = measured_execute
    body = PostgresBusinessRepository._commit_mutation_in_transaction
    async def measured_body(self, *args, **kwargs):
        if not detailed.get():
            return await body(self, *args, **kwargs)
        sample = {"calls": 0, "execute_ms": 0.0}
        token = sql_scope.set(sample)
        began = time.perf_counter()
        try:
            return await body(self, *args, **kwargs)
        finally:
            sql_scope.reset(token)
            _emit(log, "mutation_sql", start=began, parent=span_context.get(), **sample)
    PostgresBusinessRepository._commit_mutation_in_transaction = measured_body
    # The shipping acquire context starts before history/locks and exits after
    # the pool's real commit. This is broader than the old transaction-body timer.
    entered, exited = _AcquiredConnection.__aenter__, _AcquiredConnection.__aexit__

    async def enter(self):
        self._baseline_started = time.perf_counter()
        self._baseline_parent = span_context.get()
        self._baseline_request_path = request_path.get()
        return await entered(self)

    async def leave(self, exc_type, exc, tb):
        try:
            return await exited(self, exc_type, exc, tb)
        finally:
            _emit(log, "acquired_transaction", start=self._baseline_started, parent=self._baseline_parent,
                  request_path=self._baseline_request_path,
                  wall_ms=(time.perf_counter() - self._baseline_started) * 1000,
                  error=exc_type.__name__ if exc_type else None)
    _AcquiredConnection.__aenter__, _AcquiredConnection.__aexit__ = enter, leave

    class Auth:
        async def user_from_bearer(self, token):
            assert token in {"baseline-a", "baseline-b"}
            return UserContext(user_id=token, role="super_admin")

    async def serve():
        repository = PostgresBusinessRepository(dsn)
        provider = PostgresReadModelProvider(dsn)
        events = PostgresChangeEventStore(dsn, connection_pool=repository._pool)
        app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
            supabase_url="http://unused-test-auth", supabase_anon_key="synthetic"),
            auth_backend=Auth(), session_checker=FakeSessionChecker(), repository=repository,
            read_model_provider=provider, change_event_store=events)
        @app.middleware("http")
        async def observe(request, call_next):
            detailed.set(request.headers.get("x-costflow-baseline-detail", "1") == "1")
            request_path.set(request.url.path)
            began = time.perf_counter()
            response = await call_next(request)
            _emit(log, "http_headers", path=request.url.path, start=began,
                  wall_ms=(time.perf_counter() - began) * 1000, status=response.status_code)
            return response
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False,
                                               timeout_graceful_shutdown=5))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            memory = _FlowProcessMemory()
            try:
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("API failed before readiness")
                    await asyncio.sleep(.01)
                memory.start()
                pipe.send({"url": f"http://127.0.0.1:{sock.getsockname()[1]}", "pid": os.getpid()})
                while not stop.is_set():
                    await asyncio.sleep(.05)
            finally:
                server.should_exit = True
                await task
                _emit(log, "memory", measurement=memory.finish())
                provider.close()
                await repository._pool.close()
    try:
        with asyncio.Runner(loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())) as runner:
            runner.run(serve())
    except BaseException as exc:
        _emit(log, "fatal", error=type(exc).__name__, detail=str(exc)[:1000])
        raise
    finally:
        pipe.close()


def _worker_process(dsn, stop, log):
    from business_api.compute_projection_jobs import run_compute_projection_worker
    definitions = []
    for module, names in (
        ("business_api.source_flow_publication", ("finalize_source_flow", "prepare_source_flow_contexts",
                                                  "persist_source_flow_scopes", "append_source_flow_events")),
        ("business_api.source_flow_preparation", ("read_source_flow_row_changes", "lock_source_flow_baselines")),
    ):
        definitions += [(importlib.import_module(module), name) for name in names]
    _instrument(log, definitions)

    async def work():
        stopped = asyncio.Event()
        task = asyncio.create_task(run_compute_projection_worker(dsn, stop_event=stopped,
                                                                  worker_id="unified-baseline-worker"))
        try:
            while not stop.is_set():
                if task.done():
                    await task
                    raise RuntimeError("worker stopped unexpectedly")
                await asyncio.sleep(.05)
        finally:
            stopped.set()
            await asyncio.wait_for(task, timeout=30)
    try:
        with asyncio.Runner(loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())) as runner:
            runner.run(work())
    except BaseException as exc:
        _emit(log, "fatal", error=type(exc).__name__, detail=str(exc)[:1000])
        raise


def _runtime(url, account, cache_path):
    import httpx

    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
    )
    def observe_response(response):
        if response.request.url.path not in {"/runtime/snapshots", "/mutations"}:
            return
        original = response.iter_raw
        def chunks(*args, **kwargs):
            received, complete = 0, False
            try:
                for chunk in original(*args, **kwargs):
                    received += len(chunk)
                    yield chunk
                complete = True
            finally:
                _emit(str(cache_path) + ".wire.jsonl", "http_body", path=response.request.url.path,
                    request_bytes=len(response.request.content), response_bytes=received,
                    status=response.status_code, eof=complete,
                    complete_flow=response.request.url.params.get("complete_flow") == "true")
        response.iter_raw = chunks
    adapter = HttpxCloudRuntimeAdapter(base_url=url, token_provider=lambda: account,
        session_id_provider=lambda: "session-" + account,
        session_registrar=lambda: SessionReady(account, "session-" + account, True),
        session_ready_provider=lambda: SessionReady(account, "session-" + account, True),
        flow_bundle_enabled=True, flow_root_enabled=True, flow_bucket_rows_enabled=True,
        flow_row_profiles_enabled=True, flow_edit_groups_enabled=True, flow_structure_aliases_enabled=True,
        flow_row_hash_schema="flow_row_buckets.v1", project_facts_schema="project_facts.v3",
        client=httpx.Client(trust_env=False, timeout=240, event_hooks={"response": [observe_response]}), timeout_seconds=240)
    submit = adapter.submit_mutation
    def observed_submit(command, **kwargs):
        began, error = time.perf_counter(), None
        try:
            return submit(command, **kwargs)
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            _emit(str(cache_path) + ".wire.jsonl", "mutation_returned", start=began,
                  wall_ms=(time.perf_counter() - began) * 1000,
                  client_mutation_id=command.client_mutation_id, error=error)
    adapter.submit_mutation = observed_submit
    return HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(cache_path))


def _legacy_gui_methods(ref):
    """Load the exact pre-change GUI methods for an explicitly requested control.

    Both arms use the same server, correctness protocol, database and GUI entry.
    Only the ownership probe and local presentation are exchanged; both still
    reach the real authoritative display and paint terminals.
    """
    import ast
    import hashlib
    import re
    import subprocess

    from costflow.app.controllers import cloud_authority

    assert re.fullmatch(r"[0-9a-f]{40}", ref), "control requires an exact reviewed commit"
    source = subprocess.check_output(["git", "show", ref + ":costflow/app/controllers/cloud_authority.py"], text=True, encoding="utf-8")
    cls, = [item for item in ast.parse(source).body if isinstance(item, ast.ClassDef) and item.name == "CloudAuthorityMixin"]
    names = {"_v2_leaf_edit_event_is_own", "_v2_apply_current_cloud_flow_presentation"}
    methods = [item for item in cls.body if isinstance(item, ast.FunctionDef) and item.name in names]
    assert len(methods) == len(names)
    namespace = dict(vars(cloud_authority))
    exec(compile(ast.Module(body=methods, type_ignores=[]), "reviewed-gui-control:" + ref, "exec"), namespace)
    return {name: namespace[name] for name in names}, {
        method.name: hashlib.sha256(ast.get_source_segment(source, method).encode()).hexdigest() for method in methods}


def _gui_peer_process(url, path, stop, pipe):
    """Same observer terminal, using a second shipping window and Qt event loop."""
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QApplication

    from costflow.services import cloud_diagnostics
    from costflow.services.cloud_runtime import CloudScope, MutationCommand
    from costflow.services.flow_bucket_hash import _hash
    from costflow.views.grid_columns import ViewMode
    from scripts.phase9_staging_client_performance import _FlowProcessMemory
    from tests.conftest import (
        _silence_dialogs,
        build_sample_source_bundle,
        loaded_window,
        main_window,
    )

    qapp = QApplication([])
    patch = pytest.MonkeyPatch()
    directory = Path(path).with_suffix(".gui")
    directory.mkdir(exist_ok=True)
    _silence_dialogs.__wrapped__(patch, SimpleNamespace(node=SimpleNamespace(get_closest_marker=lambda name: None)))
    lifecycle = main_window.__wrapped__(qapp, directory, patch)
    window = loaded_window.__wrapped__(next(lifecycle), build_sample_source_bundle())
    patch.setattr(cloud_diagnostics, "_PROTECTOR", None)
    patch.setattr(cloud_diagnostics, "_UNPROTECTOR", None)
    runtime = _runtime(url, "baseline-b", path)
    received = {}
    stream = runtime._adapter.stream_scope_changes
    def observed_stream(*args, **kwargs):
        for event in stream(*args, **kwargs):
            received[event.sequence] = time.perf_counter()
            yield event
    runtime._adapter.stream_scope_changes = observed_stream
    memory = _FlowProcessMemory()
    memory.start()
    began, last, first, last_error = time.perf_counter(), None, True, None
    try:
        projects = int(os.environ.get("COSTFLOW_BASELINE_PROJECTS", "438"))
        window._v2_flow_group_by_cost_code = False
        window._v2_configure_cloud_runtime(runtime, account_id="baseline-b", org_id="local", project_id="__org__",
            authorized_project_ids=tuple(f"baseline-{i:03d}" for i in range(projects)),
            scope_factory=CloudScope, mutation_factory=MutationCommand)
        window._v2_view_mode = ViewMode.FLOW
        window.resize(1280, 720)
        window.show()
        assert window._v2_request_authoritative_view()
        def observe():
            nonlocal last, first, last_error
            if stop.is_set():
                return True
            snapshot = window._v2_cloud_snapshot
            error = window._v2_cloud_page_unavailable_reason or window.__dict__.get("_v2_cloud_publication_error")
            if error != last_error:
                _emit(path + ".events.jsonl", "peer_gui_status", error=error)
                last_error = error
            if (snapshot is None or window._v2_cloud_loading_scope is not None or error
                    or window.__dict__.get("_v2_cloud_showing_last_known") or not window._v2_flow_base_is_complete()):
                return False
            identity = snapshot.content_hash, snapshot.event_sequence
            if identity == last:
                return False
            window._v2_dyn_grid.viewport().repaint()
            applied = time.perf_counter()
            verified = runtime.peek_verified_snapshot(snapshot.scope)
            assert verified.manifest.content_hash == snapshot.content_hash
            assert verified.manifest.event_sequence == snapshot.event_sequence
            assert window.isVisible() and window._v2_dyn_grid.grid_model().rowCount() == len(snapshot.rows)
            message = {"gui": True, "qt_wait_mode": "QApplication.exec", "pid": os.getpid(),
                "event": "snapshot_reloaded", "at": applied, "root": snapshot.content_hash,
                "sequence": snapshot.event_sequence, "event_sequence": snapshot.event_sequence,
                "rows": len(snapshot.rows), "context_hash": _hash(verified.payload["rows"].context),
                "memory_bytes": dict(memory.latest), "received_at": received.get(snapshot.event_sequence),
                "apply_ms": (applied - received[snapshot.event_sequence]) * 1000 if snapshot.event_sequence in received else None}
            if first:
                message.update(ready=True, receive_verify_cache_ms=(applied - began) * 1000,
                               cold_load_memory={"baseline": dict(memory.baseline), "peak": dict(memory.peak)})
                first = False
            pipe.send(message)
            _emit(path + ".events.jsonl", "peer_gui_applied", result=message)
            last = identity
            return False
        assert _qt_wait_until(qapp, observe, timeout=3 * 3600), "GUI observer budget exhausted"
    except BaseException as exc:
        if not stop.is_set():
            pipe.send({"error": type(exc).__name__, "detail": str(exc)[:1000]})
            raise
    finally:
        _emit(path + ".events.jsonl", "peer_operations_memory", measurement=memory.finish())
        window._v2_cancel_cloud_change_listener()
        runtime.close()
        try:
            next(lifecycle)
        except StopIteration:
            pass
        patch.undo()
        pipe.close()


def _peer_process(url, path, stop, pipe):
    if os.environ.get("COSTFLOW_BASELINE_PEER_GUI") == "1":
        return _gui_peer_process(url, path, stop, pipe)
    from costflow.services.cloud_runtime import CloudScope
    from scripts.phase9_staging_client_performance import _FlowProcessMemory
    runtime = _runtime(url, "baseline-b", path)
    received = {}
    stream = runtime._adapter.stream_scope_changes
    def observed_stream(*args, **kwargs):
        for event in stream(*args, **kwargs):
            received[event.sequence] = time.perf_counter()
            yield event
    runtime._adapter.stream_scope_changes = observed_stream
    scope = CloudScope("baseline-b", "local", "__org__", "flow")
    stopping = threading.Event()
    def watch_stop():
        stop.wait()
        stopping.set()
        runtime.close()
    threading.Thread(target=watch_stop, daemon=True).start()
    operations_memory = None
    try:
        memory = _FlowProcessMemory()
        memory.start()
        began = time.perf_counter()
        first = runtime.load_authoritative_snapshot(scope)
        from costflow.services.flow_bucket_hash import _hash
        pipe.send({"ready": True, "root": first.manifest.content_hash, "pid": os.getpid(),
                   "receive_verify_cache_ms": (time.perf_counter() - began) * 1000,
                   "rows": len(first.payload["rows"]), "sequence": first.manifest.event_sequence,
                   "context_hash": _hash(first.payload["rows"].context),
                   "cold_load_memory": memory.finish()})
        operations_memory = _FlowProcessMemory()
        operations_memory.start()
        for event in runtime.subscribe_scope_changes(scope, last_event_id=first.manifest.event_sequence,
                                                     stop_event=stopping):
            applied = time.perf_counter()
            # Metadata/pending messages are not new business contents. Keep
            # the full observer assertion at each actual applied snapshot,
            # outside its timer; do not rescan 40k rows for history wake-ups.
            current = runtime.peek_verified_snapshot(scope) if event.event_type == "snapshot_reloaded" else None
            message = {"event": event.event_type, "at": applied,
                       "observer_verification_ms": (time.perf_counter() - applied) * 1000,
                       "memory_bytes": dict(operations_memory.latest),
                       "received_at": received.get(event.sequence), "event_sequence": event.sequence,
                       "apply_ms": (applied - received[event.sequence]) * 1000 if event.sequence in received else None,
                       "root": current.manifest.content_hash if current else None,
                       "sequence": current.manifest.event_sequence if current else None}
            _emit(path + ".events.jsonl", "peer_applied", result=message)
            pipe.send(message)
    except BaseException as exc:
        if not stop.is_set():
            pipe.send({"error": type(exc).__name__, "detail": str(exc)[:1000]})
            raise
    finally:
        if operations_memory is not None:
            _emit(path + ".events.jsonl", "peer_operations_memory", measurement=operations_memory.finish())
        runtime.close()
        pipe.close()


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_unified_flow_edit_source_authoritative_baseline(postgres_dsn, monkeypatch, loaded_window, qapp,
                                                       tmp_path, record_property):
    from decimal import Decimal

    import psycopg
    from PyQt6.QtCore import Qt

    from business_api.models import SourceInventoryRequest
    from costflow.services import cloud_diagnostics
    from costflow.services.cloud_runtime import CloudScope, MutationCommand, VerifiedSnapshotStore
    from costflow.services.raw_file_import_client import (
        HttpxRawImportTransport,
        RawFileImportClient,
        RawImportRequest,
    )
    from costflow.services.source_delta import SourceDeltaWorker, build_source_inventory
    from costflow.views.grid_columns import ViewMode
    from scripts.phase9_staging_client_performance import _FlowProcessMemory
    from tests.test_cloud_view_authority import _wait_until

    normal_qt_loop = os.environ.get("COSTFLOW_BASELINE_QT_LOOP") == "1"
    if normal_qt_loop:
        _wait_until = _qt_wait_until

    monkeypatch.setattr(cloud_diagnostics, "_PROTECTOR", None)
    monkeypatch.setattr(cloud_diagnostics, "_UNPROTECTOR", None)

    count = int(os.environ.get("COSTFLOW_BASELINE_ROWS", "40000"))
    projects = int(os.environ.get("COSTFLOW_BASELINE_PROJECTS", "438"))
    repeats = int(os.environ.get("COSTFLOW_BASELINE_EDITS", "100"))
    paths = set(os.environ.get("COSTFLOW_BASELINE_PATHS", "load,edit,source").split(","))
    assert paths <= {"load", "edit", "source", "server_edit"} and "load" in paths
    assert "server_edit" not in paths or paths == {"load", "server_edit"}
    assert count > 200 and 1 <= projects <= 438 and repeats >= 1
    for key, value in {"BUSINESS_PROJECT_PUBLICATION_MODE": "deferred_v1", "BUSINESS_SCALAR_EDIT_MODE": "atomic_v1",
                       "BUSINESS_SOURCE_FLOW_DELTAS": "1", "BUSINESS_COMPUTE_CONCURRENCY": "2"}.items():
        monkeypatch.setenv(key, value)
    context = multiprocessing.get_context("spawn")
    children, stops, pipes = [], [], []
    server_log, worker_log, client_log = (str(tmp_path / (name + ".jsonl")) for name in ("server", "worker", "client"))
    report = {"rows": count, "projects": projects, "analysis_enabled": "all", "migration": "086_production_occ",
              "row_encoding": "normalized-row-arrays.v6", "row_hash": "flow_row_buckets.v1",
              "environment": "local shadow PostgreSQL; loopback HTTP; Windows Qt and DPAPI; synthetic corpus",
              "server_detail": os.environ.get("COSTFLOW_BASELINE_DETAIL", "1"),
              "qt_wait_mode": "QApplication.exec" if normal_qt_loop else "processEvents",
              "client_detail": os.environ.get("COSTFLOW_BASELINE_CLIENT_DETAIL", "1"),
              "server_log": server_log, "worker_log": worker_log, "client_log": client_log}
    report["path_status"] = {path: "pending" if path in paths else "not_requested"
                             for path in ("load", "edit", "source", "server_edit")}
    phase = "load"
    report_path = tmp_path / "baseline.json"
    prepared_path = os.environ.get("COSTFLOW_BASELINE_PREPARED_INPUT", "")
    prepared = json.loads(Path(prepared_path).read_text(encoding="utf-8")) if prepared_path else None
    window, runtime, memory = loaded_window, None, None
    def checkpoint():
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        record_property("baseline_report", str(report_path))
    def launch(target, args):
        process = context.Process(target=target, args=args)
        process.start()
        children.append(process)
        return process
    def receive(pipe, timeout):
        assert _wait_until(qapp, pipe.poll, timeout=timeout), "baseline child did not reach its terminal"
        result = pipe.recv()
        assert "error" not in result, result
        return result
    def ready():
        return (window._v2_cloud_snapshot is not None and window._v2_cloud_loading_scope is None
                and not window._v2_cloud_page_unavailable_reason
                and not window.__dict__.get("_v2_cloud_publication_error")
                and not window.__dict__.get("_v2_cloud_showing_last_known")
                and window._v2_flow_base_is_complete())
    def diagnostics():
        result = {name: window.__dict__.get(name) for name in (
            "_v2_cloud_last_mutation_error", "_v2_cloud_page_unavailable_reason", "_v2_cloud_loading_scope",
            "_v2_cloud_sse_unavailable_reason", "_v2_cloud_publication_error")}
        snapshot = window.__dict__.get("_v2_cloud_snapshot")
        result["root"] = getattr(snapshot, "content_hash", None)
        result["event_sequence"] = getattr(snapshot, "event_sequence", None)
        history = window.__dict__.get("_v2_undo_stack")
        result["edit_gate"] = {"silent_undo": window.__dict__.get("_v2_silent_undo"),
            "history_pending": bool(getattr(history, "pending", None)),
            "history_worker": getattr(history, "worker", None) is not None,
            "active_mutation": window.__dict__.get("_v2_cloud_active_mutation") is not None,
            "hint": window.lbl_table_hint.text()}
        return result
    peer_messages = []
    def drain_peer(pipe):
        while pipe.poll():
            value = pipe.recv()
            assert "error" not in value, value
            peer_messages.append(value)
    def converged(pipe):
        drain_peer(pipe)
        current = window._v2_cloud_snapshot
        same = bool(ready() and peer_messages and current and peer_messages[-1].get("root") == current.content_hash
                    and peer_messages[-1].get("sequence", -1) >= current.event_sequence)
        if same and peer_messages[-1].get("gui"):
            from costflow.services.flow_bucket_hash import _hash

            assert peer_messages[-1]["context_hash"] == _hash(runtime.peek_verified_snapshot(current.scope).payload["rows"].context)
        return same
    def peer_terminal_at():
        current = window._v2_cloud_snapshot
        return next(value["at"] for value in peer_messages
                    if value.get("root") == current.content_hash
                    and value.get("sequence", -1) >= current.event_sequence)
    try:
        if prepared is not None:
            from urllib.parse import urlparse

            from psycopg.conninfo import conninfo_to_dict
            binding = conninfo_to_dict(prepared["dsn"])
            assert binding["host"] == "127.0.0.1" and binding["port"] == "55439"
            assert binding["dbname"] == "costflow_shadow"
            assert binding["options"].startswith("-c search_path=costflow_lane_a_")
            assert urlparse(prepared["server"]["url"]).hostname == "127.0.0.1"
            assert prepared["seed"]["rows"] == count and prepared["seed"]["projects"] == projects
            postgres_dsn, seeded, server = prepared["dsn"], prepared["seed"], prepared["server"]
            server_log = prepared["server_log"]
            report.update(seed=seeded, server_log=server_log, prepared_environment=True)
        else:
            parent, child = context.Pipe(duplex=False)
            pipes += [parent, child]
            seed = launch(_seed_process, (postgres_dsn, child, count, projects, "source" in paths and "edit" not in paths))
            child.close()
            seeded = receive(parent, 900)
            seed.join(10)
            assert seed.exitcode == 0
            report["seed"] = seeded
            # Planner statistics are setup, outside every business timer.
            from psycopg.conninfo import conninfo_to_dict, make_conninfo
            scoped = conninfo_to_dict(postgres_dsn)
            with psycopg.connect(make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=scoped["options"])) as conn:
                assert conn.execute("select current_database()").fetchone()[0] == "costflow_shadow"
                from psycopg import sql
                schema = conn.execute("select current_schema()").fetchone()[0]
                assert schema.startswith("costflow_lane_a_")
                for (table,) in conn.execute("select tablename from pg_tables where schemaname=%s", (schema,)).fetchall():
                    conn.execute(sql.SQL("analyze {}.{}").format(sql.Identifier(schema), sql.Identifier(table)))
            stop = context.Event()
            stops.append(stop)
            parent, child = context.Pipe(duplex=False)
            pipes += [parent, child]
            launch(_server_process, (postgres_dsn, child, stop, server_log))
            child.close()
            server = receive(parent, 30)
            url = server["url"]
            worker_stop = context.Event()
            stops.append(worker_stop)
            launch(_worker_process, (postgres_dsn, worker_stop, worker_log))
        url = server["url"]
        client_definitions = [(VerifiedSnapshotStore, name) for name in ("_activate_verified_envelope", "commit_flow_candidate")]
        from costflow.services.cloud_runtime import HttpCloudRuntime
        client_definitions += [(HttpCloudRuntime, "load_authoritative_snapshot")]
        from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
        client_definitions += [(CloudAuthorityMixin, name) for name in (
            "_v2_cloud_grid_rows_with_metadata", "_v2_on_cloud_scope_changed",
            "_v2_on_authoritative_mutation_completed", "_v2_update_cloud_grid_editability",
            "_v2_update_transient_read_only_state", "_v2_request_authoritative_view",
            "_v2_leaf_edit_event_is_own", "_v2_cloud_financial_binding",
            "_v2_prepare_indexed_flow_grid_updates", "_v2_publish_cloud_financial_surfaces",
            "_v2_set_cloud_flow_presentation_source", "_v2_cloud_local_display_rows",
            "_v2_apply_current_cloud_flow_presentation")]
        from costflow.views.grid import Grid
        client_definitions += [(Grid, name) for name in ("set_footer_row", "_apply_column_widths", "_update_footer_geometry")]
        from costflow.services.cloud_view_authority import CloudAuthorityState
        client_definitions += [(CloudAuthorityState, "_apply_flow_display_delta")]
        if os.environ.get("COSTFLOW_BASELINE_CLIENT_DETAIL") == "0":
            client_definitions = [(VerifiedSnapshotStore, "_activate_verified_envelope"),
                                  (HttpCloudRuntime, "load_authoritative_snapshot")]
        if prepared:
            from costflow.services.flow_row_store import FlowRowStore
            client_definitions += [(VerifiedSnapshotStore, "load"),
                (importlib.import_module("costflow.services.flow_block_cache"), "read"),
                (FlowRowStore, "__init__"),
                (CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata"),
                (CloudAuthorityMixin, "_v2_cloud_local_display_rows")]
        client_definitions += [(importlib.import_module("costflow.services.flow_bundle"), "read_flow_bundle"),
                               (importlib.import_module("costflow.services.cloud_view_authority"), "validate_view_snapshot")]
        # Measurement wrappers are restored by monkeypatch; their return values,
        # exceptions and authority checks are untouched.
        originals = [(owner, name, getattr(owner, name)) for owner, name in client_definitions]
        _instrument(client_log, client_definitions)
        if prepared:
            cache_module = importlib.import_module("costflow.services.flow_block_cache")
            original_read = cache_module.read

            def profile_cache_read(conn, scope_key, stub, decode):
                costs = {"block_order_sql_ms": 0.0, "decrypt_decompress_json_ms": 0.0}
                def timed(key, function, *args, **kwargs):
                    started = time.perf_counter()
                    try:
                        return function(*args, **kwargs)
                    finally:
                        costs[key] += (time.perf_counter() - started) * 1000
                class Cursor:
                    def __init__(self, cursor):
                        self.cursor = cursor
                    def fetchone(self):
                        return timed("block_order_sql_ms", self.cursor.fetchone)
                    def fetchall(self):
                        return timed("block_order_sql_ms", self.cursor.fetchall)
                class Connection:
                    def execute(self, *args, **kwargs):
                        return Cursor(timed("block_order_sql_ms", conn.execute, *args, **kwargs))
                started = time.perf_counter()
                try:
                    return original_read(Connection(), scope_key, stub,
                        lambda value: timed("decrypt_decompress_json_ms", decode, value))
                finally:
                    total = (time.perf_counter() - started) * 1000
                    _emit(client_log, "cache_restore_cost", total_ms=total,
                        reconstruction_validation_ms=total-sum(costs.values()), **costs)
            monkeypatch.setattr(cache_module, "read", profile_cache_read)

        for owner, name, original in originals:
            replacement = getattr(owner, name)
            setattr(owner, name, original)
            monkeypatch.setattr(owner, name, replacement)
        gui_publications = []
        original_dispatch = window._v2_dispatch_authoritative_mutation
        def observe_dispatch(command):
            result = original_dispatch(command)
            _emit(client_log, "gui_dispatch", accepted=result, ui=diagnostics())
            return result
        monkeypatch.setattr(window, "_v2_dispatch_authoritative_mutation", observe_dispatch)
        work_counters = {"whole_flow_hashes": 0, "full_grid_conversions": 0, "full_presentation_rebuilds": 0}
        for name in ("_v2_on_cloud_scope_changed", "_v2_on_authoritative_mutation_completed"):
            original = getattr(window, name)
            def observe_gui(*args, _original=original, _name=name, **kwargs):
                before = getattr(window.__dict__.get("_v2_cloud_snapshot"), "content_hash", None)
                began = time.perf_counter()
                try:
                    return _original(*args, **kwargs)
                finally:
                    snapshot = window.__dict__.get("_v2_cloud_snapshot")
                    event = args[-1] if args else None
                    item = {"callback": _name, "start": began, "at": time.perf_counter(),
                            "root": getattr(snapshot, "content_hash", None),
                            "sequence": getattr(snapshot, "event_sequence", None),
                            "event_type": getattr(event, "event_type", None),
                            "actor_id": getattr(event, "actor_id", None)}
                    if item["root"] and item["root"] != before:
                        gui_publications.append(item)
                    _emit(client_log, "gui_callback", **item)
            monkeypatch.setattr(window, name, observe_gui)
        original_grid = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata
        def observe_grid(owner, snapshot, *args, **kwargs):
            work_counters["full_grid_conversions"] += len(snapshot.rows) >= count
            _emit(client_log, "grid_conversion", rows=len(snapshot.rows))
            return original_grid(owner, snapshot, *args, **kwargs)
        monkeypatch.setattr(CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", observe_grid)
        original_presentation_rows = window._v2_cloud_local_display_rows
        def observe_presentation_rows(rows, *args, **kwargs):
            work_counters["full_presentation_rebuilds"] += len(rows) >= count
            _emit(client_log, "presentation_rebuild", rows=len(rows))
            return original_presentation_rows(rows, *args, **kwargs)
        monkeypatch.setattr(window, "_v2_cloud_local_display_rows", observe_presentation_rows)
        import costflow.services.cloud_runtime as runtime_module
        original_hash = runtime_module.canonical_content_hash
        def observe_hash(value):
            if isinstance(value, dict) and isinstance(value.get("rows"), list):
                work_counters["whole_flow_hashes"] += len(value["rows"]) >= count
                _emit(client_log, "whole_flow_hash", rows=len(value["rows"]))
            return original_hash(value)
        monkeypatch.setattr(runtime_module, "canonical_content_hash", observe_hash)
        primary_path = tmp_path / "primary.sqlite"
        cache_input = os.environ.get("COSTFLOW_BASELINE_CACHE_INPUT", "")
        if cache_input:
            import sqlite3
            copied_at = time.perf_counter()
            with sqlite3.connect(Path(cache_input).resolve().as_uri() + "?mode=ro", uri=True) as origin:
                with sqlite3.connect(primary_path) as destination:
                    origin.backup(destination)
            report["cache_import"] = {"ms": (time.perf_counter() - copied_at) * 1000,
                                     "bytes": primary_path.stat().st_size}
        report["primary_cache"] = str(primary_path)
        report["pid"] = os.getpid()
        runtime = _runtime(url, "baseline-a", primary_path)
        for name in ("_prepare_committed_flow_candidates", "_try_apply_scalar_flow_event", "_invalidate_authoritative_dependencies"):
            original = getattr(runtime, name)
            def observe_runtime(*args, _original=original, _name=name, **kwargs):
                def state():
                    with runtime._authority_lock:
                        return [{"root": value.manifest.content_hash, "sequence": value.manifest.event_sequence,
                                 "versions": runtime._scope_versions(value.manifest.scope)}
                                for value in runtime._memory_snapshots.values()]
                before = state()
                began, result = time.perf_counter(), None
                try:
                    result = _original(*args, **kwargs)
                    return result
                finally:
                    _emit(client_log, "runtime_candidate", name=_name, start=began, before=before, after=state(),
                          result_count=len(result) if isinstance(result, tuple) else None)
            monkeypatch.setattr(runtime, name, observe_runtime)
        if os.environ.get("COSTFLOW_BASELINE_DETAIL") in {"0", "1"}:
            runtime._adapter._client.headers["x-costflow-baseline-detail"] = os.environ["COSTFLOW_BASELINE_DETAIL"]
        login_memory = _FlowProcessMemory()
        login_memory.start()
        login_began = time.perf_counter()
        window._v2_flow_group_by_cost_code = False
        window._v2_configure_cloud_runtime(runtime, account_id="baseline-a", org_id="local", project_id="__org__",
            authorized_project_ids=tuple(f"baseline-{i:03d}" for i in range(projects)),
            scope_factory=CloudScope, mutation_factory=MutationCommand)
        window._v2_view_mode = ViewMode.FLOW
        window.resize(1280, 720)
        window.show()
        if normal_qt_loop:
            assert _wait_until(qapp, lambda: True)
            assert window.isVisible(), "measurement event loop closed the business window"
        memory = _FlowProcessMemory()
        memory.start()
        began = time.perf_counter()
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: ready() or (
            window._v2_cloud_loading_scope is None and bool(window._v2_cloud_page_unavailable_reason)),
            timeout=300), diagnostics()
        assert ready(), diagnostics()
        model = window._v2_dyn_grid.grid_model()
        snapshot = window._v2_cloud_snapshot
        query_ready = time.perf_counter()
        painted_times = []
        def paint_complete():
            window._v2_dyn_grid.viewport().repaint()
            painted_times.append(time.perf_counter())
            return True
        if normal_qt_loop:
            assert _wait_until(qapp, paint_complete)
        else:
            paint_complete()
            qapp.processEvents()
        painted = painted_times[-1]
        report["login_memory"] = login_memory.finish()
        terminal_memory = {"baseline": dict(memory.baseline), "peak": dict(memory.peak), "current": dict(memory.latest)}
        assert len(snapshot.rows) == model.rowCount() == count
        assert len({row["row_key"] for row in snapshot.rows}) == count
        assert model.rows()[-1].row_id == snapshot.rows[-1]["row_key"]
        expected_extra = prepared.get("expected_source_extra", 0) if prepared else 0
        assert sum(Decimal(str(row["values"]["split_amount"])) for row in snapshot.rows) == Decimal("100.25") * count + bool(seeded["manual_control_row"]) + expected_extra
        if prepared and prepared.get("expected_target"):
            target = prepared["expected_target"]
            assert snapshot.content_hash == target["root"] and snapshot.event_sequence == target["sequence"]
            for row in snapshot.rows:
                if row.get("record_key") in prepared.get("expected_remarks", {}):
                    assert row["values"]["remark"] == prepared["expected_remarks"][row["record_key"]]
        report["complete"] = {"all_verified_queryable_ms": (query_ready - began) * 1000,
            "login_to_queryable_ms": (query_ready - login_began) * 1000,
            "login_to_paint_ms": (painted - login_began) * 1000,
            "final_paint_ms": (painted - began) * 1000,
            "terminal_memory_before_test_assertions": terminal_memory,
            "root": snapshot.content_hash, "rows": model.rowCount()}
        spans = [json.loads(line) for line in open(client_log, encoding="utf-8")]
        load_span = next(item for item in spans if item.get("name") == "HttpCloudRuntime.load_authoritative_snapshot"
                         and item["start"] >= began and item["error"] is None)
        report["complete"]["receive_verify_cache_ms"] = (load_span["at"] - began) * 1000
        report["complete"]["memory_baseline"] = dict(memory.baseline)
        report["complete"]["memory_peak"] = dict(memory.peak)
        report["gui_configuration"] = {"hide_split_rows": window._v2_hide_split_rows,
            "group_by_cost_code": window._v2_flow_group_by_cost_code, "columns": len(model.columns()),
            "header_filters": len(window.__dict__.get("_v2_grid_header_filters") or {}),
            "header_sorts": len(window.__dict__.get("_v2_grid_header_sorts") or {})}
        checkpoint()
        from costflow.views.app_widgets import SearchDialog
        search = SearchDialog(window)
        search.txt_query.setText(f"Baseline source detail {count - 1:05d}")
        search_started = time.perf_counter()
        search.search_all()
        assert search.matches, "real full-source search did not find the final source row"
        assert any(model.rows()[model.row_for_id(match[1])].record_key == f"baseline:{count - 1:05d}"
                   for match in search.matches)
        report["complete"]["subsequent_full_search_ms"] = (time.perf_counter() - search_started) * 1000
        search.close()
        assert window._v2_cloud_change_worker.isRunning()
        peer_stop = context.Event()
        stops.append(peer_stop)
        peer_pipe, peer_child = context.Pipe(duplex=False)
        pipes += [peer_pipe, peer_child]
        peer_process = launch(_peer_process, (url, str(tmp_path / "peer.sqlite"), peer_stop, peer_child))
        peer_child.close()
        peer_first = receive(peer_pipe, 300)
        assert peer_first["root"] == snapshot.content_hash
        from costflow.services.flow_bucket_hash import _hash
        primary_context_hash = _hash(runtime.peek_verified_snapshot(snapshot.scope).payload["rows"].context)
        assert peer_first["context_hash"] == primary_context_hash
        assert peer_first["sequence"] == snapshot.event_sequence
        report["complete"]["context_hash"] = primary_context_hash
        report["complete"]["event_sequence"] = snapshot.event_sequence
        report["work_counters_after_load"] = dict(work_counters)
        if prepared:
            from costflow.services.flow_row_store import FlowEditBindings

            bindings = [row["field_mutations"] for row in snapshot.rows]
            shared = [value for value in bindings if isinstance(value, FlowEditBindings)]
            report["restored_edit_bindings"] = {
                "rows": len(bindings), "shared_rows": len(shared),
                "template_count": len({id(binding[0]) for value in shared for binding in dict.values(value)}),
                "expanded_rows": len(bindings) - len(shared),
                "expanded_reason": "unknown or noncanonical descriptors retained unchanged" if len(shared) != len(bindings) else None,
            }
            del bindings, shared

        if prepared and prepared.get("expected_target"):
            assert primary_context_hash == prepared["expected_target"]["context_hash"]
        assert len({os.getpid(), server["pid"], peer_first["pid"]}) == 3
        report["peer_initial"] = peer_first
        assert peer_first["rows"] == count
        report["path_status"]["load"] = "correctness_passed"
        checkpoint()
        if "edit" not in paths and "source" not in paths and "server_edit" not in paths:
            if normal_qt_loop:
                settled = time.perf_counter()
                samples = []
                def observe_idle():
                    elapsed = time.perf_counter() - settled
                    if not samples or elapsed - samples[-1]["seconds"] >= 2:
                        samples.append({"seconds": elapsed, **memory.latest})
                    return elapsed >= 10
                assert _wait_until(qapp, observe_idle, timeout=15)
                report["complete"]["normal_event_loop_settled_memory"] = samples
            return
        selected = seeded["manual_control_row"] or next(row.row_id for row in model.rows()
                        if {"remark", "split_amount"} <= set(row.editable_override or ())
                        and row.record_key >= "baseline:00200")
        source_only = "source" in paths and "edit" not in paths
        if "server_edit" in paths:
            # A separate diagnostic lane for the shipping HTTP transaction and
            # independent SSE client. It makes no initiating-GUI latency claim.
            phase = "server_edit"
            window._v2_cancel_cloud_change_listener()
            report["initiator_display"] = "not_measured_in_server_only_lane"
            metadata = window._v2_cloud_row_metadata[selected]
            revision = str(metadata["row_revision"])
            samples = []
            from costflow.services.cloud_runtime import _validate_mutation_result
            from costflow.services.scalar_edit_delta import verified_scalar_delta
            control_repeats = repeats
            for number in range(control_repeats):
                for field, value in (("remark", f"Measured user note {number}"),
                                     ("split_amount", str(Decimal("101.25") + number))):
                    detail_mode = os.environ.get("COSTFLOW_BASELINE_DETAIL", "1")
                    assert detail_mode in {"0", "1", "compare"}
                    detail = number % 2 if detail_mode == "compare" else int(detail_mode)
                    runtime._adapter._client.headers["x-costflow-baseline-detail"] = str(detail)
                    descriptor = metadata["field_mutations"][field]
                    identity = uuid.uuid4().hex
                    command = MutationCommand(operation=descriptor["operation"], entity_type=descriptor["entity_type"],
                        entity_id=descriptor["entity_id"], field_key=field, expected_revision=revision,
                        revision_scope=descriptor.get("revision_scope", "row"),
                        payload={**descriptor["payload"], "new_value": value},
                        idempotency_key=identity, client_mutation_id=identity)
                    began = time.perf_counter()
                    response = runtime._adapter.submit_mutation(command, expected_user_id="baseline-a")
                    acknowledged = time.perf_counter()
                    _validate_mutation_result(response)
                    delta = verified_scalar_delta(response.payload, response.content_hash, client_mutation_id=identity)
                    assert delta is not None
                    patches = [patch for item in delta["projects"].values() for patch in item["flow_scope_patches"]
                               if patch["scope_key"] == "__org__" and patch["project_ids"] == []]
                    patch, = patches
                    target = patch["receipt"]["target_root"]
                    def peer_received_target(target=target):
                        drain_peer(peer_pipe)
                        return bool(peer_messages and peer_messages[-1].get("root") == target)
                    assert _wait_until(qapp, peer_received_target, timeout=90), peer_messages[-3:]
                    receipt_at = next(item["at"] for item in peer_messages if item.get("root") == target)
                    samples.append({"field": field, "start": began, "http_ack_ms": (acknowledged - began) * 1000,
                                    "peer_ms": (receipt_at - began) * 1000, "root": target, "detail": bool(detail)})
                    revision = response.revision
                    report["server_edits"] = samples
                    checkpoint()
            with psycopg.connect(postgres_dsn) as conn:
                row = conn.execute("select leaf_overrides_json::jsonb->>'remark',split_amount "
                                   "from split_rows where row_id=%s", (selected,)).fetchone()
                assert row[0] == f"Measured user note {control_repeats - 1}"
                assert Decimal(str(row[1])) == Decimal("100.25") + control_repeats
                assert conn.execute("select count(*) from source_transactions where amount='100.25'").fetchone()[0] == count
                financial = conn.execute("select sum((values->>'summary_dynamic_cost')::numeric) from business_project_financial_current_read").fetchone()[0]
                assert financial == Decimal("100.25") * count + control_repeats
            report["path_status"]["server_edit"] = "correctness_passed"
            # A peer accepting the same incremental root does not prove parity
            # with a fresh authoritative read (including every metadata field).
            if os.environ.get("COSTFLOW_BASELINE_VERIFY_COLD") == "1":
                cold = _runtime(url, "baseline-a", tmp_path / "edit-cold.sqlite")
                try:
                    fresh = cold.load_authoritative_snapshot(CloudScope("baseline-a", "local", "__org__", "flow"))
                    report["edit_cold_convergence"] = {
                        "cold_root": fresh.manifest.content_hash, "incremental_root": target,
                        "cold_sequence": fresh.manifest.event_sequence,
                        "context_equal": fresh.payload["rows"].context == patch["target_context"],
                    }
                    checkpoint()
                    assert fresh.manifest.content_hash == target
                    assert fresh.payload["rows"].context == patch["target_context"]
                finally:
                    cold.close()
            import math
            transactions = [json.loads(line) for line in open(server_log, encoding="utf-8")]
            for sample in samples:
                matching = [entry for entry in transactions if entry["event"] == "acquired_transaction"
                    and entry.get("request_path") == "/mutations"
                    and sample["start"] <= entry["start"] <= sample["start"] + sample["http_ack_ms"] / 1000]
                assert len(matching) == 1, matching
                sample["transaction_ms"] = matching[0]["wall_ms"]
                assert matching[0]["error"] is None
            p95 = {field: sorted(sample["transaction_ms"] for sample in samples if sample["field"] == field)[
                math.ceil(control_repeats * .95) - 1] for field in ("remark", "split_amount")}
            report["server_transaction_p95_ms"] = p95
            target_ms = float(os.environ.get("COSTFLOW_BASELINE_SERVER_TARGET_MS", "0"))
            if target_ms:
                report["server_performance"] = "passed" if all(value <= target_ms for value in p95.values()) else "failed"
                checkpoint()
                assert report["server_performance"] == "passed", p95
            return
        edits = []
        report["edits"] = edits
        report["edit_admissions"] = []
        phase = "edit"
        # Source-only manual controls were committed by the real repository
        # before either client loaded; they are not a P95 edit sample.
        measured_repeats = repeats if "edit" in paths else 1
        legacy_ref = os.environ.get("COSTFLOW_BASELINE_GUI_LEGACY_REF", "")
        candidate_probe = window._v2_leaf_edit_event_is_own
        candidate_presentation = window._v2_apply_current_cloud_flow_presentation
        if legacy_ref:
            from types import MethodType

            legacy_methods, method_hashes = _legacy_gui_methods(legacy_ref)
            legacy_probe = MethodType(legacy_methods["_v2_leaf_edit_event_is_own"], window)
            legacy_display = MethodType(legacy_methods["_v2_apply_current_cloud_flow_presentation"], window)
            def legacy_presentation(**kwargs):
                kwargs.pop("changed_rows", None)
                return legacy_display(**kwargs)
            report["comparison"] = {"legacy_ref": legacy_ref, "method_sha256": method_hashes,
                                    "samples_per_field_per_arm": repeats}
            measured_repeats *= 2
        if os.environ.get("COSTFLOW_BASELINE_STACKS") == "1":
            import faulthandler
            stack_file = open(tmp_path / "client-stacks.txt", "w", encoding="utf-8")
            faulthandler.dump_traceback_later(15, repeat=True, file=stack_file)
        edit_start = int(prepared.get("edit_number_start", 0)) if prepared else 0
        for number in range(edit_start, edit_start + (0 if source_only else measured_repeats)):
            if os.environ.get("COSTFLOW_BASELINE_STOP_UTC"):
                from datetime import datetime

                assert datetime.now(UTC) < datetime.fromisoformat(os.environ["COSTFLOW_BASELINE_STOP_UTC"]), "approved measurement budget exhausted"
            arm = "legacy_gui" if legacy_ref and number % 2 == 0 else "candidate"
            monkeypatch.setattr(window, "_v2_leaf_edit_event_is_own", legacy_probe if arm == "legacy_gui" else candidate_probe)
            monkeypatch.setattr(window, "_v2_apply_current_cloud_flow_presentation", legacy_presentation if arm == "legacy_gui" else candidate_presentation)
            for field, value in (("remark", f"Measured user note {number}"), ("split_amount", str(Decimal("101.25") + number))):
                model = window._v2_dyn_grid.grid_model()
                column = next(i for i, item in enumerate(model.columns()) if item.key == field)
                cell = model.index(model.row_for_id(selected), column)
                history = window._v2_undo_stack
                admission = {"arm": arm, "field": field, "status": "waiting", "start": time.perf_counter()}
                report["edit_admissions"].append(admission)
                # Grid flags alone do not authorize dispatch: a history read
                # can still be resolving the preceding durable request. Honor
                # the shipping controller's gate before the next user input;
                # never clear that state or retry a rejected edit.
                admitted = _wait_until(qapp, lambda cell=cell, model=model, history=history: (
                    bool(model.flags(cell) & Qt.ItemFlag.ItemIsEditable)
                    and not history.blocks_new_edits() and not history.pending), timeout=30)
                admission.update(status="passed" if admitted else "failed",
                                 wait_ms=(time.perf_counter() - admission["start"]) * 1000)
                checkpoint()
                assert admitted, {
                    "field": field, "ui": diagnostics(), "read_only": model._business_read_only,
                    "pending": model._pending_leaf_edit_busy,
                    "current_model": model is window._v2_dyn_grid.grid_model(),
                    "active_mutation": window._v2_cloud_active_mutation,
                    "publication_error": window.__dict__.get("_v2_cloud_publication_error"),
                    "mutation_context": window.__dict__.get("_v2_cloud_mutation_context"),
                    "row_readonly": model.rows()[model.row_for_id(selected)].readonly_override,
                    "row_editable": model.rows()[model.row_for_id(selected)].editable_override,
                }
                old_root = window._v2_cloud_snapshot.content_hash
                began = time.perf_counter()
                sample = {"field": field, "arm": arm, "start": began, "status": "attempted",
                          "memory_before": dict(memory.latest)}
                before_work = dict(work_counters)
                edits.append(sample)
                checkpoint()
                sample["input_state"] = {"ui": diagnostics(),
                    "display": str(model.rows()[cell.row()].cells.get(field)),
                    "semantic": str(model.rows()[cell.row()].semantic_edit_values.get(field)),
                    "proposed": value}
                assert model.setData(cell, value), (field, diagnostics())
                sample["dispatched"] = window.__dict__.get("_v2_cloud_active_mutation") is not None
                sample["after_input"] = diagnostics()
                checkpoint()
                assert _wait_until(qapp, lambda old_root=old_root: ready() and window._v2_cloud_active_mutation is None
                    and window._v2_cloud_snapshot.content_hash != old_root, timeout=90), diagnostics()
                target = window._v2_cloud_snapshot.content_hash
                ready_at = time.perf_counter()
                window._v2_dyn_grid.viewport().repaint()
                painted_at = time.perf_counter()
                qapp.processEvents()
                displayed = time.perf_counter()
                current_row = window._v2_cloud_snapshot.rows.row(selected)
                actual = current_row["values"][field]
                assert (str(actual) == value if field == "remark" else Decimal(str(actual)) == Decimal(value))
                assert _wait_until(qapp, lambda: converged(peer_pipe), timeout=90), (diagnostics(), peer_messages[-3:])
                current_row = window._v2_cloud_snapshot.rows.row(selected)
                actual = current_row["values"][field]
                assert (str(actual) == value if field == "remark" else Decimal(str(actual)) == Decimal(value))
                callbacks = [entry for entry in gui_publications if entry["root"] == target and entry["start"] >= began]
                assert callbacks, "authority changed outside the observed GUI entry"
                authoritative_at = min(entry["at"] for entry in callbacks)
                peer = next(entry for entry in peer_messages if entry.get("root") == target)
                wire = [json.loads(line) for line in open(str(tmp_path / "primary.sqlite") + ".wire.jsonl", encoding="utf-8")]
                returned, = [entry for entry in wire if entry["event"] == "mutation_returned" and entry["start"] >= began]
                assert returned["error"] is None
                transactions = [json.loads(line) for line in open(server_log, encoding="utf-8")]
                transaction, = [entry for entry in transactions if entry["event"] == "acquired_transaction"
                    and entry.get("request_path") == "/mutations"
                    and returned["start"] <= entry["start"] <= returned["at"]]
                assert transaction["error"] is None
                server_done = transaction["start"] + transaction["wall_ms"] / 1000
                sample.update(status="passed", authority_ms=(authoritative_at - began) * 1000,
                    ready_ms=(ready_at - began) * 1000, paint_ms=(painted_at - began) * 1000,
                    display_ms=(displayed - began) * 1000, peer_ms=(peer_terminal_at() - began) * 1000,
                    admission_to_display_ms=(displayed - admission["start"]) * 1000,
                    peer_apply_ms=peer["apply_ms"], peer_memory=peer["memory_bytes"],
                    transaction_ms=transaction["wall_ms"], http_ms=returned["wall_ms"],
                    post_commit_authority_ms=(authoritative_at - server_done) * 1000,
                    post_commit_paint_ms=(painted_at - server_done) * 1000,
                    first_display_root=target, root=window._v2_cloud_snapshot.content_hash,
                    memory_after=dict(memory.latest), memory_peak=dict(memory.peak))
                sample["client_work"] = {key: work_counters[key] - before_work[key] for key in before_work}
                checkpoint()
                assert not [entry for entry in wire if entry["event"] == "http_body" and entry.get("complete_flow")
                            and entry["at"] >= began], "ordinary edit triggered complete FLOW download"
        report["path_status"]["edit"] = "preload_repository_controls" if source_only else "correctness_passed"
        checkpoint()
        if "source" not in paths:
            if os.environ.get("COSTFLOW_BASELINE_VERIFY_COLD") == "1":
                final = window._v2_cloud_snapshot
                cold = _runtime(url, "baseline-a", tmp_path / "edit-cold.sqlite")
                try:
                    fresh = cold.load_authoritative_snapshot(CloudScope("baseline-a", "local", "__org__", "flow"))
                    report["edit_cold_convergence"] = {
                        "cold_root": fresh.manifest.content_hash, "incremental_root": final.content_hash,
                        "cold_sequence": fresh.manifest.event_sequence, "incremental_sequence": final.event_sequence,
                        "context_equal": fresh.payload["rows"].context == final.rows.context,
                    }
                    checkpoint()
                    assert fresh.manifest.content_hash == final.content_hash
                    assert fresh.payload["rows"].context == final.rows.context
                    assert fresh.manifest.event_sequence == final.event_sequence
                finally:
                    cold.close()
            with psycopg.connect(postgres_dsn) as conn:
                row = conn.execute("select leaf_overrides_json::jsonb->>'remark',split_amount "
                                   "from split_rows where row_id=%s", (selected,)).fetchone()
                assert row[0] == f"Measured user note {edit_start + measured_repeats - 1}"
                assert Decimal(str(row[1])) == Decimal("100.25") + edit_start + measured_repeats
                assert conn.execute("select count(*) from source_transactions where amount='100.25'").fetchone()[0] == count
                financial = conn.execute("select sum((values->>'summary_dynamic_cost')::numeric) from business_project_financial_current_read").fetchone()[0]
                assert financial == Decimal("100.25") * count + edit_start + measured_repeats
            return
        phase = "source"
        # Inventory and full SQL correctness checks are outside the delta timer.
        source_rows = [_source_row(i, projects) for i in range(count)]
        incoming = [{**row, "amount": "101.25", "flow_split_amount": "101.25"} if i < 200 else row
                    for i, row in enumerate(source_rows)]
        inventory = SourceInventoryRequest.model_validate(build_source_inventory(incoming, source_key="speed_lark",
            base_revision=seeded["revision"], import_mode="snapshot"))
        request = RawImportRequest(import_type="source_speed_lark", file_path=str(tmp_path / "synthetic-source.json"),
            org_id="local", actor_session_id="session-baseline-a", idempotency_key=uuid.uuid4().hex,
            base_revision=seeded["revision"], import_mode="snapshot", client_version="2.3.4")
        client = RawFileImportClient(base_url=url, token_provider=lambda: "baseline-a",
            transport=HttpxRawImportTransport(), timeout_seconds=240, retries=0)
        source_requests = []
        send_json = client._send_json
        def observe_source_request(*args, **kwargs):
            measurement = {"path": kwargs["path"], "request_bytes": len(kwargs["body"]),
                           "start": time.perf_counter(), "status": "attempted"}
            source_requests.append(measurement)
            try:
                response = send_json(*args, **kwargs)
                measurement["status"] = "returned"
                return response
            except BaseException as exc:
                measurement.update(status="failed", error=type(exc).__name__)
                raise
            finally:
                measurement["wall_ms"] = (time.perf_counter() - measurement["start"]) * 1000
                _emit(client_log, "source_request", **measurement)
        monkeypatch.setattr(client, "_send_json", observe_source_request)
        report["source_requests"] = source_requests
        report["source_entry"] = "shipping SourceDeltaWorker inventory/confirm; synthetic normalized input (artifact parser not exercised)"
        worker = SourceDeltaWorker(client, request, source_key="speed_lark")
        checked = worker._post("/source/inventory", inventory.model_dump(mode="json"))
        assert len(checked["upload_record_keys"]) == 200 and checked["unchanged_count"] == count - 200
        assert checked["removed_record_keys"] == []
        worker.commit_body = {"source_kind": "source_rows", "source_key": "speed_lark", "base_revision": seeded["revision"],
            "client_import_id": request.idempotency_key, "actor_session_id": request.actor_session_id,
            "idempotency_key": request.idempotency_key, "import_mode": "snapshot", "rows": incoming[:200],
            "inventory": inventory.model_dump(mode="json"), "inventory_hash": checked["inventory_hash"], "removed_record_keys": []}
        with psycopg.connect(postgres_dsn) as conn:
            before = conn.execute("select record_key,xmin::text from source_transactions where record_key>='baseline:00200' order by record_key").fetchall()
        original = window._v2_cloud_snapshot
        changed_identity = next(row["row_key"] for row in original.rows if row.get("record_key") == "baseline:00000")
        result, failure = [], []
        def submit():
            try:
                result.append(worker.confirm())
            except BaseException as exc:
                failure.append((type(exc).__name__, str(exc)))
        began = time.perf_counter()
        submitter = threading.Thread(target=submit, daemon=True)
        submitter.start()
        assert _wait_until(qapp, lambda: bool(failure) or bool(result), timeout=300), "source HTTP submit did not finish"
        assert not failure, failure
        submitted = time.perf_counter()
        def source_terminal():
            if not ready() or window._v2_cloud_snapshot.content_hash == original.content_hash:
                return False
            return Decimal(str(window._v2_cloud_snapshot.rows.row(changed_identity)["values"]["flow_amount"])) == Decimal("101.25")
        assert _wait_until(qapp, source_terminal, timeout=300), diagnostics()
        window._v2_dyn_grid.viewport().repaint()
        qapp.processEvents()
        displayed = time.perf_counter()
        target = window._v2_cloud_snapshot.content_hash
        report["source"] = {"start": began, "changed_rows": 200, "affected_projects": min(20, projects),
            "http_submit_ms": (submitted - began) * 1000, "authoritative_display_ms": (displayed - began) * 1000,
            "root": target,
            "sequence": window._v2_cloud_snapshot.event_sequence,
            "context_hash": _hash(runtime.peek_verified_snapshot(snapshot.scope).payload["rows"].context)}
        checkpoint()
        assert _wait_until(qapp, lambda: converged(peer_pipe), timeout=90), (diagnostics(), peer_messages[-3:])
        report["source"]["peer_ms"] = (peer_terminal_at() - began) * 1000
        submitter.join(5)
        assert result[0]["revision"] == seeded["revision"] + 1
        assert sum(Decimal(str(row["values"]["flow_amount"])) == Decimal("101.25")
                   for row in window._v2_cloud_snapshot.rows) == 200
        with psycopg.connect(postgres_dsn) as conn:
            assert conn.execute("select record_key,xmin::text from source_transactions where record_key>='baseline:00200' order by record_key").fetchall() == before
            assert conn.execute("select count(*) from source_transactions where amount='101.25'").fetchone()[0] == 200
            financial = conn.execute("select sum((values->>'summary_dynamic_cost')::numeric) from business_project_financial_current_read").fetchone()[0]
            assert financial == Decimal("100.25") * count + 200 + measured_repeats
        final_row = next(row for row in window._v2_cloud_snapshot.rows if row["row_key"] == selected)
        assert final_row["values"]["remark"] == f"Measured user note {measured_repeats - 1}"
        assert Decimal(str(final_row["values"]["split_amount"])) == Decimal("100.25") + measured_repeats
        for cache in ("primary.sqlite", "peer.sqlite"):
            wire = [json.loads(line) for line in (tmp_path / (cache + ".wire.jsonl")).read_text(encoding="utf-8").splitlines()]
            assert not [entry for entry in wire if entry.get("complete_flow") and entry["at"] >= began], (
                "source increment triggered complete FLOW download", cache)
        if os.environ.get("COSTFLOW_BASELINE_PEER_GUI") == "1":
            peer_stop.set()
            peer_process.join(15)
            assert not peer_process.is_alive(), "original GUI peer did not close"
            restart_stop = context.Event()
            stops.append(restart_stop)
            restart_pipe, restart_child = context.Pipe(duplex=False)
            pipes += [restart_pipe, restart_child]
            restarted_at = time.perf_counter()
            launch(_peer_process, (url, str(tmp_path / "peer.sqlite"), restart_stop, restart_child))
            restart_child.close()
            restarted = receive(restart_pipe, 300)
            final = window._v2_cloud_snapshot
            assert restarted["gui"] and restarted["pid"] != peer_first["pid"]
            assert (restarted["root"], restarted["sequence"], restarted["context_hash"]) == (
                final.content_hash, final.event_sequence, report["source"]["context_hash"])
            wire = [json.loads(line) for line in (tmp_path / "peer.sqlite.wire.jsonl").read_text(encoding="utf-8").splitlines()]
            report["gui_restart"] = {**restarted, "restart_ms": (time.perf_counter() - restarted_at) * 1000,
                "complete_downloads": sum(bool(entry.get("complete_flow")) and entry["at"] >= restarted_at for entry in wire),
                "offline_changes": False, "incremental_catchup_qualified": False}
        report["valid_baseline"] = paths == {"load", "edit", "source"}
        report["path_status"]["source"] = "correctness_passed"
    except BaseException as exc:
        report["valid_baseline"] = False
        report["path_status"][phase] = "failed"
        report["failure"] = {"type": type(exc).__name__, "message": str(exc)[:2000], "ui": diagnostics()}
        if phase == "edit" and report.get("edits") and report["edits"][-1]["status"] != "passed":
            report["edits"][-1].update(status="failed", error=type(exc).__name__)
        traceback.print_exc()
        raise
    finally:
        if os.environ.get("COSTFLOW_BASELINE_STACKS") == "1":
            import faulthandler
            faulthandler.cancel_dump_traceback_later()
            if "stack_file" in locals():
                stack_file.close()
        if memory is not None:
            report["client_memory"] = memory.finish()
        checkpoint()
        window._v2_cancel_cloud_change_listener()
        if runtime is not None:
            runtime.close()
        for stop in reversed(stops):
            stop.set()
        for process in reversed(children):
            process.join(15)
            if process.is_alive():
                process.terminate()
                process.join(5)
                report.setdefault("forced_child_cleanup", []).append(process.pid)
        for pipe in pipes:
            pipe.close()
        checkpoint()
