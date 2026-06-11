"""识别复核(大改造III F-M1④, req#8) —— 低置信 识别Cost Code/收款单位 交本地模型二次复核。

owner req#8: 软件识别不准/识别不出的行, 让本地大脑(Phi-4-mm)二次复核给修改建议。复用
``services.ai`` 现成积木 ``analyze_row(provider, row_payload) -> List[Suggestion]``(吃任意 provider,
故 cloud / 本地 Ollama 都能用)。本模块只做**纯逻辑**: 判哪些行需复核 + 批量调 analyze_row 收建议,
provider 注入便于 mock 单测; 建议的展示与采纳复用控制器既有 ``_v2_apply_ai_suggestions``。

铁律: 模型只给「建议」(改成什么 + 理由 + 置信), 是否采纳由 owner 点; 金额等仍以代码/人工为准。
"""

from __future__ import annotations

from typing import Callable, List, Optional, Sequence

# 默认只复核「识别 Cost Code」(req#8 主诉); 可扩 收款单位 等。
DEFAULT_TASKS = ["cost_code_check"]


def needs_review(payload: dict) -> bool:
    """该行是否「低置信」需复核: 识别 Cost Code 为空/缺(软件没识别出) 即算。

    ``payload`` = 控制器 ``_v2_ai_payload_for_record`` 的输出(含 sw_cost_code 识别码)。
    """
    code = str((payload or {}).get("sw_cost_code") or "").strip()
    return not code


def filter_low_confidence(payloads: Sequence[dict]) -> List[dict]:
    return [p for p in (payloads or []) if needs_review(p)]


def collect_suggestions(
    payloads: Sequence[dict],
    provider,
    *,
    cost_code_reference: str = "",
    project_reference: str = "",
    tasks: Optional[Sequence[str]] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> list:
    """逐行调 ``analyze_row`` 收集 Suggestion(展平)。单行模型失败跳过不中断(降级)。

    ``provider`` 走 ``provider.analyze(messages)``(本地=local_ai.build_local_provider)。
    ``on_progress(done, total)`` 可选(后台 worker 报进度用)。
    """
    from costflow.services.ai import AIAnalysisOptions, analyze_row

    opts = AIAnalysisOptions(tasks=list(tasks or DEFAULT_TASKS))
    out: list = []
    items = list(payloads or [])
    total = len(items)
    for i, payload in enumerate(items):
        try:
            out.extend(
                analyze_row(
                    provider,
                    payload,
                    cost_code_reference=cost_code_reference,
                    project_reference=project_reference,
                    options=opts,
                )
            )
        except Exception:  # noqa: BLE001 — 单行模型/网络异常跳过, 复核尽量多收
            pass
        if on_progress is not None:
            try:
                on_progress(i + 1, total)
            except Exception:  # noqa: BLE001
                pass
    return out
