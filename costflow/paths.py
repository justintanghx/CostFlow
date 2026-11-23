"""Application-root path resolution and the standard project folders.

``resolve_script_dir`` returns the directory the app treats as its root (the
repository root in source checkouts, the executable's directory in frozen
builds). On top of that anchor this module defines the canonical layout:

- ``inputs/``  user-supplied reference/manual files (``Master Data in Speed
  Sage.xlsx``, the cost-code scope file, optional manually downloaded source files, ...);
- ``data/``    generated runtime data (the SQLite cache ``costflow.db``,
  ``chrome_profile/``, ``logs/``, ``downloads/``, ``backups/``, ``state/``);
- ``costflow/assets/``  static assets bundled with the package (``logo.png``).

Reads of input files tolerate the legacy flat layout (file directly under the
root) via :func:`input_path`, so upgrading users are never stranded.
"""

import os
import sys
from pathlib import Path

from .deployment import IS_VALIDATION

# Directory of the ``costflow`` package itself (holds ``assets/``).
_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
# Repo/app root in source checkouts == parent of the ``costflow`` package dir,
# which is where ``CostFlow.py`` lives.
_PACKAGE_PARENT = os.path.dirname(_PACKAGE_DIR)

INPUTS_DIRNAME = "inputs"
DATA_DIRNAME = "data"

# Canonical user-supplied input filenames. Duplicated here (rather than imported
# from ``constants``/``project_map``/``cost_code``) so ``paths`` stays a leaf
# module with no intra-package import dependencies.
WORKBOOK_FILENAME = "Lark&Ramp_total.xlsx"
MASTER_DATA_FILENAME = "Master Data in Speed Sage.xlsx"
SCOPE_FILENAME = "Explanation of Scope 中英文.xlsx"


def linux_cgroup_cpu_max_path() -> Path:
    return Path("/sys/fs/cgroup/cpu.max")


def linux_cgroup_memory_max_path() -> Path:
    return Path("/sys/fs/cgroup/memory.max")


def linux_cgroup_cpuset_effective_path() -> Path:
    return Path("/sys/fs/cgroup/cpuset.cpus.effective")


def linux_container_marker_path() -> Path:
    return Path("/.dockerenv")


def linux_mountinfo_path() -> Path:
    return Path("/proc/self/mountinfo")


def is_drive_root(path):
    normalized = os.path.abspath(path)
    drive, tail = os.path.splitdrive(normalized)
    return bool(drive) and tail in (chr(92), "/")


def resolve_script_dir():
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(os.path.dirname(os.path.abspath(sys.executable)))
    candidates.append(_PACKAGE_PARENT)
    if len(sys.argv) > 0 and sys.argv[0]:
        candidates.append(os.path.dirname(os.path.abspath(sys.argv[0])))
    try:
        candidates.append(os.getcwd())
    except Exception:
        pass

    for candidate in candidates:
        if not candidate:
            continue
        normalized = os.path.abspath(candidate)
        if is_drive_root(normalized):
            continue
        if os.path.isdir(normalized):
            return normalized
    return _PACKAGE_PARENT


def project_root(root=None):
    """The app root. Pass an explicit ``root`` to override resolution."""
    return root or resolve_script_dir()


# ---- inputs (user-supplied source files) -------------------------------

def inputs_dir(root=None):
    """Canonical folder for user-supplied source files (created on demand)."""
    base = os.path.join(project_root(root), INPUTS_DIRNAME)
    os.makedirs(base, exist_ok=True)
    return base


def input_path(filename, root=None):
    """Resolve an input file, tolerating the legacy root-level location.

    Prefers ``<root>/inputs/<filename>``; falls back to ``<root>/<filename>``
    if only the legacy copy exists; otherwise returns the canonical inputs path
    (so callers can surface a helpful "file not found" message).
    """
    base = project_root(root)
    candidate = os.path.join(base, INPUTS_DIRNAME, filename)
    if os.path.exists(candidate):
        return candidate
    legacy = os.path.join(base, filename)
    if os.path.exists(legacy):
        return legacy
    return candidate


def workbook_path(root=None):
    return input_path(WORKBOOK_FILENAME, root)


def master_data_path(root=None):
    return input_path(MASTER_DATA_FILENAME, root)


def scope_path(root=None):
    return input_path(SCOPE_FILENAME, root)


# ---- data (generated runtime data) -------------------------------------

def appdata_base():
    """出厂(frozen)版的数据根 —— 与安装目录**物理分家**(Phase 6: 自动更新只换代码, 永不碰数据)。

    Windows = ``%APPDATA%\\CostFlow``; 其它系统 = ``~/.costflow``(开发兜底)。"""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return os.path.join(appdata, "CostFlow-Validation" if IS_VALIDATION else "CostFlow")
    return os.path.join(os.path.expanduser("~"), ".costflow-validation" if IS_VALIDATION else ".costflow")


def retired_translation_roots():
    """Exact legacy bundle locations; never search a source checkout or Ollama."""
    if not getattr(sys, "frozen", False) or Path(sys.executable).name.casefold() not in {
        "costflow.exe", "costflow_x.exe"
    }:
        return ()
    installed = Path(sys.executable).absolute().parent
    roots = [Path(appdata_base()) / "bundles", Path(appdata_base()) / "bundles.incoming", installed]
    if installed.name.casefold() == "current" and (installed.parent / "Update.exe").is_file():
        roots.append(installed.parent)
    if sys.platform == "win32":
        import winreg

        key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{8F3C2A14-9B7E-4D2A-AE6F-1A2B3C4D5E6F}_is1"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                        value, _ = winreg.QueryValueEx(handle, "InstallLocation")
                    candidate = Path(str(value).strip().strip('"'))
                    if candidate.is_absolute():
                        roots.append(candidate)
                except OSError:
                    continue
    return tuple(dict.fromkeys(roots))


def data_dir(root=None):
    """Canonical folder for generated runtime data (created on demand)。

    **出厂(frozen)版** → ``%APPDATA%\\CostFlow``: 数据(DB / state / 备份 / 日志)与安装目录分家,
    自动更新替换安装目录代码时绝不动数据(Phase 6 / D11)。注意: 即便调用方传了 ``root``(app 一律传
    安装目录 script_dir), frozen 下也忽略它走 %APPDATA% —— 否则数据会落在被更新覆盖的安装目录里。

    **源码 / 开发(含各并行 worktree, 永不 frozen)** → ``<root>/data``: 显式 ``root`` 永远生效(隔离
    测试 + 防多个 dev worktree 撞同一个 DB)。"""
    if getattr(sys, "frozen", False):
        base = appdata_base()
    else:
        base = os.path.join(project_root(root), "data-validation" if IS_VALIDATION else DATA_DIRNAME)
    os.makedirs(base, exist_ok=True)
    return base


def _data_subdir(name, root=None):
    path = os.path.join(data_dir(root), name)
    os.makedirs(path, exist_ok=True)
    return path


def logs_dir(root=None):
    return _data_subdir("logs", root)


def downloads_dir(root=None):
    return _data_subdir("downloads", root)


def backups_dir(root=None):
    return _data_subdir("backups", root)


def state_dir(root=None):
    return _data_subdir("state", root)


def diagnostics_dir(root=None):
    return _data_subdir("diagnostics", root)


def chrome_profile_dir(root=None):
    # Sub-profiles (e.g. ``ramp_manual``) are created by callers as needed.
    return os.path.join(data_dir(root), "chrome_profile")


def db_path(root=None):
    from .db import DB_FILENAME  # local import keeps ``paths`` a leaf module

    return os.path.join(data_dir(root), DB_FILENAME)


# ---- bundled assets ----------------------------------------------------

def asset_path(name):
    """Absolute path to a static asset bundled under ``costflow/assets``."""
    return os.path.join(_PACKAGE_DIR, "assets", name)
