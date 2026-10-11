"""Offline download contracts: fake HTTP and inert small bytes, no network/native."""
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import threading
import time
import urllib.error
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "offline-fake-bearer-never-real"
PRIVATE_QUERY = "private_signature=offline-do-not-log"


@pytest.fixture
def helper():
    spec = importlib.util.spec_from_file_location("retained_original_download_test", ROOT / ".github/diagnostics/native-retained-original-download.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Response(io.BytesIO):
    def __init__(self, raw, *, status=200, headers=None):
        super().__init__(raw)
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}


@pytest.fixture
def model(helper, monkeypatch, tmp_path):
    data = [b"inert product zip model", b"inert receipt zip model"]
    expected = [{**row, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                for row, raw in zip(helper.EXPECTED, data, strict=True)]
    monkeypatch.setattr(helper, "EXPECTED", expected)  # Synthetic size/hash pins only.
    value = {"schema": "costflow.retained_original_release_binding.v1", "repository": helper.REPOSITORY,
             "release_id": 123, "tag_name": "offline-diagnostic-fixture", "target_commit": "a" * 40,
             "assets": [{**row, "asset_id": 11 + i} for i, row in enumerate(expected)]}
    report = {"schema": "costflow.retained_original_download.v1", "passed": False, **helper.FLAGS}
    return helper, value, data, report, tmp_path


class Opener:
    def __init__(self, model, mode="direct"):
        self.helper, self.value, self.data, self.report, self.temp = model
        self.mode = mode
        self.calls = []
        self.release_calls = 0

    def open(self, request, timeout):
        self.calls.append(request)
        assert 0 < timeout <= 10
        url, headers = request.full_url, {k.lower(): v for k, v in request.header_items()}
        if url.startswith(self.helper.API):
            assert headers["authorization"] == "Bearer " + TOKEN
        else:
            assert url.startswith("https://release-assets.githubusercontent.com/")
            assert "authorization" not in headers and TOKEN not in json.dumps(headers)
        if url == self.helper.API:
            return Response(json.dumps({"full_name": self.helper.REPOSITORY,
                                        "private": self.mode != "public-repo"}).encode())
        if url == self.helper.API + "/releases/123":
            self.release_calls += 1
            assets = [{"id": row["asset_id"], "url": self.helper.API + "/releases/assets/" + str(row["asset_id"]),
                       "name": row["name"], "size": row["bytes"], "state": "uploaded", "digest": "sha256:" + row["sha256"],
                       "created_at": "2026-10-11T00:00:00Z", "updated_at": "2026-10-11T00:00:00Z",
                       "browser_download_url": "https://wrong.example/ignored?" + PRIVATE_QUERY} for row in self.value["assets"]]
            release = {"id": 123, "url": url, "draft": False, "prerelease": True,
                       "tag_name": self.value["tag_name"], "assets": assets}
            if self.mode == "cross-release":
                release["id"] = 124
            if self.mode == "cross-repo":
                release["url"] = url.replace("CostFlow", "AnotherRepo")
            if self.mode == "extra-asset":
                assets.append({**assets[0], "id": 99})
            if self.mode == "name":
                assets[0]["name"] = "different.zip"
            if self.mode == "size":
                assets[0]["size"] += 1
            if self.mode == "digest":
                assets[0]["digest"] = "sha256:" + "0" * 64
            if self.mode == "drift" and self.release_calls == 2:
                assets[0]["updated_at"] = "2026-10-11T00:00:01Z"
            if self.mode == "replay-race" and self.release_calls == 2:
                target = self.temp / "costflow-retained-originals"
                target.mkdir()
                (target / "sentinel.txt").write_bytes(b"foreign")
            if self.mode == "file-drift" and self.release_calls == 2:
                stage = next(self.temp.glob("costflow-retained-download-*"))
                (stage / self.value["assets"][0]["name"]).write_bytes(b"x" * len(self.data[0]))
            return Response(json.dumps(release).encode())
        if "/git/ref/tags/" in url:
            obj = {"type": "commit", "sha": "b" * 40 if self.mode == "target" else "a" * 40}
            if self.mode == "annotated":
                obj = {"type": "tag", "sha": "c" * 40}
            return Response(json.dumps({"ref": "refs/tags/" + self.value["tag_name"], "object": obj}).encode())
        if url == self.helper.API + "/git/tags/" + "c" * 40:
            return Response(json.dumps({"sha": "c" * 40, "object": {"type": "commit", "sha": "a" * 40}}).encode())
        if "/releases/assets/" in url:
            assert headers["accept"] == "application/octet-stream"
            index = int(url.rsplit("/", 1)[1]) - 11
            if self.mode in ("redirect", "http-redirect", "bad-origin", "second-redirect"):
                host = "wrong.example" if self.mode == "bad-origin" else "release-assets.githubusercontent.com"
                location = "https://" + host + "/offline/" + str(index) + "?" + PRIVATE_QUERY
                if self.mode == "http-redirect":
                    raise urllib.error.HTTPError(url, 302, "Found", {"Location": location}, io.BytesIO())
                return Response(b"", status=302, headers={"Location": location})
        else:
            index = int(url.split("?", 1)[0].rsplit("/", 1)[1])
            if self.mode == "second-redirect":
                raise urllib.error.HTTPError(url, 302, TOKEN, {"Location": "https://wrong.example/?" + PRIVATE_QUERY}, None)
        raw = self.data[index]
        if index == 0 and self.mode == "hash":
            raw = b"x" * len(raw)
        if index == 1 and self.mode == "receipt-hash":
            raw = b"x" * len(raw)
        if index == 0 and self.mode == "oversize":
            raw += b"x"
        if index == 0 and self.mode == "truncated":
            raw = raw[:-1]
        if index == 0 and self.mode == "foreign-known":
            stage = next(self.temp.glob("costflow-retained-download-*"))
            (stage / self.value["assets"][1]["name"]).write_bytes(b"foreign")
            raise OSError(TOKEN + " " + PRIVATE_QUERY)
        if index == 0 and self.mode == "network":
            raise OSError(TOKEN + " " + PRIVATE_QUERY)
        content_type = "application/json" if self.mode == "json-binary" else "application/octet-stream"
        return Response(raw, headers={"Content-Type": content_type})


def run_model(model, mode="direct"):
    helper, value, _, report, temp = model
    opener = Opener(model, mode)
    helper.download(value, temp, TOKEN, time.monotonic() + 60, time.monotonic() + 90, report, opener=opener)
    return opener


@pytest.mark.parametrize("mode", ["direct", "redirect", "http-redirect", "annotated"])
def test_exact_two_originals_atomic_readback_and_credential_boundary(model, mode):
    helper, value, data, report, temp = model
    opener = run_model(model, mode)
    target = temp / "costflow-retained-originals"
    assert {p.name for p in target.iterdir()} == {row["name"] for row in value["assets"]}
    assert [target.joinpath(row["name"]).read_bytes() for row in value["assets"]] == data
    assert report["passed"] and report["atomic_published"] and report["cleanup_complete"]
    assert not list(temp.glob("costflow-retained-download-*"))
    binary = [r for r in opener.calls if "/releases/assets/" in r.full_url]
    assert len(binary) == 2  # One binary API attempt per asset, never retries/latest/browser URL.
    assert all(report[key] is False for key in helper.FLAGS)
    serialized = json.dumps(report)
    assert TOKEN not in serialized and PRIVATE_QUERY not in serialized and "browser_download_url" not in serialized


@pytest.mark.parametrize("mode", ["public-repo", "cross-release", "cross-repo", "extra-asset", "name", "size", "digest", "target",
                                   "hash", "receipt-hash", "oversize", "truncated", "bad-origin", "second-redirect", "drift", "file-drift", "network", "json-binary"])
def test_download_contract_failures_never_publish_and_preserve_sanitized_failure(model, mode):
    helper, _, _, report, temp = model
    opener = Opener(model, mode)
    with pytest.raises(helper.DownloadError) as error:
        helper.download(model[1], temp, TOKEN, time.monotonic() + 60, time.monotonic() + 90, report, opener=opener)
    assert not (temp / "costflow-retained-originals").exists()
    assert not list(temp.glob("costflow-retained-download-*"))
    assert report["passed"] is False and report["atomic_published"] is False
    serialized = json.dumps({**report, "failure_code": str(error.value)})
    assert TOKEN not in serialized and PRIVATE_QUERY not in serialized


def test_unowned_known_name_is_preserved_with_failed_cleanup(model):
    helper, _, _, report, temp = model
    with pytest.raises(helper.DownloadError, match="NETWORK"):
        run_model(model, "foreign-known")
    stage = next(temp.glob("costflow-retained-download-*"))
    assert (stage / helper.EXPECTED[1]["name"]).read_bytes() == b"foreign"
    assert report["cleanup_complete"] is False and report["cleanup_failure_code"].endswith("CLEANUP_UNKNOWN")
    assert not (temp / "costflow-retained-originals").exists()


def test_existing_or_raced_destination_is_never_overwritten(model):
    helper, _, _, report, temp = model
    with pytest.raises(helper.DownloadError, match="INPUT_REPLAY"):
        run_model(model, "replay-race")
    assert (temp / "costflow-retained-originals/sentinel.txt").read_bytes() == b"foreign"
    assert not list(temp.glob("costflow-retained-download-*"))
    opener = Opener(model)
    with pytest.raises(helper.DownloadError, match="INPUT_REPLAY"):
        helper.download(model[1], temp, TOKEN, time.monotonic() + 60, time.monotonic() + 90, report, opener=opener)
    assert not opener.calls


def test_expired_deadline_refuses_before_network_or_temp_creation(model):
    helper, _, _, report, temp = model
    opener = Opener(model)
    with pytest.raises(helper.DownloadError, match="DEADLINE"):
        helper.download(model[1], temp, TOKEN, time.monotonic() - 1, time.monotonic() + 90, report, opener=opener)
    assert not opener.calls and not list(temp.glob("costflow-retained-download-*"))


def null_binding_fixture(helper, monkeypatch, tmp_path):
    value = json.loads((ROOT / ".github/diagnostics" / helper.BINDING_NAME).read_bytes())
    value.update(release_id=None, tag_name=None, target_commit=None)
    for row in value["assets"]:
        row["asset_id"] = None
    directory = tmp_path / "control/.github/diagnostics"
    directory.mkdir(parents=True)
    path = directory / helper.BINDING_NAME
    path.write_text(json.dumps(value))
    monkeypatch.setattr(helper, "__file__", str(directory / "native-retained-original-download.py"))
    monkeypatch.setenv("CF_DOWNLOAD_BINDING_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    return path, value


def test_default_null_binding_stops_before_bearer_network_or_native(helper, monkeypatch, tmp_path, capsys):
    path, value = null_binding_fixture(helper, monkeypatch, tmp_path)
    assert value["release_id"] is None and value["tag_name"] is None and value["target_commit"] is None
    assert all(row["asset_id"] is None for row in value["assets"])
    monkeypatch.setenv("CF_DOWNLOAD_BINDING_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    original_get = helper.os.environ.get
    def guarded_get(key, *args):
        if key == "GITHUB_TOKEN":
            pytest.fail("Unbound source touched the runtime bearer")
        return original_get(key, *args)
    monkeypatch.setattr(helper.os.environ, "get", guarded_get)
    monkeypatch.setattr(helper.urllib.request, "build_opener", lambda *a: pytest.fail("Unbound source created a network client"))
    monkeypatch.setattr(helper.subprocess, "check_output", lambda *a, **k: pytest.fail("Unbound source launched a child"))
    assert helper.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result["failure_code"] == "RETAINED_DOWNLOAD_BINDING_PENDING" and result["passed"] is False
    assert all(result[flag] is False for flag in helper.FLAGS)


def test_fixed_original_pins_closed_workflow_order_scope_and_success_guard(helper):
    value = json.loads((ROOT / ".github/diagnostics" / helper.BINDING_NAME).read_bytes())
    assert [{key: row[key] for key in expected} for row, expected in zip(value["assets"], helper.EXPECTED, strict=True)] == helper.EXPECTED
    assert helper.EXPECTED[0]["bytes"] == 209733641 and helper.EXPECTED[0]["sha256"] == "aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a"
    assert helper.EXPECTED[1]["bytes"] == 1003 and helper.EXPECTED[1]["sha256"] == "19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84"
    d = yaml.safe_load((ROOT / ".github/workflows/native-minimum-diagnostic.yml").read_text())
    job = d["jobs"]["native_inno_tool"]
    assert d["permissions"] == {"contents": "read"} and job["if"].startswith("false &&") and job["timeout-minutes"] == 8
    steps = job["steps"]
    download_index = next(i for i, row in enumerate(steps) if row.get("id") == "originals")
    assert steps[download_index]["env"] == {"GITHUB_TOKEN": "${{ github.token }}"}
    assert download_index < next(i for i, row in enumerate(steps) if "process identity wheel" in row["name"])
    native = next(row for row in steps if row.get("id") == "construct")
    assert native["if"] == "success() && steps.originals.outcome == 'success'"
    for env, name in [("CF_DOWNLOAD_SCRIPT_SHA256", "native-retained-original-download.py"), ("CF_DOWNLOAD_BINDING_SHA256", helper.BINDING_NAME)]:
        assert job["env"][env] == hashlib.sha256((ROOT / ".github/diagnostics" / name).read_bytes()).hexdigest()
    assert steps[-1]["with"]["path"] == "${{ steps.report.outputs.summary_path }}" and steps[-1]["with"]["retention-days"] == 1


# Reuse the existing fake Opener/Response and synthetic pins inside a real
# disposable Python child. The transport deliberately never returns from its
# header/body operation: socket idle timeout/read1 cannot make this test pass.
SLOW_WORKER = r'''
import importlib.util, json, os, sys, threading, time
from pathlib import Path
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
h = load("deadline_helper", sys.argv[1])
t = load("deadline_fixtures", sys.argv[2])
mode = sys.argv[3]
stage, owned, deadline = Path(sys.argv[4]), json.loads(sys.argv[5]), float(sys.argv[6])
owned = {name: tuple(identity) for name, identity in owned.items()}
data = [b"inert product zip model", b"inert receipt zip model"]
import hashlib
h.EXPECTED = [{**row, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
              for row, raw in zip(h.EXPECTED, data, strict=True)]
value = {"schema": "costflow.retained_original_release_binding.v1", "repository": h.REPOSITORY,
         "release_id": 123, "tag_name": "offline-diagnostic-fixture", "target_commit": "a" * 40,
         "assets": [{**row, "asset_id": 11+i} for i, row in enumerate(h.EXPECTED)]}
report = {"passed": False, **h.FLAGS}
marker = stage.parent / "offline-blocked-operation.json"
def block(where):
    assert len(threading.enumerate()) == 1
    marker.write_text(json.dumps({"where": where, "pid": os.getpid()}))
    while True:
        time.sleep(0.005)  # Slow activity never lets the outer HTTP call return.
class SlowBody(t.Response):
    def read(self, amount=-1):
        if self.tell() == 0:
            return super().read(1)
        block("body")
class SlowOpener(t.Opener):
    def open(self, request, timeout):
        if request.full_url == h.API + "/releases/assets/11":
            if mode == "headers":
                block("headers")
            if mode == "body":
                return SlowBody(data[0], headers={"Content-Type": "application/octet-stream"})
        return super().open(request, timeout)
h.urllib.request.build_opener = lambda *args: (_ for _ in ()).throw(AssertionError("real network forbidden"))
try:
    opener = SlowOpener((h, value, data, report, stage.parent), "hash" if mode == "hash" else "direct")
    h.download(value, stage.parent, os.environ["GITHUB_TOKEN"], deadline, deadline, report,
               opener=opener, prepared=(stage, owned))
except BaseException as error:
    report["failure_code"] = error.args[0] if isinstance(error, h.DownloadError) else "RETAINED_DOWNLOAD_WORKER"
print(json.dumps(report))
raise SystemExit(0 if report.get("download_verified") is True else 2)
'''


def supervised_fixture(model, monkeypatch, mode):
    helper, _, _, report, temp = model
    script = temp / "offline-http-worker.py"
    script.write_text(SLOW_WORKER)
    real_popen, real_cleanup, processes = subprocess.Popen, helper.cleanup, []
    monkeypatch.setenv("UNRELATED_SECRET", "must-not-reach-worker")
    def launch(args, **kwargs):
        assert args[:4] == [sys.executable, "-I", "-B", str(ROOT / ".github/diagnostics/native-retained-original-download.py")]
        assert args[4] == "--http-worker" and TOKEN not in json.dumps(args)
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["close_fds"] and "UNRELATED_SECRET" not in kwargs["env"]
        process = real_popen([sys.executable, "-I", "-B", str(script), args[3], __file__, mode, *args[5:]], **kwargs)
        processes.append(process)
        return process
    def clean_after_exit(stage, deadline, owned):
        assert processes and processes[-1].poll() is not None and report["worker_stop_confirmed"]
        assert {p.name for p in stage.iterdir()} == set(owned)
        return real_cleanup(stage, deadline, owned)
    monkeypatch.setattr(helper.subprocess, "Popen", launch)
    monkeypatch.setattr(helper, "cleanup", clean_after_exit)
    return processes


@pytest.mark.parametrize("mode", ["headers", "body"])
def test_absolute_deadline_stops_slow_http_before_owned_cleanup(model, monkeypatch, mode):
    helper, value, _, report, temp = model
    processes = supervised_fixture(model, monkeypatch, mode)
    threads = {thread.ident for thread in threading.enumerate()}
    start = time.monotonic()
    with pytest.raises(helper.DownloadError, match="RETAINED_DOWNLOAD_DEADLINE"):
        helper.bounded_download(value, temp, TOKEN, start + 2, start + 12, report)
    marker = json.loads((temp / "offline-blocked-operation.json").read_text())
    assert marker["where"] == mode and marker["pid"] == processes[0].pid
    assert processes[0].returncode is not None and report["worker_stop_confirmed"]
    assert 1.8 <= time.monotonic() - start < 5
    assert report["cleanup_complete"] and not report["passed"] and not report["atomic_published"]
    assert not list(temp.glob("costflow-retained-download-*")) and not (temp / "costflow-retained-originals").exists()
    assert {thread.ident for thread in threading.enumerate()} == threads
    assert TOKEN not in json.dumps(report) and PRIVATE_QUERY not in json.dumps(report)


@pytest.mark.parametrize("mode", ["direct", "hash"])
def test_absolute_deadline_supervisor_requires_verified_exited_writer(model, monkeypatch, mode):
    helper, value, data, report, temp = model
    processes = supervised_fixture(model, monkeypatch, mode)
    if mode == "hash":
        with pytest.raises(helper.DownloadError, match="ASSET_HASH"):
            helper.bounded_download(value, temp, TOKEN, time.monotonic() + 10, time.monotonic() + 20, report)
        assert not (temp / "costflow-retained-originals").exists() and not report["passed"]
    else:
        helper.bounded_download(value, temp, TOKEN, time.monotonic() + 10, time.monotonic() + 20, report)
        assert [temp.joinpath("costflow-retained-originals", row["name"]).read_bytes() for row in value["assets"]] == data
        assert report["passed"] and report["atomic_published"]
    assert report["cleanup_complete"] and report["worker_stop_confirmed"] and processes[0].returncode is not None
    assert not list(temp.glob("costflow-retained-download-*"))


def test_absolute_deadline_unconfirmed_stop_preserves_owned_files(model, monkeypatch):
    helper, value, _, report, temp = model
    class UnconfirmedStop:
        returncode = None
        def poll(self):
            return None
        def kill(self):
            pass
        def wait(self, timeout):
            raise subprocess.TimeoutExpired("offline-unconfirmed-worker", timeout)
    monkeypatch.setattr(helper.subprocess, "Popen", lambda *a, **k: UnconfirmedStop())
    monkeypatch.setattr(helper, "cleanup", lambda *a: pytest.fail("Cleanup before writer stop confirmation"))
    with pytest.raises(subprocess.TimeoutExpired):
        helper.bounded_download(value, temp, TOKEN, time.monotonic() + 10, time.monotonic() + 20, report)
    stage = next(temp.glob("costflow-retained-download-*"))
    assert {p.name for p in stage.iterdir()} == {row["name"] for row in helper.EXPECTED}
    assert not report["worker_stop_confirmed"] and not report["cleanup_complete"] and not report["passed"]
    assert report["preserved_owned_stage"] == stage.name and not (temp / "costflow-retained-originals").exists()


def test_absolute_deadline_new_entries_keep_null_binding_before_child_and_bearer(helper, monkeypatch, tmp_path, capsys):
    path, value = null_binding_fixture(helper, monkeypatch, tmp_path)
    monkeypatch.setattr(helper.subprocess, "Popen", lambda *a, **k: pytest.fail("Pending IDs launched a worker"))
    with pytest.raises(helper.DownloadError, match="BINDING_PENDING"):
        helper.bounded_download(value, tmp_path, None, time.monotonic() + 10, time.monotonic() + 20, {})
    original_get = helper.os.environ.get
    def guard(key, *args):
        assert key != "GITHUB_TOKEN", "Pending worker entry touched the bearer"
        return original_get(key, *args)
    monkeypatch.setattr(helper.os.environ, "get", guard)
    assert helper.http_worker() == 2
    assert json.loads(capsys.readouterr().out)["failure_code"] == "RETAINED_DOWNLOAD_BINDING_PENDING"
    assert not list(tmp_path.glob("costflow-retained-download-*"))


def test_absolute_deadline_worker_entry_leaves_publish_and_cleanup_to_parent(model, monkeypatch, capsys):
    helper, value, data, report, temp = model
    stage = temp / "costflow-retained-download-offline"
    stage.mkdir()
    owned = {}
    for row in helper.EXPECTED:
        path = stage / row["name"]
        path.write_bytes(b"")
        info = path.stat()
        owned[path.name] = (info.st_dev, info.st_ino)
    monkeypatch.setattr(helper, "read_binding", lambda: value)
    monkeypatch.setattr(helper, "host_identity", lambda: None)  # Linux fixture does not qualify hosted Windows.
    monkeypatch.setenv("RUNNER_TEMP", str(temp))
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("CF_DOWNLOAD_SCRIPT_SHA256", hashlib.sha256(Path(helper.__file__).read_bytes()).hexdigest())
    monkeypatch.setattr(helper.sys, "argv", [helper.__file__, "--http-worker", str(stage), json.dumps(owned), repr(time.monotonic() + 10)])
    monkeypatch.setattr(helper.urllib.request, "build_opener", lambda *a: Opener(model))
    assert helper.http_worker() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["download_verified"] and not result["passed"] and not result["atomic_published"]
    assert not result["cleanup_complete"] and not (temp / "costflow-retained-originals").exists()
    assert [stage.joinpath(row["name"]).read_bytes() for row in value["assets"]] == data
    assert all(result[key] is False for key in helper.FLAGS)


REAL_READBACK = ROOT / "docs/signing-owner-approval/full-setup-import-20261009/release-original-download-20261011/real-release-binding/official-release-readback.json"


def test_published_release_binding_exact_identity_and_closed_source(helper):
    value = json.loads((ROOT / ".github/diagnostics" / helper.BINDING_NAME).read_bytes())
    assert helper.binding(value) == value
    assert (value["release_id"], value["tag_name"], value["target_commit"]) == (
        409722520, "costflow-diagnostic-inputs-38016567437-20261011", "d0b28eb3f588a16757019b27d3382e40cd2c5019")
    assert [row["asset_id"] for row in value["assets"]] == [630973901, 630974208]
    assert [{k: row[k] for k in expected} for row, expected in zip(value["assets"], helper.EXPECTED, strict=True)] == helper.EXPECTED
    workflow = yaml.safe_load((ROOT / ".github/workflows/native-minimum-diagnostic.yml").read_text())
    job = workflow["jobs"]["native_inno_tool"]
    assert workflow["permissions"] == {"contents": "read"} and job["if"].startswith("false &&")
    assert job["env"]["CF_DOWNLOAD_BINDING_SHA256"] == hashlib.sha256((ROOT / ".github/diagnostics" / helper.BINDING_NAME).read_bytes()).hexdigest()
    assert job["env"]["CF_DOWNLOAD_SCRIPT_SHA256"] == "d61c75fbfaf3abfb6498c3152f8863471da3c1c9c4f35ecca5455ca73f10fdcc"


@pytest.mark.parametrize("foreign_asset", [False, True])
def test_published_release_binding_real_metadata_snapshot_without_binary(helper, foreign_asset):
    value = json.loads((ROOT / ".github/diagnostics" / helper.BINDING_NAME).read_bytes())
    readback = json.loads(REAL_READBACK.read_bytes())
    release = {**readback["release"], "assets": readback["release_membership"]}
    assert release["immutable"] is True and release["draft"] is False and release["prerelease"] is True
    if foreign_asset:
        release["assets"][0]["id"] += 1
    class OfficialMetadataOnly:
        def __init__(self):
            self.calls = []
        def open(self, request, timeout):
            self.calls.append(request.full_url)
            assert 0 < timeout <= 10
            if request.full_url == helper.API + "/releases/409722520":
                return Response(json.dumps(release).encode())
            assert request.full_url == helper.API + "/git/ref/tags/" + value["tag_name"]
            return Response(json.dumps(readback["tag_ref"]).encode())
    opener = OfficialMetadataOnly()
    if foreign_asset:
        with pytest.raises(helper.DownloadError, match="RELEASE_MEMBERSHIP"):
            helper.release_snapshot(opener, value, {"Authorization": "Bearer " + TOKEN}, time.monotonic() + 10)
    else:
        result = helper.release_snapshot(opener, value, {"Authorization": "Bearer " + TOKEN}, time.monotonic() + 10)
        assert result["tag_object"]["sha"] == value["target_commit"]
        assert [a["id"] for a in result["assets"]] == [630973901, 630974208]
    assert all("/releases/assets/" not in url for url in opener.calls)


def test_published_release_binding_keeps_null_fixture_rejectable(helper, monkeypatch, tmp_path):
    _, value = null_binding_fixture(helper, monkeypatch, tmp_path)
    assert value["release_id"] is None and all(a["asset_id"] is None for a in value["assets"])
    monkeypatch.setattr(helper.subprocess, "Popen", lambda *a, **k: pytest.fail("Null fixture launched a worker"))
    with pytest.raises(helper.DownloadError, match="BINDING_PENDING"):
        helper.read_binding()
