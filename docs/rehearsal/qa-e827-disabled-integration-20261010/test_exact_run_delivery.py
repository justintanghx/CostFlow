"""Cloud doubles exercise real frozen HTTP/ZIP/path helpers; no native grant."""

import copy
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parent
CONTROLLER = Path("/workspace/CostFlow-CI-integration-20261008")
sys.path.insert(0, str(CONTROLLER))
http = importlib.import_module("scripts.cloud_release_assets")
qa = importlib.import_module("scripts.cloud_windows_acceptance")
trust = importlib.import_module("scripts.cloud_qa_verification_trust")
outer = importlib.import_module("scripts.cloud_windows_outer_acceptance")

spec = importlib.util.spec_from_file_location("exact_run_delivery", ROOT / "exact_run_delivery.py")
delivery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(delivery)
MODULES = (http, qa, trust, outer)


def timestamp(value):
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def archive(parts):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, body in parts.items():
            z.writestr(name, body)
    return stream.getvalue()


class Response(io.BytesIO):
    def __init__(self, raw=b"", status=200, headers=None):
        super().__init__(raw)
        self.status = status
        self.headers = headers or {}

    def read1(self, size):
        return self.read(size)


class FakeTransport:
    def __init__(self, fixture):
        self.fixture = fixture
        self.requests = []
        self.overrides = {}
        self.redirect = False
        self.storage = {}

    def open(self, url, headers, timeout):
        self.requests.append((url, dict(headers), timeout))
        if urlsplit(url).hostname != "api.github.com":
            assert "Authorization" not in headers
            return Response(self.storage[url])
        route = urlsplit(url).path.split("/CostFlow-Signing/", 1)[1]
        if route in self.overrides:
            value = self.overrides[route]
            return value() if callable(value) else Response(value)
        f = self.fixture
        if route == "actions/workflows/" + Path(delivery.ISSUER_WORKFLOW).name + "/runs":
            value = {"total_count": len(f.candidates), "workflow_runs": f.candidates}
        elif route in {"actions/runs/101", "actions/runs/202"}:
            value = f.runs[int(route.rsplit("/", 1)[1])]
        elif route.endswith("/attempts/1/jobs"):
            rows = f.jobs[int(route.split("/")[2])]
            value = {"total_count": len(rows), "jobs": rows}
        elif route in {"actions/runs/101/artifacts", "actions/runs/202/artifacts"}:
            rows = f.artifacts[int(route.split("/")[2])]
            value = {"total_count": len(rows), "artifacts": rows}
        elif route.endswith("/zip"):
            body = f.blobs[int(route.split("/")[2])]
            if self.redirect:
                location = "https://owned.blob.core.windows.net/packet?sig=" + route.split("/")[2]
                self.storage[location] = body
                return Response(status=302, headers={"Location": location})
            return Response(body)
        elif route.startswith("actions/artifacts/"):
            identity = int(route.rsplit("/", 1)[1])
            value = next(a for rows in f.artifacts.values() for a in rows if a["id"] == identity)
        else:
            raise AssertionError("Unexpected route: " + route)
        return Response(delivery.encoded(value))


@pytest.fixture
def f(tmp_path, monkeypatch):
    base = datetime.now(UTC)
    mono = time.monotonic()
    value = SimpleNamespace(
        tmp=tmp_path, base=base, elapsed=0.0, runs={}, jobs={}, artifacts={}, blobs={}
    )
    value.now = lambda: base + timedelta(seconds=value.elapsed)
    value.clock = lambda: mono + value.elapsed
    value.pause = lambda seconds: setattr(value, "elapsed", value.elapsed + seconds)
    value.sid = "S-1-5-21-1-2-3-4"
    monkeypatch.setattr(trust, "account_sid", lambda: value.sid)
    value.issuer_pin = {
        "repository": delivery.REPOSITORY,
        "commit": "a" * 40,
        "ref": "refs/tags/controlled-issuer-v1",
        "workflow_path": delivery.ISSUER_WORKFLOW,
        "workflow_sha256": "b" * 64,
        "job_name": "exact_run_approvals",
    }
    value.qa_pin = {
        **value.issuer_pin,
        "commit": "c" * 40,
        "ref": "refs/tags/controlled-qa-v1",
        "workflow_path": delivery.QA_WORKFLOW,
        "job_name": "completed_package_qa",
    }
    value.context = {
        "repository": delivery.REPOSITORY,
        "event": "workflow_dispatch",
        "workflow_sha": "c" * 40,
        "ref": value.qa_pin["ref"],
        "run_id": "101",
        "actor": delivery.OWNER,
        "triggering_actor": delivery.OWNER,
        "attempt": 1,
        "account_sid": value.sid,
    }
    value.challenge = {
        "schema": "costflow.completed_qa_runtime_challenge.v1",
        "approval": False,
        "owner_batch_sha256": "d" * 64,
        "controller_source": delivery.CONTROLLER,
        "qa_context": value.context,
    }
    raw_challenge = delivery.encoded(value.challenge)
    value.blobs[301] = archive({"costflow-completed-qa-challenge.json": raw_challenge})
    value.qa_body = json.loads((trust.ROOT / trust.TEMPLATE).read_bytes())
    value.qa_body.update(
        enabled=True,
        temporary_current_user_root_approved=True,
        windows_rehearsal_qualified=True,
        pending=[],
        qa_context=value.context,
        implementation=delivery.CONTROLLER,
        source={"commit": "e" * 40, "tree": "f" * 40, "release_version": "controlled-version"},
    )
    value.outer_body = json.loads(
        (outer.ROOT / "scripts/cloud_windows_outer_approval.disabled.json").read_bytes()
    )
    value.outer_body.update(
        enabled=True,
        installer_execution_allowed=True,
        machine_public_trust_mutation_allowed=True,
        owner_elevation_approved=True,
        owner_interaction_approved=True,
        controller_source=delivery.CONTROLLER,
        source=value.qa_body["source"],
    )
    value.qa_raw = delivery.encoded(value.qa_body)
    value.outer_raw = delivery.encoded(value.outer_body)
    value.auth = {
        "schema": "costflow.qa_exact_run_delivery_authorization.v1",
        "delivery_approved": True,
        "qualification_bridge_only": True,
        "unattended_allowed": False,
        "signing_allowed": False,
        "production_allowed": False,
        "controller_source": delivery.CONTROLLER,
        "delivery_code_sha256": delivery.digest((ROOT / "exact_run_delivery.py").read_bytes()),
        "issuer_pin": value.issuer_pin,
        "qa_pin": value.qa_pin,
        "qa_context": value.context,
        "qa_job_started_utc": timestamp(base - timedelta(seconds=120)),
        "challenge": {
            "artifact_id": 301,
            "archive_bytes": len(value.blobs[301]),
            "archive_sha256": delivery.digest(value.blobs[301]),
            "json_sha256": delivery.digest(raw_challenge),
            "created_utc": timestamp(base - timedelta(seconds=5)),
        },
        "approval_hashes": {
            "qa": delivery.digest(value.qa_raw),
            "outer": delivery.digest(value.outer_raw),
        },
        "approved_utc": timestamp(base - timedelta(seconds=2)),
        "expires_utc": timestamp(base + timedelta(seconds=30)),
    }
    value.config = {
        "schema": "costflow.qa_exact_run_receiver_pin.v1",
        "controller_source": delivery.CONTROLLER,
        "delivery_code_sha256": value.auth["delivery_code_sha256"],
        "issuer_pin": value.issuer_pin,
        "qa_job_name": "completed_package_qa",
    }

    def host(pin, run, os_name):
        return {
            "GITHUB_ACTIONS": "true",
            "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_OS": os_name,
            "GITHUB_REPOSITORY": delivery.REPOSITORY,
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_ACTOR": delivery.OWNER,
            "GITHUB_TRIGGERING_ACTOR": delivery.OWNER,
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_RUN_ID": run,
            "GITHUB_SHA": pin["commit"],
            "GITHUB_WORKFLOW_SHA": pin["commit"],
            "GITHUB_REF": pin["ref"],
            "GITHUB_WORKFLOW_REF": delivery.REPOSITORY
            + "/"
            + pin["workflow_path"]
            + "@"
            + pin["ref"],
            "GITHUB_TOKEN": "controlled-READ-only-token",
            "BATCH_STARTED_UTC": value.auth["qa_job_started_utc"],
        }

    value.issuer_env, value.qa_env = (
        host(value.issuer_pin, "202", "Linux"),
        host(value.qa_pin, "101", "Windows"),
    )
    value.qa_env["COSTFLOW_QA_CHALLENGE_STARTED_UTC"] = value.auth["challenge"]["created_utc"]
    for run, pin in [(101, value.qa_pin), (202, value.issuer_pin)]:
        value.runs[run] = {
            "id": run,
            "run_attempt": 1,
            "event": "workflow_dispatch",
            "head_sha": pin["commit"],
            "head_branch": pin["ref"].removeprefix("refs/tags/"),
            "path": pin["workflow_path"],
            "repository": {"full_name": delivery.REPOSITORY},
            "head_repository": {"full_name": delivery.REPOSITORY, "fork": False},
            "actor": {"login": delivery.OWNER},
            "triggering_actor": {"login": delivery.OWNER},
            "status": "in_progress",
            "conclusion": None,
        }
        value.jobs[run] = [
            {
                "id": run + 500,
                "run_id": run,
                "name": pin["job_name"],
                "status": "in_progress",
                "conclusion": None,
                "started_at": value.auth["qa_job_started_utc"] if run == 101 else timestamp(base),
            }
        ]
    value.runs[202]["display_title"] = "costflow-qa-exact-run-101-attempt1-" + delivery.digest(
        delivery.encoded(value.auth)
    )
    value.candidates = [value.runs[202]]
    value.artifacts[101] = [
        {
            "id": 301,
            "name": "costflow-completed-qa-challenge-101-attempt1",
            "expired": False,
            "size_in_bytes": len(value.blobs[301]),
            "digest": "sha256:" + delivery.digest(value.blobs[301]),
            "created_at": value.auth["challenge"]["created_utc"],
            "expires_at": timestamp(base - timedelta(seconds=5) + timedelta(days=1)),
            "workflow_run": {
                "id": 101,
                "head_sha": value.qa_pin["commit"],
                "head_branch": value.runs[101]["head_branch"],
            },
        }
    ]
    value.artifacts[202] = []
    value.transport = FakeTransport(value)

    def emit():
        auth_raw = delivery.encoded(value.auth)
        value.runs[202]["display_title"] = "costflow-qa-exact-run-101-attempt1-" + delivery.digest(
            auth_raw
        )
        result = delivery.issuer(
            auth_raw,
            delivery.digest(auth_raw),
            value.qa_raw,
            value.outer_raw,
            value.issuer_env,
            tmp_path / "packet",
            MODULES,
            transport=value.transport,
            clock=value.clock,
            now=value.now,
        )
        packet = tmp_path / "packet"
        assert {p.name for p in packet.iterdir()} == delivery.MEMBERS
        # upload-artifact receives packet/*.json, creating four direct ZIP members.
        value.blobs[302] = archive({p.name: p.read_bytes() for p in packet.iterdir()})
        value.runs[202].update(status="completed", conclusion="success")
        value.jobs[202][0].update(status="completed", conclusion="success")
        value.artifacts[202] = [
            {
                "id": 302,
                "name": "costflow-qa-exact-run-approvals-101-attempt1",
                "expired": False,
                "size_in_bytes": len(value.blobs[302]),
                "digest": "sha256:" + delivery.digest(value.blobs[302]),
                "created_at": timestamp(base),
                "expires_at": timestamp(base + timedelta(days=1)),
                "workflow_run": {
                    "id": 202,
                    "head_sha": value.issuer_pin["commit"],
                    "head_branch": value.runs[202]["head_branch"],
                },
            }
        ]
        return result

    value.emit = emit
    value.receive = lambda: delivery.receiver(
        delivery.encoded(value.config),
        delivery.digest(delivery.encoded(value.config)),
        value.qa_env,
        tmp_path,
        MODULES,
        transport=value.transport,
        clock=value.clock,
        now=value.now,
        pause=value.pause,
    )
    return value


def test_real_issuer_and_receiver_copy_external_bytes_without_minting_scope(f):
    originals = (copy.deepcopy(f.auth), f.qa_raw, f.outer_raw)
    f.emit()
    ready = f.receive()
    assert (f.auth, f.qa_raw, f.outer_raw) == originals
    assert (f.tmp / "costflow-derived-qa-approval/approval.json").read_bytes() == f.qa_raw
    assert (
        f.tmp / "costflow-completed-qa-approval/outer-approval.json"
    ).read_bytes() == f.outer_raw
    assert ready["approval_hashes"] == f.auth["approval_hashes"]
    assert ready["qa_run_id"] == "101" and ready["attempt"] == 1
    assert (f.tmp / "costflow-exact-run-delivery/ready.json").is_file()
    assert all("git/" not in u and "dispatch" not in u for u, _, _ in f.transport.requests)


@pytest.mark.parametrize(
    "field,bad",
    [
        ("delivery_approved", False),
        ("unattended_allowed", True),
        ("signing_allowed", True),
        ("production_allowed", True),
        ("qualification_bridge_only", False),
        ("delivery_code_sha256", "0" * 64),
        ("controller_source", {"commit": "1" * 40, "tree": "2" * 40}),
        ("expires_utc", "2000-01-01T00:00:00Z"),
        ("approved_utc", "2099-01-01T00:00:00Z"),
    ],
)
def test_owner_authorization_rejects_bad_scope_source_and_time(f, field, bad):
    f.auth[field] = bad
    with pytest.raises(delivery.Rejected):
        f.emit()
    assert not (f.tmp / "packet").exists()


@pytest.mark.parametrize(
    "field,bad",
    [
        ("attempt", 2),
        ("attempt", True),
        ("run_id", "102"),
        ("account_sid", ""),
        ("workflow_sha", "0" * 40),
        ("actor", "other"),
        ("ref", "refs/heads/main"),
    ],
)
def test_owner_authorization_rejects_context_changes(f, field, bad):
    f.auth["qa_context"] = dict(f.auth["qa_context"])
    f.auth["qa_context"][field] = bad
    with pytest.raises(delivery.Rejected):
        f.emit()


@pytest.mark.parametrize(
    "field,bad",
    [
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("GITHUB_ACTOR", "other"),
        ("GITHUB_WORKFLOW_SHA", "0" * 40),
        ("GITHUB_REF", "refs/heads/main"),
        ("SIGNING_PRIVATE", "controlled-secret"),
    ],
)
def test_issuer_host_rejects_rerun_source_and_signing_custody(f, field, bad):
    f.issuer_env[field] = bad
    with pytest.raises(delivery.Rejected):
        f.emit()


@pytest.mark.parametrize(
    "body,field,bad",
    [
        ("qa", "enabled", False),
        ("qa", "windows_rehearsal_qualified", False),
        ("qa", "installer_execution_allowed", True),
        ("qa", "machine_trust_allowed", True),
        ("outer", "machine_public_trust_mutation_allowed", False),
        ("outer", "signing_allowed", True),
        ("outer", "production_allowed", True),
        ("outer", "qa_context", {}),
    ],
)
def test_externally_hashed_bodies_still_cannot_expand_or_remove_scopes(f, body, field, bad):
    selected = f.qa_body if body == "qa" else f.outer_body
    selected[field] = bad
    f.qa_raw = delivery.encoded(f.qa_body)
    f.outer_raw = delivery.encoded(f.outer_body)
    f.auth["approval_hashes"] = {
        "qa": delivery.digest(f.qa_raw),
        "outer": delivery.digest(f.outer_raw),
    }
    with pytest.raises(delivery.Rejected):
        f.emit()


@pytest.mark.parametrize(
    "fault",
    [
        "actor",
        "triggering_actor",
        "source",
        "ref",
        "path",
        "attempt",
        "fork",
        "cancelled",
        "job_count",
        "job_name",
        "job_state",
    ],
)
def test_receiver_rejects_issuer_provenance_and_terminal_drift(f, fault):
    f.emit()
    run = f.runs[202]
    if fault in {"actor", "triggering_actor"}:
        run[fault] = {"login": "other"}
    elif fault == "source":
        run["head_sha"] = "0" * 40
    elif fault == "ref":
        run["head_branch"] = "main"
    elif fault == "path":
        run["path"] = "other.yml"
    elif fault == "attempt":
        run["run_attempt"] = 2
    elif fault == "fork":
        run["head_repository"]["fork"] = True
    elif fault == "cancelled":
        run["conclusion"] = "cancelled"
    elif fault == "job_count":
        f.jobs[202].append(copy.deepcopy(f.jobs[202][0]))
    elif fault == "job_name":
        f.jobs[202][0]["name"] = "unreviewed"
    elif fault == "job_state":
        f.jobs[202][0]["conclusion"] = "failure"
    with pytest.raises(delivery.Rejected):
        f.receive()
    assert not (f.tmp / "costflow-exact-run-delivery/ready.json").exists()


@pytest.mark.parametrize(
    "fault", ["duplicate", "self", "changed_hash_title", "too_many", "partial_collection"]
)
def test_receiver_rejects_ambiguous_self_or_truncated_discovery(f, fault):
    f.emit()
    if fault == "duplicate":
        f.candidates.append({**f.runs[202], "id": 203, "conclusion": "cancelled"})
    elif fault == "self":
        f.candidates = [{**f.runs[202], "id": 101}]
    elif fault == "changed_hash_title":
        f.runs[202]["display_title"] = "costflow-qa-exact-run-101-attempt1-" + "1" * 64
    else:
        route = "actions/workflows/" + Path(delivery.ISSUER_WORKFLOW).name + "/runs"
        f.transport.overrides[route] = delivery.encoded(
            {"total_count": 101 if fault == "too_many" else 2, "workflow_runs": f.candidates}
        )
    with pytest.raises(delivery.Rejected):
        f.receive()


@pytest.mark.parametrize(
    "fault",
    [
        "expired",
        "digest",
        "size",
        "run",
        "source",
        "branch",
        "duplicate",
        "retention",
        "past_expiry",
    ],
)
def test_receiver_rejects_artifact_provenance_hash_and_retention(f, fault):
    f.emit()
    item = f.artifacts[202][0]
    if fault == "expired":
        item["expired"] = True
    elif fault == "digest":
        item["digest"] = "sha256:" + "0" * 64
    elif fault == "size":
        item["size_in_bytes"] = delivery.PACKET_CAP + 1
    elif fault == "run":
        item["workflow_run"]["id"] = 101
    elif fault == "source":
        item["workflow_run"]["head_sha"] = "0" * 40
    elif fault == "branch":
        item["workflow_run"]["head_branch"] = "main"
    elif fault == "duplicate":
        f.artifacts[202].append(copy.deepcopy(item))
    elif fault == "retention":
        item["expires_at"] = timestamp(f.base + timedelta(days=1, seconds=1))
    elif fault == "past_expiry":
        item["expires_at"] = timestamp(f.base - timedelta(seconds=1))
    with pytest.raises(delivery.Rejected):
        f.receive()


def replace_packet(f, parts):
    f.blobs[302] = archive(parts)
    f.artifacts[202][0].update(
        size_in_bytes=len(f.blobs[302]), digest="sha256:" + delivery.digest(f.blobs[302])
    )


@pytest.mark.parametrize(
    "fault",
    [
        "body_hash",
        "unknown",
        "traversal",
        "oversized",
        "receipt",
        "auth_duplicate_key",
        "malformed_json",
        "truncated_zip",
        "invalid_sid",
    ],
)
def test_receiver_rejects_bad_packet_even_when_official_archive_hash_matches(f, fault):
    f.emit()
    with zipfile.ZipFile(io.BytesIO(f.blobs[302])) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    if fault == "body_hash":
        parts["outer-approval.json"] += b" "
    elif fault == "unknown":
        parts["extra.json"] = b"{}"
    elif fault == "traversal":
        parts["../outside.json"] = parts.pop("qa-approval.json")
    elif fault == "oversized":
        parts["qa-approval.json"] = b" " * (delivery.BODY_CAP + 1)
    elif fault == "receipt":
        parts["delivery-receipt.json"] = b"{}"
    elif fault == "auth_duplicate_key":
        parts["owner-authorization.json"] = b'{"schema":"x","schema":"y"}'
    elif fault == "malformed_json":
        parts["owner-authorization.json"] = b"{"
    elif fault == "invalid_sid":
        f.sid = "S-1-5-21-9-9-9-9"
    replace_packet(f, parts)
    if fault == "truncated_zip":
        f.blobs[302] = f.blobs[302][:-16]
        f.artifacts[202][0].update(
            size_in_bytes=len(f.blobs[302]), digest="sha256:" + delivery.digest(f.blobs[302])
        )
    with pytest.raises(delivery.Rejected):
        f.receive()
    assert not (f.tmp / "costflow-exact-run-delivery/ready.json").exists()


def test_no_issuer_fails_once_at_existing_challenge_window_without_dispatch_or_retry(f):
    f.candidates = []
    with pytest.raises(delivery.Rejected, match="DEADLINE"):
        f.receive()
    assert f.elapsed <= 55.01
    assert not (f.tmp / "costflow-exact-run-delivery/ready.json").exists()
    with pytest.raises(delivery.Rejected, match="LOCAL_REPLAY"):
        f.receive()


def test_queue_wait_can_complete_only_inside_same_original_deadline(f):
    f.emit()
    f.runs[202].update(status="queued", conclusion=None)

    def advance(seconds):
        f.elapsed += seconds
        if f.elapsed >= 3:
            f.runs[202].update(status="completed", conclusion="success")

    f.pause = advance
    ready = f.receive()
    assert ready["issuer_run_id"] == "202" and f.elapsed == 3


@pytest.mark.parametrize(
    "fault",
    ["original_clock", "challenge_age", "authorized_expiry", "deadline_extension", "start_drift"],
)
def test_original_clock_and_external_window_cannot_be_reset(f, fault):
    if fault == "deadline_extension":
        f.auth["expires_utc"] = timestamp(f.base + timedelta(seconds=56))
        with pytest.raises(delivery.Rejected, match="DEADLINE"):
            f.emit()
        return
    f.emit()
    if fault == "original_clock":
        f.qa_env["BATCH_STARTED_UTC"] = timestamp(f.base - timedelta(seconds=1171))
    elif fault == "challenge_age":
        f.elapsed = 56
    elif fault == "authorized_expiry":
        f.elapsed = 31
    elif fault == "start_drift":
        f.jobs[101][0]["started_at"] = timestamp(f.base - timedelta(seconds=121))
    with pytest.raises(delivery.Rejected):
        f.receive()


def test_repeated_receive_and_duplicate_destinations_never_overwrite(f):
    f.emit()
    f.receive()
    raw = (f.tmp / "costflow-derived-qa-approval/approval.json").read_bytes()
    with pytest.raises(delivery.Rejected, match="LOCAL_REPLAY"):
        f.receive()
    assert (f.tmp / "costflow-derived-qa-approval/approval.json").read_bytes() == raw


def test_existing_destination_is_retained(f):
    f.emit()
    p = f.tmp / "costflow-derived-qa-approval/approval.json"
    p.parent.mkdir()
    p.write_bytes(b"owned")
    with pytest.raises(delivery.Rejected, match="DESTINATION_REPLAY"):
        f.receive()
    assert (
        p.read_bytes() == b"owned"
        and not (f.tmp / "costflow-exact-run-delivery/ready.json").exists()
    )


def test_partial_write_has_no_ready_gate_and_no_second_try(f, monkeypatch):
    f.emit()
    real = delivery.exclusive

    def fail(path, raw, module):
        if path.name == "outer-approval.json":
            raise OSError("controlled failure")
        real(path, raw, module)

    monkeypatch.setattr(delivery, "exclusive", fail)
    with pytest.raises(OSError):
        f.receive()
    assert (f.tmp / "costflow-derived-qa-approval/approval.json").exists()
    assert not (f.tmp / "costflow-exact-run-delivery/ready.json").exists()
    with pytest.raises(delivery.Rejected, match="LOCAL_REPLAY"):
        f.receive()


def test_symlink_destination_parent_rejected(f):
    f.emit()
    elsewhere = f.tmp / "elsewhere"
    elsewhere.mkdir()
    (f.tmp / "costflow-derived-qa-approval").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(RuntimeError):
        f.receive()
    assert list(elsewhere.iterdir()) == []


def test_cancelled_wait_stays_consumed_locally(f):
    f.candidates = []

    def interrupt(_):
        raise KeyboardInterrupt

    f.pause = interrupt
    with pytest.raises(KeyboardInterrupt):
        f.receive()
    with pytest.raises(delivery.Rejected, match="LOCAL_REPLAY"):
        f.receive()


def test_http_failure_is_not_retried(f):
    route = "actions/runs/101"
    f.transport.overrides[route] = lambda: Response(status=503)
    with pytest.raises(delivery.Rejected):
        f.receive()
    assert sum(urlsplit(u).path.endswith("/" + route) for u, _, _ in f.transport.requests) == 1


def test_real_http_wall_bound_and_sanitized_exception():
    class Hang:
        def open(self, *args):
            time.sleep(0.1)
            raise RuntimeError("controlled-secret-url")

    started = time.monotonic()
    with pytest.raises(delivery.Rejected, match="HTTP") as result:
        delivery.request(
            http, Hang(), "actions/runs/101", "controlled-token", started + 0.025, 1024
        )
    assert time.monotonic() - started < 0.09
    assert "controlled" not in str(result.value)


def test_redirect_never_receives_bearer(f):
    f.transport.redirect = True
    f.emit()
    f.receive()
    assert any(
        urlsplit(u).hostname.endswith(".blob.core.windows.net") for u, _, _ in f.transport.requests
    )
    assert all(
        "Authorization" not in h
        for u, h, _ in f.transport.requests
        if urlsplit(u).hostname != "api.github.com"
    )


@pytest.mark.parametrize(
    "location",
    [
        "http://owned.blob.core.windows.net/p?sig=x",
        "https://attacker.example/p?sig=x",
        "https://user:pw@owned.blob.core.windows.net/p?sig=x",
    ],
)
def test_unapproved_redirect_is_rejected_without_following(f, location):
    route = "actions/artifacts/301/zip"
    f.transport.overrides[route] = lambda: Response(status=302, headers={"Location": location})
    with pytest.raises(delivery.Rejected):
        f.receive()
    assert all(urlsplit(u).hostname == "api.github.com" for u, _, _ in f.transport.requests)


def test_api_and_json_size_truncation_are_terminal(f):
    f.transport.overrides["actions/runs/101"] = b"x" * (delivery.METADATA_CAP + 1)
    with pytest.raises(delivery.Rejected, match="HTTP_CAP"):
        f.receive()
    with pytest.raises(delivery.Rejected, match="JSON_CAP"):
        delivery.decode(b"x" * (delivery.BODY_CAP + 1))
    with pytest.raises(delivery.Rejected, match="JSON"):
        delivery.decode(b"{")


def test_cli_default_disabled_and_errors_never_print_owner_data(f, monkeypatch, capsys):
    assert delivery.main(["issuer", "--controller-root", str(CONTROLLER)]) == 2
    assert "disabled" in capsys.readouterr().err
    root = f.tmp / "costflow-qa-exact-run-owner"
    root.mkdir()
    for name in ["owner-authorization.json", "qa-approval.json", "outer-approval.json"]:
        (root / name).write_bytes(b"{}")
    monkeypatch.setenv("RUNNER_TEMP", str(f.tmp))
    monkeypatch.setattr(delivery, "load_modules", lambda _: MODULES)

    def fail(*args, **kwargs):
        raise RuntimeError("controlled-password and URL")

    monkeypatch.setattr(delivery, "issuer", fail)
    assert delivery.main(["issuer", "--controller-root", str(CONTROLLER), "--apply"]) == 2
    assert "controlled" not in capsys.readouterr().err


def test_frozen_controller_identity_and_external_script_location_are_real():
    modules = delivery.load_modules(CONTROLLER)
    assert modules[0] is http and not Path(delivery.__file__).is_relative_to(CONTROLLER)


def test_supplied_owner_authorization_digest_must_match_exact_bytes(f):
    with pytest.raises(delivery.Rejected, match="AUTHORIZATION_HASH"):
        delivery.issuer(
            delivery.encoded(f.auth),
            "0" * 64,
            f.qa_raw,
            f.outer_raw,
            f.issuer_env,
            f.tmp / "packet",
            MODULES,
            transport=f.transport,
            clock=f.clock,
            now=f.now,
        )
    assert f.transport.requests == []


@pytest.mark.parametrize(
    "field,bad", [("controller_source", {}), ("delivery_code_sha256", "0" * 64)]
)
def test_receiver_independent_pin_rejects_changed_controller_or_bridge_code(f, field, bad):
    f.emit()
    f.config[field] = bad
    with pytest.raises(delivery.Rejected, match="CONFIG"):
        f.receive()


def test_late_second_issuer_is_rejected_before_body_installation(f):
    f.emit()
    route = "actions/artifacts/302/zip"

    def duplicate_after_download():
        f.candidates.append({**f.runs[202], "id": 203})
        return Response(f.blobs[302])

    f.transport.overrides[route] = duplicate_after_download
    with pytest.raises(delivery.Rejected, match="AMBIGUOUS_ISSUER"):
        f.receive()
    assert not (f.tmp / "costflow-derived-qa-approval/approval.json").exists()


def test_queued_unapproved_actor_is_rejected_without_waiting(f):
    f.emit()
    f.runs[202].update(status="queued", conclusion=None, actor={"login": "other"})
    with pytest.raises(delivery.Rejected, match="RUN_PROVENANCE"):
        f.receive()
    assert f.elapsed == 0


@pytest.mark.parametrize("field", ["archive_sha256", "json_sha256", "artifact_id"])
def test_explicit_owner_challenge_identity_cannot_be_substituted(f, field):
    f.auth["challenge"][field] = 999 if field == "artifact_id" else "0" * 64
    with pytest.raises(delivery.Rejected):
        f.emit()


def test_issuer_output_cannot_be_minted_again(f):
    f.emit()
    f.runs[202].update(status="in_progress", conclusion=None)
    f.jobs[202][0].update(status="in_progress", conclusion=None)
    before = {p.name: p.read_bytes() for p in (f.tmp / "packet").iterdir()}
    with pytest.raises(delivery.Rejected, match="ISSUER_REPLAY"):
        f.emit()
    assert {p.name: p.read_bytes() for p in (f.tmp / "packet").iterdir()} == before


def test_boolean_run_attempt_is_rejected_in_discovery(f):
    f.emit()
    f.runs[202]["run_attempt"] = True
    with pytest.raises(delivery.Rejected, match="RUN_PROVENANCE"):
        f.receive()


def templates():
    return (
        yaml.safe_load((ROOT / "cloud-qa-exact-run-approval-owner.disabled.yml").read_text()),
        yaml.safe_load((ROOT / "qa-exact-run-receiver.disabled.steps.yml").read_text()),
    )


def test_issuer_upload_matches_direct_packet_members_and_rejects_nested_zip(f):
    issuer_template, _ = templates()
    upload = issuer_template["jobs"]["exact_run_approvals"]["steps"][-1]["with"]
    assert upload["path"].endswith("/packet/*.json")
    f.emit()
    assert {p.name for p in (f.tmp / "packet").glob("*.json")} == delivery.MEMBERS
    assert (
        delivery.unzip(
            qa,
            f.blobs[302],
            delivery.MEMBERS,
            delivery.EXPANSION_CAP,
            {
                n: delivery.RECEIPT_CAP if n == "delivery-receipt.json" else delivery.BODY_CAP
                for n in delivery.MEMBERS
            },
        )["qa-approval.json"]
        == f.qa_raw
    )
    replace_packet(f, {"approvals.zip": f.blobs[302]})
    with pytest.raises(delivery.Rejected, match="ZIP_COUNT"):
        f.receive()
    assert not (f.tmp / "costflow-exact-run-delivery/ready.json").exists()


def test_partial_issuer_output_fails_closed_without_overwrite_or_upload(f, monkeypatch):
    original = delivery.exclusive

    def interrupt_second(path, raw, module):
        if path.name == "qa-approval.json":
            raise KeyboardInterrupt
        return original(path, raw, module)

    monkeypatch.setattr(delivery, "exclusive", interrupt_second)
    with pytest.raises(KeyboardInterrupt):
        f.emit()
    packet = f.tmp / "packet"
    assert {p.name for p in packet.iterdir()} == {"owner-authorization.json"}
    before = (packet / "owner-authorization.json").read_bytes()
    assert f.artifacts[202] == []
    with pytest.raises(delivery.Rejected, match="ISSUER_REPLAY"):
        f.emit()
    assert (packet / "owner-authorization.json").read_bytes() == before


def test_review_templates_remain_disabled_read_only_and_bounded():
    issuer_template, receiver_template = templates()
    assert issuer_template["permissions"] == {}
    assert set(issuer_template["jobs"]) == {"exact_run_approvals"}
    job = issuer_template["jobs"]["exact_run_approvals"]
    assert job["if"] is False
    assert job["permissions"] == {"actions": "read"}
    assert job["timeout-minutes"] == 1
    assert job["steps"][0]["run"].startswith("exit 1")
    for step in job["steps"]:
        if "uses" in step:
            assert re.fullmatch(r"[A-Za-z0-9_/-]+@[0-9a-f]{40}", step["uses"])
    upload = job["steps"][-1]["with"]
    assert upload["retention-days"] == 1 and upload["overwrite"] is False
    assert upload["if-no-files-found"] == "error"
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == delivery.CONTROLLER["commit"]
    assert checkout["with"]["persist-credentials"] is False
    assert checkout["with"]["token"] == "${{ secrets.COSTFLOW_FIXED_SOURCE_READ_TOKEN }}"
    assert all(s["if"] is False for s in receiver_template["steps"][:2])
    assert "if" not in receiver_template["steps"][-1]
    assert receiver_template["steps"][-1]["run"].startswith("throw ")
    assert receiver_template["steps"][0]["env"] == {"ISSUER_PIN_JSON": "", "ISSUER_PIN_SHA256": ""}


def test_embedded_receiver_is_byte_identical_to_reviewed_code(tmp_path):
    _, receiver_template = templates()
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), ISSUER_PIN_JSON='{"pin":"external"}\n')
    raw_pin = env["ISSUER_PIN_JSON"].encode()
    env["ISSUER_PIN_SHA256"] = delivery.digest(raw_pin)
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", receiver_template["steps"][0]["run"]],
        env=env,
        capture_output=True,
        timeout=3,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "costflow-exact-run-bridge.py").read_bytes() == Path(
        delivery.__file__
    ).read_bytes()
    assert (tmp_path / "costflow-qa-exact-run-receiver/issuer-pin.json").read_bytes() == raw_pin
    assert not (tmp_path / "costflow-exact-run-delivery/ready.json").exists()


def test_owner_bootstrap_preserves_external_body_bytes_without_grant_generation(f, tmp_path):
    issuer_template, _ = templates()
    step = issuer_template["jobs"]["exact_run_approvals"]["steps"][4]
    scratch = tmp_path / "external-input-bootstrap"
    scratch.mkdir()
    owner_raw = delivery.encoded(f.auth)
    env = dict(
        os.environ,
        RUNNER_TEMP=str(scratch),
        OWNER_AUTHORIZATION_JSON=owner_raw.decode(),
        OWNER_AUTHORIZATION_SHA256=delivery.digest(owner_raw),
        QA_APPROVAL_JSON=f.qa_raw.decode(),
        OUTER_APPROVAL_JSON=f.outer_raw.decode(),
    )
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", step["run"]], env=env, capture_output=True, timeout=3
    )
    assert result.returncode == 0, result.stderr
    root = scratch / "costflow-qa-exact-run-owner"
    assert {p.name for p in root.iterdir()} == {
        "owner-authorization.json",
        "qa-approval.json",
        "outer-approval.json",
    }
    assert (root / "owner-authorization.json").read_bytes() == owner_raw
    assert (root / "qa-approval.json").read_bytes() == f.qa_raw
    assert (root / "outer-approval.json").read_bytes() == f.outer_raw
    assert not (root / "packet").exists()
    assert (scratch / "costflow-exact-run-bridge.py").read_bytes() == Path(
        delivery.__file__
    ).read_bytes()


def test_original_admission_is_byte_identical_and_has_no_installed_policy():
    import base64

    issuer_template, _ = templates()
    step = issuer_template["jobs"]["exact_run_approvals"]["steps"][1]
    encoded_admission = re.search(r'base64\.b64decode\("([A-Za-z0-9+/=]+)"', step["run"])[1]
    admission = (CONTROLLER / "scripts/cloud_shipping_admission.py").read_bytes()
    assert base64.b64decode(encoded_admission, validate=True) == admission
    assert delivery.digest(admission) in step["run"]
    assert step["env"]["COSTFLOW_ADMISSION_POLICY_JSON"] == ""
    assert issuer_template["jobs"]["exact_run_approvals"]["steps"].index(step) == 1


@pytest.mark.parametrize("age", [59, 59.8])
def test_delayed_receiver_entry_bounds_stalled_first_call_to_original_challenge(f, age):
    f.qa_env["COSTFLOW_QA_CHALLENGE_STARTED_UTC"] = timestamp(f.base - timedelta(seconds=age))
    release = threading.Event()

    class FirstCallHang:
        def __init__(self):
            self.timeouts = []

        def open(self, url, headers, timeout):
            self.timeouts.append(timeout)
            release.wait(2)
            return Response(delivery.encoded(f.runs[101]))

    transport = FirstCallHang()
    started = time.monotonic()
    try:
        with pytest.raises(delivery.Rejected, match="HTTP"):
            delivery.receiver(
                delivery.encoded(f.config),
                delivery.digest(delivery.encoded(f.config)),
                f.qa_env,
                f.tmp,
                MODULES,
                transport=transport,
            )
        assert time.monotonic() - started < 60 - age + 0.25
        assert len(transport.timeouts) == 1
        assert 0 < transport.timeouts[0] <= 60 - age
    finally:
        release.set()
    assert not (f.tmp / "costflow-exact-run-delivery/ready.json").exists()
    assert not (f.tmp / "costflow-derived-qa-approval/approval.json").exists()


@pytest.mark.parametrize("fault", ["missing", "expired", "future", "before_batch"])
def test_challenge_clock_is_required_and_rejected_before_any_external_io(f, fault):
    if fault == "missing":
        f.qa_env.pop("COSTFLOW_QA_CHALLENGE_STARTED_UTC")
    else:
        seconds = {"expired": -60, "future": 1, "before_batch": -121}[fault]
        f.qa_env["COSTFLOW_QA_CHALLENGE_STARTED_UTC"] = timestamp(
            f.base + timedelta(seconds=seconds)
        )
    with pytest.raises(delivery.Rejected):
        f.receive()
    assert f.transport.requests == []


def test_retained_clock_cannot_be_later_than_authenticated_challenge_upload(f):
    f.qa_env["COSTFLOW_QA_CHALLENGE_STARTED_UTC"] = timestamp(f.base - timedelta(seconds=1))
    with pytest.raises(delivery.Rejected, match="CHALLENGE_CLOCK"):
        f.receive()
    assert not any("/workflows/" in url for url, _, _ in f.transport.requests)
    assert not (f.tmp / "costflow-exact-run-delivery/ready.json").exists()


def test_delayed_entry_spends_only_remaining_original_window(f):
    f.elapsed = 54  # Original challenge is now 59 seconds old.
    f.candidates = []
    with pytest.raises(delivery.Rejected, match="DEADLINE"):
        f.receive()
    assert f.elapsed <= 55.01


def test_clock_review_step_must_precede_challenge_and_remain_disabled():
    clock_template = yaml.safe_load(
        (ROOT / "qa-exact-run-challenge-clock.disabled.steps.yml").read_text()
    )
    assert len(clock_template["steps"]) == 1
    step = clock_template["steps"][0]
    assert step["if"] is False and step["shell"] == "pwsh"
    assert "BEFORE existing challenge creation/upload" in step["name"]
    assert "if ($env:COSTFLOW_QA_CHALLENGE_STARTED_UTC)" in step["run"]
    assert "UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.ffffffZ')" in step["run"]
    _, receiver_template = templates()
    assert all("UtcNow" not in step["run"] for step in receiver_template["steps"])


def test_deadline_crossed_by_readiness_write_rejects_completion(f, monkeypatch):
    f.emit()
    original = delivery.exclusive

    def finish_after_deadline(path, raw, module):
        original(path, raw, module)
        if path.name == "ready.json":
            f.elapsed = 31

    monkeypatch.setattr(delivery, "exclusive", finish_after_deadline)
    with pytest.raises(delivery.Rejected, match="DEADLINE"):
        f.receive()
    assert (f.tmp / "costflow-exact-run-delivery/ready.json").exists()
    assert not (f.tmp / "github-env").exists()
    with pytest.raises(delivery.Rejected, match="LOCAL_REPLAY"):
        f.receive()


@pytest.mark.parametrize("boundary", ["before_open", "before_write"])
def test_cli_rechecks_deadline_before_publishing_hashes(f, monkeypatch, capsys, boundary):
    config_dir = f.tmp / "costflow-qa-exact-run-receiver"
    config_dir.mkdir()
    (config_dir / "issuer-pin.json").write_bytes(delivery.encoded(f.config))
    env_file = f.tmp / "github-env"
    env_file.write_bytes(b"EXISTING=retained\n")
    monkeypatch.setenv("RUNNER_TEMP", str(f.tmp))
    monkeypatch.setenv("GITHUB_ENV", str(env_file))
    monkeypatch.setattr(delivery, "load_modules", lambda _: MODULES)
    monkeypatch.setattr(
        delivery,
        "receiver",
        lambda *a, **k: {
            "approval_hashes": f.auth["approval_hashes"],
            "_deadline_monotonic": 100.0,
        },
    )
    moments = iter([101.0] if boundary == "before_open" else [99.0, 101.0])
    with monkeypatch.context() as local:
        local.setattr(delivery.time, "monotonic", lambda: next(moments))
        assert delivery.main(["receiver", "--controller-root", str(CONTROLLER), "--apply"]) == 2
    assert env_file.read_bytes() == b"EXISTING=retained\n"
    captured = capsys.readouterr()
    assert "DEADLINE" in captured.err and "bridge_completed" not in captured.out


def test_public_ready_receipt_does_not_persist_monotonic_publication_fence(f):
    f.emit()
    ready = f.receive()
    disk = delivery.decode((f.tmp / "costflow-exact-run-delivery/ready.json").read_bytes())
    assert "_deadline_monotonic" in ready and "_deadline_monotonic" not in disk
    assert disk == {k: v for k, v in ready.items() if k != "_deadline_monotonic"}
