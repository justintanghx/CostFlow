"""Original live-request binding with existing inert API/package fixtures; no signing."""
import json
import sys
import time
from pathlib import Path

import pytest
from test_cloud_derived_package_owner import chain as chain
from test_cloud_derived_package_owner import prepared as prepared
from test_cloud_derived_package_owner import synthetic_intake as synthetic_intake

from scripts import cloud_derived_package_owner as owner
from scripts import release_signing_preflight as gate
from tests.test_cloud_wrapper_checkpoint import document, put


@pytest.fixture
def admission(chain, tmp_path):
    value = chain["value"]
    directory = Path(owner.activation_profile_path()).parent.parent / "costflow-derived-owner"
    directory.mkdir()
    deadline = time.monotonic() + 60
    root = owner.acquire_root(value, chain["root_run"], chain["root_artifact"],
        chain["root_digest"], chain["stage_run"], directory / "input", deadline)
    (directory / "admissions").mkdir()
    (directory / "derived-claims").mkdir()
    profile, inner, _ = owner.plans(value, directory, root)
    role = "stub"
    target = directory / "pack/owner-results" / role / "unsigned" / owner.target(value, role)
    put(target, b"synthetic unsigned role; no executable or key")
    handoff = directory / "handoff.json"
    request_path = target.parent.parent / "request.json"
    request = {"schema": "costflow.live_wrapper_request.v1", "invocation": "a" * 32,
        "role": role, "source": value["source"], "policy_sha256": gate._sha256(inner),
        "owner_policy_sha256": profile["sha256"], "unsigned": owner.wrapper.identity(target),
        "dependency": owner.wrapper.identity(handoff),
        "predecessor": {"parent": {"path": str(handoff), **owner.wrapper.identity(handoff)},
                        "predecessor_event_sha256": gate._sha256(inner)}, "deadline": deadline}
    descriptor = document(request_path, request)
    return {"value": value, "directory": directory, "deadline": deadline,
            "request": request_path, "body": request, "descriptor": descriptor}


def admit(model, digest=None):
    return owner.admit_role(model["value"], model["directory"], "stub", model["deadline"],
        expected_request_sha256=model["descriptor"]["sha256"] if digest is None else digest)


def assert_no_approval(model):
    assert not (model["directory"] / "admissions/stub.approval.json").exists()
    assert list((model["directory"] / "derived-claims").iterdir()) == []


def test_api_refresh_cannot_replace_the_already_observed_request(admission, monkeypatch):
    refresh = owner.refresh
    def changed(*args):
        result = refresh(*args)
        document(admission["request"], {**admission["body"], "invocation": "b" * 32})
        return result
    monkeypatch.setattr(owner, "refresh", changed)
    with pytest.raises(gate.PreparationError):
        admit(admission)
    assert_no_approval(admission)


def test_supervisor_original_digest_is_required_before_api_or_output(admission, monkeypatch):
    def forbidden(*args):
        pytest.fail("Unobserved request must reject before API refresh")
    monkeypatch.setattr(owner, "refresh", forbidden)
    with pytest.raises(gate.PreparationError):
        admit(admission, "f" * 64)
    assert_no_approval(admission)


def test_original_dependency_and_request_digest_stay_bound_through_admission(admission):
    result = admit(admission)
    path = Path(result["input"])
    approval = gate._json(Path(result["approval"]["path"]), result["approval"]["sha256"])
    unsigned = gate._json(path / "unsigned.json", result["manifest_sha256"])
    assert approval["request_sha256"] == unsigned["request_sha256"] == admission["descriptor"]["sha256"]
    assert unsigned["dependency"] == {k: admission["descriptor"][k] for k in ("bytes", "sha256")}
    assert (path / "dependency").read_bytes() == admission["request"].read_bytes()
    assert unsigned["sign_targets"] == [owner.target(admission["value"], "stub")]
    assert list((admission["directory"] / "derived-claims").iterdir()) == []


def test_copy_cannot_substitute_dependency_even_if_original_request_is_restored(admission, monkeypatch):
    copy = owner.shutil.copyfile
    def changed(source, destination, *args, **kwargs):
        result = copy(source, destination, *args, **kwargs)
        if Path(destination).name == "dependency":
            Path(destination).write_bytes(b"different dependency; original source restored")
        return result
    monkeypatch.setattr(owner.shutil, "copyfile", changed)
    with pytest.raises(gate.PreparationError):
        admit(admission)
    assert_no_approval(admission)


def test_late_request_drift_does_not_publish_approval(admission, monkeypatch):
    write = owner.wrapper.write_json
    def changed(path, value):
        result = write(path, value)
        if Path(path).name == "unsigned.json":
            document(admission["request"], {**admission["body"], "invocation": "b" * 32})
        return result
    monkeypatch.setattr(owner.wrapper, "write_json", changed)
    with pytest.raises(gate.PreparationError):
        admit(admission)
    assert_no_approval(admission)


@pytest.mark.parametrize("digest", [None, ""])
def test_missing_peer_binding_rejects_before_request_access(admission, monkeypatch, digest):
    def forbidden(*args):
        pytest.fail("Missing peer digest must reject before reading request or API")
    monkeypatch.setattr(owner.wrapper, "identity", forbidden)
    with pytest.raises(gate.PreparationError):
        owner.admit_role(admission["value"], admission["directory"], "stub", admission["deadline"],
                         expected_request_sha256=digest)
    assert_no_approval(admission)


def test_public_cli_forwards_peer_digest_to_the_existing_admission(admission, monkeypatch, capsys):
    descriptor = owner.profile_descriptor(admission["value"])
    calls = []
    def observed(value, directory, role, deadline, *, expected_request_sha256):
        calls.append((directory, role, deadline, expected_request_sha256))
        return {"consistent": True, **owner.FALSE}
    monkeypatch.setattr(owner, "admit_role", observed)
    status = owner.main(["admit-role", "--policy", descriptor["path"], "--policy-sha256", descriptor["sha256"],
        "--directory", str(admission["directory"]), "--role", "stub", "--deadline", str(admission["deadline"]),
        "--request-sha256", admission["descriptor"]["sha256"]])
    assert status == 0 and calls == [(admission["directory"], "stub", admission["deadline"],
                                     admission["descriptor"]["sha256"])]
    assert json.loads(capsys.readouterr().out)["consistent"] is True
    assert_no_approval(admission)


def test_approval_uses_frozen_digest_when_a_remeasurement_sees_replaced_then_restored_bytes(admission, monkeypatch):
    original = admission["request"].read_bytes()
    replacement = json.dumps({**admission["body"], "invocation": "b" * 32}, sort_keys=True).encode()
    write, digest = owner.wrapper.write_json, gate._sha256
    ready, remeasurements = [], []
    def observe(path, value):
        result = write(path, value)
        if Path(path).name == "unsigned.json":
            ready.append(True)
        return result
    def replaced_then_restored(path):
        if ready and Path(path) == admission["request"] and sys._getframe(1).f_code.co_name == "admit_role":
            admission["request"].write_bytes(replacement)
            try:
                measured = digest(path)
            finally:
                admission["request"].write_bytes(original)
            remeasurements.append(measured)
            return measured
        return digest(path)
    monkeypatch.setattr(owner.wrapper, "write_json", observe)
    monkeypatch.setattr(gate, "_sha256", replaced_then_restored)
    result = admit(admission)
    approval = gate._json(Path(result["approval"]["path"]), result["approval"]["sha256"])
    manifest = gate._json(Path(result["input"]) / "unsigned.json", result["manifest_sha256"])
    assert approval["request_sha256"] == manifest["request_sha256"] == admission["descriptor"]["sha256"]
    assert admission["request"].read_bytes() == original
    assert remeasurements == []
