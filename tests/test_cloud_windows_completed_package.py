"""LOCAL API TEST DOUBLE only: no reviewed intake, API, Windows or installer run.

These inert bytes isolate its published Path-returning consumer boundary; they
do not satisfy the actual owner's authenticated package graph or native checks.
test_cloud_completed_package_integration exercises the combined Python modules
with separately identified GitHub/native doubles.
"""

import copy
import io
import json
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_outer_acceptance as outer
from scripts import release_signing_preflight as gate
from tests import test_cloud_windows_payload_functional as original

synthetic_intake = original.synthetic_intake
hosted = original.hosted


def identity(path):
    return {"bytes": path.stat().st_size, "sha256": qa.digest(path)}


def write(path, value):
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


@pytest.fixture
def completed_consumer(synthetic_intake, hosted, tmp_path, monkeypatch):
    input_path, archive, baseline = synthetic_intake(current=True)
    binding = json.loads(input_path.read_bytes())["binding"]
    source = {"commit": "c" * 40, "tree": "d" * 40}
    current = {"sha256": "f" * 64, "input": {"controller_source": source, "binding": binding,
        "receipts": {name: dict(zip(("bytes", "sha256", "schema"), row, strict=True)) for name, row in qa.PAYLOAD_QA_RECEIPTS.items()}}}
    policy = tmp_path / "inert-policy.json"
    policy.write_bytes(b"local double policy; never installed")
    request = {"policy_path": policy, "policy_sha256": qa.digest(policy), "owner_run_id": 901,
               "artifact_id": 902, "artifact_sha256": "e" * 64}
    approval = tmp_path / "inert-approval.json"
    approval.write_bytes(b"local double approval; never installed")
    qa_approval = tmp_path / "costflow-derived-qa-approval/approval.json"
    qa_approval.parent.mkdir()
    # Deliberately not an authority schema or approved policy; only a local API double.
    write(qa_approval, {"schema": "local.api_test_double.not_authority",
        "qa_context": {"account_sid": "S-1-5-21-101", "run_id": "903"}})
    state = SimpleNamespace(change=None, calls=[], flows=[], source=source, binding=binding,
        request=request, current=current, root=tmp_path / "owned-qa", baseline=baseline,
        qa_approval=qa_approval, preexisting=False, original_outer_entry=outer.run_outer_functional)
    monkeypatch.setenv("GITHUB_REPOSITORY", "justintanghx/CostFlow-Signing")
    monkeypatch.setenv("GITHUB_TOKEN", "local inert token sentinel")
    monkeypatch.setenv("COSTFLOW_SOURCE_READ_TOKEN", "local inert token sentinel")
    monkeypatch.setenv("COSTFLOW_QA_TRUST_APPROVAL_SHA256", qa.digest(qa_approval))
    monkeypatch.setenv("GITHUB_RUN_ID", "903")
    monkeypatch.setattr(qa, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(qa.cloud_dev, "check_source", lambda **pins: None if pins == source else pytest.fail("Source substituted"))
    monkeypatch.setattr(original.acquisition, "payload_qa_host", lambda *_: None)
    monkeypatch.setattr(original.packer, "pack_verified_payload", lambda *_a, **_k: pytest.fail("QA must not repack"))
    monkeypatch.setattr(qa, "payload_checkpoint_options", lambda *_a: pytest.fail("No producer controller restoration"))
    monkeypatch.setattr(qa, "functional_native_flow", lambda *_a, **_k: pytest.fail("Completed mode must enter outer continuation"))
    monkeypatch.setattr(qa, "observe_functional_pe", lambda *_a, **_k: None)

    def consume(policy_path, policy_sha256, owner_run_id, artifact_id, artifact_sha256, destination, *, deadline):
        assert {"policy_path": policy_path, "policy_sha256": policy_sha256, "owner_run_id": owner_run_id,
                "artifact_id": artifact_id, "artifact_sha256": artifact_sha256} == request
        assert "GITHUB_TOKEN" in qa.os.environ  # acquisition token survives until the read-only intake
        assert destination.parent.is_dir() and not destination.exists()
        assert 0 < deadline - qa.time.monotonic() < 1170
        assert json.loads((state.root / "reports/summary.json").read_bytes())["passed"] is False
        state.calls.append((destination, deadline))
        destination.mkdir()
        (destination / "download.pending").write_bytes(b"partial acquisition")
        if state.change in {"intake_rejected", "unlink_failed", "linked_partial", "cleanup_expired", "cancelled"}:
            if state.change == "linked_partial":
                (destination / "foreign-link").symlink_to(policy)
            if state.change == "cleanup_expired":
                monkeypatch.setattr(qa.time, "monotonic", lambda: deadline + 30)
            if state.change == "cancelled":
                raise KeyboardInterrupt("inert cancellation")
            raise RuntimeError("private API body must not be published")
        directory = destination / "verified"
        packages = directory / "packages"
        packages.mkdir(parents=True)
        with zipfile.ZipFile(archive) as incoming:
            inner = incoming.read("costflow-fixed-result.zip")
        with zipfile.ZipFile(io.BytesIO(inner)) as incoming:
            for name in incoming.namelist():
                if name.startswith("payload/"):
                    path = directory / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(incoming.read(name))
        version = binding["source"]["release_version"]
        for name in ("CostFlow-win-Setup.exe", f"CostFlow-{version}-full.nupkg", "CostFlow-win-Portable.zip",
                     "releases.win.json", f"CostFlow-Full-Setup-{version}.exe"):
            (packages / name).write_bytes(("inert, never execute " + name).encode())
        stub_path = directory / "evidence/stub/signed/CostFlow_ExecutionStub.exe"
        stub_path.parent.mkdir(parents=True)
        stub_path.write_bytes(b"stub")
        stub = {"path": "CostFlow_ExecutionStub.exe", **identity(stub_path)}
        sealed = {"schema": "costflow.wrapper_pack_readback.v1", "signature_import_verified": True,
            "invocation": "inert producer identity", "plan_sha256": "b" * 64, "stub_event_sha256": "c" * 64,
            "setup_event_sha256": "d" * 64, "release_qualified": False, "promotion_allowed": False,
            **{role: identity(packages / name) for role, name in (("setup", "CostFlow-win-Setup.exe"),
               ("full", f"CostFlow-{version}-full.nupkg"), ("feed", "releases.win.json"))}}
        full = {"schema": "costflow.full_setup_readback.v1", "succeeded": True, "temporary_cleanup_complete": True,
            "full_setup_signature_import_verified": True, "invocation": sealed["invocation"], "source": binding["source"],
            "version": version, "readback": {"nested": {"pack_readback": sealed}}, "installer_executed": False,
            "trust_store_changed": False, "release_qualified": False, "promotion_allowed": False,
            "plan_sha256": "e" * 64, "completion_sha256": "f" * 64,
            "signed": identity(packages / f"CostFlow-Full-Setup-{version}.exe")}
        packed = {"version": version, "pack_calls": 1, "patch_calls": 0, "installer_executed": False,
            "packages": [row for row in gate.inventory_rows(packages) if row["path"] != f"CostFlow-Full-Setup-{version}.exe"],
            "generated_setup_signing_qualified": False, "wrapper_import": sealed, "full_setup_import": full,
            "readback": {"fixture_files": [stub], "generated_stub_sha256": stub["sha256"], "generated_stub_signing_qualified": False}}
        evidence = directory / "evidence"
        evidence.mkdir(exist_ok=True)
        write(evidence / "pack-readback.json", packed)
        manifest_path = directory / "package-manifest.json"
        manifest = {"schema": "costflow.derived_package_manifest.v1", "source": binding["source"],
            "profile_sha256": policy_sha256, "pack_calls": 1, "compile_calls": 1, "roles": ["stub", "setup", "full_setup"],
            "files": gate.inventory_rows(directory), "root": {"root_run_id": str(binding["run_id"]),
            "root_artifact_id": binding["artifact"]["artifact_id"], "root_artifact_sha256": binding["artifact"]["verified_download_sha256"],
            "stage_run_id": str(owner_run_id), "request": binding["unsigned_build_request"]},
            "installer_executed": False, "product_acceptance_qualified": False, "release_qualified": False, "promotion_allowed": False}
        if state.change == "root_substitution":
            manifest["root"]["root_run_id"] = "999"
        write(manifest_path, manifest)
        intake_path = destination / "intake-readback.json"
        trust_path = destination / "qa-trust-readback.json"
        write(trust_path, {"confirmed": True, "baseline_preserved": True, "introduced_absent": True,
            "store_closed": True, "deleted_contexts": 0 if state.preexisting else 1,
            "preexisting": state.preexisting, "approval": {"path": str(qa_approval), **identity(qa_approval)},
            "account_sid": "S-1-5-21-101", "qa_run_id": "903", "verifier_processes": 8})
        intake = {"schema": "costflow.signed_package_intake.v1", "source": binding["source"], "owner_run_id": str(owner_run_id),
            "artifact_id": artifact_id, "artifact": {"bytes": 1, "sha256": artifact_sha256}, "manifest": identity(manifest_path),
            "original_api_acquisition": True, "completed_package_verified": True, "pack_calls": 0, "controller_restored": False,
            "qa_trust": identity(trust_path),
            "installer_executed": False, "product_acceptance_qualified": False, "release_qualified": False, "promotion_allowed": False}
        if state.change == "intake_pack_claim":
            intake["pack_calls"] = 1
        write(intake_path, intake)
        result = {"source": copy.deepcopy(binding["source"]), "version": version, "payload_dir": directory / "payload",
            "packages_dir": packages, "setup_path": packages / "CostFlow-win-Setup.exe",
            "full_setup_path": packages / f"CostFlow-Full-Setup-{version}.exe", "package_manifest": manifest_path, "intake_readback": intake_path}
        if state.change == "source_substitution":
            result["source"]["commit"] = "0" * 40
        elif state.change == "string_path":
            result["setup_path"] = str(result["setup_path"])
        elif state.change == "payload_drift":
            (result["payload_dir"] / "CostFlow.exe").write_bytes(b"inert substituted payload")
        elif state.change == "package_drift":
            result["full_setup_path"].write_bytes(b"inert changed outer")
        elif state.change == "evidence_drift":
            (evidence / "pack-readback.json").write_bytes(b"changed evidence")
        elif state.change in {"manifest_oversize", "intake_oversize"}:
            result["package_manifest" if state.change == "manifest_oversize" else "intake_readback"].write_bytes(b"x" * (gate.MAX_JSON + 1))
        state.acquired = result
        return result

    # This test-only module must never be delivered as scripts/cloud_signed_package_intake.py.
    monkeypatch.setitem(sys.modules, "scripts.cloud_signed_package_intake", SimpleNamespace(consume_signed_package=consume))

    def flow(context, packed, root, controls, started, policy_path, policy_sha256, current_input, confirmation):
        assert controls == source and current_input is current and confirmation == outer.CONFIRMATION
        assert policy_path == approval and policy_sha256 == qa.digest(approval)
        assert "GITHUB_TOKEN" not in qa.os.environ and "COSTFLOW_SOURCE_READ_TOKEN" not in qa.os.environ
        assert state.calls[0][1] == started + 1170  # no restarted clock after intake
        assert packed["pack_calls"] == 1 and packed["completed_package"]["full_setup_path"] == state.acquired["full_setup_path"]
        if state.change == "post_intake_drift":
            state.acquired["full_setup_path"].write_bytes(b"inert drift just before execution")
        manifest = qa.payload_pack_manifest(context, packed, controls)
        assert manifest["wrapper_signed"] and manifest["full_setup_signature_import_verified"]
        state.flows.append(root)
        stages = dict.fromkeys(("candidate_first_install", "ordinary_setup_upgrade", "baseline_for_setup", "baseline_for_shipping",
            "login_update_preflight", "shipping_update_now", "automatic_restart", "second_cold_gui", "profile_preserved", "cleanup"), "passed")
        diagnostic = qa.diagnostic_state()
        diagnostic["owned_cleanup_completed"] = True
        if state.change == "process_cleanup_failed":
            diagnostic.update(owned_cleanup_completed=False, cleanup_failures=1)
            stages["cleanup"] = "failed"
        return {"passed": state.change is None, "stages": stages, "owned_process_cleanup": diagnostic,
                "trust_cleanup": {"confirmed": state.change != "trust_cleanup_failed"},
                "full_setup_installer_executed": True, "installer_completed_count": 2}
    monkeypatch.setattr(outer, "run_outer_functional", flow)
    def run(**kwargs):
        start = datetime.now(UTC) - timedelta(seconds=13)
        return qa.run_payload_functional(binding, archive, *baseline, str(state.root), source, qa.PAYLOAD_QA_CONFIRM,
            start.isoformat(), current_input=current, completed_package=request,
            outer_approval=approval, outer_approval_sha256=qa.digest(approval), outer_confirmation=outer.CONFIRMATION, **kwargs)
    state.run = run
    return state


@pytest.mark.parametrize("change", [None, "process_cleanup_failed", "trust_cleanup_failed"])
def test_completed_mode_never_packs_and_propagates_outer_terminal(completed_consumer, change):
    state = completed_consumer
    state.change = change
    result = state.run()
    assert result["passed"] is (change is None)
    assert result["qa_pack_calls"] == 0 and result["producer_pack_calls"] == 1
    assert len(state.calls) == len(state.flows) == 1
    assert result["full_setup_installer_executed"] is True and result["installer_completed_count"] == 2
    assert result["outer_terminal_received"] is True
    assert result["trust_cleanup"]["confirmed"] is (change != "trust_cleanup_failed")
    assert result["stages"]["cleanup"] == ("passed" if change is None else "failed")
    assert result["summary"]["bytes"] <= 65536 and result["retention_days_required"] == 1
    assert result["release_qualified"] is result["complete_installer_chain_qualified"] is False
    report = json.loads((state.root / "reports/summary.json").read_bytes())
    assert report["passed"] == result["passed"] and "trust_store_changed" not in report


def rewrite_qa_trust(state, change, *, rebind=True):
    """Mutate only local API-double evidence, never an authority or native store."""
    intake_path = state.acquired["intake_readback"]
    path = intake_path.with_name("qa-trust-readback.json")
    trust = json.loads(path.read_bytes())
    fields = {"confirmed_false": ("confirmed", False), "baseline_false": ("baseline_preserved", False),
        "introduced_false": ("introduced_absent", False), "closed_false": ("store_closed", False),
        "confirmed_integer": ("confirmed", 1), "deleted_negative": ("deleted_contexts", -1),
        "deleted_two": ("deleted_contexts", 2), "deleted_bool": ("deleted_contexts", True),
        "preexisting_nonbool": ("preexisting", 0), "deleted_consistency": ("deleted_contexts", 0),
        "zero_verifiers": ("verifier_processes", 0), "too_many_verifiers": ("verifier_processes", 33),
        "bool_verifiers": ("verifier_processes", True), "list_verifiers": ("verifier_processes", []),
        "bad_sid": ("account_sid", "invalid"), "wrong_sid": ("account_sid", "S-1-5-21-202"),
        "wrong_qa_run": ("qa_run_id", "901"), "run_number": ("qa_run_id", 903),
        "max_verifiers": ("verifier_processes", 32)}
    if change in fields:
        name, value = fields[change]
        trust[name] = value
    elif change == "extra_field":
        trust["owner_approved"] = True
    elif change == "missing_field":
        del trust["introduced_absent"]
    elif change == "approval_path":
        trust["approval"]["path"] = str(state.request["policy_path"])
    elif change == "approval_hash":
        trust["approval"]["sha256"] = "0" * 64
    elif change == "approval_bytes":
        trust["approval"]["bytes"] += 1
    elif change == "approval_missing_key":
        del trust["approval"]["bytes"]
    write(path, trust)
    if change == "missing_file":
        path.unlink()
        return
    if change == "linked_file":
        path.unlink()
        path.symlink_to(state.qa_approval)
        return
    if change == "oversize":
        path.write_bytes(b"x" * (gate.MAX_JSON + 1))
    if rebind:
        intake = json.loads(intake_path.read_bytes())
        intake["qa_trust"] = identity(path)
        if change == "unbound":
            del intake["qa_trust"]
        elif change == "proof_bytes":
            intake["qa_trust"]["bytes"] += 1
        elif change == "proof_boolean":
            intake["qa_trust"]["bytes"] = True
        elif change == "proof_extra":
            intake["qa_trust"]["accepted"] = True
        write(intake_path, intake)


@pytest.mark.parametrize("change", ["confirmed_false", "baseline_false", "introduced_false", "closed_false",
    "confirmed_integer", "deleted_negative", "deleted_two", "deleted_bool", "preexisting_nonbool", "deleted_consistency",
    "extra_field", "missing_field", "zero_verifiers", "too_many_verifiers", "bool_verifiers", "list_verifiers",
    "bad_sid", "wrong_sid", "wrong_qa_run", "run_number", "approval_path", "approval_hash", "approval_bytes",
    "approval_missing_key", "unbound", "proof_bytes", "proof_boolean", "proof_extra", "missing_file", "linked_file", "oversize"])
def test_unverified_qa_trust_cleanup_blocks_before_outer_handoff(completed_consumer, monkeypatch, change):
    state = completed_consumer
    module = sys.modules["scripts.cloud_signed_package_intake"]
    original_consume = module.consume_signed_package
    def consume(*args, **kwargs):
        acquired = original_consume(*args, **kwargs)
        rewrite_qa_trust(state, change)
        return acquired
    monkeypatch.setattr(module, "consume_signed_package", consume)
    result = state.run()
    assert result["passed"] is result["full_setup_installer_executed"] is False
    assert not state.flows and result["stages"]["pack_readback"] == "blocked"
    assert state.qa_approval.is_file() and state.request["policy_path"].is_file()
    assert result["intake_cleanup"]["complete"] is (change != "linked_file")


@pytest.mark.parametrize("preexisting", [False, True])
@pytest.mark.parametrize("verifiers", [8, 32])
def test_successful_bound_qa_trust_cleanup_precedes_outer_handoff(completed_consumer, monkeypatch, preexisting, verifiers):
    state = completed_consumer
    state.preexisting = preexisting
    if verifiers == 32:
        module = sys.modules["scripts.cloud_signed_package_intake"]
        original_consume = module.consume_signed_package
        def consume(*args, **kwargs):
            acquired = original_consume(*args, **kwargs)
            rewrite_qa_trust(state, "max_verifiers")
            return acquired
        monkeypatch.setattr(module, "consume_signed_package", consume)
    result = state.run()
    assert result["passed"] and len(state.flows) == 1
    trust_path = state.acquired["intake_readback"].with_name("qa-trust-readback.json")
    assert result["qa_trust"] == identity(trust_path)
    report = (state.root / "reports/summary.json").read_text()
    assert "account_sid" not in report and "S-1-5-21-101" not in report


@pytest.mark.parametrize("change", ["trust_bytes", "approval_bytes", "approval_pin", "qa_run"])
def test_qa_trust_drift_cannot_start_real_outer_baselining(completed_consumer, monkeypatch, change):
    state = completed_consumer
    baselines = []
    monkeypatch.setattr(outer, "approval", lambda *_a: {"LOCAL_API_TEST_DOUBLE_NOT_AUTHORITY": True})
    monkeypatch.setattr(outer, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(outer, "ctypes", SimpleNamespace(windll=SimpleNamespace(shell32=SimpleNamespace(IsUserAnAdmin=lambda: 1))))
    def baseline(*_args):
        baselines.append(True)
        pytest.fail("QA proof drift must stop before machine-store baselining")
    monkeypatch.setattr(outer, "MachinePublicStores", baseline)
    def flow(*args, **kwargs):
        if change == "trust_bytes":
            rewrite_qa_trust(state, "baseline_false", rebind=False)
        elif change == "approval_bytes":
            state.qa_approval.write_bytes(b"inert substituted QA approval")
        elif change == "approval_pin":
            monkeypatch.setenv("COSTFLOW_QA_TRUST_APPROVAL_SHA256", "0" * 64)
        else:
            monkeypatch.setenv("GITHUB_RUN_ID", "904")
        return state.original_outer_entry(*args, **kwargs)
    monkeypatch.setattr(outer, "run_outer_functional", flow)
    result = state.run()
    assert not result["passed"] and not baselines
    assert result["outer_terminal_received"] is False
    assert result["stages"]["candidate_first_install"] == "blocked"


@pytest.mark.parametrize("change", ["intake_rejected", "source_substitution", "string_path", "root_substitution",
    "intake_pack_claim", "payload_drift", "package_drift", "evidence_drift", "manifest_oversize", "intake_oversize"])
def test_rejected_intake_never_executes_and_removes_only_fresh_owned_parent(completed_consumer, change):
    state = completed_consumer
    state.change = change
    result = state.run()
    assert result["passed"] is result["full_setup_installer_executed"] is False
    assert len(state.calls) == 1 and not state.flows
    assert result["intake_cleanup"]["complete"] is True
    assert not (state.root / "completed-package").exists()
    assert state.request["policy_path"].is_file() and all(p.is_file() for p in state.baseline)
    assert "GITHUB_TOKEN" not in qa.os.environ
    assert "private API body" not in (state.root / "reports/summary.json").read_text()


@pytest.mark.parametrize("change", ["unlink_failed", "linked_partial", "cleanup_expired"])
def test_partial_intake_cleanup_failure_is_negative_and_preserves_foreign_state(completed_consumer, monkeypatch, change):
    state = completed_consumer
    state.change = change
    if change == "unlink_failed":
        original_unlink = Path.unlink
        def unlink(path, *args, **kwargs):
            if path.name == "download.pending":
                raise OSError("inert cleanup refusal")
            return original_unlink(path, *args, **kwargs)
        monkeypatch.setattr(Path, "unlink", unlink)
    result = state.run()
    assert result["passed"] is False and not state.flows
    assert result["intake_cleanup"]["complete"] is False and result["stages"]["cleanup"] == "failed"
    assert result["owned_process_cleanup"]["cleanup_failures"] > 0
    assert (state.root / "completed-package").exists() and state.request["policy_path"].is_file()


@pytest.mark.parametrize("key", ["SIGNING_PASSWORD", "COSTFLOW_SIGNING_PASSWORD", "ANY_PFX_PATH"])
def test_completed_mode_refuses_signing_environment_before_intake(completed_consumer, monkeypatch, key):
    state = completed_consumer
    monkeypatch.setenv(key, "inert forbidden sentinel")
    with pytest.raises(RuntimeError, match="signing configuration"):
        state.run()
    assert not state.calls and not state.root.exists()


@pytest.mark.parametrize("boundary", ["shipping_scope", "old_checkpoint"])
def test_completed_mode_cannot_fall_back_to_legacy_pack(completed_consumer, boundary):
    state = completed_consumer
    options = {"scope": "shipping-observation"} if boundary == "shipping_scope" else {"wrapper_checkpoint": state.request["policy_path"]}
    with pytest.raises(RuntimeError, match="separate exact intake"):
        state.run(**options)
    assert not state.calls and not state.root.exists()


def test_post_intake_package_mutation_stops_before_outer_launch(completed_consumer):
    state = completed_consumer
    state.change = "post_intake_drift"
    result = state.run()
    assert not result["passed"] and not state.flows
    assert result["stages"]["candidate_first_install"] == "blocked"
    assert result["outer_terminal_received"] is False and result["full_setup_installer_executed"] is None


def test_cancelled_intake_retains_negative_receipt_cleans_owned_files_and_clears_token(completed_consumer):
    state = completed_consumer
    state.change = "cancelled"
    with pytest.raises(KeyboardInterrupt):
        state.run()
    receipt = json.loads((state.root / "reports/summary.json").read_bytes())
    assert receipt["passed"] is False and receipt["stages"]["payload_readback"] == "blocked"
    assert receipt["intake_cleanup"]["complete"] is True
    assert not (state.root / "completed-package").exists() and not state.flows
    assert "GITHUB_TOKEN" not in qa.os.environ


@pytest.mark.parametrize("phase", ["after_consume", "preparation", "signature", "readback"])
@pytest.mark.parametrize("termination", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("cleanup", ["removed", "delete_failed", "cancelled_again"])
def test_entire_owned_pre_handoff_cancellation_cleans_records_and_reraises(
        completed_consumer, monkeypatch, phase, termination, cleanup):
    state = completed_consumer
    cancellation = termination("inert original cancellation")
    entered = []
    name = {"after_consume": "clear_functional_download_credentials", "preparation": "prepare_payload_context",
            "signature": "observe_functional_pe", "readback": "completed_package_readback"}[phase]
    original_step = getattr(qa, name)
    def interrupt():
        # The successful published API returned before every injected cancellation.
        assert state.acquired["package_manifest"].is_file()
        entered.append(phase)
        raise cancellation
    def cancel(*args, **kwargs):
        if phase == "preparation":
            remaining = qa.functional_time_remaining
            def during_extract(started):
                left = remaining(started)
                if (state.root / "intake/payload").is_dir():
                    interrupt()  # inside the real extraction loop, after its owned root exists
                return left
            monkeypatch.setattr(qa, "functional_time_remaining", during_extract)
            original_step(*args, **kwargs)
            pytest.fail("Preparation must reach the injected cancellation")
        elif phase == "readback":
            read_json = gate._json
            def during_evidence(path, sha256):
                value = read_json(path, sha256)
                if path.name == "pack-readback.json":
                    interrupt()  # inside the real readback, before its retained proof is returned
                return value
            monkeypatch.setattr(gate, "_json", during_evidence)
            original_step(*args, **kwargs)
            pytest.fail("Readback must reach the injected cancellation")
        else:
            original_step(*args, **kwargs)
            interrupt()
    monkeypatch.setattr(qa, name, cancel)
    if cleanup != "removed":
        original_unlink = Path.unlink
        def unlink(path, *args, **kwargs):
            if path.name == "download.pending":
                if cleanup == "cancelled_again":
                    raise KeyboardInterrupt("inert second cancellation during cleanup")
                raise OSError("inert delete refusal after successful intake")
            return original_unlink(path, *args, **kwargs)
        monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(termination) as caught:
        state.run()
    assert caught.value is cancellation  # preserve termination, including SystemExit
    assert entered == [phase] and len(state.calls) == 1 and not state.flows
    receipt = json.loads((state.root / "reports/summary.json").read_bytes())
    assert receipt["passed"] is receipt["full_setup_installer_executed"] is False
    assert receipt["outer_terminal_received"] is False
    assert receipt["stages"]["pack_readback" if phase == "readback" else "payload_readback"] == "blocked"
    assert receipt["intake_cleanup"]["complete"] is (cleanup == "removed")
    assert (state.root / "completed-package").exists() is (cleanup != "removed")
    if cleanup != "removed":
        assert receipt["stages"]["cleanup"] == "failed"
        assert receipt["owned_process_cleanup"]["cleanup_failures"] == 1
    assert state.request["policy_path"].is_file() and all(p.is_file() for p in state.baseline)
    assert "GITHUB_TOKEN" not in qa.os.environ and "COSTFLOW_SOURCE_READ_TOKEN" not in qa.os.environ
    assert "inert original cancellation" not in (state.root / "reports/summary.json").read_text()


def test_final_source_failure_keeps_actual_execution_and_makes_cleanup_negative(completed_consumer, monkeypatch):
    state = completed_consumer
    calls = []
    def check(**pins):
        calls.append(pins)
        if len(calls) == 2:
            raise RuntimeError("inert final source drift")
    monkeypatch.setattr(qa.cloud_dev, "check_source", check)
    result = state.run()
    assert not result["passed"] and result["full_setup_installer_executed"] is True
    assert result["installer_completed_count"] == 2 and result["stages"]["cleanup"] == "failed"
    assert result["owned_process_cleanup"]["owned_cleanup_completed"] is False
    assert result["owned_process_cleanup"]["cleanup_failures"] == 1


def test_completed_cli_plan_does_not_acquire_execute_or_claim_ready(synthetic_intake, monkeypatch, capsys, tmp_path):
    input_path, _, _ = synthetic_intake(current=True)
    monkeypatch.setattr(qa.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(qa.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(qa.cloud_dev, "check_source", lambda *_a, **_k: None)
    monkeypatch.setattr(outer, "run_outer_functional", lambda *_a: pytest.fail("Plan cannot install"))
    monkeypatch.setitem(sys.modules, "scripts.cloud_signed_package_intake", SimpleNamespace(
        consume_signed_package=lambda *_a, **_k: pytest.fail("Plan cannot acquire")))
    monkeypatch.setattr(sys, "argv", ["qa", "--profile", "current-source", "--freeze", str(input_path),
        "--freeze-sha256", qa.digest(input_path), "--source-commit", "d" * 40, "--source-tree", "e" * 40,
        "--expected-application-commit", "a" * 40, "--expected-application-tree", "b" * 40,
        "--expected-application-version", "2.4.8-rc.1", "--completed-package-policy", str(tmp_path / "uninstalled"),
        "--completed-package-policy-sha256", "a" * 64, "--completed-package-owner-run-id", "901",
        "--completed-package-artifact-id", "902", "--completed-package-artifact-sha256", "b" * 64,
        "--outer-approval", str(tmp_path / "unapproved"), "--outer-approval-sha256", "c" * 64,
        "--outer-confirmation", outer.CONFIRMATION])
    assert qa.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["completed_package_mode"] is True and result["qa_pack_calls"] == 0
    assert result["execution_ready"] is result["executed"] is result["network_executed"] is False
