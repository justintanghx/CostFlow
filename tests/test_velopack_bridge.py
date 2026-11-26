"""velopack_bridge 单测 — 纯逻辑 / mock subprocess / 不真起 vpk."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from costflow.services import velopack_bridge as vb

pytestmark = pytest.mark.io


def test_vp_download_uses_direct_full_without_second_feed_reader(monkeypatch, tmp_path):
    fake_vpk = tmp_path / "vpk.exe"
    fake_vpk.write_bytes(b"x")
    monkeypatch.setattr(vb, "vpk_executable", lambda: str(fake_vpk))
    delta = vb.VelopackAsset(
        package_id="CostFlow", version="2.1.21", asset_type="Delta", file_name="d.nupkg", size=20
    )
    full = vb.VelopackAsset(
        package_id="CostFlow",
        version="2.1.21",
        asset_type="Full",
        file_name="CostFlow-2.1.21-full.nupkg",
        size=100,
    )
    chk = vb.VelopackCheckResult(
        current_version="2.1.20",
        latest_version="2.1.21",
        available=True,
        delta_asset=delta,
        full_asset=full,
        all_assets=[delta, full],
    )
    monkeypatch.setattr(vb, "vp_check", lambda *a, **k: chk)
    monkeypatch.setattr(vb, "_find_base_full_for_delta", lambda assets, latest: None)
    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("vpk should not be called")),
    )

    def fake_dl(base, asset, odir, prog, to):
        assert asset is full
        p = os.path.join(odir, asset.file_name)
        with open(p, "wb") as fh:
            fh.write(b"full")
        return p

    monkeypatch.setattr(vb, "_download_asset_httpx", fake_dl)
    out = tmp_path / "o3"
    out.mkdir()

    nupkg = vb.vp_download("http://srv", output_dir=str(out))

    assert nupkg.endswith("CostFlow-2.1.21-full.nupkg")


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
            "SHA256": "a" * 64,
            "SHA1": "def456",
        }
    )
    assert a.package_id == "HelloWorld"
    assert a.version == "0.0.2"
    assert a.asset_type == "Delta"
    assert a.size == 57574
    assert a.sha256 == "a" * 64


def test_velopack_asset_from_dict_handles_missing_fields():
    with pytest.raises(ValueError, match="identity"):
        vb.VelopackAsset.from_dict({})


@pytest.mark.parametrize(
    "file_name",
    ["../escaped-full.nupkg", "nested/file.nupkg", r"C:\\outside.nupkg", r"\\\\host\\x.nupkg"],
)
def test_velopack_asset_rejects_non_basename_file_names(file_name):
    with pytest.raises(ValueError, match="basename"):
        vb.VelopackAsset.from_dict(
            {
                "PackageId": "CostFlow",
                "Version": "2.2.4",
                "Type": "Full",
                "FileName": file_name,
                "Size": 1,
                "SHA256": "a" * 64,
            }
        )


@pytest.mark.parametrize(
    "size, sha256",
    [
        (0, "a" * 64),
        (True, "a" * 64),
        (1.5, "a" * 64),
        ("1", "a" * 64),
        (1, ""),
        (1, "abc123"),
    ],
)
def test_velopack_asset_requires_size_and_sha256(size, sha256):
    with pytest.raises(ValueError):
        vb.VelopackAsset.from_dict(
            {
                "PackageId": "CostFlow",
                "Version": "2.2.4",
                "Type": "Full",
                "FileName": "CostFlow-2.2.4-full.nupkg",
                "Size": size,
                "SHA256": sha256,
            }
        )


@pytest.mark.parametrize("version", ["../2.2.4", r"2.2.4\\..\\outside", "2.2", "latest"])
def test_velopack_asset_rejects_unsafe_or_non_semantic_versions(version):
    with pytest.raises(ValueError, match="semantic version"):
        vb.VelopackAsset.from_dict(
            {
                "PackageId": "CostFlow",
                "Version": version,
                "Type": "Full",
                "FileName": "CostFlow-2.2.4-full.nupkg",
                "Size": 1,
                "SHA256": "a" * 64,
            }
        )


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
                        "SHA256": "a" * 64,
                    },
                    {
                        "PackageId": "App",
                        "Version": "2.0.0",
                        "Type": "Delta",
                        "FileName": "App-2.0.0-delta.nupkg",
                        "Size": 50,
                        "SHA256": "b" * 64,
                    },
                    {
                        "PackageId": "App",
                        "Version": "1.0.0",
                        "Type": "Full",
                        "FileName": "App-1.0.0-full.nupkg",
                        "Size": 1000,
                        "SHA256": "c" * 64,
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
                        "FileName": "App-2.0.0-full.nupkg",
                        "Size": 1,
                        "SHA256": "a" * 64,
                    }
                ]
            }

    fake_httpx = mock.MagicMock()
    fake_httpx.get.return_value = FakeResp()
    monkeypatch.setitem(__import__("sys").modules, "httpx", fake_httpx)

    result = vb.vp_check("http://srv")
    assert result.available is False


def test_vp_check_rejects_non_object_assets(monkeypatch, tmp_path):
    _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")

    response = mock.MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"Assets": ["not-an-asset"]}
    fake_httpx = mock.MagicMock()
    fake_httpx.get.return_value = response
    monkeypatch.setitem(__import__("sys").modules, "httpx", fake_httpx)

    with pytest.raises(vb.UpdateCheckFailed, match="invalid asset metadata"):
        vb.vp_check("http://srv")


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


def test_vp_download_rejects_invalid_feed_without_vpk(monkeypatch, tmp_path):
    monkeypatch.setattr(
        vb,
        "vp_check",
        lambda *a, **k: (_ for _ in ()).throw(vb.UpdateCheckFailed("invalid feed")),
    )
    monkeypatch.setattr(
        vb,
        "vpk_executable",
        lambda: (_ for _ in ()).throw(AssertionError("vpk must not read an untrusted feed")),
    )
    with pytest.raises(vb.UpdateDownloadFailed, match="validated"):
        vb.vp_download("http://srv", output_dir=str(tmp_path))


def test_direct_download_rejects_invalid_asset_before_network(monkeypatch, tmp_path):
    asset = vb.VelopackAsset(
        package_id="CostFlow",
        version="2.2.4",
        asset_type="Full",
        file_name="../escaped-full.nupkg",
        size=1,
        sha256="a" * 64,
    )
    with pytest.raises(vb.UpdateDownloadFailed, match="invalid asset metadata"):
        vb._download_asset_httpx("http://srv", asset, str(tmp_path), None, 1.0)
    assert not (tmp_path.parent / "escaped-full.nupkg").exists()


# ============================================================================
# vp_download delta 增量优化
# ============================================================================


def test_base_full_present_detects_current_full(monkeypatch, tmp_path):
    install_root = _setup_velopack_env(monkeypatch, tmp_path, "2.1.16")
    pkgs = os.path.join(install_root, "packages")
    os.makedirs(pkgs)
    open(os.path.join(pkgs, "CostFlow-2.1.16-full.nupkg"), "wb").close()
    assert vb._base_full_present("2.1.16") is True
    assert vb._base_full_present("2.1.99") is False


def test_find_base_full_for_delta(monkeypatch, tmp_path):
    """delta 基线 = feed 里 < latest 的最高 full; 返回该 full 在 packages 的路径; 不在则 None。"""
    install_root = _setup_velopack_env(monkeypatch, tmp_path, "2.1.17")
    pkgs = os.path.join(install_root, "packages")
    os.makedirs(pkgs)
    open(os.path.join(pkgs, "CostFlow-2.1.17-full.nupkg"), "wb").close()
    full217 = vb.VelopackAsset(
        package_id="CostFlow",
        version="2.1.17",
        asset_type="Full",
        file_name="CostFlow-2.1.17-full.nupkg",
        size=100,
    )
    delta = vb.VelopackAsset(
        package_id="CostFlow",
        version="2.1.18",
        asset_type="Delta",
        file_name="CostFlow-2.1.18-delta.nupkg",
        size=20,
    )
    got = vb._find_base_full_for_delta([delta, full217], "2.1.18")
    assert got is not None and got[0] == "2.1.17"
    assert got[1].endswith("CostFlow-2.1.17-full.nupkg")
    # 基线 full 不在本地 packages → None
    assert vb._find_base_full_for_delta([delta], "2.1.18") is None  # all_assets 无 full


def test_vp_download_delta_reconstructs_full_via_patch(monkeypatch, tmp_path):
    """★核心修复: 有 delta + 本地有基线 full → httpx 下 delta → Update.exe patch 重建出 FULL →
    返回**重建的 full**(不是 delta)。绝不把 delta 直接交给 apply。"""
    install_root = _setup_velopack_env(monkeypatch, tmp_path, "2.1.17")
    pkgs = os.path.join(install_root, "packages")
    os.makedirs(pkgs)
    open(os.path.join(pkgs, "CostFlow-2.1.17-full.nupkg"), "wb").close()  # 基线 full
    out = tmp_path / "out"
    out.mkdir()
    delta = vb.VelopackAsset(
        package_id="CostFlow",
        version="2.1.18",
        asset_type="Delta",
        file_name="CostFlow-2.1.18-delta.nupkg",
        size=20,
        sha256="",
    )
    full217 = vb.VelopackAsset(
        package_id="CostFlow",
        version="2.1.17",
        asset_type="Full",
        file_name="CostFlow-2.1.17-full.nupkg",
        size=100,
    )
    reconstructed = b"reconstructed-full"
    full218 = vb.VelopackAsset(
        package_id="CostFlow",
        version="2.1.18",
        asset_type="Full",
        file_name="CostFlow-2.1.18-full.nupkg",
        size=len(reconstructed),
        sha256=hashlib.sha256(reconstructed).hexdigest(),
    )
    chk = vb.VelopackCheckResult(
        current_version="2.1.17",
        latest_version="2.1.18",
        available=True,
        delta_asset=delta,
        full_asset=full218,
        all_assets=[delta, full217, full218],
    )
    monkeypatch.setattr(vb, "vp_check", lambda *a, **k: chk)

    def fake_dl(base, asset, odir, prog, to):
        assert to == 0.25
        assert asset.asset_type == "Delta"
        p = os.path.join(odir, asset.file_name)
        with open(p, "wb") as fh:
            fh.write(b"delta")
        return p

    monkeypatch.setattr(vb, "_download_asset_httpx", fake_dl)

    def fake_run(args, **k):
        assert k.get("timeout") is None
        # 模拟 Update.exe patch: 按 --output 造出重建的 full 包
        assert "patch" in args, f"应调 Update.exe patch, 实际 args={args}"
        oidx = args.index("--output")
        with open(args[oidx + 1], "wb") as fh:
            fh.write(reconstructed)
        return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)

    def boom():
        raise AssertionError("vpk should NOT be called on delta path")

    monkeypatch.setattr(vb, "vpk_executable", boom)
    nupkg = vb.vp_download("http://srv", output_dir=str(out), timeout=0.25)
    assert nupkg.endswith("CostFlow-2.1.18-full.nupkg")  # ★返回重建的 FULL, 不是 delta
    assert os.path.isfile(nupkg)



@pytest.mark.parametrize("mode", ["valid", "missing", "changed", "unknown_schema", "not_zip"])
def test_delta_uses_trusted_content_digest_or_safe_full_fallback(monkeypatch, tmp_path, mode):
    from costflow.services.package_content import package_content_digest
    from tests.test_package_content import _package

    install = _setup_velopack_env(monkeypatch, tmp_path, "2.1.17")
    baseline = Path(install) / "packages" / "CostFlow-2.1.17-full.nupkg"
    baseline.parent.mkdir(exist_ok=True)
    baseline.write_bytes(b"baseline")
    original = _package(tmp_path / "original.nupkg")
    reconstructed = _package(tmp_path / "reconstructed.nupkg", reverse=True, changed=mode == "changed")
    if mode == "not_zip":
        reconstructed.write_bytes(b"broken patch result")
    content = package_content_digest(original)
    if mode == "missing":
        content = None
    elif mode == "unknown_schema":
        content["schema_version"] = "unsupported"
    full = vb.VelopackAsset("CostFlow", "2.1.18", "Full", "CostFlow-2.1.18-full.nupkg",
                            original.stat().st_size, hashlib.sha256(original.read_bytes()).hexdigest(),
                            content_digest=content)
    delta = vb.VelopackAsset("CostFlow", "2.1.18", "Delta", "CostFlow-2.1.18-delta.nupkg", 5)
    checked = vb.VelopackCheckResult("2.1.17", "2.1.18", True, delta, full, [full, delta])
    monkeypatch.setattr(vb, "vp_check", lambda *args, **kwargs: checked)
    monkeypatch.setattr(vb, "_find_base_full_for_delta", lambda *args: ("2.1.17", str(baseline)))
    downloads = []
    def download(_url, asset, output, _progress, _timeout):
        downloads.append(asset.asset_type)
        path = Path(output) / asset.file_name
        path.write_bytes(original.read_bytes() if asset.asset_type == "Full" else b"delta")
        return str(path)
    def patch(args, **kwargs):
        assert Path(args[args.index("--old") + 1]) == baseline
        Path(args[args.index("--output") + 1]).write_bytes(reconstructed.read_bytes())
        return subprocess.CompletedProcess(args, 0, stdout="patched", stderr="")
    monkeypatch.setattr(vb, "_download_asset_httpx", download)
    monkeypatch.setattr(vb.subprocess, "run", patch)
    result = vb.vp_download("https://updates.invalid", output_dir=str(tmp_path / "download"))
    assert downloads == (["Delta"] if mode == "valid" else ["Delta", "Full"])
    assert Path(result).read_bytes() == (reconstructed.read_bytes() if mode == "valid" else original.read_bytes())


@pytest.mark.parametrize("missing_delta", [False, True])
def test_installed_business_database_updates_only_through_delta_chain(monkeypatch, tmp_path, missing_delta):
    from costflow.services import packaged_business_database

    seed = tmp_path / "business.sqlite"
    seed.write_bytes(b"installed business database")
    monkeypatch.setattr(packaged_business_database, "activated_database_path", lambda: seed)
    packages = tmp_path / "packages"
    packages.mkdir()
    monkeypatch.setattr(vb, "_velopack_packages_dir", lambda: str(packages))
    versions = ["2.4.30", "2.4.31", "2.4.32"]
    def asset(version, kind):
        data = version.encode()
        return vb.VelopackAsset("CostFlow", version, kind, f"CostFlow-{version}-{kind.lower()}.nupkg",
                                len(data), hashlib.sha256(data).hexdigest())
    full = [asset(v, "Full") for v in versions]
    deltas = [asset(v, "Delta") for v in versions[1:]]
    (packages / full[0].file_name).write_bytes(versions[0].encode())
    full[0].file_name = f"CostFlow-{versions[0]}-112233445566-full.nupkg"
    checked = vb.VelopackCheckResult(versions[0], versions[-1], True, deltas[-1], full[-1],
                                      full + (deltas[1:] if missing_delta else deltas))
    monkeypatch.setattr(vb, "vp_check", lambda *args: checked)
    downloads = []
    def download(url, item, directory, progress, timeout):
        assert item.asset_type == "Delta"
        downloads.append(item.version)
        path = Path(directory) / item.file_name
        path.write_bytes(item.version.encode())
        return str(path)
    def reconstruct(version, base, patch, target, directory):
        assert Path(base).read_bytes() == version.encode()
        result = Path(directory) / target.file_name
        result.write_bytes(Path(patch).read_bytes())
        assert vb._reconstructed_asset_matches(str(result), target)
        return str(result)
    monkeypatch.setattr(vb, "_download_asset_httpx", download)
    monkeypatch.setattr(vb, "_reconstruct_delta", reconstruct)
    if missing_delta:
        with pytest.raises(vb.UpdateDownloadFailed, match="incremental software update"):
            vb.vp_download("https://updates.invalid", output_dir=str(tmp_path / "out"))
        assert downloads == []
    else:
        result = vb.vp_download("https://updates.invalid", output_dir=str(tmp_path / "out"))
        assert Path(result).read_bytes() == versions[-1].encode()
        assert downloads == versions[1:]
    assert seed.read_bytes() == b"installed business database"


def test_vp_download_falls_back_to_full_when_no_base(monkeypatch, tmp_path):
    """无 delta 基线时，使用已验证的 full asset，不让第二个下载器重读 feed。"""
    delta = vb.VelopackAsset(
        package_id="CostFlow", version="2.1.18", asset_type="Delta", file_name="d.nupkg", size=20
    )
    chk = vb.VelopackCheckResult(
        current_version="2.1.16",
        latest_version="2.1.18",
        available=True,
        delta_asset=delta,
        full_asset=vb.VelopackAsset(
            package_id="CostFlow",
            version="2.1.18",
            asset_type="Full",
            file_name="CostFlow-2.1.18-full.nupkg",
            size=4,
            sha256=hashlib.sha256(b"full").hexdigest(),
        ),
        all_assets=[delta],
    )
    monkeypatch.setattr(vb, "vp_check", lambda *a, **k: chk)
    monkeypatch.setattr(vb, "_find_base_full_for_delta", lambda assets, latest: None)  # 无基线

    def fake_download(base, asset, odir, progress, timeout):
        assert asset is chk.full_asset
        path = os.path.join(odir, asset.file_name)
        with open(path, "wb") as fh:
            fh.write(b"full")
        return path

    monkeypatch.setattr(vb, "_download_asset_httpx", fake_download)
    out = tmp_path / "o2"
    out.mkdir()
    nupkg = vb.vp_download("http://srv", output_dir=str(out))
    assert nupkg.endswith("full.nupkg")


# ============================================================================
# vp_spawn_apply / vp_apply_and_restart (apply 参数构造 + spawn/exit 拆分)
# ============================================================================


def _captured_popen(monkeypatch):
    """mock subprocess.Popen, 返回收集被调用 (argv, kwargs) 的 list — 不真起子进程."""
    calls = []

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return mock.MagicMock()

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    return calls


def test_vp_spawn_apply_includes_waitpid_and_no_silent_by_default(monkeypatch, tmp_path):
    """默认 silent=False → 不含 --silent (让 Velopack 显进度窗); 传 wait_pid → 含 --waitPid <pid>."""
    install_root = _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")
    nupkg = tmp_path / "App-2.0.0-full.nupkg"
    nupkg.write_bytes(b"pkg")
    calls = _captured_popen(monkeypatch)

    vb.vp_spawn_apply(str(nupkg), wait_pid=4242)

    assert len(calls) == 1
    args = calls[0][0]
    assert args[0].endswith("Update.exe")
    assert "apply" in args
    assert "--waitPid" in args
    assert args[args.index("--waitPid") + 1] == "4242"
    assert "--silent" not in args  # ★默认显示进度窗 (盖换码 13 秒)
    # nupkg 已 copy 到 packages/
    assert os.path.isfile(os.path.join(install_root, "packages", "App-2.0.0-full.nupkg"))


def test_vp_spawn_apply_silent_true_adds_silent_no_waitpid(monkeypatch, tmp_path):
    """silent=True → 含 --silent; 没传 wait_pid → 不含 --waitPid."""
    _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")
    nupkg = tmp_path / "App-2.0.0-full.nupkg"
    nupkg.write_bytes(b"pkg")
    calls = _captured_popen(monkeypatch)

    vb.vp_spawn_apply(str(nupkg), silent=True)

    args = calls[0][0]
    assert "--silent" in args
    assert "--waitPid" not in args


def test_vp_spawn_apply_elevates_when_install_root_is_not_writable(monkeypatch, tmp_path):
    install_root = _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")
    nupkg = tmp_path / "App-2.0.0-full.nupkg"
    nupkg.write_bytes(b"pkg")
    monkeypatch.setattr(vb, "_apply_requires_elevation", lambda root, packages: True)
    calls = []

    def fake_spawn(args, *, cwd, elevated):
        calls.append((args, cwd, elevated))

    monkeypatch.setattr(vb, "_spawn_update_process", fake_spawn)

    vb.vp_spawn_apply(str(nupkg), wait_pid=4242)

    assert len(calls) == 1
    args, cwd, elevated = calls[0]
    assert cwd == install_root
    assert elevated is True
    assert args[0].endswith("Update.exe")
    assert args[args.index("--package") + 1] == str(nupkg)
    assert args[args.index("--waitPid") + 1] == "4242"
    assert not os.path.exists(os.path.join(install_root, "packages", nupkg.name))


def test_vp_spawn_apply_returns_without_exiting(monkeypatch, tmp_path):
    """vp_spawn_apply 正常返回 (不 os._exit) — 这是它和 vp_apply_and_restart 的根本区别."""
    _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")
    nupkg = tmp_path / "App-2.0.0-full.nupkg"
    nupkg.write_bytes(b"pkg")
    _captured_popen(monkeypatch)
    # 能执行到下一行断言即证明它返回了 (没 os._exit)
    assert vb.vp_spawn_apply(str(nupkg)) is None


def test_vp_spawn_apply_raises_not_velopack_when_source_run(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.frozen", False, raising=False)
    nupkg = tmp_path / "x.nupkg"
    nupkg.write_bytes(b"pkg")
    with pytest.raises(vb.NotVelopackInstalled):
        vb.vp_spawn_apply(str(nupkg))


def test_vp_spawn_apply_raises_when_nupkg_missing(monkeypatch, tmp_path):
    _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")
    with pytest.raises(vb.UpdateApplyFailed):
        vb.vp_spawn_apply(str(tmp_path / "nonexistent.nupkg"))


def test_vp_spawn_apply_rejects_raw_delta(monkeypatch, tmp_path):
    _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")
    nupkg = tmp_path / "App-2.0.0-delta.nupkg"
    nupkg.write_bytes(b"pkg")

    with pytest.raises(vb.UpdateApplyFailed, match="raw delta"):
        vb.vp_spawn_apply(str(nupkg))


def test_vp_apply_and_restart_calls_spawn_with_self_pid_then_exits(monkeypatch, tmp_path):
    """兼容包装: 调 vp_spawn_apply(wait_pid=自身 PID) 后 os._exit(0)."""
    _setup_velopack_env(monkeypatch, tmp_path, "1.0.0")
    nupkg = tmp_path / "App-2.0.0-full.nupkg"
    nupkg.write_bytes(b"pkg")

    spawned = {}

    def fake_spawn(path, **kwargs):
        spawned["path"] = path
        spawned["kwargs"] = kwargs

    monkeypatch.setattr(vb, "vp_spawn_apply", fake_spawn)
    monkeypatch.setattr("time.sleep", lambda *_: None)

    exited = {}

    def fake_exit(code):
        exited["code"] = code
        raise SystemExit(code)  # 模拟 os._exit 终止流程, 好让测试断言

    monkeypatch.setattr("os._exit", fake_exit)

    with pytest.raises(SystemExit):
        vb.vp_apply_and_restart(str(nupkg))

    assert spawned["path"] == str(nupkg)
    assert spawned["kwargs"].get("wait_pid") == os.getpid()
    assert exited["code"] == 0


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
