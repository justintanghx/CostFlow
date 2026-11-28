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
def test_file_mapping_private_reopen_then_accounting_reaches_postgres(qtbot, main_window, postgres_dsn, tmp_path, monkeypatch, target_scale, record_property, private_workflow=False, decision_accounting=False):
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
    user = UserContext(user_id="ledger-desktop", role="editor" if target_scale else "super_admin",
                       project_ids=["project-1", "scale-001"] if target_scale else ["project-1"])

    class Auth:
        async def user_from_bearer(self, _token):
            return user

    repository = PostgresBusinessRepository(postgres_dsn)
    from business_api.change_events import PostgresChangeEventStore
    from business_api.postgres_read_models import PostgresReadModelProvider

    app = create_app(_settings(), auth_backend=Auth(), repository=repository, session_checker=FakeSessionChecker(),
                     read_model_provider=PostgresReadModelProvider(postgres_dsn),
                     change_event_store=PostgresChangeEventStore(postgres_dsn))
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
    monkeypatch.setattr(SourceImportPreviewDialog, "warning", lambda *_args: warnings.append(str(_args[-1])))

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
            await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                               "values('local','project-1','yes')")
            await conn.execute("update cloud_project_master set project_name='Scale Project 000' where project_id='project-1'")
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                "select 'local','scale-'||lpad(n::text,3,'0'),'Scale Project '||lpad(n::text,3,'0') from generate_series(1,437) n")
            await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                "select 'local','scale-'||lpad(n::text,3,'0'),'yes' from generate_series(1,437) n")
            await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                "('local','01-00-0000','General',1),('local','01-01-0010','Labor',3)")
            await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                "values('local','recipient','Recipient'),('local','other-recipient','Other Recipient')")
            from business_api.authority_jobs import recalculate_contract_rollups
            async with conn.cursor() as cur:
                await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex,
                    "project_ids": [], "job_type": "recalculate_contract_rollups"})
        sources = []
        for index in range(39996):
            project = 0 if index < 1000 else (index - 1000) % 437 + 1
            sources.append({"record_key": f"ledger-scale:{index:05d}", "request_no": f"SCALE-{index:05d}",
                "amount": "100", "flow_split_amount": "100", "payee": "Acme", "status": "Approved",
                "flow_type": "Speed Lark", "desc_project": f"Scale Project {project:03d}",
                "sw_project_addr": f"Scale Project {project:03d}", "sw_cost_code": "01-01-0010"})
        sources[0].update(request_no="FLOW-001", payee="Recipient", amount="160", flow_split_amount="80 | 80",
            desc_project="Scale Project 000 | Scale Project 000", sw_project_addr="Scale Project 000 | Scale Project 000",
            sw_cost_code="01-01-0010 | 01-01-0010")
        sources[2].update(request_no="PUNCT", payee="A-B", amount="10", flow_split_amount="10")
        sources[3]["request_no"] = "EXCLUDED"
        sources[1000].update(request_no="FOREIGN", amount="200", flow_split_amount="100 | 100",
            desc_project="Scale Project 001 | Scale Project 002", sw_project_addr="Scale Project 001 | Scale Project 002",
            sw_cost_code="01-01-0010 | 01-01-0010")
        # Keep 40,000 leaves; each repeated number is one legitimate parent.
        sources = [row for index, row in enumerate(sources) if index not in {1, 1001}]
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
        from tests.test_master_edit_history_postgres import _commit

        async with repository._pool.connection() as conn:
            recipient_leaves = await (await conn.execute(
                "select row_id,output_revision from business_flow_projection_leaf_rows "
                "where record_key='ledger-scale:00000' and is_leaf order by sort_order,row_id")).fetchall()
        assert len(recipient_leaves) == 2
        await _commit(repository, owner, "split_row", recipient_leaves[1]["row_id"], operation="update",
            revision=recipient_leaves[1]["output_revision"], payload={"project_id": "project-1",
                "field_key": "recognized_vendor_name", "new_value": "Other Recipient"})
        jobs = await repository.run_queued_compute_jobs(max_jobs=10)
        assert not jobs.failed, jobs.model_dump()
        async with repository._pool.connection() as conn:
            excluded = await (await conn.execute("select row_id,output_revision from business_flow_projection_leaf_rows "
                "where record_key='ledger-scale:00003' and is_leaf")).fetchone()
            count = await (await conn.execute("select count(*) as n,count(distinct recognized_project_id) as projects "
                "from business_flow_projection_leaf_rows where is_leaf")).fetchone()
            assert count == {"n": 40000, "projects": 438}
            financial = await (await conn.execute("select count(*) as n from business_project_financial_current_read")).fetchone()
            assert financial["n"] == 438
        await _commit(repository, owner, "split_row", excluded["row_id"], operation="update",
            revision=excluded["output_revision"], payload={"project_id": "project-1", "field_key": "include_in_dynamic", "new_value": "no"})
        jobs = await repository.run_queued_compute_jobs(max_jobs=10)
        assert not jobs.failed, jobs.model_dump()

    async def read_only_state():
        from tests.test_ledger_source_readiness_postgres import _TABLES
        from tests.test_projection_replay_postgres import _business_hashes
        return await _business_hashes(repository, (*_TABLES, "business_compute_jobs", "business_flow_projection_leaf_rows"))

    async def bootstrap_empty():
        from business_api.compute_projection_jobs import ensure_required_projection_bootstrap_jobs
        from business_api.flow_projection_jobs import rebuild_flow_projection

        async with repository._pool.connection() as conn:
            await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                               "values('local','project-1','yes')")
            await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                "('local','01-00-0000','General',1),('local','01-01-0010','Labor',3)")
            async with conn.cursor() as cur:
                await rebuild_flow_projection(cur, {"job_id": uuid.uuid4().hex, "job_type": "rebuild_split_rows"})
                await ensure_required_projection_bootstrap_jobs(cur)
        result = await repository.run_queued_compute_jobs(max_jobs=20)
        assert result.completed and not result.failed, result.model_dump()

    async def expected_candidates():
        async with repository._pool.connection() as conn:
            rows = await (await conn.execute("select row_id,split_amount from business_flow_projection_leaf_rows "
                "where is_leaf and (recognized_project_id='project-1' or "
                "(recognized_project_id='scale-001' and (record_key='ledger-scale:01000' or source_key='ramp'))) "
                "order by row_id")).fetchall()
            return {row["row_id"]: str(row["split_amount"]) for row in rows}

    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        def transport(method, url, headers, body):
            from time import perf_counter

            requests.append((method, url))
            started = perf_counter()
            print({"ledger_request_started": url.rsplit("/", 1)[-1]})
            response = http.request(method, url, headers=headers, content=body)
            print({"ledger_request_finished": url.rsplit("/", 1)[-1], "status": response.status_code,
                   "elapsed_ms": round((perf_counter() - started) * 1000, 3)})
            return response.status_code, response.text, dict(response.headers)

        client = BusinessApiClient(base_url="http://testserver", token_provider=lambda: "desktop", transport=transport,
            version_provider=lambda: "2.2.6", actor_session_id_provider=lambda: "session")
        monkeypatch.setattr("costflow.services.business_api_client.build_business_api_client_from_cloud", lambda *_args: client)
        if target_scale:
            http.portal.call(seed_candidates)
            before = http.portal.call(read_only_state)
        else:
            http.portal.call(bootstrap_empty)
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
        assert [url.rsplit("/", 1)[-1] for _, url in requests] == ["read", "candidates"]
        assert http.portal.call(database_state)[:2] == (0, 0)
        dialog.close()
        window._v2_top_toolbar.btn_ledger_reopen.click()
        qtbot.waitUntil(lambda: window._v2_financial_ledger_dialog is not dialog or bool(warnings), timeout=10000)
        assert not warnings
        assert [url.rsplit("/", 1)[-1] for _, url in requests] == ["read", "candidates", "candidates"]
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
            assert requests[0][1].endswith("/financial-ledgers/read")
            assert all(url.endswith("/financial-ledgers/candidates") for _, url in requests[1:])
            assert path.read_bytes() == original_file and not repaints
            record_property("candidate_scale", "39998 source parents / 40000 leaves; 438 financial projects; 1000 local + 3 authorized foreign leaves")
            record_property("candidate_revision", received["candidate_revision"])
            record_property("candidate_scope", str(received["read_scope"]))
            _exercise_private_controls(qtbot, window, store, user, warnings, True)
            assert http.portal.call(read_only_state) == before
            _account_target_scale(qtbot, window, http, repository, user, store, tmp_path, monkeypatch,
                                  warnings, path, original_file, record_property, read_only_state)
            qtbot.waitUntil(lambda: window._v2_financial_ledger_worker is None, timeout=5000)
            return
        if private_workflow:
            _exercise_private_controls(qtbot, window, store, user, warnings, False)
            assert http.portal.call(database_state)[:2] == (0, 0)
            assert requests[0][1].endswith("/financial-ledgers/read")
            assert all(url.endswith("/financial-ledgers/candidates") for _, url in requests[1:])
            assert path.read_bytes() == original_file and not repaints
            qtbot.waitUntil(lambda: window._v2_financial_ledger_worker is None, timeout=5000)
            return
        if decision_accounting:
            _choose_accounting_decisions(dialog, target_scale=False)
            assert not warnings and dialog.next_button.isEnabled()
        dialog.next_button.click()
        qtbot.waitUntil(lambda: bool(repaints) or bool(warnings), timeout=15000)
        assert not warnings
        assert repaints == ["invalidate", "reload"]
        assert [url.rsplit("/", 1)[-1] for _, url in requests] == ["read", "candidates", "candidates", "preview", "commit"]
        count, costs, facts = http.portal.call(database_state)
        assert (count, costs) == (1, 1 if decision_accounting else 2)
        assert (facts.incurred, facts.paid, facts.dynamic) == (Decimal("80"),) * 3
        saved = store.load(org_id="local", user_id=user.user_id, project_id="project-1")
        assert saved["published_revision"] == 1 and saved["phase"] == "committed"
        assert "accounting_command" not in saved and path.read_bytes() == original_file
        dialog.close()
        _display_ledger_terminal(qtbot, window, http, repository, user, store, tmp_path, monkeypatch)
        if decision_accounting:
            _reopen_published_in_new_session(qtbot, window, store, user, tmp_path, monkeypatch, warnings)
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
    assert len(dialog.match_decisions) == 1 and dialog.next_button.isEnabled()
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
    assert reopened.next_button.isEnabled()
    reopened.close()


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_real_file_entry_private_decisions_close_reopen_without_accounting(qtbot, main_window, postgres_dsn, tmp_path, monkeypatch, record_property):
    test_file_mapping_private_reopen_then_accounting_reaches_postgres(
        qtbot, main_window, postgres_dsn, tmp_path, monkeypatch, False, record_property, private_workflow=True)


def _observe_saved_phase(monkeypatch, store):
    # Observe completion after the real encrypted write, then independently
    # read the saved payload once for assertions. Decrypting the full candidate
    # body on every 10ms Qt poll competes with the real worker on large drafts.
    state = {}
    save = store.save

    def saved(**kwargs):
        save(**kwargs)
        state["phase"] = kwargs["draft"].get("phase")

    monkeypatch.setattr(store, "save", saved)
    return state


def _display_ledger_terminal(qtbot, window, http, repository, user, store, tmp_path, monkeypatch):
    from functools import partial

    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
    )
    from costflow.services.cloud_view_authority import CloudAuthorityState

    jobs = http.portal.call(partial(repository.run_queued_compute_jobs, max_jobs=10))
    assert not jobs.failed, jobs.model_dump()
    def runtime(name):
        def ready():
            return SessionReady(user.user_id, name, True)
        adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", token_provider=lambda: user.user_id,
            session_id_provider=lambda: name, session_registrar=ready, session_ready_provider=ready,
            client=http, project_facts_schema="project_facts.v3")
        return HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / (name + ".sqlite")))
    active, peer = runtime("ledger-display"), runtime("ledger-peer")
    from types import SimpleNamespace

    client = window._v2_financial_ledger_client()
    monkeypatch.setattr("costflow.services.business_api_read_models.build_business_api_client_from_cloud", lambda *_args: client)
    window.session = SimpleNamespace(user_id=user.user_id)
    window._costflow_cloud = SimpleNamespace(session_id=lambda: "session", is_configured=True, is_logged_in=True)
    persisted = _observe_saved_phase(monkeypatch, store)
    # ASGI in-process streams do not return until closed. This test consumes
    # independent cold runtime responses, not an SSE/two-GUI qualification.
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_args: None)
    window._v2_configure_cloud_runtime(active, account_id=user.user_id, org_id="local", project_id="project-1",
        authorized_project_ids=tuple(user.project_ids), scope_factory=CloudScope)
    monkeypatch.setattr(window, "_v2_request_authoritative_view",
        type(window)._v2_request_authoritative_view.__get__(window))
    window._v2_view_mode = ViewMode.COST_CODE
    window.resize(1280, 720)
    window.show()
    assert window._current_user_id() == user.user_id
    assert window._v2_prefetch_business_permissions(tuple(user.project_ids))
    assert window._v2_request_authoritative_view(ViewMode.COST_CODE)
    qtbot.waitUntil(lambda: persisted.get("phase") == "saved", timeout=15000)
    scope = window._v2_cloud_scope_for_mode(ViewMode.COST_CODE)
    snapshot = window._v2_cloud_authority_state.current(scope)
    assert snapshot and snapshot.state == "ready" and window._v2_cloud_grid_installation is not None
    state = CloudAuthorityState()
    other = state.load(peer, scope, generation=state.begin(scope))
    assert (other.revision, other.content_hash, other.event_sequence, other.rows, other.presentation) == (
        snapshot.revision, snapshot.content_hash, snapshot.event_sequence, snapshot.rows, snapshot.presentation)
    saved = store.load(org_id="local", user_id=user.user_id, project_id="project-1")
    assert saved["phase"] == "saved"
    assert saved["displayed_content_hash"] == other.content_hash
    assert other.presentation["metadata"]["component_revisions"]["financial_ledger"] == saved["published_revision"]
    return snapshot


def _choose_accounting_decisions(dialog, *, target_scale):
    from PyQt6.QtCore import QItemSelectionModel

    dialog.editor_box.setChecked(True)
    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
    dialog.left.selectionModel().select(dialog.left_model.index(1, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    editor = dialog.decision_editor
    editor.basis.setCurrentIndex(editor.basis.findData("custom" if target_scale else "ledger"))
    if target_scale:
        editor.custom.setText("90.00")
        assert editor.allocations.rowCount() == 1
        editor.allocations.item(0, 1).setText("90.00")
    editor.buttons["confirm" if target_scale else "no_match"].click()
    if target_scale:
        # Explicit exclusions keep ambiguous and foreign rows in the ledger;
        # they are not silently dropped by the accounting adapter.
        for index in range(2, dialog.left_model.rowCount()):
            dialog.left.setCurrentIndex(dialog.left_model.index(index, 0))
            editor.buttons["exclude"].click()


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_real_qt_private_decisions_preview_atomic_accounting_and_display(qtbot, main_window, postgres_dsn, tmp_path, monkeypatch, record_property):
    test_file_mapping_private_reopen_then_accounting_reaches_postgres(
        qtbot, main_window, postgres_dsn, tmp_path, monkeypatch, False, record_property, decision_accounting=True)


def _reopen_published_in_new_session(qtbot, window, previous_store, user, tmp_path, monkeypatch, warnings):
    previous = previous_store.load(org_id="local", user_id=user.user_id, project_id="project-1")
    # Reopening after a normal idle interval must renew the existing lease;
    # expiry cannot mark stale permission as current or strand completion.
    window._v2_permission_snapshot_binding["expires_at"] = 0.0
    fresh = LedgerDraftStore(root=tmp_path / "fresh-session")
    persisted = _observe_saved_phase(monkeypatch, fresh)
    monkeypatch.setattr(window, "_v2_financial_ledger_store", lambda: fresh)
    assert fresh.load(org_id="local", user_id=user.user_id, project_id="project-1") is None
    window._v2_top_toolbar.btn_ledger_reopen.click()
    qtbot.waitUntil(lambda: hasattr(window, "_v2_financial_ledger_dialog") or bool(warnings), timeout=10000)
    assert not warnings
    reopened = window._v2_financial_ledger_dialog
    assert reopened.draft["published_revision"] == previous["published_revision"]
    assert reopened.draft["published_lines"] == previous["published_lines"]
    assert reopened.draft["published_decisions"] == previous["published_decisions"]
    assert reopened.draft["published_decisions"]
    assert not reopened.next_button.isEnabled()
    try:
        qtbot.waitUntil(lambda: persisted.get("phase") == "saved", timeout=15000)
    except Exception:
        import time
        binding = window.__dict__.get("_v2_permission_snapshot_binding") or {}
        print({"reopen_phase": persisted.get("phase"),
            "permission_state": window.__dict__.get("_v2_permission_snapshot_state"),
            "permission_lease_current": time.monotonic() < float(binding.get("expires_at") or 0),
            "dialog_complete": reopened.draft.get("complete"),
            "dialog_revision": reopened.draft.get("published_revision")})
        raise
    assert fresh.load(org_id="local", user_id=user.user_id, project_id="project-1")["phase"] == "saved"
    reopened.close()


def _account_target_scale(qtbot, window, http, repository, user, store, tmp_path, monkeypatch,
                          warnings, path, original_file, record_property, read_only_state):
    from decimal import Decimal

    from tests.test_projection_replay_postgres import _business_hashes

    async def isolation():
        async with repository._pool.connection() as conn:
            foreign = await (await conn.execute("select row_id,recognized_project_id,split_amount from business_flow_projection_leaf_rows "
                "where is_leaf and recognized_project_id<>'project-1' order by row_id")).fetchall()
            facts = await (await conn.execute("select project_id,values from business_project_financial_current_read "
                "where project_id<>'project-1' order by project_id")).fetchall()
        return foreign, facts, await _business_hashes(repository, ("source_transactions",))
    before = http.portal.call(isolation)
    assert len(before[0]) == 39000 and len(before[1]) == 437
    closed = window._v2_financial_ledger_dialog
    window._v2_top_toolbar.btn_ledger_reopen.click()
    qtbot.waitUntil(lambda: window._v2_financial_ledger_dialog is not closed or bool(warnings), timeout=10000)
    assert not warnings
    dialog = window._v2_financial_ledger_dialog
    expected_amounts = {leaf: Decimal("90") if group.vendor_id == "recipient" else Decimal("80")
                       for group in dialog.groups if group.flow_no == "FLOW-001" for leaf in group.leaf_ids}
    assert len(expected_amounts) == 2 and sorted(expected_amounts.values()) == [Decimal("80"), Decimal("90")]
    _choose_accounting_decisions(dialog, target_scale=True)
    assert not warnings and len(dialog.match_decisions) == 6 and dialog.next_button.isEnabled()
    preview_state = http.portal.call(read_only_state)
    previews = []
    confirm_preview = window._v2_ledger_accounting_preview
    # Hold at the real user confirmation boundary. Preview and commit are
    # separate operations; neither is allowed to consume the other's wait.
    monkeypatch.setattr(window, "_v2_ledger_accounting_preview", lambda *args: previews.append(args))
    persisted = _observe_saved_phase(monkeypatch, store)
    dialog.next_button.click()
    qtbot.waitUntil(lambda: bool(previews) or bool(warnings), timeout=15000)
    assert not warnings and len(previews) == 1
    assert http.portal.call(read_only_state) == preview_state
    assert not previews[0][2]["blocked"]
    assert persisted.get("phase") != "committed"
    confirm_preview(*previews[0])
    qtbot.waitUntil(lambda: persisted.get("phase") == "committed" or bool(warnings), timeout=15000)
    assert not warnings and store.load(org_id="local", user_id=user.user_id, project_id="project-1")["phase"] == "committed"
    assert path.read_bytes() == original_file
    dialog.close()
    snapshot = _display_ledger_terminal(qtbot, window, http, repository, user, store, tmp_path, monkeypatch)
    assert http.portal.call(isolation) == before
    async def amounts():
        async with repository._pool.connection() as conn:
            rows = await (await conn.execute("select row_id,split_amount from business_flow_projection_leaf_rows "
                "where record_key='ledger-scale:00000' and is_leaf")).fetchall()
            return {row["row_id"]: Decimal(row["split_amount"]) for row in rows}
    assert http.portal.call(amounts) == expected_amounts
    saved = store.load(org_id="local", user_id=user.user_id, project_id="project-1")
    assert len(saved["published_lines"]) == 7 and len(saved["published_decisions"]) == 6
    assert sum(d["action"] == "exclude" for d in saved["published_decisions"]) == 5
    record_property("accounted_scope", "39998 source parents / 40000 leaves; 438 active projects; one local leaf 80 to 90; sibling remains 80; 437 project facts unchanged")
    record_property("displayed_content_hash", snapshot.content_hash)
    record_property("displayed_event_sequence", snapshot.event_sequence)
    _reopen_published_in_new_session(qtbot, window, store, user, tmp_path, monkeypatch, warnings)
