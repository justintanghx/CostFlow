"""Offline checks for the default-off Payment binding boundary."""

import importlib.util
import os
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch

from business_api import api_shadow_payment_binding as binding
from business_api.models import UserContext


def _source_module_path(module_name, candidate):
    """Prefer the reviewed external candidate, then the installed repository module."""
    if candidate.is_file():
        return candidate
    import business_api

    short = module_name.removeprefix("business_api.")
    for directory in business_api.__path__:
        standard = Path(directory) / (short + ".py")
        if standard.is_file():
            return standard
    raise FileNotFoundError(f"source module unavailable: {module_name}")


class _Cursor:
    def __init__(self, target):
        self.target = target
        self.execute = AsyncMock()

    async def fetchone(self):
        return self.target

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass


class _Connection:
    def __init__(self, target):
        self.cursor_value = _Cursor(target)

    def cursor(self):
        return self.cursor_value

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass


class BindingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = SimpleNamespace(org_id="local", role="super_admin")
        self.target = {"db": binding.DATABASE, "role": binding.ROLE,
                       "unix_socket": True}
        self.connection = _Connection(self.target)
        self.repo = SimpleNamespace(
            _pool=SimpleNamespace(connection=lambda: self.connection))

    async def test_dependency_readback_precedes_capture(self):
        claim = SimpleNamespace(source_id="payment", claim_id="example")
        events = []

        async def dependencies(_publication, _cur):
            events.append("dependencies")

        async def capture(*_args, **_kwargs):
            events.append("capture")
            return {"run": "staged"}

        async def prepare(*_args, **_kwargs):
            events.append("prepare")
            return {"batch": "prepared"}

        with (patch.object(binding, "require_publication_enabled"),
              patch.object(binding.ApiPaymentSourcePublication, "_dependencies",
                           new=dependencies),
              patch.object(binding, "capture_payment_source", new=capture),
              patch.object(binding.ApiPaymentSourcePublication, "prepare_for_claim",
                           new=prepare)):
            worker = binding.build_payment_worker(
                self.repo, transport=object(), user=self.user)
            result = await worker.collector(claim)
        self.assertEqual(result, {"batch": "prepared"})
        self.assertEqual(events, ["dependencies", "capture", "prepare"])
        self.assertEqual(worker.source_id, "payment")

    async def test_wrong_database_never_captures(self):
        self.target["db"] = "postgres"
        capture = AsyncMock()
        with (patch.object(binding, "require_publication_enabled"),
              patch.object(binding, "capture_payment_source", new=capture)):
            worker = binding.build_payment_worker(
                self.repo, transport=object(), user=self.user)
            with self.assertRaisesRegex(ValueError, "shadow_target_changed"):
                await worker.collector(SimpleNamespace(source_id="payment"))
        capture.assert_not_awaited()

    async def test_wrong_database_never_claims_schedule(self):
        self.target["db"] = "postgres"
        with (patch.object(binding, "require_publication_enabled"),
              patch.dict(binding.os.environ, {
                  binding.FEATURE: "1", "BUSINESS_API_LARK_API_SYNC_ENABLED": "1"})):
            worker = binding.build_payment_worker(
                self.repo, transport=object(), user=self.user)
            worker.schedule.claim = AsyncMock()
            with self.assertRaisesRegex(ValueError, "shadow_target_changed"):
                await worker.run_once()
        worker.schedule.claim.assert_not_awaited()

    async def test_disabled_worker_does_not_open_database(self):
        with patch.dict(binding.os.environ, {
            binding.FEATURE: "0", "BUSINESS_API_LARK_API_SYNC_ENABLED": "0"}):
            worker = binding.build_payment_worker(
                self.repo, transport=object(), user=self.user)
            self.assertEqual(await worker.run_once(), {"status": "disabled"})
        self.connection.cursor_value.execute.assert_not_awaited()

    async def test_batch_deadline_refuses_database_read(self):
        with patch.object(binding, "_now", return_value=datetime(
                2026, 10, 26, 1, 23, 40, tzinfo=UTC)):
            with self.assertRaisesRegex(ValueError, "window_closed"):
                await binding.assert_payment_ready(self.repo, user=self.user)
        self.connection.cursor_value.execute.assert_not_awaited()

    async def test_unready_dependencies_never_capture(self):
        capture = AsyncMock()
        with (patch.object(binding, "require_publication_enabled"),
              patch.object(binding, "capture_payment_source", new=capture),
              patch.object(binding.ApiPaymentSourcePublication, "_dependencies",
                           new=AsyncMock(side_effect=ValueError("unready")))):
            worker = binding.build_payment_worker(
                self.repo, transport=object(), user=self.user)
            with self.assertRaisesRegex(ValueError, "unready"):
                await worker.collector(SimpleNamespace(source_id="payment"))
        capture.assert_not_awaited()

    async def test_unqualified_user_never_opens_database(self):
        self.user.role = "viewer"
        with self.assertRaisesRegex(ValueError, "shadow_user_unqualified"):
            await binding.assert_payment_ready(self.repo, user=self.user)
        self.connection.cursor_value.execute.assert_not_awaited()

    async def test_missing_transport_refused(self):
        with self.assertRaisesRegex(ValueError, "transport_required"):
            binding.build_payment_worker(self.repo, transport=None, user=self.user)

    async def test_speed_source_then_exact_readback_without_finance_claim(self):
        events = []
        run = {"source_key": "speed_lark", "run_id": "server-only"}
        result = {"batch_id": "batch", "financial_state": "not_ready"}

        async def check(*_args, **_kwargs):
            events.append("target")

        async def prepare(actual_run, **_kwargs):
            self.assertIs(actual_run, run)
            events.append("prepare")
            return {"batch_id": "batch"}

        async def publish(batch_id, **_kwargs):
            self.assertEqual(batch_id, "batch")
            events.append("publish")
            return result

        async def readback(batch_id, **_kwargs):
            self.assertEqual(batch_id, "batch")
            events.append("readback")
            return result

        publisher = SimpleNamespace(prepare=prepare, publish=publish,
                                    readback=readback)
        speed = ModuleType("business_api.api_speed_source_bootstrap")
        speed.ApiSpeedSourceBootstrap = lambda _repo: publisher
        with (patch.object(binding, "assert_shadow_target", new=check),
              patch.dict(sys.modules, {speed.__name__: speed})):
            saved = await binding.publish_initial_speed(
                self.repo, run=run, user=self.user, session_id="session")
        self.assertEqual(saved, result)
        self.assertEqual(events, ["target", "prepare", "publish", "readback"])

    async def test_speed_readback_cannot_claim_finance_ready(self):
        publisher = SimpleNamespace(
            prepare=AsyncMock(return_value={"batch_id": "batch"}),
            publish=AsyncMock(return_value={"financial_state": "ready"}),
            readback=AsyncMock(return_value={"financial_state": "ready"}))
        speed = ModuleType("business_api.api_speed_source_bootstrap")
        speed.ApiSpeedSourceBootstrap = lambda _repo: publisher
        with (patch.object(binding, "assert_shadow_target", new=AsyncMock()),
              patch.dict(sys.modules, {speed.__name__: speed})):
            with self.assertRaisesRegex(ValueError, "speed_shadow_readback_changed"):
                await binding.publish_initial_speed(
                    self.repo, run={}, user=self.user, session_id="session")

    async def test_wrong_target_prevents_speed_publication(self):
        self.target["db"] = "postgres"
        with patch.object(binding, "require_publication_enabled"):
            with self.assertRaisesRegex(ValueError, "shadow_target_changed"):
                await binding.publish_initial_speed(
                    self.repo, run={}, user=self.user, session_id="session")


class PaymentPostprocessingBindingTests(unittest.IsolatedAsyncioTestCase):
    """The approved shrink uses the original durable file path, without I/O."""

    @classmethod
    def setUpClass(cls):
        cls.previous = {}
        root = Path(__file__).resolve().parents[1] / "business_api"
        for name in ("api_payment_source_nightly_binding",
                     "api_remaining_source_nightly_runtime"):
            full_name = "business_api." + name
            cls.previous[full_name] = sys.modules.get(full_name)
            spec = importlib.util.spec_from_file_location(full_name, _source_module_path(name, root / (name + ".py")))
            module = importlib.util.module_from_spec(spec)
            sys.modules[full_name] = module
            spec.loader.exec_module(module)
            setattr(cls, "normal" if name.startswith("api_payment") else "runtime", module)

    @classmethod
    def tearDownClass(cls):
        for name, previous in cls.previous.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous







    async def test_runtime_selects_full_payment_but_does_not_start_it(self):
        from fastapi import FastAPI

        app = FastAPI()
        app.state.repository = SimpleNamespace(_pool=object())
        schedule_type, schedule = self.trusted_schedule(app.state.repository)
        app.state.async_postgres_pool = schedule.pool
        app.state.scheduled_original_import_authorizer = schedule.require_backend_import_authorization
        worker = SimpleNamespace(schedule=object())
        switches = {name: "0" for name in self.runtime.SOURCE_ENABLED.values()}
        switches.update({self.runtime.SOURCE_ENABLED["payment"]: "1",
                         self.runtime.FEATURE: "1",
                         "BUSINESS_API_LARK_API_SYNC_ENABLED": "1",
                         "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED": "1"})
        with (patch.dict(self.runtime.os.environ, switches),
              patch.object(self.runtime, "PostgresBusinessRepository", object),
              patch.object(self.runtime, "ApiSourceNightlySchedule", schedule_type),
              patch.object(self.runtime, "ConfiguredPaymentSourceWorker",
                           return_value=worker) as build):
            self.runtime.install_remaining_source_nightly_runtime(
                app, lambda: None)
        self.assertNotIn("source_only", build.call_args.kwargs)
        self.assertNotIn("user", build.call_args.kwargs)
        self.assertIsNone(build.call_args.kwargs["transport"])
        self.assertIs(build.call_args.kwargs["schedule"], schedule)
        self.assertEqual(app.state.remaining_source_nightly_tasks, {})
        self.assertEqual(set(app.state.remaining_source_nightly_workers), {"payment"})

    async def test_default_off_runtime_has_no_workers_tasks_or_routes(self):
        from fastapi import FastAPI

        app = FastAPI()
        app.state.repository = object()
        original_routes = tuple(app.routes)
        with (patch.dict(self.runtime.os.environ,
                         {name: "0" for name in self.runtime.SOURCE_ENABLED.values()}),
              patch.object(self.runtime, "ConfiguredPaymentSourceWorker") as build):
            self.runtime.install_remaining_source_nightly_runtime(
                app, lambda: None, payment_transport=object())
        build.assert_not_called()
        self.assertEqual(app.state.remaining_source_nightly_tasks, {})
        self.assertEqual(tuple(app.routes), original_routes)

    @staticmethod
    def trusted_schedule(repo):
        class Schedule:
            async def require_backend_import_authorization(self, *args, **kwargs):
                raise AssertionError("master authorization is not a Payment callback")

        schedule = Schedule()
        schedule.repository, schedule.pool = repo, repo._pool
        schedule.current_actor_resolver = AsyncMock()
        schedule.configured_import_actor = AsyncMock()
        schedule.require_backend_flow_import_authorization = AsyncMock()
        return Schedule, schedule


    async def test_missing_or_revoked_config_does_not_capture(self):
        repo = SimpleNamespace(_pool=object())
        _, schedule = self.trusted_schedule(repo)
        worker = self.normal.ConfiguredPaymentSourceWorker(
            repo, app=object(), transport=object(), schedule=schedule)
        with (patch.dict(os.environ, {self.runtime.FEATURE: "1",
                                     "BUSINESS_API_LARK_API_SYNC_ENABLED": "1"}),
              patch.object(self.normal, "build_payment_source_worker") as build):
            schedule.configured_import_actor.return_value = None
            self.assertEqual(await worker.run_once(), {"status": "not_configured"})
            schedule.configured_import_actor.side_effect = ValueError("permission_revoked")
            with self.assertRaisesRegex(ValueError, "permission_revoked"):
                await worker.run_once()
        build.assert_not_called()

    async def test_disabled_configured_worker_does_not_read_identity(self):
        repo = SimpleNamespace(_pool=object())
        _, schedule = self.trusted_schedule(repo)
        worker = self.normal.ConfiguredPaymentSourceWorker(
            repo, app=object(), transport=object(), schedule=schedule)
        with patch.dict(os.environ, {self.runtime.FEATURE: "0"}):
            self.assertEqual(await worker.run_once(), {"status": "disabled"})
        schedule.configured_import_actor.assert_not_awaited()





    async def test_runtime_rejects_wrong_repository_pool_and_method(self):
        from fastapi import FastAPI

        switches = {name: "0" for name in self.runtime.SOURCE_ENABLED.values()}
        switches.update({self.runtime.SOURCE_ENABLED["payment"]: "1",
                         self.runtime.FEATURE: "1", "BUSINESS_API_LARK_API_SYNC_ENABLED": "1",
                         "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED": "1"})
        for fault in ("repository", "schedule_pool", "app_pool", "method", "resolver"):
            with self.subTest(fault=fault):
                app = FastAPI()
                repo = app.state.repository = SimpleNamespace(_pool=object())
                schedule_type, schedule = self.trusted_schedule(repo)
                app.state.async_postgres_pool = schedule.pool
                app.state.scheduled_original_import_authorizer = schedule.require_backend_import_authorization
                if fault == "repository":
                    schedule.repository = object()
                elif fault == "schedule_pool":
                    schedule.pool = object()
                elif fault == "app_pool":
                    app.state.async_postgres_pool = object()
                elif fault == "method":
                    app.state.scheduled_original_import_authorizer = lambda: None
                else:
                    schedule.current_actor_resolver = None
                with (patch.dict(os.environ, switches),
                      patch.object(self.runtime, "PostgresBusinessRepository", object),
                      patch.object(self.runtime, "ApiSourceNightlySchedule", schedule_type),
                      patch.object(self.runtime, "ConfiguredPaymentSourceWorker") as build):
                    with self.assertRaisesRegex(RuntimeError, "backend_identity_unwired"):
                        self.runtime.install_remaining_source_nightly_runtime(
                            app, lambda: None, payment_transport=object())
                build.assert_not_called()

    async def test_only_payment_configuration_records_import_actor(self):
        from fastapi import FastAPI

        app = FastAPI()
        repo = app.state.repository = SimpleNamespace(_pool=object())
        schedule_type, schedule = self.trusted_schedule(repo)
        schedule.configure = AsyncMock()
        schedule.status = AsyncMock(return_value={})
        app.state.async_postgres_pool = schedule.pool
        app.state.scheduled_original_import_authorizer = schedule.require_backend_import_authorization
        worker = SimpleNamespace(schedule=schedule)
        switches = {name: "0" for name in self.runtime.SOURCE_ENABLED.values()}
        switches.update({self.runtime.SOURCE_ENABLED[source]: "1"
                         for source in ("payment", "sfh_budget")})
        switches.update({self.runtime.FEATURE: "1", "BUSINESS_API_LARK_API_SYNC_ENABLED": "1",
                         "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED": "1"})
        publication = SimpleNamespace(financial_status=AsyncMock(return_value={}))
        routers = []
        with (patch.dict(os.environ, switches),
              patch.object(app, "include_router", side_effect=routers.append),
              patch.object(self.runtime, "PostgresBusinessRepository", object),
              patch.object(self.runtime, "ApiSourceNightlySchedule", schedule_type),
              patch.object(self.runtime, "ConfiguredPaymentSourceWorker", return_value=worker),
              patch.object(self.runtime, "build_business_source_worker", return_value=worker),
              patch.object(self.runtime, "ApiBusinessSourceCapturePublication", return_value=publication)):
            self.runtime.install_remaining_source_nightly_runtime(
                app, lambda: None, payment_transport=object(),
                verified_packet_fetchers={"sfh_budget": lambda: None})
            user = SimpleNamespace(org_id="local", role="admin")
            body = self.runtime.SourceScheduleConfig(
                enabled=False, time_zone="Asia/Shanghai", local_time="02:00:00")
            for source in ("payment", "sfh_budget"):
                route = next(route for router in routers for route in router.routes
                             if getattr(route, "path", None) == f"/api-sources/{source}/nightly"
                             and "PUT" in route.methods)
                await route.endpoint(body, SimpleNamespace(app=app), user)
        payment, other = schedule.configure.await_args_list
        self.assertIs(payment.kwargs["bind_import_actor"], True)
        self.assertNotIn("bind_import_actor", other.kwargs)
        self.assertEqual(payment.args, ("payment",))
        self.assertEqual(other.args, ("sfh_budget",))

    def artifact_reader(self, source_ids, *, schema_changed=False):
        from urllib.parse import urlsplit

        from costflow.integrations.lark_api_registry import SourceRegistration

        sources = [SourceRegistration(source, source, "base", "syntheticapp", table_id="table" + source)
                   for source in source_ids]
        schema = [{"field_id": "field-request", "field_name": "Request No.", "type": 1}]
        calls = []

        async def request(method, path, *, params, body):
            calls.append((method, path, params, body))
            source = next(source for source in sources
                          if urlsplit(source.bitable_target().search_url).path == path)
            first = {"record_id": "recfirst", "fields": {"Request No.": "SAME", "Bank": "must-not-retain"}}
            second = {"record_id": "recsecond", "fields": {"Request No.": "SAME", "Bank": "must-not-retain"}}
            if "page_token" not in params:
                return {"code": 0, "data": {"items": [first], "has_more": True,
                                             "page_token": "next-" + source.source_id, "total": 2}}
            self.assertEqual(params["page_token"], "next-" + source.source_id)
            return {"code": 0, "data": {"items": [first, second], "has_more": False, "total": 2}}

        reader = self.normal.LarkLiveCapture(SimpleNamespace(request=AsyncMock(side_effect=request)))
        reader.resolve = AsyncMock(side_effect=lambda source: source)
        reader.fields = AsyncMock(side_effect=([(schema, "a" * 64), (schema, "b" * 64)]
                                               if schema_changed else None), return_value=(schema, "a" * 64))
        return sources, reader, calls

    async def test_complete_artifact_keeps_pages_overlap_and_distinct_provider_versions(self):
        sources, reader, calls = self.artifact_reader(("payment",))
        with (patch.object(self.normal, "registered_sources", return_value=sources),
              patch.object(self.normal, "bind_candidate_fields", return_value={"Request No.": ("Request No.", 1)})):
            tables = await self.normal.collect_flow_tables(reader, ("payment",))
        table, = tables
        self.assertEqual((table["unique_count"], table["duplicate_count"]), (2, 1))
        self.assertEqual(sum(len(page["envelope"]["data"]["items"]) for page in table["pages"]), 3)
        self.assertEqual(len(table["pages"]), 2)
        self.assertNotIn("Bank", table["pages"][0]["envelope"]["data"]["items"][0]["fields"])
        rows = self.normal.mapped_table_records(
            table, lambda key, record: {"source_key": key, "request_no": "SAME", "raw_json": {}},
            "payment_lark", "synthetic-mapper")
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["raw_json"]["__api_provider_identity"][-1] for row in rows],
                         ["recfirst", "recsecond"])
        self.assertEqual(reader.fields.await_count, 2)
        self.assertTrue(all(method == "POST" and body == {} and set(params) <= {"page_size", "page_token"}
                            for method, _, params, body in calls))

    async def test_artifact_schema_drift_fails_in_original_full_capture(self):
        sources, reader, _ = self.artifact_reader(("payment",), schema_changed=True)
        with (patch.object(self.normal, "registered_sources", return_value=sources),
              patch.object(self.normal, "bind_candidate_fields", return_value={"Request No.": ("Request No.", 1)})):
            with self.assertRaisesRegex(Exception, "schema_changed"):
                await self.normal.collect_flow_tables(reader, ("payment",))

    async def test_artifact_capture_requires_every_registered_speed_table(self):
        sources, reader, _ = self.artifact_reader(("speed_1", "speed_2"))
        with (patch.object(self.normal, "registered_sources", return_value=sources),
              patch.object(self.normal, "bind_candidate_fields", return_value={"Request No.": ("Request No.", 1)})):
            with self.assertRaisesRegex(Exception, "unregistered"):
                await self.normal.collect_flow_tables(reader, ("speed_1", "speed_2", "speed_3"))

    async def test_artifact_capture_respects_existing_import_byte_limit(self):
        sources, reader, _ = self.artifact_reader(("payment",))
        with (patch.object(self.normal, "registered_sources", return_value=sources),
              patch.object(self.normal, "bind_candidate_fields", return_value={"Request No.": ("Request No.", 1)}),
              patch("business_api.secure_file_imports.MAX_IMPORT_FILE_BYTES", 64)):
            with self.assertRaisesRegex(Exception, "file_too_large"):
                await self.normal.collect_flow_tables(reader, ("payment",))

    async def test_artifact_default_transport_opens_lazily_and_closes_on_failure(self):
        events = []

        class Transport:
            async def __aenter__(self):
                events.append("open")
                return self

            async def __aexit__(self, *args):
                events.append(("close", args[0]))

        for error in (None, RuntimeError("synthetic_capture_failure")):
            with self.subTest(error=error):
                events.clear()
                with (patch.object(self.normal, "LarkReadTransport", return_value=Transport()) as factory,
                      patch.object(self.normal, "collect_flow_tables", new=AsyncMock(
                          return_value=[{"source_id": "payment"}], side_effect=error)),
                      patch.object(self.normal, "mapped_flow_artifact_rows", return_value=[])):
                    factory.assert_not_called()
                    if error is None:
                        result = await self.normal.capture_payment_artifact(SimpleNamespace(source_id="payment"))
                        self.assertEqual(result["source_id"], "payment")
                    else:
                        with self.assertRaisesRegex(RuntimeError, "synthetic_capture_failure"):
                            await self.normal.capture_payment_artifact(SimpleNamespace(source_id="payment"))
                    factory.assert_called_once_with()
                self.assertEqual(events, ["open", ("close", type(error) if error else None)])

    async def test_speed_complete_artifact_preserves_all_three_tables_and_provider_versions(self):
        full_name = "business_api.api_speed_source_nightly_binding"
        previous = sys.modules.get(full_name)
        path = (Path(__file__).resolve().parents[2] / "speed-missing-amount-candidate"
                / "business_api/api_speed_source_nightly_binding.py")
        spec = importlib.util.spec_from_file_location(full_name, _source_module_path(full_name, path))
        speed = importlib.util.module_from_spec(spec)
        sys.modules[full_name] = speed
        try:
            spec.loader.exec_module(speed)
            sources, reader, _ = self.artifact_reader(("speed_1", "speed_2", "speed_3"))
            with (patch.object(self.normal, "registered_sources", return_value=sources),
                  patch.object(self.normal, "bind_candidate_fields", return_value={"Request No.": ("Request No.", 1)}),
                  patch("costflow.integrations.lark_live_capture.LarkLiveCapture", return_value=reader)):
                core = await speed.capture_speed_artifact(SimpleNamespace(source_id="speed_lark"), transport=object())
            self.assertEqual([table["source_id"] for table in core["tables"]], ["speed_1", "speed_2", "speed_3"])
            self.assertEqual(len(core["mapped_rows"]), 6)
            self.assertEqual(sum(table["unique_count"] for table in core["tables"]), 6)
            self.assertEqual(sum(table["duplicate_count"] for table in core["tables"]), 3)
            self.assertEqual(len({tuple(row["raw_json"]["__api_provider_identity"]) for row in core["mapped_rows"]}), 6)
            self.assertEqual(reader.fields.await_count, 6)
        finally:
            if previous is None:
                sys.modules.pop(full_name, None)
            else:
                sys.modules[full_name] = previous


    async def test_durable_worker_uses_original_adapter_and_no_staging_tables(self):
        from business_api import api_source_nightly_worker

        adapter = SimpleNamespace(collect=AsyncMock(), publish=AsyncMock(), reconcile_pending=AsyncMock())
        repo, app, user, schedule = object(), object(), object(), object()
        with patch.object(api_source_nightly_worker, "build_scheduled_original_flow_import_factory",
                          create=True, return_value=adapter) as factory:
            worker = self.normal.build_payment_source_worker(
                repo, app=app, user=user, schedule=schedule)
        self.assertIs(worker.collector, adapter.collect)
        self.assertIs(worker.publisher, adapter.publish)
        self.assertIs(worker.original_import_adapter, adapter)
        self.assertEqual(factory.call_args.kwargs["source_id"], "payment")
        self.assertIs(factory.call_args.kwargs["app"], app)
        self.assertTrue(callable(factory.call_args.kwargs["capture_file"]))
        self.assertFalse(hasattr(self.normal, "ApiSourceStaging"))
        self.assertFalse(hasattr(self.normal, "PaymentSourceWorkerAdapter"))

    async def test_durable_configured_worker_resolves_each_round_and_recovers(self):
        repo = SimpleNamespace(_pool=object())
        _, schedule = self.trusted_schedule(repo)
        users = [SimpleNamespace(user_id="first"), SimpleNamespace(user_id="second")]
        schedule.configured_import_actor.side_effect = users
        worker = self.normal.ConfiguredPaymentSourceWorker(repo, app=object(), schedule=schedule)
        rounds = [SimpleNamespace(original_import_adapter=SimpleNamespace(reconcile_pending=AsyncMock()),
                                  run_once=AsyncMock(return_value={"status": "not_due"})) for _ in users]
        with (patch.dict(os.environ, {self.runtime.FEATURE: "1", "BUSINESS_API_LARK_API_SYNC_ENABLED": "1"}),
              patch.object(self.normal, "build_payment_source_worker", side_effect=rounds) as build):
            await worker.run_once()
            await worker.run_once()
        self.assertEqual([call.kwargs["user"] for call in build.call_args_list], users)
        for original in rounds:
            original.original_import_adapter.reconcile_pending.assert_awaited_once()
            original.run_once.assert_awaited_once()

    def durable_fake(self):
        from costflow.integrations.lark_api_registry import SourceRegistration

        source = SourceRegistration("payment", "payment", "base", "syntheticapp", table_id="synthetictable")
        row = {"record_key": "payment_lark:request:one", "source_key": "payment_lark",
               "request_no": "one", "amount": "10", "raw_json": {}}
        core = {"source_id": "payment", "source_key": "payment_lark", "mapper_version": "synthetic",
                "tables": [{"source_id": "payment", "registration_hash": source.registration_hash}],
                "mapped_rows": [row]}
        lease = {"run_id": "00000000-0000-0000-0000-000000000010", "generation": 1,
                 "export_scope_id": "payment-synthetic", "base_revision": 3,
                 "commit_idempotency_key": "lark-refresh:00000000-0000-0000-0000-000000000010"}
        refresh = SimpleNamespace(begin=AsyncMock(return_value=lease), operate=AsyncMock())
        repo = SimpleNamespace(source_refresh=refresh,
                               compare_source_inventory=AsyncMock(return_value=SimpleNamespace(
                                   upload_record_keys=[row["record_key"]], removed_record_keys=[], inventory_hash="a" * 64)),
                               preview_source_delta=AsyncMock(return_value=SimpleNamespace(
                                   source_conflicts=[], preview_hash="b" * 64)))
        claim = SimpleNamespace(source_id="payment", run_id="00000000-0000-0000-0000-000000000020",
                                claim_id="00000000-0000-0000-0000-000000000030")
        return repo, refresh, lease, core, claim, source

    async def test_durable_file_preserves_core_and_uses_original_inventory_preview_keys(self):
        import hashlib
        import json

        repo, refresh, lease, core, claim, source = self.durable_fake()
        user = object()

        async def capture(*args, **kwargs):
            refresh.begin.assert_awaited_once()
            await kwargs["on_page"]()
            return core

        with (patch.object(self.normal, "capture_payment_artifact", side_effect=capture),
              patch.object(self.normal, "registered_sources", return_value=[source])):
            result = await self.normal.capture_flow_file(repo, "payment", claim=claim, user=user)
        payload = json.loads(result["payload"])
        self.assertEqual(set(payload), {"source_id", "core", "delta"})
        self.assertEqual(payload["core"], core)
        binding = result["source_binding"]
        self.assertEqual(set(binding), {"source_id", "registration_hash", "file_hash", "capture_session_id", "capture"})
        self.assertEqual(binding["file_hash"], hashlib.sha256(result["payload"]).hexdigest())
        self.assertEqual(binding["capture"]["artifact_sha256"], hashlib.sha256(self.normal._canonical(core)).hexdigest())
        self.assertEqual(binding["capture"]["artifact_bytes"], len(self.normal._canonical(core)))
        owner = "api-source:" + claim.run_id
        refresh.begin.assert_awaited_once_with(user=user, session_id=owner, source_key="payment_lark", begin_key=claim.run_id)
        self.assertEqual(payload["delta"]["idempotency_key"], lease["commit_idempotency_key"])
        self.assertEqual(payload["delta"]["actor_session_id"], owner)
        self.assertEqual(payload["delta"]["inventory_hash"], "a" * 64)
        self.assertEqual(payload["delta"]["preview_hash"], "b" * 64)
        self.assertFalse(payload["delta"]["preview_only"])
        self.assertEqual(payload["delta"]["removed_record_keys"], [])
        self.assertEqual(payload["delta"]["capture"], payload["delta"]["inventory"]["capture"])
        self.assertIs(repo.preview_source_delta.await_args.kwargs["api_complete_source"], True)
        self.assertEqual(refresh.operate.await_count, 2)

    async def test_durable_preview_conflict_keeps_primary_failure_when_cleanup_fails(self):
        repo, refresh, _, core, claim, _ = self.durable_fake()
        repo.preview_source_delta.return_value.source_conflicts = [{"reason": "synthetic conflict"}]

        async def operate(**kwargs):
            if kwargs["action"] == "failed":
                raise RuntimeError("synthetic cleanup failure")

        refresh.operate.side_effect = operate
        with patch.object(self.normal, "capture_payment_artifact", new=AsyncMock(return_value=core)):
            with self.assertRaisesRegex(Exception, "api_capture_business_conflict"):
                await self.normal.capture_flow_file(repo, "payment", claim=claim, user=object())
        self.assertEqual(refresh.operate.await_args.kwargs["action"], "failed")

    async def test_speed_version_group_keeps_history_and_rejects_conflicting_tie(self):
        def version(identity, amount, submitted):
            return {"record_key": "speed_lark:request:same", "source_key": "speed_lark", "request_no": "SAME",
                    "amount": amount, "raw_json": {
                        "__api_provider_identity": ["tenant", "international", "app", "table", identity],
                        "__api_origin": ["speed_1", 1],
                        "__lark_source_times": {"submitted_at": submitted, "completed_at": ""}}}

        first = version("recfirst", "10", "2026-01-01T00:00:00+00:00")
        second = version("recsecond", "20", "2026-01-02T00:00:00+00:00")
        selected, = self.normal.coalesced_flow_rows("speed_lark", [first, second])
        self.assertEqual(selected["amount"], "20")
        self.assertEqual(len(selected["raw_json"]["__lark_source_versions"]), 2)
        second["raw_json"]["__lark_source_times"]["submitted_at"] = first["raw_json"]["__lark_source_times"]["submitted_at"]
        with self.assertRaisesRegex(Exception, "ambiguous_source_version"):
            self.normal.coalesced_flow_rows("speed_lark", [first, second])
        with self.assertRaisesRegex(Exception, "duplicate_business_identity"):
            self.normal.coalesced_flow_rows("payment", [{"record_key": "same"}, {"record_key": "same"}])


class SharedFlowAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the shared candidate's real identity and claim checks, with no I/O."""

    @classmethod
    def setUpClass(cls):
        cls.module_name = "business_api.api_source_nightly_schedule"
        cls.previous = sys.modules.get(cls.module_name)
        path = (Path(__file__).resolve().parents[2] / "private-source-test-api-candidate"
                / "api_source_nightly_schedule_unlimited_same_run_recovery_candidate.py")
        spec = importlib.util.spec_from_file_location(cls.module_name, _source_module_path(cls.module_name, path))
        cls.shared = importlib.util.module_from_spec(spec)
        sys.modules[cls.module_name] = cls.shared
        spec.loader.exec_module(cls.shared)

    @classmethod
    def tearDownClass(cls):
        if cls.previous is None:
            sys.modules.pop(cls.module_name, None)
        else:
            sys.modules[cls.module_name] = cls.previous

    def setUp(self):
        from business_api.models import UserContext

        self.user = UserContext(user_id="00000000-0000-0000-0000-000000000001",
                                role="admin", org_id="local")
        self.registrations = [SimpleNamespace(source_id=source, sheet_id="synthetic-" + source,
                                             registration_hash="hash-" + source)
                              for source in ("payment", "speed_1", "speed_2", "speed_3",
                                             "project_master", "vendor_master")]
        self.registry = patch.object(self.shared, "registered_sources", return_value=self.registrations)
        self.registry.start()
        self.addCleanup(self.registry.stop)
        self.pool = object()  # No connection method: an accidental new transaction must fail.
        self.repo = SimpleNamespace(_pool=self.pool, permission_rules=AsyncMock(return_value=[]))
        self.resolver = AsyncMock(return_value=self.user)
        self.schedule = self.shared.ApiSourceNightlySchedule(
            self.pool, repository=self.repo, current_actor_resolver=self.resolver)

    def state(self, source="payment"):
        from datetime import date

        payload = self.shared._backend_configuration(source, self.user, 7, True, True)
        config = {"enabled": True, "publish_enabled": True, "config_revision": 7}
        claim = self.shared.SourceClaim(
            source, date(2026, 1, 1), 7, 1, "00000000-0000-0000-0000-000000000002",
            "00000000-0000-0000-0000-000000000003")
        now = datetime(2026, 1, 1)
        slot = {"generation": 1, "claim_id": claim.claim_id, "state": "running",
                "lease_until": datetime(2026, 1, 2)}
        audit = {"user_id": self.user.user_id, "actor_session_id": "synthetic-session",
                 "payload": payload}
        cursor = SimpleNamespace()
        cursor.last_sql = ""

        async def execute(sql, args=None):
            cursor.last_sql = sql
            cursor.last_args = args

        async def fetchone():
            if "schedule_configs" in cursor.last_sql:
                return config
            if "schedule_slots" in cursor.last_sql:
                if cursor.last_args != (self.user.org_id, source, claim.run_id, 7, claim.slot_date):
                    return None
                return slot
            if "clock_timestamp" in cursor.last_sql:
                return {"db_now": now}
            raise AssertionError("unexpected synthetic SQL: " + cursor.last_sql)

        cursor.execute = AsyncMock(side_effect=execute)
        cursor.fetchone = AsyncMock(side_effect=fetchone)
        cursor.fetchall = AsyncMock(return_value=[audit])
        return cursor, payload, config, slot, claim

    async def test_payment_and_complete_speed_registration_groups(self):
        for source, expected in (("payment", ["payment"]),
                                 ("speed_lark", ["speed_1", "speed_2", "speed_3"])):
            with self.subTest(source=source):
                cursor, payload, *_ = self.state(source)
                self.assertEqual([item["source_id"] for item in payload["registrations"]], expected)
                self.assertIs(await self.schedule.configured_import_actor(source, cursor=cursor), self.user)
        with patch.object(self.shared, "registered_sources", return_value=self.registrations[:-3]):
            with self.assertRaises(ValueError):
                self.shared._backend_configuration("speed_lark", self.user, 7, True, True)
        with self.assertRaises(ValueError):
            await self.schedule.configured_import_actor("speed_1", cursor=object())

    async def test_actual_resolver_and_permission_revocation_refuse(self):
        for current in (None, self.user.model_copy(update={"force_password_change": True}),
                        self.user.model_copy(update={"role": "guest"})):
            with self.subTest(current=current):
                cursor, *_ = self.state()
                self.resolver.return_value = current
                with self.assertRaises(ValueError):
                    await self.schedule.configured_import_actor("payment", cursor=cursor)
        self.resolver.return_value = self.user
        self.repo.permission_rules.return_value = [SimpleNamespace(scope_type="global", effect="deny")]
        cursor, *_ = self.state()
        with self.assertRaisesRegex(ValueError, "authorization_denied"):
            await self.schedule.configured_import_actor("payment", cursor=cursor)
        self.resolver.assert_awaited_with(self.user.user_id)
        self.assertEqual(self.repo.permission_rules.await_args.kwargs["action"],
                         self.shared.ACTION_IMPORT_SOURCE_DATA)

    async def test_registration_and_configured_actor_payload_tampering_refuse(self):
        for fault in ("registration", "revision", "actor"):
            with self.subTest(fault=fault):
                cursor, payload, *_ = self.state("speed_lark")
                if fault == "registration":
                    payload["registrations"][0]["registration_hash"] = "changed"
                elif fault == "revision":
                    payload["config_revision"] = 8
                else:
                    payload["configured_actor"]["user_id"] = "00000000-0000-0000-0000-000000000009"
                with self.assertRaises(ValueError):
                    await self.schedule.configured_import_actor("speed_lark", cursor=cursor)

    async def test_real_claim_lock_reuses_exact_caller_cursor(self):
        cursor, _, _, slot, claim = self.state()
        with patch.dict(os.environ, {"BUSINESS_API_LARK_API_SYNC_ENABLED": "1",
                                     "BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED": "1",
                                     "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED": "1"}):
            result = await self.schedule.require_backend_flow_import_authorization(
                "payment", user=self.user, claim=claim, cursor=cursor)
        self.assertIs(result, slot)
        calls = cursor.execute.await_args_list
        slot_calls = [call for call in calls if "schedule_slots" in call.args[0]]
        self.assertEqual(len(slot_calls), 1)
        self.assertIn("for update", slot_calls[0].args[0])
        self.assertEqual(slot_calls[0].args[1],
                         (self.user.org_id, "payment", claim.run_id, 7, claim.slot_date))
        self.assertEqual(sum("schedule_configs" in call.args[0] for call in calls), 2)

    async def test_wrong_claim_identity_revision_and_generation_refuse(self):
        from dataclasses import replace

        switches = {"BUSINESS_API_LARK_API_SYNC_ENABLED": "1",
                    "BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED": "1",
                    "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED": "1"}
        for change in ({"source_id": "speed_lark"}, {"run_id": "not-a-run"},
                       {"claim_id": "not-a-claim"}, {"generation": 0}, {"generation": True},
                       {"generation": 2}, {"claim_id": "00000000-0000-0000-0000-000000000004"},
                       {"run_id": "00000000-0000-0000-0000-000000000005"},
                       {"config_revision": 8}):
            with self.subTest(change=change), patch.dict(os.environ, switches):
                cursor, _, _, _, claim = self.state()
                with self.assertRaises(ValueError):
                    await self.schedule.require_backend_flow_import_authorization(
                        "payment", user=self.user, claim=replace(claim, **change), cursor=cursor)

    async def test_master_payload_and_maintenance_boundaries_remain_narrow(self):
        payload = self.shared._backend_configuration("project_master", self.user, 7, True, True)
        self.assertEqual(payload, {
            "protocol": "source-config-import-v1", "org_id": "local", "source_id": "project_master",
            "config_revision": 7, "enabled": True, "publish_enabled": True,
            "registered_sheet_id": "synthetic-project_master", "registration_hash": "hash-project_master",
            "backend_actor": "api-source-nightly:project-master",
            "configured_actor": {"user_id": self.user.user_id, "role": "admin", "org_id": "local",
                                 "project_ids": []}})
        self.assertEqual(set(self.shared._MASTER_IMPORT_ACTIONS), {"project_master", "vendor_master"})
        self.assertEqual(set(self.shared._FLOW_IMPORT_ACTIONS), {"payment", "speed_lark"})
        # The specifically approved two-source dispatch retains the original flow guard.
        for source in ("payment", "speed_lark"):
            cursor = object()
            with self.subTest(source=source), patch.object(
                    self.schedule, "require_backend_flow_import_authorization", new=AsyncMock(return_value="checked")) as guard:
                self.assertEqual(await self.schedule.require_backend_import_authorization(
                    source, user=self.user, cursor=cursor), "checked")
                guard.assert_awaited_once_with(source, user=self.user, claim=None, request=None,
                                              cursor=cursor, job_types=())
        for source in ("speed_1", "sfh_budget", "ramp"):
            with self.assertRaises(ValueError):
                await self.schedule.require_backend_import_authorization(source, user=self.user, cursor=object())


class ActualFlowAppFactoryTests(unittest.IsolatedAsyncioTestCase):
    """Construct the real app and installers, never entering their lifespan."""

    @classmethod
    def setUpClass(cls):
        from business_api.config import Settings

        root = Path(__file__).resolve().parents[2]
        candidate = root / "private-source-test-api-candidate"
        payment = root / "payment_binding_candidate" / "business_api"
        speed = root / "speed-missing-amount-candidate" / "business_api"
        cls.previous = {}
        cls.settings = Settings(supabase_url="https://synthetic.invalid")
        cls.switches = {"BUSINESS_API_PROJECT_DIRECTORY_RUNTIME_ENABLED": "0",
                        "BUSINESS_API_VENDOR_DIRECTORY_RUNTIME_ENABLED": "0",
                        "BUSINESS_API_PAYMENT_SOURCE_RUNTIME_ENABLED": "0",
                        "BUSINESS_API_SPEED_SOURCE_RUNTIME_ENABLED": "0",
                        "BUSINESS_API_LARK_SOURCE_NIGHTLY_ENABLED": "1",
                        "BUSINESS_API_LARK_API_SYNC_ENABLED": "1",
                        "BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED": "1"}
        for source in ("sfh_budget", "budget_directory", "sfh_contracts", "adu_contracts"):
            cls.switches[f"BUSINESS_API_{source.upper()}_SOURCE_RUNTIME_ENABLED"] = "0"
        overlays = [
            ("import_lifecycle", candidate / "production_import_lifecycle_unlimited_same_run_recovery_candidate.py"),
            ("file_imports", candidate / "production_file_imports_project_channel_candidate.py"),
            ("api_source_nightly_schedule", candidate / "api_source_nightly_schedule_unlimited_same_run_recovery_candidate.py"),
            ("api_source_nightly_worker", candidate / "api_source_nightly_worker_unlimited_same_run_recovery_candidate.py"),
            ("secure_file_imports", candidate / "production_secure_file_imports_backend_same_run_recovery_candidate.py"),
            ("api_payment_source_nightly_binding", payment / "api_payment_source_nightly_binding.py"),
            ("api_remaining_source_nightly_runtime", payment / "api_remaining_source_nightly_runtime.py"),
            ("api_speed_source_nightly_binding", speed / "api_speed_source_nightly_binding.py"),
            ("api_speed_source_nightly_runtime", speed / "api_speed_source_nightly_runtime.py"),
            ("app", candidate / "production_project_json_app_candidate.py"),
        ]
        cls.addClassCleanup(cls.restore_modules)
        with (patch.dict(os.environ, cls.switches),
              patch.object(Settings, "from_env", return_value=cls.settings)):
            for name, path in overlays:
                name = "business_api." + name
                cls.previous[name] = sys.modules.get(name)
                spec = importlib.util.spec_from_file_location(name, _source_module_path(name, path))
                loaded = importlib.util.module_from_spec(spec)
                sys.modules[name] = loaded
                spec.loader.exec_module(loaded)
                if name == "business_api.app":
                    cls.application = loaded

    @classmethod
    def restore_modules(cls):
        for name, previous in reversed(list(cls.previous.items())):
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous

    def factory(self, source, *, identity_ready=True):
        from business_api.postgres_repository import PostgresBusinessRepository

        pool = object()  # Deliberately cannot connect/open/execute.
        repo = PostgresBusinessRepository("postgresql://synthetic.invalid/local", connection_pool=pool)
        backend = SimpleNamespace(current_identity_reader_ready=identity_ready,
                                  current_user_by_id=AsyncMock(return_value=None))
        switches = {**self.switches, f"BUSINESS_API_{source.upper()}_SOURCE_RUNTIME_ENABLED": "1"}
        with patch.dict(os.environ, switches):
            app = self.application.create_app(
                settings=self.settings, repository=repo, auth_backend=backend)
        backend.current_user_by_id.assert_not_awaited()
        return app, repo, pool

    async def test_actual_payment_only_factory_has_trusted_worker_without_startup(self):
        app, repo, pool = self.factory("payment")
        self.assertEqual(set(app.state.remaining_source_nightly_workers), {"payment"})
        self.assertEqual(app.state.remaining_source_nightly_tasks, {})
        worker = app.state.remaining_source_nightly_workers["payment"]
        self.assertIs(worker.repo, repo)
        self.assertIs(worker.schedule.pool, pool)
        self.assertIs(worker.schedule.repository, repo)
        self.assertIsNone(worker.user)
        self.assertIsNone(worker.transport)
        self.assertTrue(callable(worker.schedule.current_actor_resolver))

    async def test_actual_speed_only_factory_has_trusted_worker_without_startup(self):
        app, repo, pool = self.factory("speed")
        worker = app.state.speed_source_nightly_worker
        self.assertIsNotNone(worker)
        self.assertIsNone(app.state.speed_source_nightly_task)
        self.assertIs(worker.repo, repo)
        self.assertIs(worker.schedule.repository, repo)
        self.assertIs(worker.schedule.pool, pool)
        self.assertIsNone(worker.user)
        self.assertTrue(callable(worker.schedule.current_actor_resolver))

    async def test_actual_flow_factories_refuse_unready_current_identity(self):
        for source in ("payment", "speed"):
            with self.subTest(source=source):
                with self.assertRaisesRegex(RuntimeError, "backend_current_identity_unwired"):
                    self.factory(source, identity_ready=False)


if __name__ == "__main__":
    unittest.main()


class DurableFlowPacketIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """Actual capture, mapper, packet parser and old native adapter, synthetic I/O only."""

    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[2]
        candidate = root / "private-source-test-api-candidate"
        cls.previous = {}
        for short, path in [
            ("import_lifecycle", candidate / "production_import_lifecycle_unlimited_same_run_recovery_candidate.py"),
            ("file_imports", candidate / "production_file_imports_project_channel_candidate.py"),
            ("secure_file_imports", candidate / "production_secure_file_imports_backend_same_run_recovery_candidate.py"),
            ("api_source_nightly_schedule", candidate / "api_source_nightly_schedule_unlimited_same_run_recovery_candidate.py"),
            ("api_source_nightly_worker", candidate / "api_source_nightly_worker_unlimited_same_run_recovery_candidate.py"),
            ("api_payment_source_nightly_binding", root / "payment_binding_candidate/business_api/api_payment_source_nightly_binding.py"),
            ("api_speed_source_nightly_binding", root / "speed-missing-amount-candidate/business_api/api_speed_source_nightly_binding.py"),
        ]:
            name = "business_api." + short
            cls.previous[name] = sys.modules.get(name)
            spec = importlib.util.spec_from_file_location(name, _source_module_path(name, path))
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            setattr(cls, short, module)
        cls.addClassCleanup(cls.restore)

    @classmethod
    def restore(cls):
        for name, previous in reversed(list(cls.previous.items())):
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous

    async def packet(self, logical):
        import json

        from costflow.integrations import lark_candidate_projection as projection
        from costflow.integrations.lark_api_registry import registered_sources
        payment = self.api_payment_source_nightly_binding
        profiles = json.loads(projection._PROFILES.read_text(encoding="utf-8"))["sources"]
        targets = {item.source_id: item for item in registered_sources()}
        ids = ["payment"] if logical == "payment" else ["speed_1", "speed_2", "speed_3"]
        schemas = {key: [{"field_id": item["field_id"], "field_name": item["canonical_name"],
                          "type": item["type"]} for item in profiles[key]] for key in ids}
        records = {}
        for source in ids:
            fields = {"Request No.": "synthetic-" + source, "Status": "Approved", "Currency": "USD",
                      "Amount": 10, "Amount(Please enter)": 10, "Project": "123 Synthetic Drive",
                      "Project (Street #+Street Name Only)": "123 Synthetic Drive"}
            if source == "payment":
                fields.update({"Level": "Project Expense (Hard Cost)", "Confirm Total Amount": 10,
                    "Payment Details (Project Expense - Hard Cost)-Project": "123 Synthetic Drive",
                    "Payment Details (Project Expense - Hard Cost)-Amount": "10"})
            records[source] = {"record_id": "recSynthetic" + source.replace("_", ""), "fields": fields}

        async def request(method, path, *, params, body):
            self.assertEqual((method, body), ("POST", {}))
            source = next(key for key in ids if targets[key].table_id in path)
            return {"code": 0, "data": {"has_more": False, "total": 1, "items": [records[source]]}}

        lease = {"run_id": "00000000-0000-0000-0000-000000000051", "generation": 1,
                 "base_revision": 7, "export_scope_id": "synthetic-complete-scope",
                 "commit_idempotency_key": "synthetic-original-lease-commit"}
        refresh = SimpleNamespace(begin=AsyncMock(return_value=lease), operate=AsyncMock(return_value=lease))

        async def compare(inventory, *, user, actor_session_id):
            return SimpleNamespace(upload_record_keys=[item.record_key for item in inventory.items],
                                   removed_record_keys=[], inventory_hash="a" * 64)

        repo = SimpleNamespace(source_refresh=refresh, compare_source_inventory=AsyncMock(side_effect=compare),
            preview_source_delta=AsyncMock(return_value=SimpleNamespace(preview_hash="b" * 64, source_conflicts=[])))
        user = UserContext(user_id="synthetic-admin", role="admin", org_id="local")
        claim = SimpleNamespace(source_id=logical, run_id="00000000-0000-0000-0000-000000000052",
                                claim_id="00000000-0000-0000-0000-000000000053")

        async def fields(reader, source):
            return schemas[source.source_id], "c" * 64

        with patch.object(payment.LarkLiveCapture, "fields", new=fields):
            captured = await payment.capture_flow_file(repo, logical, claim=claim, user=user,
                transport=SimpleNamespace(request=AsyncMock(side_effect=request)))
        return captured, claim, user

    async def test_actual_complete_payment_and_speed_packet_roundtrip(self):
        import json

        from business_api.models import SourceDeltaCommitRequest
        for source in ("payment", "speed_lark"):
            with self.subTest(source=source):
                captured, _, _ = await self.packet(source)
                parsed = self.file_imports.parse_flow_source_json(captured["payload"],
                                                                source_binding=captured["source_binding"])
                self.assertEqual(parsed.import_type, "source_payment_lark" if source == "payment" else "source_speed_lark")
                original = SourceDeltaCommitRequest.model_validate(json.loads(captured["payload"])["delta"])
                self.assertEqual(SourceDeltaCommitRequest(**parsed.source_delta, rows=parsed.rows), original)
                self.assertEqual(len(parsed.source_delta["inventory"]["items"]), 1 if source == "payment" else 3)
                self.assertIsNone(original.lark_import_intent)
                self.assertEqual(parsed.source_delta["capture"], captured["source_binding"]["capture"])

    async def test_actual_parser_rejects_incomplete_table_page_and_inventory_even_with_new_file_hash(self):
        import copy
        import hashlib
        import json
        captured, _, _ = await self.packet("speed_lark")
        packet = json.loads(captured["payload"])
        mutations = [lambda value: value["core"]["tables"].pop(),
                     lambda value: value["core"]["tables"][0]["pages"].clear(),
                     lambda value: value["core"].update(mapper_version="unregistered"),
                     lambda value: value["delta"]["inventory"]["items"].pop(),
                     lambda value: value["delta"]["rows"][0].update(amount="999")]
        for mutate in mutations:
            value = copy.deepcopy(packet)
            mutate(value)
            payload = self.api_payment_source_nightly_binding._canonical(value)
            binding = {**captured["source_binding"], "file_hash": hashlib.sha256(payload).hexdigest()}
            with self.assertRaises((ValueError, TypeError, KeyError)):
                self.file_imports.parse_flow_source_json(payload, source_binding=binding)

    async def test_actual_parser_preserves_original_upload_capacity_limit(self):
        captured, _, _ = await self.packet("payment")
        with patch.object(self.file_imports, "MAX_IMPORT_FILE_BYTES", len(captured["payload"]) - 1):
            with self.assertRaisesRegex(ValueError, "binding_invalid"):
                self.file_imports.parse_flow_source_json(captured["payload"], source_binding=captured["source_binding"])

    async def test_approved_cli_scope_is_only_four_sources_and_reuses_current_actor(self):
        from datetime import time
        from uuid import uuid4
        schedule = self.api_source_nightly_schedule.ApiSourceNightlySchedule(object())
        user = UserContext(user_id=str(uuid4()), role="admin", org_id="local")
        schedule.current_actor_resolver = AsyncMock(return_value=user)
        schedule.configure = AsyncMock()
        schedule.status = AsyncMock(return_value={"synthetic": True})
        operator = {"protocol": "server-local-source-configuration-v1", "transport": "ssh_sudo",
                    "host": "synthetic-host", "unix_user": "synthetic-operator", "unix_uid": 1000,
                    "executor_uid": 0}
        with patch.object(self.api_source_nightly_schedule.os, "geteuid", return_value=0, create=True):
            for source in ("project_master", "vendor_master", "payment", "speed_lark"):
                await schedule.configure_from_server_operator(source, configured_user_id=user.user_id,
                    operator=operator, enabled=True, time_zone="Asia/Shanghai", local_time=time(2), expected_config_revision=7)
                self.assertTrue(schedule.configure.await_args.kwargs["bind_import_actor"])
                self.assertEqual(schedule.configure.await_args.kwargs["_server_operator"], operator)
            for source in ("speed_1", "sfh_budget", "ramp"):
                with self.assertRaises(ValueError):
                    await schedule.configure_from_server_operator(source, configured_user_id=user.user_id,
                        operator=operator, enabled=True, time_zone="Asia/Shanghai", local_time=time(2), expected_config_revision=7)
        self.assertEqual(schedule.current_actor_resolver.await_count, 4)


    async def adapter_row(self, source="payment"):
        from dataclasses import asdict
        from datetime import date
        captured, original_claim, user = await self.packet(source)
        shared = self.api_source_nightly_schedule
        claim = shared.SourceClaim(source, date(2026, 11, 3), 7, 1,
                                   original_claim.claim_id, original_claim.run_id)
        key = shared.original_import_key(user.org_id, user.user_id, source,
                                        claim.slot_date.isoformat(), 7, claim.run_id)
        request = self.secure_file_imports.ImportRequest(
            import_type="source_payment_lark" if source == "payment" else "source_speed_lark",
            filename=captured["filename"], org_id="local", actor_session_id="", idempotency_key=key,
            base_revision=7, source_binding=captured["source_binding"],
            scheduled_authorization={"protocol": "source-config-import-v1", "source_id": source,
                "slot_date": claim.slot_date.isoformat(), "config_revision": 7, "generation": 1,
                "claim_id": claim.claim_id, "run_id": claim.run_id, "configured_by": user.user_id,
                "backend_actor": "api-source-nightly:" + source.replace("_", "-")},
            operation_id="synthetic-operation", diagnostics_id="synthetic-diagnostic")
        parsed = self.file_imports.parse_flow_source_json(captured["payload"], source_binding=request.source_binding)
        row = {"run_id": "00000000-0000-0000-0000-000000000054", "org_id": "local",
            "user_id": user.user_id, "import_type": request.import_type, "status": "succeeded",
            "parser_version": "synthetic-pinned-parser", "upload_payload": captured["payload"],
            "file_bytes": len(captured["payload"]), "file_hash": captured["source_binding"]["file_hash"],
            "parsed_state": asdict(parsed), "result": {"synthetic-original-result": True},
            "preview_metadata": {"request": asdict(request),
                                 "parsed_fingerprint": self.secure_file_imports._parsed_fingerprint(parsed)}}
        return claim, user, row

    async def test_actual_original_adapter_cold_success_reuses_file_and_never_recaptures(self):
        worker_module = self.api_source_nightly_worker
        for source in ("payment", "speed_lark"):
            claim, user, row = await self.adapter_row(source)
            store = SimpleNamespace(find_idempotent_preview=AsyncMock(return_value=row))
            guard = AsyncMock()
            service = self.secure_file_imports.SecureImportService(repository=object(), org_id="local",
                lifecycle_store=store, current_revision=AsyncMock(return_value=7), scheduled_authorizer=guard)
            capture = AsyncMock(side_effect=AssertionError("completed original run must not recapture"))
            schedule = SimpleNamespace(published_receipt=AsyncMock())
            adapter = worker_module.OriginalMasterImportAdapter(object(), user=user, source_id=source,
                import_service=service, session_checker=None, actor_session_id="", capture_excel=capture,
                verify_preview=AsyncMock(side_effect=AssertionError("completed run needs no preview")),
                impact_graph=SimpleNamespace(), schedule=schedule, scheduled_authorizer=guard)
            with patch.object(self.secure_file_imports, "check_business_permission",
                              new=AsyncMock(return_value=SimpleNamespace(allowed=True))):
                first = await adapter.collect(claim)
                receipt = worker_module._receipt(claim, first)
                schedule.published_receipt.return_value = receipt
                result = await adapter.publish(claim=claim, captured=first, receipt=receipt,
                                                user=user, mark_published=AsyncMock())
                second = await adapter.collect(claim)
            self.assertEqual(first, second)
            self.assertEqual(result, row["result"])
            capture.assert_not_awaited()
            self.assertEqual(store.find_idempotent_preview.await_args.kwargs["import_type"],
                             "source_payment_lark" if source == "payment" else "source_speed_lark")
            self.assertGreaterEqual(guard.await_count, 4)

    async def test_actual_original_adapter_tampered_saved_bytes_do_not_trigger_recapture(self):
        worker_module = self.api_source_nightly_worker
        claim, user, row = await self.adapter_row()
        row["upload_payload"] = row["upload_payload"] + b" "
        guard = AsyncMock()
        service = self.secure_file_imports.SecureImportService(repository=object(), org_id="local",
            lifecycle_store=SimpleNamespace(find_idempotent_preview=AsyncMock(return_value=row)),
            current_revision=AsyncMock(return_value=7), scheduled_authorizer=guard)
        capture = AsyncMock()
        adapter = worker_module.OriginalMasterImportAdapter(object(), user=user, source_id="payment",
            import_service=service, session_checker=None, actor_session_id="", capture_excel=capture,
            verify_preview=AsyncMock(), impact_graph=SimpleNamespace(), schedule=SimpleNamespace(),
            scheduled_authorizer=guard)
        with self.assertRaisesRegex(ValueError, "bytes_changed"):
            await adapter.collect(claim)
        capture.assert_not_awaited()


    async def test_actual_other_run_pending_guard_uses_native_import_type_without_capture(self):
        for source in ("payment", "speed_lark"):
            claim, user, _ = await self.adapter_row(source)
            store = SimpleNamespace(find_idempotent_preview=AsyncMock(return_value=None),
                                    has_unresolved_prior_import=AsyncMock(return_value=True))
            guard, capture = AsyncMock(), AsyncMock()
            service = self.secure_file_imports.SecureImportService(repository=object(), org_id="local",
                lifecycle_store=store, current_revision=AsyncMock(return_value=7), scheduled_authorizer=guard)
            adapter = self.api_source_nightly_worker.OriginalMasterImportAdapter(object(), user=user, source_id=source,
                import_service=service, session_checker=None, actor_session_id="", capture_excel=capture,
                verify_preview=AsyncMock(), impact_graph=SimpleNamespace(), schedule=SimpleNamespace(),
                scheduled_authorizer=guard)
            with self.assertRaisesRegex(ValueError, "prior_run_unresolved"):
                await adapter.collect(claim)
            store.has_unresolved_prior_import.assert_awaited_once_with(org_id="local", user_id=user.user_id,
                import_type="source_payment_lark" if source == "payment" else "source_speed_lark",
                idempotency_key=adapter._key(claim))
            capture.assert_not_awaited()

    async def test_actual_flow_applying_recovery_delegates_to_original_expired_apply_cas(self):
        for source in ("payment", "speed_lark"):
            claim, user, row = await self.adapter_row(source)
            row["status"] = "applying"
            store = SimpleNamespace(find_idempotent_preview=AsyncMock(return_value=row))
            guard, capture = AsyncMock(), AsyncMock()
            service = self.secure_file_imports.SecureImportService(repository=object(), org_id="local",
                lifecycle_store=store, current_revision=AsyncMock(return_value=7), scheduled_authorizer=guard)
            service.resume_preview = AsyncMock(return_value={"status": "applying", "preview_token": "synthetic-token"})
            service.confirm = AsyncMock(side_effect=RuntimeError("stop-before-new-data"))
            adapter = self.api_source_nightly_worker.OriginalMasterImportAdapter(object(), user=user, source_id=source,
                import_service=service, session_checker=None, actor_session_id="", capture_excel=capture,
                verify_preview=AsyncMock(return_value=True), impact_graph=SimpleNamespace(),
                schedule=SimpleNamespace(published_receipt=AsyncMock(return_value=None)), scheduled_authorizer=guard)
            with patch.object(self.secure_file_imports, "check_business_permission",
                              new=AsyncMock(return_value=SimpleNamespace(allowed=True))):
                captured = await adapter.collect(claim)
                with self.assertRaisesRegex(RuntimeError, "stop-before-new-data"):
                    await adapter.publish(claim=claim, captured=captured,
                        receipt=self.api_source_nightly_worker._receipt(claim, captured), user=user, mark_published=AsyncMock())
            self.assertTrue(service.resume_preview.await_args.kwargs["allow_expired_apply"])
            service.confirm.assert_awaited_once()
            capture.assert_not_awaited()


    async def test_complete_packet_uses_existing_bounded_wire_when_full_plain_packet_exceeds_upload_size(self):
        import json
        from dataclasses import asdict
        captured, _, _ = await self.packet("speed_lark")
        packet = json.loads(captured["payload"])
        parsed = self.file_imports.parse_flow_source_json(captured["payload"], source_binding=captured["source_binding"])
        canonical = self.api_payment_source_nightly_binding._canonical
        limit = max(len(canonical(packet["core"])), len(canonical(asdict(parsed)))) + 256
        self.assertLess(limit, len(captured["payload"]))
        with (patch.object(self.secure_file_imports, "MAX_IMPORT_FILE_BYTES", limit),
              patch.object(self.file_imports, "MAX_IMPORT_FILE_BYTES", limit)):
            compressed, _, _ = await self.packet("speed_lark")
            self.assertEqual(json.loads(compressed["payload"])["encoding"], "source.delta.gzip.v1")
            self.assertLessEqual(len(compressed["payload"]), limit)
            restored = self.file_imports.parse_flow_source_json(compressed["payload"], source_binding=compressed["source_binding"])
        self.assertEqual(restored.rows, parsed.rows)
        self.assertEqual(len(restored.source_delta["inventory"]["items"]), 3)

    async def test_packet_reuses_original_compression_decoder_trailing_member_rejection(self):
        import base64
        import hashlib
        import json

        from costflow.services.source_delta_wire import encode_compressed_source_delta
        captured, _, _ = await self.packet("payment")
        encoded = encode_compressed_source_delta(json.loads(captured["payload"]), wire_limit=len(captured["payload"]) * 2)
        wire = json.loads(encoded)
        wire["payload"] = base64.b64encode(base64.b64decode(wire["payload"]) + b"trailing-data").decode("ascii")
        corrupt = self.api_payment_source_nightly_binding._canonical(wire)
        binding = {**captured["source_binding"], "file_hash": hashlib.sha256(corrupt).hexdigest()}
        with self.assertRaisesRegex(ValueError, "trailing"):
            self.file_imports.parse_flow_source_json(corrupt, source_binding=binding)
