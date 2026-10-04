"""Real tiny ZIP readback and inert dispatch contract; no network/key/store calls."""

import copy
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from scripts import cloud_fixed_signing as fixed
from scripts.release_signing_preflight import PreparationError

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def candidate(tmp_path):
    source = tmp_path / "source.zip"
    with zipfile.ZipFile(source, "w") as z:
        z.comment = b"a" * 40
        z.writestr("never_execute.py", "raise RuntimeError('must never run')")
    payload = {
        "CostFlow.exe": b"MZ-synthetic-public-bytes",
        "icons/logo@2x.png": b"image",
        "empty-marker": b"",
    }
    data = {"payload/" + name: value for name, value in payload.items()}
    data.update(
        {
            name: b"public metadata"
            for name in [
                "experiment.json",
                "policy.json",
                "evidence/identity.json",
                "evidence/unsigned-build.json",
                "evidence/self-test.txt",
                "package-metadata/[Content_Types].xml",
            ]
        }
    )
    data["source.zip"] = source.read_bytes()

    def row(name, value):
        return {"path": name, "bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}

    transport = tmp_path / "unsigned-product.zip"
    with zipfile.ZipFile(transport, "w") as z:
        for name, value in data.items():
            z.writestr(name, value)
    outer = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer, "w") as z:
        z.write(transport, "unsigned-product.zip")
    manifest = {
        "schema": "costflow.fixed_signing_inventory.v1",
        "source": {"commit": "a" * 40, "tree": "b" * 40},
        "files": [row(name, value) for name, value in payload.items()],
        "sign_targets": ["CostFlow.exe"],
        "transport_metadata": [
            row(name, value) for name, value in data.items() if not name.startswith("payload/")
        ],
    }
    path = tmp_path / "manifest.json"
    path.write_bytes(fixed.encoded(manifest))
    request = {
        "build_run_id": "100",
        "artifact_id": "200",
        "source_commit": "a" * 40,
        "artifact_sha256": hashlib.sha256(outer.read_bytes()).hexdigest(),
        "manifest_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "inventory_sha256": hashlib.sha256(fixed.encoded(manifest["files"])).hexdigest(),
    }
    # Retain the original v5-policy behavior alongside the generic-policy suite.
    policy = json.loads(subprocess.check_output([
        "git", "-C", str(ROOT), "show",
        "0d605f42fe1e8f9a625ae66afef2bf956d352b6d:scripts/cloud_fixed_signing_policy.json",
    ], timeout=10))
    policy["producer_policy"]["workflow_sha256"] = "7" * 64
    policy["required_ci"][0]["workflow_sha256"] = "8" * 64
    run = {
        "id": 100,
        "run_attempt": 1,
        "event": "push",
        "status": "completed",
        "conclusion": "success",
        "head_sha": "a" * 40,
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
        "workflow_run": {"id": 100, "head_sha": run["head_sha"], "head_branch": run["head_branch"]},
    }
    history = {
        "pages_complete": True,
        "total_count": 1,
        "workflow_runs": [
            {
                "id": 300,
                "run_attempt": 1,
                "display_title": "CostFlow fixed signing batch " + "6" * 64 + " artifact 200",
            }
        ],
    }
    return request, policy, run, artifact, history, "300", path, outer, transport


def test_complete_synthetic_readback_never_authorizes_execution(candidate):
    result = fixed.preflight(*candidate, authorization_batch="6" * 64)
    assert result["input_consistent"] is True
    for field in (
        "request_sent",
        "execution_allowed",
        "signing_allowed",
        "release_allowed",
        "deploy_allowed",
        "durable_idempotency_qualified",
        "metadata_authenticated_by_offline_checker",
    ):
        assert result[field] is False
    assert result["body"]["ref"] == fixed.REF and set(result["body"]["inputs"]) == fixed.FIELDS
    assert result["native_intake_and_standing_adapter_required"] is True


@pytest.mark.parametrize(
    "field,value",
    [
        ("command", "arbitrary"),
        ("implementation_commit", "d" * 40),
        ("url", "https://other.invalid"),
        ("workflow_ref", "main"),
        ("source_script", "evil.py"),
        ("build_run_id", True),
        ("artifact_id", "01"),
        ("artifact_id", "9223372036854775808"),
        ("source_commit", "A" * 40),
        ("artifact_sha256", "$(danger)"),
        ("inventory_sha256", "f" * 63),
    ],
)
def test_no_arbitrary_code_ref_path_url_or_untyped_values(candidate, field, value):
    request = dict(candidate[0], **{field: value})
    with pytest.raises(PreparationError):
        fixed.dispatch_plan(request, candidate[1])


@pytest.mark.parametrize("name", ["execution_enabled", *sorted(fixed.AUTHORIZATIONS)])
def test_preparation_cannot_enable_any_authority(candidate, name):
    policy = copy.deepcopy(candidate[1])
    if name == "execution_enabled":
        policy[name] = True
    else:
        policy["authorizations"][name] = True
    with pytest.raises(PreparationError):
        fixed.dispatch_plan(candidate[0], policy)


@pytest.mark.parametrize(
    "kind",
    [
        "failed",
        "rerun",
        "fork",
        "actor",
        "workflow",
        "producer_sha",
        "branch",
        "artifact_id",
        "expired",
        "digest",
        "linked_run",
        "linked_sha",
        "linked_branch",
        "size_bool",
    ],
)
def test_independent_producer_artifact_bindings(candidate, kind):
    request, policy, run, artifact = copy.deepcopy(candidate[:4])
    if kind == "failed":
        run["conclusion"] = "failure"
    elif kind == "rerun":
        run["run_attempt"] = 2
    elif kind == "fork":
        run["head_repository"]["full_name"] = "other/CostFlow"
    elif kind == "actor":
        run["triggering_actor"]["login"] = "other"
    elif kind == "workflow":
        run["path"] = ".github/workflows/other.yml"
    elif kind == "producer_sha":
        run["head_sha"] = "e" * 40
    elif kind == "branch":
        run["head_branch"] = "main"
    elif kind == "artifact_id":
        artifact["id"] = 201
    elif kind == "expired":
        artifact["expired"] = True
    elif kind == "digest":
        artifact["digest"] = "sha256:" + "f" * 64
    elif kind == "linked_run":
        artifact["workflow_run"]["id"] = 101
    elif kind == "linked_sha":
        artifact["workflow_run"]["head_sha"] = "e" * 40
    elif kind == "linked_branch":
        artifact["workflow_run"]["head_branch"] = "main"
    else:
        artifact["size_in_bytes"] = True
    with pytest.raises(PreparationError):
        fixed.verify_producer(request, policy, run, artifact)


@pytest.mark.parametrize(
    "kind",
    [
        "duplicate",
        "cancelled_prior",
        "changed_hash",
        "rerun",
        "truncated",
        "too_many",
        "duplicate_ids",
    ],
)
def test_duplicate_uncertain_cancelled_and_incomplete_history_blocks(candidate, kind):
    request, history = copy.deepcopy(candidate[0]), copy.deepcopy(candidate[4])
    if kind in {"duplicate", "cancelled_prior", "changed_hash"}:
        history["workflow_runs"].append(
            {
                "id": 299,
                "run_attempt": 1,
                "status": "completed",
                "conclusion": "cancelled" if kind == "cancelled_prior" else "failure",
                "display_title": history["workflow_runs"][0]["display_title"],
            }
        )
        history["total_count"] = 2
        if kind == "changed_hash":
            request["manifest_sha256"] = "e" * 64
    elif kind == "rerun":
        history["workflow_runs"][0]["run_attempt"] = 2
    elif kind == "truncated":
        history["pages_complete"] = False
    elif kind == "too_many":
        history["total_count"] = 1001
    else:
        history["workflow_runs"].append(history["workflow_runs"][0])
        history["total_count"] = 2
    with pytest.raises(PreparationError):
        fixed.verify_history(request, history, "300", "6" * 64)


@pytest.mark.parametrize(
    "kind",
    [
        "outer",
        "transport",
        "manifest",
        "source",
        "second_main",
        "missing",
        "size",
        "extra_target",
        "inventory",
        "final_change",
    ],
)
def test_complete_byte_source_unique_target_and_final_readback(candidate, monkeypatch, kind):
    request, policy, _, artifact, _, _, path, outer, transport = candidate
    manifest = json.loads(path.read_bytes())
    if kind in {"outer", "transport", "manifest"}:
        {"outer": outer, "transport": transport, "manifest": path}[kind].write_bytes(b"changed")
    elif kind == "source":
        manifest["source"]["commit"] = "e" * 40
    elif kind == "second_main":
        manifest["files"].append({**manifest["files"][0], "path": "nested/CostFlow.exe"})
    elif kind == "missing":
        manifest["files"].pop()
    elif kind == "size":
        manifest["files"][0]["bytes"] += 1
    elif kind == "extra_target":
        manifest["sign_targets"].append("other.exe")
    elif kind == "inventory":
        request["inventory_sha256"] = "e" * 64
    else:
        original = fixed.package_content_digest

        def mutate_after_read(p):
            result = original(p)
            if p == transport:
                outer.write_bytes(b"changed after initial readback")
            return result

        monkeypatch.setattr(fixed, "package_content_digest", mutate_after_read)
    if kind in {"source", "second_main", "missing", "size", "extra_target"}:
        path.write_bytes(fixed.encoded(manifest))
        request["manifest_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        request["inventory_sha256"] = hashlib.sha256(fixed.encoded(manifest["files"])).hexdigest()
    with pytest.raises((PreparationError, zipfile.BadZipFile)):
        fixed.verify_bytes(request, policy, artifact, path, outer, transport)


def test_checked_in_workflow_and_policy_are_inert_and_separate():
    workflow = yaml.safe_load((ROOT / ".github/workflows/cloud-signing-fixed.yml").read_text())
    assert set(workflow["on"]["workflow_dispatch"]["inputs"]) == fixed.FIELDS
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    assert workflow["concurrency"]["cancel-in-progress"] is False
    job = workflow["jobs"]["sign"]
    assert len(workflow["jobs"]) == 1 and job["if"].startswith("false &&")
    assert job["timeout-minutes"] == 30 and "github.run_attempt == 1" in job["if"]
    signing = [
        step for step in job["steps"] if "COSTFLOW_SIGNING_LEAF_PFX_B64" in step.get("env", {})
    ]
    assert len(signing) == 1
    assert "COSTFLOW_SOURCE_READ_TOKEN" not in signing[0]["env"]
    assert "COSTFLOW_FIXED_SOURCE_READ_TOKEN" not in signing[0]["env"]
    assert all("${{ inputs." not in step.get("run", "") for step in job["steps"])
    assert "Invoke-BoundedPublicRootRehearsal.ps1 -Mode Sign" in signing[0]["run"]
    assert job["steps"][-1]["uses"].startswith("actions/upload-artifact@")
    policy = json.loads((ROOT / "scripts/cloud_fixed_signing_policy.json").read_bytes())
    fixed.check_policy(policy)
    freeze = json.loads((ROOT / "docs/generic-producer/FROZEN_INSTALLATION.json").read_bytes())
    assert policy["producer_policy"] == freeze["signing_producer_rule"]
    assert policy["producer_policy"]["code_commit"] == freeze["candidate"]["commit"]
    assert policy["producer_policy"]["workflow_sha256"] == freeze["workflow_sha256"]
    assert policy["required_ci"] == freeze["signing_required_ci"]
    assert "approved_sources" not in policy and "retired_artifacts" not in policy
    authority = json.loads((ROOT / "scripts/cloud_fixed_signing_authority.json").read_bytes())
    assert authority["enabled"] is False and authority["workflow_sha"] == ""


@pytest.mark.parametrize("name", ["signer", "intake"])
def test_code_version_cannot_be_selected_from_policy_or_request(candidate, name):
    policy = copy.deepcopy(candidate[1])
    policy[name]["commit"] = "e" * 40
    with pytest.raises(PreparationError):
        fixed.dispatch_plan(candidate[0], policy)


def test_crc_failure_with_recomputed_outer_digest_still_blocks(candidate):
    request, policy, _, artifact, _, _, path, outer, transport = candidate
    with zipfile.ZipFile(transport) as z:
        info = z.getinfo("payload/CostFlow.exe")
        offset = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    raw = bytearray(transport.read_bytes())
    raw[offset] ^= 1
    transport.write_bytes(raw)
    with zipfile.ZipFile(outer, "w") as z:
        z.write(transport, "unsigned-product.zip")
    request["artifact_sha256"] = hashlib.sha256(outer.read_bytes()).hexdigest()
    artifact["digest"] = "sha256:" + request["artifact_sha256"]
    artifact["size_in_bytes"] = outer.stat().st_size
    with pytest.raises(zipfile.BadZipFile, match="CRC"):
        fixed.verify_bytes(request, policy, artifact, path, outer, transport)


def test_real_cli_is_offline_sanitized_and_emits_an_unsent_plan(candidate, tmp_path):
    request, policy = candidate[:2]
    request_path, policy_path = tmp_path / "request.json", tmp_path / "policy.json"
    request_path.write_bytes(fixed.encoded(request))
    policy_path.write_bytes(fixed.encoded(policy))
    args = [
        sys.executable,
        str(ROOT / "scripts/cloud_fixed_signing.py"),
        "dispatch-plan",
        "--request",
        str(request_path),
        "--policy",
        str(policy_path),
    ]
    result = subprocess.run(args, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)["request_sent"] is False
    request["artifact_sha256"] = "private-exception-text-must-not-echo"
    request_path.write_bytes(fixed.encoded(request))
    failed = subprocess.run(args, capture_output=True, text=True)
    assert failed.returncode == 2 and "private-exception" not in failed.stdout + failed.stderr


def test_new_owner_batch_can_reuse_artifact_without_rerunning_old_run(candidate):
    request, history = copy.deepcopy(candidate[0]), copy.deepcopy(candidate[4])
    old = copy.deepcopy(history["workflow_runs"][0])
    old.update(id=299, status="completed", conclusion="failure")
    history["workflow_runs"][0]["display_title"] = fixed.run_title(request, "7" * 64)
    history["workflow_runs"].append(old)
    history["total_count"] = 2
    fixed.verify_history(request, history, "300", "7" * 64)
    assert old["run_attempt"] == 1 and old["conclusion"] == "failure"


@pytest.mark.parametrize("batch", [None, "", "6" * 63, "G" * 64, "../batch", True])
def test_authorization_batch_requires_canonical_owner_hash(candidate, batch):
    with pytest.raises(PreparationError):
        fixed.verify_history(candidate[0], candidate[4], "300", batch)


def test_adapter_failure_reports_stable_reason_without_exception_text():
    error = PreparationError("PRIVATE_SENTINEL_DO_NOT_LOG", "FIXED_CORE_NATIVE_DIAGNOSTICS_PENDING")
    assert fixed.rejection_code(error) == "FIXED_CORE_NATIVE_DIAGNOSTICS_PENDING"
    assert (
        fixed.rejection_code(ValueError("PRIVATE_SENTINEL_DO_NOT_LOG")) == "FIXED_ADAPTER_REJECTED"
    )
    assert (
        fixed.rejection_code(PreparationError("private", "private/source/path"))
        == "FIXED_ADAPTER_REJECTED"
    )


def test_queued_run_cannot_adopt_a_different_owner_batch(candidate):
    with pytest.raises(PreparationError, match="FIXED_ARTIFACT_ALREADY_CONSUMED"):
        fixed.verify_history(candidate[0], candidate[4], "300", "7" * 64)
