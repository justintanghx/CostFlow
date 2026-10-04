"""Public synthetic adapter/worker tests; never consume Secrets, sign or change trust."""

from __future__ import annotations

import base64
import copy
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from scripts import build_owner_signing_launch as launch
from scripts import cloud_internal_signing as internal
from scripts import cloud_signed_transport as transport
from scripts import cloud_signing_input_inspection as consumer
from scripts import release_signing_preflight as gate
from tests.test_cloud_signing_input_inspection import archive as archive  # noqa: F401
from tests.test_owner_signing_handoff import run_pwsh
from tests.test_prepared_signing import native_result

ROOT = Path(__file__).resolve().parents[1]


def write(path, value):
    path.write_bytes(consumer.encoded(value))
    return gate._sha256(path)


@pytest.fixture
def prepared(archive, monkeypatch, tmp_path):
    outer, scratch, policy, members, reframe = archive
    experiment = json.loads(members["experiment.json"])
    experiment["payload"].append({"path": "empty.txt", "bytes": 0, "sha256": consumer.digest(b"")})
    experiment["payload"].sort(key=lambda row: row["path"])
    members["payload/empty.txt"] = b""
    members["experiment.json"] = consumer.encoded(experiment)
    reframe()
    manifest, target = consumer.inspect_archive(outer, scratch, policy)
    manifest = copy.deepcopy(manifest)
    (scratch / "payload").mkdir()
    for row in manifest["files"]:
        path = scratch / "payload" / row["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(members["payload/" + row["path"]])
    (scratch / "evidence").mkdir()
    for row in manifest["original_evidence"]:
        (scratch / row["path"]).write_bytes(members[row["path"]])
    write(scratch / internal.MANIFEST, manifest)
    native = internal.native_receipt()
    native["input"].update(
        {
            k: manifest[k]
            for k in ("source", "producer", "artifact", "source_archive", "original_evidence")
        }
    )
    native["input"].update(
        internal_manifest_sha256=consumer.digest(consumer.encoded(manifest)),
        payload_inventory_sha256=consumer.digest(consumer.encoded(manifest["files"])),
        payload_files=len(manifest["files"]),
        payload_bytes=sum(r["bytes"] for r in manifest["files"]),
        sign_targets=[target],
    )
    monkeypatch.setattr(internal, "native_receipt", lambda root=ROOT: copy.deepcopy(native))
    approval = internal.pending_approval()
    approval.update(enabled=True, implementation={"commit": "b" * 40, "tree": "c" * 40})
    approval["custody"]["approved"] = True
    approval["custody"]["access_review"].update(
        owner_only=True, codex_app_excluded=True, other_writer_app_token_access_reviewed=True
    )
    approval["custody"]["access_review"]["credential_custody"] = {
        "mode": "owner-trusted-clients",
        "other_writers_absent": False,
        "owner_attestation_sha256": "4" * 64,
    }
    approval["signing"].update(approved=True, zero_spend_sha256="2" * 64)
    approval["confirmation"]["approved"] = True
    context = {
        "repository": gate.SIGNING_REPOSITORY,
        "event": "workflow_dispatch",
        "actor": "justintanghx",
        "triggering_actor": "justintanghx",
        "attempt": 1,
        "workflow_sha": "9" * 40,
        "approved_workflow_sha": "9" * 40,
        "ref": internal.REF,
        "implementation": approval["implementation"],
    }
    producer, artifact = native["input"]["producer"], native["input"]["artifact"]
    run = {
        "id": producer["run_id"],
        "run_attempt": 1,
        "event": "push",
        "status": "completed",
        "conclusion": "success",
        "head_sha": producer["workflow_commit"],
        "head_branch": producer["branch"],
        "path": producer["workflow_path"],
        "actor": {"login": "justintanghx"},
        "triggering_actor": {"login": "justintanghx"},
        "repository": {"full_name": gate.REPOSITORY},
        "head_repository": {"full_name": gate.REPOSITORY},
    }
    api_artifact = {
        "id": artifact["id"],
        "name": artifact["name"],
        "expired": False,
        "size_in_bytes": artifact["bytes"],
        "digest": "sha256:" + artifact["sha256"],
        "workflow_run": {
            "id": run["id"],
            "head_sha": run["head_sha"],
            "head_branch": run["head_branch"],
        },
    }
    api = scratch.parent / "costflow-signing-api"
    api.mkdir()
    write(api / "sdk.json", native["sdk"])
    return policy, manifest, approval, scratch, context, run, api_artifact, native, outer, api


def test_internal_presign_reuses_complete_source_inventory_and_exact_native_binding(prepared):
    result = internal.verify_approval(*prepared[:7])
    assert result["internal_approval_consistent"] is True and result["signing_allowed"] is False
    assert (prepared[3] / "payload/empty.txt").stat().st_size == 0
    with pytest.raises(gate.PreparationError, match="schema"):
        gate.verify_input(
            prepared[0], prepared[1], prepared[3] / "payload", prepared[3] / "source.zip"
        )
    with pytest.raises(gate.PreparationError, match="schema"):
        gate.verify_approval(*prepared[:7])


@pytest.mark.parametrize(
    "change",
    [
        "schema",
        "scope",
        "source",
        "recipe",
        "producer",
        "artifact",
        "source_archive",
        "inventory",
        "targets",
        "original_evidence",
        "qualification",
        "payload",
        "extra",
        "empty_native",
        "sdk",
    ],
)
def test_native_identity_and_payload_drift_fail_before_custody(prepared, change):
    policy, manifest, _, root, *_ = prepared
    if change == "schema":
        manifest["schema"] = "costflow.cloud_signing_input.v1"
    elif change == "scope":
        manifest["scope"] = "public-release"
    elif change == "source":
        manifest["source"] = {}
    elif change == "recipe":
        manifest["recipe_sha256"] = {}
    elif change in {"producer", "artifact", "source_archive", "original_evidence"}:
        manifest[change] = {}
    elif change == "inventory":
        manifest["files"][0]["sha256"] = "a" * 64
    elif change == "targets":
        manifest["sign_targets"].append("data.bin")
    elif change == "qualification":
        manifest["qualification"]["release_qualified"] = True
    elif change == "payload":
        (root / "payload/data.bin").write_bytes(b"drift")
    elif change == "extra":
        (root / "payload/extra.txt").write_bytes(b"drift")
    elif change == "empty_native":
        (root / "payload/CostFlow.exe").write_bytes(b"")
    else:
        sdk = json.loads((prepared[-1] / "sdk.json").read_bytes())
        sdk["tool"]["sha256_before"] = "a" * 64
        write(prepared[-1] / "sdk.json", sdk)
    with pytest.raises(gate.PreparationError):
        internal.verify_approval(*prepared[:7])


@pytest.mark.parametrize(
    "change",
    [
        "retry",
        "actor",
        "producer_event",
        "producer_run",
        "expired",
        "artifact_digest",
        "artifact_size",
    ],
)
def test_original_producer_cannot_be_relabelled_or_replaced(prepared, change):
    run, artifact = prepared[5:7]
    if change == "retry":
        run["run_attempt"] = 2
    elif change == "actor":
        run["actor"]["login"] = "writer"
    elif change == "producer_event":
        run["event"] = "workflow_dispatch"
    elif change == "producer_run":
        run["id"] += 1
    elif change == "expired":
        artifact["expired"] = True
    elif change == "artifact_digest":
        artifact["digest"] = "sha256:" + "a" * 64
    else:
        artifact["size_in_bytes"] += 1
    with pytest.raises(gate.PreparationError):
        internal.verify_approval(*prepared[:7])


@pytest.mark.parametrize(
    "change",
    [
        "legacy_schema",
        "disabled",
        "wrong_ref",
        "wrong_actor",
        "trust_machine",
        "manifest_hash",
        "inventory_hash",
        "receipt_hash",
        "sdk_hash",
        "cost_missing",
        "custody_missing",
        "confirmation_missing",
        "qualification",
        "limits",
    ],
)
def test_internal_authority_is_explicit_and_does_not_inherit_product_authority(prepared, change):
    approval, context = prepared[2], prepared[4]
    if change == "legacy_schema":
        approval["schema"] = "costflow.prepared_signing_approval.v3"
    elif change == "disabled":
        approval["enabled"] = False
    elif change == "wrong_ref":
        context["ref"] = "refs/heads/cloud/signing-owner-activation"
    elif change == "wrong_actor":
        context["actor"] = "writer"
    elif change == "trust_machine":
        approval["signing"]["trust"]["location"] = "LocalMachine"
    elif change == "manifest_hash":
        approval["internal_manifest_sha256"] = "a" * 64
    elif change == "inventory_hash":
        approval["payload_inventory_sha256"] = "a" * 64
    elif change == "receipt_hash":
        approval["inspection_receipt_sha256"] = "a" * 64
    elif change == "sdk_hash":
        approval["signing"]["signtool_sha256"] = "a" * 64
    elif change == "cost_missing":
        approval["signing"]["zero_spend_sha256"] = ""
    elif change == "custody_missing":
        approval["custody"]["approved"] = False
    elif change == "confirmation_missing":
        approval["confirmation"]["approved"] = False
    elif change == "qualification":
        approval["qualification"]["release_qualified"] = True
    else:
        approval["limits"]["max_attempts"] = 2
    with pytest.raises(gate.PreparationError):
        internal.verify_approval(*prepared[:7])


def test_pending_policy_cannot_be_changed_even_with_valid_recipe_hash_shape():
    approval = internal.pending_approval()
    policy = json.loads((ROOT / "scripts/cloud_signing_policy.json").read_bytes())
    policy["recipe_sha256"]["CostFlow.spec"] = "a" * 64
    with pytest.raises(gate.PreparationError, match="exact policy"):
        internal.check_approval(policy, approval, {}, executable=False)


@pytest.fixture
def signed(prepared, tmp_path):
    policy, manifest, approval, intake = prepared[:4]
    root = tmp_path / "signed"
    root.mkdir()
    shutil.copytree(intake / "payload", root / "payload")
    with (root / "payload/CostFlow.exe").open("ab") as stream:
        stream.write(b"synthetic signature fixture; never executed")
    native = {
        "mode": "internal-disposable-test-v1",
        **internal.trust.INTERNAL_VERIFICATION,
        **{
            k: True
            for k in (
                "publisher_chain_valid",
                "leaf_identity_valid",
                "code_signing_eku_valid",
                "certificate_constraints_valid",
                "current_validity_valid",
                "cms_signature_valid",
                "pe_content_digest_valid",
                "rfc3161_sha256_imprint_valid",
                "timestamp_signature_valid",
                "timestamp_eku_valid",
                "timestamp_chain_valid",
                "timestamp_time_binding_valid",
                "timestamp_authority_revocation_qualified",
            )
        },
        "authenticode": "Valid",
        "signtool_exit_code": 0,
        "public_smartscreen_reputation_qualified": False,
    }
    receipt = {
        "schema": internal.READBACK,
        "source": policy["source"],
        "unsigned_manifest_sha256": approval["internal_manifest_sha256"],
        "verification_policy": "internal-disposable-test-v1",
        "files": gate.inventory_rows(root / "payload"),
        "signatures": [
            {
                "path": "CostFlow.exe",
                "sha256": gate._sha256(root / "payload/CostFlow.exe"),
                "signer": gate.SIGNER,
                "code_signing_eku": True,
                "authenticode": "Valid",
                "native_trust": True,
                "signtool_exit_code": 0,
                "internal_verification": native,
                "timestamp": {
                    "protocol": "RFC3161",
                    "digest": "sha256",
                    "verified": True,
                    "authority_certificate_sha256": "c" * 64,
                    "utc": "2026-10-04T06:00:00Z",
                },
            }
        ],
    }
    result = native_result(policy)
    result.update(
        schema=internal.RESULT, unsigned_manifest_sha256=approval["internal_manifest_sha256"]
    )
    result["readback_sha256"] = write(root / "readback.json", receipt)
    approval_path = tmp_path / "signed-approval.json"
    approval_hash = write(approval_path, approval)
    result["approval_sha256"] = approval_hash
    write(root / "result.json", result)
    root_receipt = json.loads(
        (ROOT / "docs/signing-owner-approval/run-37167446084.receipt.json").read_bytes()
    )
    root_receipt.update(mode="Sign", approval_sha256=approval_hash)
    trust_path = tmp_path / "root-cleanup.json"
    write(trust_path, root_receipt)
    return prepared, root, receipt, result, approval_path, approval_hash, trust_path


def publication_args(signed):
    prepared, root, receipt, result, _, approval_hash, _ = signed
    return (
        prepared[0],
        receipt,
        root / "payload",
        prepared[1],
        prepared[2]["internal_manifest_sha256"],
        result,
        approval_hash,
        result["readback_sha256"],
    )


@pytest.mark.parametrize(
    "change",
    [
        None,
        "legacy_readback",
        "legacy_result",
        "non_target",
        "target_coverage",
        "signer",
        "tsa",
        "cms",
        "public_reputation",
        "key_cleanup",
        "native_code",
        "attempts",
    ],
)
def test_internal_postsign_retains_native_full_inventory_timestamp_cleanup_and_schema_gates(
    signed, change
):
    prepared, root, receipt, result, *_ = signed
    if change == "legacy_readback":
        receipt["schema"] = "costflow.cloud_signing_readback.v2"
    elif change == "legacy_result":
        result["schema"] = "costflow.prepared_signing_result.v3"
    elif change == "non_target":
        (root / "payload/empty.txt").write_bytes(b"changed")
        receipt["files"] = gate.inventory_rows(root / "payload")
    elif change == "target_coverage":
        receipt["signatures"] = []
    elif change == "signer":
        receipt["signatures"][0]["signer"] = {}
    elif change == "tsa":
        receipt["signatures"][0]["timestamp"]["verified"] = False
    elif change == "cms":
        receipt["signatures"][0]["internal_verification"]["cms_signature_valid"] = False
    elif change == "public_reputation":
        receipt["signatures"][0]["internal_verification"][
            "public_smartscreen_reputation_qualified"
        ] = True
    elif change == "key_cleanup":
        result["cleanup"]["key_handle_delete_succeeded"] = False
    elif change == "native_code":
        result["native_codes"]["KeyDelete"] = "0x00000001"
    elif change == "attempts":
        result["attempts"] *= 2
    if change:
        with pytest.raises(gate.PreparationError):
            internal.verify_publication(*publication_args(signed))
    else:
        assert (
            internal.verify_publication(*publication_args(signed))["publication_receipt_consistent"]
            is True
        )
        with pytest.raises(gate.PreparationError):
            gate.verify_publication(*publication_args(signed))
        with pytest.raises(gate.PreparationError):
            gate.verify_readback(*publication_args(signed)[:5])


@pytest.mark.parametrize("change", [None, "root_cleanup", "evidence_drift"])
def test_internal_transport_summary_reuses_exact_bytes_full_zip_readback_and_root_cleanup(
    signed, tmp_path, monkeypatch, change
):
    prepared, root, _, _, approval_path, approval_hash, trust_path = signed
    if change == "root_cleanup":
        value = json.loads(trust_path.read_bytes())
        value["cleanup_confirmed"] = False
        write(trust_path, value)
    elif change == "evidence_drift":
        (root / "readback.json").write_bytes(b"changed")
    for name, value in {
        "GITHUB_REPOSITORY": gate.SIGNING_REPOSITORY,
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_SHA": "9" * 40,
        "APPROVED_WORKFLOW_SHA": "9" * 40,
        "GITHUB_RUN_ID": "123",
    }.items():
        monkeypatch.setenv(name, value)
    output, summary = tmp_path / "signed.zip", tmp_path / "summary.json"
    args = (
        ROOT / "scripts/cloud_signing_policy.json",
        approval_path,
        approval_hash,
        prepared[3],
        root,
        trust_path,
        output,
    )
    if change:
        with pytest.raises(gate.PreparationError):
            transport.write_handoff(*args, summary_output=summary)
        assert not output.exists() and not summary.exists()
    else:
        proof = transport.write_handoff(*args, summary_output=summary)
        assert proof["schema"] == "costflow.internal_test_signed_transport.v1"
        assert proof["transport"]["all_members_reopened"] is True
        with zipfile.ZipFile(output) as archive:
            assert archive.testzip() is None and archive.read("payload/empty.txt") == b""
            assert (
                "internal-input.json" in archive.namelist()
                and "unsigned.json" not in archive.namelist()
            )
        small = json.loads(summary.read_bytes())
        assert (
            len(summary.read_bytes()) <= 65536
            and small["handoff"] == proof
            and small["run_id"] == 123
        )
        assert small["native_result"]["cleanup"]["key_handle_delete_succeeded"] and not any(
            small["prior_inspection_qualification"].values()
        )


@pytest.fixture(scope="module")
def frozen_source(tmp_path_factory):
    directory = tmp_path_factory.mktemp("internal-frozen-source") / "source"
    subprocess.run(
        ["git", "clone", "--shared", "--no-checkout", str(ROOT), str(directory)],
        capture_output=True,
        check=True,
    )
    subprocess.run(["git", "-C", str(directory), "config", "core.autocrlf", "true"], check=True)
    subprocess.run(
        ["git", "-C", str(directory), "checkout", "--detach", internal.INTAKE_SOURCE["commit"]],
        capture_output=True,
        check=True,
    )
    return directory


@pytest.mark.parametrize("failure", [None, "manifest", "inventory", "target"])
def test_actual_frozen_worker_reopens_and_materializes_legal_empty_resources(
    prepared, frozen_source, tmp_path, failure
):
    expected = copy.deepcopy(prepared[7]["input"])
    if failure == "manifest":
        expected["internal_manifest_sha256"] = "a" * 64
    elif failure == "inventory":
        expected["payload_inventory_sha256"] = "a" * 64
    elif failure == "target":
        expected["sign_targets"][0]["sha256"] = "a" * 64
    selected = tmp_path / "worker-selection.json"
    write(
        selected,
        {
            "implementation": internal.INTAKE_SOURCE,
            "files": internal.INTAKE_FILES,
            "input": expected,
        },
    )
    # Only this test injects synthetic transport identities. The production
    # worker has no fixture flag; it always uses the real frozen 196-MB identity.
    insertion = "c.ARTIFACT.update(" + repr(prepared[7]["input"]["artifact"]) + ")\n"
    insertion += (
        'c.ARTIFACT.pop("transport", None)\nc.TRANSPORT.update('
        + repr(prepared[7]["input"]["artifact"]["transport"])
        + ")\n"
    )
    code = internal.RECONSTRUCT.replace(
        "manifest, target = c.inspect_archive",
        insertion + "manifest, target = c.inspect_archive",
        1,
    )
    scratch = tmp_path / "worker-intake"
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            code,
            str(frozen_source),
            str(prepared[8]),
            str(scratch),
            str(selected),
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )
    if failure:
        assert result.returncode != 0 and not (scratch / "payload").exists()
        assert not (scratch / internal.MANIFEST).exists()
    else:
        assert result.returncode == 0, result.stderr.decode()
        assert (scratch / "payload/empty.txt").read_bytes() == b""
        assert gate._sha256(scratch / internal.MANIFEST) == expected["internal_manifest_sha256"]
        gate._inventory(prepared[1]["files"], scratch / "payload")
        assert {p.name for p in (scratch / "evidence").iterdir()} == {
            "identity.json",
            "unsigned-build.json",
            "self-test.txt",
        }


@pytest.mark.parametrize(
    "pollution",
    [
        "ignored_cache",
        "changed_pin",
        "initializer",
        "git_override",
        "git_parameters",
        "local_fsmonitor",
    ],
)
def test_frozen_worker_rejects_import_pollution_before_any_selected_code(
    prepared, frozen_source, tmp_path, pollution
):
    frozen = tmp_path / "frozen"
    subprocess.run(
        ["git", "clone", "--shared", "--no-checkout", str(frozen_source), str(frozen)],
        capture_output=True,
        check=True,
    )
    subprocess.run(["git", "-C", str(frozen), "config", "core.autocrlf", "true"], check=True)
    subprocess.run(
        ["git", "-C", str(frozen), "checkout", "--detach", internal.INTAKE_SOURCE["commit"]],
        capture_output=True,
        check=True,
    )
    marker = tmp_path / "selected-code-ran.txt"
    env = dict(os.environ)
    if pollution == "ignored_cache":
        cache = frozen / "scripts/__pycache__"
        cache.mkdir()
        (cache / "unreviewed.pyc").write_bytes(b"ignored executable cache")
    elif pollution == "changed_pin":
        path = frozen / "scripts/cloud_signing_input_inspection.py"
        path.write_text(
            path.read_text().replace(
                "from pathlib import Path",
                "from pathlib import Path\nPath(" + repr(str(marker)) + ').write_text("ran")',
            )
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(frozen),
                "update-index",
                "--assume-unchanged",
                "scripts/cloud_signing_input_inspection.py",
            ],
            check=True,
        )
    elif pollution == "initializer":
        path = frozen / "costflow/services/__init__.py"
        path.write_text(
            "from pathlib import Path\nPath(" + repr(str(marker)) + ').write_text("ran")\n'
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(frozen),
                "update-index",
                "--assume-unchanged",
                "costflow/services/__init__.py",
            ],
            check=True,
        )
    elif pollution == "git_parameters":
        env["GIT_CONFIG_PARAMETERS"] = "'core.fsmonitor=touch " + str(marker) + "; false'"
    elif pollution == "local_fsmonitor":
        hook = tmp_path / "public-fsmonitor"
        hook.write_text("#!/bin/sh\ntouch " + str(marker) + "\nexit 1\n")
        hook.chmod(0o700)
        subprocess.run(
            ["git", "-C", str(frozen), "config", "core.fsmonitor", str(hook)], check=True
        )
    else:
        env["GIT_DIR"] = str(frozen / ".git")
    selected = tmp_path / "selection.json"
    write(
        selected,
        {
            "implementation": internal.INTAKE_SOURCE,
            "files": internal.INTAKE_FILES,
            "input": prepared[7]["input"],
        },
    )
    output = tmp_path / "must-not-be-created"
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            internal.RECONSTRUCT,
            str(frozen),
            str(prepared[8]),
            str(output),
            str(selected),
        ],
        capture_output=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert result.returncode != 0 and not marker.exists() and not output.exists()


@pytest.fixture
def pending_bundle(tmp_path, monkeypatch):
    approval = internal.pending_approval()
    approval["implementation"] = {"commit": "b" * 40, "tree": "c" * 40}
    path = tmp_path / "internal-approval.json"
    write(path, approval)
    monkeypatch.setattr(launch, "verify_implementation", lambda *args: None)
    value = launch.make_internal_bundle(
        ROOT, ROOT / "scripts/cloud_signing_policy.json", path, "2026-10-04T06:00:00Z"
    )
    target = tmp_path / "pending-launch.json"
    target.write_bytes(launch.encode_bundle(value))
    return value, target


def test_pending_owner_default_check_is_offline_and_publish_stops_before_gh(
    pending_bundle, tmp_path
):
    value, path = pending_bundle
    assert value["execution_ready"] is False and len(value["activation"]["files"]) == 6
    helper = ROOT / "scripts/owner/Publish-CostFlowSigningLaunch.ps1"
    args = f"-Bundle '{path}' -ApprovedBundleSha256 '{gate._sha256(path)}' -ApprovedWorkflowSha '{value['activation']['sha']}'"
    result = run_pwsh(f"& '{helper}' {args}; exit 0", tmp_path)
    assert result["passed"] is True and result["dispatch_requested"] is False
    result = run_pwsh(f"& '{helper}' -Mode PublishAndDispatch {args}; exit 0", tmp_path)
    assert result["passed"] is False and result["external_state_requires_readback"] is False


def test_short_frozen_owner_entry_defaults_to_offline_check_and_pins_helper(
    pending_bundle, tmp_path
):
    value, path = pending_bundle
    directory = tmp_path / "owner-entry"
    directory.mkdir()
    bundle = directory / "owner-launch.json"
    bundle.write_bytes(path.read_bytes())
    helper = directory / "Publish-CostFlowSigningLaunch.ps1"
    helper.write_bytes((ROOT / "scripts/owner/Publish-CostFlowSigningLaunch.ps1").read_bytes())
    entry = directory / "Start-CostFlowInternalSigning.ps1"
    launch.write_owner_entry(value, bundle, entry)
    assert run_pwsh(f"& '{entry}'; exit 0", tmp_path)["passed"] is True
    assert run_pwsh(f"& '{entry}' -Execute; exit 0", tmp_path)["passed"] is False
    helper.write_bytes(helper.read_bytes() + b"changed")
    code = f"try{{& '{entry}'}}catch{{@{{changed=$true}}|ConvertTo-Json -Compress}}"
    assert run_pwsh(code, tmp_path)["changed"] is True


@pytest.mark.parametrize("change", [None, "schema", "machine", "confirmation_type"])
def test_actual_powershell_shared_root_reader_explicit_internal_schema(tmp_path, change):
    value = internal.pending_approval()
    value["enabled"] = value["signing"]["approved"] = value["confirmation"]["approved"] = True
    value["signing"]["zero_spend_sha256"] = "2" * 64
    if change == "schema":
        value["schema"] = "unknown"
    elif change == "machine":
        value["signing"]["trust"]["location"] = "LocalMachine"
    elif change == "confirmation_type":
        value["confirmation"]["approved"] = 1
    path = tmp_path / "reader.json"
    write(path, value)
    helper = ROOT / "scripts/PublicRootConfirmation.ps1"
    code = f". '{helper}'; $x=Read-PublicRootConfirmationApproval '{path}' '{gate._sha256(path)}'; @{{schema=$x.schema}}|ConvertTo-Json -Compress"
    if change:
        # Catch only the fixed public reader refusal; no native function runs.
        result = run_pwsh(
            "try {" + code + "} catch {@{rejected=$true}|ConvertTo-Json -Compress}", tmp_path
        )
        assert result["rejected"] is True
    else:
        assert run_pwsh(code, tmp_path)["schema"] == internal.SCHEMA


def test_actual_internal_static_checkout_preserves_six_raw_files_with_autocrlf(
    pending_bundle, tmp_path
):
    value, _ = pending_bundle
    original, checkout = tmp_path / "static-objects", tmp_path / "windows-rules-checkout"
    subprocess.run(["git", "init", "--quiet", str(original)], check=True)
    for row in value["activation"]["files"]:
        raw = base64.b64decode(row["content_base64"])
        sha = (
            subprocess.check_output(
                ["git", "-C", str(original), "hash-object", "-w", "--stdin"], input=raw
            )
            .decode()
            .strip()
        )
        assert sha == row["sha"]
        subprocess.run(
            [
                "git",
                "-C",
                str(original),
                "update-index",
                "--add",
                "--cacheinfo",
                "100644," + sha + "," + row["path"],
            ],
            check=True,
        )
    tree = subprocess.check_output(["git", "-C", str(original), "write-tree"]).decode().strip()
    assert tree == value["activation"]["tree"]
    commit = (
        subprocess.check_output(
            [
                "git",
                "-C",
                str(original),
                "-c",
                "user.name=Offline checkout",
                "-c",
                "user.email=offline@example.invalid",
                "commit-tree",
                tree,
            ],
            input=b"Public static checkout only\n",
        )
        .decode()
        .strip()
    )
    subprocess.run(
        ["git", "-C", str(original), "update-ref", "refs/heads/offline", commit], check=True
    )
    subprocess.run(
        ["git", "clone", "--shared", "--no-checkout", str(original), str(checkout)],
        capture_output=True,
        check=True,
    )
    subprocess.run(["git", "-C", str(checkout), "config", "core.autocrlf", "true"], check=True)
    subprocess.run(
        ["git", "-C", str(checkout), "checkout", "--detach", commit],
        capture_output=True,
        check=True,
    )
    for row in value["activation"]["files"]:
        assert (checkout / row["path"]).read_bytes() == base64.b64decode(row["content_base64"])
    assert (
        subprocess.check_output(["git", "-C", str(checkout), "status", "--porcelain"]).strip()
        == b""
    )


def owner_functions(names):
    helper = ROOT / "scripts/owner/Publish-CostFlowSigningLaunch.ps1"
    return (
        f"$ErrorActionPreference='Stop';Set-StrictMode -Version Latest;$destination='{gate.SIGNING_REPOSITORY}';$ast=[Management.Automation.Language.Parser]::ParseFile('{helper}',[ref]$null,[ref]$null);"
        + "foreach($name in @("
        + ",".join("'" + n + "'" for n in names)
        + ")){$f=$ast.Find({param($n)$n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq $name},$true);. ([scriptblock]::Create($f.Extent.Text))};"
    )


@pytest.fixture
def public_summary(signed, tmp_path, monkeypatch):
    prepared, root, _, _, approval_path, approval_hash, trust_path = signed
    for name, value in {
        "GITHUB_REPOSITORY": gate.SIGNING_REPOSITORY,
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_SHA": "9" * 40,
        "APPROVED_WORKFLOW_SHA": "9" * 40,
        "GITHUB_RUN_ID": "123",
    }.items():
        monkeypatch.setenv(name, value)
    summary = tmp_path / "summary-fixture.json"
    transport.write_handoff(
        ROOT / "scripts/cloud_signing_policy.json",
        approval_path,
        approval_hash,
        prepared[3],
        root,
        trust_path,
        tmp_path / "fixture-transport.zip",
        summary_output=summary,
    )
    value = json.loads(summary.read_bytes())
    # These test-only public cardinalities exercise the owner contract, not a
    # real package qualification. All payload/native signatures remain synthetic.
    value["signed_payload_files"] = 3106
    value["handoff"]["transport"]["files"] = 3113
    actual = json.loads((ROOT / internal.RECEIPT).read_bytes())["input"]
    value["internal_manifest_sha256"] = actual["internal_manifest_sha256"]
    value["payload_inventory_sha256"] = actual["payload_inventory_sha256"]
    value["native_result"]["unsigned_manifest_sha256"] = actual["internal_manifest_sha256"]
    owner = {
        "activation": {"sha": "9" * 40},
        "approval_sha256": approval_hash,
        "implementation": prepared[2]["implementation"],
        "source": prepared[0]["source"],
    }
    return value, owner


@pytest.mark.parametrize(
    "change",
    [
        None,
        "cleanup",
        "native_code",
        "key_file",
        "root_owned",
        "root_schema",
        "qualification",
        "timestamp",
        "tsa_sequence",
        "signer_der",
        "readback_binding",
        "public_reputation",
        "typed_flags",
        "root_bool",
        "root_code_type",
        "signtool_type",
        "invalid_time",
        "source_version",
        "extra_field",
        "passed_type",
    ],
)
def test_actual_owner_summary_rejects_contradictory_native_proofs(public_summary, tmp_path, change):
    value, owner = public_summary
    if change == "cleanup":
        value["native_result"]["cleanup"]["key_handle_delete_succeeded"] = False
    elif change == "native_code":
        value["native_result"]["native_codes"]["KeyDelete"] = "0x00000001"
    elif change == "key_file":
        value["native_result"]["cleanup"]["script_private_blob_file_created"] = True
    elif change == "root_owned":
        value["root_cleanup"]["native_codes"]["delete"] = False
    elif change == "root_schema":
        value["root_cleanup"]["schema"] = "old"
    elif change == "qualification":
        value["prior_inspection_qualification"] = {str(n): False for n in range(9)}
    elif change == "timestamp":
        value["signatures"][0]["timestamp"]["verified"] = False
    elif change == "tsa_sequence":
        value["native_result"]["attempts"] *= 2
    elif change == "signer_der":
        value["signatures"][0]["signer"]["certificate_sha256"] = "a" * 64
    elif change == "readback_binding":
        value["handoff"]["readback_sha256"] = "a" * 64
    elif change == "public_reputation":
        value["signatures"][0]["internal_verification"][
            "public_smartscreen_reputation_qualified"
        ] = True
    elif change == "typed_flags":
        value["signatures"][0]["internal_verification"]["cms_signature_valid"] = "True"
    elif change == "root_bool":
        value["root_cleanup"]["passed"] = 1
    elif change == "root_code_type":
        value["root_cleanup"]["native_codes"]["add_error"] = "0"
    elif change == "signtool_type":
        value["signatures"][0]["signtool_exit_code"] = False
    elif change == "invalid_time":
        value["signatures"][0]["timestamp"]["utc"] = "2026-99-99T99:99:99Z"
    elif change == "source_version":
        value["source"]["release_version"] = "old"
    elif change == "extra_field":
        value["native_result"]["unreviewed"] = True
    elif change == "passed_type":
        value["passed"] = 1
    summary, frozen = tmp_path / "summary.json", tmp_path / "owner.json"
    write(summary, value)
    write(frozen, owner)
    code = owner_functions(["Assert-OwnerPublicFields", "Assert-InternalBatchSummary"])
    code += f"$s=Get-Content -LiteralPath '{summary}' -Raw|ConvertFrom-Json;$v=Get-Content -LiteralPath '{frozen}' -Raw|ConvertFrom-Json;"
    code += "try{Assert-InternalBatchSummary $s $v @{id=123};@{passed=$true}|ConvertTo-Json -Compress}catch{@{passed=$false}|ConvertTo-Json -Compress}"
    assert run_pwsh(code, tmp_path)["passed"] is (change is None)


@pytest.mark.parametrize("change", [None, "digest", "member", "crc", "oversized"])
def test_actual_owner_download_checks_bounded_binary_zip_hash_crc_and_member(
    public_summary, tmp_path, change
):
    value, _ = public_summary
    raw = consumer.encoded(value)
    archive = tmp_path / "small.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as z:
        z.writestr(
            "wrong.json" if change == "member" else "internal-signing-summary.json",
            b"x" * 65537 if change == "oversized" else raw,
        )
    if change == "crc":
        data = bytearray(archive.read_bytes())
        index = data.index(b"PK\x01\x02")
        data[index + 16 : index + 20] = b"\x00" * 4
        archive.write_bytes(data)
    artifact = {
        "id": 123,
        "expired": False,
        "size_in_bytes": archive.stat().st_size,
        "digest": "sha256:" + ("a" * 64 if change == "digest" else gate._sha256(archive)),
    }
    meta = tmp_path / "artifact.json"
    write(meta, artifact)
    fake = tmp_path / "public-gh"
    fake.write_text(
        "#!"
        + sys.executable
        + "\nimport sys\nfrom pathlib import Path\nsys.stdout.buffer.write(Path("
        + repr(str(archive))
        + ").read_bytes())\n"
    )
    fake.chmod(0o700)
    code = owner_functions(["Hash-OwnerBytes", "Read-BoundedPublicSummary"])
    code += f"$script:ghPath='{fake}';$a=Get-Content -LiteralPath '{meta}' -Raw|ConvertFrom-Json;"
    code += "try{$s=Read-BoundedPublicSummary $a;@{passed=$true;run_id=$s.run_id}|ConvertTo-Json -Compress}catch{@{passed=$false}|ConvertTo-Json -Compress}"
    assert run_pwsh(code, tmp_path)["passed"] is (change is None)


@pytest.mark.parametrize(
    "change",
    [
        None,
        "retry",
        "history",
        "actor",
        "failed",
        "job_skipped",
        "job_platform",
        "artifact_count",
        "artifact_scope",
        "upload_cap",
    ],
)
def test_actual_owner_single_dispatch_readback_refuses_wrong_or_uncertain_batch(
    public_summary, tmp_path, change
):
    summary, value = public_summary
    value.update(
        activation_ref=internal.REF,
        workflow_path=".github/workflows/cloud-signing-prepared.yml",
        owner="justintanghx",
    )
    run = {
        "id": 123,
        "head_sha": value["activation"]["sha"],
        "head_branch": internal.REF[11:],
        "run_attempt": 1,
        "event": "workflow_dispatch",
        "path": value["workflow_path"],
        "actor": {"login": "justintanghx"},
        "triggering_actor": {"login": "justintanghx"},
        "status": "completed",
        "conclusion": "success",
    }
    history = {"total_count": 1, "workflow_runs": [run]}
    jobs = {
        "total_count": 1,
        "jobs": [
            {
                "conclusion": "success",
                "labels": ["windows-2025"],
                "steps": [
                    {
                        "name": "Sign prepared bytes within owned CurrentUser Root scope and verify cleanup",
                        "conclusion": "success",
                    },
                    {"name": "Require readback and cleanup before upload", "conclusion": "success"},
                ],
            }
        ],
    }
    artifacts = {
        "total_count": 2,
        "artifacts": [
            {
                "id": 456,
                "name": "costflow-internal-signing-result-123-attempt1",
                "size_in_bytes": 10000,
                "digest": "sha256:" + "a" * 64,
                "expired": False,
                "workflow_run": {"id": 123, "head_sha": run["head_sha"]},
            },
            {
                "id": 789,
                "name": "costflow-prepared-signed-123-attempt1",
                "size_in_bytes": 100000,
                "digest": "sha256:" + "b" * 64,
                "expired": False,
                "workflow_run": {"id": 123, "head_sha": run["head_sha"]},
            },
        ],
    }
    if change == "retry":
        run["run_attempt"] = 2
    elif change == "history":
        history["total_count"] = 2
    elif change == "actor":
        run["actor"]["login"] = "writer"
    elif change == "failed":
        run["conclusion"] = "failure"
    elif change == "job_skipped":
        jobs["jobs"][0]["steps"][0]["conclusion"] = "skipped"
    elif change == "job_platform":
        jobs["jobs"][0]["labels"] = ["self-hosted"]
    elif change == "artifact_count":
        artifacts["total_count"] = 3
    elif change == "artifact_scope":
        artifacts["artifacts"][0]["workflow_run"]["head_sha"] = "8" * 40
    elif change == "upload_cap":
        artifacts["artifacts"][1]["size_in_bytes"] = 251658240
    meta = tmp_path / "public-api-doubles.json"
    write(
        meta,
        {
            "summary": summary,
            "value": value,
            "history": history,
            "jobs": jobs,
            "artifacts": artifacts,
        },
    )
    code = owner_functions(
        ["Assert-OwnerPublicFields", "Assert-InternalBatchSummary", "Read-InternalBatchOutcome"]
    )
    code += f"$fixture=Get-Content -LiteralPath '{meta}' -Raw|ConvertFrom-Json;$completed=$false;$script:resultDirectory='{tmp_path}';$script:summaryBytes=[Text.Encoding]::UTF8.GetBytes('original public fixture');"
    code += "function Invoke-PublicApi($Method,$Endpoint){if($Endpoint.Contains('/jobs?')){return $fixture.jobs};if($Endpoint.Contains('/artifacts?')){return $fixture.artifacts};return $fixture.history};function Read-BoundedPublicSummary($Artifact){return $fixture.summary};"
    code += "try{$r=Read-InternalBatchOutcome $fixture.value;@{passed=$true;completed=$completed}|ConvertTo-Json -Compress}catch{@{passed=$false;completed=$completed}|ConvertTo-Json -Compress}"
    result = run_pwsh(code, tmp_path)
    assert result["passed"] is (change is None) and result["completed"] is (change is None)
    output = tmp_path / "internal-signing-result-123.json"
    assert output.exists() is (change is None)
    if change is None:
        assert output.read_bytes() == b"original public fixture"
