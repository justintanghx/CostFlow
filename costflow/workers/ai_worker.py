"""AI row-analysis worker."""

from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal


class AIAnalyzeWorker(QThread):
    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(
        self,
        provider_config,
        row_payloads,
        options_config,
        cost_code_reference="",
        project_reference="",
        parent=None,
    ):
        super().__init__(parent)
        self.provider_config = dict(provider_config or {})
        self.row_payloads = list(row_payloads or [])
        self.options_config = dict(options_config or {})
        self.cost_code_reference = cost_code_reference or ""
        self.project_reference = project_reference or ""
        self._abort = False

    def request_abort(self):
        self._abort = True

    def run(self):
        try:
            from costflow.services.ai import (
                AIAnalysisOptions,
                analyze_row_text,
                build_provider,
                parse_analysis_response,
            )

            options = AIAnalysisOptions(
                tasks=list(self.options_config.get("tasks") or []),
                preset=str(self.options_config.get("preset") or "quick_check"),
                batch_enabled=bool(self.options_config.get("batch_enabled")),
                batch_mode=str(self.options_config.get("batch_mode") or "auto"),
                include_attachments=bool(self.options_config.get("include_attachments")),
                max_rows=int(self.options_config.get("max_rows") or 200),
            )
            provider = build_provider(
                str(self.provider_config.get("provider") or "openai"),
                model=str(self.provider_config.get("model") or "") or None,
                base_url=str(self.provider_config.get("base_url") or "") or None,
            )
            if provider is None:
                raise RuntimeError("AI Provider 未配置或 API Key 不可用。")

            total = len(self.row_payloads)
            results = []
            for i, payload in enumerate(self.row_payloads, 1):
                if self._abort:
                    self.failed.emit("用户取消")
                    return
                self.progress.emit(i - 1, total, f"正在分析 {i}/{total}")
                try:
                    raw = analyze_row_text(
                        provider,
                        payload,
                        cost_code_reference=self.cost_code_reference,
                        project_reference=self.project_reference,
                        options=options,
                    )
                    result = parse_analysis_response(raw, payload)
                    result["ok"] = True
                    results.append(result)
                except Exception as row_error:
                    results.append(
                        {
                            "ok": False,
                            "row_id": str(payload.get("row_id", "")),
                            "record_key": str(payload.get("record_key", "")),
                            "analysis": "",
                            "suggestions": [],
                            "error": str(row_error),
                        }
                    )
                self.progress.emit(i, total, f"已完成 {i}/{total}")
            self.finished_ok.emit(results)
        except Exception as e:
            import traceback

            traceback.print_exc()
            self.failed.emit(str(e))
