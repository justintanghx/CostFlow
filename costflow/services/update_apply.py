"""Phase 6 自动增量更新 —— 下载 / 解压 / 换码 / 重启(副作用层, 架在纯逻辑 ``updater.py`` 之上)。

★★★ 2026-06-24 起标记 @deprecated — 仅供 Inno Setup 老用户兼容期使用。

新代码请用 ``costflow/services/velopack_bridge.py`` (Velopack 框架接管 4 件套):
- ``vp_check(url)`` 替代 ``fetch_manifest + check_for_update``
- ``vp_download(url)`` 替代 ``download_package + extract_zip``
- ``vp_apply_and_restart(nupkg)`` 替代 ``stage_and_relaunch + os._exit``

迁移计划详见 ``docs/MIGRATION_TO_VELOPACK.md`` M7 收尾.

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
from collections.abc import Callable

from costflow.services.error_guard import record_error_diagnostic
from costflow.services.i18n import t as _ui_t

from . import updater

#: 更新包内**代码**的两个组成(发布脚本 make_update_package 也按此打包)。
PACKAGE_INTERNAL = "_internal"


class UpdateApplyError(RuntimeError):
    """Expected update failure with a stable presentation reason code."""

    def __init__(self, reason_code: str, detail: str = "") -> None:
        super().__init__(detail or reason_code)
        self.reason_code = str(reason_code)


def download_package(
    url: str,
    dest_path: str,
    on_progress: Callable[[int, int], None] | None = None,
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
SWAP_STATE_ALIVE = "UPDATE_HELPER_ALIVE.txt"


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
    # ★2026-06-24 owner 真测 2.1.10-test1 失败后的根治: alive marker —— 由 helper 一启动**立刻**
    # 写, 在任何耗时操作前。app 启动期间检测它能区分"helper 根本没起来"vs"helper 起来了但中途死":
    # alive 不在 = Popen 失败/cmd 解析失败/进程被杀 → 5 修都还在 helper 启动前; alive 在但 OK/FAILED
    # 都没有 = helper 起来了但卡在 waitloop/robocopy 中段被外力杀。
    marker_alive = f"{state_dir}\\UPDATE_HELPER_ALIVE.txt"
    return (
        "@echo off\r\n"
        # ★cmd 切 UTF-8 显示(不影响 .cmd 文件自身解析, 但 chcp 65001 + 路径含非 ASCII 时能少踩坑)
        "chcp 65001 >nul 2>&1\r\n"
        "setlocal enableextensions\r\n"
        # ★第一时间写 alive marker + log — 这两行存不存在直接钉死"helper 起来了吗"。
        f'if not exist "{state_dir}" md "{state_dir}" >nul 2>&1\r\n'
        f'>"{marker_alive}" echo helper started pid_to_wait={p}\r\n'
        f'>"{log_path}" echo [update] start pid={p} install="{install_dir}"\r\n'
        # 提前清旧 OK/FAILED marker(留 alive — alive 才刚写完), 让本轮结果干净落地。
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
        # ★2026-06-24 owner 报障根治: 等 15 秒让 Windows 释放 mmap'd .pyd/.dll ImageSection 锁
        # (PyInstaller _internal 几百 dll, Qt6Core.dll 等大件释放可达 10-30s; 原 6 秒不够).
        "ping -n 16 127.0.0.1 >nul\r\n"
        # ★robocopy /R:30 /W:2 = 60s 重试预算; Defender 持续扫描多半 30-60s 内退出, 给足窗口。
        f'robocopy "{staging_dir}\\{internal}" "{install_dir}\\{internal}" /MIR /NFL /NDL /NJH /NJS /R:30 /W:2 >nul\r\n'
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
        # ★2026-06-24 fail-loud 根治(workflow #3 确诊设计 bug): 删除原来失败时还 start exe 的逻辑,
        # 那会让用户以为更新成功(app 拉起来了)实际没换码 = 静默回滚骗用户。改为 **不 start 任何 exe**,
        # 用户主动重开 app 时一定遇到 check_and_prompt_swap_failure 弹救援框 (workbook.py 必经路径)。
        f'>"{marker_failed}" echo robocopy_rc=%RC_ROBO% copy_rc=%RC_COPY%\r\n'
        f'>>"{log_path}" echo [update] FAILED robocopy=%RC_ROBO% copy=%RC_COPY%\r\n'
        ":cleanup\r\n"
        # alive marker 留着 — 跟 OK/FAILED 配对让 app 启动期间能做完整判定(alive + OK = 成功;
        # alive + FAILED = helper 跑到 robocopy 才败; alive 无别的 = 跑半截被杀; 无 alive = 没起来)。
        f'rmdir /s /q "{staging_dir}" >nul 2>&1\r\n'
        '(goto) 2>nul & del "%~f0"\r\n'
    )


def stage_and_relaunch(
    staging_dir: str, install_dir: str, exe_name: str, *, pid: int | None = None
) -> str:
    """把助手脚本写到临时区并**脱离父进程**启动它; 返回脚本路径。调用方随后应退出本程序。"""
    pid = os.getpid() if pid is None else int(pid)
    tmp = tempfile.gettempdir()
    log_path = os.path.join(tmp, "costflow_update.log")
    cmd_path = os.path.join(tmp, "costflow_apply_update.cmd")
    # ★2026-06-24 中文用户名修复 + owner 真测 2.1.10-test1 失败后再加固: 用户路径
    # ``%LOCALAPPDATA%\Programs\CostFlow\`` 实际是 ``C:\Users\<user>\AppData\Local\...`` — 用户名常含中文.
    # cmd.exe 默认按**系统 ANSI 代码页** (Win-CN = cp936/GBK) 读 .cmd 文件. Python 3.14+ 默认 utf-8
    # mode 可能让 ``locale.getpreferredencoding()`` 返 utf-8, 但 cmd.exe 不会跟着切 — 这是 owner 真测
    # 时 helper 立刻死掉的高度怀疑点之一. 改为优先写 **gbk** (Win-CN cmd 原生编码), 不可表达时降级 mbcs,
    # 最后 ascii 兜底. 注意: 测试环境(CI Linux)没 gbk → LookupError → 走 ascii, 沙盒覆盖不到此条 codepath
    # 这件事我接受(沙盒已加 utf-8 mode 测试覆盖该差异)。
    script_text = build_swap_script(pid, staging_dir, install_dir, exe_name, log_path)
    cmd_encoding = None
    for candidate in ("gbk", "mbcs", "ascii"):
        try:
            script_text.encode(candidate)
            cmd_encoding = candidate
            break
        except (UnicodeEncodeError, LookupError):
            continue
    if cmd_encoding is None:  # 应不可能(ascii 兜底), 防御编程
        cmd_encoding = "ascii"
    with open(cmd_path, "w", encoding=cmd_encoding, errors="replace", newline="") as fh:
        fh.write(script_text)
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
    proc = subprocess.Popen(
        [comspec, "/c", cmd_path],
        creationflags=create_no_window | new_group,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # ★2026-06-24 owner 真测 2.1.10-test1 失败 — workflow #2 真因(race window): Popen 返回 ≠
    # 子进程已 spawn 完成. os._exit(0) 立刻把 Python 进程杀死, 内核可能在 cmd.exe 还没真起来前就
    # 一起回收待 spawn 的子. 加 1.5s 等待: 让 cmd.exe 真起来 + alive marker 真写出来. 这是这次
    # owner 真测失败的核心修复. 1.5s 用户感知不到, 但够 Windows spawn 一个 cmd.exe 进程了。
    import time

    time.sleep(1.5)
    # 二次保险: 检查 cmd 子进程的 poll 状态, 若已 exit (rc≠None) 说明 helper 立刻死了
    # — 此时调用方应在 os._exit 前看到这个抛异常的机会而退回错误路径。
    rc = proc.poll()
    if rc is not None and rc != 0:
        raise UpdateApplyError(
            "helper_launch_failed",
            (
                f"helper cmd.exe exited immediately rc={rc}; "
                f"helper_script={cmd_path}"
            ),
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
    """删三个 marker(已处理完上次换码结果, 让下次更新干净起跑)。"""
    for fn in (SWAP_STATE_OK, SWAP_STATE_FAILED, SWAP_STATE_ALIVE):
        try:
            os.remove(os.path.join(_swap_state_dir(), fn))
        except OSError:
            pass


def check_and_prompt_swap_failure(parent=None) -> bool:
    """启动时检测换码失败 marker, 弹原生 msgbox 引导用户走 fix_update.cmd。

    ★2026-06-24 升级 (owner 真测 2.1.10-test1 失败后): 不只看 FAILED, 也读 alive marker 区分三档:
    - FAILED 存在 → helper 跑到 robocopy/copy 出错, 弹"换码助手报告失败 详情=<rc>";
    - alive 存在 + 无 OK 也无 FAILED → helper 起来了但跑半截被杀(电源/重启/杀软强杀);
    - alive 不存在 + staged.txt 存在 → helper 完全没起来(Popen 立刻死 / cmd 解析失败 / 杀软拦)。

    返回 True = 弹了窗; False = 没事。
    """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    detail = read_swap_failure_marker()
    state_dir = _swap_state_dir()
    alive_exists = os.path.isfile(os.path.join(state_dir, SWAP_STATE_ALIVE))
    ok_exists = os.path.isfile(os.path.join(state_dir, SWAP_STATE_OK))
    staged_exists = os.path.isfile(
        os.path.join(tempfile.gettempdir(), "costflow_update_staged.txt")
    )

    state = ""
    diagnostics_id = ""
    if detail is not None:
        state = "helper_failed"
        diagnostics_id = record_error_diagnostic(
            RuntimeError(detail or "empty update failure marker"),
            context="update_apply.swap_failure_marker",
        )
    elif alive_exists and not ok_exists:
        state = "helper_interrupted"
    elif staged_exists and not alive_exists and not ok_exists:
        state = "helper_not_started"
    if not state:
        return False
    body = swap_failure_message(state, diagnostics_id=diagnostics_id)
    try:
        from PyQt6.QtWidgets import QMessageBox
    except Exception:
        return False
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(_ui_t("ui.service.update_apply.check_and_prompt_swap_failure.title"))
    box.setText(body)
    box.addButton(_ui_t('common.acknowledge'), QMessageBox.ButtonRole.AcceptRole)
    box.exec()
    clear_swap_markers()
    return True


def swap_failure_message(state: str, *, diagnostics_id: str = "") -> str:
    """Render one startup recovery state without exposing helper marker contents."""

    key = {
        "helper_failed": "update.recovery.helper_failed",
        "helper_interrupted": "update.recovery.helper_interrupted",
        "helper_not_started": "update.recovery.helper_not_started",
    }.get(str(state), "update.recovery.helper_failed")
    body = _ui_t(key)
    if diagnostics_id:
        body = _ui_t("error.message.with_diagnostics").format(
            message=body,
            diagnostics=_ui_t("error.detail.diagnostics_reference").format(
                diagnostics_id=diagnostics_id
            ),
        )
    return body + "\n\n" + _ui_t("update.recovery.instructions")


def update_failure_message(failure: object) -> str:
    """Render one structured download/apply failure in the active language."""

    values = dict(failure) if isinstance(failure, dict) else {}
    reason_code = str(values.get("reason_code") or "unexpected")
    key = {
        "manifest_incomplete": "update.failure.manifest_incomplete",
        "integrity_failed": "update.failure.integrity_failed",
        "package_structure_invalid": "update.failure.package_structure_invalid",
        "helper_launch_failed": "update.failure.helper_launch_failed",
        "velopack_download_failed": "update.failure.download_failed",
        "unexpected": "update.failure.unexpected",
    }.get(reason_code, "update.failure.unexpected")
    message = _ui_t(key)
    diagnostics_id = str(values.get("diagnostics_id") or "")
    if not diagnostics_id:
        return message
    return _ui_t("error.message.with_diagnostics").format(
        message=message,
        diagnostics=_ui_t("error.detail.diagnostics_reference").format(
            diagnostics_id=diagnostics_id
        ),
    )


def download_and_apply(
    info,
    on_progress: Callable[[int, int], None] | None = None,
    *,
    install_dir: str | None = None,
    exe_name: str | None = None,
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
        raise UpdateApplyError("manifest_incomplete")
    install_dir = install_dir or current_install_dir()
    exe_name = exe_name or current_exe_name()

    work = tempfile.mkdtemp(prefix="costflow_update_")
    zip_path = os.path.join(work, "update.zip")
    download_package(url, zip_path, on_progress, verify_tls=verify_tls)
    if not updater.verify_download(zip_path, sha):
        raise UpdateApplyError("integrity_failed")
    staging = os.path.join(work, "pkg")
    extract_zip(zip_path, staging)
    if not os.path.isdir(os.path.join(staging, PACKAGE_INTERNAL)):
        raise UpdateApplyError("package_structure_invalid")
    if not launch:
        return staging  # 交回 UI; UI 确认后才 stage_and_relaunch + os._exit
    return stage_and_relaunch(staging, install_dir, exe_name)
