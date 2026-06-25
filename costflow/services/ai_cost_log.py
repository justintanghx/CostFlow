"""AI 造价分析诊断日志(owner 真机报障·2026-06-26)。

owner 真机报「识别空结果 / 未找到流程数据」时, 软件**没有任何 AI 日志**可查 —— analyze_one
把异常吞成 error dict、worker 也只 emit failed, 唯一线索是 ``print()`` 而打包(windowed)版的
stdout 无处可去。本模块把 AI 造价分析每一步**落地成可查日志**, 写到 ``logs/ai_cost.log``:

  * 单条/批量分析开始(record_id / 找到记录否 / 附件类型 / 流程金额)。
  * 每次视觉/对话**原始回复**(截断到 N 字, 看模型到底返了什么——空? 截断? 非 JSON?)。
  * 段一/段二解析结果计数 + 最终 error / 空原因。
  * 「未找到该行对应的流程数据」时记 record_id / 记录数 / 是否在集合内 / 视角 —— 用于定位
    runtime 取数 bug(数据层已证记录可加载, 故 None 必是运行态)。

铁律: **绝不抛**(诊断日志失败不能连累功能); 每条一行 JSON, 便于 owner 直接发回排查。
"""

from __future__ import annotations

import json
import os
from datetime import datetime

_MAX_REPLY = 4000  # 单条回复截断长度(模型可能返很长; 截断够看结构)


def _log_path() -> str:
    try:
        from ..paths import logs_dir

        return os.path.join(logs_dir(), "ai_cost.log")
    except Exception:  # noqa: BLE001 — 路径取不到 → 退当前目录 logs
        d = os.path.join(os.getcwd(), "logs")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, "ai_cost.log")


def log_ai(event: str, **fields) -> None:
    """追加一行 JSON 到 ai_cost.log。``event`` = 事件名; ``fields`` = 任意诊断字段。永不抛。"""
    try:
        rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "event": str(event)}
        for k, v in (fields or {}).items():
            if isinstance(v, str) and len(v) > _MAX_REPLY:
                rec[k] = v[:_MAX_REPLY] + f"…(截断, 共{len(v)}字)"
            else:
                rec[k] = v
        line = json.dumps(rec, ensure_ascii=False)
        with open(_log_path(), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:  # noqa: BLE001 — 诊断日志永不连累功能
        pass


def wrap_logged(fn, kind: str):
    """把注入的 vision_fn/chat_fn 包一层: 记录每次调用的**原始回复**(空/截断/非JSON 一目了然)。

    ``kind`` = "vision" | "chat"。回复原样返回(不改行为); 抛出的异常**原样抛**(让上层照常处理),
    但先记一条 ``ai_call_error``(真因可见)。``fn`` 为 None → 原样返回 None。
    """
    if fn is None:
        return None

    def _inner(*args, **kwargs):
        try:
            reply = fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 — 记真因后原样抛(不改异常语义)
            log_ai("ai_call_error", kind=kind, error=f"{type(e).__name__}: {e}")
            raise
        try:
            text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        except Exception:  # noqa: BLE001
            text = str(reply)
        log_ai("ai_call_reply", kind=kind, reply_len=len(text or ""), reply=text or "")
        return reply

    return _inner
