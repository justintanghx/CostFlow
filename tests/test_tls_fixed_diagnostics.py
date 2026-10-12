"""Offline synthetic TLS scope tests; no host process, network or credentials."""

from __future__ import annotations

import base64
import copy
import importlib.util
import io
import json
import socket
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import host_report_git_orchestration as cli
from scripts import ops_host_inventory as inventory

CERTIFICATE = (
    "notBefore=Jan  1 00:00:00 2020 GMT\n"
    "notAfter=Apr  1 00:00:00 2020 GMT\n"
    "sha256 Fingerprint=" + ":".join(["AB"] * 32) + "\n"
    "Hostname api.costflowx.com does match certificate\n"
)
UNIT = "costflow-tls-monitor.service"
TIMER = "costflow-tls-monitor.timer"
UNIT_OUTPUT = (
    "Id=" + UNIT + "\nLoadState=loaded\nUnitFileState=static\nActiveState=failed\n"
    "SubState=failed\nResult=exit-code\nExecMainStatus=2\n"
    "ExecMainStartTimestamp=Mon 2026-10-12 04:21:29 UTC\n"
    "ExecMainExitTimestamp=Mon 2026-10-12 04:21:30 UTC\n"
)
TIMER_OUTPUT = (
    "Id=" + TIMER + "\nUnit=" + UNIT + "\nLoadState=loaded\nUnitFileState=enabled\n"
    "ActiveState=active\nSubState=waiting\nLastTriggerUSec=Mon 2026-10-12 04:21:29 UTC\n"
)


@pytest.fixture(autouse=True)
def offline_boundary(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("No process/network/SDK/credentials/state in TLS preparation tests")

    monkeypatch.setattr(inventory.subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(cli, "credentials", forbidden)
    monkeypatch.setattr(cli, "sdk_models", forbidden)
    monkeypatch.setattr(cli, "activation", forbidden)
    monkeypatch.setattr(cli, "NativeGit", forbidden)


def test_expired_public_certificate_is_an_observation_not_a_healthy_claim(monkeypatch):
    monkeypatch.setattr(inventory, "TLS_MONITOR_UNITS", ())
    result = inventory._tls_extension({"certificate": CERTIFICATE, "monitor": []})
    assert result == {
        "schema": inventory.TLS_SCHEMA,
        "instance_id": "lhins-aj1j9uqu",
        "hostname": "api.costflowx.com",
        "certificate_source": "fixed_public_certificate_file",
        "certificate": {
            "not_before": "2020-01-01T00:00:00Z",
            "not_after": "2020-04-01T00:00:00Z",
            "sha256_fingerprint": "ab" * 32,
            "hostname_matches": True,
        },
        "monitor": {"status": "identity_not_bound", "units": []},
    }


def test_openssl_output_order_and_case_are_not_identity_constraints():
    reversed_output = "\n".join(reversed(CERTIFICATE.replace("sha256", "SHA256").splitlines()))
    assert inventory._tls_certificate(reversed_output) == inventory._tls_certificate(CERTIFICATE)


def test_wrong_hostname_match_is_explicit():
    result = inventory._tls_certificate(CERTIFICATE.replace("does match", "does NOT match"))
    assert result["hostname_matches"] is False


@pytest.mark.parametrize("value", [
    CERTIFICATE + "Environment=SECRET\n",
    CERTIFICATE.replace("notAfter=Apr  1", "notBefore=Apr  1"),
    CERTIFICATE.replace("2020 GMT", "2020 LOCAL", 1),
    CERTIFICATE.replace("notAfter=Apr  1", "notAfter=Jan  1"),
    CERTIFICATE.replace("api.costflowx.com", "attacker.invalid"),
    CERTIFICATE.replace(":".join(["AB"] * 32), "SECRET"),
    "SECRET" * 1000,
    None,
])
def test_malformed_certificate_fields_never_escape(value):
    with pytest.raises(inventory.InventoryError, match="^invalid_tls_certificate$") as caught:
        inventory._tls_certificate(value)
    assert "SECRET" not in str(caught.value)


def test_source_bound_monitor_reports_failure_without_log_or_command_fields(monkeypatch):
    result = inventory._tls_extension({"certificate": CERTIFICATE, "monitor": [TIMER_OUTPUT, UNIT_OUTPUT]})
    assert result["monitor"]["status"] == "observed"
    timer, service = result["monitor"]["units"]
    assert timer["Unit"] == UNIT and timer["UnitFileState"] == "enabled"
    assert timer["LastTriggerUSec"] == "2026-10-12T04:21:29Z"
    assert service["ActiveState"] == "failed" and service["ExecMainStatus"] == 2
    assert service["ExecMainStartTimestamp"] == "2026-10-12T04:21:29Z"
    assert service["ExecMainExitTimestamp"] == "2026-10-12T04:21:30Z"


@pytest.mark.parametrize("value", [
    UNIT_OUTPUT + "Environment=SECRET\n",
    UNIT_OUTPUT + "ExecStart=SECRET\n",
    UNIT_OUTPUT + "StatusText=SECRET\n",
    UNIT_OUTPUT + "Id=" + UNIT + "\n",
    UNIT_OUTPUT.replace("Id=" + UNIT, "Id=other.service"),
    UNIT_OUTPUT.replace("LoadState=loaded", "LoadState=SECRET"),
    UNIT_OUTPUT.replace("ExecMainStatus=2", "ExecMainStatus=-1"),
    UNIT_OUTPUT.replace("ExecMainStatus=2", "ExecMainStatus=18446744073709551616"),
    UNIT_OUTPUT + "ExecMainCode=1\n",
    UNIT_OUTPUT.replace("Mon 2026-10-12 04:21:29 UTC", "Mon 2026-10-12 04:21:29 LOCAL"),
    UNIT_OUTPUT.replace("UnitFileState=static", "UnitFileState=SECRET"),
])
def test_monitor_rejects_secret_bearing_extra_fields_and_wrong_identity(monkeypatch, value):
    monkeypatch.setattr(inventory, "TLS_MONITOR_UNITS", (UNIT,))
    with pytest.raises(inventory.InventoryError, match="^invalid_tls_monitor$") as caught:
        inventory._tls_monitor(value, UNIT)
    assert "SECRET" not in str(caught.value)


def test_missing_monitor_is_not_replaced_with_success(monkeypatch):
    monkeypatch.setattr(inventory, "TLS_MONITOR_UNITS", (UNIT,))
    missing = "Id=" + UNIT + "\nLoadState=not-found\nActiveState=inactive\nSubState=dead\n"
    assert inventory._tls_monitor(missing, UNIT)["LoadState"] == "not-found"
    with pytest.raises(inventory.InventoryError, match="^invalid_tls_monitor$"):
        inventory._tls_extension({"certificate": CERTIFICATE, "monitor": []})


def test_timer_cannot_point_to_another_service():
    with pytest.raises(inventory.InventoryError, match="^invalid_tls_monitor$"):
        inventory._tls_monitor(TIMER_OUTPUT.replace("Unit=" + UNIT, "Unit=other.service"), TIMER)


def test_empty_optional_timestamps_are_unknown():
    value = UNIT_OUTPUT.replace("Mon 2026-10-12 04:21:29 UTC", "")
    assert inventory._tls_monitor(value, UNIT)["ExecMainStartTimestamp"] is None


def test_read_requires_retained_owner_preflight_before_any_process(monkeypatch):
    def blocked():
        inventory._fail("owner_hash_mismatch")

    monkeypatch.setattr(inventory, "preflight", blocked)
    monkeypatch.setattr(inventory, "_trusted", lambda *_: pytest.fail("Read before owner gate"))
    monkeypatch.setattr(inventory, "_run_fixed", lambda *_: pytest.fail("Process before owner gate"))
    with pytest.raises(inventory.InventoryError, match="^owner_hash_mismatch$"):
        inventory._read_tls_extension(100)


@pytest.mark.parametrize("units", [
    [UNIT], (UNIT, UNIT), ("--root=/attacker",), ("/attacker.service",), ({},),
    ("one.service", "two.service", "three.service"),
])
def test_invalid_monitor_binding_cannot_reach_a_process(monkeypatch, units):
    monkeypatch.setattr(inventory, "preflight", lambda: None)
    monkeypatch.setattr(inventory, "TLS_MONITOR_UNITS", units)
    monkeypatch.setattr(inventory, "_trusted", lambda *_: pytest.fail("Read before binding validation"))
    with pytest.raises(inventory.InventoryError, match="^invalid_tls_monitor$"):
        inventory._read_tls_extension(100)


def test_only_fixed_public_file_is_read_and_parsing_can_follow_uid_drop(monkeypatch):
    calls = []
    monkeypatch.setattr(inventory, "preflight", lambda: calls.append("preflight"))
    monkeypatch.setattr(inventory, "_trusted", lambda p: calls.append(str(p)))
    responses = {"tls_certificate": CERTIFICATE, "tls_monitor_0": TIMER_OUTPUT, "tls_monitor_1": UNIT_OUTPUT}
    monkeypatch.setattr(inventory, "_run_fixed", lambda key, deadline: calls.append((key, deadline)) or responses[key])
    monkeypatch.setattr(inventory, "_tls_certificate", lambda *_: pytest.fail("Parsing before UID drop"))
    raw = inventory._read_tls_extension(100)
    assert raw == {"certificate": CERTIFICATE, "monitor": [TIMER_OUTPUT, UNIT_OUTPUT]}
    assert calls == ["preflight", "/usr/bin/openssl",
                     "/etc/nginx/ssl/api.costflowx.com/fullchain.pem", "/usr/bin/systemctl",
                     ("tls_certificate", 100), ("tls_monitor_0", 100), ("tls_monitor_1", 100)]


def test_tls_child_keeps_fixed_argv_clean_environment_and_discarded_stderr(monkeypatch):
    captured = {}
    stdout = SimpleNamespace(fileno=lambda: 42, close=lambda: None)
    process = SimpleNamespace(stdout=stdout, wait=lambda timeout: 0, kill=lambda: None)
    chunks = iter((CERTIFICATE.encode(), b""))

    class Selector:
        def __enter__(self):
            self.registered = False
            return self

        def __exit__(self, *_):
            return False

        def register(self, *_):
            self.registered = True

        def get_map(self):
            return {42: stdout} if self.registered else {}

        def select(self, _timeout):
            return [(SimpleNamespace(fileobj=stdout), None)]

        def unregister(self, *_):
            self.registered = False

    def popen(argv, **kwargs):
        captured.update(argv=argv, **kwargs)
        return process

    monkeypatch.setattr(inventory.subprocess, "Popen", popen)
    monkeypatch.setattr(inventory.selectors, "DefaultSelector", Selector)
    monkeypatch.setattr(inventory.os, "read", lambda fd, size: next(chunks))
    monkeypatch.setattr(inventory.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(inventory.time, "monotonic", lambda: 1)
    assert inventory._run_fixed("tls_certificate", 10) == CERTIFICATE
    assert captured["argv"] == (
        "/usr/bin/openssl", "x509", "-in",
        "/etc/nginx/ssl/api.costflowx.com/fullchain.pem", "-noout",
        "-startdate", "-enddate", "-sha256", "-fingerprint",
        "-checkhost", "api.costflowx.com",
    )
    assert captured["env"] == {"LANG": "C", "LC_ALL": "C", "TZ": "UTC"}
    assert captured["shell"] is False and captured["cwd"] == "/"
    assert captured["stderr"] == inventory.subprocess.DEVNULL
    assert captured["stdin"] == inventory.subprocess.DEVNULL


def test_tls_deadline_expires_before_process_creation(monkeypatch):
    monkeypatch.setattr(inventory.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(inventory.time, "monotonic", lambda: 10)
    with pytest.raises(inventory.InventoryError, match="^time_limit$"):
        inventory._run_fixed("tls_certificate", 9)


def test_cli_plan_never_activates_existing_report_route(capsys):
    assert cli.main(["--diagnostic-plan"]) == 0
    value = json.loads(capsys.readouterr().out)
    assert value["activation_ready"] is False
    assert value["new_command_id"] is None
    assert value["retained_command_id"] == "cmd-im4yg8hw"
    assert value["monitor_units"] == [TIMER, UNIT] and value["monitor_identity_verified"] is True
    assert value["monitor_script_path"] == "/usr/local/sbin/costflow-tls-monitor"
    assert value["monitor_expected_schedule"] == {"OnBootSec": "2min", "OnUnitActiveSec": "15min"}
    assert value["monitor_binding_observed_at"] == "2026-10-12T04:28:36Z"
    assert "monitor_identity" not in value["activation_gaps"]
    assert value["credentials_read"] is False and value["network_calls"] == 0


@pytest.mark.parametrize("args", [
    ["--diagnostic-plan", "--host=SECRET"],
    ["--diagnostic-plan", "--unit=SECRET"],
    ["--diagnostic-plan", "--live-report"],
])
def test_plan_has_no_caller_selected_paths_units_or_actions(capsys, args):
    assert cli.main(args) == 1
    text = capsys.readouterr().out
    assert "SECRET" not in text
    assert json.loads(text)["error"]["code"] == "InvalidArguments"


def test_v2_validator_does_not_accept_extension_under_old_helper_identity():
    spec = importlib.util.spec_from_file_location(
        "costflow_old_tls_scope_fixtures", Path(__file__).with_name("test_tencent_tat_report.py")
    )
    fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    value = copy.deepcopy(fixtures.report())
    value["tls"] = inventory._tls_extension({"certificate": CERTIFICATE, "monitor": [TIMER_OUTPUT, UNIT_OUTPUT]})
    encoded = base64.b64encode(json.dumps(value, separators=(",", ":")).encode() + b"\n").decode()
    with pytest.raises(cli.report.ReportError, match="^ReportInvalid$"):
        cli.report.validate_report(encoded, fixtures.NOW, fixtures.NOW)


def test_old_default_cli_is_still_prepared_disabled():
    output = io.StringIO()
    with redirect_stdout(output):
        assert cli.main([]) == 0
    assert json.loads(output.getvalue()) == {
        "mode": "prepared-disabled", "live_authorized": False, "runtime_initialized": False,
    }
