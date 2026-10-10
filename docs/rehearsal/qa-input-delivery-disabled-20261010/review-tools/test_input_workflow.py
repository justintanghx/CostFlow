"""Only changed QA wiring and retained disabled/source boundaries; no Actions."""

import ast
import base64
import hashlib
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ACCEPTED = Path("/workspace/costflow-qa-exact-run-bridge-20261010/integration-e827/Signing-review")
QA_PATH = ".github/workflows/cloud-signing-prepared.yml"
CODE_PATH = "scripts/qa/exact-run/input_delivery.py"
BRIDGE_PATH = "scripts/qa/exact-run/exact_run_delivery.py"


def workflows():
    return (yaml.safe_load((ROOT / "Signing-review" / QA_PATH).read_bytes()),
            yaml.safe_load((ACCEPTED / QA_PATH).read_bytes()))


def test_job_remains_disabled_with_original_resource_permissions_and_unknown_pins():
    new, old = workflows()
    assert new["permissions"] == old["permissions"] == {}
    assert new["concurrency"] == old["concurrency"]
    job = new["jobs"]["completed_package_qa"]
    prior = old["jobs"]["completed_package_qa"]
    for key in ("if", "runs-on", "timeout-minutes", "permissions"):
        assert job[key] == prior[key]
    assert job["if"] is False
    for name in ("CURRENT_INPUT_SHA256", "DERIVED_PROFILE_SHA256", "EXPECTED_APPLICATION_COMMIT",
                 "EXPECTED_APPLICATION_TREE", "EXPECTED_APPLICATION_VERSION", "DERIVED_OWNER_RUN_ID",
                 "DERIVED_ARTIFACT_ID", "DERIVED_ARTIFACT_SHA256", "DERIVED_OWNER_STAGE_SHA",
                 "DERIVED_OWNER_STAGE_TREE", "DERIVED_OWNER_STAGE_REF", "DERIVED_OWNER_WORKFLOW_SHA256"):
        assert job["env"][name] == ""
    assert (ROOT / "Signing-review" / BRIDGE_PATH).read_bytes() == (ACCEPTED / BRIDGE_PATH).read_bytes()
    assert hashlib.sha256((ACCEPTED / BRIDGE_PATH).read_bytes()).hexdigest() == (
        "df9b790588ea32c33bf2695471e143d1cbc3a7143ff1df0618eb43f4068c6c8a")


def test_input_preparation_finishes_before_clock_challenge_upload_and_exact_run_delivery():
    new, _ = workflows()
    steps = new["jobs"]["completed_package_qa"]["steps"]
    ordered = ["bridge_prepare", "qa_input_delivery", "clock", "challenge", "upload",
               "exact_run_delivery", "qa_input_approval_check", "acquire_inputs", "completed_qa"]
    indexes = []
    for name in ordered:
        index = next(i for i, step in enumerate(steps)
                     if step.get("id") == name
                     or (name == "clock" and step.get("name", "").startswith("Retain original"))
                     or (name == "challenge" and step.get("name", "").startswith("Read-only runtime"))
                     or (name == "upload" and "challenge" in step.get("with", {}).get("name", "")))
        indexes.append(index)
    assert indexes == sorted(indexes) and len(set(indexes)) == len(indexes)
    for identifier, mode, output in (("qa_input_delivery", "prepare", "delivered"),
                                   ("qa_input_approval_check", "verify", "verified")):
        step = next(s for s in steps if s.get("id") == identifier)
        assert step["continue-on-error"] is False
        assert f"$script {mode} --controller-root $source --bridge $bridge --apply" in step["run"]
        assert step["run"].index("if ($LASTEXITCODE -ne 0)") < step["run"].index(output + "=true")
    assert all("UtcNow" not in s.get("run", "") for s in steps[indexes[3]:])


def condition(expression, outcomes, outputs):
    # Evaluate the actual workflow predicate with controlled portable states.
    expression = expression.replace("success()", "True").replace("always()", "True")
    expression = re.sub(r"steps\.([a-z_]+)\.outcome", lambda m: repr(outcomes[m[1]]), expression)
    expression = re.sub(r"steps\.([a-z_]+)\.outputs\.([a-z_]+)",
                        lambda m: repr(outputs.get((m[1], m[2]), "")), expression)
    expression = expression.replace("&&", " and ").replace("||", " or ")
    return eval(expression, {"__builtins__": {}}, {})


@pytest.mark.parametrize("failed", ["qa_input_delivery", "exact_run_delivery", "qa_input_approval_check"])
@pytest.mark.parametrize("outcome", ["failure", "cancelled", "skipped", "timed_out"])
def test_failed_prerequisite_with_leftover_outputs_never_admits_downstream(failed, outcome):
    new, _ = workflows()
    outcomes = {key: "success" for key in ("qa_input_delivery", "exact_run_delivery",
                                           "qa_input_approval_check", "acquire_inputs", "safe_report")}
    outputs = {("qa_input_delivery", "delivered"): "true", ("exact_run_delivery", "delivered"): "true",
               ("qa_input_approval_check", "verified"): "true", ("safe_report", "upload"): "true"}
    steps = new["jobs"]["completed_package_qa"]["steps"]
    start = next(i for i, s in enumerate(steps) if s.get("id") == "acquire_inputs")
    for step in steps[start:]:
        assert condition(step["if"], outcomes, outputs)
        changed = {**outcomes, failed: outcome}
        assert not condition(step["if"], changed, outputs)
        missing_output = dict(outputs)
        missing_output.pop((failed, "verified" if failed == "qa_input_approval_check" else "delivered"))
        assert not condition(step["if"], outcomes, missing_output)


def test_original_native_acquire_report_cleanup_and_admission_bodies_are_unchanged():
    new, old = workflows()
    steps = new["jobs"]["completed_package_qa"]["steps"]
    prior = old["jobs"]["completed_package_qa"]["steps"]
    for step in prior:
        if step.get("id") == "bridge_prepare":
            continue
        match = next(s for s in steps if s.get("name") == step.get("name")
                     and s.get("uses") == step.get("uses"))
        for key in ("run", "uses", "with", "env", "working-directory"):
            assert match.get(key) == step.get(key)
    assert all(not s.get("continue-on-error", False) for s in steps)


def test_embedded_helper_is_exact_reviewed_bytes_and_raw_inputs_are_env_only():
    new, _ = workflows()
    steps = new["jobs"]["completed_package_qa"]["steps"]
    prepare = next(s for s in steps if s.get("id") == "bridge_prepare")
    tree = ast.parse(prepare["run"])
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute) and node.func.attr == "b64decode"]
    assert len(calls) == 2
    embedded = base64.b64decode(calls[1].args[0].value, validate=True)
    assert embedded == (ROOT / "Signing-review" / CODE_PATH).read_bytes()
    assert hashlib.sha256(embedded).hexdigest() in prepare["run"]
    step = next(s for s in steps if s.get("id") == "qa_input_delivery")
    assert step["env"] == {"CURRENT_INPUT_BASE64": "${{ inputs.current_input_base64 }}",
                           "DERIVED_PROFILE_BASE64": "${{ inputs.derived_profile_base64 }}"}
    assert "${{" not in step["run"] and "GITHUB_ENV" not in step["run"]
