"""Actual Git/archive/ZIP/intake formats with inert PE and authenticated-API mocks.

No cloud, product process, tool download, signing key or trust mutation. Native
build and real GitHub PR/job/artifact compatibility remain separate acceptance.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
import os
import struct
import subprocess
import sys
import venv
import zipfile
from pathlib import Path, PureWindowsPath

import pytest
import yaml

from scripts import cloud_dev, cloud_unsigned_product
from scripts import release_signing_preflight as gate
from scripts.fixed_signing_runtime import release_signing_preflight as fixed_gate
from scripts.generic_producer import producer as p

ROOT = Path(__file__).resolve().parents[1]
BASE = json.loads((ROOT / "scripts/cloud_signing_policy.json").read_bytes())
BATCH = "6" * 64
CODE = "c" * 40
REJECTED = (p.ProducerError, gate.PreparationError, fixed_gate.PreparationError)


def blob(path, raw):
    return {"path": path, "type": "file", "encoding": "base64", "size": len(raw),
            "sha": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
            "content": base64.b64encode(raw).decode()}


def git(root, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "CostFlow offline fixture",
           "GIT_COMMITTER_NAME": "CostFlow offline fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_EMAIL": "fixture@example.invalid", "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "false"}
    return subprocess.check_output(["git", "-C", str(root), *args], env=env, stderr=subprocess.DEVNULL, timeout=30).decode().strip()


def run(commit, identity=100, event="workflow_dispatch", branch=p.REF, path=p.WORKFLOW):
    return {"id": identity, "run_attempt": 1, "event": event, "head_sha": commit,
            "head_commit": {"id": commit}, "head_branch": branch, "path": path,
            "status": "completed", "conclusion": "success", "pull_requests": [],
            "repository": {"full_name": p.REPOSITORY, "fork": False},
            "head_repository": {"full_name": p.REPOSITORY, "fork": False},
            "actor": {"login": p.OWNER}, "triggering_actor": {"login": p.OWNER}}


def pe():
    raw = bytearray(328)
    raw[:2] = b"MZ"
    struct.pack_into("<I", raw, 60, 64)
    raw[64:68] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", raw, 68, 0x8664, 1, 0, 0, 0, 240, 2)
    struct.pack_into("<H", raw, 88, 0x20B)
    struct.pack_into("<I", raw, 196, 16)
    return bytes(raw)


@pytest.fixture
def product(tmp_path):
    root = tmp_path / "product"
    root.mkdir()
    files = {name: (ROOT / name).read_bytes() for name in p.SOURCE_PATHS | p.LOCK_PATHS}
    files["costflow/__init__.py"] = b'__version__ = "2.4.8-rc.1"\n'
    for name in ("CostFlow.spec", "scripts/cloud_dev.py"):
        files[name] = b"raise AssertionError('candidate recipe must never execute in signer')\n"
    for name, raw in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    git(root, "init")
    git(root, "add", ".")
    git(root, "commit", "-m", "Inert current-source archive fixture")
    source, tree = git(root, "rev-parse", "HEAD"), git(root, "rev-parse", "HEAD^{tree}")
    ci = run(source, 300, "push", "main", p.CI)
    jobs = {"attempt": 1, "total_count": len(p.CI_RULE["required_job_names"]), "jobs": [{"id": 301 + n, "run_id": 300,
            "run_attempt": 1, "head_sha": source, "name": name, "status": "completed", "conclusion": "success"}
            for n, name in enumerate(p.CI_RULE["required_job_names"])]}
    # Product CI is authenticated data, separate from this control checkout's CI.
    ci_bytes = (ROOT / "tests/fixtures/generic-product-retained-ci.yml").read_bytes()
    assert p.sha(ci_bytes) == p.CI_RULE["workflow_sha256"]
    proof = {"schema": "costflow.fixed_source_proof.v1", "source_commit": {"sha": source, "tree": {"sha": tree}},
             "source_files": [blob(name, files[name]) for name in sorted(p.SOURCE_PATHS)],
             "producer_workflow": blob(p.WORKFLOW, (ROOT / p.WORKFLOW).read_bytes()),
             "required_ci": [{"workflow_path": p.CI, "runs": [{"run": ci, "workflow": blob(p.CI, ci_bytes),
                 "jobs": jobs, "pull_request": None}]}]}
    locks = [blob(name, files[name]) for name in sorted(p.LOCK_PATHS)]
    profile = p.source_profile(proof, locks, BASE, source)
    binding = {"profile": profile, "source_proof": proof, "lock_files": locks}
    return root, files, proof, locks, binding


def as_pr(proof):
    item = proof["required_ci"][0]["runs"][0]
    branch, source = "cloud/generic-product/inert", proof["source_commit"]["sha"]
    item["run"].update(event="pull_request", head_branch=branch,
                      pull_requests=[{"number": 37, "head": {"ref": branch, "sha": source},
                                      "base": {"ref": "main", "sha": "d" * 40}}])
    item["pull_request"] = {"number": 37, "state": "open", "merged": False, "user": {"login": p.OWNER},
                            "head": {"ref": branch, "sha": source, "repo": {"full_name": p.REPOSITORY, "fork": False}},
                            "base": {"ref": "main", "sha": "d" * 40, "repo": {"full_name": p.REPOSITORY, "fork": False}}}
    return proof


def test_installation_workflow_and_policy_have_only_fixed_read_scope():
    policy = p.load(ROOT / p.POLICY_PATH)
    expected = p.policy_template()
    assert policy == expected
    assert policy["enabled"] is False and not any(policy["authorizations"].values())
    p.check_policy(policy)
    p.verify_control_files(policy)
    registered = (ROOT / p.WORKFLOW).read_bytes()
    assert p.sha(registered) == "d3e98d7592a27397dc5303389e64e64a2fed9ad5924055cf66356dc6b232ecf7"
    prepared = (ROOT / "docs/generic-producer/registration-v7.prepared.yml").read_bytes()
    assert registered.count(b"costflow-unsigned-generic-v6") == 2
    assert prepared == registered.replace(b"costflow-unsigned-generic-v6", p.REF.encode())
    workflow = yaml.safe_load(prepared)
    assert list(workflow["on"]) == ["workflow_dispatch"]
    assert set(workflow["on"]["workflow_dispatch"]["inputs"]) == {"source_commit", "authorization_batch"}
    assert workflow["permissions"] == {"contents": "read", "actions": "read", "pull-requests": "read"}
    job = workflow["jobs"]["unsigned_product"]
    assert not job["if"].strip().startswith("false &&")
    assert "github.ref == 'refs/tags/" + p.REF + "'" in job["if"]
    assert job["timeout-minutes"] == 40 and job["runs-on"] == "windows-2025"
    assert job["env"]["GIT_CONFIG_KEY_0"] == "core.autocrlf" and job["env"]["GIT_CONFIG_VALUE_0"] == "false"
    uploads = [step for step in job["steps"] if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 2
    assert [step["with"]["name"] for step in uploads] == [p.ARTIFACT, p.HANDOFF_ARTIFACT]
    assert all(step["with"]["retention-days"] == 1 and step["with"]["overwrite"] is False
               and step["with"]["compression-level"] == 0 for step in uploads)
    steps = job["steps"]
    assert steps.index(uploads[0]) < next(n for n, step in enumerate(steps) if step.get("id") == "readback") < steps.index(uploads[1])
    assert "handoff-readback" in steps[-1]["run"] and steps[-1]["timeout-minutes"] == 3
    for step in job["steps"]:
        if "uses" in step:
            assert len(step["uses"].split("@")[1]) == 40
    assert "secrets." not in prepared.decode()
    assert set(job["outputs"]) == {"source_commit", "build_run_id", "artifact_id", "artifact_sha256", "manifest_sha256", "inventory_sha256"}


@pytest.mark.parametrize("phase", ["inspect", "readback", "handoff-readback"])
def test_disabled_cli_stops_before_token_or_network(tmp_path, phase):
    # Test the disabled template explicitly, independent of owner installation.
    trusted = tmp_path / "trusted/scripts/generic_producer"
    trusted.mkdir(parents=True)
    (trusted / "producer.py").write_bytes((ROOT / "scripts/generic_producer/producer.py").read_bytes())
    (trusted / "policy.json").write_bytes(p.encoded(p.policy_template()))
    state = tmp_path / "state.json"
    result = subprocess.run([sys.executable, "-I", "-B", str(trusted / "producer.py"),
                             phase, "--state", str(state)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 2 and not state.exists()
    public = json.loads(result.stdout)
    assert public["reason_code"] == "GENERIC_EXECUTION_DISABLED" and not public["real_private_values_used"]
    assert result.stderr == ""


@pytest.mark.parametrize("change", ["limit_bool", "missing_code", "missing_authorization", "ci_hash", "owner", "workflow", "ref"])
def test_policy_drift_is_rejected(change):
    value = p.policy_template()
    if change == "limit_bool":
        value["limits"] = {**value["limits"], "max_incremental_usd": False}
    elif change == "missing_code":
        del value["code_files"]["scripts/cloud_dev.py"]
    elif change == "missing_authorization":
        del value["authorizations"]["entry_installation"]
    elif change == "ci_hash":
        value["required_ci"] = {**value["required_ci"], "workflow_sha256": "f" * 64}
    else:
        value[{"owner": "owner", "workflow": "workflow_path", "ref": "ref"}[change]] = "changed"
    with pytest.raises(p.ProducerError):
        p.check_policy(value)


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_current_product_profiles_use_only_authenticated_data(product, event):
    root, files, proof, locks, binding = product
    if event == "pull_request":
        proof = as_pr(copy.deepcopy(proof))
    derived = p.source_profile(proof, locks, BASE, proof["source_commit"]["sha"])
    p.verify_product_checkout(root, {**binding, "source_proof": proof})
    assert derived["source"]["release_version"] == "2.4.8-rc.1"
    assert derived["source"]["tree"] == git(root, "rev-parse", "HEAD^{tree}")
    assert derived["signer"] == BASE["signer"] and derived["timestamp"] == BASE["timestamp"]
    assert derived["recipe_sha256"] == {name: p.sha(files[name]) for name in ("CostFlow.spec", "scripts/cloud_dev.py")}


@pytest.mark.parametrize("change", ["wrong_sha", "blob", "missing_ci", "newest_failed", "fork", "actor", "attempt", "job", "job_sha", "workflow", "lock_bytes", "lock_set", "recipe_blob", "python"])
def test_source_ci_lock_recipe_tampering_is_rejected(product, change):
    _, _, proof, locks, _ = product
    proof, locks = copy.deepcopy(proof), copy.deepcopy(locks)
    item = proof["required_ci"][0]["runs"][0]
    if change == "wrong_sha":
        proof["source_commit"]["sha"] = "a" * 40
    elif change == "blob":
        proof["source_files"][0]["sha"] = "e" * 40
    elif change == "missing_ci":
        proof["required_ci"] = []
    elif change == "newest_failed":
        item["run"]["conclusion"] = "failure"
    elif change == "fork":
        item["run"]["head_repository"]["fork"] = True
    elif change == "actor":
        item["run"]["actor"]["login"] = "another-owner"
    elif change == "attempt":
        item["run"]["run_attempt"] = 2
    elif change == "job":
        item["jobs"]["jobs"][0]["conclusion"] = "skipped"
    elif change == "job_sha":
        item["jobs"]["jobs"][0]["head_sha"] = "a" * 40
    elif change == "workflow":
        item["workflow"] = blob(p.CI, b"changed CI definition")
    elif change == "lock_bytes":
        locks[0] = blob(locks[0]["path"], b"changed dependency bytes")
    elif change == "lock_set":
        locks.pop()
    elif change == "recipe_blob":
        next(file for file in proof["source_files"] if file["path"] == "CostFlow.spec")["size"] += 1
    else:
        proof["source_files"] = [blob(file["path"], b"3.14.0") if file["path"] == ".python-version" else file for file in proof["source_files"]]
    with pytest.raises(REJECTED):
        p.source_profile(proof, locks, BASE, product[4]["profile"]["source"]["commit"])


@pytest.mark.parametrize("change", ["push_prefix", "pr_main", "base", "closed", "merged", "head", "fork", "owner", "summary", "number_bool"])
def test_event_sensitive_real_ci_route(product, change):
    proof = as_pr(copy.deepcopy(product[2]))
    item = proof["required_ci"][0]["runs"][0]
    if change == "push_prefix":
        item["run"]["event"] = "push"
        item["pull_request"] = None
    elif change == "pr_main":
        item["run"]["head_branch"] = "main"
    elif change == "base":
        item["pull_request"]["base"]["ref"] = "cloud/other"
    elif change == "closed":
        item["pull_request"]["state"] = "closed"
    elif change == "merged":
        item["pull_request"]["merged"] = True
    elif change == "head":
        item["pull_request"]["head"]["sha"] = "f" * 40
    elif change == "fork":
        item["pull_request"]["head"]["repo"]["fork"] = True
    elif change == "owner":
        item["pull_request"]["user"]["login"] = "other"
    elif change == "summary":
        item["run"]["pull_requests"][0]["head"]["ref"] = "cloud/generic-product/other"
    else:
        item["pull_request"]["number"] = True
    with pytest.raises(REJECTED):
        p.source_profile(proof, product[3], BASE, proof["source_commit"]["sha"])


def test_reused_product_context_restores_every_binding_even_on_failure(product, monkeypatch):
    root, _, _, _, binding = product
    saved = (cloud_dev.ROOT, cloud_dev.LOCK, cloud_dev.prepare_signing_policy,
             cloud_unsigned_product.ROOT, cloud_unsigned_product.VERSION, cloud_unsigned_product.verify_packet,
             cloud_unsigned_product.mechanics.LOCK_NAME, cloud_unsigned_product.LIMITS, Path.cwd(), sys.argv[:])
    monkeypatch.setenv("GITHUB_TOKEN", "inert-mock-only")
    rechecks = []
    with pytest.raises(RuntimeError, match="inert sentinel"):
        with p.product_context(root, binding, lambda: rechecks.append(True)) as (dev, legacy):
            assert dev is cloud_dev and legacy is cloud_unsigned_product
            assert "GITHUB_TOKEN" not in os.environ
            assert legacy.VERSION == "2.4.8-rc.1" and dev.ROOT == root
            assert Path(legacy.mechanics.LOCK_NAME) == ROOT / "scripts/cloud_velopack_tool_lock.json"
            assert dev.prepare_signing_policy(binding["profile"]["source"]["commit"], binding["profile"]["source"]["tree"]) == binding["profile"]
            with pytest.raises(p.ProducerError, match="POLICY_SOURCE"):
                dev.prepare_signing_policy("a" * 40, "b" * 40)
            legacy.verify_packet({}, {})
            raise RuntimeError("inert sentinel")
    assert rechecks == [True] and os.environ["GITHUB_TOKEN"] == "inert-mock-only"
    assert saved == (cloud_dev.ROOT, cloud_dev.LOCK, cloud_dev.prepare_signing_policy,
                     cloud_unsigned_product.ROOT, cloud_unsigned_product.VERSION, cloud_unsigned_product.verify_packet,
                     cloud_unsigned_product.mechanics.LOCK_NAME, cloud_unsigned_product.LIMITS, Path.cwd(), sys.argv[:])


@pytest.fixture
def transport(product, tmp_path):
    root, _, _, _, binding = product
    output = tmp_path / "product-output"
    public, payload = output / "public", tmp_path / "payload"
    public.mkdir(parents=True)
    payload.mkdir()
    # Inert bytes with Windows PyInstaller destination spellings: mixed case,
    # Pythonwin from CostFlow.spec, and Qt/base_library names from the build.
    files = {"CostFlow.exe": pe(), "icons/logo@2x.png": b"inert resource", "_internal/py.typed": b"",
             "_internal/base_library.zip": b"public inert library archive resource",
             "_internal/python313.dll": pe(), "_internal/VCRUNTIME140.dll": pe(),
             "_internal/Pythonwin/win32ui.pyd": pe(), "_internal/PyQt6/QtCore.pyd": pe(),
             "_internal/PyQt6/QtWidgets.pyd": pe(), "_internal/PyQt6/Qt6/bin/Qt6Core.dll": pe(),
             "_internal/PyQt6/Qt6/plugins/platforms/qwindows.dll": pe()}
    for name, raw in files.items():
        path = payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    rows = gate.inventory_rows(payload)
    archive = output / "source.zip"
    git(root, "archive", "--format=zip", "--output", str(archive), "HEAD")
    selftest = b"SELFTEST_OK\n"
    metadata = {"experiment.json": p.encoded({"passed": True, "synthetic_fixture": True}),
                "policy.json": p.encoded(binding["profile"]),
                "evidence/identity.json": p.encoded({"head": binding["profile"]["source"]["commit"],
                    "tree": binding["profile"]["source"]["tree"], "dirty": False, "command": "build-unsigned", "python": "3.13.7"}),
                "evidence/unsigned-build.json": p.encoded({"schema": "costflow.unsigned_build.v1",
                    "source": {key: binding["profile"]["source"][key] for key in ("commit", "tree")},
                    "release_qualified": False, "executable": {"name": "CostFlow.exe", "bytes": len(pe()), "sha256": p.sha(pe())},
                    "self_test_sha256": p.sha(selftest)}),
                "evidence/self-test.txt": selftest, "package-metadata/[Content_Types].xml": b"<Types/>"}
    inner = public / "unsigned-product.zip"
    original = cloud_unsigned_product.make_transport(inner, payload, archive, metadata, rows)
    measurement = p.measure_transport(inner, binding["profile"], rows)
    assert original["sha256"] == measurement["inner_transport_sha256"]
    outer = tmp_path / "original-github-artifact.zip"
    with zipfile.ZipFile(outer, "w", compression=zipfile.ZIP_STORED) as z:
        z.write(inner, "unsigned-product.zip")
    current = run(CODE)
    request = {"source_commit": binding["profile"]["source"]["commit"], "authorization_batch": BATCH}
    uploaded = {"artifact_id": "200", "artifact_sha256": gate._sha256(outer)}
    artifact = {"id": 200, "name": p.ARTIFACT, "expired": False, "size_in_bytes": outer.stat().st_size,
                "digest": "sha256:" + uploaded["artifact_sha256"],
                "workflow_run": {"id": 100, "head_sha": CODE, "head_branch": p.REF}}
    collection = {"pages_complete": True, "total_count": 1, "artifacts": [artifact]}
    handoff = p.verify_artifact_readback(collection, uploaded, measurement, request, current)
    return output, outer, measurement, handoff, artifact, current, product


def test_actual_format_transport_reaches_fixed_intake_without_candidate_execution(transport, tmp_path, monkeypatch):
    output, outer, measurement, handoff, artifact, current, product = transport
    from scripts import cloud_fixed_signing as fixed
    from scripts import cloud_fixed_signing_runtime as runtime
    from scripts.fixed_signing_runtime import intake_contract
    from scripts.fixed_signing_runtime import source_contract as contract
    monkeypatch.setattr(runtime, "source_contract", contract)
    monkeypatch.setattr(runtime, "fixed", fixed)
    policy = json.loads((ROOT / "scripts/cloud_fixed_signing_policy.json").read_bytes())
    policy["producer_policy"] = {"workflow_path": p.WORKFLOW, "workflow_sha256": p.sha((ROOT / p.WORKFLOW).read_bytes()),
        "code_commit": CODE, "branches": [p.REF], "branch_prefixes": [], "events": ["workflow_dispatch"],
        "actors": [p.OWNER], "artifact_name": p.ARTIFACT}
    policy["required_ci"] = [p.CI_RULE]
    request = {key: handoff[key] for key in fixed.FIELDS}
    proof = product[2]
    profile = runtime.derived_profile(request, policy, current, proof, {})
    assert profile == product[4]["profile"]
    scratch = tmp_path / "fixed-intake"
    manifest = runtime.reconstruct(request, policy, current, artifact, outer, scratch, intake_contract, proof, {})
    assert manifest["source"]["commit"] != manifest["producer"]["workflow_commit"]
    assert manifest["source"] == product[4]["profile"]["source"]
    assert manifest["files"] == measurement["manifest"]["files"]
    assert runtime.verify_input(profile, manifest, scratch / "payload", scratch / "source.zip", request)["internal_input_consistent"] is True
    assert (output / "public/unsigned-product.zip").is_file()
    assert not manifest["qualification"]["signing_qualified"]


@pytest.mark.parametrize("change", ["extra_artifact", "expired", "outer_cap", "inner_as_outer", "wrong_run", "fork_sha", "name", "upload_digest", "incomplete"])
def test_original_artifact_readback_rejects_tampering(transport, change):
    _, _, measurement, handoff, artifact, current, _ = transport
    collection = {"pages_complete": True, "total_count": 1, "artifacts": [copy.deepcopy(artifact)]}
    uploaded = {"artifact_id": handoff["artifact_id"], "artifact_sha256": handoff["artifact_sha256"]}
    selected = collection["artifacts"][0]
    if change == "extra_artifact":
        collection["total_count"] = 2
        collection["artifacts"].append({"id": 201})
    elif change == "expired":
        selected["expired"] = True
    elif change == "outer_cap":
        selected["size_in_bytes"] = p.LIMITS["transport_bytes"] + 1
    elif change == "inner_as_outer":
        uploaded["artifact_sha256"] = measurement["inner_transport_sha256"]
    elif change == "wrong_run":
        selected["workflow_run"]["id"] = 101
    elif change == "fork_sha":
        selected["workflow_run"]["head_sha"] = handoff["source_commit"]
    elif change == "name":
        selected["name"] = "other"
    elif change == "upload_digest":
        selected["digest"] = "sha256:" + "f" * 64
    else:
        collection["pages_complete"] = False
    with pytest.raises(p.ProducerError):
        p.verify_artifact_readback(collection, uploaded, measurement,
                                  {"source_commit": handoff["source_commit"], "authorization_batch": BATCH}, current)


def companion_artifact(path, current):
    return {"id": 201, "name": p.HANDOFF_ARTIFACT, "expired": False,
            "size_in_bytes": path.stat().st_size, "digest": "sha256:" + gate._sha256(path),
            "workflow_run": {"id": current["id"], "head_sha": current["head_sha"],
                             "head_branch": current["head_branch"]}}


def test_serial_cli_delivers_exact_request_and_complete_fixed_inventory(transport, tmp_path, monkeypatch, capsys):
    output, outer, measurement, handoff, artifact, current, product = transport
    source, _, _, _, binding = product
    state = tmp_path / "state.json"
    p.write_new(state, binding)
    p.write_new(output / "measurement.json", measurement)
    original_bytes = (outer.read_bytes(), (output / "public/unsigned-product.zip").read_bytes())
    artifacts = [artifact]
    observations = []

    class ActualLocalApiFixture:
        def __init__(self, token):
            assert token == "fixture-only-never-published"

        def get(self, path):
            assert path == "actions/runs/100"
            return copy.deepcopy(current)

        def collection(self, path, name):
            assert path == "actions/runs/100/artifacts" and name == "artifacts"
            observations.append(len(artifacts))
            return {"pages_complete": True, "total_count": len(artifacts),
                    "artifacts": copy.deepcopy(artifacts)}

    policy = p.policy_template()
    policy.update(enabled=True, authorizations=dict.fromkeys(p.AUTHORIZATIONS, True))
    load = p.load
    monkeypatch.setattr(p, "load", lambda path, **kw: policy if path == ROOT / p.POLICY_PATH else load(path, **kw))
    monkeypatch.setattr(p, "Reader", ActualLocalApiFixture)
    monkeypatch.setattr(p, "authenticate", lambda *a, **kw: copy.deepcopy(binding))
    for key, value in {"PRODUCT_SOURCE_COMMIT": handoff["source_commit"],
                       "PRODUCT_AUTHORIZATION_BATCH": BATCH, "GITHUB_RUN_ID": "100",
                       "GITHUB_TOKEN": "fixture-only-never-published",
                       "UPLOADED_ARTIFACT_ID": handoff["artifact_id"],
                       "UPLOADED_ARTIFACT_SHA256": handoff["artifact_sha256"]}.items():
        monkeypatch.setenv(key, value)
    arguments = ["--state", str(state), "--source-root", str(source), "--output", str(output)]
    assert p.main(["readback", *arguments]) == 0
    assert json.loads(capsys.readouterr().out) == handoff
    directory = output / "signing-inputs"
    sidecar_zip = tmp_path / "original-handoff-artifact.zip"
    with zipfile.ZipFile(sidecar_zip, "w", compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(directory.iterdir()):
            archive.write(path, path.name)
    artifacts.append(companion_artifact(sidecar_zip, current))
    monkeypatch.setenv("HANDOFF_ARTIFACT_ID", "201")
    monkeypatch.setenv("HANDOFF_ARTIFACT_SHA256", gate._sha256(sidecar_zip))
    assert p.main(["handoff-readback", *arguments]) == 0
    delivered = json.loads(capsys.readouterr().out)
    assert delivered == load(output / "delivery.json")
    assert delivered["handoff_artifact"] == {"id": "201", "sha256": gate._sha256(sidecar_zip),
                                             "bytes": sidecar_zip.stat().st_size}
    assert observations == [1, 2]
    assert sidecar_zip.stat().st_size <= p.LIMITS["handoff_bytes"]
    from scripts import cloud_fixed_signing as fixed
    with zipfile.ZipFile(sidecar_zip) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {"request.json", "normalized-input.json", "handoff.json"}
        for name in archive.namelist():
            raw = archive.read(name)
            assert raw == (directory / name).read_bytes() and not raw.endswith(b"\n")
            assert b"fixture-only-never-published" not in raw
        request = json.loads(archive.read("request.json"))
        manifest = json.loads(archive.read("normalized-input.json"))
        assert json.loads(archive.read("handoff.json")) == handoff
    assert set(request) == fixed.FIELDS
    fixed.check_request(request)
    assert manifest == measurement["manifest"]
    assert manifest["files"] == gate.inventory_rows(output.parent / "payload")
    assert len(manifest["transport_metadata"]) == 7
    fixed.verify_bytes(request, {}, artifact, directory / "normalized-input.json",
                       outer, output / "public/unsigned-product.zip")
    assert original_bytes == (outer.read_bytes(), (output / "public/unsigned-product.zip").read_bytes())
    assert not delivered["fixed_signing_request_sent"]
    assert all(delivered[name] is False for name in p.FALSE)


@pytest.mark.parametrize("change", ["extra_receipt_field", "qualified", "source", "manifest_hash", "inventory_hash", "inner_hash", "id_bool"])
def test_handoff_rejects_malformed_or_unbound_receipt(transport, change):
    output, _, measurement, receipt, _, _, _ = transport
    receipt = copy.deepcopy(receipt)
    if change == "extra_receipt_field":
        receipt["credential"] = "must-not-be-published"
    elif change == "qualified":
        receipt["signing_qualified"] = True
    elif change == "source":
        receipt["source_commit"] = "f" * 40
    elif change == "id_bool":
        receipt["artifact_id"] = True
    else:
        receipt[{"manifest_hash": "manifest_sha256", "inventory_hash": "inventory_sha256",
                 "inner_hash": "inner_transport_sha256"}[change]] = "f" * 64
    with pytest.raises(p.ProducerError):
        p.write_handoff(output, measurement, receipt)
    assert not (output / "signing-inputs").exists()


def test_handoff_cap_stops_before_directory_creation_and_never_overwrites(transport, monkeypatch):
    output, _, measurement, handoff, _, _, _ = transport
    required = sum(map(len, p.handoff_contents(measurement, handoff).values()))
    cap = p.LIMITS["handoff_bytes"]
    monkeypatch.setitem(p.LIMITS, "handoff_bytes", required + 1023)
    with pytest.raises(p.ProducerError, match="GENERIC_HANDOFF_CAP"):
        p.write_handoff(output, measurement, handoff)
    assert not (output / "signing-inputs").exists()
    monkeypatch.setitem(p.LIMITS, "handoff_bytes", cap)
    p.write_handoff(output, measurement, handoff)
    preserved = {path.name: path.read_bytes() for path in (output / "signing-inputs").iterdir()}
    with pytest.raises(FileExistsError):
        p.write_handoff(output, measurement, handoff)
    assert preserved == {path.name: path.read_bytes() for path in (output / "signing-inputs").iterdir()}


@pytest.mark.parametrize("change", ["missing", "extra", "modified", "noncanonical", "junction"])
def test_handoff_local_readback_rejects_file_drift(transport, change, monkeypatch):
    output, _, measurement, handoff, _, _, _ = transport
    p.write_handoff(output, measurement, handoff)
    directory = output / "signing-inputs"
    request = directory / "request.json"
    if change == "missing":
        request.rename(directory / "absent.json")
    elif change == "extra":
        (directory / "unrequested.txt").write_bytes(b"extra")
    elif change == "modified":
        request.write_bytes(p.encoded({**json.loads(request.read_bytes()), "artifact_id": "999"}))
    elif change == "noncanonical":
        request.write_bytes(request.read_bytes() + b"\n")
    else:
        original = Path.is_junction
        monkeypatch.setattr(Path, "is_junction", lambda path: path == directory or original(path))
    with pytest.raises(p.ProducerError):
        p.verify_handoff_files(directory, measurement, handoff)


@pytest.mark.parametrize("change", ["extra", "missing", "duplicate_id", "name", "expired", "cap", "bool_size",
                                    "digest", "run", "code", "branch", "incomplete", "primary_digest"])
def test_final_delivery_rejects_unrequested_or_unbound_artifacts(transport, tmp_path, change):
    _, _, measurement, handoff, artifact, current, _ = transport
    dummy_zip = tmp_path / "data-only.zip"
    with zipfile.ZipFile(dummy_zip, "w") as archive:
        archive.writestr("receipt", b"inert")
    companion = companion_artifact(dummy_zip, current)
    uploaded = {"artifact_id": handoff["artifact_id"], "artifact_sha256": handoff["artifact_sha256"]}
    secondary = {"artifact_id": "201", "artifact_sha256": gate._sha256(dummy_zip)}
    collection = {"pages_complete": True, "total_count": 2, "artifacts": [copy.deepcopy(artifact), companion]}
    if change == "extra":
        collection["artifacts"].append({"id": 202, "name": "extra"})
        collection["total_count"] = 3
    elif change == "missing":
        collection["artifacts"].pop()
        collection["total_count"] = 1
    elif change == "duplicate_id":
        companion["id"] = artifact["id"]
    elif change == "name":
        companion["name"] = "unexpected"
    elif change == "expired":
        companion["expired"] = True
    elif change == "cap":
        companion["size_in_bytes"] = p.LIMITS["handoff_bytes"] + 1
    elif change == "bool_size":
        companion["size_in_bytes"] = True
    elif change == "digest":
        companion["digest"] = "sha256:" + "f" * 64
    elif change in {"run", "code", "branch"}:
        companion["workflow_run"][{"run": "id", "code": "head_sha", "branch": "head_branch"}[change]] = "wrong"
    elif change == "incomplete":
        collection["pages_complete"] = False
    else:
        collection["artifacts"][0]["digest"] = "sha256:" + "f" * 64
    with pytest.raises(p.ProducerError):
        p.verify_delivery_readback(collection, uploaded, secondary, measurement,
                                  {"source_commit": handoff["source_commit"], "authorization_batch": BATCH}, current)


@pytest.mark.parametrize("order", ["windows", "reversed"])
def test_transport_accepts_unchanged_inventory_in_host_path_order(transport, order):
    output, _, measurement, _, _, _, product = transport
    rows = copy.deepcopy(measurement["manifest"]["files"])
    rows = sorted(rows, key=lambda row: PureWindowsPath(row["path"])) if order == "windows" else rows[::-1]
    assert rows != measurement["manifest"]["files"]
    assert p.measure_transport(output / "public/unsigned-product.zip", product[4]["profile"], rows) == measurement


def test_frozen_inventory_uses_literal_POSIX_path_order(transport):
    output, _, measurement, _, _, _, _ = transport
    rows = measurement["manifest"]["files"]
    assert gate.inventory_rows(output.parent / "payload") == rows
    assert [row["path"] for row in rows] == sorted(row["path"] for row in rows)
    assert sorted(rows, key=lambda row: PureWindowsPath(row["path"])) != rows


def test_inventory_literal_order_also_handles_POSIX_Path_component_order(tmp_path):
    root = tmp_path / "payload"
    (root / "assets").mkdir(parents=True)
    (root / "assets/a.dat").write_bytes(b"a")
    (root / "assets.txt").write_bytes(b"b")
    host_paths = [path.relative_to(root).as_posix() for path in sorted(root.rglob("*")) if path.is_file()]
    assert host_paths == ["assets/a.dat", "assets.txt"]
    assert [row["path"] for row in gate.inventory_rows(root)] == ["assets.txt", "assets/a.dat"]


def test_original_and_V5_comparator_replay_same_ZIP_with_locked_Qt_destination_tree(transport, tmp_path):
    output, _, _, _, _, _, product = transport
    fixture = json.loads((ROOT / "tests/fixtures/generic-pyinstaller-qt-paths.json").read_bytes())
    assert fixture["version"] == "6.11.2" and not fixture["native_Windows_inventory_proof"]
    assert len(fixture["paths"]) == 686
    payload = output.parent / "payload"
    for name in fixture["paths"]:
        path = payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("public inert Qt resource: " + name).encode())
    rows = gate.inventory_rows(payload)
    assert len(rows) == 697 and [row["path"] for row in rows] == sorted(row["path"] for row in rows)
    windows_rows = sorted(rows, key=lambda row: PureWindowsPath(row["path"]))
    assert windows_rows != rows
    with zipfile.ZipFile(output / "public/unsigned-product.zip") as archive:
        metadata = {name: archive.read(name) for name in archive.namelist()
                    if not name.startswith("payload/") and name != "source.zip"}
    inner = output / "public/qt-tree-replay.zip"
    cloud_unsigned_product.make_transport(inner, payload, output / "source.zip", metadata, rows)
    before = inner.read_bytes()
    original = tmp_path / "original/scripts/generic_producer/producer.py"
    original.parent.mkdir(parents=True)
    result = subprocess.run(["git", "-C", str(ROOT), "show",
                             "12e94ca2c1b8c074be6cd732980a1d1ffe17e412:scripts/generic_producer/producer.py"],
                            capture_output=True, timeout=10)
    assert result.returncode == 0
    assert p.sha(result.stdout) == "32f5d10dee16e556c64a3d0d98465a58f073de1c977f41e3efb83c8c36194415"
    original.write_bytes(result.stdout)
    spec = importlib.util.spec_from_file_location("original_V4_inventory_comparator", original)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    with pytest.raises(old.ProducerError, match="GENERIC_PAYLOAD_INVENTORY_CHANGED"):
        old.measure_transport(inner, product[4]["profile"], windows_rows)
    canonical = old.measure_transport(inner, product[4]["profile"], rows)
    assert p.measure_transport(inner, product[4]["profile"], windows_rows) == canonical
    assert canonical["manifest"]["files"] == rows and inner.read_bytes() == before


@pytest.mark.parametrize("change", ["path_case", "bytes", "sha256", "missing", "duplicate", "case_collision", "extra"])
def test_windows_order_still_rejects_inventory_descriptor_drift(transport, change):
    output, _, measurement, _, _, _, product = transport
    rows = sorted(copy.deepcopy(measurement["manifest"]["files"]),
                  key=lambda row: PureWindowsPath(row["path"]))
    if change == "path_case":
        rows[0]["path"] = rows[0]["path"].upper()
    elif change == "bytes":
        rows[0]["bytes"] += 1
    elif change == "sha256":
        rows[0]["sha256"] = "f" * 64
    elif change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows.append(copy.deepcopy(rows[0]))
    elif change == "case_collision":
        row = copy.deepcopy(rows[0])
        row["path"] = row["path"].upper()
        rows.append(row)
    else:
        rows.append({"path": "_internal/extra.dat", "bytes": 1, "sha256": p.sha(b"x")})
    with pytest.raises(p.ProducerError, match="GENERIC_PAYLOAD_INVENTORY_CHANGED") as caught:
        p.measure_transport(output / "public/unsigned-product.zip", product[4]["profile"], rows)
    public = p.public_failure(caught.value)
    assert public["reason_code"] == "GENERIC_PAYLOAD_INVENTORY_CHANGED"
    assert set(public["inventory_mismatch"]) == {"expected", "observed"}
    assert all(row is None or set(row) == {"relative_path", "bytes", "sha256"}
               for row in public["inventory_mismatch"].values())


@pytest.mark.parametrize("change", ["same_length_bytes", "different_length", "missing", "extra", "path_case"])
def test_windows_order_still_rejects_actual_transport_payload_drift(transport, change):
    output, _, measurement, _, _, _, product = transport
    inner = output / "public/unsigned-product.zip"
    rows = sorted(copy.deepcopy(measurement["manifest"]["files"]),
                  key=lambda row: PureWindowsPath(row["path"]))
    with zipfile.ZipFile(inner) as archive:
        values = {name: archive.read(name) for name in archive.namelist()}
    name = "payload/CostFlow.exe"
    if change == "same_length_bytes":
        raw = values[name]
        values[name] = raw[:-1] + bytes([raw[-1] ^ 1])
    elif change == "different_length":
        values[name] += b"changed"
    elif change == "missing":
        del values[name]
    elif change == "extra":
        values["payload/_internal/extra.txt"] = b"extra public fixture resource"
    else:
        values["payload/costflow.exe"] = values.pop(name)
    with zipfile.ZipFile(inner, "w") as archive:
        for member, raw in values.items():
            archive.writestr(member, raw)
    with pytest.raises(p.ProducerError, match="GENERIC_PAYLOAD_INVENTORY_CHANGED") as caught:
        p.measure_transport(inner, product[4]["profile"], rows)
    mismatch = p.public_failure(caught.value)["inventory_mismatch"]
    expected = next(row for row in rows if row["path"] == "CostFlow.exe")
    if change in {"same_length_bytes", "different_length"}:
        assert mismatch["expected"] == {"relative_path": expected["path"], "bytes": expected["bytes"],
                                        "sha256": expected["sha256"]}
        assert mismatch["observed"] == {"relative_path": "CostFlow.exe", "bytes": len(values[name]),
                                        "sha256": p.sha(values[name])}


@pytest.mark.parametrize("unsafe_path", ["C:/private/secret.txt", "../private.txt", "bad\npath", "bad\\path", "CON", "dir/NUL.txt"])
def test_inventory_mismatch_diagnostic_never_prints_unsafe_paths_or_invalid_values(transport, unsafe_path):
    output, _, measurement, _, _, _, product = transport
    rows = copy.deepcopy(measurement["manifest"]["files"])
    rows.append({"path": unsafe_path, "bytes": "private-size-text", "sha256": "private-hash-text"})
    with pytest.raises(p.ProducerError, match="GENERIC_PAYLOAD_INVENTORY_CHANGED") as caught:
        p.measure_transport(output / "public/unsigned-product.zip", product[4]["profile"], rows)
    raw = p.encoded(p.public_failure(caught.value)).decode()
    assert unsafe_path not in raw and "private-size-text" not in raw and "private-hash-text" not in raw
    mismatch = caught.value.inventory_mismatch
    assert mismatch["expected"] == {"relative_path": None, "bytes": None, "sha256": None}


def test_transport_rejects_Windows_case_collision_even_with_matching_descriptors(transport):
    from costflow.services.package_content import PackageContentError
    output, _, measurement, _, _, _, product = transport
    inner = output / "public/unsigned-product.zip"
    rows = copy.deepcopy(measurement["manifest"]["files"])
    rows.append({"path": "costflow.exe", "bytes": len(pe()), "sha256": p.sha(pe())})
    with zipfile.ZipFile(inner, "a") as archive:
        archive.writestr("payload/costflow.exe", pe())
    with pytest.raises(PackageContentError) as caught:
        p.measure_transport(inner, product[4]["profile"], rows)
    assert caught.value.code == "PACKAGE_PATH_COLLISION"


def test_first_inventory_mismatch_is_bounded_public_CLI_failure_with_exit2(transport, capsys):
    import ast
    output, _, measurement, _, _, _, product = transport
    rows = copy.deepcopy(measurement["manifest"]["files"])
    rows[0]["sha256"], rows[1]["sha256"] = "f" * 64, "0" * 64
    with pytest.raises(p.ProducerError) as caught:
        p.measure_transport(output / "public/unsigned-product.zip", product[4]["profile"], rows)
    error = caught.value
    mismatch = p.public_failure(error)["inventory_mismatch"]
    assert mismatch == {"expected": {"relative_path": "CostFlow.exe", "bytes": len(pe()), "sha256": "f" * 64},
                        "observed": {"relative_path": "CostFlow.exe", "bytes": len(pe()), "sha256": p.sha(pe())}}
    def failed_main():
        raise error
    terminal = ast.parse((ROOT / "scripts/generic_producer/producer.py").read_bytes()).body[-1]
    assert isinstance(terminal, ast.If)
    with pytest.raises(SystemExit) as terminal_error:
        exec(compile(ast.Module(body=[terminal], type_ignores=[]), "exact-public-CLI-terminal", "exec"),
             {"__name__": "__main__", "main": failed_main, "encoded": p.encoded, "public_failure": p.public_failure})
    assert terminal_error.value.code == 2
    streams = capsys.readouterr()
    assert json.loads(streams.out) == p.public_failure(error) and streams.err == ""
    assert len(streams.out.encode()) < 2048 and "0" * 64 not in streams.out


@pytest.mark.parametrize("change", ["archive_digest", "archive_recipe", "inventory", "inner_cap", "missing_metadata"])
def test_transport_source_and_inventory_changes_are_rejected(transport, change, monkeypatch):
    output, _, measurement, _, _, _, product = transport
    inner = output / "public/unsigned-product.zip"
    rows = measurement["manifest"]["files"]
    if change == "archive_digest":
        with (output / "source.zip").open("ab") as source:
            source.write(b"changed")
    elif change == "archive_recipe":
        profile = copy.deepcopy(product[4]["profile"])
        profile["recipe_sha256"]["CostFlow.spec"] = "a" * 64
        product[4]["profile"] = profile
    elif change == "inventory":
        rows = rows[:-1]
    elif change == "inner_cap":
        monkeypatch.setitem(p.LIMITS, "inner_transport_bytes", inner.stat().st_size - 1)
    else:
        with zipfile.ZipFile(inner) as z:
            values = {name: z.read(name) for name in z.namelist() if name != "experiment.json"}
        inner.unlink()
        with zipfile.ZipFile(inner, "w") as z:
            for name, raw in values.items():
                z.writestr(name, raw)
    with pytest.raises(REJECTED):
        p.measure_transport(inner, product[4]["profile"], rows)


@pytest.mark.parametrize("change", ["replay_failure", "replay_cancel", "other_source_same_batch", "attempt", "title", "current_id", "incomplete", "cap", "duplicate_ids"])
def test_batch_dedupe_is_complete_and_does_not_retry_failed_runs(change):
    request = {"source_commit": "a" * 40, "authorization_batch": BATCH}
    current = run(CODE)
    current["display_title"] = p.run_title(request)
    history = {"pages_complete": True, "total_count": 1, "workflow_runs": [copy.deepcopy(current)]}
    if change.startswith("replay_") or change == "other_source_same_batch":
        old = copy.deepcopy(current)
        old["id"] = 99
        old["conclusion"] = "failure" if change == "replay_failure" else "cancelled"
        if change == "other_source_same_batch":
            old["display_title"] = p.run_title({**request, "source_commit": "b" * 40})
        history["workflow_runs"].append(old)
        history["total_count"] += 1
    elif change == "attempt":
        current["run_attempt"] = 2
        history["workflow_runs"][0]["run_attempt"] = 2
    elif change == "title":
        current["display_title"] = "changed request"
    elif change == "current_id":
        current["id"] = 101
    elif change == "incomplete":
        history["pages_complete"] = False
    elif change == "cap":
        history["total_count"] = 1001
    else:
        history["workflow_runs"].append(copy.deepcopy(current))
        history["total_count"] = 2
    with pytest.raises(p.ProducerError):
        p.verify_history(history, current, request, {"commit": CODE})


def test_distinct_approved_batch_reuses_same_fixed_code_without_sha_config():
    request = {"source_commit": "a" * 40, "authorization_batch": BATCH}
    current, old = run(CODE), run(CODE, 99)
    current["display_title"] = p.run_title(request)
    old["display_title"] = p.run_title({"source_commit": "b" * 40, "authorization_batch": "7" * 64})
    old["conclusion"] = "failure"
    p.verify_history({"pages_complete": True, "total_count": 2, "workflow_runs": [current, old]}, current, request, {"commit": CODE})


def test_literal_build_tool_identity_is_independent_of_product_dependency_updates(monkeypatch):
    monkeypatch.setattr(p.importlib.metadata, "version", lambda name: p.BUILD_TOOLS[name])
    p.verify_build_tools()
    monkeypatch.setattr(p.importlib.metadata, "version", lambda name: "6.22.0" if name == "pyinstaller" else p.BUILD_TOOLS[name])
    with pytest.raises(p.ProducerError, match="BUILD_TOOL_IDENTITY"):
        p.verify_build_tools()


def test_pack_version_metadata_is_data_and_restored_without_product_venv(product):
    original = cloud_unsigned_product.importlib
    with p.product_context(product[0], product[4], lambda: None, observed_tools=p.BUILD_TOOLS) as (_, legacy):
        assert legacy.importlib.metadata.version("pyinstaller") == "6.21.0"
        with pytest.raises(p.ProducerError, match="BUILD_METADATA_LOOKUP"):
            legacy.importlib.metadata.version("candidate-distribution")
        assert legacy.importlib is not original
    assert cloud_unsigned_product.importlib is original


def test_actual_venv_startup_hook_never_inherits_control_token(product, tmp_path, monkeypatch):
    destination = tmp_path / "inert-venv"
    venv.EnvBuilder(with_pip=False).create(destination)
    site = destination / ("Lib/site-packages" if os.name == "nt" else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages")
    marker = tmp_path / "startup-observation.txt"
    (site / "sitecustomize.py").write_text("import os\nfrom pathlib import Path\nPath(" + repr(str(marker))
                                         + ").write_text('present' if 'GITHUB_TOKEN' in os.environ else 'absent')\n")
    for name, version in p.BUILD_TOOLS.items():
        metadata = site / (name.replace("-", "_") + "-" + version + ".dist-info")
        metadata.mkdir()
        (metadata / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    monkeypatch.setenv("GITHUB_TOKEN", "inert-mock-only")
    with p.product_context(product[0], product[4], lambda: None):
        observed = p.observe_build_tools(destination)
    assert marker.read_text() == "absent" and observed == p.BUILD_TOOLS
    assert os.environ["GITHUB_TOKEN"] == "inert-mock-only"


def test_reused_build_only_runs_venv_pyinstaller_and_existing_selftest(product, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cloud_dev, "run", lambda *args, env=None: calls.append((args, env)))
    build = tmp_path / "build"
    executable = tmp_path / "inert-python"
    with p.product_context(product[0], product[4], lambda: None, build_python=executable, build_output=build) as (dev, _):
        dev.run(sys.executable, "-m", "PyInstaller", "CostFlow.spec")
        dev.run(str(build / "dist/CostFlow/CostFlow.exe"), "--self-test", str(build / "self-test.txt"))
        with pytest.raises(p.ProducerError, match="BUILD_COMMAND_ALLOWLIST"):
            dev.run("arbitrary-script")
    assert calls[0][0] == (str(executable), "-m", "PyInstaller", "CostFlow.spec") and len(calls) == 2


def test_reader_complete_bounded_pagination_and_literal_endpoints():
    calls = []
    def get(suffix):
        calls.append(suffix)
        page = int(suffix.rsplit("=", 1)[1])
        return {"total_count": 21, "workflow_runs": [{"id": value} for value in (range(1, 21) if page == 1 else [21])]}
    reader = p.Reader("inert-mock-only", get=get)
    rows = reader.collection("actions/workflows/cloud-unsigned-generic.yml/runs", "workflow_runs")
    assert rows["pages_complete"] and rows["total_count"] == 21 and len(calls) == 2
    for suffix in ("user", "https://example.invalid", "contents/.env?ref=" + CODE, "actions/runs/1/rerun", "actions/secrets"):
        with pytest.raises(p.ProducerError, match="LITERAL_API_ENDPOINT"):
            reader.get(suffix)
    assert len(calls) == 2


@pytest.mark.parametrize("change", ["overflow", "short_page", "changing_count", "duplicate", "response_cap", "deadline"])
def test_reader_history_and_api_resource_limits(change):
    calls = []
    def get(suffix):
        calls.append(suffix)
        if change == "response_cap":
            return {"data": "x" * (p.LIMITS["api_json_bytes"] + 1)}
        if change == "overflow":
            return {"total_count": 1001, "workflow_runs": []}
        if change == "short_page":
            return {"total_count": 21, "workflow_runs": [{"id": 1}]}
        if change == "duplicate":
            return {"total_count": 2, "workflow_runs": [{"id": 1}, {"id": 1}]}
        if len(calls) == 1:
            return {"total_count": 21, "workflow_runs": [{"id": n} for n in range(1, 21)]}
        return {"total_count": 22, "workflow_runs": [{"id": 21}]}
    ticks = iter([0, 91]) if change == "deadline" else None
    reader = p.Reader("inert-mock-only", get=get, clock=(lambda: next(ticks)) if ticks else __import__("time").monotonic)
    with pytest.raises(p.ProducerError):
        reader.collection("actions/workflows/cloud-unsigned-generic.yml/runs", "workflow_runs")
    assert len(calls) <= 2


@pytest.fixture
def authenticated(product, tmp_path, monkeypatch):
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    policy = copy.deepcopy(p.policy_template())
    policy["enabled"] = True
    policy["authorizations"] = {name: True for name in p.AUTHORIZATIONS}
    for name in p.CONTROL_FILES | {p.WORKFLOW}:
        path = trusted / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((ROOT / name).read_bytes())
    (trusted / p.POLICY_PATH).write_bytes(p.encoded(policy))
    git(trusted, "init")
    git(trusted, "add", ".")
    git(trusted, "commit", "-m", "Inert separately approved trusted control fixture")
    code, tree = git(trusted, "rev-parse", "HEAD"), git(trusted, "rev-parse", "HEAD^{tree}")
    request = {"source_commit": product[4]["profile"]["source"]["commit"], "authorization_batch": BATCH}
    authority = {"schema": "costflow.generic_unsigned_producer_authority.v1", "enabled": True,
                 "implementation": {"commit": code, "tree": tree}, "policy_sha256": p.sha(p.encoded(policy)),
                 "workflow_sha256": p.sha((trusted / p.WORKFLOW).read_bytes()),
                 "billing_evidence_sha256": "5" * 64, "authorization_batch": BATCH}
    context = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": p.REPOSITORY, "GITHUB_EVENT_NAME": "workflow_dispatch",
               "GITHUB_REF": "refs/tags/" + p.REF, "GITHUB_ACTOR": p.OWNER, "GITHUB_TRIGGERING_ACTOR": p.OWNER,
               "GITHUB_RUN_ATTEMPT": "1", "RUNNER_OS": "Windows", "RUNNER_ENVIRONMENT": "github-hosted",
               "GITHUB_SHA": code, "GITHUB_WORKFLOW_SHA": code, "GITHUB_RUN_ID": "100"}
    current = run(code)
    current.update(status="in_progress", conclusion=None, display_title=p.run_title(request))
    proof, locks = copy.deepcopy(product[2]), copy.deepcopy(product[3])
    item = proof["required_ci"][0]["runs"][0]
    responses = {"git/commits/" + code: {"sha": code, "tree": {"sha": tree}},
                 "git/commits/" + request["source_commit"]: proof["source_commit"],
                 "actions/runs/100": current,
                 "actions/workflows/cloud-unsigned-generic.yml/runs?per_page=20&page=1": {"total_count": 1, "workflow_runs": [copy.deepcopy(current)]},
                 "actions/workflows/ci.yml/runs?head_sha=" + request["source_commit"] + "&per_page=20&page=1": {"total_count": 1, "workflow_runs": [item["run"]]},
                 "actions/runs/300/attempts/1/jobs?per_page=20&page=1": {"total_count": len(item["jobs"]["jobs"]), "jobs": item["jobs"]["jobs"]}}
    for file in proof["source_files"] + locks:
        responses["contents/" + file["path"] + "?ref=" + request["source_commit"]] = file
    responses["contents/" + p.CI + "?ref=" + request["source_commit"]] = item["workflow"]
    responses["contents/" + p.WORKFLOW + "?ref=" + code] = proof["producer_workflow"]
    calls = []
    def get(suffix):
        calls.append(suffix)
        return responses[suffix]
    monkeypatch.setattr(p, "ROOT", trusted)
    reader = p.Reader("inert-mock-only", get=get)
    return policy, authority, request, context, reader, responses, calls, trusted, product


def test_actual_authenticated_metadata_reader_binds_code_product_ci_and_locks(authenticated):
    policy, authority, request, context, reader, _, calls, _, product = authenticated
    binding = p.authenticate(policy, authority, request, context, reader, platform="win32")
    assert binding["profile"] == product[4]["profile"]
    assert binding["implementation"]["commit"] != binding["profile"]["source"]["commit"]
    assert binding["product_ci_run_id"] == 300 and binding["producer_run_id"] == 100
    assert len(calls) == 20 and not binding["signing_allowed"]


@pytest.mark.parametrize("change", ["newest_failure", "code_tree", "dirty_code", "tampered_control", "code_workflow", "workflow_blob", "history_failure", "fork", "attempt", "missing_ci", "authority_batch", "authority_scope"])
def test_authentication_rejects_before_build_on_identity_history_and_scope_change(authenticated, change):
    policy, authority, request, context, reader, responses, _, trusted, _ = authenticated
    latest_key = "actions/workflows/ci.yml/runs?head_sha=" + request["source_commit"] + "&per_page=20&page=1"
    if change == "newest_failure":
        latest = responses[latest_key]["workflow_runs"][0]
        older = copy.deepcopy(latest)
        older["id"] = 299
        latest["conclusion"] = "failure"
        responses[latest_key] = {"total_count": 2, "workflow_runs": [latest, older]}
    elif change == "code_tree":
        responses["git/commits/" + authority["implementation"]["commit"]]["tree"]["sha"] = "a" * 40
    elif change == "dirty_code":
        (trusted / "unexpected.txt").write_text("inert")
    elif change == "tampered_control":
        (trusted / "scripts/cloud_unsigned_product.py").write_text("raise AssertionError('never import')")
    elif change == "code_workflow":
        context["GITHUB_WORKFLOW_SHA"] = request["source_commit"]
    elif change == "workflow_blob":
        responses["contents/" + p.WORKFLOW + "?ref=" + authority["implementation"]["commit"]] = blob(p.WORKFLOW, b"changed")
    elif change == "history_failure":
        history = responses["actions/workflows/cloud-unsigned-generic.yml/runs?per_page=20&page=1"]
        old = copy.deepcopy(history["workflow_runs"][0])
        old.update(id=99, status="completed", conclusion="failure")
        history["total_count"] = 2
        history["workflow_runs"].append(old)
    elif change == "fork":
        responses["actions/runs/100"]["head_repository"]["fork"] = True
    elif change == "attempt":
        context["GITHUB_RUN_ATTEMPT"] = "2"
    elif change == "missing_ci":
        responses[latest_key] = {"total_count": 0, "workflow_runs": []}
    elif change == "authority_batch":
        authority["authorization_batch"] = "8" * 64
    else:
        authority["enabled"] = False
    with pytest.raises(REJECTED):
        p.authenticate(policy, authority, request, context, reader, platform="win32")


@pytest.mark.parametrize("injection", ["scripts_initializer", "runtime_initializer", "forged_cache", "ignored_file"])
def test_preimport_guard_blocks_actual_local_initializers_and_bytecode(authenticated, tmp_path, injection):
    _, authority, _, _, _, _, _, trusted, _ = authenticated
    marker = tmp_path / "must-not-execute.txt"
    malicious = "from pathlib import Path\nPath(" + repr(str(marker)) + ").write_text('must not execute')\n"
    if injection.endswith("initializer"):
        path = trusted / ("scripts/__init__.py" if injection == "scripts_initializer" else "scripts/fixed_signing_runtime/__init__.py")
        path.write_text(malicious)
    elif injection == "forged_cache":
        from importlib._bootstrap_external import _code_to_timestamp_pyc
        original = trusted / "scripts/cloud_dev.py"
        cache = Path(importlib.util.cache_from_source(str(original)))
        cache.parent.mkdir()
        cache.write_bytes(_code_to_timestamp_pyc(compile(malicious, str(original), "exec"),
                          int(original.stat().st_mtime), original.stat().st_size))
    else:
        (trusted / ".gitignore").write_text("ignored-control-input.txt\n")
        git(trusted, "add", ".gitignore")
        git(trusted, "commit", "-m", "Inert ignored artifact fixture")
        authority["implementation"] = {"commit": git(trusted, "rev-parse", "HEAD"), "tree": git(trusted, "rev-parse", "HEAD^{tree}")}
        (trusted / "ignored-control-input.txt").write_text("inert")
    command = ("import importlib.util,json;from pathlib import Path;"
               "s=importlib.util.spec_from_file_location('trusted_entry'," + repr(str(ROOT / "scripts/generic_producer/producer.py")) + ");"
               "p=importlib.util.module_from_spec(s);s.loader.exec_module(p);p.ROOT=Path(" + repr(str(trusted)) + ");"
               "p.verify_preimport_code(json.loads(" + repr(json.dumps(authority["implementation"])) + "));p.controls()")
    result = subprocess.run([sys.executable, "-I", "-B", "-c", command], capture_output=True, text=True, timeout=10)
    assert result.returncode != 0 and "GENERIC_" in result.stderr
    assert not marker.exists() and result.stdout == ""
