"""Synthetic server-only concurrent publication/edit diagnosis, no GUI claims."""

import asyncio
import contextvars
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import psutil
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import AsyncCursor

from business_api.app import create_app
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.services.source_delta import build_source_inventory
from costflow.services.source_delta_wire import encode_compressed_source_delta
from scripts import cloud_workload_fixture as fixture
from scripts.cloud_dev import check_test_database
from scripts.release_226_tail import RELEASE_VERSION
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn


def read_workload_snapshot(*, base_url, observer, transport, client=None, stop_event=None):
    """Read through shipping client functions; never treat compatibility as DEFAULT."""
    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        _verify_snapshot,
    )
    from costflow.services.cloud_view_authority import validate_view_snapshot

    if transport not in {"compatibility-json", "default-bundle-v6"}:
        raise ValueError("Unknown observer transport")
    bundle = transport == "default-bundle-v6"
    adapter = HttpxCloudRuntimeAdapter(
        base_url=base_url, token_provider=lambda: observer,
        session_id_provider=lambda: observer,
        session_registrar=lambda: SessionReady(observer, observer, True), client=client,
        flow_bundle_enabled=bundle, flow_row_profiles_enabled=bundle,
        flow_edit_groups_enabled=bundle, flow_structure_aliases_enabled=bundle,
    )
    scope = CloudScope(observer, "local", "__org__", "flow")
    try:
        with adapter.snapshot_read_cycle(stop_event or threading.Event()):
            manifest = adapter.fetch_snapshot_manifest(scope)
            snapshot = adapter.fetch_snapshot(manifest)
            _verify_snapshot(snapshot, expected=manifest)
            assert validate_view_snapshot(snapshot, expected_scope=scope).state == "ready"
            return manifest, snapshot
    finally:
        if client is None:
            adapter.close()  # Own HTTP client only; caller-owned write transport stays open.


def remote_jobs_complete(statuses, required_types=()):
    return (set(required_types) <= {r["job_type"] for r in statuses if r["status"] in ("succeeded", "done")}
            and all(r["status"] in ("succeeded", "done", "cancelled") for r in statuses))


def same_row_edit_race(request, client, target, *, label, editors=4):
    """Exercise the retained row OCC boundary; this function never retries losers."""
    if editors not in (3, 4):
        raise ValueError("synthetic same-row race requires three or four editors")
    barrier = threading.Barrier(editors)

    def edit(index):
        operation = uuid.uuid4().hex
        note = f"same-cell-{index}"
        command = {"operation": "update", "entity_type": "split_row", "entity_id": target["row_id"],
                   "expected_revision": target["edit_revision"], "revision_scope": "row", "field_key": "remark",
                   "client_mutation_id": operation, "payload": {"row_id": target["row_id"],
                   "project_id": "project-1", "field_key": "remark", "new_value": note}}
        barrier.wait(timeout=15)
        result = request(client, label + f"-same-cell-{index}", "/mutations", command,
                         user=f"editor-{index}", key=operation)
        return {"actor": index, "note": note, "command": command, "operation": operation,
                "status": result.status_code, "result": result.json()}

    with ThreadPoolExecutor(max_workers=editors) as pool:
        futures = [pool.submit(edit, index) for index in range(editors)]
        results = [future.result(timeout=180) for future in futures]
    if sorted(row["status"] for row in results) != [200, *([409] * (editors - 1))]:
        raise AssertionError("synthetic same-row OCC must have one winner and explicit conflicts")
    conflict_codes = [row["result"].get("code") for row in results if row["status"] == 409]
    if any(code != "revision_conflict" for code in conflict_codes):
        raise AssertionError("synthetic same-row losers must report revision_conflict")
    winner = next(row for row in results if row["status"] == 200)
    repeated = request(client, label + "-same-cell-winner-replay", "/mutations", winner["command"],
                       user=f'editor-{winner["actor"]}', key=winner["operation"])
    if repeated.status_code != 200 or repeated.json() != winner["result"]:
        raise AssertionError("synthetic mutation replay differs from the authoritative winner")
    return winner["note"], {"editors": editors, "statuses": [row["status"] for row in results],
                          "conflict_codes": conflict_codes,
                          "identical_winner_replay": True, "losers_retried": False}


@pytest.fixture
def postgres_dsn(request):
    if os.environ.get("WORKLOAD_REMOTE_API"):
        gate = Path("/run/costflow/resources-verified")
        deadline = time.monotonic() + 180
        while not gate.exists():
            if time.monotonic() >= deadline:
                raise RuntimeError("Runtime resource inspection did not authorize synthetic writes")
            time.sleep(0.25)
    check_test_database()
    migration = os.environ.get("WORKLOAD_MIGRATION", "086" if os.environ.get("WORKLOAD_REMOTE_API") else "077")
    if migration not in {"077", "086"}:
        raise RuntimeError("Unsupported synthetic migration ceiling")
    if migration == "086":
        request.param = "086_production_occ"
    fixture = _postgres_dsn.__wrapped__(request)
    dsn = next(fixture)
    remote = os.environ.get("WORKLOAD_REMOTE_API")
    try:
        if remote:
            if remote != "http://127.0.0.1:8080" or os.environ.get("COSTFLOW_SYNTHETIC_STACK") != "1":
                raise RuntimeError("Only the isolated loopback synthetic API is supported")
            if os.environ.get("FIXED_ARRIVAL") == "1" or os.environ.get("FAIR_RECOVER") == "1":
                raise RuntimeError("In-process scheduling/recovery controls do not apply to remote services")
            schema_file = Path(os.environ["WORKLOAD_SCHEMA_FILE"])
            if str(schema_file) != "/run/costflow/schema-dsn":
                raise RuntimeError("Unexpected shared synthetic runtime path")
            schema_file.parent.chmod(0o777)  # Empty owned runtime volume; contains synthetic bindings only.
            schema_file.write_text(dsn)
            import httpx
            deadline = time.monotonic() + 180
            while True:
                try:
                    with httpx.Client(trust_env=False, timeout=2) as client:
                        if client.get(remote + "/ready").status_code == 200:
                            break
                except httpx.HTTPError:
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("Synthetic API readiness timed out")
                time.sleep(0.25)
        yield dsn
    finally:
        if remote:
            directory = Path("/run/costflow")
            (directory / "stop").touch()
            try:
                deadline = time.monotonic() + 75
                while not all((directory / (service + "-stopped")).exists() for service in ("api", "worker")):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Services did not stop before schema cleanup; retain stack for inspection")
                    time.sleep(0.25)
            finally:
                # Before fixture.close drops the schema, retain failures even during seed.
                # Every row belongs to this newly created synthetic-only schema.
                try:
                    from psycopg.rows import dict_row
                    with psycopg.connect(dsn, row_factory=dict_row) as conn:
                        counts = conn.execute("select job_type,status,count(*) as n from business_compute_jobs group by job_type,status").fetchall()
                        errors = conn.execute("select job_type,status,left(last_error,1000) as last_error from business_compute_jobs where status not in ('succeeded','done','cancelled') order by job_type,status limit 100").fetchall()
                    (Path(os.environ["WORKLOAD_OUTPUT"]) / "compute-job-terminal.json").write_text(json.dumps(
                        {"scope": "owned synthetic schema only", "counts": counts, "nonterminal_or_failed": errors,
                         "error_rows_limit": 100}, default=str, indent=2))
                except Exception as exc:
                    print(json.dumps({"compute_diagnostic_capture": "unavailable", "error_type": type(exc).__name__}))
        fixture.close()


ROOT = Path(os.environ.get("WORKLOAD_OUTPUT", "."))


@pytest.mark.performance_experiment
@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_publication_with_four_editors(postgres_dsn, monkeypatch):
    check_test_database()
    assert os.environ.get("WORKLOAD_OUTPUT"), (
        "Use scripts/cloud_dev.py workload with a new output directory"
    )
    n = int(os.environ.get("WORKLOAD_ROWS", "1000"))
    assert n >= 4 and n % 2 == 0, "Need an even source count >=4 for exact 1.5x leaf accounting"
    mode = os.environ.get("WORKLOAD_FIXTURE_MODE", "historical-smoke")
    if mode not in {"historical-smoke", fixture.MODE}:
        raise ValueError("Unknown synthetic business fixture mode")
    representative = mode == fixture.MODE
    if representative:
        fixture.checked_size(n)
    remote = os.environ.get("WORKLOAD_REMOTE_API")
    changes = [min(100, n), min(1000, n)]
    tag = str(n)
    out = {
        "migration_ceiling": os.environ.get("WORKLOAD_MIGRATION", "086" if remote else "077"),
        "source_rows": n,
        "target_leaf_rows": n * 3 // 2,
        "changes": changes,
        "stages": [],
        "sql": {},
        "statement_costs": {},
        "resources": [],
        "checks": [],
        "fixture_mode": mode,
    }
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    class Auth:
        async def user_from_bearer(self, token):
            return UserContext(user_id=token, role="super_admin")

    repo = PostgresBusinessRepository(postgres_dsn)
    fixed = os.environ.get("FIXED_ARRIVAL") == "1"
    out["execution_boundary"] = (
        "separate real API/worker/PG containers; synthetic authentication; network observers, no GUI"
        if remote else "in-process TestClient API/direct worker drain; no service quota or GUI proof"
    )
    out["sql_trace_boundary"] = "driver queries only" if remote else "in-process API and driver"
    out["fixed_arrival"] = fixed
    out["admission_order"] = []
    out["commits"] = []
    out["variant"] = "current-checkout"
    out["experiment_controls"] = {
        "fixed_arrival": fixed,
        "workers": int(os.environ.get("FAIR_WORKERS", "1")),
        "max_jobs": int(os.environ.get("FAIR_MAX_JOBS", "20")),
        "expire_worker": os.environ.get("FAIR_RECOVER") == "1",
    }
    recovered = []
    if os.environ.get("FAIR_RECOVER") == "1":
        import business_api.compute_projection_jobs as jobs

        original_claim = jobs.claim_compute_job

        async def expire_once(cur, **kwargs):
            job = await original_claim(cur, **kwargs)
            if job and job["job_type"] == "rebuild_split_rows" and not recovered:
                recovered.append((job["job_id"], job["lease_token"]))
                await cur.execute(
                    "update business_compute_jobs set lease_expires_at=clock_timestamp()-interval '1 second' where job_id=%s",
                    (job["job_id"],),
                )
                return None
            return job

        monkeypatch.setattr(jobs, "claim_compute_job", expire_once)
    if fixed:
        original_commit = repo.commit_mutation
        condition = asyncio.Condition()
        order = [1, 3, 0, 2]
        turn = 0

        async def ordered_commit(body, **kwargs):
            nonlocal turn
            index = int(kwargs["user"].user_id.split("-")[-1])
            async with condition:
                await asyncio.wait_for(condition.wait_for(lambda: order[turn % 4] == index), 30)
                out["admission_order"].append(index)
                try:
                    return await original_commit(body, **kwargs)
                finally:
                    turn += 1
                    condition.notify_all()

        monkeypatch.setattr(repo, "commit_mutation", ordered_commit)
    from business_api.change_events import PostgresChangeEventStore
    from business_api.postgres_read_models import PostgresReadModelProvider

    events = PostgresChangeEventStore(postgres_dsn)
    app = create_app(
        _settings(),
        auth_backend=Auth(),
        session_checker=FakeSessionChecker(),
        repository=repo,
        read_model_provider=PostgresReadModelProvider(postgres_dsn),
        change_event_store=events,
    )
    app.router.add_event_handler("shutdown", events._pool.close)
    phase = contextvars.ContextVar("phase", default="unclassified")
    original = AsyncCursor.execute
    from psycopg import AsyncConnection

    orig_db_commit = AsyncConnection.commit
    authority_connections = {}
    original_in_transaction = repo._commit_mutation_in_transaction

    async def mark_authority(cur, *args, **kwargs):
        result = await original_in_transaction(cur, *args, **kwargs)
        authority_connections[id(cur.connection)] = phase.get()
        return result

    monkeypatch.setattr(repo, "_commit_mutation_in_transaction", mark_authority)

    async def measured_commit(conn):
        started = time.perf_counter()
        result = await orig_db_commit(conn)
        out["commits"].append(
            {
                "phase": phase.get(),
                "start": started,
                "end": time.perf_counter(),
                "authoritative_mutation": authority_connections.pop(id(conn), None) == phase.get(),
            }
        )
        return result

    monkeypatch.setattr(AsyncConnection, "commit", measured_commit)

    async def observed(cur, query, params=None, **kw):
        start = time.perf_counter()
        try:
            return await original(cur, query, params, **kw)
        finally:
            key = phase.get()
            s = out["sql"].setdefault(key, {"count": 0, "ms": 0, "lock_statement_ms": 0})
            ms = (time.perf_counter() - start) * 1000
            s["count"] += 1
            s["ms"] += ms
            normalized = " ".join(str(query).split())
            import hashlib

            token = key + "|" + hashlib.sha256(normalized.encode()).hexdigest()[:12]
            st = out["statement_costs"].setdefault(
                token, {"phase": key, "sql_prefix": normalized[:350], "count": 0, "ms": 0}
            )
            st["count"] += 1
            st["ms"] += ms
            if "pg_advisory" in str(query) or "for update" in str(query).lower():
                s["lock_statement_ms"] += ms

    monkeypatch.setattr(AsyncCursor, "execute", observed)

    @app.middleware("http")
    async def observe(request, call_next):
        token = phase.set(request.headers.get("X-Diag-Phase", "http"))
        try:
            return await call_next(request)
        finally:
            phase.reset(token)

    stop = threading.Event()
    out["memory_scope"] = ("driver process only; separate container resources recorded by cloud_perf" if remote else "Python client/API process tree only; PostgreSQL/host memory excluded")

    def monitor():
        with psycopg.connect(postgres_dsn, autocommit=True) as c:
            while not stop.is_set():
                procs = [psutil.Process(os.getpid())]
                procs += procs[0].children(recursive=True)
                rss = pss = 0
                for p in {p.pid: p for p in procs}.values():
                    try:
                        mem = p.memory_full_info()
                        rss += mem.rss
                        pss += getattr(mem, "pss", 0)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                locks = c.execute("select count(*) from pg_locks where not granted").fetchone()[0]
                jobs = c.execute(
                    "select status,count(*) from business_compute_jobs group by status"
                ).fetchall()
                out["resources"].append(
                    {
                        "t": time.monotonic(),
                        "rss_sum": rss,
                        "pss_sum": pss,
                        "ungranted_locks": locks,
                        "jobs": jobs,
                    }
                )
                stop.wait(0.5)

    def request(client, label, path, body, user="source", key=None):
        h = {
            "Authorization": "Bearer " + user,
            "X-CostFlow-Client-Version": RELEASE_VERSION,
            "X-CostFlow-Actor-Session-Id": user,
            "X-Diag-Phase": label,
            "Content-Type": "application/json",
        }
        if key:
            h["Idempotency-Key"] = key
        encoded = json.dumps(body, separators=(",", ":")).encode()
        logical = len(encoded)
        if path == "/source/delta" and len(encoded) > 8 * 1024 * 1024:
            encoded = encode_compressed_source_delta(body, wire_limit=8 * 1024 * 1024)
        t = time.perf_counter()
        response = client.post(path, content=encoded, headers=h)
        out["stages"].append(
            {
                "phase": label,
                "start_mono": t,
                "end_mono": time.perf_counter(),
                "ms": (time.perf_counter() - t) * 1000,
                "status": response.status_code,
                "logical_bytes": logical,
                "request_bytes": len(encoded),
                "response_decoded_bytes": len(response.content),
            }
        )
        return response

    async def drain(label, required_types=()):
        token = phase.set(label)
        t = time.perf_counter()
        runs = []
        try:
            if remote:
                deadline = time.monotonic() + 1200
                while True:
                    async with repo._pool.connection() as c:
                        statuses = await (await c.execute(
                            "select job_type,status,count(*) as n from business_compute_jobs group by job_type,status"
                        )).fetchall()
                    assert not any(r["status"] == "failed" for r in statuses), statuses
                    if remote_jobs_complete(statuses, required_types):
                        break
                    assert time.monotonic() < deadline, statuses
                    await asyncio.sleep(0.25)
                return
            for _ in range(120):
                from business_api.models import ComputeJobRunResponse

                results = await asyncio.wait_for(
                    asyncio.gather(
                        *(
                            repo.run_queued_compute_jobs(
                                max_jobs=int(os.environ.get("FAIR_MAX_JOBS", "20"))
                            )
                            for _ in range(int(os.environ.get("FAIR_WORKERS", "1")))
                        )
                    ),
                    120,
                )
                result = ComputeJobRunResponse(
                    ok=all(r.ok for r in results),
                    attempted=sum(r.attempted for r in results),
                    completed=sum(r.completed for r in results),
                    failed=sum(r.failed for r in results),
                    items=[i for r in results for i in r.items],
                )
                runs.append(result.model_dump())
                if not result.attempted:
                    async with repo._pool.connection() as c:
                        pending = await (
                            await c.execute(
                                "select count(*) as n from business_compute_jobs where status not in ('succeeded','done','cancelled')"
                            )
                        ).fetchone()
                    if not pending["n"]:
                        break
                    await asyncio.sleep(0.5)
            async with repo._pool.connection() as c:
                terminal = await (
                    await c.execute(
                        "select status,count(*) as n from business_compute_jobs where status not in ('succeeded','done','cancelled') group by status"
                    )
                ).fetchall()
            assert not terminal, terminal
        finally:
            out["stages"].append(
                {"phase": label, "ms": (time.perf_counter() - t) * 1000, "runs": runs}
            )
            phase.reset(token)

    @contextmanager
    def workload_client():
        with TestClient(app) as local:
            if not remote:
                yield local
                return
            import httpx
            with httpx.Client(base_url=remote, trust_env=False, timeout=180) as network:
                # Local portal owns only the driver's diagnostic repository/event loop.
                # Every HTTP request and observer snapshot uses the separate real API.
                network.portal = local.portal
                yield network

    with workload_client() as client:

        async def seed():
            async with repo._pool.connection() as c:
                await c.execute(
                    "update cloud_project_master set project_name='Project A',revision=revision+1 where project_id='project-1'"
                )
                await c.execute(
                    "insert into cloud_cost_code_dict(org_id,code,description,level) values('local','01-00-0000','General',1),('local','01-01-0010','Original',3)"
                )
                if representative:
                    await c.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                    "values('local','project-1','yes') on conflict(org_id,project_id) "
                                    "do update set show_in_cost_summary=excluded.show_in_cost_summary")
                if not remote:
                    await c.execute(
                        "insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) values(1,'workload-contracts','recalculate_contract_rollups',0)"
                    )
                else:
                    # Same shipping empty-FLOW prerequisite as the financial PG fixture;
                    # never invent a revision or bypass the projection's scope guard.
                    from business_api.flow_projection_jobs import rebuild_flow_projection
                    counts = await (await c.execute("select (select count(*) from source_transactions) as sources,"
                        "(select count(*) from business_flow_projection_leaf_rows) as leaves")).fetchone()
                    assert counts == {"sources": 0, "leaves": 0}, counts
                    async with c.cursor() as cur:
                        initial = await rebuild_flow_projection(cur, {
                            "job_id": uuid.uuid4().hex, "job_type": "rebuild_split_rows"})
                    assert initial.output_revision > 0
                    assert (initial.detail_rows, initial.rollup_rows, initial.leaf_rows) == (0, 0, 0)
                    initialization = {"method": "shipping rebuild_flow_projection on owned empty schema",
                        "output_revision": initial.output_revision, "detail_rows": initial.detail_rows,
                        "rollup_rows": initial.rollup_rows, "leaf_rows": initial.leaf_rows,
                        "pristine_worker_only_bootstrap_qualified": False}
            return initialization if remote else None

        initialization = client.portal.call(seed)
        if remote:
            out["initialization"] = initialization
            (ROOT / "empty-flow-initialization.json").write_text(json.dumps(initialization, indent=2))
            Path("/run/costflow/seed-ready").touch()
            client.portal.call(drain, "initial-bootstrap", (
                "rebuild_vendor_resolution", "recalculate_supplier_rollups",
                "recalculate_project_rollups", "recalculate_contract_rollups"))
        watch = threading.Thread(target=monitor)
        watch.start()
        rows = fixture.source_snapshot(n) if representative else [
            {
                "record_key": f"load:{i:05d}",
                "request_no": f"20261001{i:05d}",
                "amount": "100",
                "flow_split_amount": "50 | 50" if i < n // 2 else "100",
                "payee": "Acme",
                "status": "Approved",
                "flow_type": "Speed Lark",
                "desc_project": "Project A",
                "sw_project_addr": "Project A | Project A" if i < n // 2 else "Project A",
                "sw_cost_code": "01-01-0010",
                "raw_json": {"__lark_source_times": {"updated_at": "2026-09-01T00:00:00Z"}},
            }
            for i in range(n)
        ]
        rev = 0

        def prepare(label):
            inv = build_source_inventory(
                rows, source_key="speed_lark", base_revision=rev, import_mode="snapshot"
            )
            checked = request(client, label + "-inventory", "/source/inventory", inv)
            assert checked.status_code == 200, checked.text
            plan = checked.json()
            keys = set(plan["upload_record_keys"])
            key = uuid.uuid4().hex
            body = {
                "source_kind": "source_rows",
                "source_key": "speed_lark",
                "base_revision": rev,
                "import_mode": "snapshot",
                "client_import_id": key,
                "rows": [r for r in rows if r["record_key"] in keys],
                "inventory": inv,
                "inventory_hash": plan["inventory_hash"],
                "removed_record_keys": plan["removed_record_keys"],
            }
            return key, body

        async def leaves():
            async with repo._pool.connection() as c:
                return await (
                    await c.execute(
                        "select leaf.row_id,leaf.record_key,leaf.sort_order,leaf.recognized_project_id,leaf.split_amount,leaf.output_revision,coalesce(rev.revision,leaf.output_revision) as edit_revision from business_flow_projection_leaf_rows leaf left join business_revisions rev on rev.entity_key='split_row:'||leaf.row_id where leaf.is_leaf order by leaf.record_key,leaf.row_id"
                    )
                ).fetchall()

        latest_readback = {}

        def verify_representative_readback(actual, fixture_phase, manual_amounts=None):
            oracle = fixture.verify_leaf_readback(actual, n, fixture_phase, manual_amounts=manual_amounts)

            async def financial_readback():
                async with repo._pool.connection() as c:
                    sources = await (await c.execute(
                        "select record_key,amount from source_transactions where source_key='speed_lark' "
                        "order by record_key")).fetchall()
                    published = await (await c.execute(
                        "select output_revision,values from business_project_financial_snapshot_read "
                        "where project_id='project-1' order by output_revision desc limit 1")).fetchone()
                return sources, published

            stored_sources, published = client.portal.call(financial_readback)
            source_oracle = fixture.verify_source_readback(stored_sources, n, fixture_phase)
            response = client.get("/read-models/cost-summary?project_ids=project-1", headers={
                "Authorization": "Bearer source", "X-CostFlow-Client-Version": RELEASE_VERSION,
                "X-CostFlow-Actor-Session-Id": "source"})
            assert response.status_code == 200, response.text
            financial = fixture.verify_financial_readback(published, response.json()["payload"], oracle["total_cents"])
            latest_readback.update(sources=stored_sources, leaves=actual, financial_sql=published,
                                   financial_api_payload=response.json()["payload"])
            out["checks"].append({"independent_leaf_oracle": oracle, "independent_source_oracle": source_oracle,
                                  **financial})

        try:
            key, body = prepare("initial")
            res = request(client, "initial-commit", "/source/delta", body, key=key)
            assert res.status_code == 200, res.text
            rev = res.json()["revision"]
            client.portal.call(drain, "initial-publication")
            leaf = client.portal.call(leaves)
            assert len(leaf) == n * 3 // 2, (len(leaf), n)
            if representative:
                verify_representative_readback(leaf, 0)
            controls = fixture.edit_controls(n) if representative else None
            targets = fixture.select_edit_targets(leaf, n) if representative else [
                next(r for r in leaf if r["record_key"] == f"load:{i:05d}")
                for i in (0, 1, n - 2, n - 1)
            ]
            expected_manual = {}
            expected_notes = {}
            for round_, count in enumerate(changes, 1):
                value = 100 + round_ * 2
                rows = fixture.source_snapshot(n, round_) if representative else [
                    {
                        **r,
                        "amount": str(value),
                        "flow_split_amount": f"{value // 2} | {value // 2}"
                        if i < n // 2
                        else str(value),
                        "raw_json": {
                            "__lark_source_times": {
                                "updated_at": f"2026-09-0{round_ + 1}T00:00:00Z"
                            }
                        },
                    }
                    if i < count
                    else r
                    for i, r in enumerate(rows)
                ]
                label = f"delta{count}-r{round_}"
                key, body = prepare(label)
                res = request(client, label + "-commit", "/source/delta", body, key=key)
                assert res.status_code == 200, res.text
                receipt = res.json()
                rev = receipt["revision"]
                barrier = threading.Barrier(5)
                edit_done = threading.Event()

                def edit(i):
                    barrier.wait()  # noqa: B023 - all users joined before next round
                    t = targets[i]  # noqa: B023 - all users joined before next round
                    field = "remark" if i % 2 == 0 else "split_amount"
                    v = f"manual-{i}-{round_}" if field == "remark" else str(150 + i + round_)  # noqa: B023 - all users joined before next round  # noqa: B023 - all users joined before next round
                    if representative:
                        control = controls[i]
                        field, v = control["field"], control["phase_values"][round_ - 1]  # noqa: B023 - all users joined before next round
                    op = uuid.uuid4().hex
                    cmd = {
                        "operation": "update",
                        "entity_type": "split_row",
                        "entity_id": t["row_id"],
                        "expected_revision": t["edit_revision"],
                        "revision_scope": "row",
                        "field_key": field,
                        "client_mutation_id": op,
                        "payload": {
                            "row_id": t["row_id"],
                            "project_id": "project-1",
                            "field_key": field,
                            "new_value": v,
                        },
                    }
                    result = request(
                        client,
                        label  # noqa: B023 - all users joined before next round
                        + ("-editor-" if barrier.parties == 5 else "-after-publication-editor-")  # noqa: B023 - all users joined before next round
                        + field
                        + str(i),
                        "/mutations",
                        cmd,
                        user=f"editor-{i}",
                        key=op,
                    )
                    return i, field, v, result.status_code, result.json()

                def publish():
                    barrier.wait()  # noqa: B023 - all users joined before next round
                    if fixed:
                        assert edit_done.wait(45)  # noqa: B023 - all users joined before next round
                    return client.portal.call(drain, label + "-overlap-publication")  # noqa: B023 - all users joined before next round

                with ThreadPoolExecutor(max_workers=7) as pool:
                    futures = [pool.submit(edit, i) for i in range(4)]
                    pub = pool.submit(publish)
                    replay_future = pool.submit(
                        request,
                        client,
                        label + "-overlap-replay",
                        "/source/delta",
                        body,
                        "source",
                        key,
                    )
                    stale_key = uuid.uuid4().hex
                    stale_future = pool.submit(
                        request,
                        client,
                        label + "-overlap-stale",
                        "/source/delta",
                        {**body, "client_import_id": stale_key},
                        "source",
                        stale_key,
                    )
                    edited = [f.result(timeout=180) for f in futures]
                    edit_done.set()
                    out["checks"].append({"round": round_, "before_publish_result": edited})
                    for i, field, v, status, _result in edited:
                        if status == 200 and field == "split_amount":
                            expected_manual[targets[i]["row_id"]] = Decimal(v)
                        if status == 200 and field == "remark":
                            expected_notes[targets[i]["row_id"]] = v
                    pub.result(timeout=180)
                    duplicated = replay_future.result(timeout=180)
                    stale = stale_future.result(timeout=180)
                    assert duplicated.status_code == 200 and duplicated.json() == receipt
                    assert stale.status_code == 409, stale.text
                    if representative:
                        assert stale.json().get("code") == "revision_conflict", stale.text
                        assert all(status != 409 or result.get("code") in {
                            "revision_conflict", "flow_projection_revision_conflict"}
                                   for _i, _field, _value, status, result in edited), edited
                    out["checks"].append(
                        {
                            "round": round_,
                            "overlap_stale_code": stale.json().get("code"),
                            "same_key_identical": True,
                        }
                    )
                out["checks"].append({"round": round_, "editor_results": edited})
                # OCC is allowed, but may never silently report a stale edit saved.
                assert all(x[3] in (200, 409) for x in edited), edited
                replay = request(client, label + "-same-key-replay", "/source/delta", body, key=key)
                assert replay.status_code == 200 and replay.json() == receipt
                client.portal.call(drain, label + "-settle")
                actual = client.portal.call(leaves)
                assert len(actual) == n * 3 // 2
                if representative:
                    out["checks"].append({"independent_after_source_oracle": fixture.verify_leaf_readback(
                        actual, n, round_, manual_amounts=expected_manual)})
                for row in actual:
                    if row["row_id"] in expected_manual:
                        assert Decimal(row["split_amount"]) == expected_manual[row["row_id"]]

                async def check_notes_after_source():
                    async with repo._pool.connection() as c:
                        for row_id, note in expected_notes.items():
                            record = await (
                                await c.execute(
                                    "select leaf_overrides_json from split_rows where row_id=%s",
                                    (row_id,),
                                )
                            ).fetchone()
                            assert json.loads(record["leaf_overrides_json"])["remark"] == note

                client.portal.call(check_notes_after_source)
                out["checks"].append(
                    {"round": round_, "manual_notes_after_source_verified": len(expected_notes)}
                )
                targets = [next(r for r in actual if r["row_id"] == t["row_id"]) for t in targets]
                # Explicit new requests after a fresh version read, not silent retries.
                barrier = threading.Barrier(4)
                with ThreadPoolExecutor(max_workers=4) as pool:
                    edited = [
                        f.result(timeout=180) for f in [pool.submit(edit, i) for i in range(4)]
                    ]
                out["checks"].append({"round": round_, "after_source_publication": edited})
                assert all(x[3] == 200 for x in edited), edited
                for i, field, v, _status, _result in edited:
                    if field == "remark":
                        expected_notes[targets[i]["row_id"]] = v
                    else:
                        expected_manual[targets[i]["row_id"]] = Decimal(v)
                client.portal.call(drain, label + "-edit-publication")
                actual = client.portal.call(leaves)
                for row in actual:
                    if representative:
                        continue  # Every identity/amount is checked by the independent oracle below.
                    index = int(row["record_key"].split(":")[1])
                    expected = expected_manual.get(
                        row["row_id"], Decimal(rows[index]["amount"]) / (2 if index < n // 2 else 1)
                    )
                    assert Decimal(row["split_amount"]) == expected, (row, expected)

                async def check():
                    async with repo._pool.connection() as c:
                        for i, field, v, status, _result in edited:  # noqa: B023 - all users joined before next round
                            if status == 200:
                                record = await (
                                    await c.execute(
                                        "select split_amount,leaf_overrides_json from split_rows where row_id=%s",
                                        (targets[i]["row_id"],),  # noqa: B023 - all users joined before next round
                                    )
                                ).fetchone()
                                if field == "remark":
                                    assert json.loads(record["leaf_overrides_json"])["remark"] == v
                                else:
                                    assert Decimal(record["split_amount"]) == Decimal(v)
                        proof = await (
                            await c.execute("select count(*) as n from source_transactions")
                        ).fetchone()
                        counts = await (
                            await c.execute(
                                "select count(*) as all_rows,count(*) filter(where is_leaf) as leaf_rows from business_flow_projection_leaf_rows"
                            )
                        ).fetchone()
                        out["checks"].append({"round": round_, "projection_counts": dict(counts)})  # noqa: B023 - all users joined before next round
                        return proof

                assert client.portal.call(check)["n"] == n
                if representative:
                    verify_representative_readback(actual, round_, expected_manual)
                targets = [next(r for r in actual if r["row_id"] == t["row_id"]) for t in targets]
            if representative:
                for editors in (3, 4):
                    note, proof = same_row_edit_race(request, client, targets[0], label=f"occ-{editors}", editors=editors)
                    expected_notes[targets[0]["row_id"]] = note
                    client.portal.call(drain, f"occ-{editors}-publication")
                    actual = client.portal.call(leaves)
                    verify_representative_readback(actual, 2, expected_manual)
                    targets = [next(r for r in actual if r["row_id"] == t["row_id"]) for t in targets]
                    out["checks"].append({"same_row_occ": proof})
            out["checks"].append({"final_leaf_rows": len(actual), "source_rows": n})
            if recovered:

                async def recovery_proof():
                    async with repo._pool.connection() as c:
                        job = await (
                            await c.execute(
                                "select status,attempts,lease_token,output_revision from business_compute_jobs where job_id=%s",
                                (recovered[0][0],),
                            )
                        ).fetchone()
                        assert (
                            job["status"] == "succeeded"
                            and job["attempts"] == 2
                            and job["output_revision"] is not None
                        )
                        assert job["lease_token"] != recovered[0][1]
                        return dict(job)

                out["checks"].append(
                    {"expired_worker_recovered": client.portal.call(recovery_proof)}
                )
            transports = ("compatibility-json", "default-bundle-v6") if remote else ("compatibility-json",)
            out["observer_transport_scope"] = {
                "requested": list(transports),
                "attempted_reads": [],
                "completed_reads": [],
                "default_bundle_network_verified": False,
                "not_executed_reason": "" if remote else "In-process TestClient is not a raw bundle-network qualification",
            }
            reference_snapshot = None
            observer_excerpts = {}
            for transport, observer in ((path, actor) for path in transports for actor in ("observer-a", "observer-b")):
                out["observer_transport_scope"]["attempted_reads"].append({"transport": transport, "observer": observer})
                t = time.perf_counter()
                manifest, snapshot = read_workload_snapshot(
                    base_url=remote or "http://testserver", observer=observer, transport=transport,
                    client=None if remote else client,
                )
                out["stages"].append(
                    {
                        "phase": transport + "/" + observer + "-verified-payload-after-drain",
                        "transport": transport,
                        "ms": (time.perf_counter() - t) * 1000,
                        "revision": manifest.revision,
                        "content_hash": manifest.content_hash,
                        "rows": len(snapshot.payload["rows"]),
                    }
                )
                by_key = {row["row_key"]: row["values"] for row in snapshot.payload["rows"]}
                assert set(by_key) == {row["row_id"] for row in actual}
                for row in actual:
                    assert Decimal(str(by_key[row["row_id"]]["split_amount"])) == Decimal(
                        row["split_amount"]
                    )
                for row_id, note in expected_notes.items():
                    assert by_key[row_id]["remark"] == note
                for row_id, amount in expected_manual.items():
                    assert Decimal(str(by_key[row_id]["split_amount"])) == amount
                if representative:
                    observer_excerpts[observer] = {"revision": manifest.revision, "content_hash": manifest.content_hash,
                        "transport": transport, "rows": [{"row_key": row["row_key"], "values": {
                            "split_amount": row["values"]["split_amount"], "remark": row["values"].get("remark", "")}}
                            for row in snapshot.payload["rows"]]}
                out["checks"].append(
                    {
                        "observer": observer,
                        "transport": transport,
                        "verified_manual_amounts": len(expected_manual),
                        "verified_row_ids_and_amounts": len(by_key),
                        "verified_manual_notes": len(expected_notes),
                    }
                )
                current_snapshot = (manifest.revision, manifest.content_hash, snapshot.payload)
                if reference_snapshot is None:
                    reference_snapshot = current_snapshot
                else:
                    assert current_snapshot == reference_snapshot
                # Retain one reference and the current payload, not all four.
                out["observer_transport_scope"]["completed_reads"].append({"transport": transport, "observer": observer})
            out["observer_transport_scope"]["default_bundle_network_verified"] = sum(
                item["transport"] == "default-bundle-v6" for item in out["observer_transport_scope"]["completed_reads"]
            ) == 2
            if representative:
                observed = {"schema": "costflow.synthetic_business_readback.v1", "fixture_mode": fixture.MODE,
                            "source_rows": n, "phase": 2, **latest_readback, "manual_amounts": expected_manual,
                            "observers": observer_excerpts,
                            "same_row_occ": [row["same_row_occ"] for row in out["checks"] if "same_row_occ" in row],
                            "import_replay_checks": [row for row in out["checks"] if "overlap_stale_code" in row]}
                proof = fixture.verify_final_readback(observed, n)
                path = ROOT / "representative-final-readback.json"
                with path.open("x", encoding="utf-8") as stream:
                    json.dump(observed, stream, default=str, separators=(",", ":"))
                    stream.write("\n")
                import hashlib

                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                out["representative_readback"] = {"file": path.name, "bytes": path.stat().st_size,
                                                   "sha256": digest, "verification": proof}
        finally:
            stop.set()
            watch.join(5)
            out["monitor_stopped"] = not watch.is_alive()
            (ROOT / f"result-{tag}.json").write_text(json.dumps(out, default=str, indent=2))
