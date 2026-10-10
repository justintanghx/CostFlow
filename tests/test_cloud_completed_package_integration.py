"""Combined Python orchestration; GitHub/native/compiler API doubles only.

The real owner graph, intake, QA trust envelope, consumer and outer entry run.
No Windows process, certificate store, signing, Actions or installer is invoked.
"""

import copy
import hashlib
import io
import json
import os
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_qa_verification_trust as qa_trust
from scripts import cloud_signed_package_intake as intake
from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_outer_acceptance as outer
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import release_signing_preflight as gate
from tests import test_cloud_derived_package_owner as producer
from tests import test_cloud_windows_outer_acceptance as machine
from tests import test_cloud_windows_payload_functional as original

prepared = producer.prepared
synthetic_intake = producer.synthetic_intake
chain = producer.chain


@pytest.fixture
def combined(chain, tmp_path, monkeypatch, request):
    """One actual producer graph followed by secret-free consumer orchestration."""
    f = producer.complete_chain(chain, tmp_path, monkeypatch)
    current = json.loads((tmp_path / "synthetic-current-input.json").read_bytes())
    binding = current["binding"]
    archive = tmp_path / "synthetic-outer.zip"
    with zipfile.ZipFile(archive) as incoming:
        raw_inner = incoming.read("costflow-fixed-result.zip")
    with zipfile.ZipFile(io.BytesIO(raw_inner)) as incoming:
        documents = {name: incoming.read(name) for name in producer.owner.RECEIPTS}
        payload = {name.removeprefix("payload/"): incoming.read(name)
                   for name in incoming.namelist() if name.startswith("payload/")}
    inventory = producer.rows(payload)
    receipt_index = {name: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                           "schema": qa.PAYLOAD_QA_RECEIPTS[name][2]}
                     for name, raw in documents.items()}
    receipt_rows = [{"path": "receipts/success/" + name, **{key: row[key] for key in ("bytes", "sha256")}}
                    for name, row in receipt_index.items()]
    binding.update(source=copy.deepcopy(f["value"]["source"]), unsigned_build_request=copy.deepcopy(f["request"]),
        payload_file_count=len(inventory), payload_total_file_bytes=sum(row["bytes"] for row in inventory),
        payload_files_canonical_sha256=qa.payload_canonical_sha256(inventory), signed_executable=inventory[0],
        success_receipts_canonical_sha256=qa.payload_canonical_sha256(receipt_rows),
        success_receipts_total_bytes=sum(row["bytes"] for row in receipt_rows),
        native_result_raw_sha256=receipt_index["result.json"]["sha256"],
        readback_raw_sha256=receipt_index["readback.json"]["sha256"])
    binding["artifact"].update(artifact_id=f["root_artifact"], archive_bytes=archive.stat().st_size,
        verified_download_sha256=gate._sha256(archive))
    binding["transport"].update(inner_archive_bytes=len(raw_inner),
        inner_archive_sha256=hashlib.sha256(raw_inner).hexdigest())
    current.update(binding=binding, receipts=receipt_index)
    source = current["controller_source"]
    current_path = tmp_path / "synthetic-current-input.json"
    current_identity = producer.document(current_path, current)
    selected = qa.current_source_payload_input(current_path, current_identity["sha256"], source,
        {key: binding["source"][key] for key in ("commit", "tree", "release_version")})
    scratch = Path(os.environ["RUNNER_TEMP"])
    root = scratch / getattr(request, "param", "combined-qa")
    approval = json.loads((outer.ROOT / "scripts/cloud_windows_outer_approval.disabled.json").read_bytes())
    for key in ("enabled", "installer_execution_allowed", "machine_public_trust_mutation_allowed",
                "owner_elevation_approved", "owner_interaction_approved"):
        approval[key] = True  # Test-only inert native model; tracked policy stays disabled.
    approval.update(source=binding["source"], controller_source=source,
        code={name: gate._sha256(outer.ROOT / name) for name in outer.CODE},
        runtime_images={name: {"bytes": 1, "sha256": "a" * 64} for name in outer.RUNTIME_IMAGES},
        installer_temp_root=str(scratch / "inert-installer-temp"))
    approval_path = scratch / "inert-outer-approval.json"
    producer.document(approval_path, approval)
    request = {"policy_path": Path(f["descriptor"]["path"]), "policy_sha256": f["descriptor"]["sha256"],
        "owner_run_id": int(f["stage_run"]), "artifact_id": 904,
        "artifact_sha256": hashlib.sha256(f["package_bytes"]).hexdigest()}
    state = SimpleNamespace(f=f, root=root, request=request, source=source, events=[], outer_stores=[], errors=[],
                            verification_deadlines=[], child_proofs=[], change=None)
    for name, value in {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows",
                        "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_RUN_ATTEMPT": "1"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.setattr(qa, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(outer, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(outer.ctypes, "windll", SimpleNamespace(shell32=SimpleNamespace(IsUserAnAdmin=lambda: 1)), raising=False)
    monkeypatch.setattr(original.acquisition, "payload_qa_host", lambda *_: None)
    monkeypatch.setattr(qa.cloud_dev, "check_source", lambda **pins: None if pins == source else pytest.fail("controller source drift"))
    # The graph producer has already packed once. QA may never call its packer.
    monkeypatch.setattr(producer.packer, "pack_verified_payload", lambda *_a, **_k: pytest.fail("QA repack"))
    monkeypatch.setattr(wrapper, "Invocation", lambda *_a, **_k: pytest.fail("QA controller restoration"))
    monkeypatch.setattr(qa, "payload_checkpoint_options", lambda *_a, **_k: pytest.fail("producer checkpoint restoration"))
    monkeypatch.setattr(qa, "observe_functional_pe", lambda *_a, **_k: None)  # Inert PE/native verification adapter.
    signature = wrapper.verify_signature
    def verify(*args, **kwargs):
        state.events.append("qa-verifier")
        state.verification_deadlines.append(kwargs["deadline"])
        result = signature(*args, **kwargs)
        if state.change == "verifier_cleanup":
            kwargs["diagnostics"]["tree_cleanup_complete"] = False
        if state.change == "work_expired" and len(state.verification_deadlines) == 8:
            monkeypatch.setattr(qa_trust.time, "monotonic", lambda: kwargs["deadline"] + 0.1)
        return result
    monkeypatch.setattr(wrapper, "verify_signature", verify)
    def acquire(selected_approval, deadline):
        assert json.loads((root / "reports/summary.json").read_bytes())["passed"] is False
        scope = producer.FakeVerificationRoot(selected_approval, deadline, preexisting=state.change == "preexisting")
        scope.delete_failure = state.change == "qa_delete"
        scope.close_failure = state.change == "qa_close"
        f["qa_stores"].append(scope)
        state.events.append("qa-trust-open")
        return scope
    monkeypatch.setattr(qa_trust, "CurrentUserPublicRoot", acquire)
    def baseline(policy, packed, output, deadline):
        assert f["qa_stores"] and all(scope.closed and scope.cleanup_result["confirmed"] for scope in f["qa_stores"])
        assert all(scope.records == scope.baseline for scope in f["qa_stores"])
        assert "GITHUB_TOKEN" not in os.environ and "COSTFLOW_SOURCE_READ_TOKEN" not in os.environ
        trust_receipt = json.loads((root / "completed-package/intake/qa-trust-readback.json").read_bytes())
        assert trust_receipt["confirmed"] is True and trust_receipt["verifier_processes"] == 14
        assert deadline == packed["completed_package"]["deadline"] + 25
        assert set(state.verification_deadlines) == {packed["completed_package"]["deadline"] - 30}
        assert json.loads((root / "reports/outer-installation.json").read_bytes())["passed"] is False
        stores = machine.FakeStores()
        stores.deadline = deadline
        stores.policy, stores.packed, stores.root = policy, packed, root
        stores.outer = packed["completed_package"]["full_setup_path"]
        stores.system = root / "inert-windows/System32"
        state.outer_stores.append(stores)
        state.events.append("outer-baseline")
        return stores
    monkeypatch.setattr(outer, "MachinePublicStores", baseline)
    def native(context, packed, output, controls, started, stages, readings, *, outer_trust, recovery, diagnostic):
        # Only the Windows process/UI boundary is a double; outer approval,
        # retained-file guards, receipt writing and both trust cleanups are real.
        qa.verify_completed_package(packed)
        assert controls == source and output == root and recovery is True
        assert packed["completed_package"]["deadline"] == started + 1170
        assert packed["pack_calls"] == 1 and packed["patch_calls"] == 0
        with zipfile.ZipFile(packed["completed_package"]["packages_dir"] / f"CostFlow-{context['version']}-full.nupkg") as archive:
            stub_bytes = archive.read("lib/app/CostFlow_ExecutionStub.exe")
        template = root / "candidate-template/CostFlow_ExecutionStub.exe"
        template.parent.mkdir()
        template.write_bytes(stub_bytes)
        assert not any(row["path"] == template.name for row in packed["readback"]["fixture_files"])
        for role in ("first", "ordinary"):
            install = root / role
            install.mkdir()
            root_stub = install / "CostFlow.exe"
            root_stub.write_bytes(stub_bytes)
            # Actual source-defined child proof, using the real producer
            # readback. No process, installer or certificate API executes.
            state.child_proofs.append(outer_trust.child_proof(root_stub, [str(root_stub)], outer_trust.outer, install))
            outer_trust.before_install()
            outer_trust.introduce()
            outer_trust.after_install()
        stages.update(dict.fromkeys(stages, "passed"))
        diagnostic["owned_cleanup_completed"] = True
        if state.change == "outer_process_cleanup":
            diagnostic.update(owned_cleanup_completed=False, cleanup_failures=1)
            stages["cleanup"] = "failed"
        if state.change == "outer_trust_delete":
            outer_trust.delete_failure = True
        state.events.append("outer-native-double")
    monkeypatch.setattr(qa, "functional_native_flow", native)
    original_prepare = qa.prepare_payload_context
    def prepare(*args, **kwargs):
        context = original_prepare(*args, **kwargs)
        state.events.append("original-13-receipts-read")
        if state.change == "cancel_after_intake":
            raise KeyboardInterrupt("inert cancellation")
        if state.change == "trust_readback_drift":
            path = root / "completed-package/intake/qa-trust-readback.json"
            path.write_bytes(path.read_bytes() + b"\n")
        if state.change == "stub_drift":
            path = root / "completed-package/intake/verified/evidence/stub/signed/CostFlow_ExecutionStub.exe"
            path.write_bytes(path.read_bytes() + b"inert drift")
        return context
    monkeypatch.setattr(qa, "prepare_payload_context", prepare)
    original_manifest = qa.payload_pack_manifest
    def manifest(*args):
        try:
            return original_manifest(*args)
        except Exception as error:
            state.errors.append(str(error))
            raise
    monkeypatch.setattr(qa, "payload_pack_manifest", manifest)
    original_approval = outer.approval
    def outer_approval(*args):
        value = original_approval(*args)
        if state.change in {"late_package_drift", "late_stub_drift"}:
            target = (root / "completed-package/intake/verified/packages" / producer.owner.target(f["value"], "full_setup")
                      if state.change == "late_package_drift" else
                      root / "completed-package/intake/verified/evidence/stub/signed/CostFlow_ExecutionStub.exe")
            target.write_bytes(target.read_bytes() + b"inert drift")
        return value
    monkeypatch.setattr(outer, "approval", outer_approval)
    def run():
        # Assert this is the actual imported module, never the old consumer API double.
        assert intake.consume_signed_package.__module__ == "scripts.cloud_signed_package_intake"
        start = datetime.now(UTC) - timedelta(seconds=13)
        return qa.run_payload_functional(binding, archive, tmp_path / "synthetic-old.exe", tmp_path / "synthetic-old.nupkg",
            str(root), source, qa.PAYLOAD_QA_CONFIRM, start.isoformat(), current_input=selected,
            completed_package=request, outer_approval=approval_path, outer_approval_sha256=gate._sha256(approval_path),
            outer_confirmation=outer.CONFIRMATION)
    state.run = run
    return state


@pytest.mark.parametrize("preexisting", [False, True])
def test_actual_combined_intake_to_qa_never_repacks_and_closes_qa_trust_before_outer_baseline(combined, preexisting):
    combined.change = "preexisting" if preexisting else None
    result = combined.run()
    assert result["passed"] is True, (combined.errors,
        json.loads((combined.root / "reports/outer-installation.json").read_bytes()))
    assert result["qa_pack_calls"] == 0 and result["producer_pack_calls"] == 1
    assert result["outer_terminal_received"] is True and result["installer_completed_count"] == 2
    assert combined.events.index("qa-trust-open") < combined.events.index("original-13-receipts-read") < combined.events.index("outer-baseline")
    scope = combined.f["qa_stores"][0]
    assert scope.closed and scope.records == scope.baseline
    assert len(scope.deleted) == int(not preexisting)
    assert combined.outer_stores[0].closed and result["trust_cleanup"]["confirmed"] is True
    assert result["summary"]["bytes"] <= 65536 and result["retention_days_required"] == 1
    assert result["release_qualified"] is result["complete_installer_chain_qualified"] is False
    assert combined.child_proofs == [combined.outer_stores[0].packed["completed_package"]["signed_stub_identity"]] * 2


@pytest.mark.parametrize("change", ["qa_delete", "qa_close", "verifier_cleanup", "work_expired", "trust_readback_drift", "stub_drift",
                                    "late_package_drift", "late_stub_drift"])
def test_actual_combined_failure_blocks_outer_baselining_and_retains_negative_receipt(combined, change):
    combined.change = change
    result = combined.run()
    assert result["passed"] is False and result["qa_pack_calls"] == 0
    assert combined.outer_stores == [] and "outer-baseline" not in combined.events
    assert all(scope.closed for scope in combined.f["qa_stores"])
    if change in {"qa_delete", "qa_close", "verifier_cleanup"}:
        assert combined.f["qa_stores"][0].cleanup_result["confirmed"] is False
        assert result["intake_cleanup"]["complete"] is True
    elif change.startswith("late_"):
        assert result["stages"]["pack_readback"] == "passed" and result["outer_terminal_received"] is False
    else:
        if change == "work_expired":
            assert combined.f["qa_stores"][0].cleanup_result["confirmed"] is True
            assert result["intake_cleanup"]["complete"] is True
        else:
            assert result["stages"]["pack_readback"] == "blocked"
    assert json.loads((combined.root / "reports/summary.json").read_bytes())["passed"] is False
    assert "GITHUB_TOKEN" not in os.environ and "COSTFLOW_SOURCE_READ_TOKEN" not in os.environ


def test_actual_combined_authentication_rejects_replay_before_qa_native_scope(combined):
    combined.f["changes"]["replay"] = True
    result = combined.run()
    assert result["passed"] is False and combined.f["qa_stores"] == [] and combined.outer_stores == []
    assert result["intake_cleanup"]["complete"] is True


@pytest.mark.parametrize("change", ["outer_process_cleanup", "outer_trust_delete"])
def test_actual_combined_outer_cleanup_failure_cannot_qualify_success(combined, change):
    combined.change = change
    result = combined.run()
    assert result["passed"] is False and result["outer_terminal_received"] is True
    assert result["trust_cleanup"]["confirmed"] is False and result["stages"]["cleanup"] == "failed"
    assert result["qa_pack_calls"] == 0 and result["producer_pack_calls"] == 1
    assert combined.outer_stores[0].closed
    assert combined.f["qa_stores"][0].cleanup_result["confirmed"] is True


def test_actual_combined_cancellation_after_intake_preserves_termination_and_closes_owned_input(combined):
    combined.change = "cancel_after_intake"
    with pytest.raises(KeyboardInterrupt, match="inert cancellation"):
        combined.run()
    receipt = json.loads((combined.root / "reports/summary.json").read_bytes())
    assert receipt["passed"] is False and receipt["intake_cleanup"]["complete"] is True
    assert receipt["full_setup_installer_executed"] is False and combined.outer_stores == []
    assert combined.f["qa_stores"][0].cleanup_result["confirmed"] is True
    assert not (combined.root / "completed-package").exists()


@pytest.mark.parametrize("role", ["first", "ordinary"])
@pytest.mark.parametrize("change", [None, "candidate", "installed", "retained", "arguments", "unowned_root"])
def test_actual_child_proof_with_real_producer_readback_has_no_fixture_stub_fallback(combined, role, change):
    assert combined.run()["passed"] is True
    stores = combined.outer_stores[0]
    packed = stores.packed
    assert not any(row["path"] == "CostFlow_ExecutionStub.exe" for row in packed["readback"]["fixture_files"])
    install = combined.root / role
    path = install / "CostFlow.exe"
    argv = [str(path)]
    expected = packed["completed_package"]["signed_stub_identity"]
    if change == "candidate":
        (combined.root / "candidate-template/CostFlow_ExecutionStub.exe").write_bytes(b"inert substituted source")
        path.write_bytes(b"inert substituted source")
    elif change == "installed":
        path.write_bytes(b"inert substituted installed stub")
    elif change == "retained":
        packed["completed_package"]["signed_stub"].write_bytes(b"inert retained evidence drift")
    elif change == "arguments":
        argv.append("unapproved")
    elif change == "unowned_root":
        install = combined.root / "unowned"
        install.mkdir()
        path = install / "CostFlow.exe"
        path.write_bytes((combined.root / "candidate-template/CostFlow_ExecutionStub.exe").read_bytes())
        argv = [str(path)]
    if change is None:
        assert stores.child_proof(path, argv, stores.outer, install) == expected
    else:
        code = {"candidate": "ROOT_STUB_SOURCE_DRIFT", "installed": "CHILD_IMAGE_DRIFT",
                "retained": "Completed package metadata changed", "arguments": "ROOT_STUB_SCOPE",
                "unowned_root": "ROOT_STUB_SCOPE"}[change]
        with pytest.raises(RuntimeError, match=code):
            stores.child_proof(path, argv, stores.outer, install)
