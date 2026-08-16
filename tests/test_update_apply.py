"""自动增量更新(services/update_apply + scripts/make_update_package)单测。

只测**可离线、无副作用**的部分: 助手脚本生成 / zip 解压 / 更新包打包(排除模型) / 缺地址即拒。
真正的下载/换码/重启依赖真实发布包 + owner 服务器, 端到端在发布时验证。
"""

from __future__ import annotations

import importlib.util
import os
import zipfile
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from costflow.services import update_apply as ua


@dataclass
class _Info:
    url: str = ""
    sha256: str = ""


def test_build_swap_script_has_key_steps():
    # ★换码助手是 cmd 批处理(不是 PowerShell): 不受组策略执行策略限制, 用户机也能跑。
    s = ua.build_swap_script(
        1234, r"C:\tmp\pkg", r"C:\Program Files\CostFlow", "CostFlow.exe", r"C:\tmp\u.log"
    )
    assert "@echo off" in s  # 是批处理
    assert "powershell" not in s.lower()  # 绝不用 PowerShell(执行策略坑)
    assert "Start-Transcript" not in s
    assert "tasklist" in s and "1234" in s  # 等旧进程退出
    assert "taskkill /pid 1234 /f" in s  # 强杀残留释放文件锁
    assert "robocopy" in s and "_internal" in s  # 镜像新代码
    assert "CostFlow.exe" in s
    assert 'start "" ' in s  # 重启
    assert 'del "%~f0"' in s  # 自清理脚本
    # 绝不提及模型/用户数据目录。
    assert "translation_model" not in s


def test_build_swap_script_checks_errorlevel_and_writes_markers():
    """缺陷 ④ 守卫(2026-06-24 深度研究确认 + owner 真测后再加固): 全脚本必须每步 errorlevel 检查,
    robocopy/copy 失败时写 FAILED marker + 不冒装成功; 成功时写 OK marker; 失败路径不冒 start exe;
    alive marker 必须最早写让 app 启动时能区分"helper 没起来"vs"helper 起来了但失败"。"""
    s = ua.build_swap_script(
        9012, r"C:\tmp\pkg", r"C:\Program Files\CostFlow", "CostFlow.exe", r"C:\tmp\u.log"
    )
    assert "RC_ROBO" in s, "缺 robocopy errorlevel 保存"
    assert "if %RC_ROBO% GEQ 8 goto failmark" in s, "robocopy 失败必须跳 failmark"
    assert "RC_COPY" in s, "缺 exe copy errorlevel 保存"
    assert "if not %RC_COPY%==0 goto failmark" in s, "exe copy 失败必须跳 failmark"
    assert "%LOCALAPPDATA%\\CostFlow" in s, "marker 必须落在 LOCALAPPDATA\\CostFlow"
    assert ua.SWAP_STATE_OK in s, "缺 OK marker 写入"
    assert ua.SWAP_STATE_FAILED in s, "缺 FAILED marker 写入"
    # ★2026-06-24 加固后参数: ping -n 16(~15s) 抵 PyInstaller mmap'd dll/.pyd ImageSection 释放;
    # robocopy /R:30 /W:2(~60s) 抵 Defender 实时扫描持续时长。
    assert "ping -n 16" in s, "taskkill 后必须等 ≥15s 让 Win 释放 mmap 锁(PyInstaller .pyd/.dll)"
    assert "/R:30" in s, "robocopy 重试预算须 ≥60s 抵 Defender 持续扫描"
    # ★alive marker 必须在 :waitloop 之前(即任何耗时操作之前)写入, 让 app 启动期能区分:
    # 没 alive = helper 完全没起来; alive 在 + 无 OK/FAILED = 跑半截被杀; alive + OK = 成功; alive + FAILED = robocopy/copy 失败。
    alive_idx = s.find(ua.SWAP_STATE_ALIVE)
    waitloop_idx = s.find(":waitloop")
    assert alive_idx > 0, "缺 alive marker 写入"
    assert alive_idx < waitloop_idx, "alive marker 必须在 waitloop 前写入(区分 helper 启没启来)"
    # ★失败路径**不能** start exe (workflow #3 确诊设计 bug). 若失败时还 start 旧 exe, 用户以为
    # 更新成功了实际没换码 = 静默回滚骗用户。
    failmark_idx = s.find(":failmark")
    cleanup_idx = s.find(":cleanup")
    fail_block = s[failmark_idx:cleanup_idx]
    assert 'start ""' not in fail_block, (
        "失败路径(:failmark→:cleanup)必须**不** start exe — fail-loud 而非静默回滚"
    )


def test_extract_zip_roundtrip(tmp_path):
    src = tmp_path / "src"
    (src / "_internal").mkdir(parents=True)
    (src / "CostFlow.exe").write_bytes(b"EXE")
    (src / "_internal" / "a.pyc").write_bytes(b"CODE")
    zpath = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.write(src / "CostFlow.exe", "CostFlow.exe")
        z.write(src / "_internal" / "a.pyc", "_internal/a.pyc")
    out = tmp_path / "out"
    ua.extract_zip(str(zpath), str(out))
    assert (out / "CostFlow.exe").is_file()
    assert (out / "_internal" / "a.pyc").is_file()


def test_download_and_apply_rejects_missing_url_or_sha():
    with pytest.raises(ua.UpdateApplyError) as missing_url:
        ua.download_and_apply(_Info(url="", sha256=""))
    assert missing_url.value.reason_code == "manifest_incomplete"
    with pytest.raises(ua.UpdateApplyError) as missing_sha:
        ua.download_and_apply(_Info(url="http://x/y.zip", sha256=""))
    assert missing_sha.value.reason_code == "manifest_incomplete"


def test_update_failure_and_recovery_messages_are_bilingual_and_sanitized():
    from costflow.services.i18n import set_language

    failure = {
        "reason_code": "integrity_failed",
        "diagnostics_id": "diag-update-1",
    }
    set_language("zh")
    assert "完整性校验失败" in ua.update_failure_message(failure)
    zh_recovery = ua.swap_failure_message(
        "helper_failed", diagnostics_id="diag-helper-1"
    )
    assert "诊断编号：diag-helper-1" in zh_recovery
    assert "robocopy_rc" not in zh_recovery

    set_language("en")
    try:
        assert "integrity check" in ua.update_failure_message(failure)
        en_recovery = ua.swap_failure_message(
            "helper_failed", diagnostics_id="diag-helper-1"
        )
        assert "diagnostics ID: diag-helper-1" in en_recovery
        assert "fix_update.cmd" in en_recovery
    finally:
        set_language("zh")


def test_swap_failure_marker_roundtrip(tmp_path, monkeypatch):
    """marker 读写守卫: read 在文件不存在时返 None, 存在时读到内容; clear 删两个 marker。"""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    # 没有 marker → None
    assert ua.read_swap_failure_marker() is None
    # 写一个 FAILED marker
    state_dir = tmp_path / ua.SWAP_STATE_DIR_REL
    state_dir.mkdir()
    (state_dir / ua.SWAP_STATE_FAILED).write_text("robocopy_rc=8 copy_rc=0", encoding="utf-8")
    (state_dir / ua.SWAP_STATE_OK).write_text("updated", encoding="utf-8")
    detail = ua.read_swap_failure_marker()
    assert detail == "robocopy_rc=8 copy_rc=0"
    # clear 必须删两个
    ua.clear_swap_markers()
    assert not (state_dir / ua.SWAP_STATE_FAILED).exists()
    assert not (state_dir / ua.SWAP_STATE_OK).exists()
    # clear 在已不存在时不抛
    ua.clear_swap_markers()


def test_check_and_prompt_swap_failure_skips_under_pytest(monkeypatch, tmp_path):
    """pytest 下绝不弹 msgbox(避免阻塞 CI/手动测), 即便 marker 存在也直返 False。"""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    state_dir = tmp_path / ua.SWAP_STATE_DIR_REL
    state_dir.mkdir()
    (state_dir / ua.SWAP_STATE_FAILED).write_text("test", encoding="utf-8")
    # PYTEST_CURRENT_TEST 已自动由 pytest 设置
    assert ua.check_and_prompt_swap_failure() is False
    # marker 不应被清(没真弹窗就别清, 留给真实启动)
    assert (state_dir / ua.SWAP_STATE_FAILED).exists()


def _load_scripts_module(name: str):
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts", f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_make_update_package():
    return _load_scripts_module("make_update_package")


def test_release_to_cos_download_url_and_resolve(monkeypatch):
    rel = _load_scripts_module("release_to_cos")
    assert (
        rel.download_url("costflow-1300000000", "ap-shanghai", "CostFlow-2.1.0.zip")
        == "https://costflow-1300000000.cos.ap-shanghai.myqcloud.com/costflow/CostFlow-2.1.0.zip"
    )
    # 环境变量回退(无 ~/.cos.conf / 无 --bucket 时)。
    monkeypatch.setenv("COS_BUCKET", "b-123")
    monkeypatch.setenv("COS_REGION", "ap-guangzhou")
    monkeypatch.setattr(rel, "_cos_conf", lambda: {})
    args = type("A", (), {"bucket": "", "region": ""})()
    assert rel.resolve_bucket_region(args) == ("b-123", "ap-guangzhou")


def test_make_update_package_excludes_model(tmp_path):
    mup = _load_make_update_package()
    dist = tmp_path / "CostFlow"
    (dist / "_internal").mkdir(parents=True)
    (dist / "CostFlow.exe").write_bytes(b"EXEBYTES")
    (dist / "_internal" / "base.pyc").write_bytes(b"x" * 100)
    # 这两个必须被排除出更新包(模型不变、自检产物无关)。
    (dist / "translation_model").mkdir()
    (dist / "translation_model" / "blob").write_bytes(b"y" * 5000)
    (dist / "_selftest.txt").write_text("ok")

    out = tmp_path / "rel"
    # ★更新 bug 根治后: build_package 的版本号必须等于 costflow.__version__(否则报错), 故用它而非
    # 硬编码版本, 测试才不随版本号变更而失效。
    from costflow import __version__

    manifest = mup.build_package(
        __version__, str(dist), str(out), url=f"http://srv/CostFlow-{__version__}.zip"
    )
    zip_path = out / f"CostFlow-{__version__}.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
    assert "CostFlow.exe" in names
    assert any(n.replace("\\", "/").startswith("_internal/") for n in names)
    assert not any("translation_model" in n for n in names)  # 模型不进更新包
    assert manifest["latest_version"] == __version__
    assert len(manifest["sha256"]) == 64
    # manifest 的 sha256 必须等于 zip 的真实 sha256(供客户端校验)。
    from costflow.services.updater import sha256_file

    assert manifest["sha256"] == sha256_file(str(zip_path))


def test_update_apply_preparation_stops_background_work(monkeypatch):
    from costflow.app.main_window import MainWindow
    from costflow.services import velopack_bridge

    log_messages = []
    monkeypatch.setattr(velopack_bridge, "log_update_phase", log_messages.append)
    monkeypatch.setattr(
        "costflow.services.ollama_runtime.stop_engine",
        lambda: log_messages.append("ollama_stopped"),
    )

    class _Driver:
        def __init__(self):
            self.calls = []

        def stop(self):
            self.calls.append("stop")

        def push_now_bounded(self):
            self.calls.append("push_now_bounded")

    class _Cache:
        def __init__(self):
            self.calls = []

        def snapshot(self):
            self.calls.append("snapshot")

        def stop(self):
            self.calls.append("stop")

    class _Timer:
        def __init__(self):
            self.stopped = False

        def stop(self):
            self.stopped = True

    class _Db:
        def __init__(self):
            self.truncate = None

        def checkpoint(self, *, truncate=False):
            self.truncate = truncate

    class _Worker:
        def __init__(self):
            self.calls = []
            self.running = True

        def stop(self):
            self.calls.append("stop")

        def cancel(self):
            self.calls.append("cancel")

        def request_abort(self):
            self.calls.append("request_abort")

        def requestInterruption(self):
            self.calls.append("requestInterruption")

        def isRunning(self):
            return self.running

        def wait(self, timeout_ms):
            self.calls.append(("wait", timeout_ms))
            self.running = False
            return True

    driver = _Driver()
    cache = _Cache()
    db = _Db()
    timer = _Timer()
    download_worker = _Worker()
    split_worker = _Worker()
    source_worker = _Worker()
    window = SimpleNamespace(
        _costflow_sync_driver=driver,
        _costflow_cache=cache,
        _costflow_db=db,
        refresh_reload_timer=timer,
        download_active=True,
        lark_refresh_active=True,
        ramp_refresh_active=True,
        refresh_pending={"speed"},
        source_refresh_workers={"speed": source_worker},
        worker=download_worker,
        excel_worker=None,
        lark_refresh_worker=None,
        ramp_refresh_worker=None,
        recalculate_worker=None,
        _costflow_load_worker=None,
        _split_precompute_worker=split_worker,
        _data_source_import_worker=None,
        _translation_worker=None,
        _v2_ai_cost_worker=None,
        _v2_ai_cost_batch_worker=None,
        _v2_grid_build_worker=None,
        _v2_footer_warm_worker=None,
    )
    window._v2_stop_presence = lambda: log_messages.append("presence_stopped")
    window._v2_flush_active_filters = lambda: log_messages.append("filters_flushed")
    window._v2_log_update_apply_shutdown = MainWindow._v2_log_update_apply_shutdown.__get__(window)
    window._v2_stop_worker_for_update_apply = MainWindow._v2_stop_worker_for_update_apply.__get__(
        window
    )

    MainWindow._v2_prepare_for_update_apply(window, "manual")

    assert driver.calls == ["stop", "push_now_bounded"]
    assert cache.calls == ["snapshot", "stop"]
    assert timer.stopped is True
    assert db.truncate is True
    assert window.download_active is False
    assert window.lark_refresh_active is False
    assert window.ramp_refresh_active is False
    assert window.refresh_pending == set()
    assert window.source_refresh_workers == {}
    assert "presence_stopped" in log_messages
    assert "filters_flushed" in log_messages
    assert "ollama_stopped" in log_messages
    assert any("update_shutdown start (manual)" in msg for msg in log_messages)
    assert any("update_shutdown done (manual)" in msg for msg in log_messages)
    assert download_worker.calls == [
        "stop",
        "cancel",
        "request_abort",
        "requestInterruption",
        ("wait", 1500),
    ]
    assert split_worker.calls == download_worker.calls
    assert source_worker.calls == download_worker.calls
