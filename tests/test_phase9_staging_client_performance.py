from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import threading
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_flow_object_inventory_counts_shared_bindings_without_materializing_routes(monkeypatch):
    from costflow.services.flow_row_store import FlowEditBindings, freeze_flow_value
    from scripts.phase9_staging_client_performance import _flow_object_inventory

    shared = freeze_flow_value({"descriptor": {"operation": "update"}, "payload": {}})
    bindings = FlowEditBindings({"remark": (shared, "leaf", 1, shared["payload"])})
    row = {"field_mutations": bindings, "values": {"remark": "private-text"}}
    def forbidden(*args):
        raise AssertionError("inventory expanded routes")
    monkeypatch.setattr(FlowEditBindings, "items", forbidden)
    monkeypatch.setattr(FlowEditBindings, "__getitem__", forbidden)
    result = _flow_object_inventory({"rows": [row, row]})
    assert result["complete"] and result["rows"] == 2
    assert result["count_by_type"]["FlowEditBindings"] == 1
    assert result["count_by_type"]["tuple"] == 1
    assert result["retained_bytes"] == sum(result["bytes_by_type"].values())
    assert "private-text" not in json.dumps(result)
    limited = _flow_object_inventory({"rows": [row]}, max_objects=2)
    assert not limited["complete"] and limited["unique_objects"] == 2


def test_flow_object_inventory_includes_shared_column_layout_and_cells():
    from costflow.services.flow_column_values import pack_flow_values
    from scripts.phase9_staging_client_performance import _flow_object_inventory

    layouts = {}
    rows = [{"values": pack_flow_values({"remark": str(index)}, layouts)} for index in range(2)]
    result = _flow_object_inventory({"rows": rows})
    assert result["complete"]
    assert result["count_by_type"]["FlowColumnValues"] == 2
    assert result["count_by_type"]["mappingproxy"] == 1
    assert result["count_by_type"]["tuple"] == 2


def _module():
    path = ROOT / "scripts" / "phase9_staging_client_performance.py"
    spec = importlib.util.spec_from_file_location("phase9_staging_client_performance", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def test_measure_task_accepts_running_cancel_ack_and_waits_for_terminal():
    mod = _module()
    status_responses = iter(
        [
            {
                "status": "running",
                "progress": 0.25,
                "progress_stage": "executing",
                "progress_current": 1,
                "progress_total": 4,
                "progress_updated_at": "2026-07-31T00:59:59.900Z",
            },
            {
                "status": "running",
                "progress": 0.0,
                "progress_stage": "flow_leaf_projection",
                "progress_current": 0,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.000Z",
            },
            {
                "status": "running",
                "progress": 0.25,
                "progress_stage": "flow_leaf_projection",
                "progress_current": 2,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.250Z",
            },
            {
                "status": "running",
                "progress": 0.5,
                "progress_stage": "flow_leaf_projection",
                "progress_current": 4,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.500Z",
            },
            {
                "status": "running",
                "progress": 0.75,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 6,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.650Z",
            },
            {
                "status": "running",
                "progress": 0.75,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 6,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.650Z",
                "cancel_requested_at": "2026-07-31T01:00:00Z",
            },
            {
                "status": "cancelled",
                "progress": 0.0,
                "progress_stage": "cancelled",
                "progress_current": 0,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.750Z",
                "cancel_requested_at": "2026-07-31T01:00:00Z",
            },
            {
                "status": "cancelled",
                "progress": 0.0,
                "progress_stage": "cancelled",
                "progress_current": 0,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.750Z",
                "cancel_requested_at": "2026-07-31T01:00:00Z",
            },
        ]
    )
    calls: list[str] = []

    class Client:
        @staticmethod
        def request(spec, substitutions):
            calls.append(spec["path"])
            if spec["path"] == "/jobs":
                return (
                    {
                        "job_id": "job-1",
                        "job_type": "rebuild_flow_projection",
                    },
                    0,
                    0,
                )
            if spec["path"] == "/jobs/{TASK_ID}/cancel":
                return (
                    {
                        "status": "running",
                        "cancel_requested_at": "2026-07-31T01:00:00Z",
                    },
                    0,
                    0,
                )
            return next(status_responses), 0, 0

    task = {
        "start": {"path": "/jobs"},
        "status": {"path": "/jobs/{TASK_ID}"},
        "cancel": {"path": "/jobs/{TASK_ID}/cancel"},
        "id_pointer": "/job_id",
        "progress_pointer": "/progress",
        "status_pointer": "/status",
        "cancelled_value": "cancelled",
    }

    intervals, cancel_ms = mod._measure_task(
        client=Client(),
        task=task,
        run_id="run-1",
        timeout_seconds=1.0,
    )

    assert len(intervals) == 3
    assert cancel_ms >= 0
    assert calls == [
        "/jobs",
        "/jobs/{TASK_ID}",
        "/jobs/{TASK_ID}",
        "/jobs/{TASK_ID}",
        "/jobs/{TASK_ID}",
        "/jobs/{TASK_ID}",
        "/jobs/{TASK_ID}/cancel",
        "/jobs/{TASK_ID}",
        "/jobs/{TASK_ID}",
        "/jobs/{TASK_ID}",
    ]


def test_measure_task_accepts_parallel_baseline_then_requires_real_increment(
    monkeypatch,
):
    mod = _module()
    monkeypatch.setattr(mod.time, "sleep", lambda _seconds: None)
    statuses = iter(
        [
            {"status": "queued"},
            {
                "status": "running",
                "progress": 0.25,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 2,
                "progress_total": 8,
                "progress_updated_at": "2026-08-01T04:29:32.000Z",
            },
            {
                "status": "running",
                "progress": 0.375,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 3,
                "progress_total": 8,
                "progress_updated_at": "2026-08-01T04:29:32.100Z",
            },
            {"status": "cancelled"},
            {"status": "cancelled"},
        ]
    )

    class Client:
        @staticmethod
        def request(spec, _substitutions):
            if spec["path"] == "/jobs":
                return {"job_id": "job-1"}, 0, 0
            if spec["path"] == "/jobs/{TASK_ID}/cancel":
                return (
                    {
                        "status": "running",
                        "cancel_requested_at": "2026-08-01T04:29:32.200Z",
                    },
                    0,
                    0,
                )
            return next(statuses), 0, 0

    intervals, cancel_ms = mod._measure_task(
        client=Client(),
        task={
            "start": {"path": "/jobs"},
            "status": {"path": "/jobs/{TASK_ID}"},
            "cancel": {"path": "/jobs/{TASK_ID}/cancel"},
            "id_pointer": "/job_id",
            "progress_pointer": "/progress",
            "status_pointer": "/status",
            "cancelled_value": "cancelled",
        },
        run_id="run-1",
        timeout_seconds=1.0,
    )

    assert len(intervals) == 1
    assert intervals[0] >= 0
    assert cancel_ms >= 0


def test_measure_task_starts_cancellation_deadline_after_tail_progress_proof(
    monkeypatch,
):
    mod = _module()
    monkeypatch.setattr(mod.time, "sleep", lambda _seconds: None)
    monotonic_values = iter((0.0, 0.0, 0.99, 1.01, 1.5, 1.6))
    monkeypatch.setattr(mod.time, "monotonic", lambda: next(monotonic_values))
    perf_values = iter((0.0, 0.9, 1.0, 1.123))
    monkeypatch.setattr(mod.time, "perf_counter", lambda: next(perf_values))
    statuses = iter(
        [
            {
                "status": "running",
                "progress": 0.25,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 2,
                "progress_total": 8,
                "progress_updated_at": "2026-08-01T05:10:42.900Z",
            },
            {
                "status": "running",
                "progress": 0.375,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 3,
                "progress_total": 8,
                "progress_updated_at": "2026-08-01T05:10:43.000Z",
            },
            {"status": "cancelled"},
            {"status": "cancelled"},
        ]
    )
    worker_started = threading.Event()
    worker_released = threading.Event()
    calls = []

    class Client:
        @staticmethod
        def request(spec, _substitutions):
            calls.append(spec["path"])
            if spec["path"] == "/jobs":
                return (
                    {
                        "job_id": "job-1",
                        "job_type": "rebuild_flow_projection",
                    },
                    0,
                    0,
                )
            if spec["path"].startswith("/jobs/run-once?"):
                worker_started.set()
                assert worker_released.wait(1.0)
                return (
                    {
                        "ok": True,
                        "attempted": 1,
                        "completed": 0,
                        "failed": 0,
                        "items": [
                            {
                                "job_id": "job-1",
                                "job_type": "rebuild_flow_projection",
                                "status": "cancelled",
                            }
                        ],
                    },
                    0,
                    0,
                )
            if spec["path"] == "/jobs/{TASK_ID}/cancel":
                worker_released.set()
                return (
                    {
                        "status": "running",
                        "cancel_requested_at": "2026-08-01T05:10:43.100Z",
                    },
                    0,
                    0,
                )
            assert worker_started.wait(1.0)
            return next(statuses), 0, 0

    with (
        ThreadPoolExecutor(max_workers=1) as outer_executor,
        ThreadPoolExecutor(max_workers=1) as task_worker_executor,
    ):
        future = outer_executor.submit(
            mod._measure_task,
            client=Client(),
            task={
                "start": {"path": "/jobs"},
                "status": {"path": "/jobs/{TASK_ID}"},
                "cancel": {"path": "/jobs/{TASK_ID}/cancel"},
                "id_pointer": "/job_id",
                "progress_pointer": "/progress",
                "status_pointer": "/status",
                "cancelled_value": "cancelled",
            },
            run_id="run-1",
            timeout_seconds=1.0,
            executor=task_worker_executor,
        )
        intervals, cancel_ms = future.result(timeout=2.0)

    assert intervals == [900.0]
    assert cancel_ms == pytest.approx(123.0)
    assert calls.index("/jobs/run-once?max_jobs=1&job_ids=job-1") < calls.index(
        "/jobs/{TASK_ID}/cancel"
    )


def test_measure_task_rejects_cancellation_that_exceeds_its_own_deadline(
    monkeypatch,
):
    mod = _module()
    monkeypatch.setattr(mod.time, "sleep", lambda _seconds: None)
    monotonic_values = iter((0.0, 0.0, 0.1, 0.2, 1.21))
    monkeypatch.setattr(mod.time, "monotonic", lambda: next(monotonic_values))
    perf_values = iter((0.0, 0.1, 0.2, 0.3))
    monkeypatch.setattr(mod.time, "perf_counter", lambda: next(perf_values))
    statuses = iter(
        [
            {
                "status": "running",
                "progress": 0.25,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 2,
                "progress_total": 8,
                "progress_updated_at": "2026-08-01T05:10:42.900Z",
            },
            {
                "status": "running",
                "progress": 0.375,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 3,
                "progress_total": 8,
                "progress_updated_at": "2026-08-01T05:10:43.000Z",
            },
            {
                "status": "running",
                "cancel_requested_at": "2026-08-01T05:10:43.100Z",
            },
        ]
    )

    class Client:
        @staticmethod
        def request(spec, _substitutions):
            if spec["path"] == "/jobs":
                return {"job_id": "job-1"}, 0, 0
            if spec["path"] == "/jobs/{TASK_ID}/cancel":
                return (
                    {
                        "status": "running",
                        "cancel_requested_at": "2026-08-01T05:10:43.100Z",
                    },
                    0,
                    0,
                )
            return next(statuses), 0, 0

    with pytest.raises(
        mod.SamplingError,
        match="did not remain cancelled for two observations",
    ):
        mod._measure_task(
            client=Client(),
            task={
                "start": {"path": "/jobs"},
                "status": {"path": "/jobs/{TASK_ID}"},
                "cancel": {"path": "/jobs/{TASK_ID}/cancel"},
                "id_pointer": "/job_id",
                "progress_pointer": "/progress",
                "status_pointer": "/status",
                "cancelled_value": "cancelled",
            },
            run_id="run-1",
            timeout_seconds=1.0,
        )


def test_measure_task_retries_fast_terminal_without_counting_it_as_progress_or_cancel(
    monkeypatch,
):
    mod = _module()
    monkeypatch.setattr(mod.time, "sleep", lambda _seconds: None)
    statuses = iter(
        [
            {"status": "succeeded"},
            {
                "status": "running",
                "progress": 0.0,
                "progress_stage": "flow_leaf_projection",
                "progress_current": 0,
                "progress_total": 4,
                "progress_updated_at": "2026-08-01T01:00:00.000Z",
            },
            {
                "status": "running",
                "progress": 0.25,
                "progress_stage": "flow_leaf_projection",
                "progress_current": 1,
                "progress_total": 4,
                "progress_updated_at": "2026-08-01T01:00:00.100Z",
            },
            {
                "status": "running",
                "progress": 0.5,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 2,
                "progress_total": 4,
                "progress_updated_at": "2026-08-01T01:00:00.200Z",
            },
            {"status": "cancelled"},
        ]
    )
    starts = []
    cancelled_task_ids = []

    class Client:
        @staticmethod
        def request(spec, substitutions):
            if spec["path"] == "/jobs":
                starts.append(substitutions["RUN_ID"])
                return {"job_id": f"job-{len(starts)}"}, 0, 0
            if spec["path"] == "/jobs/{TASK_ID}/cancel":
                cancelled_task_ids.append(substitutions["TASK_ID"])
                return {"status": "cancelled"}, 0, 0
            return next(statuses), 0, 0

    intervals, cancel_ms = mod._measure_task(
        client=Client(),
        task={
            "start": {"path": "/jobs"},
            "status": {"path": "/jobs/{TASK_ID}"},
            "cancel": {"path": "/jobs/{TASK_ID}/cancel"},
            "id_pointer": "/job_id",
            "progress_pointer": "/progress",
            "status_pointer": "/status",
            "cancelled_value": "cancelled",
        },
        run_id="run-1",
        timeout_seconds=1.0,
    )

    assert len(intervals) == 2
    assert cancel_ms >= 0
    assert starts == ["run-1-proof-1", "run-1-proof-2"]
    assert cancelled_task_ids == ["job-2"]


def test_measure_task_limits_fast_terminal_to_one_independent_proof_retry(monkeypatch):
    mod = _module()
    monkeypatch.setattr(mod.time, "sleep", lambda _seconds: None)
    starts = []

    class Client:
        @staticmethod
        def request(spec, substitutions):
            if spec["path"] == "/jobs":
                starts.append(substitutions["RUN_ID"])
                return {"job_id": f"job-{len(starts)}"}, 0, 0
            return {"status": "succeeded"}, 0, 0

    with pytest.raises(mod.SamplingError, match="independent progress/cancel proof"):
        mod._measure_task(
            client=Client(),
            task={
                "start": {"path": "/jobs"},
                "status": {"path": "/jobs/{TASK_ID}"},
                "cancel": {"path": "/jobs/{TASK_ID}/cancel"},
                "id_pointer": "/job_id",
                "progress_pointer": "/progress",
                "status_pointer": "/status",
                "cancelled_value": "cancelled",
            },
            run_id="run-1",
            timeout_seconds=0.02,
        )

    assert starts == ["run-1-proof-1", "run-1-proof-2"]


def test_measure_task_rejects_heartbeat_only_progress_and_over_budget_real_gap(
    monkeypatch,
):
    mod = _module()
    status_responses = iter(
        [
            {
                "status": "running",
                "progress": 0.25,
                "progress_stage": "executing",
                "progress_current": 1,
                "progress_total": 4,
                "progress_updated_at": "2026-07-31T00:59:59.900Z",
            },
            {
                "status": "running",
                "progress": 0.0,
                "progress_stage": "flow_leaf_projection",
                "progress_current": 0,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.000Z",
            },
            {
                "status": "running",
                "progress": 0.0,
                "progress_stage": "flow_leaf_projection",
                "progress_current": 0,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.250Z",
            },
            {
                "status": "running",
                "progress": 0.25,
                "progress_stage": "flow_leaf_projection",
                "progress_current": 2,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.600Z",
            },
            {
                "status": "running",
                "progress": 0.5,
                "progress_stage": "flow_leaf_projection_parallel",
                "progress_current": 4,
                "progress_total": 8,
                "progress_updated_at": "2026-07-31T01:00:00.800Z",
            },
            {"status": "cancelled"},
            {"status": "cancelled"},
        ]
    )

    class Client:
        @staticmethod
        def request(spec, _substitutions):
            if spec["path"] == "/jobs":
                return {"job_id": "job-1"}, 0, 0
            if spec["path"] == "/jobs/{TASK_ID}/cancel":
                return (
                    {
                        "status": "running",
                        "cancel_requested_at": "2026-07-31T01:00:00Z",
                    },
                    0,
                    0,
                )
            return next(status_responses), 0, 0

    perf_times = iter((0.0, 0.25, 0.6, 0.8, 0.8, 0.81))
    monkeypatch.setattr(mod.time, "perf_counter", lambda: next(perf_times))
    intervals, _cancel_ms = mod._measure_task(
        client=Client(),
        task={
            "start": {"path": "/jobs"},
            "status": {"path": "/jobs/{TASK_ID}"},
            "cancel": {"path": "/jobs/{TASK_ID}/cancel"},
            "id_pointer": "/job_id",
            "progress_pointer": "/progress",
            "status_pointer": "/status",
            "cancelled_value": "cancelled",
        },
        run_id="run-1",
        timeout_seconds=1.0,
    )

    assert intervals == [600.0, 200.0]
    metrics = {name: {"p95_ms": 0.0, "max_ms": 0.0} for name in mod.REQUIRED_METRIC_NAMES}
    metrics["task_progress_interval_ms"] = mod._summarize(intervals)
    with pytest.raises(mod.SamplingError, match="task_progress_interval_ms.max_ms"):
        mod._assert_metric_budgets(metrics)


def test_measure_task_preserves_primary_failure_and_records_cleanup_failure():
    mod = _module()
    secret = "cleanup-secret-never-persist"

    class Client:
        calls = 0

        @classmethod
        def request(cls, spec, _substitutions):
            cls.calls += 1
            if spec["path"] == "/jobs":
                return {"job_id": "job-1"}, 0, 0
            if spec["path"] == "/jobs/{TASK_ID}/cancel":
                raise mod.SamplingError(f"cleanup failed with Bearer {secret}")
            raise mod.SamplingError("primary status request failed")

    with pytest.raises(mod.SamplingError, match="primary status request failed") as captured:
        mod._measure_task(
            client=Client(),
            task={
                "start": {"path": "/jobs"},
                "status": {"path": "/jobs/{TASK_ID}"},
                "cancel": {"path": "/jobs/{TASK_ID}/cancel"},
                "id_pointer": "/job_id",
                "progress_pointer": "/progress",
                "status_pointer": "/status",
                "cancelled_value": "cancelled",
            },
            run_id="run-1",
            timeout_seconds=1.0,
        )

    [cleanup] = captured.value.cleanup_failures
    assert cleanup["id"] == "task_cleanup"
    assert cleanup["error_type"] == "SamplingError"
    assert secret not in json.dumps(cleanup)
    assert Client.calls == 3


def test_unrelated_mutation_preserves_primary_and_records_restore_failure():
    mod = _module()
    secret = "restore-secret-never-persist"

    class Client:
        @staticmethod
        def request(spec, _substitutions):
            if spec["path"] == "/restore":
                raise mod.SamplingError(f"restore failed with Bearer {secret}")
            raise mod.SamplingError("primary mutation failed")

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with pytest.raises(mod.SamplingError, match="primary mutation failed") as captured:
            mod._run_unrelated_mutation(
                primary=Client(),
                spec={"path": "/mutation"},
                restore_spec={"path": "/restore"},
                executor=executor,
                app=SimpleNamespace(processEvents=lambda: None),
                run_id="run-1",
                capture_publication=lambda: {"revision": 1},
                wait_for_publication=lambda **_kwargs: 0.0,
            )
    finally:
        mod._shutdown_executor(executor, timeout_seconds=1.0)

    [cleanup] = captured.value.cleanup_failures
    assert cleanup["id"] == "unrelated_mutation_restore"
    assert secret not in json.dumps(cleanup)


def test_profile_mutation_uses_mainwindow_dispatch_and_persisted_job_duration():
    mod = _module()
    call_order = []
    publication = {
        "event_sequence": 6,
        "content_hash": "before",
        "published_row_count": 0,
    }
    queued_job = {
        "job_id": "job-1",
        "job_type": "recalculate_project_rollups",
        "project_ids": ["project-1"],
    }

    class Primary:
        job_inventories = iter(([], [queued_job]))
        jobs_calls = 0
        calls = []
        after_jobs_started = 0.0
        after_jobs_finished = 0.0
        slow_after_jobs = True
        created_at = "2026-08-01T01:00:00.000Z"
        finished_at = "2026-08-01T01:00:00.025Z"
        restore_error = ""
        restore_job = {
            "job_id": "restore-job-1",
            "job_type": "recalculate_project_rollups",
            "project_ids": ["project-1"],
        }

        @classmethod
        def jobs(cls):
            is_after_inventory = cls.jobs_calls % 2 == 1
            cls.jobs_calls += 1
            if is_after_inventory:
                call_order.append("after_jobs_inventory_start")
                cls.after_jobs_started = mod.time.perf_counter()
                if cls.slow_after_jobs:
                    threading.Event().wait(0.2)
                    cls.slow_after_jobs = False
                cls.after_jobs_finished = mod.time.perf_counter()
                call_order.append("after_jobs_inventory_end")
            else:
                call_order.append("before_jobs_inventory")
            return next(cls.job_inventories)

        @classmethod
        def request(cls, spec, _substitutions):
            cls.calls.append(spec["path"])
            if spec["path"] == "/mutations":
                raise AssertionError("measured mutation bypassed MainWindow")
            if spec["path"] == "/jobs/job-1":
                call_order.append("job_get")
                threading.Event().wait(0.04)
                return (
                    {
                        **queued_job,
                        "status": "succeeded",
                        "output_revision": 3,
                        "created_at": cls.created_at,
                        "finished_at": cls.finished_at,
                    },
                    40.0,
                    {},
                )
            if spec["path"].startswith("/jobs/run-once?"):
                job = cls.restore_job if "restore-job-1" in spec["path"] else queued_job
                return (
                    {
                        "attempted": 1,
                        "completed": 1,
                        "failed": 0,
                        "items": [{**job, "status": "succeeded"}],
                    },
                    1.0,
                    {},
                )
            assert spec["path"] == "/restore"
            call_order.append("restore_get")
            if cls.restore_error:
                raise mod.SamplingError(cls.restore_error)
            return (
                {
                    "event_sequence": 8,
                    "queued_jobs": [dict(cls.restore_job)],
                },
                1.0,
                {},
            )

    class Secondary:
        @staticmethod
        def wait_for_event(*, ready, expected, **_kwargs):
            ready.set()
            return ({**expected, "event_sequence": 7}, 12.5)

    dispatch = {}

    class Window:
        _v2_cloud_active_mutation = None
        _v2_cloud_mutation_worker = None
        _v2_cloud_mutation_queue = []
        _v2_cloud_last_mutation_error = ""

        def _v2_on_authoritative_mutation_completed(self, generation, result):
            call_order.append("confirm")
            dispatch["shipping_completion"] = (generation, result)
            publication.update(
                event_sequence=result.event_sequence,
                content_hash="after",
                published_row_count=1,
            )
            self._v2_cloud_active_mutation = None
            self._v2_cloud_mutation_worker = None

        def _v2_dispatch_authoritative_mutation(self, command):
            call_order.append("dispatch")
            dispatch["command"] = command
            dispatch["started"] = mod.time.perf_counter()
            self._v2_cloud_active_mutation = {"command": command}
            self._v2_cloud_mutation_worker = object()
            result = SimpleNamespace(
                revision="2",
                content_hash="result-hash",
                event_sequence=7,
                payload={"entity_id": "entity-1"},
            )
            # Complete before dispatch returns to prove the capture covers a
            # quick QThread terminal signal.
            self._v2_on_authoritative_mutation_completed(1, result)
            threading.Event().wait(0.01)
            return True

    class Desktop:
        window = Window()
        waits = []

        @staticmethod
        def capture_authoritative_publication(view_key):
            assert view_key == "off_process_cost"
            if publication["event_sequence"] == 7:
                call_order.append("publication_capture")
            return dict(publication)

        @classmethod
        def wait_for_listener_publication(cls, view_key, **kwargs):
            call_order.append("publication_wait")
            cls.waits.append((view_key, dict(kwargs)))
            return (mod.time.perf_counter() - kwargs.get("started", mod.time.perf_counter())) * 1000

    class App:
        @staticmethod
        def processEvents():
            return None

    class GapSampler:
        @staticmethod
        def record_duration(*, sample_class, stage, duration_ms):
            assert duration_ms >= 0
            call_order.append(f"gap_sample:{sample_class}:{stage}")

    executor = ThreadPoolExecutor(max_workers=2)
    executor._costflow_owned_futures = set()
    mutation_kwargs = {
        "profile": "normal",
        "primary": Primary(),
        "secondary": Secondary(),
        "desktop": Desktop(),
        "view_key": "off_process_cost",
        "spec": {
            "service": "business",
            "method": "POST",
            "path": "/mutations",
            "json": {
                "operation": "update",
                "entity_type": "flow_detail",
                "entity_id": "entity-1",
                "field_key": "amount",
                "expected_revision": 1,
                "payload": {"new_value": 2},
                "idempotency_key": "mutation-{RUN_ID}",
                "client_mutation_id": "mutation-{RUN_ID}",
            },
        },
        "restore_spec": {"path": "/restore"},
        "scope_key": "project-1",
        "manifest_event_sequence": 6,
        "executor": executor,
        "app": App(),
        "run_id": "run-1",
        "timeout_seconds": 1.0,
        "allowed_job_types": {"recalculate_project_rollups"},
        "full_job_types": {"rebuild_all_projections"},
        "expected_project_id": "project-1",
        "gap_sampler": GapSampler(),
    }
    try:
        result = mod._run_profile_mutation(**mutation_kwargs)
        success_calls = list(Primary.calls)
        success_order = list(call_order)
        success_after_jobs_inventory_ms = (
            Primary.after_jobs_finished - Primary.after_jobs_started
        ) * 1000.0

        for created_at, finished_at, expected_error in (
            ("", "2026-08-01T01:00:00.025Z", "timestamps are invalid"),
            (
                "2026-08-01T01:00:00.050Z",
                "2026-08-01T01:00:00.025Z",
                "timestamps are missing or reversed",
            ),
        ):
            publication.update(
                event_sequence=6,
                content_hash="before",
                published_row_count=0,
            )
            Primary.job_inventories = iter(([], [queued_job]))
            Primary.created_at = created_at
            Primary.finished_at = finished_at
            Primary.restore_error = "restore also failed"
            with pytest.raises(mod.SamplingError, match=expected_error) as captured:
                mod._run_profile_mutation(**mutation_kwargs)
            [cleanup] = captured.value.cleanup_failures
            assert cleanup["id"] == "profile_mutation_restore"
            assert "restore also failed" not in str(captured.value)
    finally:
        mod._shutdown_executor(executor, timeout_seconds=1.0)

    command = dispatch["command"]
    assert command.operation == "update"
    assert command.entity_type == "flow_detail"
    assert command.entity_id == "entity-1"
    assert command.field_key == "amount"
    assert command.expected_revision == "1"
    assert command.payload == {"new_value": 2}
    assert command.idempotency_key == "mutation-run-1"
    assert command.client_mutation_id == "mutation-run-1"
    assert dispatch["shipping_completion"][1].event_sequence == 7
    assert result["confirm_ms"] <= result["pending_ms"]
    assert success_order.index("dispatch") < success_order.index("confirm")
    assert success_order.index("confirm") < success_order.index("publication_wait")
    assert success_order.index("publication_wait") < success_order.index("publication_capture")
    assert success_order.index("before_jobs_inventory") < success_order.index("dispatch")
    assert success_order.index("confirm") < success_order.index(
        "gap_sample:direct_user_operation:normal_mutation_dispatch"
    )
    assert success_order.index(
        "gap_sample:direct_user_operation:normal_mutation_dispatch"
    ) < success_order.index("publication_wait")
    assert success_order.index("publication_capture") < success_order.index(
        "after_jobs_inventory_start"
    )
    assert success_order.index("publication_capture") < success_order.index(
        "after_jobs_inventory_start"
    )
    assert success_order.index("after_jobs_inventory_end") < success_order.index("job_get")
    assert success_after_jobs_inventory_ms >= 190.0
    assert result["repaint_ms"] < success_after_jobs_inventory_ms
    assert Desktop.waits[0][0] == "off_process_cost"
    assert Desktop.waits[0][1]["started"] <= dispatch["started"]
    assert result["stream_elapsed_ms"] == 12.5
    assert result["second_client_sse_ms"] == 12.5
    assert result["publication_after"] == {
        "event_sequence": 7,
        "content_hash": "after",
        "published_row_count": 1,
    }
    assert success_calls == [
        "/jobs/run-once?max_jobs=1&job_ids=job-1",
        "/jobs/job-1",
        "/restore",
        "/jobs/run-once?max_jobs=1&job_ids=restore-job-1",
    ]
    assert result["incremental_projection_ms"] == 25.0
    assert result["job_poll_samples_ms"][0] >= 35.0
    assert result["incremental_projection_ms"] < result["job_poll_samples_ms"][0]


def test_main_persists_sanitized_failure_with_stage_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _module()
    output = tmp_path / "client-red.json"
    stages = tmp_path / "client-red.stages.jsonl"
    stages.write_text('{"stage":"jobs_start"}\n', encoding="utf-8")
    args = Namespace(output=output, stage_evidence=stages)
    monkeypatch.setattr(
        mod,
        "_parser",
        lambda: type("Parser", (), {"parse_args": lambda self, _argv=None: args})(),
    )
    secret = "client-secret-never-persist"
    monkeypatch.setattr(
        mod,
        "_live_measure",
        lambda _args: (_ for _ in ()).throw(mod.SamplingError(f"Bearer {secret}")),
    )

    assert mod.main([]) == 2
    payload = json.loads(output.read_text(encoding="utf-8"))
    trace = payload["execution_failure"]["stage_evidence"]
    assert trace["exists"] is True
    assert trace["bytes"] == stages.stat().st_size
    assert secret not in json.dumps(payload)


def test_main_dispatches_r1_product_qualification_to_live_r1_collector(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _module()
    output = tmp_path / "r1-product-qualification.json"
    stages = tmp_path / "r1-product-qualification.stages.jsonl"
    args = Namespace(
        output=output,
        stage_evidence=stages,
        r1_product_qualification=True,
    )
    expected = _valid_r1_qualification_payload(mod)
    calls = []
    monkeypatch.setattr(
        mod,
        "_parser",
        lambda: type("Parser", (), {"parse_args": lambda self, _argv=None: args})(),
    )
    monkeypatch.setattr(
        mod,
        "_live_measure",
        lambda _args: (_ for _ in ()).throw(
            AssertionError("legacy collector must not run in R1 qualification mode")
        ),
    )
    monkeypatch.setattr(
        mod,
        "_live_measure_r1",
        lambda call_args: calls.append(call_args) or expected,
        raising=False,
    )

    assert mod.main([]) == 0
    assert calls == [args]
    assert json.loads(output.read_text(encoding="utf-8")) == expected


def test_main_classifies_incomplete_r1_evidence_as_tool_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _module()
    output = tmp_path / "r1-tool-blocked.json"
    stages = tmp_path / "r1-tool-blocked.stages.jsonl"
    args = Namespace(
        output=output,
        stage_evidence=stages,
        r1_product_qualification=True,
    )
    monkeypatch.setattr(
        mod,
        "_parser",
        lambda: type("Parser", (), {"parse_args": lambda self, _argv=None: args})(),
    )
    monkeypatch.setattr(
        mod,
        "_live_measure_r1",
        lambda _args: (_ for _ in ()).throw(mod.SamplingError("missing runtime DSN")),
    )

    assert mod.main([]) == 2
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["verdict"] == "CERTIFICATION_TOOL_BLOCKED"
    assert payload["product_verdict"] is None


def _r1_subprocess_args(tmp_path: Path) -> tuple[list[str], Path, Path]:
    inputs = {}
    for name in (
        "business-scenario",
        "business-gate",
        "scenario",
        "normal-network-evidence",
        "weak-network-evidence",
        "r1-control-evidence",
        "snapshot-dump",
        "product-fixture",
        "import-fixture-manifest",
        "runtime-manifest",
        "canonical-plan",
        "checkpoint",
        "p-manifest",
        "t-manifest",
        "qualification-admission",
    ):
        path = tmp_path / f"{name}.json"
        path.write_text("{}\n", encoding="utf-8")
        inputs[name] = path
    output = tmp_path / "r1-readiness.json"
    stages = tmp_path / "r1-readiness.stages.jsonl"
    args = [
        sys.executable,
        str(ROOT / "scripts" / "phase9_staging_client_performance.py"),
        "--r1-readiness-canary",
        "--samples",
        "1",
        "--output",
        str(output),
        "--stage-evidence",
        str(stages),
    ]
    for name, path in inputs.items():
        args.extend((f"--{name}", str(path)))
    return args, output, stages


def test_real_subprocess_cli_accepts_and_dispatches_all_r1_readiness_control_arguments(
    tmp_path: Path,
) -> None:
    args, output, stages = _r1_subprocess_args(tmp_path)

    completed = subprocess.run(args, cwd=ROOT, text=True, capture_output=True, timeout=30)

    assert completed.returncode == 2
    assert "unrecognized arguments" not in completed.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "costflow.r1.readiness_canary.v1"
    assert payload["verdict"] == "CERTIFICATION_TOOL_BLOCKED"
    assert payload["formal_R1_started"] is False
    assert (
        "R1 control evidence"
        in payload["execution_failure"]["exception"]["sanitized_error_message"]
    )
    assert stages.is_file()


def test_real_subprocess_cli_rejects_readiness_and_formal_r1_mode_together(
    tmp_path: Path,
) -> None:
    args, output, _stages = _r1_subprocess_args(tmp_path)
    args.append("--r1-product-qualification")

    completed = subprocess.run(args, cwd=ROOT, text=True, capture_output=True, timeout=30)

    assert completed.returncode == 2
    assert "not allowed with argument" in completed.stderr
    assert not output.exists()


def test_r1_fresh_session_matrix_starts_without_tokens_and_allows_one_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _module()
    for profile in mod.R1_PROFILES:
        profile_key = mod._r1_env_profile(profile)
        for suffix in ("1", "READBACK"):
            prefix = f"COSTFLOW_R1_{profile_key}_{suffix}"
            monkeypatch.setenv(f"{prefix}_SESSION_ID", f"{profile_key}-{suffix}-session")
            monkeypatch.setenv(f"{prefix}_ACCOUNT_ID", "same-account")
            monkeypatch.setenv(f"{prefix}_ORG_ID", "org")
            monkeypatch.setenv(f"{prefix}_PROJECT_ID", "project")
            monkeypatch.delenv(f"{prefix}_TOKEN", raising=False)
            monkeypatch.setenv(f"{prefix}_USERNAME", "same-user")
            monkeypatch.setenv(f"{prefix}_PASSWORD", "secret")

    primary, readback, primary_login, readback_login = mod._load_r1_session_matrix(
        readiness_canary=True
    )

    assert set(primary) == {(profile, 1) for profile in mod.R1_PROFILES}
    assert set(readback) == set(mod.R1_PROFILES)
    assert set(primary_login) == set(primary)
    assert set(readback_login) == set(readback)
    assert all(session.token == "" for session in (*primary.values(), *readback.values()))
    assert len({session.session_id for session in (*primary.values(), *readback.values())}) == 4


def test_external_network_shaper_satisfies_transport_agnostic_r1_contract(
    tmp_path: Path,
) -> None:
    mod = _module()
    path = tmp_path / "external-shaper.json"
    route_identity = _digest("route")
    payload = {
        "schema_version": "costflow.network_shaper_evidence.v1",
        "profile": "3Mbps",
        "active": True,
        "bandwidth_mbps": 3.0,
        "rtt_ms": 150.0,
        "transport_kind": "external_network_shaper",
        "active_configuration_sha256": _digest("config"),
        "effective_route_identity_sha256": route_identity,
        "business_endpoint_sha256": _digest("business"),
        "admin_endpoint_sha256": _digest("admin"),
        "tls_peer_identity_sha256": _digest("peer"),
        "tls_certificate_sha256": _digest("certificate"),
        "tool": {
            "name": "external-test-shaper",
            "version": "1",
            "binary_sha256": _digest("binary"),
        },
    }
    path.write_text(json.dumps(payload), encoding="utf-8")

    evidence = mod._load_network_evidence(
        path,
        "3Mbps",
        transport_kind="external_network_shaper",
        transport_identity_sha256=route_identity,
        business_endpoint_sha256=_digest("business"),
        admin_endpoint_sha256=_digest("admin"),
    )

    assert evidence["transport_kind"] == "external_network_shaper"
    assert evidence["effective_route_identity_sha256"] == route_identity
    assert "proxy_identity_sha256" not in evidence


def test_r1_readiness_admission_binds_dirty_bytes_cli_environment_and_unique_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _module()
    repo = tmp_path / "repo"
    tracked = repo / "scripts" / "tool.py"
    tracked.parent.mkdir(parents=True)
    tracked.write_text("changed\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", repo)
    diff = b"exact binary diff"
    monkeypatch.setattr(mod.subprocess, "check_output", lambda *_args, **_kwargs: diff)
    monkeypatch.setenv("COSTFLOW_R1_NORMAL_TRANSPORT_KIND", "external_network_shaper")
    output = tmp_path / "attempt.json"
    stages = tmp_path / "attempt.stages.jsonl"
    args = Namespace(output=output, stage_evidence=stages)
    cli = ["runner.py", "--r1-readiness-canary", "--output", str(output)]
    monkeypatch.setattr(mod.sys, "argv", cli)
    runner = Path(mod.__file__).resolve()
    manifest = {
        "schema": "costflow.r1.readiness_admission.v1",
        "ready": True,
        "base_commit": "1" * 40,
        "base_tree": "2" * 40,
        "files": [
            {
                "path": "scripts/tool.py",
                "bytes": tracked.stat().st_size,
                "sha256": mod._sha256(tracked),
            }
        ],
        "diff_bytes": len(diff),
        "diff_sha256": hashlib.sha256(diff).hexdigest(),
        "runner": {
            "path": str(runner),
            "bytes": runner.stat().st_size,
            "sha256": mod._sha256(runner),
        },
        "argv_sha256": mod._r1_cli_argv_sha256(),
        "environment_descriptor_sha256": mod._r1_environment_descriptor_sha256(),
        "output_path": str(output.resolve()),
        "stage_evidence_path": str(stages.resolve()),
        "formal_R1_started": False,
    }
    admission = tmp_path / "admission.json"
    admission.write_text(json.dumps(manifest), encoding="utf-8")

    descriptor = mod._verify_qualification_admission(
        admission,
        binding={"commit": "1" * 40, "tree": "2" * 40},
        actual_commit="1" * 40,
        actual_tree="2" * 40,
        dirty=" M scripts/tool.py",
        args=args,
    )

    assert descriptor["argv_sha256"] == manifest["argv_sha256"]
    assert descriptor["environment_descriptor_sha256"] == manifest["environment_descriptor_sha256"]
    assert descriptor["formal_R1_started"] is False


def test_r1_git_dirty_status_preserves_porcelain_leading_status_column(monkeypatch):
    mod = _module()
    monkeypatch.setattr(
        mod.subprocess,
        "check_output",
        lambda *args, **kwargs: " M scripts/phase9_staging_client_performance.py\r\n",
    )

    assert mod._r1_git_dirty_status() == " M scripts/phase9_staging_client_performance.py"


def test_r1_prelogin_job_inventory_uses_authenticated_readback_only():
    mod = _module()
    calls = []

    class Client:
        def __init__(self, token, label):
            self.session = type("Session", (), {"token": token})()
            self.label = label

        def jobs(self):
            calls.append(self.label)
            return [{"job_id": "job-1"}]

    primary = Client("", "primary")
    readback = Client("readback-token", "readback")

    assert mod._r1_prelogin_job_inventory(primary, readback) == [{"job_id": "job-1"}]
    assert calls == ["readback"]


def _valid_event_loop_contract(mod):
    return mod.build_event_loop_contract(
        {
            "cold_async_publication": [
                ("normal_view_publication", 10.0),
                ("weak_view_publication", 20.0),
            ],
            "direct_user_operation": [("filter", 25.0)],
            "startup": [("desktop_construct", 30.0)],
            "login": [("authenticate_and_register", 40.0)],
            "main_interactive": [("desktop_configure", 50.0)],
        }
    )


def _valid_r1_qualification_payload(mod):
    profiles = ("normal", "3Mbps")
    views = tuple(mod.R1_CANONICAL_VIEW_KEYS)
    operations = []
    consistency = []
    sessions = []
    for profile in profiles:
        for session_index in range(1, 4):
            session_id = f"{profile}-{session_index}"
            sessions.append(
                {
                    "profile": profile,
                    "session_index": session_index,
                    "session_hash": _digest(session_id),
                    "account_hash": _digest(f"account-{session_id}"),
                    "scope_hash": _digest("org\nproject"),
                    "token_hash": _digest(f"token-{session_id}"),
                    "fresh_session": True,
                    "pre_login_token_available": False,
                    "login_completed": True,
                }
            )
            for view in views:
                for temperature, end_to_end_ms in (("cold", 100.0), ("hot", 40.0)):
                    operations.append(
                        {
                            "profile": profile,
                            "session_index": session_index,
                            "view_key": view,
                            "temperature": temperature,
                            "ui_entry": {
                                "kind": "QTest.mouseClick_home_view_button",
                                "button_key": view,
                            },
                            "event_name": f"{temperature}_view_button_navigation",
                            "direct_user_operation_ms": 10.0,
                            "end_to_end_ms": end_to_end_ms,
                            "cold_async_publication_samples_ms": (
                                [5.0] if temperature == "cold" else []
                            ),
                            "full_recompute_jobs_created": 0,
                            "full_recompute_jobs_transitioned": 0,
                            "hidden_fallback": False,
                            "sqlite_authority": False,
                            "silent_stale_row_noop": False,
                        }
                    )
                consistency.append(
                    {
                        "profile": profile,
                        "session_index": session_index,
                        "view_key": view,
                        "ui": {
                            "row_count": 3,
                            "revision": f"revision-{view}",
                            "canonical_hash": _digest(view),
                        },
                        "second_client": {
                            "row_count": 3,
                            "revision": f"revision-{view}",
                            "canonical_hash": _digest(view),
                        },
                        "agreement": True,
                    }
                )
    profile_metrics = {
        profile: {
            "direct_user_operation": mod._summarize([10.0] * 84),
            "cold_async_publication": mod._summarize([5.0] * 42),
            "cold_end_to_end": mod._summarize([100.0] * 42),
            "hot_end_to_end": mod._summarize([40.0] * 42),
            "within_budget": True,
        }
        for profile in profiles
    }
    return {
        "schema": "costflow.r1.product_qualification.v1",
        "ready": True,
        "verdict": "R1_PRODUCT_QUALIFICATION_GREEN",
        "product_verdict": "R1_PRODUCT_QUALIFICATION_GREEN",
        "formal_R1_started": True,
        "formal_primary_operation_target": 168,
        "binding": {
            "commit": "1" * 40,
            "tree": "2" * 40,
            "P": "3" * 64,
            "T_at_R1_R2": "4" * 64,
            "canonical_plan_sha256": "5" * 64,
            "checkpoint_sha256": "6" * 64,
        },
        "authority_inputs": {
            name: {"path": f"C:/tmp/{name}", "bytes": 1, "sha256": char * 64}
            for name, char in (
                ("snapshot_dump", "7"),
                ("product_fixture", "8"),
                ("import_fixture_manifest", "9"),
                ("runtime_manifest", "a"),
                ("business_gate", "b"),
            )
        },
        "postgresql": {
            "system": "PostgreSQL",
            "task_owned": True,
            "disposable": True,
            "instance_id": "costflow-r1-test-instance",
            "database_name": "costflow_r1_qualification_test",
            "local_machine": True,
            "server_address_hash": "b" * 64,
            "migration_ledger_hash": "c" * 64,
            "snapshot_active_rows": 30685,
            "runtime_dsn_descriptor": {
                "descriptor_sha256": "d" * 64,
                "role_hash": "e" * 64,
                "connection_identity": "f" * 64,
                "connected": True,
                "privileged": False,
            },
            "admin_dsn_descriptor": {
                "descriptor_sha256": "0" * 64,
                "role_hash": "1" * 64,
                "connection_identity": "f" * 64,
                "connected": True,
                "privileged": True,
            },
        },
        "processes": {
            name: {
                "pid": index,
                "task_owned": True,
                "command_sha256": str(index) * 64,
                "image_path": f"C:/tmp/{name}.exe",
                "image_sha256": str(index + 3) * 64,
                "endpoint_sha256": str(index + 4) * 64,
                "ports": [8100 + index],
                "stdout": {
                    "path": f"C:/tmp/{name}.stdout.log",
                    "bytes": 1,
                    "sha256": str(index + 5) * 64,
                },
                "stderr": {
                    "path": f"C:/tmp/{name}.stderr.log",
                    "bytes": 1,
                    "sha256": str(index + 6) * 64,
                },
                "start_utc": "2026-08-02T00:00:00Z",
                "end_utc": "2026-08-02T00:01:00Z",
                "ready": True,
                "teardown_complete": True,
                "residual_processes": 0,
            }
            for index, name in enumerate(("business_api", "worker_sse", "qt_client"), 1)
        },
        "profiles": list(profiles),
        "network_profiles": {
            profile: {
                "profile": profile,
                "bandwidth_mbps": 12.0 if profile == "normal" else 3.0,
                "rtt_ms": 40.0 if profile == "normal" else 150.0,
                "artifact_sha256": "a" * 64,
                "transport_kind": "https_connect_proxy",
                "proxy_identity_sha256": "b" * 64,
                "active_configuration_sha256": "f" * 64,
                "effective_route_identity_sha256": "b" * 64,
                "business_endpoint_sha256": "c" * 64,
                "admin_endpoint_sha256": "d" * 64,
                "tls_peer_identity_sha256": "1" * 64,
                "tls_certificate_sha256": "2" * 64,
                "tool": {
                    "name": "test-shaper",
                    "version": "1",
                    "binary_sha256": "e" * 64,
                },
            }
            for profile in profiles
        },
        "sessions": sessions,
        "readback_clients": [
            {
                "profile": profile,
                "session_hash": _digest(f"readback-{profile}"),
                "token_hash": _digest(f"readback-token-{profile}"),
                "fresh_session": True,
                "pre_login_token_available": False,
                "login_completed": True,
            }
            for profile in profiles
        ],
        "primary_operations": operations,
        "second_client_consistency": consistency,
        "profile_metrics": profile_metrics,
        "overall_metrics": {
            "direct_user_operation": mod._summarize([10.0] * 168),
            "cold_async_publication": mod._summarize([5.0] * 84),
            "cold_end_to_end": mod._summarize([100.0] * 84),
            "hot_end_to_end": mod._summarize([40.0] * 84),
            "within_budget": True,
        },
        "classification_counts": {
            "primary_operations": 168,
            "direct_user_operation": 168,
            "cold_async_publication": 84,
            "cold_end_to_end": 84,
            "hot_end_to_end": 84,
            "startup": 6,
            "login": 6,
            "main_interactive": 6,
            "second_client_consistency": 84,
        },
        "lifecycle_samples": {
            name: [
                {
                    "profile": profile,
                    "session_index": index,
                    "duration_ms": 1.0,
                    "full_recompute_jobs_created": 0,
                    "full_recompute_jobs_transitioned": 0,
                }
                for profile in profiles
                for index in range(1, 4)
            ]
            for name in ("startup", "login", "main_interactive")
        },
        "integrity": {
            "skips": 0,
            "deadlines": 0,
            "discarded_samples": 0,
            "missing_samples": 0,
            "residual_threads": 0,
            "residual_processes": 0,
            "visible_dialogs": 0,
            "cleanup_complete": True,
        },
    }


def test_r1_receipt_enforces_exact_real_ui_168_operation_matrix():
    mod = _module()
    payload = _valid_r1_qualification_payload(mod)

    assert mod.validate_r1_product_qualification_evidence(payload) == []

    payload["primary_operations"][0]["ui_entry"]["kind"] = "lower_layer_direct_call"
    payload["primary_operations"][0]["event_name"] = "view_navigation"
    failures = mod.validate_r1_product_qualification_evidence(payload)
    assert any("real Qt view button" in failure for failure in failures)
    assert any("generic view_navigation" in failure for failure in failures)


def test_r1_readiness_receipt_enforces_nonformal_exact_four_operation_canary():
    mod = _module()
    payload = _valid_r1_qualification_payload(mod)
    payload.update(
        {
            "schema": "costflow.r1.readiness_canary.v1",
            "verdict": "R1_READINESS_CANARY_GREEN",
            "product_verdict": None,
            "formal_R1_started": False,
            "formal_primary_operation_target": None,
            "qualification_admission": {
                "schema": "costflow.r1.readiness_admission.v1",
                "manifest_sha256": "1" * 64,
                "diff_sha256": "2" * 64,
                "argv_sha256": "3" * 64,
                "environment_descriptor_sha256": "4" * 64,
                "formal_R1_started": False,
            },
        }
    )
    payload["sessions"] = [row for row in payload["sessions"] if row["session_index"] == 1]
    payload["primary_operations"] = [
        row
        for row in payload["primary_operations"]
        if row["session_index"] == 1 and row["view_key"] == "cost_summary"
    ]
    payload["second_client_consistency"] = [
        row
        for row in payload["second_client_consistency"]
        if row["session_index"] == 1 and row["view_key"] == "cost_summary"
    ]
    payload["classification_counts"] = {
        "primary_operations": 4,
        "direct_user_operation": 4,
        "cold_async_publication": 2,
        "cold_end_to_end": 2,
        "hot_end_to_end": 2,
        "startup": 2,
        "login": 2,
        "main_interactive": 2,
        "second_client_consistency": 2,
    }

    assert mod.validate_r1_readiness_canary_evidence(payload) == []

    payload["primary_operations"].append(dict(payload["primary_operations"][0]))
    payload["formal_R1_started"] = True
    failures = mod.validate_r1_readiness_canary_evidence(payload)
    assert any("envelope/formal boundary" in failure for failure in failures)
    assert any("exactly four" in failure for failure in failures)


def test_r1_receipt_fails_closed_on_dsn_process_profile_and_consistency_gaps():
    mod = _module()
    payload = _valid_r1_qualification_payload(mod)
    payload["postgresql"]["admin_dsn_descriptor"]["connection_identity"] = "2" * 64
    payload["postgresql"]["local_machine"] = False
    payload["processes"]["worker_sse"]["teardown_complete"] = False
    payload["processes"]["worker_sse"]["stdout"]["sha256"] = "bad"
    payload["profile_metrics"]["3Mbps"]["hot_end_to_end"] = mod._summarize([1_001.0] * 42)
    payload["second_client_consistency"].pop()

    failures = mod.validate_r1_product_qualification_evidence(payload)
    assert any("same disposable PostgreSQL" in failure for failure in failures)
    assert any("real-PostgreSQL binding" in failure for failure in failures)
    assert any("worker_sse process evidence" in failure for failure in failures)
    assert any("3Mbps hot_end_to_end.p95_ms" in failure for failure in failures)
    assert any("second-client matrix" in failure for failure in failures)


def test_r1_receipt_rejects_sample_loss_deadline_or_residual_state():
    mod = _module()
    payload = _valid_r1_qualification_payload(mod)
    payload["integrity"].update(
        {
            "skips": 1,
            "deadlines": 1,
            "discarded_samples": 1,
            "missing_samples": 1,
            "residual_threads": 1,
            "residual_processes": 1,
            "visible_dialogs": 1,
            "cleanup_complete": False,
        }
    )
    payload["lifecycle_samples"]["login"][0]["full_recompute_jobs_created"] = 1

    failures = mod.validate_r1_product_qualification_evidence(payload)
    assert any("integrity/cleanup" in failure for failure in failures)
    assert any("lifecycle includes a full recompute" in failure for failure in failures)


def test_r1_receipt_requires_task_owned_process_endpoints_ports_and_logs():
    mod = _module()
    payload = _valid_r1_qualification_payload(mod)
    payload["processes"]["business_api"]["task_owned"] = False
    payload["processes"]["worker_sse"]["ports"] = []
    payload["processes"]["qt_client"]["stdout"]["sha256"] = "bad"

    failures = mod.validate_r1_product_qualification_evidence(payload)

    assert any("business_api process evidence" in failure for failure in failures)
    assert any("worker_sse process evidence" in failure for failure in failures)
    assert any("qt_client process evidence" in failure for failure in failures)


def test_desktop_load_view_uses_the_real_qt_home_view_button(monkeypatch):
    mod = _module()
    from PyQt6.QtTest import QTest

    clicked = []
    view_key = "cost_summary"
    button = object()
    window = SimpleNamespace(
        _v2_home_view_buttons={view_key: button},
        _v2_view_mode=None,
        _v2_request_authoritative_view=lambda _mode: (_ for _ in ()).throw(
            AssertionError("lower-layer view request bypassed the UI button")
        ),
    )
    harness = object.__new__(mod._DesktopHarness)
    harness.window = window
    harness.timeout_seconds = 1.0
    harness.app = SimpleNamespace(processEvents=lambda: None)
    harness._wait_for_authoritative_publication = lambda *_args, **_kwargs: 1.0
    harness._wait_for_current_listener_admission = lambda *_args, **_kwargs: None

    def click(candidate, _mouse_button):
        clicked.append(candidate)
        from costflow.views.grid_columns import ViewMode

        window._v2_view_mode = ViewMode(view_key)

    monkeypatch.setattr(QTest, "mouseClick", click)

    harness.load_view(view_key)

    assert clicked == [button]


def test_interactive_gap_sampler_rebases_after_desktop_reconstruction():
    mod = _module()
    clock_values = iter((1.0, 1.010, 3.157, 3.177))

    class Timer:
        def __init__(self):
            self.active = False

        def start(self):
            self.active = True

        def stop(self):
            self.active = False

    class Probe:
        def __init__(self):
            self.records = []
            self.reset_count = 0

        def record(self, observed):
            self.records.append(observed)

        def reset(self):
            self.records = []
            self.reset_count += 1

    timer = Timer()
    probe = Probe()
    sampler = mod._InteractiveGapSampler(
        timer=timer,
        probe=probe,
        clock=lambda: next(clock_values),
    )

    sampler.resume(
        sample_class="cold_async_publication",
        stage="normal_view_publication",
    )
    sampler.record()
    sampler.pause()
    sampler.resume(
        sample_class="cold_async_publication",
        stage="weak_view_publication",
    )
    sampler.record()
    sampler.record_duration(
        sample_class="direct_user_operation",
        stage="filter",
        duration_ms=25.0,
    )
    sampler.record_duration(
        sample_class="startup",
        stage="desktop_construct",
        duration_ms=30.0,
    )
    sampler.record_duration(
        sample_class="login",
        stage="authenticate_and_register",
        duration_ms=40.0,
    )
    sampler.record_duration(
        sample_class="main_interactive",
        stage="desktop_configure",
        duration_ms=50.0,
    )

    evidence = sampler.evidence()
    assert set(evidence["classes"]) == set(mod.EVENT_LOOP_SAMPLE_CLASSES)
    cold = evidence["classes"]["cold_async_publication"]
    assert cold["samples_ms"] == pytest.approx([10.0, 20.0])
    assert cold["p95_ms"] == pytest.approx(20.0)
    assert cold["p99_ms"] == pytest.approx(20.0)
    assert cold["max_ms"] == pytest.approx(20.0)
    assert cold["max_sample_stage"] == "weak_view_publication"
    assert cold["max_sample_class"] == "cold_async_publication"
    assert max(cold["samples_ms"]) < 150.0
    assert evidence["within_budget"] is True
    assert probe.reset_count == 2


def test_no_recompute_observer_samples_only_the_real_ui_call(monkeypatch):
    mod = _module()
    events = []

    class Client:
        @staticmethod
        def jobs():
            events.append("jobs_inventory")
            return []

    class GapSampler:
        @staticmethod
        def record_duration(*, sample_class, stage, duration_ms):
            events.append(("sample", sample_class, stage, duration_ms >= 0))

    monkeypatch.setattr(
        mod,
        "_measure_nonblocking",
        lambda _executor, _app, call: (call(), 0.0, 0.0),
    )

    result, observation = mod._observe_no_recompute(
        event_name="filter",
        client=Client(),
        full_types={"rebuild_all_projections"},
        call=lambda: events.append("real_ui_call") or 7,
        executor=None,
        app=None,
        gap_sampler=GapSampler(),
        gap_sample_class="direct_user_operation",
        gap_stage="filter",
    )

    assert result == 7
    assert observation["full_recompute_jobs_created"] == 0
    assert observation["full_recompute_jobs_transitioned"] == 0
    assert events == [
        "jobs_inventory",
        "real_ui_call",
        ("sample", "direct_user_operation", "filter", True),
        "jobs_inventory",
    ]


def test_main_persists_event_loop_gap_summary_on_red(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _module()
    output = tmp_path / "client-red.json"
    stages = tmp_path / "client-red.stages.jsonl"
    args = Namespace(output=output, stage_evidence=stages)
    gap = _valid_event_loop_contract(mod)
    direct = gap["classes"]["direct_user_operation"]
    direct["samples_ms"] = [150.001]
    direct["p95_ms"] = 150.001
    direct["p99_ms"] = 150.001
    direct["max_ms"] = 150.001
    direct["within_budget"] = False
    gap["within_budget"] = False

    def fail_with_gap(call_args):
        call_args.ui_event_loop_gap_descriptor = gap
        raise mod.SamplingError("Qt event-loop gap exceeded the staging hard gate")

    monkeypatch.setattr(
        mod,
        "_parser",
        lambda: type("Parser", (), {"parse_args": lambda self, _argv=None: args})(),
    )
    monkeypatch.setattr(mod, "_live_measure", fail_with_gap)

    assert mod.main([]) == 2
    failure = json.loads(output.read_text(encoding="utf-8"))["execution_failure"]
    assert failure["ui_event_loop_gap"] == gap


def test_main_persists_cleanup_failure_separately_from_primary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _module()
    output = tmp_path / "client-red.json"
    stages = tmp_path / "client-red.stages.jsonl"
    args = Namespace(output=output, stage_evidence=stages)
    monkeypatch.setattr(
        mod,
        "_parser",
        lambda: type("Parser", (), {"parse_args": lambda self, _argv=None: args})(),
    )
    primary = mod.SamplingError("primary request failed")
    primary.cleanup_failures = [
        {
            "id": "task_cleanup",
            "stable_error_code": "cleanup_failed",
            "error_type": "SamplingError",
            "sanitized_error_message": "cleanup failed",
            "message_redacted": False,
        }
    ]
    monkeypatch.setattr(
        mod,
        "_live_measure",
        lambda _args: (_ for _ in ()).throw(primary),
    )

    assert mod.main([]) == 2
    failure = json.loads(output.read_text(encoding="utf-8"))["execution_failure"]
    assert failure["exception"]["sanitized_error_message"] == "primary request failed"
    assert failure["cleanup_failures"] == primary.cleanup_failures


def _network_evidence(
    tmp_path: Path,
    *,
    profile: str,
    proxy: str = "http://127.0.0.1:8080",
    business_url: str = "https://api.example.test/business-api",
    admin_url: str = "https://api.example.test/admin-api",
) -> Path:
    path = tmp_path / f"{profile}.json"
    values = {
        "normal": (12.0, 40.0),
        "weak": (3.0, 150.0),
    }
    bandwidth, rtt = values[profile]
    path.write_text(
        json.dumps(
            {
                "schema_version": "costflow.network_shaper_evidence.v1",
                "profile": profile,
                "active": True,
                "bandwidth_mbps": bandwidth,
                "rtt_ms": rtt,
                "proxy_identity_sha256": _digest(proxy),
                "business_endpoint_sha256": _digest(business_url),
                "admin_endpoint_sha256": _digest(admin_url),
                "tool": {
                    "name": "test-shaper",
                    "version": "1",
                    "binary_sha256": "a" * 64,
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def test_load_sessions_requires_two_environment_only_sessions_and_redacts_values(monkeypatch):
    mod = _module()
    for suffix in ("A", "B"):
        monkeypatch.setenv(f"COSTFLOW_STAGING_PERF_TOKEN_{suffix}", f"token-{suffix}")
        monkeypatch.setenv(f"COSTFLOW_STAGING_PERF_SESSION_ID_{suffix}", f"session-{suffix}")
        monkeypatch.setenv(f"COSTFLOW_STAGING_PERF_ACCOUNT_ID_{suffix}", f"account-{suffix}")
        monkeypatch.setenv(f"COSTFLOW_STAGING_PERF_ORG_ID_{suffix}", "org-1")
        monkeypatch.setenv(f"COSTFLOW_STAGING_PERF_PROJECT_ID_{suffix}", "project-1")

    sessions = mod._load_sessions()
    serialized = json.dumps([session.public_identity() for session in sessions])

    assert [session.label for session in sessions] == ["A", "B"]
    assert "token-A" not in serialized
    assert "session-A" not in serialized
    assert "account-A" not in serialized
    assert set(sessions[0].public_identity()) == {
        "label",
        "account_hash",
        "session_hash",
        "scope_hash",
    }


def test_load_sessions_fails_closed_when_a_live_value_is_missing(monkeypatch):
    mod = _module()
    for name, value in {
        "TOKEN": "token-A",
        "SESSION_ID": "session-A",
        "ACCOUNT_ID": "account-A",
        "ORG_ID": "org-1",
        "PROJECT_ID": "project-1",
    }.items():
        monkeypatch.setenv(f"COSTFLOW_STAGING_PERF_{name}_A", value)

    with pytest.raises(mod.SamplingError, match="TOKEN_B"):
        mod._load_sessions()


def test_login_credentials_are_environment_only_and_required(monkeypatch):
    mod = _module()
    monkeypatch.setenv("COSTFLOW_STAGING_PERF_USERNAME_A", "staging-user")
    monkeypatch.setenv("COSTFLOW_STAGING_PERF_PASSWORD_A", "not-serialized")

    credentials = mod._load_login_credentials("A")

    assert credentials.username == "staging-user"
    assert credentials.password == "not-serialized"
    monkeypatch.delenv("COSTFLOW_STAGING_PERF_PASSWORD_A")
    with pytest.raises(mod.SamplingError, match="PASSWORD_A"):
        mod._load_login_credentials("A")


def test_login_measurement_runs_authentication_then_active_heartbeat():
    mod = _module()
    calls = []

    class Response:
        status_code = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        @staticmethod
        def iter_bytes():
            yield json.dumps(
                {
                    "access_token": "fresh-token",
                    "user_id": "account-a",
                    "org_id": "org-a",
                    "project_ids": ["project-a"],
                }
            ).encode("utf-8")

    class Client:
        @staticmethod
        def stream(method, url, *, json, headers, params, timeout):
            calls.append((method, url, dict(json), dict(headers), dict(params), timeout))
            return Response()

        @staticmethod
        def close():
            return None

    session = mod._Session(
        label="A",
        token="",
        session_id="session-a",
        account_id="account-a",
        org_id="org-a",
        project_id="project-a",
    )
    live = object.__new__(mod._LiveHttp)
    live.business_url = "https://example.test/business-api"
    live.client = Client()
    live.session = session
    live.timeout_seconds = 1.0
    live._deadline_expired = threading.Event()
    live.heartbeat = lambda: ({"active": True}, 5.0)

    heartbeat, elapsed = live.authenticate_and_register(
        mod._LoginCredentials(username="user", password="password")
    )

    assert heartbeat == {"active": True}
    assert elapsed >= 0
    assert session.token == "fresh-token"
    assert calls[0][1].endswith("/auth/login")
    assert calls[0][3]["Accept"] == "application/json"
    from costflow import __version__

    assert calls[0][3]["X-CostFlow-Client-Version"] == __version__
    assert "Authorization" not in calls[0][3]


@pytest.mark.parametrize("fault", [None, "truncated", "scope", "deadline"])
def test_live_flow_bundle_collection_verifies_full_stream_and_counts_raw_bytes(fault, monkeypatch):
    import gzip

    import httpx

    from tests.test_flow_bundle import _fixture

    mod = _module()
    samplers = []
    original_memory = mod._FlowProcessMemory

    def memory_sampler():
        sampler = original_memory()
        samplers.append(sampler)
        return sampler

    monkeypatch.setattr(mod, "_FlowProcessMemory", memory_sampler)
    metadata, payload, encoded = _fixture()
    wire = encoded[:-4] if fault == "truncated" else encoded
    exhausted = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            for offset in range(0, len(wire), 19):
                yield wire[offset:offset + 19]
            exhausted.append(True)

    def handler(request):
        assert request.headers["X-CostFlow-Flow-Bundle"] == "flow_bundle.v1"
        assert request.url.params["complete_flow"] == "true"
        return httpx.Response(200, headers={"Content-Encoding": "gzip", "X-CostFlow-Flow-Bundle": "flow_bundle.v1"},
                              stream=Stream())

    def forbid_read(*args, **kwargs):
        raise AssertionError("collector attempted a whole-response read")

    monkeypatch.setattr(httpx.Response, "read", forbid_read)
    live = object.__new__(mod._LiveHttp)
    live.business_url = "https://example.test/business-api"
    live._headers = lambda: {"X-CostFlow-Operation-Id": "bundle-operation"}
    live.timeout_seconds = 0 if fault == "deadline" else 30
    live._deadline_expired = threading.Event()
    spec = {"path": "/runtime/snapshots", "response_protocol": "flow_bundle.v1", "params": {
        "view_key": "flow", "complete_flow": "true", "scope_key": "other" if fault == "scope" else metadata["scope_key"]}}
    with httpx.Client(transport=httpx.MockTransport(handler)) as live.client:
        if fault:
            with pytest.raises(mod.SamplingError):
                live.request(spec, {})
            if fault == "deadline":
                assert live._deadline_expired.is_set()
        else:
            result, elapsed, measured = live.request(spec, {})
            assert result["payload"] == payload and exhausted
            assert measured["wire_bytes"] == measured["response_compressed_bytes"] == len(encoded)
            assert measured["response_decoded_bytes"] == len(gzip.decompress(encoded))
            assert measured["process_memory"]["scope"] == "collector_process"
            assert measured["process_memory"]["sampling_complete"] is True
            assert measured["process_memory"]["sampled_peak_bytes"]["rss"] >= measured["process_memory"]["baseline_bytes"]["rss"]
            assert measured["complete_rows"] == 2 and measured["verified_end"] is True
            assert measured["operation_id"] == "bundle-operation"
            assert measured["transfer_ms"] + measured["decode_ms"] == pytest.approx(elapsed)
    assert len(samplers) == 1 and not samplers[0].thread.is_alive()


@pytest.mark.parametrize("fault", [False, True])
def test_flow_memory_samples_peak_without_retaining_history(monkeypatch, fault):
    from types import SimpleNamespace

    import psutil

    mod = _module()
    values = iter((100, 300))
    fail = False

    def read():
        if fail:
            raise OSError("unavailable")
        value = next(values, 200)
        return SimpleNamespace(rss=value, private=value * 2)

    monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(pid=123, memory_info=read))
    sampler = mod._FlowProcessMemory()
    sampler._sample()
    fail = fault
    sampler.start()
    result = sampler.finish()
    assert result["baseline_bytes"] == {"rss": 100, "private": 200}
    assert result["sampled_peak_bytes"] == {"rss": 300, "private": 600}
    assert result["sampled_growth_bytes"] == {"rss": 200, "private": 400}
    assert result["sampling_complete"] is (not fault)
    assert not sampler.thread.is_alive()


def test_complete_flow_acceptance_rejects_small_samples_and_wrong_network():
    mod = _module()
    sample = {"response_protocol": "flow_bundle.v1", "wire_bytes": 5_000_000,
              "complete_rows": 40000, "verified_end": True}
    network = {"bandwidth_mbps": 20, "rtt_ms": 100}
    assert mod._large_transfer_budget_ms(sample, network, "normal") == 15000
    for altered in ({**sample, "complete_rows": 39999}, {**sample, "verified_end": False}):
        with pytest.raises(mod.SamplingError):
            mod._large_transfer_budget_ms(altered, network, "normal")
    for altered in ({"bandwidth_mbps": 10, "rtt_ms": 50}, {"bandwidth_mbps": 30, "rtt_ms": 101}, {"bandwidth_mbps": 20}):
        with pytest.raises(mod.SamplingError):
            mod._large_transfer_budget_ms(sample, altered, "normal")


def test_live_request_elapsed_includes_response_decode(monkeypatch):
    mod = _module()
    clock = [100.0]
    live = object.__new__(mod._LiveHttp)
    live.business_url = "https://example.test/business-api"
    live._headers = lambda: {"X-CostFlow-Operation-Id": "measured-operation"}

    def stream(*args, **kwargs):
        clock[0] += 0.125
        return 200, {"content-length": "7"}, b'{"a":1}'

    decode = mod.json.loads
    def measured_decode(value):
        clock[0] += 0.250
        return decode(value)

    live._stream_response = stream
    monkeypatch.setattr(mod.time, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(mod.json, "loads", measured_decode)
    payload, elapsed, metrics = live.request({"path": "/runtime/snapshots"}, {})
    assert payload == {"a": 1}
    assert elapsed == 375.0
    assert metrics["transfer_ms"] == 125.0 and metrics["decode_ms"] == 250.0
    assert metrics["request_to_result_ms"] == elapsed
    assert metrics["operation_id"] == "measured-operation"


def test_r1_runtime_project_authority_keeps_org_reads_server_authoritative():
    mod = _module()
    org_session = mod._Session(
        label="org",
        token="",
        session_id="session-org",
        account_id="account-org",
        org_id="org-a",
        project_id="__org__",
    )
    project_session = mod._Session(
        label="project",
        token="",
        session_id="session-project",
        account_id="account-project",
        org_id="org-a",
        project_id="project-a",
    )

    assert mod._r1_runtime_authorized_project_ids(org_session) is None
    assert mod._r1_runtime_authorized_project_ids(project_session) == ("project-a",)


def test_r1_login_rejects_a_primary_client_with_a_preexisting_token():
    mod = _module()
    session = mod._Session(
        label="A",
        token="preexisting-token",
        session_id="session-a",
        account_id="account-a",
        org_id="org-a",
        project_id="project-a",
    )
    live = object.__new__(mod._LiveHttp)
    live.session = session

    with pytest.raises(mod.SamplingError, match="before login"):
        live.authenticate_and_register(mod._LoginCredentials(username="user", password="password"))

    live.require_fresh_login = False
    live.business_url = "https://example.test"
    live._stream_response = lambda *_args, **_kwargs: (
        200,
        {},
        json.dumps(
            {
                "access_token": "replacement-token",
                "user_id": "account-a",
                "org_id": "org-a",
                "project_ids": ["project-a"],
            }
        ).encode("utf-8"),
    )
    live.heartbeat = lambda: ({"active": True}, 0.0)

    heartbeat, _elapsed = live.authenticate_and_register(
        mod._LoginCredentials(username="user", password="password")
    )

    assert heartbeat == {"active": True}
    assert session.token == "replacement-token"


def test_live_http_uses_explicit_ca_without_inheriting_proxy_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _module()
    ca_path = tmp_path / "staging-ca.pem"
    ca_path.write_text("test-ca", encoding="utf-8")
    monkeypatch.setenv("SSL_CERT_FILE", str(ca_path.resolve()))
    monkeypatch.setenv("HTTPS_PROXY", "http://environment-proxy.invalid:9999")
    context = SimpleNamespace(check_hostname=False)
    captured: dict[str, object] = {}

    def create_default_context(*, cafile: str):
        captured["cafile"] = cafile
        return context

    class Client:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(mod.ssl, "create_default_context", create_default_context)
    monkeypatch.setitem(sys.modules, "httpx", SimpleNamespace(Client=Client))
    session = mod._Session(
        label="A",
        token="token",
        session_id="session",
        account_id="account",
        org_id="org",
        project_id="project",
    )

    mod._LiveHttp(
        business_url="https://business.example.test",
        admin_url="https://admin.example.test",
        session=session,
        proxy="http://127.0.0.1:63512",
        timeout_seconds=30,
    )

    assert captured["cafile"] == str(ca_path.resolve())
    assert captured["verify"] is context
    assert captured["proxy"] == "http://127.0.0.1:63512"
    assert captured["trust_env"] is False
    assert context.check_hostname is True


def test_network_profile_evidence_is_hash_bound_and_fail_closed(tmp_path, monkeypatch):
    mod = _module()
    kwargs = {
        "proxy_identity_sha256": _digest("http://127.0.0.1:8080"),
        "business_endpoint_sha256": _digest("https://api.example.test/business-api"),
        "admin_endpoint_sha256": _digest("https://api.example.test/admin-api"),
    }
    normal = mod._load_network_evidence(
        _network_evidence(tmp_path, profile="normal"), "normal", **kwargs
    )
    weak = mod._load_network_evidence(_network_evidence(tmp_path, profile="weak"), "weak", **kwargs)

    assert normal["bandwidth_mbps"] == 12.0
    assert normal["rtt_ms"] == 40.0
    assert weak["bandwidth_mbps"] == 3.0
    assert weak["rtt_ms"] == 150.0
    assert len(normal["artifact_sha256"]) == 64

    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps(
            {
                "schema_version": "costflow.network_shaper_evidence.v1",
                "profile": "weak",
                "active": True,
                "bandwidth_mbps": 4,
                "rtt_ms": 149,
                "tool": {"name": "x", "version": "1", "binary_sha256": "b" * 64},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(mod.SamplingError, match="weak network profile"):
        mod._load_network_evidence(bad, "weak", **kwargs)

    with pytest.raises(mod.SamplingError, match="proxy_identity_sha256"):
        mod._load_network_evidence(
            _network_evidence(tmp_path, profile="normal"),
            "normal",
            **{**kwargs, "proxy_identity_sha256": "f" * 64},
        )

    shaper = tmp_path / "phase7_product_tls_shaper.py"
    shaper.write_text("# exact shaper bytes\n", encoding="utf-8")
    ready = {
        "schema": "costflow.phase7.product_tls_shaper_ready.v1",
        "ready": True,
        "origin": "https://127.0.0.1:63487",
        "normal_proxy": "http://127.0.0.1:63488",
        "weak_proxy": "http://127.0.0.1:63489",
        "script_sha256": mod._sha256(shaper),
        "profiles": {
            "normal": {"bandwidth_mbps": 100.0, "rtt_ms": 10.0},
            "weak": {"bandwidth_mbps": 3.0, "rtt_ms": 150.0},
        },
    }
    measurements = {
        profile: {
            "configured": ready["profiles"][profile],
            "health_status": 200,
            "health_elapsed_ms": 25.0 if profile == "normal" else 175.0,
            "probe_bytes": 3_145_728,
            "probe_elapsed_ms": 2100.0 if profile == "normal" else 10_700.0,
            "measured_bandwidth_mbps": 12.0 if profile == "normal" else 2.35,
            "proxy_identity_sha256": _digest(ready[f"{profile}_proxy"]),
            "endpoint_identity_sha256": _digest(ready["origin"]),
        }
        for profile in ("normal", "weak")
    }
    probe = {
        "schema": "costflow.phase7.product_tls_shaper_evidence.v1",
        "ready": True,
        "source_ready": ready,
        "measurements": measurements,
        "simulated_measurements_substituted": False,
    }
    prepared = mod._prepared_network_evidence(
        ready=ready,
        probe=probe,
        shaper_script=shaper,
    )
    assert prepared["normal"]["bandwidth_mbps"] == 12.0
    assert prepared["weak"]["proxy_identity_sha256"] == _digest(ready["weak_proxy"])
    probe["source_ready"] = {**ready, "normal_proxy": "http://127.0.0.1:1"}
    with pytest.raises(mod.SamplingError, match="same ready bytes"):
        mod._prepared_network_evidence(ready=ready, probe=probe, shaper_script=shaper)

    source = {"commit": "c" * 40, "tree": "d" * 40}
    monkeypatch.setattr(
        mod,
        "_verify_binding",
        lambda _args: {"binding": source, "business_evidence": {}},
    )
    observed: dict[str, object] = {}

    def stop_after_scenario(_path, *, expected_source=None):
        observed["expected_source"] = expected_source
        raise RuntimeError("scenario-binding-probe")

    monkeypatch.setattr(mod, "_load_scenario", stop_after_scenario)
    with pytest.raises(RuntimeError, match="scenario-binding-probe"):
        mod._live_measure(
            Namespace(
                output=tmp_path / "ordinary-output.json",
                scenario=tmp_path / "prepared-scenario.json",
            )
        )
    assert observed["expected_source"] == source

    scenario_template = tmp_path / "scenario-template.json"
    scenario_template.write_text("{}\n", encoding="utf-8")
    scenario_output = tmp_path / "prepared-scenario.json"
    normal_output = tmp_path / "prepared-normal.json"
    weak_output = tmp_path / "prepared-weak.json"
    monkeypatch.setattr(mod, "_load_scenario", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(mod, "_load_json", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        mod,
        "_prepared_network_evidence",
        lambda **_kwargs: {"normal": {}, "weak": {}},
    )
    original_write = mod._write_json_exclusive

    def raced_write(output, payload):
        if output == normal_output.resolve():
            output.write_text("competing output\n", encoding="utf-8")
        original_write(output, payload)

    monkeypatch.setattr(mod, "_write_json_exclusive", raced_write)
    with pytest.raises(FileExistsError):
        mod._prepare_inputs(
            Namespace(
                business_scenario=tmp_path / "business-scenario.json",
                business_gate=tmp_path / "business-gate.json",
                source_commit=source["commit"],
                source_tree=source["tree"],
                scenario_template=scenario_template,
                shaper_script=shaper,
                shaper_ready=tmp_path / "shaper-ready.json",
                shaper_probe=tmp_path / "shaper-probe.json",
                scenario_output=scenario_output,
                normal_network_output=normal_output,
                weak_network_output=weak_output,
            )
        )
    assert not scenario_output.exists()
    assert normal_output.read_text(encoding="utf-8") == "competing output\n"
    assert not weak_output.exists()


def test_sse_event_matching_requires_exact_mutation_and_entity_identity():
    mod = _module()
    expected = {
        "operation": "update_field",
        "entity_type": "flow_transaction",
        "entity_id": "row-7",
        "client_mutation_id": "client-123",
    }
    event = {
        "event_sequence": 18,
        "payload": {
            "operation": "update_field",
            "entity_type": "flow_transaction",
            "entity_id": "row-7",
            "client_mutation_id": "client-123",
        },
    }

    assert mod._event_matches(event, expected) is True
    event["payload"]["client_mutation_id"] = "unrelated-client"
    assert mod._event_matches(event, expected) is False


def test_scenario_contract_requires_safe_mutation_restore_task_and_job_markers(tmp_path):
    mod = _module()
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps({"view": {"view_key": "flow"}}), encoding="utf-8")

    with pytest.raises(mod.SamplingError, match="scenario"):
        mod._load_scenario(path)

    request = {"service": "business", "method": "POST", "path": "/mutations"}
    template = {
        "schema_version": "costflow.staging_client_performance_scenario.v1",
        "source_binding": {"commit": "a" * 40, "tree": "b" * 40},
        "view": {
            "view_key": "flow",
            "scope_key": "S0014",
            "query_500_path": "/runtime/snapshots",
            "sort_key": "flow_amount",
            "filter_key": "flow_detail",
        },
        "mutations": {
            name: dict(request)
            for name in (
                "unrelated",
                "unrelated_restore",
                "incremental_normal",
                "incremental_normal_restore",
                "incremental_weak",
                "incremental_weak_restore",
            )
        },
        "task": {
            "start": {"service": "business", "method": "POST", "path": "/jobs"},
            "status": {"service": "business", "method": "GET", "path": "/jobs/{TASK_ID}"},
            "cancel": {
                "service": "business",
                "method": "POST",
                "path": "/jobs/{TASK_ID}/cancel",
            },
            "id_pointer": "/job_id",
            "progress_pointer": "/progress",
            "status_pointer": "/status",
            "cancelled_value": "cancelled",
        },
        "large_transfer": {
            "service": "business",
            "method": "GET",
            "path": "/runtime/snapshots",
        },
        "full_recompute_job_types": ["rebuild_split_rows"],
        "incremental_job_types": ["recalculate_project_rollups"],
    }
    path.write_text(json.dumps(template), encoding="utf-8")
    rebound = dict(template)
    rebound["source_binding"] = {"commit": "c" * 40, "tree": "d" * 40}
    rebound["consumer_rebind_provenance"] = {
        "nonidentity_scenario_payload_unchanged": True,
        "source": {
            "path": str(path.resolve()),
            "bytes": path.stat().st_size,
            "sha256": mod._sha256(path),
        },
    }
    rebound_path = tmp_path / "rebound.json"
    mod._write_json_exclusive(rebound_path, rebound)
    loaded = mod._load_scenario(
        rebound_path,
        expected_source={"commit": "c" * 40, "tree": "d" * 40},
    )
    assert loaded["source_binding"]["commit"] == "c" * 40
    loaded["view"]["scope_key"] = "changed"
    rebound_path.write_text(json.dumps(loaded), encoding="utf-8")
    with pytest.raises(mod.SamplingError, match="non-identity"):
        mod._load_scenario(
            rebound_path,
            expected_source={"commit": "c" * 40, "tree": "d" * 40},
        )


def test_desktop_filter_uses_first_non_empty_value_in_current_row_order():
    mod = _module()

    class FakeGridModel:
        current_rows = [
            SimpleNamespace(cells={"payee": ""}),
            SimpleNamespace(cells={"payee": "Vendor B"}),
            SimpleNamespace(cells={"payee": "Vendor C"}),
        ]

        @staticmethod
        def rows():
            return FakeGridModel.current_rows

    class FakeGrid:
        @staticmethod
        def grid_model():
            return FakeGridModel()

    class FakeWindow:
        _v2_dyn_grid = FakeGrid()
        _v2_grid_header_sorts = {"payee": "asc"}
        _v2_grid_header_filters = {}

        @staticmethod
        def _v2_apply_header_filters():
            return None

    desktop = mod._DesktopHarness.__new__(mod._DesktopHarness)
    desktop.window = FakeWindow()
    desktop.app = SimpleNamespace(processEvents=lambda: None)

    elapsed_ms = desktop.apply_filter("payee")

    assert elapsed_ms >= 0
    assert desktop.window._v2_grid_header_sorts == {}
    assert desktop.window._v2_grid_header_filters["payee"].text_query == "Vend"

    FakeGridModel.current_rows = [SimpleNamespace(cells={"payee": ""})]
    with pytest.raises(mod.SamplingError, match="no non-empty sample: payee"):
        desktop.apply_filter("payee")


def test_desktop_empty_capture_does_not_relax_listener_publication_rows(monkeypatch):
    mod = _module()
    scope = SimpleNamespace(
        account_id="account-a",
        org_id="local",
        project_id="S0014",
        view_key="flow",
        project_ids=("S0014",),
    )
    initial = SimpleNamespace(
        scope=scope,
        event_sequence=10,
        revision="flow:10",
        content_hash="a" * 64,
    )
    published = SimpleNamespace(
        scope=scope,
        event_sequence=11,
        revision="flow:11",
        content_hash="b" * 64,
    )
    restored = SimpleNamespace(
        scope=scope,
        event_sequence=12,
        revision="flow:12",
        content_hash="c" * 64,
    )

    class Worker:
        def __init__(self, generation, running):
            self._generation = generation
            self._scope = scope
            self.running = running

        def isRunning(self):
            return self.running

    generation_one = Worker(1, False)
    generation_two = Worker(2, True)
    listener = Worker(1, True)
    listener.admission_event = threading.Event()
    listener.admission_event.set()

    class AuthorityState:
        current_generation = 1

        def is_current(self, _scope, generation):
            return generation == self.current_generation

    class GridModel:
        current_rows = []

        @staticmethod
        def rows():
            return GridModel.current_rows

    class Grid:
        @staticmethod
        def grid_model():
            return GridModel()

    class Window:
        _v2_cloud_snapshot = initial
        _v2_cloud_snapshot_worker = generation_one
        _v2_cloud_change_worker = listener
        _v2_cloud_change_scope = scope
        _v2_cloud_change_generation = 1
        _v2_cloud_authority_state = AuthorityState()
        _v2_cloud_publication_error = ""
        _v2_dyn_grid = Grid()

        @staticmethod
        def _v2_request_authoritative_view(_mode=None):
            return True

    class App:
        calls = 0

        def processEvents(self):
            self.calls += 1
            if self.calls == 3:
                Window._v2_cloud_authority_state.current_generation = 2
                Window._v2_cloud_snapshot_worker = generation_two
            elif self.calls == 4:
                generation_two.running = False
                Window._v2_cloud_snapshot = published
                GridModel.current_rows = [SimpleNamespace(cells={"row_id": "row-1"})]
            elif self.calls == 5:
                Window._v2_cloud_snapshot = restored
                GridModel.current_rows = []

    desktop = mod._DesktopHarness.__new__(mod._DesktopHarness)
    desktop.window = Window()
    desktop.app = App()
    desktop.timeout_seconds = 0.2
    button = object()
    desktop.window._v2_home_view_buttons = {"flow": button}
    from PyQt6.QtTest import QTest

    from costflow.views.grid_columns import ViewMode

    monkeypatch.setattr(
        QTest,
        "mouseClick",
        lambda candidate, _mouse_button: (
            setattr(desktop.window, "_v2_view_mode", ViewMode.FLOW) if candidate is button else None
        ),
    )

    feedback_ms, empty_elapsed_ms = desktop.load_view("flow")
    previous = desktop.capture_authoritative_publication("flow")
    elapsed_ms = desktop.wait_for_listener_publication(
        "flow",
        previous=previous,
        minimum_event_sequence=11,
        require_content_change=True,
    )
    after_main = desktop.capture_authoritative_publication("flow")
    with pytest.raises(
        mod.SamplingError,
        match="authoritative publication has no rows",
    ):
        desktop.wait_for_listener_publication(
            "flow",
            previous=after_main,
            minimum_event_sequence=12,
            require_content_change=True,
        )
    restore_ms = desktop.wait_for_listener_publication(
        "flow",
        previous=after_main,
        minimum_event_sequence=12,
        require_content_change=True,
        allow_empty=True,
    )

    assert previous["event_sequence"] == 10
    assert previous["content_hash"] == "a" * 64
    assert previous["published_row_count"] == 0
    assert feedback_ms >= 0
    assert empty_elapsed_ms >= 0
    assert elapsed_ms >= 0
    assert after_main["published_row_count"] == 1
    assert restore_ms >= 0
    assert desktop.app.calls >= 6
    assert desktop.window._v2_cloud_snapshot is restored

    epoch_published = SimpleNamespace(
        scope=scope,
        event_sequence=13,
        revision="flow:13",
        content_hash="d" * 64,
    )
    stale_worker = Worker(2, False)
    current_listener = Worker(3, True)
    Window._v2_cloud_snapshot = restored
    Window._v2_cloud_snapshot_worker = stale_worker
    Window._v2_cloud_change_worker = current_listener
    Window._v2_cloud_change_scope = scope
    Window._v2_cloud_change_generation = 3
    Window._v2_cloud_authority_state.current_generation = 3
    Window._v2_cloud_loading_scope = None
    Window._v2_cloud_publication_error = (
        "Cloud data unavailable; local fallback disabled: "
        "cloud authority changed while the snapshot was loading"
    )
    GridModel.current_rows = []

    class EpochApp:
        calls = 0

        def processEvents(self):
            self.calls += 1
            if self.calls == 3:
                Window._v2_cloud_snapshot = epoch_published
                Window._v2_cloud_publication_error = ""
                GridModel.current_rows = [SimpleNamespace(cells={"row_id": "row-1"})]

    desktop.app = EpochApp()
    epoch_elapsed_ms = desktop.wait_for_listener_publication(
        "flow",
        previous={
            "scope": desktop._publication_marker(restored)["scope"],
            "view_key": "flow",
            "event_sequence": 12,
            "revision": "flow:12",
            "content_hash": "c" * 64,
        },
        minimum_event_sequence=13,
        require_content_change=True,
    )
    assert epoch_elapsed_ms >= 0

    Window._v2_cloud_snapshot = restored
    Window._v2_cloud_snapshot_worker = stale_worker
    Window._v2_cloud_change_worker = Worker(3, False)
    Window._v2_cloud_publication_error = (
        "Cloud data unavailable; local fallback disabled: "
        "cloud authority changed while the snapshot was loading"
    )
    GridModel.current_rows = []
    desktop.app = SimpleNamespace(processEvents=lambda: None)
    with pytest.raises(
        mod.SamplingError,
        match="current cloud snapshot failed to publish",
    ):
        desktop.wait_for_listener_publication(
            "flow",
            previous={
                "scope": desktop._publication_marker(restored)["scope"],
                "view_key": "flow",
                "event_sequence": 12,
                "revision": "flow:12",
                "content_hash": "c" * 64,
            },
            minimum_event_sequence=13,
            require_content_change=True,
        )


def test_desktop_load_view_waits_for_current_listener_http_admission(monkeypatch):
    mod = _module()
    scope = SimpleNamespace(
        account_id="account-a",
        org_id="local",
        project_id="S0014",
        view_key="flow",
        project_ids=(),
    )
    snapshot = SimpleNamespace(
        scope=scope,
        event_sequence=10,
        revision="flow:10",
        content_hash="a" * 64,
    )

    class Worker:
        def __init__(self, generation, *, admitted, running=True):
            self._generation = generation
            self._scope = scope
            self.admission_event = threading.Event()
            if admitted:
                self.admission_event.set()
            self.running = running

        def isRunning(self):
            return self.running

    stale = Worker(1, admitted=True)
    current = Worker(2, admitted=False)

    class GridModel:
        @staticmethod
        def rows():
            return []

    class Grid:
        @staticmethod
        def grid_model():
            return GridModel()

    class Window:
        _v2_cloud_snapshot = snapshot
        _v2_cloud_snapshot_worker = Worker(1, admitted=False, running=False)
        _v2_cloud_change_worker = stale
        _v2_cloud_change_scope = scope
        _v2_cloud_change_generation = 2
        _v2_dyn_grid = Grid()

        @staticmethod
        def _v2_request_authoritative_view(_mode=None):
            return True

    class App:
        calls = 0
        events = []

        def processEvents(self):
            self.calls += 1
            self.events.append("publication_wait_event")
            if self.calls == 2:
                Window._v2_cloud_change_worker = current
            elif self.calls == 4:
                current.admission_event.set()

    class GapSampler:
        events = App.events

        @classmethod
        def record_duration(cls, *, sample_class, stage, duration_ms):
            assert duration_ms >= 0
            cls.events.append(f"sample:{sample_class}:{stage}")

        @classmethod
        def resume(cls, *, sample_class, stage):
            cls.events.append(f"resume:{sample_class}:{stage}")

        @classmethod
        def pause(cls):
            cls.events.append("pause")

    desktop = mod._DesktopHarness.__new__(mod._DesktopHarness)
    desktop.window = Window()
    desktop.app = App()
    desktop.timeout_seconds = 0.2
    button = object()
    desktop.window._v2_home_view_buttons = {"flow": button}
    from PyQt6.QtTest import QTest

    from costflow.views.grid_columns import ViewMode

    monkeypatch.setattr(
        QTest,
        "mouseClick",
        lambda candidate, _mouse_button: (
            setattr(desktop.window, "_v2_view_mode", ViewMode.FLOW) if candidate is button else None
        ),
    )

    _feedback_ms, elapsed_ms = desktop.load_view(
        "flow",
        gap_sampler=GapSampler(),
        direct_stage="flow_request_feedback",
        publication_stage="flow_publication",
    )

    assert elapsed_ms >= 0
    assert desktop.app.calls >= 4
    assert Window._v2_cloud_change_worker is current
    assert current.admission_event.is_set()
    direct_index = App.events.index("sample:direct_user_operation:flow_request_feedback")
    publication_index = App.events.index("resume:cold_async_publication:flow_publication")
    assert direct_index < publication_index
    assert "publication_wait_event" in App.events[:direct_index]
    assert "publication_wait_event" in App.events[publication_index + 1 : -1]
    assert App.events[-1] == "pause"


def test_desktop_listener_admission_failure_is_bounded(monkeypatch):
    mod = _module()
    scope = SimpleNamespace(
        account_id="account-a",
        org_id="local",
        project_id="S0014",
        view_key="flow",
        project_ids=(),
    )
    snapshot = SimpleNamespace(
        scope=scope,
        event_sequence=10,
        revision="flow:10",
        content_hash="a" * 64,
    )
    listener = SimpleNamespace(
        _generation=1,
        _scope=scope,
        admission_event=threading.Event(),
        isRunning=lambda: False,
    )
    window = SimpleNamespace(
        _v2_cloud_snapshot=snapshot,
        _v2_cloud_snapshot_worker=SimpleNamespace(isRunning=lambda: False),
        _v2_cloud_change_worker=listener,
        _v2_cloud_change_scope=scope,
        _v2_cloud_change_generation=1,
        _v2_dyn_grid=SimpleNamespace(grid_model=lambda: SimpleNamespace(rows=lambda: [])),
        _v2_request_authoritative_view=lambda _mode=None: True,
    )
    desktop = mod._DesktopHarness.__new__(mod._DesktopHarness)
    desktop.window = window
    desktop.app = SimpleNamespace(processEvents=lambda: None)
    desktop.timeout_seconds = 0.05
    button = object()
    desktop.window._v2_home_view_buttons = {"flow": button}
    from PyQt6.QtTest import QTest

    from costflow.views.grid_columns import ViewMode

    monkeypatch.setattr(
        QTest,
        "mouseClick",
        lambda candidate, _mouse_button: (
            setattr(desktop.window, "_v2_view_mode", ViewMode.FLOW) if candidate is button else None
        ),
    )

    with pytest.raises(mod.SamplingError, match="listener stopped before HTTP admission"):
        desktop.load_view("flow")


def test_desktop_cache_cleanup_waits_for_runtime_qt_executor_and_clients():
    mod = _module()
    lifecycle = []
    released = {"qt": False, "executor": False, "clients": False}

    class Worker:
        running = True

        def isRunning(self):
            return self.running

    worker = Worker()

    class FakeWindow:
        def __init__(self):
            self._v2_cloud_runtime = object()
            self._v2_close_retry_scheduled = True
            self._v2_close_pending_workers = (worker,)
            self.visible = True
            self.deleted_while_running = False

        def close(self):
            lifecycle.append("window.close")
            return False

        def isVisible(self):
            return self.visible

        def deleteLater(self):
            lifecycle.append("window.deleteLater")
            self.deleted_while_running = worker.isRunning()

    window = FakeWindow()

    class LockedTemporaryDirectory:
        def cleanup(self):
            lifecycle.append("temporary.cleanup")
            if (
                window._v2_cloud_runtime is not None
                or window.visible
                or window._v2_close_retry_scheduled
                or worker.isRunning()
                or window.deleted_while_running
                or not all(released.values())
            ):
                raise PermissionError(32, "cache.sqlite is still in use")

    class App:
        calls = 0

        def processEvents(self):
            self.calls += 1
            lifecycle.append("qt.processEvents")
            if self.calls == 2:
                worker.running = False
                window._v2_close_pending_workers = ()
                window._v2_close_retry_scheduled = False
                window.visible = False

    desktop = mod._DesktopHarness.__new__(mod._DesktopHarness)
    desktop.window = window
    desktop.app = App()
    desktop.timeout_seconds = 0.2
    desktop._temporary = LockedTemporaryDirectory()

    desktop.close()

    assert window._v2_cloud_runtime is None
    assert desktop._close_diagnostics == {
        "close_accepted": False,
        "visible": False,
        "retry_scheduled": False,
        "pending_worker_count": 0,
        "running_worker_count": 0,
    }
    assert not window.deleted_while_running
    assert "temporary.cleanup" not in lifecycle
    released["qt"] = True
    lifecycle.append("qt.quit")
    released["executor"] = True
    lifecycle.append("executor.shutdown")
    released["clients"] = True
    lifecycle.append("clients.close")

    desktop.cleanup()

    assert lifecycle[-4:] == [
        "qt.quit",
        "executor.shutdown",
        "clients.close",
        "temporary.cleanup",
    ]


def test_live_teardown_preserves_markers_and_cleans_caches_last(monkeypatch):
    mod = _module()
    lifecycle = []
    markers = []
    released = {"desktop": False, "qt": False, "executor": False, "clients": 0}

    class Desktop:
        def __init__(self, name):
            self.name = name
            self.close_attempts = 0

        def close(self):
            self.close_attempts += 1
            lifecycle.append(f"{self.name}.close")
            if self.name == "current" and self.close_attempts == 1:
                raise mod.SamplingError("first desktop close timeout")
            released["desktop"] = True

        def cleanup(self):
            lifecycle.append(f"{self.name}.cleanup")
            if not (
                released["desktop"]
                and released["qt"]
                and released["executor"]
                and released["clients"] == 2
            ):
                raise PermissionError(32, "cache.sqlite is still in use")

    class App:
        @staticmethod
        def processEvents():
            lifecycle.append("qt.processEvents")

        @staticmethod
        def closeAllWindows():
            lifecycle.append("qt.closeAllWindows")

        @staticmethod
        def quit():
            lifecycle.append("qt.quit")
            released["qt"] = True

    class Client:
        @staticmethod
        def close():
            lifecycle.append("client.close")
            released["clients"] += 1

    current = Desktop("current")
    previous = Desktop("previous")
    monkeypatch.setattr(
        mod,
        "_shutdown_executor",
        lambda _executor, **_kwargs: (
            lifecycle.append("executor.shutdown"),
            released.__setitem__("executor", True),
        ),
    )

    with pytest.raises(mod.SamplingError, match="first desktop close timeout"):
        mod._teardown_live_measure(
            stages=SimpleNamespace(mark=markers.append),
            timer=SimpleNamespace(stop=lambda: lifecycle.append("timer.stop")),
            desktop=current,
            desktops=[previous, current],
            app=App(),
            executor=object(),
            clients={"a": Client(), "b": Client()},
        )

    assert markers == [
        "close_start",
        "executor_shutdown_start",
        "executor_shutdown_end",
        "desktop_close_start",
        "desktop_close_end",
        "qt_shutdown_start",
        "qt_shutdown_end",
        "clients_close_start",
        "clients_close_end",
        "desktop_close_retry_start",
        "desktop_close_retry_end",
        "desktop_cache_cleanup_start",
        "desktop_cache_cleanup_end",
        "close_end",
    ]
    assert current.close_attempts == 2
    assert lifecycle[-2:] == ["previous.cleanup", "current.cleanup"]


def test_live_teardown_records_cleanup_failure_without_replacing_primary(monkeypatch):
    mod = _module()
    primary = mod.SamplingError("primary live measurement failed")
    secret = "teardown-secret-never-persist"
    monkeypatch.setattr(
        mod,
        "_shutdown_executor",
        lambda _executor, **_kwargs: (_ for _ in ()).throw(
            mod.SamplingError(f"executor cleanup failed with Bearer {secret}")
        ),
    )

    mod._teardown_live_measure(
        stages=SimpleNamespace(mark=lambda _stage: None),
        timer=SimpleNamespace(stop=lambda: None),
        desktop=None,
        desktops=[],
        app=SimpleNamespace(
            processEvents=lambda: None,
            closeAllWindows=lambda: None,
            quit=lambda: None,
        ),
        executor=object(),
        clients={},
        primary_error=primary,
    )

    [cleanup] = primary.cleanup_failures
    assert cleanup["id"] == "live_measure_cleanup"
    assert cleanup["error_type"] == "SamplingError"
    assert secret not in json.dumps(cleanup)


def test_summarize_samples_uses_nearest_rank_p95_and_preserves_raw_values():
    mod = _module()
    summary = mod._summarize([float(value) for value in range(1, 101)])

    assert summary == {
        "samples_ms": [float(value) for value in range(1, 101)],
        "median_ms": 50.5,
        "p95_ms": 95.0,
        "p99_ms": 99.0,
        "max_ms": 100.0,
    }


def test_phase7s_event_loop_contract_enforces_classes_statistics_and_boundaries():
    mod = _module()
    cold_boundary = [("cold_publication", 50.0)] * 98 + [
        ("cold_publication", 150.0),
        ("cold_publication", 500.0),
    ]
    class_samples = {
        "cold_async_publication": cold_boundary,
        "direct_user_operation": [("filter", 150.0)],
        "startup": [("desktop_construct", 1.0)],
        "login": [("authenticate_and_register", 1.0)],
        "main_interactive": [("desktop_configure", 1.0)],
    }
    boundary = mod.build_event_loop_contract(class_samples)

    assert mod.validate_event_loop_contract(boundary) == []
    assert set(boundary["classes"]) == set(mod.EVENT_LOOP_SAMPLE_CLASSES)
    cold = boundary["classes"]["cold_async_publication"]
    assert (cold["p95_ms"], cold["p99_ms"], cold["max_ms"]) == (
        50.0,
        150.0,
        500.0,
    )
    assert cold["max_sample_stage"] == "cold_publication"
    assert cold["max_sample_class"] == "cold_async_publication"

    for replacement, expected in (
        (
            [("cold_publication", 50.0)] * 94
            + [("cold_publication", 50.001)] * 4
            + [("cold_publication", 150.0), ("cold_publication", 500.0)],
            "p95_ms",
        ),
        (
            [("cold_publication", 50.0)] * 98
            + [("cold_publication", 150.001), ("cold_publication", 500.0)],
            "p99_ms",
        ),
        (
            [("cold_publication", 50.0)] * 98
            + [("cold_publication", 150.0), ("cold_publication", 500.001)],
            "max_ms",
        ),
    ):
        drifted = mod.build_event_loop_contract(
            {**class_samples, "cold_async_publication": replacement}
        )
        assert any(expected in failure for failure in mod.validate_event_loop_contract(drifted))

    direct_drifted = mod.build_event_loop_contract(
        {
            **class_samples,
            "direct_user_operation": [("filter", 150.001)],
        }
    )
    assert any(
        "direct_user_operation.max_ms" in failure
        for failure in mod.validate_event_loop_contract(direct_drifted)
    )


def test_phase7s_event_loop_contract_fails_closed_on_shape_or_stage_drift():
    mod = _module()
    contract = _valid_event_loop_contract(mod)

    missing = json.loads(json.dumps(contract))
    missing["classes"].pop("login")
    assert mod.validate_event_loop_contract(missing)

    extra = json.loads(json.dumps(contract))
    extra["classes"]["collector"] = extra["classes"]["login"]
    assert mod.validate_event_loop_contract(extra)

    for field, value in (
        ("p99_ms", 999.0),
        ("max_ms", 999.0),
        ("max_sample_stage", "wrong-stage"),
        ("max_sample_class", "wrong-class"),
    ):
        drifted = json.loads(json.dumps(contract))
        drifted["classes"]["cold_async_publication"][field] = value
        assert mod.validate_event_loop_contract(drifted)

    forbidden = json.loads(json.dumps(contract))
    forbidden["classes"]["direct_user_operation"]["sample_stages"] = ["direct_http"]
    assert any(
        "non-interactive stage" in failure
        for failure in mod.validate_event_loop_contract(forbidden)
    )


def test_metric_budgets_fail_closed_on_server_confirmation_regression():
    mod = _module()
    metrics = {name: mod._summarize([1.0, 2.0, 3.0]) for name in mod.REQUIRED_METRIC_NAMES}
    metrics["cell_confirm_ms"] = mod._summarize([900.0])

    with pytest.raises(mod.SamplingError, match="cell_confirm_ms"):
        mod._assert_metric_budgets(metrics)


def test_incremental_projection_budget_matches_fixed_plan_contract():
    mod = _module()
    metrics = {name: mod._summarize([1.0] * 20) for name in mod.REQUIRED_METRIC_NAMES}

    metrics["incremental_projection_ms"] = mod._summarize([501.0] * 20)
    with pytest.raises(
        mod.SamplingError,
        match="incremental_projection_ms.p95_ms",
    ):
        mod._assert_metric_budgets(metrics)

    metrics["incremental_projection_ms"] = mod._summarize([1.0] * 19 + [1_001.0])
    with pytest.raises(
        mod.SamplingError,
        match="incremental_projection_ms.max_ms",
    ):
        mod._assert_metric_budgets(metrics)


def test_metric_contract_requires_related_cell_pending_and_hot_view_no_recompute():
    mod = _module()

    assert "cell_pending_ms" in mod.REQUIRED_METRIC_NAMES
    assert "hot_view" in mod.ZERO_RECOMPUTE_EVENTS

    metrics = {name: mod._summarize([1.0]) for name in mod.REQUIRED_METRIC_NAMES}
    metrics["cell_pending_ms"] = mod._summarize([51.0])
    with pytest.raises(mod.SamplingError, match="cell_pending_ms"):
        mod._assert_metric_budgets(metrics)


def test_binding_rehashes_business_evidence_and_verifies_git_identity(
    tmp_path,
    monkeypatch,
):
    mod = _module()
    commit = "1" * 40
    tree = "2" * 40
    binding = {
        "release_version": "2.2.2",
        "commit": commit,
        "tree": tree,
        "source_archive_path": str(tmp_path / "source.tar"),
        "source_archive_sha256": "3" * 64,
        "migration_ledger_hash": "4" * 64,
        "canonical_snapshot_sha256": "5" * 64,
        "fixture_manifest_sha256": "6" * 64,
        "runtime_manifest_sha256": "7" * 64,
        "oracle_profile_hash": "8" * 64,
        "database_fingerprint": "9" * 64,
    }
    business_evidence = {
        "scenario": {"path": "scenario.json", "bytes": 1, "sha256": "a" * 64},
        "gate": {"path": "gate.json", "bytes": 1, "sha256": "b" * 64},
        "producer_inputs": {},
    }
    monkeypatch.setattr(
        mod,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": binding,
            "business_evidence": business_evidence,
            "host_validation": {"producer_files": {}},
        },
    )

    def fake_check_output(command, **_kwargs):
        if command[-1] == "HEAD":
            return commit + "\n"
        if command[-1] == "HEAD^{tree}":
            return tree + "\n"
        if command[1:3] == ["status", "--porcelain"]:
            return ""
        raise AssertionError(f"unexpected git command: {command}")

    monkeypatch.setattr(mod.subprocess, "check_output", fake_check_output)
    verified = mod._verify_binding(
        Namespace(
            business_scenario=tmp_path / "scenario.json",
            business_gate=tmp_path / "gate.json",
            qualification_admission=None,
            samples=1,
        )
    )

    assert verified["binding"] == binding
    assert verified["business_evidence"] == business_evidence


def test_binding_rejects_dirty_checkout_even_when_head_and_tree_match(
    tmp_path,
    monkeypatch,
):
    mod = _module()
    commit = "1" * 40
    tree = "2" * 40
    monkeypatch.setattr(
        mod,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": {"commit": commit, "tree": tree},
            "business_evidence": {},
            "host_validation": {},
        },
    )

    def fake_check_output(command, **_kwargs):
        if command[-1] == "HEAD":
            return commit + "\n"
        if command[-1] == "HEAD^{tree}":
            return tree + "\n"
        if command[1:3] == ["status", "--porcelain"]:
            return " M scripts/phase9_staging_client_performance.py\n"
        raise AssertionError(f"unexpected git command: {command}")

    monkeypatch.setattr(mod.subprocess, "check_output", fake_check_output)

    with pytest.raises(mod.SamplingError, match="clean exact-H checkout"):
        mod._verify_binding(
            Namespace(
                business_scenario=tmp_path / "scenario.json",
                business_gate=tmp_path / "gate.json",
                qualification_admission=None,
                samples=1,
            )
        )


def test_binding_accepts_exact_repo_off_qualification_admission(
    tmp_path,
    monkeypatch,
):
    mod = _module()
    repo = tmp_path / "repo"
    repo.mkdir()
    tracked = repo / "scripts" / "runner.py"
    tracked.parent.mkdir()
    tracked.write_bytes(b"tracked mutable bytes\n")
    diff_bytes = b"diff --git a/scripts/runner.py b/scripts/runner.py\n"
    commit = "1" * 40
    tree = "2" * 40
    admission = tmp_path / "admission.json"
    admission.write_text(
        json.dumps(
            {
                "schema": "costflow.phase7.mutable_admission.v1",
                "ready": True,
                "base_commit": commit,
                "base_tree": tree,
                "files": [
                    {
                        "path": "scripts/runner.py",
                        "bytes": tracked.stat().st_size,
                        "sha256": hashlib.sha256(tracked.read_bytes()).hexdigest(),
                    }
                ],
                "diff_bytes": len(diff_bytes),
                "diff_sha256": hashlib.sha256(diff_bytes).hexdigest(),
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "ROOT", repo)
    monkeypatch.setattr(
        mod,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": {"commit": commit, "tree": tree},
            "business_evidence": {},
            "host_validation": {},
        },
    )

    def fake_check_output(command, **kwargs):
        if command[-1] == "HEAD":
            return commit + "\n"
        if command[-1] == "HEAD^{tree}":
            return tree + "\n"
        if command[1:3] == ["status", "--porcelain"]:
            return " M scripts/runner.py\n"
        if command[1:4] == ["diff", "--binary", "--no-ext-diff"]:
            assert kwargs.get("text") is not True
            return diff_bytes
        raise AssertionError(f"unexpected git command: {command}")

    monkeypatch.setattr(mod.subprocess, "check_output", fake_check_output)

    verified = mod._verify_binding(
        Namespace(
            business_scenario=tmp_path / "scenario.json",
            business_gate=tmp_path / "gate.json",
            qualification_admission=admission,
            samples=1,
        )
    )

    descriptor = verified["qualification_admission"]
    assert descriptor["schema"] == "costflow.phase7.mutable_admission.v1"
    assert descriptor["manifest_sha256"] == hashlib.sha256(admission.read_bytes()).hexdigest()
    assert descriptor["diff_sha256"] == hashlib.sha256(diff_bytes).hexdigest()


def test_binding_rejects_qualification_admission_after_file_drift(
    tmp_path,
    monkeypatch,
):
    mod = _module()
    repo = tmp_path / "repo"
    repo.mkdir()
    tracked = repo / "scripts" / "runner.py"
    tracked.parent.mkdir()
    tracked.write_bytes(b"admitted bytes\n")
    diff_bytes = b"diff --git a/scripts/runner.py b/scripts/runner.py\n"
    commit = "1" * 40
    tree = "2" * 40
    admission = tmp_path / "admission.json"
    admission.write_text(
        json.dumps(
            {
                "schema": "costflow.phase7.mutable_admission.v1",
                "ready": True,
                "base_commit": commit,
                "base_tree": tree,
                "files": [
                    {
                        "path": "scripts/runner.py",
                        "bytes": tracked.stat().st_size,
                        "sha256": hashlib.sha256(tracked.read_bytes()).hexdigest(),
                    }
                ],
                "diff_bytes": len(diff_bytes),
                "diff_sha256": hashlib.sha256(diff_bytes).hexdigest(),
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    tracked.write_bytes(b"drifted bytes\n")
    monkeypatch.setattr(mod, "ROOT", repo)
    monkeypatch.setattr(
        mod,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": {"commit": commit, "tree": tree},
            "business_evidence": {},
            "host_validation": {},
        },
    )

    def fake_check_output(command, **_kwargs):
        if command[-1] == "HEAD":
            return commit + "\n"
        if command[-1] == "HEAD^{tree}":
            return tree + "\n"
        if command[1:3] == ["status", "--porcelain"]:
            return " M scripts/runner.py\n"
        if command[1:4] == ["diff", "--binary", "--no-ext-diff"]:
            return diff_bytes
        raise AssertionError(f"unexpected git command: {command}")

    monkeypatch.setattr(mod.subprocess, "check_output", fake_check_output)

    with pytest.raises(mod.SamplingError, match="file mismatch"):
        mod._verify_binding(
            Namespace(
                business_scenario=tmp_path / "scenario.json",
                business_gate=tmp_path / "gate.json",
                qualification_admission=admission,
                samples=1,
            )
        )


def test_binding_rejects_qualification_admission_for_multiple_samples(
    tmp_path,
    monkeypatch,
):
    mod = _module()
    commit = "1" * 40
    tree = "2" * 40
    monkeypatch.setattr(
        mod,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": {"commit": commit, "tree": tree},
            "business_evidence": {},
            "host_validation": {},
        },
    )

    def fake_check_output(command, **_kwargs):
        if command[-1] == "HEAD":
            return commit + "\n"
        if command[-1] == "HEAD^{tree}":
            return tree + "\n"
        if command[1:3] == ["status", "--porcelain"]:
            return " M scripts/runner.py\n"
        raise AssertionError(f"unexpected git command: {command}")

    monkeypatch.setattr(mod.subprocess, "check_output", fake_check_output)

    with pytest.raises(mod.SamplingError, match="exactly one sample"):
        mod._verify_binding(
            Namespace(
                business_scenario=tmp_path / "scenario.json",
                business_gate=tmp_path / "gate.json",
                qualification_admission=tmp_path / "admission.json",
                samples=2,
            )
        )


def test_zero_recompute_observation_fails_when_full_job_is_created():
    mod = _module()
    before = [{"job_id": "old", "job_type": "rebuild_all"}]
    after = before + [{"job_id": "new", "job_type": "rebuild_all"}]

    with pytest.raises(mod.SamplingError, match="full recompute"):
        mod._assert_no_full_recompute(
            event_name="view_navigation",
            before=before,
            after=after,
            full_job_types={"rebuild_all"},
        )


def test_zero_recompute_observation_fails_when_existing_full_job_transitions():
    mod = _module()
    before = [
        {
            "job_id": "existing-full",
            "job_type": "rebuild_all",
            "status": "queued",
            "output_revision": None,
        }
    ]
    after = [
        {
            "job_id": "existing-full",
            "job_type": "rebuild_all",
            "status": "running",
            "output_revision": None,
        }
    ]

    with pytest.raises(mod.SamplingError, match="transitioned"):
        mod._assert_no_full_recompute(
            event_name="hot_view",
            before=before,
            after=after,
            full_job_types={"rebuild_all"},
        )


def test_incremental_job_contract_requires_allowed_type_and_expected_project_scope():
    mod = _module()
    allowed = {"recalculate_project_rollups"}
    full = {"rebuild_split_rows"}
    valid = [
        {
            "job_id": "incremental-1",
            "job_type": "recalculate_project_rollups",
            "project_ids": ["S0014"],
        }
    ]

    assert (
        mod._validate_incremental_jobs(
            valid,
            allowed_job_types=allowed,
            full_job_types=full,
            expected_project_id="S0014",
        )
        == valid
    )

    for invalid in (
        [{**valid[0], "job_type": "rebuild_split_rows"}],
        [{**valid[0], "job_type": "unexpected_incremental"}],
        [{**valid[0], "project_ids": []}],
        [{**valid[0], "project_ids": ["OTHER"]}],
    ):
        with pytest.raises(mod.SamplingError, match="incremental mutation"):
            mod._validate_incremental_jobs(
                invalid,
                allowed_job_types=allowed,
                full_job_types=full,
                expected_project_id="S0014",
            )


def test_machine_payload_binds_external_identity_and_contains_required_event_metrics():
    mod = _module()
    metrics = {name: mod._summarize([1.0, 2.0, 3.0]) for name in mod.REQUIRED_METRIC_NAMES}
    business_evidence = {
        "scenario": {"path": "scenario.json", "bytes": 1, "sha256": "6" * 64},
        "gate": {"path": "gate.json", "bytes": 1, "sha256": "7" * 64},
        "producer_inputs": {},
    }
    payload = mod._machine_payload(
        binding={
            "commit": "1" * 40,
            "tree": "2" * 40,
            "source_archive_sha256": "3" * 64,
        },
        business_evidence=business_evidence,
        sessions=[
            {"label": "A", "account_hash": "4" * 64},
            {"label": "B", "account_hash": "5" * 64},
        ],
        networks={"normal": {}, "weak": {}},
        scenario_sha256="6" * 64,
        observations={
            name: {
                "full_recompute_jobs_created": 0,
                "full_recompute_jobs_transitioned": 0,
            }
            for name in mod.ZERO_RECOMPUTE_EVENTS
        },
        metrics=metrics,
        ui_gap=_valid_event_loop_contract(mod),
        tool_identity={"script_sha256": "7" * 64},
        qualification_admission={
            "schema": "costflow.phase7.mutable_admission.v1",
            "manifest_sha256": "8" * 64,
            "diff_sha256": "9" * 64,
        },
    )

    assert payload["ready"] is True
    assert payload["binding"]["commit"] == "1" * 40
    assert payload["business_evidence"] == business_evidence
    assert set(payload["metrics"]) == set(mod.REQUIRED_METRIC_NAMES)
    assert set(payload["observations"]) == set(mod.ZERO_RECOMPUTE_EVENTS)
    assert set(payload["ui_event_loop_gap"]["classes"]) == set(mod.EVENT_LOOP_SAMPLE_CLASSES)
    assert payload["qualification_admission"]["diff_sha256"] == "9" * 64
    assert "token" not in json.dumps(payload).lower()


def test_raw_qt_client_validator_rechecks_metrics_networks_and_zero_recompute():
    mod = _module()
    binding = {
        "release_version": "2.2.2",
        "commit": "1" * 40,
        "tree": "2" * 40,
        "source_archive_path": "C:/tmp/source.tar",
        "source_archive_sha256": "3" * 64,
        "migration_ledger_hash": "4" * 64,
        "canonical_snapshot_sha256": "5" * 64,
        "fixture_manifest_sha256": "6" * 64,
        "runtime_manifest_sha256": "7" * 64,
        "oracle_profile_hash": "8" * 64,
        "database_fingerprint": "9" * 64,
    }
    business_evidence = {
        "scenario": {"path": "scenario.json", "bytes": 1, "sha256": "a" * 64},
        "gate": {"path": "gate.json", "bytes": 1, "sha256": "b" * 64},
        "producer_inputs": {},
    }
    metrics = {name: mod._summarize([1.0, 2.0, 3.0]) for name in mod.REQUIRED_METRIC_NAMES}
    network_base = {
        "artifact_sha256": "c" * 64,
        "tool": {
            "name": "shaper",
            "version": "1",
            "binary_sha256": "d" * 64,
        },
        "proxy_identity_sha256": "e" * 64,
        "business_endpoint_sha256": "f" * 64,
        "admin_endpoint_sha256": "1" * 64,
    }
    payload = {
        "schema_version": "costflow.staging_client_performance.v1",
        "ready": True,
        "claim_scope": "live_staging_client_runtime",
        "binding": binding,
        "business_evidence": business_evidence,
        "sessions": [
            {
                "label": "A",
                "account_hash": "2" * 64,
                "session_hash": "3" * 64,
                "scope_hash": "4" * 64,
            },
            {
                "label": "B",
                "account_hash": "5" * 64,
                "session_hash": "6" * 64,
                "scope_hash": "7" * 64,
            },
        ],
        "network_profiles": {
            "normal": {
                **network_base,
                "bandwidth_mbps": 10.0,
                "rtt_ms": 50.0,
            },
            "weak": {
                **network_base,
                "bandwidth_mbps": 3.0,
                "rtt_ms": 150.0,
            },
        },
        "scenario_sha256": "8" * 64,
        "observations": {
            name: {
                "full_recompute_jobs_created": 0,
                "full_recompute_jobs_transitioned": 0,
            }
            for name in mod.ZERO_RECOMPUTE_EVENTS
        },
        "metrics": metrics,
        "ui_event_loop_gap": _valid_event_loop_contract(mod),
        "tool_identity": {
            "script_sha256": "9" * 64,
            "python_executable_sha256": "a" * 64,
            "python_version": "3.13",
            "platform": "Windows",
            "processor_count": 4,
        },
    }

    assert (
        mod.validate_client_performance_evidence(
            payload,
            expected_binding=binding,
            expected_business_evidence=business_evidence,
        )
        == []
    )

    payload["metrics"]["cell_confirm_ms"]["max_ms"] = 801.0
    failures = mod.validate_client_performance_evidence(
        payload,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert any("cell_confirm_ms.max_ms" in item for item in failures)

    payload["metrics"]["cell_confirm_ms"]["max_ms"] = 3.0
    payload["observations"]["sort"]["full_recompute_jobs_created"] = 1
    failures = mod.validate_client_performance_evidence(
        payload,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert "Qt client includes a forbidden full recompute" in failures

    payload["observations"]["sort"]["full_recompute_jobs_created"] = 0
    payload["ui_event_loop_gap"]["classes"]["cold_async_publication"]["p99_ms"] = 999.0
    failures = mod.validate_client_performance_evidence(
        payload,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert any("event-loop" in failure for failure in failures)
