"""Offline validator/tool doubles; no native/signature receipt is asserted."""
import datetime
import hashlib
import importlib
import importlib.util
import json
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

from scripts import read_inno_payload as inno
from scripts import release_signing_preflight as signing
from tests import test_cloud_full_setup as full_tests

ROOT = Path(__file__).resolve().parents[1]
assembled, prepared = full_tests.assembled, full_tests.prepared


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver = load("native_consumer_driver_test", ".github/diagnostics/native-inno-consumer-validation.py")
for module_name in driver.REQUIRED_MODULES:
    importlib.import_module(module_name)
phase = load("native_consumer_phase_test", ".github/diagnostics/native-inno-consumer-readback.py")


def pin(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


@pytest.fixture
def fixed_double(tmp_path, monkeypatch):
    tool_bytes, installer_bytes, payload = b"fixed inert tool", b"MZ preapproved inert input", b"MZ!"
    tool, installer, output = tmp_path / "tool.exe", tmp_path / "public.exe", tmp_path / "output"
    tool.write_bytes(tool_bytes)
    installer.write_bytes(installer_bytes)
    expected = {"tmp/CostFlow-Setup.exe": pin(payload)}
    installer_pin = pin(installer_bytes)
    monkeypatch.setattr(inno, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(inno, "DIAGNOSTIC_TOOL", pin(tool_bytes))
    monkeypatch.setattr(inno, "DIAGNOSTIC_INSTALLER", installer_pin)
    # Only this validator is a double. No ROOT, operational lock or ready flag changes.
    validations = []

    def validated(*args):
        validations.append(True)
        assert inno.ROOT == ROOT
        return {"explicit_offline_validator_double": True}

    monkeypatch.setattr(inno, "_diagnostic_inputs", validated)
    calls = []

    def run(label, args):
        calls.append((label, args))
        if "--data-version" in args:
            return "6.4.0.1 (unicode)\n"
        if "--list" in args:
            return "3 tmp\\CostFlow-Setup.exe\r\n"
        (output / "tmp").mkdir()
        (output / "tmp/CostFlow-Setup.exe").write_bytes(payload)
        return ""

    return {"tool": tool, "installer": installer, "output": output, "expected": expected,
            "installer_pin": installer_pin, "run": run, "calls": calls, "validations": validations}


def read(value, **kwargs):
    options = {"run": value["run"], "label": "extract-a", "installer_pin": value["installer_pin"],
               "diagnostic_intake_sha256": "a" * 64, **kwargs}
    lock = json.loads((ROOT / "scripts/cloud_inno_extract_windows_lock.json").read_text())
    return phase.readback(value["tool"], lock, value["installer"], value["expected"], value["output"], **options)


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_actual_shared_reader_runs_without_root_or_operational_flag_changes(fixed_double, monkeypatch, ending):
    value = fixed_double
    actual, calls = inno._extract_verified, []

    def shared(*args, **kwargs):
        calls.append(True)
        return actual(*args, **kwargs)

    original = value["run"]

    def run(label, args):
        return "3 tmp\\CostFlow-Setup.exe" + ending if "--list" in args else original(label, args)

    monkeypatch.setattr(inno, "_extract_verified", shared)
    proof = read(value, run=run)
    assert calls == [True] and len(value["validations"]) == 2
    assert proof["extraction"]["passed"] and proof["extraction"]["file_count"] == 1
    assert proof["windows_backslash_listing_observed"]
    assert (value["output"] / "tmp/CostFlow-Setup.exe").read_bytes() == b"MZ!"
    args = value["calls"][-1][1]
    assert args[args.index("--timestamps") + 1] == "utc"
    assert inno.ROOT == ROOT
    assert not proof["native_consumer_qualified"] and not proof["signature_verified"]
    assert proof["standalone_cli_qualified"] is proof["production_lock_admission_qualified"] is False
    lock = json.loads((ROOT / "scripts/cloud_inno_extract_windows_lock.json").read_text())
    assert lock["ready"] is lock["windows_qualified"] is False and lock["binary"] is None


@pytest.mark.parametrize("change", ["installer", "bytes", "separator", "output_cap"])
def test_preapproved_input_and_complete_output_gates(fixed_double, change):
    value = fixed_double
    original = value["run"]
    if change == "installer":
        value["installer"].write_bytes(b"MZ unrelated supplied bytes")

    def run(label, args):
        if "--list" in args and change == "separator":
            return "3 tmp/CostFlow-Setup.exe\n"
        if "--list" in args and change == "output_cap":
            return "x" * (inno.MAX_LOG + 1)
        reply = original(label, args)
        if "--extract" in args and change == "bytes":
            (value["output"] / "tmp/CostFlow-Setup.exe").write_bytes(b"MZ?")
        return reply

    with pytest.raises(inno.ExtractionError):
        read(value, run=run)
    if change != "bytes":
        assert not value["output"].exists()


def test_production_lock_rejects_without_diagnostic_intake(fixed_double):
    with pytest.raises(inno.ExtractionError, match="INNO_PLATFORM_REJECTED"):
        read(fixed_double, diagnostic_intake_sha256=None)
    assert not fixed_double["calls"] and not fixed_double["output"].exists()


def test_learned_pin_and_wrong_scope_are_rejected(fixed_double):
    with pytest.raises(inno.ExtractionError, match="APPROVED_INSTALLER_DIFFER"):
        read(fixed_double, installer_pin=pin(b"other bytes"))
    with pytest.raises(inno.ExtractionError, match="CONSUMER_PHASE"):
        read(fixed_double, label="outer-readback")
    assert not fixed_double["calls"] and not fixed_double["output"].exists()


def test_same_bytes_alternate_loaded_module_is_rejected_before_output(fixed_double, monkeypatch, tmp_path):
    path = tmp_path / "alternate-cloud-dev.py"
    shutil.copyfile(inno.cloud_dev.__file__, path)
    monkeypatch.setattr(inno.cloud_dev, "__file__", str(path))
    with pytest.raises(inno.ExtractionError, match="MODULE_ROOT"):
        read(fixed_double)
    assert not fixed_double["calls"] and not fixed_double["output"].exists()


def test_namespace_alternate_root_is_rejected(fixed_double, monkeypatch, tmp_path):
    monkeypatch.setattr(sys.modules["scripts"], "__path__", [str(tmp_path / "scripts")])
    with pytest.raises(inno.ExtractionError, match="NAMESPACE_ROOT"):
        read(fixed_double)


def test_module_root_is_rechecked_after_extraction(fixed_double, monkeypatch, tmp_path):
    original = fixed_double["run"]

    def run(label, args):
        reply = original(label, args)
        if "--extract" in args:
            monkeypatch.setattr(inno.cloud_dev, "__file__", str(tmp_path / "alternate.py"))
        return reply

    with pytest.raises(inno.ExtractionError, match="MODULE_ROOT"):
        read(fixed_double, run=run)


@pytest.fixture
def intake_scope(tmp_path, monkeypatch):
    workspace, runner = tmp_path / "workspace", tmp_path / "runner"
    owned = runner / "costflow-native-inno-consumer-check/owned"
    owned.mkdir(parents=True)
    installer = owned / "official-innosetup-6.4.0.exe"
    installer.write_bytes(b"wrong public fixture")
    tool = workspace / "fixed-tools/.github/diagnostics/inno-tool-candidate-20261009/innoextract.exe"
    tool.parent.mkdir(parents=True)
    tool.write_bytes(b"inert public test placeholder")
    monkeypatch.setattr(inno, "sys", types.SimpleNamespace(platform="win32"))
    public = {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "RUNNER_ENVIRONMENT": "github-hosted",
              "GITHUB_REPOSITORY": "justintanghx/CostFlow", "GITHUB_ACTOR": "justintanghx",
              "GITHUB_TRIGGERING_ACTOR": "justintanghx", "GITHUB_EVENT_NAME": "workflow_dispatch",
              "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REF": driver.BRANCH, "CF_CONFIRM_CONSUMER_CHECK": "true",
              "GITHUB_SHA": "a" * 40, "CF_WORKFLOW_SHA": "a" * 40,
              "GITHUB_WORKSPACE": str(workspace), "RUNNER_TEMP": str(runner)}
    for key, value in public.items():
        monkeypatch.setenv(key, value)
    packet = json.loads((ROOT / "docs/signing-owner-approval/full-setup-import-20261009/tool-byte-locks-20261009/official-compiler-byte-readback.json").read_text())
    manifest = {"schema": "costflow.inno_known_input.v1", "installer": inno.DIAGNOSTIC_INSTALLER,
                "files": packet["payload_members"]}
    sha = hashlib.sha256((ROOT / inno.DIAGNOSTIC_INTAKE).read_bytes()).hexdigest()
    return tool, installer, manifest, owned / "extract-a", sha


def test_real_intake_rejects_supplied_installer_before_any_command(intake_scope):
    calls = []
    with pytest.raises(inno.ExtractionError, match="APPROVED_INSTALLER_DIFFER"):
        inno.extract_diagnostic_known(*intake_scope[:4], intake_sha256=intake_scope[4],
                                     run=lambda *args: calls.append(args))
    assert not calls and not intake_scope[3].exists()


def test_intake_is_fixed_scope_and_not_an_alternate_lock(intake_scope, monkeypatch):
    original = signing._json

    def wrong_scope(path, sha):
        value = original(path, sha)
        if path == ROOT / inno.DIAGNOSTIC_INTAKE:
            value["scope"] = "unapproved-outer"
        return value

    monkeypatch.setattr(signing, "_json", wrong_scope)
    with pytest.raises(inno.ExtractionError, match="INTAKE_REJECTED"):
        inno.extract_diagnostic_known(*intake_scope[:4], intake_sha256=intake_scope[4], run=lambda *_: "")


def test_actual_pending_lock_bytes_are_rechecked(intake_scope, monkeypatch):
    original = signing._sha256

    def lock_drift(path):
        return "0" * 64 if path == ROOT / "scripts/cloud_inno_extract_windows_lock.json" else original(path)

    monkeypatch.setattr(signing, "_sha256", lock_drift)
    with pytest.raises(inno.ExtractionError, match="OPERATIONAL_LOCK_DRIFT"):
        inno.extract_diagnostic_known(*intake_scope[:4], intake_sha256=intake_scope[4], run=lambda *_: "")


def test_populated_disabled_lock_is_not_an_additional_diagnostic_shape(intake_scope, monkeypatch):
    original = json.loads
    lock_text = (ROOT / "scripts/cloud_inno_extract_windows_lock.json").read_text()

    def populated(value):
        result = original(value)
        if value == lock_text:
            result.update(enabled=False, binary=inno.DIAGNOSTIC_TOOL,
                          qualified_setup_data_versions=[inno.DIAGNOSTIC_VERSION])
        return result

    # Explicit decoded-lock double; committed lock bytes and ROOT remain untouched.
    monkeypatch.setattr(inno, "json", types.SimpleNamespace(loads=populated))
    with pytest.raises(inno.ExtractionError, match="OPERATIONAL_LOCK_DRIFT"):
        inno.extract_diagnostic_known(*intake_scope[:4], intake_sha256=intake_scope[4], run=lambda *_: "")


def test_loaded_module_cache_is_rejected_even_for_identical_foreign_bytes(monkeypatch, tmp_path):
    other = types.ModuleType("scripts.cloud_dev")
    alternate = tmp_path / "scripts/cloud_dev.py"
    alternate.parent.mkdir()
    shutil.copyfile(inno.cloud_dev.__file__, alternate)
    other.__file__ = str(alternate)
    monkeypatch.setitem(sys.modules, "scripts.cloud_dev", other)
    with pytest.raises(ValueError, match="CACHED_MODULE_ROOT"):
        driver.cached_roots()


def test_isolated_control_load_ignores_alternate_working_directory(tmp_path):
    foreign = tmp_path / "scripts"
    foreign.mkdir()
    (foreign / "__init__.py").write_text("raise RuntimeError('foreign namespace loaded')\n")
    (foreign / "cloud_dev.py").write_text("raise RuntimeError('foreign dependency loaded')\n")
    program = (
        "import importlib.util,json,pathlib; "
        f"p=pathlib.Path({str(ROOT / '.github/diagnostics/native-inno-consumer-validation.py')!r}); "
        "s=importlib.util.spec_from_file_location('reviewed_driver',p); "
        "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
        "pins,phase,_=m.load_control(); "
        "assert phase.source_bytes()==pins; print(json.dumps({'imports':len(pins['modules'])}))"
    )
    from scripts.cloud_velopack_fixture import child_environment
    env = child_environment({})
    env["CF_INPUTS_SHA256"] = hashlib.sha256((ROOT / driver.INPUTS).read_bytes()).hexdigest()
    result = subprocess.run([sys.executable, "-I", "-B", "-c", program], cwd=tmp_path,
                            env=env, capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"imports": len(driver.REQUIRED_MODULES)}


@pytest.mark.skipif(sys.platform == "win32", reason="Actual Linux host refusal; native Windows remains pending")
def test_actual_linux_entry_refuses_before_output_or_tool(tmp_path):
    from scripts.cloud_velopack_fixture import child_environment
    output = tmp_path / "never-created"
    result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / ".github/diagnostics/native-inno-consumer-validation.py"),
                             "--output", str(output)], cwd=tmp_path, env=child_environment({}),
                            capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 1 and not output.exists()
    assert json.loads(result.stdout) == {"passed": False, "failure_code": "NATIVE_INNO_CONSUMER_REJECTED",
                                       **driver.FLAGS}


@pytest.mark.parametrize("remaining", [90, 180, 390])
def test_shared_window_reserves_cleanup_without_renewal(remaining):
    now = datetime.datetime(2026, 10, 10, tzinfo=datetime.UTC)
    operation, diagnostic = driver.deadline_window(now + datetime.timedelta(seconds=remaining), 1000, now)
    assert diagnostic - operation == 60
    assert operation - 1000 == min(300, remaining) - 60


@pytest.mark.parametrize("complete,within,checks", [(False, True, True), (True, False, True), (True, True, False)])
def test_cleanup_or_budget_failure_cannot_qualify(complete, within, checks):
    report = {"checks_passed": checks, "cleanup": {"complete": complete, "within_window": within}}
    assert driver.final_pass(report) is False
    assert report["native_consumer_qualified"] is False
    assert report["shared_extraction_body_qualified"] is False


def test_inputs_bind_every_runtime_import_and_workflow_stays_disabled(monkeypatch):
    raw = (ROOT / driver.INPUTS).read_bytes()
    monkeypatch.setenv("CF_INPUTS_SHA256", hashlib.sha256(raw).hexdigest())
    pins, selected, _ = driver.load_control()
    assert {row["module"] for row in pins["modules"]} == set(driver.REQUIRED_MODULES)
    assert "scripts.phase7s_pytest_lanes" in driver.REQUIRED_MODULES
    assert selected.source_bytes() == pins
    workflow = yaml.load((ROOT / ".github/workflows/native-inno-consumer-validation.yml").read_text(),
                         Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    job = workflow["jobs"]["native_consumer_readback"]
    assert job["if"].startswith("false &&") and job["timeout-minutes"] == "10"
    assert job["env"]["CF_INPUTS_SHA256"] == hashlib.sha256(raw).hexdigest()
    assert pins["ready"] is pins["signing_allowed"] is pins["outer_included"] is False
    assert len(pins["tool_members"]) == 11


def test_existing_full_setup_cleanup_remains_offline_with_explicit_signature_doubles(assembled):
    value = full_tests.run(assembled)
    assert value["temporary_cleanup_complete"] is True
    assert not any(assembled["output"].glob("inno-owned-*"))
    assert all(value[key] is False for key in full_tests.full.FLAGS)
    # This preexisting fixture result is a double; the native job never consumes it.
    assert value["full_setup_signature_import_verified"] is True
