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
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field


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

    @classmethod
    def from_dict(cls, d: dict) -> VelopackAsset:
        return cls(
            package_id=d.get("PackageId", ""),
            version=d.get("Version", ""),
            asset_type=d.get("Type", ""),
            file_name=d.get("FileName", ""),
            size=int(d.get("Size", 0) or 0),
            sha256=d.get("SHA256", "") or "",
            sha1=d.get("SHA1", "") or "",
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

        resp = httpx.get(
            json_url,
            timeout=timeout,
            follow_redirects=True,
            headers={"Cache-Control": "no-cache"},
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        raise UpdateCheckFailed(f"Failed to fetch {json_url}: {e}") from e

    assets_raw = data.get("Assets") or []
    if not isinstance(assets_raw, list):
        raise UpdateCheckFailed(
            f"releases.{channel}.json 'Assets' is not a list: {type(assets_raw).__name__}"
        )

    assets = [VelopackAsset.from_dict(a) for a in assets_raw if isinstance(a, dict)]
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
# vp_download — 下载 nupkg 到本地暂存目录
# ============================================================================


def vp_download(
    url: str,
    *,
    output_dir: str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    timeout: float = 300.0,
) -> str:
    """下载 latest nupkg 到 ``output_dir``, 返回下好的 nupkg 路径.

    ★实现选择: 用 ``vpk download http`` CLI 而非自写 httpx + SHA256.
    Velopack CLI 自带签名校验 + 重试 + retry-after, 比手写靠谱.
    Caveat: vpk download 1.2.0 总下 full 而非 delta — 见 docs/VELOPACK_CLI.md.

    Args:
        url: HTTP 源根 URL.
        output_dir: 下到哪 (默认: %TEMP%\\costflow_velopack_<random>\\)
        on_progress: 进度回调 (done_bytes, total_bytes). vpk 1.2.0 没结构化进度,
                     这个参数预留以后用.
        timeout: subprocess 超时 (秒).

    Returns:
        下好的 nupkg 文件完整路径.

    Raises:
        VpkNotFound / UpdateDownloadFailed.
    """
    vpk = vpk_executable()
    if not output_dir:
        output_dir = tempfile.mkdtemp(prefix="costflow_velopack_")
    os.makedirs(output_dir, exist_ok=True)

    # ★2026-06-25 owner 报障黑窗根治: vpk download 是控制台程序, 不加 CREATE_NO_WINDOW
    # 会弹出黑色 cmd 窗口 (标题 vpk.exe 路径)。这是迁移 Velopack 时漏的 — 老 cmd helper 的
    # 黑窗修过了, 但 vpk 子进程没隐藏。CREATE_NO_WINDOW 让它在隐藏控制台跑, 全程无窗口。
    creation_flags = 0
    if sys.platform == "win32":
        creation_flags = 0x08000000  # CREATE_NO_WINDOW
    try:
        # vpk 1.2.0 不输出结构化进度. 用 capture_output 收日志便于错误诊断.
        result = subprocess.run(
            [vpk, "download", "http", "--url", url, "--outputDir", output_dir],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creation_flags,
        )
    except subprocess.TimeoutExpired as e:
        raise UpdateDownloadFailed(f"vpk download timed out after {timeout}s") from e
    except Exception as e:  # noqa: BLE001
        raise UpdateDownloadFailed(f"Failed to spawn vpk: {e}") from e

    if result.returncode != 0:
        raise UpdateDownloadFailed(
            f"vpk download exited {result.returncode}\n"
            f"stdout: {result.stdout[-500:]}\nstderr: {result.stderr[-500:]}"
        )

    # 找下好的 nupkg
    nupkgs = sorted(
        (os.path.join(output_dir, fn) for fn in os.listdir(output_dir) if fn.endswith(".nupkg")),
        key=os.path.getmtime,
        reverse=True,
    )
    if not nupkgs:
        raise UpdateDownloadFailed(
            f"vpk download succeeded but no .nupkg in {output_dir}\nstdout: {result.stdout[-300:]}"
        )
    return nupkgs[0]


# ============================================================================
# vp_apply_and_restart — 把下好的 nupkg 应用 + 重启
# ============================================================================


def vp_apply_and_restart(
    nupkg_path: str,
    *,
    silent: bool = False,
    norestart: bool = False,
) -> None:
    """copy nupkg 到 install\\packages\\, spawn Update.exe apply, 不等返回直接 os._exit.

    ★关键时序:
    1. Update.exe apply 是 detached process — Popen 立刻返回, app 必须自己 exit
    2. os._exit(0) 跳过 atexit / Qt destructors — 避免和手糊方案一样的 graceful quit 死锁
    3. Update.exe 看 app 进程退出后, 切 current/ 指针, 启新版

    Raises:
        NotVelopackInstalled / UpdateApplyFailed.

    Note:
        这个函数**永不返回** (成功时 os._exit, 失败时抛异常).
    """
    root = velopack_install_root()
    if not root:
        raise NotVelopackInstalled()
    if not os.path.isfile(nupkg_path):
        raise UpdateApplyFailed(f"nupkg not found: {nupkg_path}")

    packages_dir = os.path.join(root, "packages")
    os.makedirs(packages_dir, exist_ok=True)
    target = os.path.join(packages_dir, os.path.basename(nupkg_path))
    if os.path.abspath(nupkg_path) != os.path.abspath(target):
        try:
            shutil.copy2(nupkg_path, target)
        except Exception as e:  # noqa: BLE001
            raise UpdateApplyFailed(f"Failed to copy nupkg to packages: {e}") from e

    update_exe = os.path.join(root, "Update.exe")
    args = [update_exe, "apply", "--package", target]
    if silent:
        args.insert(2, "--silent")
    if norestart:
        args.insert(2, "--norestart")

    # detached Popen — 父死后子继续跑
    # ★2026-06-25 黑窗根治: 原用 DETACHED_PROCESS, 它让 Update.exe 的子命令各自弹可见控制台窗
    # (和老 cmd helper 同款坑)。改 CREATE_NO_WINDOW: Update.exe 及其全部子命令在隐藏控制台跑,
    # 用户全程看不到任何窗口。CREATE_NEW_PROCESS_GROUP 保留 (让子进程脱离父进程组, 父死不连累)。
    try:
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
    except Exception as e:  # noqa: BLE001
        raise UpdateApplyFailed(f"Failed to spawn Update.exe: {e}") from e

    # 给 Update.exe 一点时间真正起来 (修过 race window 的教训)
    import time

    time.sleep(0.5)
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
    "vp_apply_and_restart",
    "velopack_status_str",
]
