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

import importlib.util
import os
import sys
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from costflow.db import FlowTransactionDAO
from costflow.schema import COLUMN_HEADERS, COLUMN_KEYS

# These files assert retired 2.2.2 orchestration/receipt machinery rather than
# maintained product behavior. Keep them in Git as historical evidence while
# removing them from the 2.2.3 quality Gate.
collect_ignore = [
    "test_phase9_acceptance_evidence.py",
    "test_phase9_after_topology.py",
    "test_phase9_application_restore_gate.py",
    "test_phase9_authority_job_receipts.py",
    "test_phase9_capture_business_restore_expected.py",
    "test_phase9_cutover_packet.py",
    "test_phase9_full_cloud_authority_terminal.py",
    "test_phase9_full_cloud_authority_ui_driver.py",
    "test_phase9_projection_performance_collect.py",
    "test_phase9_release_provenance.py",
    "test_phase9_release_reproducibility.py",
    "test_phase9_release_sanity_gate.py",
    "test_phase9_same_version_update_strategy.py",
    "test_phase9_staging_client_performance.py",
    "test_phase9_windows_sandbox_config.py",
    "test_product_behavior_parity.py",
    "test_product_behavior_runner.py",
    "test_release_222_contract.py",
    "test_semantic_parity_actual_producers.py",
    "test_semantic_parity_evidence.py",
]


def _non_linux_owner_collect_ignore(platform: str) -> list[str]:
    """Exclude declared Linux owner modules before they emit collection skips.

    These modules already refuse non-Linux imports. A module-level skip adds a
    JUnit placeholder even when none of its tests belongs to the selected lane,
    violating C's exact-node/no-skip contract. Keep every module on Linux.
    """
    if platform == "linux":
        return []
    return [
        "test_fresh_cluster_ci.py",
        "test_native_auth_integration.py",
        "test_native_auth_source_postgres.py",
        "test_ops_backup_metadata.py",
        "test_ops_backup_metadata_delivery.py",
        "test_ops_host_inventory_install.py",
        "test_private_postgres_source.py",
        "test_real_auth_recovery.py",
        "test_tencent_tat_report.py",
    ]


collect_ignore.extend(_non_linux_owner_collect_ignore(sys.platform))

# Must be set before the first QApplication is instantiated anywhere.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


_QUALITY_GATE_MARKERS = ("gate_a", "gate_b", "gate_c")
_QUALITY_GATE_B_MODULES = {
    "test_phase9_staging_client_transport_timeout.py",
    # This module owns a QApplication and repeatedly crosses real subprocess
    # boundaries (Git/Python probes).  Running it in the xdist lane can exhaust
    # the Windows process/DLL initialization budget and turn unrelated tests
    # into 0xC0000142 failures.  Keep the product assertions, but execute the
    # module in the existing serial Qt/process lane.
    "test_product_behavior_real_ui.py",
    "test_signed_gui_acceptance.py",
}
_QUALITY_GATE_B_FIXTURES = {"main_window", "loaded_window"}
_QUALITY_GATE_C_MODULES = {
    "test_business_api_cloud_authority_real_postgres.py",
    "test_phase9_database_recovery_postgres.py",
}
_QUALITY_POSTGRES_FIXTURES = {
    "postgres_dsn",
    "shared_postgres_dsn",
    "shadow_dsn",
    "shadow_admin_dsn",
}


def _quality_default_gate_marker(item: pytest.Item) -> str:
    module_name = item.path.name
    if module_name in _QUALITY_GATE_B_MODULES:
        return "gate_b"
    if module_name in _QUALITY_GATE_C_MODULES or _QUALITY_POSTGRES_FIXTURES.intersection(
        item.fixturenames
    ):
        return "gate_c"
    if _QUALITY_GATE_B_FIXTURES.intersection(item.fixturenames):
        return "gate_b"
    return "gate_a"


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    del config
    runtime_dsn = str(os.environ.get("COSTFLOW_TEST_POSTGRES_DSN") or "").strip()
    admin_dsn = str(os.environ.get("COSTFLOW_TEST_POSTGRES_ADMIN_DSN") or "").strip()
    if bool(runtime_dsn) != bool(admin_dsn):
        raise pytest.UsageError("quality gate C requires both runtime and admin PostgreSQL DSNs")
    missing_postgres = not runtime_dsn
    for item in items:
        existing = [name for name in _QUALITY_GATE_MARKERS if item.get_closest_marker(name)]
        if not existing:
            marker_name = _quality_default_gate_marker(item)
            item.add_marker(getattr(pytest.mark, marker_name))
            existing = [marker_name]
        if len(existing) != 1:
            raise pytest.UsageError(
                f"{item.nodeid} must belong to exactly one quality gate lane: {existing}"
            )
        if existing[0] == "gate_c" and missing_postgres:
            item.add_marker(
                pytest.mark.skip(
                    reason=(
                        "quality gate C requires explicit disposable PostgreSQL runtime "
                        "and admin DSNs"
                    )
                )
            )


def _replace_source_test_seed(
    self: FlowTransactionDAO, source_key: str, rows: list[dict[str, object]]
) -> None:
    """Test-only seed helper; production imports must use business_api."""

    placeholders = ",".join("?" for _ in self.COLUMNS)
    columns_sql = ",".join(self.COLUMNS)
    sql = f"INSERT INTO flow_transactions({columns_sql}) VALUES({placeholders})"
    all_values = [
        [self._coerce_value(name, row.get(name)) for name in self.COLUMNS] for row in rows
    ]
    with self.db.transaction() as conn:
        conn.execute("DELETE FROM flow_transactions WHERE source_key=?", (source_key,))
        if all_values:
            conn.executemany(sql, all_values)


FlowTransactionDAO.replace_source = _replace_source_test_seed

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


def build_sample_source_bundle(path: str = "cloud://test/source_rows"):
    """Return an in-memory source snapshot for UI tests.

    Production Phase 9 imports must upload raw files to business_api /imports/files;
    this helper intentionally avoids the retired local workbook loader.
    """

    from costflow.cost_code import CostCodeEntry, CostCodeIndex
    from costflow.project_map import Project, ProjectIndex, Vendor, VendorIndex
    from costflow.schema import DESC_TO_SW_COPIES, Record, build_record_key

    records = []
    for idx, row in enumerate(_SAMPLE_ROWS, start=1):
        raw = {key: str(row.get(key, "")) for key in COLUMN_KEYS}
        effective = dict(raw)
        for src, dst in DESC_TO_SW_COPIES:
            if not effective.get(dst):
                effective[dst] = effective.get(src, "")
        records.append(
            Record(
                record_id=idx,
                excel_row=idx + 1,
                raw=raw,
                effective=effective,
                record_key=build_record_key(raw),
            )
        )
    projects = ProjectIndex(
        [
            Project(
                project_id=f"P-{idx:03d}",
                project_number=f"P-{idx:03d}",
                name=name,
            )
            for idx, name in enumerate(SAMPLE_PROJECTS, start=1)
        ]
    )
    vendor_names = sorted(
        {str(row.get("payee") or "").strip() for row in _SAMPLE_ROWS if row.get("payee")}
    )
    vendors = VendorIndex(
        [
            Vendor(
                vendor_id=f"V-{idx:03d}",
                vendor_number=f"V-{idx:03d}",
                name=name,
            )
            for idx, name in enumerate(vendor_names, start=1)
        ]
    )
    cost_codes = CostCodeIndex(
        [
            CostCodeEntry(
                code="04-02-0010",
                description="Concrete pour",
                desc_zh="",
                scope_en="Concrete pour",
                scope_zh="",
                level=3,
                sort_index=1,
            )
        ]
    )
    return SimpleNamespace(
        path=path,
        records=records,
        cost_codes=cost_codes,
        projects=projects,
        vendors=vendors,
        warnings=[],
        split_engine=None,
    )


@pytest.fixture
def sample_source_bundle(sample_workbook):
    return build_sample_source_bundle(sample_workbook)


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
def _silence_dialogs(monkeypatch, request):
    """Make every modal dialog non-blocking so tests never hang."""
    # Server-only tests do not need a desktop runtime just to disable dialogs.
    # Missing Qt still fails any actual Qt import or GUI fixture; an installed
    # but broken Qt runtime must likewise surface its import error below.
    if importlib.util.find_spec("PyQt6") is None:
        return
    from PyQt6.QtWidgets import (
        QDialog,
        QFileDialog,
        QInputDialog,
        QMessageBox,
        QProgressDialog,
    )

    ok = QMessageBox.StandardButton.Ok
    no = QMessageBox.StandardButton.No
    real_input_dialog = request.node.get_closest_marker("real_qt_input_dialog")
    for name in ("information", "warning", "critical", "about"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, **k: ok))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: no))
    if real_input_dialog is None:
        monkeypatch.setattr(
            QDialog,
            "exec",
            lambda self, *a, **k: QDialog.DialogCode.Rejected,
        )
    monkeypatch.setattr(QProgressDialog, "exec", lambda self, *a, **k: 0)
    monkeypatch.setattr(QProgressDialog, "show", lambda self, *a, **k: None)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", "")))
    if real_input_dialog is None:
        monkeypatch.setattr(
            QInputDialog,
            "getText",
            staticmethod(lambda *a, **k: ("", False)),
        )


@pytest.fixture
def main_window(qapp, tmp_path, monkeypatch):
    """A freshly constructed ``MainWindow`` bound to an isolated script dir.

    The Qt event loop is never pumped, so the deferred startup prompts
    (``ensure_costflow`` / ``ask_initial_lark_refresh`` queued via
    ``QTimer.singleShot``) do not fire. We call ``ensure_costflow`` ourselves
    so the SQLite cache exists in ``tmp_path``.
    """
    import faulthandler
    import time

    from PyQt6.QtCore import QCoreApplication, QEvent, QThread

    import CostFlow
    from costflow.services import cloud_diagnostics

    script_dir = str(tmp_path)
    monkeypatch.setattr(CostFlow.MainWindow, "script_dir", lambda self: script_dir)
    # UI refreshes emit performance diagnostics.  Keep those writes inside the
    # per-test directory and avoid invoking Windows DPAPI hundreds of times
    # while exercising synthetic snapshots.
    monkeypatch.setattr(
        cloud_diagnostics,
        "_queue_path",
        lambda: str(tmp_path / "cloud_diagnostics_queue.jsonl"),
    )
    monkeypatch.setattr(
        cloud_diagnostics,
        "_machine_id_path",
        lambda: str(tmp_path / "cloud_diagnostics_machine_id.txt"),
    )
    monkeypatch.setattr(cloud_diagnostics, "_MACHINE_ID", "pytest-machine")
    monkeypatch.setattr(cloud_diagnostics, "_ACTIVE_CLIENT", None)
    monkeypatch.setattr(cloud_diagnostics, "_PROTECTOR", lambda value: value)
    monkeypatch.setattr(cloud_diagnostics, "_UNPROTECTOR", lambda value: value)

    window = CostFlow.MainWindow()
    window.ensure_costflow()
    try:
        yield window
    finally:
        db = getattr(window, "_costflow_db", None)
        window.close()
        qapp.processEvents()
        # closeEvent can defer while real child workers finish. Deleting their
        # owner immediately aborts Qt and hides the original test failure.
        deadline = time.monotonic() + 5
        while running := [worker for worker in window.findChildren(QThread) if worker.isRunning()]:
            if time.monotonic() >= deadline:
                # Keep ownership intact when reporting failure; never destroy
                # a running QThread merely to make fixture teardown complete.
                retained = getattr(qapp, "_costflow_failed_cleanup_windows", [])
                retained.append(window)
                qapp._costflow_failed_cleanup_windows = retained
                faulthandler.dump_traceback(all_threads=True)
                pytest.fail("Window cleanup timed out with running workers: "
                            + ", ".join(type(worker).__name__ for worker in running))
            time.sleep(0.01)
            qapp.processEvents()
        if db is not None:
            db.close()
            window._costflow_db = None
        window.deleteLater()
        # These tests pump processEvents without QApplication.exec(). That
        # does not deliver DeferredDelete, so closed windows otherwise retain
        # their widget trees across the entire serial test module.
        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        qapp.processEvents()


@pytest.fixture
def loaded_window(main_window, sample_source_bundle):
    """A ``MainWindow`` with an in-memory source snapshot loaded synchronously."""

    window = main_window
    window.silent_excel_load = True
    window._costflow_split_cache = None  # force synchronous grid refresh

    bundle = sample_source_bundle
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
