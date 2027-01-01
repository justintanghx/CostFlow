"""硬化 A4 自动更新检查 —— 启动后台问一下服务器「有没有新版 / 本机还受不受支持」, 全程工作线程。

# 大白话
软件起来后, 在后台(不卡启动)读一次服务器上的 ``manifest.json``: ①有新版就提醒用户更新;
②如果本机版本**低于最新版**, 就把软件切成**只读**——除提醒更新外只能看、不能改(owner 2026-06-23
铁律: 低于最新=旧版可能用错误旧逻辑算, 不许编辑)。

# 离线宽限期(owner 2026-06-23: 7天)
读不到清单(无网/服务器挂)→ 用上次缓存的清单 + 时间戳:
  - ≤7 天: 用缓存的 supported/latest 结果, 不打扰用户(出差/网差也能正常工作);
  - >7 天: 发出 ``offline_grace_expired=True`` 的结果 → UI 切只读 + 弹「请联网」。
缓存清单的 query 参数已被剥掉, 防止 _t=timestamp 把同一份 manifest 缓存成不同条。

# 边界
本服务只做「读清单 + 给结论」。真正的下载/解压/换码/重启有副作用, 由 main_window 编排。
"""

from __future__ import annotations

import json
import os
import threading
import time

from PyQt6.QtCore import QObject, pyqtSignal

from costflow.services.error_guard import record_error_diagnostic

from .updater import UpdateInfo, check_for_update, fetch_manifest

#: 清单地址来源优先级: 环境变量 COSTFLOW_MANIFEST_URL > 设置项 ``update.manifest_url`` > 此默认值。
#: owner 的自建 COS(腾讯云轻量对象存储, 桶 costflow-1443255891 @ ap-shanghai); 烤进默认值 →
#: 所有分发出去的副本开机即自动查 COS 有没有新版(没清单则静默无操作, 有新版才弹一键更新)。
DEFAULT_MANIFEST_URL = "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/manifest.json"

#: 离线宽限期(秒): 拿不到 manifest 时, 上次缓存还能续命 7 天。owner 2026-06-23 选定。
OFFLINE_GRACE_SECONDS = 7 * 24 * 3600

#: SettingsDAO 中存最后一次成功 manifest 的 JSON 字符串。
_CACHE_KEY_MANIFEST = "update.last_manifest_json"
#: SettingsDAO 中存最后一次成功 manifest 的 Unix 时间戳。
_CACHE_KEY_TS = "update.last_manifest_ts"
#: 原子单键: 同时存 manifest + ts(对抗 review M6: 避免两个 SettingsDAO.set 之间被并发线程交错读到
#: 「新 manifest + 旧 ts」/「旧 manifest + 新 ts」)。新键负责读写主路径, 旧两键保留只读做向后兼容。
_CACHE_KEY_BLOB = "update.last_manifest_blob"


def _update_failure_payload(
    error: BaseException,
    *,
    context: str,
    reason_code: str = "",
) -> dict[str, str]:
    """Keep update failures language-neutral and diagnostics-bound."""

    return {
        "reason_code": str(
            reason_code
            or getattr(error, "reason_code", "")
            or "unexpected"
        ),
        "diagnostics_id": record_error_diagnostic(error, context=context),
    }


def resolve_manifest_url(db=None) -> str:
    """取清单地址: 环境变量 COSTFLOW_MANIFEST_URL > 设置 update.manifest_url > 默认。"""
    env = os.environ.get("COSTFLOW_MANIFEST_URL")
    if env:
        return env.strip()
    if db is not None:
        try:
            from ..db import SettingsDAO

            val = SettingsDAO(db).get("update.manifest_url")
            if val:
                return str(val).strip()
        except Exception:
            pass
    from . import github_channel, velopack_bridge
    from .updater import parse_version

    if velopack_bridge.is_velopack_installed() and parse_version(
        velopack_bridge.velopack_current_version()
    ) >= (2, 4, 33):
        return github_channel.ROOT
    return DEFAULT_MANIFEST_URL


def _save_manifest_cache(db, manifest: dict) -> None:
    """把成功取回的 manifest 缓存到 settings, 离线宽限期用它续命。

    对抗 review 修两枚:
    - **M4**: 空/无 latest_version 的 manifest 不写缓存(否则一次坏响应会把好缓存抹了, 之后 7 天
      全是「无更新+不锁」, 完全废掉宽限期+只读闸)。
    - **M6**: manifest + ts 写**一条** JSON, 单条 set 原子, 并发读写绝不撕。"""
    if db is None or not isinstance(manifest, dict):
        return
    if not str(manifest.get("latest_version") or "").strip():
        return  # M4: 没有 latest 的响应丢弃, 保留上次好缓存
    try:
        from ..db import SettingsDAO

        s = SettingsDAO(db)
        blob = json.dumps(
            {"manifest": manifest, "ts": int(time.time())}, ensure_ascii=False
        )
        s.set(_CACHE_KEY_BLOB, blob)  # M6: 一条 set, 原子
        # 兼容字段(给走旧键的调用方/测试看), 同样写但不在主路径依赖。
        s.set(_CACHE_KEY_MANIFEST, json.dumps(manifest, ensure_ascii=False))
        s.set(_CACHE_KEY_TS, str(int(time.time())))
    except Exception as e:  # noqa: BLE001 — 缓存失败不影响主流程
        print(f"update manifest cache write warning: {e}")


def _load_manifest_cache(db) -> tuple[dict | None, float]:
    """读上次成功 manifest + 时间戳。读不到/解析失败 → (None, 0.0)。

    优先读原子 blob(M6); 失败/旧客户端无 blob 时再读分离两键(向后兼容)。"""
    if db is None:
        return None, 0.0
    try:
        from ..db import SettingsDAO

        s = SettingsDAO(db)
        # 主路径: 原子 blob。
        raw = s.get(_CACHE_KEY_BLOB)
        if raw:
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict) and isinstance(obj.get("manifest"), dict):
                    return obj["manifest"], float(obj.get("ts") or 0)
            except (TypeError, ValueError):
                pass  # 落到旧键兜底
        # 旧两键兜底(初次升级时 blob 还没有)。
        raw_m = s.get(_CACHE_KEY_MANIFEST)
        ts_str = s.get(_CACHE_KEY_TS)
        if not raw_m or not ts_str:
            return None, 0.0
        manifest = json.loads(raw_m)
        if not isinstance(manifest, dict):
            return None, 0.0
        try:
            ts = float(ts_str)
        except (TypeError, ValueError):
            ts = 0.0
        return manifest, ts
    except Exception as e:  # noqa: BLE001 — 缓存读不出退回到无缓存路径
        print(f"update manifest cache read warning: {e}")
        return None, 0.0


class UpdateCheckService(QObject):
    """后台检查更新 / 受支持状态; 结果用信号回 UI 线程(自动排队, 安全)。

    传入 ``db`` 后, 成功取到的 manifest 会缓存到 settings, 失败时按 7 天宽限期续命:
      - 缓存 ≤7 天: 用缓存的 manifest 结论(supported / available) 当本次结果;
      - 缓存 >7 天 或 无缓存: 发出 ``offline_grace_expired=True`` + ``supported=False`` 让 UI 切只读。
    """

    checkFinished = pyqtSignal(object)  # updater.UpdateInfo
    checkFailed = pyqtSignal(str)
    checkUnavailable = pyqtSignal(str)

    def __init__(
        self,
        current_version: str,
        manifest_url: str,
        parent=None,
        *,
        verify_tls: bool = True,
        db=None,
        grace_seconds: int = OFFLINE_GRACE_SECONDS,
    ):
        super().__init__(parent)
        self._current = str(current_version or "0")
        self._url = str(manifest_url or "").strip()
        self._verify_tls = verify_tls
        self._db = db
        self._grace = int(grace_seconds)

    def check_async(self) -> None:
        """非阻塞触发一次检查; 没配清单地址直接静默不做(不锁只读、不提醒)。"""
        if not self._url:
            return
        threading.Thread(target=self._safe_check, daemon=True).start()

    def _safe_check(self) -> None:
        # ★2026-06-24 Velopack 迁移: 当前进程是 Velopack 装的 → 走 vp_check (拉 releases.win.json),
        # 否则走老 fetch_manifest (Inno Setup 用户兼容期). 7 天宽限期缓存对两路径同样适用。
        try:
            from .velopack_bridge import NotVelopackInstalled, is_velopack_installed, vp_check

            if is_velopack_installed():
                try:
                    # ★self._url 是 manifest.json 完整 URL (老 Inno Setup 用), Velopack 需要根 URL
                    # (它自己拼 /releases.win.json). 转换: 去掉 /manifest.json 后缀 + 拼 /velopack 子路径
                    # owner 2026-06-25: COS 上 Velopack 文件路径 = /costflow/velopack/RELEASES + releases.win.json
                    vp_url = self._url
                    if vp_url.endswith("/manifest.json"):
                        vp_url = vp_url[: -len("/manifest.json")] + "/velopack"
                    elif vp_url.endswith(".json"):
                        # 别的 manifest 文件名 (manifest-test.json 等)
                        vp_url = vp_url.rsplit("/", 1)[0] + "/velopack"
                    from . import github_channel

                    if github_channel.is_channel(vp_url):
                        vp_url = github_channel.ROOT
                    try:
                        result = vp_check(vp_url, timeout=15.0)
                    except github_channel.ChannelUnavailable:
                        # Temporary bridge for networks that cannot reach GitHub.
                        vp_url = DEFAULT_MANIFEST_URL.rsplit("/", 1)[0] + "/velopack"
                        result = vp_check(vp_url, timeout=15.0)
                    # 把 VelopackCheckResult 转成 UpdateInfo + 缓存一份 "假" manifest 走 7 天宽限
                    # ★2026-06-25 M6 真测修复: url 必须非空! 否则 _v2_force_update_or_readonly 的
                    # has_pkg = bool(url and sha256) 判 False → 误进"无可用更新包→只读"分支, 而不是
                    # "有更新→弹下载框"。这里塞 vp_url (Velopack 根, worker 据它 vp_download), 让
                    # has_pkg=True 走正确的更新路径。worker.is_velopack=True 时不用这个 url 下 ZIP,
                    # 而是 vp_download 拉 nupkg, 但 has_pkg 闸需要它非空。
                    fake_manifest = {
                        "latest_version": result.latest_version,
                        "url": vp_url,  # 非空: 让 has_pkg 闸通过 (Velopack 路径实际走 vp_download)
                        "sha256": result.preferred_asset.sha256 if result.preferred_asset else "vp",
                        "min_supported_version": "",
                        "notes": "",
                    }
                    _save_manifest_cache(self._db, fake_manifest)
                    # ★★★2026-06-25 无限循环根治: Velopack 装的版本必须以 Velopack 自己的
                    # sq.version (result.current_version) 为准, **绝不能**用编译进代码的
                    # __version__ (self._current)。两者一旦因任何打包/构建问题不一致 (例如某次发版
                    # dist 的 __version__ 与 packVersion 对不上), 用 __version__ 就会出现
                    # "sq.version 已是最新 2.1.17 但 __version__ 仍 2.1.16 → 永远判定有新版 →
                    # 无限弹必须更新" 的死循环 (owner 2026-06-25 真测复现)。改用 sq.version 作为
                    # 唯一权威当前版本, 让版本来源统一到 Velopack, 对构建不一致天然免疫。
                    vp_current = result.current_version or self._current
                    info = check_for_update(fake_manifest, vp_current)
                    self.checkFinished.emit(info)
                    return
                except NotVelopackInstalled:
                    pass  # 跑老路径 (不应发生因为已经 is_velopack_installed() 了, 但防御)
                except Exception as vp_err:  # noqa: BLE001 — Velopack 检查失败, 走宽限期分支
                    net_msg = f"Velopack check failed: {vp_err}"
                    # 跳到下面缓存兜底
                    return self._handle_cache_fallback(net_msg)
        except Exception:
            # velopack_bridge 模块都加载失败 → 退回老路径
            pass

        # 老路径: 在线取最新 manifest (Inno Setup 用户 / 源码运行)。
        try:
            manifest = fetch_manifest(self._url, verify_tls=self._verify_tls)
            _save_manifest_cache(self._db, manifest)
            info = check_for_update(manifest, self._current)
            self.checkFinished.emit(info)
            return
        except Exception as net_err:  # noqa: BLE001 — 网络/服务器问题, 走宽限期分支
            net_msg = str(net_err)

        self._handle_cache_fallback(net_msg)

    def _effective_current_version(self) -> str:
        try:
            from .velopack_bridge import is_velopack_installed, velopack_current_version

            if is_velopack_installed():
                return velopack_current_version() or self._current
        except Exception:  # noqa: BLE001 - cache fallback must remain best-effort
            pass
        return self._current

    def _handle_cache_fallback(self, net_msg: str) -> None:
        """共用的缓存兜底分支: 在线失败 → 看缓存 → 走 7 天宽限期或 emit checkFailed."""
        self.checkUnavailable.emit("update_check_unavailable")
        # ★第二步: 在线拿不到, 看缓存。
        cached_manifest, cached_ts = _load_manifest_cache(self._db)
        if cached_manifest is not None and cached_ts > 0:
            current_version = self._effective_current_version()
            # 对抗 review M5: cached_ts > now(时钟向前漂)→ age 负数 → 永远不过期。
            # 视为「时间不可信」, 取 |age| 后续走宽限期判定; 真未来戳照样会被 >7天 触发过期。
            age = abs(time.time() - cached_ts)
            if age <= self._grace:
                # 宽限期内: 用缓存的 manifest 当结果, 用户照常工作。
                info = check_for_update(cached_manifest, current_version)
                self.checkFinished.emit(info)
                return
            # 宽限期已过: 强制只读 + 单独标志让 UI 弹「请联网」。
            info = check_for_update(cached_manifest, current_version)
            expired = UpdateInfo(
                available=info.available,
                current_version=info.current_version,
                latest_version=info.latest_version,
                url=info.url,
                sha256=info.sha256,
                notes=info.notes,
                min_supported_version=info.min_supported_version,
                supported=False,  # 宽限期过 = 强制只读
                offline_grace_expired=True,
            )
            self.checkFinished.emit(expired)
            return

        # ★第三步: 无缓存 + 取不到 → 老行为, 静默失败(首次安装离线启动绝不无故锁人)。
        self.checkFailed.emit(net_msg)


class UpdateDownloadWorker(QObject):
    """一键更新: 后台下载更新包 → 校验 → 解压 → 起换码助手; 进度/结果用信号回 UI 线程。

    ★2026-06-24 Velopack 迁移: 双轨发射 ``finished``:
    - Velopack 装的: payload = nupkg 路径 (UI 调 vp_apply_and_restart 来应用)
    - Inno Setup 老安装: payload = staging 目录 (UI 调 stage_and_relaunch + os._exit 来应用)

    ``self.is_velopack`` 属性让 UI 区分两种 payload (主要用法见 main_window.py on_finished).
    """

    progress = pyqtSignal(int, int)  # done, total(bytes)
    finished = pyqtSignal(str)  # nupkg path (Velopack) 或 staging dir (Inno Setup)
    failed = pyqtSignal(object)

    def __init__(self, info, parent=None, *, verify_tls: bool = True):
        super().__init__(parent)
        self._info = info
        self._verify_tls = verify_tls
        self.is_velopack = False  # UI 读它分辨 finished payload 类型

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        # ★Velopack 装的 → 走 vp_download, finished payload 是 nupkg 路径
        try:
            from .velopack_bridge import (
                NotVelopackInstalled,
                is_velopack_installed,
                vp_download,
            )

            if is_velopack_installed():
                self.is_velopack = True
                try:
                    # ★2026-06-25 M6 真测修复: UpdateCheckService._safe_check 现在把 fake_manifest.url
                    # 塞成 vp_url (Velopack 根, 形如 .../costflow/velopack), worker 直接用它, 不再 rsplit
                    # (老代码 rsplit 会把 /velopack 截掉变 /costflow → vp_download 404)。
                    url = getattr(self._info, "url", "") or ""
                    if not url or not url.rstrip("/").endswith("velopack"):
                        # info.url 不是 velopack 根 (老缓存 / 异常) → 从 DEFAULT 推 velopack 根
                        url = DEFAULT_MANIFEST_URL.rsplit("/", 1)[0] + "/velopack"
                    # ★2026-06-25 owner 报障"进度条不变": vpk download 1.2.0 不输出结构化进度,
                    # 没法报百分比。emit progress(0, 0) (total=0) 让 UI 进度框切"不确定模式"(转圈),
                    # 让用户看到"在动"而不是误以为卡死在 0%。下载是阻塞的, 完成后 emit finished。
                    self.progress.emit(0, 0)
                    nupkg = vp_download(url)
                    self.finished.emit(nupkg)
                    return
                except NotVelopackInstalled:
                    self.is_velopack = False  # 退老路径
                except Exception as vp_err:  # noqa: BLE001
                    self.failed.emit(
                        _update_failure_payload(
                            vp_err,
                            context="update_checker.velopack_download",
                            reason_code="velopack_download_failed",
                        )
                    )
                    return
        except Exception:
            pass  # velopack_bridge 加载失败 → 老路径

        # 老路径: Inno Setup 用户走 download_and_apply (launch=False) + stage_and_relaunch
        try:
            from .update_apply import download_and_apply

            staging = download_and_apply(
                self._info,
                on_progress=lambda d, t: self.progress.emit(int(d), int(t)),
                verify_tls=self._verify_tls,
                launch=False,
            )
            self.finished.emit(staging)
        except Exception as e:  # noqa: BLE001 — 失败回 UI 提示, 不退出
            self.failed.emit(
                _update_failure_payload(
                    e,
                    context="update_checker.legacy_download",
                )
            )


__all__ = [
    "UpdateCheckService",
    "UpdateDownloadWorker",
    "resolve_manifest_url",
    "DEFAULT_MANIFEST_URL",
    "OFFLINE_GRACE_SECONDS",
]
