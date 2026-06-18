"""Phase 6 自动增量更新 —— 下载 / 解压 / 换码 / 重启(副作用层, 架在纯逻辑 ``updater.py`` 之上)。

# 大白话
有新版时一键更新: 下载更新包(zip, **只含 exe + _internal 代码**, 不含 1GB 翻译模型 / 用户数据)
→ 校验 sha256 → 解压到临时区 → 起一个 PowerShell 小助手: 等本程序退出 → 把新代码覆盖到安装目录
(``_internal`` 镜像 + 换 exe, **绝不动 translation_model / 用户数据**)→ 重新拉起 → 自清理。
**只换几十 MB 代码, 不重下模型、不碰数据**(数据在 ``%APPDATA%\\CostFlow``, 模型在 ``translation_model``)。

# 边界
真正的下载/换码/重启有副作用 + 依赖真实发布包, 端到端须在 owner 服务器放好 manifest+包才能验证。
本模块**保持 Qt 无关**(纯函数, 可离线单测): 助手脚本生成 / 解压 / 编排。UI 进度条 + 退出在上层。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import zipfile
from typing import Callable, Optional

from . import updater

#: 更新包内**代码**的两个组成(发布脚本 make_update_package 也按此打包)。
PACKAGE_INTERNAL = "_internal"


def download_package(
    url: str,
    dest_path: str,
    on_progress: Optional[Callable[[int, int], None]] = None,
    *,
    timeout: float = 120.0,
    verify_tls: bool = True,
) -> str:
    """流式下载更新包到 ``dest_path``(大包不进内存); ``on_progress(done,total)`` 可选。"""
    import httpx

    with httpx.Client(timeout=timeout, verify=verify_tls, follow_redirects=True) as client:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or 0)
            done = 0
            with open(dest_path, "wb") as fh:
                for chunk in resp.iter_bytes(1 << 20):
                    fh.write(chunk)
                    done += len(chunk)
                    if on_progress:
                        on_progress(done, total)
    return dest_path


def extract_zip(zip_path: str, dest_dir: str) -> str:
    """解压更新包到 ``dest_dir``(更新包根应含 ``<exe>`` 与 ``_internal/``)。"""
    os.makedirs(dest_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(dest_dir)
    return dest_dir


def build_swap_script(
    pid: int, staging_dir: str, install_dir: str, exe_name: str, log_path: str
) -> str:
    """生成「换码 + 重启」PowerShell 助手脚本文本(纯字符串, 可单测)。

    逻辑: 等旧进程 ``pid`` 退出 → robocopy 镜像 ``_internal`` → 覆盖 exe → 重新拉起 → 自清理。
    **只动 ``_internal`` 与 exe**, 绝不碰同目录的 ``translation_model`` / 用户数据。
    """
    staging = staging_dir.replace("'", "''")
    install = install_dir.replace("'", "''")
    exe = exe_name.replace("'", "''")
    log = log_path.replace("'", "''")
    return f"""$ErrorActionPreference = 'Continue'
Start-Transcript -Path '{log}' -Force | Out-Null
Write-Output "[update] start pid={int(pid)} staging='{staging}' install='{install}'"
# 等旧进程退出(给它机会自己干净退); 最多等 60 秒。
try {{ Wait-Process -Id {int(pid)} -Timeout 60 -ErrorAction SilentlyContinue }} catch {{}}
# ★兜底(修 owner 2026-06-18 报障: 更新后没换码也没重启): 旧进程没退干净时会**锁住** _internal 里
# 已加载的 .pyd → robocopy 替换不了, 换码静默失败。这里强杀残留旧进程, 释放文件锁后再换码。
Stop-Process -Id {int(pid)} -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 1500
# 镜像新代码 _internal(/MIR: 多删少补, 完整替换代码目录; 退出码 <8 = 成功)。
robocopy '{staging}\\{PACKAGE_INTERNAL}' '{install}\\{PACKAGE_INTERNAL}' /MIR /NFL /NDL /NJH /NJS /R:5 /W:2 | Out-Null
$rc = $LASTEXITCODE
if ($rc -ge 8) {{ Write-Output "[update] robocopy FAILED rc=$rc(代码可能没换全)" }} else {{ Write-Output "[update] robocopy ok rc=$rc" }}
# 覆盖主程序 exe。
Copy-Item -LiteralPath '{staging}\\{exe}' -Destination '{install}\\{exe}' -Force -ErrorAction SilentlyContinue
if ($?) {{ Write-Output "[update] exe replaced" }} else {{ Write-Output "[update] exe replace FAILED" }}
# 重新拉起。
Start-Process -FilePath '{install}\\{exe}'
Write-Output "[update] relaunched"
# 自清理: 删临时区 + 本脚本。
Remove-Item -LiteralPath '{staging}' -Recurse -Force -ErrorAction SilentlyContinue
Stop-Transcript | Out-Null
Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
"""


def stage_and_relaunch(
    staging_dir: str, install_dir: str, exe_name: str, *, pid: Optional[int] = None
) -> str:
    """把助手脚本写到临时区并**脱离父进程**启动它; 返回脚本路径。调用方随后应退出本程序。"""
    pid = os.getpid() if pid is None else int(pid)
    tmp = tempfile.gettempdir()
    log_path = os.path.join(tmp, "costflow_update.log")
    ps_path = os.path.join(tmp, "costflow_apply_update.ps1")
    with open(ps_path, "w", encoding="utf-8") as fh:
        fh.write(build_swap_script(pid, staging_dir, install_dir, exe_name, log_path))
    # 落一个「已编排」标记: 即便 PowerShell 助手没起来, 也能据此确认 stage_and_relaunch 跑到了哪步
    # (修 owner 2026-06-18 报障的诊断抓手)。
    try:
        with open(os.path.join(tmp, "costflow_update_staged.txt"), "w", encoding="utf-8") as mf:
            mf.write(f"pid={pid}\nstaging={staging_dir}\ninstall={install_dir}\nps={ps_path}\n")
    except Exception:
        pass
    # 解析 powershell 全路径(打包/无控制台进程下 PATH 可能取不到 → 用 System32 绝对路径更稳)。
    powershell = os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32",
        "WindowsPowerShell",
        "v1.0",
        "powershell.exe",
    )
    if not os.path.isfile(powershell):
        powershell = "powershell"
    detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
    )
    # ★窗口程序(无控制台)里 sys.stdin/out/err 为 None → 不显式给 DEVNULL, Popen 可能拿不到有效句柄
    # 导致助手起不来(owner 报障"关了不重启"的疑因之一)。这里把三个标准流都指到 DEVNULL。
    subprocess.Popen(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            ps_path,
        ],
        creationflags=detached,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return ps_path


def current_install_dir() -> str:
    """打包(冻结)版的安装目录 = exe 所在目录。"""
    return os.path.dirname(os.path.abspath(sys.executable))


def current_exe_name() -> str:
    return os.path.basename(sys.executable)


def download_and_apply(
    info,
    on_progress: Optional[Callable[[int, int], None]] = None,
    *,
    install_dir: Optional[str] = None,
    exe_name: Optional[str] = None,
    verify_tls: bool = True,
) -> str:
    """编排一次一键更新: 下载→校验 sha256→解压→起助手换码重启。返回助手脚本路径。

    成功返回后, 调用方**必须立即退出程序**(``QApplication.quit()``), 让助手在旧进程退出后换码。
    任一环节失败抛异常(调用方提示用户, 不退出)。
    """
    url = getattr(info, "url", "") or ""
    sha = getattr(info, "sha256", "") or ""
    if not url or not sha:
        raise RuntimeError("更新清单缺少下载地址或校验码，已中止。")
    install_dir = install_dir or current_install_dir()
    exe_name = exe_name or current_exe_name()

    work = tempfile.mkdtemp(prefix="costflow_update_")
    zip_path = os.path.join(work, "update.zip")
    download_package(url, zip_path, on_progress, verify_tls=verify_tls)
    if not updater.verify_download(zip_path, sha):
        raise RuntimeError("更新包校验失败（sha256 不符），为安全起见已中止。")
    staging = os.path.join(work, "pkg")
    extract_zip(zip_path, staging)
    if not os.path.isdir(os.path.join(staging, PACKAGE_INTERNAL)):
        raise RuntimeError("更新包结构异常（缺 _internal），已中止。")
    return stage_and_relaunch(staging, install_dir, exe_name)
