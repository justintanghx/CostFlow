"""Actual PowerShell diagnostics with synthetic PFX and bounded public evidence."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from scripts.fixed_signing_runtime import cloud_signing_diagnostics as diag
from tests.test_cloud_signing_trust import receipt as root_receipt

ROOT = Path(__file__).resolve().parents[1]
MARKERS = ("SYNTHETIC_PRIVATE_MARKER_7c24", "SYNTHETIC_PASSWORD_MARKER_22f1")


@pytest.fixture(scope="module")
def private_rows(tmp_path_factory):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell 7 required for synthetic PFX and real diagnostic bodies")
    env = os.environ.copy()
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD", "GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(name, None)
    scratch = tmp_path_factory.mktemp("private-diagnostics")
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(scratch / child)
    result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
        str(ROOT / "tests/fixed_signing_private_diagnostics.ps1"), "-Helper", str(ROOT / "scripts/fixed_signing_runtime/Invoke-PreparedSigning.ps1"),
        "-Scratch", str(scratch)],
        env=env, capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(marker not in result.stdout + result.stderr for marker in MARKERS)
    return json.loads(result.stdout)


@pytest.mark.parametrize(("case", "operation", "code"), [
    ("valid_pfx_missing_chain", "publisher-chain-build", "NATIVE_CHAIN_BUILD_REJECTED"),
    ("missing_handoff", "private-handoff", "PRIVATE_HANDOFF_UNAVAILABLE"),
    ("oversized_handoff", "private-handoff", "PRIVATE_HANDOFF_UNAVAILABLE"),
    ("bad_base64", "pfx-base64", "PFX_BASE64_REJECTED"),
    ("byte_mismatch", "pfx-binding", "PFX_BINDING_REJECTED"),
    ("hash_mismatch", "pfx-binding", "PFX_BINDING_REJECTED"),
    ("invalid_pfx", "pfx-import", "PFX_IMPORT_REJECTED"),
    ("import_exception", "pfx-import", "PFX_IMPORT_REJECTED"),
    ("no_private_key", "pfx-collection", "PFX_LEAF_ONLY_PRIVATE_KEY_REQUIRED"),
    ("multiple_certificates", "pfx-collection", "PFX_LEAF_ONLY_PRIVATE_KEY_REQUIRED"),
    ("leaf_identity", "leaf-identity", "LEAF_IDENTITY_REJECTED"),
    ("leaf_name", "leaf-name", "LEAF_NAME_REJECTED"),
    ("leaf_constraints", "leaf-constraints", "LEAF_CONSTRAINTS_REJECTED"),
    ("leaf_eku", "leaf-eku", "LEAF_EKU_REJECTED"),
    ("leaf_validity", "leaf-validity", "LEAF_VALIDITY_REJECTED"),
    ("provider_difference", "rsa-provider", "RSA_PROVIDER_REJECTED"),
    ("rsa_sign_failure", "rsa-sign-proof", "RSA_SIGN_PROOF_REJECTED"),
    ("rsa_verify_failure", "rsa-verify-proof", "RSA_VERIFY_PROOF_REJECTED"),
])
def test_real_private_checks_expose_fixed_reason_without_private_values(private_rows, case, operation, code):
    row = private_rows[case]
    assert row["succeeded"] is False
    assert row["primary"]["stage"] == "private-validation"
    assert row["primary"]["operation"] == operation and row["primary"]["reject_code"] == code
    assert row["primary"]["exception_type"] in diag.EXCEPTIONS
    assert row["private_buffers_cleared"] is row["alias_cleared"] is True
    assert row["cleanup"] == []


def test_actual_synthetic_rsa_proof_and_early_cleanup_preserve_first_failure(private_rows):
    assert private_rows["rsa_proof_valid"]["succeeded"] is True
    assert private_rows["rsa_proof_valid"]["primary"] is None
    row = private_rows["first_failure_cleanup"]
    assert row["primary"] == {"stage": "private-validation", "operation": "pfx-import",
                              "reject_code": "PFX_IMPORT_REJECTED", "exception_type": "CryptographicException"}
    assert row["cleanup"] == [{"operation": "rsa-dispose", "reject_code": "OBJECT_DISPOSE_FAILED",
                                "exception_type": "InvalidOperationException"}]
    assert row["private_buffers_cleared"] is row["alias_cleared"] is True


@pytest.mark.parametrize(("case", "operation", "code"), [
    ("buffer_clear_failure", "pfx-buffer-clear", "PRIVATE_BUFFER_CLEAR_FAILED"),
    ("result_write_failure", "result-write", "RESULT_WRITE_FAILED"),
])
def test_real_finally_continues_after_buffer_or_receipt_failure(private_rows, case, operation, code):
    row = private_rows[case]
    assert row["primary"]["reject_code"] == "PFX_IMPORT_REJECTED"
    assert row["cleanup"][0]["operation"] == operation and row["cleanup"][0]["reject_code"] == code
    assert row["private_buffers_cleared"] is True
    if case == "result_write_failure":
        assert row["result_preserved"] is row["diagnostic_saved"] is True
    assert private_rows["cleanup_bound"] == {"count": 16, "truncated": True, "types": ["OtherException"]}


def public_private():
    return {"schema": "costflow.signing_private_diagnostic.v1", "primary_failure": {
        "stage": "private-validation", "operation": "pfx-import", "reject_code": "PFX_IMPORT_REJECTED",
        "exception_type": "CryptographicException"}, "cleanup_errors": [], "cleanup_errors_truncated": False}


def write_inputs(tmp_path):
    signing = tmp_path / "costflow-prepared-signing"
    signing.mkdir()
    (signing / "diagnostic.json").write_text(json.dumps(public_private()))
    flags = dict.fromkeys(diag.KEY_FLAGS, False)
    flags.update(mutation_outcome_known=True, buffer_clear_attempted=True, secret_references_released=True)
    codes = dict.fromkeys(diag.NATIVE_CODES)
    codes["ExceptionOperations"] = []
    native = {"schema": "costflow.internal_test_signing_result.v1", "stage": "private-validation", "succeeded": False,
              "native_codes": codes, "cleanup": flags, "attempts": []}
    (signing / "result.json").write_text(json.dumps(native))
    partial = {name: root_receipt()[name] for name in (*diag.ROOT_FLAGS, "native_codes", "core_exit_code")}
    partial.update(passed=False, core_exit_code=2)
    root = root_receipt()
    root.update(passed=False, cleanup_confirmed=False, mutation_known=False, introduced_absent=False,
                baseline_preserved=False, store_closed=False, created=False, core_exit_code=2)
    (tmp_path / "costflow-root-result.json").write_text(json.dumps(root))
    directory = tmp_path / "costflow-root-diagnostics"
    directory.mkdir()
    (directory / "supervisor.json").write_text(json.dumps({"schema": "costflow.public_root_supervisor_result.v1",
        "native_receipt_before_override": partial, "ignored_private_field": MARKERS[0]}))
    return signing, directory


def test_root_cleanup_before_override_survives_failed_signer_without_qualification(tmp_path):
    write_inputs(tmp_path)
    value = diag.build(tmp_path)
    assert value["native_result"]["value"]["stage"] == "private-validation"
    assert value["native_receipt_before_override"]["value"]["cleanup_confirmed"] is True
    assert value["native_receipt_before_override"]["value"]["passed"] is False
    assert value["root_final"]["value"]["cleanup_confirmed"] is False
    assert value["authenticated"] is value["release_qualified"] is value["promotion_allowed"] is False
    archive, raw = diag.write_packet(tmp_path, value)
    assert len(raw) <= diag.JSON_CAP and archive.stat().st_size <= diag.ZIP_CAP
    assert all(marker.encode() not in raw + archive.read_bytes() for marker in MARKERS)
    with zipfile.ZipFile(archive) as z:
        assert z.namelist() == ["diagnostic.json"] and z.read("diagnostic.json") == raw


@pytest.mark.parametrize("code", [-1073741819, 256, -(2**31), 2**31 - 1])
def test_windows_signed_process_exit_code_retains_independent_root_cleanup(tmp_path, code):
    _, directory = write_inputs(tmp_path)
    for path in (tmp_path / "costflow-root-result.json", directory / "supervisor.json"):
        value = json.loads(path.read_text())
        target = value["native_receipt_before_override"] if "native_receipt_before_override" in value else value
        target["core_exit_code"] = code
        path.write_text(json.dumps(value))
    value = diag.build(tmp_path)
    assert value["root_final"]["value"]["core_exit_code"] == code
    assert value["native_receipt_before_override"]["value"]["core_exit_code"] == code
    assert value["native_receipt_before_override"]["value"]["cleanup_confirmed"] is True
    assert value["promotion_allowed"] is False


@pytest.mark.parametrize("code", [True, -(2**31) - 1, 2**31, "2"])
def test_non_native_exit_types_and_out_of_range_values_are_rejected(code):
    value = {name: root_receipt()[name] for name in (*diag.ROOT_FLAGS, "native_codes", "core_exit_code")}
    value["core_exit_code"] = code
    with pytest.raises(ValueError):
        diag.root_partial(value)


@pytest.mark.parametrize("field", ["operation", "reject_code", "exception_type", "stage", "Message", "ErrorRecord", "environment"])
def test_unknown_error_fields_or_private_labels_are_rejected_without_echo(tmp_path, field):
    signing, _ = write_inputs(tmp_path)
    value = public_private()
    value["primary_failure"][field] = MARKERS[0]
    (signing / "diagnostic.json").write_text(json.dumps(value))
    result = diag.build(tmp_path)
    assert result["private_validation"] == {"status": "invalid", "value": None}
    assert MARKERS[0] not in json.dumps(result)


@pytest.mark.parametrize("mode", ["oversized", "bad_utf8", "deep_json", "symlink", "wrong_boolean", "wrong_native_code"])
def test_hostile_or_damaged_receipts_cannot_expand_diagnostic_packet(tmp_path, mode):
    signing, directory = write_inputs(tmp_path)
    path = signing / "diagnostic.json"
    if mode == "oversized":
        path.write_bytes(MARKERS[0].encode() * 8192)
    elif mode == "bad_utf8":
        path.write_bytes(b"\xff" + MARKERS[0].encode())
    elif mode == "deep_json":
        path.write_text("[" * 2000 + "0" + "]" * 2000)
    elif mode == "symlink":
        other = tmp_path / "private-marker"
        other.write_text(MARKERS[0])
        path.unlink()
        path.symlink_to(other)
    else:
        path = directory / "supervisor.json"
        value = json.loads(path.read_text())
        if mode == "wrong_boolean":
            value["native_receipt_before_override"]["cleanup_confirmed"] = 1
        else:
            value["native_receipt_before_override"]["native_codes"]["delete_error"] = MARKERS[0]
        path.write_text(json.dumps(value))
    value = diag.build(tmp_path)
    section = "private_validation" if mode not in {"wrong_boolean", "wrong_native_code"} else "native_receipt_before_override"
    assert value[section] == {"status": "invalid", "value": None}
    assert all(marker not in json.dumps(value) for marker in MARKERS)


def test_missing_and_colliding_output_never_overwrite_or_echo(tmp_path):
    value = diag.build(tmp_path)
    assert all(value[name]["status"] == "missing" for name in (
        "private_validation", "native_result", "root_final", "native_receipt_before_override"))
    existing = tmp_path / "costflow-signing-diagnostic.zip"
    existing.write_bytes(MARKERS[0].encode())
    env = os.environ.copy()
    env.pop("GITHUB_OUTPUT", None)
    result = subprocess.run([sys.executable, str(ROOT / "scripts/fixed_signing_runtime/cloud_signing_diagnostics.py"),
        "--runner-temp", str(tmp_path)], env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 2 and existing.read_bytes() == MARKERS[0].encode()
    assert all(marker not in result.stdout + result.stderr for marker in MARKERS)
    assert json.loads(result.stdout)["reject_code"] == "PUBLIC_DIAGNOSTIC_WRITE_FAILED"


def test_fixed_cleanup_count_and_workflow_always_safe_source_scope(tmp_path):
    value = public_private()
    value["cleanup_errors"] = [{"operation": "rsa-dispose", "reject_code": "OBJECT_DISPOSE_FAILED",
                                "exception_type": "OtherException"}] * 17
    with pytest.raises(ValueError):
        diag.private_diagnostic(value)
    workflow = yaml.safe_load((ROOT / ".github/workflows/cloud-signing-fixed.yml").read_text())
    job = workflow["jobs"]["sign"]
    assert job["if"].startswith("false &&") and job["timeout-minutes"] == 30
    steps = job["steps"]
    safe = next(step for step in steps if step.get("id") == "diagnostics")
    assert safe["if"] == "always()" and "secrets." not in json.dumps(safe)
    assert safe["working-directory"] == "${{ github.workspace }}"
    assert "cloud_signing_diagnostics.py" in safe["run"] and "Get-Content" not in safe["run"]
    upload = steps[-1]
    assert upload["if"] == "always() && steps.diagnostics.outputs.ready == 'true' && (failure() || cancelled())"
    assert upload["with"]["path"].splitlines() == [
        "${{ runner.temp }}/costflow-signing-diagnostic.zip",
        "${{ runner.temp }}/costflow-fixed-request-rejection.json",
        "${{ runner.temp }}/costflow-signing-diagnostic-failure.json",
    ]
    assert upload["with"]["retention-days"] == 1 and upload["with"]["compression-level"] == 0


def test_actual_always_step_emits_fixed_failure_without_checkout_directory(tmp_path):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell 7 required for actual missing-checkout always step")
    workflow = yaml.safe_load((ROOT / ".github/workflows/cloud-signing-fixed.yml").read_text())
    block = next(step["run"] for step in workflow["jobs"]["sign"]["steps"] if step.get("id") == "diagnostics")
    script = tmp_path / "always-public.ps1"
    script.write_text("$ErrorActionPreference='Stop'\n" + block)
    env = os.environ.copy()
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD", "GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(name, None)
    env.update(GITHUB_WORKSPACE=str(tmp_path), RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(tmp_path / "outputs"))
    result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script)],
                            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 2 and (tmp_path / "outputs").read_text().strip() == "ready=true"
    retained = tmp_path / "costflow-signing-diagnostic-failure.json"
    assert 0 < retained.stat().st_size <= 8192
    assert json.loads(retained.read_bytes()) == json.loads(result.stdout)
    assert json.loads(retained.read_bytes())["release_qualified"] is False
    assert json.loads(result.stdout) == {"schema": "costflow.signing_failure_evidence_unavailable.v1",
        "reject_code": "TRUSTED_DIAGNOSTIC_SOURCE_UNAVAILABLE", "promotion_allowed": False,
        "release_qualified": False, "automatic_retry": False}
    assert result.stderr == "" and not (tmp_path / "signing-code").exists()


def test_native_result_null_object_is_distinct_from_all_null_status_fields(tmp_path):
    signing, _ = write_inputs(tmp_path)
    good = diag.build(tmp_path)["native_result"]
    assert good["status"] == "available" and good["value"]["native_codes"]["Create"] is None
    path = signing / "result.json"
    value = json.loads(path.read_text())
    value["native_codes"] = None
    path.write_text(json.dumps(value))
    assert diag.build(tmp_path)["native_result"] == {"status": "invalid", "value": None}
