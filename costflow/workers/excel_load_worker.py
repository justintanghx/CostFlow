"""Legacy single-sheet Excel loader thread.

Extracted verbatim from ``CostFlow.py``. This is the v1 safety-net loader used
by ``MainWindow._on_v2_load_failed`` when the v2 pipeline cannot load the
workbook; it reads ``Lark&Ramp_total`` and parses legacy dict records.
"""

from __future__ import annotations

import pandas as pd
from PyQt6.QtCore import QThread, pyqtSignal

from costflow.text_utils import parse_excel_records_from_df


class ExcelLoadWorker(QThread):
    loaded = pyqtSignal(str, list)
    failed = pyqtSignal(str)

    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        try:
            df = pd.read_excel(
                self.path,
                sheet_name="Lark&Ramp_total",
                header=None,
                usecols=list(range(23)),
                engine="openpyxl",
            )
            records = parse_excel_records_from_df(df)
            if not records:
                raise ValueError("未识别到 Lark 或 Ramp 数据，请检查 B/C/F 等列是否有内容。")
            self.loaded.emit(self.path, records)
        except Exception as e:
            self.failed.emit(str(e))
