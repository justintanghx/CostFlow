"""「AI 分析此流程造价」后台 worker(owner 大改造III, P4·2026-06-25)。

两段式云端造价分析(读附件 → 视觉/对话 → 配码)是**慢调用**(网关往返 + 模型推理), 放
``QThread`` 里跑, 别阻塞 UI。本 worker 只搬运 ``ai_cost_analysis.analyze_one`` 这个**纯逻辑**
慢调用(注入 ``vision_fn``/``chat_fn``, 不碰 Qt/DB), 完成发 ``done``、异常发 ``failed``。

设计同 ``translate_worker.TranslationWorker``: 控制器在主线程造 worker、连 ``done``/``failed``
槽、``start()``; ``done`` 槽里弹确认窗。worker 内**绝不碰 Qt 控件 / DB session**。
"""

from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal


class AICostAnalysisWorker(QThread):
    """后台跑 ``analyze_one(payload, index, flow_amount, vision_fn, chat_fn)``。

    * ``done(dict)``  —— 分析结果(``analyze_one`` 的返回, 可能含 ``error`` 键)。
    * ``failed(str)`` —— worker 自身异常(analyze_one 已尽量不抛, 这里兜底)。
    """

    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, payload, index, flow_amount=0.0, *, vision_fn=None, chat_fn=None, parent=None):
        super().__init__(parent)
        self._payload = payload
        self._index = index
        self._flow_amount = flow_amount
        self._vision_fn = vision_fn
        self._chat_fn = chat_fn

    def run(self) -> None:
        try:
            from costflow.services.ai_cost_analysis import analyze_one

            result = analyze_one(
                self._payload,
                self._index,
                self._flow_amount,
                vision_fn=self._vision_fn,
                chat_fn=self._chat_fn,
            )
            self.done.emit(result if isinstance(result, dict) else {"error": "分析返回异常"})
        except Exception as e:  # noqa: BLE001 — analyze_one 已尽量不抛, 这里仍兜底
            import traceback

            traceback.print_exc()
            self.failed.emit(str(e))
