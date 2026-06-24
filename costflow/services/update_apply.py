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


#: 换码结果落地的状态目录(app 启动时检测, 失败则提示用户走 fix_update.cmd)。
SWAP_STATE_DIR_REL = "CostFlow"  # 实际放 %LOCALAPPDATA%\CostFlow\
SWAP_STATE_OK = "UPDATE_OK.txt"
SWAP_STATE_FAILED = "UPDATE_FAILED.txt"


def build_swap_script(
    pid: int, staging_dir: str, install_dir: str, exe_name: str, log_path: str
) -> str:
    """生成「换码 + 重启」**Windows 批处理(.cmd)** 助手文本(纯字符串, 可单测)。

    ★2026-06-23 根治用户机更新失败(owner 报障多次未解): 原来用 PowerShell ``.ps1``, 但很多公司/
    受管控的电脑用**组策略锁了 PowerShell 执行策略** —— 即使带 ``-ExecutionPolicy Bypass`` 也被组策略
    覆盖, 脚本根本不执行 → 助手"启动了却啥也没干" → 软件关了不重启、代码没换。开发机没这限制故一直
    显示成功, 误导了排查。改用 **cmd.exe 批处理**: 不受 PowerShell 执行策略限制, 任何 Windows 机器都能跑。

    ★2026-06-24 缺陷 ④ 根治(深度研究确认): 原脚本零 errorlevel 检查 → robocopy /MIR 在文件锁/Defender
    扫描时返 rc≥8 失败也无脑往下走 → 用户启动旧 exe/非对称残局(exe 换了 _internal 没换 → __version__
    仍旧 → 又弹更新框)。改 = 每步 if errorlevel 分支: ①robocopy 失败 → 写 UPDATE_FAILED.txt + **不**
    覆盖 exe + **不** start exe(让用户原状重启, app 启动期间会检测 marker 走 fix_update 救援路径);
    ②copy /y exe 失败 → 同处理; ③全成功 → 写 UPDATE_OK.txt + start exe。等待时间也从 ping -n 3(~2s)
    延长到 ping -n 7(~6s), 让 Windows 释放 pending-delete 句柄。robocopy /R:5 /W:2 改 /R:10 /W:3。
    """
    p = int(pid)
    internal = PACKAGE_INTERNAL
    # marker 文件: app 启动期间从同样路径读, 检测到 FAILED 提示走 fix_update.cmd 救援。
    state_dir = f"%LOCALAPPDATA%\\{SWAP_STATE_DIR_REL}"
    marker_ok = f"{state_dir}\\{SWAP_STATE_OK}"
    marker_failed = f"{state_dir}\\{SWAP_STATE_FAILED}"
    return (
        "@echo off\r\n"
        "setlocal enableextensions\r\n"
        f'>"{log_path}" echo [update] start pid={p} install="{install_dir}"\r\n'
        # 提前清掉旧 marker, 让本轮结果干净落地。
        f'if not exist "{state_dir}" md "{state_dir}" >nul 2>&1\r\n'
        f'del "{marker_ok}" >nul 2>&1\r\n'
        f'del "{marker_failed}" >nul 2>&1\r\n'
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
        # 等 6 秒让 Windows 释放 pending-delete 句柄 + Defender 扫描收尾(原 2 秒太短致文件锁)。
        "ping -n 7 127.0.0.1 >nul\r\n"
        f'robocopy "{staging_dir}\\{internal}" "{install_dir}\\{internal}" /MIR /NFL /NDL /NJH /NJS /R:10 /W:3 >nul\r\n'
        "set RC_ROBO=%errorlevel%\r\n"
        f'>>"{log_path}" echo [update] robocopy rc=%RC_ROBO%\r\n'
        # robocopy: 0-7 = 成功(0/1=正常, 2/3=有 xtras, 5/6/7=mismatch 不算错); >=8 = 真错误。
        "if %RC_ROBO% GEQ 8 goto failmark\r\n"
        f'copy /y "{staging_dir}\\{exe_name}" "{install_dir}\\{exe_name}" >nul\r\n'
        "set RC_COPY=%errorlevel%\r\n"
        f'>>"{log_path}" echo [update] exe copy rc=%RC_COPY%\r\n'
        "if not %RC_COPY%==0 goto failmark\r\n"
        # 全成功: 写 OK marker → start exe → 清缓存。
        f'>"{marker_ok}" echo updated %date% %time%\r\n'
        f'start "" "{install_dir}\\{exe_name}"\r\n'
        f'>>"{log_path}" echo [update] relaunched\r\n'
        "goto cleanup\r\n"
        ":failmark\r\n"
        # 任一步失败: 写 FAILED marker(含 rc), **不** start exe, 让用户原状重启, app 启动期间
        # 会检测 marker 提示走 fix_update.cmd 救援路径。
        f'>"{marker_failed}" echo robocopy_rc=%RC_ROBO% copy_rc=%RC_COPY%\r\n'
        f'>>"{log_path}" echo [update] FAILED robocopy=%RC_ROBO% copy=%RC_COPY%\r\n'
        # 失败也尝试拉起原 exe(让用户能继续看数据)。如果 copy 部分成功 + robocopy 失败 → exe 是新
        # 但 _internal 旧, 启动可能崩或显旧版; 即便如此 marker 仍指引救援。
        f'start "" "{install_dir}\\{exe_name}"\r\n'
        ":cleanup\r\n"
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
    # ★2026-06-24 中文用户名修复: 用户路径 ``%LOCALAPPDATA%\Programs\CostFlow\`` 实际是
    # ``C:\Users\<user>\AppData\Local\Programs\CostFlow\`` — 中国用户机 ``<user>`` 常含中文(张三/李四),
    # 旧版用 ``encoding="ascii", errors="replace"`` 会把中文写成 ``?`` → cmd 解析后路径不存在 →
    # robocopy/copy /y 全失败 → 换码彻底没成。改用 **系统 ANSI 代码页**(``locale.getpreferredencoding``,
    # Win-CN 上是 cp936/GBK), 这正是 cmd.exe 默认解析的编码 — 中文路径原样保留, cmd 能正确找到目录。
    # 脚本本身仍是 ASCII; 只有路径变量会含非 ASCII。退一万步: 编码失败仍回退 ASCII(原行为, 不变差)。
    import locale

    try:
        cmd_encoding = locale.getpreferredencoding(False) or "ascii"
        script_text = build_swap_script(pid, staging_dir, install_dir, exe_name, log_path)
        # 试编码: 含非 ASCII 路径在系统 ANSI 下不可表达时(罕见, 用户名含日韩字符但系统是 GBK)走 ASCII 兜底。
        script_text.encode(cmd_encoding)
    except (UnicodeEncodeError, LookupError):
        cmd_encoding = "ascii"
    with open(cmd_path, "w", encoding=cmd_encoding, errors="replace", newline="") as fh:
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


def _swap_state_dir() -> str:
    """换码状态目录 = ``%LOCALAPPDATA%\\CostFlow\\``(批处理写同一路径)。"""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, SWAP_STATE_DIR_REL)


def read_swap_failure_marker() -> str | None:
    """读上次换码失败 marker; 不存在/读不到返回 None。

    存在 = 上次 build_swap_script 走到 ``:failmark`` 分支(robocopy 或 copy /y exe 失败),
    安装目录可能处于「非对称残局」(exe 换了 _internal 没换 / 都没换)。
    """
    path = os.path.join(_swap_state_dir(), SWAP_STATE_FAILED)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except Exception:
        return ""


def clear_swap_markers() -> None:
    """删两个 marker(已处理完上次换码结果, 让下次更新干净起跑)。"""
    for fn in (SWAP_STATE_OK, SWAP_STATE_FAILED):
        try:
            os.remove(os.path.join(_swap_state_dir(), fn))
        except OSError:
            pass


def check_and_prompt_swap_failure(parent=None) -> bool:
    """启动时检测换码失败 marker, 弹原生 msgbox 引导用户走 fix_update.cmd。

    返回 True = 弹了窗(marker 存在); False = 没事(marker 不存在或读不到)。

    走法 = 提示用户去 owner 提供的 COS 直链下载 fix_update.cmd 双击。**不在 app 内重试** —— app 内
    再走一遍 download_and_apply 仍会被同样的文件锁/Defender 拦下, 必须用 app 之外的脚本绕开当前进程
    状态。pytest 下不弹(避免阻塞)。
    """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    detail = read_swap_failure_marker()
    if detail is None:
        return False
    try:
        from PyQt6.QtWidgets import QMessageBox
    except Exception:
        return False
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("上次更新未完成")
    box.setText(
        "检测到上次更新没有正常完成（换码助手报告失败）。\n"
        f"详情：{detail or '(无)'}\n\n"
        "软件可能处于"
        "新旧文件混杂状态，请尽快用「一键修复工具」恢复：\n"
        "1) 完全关闭 CostFlow（确认任务管理器无 CostFlow.exe）\n"
        "2) 双击运行 fix_update.cmd（找管理员要，或下载：\n"
        "   https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/fix_update.cmd ）\n"
        "3) 它会自动下载最新版并安装，约 2 分钟完成"
    )
    box.addButton("我知道了", QMessageBox.ButtonRole.AcceptRole)
    box.exec()
    clear_swap_markers()  # 防再弹; 用户没修也只提醒一次, 下次开机再弹会烦
    return True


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
