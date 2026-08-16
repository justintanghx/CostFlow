"""Cell translation worker (runs the network call with a hard timeout)."""

from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal

from costflow.text_utils import clean_text


class TranslationWorker(QThread):
    finished_ok = pyqtSignal(str, str, int)
    failed = pyqtSignal(object)

    def __init__(self, items, db=None, *, timeout_seconds=15, parent=None):
        super().__init__(parent)
        self.items = list(items or [])
        self.db = db
        self.timeout_seconds = max(1, int(timeout_seconds or 15))
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()

    def run(self):
        import concurrent.futures

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(self._translate_impl)
        try:
            translated, source_text = future.result(timeout=self.timeout_seconds)
            if self._cancelled or self.isInterruptionRequested():
                return
            self.finished_ok.emit(translated, source_text, len(self.items))
        except concurrent.futures.TimeoutError:
            self._cancelled = True
            future.cancel()
            self.failed.emit(
                {
                    "reason_code": "timeout",
                    "error": TimeoutError("translation request timed out"),
                    "timeout_seconds": self.timeout_seconds,
                }
            )
        except BaseException as e:
            try:
                from costflow.services.translate import TranslationUnavailable
            except Exception:
                TranslationUnavailable = RuntimeError
            if not isinstance(e, TranslationUnavailable):
                import traceback

                traceback.print_exc()
            reason_code = "cancelled" if self._cancelled else "unexpected"
            if isinstance(e, TranslationUnavailable):
                reason_code = "unavailable"
            self.failed.emit({"reason_code": reason_code, "error": e})
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def _translate_impl(self):
        from costflow.services.translate import translate_text as _ts_translate

        items = [
            (row, label, clean_text(text)) for row, label, text in self.items if clean_text(text)
        ]
        if len(items) == 1:
            text = items[0][2]
        else:
            text = "\n\n".join(
                f"[{idx}] 第{row}行 / {label}\n{text}"
                for idx, (row, label, text) in enumerate(items, 1)
            )
        if self._cancelled or self.isInterruptionRequested():
            raise RuntimeError("translation cancelled")
        # Keep 【原因】/【明细】/【归属】 in one request so network latency does
        # not multiply across segments, and the model sees the full context.
        result = _ts_translate(text, db=self.db, src="auto", dst="zh", timeout=self.timeout_seconds)
        translated = result.text
        return translated, text
