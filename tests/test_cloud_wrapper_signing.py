"""Explicit synthetic fixture contracts: never native sign, key or execute PE."""

import copy
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import cloud_wrapper_signing as signer
from scripts import release_signing_preflight as gate
from tests.test_cloud_wrapper_checkpoint import pe, synthetic_signature

SOURCE = {"commit": "1" * 40, "tree": "2" * 40, "release_version": "2.4.7-rc.1"}


def put(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"path": str(path), **wrapper.identity(path)}


def document(path, value):
    return put(path, json.dumps(value, sort_keys=True).encode())


@pytest.fixture(params=("stub", "setup", "full_setup"))
def prepared(request, tmp_path, monkeypatch):
    role = request.param
    policy = json.loads((signer.ROOT / signer.POLICY).read_text())
    policy.update(enabled=True, signing_allowed=True, key_handoff_approved=True, source=SOURCE)
    policy["producer"] = {
        "commit": "3" * 40,
        "tree": "4" * 40,
        "ref": "refs/tags/synthetic-wrapper-test-only",
        "workflow_path": ".github/workflows/synthetic-wrapper.yml",
        "workflow_sha256": "5" * 64,
    }
    intake, output = tmp_path / "intake", tmp_path / "output"
    name = signer.target(policy, role)
    raw = pe(b"inert unsigned wrapper fixture")
    unsigned = put(intake / "payload" / name, raw)
    dependency = put(
        intake / "dependency", b"inert dependency, not an authentic first stage handoff"
    )
    archive = intake / "source.zip"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.comment = SOURCE["commit"].encode()
        stream.writestr(
            "synthetic/.github/workflows/ci.yml",
            (signer.ROOT / ".github/workflows/ci.yml").read_bytes(),
        )
    manifest = {
        "schema": "costflow.wrapper_signing_input.v1",
        "source": copy.deepcopy(SOURCE),
        "role": role,
        "files": [{"path": name, "bytes": unsigned["bytes"], "sha256": unsigned["sha256"]}],
        "sign_targets": [name],
        "dependency": {k: dependency[k] for k in ("bytes", "sha256")},
        "source_archive": wrapper.identity(archive),
        "build": {"run_id": "100", "artifact_id": "200"},
    }
    manifest_sha = document(intake / "unsigned.json", manifest)["sha256"]
    transport = tmp_path / "original-artifact.zip"
    with zipfile.ZipFile(transport, "w") as stream:
        for file in ("unsigned.json", "source.zip", "dependency", "payload/" + name):
            stream.writestr(file, (intake / file).read_bytes())
    records = {
        "run.json": {
            "id": "100",
            "attempt": 1,
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "success",
            "repository": gate.REPOSITORY,
            "actor": "justintanghx",
            "triggering_actor": "justintanghx",
            "source": copy.deepcopy(SOURCE),
            "producer": policy["producer"],
        },
        "artifact.json": {
            "id": "200",
            "run_id": "100",
            "attempt": 1,
            "name": f"costflow-wrapper-unsigned-{role}-100-attempt1",
            "expired": False,
            **wrapper.identity(transport),
        },
        "ci.json": {
            "id": "300",
            "attempt": 1,
            "repository": gate.REPOSITORY,
            "actor": "justintanghx",
            "triggering_actor": "justintanghx",
            "event": "pull_request",
            "source": copy.deepcopy(SOURCE),
            "workflow_sha256": signer.CI_SHA256,
            "status": "completed",
            "conclusion": "success",
        },
        "history.json": {
            "source": copy.deepcopy(SOURCE),
            "latest_producer_run_id": "100",
            "latest_ci_run_id": "300",
            "signed_artifacts": [],
            "complete": True,
        },
        "jobs.json": {
            "run_id": "300",
            "attempt": 1,
            "jobs": {
                name: {"status": "completed", "conclusion": "success"} for name in signer.JOBS
            },
        },
    }
    metadata = {
        name: document(intake / "evidence" / name, value)["sha256"]
        for name, value in records.items()
    }
    implementation = {
        "commit": "6" * 40,
        "tree": "7" * 40,
        "code": {name: gate._sha256(signer.ROOT / name) for name in signer.CODE},
    }
    context = {
        "repository": gate.REPOSITORY,
        "event": "workflow_dispatch",
        "actor": "justintanghx",
        "triggering_actor": "justintanghx",
        "attempt": 1,
        "workflow_sha": implementation["commit"],
        "approved_workflow_sha": implementation["commit"],
        "ref": policy["producer"]["ref"],
        "implementation": {k: implementation[k] for k in ("commit", "tree")},
    }
    replay = tmp_path / "persistent-public-claims"
    replay.mkdir()
    tools = {
        name: put(tmp_path / (name + ".exe"), b"inert never-run tool fixture")
        for name in ("python", "pwsh", "signtool")
    }
    approval = {
        "schema": "costflow.wrapper_signing_approval.v1",
        "enabled": True,
        "signing_allowed": True,
        "key_handoff_approved": True,
        "repository": gate.REPOSITORY,
        "source": copy.deepcopy(SOURCE),
        "role": role,
        "manifest_sha256": manifest_sha,
        "implementation": implementation,
        "context": context,
        "metadata_sha256": metadata,
        "verification_tools": tools,
        "signing": {
            "signtool_path": tools["signtool"]["path"],
            "signtool_sha256": tools["signtool"]["sha256"],
        },
        "custody": {"pfx_bytes": 100, "pfx_sha256": "a" * 64},
        "replay_root": str(replay),
        "transport": {"path": str(transport), **wrapper.identity(transport)},
    }
    approval_sha = document(tmp_path / "synthetic-approval.json", approval)["sha256"]
    signed = put(output / "payload" / name, synthetic_signature(raw))
    readback = {
        "schema": "costflow.cloud_signing_readback.v1",
        "source": copy.deepcopy(SOURCE),
        "unsigned_manifest_sha256": manifest_sha,
        "files": [{"path": name, **wrapper.identity(Path(signed["path"]))}],
        "signatures": [
            {
                "path": name,
                "sha256": signed["sha256"],
                "signer": copy.deepcopy(gate.SIGNER),
                "code_signing_eku": True,
                "authenticode": "Valid",
                "native_trust": True,
                "signtool_exit_code": 0,
                "timestamp": {
                    "protocol": "RFC3161",
                    "digest": "sha256",
                    "verified": True,
                    "authority_certificate_sha256": "b" * 64,
                    "utc": "2026-10-09T00:00:00Z",
                },
            }
        ],
    }
    readback_sha = document(output / "readback.json", readback)["sha256"]
    native = {
        "schema": "costflow.prepared_signing_result.v3",
        "stage": "complete",
        "succeeded": True,
        "source": copy.deepcopy(SOURCE),
        "approval_sha256": approval_sha,
        "unsigned_manifest_sha256": manifest_sha,
        "readback_sha256": readback_sha,
        "attempts": [{"path": name, "endpoint": signer.TIMESTAMP["servers"][0], "exit_code": 0}],
        "cleanup": copy.deepcopy(wrapper.CLEANUP),
        "native_codes": copy.deepcopy(wrapper.NATIVE_CODES),
        "release_qualified": False,
        "promotion_allowed": False,
    }
    document(output / "result.json", native)
    document(output / "context.json", context)
    calls = []

    def explicit_fake_native(path, actual_role, plan, *, deadline, owned, diagnostics):
        # No production seam accepts this function; monkeypatch is test-only.
        assert actual_role == role and owned and plan["version"] == SOURCE["release_version"]
        wrapper.budget(deadline)
        calls.append((actual_role, wrapper.identity(path)))
        diagnostics["tree_cleanup_complete"] = True
        return {"verified": True, "role": actual_role, **wrapper.identity(path)}

    monkeypatch.setattr(wrapper, "verify_signature", explicit_fake_native)
    return {
        "policy": policy,
        "manifest": manifest,
        "approval": approval,
        "approval_sha": approval_sha,
        "context": context,
        "intake": intake,
        "output": output,
        "destination": tmp_path / "wrapper-result.json",
        "records": records,
        "native": native,
        "readback": readback,
        "calls": calls,
        "role": role,
    }


def admit(p):
    signer.verify_approval(
        p["policy"], p["manifest"], p["approval"], p["approval_sha"], p["intake"], p["context"]
    )


def test_public_preflight_cannot_consume_or_bypass_durable_native_claim(prepared):
    p = prepared
    replay = Path(p["approval"]["replay_root"])
    signer.verify_approval(p["policy"], p["manifest"], p["approval"], p["approval_sha"],
                           p["intake"], p["context"], claim=None)
    assert list(replay.iterdir()) == []
    admit(p)
    marker, = replay.iterdir()
    before = marker.read_bytes()
    with pytest.raises(gate.PreparationError, match="WRAPPER_REPLAY"):
        signer.verify_approval(p["policy"], p["manifest"], p["approval"], p["approval_sha"],
                               p["intake"], p["context"], claim=None)
    assert marker.read_bytes() == before


def test_matching_approval_cannot_make_signing_qa_host_a_costflow_native_owner(prepared):
    p = prepared
    context = copy.deepcopy(p["context"])
    context["repository"] = gate.SIGNING_REPOSITORY
    approval = copy.deepcopy(p["approval"])
    approval["context"] = context
    # Even matching selected JSON cannot authorize the actual Signing QA host.
    # All other existing source/artifact/role bindings remain unchanged.
    descriptor = document(p["intake"].parent / "wrong-host-approval.json", approval)
    with pytest.raises(gate.PreparationError, match="WRAPPER_CONTEXT"):
        signer.verify_approval(p["policy"], p["manifest"], approval, descriptor["sha256"],
                               p["intake"], context, claim=None)
    assert list(Path(approval["replay_root"]).iterdir()) == []


def export(p):
    return signer.export_result(
        p["policy"],
        p["manifest"],
        p["approval"],
        p["approval_sha"],
        p["intake"],
        p["context"],
        p["output"],
        p["destination"],
    )


def test_observed_result_converts_for_exact_role_and_existing_importer(prepared):
    p = prepared
    admit(p)
    result = export(p)
    name = signer.target(p["policy"], p["role"])
    assert len(p["calls"]) == 1
    assert (
        result["cleanup"] == p["native"]["cleanup"]
        and result["native_codes"] == p["native"]["native_codes"]
    )
    assert result["release_qualified"] is result["promotion_allowed"] is False
    plan = {
        "source": SOURCE,
        "stages": {
            p["role"]: {
                "unsigned": result["unsigned"],
                "dependency": result["dependency"],
                "signed": {"path": str(p["output"] / "payload" / name), **result["signed"]},
                "result": {"path": str(p["destination"]), **wrapper.identity(p["destination"])},
            }
        },
    }
    wrapper.verify_result(plan, p["role"])


@pytest.mark.parametrize(
    "change",
    (
        "source",
        "version",
        "bytes",
        "target",
        "extra-file",
        "dependency",
        "approval-disabled",
        "code",
        "tool",
        "old-ci",
        "cross-ci",
        "ci-job",
        "ci-attempt",
        "producer-attempt",
        "producer-tag",
        "actor",
        "latest",
        "history-replay",
        "history-incomplete",
        "transport",
    ),
)
def test_intake_rejects_before_claim_or_native_execution(prepared, change):
    p = prepared
    if change in {"source", "version"}:
        p["manifest"]["source"]["commit" if change == "source" else "release_version"] = (
            "9" * 40 if change == "source" else "2.4.7"
        )
    elif change == "bytes":
        name = p["manifest"]["sign_targets"][0]
        (p["intake"] / "payload" / name).write_bytes(pe(b"changed inert wrapper"))
    elif change == "target":
        p["manifest"]["sign_targets"].append("CostFlow.exe")
    elif change == "extra-file":
        put(p["intake"] / "payload" / "stub.exe", pe())
    elif change == "dependency":
        (p["intake"] / "dependency").write_bytes(b"changed dependency")
    elif change == "approval-disabled":
        p["approval"]["key_handoff_approved"] = False
    elif change == "code":
        p["approval"]["implementation"]["code"][signer.MODULE] = "c" * 64
    elif change == "tool":
        Path(p["approval"]["verification_tools"]["signtool"]["path"]).write_bytes(b"changed tool")
    elif change == "transport":
        Path(p["approval"]["transport"]["path"]).write_bytes(b"changed original artifact")
    else:
        records = p["records"]
        if change == "old-ci":
            records["ci.json"]["workflow_sha256"] = "c" * 64
        elif change == "cross-ci":
            records["ci.json"]["source"]["commit"] = "9" * 40
        elif change == "ci-job":
            records["jobs.json"]["jobs"]["windows-a"]["conclusion"] = "failure"
        elif change == "ci-attempt":
            records["ci.json"]["attempt"] = 2
        elif change == "producer-attempt":
            records["run.json"]["attempt"] = 2
        elif change == "producer-tag":
            records["run.json"]["producer"] = {
                **records["run.json"]["producer"],
                "ref": "refs/heads/main",
            }
        elif change == "actor":
            records["run.json"]["triggering_actor"] = "other"
        elif change == "latest":
            records["history.json"]["latest_producer_run_id"] = "101"
        elif change == "history-replay":
            records["history.json"]["signed_artifacts"] = ["200"]
        elif change == "history-incomplete":
            records["history.json"]["complete"] = False
        p["approval"]["metadata_sha256"] = {
            name: document(p["intake"] / "evidence" / name, value)["sha256"]
            for name, value in records.items()
        }
    with pytest.raises(gate.PreparationError):
        admit(p)
    assert not list(Path(p["approval"]["replay_root"]).iterdir())
    assert not p["destination"].exists() and not p["calls"]


@pytest.mark.parametrize(
    "change",
    (
        "cleanup",
        "native-code",
        "certificate",
        "tsa",
        "result-source",
        "readback-source",
        "changed-pe",
        "extra-output",
        "native-denial",
        "verifier-cleanup",
    ),
)
def test_result_rejects_and_withholds_import_receipt(prepared, monkeypatch, change):
    p = prepared
    admit(p)
    if change == "cleanup":
        p["native"]["cleanup"]["key_container_absent"] = False
    elif change == "native-code":
        p["native"]["native_codes"]["KeyDelete"] = "0x80000000"
    elif change == "certificate":
        p["readback"]["signatures"][0]["signer"]["thumbprint"] = "F" * 40
    elif change == "tsa":
        p["readback"]["signatures"][0]["timestamp"]["verified"] = False
    elif change == "result-source":
        p["native"]["source"]["commit"] = "9" * 40
    elif change == "readback-source":
        p["readback"]["source"]["release_version"] = "2.4.7"
    elif change == "changed-pe":
        name = p["manifest"]["sign_targets"][0]
        signed = p["output"] / "payload" / name
        put(signed, synthetic_signature(pe(b"different unsigned contents")))
        p["readback"]["files"] = [{"path": name, **wrapper.identity(signed)}]
        p["readback"]["signatures"][0]["sha256"] = gate._sha256(signed)
    elif change == "extra-output":
        put(p["output"] / "payload" / "CostFlow.exe", pe())
    elif change == "native-denial":

        def rejected(*_args, **_kwargs):
            raise gate.PreparationError("Explicit fake native denial")

        monkeypatch.setattr(wrapper, "verify_signature", rejected)
    elif change == "verifier-cleanup":
        monkeypatch.setattr(
            wrapper, "verify_signature", lambda *_args, **_kwargs: {"verified": True}
        )
    p["native"]["readback_sha256"] = document(p["output"] / "readback.json", p["readback"])[
        "sha256"
    ]
    document(p["output"] / "result.json", p["native"])
    with pytest.raises(gate.PreparationError):
        export(p)
    assert not p["destination"].exists()


def test_admission_and_export_replay_are_refused(prepared):
    p = prepared
    admit(p)
    with pytest.raises(gate.PreparationError, match="WRAPPER_REPLAY"):
        admit(p)
    export(p)
    p["destination"] = p["destination"].with_name("replayed-receipt.json")
    with pytest.raises(gate.PreparationError, match="WRAPPER_RESULT_REPLAY"):
        export(p)
    assert not p["destination"].exists()


def test_checked_in_policy_blocks_before_reading_other_paths(tmp_path):
    policy = signer.ROOT / signer.POLICY
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(signer.ROOT / signer.MODULE),
            "approval",
            "--policy",
            str(policy),
            "--policy-sha256",
            gate._sha256(policy),
        ],
        capture_output=True,
        text=True,
        env={"PYTHONDONTWRITEBYTECODE": "1"},
        check=False,
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["reason_code"] == "WRAPPER_SIGNING_DISABLED"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "name",
    (
        "CostFlow.exe",
        "CostFlow-Setup.exe",
        "stub.exe",
        "other.dll",
        "CostFlow-Full-Setup-2.4.7.exe",
        "CostFlow-Full-Setup-2.4.6.exe",
    ),
)
def test_renamed_or_additional_targets_cannot_expand_role_scope(prepared, name):
    p = prepared
    p["manifest"]["files"][0]["path"] = name
    p["manifest"]["sign_targets"] = [name]
    with pytest.raises(gate.PreparationError, match="WRAPPER_TARGET_SCOPE"):
        signer.contract(p["policy"], p["manifest"])


def test_unfilled_source_or_fixed_producer_is_pending_even_with_flags_true():
    policy = json.loads((signer.ROOT / signer.POLICY).read_text())
    policy.update(enabled=True, signing_allowed=True, key_handoff_approved=True)
    with pytest.raises(gate.PreparationError, match="WRAPPER_SOURCE_PENDING"):
        signer.check_policy(policy)
    policy["source"] = SOURCE
    with pytest.raises(gate.PreparationError, match="WRAPPER_PRODUCER_PENDING"):
        signer.check_policy(policy)


@pytest.mark.parametrize("change", ("receipt-bytes", "extra-file"))
def test_native_verification_cannot_hide_post_check_drift(prepared, monkeypatch, change):
    p = prepared
    admit(p)

    def changed(_path, _role, _plan, *, diagnostics, **_kwargs):
        diagnostics["tree_cleanup_complete"] = True
        if change == "receipt-bytes":
            path = p["output"] / "result.json"
            path.write_bytes(path.read_bytes() + b"\n")
        else:
            put(p["output"] / "payload" / "CostFlow.exe", pe())

    monkeypatch.setattr(wrapper, "verify_signature", changed)
    with pytest.raises(gate.PreparationError):
        export(p)
    assert not p["destination"].exists()


def test_native_owner_and_private_signing_lifecycle_are_reused_byte_for_byte():
    current = (signer.ROOT / signer.ENGINE).read_text()
    baseline = subprocess.run(
        ["git", "show", "556c04b66895762975905e9d90f5737cf6294ba1:" + signer.ENGINE],
        cwd=signer.ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    pattern = r"\$namedKeyCode = @'\n(.*?)\n'@"
    assert re.search(pattern, current, re.S).group(1) == re.search(pattern, baseline, re.S).group(1)
    start, stop = "$stage = 'private-validation'", "$files = @($manifest.files"
    assert (
        current[current.index(start) : current.index(stop)]
        == baseline[baseline.index(start) : baseline.index(stop)]
    )
    assert current.index("Wrapper signing disabled") < current.index(
        "$encoded = $env:COSTFLOW_SIGNING_LEAF_PFX_B64"
    )
    capture = current.index(
        "$encoded = $env:COSTFLOW_SIGNING_LEAF_PFX_B64",
        current.index("Every public source/version"),
    )
    assert current.index("Check-Python (@('approval')") < capture
    assert current.index("$ownership.CleanupKey()") < current.index("Check-Python (@('export')")
    assert "Set-PublicChildEnvironment $start" in current
    assert "Remove-Item" not in current and "Import-PfxCertificate" not in current
