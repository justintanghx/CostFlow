"""Explicit inert API/native/compiler doubles; never signing/Actions/Windows proof."""
import copy
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from scripts import cloud_derived_package_owner as owner
from scripts import cloud_full_setup as full
from scripts import cloud_qa_verification_trust as qa_trust
from scripts import cloud_signed_package_intake as intake
from scripts import cloud_velopack_fixture as packer
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import release_signing_preflight as gate
from tests import test_cloud_full_setup as full_tests
from tests import test_cloud_windows_payload_functional as root_tests
from tests import test_cloud_wrapper_checkpoint as wrapper_tests
from tests import test_cloud_wrapper_live_owner as live_tests
from tests.test_cloud_wrapper_checkpoint import document, pe, put, synthetic_signature

prepared = wrapper_tests.prepared
synthetic_intake = root_tests.synthetic_intake


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def zipped(rows, *, comment=b""):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.comment = comment
        for name, raw in sorted(rows.items()):
            archive.writestr(name, raw)
    return stream.getvalue()


def rows(blobs):
    return [{"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in sorted(blobs.items())]


@pytest.fixture
def chain(prepared, synthetic_intake, tmp_path, monkeypatch):
    repository = owner.ROOT
    with monkeypatch.context() as patch:
        patch.setattr(full_tests, "start_stub", lambda _: None)
        patch.setattr(full_tests, "start_setup", lambda _: None)
        patch.setattr(full_tests, "finish_pack", lambda _: (tmp_path / "pack/packages", None))
        assembled = full_tests.assembled.__wrapped__(prepared, tmp_path, monkeypatch)
    control = tmp_path / "derived-control"
    for name in owner.CODE:
        source = (full.ROOT / name) if (full.ROOT / name).exists() else repository / name
        destination = control / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    # Real subprocess import dependencies, never executed as development/release commands.
    for name in ("cloud_dev.py", "release_226_canary.py", "release_226_tail.py", "release_226_feed.py"):
        shutil.copyfile(repository / "scripts" / name, control / "scripts" / name)
    shutil.copyfile(packer.ROOT / "scripts/cloud_velopack_tool_lock.json", control / "scripts/cloud_velopack_tool_lock.json")
    monkeypatch.setattr(owner, "ROOT", control)
    monkeypatch.setattr(qa_trust, "ROOT", control)
    monkeypatch.setattr(wrapper, "ROOT", control)
    monkeypatch.setattr(full, "ROOT", control)
    monkeypatch.setattr(full.inno, "ROOT", control)
    monkeypatch.setattr(packer, "ROOT", control)
    monkeypatch.setattr(packer, "LOCK_NAME", str(control / "scripts/cloud_velopack_tool_lock.json"))
    current_path, root_archive, _ = synthetic_intake(current=True)
    binding = json.loads(current_path.read_text())["binding"]
    with zipfile.ZipFile(root_archive) as outer:
        with zipfile.ZipFile(io.BytesIO(outer.read("costflow-fixed-result.zip"))) as archive:
            documents = {name: json.loads(archive.read(name)) for name in owner.RECEIPTS}
    source = {**binding["source"], "release_version": prepared["context"]["version"]}
    ci_bytes = (repository / ".github/workflows/ci.yml").read_bytes()
    source_files = {".github/workflows/ci.yml": ci_bytes, ".python-version": b"3.13.7\n",
        "costflow/__init__.py": ('__version__ = "' + source["release_version"] + '"\n').encode(),
        "requirements/cloud-locks.json": b'{"synthetic":true}', "CostFlow.spec": b"synthetic spec",
        "scripts/cloud_dev.py": b"synthetic recipe, never executed"}
    source["lock_manifest_sha256"] = hashlib.sha256(source_files["requirements/cloud-locks.json"]).hexdigest()
    for value in documents.values():
        if "source" in value:
            value["source"] = copy.deepcopy(source)
    source_zip = zipped(source_files, comment=source["commit"].encode())
    original_payload = {row["path"]: (prepared["payload"] / row["path"]).read_bytes() for row in gate.inventory_rows(prepared["payload"])}
    unsigned_payload = {**original_payload, "CostFlow.exe": pe(b"synthetic first-stage app")}
    metadata = {"source.zip": source_zip, "experiment.json": b'{"synthetic":true}', "policy.json": b'{"synthetic":true}',
        "evidence/identity.json": encoded({"head": source["commit"], "tree": source["tree"], "dirty": False,
            "python": "3.13.7", "command": "build-unsigned"}), "evidence/self-test.txt": b"SELFTEST_OK\n",
        "package-metadata/[Content_Types].xml": b"synthetic metadata"}
    main = rows(unsigned_payload)[0]
    metadata["evidence/unsigned-build.json"] = encoded({"schema": "costflow.unsigned_build.v1",
        "source": {k: source[k] for k in ("commit", "tree")}, "release_qualified": False,
        "executable": {"name": "CostFlow.exe", **{k: main[k] for k in ("bytes", "sha256")}},
        "self_test_sha256": hashlib.sha256(metadata["evidence/self-test.txt"]).hexdigest()})
    normalized = {"schema": "costflow.fixed_signing_inventory.v1", "source": {k: source[k] for k in ("commit", "tree")},
        "files": rows(unsigned_payload), "sign_targets": ["CostFlow.exe"], "transport_metadata": rows(metadata)}
    unsigned_inner = zipped({**metadata, **{"payload/" + k: v for k, v in unsigned_payload.items()}})
    unsigned_outer = zipped({"unsigned-product.zip": unsigned_inner})
    request = documents["request.json"]
    request.update(source_commit=source["commit"], artifact_sha256=hashlib.sha256(unsigned_outer).hexdigest(),
        manifest_sha256=owner.canonical(normalized)["sha256"], inventory_sha256=owner.canonical(normalized["files"])["sha256"])
    documents["normalized-input.json"] = normalized
    root_policy = documents["request-policy.json"]
    root_policy["recipe_sha256"] = {name: hashlib.sha256(source_files[name]).hexdigest() for name in ("CostFlow.spec", "scripts/cloud_dev.py")}
    unsigned = documents["unsigned-manifest.json"]
    unsigned.update(files=normalized["files"], source_archive={k: rows(metadata)[-1][k] for k in ("bytes", "sha256")})
    unsigned["source_archive"] = {"bytes": len(source_zip), "sha256": hashlib.sha256(source_zip).hexdigest()}
    unsigned.update(recipe_sha256=root_policy["recipe_sha256"], original_evidence=[row for row in normalized["transport_metadata"] if row["path"] != "source.zip"])
    unsigned["artifact"].update(name="costflow-unsigned-product", bytes=len(unsigned_outer), sha256=request["artifact_sha256"])
    unsigned["request"] = copy.deepcopy(request)
    template = documents["authority.json"]["approval_template"]
    template["source"] = source
    approval = documents["approval.json"]
    approval.update(source=source, policy_sha256=owner.canonical(root_policy)["sha256"],
        internal_manifest_sha256=owner.canonical(unsigned)["sha256"], payload_inventory_sha256=request["inventory_sha256"])
    approval["fixed_request"].update(inputs=request, fingerprint=owner.canonical(request)["sha256"],
        authority_sha256=owner.canonical(documents["authority.json"])["sha256"])
    readback = documents["readback.json"]
    readback.update(files=rows(original_payload), unsigned_manifest_sha256=approval["internal_manifest_sha256"])
    readback["signatures"][0]["sha256"] = rows(original_payload)[0]["sha256"]
    result = documents["result.json"]
    result.update(unsigned_manifest_sha256=approval["internal_manifest_sha256"], approval_sha256=owner.canonical(approval)["sha256"],
        readback_sha256=owner.canonical(readback)["sha256"])
    documents["root-result.json"]["approval_sha256"] = result["approval_sha256"]
    root_bytes = zipped({"costflow-fixed-result.zip": zipped({**{name: encoded(value) for name, value in documents.items()},
        **{"payload/" + k: v for k, v in original_payload.items()}})})
    root_archive.write_bytes(root_bytes)
    value = json.loads((repository / owner.POLICY).read_text())
    for key in ("enabled", "signing_allowed", "key_handoff_approved", "package_assembly_approved", "fixed_stage_approved",
                "windows_rehearsal_qualified", "temporary_root_approved"):
        value[key] = True  # Explicit synthetic fixture only; tracked policy stays false.
    value.update(source=source, pending=[], signer=copy.deepcopy(gate.SIGNER))
    for key, commit, tree in (("producer", "3" * 40, "4" * 40), ("stage", "6" * 40, "7" * 40)):
        value[key].update(commit=commit, tree=tree, ref="refs/tags/synthetic-" + key,
            workflow_sha256=hashlib.sha256(("synthetic " + key).encode()).hexdigest())
    value["root_signing"].update(commit=binding["signing_commit"], tree=binding["signing_tree"],
        ref="refs/tags/" + binding["signing_tag"], workflow_sha256=hashlib.sha256(b"synthetic root_signing").hexdigest())
    unsigned["producer"].update(workflow_commit=value["producer"]["commit"], branch="synthetic-producer")
    # Producer bytes above changed only in root receipts; refresh affected hashes.
    approval["internal_manifest_sha256"] = owner.canonical(unsigned)["sha256"]
    readback["unsigned_manifest_sha256"] = approval["internal_manifest_sha256"]
    result.update(unsigned_manifest_sha256=approval["internal_manifest_sha256"], approval_sha256=owner.canonical(approval)["sha256"],
        readback_sha256=owner.canonical(readback)["sha256"])
    documents["root-result.json"]["approval_sha256"] = result["approval_sha256"]
    root_bytes = zipped({"costflow-fixed-result.zip": zipped({**{name: encoded(item) for name, item in documents.items()},
        **{"payload/" + k: v for k, v in original_payload.items()}})})
    root_archive.write_bytes(root_bytes)
    value["verification_tools"] = {**prepared["plan"]["verification_tools"], "python": put(tmp_path / "inert-python.exe", b"not an executable")}
    value["custody"] = {"pfx_bytes": 1, "pfx_sha256": "a" * 64}  # Metadata only, no PFX exists.
    value["assembly"] = {"compiler_root": assembled["plan"]["compiler_root"], "extractor": assembled["plan"]["extractor"], "ca": assembled["plan"]["inputs"]["ca"]}
    value["implementation"] = {"commit": "8" * 40, "tree": "9" * 40,
        "code": {name: gate._sha256(control / name) for name in owner.CODE}}
    scratch = tmp_path / "runner-temp"
    scratch.mkdir()
    monkeypatch.setenv("RUNNER_TEMP", str(scratch))
    shutil.copyfile(repository / owner.POLICY, control / owner.POLICY)
    descriptor = document(owner.activation_profile_path(), value)
    value = owner.policy(descriptor)
    stage_run, root_artifact = "902", 901
    for key, val in {"GITHUB_REPOSITORY": owner.SIGNING_REPOSITORY, "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx", "GITHUB_REF": value["stage"]["ref"],
        "GITHUB_WORKFLOW_SHA": value["stage"]["commit"], "APPROVED_WORKFLOW_SHA": value["stage"]["commit"],
        "GITHUB_RUN_ID": stage_run, "GITHUB_TOKEN": "inert-signing-read", "COSTFLOW_SOURCE_READ_TOKEN": "inert-product-read"}.items():
        monkeypatch.setenv(key, val)
    fixture = dict(value=value, descriptor=descriptor, prepared=prepared, assembled=assembled,
        root_run=str(binding["run_id"]), root_artifact=root_artifact, stage_run=stage_run,
        root_digest=hashlib.sha256(root_bytes).hexdigest(), root_bytes=root_bytes, producer_bytes=unsigned_outer,
        request=request, source_files=source_files, api_calls=[], changes={}, package_bytes=None)
    monkeypatch.setattr(owner.http, "HttpTransport", lambda: FakeTransport(fixture))
    return fixture


class FakeTransport:
    def __init__(self, fixture):
        self.fixture = fixture

    def open(self, url, headers, timeout):
        f, part = self.fixture, urlsplit(url)
        f["api_calls"].append((url, headers.copy()))
        if part.hostname == "storage.actions.githubusercontent.com":
            assert "Authorization" not in headers
            return Response(f["downloads"][part.path])
        assert part.hostname == "api.github.com" and "Authorization" in headers
        _, _, account, repository, *tail = part.path.split("/")
        repository = account + "/" + repository
        route = "/".join(tail)
        value, request = f["value"], f["request"]
        pins = [pin for pin in (value["producer"], value["root_signing"], value["stage"]) if pin["repository"] == repository]
        if route.startswith("git/commits/"):
            commit = route.split("/")[-1]
            tree = next((pin["tree"] for pin in pins if pin["commit"] == commit), value["source"]["tree"])
            body = {"sha": commit, "tree": {"sha": tree}}
        elif route.startswith("git/ref/tags/"):
            pin = next(pin for pin in pins if pin["ref"].endswith("/" + route.split("/")[-1]))
            body = {"ref": pin["ref"], "object": {"type": "commit", "sha": pin["commit"], "url":
                f"https://api.github.com/repos/{repository}/git/commits/{pin['commit']}"}}
        elif route.startswith("contents/"):
            path = route.removeprefix("contents/")
            pin = next((pin for pin in pins if pin["workflow_path"] == path), None)
            key = next((key for key in ("producer", "root_signing", "stage") if value[key] is pin), None)
            raw = ("synthetic " + key).encode() if pin else f["source_files"][path]
            if f["changes"].get("old_ci") and path == ".github/workflows/ci.yml":
                raw = b"synthetic old CI"
            body = {"type": "file", "encoding": "base64", "path": path, "size": len(raw),
                "sha": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
                "content": __import__("base64").b64encode(raw).decode()}
        elif route.startswith("actions/workflows/"):
            if "ci.yml" in route:
                body = {"total_count": 1, "workflow_runs": [ci_run(f)]}
            elif value["stage"]["workflow_path"].split("/")[-1] in route:
                matches = [run(f, "stage", f["stage_run"])]
                if f["changes"].get("replay"):
                    matches.append({**matches[0], "id": 900, "conclusion": "cancelled", "status": "completed"})
                body = {"total_count": len(matches), "workflow_runs": matches}
            else:
                runs = [run(f, "producer", request["build_run_id"])]
                if f["changes"].get("newer_producer"):
                    runs.append({**runs[0], "id": int(request["build_run_id"]) + 1})
                body = {"total_count": len(runs), "workflow_runs": runs}
        elif route.endswith("/jobs"):
            jobs = [{"id": i + 1, "run_id": 903, "name": name, "status": "completed", "conclusion": "success"} for i, name in enumerate(sorted(owner.legacy.JOBS))]
            if f["changes"].get("missing_job"):
                jobs.pop()
            body = {"total_count": len(jobs), "jobs": jobs}
        elif route.startswith("actions/runs/") and route.endswith("/artifacts"):
            run_id = route.split("/")[2]
            artifact_id = (f["root_artifact"] if run_id == f["root_run"] else int(request["artifact_id"])
                if run_id == request["build_run_id"] else 904)
            body = {"total_count": 1, "artifacts": [artifact(f, artifact_id)]}
        elif route.startswith("actions/runs/"):
            run_id = route.split("/")[-1]
            key = "root_signing" if run_id == f["root_run"] else "producer" if run_id == request["build_run_id"] else "stage"
            body = run(f, key, run_id)
        elif route.endswith("/zip"):
            artifact_id = int(route.split("/")[-2])
            data = (f["root_bytes"] if artifact_id == f["root_artifact"] else f["producer_bytes"]
                    if artifact_id == int(request["artifact_id"]) else f["package_bytes"])
            f.setdefault("downloads", {})["/" + str(artifact_id)] = data
            return Response(b"", status=302, headers={"Location": "https://storage.actions.githubusercontent.com/" + str(artifact_id)})
        else:
            body = artifact(f, int(route.split("/")[-1]))
        return Response(encoded(body))


class Response(io.BytesIO):
    def __init__(self, raw, status=200, headers=None):
        super().__init__(raw)
        self.status, self.headers = status, headers or {}


def run(f, key, run_id):
    pin = f["value"][key]
    now = (datetime.now(UTC) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    completed = key != "stage" or f["package_bytes"] is not None
    title = (f"CostFlow derived package EXE artifact {f['root_artifact']} profile {f['descriptor']['sha256']}" if key == "stage"
        else "synthetic producer source " + f["value"]["source"]["commit"])
    body = {"id": int(run_id), "run_attempt": 1, "event": "workflow_dispatch", "head_sha": pin["commit"],
        "head_branch": pin["ref"].removeprefix("refs/tags/"), "path": pin["workflow_path"], "repository": {"full_name": pin["repository"]},
        "head_repository": {"full_name": pin["repository"], "fork": False}, "actor": {"login": "justintanghx"},
        "triggering_actor": {"login": "justintanghx"}, "status": "completed" if completed else "in_progress",
        "conclusion": "success" if completed else None, "created_at": now, "updated_at": now, "display_title": title}
    if key == "stage" and f["changes"].get("wrong_host"):
        body["repository"]["full_name"] = gate.REPOSITORY
    return body


def ci_run(f):
    body = {"id": 903, "head_sha": f["value"]["source"]["commit"], "path": ".github/workflows/ci.yml", "run_attempt": 1,
        "event": "push", "status": "completed", "conclusion": "success", "repository": {"full_name": gate.REPOSITORY},
        "head_repository": {"full_name": gate.REPOSITORY, "fork": False}, "actor": {"login": "justintanghx"}, "triggering_actor": {"login": "justintanghx"}}
    if f["changes"].get("cross_source_ci"):
        body["head_sha"] = "f" * 40
    return body


def artifact(f, artifact_id):
    key = "root_signing" if artifact_id == f["root_artifact"] else "producer" if artifact_id == int(f["request"]["artifact_id"]) else "stage"
    run_id = f["root_run"] if key == "root_signing" else f["request"]["build_run_id"] if key == "producer" else f["stage_run"]
    raw = f["root_bytes"] if key == "root_signing" else f["producer_bytes"] if key == "producer" else f["package_bytes"]
    name = f"costflow-fixed-signed-{f['request']['artifact_id']}-{run_id}" if key == "root_signing" else "costflow-unsigned-product" if key == "producer" else f"costflow-derived-package-{run_id}-attempt1"
    pin, now = f["value"][key], datetime.now(UTC) - timedelta(minutes=4)
    body = {"id": artifact_id, "name": name, "size_in_bytes": len(raw), "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "expired": False, "created_at": now.isoformat().replace("+00:00", "Z"), "expires_at": (now + timedelta(hours=23)).isoformat().replace("+00:00", "Z"),
        "workflow_run": {"id": int(run_id), "head_sha": pin["commit"], "head_branch": pin["ref"].removeprefix("refs/tags/")}}
    if f["changes"].get("artifact_substitution") and key == "root_signing":
        body["digest"] = "sha256:" + "f" * 64
    return body


def test_original_api_root_acquisition_preserves_every_original_member(chain, tmp_path):
    root = owner.acquire_root(chain["value"], chain["root_run"], chain["root_artifact"], chain["root_digest"], chain["stage_run"], tmp_path / "acquired", time.monotonic() + 120)
    assert root["inventory"] == gate.inventory_rows(chain["prepared"]["payload"])
    assert (tmp_path / "acquired/root-artifact.zip").read_bytes() == chain["root_bytes"]
    assert (tmp_path / "acquired/producer-artifact.zip").read_bytes() == chain["producer_bytes"]
    assert all("Authorization" not in headers for url, headers in chain["api_calls"] if "storage.actions" in url)
    directory = tmp_path / "barrier"
    directory.mkdir()
    shutil.move(tmp_path / "acquired", directory / "input")
    ready = owner.root_preflight(chain["value"], directory, chain["root_run"], chain["root_artifact"], chain["root_digest"], time.monotonic() + 120)
    assert ready == {"root_ready": True, "acquisition_sha256": gate._sha256(directory / "input/acquisition.json")}
    chain["changes"]["replay"] = True
    with pytest.raises(gate.PreparationError) as rejected:
        owner.root_preflight(chain["value"], directory, chain["root_run"], chain["root_artifact"], chain["root_digest"], time.monotonic() + 120)
    assert rejected.value.code == "DERIVED_REPLAY"


@pytest.mark.parametrize("change,code", [("old_ci", "DERIVED_OLD_CI"), ("cross_source_ci", "DERIVED_SAME_SOURCE_CI"),
    ("missing_job", "DERIVED_SIX_JOBS"), ("wrong_host", "DERIVED_RUN"), ("replay", "DERIVED_REPLAY"),
    ("artifact_substitution", "DERIVED_ARTIFACT")])
def test_authenticated_api_source_history_job_and_artifact_rejections(chain, tmp_path, change, code):
    chain["changes"][change] = True
    with pytest.raises(gate.PreparationError) as rejected:
        owner.acquire_root(chain["value"], chain["root_run"], chain["root_artifact"], chain["root_digest"], chain["stage_run"], tmp_path / "rejected", time.monotonic() + 120)
    assert not (tmp_path / "rejected").exists()
    assert rejected.value.code == code


def test_default_profile_and_native_route_reject_before_credentials_or_output(tmp_path, monkeypatch):
    repository = Path(owner.__file__).resolve().parents[1]
    monkeypatch.setenv("COSTFLOW_SIGNING_LEAF_PFX_B64", "inert-private-sentinel")
    monkeypatch.setattr(owner.http, "HttpTransport", lambda: pytest.fail("default policy must not acquire API/token"))
    with pytest.raises(gate.PreparationError, match="Derived"):
        intake.consume_signed_package(repository / owner.POLICY, gate._sha256(repository / owner.POLICY), "1", 2, "a" * 64,
            tmp_path / "never-created", deadline=time.monotonic() + 60)
    assert not (tmp_path / "never-created").exists()


def successful_supervisor():
    # Explicit observed-process/native double; never an owner-issued receipt.
    return {"schema": "costflow.derived_supervisor.v1", "worker_pid": 100, "worker_start_ticks": 1,
        "worker_exit_code": 0, "worker_stopped": True, "job_empty": True, "job_closed": True,
        "roles": list(owner.ROLES), "private_references_released": True, "cancelled": False,
        "timed_out": False, "succeeded": True, "root_cleanup": {"confirmed": True, "mutation_known": True,
            "introduced_absent": True, "baseline_preserved": True, "store_closed": True, "preexisting": True,
            "created": False, "add": None, "add_error": None, "delete": False, "delete_error": None}}


def complete_chain(f, tmp_path, monkeypatch):
    prepared, assembled, value = f["prepared"], f["assembled"], f["value"]
    control = owner.ROOT
    raw_archive, raw_tool = b"inert package", b"inert vpk"
    lock_path = control / "scripts/cloud_velopack_tool_lock.json"
    lock = json.loads(lock_path.read_text())
    lock.update(package={"sha256": hashlib.sha256(raw_archive).hexdigest()})
    lock["members"]["tools/net8.0/any/vpk.dll"] = {"bytes": len(raw_tool), "sha256": hashlib.sha256(raw_tool).hexdigest()}
    document(lock_path, lock)
    value["implementation"]["code"] = {name: gate._sha256(control / name) for name in owner.CODE}
    f["descriptor"] = document(owner.activation_profile_path(), value)
    value = owner.policy(f["descriptor"])
    f["value"] = value
    scratch = Path(os.environ["RUNNER_TEMP"])
    directory = scratch / "costflow-derived-owner"
    directory.mkdir()
    deadline = time.monotonic() + 1200
    root = owner.acquire_root(value, f["root_run"], f["root_artifact"], f["root_digest"], f["stage_run"], directory / "input", deadline)
    (directory / "admissions").mkdir()
    (directory / "derived-claims").mkdir()
    profile, inner, outer = owner.plans(value, directory, root)
    f.update(directory=directory, calls=[], deadline=deadline)
    def verify(path, role, plan, *, deadline, owned=False, diagnostics=None):
        wrapper.budget(deadline)
        if diagnostics is not None:
            diagnostics["tree_cleanup_complete"] = True  # Explicit test-only process double.
        return {"verified": True, "role": role, **wrapper.identity(path)}
    monkeypatch.setattr(wrapper, "verify_signature", verify)
    class Peer:
        def readline(self, cap):
            role = owner.ROLES[len(f["calls"])]
            admitted = owner.admit_role(value, directory, role, deadline,
                expected_request_sha256=gate._sha256(directory / "pack/owner-results" / role / "request.json"))
            admission = Path(admitted["input"])
            approval = gate._json(Path(admitted["approval"]["path"]), admitted["approval"]["sha256"])
            manifest = gate._json(admission / "unsigned.json", admitted["manifest_sha256"])
            context = approval["context"]
            owner.verify_approval(value, manifest, approval, admitted["approval"]["sha256"], admission, context)
            output = scratch / "costflow-prepared-signing"
            name = owner.target(value, role)
            signed = put(output / "payload" / name, synthetic_signature((admission / "payload" / name).read_bytes()))
            record = {"path": name, "sha256": signed["sha256"], "signer": gate.SIGNER, "code_signing_eku": True,
                "authenticode": "Valid", "native_trust": True, "signtool_exit_code": 0,
                "timestamp": {"protocol": "RFC3161", "digest": "sha256", "verified": True,
                    "authority_certificate_sha256": "b" * 64, "utc": "2026-10-09T00:00:00Z"}}
            readback = {"schema": "costflow.cloud_signing_readback.v1", "source": value["source"],
                "unsigned_manifest_sha256": admitted["manifest_sha256"], "files": [{"path": name, **wrapper.identity(Path(signed["path"]))}], "signatures": [record]}
            readback_sha = document(output / "readback.json", readback)["sha256"]
            native = {"schema": "costflow.prepared_signing_result.v3", "stage": "complete", "succeeded": True,
                "source": value["source"], "approval_sha256": admitted["approval"]["sha256"],
                "unsigned_manifest_sha256": admitted["manifest_sha256"], "readback_sha256": readback_sha,
                "attempts": [{"path": name, "endpoint": value["timestamp"]["servers"][0], "exit_code": 0}],
                "cleanup": copy.deepcopy(wrapper.CLEANUP), "native_codes": copy.deepcopy(wrapper.NATIVE_CODES),
                "release_qualified": False, "promotion_allowed": False}
            document(output / "result.json", native)
            document(output / "context.json", context)
            owner.export_result(value, manifest, approval, admitted["approval"]["sha256"], admission, context,
                output, output / "wrapper-result.json")
            f["calls"].append(role)
            return json.dumps({"op": "signed", "role": role, "request_sha256": approval["request_sha256"], "native_exit_code": 0}) + "\n"
    monkeypatch.setattr(owner, "sys", SimpleNamespace(platform="win32", stdin=Peer()))
    native_owner = owner.DerivedNativeOwner(profile, {"path": str(outer), **wrapper.identity(outer)}, directory)
    monkeypatch.setattr(packer, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(packer.shutil, "which", lambda _: "inert-dotnet")
    def download(path, _lock, *, deadline):
        path.write_bytes(raw_archive)
    def extract(_archive, destination, _lock):
        put(destination / "vendor/update.exe", prepared["files"]["lib/app/Squirrel.exe"])
        put(destination / "tools/net8.0/any/vpk.dll", raw_tool)
        return destination / "tools/net8.0/any/vpk.dll"
    pack_calls = []
    f["pack_child_environments"] = []
    def command(args, cwd, child_env, *_args, **kwargs):
        assert not set(child_env) & {"GITHUB_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN", "COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"}
        if args[-1] == "--list-runtimes":
            return "Microsoft.NETCore.App 8.0.1"
        pack_calls.append(args)
        f["pack_child_environments"].append(child_env.copy())
        temporary = cwd / "vpk-temp/temp.1"
        shutil.copytree(prepared["temporary"], temporary)
        prepared.update(context=kwargs["wrapper_context"], temporary=temporary,
            stub=temporary / "PreprocessPackDirWin" / wrapper.STUB, plan_path=inner, plan=json.loads(inner.read_text()))
        assembled.update(context=prepared["context"], prepared=prepared, owner=native_owner)
        live_tests.packed(assembled, monkeypatch)
        return "inert tool exit, live checkpoint controllers exercised"
    monkeypatch.setattr(packer, "download_tool", download)
    monkeypatch.setattr(packer, "extract_locked_tool", extract)
    monkeypatch.setattr(packer, "command", command)
    readback = packer.pack_verified_payload(Path(root["directory"]) / "payload", value["source"]["release_version"],
        directory / "pack", root["inventory"], deadline=deadline, wrapper_checkpoint=inner,
        wrapper_checkpoint_sha256=gate._sha256(inner), full_setup_checkpoint=outer,
        full_setup_checkpoint_sha256=gate._sha256(outer), full_setup_completion=native_owner)
    assert len(pack_calls) == 1 and f["calls"] == list(owner.ROLES)
    assert sum(Path(call[0]).name == "ISCC.exe" for call in assembled["calls"]) == 1
    document(directory / "pack-readback.json", readback)
    document(directory / "supervisor.json", successful_supervisor())
    owner.publish(value, directory, deadline)
    f["package_bytes"] = zipped({"costflow-derived-package.zip": (directory / "costflow-derived-package.zip").read_bytes()})
    # Consumer extractor double independently copies the three closed public
    # inputs. The retained reader still parses listing/versions/byte identities.
    def consume_command(args, work, log, deadline, diagnostics):
        wrapper.budget(deadline)
        diagnostics["tree_cleanup_complete"] = True  # Explicit inert process API observation.
        diagnostic = {"CostFlow-Setup.exe": directory / "pack/packages" / wrapper.SETUP,
            "costflow_ca.cer": Path(value["assembly"]["ca"]["path"]), "InstallCert.ps1": control / full.INSTALL_SCRIPT}
        if "--data-version" in args:
            text = "6.4.0.1 (unicode)\n"
        elif "--list" in args:
            text = "".join(f"{path.stat().st_size} tmp\\{name}\r\n" for name, path in sorted(diagnostic.items()))
        else:
            output = Path(args[args.index("--output-dir") + 1]) / "tmp"
            output.mkdir()
            for name, path in diagnostic.items():
                shutil.copyfile(path, output / name)
            text = ""
        log.write_text(text)
        return text
    monkeypatch.setattr(full, "command", consume_command)
    monkeypatch.setattr(qa_trust, "PUBLIC_ROOT_SHA256", value["assembly"]["ca"]["sha256"])
    monkeypatch.setattr(qa_trust, "account_sid", lambda: "S-1-5-21-100-200-300-400")
    selected = {"schema": "costflow.qa_verification_trust_approval.v1", "enabled": True,
        "temporary_current_user_root_approved": True, "windows_rehearsal_qualified": True,
        "signing_allowed": False, "installer_execution_allowed": False, "machine_trust_allowed": False,
        "trusted_publisher_allowed": False, "source": value["source"], "implementation": value["implementation"],
        "profile_sha256": f["descriptor"]["sha256"], "root": json.loads((directory / "package-manifest.json").read_text())["root"],
        "qa_context": {"repository": owner.SIGNING_REPOSITORY, "event": "workflow_dispatch",
            "workflow_sha": os.environ["GITHUB_WORKFLOW_SHA"], "ref": os.environ["GITHUB_REF"],
            "run_id": os.environ["GITHUB_RUN_ID"], "actor": "justintanghx", "triggering_actor": "justintanghx", "attempt": 1,
            "account_sid": "S-1-5-21-100-200-300-400"},
        "public_root": value["assembly"]["ca"], "limits": qa_trust.LIMITS, "pending": []}
    f["qa_approval"] = document(qa_trust.approval_path(), selected)
    monkeypatch.setenv("COSTFLOW_QA_TRUST_APPROVAL_SHA256", f["qa_approval"]["sha256"])
    f["qa_stores"] = []
    def stores(approved, cutoff):
        scope = FakeVerificationRoot(approved, cutoff)
        f["qa_stores"].append(scope)
        return scope
    monkeypatch.setattr(qa_trust, "CurrentUserPublicRoot", stores)
    return f


class FakeVerificationRoot(qa_trust.CurrentUserPublicRoot):
    """Inert native API model of held contexts and independent persisted views."""
    def __init__(self, selected, deadline, *, preexisting=False):
        from collections import Counter

        self.deadline, self.closed, self.cleanup_result = deadline, False, None
        self.work_deadline, self.cleaning = deadline - qa_trust.LIMITS["cleanup_reserve_seconds"], False
        self.handle, self.captured, self.token = "Root", ("Root", 1), ("Root", 1)
        self.baseline = Counter({"inert existing root": 1})
        if preexisting:
            self.baseline[qa_trust.PUBLIC_ROOT_SHA256] = 1
        self.records = self.baseline + (Counter() if preexisting else Counter({qa_trust.PUBLIC_ROOT_SHA256: 1}))
        self.introduced, self.mutation_known = not preexisting, True
        self.deleted, self.freed, self.persisted_reads, self.events = [], [], 0, []
        self.delete_failure, self.close_failure = False, False
        self.api = SimpleNamespace(CertFreeCertificateContext=self.free,
            CertDeleteCertificateFromStore=self.delete, CertCloseStore=self.close_store)

    def free(self, captured):
        self.freed.append(captured)
        return True

    def delete(self, captured):
        self.events.append("delete")
        if self.delete_failure:
            return False
        self.deleted.append(captured)
        if captured == self.token:
            self.records[qa_trust.PUBLIC_ROOT_SHA256] -= 1
            self.records += type(self.records)()
        return True

    def close_store(self, handle, flags):
        self.events.append("close")
        return not self.close_failure

    def scan(self, *, retain=False):
        self.budget()
        self.events.append("auto_resync")
        return self.records.copy(), [self.token] * self.records[qa_trust.PUBLIC_ROOT_SHA256] if retain else []

    def persisted(self):
        self.budget()
        self.events.append("independent_readonly_resync")
        self.persisted_reads += 1
        return self.records.copy()


def test_authenticated_root_three_live_roles_one_compile_completed_package_intake(chain, tmp_path, monkeypatch):
    f = complete_chain(chain, tmp_path, monkeypatch)
    monkeypatch.setattr(wrapper, "Invocation", lambda *_: pytest.fail("completed QA intake must not restore/create Invocation"))
    monkeypatch.setattr(packer, "pack_verified_payload", lambda *_a, **_k: pytest.fail("QA must not repack"))
    output = intake.consume_signed_package(Path(f["descriptor"]["path"]), f["descriptor"]["sha256"], f["stage_run"], 904,
        hashlib.sha256(f["package_bytes"]).hexdigest(), tmp_path / "qa-intake", deadline=time.monotonic() + 120)
    assert set(output) == {"source", "version", "payload_dir", "packages_dir", "setup_path", "full_setup_path", "package_manifest", "intake_readback"}
    assert output["source"] == f["value"]["source"] and output["setup_path"].is_file() and output["full_setup_path"].is_file()
    assert json.loads(output["intake_readback"].read_text())["pack_calls"] == 0
    assert not list((f["directory"] / "pack/full-setup").glob("inno-owned-*"))


@pytest.mark.parametrize("change", ["wrong_native_host", "unknown_native_cleanup", "extra_target", "nested_setup_substitution", "replay", "cross_source_ci"])
def test_completed_intake_rejects_graph_and_authenticated_final_metadata(chain, tmp_path, monkeypatch, change):
    f = complete_chain(chain, tmp_path, monkeypatch)
    with zipfile.ZipFile(io.BytesIO(f["package_bytes"])) as outer:
        with zipfile.ZipFile(io.BytesIO(outer.read("costflow-derived-package.zip"))) as archive:
            blobs = {name: archive.read(name) for name in archive.namelist()}
    if change in {"replay", "cross_source_ci"}:
        f["changes"][change] = True
    else:
        if change == "wrong_native_host":
            for name in ("evidence/stub/approval.json", "evidence/stub/native/context.json"):
                value = json.loads(blobs[name])
                (value["context"] if "context" in value else value)["repository"] = gate.REPOSITORY
                blobs[name] = encoded(value)
        elif change == "unknown_native_cleanup":
            name = "evidence/stub/native/result.json"
            value = json.loads(blobs[name])
            value["cleanup"]["key_container_absent"] = False
            blobs[name] = encoded(value)
        elif change == "extra_target":
            name = "evidence/stub/unsigned.json"
            value = json.loads(blobs[name])
            value["sign_targets"].append("Unapproved.exe")
            value["files"].append({"path": "Unapproved.exe", "bytes": 1, "sha256": "a" * 64})
            blobs[name] = encoded(value)
        else:
            blobs["packages/CostFlow-win-Setup.exe"] = synthetic_signature(pe(b"substituted nested bundle"))
        manifest = json.loads(blobs.pop("package-manifest.json"))
        manifest["files"] = rows(blobs)
        blobs["package-manifest.json"] = encoded(manifest)
        f["package_bytes"] = zipped({"costflow-derived-package.zip": zipped(blobs)})
    destination = tmp_path / "rejected-consumer"
    with pytest.raises(gate.PreparationError):
        intake.consume_signed_package(Path(f["descriptor"]["path"]), f["descriptor"]["sha256"], f["stage_run"], 904,
            hashlib.sha256(f["package_bytes"]).hexdigest(), destination, deadline=time.monotonic() + 120)
    assert not (destination / "intake-readback.json").exists()


@pytest.mark.parametrize("field,value", [("GITHUB_REPOSITORY", gate.REPOSITORY), ("GITHUB_RUN_ATTEMPT", "2"),
    ("RUNNER_ENVIRONMENT", "self-hosted"), ("COSTFLOW_SIGNING_LEAF_PFX_B64", "inert-private-sentinel")])
def test_qa_host_and_private_environment_fail_before_api(chain, tmp_path, monkeypatch, field, value):
    monkeypatch.setenv(field, value)
    monkeypatch.setattr(owner.http, "HttpTransport", lambda: pytest.fail("intake must fail before authenticated acquisition"))
    with pytest.raises(gate.PreparationError) as rejected:
        intake.consume_signed_package(Path(chain["descriptor"]["path"]), chain["descriptor"]["sha256"], chain["stage_run"], 904,
            "a" * 64, tmp_path / "never-created", deadline=time.monotonic() + 60)
    assert rejected.value.code == ("DERIVED_QA_PRIVATE_ENV" if field.startswith("COSTFLOW_SIGNING") else "DERIVED_QA_HOST")


def test_original_deadline_exhaustion_rejects_before_token_and_output(chain, tmp_path, monkeypatch):
    monkeypatch.setattr(owner.http, "HttpTransport", lambda: pytest.fail("deadline must fail before API"))
    with pytest.raises(gate.PreparationError) as rejected:
        intake.consume_signed_package(Path(chain["descriptor"]["path"]), chain["descriptor"]["sha256"], chain["stage_run"], 904,
            "a" * 64, tmp_path / "never-created", deadline=time.monotonic() - 1)
    assert rejected.value.code == "WRAPPER_DEADLINE" and not (tmp_path / "never-created").exists()


@pytest.mark.parametrize("phase", ["outer", "verified"])
def test_each_intake_extraction_uses_the_original_deadline(chain, tmp_path, monkeypatch, phase):
    f = complete_chain(chain, tmp_path, monkeypatch)
    clock = [time.monotonic()]
    deadline = clock[0] + 120
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    original = owner.unzip
    calls = []
    def extract(path, destination, cap, *, deadline=None):
        calls.append(destination.name)
        assert deadline == clock[0] + 120
        if destination.name == phase:
            clock[0] = deadline + 1
        return original(path, destination, cap, deadline=deadline)
    monkeypatch.setattr(owner, "unzip", extract)
    destination = tmp_path / "expired-extraction"
    with pytest.raises(gate.PreparationError) as rejected:
        intake.consume_signed_package(Path(f["descriptor"]["path"]), f["descriptor"]["sha256"], f["stage_run"], 904,
            hashlib.sha256(f["package_bytes"]).hexdigest(), destination, deadline=deadline)
    assert rejected.value.code == "WRAPPER_DEADLINE"
    assert calls == (["outer"] if phase == "outer" else ["outer", "verified"])
    assert not (destination / phase).exists() and not (destination / "intake-readback.json").exists()


def test_extraction_checks_deadline_after_each_bounded_read(tmp_path, monkeypatch):
    path = tmp_path / "archive.zip"
    path.write_bytes(zipped({"payload.bin": b"x" * (2 * 1024 * 1024)}))
    clock, reads = [0], []
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    original = zipfile.ZipExtFile.read
    def read(stream, size=-1):
        reads.append(size)
        block = original(stream, size)
        clock[0] = 11
        return block
    monkeypatch.setattr(zipfile.ZipExtFile, "read", read)
    output = tmp_path / "partial"
    with pytest.raises(gate.PreparationError) as rejected:
        owner.unzip(path, output, 3 * 1024 * 1024, deadline=10)
    assert rejected.value.code == "WRAPPER_DEADLINE" and reads == [1024 * 1024]
    assert (output / "payload.bin").stat().st_size == 0


@pytest.mark.parametrize("change", ["oversized", "compressed_bomb", "duplicate_receipt", "duplicate_outer", "unknown_member"])
def test_embedded_root_metadata_rejected_before_receipt_decompression(chain, tmp_path, monkeypatch, change):
    f = complete_chain(chain, tmp_path, monkeypatch)
    with zipfile.ZipFile(io.BytesIO(f["package_bytes"])) as outer:
        with zipfile.ZipFile(io.BytesIO(outer.read("costflow-derived-package.zip"))) as archive:
            blobs = {name: archive.read(name) for name in archive.namelist()}
    with zipfile.ZipFile(io.BytesIO(blobs["input/root-artifact.zip"])) as outer:
        with zipfile.ZipFile(io.BytesIO(outer.read("costflow-fixed-result.zip"))) as archive:
            original = {name: archive.read(name) for name in archive.namelist()}
    if change in {"oversized", "compressed_bomb"}:
        original["readback.json"] = b" " * (gate.MAX_JSON + 1)
    elif change == "unknown_member":
        original["unapproved.json"] = b"{}"
    stream = io.BytesIO()
    compression = zipfile.ZIP_DEFLATED if change == "compressed_bomb" else zipfile.ZIP_STORED
    with zipfile.ZipFile(stream, "w", compression=compression) as archive:
        for name, raw in sorted(original.items()):
            archive.writestr(name, raw)
        if change == "duplicate_receipt":
            with pytest.warns(UserWarning, match="Duplicate name"):
                archive.writestr("readback.json", original["readback.json"])
    inner = stream.getvalue()
    if change == "compressed_bomb":
        assert len(inner) < gate.MAX_JSON // 10
    blobs["input/root-artifact.zip"] = zipped({"costflow-fixed-result.zip": inner})
    if change == "duplicate_outer":
        stream = io.BytesIO(blobs["input/root-artifact.zip"])
        with zipfile.ZipFile(stream, "a") as archive, pytest.warns(UserWarning, match="Duplicate name"):
            archive.writestr("costflow-fixed-result.zip", inner)
        blobs["input/root-artifact.zip"] = stream.getvalue()
    acquired = json.loads(blobs["evidence/acquisition.json"])
    acquired["root_archive"] = {"bytes": len(blobs["input/root-artifact.zip"]),
        "sha256": hashlib.sha256(blobs["input/root-artifact.zip"]).hexdigest()}
    blobs["evidence/acquisition.json"] = encoded(acquired)
    manifest = json.loads(blobs.pop("package-manifest.json"))
    manifest["files"] = rows(blobs)
    blobs["package-manifest.json"] = encoded(manifest)
    package = tmp_path / "altered.zip"
    package.write_bytes(zipped(blobs))
    directory = tmp_path / "verified-altered"
    owner.unzip(package, directory, f["value"]["limits"]["expanded_bytes"], deadline=f["deadline"])
    real_open, real_read = zipfile.ZipFile.open, zipfile.ZipFile.read
    def guarded_open(archive, name, *args, **kwargs):
        filename = name.filename if isinstance(name, zipfile.ZipInfo) else name
        if filename in owner.RECEIPTS:
            pytest.fail("invalid metadata must reject before opening any embedded receipt")
        return real_open(archive, name, *args, **kwargs)
    monkeypatch.setattr(zipfile.ZipFile, "open", guarded_open)
    def guarded_read(archive, name, *args, **kwargs):
        filename = name.filename if isinstance(name, zipfile.ZipInfo) else name
        if filename in owner.RECEIPTS or filename == "costflow-fixed-result.zip":
            pytest.fail("root verification must use bounded reads")
        return real_read(archive, name, *args, **kwargs)
    monkeypatch.setattr(zipfile.ZipFile, "read", guarded_read)
    with pytest.raises((gate.PreparationError, RuntimeError)) as rejected:
        owner.verify_package(f["value"], directory, f["deadline"])
    if change in {"oversized", "compressed_bomb"}:
        assert rejected.value.code == "DERIVED_ROOT_RECEIPT_CAP"
    elif change == "unknown_member":
        assert rejected.value.code == "DERIVED_ROOT_SCOPE"
    else:
        assert "overlapping immutable ZIP member" in str(rejected.value)


def test_bounded_member_read_rejects_stream_size_drift_and_expiry(monkeypatch):
    class Archive:
        def open(self, entry):
            return io.BytesIO(b"abcde")
    with pytest.raises(gate.PreparationError) as rejected:
        owner.read_zip_member(Archive(), SimpleNamespace(file_size=3), 3, time.monotonic() + 10)
    assert rejected.value.code == "DERIVED_ZIP_MEMBER_CAP"
    monkeypatch.setattr(time, "monotonic", lambda: 11)
    with pytest.raises(gate.PreparationError) as rejected:
        owner.read_zip_member(Archive(), SimpleNamespace(file_size=3), 3, 10)
    assert rejected.value.code == "WRAPPER_DEADLINE"


def test_latest_producer_is_rechecked_after_second_full_verification(chain, tmp_path, monkeypatch):
    f = complete_chain(chain, tmp_path, monkeypatch)
    original, calls = owner.verify_package, []
    def verify(value, directory, deadline, **kwargs):
        result = original(value, directory, deadline, **kwargs)
        calls.append(directory)
        if len(calls) == 2:
            f["changes"]["newer_producer"] = True
        return result
    monkeypatch.setattr(owner, "verify_package", verify)
    destination = tmp_path / "new-producer-at-barrier"
    with pytest.raises(gate.PreparationError) as rejected:
        intake.consume_signed_package(Path(f["descriptor"]["path"]), f["descriptor"]["sha256"], f["stage_run"], 904,
            hashlib.sha256(f["package_bytes"]).hexdigest(), destination, deadline=time.monotonic() + 120)
    assert rejected.value.code == "DERIVED_LATEST_PRODUCER" and len(calls) == 2
    assert not (destination / "intake-readback.json").exists()


@pytest.mark.parametrize("field,value", [("timed_out", True), ("cancelled", True), ("worker_stopped", False),
    ("job_empty", False), ("job_closed", False), ("private_references_released", False), ("worker_exit_code", 2), ("roles", ["stub", "setup"])])
def test_timeout_cancellation_unknown_process_cleanup_cannot_publish(field, value):
    receipt = successful_supervisor()
    receipt[field] = value
    with pytest.raises(gate.PreparationError) as rejected:
        owner.verify_supervisor(receipt)
    assert rejected.value.code == "DERIVED_SUPERVISOR_CLEANUP"


@pytest.mark.parametrize("field", ["confirmed", "mutation_known", "introduced_absent", "baseline_preserved", "store_closed"])
def test_unknown_root_cleanup_cannot_publish(field):
    receipt = successful_supervisor()
    receipt["root_cleanup"][field] = False
    with pytest.raises(gate.PreparationError) as rejected:
        owner.verify_supervisor(receipt)
    assert rejected.value.code == "DERIVED_ROOT_CLEANUP"


@pytest.mark.parametrize("role", owner.ROLES)
def test_new_profile_cannot_admit_additional_signing_target(chain, role):
    value = chain["value"]
    manifest = {"schema": "costflow.derived_wrapper_input.v1", "source": value["source"], "role": role,
        "files": [{"path": owner.target(value, role), "bytes": 1, "sha256": "a" * 64},
            {"path": "Unapproved.exe", "bytes": 1, "sha256": "b" * 64}], "sign_targets": [owner.target(value, role), "Unapproved.exe"],
        "dependency": {"bytes": 1, "sha256": "a" * 64}, "source_archive": {"bytes": 1, "sha256": "b" * 64},
        "stage_run_id": chain["stage_run"], "request_sha256": "c" * 64}
    with pytest.raises(gate.PreparationError) as rejected:
        owner.contract(value, manifest)
    assert rejected.value.code == "DERIVED_TARGET_SCOPE"


def test_public_children_only_receive_explicit_ordinary_environment():
    environ = {key: "inert-private-sentinel" for key in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD",
        "GITHUB_TOKEN", "GH_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN", "SIGNING_CUSTOM_SECRET", "AWS_SECRET_ACCESS_KEY")}
    environ["PATH"] = "/public/tools"
    environ["RUNNER_TEMP"] = "/unapproved/public-temp"
    child = packer.child_environment(environ)
    assert not any(value == "inert-private-sentinel" for value in child.values())
    assert child["PATH"] == "/public/tools"
    assert "RUNNER_TEMP" not in child


def test_native_private_core_and_key_root_lifecycle_bytes_are_unchanged():
    repository = Path(owner.__file__).resolve().parents[1]
    original = subprocess.run(["git", "show", "1aebadb2791d02b3808f4019a5d35a89d3e99564:scripts/Invoke-PreparedSigning.ps1"],
        cwd=repository, check=True, stdout=subprocess.PIPE).stdout
    candidate = (repository / "scripts/Invoke-PreparedSigning.ps1").read_bytes()
    start = b"$namedKeyCode = @'"
    # C#, signing, key/certificate handles and original finally cleanup remain
    # literal unchanged bytes; only public route/child policy is added above it.
    assert original.split(start, 1)[1] == candidate.split(start, 1)[1]
    for name in ("scripts/CostFlowCurrentUserRoot.cs", "scripts/cloud_signing_policy.json", "scripts/cloud_wrapper_signing_policy.disabled.json"):
        baseline = subprocess.run(["git", "show", "1aebadb2791d02b3808f4019a5d35a89d3e99564:" + name], cwd=repository,
            check=True, stdout=subprocess.PIPE).stdout
        assert (repository / name).read_bytes() == baseline


@pytest.mark.parametrize("change", ["valid", "altered_code", "altered_profile", "wrong_location", "tracked_activation", "dirty_source"])
def test_clean_implementation_and_independently_bound_external_profile(chain, tmp_path, monkeypatch, change):
    repository = owner.ROOT
    commands = [["init", "-q"], ["add", "."], ["-c", "user.name=Offline Fixture",
        "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "inert clean source"]]
    for args in commands:
        subprocess.run(["git", "-C", str(repository), *args], check=True, capture_output=True)
    value = json.loads(encoded(chain["value"]))
    value["implementation"].update(
        commit=subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"]).decode().strip(),
        tree=subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD^{tree}"]).decode().strip())
    descriptor = document(owner.activation_profile_path(), value)
    approved = owner.policy(descriptor)
    monkeypatch.setattr(owner.sys, "platform", "win32")  # Explicit offline host double.
    monkeypatch.setattr(full, "tools", lambda _: None)  # No native tool execution.
    if change == "valid":
        assert owner.controller_preflight(approved) == {"preflight": True}
        assert subprocess.check_output(["git", "-C", str(repository), "status", "--porcelain"]) == b""
        assert not Path(descriptor["path"]).is_relative_to(repository)
        assert json.loads((repository / owner.POLICY).read_text())["enabled"] is False
        return
    if change == "altered_code":
        path = repository / owner.INTAKE
        path.write_bytes(path.read_bytes() + b"\n# changed code\n")
        expected = "DERIVED_CODE_DRIFT"
    elif change == "altered_profile":
        path = Path(descriptor["path"])
        path.write_bytes(path.read_bytes() + b"\n")
        expected = "WRAPPER_BYTE_DRIFT"
    elif change in {"wrong_location", "tracked_activation"}:
        descriptor = document(repository / owner.POLICY if change == "tracked_activation" else tmp_path / "wrong-profile.json", value)
        expected = "DERIVED_PROFILE_LOCATION" if change == "tracked_activation" else "DERIVED_POLICY_PATH"
    else:
        (repository / "unreviewed.txt").write_text("inert dirty file")
        expected = "DERIVED_IMPLEMENTATION_GIT"
    with pytest.raises(gate.PreparationError) as rejected:
        if change in {"wrong_location", "tracked_activation"}:
            owner.policy(descriptor)
        else:
            owner.controller_preflight(approved)
    assert rejected.value.code == expected


@pytest.mark.parametrize("preexisting", [False, True])
def test_qa_root_is_restored_before_intake_returns(chain, tmp_path, monkeypatch, preexisting):
    f = complete_chain(chain, tmp_path, monkeypatch)
    def acquire(selected, deadline):
        assert f["api_calls"] and any("ci.yml/runs" in url for url, _ in f["api_calls"])
        assert any("cloud-unsigned-generic.yml/runs" in url for url, _ in f["api_calls"])
        stores = FakeVerificationRoot(selected, deadline, preexisting=preexisting)
        f["qa_stores"].append(stores)
        return stores
    monkeypatch.setattr(qa_trust, "CurrentUserPublicRoot", acquire)
    destination = tmp_path / "qa-completed-trust"
    output = intake.consume_signed_package(Path(f["descriptor"]["path"]), f["descriptor"]["sha256"], f["stage_run"], 904,
        hashlib.sha256(f["package_bytes"]).hexdigest(), destination, deadline=time.monotonic() + 120)
    stores = f["qa_stores"][0]
    assert stores.closed and stores.records == stores.baseline and stores.persisted_reads == 1
    assert len(stores.deleted) == (0 if preexisting else 1)
    receipt = json.loads((destination / "qa-trust-readback.json").read_text())
    assert receipt["confirmed"] and receipt["baseline_preserved"] and receipt["introduced_absent"]
    assert receipt["preexisting"] is preexisting and receipt["verifier_processes"] == 14
    assert wrapper.identity(destination / "qa-trust-readback.json") == json.loads(output["intake_readback"].read_text())["qa_trust"]


@pytest.mark.parametrize("change,code", [("disabled", "QA_TRUST_DISABLED"), ("owner_approval", "QA_TRUST_DISABLED"),
    ("wrong_account", "QA_TRUST_ACCOUNT"), ("wrong_run", "QA_TRUST_QA_CONTEXT"),
    ("bool_attempt", "QA_TRUST_QA_CONTEXT"),
    ("wrong_profile", "QA_TRUST_PROVENANCE"), ("wrong_root", "QA_TRUST_PROVENANCE"),
    ("publisher", "QA_TRUST_AUTHORITY"), ("machine", "QA_TRUST_AUTHORITY"),
    ("signing", "QA_TRUST_AUTHORITY"), ("altered_bytes", "JSON_SHA256_MISMATCH")])
def test_qa_trust_requires_its_own_exact_bounded_approval_before_native_api(chain, tmp_path, monkeypatch, change, code):
    f = complete_chain(chain, tmp_path, monkeypatch)
    path = Path(f["qa_approval"]["path"])
    selected = json.loads(path.read_text())
    if change == "disabled":
        monkeypatch.delenv("COSTFLOW_QA_TRUST_APPROVAL_SHA256")
    elif change == "altered_bytes":
        path.write_bytes(path.read_bytes() + b"\n")
    else:
        if change == "owner_approval":
            selected = f["value"]
        elif change == "wrong_account":
            selected["qa_context"]["account_sid"] += "-1"
        elif change == "wrong_run":
            selected["qa_context"]["run_id"] = "99999"
        elif change == "bool_attempt":
            selected["qa_context"]["attempt"] = True
        elif change == "wrong_profile":
            selected["profile_sha256"] = "a" * 64
        elif change == "wrong_root":
            selected["root"]["root_artifact_sha256"] = "a" * 64
        else:
            selected[{"publisher": "trusted_publisher_allowed", "machine": "machine_trust_allowed", "signing": "signing_allowed"}[change]] = True
        monkeypatch.setenv("COSTFLOW_QA_TRUST_APPROVAL_SHA256", document(path, selected)["sha256"])
    monkeypatch.setattr(qa_trust, "CurrentUserPublicRoot", lambda *_: pytest.fail("approval must precede native store API"))
    destination = tmp_path / "qa-approval-rejected"
    with pytest.raises(gate.PreparationError) as rejected:
        intake.consume_signed_package(Path(f["descriptor"]["path"]), f["descriptor"]["sha256"], f["stage_run"], 904,
            hashlib.sha256(f["package_bytes"]).hexdigest(), destination, deadline=time.monotonic() + 120)
    assert rejected.value.code == code and not (destination / "intake-readback.json").exists()


@pytest.mark.parametrize("change", ["replaced", "delete_failure", "close_failure", "persisted_drift", "live_process"])
def test_qa_native_api_unknown_cleanup_withholds_intake(chain, tmp_path, monkeypatch, change):
    f = complete_chain(chain, tmp_path, monkeypatch)
    original = owner.verify_package
    calls = []
    def verify(value, directory, deadline, **kwargs):
        result = original(value, directory, deadline, **kwargs)
        calls.append(directory)
        stores = f["qa_stores"][0]
        if len(calls) == 2:
            if change == "replaced":
                stores.token = ("Root", 2)
            elif change in {"delete_failure", "close_failure"}:
                setattr(stores, change, True)
            elif change == "persisted_drift":
                persisted = stores.persisted
                def changed():
                    rows = persisted()
                    rows["inert foreign change"] += 1
                    return rows
                stores.persisted = changed
            else:
                kwargs["process_diagnostics"][-1]["tree_cleanup_complete"] = False
        return result
    monkeypatch.setattr(owner, "verify_package", verify)
    destination = tmp_path / "qa-cleanup-rejected"
    with pytest.raises(gate.PreparationError) as rejected:
        intake.consume_signed_package(Path(f["descriptor"]["path"]), f["descriptor"]["sha256"], f["stage_run"], 904,
            hashlib.sha256(f["package_bytes"]).hexdigest(), destination, deadline=time.monotonic() + 120)
    assert rejected.value.code == "QA_TRUST_CLEANUP" and not (destination / "intake-readback.json").exists()
    stores = f["qa_stores"][0]
    if change in {"replaced", "live_process"}:
        assert not stores.deleted and stores.records[qa_trust.PUBLIC_ROOT_SHA256] == 1
    assert stores.closed and not stores.cleanup_result["confirmed"]


def test_native_qa_resync_and_persisted_api_use_only_current_user_root():
    from collections import Counter

    calls = []
    scope = object.__new__(qa_trust.CurrentUserPublicRoot)
    scope.deadline, scope.closed, scope.handle = time.monotonic() + 30, False, 10
    scope.work_deadline, scope.cleaning = scope.deadline, False
    scope.api = SimpleNamespace(
        CertControlStore=lambda *args: calls.append(("control", *args)) or True,
        CertOpenStore=lambda *args: calls.append(("open", *args)) or 20,
        CertCloseStore=lambda *args: calls.append(("close", *args)) or True)
    scope.enumerate = lambda handle, retain=False: (Counter({"inert baseline": 1}), [])
    scope.scan(retain=True)
    scope.persisted()
    assert calls == [("control", 10, 0, 4, None),
        ("open", 10, 0, None, 0x00010000 | 0x00004000 | 0x00008000, "Root"),
        ("control", 20, 0, 1, None), ("close", 20, 0)]


@pytest.mark.parametrize("has_private_key", [False, True])
def test_native_qa_public_context_hold_checks_all_private_key_properties(monkeypatch, has_private_key):
    import ctypes

    raw = b"explicit inert public native DER observation"
    monkeypatch.setattr(qa_trust, "PUBLIC_ROOT_SHA256", hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(ctypes, "set_last_error", lambda _: None, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 0x80092004, raising=False)
    data = ctypes.create_string_buffer(raw)
    context = qa_trust.CurrentUserPublicRoot.Context(1, ctypes.addressof(data), len(raw), None, None)
    captured = ctypes.addressof(context)
    observations = iter([captured, 0])
    props = []
    scope = object.__new__(qa_trust.CurrentUserPublicRoot)
    scope.deadline, scope.closed = time.monotonic() + 30, False
    scope.work_deadline, scope.cleaning = scope.deadline, False
    scope.api = SimpleNamespace(
        CertEnumCertificatesInStore=lambda *_: next(observations),
        CertGetCertificateContextProperty=lambda _context, prop, *_: props.append(prop) or has_private_key,
        CertDuplicateCertificateContext=lambda pointer: pointer,
        CertFreeCertificateContext=lambda _: True)
    if has_private_key:
        with pytest.raises(gate.PreparationError) as rejected:
            scope.enumerate(10, retain=True)
        assert rejected.value.code == "QA_TRUST_PUBLIC_CONTEXT_HAS_KEY" and props == [1]
        return
    rows, held = scope.enumerate(10, retain=True)
    assert rows == {qa_trust.PUBLIC_ROOT_SHA256: 1} and held == [captured]
    assert props == [1, 2, 5, 78]


def test_streamed_payload_hash_obeys_the_same_deadline(monkeypatch):
    clock = [0]
    class Slow(io.BytesIO):
        def read(self, size):
            clock[0] = 11
            return super().read(size)
    archive = SimpleNamespace(open=lambda _: Slow(b"inert payload"))
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    with pytest.raises(gate.PreparationError) as rejected:
        owner.zip_member_digest(archive, SimpleNamespace(file_size=13), 10)
    assert rejected.value.code == "WRAPPER_DEADLINE"


@pytest.mark.parametrize("preexisting", [False, True])
def test_native_root_constructor_adds_new_or_holds_preexisting_api_context(tmp_path, monkeypatch, preexisting):
    import ctypes
    from collections import Counter

    raw = b"explicit inert public DER; no real store or certificate"
    ca = put(tmp_path / "inert-ca.cer", raw)
    pin = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(qa_trust, "PUBLIC_ROOT_SHA256", pin)
    monkeypatch.setattr(qa_trust, "public_der", lambda _: raw)  # Explicit public DER/native API double.
    records = Counter({"inert existing root": 1})
    if preexisting:
        records[pin] = 1
    baseline, calls = records.copy(), []
    def opened(*args):
        calls.append(("open", args[3], args[4]))
        return 100
    def add(_store, encoding, _buffer, size, disposition, captured):
        calls.append(("add", encoding, size, disposition))
        ctypes.cast(captured, ctypes.POINTER(ctypes.c_void_p)).contents.value = 200
        records[pin] += 1
        return True
    def delete(context):
        calls.append(("delete", context))
        records[pin] -= 1
        records.update()  # The real enumeration omits zero rows.
        if records[pin] == 0:
            del records[pin]
        return True
    api = SimpleNamespace(CertOpenStore=opened, CertAddEncodedCertificateToStore=add,
        CertDeleteCertificateFromStore=delete,
        CertControlStore=lambda _handle, _flags, control, _arg: calls.append(("resync", control)) or True,
        CertFreeCertificateContext=lambda _: True, CertCloseStore=lambda *_: True,
        CertEnumCertificatesInStore=lambda *_: None, CertDuplicateCertificateContext=lambda value: value,
        CertGetCertificateContextProperty=lambda *_: False)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: api, raising=False)
    def enumerate(_self, _handle, *, retain=False):
        return records.copy(), [200] if retain and records[pin] else []
    monkeypatch.setattr(qa_trust.CurrentUserPublicRoot, "enumerate", enumerate)
    stores = qa_trust.CurrentUserPublicRoot({"public_root": ca}, time.monotonic() + 60)
    assert stores.introduced is (not preexisting) and stores.captured == 200
    result = stores.cleanup(processes_closed=True)
    assert result["confirmed"] and records == baseline
    assert sum(row[0] == "add" for row in calls) == (0 if preexisting else 1)
    assert sum(row[0] == "delete" for row in calls) == (0 if preexisting else 1)
    assert all(row[2] == "Root" and row[1] & 0x00010000 and not row[1] & 0x00020000
        for row in calls if row[0] == "open")
    assert ("resync", 1) in calls


@pytest.mark.parametrize("profile", ["external", "default", "wrong_location"])
def test_actual_ps_owner_parameter_binding_stops_at_disabled_guard(tmp_path, profile):
    pwsh = shutil.which("pwsh")
    assert pwsh is not None, "PS7 required for actual parameter binding"
    repository = Path(owner.__file__).resolve().parents[1]
    template = repository / owner.POLICY
    scratch = tmp_path / "public-temp"
    path = scratch / "costflow-derived-approval/profile.json"
    path.parent.mkdir(parents=True)
    shutil.copyfile(template, path)
    args = [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(repository / owner.SUPERVISOR)]
    if profile != "default":
        args += ["-PolicyPath", str(path if profile == "external" else template)]
    args += ["-PolicySha256", gate._sha256(path if profile == "external" else template)]
    env = packer.child_environment(os.environ)
    env.update(RUNNER_TEMP=str(scratch))
    env.update({key: os.environ[key] for key in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME") if key in os.environ})
    result = subprocess.run(args, env=env, capture_output=True, timeout=20)
    assert result.returncode != 0
    message = result.stderr.decode()
    assert ("Derived external approval location differs" if profile == "wrong_location"
        else "Derived package stage disabled") in message
    assert not (scratch / "costflow-derived-owner").exists()


def test_actual_ps_checker_process_gets_only_validated_derived_temp(chain, tmp_path):
    pwsh = shutil.which("pwsh")
    assert pwsh is not None, "PS7 required for actual checker child"
    probe = tmp_path / "inert-public-checker.py"
    probe.write_text("import json,os,sys\nfrom pathlib import Path\n"
        "sys.path.insert(0,sys.argv[1])\nfrom scripts import cloud_derived_package_owner as owner\n"
        "from scripts import release_signing_preflight as gate\n"
        "gate.SIGNER['root_sha256']=" + repr(chain["value"]["signer"]["root_sha256"]) + " # Explicit inert CA fixture only.\n"
        "p=Path(sys.argv[2]); value=owner.policy({'path':str(p),'bytes':p.stat().st_size,'sha256':sys.argv[3]})\n"
        "print(json.dumps({'profile':owner.profile_descriptor(value)['path'],'environment':sorted(os.environ)}))\n")
    approval = tmp_path / "inert-checker-approval.json"
    approval.write_text(json.dumps({"implementation": {"code": {name: gate._sha256(owner.ROOT / name) for name in owner.CODE}},
        "verification_tools": {"python": {"path": sys.executable, **wrapper.identity(Path(sys.executable))}}}))
    harness = tmp_path / "public-checker-harness.ps1"
    harness.write_text("param($Engine,$Repo,$Approval,$Checker,$Profile,$Sha,$PublicTemp)\n"
        "$ErrorActionPreference='Stop'; Set-StrictMode -Version Latest\n"
        "$tokens=$null; $errors=$null; $ast=[Management.Automation.Language.Parser]::ParseFile($Engine,[ref]$tokens,[ref]$errors)\n"
        "if ($errors.Count) { throw 'source parse failed' }\n"
        "$wanted=@('Hash-File','Owner-WaitMs','Set-PublicChildEnvironment','Check-Python')\n"
        "$functions=$ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in $wanted},$true)\n"
        "if ($functions.Count -ne 4) { throw 'exact functions required' }\n"
        "foreach ($function in $functions) { Invoke-Expression $function.Extent.Text }\n"
        "$repo=$Repo; $approved=Get-Content -LiteralPath $Approval -Raw|ConvertFrom-Json; $checker=$Checker\n"
        "$WrapperMode=$true; $DerivedWrapperMode=$true; $derivedPublicTemp=$PublicTemp\n"
        "$DerivedDeadline=([Diagnostics.Stopwatch]::GetTimestamp()/[double][Diagnostics.Stopwatch]::Frequency)+20\n"
        "Check-Python @($Repo,$Profile,$Sha)\n"
        "$start=[Diagnostics.ProcessStartInfo]::new(); Set-PublicChildEnvironment $start\n"
        "if ($start.Environment.ContainsKey('RUNNER_TEMP')) { throw 'legacy environment widened' }\n")
    env = packer.child_environment(os.environ)
    env.update(RUNNER_TEMP=os.environ["RUNNER_TEMP"], COSTFLOW_SIGNING_LEAF_PFX_B64="inert-private-sentinel",
        GITHUB_TOKEN="inert-private-sentinel", COSTFLOW_SOURCE_READ_TOKEN="inert-private-sentinel")
    env.update({key: os.environ[key] for key in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME") if key in os.environ})
    result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(harness),
        str(owner.ROOT / "scripts/Invoke-PreparedSigning.ps1"), str(owner.ROOT), str(approval), str(probe),
        chain["descriptor"]["path"], chain["descriptor"]["sha256"], os.environ["RUNNER_TEMP"]], env=env,
        capture_output=True, timeout=25)
    assert result.returncode == 0, result.stderr.decode()
    result = json.loads(result.stdout)
    assert result["profile"] == chain["descriptor"]["path"] and "RUNNER_TEMP" in result["environment"]
    assert not set(result["environment"]) & {"GITHUB_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN", "COSTFLOW_SIGNING_LEAF_PFX_B64"}


@pytest.mark.parametrize("forward_temp", [True, False])
def test_actual_vpk_child_callback_routes_external_derived_profile(chain, tmp_path, monkeypatch, forward_temp):
    f = complete_chain(chain, tmp_path, monkeypatch)
    env = f["pack_child_environments"][0].copy()  # Actual packer's merged child environment.
    assert env["RUNNER_TEMP"] == os.environ["RUNNER_TEMP"]
    if not forward_temp:
        del env["RUNNER_TEMP"]
    context = f["directory"] / "pack/wrapper-context.json"
    callback = tmp_path / "inert-callback.py"
    callback.write_text("import json,os,sys\nsys.path.insert(0,sys.argv[1])\n"
        "from scripts import cloud_wrapper_checkpoint as wrapper,cloud_wrapper_live_owner as live\n"
        "from scripts import cloud_derived_package_owner as derived\n"
        "from scripts import release_signing_preflight as gate\n"
        "gate.SIGNER['root_sha256']=" + repr(f["value"]["signer"]["root_sha256"]) + " # Explicit inert CA fixture only.\n"
        "assert not wrapper._INVOCATIONS\n"
        "context=wrapper.read_context(sys.argv[2],sys.argv[3]); descriptor=context['plan_value']['owner_policy']\n"
        "module=live.implementation(descriptor); value=module.policy(descriptor)\n"
        "assert module is derived\n"
        "print(json.dumps({'profile':derived.profile_descriptor(value)['path'],'environment':sorted(os.environ)}))\n")
    vpk = tmp_path / "inert-vpk.py"
    vpk.write_text("import subprocess,sys\n"
        "result=subprocess.run([sys.executable,'-I','-B',*sys.argv[1:]],check=False)\n"
        "raise SystemExit(result.returncode)\n")
    result = subprocess.run([sys.executable, "-I", "-B", str(vpk), str(callback), str(owner.ROOT),
        str(context), gate._sha256(context)], env=env, cwd=owner.ROOT, capture_output=True, timeout=20)
    if not forward_temp:
        assert result.returncode != 0 and b"LIVE_OWNER_POLICY_PATH" in result.stderr
        return
    assert result.returncode == 0, result.stderr.decode()
    readback = json.loads(result.stdout)
    assert readback["profile"] == f["descriptor"]["path"] and "RUNNER_TEMP" in readback["environment"]
    assert not set(readback["environment"]) & {"GITHUB_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN", "COSTFLOW_SIGNING_LEAF_PFX_B64"}


@pytest.mark.parametrize("preexisting", [False, True])
@pytest.mark.parametrize("boundary", ["verification", "terminal_api"])
def test_expired_verification_deadline_restores_root_inside_original_budget(chain, tmp_path, monkeypatch, preexisting, boundary):
    f = complete_chain(chain, tmp_path, monkeypatch)
    def acquire(selected, deadline):
        stores = FakeVerificationRoot(selected, deadline, preexisting=preexisting)
        f["qa_stores"].append(stores)
        return stores
    monkeypatch.setattr(qa_trust, "CurrentUserPublicRoot", acquire)
    original = owner.verify_package
    def expire(stores, deadline):
        assert deadline == stores.work_deadline == stores.deadline - 30
        monkeypatch.setattr(time, "monotonic", lambda: deadline)  # Real expired work boundary, total still open.
        wrapper.budget(deadline)
    def verify(value, directory, deadline, **kwargs):
        result = original(value, directory, deadline, **kwargs)
        if boundary == "verification":
            expire(f["qa_stores"][0], deadline)
        return result
    monkeypatch.setattr(owner, "verify_package", verify)
    authenticate = owner.authenticate_producer
    def terminal(api, request):
        if boundary == "terminal_api" and f["qa_stores"]:
            assert len(f["qa_stores"][0].events) >= 2
            expire(f["qa_stores"][0], api.deadline)
        return authenticate(api, request)
    monkeypatch.setattr(owner, "authenticate_producer", terminal)
    destination = tmp_path / "qa-work-timeout"
    total = time.monotonic() + 120
    with pytest.raises(gate.PreparationError) as rejected:
        intake.consume_signed_package(Path(f["descriptor"]["path"]), f["descriptor"]["sha256"], f["stage_run"], 904,
            hashlib.sha256(f["package_bytes"]).hexdigest(), destination, deadline=total)
    assert rejected.value.code == "WRAPPER_DEADLINE"
    stores = f["qa_stores"][0]
    assert stores.cleanup_result["confirmed"] and stores.records == stores.baseline
    assert len(stores.deleted) == (0 if preexisting else 1) and stores.closed
    assert time.monotonic() < total and not (destination / "intake-readback.json").exists()


def test_qa_rejects_insufficient_cleanup_reserve_before_native_api(chain, tmp_path, monkeypatch):
    f = complete_chain(chain, tmp_path, monkeypatch)
    monkeypatch.setattr(qa_trust, "CurrentUserPublicRoot", lambda *_: pytest.fail("no reserve, no native store"))
    with pytest.raises(gate.PreparationError) as rejected:
        intake.consume_signed_package(Path(f["descriptor"]["path"]), f["descriptor"]["sha256"], f["stage_run"], 904,
            hashlib.sha256(f["package_bytes"]).hexdigest(), tmp_path / "qa-no-reserve", deadline=time.monotonic() + 20)
    assert rejected.value.code == "WRAPPER_DEADLINE"


def test_expired_total_budget_never_confirms_or_deletes_root(monkeypatch):
    stores = FakeVerificationRoot({}, 120)
    monkeypatch.setattr(time, "monotonic", lambda: 120)
    result = stores.cleanup(processes_closed=True)
    assert not result["confirmed"] and result["failure_code"] == "QA_TRUST_DEADLINE"
    assert not stores.deleted and stores.closed


def test_native_cleanup_overrun_is_not_reported_confirmed(monkeypatch):
    stores = FakeVerificationRoot({}, 120)
    clock = [100]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    close = stores.api.CertCloseStore
    def closed(handle, flags):
        clock[0] = 120
        return close(handle, flags)
    stores.api.CertCloseStore = closed
    result = stores.cleanup(processes_closed=True)
    assert stores.records == stores.baseline and stores.deleted and stores.closed
    assert not result["confirmed"] and result["failure_code"] == "QA_TRUST_DEADLINE"
