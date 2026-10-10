"""Portable frozen-validator tests; synthetic inputs grant no Windows qualification."""

import base64
import copy
import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

CONTROLLER = Path("/workspace/CostFlow-CI-integration-20261008")
ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / "Signing-review/scripts/qa/exact-run"
sys.path.insert(0, str(CONTROLLER))
owner = importlib.import_module("scripts.cloud_derived_package_owner")
trust = importlib.import_module("scripts.cloud_qa_verification_trust")
http = importlib.import_module("scripts.cloud_release_assets")
qa = importlib.import_module("scripts.cloud_windows_acceptance")
outer = importlib.import_module("scripts.cloud_windows_outer_acceptance")
synthetic_intake = importlib.import_module("tests.test_cloud_windows_payload_functional").synthetic_intake


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bridge = load("accepted_bridge_test", CODE / "exact_run_delivery.py")
delivery = load("input_delivery_test", CODE / "input_delivery.py")
MODULES = (http, qa, trust, outer)


def encoded(value):
    # Deliberately noncanonical whitespace: production delivery must retain these bytes.
    return (json.dumps(value, ensure_ascii=False, indent=1) + "\n\n").encode()


@pytest.fixture
def f(synthetic_intake, tmp_path, monkeypatch):
    original, _, _ = synthetic_intake(current=True)
    current = json.loads(original.read_bytes())
    current["controller_source"] = bridge.CONTROLLER.copy()
    source = current["binding"]["source"]
    profile = json.loads((CONTROLLER / owner.POLICY).read_bytes())
    for key in ("enabled", "signing_allowed", "key_handoff_approved", "package_assembly_approved",
                "fixed_stage_approved", "windows_rehearsal_qualified", "temporary_root_approved"):
        profile[key] = True  # Only synthetic test bodies; never an external consent producer.
    profile.update(source=source, pending=[], implementation={**bridge.CONTROLLER,
                   "code": {name: owner.gate._sha256(CONTROLLER / name) for name in owner.CODE}})
    profile["producer"]["ref"] = "refs/tags/synthetic-producer-v1"
    profile["stage"].update(commit="6" * 40, tree="7" * 40, ref="refs/tags/synthetic-owner-v1",
                            workflow_sha256="8" * 64)
    b = current["binding"]
    profile["root_signing"].update(commit=b["signing_commit"], tree=b["signing_tree"],
                                   ref="refs/tags/" + b["signing_tag"], workflow_sha256="9" * 64)
    tools = {}
    for name in ("python", "pwsh", "signtool"):
        path = tmp_path / ("inert-" + name)
        path.write_bytes(b"not executable: synthetic tool bytes")
        tools[name] = {"path": str(path), "bytes": path.stat().st_size,
                       "sha256": bridge.digest(path.read_bytes())}
    profile["verification_tools"] = tools
    profile["custody"] = {"pfx_bytes": 1, "pfx_sha256": "a" * 64}
    scratch = tmp_path / "runner-temp"
    scratch.mkdir()
    env = {
        "RUNNER_TEMP": str(scratch), "FROZEN_SOURCE_SHA": bridge.CONTROLLER["commit"],
        "FROZEN_SOURCE_TREE": bridge.CONTROLLER["tree"],
        "EXPECTED_APPLICATION_COMMIT": source["commit"],
        "EXPECTED_APPLICATION_TREE": source["tree"],
        "EXPECTED_APPLICATION_VERSION": source["release_version"],
        "DERIVED_OWNER_STAGE_SHA": profile["stage"]["commit"],
        "DERIVED_OWNER_STAGE_TREE": profile["stage"]["tree"],
        "DERIVED_OWNER_STAGE_REF": profile["stage"]["ref"],
        "DERIVED_OWNER_WORKFLOW_SHA256": profile["stage"]["workflow_sha256"],
        "DERIVED_OWNER_RUN_ID": "202", "DERIVED_ARTIFACT_ID": "303",
        "DERIVED_ARTIFACT_SHA256": "b" * 64,
        "GITHUB_RUN_ID": "101", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows",
        "GITHUB_REPOSITORY": bridge.REPOSITORY, "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_ACTOR": bridge.OWNER, "GITHUB_TRIGGERING_ACTOR": bridge.OWNER,
        "GITHUB_REF": "refs/tags/synthetic-qa-v1", "GITHUB_SHA": "c" * 40,
        "GITHUB_WORKFLOW_SHA": "c" * 40,
        "GITHUB_WORKFLOW_REF": bridge.REPOSITORY + "/" + bridge.QA_WORKFLOW
                               + "@refs/tags/synthetic-qa-v1",
    }
    state = SimpleNamespace(current=current, profile=profile, env=env, scratch=scratch)

    def refresh():
        state.raws = {"current": encoded(state.current), "profile": encoded(state.profile)}
        for name, (body_name, sha_name, _) in delivery.INPUTS.items():
            env[body_name] = base64.b64encode(state.raws[name]).decode()
            env[sha_name] = bridge.digest(state.raws[name])

    state.refresh = refresh
    refresh()
    monkeypatch.setenv("RUNNER_TEMP", str(scratch))
    monkeypatch.setattr(http, "sys", SimpleNamespace(platform="win32", stderr=sys.stderr))
    monkeypatch.setattr(trust, "account_sid", lambda: "S-1-5-21-1-2-3-4")
    monkeypatch.setattr(http.HttpTransport, "open", lambda *a, **k: pytest.fail("No network"))
    return state


def prepare(f):
    delivery.prepare(f.env, bridge, MODULES, owner)


def approve(f):
    value = json.loads((CONTROLLER / trust.TEMPLATE).read_bytes())
    value.update(enabled=True, temporary_current_user_root_approved=True,
                 windows_rehearsal_qualified=True, pending=[], source=f.profile["source"],
                 implementation=f.profile["implementation"],
                 profile_sha256=f.env["DERIVED_PROFILE_SHA256"])
    value["qa_context"] = {
        "repository": f.env["GITHUB_REPOSITORY"], "event": f.env["GITHUB_EVENT_NAME"],
        "workflow_sha": f.env["GITHUB_WORKFLOW_SHA"], "ref": f.env["GITHUB_REF"],
        "run_id": f.env["GITHUB_RUN_ID"], "actor": f.env["GITHUB_ACTOR"],
        "triggering_actor": f.env["GITHUB_TRIGGERING_ACTOR"], "attempt": 1,
        "account_sid": trust.account_sid(),
    }
    path = f.scratch / "costflow-derived-qa-approval/approval.json"
    path.parent.mkdir()
    path.write_bytes(encoded(value))
    f.env["COSTFLOW_QA_TRUST_APPROVAL_SHA256"] = bridge.digest(path.read_bytes())
    now = datetime.now(UTC)
    f.env["BATCH_STARTED_UTC"] = (now - timedelta(seconds=120)).isoformat().replace("+00:00", "Z")
    f.env["COSTFLOW_QA_CHALLENGE_STARTED_UTC"] = now.isoformat().replace("+00:00", "Z")
    return value, path


def test_prepare_preserves_both_original_bytes_and_only_writes_two_inputs(f):
    prepare(f)
    paths = {relative for _, _, relative in delivery.INPUTS.values()}
    assert {str(p.relative_to(f.scratch)) for p in f.scratch.rglob("*") if p.is_file()} == paths
    for name, (_, _, relative) in delivery.INPUTS.items():
        assert (f.scratch / relative).read_bytes() == f.raws[name]
    assert json.loads((f.scratch / delivery.INPUTS["current"][2]).read_bytes())["enabled"] is False
    assert f.profile["verification_tools"] == json.loads(
        (f.scratch / delivery.INPUTS["profile"][2]).read_bytes())["verification_tools"]
    assert not any("APPROVAL" in k for k in f.env)


@pytest.mark.parametrize("name", ["current", "profile"])
@pytest.mark.parametrize("change", ["missing", "hash", "oversize", "decoded_oversize", "duplicate",
                                   "invalid_base64", "nonfinite", "existing", "symlink", "parent_link"])
def test_bad_selection_or_destination_rejects_before_any_new_input(f, name, change, tmp_path):
    body_name, sha_name, relative = delivery.INPUTS[name]
    path = f.scratch / relative
    if change == "missing":
        f.env[body_name] = ""
    elif change == "hash":
        f.env[sha_name] = ""
    elif change == "oversize":
        f.env[body_name] = "A" * 90000
    elif change in {"duplicate", "decoded_oversize", "nonfinite"}:
        raw = {"duplicate": b'{"same":1,"same":2}', "decoded_oversize": b" " * 65537,
               "nonfinite": b'{"bad":NaN}'}[change]
        f.env[body_name] = base64.b64encode(raw).decode()
        f.env[sha_name] = bridge.digest(raw)
    elif change == "invalid_base64":
        f.env[body_name] = "!invalid!"
    elif change == "parent_link":
        target = tmp_path / "ordinary-parent"
        target.mkdir()
        path.parent.symlink_to(target, target_is_directory=True)
    else:
        path.parent.mkdir()
        if change == "existing":
            path.write_bytes(b"preexisting evidence")
        else:
            path.symlink_to(tmp_path / "missing-target")
    with pytest.raises((RuntimeError, ValueError, OSError)):
        prepare(f)
    other = f.scratch / delivery.INPUTS["profile" if name == "current" else "current"][2]
    assert not other.exists()
    if change == "existing":
        assert path.read_bytes() == b"preexisting evidence"


@pytest.mark.parametrize("field", ["EXPECTED_APPLICATION_COMMIT", "EXPECTED_APPLICATION_TREE",
                                   "EXPECTED_APPLICATION_VERSION", "FROZEN_SOURCE_SHA",
                                   "FROZEN_SOURCE_TREE", "DERIVED_OWNER_STAGE_SHA",
                                   "DERIVED_OWNER_STAGE_TREE", "DERIVED_OWNER_STAGE_REF",
                                   "DERIVED_OWNER_WORKFLOW_SHA256", "DERIVED_OWNER_RUN_ID",
                                   "DERIVED_ARTIFACT_ID", "DERIVED_ARTIFACT_SHA256"])
def test_independent_unknown_pins_never_get_filled_from_external_body(f, field):
    f.env[field] = ""
    with pytest.raises((RuntimeError, ValueError)):
        prepare(f)
    assert not any(p.is_file() for p in f.scratch.rglob("*"))
    assert f.env[field] == ""


@pytest.mark.parametrize("change", ["source", "implementation", "stage", "root", "tool", "disabled"])
def test_profile_drift_or_unqualified_template_is_not_rewritten(f, change):
    if change == "source":
        f.profile["source"] = {**f.profile["source"], "commit": "f" * 40}
    elif change == "implementation":
        f.profile["implementation"]["commit"] = "f" * 40
    elif change == "stage":
        f.profile["stage"]["workflow_path"] = ".github/workflows/unrelated.yml"
    elif change == "root":
        f.profile["root_signing"]["tree"] = "f" * 40
    elif change == "tool":
        f.profile["verification_tools"]["python"]["path"] += "-missing"
    else:
        f.profile["enabled"] = False
    f.refresh()
    before = copy.deepcopy(f.profile)
    with pytest.raises((RuntimeError, ValueError, OSError)):
        prepare(f)
    assert f.profile == before and not any(p.is_file() for p in f.scratch.rglob("*"))


@pytest.mark.parametrize("change", ["enabled", "missing_receipt", "expired"])
def test_existing_full_current_input_validator_remains_required(f, change):
    if change == "enabled":
        f.current["enabled"] = True
    elif change == "missing_receipt":
        f.current["receipts"].pop("context.json")
    else:
        f.current["binding"]["artifact"]["expiry_utc"] = "2000-01-01T00:00:00Z"
    f.refresh()
    with pytest.raises(RuntimeError):
        prepare(f)


@pytest.mark.parametrize("write_number", [1, 2])
def test_corrupt_readback_never_completes_and_retains_failed_evidence(f, monkeypatch, write_number):
    original = bridge.exclusive
    count = 0

    def corrupt(path, raw, outer_module):
        nonlocal count
        count += 1
        original(path, raw, outer_module)
        if count == write_number:
            with path.open("ab") as stream:
                stream.write(b" changed")

    monkeypatch.setattr(bridge, "exclusive", corrupt)
    with pytest.raises(bridge.Rejected, match="INPUT_HASH"):
        prepare(f)
    assert count == write_number
    assert any(p.read_bytes().endswith(b" changed") for p in f.scratch.rglob("*") if p.is_file())


def test_partial_write_failure_is_not_resumed_or_overwritten(f, monkeypatch):
    original = bridge.exclusive

    def fail_second(path, raw, outer_module):
        if path.name == "profile.json":
            raise OSError("synthetic failure")
        original(path, raw, outer_module)

    monkeypatch.setattr(bridge, "exclusive", fail_second)
    with pytest.raises(OSError):
        prepare(f)
    monkeypatch.setattr(bridge, "exclusive", original)
    with pytest.raises(bridge.Rejected, match="INPUT_REPLAY"):
        prepare(f)
    assert not (f.scratch / delivery.INPUTS["profile"][2]).exists()


def test_prepare_rejects_after_challenge_and_junction_parent(f, monkeypatch):
    f.env["COSTFLOW_QA_CHALLENGE_STARTED_UTC"] = "already retained"
    with pytest.raises(bridge.Rejected, match="INPUT_ORDER"):
        prepare(f)
    f.env.pop("COSTFLOW_QA_CHALLENGE_STARTED_UTC")
    parent = f.scratch / "costflow-derived-approval"
    monkeypatch.setattr(Path, "is_junction", lambda p: p == parent)
    with pytest.raises(RuntimeError, match="LITERAL_PATH"):
        prepare(f)


def test_exact_run_approval_matches_original_profile_before_native_or_acquire(f):
    prepare(f)
    approve(f)
    delivery.verify(f.env, bridge, MODULES, owner)


@pytest.mark.parametrize("change", ["profile_hash", "source", "implementation", "run", "sid",
                                   "disabled", "raw_drift", "input_drift", "deadline", "batch_deadline"])
def test_crosscheck_rejects_substitution_or_expired_original_clock(f, change):
    prepare(f)
    value, path = approve(f)
    if change == "profile_hash":
        value["profile_sha256"] = "f" * 64
    elif change == "source":
        value["source"] = {**value["source"], "tree": "f" * 40}
    elif change == "implementation":
        value["implementation"] = {**value["implementation"], "commit": "f" * 40}
    elif change in {"run", "sid"}:
        value["qa_context"]["run_id" if change == "run" else "account_sid"] = "other"
    elif change == "disabled":
        value["enabled"] = False
    elif change == "input_drift":
        with (f.scratch / delivery.INPUTS["profile"][2]).open("ab") as stream:
            stream.write(b" ")
    elif change in {"deadline", "batch_deadline"}:
        key = "COSTFLOW_QA_CHALLENGE_STARTED_UTC" if change == "deadline" else "BATCH_STARTED_UTC"
        f.env[key] = (datetime.now(UTC) - timedelta(seconds=2000)).isoformat().replace("+00:00", "Z")
    path.write_bytes(encoded(value))
    if change != "raw_drift":
        f.env["COSTFLOW_QA_TRUST_APPROVAL_SHA256"] = bridge.digest(path.read_bytes())
    else:
        path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises((RuntimeError, ValueError)):
        delivery.verify(f.env, bridge, MODULES, owner)


def test_crosscheck_checks_deadline_after_original_host_validation(f, monkeypatch):
    prepare(f)
    approve(f)
    original = http.payload_qa_host

    def exhaust(*args):
        original(*args)
        monkeypatch.setattr(delivery.time, "monotonic", lambda: 10**20)

    monkeypatch.setattr(http, "payload_qa_host", exhaust)
    with pytest.raises(bridge.Rejected, match="DEADLINE"):
        delivery.verify(f.env, bridge, MODULES, owner)


def test_cli_defaults_disabled_and_sanitizes_bridge_failure(tmp_path, capsys):
    args = ["prepare", "--controller-root", str(CONTROLLER), "--bridge", str(tmp_path / "missing")]
    assert delivery.main(args) == 2
    assert "disabled" in capsys.readouterr().err
    assert delivery.main([*args, "--apply"]) == 2
    text = capsys.readouterr().err
    assert "stage=bridge code=REJECTED" in text and str(tmp_path) not in text


def test_actual_isolated_cli_checks_frozen_controller_and_emits_only_sanitized_success(f):
    env = {**f.env, "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-I", "-B", str(CODE / "input_delivery.py"),
                             "prepare", "--controller-root", str(CONTROLLER), "--bridge",
                             str(CODE / "exact_run_delivery.py"), "--apply"],
                            env=env, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr.decode()
    assert json.loads(result.stdout) == {"input_delivery_completed": True, "native_acceptance": False}
    assert "secret" not in result.stdout.decode().lower()
    for name, (_, _, relative) in delivery.INPUTS.items():
        assert (f.scratch / relative).read_bytes() == f.raws[name]
