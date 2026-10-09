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
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class UpdateInfo:
    """一次更新检查的结论(供 UI 决定是否提示「发现新版, 一键更新」/ 是否进入只读)。"""

    available: bool
    current_version: str
    latest_version: str
    url: str = ""
    sha256: str = ""
    notes: str = ""
    #: manifest 里可选的显式最低版(留作 override, 通常不设)。
    min_supported_version: str = ""
    #: False = 本机版本低于最新版 → 客户端进入只读 + 强制更新。
    #: owner 2026-06-23: 只要低于最新版就是旧版, 只能查看不能编辑。
    supported: bool = True
    #: True = 离线宽限期(7天)已过期, UI 用单独弹窗提示重新联网。
    offline_grace_expired: bool = False


def parse_version(v: str) -> tuple[int, ...]:
    """把 ``'2.10.3'`` → ``(2, 10, 3)`` 供**数值**比较(避免字符串 '2.10' < '2.9' 的坑)。

    SemVer 处理(对抗 review 钉死): ``-rc1`` / ``+build123`` 等后缀**整段丢弃**, 不并入版本号。
    否则 ``parse_version('2.1.8-rc1') == (2,1,8,1) > (2,1,8)`` → 稳定版被误判为旧版被锁只读!
    丢弃后等价于把 pre-release / build 看作和稳定版"同版", 偏保守: 不会误锁人。

    非数字段计 0; 末尾不补零(对齐在 ``is_newer`` 里做)。空 → ``(0,)``。"""
    s = str(v or "").strip()
    # 丢弃 pre-release 与 build 元数据(SemVer): "2.1.8-rc1+sha" → "2.1.8"
    for sep in ("-", "+"):
        idx = s.find(sep)
        if idx >= 0:
            s = s[:idx]
    nums: list[int] = []
    for part in s.split("."):
        m = re.search(r"\d+", part)  # 段内任意位置数字: 'v2' → 2
        nums.append(int(m.group()) if m else 0)
    return tuple(nums) or (0,)


def is_newer(candidate: str, current: str) -> bool:
    """``candidate`` 是否**严格新于** ``current``(按数值段比较, 短的补零对齐: 2.1 == 2.1.0)。"""
    a, b = parse_version(candidate), parse_version(current)
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return a > b


def is_supported(current: str, min_supported: str) -> bool:
    """本机版本是否**达到**服务器要求的最低可编辑版本(``current >= min_supported``)。

    ``min_supported`` 为空 → 不强制(True): 没设最低版前绝不把任何人锁成只读。"""
    floor = str(min_supported or "").strip()
    if not floor:
        return True
    return not is_newer(floor, current)  # current >= floor ⇔ floor 不严格新于 current


def check_for_update(manifest: Mapping[str, object], current_version: str) -> UpdateInfo:
    """对比服务器 ``manifest`` 与当前版本, 给出是否有更新 + 下载信息 + 是否仍受支持(可编辑)。

    ★owner 2026-06-23 规则: 只要本机版本**低于** ``latest_version`` 就是旧版 → ``supported=False``
    → 客户端进入只读 + 强制更新(治三大漏洞: 旧版可编辑致数据错乱 / 旧版不提醒更新 / 跳级更新没机制)。
    ``min_supported_version`` 仍保留作可选 override(通常不设, 设了则取「更严」即 AND 组合)。

    ``manifest`` 缺 ``latest_version`` / 解析不出 → 安全降级为「无更新 + 不锁只读」(绝不无故拦人)。"""
    m = manifest or {}
    latest = str(m.get("latest_version") or "").strip()
    floor = str(m.get("min_supported_version") or "").strip()

    # ★对抗 review M3: 非空但解析不出数字的 latest("latest"/"stable"/"main") = 配置坏掉,
    # 退回「无更新+不锁」, 而非按 (0,) 当成最老版静默放行(那会让真正的新版永远检测不到)。
    if latest and parse_version(latest) == (0,):
        latest = ""

    # ★对抗 review M2: floor > latest(typo)会让最新版用户也被锁 + 没新版可下 = 死锁。
    # 视为 manifest 错配, 静默忽略 floor 保留 latest 检测路径。
    if latest and floor and is_newer(floor, latest):
        floor = ""

    # ★owner 规则: 低于最新版 = 不受支持(只读 + 强制更新); 拿不到 latest → 不锁(安全降级)。
    # min_supported_version 可作额外 override(两者 AND, 取更严)。
    supported_by_latest = (not is_newer(latest, current_version)) if latest else True
    supported_by_floor = is_supported(current_version, floor)
    supported = supported_by_latest and supported_by_floor

    if not latest:
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version=current_version,
            min_supported_version=floor,
            supported=supported,
        )
    return UpdateInfo(
        available=is_newer(latest, current_version),
        current_version=current_version,
        latest_version=latest,
        url=str(m.get("url") or ""),
        sha256=str(m.get("sha256") or "").strip().lower(),
        notes=str(m.get("notes") or ""),
        min_supported_version=floor,
        supported=supported,
    )


def fetch_manifest(url: str, *, timeout: float = 6.0, verify_tls: bool = True) -> dict:
    """GET 服务器上的 ``manifest.json``(托管在 COS, 有效证书故默认校验 TLS)。

    薄网络层, 失败抛异常由调用方吞掉(降级为「无更新/不锁只读」)。``url`` 为空 → 抛 ValueError。
    httpx 延迟导入: 没装也不拖累纯逻辑离线单测。"""
    u = str(url or "").strip()
    if not u:
        raise ValueError("manifest url 为空")
    import time

    import httpx

    # ★防陈旧(owner 报障 2026-06-23: 旧版机器拿到陈旧 manifest 永远检测不到新版 = 严重漏洞)。manifest
    # 必须每次取**最新**。公司/受管控网络的缓存代理会对无 Cache-Control 的响应按 Last-Modified 启发式缓存
    # → 用户拿到旧 latest。强制绕缓存: ①一次性 query 参数(让按 URL 缓存的代理 miss)②no-cache 请求头(让
    # 合规缓存回源)。服务器侧也已给 manifest 对象设 Cache-Control:no-cache 兜底, 两头都堵。
    bust = ("&" if "?" in u else "?") + "_t=" + str(int(time.time()))
    no_cache = {"Cache-Control": "no-cache, no-store, max-age=0", "Pragma": "no-cache"}
    with httpx.Client(timeout=timeout, verify=verify_tls) as client:
        resp = client.get(u + bust, headers=no_cache)
        resp.raise_for_status()
        data = resp.json()
    return data if isinstance(data, dict) else {}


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
