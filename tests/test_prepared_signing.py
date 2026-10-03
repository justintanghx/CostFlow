"""Synthetic offline signing boundaries; no private material or native signing."""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml

from scripts import release_signing_preflight as gate

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def bundle(tmp_path):
    policy = json.loads((ROOT / "scripts/cloud_signing_policy.json").read_text())
    payload = tmp_path / "payload"
    payload.mkdir()
    (payload / "CostFlow.exe").write_bytes(b"synthetic PE placeholder; never executed")
    (payload / "data.json").write_text('{"synthetic":true}')
    archive = tmp_path / "source.zip"
    archive.write_bytes(b"synthetic source archive")
    manifest = {"schema": "costflow.cloud_signing_input.v1", "source": policy["source"],
        "recipe_sha256": policy["recipe_sha256"], "files": gate.inventory_rows(payload),
        "sign_targets": ["CostFlow.exe"], "source_archive": {"bytes": archive.stat().st_size, "sha256": sha(archive)},
        "build": {"repository": gate.REPOSITORY, "event": "workflow_dispatch", "actor": "justintanghx",
            "workflow_commit": "a" * 40, "run_id": "123", "run_attempt": 1, "platform": "win32",
            "tools": {"python": "3.13.7", "pyinstaller": "6.15.0", "vpk": "0.0.1298", "inno_setup": "6.4.0"}}}
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    approval = json.loads((ROOT / "scripts/cloud_signing_approval.json").read_text())
    approval.update(enabled=True, implementation={"commit": "b" * 40, "tree": "c" * 40},
        source=copy.deepcopy(policy["source"]), policy_sha256="d" * 64, unsigned_manifest_sha256="e" * 64,
        build={"run_id": "123", "artifact_id": "456", "workflow_commit": "a" * 40,
               "workflow_path": ".github/workflows/cloud-foundation.yml"})
    approval["custody"].update(approved=True, pfx_sha256="f" * 64, pfx_bytes=1024)
    approval["signing"].update(approved=True, native_rehearsal_sha256="1" * 64,
                               zero_spend_sha256="2" * 64, signtool_sha256="3" * 64)
    approval["qualification"]["source"] = copy.deepcopy(policy["source"])
    binding = {**{key: policy["source"][key] for key in ("commit", "tree", "release_version")},
               "source_archive_sha256": manifest["source_archive"]["sha256"]}
    evidence_values = {
        "BUSINESS.json": {"gate": "BUSINESS_SEMANTIC_PARITY_GATE", "ready": True,
            "matrix": {"ready": True}, "leaf_multiset": {"ready": True}, "operation_differences": [],
            "view_differences": [], "uncovered": [], "unauthorized_changes": 0, "release_identity": binding},
        "candidate.json": {"schema": "costflow.product_candidate_behavior.report.v1",
            "gate_name": "PRODUCT_CANDIDATE_BEHAVIOR_GATE", "evidence_type": "candidate_behavior",
            "evidence_phase": "candidate_behavior", "release_version": policy["source"]["release_version"],
            "status": "GREEN", "ready": True, "candidate_behavior_ready": True, "release_binding": binding},
        "full_gate.json": {"schema": "costflow.quality_gate.v2", "terminal_status": "passed",
            "aggregate_exit_code": 0, "postgres_required": True, "postgres_binding_mode": "explicit_dsn",
            "tracked_worktree_clean": True, "source_commit": policy["source"]["commit"],
            "source_tree": policy["source"]["tree"], "sections": [
                {"name": name, "gating": True, "passed": True}
                for name in ("postgres_contract", "ruff", "compile", "docs", "pytest")]},
        "pytest_summary.json": {"postgres_binding_mode": "explicit_dsn", "lanes": [
            {"lane": "C", "ready": True, "exit_code": 0, "counts": {"tests": 10,
             "failures": 0, "errors": 0, "skipped": 0}}]},
        "touched_source_ruff.json": {"schema": "costflow.touched_ruff.v1", "ready": True,
             "head_commit": policy["source"]["commit"], "new_diagnostic_count": 0},
    }
    for field, name in (("pytest_summary", "pytest_summary.json"),
                        ("touched_source_ruff", "touched_source_ruff.json")):
        raw_path = evidence / name
        raw_path.write_text(json.dumps({**evidence_values[name], "synthetic": True}))
        evidence_values["full_gate.json"][field] = {"exists": True, "sha256": sha(raw_path)}
    for name in approval["qualification"]["evidence"]:
        path = evidence / name
        path.write_text(json.dumps({**evidence_values[name], "synthetic": True}))
        approval["qualification"]["evidence"][name] = {"bytes": path.stat().st_size, "sha256": sha(path)}
    context = {"repository": gate.REPOSITORY, "event": "workflow_dispatch", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "workflow_sha": "4" * 40,
        "approved_workflow_sha": "4" * 40, "ref": "refs/heads/cloud/signing-owner-activation",
        "implementation": copy.deepcopy(approval["implementation"])}
    run = {"id": 123, "run_attempt": 1, "event": "workflow_dispatch", "status": "completed",
        "conclusion": "success", "head_sha": "a" * 40, "path": ".github/workflows/cloud-foundation.yml",
        "actor": {"login": "justintanghx"}, "triggering_actor": {"login": "justintanghx"},
        "repository": {"full_name": gate.REPOSITORY}, "head_repository": {"full_name": gate.REPOSITORY}}
    artifact = {"id": 456, "expired": False, "size_in_bytes": 100,
                "workflow_run": {"id": 123, "head_sha": "a" * 40}}
    return policy, manifest, approval, tmp_path, context, run, artifact


def test_approved_hashes_are_consistency_not_native_or_business_proof(bundle):
    result = gate.verify_approval(*bundle)
    assert result["approval_consistent"] and result["api_readback_consistent"]
    assert result["qualification_evidence_authenticated"] is False
    assert all(result[key] is False for key in gate._disabled())


@pytest.mark.parametrize("name,field,value", [
    ("BUSINESS.json", "ready", False), ("BUSINESS.json", "matrix", {"ready": False}),
    ("BUSINESS.json", "operation_differences", ["bad"]), ("BUSINESS.json", "release_identity", {}),
    ("BUSINESS.json", "execution_performed", False), ("candidate.json", "status", "RED"),
    ("BUSINESS.json", "terminal_status", "UnVerified"),
    ("BUSINESS.json", "schema", "costflow.product_business_evidence_binding.v1"),
    ("candidate.json", "release_version", "2.2.2"), ("candidate.json", "release_binding", {}),
    ("candidate.json", "candidate_behavior_ready", False), ("full_gate.json", "terminal_status", "failed"),
    ("full_gate.json", "aggregate_exit_code", True), ("full_gate.json", "postgres_required", False),
    ("full_gate.json", "source_commit", "8" * 40), ("full_gate.json", "sections", []),
    ("full_gate.json", "pytest_summary", {}), ("pytest_summary.json", "lanes", []),
    ("touched_source_ruff.json", "ready", False), ("touched_source_ruff.json", "head_commit", "a" * 40),
])
def test_hash_selected_failed_or_stale_gate_cannot_authorize_signing(bundle, name, field, value):
    path = bundle[3] / "evidence" / name
    evidence = json.loads(path.read_text())
    evidence[field] = value
    path.write_text(json.dumps(evidence))
    bundle[2]["qualification"]["evidence"][name] = {"bytes": path.stat().st_size, "sha256": sha(path)}
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


@pytest.mark.parametrize("field,value", [
    ("enabled", False), ("enabled", 1), ("repository", "other/CostFlow"),
    ("source", {}), ("policy_sha256", "latest"), ("unsigned_manifest_sha256", ""),
    ("promotion_allowed", True), ("implementation", {"commit": "main", "tree": "c" * 40}),
])
def test_incomplete_or_overbroad_execution_approval_refused(bundle, field, value):
    bundle[2][field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


@pytest.mark.parametrize("field,value", [
    ("event", "pull_request"), ("event", "pull_request_target"), ("event", "workflow_run"),
    ("event", "push"), ("actor", "writer"), ("triggering_actor", "writer"),
    ("repository", "fork/CostFlow"), ("attempt", 2), ("attempt", True),
    ("ref", "refs/heads/main"), ("workflow_sha", "main"), ("approved_workflow_sha", "5" * 40),
    ("implementation", {"commit": "5" * 40, "tree": "c" * 40}),
])
def test_signing_context_cannot_select_untrusted_or_mutable_code(bundle, field, value):
    bundle[4][field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


@pytest.mark.parametrize("field,value", [
    ("id", 124), ("run_attempt", 2), ("event", "pull_request"), ("status", "queued"),
    ("conclusion", "failure"), ("head_sha", "6" * 40), ("path", ".github/workflows/untrusted.yml"),
    ("actor", {"login": "writer"}), ("triggering_actor", {"login": "writer"}),
    ("repository", {"full_name": "fork/CostFlow"}), ("head_repository", {"full_name": "fork/CostFlow"}),
])
def test_api_run_provenance_not_replaced_by_self_reported_manifest(bundle, field, value):
    bundle[5][field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


@pytest.mark.parametrize("field,value", [
    ("id", 457), ("expired", True), ("expired", 0), ("size_in_bytes", 0),
    ("size_in_bytes", gate.MAX_BYTES + 1), ("size_in_bytes", True),
    ("workflow_run", {"id": 124, "head_sha": "a" * 40}),
    ("workflow_run", {"id": 123, "head_sha": "5" * 40}),
])
def test_api_artifact_must_belong_to_exact_approved_run(bundle, field, value):
    bundle[6][field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


@pytest.mark.parametrize("section,field,value", [
    ("custody", "approved", False), ("custody", "destination", "new/signing-repo"),
    ("custody", "pfx_bytes", 36865), ("custody", "pfx_bytes", True),
    ("custody", "pfx_sha256", ""), ("signing", "approved", False),
    ("signing", "native_rehearsal_sha256", ""), ("signing", "zero_spend_sha256", ""),
    ("signing", "signtool_path", "payload/signtool.exe"), ("signing", "signtool_sha256", ""),
    ("signing", "trust", "import-root"), ("qualification", "candidate_kind", "historical2.4.6"),
    ("qualification", "source", {}), ("qualification", "post_sign_gates", []),
])
def test_custody_native_tool_current_candidate_and_post_sign_gates_retained(bundle, section, field, value):
    bundle[2][section][field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


@pytest.mark.parametrize("change", ["missing", "tampered", "omitted", "wrong_source"])
def test_current_source_business_and_full_gate_evidence_bound(bundle, change):
    evidence = bundle[3] / "evidence/BUSINESS.json"
    if change == "missing":
        evidence.unlink()
    elif change == "tampered":
        evidence.write_text("different")
    elif change == "omitted":
        bundle[2]["qualification"]["evidence"].pop("BUSINESS.json")
    else:
        bundle[2]["qualification"]["source"]["commit"] = "7" * 40
    with pytest.raises((gate.PreparationError, OSError)):
        gate.verify_approval(*bundle)


def native_result(policy):
    return {"schema": "costflow.prepared_signing_result.v3", "stage": "complete", "succeeded": True,
        "source": policy["source"], "approval_sha256": "f" * 64, "unsigned_manifest_sha256": "e" * 64,
        "readback_sha256": "d" * 64, "release_qualified": False, "promotion_allowed": False,
        "attempts": [{"path": "CostFlow.exe", "endpoint": policy["timestamp"]["servers"][0], "exit_code": 0}],
        "native_codes": {"ProviderOpen": "0x00000000", "Create": "0x00000000", "NativeCreate": "0x00000000", "LoadPrivateBlob": "0x00000000",
            "ExportPolicy": "0x00000000", "Finalize": "0x00000000", "KeyDelete": "0x00000000", "KeyFree": None,
            "ProviderFree": "0x00000000", "CertificateAdd": True, "CertificateAddError": "0x00000000",
            "CertificateDelete": True, "CertificateDeleteError": "0x00000000", "ExceptionOperations": []},
        "cleanup": {"certificate_absent": True, "key_container_absent": True, "script_private_blob_file_created": False,
            "mutation_outcome_known": True, "key_creation_confirmed": True, "certificate_creation_confirmed": True,
            "ownership_identity_verified": True, "key_handle_delete_succeeded": True, "certificate_context_delete_succeeded": True,
            "provider_release_succeeded": True, "key_finalized": True,
            "buffer_clear_attempted": True, "secret_references_released": True, "abrupt_termination_proved": False}}


@pytest.fixture
def publication(bundle):
    policy, manifest, _, root, *_ = bundle
    receipt = {"schema": "costflow.cloud_signing_readback.v1", "source": policy["source"],
        "unsigned_manifest_sha256": "e" * 64, "files": gate.inventory_rows(root / "payload"),
        "signatures": [{"path": "CostFlow.exe", "sha256": sha(root / "payload/CostFlow.exe"),
            "signer": gate.SIGNER, "code_signing_eku": True, "authenticode": "Valid", "native_trust": True,
            "signtool_exit_code": 0, "timestamp": {"protocol": "RFC3161", "digest": "sha256", "verified": True,
                "authority_certificate_sha256": "c" * 64, "utc": "2026-10-03T12:00:00.0000000Z"}}]}
    return policy, receipt, root / "payload", manifest, "e" * 64, native_result(policy), "f" * 64, "d" * 64


def test_synthetic_complete_cleanup_is_consistent_but_never_release_qualification(publication):
    result = gate.verify_publication(*publication)
    assert result["publication_receipt_consistent"] and result["receipt_authenticated"] is False
    assert all(result[key] is False for key in gate._disabled())


@pytest.mark.parametrize("field", ["certificate_absent", "key_container_absent", "buffer_clear_attempted",
                                   "mutation_outcome_known", "key_creation_confirmed", "certificate_creation_confirmed",
                                   "ownership_identity_verified", "key_handle_delete_succeeded", "certificate_context_delete_succeeded",
                                   "secret_references_released", "script_private_blob_file_created", "abrupt_termination_proved",
                                   "provider_release_succeeded", "key_finalized"])
def test_cleanup_failure_or_unjustified_erasure_claim_blocks_publication(publication, field):
    publication[5]["cleanup"][field] = not publication[5]["cleanup"][field]
    with pytest.raises(gate.PreparationError):
        gate.verify_publication(*publication)


@pytest.mark.parametrize("field,value", [
    ("ProviderOpen", None), ("Create", "0x8009000F"), ("NativeCreate", None), ("LoadPrivateBlob", "0x00000007"),
    ("ExportPolicy", None), ("Finalize", "0x00000007"), ("KeyDelete", "0x00000007"),
    ("KeyFree", "0x00000000"), ("ProviderFree", "0x00000007"), ("CertificateAdd", 1),
    ("CertificateAddError", None), ("CertificateDelete", False), ("CertificateDeleteError", "0x00000007"),
    ("ExceptionOperations", ["key_free"]), ("extra", "arbitrary diagnostic payload")])
def test_native_status_failure_or_unknown_cannot_be_replaced_by_final_absence(publication, field, value):
    publication[5]["native_codes"][field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_publication(*publication)


@pytest.mark.parametrize("field,value", [("stage", "transient-import"), ("succeeded", False),
    ("schema", "costflow.prepared_signing_result.v1"), ("schema", "costflow.prepared_signing_result.v2"),
    ("approval_sha256", "a" * 64), ("readback_sha256", "b" * 64), ("source", {}),
    ("promotion_allowed", True), ("release_qualified", True), ("attempts", [])])
def test_error_and_wrong_receipt_binding_blocks_publication(publication, field, value):
    publication[5][field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_publication(*publication)


@pytest.mark.parametrize("change", ["warning", "four", "unapproved_endpoint", "wrong_order", "unapproved_target", "repeat_success"])
def test_timestamp_fallback_is_bounded_and_has_no_untimestamped_success(publication, change):
    attempts = publication[5]["attempts"]
    if change == "warning":
        attempts[0]["exit_code"] = 2
    elif change == "four":
        attempts.extend([copy.deepcopy(attempts[0])] * 3)
    elif change == "unapproved_endpoint":
        attempts[0]["endpoint"] = "https://untrusted.example"
    elif change == "wrong_order":
        attempts[0]["endpoint"] = publication[0]["timestamp"]["servers"][1]
    elif change == "unapproved_target":
        attempts[0]["path"] = "other.exe"
    else:
        attempts.append(copy.deepcopy(attempts[0]))
    with pytest.raises(gate.PreparationError):
        gate.verify_publication(*publication)


def test_manifest_expands_existing_unsigned_builder_without_rebuild(bundle):
    policy, manifest, _, root, *_ = bundle
    archive = root / "source.zip"
    with zipfile.ZipFile(archive, "w") as source:
        source.comment = policy["source"]["commit"].encode("ascii")
        for name in (".python-version", "costflow/__init__.py", *policy["recipe_sha256"],
                     "requirements/cloud-locks.json"):
            source.writestr(name, subprocess.check_output(
                ["git", "show", f'{policy["source"]["commit"]}:{name}'], cwd=ROOT))
    manifest["source_archive"] = {"bytes": archive.stat().st_size, "sha256": sha(archive)}
    evidence = root / "existing-build"
    evidence.mkdir()
    (evidence / "identity.json").write_text(json.dumps({"head": policy["source"]["commit"],
        "tree": policy["source"]["tree"], "dirty": False, "command": "build-unsigned", "python": "3.13.7"}))
    (evidence / "self-test.txt").write_bytes(b"SELFTEST_OK\n")
    row = manifest["files"][0]
    (evidence / "unsigned-build.json").write_text(json.dumps({"schema": "costflow.unsigned_build.v1",
        "source": {key: policy["source"][key] for key in ("commit", "tree")}, "release_qualified": False,
        "self_test_sha256": sha(evidence / "self-test.txt"),
        "executable": {"name": "CostFlow.exe", "bytes": row["bytes"], "sha256": row["sha256"]}}))
    args = policy, manifest["build"], root / "payload", root / "source.zip", evidence, manifest["sign_targets"]
    assert gate.prepare_input(*args) == manifest
    (root / "payload/CostFlow.exe").write_bytes(b"tampered")
    with pytest.raises(gate.PreparationError):
        gate.prepare_input(*args)


@pytest.mark.parametrize("name", ["CON.exe", "aux.json", "NUL", "COM1.dll", "LPT9.log", "dir/PRN.foo"])
def test_windows_reserved_device_paths_refused(name):
    with pytest.raises(gate.PreparationError, match="device"):
        gate._declared_inventory([{"path": name, "bytes": 1, "sha256": "a" * 64}])


def test_duplicate_postgres_gating_section_refused(bundle):
    path = bundle[3] / "evidence/full_gate.json"
    evidence = json.loads(path.read_text())
    evidence["sections"].append(copy.deepcopy(evidence["sections"][0]))
    path.write_text(json.dumps(evidence))
    bundle[2]["qualification"]["evidence"]["full_gate.json"] = {"bytes": path.stat().st_size, "sha256": sha(path)}
    with pytest.raises(gate.PreparationError, match="quality gate"):
        gate.verify_approval(*bundle)


def test_unsigned_upload_extension_is_inert_and_preserves_existing_evidence():
    workflow = yaml.load((ROOT / ".github/workflows/cloud-foundation.yml").read_text(), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["windows"]
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    steps = job["steps"]
    guard = next(step for step in steps if step.get("id") == "signing_bundle_guard")
    assert guard["if"].startswith("false &&") and "github.triggering_actor == 'justintanghx'" in guard["if"]
    assert "steps.build.outcome == 'success'" in guard["if"]
    for step in steps[steps.index(guard) + 1:]:
        assert "steps.signing_bundle_guard.outputs.enabled == 'true'" in step["if"]
    upload = next(step for step in steps if step.get("with", {}).get("name") == "cloud-foundation-windows-${{ github.sha }}")
    assert upload["with"]["path"].splitlines() == [
        "${{ runner.temp }}/costflow-smoke/junit.xml", "${{ runner.temp }}/costflow-smoke/identity.json",
        "${{ runner.temp }}/costflow-build/self-test.txt", "${{ runner.temp }}/costflow-build/identity.json",
        "${{ runner.temp }}/costflow-build/unsigned-build.json"]
    complete = steps[-1]
    assert complete["with"]["path"] == "${{ runner.temp }}/costflow-signing-input/"
    assert complete["with"]["retention-days"] == "1" and "success()" in complete["if"]


def test_public_certifi_bundle_preserved_and_private_pem_refused(bundle):
    import certifi
    policy, manifest, _, root, *_ = bundle
    certs = root / "payload/_internal/certifi"
    certs.mkdir(parents=True)
    public = certs / "cacert.pem"
    public.write_bytes(Path(certifi.where()).read_bytes()) # Public locked dependency data only.
    manifest["files"] = gate.inventory_rows(root / "payload")
    assert gate.verify_input(policy, manifest, root / "payload", root / "source.zip")["unsigned_bytes_match"]
    public.write_text("-----BEGIN CERTIFICATE-----\nAQID\n-----END CERTIFICATE-----\n")
    with pytest.raises(gate.PreparationError, match="decode"):
        gate.inventory_rows(root / "payload")
    public.write_text("-----BEGIN PRIVATE KEY-----\nAQID\n-----END PRIVATE KEY-----\n")
    with pytest.raises(gate.PreparationError, match="public certificate"):
        gate.inventory_rows(root / "payload")
    public.unlink()
    (root / "payload/private.pem").write_text("synthetic private-like placeholder")
    with pytest.raises(gate.PreparationError, match="Private"):
        gate.inventory_rows(root / "payload")


def test_workflow_is_disabled_manual_owner_only_with_pinned_code_and_step_secrets():
    workflow = yaml.load((ROOT / ".github/workflows/cloud-signing-prepared.yml").read_text(), Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    job = workflow["jobs"]["sign"]
    assert job["if"].startswith("false &&")
    for guard in ("github.actor == 'justintanghx'", "github.triggering_actor == 'justintanghx'",
                  "github.run_attempt == 1", "github.workflow_sha == inputs.approved_workflow_sha"):
        assert guard in job["if"]
    assert job["runs-on"] == "windows-2025" and job["timeout-minutes"] == "30"
    assert all(value == "" for name, value in job["env"].items() if name.startswith("FROZEN_"))
    steps = job["steps"]
    pins = {"actions/checkout": "d23441a48e516b6c34aea4fa41551a30e30af803",
        "actions/setup-python": "ece7cb06caefa5fff74198d8649806c4678c61a1",
        "actions/download-artifact": "018cc2cf5baa6db3ef3c5f8a56943fffe632ef53",
        "actions/upload-artifact": "b7c566a772e6b6bfb58ed0dc250532a479d7789f"}
    for step in steps:
        if "uses" in step:
            action, pin = step["uses"].split("@")
            assert pins[action] == pin
    checkouts = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
    assert [step["with"]["ref"] for step in checkouts] == ["${{ github.workflow_sha }}", "${{ env.FROZEN_IMPLEMENTATION_SHA }}"]
    assert all(step["with"]["persist-credentials"] == "false" for step in checkouts)
    secret_steps = [step for step in steps if "secrets." in json.dumps(step)]
    assert len(secret_steps) == 1 and secret_steps[0]["id"] == "prepared"
    assert set(secret_steps[0]["env"]) == {"COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"}
    index = steps.index(secret_steps[0])
    assert "before secret exposure" in steps[index - 1]["name"]
    assert "publication" in steps[index + 1]["run"]
    uploads = [step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 1 and uploads[0]["if"] == "success() && steps.prepared.outcome == 'success'"
    assert uploads[0]["with"]["retention-days"] == "1"
    assert uploads[0]["with"]["path"].splitlines() == [
        "${{ runner.temp }}/costflow-prepared-signing/payload",
        "${{ runner.temp }}/costflow-prepared-signing/readback.json",
        "${{ runner.temp }}/costflow-prepared-signing/result.json"]


def test_signprepared_exits_before_legacy_build_or_upload():
    script = (ROOT / "scripts/release.ps1").read_text()
    start = script.index('if ($ReleasePhase -eq "SignPrepared")')
    stop = script.index('$requestedReleaseVersion =')
    phase = script[start:stop]
    assert "Invoke-PreparedSigning.ps1" in phase and "exit $LASTEXITCODE" in phase
    assert "PyInstaller" not in phase and "vpk" not in phase and "release_226" not in phase
    helper = (ROOT / "scripts/Invoke-PreparedSigning.ps1").read_text()
    assert "EphemeralKeySet" in helper and "PersistKeySet" not in helper
    assert helper.index('COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $null') < helper.index('function Check-Python')
    assert "'/p'" not in helper and "'/f'" not in helper and "Import-PfxCertificate" not in helper
    assert "CngKey]::Open($keyName" not in helper and "$store.Remove(" not in helper and "$store.Add(" not in helper
    assert helper.index('$ownership = [CostFlowSigningOwnership]::new()') < helper.index('$ownership.Import($nativePrivateBlob, $keyName)')
    assert "$ownedKey = $ownership.BorrowKey()" in helper and "$ownership.CleanupKey()" in helper
    assert "$ownership.AddCertificate($store.StoreHandle, $leaf.Handle)" in helper
    assert helper.index('$disposable.Dispose()') < helper.index('$ownership.CleanupKey()')
    assert "Remove-Item" not in helper and "File]::Delete" not in helper and "Directory]::Delete" not in helper
    assert helper.index('[CostFlowSigningNative]::CreateDirectoryExclusive($output)') < helper.index('$outputOwned = $true')
    assert helper.index("Exact target bytes changed before signing") < helper.index("$code = Invoke-SignTool @('sign'")
    assert "VerifySignatureForSignerInfo" in helper and "'/all', '/tw'" in helper
