"""Bounded, read-only GitHub asset acquisition; dry preparation never reads a token.

Official API permits a direct 200 or a 302 for octet-stream asset downloads:
https://docs.github.com/en/rest/releases/assets#get-a-release-asset
The only redirected origin accepted here is documented for hosted runners:
https://docs.github.com/en/actions/reference/runners/github-hosted-runners
No executable is invoked, no credential is persisted, and receipts contain no
binary content or signed download URLs. This does not qualify native trust.
"""

from __future__ import annotations

import argparse
import datetime
import errno
import hashlib
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

try:
    from scripts import cloud_dev
except ImportError:
    import cloud_dev

REPOSITORY = "justintanghx/CostFlow"
SCHEMA = "costflow.cloud_release_assets.v1"
RECEIPT_SCHEMA = "costflow.cloud_release_assets_receipt.v1"
METADATA_SCHEMA = "costflow.cloud_release_asset_metadata.v1"
API_ROOT = f"https://api.github.com/repos/{REPOSITORY}/releases"
GIT_ROOT = f"https://api.github.com/repos/{REPOSITORY}/git"
REDIRECT_HOST = "release-assets.githubusercontent.com"
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_METADATA_BYTES = 256 * 1024
MAX_ASSETS = 8
READ_BYTES = 1024 * 1024
SOCKET_TIMEOUT = 30
TOTAL_TIMEOUT = 600
MAX_GET_ATTEMPTS = 3  # At most two retries; no job or workflow rerun.
MAX_RETRY_DELAY = 30
TRANSIENT_HTTP = {429, 500, 502, 503, 504}
ASSET_FIELDS = {"asset_id", "release_id", "tag", "source_sha", "name", "bytes", "sha256"}
RELEASE_STATES = {398856699: {"draft": False, "immutable": True},
                  399001741: {"draft": True, "immutable": False},
                  399073136: {"draft": False, "immutable": True}}

# Existing owner assets, as observed by authorized API metadata on 2026-10-02.
# This inventory does NOT contain or substitute for the original 2.4.5 Setup.
KNOWN_ASSETS = {
    597402415: {
        "asset_id": 597402415, "release_id": 398856699, "tag": "v2.4.4",
        "source_sha": "fe1c1d3d5046abc653b5dee7af5b77a6c87ea2bc",
        "name": "CostFlow-win-Setup-2.4.4.exe", "bytes": 184101920,
        "sha256": "d5ab07af7fd3193ec98c085751b8cad99c46efa9a9d796923d27cfec98e4b11a",
    },
    597402411: {
        "asset_id": 597402411, "release_id": 398856699, "tag": "v2.4.4",
        "source_sha": "fe1c1d3d5046abc653b5dee7af5b77a6c87ea2bc",
        "name": "CostFlow-2.4.4-64e904f09cdf-full.nupkg", "bytes": 179632019,
        "sha256": "64e904f09cdfe28910886f9fe0649b0c58b5bdf811c0d6c3e8066e4e7897f213",
    },
    597830626: {
        "asset_id": 597830626, "release_id": 399001741, "tag": "v2.4.5",
        "source_sha": "336b9983e44f358c4497cf3879104ee278a688bf",
        "name": "CostFlow-2.4.5-cc104445ebf9-delta.nupkg", "bytes": 1555570,
        "sha256": "cc104445ebf943bd09548ab755328b5b42b52504a3a4100a22f9f9249613a5ae",
    },
    598034903: {
        "asset_id": 598034903, "release_id": 399073136, "tag": "v2.4.6",
        "source_sha": "095e488d85ac9c5540d8383992054922af42d2c0",
        "name": "CostFlow-win-Setup-2.4.6.exe", "bytes": 184105920,
        "sha256": "dce2316f36870ea002a5e7bd7c7b375ca763c6c2d08f88c91df766a58f58a001",
    },
    598034912: {
        "asset_id": 598034912, "release_id": 399073136, "tag": "v2.4.6",
        "source_sha": "095e488d85ac9c5540d8383992054922af42d2c0",
        "name": "CostFlow-2.4.6-1666f93cd34c-full.nupkg", "bytes": 179636019,
        "sha256": "1666f93cd34c6aa7de09b2015dfc7625070e8f20791faa0d96bbfe4c65f9b814",
    },
}


class AcquisitionError(RuntimeError):
    """Only fixed, credential-free messages may cross the acquisition boundary."""

    def __init__(self, message, *, kind="policy", stage=None, http_status=None,
                 attempt=None, retryable=False):
        super().__init__(message)
        self.kind = kind
        self.stage = stage
        self.http_status = http_status
        self.attempt = attempt
        self.retryable = retryable
        self.cleanup = "not-created"
        self.response_close_request = "not-requested"
        self.asset_id = None

    def diagnostic(self):
        # Never format exception text, URLs, response bodies or headers.
        stages = {"manifest-file", "manifest-decode", "manifest-plan", "hosted-token-preflight", "metadata-token-preflight",
                  "source-before", "source-after", "fresh-staging", "transport-initialization",
                  "release-metadata-get", "release-metadata-body", "release-metadata-decode",
                  "release-metadata-validation", "asset-metadata-get", "asset-metadata-body",
                  "asset-metadata-decode", "asset-metadata-validation", "binary-api-get",
                  "binary-redirect-validation", "binary-redirect-get", "binary-headers",
                  "binary-staging", "binary-body", "binary-verification", "binary-publication",
                  "staging-readback", "release-metadata-close", "asset-metadata-close",
                  "binary-response-close", "tag-ref-get", "tag-ref-body", "tag-ref-decode",
                  "tag-ref-validation", "tag-ref-close", "tag-object-get", "tag-object-body",
                  "tag-object-decode", "tag-object-validation", "tag-object-close"}
        kinds = {"policy", "tls", "timeout", "wall-timeout", "network", "transport", "deadline",
                 "filesystem", "source", "http", "metadata-limit", "metadata-json",
                 "metadata-identity", "length", "hash", "identity", "operation", "response-close"}
        return {"schema": "costflow.cloud_release_asset_failure.v1",
                "stage": self.stage if isinstance(self.stage, str) and self.stage in stages else "unknown",
                "kind": self.kind if isinstance(self.kind, str) and self.kind in kinds else "unknown",
                "http_status": self.http_status if type(self.http_status) is int
                and 100 <= self.http_status <= 599 else None,
                "get_attempt": self.attempt if type(self.attempt) is int
                and 1 <= self.attempt <= MAX_GET_ATTEMPTS else None,
                "asset_id": self.asset_id if type(self.asset_id) is int
                and self.asset_id in KNOWN_ASSETS else None,
                "response_close_request": self.response_close_request
                if isinstance(self.response_close_request, str) and self.response_close_request in
                {"not-requested", "requested", "review-required"} else "unknown",
                "staging_cleanup": self.cleanup if isinstance(self.cleanup, str) and self.cleanup in
                {"not-created", "removed", "review-required"} else "unknown"}


def _transport_error(error):
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, ssl.SSLError):
        kind, retryable = "tls", False
    elif isinstance(reason, TimeoutError):
        kind, retryable = "timeout", True
    elif isinstance(reason, OSError):
        retryable = (reason.errno in {errno.ECONNRESET, errno.ECONNABORTED, errno.ETIMEDOUT,
                                     errno.EPIPE, errno.ENETRESET}
                     or isinstance(reason, socket.gaierror) and reason.errno == socket.EAI_AGAIN)
        kind = "network"
    else:
        kind, retryable = "transport", False
    return AcquisitionError("Acquisition transport failed", kind=kind, retryable=retryable)


def _at_stage(error, stage):
    if not isinstance(error, AcquisitionError):
        kind = ("metadata-json" if stage.endswith("-decode") and isinstance(error, ValueError)
                else "filesystem" if isinstance(error, OSError) else "operation")
        error = AcquisitionError("Acquisition operation failed", kind=kind)
    if error.stage is None:
        error.stage = stage
    return error


def _source_check(source, stage):
    try:
        cloud_dev.check_source(source["commit"], source["tree"], "1")
    except Exception:
        raise AcquisitionError("Frozen execution source changed", kind="source", stage=stage) from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpTransport:
    """TLS defaults and existing environment proxy; automatic redirects disabled."""

    def __init__(self):
        self._opener = urllib.request.build_opener(_NoRedirect())

    def open(self, url: str, headers: dict, timeout: float):
        return self.request("GET", url, headers, timeout)

    def request(self, method: str, url: str, headers: dict, timeout: float, data=None):
        """One request through the existing proxy/TLS/no-redirect opener; no retry."""
        try:
            return self._opener.open(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=timeout)
        except urllib.error.HTTPError as response:
            # Return the response without ever formatting its possibly signed URL.
            return response


def known_asset(asset_id: int) -> dict:
    if type(asset_id) is not int or asset_id not in KNOWN_ASSETS:
        raise AcquisitionError("Unknown frozen release asset")
    return dict(KNOWN_ASSETS[asset_id])


def plan_assets(manifest: dict) -> dict:
    """Validate preparation without network, writes, or environment/token access."""
    if (not isinstance(manifest, dict)
            or set(manifest) != {"schema", "ready", "repository", "source", "assets"}
            or manifest.get("schema") != SCHEMA or type(manifest.get("ready")) is not bool
            or manifest.get("repository") != REPOSITORY):
        raise AcquisitionError("Invalid frozen acquisition manifest")
    source = manifest.get("source")
    if (not isinstance(source, dict) or set(source) != {"commit", "tree"}
            or any(not isinstance(item, str) or re.fullmatch(r"[0-9a-f]{40}", item) is None
                   for item in source.values())):
        raise AcquisitionError("Invalid execution source pin")
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not 1 <= len(assets) <= MAX_ASSETS:
        raise AcquisitionError("Invalid frozen asset count")
    for row in assets:
        if (not isinstance(row, dict) or set(row) != ASSET_FIELDS
                or type(row.get("asset_id")) is not int
                or type(row.get("release_id")) is not int
                or type(row.get("bytes")) is not int
                or row != known_asset(row.get("asset_id"))):
            raise AcquisitionError("Frozen asset identity differs from retained inventory")
    if (len({row["asset_id"] for row in assets}) != len(assets)
            or len({row["name"].casefold() for row in assets}) != len(assets)):
        raise AcquisitionError("Frozen assets overlap")
    total = sum(row["bytes"] for row in assets)
    if total > MAX_TOTAL_BYTES:
        raise AcquisitionError("Acquisition byte limit exceeded")
    return {"schema": SCHEMA, "prepared": True, "ready": manifest["ready"],
            "repository": REPOSITORY, "source": dict(source),
            "assets": [dict(row) for row in assets], "total_bytes": total,
            "socket_timeout_seconds": SOCKET_TIMEOUT, "total_timeout_seconds": TOTAL_TIMEOUT,
            "network_executed": False, "native_trust_qualified": False}


def _valid_token(token) -> bool:
    return (isinstance(token, str) and 0 < len(token) <= 4096 and token.isascii()
            and not any(ord(char) <= 32 or ord(char) == 127 for char in token))


def _hosted_token(manifest: dict, environ) -> str:
    expected = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPOSITORY,
                "GITHUB_RUN_ATTEMPT": "1", "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": "Windows", "FROZEN_SOURCE_SHA": manifest["source"]["commit"],
                "FROZEN_SOURCE_TREE": manifest["source"]["tree"]}
    if sys.platform != "win32" or any(environ.get(key) != value for key, value in expected.items()):
        raise AcquisitionError("Fresh same-repository hosted Windows attempt required")
    _source_check(manifest["source"], "source-before")
    # Deliberately accessed only after all plan/runner checks, and never returned.
    token = environ.get("GITHUB_TOKEN")
    if not _valid_token(token):
        raise AcquisitionError("Ephemeral workflow token unavailable")
    return token


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise AcquisitionError("Acquisition deadline exceeded", kind="deadline")
    return min(SOCKET_TIMEOUT, remaining)


def _close(response):
    """Closing must not wait on a socket reader's lock in the calling thread."""
    def close_worker():
        try:
            response.close()
        except BaseException:
            # A transport exception may contain a token or a signed URL.
            pass

    try:
        threading.Thread(target=close_worker, daemon=True).start()
    except Exception:
        return False
    return True  # Requested asynchronously; this does not prove close completion.


def _bounded_io(operation, deadline: float, *, abort=None, close_late_result=False):
    """Enforce wall time even when headers/chunk framing defeat socket idle time.

    Only HTTP responses or bytes cross this boundary; the daemon never writes
    files. An abandoned wall-timeout operation is terminal, with late responses
    closed asynchronously; it is never overlapped by a retry. No worker logs
    exceptions or request details.
    """
    wait_seconds = _remaining(deadline)
    ready = threading.Event()
    cancelled = threading.Event()
    result = []

    def io_worker():
        try:
            value = operation(wait_seconds)
        except BaseException as error:
            result.append((False, _transport_error(error)))
        else:
            result.append((True, value))
        finally:
            ready.set()
        if cancelled.is_set() and close_late_result and result[0][0]:
            _close(result[0][1])

    try:
        threading.Thread(target=io_worker, daemon=True).start()
    except Exception:
        raise AcquisitionError("Acquisition I/O worker unavailable", kind="transport") from None
    if not ready.wait(wait_seconds):
        cancelled.set()
        close_request = "not-requested"
        if abort is not None:
            close_request = "requested" if _close(abort) else "review-required"
        # Completion can race the timeout before the worker sees cancellation.
        if ready.is_set() and close_late_result and result and result[0][0]:
            _close(result[0][1])
        error = AcquisitionError("Acquisition I/O wall timeout", kind="wall-timeout")
        error.response_close_request = close_request
        raise error
    if not result[0][0]:
        raise result[0][1] from None
    return result[0][1]


def _open(transport, url: str, headers: dict, deadline: float, *, stage, retries):
    # Only retry a completed GET/open before any body bytes or file writes.
    for attempt in range(1, MAX_GET_ATTEMPTS + 1):
        response = None
        try:
            response = _bounded_io(lambda timeout: transport.open(url, headers, timeout), deadline,
                                   close_late_result=True)
            if response.status not in TRANSIENT_HTTP:
                return response, attempt
            error = AcquisitionError("Release HTTP response unavailable", kind="http",
                                     http_status=response.status, retryable=True)
        except AcquisitionError as caught:
            error = caught
        error.stage, error.attempt = stage, attempt
        delay = 2 ** (attempt - 1)
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            closed = _close(response)
            error.response_close_request = "requested" if closed else "review-required"
            if not closed:
                raise error from None  # Completion/cleanup uncertain; no retry.
            if retry_after is not None:
                # Unsupported/oversized hints stop; never retry before the hint.
                if (not isinstance(retry_after, str) or len(retry_after) > 2
                        or re.fullmatch(r"[0-9]+", retry_after) is None):
                    raise error from None
                delay = max(delay, int(retry_after))
        if not error.retryable or attempt == MAX_GET_ATTEMPTS or delay > MAX_RETRY_DELAY:
            raise error from None
        if deadline - time.monotonic() <= delay:
            raise error from None
        retries.append({"stage": stage, "kind": error.kind, "http_status": error.http_status,
                        "get_attempt": attempt, "wait_seconds": delay})
        time.sleep(delay)
    raise AssertionError("Bounded GET loop exhausted")


def _read(response, count: int, deadline: float) -> bytes:
    # Prefer short reads; the outer wall timeout also bounds chunk framing and
    # headers that can perform multiple underlying reads despite read1().
    reader = getattr(response, "read1", response.read)
    value = _bounded_io(lambda timeout: reader(count), deadline, abort=response)
    if not isinstance(value, bytes) or len(value) > count:
        raise AcquisitionError("Invalid bounded transport response")
    return value


def _json_response(transport, url: str, headers: dict, deadline: float, *, stage, retries) -> dict:
    response, attempt = _open(transport, url, headers, deadline, stage=stage + "-get", retries=retries)
    failure = None
    try:
        if response.status != 200:
            raise AcquisitionError("Release metadata unavailable", kind="http",
                                   stage=stage + "-get", http_status=response.status)
        stage += "-body"
        data = bytearray()
        while True:
            _remaining(deadline)
            chunk = _read(response, min(READ_BYTES, MAX_METADATA_BYTES + 1 - len(data)), deadline)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_METADATA_BYTES:
                raise AcquisitionError("Release metadata exceeds limit", kind="metadata-limit")
        stage = stage.removesuffix("-body") + "-decode"
        value = json.loads(data)
        if not isinstance(value, dict):
            raise AcquisitionError("Invalid release metadata", kind="metadata-json")
        return value
    except Exception as error:
        failure = _at_stage(error, stage)
        if failure.attempt is None:
            failure.attempt = attempt
        raise failure from None
    finally:
        closed = _close(response)
        if failure is not None:
            if not closed or failure.response_close_request == "review-required":
                failure.response_close_request = "review-required"
            else:
                failure.response_close_request = "requested"
        elif not closed:
            failure = AcquisitionError("Acquisition response close unavailable", kind="response-close",
                                       stage=stage.removesuffix("-decode").removesuffix("-body") + "-close",
                                       attempt=attempt)
            failure.response_close_request = "review-required"
            raise failure


def _validate_asset_metadata(value: dict, row: dict):
    fields = {"id": row["asset_id"], "name": row["name"], "size": row["bytes"],
              "digest": "sha256:" + row["sha256"], "state": "uploaded",
              "url": f"{API_ROOT}/assets/{row['asset_id']}"}
    if (not isinstance(value, dict) or any(value.get(key) != item for key, item in fields.items())
            or type(value.get("id")) is not int or type(value.get("size")) is not int):
        raise AcquisitionError("Release asset metadata drift", kind="metadata-identity")


def _validate_release_metadata(release: dict, row: dict):
    if (release.get("id") != row["release_id"] or type(release.get("id")) is not int
            or release.get("tag_name") != row["tag"]
            or release.get("target_commitish") != row["source_sha"]
            or not isinstance(release.get("assets"), list)):
        raise AcquisitionError("Release source provenance drift", kind="metadata-identity")
    if any(release.get(key) is not value for key, value in RELEASE_STATES[row["release_id"]].items()):
        raise AcquisitionError("Frozen release publication state changed", kind="metadata-identity")
    members = [item for item in release["assets"]
               if isinstance(item, dict) and item.get("id") == row["asset_id"]]
    if len(members) != 1:
        raise AcquisitionError("Frozen asset is not a unique release member", kind="metadata-identity")
    _validate_asset_metadata(members[0], row)


def _tag_commit(transport, row: dict, headers: dict, deadline: float, retries: list) -> str:
    """Resolve the fixed official tag, ignoring all server-supplied URLs."""
    ref = _json_response(transport, f"{GIT_ROOT}/ref/tags/{row['tag']}", headers, deadline,
                         stage="tag-ref", retries=retries)
    if ref.get("ref") != "refs/tags/" + row["tag"]:
        raise AcquisitionError("Frozen tag ref changed", kind="metadata-identity", stage="tag-ref-validation")
    current, seen = ref.get("object"), set()
    # Four tag objects is a bounded read allowance, not signature verification.
    for depth in range(5):
        validation_stage = "tag-object-validation" if depth else "tag-ref-validation"
        if (not isinstance(current, dict) or not isinstance(current.get("type"), str)
                or current["type"] not in {"commit", "tag"}
                or not isinstance(current.get("sha"), str)
                or re.fullmatch(r"[0-9a-f]{40}", current["sha"]) is None):
            raise AcquisitionError("Frozen tag object invalid", kind="metadata-identity", stage=validation_stage)
        if current["type"] == "commit":
            if current["sha"] != row["source_sha"]:
                raise AcquisitionError("Frozen tag source changed", kind="metadata-identity", stage=validation_stage)
            return current["sha"]
        if depth == 4 or current["sha"] in seen:
            raise AcquisitionError("Frozen tag chain exceeded bound", kind="metadata-identity", stage="tag-object-validation")
        seen.add(current["sha"])
        value = _json_response(transport, f"{GIT_ROOT}/tags/{current['sha']}", headers, deadline,
                               stage="tag-object", retries=retries)
        if (value.get("sha") != current["sha"]
                or depth == 0 and value.get("tag") != row["tag"]):
            raise AcquisitionError("Frozen annotated tag changed", kind="metadata-identity", stage="tag-object-validation")
        current = value.get("object")
    raise AssertionError("Bounded tag resolution exhausted")


def inspect_metadata(manifest: dict, *, transport=None, use_existing_token=False, environ=None) -> dict:
    """Read published immutable metadata; an existing token needs an explicit flag.

    This dated observation never authorizes acquisition. Acquisition must read
    metadata again and verify actual downloaded bytes. Annotated tags are read
    via GitHub's object API; their signatures are not qualified by this check.
    """
    stage, asset_id = "manifest-plan", None
    try:
        if type(use_existing_token) is not bool:
            raise AcquisitionError("Explicit metadata token flag required", stage=stage)
        plan = plan_assets(manifest)
        if any(RELEASE_STATES[row["release_id"]] != {"draft": False, "immutable": True}
               for row in plan["assets"]):
            raise AcquisitionError("Published immutable assets only", stage=stage)
        _source_check(plan["source"], "source-before")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
                   "Cache-Control": "no-cache"}
        if use_existing_token:
            stage = "metadata-token-preflight"
            token = (os.environ if environ is None else environ).get("GH_TOKEN")
            if not _valid_token(token):
                raise AcquisitionError("Existing GitHub metadata token unavailable", stage=stage)
            headers["Authorization"] = "Bearer " + token
        started = datetime.datetime.now(datetime.UTC).isoformat()
        stage = "transport-initialization"
        transport = HttpTransport() if transport is None else transport
        deadline = time.monotonic() + TOTAL_TIMEOUT
        releases, tags, observed, retries = {}, {}, [], []
        for row in plan["assets"]:
            asset_id = row["asset_id"]
            if row["release_id"] not in releases:
                stage = "release-metadata-get"
                releases[row["release_id"]] = _json_response(transport, f"{API_ROOT}/{row['release_id']}",
                    headers, deadline, stage="release-metadata", retries=retries)
            release = releases[row["release_id"]]
            stage = "release-metadata-validation"
            _validate_release_metadata(release, row)
            stage = "asset-metadata-get"
            value = _json_response(transport, f"{API_ROOT}/assets/{asset_id}", headers, deadline,
                                   stage="asset-metadata", retries=retries)
            stage = "asset-metadata-validation"
            _validate_asset_metadata(value, row)
            if row["tag"] not in tags:
                stage = "tag-ref-validation"
                tags[row["tag"]] = _tag_commit(transport, row, headers, deadline, retries)
            observed.append({**row, "release_draft": release["draft"],
                             "release_immutable": release["immutable"], "tag_commit": tags[row["tag"]]})
        _source_check(plan["source"], "source-after")
        return {"schema": METADATA_SCHEMA, "repository": REPOSITORY, "source": plan["source"],
                "assets": observed, "network_executed": True, "observation_started_utc": started,
                "observation_completed_utc": datetime.datetime.now(datetime.UTC).isoformat(),
                "cache_revalidation_requested": True, "origin_freshness_proved": False,
                "must_revalidate_before_download": True, "acquisition_authorized": False,
                "binary_bytes_downloaded": 0, "binary_hash_verified": False,
                "native_trust_qualified": False, "tag_signature_qualified": False,
                "github_authorization_header_sent": bool(use_existing_token),
                "staging_created": False, "get_retries": retries}
    except Exception as caught:
        error = _at_stage(caught, stage)
        error.asset_id = asset_id
        raise error from None


def _validate_redirect(location) -> str:
    if (not isinstance(location, str) or len(location) > 8192
            or any(ord(char) <= 32 or ord(char) >= 127 for char in location)
            or "\\" in location):
        raise AcquisitionError("Release redirect outside allowed origin")
    parsed = urlsplit(location)
    if (parsed.scheme != "https" or parsed.netloc != REDIRECT_HOST
            or parsed.hostname != REDIRECT_HOST or parsed.username or parsed.password
            or parsed.fragment or not parsed.path.startswith("/github-production-release-asset/")):
        raise AcquisitionError("Release redirect outside allowed origin")
    return location


PAYLOAD_QA_BRANCH = "qa-shipping-observed-unqualified-20261006-v1"
PAYLOAD_QA_WORKFLOW_PATH = ".github/workflows/cloud-signing-prepared.yml"


def _validate_artifact_redirect(location) -> str:
    """Actions' documented Azure download origin; no API credential follows it."""
    if (not isinstance(location, str) or len(location) > 8192 or "\\" in location
            or any(ord(char) <= 32 or ord(char) >= 127 for char in location)):
        raise AcquisitionError("Artifact redirect outside allowed origin")
    parsed = urlsplit(location)
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment
            or re.fullmatch(r"[a-z0-9-]+\.blob\.core\.windows\.net", parsed.netloc) is None
            or not parsed.path.startswith("/") or not parsed.query):
        raise AcquisitionError("Artifact redirect outside allowed origin")
    return location


def payload_qa_host(source: dict, env, completed_package=False) -> None:
    """Controller checkout identity is independent of the signed application's source."""
    expected = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "justintanghx/CostFlow-Signing",
                "GITHUB_RUN_ATTEMPT": "1", "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/" + PAYLOAD_QA_BRANCH,
                "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
                "GITHUB_WORKFLOW_REF": "justintanghx/CostFlow-Signing/" + PAYLOAD_QA_WORKFLOW_PATH + "@refs/heads/" + PAYLOAD_QA_BRANCH,
                "FROZEN_SOURCE_SHA": source["commit"], "FROZEN_SOURCE_TREE": source["tree"]}
    if completed_package:
        # This host check grants no trust mutation. Intake independently verifies
        # the same external approval, original API provenance and full scope.
        from scripts import cloud_qa_verification_trust as qa_trust
        from scripts import release_signing_preflight as gate

        sha = env.get("COSTFLOW_QA_TRUST_APPROVAL_SHA256", "")
        if not gate._hex(sha):
            raise AcquisitionError("Independent completed QA approval required")
        try:
            selected = gate._json(qa_trust.approval_path(), sha)
        except (ValueError, RuntimeError, OSError):
            raise AcquisitionError("Independent completed QA approval rejected") from None
        context = selected.get("qa_context")
        keys = {"repository", "event", "workflow_sha", "ref", "run_id", "actor", "triggering_actor", "attempt", "account_sid"}
        if (selected.get("schema") != "costflow.qa_verification_trust_approval.v1"
                or any(selected.get(k) is not True for k in
                    ("enabled", "temporary_current_user_root_approved", "windows_rehearsal_qualified"))
                or any(selected.get(k) is not False for k in
                    ("signing_allowed", "installer_execution_allowed", "machine_trust_allowed", "trusted_publisher_allowed"))
                or selected.get("pending") != [] or type(context) is not dict or set(context) != keys
                or re.fullmatch(r"refs/tags/[A-Za-z0-9_.-]{1,100}", context.get("ref", "")) is None
                or context.get("attempt") != 1 or type(context["attempt"]) is not int
                or context.get("repository") != expected["GITHUB_REPOSITORY"]
                or context.get("event") != expected["GITHUB_EVENT_NAME"]
                or context.get("actor") != "justintanghx" or context.get("triggering_actor") != "justintanghx"
                or not gate._hex(context.get("workflow_sha"), 40)
                or re.fullmatch(r"[1-9][0-9]{0,19}", context.get("run_id", "")) is None):
            raise AcquisitionError("Exact independently approved completed QA context required")
        mapping = {"repository": "GITHUB_REPOSITORY", "event": "GITHUB_EVENT_NAME", "workflow_sha": "GITHUB_WORKFLOW_SHA",
            "ref": "GITHUB_REF", "run_id": "GITHUB_RUN_ID", "actor": "GITHUB_ACTOR", "triggering_actor": "GITHUB_TRIGGERING_ACTOR"}
        if any(context[k] != env.get(v) for k, v in mapping.items()) or context["account_sid"] != qa_trust.account_sid():
            raise AcquisitionError("Completed QA run or account substituted")
        expected["GITHUB_REF"] = context["ref"]
        expected["GITHUB_WORKFLOW_REF"] = expected["GITHUB_REPOSITORY"] + "/" + PAYLOAD_QA_WORKFLOW_PATH + "@" + context["ref"]
    if (sys.platform != "win32" or any(env.get(k) != v for k, v in expected.items())
            or re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA", "")) is None
            or env.get("GITHUB_WORKFLOW_SHA") != env.get("GITHUB_SHA")):
        raise AcquisitionError("One exact registered Signing QA branch manual attempt required")


def acquire_payload_qa_inputs(binding: dict, source: dict, staging: Path, batch_started_utc: str,
                              *, environ=None, transport=None, current_input=None, completed_package=False) -> dict:
    """Signing-hosted exact existing inputs only, with separate read credentials.

    This is not signing authority. The first job clock includes setup and all
    transfers. It never impersonates the CostFlow repository environment.
    """
    owned, directory, identity, retries = {}, None, None, []
    stage = "hosted-token-preflight"
    try:
        env = os.environ if environ is None else environ
        if completed_package:
            payload_qa_host(source, env, True)
        else:
            payload_qa_host(source, env)
        if completed_package and current_input is None:
            raise AcquisitionError("Completed QA requires current-source inputs")
        if current_input is not None and (current_input["input"]["controller_source"] != source
                or current_input["input"]["binding"] != binding):
            raise AcquisitionError("Current-source input substituted")
        if any("PFX" in name.upper() or name.upper().startswith("SIGNING_") for name in env):
            raise AcquisitionError("Functional QA must not receive signing configuration")
        _source_check(source, "source-before")
        scratch_value = env.get("RUNNER_TEMP", "")
        scratch, target = Path(scratch_value).absolute(), Path(staging).absolute()
        if (not scratch_value or not Path(scratch_value).is_absolute() or scratch_value.startswith("\\\\")
                or str(staging).startswith("\\\\") or ".." in target.parts or target == scratch
                or not target.is_relative_to(scratch) or target.exists()
                or any(p.is_symlink() or p.is_junction() for p in (target, *target.parents))):
            raise AcquisitionError("Fresh literal runner-temp input directory required")
        artifact = binding["artifact"]
        if (binding["repository"] != "justintanghx/CostFlow-Signing" or binding["run_attempt"] != 1
                or current_input is None and (binding["run_id"] != 37449626136 or artifact["artifact_id"] != 11406935685)):
            raise AcquisitionError("Exact already-signed artifact binding required")
        start = datetime.datetime.fromisoformat(batch_started_utc.replace("Z", "+00:00"))
        now = datetime.datetime.now(datetime.UTC)
        elapsed = (now - start).total_seconds()
        expiry = datetime.datetime.fromisoformat(artifact["expiry_utc"].replace("Z", "+00:00"))
        if start.tzinfo is None or not 0 <= elapsed < 1170 or now >= expiry:
            raise AcquisitionError("Original job budget or artifact lifetime exhausted")
        own_token, source_token = env.get("GITHUB_TOKEN"), env.get("COSTFLOW_SOURCE_READ_TOKEN")
        if not _valid_token(own_token) or not _valid_token(source_token) or own_token == source_token:
            raise AcquisitionError("Existing separate read credentials unavailable")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10", "Cache-Control": "no-cache"}
        own_headers = {**headers, "Authorization": "Bearer " + own_token}
        source_headers = {**headers, "Authorization": "Bearer " + source_token}
        deadline = time.monotonic() + min(TOTAL_TIMEOUT, 1170 - elapsed, (expiry - now).total_seconds())
        transport = HttpTransport() if transport is None else transport
        run = _json_response(transport, f"https://api.github.com/repos/justintanghx/CostFlow-Signing/actions/runs/{binding['run_id']}",
                             own_headers, deadline, stage="asset-metadata", retries=retries)
        if (type(run.get("id")) is not int or type(run.get("run_attempt")) is not int
                or run.get("id") != binding["run_id"] or run.get("run_attempt") != 1
                or run.get("head_sha") != binding["signing_commit"] or run.get("conclusion") != "success"):
            raise AcquisitionError("Already-signed run provenance drift", kind="metadata-identity")
        if current_input is not None and (run.get("status") != "completed" or run.get("event") != "workflow_dispatch"
                or run.get("path") != ".github/workflows/cloud-signing-fixed.yml"
                or run.get("head_branch") != binding["signing_tag"]
                or run.get("repository", {}).get("full_name") != binding["repository"]
                or run.get("head_repository", {}).get("full_name") != binding["repository"]
                or run.get("actor", {}).get("login") != "justintanghx"
                or run.get("triggering_actor", {}).get("login") != "justintanghx"):
            raise AcquisitionError("Accepted fixed signing run owner/source differs", kind="metadata-identity")
        meta = _json_response(transport, f"https://api.github.com/repos/justintanghx/CostFlow-Signing/actions/artifacts/{artifact['artifact_id']}",
                              own_headers, deadline, stage="asset-metadata", retries=retries)
        workflow = meta.get("workflow_run", {})
        if (meta.get("id") != artifact["artifact_id"] or type(meta.get("id")) is not int
                or meta.get("name") != artifact["artifact_name"] or meta.get("expired") is not False
                or meta.get("expires_at") != artifact["expiry_utc"] or type(workflow) is not dict
                or type(workflow.get("id")) is not int or workflow.get("id") != binding["run_id"]
                or workflow.get("head_sha") != binding["signing_commit"]):
            raise AcquisitionError("Already-signed artifact provenance drift", kind="metadata-identity")
        rows = [known_asset(598034903), known_asset(598034912)]
        release = _json_response(transport, f"{API_ROOT}/399073136", source_headers, deadline, stage="release-metadata", retries=retries)
        for row in rows:
            _validate_release_metadata(release, row)
            _validate_asset_metadata(_json_response(transport, f"{API_ROOT}/assets/{row['asset_id']}", source_headers,
                                     deadline, stage="asset-metadata", retries=retries), row)
        _tag_commit(transport, rows[0], source_headers, deadline, retries)
        stage = "fresh-staging"
        directory, identity = _fresh_staging(staging)
        outer = {"asset_id": artifact["artifact_id"], "name": "signed-outer.zip", "bytes": artifact["archive_bytes"],
                 "sha256": artifact["verified_download_sha256"]}
        _download(transport, outer, {**own_headers, "Accept": "application/octet-stream"}, directory, identity,
                  owned, deadline, retries, signing_artifact=True,
                  signing_artifact_id=artifact["artifact_id"] if current_input is not None else 11406935685)
        for row in rows:
            _download(transport, row, {**source_headers, "Accept": "application/octet-stream"}, directory, identity, owned, deadline, retries)
        _source_check(source, "source-after")
        _check_staging(directory, identity)
        if datetime.datetime.now(datetime.UTC) >= expiry:
            raise AcquisitionError("Signed artifact expired during acquisition")
        if any(_is_link(p) or _identity(p) != ident for p, ident in owned.items()):
            raise AcquisitionError("Downloaded input identity changed", kind="identity")
        return {"prepared": True, "inputs_downloaded": True, "binary_hash_verified": True,
                "downloaded_bytes": outer["bytes"] + sum(r["bytes"] for r in rows),
                "credential_persisted": False, "binary_evidence_uploaded": False,
                "signing_performed": False, "qualified": False, "release_qualified": False,
                "native_trust_qualified": False, "consumer_qualified": False}
    except Exception as caught:
        error = _at_stage(caught, stage)
        ok = True
        if directory is not None:
            try:
                _check_staging(directory, identity)
                for path, file_identity in owned.items():
                    if _is_link(path) or _identity(path) != file_identity:
                        ok = False
                    else:
                        path.unlink()
                directory.rmdir()
            except Exception:
                ok = False
        error.cleanup = "not-created" if directory is None else "removed" if ok else "review-required"
        raise error from None


def _is_link(path: Path) -> bool:
    return (path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400))


def _fresh_staging(path: Path) -> tuple[Path, tuple]:
    path = Path(path).absolute()
    if ".." in path.parts or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", path.name) is None:
        raise AcquisitionError("Invalid fresh staging path")
    for parent in path.parents:
        if not parent.is_dir() or _is_link(parent):
            raise AcquisitionError("Staging ancestor is unavailable or linked")
    # Never reuse or erase an existing directory (including empty directories).
    path.mkdir(mode=0o700)
    try:
        return path, _identity(path)
    except Exception:
        failure = AcquisitionError("Fresh staging creation identity unavailable", kind="identity",
                                   stage="fresh-staging")
        failure.cleanup = "review-required"
        raise failure from None


def _identity(path: Path) -> tuple:
    info = path.lstat()
    return info.st_dev, info.st_ino


def _check_staging(path: Path, identity: tuple):
    if not path.is_dir() or _is_link(path) or _identity(path) != identity:
        raise AcquisitionError("Fresh staging identity changed", kind="identity")


def _download(transport, row: dict, headers: dict, staging: Path, identity: tuple,
              owned: dict, deadline: float, retries, *, signing_artifact=False, signing_artifact_id=11406935685) -> dict:
    if (type(signing_artifact) is not bool or signing_artifact and
            (type(signing_artifact_id) is not int or signing_artifact_id <= 0 or row.get("asset_id") != signing_artifact_id)):
        raise AcquisitionError("Exact artifact download route required")
    stage = "binary-api-get"
    url = (f"https://api.github.com/repos/justintanghx/CostFlow-Signing/actions/artifacts/{row['asset_id']}/zip"
           if signing_artifact else f"{API_ROOT}/assets/{row['asset_id']}")
    response, attempt = _open(transport, url, headers, deadline,
                              stage=stage, retries=retries)
    failure = None
    try:
        if response.status == 302:
            stage = "binary-redirect-validation"
            location = (_validate_artifact_redirect(response.headers.get("Location")) if signing_artifact
                        else _validate_redirect(response.headers.get("Location")))
            if not _close(response):
                failure = AcquisitionError("Acquisition response close unavailable", kind="response-close",
                                           stage=stage, attempt=attempt)
                failure.response_close_request = "review-required"
                raise failure
            # A separate request, with no credentials/cookies/API headers forwarded.
            stage = "binary-redirect-get"
            response, attempt = _open(transport, location, {"Accept": "application/octet-stream"},
                                      deadline, stage=stage, retries=retries)
        if response.status != 200:
            raise AcquisitionError("Release binary unavailable", kind="http", http_status=response.status)
        stage = "binary-headers"
        length = response.headers.get("Content-Length")
        if length is not None and length != str(row["bytes"]):
            raise AcquisitionError("Release binary length differs", kind="length")
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise AcquisitionError("Encoded binary response refused")
        stage = "binary-staging"
        _check_staging(staging, identity)
        partial = staging / (row["name"] + ".partial")
        target = staging / row["name"]
        digest = hashlib.sha256()
        size = 0
        with partial.open("xb") as stream:
            opened = os.fstat(stream.fileno())
            owned[partial] = (opened.st_dev, opened.st_ino)
            stage = "binary-body"
            while True:
                _remaining(deadline)
                chunk = _read(response, min(READ_BYTES, row["bytes"] + 1 - size), deadline)
                if not chunk:
                    break
                size += len(chunk)
                if size > row["bytes"]:
                    raise AcquisitionError("Release binary exceeds frozen length", kind="length")
                stream.write(chunk)
                digest.update(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        stage = "binary-verification"
        if size != row["bytes"]:
            raise AcquisitionError("Release binary length differs", kind="length")
        if digest.hexdigest() != row["sha256"]:
            raise AcquisitionError("Release binary identity differs", kind="hash")
        stage = "binary-publication"
        _check_staging(staging, identity)
        if _is_link(partial) or _identity(partial) != owned[partial]:
            raise AcquisitionError("Partial download identity changed", kind="identity")
        # Hard link publication is atomic and never overwrites an existing target.
        # Both paths are in this task-owned directory on the same filesystem.
        original_identity = owned[partial]
        os.link(partial, target, follow_symlinks=False)
        # Never bless a concurrently substituted target as one of our files.
        owned[target] = original_identity
        if _is_link(target) or _identity(target) != original_identity:
            raise AcquisitionError("Published download identity changed", kind="identity")
        if _is_link(partial) or _identity(partial) != original_identity:
            raise AcquisitionError("Partial download identity changed", kind="identity")
        partial.unlink()
        owned.pop(partial)
        if _is_link(target) or _identity(target) != original_identity:
            raise AcquisitionError("Published download identity changed", kind="identity")
        return {**row, "verified": True}
    except Exception as error:
        failure = _at_stage(error, stage)
        if failure.attempt is None:
            failure.attempt = attempt
        raise failure from None
    finally:
        closed = _close(response)
        if failure is not None:
            if not closed or failure.response_close_request == "review-required":
                failure.response_close_request = "review-required"
            else:
                failure.response_close_request = "requested"
        elif not closed:
            failure = AcquisitionError("Acquisition response close unavailable", kind="response-close",
                                       stage="binary-response-close", attempt=attempt)
            failure.response_close_request = "review-required"
            raise failure


def acquire_assets(manifest: dict, staging: Path, *, environ=None, transport=None) -> dict:
    """Apply only inside the frozen hosted job; diagnostics exclude request text.

    Network deadline is 600 seconds; every open/read has an outer wall timeout
    of at most 30 seconds and the remaining deadline. Completed transient GET
    opens may retry twice with bounded backoff inside that same deadline.
    Body reads, abandoned wall timeouts, policy and identity failures never retry.
    Cleanup removes only files created here whose filesystem identities match.
    """
    owned = {}
    directory = None
    identity = None
    stage = "manifest-plan"
    asset_id = None
    retries = []
    try:
        plan = plan_assets(manifest)
        if not plan["ready"]:
            raise AcquisitionError("Acquisition manifest is preparation only", stage=stage)
        stage = "hosted-token-preflight"
        token = _hosted_token(manifest, os.environ if environ is None else environ)
        stage = "fresh-staging"
        directory, identity = _fresh_staging(staging)
        stage = "transport-initialization"
        transport = HttpTransport() if transport is None else transport
        deadline = time.monotonic() + TOTAL_TIMEOUT
        metadata_headers = {"Accept": "application/vnd.github+json",
                            "Authorization": "Bearer " + token,
                            "X-GitHub-Api-Version": "2026-03-10"}
        releases = {}
        # Freeze/read back all provenance before the first binary transfer.
        for row in plan["assets"]:
            asset_id = row["asset_id"]
            release_id = row["release_id"]
            if release_id not in releases:
                releases[release_id] = _json_response(
                    transport, f"{API_ROOT}/{release_id}", metadata_headers, deadline,
                    stage="release-metadata", retries=retries)
            stage = "release-metadata-validation"
            release = releases[release_id]
            _validate_release_metadata(release, row)
            asset = _json_response(transport, f"{API_ROOT}/assets/{row['asset_id']}",
                                   metadata_headers, deadline, stage="asset-metadata", retries=retries)
            stage = "asset-metadata-validation"
            _validate_asset_metadata(asset, row)
        binary_headers = {**metadata_headers, "Accept": "application/octet-stream"}
        acquired = []
        for row in plan["assets"]:
            asset_id = row["asset_id"]
            acquired.append({**_download(transport, row, binary_headers, directory, identity, owned,
                                        deadline, retries),
                             "release_draft": releases[row["release_id"]]["draft"],
                             "release_immutable": releases[row["release_id"]]["immutable"]})
        asset_id = None
        _source_check(plan["source"], "source-after")
        stage = "staging-readback"
        _check_staging(directory, identity)
        for path, file_identity in owned.items():
            if _is_link(path) or _identity(path) != file_identity:
                raise AcquisitionError("Published download identity changed", kind="identity")
        return {"schema": RECEIPT_SCHEMA, "repository": REPOSITORY,
                "source": plan["source"], "assets": acquired, "total_bytes": plan["total_bytes"],
                "network_executed": True, "native_trust_qualified": False,
                "get_retries": retries,
                "credential_persisted": False, "binary_evidence_uploaded": False}
    except Exception as caught:
        error = _at_stage(caught, stage)
        error.asset_id = asset_id
        # Never propagate transport text, JSON body, signed Location, or a token.
        cleanup_ok = error.cleanup != "review-required"
        if directory is not None:
            try:
                _check_staging(directory, identity)
                for path, file_identity in owned.items():
                    if not _is_link(path) and _identity(path) == file_identity:
                        path.unlink()
                    else:
                        cleanup_ok = False
                directory.rmdir()
            except Exception:
                cleanup_ok = False
        message = ("Release acquisition failed; staging not created" if directory is None and cleanup_ok
                   else "Release acquisition failed; owned staging removed" if cleanup_ok
                   else "Release acquisition failed; staging cleanup requires review")
        # Preserve the first failure even if cleanup independently needs review.
        failure = AcquisitionError(message, kind=error.kind, stage=error.stage,
                                   http_status=error.http_status, attempt=error.attempt)
        failure.asset_id = error.asset_id
        failure.response_close_request = error.response_close_request
        failure.cleanup = (error.cleanup if directory is None else
                           "removed" if cleanup_ok else "review-required")
        if directory is None and error.kind == "policy":
            # Retain the fixed preparation-only message for existing callers.
            failure = error
        raise failure from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--payload-qa", action="store_true", help="Exact existing Signing artifact and CostFlow 2.4.6 inputs only")
    parser.add_argument("--current-source", action="store_true", help="Disabled preparation for an independently hash-bound current signed input")
    parser.add_argument("--completed-package-qa", action="store_true", help="Independently approved tag/SID host for completed-package QA")
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--expected-application-commit")
    parser.add_argument("--expected-application-tree")
    parser.add_argument("--expected-application-version")
    parser.add_argument("--batch-started-utc")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--metadata-only", action="store_true", help="Read published immutable metadata only; no binary downloads")
    parser.add_argument("--metadata-use-existing-token", action="store_true", help="Use existing GH_TOKEN only for fixed metadata GETs")
    args = parser.parse_args(argv)
    stage = "manifest-file"
    try:
        if (re.fullmatch(r"[0-9a-f]{64}", args.manifest_sha256) is None
                or args.manifest.is_symlink() or not args.manifest.is_file()
                or args.manifest.stat().st_size > 64 * 1024):
            raise AcquisitionError("Exact acquisition manifest required")
        payload = args.manifest.read_bytes()
        if hashlib.sha256(payload).hexdigest() != args.manifest_sha256:
            raise AcquisitionError("Frozen acquisition manifest changed", kind="hash")
        if args.completed_package_qa and not args.current_source:
            raise AcquisitionError("Completed QA requires exclusive current-source acquisition")
        stage = "manifest-decode"
        manifest = json.loads(payload)
        stage = "manifest-plan"
        if args.payload_qa or args.current_source:
            try:
                from scripts import cloud_windows_acceptance as qa
            except ImportError:
                import cloud_windows_acceptance as qa

            if (args.payload_qa and args.current_source or args.metadata_only or args.metadata_use_existing_token
                    or any(re.fullmatch(r"[0-9a-f]{40}", item or "") is None for item in (args.source_commit, args.source_tree))):
                raise AcquisitionError("Exact QA controls source and isolated read mode required")
            source = {"commit": args.source_commit, "tree": args.source_tree}
            current_input = None
            if args.current_source:
                current_input = qa.current_source_payload_input(args.manifest, args.manifest_sha256, source,
                    {"commit": args.expected_application_commit, "tree": args.expected_application_tree,
                     "release_version": args.expected_application_version})
                binding = current_input["input"]["binding"]
            else:
                if any(value is not None for value in (args.expected_application_commit, args.expected_application_tree,
                                                      args.expected_application_version)):
                    raise AcquisitionError("Expected application pins require current-source mode")
                binding = qa.payload_qa_binding(args.manifest, args.manifest_sha256)
            _source_check(source, "source-before")
            if args.apply:
                if args.output is None or args.batch_started_utc is None:
                    raise AcquisitionError("Fresh QA output and original job clock required")
                result = acquire_payload_qa_inputs(binding, source, args.output, args.batch_started_utc,
                                                  current_input=current_input, completed_package=args.completed_package_qa)
            else:
                result = {"prepared": True, "network_executed": False, "signing_performed": False,
                          "execution_ready": False, "qualified": False, "release_qualified": False,
                          "native_trust_qualified": False, "consumer_qualified": False, "wrapper_signed": False,
                          "required_host_repository": binding["repository"], "source": source, "controller_source": source,
                          "application_source": binding["source"]}
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.metadata_use_existing_token and not args.metadata_only:
            raise AcquisitionError("Existing metadata token requires metadata-only mode")
        if args.metadata_only and args.output is not None:
            raise AcquisitionError("Metadata observation has no staging output")
        if args.apply and args.output is None:
            raise AcquisitionError("Fresh acquisition output required")
        if args.apply:
            result = acquire_assets(manifest, args.output)
        elif args.metadata_only:
            result = inspect_metadata(manifest, use_existing_token=args.metadata_use_existing_token)
        else:
            stage = "manifest-plan"
            result = plan_assets(manifest)
            _source_check(result["source"], "source-before")
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as error:
        print(json.dumps(_at_stage(error, stage).diagnostic(), sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
