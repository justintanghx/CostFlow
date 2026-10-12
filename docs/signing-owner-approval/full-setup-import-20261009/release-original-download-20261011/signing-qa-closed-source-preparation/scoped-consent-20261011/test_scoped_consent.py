"""Inert pre-run scope tests using actual controller validators and fake GitHub I/O."""

import ast
import copy
import hashlib
import datetime as datetime_module
import importlib.util
import io
import json
import re
import os
import socket
import subprocess
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parent
PROJECT = next(p for p in ROOT.parents if (p / "scripts/cloud_qa_verification_trust.py").is_file())
BRIDGE = ROOT / "candidate/scripts/qa/exact-run/exact_run_delivery.py"


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


b = module("scoped_bridge", BRIDGE)
fixtures = module("original_inert_protocol_fixtures", ROOT.parent / "ready-before-challenge-20261011/test_ready_protocol.py")
fixtures.b, fixtures.BRIDGE = b, BRIDGE


def controller_validators():
    # Extract the exact pure production definitions, avoiding native adapter imports.
    tree = ast.parse((PROJECT / "scripts/cloud_qa_verification_trust.py").read_text())
    names = {"scoped_utc", "validate_scoped_grant", "validate_qa_scope", "validate_slot", "validate_runtime_binding",
             "approval_path", "bound_approval"}
    constants = {"SCOPE_LIMITS", "CONTEXT_KEYS", "PIN_KEYS", "SCOPE_KEYS", "GRANT_KEYS", "QA_SCOPE_KEYS", "LIMITS"}
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names
             or isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in constants for t in node.targets)]
    def require(condition, code):
        b.require(condition, "QA_TRUST_" + code)
    ns = {"re": re, "os": os, "Path": Path, "ROOT": PROJECT, "require": require, "PUBLIC_ROOT_SHA256": "d" * 64,
          "gate": SimpleNamespace(_hex=b.hex_value)}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "<actual-controller-pure-scope-validators>", "exec"), ns)
    return ns


@pytest.fixture(autouse=True)
def no_external_effects(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("Network/process/native effects prohibited")
    monkeypatch.setattr(socket, "socket", fail)
    monkeypatch.setattr(socket, "create_connection", fail)
    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(subprocess, "Popen", fail)


class Harness(fixtures.Harness):
    def __init__(self, tmp):
        super().__init__(tmp)
        self.config.pop("delivery_issue_number")
        self.config["schema"] = "costflow.qa_exact_run_receiver_pin.v4"
        self.validators = controller_validators()
        for name in ("validate_scoped_grant", "validate_qa_scope", "validate_slot", "validate_runtime_binding"):
            setattr(self.trust, name, self.validators[name])
        self.trust.LIMITS = self.validators["LIMITS"]
        for role, rid, wid, number in [("qa", 11, 101, 31), ("issuer", 22, 202, 9)]:
            self.config[role + "_pin"].update(workflow_id=wid, run_number=number)
            self.runs[rid].update(workflow_id=wid, run_number=number)
            (self.qenv if role == "qa" else self.ienv)["GITHUB_RUN_NUMBER"] = str(number)
        self.extra_runs = []
        self.bad_workflow = False
        self.incomplete_history = False
        self.make_scope()

    def open(self, url, headers, timeout):
        assert "/issues" not in url
        route = url.split(b.REPOSITORY + "/", 1)[1]
        if route.startswith("actions/workflows/"):
            part = route.split("/")[2]
            if part.isdigit():
                wid = int(part)
                pin = next(self.config[k] for k in ("qa_pin", "issuer_pin") if self.config[k]["workflow_id"] == wid)
                if "/runs" not in route:
                    data = {"id": wid if not self.bad_workflow else wid + 1, "path": pin["workflow_path"], "state": "active"}
                else:
                    rows = [copy.deepcopy(r) for r in [*self.runs.values(), *self.extra_runs] if r["workflow_id"] == wid]
                    data = {"total_count": len(rows) + int(self.incomplete_history), "workflow_runs": rows}
                self.calls.append(route)
                return SimpleNamespace(status=200, headers={}, stream=io.BytesIO(json.dumps(data).encode()))
        return super().open(url, headers, timeout)

    @staticmethod
    def raw(value):
        return (" \n" + json.dumps(value, indent=1) + "\n\n").encode()

    def make_scope(self):
        approved = (self.start - timedelta(seconds=60)).isoformat().replace("+00:00", "Z")
        qa_scope = {"repository": b.REPOSITORY, "event": "workflow_dispatch", "workflow_sha": self.config["qa_pin"]["commit"],
                    "ref": self.config["qa_pin"]["ref"], "actor": b.OWNER, "triggering_actor": b.OWNER, "attempt": 1,
                    "account_policy": "actual-account-of-pinned-hosted-job"}
        app = {"commit": "e" * 40, "tree": "f" * 40, "release_version": "2.4.7-rc.1", "python": "3.13.7",
               "lock_manifest_sha256": "9" * 64}
        q = json.loads((PROJECT / "scripts/cloud_qa_verification_approval.disabled.json").read_text())
        q.update(enabled=True, temporary_current_user_root_approved=True, windows_rehearsal_qualified=True, pending=[],
                 source=app, implementation={**b.CONTROLLER, "code": {"inert": "0" * 64}}, profile_sha256="c" * 64,
                 root={"inert": "original-package"}, qa_scope=qa_scope, scope_id="8" * 64, approved_utc=approved,
                 public_root={"path": "/inert/ca", "bytes": 123, "sha256": "d" * 64})
        o = json.loads((PROJECT / "scripts/cloud_windows_outer_approval.disabled.json").read_text())
        o.update(enabled=True, installer_execution_allowed=True, machine_public_trust_mutation_allowed=True,
                 owner_elevation_approved=True, owner_interaction_approved=True, limits=self.outer.LIMITS,
                 source=app, controller_source=b.CONTROLLER, public_root_sha256="d" * 64)
        self.parts = {"qa-approval.json": self.raw(q), "outer-approval.json": self.raw(o)}
        (self.trust.ROOT / self.trust.TEMPLATE).write_bytes(self.raw(q))
        (self.outer.ROOT / "scripts/cloud_windows_outer_approval.disabled.json").write_bytes(self.raw(o))
        self.scope = {"schema": "costflow.qa_exact_run_delivery_authorization.v3", "delivery_approved": True,
                      "qualification_bridge_only": True, "unattended_allowed": False, "mechanical_binding_allowed": True,
                      "signing_allowed": False, "production_allowed": False, "scope_id": "8" * 64,
                      "controller_source": b.CONTROLLER, "product_source": app, "delivery_code_sha256": b.digest(BRIDGE.read_bytes()),
                      "issuer_pin": self.config["issuer_pin"], "qa_pin": self.config["qa_pin"],
                      "allocation": {role: {key: self.config[role + "_pin"][key] for key in ("workflow_id", "run_number")}
                                     for role in ("qa", "issuer")},
                      "qa_scope": qa_scope, "input_hashes": {"current": "b" * 64, "profile": "c" * 64},
                      "approval_hashes": {"qa": b.digest(self.parts["qa-approval.json"]), "outer": b.digest(self.parts["outer-approval.json"])},
                      "owner_batch_sha256": "a" * 64, "approved_utc": approved,
                      "expires_utc": (self.start + timedelta(seconds=3600)).isoformat().replace("+00:00", "Z"),
                      "limits": copy.deepcopy(self.validators["SCOPE_LIMITS"])}
        self.freeze()

    def freeze(self):
        self.parts["owner-authorization.json"] = self.raw(self.scope)
        sha = b.digest(self.parts["owner-authorization.json"])
        self.config["owner_authorization_sha256"] = sha
        self.qenv["OWNER_AUTHORIZATION_SHA256"] = self.ienv["OWNER_AUTHORIZATION_SHA256"] = sha
        for root, role in ((self.qa, "receiver"), (self.issuer, "owner")):
            path = root / ("costflow-qa-exact-run-" + role)
            path.mkdir(exist_ok=True)
            (path / "owner-authorization.json").write_bytes(self.parts["owner-authorization.json"])
        path = self.issuer / "costflow-qa-exact-run-owner/material"
        path.mkdir(exist_ok=True)
        for name, raw in self.parts.items():
            (path / name).write_bytes(raw)

    def prepared(self):
        self.prepare()
        self.barrier()
        self.challenge()

    def issue(self):
        return b.issuer_wait(self.config, self.ienv, self.issuer, self.modules, **self.kw)

    def receive(self):
        cfg = b.encoded(self.config)
        return b.receiver(cfg, b.digest(cfg), self.qenv, self.qa, self.modules, **self.kw)


def test_pre_run_frozen_approval_and_distinct_binding_complete_roundtrip(tmp_path):
    h = Harness(tmp_path)
    originals = copy.deepcopy(h.parts)
    approved = h.scope["approved_utc"]
    h.prepared()
    original_clock = h.qenv["COSTFLOW_QA_CHALLENGE_STARTED_UTC"]
    h.kw["pause"] = lambda _: pytest.fail("No post-challenge owner decision or polling")
    receipt = h.issue()
    assert receipt["approved_utc"] == approved
    assert b.utc(approved) < b.utc(original_clock) <= b.utc(receipt["bound_utc"])
    h.complete_issuer()
    admission = h.receive()
    assert admission["challenge_started_utc"] == original_clock
    assert admission["approved_utc"] == approved and admission["bound_utc"] == receipt["bound_utc"]
    for name, raw in originals.items():
        assert (h.issuer / "costflow-qa-exact-run-owner/packet" / name).read_bytes() == raw
    assert (h.qa / "costflow-derived-qa-approval/approval.json").read_bytes() == originals["qa-approval.json"]
    assert (h.qa / "costflow-exact-run-delivery/owner-authorization.json").read_bytes() == originals["owner-authorization.json"]
    assert h.parts == originals
    with pytest.raises(b.Rejected, match="LOCAL_REPLAY"):
        h.receive()


@pytest.mark.parametrize("role", ["qa", "issuer"])
def test_other_run_cannot_reuse_scope_even_with_fresh_local_files(tmp_path, role):
    h = Harness(tmp_path)
    rid = 11 if role == "qa" else 22
    h.runs[rid]["run_number"] += 1
    with pytest.raises(b.Rejected, match="RUN_PROVENANCE"):
        h.prepare()
    assert not (h.qa / "costflow-exact-run-delivery/challenge.claim").exists()


@pytest.mark.parametrize("role", ["qa", "issuer"])
def test_distinct_second_run_identity_and_fresh_workspace_cannot_consume_same_body(tmp_path, role):
    h = Harness(tmp_path)
    original_scope = h.parts["owner-authorization.json"]
    old, new = (11, 33) if role == "qa" else (22, 44)
    run = h.runs.pop(old); run.update(id=new, run_number=run["run_number"] + 1); h.runs[new] = run
    job = h.jobs.pop(old); job.update(run_id=new); h.jobs[new] = job
    env = h.qenv if role == "qa" else h.ienv
    env.update(GITHUB_RUN_ID=str(new), GITHUB_RUN_NUMBER=str(run["run_number"]))
    assert not (h.qa / "costflow-exact-run-delivery").exists()
    assert not (h.issuer / "costflow-qa-exact-run-owner/issuer-ready.claim").exists()
    with pytest.raises(b.Rejected, match="HOST|RUN_PROVENANCE"):
        h.prepare()
    assert h.parts["owner-authorization.json"] == original_scope
    assert not (h.issuer / "costflow-qa-exact-run-owner/packet").exists()


@pytest.mark.parametrize("role", ["qa", "issuer"])
def test_concurrent_duplicate_slot_evidence_rejects(tmp_path, role):
    h = Harness(tmp_path)
    row = copy.deepcopy(h.runs[11 if role == "qa" else 22])
    row["id"] = 33
    h.extra_runs.append(row)
    with pytest.raises(b.Rejected, match="SLOT_ALREADY_CONSUMED"):
        h.prepare()


def test_distinct_concurrent_slot_is_not_a_second_authorized_invocation(tmp_path):
    h = Harness(tmp_path)
    other = copy.deepcopy(h.runs[11])
    other.update(id=33, run_number=32)
    h.extra_runs.append(other)
    h.prepared()  # The exact approved slot remains valid.
    with pytest.raises(b.Rejected, match="ONE_RUN_SLOT"):
        h.trust.validate_slot(h.scope, "qa", other)


@pytest.mark.parametrize("change,code", [("legacy", "SCOPE_SCHEMA"), ("future", "SCOPE_TIME"),
                                       ("expiry", "SCOPE_TIME"), ("unattended", "SCOPE_AUTHORITY"),
                                       ("production", "SCOPE_AUTHORITY"), ("source", "SCOPE_SOURCE"),
                                       ("scope_actor", "QA_SCOPE"), ("allocation_bool", "SCOPE_PIN")])
def test_scope_changes_and_legacy_approval_never_silently_reinterpreted(tmp_path, change, code):
    h = Harness(tmp_path)
    if change == "legacy":
        h.scope["schema"] = "costflow.qa_exact_run_delivery_authorization.v2"
    elif change == "future":
        h.scope["approved_utc"] = (h.start + timedelta(seconds=100)).isoformat().replace("+00:00", "Z")
    elif change == "expiry":
        h.scope["expires_utc"] = h.start.isoformat().replace("+00:00", "Z")
    elif change in {"unattended", "production"}:
        h.scope[change + "_allowed"] = True
    elif change == "source":
        h.scope["controller_source"] = {"commit": "0" * 40, "tree": "1" * 40}
    elif change == "scope_actor":
        h.scope["qa_scope"]["actor"] = "other"
    elif change == "allocation_bool":
        h.scope["qa_pin"]["run_number"] = True
    h.freeze()
    with pytest.raises(b.Rejected, match=code):
        h.prepare()


@pytest.mark.parametrize("name", ["qa-approval.json", "outer-approval.json", "owner-authorization.json"])
def test_original_approval_byte_drift_rejects_before_challenge(tmp_path, name):
    h = Harness(tmp_path)
    path = h.issuer / "costflow-qa-exact-run-owner/material" / name
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(b.Rejected, match="MATERIAL_HASH"):
        h.prepare()


@pytest.mark.parametrize("case,code", [("workflow", "WORKFLOW_ID"), ("history", "COLLECTION_CAP"),
                                       ("attempt", "RUN_PROVENANCE"), ("ref", "RUN_PROVENANCE")])
def test_official_identity_and_complete_admission_evidence_required(tmp_path, case, code):
    h = Harness(tmp_path)
    if case == "workflow": h.bad_workflow = True
    if case == "history": h.incomplete_history = True
    if case == "attempt": h.runs[11]["run_attempt"] = 2
    if case == "ref": h.runs[11]["head_branch"] = "foreign"
    with pytest.raises(b.Rejected, match=code): h.prepare()


@pytest.mark.parametrize("case,code", [("sid", "CHALLENGE"), ("cancel", "LIVE_RUN"),
                                       ("stale", "READY_STALE"), ("timeout", "CHALLENGE_CLOCK")])
def test_original_sid_cancellation_freshness_and_clock_rejections(tmp_path, case, code):
    h = Harness(tmp_path)
    h.prepared()
    if case == "cancel":
        h.runs[11].update(status="completed", conclusion="cancelled")
        with pytest.raises(b.Rejected, match=code): h.issue()
    elif case == "stale":
        h.t = 142
        with pytest.raises(b.Rejected, match=code): h.issue()
    else:
        h.issue(); h.complete_issuer()
        if case == "sid": h.trust.account_sid = lambda: "S-1-5-21-999"
        if case == "timeout": h.t = 141
        with pytest.raises(b.Rejected, match=code): h.receive()


@pytest.mark.parametrize("change,code", [("approval_time", "BINDING_SCHEMA"), ("binding_time", "BINDING_TIME"),
                                       ("admission_clock", "ADMISSION_TIME"), ("grant_hash", "BINDING_SCHEMA"),
                                       ("qa_slot", "ALLOCATION"), ("batch_expiry", "ADMISSION_TIME")])
def test_controller_consumer_rejects_forged_or_replayed_binding(tmp_path, change, code):
    h = Harness(tmp_path)
    h.prepared(); receipt = h.issue(); h.complete_issuer(); admission = h.receive()
    admission = {k: v for k, v in admission.items() if not k.startswith("_")}
    if change == "approval_time": receipt["approved_utc"] = receipt["bound_utc"]
    if change == "binding_time": receipt["bound_utc"] = h.scope["approved_utc"]
    if change == "admission_clock": admission["challenge_started_utc"] = (h.now() + timedelta(seconds=2)).isoformat().replace("+00:00", "Z")
    if change == "grant_hash": receipt["owner_authorization_sha256"] = "0" * 64
    if change == "qa_slot": receipt["allocation"]["qa"]["run_number"] += 1
    if change == "batch_expiry": h.t = 1171
    with pytest.raises(b.Rejected, match=code):
        h.trust.validate_runtime_binding(h.scope, receipt, admission, h.qenv, h.now(), h.config["owner_authorization_sha256"])


def test_batch_clock_and_native_cleanup_algorithms_are_preserved():
    assert b.WINDOW_SECONDS == 60 and b.WORK_SECONDS == 1170
    assert b.main(["intent", "--controller-root", str(PROJECT)]) == 2


@pytest.mark.parametrize("case", ["positive", "scope_drift", "receipt_drift", "admission_drift", "live_sid", "legacy_qa"])
def test_real_controller_file_consumer_requires_hash_bound_separate_evidence(tmp_path, monkeypatch, case):
    h = Harness(tmp_path)
    h.prepared(); receipt = h.issue(); h.complete_issuer(); admission = h.receive()
    persisted = {k: v for k, v in admission.items() if not k.startswith("_")}
    env = {**h.qenv, "RUNNER_TEMP": str(h.qa), "FROZEN_SOURCE_SHA": b.CONTROLLER["commit"],
           "FROZEN_SOURCE_TREE": b.CONTROLLER["tree"], "COSTFLOW_QA_TRUST_APPROVAL_SHA256": h.scope["approval_hashes"]["qa"],
           "COSTFLOW_QA_BINDING_SHA256": b.digest(b.encoded(receipt)), "COSTFLOW_QA_ADMISSION_SHA256": b.digest(b.encoded(persisted))}
    ns = h.validators
    ns["account_sid"] = lambda: "S-1-5-21-999" if case == "live_sid" else "S-1-5-21-123"
    def ordinary(path):
        b.require(path.is_file() and not path.is_symlink(), "ORDINARY")
    def selected_json(path, expected):
        raw = path.read_bytes()
        b.require(hashlib.sha256(raw).hexdigest() == expected, "FILE_HASH")
        return json.loads(raw)
    ns["gate"] = SimpleNamespace(_hex=b.hex_value, _ordinary=ordinary, _json=selected_json)
    clock = h.now()
    class Clock(datetime_module.datetime):
        @classmethod
        def now(cls, tz=None):
            return clock
    monkeypatch.setattr(datetime_module, "datetime", Clock)
    if case in {"scope_drift", "receipt_drift", "admission_drift"}:
        name = {"scope_drift": "owner-authorization.json", "receipt_drift": "delivery-receipt.json", "admission_drift": "ready.json"}[case]
        path = h.qa / "costflow-exact-run-delivery" / name
        path.write_bytes(path.read_bytes() + b" ")
    if case == "legacy_qa":
        path = h.qa / "costflow-derived-qa-approval/approval.json"
        value = json.loads(path.read_bytes()); value["schema"] = "costflow.qa_verification_trust_approval.v1"
        raw = h.raw(value); path.write_bytes(raw); env["COSTFLOW_QA_TRUST_APPROVAL_SHA256"] = b.digest(raw)
    if case == "positive":
        selected, context, proof = ns["bound_approval"](env)
        assert selected["approved_utc"] == h.scope["approved_utc"]
        assert context["run_id"] == "11" and set(proof) == {"qa", "scope", "receipt", "admission"}
    else:
        with pytest.raises(b.Rejected, match="ACCOUNT" if case == "live_sid" else "AUTHORITY" if case == "legacy_qa" else "FILE_HASH"):
            ns["bound_approval"](env)


def test_human_approval_must_precede_original_job_start(tmp_path):
    h = Harness(tmp_path)
    h.scope["approved_utc"] = (h.start + timedelta(seconds=2)).isoformat().replace("+00:00", "Z")
    h.freeze()
    with pytest.raises(b.Rejected, match="PRIOR_SCOPE_BINDING"):
        h.prepare()


@pytest.mark.parametrize("case,code", [("workflow_ref", "HOST"), ("checkout", "HOST"),
                                       ("cleanup_expiry", "BINDING_TIME"), ("typed_slot", "ALLOCATION")])
def test_binding_requires_exact_host_and_scope_coverage_through_cleanup(tmp_path, case, code):
    h = Harness(tmp_path)
    h.prepared(); receipt = h.issue(); h.complete_issuer(); admission = h.receive()
    admission = {k: v for k, v in admission.items() if not k.startswith("_")}
    if case == "workflow_ref": h.qenv["GITHUB_WORKFLOW_REF"] += "-foreign"
    if case == "checkout": h.qenv["GITHUB_SHA"] = "0" * 40
    if case == "cleanup_expiry": h.scope["expires_utc"] = (h.start + timedelta(seconds=1199)).isoformat().replace("+00:00", "Z")
    if case == "typed_slot": receipt["allocation"]["qa"]["run_number"] = True
    with pytest.raises(b.Rejected, match=code):
        h.trust.validate_runtime_binding(h.scope, receipt, admission, h.qenv, h.now(), h.config["owner_authorization_sha256"])
