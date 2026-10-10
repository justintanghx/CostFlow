"""Focused exact-base workflow contracts; no Actions, credentials or native run."""

import ast
import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "integration-e827"
SIGNING = OUT / "Signing-review"
CONTROLLER = Path("/workspace/CostFlow-CI-integration-20261008")
QA_PATH = ".github/workflows/cloud-signing-prepared.yml"
ISSUER_PATH = ".github/workflows/cloud-qa-exact-run-approval-owner.disabled.yml"
CODE_PATH = "scripts/qa/exact-run/exact_run_delivery.py"
PIN_PATH = "scripts/qa/exact-run/issuer-pin.disabled.json"
AUTH_PATH = "scripts/qa/exact-run/owner-delivery-authorization.disabled.json"
DELIVERY_GATE = "steps.exact_run_delivery.outcome == 'success' && steps.exact_run_delivery.outputs.delivered == 'true'"
spec = importlib.util.spec_from_file_location("integrated_exact_run", SIGNING / CODE_PATH)
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


def workflows():
    return yaml.safe_load((SIGNING / QA_PATH).read_text()), yaml.safe_load(
        (SIGNING / ISSUER_PATH).read_text()
    )


def step_named(steps, name):
    return next(s for s in steps if s.get("name") == name)


def test_cumulative_patches_apply_to_exact_e827_bytes_and_supply_all_new_files(tmp_path):
    base = (OUT / "source-e827" / QA_PATH).read_bytes()
    assert len(base) == 19498
    assert bridge.digest(base) == "60420f310742427f9307afe0d758fad8c75c3f8985429539e09e9a4ed2d4734c"
    path = tmp_path / QA_PATH
    path.parent.mkdir(parents=True)
    path.write_bytes(base)
    for index, name in enumerate(
        ("01-accepted-completed-package-winapp.patch", "02-exact-run-bridge-integration.patch")
    ):
        patch = OUT / "patches" / name
        for check in (True, False):
            cmd = ["git", "-C", str(tmp_path), "apply", "--whitespace=error-all"]
            if check:
                cmd.append("--check")
            result = subprocess.run([*cmd, str(patch)], capture_output=True, timeout=10)
            assert result.returncode == 0, result.stderr
        if index == 0:
            assert (
                bridge.digest(path.read_bytes())
                == "d946c52a5a726374a67b617a90f1a6a390e4b9ca0d2c75d70062be83dc69618c"
            )
    manifest = json.loads((OUT / "actual-source-manifest.json").read_bytes())
    for name, value in manifest["integrated_files"].items():
        raw = (tmp_path / name).read_bytes()
        assert raw == (SIGNING / name).read_bytes()
        assert len(raw) == value["bytes"] and bridge.digest(raw) == value["sha256"]


def test_integrated_jobs_stay_literally_disabled_and_read_only():
    qa, issuer = workflows()
    assert qa["permissions"] == issuer["permissions"] == {}
    assert set(qa["jobs"]) == {"completed_package_qa"}
    assert set(issuer["jobs"]) == {"exact_run_approvals"}
    for workflow in (qa, issuer):
        job = next(iter(workflow["jobs"].values()))
        assert job["if"] is False and job["permissions"] == {"actions": "read"}
        assert "strategy" not in job and "environment" not in job
        assert not any(step.get("continue-on-error", False) for step in job["steps"])
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[A-Za-z0-9_/-]+@[0-9a-f]{40}", step["uses"])
            if step.get("uses", "").startswith("actions/upload-artifact@"):
                assert step["with"]["retention-days"] == 1
    assert qa["jobs"]["completed_package_qa"]["timeout-minutes"] == 20
    assert issuer["jobs"]["exact_run_approvals"]["timeout-minutes"] == 1
    assert issuer["jobs"]["exact_run_approvals"]["steps"][0]["run"].startswith("exit 1")
    assert not qa["concurrency"]["cancel-in-progress"]


def test_retained_clock_precedes_challenge_creation_upload_and_every_receiver_call():
    qa, _ = workflows()
    steps = qa["jobs"]["completed_package_qa"]["steps"]
    positions = {
        key: next(i for i, s in enumerate(steps) if predicate(s))
        for key, predicate in {
            "clock": lambda s: s.get("name", "").startswith(
                "Retain original challenge clock BEFORE"
            ),
            "challenge": lambda s: s.get("name", "").startswith("Read-only runtime challenge"),
            "upload": lambda s: "challenge" in s.get("with", {}).get("name", ""),
            "bootstrap": lambda s: s.get("id") == "bridge_prepare",
            "delivery": lambda s: s.get("id") == "exact_run_delivery",
            "acquire": lambda s: s.get("id") == "acquire_inputs",
            "run": lambda s: s.get("id") == "completed_qa",
        }.items()
    }
    assert list(positions.values()) == sorted(positions.values())
    clock = steps[positions["clock"]]["run"]
    assert "if ($env:COSTFLOW_QA_CHALLENGE_STARTED_UTC)" in clock
    assert "UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.ffffffZ')" in clock
    assert "ToString('o')" not in steps[0]["run"]
    assert "BATCH_STARTED_UTC=" in steps[0]["run"]
    assert all("UtcNow" not in s.get("run", "") for s in steps[positions["challenge"] :])


@pytest.mark.parametrize("outcome", ["failure", "cancelled", "skipped", "timed_out"])
@pytest.mark.parametrize("leftover", ["readiness", "partial_environment_hashes", "both"])
def test_failed_delivery_cannot_authorize_any_downstream_consumer(outcome, leftover):
    qa, _ = workflows()
    steps = qa["jobs"]["completed_package_qa"]["steps"]
    delivery = next(s for s in steps if s.get("id") == "exact_run_delivery")
    assert delivery["continue-on-error"] is False
    assert "if ($LASTEXITCODE -ne 0) { throw" in delivery["run"]
    assert delivery["run"].index("if ($LASTEXITCODE -ne 0)") < delivery["run"].index(
        "delivered=true"
    )
    assert outcome != "success" and leftover
    after = steps[steps.index(delivery) + 1 :]
    assert len(after) == 4
    for step in after:
        condition = step["if"]
        assert DELIVERY_GATE in condition
        assert "ready.json" not in condition and "APPROVAL_SHA256" not in condition
    assert next(s for s in after if s.get("id") == "completed_qa")["if"].endswith(
        "steps.acquire_inputs.outcome == 'success'"
    )


def test_original_consumer_and_cleanup_paths_are_unchanged_no_repack():
    qa, _ = workflows()
    old = yaml.safe_load((OUT / "source-accepted" / QA_PATH).read_bytes())
    steps = qa["jobs"]["completed_package_qa"]["steps"]
    prior = old["jobs"]["completed_package_qa"]["steps"]
    for name in (
        "Read-only runtime challenge; no approval or trust mutation",
        "Exact current-source immutable read phase",
        "Existing completed-package intake and signed outer continuation",
        "Select only the bounded completed-package public projection",
    ):
        assert step_named(steps, name)["run"] == step_named(prior, name)["run"]
    assert (
        "scripts.cloud_completed_qa_entry run"
        in step_named(steps, "Existing completed-package intake and signed outer continuation")[
            "run"
        ]
    )
    assert not re.search(
        r"(?:velopack|vpk)\s+pack|\.py\s+.*--pack", (SIGNING / QA_PATH).read_text(), re.I
    )
    winapp = next(s for s in steps if s.get("uses", "").startswith("microsoft/setup-WinAppCli@"))
    assert winapp == next(
        s for s in prior if s.get("uses", "").startswith("microsoft/setup-WinAppCli@")
    )
    assert winapp["with"]["version"] == "v0.7.0"


def test_every_embedded_code_input_has_exact_supplied_source_bytes():
    qa, issuer = workflows()
    code = (SIGNING / CODE_PATH).read_bytes()
    assert bridge.digest(code) == "df9b790588ea32c33bf2695471e143d1cbc3a7143ff1df0618eb43f4068c6c8a"
    job = qa["jobs"]["completed_package_qa"]
    bootstrap = next(s for s in job["steps"] if s.get("id") == "bridge_prepare")
    owner_bootstrap = issuer["jobs"]["exact_run_approvals"]["steps"][4]
    for step in (bootstrap, owner_bootstrap):
        blob = re.search(r'base64\.b64decode\("([A-Za-z0-9+/=]+)"', step["run"])[1]
        assert base64.b64decode(blob, validate=True) == code
        assert bridge.digest(code) in step["run"]
    admission = base64.b64decode(
        re.search(r"FromBase64String\('([^']+)'\)", job["steps"][0]["run"])[1]
    )
    assert admission == (CONTROLLER / "scripts/cloud_shipping_admission.py").read_bytes()


def test_pending_installed_pins_and_owner_examples_reject_without_external_io():
    qa, issuer = workflows()
    env = qa["jobs"]["completed_package_qa"]["env"]
    assert env["FROZEN_SOURCE_SHA"] == bridge.CONTROLLER["commit"]
    assert env["FROZEN_SOURCE_TREE"] == bridge.CONTROLLER["tree"]
    for name in (
        "FROZEN_QA_REF",
        "CURRENT_INPUT_SHA256",
        "EXPECTED_APPLICATION_COMMIT",
        "EXPECTED_APPLICATION_TREE",
        "EXPECTED_APPLICATION_VERSION",
        "DERIVED_PROFILE_SHA256",
        "DERIVED_OWNER_RUN_ID",
        "DERIVED_ARTIFACT_ID",
        "DERIVED_ARTIFACT_SHA256",
        "ISSUER_PIN_SHA256",
    ):
        assert env[name] == ""
    pin_raw = (SIGNING / PIN_PATH).read_bytes()
    with pytest.raises(bridge.Rejected):
        bridge.configuration(
            pin_raw, bridge.digest(pin_raw), bridge.digest((SIGNING / CODE_PATH).read_bytes())
        )
    auth_raw = (SIGNING / AUTH_PATH).read_bytes()
    assert json.loads(auth_raw)["delivery_approved"] is False
    with pytest.raises(bridge.Rejected):
        bridge.authorization(
            auth_raw, bridge.digest((SIGNING / CODE_PATH).read_bytes()), datetime.now(UTC)
        )
    for workflow in (qa, issuer):
        admission = next(
            s
            for s in next(iter(workflow["jobs"].values()))["steps"]
            if "COSTFLOW_ADMISSION_POLICY_JSON" in s.get("env", {})
        )
        assert admission["env"]["COSTFLOW_ADMISSION_POLICY_JSON"] == ""


def test_controller_archive_supplies_every_exact_git_blob_and_required_tool_input():
    manifest = json.loads((OUT / "actual-source-manifest.json").read_bytes())
    raw = subprocess.check_output(
        ["git", "-C", str(CONTROLLER), "ls-tree", "-rz", manifest["controller"]["commit"]],
        text=True,
    )
    expected = {
        name: meta.split()[2]
        for line in raw.split("\0")
        if line
        for meta, name in [line.split("\t", 1)]
    }
    archive_path = OUT / manifest["controller"]["archive"]
    assert bridge.digest(archive_path.read_bytes()) == manifest["controller"]["archive_sha256"]
    with tarfile.open(archive_path, "r:gz") as archive:
        entries = {
            m.name.removeprefix("CostFlow-71a3d52c/"): m for m in archive.getmembers() if m.isfile()
        }
        assert set(entries) == set(expected)
        for name, member in entries.items():
            raw = archive.extractfile(member).read()
            git_blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
            assert git_blob == expected[name]
        for name in (
            "scripts/cloud_dev.py",
            "scripts/cloud_completed_qa_entry.py",
            "scripts/cloud_release_assets.py",
            "scripts/cloud_windows_acceptance.py",
            "scripts/cloud_windows_outer_acceptance.py",
            "scripts/cloud_qa_verification_trust.py",
            "scripts/cloud_shipping_admission.py",
            "requirements/cloud-dev.lock",
            "requirements/cloud-locks.json",
            "scripts/cloud_qa_verification_approval.disabled.json",
            "scripts/cloud_windows_outer_approval.disabled.json",
            "scripts/cloud_derived_package_policy.disabled.json",
        ):
            assert name in entries
        assert not any(".git/" in name for name in entries)


def test_integrated_actual_powershell_and_python_blocks_parse_offline(tmp_path):
    qa, issuer = workflows()
    paths = []
    for label, workflow in (("qa", qa), ("issuer", issuer)):
        job = next(iter(workflow["jobs"].values()))
        for index, step in enumerate(job["steps"]):
            if "run" not in step:
                continue
            shell = step.get("shell", job.get("defaults", {}).get("run", {}).get("shell", "bash"))
            if shell == "python":
                ast.parse(step["run"])
            elif shell == "pwsh":
                path = tmp_path / f"{label}-{index}.ps1"
                path.write_text(step["run"])
                paths.append(str(path))
    executable = "/tmp/costflow-powershell-7.5.4.ycmfzxxf/bin/pwsh"
    assert Path(executable).is_file(), "Previously provisioned portable parser unavailable"
    script = (
        "$items = '"
        + json.dumps(paths).replace("'", "''")
        + "' | ConvertFrom-Json; foreach ($p in $items) { $t=$null; $e=$null; $null=[Management.Automation.Language.Parser]::ParseFile($p,[ref]$t,[ref]$e); if ($e.Count) { $e | ConvertTo-Json -Compress; exit 1 } }; exit 0"
    )
    result = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-Command", script],
        env=dict(
            os.environ,
            XDG_CACHE_HOME=str(tmp_path / "cache"),
            XDG_CONFIG_HOME=str(tmp_path / "config"),
            XDG_DATA_HOME=str(tmp_path / "data"),
        ),
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_bridge_bootstrap_from_integrated_workflow_retains_actual_code_and_rejects_pending_pin(
    tmp_path,
):
    qa, _ = workflows()
    step = next(
        s for s in qa["jobs"]["completed_package_qa"]["steps"] if s.get("id") == "bridge_prepare"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", step["run"]],
        env=dict(os.environ, RUNNER_TEMP=str(tmp_path), **step["env"]),
        capture_output=True,
        timeout=3,
    )
    assert result.returncode != 0
    assert (tmp_path / "costflow-exact-run-bridge.py").read_bytes() == (
        SIGNING / CODE_PATH
    ).read_bytes()
    assert not (tmp_path / "costflow-exact-run-delivery/ready.json").exists()
    assert not (tmp_path / "costflow-qa-exact-run-receiver/issuer-pin.json").exists()
