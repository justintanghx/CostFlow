"""Workbook loading worker for the v2 ``costflow`` pipeline."""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QThread, pyqtSignal

from ..cost_code import load_cost_codes
from ..db import FlowTransactionDAO
from ..loader import load_flow_transactions, load_total_sheet
from ..paths import inputs_dir
from ..project_map import load_projects, load_vendors


@dataclass
class LoadBundle:
    path: str
    records: object
    cost_codes: object
    projects: object
    vendors: object
    warnings: list[str]


def load_workbook_bundle(path, script_dir, db) -> LoadBundle:
    """Load workbook records and lookup indices as a pure callable.

    Cost-code / project / vendor reference files live under ``inputs/`` (with a
    legacy fallback to the app root handled by :func:`costflow.paths.inputs_dir`).
    """
    is_sqlite_source = path == "SQLite:flow_transactions"
    if is_sqlite_source:
        result = load_flow_transactions(db)
        lookup_path = ""
    else:
        result = load_total_sheet(path, db=db)
        lookup_path = path
    idir = inputs_dir(script_dir)
    return LoadBundle(
        path=result.raw_path if is_sqlite_source else path,
        records=result.records,
        cost_codes=load_cost_codes(idir),
        projects=load_projects(lookup_path, idir),
        vendors=load_vendors(lookup_path, idir),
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
