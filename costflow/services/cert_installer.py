"""自签代码签名 CA 检测 + 安装到用户机信任库.

# 大白话
owner 选了自签证书方案 (替代 ~$300/年 EV 证书). Full Setup 装的时候用 certutil 把
CostFlow Internal CA 装到用户机的 TrustedPublisher + Root 证书库. 装完后所有 Velopack
更新签名验证通过, UAC 显 "Verified publisher: CostFlow Internal CA", 不弹"未知发布者".

本模块两个职责:
1. **检测**: 启动期查 CA 是否已装好 (诊断用, app 自己不强制重装)
2. **诊断状态**: 给 boot.log 写一行 cert_state, 让 owner 远程能看到用户机信任状态

不在 app 内调 certutil 装 CA — 那是 Full Setup 引导器 (Inno Setup) 的事, 需要 admin.
app 启动期只检测, 不修.
"""

from __future__ import annotations

import subprocess

#: CA Subject (Common Name 必须严格等于 scripts/gen_signing_cert.ps1 用的).
#: ★2026-06-25 owner 署名: CA CN 改为 "汤怀鑫·Cost工作室 CA"。注: 本检测仅供 boot.log 诊断(best-effort,
#: 永不抛), 中文 CN 在 certutil 输出里若编码不符只致诊断显"missing", 不影响 CA 实际安装/验签。
CA_SUBJECT_CN = "汤怀鑫·Cost工作室 CA"


def is_ca_in_trusted_publisher() -> bool | None:
    """查 LocalMachine\\TrustedPublisher 里有没有 CostFlow Internal CA.

    返回 True/False (找到/没找到), 或 None (查询失败, e.g., 非 Windows / certutil 不在).
    """
    try:
        result = subprocess.run(
            ["certutil", "-store", "TrustedPublisher"],
            capture_output=True,
            text=True,
            timeout=10,
            encoding="utf-8",
            errors="replace",
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    except Exception:  # noqa: BLE001
        return None
    if result.returncode != 0:
        return None
    return CA_SUBJECT_CN.lower() in (result.stdout or "").lower()


def is_ca_in_root() -> bool | None:
    """查 LocalMachine\\Root 里有没有 CostFlow Internal CA (自签 CA 必须装到 Root 链验证才能通过).

    返回 True/False/None (同 is_ca_in_trusted_publisher)。
    """
    try:
        result = subprocess.run(
            ["certutil", "-store", "Root"],
            capture_output=True,
            text=True,
            timeout=15,
            encoding="utf-8",
            errors="replace",
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    except Exception:  # noqa: BLE001
        return None
    if result.returncode != 0:
        return None
    return CA_SUBJECT_CN.lower() in (result.stdout or "").lower()


def ca_status() -> str:
    """给 boot.log 用的简短诊断字符串. 永不抛.

    返回值示例:
    - "trusted+root"     CA 在 TrustedPublisher 和 Root 都装好了 (理想)
    - "trusted_only"     只在 TrustedPublisher (链验证可能失败)
    - "root_only"        只在 Root (UAC 显未知发布者)
    - "missing"          两个 store 都没找到
    - "(error)"          certutil 调失败 (非 Win / 没权限)
    """
    try:
        tp = is_ca_in_trusted_publisher()
        rt = is_ca_in_root()
        if tp is None or rt is None:
            return "(error)"
        if tp and rt:
            return "trusted+root"
        if tp and not rt:
            return "trusted_only"
        if rt and not tp:
            return "root_only"
        return "missing"
    except Exception:
        return "(error)"


__all__ = [
    "CA_SUBJECT_CN",
    "is_ca_in_trusted_publisher",
    "is_ca_in_root",
    "ca_status",
]
