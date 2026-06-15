"""Phase 6 自动更新 —— 比对版本 / 解析清单 / 校验下载(纯逻辑, 不碰 UI、不发网络, 可离线单测)。

# 大白话
软件起来后后台问一下服务器「有没有新版本」(读一个 ``manifest.json``)。有就提示用户「发现新版 vX.Y,
是否更新」, 一键则下载更新包(zip)→ 校验 sha256(防下错/下坏/被换)→ 交给小助手替换**安装目录的代码**
并重启, **绝不碰用户数据**(数据在 ``%APPDATA%\\CostFlow``, 与安装目录物理分家)。

# 边界
本文件只放**能离线测的纯逻辑**: 版本比较 / 清单解析 / sha256 校验。真正的「下载、解压、换码、重启」
有副作用(网络/文件系统/进程), 由调用方(打包后的更新器入口)在此之上编排; 那部分要等真实发布
(服务器 COS 托管 manifest + 真 PyInstaller 构建)才能端到端验证。

# manifest.json 形态(托管在自建服务器对象存储 COS-lite)
``{"latest_version": "2.1.0", "url": "https://.../CostFlow-2.1.0.zip", "sha256": "abc…", "notes": "修了…"}``
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class UpdateInfo:
    """一次更新检查的结论(供 UI 决定是否提示「发现新版, 一键更新」)。"""

    available: bool
    current_version: str
    latest_version: str
    url: str = ""
    sha256: str = ""
    notes: str = ""


def parse_version(v: str) -> tuple[int, ...]:
    """把 ``'2.10.3'`` → ``(2, 10, 3)`` 供**数值**比较(避免字符串 '2.10' < '2.9' 的坑)。

    非数字段计 0; 末尾不补零(对齐在 ``is_newer`` 里做)。空 → ``(0,)``。"""
    nums: list[int] = []
    for part in re.split(r"[.\-+]", str(v or "").strip()):
        m = re.search(r"\d+", part)  # 段内任意位置的数字: 'v2'→2, 'beta1'→1
        nums.append(int(m.group()) if m else 0)
    return tuple(nums) or (0,)


def is_newer(candidate: str, current: str) -> bool:
    """``candidate`` 是否**严格新于** ``current``(按数值段比较, 短的补零对齐: 2.1 == 2.1.0)。"""
    a, b = parse_version(candidate), parse_version(current)
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return a > b


def check_for_update(manifest: Mapping[str, object], current_version: str) -> UpdateInfo:
    """对比服务器 ``manifest`` 与当前版本, 给出是否有更新 + 下载信息。

    ``manifest`` 缺 ``latest_version`` / 解析不出 → 安全降级为「无更新」(绝不误报让用户瞎下载)。"""
    latest = str((manifest or {}).get("latest_version") or "").strip()
    if not latest:
        return UpdateInfo(False, current_version, current_version)
    return UpdateInfo(
        available=is_newer(latest, current_version),
        current_version=current_version,
        latest_version=latest,
        url=str((manifest or {}).get("url") or ""),
        sha256=str((manifest or {}).get("sha256") or "").strip().lower(),
        notes=str((manifest or {}).get("notes") or ""),
    )


def sha256_file(path: str, *, chunk: int = 1 << 20) -> str:
    """流式算文件 sha256(大更新包不一次性读进内存)。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def verify_download(path: str, expected_sha256: str) -> bool:
    """下载包 sha256 是否匹配清单(防下错 / 下坏 / 被篡改)。

    **指纹必须存在且匹配才算过** —— ``expected`` 为空 → ``False``(宁可不更新也不装来路不明的包);
    文件读不到 → ``False``。"""
    expected = str(expected_sha256 or "").strip().lower()
    if not expected:
        return False
    try:
        return sha256_file(path) == expected
    except OSError:
        return False
