"""Bounded fixed-entry acceptance controller; Check defaults to local file checks.

Run is an explicitly selected future operation. Its sole credential is an
Actions token; it creates no secrets/grants, handles no private key material,
executes no downloaded code, and never retries an uncertain dispatch POST.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cloud_fixed_signing as fixed
from scripts import cloud_fixed_signing_runtime as runtime
from scripts import cloud_signing_trust as trust

API = "https://api.github.com/repos/" + fixed.DESTINATION
VERSION = "2026-03-10"
SIGN_SECONDS, DUPLICATE_SECONDS, TOTAL_SECONDS = 1800, 300, 2100
CONTROL_RESERVE, POLL_SECONDS = 10, 5
DOWNLOAD_CAP = 240 * 1024 * 1024
JSON_CAP = 4 * 1024 * 1024
WORKER_INPUT_CAP, WORKER_FRAME_CAP = 3072, 128 * 1024
WORKER_STOP_RESERVE = 1
SIGN_STEP = "Sign within owned Root and key scopes; require positive cleanup"
HISTORY_STEP = "Authenticate producer and retain complete workflow history"
PUBLICATION_STEP = "Validate every signed byte, native cleanup and Root supervisor"
INTAKE_STEP = "Reconstruct and approve this request before PFX exposure"
UPLOAD_STEP = "Upload qualified internal bytes only; no release or deploy"
REJECTION_SCHEMA = "costflow.fixed_signing_request_rejection.v1"


class ControllerError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def require(condition, code):
    if not condition:
        raise ControllerError(code)


def decode(raw):
    def pairs(rows):
        value = {}
        for key, item in rows:
            require(key not in value, "CONTROLLER_JSON_DUPLICATE")
            value[key] = item
        return value

    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ControllerError("CONTROLLER_JSON_NONFINITE")))
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise ControllerError("CONTROLLER_JSON_INVALID") from None


@dataclass
class Response:
    status: int
    data: object
    headers: dict = field(default_factory=dict)


class Clock:
    monotonic = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def artifact_host(url):
    parsed = urllib.parse.urlsplit(url)
    return (parsed.scheme == "https" and parsed.port in {None, 443}
            and parsed.username is None and parsed.password is None and not parsed.fragment
            and re.fullmatch(r"productionresultssa[a-z0-9]{0,30}\.blob\.core\.windows\.net", parsed.hostname or "") is not None)


class Http:
    """Production requests run in one killable child; injected openers are offline."""
    def __init__(self, token, clock=None, *, opener=None):
        require(isinstance(token, str) and 0 < len(token) <= 2048 and token.isascii()
                and not any(ord(char) < 33 for char in token), "CONTROLLER_TOKEN_UNAVAILABLE")
        self._token = token
        self.clock = clock or Clock()
        self.opener = opener

    def request(self, method, url, body=None, *, deadline, binary=False, cap=JSON_CAP, external=False):
        require(type(cap) is int and 0 < cap <= DOWNLOAD_CAP, "CONTROLLER_RESPONSE_CAP")
        if self.opener is not None:
            return self._perform(method, url, body, deadline=deadline, binary=binary, cap=cap, external=external)
        command = json.dumps({"token": None if external else self._token, "method": method, "url": url,
                              "body": body, "deadline": deadline - WORKER_STOP_RESERVE, "binary": binary, "cap": cap,
                              "external": external}, separators=(",", ":"), allow_nan=False).encode()
        require(len(command) <= WORKER_INPUT_CAP, "CONTROLLER_WORKER_REQUEST_CAP")
        require(deadline - self.clock.monotonic() > WORKER_STOP_RESERVE, "CONTROLLER_DEADLINE")
        # A minimal environment prevents inherited A/B/PFX, proxy and Python
        # credential/configuration inputs. Windows needs this OS directory only.
        environment = {}
        if os.name == "nt":
            root = os.environ.get("SystemRoot")
            require(isinstance(root, str) and root, "CONTROLLER_WORKER_OS_CONFIGURATION")
            environment["SystemRoot"] = root
        process = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--http-worker"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   env=environment, bufsize=0)
        try:
            remaining = deadline - self.clock.monotonic() - WORKER_STOP_RESERVE
            require(remaining > 0, "CONTROLLER_DEADLINE")
            try:
                output, _ = process.communicate(command, timeout=remaining)
            except subprocess.TimeoutExpired:
                self._stop_worker(process, deadline)
                raise ControllerError("CONTROLLER_DEADLINE") from None
            require(process.returncode == 0 and self.clock.monotonic() < deadline,
                    "CONTROLLER_HTTP_UNAVAILABLE")
            require(8 <= len(output) <= cap + WORKER_FRAME_CAP + 8, "CONTROLLER_WORKER_FRAME")
            metadata_bytes = int.from_bytes(output[:8], "big")
            require(0 < metadata_bytes <= WORKER_FRAME_CAP and 8 + metadata_bytes <= len(output),
                    "CONTROLLER_WORKER_FRAME")
            metadata = decode(output[8:8 + metadata_bytes])
            require(isinstance(metadata, dict) and set(metadata) == {"status", "headers", "binary", "error"},
                    "CONTROLLER_WORKER_FRAME")
            error = metadata["error"]
            if error is not None:
                require(isinstance(error, str) and re.fullmatch(r"CONTROLLER_[A-Z_]+", error)
                        and len(output) == 8 + metadata_bytes, "CONTROLLER_WORKER_FRAME")
                raise ControllerError(error)
            require(type(metadata["status"]) is int and 100 <= metadata["status"] <= 599
                    and type(metadata["binary"]) is bool and isinstance(metadata["headers"], dict)
                    and all(isinstance(key, str) and isinstance(value, str)
                            for key, value in metadata["headers"].items()), "CONTROLLER_WORKER_FRAME")
            raw = output[8 + metadata_bytes:]
            require(len(raw) <= cap, "CONTROLLER_RESPONSE_CAP")
            value = raw if metadata["binary"] else decode(raw)
            require(self.clock.monotonic() < deadline, "CONTROLLER_DEADLINE")
            return Response(metadata["status"], value, metadata["headers"])
        finally:
            if process.poll() is None:
                self._stop_worker(process, deadline)
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()

    def _stop_worker(self, process, deadline):
        # The trusted urllib worker spawns no descendants. Kill closes its pipes;
        # communicate drains and joins its readers before any next operation.
        if process.poll() is None:
            process.kill()
        try:
            process.communicate(timeout=max(0, deadline - self.clock.monotonic()))
        except subprocess.TimeoutExpired:
            raise ControllerError("CONTROLLER_WORKER_TERMINATION_UNCONFIRMED") from None
        require(process.poll() is not None, "CONTROLLER_WORKER_TERMINATION_UNCONFIRMED")

    def _perform(self, method, url, body=None, *, deadline, binary=False, cap=JSON_CAP, external=False):
        parsed = urllib.parse.urlsplit(url)
        base = re.escape("/repos/" + fixed.DESTINATION + "/actions/")
        path_allowed = re.fullmatch(base + r"(?:workflows/" + re.escape(fixed.WORKFLOW)
                                    + r"/(?:dispatches|runs)|runs/[1-9][0-9]{0,18}(?:/cancel|/attempts/1/jobs|/artifacts)?|artifacts/[1-9][0-9]{0,18}/zip)", parsed.path) is not None
        allowed = artifact_host(url) if external else (
            parsed.scheme == "https" and parsed.netloc == "api.github.com"
            and path_allowed
            and not parsed.fragment and parsed.username is None and parsed.password is None)
        mutation = parsed.path.endswith(("/dispatches", "/cancel"))
        require(allowed and method == ("POST" if mutation and not external else "GET"), "CONTROLLER_ENDPOINT_REJECTED")
        if method == "POST" and not external and parsed.path.endswith("/dispatches"):
            require(isinstance(body, dict) and set(body) == {"ref", "inputs"} and body["ref"] == fixed.REF,
                    "CONTROLLER_REQUEST_BODY")
            try:
                fixed.check_request(body["inputs"])
            except Exception:
                raise ControllerError("CONTROLLER_REQUEST_BODY") from None
        else:
            require(body is None, "CONTROLLER_REQUEST_BODY")
        remaining = deadline - self.clock.monotonic()
        require(remaining > 0 and math.isfinite(remaining), "CONTROLLER_DEADLINE")
        headers = {"Accept": "application/octet-stream" if binary else "application/vnd.github+json"}
        if not external:
            headers.update({"Authorization": "Bearer " + self._token, "X-GitHub-Api-Version": VERSION})
        payload = None if body is None else fixed.encoded(body)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=payload, headers=headers, method=method)
        try:
            try:
                stream = self.opener.open(request, timeout=min(30, remaining))
            except urllib.error.HTTPError as error:
                stream = error
            with stream:
                data = bytearray()
                while chunk := stream.read(min(1024 * 1024, cap + 1 - len(data))):
                    require(self.clock.monotonic() < deadline, "CONTROLLER_DEADLINE")
                    data.extend(chunk)
                    require(len(data) <= cap, "CONTROLLER_RESPONSE_CAP")
                status = stream.status
                result = bytes(data) if binary or not data else decode(bytes(data))
                return Response(status, result, dict(stream.headers))
        except ControllerError:
            raise
        except Exception:
            raise ControllerError("CONTROLLER_HTTP_UNAVAILABLE") from None


def http_worker():
    """Private stdin/pipe protocol; no credential environment or downloaded code."""
    metadata = {"status": 0, "headers": {}, "binary": True, "error": None}
    raw = b""
    try:
        command = decode(sys.stdin.buffer.read(WORKER_INPUT_CAP + 1))
        require(isinstance(command, dict) and set(command) == {"token", "method", "url", "body", "deadline", "binary", "cap", "external"}
                and type(command["deadline"]) in {float, int} and math.isfinite(command["deadline"])
                and type(command["cap"]) is int and 0 < command["cap"] <= DOWNLOAD_CAP
                and type(command["binary"]) is bool and type(command["external"]) is bool,
                "CONTROLLER_WORKER_REQUEST")
        token = "external-no-credential" if command["external"] else command["token"]
        transport = Http(token, opener=urllib.request.build_opener(NoRedirect()))
        response = transport._perform(command["method"], command["url"], command["body"],
                                      deadline=command["deadline"], binary=command["binary"],
                                      cap=command["cap"], external=command["external"])
        binary = isinstance(response.data, bytes)
        raw = response.data if binary else json.dumps(response.data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        require(len(raw) <= command["cap"], "CONTROLLER_RESPONSE_CAP")
        location = response.headers.get("Location", response.headers.get("location"))
        metadata.update(status=response.status, headers={} if location is None else {"Location": location}, binary=binary)
    except Exception as error:
        metadata["error"] = error.code if isinstance(error, ControllerError) else "CONTROLLER_HTTP_UNAVAILABLE"
        raw = b""
    header = json.dumps(metadata, separators=(",", ":")).encode()
    require(len(header) <= WORKER_FRAME_CAP, "CONTROLLER_WORKER_FRAME")
    sys.stdout.buffer.write(len(header).to_bytes(8, "big"))
    sys.stdout.buffer.write(header)
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()
    return 0


def validate_authority(request, policy, authority, policy_sha):
    fixed.check_request(request)
    fixed.check_policy(policy)
    runtime.check_core_readiness(
        runtime.load(runtime.ROOT / "scripts/cloud_fixed_signing_core_readiness.json"),
        runtime.gate._sha256(runtime.RUNTIME / "Invoke-PreparedSigning.ps1"),
    )
    require(policy["execution_enabled"] is True and isinstance(authority, dict)
            and set(authority) == {"schema", "enabled", "policy_sha256", "workflow_sha", "implementation",
                                  "native_rehearsal_authorization_sha256", "approval_template", "execution_scope", "authorization_batch"}
            and authority["schema"] == "costflow.fixed_signing_authority.v1" and authority["enabled"] is True
            and runtime.gate._hex(policy_sha) and authority["policy_sha256"] == policy_sha
            and runtime.gate._hex(authority["workflow_sha"], 40) and runtime.gate._hex(authority["authorization_batch"])
            and runtime.gate._hex(authority["native_rehearsal_authorization_sha256"])
            and set(authority["implementation"]) == {"commit", "tree"}
            and authority["implementation"]["commit"] == authority["workflow_sha"]
            and runtime.gate._hex(authority["implementation"]["tree"], 40), "CONTROLLER_OWNER_AUTHORITY")
    context = {"repository": fixed.DESTINATION, "event": "workflow_dispatch", "actor": "justintanghx",
               "triggering_actor": "justintanghx", "attempt": 1, "workflow_sha": authority["workflow_sha"],
               "approved_workflow_sha": authority["workflow_sha"], "ref": "refs/tags/" + fixed.REF,
               "implementation": authority["implementation"]}
    profile = runtime.load(runtime.RUNTIME / "cloud_signing_policy.json", runtime.INPUT_POLICY_SHA)
    template = authority["approval_template"]
    require(set(template) == {"schema", "repository", "source", "policy_sha256", "custody", "signing",
                              "confirmation", "qualification", "promotion_allowed", "limits"}
            and template.get("schema") == "costflow.internal_test_signing_approval.v1"
            and template.get("repository") == fixed.DESTINATION and template.get("source") == profile["source"]
            and template.get("policy_sha256") == runtime.INPUT_POLICY_SHA
            and runtime.gate._same(template.get("qualification"), runtime.FALSE)
            and template.get("promotion_allowed") is False
            and runtime.gate._same(template["limits"], {
                "job_minutes": 30, "max_weighted_minutes": 60, "max_jobs": 1, "max_attempts": 1,
                "transport_bytes": 249561088, "upload_bytes": 251658240, "retention_days": 1,
                "max_incremental_usd": 0, "application_execution_allowed": False,
                "installer_execution_allowed": False, "machine_trust_allowed": False,
            })
            and template["confirmation"]["approved"] is True
            and template["signing"]["trust"]["mode"] == trust.INTERNAL_MODE
            and template["custody"]["pfx_sha256"] == "1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69"
            and type(template["custody"]["pfx_bytes"]) is int and template["custody"]["pfx_bytes"] == 4540,
            "CONTROLLER_FIXED_NATIVE_SCOPE")
    runtime.gate.verify_owner_authority(profile, {**template, "implementation": authority["implementation"]},
                                        context, expected_ref="refs/tags/" + fixed.REF)
    runtime.check_request_scope(authority, request)
    require(authority["execution_scope"]["mode"] == "acceptance-only", "CONTROLLER_ACCEPTANCE_SCOPE")


def identity(run, request, authority, run_id=None):
    require(isinstance(run, dict) and type(run.get("id")) is int and run["id"] > 0
            and (run_id is None or run["id"] == run_id)
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("event") == "workflow_dispatch" and run.get("path") == ".github/workflows/" + fixed.WORKFLOW
            and run.get("head_branch") == fixed.REF and run.get("head_sha") == authority["workflow_sha"]
            and run.get("display_title") == fixed.run_title(request, authority["authorization_batch"]), "CONTROLLER_RUN_IDENTITY")
    for key in ("repository", "head_repository"):
        require(isinstance(run.get(key), dict) and run[key].get("full_name") == fixed.DESTINATION
                and run[key].get("fork") is False, "CONTROLLER_RUN_FORK")
    for key in ("actor", "triggering_actor"):
        require(isinstance(run.get(key), dict) and run[key].get("login") == "justintanghx", "CONTROLLER_RUN_OWNER")


def job_steps(jobs, run_id, authority):
    require(len(jobs) == 1, "CONTROLLER_SINGLE_JOB")
    job = jobs[0]
    require(job.get("name") == "sign" and type(job.get("run_id")) is int and job["run_id"] == run_id
            and job.get("head_sha") == authority["workflow_sha"]
            and type(job.get("run_attempt", 1)) is int and job.get("run_attempt", 1) == 1
            and job.get("status") == "completed" and isinstance(job.get("steps"), list), "CONTROLLER_JOB_IDENTITY")
    rows = job["steps"]
    require(all(isinstance(row, dict) and isinstance(row.get("name"), str)
                and row.get("status") == "completed" for row in rows)
            and len({row["name"] for row in rows}) == len(rows), "CONTROLLER_STEP_SET")
    return {row["name"]: row for row in rows}


def checked_zip(raw, destination, *, cap=fixed.LIMITS["unpacked_bytes"], result_archive=False):
    require(0 < len(raw) <= DOWNLOAD_CAP and not destination.exists(), "CONTROLLER_ARTIFACT_CAP")
    require(destination.parent.is_dir()
            and not any(p.is_symlink() or p.is_junction() for p in (destination, *destination.parents)),
            "CONTROLLER_ZIP_DIRECTORY")
    with zipfile.ZipFile(io.BytesIO(raw)) as outer:
        if result_archive:
            infos = outer.infolist()
            require(len(infos) == 1 and infos[0].filename == runtime.RESULT_ARCHIVE
                    and infos[0].orig_filename == infos[0].filename
                    and not infos[0].flag_bits & 1
                    and infos[0].compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                    and (infos[0].external_attr >> 16) & 0o170000 in {0, 0o100000}
                    and 0 < infos[0].file_size <= runtime.RESULT_ARCHIVE_CAP
                    and len(raw) - infos[0].file_size <= runtime.WRAPPER_RESERVE,
                    "CONTROLLER_RESULT_ARCHIVE")
            require(outer.testzip() is None, "CONTROLLER_ZIP_CRC")
            # Read the one inner archive in place; no second archive on disk and
            # no duplicate raw payload. Outer and inner CRCs remain mandatory.
            with outer.open(infos[0]) as stream, zipfile.ZipFile(stream) as archive:
                return extract_checked_archive(archive, destination, cap)
        return extract_checked_archive(outer, destination, cap)


def extract_checked_archive(archive, destination, cap):
    require(type(cap) is int and 0 < cap <= fixed.LIMITS["unpacked_bytes"], "CONTROLLER_ZIP_CAP")
    created_files, created_dirs = [], []
    try:
        infos = archive.infolist()
        unpacked = sum(info.file_size for info in infos)
        require(0 < len(infos) <= fixed.LIMITS["max_files"] + 20
                and unpacked <= cap, "CONTROLLER_ZIP_CAP")
        seen = set()
        for info in infos:
            reason = runtime.gate._inventory_path_reason(info.filename)
            mode = info.external_attr >> 16
            require(reason is None and info.filename == info.orig_filename
                    and not info.is_dir() and not info.flag_bits & 1
                    and (not mode or mode & 0o170000 in {0, 0o100000})
                    and info.filename.casefold() not in seen, "CONTROLLER_ZIP_PATH")
            seen.add(info.filename.casefold())
        require(not any("/".join(name.split("/")[:i]) in seen
                        for name in seen for i in range(1, len(name.split("/")))), "CONTROLLER_ZIP_PATH")
        require(shutil.disk_usage(destination.parent).free >= unpacked + runtime.DISK_RESERVE,
                "CONTROLLER_ZIP_DISK_CAP")
        destination.mkdir()
        created_dirs.append(destination)
        # Keep physical order when reading through the level-0 outer member;
        # central-directory reordering must not cause repeated full ZIP seeks.
        for info in sorted(infos, key=lambda row: row.header_offset):
            path = destination / info.filename
            missing = []
            parent = path.parent
            while not parent.exists():
                missing.append(parent)
                parent = parent.parent
            require(not any(p.is_symlink() or p.is_junction() for p in (parent, *parent.parents)),
                    "CONTROLLER_ZIP_DIRECTORY")
            for parent in reversed(missing):
                parent.mkdir()
                created_dirs.append(parent)
            with path.open("xb") as target:
                created_files.append(path)
                size = 0
                with archive.open(info) as source:
                    while chunk := source.read(1024 * 1024):
                        size += len(chunk)
                        require(size <= info.file_size, "CONTROLLER_ZIP_CAP")
                        target.write(chunk)
                require(size == info.file_size, "CONTROLLER_ZIP_CRC")
    except BaseException:
        # Only literal entries created by this extraction are removed. No rmtree
        # and no deletion of pre-existing outputs, archives or unrelated files.
        for path in reversed(created_files):
            path.unlink()
        for path in reversed(created_dirs):
            path.rmdir()
        raise
    return destination


def load_named(root, name, cap=JSON_CAP):
    path = root / name
    require(path.is_file() and 0 < path.stat().st_size <= cap, "CONTROLLER_PUBLIC_RECEIPT")
    raw = path.read_bytes()
    return decode(raw), hashlib.sha256(raw).hexdigest(), path


def positive(root, request, authority, run_id):
    policy, policy_sha, _ = load_named(root, "request-policy.json")
    runtime.gate.check_policy(policy)
    unsigned, unsigned_sha, _ = load_named(root, "unsigned-manifest.json")
    normalized, normalized_sha, _ = load_named(root, "normalized-input.json")
    approval, approval_sha, _ = load_named(root, "approval.json")
    result, result_sha, _ = load_named(root, "result.json")
    readback, readback_sha, _ = load_named(root, "readback.json")
    private, _, _ = load_named(root, "private-diagnostic.json", 8192)
    supervisor, _, _ = load_named(root, "supervisor.json", 8192)
    root_result, _, _ = load_named(root, "root-result.json", 8192)
    uploaded_request, _, _ = load_named(root, "request.json")
    uploaded_authority, authority_sha, _ = load_named(root, "authority.json")
    context, _, _ = load_named(root, "context.json")
    synthetic, _, _ = load_named(root, "synthetic-profile.json", 32768)
    expected_approval = runtime.approval_for(authority, request, unsigned, unsigned_sha, str(run_id), authority_sha)
    require(set(unsigned) == {"schema", "scope", "source", "recipe_sha256", "producer", "artifact", "source_archive",
                              "files", "sign_targets", "original_evidence", "qualification", "request"}
            and unsigned.get("schema") == "costflow.internal_test_signing_input.v1"
            and unsigned.get("scope") == "fixed-artifact-request-v1"
            and unsigned.get("source") == policy["source"] and unsigned.get("recipe_sha256") == policy["recipe_sha256"]
            and runtime.gate._same(unsigned.get("qualification"), runtime.FALSE)
            and set(normalized) == {"schema", "source", "files", "sign_targets", "transport_metadata"}
            and normalized.get("schema") == "costflow.fixed_signing_inventory.v1"
            and normalized.get("source") == {name: policy["source"][name] for name in ("commit", "tree")}
            and normalized.get("sign_targets") == ["CostFlow.exe"]
            and unsigned.get("producer", {}).get("run_id") == int(request["build_run_id"])
            and unsigned.get("artifact", {}).get("id") == int(request["artifact_id"])
            and unsigned.get("artifact", {}).get("sha256") == request["artifact_sha256"]
            and unsigned.get("request") == request and normalized_sha == request["manifest_sha256"]
            and normalized.get("files") == unsigned.get("files")
            and hashlib.sha256(fixed.encoded(unsigned["files"])).hexdigest() == request["inventory_sha256"]
            and policy["source"]["commit"] == request["source_commit"]
            and unsigned["sign_targets"] == ["CostFlow.exe"] and approval == expected_approval
            and uploaded_request == request and uploaded_authority == authority
            and context.get("workflow_sha") == authority["workflow_sha"]
            and context.get("implementation") == authority["implementation"]
            and approval.get("policy_sha256") == policy_sha, "CONTROLLER_REQUEST_BINDING")
    allowed = {"request.json", "authority.json", "context.json", "request-policy.json", "approval.json", "unsigned-manifest.json",
               "normalized-input.json", "readback.json", "result.json", "root-result.json", "supervisor.json", "private-diagnostic.json", "synthetic-profile.json"}
    allowed |= {"payload/" + row["path"] for row in readback["files"]}
    require({path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()} == allowed,
            "CONTROLLER_SUCCESS_MEMBER_SET")
    runtime.gate.verify_owner_authority(policy, approval, context, expected_ref="refs/tags/" + fixed.REF)
    require(all(synthetic.get(name) is True for name in ("passed", "windows_synthetic_qualified"))
            and all(synthetic.get(name) is False for name in ("real_private_values_used", "os_store_mutated")), "CONTROLLER_SYNTHETIC_PROFILE")
    require(runtime.diagnostics.private_diagnostic(private) == {
        "primary_failure": None, "cleanup_errors": [], "cleanup_errors_truncated": False}, "CONTROLLER_PRIVATE_CLEANUP")
    runtime.verify_readback(policy, readback, root / "payload", unsigned, unsigned_sha)
    runtime.gate._verify_publication_result(policy, unsigned, unsigned_sha, result, approval_sha, readback_sha,
                                           result_schema=runtime.RESULT)
    trust.check_root_receipt(root_result, approval_sha, mode="Sign")
    require(supervisor.get("wrapper_exit_code") == 0 and type(supervisor.get("wrapper_exit_code")) is int
            and all(supervisor.get(name) is True for name in ("cleanup_qualified", "observer_ready", "observer_stopped", "importer_stopped"))
            and type(supervisor.get("observer_exit_code")) is int and supervisor["observer_exit_code"] == 0
            and type(supervisor.get("actual_importer_exit_code")) is int and supervisor["actual_importer_exit_code"] == 0
            and supervisor.get("release_qualified") is False, "CONTROLLER_SUPERVISOR_CLEANUP")
    return {"native_result_sha256": result_sha,
            "readback_sha256": readback_sha, "root_cleanup_positive": True, "owned_cleanup_positive": True}


def duplicate_rejection(root, request, authority, run_id):
    value, _, _ = load_named(root, "costflow-fixed-request-rejection.json", 8192)
    diagnostic_zip = root / "costflow-signing-diagnostic.zip"
    require(diagnostic_zip.is_file() and 0 < diagnostic_zip.stat().st_size <= 32768, "CONTROLLER_DIAGNOSTIC_CAP")
    with zipfile.ZipFile(diagnostic_zip) as archive:
        require(archive.namelist() == ["diagnostic.json"] and archive.testzip() is None
                and archive.getinfo("diagnostic.json").file_size <= 16384, "CONTROLLER_DIAGNOSTIC_ZIP")
        diagnostic = decode(archive.read("diagnostic.json"))
    require({path.name for path in root.iterdir()} == {"costflow-fixed-request-rejection.json", "costflow-signing-diagnostic.zip"},
            "CONTROLLER_DUPLICATE_MEMBER_SET")
    require(isinstance(value, dict)
            and set(value) == {"schema", "reason_code", "request", "authorization_batch", "run_id", "run_attempt",
                              "pfx_exposed", "native_signing_started", "root_mutation_started"}
            and value["schema"] == REJECTION_SCHEMA and value["reason_code"] == "FIXED_ARTIFACT_REPLAY"
            and value["request"] == request and value["authorization_batch"] == authority["authorization_batch"]
            and value["run_id"] == str(run_id) and type(value["run_attempt"]) is int and value["run_attempt"] == 1
            and all(value[name] is False for name in ("pfx_exposed", "native_signing_started", "root_mutation_started")),
            "CONTROLLER_REPLAY_NOT_PROVED")
    require(all(diagnostic.get(name) == {"status": "missing", "value": None}
                for name in ("private_validation", "native_result", "root_final", "native_receipt_before_override")),
            "CONTROLLER_DUPLICATE_NATIVE_BOUNDARY")
    require(set(diagnostic) == {"schema", "authenticated", "release_qualified", "promotion_allowed", "automatic_retry",
                                "private_validation", "native_result", "root_final", "native_receipt_before_override"}
            and diagnostic["schema"] == "costflow.signing_failure_evidence.v1"
            and all(diagnostic[name] is False for name in ("authenticated", "release_qualified", "promotion_allowed", "automatic_retry")),
            "CONTROLLER_DUPLICATE_DIAGNOSTIC")
    return {"reason_code": "FIXED_ARTIFACT_REPLAY", "before_pfx": True}


class Controller:
    def __init__(self, http, clock=None):
        self.http, self.clock = http, clock or Clock()
        self.downloaded = 0
        self.uploaded = 0
        self.unpacked = 0
        self.verified = set()

    def get(self, suffix, deadline):
        response = self.http.request("GET", API + suffix, deadline=deadline)
        require(response.status == 200 and isinstance(response.data, dict), "CONTROLLER_READBACK_UNAVAILABLE")
        return response.data

    def collection(self, suffix, name, deadline):
        result, total = [], None
        for page in range(1, 11):
            value = self.get(suffix + ("&" if "?" in suffix else "?") + f"per_page=100&page={page}", deadline)
            require(type(value.get("total_count")) is int and 0 <= value["total_count"] <= 1000
                    and isinstance(value.get(name), list), "CONTROLLER_COLLECTION_BOUND")
            if total is None:
                total = value["total_count"]
            require(value["total_count"] == total and len(value[name]) <= 100, "CONTROLLER_COLLECTION_CHANGED")
            result.extend(value[name])
            if len(result) >= total:
                require(len(result) == total and all(isinstance(row, dict) and type(row.get("id")) is int
                                                    and row["id"] > 0 for row in result)
                        and len({row["id"] for row in result}) == total, "CONTROLLER_COLLECTION_CHANGED")
                return result
            require(len(value[name]) == 100, "CONTROLLER_COLLECTION_PARTIAL")
        raise ControllerError("CONTROLLER_COLLECTION_BOUND")

    def cancel(self, run_id, deadline):
        result = {"cancel_requested": False, "cleanup_positive": False, "run_id": run_id}
        try:
            require(run_id in self.verified, "CONTROLLER_CANCEL_IDENTITY_UNKNOWN")
            before = self.get(f"/actions/runs/{run_id}", deadline)
            identity(before, self.request, self.authority, run_id)
            if before.get("status") == "completed":
                result.update(status=before.get("status"), conclusion=before.get("conclusion"))
                return result
            response = self.http.request("POST", API + f"/actions/runs/{run_id}/cancel", deadline=deadline)
            result["cancel_requested"] = response.status == 202
            result["cancel_status"] = response.status
            value = self.get(f"/actions/runs/{run_id}", deadline)
            result.update(status=value.get("status"), conclusion=value.get("conclusion"))
        except Exception:
            result["readback_available"] = False
        return result

    def dispatch(self, request, authority, deadline, baseline, *, reconcile_deadline=None):
        try:
            response = self.http.request("POST", API + f"/actions/workflows/{fixed.WORKFLOW}/dispatches",
                                         {"ref": fixed.REF, "inputs": request}, deadline=deadline)
            value = response.data
            require(response.status in {200, 202} and isinstance(value, dict)
                    and set(value) == {"workflow_run_id", "run_url", "html_url"}
                    and type(value["workflow_run_id"]) is int and value["workflow_run_id"] > 0,
                    "CONTROLLER_DISPATCH_UNKNOWN")
            run_id = value["workflow_run_id"]
            require(value["run_url"] == API + f"/actions/runs/{run_id}"
                    and value["html_url"] == f"https://github.com/{fixed.DESTINATION}/actions/runs/{run_id}"
                    and run_id not in baseline, "CONTROLLER_DISPATCH_UNKNOWN")
            return run_id, None
        except Exception:
            # GET reconciliation is not a retry. Never dispatch a duplicate after
            # this branch, even if one exact new run can be identified and stopped.
            result = {"dispatch_unknown": True, "automatic_retry": False, "cleanup_positive": False}
            try:
                reconcile_deadline = deadline if reconcile_deadline is None else reconcile_deadline
                fresh = self.collection(f"/actions/workflows/{fixed.WORKFLOW}/runs?branch={fixed.REF}", "workflow_runs", reconcile_deadline)
                candidates = []
                for row in fresh:
                    if row.get("id") not in baseline:
                        try:
                            identity(row, request, authority)
                            candidates.append(row)
                        except ControllerError:
                            pass
                if len(candidates) == 1:
                    result["run_id"] = candidates[0]["id"]
                    self.verified.add(candidates[0]["id"])
                    result["cancel"] = self.cancel(candidates[0]["id"], reconcile_deadline)
                else:
                    result["exact_new_run_count"] = len(candidates)
            except Exception:
                result["readback_available"] = False
            return None, result

    def download(self, artifact_id, deadline):
        url, external = API + f"/actions/artifacts/{artifact_id}/zip", False
        for _ in range(4):
            response = self.http.request("GET", url, deadline=deadline, binary=True,
                                         cap=DOWNLOAD_CAP - self.downloaded, external=external)
            if response.status == 200:
                require(isinstance(response.data, bytes) and 0 < len(response.data) <= DOWNLOAD_CAP - self.downloaded,
                        "CONTROLLER_DOWNLOAD_CAP")
                self.downloaded += len(response.data)
                return response.data
            require(response.status in {301, 302, 303, 307, 308}, "CONTROLLER_ARTIFACT_DOWNLOAD")
            url = response.headers.get("Location", response.headers.get("location", ""))
            require(artifact_host(url), "CONTROLLER_ARTIFACT_REDIRECT")
            external = True
        raise ControllerError("CONTROLLER_ARTIFACT_REDIRECT")

    def wait(self, run_id, request, authority, deadline):
        while self.clock.monotonic() < deadline - CONTROL_RESERVE:
            run = self.get(f"/actions/runs/{run_id}", deadline - CONTROL_RESERVE)
            identity(run, request, authority, run_id)
            self.verified.add(run_id)
            if run.get("status") == "completed":
                return run
            require(run.get("status") in {"queued", "in_progress", "waiting", "pending", "requested"}, "CONTROLLER_RUN_STATUS")
            self.clock.sleep(min(POLL_SECONDS, max(0, deadline - CONTROL_RESERVE - self.clock.monotonic())))
        raise ControllerError("CONTROLLER_DEADLINE")

    def observe(self, run, request, authority, output, deadline, *, duplicate):
        run_id = run["id"]
        jobs = self.collection(f"/actions/runs/{run_id}/attempts/1/jobs", "jobs", deadline)
        steps = job_steps(jobs, run_id, authority)
        artifacts = self.collection(f"/actions/runs/{run_id}/artifacts", "artifacts", deadline)
        self.record_upload_budget(artifacts, run_id)
        name = f"costflow-signing-diagnostic-{run_id}-attempt1" if duplicate else f"costflow-fixed-signed-{request['artifact_id']}-{run_id}"
        signed_names = [row for row in artifacts if row.get("name", "").startswith("costflow-fixed-signed-")]
        selected = [row for row in artifacts if row.get("name") == name]
        require(len(selected) == len(artifacts) == 1 and (not duplicate or not signed_names), "CONTROLLER_ARTIFACT_SET")
        artifact = selected[0]
        require(artifact.get("expired") is False and type(artifact.get("size_in_bytes")) is int
                and 0 < artifact["size_in_bytes"] <= DOWNLOAD_CAP - self.downloaded
                and (not duplicate or artifact["size_in_bytes"] <= runtime.DIAGNOSTIC_RESERVE)
                and isinstance(artifact.get("digest"), str) and re.fullmatch(r"sha256:[0-9a-f]{64}", artifact["digest"])
                and artifact.get("workflow_run", {}).get("id") == run_id, "CONTROLLER_ARTIFACT_IDENTITY")
        if duplicate:
            require(run.get("conclusion") == "failure" and jobs[0].get("conclusion") == "failure"
                    and steps.get(HISTORY_STEP, {}).get("conclusion") == "failure"
                    and all(steps.get(name, {}).get("conclusion") == "skipped" for name in (INTAKE_STEP, SIGN_STEP, PUBLICATION_STEP, UPLOAD_STEP)),
                    "CONTROLLER_DUPLICATE_STEPS")
        else:
            require(run.get("conclusion") == "success" and jobs[0].get("conclusion") == "success"
                    and all(steps.get(name, {}).get("conclusion") == "success" for name in (HISTORY_STEP, INTAKE_STEP, SIGN_STEP, PUBLICATION_STEP, UPLOAD_STEP)),
                    "CONTROLLER_FIRST_RUN_FAILED")
        raw = self.download(artifact["id"], deadline)
        require(len(raw) == artifact["size_in_bytes"] and hashlib.sha256(raw).hexdigest() == artifact["digest"].removeprefix("sha256:"), "CONTROLLER_ARTIFACT_HASH")
        zip_path = output / f"run-{run_id}.zip"
        with zip_path.open("xb") as stream:
            stream.write(raw)
        root = checked_zip(raw, output / f"run-{run_id}",
                           cap=fixed.LIMITS["unpacked_bytes"] - self.unpacked,
                           result_archive=not duplicate)
        self.unpacked += sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
        proof = duplicate_rejection(root, request, authority, run_id) if duplicate else positive(root, request, authority, run_id)
        return {"run_id": run_id, "artifact_id": artifact["id"], "artifact_sha256": artifact["digest"][7:], **proof}

    def collect_failure(self, run_id, output, deadline):
        artifacts = self.collection(f"/actions/runs/{run_id}/artifacts", "artifacts", deadline)
        self.record_upload_budget(artifacts, run_id)
        result = {"artifacts": [{"id": row["id"], "name": row.get("name"), "expired": row.get("expired")}
                                for row in artifacts], "cleanup_positive": False}
        selected = [row for row in artifacts if row.get("name") == f"costflow-signing-diagnostic-{run_id}-attempt1"]
        if len(selected) == 1:
            row = selected[0]
            require(row.get("expired") is False and type(row.get("size_in_bytes")) is int
                    and 0 < row["size_in_bytes"] <= 131072, "CONTROLLER_FAILURE_ARTIFACT")
            raw = self.download(row["id"], deadline)
            require(isinstance(row.get("digest"), str) and row["digest"] == "sha256:" + hashlib.sha256(raw).hexdigest(),
                    "CONTROLLER_ARTIFACT_HASH")
            root = checked_zip(raw, output / f"failure-{run_id}",
                               cap=fixed.LIMITS["unpacked_bytes"] - self.unpacked)
            self.unpacked += sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
            with (output / f"failure-{run_id}.zip").open("xb") as stream:
                stream.write(raw)
            result["diagnostic_artifact_sha256"] = hashlib.sha256(raw).hexdigest()
        return result

    def record_upload_budget(self, artifacts, run_id):
        # Count all actual API artifact sizes, even a signed artifact left by a
        # later failed step. Compressed bytes and extracted disk usage differ.
        require(all(row.get("expired") is False
                    and type(row.get("size_in_bytes")) is int and row["size_in_bytes"] > 0
                    and row.get("workflow_run", {}).get("id") == run_id for row in artifacts),
                "CONTROLLER_ARTIFACT_IDENTITY")
        size = sum(row["size_in_bytes"] for row in artifacts)
        require(size <= DOWNLOAD_CAP - self.uploaded, "CONTROLLER_UPLOAD_CAP")
        self.uploaded += size

    def run(self, request, policy, authority, policy_sha, output):
        validate_authority(request, policy, authority, policy_sha)
        require(not output.exists() and output.parent.is_dir()
                and not any(path.is_symlink() or path.is_junction() for path in (output, *output.parents)), "CONTROLLER_FRESH_OUTPUT")
        output.mkdir()
        self.request, self.authority = request, authority
        start = self.clock.monotonic()
        aggregate = start + TOTAL_SECONDS
        report = {"schema": "costflow.fixed_signing_controller_result.v1", "passed": False,
                  "request": request, "authorization_batch": authority["authorization_batch"], "automatic_retry": False,
                  "release_qualified": False, "promotion_allowed": False, "first": None, "duplicate": None}
        run_id, completed = None, False
        try:
            deadline = min(start + SIGN_SECONDS, aggregate)
            before = self.collection(f"/actions/workflows/{fixed.WORKFLOW}/runs?branch={fixed.REF}", "workflow_runs", deadline - CONTROL_RESERVE)
            baseline = {row["id"] for row in before}
            require(not any(row.get("display_title") == fixed.run_title(request, authority["authorization_batch"]) for row in before), "CONTROLLER_BATCH_ALREADY_USED")
            run_id, unknown = self.dispatch(request, authority, deadline - CONTROL_RESERVE, baseline, reconcile_deadline=deadline)
            if unknown is not None:
                report["first"] = unknown
                return report
            run = self.wait(run_id, request, authority, deadline)
            completed = True
            if run.get("conclusion") != "success":
                report["first"] = {"run_id": run_id, "status": run.get("status"), "conclusion": run.get("conclusion"), "cleanup_positive": False,
                                   **self.collect_failure(run_id, output, deadline - CONTROL_RESERVE)}
                return report
            report["first"] = self.observe(run, request, authority, output, deadline - CONTROL_RESERVE, duplicate=False)
            require(self.clock.monotonic() < deadline and self.clock.monotonic() < aggregate - CONTROL_RESERVE, "CONTROLLER_DEADLINE")
            deadline = min(self.clock.monotonic() + DUPLICATE_SECONDS, aggregate)
            run_id, completed = None, False
            run_id, unknown = self.dispatch(request, authority, deadline - CONTROL_RESERVE, baseline | {run["id"]}, reconcile_deadline=deadline)
            if unknown is not None:
                report["duplicate"] = unknown
                return report
            duplicate = self.wait(run_id, request, authority, deadline)
            completed = True
            report["duplicate"] = self.observe(duplicate, request, authority, output, deadline - CONTROL_RESERVE, duplicate=True)
            require(self.clock.monotonic() <= deadline and self.clock.monotonic() <= aggregate, "CONTROLLER_DEADLINE")
            report["passed"] = True
        except Exception as error:
            report["reason_code"] = error.code if isinstance(error, ControllerError) else "CONTROLLER_VERIFICATION_FAILED"
            if run_id is not None and not completed:
                report["cancel"] = self.cancel(run_id, min(deadline, aggregate))
        finally:
            report["uploaded_artifact_bytes"] = self.uploaded
            report["downloaded_artifact_bytes"] = self.downloaded
            report["extracted_bytes"] = self.unpacked
            report["elapsed_seconds"] = self.clock.monotonic() - start
            with (output / "controller-result.json").open("xb") as stream:
                stream.write(fixed.encoded(report))
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["Check", "Run"], default="Check")
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--policy", type=Path, default=Path(__file__).with_name("cloud_fixed_signing_policy.json"))
    parser.add_argument("--authority", type=Path, default=Path(__file__).with_name("cloud_fixed_signing_authority.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        request = decode(args.request.read_bytes())
        policy_raw = args.policy.read_bytes()
        policy = decode(policy_raw)
        if args.mode == "Check":
            result = fixed.dispatch_plan(request, policy)
            result.update(controller_mode="Check", signature_deadline_seconds=SIGN_SECONDS,
                          duplicate_deadline_seconds=DUPLICATE_SECONDS, aggregate_deadline_seconds=TOTAL_SECONDS)
        else:
            require(args.output is not None, "CONTROLLER_OUTPUT_REQUIRED")
            authority = decode(args.authority.read_bytes())
            validate_authority(request, policy, authority, hashlib.sha256(policy_raw).hexdigest())
            token = os.environ.get("COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN")
            result = Controller(Http(token)).run(request, policy, authority, hashlib.sha256(policy_raw).hexdigest(), args.output)
        print(json.dumps(result, allow_nan=False))
        return 0 if args.mode == "Check" or result.get("passed") is True else 2
    except Exception as error:
        code = error.code if isinstance(error, ControllerError) else "CONTROLLER_REJECTED"
        print(json.dumps({"passed": False, "reason_code": code, "automatic_retry": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(http_worker() if sys.argv[1:] == ["--http-worker"] else main())
