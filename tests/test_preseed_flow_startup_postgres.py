"""Opt-in fresh-process seed experiment using the retained unified GUI entry."""
import json
import multiprocessing
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_v2_performance_baseline_postgres import (
    _runtime,
    _seed_process,
    _server_process,
    _worker_process,
)

postgres_dsn = _postgres_dsn
pytestmark = [
    pytest.mark.performance_experiment,
    pytest.mark.skipif(os.environ.get("COSTFLOW_RUN_PRESEED_BASELINE") != "1",
                       reason="explicit local preseed startup experiment only"),
]


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_fresh_process_preseed_startup(postgres_dsn, tmp_path, monkeypatch):
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    count = int(os.environ.get("COSTFLOW_BASELINE_ROWS", "40000"))
    projects = int(os.environ.get("COSTFLOW_BASELINE_PROJECTS", "438"))
    repeats = int(os.environ.get("COSTFLOW_PRESEED_REPEATS", "3"))
    cache_repair_only = os.environ.get("COSTFLOW_PRESEED_CACHE_REPAIR_ONLY") == "1"
    deadline = datetime.fromisoformat(os.environ["COSTFLOW_BASELINE_STOP_UTC"])
    assert os.environ["COSTFLOW_TEST_POSTGRES_TARGET"] == "shadow"
    assert count > 200 and 1 <= projects <= 438
    for key, value in {"BUSINESS_PROJECT_PUBLICATION_MODE": "deferred_v1", "BUSINESS_SCALAR_EDIT_MODE": "atomic_v1",
                       "BUSINESS_SOURCE_FLOW_DELTAS": "1", "BUSINESS_COMPUTE_CONCURRENCY": "2"}.items():
        monkeypatch.setenv(key, value)
    context = multiprocessing.get_context("spawn")
    children, stops = [], []
    report = {"rows": count, "projects": projects, "runs": [], "phase": "database_seed"}
    config_path, report_path = tmp_path / "prepared.json", tmp_path / "preseed.json"

    def checkpoint():
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    def launch(target, args):
        process = context.Process(target=target, args=args)
        process.start()
        children.append(process)
        return process

    def receive(pipe, seconds):
        assert pipe.poll(seconds), "prepared environment did not reach its terminal"
        result = pipe.recv()
        assert "error" not in result, result
        pipe.close()
        return result

    def run_gui(name, *, seed_path=None, paths="load", require_pass=True):
        assert datetime.now(UTC) < deadline
        env = dict(os.environ, COSTFLOW_RUN_V2_BASELINE="1", COSTFLOW_BASELINE_PREPARED_INPUT=str(config_path),
                   COSTFLOW_BASELINE_DETAIL="0", COSTFLOW_BASELINE_CLIENT_DETAIL="0", COSTFLOW_BASELINE_QT_LOOP="1",
                   COSTFLOW_BASELINE_EDITS="1", COSTFLOW_BASELINE_PATHS=paths,
                   COSTFLOW_BASELINE_VERIFY_COLD="1" if cache_repair_only else os.environ.get("COSTFLOW_BASELINE_VERIFY_COLD", "0"), COSTFLOW_BASELINE_GUI_LEGACY_REF="",
                   COSTFLOW_BASELINE_CACHE_INPUT=str(seed_path) if seed_path else "")
        output = tmp_path / name
        assert not output.exists()
        began = time.perf_counter()
        print(f"START {name} {datetime.now(UTC).isoformat()}", flush=True)
        with (tmp_path / (name + ".log")).open("w", encoding="utf-8") as log:
            result = subprocess.run([sys.executable, "-m", "pytest", "-q",
                "tests/test_v2_performance_baseline_postgres.py::test_unified_flow_edit_source_authoritative_baseline[086_production_occ]",
                "--basetemp", str(output), "--junitxml", str(tmp_path / (name + ".xml"))],
                env=env, stdout=log, stderr=subprocess.STDOUT, timeout=min(1200, (deadline-datetime.now(UTC)).total_seconds()),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        reports = sorted({path.resolve() for path in output.glob("*/baseline.json")})
        assert len(reports) == 1, (name, result.returncode)
        value = json.loads(reports[0].read_text(encoding="utf-8"))
        item = {"name": name, "exit_code": result.returncode, "report": str(reports[0]),
                "process_wall_ms": (time.perf_counter()-began)*1000, "pid": value.get("pid"),
                "seed_present": bool(seed_path), "complete": value.get("complete"),
                "path_status": value["path_status"], "failure": value.get("failure")}
        report["runs"].append(item)
        checkpoint()
        print(f"END {name} exit={result.returncode} complete={value.get('complete', {}).get('login_to_queryable_ms')}", flush=True)
        if require_pass:
            assert result.returncode == 0, item
        return value

    try:
        parent, child = context.Pipe(duplex=False)
        began = time.perf_counter()
        seed_process = launch(_seed_process, (postgres_dsn, child, count, projects, True))
        child.close()
        seeded = receive(parent, 900)
        seed_process.join(10)
        assert seed_process.exitcode == 0
        report["database_seed_ms"] = (time.perf_counter()-began)*1000
        scoped = conninfo_to_dict(postgres_dsn)
        assert scoped["host"] == "127.0.0.1" and scoped["port"] == "55439" and scoped["dbname"] == "costflow_shadow"
        with psycopg.connect(make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=scoped["options"])) as conn:
            schema = conn.execute("select current_schema()").fetchone()[0]
            assert schema.startswith("costflow_lane_a_")
            for (table,) in conn.execute("select tablename from pg_tables where schemaname=%s", (schema,)).fetchall():
                conn.execute(sql.SQL("analyze {}.{}").format(sql.Identifier(schema), sql.Identifier(table)))
        stop = context.Event()
        stops.append(stop)
        parent, child = context.Pipe(duplex=False)
        server_log = str(tmp_path / "server.jsonl")
        launch(_server_process, (postgres_dsn, child, stop, server_log))
        child.close()
        server = receive(parent, 30)
        worker_stop = context.Event()
        stops.append(worker_stop)
        launch(_worker_process, (postgres_dsn, worker_stop, str(tmp_path / "worker.jsonl")))
        prepared = {"dsn": postgres_dsn, "seed": seeded, "server": server, "server_log": server_log}
        config_path.write_text(json.dumps(prepared), encoding="utf-8")
        report["phase"] = "prepare_local_seed"
        first = run_gui("prepare-cold")
        seed_path = Path(first["primary_cache"])
        assert seed_path.is_file()
        report["local_seed"] = {"path": str(seed_path), "bytes": seed_path.stat().st_size,
            "preparing_gui_ms": first["complete"]["login_to_queryable_ms"],
            "process_exited": True, "windows_user_bound_DPAPI": True}
        prepared["expected_target"] = {"root": first["complete"]["root"],
            "sequence": first["complete"]["event_sequence"], "context_hash": first["complete"]["context_hash"]}
        config_path.write_text(json.dumps(prepared), encoding="utf-8")
        report["phase"] = "equal_version"
        for number in range(repeats):
            run_gui(f"equal-{number+1}", seed_path=seed_path)
            if number < 2:
                run_gui(f"empty-warm-{number+1}")
        if cache_repair_only:
            # Existing controls already contain note 0 / amount 101.25.
            # Continue with different values so both GUI edits are real changes.
            prepared["edit_number_start"] = 1
            config_path.write_text(json.dumps(prepared), encoding="utf-8")
            run_gui("cache-edit", seed_path=seed_path, paths="load,edit")
            report["source_status"] = "not_repeated_existing_413_failure"
            report["phase"] = "finished"
            checkpoint()
            return
        report["phase"] = "source_200"
        source = run_gui("source-200", seed_path=seed_path, paths="load,source", require_pass=False)
        report["source_status"] = source["path_status"]["source"]
        checkpoint()
        if source["path_status"]["source"] == "correctness_passed":
            prepared["expected_target"] = {key: source["source"][key] for key in ("root", "sequence", "context_hash")}
            prepared["expected_source_extra"] = 200
            config_path.write_text(json.dumps(prepared), encoding="utf-8")
            report["phase"] = "source_stale_seed"
            for number in range(repeats):
                run_gui(f"source-stale-{number+1}", seed_path=seed_path)
        elif os.environ.get("COSTFLOW_PRESEED_EDIT_DIAGNOSTIC") == "1":
            from costflow.services.cloud_runtime import CloudScope, MutationCommand
            from costflow.services.flow_bucket_hash import _hash

            with psycopg.connect(postgres_dsn) as conn:
                assert conn.execute("select count(*) from source_transactions where amount='100.25'").fetchone()[0] == count
            report["phase"] = "ordinary_edit_diagnostic_200_not_source"
            editor = _runtime(server["url"], "baseline-a", tmp_path / "diagnostic-editor.sqlite")
            editor._adapter._client.headers["x-costflow-baseline-detail"] = "0"
            scope = CloudScope("baseline-a", "local", "__org__", "flow")
            expected, affected, samples = {}, set(), []
            try:
                initial = editor.load_authoritative_snapshot(scope)
                assert initial.manifest.content_hash == first["complete"]["root"]
                chosen = sorted((row for row in initial.payload["rows"] if row.get("record_key", "") < "baseline:00200"),
                                key=lambda row: row["record_key"])
                assert len(chosen) == 200
                for index, row in enumerate(chosen):
                    assert datetime.now(UTC) < deadline
                    route = row["field_mutations"]["remark"]
                    affected.add(route["payload"]["project_id"])
                    value = f"Offline diagnostic note {index:03d}"
                    identity = uuid.uuid4().hex
                    command = MutationCommand(operation=route["operation"], entity_type=route["entity_type"],
                        entity_id=route["entity_id"], field_key="remark", expected_revision=route["expected_revision"],
                        revision_scope=route.get("revision_scope", "row"), payload={**route["payload"], "new_value": value},
                        idempotency_key=identity, client_mutation_id=identity)
                    began = time.perf_counter()
                    result = editor.submit_mutation(command, expected_user_id="baseline-a")
                    assert result.flow_display_deltas
                    expected[row["record_key"]] = value
                    samples.append({"row": row["record_key"], "ms": (time.perf_counter()-began)*1000})
                    if (index+1) % 20 == 0:
                        print(f"ORDINARY DIAGNOSTIC {index+1}/200", flush=True)
                        report["diagnostic_edits"] = samples
                        checkpoint()
                assert len(affected) <= 20
                prepared["expected_remarks"] = expected
                # Bind the target before any measured startup and independently
                # compare the final incrementally verified state with cold data.
                cold = _runtime(server["url"], "baseline-a", tmp_path / "diagnostic-target.sqlite")
                cold._adapter._client.headers["x-costflow-baseline-detail"] = "0"
                try:
                    target = cold.load_authoritative_snapshot(scope)
                    current = editor.peek_verified_snapshot(scope)
                    assert target.manifest.content_hash == current.manifest.content_hash
                    assert target.payload["rows"].context == current.payload["rows"].context
                    prepared["expected_target"] = {"root": target.manifest.content_hash,
                        "sequence": target.manifest.event_sequence, "context_hash": _hash(target.payload["rows"].context)}
                finally:
                    cold.close()
            finally:
                editor.close()
            config_path.write_text(json.dumps(prepared), encoding="utf-8")
            report["diagnostic_target"] = prepared["expected_target"]
            report["diagnostic_changed_rows"] = len(expected)
            report["diagnostic_affected_projects"] = len(affected)
            report["phase"] = "ordinary_stale_seed_not_source"
            for number in range(repeats):
                run_gui(f"ordinary-stale-{number+1}", seed_path=seed_path)
        report["phase"] = "finished"
        checkpoint()
        assert len({run["pid"] for run in report["runs"]}) == len(report["runs"])
    finally:
        for stop in reversed(stops):
            stop.set()
        for process in reversed(children):
            process.join(20)
            if process.is_alive():
                process.terminate()
                process.join(5)
                report.setdefault("forced_child_cleanup", []).append(process.pid)
        checkpoint()
