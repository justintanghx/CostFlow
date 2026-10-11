"""Disabled derived-package owner: authenticated EXE root, one live pack, three roles.

GitHub records are acquired here, never supplied as an authenticated dictionary.
The private PowerShell supervisor is the only native signer. This module and all
pack/compiler/verifier children run with public environments. No resume API exists.
"""
# Standalone -I entry must bind its own repository before importing scripts.
# ruff: noqa: E402
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import shutil
import sys
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import cloud_release_assets as http
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import cloud_wrapper_signing as legacy
from scripts import release_signing_preflight as gate
from scripts.cloud_wrapper_live_owner import PreparedNativeOwner

MODULE = "scripts/cloud_derived_package_owner.py"
SUPERVISOR = "scripts/Invoke-DerivedPackageOwner.ps1"
INTAKE = "scripts/cloud_signed_package_intake.py"
POLICY = "scripts/cloud_derived_package_policy.disabled.json"
CODE = legacy.CODE - {legacy.MODULE, legacy.POLICY} | {
    MODULE, SUPERVISOR, INTAKE, legacy.MODULE, "scripts/cloud_windows_acceptance.py", "scripts/cloud_wrapper_live_owner.py",
    "scripts/cloud_full_setup.py", "scripts/build_full_setup.py", "scripts/read_inno_payload.py",
    "scripts/cloud_release_assets.py", "scripts/cloud_signing_trust.py",
    "scripts/cloud_inno_compiler_lock.json", "scripts/cloud_inno_extract_windows_lock.json",
    "scripts/cloud_velopack_tool_lock.json", "installer/CostFlow-Full-Setup.iss",
    "velopack_poc/InstallCert.ps1", "scripts/CostFlowCurrentUserRoot.cs",
    "scripts/cloud_qa_verification_trust.py", "scripts/cloud_qa_verification_approval.disabled.json",
}
SIGNING_REPOSITORY = "justintanghx/CostFlow-Signing"
ROLES = ("stub", "setup", "full_setup")
RECEIPTS = set("request authority context request-policy approval unsigned-manifest normalized-input readback result root-result supervisor private-diagnostic synthetic-profile".split())
RECEIPTS = {name + ".json" for name in RECEIPTS}
FALSE = {"release_qualified": False, "promotion_allowed": False,
         "installer_executed": False, "product_acceptance_qualified": False}


def require(condition, code):
    gate._require(condition, "Derived package rejected", "DERIVED_" + code)


def canonical(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def activation_profile_path():
    root = Path(os.environ.get("RUNNER_TEMP", ""))
    require(root.is_absolute() and ".." not in root.parts
        and not root.is_relative_to(ROOT), "PROFILE_LOCATION")
    return root / "costflow-derived-approval/profile.json"


def profile_location(path):
    if path == ROOT / POLICY:
        return True  # The checked-in template remains disabled.
    return path == activation_profile_path()


class ApprovedProfile(dict):
    """Runtime binding to independently approved bytes outside the source tree."""
    def __init__(self, value, descriptor):
        super().__init__(value)
        self.descriptor = json.loads(json.dumps(descriptor))


def policy(descriptor):
    path = wrapper.bound(descriptor)
    require(profile_location(path), "POLICY_PATH")
    value = gate._json(path, descriptor["sha256"])
    check_policy(value)
    require(path == activation_profile_path(), "PROFILE_LOCATION")
    return ApprovedProfile(value, descriptor)


def profile_descriptor(value):
    require(type(value) is ApprovedProfile, "PROFILE_BINDING")
    require(policy(value.descriptor) == value, "PROFILE_DRIFT")
    return json.loads(json.dumps(value.descriptor))


def public_temp(descriptor):
    approved = policy(descriptor)
    return str(Path(profile_descriptor(approved)["path"]).parent.parent)


def check_policy(value):
    # First operation at every public/native entry; no credential or output access.
    require(all(value.get(k) is True for k in
        ("enabled", "signing_allowed", "key_handoff_approved", "package_assembly_approved",
         "fixed_stage_approved", "windows_rehearsal_qualified")), "DISABLED")
    require(value.get("temporary_root_approved") is True, "ROOT_DISABLED")
    require(set(value) == {"schema", "enabled", "signing_allowed", "key_handoff_approved",
        "package_assembly_approved", "fixed_stage_approved", "windows_rehearsal_qualified", "temporary_root_approved",
        "source", "producer", "root_signing", "stage", "implementation", "ci_sha256",
        "signer", "timestamp", "verification_tools", "custody", "assembly", "limits",
        "promotion_allowed", "pending"} and value["schema"] == "costflow.derived_package_policy.v1"
        and value["promotion_allowed"] is False and value["pending"] == [], "POLICY")
    source = value["source"]
    require(set(source) == {"commit", "tree", "release_version", "python", "lock_manifest_sha256"}
        and gate._hex(source["commit"], 40) and gate._hex(source["tree"], 40)
        and gate._hex(source["lock_manifest_sha256"]) and source["python"] == "3.13.7"
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[1-9][0-9]*)?", source["release_version"] or ""), "SOURCE")
    for name, repository in (("producer", gate.REPOSITORY), ("root_signing", SIGNING_REPOSITORY),
                             ("stage", SIGNING_REPOSITORY)):
        pin = value[name]
        require(set(pin) == {"repository", "commit", "tree", "ref", "workflow_path", "workflow_sha256"}
            and pin["repository"] == repository and gate._hex(pin["commit"], 40)
            and gate._hex(pin["tree"], 40) and gate._hex(pin["workflow_sha256"])
            and re.fullmatch(r"refs/tags/[A-Za-z0-9_.-]{1,100}", pin["ref"] or "")
            and re.fullmatch(r"\.github/workflows/[a-z0-9-]+(?:\.disabled)?\.yml", pin["workflow_path"] or ""), "FIXED_BINDING")
    impl = value["implementation"]
    require(set(impl) == {"commit", "tree", "code"} and gate._hex(impl["commit"], 40)
        and gate._hex(impl["tree"], 40) and set(impl["code"]) == CODE, "IMPLEMENTATION")
    for name, digest in impl["code"].items():
        require(gate._hex(digest) and gate._sha256(ROOT / name) == digest, "CODE_DRIFT")
    require(value["ci_sha256"] == legacy.CI_SHA256 and value["signer"] == gate.SIGNER
        and value["timestamp"] == legacy.TIMESTAMP, "CI_OR_IDENTITY")
    require(set(value["verification_tools"]) == {"python", "pwsh", "signtool"}, "TOOLS")
    for tool in value["verification_tools"].values():
        wrapper.bound(tool)
    require(set(value["custody"]) == {"pfx_bytes", "pfx_sha256"}
        and type(value["custody"]["pfx_bytes"]) is int and 0 < value["custody"]["pfx_bytes"] <= 36864
        and gate._hex(value["custody"]["pfx_sha256"]), "CUSTODY")
    require(value["limits"] == {"seconds": 1200, "attempts": 1, "roles": list(ROLES),
        "root_artifact_bytes": 251658240, "unsigned_artifact_bytes": 249561088,
        "package_artifact_bytes": 805306368, "expanded_bytes": 2147483648,
        "retention_days": 1, "application_execution_allowed": False,
        "installer_execution_allowed": False, "machine_trust_allowed": False}, "LIMITS")
    require(set(value["assembly"]) == {"compiler_root", "extractor", "ca"}, "ASSEMBLY")


def host(value, environ):
    stage = value["stage"]
    expected = {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_REPOSITORY": SIGNING_REPOSITORY, "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REF": stage["ref"], "GITHUB_WORKFLOW_SHA": stage["commit"], "APPROVED_WORKFLOW_SHA": stage["commit"]}
    require(all(environ.get(k) == v for k, v in expected.items())
        and re.fullmatch(r"[1-9][0-9]{0,19}", environ.get("GITHUB_RUN_ID", "")), "HOST")


class GitHub:
    """Fixed HTTPS API acquisition. No supplied snapshots and no token-bearing redirect."""
    def __init__(self, value, deadline):
        check_policy(value)
        wrapper.budget(deadline)
        require(0 < deadline - time.monotonic() <= 1200, "DEADLINE")
        self.headers = {}
        for repository, primary, fallback in ((gate.REPOSITORY, "COSTFLOW_SOURCE_READ_TOKEN", "GITHUB_TOKEN"),
                                              (SIGNING_REPOSITORY, "GITHUB_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN")):
            token = os.environ.get(primary) or os.environ.get(fallback)
            require(isinstance(token, str) and 0 < len(token) <= 4096 and token.isascii(), "READ_TOKEN")
            self.headers[repository] = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                                        "X-GitHub-Api-Version": "2022-11-28"}
        self.transport, self.deadline, self.value = http.HttpTransport(), deadline, value
        self.records = {}

    def get(self, repository, route):
        require(repository in {gate.REPOSITORY, SIGNING_REPOSITORY} and isinstance(route, str)
                and not route.startswith("/") and ":" not in route and ".." not in route, "API_ROUTE")
        try:
            result = http._json_response(self.transport, f"https://api.github.com/repos/{repository}/{route}",
                self.headers[repository], self.deadline, stage="derived-metadata", retries=[])
        except Exception:
            raise gate.PreparationError("Derived metadata acquisition failed", "DERIVED_API") from None
        self.records[repository + "/" + route] = result
        return result

    def pages(self, repository, route, key):
        rows, total = [], None
        # Small pages fit the retained 256 KiB HTTP metadata cap. A large API
        # page must not force a silent/truncated history or a broader byte cap.
        for page in range(1, 101):
            body = self.get(repository, route + ("&" if "?" in route else "?") + f"per_page=10&page={page}")
            require(type(body.get("total_count")) is int and 0 <= body["total_count"] <= 1000
                and isinstance(body.get(key), list) and len(body[key]) <= 10, "PAGINATION")
            total = body["total_count"] if total is None else total
            require(total == body["total_count"], "HISTORY_DRIFT")
            rows.extend(body[key])
            if len(rows) == total:
                require(len({row["id"] for row in rows}) == len(rows), "DUPLICATE_API_ROW")
                return rows
            require(len(rows) < total and len(body[key]) == 10, "INCOMPLETE_HISTORY")
        require(False, "INCOMPLETE_HISTORY")

    def file(self, repository, path, commit):
        body = self.get(repository, f"contents/{path}?ref={commit}")
        require(body.get("type") == "file" and body.get("encoding") == "base64"
            and body.get("path") == path and type(body.get("size")) is int
            and 0 < body["size"] <= gate.MAX_JSON, "GIT_FILE")
        raw = base64.b64decode(body["content"].replace("\n", ""), validate=True)
        require(len(raw) == body["size"] and hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
            == body.get("sha"), "GIT_BLOB")
        return raw

    def fixed(self, pin):
        commit = self.get(pin["repository"], "git/commits/" + pin["commit"])
        require(commit.get("sha") == pin["commit"] and commit.get("tree", {}).get("sha") == pin["tree"], "GIT_TREE")
        ref = self.get(pin["repository"], "git/ref/tags/" + quote(pin["ref"].removeprefix("refs/tags/"), safe=""))
        obj = ref.get("object", {})
        require(ref.get("ref") == pin["ref"], "FIXED_TAG")
        if obj.get("type") == "tag":
            obj = self.get(pin["repository"], "git/tags/" + obj["sha"]).get("object", {})
        require(obj == {"type": "commit", "sha": pin["commit"], "url":
                f"https://api.github.com/repos/{pin['repository']}/git/commits/{pin['commit']}"}, "FIXED_TAG")
        require(hashlib.sha256(self.file(pin["repository"], pin["workflow_path"], pin["commit"])).hexdigest()
            == pin["workflow_sha256"], "WORKFLOW_BYTES")

    def run(self, pin, run_id, *, completed):
        require(re.fullmatch(r"[1-9][0-9]{0,19}", str(run_id)), "RUN_ID")
        run = self.get(pin["repository"], "actions/runs/" + str(run_id))
        require(type(run.get("id")) is int and str(run["id"]) == str(run_id)
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("event") == "workflow_dispatch" and run.get("head_sha") == pin["commit"]
            and run.get("head_branch") == pin["ref"].removeprefix("refs/tags/")
            and run.get("path") == pin["workflow_path"] and run.get("repository", {}).get("full_name") == pin["repository"]
            and run.get("head_repository", {}).get("full_name") == pin["repository"]
            and run.get("head_repository", {}).get("fork") is False
            and run.get("actor", {}).get("login") == run.get("triggering_actor", {}).get("login") == "justintanghx"
            and (run.get("status") == "completed" and run.get("conclusion") == "success" if completed
                 else run.get("status") == "in_progress" and run.get("conclusion") is None), "RUN")
        for key in ("created_at", "updated_at"):
            require(isinstance(run.get(key), str) and run[key].endswith("Z"), "RUN_TIME")
            require(datetime.fromisoformat(run[key].replace("Z", "+00:00")) <= datetime.now(UTC), "RUN_TIME")
        return run

    def artifact(self, pin, run, artifact_id, digest, name, cap):
        require(type(artifact_id) is int and artifact_id > 0 and gate._hex(digest), "ARTIFACT_ID")
        body = self.get(pin["repository"], "actions/artifacts/" + str(artifact_id))
        require(body.get("id") == artifact_id and body.get("name") == name and body.get("expired") is False
            and body.get("digest") == "sha256:" + digest and type(body.get("size_in_bytes")) is int
            and 0 < body["size_in_bytes"] <= cap
            and body.get("workflow_run", {}).get("id") == run["id"]
            and body.get("workflow_run", {}).get("head_sha") == pin["commit"]
            and body.get("workflow_run", {}).get("head_branch") == pin["ref"].removeprefix("refs/tags/"), "ARTIFACT")
        expiry = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
        created = datetime.fromisoformat(body["created_at"].replace("Z", "+00:00"))
        require(created <= datetime.now(UTC) < expiry and 0 < (expiry - created).total_seconds() <= 90000,
                "ARTIFACT_RETENTION")
        all_rows = self.pages(pin["repository"], f"actions/runs/{run['id']}/artifacts", "artifacts")
        require(sum(row.get("id") == artifact_id and row.get("digest") == body["digest"]
            and row.get("name") == name and row.get("expired") is False for row in all_rows) == 1, "ARTIFACT_MEMBERSHIP")
        return body

    def download(self, pin, body, destination):
        url = f"https://api.github.com/repos/{pin['repository']}/actions/artifacts/{body['id']}/zip"
        incoming = None
        try:
            incoming = http._bounded_io(lambda timeout: self.transport.open(url, self.headers[pin["repository"]], min(30, timeout)),
                self.deadline, close_late_result=True)
            status = getattr(incoming, "status", getattr(incoming, "code", None))
            if status == 302:
                location = incoming.headers.get("Location", "")
                incoming.close()
                incoming = None
                part = urlsplit(location)
                require(part.scheme == "https" and part.username is None and part.password is None
                    and part.port in (None, 443) and part.hostname is not None
                    and (part.hostname.endswith(".blob.core.windows.net")
                         or part.hostname.endswith(".actions.githubusercontent.com")), "STORAGE_ORIGIN")
                incoming = http._bounded_io(lambda timeout: self.transport.open(location, {"Accept": "application/zip"}, min(30, timeout)),
                    self.deadline, close_late_result=True)
                status = getattr(incoming, "status", getattr(incoming, "code", None))
            require(status == 200, "DOWNLOAD_STATUS")
            total, digest = 0, hashlib.sha256()
            with destination.open("xb") as outgoing:
                while True:
                    block = http._read(incoming, 1024 * 1024, self.deadline)
                    if not block:
                        break
                    total += len(block)
                    require(total <= body["size_in_bytes"], "DOWNLOAD_CAP")
                    digest.update(block)
                    outgoing.write(block)
            require(total == body["size_in_bytes"] and "sha256:" + digest.hexdigest() == body["digest"], "DOWNLOAD_HASH")
        except gate.PreparationError:
            raise
        except Exception:
            raise gate.PreparationError("Derived artifact acquisition failed", "DERIVED_DOWNLOAD") from None
        finally:
            if incoming is not None:
                incoming.close()

    def current_ci(self):
        source = self.value["source"]
        require(self.get(gate.REPOSITORY, "git/commits/" + source["commit"]).get("tree", {}).get("sha")
            == source["tree"], "SOURCE_TREE")
        require(hashlib.sha256(self.file(gate.REPOSITORY, ".github/workflows/ci.yml", source["commit"])).hexdigest()
            == self.value["ci_sha256"], "OLD_CI")
        require(self.file(gate.REPOSITORY, ".python-version", source["commit"]).decode().strip()
            == source["python"] and hashlib.sha256(self.file(gate.REPOSITORY, "requirements/cloud-locks.json",
                source["commit"])).hexdigest() == source["lock_manifest_sha256"], "SOURCE_RUNTIME")
        runs = self.pages(gate.REPOSITORY, "actions/workflows/ci.yml/runs?head_sha=" + source["commit"], "workflow_runs")
        require(runs, "CI_PENDING")
        latest = max(runs, key=lambda row: row["id"])
        require(latest.get("head_sha") == source["commit"] and latest.get("path") == ".github/workflows/ci.yml"
            and latest.get("status") == "completed" and latest.get("conclusion") == "success"
            and latest.get("run_attempt") == 1 and latest.get("event") in {"push", "pull_request"}
            and latest.get("repository", {}).get("full_name") == gate.REPOSITORY
            and latest.get("head_repository", {}).get("full_name") == gate.REPOSITORY
            and latest.get("head_repository", {}).get("fork") is False
            and latest.get("actor", {}).get("login") == latest.get("triggering_actor", {}).get("login") == "justintanghx", "SAME_SOURCE_CI")
        jobs = self.pages(gate.REPOSITORY, f"actions/runs/{latest['id']}/attempts/1/jobs", "jobs")
        require(len(jobs) == 6 and {row.get("name") for row in jobs} == legacy.JOBS
            and all(row.get("run_id") == latest["id"] and row.get("status") == "completed"
                and row.get("conclusion") == "success" for row in jobs), "SIX_JOBS")
        return str(latest["id"])

    def history(self, pin, title, current_run):
        rows = self.pages(pin["repository"], "actions/workflows/" + Path(pin["workflow_path"]).name + "/runs", "workflow_runs")
        prefix = title.split(" profile ", 1)[0] + " profile "
        matches = [row for row in rows if row.get("display_title", "").startswith(prefix)]
        require(len(matches) == 1 and str(matches[0]["id"]) == str(current_run)
                and matches[0].get("run_attempt") == 1 and matches[0].get("display_title") == title, "REPLAY")


def unzip(path, destination, cap, *, deadline=None):
    from scripts.cloud_windows_acceptance import _payload_zip_members

    require(not destination.exists() and not destination.is_symlink(), "EXTRACTION_REPLAY")
    require(destination.is_absolute() and ".." not in destination.parts
        and not any(p.is_symlink() or p.is_junction() for p in destination.parents), "EXTRACTION_ROOT")
    if deadline is not None:
        wrapper.budget(deadline)
    with zipfile.ZipFile(path) as archive:
        expected = {entry.filename for entry in archive.infolist() if not entry.is_dir()}
        entries = _payload_zip_members(archive, expected, cap)
        require(len(entries) <= 10000, "EXPANSION_CAP")
        destination.mkdir()
        for name, entry in entries.items():
            target_path = destination.joinpath(*name.split("/"))
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as incoming, target_path.open("xb") as outgoing:
                while True:
                    if deadline is not None:
                        wrapper.budget(deadline)
                    block = incoming.read(1024 * 1024)
                    if deadline is not None:
                        wrapper.budget(deadline)
                    if not block:
                        break
                    outgoing.write(block)
    return expected


def read_zip_member(archive, entry, cap, deadline):
    """Only validated metadata enters this bounded, shared-deadline read."""
    require(0 < entry.file_size <= cap, "ZIP_MEMBER_CAP")
    wrapper.budget(deadline)
    result = io.BytesIO()
    with archive.open(entry) as incoming:
        while True:
            wrapper.budget(deadline)
            block = incoming.read(min(1024 * 1024, cap - result.tell() + 1))
            wrapper.budget(deadline)
            if not block:
                break
            require(result.tell() + len(block) <= cap, "ZIP_MEMBER_CAP")
            result.write(block)
    require(result.tell() == entry.file_size, "ZIP_MEMBER_SIZE")
    return result.getvalue()


def zip_member_digest(archive, entry, deadline):
    digest, count = hashlib.sha256(), 0
    with archive.open(entry) as incoming:
        while True:
            wrapper.budget(deadline)
            block = incoming.read(1024 * 1024)
            wrapper.budget(deadline)
            if not block:
                break
            count += len(block)
            require(count <= entry.file_size, "ZIP_MEMBER_SIZE")
            digest.update(block)
    require(count == entry.file_size, "ZIP_MEMBER_SIZE")
    return digest.hexdigest()


def read_root(value, outer, destination, *, deadline=None):
    """Original fixed-runtime two-ZIP EXE receipts, checked without schema projection."""
    from scripts import cloud_windows_acceptance as qa

    require(unzip(outer, destination, value["limits"]["root_artifact_bytes"], deadline=deadline)
            == {"costflow-fixed-result.zip"}, "ROOT_OUTER_SCOPE")
    inner = destination / "costflow-fixed-result.zip"
    members = unzip(inner, destination / "inner", value["limits"]["expanded_bytes"], deadline=deadline)
    root = destination / "inner"
    require(RECEIPTS <= members and all(name in RECEIPTS or name.startswith("payload/") for name in members), "ROOT_SCOPE")
    receipts, index = {}, {}
    for name in RECEIPTS:
        row = wrapper.identity(root / name)
        receipts[name] = gate._json(root / name, row["sha256"])
        index[name] = (row["bytes"], row["sha256"], receipts[name].get("schema"))
    request, readback = receipts["request.json"], receipts["readback.json"]
    require(set(request) == {"build_run_id", "artifact_id", "source_commit", "artifact_sha256", "manifest_sha256", "inventory_sha256"}
        and request["source_commit"] == value["source"]["commit"], "ROOT_REQUEST")
    rows = gate._inventory(readback["files"], root / "payload")
    require(members == RECEIPTS | {"payload/" + name for name in rows}
        and "CostFlow.exe" in rows and receipts["unsigned-manifest.json"]["sign_targets"] == ["CostFlow.exe"], "EXE_ONLY_ROOT")
    pin = value["root_signing"]
    binding = {"repository": pin["repository"], "source": value["source"], "signing_commit": pin["commit"],
        "signing_tree": pin["tree"], "signing_tag": pin["ref"].removeprefix("refs/tags/"),
        "run_id": receipts["approval.json"]["fixed_request"]["signing_run_id"],
        "authorization_batch": receipts["authority.json"]["authorization_batch"],
        "unsigned_build_request": request, "signed_executable": rows["CostFlow.exe"]}
    qa.current_payload_receipts(binding, receipts, index)
    require(readback["source"] == value["source"] and receipts["request-policy.json"]["source"] == value["source"], "ROOT_SOURCE")
    return {"directory": str(root), "request": request, "run_id": str(binding["run_id"]),
            "inventory": sorted(rows.values(), key=lambda row: row["path"]), "receipt_index": index}


def authenticate_root(api, root_run, root_artifact, root_digest, stage_run, *, completed=False):
    value = api.value
    for name in ("producer", "root_signing", "stage"):
        api.fixed(value[name])
    root = api.run(value["root_signing"], root_run, completed=True)
    original = api.get(value["root_signing"]["repository"], "actions/artifacts/" + str(root_artifact))
    require(re.fullmatch(r"costflow-fixed-signed-[1-9][0-9]{0,19}-" + str(root_run), original.get("name", "")), "ROOT_ARTIFACT_NAME")
    artifact = api.artifact(value["root_signing"], root, root_artifact, root_digest,
        original["name"], value["limits"]["root_artifact_bytes"])
    api.run(value["stage"], stage_run, completed=completed)
    api.history(value["stage"], f"CostFlow derived package EXE artifact {root_artifact} profile {profile_descriptor(value)['sha256']}", stage_run)
    ci = api.current_ci()
    return artifact, {"root_run_id": str(root_run), "root_artifact_id": root_artifact,
        "root_artifact_sha256": root_digest, "stage_run_id": str(stage_run), "ci_run_id": ci}


def authenticate_producer(api, request):
    value = api.value
    pin = value["producer"]
    run = api.run(pin, request["build_run_id"], completed=True)
    require(run["display_title"].endswith(" source " + value["source"]["commit"]), "PRODUCER_SOURCE")
    runs = api.pages(pin["repository"], "actions/workflows/" + Path(pin["workflow_path"]).name + "/runs", "workflow_runs")
    same = [row for row in runs if row.get("display_title", "").endswith(" source " + value["source"]["commit"])]
    require(same and max(row["id"] for row in same) == run["id"], "LATEST_PRODUCER")
    return api.artifact(pin, run, int(request["artifact_id"]), request["artifact_sha256"],
        "costflow-unsigned-product", value["limits"]["unsigned_artifact_bytes"])


def acquire_root(value, run_id, artifact_id, digest, stage_run, destination, deadline):
    api = GitHub(value, deadline)
    artifact, identities = authenticate_root(api, run_id, artifact_id, digest, stage_run)
    require(not destination.exists() and not destination.is_symlink(), "OUTPUT_EXISTS")
    destination.mkdir()
    api.download(value["root_signing"], artifact, destination / "root-artifact.zip")
    root = read_root(value, destination / "root-artifact.zip", destination / "root", deadline=deadline)
    require(root["run_id"] == str(run_id), "ROOT_RUN_SUBSTITUTION")
    require(artifact["name"] == f"costflow-fixed-signed-{root['request']['artifact_id']}-{run_id}", "ROOT_ARTIFACT_NAME")
    unsigned_artifact = authenticate_producer(api, root["request"])
    api.download(value["producer"], unsigned_artifact, destination / "producer-artifact.zip")
    require(unzip(destination / "producer-artifact.zip", destination / "producer", value["limits"]["unsigned_artifact_bytes"], deadline=deadline)
        == {"unsigned-product.zip"}, "PRODUCER_OUTER_SCOPE")
    unzip(destination / "producer/unsigned-product.zip", destination / "producer/inner", value["limits"]["expanded_bytes"], deadline=deadline)
    source = destination / "producer/inner/source.zip"
    wrapper.identity(source)
    require(wrapper.identity(source) == gate._json(Path(root["directory"]) / "unsigned-manifest.json",
        gate._sha256(Path(root["directory"]) / "unsigned-manifest.json"))["source_archive"], "SOURCE_ARCHIVE_BINDING")
    verify_source(value, source)
    root_policy = gate._json(Path(root["directory"]) / "request-policy.json", gate._sha256(Path(root["directory"]) / "request-policy.json"))
    gate.verify_source_archive(root_policy, source)
    manifest_path = Path(root["directory"]) / "normalized-input.json"
    unsigned = gate._json(manifest_path, gate._sha256(manifest_path))
    require(canonical(unsigned)["sha256"] == root["request"]["manifest_sha256"]
        and unsigned["source"] == {key: value["source"][key] for key in ("commit", "tree")}
        and unsigned["sign_targets"] == ["CostFlow.exe"], "PRODUCER_MANIFEST")
    gate._inventory(unsigned["files"], destination / "producer/inner/payload")
    actual = gate.inventory_rows(destination / "producer/inner")
    expected = sorted([{**row, "path": "payload/" + row["path"]} for row in unsigned["files"]]
        + unsigned["transport_metadata"], key=lambda row: row["path"])
    require(actual == expected, "PRODUCER_ORIGINAL_MEMBERS")
    require(canonical(unsigned["files"])["sha256"] == root["request"]["inventory_sha256"], "PRODUCER_INVENTORY")
    wrapper.verify_signed_image(destination / "producer/inner/payload/CostFlow.exe", Path(root["directory"]) / "payload/CostFlow.exe")
    original_rows = gate._declared_inventory(unsigned["files"])
    require(all(row == original_rows[row["path"]] for row in root["inventory"] if row["path"] != "CostFlow.exe"), "ROOT_NON_TARGETS")
    identity = gate._json(destination / "producer/inner/evidence/identity.json", gate._sha256(destination / "producer/inner/evidence/identity.json"))
    build = gate._json(destination / "producer/inner/evidence/unsigned-build.json", gate._sha256(destination / "producer/inner/evidence/unsigned-build.json"))
    self_test = (destination / "producer/inner/evidence/self-test.txt").read_bytes()
    main = original_rows["CostFlow.exe"]
    require(identity["head"] == value["source"]["commit"] and identity["tree"] == value["source"]["tree"]
        and identity["dirty"] is False and identity["python"] == "3.13.7" and identity["command"] == "build-unsigned"
        and build["source"] == unsigned["source"] and build["schema"] == "costflow.unsigned_build.v1"
        and build["executable"] == {"name": "CostFlow.exe", **{k: main[k] for k in ("bytes", "sha256")}}
        and build["release_qualified"] is False and build["self_test_sha256"] == hashlib.sha256(self_test).hexdigest()
        and self_test.splitlines() and self_test.splitlines()[-1] == b"SELFTEST_OK"
        and b"SELFTEST_FAILED" not in self_test, "ORIGINAL_PRODUCER_EVIDENCE")
    identities["request"] = root["request"]
    wrapper.write_json(destination / "acquisition.json", {"schema": "costflow.derived_acquisition.v1",
        "identities": identities, "records": api.records, "root_archive": wrapper.identity(destination / "root-artifact.zip"),
        "producer_archive": wrapper.identity(destination / "producer-artifact.zip")})
    return root


def verify_source(value, source):
    with zipfile.ZipFile(source) as archive:
        require(archive.comment == value["source"]["commit"].encode("ascii"), "SOURCE_ARCHIVE_COMMIT")
        names = archive.namelist()
        require(len(names) == len(set(names)) and names.count(".github/workflows/ci.yml") == 1
            and archive.getinfo(".github/workflows/ci.yml").file_size <= gate.MAX_JSON
            and hashlib.sha256(archive.read(".github/workflows/ci.yml")).hexdigest() == value["ci_sha256"], "SOURCE_ARCHIVE_CI")


def refresh(value, directory, deadline):
    """Reacquire source/CI/history/artifact records at admission and publication."""
    record = gate._json(directory / "acquisition.json", gate._sha256(directory / "acquisition.json"))
    ids = record["identities"]
    api = GitHub(value, deadline)
    artifact, current = authenticate_root(api, ids["root_run_id"], ids["root_artifact_id"],
        ids["root_artifact_sha256"], ids["stage_run_id"])
    producer = authenticate_producer(api, ids["request"])
    require(wrapper.identity(directory / "root-artifact.zip") == record["root_archive"]
        == {"bytes": artifact["size_in_bytes"], "sha256": ids["root_artifact_sha256"]}
        and wrapper.identity(directory / "producer-artifact.zip") == record["producer_archive"]
        == {"bytes": producer["size_in_bytes"], "sha256": ids["request"]["artifact_sha256"]}, "ORIGINAL_ARTIFACT_DRIFT")
    require(current["ci_run_id"] == ids["ci_run_id"], "LATEST_CI_DRIFT")
    current["request"] = ids["request"]
    return {"schema": "costflow.derived_acquisition.v1", "identities": current, "records": api.records,
            "root_archive": record["root_archive"], "producer_archive": record["producer_archive"]}


def verify_parent(path, digest, payload):
    descriptor = gate._json(path, digest)
    require(set(descriptor) == {"schema", "profile", "acquisition", "root", "source_archive"}
        and descriptor["schema"] == "costflow.derived_payload_handoff.v1", "HANDOFF")
    value = policy(descriptor["profile"])
    acquired = gate._json(wrapper.bound(descriptor["acquisition"]), descriptor["acquisition"]["sha256"])
    directory = Path(descriptor["root"])
    legacy.directory(directory)
    require(payload == directory / "root/inner/payload", "PAYLOAD_ROOT")
    require(wrapper.identity(directory / "root-artifact.zip") == acquired["root_archive"]
        and wrapper.identity(directory / "producer-artifact.zip") == acquired["producer_archive"], "ROOT_DRIFT")
    inner = directory / "root/costflow-fixed-result.zip"
    with zipfile.ZipFile(directory / "root-artifact.zip") as outer:
        require(outer.namelist() == ["costflow-fixed-result.zip"]
            and hashlib.sha256(outer.read("costflow-fixed-result.zip")).hexdigest() == gate._sha256(inner), "ROOT_DRIFT")
    with zipfile.ZipFile(inner) as archive:
        rows = gate.inventory_rows(directory / "root/inner")
        require(len(archive.infolist()) == len(rows) and set(archive.namelist()) == {row["path"] for row in rows}, "ROOT_DRIFT")
        for row in rows:
            with archive.open(row["path"]) as incoming:
                require(archive.getinfo(row["path"]).file_size == row["bytes"]
                    and hashlib.file_digest(incoming, "sha256").hexdigest() == row["sha256"], "ROOT_DRIFT")
    root = directory / "root/inner"
    receipts = {name: gate._json(root / name, gate._sha256(root / name)) for name in RECEIPTS}
    index = {name: (wrapper.identity(root / name)["bytes"], gate._sha256(root / name), receipts[name].get("schema")) for name in RECEIPTS}
    binding = {"repository": SIGNING_REPOSITORY, "source": value["source"],
        "signing_commit": value["root_signing"]["commit"], "signing_tree": value["root_signing"]["tree"],
        "signing_tag": value["root_signing"]["ref"].removeprefix("refs/tags/"),
        "run_id": acquired["identities"]["root_run_id"], "unsigned_build_request": acquired["identities"]["request"],
        "authorization_batch": receipts["authority.json"]["authorization_batch"],
        "signed_executable": gate._declared_inventory(receipts["readback.json"]["files"])["CostFlow.exe"]}
    from scripts.cloud_windows_acceptance import current_payload_receipts

    current_payload_receipts(binding, receipts, index)
    gate._inventory(receipts["readback.json"]["files"], payload)
    source = wrapper.bound(descriptor["source_archive"])
    require(source == directory / "producer/inner/source.zip", "SOURCE_ARCHIVE_PATH")
    require(wrapper.identity(source) == receipts["unsigned-manifest.json"]["source_archive"], "ROOT_SOURCE_ARCHIVE")
    gate.verify_source_archive(receipts["request-policy.json"], source)
    verify_source(value, source)
    return descriptor, {"policy": receipts["request-policy.json"], "readback": receipts["readback.json"]}


def target(value, role):
    require(role in ROLES, "ROLE")
    return {"stub": wrapper.STUB, "setup": wrapper.SETUP,
            "full_setup": f"CostFlow-Full-Setup-{value['source']['release_version']}.exe"}[role]


def contract(value, manifest):
    check_policy(value)
    require(set(manifest) == {"schema", "source", "role", "files", "sign_targets", "dependency", "source_archive", "stage_run_id", "request_sha256"}
        and manifest["schema"] == "costflow.derived_wrapper_input.v1"
        and manifest["source"] == value["source"] and re.fullmatch(r"[1-9][0-9]{0,19}", manifest["stage_run_id"]), "INPUT")
    name = target(value, manifest["role"])
    rows = gate._declared_inventory(manifest["files"])
    require(set(rows) == {name} and manifest["sign_targets"] == [name]
        and gate._hex(manifest["request_sha256"]), "TARGET_SCOPE")
    wrapper.content(manifest["dependency"])
    wrapper.content(manifest["source_archive"])
    return rows


def verify_input(value, manifest, payload, source):
    contract(value, manifest)
    gate._inventory(manifest["files"], payload)
    require(wrapper.identity(source) == manifest["source_archive"], "SOURCE_ARCHIVE")
    verify_source(value, source)


def verify_approval(value, manifest, approval, digest, directory, context, *, claim=True):
    contract(value, manifest)
    require(set(approval) == {"schema", "enabled", "signing_allowed", "key_handoff_approved", "source", "role",
        "manifest_sha256", "request_sha256", "profile_sha256", "implementation", "context", "verification_tools",
        "signing", "custody", "root", "acquisition_sha256", "replay_root"}
        and approval["schema"] == "costflow.derived_wrapper_approval.v1"
        and all(approval[k] is True for k in ("enabled", "signing_allowed", "key_handoff_approved"))
        and approval["source"] == value["source"] and approval["role"] == manifest["role"]
        and approval["profile_sha256"] == profile_descriptor(value)["sha256"]
        and approval["implementation"] == value["implementation"]
        and approval["verification_tools"] == value["verification_tools"] and approval["custody"] == value["custody"], "APPROVAL")
    require(approval["signing"] == {"signtool_path": value["verification_tools"]["signtool"]["path"],
        "signtool_sha256": value["verification_tools"]["signtool"]["sha256"]}, "SIGNING_TOOL")
    stage, impl = value["stage"], value["implementation"]
    expected = {"repository": SIGNING_REPOSITORY, "event": "workflow_dispatch", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "workflow_sha": stage["commit"],
        "approved_workflow_sha": stage["commit"], "ref": stage["ref"],
        "implementation": {k: impl[k] for k in ("commit", "tree")}}
    require(context == expected == approval["context"], "NATIVE_CONTEXT")
    legacy.directory(directory)
    require({p.name for p in directory.iterdir()} == {"unsigned.json", "source.zip", "payload", "dependency", "acquisition.json"}, "INTAKE_SCOPE")
    require(gate._json(directory / "unsigned.json", approval["manifest_sha256"]) == manifest
        and wrapper.identity(directory / "dependency") == manifest["dependency"]
        and gate._sha256(directory / "dependency") == manifest["request_sha256"] == approval["request_sha256"], "REQUEST")
    verify_input(value, manifest, directory / "payload", directory / "source.zip")
    acquired = gate._json(directory / "acquisition.json", approval["acquisition_sha256"])
    ids = acquired["identities"]
    require(ids["stage_run_id"] == manifest["stage_run_id"]
        and approval["root"] == ids, "ROOT_BINDING")
    replay = Path(approval["replay_root"])
    legacy.directory(replay)
    require(replay.name == "derived-claims" and replay.parent == directory.parent.parent, "REPLAY_ROOT")
    marker = replay / (manifest["stage_run_id"] + "-" + manifest["role"] + ".claim")
    if claim is None:
        require(not marker.exists() and not marker.is_symlink(), "REPLAY")
    elif claim:
        try:
            with marker.open("xb") as stream:
                stream.write(digest.encode("ascii"))
        except FileExistsError:
            require(False, "REPLAY")
    else:
        gate._ordinary(marker)
        require(marker.read_bytes() == digest.encode("ascii"), "CLAIM")


def verify_readback(value, receipt, payload, manifest, manifest_sha):
    contract(value, manifest)
    require(set(receipt) == {"schema", "source", "unsigned_manifest_sha256", "files", "signatures"}
        and receipt["schema"] == "costflow.cloud_signing_readback.v1" and receipt["source"] == value["source"]
        and receipt["unsigned_manifest_sha256"] == manifest_sha, "READBACK")
    rows = gate._inventory(receipt["files"], payload)
    require(set(rows) == set(manifest["sign_targets"]), "READBACK_TARGETS")
    gate.verify_signature_records(receipt["signatures"], rows, set(rows))


def export_result(value, manifest, approval, digest, intake, context, output, destination):
    verify_approval(value, manifest, approval, digest, intake, context, claim=False)
    require({p.name for p in output.iterdir()} == {"context.json", "payload", "readback.json", "result.json"}, "NATIVE_OUTPUT_SCOPE")
    require(gate._json(output / "context.json", gate._sha256(output / "context.json")) == context, "NATIVE_CONTEXT")
    readback_sha = gate._sha256(output / "readback.json")
    readback = gate._json(output / "readback.json", readback_sha)
    result_sha = gate._sha256(output / "result.json")
    result = gate._json(output / "result.json", result_sha)
    verify_readback(value, readback, output / "payload", manifest, approval["manifest_sha256"])
    gate.verify_publication_result(value, manifest, approval["manifest_sha256"], result, digest, readback_sha)
    name = target(value, manifest["role"])
    signed = output / "payload" / name
    before = wrapper.identity(signed)
    wrapper.verify_signed_image(intake / "payload" / name, signed)
    diagnostics = {}
    wrapper.verify_signature(signed, manifest["role"], {"version": value["source"]["release_version"],
        "verification_tools": {key: value["verification_tools"][key] for key in ("pwsh", "signtool")}},
        deadline=gate._json(intake / "dependency", manifest["request_sha256"])["deadline"], owned=True, diagnostics=diagnostics)
    require(diagnostics.get("tree_cleanup_complete") is True and wrapper.identity(signed) == before
        and gate._sha256(output / "result.json") == result_sha and gate._sha256(output / "readback.json") == readback_sha, "NATIVE_DRIFT_OR_CLEANUP")
    verify_approval(value, manifest, approval, digest, intake, context, claim=False)
    terminal = Path(approval["replay_root"]) / (manifest["stage_run_id"] + "-" + manifest["role"] + ".export")
    try:
        with terminal.open("xb") as stream:
            stream.write(digest.encode("ascii"))
    except FileExistsError:
        require(False, "EXPORT_REPLAY")
    exported = {"schema": "costflow.wrapper_signed_result.v1", "source": value["source"], "role": manifest["role"],
        "unsigned": {k: manifest["files"][0][k] for k in ("bytes", "sha256")}, "signed": before,
        "dependency": manifest["dependency"], "cleanup": result["cleanup"], "native_codes": result["native_codes"],
        "succeeded": True, "release_qualified": False, "promotion_allowed": False}
    wrapper.write_json(destination, exported)
    return exported


class DerivedNativeOwner(PreparedNativeOwner):
    """Actual live callbacks to the same credential-isolated PS supervisor.

    No selector, remote receipt injection, arbitrary subprocess or restored
    Invocation is accepted. Failures consume the role and cancel this live pack.
    """
    def __init__(self, owner_policy, full_policy, directory):
        self.policy_descriptor = json.loads(json.dumps(owner_policy))
        self.policy = policy(self.policy_descriptor)
        self.full_policy = json.loads(json.dumps(full_policy))
        wrapper.bound(self.full_policy)
        self.directory = Path(directory)
        legacy.directory(self.directory)
        host(self.policy, os.environ)
        require(sys.platform == "win32", "WINDOWS")
        self.context, self.used, self.readback, self.completion = None, set(), None, None

    def bind(self, context):
        from scripts import cloud_full_setup as full

        require(self.context is None and not self.used, "REPLAY")
        state = wrapper.invocation(context)
        require(not state.started and not state.accepted and not state.completed
            and state.output == str(self.directory / "pack")
            and context["plan_value"].get("owner_policy") == self.policy_descriptor
            and context["plan_value"]["source"] == self.policy["source"], "BINDING")
        full.load_policy(self.full_policy["path"], self.full_policy["sha256"], context)
        self.context = context

    def check(self):
        from scripts import cloud_full_setup as full

        require(self.context is not None, "UNBOUND")
        state = wrapper.invocation(self.context)
        require(policy(self.policy_descriptor) == self.policy, "POLICY_DRIFT")
        host(self.policy, os.environ)
        current = wrapper.load_plan(self.context["plan"]["path"], self.context["plan"]["sha256"],
            Path(self.context["payload"]), self.context["version"], self.context["inventory"])
        require(current == self.context["plan_value"], "PLAN_DRIFT")
        full.load_policy(self.full_policy["path"], self.full_policy["sha256"], self.context)
        return state

    def _run(self, role, path, dependency, predecessor):
        state = self.check()
        require(role in ROLES and role not in self.used and set(ROLES[:ROLES.index(role)]) == self.used, "ROLE_ORDER_OR_REPLAY")
        self.used.add(role)
        try:
            require(path.name == target(self.policy, role), "TARGET")
            before = wrapper.identity(path)
            directory = self.directory / "pack/owner-results" / role
            directory.mkdir(parents=True)
            (directory / "unsigned").mkdir()
            unsigned = directory / "unsigned" / path.name
            shutil.copyfile(path, unsigned)
            require(wrapper.identity(unsigned) == before, "UNSIGNED_DRIFT")
            request = directory / "request.json"
            wrapper.write_json(request, {"schema": "costflow.live_wrapper_request.v1", "invocation": state.id,
                "role": role, "source": self.policy["source"], "policy_sha256": self.context["plan"]["sha256"],
                "owner_policy_sha256": self.policy_descriptor["sha256"], "unsigned": before,
                "dependency": dependency, "predecessor": predecessor, "deadline": state.deadline})
            descriptor = {"path": str(request), **wrapper.identity(request)}
            # The supervisor identifies this already owned worker, admits only the
            # exact next role/request, reacquires APIs and runs the native owner.
            print(json.dumps({"op": "role", "role": role, "request": descriptor}), flush=True)
            line = sys.stdin.readline(4097)
            require(len(line) <= 4096 and line.endswith("\n"), "SUPERVISOR_REPLY")
            reply = json.loads(line, object_pairs_hook=gate._unique_object)
            require(set(reply) == {"op", "role", "request_sha256", "native_exit_code"}
                and reply == {"op": "signed", "role": role, "request_sha256": descriptor["sha256"], "native_exit_code": 0}, "SUPERVISOR_REPLY")
            self.check()
            intake = self.directory / "admissions" / role
            approval_path = self.directory / "admissions" / (role + ".approval.json")
            approval_sha = gate._sha256(approval_path)
            approval = gate._json(approval_path, approval_sha)
            manifest = gate._json(intake / "unsigned.json", approval["manifest_sha256"])
            output = Path(os.environ["RUNNER_TEMP"]) / "costflow-prepared-signing"
            context = gate._json(output / "context.json", gate._sha256(output / "context.json"))
            verify_approval(self.policy, manifest, approval, approval_sha, intake, context, claim=False)
            require(manifest["role"] == role and manifest["dependency"] == wrapper.identity(request)
                and approval["request_sha256"] == descriptor["sha256"], "ADMISSION_SUBSTITUTION")
            require({p.name for p in output.iterdir()} == {"context.json", "readback.json", "result.json", "wrapper-result.json", "payload"}, "NATIVE_SCOPE")
            require({p.name for p in (output / "payload").iterdir()} == {path.name}, "NATIVE_TARGET")
            rows = {name: wrapper.identity(output / name) for name in
                ("context.json", "readback.json", "result.json", "wrapper-result.json", "payload/" + path.name)}
            verify_readback(self.policy, gate._json(output / "readback.json", rows["readback.json"]["sha256"]),
                output / "payload", manifest, approval["manifest_sha256"])
            native = gate._json(output / "result.json", rows["result.json"]["sha256"])
            gate.verify_publication_result(self.policy, manifest, approval["manifest_sha256"], native, approval_sha, rows["readback.json"]["sha256"])
            signed = output / "payload" / path.name
            wrapper.verify_signed_image(unsigned, signed)
            diagnostics = {}
            wrapper.verify_signature(signed, role, self.context["plan_value"], deadline=state.deadline, owned=True, diagnostics=diagnostics)
            require(diagnostics.get("tree_cleanup_complete") is True, "VERIFIER_CLEANUP")
            exported = gate._json(output / "wrapper-result.json", rows["wrapper-result.json"]["sha256"])
            require(exported["unsigned"] == before and exported["signed"] == wrapper.identity(signed)
                and exported["dependency"] == wrapper.identity(request), "EXPORT_BINDING")
            terminal = self.directory / "derived-claims" / (manifest["stage_run_id"] + "-" + role + ".export")
            gate._ordinary(terminal)
            require(terminal.read_bytes() == approval_sha.encode("ascii"), "EXPORT_CLAIM")
            archive = directory / "native"
            archive.mkdir()
            (archive / "payload").mkdir()
            for name, row in rows.items():
                require(wrapper.identity(output / name) == row, "NATIVE_DRIFT")
                with (output / name).open("rb") as incoming, (archive / name).open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
                require(wrapper.identity(archive / name) == row, "ARCHIVE_DRIFT")
            result = directory / "result.json"
            wrapper.write_json(result, {**exported, "dependency": dependency})
            stage = {"unsigned": before, "signed": {"path": str(archive / "payload" / path.name), **exported["signed"]},
                "result": {"path": str(result), **wrapper.identity(result)}, "dependency": dependency}
            wrapper.verify_result({"source": self.policy["source"], "stages": {role: stage}}, role)
            require(wrapper.identity(path) == before and wrapper.identity(request) ==
                {k: descriptor[k] for k in ("bytes", "sha256")}, "REQUEST_DRIFT")
            for name, row in rows.items():
                require(wrapper.identity(output / name) == row, "CLEANUP_DRIFT")
            for name in rows:
                (output / name).unlink()
            (output / "payload").rmdir()
            output.rmdir()
            require(not output.exists(), "NATIVE_SLOT_CLEANUP")
            self.check()
            return stage
        except BaseException:
            state.cancelled = True
            raise


def admit_role(value, directory, role, deadline, *, expected_request_sha256):
    host(value, os.environ)
    require(role in ROLES, "ROLE")
    require(gate._hex(expected_request_sha256), "LIVE_REQUEST_BINDING")
    request_path = directory / "pack/owner-results" / role / "request.json"
    request_pin = wrapper.identity(request_path)
    require(request_pin["sha256"] == expected_request_sha256, "LIVE_REQUEST_BINDING")
    request = gate._json(request_path, expected_request_sha256)
    require(request["role"] == role and request["source"] == value["source"]
        and request["owner_policy_sha256"] == profile_descriptor(value)["sha256"]
        and request["deadline"] <= deadline and request["deadline"] > time.monotonic(), "LIVE_REQUEST")

    def unchanged_request():
        require(wrapper.identity(request_path) == request_pin, "LIVE_REQUEST_DRIFT")

    prior = directory / "derived-claims"
    legacy.directory(prior)
    expected = {f"{os.environ['GITHUB_RUN_ID']}-{old}.{suffix}" for old in ROLES[:ROLES.index(role)] for suffix in ("claim", "export")}
    require({p.name for p in prior.iterdir()} == expected, "ROLE_ORDER_OR_REPLAY")
    acquired = refresh(value, directory / "input", request["deadline"])
    unchanged_request()
    admission = directory / "admissions" / role
    require(not admission.exists() and not admission.is_symlink(), "ADMISSION_REPLAY")
    admission.mkdir()
    (admission / "payload").mkdir()
    name = target(value, role)
    original = directory / "pack/owner-results" / role / "unsigned" / name
    require(wrapper.identity(original) == request["unsigned"], "UNSIGNED_BINDING")
    shutil.copyfile(original, admission / "payload" / name)
    shutil.copyfile(directory / "input/producer/inner/source.zip", admission / "source.zip")
    shutil.copyfile(request_path, admission / "dependency")
    unchanged_request()
    require(wrapper.identity(admission / "dependency") == request_pin, "LIVE_REQUEST_COPY")
    wrapper.write_json(admission / "acquisition.json", acquired)
    manifest = {"schema": "costflow.derived_wrapper_input.v1", "source": value["source"], "role": role,
        "files": [{"path": name, **request["unsigned"]}], "sign_targets": [name], "dependency": request_pin,
        "source_archive": wrapper.identity(admission / "source.zip"), "stage_run_id": os.environ["GITHUB_RUN_ID"],
        "request_sha256": expected_request_sha256}
    wrapper.write_json(admission / "unsigned.json", manifest)
    stage, impl = value["stage"], value["implementation"]
    context = {"repository": SIGNING_REPOSITORY, "event": "workflow_dispatch", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "workflow_sha": stage["commit"],
        "approved_workflow_sha": stage["commit"], "ref": stage["ref"], "implementation": {k: impl[k] for k in ("commit", "tree")}}
    approval = {"schema": "costflow.derived_wrapper_approval.v1", "enabled": True, "signing_allowed": True,
        "key_handoff_approved": True, "source": value["source"], "role": role, "manifest_sha256": gate._sha256(admission / "unsigned.json"),
        "request_sha256": gate._sha256(request_path), "profile_sha256": profile_descriptor(value)["sha256"],
        "implementation": impl, "context": context, "verification_tools": value["verification_tools"],
        "signing": {"signtool_path": value["verification_tools"]["signtool"]["path"], "signtool_sha256": value["verification_tools"]["signtool"]["sha256"]},
        "custody": value["custody"], "root": acquired["identities"], "acquisition_sha256": gate._sha256(admission / "acquisition.json"),
        "replay_root": str(prior)}
    approval_path = directory / "admissions" / (role + ".approval.json")
    unchanged_request()
    require(wrapper.identity(admission / "dependency") == request_pin, "LIVE_REQUEST_COPY")
    wrapper.write_json(approval_path, approval)
    verify_approval(value, manifest, approval, gate._sha256(approval_path), admission, context, claim=None)
    return {"approval": {"path": str(approval_path), **wrapper.identity(approval_path)},
            "manifest_sha256": approval["manifest_sha256"], "input": str(admission), "deadline": request["deadline"]}


def plans(value, directory, root):
    from scripts import cloud_full_setup as full

    profile = profile_descriptor(value)
    handoff = directory / "handoff.json"
    wrapper.write_json(handoff, {"schema": "costflow.derived_payload_handoff.v1", "profile": profile,
        "acquisition": {"path": str(directory / "input/acquisition.json"), **wrapper.identity(directory / "input/acquisition.json")},
        "root": str(directory / "input"), "source_archive": {"path": str(directory / "input/producer/inner/source.zip"),
            **wrapper.identity(directory / "input/producer/inner/source.zip")}})
    shared = {"enabled": True, "import_approved": True, "signing_allowed": False, "promotion_allowed": False,
        "source": value["source"], "version": value["source"]["release_version"], "owner_policy": profile,
        "verification_tools": {k: value["verification_tools"][k] for k in ("pwsh", "signtool")}}
    inner = {**shared, "schema": wrapper.SCHEMA, "code": {k: value["implementation"]["code"][k] for k in CODE | {wrapper.MODULE, wrapper.VERIFIER}},
        "parent_handoff": {"path": str(handoff), **wrapper.identity(handoff)}, "stages": {
            "stub": {"unsigned": None, "signed": None, "result": None, "dependency": wrapper.identity(handoff)},
            "setup": {"unsigned": None, "signed": None, "result": None, "dependency": None}}}
    inner_path = directory / "wrapper-plan.json"
    wrapper.write_json(inner_path, inner)
    outer = {**shared, "schema": full.SCHEMA, "assembly_approved": True,
        "inner_checkpoint": {"path": str(inner_path), **wrapper.identity(inner_path)},
        "code": {k: value["implementation"]["code"][k] for k in set(full.CODE) | CODE},
        "compiler_root": value["assembly"]["compiler_root"], "extractor": value["assembly"]["extractor"],
        "inputs": {"ca": value["assembly"]["ca"], "install_script": {"path": str(ROOT / full.INSTALL_SCRIPT), **wrapper.identity(ROOT / full.INSTALL_SCRIPT)},
            "installer": {"path": str(ROOT / full.ISS), **wrapper.identity(ROOT / full.ISS)}}, "target": {"unsigned": None, "signed": None}}
    outer_path = directory / "full-plan.json"
    wrapper.write_json(outer_path, outer)
    return profile, inner_path, outer_path


def worker(value, directory, root_run, root_artifact, root_digest, deadline):
    from scripts import cloud_velopack_fixture as packer

    host(value, os.environ)
    require(sys.platform == "win32" and not any(k.startswith("COSTFLOW_SIGNING_") or k.startswith("SIGNING_") for k in os.environ), "PUBLIC_WORKER")
    # Owned start barrier: no API/tool/pack child starts before Job assignment.
    require(sys.stdin.readline(65).strip() == "COSTFLOW_DERIVED_WORKER_OWNED", "START_BARRIER")
    require(not directory.exists() and directory == Path(os.environ["RUNNER_TEMP"]) / "costflow-derived-owner", "STAGE_ROOT")
    directory.mkdir()
    root = acquire_root(value, root_run, root_artifact, root_digest, os.environ["GITHUB_RUN_ID"], directory / "input", deadline)
    for key in ("GITHUB_TOKEN", "GH_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN"):
        os.environ.pop(key, None)
    print(json.dumps({"op": "root-ready", "acquisition": {"path": str(directory / "input/acquisition.json"),
        **wrapper.identity(directory / "input/acquisition.json")}}), flush=True)
    require(sys.stdin.readline(65).strip() == "COSTFLOW_DERIVED_AUTHENTICATED_ROOT_READY", "ROOT_OWNER_ACK")
    diagnostics = {}
    wrapper.verify_signature(Path(root["directory"]) / "payload/CostFlow.exe", "payload",
        {"verification_tools": {k: value["verification_tools"][k] for k in ("pwsh", "signtool")}},
        deadline=deadline, owned=True, diagnostics=diagnostics)
    require(diagnostics.get("tree_cleanup_complete") is True, "PAYLOAD_VERIFIER_CLEANUP")
    (directory / "admissions").mkdir()
    (directory / "derived-claims").mkdir()
    profile, inner, outer = plans(value, directory, root)
    owner = DerivedNativeOwner(profile, {"path": str(outer), **wrapper.identity(outer)}, directory)
    readback = packer.pack_verified_payload(Path(root["directory"]) / "payload", value["source"]["release_version"],
        directory / "pack", root["inventory"], deadline=deadline, wrapper_checkpoint=inner,
        wrapper_checkpoint_sha256=gate._sha256(inner), full_setup_checkpoint=outer,
        full_setup_checkpoint_sha256=gate._sha256(outer), full_setup_completion=owner)
    require(owner.used == set(ROLES) and readback["pack_calls"] == 1 and readback["patch_calls"] == 0
        and owner.readback["succeeded"] is True and owner.readback["temporary_cleanup_complete"] is True, "ASSEMBLY_INCOMPLETE")
    wrapper.write_json(directory / "pack-readback.json", readback)
    print('{"op":"complete"}', flush=True)
    require(sys.stdin.readline(65).strip() == "COSTFLOW_DERIVED_PRIVATE_REFS_RELEASED", "PRIVATE_COMPLETION_ACK")
    wrapper.budget(deadline)
    # Publication is separate, after the supervisor observes this worker's exit,
    # kills/waits the retained public Job and records private/root cleanup.
    return 0


def package_sources(value, directory):
    """Literal publication inventory. Logs, claims, credentials and temp roots excluded."""
    mapping = {"input/root-artifact.zip": directory / "input/root-artifact.zip",
        "input/producer-artifact.zip": directory / "input/producer-artifact.zip",
        "source.zip": directory / "input/producer/inner/source.zip",
        "profile.json": Path(profile_descriptor(value)["path"]), "evidence/acquisition.json": directory / "input/acquisition.json",
        "evidence/publication-api.json": directory / "publication-api.json",
        "evidence/supervisor.json": directory / "supervisor.json",
        "evidence/wrapper-plan.json": directory / "wrapper-plan.json", "evidence/full-plan.json": directory / "full-plan.json",
        "evidence/handoff.json": directory / "handoff.json", "evidence/pack-readback.json": directory / "pack-readback.json",
        "evidence/full-readback.json": directory / "pack/full-setup/diagnostics.json",
        "evidence/full-cleanup.json": directory / "pack/full-setup/cleanup-manifest.json",
        "evidence/completion.json": directory / "pack/owner-results/completion.json"}
    for row in gate.inventory_rows(directory / "input/root/inner/payload"):
        mapping["payload/" + row["path"]] = directory / "input/root/inner/payload" / row["path"]
    packages = directory / "pack/packages"
    expected = {f"CostFlow-{value['source']['release_version']}-full.nupkg", "CostFlow-win-Portable.zip", wrapper.SETUP, "releases.win.json"}
    require({p.name for p in packages.iterdir()} == expected, "PACKAGE_SCOPE")
    for name in expected:
        mapping["packages/" + name] = packages / name
    mapping["packages/" + target(value, "full_setup")] = directory / "pack/full-setup/signed" / target(value, "full_setup")
    for role in ROLES:
        name = target(value, role)
        for file in ("unsigned.json", "dependency", "acquisition.json"):
            mapping[f"evidence/{role}/{file}"] = directory / "admissions" / role / file
        mapping[f"evidence/{role}/unsigned/{name}"] = directory / "admissions" / role / "payload" / name
        mapping[f"evidence/{role}/approval.json"] = directory / "admissions" / (role + ".approval.json")
        for file in ("request.json", "result.json"):
            mapping[f"evidence/{role}/owner-{file}"] = directory / "pack/owner-results" / role / file
        for file in ("context.json", "readback.json", "result.json", "wrapper-result.json"):
            mapping[f"evidence/{role}/native/{file}"] = directory / "pack/owner-results" / role / "native" / file
        if role != "full_setup":
            mapping[f"evidence/{role}/event.json"] = directory / "pack/wrapper-events" / (role + ".json")
        if role == "stub":
            mapping["evidence/stub/signed/" + name] = directory / "pack/owner-results/stub/native/payload" / name
    return mapping


def publish(value, directory, deadline):
    host(value, os.environ)
    supervisor = gate._json(directory / "supervisor.json", gate._sha256(directory / "supervisor.json"))
    verify_supervisor(supervisor)
    refreshed = refresh(value, directory / "input", deadline)
    wrapper.write_json(directory / "publication-api.json", refreshed)
    readback = gate._json(directory / "pack-readback.json", gate._sha256(directory / "pack-readback.json"))
    require(readback["pack_calls"] == 1 and readback["patch_calls"] == 0 and readback["signing_performed"] is True
        and readback["native_owner_roles"] == list(ROLES) and readback["full_setup_import"]["succeeded"] is True
        and readback["full_setup_import"]["temporary_cleanup_complete"] is True, "PUBLICATION_ASSEMBLY")
    mapping = package_sources(value, directory)
    rows = [{"path": name, **wrapper.identity(path)} for name, path in sorted(mapping.items())]
    require(sum(row["bytes"] for row in rows) <= value["limits"]["expanded_bytes"], "PACKAGE_EXPANSION_CAP")
    manifest = {"schema": "costflow.derived_package_manifest.v1", "source": value["source"],
        "profile_sha256": profile_descriptor(value)["sha256"], "root": refreshed["identities"],
        "files": rows, "pack_calls": 1, "compile_calls": 1, "roles": list(ROLES),
        "signing_performed": True, "private_key_used": True, **FALSE}
    path = directory / "package-manifest.json"
    wrapper.write_json(path, manifest)
    output = directory / "costflow-derived-package.zip"
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(path, "package-manifest.json")
        for row in rows:
            wrapper.budget(deadline)
            require(wrapper.identity(mapping[row["path"]]) == {k: row[k] for k in ("bytes", "sha256")}, "PUBLICATION_DRIFT")
            archive.write(mapping[row["path"]], row["path"])
    require(wrapper.identity(output)["bytes"] <= value["limits"]["package_artifact_bytes"], "PACKAGE_UPLOAD_CAP")
    for row in rows:
        require(wrapper.identity(mapping[row["path"]]) == {k: row[k] for k in ("bytes", "sha256")}, "PUBLICATION_DRIFT")
    refresh(value, directory / "input", deadline)
    return wrapper.identity(output)


def verify_supervisor(value):
    require(set(value) == {"schema", "worker_pid", "worker_start_ticks", "worker_exit_code", "worker_stopped", "job_empty",
        "job_closed", "roles", "private_references_released", "root_cleanup", "cancelled", "timed_out", "succeeded"}
        and value["schema"] == "costflow.derived_supervisor.v1"
        and type(value["worker_pid"]) is int and value["worker_pid"] > 0
        and type(value["worker_start_ticks"]) is int and value["worker_start_ticks"] > 0
        and type(value["worker_exit_code"]) is int and value["worker_exit_code"] == 0
        and all(value[k] is True for k in ("worker_stopped", "job_empty", "job_closed", "private_references_released", "succeeded"))
        and value["roles"] == list(ROLES) and value["cancelled"] is False and value["timed_out"] is False, "SUPERVISOR_CLEANUP")
    root = value["root_cleanup"]
    require(set(root) == {"confirmed", "mutation_known", "introduced_absent", "baseline_preserved", "store_closed", "preexisting", "created", "add", "add_error", "delete", "delete_error"}
        and all(root[k] is True for k in ("confirmed", "mutation_known", "introduced_absent", "baseline_preserved", "store_closed"))
        and ((root["preexisting"] is True and root["created"] is False and root["add"] is None and root["add_error"] is None
              and root["delete"] is False and root["delete_error"] is None)
             or (root["preexisting"] is False and root["created"] is True and root["add"] is True and root["add_error"] == 0
                 and root["delete"] is True and root["delete_error"] == 0)), "ROOT_CLEANUP")


def verify_root_receipts(value, directory, ids, deadline):
    # Reopen the authenticated original root receipts in memory. Never use a
    # caller/owner-rewritten schema, policy or synthetic producer record.
    from scripts.cloud_windows_acceptance import _payload_zip_members, current_payload_receipts
    with zipfile.ZipFile(directory / "input/root-artifact.zip") as outer:
        members = _payload_zip_members(outer, {"costflow-fixed-result.zip"}, value["limits"]["root_artifact_bytes"])
        inner = read_zip_member(outer, members["costflow-fixed-result.zip"], value["limits"]["root_artifact_bytes"], deadline)
    with zipfile.ZipFile(io.BytesIO(inner)) as archive:
        expected = {entry.filename for entry in archive.infolist() if not entry.is_dir()}
        members = _payload_zip_members(archive, expected, value["limits"]["expanded_bytes"])
        require(RECEIPTS <= set(members) and all(name in RECEIPTS or name.startswith("payload/") for name in members), "ROOT_SCOPE")
        require(all(0 < members[name].file_size <= gate.MAX_JSON for name in RECEIPTS), "ROOT_RECEIPT_CAP")
        receipts, index = {}, {}
        for name in RECEIPTS:
            raw = read_zip_member(archive, members[name], gate.MAX_JSON, deadline)
            receipts[name] = json.loads(raw, object_pairs_hook=gate._unique_object, parse_constant=gate._nonfinite_json)
            index[name] = (len(raw), hashlib.sha256(raw).hexdigest(), receipts[name].get("schema"))
        root_rows = gate._inventory(receipts["readback.json"]["files"], directory / "payload")
        require(set(members) == RECEIPTS | {"payload/" + name for name in root_rows}, "ROOT_SCOPE")
        for name, row in root_rows.items():
            entry = members["payload/" + name]
            require(entry.file_size == row["bytes"]
                and zip_member_digest(archive, entry, deadline) == row["sha256"], "ROOT_PAYLOAD")
    binding = {"repository": SIGNING_REPOSITORY, "source": value["source"], "signing_commit": value["root_signing"]["commit"],
        "signing_tree": value["root_signing"]["tree"], "signing_tag": value["root_signing"]["ref"].removeprefix("refs/tags/"),
        "run_id": ids["root_run_id"], "unsigned_build_request": ids["request"],
        "authorization_batch": receipts["authority.json"]["authorization_batch"], "signed_executable": root_rows["CostFlow.exe"]}
    current_payload_receipts(binding, receipts, index)
    require(receipts["request.json"] == ids["request"], "ROOT_REQUEST")
    return receipts, index, root_rows


def verify_package(value, directory, deadline, *, process_diagnostics=None):
    """Verify a completed archive graph; deliberately never creates an Invocation."""
    check_policy(value)
    wrapper.budget(deadline)
    path = directory / "package-manifest.json"
    manifest = gate._json(path, gate._sha256(path))
    require(set(manifest) == {"schema", "source", "profile_sha256", "root", "files", "pack_calls", "compile_calls", "roles",
        "signing_performed", "private_key_used", *FALSE}
        and manifest["schema"] == "costflow.derived_package_manifest.v1" and manifest["source"] == value["source"]
        and manifest["profile_sha256"] == profile_descriptor(value)["sha256"]
        and manifest["pack_calls"] == manifest["compile_calls"] == 1 and manifest["roles"] == list(ROLES)
        and manifest["signing_performed"] is True and manifest["private_key_used"] is True
        and all(manifest[k] is v for k, v in FALSE.items()), "COMPLETED_MANIFEST")
    declared = gate._declared_inventory(manifest["files"])
    actual = gate.inventory_rows(directory)
    require(actual == sorted(manifest["files"] + [{"path": "package-manifest.json", **wrapper.identity(path)}], key=lambda row: row["path"])
        and sum(row["bytes"] for row in actual) <= value["limits"]["expanded_bytes"], "COMPLETED_INVENTORY")
    require(gate._sha256(directory / "profile.json") == manifest["profile_sha256"], "PROFILE_SUBSTITUTION")
    def load(name):
        return gate._json(directory / name, declared[name]["sha256"])
    verify_supervisor(load("evidence/supervisor.json"))
    acquired = load("evidence/acquisition.json")
    require(acquired["identities"] == manifest["root"] == load("evidence/publication-api.json")["identities"]
        and acquired["root_archive"] == wrapper.identity(directory / "input/root-artifact.zip")
        and acquired["producer_archive"] == wrapper.identity(directory / "input/producer-artifact.zip"), "ROOT_SUBSTITUTION")
    verify_source(value, directory / "source.zip")
    ids = manifest["root"]
    receipts, index, root_rows = verify_root_receipts(value, directory, ids, deadline)
    pack = load("evidence/pack-readback.json")
    require(wrapper.identity(directory / "source.zip") == receipts["unsigned-manifest.json"]["source_archive"], "ROOT_SOURCE_ARCHIVE")
    gate.verify_source_archive(receipts["request-policy.json"], directory / "source.zip")
    verify_original_producer(value, directory, receipts, deadline=deadline)
    full = load("evidence/full-readback.json")
    require(pack["pack_calls"] == 1 and pack["patch_calls"] == 0 and pack["native_owner_roles"] == list(ROLES)
        and pack["full_setup_import"] == full and full["succeeded"] is True and full["stage"] == "complete"
        and full["source"] == value["source"] and full["temporary_cleanup_complete"] is True
        and full["full_setup_signature_import_verified"] is True, "ASSEMBLY_READBACK")
    sealed = pack["wrapper_import"]
    events = {role: load(f"evidence/{role}/event.json") for role in ("stub", "setup")}
    inner_plan = load("evidence/wrapper-plan.json")
    outer_plan = load("evidence/full-plan.json")
    require(sealed["stub_event_sha256"] == declared["evidence/stub/event.json"]["sha256"]
        and sealed["setup_event_sha256"] == declared["evidence/setup/event.json"]["sha256"]
        and events["setup"]["dependency_sha256"] == sealed["stub_event_sha256"]
        and events["stub"]["invocation"] == events["setup"]["invocation"] == sealed["invocation"] == full["invocation"]
        and sealed["plan_sha256"] == declared["evidence/wrapper-plan.json"]["sha256"]
        and full["plan_sha256"] == declared["evidence/full-plan.json"]["sha256"]
        and inner_plan["source"] == outer_plan["source"] == value["source"], "SAME_INVOCATION")
    stage, implementation = value["stage"], value["implementation"]
    expected_context = {"repository": SIGNING_REPOSITORY, "event": "workflow_dispatch", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "workflow_sha": stage["commit"],
        "approved_workflow_sha": stage["commit"], "ref": stage["ref"],
        "implementation": {k: implementation[k] for k in ("commit", "tree")}}
    tools = {"version": value["source"]["release_version"], "verification_tools": {k: value["verification_tools"][k] for k in ("pwsh", "signtool")}}
    native_paths = {"stub": directory / "evidence/stub/signed" / wrapper.STUB,
        "setup": directory / "packages" / wrapper.SETUP, "full_setup": directory / "packages" / target(value, "full_setup")}
    for role in ROLES:
        prefix = f"evidence/{role}/"
        unsigned, approval = load(prefix + "unsigned.json"), load(prefix + "approval.json")
        request = load(prefix + "owner-request.json")
        contract(value, unsigned)
        require(unsigned["role"] == role and unsigned["stage_run_id"] == ids["stage_run_id"]
            and approval["root"] == ids and approval["profile_sha256"] == manifest["profile_sha256"]
            and approval["source"] == value["source"] and approval["role"] == role
            and approval["implementation"] == value["implementation"]
            and approval["context"] == load(prefix + "native/context.json") == expected_context
            and approval["verification_tools"] == value["verification_tools"]
            and approval["custody"] == value["custody"]
            and all(approval.get(k) is True for k in ("enabled", "signing_allowed", "key_handoff_approved"))
            and approval["manifest_sha256"] == declared[prefix + "unsigned.json"]["sha256"]
            and unsigned["request_sha256"] == approval["request_sha256"] == declared[prefix + "owner-request.json"]["sha256"]
            and unsigned["dependency"] == {k: declared[prefix + "dependency"][k] for k in ("bytes", "sha256")}
            and (directory / (prefix + "dependency")).read_bytes() == (directory / (prefix + "owner-request.json")).read_bytes()
            and unsigned["source_archive"] == wrapper.identity(directory / "source.zip")
            and request["role"] == role and request["source"] == value["source"] and request["invocation"] == sealed["invocation"], "ROLE_ROOT_BINDING")
        require(request["policy_sha256"] == sealed["plan_sha256"]
            and request["owner_policy_sha256"] == manifest["profile_sha256"], "ROLE_POLICY")
        if role == "stub":
            require(request["dependency"] == {k: declared["evidence/handoff.json"][k] for k in ("bytes", "sha256")}, "STUB_ROOT_DEPENDENCY")
        elif role == "setup":
            require(request["dependency"] == sealed["full"]
                and request["predecessor"]["predecessor_event_sha256"] == sealed["stub_event_sha256"], "SETUP_DEPENDENCY")
        else:
            from scripts.cloud_full_setup import dependency

            require(request["dependency"] == dependency({**outer_plan, "target": {"unsigned": request["unsigned"]}},
                sealed, declared["evidence/full-plan.json"]["sha256"])
                and request["predecessor"] == {"full_policy_sha256": declared["evidence/full-plan.json"]["sha256"], "pack": sealed}, "FULL_DEPENDENCY")
        native_readback, native_result = load(prefix + "native/readback.json"), load(prefix + "native/result.json")
        gate.verify_publication_result(value, unsigned, approval["manifest_sha256"], native_result,
            declared[prefix + "approval.json"]["sha256"], declared[prefix + "native/readback.json"]["sha256"])
        require(native_readback["source"] == value["source"] and native_readback["unsigned_manifest_sha256"] == approval["manifest_sha256"], "ROLE_READBACK")
        signed = native_paths[role]
        signed_row = {"path": signed.name, **wrapper.identity(signed)}
        require(native_readback["files"] == [signed_row], "ROLE_SIGNED_BYTES")
        gate.verify_signature_records(native_readback["signatures"], {signed.name: signed_row}, {signed.name})
        unsigned_path = directory / (prefix + "unsigned") / signed.name
        require(wrapper.identity(unsigned_path) == request["unsigned"]
            == {k: unsigned["files"][0][k] for k in ("bytes", "sha256")}, "ROLE_UNSIGNED_BYTES")
        wrapper.verify_signed_image(unsigned_path, signed)
        exported = load(prefix + "native/wrapper-result.json")
        expected_export = {"schema": "costflow.wrapper_signed_result.v1", "source": value["source"], "role": role,
            "unsigned": wrapper.identity(unsigned_path), "signed": wrapper.identity(signed), "dependency": unsigned["dependency"],
            "cleanup": native_result["cleanup"], "native_codes": native_result["native_codes"],
            "succeeded": True, "release_qualified": False, "promotion_allowed": False}
        require(exported == expected_export, "ROLE_EXPORT")
        public = load(prefix + "owner-result.json")
        require(public == {**expected_export, "dependency": request["dependency"]}, "ROLE_PUBLIC_RESULT")
        diagnostics = {}
        if process_diagnostics is not None:
            process_diagnostics.append(diagnostics)
        wrapper.verify_signature(signed, role, tools, deadline=deadline, owned=True, diagnostics=diagnostics)
        require(diagnostics.get("tree_cleanup_complete") is True, "INTAKE_VERIFIER_CLEANUP")
    rows = gate._declared_inventory(events["stub"]["inventory"])
    require(set(rows) == set(root_rows) | {wrapper.STUB, "Squirrel.exe", "sq.version"}
        and all(rows[name] == row for name, row in root_rows.items())
        and {k: rows[wrapper.STUB][k] for k in ("bytes", "sha256")} == wrapper.identity(native_paths["stub"]), "PACKED_PAYLOAD_ROOT")
    lock = json.loads((ROOT / "scripts/cloud_velopack_tool_lock.json").read_text())
    require({k: rows["Squirrel.exe"][k] for k in ("bytes", "sha256")} == lock["members"]["vendor/update.exe"], "LOCKED_UPDATER")
    packages = directory / "packages"
    full_package = packages / f"CostFlow-{value['source']['release_version']}-full.nupkg"
    wrapper.package_tree(events["stub"]["inventory"], full_package)
    gate.verify_packaged_tree({"files": events["stub"]["inventory"]}, packages / "CostFlow-win-Portable.zip", "velopack_portable")
    gate.verify_velopack_setup_bound(packages / wrapper.SETUP, full_package)
    for key, path in (("full", full_package), ("setup", native_paths["setup"]),
                      ("portable", packages / "CostFlow-win-Portable.zip"), ("feed", packages / "releases.win.json")):
        require(sealed[key] == wrapper.identity(path), "SEALED_PACKAGE_DRIFT")
    require(full["signed"] == wrapper.identity(native_paths["full_setup"])
        and full["readback"]["nested"]["pack_readback"] == sealed, "FULL_SETUP_NESTED")
    # Re-extract final Full Setup with the retained locked reader, without
    # compiling or recreating a live packing controller.
    verify_final_inno(value, native_paths["full_setup"], packages / wrapper.SETUP, full_package, deadline,
        process_diagnostics=process_diagnostics)
    diagnostics = {}
    if process_diagnostics is not None:
        process_diagnostics.append(diagnostics)
    wrapper.verify_signature(directory / "payload/CostFlow.exe", "payload", tools, deadline=deadline, owned=True, diagnostics=diagnostics)
    require(diagnostics.get("tree_cleanup_complete") is True, "INTAKE_PAYLOAD_CLEANUP")
    require(gate.inventory_rows(directory) == actual, "INTAKE_FILE_DRIFT")
    return {"manifest": manifest}


def verify_original_producer(value, directory, receipts, *, deadline):
    import tempfile

    normalized = receipts["normalized-input.json"]
    require(canonical(normalized)["sha256"] == receipts["request.json"]["manifest_sha256"]
        and canonical(normalized["files"])["sha256"] == receipts["request.json"]["inventory_sha256"], "ORIGINAL_INVENTORY")
    from scripts.cloud_windows_acceptance import _payload_zip_members
    with zipfile.ZipFile(directory / "input/producer-artifact.zip") as outer:
        entries = _payload_zip_members(outer, {"unsigned-product.zip"}, value["limits"]["unsigned_artifact_bytes"])
        inner = read_zip_member(outer, entries["unsigned-product.zip"], value["limits"]["unsigned_artifact_bytes"], deadline)
    with zipfile.ZipFile(io.BytesIO(inner)) as archive:
        expected = {"payload/" + row["path"]: row for row in normalized["files"]}
        expected.update({row["path"]: row for row in normalized["transport_metadata"]})
        entries = _payload_zip_members(archive, set(expected), value["limits"]["expanded_bytes"])
        for name, row in expected.items():
            require(entries[name].file_size == row["bytes"]
                and zip_member_digest(archive, entries[name], deadline) == row["sha256"], "ORIGINAL_PRODUCER_MEMBER")
        fd, temporary = tempfile.mkstemp(prefix="costflow-derived-original-exe-", suffix=".exe")
        temporary = Path(temporary)
        try:
            with os.fdopen(fd, "wb") as outgoing, archive.open("payload/CostFlow.exe") as incoming:
                while True:
                    wrapper.budget(deadline)
                    block = incoming.read(1024 * 1024)
                    wrapper.budget(deadline)
                    if not block:
                        break
                    outgoing.write(block)
            wrapper.verify_signed_image(temporary, directory / "payload/CostFlow.exe")
        finally:
            temporary.unlink()


def verify_final_inno(value, installer, setup, full_package, deadline, *, process_diagnostics=None):
    import tempfile

    from scripts import cloud_full_setup as full
    from scripts import read_inno_payload as inno

    plan = {"compiler_root": value["assembly"]["compiler_root"], "extractor": value["assembly"]["extractor"]}
    _, extractor, lock = full.tools(plan)
    ca = wrapper.bound(value["assembly"]["ca"])
    script = ROOT / "velopack_poc/InstallCert.ps1"
    rows = [{"path": "tmp/" + name, **wrapper.identity(path)} for name, path in
            (("CostFlow-Setup.exe", setup), ("costflow_ca.cer", ca), ("InstallCert.ps1", script))]
    # Exact temporary manifest is the existing read-only extractor contract.
    work = Path(tempfile.mkdtemp(prefix="costflow-derived-readback-"))
    count = 0
    try:
        def run(tool, args):
            nonlocal count
            count += 1
            diagnostics = {}
            if process_diagnostics is not None:
                process_diagnostics.append(diagnostics)
            output = full.command([str(tool), *args], work, work / f"extract-{count}.log", deadline, diagnostics)
            require(diagnostics.get("tree_cleanup_complete") is True, "INTAKE_EXTRACTOR_CLEANUP")
            return output
        destination = work / "extracted"
        inno.extract_known(extractor, lock, installer, {"schema": "costflow.inno_known_input.v1",
            "installer": wrapper.identity(installer), "files": rows}, destination, run=run)
        gate.verify_inno_payload_bound(destination, setup, ca, script, full_package)
    finally:
        # No broad removal: only exact extractor members and own bounded logs.
        allowed = {work / "extracted/tmp" / Path(row["path"]).name for row in rows}
        allowed.update(work / f"extract-{i}.log" for i in range(1, count + 1))
        present = list(work.rglob("*"))
        require(not any(p.is_symlink() or p.is_junction() for p in present)
            and all(p in allowed or p in {work / "extracted", work / "extracted/tmp"} for p in present), "INNO_CLEANUP_SCOPE")
        for path in allowed:
            if path.exists():
                gate._ordinary(path)
                path.unlink()
        for path in (work / "extracted/tmp", work / "extracted", work):
            if path.exists():
                path.rmdir()
        require(not work.exists(), "INNO_CLEANUP")


def controller_preflight(value):
    import subprocess

    from scripts.cloud_velopack_fixture import child_environment

    profile_descriptor(value)
    host(value, os.environ)
    require(sys.platform == "win32", "WINDOWS")
    observed = []
    for arguments in (("rev-parse", "HEAD"), ("rev-parse", "HEAD^{tree}"), ("status", "--porcelain")):
        result = subprocess.run(["git", "-C", str(ROOT), *arguments], env=child_environment(os.environ),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=False)
        require(result.returncode == 0 and len(result.stdout) <= 4194304, "IMPLEMENTATION_GIT")
        observed.append(result.stdout.decode().strip())
    require(observed == [value["implementation"]["commit"], value["implementation"]["tree"], ""], "IMPLEMENTATION_GIT")
    from scripts.cloud_full_setup import tools

    tools(value["assembly"])  # Compiler/extractor gates precede custody and Root mutation.
    return {"preflight": True}


def root_preflight(value, directory, root_run, root_artifact, root_digest, deadline):
    """Independent API barrier before the supervisor reads custody or mutates Root."""
    host(value, os.environ)
    acquired = refresh(value, directory / "input", deadline)
    ids = acquired["identities"]
    require((ids["root_run_id"], ids["root_artifact_id"], ids["root_artifact_sha256"], ids["stage_run_id"])
        == (root_run, root_artifact, root_digest, os.environ["GITHUB_RUN_ID"]), "ROOT_ADMISSION")
    return {"root_ready": True, "acquisition_sha256": gate._sha256(directory / "input/acquisition.json")}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("input", "approval", "readback", "cms", "export", "worker", "admit-role", "publish", "controller-preflight", "root-preflight"))
    for name in ("policy", "manifest", "artifact-root", "source-archive", "approval", "context", "run", "artifact",
                 "unsigned-manifest", "output", "receipt", "directory"):
        parser.add_argument("--" + name, type=Path)
    for name in ("policy-sha256", "manifest-sha256", "approval-sha256", "unsigned-manifest-sha256", "role", "root-run", "root-sha256", "request-sha256"):
        parser.add_argument("--" + name)
    parser.add_argument("--root-artifact", type=int)
    parser.add_argument("--deadline", type=float)
    args = parser.parse_args(argv)
    try:
        if args.mode == "cms":
            from scripts.cloud_windows_signature import _cms_payload

            print(base64.b64encode(_cms_payload(args.artifact_root)).decode("ascii"))
            return 0
        value = policy({"path": str(args.policy), "bytes": args.policy.stat().st_size, "sha256": args.policy_sha256})
        if args.mode == "controller-preflight":
            result = controller_preflight(value)
        elif args.mode == "root-preflight":
            result = root_preflight(value, args.directory, args.root_run, args.root_artifact, args.root_sha256, args.deadline)
        elif args.mode == "worker":
            return worker(value, args.directory, args.root_run, args.root_artifact, args.root_sha256, args.deadline)
        elif args.mode == "admit-role":
            result = admit_role(value, args.directory, args.role, args.deadline,
                                expected_request_sha256=args.request_sha256)
        elif args.mode == "publish":
            result = publish(value, args.directory, args.deadline)
        else:
            manifest = gate._json(args.manifest, args.manifest_sha256)
            if args.mode == "input":
                verify_input(value, manifest, args.artifact_root, args.source_archive)
            elif args.mode == "readback":
                unsigned = gate._json(args.unsigned_manifest, args.unsigned_manifest_sha256)
                verify_readback(value, manifest, args.artifact_root, unsigned, args.unsigned_manifest_sha256)
            else:
                approval = gate._json(args.approval, args.approval_sha256)
                context = gate._json(args.context, gate._sha256(args.context))
                if args.mode == "approval":
                    verify_approval(value, manifest, approval, args.approval_sha256, args.artifact_root, context)
                else:
                    export_result(value, manifest, approval, args.approval_sha256, args.artifact_root,
                        context, args.output, args.receipt)
            result = {"consistent": True, **FALSE}
        print(json.dumps(result))
        return 0
    except Exception as error:
        code = getattr(error, "code", "DERIVED_REJECTED")
        if not isinstance(code, str) or re.fullmatch(r"[A-Z_]{1,100}", code) is None:
            code = "DERIVED_REJECTED"
        print(json.dumps({"succeeded": False, "reason_code": code, **FALSE}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
