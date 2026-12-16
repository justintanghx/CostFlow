"""Batch publication identities retain the independently read FLOW semantics."""

import pytest

from business_api.dependency_scopes import DependencyScope, acquire_scope, validate_projection_scope
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import _build_with_transaction_reader
from business_api.read_models import ReadModelUnavailable
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


async def _seed_complete_flow_rows(dsn, extra_rows, *, analyze_seed=True):
    from business_api.authority_jobs import fingerprint_source_rows
    from business_api.vendor_supplier_jobs import rebuild_vendor_resolution

    repository = PostgresBusinessRepository(dsn)
    try:
        await _seed(repository)
        if extra_rows:
            async with repository._pool.connection() as conn:
                await conn.execute("insert into source_transactions(source_key,record_key,amount,flow_type,status) "
                    "select 'ramp','api-complete-'||n,'1','Ramp','Approved' from generate_series(1,%s) n", (extra_rows,))
                await conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,"
                    "row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision) "
                    "select 'local','ramp','api-complete-'||n,10000+n,'api-complete-'||n,0,0,true,'project-1',1,1 "
                    "from generate_series(1,%s) n", (extra_rows,))
                async with conn.cursor() as cur:
                    await fingerprint_source_rows(cur, {"job_id": "complete-api-fingerprints", "source_key": "ramp"})
                    await rebuild_vendor_resolution(cur, {"job_id": "complete-api-vendors", "project_ids": []})
    finally:
        await repository._pool.close()
    if extra_rows and analyze_seed:
        # The application role deliberately cannot maintain admin-owned fixture
        # tables. ANALYZE under that role only warns and leaves reltuples=-1,
        # making this scale fixture measure an unintended one-row query plan.
        import os

        from psycopg import AsyncConnection, sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        runtime_parts = conninfo_to_dict(dsn)
        admin_dsn = os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"]
        admin_parts = conninfo_to_dict(admin_dsn)
        assert all(runtime_parts.get(key) == admin_parts.get(key) for key in ("host", "port", "dbname"))
        assert runtime_parts["dbname"] == "costflow_shadow"
        admin_scoped = make_conninfo(admin_dsn, options=runtime_parts["options"])
        async with await AsyncConnection.connect(admin_scoped) as conn:
            schema, = await (await conn.execute("select current_schema()")).fetchone()
            for table in ("source_transactions", "business_flow_projection_leaf_rows"):
                await conn.execute(sql.SQL("analyze {}.{}").format(sql.Identifier(schema), sql.Identifier(table)))
                estimate, = await (await conn.execute(
                    "select reltuples from pg_class where oid=%s::regclass", (f"{schema}.{table}",))).fetchone()
                assert estimate >= extra_rows


def _isolated_flow_server(dsn, pipe, stop):
    import asyncio
    import importlib
    import os
    import selectors
    import socket
    import time

    import uvicorn

    from business_api.app import create_app
    from business_api.change_events import PostgresChangeEventStore
    from business_api.config import Settings
    from business_api.models import UserContext
    from scripts.phase9_staging_client_performance import _FlowProcessMemory

    stage_measurements = []
    if os.environ.get("COSTFLOW_MEASURE_FLOW_STAGE_MEMORY") == "1":
        from costflow.services.flow_bucket_hash import FlowBucketIndex

        bucket_module = importlib.import_module("costflow.services.flow_bucket_hash")
        generic_hash = bucket_module._hash
        row_fallbacks = [0]

        def counted_hash(value):
            if isinstance(value, dict) and "row_key" in value and "values" in value:
                row_fallbacks[0] += 1
            return generic_hash(value)

        bucket_module._hash = counted_hash

        def instrument(owner, name, *, asynchronous=False):
            original = getattr(owner, name)

            def start():
                sampler = _FlowProcessMemory()
                sampler.start()
                return sampler, time.perf_counter(), time.process_time()

            def finish(state):
                sampler, wall, cpu = state
                stage_measurements.append({"stage": name, "wall_ms": (time.perf_counter() - wall) * 1000,
                    "process_cpu_ms": (time.process_time() - cpu) * 1000,
                    "memory": {**sampler.finish(), "scope": "server_stage"}})

            def measured(*args, **kwargs):
                state = start()
                previous_fallbacks = row_fallbacks[0]
                profile = None
                if name in os.environ.get("COSTFLOW_PROFILE_FLOW_STAGES", "").split(","):
                    import cProfile

                    profile = cProfile.Profile()
                try:
                    result = profile.runcall(original, *args, **kwargs) if profile is not None else original(*args, **kwargs)
                finally:
                    finish(state)
                    if name == "__init__":
                        stage_measurements[-1]["generic_row_hashes"] = row_fallbacks[0] - previous_fallbacks
                    if profile is not None:
                        import io
                        import pstats

                        output = io.StringIO()
                        pstats.Stats(profile, stream=output).strip_dirs().sort_stats("cumulative").print_stats(20)
                        stage_measurements[-1]["cpu_profile"] = output.getvalue()
                if name == "normalize_runtime_snapshot" and os.environ.get("COSTFLOW_INVENTORY_FLOW_OBJECTS") == "1":
                    from scripts.phase9_staging_client_performance import _flow_object_inventory

                    stage_measurements[-1]["object_inventory"] = _flow_object_inventory(result)
                if name == "normalize_runtime_snapshot" and os.environ.get("COSTFLOW_COMPARE_CANONICAL_ENCODERS") == "1":
                    import hashlib

                    from costflow.services.bounded_json import CanonicalJsonEncoder

                    comparisons = []
                    for native in (True, False, False, True):
                        encoder = CanonicalJsonEncoder()
                        assert encoder.native is not None
                        if not native:
                            encoder.native = None
                        checksum = hashlib.sha256()
                        began = time.perf_counter()
                        for row in result["rows"]:
                            encoded = encoder.encode(row)
                            checksum.update(len(encoded).to_bytes(8, "big"))
                            checksum.update(encoded)
                        comparisons.append({"native": native, "rows": len(result["rows"]),
                            "wall_ms": (time.perf_counter() - began) * 1000,
                            "digest": checksum.hexdigest()})
                    assert len({item["digest"] for item in comparisons}) == 1
                    stage_measurements[-1]["canonical_encoder_comparison"] = comparisons
                if name == "normalize_runtime_snapshot" and os.environ.get("COSTFLOW_COMPARE_TEMPLATE_ENCODERS") == "1":
                    assert os.environ.get("COSTFLOW_MEASURE_FLOW_GRID") != "1", "encoder probes are not end-to-end measurements"
                    import hashlib

                    from costflow.services.flow_bucket_hash import _TemplateRowHasher

                    comparisons = []
                    sample = result["rows"][:5000]
                    for native in (True, False, False, True):
                        hasher = _TemplateRowHasher()
                        if not native:
                            hasher.encoder.native = None
                        checksum = hashlib.sha256()
                        began = time.perf_counter()
                        for row in sample:
                            checksum.update(hasher.hash(row).encode("ascii"))
                        comparisons.append({"native": native, "rows": len(sample),
                            "wall_ms": (time.perf_counter() - began) * 1000,
                            "digest": checksum.hexdigest(), "cached_templates": len(hasher.templates)})
                    assert len({item["digest"] for item in comparisons}) == 1
                    stage_measurements[-1]["template_encoder_comparison"] = comparisons
                return result

            async def measured_async(*args, **kwargs):
                state = start()
                try:
                    return await original(*args, **kwargs)
                finally:
                    finish(state)

            setattr(owner, name, measured_async if asynchronous else measured)

        instrument(PostgresReadModelProvider, "read_complete_flow_projection_at_event")
        instrument(importlib.import_module("business_api.runtime_snapshot_builder"), "normalize_runtime_snapshot")
        instrument(FlowBucketIndex, "__init__")
        instrument(PostgresBusinessRepository, "register_flow_content_read", asynchronous=True)
        instrument(importlib.import_module("business_api.runtime_snapshot_transfer"), "encode_flow_bundle")
        instrument(importlib.import_module("business_api.app"), "_runtime_complete_snapshot_payload", asynchronous=True)
        instrument(importlib.import_module("business_api.runtime_snapshot_builder"), "_runtime_dropdown_candidate_sources", asynchronous=True)
        for name in ("project_input_coverage", "financial_summary", "scope_status_flow_identity"):
            instrument(PostgresReadModelProvider, name)
        instrument(importlib.import_module("costflow.services.cloud_runtime"), "canonical_flow_content_hash")

    class Auth:
        async def user_from_bearer(self, token):
            assert token == "valid"
            return UserContext(user_id="reader", role="editor", project_ids=["project-1"])

    async def serve():
        repository = PostgresBusinessRepository(dsn)
        provider = PostgresReadModelProvider(dsn)
        app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
            supabase_url="http://kong:8000", supabase_anon_key="anon"),
            auth_backend=Auth(), repository=repository, read_model_provider=provider,
            change_event_store=PostgresChangeEventStore(dsn, connection_pool=repository._pool))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        memory = None
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("isolated server stopped before readiness")
                    await asyncio.sleep(0.01)
                memory = _FlowProcessMemory()
                memory.start()
                pipe.send({"url": f"http://127.0.0.1:{port}"})
                while not stop.is_set() and not task.done():
                    await asyncio.sleep(0.02)
            finally:
                server.should_exit = True
                await task
                if memory is not None:
                    pipe.send({"server_memory": {**memory.finish(), "scope": "server_process"},
                               "server_stages": stage_measurements})
                provider.close()
                await repository._pool.close()

    try:
        with asyncio.Runner(loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())) as runner:
            runner.run(serve())
    except Exception as exc:
        pipe.send({"error": type(exc).__name__})
        raise
    finally:
        pipe.close()


def _isolated_flow_client(url, expected_rows, pipe, expand_edits=False, row_encoding="normalized-row-arrays.v4"):
    import os
    import threading
    import time

    import httpx

    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    from scripts.phase9_staging_client_performance import _LiveHttp
    from tests.test_business_api_runtime_events import _headers

    try:
        if expand_edits:
            from costflow.services import flow_bundle
            from costflow.services.flow_row_store import FlowEditBindings, FlowValueDict

            # Diagnostic reference: retain every restored descriptor, as the
            # previous reader did. Wire bytes and all verification stay equal.
            flow_bundle.FlowEditBindings = lambda bindings: FlowValueDict(FlowEditBindings(bindings).copy())
        collector = object.__new__(_LiveHttp)
        collector.business_url = url
        collector.timeout_seconds = 180
        collector._deadline_expired = threading.Event()
        collector._headers = lambda: {**_headers(), "X-CostFlow-Operation-Id": "isolated-complete-flow",
            "X-CostFlow-Flow-Row-Encoding": row_encoding,
            "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION,
            "X-CostFlow-Flow-Root": "flow_bucket_root.v1", "X-CostFlow-Flow-Row-Hash": ("flow_template_row_buckets.v1"
                if os.environ.get("COSTFLOW_MEASURE_FLOW_TEMPLATE_HASH") == "1" else "flow_row_buckets.v1")}
        with httpx.Client(trust_env=False) as collector.client:
            request_started = time.perf_counter()
            cpu_started = time.process_time()
            request = {"path": "/runtime/snapshots",
                "params": {"scope_key": "project-1", "view_key": "flow", "complete_flow": "true"},
                "response_protocol": "flow_bundle.v1"}
            profile_report = None
            if os.environ.get("COSTFLOW_PROFILE_FLOW_CLIENT") == "1":
                import cProfile
                import io
                import pstats
                from unittest.mock import patch

                from costflow.services.flow_bundle import read_flow_bundle

                profile = cProfile.Profile()
                # Profile only decoding after the collector's memory sampler
                # has started. HTTP wait/thread startup obscures CPU hotspots.
                with patch("costflow.services.flow_bundle.read_flow_bundle",
                           side_effect=lambda *args, **kwargs: profile.runcall(read_flow_bundle, *args, **kwargs)):
                    payload, elapsed, measurements = collector.request(request, {})
                output = io.StringIO()
                stats = pstats.Stats(profile, stream=output).strip_dirs()
                stats.sort_stats("cumulative").print_stats(30)
                stats.sort_stats("tottime").print_stats(30)
                profile_report = output.getvalue()
            else:
                payload, elapsed, measurements = collector.request(request, {})
            cpu_ms = (time.process_time() - cpu_started) * 1000
        rows = payload["payload"]["rows"]
        assert rows.bucket_index.row_hash_schema == ("flow_row_templates.v1"
            if os.environ.get("COSTFLOW_MEASURE_FLOW_TEMPLATE_HASH") == "1" else "")
        assert payload["payload"]["presentation"]["authority_evidence"]["project_row_counts"] == {
            "project-1": expected_rows,
        }
        assert len(rows) == expected_rows
        assert len({row["row_key"] for row in rows}) == expected_rows
        assert measurements["verified_end"] is True
        hash_probe = None
        if (os.environ.get("COSTFLOW_PROFILE_FLOW_HASH_ENCODER") == "1"
                or os.environ.get("COSTFLOW_PROFILE_FLOW_TEMPLATE_HASH") == "1"):
            assert os.environ.get("COSTFLOW_MEASURE_FLOW_GRID") != "1", "hash probes are not end-to-end measurements"
            import hashlib
            import json
            import statistics

            import orjson

            from costflow.services.bounded_json import CanonicalJsonEncoder
            from costflow.services.flow_column_values import FlowColumnValues
            from costflow.services.flow_row_store import (
                FlowEditBindings,
                FlowValueDict,
                FlowValueList,
            )

            def native_default(value):
                if isinstance(value, float):
                    return float(value)
                if isinstance(value, (FlowEditBindings, FlowValueDict, FlowColumnValues)):
                    return dict(value.items())
                if isinstance(value, FlowValueList):
                    return list(value)
                raise TypeError(type(value).__name__)

            options = orjson.OPT_SORT_KEYS | orjson.OPT_PASSTHROUGH_SUBCLASS
            sample = rows[:5000]
            class CanonicalFloat(float):
                __slots__ = ()

            prepared = {}

            def exact_values(value):
                if isinstance(value, float):
                    return CanonicalFloat(value)
                if value is None or type(value) in (str, int, bool):
                    return value
                previous = prepared.get(id(value))
                if previous is not None and previous[0] is value:
                    return previous[1]
                if isinstance(value, FlowEditBindings):
                    result = FlowEditBindings({key: (exact_values(template), identity, revision, exact_values(variable))
                        for key, (template, identity, revision, variable) in dict.items(value)})
                elif isinstance(value, FlowColumnValues):
                    result = FlowColumnValues(value.layout, tuple(exact_values(item) for item in value.cells))
                elif isinstance(value, dict):
                    result = FlowValueDict({key: exact_values(item) for key, item in value.items()})
                elif isinstance(value, (list, tuple)):
                    result = FlowValueList(exact_values(item) for item in value)
                else:
                    raise TypeError(type(value).__name__)
                prepared[id(value)] = (value, result)
                return result

            standard = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                        allow_nan=False)

            def exact_default(value):
                if type(value) is CanonicalFloat:
                    return orjson.Fragment(standard.encode(float(value)).encode("utf-8"))
                return native_default(value)

            began = time.perf_counter()
            exact_sample = [exact_values(row) for row in sample]
            exact_preparation_ms = (time.perf_counter() - began) * 1000
            timings = {"current": [], "native_versioned": [], "native_exact_floats": []}
            different_bytes = 0
            for row, exact_row in zip(sample, exact_sample, strict=True):
                current = CanonicalJsonEncoder().encode(row)
                native = orjson.dumps(row, option=options, default=native_default)
                assert json.loads(current) == json.loads(native)
                different_bytes += current != native
                assert orjson.dumps(exact_row, option=options, default=exact_default) == current
            for number in (-0.0, 1e-7, 1e20, 0.00001, 1.2345678901234567):
                value = {"float": number, "nested": [number, True, None, "中文\\\n😀"]}
                assert orjson.dumps(exact_values(value), option=options, default=exact_default) == standard.encode(value).encode("utf-8")
            for iteration in range(6):
                for name in (tuple(timings) if iteration % 2 == 0 else tuple(reversed(timings))):
                    encoder = CanonicalJsonEncoder()
                    began = time.perf_counter()
                    for row in (exact_sample if name == "native_exact_floats" else sample):
                        body = (encoder.encode(row) if name == "current"
                                else orjson.dumps(row, option=options,
                                    default=exact_default if name == "native_exact_floats" else native_default))
                        hashlib.sha256(body).digest()
                    timings[name].append((time.perf_counter() - began) * 1000)
            hash_probe = {"rows": len(sample), "different_canonical_bytes": different_bytes,
                "exact_float_preparation_ms": exact_preparation_ms,
                "samples_ms": timings, "median_ms": {key: statistics.median(value)
                                                     for key, value in timings.items()},
                "qualification": False}
            if os.environ.get("COSTFLOW_PROFILE_FLOW_TEMPLATE_HASH") == "1":
                from costflow.services.flow_bucket_hash import (
                    TEMPLATE_ROW_SCHEMA,
                    FlowBucketIndex,
                    _TemplateRowHasher,
                    bucket_id,
                    prepare_flow_bucket_patch,
                )
                from costflow.services.flow_row_store import thaw_flow_value

                # Diagnostic only: a changed row commitment would require an
                # explicit algorithm version and all full/delta consumers.
                # Retain every row field and bind static edit routes by digest.
                def projected(row, known, catalog=None):
                    mutations = row.get("field_mutations")
                    if not isinstance(mutations, FlowEditBindings):
                        return row
                    bindings = {}
                    for key, (template, identity, revision, variable) in dict.items(mutations):
                        saved = known.get(id(template))
                        if saved is None or saved[0] is not template:
                            body = {"descriptor": template["descriptor"], "payload": template["payload"]}
                            token = hashlib.sha256(CanonicalJsonEncoder().encode(body)).hexdigest()
                            if len(known) < 256:
                                known[id(template)] = (template, token)
                            if catalog is not None:
                                catalog[token] = body
                        else:
                            token = saved[1]
                        bindings[key] = (token, identity, revision, variable)
                    return {**row, "field_mutations": {"schema": "edit-template-commitment.probe.v1",
                                                        "bindings": bindings}}

                direct = CanonicalJsonEncoder(parsed_floats=True)
                core = _TemplateRowHasher(parsed_floats=True)
                known, catalog = {}, {}
                expanded_bytes = projected_bytes = eligible = 0
                for row in sample:
                    compact = projected(row, known, catalog)
                    before, after = direct.encode(row), direct.encode(compact)
                    expanded_bytes += len(before)
                    projected_bytes += len(after)
                    if compact is row:
                        continue
                    eligible += 1
                    restored = {**compact, "field_mutations": {}}
                    for key, (token, identity, revision, variable) in compact["field_mutations"]["bindings"].items():
                        template = catalog[token]
                        restored["field_mutations"][key] = {**template["descriptor"],
                            "entity_id": identity, "expected_revision": revision,
                            "payload": {**template["payload"], **variable}}
                    assert direct.encode(restored) == before
                    assert core.hash(row) == core.hash(thaw_flow_value(row))
                template_timings = {"parsed_current": [], "template_commitment": [], "versioned_core": []}
                for iteration in range(6):
                    for name in (tuple(template_timings) if iteration % 2 == 0
                                 else tuple(reversed(template_timings))):
                        known = {}
                        core = _TemplateRowHasher(parsed_floats=True)
                        began = time.perf_counter()
                        for row in sample:
                            if name == "versioned_core":
                                core.hash(row)
                                continue
                            value = projected(row, known) if name == "template_commitment" else row
                            hashlib.sha256(direct.encode(value)).digest()
                        template_timings[name].append((time.perf_counter() - began) * 1000)
                context = {**rows.context, "row_hash_schema": TEMPLATE_ROW_SCHEMA}
                began = time.perf_counter()
                index = FlowBucketIndex(context, rows, parsed_floats=True)
                full_index_ms = (time.perf_counter() - began) * 1000
                target_context = {**context, "revision": "template-hash-probe"}
                upserts = [{**row, "values": {**row["values"], "remark": "template-hash-probe"}}
                           for row in rows[:200]]
                began = time.perf_counter()
                candidate = index.changed(context=target_context, upserts=upserts)
                delta_ms = (time.perf_counter() - began) * 1000
                expected = FlowBucketIndex(target_context, upserts + list(rows[200:]), parsed_floats=True)
                assert candidate.manifest() == expected.manifest()
                patch = prepare_flow_bucket_patch(index.manifest(), base_context=context, target_context=target_context,
                    buckets={number: dict(index.row_hashes(number))
                             for number in {bucket_id(row["row_key"]) for row in upserts}},
                    before_rows=list(rows[:200]), upserts=upserts)
                assert patch["target_manifest"] == expected.manifest()
                hash_probe["template_commitment"] = {"eligible_rows": eligible, "templates": len(catalog),
                    "expanded_bytes": expanded_bytes, "projected_bytes": projected_bytes,
                    "samples_ms": template_timings,
                    "median_ms": {key: statistics.median(value) for key, value in template_timings.items()},
                    "full_index_rows": len(rows), "full_index_ms": full_index_ms,
                    "delta_rows": len(upserts), "delta_ms": delta_ms, "full_delta_patch_roots_match": True,
                    "qualification": False, "production_algorithm_changed": False}
        grid_report = None
        if os.environ.get("COSTFLOW_MEASURE_FLOW_GRID") == "1":
            from types import SimpleNamespace

            from costflow.app.controllers.cloud_authority import (
                CloudAuthorityMixin,
                _CloudGridContext,
            )
            from costflow.views.grid_columns import ViewMode, visible_columns
            from scripts.phase9_staging_client_performance import _FlowProcessMemory

            snapshot = SimpleNamespace(rows=rows, payload=payload["payload"],
                presentation=payload["payload"].get("presentation", {}), revision=payload["revision"])
            context = _CloudGridContext(ViewMode.FLOW, frozenset(),
                tuple(visible_columns(ViewMode.FLOW, set())), "en", False, {})
            sampler = _FlowProcessMemory()
            sampler.start()
            started = time.perf_counter()
            grid_rows, _, grid_metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
                None, snapshot, ViewMode.FLOW, prepared_context=context)
            grid_elapsed = (time.perf_counter() - started) * 1000
            grid_memory = sampler.finish()
            assert len(grid_rows) == len(grid_metadata) == expected_rows
            assert [row.row_id for row in grid_rows] == [row["row_key"] for row in rows]
            grid_report = {"prepare_ms": grid_elapsed, "process_memory": grid_memory,
                "rows": len(grid_rows), "display_cells": sum(len(row.cells) for row in grid_rows),
                "raw_cells": sum(len(row.raw_cells) for row in grid_rows),
                "request_through_grid_prepare_ms": (time.perf_counter() - request_started) * 1000,
                "includes_widget_install_or_paint": False}
            if os.environ.get("COSTFLOW_MEASURE_FLOW_WIDGET") == "1":
                sampler = _FlowProcessMemory()
                sampler.start()
                installed_at = time.perf_counter()
                from PyQt6.QtWidgets import QApplication

                from costflow.views.grid import Grid

                app = QApplication.instance() or QApplication([])
                grid = Grid()
                try:
                    grid.set_view_mode(ViewMode.FLOW)
                    grid.resize(1280, 720)
                    grid.set_rows(grid_rows)
                    grid.show()
                    app.processEvents()
                    grid.viewport().repaint()
                    app.processEvents()
                    model = grid.grid_model()
                    assert model.rowCount() == expected_rows
                    assert model.rows()[-1].row_id == rows[-1]["row_key"]
                    grid_report["widget"] = {
                        "install_and_paint_ms": (time.perf_counter() - installed_at) * 1000,
                        "request_through_paint_ms": (time.perf_counter() - request_started) * 1000,
                        "process_memory": sampler.finish(),
                        "rows": model.rowCount(),
                    }
                    grid_report["includes_widget_install_or_paint"] = True
                finally:
                    grid.close()
                    grid.deleteLater()
                    app.processEvents()
        pipe.send({"client_measurements": measurements, "elapsed_ms": elapsed, "rows": len(rows),
            "client_cpu_ms": cpu_ms, "content_hash": payload["content_hash"], "expanded_edits": expand_edits,
            "row_encoding": row_encoding, **({"cpu_profile": profile_report} if profile_report is not None else {}),
            **({"hash_encoder_probe": hash_probe} if hash_probe is not None else {}),
            **({"grid_preparation": grid_report} if grid_report is not None else {})})
    except Exception as exc:
        pipe.send({"error": type(exc).__name__})
        raise
    finally:
        pipe.close()


@pytest.mark.parametrize("postgres_dsn,extra_rows,row_encoding", [
    ("083", 0, "normalized-row-arrays.v4"),
    pytest.param("083", 40000, "normalized-row-arrays.v4", id="isolated-40000"),
    pytest.param("083", 40000, "normalized-row-arrays.v5", id="isolated-40000-grouped"),
    pytest.param("085", 40000, "normalized-row-arrays.v5", id="isolated-40000-input-versions"),
    pytest.param("086", 40000, "normalized-row-arrays.v5", id="isolated-40000-digest-check"),
    pytest.param("086", 40000, "normalized-row-arrays.v6", id="isolated-40000-mirrored"),
], indirect=["postgres_dsn"])
def test_complete_flow_separate_process_memory(postgres_dsn, extra_rows, row_encoding, monkeypatch, record_property):
    import multiprocessing
    import os

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    _run_async(_seed_complete_flow_rows(postgres_dsn, extra_rows))
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    stop = context.Event()
    server = context.Process(target=_isolated_flow_server, args=(postgres_dsn, child, stop))
    client = None
    reader = writer = None
    server.start()
    child.close()
    try:
        assert parent.poll(45), "isolated server did not become ready"
        ready = parent.recv()
        assert "url" in ready, ready
        compare_edits = os.environ.get("COSTFLOW_COMPARE_EDIT_BINDINGS") == "1"
        results = []
        for expanded in ((False, True, True, False) if compare_edits else (False,)):
            reader, writer = context.Pipe()
            client = context.Process(target=_isolated_flow_client, args=(ready["url"], extra_rows + 3, writer, expanded, row_encoding))
            client.start()
            writer.close()
            assert reader.poll(210), "isolated client did not finish"
            result = reader.recv()
            assert "client_measurements" in result, result
            record_property("isolated_client", result)
            results.append(result)
            client.join(10)
            assert client.exitcode == 0
            reader.close()
        assert len({result["content_hash"] for result in results}) == 1
        stop.set()
        assert parent.poll(30), "isolated server did not report memory"
        report = parent.recv()
        assert "server_memory" in report, report
        record_property("isolated_server", report)
        server.join(10)
        assert server.exitcode == 0
        client_memory = result["client_measurements"]["process_memory"]
        server_memory = report["server_memory"]
        assert len({client_memory["pid"], server_memory["pid"], os.getpid()}) == 3
        assert client_memory["sampling_complete"] and server_memory["sampling_complete"]
        if os.environ.get("COSTFLOW_MEASURE_FLOW_STAGE_MEMORY") == "1":
            assert {item["stage"] for item in report["server_stages"]} == {
                "read_complete_flow_projection_at_event", "normalize_runtime_snapshot", "__init__",
                "register_flow_content_read", "encode_flow_bundle", "_runtime_complete_snapshot_payload",
                "_runtime_dropdown_candidate_sources", "project_input_coverage", "financial_summary",
                "scope_status_flow_identity", "canonical_flow_content_hash"}
            assert all(item["memory"]["sampling_complete"] for item in report["server_stages"])
            indexes = [item for item in report["server_stages"] if item["stage"] == "__init__"]
            assert indexes and all(0 <= item["generic_row_hashes"] <= extra_rows + 3 for item in indexes)
            if not extra_rows:
                assert indexes[0]["generic_row_hashes"] == 3
            if os.environ.get("COSTFLOW_INVENTORY_FLOW_OBJECTS") == "1":
                inventories = [item["object_inventory"] for item in report["server_stages"] if "object_inventory" in item]
                assert len(inventories) == 1
                assert inventories[0]["complete"] and inventories[0]["rows"] == extra_rows + 3
    finally:
        stop.set()
        for process in (client, server):
            if process is not None:
                process.join(5)
                if process.is_alive():
                    process.terminate()
                    process.join(5)
        for connection in (parent, reader, writer):
            if connection is not None:
                connection.close()


@pytest.mark.parametrize("postgres_dsn", ["081"], indirect=True)
@pytest.mark.parametrize("patch_kind", ["rows", "records"])
def test_flow_patch_rows_match_complete_rows_in_owning_transaction(postgres_dsn, monkeypatch, record_property, patch_kind):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    async def exercise():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,"
                        "row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision) values "
                        "('local','ramp','published-1',901,'peer-project-row',0,3,true,'project-2',10,1),"
                        "('foreign','ramp','published-1',901,'private-row',0,0,true,'private-project',10,1)")
                    requested = ("published-1-0", "peer-project-row", "private-row", "absent-row")
                    await cur.execute("insert into business_adjustment_history(source_key,source_name,reference_key,payload) "
                        "select 'history-'||n,'fixture',case when n=1 then 'published-1-0' else 'unrelated-'||n end,"
                        "'{\"old_value\":\"before\",\"new_value\":\"after\"}'::jsonb from generate_series(1,10000) n")
                    await cur.execute("analyze business_adjustment_history")

                    async def read(projects, *, patch):
                        queries = []

                        def build(fetchall):
                            def counted(sql, params):
                                queries.append((sql, params))
                                return fetchall(sql, params)

                            provider = PostgresReadModelProvider("", query_runner=counted, query_runner_trust_jsonb=True)
                            if patch and patch_kind == "records":
                                assert provider.flow_source_patch_rows(project_ids=projects, source_records=()) == []
                                assert not queries
                                return provider.flow_source_patch_rows(project_ids=projects,
                                    source_records=(("ramp", "published-1"), ("ramp", "published-1"),
                                                    ("other-source", "published-2"), ("ramp", "absent-record")))
                            if patch:
                                return provider.flow_patch_rows(project_ids=projects, row_ids=requested)
                            return provider.read_complete_flow_projection_at_event(project_ids=projects, event_sequence=0)["details"]

                        return await _build_with_transaction_reader(cur, build), queries

                    for projects in ((), ("project-1",), ("project-2",), ("empty-project",)):
                        complete, _ = await read(projects, patch=False)
                        patch, queries = await read(projects, patch=True)
                        assert patch == [row for row in complete if ((row["source_key"], row["record_key"]) == ("ramp", "published-1")
                            if patch_kind == "records" else row["row_id"] in requested)]
                        assert len(queries) == 1
                        assert ("leaf.source_key,leaf.record_key" if patch_kind == "records" else "leaf.row_id=any") in queries[0][0]
                        assert "business_flow_projection_outputs" not in queries[0][0]
                        assert "business_change_events" not in queries[0][0]
                        assert all(row["row_id"] != "private-row" for row in patch)
                        if not projects:
                            sql, params = queries[0]
                            await cur.execute("explain (analyze,format json) " + sql, params)
                            explained = next(iter((await cur.fetchone()).values()))[0]
                            nodes = [explained["Plan"]]
                            for node in nodes:
                                nodes.extend(node.get("Plans", []))
                            history = [node for node in nodes if node.get("Relation Name") == "business_adjustment_history"]
                            assert history and not any(node["Node Type"] == "Seq Scan" for node in history), history
                            assert sum(node.get("Rows Removed by Filter", 0) for node in history) == 0
                            record_property("patch_sql_execution_ms", explained["Execution Time"])
                            record_property("patch_sql_planning_ms", explained["Planning Time"])
                            record_property("patch_history_scan_types", ",".join(node["Node Type"] for node in history))

                    rollup_queries = []

                    def rollup_read(fetchall):
                        def counted(sql, params):
                            rollup_queries.append((sql, params))
                            return fetchall(sql, params)

                        reader = PostgresReadModelProvider("", query_runner=counted, query_runner_trust_jsonb=True)
                        assert reader.flow_patch_rollups(project_ids=()) == []
                        assert not rollup_queries
                        return reader.flow_patch_rollups(project_ids=("project-1", "project-2", "project-1"))

                    rollups = await _build_with_transaction_reader(cur, rollup_read)
                    assert len(rollup_queries) == 1
                    assert rollup_queries[0][1] == ("local", ["project-1", "project-2"])
                    from business_api.project_grouping import project_group_sql

                    assert project_group_sql() + "=any" in rollup_queries[0][0]
                    assert rollups == [
                        {"recognized_project_id": "project-1", "split_amount": 70.0, "row_count": 3, "output_revision": 1},
                        {"recognized_project_id": "project-2", "split_amount": 10.0, "row_count": 1, "output_revision": 1}]
                    assert all(row["recognized_project_id"] != "private-project" for row in rollups)

                    before, _ = await read((), patch=True)
                    # A pending typed write must be visible through this reader,
                    # without publishing or reading a new organization snapshot.
                    await cur.execute("update business_flow_projection_leaf_rows set split_amount=3500,"
                                      "recognized_cost_code='01-01-0000',recognized_cost_code_state='user' "
                                      "where org_id='local' and row_id='published-1-0'")
                    after, _ = await read((), patch=True)
                    complete, _ = await read((), patch=False)
                    assert after == [row for row in complete if ((row["source_key"], row["record_key"]) == ("ramp", "published-1")
                            if patch_kind == "records" else row["row_id"] in requested)]
                    target = next(row for row in after if row["row_id"] == "published-1-0")
                    previous = next(row for row in before if row["row_id"] == "published-1-0")
                    assert target["split_amount"] == 3500 and target["flow_amount"] == previous["flow_amount"]
                    assert target["recognized_cost_code"] == "01-01-0000 Labor"
                    assert target["recognized_cost_code_state"] == "user"
                    assert next(row for row in before if row["row_id"] == "peer-project-row") == next(
                        row for row in after if row["row_id"] == "peer-project-row")
                    if patch_kind == "records":
                        await cur.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,"
                            "row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision) values "
                            "('local','ramp','published-1',901,'new-source-leaf',0,4,true,'project-1',5,1)")
                        inserted, queries = await read(("project-1",), patch=True)
                        assert len(queries) == 1 and any(row["row_id"] == "new-source-leaf" for row in inserted)
                        await cur.execute("update business_flow_projection_leaf_rows set recognized_project_id='project-2' "
                                          "where org_id='local' and row_id='new-source-leaf'")
                        departed, _ = await read(("project-1",), patch=True)
                        arrived, _ = await read(("project-2",), patch=True)
                        assert not any(row["row_id"] == "new-source-leaf" for row in departed)
                        assert any(row["row_id"] == "new-source-leaf" for row in arrived)
                        await cur.execute("update source_transactions set is_deleted=1 "
                                          "where source_key='ramp' and record_key='published-1'")
                        deleted, queries = await read((), patch=True)
                        assert deleted == [] and len(queries) == 1
        finally:
            await repository._pool.close()

    _run_async(exercise())


@pytest.mark.parametrize("postgres_dsn", ["082"], indirect=True)
@pytest.mark.parametrize("vendor_mode", ["raw", "named", "direct", "manual", "stale_manual", "foreign", "shared_line", "org"])
def test_flow_patch_normalization_matches_full_contract_presentation(postgres_dsn, monkeypatch, vendor_mode, record_property):
    from business_api.contract_candidates import contract_candidate_catalog
    from business_api.runtime_snapshots import normalize_runtime_snapshot

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    async def exercise():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,contract_amount,vendor_name) "
                                      "values('assigned','local','project-1','Assigned contract',120,'Home Depot')")
                    await cur.execute("insert into business_contract_attribution_rows(org_id,row_id,contract_ids_json,output_revision) "
                                      "values('local','published-1-0','[\"assigned\"]',1),"
                                      "('local','published-1-1','[\"missing-contract\"]',1)")
                    if vendor_mode in {"foreign", "shared_line", "org"}:
                        await cur.execute("update cloud_contract_ledger set project_id='project-2',revision=revision+1 where id='assigned'")
                    if vendor_mode == "shared_line":
                        await cur.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id) "
                                          "values('shared-line','local','assigned','project-1')")
                    if vendor_mode not in {"raw", "foreign", "shared_line", "org"}:
                        await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values "
                            "('local','named-a','HOME DEPOT'),('local','named-b','Home Depot'),"
                            "('local','direct','Direct supplier'),('local','manual','Manual supplier')")
                    if vendor_mode == "named":
                        await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                            "select 'local','unrelated-'||n,'Unrelated supplier '||n from generate_series(1,10000) n")
                        # ANALYZE by the non-owner business role is silently
                        # skipped (with a notice); maintain only this fixture.
                        import os

                        from psycopg import AsyncConnection, sql
                        from psycopg.conninfo import conninfo_to_dict, make_conninfo

                        runtime_parts = conninfo_to_dict(postgres_dsn)
                        admin_dsn = os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"]
                        admin_parts = conninfo_to_dict(admin_dsn)
                        assert all(runtime_parts.get(key) == admin_parts.get(key)
                                   for key in ("host", "port", "dbname"))
                        assert runtime_parts["dbname"] == "costflow_shadow"
                        await conn.commit()
                        async with await AsyncConnection.connect(
                            make_conninfo(admin_dsn, options=runtime_parts["options"])
                        ) as admin_conn:
                            schema, = await (await admin_conn.execute("select current_schema()")).fetchone()
                            assert schema.startswith("costflow_lane_a_")
                            await admin_conn.execute(sql.SQL("analyze {}.cloud_vendor_master").format(sql.Identifier(schema)))
                            estimate, = await (await admin_conn.execute(
                                "select reltuples from pg_class where oid='cloud_vendor_master'::regclass"
                            )).fetchone()
                            assert estimate >= 10000
                            record_property("vendor_estimated_rows", estimate)
                    if vendor_mode in {"direct", "manual", "stale_manual"}:
                        await cur.execute("update cloud_contract_ledger set vendor_id='direct',revision=revision+1 where id='assigned'")
                    if vendor_mode in {"manual", "stale_manual"}:
                        await cur.execute("insert into cloud_custom_cell_values(org_id,view_key,row_key,column_key,value) "
                            "values('local','contract_ledger','assigned','recognized_vendor_id',%s)",
                            ("manual" if vendor_mode == "manual" else "missing-supplier",))

                    def build(fetchall):
                        provider = PostgresReadModelProvider("", query_runner=fetchall, query_runner_trust_jsonb=True)
                        projects = () if vendor_mode == "org" else ("project-1",)
                        native = provider.read_complete_flow_projection_at_event(project_ids=projects, event_sequence=0)
                        catalog = contract_candidate_catalog(provider.contract_ledger(project_ids=projects))
                        full = normalize_runtime_snapshot("flow", native, candidate_sources={"contract_ledger": catalog})
                        observed = []

                        def capture(sql, params):
                            observed.append((sql, params))
                            return fetchall(sql, params)

                        provider._query_runner = capture
                        rows = provider.flow_patch_rows(project_ids=projects, row_ids=("published-1-0", "published-1-1"))
                        assert len(observed) == 1
                        assigned = next(row for row in rows if row["row_id"] == "published-1-0")["attributed_contract_entries"]
                        if vendor_mode == "foreign":
                            assert assigned == [{"id": "assigned", "resolved": False}]
                        else:
                            assert assigned[0]["resolved"] is True
                        if vendor_mode == "named":
                            sql, params = observed[0]
                            plan = next(iter(fetchall("explain (analyze,format json) " + sql, params)[0].values()))[0]
                            nodes = [plan["Plan"]]
                            for node in nodes:
                                nodes.extend(node.get("Plans", []))
                            # The shared resolver materializes supplier identities upstream.
                            # Neither read path may reassign a duplicate caption by name.
                            lookups = [node for node in nodes if node.get("Relation Name") == "cloud_vendor_master"]
                            import json

                            record_property("named_vendor_plan", json.dumps(lookups))
                            assert assigned[0]["vendor"] == "Home Depot"
                            assert {"contract_vendor", "contract_manual_vendor"} <= {n["Alias"] for n in lookups}
                            assert all(n["Alias"] != "named" and "Index" in n["Node Type"]
                                       for n in lookups), lookups
                        patch = normalize_runtime_snapshot("flow", {"details": rows})
                        return full["rows"], patch["rows"]

                    full, patch = await _build_with_transaction_reader(cur, build)
                    expected = [row for row in full if row["row_key"] in {"published-1-0", "published-1-1"}]
                    for actual, reference in zip(patch, expected, strict=True):
                        assert {key: (actual["values"].get(key), reference["values"].get(key))
                                for key in actual["values"].keys() | reference["values"].keys()
                                if actual["values"].get(key) != reference["values"].get(key)} == {}
                    assert patch == [row for row in full if row["row_key"] in {"published-1-0", "published-1-1"}]
                    from costflow.services.flow_bucket_hash import _hash

                    assert _hash(patch) == _hash(expected), "value equality alone can conceal integer/float hash differences"
        finally:
            await repository._pool.close()

    _run_async(exercise())


@pytest.mark.parametrize("postgres_dsn", ["080", "083", "086_production_occ"], indirect=True)
@pytest.mark.parametrize("scope_key", ["project-1", "__org__"])
def test_complete_flow_api_registers_fenced_digest_baseline(postgres_dsn, monkeypatch, scope_key, request):
    import asyncio
    import selectors

    from business_api.change_events import PostgresChangeEventStore
    from business_api.models import UserContext
    from business_api.runtime_snapshot_cache import RuntimeSnapshotCache
    from costflow.services.flow_bundle import read_flow_bundle
    from tests.test_business_api_runtime_events import _client, _headers

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    async def seed():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
        finally:
            await repository._pool.close()

    class Auth:
        async def user_from_bearer(self, token):
            return UserContext(user_id="reader", role="editor", project_ids=["project-1"])

    _run_async(seed())
    repository = PostgresBusinessRepository(postgres_dsn)
    provider = PostgresReadModelProvider(postgres_dsn)
    events = PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool)
    params = {"scope_key": scope_key, "view_key": "flow", "complete_flow": "true"}
    headers = {**_headers(), "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "X-CostFlow-Flow-Root": "flow_bucket_root.v1"}
    if request.node.callspec.params["postgres_dsn"] == "086_production_occ":
        headers.update({"X-CostFlow-Flow-Row-Hash": "flow_row_buckets.v1",
                        "X-CostFlow-Flow-Row-Encoding": "normalized-row-arrays.v6"})
    try:
        with _client(events, repository=repository, provider=provider, auth_backend=Auth(),
                     backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
            async def state():
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("select scope_hash,revision,event_sequence,manifest,xmin::text as physical,"
                                          "to_jsonb(head)->>'data_input_hash' as data_input_hash "
                                          "from business_flow_content_heads head order by scope_hash")
                        heads = await cur.fetchall()
                        await cur.execute("select scope_hash,row_id,row_hash,xmin::text as physical "
                                          "from business_flow_content_nodes order by scope_hash,row_id")
                        nodes = await cur.fetchall()
                        await cur.execute("select scope_key,revision from business_dependency_revisions order by scope_key")
                        return heads, nodes, await cur.fetchall()

            initial = client.portal.call(state)
            assert not initial[0] and not initial[1]
            missing = client.get("/runtime/snapshots/manifest", params=params, headers=headers)
            assert missing.status_code == 404 and missing.json()["code"] == "runtime_flow_manifest_missing"
            assert client.portal.call(state) == initial
            with client.stream("GET", "/runtime/snapshots", params=params, headers=headers) as response:
                assert response.status_code == 200, response.read()
                complete = read_flow_bundle(response.iter_raw())
            saved = client.portal.call(state)
            assert len(saved[0]) == 1 and len(saved[1]) == 3
            assert saved[0][0]["manifest"] == complete["payload"]["rows"].bucket_index.manifest()
            assert saved[0][0]["revision"] == complete["revision"]
            assert saved[0][0]["event_sequence"] == complete["event_sequence"]
            assert saved[2] == initial[2]  # Registration never widens financial writes.
            with client.stream("GET", "/runtime/snapshots", params=params, headers=headers) as response:
                assert response.status_code == 200
                assert read_flow_bundle(response.iter_raw())["content_hash"] == complete["content_hash"]
            client.app.state.runtime_snapshot_cache = RuntimeSnapshotCache()
            with monkeypatch.context() as cold:
                def no_complete_read(*args, **kwargs):
                    raise AssertionError("cold manifest rebuilt the complete FLOW")

                cold.setattr(provider, "read_complete_flow_projection_at_event", no_complete_read)
                cold.setattr(provider, "complete_flow_projection_at_event", no_complete_read)
                manifest = client.get("/runtime/snapshots/manifest", params=params, headers=headers)
                assert manifest.status_code == 200 and manifest.json()["content_hash"] == complete["content_hash"]
                assert not client.app.state.runtime_snapshot_cache._entries
                unknown = client.get("/runtime/snapshots/manifest", params={**params, "scope_key": "unknown-project"}, headers=headers)
                assert unknown.status_code == 400 and unknown.json()["code"] == "invalid_runtime_snapshot"
            assert client.portal.call(state) == saved

            # A second process/cache miss must register the same authority,
            # not just reuse the first response's encoded bytes.
            with client.stream("GET", "/runtime/snapshots", params=params, headers=headers) as response:
                assert response.status_code == 200
                assert read_flow_bundle(response.iter_raw())["content_hash"] == complete["content_hash"]
            assert client.portal.call(state) == saved

            async def corrupt_metadata():
                async with repository._pool.connection() as conn:
                    await conn.execute("update business_flow_content_heads set snapshot_metadata="
                        "jsonb_set(snapshot_metadata,'{total_count}','999'::jsonb)")

            async def restore_metadata():
                async with repository._pool.connection() as conn:
                    await conn.execute("update business_flow_content_heads set snapshot_metadata="
                        "jsonb_set(snapshot_metadata,'{total_count}','3'::jsonb)")

            client.portal.call(corrupt_metadata)
            corrupted = client.get("/runtime/snapshots/manifest", params=params, headers=headers)
            assert corrupted.status_code == 404 and corrupted.json()["code"] == "runtime_flow_manifest_missing"
            client.portal.call(restore_metadata)
            saved = client.portal.call(state)

            original = repository.register_flow_content_read
            registrations = []

            async def intervening_write(read, **kwargs):
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await acquire_scope(cur, DependencyScope(org_id="local", project_ids=("project-1",)), write=True)
                registrations.append(read)
                return await original(read, **kwargs)

            monkeypatch.setattr(repository, "register_flow_content_read", intervening_write)
            client.app.state.runtime_snapshot_cache = RuntimeSnapshotCache()
            rejected = client.get("/runtime/snapshots", params=params, headers=headers)
            assert registrations and rejected.status_code == 503
            assert rejected.json()["code"] == "runtime_snapshot_unavailable"
            assert client.portal.call(state)[:2] == saved[:2]
            assert not client.app.state.runtime_snapshot_cache._entries
            stale = client.get("/runtime/snapshots/manifest", params=params, headers=headers)
            assert stale.status_code == 404 and stale.json()["code"] == "runtime_flow_manifest_missing"

            # An encoder failure must also reap its overlapping registration;
            # leaving it alive could hold database resources past the response.
            from anyio import from_thread

            from business_api import runtime_snapshot_transfer as transfer
            from business_api.read_models import ReadModelUnavailable

            registration_started = asyncio.Event()
            registration_closed = []

            async def pending_registration(*args, **kwargs):
                registration_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    registration_closed.append(True)

            async def require_started():
                await asyncio.wait_for(registration_started.wait(), 5)

            def failed_encoding(*args, **kwargs):
                from_thread.run(require_started)
                raise ReadModelUnavailable("injected encoding failure")

            monkeypatch.setattr(repository, "register_flow_content_read", pending_registration)
            monkeypatch.setattr(transfer, "encode_flow_bundle", failed_encoding)
            failed = client.get("/runtime/snapshots", params=params, headers=headers)
            assert failed.status_code == 503
            assert failed.json()["code"] == "runtime_snapshot_unavailable"
            assert registration_closed == [True]
            assert not client.app.state.runtime_snapshot_cache._entries
    finally:
        provider.close()


@pytest.mark.parametrize("postgres_dsn", ["080", "083"], indirect=True)
@pytest.mark.parametrize("scope_key", ["project-1", "__org__"])
@pytest.mark.parametrize("financial_ready", [False, True])
def test_flow_notification_keeps_data_root_and_digest_rows(postgres_dsn, monkeypatch, scope_key, financial_ready):
    import asyncio
    import selectors

    from business_api.change_events import PostgresChangeEventStore
    from business_api.models import UserContext
    from costflow.services.flow_bundle import read_flow_bundle
    from tests.test_business_api_runtime_events import _client, _headers

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    async def seed():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            if financial_ready:
                from tests.test_deferred_project_publication_postgres import _initial_financial

                await _initial_financial(repository)
            else:
                await _seed(repository)
        finally:
            await repository._pool.close()

    class Auth:
        async def user_from_bearer(self, token):
            return UserContext(user_id="reader", role="editor", project_ids=["project-1"])

    _run_async(seed())
    repository = PostgresBusinessRepository(postgres_dsn)
    provider = PostgresReadModelProvider(postgres_dsn)
    events = PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool)
    registered_reads = []
    original_registration = repository.register_flow_content_read

    async def observe_registration(read, **kwargs):
        result = await original_registration(read, **kwargs)
        registered_reads.append(read)
        return result

    monkeypatch.setattr(repository, "register_flow_content_read", observe_registration)
    params = {"scope_key": scope_key, "view_key": "flow", "complete_flow": "true"}
    headers = {**_headers(), "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "X-CostFlow-Flow-Root": "flow_bucket_root.v1",
               "X-CostFlow-Flow-Row-Hash": "flow_row_buckets.v1"}
    try:
        with _client(events, repository=repository, provider=provider, auth_backend=Auth(),
                     backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
            def complete():
                with client.stream("GET", "/runtime/snapshots", params=params, headers=headers) as response:
                    assert response.status_code == 200, response.read()
                    return read_flow_bundle(response.iter_raw())

            async def nodes():
                async with repository._pool.connection() as conn:
                    return await (await conn.execute("select scope_hash,row_id,row_hash,xmin::text as physical "
                        "from business_flow_content_nodes order by scope_hash,row_id")).fetchall()

            async def data_fence():
                async with repository._pool.connection() as conn:
                    rows = await (await conn.execute("select to_jsonb(head)->>'data_input_hash' as data_input_hash,"
                        "input_hash,to_jsonb(head) ? 'data_input_hash' as supported from business_flow_content_heads head")).fetchall()
                    assert len(rows) == 1
                    return rows[0]

            async def notify():
                async with repository._pool.connection() as conn:
                    await conn.execute("insert into business_change_events(event_id,scope_key,audit_id,operation_id,diagnostics_id,"
                        "operation,entity_type,revision_scope,revision,actor_id,content_hash) values "
                        "('notice','project-1','notice-audit','notice-op','notice-diag','update','source_metadata','row',1,'test',%s)",
                        ("a" * 64,))

            before = complete()
            details = before["payload"]["presentation"]["metadata"]
            assert details["scope_status_summary"]["schema_version"] == (
                "scope_status_summary.v1" if financial_ready else "scope_status_flow_only.v1")
            if financial_ready:
                assert details["financial_contract"]["content_hash"] == details["scope_status_summary"]["financial_contract_content_hash"]
            from business_api.runtime_snapshot_transfer import bind_flow_data_revision
            from costflow.services.flow_bucket_hash import _hash
            from costflow.services.scope_status_summary import ScopeStatusSummaryError

            binding = {"projection_revision": before["revision"], "presentation": {"metadata": details}}
            if financial_ready:
                rebound = bind_flow_data_revision(binding)
                assert rebound["presentation"]["metadata"]["financial_contract"] is details["financial_contract"]
                wrong = {**details["scope_status_summary"], "financial_contract_revision": "wrong-financial-generation"}
                wrong["content_hash"] = _hash({key: value for key, value in wrong.items() if key != "content_hash"})
                with pytest.raises(ScopeStatusSummaryError, match="financial binding"):
                    bind_flow_data_revision({**binding, "presentation": {"metadata": {**details, "scope_status_summary": wrong}}})
                with pytest.raises(ScopeStatusSummaryError, match="financial contract is missing"):
                    bind_flow_data_revision({**binding, "presentation": {"metadata": {
                        key: value for key, value in details.items() if key != "financial_contract"}}})
            else:
                with pytest.raises(ScopeStatusSummaryError, match="unexpectedly carries"):
                    bind_flow_data_revision({**binding, "presentation": {"metadata": {**details, "financial_contract": {}}}})
            old_nodes = client.portal.call(nodes)
            old_fence = client.portal.call(data_fence)
            if old_fence["supported"]:
                assert len(old_fence["data_input_hash"]) == 64
            else:
                assert old_fence["data_input_hash"] is None
            client.portal.call(notify)
            after = complete()
            assert after["event_sequence"] > before["event_sequence"]
            assert after["revision"] == before["revision"]
            assert after["payload"]["rows"].context == before["payload"]["rows"].context
            assert after["content_hash"] == before["content_hash"]
            assert client.portal.call(nodes) == old_nodes
            assert after["payload"]["rows"] == before["payload"]["rows"]
            notified_fence = client.portal.call(data_fence)
            assert notified_fence["data_input_hash"] == old_fence["data_input_hash"]
            assert notified_fence["input_hash"] != old_fence["input_hash"]

            async def check_edit_baseline(read, root, guarded=False):
                from dataclasses import replace

                from business_api.flow_content_publication import (
                    lock_flow_content_edit_baseline,
                    prepare_flow_content_patch,
                )

                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        guard = (await acquire_scope(cur, DependencyScope(project_ids=("project-1",),
                            write_project_ids=("project-1",), comparison_project_ids=()), write=True)) if guarded else None
                        head = await lock_flow_content_edit_baseline(cur, read, expected_root=root, dependency_guard=guard)
                        # Prepare, but do not publish, a metadata-only receipt.
                        # This exercises the data-fence entry to the real patch
                        # preparer without inventing a financial mutation.
                        from scripts.phase9_projection_performance_collect import _RunSqlObserver

                        observed = _RunSqlObserver(cur)
                        prepared = await prepare_flow_content_patch(observed, scope=read.scope, expected_root=root,
                            target_context=head["edit_context"], event_sequence=head["event_sequence"] + 1,
                            before_rows=[], baseline_read=read, dependency_guard=guard)
                        assert observed.statement_count == prepared.sql_statement_count == prepared.rows_read == 2 + int(guarded)
                        assert prepared.hash_rows_read == 0
                        assert prepared.changes["target_manifest"]["root"] == root
                        with pytest.raises(ValueError, match="another scope"):
                            await prepare_flow_content_patch(cur, scope=read.scope, expected_root=root,
                                target_context=head["edit_context"], event_sequence=head["event_sequence"] + 1,
                                before_rows=[], baseline_read=replace(read, scope=replace(read.scope, role="another-role")))
                        if guarded:
                            preheld = await acquire_scope(cur, guard.scope, write=True)
                            with pytest.raises(ReadModelUnavailable, match="newly acquired write guard"):
                                await lock_flow_content_edit_baseline(cur, read, expected_root=root, dependency_guard=preheld)
                            # Source/projection changes are never whitelisted as
                            # bookkeeping, even under a valid project guard.
                            await cur.execute("update business_projection_revisions set revision=revision+1 where projection_key='flow'")
                            with pytest.raises(ReadModelUnavailable, match="data inputs changed"):
                                await lock_flow_content_edit_baseline(cur, read, expected_root=root, dependency_guard=guard)
                            await conn.rollback()
                        return head["manifest"]["root"]

            async def reject_intervening_dependency(read, root):
                from business_api.flow_content_publication import lock_flow_content_edit_baseline

                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        # Emulate an already-advanced dependency before this
                        # operation acquires its own real write guard. Roll it
                        # back so the fixture's subsequent API checks are clean.
                        await cur.execute("insert into business_dependency_revisions(org_id,scope_key,revision) "
                            "values('local','project:project-1',1) on conflict(org_id,scope_key) do update "
                            "set revision=business_dependency_revisions.revision+1")
                        guard = await acquire_scope(cur, DependencyScope(project_ids=("project-1",),
                            write_project_ids=("project-1",), comparison_project_ids=()), write=True)
                        with pytest.raises(ReadModelUnavailable, match="dependency baseline advanced"):
                            await lock_flow_content_edit_baseline(cur, read, expected_root=root, dependency_guard=guard)
                        await conn.rollback()

            if old_fence["supported"]:
                # The original pre-notification data fence remains admissible;
                # this does not bypass the separately tested delivery cursor.
                assert client.portal.call(check_edit_baseline, registered_reads[0], after["content_hash"]) == after["content_hash"]
                assert client.portal.call(check_edit_baseline, registered_reads[0], after["content_hash"], True) == after["content_hash"]
                client.portal.call(reject_intervening_dependency, registered_reads[0], after["content_hash"])
                assert client.portal.call(data_fence) == notified_fence
            else:
                with pytest.raises(ReadModelUnavailable, match="registered data input fence"):
                    client.portal.call(check_edit_baseline, registered_reads[0], after["content_hash"])

            async def publish_before_delivery():
                from business_api.flow_projection_jobs import (
                    _next_flow_revision,
                    _publish_flow_output,
                )

                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute("select source_key,source_batch_id,detail_rows,rollup_rows,leaf_rows "
                            "from business_flow_projection_outputs order by output_revision desc limit 1")
                        previous = await cur.fetchone()
                        next_revision = await _next_flow_revision(cur)
                        await _publish_flow_output(cur, output_revision=next_revision, **previous)

            # A committed background publication can precede its notification.
            # Exercise actual API registration, not just the digest helper.
            client.portal.call(publish_before_delivery)
            if old_fence["supported"]:
                # The root is still current in the digest table, but its input
                # generation is stale. Root equality must not bless the edit.
                with pytest.raises(ReadModelUnavailable, match="data inputs changed"):
                    client.portal.call(check_edit_baseline, registered_reads[-1], after["content_hash"])
            newer = complete()
            assert int(newer["revision"]) > int(after["revision"])
            assert newer["event_sequence"] == after["event_sequence"]
            assert newer["content_hash"] != after["content_hash"]
            assert newer["payload"]["rows"] == after["payload"]["rows"]
            assert client.portal.call(nodes) == old_nodes
            next_fence = client.portal.call(data_fence)
            if old_fence["supported"]:
                assert next_fence["data_input_hash"] != old_fence["data_input_hash"]
    finally:
        provider.close()


@pytest.mark.parametrize("postgres_dsn", ["084"], indirect=True)
@pytest.mark.parametrize("scope_key", ["project-1", "__org__", "project-1-contract", "__org__-selected", "__org__-selected-multiple", "project-1-mixed", "__org__-restricted", "__org__-peer-profile", "project-1-template", "__org__-template"])
def test_scalar_edit_full_flow_context_binding(postgres_dsn, monkeypatch, scope_key, record_property, tmp_path):
    import asyncio
    import json
    import selectors
    import uuid

    from business_api.change_events import PostgresChangeEventStore
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext
    from costflow.services.flow_bundle import read_flow_bundle
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    from tests.test_business_api_runtime_events import _client, _headers
    from tests.test_deferred_project_publication_postgres import _initial_financial

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")
    template_hash = scope_key.endswith("-template")
    if template_hash:
        scope_key = scope_key.removesuffix("-template")
    different_profile = scope_key == "__org__-peer-profile"
    restricted = scope_key in {"__org__-restricted", "__org__-peer-profile"}
    user = UserContext(user_id="editor", role="editor" if restricted else "super_admin",
                       project_ids=["project-1"] if restricted else [])
    if restricted:
        scope_key = "__org__"
    mixed_scopes = scope_key == "project-1-mixed"
    if mixed_scopes:
        scope_key = "project-1"
    selected_projects = (["deferred-peer", "project-1"] if scope_key == "__org__-selected-multiple" else
                         ["project-1"] if scope_key == "__org__-selected" else [])
    if selected_projects:
        scope_key = "__org__"
    contract_case = scope_key == "project-1-contract"
    if contract_case:
        scope_key = "project-1"

    async def seed_contract(conn):
        await conn.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,contract_amount) "
                           "values('local','flow-contract','project-1','Flow contract',100)")
        await conn.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,scope_cost_code,split_amount) "
                           "values('local','flow-allocation','flow-contract','project-1','01-01-0010',100)")

    async def seed():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository, seed_extension=seed_contract if contract_case else None)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    if mixed_scopes:
                        # Hidden projects are searchable in FLOW even without
                        # a financial publication. Full and incremental reads
                        # must use the same generation for this catalog.
                        await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                          "values('local','hidden-site','Hidden site')")
                        await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                          "values('local','hidden-site','no')")
                    await cur.execute("update business_flow_projection_leaf_rows set warning_flags='[\"unrecognized_cost_code\"]'::jsonb "
                                      "where org_id='local' and row_id='published-1-1'")
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                        before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
        finally:
            await repository._pool.close()

    peer_user = UserContext(user_id="peer", role="super_admin" if different_profile else user.role,
                            project_ids=[] if different_profile else user.project_ids) if restricted else user

    authenticated_users = []

    class Auth:
        async def user_from_bearer(self, token):
            resolved = peer_user if token == "peer-token" else user
            authenticated_users.append(resolved.user_id)
            return resolved

    import business_api.app as api

    actual_stream = api.sse_event_stream
    async def one_frame(*args, **kwargs):
        stream = actual_stream(*args, **kwargs)
        try:
            if kwargs.get("through_event_id") is None:
                yield await anext(stream)
            else:
                async for frame in stream:
                    yield frame
        finally:
            await stream.aclose()
    monkeypatch.setattr(api, "sse_event_stream", one_frame)

    _run_async(seed())
    repository = PostgresBusinessRepository(postgres_dsn)
    provider = PostgresReadModelProvider(postgres_dsn)
    events = PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool)
    headers = {**_headers(), "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "X-CostFlow-Flow-Root": "flow_bucket_root.v1",
               "X-CostFlow-Flow-Row-Hash": "flow_template_row_buckets.v1" if template_hash else "flow_row_buckets.v1",
               "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION}
    try:
        with _client(events, repository=repository, provider=provider, auth_backend=Auth(),
                     backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
            peer_headers = {**headers, "Authorization": "Bearer peer-token"} if restricted else headers

            def complete(request_headers=None):
                request_headers = headers if request_headers is None else request_headers
                with client.stream("GET", "/runtime/snapshots", params={"scope_key": scope_key, "view_key": "flow",
                                   "complete_flow": "true", "project_ids": selected_projects}, headers=request_headers) as response:
                    assert response.status_code == 200, response.read()
                    bundle = read_flow_bundle(response.iter_raw())
                preferences = client.get("/runtime/flow/preferences", params={"scope_key": scope_key}, headers=request_headers)
                assert preferences.status_code == 200
                bundle["payload"]["preferences"] = preferences.json()["preferences"]
                return bundle

            def differences(before, after, path=""):
                from collections.abc import Mapping

                if isinstance(before, Mapping) and isinstance(after, Mapping):
                    return [part for key in sorted(before.keys() | after.keys())
                            for part in differences(before.get(key), after.get(key), path + "/" + key)]
                return [path] if before != after else []

            baseline = complete()
            legacy_headers = {**headers, "X-CostFlow-Flow-Row-Hash": "flow_row_buckets.v1"}
            legacy_baseline = complete(legacy_headers) if template_hash and scope_key == "__org__" else None
            if restricted:
                # project_ids are legacy edit scope, not a read restriction.
                summary = baseline["payload"]["presentation"]["metadata"]["scope_status_summary"]
                assert "deferred-peer" in summary["scope"]["authorized_project_ids"]
            from costflow.services.flow_row_store import FlowEditBindings

            decoded_edit_row = next(row for row in baseline["payload"]["rows"] if row["row_key"] == "published-1-0")
            assert isinstance(decoded_edit_row["field_mutations"], FlowEditBindings)
            decoded_note_route = decoded_edit_row["field_mutations"]["remark"]
            assert decoded_note_route["entity_id"] == "published-1-0"
            assert decoded_note_route["payload"]["project_id"] == "project-1"
            if scope_key in {"project-1", "__org__"}:
                from costflow.services.cloud_runtime import (
                    CloudScope,
                    HttpCloudRuntime,
                    HttpxCloudRuntimeAdapter,
                    MutationCommand,
                    SessionReady,
                    SnapshotEnvelope,
                    VerifiedSnapshotStore,
                    _manifest_from_payload,
                )
                from tests.test_cloud_runtime import _Adapter, _Protector

                class RuntimeAdapter(_Adapter):
                    def ensure_session_ready(self):
                        return SessionReady("editor", "session", True)

                # Both supported request scopes may have identical content roots.
                # Route by the explicit project selection as well as the base root.
                if scope_key == "project-1":
                    with client.stream("GET", "/runtime/snapshots", params={"scope_key": scope_key, "view_key": "flow",
                            "complete_flow": "true", "project_ids": [scope_key]}, headers=headers) as alternate_response:
                        assert alternate_response.status_code == 200
                        alternate = read_flow_bundle(alternate_response.iter_raw())
                    assert alternate["payload"]["rows"].bucket_index.root == baseline["payload"]["rows"].bucket_index.root
                    with client.stream("GET", "/runtime/snapshots", params={"scope_key": "__org__", "view_key": "flow",
                            "complete_flow": "true"}, headers=headers) as org_response:
                        assert org_response.status_code == 200
                        read_flow_bundle(org_response.iter_raw())
                if mixed_scopes:
                    for selection in (["project-1"], ["deferred-peer", "project-1"]):
                        with client.stream("GET", "/runtime/snapshots", params={"scope_key": "__org__", "view_key": "flow",
                                "complete_flow": "true", "project_ids": selection}, headers=headers) as selected_response:
                            assert selected_response.status_code == 200
                            read_flow_bundle(selected_response.iter_raw())
                if mixed_scopes:
                    async def verify_batch_baselines():
                        from business_api.scalar_flow_content import capture_flow_change_baselines

                        async with repository._pool.connection() as conn:
                            async with conn.cursor() as cur:
                                first_project = await capture_flow_change_baselines(cur, user=user, project_ids=("project-1",))
                                peer_project = await capture_flow_change_baselines(cur, user=user, project_ids=("deferred-peer",))
                                combined = await capture_flow_change_baselines(cur, user=user,
                                    project_ids=("project-1", "deferred-peer", "project-1"))
                                def identities(reads):
                                    return {read.scope.scope_hash for read, _ in reads}
                                assert len(first_project) == 5 and len(peer_project) == 2
                                assert identities(combined) == identities(first_project) | identities(peer_project)
                                assert len(combined) == len(identities(combined))
                                assert await capture_flow_change_baselines(cur, user=user, project_ids=()) == ()
                                await cur.execute("savepoint stale_flow_input")
                                await cur.execute("update business_projection_revisions set revision=revision+1 where projection_key='flow'")
                                assert cur.rowcount == 1
                                assert await capture_flow_change_baselines(cur, user=user,
                                    project_ids=("project-1", "deferred-peer")) == ()
                                await cur.execute("rollback to savepoint stale_flow_input")
                                await cur.execute("release savepoint stale_flow_input")
                                from business_api.dependency_scopes import lock_source_import_inputs
                                from business_api.source_flow_preparation import (
                                    prepare_source_flow_images,
                                )

                                await lock_source_import_inputs(cur, org_id=user.org_id)
                                await cur.execute("savepoint source_preparation")
                                await cur.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,"
                                    "entity_key,idempotency_key,operation,entity_type,base_revision,revision) values "
                                    "('prepare-source','prepare-operation','test',%s,'source_rows:ramp','prepare-source',"
                                    "'import','source_rows',0,1)", (user.user_id,))
                                prepared = await prepare_source_flow_images(cur, user=user,
                                    operation_id="prepare-operation", audit_id="prepare-source",
                                    source_records=(("ramp", "published-1"), ("ramp", "published-1")),
                                    project_ids=("project-1", "deferred-peer"))
                                assert prepared["scope_count"] == 5
                                # Five scopes share two project images and two organization images.
                                assert prepared["unique_image_count"] == 4
                                await cur.execute("select content_hash,body_gzip from business_source_flow_preparations "
                                    "where org_id='local' and operation_id='prepare-operation'")
                                saved = await cur.fetchone()
                                import gzip
                                import hashlib

                                raw = gzip.decompress(bytes(saved["body_gzip"]))
                                assert hashlib.sha256(raw).hexdigest() == saved["content_hash"] == prepared["content_hash"]
                                document = json.loads(raw)
                                assert document["source_records"] == [["ramp", "published-1"]]
                                assert len(document["images"]) == 4
                                for binding in document["scopes"]:
                                    assert binding["root"] == dict((read.scope.scope_hash, root) for read, root in combined)[binding["scope_hash"]]
                                    assert len(binding["rows"]) == 2
                                    assert set(binding["rows"]) <= document["images"].keys()
                                assert len(saved["body_gzip"]) < len(raw)
                                from psycopg.errors import UniqueViolation

                                await cur.execute("savepoint duplicate_preparation")
                                with pytest.raises(UniqueViolation):
                                    await prepare_source_flow_images(cur, user=user,
                                        operation_id="prepare-operation", audit_id="prepare-source",
                                        source_records=(("ramp", "published-1"),), project_ids=("project-1",))
                                await cur.execute("rollback to savepoint duplicate_preparation")
                                await cur.execute("release savepoint duplicate_preparation")
                                with pytest.raises(ValueError, match="matching import operation"):
                                    await prepare_source_flow_images(cur, user=user,
                                        operation_id="unrelated-operation", audit_id="prepare-source",
                                        source_records=(("ramp", "published-1"),), project_ids=("project-1",))
                                await cur.execute("update source_transactions set payee='Changed after capture' "
                                    "where source_key='ramp' and record_key='published-1'")
                                assert all(row["values"]["payee"] != 'Changed after capture' for row in document["images"].values())
                                await cur.execute("select body_gzip from business_source_flow_preparations "
                                    "where org_id='local' and operation_id='prepare-operation'")
                                assert bytes((await cur.fetchone())["body_gzip"]) == bytes(saved["body_gzip"])
                                await cur.execute("rollback to savepoint source_preparation")
                                await cur.execute("select count(*) as count from business_source_flow_preparations")
                                assert (await cur.fetchone())["count"] == 0
                                await cur.execute("release savepoint source_preparation")

                    client.portal.call(verify_batch_baselines)
                flow_scope = CloudScope("editor", "local", scope_key, "flow", tuple(selected_projects))
                first = SnapshotEnvelope(_manifest_from_payload(flow_scope, baseline), baseline["payload"])
                adapter = RuntimeAdapter([first.manifest], [first])
                cache = VerifiedSnapshotStore(tmp_path / "note-flow.sqlite", protector=_Protector())
                runtime = HttpCloudRuntime(adapter, cache=cache)
                runtime.load_authoritative_snapshot(flow_scope)
                from costflow.services.cloud_view_authority import (
                    CloudAuthorityState,
                    validate_view_snapshot,
                )

                display_state = CloudAuthorityState()
                display_state.restore(flow_scope, validate_view_snapshot(first, expected_scope=flow_scope),
                                      generation=display_state.begin(flow_scope))
                preference_state = CloudAuthorityState()
                preference_state.restore(flow_scope, display_state.current(flow_scope), generation=preference_state.begin(flow_scope))
                preferred = preference_state.apply_preference_update(flow_scope, preferences={"hidden": ["remark"]}, revision="2")
                assert preferred.content_hash == first.manifest.content_hash
                assert preferred.rows is first.payload["rows"]
                legacy_holder = [SnapshotEnvelope(_manifest_from_payload(flow_scope, legacy_baseline), legacy_baseline["payload"])] if legacy_baseline else []
                peer_scope = CloudScope(peer_user.user_id, "local", scope_key, "flow", tuple(selected_projects))
                peer_baseline = complete(peer_headers) if restricted else baseline
                peer_first = SnapshotEnvelope(_manifest_from_payload(peer_scope, peer_baseline), peer_baseline["payload"])
                assert peer_first.manifest.content_hash == first.manifest.content_hash
                if restricted:
                    assert set(authenticated_users) == {"editor", "peer"}
                    assert peer_scope.account_id != flow_scope.account_id

                class PeerRuntimeAdapter(RuntimeAdapter):
                    def ensure_session_ready(self):
                        return SessionReady(peer_user.user_id, "peer-session", True)

                peer_adapter = PeerRuntimeAdapter([peer_first.manifest], [peer_first])
                peer_cache = VerifiedSnapshotStore(tmp_path / "peer-flow.sqlite", protector=_Protector())
                peer_runtime = HttpCloudRuntime(peer_adapter, cache=peer_cache)
                peer_runtime.load_authoritative_snapshot(peer_scope)

                def apply_runtime_ack(response, *, field="remark"):
                    ack = HttpxCloudRuntimeAdapter._mutation_result(response.model_dump(mode="json"))
                    adapter.submit_mutation = lambda command, expected_user_id: ack
                    mutation_id = ack.payload["committed_delta"]["client_mutation_id"]
                    command = MutationCommand("update", "split_row", "published-1-0", field_key=field,
                        expected_revision=str(int(response.revision) - 1), client_mutation_id=mutation_id,
                        idempotency_key=mutation_id)
                    from copy import deepcopy

                    from costflow.services.scalar_edit_delta import (
                        value_hash,
                        verified_scalar_delta,
                    )
                    from costflow.services.scalar_flow_delta import prepare_scalar_flow_candidate

                    base_snapshot = cache.load_current(flow_scope)
                    delta = ack.payload["committed_delta"]
                    item = delta["projects"]["project-1"]
                    def selected_patch(value):
                        matches = [patch for patch in value["flow_scope_patches"]
                            if patch["receipt"]["base_root"] == base_snapshot.manifest.content_hash
                            and patch["project_ids"] == selected_projects
                            and patch.get("scope_key", "project-1") == scope_key]
                        match, = matches
                        return match

                    bound_event = next(e for e in ack.scope_events if e.scope_key == "project-1")
                    assert prepare_scalar_flow_candidate(base_snapshot, item, operation_id=delta["operation_id"],
                        publication=delta["flow_publication"], event=bound_event) is not None
                    # Same-root scopes with different selections are distinct.
                    # Corrupt the patch this client actually consumes, including
                    # template rows, rather than an unused same-root sibling.
                    invalid_metadata = deepcopy(item)
                    selected_patch(invalid_metadata)["target_context"]["payload_metadata"]["shared_refs"][
                        '["presentation","metadata","source_projection_coverage"]'] = "0" * 64
                    with pytest.raises(ValueError):
                        prepare_scalar_flow_candidate(base_snapshot, invalid_metadata, operation_id=delta["operation_id"],
                            publication=delta["flow_publication"], event=bound_event)
                    invalid_selection = deepcopy(item)
                    for patch in invalid_selection["flow_scope_patches"]:
                        if patch["project_ids"] != selected_projects:
                            patch["target_context"]["payload_metadata"]["shared_refs"][
                                '["presentation","metadata","source_projection_coverage"]'] = "0" * 64
                    assert prepare_scalar_flow_candidate(base_snapshot, invalid_selection, operation_id=delta["operation_id"],
                        publication=delta["flow_publication"], event=bound_event) is not None
                    if scope_key == "__org__" and not selected_projects:
                        from costflow.services.flow_bucket_hash import _hash

                        replacement_item = deepcopy(item)
                        replacement_patch = selected_patch(replacement_item)
                        replacement_patch["schema_version"] = "flow_scope_patch.v3"
                        replacement_patch.setdefault("source_projection_coverage",
                            deepcopy(base_snapshot.payload["presentation"]["metadata"]["source_projection_coverage"]))
                        assert prepare_scalar_flow_candidate(base_snapshot, replacement_item,
                            operation_id=delta["operation_id"], publication=delta["flow_publication"], event=bound_event) is not None
                        for fault in ("body", "rehashed_body", "unrelated_reference", "scope", "old_version", "reference_shape"):
                            invalid_coverage = deepcopy(replacement_item)
                            altered = selected_patch(invalid_coverage)
                            refs = altered["target_context"]["payload_metadata"]["shared_refs"]
                            if fault in {"body", "rehashed_body"}:
                                altered["source_projection_coverage"] = {**altered["source_projection_coverage"], "source_count": 999}
                                if fault == "rehashed_body":
                                    refs['["presentation","metadata","source_projection_coverage"]'] = _hash(altered["source_projection_coverage"])
                            elif fault == "unrelated_reference":
                                refs['["candidate_sources"]'] = "0" * 64
                            elif fault == "scope":
                                altered["scope_key"] = "project-1"
                            elif fault == "reference_shape":
                                altered["target_context"]["payload_metadata"]["shared_refs"] = []
                            else:
                                altered["schema_version"] = "flow_scope_patch.v2"
                            if fault in {"scope", "old_version", "body", "reference_shape"}:
                                invalid_ack = deepcopy(ack.payload)
                                invalid_ack["committed_delta"]["projects"]["project-1"] = invalid_coverage
                                with pytest.raises(ValueError):
                                    verified_scalar_delta(invalid_ack, value_hash(invalid_ack))
                            else:
                                with pytest.raises(ValueError):
                                    prepare_scalar_flow_candidate(base_snapshot, invalid_coverage,
                                        operation_id=delta["operation_id"], publication=delta["flow_publication"], event=bound_event)
                    for key, value in (("operation_id", "wrong-operation"), ("target_revision", "999999"),
                                       ("changed_bucket_hashes", {"256": "0" * 64})):
                        invalid = deepcopy(ack.payload)
                        invalid["committed_delta"]["projects"]["project-1"]["flow_scope_patches"][0]["receipt"][key] = value
                        with pytest.raises(ValueError):
                            verified_scalar_delta(invalid, value_hash(invalid))
                    invalid_item = deepcopy(item)
                    next(patch for patch in invalid_item["flow_scope_patches"] if patch["project_ids"] == selected_projects and patch.get("scope_key", "project-1") == scope_key
                        and patch["target_context"].get("row_hash_schema", "") == baseline["payload"]["rows"].context.get("row_hash_schema", ""))["receipt"]["target_root"] = "0" * 64
                    with pytest.raises(ValueError, match="target root"):
                        prepare_scalar_flow_candidate(base_snapshot, invalid_item, operation_id=delta["operation_id"],
                            publication=delta["flow_publication"], event=next(e for e in ack.scope_events if e.scope_key == "project-1"))
                    assert cache.load_current(flow_scope).manifest == base_snapshot.manifest
                    applied_ack = runtime.submit_mutation(command, expected_user_id="editor")
                    import costflow.services.cloud_view_authority as view_authority
                    from costflow.services.cloud_runtime import ChangeEvent

                    display_delta, = applied_ack.flow_display_deltas
                    display_event = ChangeEvent(display_delta.envelope.manifest.event_sequence, flow_scope,
                        display_delta.envelope.manifest.revision, display_delta.envelope.manifest.content_hash,
                        "snapshot_reloaded", payload=display_delta.envelope.payload, flow_display_delta=display_delta)
                    validated_ids = []
                    validate_row = view_authority._validate_row
                    def observe_changed_row(row):
                        validated_ids.append(row["row_key"])
                        return validate_row(row)
                    with monkeypatch.context() as changed_only:
                        changed_only.setattr(view_authority, "_validate_row", observe_changed_row)
                        displayed = display_state.apply_flow_incremental(flow_scope, display_event)
                    assert validated_ids == ["published-1-0"]
                    assert displayed.rows is display_delta.envelope.payload["rows"]
                    assert displayed.content_hash == display_delta.envelope.manifest.content_hash
                    loaded = runtime.load_cached_complete_snapshot(flow_scope)
                    assert loaded is not None
                    assert (adapter.manifest_calls, adapter.snapshot_calls) == (1, 1)
                    assert cache.load(loaded.manifest).payload["rows"].bucket_index.root == loaded.manifest.content_hash
                    from costflow.services.cloud_runtime import ChangeEvent
                    from tests.test_deferred_project_publication_postgres import _rows

                    async def read_event():
                        return (await _rows(repository,
                            "select delivery_sequence,previous_scope_sequence,operation_id,revision,content_hash,authoritative_result,"
                            "operation,entity_type,entity_id,field_key from business_change_events "
                            "where audit_id=%s and scope_key='project-1'", (response.audit_id,)))[0]
                    if different_profile:
                        async def read_profile_heads():
                            return await _rows(repository,
                                "select scope_identity->>'role' as role,manifest->>'root' as root "
                                "from business_flow_content_heads where org_id='local' "
                                "and scope_identity->>'scope_key'='__org__'")
                        profile_heads = client.portal.call(read_profile_heads)
                        assert {head["role"] for head in profile_heads} == {"editor", "super_admin"}
                        assert {head["root"] for head in profile_heads} == {loaded.manifest.content_hash}
                    row = client.portal.call(read_event)
                    event = ChangeEvent(sequence=row["delivery_sequence"], scope=flow_scope, scope_key="project-1", revision=str(row["revision"]),
                        content_hash=row["content_hash"], payload=row["authoritative_result"], event_type="mutation",
                        client_mutation_id=mutation_id, previous_scope_sequence=row["previous_scope_sequence"],
                        **{key: row[key] for key in ("operation_id", "operation", "entity_type", "entity_id", "field_key")})
                    from costflow.services.cloud_runtime import _iter_sse_events

                    def no_complete_read(*args, **kwargs):
                        raise AssertionError("scalar event attempted a complete FLOW read")
                    with monkeypatch.context() as wire_check:
                        wire_check.setattr(provider, "complete_flow_projection_at_event", no_complete_read)
                        wire = client.get("/events", params={"scope_key": scope_key, "view_key": "flow",
                            "last_event_id": row["delivery_sequence"] - 1}, headers=peer_headers)
                    assert wire.status_code == 200
                    wire_event, = list(_iter_sse_events(wire.iter_lines(), scope=flow_scope, stop_event=None))
                    assert wire_event.operation_id == event.operation_id
                    assert wire_event.scope_key == "project-1"
                    event = wire_event
                    if scope_key == "__org__" and field == "remark":
                        import threading

                        race_adapter = RuntimeAdapter([base_snapshot.manifest], [base_snapshot])
                        race_adapter.submit_mutation = lambda command, expected_user_id: ack
                        race_runtime = HttpCloudRuntime(race_adapter, cache=VerifiedSnapshotStore(
                            tmp_path / ("race-" + mutation_id + ".sqlite"), protector=_Protector()))
                        race_runtime.load_authoritative_snapshot(flow_scope)
                        sse_preparing, ack_invalidated = threading.Event(), threading.Event()
                        release_sse, release_ack = threading.Event(), threading.Event()
                        prepare = race_runtime._prepare_committed_flow_candidates
                        invalidate = race_runtime._invalidate_authoritative_dependencies
                        def paused_prepare(*args, **kwargs):
                            if threading.current_thread().name == "scalar-sse":
                                sse_preparing.set()
                                assert release_sse.wait(5)
                            return prepare(*args, **kwargs)
                        def paused_invalidate(*args, **kwargs):
                            result = invalidate(*args, **kwargs)
                            if threading.current_thread().name == "scalar-ack":
                                ack_invalidated.set()
                                assert release_ack.wait(5)
                            return result
                        results, failures = {}, []
                        def apply(name, call):
                            try:
                                results[name] = call()
                            except BaseException as exc:
                                failures.append(exc)
                        with monkeypatch.context() as race:
                            race.setattr(race_runtime, "_prepare_committed_flow_candidates", paused_prepare)
                            race.setattr(race_runtime, "_invalidate_authoritative_dependencies", paused_invalidate)
                            sse_thread = threading.Thread(name="scalar-sse", target=apply,
                                args=("sse", lambda: race_runtime._try_apply_scalar_flow_event(flow_scope, event)))
                            ack_thread = threading.Thread(name="scalar-ack", target=apply,
                                args=("ack", lambda: race_runtime.submit_mutation(command, expected_user_id="editor")))
                            try:
                                sse_thread.start()
                                assert sse_preparing.wait(5)
                                ack_thread.start()
                                ack_invalidated.wait(.25)
                                release_sse.set()
                                sse_thread.join(5)
                                release_ack.set()
                                ack_thread.join(5)
                                assert not sse_thread.is_alive() and not ack_thread.is_alive()
                                assert not failures, failures
                                assert results["sse"], "concurrent ACK invalidation discarded the verified SSE delta"
                                assert results["ack"].flow_display_deltas
                                assert race_runtime.peek_verified_snapshot(flow_scope).manifest.content_hash == loaded.manifest.content_hash
                                assert (race_adapter.manifest_calls, race_adapter.snapshot_calls) == (1, 1)
                            finally:
                                release_sse.set()
                                release_ack.set()
                                sse_thread.join(5)
                                if ack_thread.ident is not None:
                                    ack_thread.join(5)
                                race_runtime.close()
                    peer_event, = list(_iter_sse_events(wire.iter_lines(), scope=peer_scope, stop_event=None))
                    peer_adapter.event_streams.append([peer_event])
                    peer_base = peer_cache.load_current(peer_scope)
                    stream = peer_runtime.subscribe_scope_changes(peer_scope,
                        last_event_id=peer_base.manifest.event_sequence)
                    received = next(stream)
                    stream.close()
                    assert received.event_type == "snapshot_reloaded" and received.content_hash == loaded.manifest.content_hash
                    peer_current = peer_cache.load_current(peer_scope)
                    assert peer_current.payload["rows"].bucket_index.root == loaded.manifest.content_hash
                    from costflow.services.source_flow_delta import replay_flow_snapshot

                    with monkeypatch.context() as replay_check:
                        replay_check.setattr(provider, "complete_flow_projection_at_event", no_complete_read)
                        history = client.get("/events", params={
                            "scope_key": peer_scope.project_id, "view_key": "flow",
                            "project_ids": list(peer_scope.project_ids),
                            "last_event_id": peer_base.manifest.event_sequence,
                            "through_event_id": peer_current.manifest.event_sequence,
                        }, headers=peer_headers)
                    assert history.status_code == 200 and history.headers["X-CostFlow-Event-Replay"] == "range.v1"
                    events = list(_iter_sse_events(history.iter_lines(), scope=peer_scope, stop_event=None))
                    assert events and events[-1].operation_id == peer_event.operation_id
                    replayed = replay_flow_snapshot(peer_base, peer_current.manifest, events)
                    assert replayed is not None and replayed.manifest == peer_current.manifest
                    assert (peer_adapter.manifest_calls, peer_adapter.snapshot_calls) == (1, 1)
                    assert runtime._try_apply_scalar_flow_event(flow_scope, event) == ()
                    # A late ACK after SSE must retain verified freshness without
                    # rewriting buckets or reloading a complete generation.
                    if not restricted:
                        peer_adapter.submit_mutation = lambda command, expected_user_id: ack
                        peer_runtime.submit_mutation(command, expected_user_id="editor")
                        assert peer_runtime._scope_versions(peer_scope)[0] == peer_runtime._scope_versions(peer_scope)[1]
                    assert peer_cache.load_current(peer_scope).manifest.content_hash == loaded.manifest.content_hash
                    assert (peer_adapter.manifest_calls, peer_adapter.snapshot_calls) == (1, 1)
                    if legacy_holder:
                        from costflow.services.scalar_flow_delta import assemble_flow_candidate

                        old = legacy_holder[0]
                        legacy_patch = next(patch for patch in item["flow_scope_patches"]
                            if patch["receipt"]["base_root"] == old.manifest.content_hash)
                        legacy_holder[0] = assemble_flow_candidate(old, legacy_patch,
                            event_sequence=loaded.manifest.event_sequence)
                        assert legacy_holder[0].payload["rows"] == loaded.payload["rows"]
                        assert legacy_holder[0].manifest.content_hash != loaded.manifest.content_hash
                    return loaded

            assert next(row for row in baseline["payload"]["rows"] if row["row_key"] == "published-1-1")["values"]["warning_flags"] == ["unrecognized_cost_code"]
            edit_cases = (("attributed_contract", "flow-allocation", "", ""),) if contract_case else (
                    ("remark", "Note delta", "Second note delta", "rolled back note"),
                    ("split_amount", "35.75", "40.25", "999"),
                    ("recognized_cost_code", "01-01-0000", "01-00-0000", "01-01-0010"),
                    ("include_in_dynamic", "no", "yes", "yes"),
                    ("recognized_vendor_name", "Recipient B", "Recipient A", "Recipient A"),
                    ("recognized_vendor_name", "Unlisted recipient", "Recipient A", "Recipient B"))
            for position, (field, value, next_value, failed_value) in enumerate(edit_cases, 1):
                revision = position * 2 - 1
                if field == "recognized_vendor_name":
                    from tests.test_deferred_project_publication_postgres import _rows

                    async def peer_supplier_rows():
                        return await _rows(repository, "select *,xmin::text as physical_version from business_vendor_resolution_rows "
                            "where org_id='local' and record_key<>'published-1' order by source_key,record_key")

                    supplier_peers = client.portal.call(peer_supplier_rows)
                    assert supplier_peers
                async def commit(field=field, value=value, revision=revision):
                    assignment = {}
                    if field == "attributed_contract":
                        from tests.test_deferred_project_publication_postgres import _rows

                        rows = await _rows(repository, "select revision from cloud_contract_row_overrides where org_id='local' and row_id='published-1-0'")
                        assignment = {"expected_assignment_revision": rows[0]["revision"] if rows else 0,
                            **({"expected_allocation_revision": 1} if value else {})}
                    body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="published-1-0",
                        expected_revision=revision, client_mutation_id=uuid.uuid4().hex,
                        payload={"project_id": "project-1", "field_key": field, "new_value": value, **assignment})
                    return await repository.commit_mutation(body, user=user, impact=ImpactGraph().resolve("update", "split_row"),
                        operation_id=uuid.uuid4().hex, diagnostics_id="flow-context-binding")

                if value == "Unlisted recipient":
                    from business_api.repository import MutationRejected

                    async def rejected_state():
                        return [await _rows(repository, sql) for sql in (
                            "select * from split_rows order by row_id",
                            "select * from business_revisions order by entity_key",
                            "select * from business_flow_projection_leaf_rows order by row_id",
                            "select * from business_flow_content_heads order by scope_hash",
                            "select * from business_project_financial_heads order by org_id,project_id")]

                    before_rejection = client.portal.call(rejected_state)
                    with pytest.raises(MutationRejected, match="supplier name is not authoritative"):
                        client.portal.call(commit)
                    assert client.portal.call(rejected_state) == before_rejection
                    assert client.portal.call(peer_supplier_rows) == supplier_peers
                    continue
                result = client.portal.call(commit)
                if field == "recognized_vendor_name":
                    assert client.portal.call(peer_supplier_rows) == supplier_peers
                    edited = result.authoritative["committed_delta"]["projects"]["project-1"]["flow_leaf_change"]["upsert"]
                    previous = next(row for row in baseline["payload"]["rows"] if row["row_key"] == "published-1-0")
                    assert edited["values"]["recognized_vendor_name"] == value
                    assert edited["values"]["vendor_id"] == "B"
                    assert edited["values"]["_source_payee"] == previous["values"]["_source_payee"]
                if field == "attributed_contract":
                    edited = result.authoritative["committed_delta"]["projects"]["project-1"]["flow_leaf_change"]["upsert"]
                    previous = next(row for row in baseline["payload"]["rows"] if row["row_key"] == "published-1-0")
                    assert edited["values"]["contract_ids"] == ["flow-contract"]
                    assert "Flow contract" in edited["values"]["attributed_contract"]
                    for key in ("flow_amount", "split_amount", "_source_sw_cost_code"):
                        assert edited["values"][key] == previous["values"][key]
                footer_deltas = [result.authoritative["committed_delta"]["projects"]["project-1"]["flow_footer_delta"]]
                if scope_key in {"project-1", "__org__"}:
                    patches = result.authoritative["committed_delta"]["projects"]["project-1"].get("flow_scope_patches", [])
                    assert {tuple(patch["project_ids"]) for patch in patches} == (
                        {(), ("project-1",), ("deferred-peer", "project-1")} if mixed_scopes else
                        {(), ("project-1",)} if scope_key == "project-1" else {tuple(selected_projects)})
                    assert len(patches) == (5 if mixed_scopes else 3 if scope_key == "project-1" else 1) + bool(legacy_baseline)
                    patch = next(patch for patch in patches if patch["project_ids"] == selected_projects and patch.get("scope_key", "project-1") == scope_key
                        and patch["target_context"].get("row_hash_schema", "") == baseline["payload"]["rows"].context.get("row_hash_schema", ""))
                    receipt = patch["receipt"]
                    runtime_first = apply_runtime_ack(result, field=field)
                    assert runtime_first.manifest.content_hash == receipt["target_root"]
                    candidate = baseline["payload"]["rows"].prepare_delta(
                        base_root=receipt["base_root"], target_context=patch["target_context"],
                        target_root=receipt["target_root"],
                        changed_bucket_hashes={int(k): v for k, v in receipt["changed_bucket_hashes"].items()},
                        upserts=patch["upserts"], deletes=patch["deletes"])
                    if field == "include_in_dynamic":
                        from decimal import Decimal

                        prior_row = next(row for row in baseline["payload"]["rows"] if row["row_key"] == "published-1-0")
                        edited_row = next(row for row in candidate if row["row_key"] == "published-1-0")
                        assert edited_row["values"]["include_in_dynamic"] == "no"
                        assert edited_row["values"]["_source_include_in_dynamic"] == prior_row["values"]["_source_include_in_dynamic"]
                        assert edited_row["values"]["flow_amount"] == prior_row["values"]["flow_amount"]
                        assert len(candidate) == len(baseline["payload"]["rows"])
                        before_finance = baseline["payload"]["presentation"]["metadata"]["financial_contract"]["metrics"]
                        after_finance = candidate.context["payload_metadata"]["presentation"]["metadata"]["financial_contract"]["metrics"]
                        assert Decimal(str(after_finance["dynamic_cost"])) == (
                            Decimal(str(before_finance["dynamic_cost"])) - Decimal(str(prior_row["values"]["split_amount"])))
                if scope_key in {"project-1", "__org__"}:
                    # No complete GET between these writes. The second edit
                    # must consume the data fence published by the first.
                    import business_api.postgres_repository as repository_module
                    from tests.test_deferred_project_publication_postgres import _rows

                    async def saved_state():
                        return [await _rows(repository, sql) for sql in (
                            "select * from business_flow_content_heads order by scope_hash",
                            "select * from business_flow_content_nodes order by scope_hash,row_id",
                            "select * from business_project_financial_versions order by org_id,project_id,financial_revision",
                            "select * from business_project_financial_heads order by org_id,project_id",
                            "select * from business_project_financial_seals order by org_id,input_hash",
                            "select * from split_rows order by row_id",
                            "select * from cloud_contract_row_overrides order by row_id",
                            "select * from business_flow_projection_leaf_rows order by row_id")]

                    saved = client.portal.call(saved_state)
                    async def reject_event(*args, **kwargs):
                        raise RuntimeError("injected scalar root outbox failure")

                    with monkeypatch.context() as failure:
                        failure.setattr(repository_module, "_append_change_event", reject_event)
                        with pytest.raises(RuntimeError, match="injected scalar root outbox failure"):
                            client.portal.call(lambda value=failed_value, revision=revision, commit=commit: commit(value=value,
                                revision=revision + 1))
                    assert client.portal.call(saved_state) == saved
                    result = client.portal.call(lambda value=next_value, revision=revision, commit=commit: commit(value=value,
                        revision=revision + 1))
                    footer_deltas.append(result.authoritative["committed_delta"]["projects"]["project-1"]["flow_footer_delta"])
                    patch = next(patch for patch in result.authoritative["committed_delta"]["projects"]["project-1"]["flow_scope_patches"]
                                 if patch["project_ids"] == selected_projects and patch.get("scope_key", "project-1") == scope_key
                        and patch["target_context"].get("row_hash_schema", "") == baseline["payload"]["rows"].context.get("row_hash_schema", ""))
                    receipt = patch["receipt"]
                    runtime_second = apply_runtime_ack(result, field=field)
                    assert runtime_second.manifest.content_hash == receipt["target_root"]
                    candidate = candidate.prepare_delta(base_root=receipt["base_root"],
                        target_context=patch["target_context"], target_root=receipt["target_root"],
                        changed_bucket_hashes={int(k): v for k, v in receipt["changed_bucket_hashes"].items()},
                        upserts=patch["upserts"], deletes=patch["deletes"])
                from costflow.services.scalar_edit_delta import verified_scalar_delta

                verified_scalar_delta(result.authoritative, result.content_hash)
                ack_bytes = len(result.model_dump_json().encode("utf-8"))
                record_property(f"scalar_ack_{field}_bytes", ack_bytes)
                assert ack_bytes <= 128 * 1024
                current = complete()
                if legacy_holder:
                    legacy_complete = complete(legacy_headers)
                    assert legacy_complete["content_hash"] == legacy_holder[0].manifest.content_hash
                    assert legacy_complete["payload"]["rows"] == current["payload"]["rows"]
                if scope_key in {"project-1", "__org__"}:
                    assert candidate.context == current["payload"]["rows"].context
                    assert candidate.bucket_index.root == current["payload"]["rows"].bucket_index.root
                old_store, new_store = baseline["payload"]["rows"], current["payload"]["rows"]
                publication = result.authoritative["committed_delta"]["flow_publication"]
                from decimal import Decimal

                footer_delta = result.authoritative["committed_delta"]["projects"]["project-1"]["flow_footer_delta"]
                for key in ("flow_amount", "split_amount"):
                    old_total = old_store.context["payload_metadata"]["presentation"]["metadata"]["authoritative_footer"]["values"][key]
                    new_total = new_store.context["payload_metadata"]["presentation"]["metadata"]["authoritative_footer"]["values"][key]
                    assert Decimal(str(old_total)) + sum(Decimal(delta[key]) for delta in footer_deltas) == Decimal(str(new_total))
                assert footer_delta["leaf_count_delta"] == len(new_store) - len(old_store)
                delta_project = result.authoritative["committed_delta"]["projects"]["project-1"]
                complete_rollups = current["payload"]["rows"].context["payload_metadata"]["presentation"]["metadata"]["rollups"]
                assert delta_project["flow_rollup_after"] == next(
                    row for row in complete_rollups if row["recognized_project_id"] == "project-1")
                assert publication == {"schema_version": "flow_publication_binding.v1",
                    "output_revision": int(current["revision"]), "generated_at": current["payload"]["generated_at"]}
                assert int(current["revision"]) > int(baseline["revision"])
                assert current["content_hash"] != baseline["content_hash"]
                before_rows = {row["row_key"]: row for row in old_store}
                after_rows = {row["row_key"]: row for row in new_store}
                if field == "recognized_cost_code":
                    from costflow import ui_colors

                    changed_row = after_rows["published-1-0"]
                    expected_code = next_value
                    description = "General" if expected_code == "01-00-0000" else "Labor"
                    assert changed_row["values"]["recognized_cost_code"] == f"{expected_code} {description}"
                    assert changed_row["values"]["recognized_cost_code_key"] == expected_code
                    assert changed_row["values"]["recognized_cost_code_state"] == "user"
                    assert changed_row["cell_backgrounds"]["recognized_cost_code"] == ui_colors.USER_EDITED
                changed = [key for key in before_rows if before_rows[key] != after_rows[key]]
                record_property(field + "_row_changes", json.dumps({key: differences(before_rows[key], after_rows[key]) for key in changed}))
                record_property(field + "_context_paths", json.dumps(differences(old_store.context, new_store.context)))
                from costflow.services.flow_bucket_hash import bind_compact_flow_patch_context

                # A target prepared from the old complete baseline must rebind
                # logical identity as well as row checksums. Use all other
                # independently read target metadata here, without pretending
                # that this fixture constructs the full mutation context.
                current_metadata = new_store.context["payload_metadata"]
                previous_details = old_store.context["payload_metadata"]["presentation"]["metadata"]
                target_details = {**current_metadata["presentation"]["metadata"],
                    "base_logical_hash": previous_details["base_logical_hash"],
                    "output_revision": previous_details["output_revision"]}
                stale_context = {**new_store.context, "payload_metadata": {**current_metadata,
                    "presentation": {**current_metadata["presentation"], "metadata": target_details}}}
                rebound_context, rebound_manifest = bind_compact_flow_patch_context(
                    stale_context, new_store.bucket_index.manifest())
                assert rebound_context == new_store.context
                assert rebound_manifest == new_store.bucket_index.manifest()
                assert changed == ["published-1-0"]
                item = result.authoritative["committed_delta"]["projects"]["project-1"]["flow_leaf_change"]
                assert item["normalization_scope"] == {"scope_key": "project-1", "project_ids": ["project-1"],
                                                       "presentation_contract_version": PRESENTATION_CONTRACT_VERSION}
                if scope_key == "project-1" or selected_projects:
                    assert item["upsert"] == after_rows["published-1-0"]
                else:
                    # Project and organization images have different native
                    # cursor bindings. Never apply a project image as an org root.
                    assert differences(item["upsert"], after_rows["published-1-0"]) == ["/values/_cursor_project_id"]
                    async def exact_org_image():
                        from business_api.runtime_snapshots import normalize_runtime_snapshot

                        async with repository._pool.connection() as conn:
                            async with conn.cursor() as cur:
                                def read(fetchall):
                                    reader = PostgresReadModelProvider("", query_runner=fetchall, query_runner_trust_jsonb=True)
                                    return normalize_runtime_snapshot("flow", {"details": reader.flow_patch_rows(
                                        project_ids=(), row_ids=("published-1-0",))})["rows"][0]
                                return await _build_with_transaction_reader(cur, read)
                    assert client.portal.call(exact_org_image) == after_rows["published-1-0"]
                baseline = current
    finally:
        provider.close()


@pytest.mark.parametrize("postgres_dsn", ["080", "083"], indirect=True)
@pytest.mark.parametrize("envelope_delivery", [False, True])
def test_flow_compact_context_patch_uses_persisted_baseline_and_rolls_back(postgres_dsn, envelope_delivery):
    import json
    from copy import deepcopy

    from business_api.flow_content_publication import (
        FlowContentScope,
        persist_flow_content_index,
        persist_flow_content_patch,
        prepare_flow_content_patch,
    )
    from business_api.runtime_snapshot_transfer import bind_flow_bucket_row_hash
    from costflow.services.flow_bucket_hash import ROW_SCHEMA, FlowBucketIndex, bundle_root_context
    from costflow.services.flow_row_store import FlowRowStore
    from tests.test_flow_bundle import _bucket_row_fixture

    metadata, payload, _ = _bucket_row_fixture()
    payload = {**payload, "presentation_contract_version": "fixture", "projection_revision": "1",
        "content_revision_schema": "flow_projection_revision.v1",
        "candidate_sources": {"vendor_master": {"options": [
            {"value": str(n), "label": "private catalog body " + str(n)} for n in range(1000)]}}}
    context = bundle_root_context(metadata, payload)
    base = FlowRowStore(context, payload["rows"])
    scope = FlowContentScope("local", "__org__", "editor", ("p1",), (), (), "fixture", ROW_SCHEMA)
    old = base[0]
    changed = {**old, "values": {**old["values"], "remark": "edited"}}
    target_metadata = {**metadata, "revision": "2"}
    target_payload = {**payload, "projection_revision": "2", "rows": [changed, *base[1:]]}
    expected = FlowBucketIndex(bundle_root_context(target_metadata, target_payload), target_payload["rows"])
    target_payload = bind_flow_bucket_row_hash(target_metadata, target_payload, expected.manifest())
    expected_context = bundle_root_context(target_metadata, target_payload)
    expected = expected.changed(context=expected_context)

    async def exercise():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await persist_flow_content_index(cur, scope=scope, context=context, index=base.bucket_index, event_sequence=1)
                    await cur.execute("select edit_context from business_flow_content_heads where scope_hash=%s", (scope.scope_hash,))
                    saved = (await cur.fetchone())["edit_context"]
                    assert saved == context and "private catalog body" not in json.dumps(saved)
                    assert len(json.dumps(saved)) < len(json.dumps(payload["candidate_sources"])) / 10
                    await cur.execute("select to_jsonb(head) ? 'data_input_hash' as supported "
                        "from business_flow_content_heads head where scope_hash=%s", (scope.scope_hash,))
                    data_fence_supported = (await cur.fetchone())["supported"]
                    if data_fence_supported:
                        # Synthetic fence for this isolated digest/rollback fixture;
                        # real fenced registration is exercised by the API test.
                        await cur.execute("update business_flow_content_heads set data_input_hash=%s where scope_hash=%s",
                            ("a" * 64, scope.scope_hash))

                    async def saved_fence():
                        await cur.execute("select to_jsonb(head)->>'data_input_hash' as data_input_hash "
                            "from business_flow_content_heads head where scope_hash=%s", (scope.scope_hash,))
                        return (await cur.fetchone())["data_input_hash"]

                    target = deepcopy(saved)
                    target["revision"] = "2"
                    target["payload_metadata"]["projection_revision"] = "2"
                    if envelope_delivery:
                        for invalid_revision in ("1", "0", "flow:2:99"):
                            invalid = {**target, "revision": invalid_revision,
                                "payload_metadata": {**target["payload_metadata"], "projection_revision": invalid_revision}}
                            with pytest.raises((ValueError, ReadModelUnavailable)):
                                await prepare_flow_content_patch(cur, scope=scope, expected_root=base.bucket_index.root,
                                    target_context=invalid, event_sequence=None, before_rows=[old], upserts=[changed])
                        invalid = {**target, "payload_metadata": {**target["payload_metadata"], "content_revision_schema": "legacy"}}
                        with pytest.raises(ValueError, match="independent data revisions"):
                            await prepare_flow_content_patch(cur, scope=scope, expected_root=base.bucket_index.root,
                                target_context=invalid, event_sequence=None, before_rows=[old], upserts=[changed])
                    queries = []

                    class ObservedCursor:
                        async def execute(self, query, params):
                            queries.append(query)
                            return await cur.execute(query, params)

                        async def fetchone(self):
                            return await cur.fetchone()

                        async def fetchall(self):
                            return await cur.fetchall()

                    prepared = await prepare_flow_content_patch(ObservedCursor(), scope=scope,
                        expected_root=base.bucket_index.root, target_context=target, event_sequence=None if envelope_delivery else 2,
                        before_rows=[old], upserts=[changed])
                    assert len(queries) == 2 and all("business_flow_content_" in query for query in queries)
                    assert prepared.target_context == expected_context
                    assert prepared.changes["target_manifest"] == expected.manifest()
                    with pytest.raises(RuntimeError, match="outbox failure"):
                        async with conn.transaction():
                            await persist_flow_content_patch(cur, prepared, operation_id="rollback-context")
                            raise RuntimeError("outbox failure")
                    await cur.execute("select edit_context,manifest from business_flow_content_heads where scope_hash=%s", (scope.scope_hash,))
                    rolled_back = await cur.fetchone()
                    assert rolled_back["edit_context"] == saved and rolled_back["manifest"] == base.bucket_index.manifest()
                    assert await saved_fence() == ("a" * 64 if data_fence_supported else None)
                    receipt = await persist_flow_content_patch(cur, prepared, operation_id="commit-context")
                    assert receipt["rows_written"] == 2
                    assert await saved_fence() is None
                    candidate = base.prepare_delta(base_root=receipt["base_root"], target_context=prepared.target_context,
                        target_root=receipt["target_root"], changed_bucket_hashes={int(k): v for k, v in receipt["changed_bucket_hashes"].items()},
                        upserts=[changed])
                    assert candidate.bucket_index.manifest() == expected.manifest() and candidate[1] is base[1]
                    await cur.execute("select edit_context from business_flow_content_heads where scope_hash=%s", (scope.scope_hash,))
                    assert (await cur.fetchone())["edit_context"] == expected_context
                    if envelope_delivery:
                        assert receipt["schema_version"] == "flow_content_delta.v2"
                        assert receipt["event_binding"] == "envelope" and "event_sequence" not in receipt
                        await cur.execute("select event_sequence,delta_sequence from business_flow_content_heads where scope_hash=%s", (scope.scope_hash,))
                        assert await cur.fetchone() == {"event_sequence": 1, "delta_sequence": 1}
                        next_context = {**prepared.target_context, "revision": "3",
                            "payload_metadata": {**prepared.target_context["payload_metadata"], "projection_revision": "3"}}
                        next_row = {**changed, "values": {**changed["values"], "remark": "second edit before delivery"}}
                        second = await prepare_flow_content_patch(cur, scope=scope, expected_root=receipt["target_root"],
                            target_context=next_context, event_sequence=None, before_rows=[changed], upserts=[next_row])
                        next_receipt = await persist_flow_content_patch(cur, second, operation_id="second-before-delivery")
                        assert next_receipt["base_delta_sequence"] == 1 and next_receipt["target_delta_sequence"] == 2
                        successor = candidate.prepare_delta(base_root=next_receipt["base_root"], target_context=second.target_context,
                            target_root=next_receipt["target_root"],
                            changed_bucket_hashes={int(k): v for k, v in next_receipt["changed_bucket_hashes"].items()}, upserts=[next_row])
                        await cur.execute("select row_id,xmin::text as physical from business_flow_content_nodes where scope_hash=%s order by row_id", (scope.scope_hash,))
                        old_nodes = await cur.fetchall()
                        await persist_flow_content_index(cur, scope=scope, context=second.target_context, index=successor.bucket_index,
                            event_sequence=5, expected_root=next_receipt["target_root"])
                        await cur.execute("select event_sequence,delta_sequence from business_flow_content_heads where scope_hash=%s", (scope.scope_hash,))
                        assert await cur.fetchone() == {"event_sequence": 5, "delta_sequence": 2}
                        await cur.execute("select row_id,xmin::text as physical from business_flow_content_nodes where scope_hash=%s order by row_id", (scope.scope_hash,))
                        assert await cur.fetchall() == old_nodes
        finally:
            await repository._pool.close()

    _run_async(exercise())


@pytest.mark.parametrize("postgres_dsn", ["080", "086_production_occ"], indirect=True)
def test_complete_flow_registration_advances_before_notification_delivery(postgres_dsn):
    from business_api.flow_content_publication import FlowContentScope, persist_flow_content_index
    from costflow.services.flow_bucket_hash import ROW_SCHEMA, bundle_root_context
    from costflow.services.flow_row_store import FlowRowStore
    from tests.test_flow_bundle import _bucket_row_fixture

    metadata, payload, _ = _bucket_row_fixture()
    payload = {**payload, "presentation_contract_version": "fixture", "projection_revision": "1",
        "content_revision_schema": "flow_projection_revision.v1"}
    context = bundle_root_context({**metadata, "revision": "1"}, payload)
    store = FlowRowStore(context, payload["rows"])
    scope = FlowContentScope("local", "__org__", "editor", ("p1",), (), (), "fixture", ROW_SCHEMA)
    target = {**context, "revision": "2",
        "payload_metadata": {**context["payload_metadata"], "projection_revision": "2"}}
    target_index = store.bucket_index.changed(context=target)

    async def exercise():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await persist_flow_content_index(cur, scope=scope, context=context,
                        index=store.bucket_index, event_sequence=7)
                    await conn.commit()

                    async def nodes():
                        await cur.execute("select row_id,row_hash,xmin::text as physical from business_flow_content_nodes "
                            "where scope_hash=%s order by row_id", (scope.scope_hash,))
                        return await cur.fetchall()

                    baseline_nodes = await nodes()
                    result = await persist_flow_content_index(cur, scope=scope, context=target,
                        index=target_index, event_sequence=7, expected_root=store.bucket_index.root)
                    assert result == {"root": target_index.root, "rows_written": 1}
                    await conn.commit()
                    assert await nodes() == baseline_nodes
                    # A caller knowing today's root still cannot install yesterday's
                    # data by supplying a newer notification cursor.
                    for cursor in (6, 7, 8):
                        with pytest.raises(ValueError, match="lost its baseline"):
                            await persist_flow_content_index(cur, scope=scope, context=context,
                                index=store.bucket_index, event_sequence=cursor, expected_root=target_index.root)
                    with pytest.raises(ValueError, match="lost its baseline"):
                        await persist_flow_content_index(cur, scope=scope, context=target,
                            index=target_index, event_sequence=6, expected_root=target_index.root)
                    assert await nodes() == baseline_nodes
                    await cur.execute("select revision,event_sequence,manifest->>'root' as root "
                        "from business_flow_content_heads where scope_hash=%s", (scope.scope_hash,))
                    assert await cur.fetchone() == {"revision": "2", "event_sequence": 7, "root": target_index.root}
                    wrong_schema = {**context, "payload_metadata": {
                        **context["payload_metadata"], "content_revision_schema": "legacy"}}
                    with pytest.raises(ValueError, match="lost its baseline"):
                        await persist_flow_content_index(cur, scope=scope, context=wrong_schema,
                            index=store.bucket_index.changed(context=wrong_schema),
                            event_sequence=8, expected_root=target_index.root)
                    # Later delivery rebinds the head without rewriting row digests.
                    delivered = await persist_flow_content_index(cur, scope=scope, context=target,
                        index=target_index, event_sequence=8, expected_root=target_index.root)
                    assert delivered["rows_written"] == 1
                    await conn.commit()
                    assert await nodes() == baseline_nodes
        finally:
            await repository._pool.close()

    _run_async(exercise())


@pytest.mark.parametrize("postgres_dsn", ["085"], indirect=True)
def test_flow_digest_check_migration_is_equivalent_preserves_rows_and_rolls_back(postgres_dsn):
    import os
    from pathlib import Path

    from psycopg import Connection, conninfo
    from psycopg.errors import CheckViolation

    admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"],
        options=conninfo.conninfo_to_dict(postgres_dsn)["options"])
    with Connection.connect(admin_dsn, autocommit=True) as admin:
        schema = admin.execute("select current_schema()").fetchone()[0]
        migration = Path("business_api/sql/086_flow_digest_check_cost.sql").read_text(
            encoding="utf-8").replace("public.", f'"{schema}".')
        assert admin.execute("""with samples(value) as (
            select overlay(repeat('a',64) placing chr(character) from position for 1)
              from generate_series(1,64) position cross join generate_series(1,127) character
            union all select repeat('a',length) from generate_series(0,130) length
            union all select overlay(repeat('a',64) placing token from position for 1)
              from generate_series(1,64) position cross join unnest(
                array['中','😀','é','Ａ','０',U&'\\00A0',U&'\\2028']) token
            union all select null::text
        ) select count(*) from samples where (value ~ '^[0-9a-f]{64}$') is distinct from
          (length(value)=64 and value !~ '[^0-9a-f]')""").fetchone()[0] == 0
        admin.execute("insert into business_flow_content_heads(org_id,scope_hash,scope_identity,revision,event_sequence,manifest) "
            "values('local',%s,'{}','1',0,'{\"schema\":\"flow_bucket_root.v1\"}')", ("a" * 64,))
        admin.execute("insert into business_flow_content_nodes(org_id,scope_hash,row_id,bucket_id,row_hash) "
            "values('local',%s,'fixture',get_byte(sha256(convert_to('fixture','UTF8')),0),%s)", ("a" * 64, "b" * 64))
        baseline = admin.execute("select row_id,row_hash,xmin::text from business_flow_content_nodes").fetchall()
        definition_query = "select pg_get_constraintdef(oid) from pg_constraint " \
            "where conrelid='business_flow_content_nodes'::regclass and conname='business_flow_content_nodes_row_hash_check'"
        original = admin.execute(definition_query).fetchone()[0]
        with admin.transaction(force_rollback=True):
            admin.execute(migration)
            assert "length" in admin.execute(definition_query).fetchone()[0]
        assert admin.execute(definition_query).fetchone()[0] == original
        with admin.transaction():
            admin.execute(migration)
            admin.execute(migration)
        assert admin.execute("select row_id,row_hash,xmin::text from business_flow_content_nodes").fetchall() == baseline
        for invalid in ("", "a" * 63, "a" * 65, "A" * 64, "a" * 63 + "\n", "a" * 63 + "中"):
            with pytest.raises(CheckViolation):
                with admin.transaction():
                    admin.execute("update business_flow_content_nodes set row_hash=%s where row_id='fixture'", (invalid,))
        assert admin.execute("select row_id,row_hash,xmin::text from business_flow_content_nodes").fetchall() == baseline


@pytest.mark.parametrize("postgres_dsn", ["080", "086"], indirect=True)
@pytest.mark.parametrize("extra_nodes", [0, 40000], ids=["small", "complete-nodes-40000"])
def test_flow_content_index_scoped_updates_and_rollback(postgres_dsn, extra_nodes, record_property):
    from dataclasses import replace
    from time import perf_counter

    from psycopg.errors import InsufficientPrivilege

    from business_api.flow_content_publication import (
        FlowContentScope,
        persist_flow_content_index,
        persist_flow_content_patch,
        prepare_flow_content_patch,
    )
    from costflow.services.flow_bucket_hash import FlowBucketIndex
    from costflow.services.flow_bundle import read_flow_bundle
    from tests.test_flow_bundle import _root_fixture

    _, _, encoded = _root_fixture()
    store = read_flow_bundle([encoded])["payload"]["rows"]
    if extra_nodes:
        from costflow.services.flow_row_store import FlowRowStore

        store = FlowRowStore(store.context,
            [*store, *({"row_key": f"complete-node-{number}", "values": {"amount": number}}
                       for number in range(extra_nodes))])
    scope = FlowContentScope("local", "__org__", "editor", ("p1", "p2"), (), (), "fixture.v1")
    peer_scope = replace(scope, source_keys=("ramp",))
    context = {**store.context, "payload_metadata": {**store.context["payload_metadata"],
                                                   "presentation_contract_version": "fixture.v1"}}
    index = FlowBucketIndex(context, store)
    replacement = {**store[0], "values": {**store[0]["values"], "split_amount": 35}}
    target_context = {**context, "revision": "2"}
    target_index = index.changed(context=target_context, upserts=[replacement])

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    for selected in (scope, peer_scope):
                        class InitialCursor:
                            def __getattr__(self, name):
                                return getattr(cur, name)

                            async def execute(self, query, params=()):
                                assert not query.startswith("delete from business_flow_content_nodes")
                                return await cur.execute(query, params)

                        started = perf_counter()
                        first = await persist_flow_content_index(InitialCursor(), scope=selected, context=context,
                            index=index, event_sequence=1)
                        record_property("initial_node_registration_ms", (perf_counter() - started) * 1000)
                        record_property("initial_node_count", len(store))
                        assert first["rows_written"] == 1 + len(store)
                    await conn.commit()

                    async def state():
                        await cur.execute("select scope_hash,row_id,bucket_id,row_hash,xmin::text as physical "
                                          "from business_flow_content_nodes order by scope_hash,row_id")
                        nodes = await cur.fetchall()
                        await cur.execute("select scope_hash,revision,event_sequence,delta_sequence,manifest,"
                                          "last_operation_id,xmin::text as physical "
                                          "from business_flow_content_heads order by scope_hash")
                        return nodes, await cur.fetchall()

                    baseline = await state()
                    identical = await persist_flow_content_index(cur, scope=scope, context=context,
                        index=index, event_sequence=1)
                    assert identical["rows_written"] == 0 and await state() == baseline

                    async def prepare():
                        return await prepare_flow_content_patch(cur, scope=scope, expected_root=index.root,
                            base_context=context, target_context=target_context, event_sequence=2,
                            before_rows=[store[0]], upserts=[replacement])

                    prepared = await prepare()
                    assert prepared.sql_statement_count == 2
                    assert 0 < prepared.hash_rows_read < len(store)
                    assert prepared.rows_read == prepared.hash_rows_read + 1
                    with pytest.raises(TypeError):
                        prepared.changes["target_manifest"]["root"] = "invalid"
                    with pytest.raises(ValueError, match="before-image"):
                        await prepare_flow_content_patch(cur, scope=scope, expected_root=index.root,
                            base_context=context, target_context=target_context, event_sequence=2,
                            before_rows=[], upserts=[replacement])
                    assert await state() == baseline

                    class FailingCursor:
                        def __getattr__(self, name):
                            return getattr(cur, name)

                        async def execute(self, query, params=()):
                            if query.startswith("insert into business_flow_content_nodes"):
                                raise RuntimeError("injected digest write failure")
                            return await cur.execute(query, params)

                    with pytest.raises(RuntimeError, match="injected"):
                        async with conn.transaction():
                            await persist_flow_content_patch(FailingCursor(), prepared, operation_id="rollback-hashes")
                    assert await state() == baseline
                    with pytest.raises(RuntimeError, match="outbox"):
                        async with conn.transaction():
                            await persist_flow_content_patch(cur, prepared, operation_id="rollback-outbox")
                            raise RuntimeError("injected outbox failure")
                    assert await state() == baseline

                    receipt = await persist_flow_content_patch(cur, prepared, operation_id="flow-edit-1")
                    assert receipt["rows_written"] == 2
                    assert receipt["target_root"] == target_index.root
                    assert receipt["base_delta_sequence"] == 0 and receipt["target_delta_sequence"] == 1
                    await conn.commit()
                    updated = await state()
                    old_nodes = {(r["scope_hash"], r["row_id"]): r for r in baseline[0]}
                    changed = [(r["scope_hash"], r["row_id"]) for r in updated[0]
                               if r != old_nodes[(r["scope_hash"], r["row_id"])]]
                    assert changed == [(scope.scope_hash, store[0]["row_key"])]
                    assert [r for r in updated[1] if r["scope_hash"] == peer_scope.scope_hash] == [
                        r for r in baseline[1] if r["scope_hash"] == peer_scope.scope_hash]
                    with pytest.raises(ValueError, match="lost its baseline"):
                        await persist_flow_content_patch(cur, prepared, operation_id="stale-edit")
                    with pytest.raises(ValueError, match="lost its baseline"):
                        await persist_flow_content_index(cur, scope=scope, context=context, index=index,
                            event_sequence=1, expected_root=target_index.root)
                    assert await state() == updated

                    next_context = {**target_context, "revision": "3"}
                    metadata = await prepare_flow_content_patch(cur, scope=scope, expected_root=target_index.root,
                        base_context=target_context, target_context=next_context, event_sequence=3, before_rows=[])
                    assert metadata.hash_rows_read == 0 and metadata.rows_read == metadata.sql_statement_count == 1
                    meta_receipt = await persist_flow_content_patch(cur, metadata, operation_id="metadata-only")
                    assert meta_receipt["rows_written"] == 1 and meta_receipt["changed_bucket_hashes"] == {}
                    assert meta_receipt["target_root"] == target_index.changed(context=next_context).root
                    await conn.commit()
                    assert (await state())[0] == updated[0]

                    with pytest.raises(InsufficientPrivilege):
                        async with conn.transaction():
                            await persist_flow_content_index(cur, scope=replace(scope, org_id="another-org"),
                                context=context, index=index, event_sequence=1)
                    assert (await state())[0] == updated[0]

                    before_membership = target_index.changed(context=next_context)
                    membership_context = {**next_context, "revision": "4"}
                    added = {**store[1], "row_key": "new-row", "entity_id": "new-row"}
                    membership = await prepare_flow_content_patch(cur, scope=scope,
                        expected_root=before_membership.root, base_context=next_context,
                        target_context=membership_context, event_sequence=4,
                        before_rows=[store[1]], upserts=[added], deletes=[store[1]["row_key"]])
                    membership_receipt = await persist_flow_content_patch(cur, membership, operation_id="membership")
                    expected_membership = before_membership.changed(context=membership_context,
                        upserts=[added], deletes=[store[1]["row_key"]])
                    assert membership_receipt["target_root"] == expected_membership.root
                    assert membership_receipt["rows_written"] == 3
                    assert membership_receipt["total_count"] == len(store)
                    await conn.commit()
                    membership_state = await state()
                    ids = {r["row_id"] for r in membership_state[0] if r["scope_hash"] == scope.scope_hash}
                    assert "new-row" in ids and store[1]["row_key"] not in ids

                    # A fresh complete transfer can re-anchor the same digests;
                    # only its head changes. The old delta cannot follow it.
                    rebase_context = {**membership_context, "revision": "5"}
                    rebase_index = expected_membership.changed(context=rebase_context)
                    rebase = await persist_flow_content_index(cur, scope=scope, context=rebase_context,
                        index=rebase_index, event_sequence=5, expected_root=expected_membership.root)
                    assert rebase["rows_written"] == 1
                    await conn.commit()
                    rebased = await state()
                    assert rebased[0] == membership_state[0]
                    head = next(r for r in rebased[1] if r["scope_hash"] == scope.scope_hash)
                    assert head["delta_sequence"] == 0 and head["event_sequence"] == 5
                    assert head["manifest"] == rebase_index.manifest()
                    with pytest.raises(ValueError, match="lost its baseline"):
                        await persist_flow_content_patch(cur, membership, operation_id="pre-rebase-edit")
                    assert await state() == rebased
                    # A later full baseline must still remove obsolete nodes
                    # from this scope while retaining the peer scope verbatim.
                    reduced_context = {**rebase_context, "revision": "6"}
                    removed_id = store[2]["row_key"]
                    reduced_index = rebase_index.changed(context=reduced_context, deletes=[removed_id])
                    reduced = await persist_flow_content_index(cur, scope=scope, context=reduced_context,
                        index=reduced_index, event_sequence=6, expected_root=rebase_index.root)
                    assert reduced["rows_written"] == 2
                    await conn.commit()
                    reduced_state = await state()
                    assert [r for r in reduced_state[0] if r["scope_hash"] == peer_scope.scope_hash] == [
                        r for r in rebased[0] if r["scope_hash"] == peer_scope.scope_hash]
                    assert [r for r in reduced_state[0] if r["scope_hash"] == scope.scope_hash] == [
                        r for r in rebased[0] if r["scope_hash"] == scope.scope_hash and r["row_id"] != removed_id]
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_complete_flow_digest_does_not_retain_legacy_row_text():
    rows = [{"source_key": "ramp", "record_key": str(n), "row_id": str(n), "record_id": n,
             "canonical_content_row": "fixture:" + str(n), "is_leaf": True,
             "split_amount": "1.25", "flow_amount": "2.50"} for n in range(40000)]
    retained = PostgresReadModelProvider._flow_inventory_from_rows(rows)
    streamed = PostgresReadModelProvider._flow_inventory_from_rows(rows, retain_inventory=False)
    assert streamed[:2] == retained[:2] and streamed[3] == retained[3]
    assert streamed[0] == 40000 and streamed[3] == {"flow_amount": 100000.0, "split_amount": 50000.0}
    assert len(retained[2]) == len(retained[4]) == 40000
    assert streamed[2] == streamed[4] == ()


@pytest.mark.parametrize(("postgres_dsn", "extra_rows", "flow_root", "current_presentation", "profiles", "analyze_seed"), [
    pytest.param("077", 0, False, False, False, True, id="legacy-small"), pytest.param("080", 0, True, False, False, True, id="root-small"),
    pytest.param("083", 0, True, True, True, True, id="profiles-small"),
    pytest.param("077", 40000, False, False, False, True, id="complete-api-40000"),
    pytest.param("080", 40000, True, False, False, True, id="complete-api-40000-root"),
    pytest.param("083", 40000, True, True, False, True, id="complete-api-40000-current"),
    pytest.param("083", 40000, True, True, True, True, id="complete-api-40000-profiles"),
    pytest.param("083", 40000, True, True, True, False, id="no-statistics-40000-profiles"),
], indirect=["postgres_dsn"])
def test_complete_flow_bundle_without_project_financial_publication(postgres_dsn, monkeypatch, extra_rows, flow_root, current_presentation, profiles, analyze_seed, record_property, tmp_path):
    import threading
    from contextlib import contextmanager

    from business_api.change_events import InMemoryChangeEventStore, PostgresChangeEventStore
    from business_api.models import UserContext
    from business_api.runtime_snapshot_cache import RuntimeSnapshotCache
    from costflow.services.cloud_financial_display import build_cloud_financial_display
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    from scripts.phase9_staging_client_performance import _LiveHttp
    from tests.test_business_api_runtime_events import _client, _headers

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")

    if flow_root and not extra_rows:
        import asyncio

        from business_api import runtime_snapshot_transfer as transfer

        encoding_started = threading.Event()
        original_parts = transfer._flow_bundle_parts
        original_registration = PostgresBusinessRepository.register_flow_content_read

        def parts_after_start(*args, **kwargs):
            encoding_started.set()
            yield from original_parts(*args, **kwargs)

        async def registration_overlaps_encoding(self, *args, **kwargs):
            assert await asyncio.to_thread(encoding_started.wait, 5), "registration still blocks encoding startup"
            return await original_registration(self, *args, **kwargs)

        monkeypatch.setattr(transfer, "_flow_bundle_parts", parts_after_start)
        monkeypatch.setattr(PostgresBusinessRepository, "register_flow_content_read", registration_overlaps_encoding)

    if extra_rows:
        import importlib
        import os
        import time

        def timed_stage(module, name, label):
            original = getattr(module, name)

            def measured(*args, **kwargs):
                started = time.perf_counter()
                profile = None
                profile_stages = os.environ.get("COSTFLOW_PROFILE_FLOW_STAGES", "")
                if profile_stages == "1" or label in profile_stages.split(","):
                    import cProfile

                    profile = cProfile.Profile()
                try:
                    if profile is not None:
                        return profile.runcall(original, *args, **kwargs)
                    return original(*args, **kwargs)
                finally:
                    record_property(label, (time.perf_counter() - started) * 1000)
                    if profile is not None:
                        path = tmp_path / f"{label}.prof"
                        profile.dump_stats(str(path))
                        record_property(f"{label}_profile", str(path))
                        if label == "server_profiles_ms":
                            record_property("profile_input_rows", len(args[0]))
                            record_property("profile_key_calls", sum(entry.callcount for entry in profile.getstats()
                                if getattr(entry.code, "co_name", None) == "profile_key"))

            monkeypatch.setattr(module, name, measured)

        for module_name, name, label in (
            ("business_api.runtime_snapshot_builder", "normalize_runtime_snapshot", "server_normalize_ms"),
            ("business_api.app", "_compact_runtime_payload", "server_compact_ms"),
            ("business_api.app", "canonical_snapshot_content_hash", "server_canonical_ms"),
            ("business_api.runtime_snapshot_transfer", "encode_flow_bundle", "server_bundle_ms"),
            ("costflow.services.flow_row_profiles", "build_profiles", "server_profiles_ms"),
            ("costflow.services.flow_bundle", "read_flow_bundle", "client_bundle_read_ms"),
        ):
            timed_stage(importlib.import_module(module_name), name, label)
        timed_stage(PostgresReadModelProvider, "read_complete_flow_projection_at_event", "server_complete_read_ms")
        inventory_lists = []
        original_inventory = PostgresReadModelProvider._complete_flow_details_from_rows
        original_complete_read = PostgresReadModelProvider.read_complete_flow_projection_at_event

        def capture_inventory(rows):
            assert not isinstance(rows, (list, tuple)), "complete read retained all raw rows"
            result = original_inventory(rows)
            inventory_lists.append(id(result[0]))
            return result

        def read_reusing_rows(self, **kwargs):
            inventory_lists.clear()
            result = original_complete_read(self, **kwargs)
            assert inventory_lists == [id(result["details"])]
            return result

        monkeypatch.setattr(PostgresReadModelProvider, "_complete_flow_details_from_rows", staticmethod(capture_inventory))
        monkeypatch.setattr(PostgresReadModelProvider, "read_complete_flow_projection_at_event", read_reusing_rows)

        def timed_async_stage(module, name, label):
            original = getattr(module, name)

            async def measured(*args, **kwargs):
                started = time.perf_counter()
                try:
                    return await original(*args, **kwargs)
                finally:
                    record_property(label, (time.perf_counter() - started) * 1000)

            monkeypatch.setattr(module, name, measured)

        timed_async_stage(importlib.import_module("business_api.app"),
            "_runtime_complete_snapshot_payload", "server_complete_payload_ms")
        timed_async_stage(PostgresBusinessRepository,
            "register_flow_content_read", "server_content_registration_ms")
        publication = importlib.import_module("business_api.flow_content_publication")
        if os.environ.get("COSTFLOW_EXPLAIN_CONTENT_WRITE") == "1":
            original_write = publication._write_hashes

            async def explained_write(cur, scope, rows, **kwargs):
                class ExplainCursor:
                    rowcount = 0

                    async def execute(self, sql, params):
                        await cur.execute("explain (analyze,buffers,format json) " + sql, params)
                        plan = next(iter((await cur.fetchone()).values()))[0]
                        root = plan["Plan"]
                        # This diagnostic is for the fixture's first full
                        # registration. EXPLAIN executes the real write once.
                        assert root.get("Conflicting Tuples", 0) == 0
                        self.rowcount = root.get("Tuples Inserted", len(rows))
                        record_property("content_write_postgres_execution_ms", plan["Execution Time"])
                        record_property("content_write_postgres_planning_ms", plan["Planning Time"])
                        record_property("content_write_inserted_nodes", self.rowcount)
                        record_property("content_write_shared_read_blocks", root.get("Shared Read Blocks", 0))
                        for trigger in plan.get("Triggers", []):
                            record_property("content_write_trigger_ms", trigger["Time"])
                            record_property("content_write_trigger_calls", trigger["Calls"])

                return await original_write(ExplainCursor(), scope, rows, **kwargs)

            monkeypatch.setattr(publication, "_write_hashes", explained_write)
        for name, label in (("_write_hashes", "content_node_write_ms"),
                            ("_read_inputs", "content_input_fence_ms"),
                            ("_read_head", "content_head_lock_ms"),
                            ("persist_flow_content_index", "content_index_persist_ms")):
            timed_async_stage(publication, name, label)

    async def seed():
        await _seed_complete_flow_rows(postgres_dsn, extra_rows, analyze_seed=analyze_seed)

    class Auth:
        async def user_from_bearer(self, token):
            return UserContext(user_id="reader", role="editor", project_ids=["project-1"])

    class BoundedProvider(PostgresReadModelProvider):
        def _iter_rows(self, sql, params, **kwargs):
            if extra_rows and "flow_history_keys as materialized" in sql:
                import json
                conn = self._read_context.connection
                assert conn.execute("show jit").fetchone()["jit"] == "off"
                conn.execute("set local statement_timeout='15s'")
                record_property("complete_scope_plan", json.dumps(conn.execute("explain (format json) " + sql, params).fetchone()))
                compare_jit = os.environ.get("COSTFLOW_COMPARE_FLOW_JIT") == "1"
                compare_source = os.environ.get("COSTFLOW_COMPARE_SOURCE_ACTIVE") == "1"
                compare_canonical = os.environ.get("COSTFLOW_COMPARE_CANONICAL_VALUES") == "1"
                if compare_jit or compare_source or compare_canonical or os.environ.get("COSTFLOW_COMPARE_HISTORY_FILTER") == "1":
                    from psycopg.errors import QueryCanceled

                    history_filter = """                    and exists(select 1 from flow_history_keys matching_history
                      where matching_history.kind=leaf_key.kind
                        and matching_history.identity=leaf_key.identity)
"""
                    assert sql.count(history_filter) == 1
                    prior = sql.replace(history_filter, "", 1)
                    if compare_source:
                        active_filter = "(source.is_deleted=0 or source.is_deleted is null)"
                        assert sql.count(active_filter) == 2
                        prior = sql.replace(active_filter, "coalesce(source.is_deleted,0)=0")
                    if compare_canonical:
                        from business_api.postgres_read_models import _flow_canonical_row_sql

                        current_canonical = _flow_canonical_row_sql("leaf.recognized_project_id", materialize_values=True)
                        assert sql.count(current_canonical) == 1
                        prior = sql.replace(current_canonical, _flow_canonical_row_sql("leaf.recognized_project_id"), 1)
                    original_jit = conn.execute("show jit").fetchone()["jit"]
                    comparison_label = "flow_jit_comparison" if compare_jit else "history_filter_comparison"
                    if compare_source:
                        comparison_label = "source_active_comparison"
                    if compare_canonical:
                        comparison_label = "canonical_values_comparison"
                    modes = ("on", "off", "off", "on") if compare_jit else ("current", "prior", "prior", "current")
                    completed = set()
                    # Counterbalance cache/order effects without changing the
                    # snapshot or relaxing the existing statement timeout.
                    for attempt, mode in enumerate(modes):
                        try:
                            with conn.transaction():
                                if compare_jit:
                                    conn.execute("select set_config('jit',%s,true)", (mode,))
                                plan = next(iter(conn.execute("explain (analyze,buffers,format json) "
                                    + (sql if compare_jit or mode == "current" else prior), params).fetchone().values()))[0]
                                if compare_jit:
                                    conn.execute("select set_config('jit',%s,true)", (original_jit,))
                        except QueryCanceled:
                            record_property(comparison_label, json.dumps({"attempt": attempt,
                                "mode": mode, "timed_out": True}))
                            if (compare_source or compare_canonical) and mode == "current":
                                raise
                            continue
                        completed.add(mode)
                        root = plan["Plan"]
                        assert root["Actual Rows"] == extra_rows + 3
                        record_property(comparison_label, json.dumps({"attempt": attempt,
                            "mode": mode, "execution_ms": plan["Execution Time"],
                            "rows": root["Actual Rows"], "estimated_rows": root["Plan Rows"],
                            "temp_read_blocks": root.get("Temp Read Blocks", 0),
                            "temp_written_blocks": root.get("Temp Written Blocks", 0),
                            "jit_timing": plan.get("JIT", {}).get("Timing", {})}))
                    if compare_source or compare_canonical:
                        # The known slow predecessor may time out; the current
                        # query must still finish under the unchanged limit.
                        assert "current" in completed
                    else:
                        assert completed == set(modes)
                    assert conn.execute("show jit").fetchone()["jit"] == original_jit
                if os.environ.get("COSTFLOW_EXPLAIN_FLOW_READ") == "1":
                    explained = next(iter(conn.execute("explain (analyze,buffers,format json) " + sql, params).fetchone().values()))[0]
                    fields = ("Node Type", "Relation Name", "Index Name", "Subplan Name", "Actual Startup Time",
                              "Actual Total Time", "Actual Rows", "Actual Loops", "Rows Removed by Filter",
                              "Rows Removed by Join Filter", "Shared Read Blocks", "Temp Read Blocks", "Temp Written Blocks")

                    def summarize(node):
                        return {**{key: node[key] for key in fields if key in node},
                                "Plans": [summarize(child) for child in node.get("Plans", [])]}

                    record_property("complete_read_execution_ms", explained["Execution Time"])
                    record_property("complete_read_execution_plan", json.dumps(summarize(explained["Plan"])))
            yield from super()._iter_rows(sql, params, **kwargs)

    _run_async(seed())
    provider = BoundedProvider(postgres_dsn, pool_max_size=1)
    try:
        with provider._connection_pool().connection() as settings_connection:
            original_nestloop = settings_connection.execute("show enable_nestloop").fetchone()["enable_nestloop"]
            if not analyze_seed:
                estimates = settings_connection.execute(
                    "select reltuples from pg_class where oid in "
                    "('source_transactions'::regclass,'business_flow_projection_leaf_rows'::regclass)").fetchall()
                assert all(row["reltuples"] == -1 for row in estimates)
        coverage = provider.project_input_coverage(project_ids=("project-1",))
        assert coverage["complete"], coverage.get("missing_counts")
        with pytest.raises(ReadModelUnavailable):
            provider.financial_summary(project_ids=("project-1",), scope_key="project-1")
        repository = PostgresBusinessRepository(postgres_dsn) if flow_root else None
        events = PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool) if flow_root else InMemoryChangeEventStore()
        backend_options = None
        if flow_root:
            import asyncio
            import selectors

            backend_options = {"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}
        with _client(events, repository=repository, provider=provider, auth_backend=Auth(), backend_options=backend_options) as client:
            def forbidden_page_warmup(*args, **kwargs):
                raise AssertionError("complete FLOW must not scan the legacy organization page inventory")

            monkeypatch.setattr(provider, "warm_flow_projection", forbidden_page_warmup)
            params = {"scope_key": "project-1", "view_key": "flow", "complete_flow": "true"}
            class RecordingClient:
                @contextmanager
                def stream(self, *args, **kwargs):
                    with client.stream(*args, **kwargs) as response:
                        if response.status_code != 200:
                            record_property("fixture_response_status", response.status_code)
                            record_property("fixture_response_error", response.read().decode("utf-8")[:4096])
                        yield response
            collector = object.__new__(_LiveHttp)
            collector.client = RecordingClient()
            collector.business_url = "http://testserver"
            collector._headers = lambda: {**_headers(), "X-CostFlow-Operation-Id": "complete-api-fixture",
                **({"X-CostFlow-Flow-Row-Encoding": "normalized-row-arrays.v4"} if profiles else {}),
                **({"X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION} if current_presentation else {}),
                **({"X-CostFlow-Flow-Root": "flow_bucket_root.v1",
                    "X-CostFlow-Flow-Row-Hash": "flow_row_buckets.v1"} if flow_root else {})}
            collector.timeout_seconds = 180
            collector._deadline_expired = threading.Event()
            bucket_builds = []
            flat_row_hash_calls = []
            if flow_root:
                from costflow.services import cloud_runtime
                from costflow.services.flow_bucket_hash import FlowBucketIndex

                def forbidden_snapshot_encoding(*args, **kwargs):
                    raise AssertionError("complete root bundles must not re-encode the legacy snapshot")

                original_init = FlowBucketIndex.__init__
                original_snapshot_hash = cloud_runtime.canonical_snapshot_content_hash

                def counted_init(self, *args, **kwargs):
                    bucket_builds.append(1)
                    if extra_rows:
                        started = time.perf_counter()
                    original_init(self, *args, **kwargs)
                    if extra_rows:
                        record_property("server_bucket_index_ms" if len(bucket_builds) == 1 else "client_bucket_index_ms",
                            (time.perf_counter() - started) * 1000)

                monkeypatch.setattr(cloud_runtime, "canonical_snapshot_content_hash", forbidden_snapshot_encoding)
                monkeypatch.setattr("business_api.app.canonical_snapshot_content_hash", forbidden_snapshot_encoding)
                monkeypatch.setattr(FlowBucketIndex, "__init__", counted_init)
                original_flat_hash = cloud_runtime.canonical_flow_content_hash

                def counted_flat_hash(rows):
                    flat_row_hash_calls.append(1)
                    if not extra_rows:
                        return original_flat_hash(rows)
                    started = time.perf_counter()
                    try:
                        return original_flat_hash(rows)
                    finally:
                        record_property("server_normalized_parity_hash_ms", (time.perf_counter() - started) * 1000)

                monkeypatch.setattr(cloud_runtime, "canonical_flow_content_hash", counted_flat_hash)
            result, elapsed, measurements = collector.request({"path": "/runtime/snapshots",
                "params": params, "response_protocol": "flow_bundle.v1"}, {})
            with provider._connection_pool().connection() as settings_connection:
                assert settings_connection.execute("show enable_nestloop").fetchone()["enable_nestloop"] == original_nestloop
            if flow_root:
                assert len(bucket_builds) == 2  # One server index, one independently verified client index.
                assert len(flat_row_hash_calls) == 1  # Source-to-normalized parity only; decoder uses buckets.
                assert result["content_hash_schema"] == "flow_bucket_root.v1"
                assert result["content_hash"] == result["payload"]["rows"].bucket_index.root
                record_property("flow_bucket_builds", len(bucket_builds))
            for key, value in measurements.items():
                record_property(key, value)
            record_property("in_process_request_ms", elapsed)
            payload = result["payload"]
            record_property("presentation_contract_version", payload["presentation_contract_version"])
            if current_presentation:
                assert payload["presentation_contract_version"] == PRESENTATION_CONTRACT_VERSION
            assert payload["complete"] and len(payload["rows"]) == extra_rows + 3
            if profiles and not extra_rows:
                import json

                headers = {**collector._headers(), "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "Accept-Encoding": "gzip"}
                for encoding in ("normalized-row-arrays.v3", "normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"):
                    response = client.get("/runtime/snapshots", params=params,
                        headers={**headers, "X-CostFlow-Flow-Row-Encoding": encoding})
                    assert response.status_code == 200
                    assert json.loads(response.content.splitlines()[0])["row_encoding"] == encoding
                for encoding, bundle in (("invalid", True), ("normalized-row-arrays.v4", False)):
                    invalid_headers = {**headers, "X-CostFlow-Flow-Row-Encoding": encoding}
                    if not bundle:
                        invalid_headers.pop("X-CostFlow-Flow-Bundle")
                    response = client.get("/runtime/snapshots", params=params, headers=invalid_headers)
                    assert response.status_code == 400
                    assert response.json()["code"] == "invalid_flow_row_encoding_request"
                # Exercise the shipped factory, not hand-set adapter flags,
                # against the real API and PostgreSQL projection. Only replace
                # the socket transport with the in-process ASGI client.
                from types import SimpleNamespace

                # The factory currently activates transport only, retaining
                # legacy hash compatibility until financial deltas are ready.
                # Root-only no-reencoding assertions above remain in force.
                monkeypatch.setattr(cloud_runtime, "canonical_snapshot_content_hash", original_snapshot_hash)
                monkeypatch.setattr("business_api.app.canonical_snapshot_content_hash", original_snapshot_hash)

                from costflow.services.cloud_runtime import (
                    CloudScope,
                    VerifiedSnapshotStore,
                    build_cloud_runtime,
                    canonical_flow_content_hash,
                )

                cloud = SimpleNamespace(is_session_ready=True, current_user_id=lambda: "reader",
                    session_id=lambda: "session-1", _access_token=lambda: "valid")
                transport = SimpleNamespace(stream=client.stream, request=client.request, close=lambda: None)
                with monkeypatch.context() as factory_patch:
                    factory_patch.setattr("httpx.Client", lambda **kwargs: transport)
                    runtime = build_cloud_runtime(None, cloud, base_url="http://testserver", verify=False,
                        cache=VerifiedSnapshotStore(tmp_path / "factory-cache.sqlite"))
                try:
                    scope = CloudScope("reader", "local", "project-1", "flow")
                    factory_result = runtime.load_authoritative_snapshot(scope)
                    assert factory_result.payload["complete"] is True
                    assert len(factory_result.payload["rows"]) == len(payload["rows"])
                    assert canonical_flow_content_hash(factory_result.payload["rows"]) == canonical_flow_content_hash(payload["rows"])
                    assert factory_result.payload["presentation_contract_version"] == PRESENTATION_CONTRACT_VERSION
                    assert runtime.load_authoritative_snapshot(scope) is factory_result
                finally:
                    runtime._adapter.close()
            if extra_rows:
                # Compare the retained token encoding with the current encoder
                # on the same complete, immutable payload. Keep this diagnostic
                # outside the user-path elapsed time recorded above.
                import hashlib
                import json
                import time

                from costflow.services.cloud_runtime import canonical_content_hash

                if os.environ.get("COSTFLOW_FLOW_PROFILE_CODEC") == "1":
                    from business_api.runtime_snapshot_transfer import encode_flow_bundle
                    from costflow.services.flow_bundle import read_flow_bundle

                    codec_metadata = {key: value for key, value in result.items() if key != "payload"}
                    started = time.perf_counter()
                    encoded_profiles = encode_flow_bundle(codec_metadata, payload, row_encoding="normalized-row-arrays.v4")
                    record_property("profile_codec_encode_ms", (time.perf_counter() - started) * 1000)
                    codec_measurements = {}
                    started = time.perf_counter()
                    restored_profiles = read_flow_bundle([encoded_profiles], measurements=codec_measurements)
                    record_property("profile_codec_decode_ms", (time.perf_counter() - started) * 1000)
                    assert restored_profiles == result
                    record_property("profile_codec_encoded_bytes", len(encoded_profiles))
                    record_property("profile_codec_decoded_bytes", codec_measurements["response_decoded_bytes"])

                if os.environ.get("COSTFLOW_FLOW_REPRESENTATION_STATS") == "1":
                    # Full-population representation counts, outside user-path
                    # timing. Emit sizes/counts only, never row contents or IDs.
                    rows = payload["rows"]
                    row_fields = {key for row in rows for key in row if key != "values"}
                    value_fields = {key for row in rows for key in row["values"]}
                    absent = nulls = duplicates = duplicate_bytes = 0
                    for row in rows:
                        values = row["values"]
                        absent += len(row_fields) - (len(row) - 1) + len(value_fields) - len(values)
                        nulls += sum(value is None for key, value in row.items() if key != "values")
                        nulls += sum(value is None for value in values.values())
                        for key in row.keys() & values.keys():
                            top = json.dumps(row[key], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
                            nested = json.dumps(values[key], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
                            if top == nested:
                                duplicates += 1
                                duplicate_bytes += len(top)
                    for key, value in {
                        "representation_row_fields": len(row_fields),
                        "representation_value_fields": len(value_fields),
                        "representation_dense_slots": len(rows) * (len(row_fields) + len(value_fields)),
                        "representation_absent_slots": absent,
                        "representation_present_nulls": nulls,
                        "representation_duplicate_fields": duplicates,
                        "representation_duplicate_value_bytes": duplicate_bytes,
                    }.items():
                        record_property(key, value)
                    from business_api.runtime_snapshot_transfer import (
                        _FLOW_SHARED_VECTOR_FIELDS,
                        _flow_edit_bindings,
                        _flow_edit_catalog,
                        _flow_row_array,
                        _flow_shared_vectors,
                    )

                    row_fields, value_fields = sorted(row_fields), sorted(value_fields)
                    _, vector_indices = _flow_shared_vectors(rows)
                    _, edit_indices = _flow_edit_catalog(rows)
                    row_positions = tuple(i for i, key in enumerate(row_fields) if key in _FLOW_SHARED_VECTOR_FIELDS)
                    value_positions = tuple(i for i, key in enumerate(value_fields) if key in _FLOW_SHARED_VECTOR_FIELDS)
                    component_bytes = dict.fromkeys(("row_values", "business_values", "absent_indices",
                                                    "vector_references", "edit_bindings"), 0)
                    for row in rows:
                        values = row["values"]
                        row_array, row_refs = _flow_row_array(row_fields, row, vector_indices, row_positions)
                        value_array, value_refs = _flow_row_array(value_fields, values, vector_indices, value_positions)
                        bindings = _flow_edit_bindings(row.get("field_mutations"), edit_indices)
                        if bindings is not None:
                            row_array[row_fields.index("field_mutations")] = None
                        components = {
                            "row_values": row_array, "business_values": value_array,
                            "absent_indices": [[i for i, key in enumerate(row_fields) if key not in row],
                                               [i for i, key in enumerate(value_fields) if key not in values]],
                            "vector_references": [row_refs, value_refs], "edit_bindings": bindings,
                        }
                        for key, value in components.items():
                            component_bytes[key] += len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                    for key, value in component_bytes.items():
                        record_property(f"representation_{key}_bytes", value)

                started = time.perf_counter()
                reference = hashlib.sha256()
                parts, size = [], 0
                from collections.abc import Mapping

                def reference_json_value(value):
                    if isinstance(value, Mapping):
                        return dict(value)
                    raise TypeError(f"unsupported canonical reference value: {type(value).__name__}")

                encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                           default=reference_json_value)
                for part in encoder.iterencode(payload):
                    parts.append(part)
                    size += len(part)
                    if size >= 65536:
                        reference.update("".join(parts).encode("utf-8"))
                        parts.clear()
                        size = 0
                if parts:
                    reference.update("".join(parts).encode("utf-8"))
                record_property("canonical_hash_reference_ms", (time.perf_counter() - started) * 1000)
                started = time.perf_counter()
                current_hash = canonical_content_hash(payload)
                record_property("canonical_hash_current_ms", (time.perf_counter() - started) * 1000)
                assert current_hash == reference.hexdigest()
            metadata = payload["presentation"]["metadata"]
            assert "financial_contract" not in metadata
            display = build_cloud_financial_display(rows=payload["rows"], columns=[], view_key="flow",
                scope_key="project-1", snapshot_revision=payload["projection_revision"], financial_contract=None,
                scope_status_summary=metadata["scope_status_summary"], language="zh",
                authoritative_footer=metadata["authoritative_footer"], expected_total_count=len(payload["rows"]),
                expected_query_hash=payload["paging"]["query_hash"],
                expected_result_content_hash=payload["paging"]["result_content_hash"])
            assert display.fixed_summary_text == f"流程总数 {extra_rows + 2:,} | 财务汇总暂不可用"
            assert display.project_metrics == {}
            assert client.get("/runtime/snapshots", params=params, headers=_headers()).status_code == 503
            unknown = client.get("/runtime/snapshots", params={**params, "scope_key": "unknown-project"},
                headers={**_headers(), "X-CostFlow-Flow-Bundle": "flow_bundle.v1", "Accept-Encoding": "gzip"})
            assert unknown.status_code == 400 and unknown.json()["code"] == "invalid_runtime_snapshot"
            if flow_root and not extra_rows:
                import os

                from costflow.services.cloud_runtime import (
                    CloudScope,
                    HttpCloudRuntime,
                    HttpxCloudRuntimeAdapter,
                    SessionReady,
                    VerifiedSnapshotStore,
                )
                from tests.test_cloud_runtime import _Protector

                cache_path = tmp_path / "postgres-root-cache.sqlite"
                protector = None if os.name == "nt" else _Protector()
                cache = VerifiedSnapshotStore(cache_path, protector=protector)
                adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", client=client,
                    token_provider=lambda: "fixture", session_id_provider=lambda: "session-1",
                    session_registrar=lambda: SessionReady("reader", "session-1", True),
                    flow_bundle_enabled=True, flow_root_enabled=True, flow_bucket_rows_enabled=True)
                scope = CloudScope("reader", "local", "project-1", "flow")
                runtime = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=("project-1",))
                requests = []
                client.event_hooks["request"].append(lambda request: requests.append(request.url.path))
                activated = runtime.load_authoritative_snapshot(scope)
                assert requests.count("/runtime/snapshots/manifest") == 1
                assert requests.count("/runtime/snapshots") == 1
                client.app.state.runtime_snapshot_cache = RuntimeSnapshotCache()
                manifest = adapter.fetch_snapshot_manifest(scope)
                assert manifest.content_hash_schema == activated.manifest.content_hash_schema == "flow_bucket_root.v1"
                assert manifest.content_hash == activated.manifest.content_hash
                assert len(activated.payload["rows"]) == 3
                reopened = VerifiedSnapshotStore(cache_path, protector=protector).load(activated.manifest)
                assert reopened is not None and reopened.payload == activated.payload
                requests.clear()
                flat_row_hash_calls.clear()
                new_runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(cache_path, protector=protector),
                    authorized_project_ids=("project-1",))
                assert new_runtime.load_authoritative_snapshot(scope).payload == activated.payload
                assert requests.count("/runtime/snapshots") == 0
                assert not flat_row_hash_calls

                def no_network(*args, **kwargs):
                    raise AssertionError("root memory reopen must not fetch a complete snapshot")

                monkeypatch.setattr(adapter, "_request", no_network)
                assert runtime.load_cached_complete_snapshot(scope).payload["rows"] is activated.payload["rows"]
    finally:
        provider.close()


@pytest.mark.parametrize("mode", ["eager", "deferred_v1"])
def test_publication_flow_identities_equal_independent_singletons(postgres_dsn, monkeypatch, mode):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", mode)
    _run_async(_assert_publication_flow_identities(postgres_dsn, mode=mode))


async def _assert_publication_flow_identities(dsn, *, mode):
    repository = PostgresBusinessRepository(dsn)

    async def read(cur, projects, *, grouped):
        queries = []

        def build(fetchall):
            def counted(sql, params):
                queries.append(sql)
                return fetchall(sql, params)

            provider = PostgresReadModelProvider("", query_runner=counted, query_runner_trust_jsonb=True)
            if grouped:
                return provider.publication_flow_identities(project_ids=projects)
            return {project: provider.scope_status_flow_identity(scope_key=project, authorized_project_ids=(project,))
                    for project in projects}

        return await _build_with_transaction_reader(cur, build), queries

    try:
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                for grouped in (False, True):
                    with pytest.raises(ReadModelUnavailable, match="identity is unavailable"):
                        await read(cur, ("project-1",), grouped=grouped)
                await cur.execute("insert into business_flow_projection_outputs(output_revision) values(0)")
                for grouped in (False, True):
                    with pytest.raises(ReadModelUnavailable, match="identity is unavailable"):
                        await read(cur, ("project-1",), grouped=grouped)
        await _seed(repository)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("insert into source_transactions(source_key,record_key,amount,flow_type,status,is_deleted) values "
                                  "('speed_lark','shared','1','Speed Lark','Approved',0),"
                                  "('ramp','shared','1','Ramp','Approved',0),"
                                  "('speed_lark','parent-only','1','Speed Lark','Approved',0),"
                                  "('speed_lark','deleted','1','Speed Lark','Approved',1),"
                                  "('speed_lark','excluded-from-cost','1','Speed Lark','Draft',0)")
                for source, record, row, project, leaf in (
                    ("speed_lark", "shared", "a", "P-a", True),
                    ("speed_lark", "shared", "b", "P-a", True),
                    ("speed_lark", "shared", "c", "P-b", True),
                    ("ramp", "shared", "d", "P-a", True),
                    ("speed_lark", "parent-only", "e", "P-a", False),
                    ("speed_lark", "deleted", "f", "P-a", True),
                    ("speed_lark", "orphan", "g", "P-a", True),
                    ("speed_lark", "excluded-from-cost", "h", "P-a", True),
                ):
                    await cur.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                                      "level,sort_order,is_leaf,recognized_project_id,output_revision) "
                                      "values('local',%s,%s,50000,%s,0,0,%s,%s,1)", (source, record, row, leaf, project))
                await cur.execute("insert into business_flow_projection_outputs(output_revision) values(11)")
                await cur.execute("insert into business_project_analysis_heads(org_id,project_id,revision,schema_version,manifest) "
                                  "values('local','project-1',7,'fixture','{}')")
        projects = ("P-a", "P-b", "P-empty", "project-1")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                guard = await acquire_scope(cur, DependencyScope(project_ids=projects), write=False)
                independent, original_queries = await read(cur, projects, grouped=False)
                batch, queries = await read(cur, projects, grouped=True)
                assert batch == independent
                assert len(original_queries) == (1 if mode == "deferred_v1" else 2) * len(projects)
                assert len(queries) == 1
                assert {project: item["flow_count"] for project, item in batch.items()} == {
                    "P-a": 3, "P-b": 1, "P-empty": 0, "project-1": 2,
                }
                # Existing off-process costs/payments and split leaves do not
                # add physical workflows; dynamic-cost exclusion does not remove them.
                assert batch["project-1"]["flow_projection_revision"] == ("11" if mode == "deferred_v1" else "7")
                assert batch["P-a"]["flow_projection_revision"] == "11"
                subset, _ = await read(cur, ("P-b",), grouped=True)
                assert subset == {"P-b": independent["P-b"]}
                empty, empty_queries = await read(cur, (), grouped=True)
                assert empty == {} and empty_queries == []
                await validate_projection_scope(cur, guard)
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("update source_transactions set is_deleted=1 where source_key='speed_lark' and record_key='shared'")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                guard = await acquire_scope(cur, DependencyScope(project_ids=projects), write=False)
                independent, _ = await read(cur, projects, grouped=False)
                current, _ = await read(cur, projects, grouped=True)
                assert current == independent
                assert current["P-a"]["flow_count"] == 2 and current["P-b"]["flow_count"] == 0
                await validate_projection_scope(cur, guard)
    finally:
        await repository._pool.close()


@pytest.mark.parametrize("projects,row_count", [((), 1010), (("project-1",), 1010),
    (("empty-project",), 1010), pytest.param((), 40000, id="complete-40000")])
def test_complete_flow_one_detail_query_matches_legacy_pages(postgres_dsn, projects, row_count, monkeypatch, record_property):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    import asyncio
    from time import perf_counter

    class CountedProvider(PostgresReadModelProvider):
        def _iter_rows(self, sql, params, **kwargs):
            self.queries.append(sql)
            if "flow_history_keys as materialized" in sql:
                self.complete_query = (sql, params)
                self.complete_connection_pid = self._read_context.connection.info.backend_pid
                assert self._read_context.connection.execute("show jit").fetchone()["jit"] == "off"
                if row_count == 40000:
                    import json
                    plan = self._read_context.connection.execute("explain (format json) " + sql, params).fetchone()
                    record_property("complete_estimated_plan", json.dumps(plan))
                self._read_context.connection.execute("set local statement_timeout='15s'")
            yield from super()._iter_rows(sql, params, **kwargs)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        provider = CountedProvider(postgres_dsn)
        provider.queries = []
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("update source_transactions set desc_details=%s "
                    "where source_key='ramp' and record_key='published-1'", ('["unchanged",1,null]',))
                await conn.execute("insert into source_transactions(source_key,record_key,amount,flow_type,status) "
                    "select 'ramp','complete-'||n,'1','Ramp','Approved' from generate_series(1,%s) n", (row_count,))
                await conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,"
                    "row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision) "
                    "select 'local','ramp','complete-'||n,10000+n,'complete-'||n,0,0,true,'project-1',1,1 "
                    "from generate_series(1,%s) n", (row_count,))
                await conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,"
                    "row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision) values "
                    "('local','ramp','published-1',901,'shared-other-project',0,3,true,'project-2',10,1),"
                    "('foreign','ramp','published-1',901,'foreign-private-row',0,0,true,'private-project',10,1)")
                await conn.execute("insert into source_transactions(source_key,record_key,amount,is_deleted) "
                    "values('ramp','deleted-complete-source','1',1)")
                await conn.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,"
                    "row_id,level,sort_order,is_leaf,recognized_project_id,split_amount,output_revision) values "
                    "('local','ramp','deleted-complete-source',999999,'deleted-complete-leaf',0,0,true,'project-1',1,1)")
                await conn.execute("insert into business_contract_attribution_rows(org_id,row_id,contract_ids_json,output_revision) "
                    "values('local','published-1-0','[\"auto\"]',9),"
                    "('local','published-1-1','[\"automatic-replaced\"]',9),"
                    "('foreign','published-2-0','[\"private-contract\"]',99)")
                await conn.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json,revision) "
                    "values('local','published-1-1','[\"manual\"]',12)")
                await conn.execute("update source_transactions set sw_cost_code=case "
                    "when record_key='published-1' then '01-01-0010 Labor | missing' "
                    "when record_key='published-2' then '' else '001-0110' end, "
                    "desc_cost_code='01-01-0000' where source_key='ramp'")
                for key, reference, payload in (
                    ("h1", "published-1-0", {"row_id": "published-1-0", "record_id": "901", "old_value": "a", "new_value": "b"}),
                    ("h2", "published-1", {"old_value": "a", "new_value": "b"}),
                    ("h3", "902", {"old_value": "x", "new_value": "y"}),
                    ("h4", "unrelated", {"row_id": "published-1-1", "old_value": "c", "new_value": "d"}),
                ):
                    import json
                    await conn.execute("insert into business_adjustment_history(source_key,source_name,reference_key,payload,migrated_at) "
                        "values(%s,'fixture',%s,%s::jsonb,'2026-09-13T00:00:00Z')", (key, reference, json.dumps(payload)))
                await conn.execute("insert into business_adjustment_history(source_key,source_name,reference_key,payload) "
                    "select 'unrelated-'||n,'fixture','unrelated-'||n,'{}'::jsonb from generate_series(1,10000) n")
                # The fixture just bulk-created its entire dataset. Give the
                # planner the cardinality a populated database normally has;
                # do not benchmark an estimated one-row empty-schema plan.
                for table in ("source_transactions", "business_flow_projection_leaf_rows", "business_adjustment_history"):
                    await conn.execute("analyze " + table)
            started = perf_counter()
            with monkeypatch.context() as complete_path:
                def forbidden_native_encoding(*args, **kwargs):
                    raise AssertionError("complete runtime inputs encoded a discarded native checksum")

                complete_path.setattr("business_api.postgres_read_models._flow_canonical_hash", forbidden_native_encoding)
                complete = await asyncio.to_thread(provider.read_complete_flow_projection_at_event,
                    project_ids=projects, event_sequence=7)
            with provider._connection_pool().connection() as reused:
                assert reused.info.backend_pid == provider.complete_connection_pid
                assert reused.execute("show jit").fetchone()["jit"] == "on"
            record_property("complete_reader_ms", (perf_counter() - started) * 1000)
            record_property("complete_reader_sql_count", len(provider.queries))
            assert provider._flow_base_cache_payload is None, "complete reads must not retain legacy full-text inventories"
            assert not complete["has_more"] and not complete["next_cursor"]
            assert len(complete["details"]) == (0 if projects == ("empty-project",) else row_count + 3 if projects else row_count + 4)
            if complete["details"]:
                rows = {row["row_id"]: row for row in complete["details"]}
                assert rows["published-1-0"]["desc_details"] == '["unchanged",1,null]'
                for row_id, contracts, revision in (
                    ("published-1-0", ["auto"], 9),
                    ("published-1-1", ["manual"], 12),
                    ("published-2-0", [], 0),
                ):
                    assert rows[row_id]["contract_ids"] == contracts
                    assert rows[row_id]["contract_override_revision"] == revision
                assert "private-contract" not in str(complete)
                assert "foreign-private-row" not in str(complete)
                assert "deleted-complete-leaf" not in str(complete)
                for row_id in ("published-1-0", "published-1-1"):
                    assert rows[row_id]["record_row_ids"] == ["published-1-0", "published-1-1", "shared-other-project"]
                    assert rows[row_id]["project_ids"] == ["project-1", "project-2"]
                    assert rows[row_id]["recognized_project_id"] == "project-1"
                if projects:
                    assert "shared-other-project" not in rows
                assert rows["published-1-0"]["sw_cost_code"] == "01-01-0010 Labor | missing"
                assert rows["published-2-0"]["sw_cost_code"] == "01-01-0000 Labor"
                assert rows["complete-1"]["sw_cost_code"] == "01-01-0010 Labor"
                assert rows["published-1-0"]["adjustment_log"] == "a → b\na → b"
                assert rows["published-1-1"]["adjustment_log"] == "a → b\na → b\nc → d"
                assert rows["published-2-0"]["adjustment_log"] == "x → y"
                async with repository._pool.connection() as conn:
                    query, params = provider.complete_query
                    # Explain the same planner regime used by the complete read.
                    await conn.execute("set local jit=off")
                    await conn.execute("set local enable_nestloop=off")
                    plan_row = await (await conn.execute("explain (analyze, format json) " + query, params)).fetchone()
                explained = next(iter(plan_row.values()))[0]
                record_property("complete_sql_execution_ms", explained["Execution Time"])
                record_property("complete_sql_planning_ms", explained["Planning Time"])
                plan = explained["Plan"]
                nodes = [plan]
                scans = []
                for node in nodes:
                    nodes.extend(node.get("Plans", []))
                    if node.get("Relation Name") == "business_adjustment_history" or node.get("CTE Name") == "flow_history_keys":
                        scans.append(node)
                assert scans and all(node["Actual Loops"] <= 1 for node in scans), scans
                history_targets = [node for node in nodes if node.get("Subplan Name") == "CTE flow_history_targets"]
                assert len(history_targets) == 1
                # Four local leaves can match: the shared project-2 leaf
                # contributes two of the ten distinct identity bindings.
                assert 0 < history_targets[0]["Actual Rows"] <= 10
                if not projects:
                    assert history_targets[0]["Actual Rows"] == 10
                record_property("matched_history_candidate_rows", history_targets[0]["Actual Rows"])
                token_scans = [node for node in nodes if node.get("Node Type") == "Function Scan"
                               and node.get("Alias") == "source_code"]
                assert len(token_scans) == 1 and token_scans[0]["Actual Loops"] == 3, token_scans
                sibling_groups = [node for node in nodes if node.get("Subplan Name") == "CTE flow_record_siblings"]
                assert len(sibling_groups) == 1 and sibling_groups[0]["Actual Loops"] == 1, sibling_groups
                # The sibling CTE includes the deliberately retained tombstone
                # leaf; the source join must exclude it from the final result.
                assert sibling_groups[0]["Actual Rows"] == row_count + 3
            assert not any("attribution_lookup" in sql or "attribution_map" in sql for sql in provider.queries)
            assert sum("as canonical_content_row" in sql for sql in provider.queries) == 1
            assert not any(") canonical_rows order by" in sql for sql in provider.queries)
            pages = []
            cursor = ""
            while True:
                page = await asyncio.to_thread(provider.complete_flow_projection_at_event,
                    project_ids=projects, event_sequence=7, limit=1000, cursor=cursor)
                pages.extend(page["details"])
                for key in ("full_content_hash", "total_count", "authoritative_footer", "logical_hash", "rollups"):
                    assert page[key] == complete[key], key
                if not page["has_more"]:
                    break
                cursor = page["next_cursor"]
            assert pages == complete["details"]
        finally:
            provider.close()
            await repository._pool.close()

    _run_async(scenario())


def test_complete_flow_cursor_closes_on_conversion_failure(postgres_dsn, monkeypatch):
    import business_api.postgres_read_models as read_models

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    _run_async(_seed_complete_flow_rows(postgres_dsn, 2))
    provider = PostgresReadModelProvider(postgres_dsn, pool_max_size=1)
    original_detail = read_models._flow_detail
    visits = []
    try:
        def fail_second_row(row):
            connection = provider._read_context.connection
            visits.append(connection.info.backend_pid)
            cursors = connection.execute(
                "select name from pg_cursors where name like 'costflow_complete_%'"
            ).fetchall()
            assert len(cursors) == 1
            if len(visits) == 2:
                raise ValueError("injected complete FLOW conversion failure")
            return original_detail(row)

        with monkeypatch.context() as failure:
            failure.setattr(read_models, "_flow_detail", fail_second_row)
            with pytest.raises(ValueError, match="injected complete FLOW conversion failure"):
                provider.read_complete_flow_projection_at_event(
                    project_ids=("project-1",), event_sequence=0
                )
        assert len(visits) == 2
        with provider._connection_pool().connection() as connection:
            assert connection.info.backend_pid == visits[0]
            assert connection.execute(
                "select name from pg_cursors where name like 'costflow_complete_%'"
            ).fetchall() == []
            assert connection.execute("show enable_nestloop").fetchone()["enable_nestloop"] == "on"
            assert connection.execute("show jit").fetchone()["jit"] == "on"
        complete = provider.read_complete_flow_projection_at_event(
            project_ids=("project-1",), event_sequence=0
        )
        assert len(complete["details"]) == 5
        assert not complete["has_more"] and not complete["next_cursor"]
    finally:
        provider.close()


@pytest.mark.parametrize("records", [[], (("ramp",),), (("ramp", ""),), ((" ramp", "r1"),), ("ramp",)])
def test_source_flow_patch_rejects_malformed_identity_before_sql(records):
    def unexpected(*args):
        raise AssertionError("malformed source identity reached SQL")

    provider = PostgresReadModelProvider("", query_runner=unexpected)
    with pytest.raises(ValueError, match="source identities"):
        provider.flow_source_patch_rows(project_ids=(), source_records=records)


@pytest.mark.parametrize("projects", [[], ("",), (" project-1",), (None,)])
def test_flow_baseline_capture_rejects_malformed_scope_before_sql(projects):
    from business_api.models import UserContext
    from business_api.scalar_flow_content import capture_flow_change_baselines

    class NoQuery:
        async def execute(self, *args):
            raise AssertionError("invalid baseline scope reached SQL")

    async def exercise():
        with pytest.raises(ValueError, match="project identities"):
            await capture_flow_change_baselines(NoQuery(), user=UserContext(user_id="reader", role="editor"),
                                                project_ids=projects)
        assert await capture_flow_change_baselines(NoQuery(),
            user=UserContext(user_id="reader", role="editor"), project_ids=()) == ()

    _run_async(exercise())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_published_allocation_display_basis_sql_matches_rows_without_fact_writes(postgres_dsn):
    import json
    from copy import deepcopy

    from business_api.authority_jobs import _json
    from business_api.postgres_read_models import _flow_detail, _flow_query_cell_sql
    from tests.test_contract_display import _published_kirk_display_rows

    initial = _published_kirk_display_rows()[0]
    cases = []
    for change in ({}, {"is_user_modified": True}, {"recognized_project_state": "ignored"},
                   {"recognized_cost_code_state": "user"}, {"split_amount": 16200.01},
                   {"project_name": "125 Kirk Ave"}, {"contract_allocations": []},
                   {"contract_ids": []}, {"override_contract_ids_json": "[]"},
                   {"warning_flags": ["manual_contract_pending_restore:line_missing"]}):
        row = {**deepcopy(initial), **change}
        if "contract_allocations" in change:
            row["contract_allocations_json"] = _json(row["contract_allocations"])
        cases.append(row)
    for key, value in (("source_item_id", "wrong-item"), ("contract_line_ids", ["wrong-line"]),
                       ("amount_minor", "1620000"), ("basis", "source_contract_change_order_conflict")):
        row = deepcopy(initial)
        row["contract_allocations"][0][key] = value
        row["contract_allocations_json"] = _json(row["contract_allocations"])
        cases.append(row)
    for value in ({}, None, ["kirk-line", "kirk-line"], [1]):
        row = deepcopy(initial)
        row["contract_allocation"]["contract_line_ids"] = value
        cases.append(row)

    escaped = deepcopy(initial)
    escaped["project_name"] = '陈 家 "A"\\B'
    escaped["contract_allocation"]["project_id"] = "raw:" + escaped["project_name"]
    escaped["contract_allocation"]["contract_line_ids"] = ['line "一"', 'site\\west']
    escaped["contract_allocations"][0].update(project_id=escaped["contract_allocation"]["project_id"],
        contract_line_ids=escaped["contract_allocation"]["contract_line_ids"])
    escaped["contract_allocations_json"] = _json(escaped["contract_allocations"])
    cases.append(escaped)
    for raw_text in ("{", "[" * 20_000, json.dumps(initial["contract_allocations"]),
                     json.dumps(initial["contract_allocations"], indent=2),
                     json.dumps(initial["contract_allocations"], ensure_ascii=False, separators=(",", ":"))):
        assert raw_text != initial["contract_allocations_json"]
        cases.append({**deepcopy(initial), "contract_allocations_json": raw_text})

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cur:
                    for row in cases:
                        raw = deepcopy(row)
                        raw.pop("project_id")
                        raw["split_project_name"] = raw["project_name"]
                        raw["contract_ids_json"] = json.dumps(raw.pop("contract_ids"))
                        raw.pop("contract_allocations")
                        expected = _flow_detail(raw)["split_basis"]
                        override = raw.get("override_contract_ids_json")
                        fixture = {"leaf": raw, "attribution": {
                            "contract_ids_json": raw["contract_ids_json"],
                            "allocations_json": raw["contract_allocations_json"]}, "override": {
                            "row_id": "manual" if override is not None else None,
                            "contract_ids_json": override, "raw_json": "{}"}}
                        expression = _flow_query_cell_sql("split_basis")
                        query = """with data as (select %s::jsonb as value)
                        select """ + expression + """ as basis from data
                        cross join lateral jsonb_to_record(data.value->'leaf') leaf(
                            split_basis text,project_name text,recognized_project_name text,recognized_project_id text,
                            recognized_project_state text,recognized_cost_code text,
                            recognized_cost_code_state text,split_amount numeric,
                            contract_allocation jsonb,warning_flags jsonb,is_user_modified boolean)
                        cross join lateral jsonb_to_record(data.value->'attribution') attribution(
                            contract_ids_json text,allocations_json text)
                        cross join lateral jsonb_to_record(data.value->'override') override(
                            row_id text,contract_ids_json text,raw_json text)
                        cross join (select ''::text as split_basis,'{}'::text as leaf_overrides_json) manual
                        cross join (select ''::text as split_basis) source"""
                        await cur.execute(query, (json.dumps(fixture),))
                        actual = (await cur.fetchone())["basis"]
                        assert actual == expected, fixture
                        await cur.execute("select count(*) as matches from (" + query +
                            ") rendered where basis='source_contract_change_order_conflict'", (json.dumps(fixture),))
                        assert (await cur.fetchone())["matches"] == int(expected == "source_contract_change_order_conflict")
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_published_basis_normal_flow_pages_queries_and_hashes_agree(postgres_dsn):
    import base64
    import json

    from business_api.authority_jobs import _json
    from business_api.postgres_read_models import _flow_details_content_hash
    from business_api.project_analysis_outputs import rebuild_project_analysis
    from business_api.runtime_snapshot_builder import normalize_runtime_snapshot
    from costflow.services.cloud_runtime import canonical_flow_content_hash
    from costflow.services.runtime_presentation import flow_display_aliases
    from tests.test_project_analysis_outputs_postgres import _seal_source_inputs

    old_basis = "source_contract_change_order_conflict"
    new_basis = "same_project_supplier_candidates"
    allocation = {"source_item_id": "published-1:0", "project_id": "project-1",
        "code": "01-01-0010", "amount_minor": 2500, "contract_id": "basis-contract",
        "contract_line_ids": ["basis-line"], "basis": new_basis, "assumed_average": False}
    metadata = {**allocation, "source_work": {"source_item_id": allocation["source_item_id"],
        "description": "ordinary original item"}}

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    # Like the eleven actual Kirk leaves: the visible presenter
                    # falls back to the payee while canonical authority retains
                    # the unbound suggestion. Do not rewrite either identity.
                    await cur.execute("update business_vendor_resolution_rows set recognized_vendor_id='',"
                        "recognized_vendor_state='suggested',recognized_vendor_name='Suggested Recipient A' "
                        "where record_key='published-1'")
                    await _seal_source_inputs(cur)
                    await cur.execute("insert into cloud_contract_ledger(org_id,id,project_id,contract_name,"
                        "contract_amount,vendor_id,award_status) values('local','basis-contract','project-1','Scope',100,'A','中标')")
                    await cur.execute("insert into cloud_contract_ledger_lines(org_id,id,contract_id,project_id,"
                        "scope_cost_code,split_amount) values('local','basis-line','basis-contract','project-1','01-01-0010',100)")
                    await cur.execute("update business_flow_projection_leaf_rows set split_basis=%s,warning_flags=%s::jsonb",
                        (old_basis, _json([old_basis, "keep-other-warning"])))
                    await cur.execute("update business_flow_projection_leaf_rows set contract_allocation=%s::jsonb "
                        "where row_id='published-1-0'", (_json(metadata),))
                    await cur.execute("update business_flow_projection_leaf_rows set is_user_modified=true,"
                        "recognized_cost_code_state='user' where row_id='published-2-0'")
                    await cur.execute("insert into business_contract_attribution_rows(org_id,row_id,project_id,"
                        "contract_ids_json,allocations_json,output_revision) values('local','published-1-0','project-1',%s,%s,1)",
                        (_json(["basis-contract"]), _json([allocation])))
                    manual_allocation = {**allocation, "source_item_id": "published-2:0", "amount_minor": 2000}
                    manual_metadata = {**manual_allocation, "source_work": {
                        "source_item_id": "published-2:0", "description": "retained manual item"}}
                    await cur.execute("update business_flow_projection_leaf_rows set contract_allocation=%s::jsonb "
                        "where row_id='published-2-0'", (_json(manual_metadata),))
                    await cur.execute("insert into business_contract_attribution_rows(org_id,row_id,project_id,"
                        "contract_ids_json,allocations_json,output_revision) values('local','published-2-0','project-1',%s,%s,1)",
                        (_json(["basis-contract"]), _json([manual_allocation])))
                    # _seed supplies source/FLOW/contract outputs, not a project head.
                    # Publish this three-leaf fixture once through the normal producer;
                    # this is setup only, not a real-clone financial recalculation.
                    publication = await rebuild_project_analysis(cur, {
                        "job_id": "display-basis-fixture-publication",
                        "job_type": "recalculate_project_rollups", "project_ids": ["project-1"],
                    })
                    await cur.execute("select project_id,revision from business_project_analysis_heads "
                                      "where org_id='local' order by project_id")
                    assert await cur.fetchall() == [{"project_id": "project-1", "revision": publication.output_revision}]
                    assert publication.output_revision > 0

                    # Every display variant below is read-only, including published
                    # project heads, packed facts and the fixture's financial outputs.
                    async def originals():
                        tables = ("source_transactions", "cloud_contract_ledger", "cloud_contract_ledger_lines",
                                  "business_flow_projection_leaf_rows", "business_vendor_resolution_rows", "business_projection_revisions",
                                  "business_project_analysis_heads", "business_project_runtime_snapshots",
                                  "business_project_rollup_outputs", "business_project_financial_seals",
                                  "business_project_financial_versions", "business_project_financial_presentations",
                                  "business_project_financial_publications", "business_project_financial_heads")
                        result = {}
                        for table in tables:
                            await cur.execute(f"select to_jsonb(t) as value from {table} t order by to_jsonb(t)::text")
                            result[table] = await cur.fetchall()
                        return result

                    before = await originals()
                    for published, expected in ((_json([allocation]), new_basis), ("{", old_basis), ("[" * 20_000, old_basis),
                                                (json.dumps([allocation], indent=2), old_basis)):
                        await cur.execute("update business_contract_attribution_rows set allocations_json=%s "
                            "where org_id='local' and row_id='published-1-0'", (published,))
                        await cur.execute("select to_jsonb(a) as value from business_contract_attribution_rows a order by row_id")
                        published_before = await cur.fetchall()

                        def read(fetchall, expected=expected):
                            provider = PostgresReadModelProvider("", query_runner=fetchall, query_runner_trust_jsonb=True)
                            full = provider.read_complete_flow_projection_at_event(project_ids=("project-1",), event_sequence=0)

                            def pages(query=None):
                                cursor = "" if query is None else "fq1." + base64.urlsafe_b64encode(
                                    _json(query).encode()).decode().rstrip("=")
                                details = []
                                page_identity = None
                                while True:
                                    page = provider.complete_flow_projection_at_event(project_ids=("project-1",),
                                        event_sequence=0, limit=1, cursor=cursor)
                                    details.extend(page["details"])
                                    identity = (page["total_count"], page["result_content_hash"], page["authoritative_footer"])
                                    assert page_identity is None or identity == page_identity
                                    page_identity = identity
                                    assert page["full_content_hash"] == full["full_content_hash"]
                                    if not page["has_more"]:
                                        assert page["total_count"] == len(details)
                                        assert _flow_details_content_hash(details) == page["result_content_hash"]
                                        return details
                                    cursor = page["next_cursor"]
                                    if query is not None:
                                        assert cursor.startswith("fq2.")

                            assert pages() == full["details"]
                            assert _flow_details_content_hash(full["details"]) == full["full_content_hash"]
                            packet = normalize_runtime_snapshot("flow", full)
                            assert canonical_flow_content_hash(packet["rows"]) == full["full_content_hash"]
                            packet_by_id = {row["row_id"]: row["values"] for row in packet["rows"]}
                            assert packet_by_id["published-1-0"]["recognized_vendor_name"] == "Suggested Recipient A"
                            assert packet_by_id["published-1-0"]["_source_recognized_vendor_name"] == "Suggested Recipient A"
                            assert packet_by_id["published-1-0"]["vendor_name"] == "Suggested Recipient A"
                            by_id = {row["row_id"]: row for row in full["details"]}
                            assert by_id["published-1-0"]["recognized_vendor_name"] == "Suggested Recipient A"
                            exact = provider.flow_record(source_key="ramp", record_key="published-1")
                            assert exact["schema_version"] == "flow_record.v1"
                            scoped_record = [row for row in full["details"] if row["record_key"] == "published-1"]
                            # The organization-scoped exact reader and project page
                            # intentionally use different transport cursor prefixes.
                            # Every other field, including private authority, must agree.
                            for exact_row, scoped_row in zip(exact["details"], scoped_record, strict=True):
                                assert exact_row.keys() == scoped_row.keys()
                                differences = {key: (exact_row[key], scoped_row[key]) for key in exact_row
                                               if exact_row[key] != scoped_row[key]}
                                assert differences == {"_cursor_project_id": ("local", "project-1")}, (exact_row["row_id"], differences)
                            assert _flow_details_content_hash(exact["details"]) == _flow_details_content_hash(scoped_record)
                            exact_packet = normalize_runtime_snapshot("flow", exact)
                            for key in ("full_content_hash", "result_content_hash", "logical_hash", "base_logical_hash"):
                                assert exact[key] == canonical_flow_content_hash(exact_packet["rows"])
                            assert len(by_id) == 3
                            assert by_id["published-1-0"]["split_basis"] == expected
                            assert by_id["published-1-1"]["split_basis"] == old_basis
                            assert by_id["published-2-0"]["split_basis"] == old_basis
                            assert flow_display_aliases(by_id["published-1-0"])["split_basis"] == expected
                            assert all(row["warning_flags"] == [old_basis, "keep-other-warning"] for row in full["details"])
                            for basis in (old_basis, new_basis):
                                selected = pages({"filters": {"split_basis": {"selected_values": [basis]}}, "sorts": []})
                                assert [row["row_id"] for row in selected] == [row["row_id"] for row in full["details"]
                                    if row["split_basis"] == basis]
                            sorted_rows = pages({"filters": {}, "sorts": [["split_basis", "asc"]]})
                            assert [row["split_basis"] for row in sorted_rows] == sorted(row["split_basis"] for row in full["details"])
                            return full["full_content_hash"]

                        await _build_with_transaction_reader(cur, read)
                        assert await originals() == before
                        await cur.execute("select to_jsonb(a) as value from business_contract_attribution_rows a order by row_id")
                        assert await cur.fetchall() == published_before
        finally:
            await repository._pool.close()

    _run_async(scenario())



@pytest.mark.parametrize("postgres_dsn", ["092"], indirect=True)
def test_raw_project_flow_cursor_pages_keep_original_name_scope_and_authority(postgres_dsn):
    import base64
    import json

    from business_api.postgres_read_models import _flow_details_content_hash
    from business_api.project_analysis_outputs import rebuild_project_analysis
    from business_api.read_models import InvalidReadModelCursor
    from business_api.runtime_snapshot_builder import normalize_runtime_snapshot
    from costflow.services.cloud_runtime import canonical_flow_content_hash
    from costflow.services.project_fact_snapshot import materialize_project_view
    from costflow.services.project_facts import project_facts_content_hash

    dotted, plain, standard = "raw:125 Kirk Ave.", "raw:125 Kirk Ave", "project-1"
    expected = {dotted: {"published-1-0", "published-1-1"}, plain: {"published-2-1"}, standard: {"published-2-0"}}

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    # Source totals stay 50 and 20. Split the second source's 20
                    # into two real ten-dollar fixture leaves in distinct groups.
                    await cur.execute("update business_flow_projection_leaf_rows set recognized_project_id='',"
                        "recognized_project_state='unmatched',recognized_project_name='125 Kirk Ave.',project_name='125 Kirk Ave.' "
                        "where record_key='published-1'")
                    await cur.execute("update business_flow_projection_leaf_rows set split_amount=10 where row_id='published-2-0'")
                    await cur.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                        "level,sort_order,is_leaf,recognized_project_id,recognized_project_name,recognized_project_state,project_name,"
                        "recognized_cost_code,recognized_cost_code_state,cost_code,split_amount,output_revision) "
                        "select org_id,source_key,record_key,record_id,'published-2-1',level,1,is_leaf,'','125 Kirk Ave','unmatched','125 Kirk Ave',"
                        "recognized_cost_code,recognized_cost_code_state,cost_code,10,output_revision "
                        "from business_flow_projection_leaf_rows where row_id='published-2-0'")
                    # The retained producer counts (source_key, standard ID),
                    # not display groups: ramp/empty and ramp/project-1.
                    await cur.execute("update business_flow_projection_outputs set leaf_rows=4,rollup_rows=2 where output_revision=1")
                    await rebuild_project_analysis(cur, {"job_id": "raw-flow-cursor-fixture-publication",
                        "job_type": "recalculate_project_rollups", "project_ids": [dotted, plain, standard]})

                    async def protected():
                        tables = ("source_transactions", "business_flow_projection_leaf_rows", "business_flow_projection_outputs", "business_vendor_resolution_rows",
                                  "business_project_analysis_heads", "business_project_runtime_snapshots", "business_projection_revisions",
                                  "business_project_financial_heads", "business_project_financial_versions", "business_project_financial_seals")
                        result = {}
                        for table in tables:
                            await cur.execute(f"select to_jsonb(t) as value from {table} t order by to_jsonb(t)::text")
                            result[table] = await cur.fetchall()
                        return result

                    before = await protected()

                    def read(fetchall):
                        provider = PostgresReadModelProvider("", query_runner=fetchall, query_runner_trust_jsonb=True)
                        for project in (dotted, plain, standard):
                            facts, digest, revision, _ = provider.project_runtime_snapshot(
                                project_id=project, view_key="project_facts", metadata_only=False)
                            assert project_facts_content_hash(facts) == digest
                            label = "Published project" if project == standard else project[4:]
                            # The normal fixture producer, not display fallback,
                            # must persist the exact authorized raw directory.
                            assert facts["payment_facts"]["context"]["project_names"] == {project: label}
                            shown = materialize_project_view(facts, "payment", expected_hash=digest,
                                expected_org_id="local", expected_project_id=project)
                            assert shown["state"] == "ready" and shown["projection_revision"] == revision
                            assert not shown["missing_requirements"]
                            assert project_facts_content_hash(facts) == digest
                        for projects in ((dotted,), (plain,), (standard,), (dotted, plain, standard)):
                            full = provider.read_complete_flow_projection_at_event(project_ids=projects, event_sequence=0)
                            assert {row["row_id"] for row in full["details"]} == set().union(*(expected[p] for p in projects))
                            pages, cursor = [], ""
                            while True:
                                page = provider.complete_flow_projection_at_event(project_ids=projects, event_sequence=0, limit=1, cursor=cursor)
                                assert page["total_count"] == full["total_count"]
                                assert page["full_content_hash"] == full["full_content_hash"]
                                assert page["authoritative_footer"] == full["authoritative_footer"]
                                pages.extend(page["details"])
                                if not page["has_more"]:
                                    break
                                assert page["next_cursor"] and page["next_cursor"] != cursor
                                cursor = page["next_cursor"]
                            assert pages == full["details"]
                            assert len({row["row_id"] for row in pages}) == len(pages)
                            assert _flow_details_content_hash(pages) == full["full_content_hash"]
                            assert canonical_flow_content_hash(normalize_runtime_snapshot("flow", full)["rows"]) == full["full_content_hash"]
                            for row in pages:
                                group = next(p for p, ids in expected.items() if row["row_id"] in ids)
                                assert row["_cursor_project_id"] == group
                                assert row["recognized_project_id"] == (standard if group == standard else "")
                                if group != standard:
                                    assert row["split_project_name"] == group.removeprefix("raw:")
                            assert sum(row["split_amount"] for row in pages) == sum({dotted: 50, plain: 10, standard: 10}[p] for p in projects)
                            filtered_ids = set().union(*(expected[p] for p in projects))
                            filters = {"request_no": {"selected_values": ["2026083101"]}}
                            if len(projects) > 1:
                                # Exercise a real two-page subset, not just an
                                # all-matching query cursor over the four rows.
                                filters["split_amount"] = {"num_min": 20}
                                filtered_ids = expected[dotted]
                            query = {"filters": filters,
                                     "sorts": [["split_amount", "desc"]]}
                            query_cursor = "fq1." + base64.urlsafe_b64encode(json.dumps(query).encode()).decode().rstrip("=")
                            selected, result_hash = [], None
                            while True:
                                page = provider.complete_flow_projection_at_event(project_ids=projects, event_sequence=0, limit=1, cursor=query_cursor)
                                assert page["full_content_hash"] == full["full_content_hash"]
                                assert page["total_count"] == len(filtered_ids)
                                assert result_hash is None or result_hash == page["result_content_hash"]
                                result_hash = page["result_content_hash"]
                                selected.extend(page["details"])
                                if not page["has_more"]:
                                    break
                                assert page["next_cursor"].startswith("fq2.") and page["next_cursor"] != query_cursor
                                query_cursor = page["next_cursor"]
                            assert {row["row_id"] for row in selected} == filtered_ids
                            assert len(selected) == len(filtered_ids)
                            assert _flow_details_content_hash(selected) == result_hash
                        first = provider.complete_flow_projection_at_event(project_ids=(dotted,), event_sequence=0, limit=1)
                        assert first["has_more"]
                        for other in (plain, standard):
                            with pytest.raises(InvalidReadModelCursor):
                                provider.complete_flow_projection_at_event(project_ids=(other,), event_sequence=0,
                                                                           limit=1, cursor=first["next_cursor"])

                    await _build_with_transaction_reader(cur, read)
                    assert await protected() == before
        finally:
            await repository._pool.close()

    _run_async(scenario())
