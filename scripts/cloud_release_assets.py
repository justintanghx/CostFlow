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
import hashlib
import json
import os
import re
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
API_ROOT = f"https://api.github.com/repos/{REPOSITORY}/releases"
REDIRECT_HOST = "release-assets.githubusercontent.com"
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_METADATA_BYTES = 256 * 1024
MAX_ASSETS = 8
READ_BYTES = 1024 * 1024
SOCKET_TIMEOUT = 30
TOTAL_TIMEOUT = 600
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpTransport:
    """TLS defaults and existing environment proxy; automatic redirects disabled."""

    def __init__(self):
        self._opener = urllib.request.build_opener(_NoRedirect())

    def open(self, url: str, headers: dict, timeout: float):
        try:
            return self._opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)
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


def _hosted_token(manifest: dict, environ) -> str:
    expected = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPOSITORY,
                "GITHUB_RUN_ATTEMPT": "1", "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": "Windows", "FROZEN_SOURCE_SHA": manifest["source"]["commit"],
                "FROZEN_SOURCE_TREE": manifest["source"]["tree"]}
    if sys.platform != "win32" or any(environ.get(key) != value for key, value in expected.items()):
        raise AcquisitionError("Fresh same-repository hosted Windows attempt required")
    cloud_dev.check_source(manifest["source"]["commit"], manifest["source"]["tree"], "1")
    # Deliberately accessed only after all plan/runner checks, and never returned.
    token = environ.get("GITHUB_TOKEN")
    if (not isinstance(token, str) or not token or len(token) > 4096
            or not token.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in token)):
        raise AcquisitionError("Ephemeral workflow token unavailable")
    return token


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise AcquisitionError("Acquisition deadline exceeded")
    return min(SOCKET_TIMEOUT, remaining)


def _close(response):
    """Closing must not wait on a socket reader's lock in the calling thread."""
    def close_worker():
        try:
            response.close()
        except BaseException:
            # A transport exception may contain a token or a signed URL.
            pass

    threading.Thread(target=close_worker, daemon=True).start()


def _bounded_io(operation, deadline: float, *, abort=None, close_late_result=False):
    """Enforce wall time even when headers/chunk framing defeat socket idle time.

    Only HTTP responses or bytes cross this boundary; the daemon never writes
    files. On timeout the CLI raises and exits, so any residual socket worker is
    terminated with the process. No worker logs exceptions or request details.
    """
    wait_seconds = _remaining(deadline)
    ready = threading.Event()
    cancelled = threading.Event()
    result = []

    def io_worker():
        try:
            value = operation(wait_seconds)
        except BaseException:
            result.append((False, None))
        else:
            result.append((True, value))
        finally:
            ready.set()
        if cancelled.is_set() and close_late_result and result[0][0]:
            _close(result[0][1])

    threading.Thread(target=io_worker, daemon=True).start()
    if not ready.wait(wait_seconds):
        cancelled.set()
        if abort is not None:
            _close(abort)
        # Completion can race the timeout before the worker sees cancellation.
        if ready.is_set() and close_late_result and result and result[0][0]:
            _close(result[0][1])
        raise AcquisitionError("Acquisition I/O wall timeout")
    if not result[0][0]:
        raise AcquisitionError("Acquisition transport failed")
    return result[0][1]


def _open(transport, url: str, headers: dict, deadline: float):
    return _bounded_io(lambda timeout: transport.open(url, headers, timeout), deadline,
                       close_late_result=True)


def _read(response, count: int, deadline: float) -> bytes:
    # Prefer short reads; the outer wall timeout also bounds chunk framing and
    # headers that can perform multiple underlying reads despite read1().
    reader = getattr(response, "read1", response.read)
    value = _bounded_io(lambda timeout: reader(count), deadline, abort=response)
    if not isinstance(value, bytes) or len(value) > count:
        raise AcquisitionError("Invalid bounded transport response")
    return value


def _json_response(transport, url: str, headers: dict, deadline: float) -> dict:
    response = _open(transport, url, headers, deadline)
    try:
        if response.status != 200:
            raise AcquisitionError("Release metadata unavailable")
        data = bytearray()
        while True:
            _remaining(deadline)
            chunk = _read(response, min(READ_BYTES, MAX_METADATA_BYTES + 1 - len(data)), deadline)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_METADATA_BYTES:
                raise AcquisitionError("Release metadata exceeds limit")
        value = json.loads(data)
        if not isinstance(value, dict):
            raise AcquisitionError("Invalid release metadata")
        return value
    finally:
        _close(response)


def _validate_asset_metadata(value: dict, row: dict):
    fields = {"id": row["asset_id"], "name": row["name"], "size": row["bytes"],
              "digest": "sha256:" + row["sha256"], "state": "uploaded",
              "url": f"{API_ROOT}/assets/{row['asset_id']}"}
    if (not isinstance(value, dict) or any(value.get(key) != item for key, item in fields.items())
            or type(value.get("id")) is not int or type(value.get("size")) is not int):
        raise AcquisitionError("Release asset metadata drift")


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
    return path, _identity(path)


def _identity(path: Path) -> tuple:
    info = path.lstat()
    return info.st_dev, info.st_ino


def _check_staging(path: Path, identity: tuple):
    if not path.is_dir() or _is_link(path) or _identity(path) != identity:
        raise AcquisitionError("Fresh staging identity changed")


def _download(transport, row: dict, headers: dict, staging: Path, identity: tuple,
              owned: dict, deadline: float) -> dict:
    response = _open(transport, f"{API_ROOT}/assets/{row['asset_id']}", headers, deadline)
    try:
        if response.status == 302:
            location = _validate_redirect(response.headers.get("Location"))
            _close(response)
            # A separate request, with no credentials/cookies/API headers forwarded.
            response = _open(transport, location, {"Accept": "application/octet-stream"}, deadline)
        if response.status != 200:
            raise AcquisitionError("Release binary unavailable")
        length = response.headers.get("Content-Length")
        if length is not None and length != str(row["bytes"]):
            raise AcquisitionError("Release binary length differs")
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise AcquisitionError("Encoded binary response refused")
        _check_staging(staging, identity)
        partial = staging / (row["name"] + ".partial")
        target = staging / row["name"]
        digest = hashlib.sha256()
        size = 0
        with partial.open("xb") as stream:
            opened = os.fstat(stream.fileno())
            owned[partial] = (opened.st_dev, opened.st_ino)
            while True:
                _remaining(deadline)
                chunk = _read(response, min(READ_BYTES, row["bytes"] + 1 - size), deadline)
                if not chunk:
                    break
                size += len(chunk)
                if size > row["bytes"]:
                    raise AcquisitionError("Release binary exceeds frozen length")
                stream.write(chunk)
                digest.update(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        if size != row["bytes"] or digest.hexdigest() != row["sha256"]:
            raise AcquisitionError("Release binary identity differs")
        _check_staging(staging, identity)
        if _is_link(partial) or _identity(partial) != owned[partial]:
            raise AcquisitionError("Partial download identity changed")
        # Hard link publication is atomic and never overwrites an existing target.
        # Both paths are in this task-owned directory on the same filesystem.
        original_identity = owned[partial]
        os.link(partial, target, follow_symlinks=False)
        # Never bless a concurrently substituted target as one of our files.
        owned[target] = original_identity
        if _is_link(target) or _identity(target) != original_identity:
            raise AcquisitionError("Published download identity changed")
        if _is_link(partial) or _identity(partial) != original_identity:
            raise AcquisitionError("Partial download identity changed")
        partial.unlink()
        owned.pop(partial)
        if _is_link(target) or _identity(target) != original_identity:
            raise AcquisitionError("Published download identity changed")
        return {**row, "verified": True}
    finally:
        _close(response)


def acquire_assets(manifest: dict, staging: Path, *, environ=None, transport=None) -> dict:
    """Apply only inside the frozen hosted job; failures emit constant messages.

    Network deadline is 600 seconds; every open/read has an outer wall timeout
    of at most 30 seconds and the remaining deadline. No retries.
    Cleanup removes only files created here whose filesystem identities match.
    """
    plan = plan_assets(manifest)
    if not plan["ready"]:
        raise AcquisitionError("Acquisition manifest is preparation only")
    token = _hosted_token(manifest, os.environ if environ is None else environ)
    owned = {}
    directory = None
    identity = None
    try:
        directory, identity = _fresh_staging(staging)
        transport = HttpTransport() if transport is None else transport
        deadline = time.monotonic() + TOTAL_TIMEOUT
        metadata_headers = {"Accept": "application/vnd.github+json",
                            "Authorization": "Bearer " + token,
                            "X-GitHub-Api-Version": "2026-03-10"}
        releases = {}
        # Freeze/read back all provenance before the first binary transfer.
        for row in plan["assets"]:
            release_id = row["release_id"]
            if release_id not in releases:
                releases[release_id] = _json_response(
                    transport, f"{API_ROOT}/{release_id}", metadata_headers, deadline)
            release = releases[release_id]
            if (release.get("id") != release_id or type(release.get("id")) is not int
                    or release.get("tag_name") != row["tag"]
                    or release.get("target_commitish") != row["source_sha"]
                    or not isinstance(release.get("assets"), list)):
                raise AcquisitionError("Release source provenance drift")
            if any(release.get(key) is not value for key, value in RELEASE_STATES[release_id].items()):
                raise AcquisitionError("Frozen release publication state changed")
            members = [item for item in release["assets"]
                       if isinstance(item, dict) and item.get("id") == row["asset_id"]]
            if len(members) != 1:
                raise AcquisitionError("Frozen asset is not a unique release member")
            _validate_asset_metadata(members[0], row)
            asset = _json_response(transport, f"{API_ROOT}/assets/{row['asset_id']}",
                                   metadata_headers, deadline)
            _validate_asset_metadata(asset, row)
        binary_headers = {**metadata_headers, "Accept": "application/octet-stream"}
        acquired = [{**_download(transport, row, binary_headers, directory, identity, owned, deadline),
                     "release_draft": releases[row["release_id"]]["draft"],
                     "release_immutable": releases[row["release_id"]]["immutable"]}
                    for row in plan["assets"]]
        cloud_dev.check_source(plan["source"]["commit"], plan["source"]["tree"], "1")
        _check_staging(directory, identity)
        for path, file_identity in owned.items():
            if _is_link(path) or _identity(path) != file_identity:
                raise AcquisitionError("Published download identity changed")
        return {"schema": RECEIPT_SCHEMA, "repository": REPOSITORY,
                "source": plan["source"], "assets": acquired, "total_bytes": plan["total_bytes"],
                "network_executed": True, "native_trust_qualified": False,
                "credential_persisted": False, "binary_evidence_uploaded": False}
    except Exception:
        # Never propagate transport text, JSON body, signed Location, or a token.
        cleanup_ok = True
        if directory is not None:
            try:
                _check_staging(directory, identity)
                for path, file_identity in owned.items():
                    if not _is_link(path) and _identity(path) == file_identity:
                        path.unlink()
                    else:
                        cleanup_ok = False
                directory.rmdir()
            except OSError:
                cleanup_ok = False
            except AcquisitionError:
                cleanup_ok = False
        message = ("Release acquisition failed; owned staging removed" if cleanup_ok
                   else "Release acquisition failed; staging cleanup requires review")
        raise AcquisitionError(message) from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if (re.fullmatch(r"[0-9a-f]{64}", args.manifest_sha256) is None
                or args.manifest.is_symlink() or not args.manifest.is_file()
                or args.manifest.stat().st_size > 64 * 1024):
            raise AcquisitionError("Exact acquisition manifest required")
        payload = args.manifest.read_bytes()
        if hashlib.sha256(payload).hexdigest() != args.manifest_sha256:
            raise AcquisitionError("Frozen acquisition manifest changed")
        manifest = json.loads(payload)
        if args.apply and args.output is None:
            raise AcquisitionError("Fresh acquisition output required")
        if args.apply:
            result = acquire_assets(manifest, args.output)
        else:
            result = plan_assets(manifest)
            cloud_dev.check_source(result["source"]["commit"], result["source"]["tree"], "1")
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception:
        print("Frozen release asset preparation/acquisition failed", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
