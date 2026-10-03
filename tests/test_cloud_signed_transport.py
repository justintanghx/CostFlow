"""Public transport boundaries only; no key, trust store or product execution."""
import hashlib
import json
import zipfile

import pytest

from scripts import cloud_signed_transport as handoff
from scripts import release_signing_preflight as gate


def write(path, value):
    raw = (json.dumps(value) + "\n").encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    intake, signed = tmp_path / "input", tmp_path / "signed"
    intake.mkdir()
    signed.mkdir()
    (intake / "payload").mkdir()
    (signed / "payload").mkdir()
    (signed / "payload/CostFlow.exe").write_bytes(b"synthetic PE; never launched")
    with zipfile.ZipFile(intake / "source.zip", "w") as archive:
        archive.writestr("public.txt", "synthetic source")
    policy_path, approval_path, trust_path = tmp_path / "policy.json", tmp_path / "approval.json", tmp_path / "trust.json"
    policy_hash = write(policy_path, {"source": {"commit": "a" * 40}})
    unsigned_hash = write(intake / "unsigned.json", {"synthetic": True})
    readback_hash = write(signed / "readback.json", {"schema": "costflow.cloud_signing_readback.v1", "synthetic": True})
    write(signed / "result.json", {"readback_sha256": readback_hash})
    write(trust_path, {"synthetic": True})
    approval_hash = write(approval_path, {"policy_sha256": policy_hash, "unsigned_manifest_sha256": unsigned_hash, "signing": {"trust": "existing-native-trusted-chain-no-import"}})
    monkeypatch.setattr(gate, "verify_input", lambda *args: None)
    monkeypatch.setattr(gate, "verify_publication", lambda *args: None)
    monkeypatch.setattr(handoff.trust, "check_trust_cleanup", lambda *args: None)
    return policy_path, approval_path, approval_hash, intake, signed, trust_path, tmp_path / "handoff.zip"


def test_transport_reuses_complete_member_readback_after_public_gate_checks(bundle):
    result = handoff.write_handoff(*bundle)
    assert result["transport"]["all_members_reopened"] is True
    assert result["transport"]["sha256"] == gate._sha256(bundle[-1])
    with zipfile.ZipFile(bundle[-1]) as archive:
        assert set(archive.namelist()) == {"source.zip", "payload/CostFlow.exe", "policy.json", "approval.json", "unsigned.json", "readback.json", "result.json", "trust.json"}
    assert result["release_qualified"] is result["promotion_allowed"] is result["installer_executed"] is False


@pytest.mark.parametrize("stage", ["validation", "transport"])
def test_changed_original_evidence_blocks_signed_transport(bundle, monkeypatch, stage):
    def mutate(*args, **kwargs):
        write(bundle[5], {"changed": True})
        if stage == "transport":
            return original(*args, **kwargs)
    if stage == "validation":
        monkeypatch.setattr(gate, "verify_publication", mutate)
    else:
        original = handoff.transport.make_transport
        monkeypatch.setattr(handoff.transport, "make_transport", mutate)
    with pytest.raises(gate.PreparationError, match="evidence changed"):
        handoff.write_handoff(*bundle)


def test_changed_pinned_metadata_is_refused_before_validation(bundle):
    write(bundle[0], {"different": True})
    with pytest.raises(gate.PreparationError):
        handoff.write_handoff(*bundle)
