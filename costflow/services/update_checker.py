"""硬化 A4 自动更新检查 —— 启动后台问一下服务器「有没有新版 / 本机还受不受支持」, 全程工作线程。

# 大白话
软件起来后, 在后台(不卡启动)读一次服务器上的 ``manifest.json``: ①有新版就提醒用户更新;
②如果本机版本低于服务器要求的「最低可编辑版本」, 就把软件切成**只读**——除提醒更新外只能看、
不能改(owner 决策)。读不到清单 / 没配地址 → 安静降级, 一切照常(绝不无故把人锁成只读)。

# 边界
本服务只做「读清单 + 给结论」。真正的下载/解压/换码/重启有副作用, 等真实发布(COS 托管清单 +
PyInstaller 构建)才接。清单地址默认空 = 关闭, 由 owner 在服务器那批配好 COS 后填入。
"""

from __future__ import annotations

import os
import threading

from PyQt6.QtCore import QObject, pyqtSignal

from .updater import check_for_update, fetch_manifest

#: 清单地址来源优先级: 环境变量 COSTFLOW_MANIFEST_URL > 设置项 ``update.manifest_url`` > 此默认值。
#: owner 的自建 COS(腾讯云轻量对象存储, 桶 costflow-1443255891 @ ap-shanghai); 烤进默认值 →
#: 所有分发出去的副本开机即自动查 COS 有没有新版(没清单则静默无操作, 有新版才弹一键更新)。
DEFAULT_MANIFEST_URL = "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/manifest.json"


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
    return DEFAULT_MANIFEST_URL


class UpdateCheckService(QObject):
    """后台检查更新 / 受支持状态; 结果用信号回 UI 线程(自动排队, 安全)。"""

    checkFinished = pyqtSignal(object)  # updater.UpdateInfo
    checkFailed = pyqtSignal(str)

    def __init__(
        self, current_version: str, manifest_url: str, parent=None, *, verify_tls: bool = True
    ):
        super().__init__(parent)
        self._current = str(current_version or "0")
        self._url = str(manifest_url or "").strip()
        self._verify_tls = verify_tls

    def check_async(self) -> None:
        """非阻塞触发一次检查; 没配清单地址直接静默不做(不锁只读、不提醒)。"""
        if not self._url:
            return
        threading.Thread(target=self._safe_check, daemon=True).start()

    def _safe_check(self) -> None:
        try:
            manifest = fetch_manifest(self._url, verify_tls=self._verify_tls)
            info = check_for_update(manifest, self._current)
            self.checkFinished.emit(info)
        except Exception as e:  # noqa: BLE001 — 后台尽力而为, 读不到清单不连累 UI
            self.checkFailed.emit(str(e))


class UpdateDownloadWorker(QObject):
    """一键更新: 后台下载更新包 → 校验 → 解压 → 起换码助手; 进度/结果用信号回 UI 线程。

    ``finished`` 带助手脚本路径(成功): UI 收到后应**立即退出程序**让助手换码重启。
    """

    progress = pyqtSignal(int, int)  # done, total(bytes)
    finished = pyqtSignal(str)  # 暂存目录(staging): UI 确认后据此启动隐藏助手并硬退出
    failed = pyqtSignal(str)

    def __init__(self, info, parent=None, *, verify_tls: bool = True):
        super().__init__(parent)
        self._info = info
        self._verify_tls = verify_tls

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            from .update_apply import download_and_apply

            # ★静默更新: 只下载+校验+解压, **不**在此启动助手(launch=False)。返回暂存目录,
            # UI 在用户确认后才启动隐藏助手并硬退出 —— 避免助手在确认框前干等/旧进程不退卡住。
            staging = download_and_apply(
                self._info,
                on_progress=lambda d, t: self.progress.emit(int(d), int(t)),
                verify_tls=self._verify_tls,
                launch=False,
            )
            self.finished.emit(staging)
        except Exception as e:  # noqa: BLE001 — 失败回 UI 提示, 不退出
            self.failed.emit(str(e))


__all__ = [
    "UpdateCheckService",
    "UpdateDownloadWorker",
    "resolve_manifest_url",
    "DEFAULT_MANIFEST_URL",
]
