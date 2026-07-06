"""Shared pytest fixtures for the CostFlow test suite.

This module sets up a headless (offscreen) Qt environment and provides
fixtures that let GUI tests run fully offline:

* ``QT_QPA_PLATFORM=offscreen`` is forced before any QApplication is created.
* Blocking dialogs (message boxes, modal dialogs, progress dialogs) are
  neutralised so a test never hangs waiting for user input.
* A tiny synthetic ``Lark&Ramp_total`` workbook is generated on disk so the
  loader runs in milliseconds instead of parsing the real ~29k-row workbook.
* ``main_window`` / ``loaded_window`` build a real ``MainWindow`` against a
  temporary script directory (isolated SQLite cache).

These fixtures are the automated safety net for the refactor: every wave must
keep them green.
"""

from __future__ import annotations

import os

# Must be set before the first QApplication is instantiated anywhere.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from openpyxl import Workbook

from costflow.schema import COLUMN_HEADERS, COLUMN_KEYS

# Synthetic rows keyed by costflow column key. Each dict only needs to set the
# columns that matter for the tests; unset columns default to "". The data
# intentionally spans several flow-type categories and three project addresses.
_SAMPLE_ROWS = [
    {
        "flow_type": "speed request1",
        "request_no": "REQ-001",
        "status": "Approved",
        "desc_project": "Project Alpha",
        "has_attachment": "Yes",
        "url": "https://example.com/req-001",
        "attachment_count": "2",
        "desc_reason": "Foundation",
        "desc_details": "Concrete pour",
        "desc_cost_code": "04-02-0010",
        "payer": "AlphaX",
        "payee": "Vendor A",
        "amount": "1000",
        "desc_project_addr": "100 Main St",
        "sw_project_addr": "100 Main St",
    },
    {
        "flow_type": "ramp",
        "request_no": "RMP-001",
        "status": "",
        "url": "https://example.com/rmp-001",
        "payer": "AlphaX",
        "payee": "Vendor B",
        "amount": "250",
        "desc_project_addr": "200 Oak Ave",
        "sw_project_addr": "200 Oak Ave",
    },
    {
        "flow_type": "Payment - Project Expense (Hard Cost)",
        "request_no": "PAY-001",
        "status": "Approved",
        "desc_project": "Project Alpha",
        "desc_cost_code": "04-02-0010",
        "payer": "AlphaX",
        "payee": "Vendor C",
        "amount": "5000",
        "desc_project_addr": "100 Main St",
        "sw_project_addr": "100 Main St",
    },
    {
        "flow_type": "Payment - Entity Expense",
        "request_no": "PAY-002",
        "status": "Under Review",
        "payer": "AlphaX",
        "payee": "Vendor D",
        "amount": "300",
        "desc_project_addr": "300 Pine Rd",
        "sw_project_addr": "300 Pine Rd",
    },
    {
        "flow_type": "speed request2",
        "request_no": "REQ-002",
        "status": "Recalled",
        "payer": "AlphaX",
        "payee": "Vendor E",
        "amount": "750",
        "desc_project_addr": "200 Oak Ave",
        "sw_project_addr": "200 Oak Ave",
    },
]

SAMPLE_PROJECTS = ["100 Main St", "200 Oak Ave", "300 Pine Rd"]


@pytest.fixture
def sample_projects():
    """The project addresses present in the synthetic workbook."""
    return list(SAMPLE_PROJECTS)


@pytest.fixture(scope="session")
def sample_workbook(tmp_path_factory) -> str:
    """Write a minimal ``Lark&Ramp_total`` workbook and return its path."""
    path = tmp_path_factory.mktemp("workbook") / "Lark&Ramp.xlsm"
    wb = Workbook()
    ws = wb.active
    ws.title = "Lark&Ramp_total"
    ws.append([COLUMN_HEADERS[key] for key in COLUMN_KEYS])
    for row in _SAMPLE_ROWS:
        ws.append([row.get(key, "") for key in COLUMN_KEYS])
    wb.save(str(path))
    return str(path)


@pytest.fixture(autouse=True)
def _silence_dialogs(monkeypatch):
    """Make every modal dialog non-blocking so tests never hang."""
    from PyQt6.QtWidgets import (
        QDialog,
        QFileDialog,
        QInputDialog,
        QMessageBox,
        QProgressDialog,
    )

    ok = QMessageBox.StandardButton.Ok
    no = QMessageBox.StandardButton.No
    for name in ("information", "warning", "critical", "about"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, **k: ok))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: no))
    monkeypatch.setattr(QDialog, "exec", lambda self, *a, **k: QDialog.DialogCode.Rejected)
    monkeypatch.setattr(QProgressDialog, "exec", lambda self, *a, **k: 0)
    monkeypatch.setattr(QProgressDialog, "show", lambda self, *a, **k: None)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", "")))
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("", False)))


@pytest.fixture
def main_window(qapp, tmp_path, monkeypatch):
    """A freshly constructed ``MainWindow`` bound to an isolated script dir.

    The Qt event loop is never pumped, so the deferred startup prompts
    (``ensure_costflow`` / ``ask_initial_lark_refresh`` queued via
    ``QTimer.singleShot``) do not fire. We call ``ensure_costflow`` ourselves
    so the SQLite cache exists in ``tmp_path``.
    """
    import CostFlow

    script_dir = str(tmp_path)
    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: script_dir)

    window = CostFlow.MainWindow()
    window.ensure_costflow()
    try:
        yield window
    finally:
        db = getattr(window, "_costflow_db", None)
        window.close()
        qapp.processEvents()
        if db is not None:
            db.close()
            window._costflow_db = None
        window.deleteLater()
        qapp.processEvents()


@pytest.fixture
def loaded_window(main_window, sample_workbook):
    """A ``MainWindow`` with the synthetic workbook loaded synchronously.

    Bypasses the ``LarkProLoadWorker`` QThread by loading the bundle inline and
    invoking the ``_on_v2_loaded`` receiver directly. The split cache is
    disabled so the grid refreshes synchronously instead of via a worker.
    """
    from costflow.workers.load_worker import load_workbook_bundle

    window = main_window
    window.silent_excel_load = True
    window._costflow_split_cache = None  # force synchronous grid refresh

    bundle = load_workbook_bundle(sample_workbook, window.script_dir(), window._costflow_db)
    window._on_v2_loaded(
        bundle.path,
        bundle.records,
        bundle.cost_codes,
        bundle.projects,
        bundle.vendors,
        bundle.warnings,
        bundle.split_engine,
    )
    return window
