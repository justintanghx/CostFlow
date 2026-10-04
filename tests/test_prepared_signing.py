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
    approval["custody"]["access_review"].update(owner_only=True, codex_app_excluded=True,
                                               other_writer_app_token_access_reviewed=True)
    approval["custody"]["access_review"]["credential_custody"] = {
        "mode": "owner-trusted-clients", "other_writers_absent": False,
        "owner_attestation_sha256": "4" * 64}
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
    context = {"repository": gate.SIGNING_REPOSITORY, "event": "workflow_dispatch", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "workflow_sha": "4" * 40,
        "approved_workflow_sha": "4" * 40, "ref": "refs/heads/cloud/signing-owner-activation",
        "implementation": copy.deepcopy(approval["implementation"])}
    run = {"id": 123, "run_attempt": 1, "event": "workflow_dispatch", "status": "completed",
        "conclusion": "success", "head_sha": "a" * 40, "path": ".github/workflows/cloud-foundation.yml",
        "actor": {"login": "justintanghx"}, "triggering_actor": {"login": "justintanghx"},
        "repository": {"full_name": gate.REPOSITORY}, "head_repository": {"full_name": gate.REPOSITORY}}
    artifact = {"id": 456, "expired": False, "size_in_bytes": 100,
                "name": "costflow-prepared-unsigned-123-attempt1",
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
        "actions/download-artifact": "3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c",
        "actions/upload-artifact": "b7c566a772e6b6bfb58ed0dc250532a479d7789f"}
    for step in steps:
        if "uses" in step:
            action, pin = step["uses"].split("@")
            assert pins[action] == pin
    checkouts = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
    assert [step["with"]["ref"] for step in checkouts] == ["${{ github.workflow_sha }}", "${{ env.FROZEN_IMPLEMENTATION_SHA }}", "d32fc2f3047186a798e19dd55917cd991d84b211"]
    assert checkouts[2]['if'] == "inputs.signing_scope == 'internal-test'"
    assert all(step["with"]["persist-credentials"] == "false" for step in checkouts)
    secret_steps = [step for step in steps if "secrets." in json.dumps(step)]
    key_steps = [step for step in secret_steps if "COSTFLOW_SIGNING_LEAF_PFX" in json.dumps(step)]
    assert len(key_steps) == 1 and key_steps[0]["id"] == "prepared"
    assert set(key_steps[0]["env"]) == {"COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD", "GITHUB_TOKEN"}
    assert key_steps[0]["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert len(secret_steps) == 5
    assert all("COSTFLOW_BUILD_READ_TOKEN" in json.dumps(step) for step in secret_steps if step not in key_steps)
    assert "github.repository == 'justintanghx/CostFlow-Signing'" in job["if"]
    assert checkouts[1]["with"]["repository"] == "justintanghx/CostFlow"
    index = steps.index(key_steps[0])
    assert "before secret exposure" in steps[index - 1]["name"]
    assert "publication" in steps[index + 1]["run"]
    uploads = [step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 3 and uploads[0]["if"] == "success() && steps.prepared.outcome == 'success'"
    assert uploads[1]['if'] == "success() && steps.prepared.outcome == 'success' && inputs.signing_scope == 'internal-test'"
    assert uploads[1]['with']['path'] == '${{ runner.temp }}/internal-signing-summary.json'
    assert uploads[1]['with']['retention-days'] == '1'
    assert uploads[2]['if'] == "always() && steps.diagnostics.outputs.ready == 'true' && (failure() || cancelled())"
    assert uploads[2]['with']['path'] == '${{ runner.temp }}/costflow-signing-diagnostic.zip'
    assert uploads[2]['with']['retention-days'] == '1'
    assert uploads[0]["with"]["retention-days"] == "1"
    assert uploads[0]["with"]["path"] == "${{ runner.temp }}/costflow-signed-handoff.zip"
    assert "cloud_signed_transport.py" in steps[index + 1]["run"]
    assert "249561088" in steps[index + 1]["run"]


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


@pytest.fixture
def package_handoff(publication, tmp_path):
    """Synthetic receipts only: no certificate, key, Windows or PE execution."""
    policy, receipt, payload, unsigned, *_ = publication
    internal = payload / "_internal"
    internal.mkdir()
    (payload / "data.json").rename(internal / "data.json")
    (internal / "_baked_version.txt").write_text(policy["source"]["release_version"])
    files = gate.inventory_rows(payload)
    unsigned["files"] = copy.deepcopy(files)
    receipt["files"] = copy.deepcopy(files)
    source = tmp_path / "source.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.comment = policy["source"]["commit"].encode()
        for name in (*policy["recipe_sha256"], "requirements/cloud-locks.json",
                     ".python-version", "costflow/__init__.py"):
            raw = (ROOT / name).read_bytes()
            if name == "costflow/__init__.py":
                # This retained synthetic receipt tests its explicit historical
                # policy, independently of the current private rc proposal.
                raw = f'__version__ = "{policy["source"]["release_version"]}"\n'.encode()
            archive.writestr(name, raw)
            if name in policy["recipe_sha256"]:
                policy["recipe_sha256"][name] = hashlib.sha256(raw).hexdigest()
    unsigned["recipe_sha256"] = copy.deepcopy(policy["recipe_sha256"])
    unsigned["source_archive"] = {"bytes": source.stat().st_size, "sha256": sha(source)}
    context = {"schema": "costflow.prepared_package_handoff.v1", "approval_sha256": "f" * 64}
    for name, value in (("policy", policy), ("unsigned", unsigned)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(value))
        context[name] = {"path": str(path), "sha256": sha(path)}
    receipt["unsigned_manifest_sha256"] = context["unsigned"]["sha256"]
    readback = tmp_path / "readback.json"
    readback.write_text(json.dumps(receipt))
    context["readback"] = {"path": str(readback), "sha256": sha(readback)}
    result = native_result(policy)
    result["unsigned_manifest_sha256"] = context["unsigned"]["sha256"]
    result["readback_sha256"] = context["readback"]["sha256"]
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result))
    context["result"] = {"path": str(path), "sha256": sha(path)}
    context["source_archive"] = {"path": str(source), "sha256": sha(source)}
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps(context))
    return handoff, payload, context, tmp_path / "new-package", receipt


def package_call(package_handoff, **kwargs):
    from scripts.make_update_package import build_prepared_package
    handoff, payload, _, output, _ = package_handoff
    return build_prepared_package(handoff, sha(handoff), str(payload), str(output), **kwargs)


def test_prepared_packager_reuses_exact_signed_bytes_and_cleanup(package_handoff):
    before = gate.inventory_rows(package_handoff[1])
    result = package_call(package_handoff)
    proof = json.loads((package_handoff[3] / "package-readback.json").read_text())
    assert result["prepared_package"] == proof
    assert proof["packaged_tree_matches"] is True
    assert all(proof[key] is False for key in gate._disabled())
    assert gate.inventory_rows(package_handoff[1]) == before
    with zipfile.ZipFile(package_handoff[3] / f"CostFlow-{result['latest_version']}.zip") as archive:
        assert archive.read("CostFlow.exe") == (package_handoff[1] / "CostFlow.exe").read_bytes()
    first = (package_handoff[3] / "manifest.json").read_bytes()
    with pytest.raises(gate.PreparationError):
        package_call(package_handoff)
    assert (package_handoff[3] / "manifest.json").read_bytes() == first


@pytest.mark.parametrize("change", ["unsigned_hash", "cleanup", "native_code", "missing_timestamp",
    "stale_source", "private_extra", "omitted_file", "stamp", "no_stamp", "old_result", "version"])
def test_prepared_package_rejects_unqualified_or_changed_inputs_before_output(package_handoff, change):
    handoff, payload, context, output, _ = package_handoff
    kwargs = {}
    if change in {"cleanup", "native_code", "old_result"}:
        path = Path(context["result"]["path"])
        value = json.loads(path.read_text())
        if change == "cleanup":
            value["cleanup"]["key_handle_delete_succeeded"] = False
        elif change == "native_code":
            value["native_codes"]["ProviderFree"] = "0x00000007"
        else:
            value["schema"] = "costflow.prepared_signing_result.v2"
        path.write_text(json.dumps(value))
        context["result"]["sha256"] = sha(path)
    elif change == "unsigned_hash":
        context["unsigned"]["sha256"] = "0" * 64
    elif change == "missing_timestamp":
        path = Path(context["readback"]["path"])
        value = json.loads(path.read_text())
        value["signatures"][0]["timestamp"]["verified"] = False
        path.write_text(json.dumps(value))
        context["readback"]["sha256"] = sha(path)
    elif change == "stale_source":
        Path(context["source_archive"]["path"]).write_bytes(b"changed source")
    elif change == "private_extra":
        (payload / "fake.pfx").write_bytes(b"labelled synthetic placeholder")
    elif change == "omitted_file":
        (payload / "_internal/data.json").unlink()
    elif change == "stamp":
        (payload / "_internal/_baked_version.txt").write_text("2.4.7")
    elif change == "no_stamp":
        (payload / "_internal/_baked_version.txt").unlink()
    else:
        kwargs["expected_version"] = "2.4.7"
    handoff.write_text(json.dumps(context))
    with pytest.raises((gate.PreparationError, OSError)):
        package_call(package_handoff, **kwargs)
    assert not output.exists()


def test_package_failure_leaves_evidence_without_success_receipt(package_handoff, monkeypatch):
    from scripts import make_update_package
    original = make_update_package.build_package
    def corrupted(*args, **kwargs):
        result = original(*args, **kwargs)
        archive_path = package_handoff[3] / f"CostFlow-{result['latest_version']}.zip"
        with zipfile.ZipFile(archive_path, "a") as archive:
            archive.writestr("_internal/extra.dll", b"unexpected")
        return result
    monkeypatch.setattr(make_update_package, "build_package", corrupted)
    with pytest.raises(gate.PreparationError):
        package_call(package_handoff)
    assert (package_handoff[3] / "manifest.json").exists()
    assert not (package_handoff[3] / "package-readback.json").exists()


@pytest.mark.parametrize("root_alias", [False, True])
def test_prepared_package_rejects_parent_alias_output_inside_signed_input(package_handoff, root_alias):
    from scripts.make_update_package import build_prepared_package
    handoff, payload, _, _, _ = package_handoff
    sibling = payload.parent / "ordinary-sibling"
    sibling.mkdir()
    alias = sibling / ".." / payload.name
    source = alias if root_alias else payload
    output = (payload if root_alias else alias) / "new-package"
    before = gate.inventory_rows(payload)
    with pytest.raises(gate.PreparationError):
        build_prepared_package(handoff, sha(handoff), str(source), str(output))
    assert not output.exists()
    assert gate.inventory_rows(payload) == before


@pytest.mark.parametrize("layout", ["update", "portable", "full_nupkg"])
@pytest.mark.parametrize("change", [None, "dependency", "missing", "alias", "unapproved_metadata", "case"])
def test_all_packaged_members_are_bound_to_the_signed_tree(package_handoff, layout, change):
    _, payload, _, output, receipt = package_handoff
    prefix = {"update": "", "portable": "current/", "full_nupkg": "lib/app/"}[layout]
    path = output.with_suffix(".zip")
    with zipfile.ZipFile(path, "w") as archive:
        for row in receipt["files"]:
            name = row["path"]
            if change == "missing" and name == "_internal/data.json":
                continue
            raw = (payload / name).read_bytes()
            archive.writestr(prefix + name, b"tampered" if change == "dependency" and name == "_internal/data.json" else raw)
        if layout == "portable":
            archive.writestr(".portable", b"")
        if change == "alias":
            archive.writestr("../CostFlow.exe", b"escape")
        elif change == "case":
            archive.writestr(prefix + "costflow.EXE", b"overlap")
        elif change == "unapproved_metadata":
            archive.writestr("unexpected.json", b"extra")
    if change:
        with pytest.raises(ValueError):
            gate.verify_packaged_tree(receipt, path, layout)
    else:
        result = gate.verify_packaged_tree(receipt, path, layout)
        assert result["packaged_tree_matches"] and result["sha256"] == sha(path)


def test_hash_selected_generated_metadata_cannot_replace_payload(package_handoff):
    _, payload, _, output, receipt = package_handoff
    path = output.with_suffix(".nupkg")
    with zipfile.ZipFile(path, "w") as archive:
        for row in receipt["files"]:
            archive.writestr("lib/app/" + row["path"], (payload / row["path"]).read_bytes())
        archive.writestr("CostFlow.nuspec", b"synthetic metadata")
    additions = [{"path": "CostFlow.nuspec", "bytes": len(b"synthetic metadata"),
                  "sha256": hashlib.sha256(b"synthetic metadata").hexdigest()}]
    assert gate.verify_packaged_tree(receipt, path, "full_nupkg", additions)["packaged_tree_matches"]
    additions.append({**receipt["files"][0], "path": "lib/app/CostFlow.exe"})
    with pytest.raises(gate.PreparationError):
        gate.verify_packaged_tree(receipt, path, "full_nupkg", additions)


def test_exact_whole_bundle_intake_is_separate_from_custody(package_handoff, bundle):
    handoff, payload, context, _, _ = package_handoff
    _, _, approval, root, _, run, artifact = bundle
    policy = json.loads(Path(context["policy"]["path"]).read_text())
    unsigned = json.loads(Path(context["unsigned"]["path"]).read_text())
    (root / "unsigned.json").write_bytes(Path(context["unsigned"]["path"]).read_bytes())
    # Move public selected fixture files out of the transport root.
    transport = root / "transport"
    transport.mkdir()
    (root / "unsigned.json").rename(transport / "unsigned.json")
    Path(context["source_archive"]["path"]).rename(transport / "source.zip")
    payload.rename(transport / "payload")
    (root / "evidence").rename(transport / "evidence")
    result = gate.verify_intake(policy, unsigned, transport, approval["build"], run, artifact)
    assert result["intake_consistent"] and result["signing_allowed"] is False
    (transport / "unexpected.txt").write_text("extra")
    with pytest.raises(gate.PreparationError, match="layout"):
        gate.verify_intake(policy, unsigned, transport, approval["build"], run, artifact)


@pytest.mark.parametrize("field,value", [("name", "costflow-unsigned-evidence"), ("expired", True),
                                       ("id", True), ("size_in_bytes", True)])
def test_receipts_or_expired_artifact_cannot_enter_signing_intake(bundle, field, value):
    policy, manifest, approval, root, context, run, artifact = bundle
    artifact[field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(policy, manifest, approval, root, context, run, artifact)


@pytest.mark.parametrize("field,value", [("owner_only", False), ("codex_app_excluded", False),
    ("other_writer_app_token_access_reviewed", False), ("source_read_token_repository", "other/repo"),
    ("source_read_token_permissions", {"contents": "write", "actions": "read"})])
def test_missing_isolation_or_broad_source_token_cannot_authorize_custody(bundle, field, value):
    bundle[2]["custody"]["access_review"][field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


def test_primary_repository_cannot_be_the_real_key_destination(bundle):
    bundle[2]["repository"] = gate.REPOSITORY
    bundle[4]["repository"] = gate.REPOSITORY
    bundle[2]["custody"]["destination"] = f"{gate.REPOSITORY} repository Actions secrets"
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


@pytest.mark.parametrize("mode,absent,attestation", [
    ("", False, "4" * 64), ("owner-trusted-clients", True, "4" * 64),
    ("exclusive-owner-credentials", False, "4" * 64),
    ("exclusive-owner-credentials", 1, "4" * 64),
    ("owner-trusted-clients", False, ""),
])
def test_reviewed_access_cannot_replace_owner_credential_custody_attestation(bundle, mode, absent, attestation):
    bundle[2]["custody"]["access_review"]["credential_custody"] = {
        "mode": mode, "other_writers_absent": absent, "owner_attestation_sha256": attestation}
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


@pytest.mark.parametrize("mode,absent", [("owner-trusted-clients", False), ("exclusive-owner-credentials", True)])
def test_future_owner_custody_modes_preserve_explicit_writer_distinction(bundle, mode, absent):
    clients = bundle[2]["custody"]["access_review"]["credential_custody"]
    clients.update(mode=mode, other_writers_absent=absent)
    result = gate.verify_approval(*bundle)
    assert result["custody_access_authenticated"] is False
    assert result["signing_allowed"] is False


def test_prior_approval_schema_cannot_skip_credential_custody_attestation(bundle):
    bundle[2]["schema"] = "costflow.prepared_signing_approval.v2"
    with pytest.raises(gate.PreparationError):
        gate.verify_approval(*bundle)


def test_json_self_hash_refuses_links_before_reading_bytes(tmp_path, monkeypatch):
    ordinary = tmp_path / "public.json"
    ordinary.write_text("synthetic metadata")
    alias = tmp_path / "alias.json"
    alias.symlink_to(ordinary)
    def no_open(*args, **kwargs):
        pytest.fail("Link input bytes must never be opened")
    monkeypatch.setattr(Path, "open", no_open)
    with pytest.raises(gate.PreparationError, match="Link"):
        gate._sha256(alias)


@pytest.fixture
def assembled_release(package_handoff, tmp_path, request):
    """Tiny synthetic 2.4.7 bytes; no actual signing, Velopack or installer runs."""
    from scripts.release_226_feed import prepare_release_feed
    handoff, payload, context, _, receipt = package_handoff
    loaded = {name: json.loads(Path(context[name]["path"]).read_text())
              for name in ("policy", "unsigned", "result")}
    version = "2.4.7"
    for value in loaded.values():
        value["source"]["release_version"] = version
    receipt["source"]["release_version"] = version
    (payload / "_internal/_baked_version.txt").write_text(version)
    loaded["unsigned"]["files"] = gate.inventory_rows(payload)
    receipt["files"] = gate.inventory_rows(payload)
    source = Path(context["source_archive"]["path"])
    with zipfile.ZipFile(source) as archive:
        source_files = {name: archive.read(name) for name in archive.namelist()}
    source_files["costflow/__init__.py"] = b'__version__ = "2.4.7"\n'
    with zipfile.ZipFile(source, "w") as archive:
        archive.comment = loaded["policy"]["source"]["commit"].encode()
        for name, raw in source_files.items():
            archive.writestr(name, raw)
    context["source_archive"]["sha256"] = sha(source)
    loaded["unsigned"]["source_archive"] = {"bytes": source.stat().st_size, "sha256": sha(source)}
    for name in ("policy", "unsigned"):
        path = Path(context[name]["path"])
        path.write_text(json.dumps(loaded[name]))
        context[name]["sha256"] = sha(path)
    receipt["unsigned_manifest_sha256"] = context["unsigned"]["sha256"]
    path = Path(context["readback"]["path"])
    path.write_text(json.dumps(receipt))
    context["readback"]["sha256"] = sha(path)
    loaded["result"].update(unsigned_manifest_sha256=context["unsigned"]["sha256"],
                            readback_sha256=context["readback"]["sha256"])
    path = Path(context["result"]["path"])
    path.write_text(json.dumps(loaded["result"]))
    context["result"]["sha256"] = sha(path)
    handoff.write_text(json.dumps(context))
    gate.verify_prepared_handoff(handoff, sha(handoff), payload)

    baseline = tmp_path / "CostFlow-2.4.6-full.nupkg"
    with zipfile.ZipFile(baseline, "w") as archive:
        archive.writestr("lib/app/CostFlow.exe", b"synthetic published baseline")
    full, portable = tmp_path / "CostFlow-2.4.7-full.nupkg", tmp_path / "CostFlow-win-Portable-2.4.7.zip"
    metadata = {"CostFlow.nuspec": b"<package><metadata><id>CostFlow</id><version>2.4.7</version></metadata></package>",
                "[Content_Types].xml": b"<Types/>"}
    variation = getattr(request, "param", None)
    if variation == "nuspec_version":
        metadata["CostFlow.nuspec"] = metadata["CostFlow.nuspec"].replace(b"2.4.7", b"2.4.6")
    elif variation == "nuspec_id":
        metadata["CostFlow.nuspec"] = metadata["CostFlow.nuspec"].replace(b"CostFlow", b"OtherProduct")
    with zipfile.ZipFile(full, "w", zipfile.ZIP_STORED) as archive:
        for row in receipt["files"]:
            archive.writestr("lib/app/" + row["path"], (payload / row["path"]).read_bytes())
        for name, raw in metadata.items():
            archive.writestr(name, raw)
    with zipfile.ZipFile(portable, "w") as archive:
        for row in receipt["files"]:
            archive.writestr("current/" + row["path"], (payload / row["path"]).read_bytes())
        archive.writestr(".portable", b"")
    delta = tmp_path / "CostFlow-2.4.7-delta.nupkg"
    delta.write_bytes(b"synthetic delta; no patch executed")
    def row(path, version, kind):
        raw = path.read_bytes()
        return {"PackageId": "CostFlow", "Version": version, "Type": kind, "FileName": path.name,
                "Size": len(raw), "SHA1": hashlib.sha1(raw).hexdigest(), "SHA256": sha(path)}  # noqa: S324
    previous = tmp_path / "previous-feed.json"
    previous.write_text(json.dumps({"Assets": [row(baseline, "2.4.6", "Full")]}))
    feed = tmp_path / "releases.win.json"
    feed.write_text(json.dumps({"Assets": [row(baseline, "2.4.6", "Full"),
        row(full, version, "Full"), row(delta, version, "Delta")]}))
    prepared = prepare_release_feed(previous_feed_path=previous, generated_feed_path=feed,
        baseline_full_nupkg_path=baseline, full_nupkg_path=full, delta_nupkg_path=delta,
        release_version=version, previous_version="2.4.6")
    reconstructed = tmp_path / "reconstructed.nupkg"
    with zipfile.ZipFile(prepared["full"]) as archive, zipfile.ZipFile(reconstructed, "w", zipfile.ZIP_DEFLATED) as target:
        for name in reversed(archive.namelist()):
            target.writestr(name, archive.read(name))
    assets = {"full_nupkg": prepared["full"], "delta_nupkg": prepared["delta"], "feed": feed,
              "baseline_full_nupkg": baseline, "portable": portable}
    for label, name in (("setup", "CostFlow-win-Setup-2.4.7.exe"),
                        ("full_setup", "CostFlow-Full-Setup-2.4.7.exe")):
        assets[label] = tmp_path / name
        assets[label].write_bytes(b"synthetic wrapper; never executed")
    def descriptor(path):
        return {"path": str(path), "bytes": path.stat().st_size, "sha256": sha(path)}
    full_gate = tmp_path / "gate.json"
    full_gate.write_text('{"fixture":"synthetic passed Gate assertion"}')
    build = {"schema": "costflow.product_recovery_signed_build.v1", "ready": True,
        "release_version": version, "remote_writes": False, "pfx_used": False,
        "binding": {"commit": loaded["policy"]["source"]["commit"], "tree": loaded["policy"]["source"]["tree"],
                    "source_archive_path": str(source), "source_archive_sha256": sha(source)},
        "signer_thumbprint": gate.SIGNER["thumbprint"],
        "full_gate": {"status": "passed", "path": str(full_gate), "sha256": sha(full_gate)},
        "previous_feed": descriptor(previous),
        "assets": [{"label": label, **descriptor(path)} for label, path in assets.items()]}
    manifest = tmp_path / "signed-build.json"
    manifest.write_text(json.dumps(build))
    updater = tmp_path / "Update.exe"
    updater.write_bytes(b"synthetic updater; never executed")
    additions = [{"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                 for name, raw in metadata.items()]
    return {"handoff": handoff, "payload": payload, "manifest": manifest, "build": build,
            "assets": assets, "additions": additions, "reconstructed": reconstructed, "updater": updater}


def assembly_call(fixture):
    return gate.verify_assembled_release(fixture["handoff"], sha(fixture["handoff"]), fixture["payload"],
        fixture["manifest"], sha(fixture["manifest"]), fixture["additions"],
        fixture["reconstructed"], fixture["updater"], sha(fixture["updater"]))


def test_full_assembly_reuses_controllers_and_accepts_recompressed_delta_readback(assembled_release):
    from scripts import release_226_tail as tail
    result = assembly_call(assembled_release)
    assert result["assembly_bindings_match"] and result["delta_readback"]["all_members_match"]
    assert result["delta_readback"]["reconstructed_sha256"] != result["full_nupkg"]["sha256"]
    assert all(result[name] is False for name in gate._disabled())
    assert result["delta_readback"]["patch_execution_authenticated"] is False
    assert result["wrapper_signatures_verified"] is result["installer_payload_verified"] is False
    assert tail.RELEASE_VERSION == "2.4.6" and tail.PREVIOUS_VERSION == "2.4.5"
    with pytest.raises(ValueError):
        tail._validate_signed_build(assembled_release["manifest"])


@pytest.mark.parametrize("change", ["delta_dependency", "extra_member", "archive_alias", "feed_digest",
    "source", "bool_size", "waiver", "wrapper_bytes", "reconstructed_alias", "metadata_payload", "updater_name"])
def test_assembly_rejects_stale_unsafe_or_incomplete_bindings(assembled_release, change):
    f = assembled_release
    before = gate.inventory_rows(f["payload"])
    if change in {"delta_dependency", "extra_member", "archive_alias"}:
        with zipfile.ZipFile(f["reconstructed"]) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        if change == "delta_dependency":
            files["lib/app/_internal/data.json"] = b"changed dependency"
        else:
            files["../escape" if change == "archive_alias" else "extra.json"] = b"extra"
        with zipfile.ZipFile(f["reconstructed"], "w") as archive:
            for name, raw in files.items():
                archive.writestr(name, raw)
    elif change == "feed_digest":
        path = f["assets"]["feed"]
        value = json.loads(path.read_text())
        value["Assets"][0]["ContentDigest"]["sha256"] = "0" * 64
        path.write_text(json.dumps(value))
        next(row for row in f["build"]["assets"] if row["label"] == "feed").update(
            bytes=path.stat().st_size, sha256=sha(path))
    elif change == "source":
        f["build"]["binding"]["tree"] = "0" * 40
    elif change == "bool_size":
        f["build"]["assets"][0]["bytes"] = True
    elif change == "waiver":
        f["build"]["full_gate"] = {"status": "waived", "authority": "explicit_product_owner_instruction", "reason": "fixture"}
    elif change == "wrapper_bytes":
        f["assets"]["setup"].write_bytes(b"changed after manifest selection")
    elif change == "reconstructed_alias":
        f["reconstructed"] = f["assets"]["full_nupkg"]
    elif change == "metadata_payload":
        f["additions"].append({"path": "lib/app/_internal/unapproved.txt", "bytes": 1, "sha256": "a" * 64})
    else:
        other = f["updater"].with_name("arbitrary.exe")
        f["updater"].rename(other)
        f["updater"] = other
    f["manifest"].write_text(json.dumps(f["build"]))
    with pytest.raises(ValueError):
        assembly_call(f)
    assert gate.inventory_rows(f["payload"]) == before


def test_upgrade_rollback_fixture_uses_retained_baseline_and_stays_disabled(assembled_release, monkeypatch):
    from scripts import cloud_release_assets, release_226_canary
    result = assembly_call(assembled_release)
    with pytest.raises(gate.PreparationError, match="immutable v2.4.6"):
        release_226_canary.plan_prepared_upgrade(result)
    real_known = cloud_release_assets.known_asset
    baseline = next(row for row in result["assets"] if row["label"] == "baseline_full_nupkg")
    def synthetic_inventory(asset_id):
        row = real_known(asset_id)
        if asset_id == 598034912:
            row.update(bytes=baseline["bytes"], sha256=baseline["sha256"])
        return row
    monkeypatch.setattr(cloud_release_assets, "known_asset", synthetic_inventory)
    monkeypatch.setattr(release_226_canary.subprocess, "run", lambda *a, **kw: pytest.fail("process launched"))
    plan = release_226_canary.plan_prepared_upgrade(result)
    assert plan["ready"] is False and plan["from_version"] == "2.4.6" and plan["to_version"] == "2.4.7"
    assert plan["required_baseline_setup"] == real_known(598034903)
    assert plan["rollback_inputs"]["previous_feed"] == result["previous_feed"]
    assert {case["id"] for case in plan["cases"]} == {"native_signatures", "fresh_setup", "fresh_full_setup",
        "gui_delta_upgrade", "gui_full_fallback", "tampered_rejection", "rollback"}
    assert all(plan[name] is False for name in ("network_executed", "files_staged", "processes_launched",
        "trust_store_changed", "production_writes", "native_install_upgrade_rollback_qualified"))


@pytest.mark.parametrize("target,baseline", [("2.4.6", "2.4.6"), ("2.4.5", "2.4.6"),
                                            ("", "2.4.6"), ("2.4.7", "")])
def test_explicit_assembly_versions_never_relabel_same_or_older_build(target, baseline):
    from scripts.release_226_feed import release_versions
    with pytest.raises(ValueError):
        release_versions(target, baseline)


def test_assembly_cli_exposes_readback_without_native_or_release_authority(assembled_release, tmp_path, capsys):
    f = assembled_release
    metadata = tmp_path / "generated-metadata.json"
    metadata.write_text(json.dumps({"files": f["additions"]}))
    arguments = ["assembly", "--artifact-root", str(f["payload"]),
        "--context", str(f["handoff"]), "--context-sha256", sha(f["handoff"]),
        "--manifest", str(f["manifest"]), "--manifest-sha256", sha(f["manifest"]),
        "--additions", str(metadata), "--additions-sha256", sha(metadata),
        "--package", str(f["reconstructed"]), "--updater", str(f["updater"]), "--updater-sha256", sha(f["updater"])]
    assert gate.main(arguments) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["assembly_bindings_match"] is True
    assert result["native_verification_performed"] is result["signing_allowed"] is False
    assert gate.main(["assembly", "--artifact-root", str(f["payload"])]) == 2
    assert json.loads(capsys.readouterr().out)["execution_enabled"] is False


def test_assembly_detects_asset_mutation_during_readback(assembled_release, monkeypatch):
    original = gate.verify_packaged_tree
    def mutated(*args, **kwargs):
        result = original(*args, **kwargs)
        assembled_release["assets"]["full_setup"].write_bytes(b"changed during verification")
        return result
    monkeypatch.setattr(gate, "verify_packaged_tree", mutated)
    with pytest.raises(gate.PreparationError, match="changed"):
        assembly_call(assembled_release)


@pytest.mark.parametrize("assembled_release", ["nuspec_version", "nuspec_id"], indirect=True)
def test_assembly_rejects_self_consistent_package_with_wrong_nuget_identity(assembled_release):
    with pytest.raises(gate.PreparationError, match="NuGet identity/version"):
        assembly_call(assembled_release)


def test_shared_handoff_validates_policy_before_selecting_archive_members(package_handoff, monkeypatch):
    handoff, payload, context, _, _ = package_handoff
    path = Path(context["policy"]["path"])
    policy = json.loads(path.read_text())
    policy["recipe_sha256"] = {"unapproved.key": "0" * 64}
    path.write_text(json.dumps(policy))
    context["policy"]["sha256"] = sha(path)
    handoff.write_text(json.dumps(context))
    monkeypatch.setattr(gate, "verify_source_archive", lambda *a: pytest.fail("unapproved source selection"))
    with pytest.raises(gate.PreparationError, match="recipe pins"):
        gate.verify_prepared_handoff(handoff, sha(handoff), payload)


def test_assembly_rejects_reconstruction_mutation_during_final_readback(assembled_release, monkeypatch):
    original = gate.verify_prepared_handoff
    calls = 0

    def mutate_after_content_check(*args, **kwargs):
        nonlocal calls
        result = original(*args, **kwargs)
        calls += 1
        if calls == 2:
            with assembled_release["reconstructed"].open("ab") as stream:
                stream.write(b"changed after reconstructed content verification")
        return result

    monkeypatch.setattr(gate, "verify_prepared_handoff", mutate_after_content_check)
    with pytest.raises(gate.PreparationError, match="Reconstructed delta changed"):
        assembly_call(assembled_release)



def test_internal_readback_requires_truthful_full_native_contract(publication):
    from scripts import cloud_signing_trust as trust

    policy, receipt, root, unsigned, unsigned_hash, *_ = publication
    receipt["schema"] = "costflow.cloud_signing_readback.v2"
    receipt["verification_policy"] = "internal-disposable-test-v1"
    proof = {"mode": "internal-disposable-test-v1", **trust.INTERNAL_VERIFICATION,
             "publisher_chain_valid": True, "leaf_identity_valid": True,
             "code_signing_eku_valid": True, "certificate_constraints_valid": True,
             "current_validity_valid": True, "cms_signature_valid": True,
             "pe_content_digest_valid": True, "authenticode": "Valid", "signtool_exit_code": 0,
             "rfc3161_sha256_imprint_valid": True, "timestamp_signature_valid": True,
             "timestamp_eku_valid": True, "timestamp_chain_valid": True,
             "timestamp_time_binding_valid": True, "timestamp_authority_revocation_qualified": True,
             "public_smartscreen_reputation_qualified": False}
    receipt["signatures"][0]["internal_verification"] = proof
    gate.verify_readback(policy, receipt, root, unsigned, unsigned_hash)
    for name in ("publisher_revocation_qualified", "timestamp_authority_revocation_qualified", "cms_signature_valid", "public_smartscreen_reputation_qualified", "leaf_identity_valid"):
        altered = copy.deepcopy(receipt)
        altered["signatures"][0]["internal_verification"][name] = not proof[name]
        with pytest.raises(gate.PreparationError):
            gate.verify_readback(policy, altered, root, unsigned, unsigned_hash)
    legacy_claim = copy.deepcopy(receipt)
    legacy_claim["schema"] = "costflow.cloud_signing_readback.v1"
    with pytest.raises(gate.PreparationError):
        gate.verify_readback(policy, legacy_claim, root, unsigned, unsigned_hash)
