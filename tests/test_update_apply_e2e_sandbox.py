"""真端到端沙盒测试: stage_and_relaunch + cmd helper 真的能换码吗?

owner 三次发版被骗(单测过了但用户机还是没换码), 这里不验"字符串包含 errorlevel", 而是:
1) tmpdir 真当 install_dir/staging_dir, 放真文件
2) 真起 Python sleep 子进程当假 app
3) 调 stage_and_relaunch 真起 cmd.exe 子进程跑 build_swap_script
4) 等 helper 真跑完 (wait loop -> taskkill -> robocopy -> copy -> start -> cleanup)
5) 真查文件是否被替换 + UPDATE_OK.txt 是否真写入

Windows only (cmd.exe + tasklist + robocopy 都是 Win 工具)。CI 跳过(不是开发机就别跑)。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from costflow.services import update_apply as ua

pytestmark = [
    pytest.mark.io,
    pytest.mark.slow,
    pytest.mark.skipif(
        sys.platform != "win32",
        reason="cmd.exe / tasklist / robocopy 是 Windows 工具",
    ),
]


def _wait_for(predicate, timeout: float = 60.0, poll: float = 0.5) -> bool:
    """等 predicate 真; 返回是否真在 timeout 内成立(测试用, 非业务代码)。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(poll)
    return False


@pytest.mark.timeout(120)
def test_helper_actually_swaps_files_and_writes_ok_marker(tmp_path, monkeypatch):
    """钉死: build_swap_script 真能换 _internal + exe + 写 UPDATE_OK marker。

    这是 owner 关心的核心: 不是单测过了就够, 而是 helper 这条真路径在真 Windows 上真换码。
    """
    # 1) 假装 install_dir (有"旧"文件)
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (install_dir / "CostFlow.exe").write_bytes(b"OLD_EXE_v2.1.9")
    old_internal = install_dir / "_internal" / "costflow"
    old_internal.mkdir(parents=True)
    (old_internal / "__init__.py").write_text('__version__ = "2.1.9"\n', encoding="utf-8")
    (old_internal / "OLD_ONLY.txt").write_text("旧文件应被删", encoding="utf-8")

    # 2) 假装 staging_dir (有"新"文件)
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    (staging_dir / "CostFlow.exe").write_bytes(b"NEW_EXE_v2.1.10-test")
    new_internal = staging_dir / "_internal" / "costflow"
    new_internal.mkdir(parents=True)
    (new_internal / "__init__.py").write_text('__version__ = "2.1.10-test1"\n', encoding="utf-8")
    (new_internal / "NEW_ONLY.txt").write_text("新文件应出现", encoding="utf-8")

    # 3) 把 marker 目录 + tempdir 全指向 tmp(★彻底隔离: 别污染真机 %TEMP%\costflow_update.log!
    #    owner 2026-06-24 真测后 diag 截图被沙盒残留覆盖就是这条没修)
    fake_localappdata = tmp_path / "appdata"
    fake_localappdata.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(fake_localappdata))
    fake_temp = tmp_path / "temp"
    fake_temp.mkdir()
    monkeypatch.setenv("TEMP", str(fake_temp))
    monkeypatch.setenv("TMP", str(fake_temp))
    monkeypatch.setenv("TMPDIR", str(fake_temp))
    import tempfile as _tf

    monkeypatch.setattr(_tf, "tempdir", None, raising=False)

    # 4) 起一个真 Python sleep 子进程当假 app, helper 的 :waitloop 会等它退
    fake_app = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(180)"],
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )
    fake_pid = fake_app.pid

    try:
        # 5) 调 stage_and_relaunch 真起 helper(写 cmd + Popen cmd.exe 隐藏窗口)
        cmd_path = ua.stage_and_relaunch(
            str(staging_dir), str(install_dir), "CostFlow.exe", pid=fake_pid
        )
        assert os.path.isfile(cmd_path), "stage_and_relaunch 应写出 cmd 文件"

        # 6) 等 5 秒让 helper 起来开始 :waitloop
        time.sleep(5)

        # 7) 杀假 app — helper 看到 PID 消失就会出 waitloop 进入 taskkill + robocopy
        fake_app.terminate()
        try:
            fake_app.wait(timeout=10)
        except subprocess.TimeoutExpired:
            fake_app.kill()
            fake_app.wait(timeout=5)

        # 8) 等 helper 跑完 robocopy + copy + 写 marker (Defender 实时扫描可能慢, 给 60 秒)
        ok_marker = fake_localappdata / "CostFlow" / "UPDATE_OK.txt"
        failed_marker = fake_localappdata / "CostFlow" / "UPDATE_FAILED.txt"
        got = _wait_for(
            lambda: ok_marker.is_file() or failed_marker.is_file(),
            timeout=60,
            poll=1.0,
        )
        assert got, (
            f"helper 60 秒内没写任何 marker — 可能 helper 没起来 / cmd 解析失败。\n"
            f"cmd 文件: {cmd_path}\n"
            f"cmd 内容前 500 字符: {open(cmd_path, encoding='utf-8', errors='replace').read()[:500]}"
        )

        # 9) 必须是 OK marker, 不能是 FAILED
        if failed_marker.is_file():
            pytest.fail(
                f"helper 写了 FAILED marker (应该成功):\n"
                f"  内容: {failed_marker.read_text(encoding='utf-8', errors='replace')}\n"
                f"  helper log: {open(os.path.join(os.environ.get('TEMP', '/tmp'), 'costflow_update.log'), encoding='utf-8', errors='replace').read() if os.path.isfile(os.path.join(os.environ.get('TEMP', '/tmp'), 'costflow_update.log')) else '(no log)'}"
            )

        # 10) 真验文件被换
        assert (install_dir / "CostFlow.exe").read_bytes() == b"NEW_EXE_v2.1.10-test", "exe 没被换"
        assert (install_dir / "_internal" / "costflow" / "__init__.py").read_text(
            encoding="utf-8"
        ).strip() == '__version__ = "2.1.10-test1"', (
            "_internal/costflow/__init__.py 没被换 — 这正是缺陷 ④ 非对称残局的核心"
        )
        assert (install_dir / "_internal" / "costflow" / "NEW_ONLY.txt").is_file(), (
            "新文件没复制过来"
        )
        assert not (install_dir / "_internal" / "costflow" / "OLD_ONLY.txt").is_file(), (
            "robocopy /MIR 应该删旧文件"
        )

    finally:
        # 兜底清残留
        if fake_app.poll() is None:
            fake_app.kill()
            fake_app.wait(timeout=5)


@pytest.mark.timeout(120)
def test_helper_writes_FAILED_marker_when_robocopy_source_missing(tmp_path, monkeypatch):
    """钉死缺陷 ④ 的 fail-loud 修复: robocopy rc≥8 时 helper 必须写 FAILED marker, 不冒装成功。

    最直接的触发方式: 让 robocopy 的源目录不存在 → rc=16 (序列严重错). 这能真实验
    "if %RC_ROBO% GEQ 8 goto failmark" 分支真的跳到 :failmark, 不会继续 copy exe + start.
    (Python 文件句柄锁是 SHARE 模式, 没法模拟 Defender 真锁; 这是次优但更可控的失败模式.)
    """
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (install_dir / "CostFlow.exe").write_bytes(b"OLD_EXE_must_survive")
    old_internal = install_dir / "_internal" / "costflow"
    old_internal.mkdir(parents=True)
    (old_internal / "__init__.py").write_text('__version__ = "2.1.9"\n', encoding="utf-8")

    # ★关键: staging_dir 存在但 staging_dir/_internal 不存在 → robocopy 源不存在 → rc=16
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    (staging_dir / "CostFlow.exe").write_bytes(b"NEW_EXE_should_not_be_copied")
    # 故意不创建 staging_dir/_internal/

    fake_localappdata = tmp_path / "appdata"
    fake_localappdata.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(fake_localappdata))

    fake_app = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(180)"],
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )

    try:
        ua.stage_and_relaunch(str(staging_dir), str(install_dir), "CostFlow.exe", pid=fake_app.pid)
        time.sleep(3)
        fake_app.terminate()
        fake_app.wait(timeout=10)

        # 等 helper 决出胜负(robocopy 直接失败, 不会重试; <30 秒)
        ok_marker = fake_localappdata / "CostFlow" / "UPDATE_OK.txt"
        failed_marker = fake_localappdata / "CostFlow" / "UPDATE_FAILED.txt"
        got = _wait_for(
            lambda: ok_marker.is_file() or failed_marker.is_file(),
            timeout=60,
            poll=1.0,
        )
        assert got, "helper 60 秒内连 marker 都没写"

        # ★核心: robocopy 失败时不能写 OK marker(那才是 owner 三次被骗的"冒装成功"症状)。
        assert not ok_marker.is_file(), (
            "robocopy rc≥8 时居然写了 OK marker — 缺陷 ④ 的 fail-loud 修复无效!"
        )
        assert failed_marker.is_file(), "robocopy 失败必须写 FAILED marker(fail-loud 出口)"
        # FAILED marker 应该含 rc 信息
        detail = failed_marker.read_text(encoding="utf-8", errors="replace")
        assert "robocopy_rc=" in detail, f"FAILED marker 应记录 rc, 实际: {detail}"

        # ★关键: exe 没被换(因为 robocopy 失败前就跳了 :failmark, 不会跑到 copy /y)
        assert (install_dir / "CostFlow.exe").read_bytes() == b"OLD_EXE_must_survive", (
            "robocopy 失败时 exe 不应该被换 — 否则就是非对称残局了"
        )

        # check_and_prompt_swap_failure 应该能读到这个 marker
        from costflow.services import update_apply as ua_local

        detail_read = ua_local.read_swap_failure_marker()
        assert detail_read is not None and "robocopy_rc=" in detail_read, (
            "read_swap_failure_marker 没读到 helper 写的 FAILED marker"
        )

    finally:
        if fake_app.poll() is None:
            fake_app.kill()
            fake_app.wait(timeout=5)
