"""Disabled qualification bridge: copy externally approved exact-run bodies only.

No owner-consent generation, signer, global batch claim, dispatch, write API or
permission configuration. This file lives outside the frozen controller checkout.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPOSITORY = "justintanghx/CostFlow-Signing"
CONTROLLER = {
    "commit": "96c23eed0ecbaa5be48df5050149ab666ddecbfa",
    "tree": "d4ff8edfcc4db0d9368ad2b0ceb7c1bc93955755",
}
OWNER = "justintanghx"
QA_WORKFLOW = ".github/workflows/cloud-signing-prepared.yml"
ISSUER_WORKFLOW = ".github/workflows/cloud-qa-exact-run-approval-owner.disabled.yml"
BODY_CAP = 65536
RECEIPT_CAP = 4096
PACKET_CAP = 262144
EXPANSION_CAP = 3 * BODY_CAP + RECEIPT_CAP
METADATA_CAP = 262144
WINDOW_SECONDS = 60
WORK_SECONDS = 1170
MEMBERS = {
    "owner-authorization.json",
    "qa-approval.json",
    "outer-approval.json",
    "delivery-receipt.json",
}
CONTEXT_KEYS = {
    "repository",
    "event",
    "workflow_sha",
    "ref",
    "run_id",
    "actor",
    "triggering_actor",
    "attempt",
    "account_sid",
}
PIN_KEYS = {"repository", "commit", "ref", "workflow_path", "workflow_sha256", "job_name"}


class Rejected(RuntimeError):
    pass


def require(condition, code):
    if not condition:
        raise Rejected(code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def hex_value(value, length=64):
    return (
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{" + str(length) + "}", value) is not None
    )


def numeric(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value) is not None


def utc(value):
    require(
        isinstance(value, str)
        and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value),
        "UTC",
    )
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Rejected("UTC") from None


def decode(raw, cap=BODY_CAP):
    require(isinstance(raw, bytes) and 0 < len(raw) <= cap, "JSON_CAP")

    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "JSON_DUPLICATE")
            result[key] = value
        return result

    try:
        value = json.loads(
            raw, object_pairs_hook=pairs, parse_constant=lambda _: require(False, "JSON_NUMBER")
        )
    except (ValueError, UnicodeError):
        raise Rejected("JSON") from None
    require(type(value) is dict, "JSON_OBJECT")
    return value


def encoded(value):
    return (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()


def pin(value, path):
    require(type(value) is dict and set(value) == PIN_KEYS, "PIN_SCHEMA")
    require(
        value["repository"] == REPOSITORY
        and value["workflow_path"] == path
        and hex_value(value["commit"], 40)
        and hex_value(value["workflow_sha256"])
        and isinstance(value["ref"], str)
        and re.fullmatch(r"refs/tags/[A-Za-z0-9_.-]{1,100}", value["ref"])
        and isinstance(value["job_name"], str)
        and re.fullmatch(r"[A-Za-z0-9_. -]{1,100}", value["job_name"]),
        "PIN",
    )


def configuration(raw, expected_sha, code_sha):
    require(hex_value(expected_sha) and digest(raw) == expected_sha, "CONFIG_HASH")
    value = decode(raw)
    require(
        set(value)
        == {"schema", "controller_source", "delivery_code_sha256", "issuer_pin", "qa_pin", "qa_job_name", "delivery_issue_number"}
        and value["schema"] == "costflow.qa_exact_run_receiver_pin.v2"
        and value["controller_source"] == CONTROLLER
        and value["delivery_code_sha256"] == code_sha
        and hex_value(code_sha)
        and isinstance(value["qa_job_name"], str)
        and re.fullmatch(r"[A-Za-z0-9_. -]{1,100}", value["qa_job_name"]),
        "CONFIG",
    )
    pin(value["issuer_pin"], ISSUER_WORKFLOW)
    pin(value["qa_pin"], QA_WORKFLOW)
    require(value["qa_pin"]["job_name"] == value["qa_job_name"]
            and type(value["delivery_issue_number"]) is int
            and value["delivery_issue_number"] > 0, "DELIVERY_CONFIGURATION")
    return value


def authorization(raw, code_sha, now):
    value = decode(raw)
    require(
        set(value)
        == {
            "schema",
            "delivery_approved",
            "qualification_bridge_only",
            "unattended_allowed",
            "signing_allowed",
            "production_allowed",
            "controller_source",
            "delivery_code_sha256",
            "issuer_pin",
            "qa_pin",
            "qa_context",
            "qa_job_started_utc",
            "challenge",
            "readiness",
            "approval_hashes",
            "approved_utc",
            "expires_utc",
        }
        and value["schema"] == "costflow.qa_exact_run_delivery_authorization.v2",
        "AUTHORIZATION_SCHEMA",
    )
    require(
        value["delivery_approved"] is True
        and value["qualification_bridge_only"] is True
        and all(
            value[k] is False
            for k in ("unattended_allowed", "signing_allowed", "production_allowed")
        ),
        "AUTHORIZATION_SCOPE",
    )
    require(
        value["controller_source"] == CONTROLLER
        and value["delivery_code_sha256"] == code_sha
        and hex_value(code_sha),
        "SOURCE",
    )
    pin(value["issuer_pin"], ISSUER_WORKFLOW)
    pin(value["qa_pin"], QA_WORKFLOW)
    context = value["qa_context"]
    require(
        type(context) is dict
        and set(context) == CONTEXT_KEYS
        and context["repository"] == REPOSITORY
        and context["event"] == "workflow_dispatch"
        and context["actor"] == context["triggering_actor"] == OWNER
        and type(context["attempt"]) is int
        and context["attempt"] == 1
        and numeric(context["run_id"])
        and context["workflow_sha"] == value["qa_pin"]["commit"]
        and context["ref"] == value["qa_pin"]["ref"]
        and isinstance(context["account_sid"], str)
        and re.fullmatch(r"S-1-(?:[0-9]+-){1,14}[0-9]+", context["account_sid"])
        and len(context["account_sid"]) <= 184,
        "QA_CONTEXT",
    )
    challenge = value["challenge"]
    require(
        type(challenge) is dict
        and set(challenge)
        == {"artifact_id", "archive_bytes", "archive_sha256", "json_sha256", "created_utc"}
        and type(challenge["artifact_id"]) is int
        and challenge["artifact_id"] > 0
        and type(challenge["archive_bytes"]) is int
        and 0 < challenge["archive_bytes"] <= 16384
        and hex_value(challenge["archive_sha256"])
        and hex_value(challenge["json_sha256"]),
        "CHALLENGE_DESCRIPTOR",
    )
    descriptor(value["readiness"], "READINESS_DESCRIPTOR", issuer=True)
    hashes = value["approval_hashes"]
    require(
        type(hashes) is dict
        and set(hashes) == {"qa", "outer"}
        and all(hex_value(v) for v in hashes.values()),
        "APPROVAL_HASHES",
    )
    start, created = utc(value["qa_job_started_utc"]), utc(challenge["created_utc"])
    approved, expiry = utc(value["approved_utc"]), utc(value["expires_utc"])
    require(
        start <= created <= approved <= now < expiry
        and expiry
        <= min(
            created + timedelta(seconds=WINDOW_SECONDS), start + timedelta(seconds=WORK_SECONDS)
        ),
        "DEADLINE",
    )
    return value


def limit(deadline, clock):
    require(clock() < deadline, "DEADLINE")


def hosted(env, selected_pin, run_id, os_name):
    require(
        numeric(run_id)
        and all(
            env.get(k) == v
            for k, v in {
                "GITHUB_ACTIONS": "true",
                "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": os_name,
                "GITHUB_REPOSITORY": REPOSITORY,
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_ACTOR": OWNER,
                "GITHUB_TRIGGERING_ACTOR": OWNER,
                "GITHUB_RUN_ATTEMPT": "1",
                "GITHUB_RUN_ID": run_id,
                "GITHUB_SHA": selected_pin["commit"],
                "GITHUB_WORKFLOW_SHA": selected_pin["commit"],
                "GITHUB_REF": selected_pin["ref"],
                "GITHUB_WORKFLOW_REF": REPOSITORY
                + "/"
                + selected_pin["workflow_path"]
                + "@"
                + selected_pin["ref"],
            }.items()
        ),
        "HOST",
    )
    require(
        not any(v for k, v in env.items() if k.startswith(("COSTFLOW_SIGNING_", "SIGNING_"))),
        "SIGNING_ENV",
    )


def request(http, transport, route, token, deadline, cap):
    require(
        isinstance(token, str) and token and len(token) <= 4096 and token.isascii(), "READ_TOKEN"
    )
    require(
        isinstance(route, str)
        and not route.startswith("/")
        and ":" not in route
        and ".." not in route,
        "API_ROUTE",
    )
    url = "https://api.github.com/repos/" + REPOSITORY + "/" + route
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    response = None
    try:
        response = http._bounded_io(
            lambda timeout: transport.open(url, headers, timeout), deadline, close_late_result=True
        )
        if response.status == 302:
            require(route.endswith("/zip"), "METADATA_REDIRECT")
            location = http._validate_artifact_redirect(response.headers.get("Location"))
            http._close(response)
            response = None
            response = http._bounded_io(
                lambda timeout: transport.open(location, {"Accept": "application/zip"}, timeout),
                deadline,
                close_late_result=True,
            )
        require(response.status == 200, "HTTP_STATUS")
        body = bytearray()
        while True:
            block = http._read(response, min(65536, cap + 1 - len(body)), deadline)
            if not block:
                break
            body.extend(block)
            require(len(body) <= cap, "HTTP_CAP")
        http._remaining(deadline)
        return bytes(body)
    except Rejected:
        raise
    except Exception:
        raise Rejected("HTTP") from None
    finally:
        if response is not None:
            http._close(response)


def metadata(http, transport, route, token, deadline):
    return decode(request(http, transport, route, token, deadline, METADATA_CAP), METADATA_CAP)


def collection(http, transport, route, key, token, deadline):
    separator = "&" if "?" in route else "?"
    value = metadata(http, transport, route + separator + "per_page=100&page=1", token, deadline)
    require(
        type(value.get("total_count")) is int
        and 0 <= value["total_count"] <= 100
        and isinstance(value.get(key), list)
        and len(value[key]) == value["total_count"],
        "COLLECTION_CAP",
    )
    return value[key]


def run_identity(run, selected_pin, run_id):
    require(
        type(run.get("id")) is int
        and str(run["id"]) == str(run_id)
        and type(run.get("run_attempt")) is int
        and run["run_attempt"] == 1
        and run.get("event") == "workflow_dispatch"
        and run.get("head_sha") == selected_pin["commit"]
        and run.get("head_branch") == selected_pin["ref"].removeprefix("refs/tags/")
        and run.get("path") == selected_pin["workflow_path"]
        and run.get("repository", {}).get("full_name") == REPOSITORY
        and run.get("head_repository", {}).get("full_name") == REPOSITORY
        and run.get("head_repository", {}).get("fork") is False
        and run.get("actor", {}).get("login")
        == run.get("triggering_actor", {}).get("login")
        == OWNER,
        "RUN_PROVENANCE",
    )


def authenticate_run(http, transport, selected_pin, run_id, token, deadline, completed):
    require(numeric(str(run_id)), "RUN_ID")
    run = metadata(http, transport, "actions/runs/" + str(run_id), token, deadline)
    run_identity(run, selected_pin, run_id)
    if completed:
        require(
            run.get("status") == "completed" and run.get("conclusion") == "success",
            "ISSUER_TERMINAL",
        )
    else:
        require(run.get("status") == "in_progress" and run.get("conclusion") is None, "LIVE_RUN")
    jobs = collection(
        http, transport, f"actions/runs/{run_id}/attempts/1/jobs", "jobs", token, deadline
    )
    require(
        len(jobs) == 1
        and jobs[0].get("name") == selected_pin["job_name"]
        and jobs[0].get("run_id") == run["id"]
        and type(jobs[0].get("id")) is int,
        "ONE_JOB",
    )
    require(
        jobs[0].get("status") == run["status"] and jobs[0].get("conclusion") == run["conclusion"],
        "JOB_STATE",
    )
    return run, jobs[0]


def issuer_candidates(http, transport, selected_pin, qa_run, token, deadline):
    # Scan the whole bounded collection: a changed-source or cancelled duplicate
    # is not silently filtered away. Exact-run authority is not reusable batch consent.
    rows = collection(
        http,
        transport,
        "actions/workflows/" + Path(selected_pin["workflow_path"]).name + "/runs",
        "workflow_runs",
        token,
        deadline,
    )
    prefix = "costflow-qa-exact-run-" + qa_run + "-attempt1-ready-"
    matches = [
        row
        for row in rows
        if isinstance(row.get("display_title"), str) and row["display_title"].startswith(prefix)
    ]
    require(len(matches) <= 1, "AMBIGUOUS_ISSUER")
    if matches:
        require(hex_value(matches[0]["display_title"][len(prefix) :]), "ISSUER_TITLE")
    return matches


def authenticate_artifact(
    http,
    transport,
    run,
    name,
    token,
    deadline,
    cap,
    expected=None,
    *,
    now=lambda: datetime.now(UTC),
):
    rows = collection(
        http, transport, f"actions/runs/{run['id']}/artifacts", "artifacts", token, deadline
    )
    matches = [row for row in rows if row.get("name") == name]
    require(len(matches) == 1, "ONE_ARTIFACT")
    item = matches[0]
    require(type(item.get("id")) is int and item["id"] > 0, "ARTIFACT_ID")
    actual = metadata(http, transport, f"actions/artifacts/{item['id']}", token, deadline)
    require(actual == item, "ARTIFACT_DRIFT")
    require(
        actual.get("expired") is False
        and actual.get("name") == name
        and type(actual.get("size_in_bytes")) is int
        and 0 < actual["size_in_bytes"] <= cap
        and isinstance(actual.get("digest"), str)
        and actual["digest"].startswith("sha256:")
        and hex_value(actual["digest"][7:])
        and actual.get("workflow_run", {}).get("id") == run["id"]
        and actual["workflow_run"].get("head_sha") == run["head_sha"]
        and actual["workflow_run"].get("head_branch") == run["head_branch"],
        "ARTIFACT_PROVENANCE",
    )
    created, expires = utc(actual["created_at"]), utc(actual["expires_at"])
    require(created <= now() < expires <= created + timedelta(days=1), "RETENTION")
    if expected is not None:
        require(
            actual["id"] == expected["artifact_id"]
            and actual["size_in_bytes"] == expected["archive_bytes"]
            and actual["digest"] == "sha256:" + expected["archive_sha256"]
            and actual["created_at"] == expected["created_utc"],
            "CHALLENGE_ARTIFACT",
        )
    raw = request(http, transport, f"actions/artifacts/{actual['id']}/zip", token, deadline, cap)
    require(
        len(raw) == actual["size_in_bytes"] and "sha256:" + digest(raw) == actual["digest"],
        "ARCHIVE_HASH",
    )
    return actual, raw


def unzip(qa, raw, names, cap, per_member):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            require(len(archive.infolist()) == len(names), "ZIP_COUNT")
            members = qa._payload_zip_members(archive, names, cap)
            result = {}
            for name, entry in members.items():
                require(0 < entry.file_size <= per_member[name], "ZIP_MEMBER_CAP")
                with archive.open(entry) as stream:
                    result[name] = stream.read(per_member[name] + 1)
                require(len(result[name]) == entry.file_size, "ZIP_TRUNCATED")
            return result
    except Rejected:
        raise
    except Exception:
        raise Rejected("ZIP") from None


def validate_challenge(qa, auth, raw):
    parts = unzip(
        qa,
        raw,
        {"costflow-completed-qa-challenge.json"},
        RECEIPT_CAP,
        {"costflow-completed-qa-challenge.json": RECEIPT_CAP},
    )
    body = parts["costflow-completed-qa-challenge.json"]
    require(digest(body) == auth["challenge"]["json_sha256"], "CHALLENGE_JSON_HASH")
    value = decode(body, RECEIPT_CAP)
    require(
        set(value)
        == {"schema", "approval", "owner_batch_sha256", "controller_source", "qa_context"}
        and value["schema"] == "costflow.completed_qa_runtime_challenge.v1"
        and value["approval"] is False
        and hex_value(value["owner_batch_sha256"])
        and value["controller_source"] == CONTROLLER
        and value["qa_context"] == auth["qa_context"],
        "CHALLENGE",
    )
    return value


def validate_pair(auth, qa_raw, outer_raw, trust, outer):
    require(
        digest(qa_raw) == auth["approval_hashes"]["qa"]
        and digest(outer_raw) == auth["approval_hashes"]["outer"],
        "BODY_HASH",
    )
    current, machine = decode(qa_raw), decode(outer_raw)
    # Reuse exact existing schemas and limits. No field is stamped, enabled or repaired.
    qa_template = json.loads((trust.ROOT / trust.TEMPLATE).read_bytes())
    outer_template = json.loads(
        (outer.ROOT / "scripts/cloud_windows_outer_approval.disabled.json").read_bytes()
    )
    require(
        set(current) == set(qa_template)
        and set(machine) == set(outer_template)
        and current["schema"] == qa_template["schema"]
        and machine["schema"] == outer_template["schema"],
        "BODY_SCHEMA",
    )
    require(
        all(
            current[k] is True
            for k in (
                "enabled",
                "temporary_current_user_root_approved",
                "windows_rehearsal_qualified",
            )
        )
        and current["pending"] == []
        and current["qa_context"] == auth["qa_context"]
        and all(
            current[k] is False
            for k in (
                "signing_allowed",
                "installer_execution_allowed",
                "machine_trust_allowed",
                "trusted_publisher_allowed",
            )
        )
        and current["limits"] == trust.LIMITS,
        "QA_SCOPE",
    )
    require(
        all(
            machine[k] is True
            for k in (
                "enabled",
                "installer_execution_allowed",
                "machine_public_trust_mutation_allowed",
                "owner_elevation_approved",
                "owner_interaction_approved",
            )
        )
        and machine["signing_allowed"] is machine["production_allowed"] is False
        and machine["limits"] == outer.LIMITS
        and machine["public_root_sha256"] == outer.PUBLIC_ROOT_SHA256,
        "OUTER_SCOPE",
    )
    require(
        machine["controller_source"] == CONTROLLER
        and current["implementation"].get("commit") == CONTROLLER["commit"]
        and current["implementation"].get("tree") == CONTROLLER["tree"]
        and current["source"] == machine["source"],
        "BODY_SOURCE",
    )
    # Full package/runtime/CA and native ownership qualification remain in the original consumers.


def deadline_for(auth, now, clock):
    remaining = (utc(auth["expires_utc"]) - now).total_seconds()
    require(0 < remaining <= WINDOW_SECONDS, "DEADLINE")
    return clock() + remaining


def issuer(
    auth_raw,
    expected_sha,
    qa_raw,
    outer_raw,
    env,
    output,
    modules,
    *,
    transport=None,
    clock=time.monotonic,
    now=lambda: datetime.now(UTC),
    readiness=None,
    delivery_comment=None,
):
    http, qa, trust, outer = modules
    require(hex_value(expected_sha) and digest(auth_raw) == expected_sha, "AUTHORIZATION_HASH")
    code_sha = digest(Path(__file__).read_bytes())
    auth = authorization(auth_raw, code_sha, now())
    require(auth["readiness"] == readiness, "READINESS_BINDING")
    require(type(delivery_comment) is dict, "OWNER_DELIVERY")
    deadline = deadline_for(auth, now(), clock)
    hosted(env, auth["issuer_pin"], env.get("GITHUB_RUN_ID", ""), "Linux")
    validate_pair(auth, qa_raw, outer_raw, trust, outer)
    token = env.get("GITHUB_TOKEN", "")
    transport = transport or http.HttpTransport()
    live_qa, job = authenticate_run(
        http, transport, auth["qa_pin"], auth["qa_context"]["run_id"], token, deadline, False
    )
    require(job["started_at"] == auth["qa_job_started_utc"], "JOB_START")
    _, challenge_raw = authenticate_artifact(
        http,
        transport,
        live_qa,
        "costflow-completed-qa-challenge-" + auth["qa_context"]["run_id"] + "-attempt1",
        token,
        deadline,
        16384,
        auth["challenge"],
        now=now,
    )
    validate_challenge(qa, auth, challenge_raw)
    own_run, _ = authenticate_run(
        http, transport, auth["issuer_pin"], env["GITHUB_RUN_ID"], token, deadline, False
    )
    require(own_run["id"] != live_qa["id"], "SELF_ISSUER")
    matches = issuer_candidates(
        http, transport, auth["issuer_pin"], auth["qa_context"]["run_id"], token, deadline
    )
    require(
        len(matches) == 1
        and matches[0]["id"] == own_run["id"]
        and str(own_run["id"]) == readiness["issuer_run_id"],
        "ISSUER_SELECTION",
    )
    receipt = {
        "schema": "costflow.qa_exact_run_delivery_receipt.v2",
        "owner_authorization_sha256": expected_sha,
        "issuer_run_id": str(own_run["id"]),
        "issuer_attempt": 1,
        "qa_context": auth["qa_context"],
        "challenge": auth["challenge"],
        "readiness": readiness,
        "delivery_comment": delivery_comment,
        "approval_hashes": auth["approval_hashes"],
        "expires_utc": auth["expires_utc"],
    }
    raw_receipt = encoded(receipt)
    require(len(raw_receipt) <= RECEIPT_CAP, "RECEIPT_CAP")
    outer.literal(output)
    require(not output.exists(), "ISSUER_REPLAY")
    limit(deadline, clock)
    parts = {
        "owner-authorization.json": auth_raw,
        "qa-approval.json": qa_raw,
        "outer-approval.json": outer_raw,
        "delivery-receipt.json": raw_receipt,
    }
    require(sum(map(len, parts.values())) <= EXPANSION_CAP, "PACKET_CAP")
    # upload-artifact archives these four direct members; do not nest another ZIP.
    output.mkdir()
    for name, raw in parts.items():
        limit(deadline, clock)
        exclusive(output / name, raw, outer)
        limit(deadline, clock)
    limit(deadline, clock)
    return receipt


def exclusive(path, raw, outer):
    outer.literal(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    outer.literal(path)
    try:
        with path.open("xb") as stream:
            stream.write(raw)
    except FileExistsError:
        raise Rejected("LOCAL_REPLAY") from None


def receiver(
    config_raw,
    config_sha,
    env,
    scratch,
    modules,
    *,
    transport=None,
    clock=time.monotonic,
    now=lambda: datetime.now(UTC),
    pause=time.sleep,
):
    http, qa, trust, outer = modules
    code_sha = digest(Path(__file__).read_bytes())
    config = configuration(config_raw, config_sha, code_sha)
    qa_run = env.get("GITHUB_RUN_ID", "")
    require(numeric(qa_run) and env.get("GITHUB_RUN_ATTEMPT") == "1", "QA_ATTEMPT")
    # This is the existing job's local duplicate guard, not global owner batch consent.
    outer.literal(scratch)
    guard = scratch / "costflow-exact-run-delivery/receive.claim"
    exclusive(guard, config_sha.encode("ascii"), outer)
    # Retained BEFORE challenge creation/upload, never captured at receiver entry.
    # The official artifact later authenticates its ordering, without extending it.
    entered_clock, entered_utc = clock(), now()
    batch_started = utc(env.get("BATCH_STARTED_UTC"))
    challenge_started = utc(env.get("COSTFLOW_QA_CHALLENGE_STARTED_UTC"))
    remaining = (batch_started + timedelta(seconds=WORK_SECONDS) - entered_utc).total_seconds()
    require(0 < remaining <= WORK_SECONDS, "ORIGINAL_CLOCK")
    challenge_remaining = (
        challenge_started + timedelta(seconds=WINDOW_SECONDS) - entered_utc
    ).total_seconds()
    require(
        batch_started <= challenge_started <= entered_utc
        and 0 < challenge_remaining <= WINDOW_SECONDS,
        "CHALLENGE_CLOCK",
    )
    deadline = entered_clock + min(challenge_remaining, remaining)
    limit(deadline, clock)
    token, transport = env.get("GITHUB_TOKEN", ""), transport or http.HttpTransport()
    selected_pin = config["issuer_pin"]
    selection = local_json(scratch / "costflow-exact-run-delivery/selected-ready.json", outer)
    accepted_ready = selection["ready"]
    readiness = selection["descriptor"]
    descriptor(readiness, "READINESS_DESCRIPTOR", issuer=True)
    require(readiness["json_sha256"] == digest(encoded(accepted_ready))
            and readiness["issuer_run_id"] == accepted_ready["issuer_run_id"], "READY_DRIFT")
    claim = local_json(scratch / "costflow-exact-run-delivery/challenge.claim", outer)
    require(claim == {"readiness": readiness, "started_utc": env.get("COSTFLOW_QA_CHALLENGE_STARTED_UTC")},
            "READY_ORDER")
    validate_ready(accepted_ready, config, accepted_ready["request"], accepted_ready["qa_context"],
                   utc(accepted_ready["created_utc"]))
    require(utc(accepted_ready["created_utc"]) <= challenge_started
            < utc(accepted_ready["expires_utc"]), "READY_ORDER")
    provisional_qa = {
        "repository": REPOSITORY,
        "commit": env.get("GITHUB_WORKFLOW_SHA"),
        "ref": env.get("GITHUB_REF"),
        "workflow_path": QA_WORKFLOW,
        "workflow_sha256": config["qa_pin"]["workflow_sha256"],
        "job_name": config["qa_job_name"],
    }
    require(provisional_qa == config["qa_pin"], "QA_PIN_SUBSTITUTION")
    pin(provisional_qa, QA_WORKFLOW)
    hosted(env, provisional_qa, qa_run, "Windows")
    live_qa, early_job = authenticate_run(
        http, transport, provisional_qa, qa_run, token, deadline, False
    )
    remaining = (
        utc(early_job["started_at"]) + timedelta(seconds=WORK_SECONDS) - now()
    ).total_seconds()
    require(remaining > 0, "ORIGINAL_CLOCK")
    deadline = min(deadline, clock() + remaining)
    early_artifact, early_raw = authenticate_artifact(
        http,
        transport,
        live_qa,
        "costflow-completed-qa-challenge-" + qa_run + "-attempt1",
        token,
        deadline,
        16384,
        now=now,
    )
    require(challenge_started <= utc(early_artifact["created_at"]), "CHALLENGE_CLOCK")
    remaining = (
        utc(early_artifact["created_at"]) + timedelta(seconds=WINDOW_SECONDS) - now()
    ).total_seconds()
    require(0 < remaining <= WINDOW_SECONDS, "CHALLENGE_WINDOW")
    deadline = min(deadline, clock() + remaining)
    early_parts = unzip(
        qa,
        early_raw,
        {"costflow-completed-qa-challenge.json"},
        RECEIPT_CAP,
        {"costflow-completed-qa-challenge.json": RECEIPT_CAP},
    )
    early_body = decode(early_parts["costflow-completed-qa-challenge.json"], RECEIPT_CAP)
    actual_context = {
        "repository": REPOSITORY,
        "event": "workflow_dispatch",
        "workflow_sha": provisional_qa["commit"],
        "ref": provisional_qa["ref"],
        "run_id": qa_run,
        "actor": OWNER,
        "triggering_actor": OWNER,
        "attempt": 1,
        "account_sid": trust.account_sid(),
    }
    require(
        early_body.get("approval") is False
        and early_body.get("controller_source") == CONTROLLER
        and early_body.get("qa_context") == actual_context,
        "CHALLENGE",
    )
    require(accepted_ready["qa_context"] == actual_context
            and accepted_ready["owner_batch_sha256"] == early_body.get("owner_batch_sha256")
            and accepted_ready["qa_job_started_utc"] == early_job["started_at"]
            and utc(early_artifact["created_at"]) < utc(accepted_ready["expires_utc"]),
            "READY_BINDING")
    candidate = None
    while candidate is None:
        limit(deadline, clock)
        rows = issuer_candidates(http, transport, selected_pin, qa_run, token, deadline)
        require(len(rows) == 1 and str(rows[0]["id"]) == readiness["issuer_run_id"],
                "READY_ISSUER_MISSING")
        if rows:
            require(str(rows[0]["id"]) != qa_run, "SELF_ISSUER")
            # Authenticate identity immediately even while waiting for completion.
            row = rows[0]
            run_identity(row, selected_pin, row["id"])
            if row.get("status") == "completed":
                candidate = row
                break
            require(
                row.get("status") == "in_progress" and row.get("conclusion") is None,
                "ISSUER_TERMINAL",
            )
        remaining = deadline - clock()
        require(remaining > 0, "DEADLINE")
        pause(min(1.0, remaining))  # State polling only; no retry of any failed I/O or dispatch.
    run, _ = authenticate_run(http, transport, selected_pin, candidate["id"], token, deadline, True)
    artifact, packet = authenticate_artifact(
        http,
        transport,
        run,
        "costflow-qa-exact-run-approvals-" + qa_run + "-attempt1",
        token,
        deadline,
        PACKET_CAP,
        now=now,
    )
    parts = unzip(
        qa,
        packet,
        MEMBERS,
        EXPANSION_CAP,
        {n: RECEIPT_CAP if n == "delivery-receipt.json" else BODY_CAP for n in MEMBERS},
    )
    auth_raw = parts["owner-authorization.json"]
    auth = authorization(auth_raw, code_sha, now())
    require(auth["issuer_pin"] == selected_pin, "ISSUER_PIN_SUBSTITUTION")
    require(auth["readiness"] == readiness, "READINESS_BINDING")
    require(
        auth["qa_pin"] == {**provisional_qa, "workflow_sha256": auth["qa_pin"]["workflow_sha256"]}
        and auth["qa_context"] == actual_context,
        "QA_PIN_SUBSTITUTION",
    )
    deadline = min(deadline, deadline_for(auth, now(), clock))
    hosted(env, auth["qa_pin"], qa_run, "Windows")
    require(
        auth["qa_context"]["run_id"] == qa_run
        and auth["qa_context"]["account_sid"] == trust.account_sid(),
        "QA_ACCOUNT",
    )
    live_qa, job = authenticate_run(http, transport, auth["qa_pin"], qa_run, token, deadline, False)
    require(job["started_at"] == auth["qa_job_started_utc"], "JOB_START")
    require(utc(artifact["created_at"]) <= now() < utc(artifact["expires_at"]), "ARTIFACT_TIME")
    _, challenge_raw = authenticate_artifact(
        http,
        transport,
        live_qa,
        "costflow-completed-qa-challenge-" + qa_run + "-attempt1",
        token,
        deadline,
        16384,
        auth["challenge"],
        now=now,
    )
    validate_challenge(qa, auth, challenge_raw)
    require(challenge_raw == early_raw, "CHALLENGE_DRIFT")
    require(
        run["display_title"] == issuer_title(qa_run, accepted_ready["owner_batch_sha256"]),
        "ISSUER_TITLE",
    )
    receipt = decode(parts["delivery-receipt.json"], RECEIPT_CAP)
    require(
        receipt
        == {
            "schema": "costflow.qa_exact_run_delivery_receipt.v2",
            "owner_authorization_sha256": digest(auth_raw),
            "issuer_run_id": str(run["id"]),
            "issuer_attempt": 1,
            "qa_context": auth["qa_context"],
            "challenge": auth["challenge"],
            "readiness": readiness,
            "delivery_comment": receipt.get("delivery_comment"),
            "approval_hashes": auth["approval_hashes"],
            "expires_utc": auth["expires_utc"],
        },
        "RECEIPT",
    )
    require(type(receipt.get("delivery_comment")) is dict, "OWNER_DELIVERY")
    validate_owner_comment(http, transport, config, accepted_ready, auth["challenge"],
                           receipt["delivery_comment"], parts, token, deadline, now())
    validate_pair(auth, parts["qa-approval.json"], parts["outer-approval.json"], trust, outer)
    matches = issuer_candidates(http, transport, selected_pin, qa_run, token, deadline)
    require(len(matches) == 1 and matches[0]["id"] == run["id"], "ISSUER_SELECTION")
    targets = {
        "qa-approval.json": scratch / "costflow-derived-qa-approval/approval.json",
        "outer-approval.json": scratch / "costflow-completed-qa-approval/outer-approval.json",
    }
    for path in targets.values():
        outer.literal(path)
        require(not path.exists(), "DESTINATION_REPLAY")
    for name, path in targets.items():
        limit(deadline, clock)
        exclusive(path, parts[name], outer)
        require(digest(path.read_bytes()) == digest(parts[name]), "WRITE_HASH")
    limit(deadline, clock)
    ready = {
        "schema": "costflow.qa_exact_run_delivery_ready.v1",
        "qa_run_id": qa_run,
        "attempt": 1,
        "owner_authorization_sha256": digest(auth_raw),
        "issuer_run_id": str(run["id"]),
        "approval_hashes": auth["approval_hashes"],
        "expires_utc": auth["expires_utc"],
    }
    exclusive(scratch / "costflow-exact-run-delivery/ready.json", encoded(ready), outer)
    limit(deadline, clock)
    # Process-local publication fence; it is not part of the persisted ready receipt.
    ready["_deadline_monotonic"] = deadline
    return ready


REQUEST_NAME = "costflow-qa-ready-request-"
READY_NAME = "costflow-qa-issuer-ready-"
OWNER_DELIVERY_MARKER = "costflow-exact-run-owner-delivery-v1\n"
READY_KEYS = {"schema", "approval", "controller_source", "qa_pin", "issuer_pin", "qa_context",
              "qa_job_started_utc", "batch_started_utc", "owner_batch_sha256", "request",
              "issuer_run_id", "issuer_attempt", "delivery_issue_number", "created_utc", "expires_utc"}
REQUEST_KEYS = {"schema", "approval", "controller_source", "qa_pin", "qa_context",
                "qa_job_started_utc", "batch_started_utc", "owner_batch_sha256", "input_hashes"}



def local_json(path, outer, cap=BODY_CAP):
    outer.literal(path)
    require(path.is_file() and 0 < path.stat().st_size <= cap, "LOCAL_JSON_CAP")
    with path.open("rb") as stream:
        return decode(stream.read(cap + 1), cap)


def issuer_title(qa_run, batch_sha):
    require(numeric(qa_run) and hex_value(batch_sha), "READY_SELECTOR")
    return "costflow-qa-exact-run-" + qa_run + "-attempt1-ready-" + batch_sha


def descriptor(value, code, *, issuer=False):
    keys = {"artifact_id", "archive_bytes", "archive_sha256", "json_sha256", "created_utc"}
    if issuer:
        keys |= {"issuer_run_id", "issuer_attempt"}
    require(type(value) is dict and set(value) == keys
            and type(value["artifact_id"]) is int and value["artifact_id"] > 0
            and type(value["archive_bytes"]) is int and 0 < value["archive_bytes"] <= 16384
            and hex_value(value["archive_sha256"]) and hex_value(value["json_sha256"]), code)
    utc(value["created_utc"])
    if issuer:
        require(numeric(value["issuer_run_id"]) and type(value["issuer_attempt"]) is int
                and value["issuer_attempt"] == 1, code)


def artifact_descriptor(item, body, *, issuer_run=None):
    result = {"artifact_id": item["id"], "archive_bytes": item["size_in_bytes"],
              "archive_sha256": item["digest"][7:], "json_sha256": digest(body),
              "created_utc": item["created_at"]}
    if issuer_run is not None:
        result.update(issuer_run_id=str(issuer_run), issuer_attempt=1)
    descriptor(result, "ARTIFACT_DESCRIPTOR", issuer=issuer_run is not None)
    return result


def qa_context(env, sid):
    return {"repository": REPOSITORY, "event": "workflow_dispatch",
            "workflow_sha": env.get("GITHUB_WORKFLOW_SHA"), "ref": env.get("GITHUB_REF"),
            "run_id": env.get("GITHUB_RUN_ID"), "actor": OWNER, "triggering_actor": OWNER,
            "attempt": 1, "account_sid": sid}


def validate_context(context, selected_pin):
    require(type(context) is dict and set(context) == CONTEXT_KEYS
            and context["repository"] == REPOSITORY and context["event"] == "workflow_dispatch"
            and context["workflow_sha"] == selected_pin["commit"]
            and context["ref"] == selected_pin["ref"] and numeric(context["run_id"])
            and context["actor"] == context["triggering_actor"] == OWNER
            and type(context["attempt"]) is int and context["attempt"] == 1
            and isinstance(context["account_sid"], str)
            and re.fullmatch(r"S-1-(?:[0-9]+-){1,14}[0-9]+", context["account_sid"])
            and len(context["account_sid"]) <= 184, "READY_QA_CONTEXT")


def work_deadline(batch, job_start, now, clock):
    batch, start = utc(batch), utc(job_start)
    require(start <= batch <= now, "READY_BATCH_ORDER")
    remaining = (min(batch, start) + timedelta(seconds=WORK_SECONDS) - now).total_seconds()
    require(0 < remaining <= WORK_SECONDS, "ORIGINAL_CLOCK")
    return clock() + remaining


def validate_request(value, config, context, now):
    require(type(value) is dict and set(value) == REQUEST_KEYS
            and value["schema"] == "costflow.qa_issuer_ready_request.v1"
            and value["approval"] is False and value["controller_source"] == CONTROLLER
            and value["qa_pin"] == config["qa_pin"] and value["qa_context"] == context
            and hex_value(value["owner_batch_sha256"])
            and type(value["input_hashes"]) is dict
            and set(value["input_hashes"]) == {"current", "profile"}
            and all(hex_value(v) for v in value["input_hashes"].values()), "READY_REQUEST")
    validate_context(context, config["qa_pin"])
    work_deadline(value["batch_started_utc"], value["qa_job_started_utc"], now, lambda: 0)


def validate_ready(value, config, request, context, now):
    require(type(value) is dict and set(value) == READY_KEYS
            and value["schema"] == "costflow.qa_issuer_ready.v1"
            and value["approval"] is False and value["controller_source"] == CONTROLLER
            and value["qa_pin"] == config["qa_pin"] and value["issuer_pin"] == config["issuer_pin"]
            and value["qa_context"] == context and value["request"] == request
            and value["delivery_issue_number"] == config["delivery_issue_number"]
            and numeric(value["issuer_run_id"]) and value["issuer_run_id"] != context["run_id"]
            and type(value["issuer_attempt"]) is int and value["issuer_attempt"] == 1
            and hex_value(value["owner_batch_sha256"]), "READY_BINDING")
    validate_context(context, config["qa_pin"])
    descriptor(request, "READY_REQUEST_DESCRIPTOR")
    created, expiry = utc(value["created_utc"]), utc(value["expires_utc"])
    batch, start = utc(value["batch_started_utc"]), utc(value["qa_job_started_utc"])
    require(start <= batch <= utc(request["created_utc"]) <= created <= now < expiry
            and expiry <= min(created + timedelta(seconds=WINDOW_SECONDS),
                              batch + timedelta(seconds=WORK_SECONDS),
                              start + timedelta(seconds=WORK_SECONDS)), "READY_STALE")


def artifact_available(http, transport, run, name, token, deadline):
    rows = collection(http, transport, f"actions/runs/{run['id']}/artifacts", "artifacts", token, deadline)
    matches = [r for r in rows if r.get("name") == name]
    require(len(matches) <= 1, "ONE_ARTIFACT")
    return bool(matches)


def json_artifact(modules, transport, run, name, member, token, deadline, now, expected=None):
    item, raw = authenticate_artifact(modules[0], transport, run, name, token, deadline, 16384,
                                      expected, now=now)
    body = unzip(modules[1], raw, {member}, RECEIPT_CAP, {member: RECEIPT_CAP})[member]
    return item, body, decode(body, RECEIPT_CAP)


def intent(config, env, scratch, modules, *, transport=None, clock=time.monotonic,
           now=lambda: datetime.now(UTC)):
    http, _, trust, outer = modules
    require(not env.get("COSTFLOW_QA_CHALLENGE_STARTED_UTC"), "READY_ORDER")
    hosted(env, config["qa_pin"], env.get("GITHUB_RUN_ID", ""), "Windows")
    transport = transport or http.HttpTransport()
    token = env.get("GITHUB_TOKEN", "")
    # The local batch bound is already running; no new readiness window resets it.
    batch = utc(env.get("BATCH_STARTED_UTC"))
    remaining = (batch + timedelta(seconds=WORK_SECONDS) - now()).total_seconds()
    require(0 < remaining <= WORK_SECONDS, "ORIGINAL_CLOCK")
    deadline = clock() + remaining
    run, job = authenticate_run(http, transport, config["qa_pin"], env["GITHUB_RUN_ID"], token, deadline, False)
    deadline = min(deadline, work_deadline(env["BATCH_STARTED_UTC"], job["started_at"], now(), clock))
    value = {"schema": "costflow.qa_issuer_ready_request.v1", "approval": False,
             "controller_source": CONTROLLER, "qa_pin": config["qa_pin"],
             "qa_context": qa_context(env, trust.account_sid()), "qa_job_started_utc": job["started_at"],
             "batch_started_utc": env["BATCH_STARTED_UTC"], "owner_batch_sha256": env.get("OWNER_BATCH_SHA256"),
             "input_hashes": {"current": env.get("CURRENT_INPUT_SHA256"), "profile": env.get("DERIVED_PROFILE_SHA256")}}
    validate_request(value, config, value["qa_context"], now())
    limit(deadline, clock)
    exclusive(scratch / "costflow-exact-run-delivery/ready-request.json", encoded(value), outer)
    limit(deadline, clock)
    return value


def issuer_ready(config, env, scratch, modules, *, transport=None, clock=time.monotonic,
                 now=lambda: datetime.now(UTC), pause=time.sleep):
    http, _, _, outer = modules
    qa_run = env.get("QA_RUN_ID", "")
    hosted(env, config["issuer_pin"], env.get("GITHUB_RUN_ID", ""), "Linux")
    require(numeric(qa_run) and qa_run != env["GITHUB_RUN_ID"], "QA_RUN_ID")
    transport, token = transport or http.HttpTransport(), env.get("GITHUB_TOKEN", "")
    deadline = clock() + WORK_SECONDS
    live_qa, job = authenticate_run(http, transport, config["qa_pin"], qa_run, token, deadline, False)
    start = utc(job["started_at"])
    require(start <= now(), "READY_BATCH_ORDER")
    deadline = min(deadline, clock() + (start + timedelta(seconds=WORK_SECONDS) - now()).total_seconds())
    path = scratch / "costflow-qa-exact-run-owner/issuer-ready.json"
    # Claim before polling; failure/cancellation cannot re-enter this attempt.
    exclusive(path.parent / "issuer-ready.claim", encoded({"qa_run_id": qa_run}), outer)
    name = REQUEST_NAME + qa_run + "-attempt1"
    while not artifact_available(http, transport, live_qa, name, token, deadline):
        limit(deadline, clock)
        live_qa, _ = authenticate_run(http, transport, config["qa_pin"], qa_run, token, deadline, False)
        pause(min(1.0, max(0, deadline - clock())))
    item, body, request_body = json_artifact(modules, transport, live_qa, name, "ready-request.json",
                                            token, deadline, now)
    validate_request(request_body, config, request_body.get("qa_context"), now())
    require(request_body["qa_context"]["run_id"] == qa_run
            and request_body["qa_job_started_utc"] == job["started_at"]
            and request_body["owner_batch_sha256"] == env.get("OWNER_BATCH_SHA256"), "READY_REQUEST_BINDING")
    deadline = min(deadline, work_deadline(request_body["batch_started_utc"], job["started_at"], now(), clock))
    own, _ = authenticate_run(http, transport, config["issuer_pin"], env["GITHUB_RUN_ID"], token, deadline, False)
    matches = issuer_candidates(http, transport, config["issuer_pin"], qa_run, token, deadline)
    require(len(matches) == 1 and matches[0]["id"] == own["id"]
            and own["display_title"] == issuer_title(qa_run, env["OWNER_BATCH_SHA256"]), "ISSUER_SELECTION")
    created = now()
    expiry = min(created + timedelta(seconds=WINDOW_SECONDS),
                 utc(request_body["batch_started_utc"]) + timedelta(seconds=WORK_SECONDS),
                 start + timedelta(seconds=WORK_SECONDS))
    value = {"schema": "costflow.qa_issuer_ready.v1", "approval": False, "controller_source": CONTROLLER,
             "qa_pin": config["qa_pin"], "issuer_pin": config["issuer_pin"],
             "qa_context": request_body["qa_context"], "qa_job_started_utc": job["started_at"],
             "batch_started_utc": request_body["batch_started_utc"],
             "owner_batch_sha256": request_body["owner_batch_sha256"],
             "request": artifact_descriptor(item, body), "issuer_run_id": env["GITHUB_RUN_ID"],
             "issuer_attempt": 1, "delivery_issue_number": config["delivery_issue_number"],
             "created_utc": created.isoformat().replace("+00:00", "Z"),
             "expires_utc": expiry.isoformat().replace("+00:00", "Z")}
    validate_ready(value, config, value["request"], value["qa_context"], now())
    limit(deadline, clock)
    exclusive(path, encoded(value), outer)
    return value


def ready_barrier(config, env, scratch, modules, *, transport=None, clock=time.monotonic,
                  now=lambda: datetime.now(UTC), pause=time.sleep):
    http, _, trust, outer = modules
    require(not env.get("COSTFLOW_QA_CHALLENGE_STARTED_UTC"), "READY_ORDER")
    hosted(env, config["qa_pin"], env.get("GITHUB_RUN_ID", ""), "Windows")
    transport, token = transport or http.HttpTransport(), env.get("GITHUB_TOKEN", "")
    request_body = local_json(scratch / "costflow-exact-run-delivery/ready-request.json", outer, RECEIPT_CAP)
    context = qa_context(env, trust.account_sid())
    validate_request(request_body, config, context, now())
    require(request_body["owner_batch_sha256"] == env.get("OWNER_BATCH_SHA256")
            and request_body["batch_started_utc"] == env.get("BATCH_STARTED_UTC"), "READY_REQUEST_BINDING")
    deadline = work_deadline(request_body["batch_started_utc"], request_body["qa_job_started_utc"], now(), clock)
    exclusive(scratch / "costflow-exact-run-delivery/ready-barrier.claim", b"once\n", outer)
    qa_run = context["run_id"]
    live_qa, job = authenticate_run(http, transport, config["qa_pin"], qa_run, token, deadline, False)
    require(job["started_at"] == request_body["qa_job_started_utc"], "JOB_START")
    item, body, original = json_artifact(modules, transport, live_qa, REQUEST_NAME + qa_run + "-attempt1",
                                       "ready-request.json", token, deadline, now)
    require(original == request_body and body == encoded(request_body), "READY_REQUEST_DRIFT")
    expected_request = artifact_descriptor(item, body)
    while True:
        limit(deadline, clock)
        authenticate_run(http, transport, config["qa_pin"], qa_run, token, deadline, False)
        rows = issuer_candidates(http, transport, config["issuer_pin"], qa_run, token, deadline)
        if rows:
            row = rows[0]
            run_identity(row, config["issuer_pin"], row["id"])
            require(row.get("status") in {"queued", "in_progress"} and row.get("conclusion") is None,
                    "ISSUER_TERMINAL")
            require(row["display_title"] == issuer_title(qa_run, request_body["owner_batch_sha256"]), "ISSUER_TITLE")
            if row["status"] == "in_progress":
                own, _ = authenticate_run(http, transport, config["issuer_pin"], row["id"], token, deadline, False)
                name = READY_NAME + qa_run + "-attempt1"
                if artifact_available(http, transport, own, name, token, deadline):
                    ready_item, ready_raw, ready = json_artifact(modules, transport, own, name, "issuer-ready.json",
                                                               token, deadline, now)
                    validate_ready(ready, config, expected_request, context, now())
                    require(ready["issuer_run_id"] == str(own["id"])
                            and ready["qa_job_started_utc"] == job["started_at"]
                            and ready["batch_started_utc"] == request_body["batch_started_utc"]
                            and ready["owner_batch_sha256"] == request_body["owner_batch_sha256"]
                            and utc(ready["created_utc"]) <= utc(ready_item["created_at"]) <= now(), "READY_BINDING")
                    selection = {"ready": ready, "descriptor": artifact_descriptor(ready_item, ready_raw, issuer_run=own["id"])}
                    limit(deadline, clock)
                    exclusive(scratch / "costflow-exact-run-delivery/selected-ready.json", encoded(selection), outer)
                    return selection
        pause(min(1.0, max(0, deadline - clock())))


def challenge_clock(config, env, scratch, modules, *, transport=None, clock=time.monotonic,
                    now=lambda: datetime.now(UTC)):
    http, _, trust, outer = modules
    require(not env.get("COSTFLOW_QA_CHALLENGE_STARTED_UTC"), "READY_ORDER")
    selection = local_json(scratch / "costflow-exact-run-delivery/selected-ready.json", outer)
    ready = selection["ready"]
    context = qa_context(env, trust.account_sid())
    hosted(env, config["qa_pin"], context["run_id"], "Windows")
    validate_ready(ready, config, ready["request"], context, now())
    deadline = work_deadline(ready["batch_started_utc"], ready["qa_job_started_utc"], now(), clock)
    deadline = min(deadline, clock() + (utc(ready["expires_utc"]) - now()).total_seconds())
    transport, token = transport or http.HttpTransport(), env.get("GITHUB_TOKEN", "")
    own, _ = authenticate_run(http, transport, config["issuer_pin"], ready["issuer_run_id"], token, deadline, False)
    qa_run, job = authenticate_run(http, transport, config["qa_pin"], context["run_id"], token, deadline, False)
    require(job["started_at"] == ready["qa_job_started_utc"] and ready["batch_started_utc"] == env.get("BATCH_STARTED_UTC")
            and ready["owner_batch_sha256"] == env.get("OWNER_BATCH_SHA256"), "READY_BINDING")
    item, raw, remote = json_artifact(modules, transport, own, READY_NAME + context["run_id"] + "-attempt1",
                                      "issuer-ready.json", token, deadline, now, selection["descriptor"])
    require(remote == ready and digest(raw) == selection["descriptor"]["json_sha256"], "READY_DRIFT")
    matches = issuer_candidates(http, transport, config["issuer_pin"], context["run_id"], token, deadline)
    require(len(matches) == 1 and str(matches[0]["id"]) == ready["issuer_run_id"], "ISSUER_SELECTION")
    limit(deadline, clock)
    created = now()
    validate_ready(ready, config, ready["request"], context, created)
    stamp = created.isoformat().replace("+00:00", "Z")
    exclusive(scratch / "costflow-exact-run-delivery/challenge.claim", encoded({"readiness": selection["descriptor"],
                                                                               "started_utc": stamp}), outer)
    limit(deadline, clock)
    return stamp


def comment_material(comment, config, ready, challenge, now):
    require(type(comment) is dict and type(comment.get("id")) is int and comment["id"] > 0
            and comment.get("user", {}).get("login") == OWNER and comment["user"].get("type") == "User"
            and comment.get("issue_url") == f"https://api.github.com/repos/{REPOSITORY}/issues/{config['delivery_issue_number']}"
            and comment.get("created_at") == comment.get("updated_at"), "OWNER_COMMENT_IDENTITY")
    require(utc(ready["created_utc"]) <= utc(challenge["created_utc"]) <= utc(comment["created_at"]) <= now
            < utc(challenge["created_utc"]) + timedelta(seconds=WINDOW_SECONDS), "OWNER_COMMENT_TIME")
    body = comment.get("body")
    require(isinstance(body, str) and body.startswith(OWNER_DELIVERY_MARKER), "OWNER_COMMENT_BODY")
    value = decode(body[len(OWNER_DELIVERY_MARKER):].encode(), BODY_CAP)
    require(set(value) == {"schema", "readiness_json_sha256", "owner_authorization_json", "owner_authorization_sha256",
                           "qa_approval_json", "outer_approval_json"}
            and value["schema"] == "costflow.qa_exact_run_owner_material.v1"
            and value["readiness_json_sha256"] == digest(encoded(ready)), "OWNER_COMMENT_BINDING")
    parts = {}
    for key, name in [("owner_authorization_json", "owner-authorization.json"),
                      ("qa_approval_json", "qa-approval.json"), ("outer_approval_json", "outer-approval.json")]:
        require(isinstance(value[key], str), "OWNER_COMMENT_BODY")
        parts[name] = value[key].encode()
        decode(parts[name])
    require(hex_value(value["owner_authorization_sha256"])
            and digest(parts["owner-authorization.json"]) == value["owner_authorization_sha256"], "AUTHORIZATION_HASH")
    auth = authorization(parts["owner-authorization.json"], digest(Path(__file__).read_bytes()), now)
    require(auth["challenge"] == challenge and auth["qa_context"] == ready["qa_context"]
            and auth["issuer_pin"] == ready["issuer_pin"] and auth["qa_pin"] == ready["qa_pin"]
            and auth["qa_job_started_utc"] == ready["qa_job_started_utc"], "OWNER_COMMENT_BINDING")
    reference = {"id": comment["id"], "created_utc": comment["created_at"], "body_sha256": digest(body.encode())}
    return reference, parts


def validate_owner_comment(http, transport, config, ready, challenge, reference, parts, token, deadline, now):
    require(type(reference) is dict and set(reference) == {"id", "created_utc", "body_sha256"}
            and type(reference["id"]) is int and reference["id"] > 0
            and hex_value(reference["body_sha256"]), "OWNER_COMMENT_REFERENCE")
    selected = owner_material(http, transport, config, ready, challenge, token, deadline, now)
    require(selected is not None and selected[0] == reference, "OWNER_COMMENT_REPLAY")
    row = metadata(http, transport, f"issues/comments/{reference['id']}", token, deadline)
    actual, material = comment_material(row, config, ready, challenge, now)
    require(actual == reference and all(parts[name] == raw for name, raw in material.items()), "OWNER_COMMENT_DRIFT")


def owner_material(http, transport, config, ready, challenge, token, deadline, now):
    issue_number = config["delivery_issue_number"]
    issue = metadata(http, transport, f"issues/{issue_number}", token, deadline)
    require(issue.get("number") == issue_number and issue.get("user", {}).get("login") == OWNER
            and "pull_request" not in issue and issue.get("state") == "open", "DELIVERY_ISSUE")
    raw = request(http, transport, f"issues/{issue_number}/comments?per_page=100&page=1", token, deadline, METADATA_CAP)
    rows = decode(b'{"rows":' + raw + b'}', METADATA_CAP + 16)["rows"]
    require(type(rows) is list and len(rows) < 100, "COMMENT_COLLECTION_CAP")
    matches = []
    for row in rows:
        body = row.get("body") if type(row) is dict else None
        if isinstance(body, str) and body.startswith(OWNER_DELIVERY_MARKER):
            value = decode(body[len(OWNER_DELIVERY_MARKER):].encode())
            if value.get("readiness_json_sha256") == digest(encoded(ready)):
                matches.append(row)
    require(len(matches) <= 1, "OWNER_COMMENT_REPLAY")
    return comment_material(matches[0], config, ready, challenge, now) if matches else None


def issuer_wait(config, env, scratch, modules, *, transport=None, clock=time.monotonic,
                now=lambda: datetime.now(UTC), pause=time.sleep):
    http, qa, _, outer = modules
    hosted(env, config["issuer_pin"], env.get("GITHUB_RUN_ID", ""), "Linux")
    ready = local_json(scratch / "costflow-qa-exact-run-owner/issuer-ready.json", outer, RECEIPT_CAP)
    validate_ready(ready, config, ready["request"], ready["qa_context"], now())
    require(ready["issuer_run_id"] == env["GITHUB_RUN_ID"] and ready["qa_context"]["run_id"] == env.get("QA_RUN_ID")
            and ready["owner_batch_sha256"] == env.get("OWNER_BATCH_SHA256"), "READY_BINDING")
    deadline = work_deadline(ready["batch_started_utc"], ready["qa_job_started_utc"], now(), clock)
    deadline = min(deadline, clock() + (utc(ready["expires_utc"]) - now()).total_seconds())
    transport, token = transport or http.HttpTransport(), env.get("GITHUB_TOKEN", "")
    own, _ = authenticate_run(http, transport, config["issuer_pin"], env["GITHUB_RUN_ID"], token, deadline, False)
    item, body, remote = json_artifact(modules, transport, own, READY_NAME + env["QA_RUN_ID"] + "-attempt1",
                                      "issuer-ready.json", token, deadline, now)
    require(remote == ready and body == encoded(ready), "READY_DRIFT")
    readiness = artifact_descriptor(item, body, issuer_run=own["id"])
    exclusive(scratch / "costflow-qa-exact-run-owner/issuer-wait.claim", encoded(readiness), outer)
    name = "costflow-completed-qa-challenge-" + env["QA_RUN_ID"] + "-attempt1"
    while True:
        limit(deadline, clock)
        authenticate_run(http, transport, config["issuer_pin"], env["GITHUB_RUN_ID"], token, deadline, False)
        live_qa, job = authenticate_run(http, transport, config["qa_pin"], env["QA_RUN_ID"], token, deadline, False)
        require(job["started_at"] == ready["qa_job_started_utc"], "JOB_START")
        if artifact_available(http, transport, live_qa, name, token, deadline):
            artifact, challenge_raw = authenticate_artifact(http, transport, live_qa, name, token, deadline, 16384, now=now)
            challenge_body = unzip(qa, challenge_raw, {"costflow-completed-qa-challenge.json"}, RECEIPT_CAP,
                                    {"costflow-completed-qa-challenge.json": RECEIPT_CAP})["costflow-completed-qa-challenge.json"]
            challenge = artifact_descriptor(artifact, challenge_body)
            value = validate_challenge(qa, {"challenge": challenge, "qa_context": ready["qa_context"]}, challenge_raw)
            require(value["owner_batch_sha256"] == ready["owner_batch_sha256"]
                    and utc(ready["created_utc"]) <= utc(challenge["created_utc"]) < utc(ready["expires_utc"]), "READY_ORDER")
            break
        pause(min(1.0, max(0, deadline - clock())))
    # Readiness ends here. Only the original challenge and batch clocks govern consent.
    deadline = min(work_deadline(ready["batch_started_utc"], ready["qa_job_started_utc"], now(), clock),
                   clock() + (utc(challenge["created_utc"]) + timedelta(seconds=WINDOW_SECONDS) - now()).total_seconds())
    while True:
        limit(deadline, clock)
        authenticate_run(http, transport, config["issuer_pin"], env["GITHUB_RUN_ID"], token, deadline, False)
        authenticate_run(http, transport, config["qa_pin"], env["QA_RUN_ID"], token, deadline, False)
        material = owner_material(http, transport, config, ready, challenge, token, deadline, now())
        if material:
            reference, parts = material
            auth = decode(parts["owner-authorization.json"])
            require(auth["readiness"] == readiness, "READINESS_BINDING")
            validate_owner_comment(http, transport, config, ready, challenge, reference, parts, token, deadline, now())
            limit(deadline, clock)
            return issuer(parts["owner-authorization.json"], digest(parts["owner-authorization.json"]),
                          parts["qa-approval.json"], parts["outer-approval.json"], env,
                          scratch / "costflow-qa-exact-run-owner/packet", modules,
                          transport=transport, clock=clock, now=now, readiness=readiness, delivery_comment=reference)
        pause(min(1.0, max(0, deadline - clock())))


def protocol_main(mode, env, scratch, modules):
    root = "costflow-qa-exact-run-owner" if mode.startswith("issuer-") else "costflow-qa-exact-run-receiver"
    path = scratch / root / "issuer-pin.json"
    modules[3].literal(path)
    require(path.is_file() and 0 < path.stat().st_size <= BODY_CAP, "PIN_FILE")
    config = configuration(path.read_bytes(), env.get("ISSUER_PIN_SHA256", ""), digest(Path(__file__).read_bytes()))
    operations = {"intent": intent, "issuer-ready": issuer_ready, "issuer-wait": issuer_wait,
                  "ready-barrier": ready_barrier, "challenge-clock": challenge_clock}
    result = operations[mode](config, env, scratch, modules)
    if mode == "challenge-clock":
        # All readiness checks and the single-use claim precede publishing this clock.
        ready = local_json(scratch / "costflow-exact-run-delivery/selected-ready.json", modules[3])["ready"]
        validate_ready(ready, config, ready["request"], ready["qa_context"], datetime.now(UTC))
        with Path(env["GITHUB_ENV"]).open("a", encoding="utf-8") as stream:
            stream.write("COSTFLOW_QA_CHALLENGE_STARTED_UTC=" + result + "\n")


def load_modules(root):
    require(sys.version_info[:3] == (3, 13, 7), "RUNTIME")
    require(
        root.is_absolute()
        and not root.is_symlink()
        and Path(__file__).resolve().is_relative_to(root) is False,
        "CONTROLLER_PATH",
    )
    sys.path.insert(0, str(root))
    from scripts import cloud_dev

    cloud_dev.check_source(**CONTROLLER)
    from scripts import (
        cloud_qa_verification_trust,
        cloud_release_assets,
        cloud_windows_acceptance,
        cloud_windows_outer_acceptance,
    )

    return (
        cloud_release_assets,
        cloud_windows_acceptance,
        cloud_qa_verification_trust,
        cloud_windows_outer_acceptance,
    )


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("intent", "issuer-ready", "issuer-wait", "ready-barrier", "challenge-clock", "receiver"))
    parser.add_argument("--controller-root", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    options = parser.parse_args(argv)
    if not options.apply:
        print("Exact-run bridge disabled", file=sys.stderr)
        return 2
    try:
        modules = load_modules(options.controller_root)
        scratch = Path(os.environ.get("RUNNER_TEMP", ""))
        modules[3].literal(scratch)
        if options.mode != "receiver":
            protocol_main(options.mode, os.environ, scratch, modules)
        else:
            path = scratch / "costflow-qa-exact-run-receiver/issuer-pin.json"
            modules[3].literal(path)
            require(path.is_file() and 0 < path.stat().st_size <= BODY_CAP, "PIN_FILE")
            ready = receiver(
                path.read_bytes(),
                os.environ.get("ISSUER_PIN_SHA256", ""),
                os.environ,
                scratch,
                modules,
            )
            # Hashes become visible to subsequent existing entrypoints only after pair readiness.
            deadline = ready["_deadline_monotonic"]
            payload = "COSTFLOW_QA_TRUST_APPROVAL_SHA256=" + ready["approval_hashes"]["qa"] + "\n"
            payload += "OUTER_APPROVAL_SHA256=" + ready["approval_hashes"]["outer"] + "\n"
            limit(deadline, time.monotonic)
            with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as stream:
                limit(deadline, time.monotonic)
                stream.write(payload)
            limit(deadline, time.monotonic)
        print(json.dumps({"bridge_completed": True, "native_acceptance": False}))
        return 0
    except KeyboardInterrupt:
        raise
    except Exception as error:
        code = str(error) if isinstance(error, Rejected) else "REJECTED"
        print("Exact-run approval delivery rejected: " + code, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
