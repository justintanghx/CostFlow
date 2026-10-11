"""Fixed same-repository release inputs; unbound IDs fail before token/network use."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

REPOSITORY = "justintanghx/CostFlow"
API = "https://api.github.com/repos/" + REPOSITORY
BINDING_NAME = "retained-original-release.disabled.json"
EXPECTED = [
    {"role": "product", "name": "costflow-unsigned-package-38016567437-attempt1.zip", "bytes": 209733641,
     "sha256": "aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a"},
    {"role": "receipt", "name": "costflow-unsigned-package-readback-38016567437-attempt1.zip", "bytes": 1003,
     "sha256": "19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84"}]
FLAGS = dict(ready=False, enabled=False, execution_authorized=False, signing_allowed=False,
             signing_performed=False, private_key_used=False, installer_executed=False,
             windows_qualified=False, full_signing_chain_qualified=False, promotion_allowed=False)
JSON_CAP = 65536


class DownloadError(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise DownloadError("RETAINED_DOWNLOAD_" + code)


def budget(deadline):
    remaining = deadline - time.monotonic()
    require(remaining > 0, "DEADLINE")
    return min(10, remaining)


def no_links(path):
    require(path.is_absolute() and ".." not in path.parts
            and not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)), "PATH")


def unique_pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "JSON_DUPLICATE")
        result[key] = value
    return result


def binding(value):
    require(isinstance(value, dict) and set(value) == {"schema", "repository", "release_id", "tag_name", "target_commit", "assets"}
            and value["schema"] == "costflow.retained_original_release_binding.v1"
            and value["repository"] == REPOSITORY, "BINDING_SCHEMA")
    rows = value["assets"]
    require(isinstance(rows, list) and len(rows) == 2, "BINDING_ASSETS")
    for row, expected in zip(rows, EXPECTED, strict=True):
        require(isinstance(row, dict) and set(row) == {*expected, "asset_id"}
                and {key: row[key] for key in expected} == expected, "BINDING_ASSETS")
    require(all(value.get(key) is not None for key in ("release_id", "tag_name", "target_commit"))
            and all(row["asset_id"] is not None for row in rows), "BINDING_PENDING")
    require(type(value["release_id"]) is int and value["release_id"] > 0
            and all(type(row["asset_id"]) is int and row["asset_id"] > 0 for row in rows)
            and len({row["asset_id"] for row in rows}) == 2, "BINDING_IDS")
    require(isinstance(value["tag_name"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", value["tag_name"])
            and ".." not in value["tag_name"] and "//" not in value["tag_name"]
            and isinstance(value["target_commit"], str) and re.fullmatch("[0-9a-f]{40}", value["target_commit"]), "BINDING_TAG")
    return value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def opened(opener, request, deadline, *, redirect=False):
    try:
        return opener.open(request, timeout=budget(deadline))
    except DownloadError:
        raise
    except urllib.error.HTTPError as error:
        if redirect and error.code == 302:
            return error
        error.close()
        raise DownloadError("RETAINED_DOWNLOAD_HTTP_STATUS") from None
    except Exception:
        raise DownloadError("RETAINED_DOWNLOAD_NETWORK") from None


def read_chunk(incoming, amount, deadline):
    budget(deadline)
    try:
        raw = incoming.read(amount)
    except Exception:
        raise DownloadError("RETAINED_DOWNLOAD_NETWORK") from None
    budget(deadline)
    return raw


def metadata(opener, path, headers, deadline):
    with opened(opener, urllib.request.Request(API + path, headers=headers), deadline) as response:
        require(response.status == 200 and response.headers.get("Content-Encoding", "identity") == "identity", "METADATA_STATUS")
        raw = read_chunk(response, JSON_CAP + 1, deadline)
        require(len(raw) <= JSON_CAP, "METADATA_CAP")
        try:
            value = json.loads(raw, object_pairs_hook=unique_pairs)
        except DownloadError:
            raise
        except Exception:
            raise DownloadError("RETAINED_DOWNLOAD_METADATA_JSON") from None
        require(isinstance(value, dict), "METADATA_JSON")
        return value


def release_snapshot(opener, value, headers, deadline):
    release = metadata(opener, "/releases/" + str(value["release_id"]), headers, deadline)
    require(type(release.get("id")) is int and release["id"] == value["release_id"]
            and release.get("url") == API + "/releases/" + str(value["release_id"])
            and release.get("draft") is False and release.get("prerelease") is True
            and release.get("tag_name") == value["tag_name"], "RELEASE_IDENTITY")
    assets = release.get("assets")
    require(isinstance(assets, list) and len(assets) == 2
            and all(isinstance(row, dict) and type(row.get("id")) is int for row in assets)
            and {row["id"] for row in assets} == {row["asset_id"] for row in value["assets"]}, "RELEASE_MEMBERSHIP")
    snapshot = []
    for expected in value["assets"]:
        row = next(row for row in assets if row["id"] == expected["asset_id"])
        require(row.get("url") == API + "/releases/assets/" + str(expected["asset_id"])
                and row.get("name") == expected["name"] and type(row.get("size")) is int
                and row["size"] == expected["bytes"] and row.get("state") == "uploaded"
                and row.get("digest") in (None, "sha256:" + expected["sha256"]), "ASSET_IDENTITY")
        snapshot.append({key: row.get(key) for key in ("id", "name", "size", "state", "digest", "created_at", "updated_at")})
    tag = metadata(opener, "/git/ref/tags/" + urllib.parse.quote(value["tag_name"], safe=""), headers, deadline)
    require(tag.get("ref") == "refs/tags/" + value["tag_name"], "TAG_IDENTITY")
    obj = tag.get("object", {})
    if obj.get("type") == "tag":
        require(isinstance(obj.get("sha"), str) and re.fullmatch("[0-9a-f]{40}", obj["sha"]), "TAG_IDENTITY")
        annotated = metadata(opener, "/git/tags/" + obj["sha"], headers, deadline)
        require(annotated.get("sha") == obj["sha"], "TAG_IDENTITY")
        obj = annotated.get("object", {})
    require(obj.get("type") == "commit" and obj.get("sha") == value["target_commit"], "TAG_TARGET")
    return {"assets": snapshot, "tag_object": tag["object"], "release_updated_at": release.get("updated_at")}


def asset(opener, expected, headers, path, deadline, owned, *, precreated=False):
    request = urllib.request.Request(API + "/releases/assets/" + str(expected["asset_id"]),
                                    headers={**headers, "Accept": "application/octet-stream"})
    response = opened(opener, request, deadline, redirect=True)
    if response.status == 302 or getattr(response, "code", None) == 302:
        location = response.headers.get("Location", "")
        response.close()
        try:
            parsed = urllib.parse.urlsplit(location)
            safe = (parsed.scheme == "https" and parsed.hostname == "release-assets.githubusercontent.com"
                    and parsed.username is None and parsed.password is None and parsed.port in (None, 443)
                    and not parsed.fragment)
        except ValueError:
            safe = False
        require(safe, "REDIRECT_ORIGIN")
        # Exactly one storage redirect, no bearer/header forwarding, no URL in receipts.
        response = opened(opener, urllib.request.Request(location, headers={"Accept": "application/octet-stream"}), deadline)
    with response:
        require(response.status == 200 and response.headers.get("Content-Encoding", "identity") == "identity"
                and response.headers.get("Content-Type", "").split(";", 1)[0].lower() in ("application/octet-stream", "application/zip"), "ASSET_STATUS")
        length = response.headers.get("Content-Length")
        require(length is None or (length.isdecimal() and int(length) == expected["bytes"]), "ASSET_LENGTH")
        amount = 0
        digest = hashlib.sha256()
        no_links(path)
        with path.open("r+b" if precreated else "xb") as stream:
            info = os.fstat(stream.fileno())
            if precreated:
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == 0
                        and (info.st_dev, info.st_ino) == owned[path.name], "WORKER_FILE")
            owned[path.name] = (info.st_dev, info.st_ino)
            while raw := read_chunk(response, min(1048576, expected["bytes"] - amount + 1), deadline):
                amount += len(raw)
                require(amount <= expected["bytes"], "ASSET_CAP")
                digest.update(raw)
                stream.write(raw)
        require(amount == expected["bytes"] and digest.hexdigest() == expected["sha256"], "ASSET_HASH")
    budget(deadline)


def file_pin(path, deadline):
    no_links(path)
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "ORDINARY_FILE")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while raw := stream.read(1048576):
            budget(deadline)
            digest.update(raw)
    return {"bytes": info.st_size, "sha256": digest.hexdigest()}


def cleanup(stage, deadline, owned):
    # One fresh root and this fixed two-name deletion list only. No recursion.
    no_links(stage)
    allowed = {row["name"]: row["bytes"] for row in EXPECTED}
    paths = list(stage.iterdir())
    require(len(paths) <= 2 and {path.name for path in paths} <= set(allowed)
            and {path.name for path in paths} <= set(owned), "CLEANUP_UNKNOWN")
    frozen = []
    for path in paths:
        budget(deadline)
        no_links(path)
        info = path.stat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= allowed[path.name]
                and (info.st_dev, info.st_ino) == owned[path.name], "CLEANUP_FILE")
        frozen.append((path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
    for path, device, inode, size, modified in frozen:
        budget(deadline)
        no_links(path)
        info = path.stat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) == (device, inode, size, modified), "CLEANUP_DRIFT")
    for path, *_ in frozen:
        budget(deadline)
        path.unlink()
    stage.rmdir()


def download(value, temp, token, deadline, cleanup_deadline, report, *, opener=None, prepared=None):
    binding(value)  # No network, token headers or temp-root writes for pending IDs.
    no_links(temp)
    target = temp / "costflow-retained-originals"
    require(temp.is_dir() and not target.exists() and not target.is_symlink() and not target.is_junction(), "INPUT_REPLAY")
    require(shutil.disk_usage(temp).free >= 4096128022, "DISK_RESERVE")
    budget(deadline)
    require(isinstance(token, str) and 0 < len(token) <= 4096 and token.isascii()
            and "\r" not in token and "\n" not in token, "READ_TOKEN")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    report.update(release_id=value["release_id"], tag_name=value["tag_name"], target_commit=value["target_commit"],
                  assets=[{**row} for row in value["assets"]], cleanup_complete=True, atomic_published=False)
    stage, owned = (None, {}) if prepared is None else prepared
    try:
        repository = metadata(opener, "", headers, deadline)
        require(repository.get("full_name") == REPOSITORY and repository.get("private") is True, "PRIVATE_REPOSITORY")
        before = release_snapshot(opener, value, headers, deadline)
        if stage is None:
            stage = Path(tempfile.mkdtemp(prefix="costflow-retained-download-", dir=temp))
        report["cleanup_complete"] = False
        for row in value["assets"]:
            path = stage / row["name"]
            asset(opener, row, headers, path, deadline, owned, precreated=prepared is not None)
            require(file_pin(path, deadline) == {key: row[key] for key in ("bytes", "sha256")}, "READBACK_HASH")
        require(release_snapshot(opener, value, headers, deadline) == before, "METADATA_DRIFT")
        repository = metadata(opener, "", headers, deadline)
        require(repository.get("full_name") == REPOSITORY and repository.get("private") is True, "PRIVATE_REPOSITORY")
        require({p.name for p in stage.iterdir()} == {row["name"] for row in EXPECTED}, "STAGE_INVENTORY")
        for row in value["assets"]:
            path = stage / row["name"]
            info = path.stat()
            require((info.st_dev, info.st_ino) == owned[path.name]
                    and file_pin(path, deadline) == {key: row[key] for key in ("bytes", "sha256")}, "READBACK_HASH")
        budget(deadline)
        if prepared is not None:
            # The supervisor alone publishes/cleans, after this writer has exited.
            report["download_verified"] = True
            return
        no_links(target)
        require(not target.exists(), "INPUT_REPLAY")
        # Hosted Windows rename refuses an existing destination; both files land together.
        os.rename(stage, target)
        stage = None
        report.update(passed=True, atomic_published=True, cleanup_complete=True)
    finally:
        if stage is not None and prepared is None:
            try:
                cleanup(stage, cleanup_deadline, owned)
                report["cleanup_complete"] = True
            except BaseException as error:
                report["cleanup_failure_code"] = error.args[0] if isinstance(error, DownloadError) else "RETAINED_DOWNLOAD_CLEANUP"
                report["preserved_owned_stage"] = stage.name


def read_binding():
    path = Path(__file__).with_name(BINDING_NAME).absolute()
    no_links(path)
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= JSON_CAP, "BINDING_FILE")
    with path.open("rb") as stream:
        raw = stream.read(JSON_CAP + 1)
    require(len(raw) <= JSON_CAP and hashlib.sha256(raw).hexdigest() == os.environ.get("CF_DOWNLOAD_BINDING_SHA256"), "BINDING_HASH")
    return binding(json.loads(raw, object_pairs_hook=unique_pairs))


def host_identity():
    require(sys.platform == "win32" and os.name == "nt" and sys.version.split()[0] == "3.13.7"
            and sys.flags.isolated and sys.dont_write_bytecode, "HOST")
    expected = {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64", "RUNNER_ENVIRONMENT": "github-hosted",
                "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
                "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/prep/full-setup-retained-inputs-20261011"}
    require(all(os.environ.get(key) == val for key, val in expected.items()), "HOST_IDENTITY")
    require(os.environ.get("GITHUB_SHA") == os.environ.get("CF_WORKFLOW_SHA"), "WORKFLOW_SOURCE")


def stop_worker(process, deadline):
    if process.poll() is None:
        process.kill()
    remaining = deadline - time.monotonic()
    require(remaining > 0, "WORKER_STOP")
    process.wait(timeout=min(10, remaining))
    require(process.poll() is not None, "WORKER_STOP")


def bounded_download(value, temp, token, deadline, cleanup_deadline, report):
    binding(value)  # Pending binding still precedes bearer/client/child creation.
    no_links(temp)
    target = temp / "costflow-retained-originals"
    require(temp.is_dir() and not target.exists() and not target.is_symlink() and not target.is_junction(), "INPUT_REPLAY")
    require(shutil.disk_usage(temp).free >= 4096128022, "DISK_RESERVE")
    require(0 < deadline - time.monotonic() <= 120, "DEADLINE")
    require(isinstance(token, str) and 0 < len(token) <= 4096 and token.isascii()
            and "\r" not in token and "\n" not in token, "READ_TOKEN")
    stage = Path(tempfile.mkdtemp(prefix="costflow-retained-download-", dir=temp))
    owned, process = {}, None
    report.update(cleanup_complete=False, atomic_published=False, worker_started=False,
                  worker_stop_confirmed=True, absolute_deadline_enforced=True)
    try:
        for row in EXPECTED:
            with (stage / row["name"]).open("xb") as stream:
                info = os.fstat(stream.fileno())
                owned[row["name"]] = (info.st_dev, info.st_ino)
        public_keys = ("SystemRoot", "WINDIR", "PATH", "COMSPEC", "TEMP", "TMP", "RUNNER_TEMP",
                       "GITHUB_ACTIONS", "RUNNER_OS", "RUNNER_ARCH", "RUNNER_ENVIRONMENT", "GITHUB_REPOSITORY",
                       "GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR", "GITHUB_RUN_ATTEMPT", "GITHUB_EVENT_NAME",
                       "GITHUB_REF", "GITHUB_SHA", "CF_WORKFLOW_SHA", "CF_DOWNLOAD_BINDING_SHA256", "CF_DOWNLOAD_SCRIPT_SHA256")
        environment = {key: os.environ[key] for key in public_keys if key in os.environ}
        environment["GITHUB_TOKEN"] = token  # Ephemeral child environment only; never argv/file/log.
        args = [sys.executable, "-I", "-B", str(Path(__file__).absolute()), "--http-worker", str(stage),
                json.dumps(owned, separators=(",", ":")), repr(deadline)]
        # Like cloud_dev.git_preflight, regular output avoids pipe reader threads.
        # This fixed HTTP worker creates no descendants or background threads.
        with tempfile.TemporaryFile() as output:
            budget(deadline)
            process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                                       env=environment, close_fds=True)
            report.update(worker_started=True, worker_stop_confirmed=False)
            try:
                remaining = deadline - time.monotonic()
                require(remaining > 0, "DEADLINE")
                code = process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                raise DownloadError("RETAINED_DOWNLOAD_DEADLINE") from None
            finally:
                stop_worker(process, cleanup_deadline)
                report["worker_stop_confirmed"] = True
                report["worker_exit_code"] = process.returncode
            budget(deadline)
            require(os.fstat(output.fileno()).st_size <= 32768, "WORKER_REPORT_CAP")
            output.seek(0)
            result = json.loads(output.read(32769), object_pairs_hook=unique_pairs)
            require(isinstance(result, dict) and all(result.get(key) is False for key in FLAGS), "WORKER_REPORT")
            if code != 0 or result.get("download_verified") is not True:
                failure = result.get("failure_code", "RETAINED_DOWNLOAD_WORKER")
                require(isinstance(failure, str) and re.fullmatch(r"RETAINED_DOWNLOAD_[A-Z_]{1,64}", failure), "WORKER_REPORT")
                raise DownloadError(failure)
        require({p.name for p in stage.iterdir()} == set(owned), "STAGE_INVENTORY")
        for row in EXPECTED:
            path = stage / row["name"]
            info = path.stat()
            require((info.st_dev, info.st_ino) == owned[path.name]
                    and file_pin(path, deadline) == {key: row[key] for key in ("bytes", "sha256")}, "READBACK_HASH")
        budget(deadline)
        no_links(target)
        require(not target.exists(), "INPUT_REPLAY")
        os.rename(stage, target)
        stage = None
        report.update(release_id=value["release_id"], tag_name=value["tag_name"], target_commit=value["target_commit"],
                      assets=[{**row} for row in value["assets"]], passed=True, atomic_published=True, cleanup_complete=True)
    finally:
        if stage is not None:
            try:
                # No deletion while a timed-out writer might still be running.
                if process is not None and not report["worker_stop_confirmed"]:
                    stop_worker(process, cleanup_deadline)
                    report["worker_stop_confirmed"] = True
                    report["worker_exit_code"] = process.returncode
                cleanup(stage, cleanup_deadline, owned)
                report["cleanup_complete"] = True
            except BaseException:
                report.update(cleanup_failure_code="RETAINED_DOWNLOAD_WORKER_CLEANUP", preserved_owned_stage=stage.name)


def http_worker():
    report = {"passed": False, **FLAGS}
    try:
        value = read_binding()  # Default null IDs reject before reading the child bearer.
        require(len(sys.argv) == 5 and sys.argv[1] == "--http-worker", "WORKER_ARGS")
        host_identity()
        require(hashlib.sha256(Path(__file__).read_bytes()).hexdigest() == os.environ.get("CF_DOWNLOAD_SCRIPT_SHA256"), "WORKER_SOURCE")
        temp, stage = Path(os.environ["RUNNER_TEMP"]), Path(sys.argv[2])
        no_links(temp)
        no_links(stage)
        require(stage.parent == temp and re.fullmatch(r"costflow-retained-download-[A-Za-z0-9_]+", stage.name), "WORKER_STAGE")
        raw_owned = json.loads(sys.argv[3], object_pairs_hook=unique_pairs)
        owned = {name: tuple(identity) for name, identity in raw_owned.items()}
        require(set(owned) == {row["name"] for row in EXPECTED} and {p.name for p in stage.iterdir()} == set(owned)
                and all(len(identity) == 2 and all(type(i) is int and i >= 0 for i in identity) for identity in owned.values()), "WORKER_FILE")
        deadline = float(sys.argv[4])
        require(0 < deadline - time.monotonic() <= 120, "DEADLINE")
        download(value, temp, os.environ.get("GITHUB_TOKEN"), deadline, deadline, report, prepared=(stage, owned))
    except BaseException as error:
        report["failure_code"] = error.args[0] if isinstance(error, DownloadError) else "RETAINED_DOWNLOAD_WORKER"
    print(json.dumps(report, sort_keys=True))
    return 0 if report.get("download_verified") is True else 2


def main():
    report = {"schema": "costflow.retained_original_download.v1", "passed": False, **FLAGS}
    summary = None
    try:
        control = Path(__file__).absolute().parents[2]
        path = Path(__file__).with_name(BINDING_NAME).absolute()
        value = read_binding()
        # Unbound configuration stops above, before touching the runtime bearer.
        host_identity()
        public_env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PATH", "COMSPEC", "TEMP", "TMP") if key in os.environ}
        def git(*args):
            return subprocess.check_output(["git", "-C", str(control), *args], env=public_env, timeout=10).decode().strip()
        require(git("rev-parse", "HEAD") == os.environ["CF_WORKFLOW_SHA"]
                and git("rev-parse", "HEAD^{tree}") == os.environ["CF_WORKFLOW_TREE"]
                and not git("status", "--porcelain", "--untracked-files=all"), "WORKFLOW_SOURCE")
        no_links(path)
        no_links(Path(__file__).absolute())
        require(hashlib.sha256(Path(__file__).read_bytes()).hexdigest() == os.environ.get("CF_DOWNLOAD_SCRIPT_SHA256"), "SCRIPT_HASH")
        end = datetime.fromisoformat(os.environ["CF_DIAGNOSTIC_DEADLINE"].replace("Z", "+00:00"))
        remaining = (end - datetime.now(UTC)).total_seconds()
        require(end.tzinfo is not None and end.utcoffset().total_seconds() == 0 and 90 < remaining <= 390, "TIME_RESERVE")
        now = time.monotonic()
        deadline, cleanup_deadline = min(now + 120, now + remaining - 90), now + remaining - 60
        temp = Path(os.environ["RUNNER_TEMP"])
        no_links(temp)
        summary = temp / "costflow-retained-download.summary.json"
        no_links(summary)
        require(temp.is_dir() and not summary.exists(), "SUMMARY_REPLAY")
        report["source"] = {"workflow_sha": os.environ["CF_WORKFLOW_SHA"], "workflow_tree": os.environ["CF_WORKFLOW_TREE"],
                            "run_id": os.environ["GITHUB_RUN_ID"], "attempt": 1}
        bounded_download(value, temp, os.environ.get("GITHUB_TOKEN"), deadline, cleanup_deadline, report)
    except BaseException as error:
        report["passed"] = False
        report["failure_code"] = error.args[0] if isinstance(error, DownloadError) else "RETAINED_DOWNLOAD_OPERATION"
    if summary is not None and not summary.exists():
        try:
            raw = (json.dumps(report, sort_keys=True) + "\n").encode()
            require(len(raw) <= 32768, "SUMMARY_CAP")
            with summary.open("xb") as output:
                output.write(raw)
        except BaseException:
            report.update(passed=False, summary_failure_code="RETAINED_DOWNLOAD_SUMMARY")
    print(json.dumps(report, sort_keys=True))  # Fixed public identities/codes only; no headers/URL/body.
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(http_worker() if len(sys.argv) > 1 else main())
