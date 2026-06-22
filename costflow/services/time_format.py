"""全软件统一时间口径(owner 2026-06-23, bug D3)。

云端(自建 Supabase / Postgres)按 **UTC** 存时间; 软件一律按 **北京时间(UTC+8)** 显示, 且
**不受本机时区影响**(用显式 +8 偏移, 不用 ``datetime.fromtimestamp``/``time.localtime`` 那种跟随
本机时区的写法——否则不同机器显示不一致、海外机器显示成「美国时间」)。

``beijing_str`` 同时吃 epoch 秒(int/float/纯数字串)与 ISO 串(可带 Z / 时区偏移); 一律视为/换算成
UTC 后 +8 显示。解析不出 → 原样返回(绝不崩 UI)。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

_BJ_OFFSET = timedelta(hours=8)


def _to_utc_naive(value) -> "datetime | None":
    """把输入解析成 **UTC 的 naive datetime**; 解析不出返回 None。

    顺序: 先按 epoch 秒(UTC); 失败再按 ISO 串(带时区→换算成 UTC; 无时区→视为 UTC)。"""
    if value is None or value == "":
        return None
    # epoch 秒(UTC) —— 纯数字 / 数字串(用 tz-aware UTC, 不用已弃用的 utcfromtimestamp)
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OSError):
        pass
    s = str(value).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        # 退一步: 截 "YYYY-MM-DDTHH:MM:SS" 前 19 位再试(吞掉毫秒/杂尾)。
        try:
            dt = datetime.fromisoformat(s[:19])
        except ValueError:
            return None
    if dt.tzinfo is not None:  # 带时区 → 归一到 UTC naive
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def beijing_str(value, *, with_seconds: bool = True) -> str:
    """任意时间戳(epoch 秒 / ISO 串, 视为 UTC)→ 北京时间(UTC+8)字符串。解析不出原样返回。"""
    dt = _to_utc_naive(value)
    if dt is None:
        return str(value or "")
    bj = dt + _BJ_OFFSET
    return bj.strftime("%Y-%m-%d %H:%M:%S" if with_seconds else "%Y-%m-%d %H:%M")
