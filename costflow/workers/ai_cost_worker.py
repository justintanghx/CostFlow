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
    * ``failed(object)`` —— worker 自身异常对象；UI 边界负责安全本地化。
    """

    done = pyqtSignal(dict)
    failed = pyqtSignal(object)

    def __init__(
        self,
        payload,
        index,
        flow_amount=0.0,
        *,
        index_provider=None,
        vision_fn=None,
        chat_fn=None,
        parent=None,
    ):
        super().__init__(parent)
        self._payload = payload
        self._index = index
        self._index_provider = index_provider
        self.resolved_index = index
        self._flow_amount = flow_amount
        self._vision_fn = vision_fn
        self._chat_fn = chat_fn

    def run(self) -> None:
        try:
            from costflow.services.ai_cost_analysis import analyze_one

            index = self._index_provider() if self._index_provider is not None else self._index
            self.resolved_index = index
            result = analyze_one(
                self._payload,
                index,
                self._flow_amount,
                vision_fn=self._vision_fn,
                chat_fn=self._chat_fn,
            )
            if not isinstance(result, dict):
                raise TypeError("AI cost analysis returned a non-object result")
            self.done.emit(result)
        except Exception as e:  # noqa: BLE001 — analyze_one 已尽量不抛, 这里仍兜底
            import traceback

            traceback.print_exc()
            self.failed.emit(e)


class AICostBatchWorker(QThread):
    """批量「AI 分析流程造价」后台 worker(owner 大改造III, P4.2·2026-06-25)。

    owner 口径: 批量是**逐条**分析(不打包成一次大调用)——每条流程一次两段式 ``analyze_one``,
    完成即发 ``one_done(record_id, result)``(控制器主线程落 pending 表); 全部跑完发
    ``finished_all(completed, total, quota_stopped)``。

    ★429 停在已完成(owner 钉死): ``analyze_one`` 对内部异常**只吞不抛**(返回带 error 的 dict),
    所以网关额度用尽的 ``GatewayQuotaError`` 不会冒到这里。本 worker 把注入的 ``vision_fn``/
    ``chat_fn`` 包一层: 捕到 ``GatewayQuotaError`` 时**置 quota 标志再重抛**(让 analyze_one 照常
    吞成 error dict), 本轮结束后检查标志——命中即**停在已完成的部分**(不再继续后续流程), 把
    ``quota_stopped=True`` 报给控制器提示"明日再来"。其它错误(解析空/无明细)按单条 error 计,
    **不**停批(继续后面的流程)。

    worker 内**绝不碰 Qt 控件 / DB session**: 路径解析 / index 构造 / vision_fn·chat_fn 构造都在
    主线程做好后注入; 这里只读文件(``read_attachment_payload`` 纯文件系统) + 调注入的 fn。
    """

    one_done = pyqtSignal(int, dict)  # (record_id, analyze_one 结果)
    progress = pyqtSignal(int, int, str)  # (第几条 1-based, 总数, 流程标签)
    finished_all = pyqtSignal(int, int, bool)  # (已完成数, 总数, 是否因额度提前停)
    failed = pyqtSignal(object)  # worker 自身异常对象(兜底)

    def __init__(
        self,
        jobs,
        index,
        *,
        index_provider=None,
        vision_fn=None,
        chat_fn=None,
        parent=None,
    ):
        """``jobs``: ``[{"record_id", "path", "flow_amount", "label"}, ...]``(主线程已解析好)。"""
        super().__init__(parent)
        self._jobs = list(jobs or [])
        self._index = index
        self._index_provider = index_provider
        self.resolved_index = index
        self._vision_fn = vision_fn
        self._chat_fn = chat_fn
        self._quota_hit = False

    def _wrap_quota(self, fn):
        """包一层注入 fn: 捕 ``GatewayQuotaError`` → 置标志后重抛(analyze_one 会吞成 error dict)。"""
        if fn is None:
            return None
        from costflow.services.cloud_ai import GatewayQuotaError

        def _inner(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except GatewayQuotaError:
                self._quota_hit = True
                raise

        return _inner

    def run(self) -> None:
        from costflow.services.ai_cost_analysis import analyze_one, read_attachment_payload

        completed = 0
        quota_stopped = False
        total = len(self._jobs)
        try:
            index = self._index_provider() if self._index_provider is not None else self._index
            self.resolved_index = index
            for i, job in enumerate(self._jobs):
                self.progress.emit(i + 1, total, str(job.get("label") or ""))
                self._quota_hit = False
                vfn = self._wrap_quota(self._vision_fn)
                cfn = self._wrap_quota(self._chat_fn)
                payload = read_attachment_payload(job.get("path") or "")
                result = analyze_one(
                    payload,
                    index,
                    job.get("flow_amount") or 0.0,
                    vision_fn=vfn,
                    chat_fn=cfn,
                )
                if self._quota_hit:
                    # 本条因额度用尽没跑完 → 不计入已完成、不发 one_done; 停在前面已完成的部分。
                    quota_stopped = True
                    break
                if not isinstance(result, dict):
                    raise TypeError("AI cost batch analysis returned a non-object result")
                self.one_done.emit(int(job.get("record_id") or 0), result)
                completed += 1
            self.finished_all.emit(completed, total, quota_stopped)
        except Exception as e:  # noqa: BLE001 — analyze_one 已尽量不抛, 这里仍兜底
            import traceback

            traceback.print_exc()
            self.failed.emit(e)
