"""Native Qt file/worker entry through the real API and PostgreSQL accounting."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace

from fastapi.testclient import TestClient
from openpyxl import Workbook
from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox, QPushButton, QWidget

from business_api.app import create_app
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_rollup_jobs import _load_p1_project_financial_facts
from costflow.app.controllers.financial_ledger import FinancialLedgerMixin
from costflow.services.business_api_client import BusinessApiClient
from costflow.services.financial_ledger_draft import LedgerDraftStore
from costflow.views.financial_ledger_dialog import LedgerMappingDialog
from costflow.views.grid_columns import ViewMode
from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def test_file_mapping_private_reopen_then_accounting_reaches_postgres(qtbot, postgres_dsn, tmp_path, monkeypatch):
    path = tmp_path / "payments.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Payments"
    sheet.append(["Type", "Date", "Amount", "Payee", "Cost Code"])
    sheet.append(["Bank", "2026-08-31", -100, "Recipient", "01-01-0010"])
    sheet.append([None] * 5)
    sheet.append(["Bank", "2026-09-01", 20, "Recipient", "01-01-0010"])
    sheet.append(["TOTAL", None, -80])
    book.save(path)
    book.close()
    original_file = path.read_bytes()
    user = UserContext(user_id="ledger-desktop", role="super_admin", project_ids=["project-1"])

    class Auth:
        async def user_from_bearer(self, _token):
            return user

    repository = PostgresBusinessRepository(postgres_dsn)
    app = create_app(_settings(), auth_backend=Auth(), repository=repository, session_checker=FakeSessionChecker())
    requests, repaints, warnings = [], [], []

    def choose_mapping(dialog):
        # Drive the actual mapping controls; only the modal wait is substituted.
        dialog.header.setValue(1)
        dialog.start.setValue(2)
        dialog.end.setValue(4)
        for field, column in {"ledger_type": 1, "payment_date": 2, "raw_amount": 3, "payee": 4, "raw_cost_code": 5}.items():
            dialog.columns[field].setCurrentIndex(dialog.columns[field].findData(column))
        dialog.mode.setCurrentIndex(dialog.mode.findData("complete"))
        assert dialog._add_mapping()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(path), ""))
    monkeypatch.setattr(LedgerMappingDialog, "exec", choose_mapping)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(str(_args[-1])))
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *_args: QMessageBox.StandardButton.Yes)

    class Window(FinancialLedgerMixin, QWidget):
        def __init__(self):
            super().__init__()
            self._v2_cloud_org_id, self._v2_cloud_account_id, self._v2_cloud_project_id = "local", user.user_id, "project-1"
            self._v2_view_mode = ViewMode.COST_CODE
            self._costflow_db = None
            self.store = LedgerDraftStore(root=tmp_path)
            # The verified display-cache seam supplies an empty complete FLOW;
            # cache verification itself is retained in its dedicated contracts.
            snapshot = SimpleNamespace(payload={"rows": []}, manifest=SimpleNamespace(revision="1"))
            self._v2_cloud_runtime = SimpleNamespace(peek_verified_snapshot=lambda _scope: snapshot)
            self.import_button = QPushButton("Import", self)
            self.import_button.clicked.connect(self._v2_import_financial_ledger)

        def _v2_financial_ledger_store(self):
            return self.store

        def _v2_retain_cloud_worker(self, _worker):
            pass  # QWidget ownership lasts through the actual native finished signal.

        def _v2_discard_authoritative_candidate(self, _mode):
            repaints.append("invalidate")

        def _v2_request_authoritative_view(self, _mode, **_kwargs):
            repaints.append("reload")

    async def database_state():
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select count(*) as count from business_financial_ledgers")
                count = (await cur.fetchone())["count"]
                facts, _, _, _ = await _load_p1_project_financial_facts(cur, ("project-1",))
                await cur.execute("select count(*) as count from cloud_off_process_cost where is_deleted=0")
                costs = (await cur.fetchone())["count"]
                return count, costs, facts["project-1"]

    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        def transport(method, url, headers, body):
            requests.append((method, url))
            response = http.request(method, url, headers=headers, content=body)
            return response.status_code, response.text, dict(response.headers)

        client = BusinessApiClient(base_url="http://testserver", token_provider=lambda: "desktop", transport=transport,
            version_provider=lambda: "2.2.6", actor_session_id_provider=lambda: "session")
        monkeypatch.setattr("costflow.services.business_api_client.build_business_api_client_from_cloud", lambda *_args: client)
        window = Window()
        qtbot.addWidget(window)
        window.import_button.click()
        qtbot.waitUntil(lambda: hasattr(window, "_v2_financial_ledger_dialog") or bool(warnings), timeout=10000)
        assert not warnings
        dialog = window._v2_financial_ledger_dialog
        assert dialog.left_model.rowCount() == 2 and not dialog.next_button.isEnabled()
        dialog.currency_confirm.setChecked(True)
        assert dialog.next_button.isEnabled()
        assert dialog.draft["blank_rows"] == 1
        assert not requests and http.portal.call(database_state)[:2] == (0, 0)
        dialog.close()
        window._v2_reopen_financial_ledger()
        qtbot.waitUntil(lambda: window._v2_financial_ledger_dialog is not dialog or bool(warnings), timeout=10000)
        assert not warnings and not requests
        dialog = window._v2_financial_ledger_dialog
        assert dialog.left_model.rowCount() == 2
        dialog.next_button.click()
        qtbot.waitUntil(lambda: bool(repaints) or bool(warnings), timeout=15000)
        assert not warnings
        assert repaints == ["invalidate", "reload"]
        assert [url.rsplit("/", 1)[-1] for _, url in requests] == ["preview", "commit"]
        count, costs, facts = http.portal.call(database_state)
        assert (count, costs) == (1, 2)
        assert (facts.incurred, facts.paid, facts.dynamic) == (Decimal("80"),) * 3
        saved = window.store.load(org_id="local", user_id=user.user_id, project_id="project-1")
        assert saved["published_revision"] == 1 and saved["phase"] == "saved"
        assert "accounting_command" not in saved and path.read_bytes() == original_file
        dialog.close()
        qtbot.waitUntil(lambda: window._v2_financial_ledger_worker is None, timeout=5000)
