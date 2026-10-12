"""Focused Actions step-schema checks; no protocol, network or native execution."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent / "candidate/.github/workflows"
STEP_KEYS = {"id", "name", "if", "uses", "run", "working-directory", "shell", "with",
             "env", "continue-on-error", "timeout-minutes"}


@pytest.mark.parametrize("name", ["cloud-qa-exact-run-approval-owner.disabled.yml", "cloud-signing-prepared.yml"])
def test_generated_workflow_steps_only_use_supported_actions_keys(name):
    workflow = yaml.safe_load((ROOT / name).read_text())
    for job in workflow["jobs"].values():
        assert job["if"] is False
        for step in job["steps"]:
            assert isinstance(step, dict)
            assert set(step) <= STEP_KEYS, (name, step.get("name"), set(step) - STEP_KEYS)
            assert ("run" in step) != ("uses" in step)
            assert isinstance(step.get("env", {}), dict)


def test_issuer_original_approval_environment_values_remain_in_env():
    workflow = yaml.safe_load((ROOT / "cloud-qa-exact-run-approval-owner.disabled.yml").read_text())
    job = workflow["jobs"]["exact_run_approvals"]
    step = next(s for s in job["steps"] if s.get("name", "").startswith("Select prior grant"))
    assert step["env"]["OWNER_AUTHORIZATION_SHA256"] == "${{ inputs.owner_authorization_sha256 }}"
    assert step["env"]["QA_APPROVAL_JSON"] == "${{ inputs.qa_approval_json }}"
    assert step["env"]["OUTER_APPROVAL_JSON"] == "${{ inputs.outer_approval_json }}"
    assert job["env"]["OWNER_AUTHORIZATION_SHA256"] == "${{ inputs.owner_authorization_sha256 }}"
    assert all(job["env"][key] == "" for key in ("QA_APPROVAL_SHA256", "OUTER_APPROVAL_SHA256"))
    assert not {"OWNER_AUTHORIZATION_SHA256", "QA_APPROVAL_SHA256", "OUTER_APPROVAL_SHA256"} & step.keys()
