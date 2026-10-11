"""Inert file/packet correction tests; fixture grants are never operational consent."""

import base64
import importlib.util
import json
import socket
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent
BRIDGE = ROOT / "candidate/scripts/qa/exact-run/exact_run_delivery.py"


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


b = module("immutable_file_bridge", BRIDGE)
fixtures = module("inert_readiness_fixtures", ROOT.parent / "ready-before-challenge-20261011/test_ready_protocol.py")
fixtures.b = b
fixtures.BRIDGE = BRIDGE


@pytest.fixture(autouse=True)
def forbid_external_effects(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Network/native/process execution forbidden in inert tests")

    monkeypatch.setattr(socket, "socket", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(subprocess, "run", denied)
    monkeypatch.setattr(subprocess, "Popen", denied)


class Harness(fixtures.Harness):
    def __init__(self, tmp):
        super().__init__(tmp)
        self.config.pop("delivery_issue_number")
        self.config["schema"] = "costflow.qa_exact_run_receiver_pin.v3"

    def open(self, url, headers, timeout):
        assert "/issues" not in url
        return super().open(url, headers, timeout)

    def consent(self, ready):
        # Synthetic external owner fixture AFTER challenge. No production authority.
        self.t += 2
        q = {"schema": "inert.qa", "enabled": True, "temporary_current_user_root_approved": True,
             "windows_rehearsal_qualified": True, "pending": [], "qa_context": ready["qa_context"],
             "signing_allowed": False, "installer_execution_allowed": False, "machine_trust_allowed": False,
             "trusted_publisher_allowed": False, "limits": {}, "implementation": b.CONTROLLER,
             "source": {"test": "inert"}}
        o = {"schema": "inert.outer", "enabled": True, "installer_execution_allowed": True,
             "machine_public_trust_mutation_allowed": True, "owner_elevation_approved": True,
             "owner_interaction_approved": True, "signing_allowed": False, "production_allowed": False,
             "limits": {}, "public_root_sha256": "d" * 64, "controller_source": b.CONTROLLER, "source": q["source"]}
        (self.trust.ROOT / self.trust.TEMPLATE).write_bytes(b.encoded(q))
        (self.outer.ROOT / "scripts/cloud_windows_outer_approval.disabled.json").write_bytes(b.encoded(o))
        # Noncanonical bytes prove that the bridge never normalizes approval bodies.
        qa_raw, outer_raw = self.raw(q), self.raw(o)
        auth = {"schema": "costflow.qa_exact_run_delivery_authorization.v2", "delivery_approved": True,
                "qualification_bridge_only": True, "unattended_allowed": False, "signing_allowed": False,
                "production_allowed": False, "controller_source": b.CONTROLLER,
                "delivery_code_sha256": b.digest(BRIDGE.read_bytes()), "issuer_pin": self.config["issuer_pin"],
                "qa_pin": self.config["qa_pin"], "qa_context": ready["qa_context"],
                "qa_job_started_utc": ready["qa_job_started_utc"], "challenge": self.challenge_ref,
                "readiness": self.ready_ref, "approval_hashes": {"qa": b.digest(qa_raw), "outer": b.digest(outer_raw)},
                "approved_utc": self.stamp(),
                "expires_utc": (b.utc(self.challenge_ref["created_utc"]) + timedelta(seconds=60)).isoformat().replace("+00:00", "Z")}
        self.parts = {"owner-authorization.json": self.raw(auth), "qa-approval.json": qa_raw, "outer-approval.json": outer_raw}
        self.write_material()
        return self.parts

    @staticmethod
    def raw(value):
        return (" \n" + json.dumps(value, indent=1) + "\n\n").encode()

    def write_material(self):
        root = self.issuer / "costflow-qa-exact-run-owner/material"
        root.mkdir(exist_ok=True)
        for name, raw in self.parts.items():
            (root / name).write_bytes(raw)
            self.ienv[b.MATERIAL_HASH_ENV[name]] = b.digest(raw)

    def prepared(self, consent=True):
        ready = self.prepare()
        self.barrier()
        self.challenge()
        if consent:
            self.consent(ready)
        return ready

    def issue(self):
        return b.issuer_wait(self.config, self.ienv, self.issuer, self.modules, **self.kw)


def test_immutable_file_packet_receiver_and_original_clocks(tmp_path):
    h = Harness(tmp_path)
    h.prepared()
    original = h.qenv["COSTFLOW_QA_CHALLENGE_STARTED_UTC"]
    h.kw["pause"] = lambda _: pytest.fail("No wait for owner material is permitted")
    receipt = h.issue()
    assert receipt["schema"] == "costflow.qa_exact_run_delivery_receipt.v3"
    assert "delivery_comment" not in receipt
    for name, raw in h.parts.items():
        assert (h.issuer / "costflow-qa-exact-run-owner/packet" / name).read_bytes() == raw
        assert (h.issuer / "costflow-qa-exact-run-owner/material" / name).read_bytes() == raw
    h.complete_issuer()
    cfg = b.encoded(h.config)
    result = b.receiver(cfg, b.digest(cfg), h.qenv, h.qa, h.modules, **h.kw)
    assert (h.qa / "costflow-derived-qa-approval/approval.json").read_bytes() == h.parts["qa-approval.json"]
    assert (h.qa / "costflow-completed-qa-approval/outer-approval.json").read_bytes() == h.parts["outer-approval.json"]
    assert original == h.qenv["COSTFLOW_QA_CHALLENGE_STARTED_UTC"]
    assert result["_deadline_monotonic"] <= 141
    assert not any("issues" in route for route in h.calls)
    with pytest.raises(b.Rejected, match="LOCAL_REPLAY"):
        b.receiver(cfg, b.digest(cfg), h.qenv, h.qa, h.modules, **h.kw)


@pytest.mark.parametrize("missing", ["pin", "file"])
def test_missing_consent_rejects_immediately_without_owner_wait(tmp_path, missing):
    h = Harness(tmp_path)
    h.prepared(consent=False)
    if missing == "file":
        h.ienv.update({key: "e" * 64 for key in b.MATERIAL_HASH_ENV.values()})
    h.kw["pause"] = lambda _: pytest.fail("Missing consent must not poll or wait for a human")
    before = h.clock()
    with pytest.raises(b.Rejected, match="MATERIAL_PIN" if missing == "pin" else "MATERIAL_FILE"):
        h.issue()
    assert h.clock() == before
    assert not (h.issuer / "costflow-qa-exact-run-owner/packet").exists()


@pytest.mark.parametrize("mutation,code", [
    ("prior_approval", "DEADLINE"), ("unattended", "AUTHORIZATION_SCOPE"),
    ("signing", "AUTHORIZATION_SCOPE"), ("production", "AUTHORIZATION_SCOPE"),
    ("source", "SOURCE"), ("run", "MATERIAL_BINDING"), ("sid", "MATERIAL_BINDING"),
    ("attempt", "QA_CONTEXT"), ("ref", "QA_CONTEXT"), ("actor", "QA_CONTEXT"),
    ("challenge", "MATERIAL_BINDING"), ("readiness", "READINESS_BINDING"),
    ("issuer", "MATERIAL_BINDING"), ("expiry", "DEADLINE"),
])
def test_prior_consent_and_runtime_substitutions_reject(tmp_path, mutation, code):
    h = Harness(tmp_path)
    h.prepared()
    auth = b.decode(h.parts["owner-authorization.json"])
    if mutation == "prior_approval":
        auth["approved_utc"] = h.start.isoformat().replace("+00:00", "Z")
    elif mutation in {"unattended", "signing", "production"}:
        auth[mutation + "_allowed"] = True
    elif mutation == "source":
        auth["delivery_code_sha256"] = "f" * 64
    elif mutation in {"run", "sid", "attempt", "ref", "actor"}:
        key, value = {"run": ("run_id", "12"), "sid": ("account_sid", "S-1-5-21-456"),
                      "attempt": ("attempt", 2), "ref": ("ref", "refs/tags/foreign"),
                      "actor": ("actor", "foreign")}[mutation]
        auth["qa_context"][key] = value
    elif mutation == "challenge":
        auth["challenge"]["json_sha256"] = "f" * 64
    elif mutation == "readiness":
        auth["readiness"]["issuer_run_id"] = "23"
    elif mutation == "issuer":
        auth["issuer_pin"]["commit"] = "f" * 40
    elif mutation == "expiry":
        auth["expires_utc"] = (h.now() + timedelta(seconds=61)).isoformat().replace("+00:00", "Z")
    h.parts["owner-authorization.json"] = h.raw(auth)
    h.write_material()  # Models a genuinely different independently selected hash, not an issuer repair.
    with pytest.raises(b.Rejected, match=code):
        h.issue()
    assert not (h.issuer / "costflow-qa-exact-run-owner/packet").exists()


@pytest.mark.parametrize("name", ["owner-authorization.json", "qa-approval.json", "outer-approval.json"])
def test_byte_change_with_original_independent_hash_rejects(tmp_path, name):
    h = Harness(tmp_path)
    h.prepared()
    path = h.issuer / "costflow-qa-exact-run-owner/material" / name
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(b.Rejected, match="MATERIAL_HASH"):
        h.issue()


@pytest.mark.parametrize("name,key,code", [
    ("qa-approval.json", "temporary_current_user_root_approved", "QA_SCOPE"),
    ("qa-approval.json", "machine_trust_allowed", "QA_SCOPE"),
    ("outer-approval.json", "owner_elevation_approved", "OUTER_SCOPE"),
    ("outer-approval.json", "production_allowed", "OUTER_SCOPE"),
])
def test_real_scope_cannot_be_inferred_or_expanded(tmp_path, name, key, code):
    h = Harness(tmp_path)
    h.prepared()
    value = b.decode(h.parts[name])
    value[key] = not value[key]
    h.parts[name] = h.raw(value)
    auth = b.decode(h.parts["owner-authorization.json"])
    auth["approval_hashes"]["qa" if name.startswith("qa") else "outer"] = b.digest(h.parts[name])
    h.parts["owner-authorization.json"] = h.raw(auth)
    h.write_material()
    with pytest.raises(b.Rejected, match=code):
        h.issue()


@pytest.mark.parametrize("case,code", [("stale", "READY_STALE"), ("batch", "ORIGINAL_CLOCK"),
                                       ("cancel", "LIVE_RUN"), ("attempt", "RUN_PROVENANCE")])
def test_stale_readiness_batch_and_live_identity_remain_strict(tmp_path, case, code):
    h = Harness(tmp_path)
    h.prepared()
    if case == "stale":
        h.t = 142
    elif case == "batch":
        h.t = 1171
        with pytest.raises(b.Rejected, match=code):
            b.work_deadline(h.qenv["BATCH_STARTED_UTC"], h.start.isoformat().replace("+00:00", "Z"), h.now(), h.clock)
        return
    elif case == "cancel":
        h.runs[11].update(status="completed", conclusion="cancelled")
    elif case == "attempt":
        h.runs[22]["run_attempt"] = 2
    with pytest.raises(b.Rejected, match=code):
        h.issue()


def test_replay_and_cancellation_cannot_publish_material(tmp_path):
    h = Harness(tmp_path)
    h.prepared()
    h.issue()
    with pytest.raises(b.Rejected, match="LOCAL_REPLAY"):
        h.issue()
    assert b.WINDOW_SECONDS == 60 and b.WORK_SECONDS == 1170


def test_cancel_while_waiting_only_for_original_challenge(tmp_path):
    h = Harness(tmp_path)
    h.prepare()
    def cancel(_):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        b.issuer_wait(h.config, h.ienv, h.issuer, h.modules, **{**h.kw, "pause": cancel})
    assert not (h.issuer / "costflow-qa-exact-run-owner/packet").exists()


def test_original_challenge_timeout_is_not_restarted_at_receiver(tmp_path):
    h = Harness(tmp_path)
    h.prepared()
    h.issue()
    h.complete_issuer()
    h.t = 141  # Exactly sixty seconds after the original local challenge clock.
    cfg = b.encoded(h.config)
    with pytest.raises(b.Rejected, match="CHALLENGE_CLOCK"):
        b.receiver(cfg, b.digest(cfg), h.qenv, h.qa, h.modules, **h.kw)
    assert not (h.qa / "costflow-derived-qa-approval/approval.json").exists()


def test_closed_workflow_permissions_embedded_hashes_and_templates():
    candidate = ROOT / "candidate"
    bridge_raw = BRIDGE.read_bytes()
    input_raw = (candidate / "scripts/qa/exact-run/input_delivery.py").read_bytes()
    assert b.digest(bridge_raw).encode() in input_raw
    assert b"issues/" not in bridge_raw and b"delivery_comment" not in bridge_raw
    for path in (candidate / ".github/workflows").glob("*.yml"):
        workflow = yaml.safe_load(path.read_text())
        assert workflow["permissions"] == {}
        job = next(iter(workflow["jobs"].values()))
        assert job["if"] is False and job["permissions"] == {"actions": "read"}
        body = "\n".join(step.get("run", "") for step in job["steps"])
        assert base64.b64encode(bridge_raw).decode() in body and b.digest(bridge_raw) in body
        if "approval-owner" not in path.name:
            assert base64.b64encode(input_raw).decode() in body and b.digest(input_raw) in body
        # Existing QA report/challenge uploads use the action's default false;
        # readiness and issuer packet uploads retain explicit false.
        assert all(step.get("with", {}).get("overwrite", False) is False for step in job["steps"]
                   if step.get("uses", "").startswith("actions/upload-artifact@"))
    disabled = b.decode((candidate / "scripts/qa/exact-run/owner-delivery-authorization.disabled.json").read_bytes())
    assert disabled["delivery_approved"] is disabled["unattended_allowed"] is False
    assert b.main(["intent", "--controller-root", str(ROOT)]) == 2
