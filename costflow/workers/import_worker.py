"""External data-source import worker."""

from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal


class DataSourceImportWorker(QThread):
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        mode,
        value,
        db,
        *,
        import_adapter=None,
        source_key="scope.dynamic_cost",
        app_id="",
        app_secret="",
        valid_cost_codes=None,
        parent=None,
    ):
        super().__init__(parent)
        self.mode = mode
        self.value = value
        self.db = db
        self.import_adapter = import_adapter
        self.source_key = source_key
        self.app_id = app_id
        self.app_secret = app_secret
        self.valid_cost_codes = set(valid_cost_codes or ())

    def run(self):
        try:
            from costflow.services.data_sources import (
                import_external_cost_file,
                import_external_cost_from_feishu,
                prepare_external_cost_import,
                read_external_cost_feishu_rows,
                read_external_cost_file_rows,
            )
            if self.import_adapter is not None:
                if self.mode == "file":
                    raw_rows = read_external_cost_file_rows(self.value)
                elif self.mode == "feishu":
                    raw_rows = read_external_cost_feishu_rows(
                        self.value,
                        app_id=self.app_id,
                        app_secret=self.app_secret,
                    )
                else:
                    raise RuntimeError(f"unknown data-source import mode: {self.mode}")
                prepared = prepare_external_cost_import(
                    raw_rows,
                    source_key=self.source_key,
                    valid_cost_codes=self.valid_cost_codes,
                )
                report = prepared.report
                if report.errors:
                    self.failed.emit("\n".join(report.errors[:20]))
                    return
                self.import_adapter.import_rows(
                    source_key=self.source_key,
                    source_detail=self.value,
                    source_columns=list(report.source_columns),
                    matched_columns=dict(report.matched_columns),
                    rows=list(prepared.cleaned_rows),
                    rows_skipped=report.rows_skipped,
                )
            elif self.mode == "file":
                report = import_external_cost_file(
                    self.value,
                    self.db,
                    source_key=self.source_key,
                    valid_cost_codes=self.valid_cost_codes,
                )
            elif self.mode == "feishu":
                report = import_external_cost_from_feishu(
                    self.value,
                    self.db,
                    source_key=self.source_key,
                    app_id=self.app_id,
                    app_secret=self.app_secret,
                    valid_cost_codes=self.valid_cost_codes,
                )
            else:
                raise RuntimeError(f"未知数据源导入模式: {self.mode}")
            if report.errors:
                self.failed.emit("\n".join(report.errors[:20]))
                return
            self.finished_ok.emit(report)
        except BaseException as e:
            import traceback
            traceback.print_exc()
            self.failed.emit(str(e))
