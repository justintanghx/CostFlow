"""Standing route regression with real small archives and public observations.

No network, credentials, native store, SDK process or candidate execution. Public
synthetic signature receipts exercise consistency checks, not native trust.
"""

import base64
import copy
import hashlib
import json
import struct
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_fixed_signing as fixed
from scripts import cloud_fixed_signing_runtime as runtime
from scripts.fixed_signing_runtime import intake_contract

ROOT = Path(__file__).resolve().parents[1]
REJECTED = (runtime.gate.PreparationError, fixed.gate.PreparationError)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pe():
    value = bytearray(328)
    value[:2] = b"MZ"
    struct.pack_into("<I", value, 60, 64)
    value[64:68] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", value, 68, 0x8664, 1, 0, 0, 0, 240, 2)
    struct.pack_into("<H", value, 88, 0x20B)
    struct.pack_into("<I", value, 196, 16)
    return bytes(value)


@pytest.fixture(
    params=[("a", "b", "2.4.7-rc.1", b"{}"), ("c", "d", "2.4.8-rc.1", b'{"next":true}')]
)
def prepared(tmp_path, monkeypatch, request):
    commit_char, tree_char, version, lock = request.param
    commit, tree = commit_char * 40, tree_char * 40
    monkeypatch.setenv("APPROVED_FIXED_AUTHORIZATION_BATCH", "6" * 64)
    profile = runtime.load(runtime.RUNTIME / "cloud_signing_policy.json")
    profile["source"].update(
        commit=commit, tree=tree, lock_manifest_sha256=sha(lock), release_version=version
    )
    profile["recipe_sha256"] = {
        p: sha(b"raise RuntimeError('must never execute')")
        for p in ("CostFlow.spec", "scripts/cloud_dev.py")
    }
    source = tmp_path / "source.zip"
    with zipfile.ZipFile(source, "w") as z:
        z.comment = commit.encode("ascii")
        for p, data in {
            ".python-version": b"3.13.7",
            "costflow/__init__.py": ('__version__ = "' + version + '"').encode(),
            "requirements/cloud-locks.json": lock,
            "CostFlow.spec": b"raise RuntimeError('must never execute')",
            "scripts/cloud_dev.py": b"raise RuntimeError('must never execute')",
        }.items():
            z.writestr(p, data)
    payload = {
        "CostFlow.exe": pe(),
        "icons/logo@2x.png": b"resource",
        "_internal/example/py.typed": b"",
    }
    files = [
        {"path": p, "bytes": len(data), "sha256": sha(data)} for p, data in sorted(payload.items())
    ]
    data = {"payload/" + p: value for p, value in payload.items()}
    selftest = b"SELFTEST_OK\n"
    data.update(
        {
            "source.zip": source.read_bytes(),
            "experiment.json": b"{}",
            "policy.json": b"{}",
            "evidence/identity.json": fixed.encoded(
                {
                    "head": commit,
                    "tree": tree,
                    "dirty": False,
                    "command": "build-unsigned",
                    "python": "3.13.7",
                }
            ),
            "evidence/unsigned-build.json": fixed.encoded(
                {
                    "schema": "costflow.unsigned_build.v1",
                    "source": {"commit": commit, "tree": tree},
                    "release_qualified": False,
                    "executable": {"name": "CostFlow.exe", "bytes": 328, "sha256": sha(pe())},
                    "self_test_sha256": sha(selftest),
                }
            ),
            "evidence/self-test.txt": selftest,
            "package-metadata/[Content_Types].xml": b"<Types/>",
        }
    )
    normalized = {
        "schema": "costflow.fixed_signing_inventory.v1",
        "source": {"commit": commit, "tree": tree},
        "files": files,
        "sign_targets": ["CostFlow.exe"],
        "transport_metadata": [
            {"path": p, "bytes": len(value), "sha256": sha(value)}
            for p, value in sorted(data.items())
            if not p.startswith("payload/")
        ],
    }
    transport = tmp_path / "transport.zip"
    with zipfile.ZipFile(transport, "w") as z:
        for p, value in data.items():
            z.writestr(p, value)
    outer = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer, "w") as z:
        z.write(transport, "unsigned-product.zip")
    request = {
        "build_run_id": "100",
        "artifact_id": "200",
        "source_commit": commit,
        "artifact_sha256": sha(outer.read_bytes()),
        "manifest_sha256": sha(fixed.encoded(normalized)),
        "inventory_sha256": sha(fixed.encoded(files)),
    }
    # Original synthetic v5 proof remains covered independently of generic proofs.
    policy = json.loads(subprocess.check_output([
        "git", "-C", str(ROOT), "show",
        "0d605f42fe1e8f9a625ae66afef2bf956d352b6d:scripts/cloud_fixed_signing_policy.json",
    ], timeout=10))
    producer_bytes = b"trusted producer definition"
    ci_bytes = b"trusted CI definition"
    policy["producer_policy"]["workflow_sha256"] = sha(producer_bytes)
    policy["required_ci"][0]["workflow_sha256"] = sha(ci_bytes)
    run = {
        "id": 100,
        "run_attempt": 1,
        "event": "push",
        "status": "completed",
        "conclusion": "success",
        "head_sha": commit,
        "head_branch": policy["producer_policy"]["branches"][0],
        "path": ".github/workflows/cloud-unsigned-product.yml",
        "repository": {"full_name": fixed.SOURCE, "fork": False},
        "head_repository": {"full_name": fixed.SOURCE, "fork": False},
        "actor": {"login": "justintanghx"},
        "triggering_actor": {"login": "justintanghx"},
    }
    artifact = {
        "id": 200,
        "expired": False,
        "name": "costflow-unsigned-product",
        "size_in_bytes": outer.stat().st_size,
        "digest": "sha256:" + request["artifact_sha256"],
        "workflow_run": {"id": 100, "head_sha": commit, "head_branch": run["head_branch"]},
    }

    def blob(path, value):
        return {
            "path": path,
            "type": "file",
            "encoding": "base64",
            "size": len(value),
            "sha": hashlib.sha1(b"blob " + str(len(value)).encode() + b"\0" + value).hexdigest(),
            "content": base64.b64encode(value).decode(),
        }

    with zipfile.ZipFile(source) as archive:
        source_files = [
            blob(path, archive.read(path)) for path in sorted(runtime.source_contract.SOURCE_PATHS)
        ]
    ci_rule = policy["required_ci"][0]
    ci_run = {
        **copy.deepcopy(run),
        "id": 400,
        "path": ci_rule["workflow_path"],
        "head_branch": ci_rule["branches"][0],
    }
    proof = {
        "schema": runtime.source_contract.PROOF_SCHEMA,
        "source_commit": {"sha": commit, "tree": {"sha": tree}},
        "source_files": source_files,
        "producer_workflow": blob(run["path"], producer_bytes),
        "required_ci": [
            {
                "workflow_path": ci_run["path"],
                "runs": [
                    {
                        "run": ci_run,
                        "workflow": blob(ci_run["path"], ci_bytes),
                        "jobs": {
                            "attempt": 1,
                            "total_count": len(ci_rule["required_job_names"]),
                            "jobs": [
                                {
                                    "id": 401 + index,
                                    "run_id": 400,
                                    "run_attempt": 1,
                                    "head_sha": commit,
                                    "name": name,
                                    "status": "completed",
                                    "conclusion": "success",
                                }
                                for index, name in enumerate(ci_rule["required_job_names"])
                            ],
                        },
                    }
                ],
            }
        ],
    }
    source_authority = {
        "authorization_batch": "6" * 64,
        "execution_scope": {"mode": "acceptance-only", "artifacts": ["200"]},
    }
    original = runtime.load

    def selected(path, expected=None):
        if Path(path) == runtime.RUNTIME / "cloud_signing_policy.json":
            return copy.deepcopy(profile)
        if Path(path) == ROOT / "scripts/cloud_fixed_signing_core_readiness.json":
            readiness = json.loads(Path(path).read_bytes())
            readiness.update(
                status="passed",
                diagnostic_fix_source=copy.deepcopy(fixed.CODE),
                safe_private_diagnostics_integrated=True,
                private_validation_native_passed=True,
                signing_readback_native_passed=True,
                owned_cleanup_native_passed=True,
                native_receipt_sha256="9" * 64,
            )
            return readiness
        return original(path, expected)

    monkeypatch.setattr(runtime, "load", selected)
    manifest = runtime.reconstruct(
        request,
        policy,
        run,
        artifact,
        outer,
        tmp_path / "costflow-prepared-input",
        intake_contract,
        proof,
        source_authority,
    )
    root = tmp_path / "costflow-prepared-input"
    return SimpleNamespace(
        request=request,
        policy=policy,
        run=run,
        artifact=artifact,
        manifest=manifest,
        root=root,
        profile=profile,
        outer=outer,
        normalized=normalized,
        proof=proof,
    )


def standing(prepared):
    authority = json.loads((ROOT / "scripts/cloud_fixed_signing_authority.json").read_bytes())
    policy = copy.deepcopy(prepared.policy)
    policy["execution_enabled"] = True
    policy["authorizations"] = {key: True for key in fixed.AUTHORIZATIONS}
    authority.update(
        enabled=True,
        authorization_batch="6" * 64,
        policy_sha256="1" * 64,
        workflow_sha="d" * 40,
        implementation={"commit": "e" * 40, "tree": "f" * 40},
        native_rehearsal_authorization_sha256="2" * 64,
    )
    authority["execution_scope"] = {
        "mode": "acceptance-only",
        "artifacts": ["200"],
        "accepted_receipt_sha256": "",
        "accepted_implementation": {"commit": "", "tree": ""},
    }
    authority["approval_template"]["source"] = copy.deepcopy(prepared.profile["source"])
    for key in ("custody", "signing", "confirmation"):
        authority["approval_template"][key]["approved"] = True
    authority["approval_template"]["custody"]["access_review"]["credential_custody"][
        "owner_attestation_sha256"
    ] = "3" * 64
    authority["approval_template"]["signing"]["zero_spend_sha256"] = "4" * 64
    context = {
        "repository": fixed.DESTINATION,
        "event": "workflow_dispatch",
        "actor": "justintanghx",
        "triggering_actor": "justintanghx",
        "attempt": 1,
        "workflow_sha": "d" * 40,
        "approved_workflow_sha": "d" * 40,
        "ref": "refs/tags/" + fixed.REF,
        "implementation": authority["implementation"],
    }
    current = {
        "id": 300,
        "run_attempt": 1,
        "display_title": fixed.run_title(prepared.request, "6" * 64),
        "head_branch": fixed.REF,
        "path": ".github/workflows/" + fixed.WORKFLOW,
        "head_sha": "d" * 40,
        "event": "workflow_dispatch",
        "actor": {"login": "justintanghx"},
        "triggering_actor": {"login": "justintanghx"},
        "repository": {"full_name": fixed.DESTINATION},
        "head_repository": {"full_name": fixed.DESTINATION},
    }
    history = {
        "pages_complete": True,
        "total_count": 2,
        "workflow_runs": [
            current,
            {
                **current,
                "id": 299,
                "display_title": "CostFlow fixed signing batch " + "6" * 64 + " artifact 199",
                "conclusion": "success",
            },
        ],
    }
    return policy, authority, context, history


def test_reconstructs_actual_archive_without_running_source_and_preserves_resources(prepared):
    result = runtime.verify_input(
        prepared.profile,
        prepared.manifest,
        prepared.root / "payload",
        prepared.root / "source.zip",
        prepared.request,
    )
    assert result["internal_input_consistent"] is True and result["signing_allowed"] is False
    assert (prepared.root / "payload/_internal/example/py.typed").stat().st_size == 0
    assert b"must never execute" in (prepared.root / "source.zip").read_bytes()
    assert prepared.manifest["scope"] == "fixed-artifact-request-v1"


def test_owner_approved_future_route_is_executable_without_spoofing_old_ref(prepared):
    policy, authority, context, history = standing(prepared)
    runtime.check_authority(policy, authority, context, "1" * 64)
    runtime.verify_current_history(prepared.request, history, "300", context, authority)
    approval = runtime.approval_for(
        authority,
        prepared.request,
        prepared.manifest,
        runtime.gate._sha256(prepared.root / "internal-input.json"),
        "300",
        "5" * 64,
    )
    assert approval["enabled"] is True and approval["fixed_request"]["signing_run_id"] == "300"
    assert approval["fixed_request"]["inputs"] == prepared.request
    assert approval["promotion_allowed"] is False


@pytest.mark.parametrize(
    "mutation",
    [
        "disabled",
        "approval-disabled",
        "wrong-workflow",
        "wrong-code",
        "missing-native",
        "custody",
        "pfx",
        "zero-spend",
        "confirmation",
        "source",
        "extra",
        "old-ref",
        "attempt",
        "other-actor",
        "persistent-auth",
    ],
)
def test_future_authority_rejects_missing_or_changed_boundaries(prepared, mutation):
    policy, authority, context, _ = standing(prepared)
    if mutation == "disabled":
        policy["execution_enabled"] = False
    if mutation == "approval-disabled":
        authority["enabled"] = False
    if mutation == "wrong-workflow":
        authority["workflow_sha"] = "0" * 40
    if mutation == "wrong-code":
        authority["implementation"]["tree"] = "0" * 40
        context["implementation"] = {"commit": "e" * 40, "tree": "f" * 40}
    if mutation == "missing-native":
        authority["native_rehearsal_authorization_sha256"] = ""
    if mutation == "custody":
        authority["approval_template"]["custody"]["approved"] = False
    if mutation == "pfx":
        authority["approval_template"]["custody"]["pfx_sha256"] = "0" * 64
    if mutation == "zero-spend":
        authority["approval_template"]["signing"]["zero_spend_sha256"] = ""
    if mutation == "confirmation":
        authority["approval_template"]["confirmation"]["approved"] = False
    if mutation == "source":
        authority["approval_template"]["source"]["tree"] = "0" * 40
    if mutation == "extra":
        authority["command"] = "untrusted"
    if mutation == "old-ref":
        context["ref"] = "refs/heads/cloud/signing-owner-internal-v5"
    if mutation == "attempt":
        context["attempt"] = 2
    if mutation == "other-actor":
        context["actor"] = "other"
    if mutation == "persistent-auth":
        policy["authorizations"]["persistent_pfx_custody"] = False
    with pytest.raises(REJECTED):
        runtime.check_authority(policy, authority, context, "1" * 64)


@pytest.mark.parametrize(
    "field,value",
    [
        ("head_sha", "0" * 40),
        ("head_branch", "cloud/signing-owner-internal-v5"),
        ("event", "push"),
        ("path", ".github/workflows/other.yml"),
        ("actor", {"login": "other"}),
        ("head_repository", {"full_name": fixed.SOURCE}),
    ],
)
def test_live_current_run_identity_is_required(prepared, field, value):
    _, authority, context, history = standing(prepared)
    history["workflow_runs"][0][field] = value
    with pytest.raises(REJECTED):
        runtime.verify_current_history(prepared.request, history, "300", context, authority)


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "success", None])
def test_second_request_for_same_artifact_fails_even_after_hash_change(prepared, conclusion):
    _, authority, context, history = standing(prepared)
    history["workflow_runs"][1].update(
        display_title=fixed.run_title(prepared.request, "6" * 64), conclusion=conclusion
    )
    request = {**prepared.request, "manifest_sha256": "0" * 64}
    with pytest.raises(REJECTED):
        runtime.verify_current_history(request, history, "300", context, authority)


@pytest.mark.parametrize(
    "offset,value",
    [(0, b"NO"), (64, b"XX\0\0"), (68, b"\x4c\x01"), (88, b"\x0b\x01"), (232, b"\x01\x00\x00\x00")],
)
def test_projected_qualified_pe_reader_rejects_wrong_or_signed_header(tmp_path, offset, value):
    image = bytearray(pe())
    image[offset : offset + len(value)] = value
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("payload/CostFlow.exe", image)
    with zipfile.ZipFile(path) as z, pytest.raises(REJECTED):
        intake_contract.unsigned_pe(z)


def test_copy_revalidation_blocks_modified_payload(prepared):
    (prepared.root / "payload/icons/logo@2x.png").write_bytes(b"changed")
    with pytest.raises(REJECTED):
        runtime.verify_input(
            prepared.profile,
            prepared.manifest,
            prepared.root / "payload",
            prepared.root / "source.zip",
            prepared.request,
        )


def test_fixed_native_input_cannot_rebind_another_request(prepared):
    request = {**prepared.request, "artifact_id": "201"}
    with pytest.raises(REJECTED):
        runtime.verify_input(
            prepared.profile,
            prepared.manifest,
            prepared.root / "payload",
            prepared.root / "source.zip",
            request,
        )


def test_existing_signer_namespace_is_untouched_and_fixed_wrapper_routes_directly():
    root = (ROOT / "scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1").read_text()
    assert "refs/tags/costflow-signing-fixed-v1" in root
    assert "actions/workflows/cloud-signing-fixed.yml/runs?per_page=100&page=$page" in root
    assert "history.total_count -ne 1" not in root
    assert "Join-Path $PSScriptRoot 'release.ps1'" not in root
    assert "Join-Path $PSScriptRoot 'Invoke-PreparedSigning.ps1'" in root
    assert root.index("'cloud_internal_signing.py') history") < root.index("$owner.Acquire()")


@pytest.fixture
def approved(prepared, monkeypatch):
    policy, authority, context, history = standing(prepared)
    approval = runtime.approval_for(
        authority,
        prepared.request,
        prepared.manifest,
        runtime.gate._sha256(prepared.root / "internal-input.json"),
        "300",
        "5" * 64,
    )
    sdk = {
        "schema": "costflow.signing_sdk_observation.v1",
        "path": approval["signing"]["signtool_path"],
        "bytes": 1234,
        "sha256_before": approval["signing"]["signtool_sha256"],
        "sha256_after": approval["signing"]["signtool_sha256"],
        "status": "Valid",
        "signature_type": "Authenticode",
        "subject": "O=Microsoft Corporation",
        "issuer": "Microsoft",
        "thumbprint": "A" * 40,
        "certificate_sha256": "b" * 64,
        "code_signing_eku": True,
        "file_version": "10.0.26100.1",
        "product_version": "10.0.26100.1",
        "machine": "x64",
        "image_os": "Windows",
        "image_version": "1",
        "subject_der_hex": (
            b"\x30\x20\x31\x1e\x30\x1c\x06\x03\x55\x04\x0a\x0c\x15Microsoft Corporation"
        ).hex(),
        "organization": "Microsoft Corporation",
        "organization_count": 1,
    }
    api = prepared.root.parent / "costflow-signing-api"
    api.mkdir()
    runtime.write_new(api / "sdk.json", {"passed": True, "cleanup_diagnostic": None, "tool": sdk})
    monkeypatch.setattr(runtime, "qualified_intake", lambda path: intake_contract)
    args = (
        prepared.profile,
        prepared.manifest,
        approval,
        prepared.root,
        context,
        prepared.run,
        prepared.artifact,
        policy,
        authority,
        prepared.request,
        history,
        "300",
        "1" * 64,
        "5" * 64,
        prepared.proof,
    )
    return prepared, args, sdk


def test_full_derived_approval_and_actual_sdk_public_readback_pass_offline(approved):
    _, args, _ = approved
    result = runtime.verify_approval(*args)
    assert result["fixed_approval_consistent"] is True and result["signing_allowed"] is False


@pytest.mark.parametrize(
    "change",
    ["run", "fingerprint", "hash", "scope", "promotion", "inventory", "metadata", "source"],
)
def test_derived_request_or_public_input_tampering_blocks_native_entry(approved, change):
    prepared, args, _ = approved
    args = list(args)
    args[2] = copy.deepcopy(args[2])
    if change == "run":
        args[2]["fixed_request"]["signing_run_id"] = "301"
    if change == "fingerprint":
        args[2]["fixed_request"]["fingerprint"] = "0" * 64
    if change == "hash":
        args[2]["internal_manifest_sha256"] = "0" * 64
    if change == "scope":
        args[2]["signing"]["trust"]["store"] = "My"
    if change == "promotion":
        args[2]["promotion_allowed"] = True
    if change == "inventory":
        (prepared.root / "payload/CostFlow.exe").write_bytes(b"changed")
    if change == "metadata":
        (prepared.root / "evidence/self-test.txt").write_bytes(b"SELFTEST_FAILED")
    if change == "source":
        (prepared.root / "source.zip").write_bytes(b"changed")
    with pytest.raises(REJECTED):
        runtime.verify_approval(*args)


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "NotSigned"),
        ("sha256_after", "0" * 64),
        ("organization", "other"),
        ("organization_count", 2),
        ("machine", "x86"),
        ("code_signing_eku", False),
        ("product_version", "10.0.99999.1"),
    ],
)
def test_actual_sdk_predicates_remain_required(approved, field, value):
    _, args, sdk = approved
    with pytest.raises(REJECTED):
        intake_contract.verify_sdk({**sdk, field: value})
    assert runtime.verify_approval(*args)["fixed_approval_consistent"] is True


@pytest.fixture
def signed(prepared, tmp_path):
    root = tmp_path / "signed"
    root.mkdir()
    for row in prepared.manifest["files"]:
        path = root / row["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((prepared.root / "payload" / row["path"]).read_bytes())
    (root / "CostFlow.exe").write_bytes(b"synthetic signed bytes; no cryptography")
    files = runtime.gate.inventory_rows(root)
    internal = {
        "mode": "internal-disposable-test-v1",
        **runtime.trust.INTERNAL_VERIFICATION,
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
    record = {
        "path": "CostFlow.exe",
        "sha256": sha((root / "CostFlow.exe").read_bytes()),
        "signer": prepared.profile["signer"],
        "code_signing_eku": True,
        "authenticode": "Valid",
        "native_trust": True,
        "signtool_exit_code": 0,
        "timestamp": {
            "protocol": "RFC3161",
            "digest": "sha256",
            "verified": True,
            "authority_certificate_sha256": "c" * 64,
            "utc": "2026-10-04T00:00:00Z",
        },
        "internal_verification": internal,
    }
    receipt = {
        "schema": runtime.READBACK,
        "source": prepared.profile["source"],
        "unsigned_manifest_sha256": "6" * 64,
        "files": files,
        "signatures": [record],
        "verification_policy": "internal-disposable-test-v1",
    }
    cleanup = {
        k: True
        for k in (
            "certificate_absent",
            "key_container_absent",
            "mutation_outcome_known",
            "key_creation_confirmed",
            "certificate_creation_confirmed",
            "ownership_identity_verified",
            "key_handle_delete_succeeded",
            "certificate_context_delete_succeeded",
            "provider_release_succeeded",
            "key_finalized",
            "buffer_clear_attempted",
            "secret_references_released",
        )
    }
    cleanup.update(script_private_blob_file_created=False, abrupt_termination_proved=False)
    codes = {
        k: "0x00000000"
        for k in (
            "ProviderOpen",
            "Create",
            "NativeCreate",
            "LoadPrivateBlob",
            "ExportPolicy",
            "Finalize",
            "KeyDelete",
            "ProviderFree",
            "CertificateAddError",
            "CertificateDeleteError",
        )
    }
    codes.update(KeyFree=None, CertificateAdd=True, CertificateDelete=True, ExceptionOperations=[])
    result = {
        "schema": runtime.RESULT,
        "stage": "complete",
        "succeeded": True,
        "source": prepared.profile["source"],
        "approval_sha256": "7" * 64,
        "unsigned_manifest_sha256": "6" * 64,
        "readback_sha256": "8" * 64,
        "attempts": [
            {
                "path": "CostFlow.exe",
                "endpoint": prepared.profile["timestamp"]["servers"][0],
                "exit_code": 0,
            }
        ],
        "cleanup": cleanup,
        "native_codes": codes,
        "release_qualified": False,
        "promotion_allowed": False,
    }
    runtime.write_new(
        root.parent / "diagnostic.json",
        {
            "schema": "costflow.signing_private_diagnostic.v1",
            "primary_failure": None,
            "cleanup_errors": [],
            "cleanup_errors_truncated": False,
        },
    )
    return prepared.profile, receipt, root, prepared.manifest, "6" * 64, result, "7" * 64, "8" * 64


def test_full_publication_consistency_still_never_claims_native_qualification(signed):
    result = runtime.publication(*signed)
    assert result["publication_receipt_consistent"] is True
    assert result["receipt_authenticated"] is False and result["release_qualified"] is False


@pytest.mark.parametrize(
    "change",
    [
        "native-trust",
        "publisher-chain",
        "timestamp",
        "non-target",
        "key-cleanup",
        "root-scope",
        "native-delete",
        "reroute",
        "promotion",
        "readback-hash",
    ],
)
def test_publication_rejects_changed_native_signature_or_owned_cleanup(signed, change):
    args = list(signed)
    args[1] = copy.deepcopy(args[1])
    args[5] = copy.deepcopy(args[5])
    if change == "native-trust":
        args[1]["signatures"][0]["native_trust"] = False
    if change == "publisher-chain":
        args[1]["signatures"][0]["internal_verification"]["publisher_chain_valid"] = False
    if change == "timestamp":
        args[1]["signatures"][0]["timestamp"]["verified"] = False
    if change == "non-target":
        (args[2] / "icons/logo@2x.png").write_bytes(b"changed")
    if change == "key-cleanup":
        args[5]["cleanup"]["key_container_absent"] = False
    if change == "root-scope":
        args[1]["schema"] = "costflow.cloud_signing_readback.v1"
        args[1].pop("verification_policy")
    if change == "native-delete":
        args[5]["native_codes"]["CertificateDelete"] = False
    if change == "reroute":
        args[5]["attempts"][0]["endpoint"] = "https://other.invalid"
    if change == "promotion":
        args[5]["promotion_allowed"] = True
    if change == "readback-hash":
        args[5]["readback_sha256"] = "0" * 64
    with pytest.raises(REJECTED):
        runtime.publication(*args)


def test_unqualified_or_dirty_intake_checkout_is_rejected_before_loading_code(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        runtime, "git_identity", lambda path: {"commit": "0" * 40, "tree": "0" * 40}
    )
    with pytest.raises(REJECTED):
        runtime.qualified_intake(tmp_path)


def test_native_bridge_real_cli_approval_revalidates_request_and_rejects_tampering(
    approved, monkeypatch, capsys
):
    prepared, args, _ = approved
    (
        _,
        _,
        approval,
        _,
        context,
        run,
        artifact,
        policy,
        authority,
        request,
        history,
        run_id,
        _,
        _,
        proof,
    ) = args
    api = prepared.root.parent / "costflow-fixed-api"
    api.mkdir()
    policy_file = ROOT / "scripts/cloud_fixed_signing_policy.json"
    authority["policy_sha256"] = runtime.gate._sha256(policy_file)
    authority_sha = runtime.write_new(api / "authority.json", authority)
    approval = runtime.approval_for(
        authority,
        request,
        prepared.manifest,
        runtime.gate._sha256(prepared.root / "internal-input.json"),
        run_id,
        authority_sha,
    )
    approval_sha = runtime.write_new(api / "approval.json", approval)
    for name, value in {
        "request": request,
        "run": run,
        "artifact": artifact,
        "context": context,
        "history": history,
        "source-proof": proof,
    }.items():
        runtime.write_new(api / (name + ".json"), value)
    request_policy_sha = runtime.write_new(api / "request-policy.json", prepared.profile)
    original = runtime.load

    def files(path, expected=None):
        if Path(path) == policy_file:
            return policy
        return original(path, expected)

    monkeypatch.setattr(runtime, "load", files)
    monkeypatch.setattr(runtime, "environment_context", lambda: context)
    monkeypatch.setenv("RUNNER_TEMP", str(prepared.root.parent))
    monkeypatch.setenv("GITHUB_RUN_ID", run_id)
    monkeypatch.setenv("APPROVED_FIXED_AUTHORITY_SHA256", authority_sha)
    cli = [
        "approval",
        "--policy",
        str(api / "request-policy.json"),
        "--policy-sha256",
        request_policy_sha,
        "--manifest",
        str(prepared.root / "internal-input.json"),
        "--manifest-sha256",
        runtime.gate._sha256(prepared.root / "internal-input.json"),
        "--artifact-root",
        str(prepared.root),
        "--approval",
        str(api / "approval.json"),
        "--approval-sha256",
        approval_sha,
        "--context",
        str(api / "context.json"),
        "--run",
        str(api / "run.json"),
        "--artifact",
        str(api / "artifact.json"),
    ]
    assert runtime.main(cli) == 0
    assert json.loads(capsys.readouterr().out)["fixed_approval_consistent"] is True
    (prepared.root / "payload/icons/logo@2x.png").write_bytes(b"tampered")
    assert runtime.main(cli) == 2
    failure = json.loads(capsys.readouterr().out)
    assert (
        failure["signing_allowed"]
        is failure["release_allowed"]
        is failure["deploy_allowed"]
        is False
    )


def test_original_opaque_core_blocks_even_complete_future_owner_authority(prepared, monkeypatch):
    policy, authority, context, _ = standing(prepared)
    original = runtime.load
    path = ROOT / "scripts/cloud_fixed_signing_core_readiness.json"

    def current(filename, expected=None):
        if Path(filename) == path:
            readiness = json.loads(path.read_bytes())
            readiness["safe_private_diagnostics_integrated"] = False
            return readiness
        return original(filename, expected)

    monkeypatch.setattr(runtime, "load", current)
    with pytest.raises(REJECTED, match="FIXED_CORE_NATIVE_DIAGNOSTICS_PENDING"):
        runtime.check_authority(policy, authority, context, "1" * 64)


def test_actual_c_snapshot_allows_explicit_bounded_rehearsal_without_claiming_native_pass(
    prepared, monkeypatch
):
    policy, authority, context, _ = standing(prepared)
    original = runtime.load
    path = ROOT / "scripts/cloud_fixed_signing_core_readiness.json"
    readiness = json.loads(path.read_bytes())
    assert readiness["status"] == "native-pending"
    assert readiness["native_receipt_sha256"] == ""
    assert all(
        readiness[name] is False
        for name in (
            "private_validation_native_passed",
            "signing_readback_native_passed",
            "owned_cleanup_native_passed",
        )
    )
    monkeypatch.setattr(
        runtime,
        "load",
        lambda filename, expected=None: (
            readiness if Path(filename) == path else original(filename, expected)
        ),
    )
    runtime.check_authority(policy, authority, context, "1" * 64)
    runtime.check_request_scope(authority, prepared.request)
    assert authority["execution_scope"]["accepted_receipt_sha256"] == ""


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "private-validation-failed"),
        ("signer", {"commit": "0" * 40, "tree": "0" * 40}),
        ("helper_sha256", "0" * 64),
        ("diagnostic_fix_source", {"commit": "0" * 40, "tree": "0" * 40}),
        ("safe_private_diagnostics_integrated", False),
        ("private_validation_native_passed", False),
        ("signing_readback_native_passed", False),
        ("owned_cleanup_native_passed", False),
        ("native_receipt_sha256", ""),
        ("safe_private_diagnostics_integrated", 1),
    ],
)
def test_core_upgrade_requires_exact_c_fix_and_all_positive_native_boundaries(
    prepared, field, value
):
    readiness = runtime.load(ROOT / "scripts/cloud_fixed_signing_core_readiness.json")
    helper_sha = runtime.gate._sha256(runtime.RUNTIME / "Invoke-PreparedSigning.ps1")
    runtime.check_core_readiness(readiness, helper_sha)
    with pytest.raises(REJECTED):
        runtime.check_core_readiness({**readiness, field: value}, helper_sha)


@pytest.mark.parametrize(
    "change",
    [
        "third-artifact",
        "duplicate",
        "empty-artifacts",
        "noncanonical",
        "range",
        "premature-receipt",
        "premature-implementation",
        "unknown-mode",
        "extra",
    ],
)
def test_acceptance_scope_blocks_unapproved_request_or_false_acceptance(prepared, change):
    _, authority, _, _ = standing(prepared)
    scope = authority["execution_scope"]
    if change == "third-artifact":
        scope["artifacts"] = ["201", "202"]
    if change == "duplicate":
        scope["artifacts"] = ["200", "200"]
    if change == "empty-artifacts":
        scope["artifacts"] = []
    if change == "noncanonical":
        scope["artifacts"] = ["200", "0201"]
    if change == "range":
        scope["artifacts"] = ["200", str(2**63)]
    if change == "premature-receipt":
        scope["accepted_receipt_sha256"] = "1" * 64
    if change == "premature-implementation":
        scope["accepted_implementation"] = authority["implementation"]
    if change == "unknown-mode":
        scope["mode"] = "owner-approved"
    if change == "extra":
        scope["skip"] = True
    with pytest.raises(REJECTED):
        runtime.check_request_scope(authority, prepared.request)


@pytest.mark.parametrize(
    "change", ["valid", "missing-receipt", "wrong-implementation", "artifact-allowlist"]
)
def test_standing_scope_requires_accepted_same_frozen_entry_without_rewriting_it(prepared, change):
    _, authority, _, _ = standing(prepared)
    authority["execution_scope"] = {
        "mode": "standing",
        "artifacts": [],
        "accepted_receipt_sha256": "1" * 64,
        "accepted_implementation": copy.deepcopy(authority["implementation"]),
    }
    scope = authority["execution_scope"]
    if change == "missing-receipt":
        scope["accepted_receipt_sha256"] = ""
    if change == "wrong-implementation":
        scope["accepted_implementation"]["commit"] = "0" * 40
    if change == "artifact-allowlist":
        scope["artifacts"] = ["200", "201"]
    if change == "valid":
        runtime.check_request_scope(authority, prepared.request)
    else:
        with pytest.raises(REJECTED):
            runtime.check_request_scope(authority, prepared.request)


@pytest.mark.parametrize(
    "change", ["primary", "cleanup", "truncated", "missing", "oversized", "extra", "symlink"]
)
def test_positive_native_result_cannot_override_bad_private_diagnostic(signed, change):
    path = signed[2].parent / "diagnostic.json"
    value = json.loads(path.read_bytes())
    if change == "primary":
        value["primary_failure"] = {
            "stage": "private-validation",
            "operation": "pfx-import",
            "reject_code": "PFX_IMPORT_REJECTED",
            "exception_type": "CryptographicException",
        }
    if change == "cleanup":
        value["cleanup_errors"] = [
            {
                "operation": "rsa-dispose",
                "reject_code": "OBJECT_DISPOSE_FAILED",
                "exception_type": "ObjectDisposedException",
            }
        ]
    if change == "truncated":
        value["cleanup_errors_truncated"] = True
    if change == "extra":
        value["private_value"] = "must not publish"
    if change == "missing":
        path.unlink()
    elif change == "oversized":
        path.write_bytes(b" " * 8193)
    elif change == "symlink":
        target = path.with_name("other-diagnostic.json")
        path.rename(target)
        path.symlink_to(target)
    else:
        path.write_text(json.dumps(value))
    with pytest.raises((ValueError, OSError, *REJECTED)):
        runtime.publication(*signed)


@pytest.mark.parametrize(
    "change", ["missing-ci", "cancelled-ci", "changed-producer", "changed-ci", "native-field"]
)
def test_fresh_publication_proof_and_fixed_native_fields_cannot_be_overridden(approved, change):
    _, original, _ = approved
    args = list(copy.deepcopy(original))
    proof = args[-1]
    if change == "missing-ci":
        proof["required_ci"] = []
    elif change == "cancelled-ci":
        proof["required_ci"][0]["runs"][0]["run"]["conclusion"] = "cancelled"
    elif change == "changed-producer":
        proof["producer_workflow"]["sha"] = "0" * 40
    elif change == "changed-ci":
        proof["required_ci"][0]["runs"][0]["workflow"]["sha"] = "0" * 40
    else:
        args[0]["signer"]["certificate_sha256"] = "0" * 64
    with pytest.raises(REJECTED):
        runtime.verify_approval(*args)


def test_same_job_memory_profile_precedes_any_explicit_secret_reference():
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/cloud-signing-fixed.yml").read_bytes())
    steps = workflow["jobs"]["sign"]["steps"]
    preflight = next(
        index
        for index, step in enumerate(steps)
        if "Test-PrivateLeafProfile.ps1" in step.get("run", "")
    )
    first_secret = next(index for index, step in enumerate(steps) if "secrets." in json.dumps(step))
    assert preflight < first_secret
    assert "-RequireWindows" in steps[preflight]["run"]
    assert "env" not in steps[preflight]
    assert len(workflow["jobs"]) == 1 and workflow["jobs"]["sign"]["if"].startswith("false &&")
