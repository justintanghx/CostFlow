"""velopack_bridge 单测 — 纯逻辑 / mock subprocess / 不真起 vpk."""

from __future__ import annotations

import os
import subprocess
from unittest import mock

import pytest

from costflow.services import velopack_bridge as vb

# ============================================================================
# 路径解析
# ============================================================================


def test_velopack_install_root_returns_none_when_not_frozen(monkeypatch):
    """源码运行 → 不是 Velopack 装的."""
    monkeypatch.setattr("sys.frozen", False, raising=False)
    assert vb.velopack_install_root() is None
    assert vb.is_velopack_installed() is False


def test_velopack_install_root_returns_none_when_not_under_current(monkeypatch, tmp_path):
    """frozen 但 exe 不在 current\\ 子目录 → 不是 Velopack (e.g., Inno Setup 旧安装)."""
    fake_exe = tmp_path / "weird_dir" / "App.exe"
    fake_exe.parent.mkdir()
    fake_exe.write_bytes(b"fake")
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(fake_exe))
    assert vb.velopack_install_root() is None


def test_velopack_install_root_returns_none_when_no_update_exe(monkeypatch, tmp_path):
    """current\\ 在但 root\\Update.exe 不在 → 不是 Velopack."""
    install_root = tmp_path / "App"
    current = install_root / "current"
    current.mkdir(parents=True)
    fake_exe = current / "App.exe"
    fake_exe.write_bytes(b"fake")
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(fake_exe))
    assert vb.velopack_install_root() is None


def test_velopack_install_root_returns_root_when_valid(monkeypatch, tmp_path):
    """current\\App.exe + root\\Update.exe 都在 → 正常返回 install_root."""
    install_root = tmp_path / "App"
    current = install_root / "current"
    current.mkdir(parents=True)
    (current / "App.exe").write_bytes(b"fake")
    (install_root / "Update.exe").write_bytes(b"updater")
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(current / "App.exe"))
    assert vb.velopack_install_root() == str(install_root)
    assert vb.is_velopack_installed() is True


def test_velopack_current_version_reads_sq_version(monkeypatch, tmp_path):
    """sq.version 是 XML, 内有 <version>x.y.z</version>."""
    install_root = tmp_path / "App"
    current = install_root / "current"
    current.mkdir(parents=True)
    (current / "App.exe").write_bytes(b"fake")
    (install_root / "Update.exe").write_bytes(b"updater")
    (current / "sq.version").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<package>\n  <id>App</id>\n  <version>1.2.3</version>\n</package>\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(current / "App.exe"))
    assert vb.velopack_current_version() == "1.2.3"


def test_velopack_current_version_with_nuspec_namespace(monkeypatch, tmp_path):
    """Velopack 真实 sq.version 含 nuspec XML namespace."""
    install_root = tmp_path / "App"
    current = install_root / "current"
    current.mkdir(parents=True)
    (current / "App.exe").write_bytes(b"fake")
    (install_root / "Update.exe").write_bytes(b"updater")
    (current / "sq.version").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://schemas.microsoft.com/packaging/2010/07/nuspec.xsd">\n'
        "  <metadata>\n    <id>App</id>\n    <version>2.0.0</version>\n  </metadata>\n"
        "</package>\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(current / "App.exe"))
    assert vb.velopack_current_version() == "2.0.0"


# ============================================================================
# VelopackAsset / VelopackCheckResult
# ============================================================================


def test_velopack_asset_from_dict():
    a = vb.VelopackAsset.from_dict(
        {
            "PackageId": "HelloWorld",
            "Version": "0.0.2",
            "Type": "Delta",
            "FileName": "HelloWorld-0.0.2-delta.nupkg",
            "Size": 57574,
            "SHA256": "abc123",
            "SHA1": "def456",
        }
    )
    assert a.package_id == "HelloWorld"
    assert a.version == "0.0.2"
    assert a.asset_type == "Delta"
    assert a.size == 57574
    assert a.sha256 == "abc123"


def test_velopack_asset_from_dict_handles_missing_fields():
    a = vb.VelopackAsset.from_dict({})
    assert a.package_id == ""
    assert a.size == 0


def test_check_result_preferred_asset_picks_delta_over_full():
    full = vb.VelopackAsset(package_id="X", version="2", asset_type="Full", file_name="f", size=100)
    delta = vb.VelopackAsset(
        package_id="X", version="2", asset_type="Delta", file_name="d", size=10
    )
    r = vb.VelopackCheckResult(
        current_version="1",
        latest_version="2",
        available=True,
        delta_asset=delta,
        full_asset=full,
    )
    assert r.preferred_asset is delta


def test_check_result_preferred_asset_falls_back_to_full():
    full = vb.VelopackAsset(package_id="X", version="2", asset_type="Full", file_name="f", size=100)
    r = vb.VelopackCheckResult(
        current_version="1",
        latest_version="2",
        available=True,
        delta_asset=None,
        full_asset=full,
    )
    assert r.preferred_asset is full


# ============================================================================
# vp_check
# ============================================================================


def test_vp_check_raises_not_velopack_when_source_run(monkeypatch):
    """源码运行 vp_check 应抛 NotVelopackInstalled."""
    monkeypatch.setattr("sys.frozen", False, raising=False)
    with pytest.raises(vb.NotVelopackInstalled):
        vb.vp_check("http://x")


def _setup_velopack_env(monkeypatch, tmp_path, version: str) -> str:
    install_root = tmp_path / "App"
    current = install_root / "current"
    current.mkdir(parents=True)
    (current / "App.exe").write_bytes(b"fake")
    (install_root / "Update.exe").write_bytes(b"updater")
    (current / "sq.version").write_text(
        f'<?xml version="1.0"?><package><id>App</id><version>{version}</version></package>',
        encoding="utf-8",
    )
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", str(current / "App.exe"))
    return str(install_root)


def test_vp_check_parses_releases_json_and_finds_new_version(monkeypatch, tmp_path):
    """正常路径: 本地 1.0.0, 远程有 2.0.0 → available=True."""
    _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")

    class FakeResp:
        def __init__(self):
            self.status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {
                "Assets": [
                    {
                        "PackageId": "App",
                        "Version": "2.0.0",
                        "Type": "Full",
                        "FileName": "App-2.0.0-full.nupkg",
                        "Size": 1000,
                    },
                    {
                        "PackageId": "App",
                        "Version": "2.0.0",
                        "Type": "Delta",
                        "FileName": "App-2.0.0-delta.nupkg",
                        "Size": 50,
                    },
                    {
                        "PackageId": "App",
                        "Version": "1.0.0",
                        "Type": "Full",
                        "FileName": "App-1.0.0-full.nupkg",
                        "Size": 1000,
                    },
                ]
            }

    fake_httpx = mock.MagicMock()
    fake_httpx.get.return_value = FakeResp()
    monkeypatch.setitem(__import__("sys").modules, "httpx", fake_httpx)

    result = vb.vp_check("http://srv")
    assert result.current_version == "1.0.0"
    assert result.latest_version == "2.0.0"
    assert result.available is True
    assert result.delta_asset is not None and result.delta_asset.size == 50
    assert result.full_asset is not None and result.full_asset.size == 1000
    assert result.preferred_asset is result.delta_asset  # 优先 delta


def test_vp_check_no_update_when_local_equals_latest(monkeypatch, tmp_path):
    _setup_velopack_env(monkeypatch, tmp_path, "2.0.0")

    class FakeResp:
        def __init__(self):
            self.status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {
                "Assets": [
                    {
                        "PackageId": "App",
                        "Version": "2.0.0",
                        "Type": "Full",
                        "FileName": "f",
                        "Size": 1,
                    }
                ]
            }

    fake_httpx = mock.MagicMock()
    fake_httpx.get.return_value = FakeResp()
    monkeypatch.setitem(__import__("sys").modules, "httpx", fake_httpx)

    result = vb.vp_check("http://srv")
    assert result.available is False


def test_vp_check_raises_on_http_error(monkeypatch, tmp_path):
    _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")

    fake_httpx = mock.MagicMock()
    fake_httpx.get.side_effect = RuntimeError("network down")
    monkeypatch.setitem(__import__("sys").modules, "httpx", fake_httpx)

    with pytest.raises(vb.UpdateCheckFailed) as exc:
        vb.vp_check("http://srv")
    assert "network down" in str(exc.value)


def test_vp_check_handles_empty_assets(monkeypatch, tmp_path):
    _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")

    class FakeResp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"Assets": []}

    fake_httpx = mock.MagicMock()
    fake_httpx.get.return_value = FakeResp()
    monkeypatch.setitem(__import__("sys").modules, "httpx", fake_httpx)

    result = vb.vp_check("http://srv")
    assert result.available is False


# ============================================================================
# vp_download
# ============================================================================


def test_vp_download_raises_when_vpk_not_found(monkeypatch):
    monkeypatch.setenv("USERPROFILE", "/nonexistent")
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(vb.VpkNotFound):
        vb.vp_download("http://srv")


def test_vp_download_finds_nupkg_after_success(monkeypatch, tmp_path):
    fake_vpk = tmp_path / "vpk.exe"
    fake_vpk.write_bytes(b"fake")
    monkeypatch.setattr(vb, "vpk_executable", lambda: str(fake_vpk))

    def fake_run(args, **kwargs):
        out = args[args.index("--outputDir") + 1]
        # 模拟 vpk 写下 nupkg
        (os.path.join(out, "App-1.0.0-full.nupkg"))
        with open(os.path.join(out, "App-1.0.0-full.nupkg"), "wb") as fh:
            fh.write(b"fake nupkg content")
        return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    nupkg = vb.vp_download("http://srv", output_dir=str(out_dir))
    assert os.path.isfile(nupkg)
    assert nupkg.endswith(".nupkg")


def test_vp_download_raises_when_vpk_nonzero(monkeypatch, tmp_path):
    fake_vpk = tmp_path / "vpk.exe"
    fake_vpk.write_bytes(b"fake")
    monkeypatch.setattr(vb, "vpk_executable", lambda: str(fake_vpk))

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, stdout="err", stderr="network bad")

    monkeypatch.setattr("subprocess.run", fake_run)

    with pytest.raises(vb.UpdateDownloadFailed) as exc:
        vb.vp_download("http://srv", output_dir=str(tmp_path))
    assert "network bad" in str(exc.value)


def test_vp_download_raises_when_no_nupkg_after_success(monkeypatch, tmp_path):
    """vpk 返 0 但没下任何 nupkg (不该发生但防御一下)."""
    fake_vpk = tmp_path / "vpk.exe"
    fake_vpk.write_bytes(b"fake")
    monkeypatch.setattr(vb, "vpk_executable", lambda: str(fake_vpk))

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout="weird", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)

    out_dir = tmp_path / "out2"
    out_dir.mkdir()
    with pytest.raises(vb.UpdateDownloadFailed):
        vb.vp_download("http://srv", output_dir=str(out_dir))


# ============================================================================
# velopack_status_str (诊断)
# ============================================================================


def test_velopack_status_str_when_not_installed(monkeypatch):
    monkeypatch.setattr("sys.frozen", False, raising=False)
    assert vb.velopack_status_str() == "not_velopack"


def test_velopack_status_str_when_installed(monkeypatch, tmp_path):
    install_root = _setup_velopack_env(monkeypatch, tmp_path, "1.2.3")
    packages = os.path.join(install_root, "packages")
    os.makedirs(packages)
    open(os.path.join(packages, "App-1.2.3-full.nupkg"), "wb").close()
    open(os.path.join(packages, "App-1.2.4-full.nupkg"), "wb").close()
    s = vb.velopack_status_str()
    assert "velopack" in s
    assert "ver=1.2.3" in s
    assert "packages=2" in s


def test_velopack_status_str_never_raises():
    """重点: 自记日志的 velopack_status_str 永不抛, 否则会让 app 启动崩."""
    # 即使 sys.executable 是奇怪的东西也不抛
    import sys as _sys

    orig = _sys.executable
    try:
        _sys.executable = ""
        result = vb.velopack_status_str()
        assert isinstance(result, str)
    finally:
        _sys.executable = orig
