"""Customer-visible GitHub installation and Velopack boundaries."""

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from costflow.services import github_channel as gh
from costflow.services import velopack_bridge as vb


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fixture_feed():
    body = b"whole"
    name = f"CostFlow-2.4.39-{sha(body)[:12]}-full.nupkg"
    return {
        "Assets": [
            {
                "PackageId": "CostFlow",
                "Type": "Full",
                "Version": "2.4.39",
                "FileName": name,
                "Size": 5,
                "SHA256": sha(body),
                "Parts": [
                    {"name": f"{name}.part{i:03}", "bytes": len(b), "sha256": sha(b)}
                    for i, b in enumerate((b"who", b"le"), 1)
                ],
            }
        ]
    }


def client(monkeypatch, feed, responder):
    original = httpx.Client

    def route(req):
        if req.url.path.endswith("/releases.win.json"):
            return httpx.Response(200, json=feed)
        assert req.url.host == "github.com"
        assert req.url.path.startswith("/justintanghx/CostFlow/releases/download/v2.4.39/")
        return responder(req)

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(route), **kw)
    )
    monkeypatch.setattr(vb, "is_velopack_installed", lambda: True)
    monkeypatch.setattr(vb, "velopack_current_version", lambda: "2.4.38")
    monkeypatch.setattr(
        "costflow.services.packaged_business_database.activated_database_path",
        lambda: Path("absent.test"),
    )


def test_previous_version_downloads_verified_github_parts(monkeypatch, tmp_path):
    def respond(req):
        return httpx.Response(200, content=b"who" if req.url.path.endswith("001") else b"le")

    client(monkeypatch, fixture_feed(), respond)
    result = vb.vp_check(gh.ROOT)
    assert result.available and result.latest_version == "2.4.39"
    saved = vb.vp_download(gh.ROOT, output_dir=str(tmp_path), prefer_delta=False)
    assert Path(saved).read_bytes() == b"whole"


def test_channel_tracks_published_version_and_recovery_setup():
    root = Path(__file__).resolve().parents[1] / "docs" / "releases"
    feed = gh.validate(json.loads((root / "velopack" / "releases.win.json").read_bytes()))
    published = json.loads((root / "published.json").read_bytes())
    newest = feed["Assets"][0]
    assert newest["FileName"] == published["full_package"]["name"]
    assert newest["SHA256"].lower() == published["full_package"]["sha256"]
    assert newest["Version"] == feed["Installer"]["Version"] == published["version"]
    assert feed["Installer"]["FileName"].startswith("CostFlow-Full-Setup-")
    assert {a["Version"] for a in feed["Assets"] if a["Type"] == "Full"} >= {"2.4.38", "2.4.39"}


def test_automatic_check_honors_legacy_overrides(monkeypatch):
    from types import SimpleNamespace

    from costflow.services import update_checker as checker
    from costflow.views.login_update_panel import LoginUpdatePanel

    monkeypatch.delenv("COSTFLOW_MANIFEST_URL", raising=False)
    client(monkeypatch, fixture_feed(), lambda req: pytest.fail("unexpected download"))
    assert checker.resolve_manifest_url() == gh.ROOT
    results = []
    service = checker.UpdateCheckService("1.0.0", checker.resolve_manifest_url())
    service.checkFinished.connect(results.append)
    service._safe_check()
    assert results[0].url == gh.ROOT and results[0].available
    assert (
        LoginUpdatePanel.installer_url(
            SimpleNamespace(_info=results[0], _server_requires_update=False, _db=None)
        )
        == gh.GUIDE
    )
    monkeypatch.setattr(vb, "velopack_current_version", lambda: "2.4.31")
    assert checker.resolve_manifest_url() == checker.DEFAULT_MANIFEST_URL
    monkeypatch.setattr(vb, "velopack_current_version", lambda: "2.4.39")
    monkeypatch.setenv("COSTFLOW_MANIFEST_URL", checker.DEFAULT_MANIFEST_URL)
    assert checker.resolve_manifest_url() == checker.DEFAULT_MANIFEST_URL


def test_interrupted_part_requests_remaining_bytes(monkeypatch, tmp_path):
    calls = []

    def respond(req):
        calls.append(req.headers.get("range"))
        if len(calls) == 1:
            return httpx.Response(206, headers={"Content-Range": "bytes 0-2/3"}, content=b"wh")
        if len(calls) == 2:
            return httpx.Response(206, headers={"Content-Range": "bytes 2-2/3"}, content=b"o")
        return httpx.Response(200, content=b"le")

    client(monkeypatch, fixture_feed(), respond)
    result = vb.vp_download(gh.ROOT, output_dir=str(tmp_path), prefer_delta=False)
    assert Path(result).read_bytes() == b"whole"
    assert calls == ["bytes=0-2", "bytes=2-2", "bytes=0-1"]


@pytest.mark.parametrize(
    "problem", ["bad_hash", "wrong_range", "redirect", "whole", "oversize", "short", "transport"]
)
def test_rejects_corrupt_download_and_preserves_previous_file(monkeypatch, tmp_path, problem):
    feed = fixture_feed()
    a = feed["Assets"][0]
    if problem == "whole":
        a["SHA256"] = a["SHA256"][:12] + "0" * 52

    def respond(req):
        if problem == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.org/part"})
        if problem == "wrong_range":
            return httpx.Response(206, headers={"Content-Range": "bytes 1-3/3"}, content=b"who")
        if problem == "transport":
            raise httpx.ReadTimeout("interrupted")
        if problem == "whole":
            return httpx.Response(200, content=b"who" if req.url.path.endswith("001") else b"le")
        return httpx.Response(
            200, content={"oversize": b"whoo", "bad_hash": b"bad", "short": b""}[problem]
        )

    client(monkeypatch, feed, respond)
    old = tmp_path / a["FileName"]
    old.write_bytes(b"preserved")
    with pytest.raises(vb.UpdateDownloadFailed):
        vb.vp_download(gh.ROOT, output_dir=str(tmp_path), prefer_delta=False)
    assert list(tmp_path.iterdir()) == [old] and old.read_bytes() == b"preserved"


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows bootstrap")
def test_installer_joins_checked_cached_parts_and_rejects_corruption(tmp_path):
    import shutil
    import subprocess
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "Install-CostFlow.ps1"
    (tmp_path / "scripts").mkdir()
    bootstrap = tmp_path / "scripts" / script.name
    shutil.copyfile(script, bootstrap)
    folder = tmp_path / "docs" / "releases" / "velopack"
    folder.mkdir(parents=True)
    target = tmp_path / "CostFlow-Full-Setup-2.4.39-r4.exe"
    parts = []
    for i, payload in enumerate((b"one", b"two"), 1):
        part = tmp_path / (target.name + f".part{i:03}")
        part.write_bytes(payload)
        parts.append({"name": part.name, "bytes": 3, "sha256": sha(payload)})
    feed = {
        "Installer": {
            "FileName": target.name,
            "Version": "2.4.39",
            "Size": 6,
            "SHA256": sha(b"onetwo"),
            "Parts": parts,
        }
    }
    (folder / "releases.win.json").write_text(json.dumps(feed))
    args = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(bootstrap),
        "-Checkout",
        "-Offline",
        "-Directory",
        str(tmp_path),
    ]
    part.write_bytes(b"bad")
    assert subprocess.run(args, capture_output=True).returncode != 0 and not target.exists()
    part.write_bytes(b"two")
    subprocess.run(args, capture_output=True, check=True)
    assert target.read_bytes() == b"onetwo"


def test_staging_requires_baseline_and_every_intermediate_release(monkeypatch):
    from scripts import github_channel as stage

    data = json.loads(stage.INDEX.read_bytes())
    version = data["Installer"]["Version"]
    current = data["Assets"][:2]
    files = {
        entry["FileName"]: {**entry, "SHA256": entry["SHA256"].lower()}
        for entry in [*current, data["Installer"]]
    }
    monkeypatch.setattr(stage, "release", lambda v: files)
    assert stage.stage(data, version, {"Assets": data["Assets"][2:]}) == data
    with pytest.raises(ValueError, match="intermediate"):
        stage.stage(data, version, {"Assets": data["Assets"][4:]})
    with pytest.raises(ValueError, match="Previous"):
        stage.stage({"Assets": current}, version, {"Assets": data["Assets"][2:]})
    files[current[0]["FileName"]]["SHA256"] = "0" * 64
    with pytest.raises(ValueError, match="differs"):
        stage.stage(data, version, {"Assets": data["Assets"][2:]})


def test_transient_network_failure_uses_legacy_feed_but_invalid_index_does_not(monkeypatch):
    from costflow.services import update_checker as checker

    client(monkeypatch, fixture_feed(), lambda r: pytest.fail("no asset expected"))
    results = []
    calls = []

    def legacy(url, **kw):
        calls.append(url)
        return httpx.Response(200, json=fixture_feed(), request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", legacy)

    def offline(timeout):
        raise httpx.ConnectTimeout("offline")

    monkeypatch.setattr(gh, "fetch", offline)
    service = checker.UpdateCheckService("2.4.38", gh.ROOT + "/")
    service.checkFinished.connect(results.append)
    service._safe_check()
    old = checker.DEFAULT_MANIFEST_URL.rsplit("/", 1)[0] + "/velopack"
    assert calls == [old + "/releases.win.json"] and results[0].url == old
    monkeypatch.setattr(gh, "fetch", lambda timeout: {"Assets": []})
    service._safe_check()
    assert len(calls) == 1 and len(results) == 1


def test_channel_cli_hides_input_paths(tmp_path):
    import subprocess
    import sys

    p = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.github_channel",
            "--versions",
            "2.4.40",
            "--feed",
            str(tmp_path / "missing.json"),
        ],
        capture_output=True,
    )
    assert p.returncode != 0 and b"missing.json" not in p.stderr and b"Traceback" not in p.stderr
