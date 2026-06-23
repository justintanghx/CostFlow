"""Phase 6 自动更新核心: 版本比较 / 清单解析 / sha256 校验(纯逻辑离线测)。"""

from __future__ import annotations

import hashlib

from costflow.services.updater import (
    check_for_update,
    is_newer,
    is_supported,
    parse_version,
    verify_download,
)


def test_parse_version_pads_and_numeric():
    assert parse_version("2.1") == (2, 1)
    assert parse_version("2.10.3") == (2, 10, 3)
    assert parse_version("") == (0,)
    assert parse_version("v2.0.0-beta1") == (2, 0, 0, 1)  # 非数字段计 0, 数字提取


def test_is_newer_numeric_not_lexicographic():
    assert is_newer("2.10.0", "2.9.0")  # 数值比较: 10 > 9(字符串会错判)
    assert is_newer("2.0.1", "2.0.0")
    assert is_newer("2.1.0", "2.0.5")
    assert not is_newer("2.0.0", "2.0.0")  # 相等不算新
    assert not is_newer("2.0", "2.0.0")  # 补零对齐: 2.0 == 2.0.0
    assert not is_newer("1.9.9", "2.0.0")


def test_check_for_update_available():
    info = check_for_update(
        {
            "latest_version": "2.1.0",
            "url": "https://x/CostFlow-2.1.0.zip",
            "sha256": "ABC123",
            "notes": "修了若干",
        },
        "2.0.0",
    )
    assert info.available
    assert info.latest_version == "2.1.0"
    assert info.url.endswith("2.1.0.zip")
    assert info.sha256 == "abc123"  # 归一小写
    assert info.notes == "修了若干"


def test_check_for_update_up_to_date():
    info = check_for_update({"latest_version": "2.0.0"}, "2.0.0")
    assert not info.available


def test_check_for_update_missing_latest_degrades_safe():
    info = check_for_update({}, "2.0.0")
    assert not info.available and info.latest_version == "2.0.0"


def test_verify_download_matches(tmp_path):
    p = tmp_path / "pkg.zip"
    data = b"hello costflow update"
    p.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    assert verify_download(str(p), digest)
    assert verify_download(str(p), digest.upper())  # 大小写无关
    assert not verify_download(str(p), "deadbeef")  # 不匹配


def test_swap_script_force_kills_old_process_before_mirroring():
    # ★2026-06-23 根治用户机更新失败: 换码助手是 cmd 批处理(不是 PowerShell, 后者受组策略执行策略
    # 限制在用户机不执行)。仍须: 先等旧进程退(tasklist 轮询)、退不干净就**强杀**(taskkill /f)释放
    # _internal 文件锁, 再 robocopy 镜像换码、再重启。
    from costflow.services.update_apply import build_swap_script

    s = build_swap_script(1234, r"C:\stg", r"C:\inst", "CostFlow.exe", r"C:\log.txt")
    assert "powershell" not in s.lower()  # 绝不用 PowerShell(执行策略坑)
    assert "tasklist" in s and "1234" in s  # 等旧进程退出
    assert "taskkill /pid 1234 /f" in s  # 强杀残留旧进程释放文件锁
    assert "robocopy" in s and "_internal" in s  # 镜像代码目录
    assert "CostFlow.exe" in s  # 覆盖 exe
    assert 'start "" ' in s  # 重新拉起
    # taskkill 必须排在 robocopy 之前(否则锁还在, 换码仍会失败)。
    assert s.index("taskkill /pid 1234 /f") < s.index("robocopy ")


def test_verify_download_requires_fingerprint(tmp_path):
    p = tmp_path / "pkg.zip"
    p.write_bytes(b"x")
    assert not verify_download(str(p), "")  # 无指纹 → 绝不放行
    assert not verify_download(str(tmp_path / "missing.zip"), "abc")  # 文件不存在 → False


# ---------------------------------------------------------------------------
# 硬化 A4: 最低可编辑版本(旧版只读) + 清单抓取 + 后台检查服务。
# ---------------------------------------------------------------------------


def test_is_supported_floor():
    assert is_supported("2.1.0", "2.0.0")  # 高于门槛 → 受支持
    assert is_supported("2.0.0", "2.0.0")  # 等于门槛 → 受支持
    assert not is_supported("1.9.0", "2.0.0")  # 低于门槛 → 不受支持(只读)
    assert is_supported("1.0.0", "")  # 没设门槛 → 永不锁只读


def test_check_for_update_carries_min_supported_and_supported_flag():
    info = check_for_update({"latest_version": "2.2.0", "min_supported_version": "2.1.0"}, "2.0.0")
    assert info.available  # 有新版
    assert info.min_supported_version == "2.1.0"
    assert not info.supported  # 2.0.0 < 2.1.0 → 只读
    # 达到门槛则 supported。
    ok = check_for_update({"latest_version": "2.2.0", "min_supported_version": "2.1.0"}, "2.1.0")
    assert ok.supported


def test_check_for_update_min_supported_without_latest():
    """服务器只发了「最低版要求」也要生效(没有 latest 也能判只读)。"""
    info = check_for_update({"min_supported_version": "2.0.0"}, "1.5.0")
    assert not info.available
    assert not info.supported


def test_fetch_manifest_empty_url_raises():
    import pytest

    from costflow.services.updater import fetch_manifest

    with pytest.raises(ValueError):
        fetch_manifest("")


def test_fetch_manifest_parses_json(monkeypatch):
    from costflow.services import updater

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"latest_version": "9.9.9"}

    class _Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, headers=None):
            # ★防陈旧修复(owner 报障): fetch_manifest 必须强制绕缓存 —— 一次性 query 参数 + no-cache 头,
            # 否则公司缓存代理给旧版机器返回陈旧 manifest, 永远检测不到新版。这里钉死, 撤回即红。
            assert "_t=" in url, "manifest 抓取必须带 cache-bust 一次性参数"
            assert headers and "no-cache" in str(headers.get("Cache-Control", "")), (
                "manifest 抓取必须带 Cache-Control: no-cache 头"
            )
            return _Resp()

    import httpx

    monkeypatch.setattr(httpx, "Client", _Client)
    out = updater.fetch_manifest("https://x/manifest.json")
    assert out["latest_version"] == "9.9.9"


def test_update_check_service_no_url_is_noop(qapp):
    from costflow.services.update_checker import UpdateCheckService

    svc = UpdateCheckService("2.0.0", "")
    # 没配地址 → check_async 直接返回, 不起线程、不抛错(单机/未配 COS 静默)。
    svc.check_async()


def test_resolve_manifest_url_precedence(tmp_path, monkeypatch):
    from costflow.db import SettingsDAO, open_db
    from costflow.services.update_checker import DEFAULT_MANIFEST_URL, resolve_manifest_url

    db = open_db(str(tmp_path / "t.db"))
    monkeypatch.delenv("COSTFLOW_MANIFEST_URL", raising=False)
    # 发布版把 COS 清单地址烤进默认值(分发副本开机自动查更新)→ 没配任何东西时退回该默认, 不再是空。
    assert resolve_manifest_url(db) == DEFAULT_MANIFEST_URL  # 默认 = 烤进的 COS 地址
    SettingsDAO(db).set("update.manifest_url", "https://setting/m.json")
    assert resolve_manifest_url(db) == "https://setting/m.json"  # 设置项 > 默认
    monkeypatch.setenv("COSTFLOW_MANIFEST_URL", "https://env/m.json")
    assert resolve_manifest_url(db) == "https://env/m.json"  # 环境变量优先
    db.close()
