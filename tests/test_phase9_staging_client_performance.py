from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import threading
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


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

        @staticmethod
        def json():
            return {
                "access_token": "fresh-token",
                "user_id": "account-a",
                "org_id": "org-a",
                "project_ids": ["project-a"],
            }

    class Client:
        @staticmethod
        def post(url, *, json, headers):
            calls.append((url, dict(json), dict(headers)))
            return Response()

        @staticmethod
        def close():
            return None

    session = mod._Session(
        label="A",
        token="old-token",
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
    assert calls[0][0].endswith("/auth/login")
    assert calls[0][2]["Accept"] == "application/json"
    assert calls[0][2]["X-CostFlow-Client-Version"] == "2.2.2"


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


def test_network_profile_evidence_is_hash_bound_and_fail_closed(tmp_path):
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


def test_desktop_listener_publication_follows_generation_two_without_second_reload():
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

    class Worker:
        def __init__(self, generation, running):
            self._generation = generation
            self._scope = scope
            self.running = running

        def isRunning(self):
            return self.running

    generation_one = Worker(1, False)
    generation_two = Worker(2, True)

    class AuthorityState:
        current_generation = 1

        def is_current(self, _scope, generation):
            return generation == self.current_generation

    class GridModel:
        @staticmethod
        def rows():
            return [SimpleNamespace(cells={"row_id": "row-1"})]

    class Grid:
        @staticmethod
        def grid_model():
            return GridModel()

    class Window:
        _v2_cloud_snapshot = initial
        _v2_cloud_snapshot_worker = generation_one
        _v2_cloud_authority_state = AuthorityState()
        _v2_cloud_publication_error = ""
        _v2_dyn_grid = Grid()

        @staticmethod
        def _v2_request_authoritative_view(_mode=None):
            raise AssertionError("listener-driven repaint must not request a second reload")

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

    desktop = mod._DesktopHarness.__new__(mod._DesktopHarness)
    desktop.window = Window()
    desktop.app = App()
    desktop.timeout_seconds = 0.2

    previous = desktop.capture_authoritative_publication("flow")
    elapsed_ms = desktop.wait_for_listener_publication(
        "flow",
        previous=previous,
        minimum_event_sequence=11,
        require_content_change=True,
    )

    assert elapsed_ms >= 0
    assert desktop.app.calls == 4
    assert desktop.window._v2_cloud_snapshot is published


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
        lambda _executor: (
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
        "desktop_close_start",
        "desktop_close_end",
        "qt_shutdown_start",
        "qt_shutdown_end",
        "executor_shutdown_start",
        "executor_shutdown_end",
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


def test_summarize_samples_uses_nearest_rank_p95_and_preserves_raw_values():
    mod = _module()
    summary = mod._summarize([float(value) for value in range(1, 21)])

    assert summary == {
        "samples_ms": [float(value) for value in range(1, 21)],
        "median_ms": 10.5,
        "p95_ms": 19.0,
        "max_ms": 20.0,
    }


def test_metric_budgets_fail_closed_on_server_confirmation_regression():
    mod = _module()
    metrics = {name: mod._summarize([1.0, 2.0, 3.0]) for name in mod.REQUIRED_METRIC_NAMES}
    metrics["cell_confirm_ms"] = mod._summarize([900.0])

    with pytest.raises(mod.SamplingError, match="cell_confirm_ms"):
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
        ui_gap={"samples_ms": [1.0], "p95_ms": 1.0, "max_ms": 1.0},
        tool_identity={"script_sha256": "7" * 64},
    )

    assert payload["ready"] is True
    assert payload["binding"]["commit"] == "1" * 40
    assert payload["business_evidence"] == business_evidence
    assert set(payload["metrics"]) == set(mod.REQUIRED_METRIC_NAMES)
    assert set(payload["observations"]) == set(mod.ZERO_RECOMPUTE_EVENTS)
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
        "ui_event_loop_gap": {
            "samples_ms": [1.0, 2.0, 3.0],
            "p95_ms": 3.0,
            "max_ms": 3.0,
            "within_budget": True,
        },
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
