"""Execute final fixed chunk and reconstruction steps offline, with no child process."""

import ast
import base64
import hashlib
import socket
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent
WORKFLOWS = ROOT / "candidate/.github/workflows"
BRIDGE = ROOT / "candidate/scripts/qa/exact-run/exact_run_delivery.py"
SUPPLIER = ROOT / "candidate/scripts/qa/exact-run/input_delivery.py"
KEYS = {"id", "name", "if", "uses", "run", "working-directory", "shell", "with",
        "env", "continue-on-error", "timeout-minutes"}


@pytest.fixture(autouse=True)
def no_effects(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("No API, subprocess or native work")
    monkeypatch.setattr(socket, "socket", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(subprocess, "run", denied)
    monkeypatch.setattr(subprocess, "Popen", denied)


def assembled(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def setup(monkeypatch, root, platform):
    for key, value in {"RUNNER_TEMP": str(root), "RUNNER_OS": platform,
                       "QA_PYTHON": "/inert/python", "GITHUB_WORKSPACE": str(root),
                       "ISSUER_PIN_JSON": "{}", "ISSUER_PIN_SHA256": hashlib.sha256(b"{}").hexdigest()}.items():
        monkeypatch.setenv(key, value)
    commands = []
    def record(command, *, check):
        assert check is True
        commands.append(command)
    monkeypatch.setattr(subprocess, "run", record)
    return commands


def selection(workflow, public=False):
    job = next(iter(workflow["jobs"].values()))
    if public:
        final = next(s for s in job["steps"] if s.get("name") == "Prepare identical public byte supplier outside the frozen controller")
    else:
        final = next(s for s in job["steps"] if s.get("name", "").startswith("Select prior grant"))
    prefixes = ("Stage fixed costflow-public-tool-delivery.py part ",) if public else (
        "Stage fixed costflow-exact-run-bridge.py part ", "Stage fixed costflow-qa-input-delivery.py part ")
    parts = [s for s in job["steps"] if s.get("name", "").startswith(prefixes)]
    return parts, final


@pytest.mark.parametrize("name", ["cloud-signing-prepared.yml", "cloud-qa-exact-run-approval-owner.disabled.yml"])
def test_all_emitted_steps_obey_character_limit_schema_and_closed_permissions(name):
    workflow = assembled(name)
    assert workflow["permissions"] == {}
    for job in workflow["jobs"].values():
        assert job["if"] is False and job["permissions"] == {"actions": "read"}
        assert len(job["steps"]) < 100
        for step in job["steps"]:
            assert set(step) <= KEYS and ("run" in step) != ("uses" in step)
            assert len(step.get("run", "")) <= 21000
            if step.get("shell") == "python": compile(step["run"], "<final-emitted-step>", "exec")
        selectors = [s for s in job["steps"] if s.get("name", "").startswith("Select prior grant")]
        assert len(selectors) == 1
        assert selectors[0]["name"] == "Select prior grant ${{ inputs.owner_authorization_sha256 }} pin ${{ inputs.issuer_pin_sha256 }}"
        assert selectors[0]["env"]["ISSUER_PIN_SHA256"] == "${{ inputs.issuer_pin_sha256 }}"


@pytest.mark.parametrize("target", ["qa", "issuer", "public"])
def test_fixed_order_reconstruction_preserves_exact_original_payloads(tmp_path, monkeypatch, target):
    name = "cloud-qa-exact-run-approval-owner.disabled.yml" if target == "issuer" else "cloud-signing-prepared.yml"
    parts, final = selection(assembled(name), target == "public")
    commands = setup(monkeypatch, tmp_path, "Linux" if target == "issuer" else "Windows")
    for step in [*parts, final]: exec(compile(step["run"], "<actual-fixed-step>", "exec"), {})
    if target == "public":
        original_path = ROOT.parent / "immutable-file-delivery-20261011/candidate/.github/workflows/cloud-signing-prepared.yml"
        original = yaml.safe_load(original_path.read_text())
        step = next(s for s in next(iter(original["jobs"].values()))["steps"]
                    if s.get("name") == "Prepare identical public byte supplier outside the frozen controller")
        node = next(n for n in ast.parse(step["run"]).body if isinstance(n, ast.Assign) and n.targets[0].id == "raw")
        expected = base64.b64decode(node.value.args[0].value)
        actual = (tmp_path / "costflow-public-tool-delivery.py").read_bytes()
        assert actual == expected and hashlib.sha256(actual).hexdigest() == "2585e23eea3b5564f1761ae293afe162f2977640bebb4790b0497994556133c8"
        assert commands == []
    else:
        assert (tmp_path / "costflow-exact-run-bridge.py").read_bytes() == BRIDGE.read_bytes()
        assert len(commands) == 1 and commands[0][4] == "materialize"
        if target == "qa": assert (tmp_path / "costflow-qa-input-delivery.py").read_bytes() == SUPPLIER.read_bytes()


@pytest.mark.parametrize("mutation", ["missing", "truncated", "extra", "wrong_hash", "swapped", "symlink"])
def test_fixed_chunk_corruption_rejects_before_selector_or_source_execution(tmp_path, monkeypatch, mutation):
    parts, final = selection(assembled("cloud-signing-prepared.yml"))
    commands = setup(monkeypatch, tmp_path, "Windows")
    for step in parts: exec(compile(step["run"], "<fixed-part>", "exec"), {})
    first = tmp_path / "costflow-exact-run-bridge.py.part-01"
    second = tmp_path / "costflow-exact-run-bridge.py.part-02"
    original = first.read_bytes()
    if mutation == "missing": first.rename(tmp_path / "missing-held.part")
    if mutation == "truncated": first.write_bytes(original[:-1])
    if mutation == "extra": first.write_bytes(original + b" ")
    if mutation == "wrong_hash": first.write_bytes(b" " + original[1:])
    if mutation == "swapped":
        other = second.read_bytes();first.write_bytes(other);second.write_bytes(original)
    if mutation == "symlink":
        replacement = tmp_path / "held-original.part";first.rename(replacement);first.symlink_to(replacement)
    with pytest.raises((AssertionError, OSError)):
        exec(compile(final["run"], "<actual-final-reconstruction>", "exec"), {})
    assert commands == [] and not (tmp_path / "costflow-exact-run-bridge.py").exists()
