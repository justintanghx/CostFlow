"""Project profile edits through the real grid, HTTP API and isolated PostgreSQL."""
import asyncio
import json
import uuid
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QLineEdit

from business_api.app import create_app
from business_api.change_events import PostgresChangeEventStore
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from costflow.services.cloud_runtime import (
    CloudRuntimeConflictError,
    CloudRuntimeError,
    CloudScope,
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    MutationCommand,
    SessionReady,
    VerifiedSnapshotStore,
)
from costflow.views.grid_columns import ViewMode
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_cloud_view_authority import _wait_until
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("mode", [ViewMode.COST_SUMMARY, ViewMode.PROJECT_INFO])
@pytest.mark.parametrize("entry", ["model", "keyboard", "navigate", "toolbar", "scope"])
def test_profile_grid_edits_survive_navigation(loaded_window, qapp, postgres_dsn, tmp_path, monkeypatch, mode, entry):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    user = UserContext(user_id="profile-edit-test", role="super_admin")
    limited = UserContext(user_id="limited-editor", role="editor", project_ids=["other-project"])

    class Auth:
        async def user_from_bearer(self, token):
            return limited if token == limited.user_id else user

    repository = PostgresBusinessRepository(postgres_dsn)
    app = create_app(
        _settings(), auth_backend=Auth(), repository=repository,
        session_checker=FakeSessionChecker(), read_model_provider=PostgresReadModelProvider(postgres_dsn),
        change_event_store=PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool),
    )

    async def seed():
        await _seed(repository, seed_profile=False)
        async with repository._pool.connection() as conn:
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                               "values('local','other-project','Other Project')")
            await conn.execute("insert into cloud_project_profile(org_id,project_id,project_type,cost_owner,latest_progress,revision) "
                               "values('local','project-1','Community','Community','Original',3),"
                               "('local','other-project','ADU','Other Owner','Other Progress',7)")
            async with conn.cursor() as cur:
                # Establish the same one-time supplier initialization as the
                # production worker before taking the financial baseline.
                from business_api.supplier_retirement import ensure_supplier_retirement

                await ensure_supplier_retirement(cur)
                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1", "other-project"]})

    async def profile():
        async with repository._pool.connection() as conn:
            return await (await conn.execute(
                "select project_type,cost_owner,latest_progress,area_type,house_type,floor_count,main_living_area,revision "
                "from cloud_project_profile where project_id='project-1'"
            )).fetchone()

    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        http.portal.call(seed)
        mutation_responses = []
        commands = []

        def capture_response(response):
            if "/mutations" in response.request.url.path:
                response.read()
                mutation_responses.append((response.request.url.path, response.status_code, response.json()))
                if response.request.url.path == "/mutations" and response.status_code == 200:
                    commands.append(MutationCommand(**json.loads(response.request.content)))

        http.event_hooks["response"].append(capture_response)

        def client(name, actor=user):
            def ready():
                return SessionReady(actor.user_id, name, True)
            return HttpCloudRuntime(HttpxCloudRuntimeAdapter(
                base_url="http://testserver", token_provider=lambda: actor.user_id,
                session_id_provider=lambda: name, session_registrar=ready,
                session_ready_provider=ready, client=http, project_facts_schema="project_facts.v3",
            ), cache=VerifiedSnapshotStore(tmp_path / (name + ".sqlite")))

        runtime = client("first")
        independent = client("second")
        scope = CloudScope(user.user_id, "local", "__org__", "project_info")
        independent.load_authoritative_snapshot(scope)
        w = loaded_window
        monkeypatch.setattr(w, "_v2_ensure_cloud_change_listener", lambda *_: None)
        w._v2_configure_cloud_runtime(runtime, account_id=user.user_id, org_id="local",
                                     project_id="__org__", scope_factory=CloudScope)
        w._v2_view_mode = mode
        w.resize(1280, 720)
        w.show()
        assert w._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: w._v2_cloud_snapshot is not None), w.lbl_table_hint.text()

        changes = [("project_type", "SFH"), ("cost_owner", "Updated Owner"),
                   ("latest_progress", "Updated Progress"), ("area_type", "living_area")]
        if mode == ViewMode.PROJECT_INFO:
            changes.extend((("house_type", "3B2B"), ("floor_count", 2), ("main_living_area", 1200)))
        if entry != "model":
            changes = changes[:3]
        for field, value in changes:
            prefix = "summary_" if mode == ViewMode.COST_SUMMARY else "project_info_"
            def editable_cell(prefix=prefix, field=field):
                # A queued authoritative repaint may reorder the same model.
                # Resolve the intended project after processing those events,
                # never carry a numeric row index across the readiness wait.
                model = w._v2_dyn_grid.grid_model()
                identity = "project_id" if mode == ViewMode.PROJECT_INFO else "summary_project_id"
                row = next((i for i, r in enumerate(model.rows())
                            if r.raw_cells.get(identity) == "project-1"), None)
                col = next((i for i, c in enumerate(model.columns()) if c.key == prefix + field), None)
                if row is None or col is None or not model.flags(model.index(row, col)) & Qt.ItemFlag.ItemIsEditable:
                    return None
                return model, row, col
            assert _wait_until(qapp, lambda: editable_cell() is not None), (field, w.lbl_table_hint.text())
            model, row, col = editable_cell()
            if entry == "model":
                assert model.setData(model.index(row, col), value, Qt.ItemDataRole.EditRole)
            else:
                grid = w._v2_dyn_grid
                index = model.index(row, col)
                grid.scrollTo(index)
                grid.setCurrentIndex(index)
                grid.setFocus()
                grid.edit(index)
                qapp.processEvents()
                editor = qapp.focusWidget()
                assert isinstance(editor, QLineEdit), type(editor)
                if entry == "keyboard" and field == "project_type":
                    before = http.portal.call(profile)
                    editor.selectAll()
                    QTest.keyClicks(editor, "Discarded edit")
                    QTest.keyClick(editor, Qt.Key.Key_Escape)
                    grid.commit_active_editor()
                    assert not commands
                    assert http.portal.call(profile) == before
                    grid.edit(index)
                    qapp.processEvents()
                    editor = qapp.focusWidget()
                    assert isinstance(editor, QLineEdit)
                editor.selectAll()
                QTest.keyClicks(editor, str(value))
                if entry == "keyboard":
                    QTest.keyClick(editor, Qt.Key.Key_Return)
                else:
                    target = "project_info" if mode == ViewMode.COST_SUMMARY else "cost_summary"
                    if entry == "navigate":
                        QTest.mouseClick(w._v2_primary_sidebar._buttons[target], Qt.MouseButton.LeftButton)
                    elif entry == "toolbar":
                        w._v2_on_view_mode_changed(ViewMode(target))
                    else:
                        w._nav_apply_scoped(None, target)
                qapp.processEvents()
            assert _wait_until(qapp, lambda: not any(worker.isRunning() for worker in w._v2_cloud_workers), timeout=10)
            assert _wait_until(qapp, lambda: w._v2_cloud_active_mutation is None), w.lbl_table_hint.text()
            assert http.portal.call(profile)[field] == value, (w.lbl_table_hint.text(), mutation_responses)
            publication = http.portal.call(repository.run_queued_compute_jobs)
            assert all(item.status == "succeeded" for item in publication.items), publication

            w._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
            assert _wait_until(qapp, lambda: w._v2_cloud_snapshot is not None and w._v2_cloud_snapshot.scope.view_key == "cost_summary"), w.lbl_table_hint.text()
            w._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
            assert _wait_until(qapp, lambda: w._v2_cloud_snapshot is not None and w._v2_cloud_snapshot.scope.view_key == "project_info")
            def displayed_value(field=field, value=value):
                rows = w._v2_dyn_grid.grid_model().rows()
                return next(((r.raw_cells if field == "area_type" or isinstance(value, int) else r.cells)["project_info_" + field] for r in rows
                             if r.raw_cells.get("project_id") == "project-1"), None)
            assert _wait_until(qapp, lambda value=value: displayed_value() == value), (field, w.lbl_table_hint.text())
            other = independent.revalidate_authoritative_snapshot(scope)
            other_row = next(r for r in other.payload["rows"] if r["entity_id"] == "project-1")
            assert other_row["values"]["project_info_" + field] == value
            # The profile ACK can precede the financial publication event.
            # Compare both clients after they read that same final generation.
            runtime.revalidate_authoritative_snapshot(scope)
            assert w._v2_request_authoritative_view()
            assert _wait_until(qapp, lambda expected_hash=other.manifest.content_hash:
                              w._v2_cloud_snapshot is not None
                              and expected_hash == w._v2_cloud_snapshot.content_hash), w.lbl_table_hint.text()
            if mode == ViewMode.COST_SUMMARY:
                w._v2_on_view_mode_changed(mode)
                assert _wait_until(qapp, lambda: w._v2_cloud_snapshot is not None and w._v2_cloud_snapshot.scope.view_key == "cost_summary"), w.lbl_table_hint.text()

        final = http.portal.call(profile)
        assert final["revision"] == 3 + len(changes)
        # Repeating the exact successful operation is idempotent. A new
        # operation with its old version is a conflict, never an overwrite.
        first = commands[0]
        independent.submit_mutation(first)
        identity = uuid.uuid4().hex
        with pytest.raises(CloudRuntimeConflictError):
            independent.submit_mutation(replace(first, idempotency_key=identity, client_mutation_id=identity))
        with pytest.raises(CloudRuntimeError) as forbidden:
            client("limited", limited).submit_mutation(replace(first, expected_revision=str(final["revision"]),
                idempotency_key=uuid.uuid4().hex, client_mutation_id=uuid.uuid4().hex))
        assert forbidden.value.status_code == 403
        assert http.portal.call(profile) == final
        other = independent.revalidate_authoritative_snapshot(scope)
        untouched = next(r for r in other.payload["rows"] if r["entity_id"] == "other-project")
        assert untouched["values"]["project_info_cost_owner"] == "Other Owner"
        assert untouched["field_revisions"]["project_info_cost_owner"] == 7
