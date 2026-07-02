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
    # 对抗 review H1: pre-release 后缀整段丢弃(不再让 'beta1' 漏一个 1 出来污染 tuple)。
    assert parse_version("v2.0.0-beta1") == (2, 0, 0)


def test_is_newer_numeric_not_lexicographic():
    assert is_newer("2.10.0", "2.9.0")  # 数值比较: 10 > 9(字符串会错判)
    assert is_newer("2.0.1", "2.0.0")
    assert is_newer("2.1.0", "2.0.5")
    assert not is_newer("2.0.0", "2.0.0")  # 相等不算新
    assert not is_newer("2.0", "2.0.0")  # 补零对齐: 2.0 == 2.0.0
    assert not is_newer("1.9.9", "2.0.0")


def test_parse_version_strips_prerelease_and_build_metadata():
    """★对抗 review H1/M1: SemVer pre-release/build 后缀必须丢弃, 否则稳定版会被锁只读。

    旧实现 `r'[.\\-+]'` split + 段内 \\d+ 会把 '2.1.8-rc1' 解为 (2,1,8,1) > (2,1,8); manifest 一旦
    错发 rc 版当 latest, 全部稳定版客户端被错认为旧 → 强制更新 → 数据访问被锁。"""
    # pre-release: 整段丢弃 → 与稳定版同号(偏保守, 不误锁)
    assert parse_version("2.1.8-rc1") == parse_version("2.1.8")
    assert parse_version("2.1.8-beta2") == parse_version("2.1.8")
    assert not is_newer("2.1.8-rc1", "2.1.8")  # 等价, 不是「更新」
    assert not is_newer("2.1.8", "2.1.8-rc1")
    # build metadata: '+' 后丢弃
    assert parse_version("2.1.8+20260623") == parse_version("2.1.8")
    assert parse_version("2.1.8+sha.abc") == parse_version("2.1.8")
    assert not is_newer("2.1.8+12345", "2.1.8")
    # 二者并存
    assert parse_version("2.1.8-rc1+sha.abc") == parse_version("2.1.8")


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
    assert info.supported  # 等于最新版 → 受支持(不锁只读)


def test_check_for_update_missing_latest_degrades_safe():
    info = check_for_update({}, "2.0.0")
    assert not info.available and info.latest_version == "2.0.0"
    assert info.supported  # 拿不到最新版信息 → 不锁(安全降级, 绝不无故拦人)


def test_check_for_update_below_latest_is_unsupported():
    """★owner 2026-06-23 铁律: 只要本机低于最新版就是旧版 → supported=False → 只读 + 强制更新。

    治三大漏洞: ①旧版可编辑致数据错乱 ②旧版不提醒更新 ③跳级更新没机制。"""
    info = check_for_update({"latest_version": "2.1.8"}, "2.1.6")
    assert info.available
    assert not info.supported  # 2.1.6 < 2.1.8 → 只读 + 强制更新
    # 没设 min_supported_version 也照样锁(这正是新规则的核心)。
    assert info.min_supported_version == ""


def test_check_for_update_equal_latest_supported_no_floor():
    """边界: current == latest 不算旧, 不锁。"""
    info = check_for_update({"latest_version": "2.1.8"}, "2.1.8")
    assert not info.available
    assert info.supported


def test_check_for_update_min_supported_as_override():
    """min_supported_version 仍作 override; floor>latest 时按 M2 修复忽略(避死锁)。"""
    # 2.1.0 < latest 2.2.0 → 按 latest 规则就该只读, 不需 floor 介入。
    info = check_for_update({"latest_version": "2.2.0", "min_supported_version": "2.1.0"}, "2.0.0")
    assert not info.supported


def test_check_for_update_floor_above_latest_is_ignored():
    """★对抗 review M2: floor > latest = manifest 配置错; 不能让已在最新版的客户死锁。"""
    # latest=2.1.0 + current=2.1.0 + floor=2.2.0(错配 > latest)
    # 原行为: supported_by_floor=False → 只读 + available=False → 死锁。
    # 修复后: floor 被忽略 → supported=True, 用户照常工作。
    info = check_for_update({"latest_version": "2.1.0", "min_supported_version": "2.2.0"}, "2.1.0")
    assert info.supported  # 错配 floor 被忽略
    assert not info.available


def test_check_for_update_non_numeric_latest_degrades_safe():
    """★对抗 review M3: 'latest'/'stable' 这种非数字 latest_version → 视为坏配, 退回不锁。"""
    # parse_version('latest') → (0,) 旧逻辑会让真正的新版永远检测不到; 这里整段当 manifest 坏掉。
    info = check_for_update({"latest_version": "latest"}, "2.1.8")
    assert not info.available  # 不报「有更新」
    assert info.supported  # 不锁只读
    info2 = check_for_update({"latest_version": "stable"}, "2.1.8")
    assert info2.supported and not info2.available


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
    assert not info.supported  # 2.0.0 < 2.1.0(且 < latest 2.2.0)→ 只读
    # 达到 floor 但仍低于 latest → 新规则下仍不受支持(owner 2026-06-23)。
    info2 = check_for_update({"latest_version": "2.2.0", "min_supported_version": "2.1.0"}, "2.1.0")
    assert not info2.supported  # 2.1.0 < latest 2.2.0 → 只读 + 强制更新
    # 达到 latest 才算受支持。
    ok = check_for_update({"latest_version": "2.2.0", "min_supported_version": "2.1.0"}, "2.2.0")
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


# ---------------------------------------------------------------------------
# 离线宽限期(owner 2026-06-23, 7天): 拿不到 manifest 时用上次缓存续命; 超期切只读。
# ---------------------------------------------------------------------------


def test_grace_period_cache_save_and_load(tmp_path):
    """成功取到 manifest 必须缓存 JSON + 时间戳到 settings, load 能还原。"""
    import json
    import time

    from costflow.db import SettingsDAO, open_db
    from costflow.services.update_checker import (
        _CACHE_KEY_MANIFEST,
        _CACHE_KEY_TS,
        _load_manifest_cache,
        _save_manifest_cache,
    )

    db = open_db(str(tmp_path / "t.db"))
    manifest = {"latest_version": "2.1.8", "url": "https://x/z.zip", "sha256": "abc"}
    _save_manifest_cache(db, manifest)

    raw = SettingsDAO(db).get(_CACHE_KEY_MANIFEST)
    assert raw and json.loads(raw)["latest_version"] == "2.1.8"
    assert SettingsDAO(db).get(_CACHE_KEY_TS) is not None

    loaded, ts = _load_manifest_cache(db)
    assert loaded == manifest
    assert ts > 0 and abs(ts - time.time()) < 5  # 时间戳接近现在

    db.close()


def test_grace_period_within_7_days_uses_cache(tmp_path, monkeypatch, qapp):
    """网失败 + 缓存 ≤7天 → 用缓存的 manifest 结论, supported / available 照旧。"""
    import time

    from costflow.db import SettingsDAO, open_db
    from costflow.services.update_checker import (
        _CACHE_KEY_MANIFEST,
        _CACHE_KEY_TS,
        UpdateCheckService,
    )

    db = open_db(str(tmp_path / "t.db"))
    s = SettingsDAO(db)
    import json

    # 6 天前缓存: latest=2.1.8。
    s.set(_CACHE_KEY_MANIFEST, json.dumps({"latest_version": "2.1.8"}))
    s.set(_CACHE_KEY_TS, str(int(time.time() - 6 * 24 * 3600)))

    # 模拟网络失败。
    from costflow.services import update_checker

    def _fail(*a, **k):
        raise RuntimeError("network down")

    monkeypatch.setattr(update_checker, "fetch_manifest", _fail)

    svc = UpdateCheckService("2.1.6", "https://x/manifest.json", db=db)
    got = []
    svc.checkFinished.connect(lambda info: got.append(info))
    svc._safe_check()  # 同步跑, 避免线程
    assert len(got) == 1
    info = got[0]
    assert info.latest_version == "2.1.8"
    assert not info.supported  # 2.1.6 < 2.1.8 → 只读
    assert not info.offline_grace_expired  # 6 天还在宽限期内
    db.close()


def test_grace_period_beyond_7_days_emits_expired(tmp_path, monkeypatch, qapp):
    """网失败 + 缓存 >7天 → offline_grace_expired=True + supported=False。"""
    import json
    import time

    from costflow.db import SettingsDAO, open_db
    from costflow.services.update_checker import (
        _CACHE_KEY_MANIFEST,
        _CACHE_KEY_TS,
        UpdateCheckService,
    )

    db = open_db(str(tmp_path / "t.db"))
    s = SettingsDAO(db)
    # 8 天前缓存。
    s.set(_CACHE_KEY_MANIFEST, json.dumps({"latest_version": "2.1.8"}))
    s.set(_CACHE_KEY_TS, str(int(time.time() - 8 * 24 * 3600)))

    from costflow.services import update_checker

    monkeypatch.setattr(
        update_checker,
        "fetch_manifest",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")),
    )

    svc = UpdateCheckService("2.1.8", "https://x/manifest.json", db=db)
    got = []
    svc.checkFinished.connect(lambda info: got.append(info))
    svc._safe_check()
    assert len(got) == 1
    info = got[0]
    assert info.offline_grace_expired  # 超期标志
    assert not info.supported  # 强制只读
    db.close()


def test_grace_period_no_cache_falls_back_to_failure(tmp_path, monkeypatch, qapp):
    """网失败 + 无缓存(首次安装离线启动) → 老行为 checkFailed, 绝不无故锁人。"""
    from costflow.db import open_db
    from costflow.services import update_checker
    from costflow.services.update_checker import UpdateCheckService

    db = open_db(str(tmp_path / "t.db"))
    monkeypatch.setattr(
        update_checker,
        "fetch_manifest",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")),
    )

    svc = UpdateCheckService("2.1.8", "https://x/manifest.json", db=db)
    fails = []
    finishes = []
    svc.checkFailed.connect(lambda m: fails.append(m))
    svc.checkFinished.connect(lambda i: finishes.append(i))
    svc._safe_check()
    assert len(fails) == 1 and not finishes  # 无缓存绝不发 supported=False, 静默失败
    db.close()


def test_save_cache_skips_empty_manifest(tmp_path):
    """★对抗 review M4: 空 manifest / 无 latest_version 不写缓存(否则一次坏响应抹掉好缓存)。"""
    import json

    from costflow.db import SettingsDAO, open_db
    from costflow.services.update_checker import (
        _CACHE_KEY_BLOB,
        _load_manifest_cache,
        _save_manifest_cache,
    )

    db = open_db(str(tmp_path / "t.db"))
    # 先存一份好缓存
    _save_manifest_cache(db, {"latest_version": "2.1.8", "url": "x", "sha256": "abc"})
    good_blob = SettingsDAO(db).get(_CACHE_KEY_BLOB)
    assert good_blob and json.loads(good_blob)["manifest"]["latest_version"] == "2.1.8"

    # 模拟坏响应: 空 dict / 无 latest_version → 不能覆盖好缓存
    _save_manifest_cache(db, {})
    _save_manifest_cache(db, {"notes": "无 latest"})
    after_blob = SettingsDAO(db).get(_CACHE_KEY_BLOB)
    assert after_blob == good_blob  # 好缓存被保护

    loaded, ts = _load_manifest_cache(db)
    assert loaded is not None and loaded.get("latest_version") == "2.1.8"
    assert ts > 0
    db.close()


def test_cache_blob_is_atomic_single_key(tmp_path):
    """★对抗 review M6: manifest + ts 必须存在同一条 settings 行(防交错读)。"""
    import json

    from costflow.db import SettingsDAO, open_db
    from costflow.services.update_checker import _CACHE_KEY_BLOB, _save_manifest_cache

    db = open_db(str(tmp_path / "t.db"))
    _save_manifest_cache(db, {"latest_version": "2.1.8"})
    blob = SettingsDAO(db).get(_CACHE_KEY_BLOB)
    assert blob, "blob 必须写入"
    obj = json.loads(blob)
    # 单条记录同时含 manifest + ts, _load 时不可能看到「新 manifest + 旧 ts」组合
    assert isinstance(obj.get("manifest"), dict)
    assert obj["manifest"].get("latest_version") == "2.1.8"
    assert isinstance(obj.get("ts"), int)
    db.close()


def test_grace_period_handles_clock_skew_future_ts(tmp_path, monkeypatch, qapp):
    """★对抗 review M5: cached_ts > now(时钟向前漂)→ 用 abs(age), 超期仍触发。"""
    import json
    import time

    from costflow.db import SettingsDAO, open_db
    from costflow.services import update_checker
    from costflow.services.update_checker import _CACHE_KEY_BLOB, UpdateCheckService

    db = open_db(str(tmp_path / "t.db"))
    # 假数据: ts 在 10 天后(时钟向前漂 10 天)
    future_ts = int(time.time() + 10 * 24 * 3600)
    blob = {"manifest": {"latest_version": "2.1.8"}, "ts": future_ts}
    SettingsDAO(db).set(_CACHE_KEY_BLOB, json.dumps(blob))

    monkeypatch.setattr(
        update_checker,
        "fetch_manifest",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")),
    )
    svc = UpdateCheckService("2.1.8", "https://x/m.json", db=db)
    got = []
    svc.checkFinished.connect(lambda i: got.append(i))
    svc._safe_check()
    assert len(got) == 1
    # 10 天 > 7 天 grace, abs() 修复后会触发 expired
    assert got[0].offline_grace_expired
    db.close()


def test_grace_period_success_refreshes_cache(tmp_path, monkeypatch, qapp):
    """成功取 manifest → 缓存被更新(time 戳推前)。"""
    import time

    from costflow.db import SettingsDAO, open_db
    from costflow.services import update_checker
    from costflow.services.update_checker import _CACHE_KEY_TS, UpdateCheckService

    db = open_db(str(tmp_path / "t.db"))
    SettingsDAO(db).set(_CACHE_KEY_TS, "0")  # 老时间

    monkeypatch.setattr(
        update_checker, "fetch_manifest", lambda *a, **k: {"latest_version": "2.1.8"}
    )
    svc = UpdateCheckService("2.1.8", "https://x/manifest.json", db=db)
    svc._safe_check()
    ts_now = SettingsDAO(db).get(_CACHE_KEY_TS)
    assert ts_now is not None and int(float(ts_now)) > 0
    assert abs(time.time() - float(ts_now)) < 5
    db.close()


def test_cache_fallback_uses_velopack_current_version(tmp_path, monkeypatch, qapp):
    import time

    from costflow.db import open_db
    from costflow.services import update_checker
    from costflow.services.update_checker import UpdateCheckService
    from costflow.services.updater import UpdateInfo

    db = open_db(str(tmp_path / "t.db"))
    monkeypatch.setattr(
        update_checker,
        "_load_manifest_cache",
        lambda db_: ({"latest_version": "2.1.20"}, time.time()),
    )
    monkeypatch.setattr(
        "costflow.services.velopack_bridge.is_velopack_installed",
        lambda: True,
    )
    monkeypatch.setattr(
        "costflow.services.velopack_bridge.velopack_current_version",
        lambda: "2.1.20",
    )
    seen = []

    def fake_check_for_update(manifest, current):
        seen.append(current)
        return UpdateInfo(False, current, manifest["latest_version"])

    monkeypatch.setattr(update_checker, "check_for_update", fake_check_for_update)
    svc = UpdateCheckService("2.1.19", "https://x/manifest.json", db=db)
    got = []
    svc.checkFinished.connect(lambda info: got.append(info))

    svc._handle_cache_fallback("network down")

    assert seen == ["2.1.20"]
    assert got[0].current_version == "2.1.20"
    db.close()
