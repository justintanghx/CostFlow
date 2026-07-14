from __future__ import annotations

import hashlib
import importlib.util
import json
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


def test_desktop_cache_cleanup_waits_for_runtime_qt_executor_and_clients():
    mod = _module()
    lifecycle = []
    released = {"qt": False, "executor": False, "clients": False}

    class FakeWindow:
        def __init__(self):
            self._v2_cloud_runtime = object()

        def close(self):
            lifecycle.append("window.close")

        def deleteLater(self):
            lifecycle.append("window.deleteLater")

    window = FakeWindow()

    class LockedTemporaryDirectory:
        def cleanup(self):
            lifecycle.append("temporary.cleanup")
            if window._v2_cloud_runtime is not None or not all(released.values()):
                raise PermissionError(32, "cache.sqlite is still in use")

    desktop = mod._DesktopHarness.__new__(mod._DesktopHarness)
    desktop.window = window
    desktop.app = SimpleNamespace(processEvents=lambda: lifecycle.append("qt.processEvents"))
    desktop._temporary = LockedTemporaryDirectory()

    desktop.close()

    assert window._v2_cloud_runtime is None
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

        def close(self):
            lifecycle.append(f"{self.name}.close")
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
        "desktop_cache_cleanup_start",
        "desktop_cache_cleanup_end",
        "close_end",
    ]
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


def test_binding_verifies_git_identity_and_source_archive(tmp_path, monkeypatch):
    mod = _module()
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"source")
    commit = "1" * 40
    tree = "2" * 40

    def fake_check_output(command, **_kwargs):
        return commit + "\n" if command[-1] == "HEAD" else tree + "\n"

    monkeypatch.setattr(mod.subprocess, "check_output", fake_check_output)
    binding = mod._verify_binding(
        Namespace(
            commit=commit,
            tree=tree,
            source_archive=archive,
            source_archive_sha256=hashlib.sha256(b"source").hexdigest(),
        )
    )

    assert binding["commit"] == commit
    assert binding["tree"] == tree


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
    payload = mod._machine_payload(
        binding={
            "commit": "1" * 40,
            "tree": "2" * 40,
            "source_archive_sha256": "3" * 64,
        },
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
    assert set(payload["metrics"]) == set(mod.REQUIRED_METRIC_NAMES)
    assert set(payload["observations"]) == set(mod.ZERO_RECOMPUTE_EVENTS)
    assert "token" not in json.dumps(payload).lower()
