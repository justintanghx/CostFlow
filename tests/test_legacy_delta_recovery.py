import hashlib
import sys
import threading
import zipfile
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("Windows incremental update recovery", allow_module_level=True)

from installer import legacy_delta_recovery as recovery


@pytest.mark.parametrize("defect", ["", "missing", "length", "corrupt"])
def test_verify_embedded_delta_before_reconstruction(monkeypatch, tmp_path, defect):
    payload = b"verified changes"
    monkeypatch.setattr(recovery, "__file__", str(tmp_path / "legacy_delta_recovery.py"))
    release = recovery.Release(hashlib.sha256(payload).hexdigest(), len(payload), "0" * 64, "1" * 64)
    path = tmp_path / release.filename
    if defect != "missing":
        path.write_bytes({"length": payload[:-1], "corrupt": payload[::-1]}.get(defect, payload))
    if defect:
        with pytest.raises(ValueError):
            recovery.verified_bundled_delta(release)
    else:
        assert recovery.verified_bundled_delta(release) == path


@pytest.mark.parametrize("case", ["success", "older_updater", "unknown_updater", "cancel", "corrupt", "other_version"])
def test_verify_before_apply(monkeypatch, tmp_path, case):
    root = tmp_path
    packages = root / "packages"
    packages.mkdir()
    baseline = packages / "CostFlow-2.4.30-full.nupkg"
    with zipfile.ZipFile(baseline, "w") as archive:
        archive.writestr("lib/app/Squirrel.exe", b"patcher")
    original = baseline.read_bytes()
    release = recovery.Release("2" * 64, 1, "3" * 64, "4" * 64)
    installed = [recovery.BASE if case != "other_version" else "2.4.29"]
    marker = threading.Event()
    monkeypatch.setattr(recovery, "version", lambda _: installed[0])
    launcher = {"older_updater": recovery.PREVIOUS_UPDATER_SHA, "unknown_updater": "0"*64}.get(case, recovery.UPDATER_SHA)
    def digest(path):
        if path == root / "Update.exe":
            return launcher
        if path == baseline:
            return recovery.BASE_SHA
        if path == root / "current/CostFlow.exe":
            return release.image_sha256 if installed[0] == recovery.TARGET else recovery.BASE_EXE
        assert path.read_bytes() == b"patcher"
        return recovery.UPDATER_SHA
    monkeypatch.setattr(recovery, "sha", digest)
    monkeypatch.setattr(recovery, "old_client_running", lambda _: False)
    monkeypatch.setattr(recovery, "verified_bundled_delta", lambda rel: tmp_path / rel.filename)
    monkeypatch.setattr(recovery, "package_content_digest", lambda _: {"sha256": "bad" if case == "corrupt" else release.content_sha256})
    calls = []

    def native(args, **kwargs):
        assert kwargs["check"] and kwargs.get("timeout") is None
        calls.append(args[1])
        if args[1] == "patch":
            assert (Path(args[0]) == root / "Update.exe") == (case != "older_updater")
            Path(args[-1]).write_bytes(b"result")
        else:
            assert args[1:3] == ["apply", "--package"]
            assert Path(args[3]).read_bytes() == b"result"
            installed[0] = recovery.TARGET

    monkeypatch.setattr(recovery.subprocess, "run", native)
    if case == "cancel":
        marker.set()
    if case in {"success", "older_updater"}:
        recovery.upgrade(root, lambda _: None, lambda *a, **k: None, marker, release)
        assert calls == ["patch", "apply"]
    else:
        with pytest.raises((ValueError, recovery.RecoveryCancelled)):
            recovery.upgrade(root, lambda _: None, lambda *a, **k: None, marker, release)
        assert "apply" not in calls and not (packages / recovery.PACKAGE).exists()
    assert baseline.read_bytes() == original



def test_running_installation_precedes_stale_registry(monkeypatch, tmp_path):
    from types import SimpleNamespace

    root = tmp_path / "running"
    image = root / "current" / "CostFlow.exe"
    image.parent.mkdir(parents=True)
    (image.parent / "sq.version").write_text("<package/>")
    process = SimpleNamespace(info={"name": "CostFlow.exe", "exe": str(image)})
    monkeypatch.setattr(recovery.psutil, "process_iter", lambda fields: [process])
    monkeypatch.setattr(recovery, "registered_roots", lambda: pytest.fail("registry shadows running image"))
    assert recovery.installed_root() == root


def test_multiple_registered_official_installations_require_selection(monkeypatch, tmp_path):
    roots = {tmp_path / "a", tmp_path / "b", tmp_path / "old"}
    monkeypatch.setattr(recovery.psutil, "process_iter", lambda fields: [])
    monkeypatch.setattr(recovery, "registered_roots", lambda: roots)
    monkeypatch.setattr(recovery, "version", lambda root: "2.4.26" if root.name == "old" else recovery.BASE)
    monkeypatch.setattr(recovery, "sha", lambda path: recovery.BASE_EXE)
    assert recovery.installed_root() is None
    roots.remove(tmp_path / "b")
    assert recovery.installed_root() == tmp_path / "a"
