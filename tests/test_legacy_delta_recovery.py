import hashlib
import io
import sys
import threading
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("Windows incremental update recovery", allow_module_level=True)

from installer import legacy_delta_recovery as recovery


@pytest.mark.parametrize("defect", ["", "oversize", "corrupt", "redirect"])
def test_download_only_pinned_delta(monkeypatch, tmp_path, defect):
    payload = b"verified changes"
    url = recovery.ORIGIN + recovery.PATCH
    response = io.BytesIO(payload)
    response.geturl = lambda: url if defect != "redirect" else url + ".elsewhere"
    requests = []

    def get(request, timeout):
        requests.append(request.full_url)
        assert timeout > 0
        return response

    monkeypatch.setattr(recovery.urllib.request, "urlopen", get)
    monkeypatch.setattr(recovery, "PATCH_SHA", hashlib.sha256(payload if defect != "corrupt" else b"bad").hexdigest())
    monkeypatch.setattr(recovery, "PATCH_BYTES", len(payload) - int(defect == "oversize"))
    output = tmp_path / "changes"
    if defect:
        with pytest.raises(ValueError):
            recovery.download_patch(output, lambda _: None, threading.Event())
    else:
        recovery.download_patch(output, lambda _: None, threading.Event())
        assert output.read_bytes() == payload
    assert requests == [url]


@pytest.mark.parametrize("case", ["success", "cancel", "corrupt", "other_version"])
def test_verify_before_apply(monkeypatch, tmp_path, case):
    root = tmp_path
    packages = root / "packages"
    packages.mkdir()
    baseline = packages / "CostFlow-2.4.30-full.nupkg"
    baseline.write_bytes(b"previous")
    installed = [recovery.BASE if case != "other_version" else "2.4.29"]
    marker = threading.Event()
    monkeypatch.setattr(recovery, "version", lambda _: installed[0])
    monkeypatch.setattr(recovery, "sha", lambda p: {baseline: recovery.BASE_SHA, root / "Update.exe": recovery.UPDATER_SHA,
                        root / "current/CostFlow.exe": recovery.TARGET_EXE}[p])
    monkeypatch.setattr(recovery, "old_client_running", lambda _: False)
    monkeypatch.setattr(recovery, "download_patch", lambda path, status, cancel: path.write_bytes(b"changes"))
    monkeypatch.setattr(recovery, "package_content_digest", lambda _: {"sha256": "bad" if case == "corrupt" else recovery.TARGET_CONTENT})
    calls = []

    def native(args, **kwargs):
        assert kwargs["check"] and kwargs.get("timeout") is None
        calls.append(args[1])
        if args[1] == "patch":
            Path(args[-1]).write_bytes(b"result")
        else:
            assert args[1:3] == ["apply", "--package"]
            assert Path(args[3]).read_bytes() == b"result"
            installed[0] = recovery.TARGET

    monkeypatch.setattr(recovery.subprocess, "run", native)
    if case == "cancel":
        marker.set()
    if case == "success":
        recovery.upgrade(root, lambda _: None, lambda *a, **k: None, marker)
        assert calls == ["patch", "apply"]
    else:
        with pytest.raises((ValueError, recovery.RecoveryCancelled)):
            recovery.upgrade(root, lambda _: None, lambda *a, **k: None, marker)
        assert "apply" not in calls and not (packages / recovery.PACKAGE).exists()
    assert baseline.read_bytes() == b"previous"
