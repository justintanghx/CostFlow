"""Velopack 桥接层 — 把 vpk CLI + Update.exe 包装成 CostFlow 用得舒服的 Python API.

# 大白话
取代 ``update_apply.py`` 里 360 行手糊 cmd 批处理 helper / marker / fail-loud 体系. Velopack 接管:
- 检查更新: HTTP 拉 ``releases.win.json``, 解析 Asset 列表对比本地版本
- 下载更新: spawn ``vpk download http``, 把最新 nupkg 拉到本地
- 应用更新: copy nupkg 到 ``install\\packages\\``, spawn ``Update.exe apply``, ``os._exit(0)``

# 边界
- 仅在 frozen (PyInstaller) + Velopack 安装环境下生效. 源码运行 / Inno Setup 老安装 → 抛 ``NotVelopackInstalled``
- 业务规则 (7 天宽限期 / 只读兜底 / 版本闸 / 缓存) 由调用方 (``update_checker.py``) 包装, 本模块只做 IO
- 失败模式分级: 网络 / 文件锁 / 版本不兼容 — 每个有独立异常类型, 让 UI 分别处理

详见 docs/VELOPACK_CLI.md 关于 Velopack 1.2.0 实测笔记.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field

from . import github_channel


def log_update_phase(msg: str) -> None:
    """升级链每个阶段写一行带时间戳的日志到 %APPDATA%\\CostFlow\\update.log。

    ★为什么要这个: owner 反复栽在"更新到底走到哪一步"看不见, 只能靠我截图(慢且不可信)。
    在代码里埋阶段日志后, 从点更新→下载→apply spawn→os._exit→(新版 boot.log) 整条链
    每一步都有 ``HH:MM:SS pid=<pid> <msg>`` 留痕。配合 boot.log(新版启动)能从日志完整复盘,
    不再依赖截图。永不抛 (日志失败绝不能拖累升级本身)。
    """
    try:
        from datetime import datetime

        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        log_dir = os.path.join(appdata, "CostFlow")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "update.log")
        # rotate: 超 128KB 截尾 32KB
        try:
            if os.path.isfile(log_path) and os.path.getsize(log_path) > 128 * 1024:
                with open(log_path, "rb") as fh:
                    fh.seek(-32 * 1024, 2)
                    tail = fh.read()
                with open(log_path, "wb") as fh:
                    fh.write(b"[rotated]\n")
                    fh.write(tail)
        except Exception:  # noqa: BLE001
            pass
        line = f"{datetime.now().isoformat(timespec='seconds')} pid={os.getpid()} {msg}\n"
        with open(log_path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(line)
    except Exception:  # noqa: BLE001
        pass


class VelopackError(Exception):
    """Velopack 桥接层基类异常."""


class NotVelopackInstalled(VelopackError):
    """当前进程不是 Velopack 安装的 (源码运行 / Inno Setup 旧安装)."""


class VpkNotFound(VelopackError):
    """vpk CLI 找不到 (.NET tool 没装 / PATH 不对)."""


class UpdateCheckFailed(VelopackError):
    """检查更新失败 (网络 / 解析 / 服务器返回奇怪东西)."""


class UpdateDownloadFailed(VelopackError):
    """下载更新失败 (网络中断 / 校验失败 / 磁盘满)."""


class UpdateApplyFailed(VelopackError):
    """应用更新失败 (文件锁 / 路径错 / Update.exe 异常)."""


_ASSET_FILE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.nupkg", re.IGNORECASE)
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
_ASSET_VERSION_RE = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)


def _validated_asset_file_name(value: object) -> str:
    file_name = str(value or "").strip()
    if (
        len(file_name) > 255
        or ".." in file_name
        or _ASSET_FILE_NAME_RE.fullmatch(file_name) is None
    ):
        raise ValueError("update asset FileName must be one safe .nupkg basename")
    return file_name


def _validated_asset_size(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("update asset Size must be a positive integer")
    return value


def _validated_asset_version(value: object) -> str:
    version = str(value or "").strip()
    if _ASSET_VERSION_RE.fullmatch(version) is None:
        raise ValueError("update asset Version must be a valid semantic version")
    return version


def _validated_asset_sha256(value: object) -> str:
    digest = str(value or "").strip().lower()
    if _SHA256_RE.fullmatch(digest) is None:
        raise ValueError("update asset SHA256 must be 64 hexadecimal characters")
    return digest


@dataclass
class VelopackAsset:
    """``releases.win.json`` 里每条 Asset 的 Python 视图."""

    package_id: str
    version: str
    asset_type: str  # "Full" or "Delta"
    file_name: str
    size: int
    sha256: str = ""
    sha1: str = ""
    content_digest: dict | None = None
    parts: list[dict] | None = None

    @classmethod
    def from_dict(cls, d: dict) -> VelopackAsset:
        from costflow.services.package_content import validated_content_digest

        package_id = str(d.get("PackageId", "") or "").strip()
        raw_version = str(d.get("Version", "") or "").strip()
        asset_type = str(d.get("Type", "") or "").strip()
        if not package_id or not raw_version or asset_type.lower() not in {"full", "delta"}:
            raise ValueError("update asset identity is incomplete or unsupported")
        version = _validated_asset_version(raw_version)
        return cls(
            package_id=package_id,
            version=version,
            asset_type=asset_type,
            file_name=_validated_asset_file_name(d.get("FileName")),
            size=_validated_asset_size(d.get("Size")),
            sha256=_validated_asset_sha256(d.get("SHA256")),
            sha1=str(d.get("SHA1", "") or "").strip().lower(),
            parts=d.get("Parts"),
            content_digest=validated_content_digest(d.get("ContentDigest")),
        )


@dataclass
class VelopackCheckResult:
    """``vp_check`` 返回的轻量结构. 适合给 UI 直接显示."""

    current_version: str
    latest_version: str
    available: bool
    delta_asset: VelopackAsset | None = None
    full_asset: VelopackAsset | None = None
    all_assets: list[VelopackAsset] = field(default_factory=list)

    @property
    def preferred_asset(self) -> VelopackAsset | None:
        """优先选 delta (更小), 没 delta 才用 full."""
        return self.delta_asset or self.full_asset


# ============================================================================
# 路径解析: install root / Update.exe / packages dir / current sq.version
# ============================================================================


def velopack_install_root() -> str | None:
    """Velopack 安装根 (含 Update.exe + packages\\ + current\\). 非 Velopack 安装返 None.

    Velopack 装在 ``%LOCALAPPDATA%\\<AppName>\\``, 当前 exe 在 ``current\\`` 子目录.
    """
    if not getattr(sys, "frozen", False):
        return None
    exe = os.path.abspath(sys.executable)
    current_dir = os.path.dirname(exe)
    if os.path.basename(current_dir).lower() != "current":
        return None  # 不是 Velopack 安装的 (装在别处, e.g., Inno Setup)
    install_root = os.path.dirname(current_dir)
    if not os.path.isfile(os.path.join(install_root, "Update.exe")):
        return None
    return install_root


def is_velopack_installed() -> bool:
    """快速检查: 当前进程是 Velopack 装的吗?"""
    return velopack_install_root() is not None


def velopack_current_version() -> str | None:
    """读 ``current\\sq.version`` XML, 返 ``<version>`` 内容. 读不到返 None."""
    root = velopack_install_root()
    if not root:
        return None
    sq = os.path.join(root, "current", "sq.version")
    if not os.path.isfile(sq):
        return None
    try:
        tree = ET.parse(sq)
        node = tree.find(".//{http://schemas.microsoft.com/packaging/2010/07/nuspec.xsd}version")
        if node is None:
            node = tree.find(".//version")
        return node.text.strip() if node is not None and node.text else None
    except Exception:
        return None


def vpk_executable() -> str:
    """找 vpk CLI. 找不到抛 VpkNotFound.

    vpk 装在 ``%USERPROFILE%\\.dotnet\\tools\\vpk.exe`` (默认 dotnet tool 路径).
    """
    candidates = [
        os.path.join(os.environ.get("USERPROFILE", ""), ".dotnet", "tools", "vpk.exe"),
        shutil.which("vpk"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    raise VpkNotFound(
        "vpk CLI not found. Install with: dotnet tool install -g vpk (needs .NET 8 SDK)."
    )


# ============================================================================
# vp_check — 检查远程是否有新版
# ============================================================================


def vp_check(
    url: str,
    *,
    channel: str = "win",
    timeout: float = 15.0,
) -> VelopackCheckResult:
    """查 ``<url>/releases.win.json``, 解析 Assets, 对比本地版本判定有无新版.

    ★为什么不直接调 vpk download / Update.exe check: Update.exe 没有 check (只 apply),
    vpk download 强制下载. 我们只想"看看有没有新版", 用 httpx 拉 JSON 最轻量.

    ★失败模式分级:
    - NotVelopackInstalled: 调用方应不显示更新 UI
    - UpdateCheckFailed: 网络问题 / 服务器返回坏数据 → 走 update_checker 的 7 天宽限期路径

    Args:
        url: COS 等 HTTP 服务根 (不带 /releases.win.json 后缀).
        channel: Velopack channel (默认 win, 多平台时分开).
        timeout: HTTP 请求超时 (秒).

    Returns:
        VelopackCheckResult 含 current/latest/available/assets.

    Raises:
        NotVelopackInstalled: 当前进程不是 Velopack 装的.
        UpdateCheckFailed: 网络 / 解析失败.
    """
    if not is_velopack_installed():
        raise NotVelopackInstalled("Current process is not Velopack-installed.")

    current_ver = velopack_current_version()
    if not current_ver:
        raise UpdateCheckFailed("Cannot read current sq.version.")

    json_url = url.rstrip("/") + f"/releases.{channel}.json"
    try:
        import httpx

        if github_channel.is_channel(url):
            try:
                data = github_channel.validate(github_channel.fetch(timeout))
            except (httpx.TimeoutException, httpx.NetworkError, github_channel.ChannelUnavailable):
                raise github_channel.ChannelUnavailable() from None
        else:
            resp = httpx.get(
                json_url,
                timeout=timeout,
                follow_redirects=True,
                headers={"Cache-Control": "no-cache"},
            )
            resp.raise_for_status()
            data = resp.json()
    except github_channel.ChannelUnavailable:
        raise
    except Exception as e:
        if github_channel.is_channel(url):
            raise UpdateCheckFailed("GitHub release check failed.") from None
        raise UpdateCheckFailed(f"Failed to fetch {json_url}: {e}") from e

    assets_raw = data.get("Assets") or []
    if not isinstance(assets_raw, list):
        raise UpdateCheckFailed(
            f"releases.{channel}.json 'Assets' is not a list: {type(assets_raw).__name__}"
        )

    try:
        if any(not isinstance(asset, dict) for asset in assets_raw):
            raise ValueError("every update asset must be an object")
        assets = [VelopackAsset.from_dict(a) for a in assets_raw]
    except (TypeError, ValueError) as exc:
        raise UpdateCheckFailed("The update feed contains invalid asset metadata.") from exc
    if not assets:
        return VelopackCheckResult(
            current_version=current_ver,
            latest_version=current_ver,
            available=False,
            all_assets=[],
        )

    # 用 SemVer 比较找最高版本 (复用 updater.is_newer)
    from .updater import is_newer

    versions_seen = {a.version for a in assets}
    latest = max(
        versions_seen,
        key=lambda v: tuple(int(x) if x.isdigit() else 0 for x in v.split("-")[0].split(".")),
    )
    # 但实际"latest"应该用真 SemVer 比较 — 用 is_newer 选最高
    for v in versions_seen:
        if is_newer(v, latest):
            latest = v

    delta_for_latest: VelopackAsset | None = None
    full_for_latest: VelopackAsset | None = None
    for a in assets:
        if a.version != latest:
            continue
        if a.asset_type.lower() == "delta":
            delta_for_latest = a
        elif a.asset_type.lower() == "full":
            full_for_latest = a

    return VelopackCheckResult(
        current_version=current_ver,
        latest_version=latest,
        available=is_newer(latest, current_ver),
        delta_asset=delta_for_latest,
        full_asset=full_for_latest,
        all_assets=assets,
    )


# ============================================================================
# vp_download — 下载 nupkg 到本地暂存目录 (优先 delta 增量)
# ============================================================================


def _velopack_packages_dir() -> str | None:
    root = velopack_install_root()
    return os.path.join(root, "packages") if root else None


def _base_full_present(current_version: str) -> bool:
    """delta 应用需要"当前版本的 full nupkg"在 packages/ 里 (Velopack 装好后会留一份)。
    没有基线 full 就不能只下 delta(无法重建), 必须退回下 full。"""
    pkgs = _velopack_packages_dir()
    if not pkgs or not os.path.isdir(pkgs) or not current_version:
        return False
    try:
        for fn in os.listdir(pkgs):
            low = fn.lower()
            if low.endswith("-full.nupkg") and current_version in fn:
                return True
    except OSError:
        return False
    return False


def _velopack_log_path() -> str:
    """Velopack patch/apply 自身日志落到 %APPDATA%\\CostFlow\\velopack.log (--log), 让失败可查。

    ★2026-06-28 教训: apply/patch 之前 Popen 用 DEVNULL 且不传 --log, 一旦 delta apply 失败
    (shasum/patch 失败), 失败原因无任何落盘, 完全黑盒(本机连 Velopack .log 都搜不到)。
    """
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    log_dir = os.path.join(appdata, "CostFlow")
    try:
        os.makedirs(log_dir, exist_ok=True)
    except OSError:
        pass
    return os.path.join(log_dir, "velopack.log")


def _path_under_program_files(path: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        apath = os.path.abspath(path).lower()
        roots = [
            os.environ.get("ProgramFiles", ""),
            os.environ.get("ProgramFiles(x86)", ""),
            os.environ.get("ProgramW6432", ""),
        ]
        for root in roots:
            if root and apath.startswith(os.path.abspath(root).lower() + os.sep):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _directory_user_writable(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".costflow-write-test-", dir=path)
        os.close(fd)
        os.remove(probe)
        return True
    except Exception:  # noqa: BLE001
        return False


def _apply_requires_elevation(install_root: str, packages_dir: str) -> bool:
    if sys.platform != "win32":
        return False
    if _path_under_program_files(install_root):
        return True
    return not _directory_user_writable(packages_dir)


def _shell_execute_runas(exe_path: str, params: str, cwd: str) -> None:
    import ctypes

    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe_path, params, cwd, 1)
    if rc <= 32:
        raise UpdateApplyFailed(f"ShellExecuteW runas failed: code={rc}")


def _spawn_update_process(args: list[str], *, cwd: str, elevated: bool) -> None:
    if elevated:
        if sys.platform != "win32":
            raise UpdateApplyFailed("elevated apply is only supported on Windows")
        _shell_execute_runas(args[0], subprocess.list2cmdline(args[1:]), cwd)
        return
    creation = 0
    if sys.platform == "win32":
        creation = subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000  # CREATE_NO_WINDOW
    subprocess.Popen(
        args,
        close_fds=True,
        creationflags=creation,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _find_base_full_for_delta(all_assets, latest_version: str):
    """★delta 的基线 = feed 里版本 **低于 latest 的最高 full**(Velopack delta 总相对紧邻上一版算)。
    返回 ``(base_version, packages 里那个 base full 的绝对路径)``; 基线 full 不在本地 packages → None。

    ★2026-06-28 修真 bug: 旧 ``_base_full_present`` 只查"有没有 current_version 的 full", 但 delta 的
    真实基线未必 == current(实测本机 current=2.1.16 而 2.1.18-delta 基线=2.1.17), 导致放行了必败的
    delta(apply 时基线不符 → 失败 → 不重启 = owner 报的"没自动打开")。这里改成按 delta **真实基线版本**
    找 full, 找不到就回退下整包。
    """
    from .updater import is_newer

    pkgs = _velopack_packages_dir()
    if not pkgs or not os.path.isdir(pkgs) or not latest_version:
        return None
    base_ver = None
    for a in all_assets or []:
        if a.asset_type.lower() == "full" and is_newer(latest_version, a.version):
            if base_ver is None or is_newer(a.version, base_ver):
                base_ver = a.version
    if not base_ver:
        return None
    try:
        for fn in os.listdir(pkgs):
            if fn.lower().endswith("-full.nupkg") and base_ver in fn:
                return (base_ver, os.path.join(pkgs, fn))
    except OSError:
        return None
    return None


def _download_asset_httpx(
    base_url: str,
    asset: VelopackAsset,
    output_dir: str,
    on_progress: Callable[[int, int], None] | None,
    timeout: float,
) -> str:
    """直接 httpx 流式下载指定 asset(delta 或 full) + 校验 SHA256。返回 nupkg 路径。

    ★为什么自己下而不用 vpk download: vpk download 1.2.0 总抓 full(见 VELOPACK_CLI.md caveat),
    要拿 delta(~5-20MB 而非 ~237MB)必须自己按 releases.win.json 里的 file_name 拉。
    """
    import hashlib

    import httpx

    try:
        file_name = _validated_asset_file_name(asset.file_name)
        expected_size = _validated_asset_size(asset.size)
        expected_sha256 = _validated_asset_sha256(asset.sha256)
    except ValueError as exc:
        raise UpdateDownloadFailed("The update feed contains invalid asset metadata.") from exc

    asset_url = base_url.rstrip("/") + "/" + file_name
    output_root = os.path.realpath(output_dir)
    dest = os.path.realpath(os.path.join(output_root, file_name))
    if os.path.dirname(dest) != output_root:
        raise UpdateDownloadFailed("The update asset path escapes the download directory.")
    if github_channel.is_channel(base_url):
        try:
            return github_channel.download(asset, dest, on_progress, timeout)
        except (ValueError, OSError, httpx.HTTPError):
            raise UpdateDownloadFailed("GitHub package download or verification failed.") from None
    tmp = dest + ".part"
    if os.path.isfile(tmp):
        os.remove(tmp)
    done = 0
    h = hashlib.sha256()
    with httpx.stream("GET", asset_url, timeout=timeout, follow_redirects=True) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length", str(asset.size or 0)) or 0)
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=1 << 20):
                fh.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if on_progress:
                    try:
                        on_progress(done, total)
                    except Exception:  # noqa: BLE001 — 进度回调失败不致命
                        pass
    if done != expected_size or h.hexdigest().lower() != expected_sha256:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise UpdateDownloadFailed(f"Size or SHA256 mismatch for {file_name}")
    os.replace(tmp, dest)
    return dest


def _asset_sha256_matches(path: str, asset: VelopackAsset | None) -> bool:
    if not asset:
        return False
    try:
        import hashlib

        expected_size = _validated_asset_size(asset.size)
        expected_sha256 = _validated_asset_sha256(asset.sha256)
        if os.path.getsize(path) != expected_size:
            return False
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest().lower() == expected_sha256
    except (OSError, ValueError):
        return False


def _reconstructed_asset_matches(path: str, asset: VelopackAsset | None) -> bool:
    """A rebuilt ZIP may differ only in its non-content container metadata."""
    import zipfile

    if _asset_sha256_matches(path, asset):
        return True
    from costflow.services.package_content import package_content_digest, validated_content_digest

    expected = validated_content_digest(asset.content_digest) if asset else None
    if expected is None or asset.asset_type.lower() != "full":
        return False
    try:
        return package_content_digest(path) == expected
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        return False


def _reconstruct_delta(base_ver, base_full, delta_path, target, output_dir):
    """Rebuild and verify local files on the download worker, at the speed of the disk."""
    root = velopack_install_root()
    update_exe = os.path.join(root, "Update.exe") if root else ""
    safe_version = _validated_asset_version(target.version)
    recon_full = os.path.join(output_dir, f"CostFlow-{safe_version}-full.nupkg")
    log_update_phase(
        f"vp_download delta got {os.path.basename(delta_path)}; "
        f"patch base={base_ver} → reconstruct full"
    )
    creation_flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    pr = subprocess.run(
        [
            update_exe, "--verbose", "--log", _velopack_log_path(),
            "patch", "--old", base_full, "--delta", delta_path,
            "--output", recon_full,
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creation_flags,
    )
    if pr.returncode == 0 and os.path.isfile(recon_full):
        try:
            _sz = os.path.getsize(recon_full)
        except OSError:
            _sz = -1
        if _reconstructed_asset_matches(recon_full, target):
            log_update_phase(
                f"vp_download DONE (verified delta→full) {os.path.basename(recon_full)} "
                f"size={_sz} base={base_ver}"
            )
            return recon_full
        log_update_phase(
            f"vp_download delta patch content verification failed size={_sz} "
            "reconstructed contents were rejected"
        )
    log_update_phase(
        f"vp_download delta patch FAILED rc={pr.returncode}; "
        f"stderr={(pr.stderr or '')[-300:]}"
    )
    return None


def _download_installed_edition_updates(url, checked, output_dir, on_progress, timeout):
    """Reconstruct skipped releases from verified deltas without fetching another seed."""
    from .updater import is_newer, parse_version

    packages = _velopack_packages_dir()
    if checked.full_asset is None or not packages:
        raise UpdateDownloadFailed("The installed edition has no matching update package directory.")
    assets = [item for item in checked.all_assets if item.package_id == checked.full_asset.package_id]
    full = {item.version: item for item in assets if item.asset_type.lower() == "full"}
    delta = {item.version: item for item in assets if item.asset_type.lower() == "delta"}
    current = full.get(checked.current_version)
    if current is None:
        raise UpdateDownloadFailed("The update feed is missing the installed version's delta baseline.")
    names = (_validated_asset_file_name(current.file_name),
             f"CostFlow-{_validated_asset_version(current.version)}-full.nupkg")
    base = next((path for name in dict.fromkeys(names)
                 if _reconstructed_asset_matches(path := os.path.join(packages, name), current)), None)
    if base is None:
        raise UpdateDownloadFailed("The local update baseline could not be verified. Your local data remains available.")
    versions = sorted((v for v in full if is_newer(v, current.version)), key=parse_version)
    if not versions or versions[-1] != checked.latest_version or any(v not in delta for v in versions):
        raise UpdateDownloadFailed("An incremental software update is pending. Your local data remains available.")
    with tempfile.TemporaryDirectory(prefix="edition-deltas-", dir=output_dir) as stage:
        for version in versions:
            patch = _download_asset_httpx(url, delta[version], stage, on_progress, timeout)
            destination = output_dir if version == checked.latest_version else stage
            rebuilt = _reconstruct_delta(current.version, base, patch, full[version], destination)
            if not rebuilt:
                raise UpdateDownloadFailed("Incremental software update verification failed. Your local data remains available.")
            os.remove(patch)
            if os.path.dirname(base) == stage:
                os.remove(base)
            current, base = full[version], rebuilt
    return base


def vp_download(
    url: str,
    *,
    output_dir: str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    timeout: float = 300.0,
    prefer_delta: bool = True,
) -> str:
    """下载 latest nupkg 到 ``output_dir``, 返回下好的 nupkg 路径.

    ★2026-06-25 增量优化(owner 要求): 优先下 delta 增量包(~5-20MB)而非 full(~237MB)。
    条件 = releases.win.json 里 latest 有 delta 资产 且 本地 packages/ 有当前版本的基线 full。
    任何一条不满足(无 delta / 无基线 / delta 下载失败)→ 下载同一份已验证 feed 的 full。
    delta 包由 Velopack apply 配合 packages/ 里的基线 full 重建(Velopack 核心能力)。

    Args:
        url: HTTP 源根 URL.
        output_dir: 下到哪 (默认: %TEMP%\\costflow_velopack_<random>\\)
        on_progress: 进度回调 (done_bytes, total_bytes). delta 路径走 httpx 有真实进度;
                     full 回退路径走 vpk CLI 无结构化进度.
        timeout: 下载超时 (秒).
        prefer_delta: 是否优先尝试 delta. 默认 True.

    Returns:
        下好的 nupkg 文件完整路径 (delta 或 full).

    Raises:
        UpdateDownloadFailed.
    """
    if not output_dir:
        output_dir = tempfile.mkdtemp(prefix="costflow_velopack_")
    os.makedirs(output_dir, exist_ok=True)
    log_update_phase(f"vp_download START url={url} out={output_dir} prefer_delta={prefer_delta}")

    # 先解析并验证一次 feed。远端 FileName 绝不能未经验证交给本地文件系统或第二个下载器。
    try:
        chk = vp_check(url)
    except (UpdateCheckFailed, github_channel.ChannelUnavailable) as exc:
        raise UpdateDownloadFailed("The update feed could not be validated.") from exc

    from .packaged_business_database import activated_database_path

    if activated_database_path().is_file():
        return _download_installed_edition_updates(url, chk, output_dir, on_progress, timeout)

    # ★增量路径: 有 delta + 本地有基线 full → httpx 直拉 delta (~5-20MB)。失败即回退 full。
    if prefer_delta:
        try:
            base = (
                _find_base_full_for_delta(chk.all_assets, chk.latest_version)
                if chk.delta_asset
                else None
            )
            if chk.delta_asset and base:
                base_ver, base_full = base
                delta_path = _download_asset_httpx(
                    url, chk.delta_asset, output_dir, on_progress, timeout
                )
                reconstructed = _reconstruct_delta(base_ver, base_full, delta_path, chk.full_asset, output_dir)
                if reconstructed:
                    return reconstructed
            else:
                log_update_phase(
                    f"vp_download delta skip (delta_asset={bool(chk.delta_asset)} "
                    f"base_full={'yes' if base else 'no'}) → full"
                )
            if chk.full_asset:
                log_update_phase(
                    f"vp_download direct full asset {chk.full_asset.file_name} before vpk fallback"
                )
                return _download_asset_httpx(url, chk.full_asset, output_dir, on_progress, timeout)
        except Exception as e:  # noqa: BLE001 — delta 尝试失败一律回退 full, 不让用户卡死
            log_update_phase(f"vp_download delta attempt failed → full fallback: {e}")

    if not chk.full_asset:
        raise UpdateDownloadFailed("The validated update feed does not contain a full package.")
    log_update_phase(f"vp_download direct full asset {chk.full_asset.file_name}")
    return _download_asset_httpx(url, chk.full_asset, output_dir, on_progress, timeout)


# ============================================================================
# vp_apply_and_restart — 把下好的 nupkg 应用 + 重启
# ============================================================================


def vp_spawn_apply(
    nupkg_path: str,
    *,
    wait_pid: int | None = None,
    silent: bool = False,
    norestart: bool = False,
) -> None:
    """copy nupkg 到 install\\packages\\, spawn Update.exe apply。**只 spawn, 不 os._exit**。

    ★为什么把 spawn 和 exit 拆开 (2026-06-25 升级"全程可见提示"根治):
    owner 报障"升级时老版突然关闭, 没有任何弹窗告知在更新, 然后空白十几秒"。根因是老版
    ``os._exit(0)`` 立刻把窗口杀掉, 而 Update.exe 解压换码那 ~13 秒屏幕上没有任何窗口。
    修法 = 让调用方 (main_window.on_finished) 控制退出时机: 复用本就在屏的下载进度框
    (改文案"正在安装更新…"+不确定转圈), 再 spawn 本函数, 再延迟几秒 os._exit, 让 Velopack
    自己的进度窗在我们退出前就画到屏上。

    ★``wait_pid`` 是关键原语 (Velopack 1.2.0 ``Update.exe apply --waitPid <PID>`` 实测支持):
    传入则 Update.exe **先把进度窗画到屏上, 然后等该 PID 退出, 才去换 current/**。于是顺序
    天然保证 —— 窗先出现 → 我们再 os._exit → 它才动文件锁。这正是 Velopack SDK 内部
    ``ApplyUpdatesAndRestart`` 同款做法, 既解决文件锁 (运行中的 exe 锁住 current/) 又消除空窗。

    ★``silent`` 默认 False: 不加 --silent → Velopack 显示自带 apply 进度窗 (盖住换码 13 秒)。

    Raises:
        NotVelopackInstalled / UpdateApplyFailed.

    Note:
        本函数 **正常返回** (不退出进程)。调用方负责在合适时机 os._exit。
    """
    root = velopack_install_root()
    if not root:
        raise NotVelopackInstalled()
    if not os.path.isfile(nupkg_path):
        raise UpdateApplyFailed(f"nupkg not found: {nupkg_path}")
    if os.path.basename(nupkg_path).lower().endswith("-delta.nupkg"):
        raise UpdateApplyFailed("refusing to apply raw delta package; expected full nupkg")

    packages_dir = os.path.join(root, "packages")
    elevated = _apply_requires_elevation(root, packages_dir)
    target = os.path.abspath(nupkg_path)
    if not elevated:
        try:
            os.makedirs(packages_dir, exist_ok=True)
        except Exception as e:  # noqa: BLE001
            log_update_phase(f"vp_spawn_apply packages mkdir failed; elevating apply: {e}")
            elevated = True
    if not elevated:
        target = os.path.join(packages_dir, os.path.basename(nupkg_path))
        try:
            if os.path.abspath(nupkg_path) != os.path.abspath(target):
                shutil.copy2(nupkg_path, target)
        except Exception as e:  # noqa: BLE001
            log_update_phase(f"vp_spawn_apply package copy failed; elevating apply: {e}")
            elevated = True
            target = os.path.abspath(nupkg_path)

    update_exe = os.path.join(root, "Update.exe")
    # ★2026-06-28 可观测性: 加 --verbose --log 让 Velopack apply 失败原因落盘(之前 DEVNULL 无 --log,
    # delta apply 失败全黑盒)。--verbose/--log/--silent 是全局选项放 apply 前; --package/--waitPid/
    # --norestart 是 apply 子命令选项放 apply 后(顺序按 Update.exe --help)。
    args = [update_exe, "--verbose", "--log", _velopack_log_path()]
    if silent:
        args.append("--silent")
    args += ["apply", "--package", target]
    if wait_pid is not None:
        args += ["--waitPid", str(int(wait_pid))]
    if norestart:
        args.append("--norestart")
    log_update_phase(
        f"vp_spawn_apply Popen waitPid={wait_pid} silent={silent} norestart={norestart} "
        f"elevated={elevated} pkg={os.path.basename(target)}"
    )

    try:
        _spawn_update_process(args, cwd=root, elevated=elevated)
    except Exception as e:  # noqa: BLE001
        log_update_phase(f"vp_spawn_apply FAIL spawn Update.exe: {e}")
        raise UpdateApplyFailed(f"Failed to spawn Update.exe: {e}") from e


def vp_apply_and_restart(
    nupkg_path: str,
    *,
    silent: bool = False,
    norestart: bool = False,
) -> None:
    """兼容包装: spawn Update.exe apply (--waitPid 自身) 后立即 os._exit(0)。

    ★给"不便接 UI 遮罩窗"的旧调用点用。新的 on_finished 流程直接调 ``vp_spawn_apply``
    + Qt 遮罩窗 + 延迟 os._exit (见 main_window)。本函数保留传入 wait_pid=自身 PID:
    让 Velopack 进度窗在我们退出前先画出来, 比裸 os._exit 体验好。

    Note:
        这个函数**永不返回** (成功时 os._exit, 失败时抛异常)。
    """
    vp_spawn_apply(nupkg_path, wait_pid=os.getpid(), silent=silent, norestart=norestart)

    # 给 Update.exe 一点时间真正起来 + 画出进度窗 (修过 race window 的教训)
    import time

    time.sleep(0.5)
    log_update_phase("vp_apply_and_restart os._exit(0) — 老版退出, Update.exe 接管换码+重启")
    # 硬退出: 不走 Qt closeEvent / atexit, 避免 daemon 线程 / 单实例锁拖住进程的老坑
    os._exit(0)


# ============================================================================
# 诊断: 状态字符串供 boot.log 用
# ============================================================================


def velopack_status_str() -> str:
    """给 _write_boot_log() 用. 返回简短状态字符串. 永不抛."""
    try:
        root = velopack_install_root()
        if not root:
            return "not_velopack"
        ver = velopack_current_version() or "unknown"
        packages_dir = os.path.join(root, "packages")
        n_packages = 0
        if os.path.isdir(packages_dir):
            n_packages = sum(1 for f in os.listdir(packages_dir) if f.endswith(".nupkg"))
        return f"velopack ver={ver} packages={n_packages}"
    except Exception:
        return "(error)"


__all__ = [
    "log_update_phase",
    "VelopackError",
    "NotVelopackInstalled",
    "VpkNotFound",
    "UpdateCheckFailed",
    "UpdateDownloadFailed",
    "UpdateApplyFailed",
    "VelopackAsset",
    "VelopackCheckResult",
    "velopack_install_root",
    "is_velopack_installed",
    "velopack_current_version",
    "vp_check",
    "vp_download",
    "vp_spawn_apply",
    "vp_apply_and_restart",
    "velopack_status_str",
]
