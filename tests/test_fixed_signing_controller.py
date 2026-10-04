"""Offline acceptance-controller behavior with synthetic API/native receipts.

No network, key/store mutation or application execution occurs in these tests.
"""

import copy
import hashlib
import io
import json
import time
import zipfile
from pathlib import Path

import pytest

from scripts import cloud_fixed_signing_controller as controller

ROOT = Path(__file__).resolve().parents[1]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def zip_bytes(values):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for path, raw in values.items():
            archive.writestr(path, raw)
    return stream.getvalue()


class FakeClock:
    def __init__(self):
        self.now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def prepared():
    fixed, runtime = controller.fixed, controller.runtime
    policy = json.loads((ROOT / "scripts/cloud_fixed_signing_policy.json").read_bytes())
    policy["execution_enabled"] = True
    policy["authorizations"] = {name: True for name in fixed.AUTHORIZATIONS}
    policy_sha = sha(fixed.encoded(policy))
    authority = json.loads((ROOT / "scripts/cloud_fixed_signing_authority.json").read_bytes())
    authority.update(enabled=True, authorization_batch="6" * 64, policy_sha256=policy_sha,
                     workflow_sha="e" * 40, implementation={"commit": "e" * 40, "tree": "f" * 40},
                     native_rehearsal_authorization_sha256="2" * 64)
    authority["execution_scope"].update(artifacts=["200"])
    for name in ("custody", "signing", "confirmation"):
        authority["approval_template"][name]["approved"] = True
    authority["approval_template"]["custody"]["access_review"]["credential_custody"]["owner_attestation_sha256"] = "3" * 64
    authority["approval_template"]["signing"]["zero_spend_sha256"] = "4" * 64
    profile = json.loads((runtime.RUNTIME / "cloud_signing_policy.json").read_bytes())
    original = b"unsigned synthetic bytes"
    signed = b"signed synthetic bytes; no cryptography"
    files = [{"path": "CostFlow.exe", "bytes": len(original), "sha256": sha(original)}]
    normalized = {"schema": "costflow.fixed_signing_inventory.v1", "source": {key: profile["source"][key] for key in ("commit", "tree")},
                  "files": files, "sign_targets": ["CostFlow.exe"], "transport_metadata": []}
    request = {"build_run_id": "100", "artifact_id": "200", "source_commit": profile["source"]["commit"], "artifact_sha256": "5" * 64,
               "manifest_sha256": sha(fixed.encoded(normalized)), "inventory_sha256": sha(fixed.encoded(files))}
    return request, policy, authority, policy_sha, profile, files, normalized, signed


def success_zip(prepared, run_id=300):
    request, _, authority, _, profile, files, normalized, signed = prepared
    runtime, fixed = controller.runtime, controller.fixed
    unsigned = {"schema": "costflow.internal_test_signing_input.v1", "scope": "fixed-artifact-request-v1", "source": profile["source"],
                "recipe_sha256": profile["recipe_sha256"], "files": files, "sign_targets": ["CostFlow.exe"], "request": request,
                "producer": {"run_id": int(request["build_run_id"])},
                "artifact": {"id": int(request["artifact_id"]), "sha256": request["artifact_sha256"]},
                "source_archive": {"bytes": 123, "sha256": "a" * 64}, "original_evidence": [], "qualification": runtime.FALSE}
    unsigned_sha = sha(fixed.encoded(unsigned))
    authority_sha = sha(fixed.encoded(authority))
    approval = runtime.approval_for(authority, request, unsigned, unsigned_sha, str(run_id), authority_sha)
    approval_sha = sha(fixed.encoded(approval))
    internal = {"mode": "internal-disposable-test-v1", **controller.trust.INTERNAL_VERIFICATION,
                **{name: True for name in ("publisher_chain_valid", "leaf_identity_valid", "code_signing_eku_valid", "certificate_constraints_valid",
                    "current_validity_valid", "cms_signature_valid", "pe_content_digest_valid", "rfc3161_sha256_imprint_valid",
                    "timestamp_signature_valid", "timestamp_eku_valid", "timestamp_chain_valid", "timestamp_time_binding_valid",
                    "timestamp_authority_revocation_qualified")}, "authenticode": "Valid", "signtool_exit_code": 0,
                "public_smartscreen_reputation_qualified": False}
    readback = {"schema": runtime.READBACK, "source": profile["source"], "unsigned_manifest_sha256": unsigned_sha,
                "files": [{"path": "CostFlow.exe", "bytes": len(signed), "sha256": sha(signed)}], "verification_policy": "internal-disposable-test-v1",
                "signatures": [{"path": "CostFlow.exe", "sha256": sha(signed), "signer": profile["signer"], "code_signing_eku": True,
                                "authenticode": "Valid", "native_trust": True, "signtool_exit_code": 0, "internal_verification": internal,
                                "timestamp": {"protocol": "RFC3161", "digest": "sha256", "verified": True,
                                              "authority_certificate_sha256": "c" * 64, "utc": "2026-10-04T00:00:00Z"}}]}
    cleanup = {name: True for name in runtime.diagnostics.KEY_FLAGS}
    cleanup.update(script_private_blob_file_created=False, abrupt_termination_proved=False)
    codes = {name: "0x00000000" for name in runtime.diagnostics.NATIVE_CODES}
    codes.update(KeyFree=None, CertificateAdd=True, CertificateDelete=True, ExceptionOperations=[])
    result = {"schema": runtime.RESULT, "stage": "complete", "succeeded": True, "source": profile["source"], "approval_sha256": approval_sha,
              "unsigned_manifest_sha256": unsigned_sha, "readback_sha256": sha(fixed.encoded(readback)), "attempts": [{"path": "CostFlow.exe", "endpoint": profile["timestamp"]["servers"][0], "exit_code": 0}],
              "cleanup": cleanup, "native_codes": codes, "release_qualified": False, "promotion_allowed": False}
    root = {"schema": "costflow.current_user_root_result.v1", "passed": True, "approval_sha256": approval_sha,
            "root_sha256": controller.trust.ROOT_SHA256, "scope": "CurrentUser/Root", "mode": "Sign", "preexisting": False, "created": True,
            **{name: True for name in ("mutation_known", "introduced_absent", "baseline_preserved", "store_closed", "cleanup_confirmed")},
            "native_codes": {"add": True, "add_error": 0, "delete": True, "delete_error": 0}, "core_exit_code": 0,
            "abrupt_termination_proved": False, "release_qualified": False, "promotion_allowed": False}
    context = {"repository": fixed.DESTINATION, "event": "workflow_dispatch", "actor": "justintanghx", "triggering_actor": "justintanghx",
               "attempt": 1, "workflow_sha": authority["workflow_sha"], "approved_workflow_sha": authority["workflow_sha"],
               "ref": "refs/tags/" + fixed.REF, "implementation": authority["implementation"]}
    values = {"request.json": request, "authority.json": authority, "context.json": context, "request-policy.json": profile,
              "approval.json": approval, "unsigned-manifest.json": unsigned, "normalized-input.json": normalized, "readback.json": readback,
              "result.json": result, "root-result.json": root,
              "private-diagnostic.json": {"schema": "costflow.signing_private_diagnostic.v1", "primary_failure": None, "cleanup_errors": [], "cleanup_errors_truncated": False},
              "supervisor.json": {"wrapper_exit_code": 0, "cleanup_qualified": True, "observer_ready": True, "observer_stopped": True,
                                  "observer_exit_code": 0, "importer_stopped": True, "actual_importer_exit_code": 0, "release_qualified": False},
              "synthetic-profile.json": {"passed": True, "windows_synthetic_qualified": True, "real_private_values_used": False, "os_store_mutated": False}}
    return zip_bytes({runtime.RESULT_ARCHIVE: zip_bytes({**{name: fixed.encoded(value) for name, value in values.items()}, "payload/CostFlow.exe": signed})})


def rejection_zip(prepared, run_id=301, code="FIXED_ARTIFACT_REPLAY"):
    request, _, authority, *_ = prepared
    diagnostic = {"schema": "costflow.signing_failure_evidence.v1", "authenticated": False, "release_qualified": False,
                  "promotion_allowed": False, "automatic_retry": False,
                  **{name: {"status": "missing", "value": None} for name in ("private_validation", "native_result", "root_final", "native_receipt_before_override")}}
    rejection = {"schema": controller.REJECTION_SCHEMA, "reason_code": code, "request": request,
                 "authorization_batch": authority["authorization_batch"], "run_id": str(run_id), "run_attempt": 1,
                 "pfx_exposed": False, "native_signing_started": False, "root_mutation_started": False}
    return zip_bytes({"costflow-fixed-request-rejection.json": controller.fixed.encoded(rejection),
                      "costflow-signing-diagnostic.zip": zip_bytes({"diagnostic.json": controller.fixed.encoded(diagnostic)})})


class FakeHttp:
    def __init__(self, prepared, clock):
        self.prepared, self.clock, self.calls = prepared, clock, []
        self.posts = 0
        self.statuses = {300: "completed", 301: "completed"}
        self.conclusions = {300: "success", 301: "failure"}
        self.payloads = {300: success_zip(prepared), 301: rejection_zip(prepared)}
        self.unknown = False
        self.unknown_rows = []
        self.identity_mutation = None
        self.dispatch_delay = 0
        self.cancelled = []
        self.history_before = []

    def run(self, run_id):
        request, _, authority, *_ = self.prepared
        value = {"id": run_id, "run_attempt": 1, "event": "workflow_dispatch", "path": ".github/workflows/" + controller.fixed.WORKFLOW,
                 "head_branch": controller.fixed.REF, "head_sha": authority["workflow_sha"], "display_title": controller.fixed.run_title(request, authority["authorization_batch"]),
                 "repository": {"full_name": controller.fixed.DESTINATION, "fork": False}, "head_repository": {"full_name": controller.fixed.DESTINATION, "fork": False},
                 "actor": {"login": "justintanghx"}, "triggering_actor": {"login": "justintanghx"}, "status": self.statuses[run_id], "conclusion": self.conclusions[run_id]}
        if self.identity_mutation:
            self.identity_mutation(value)
        return value

    def request(self, method, url, body=None, **kwargs):
        self.calls.append((method, url, body, kwargs))
        if method == "POST" and url.endswith("/dispatches"):
            self.posts += 1
            self.clock.now += self.dispatch_delay if self.posts == 1 else 0
            if self.unknown:
                raise controller.ControllerError("CONTROLLER_HTTP_UNAVAILABLE")
            run_id = 299 + self.posts
            return controller.Response(200, {"workflow_run_id": run_id, "run_url": controller.API + f"/actions/runs/{run_id}",
                                              "html_url": f"https://github.com/{controller.fixed.DESTINATION}/actions/runs/{run_id}"})
        if method == "POST" and url.endswith("/cancel"):
            run_id = int(url.split("/")[-2])
            self.cancelled.append(run_id)
            self.statuses[run_id], self.conclusions[run_id] = "completed", "cancelled"
            return controller.Response(202, {})
        if "/workflows/" in url and "/runs?" in url:
            rows = self.unknown_rows if self.posts and self.unknown else self.history_before
            return controller.Response(200, {"total_count": len(rows), "workflow_runs": rows})
        if "/artifacts/" in url and url.endswith("/zip"):
            return controller.Response(200, self.payloads[int(url.split("/")[-2]) - 1000])
        run_id = int(url.split("/actions/runs/")[1].split("/")[0].split("?")[0])
        if "/jobs?" in url:
            duplicate = run_id == 301
            names = [controller.HISTORY_STEP, controller.INTAKE_STEP, controller.SIGN_STEP, controller.PUBLICATION_STEP, controller.UPLOAD_STEP]
            steps = [{"name": name, "status": "completed", "conclusion": ("failure" if index == 0 else "skipped") if duplicate else "success"}
                     for index, name in enumerate(names)]
            return controller.Response(200, {"total_count": 1, "jobs": [{"id": run_id + 2000, "name": "sign", "run_id": run_id,
                "head_sha": self.prepared[2]["workflow_sha"], "status": "completed", "conclusion": self.conclusions[run_id], "steps": steps}]})
        if "/artifacts?" in url:
            raw = self.payloads[run_id]
            name = f"costflow-signing-diagnostic-{run_id}-attempt1" if run_id == 301 else f"costflow-fixed-signed-200-{run_id}"
            return controller.Response(200, {"total_count": 1, "artifacts": [{"id": run_id + 1000, "name": name, "expired": False,
                "size_in_bytes": len(raw), "digest": "sha256:" + sha(raw), "workflow_run": {"id": run_id}}]})
        return controller.Response(200, self.run(run_id))


def execute(prepared, tmp_path, http=None, clock=None):
    clock = clock or FakeClock()
    http = http or FakeHttp(prepared, clock)
    value = controller.Controller(http, clock).run(*prepared[:4], tmp_path / "receipt")
    return value, http, clock


def test_real_controller_gates_positive_first_and_pre_pfx_repeat_rejection(prepared, tmp_path):
    result, http, _ = execute(prepared, tmp_path)
    assert result["passed"] is True
    assert result["first"]["owned_cleanup_positive"] is True
    assert result["duplicate"]["reason_code"] == "FIXED_ARTIFACT_REPLAY"
    assert http.posts == 2
    assert [call[2]["inputs"] for call in http.calls if call[0] == "POST" and call[1].endswith("/dispatches")] == [prepared[0], prepared[0]]


def test_owner_installer_generated_packet_passes_actual_controller_gates(prepared, tmp_path):
    from scripts import install_fixed_signing_entry as helper

    request, policy, draft, policy_sha, *_ = prepared
    files = {"scripts/cloud_fixed_signing_authority.json": (ROOT / "scripts/cloud_fixed_signing_authority.json").read_bytes(),
             "scripts/cloud_fixed_signing_policy.json": controller.fixed.encoded(policy)}
    packet, permission, budget, variables = helper.authority(
        files, draft["implementation"], draft["authorization_batch"], request["artifact_id"], "b" * 64, 70,
    )
    assert budget["allocation_weighted_minutes"] == 70
    assert packet["approval_template"]["limits"]["max_weighted_minutes"] == 60
    assert permission["aggregate_seconds"] == 2100 and permission["native_qualified"] is False
    assert variables[helper.VARIABLES[2]] == sha(helper.encoded(packet))
    controller.validate_authority(request, policy, packet, policy_sha)
    values = list(prepared)
    values[2] = packet
    result, http, _ = execute(values, tmp_path)
    assert result["passed"] is True and http.posts == 2


def test_changed_native_limits_stop_before_any_http_or_dispatch(prepared, tmp_path):
    values = copy.deepcopy(prepared)
    values[2]["approval_template"]["limits"]["max_weighted_minutes"] = 70
    clock = FakeClock()
    http = FakeHttp(values, clock)
    with pytest.raises(controller.ControllerError, match="CONTROLLER_FIXED_NATIVE_SCOPE"):
        execute(values, tmp_path, http, clock)
    assert not http.calls


def test_queue_and_setup_are_inside_first_wall_deadline(prepared, tmp_path):
    clock = FakeClock()
    http = FakeHttp(prepared, clock)
    http.statuses[300] = "queued"
    result, _, clock = execute(prepared, tmp_path, http, clock)
    assert result["passed"] is False and http.posts == 1 and http.cancelled == [300]
    assert result["cancel"]["cleanup_positive"] is False
    assert clock.now <= 1800
    ordinary = [call for call in http.calls if "/cancel" not in call[1]
                and not (clock.now >= 1790 and call[3]["deadline"] == 1800)]
    assert all(call[3]["deadline"] <= 1790 for call in ordinary)
    assert next(call[3]["deadline"] for call in http.calls if call[1].endswith("/cancel")) == 1800


def test_duplicate_stops_within_five_minutes_and_total35(prepared, tmp_path):
    clock = FakeClock()
    http = FakeHttp(prepared, clock)
    http.dispatch_delay = 1780
    http.statuses[301] = "queued"
    result, _, clock = execute(prepared, tmp_path, http, clock)
    assert result["passed"] is False and http.cancelled == [301]
    assert clock.now <= 2100


@pytest.mark.parametrize("count", [0, 1, 2])
def test_uncertain_post_never_retries_and_only_unique_proved_run_may_cancel(prepared, tmp_path, count):
    clock = FakeClock()
    http = FakeHttp(prepared, clock)
    http.unknown = True
    http.statuses[300] = "queued"
    http.unknown_rows = [http.run(300)] * count
    if count == 2:
        http.unknown_rows[1] = {**http.unknown_rows[1], "id": 302}
    result, _, _ = execute(prepared, tmp_path, http, clock)
    assert result["passed"] is False and http.posts == 1
    assert http.cancelled == ([300] if count == 1 else [])


def test_first_failure_collects_readonly_metadata_without_second_dispatch(prepared, tmp_path):
    clock = FakeClock()
    http = FakeHttp(prepared, clock)
    http.conclusions[300] = "failure"
    result, _, _ = execute(prepared, tmp_path, http, clock)
    assert result["passed"] is False and http.posts == 1 and result["duplicate"] is None
    assert result["first"]["cleanup_positive"] is False


@pytest.mark.parametrize("field,value", [("run_attempt", 2), ("head_sha", "a" * 40), ("head_branch", "main"), ("event", "push")])
def test_unbound_run_is_neither_accepted_nor_cancelled(prepared, tmp_path, field, value):
    clock = FakeClock()
    http = FakeHttp(prepared, clock)
    http.identity_mutation = lambda run: run.update({field: value})
    result, _, _ = execute(prepared, tmp_path, http, clock)
    assert result["passed"] is False and http.posts == 1 and not http.cancelled


@pytest.mark.parametrize("code", ["FIXED_OTHER_FAILURE", "FIXED_BATCH_NOT_APPROVED"])
def test_other_duplicate_failure_does_not_qualify_replay(prepared, tmp_path, code):
    clock = FakeClock()
    http = FakeHttp(prepared, clock)
    http.payloads[301] = rejection_zip(prepared, code=code)
    result, _, _ = execute(prepared, tmp_path, http, clock)
    assert result["passed"] is False and http.posts == 2


@pytest.mark.parametrize("name", ["../escape", "C:/absolute", "payload/CON", "payload/name:ads", "payload/../../escape"])
def test_downloaded_zip_is_data_with_windows_path_and_crc_boundary(tmp_path, name):
    with pytest.raises(controller.ControllerError):
        controller.checked_zip(zip_bytes({name: b"bad"}), tmp_path / "fresh")


def test_unpacked_public_result_bytes_have_an_independent_cap(tmp_path):
    with pytest.raises(controller.ControllerError, match="CONTROLLER_ZIP_CAP"):
        controller.checked_zip(zip_bytes({"payload/data": b"123456789"}), tmp_path / "fresh", cap=8)
    assert not (tmp_path / "fresh").exists()


def test_inconsistent_job_step_state_blocks_before_second_dispatch(prepared, tmp_path):
    clock = FakeClock()
    http = FakeHttp(prepared, clock)
    original = http.request
    def inconsistent(method, url, body=None, **kwargs):
        response = original(method, url, body, **kwargs)
        if "/jobs?" in url:
            response.data["jobs"][0]["steps"][0]["status"] = "in_progress"
        return response
    http.request = inconsistent
    result, _, _ = execute(prepared, tmp_path, http, clock)
    assert result["passed"] is False and http.posts == 1


def test_default_check_reads_no_token_or_network(prepared, tmp_path, monkeypatch, capsys):
    policy = copy.deepcopy(prepared[1])
    policy["execution_enabled"] = False
    policy["authorizations"] = {name: False for name in controller.fixed.AUTHORIZATIONS}
    request_path, policy_path = tmp_path / "request.json", tmp_path / "policy.json"
    request_path.write_bytes(controller.fixed.encoded(prepared[0]))
    policy_path.write_bytes(controller.fixed.encoded(policy))
    original_get = controller.os.environ.get
    def limited_get(name, *args):
        if name == "COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN":
            pytest.fail("Check must not read credentials")
        return original_get(name, *args)
    monkeypatch.setattr(controller.os.environ, "get", limited_get)
    monkeypatch.setattr(controller.subprocess, "Popen", lambda *_args, **_kwargs: pytest.fail("Check must not start a transport worker"))
    assert controller.main(["--request", str(request_path), "--policy", str(policy_path)]) == 0
    assert json.loads(capsys.readouterr().out)["request_sent"] is False


def test_artifact_redirect_is_narrow_github_owned_host_only():
    assert controller.artifact_host("https://productionresultssa5.blob.core.windows.net/opaque?secret=redacted")
    assert not controller.artifact_host("https://attacker.blob.core.windows.net/path")
    assert not controller.artifact_host("https://productionresultssa5.blob.core.windows.net.attacker.invalid/path")
    assert not controller.artifact_host("http://productionresultssa5.blob.core.windows.net/path")


class Stream:
    def __init__(self, status, raw, headers=None):
        self.status, self.headers = status, headers or {}
        self.data = io.BytesIO(raw)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, size):
        return self.data.read(size)


class Opener:
    def __init__(self, streams):
        self.streams, self.requests = list(streams), []

    def open(self, request, **kwargs):
        self.requests.append(request)
        return self.streams.pop(0)


def test_real_transport_keeps_token_on_api_only_and_never_forwards_cookie():
    http = controller.Http("private-controller-token", FakeClock())
    external = "https://productionresultssa5.blob.core.windows.net/opaque?presigned=never-logged"
    opener = Opener([Stream(302, b"", {"Location": external}), Stream(200, b"ZIP data")])
    http.opener = opener
    result = controller.Controller(http, http.clock).download(123, 30)
    assert result == b"ZIP data"
    assert opener.requests[0].get_header("Authorization") == "Bearer private-controller-token"
    assert opener.requests[1].get_header("Authorization") is None
    assert opener.requests[1].get_header("Cookie") is None


def test_transport_does_not_follow_dispatch_post_redirect(prepared):
    http = controller.Http("private-controller-token", FakeClock())
    http.opener = Opener([Stream(302, b"", {"Location": "https://productionresultssa5.blob.core.windows.net/opaque"})])
    response = http.request("POST", controller.API + f"/actions/workflows/{controller.fixed.WORKFLOW}/dispatches",
                            {"ref": controller.fixed.REF, "inputs": prepared[0]}, deadline=30)
    assert response.status == 302 and len(http.opener.requests) == 1
    assert http.opener.requests[0].get_header("Content-type") == "application/json"


@pytest.mark.parametrize("mutation", ["missing", "other_ref", "extra_body", "extra_input", "missing_input"])
def test_transport_dispatch_body_is_closed_fixed_ref_and_exact_six_fields(prepared, mutation):
    http = controller.Http("private-controller-token", FakeClock(), opener=Opener([]))
    body = {"ref": controller.fixed.REF, "inputs": copy.deepcopy(prepared[0])}
    if mutation == "missing":
        body = None
    elif mutation == "other_ref":
        body["ref"] = "main"
    elif mutation == "extra_body":
        body["arbitrary"] = "data"
    elif mutation == "extra_input":
        body["inputs"]["script"] = "do not execute"
    else:
        body["inputs"].pop("inventory_sha256")
    with pytest.raises(controller.ControllerError, match="CONTROLLER_REQUEST_BODY"):
        http.request("POST", controller.API + f"/actions/workflows/{controller.fixed.WORKFLOW}/dispatches", body, deadline=30)
    assert not http.opener.requests


@pytest.mark.parametrize("method,url,external", [
    ("GET", controller.API + "/actions/runs/300", False),
    ("POST", controller.API + "/actions/runs/300/cancel", False),
    ("GET", "https://productionresultssa5.blob.core.windows.net/opaque?presigned=never-logged", True),
])
def test_transport_read_cancel_and_external_download_accept_no_body(method, url, external):
    http = controller.Http("private-controller-token", FakeClock(), opener=Opener([]))
    with pytest.raises(controller.ControllerError, match="CONTROLLER_REQUEST_BODY"):
        http.request(method, url, {"arbitrary": "data"}, deadline=30, external=external)
    assert not http.opener.requests


@pytest.mark.parametrize("partial_frame", [False, True])
def test_blocked_production_worker_is_killed_and_unknown_post_never_retries(prepared, tmp_path, monkeypatch, partial_frame):
    actual_popen = controller.subprocess.Popen
    children, commands, environments = [], [], []
    marker = tmp_path / "late-dispatch.txt"
    code = ("import sys,time,pathlib;sys.stdin.buffer.read();"
            + ("sys.stdout.buffer.write(b'\\0'*8+b'partial');sys.stdout.buffer.flush();" if partial_frame else "")
            + f"time.sleep(60);pathlib.Path({str(marker)!r}).write_text('late-dispatch')")
    def local_blocked_worker(args, **kwargs):
        commands.append(args)
        environments.append(kwargs["env"])
        process = actual_popen([controller.sys.executable, "-I", "-B", "-c", code], **kwargs)
        children.append(process)
        return process
    monkeypatch.setattr(controller.subprocess, "Popen", local_blocked_worker)
    monkeypatch.setattr(controller, "WORKER_STOP_RESERVE", 0.05)
    for name in ("COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN", "COSTFLOW_SIGNING_LEAF_PFX_B64",
                 "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD", "GITHUB_TOKEN", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "must-not-reach-child")
    http = controller.Http("private-pipe-token")
    started = time.monotonic()
    run_id, result = controller.Controller(http).dispatch(prepared[0], prepared[2], started + 0.4, set())
    assert time.monotonic() - started < 1.2
    assert run_id is None and result["dispatch_unknown"] is True
    assert result["automatic_retry"] is False and result["cleanup_positive"] is False and "cancel" not in result
    assert len(children) == 1 and children[0].poll() is not None
    assert children[0].stdin.closed and children[0].stdout.closed and not marker.exists()
    assert "private-pipe-token" not in repr(commands)
    assert all(set(environment) <= {"SystemRoot"} for environment in environments)


def test_large_binary_worker_frame_does_not_use_blocking_pipe_recv(monkeypatch):
    actual_popen = controller.subprocess.Popen
    metadata = json.dumps({"status": 200, "headers": {}, "binary": True, "error": None}, separators=(",", ":")).encode()
    code = (f"import sys;sys.stdin.buffer.read();m={metadata!r};"
            "sys.stdout.buffer.write(len(m).to_bytes(8,'big')+m+b'x'*(1024*1024));sys.stdout.buffer.flush()")
    children = []
    def local_result_worker(_args, **kwargs):
        process = actual_popen([controller.sys.executable, "-I", "-B", "-c", code], **kwargs)
        children.append(process)
        return process
    monkeypatch.setattr(controller.subprocess, "Popen", local_result_worker)
    response = controller.Http("private-pipe-token").request(
        "GET", controller.API + "/actions/artifacts/123/zip", deadline=time.monotonic() + 5, binary=True, cap=2 * 1024 * 1024,
    )
    assert response.status == 200 and response.data == b"x" * (1024 * 1024)
    assert children[0].poll() == 0 and children[0].stdout.closed


def test_actual_isolated_worker_rejects_privileged_endpoint_without_network():
    with pytest.raises(controller.ControllerError, match="CONTROLLER_ENDPOINT_REJECTED"):
        controller.Http("private-pipe-token").request("GET", controller.API + "/actions/secrets", deadline=time.monotonic() + 5)


@pytest.mark.parametrize("suffix,method", [("/actions/secrets", "GET"), ("/actions/workflows/other.yml/dispatches", "POST"), ("/actions/runs/300/rerun", "POST"), ("/actions/runs/300", "DELETE")])
def test_transport_has_no_adjacent_privileged_action(suffix, method):
    http = controller.Http("private-controller-token", FakeClock())
    http.opener = Opener([])
    with pytest.raises(controller.ControllerError):
        http.request(method, controller.API + suffix, deadline=30)
    assert not http.opener.requests


def test_download_byte_budget_is_aggregate_across_artifacts(monkeypatch):
    monkeypatch.setattr(controller, "DOWNLOAD_CAP", 8)
    http = controller.Http("private-controller-token", FakeClock())
    http.opener = Opener([Stream(200, b"12345"), Stream(200, b"6789")])
    value = controller.Controller(http, http.clock)
    assert value.download(123, 30) == b"12345"
    with pytest.raises(controller.ControllerError):
        value.download(124, 30)


@pytest.mark.parametrize("filename,field,value", [("root-result.json", "cleanup_confirmed", False), ("supervisor.json", "observer_stopped", False), ("synthetic-profile.json", "os_store_mutated", True)])
def test_positive_bundle_bad_cleanup_blocks_second_dispatch(prepared, tmp_path, filename, field, value):
    clock = FakeClock()
    http = FakeHttp(prepared, clock)
    with zipfile.ZipFile(io.BytesIO(http.payloads[300])) as outer:
        with zipfile.ZipFile(io.BytesIO(outer.read(controller.runtime.RESULT_ARCHIVE))) as archive:
            values = {name: archive.read(name) for name in archive.namelist()}
    receipt = json.loads(values[filename])
    receipt[field] = value
    values[filename] = controller.fixed.encoded(receipt)
    http.payloads[300] = zip_bytes({controller.runtime.RESULT_ARCHIVE: zip_bytes(values)})
    result, _, _ = execute(prepared, tmp_path, http, clock)
    assert result["passed"] is False and http.posts == 1
