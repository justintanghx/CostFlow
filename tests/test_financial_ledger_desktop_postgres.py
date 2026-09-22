"""Native Qt file/worker entry through the real API and PostgreSQL accounting."""

import asyncio
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox

from business_api.app import create_app
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_rollup_jobs import _load_p1_project_financial_facts
from costflow.services.business_api_client import BusinessApiClient
from costflow.services.financial_ledger_draft import LedgerDraftStore
from costflow.views.financial_ledger_dialog import LedgerMappingDialog
from costflow.views.grid_columns import ViewMode
from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
@pytest.mark.parametrize("target_scale", [False, True], ids=["empty-project", "40000-438-projects"])
def test_file_mapping_private_reopen_then_accounting_reaches_postgres(qtbot, main_window, postgres_dsn, tmp_path, monkeypatch, target_scale, record_property, private_workflow=False):
    path = tmp_path / "payments.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Payments"
    sheet.append(["Type", "Date", "Amount", "Payee", "Cost Code", "Flow"])
    sheet.append(["Bank", "2026-08-31", -100, "Recipient", "01-01-0010", "FLOW-001" if target_scale else ""])
    sheet.append([None] * 5)
    sheet.append(["Bank", "2026-09-01", 20, "Recipient", "01-01-0010", "FLOW-001" if target_scale else ""])
    if target_scale:
        for kind, amount, payee, number in (("Bank", -10, "AB", "PUNCT"), ("Bank", -100, "Acme", "EXCLUDED"),
                ("Bank", -100, "Acme", "FOREIGN"), ("Ramp", -44, "Ramp Vendor", ""), ("Ramp", -44, "Ramp Vendor", "")):
            sheet.append([kind, "2026-09-01", amount, payee, "01-01-0010", number])
    sheet.append(["TOTAL", None, -80])
    book.save(path)
    book.close()
    original_file = path.read_bytes()
    user = UserContext(user_id="ledger-desktop", role="viewer" if target_scale else "super_admin",
                       project_ids=["project-1", "scale-001"] if target_scale else ["project-1"])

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
        dialog.end.setValue(9 if target_scale else 4)
        for field, column in {"ledger_type": 1, "payment_date": 2, "raw_amount": 3, "payee": 4, "raw_cost_code": 5, "flow_no": 6}.items():
            dialog.columns[field].setCurrentIndex(dialog.columns[field].findData(column))
        dialog.mode.setCurrentIndex(dialog.mode.findData("complete"))
        assert dialog._add_mapping()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(path), ""))
    monkeypatch.setattr(LedgerMappingDialog, "exec", choose_mapping)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(str(_args[-1])))
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *_args: QMessageBox.StandardButton.Yes)

    async def database_state():
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select count(*) as count from business_financial_ledgers")
                count = (await cur.fetchone())["count"]
                facts, _, _, _ = await _load_p1_project_financial_facts(cur, ("project-1",))
                await cur.execute("select count(*) as count from cloud_off_process_cost where is_deleted=0")
                costs = (await cur.fetchone())["count"]
                return count, costs, facts["project-1"]

    async def seed_candidates():
        from business_api.impact import ImpactGraph
        from business_api.models import SourceImportRequest
        from business_api.supplier_retirement import ensure_supplier_retirement

        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await ensure_supplier_retirement(cur)
            await conn.execute("update cloud_project_master set project_name='Scale Project 000' where project_id='project-1'")
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                "select 'local','scale-'||lpad(n::text,3,'0'),'Scale Project '||lpad(n::text,3,'0') from generate_series(1,437) n")
            await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                "('local','01-00-0000','General',1),('local','01-01-0010','Labor',3)")
            await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                "values(1,'ledger-scale-contracts','recalculate_contract_rollups',0)")
        sources = []
        for index in range(39996):
            project = 0 if index < 1000 else (index - 1000) % 437 + 1
            sources.append({"record_key": f"ledger-scale:{index:05d}", "request_no": f"SCALE-{index:05d}",
                "amount": "100", "flow_split_amount": "100", "payee": "Acme", "status": "Approved",
                "flow_type": "Speed Lark", "desc_project": f"Scale Project {project:03d}",
                "sw_project_addr": f"Scale Project {project:03d}", "sw_cost_code": "01-01-0010"})
        sources[0].update(request_no="FLOW-001", payee="Recipient", amount="80", flow_split_amount="80")
        sources[1].update(request_no="FLOW-001", payee="Other Recipient", amount="80", flow_split_amount="80")
        sources[2].update(request_no="PUNCT", payee="A-B", amount="10", flow_split_amount="10")
        sources[3]["request_no"] = "EXCLUDED"
        sources[1000]["request_no"] = sources[1001]["request_no"] = "FOREIGN"
        owner = UserContext(user_id="fixture-owner", role="super_admin")
        from costflow.integrations.ramp_canonical import _canonical_row

        ramp_rows = []
        for i in range(4):
            project = f"Scale Project {1 if i < 2 else 2:03d}"
            fields = {"transaction_date": "2026-09-01", "project": project, "has_receipt": "Yes",
                "receipts_link": f"https://ramp.example/receipt/{i // 2}", "memo": "Repeated payment",
                "category": "Construction", "cost_code_id": "01-01-0010", "cost_code": "01-01-0010",
                "user": "Fixture", "card_last_4": "1234", "merchant_name": "Ramp Vendor", "amount": "44"}
            canonical = _canonical_row(headers=list(fields), values=list(fields.values()),
                mapping={key: (index,) for index, key in enumerate(fields)},
                source_name="ledger-candidate-fixture", sheet_name="Ramp", logical_row=i + 1, form_key="other_ramp")
            ramp_rows.append({"record_key": f"ramp:provisional:{i}", "request_no": "", "amount": "44", "flow_split_amount": "44",
                "payee": "Ramp Vendor", "status": "Approved", "flow_type": "Ramp", "sw_cost_code": "01-01-0010",
                "desc_project": project, "sw_project_addr": project, "canonical_fields": canonical.canonical,
                "transaction_parent_hash": canonical.transaction_parent_hash,
                "canonical_fingerprint": canonical.canonical_fingerprint, "raw_row_hash": canonical.raw_row_hash,
                "canonical_content_hash": canonical.canonical_content_hash})
        for key, rows in (("ramp", ramp_rows), ("speed_lark", sources)):
            extra = {"form_key": "other_ramp", "snapshot_mode": "complete_form", "identity_version": "ramp.identity.v2"} if key == "ramp" else {}
            body = SourceImportRequest(source_kind="source_rows", source_key=key, base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=rows, **extra)
            if key == "ramp":
                preview = await repository.preview_source_import(source_key=key, import_mode="snapshot",
                    incoming_rows=tuple(body.rows), form_key="other_ramp")
                body = body.model_copy(update={"reconciliation_plan_hash": preview["reconciliation_plan_hash"]})
            await repository.import_source(body, user=owner, impact=ImpactGraph().resolve("import", "source_rows"),
                                           operation_id=body.client_import_id, diagnostics_id="ledger-candidate-capacity")
            jobs = await repository.run_queued_compute_jobs(max_jobs=10)
            assert jobs.completed == 5 and not jobs.failed, jobs.model_dump()
        async with repository._pool.connection() as conn:
            await conn.execute("insert into cell_state(org_id,record_id,\"column\",value,revision,updated_at) "
                "select 'local',record_id,'include_in_dynamic','no',1,extract(epoch from now()) from business_flow_projection_leaf_rows "
                "where record_key='ledger-scale:00003' and is_leaf limit 1")
            count = await (await conn.execute("select count(*) as n,count(distinct recognized_project_id) as projects "
                "from business_flow_projection_leaf_rows where is_leaf")).fetchone()
            assert count == {"n": 40000, "projects": 438}
            financial = await (await conn.execute("select count(*) as n from business_project_financial_current_read")).fetchone()
            assert financial["n"] == 438

    async def read_only_state():
        from tests.test_ledger_source_readiness_postgres import _TABLES
        from tests.test_projection_replay_postgres import _business_hashes
        return await _business_hashes(repository, (*_TABLES, "business_compute_jobs", "business_flow_projection_leaf_rows"))

    async def expected_candidates():
        async with repository._pool.connection() as conn:
            rows = await (await conn.execute("select row_id,split_amount from business_flow_projection_leaf_rows "
                "where is_leaf and (recognized_project_id='project-1' or "
                "(recognized_project_id='scale-001' and (record_key='ledger-scale:01000' or source_key='ramp'))) "
                "order by row_id")).fetchall()
            return {row["row_id"]: str(row["split_amount"]) for row in rows}

    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        def transport(method, url, headers, body):
            requests.append((method, url))
            response = http.request(method, url, headers=headers, content=body)
            return response.status_code, response.text, dict(response.headers)

        client = BusinessApiClient(base_url="http://testserver", token_provider=lambda: "desktop", transport=transport,
            version_provider=lambda: "2.2.6", actor_session_id_provider=lambda: "session")
        monkeypatch.setattr("costflow.services.business_api_client.build_business_api_client_from_cloud", lambda *_args: client)
        if target_scale:
            http.portal.call(seed_candidates)
            before = http.portal.call(read_only_state)
        window = main_window
        window._v2_cloud_org_id, window._v2_cloud_account_id, window._v2_cloud_project_id = "local", user.user_id, "project-1"
        window._v2_view_mode = ViewMode.COST_CODE
        # The actual MainWindow/toolbar/worker/dialog runs without FLOW cache.
        window._v2_cloud_runtime = None
        store = LedgerDraftStore(root=tmp_path)
        monkeypatch.setattr(window, "_v2_financial_ledger_store", lambda: store)
        monkeypatch.setattr(window, "_v2_discard_authoritative_candidate", lambda _mode: repaints.append("invalidate"))
        monkeypatch.setattr(window, "_v2_request_authoritative_view", lambda _mode, **_kwargs: repaints.append("reload"))
        window._v2_update_financial_ledger_buttons()
        window._v2_top_toolbar.btn_ledger_import.click()
        qtbot.waitUntil(lambda: hasattr(window, "_v2_financial_ledger_dialog") or bool(warnings), timeout=10000)
        assert not warnings
        dialog = window._v2_financial_ledger_dialog
        assert dialog.left_model.rowCount() == (7 if target_scale else 2) and not dialog.next_button.isEnabled()
        dialog.currency_confirm.setChecked(True)
        assert dialog.next_button.isEnabled()
        assert dialog.draft["blank_rows"] == 1
        assert [url.rsplit("/", 1)[-1] for _, url in requests] == ["candidates"]
        assert http.portal.call(database_state)[:2] == (0, 0)
        dialog.close()
        window._v2_top_toolbar.btn_ledger_reopen.click()
        qtbot.waitUntil(lambda: window._v2_financial_ledger_dialog is not dialog or bool(warnings), timeout=10000)
        assert not warnings
        assert [url.rsplit("/", 1)[-1] for _, url in requests] == ["candidates", "candidates"]
        dialog = window._v2_financial_ledger_dialog
        assert dialog.left_model.rowCount() == (7 if target_scale else 2)
        if target_scale:
            from costflow.services.financial_ledger import EXCLUDED, MATCHED, OTHER_PROJECT, PENDING
            from costflow.services.financial_ledger_candidates import (
                candidate_request,
                verify_candidates,
            )

            peer = BusinessApiClient(base_url="http://testserver", token_provider=lambda: "independent-reader",
                transport=transport, version_provider=lambda: "2.2.6", actor_session_id_provider=lambda: "peer-session")
            request = candidate_request(dialog.draft)
            received = peer.read_financial_ledger_candidates(request)
            verify_candidates(received, request, org_id="local", user_id=user.user_id, project_id="project-1")
            assert received["candidate_revision"] == dialog.draft["candidate_revision"]
            expected = http.portal.call(expected_candidates)
            assert {row["row_id"]: row["split_amount"] for row in received["rows"]} == expected
            assert len(expected) == 1003 and len(dialog.groups) == 1003
            assert dialog.right_model.rowCount() == 1003
            assert sum(r["project"] == "Scale Project 000" for r in dialog.right_model.rows) == 1000
            assert {row["recognized_project_id"] for row in received["rows"]} == {"project-1", "scale-001"}
            by_number = {line.flow_no: dialog.by_line[line.line_id] for line in dialog.lines if line.flow_no}
            assert by_number["FLOW-001"].status == MATCHED and by_number["FLOW-001"].ledger_amount == Decimal("80")
            assert by_number["PUNCT"].status == PENDING
            assert by_number["EXCLUDED"].status == EXCLUDED
            assert by_number["FOREIGN"].status == OTHER_PROJECT
            ramps = [dialog.by_line[line.line_id] for line in dialog.lines if line.is_ramp]
            assert len(ramps) == 2 and all(item.status == PENDING and len(item.candidate_ids) == 2 for item in ramps)
            assert http.portal.call(read_only_state) == before
            assert all(url.endswith("/financial-ledgers/candidates") for _, url in requests)
            assert path.read_bytes() == original_file and not repaints
            record_property("candidate_scale", "40000 source rows; 438 financial projects; 1000 local + 3 authorized foreign leaves")
            record_property("candidate_revision", received["candidate_revision"])
            record_property("candidate_scope", str(received["read_scope"]))
            _exercise_private_controls(qtbot, window, store, user, warnings, True)
            assert http.portal.call(read_only_state) == before
            dialog.close()
            qtbot.waitUntil(lambda: window._v2_financial_ledger_worker is None, timeout=5000)
            return
        if private_workflow:
            _exercise_private_controls(qtbot, window, store, user, warnings, False)
            assert http.portal.call(database_state)[:2] == (0, 0)
            assert all(url.endswith("/financial-ledgers/candidates") for _, url in requests)
            assert path.read_bytes() == original_file and not repaints
            qtbot.waitUntil(lambda: window._v2_financial_ledger_worker is None, timeout=5000)
            return
        dialog.next_button.click()
        qtbot.waitUntil(lambda: bool(repaints) or bool(warnings), timeout=15000)
        assert not warnings
        assert repaints == ["invalidate", "reload"]
        assert [url.rsplit("/", 1)[-1] for _, url in requests] == ["candidates", "candidates", "preview", "commit"]
        count, costs, facts = http.portal.call(database_state)
        assert (count, costs) == (1, 2)
        assert (facts.incurred, facts.paid, facts.dynamic) == (Decimal("80"),) * 3
        saved = store.load(org_id="local", user_id=user.user_id, project_id="project-1")
        assert saved["published_revision"] == 1 and saved["phase"] == "saved"
        assert "accounting_command" not in saved and path.read_bytes() == original_file
        dialog.close()
        qtbot.waitUntil(lambda: window._v2_financial_ledger_worker is None, timeout=5000)



def _exercise_private_controls(qtbot, window, store, user, warnings, target_scale):
    from PyQt6.QtCore import QItemSelectionModel

    from costflow.services.financial_ledger_decisions import USER_EXCLUDED
    dialog = window._v2_financial_ledger_dialog
    original_raw = [v["raw_amount"] for v in dialog.draft["lines"]]
    dialog.editor_box.setChecked(True)
    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
    dialog.left.selectionModel().select(dialog.left_model.index(1, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    editor = dialog.decision_editor
    editor.basis.setCurrentIndex(editor.basis.findData("ledger"))
    selected = editor.selected_leaves()
    editor.buttons["confirm" if target_scale else "no_match"].click()
    assert not warnings
    assert len(dialog.match_decisions) == 1 and not dialog.next_button.isEnabled()
    original = dialog.match_decisions[0]
    assert original["status"] == "confirmed" and original["cost_amount"] == "80.00"
    dialog.save_button.click()
    saved = store.load(org_id="local", user_id=user.user_id, project_id="project-1")
    assert saved["match_decisions"] == [original]
    dialog.close()
    window._v2_top_toolbar.btn_ledger_reopen.click()
    qtbot.waitUntil(lambda: window._v2_financial_ledger_dialog is not dialog or bool(warnings), timeout=10000)
    assert not warnings
    reopened = window._v2_financial_ledger_dialog
    assert reopened.match_decisions == [original]
    reopened.select_decision(original["decision_id"])
    reopened.decision_editor.buttons["exclude"].click()
    assert next(r for r in reopened.results if r.line_ids == tuple(original["line_ids"])).status == USER_EXCLUDED
    reopened.decision_editor.buttons["unlink"].click()
    assert next(r for r in reopened.results if set(r.line_ids) == set(original["line_ids"])).status == "pending_confirmation"
    reopened.decision_editor.basis.setCurrentIndex(reopened.decision_editor.basis.findData("ledger"))
    for index, row in enumerate(reopened.right_model.rows):
        if row["leaf_id"] in selected:
            reopened.right.selectionModel().select(reopened.right_model.index(index, 0),
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    reopened.decision_editor.buttons["confirm" if target_scale else "no_match"].click()
    assert not warnings and reopened.match_decisions[0]["status"] == "confirmed"
    assert len(reopened.current_draft()["decision_history"]) == 3
    reopened.save_button.click()
    stored = store.load(org_id="local", user_id=user.user_id, project_id="project-1")
    assert [v["raw_amount"] for v in stored["lines"]] == original_raw
    assert [Decimal(v) for v in original_raw[:2]] == [Decimal("-100"), Decimal("20")]
    assert stored["match_decisions"][0]["cost_amount"] == "80.00"
    assert not reopened.next_button.isEnabled()
    reopened.close()


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_real_file_entry_private_decisions_close_reopen_without_accounting(qtbot, main_window, postgres_dsn, tmp_path, monkeypatch, record_property):
    test_file_mapping_private_reopen_then_accounting_reaches_postgres(
        qtbot, main_window, postgres_dsn, tmp_path, monkeypatch, False, record_property, private_workflow=True)
