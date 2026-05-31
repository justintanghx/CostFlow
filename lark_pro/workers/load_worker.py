"""Workbook loading worker for the v2 ``lark_pro`` pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from PyQt6.QtCore import QThread, pyqtSignal

from ..cost_code import load_cost_codes
from ..loader import load_total_sheet
from ..project_map import load_projects, load_vendors


@dataclass
class LoadBundle:
    path: str
    records: object
    cost_codes: object
    projects: object
    vendors: object
    warnings: List[str]


def load_workbook_bundle(path, script_dir, db) -> LoadBundle:
    """Load workbook records and lookup indices as a pure callable."""
    result = load_total_sheet(path, db=db)
    return LoadBundle(
        path=path,
        records=result.records,
        cost_codes=load_cost_codes(script_dir),
        projects=load_projects(path, script_dir),
        vendors=load_vendors(path, script_dir),
        warnings=list(result.header_warnings),
    )


class LarkProLoadWorker(QThread):
    """v2 workbook loader QThread shell."""

    loaded = pyqtSignal(str, object, object, object, object, list)
    failed = pyqtSignal(str)

    def __init__(self, path, script_dir, db):
        super().__init__()
        self.path = path
        self.script_dir = script_dir
        self.db = db

    def run(self):
        try:
            bundle = load_workbook_bundle(self.path, self.script_dir, self.db)
            self.loaded.emit(
                bundle.path,
                bundle.records,
                bundle.cost_codes,
                bundle.projects,
                bundle.vendors,
                bundle.warnings,
            )
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.failed.emit(str(e))
