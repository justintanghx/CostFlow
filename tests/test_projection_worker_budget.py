"""Bound CPU work without blocking lease/cancellation control on the loop."""

import asyncio
import json
import time
from threading import Event

import psutil
import pytest

from business_api import flow_leaf_projection
from business_api.compute_projection_jobs import _compute_worker_concurrency


def test_worker_and_leaf_share_the_machine_budget(monkeypatch):
    monkeypatch.setenv("BUSINESS_COMPUTE_CONCURRENCY", "99")
    monkeypatch.setenv("COSTFLOW_PROJECTION_WORKERS", "99")
    assert _compute_worker_concurrency() == 2
    assert flow_leaf_projection._projection_worker_count(40_000) == 1


def test_recognition_chunk_yields_and_cancellation_drains_owned_thread(monkeypatch):
    entered, release, completed = Event(), Event(), Event()

    def slow_chunk(payload):
        entered.set()
        assert release.wait(3)
        completed.set()
        return payload

    monkeypatch.setattr(flow_leaf_projection, "_project_automatic_chunk", slow_chunk)

    async def scenario():
        task = asyncio.create_task(flow_leaf_projection._run_inline_projection_chunk({"row": 1}))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            task.cancel()
            await asyncio.sleep(0.01)
            assert not task.done(), "Cancellation must not abandon a live recognition thread"
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert completed.is_set()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_actual_single_worker_batch_allows_another_project_to_progress(monkeypatch):
    entered, release = Event(), Event()

    def chunk(_payload):
        entered.set()
        assert release.wait(2), "The event loop must be able to run the other project"
        return {0: []}

    monkeypatch.setattr(flow_leaf_projection, "_project_automatic_chunk", chunk)

    async def scenario():
        async def other_project():
            while not entered.is_set():
                await asyncio.sleep(0)
            release.set()

        work = flow_leaf_projection._automatic_projection_batches(
            [(0, {})], project_rows=[], cost_code_rows=[], vendor_rows=[], contract_rows=[],
            project_identities={}, output_revision=1,
            sequential_engine=object(), sequential_vendor_resolver=object(),
        )
        result, _ = await asyncio.wait_for(asyncio.gather(work, other_project()), 1)
        assert result == ({0: []}, ())

    try:
        asyncio.run(scenario())
    finally:
        release.set()


@pytest.mark.gate_b
def test_forty_thousand_real_recognitions_keep_two_tasks_responsive():
    """Finite real SplitEngine measurement; this is not a production SLA."""
    projects = [{"project_id": f"P{i}", "project_number": f"P{i}", "project_name": f"Project {i}", "raw_json": {}}
                for i in (1, 2)]
    codes = [{"code": "01-01-0010", "description": "Labor", "level": 3}]
    vendors = [{"vendor_id": "V1", "vendor_name": "Recipient"}]
    _, identities = flow_leaf_projection._project_recognition_authority_from_rows(projects)
    progress = [{}, {}]

    async def scenario():
        before = time.perf_counter()
        process = psutil.Process()
        rss, intervals, previous = [], [], before
        finished = asyncio.Event()
        overlapped_progress = False

        async def observe():
            nonlocal previous, overlapped_progress
            while not finished.is_set():
                now = time.perf_counter()
                intervals.append(now - previous)
                previous = now
                rss.append(process.memory_info().rss)
                if all(0 < state.get("current", 0) < 20_000 for state in progress):
                    overlapped_progress = True
                await asyncio.sleep(0.01)

        async def recognize(index):
            sources = [(n, {"source_key": "ramp" if n % 4 == 0 else "speed_lark",
                            "record_key": f"measurement-{index}-{n}", "amount": "10", "payee": "Recipient",
                            "desc_project": f"Project {index + 1}", "sw_project_addr": f"Project {index + 1}",
                            "sw_cost_code": "01-01-0010", "desc_cost_code": "01-01-0010"})
                       for n in range(20_000)]
            rows, copies = await flow_leaf_projection._automatic_projection_batches(
                sources, project_rows=projects, cost_code_rows=codes, vendor_rows=vendors, contract_rows=[],
                project_identities=identities, output_revision=index + 1, sequential_engine=None,
                sequential_vendor_resolver=None, progress_state=progress[index],
            )
            assert not copies and len(rows) == 20_000
            leaves = [row for record in rows.values() for row in record]
            assert len(leaves) == 20_000
            assert sum(row.split_amount for row in leaves) == 200_000
            assert {row.recognized_project_id for row in leaves} == {f"P{index + 1}"}
            assert {row.recognized_cost_code for row in leaves} == {"01-01-0010"}
            return len(leaves)

        observer = asyncio.create_task(observe())
        try:
            async with asyncio.timeout(120):
                assert await asyncio.gather(recognize(0), recognize(1)) == [20_000, 20_000]
        finally:
            finished.set()
            await observer
            print("RECOGNITION_MEASUREMENT " + json.dumps({
                "records": 40_000, "ramp_records": 10_000, "tasks": 2, "split_processes": 0,
                "elapsed_seconds": round(time.perf_counter() - before, 3),
                "peak_python_rss_bytes": max(rss), "observer_samples": len(intervals),
                "max_observer_interval_seconds": round(max(intervals), 3),
                "both_tasks_made_progress": overlapped_progress,
            }, sort_keys=True))
        assert overlapped_progress and len(intervals) >= 10

    asyncio.run(scenario())
