"""Synthetic archived inputs only: never fetch, execute, sign or import a key."""
import copy
import json
import os
import struct
import subprocess
import zipfile

import pytest
import yaml

from scripts import cloud_signing_input_inspection as consumer
from scripts import release_signing_preflight as gate


def unsigned_pe():
    raw = bytearray(512)
    raw[:2] = b"MZ"
    struct.pack_into("<I", raw, 60, 64)
    raw[64:68] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", raw, 68, 0x8664, 1, 0, 0, 0, 240, 2)
    struct.pack_into("<H", raw, 88, 0x20B)
    struct.pack_into("<I", raw, 88 + 108, 16)
    return bytes(raw)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    policy = json.loads((consumer.ROOT / "scripts/cloud_signing_policy.json").read_text())
    source = tmp_path / "fixture-source.zip"
    with zipfile.ZipFile(source, "w") as z:
        z.comment = consumer.SOURCE["commit"].encode()
        for name in (".python-version", "costflow/__init__.py", "CostFlow.spec",
                     "scripts/cloud_dev.py", "requirements/cloud-locks.json"):
            z.writestr(name, subprocess.check_output(["git", "show", consumer.SOURCE["commit"] + ":" + name], cwd=consumer.ROOT))
    payload = {"CostFlow.exe": unsigned_pe(), "_internal/_baked_version.txt": b"2.4.7-rc.1\n", "data.bin": b"public synthetic fixture"}
    rows = [{"path": name, "bytes": len(raw), "sha256": consumer.digest(raw)} for name, raw in sorted(payload.items())]
    main = next(r for r in rows if r["path"] == "CostFlow.exe")
    selftest = b"Synthetic retained test\nSELFTEST_OK\n"
    build = {"repository": gate.REPOSITORY, "event": "push", "workflow_commit": consumer.PRODUCER["workflow_commit"],
             "actor": "justintanghx", "run_id": str(consumer.PRODUCER["run_id"]), "run_attempt": 1,
             "python": "3.13.7", "pyinstaller": "6.11.1", "image_os": "synthetic", "image_version": "synthetic"}
    experiment = {"schema": "costflow.unsigned_product_result.v1", "passed": True, "source": consumer.SOURCE,
                  "version": "2.4.7-rc.1", "product_code_used": True, "self_test_executed": True,
                  "build": build, "payload": rows}
    experiment.update({k: False for k in ("release_qualified", "signed_qualified", "real_signing_qualified", "product_acceptance_qualified",
                                         "inno_full_setup_qualified", "installer_executed", "trust_store_changed", "key_operations_performed",
                                         "signing_allowed", "signing_intake_eligible", "production_changed")})
    identity = {"head": consumer.SOURCE["commit"], "tree": consumer.SOURCE["tree"], "dirty": False,
                "release_qualified": False, "command": "build-unsigned", "platform": "win32", "python": "3.13.7"}
    unsigned = {"schema": "costflow.unsigned_build.v1", "source": consumer.SOURCE, "release_qualified": False,
                "executable": {"name": "CostFlow.exe", "bytes": main["bytes"], "sha256": main["sha256"]},
                "self_test_sha256": consumer.digest(selftest)}
    members = {"payload/" + name: raw for name, raw in payload.items()}
    members.update({"source.zip": source.read_bytes(), "experiment.json": consumer.encoded(experiment),
                    "policy.json": consumer.encoded(policy), "evidence/identity.json": consumer.encoded(identity),
                    "evidence/unsigned-build.json": consumer.encoded(unsigned), "evidence/self-test.txt": selftest,
                    "package-metadata/[Content_Types].xml": b"<Types />"})
    outer = tmp_path / "fixture-outer.zip"

    def reframe(new_members=None):
        if new_members is not None:
            members.clear()
            members.update(new_members)
        inner = tmp_path / "fixture-inner.zip"
        with zipfile.ZipFile(inner, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name, raw in members.items():
                z.writestr(name, raw)
        with zipfile.ZipFile(outer, "w", compression=zipfile.ZIP_STORED) as z:
            z.write(inner, "unsigned-product.zip")
        monkeypatch.setitem(consumer.ARTIFACT, "bytes", outer.stat().st_size)
        monkeypatch.setitem(consumer.ARTIFACT, "sha256", gate._sha256(outer))
        monkeypatch.setitem(consumer.TRANSPORT, "bytes", inner.stat().st_size)
        monkeypatch.setitem(consumer.TRANSPORT, "sha256", gate._sha256(inner))
        monkeypatch.setitem(consumer.TRANSPORT, "members", len(members))
    reframe()
    return outer, tmp_path / "fresh-scratch", policy, members, reframe


def test_actual_shared_zip_checker_and_deterministic_internal_manifest(archive, monkeypatch):
    called = []
    original = gate.verify_packaged_tree
    def verify(*args, **kwargs):
        called.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(gate, "verify_packaged_tree", verify)
    a = consumer.inspect_archive(*archive[:3])
    b = consumer.inspect_archive(archive[0], archive[1].with_name("second-scratch"), archive[2])
    assert called == [True, True]
    assert consumer.encoded(a[0]) == consumer.encoded(b[0])
    assert a[0]["schema"] == "costflow.internal_test_signing_input.v1"
    assert a[0]["sign_targets"] == ["CostFlow.exe"] and not any(a[0]["qualification"].values())
    assert a[1]["pe"]["certificate_table_absent"] is True


@pytest.mark.parametrize("case", ["outer_hash", "inner_hash", "payload_hash", "extra", "missing", "case_alias", "traversal",
                                 "private", "source", "dirty", "build", "selftest", "qualified", "policy", "baked",
                                 "signed_pe", "wrong_machine", "not_executable", "metadata_cap", "payload_cap"])
def test_original_input_mutations_never_become_ready(archive, monkeypatch, case):
    outer, scratch, policy, members, reframe = archive
    if case == "outer_hash":
        monkeypatch.setitem(consumer.ARTIFACT, "sha256", "f" * 64)
    elif case == "inner_hash":
        monkeypatch.setitem(consumer.TRANSPORT, "sha256", "f" * 64)
    elif case == "payload_hash":
        members["payload/data.bin"] += b"mutated"
    elif case in {"extra", "case_alias", "traversal", "private"}:
        members[{"extra": "unexpected.txt", "case_alias": "payload/costflow.exe", "traversal": "../outside",
                 "private": "payload/synthetic.pfx"}[case]] = b"synthetic never a real key"
    elif case == "missing":
        members.pop("evidence/identity.json")
    elif case in {"source", "dirty"}:
        value = json.loads(members["evidence/identity.json"])
        value["head" if case == "source" else "dirty"] = "f" * 40 if case == "source" else True
        members["evidence/identity.json"] = consumer.encoded(value)
    elif case in {"build", "qualified"}:
        value = json.loads(members["experiment.json"])
        if case == "build":
            value["build"]["run_id"] = "other"
        else:
            value["product_acceptance_qualified"] = True
        members["experiment.json"] = consumer.encoded(value)
    elif case == "selftest":
        members["evidence/self-test.txt"] = b"SELFTEST_FAILED\nSELFTEST_OK\n"
    elif case == "policy":
        value = json.loads(members["policy.json"])
        value["enabled"] = True
        members["policy.json"] = consumer.encoded(value)
    elif case == "baked":
        members["payload/_internal/_baked_version.txt"] = b"other-version"
    elif case in {"signed_pe", "wrong_machine", "not_executable"}:
        raw = bytearray(members["payload/CostFlow.exe"])
        if case == "signed_pe":
            struct.pack_into("<II", raw, 88 + 112 + 32, 512, 32)
        elif case == "wrong_machine":
            struct.pack_into("<H", raw, 68, 0x14C)
        else:
            struct.pack_into("<H", raw, 86, 0x2000)
        members["payload/CostFlow.exe"] = bytes(raw)
        experiment = json.loads(members["experiment.json"])
        row = next(r for r in experiment["payload"] if r["path"] == "CostFlow.exe")
        row["sha256"] = consumer.digest(bytes(raw))
        members["experiment.json"] = consumer.encoded(experiment)
        unsigned = json.loads(members["evidence/unsigned-build.json"])
        unsigned["executable"]["sha256"] = row["sha256"]
        members["evidence/unsigned-build.json"] = consumer.encoded(unsigned)
    elif case == "metadata_cap":
        monkeypatch.setitem(consumer.LIMITS, "metadata_bytes", 2)
    else:
        monkeypatch.setitem(consumer.LIMITS, "payload_bytes", 1)
    if case not in {"outer_hash", "inner_hash", "metadata_cap", "payload_cap"}:
        reframe()
    with pytest.raises((gate.PreparationError, ValueError, KeyError)):
        consumer.inspect_archive(outer, scratch, policy)


@pytest.mark.parametrize("case", ["duplicate", "symlink", "normalized", "device"])
def test_shared_zip_path_and_type_rejection_before_member_reads(tmp_path, case):
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as z:
        name = {"duplicate": "same", "symlink": "link", "normalized": "nul_hidden", "device": "CON.txt"}[case]
        info = zipfile.ZipInfo(name)
        if case == "symlink":
            info.create_system = 3
            info.external_attr = 0o120777 << 16
        z.writestr(info, b"x")
        if case == "duplicate":
            z.writestr("same", b"y")
    if case == "normalized":
        path.write_bytes(path.read_bytes().replace(b"nul_hidden", b"nul\x00hidden"))
    with pytest.raises(ValueError):
        consumer.bounded_zip(path, 2 if case == "duplicate" else 1, 1024)


def metadata():
    run = {"id": consumer.PRODUCER["run_id"], "run_attempt": 1, "event": "push", "status": "completed",
           "conclusion": "success", "head_sha": consumer.PRODUCER["workflow_commit"], "head_branch": consumer.PRODUCER["branch"],
           "path": consumer.PRODUCER["workflow_path"], "actor": {"login": "justintanghx"}, "triggering_actor": {"login": "justintanghx"},
           "repository": {"full_name": gate.REPOSITORY, "id": 1250301815}, "head_repository": {"full_name": gate.REPOSITORY, "id": 1250301815}}
    artifact = {"id": consumer.ARTIFACT["id"], "name": consumer.ARTIFACT["name"], "size_in_bytes": consumer.ARTIFACT["bytes"],
                "digest": "sha256:" + consumer.ARTIFACT["sha256"], "expired": False,
                "workflow_run": {"id": run["id"], "head_sha": run["head_sha"], "head_branch": run["head_branch"],
                                 "repository_id": 1250301815, "head_repository_id": 1250301815}}
    source = {"sha": consumer.SOURCE["commit"], "tree": {"sha": consumer.SOURCE["tree"]}}
    return run, artifact, source


def test_fixed_api_provenance():
    consumer.verify_provenance(*metadata())


@pytest.mark.parametrize("case", ["run", "attempt", "event", "actor", "repo", "expired", "artifact", "digest", "head", "tree"])
def test_api_identity_drift_blocks_download(case):
    run, artifact, source = metadata()
    if case in {"run", "attempt", "event"}:
        run[{"run": "id", "attempt": "run_attempt", "event": "event"}[case]] = {"run": 42, "attempt": 2, "event": "pull_request"}[case]
    elif case == "actor":
        run["actor"]["login"] = "other"
    elif case == "repo":
        run["head_repository"]["id"] = 42
    elif case in {"expired", "artifact", "digest"}:
        artifact[{"expired": "expired", "artifact": "id", "digest": "digest"}[case]] = {"expired": True, "artifact": 42, "digest": "sha256:" + "f" * 64}[case]
    elif case == "head":
        artifact["workflow_run"]["head_sha"] = "f" * 40
    else:
        source["tree"]["sha"] = "f" * 40
    with pytest.raises(gate.PreparationError):
        consumer.verify_provenance(run, artifact, source)


@pytest.fixture
def allocation(tmp_path, monkeypatch):
    disabled = {"enabled": False, "implementation": {"commit": "a" * 40, "tree": "b" * 40},
                "files": {"scripts/cloud_signing_policy.json": gate._sha256(consumer.ROOT / "scripts/cloud_signing_policy.json")},
                "zero_spend": {"approved": False, "evidence_sha256": ""}, "limits": copy.deepcopy(consumer.LIMITS)}
    monkeypatch.setattr(consumer, "packet", lambda root: copy.deepcopy(disabled))
    monkeypatch.setattr(consumer.sys, "platform", "win32")
    approval = copy.deepcopy(disabled)
    approval.update(enabled=True, zero_spend={"approved": True, "evidence_sha256": "d" * 64})
    event = tmp_path / "event.json"
    event.write_bytes(consumer.encoded({"created": True, "deleted": False, "forced": False, "before": "0" * 40,
                                       "after": "c" * 40, "ref": consumer.REF}))
    context = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": gate.REPOSITORY, "GITHUB_EVENT_NAME": "push",
               "GITHUB_REF": consumer.REF, "GITHUB_JOB": "input_inspection", "GITHUB_ACTOR": "justintanghx",
               "GITHUB_TRIGGERING_ACTOR": "justintanghx", "GITHUB_RUN_ATTEMPT": "1", "RUNNER_OS": "Windows",
               "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_SHA": "c" * 40, "GITHUB_WORKFLOW_SHA": "c" * 40,
               "GITHUB_EVENT_PATH": str(event), "GITHUB_RUN_ID": "123", "FROZEN_IMPLEMENTATION_SHA": "a" * 40,
               "FROZEN_IMPLEMENTATION_TREE": "b" * 40}
    history = {"total_count": 1, "workflow_runs": [{"id": 123, "run_attempt": 1, "event": "push", "head_sha": "c" * 40,
               "head_branch": consumer.REF.removeprefix("refs/heads/"), "path": consumer.WORKFLOW,
               "actor": {"login": "justintanghx"}, "triggering_actor": {"login": "justintanghx"}}]}
    return approval, context, history, event


def test_exact_allocation_is_only_no_key_inspection(allocation):
    consumer.verify_allocation(*allocation[:3])


@pytest.mark.parametrize("case", ["disabled", "spend", "limit", "extra", "actor", "attempt", "ref", "checkout",
                                 "workflow", "consumed", "rerun", "created", "forced", "before"])
def test_repeated_or_widened_inspection_allocation_is_rejected(allocation, case):
    approval, context, history, event_path = allocation
    if case == "disabled":
        approval["enabled"] = False
    elif case == "spend":
        approval["zero_spend"]["approved"] = False
    elif case == "limit":
        approval["limits"]["max_runs"] = 2
    elif case == "extra":
        approval["key"] = True
    elif case in {"actor", "attempt", "ref", "checkout", "workflow"}:
        context[{"actor": "GITHUB_ACTOR", "attempt": "GITHUB_RUN_ATTEMPT", "ref": "GITHUB_REF",
                 "checkout": "FROZEN_IMPLEMENTATION_TREE", "workflow": "GITHUB_WORKFLOW_SHA"}[case]] = "other"
    elif case == "consumed":
        history["total_count"] = 2
    elif case == "rerun":
        history["workflow_runs"][0]["run_attempt"] = 2
    else:
        event = json.loads(event_path.read_text())
        event[case] = {"created": False, "forced": True, "before": "f" * 40}[case]
        event_path.write_bytes(consumer.encoded(event))
    with pytest.raises(gate.PreparationError):
        consumer.verify_allocation(approval, context, history)


def sdk():
    return {"schema": "costflow.signing_sdk_observation.v1", "path": consumer.SDK_PATH, "bytes": 10,
            "sha256_before": "a" * 64, "sha256_after": "a" * 64, "status": "Valid", "signature_type": "Catalog",
            "subject": "CN=Microsoft Windows, O=Microsoft Corporation, C=US", "issuer": "public synthetic issuer",
            "thumbprint": "A" * 40, "certificate_sha256": "b" * 64, "code_signing_eku": True,
            "file_version": "10.0.26100.1", "product_version": "10.0.26100.1", "machine": "x64",
            "image_os": "win25", "image_version": "synthetic-observation"}


def test_sdk_observation_preserves_catalog_type_without_claiming_execution():
    assert consumer.verify_sdk(sdk())["signature_type"] == "Catalog"


@pytest.mark.parametrize("case", ["hash", "status", "publisher", "suffix_publisher", "eku", "path", "version", "machine", "signature", "extra"])
def test_sdk_vendor_hash_and_version_drift_is_rejected(case):
    value = sdk()
    key, change = {"hash": ("sha256_after", "c" * 64), "status": ("status", "NotTrusted"),
                   "publisher": ("subject", "CN=untrusted"), "suffix_publisher": ("subject", "O=Microsoft Corporation-Untrusted"),
                   "eku": ("code_signing_eku", False), "path": ("path", "other.exe"),
                   "version": ("file_version", "other"), "machine": ("machine", "x86"),
                   "signature": ("signature_type", "None"), "extra": ("key", "forbidden")}[case]
    value[key] = change
    with pytest.raises(gate.PreparationError):
        consumer.verify_sdk(value)


def test_workflow_is_inert_and_official_download_hard_fails_raw_hash():
    value = yaml.safe_load((consumer.ROOT / consumer.WORKFLOW).read_text())
    branch = consumer.REF.removeprefix("refs/heads/")
    assert value["on"] == {"push": {"branches": [branch]}}
    scaffold = json.loads((consumer.ROOT / "scripts/cloud_signing_input_inspection_approval.json").read_bytes())
    assert scaffold["activation"] == {"ref": consumer.REF, "workflow_path": consumer.WORKFLOW}
    assert scaffold["enabled"] is False and scaffold["zero_spend"]["approved"] is False
    assert value["permissions"] == {"contents": "read", "actions": "read"}
    job = value["jobs"]["input_inspection"]
    assert job["if"].startswith("false &&") and job["runs-on"] == "windows-2025" and job["timeout-minutes"] == 10
    assert "github.ref == '" + consumer.REF + "'" in job["if"]
    api = next(s["run"] for s in job["steps"] if "Read exact producer" in s.get("name", ""))
    assert "branch=" + branch.replace("/", "%2F") + "&per_page=2" in api
    assert all(v == "" for k, v in job["env"].items() if k.startswith("FROZEN_"))
    download = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/download-artifact@"))
    assert download["uses"] == "actions/download-artifact@3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c"
    assert download["with"]["skip-decompress"] is True and download["with"]["digest-mismatch"] == "error"
    upload = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert upload["with"]["retention-days"] == 1 and "receipt" in upload["with"]["name"]
    authorization = next(s for s in job["steps"] if s.get("with", {}).get("path") == "authorization")
    assert set(authorization["with"]["sparse-checkout"].splitlines()) == {
        ".gitattributes", "scripts/cloud_signing_input_inspection_approval.json"}
    preflight = next(s["run"] for s in job["steps"] if " preflight " in s.get("run", ""))
    assert '--receipt "$env:RUNNER_TEMP/costflow-input-receipt.json"' in preflight
    text = json.dumps(value)
    assert "secrets." not in text and "build-unsigned" not in text and "release.ps1" not in text


@pytest.mark.parametrize("mode", ["false", "true"])
def test_pinned_consumer_bytes_survive_actual_git_checkout_modes(tmp_path, mode):
    index = tmp_path / "synthetic-index"
    index.mkdir()
    names = [".gitattributes", "scripts/cloud_signing_input_inspection_approval.json", *sorted(consumer.FILES)]
    for name in names:
        target = index / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((consumer.ROOT / name).read_bytes())
    subprocess.run(["git", "init", "--quiet", str(index)], check=True, capture_output=True, timeout=10)
    subprocess.run(["git", "-C", str(index), "-c", "core.autocrlf=false", "add", "--", *names],
                   check=True, capture_output=True, timeout=10)
    checkout = tmp_path / "synthetic-checkout"
    checkout.mkdir()
    subprocess.run(["git", "-C", str(index), "-c", "core.autocrlf=" + mode, "checkout-index", "--all",
                    "--prefix=" + str(checkout) + "/"], check=True, capture_output=True, timeout=10)
    for name in names[1:]:
        raw = (checkout / name).read_bytes()
        assert raw == (consumer.ROOT / name).read_bytes(), name
        assert b"\r\n" not in raw, name


@pytest.mark.parametrize("failure", [False, True])
def test_preflight_failure_receipt_preserves_raw_hash_refusal(allocation, monkeypatch, tmp_path, failure):
    approval, context, history, _ = allocation
    for key, value in context.items():
        monkeypatch.setenv(key, value)
    api = tmp_path / "api"
    api.mkdir()
    for name, value in zip(("run", "artifact", "source", "history"), (*metadata(), history), strict=True):
        (api / (name + ".json")).write_bytes(consumer.encoded(value))
    approved_raw = (json.dumps(approval, indent=2) + "\n").encode()
    approval_path = tmp_path / "approved.json"
    approval_path.write_bytes(approved_raw.replace(b"\n", b"\r\n") if failure else approved_raw)
    receipt = tmp_path / "preflight-result.json"
    code = consumer.main(["preflight", "--approval", str(approval_path),
                          "--approval-sha256", consumer.digest(approved_raw), "--api-root", str(api),
                          "--receipt", str(receipt)])
    assert code == int(failure)
    if failure:
        value = json.loads(receipt.read_bytes())
        assert value["passed"] is False and value["internal_input_inspection_ready"] is False
        assert value["failure_code"] == "JSON_SHA256_MISMATCH"
        assert not any(value[k] for k in consumer.FALSE)
        assert receipt.stat().st_size < 65536
    else:
        # Only inspect writes a successful receipt; preflight cannot block it by creating a file.
        assert not receipt.exists()


def test_sdk_script_parses_and_refuses_non_windows_before_any_observation(tmp_path):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH")
    if not pwsh:
        pytest.fail("Retained PowerShell parser required for SDK inspection verification")
    result = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-File", str(consumer.ROOT / "scripts/Measure-CostFlowSigningSdk.ps1"),
                             "-Output", str(tmp_path / "sdk.json")], text=True, capture_output=True, timeout=20)
    assert result.returncode != 0 and "SDK_OBSERVATION_REJECTED_NO_KEY_OPERATIONS" in result.stderr
    assert not (tmp_path / "sdk.json").exists()


def test_receipt_is_bounded_and_cannot_overwrite(tmp_path):
    p = tmp_path / "receipt.json"
    consumer.write_receipt(p, {"passed": False, **consumer.FALSE})
    assert not any(json.loads(p.read_text())[k] for k in consumer.FALSE)
    with pytest.raises(FileExistsError):
        consumer.write_receipt(p, {})
    with pytest.raises(gate.PreparationError):
        consumer.write_receipt(tmp_path / "too-big.json", {"large": "x" * consumer.LIMITS["receipt_bytes"]})


@pytest.mark.parametrize("failure", [False, True])
def test_actual_cli_emits_small_receipt_without_qualifying_signing(archive, allocation, monkeypatch, tmp_path, failure):
    approval, context, history, _ = allocation
    for key, value in context.items():
        monkeypatch.setenv(key, value)
    api = tmp_path / "api"
    api.mkdir()
    for name, value in zip(("run", "artifact", "source", "history"), (*metadata(), history), strict=True):
        (api / (name + ".json")).write_bytes(consumer.encoded(value))
    approval_path = tmp_path / "approved.json"
    approval_path.write_bytes(consumer.encoded(approval))
    sdk_path = tmp_path / "sdk.json"
    sdk_path.write_bytes(consumer.encoded(sdk()))
    receipt = tmp_path / "result.json"
    if failure:
        monkeypatch.setitem(consumer.ARTIFACT, "sha256", "f" * 64)
        value = metadata()[1]
        (api / "artifact.json").write_bytes(consumer.encoded(value))
    code = consumer.main(["inspect", "--approval", str(approval_path), "--approval-sha256", gate._sha256(approval_path),
                          "--api-root", str(api), "--outer", str(archive[0]), "--scratch", str(archive[1]),
                          "--sdk", str(sdk_path), "--receipt", str(receipt)])
    assert code == int(failure)
    value = json.loads(receipt.read_bytes())
    assert value["passed"] is (not failure) and value["internal_input_inspection_ready"] is (not failure)
    assert not any(value[k] for k in consumer.FALSE)
    assert receipt.stat().st_size < 65536
    if not failure:
        raw = (archive[1] / "internal-input.json").read_bytes()
        assert value["internal_manifest_sha256"] == consumer.digest(raw)
        assert value["sign_targets"][0]["path"] == "CostFlow.exe"
