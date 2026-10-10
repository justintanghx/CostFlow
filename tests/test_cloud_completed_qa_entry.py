"""Portable workflow/entrypoint regression; native and GitHub API doubles only."""

import ast
import base64
import copy
import functools
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import cloud_completed_qa_entry as entry
from scripts import cloud_qa_verification_trust as trust
from scripts import cloud_release_assets as assets
from scripts import cloud_windows_acceptance as qa
from scripts import release_signing_preflight as gate
from tests import test_cloud_completed_package_integration as integration

prepared = integration.prepared
synthetic_intake = integration.synthetic_intake
chain = integration.chain
combined = integration.combined
REAL_HOST = assets.payload_qa_host
ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "scripts/qa/completed-package/signing-completed-package.disabled.yml"


@pytest.fixture
def host(tmp_path, monkeypatch):
    source = {"commit": "1" * 40, "tree": "2" * 40}
    env = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": "justintanghx/CostFlow-Signing",
        "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Windows",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/tags/synthetic-qa-v1",
        "GITHUB_ACTOR": "justintanghx",
        "GITHUB_TRIGGERING_ACTOR": "justintanghx",
        "GITHUB_WORKFLOW_REF": "justintanghx/CostFlow-Signing/.github/workflows/cloud-signing-prepared.yml@refs/tags/synthetic-qa-v1",
        "GITHUB_WORKFLOW_SHA": "3" * 40,
        "GITHUB_SHA": "3" * 40,
        "GITHUB_RUN_ID": "101",
        "FROZEN_SOURCE_SHA": source["commit"],
        "FROZEN_SOURCE_TREE": source["tree"],
    }
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(assets, "sys", SimpleNamespace(platform="win32", stderr=sys.stderr))
    monkeypatch.setattr(trust, "account_sid", lambda: "S-1-5-21-1-2-3-4")
    value = json.loads((entry.cloud_dev.ROOT / trust.TEMPLATE).read_bytes())
    value.update(
        enabled=True,
        temporary_current_user_root_approved=True,
        windows_rehearsal_qualified=True,
        pending=[],
        qa_context={
            "repository": env["GITHUB_REPOSITORY"],
            "event": "workflow_dispatch",
            "workflow_sha": env["GITHUB_WORKFLOW_SHA"],
            "ref": env["GITHUB_REF"],
            "run_id": "101",
            "actor": "justintanghx",
            "triggering_actor": "justintanghx",
            "attempt": 1,
            "account_sid": "S-1-5-21-1-2-3-4",
        },
    )
    path = trust.approval_path()
    path.parent.mkdir()

    def write():
        path.write_text(json.dumps(value))
        env["COSTFLOW_QA_TRUST_APPROVAL_SHA256"] = gate._sha256(path)

    write()
    return SimpleNamespace(source=source, env=env, value=value, path=path, write=write)


def test_actual_host_accepts_independently_bound_tag_without_weakening_legacy(host):
    REAL_HOST(host.source, host.env, True)
    with pytest.raises(assets.AcquisitionError):
        REAL_HOST(host.source, host.env)
    legacy = dict(host.env)
    legacy["GITHUB_REF"] = "refs/heads/" + assets.PAYLOAD_QA_BRANCH
    legacy["GITHUB_WORKFLOW_REF"] = (
        "justintanghx/CostFlow-Signing/"
        + assets.PAYLOAD_QA_WORKFLOW_PATH
        + "@"
        + legacy["GITHUB_REF"]
    )
    REAL_HOST(host.source, legacy)


@pytest.mark.parametrize(
    "field,value",
    [
        ("GITHUB_RUN_ID", "102"),
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("GITHUB_WORKFLOW_SHA", "4" * 40),
        ("GITHUB_SHA", "4" * 40),
        ("GITHUB_REF", "refs/heads/synthetic-qa-v1"),
        (
            "GITHUB_WORKFLOW_REF",
            "justintanghx/CostFlow-Signing/wrong.yml@refs/tags/synthetic-qa-v1",
        ),
        ("GITHUB_ACTOR", "other"),
        ("GITHUB_TRIGGERING_ACTOR", "other"),
        ("RUNNER_OS", "Linux"),
        ("RUNNER_ENVIRONMENT", "self-hosted"),
        ("FROZEN_SOURCE_SHA", "4" * 40),
        ("COSTFLOW_QA_TRUST_APPROVAL_SHA256", "5" * 64),
    ],
)
def test_actual_completed_host_rejects_identity_substitution(host, field, value):
    host.env[field] = value
    with pytest.raises(RuntimeError):
        REAL_HOST(host.source, host.env, True)


@pytest.mark.parametrize(
    "change",
    [
        "disabled",
        "signing",
        "machine",
        "sid",
        "attempt_bool",
        "branch",
        "pending",
        "extra_context",
        "drift",
    ],
)
def test_actual_completed_host_rejects_unapproved_scope_or_drift(host, change):
    if change == "disabled":
        host.value["enabled"] = False
    if change == "signing":
        host.value["signing_allowed"] = True
    if change == "machine":
        host.value["machine_trust_allowed"] = True
    if change == "sid":
        host.value["qa_context"]["account_sid"] += "-5"
    if change == "attempt_bool":
        host.value["qa_context"]["attempt"] = True
    if change == "branch":
        host.value["qa_context"]["ref"] = "refs/heads/synthetic-qa-v1"
    if change == "pending":
        host.value["pending"] = ["not qualified"]
    if change == "extra_context":
        host.value["qa_context"]["trusted"] = True
    host.write()
    if change == "drift":
        host.path.write_bytes(host.path.read_bytes() + b" ")
    with pytest.raises(RuntimeError):
        REAL_HOST(host.source, host.env, True)


@pytest.fixture
def wired(combined, tmp_path, monkeypatch):
    state = combined
    scratch = Path(os.environ["RUNNER_TEMP"])
    source_path = tmp_path / "synthetic-current-input.json"
    document = json.loads(source_path.read_bytes())
    bindings = document["binding"]
    selected = scratch / "costflow-completed-qa-approval"
    selected.mkdir()
    shutil.copyfile(source_path, selected / "current-input.json")
    shutil.copyfile(scratch / "inert-outer-approval.json", selected / "outer-approval.json")
    inputs = scratch / "costflow-completed-qa-inputs"
    inputs.mkdir()
    shutil.copyfile(source_path.parent / "synthetic-outer.zip", inputs / "signed-outer.zip")
    for name, original_name in (
        ("CostFlow-win-Setup-2.4.6.exe", "synthetic-old.exe"),
        ("CostFlow-2.4.6-1666f93cd34c-full.nupkg", "synthetic-old.nupkg"),
    ):
        shutil.copyfile(source_path.parent / original_name, inputs / name)
    values = {
        "FROZEN_SOURCE_SHA": state.source["commit"],
        "FROZEN_SOURCE_TREE": state.source["tree"],
        "EXPECTED_APPLICATION_COMMIT": bindings["source"]["commit"],
        "EXPECTED_APPLICATION_TREE": bindings["source"]["tree"],
        "EXPECTED_APPLICATION_VERSION": bindings["source"]["release_version"],
        "CURRENT_INPUT_SHA256": gate._sha256(selected / "current-input.json"),
        "OUTER_APPROVAL_SHA256": gate._sha256(selected / "outer-approval.json"),
        "DERIVED_PROFILE_SHA256": state.request["policy_sha256"],
        "DERIVED_OWNER_RUN_ID": str(state.request["owner_run_id"]),
        "DERIVED_ARTIFACT_ID": str(state.request["artifact_id"]),
        "DERIVED_ARTIFACT_SHA256": state.request["artifact_sha256"],
        "BATCH_STARTED_UTC": (datetime.now(UTC) - timedelta(seconds=13)).isoformat(),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("GITHUB_SHA", os.environ["GITHUB_WORKFLOW_SHA"])
    monkeypatch.setenv(
        "GITHUB_WORKFLOW_REF",
        "justintanghx/CostFlow-Signing/"
        + assets.PAYLOAD_QA_WORKFLOW_PATH
        + "@"
        + os.environ["GITHUB_REF"],
    )

    def check_controls(*args, **pins):
        if len(args) == 3:
            assert args[2] == "1"
            args = args[:2]
        selected = pins if pins else dict(zip(("commit", "tree"), args, strict=True))
        assert selected == state.source

    monkeypatch.setattr(qa.cloud_dev, "check_source", check_controls)
    monkeypatch.setattr(assets, "payload_qa_host", REAL_HOST)
    monkeypatch.setattr(assets, "sys", SimpleNamespace(platform="win32", stderr=sys.stderr))
    original_intake = integration.intake.consume_signed_package

    @functools.wraps(original_intake)
    def diagnostic_intake(*args, **kwargs):
        try:
            return original_intake(*args, **kwargs)
        except Exception as error:
            state.errors.append((type(error).__name__, str(error)[:180]))
            raise

    monkeypatch.setattr(integration.intake, "consume_signed_package", diagnostic_intake)
    for module in (qa, assets):
        original_main = module.main

        def diagnostic_main(*args, _main=original_main, **kwargs):
            try:
                return _main(*args, **kwargs)
            except Exception as error:
                state.errors.append((type(error).__name__, str(error)[:180]))
                raise

        monkeypatch.setattr(module, "main", diagnostic_main)
    # Preserve real profile checks; only native SID and official API operations
    # remain the fixture's explicit controlled adapters.
    return state


@pytest.mark.parametrize("combined", ["costflow-completed-qa"], indirect=True)
@pytest.mark.parametrize("failure", [None, "qa_delete", "verifier_cleanup", "late_stub_drift"])
def test_actual_entry_cli_reaches_real_intake_child_proof_and_preserves_failed_exit(wired, failure):
    wired.change = failure
    entry.arguments("run")
    result = entry.main(["run"])
    assert result == (0 if failure is None else 1), wired.errors
    receipt = json.loads((wired.root / "reports/summary.json").read_bytes())
    assert receipt["passed"] is (failure is None)
    assert receipt["qa_pack_calls"] == 0
    if failure is None:
        assert len(wired.child_proofs) == 2 and receipt["trust_cleanup"]["confirmed"]
    report = entry.public_report()
    safe = json.loads(report.read_bytes())
    assert safe["passed"] is receipt["passed"] and len(report.read_bytes()) <= 65536
    assert all(safe[k] is False for k in entry.PUBLIC_FALSE)


@pytest.mark.parametrize("combined", ["costflow-completed-qa"], indirect=True)
def test_actual_acquisition_cli_uses_current_input_and_independent_completed_host(
    wired, monkeypatch
):
    calls = []

    def acquire(binding, source, output, started, **kwargs):
        calls.append((binding, source, output, started, kwargs))
        return {"prepared": True, "network_executed": False}

    monkeypatch.setattr(assets, "acquire_payload_qa_inputs", acquire)
    entry.arguments("acquire")
    assert entry.main(["acquire"]) == 0, wired.errors
    assert len(calls) == 1 and calls[0][-1]["completed_package"] is True
    assert calls[0][-1]["current_input"]["input"]["controller_source"] == wired.source


@pytest.mark.parametrize("combined", ["costflow-completed-qa"], indirect=True)
@pytest.mark.parametrize(
    "change", ["current_hash", "qa_hash", "private_env", "artifact_zero", "missing_outer"]
)
def test_entry_refuses_bad_delivery_before_actual_qa_entry(wired, monkeypatch, change, capsys):
    if change == "current_hash":
        monkeypatch.setenv("CURRENT_INPUT_SHA256", "a" * 64)
    if change == "qa_hash":
        monkeypatch.setenv("COSTFLOW_QA_TRUST_APPROVAL_SHA256", "a" * 64)
    if change == "private_env":
        monkeypatch.setenv("COSTFLOW_SIGNING_TEST", "DO_NOT_PRINT")
    if change == "artifact_zero":
        monkeypatch.setenv("DERIVED_ARTIFACT_ID", "0")
    if change == "missing_outer":
        monkeypatch.delenv("OUTER_APPROVAL_SHA256")
    monkeypatch.setattr(qa, "main", lambda: pytest.fail("native QA reached"))
    assert entry.main(["run"]) == 1
    assert "DO_NOT_PRINT" not in capsys.readouterr().out
    assert not wired.root.exists()


def test_disabled_workflow_preserves_pins_budget_engine_and_no_activation():
    raw = WORKFLOW.read_text()
    value = yaml.safe_load(raw)
    assert list(value["jobs"]) == ["completed_package_qa"]
    job = value["jobs"]["completed_package_qa"]
    assert job["if"] is False and value["permissions"] == {}
    assert job["permissions"] == {"actions": "read"} and job["timeout-minutes"] == 20
    assert job["runs-on"] == "windows-2025" and "strategy" not in job and "environment" not in job
    assert not value["concurrency"]["cancel-in-progress"]
    selectors = {
        "FROZEN_QA_WORKFLOW_SHA": "${{ inputs.qa_workflow_sha }}",
        "OWNER_BATCH_SHA256": "${{ inputs.owner_batch_sha256 }}",
    }
    assert all(
        v == selectors.get(k, "") for k, v in job["env"].items() if not k.startswith("REVIEW_BASE_")
    )
    admission = job["steps"][0]
    pattern = r"FromBase64String\('([^']+)'\)"
    engine = base64.b64decode(re.search(pattern, admission["run"]).group(1))
    assert engine == (entry.cloud_dev.ROOT / "scripts/cloud_shipping_admission.py").read_bytes()
    assert admission["env"]["COSTFLOW_ADMISSION_POLICY_JSON"] == ""
    assert "2026-10-07T10:28:57Z" not in raw and "--payload-247" not in raw
    assert "Independent owner approval delivery is not installed" in raw
    assert len([s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]) == 1
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] == "false"
    assert "exit 0" not in next(s["run"] for s in job["steps"] if s.get("id") == "completed_qa")
    assert all(
        s["with"]["retention-days"] == 1
        for s in job["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact@")
    )


def test_actual_workflow_powershell_blocks_parse_portably(tmp_path):
    workflow = yaml.safe_load(WORKFLOW.read_text())
    paths = []
    for index, step in enumerate(workflow["jobs"]["completed_package_qa"]["steps"]):
        if "run" in step:
            path = tmp_path / f"step-{index}.ps1"
            path.write_text(step["run"])
            paths.append(str(path))
    script = (
        "$items = '"
        + json.dumps(paths).replace("'", "''")
        + "' | ConvertFrom-Json; foreach ($p in $items) { $t=$null; $e=$null; $null=[Management.Automation.Language.Parser]::ParseFile($p,[ref]$t,[ref]$e); if ($e.Count) { $e | ConvertTo-Json -Compress; exit 1 } }; exit 0"
    )
    executable = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not executable:
        pytest.fail("PowerShell prerequisite missing: set COSTFLOW_TEST_PWSH or install pwsh on PATH")
    env = dict(
        os.environ,
        XDG_CACHE_HOME=str(tmp_path / "cache"),
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        XDG_DATA_HOME=str(tmp_path / "data"),
    )
    result = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("explicit", [True, False], ids=["preflighted-windows", "windows-path"])
def test_workflow_parser_selects_windows_powershell(tmp_path, monkeypatch, explicit):
    configured = r"C:\reviewed tools\PowerShell\pwsh.exe"
    discovered = r"C:\Program Files\PowerShell\7\pwsh.exe"
    monkeypatch.delenv("COSTFLOW_TEST_PWSH", raising=False)
    if explicit:
        monkeypatch.setenv("COSTFLOW_TEST_PWSH", configured)

    def which(name):
        assert name == "pwsh" and not explicit
        return discovered

    def run(argv, **kwargs):
        assert argv[0] == (configured if explicit else discovered)
        assert argv[1:4] == ["-NoProfile", "-NonInteractive", "-Command"]
        assert "::ParseFile(" in argv[4] and "if ($e.Count)" in argv[4]
        assert kwargs["timeout"] == 20 and kwargs["capture_output"] and kwargs["text"]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(subprocess, "run", run)
    test_actual_workflow_powershell_blocks_parse_portably(tmp_path)


def test_workflow_parser_requires_powershell_without_optional_skip(tmp_path, monkeypatch):
    monkeypatch.delenv("COSTFLOW_TEST_PWSH", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("parser launched"))
    with pytest.raises(pytest.fail.Exception, match="PowerShell prerequisite missing"):
        test_actual_workflow_powershell_blocks_parse_portably(tmp_path)


def test_workflow_parser_preserves_parse_failure(tmp_path, monkeypatch):
    broken = tmp_path / "broken-workflow.yml"
    broken.write_text(yaml.safe_dump({"jobs": {"completed_package_qa": {"steps": [
        {"run": "if ($true) {"},
    ]}}}))
    monkeypatch.setattr(sys.modules[__name__], "WORKFLOW", broken)
    with pytest.raises(AssertionError, match="MissingEndCurlyBrace"):
        test_actual_workflow_powershell_blocks_parse_portably(tmp_path)


def actual_gui_tool_calls():
    """Read actual CLI call sites, including the owned historical UIA adapter."""
    calls = []
    for name in ("cloud_windows_acceptance.py", "cloud_windows_historical_diagnostic.py",
                 "cloud_windows_outer_acceptance.py"):
        tree = ast.parse((ROOT / "scripts" / name).read_text())
        for node in ast.walk(tree):
            if (not isinstance(node, ast.Call) or len(node.args) < 2
                    or not isinstance(node.args[1], ast.Constant) or node.args[1].value != "ui"):
                continue
            executable = node.args[0]
            # uia's explicit executable override uses the same provisioned
            # WinApp binary. The historical resolver reads shutil.which(winapp).
            if isinstance(executable, ast.IfExp):
                assert (isinstance(executable.orelse, ast.Name) and executable.orelse.id == "executable"
                        and ast.unparse(executable.test) == "executable is None")
                executable = executable.body
            assert isinstance(executable, ast.Constant) and isinstance(executable.value, str)
            calls.append({"tool": executable.value, "source": name, "line": node.lineno})
    assert calls, "actual GUI call inventory is empty"
    return calls


def assert_gui_tools_provisioned(workflow, calls):
    providers = {"winapp": ("microsoft/setup-WinAppCli@07e45eaf0aaadc0334d061257805477991612ce6", "v0.7.0")}
    tools = {row["tool"] for row in calls}
    assert tools <= providers.keys(), "GUI tool has no reviewed provisioning"
    steps = workflow["jobs"]["completed_package_qa"]["steps"]
    native = next(i for i, step in enumerate(steps) if step.get("id") == "completed_qa")
    for tool in sorted(tools):
        action, version = providers[tool]
        selected = [(i, step) for i, step in enumerate(steps) if step.get("uses") == action]
        assert len(selected) == 1, "GUI tool must have exactly one pinned provisioning step"
        index, step = selected[0]
        assert index < native and "if" not in step, "GUI tool provisioning may not be late or skipped"
        assert step.get("with") == {"version": version}, "GUI tool version must match the original reviewed step"


def test_actual_gui_command_inventory_is_provisioned_before_completed_native_entry():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    calls = actual_gui_tool_calls()
    assert {row["tool"] for row in calls} == {"winapp"}
    assert {row["source"] for row in calls} >= {"cloud_windows_acceptance.py", "cloud_windows_historical_diagnostic.py"}
    assert_gui_tools_provisioned(workflow, calls)
    assert workflow["jobs"]["completed_package_qa"]["if"] is False


@pytest.mark.parametrize("fault", ["omit", "pin", "version", "late", "conditional", "new_tool"])
def test_gui_provisioning_contract_rejects_workflow_or_inventory_regression(fault):
    workflow = yaml.safe_load(WORKFLOW.read_text())
    calls = copy.deepcopy(actual_gui_tool_calls())
    steps = workflow["jobs"]["completed_package_qa"]["steps"]
    index = next(i for i, step in enumerate(steps) if step.get("uses", "").startswith("microsoft/setup-WinAppCli@"))
    if fault == "omit":
        steps.pop(index)
    elif fault == "pin":
        steps[index]["uses"] = "microsoft/setup-WinAppCli@unreviewed"
    elif fault == "version":
        steps[index]["with"]["version"] = "latest"
    elif fault == "late":
        steps.append(steps.pop(index))
    elif fault == "conditional":
        steps[index]["if"] = False
    elif fault == "new_tool":
        calls.append({"tool": "unprovisioned-gui-tool", "source": "synthetic-regression", "line": 1})
    with pytest.raises(AssertionError):
        assert_gui_tools_provisioned(workflow, calls)


def test_exact_4268_host_counterexample_is_repaired_without_profile_self_approval(host):
    original = ROOT / "tests/fixtures/qa-completed-entry/legacy-payload-host.py.txt"
    tree = ast.parse(original.read_text())
    function = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "payload_qa_host"
    )
    scope = dict(vars(assets))
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(original), "exec"), scope)
    with pytest.raises(assets.AcquisitionError, match="registered Signing QA branch"):
        scope["payload_qa_host"](host.source, host.env)
    before = host.path.read_bytes()
    REAL_HOST(host.source, host.env, True)
    assert host.path.read_bytes() == before


def test_challenge_records_actual_adapter_sid_and_never_authors_approval(host, monkeypatch):
    for key, value in host.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("FROZEN_QA_WORKFLOW_SHA", host.env["GITHUB_WORKFLOW_SHA"])
    monkeypatch.setenv("FROZEN_QA_REF", host.env["GITHUB_REF"])
    monkeypatch.setenv("OWNER_BATCH_SHA256", "a" * 64)
    monkeypatch.setattr(
        entry.cloud_dev,
        "check_source",
        lambda **pins: None if pins == host.source else pytest.fail("source drift"),
    )
    before = host.path.read_bytes()
    path = entry.challenge()
    value = json.loads(path.read_bytes())
    assert value["approval"] is False and value["qa_context"] == host.value["qa_context"]
    assert value["controller_source"] == host.source and len(path.read_bytes()) <= 4096
    assert host.path.read_bytes() == before
    with pytest.raises(RuntimeError):
        entry.challenge()


@pytest.mark.parametrize("combined", ["costflow-completed-qa"], indirect=True)
def test_actual_entry_cancellation_preserves_termination_and_negative_cleanup_receipt(wired):
    wired.change = "cancel_after_intake"
    with pytest.raises(KeyboardInterrupt, match="inert cancellation"):
        entry.main(["run"])
    raw = json.loads((wired.root / "reports/summary.json").read_bytes())
    assert raw["passed"] is False and raw["intake_cleanup"]["complete"] is True
    assert wired.outer_stores == []
    assert json.loads(entry.public_report().read_bytes())["passed"] is False


@pytest.mark.parametrize("combined", ["costflow-completed-qa"], indirect=True)
@pytest.mark.parametrize(
    "change",
    [
        "forged_pass",
        "unknown_stage",
        "false_qualification",
        "oversized",
        "duplicate",
        "counter_bool",
        "secret_extension",
    ],
)
def test_public_projection_bounds_types_and_cleanup_failure(wired, change):
    wired.change = "qa_delete"
    assert entry.main(["run"]) == 1
    path = wired.root / "reports/summary.json"
    value = json.loads(path.read_bytes())
    if change == "forged_pass":
        value["passed"] = True
    if change == "unknown_stage":
        value["stages"]["arbitrary"] = "passed"
    if change == "false_qualification":
        value["release_qualified"] = True
    if change == "counter_bool":
        value["qa_pack_calls"] = False
    if change == "secret_extension":
        value["unreviewed_text"] = "DO_NOT_UPLOAD"
        value["trust_cleanup"]["unreviewed_text"] = "DO_NOT_UPLOAD"
    path.write_text(json.dumps(value))
    if change == "oversized":
        path.write_bytes(b" " * 65537)
    if change == "duplicate":
        path.write_text('{"schema":"x","schema":"y"}')
    if change == "secret_extension":
        public = entry.public_report()
        assert b"DO_NOT_UPLOAD" not in public.read_bytes()
        assert json.loads(public.read_bytes())["passed"] is False
    else:
        with pytest.raises((RuntimeError, ValueError, KeyError)):
            entry.public_report()
        assert not (
            Path(os.environ["RUNNER_TEMP"]) / "costflow-completed-qa-public-summary.json"
        ).exists()
