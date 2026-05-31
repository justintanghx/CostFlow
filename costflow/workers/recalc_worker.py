"""Workbook recalculation worker.

Extracted verbatim from ``CostFlow.py``. Serializes on the shared
``EXCEL_WRITE_LOCK`` so it never races other Excel-writing workers.
"""

from PyQt6.QtCore import QThread, pyqtSignal

from costflow.locks import EXCEL_WRITE_LOCK


class WorkbookRecalculateWorker(QThread):
    succeeded = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        lock_acquired = False
        app = None
        wb = None
        try:
            lock_acquired = EXCEL_WRITE_LOCK.acquire(timeout=600)
            if not lock_acquired:
                raise RuntimeError("等待 Excel 写入锁超时，请稍后重试。")
            import xlwings as xw  # type: ignore[import-not-found]

            app = xw.App(visible=False, add_book=False)
            app.display_alerts = False
            app.screen_updating = False
            try:
                app.api.DisplayAlerts = False
                app.api.EnableEvents = False
                app.api.AskToUpdateLinks = False
                app.api.AutomationSecurity = 1
                app.api.Interactive = False
            except Exception:
                pass
            wb = app.books.open(self.path, update_links=False, read_only=False)
            for sh in wb.sheets:
                try:
                    sh.api.Visible = -1
                    sh.api.Rows.Hidden = False
                    sh.api.Columns.Hidden = False
                except Exception:
                    pass
            try:
                wb.api.Application.CalculateFullRebuild()
            except Exception:
                wb.api.Application.Calculate()
            try:
                wb.api.Application.CalculateUntilAsyncQueriesDone()
            except Exception:
                pass
            wb.api.Application.DisplayAlerts = False
            wb.api.Save()
            wb.api.Saved = True
            wb.api.Close(SaveChanges=False)
            wb = None
            self.succeeded.emit(self.path)
        except Exception as e:
            self.failed.emit(str(e))
        finally:
            if wb:
                try:
                    wb.api.Saved = True
                    wb.api.Close(SaveChanges=False)
                except Exception:
                    pass
            if app:
                try:
                    app.api.Interactive = True
                    app.quit()
                except Exception:
                    try:
                        app.kill()
                    except Exception:
                        pass
            if lock_acquired:
                EXCEL_WRITE_LOCK.release()
