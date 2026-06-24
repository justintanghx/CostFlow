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
    """生成「换码 + 重启」**Windows 批处理(.cmd)** 助手文本(纯字符串, 可单测)。

    ★2026-06-23 根治用户机更新失败(owner 报障多次未解): 原来用 PowerShell ``.ps1``, 但很多公司/
    受管控的电脑用**组策略锁了 PowerShell 执行策略** —— 即使带 ``-ExecutionPolicy Bypass`` 也被组策略
    覆盖, 脚本根本不执行 → 助手"启动了却啥也没干" → 软件关了不重启、代码没换。开发机没这限制故一直
    显示成功, 误导了排查。改用 **cmd.exe 批处理**: 不受 PowerShell 执行策略限制, 任何 Windows 机器都能跑。

    逻辑(纯 ASCII, 避免用户机代码页乱码): 等旧进程 ``pid`` 退出 → 强杀残留(释放 ``_internal`` 文件锁)
    → robocopy 镜像 ``_internal`` → 覆盖 exe → 重新拉起 → 自清理。**只动 ``_internal`` 与 exe**, 绝不碰
    同目录的 ``translation_model`` / 用户数据。``ping`` 当延时(detached 无控制台时 ``timeout`` 会失败)。
    """
    p = int(pid)
    internal = PACKAGE_INTERNAL
    return (
        "@echo off\r\n"
        "setlocal enableextensions\r\n"
        f'>"{log_path}" echo [update] start pid={p} install="{install_dir}"\r\n'
        "set _i=0\r\n"
        ":waitloop\r\n"
        f'tasklist /fi "PID eq {p}" 2>nul | find "{p}" >nul\r\n'
        "if errorlevel 1 goto afterwait\r\n"
        "set /a _i+=1\r\n"
        "if %_i% geq 60 goto afterwait\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        "goto waitloop\r\n"
        ":afterwait\r\n"
        f"taskkill /pid {p} /f >nul 2>&1\r\n"
        "ping -n 3 127.0.0.1 >nul\r\n"
        f'robocopy "{staging_dir}\\{internal}" "{install_dir}\\{internal}" /MIR /NFL /NDL /NJH /NJS /R:5 /W:2 >nul\r\n'
        f'>>"{log_path}" echo [update] robocopy rc=%errorlevel%\r\n'
        f'copy /y "{staging_dir}\\{exe_name}" "{install_dir}\\{exe_name}" >nul\r\n'
        f'>>"{log_path}" echo [update] exe copy rc=%errorlevel%\r\n'
        f'start "" "{install_dir}\\{exe_name}"\r\n'
        f'>>"{log_path}" echo [update] relaunched\r\n'
        f'rmdir /s /q "{staging_dir}" >nul 2>&1\r\n'
        '(goto) 2>nul & del "%~f0"\r\n'
    )


def stage_and_relaunch(
    staging_dir: str, install_dir: str, exe_name: str, *, pid: Optional[int] = None
) -> str:
    """把助手脚本写到临时区并**脱离父进程**启动它; 返回脚本路径。调用方随后应退出本程序。"""
    pid = os.getpid() if pid is None else int(pid)
    tmp = tempfile.gettempdir()
    log_path = os.path.join(tmp, "costflow_update.log")
    cmd_path = os.path.join(tmp, "costflow_apply_update.cmd")
    # 批处理写成 ASCII(用户机代码页各异, 非 ASCII 会乱码致命令解析失败)。脚本本身无非 ASCII。
    with open(cmd_path, "w", encoding="ascii", errors="replace", newline="") as fh:
        fh.write(build_swap_script(pid, staging_dir, install_dir, exe_name, log_path))
    # 落一个「已编排」标记: 即便助手没起来, 也能据此确认 stage_and_relaunch 跑到了哪步(诊断抓手)。
    try:
        with open(os.path.join(tmp, "costflow_update_staged.txt"), "w", encoding="utf-8") as mf:
            mf.write(f"pid={pid}\nstaging={staging_dir}\ninstall={install_dir}\ncmd={cmd_path}\n")
    except Exception:
        pass
    # ★用 cmd.exe 跑批处理(不受 PowerShell 执行策略限制); 绝对路径更稳(打包无控制台进程下 PATH 可能取不到)。
    comspec = os.environ.get("ComSpec") or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"
    )
    if not os.path.isfile(comspec):
        comspec = "cmd.exe"
    # ★2026-06-23 静默更新修复(owner 报障: 更新时冒出黑窗口 ``find "<pid>"`` 且更新不完成):
    # 原用 DETACHED_PROCESS → cmd 自身无控制台, 但它里面的 tasklist/find/robocopy 等**子命令**因父无控制台
    # 可继承, 各自**新开一个可见控制台窗口**(就是那个标题 find "<pid>" 的黑窗口)。改用 **CREATE_NO_WINDOW**:
    # 助手及其全部子命令都在**隐藏控制台**里跑, 用户全程看不到任何窗口 —— 这才是成熟软件的静默换码。
    create_no_window = 0x08000000  # CREATE_NO_WINDOW
    new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    # ★窗口程序(无控制台)里 sys.stdin/out/err 为 None → 不显式给 DEVNULL, Popen 可能拿不到有效句柄
    # 导致助手起不来。这里把三个标准流都指到 DEVNULL。
    subprocess.Popen(
        [comspec, "/c", cmd_path],
        creationflags=create_no_window | new_group,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return cmd_path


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
    launch: bool = True,
) -> str:
    """编排一次一键更新: 下载→校验 sha256→解压→(可选)起助手换码重启。

    - ``launch=True``(默认, 兼容): 解压后立即启动换码助手, 返回助手脚本路径。
    - ``launch=False``(静默更新修复推荐): **只**下载→校验→解压, 返回**暂存目录**, **不启动助手**。
      由 UI 在用户确认后才启动隐藏助手并**立即硬退出**(os._exit) —— 避免助手在用户看确认框时干等、
      也避免靠 ``QApplication.quit()`` 优雅退出被后台线程拖住不退导致更新卡住(owner 多次报障的真因)。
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
    if not launch:
        return staging  # 交回 UI; UI 确认后才 stage_and_relaunch + os._exit
    return stage_and_relaunch(staging, install_dir, exe_name)
