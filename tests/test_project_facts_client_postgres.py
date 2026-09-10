"""Real PostgreSQL publication through HTTP, runtime cache and desktop widgets."""

import json
import uuid
from dataclasses import replace
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QStyleOptionViewItem

from business_api.app import create_app
from business_api.authority_jobs import fingerprint_source_rows
from business_api.config import Settings
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.services.cloud_runtime import (
    CloudScope,
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    SessionReady,
    VerifiedSnapshotStore,
)
from costflow.services.cloud_view_authority import validate_view_snapshot
from costflow.views.grid import Grid
from costflow.views.grid_columns import ViewMode
from tests.test_analysis_projection_read_model import _Auth
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_cloud_runtime import _Protector
from tests.test_payment_widget_sparse_payload import _visible_exports
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


def test_real_project_facts_http_runtime_cache_and_qt_views(postgres_dsn, tmp_path, qapp):
    async def prepare():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    # This fixture's project/code allocations are hand-entered,
                    # not derivable from its sparse raw Ramp source. Persist that
                    # input authority before exercising a real rebuild cycle.
                    await cur.execute("""insert into split_rows(org_id,row_id,record_id,record_key,
                        parent_row_id,level,sort_order,project_name,cost_code,split_amount,
                        recognized_project_id,recognized_project_name,recognized_project_state,
                        recognized_cost_code,recognized_cost_code_desc,recognized_cost_code_state,
                        is_user_modified,updated_at,revision)
                        select org_id,row_id,record_id,record_key,parent_row_id,level,sort_order,
                        project_name,cost_code,split_amount,recognized_project_id,recognized_project_name,'user',
                        recognized_cost_code,recognized_cost_code_desc,'user',1,0,1
                        from business_flow_projection_leaf_rows where record_key like 'published-%%'""")
                    await cur.execute("update business_flow_projection_leaf_rows set is_user_modified=true "
                                      "where record_key like 'published-%%'")
                    await cur.execute("insert into cloud_project_profile(org_id,project_id,main_living_area,main_garage_area) "
                                      "values('local','project-1',80,20)")
                    await cur.execute("insert into cloud_project_budget_versions(org_id,project_id,version_id,budget_amount,"
                                      "snapshot_json,column_label_map_json,recognized_json) values('local','project-1','budget-1',100,%s,%s,%s)",
                                      (json.dumps({"values": [["01-01-0010", "Labor quantity", 4, "SF", 25, 100]]}),
                                       json.dumps({"0": "cost_code", "1": "item", "2": "quantity", "3": "unit", "4": "unit_price", "5": "budget"}),
                                       json.dumps({"0": {"cost_code": "01-01-0010 Labor"}})))
                    await cur.execute("update source_transactions set sw_cost_code='RAW source code' where source_key='ramp'")
                    await fingerprint_source_rows(cur, {"job_id": uuid.uuid4().hex, "source_key": "ramp"})
                    await cur.execute("insert into cloud_contract_ledger(id,org_id,contract_name,project_id,contract_amount,vendor_id) "
                                      "values('contract-child','local','Labor agreement','project-1',50,'A')")
                    await cur.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,scope_cost_code,split_amount,project_id) "
                                      "values('line-child','local','contract-child','01-01-0010',50,'project-1')")
                    await cur.execute("insert into business_contract_attribution_rows(org_id,row_id,project_id,contract_ids_json,output_revision) "
                                      "values('local','published-1-0','project-1','[\"contract-child\"]',1)")
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
        finally:
            await repository._pool.close()
    _run_async(prepare())
    provider = PostgresReadModelProvider(postgres_dsn)
    provider.user_column_preferences = lambda *, user_id, view_key: {
        "revision": 1, "preferences": {"owner": user_id, "view": view_key}}
    app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0", supabase_url="http://kong:8000",
                              supabase_anon_key="anon"), auth_backend=_Auth(), read_model_provider=provider)
    reads = []
    @app.middleware("http")
    async def record_reads(request, call_next):
        reads.append(request.url.path)
        return await call_next(request)
    try:
        with TestClient(app) as client:
            adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", token_provider=lambda: "user-1",
                session_id_provider=lambda: "session", session_registrar=lambda: SessionReady("user-1", "session", True),
                client=client)
            cache = VerifiedSnapshotStore(tmp_path / "http-facts.sqlite", protector=_Protector())
            runtime = HttpCloudRuntime(adapter, cache=cache, authorized_project_ids=("project-1",))
            scope = CloudScope("user-1", "local", "project-1", "cost_code")
            snapshots = {}
            for view in ("cost_code", "supplier", "fee_category", "cost_summary_detail", "payment"):
                current_scope = replace(scope, view_key=view)
                envelope = runtime.load_authoritative_snapshot(current_scope)
                snapshots[view] = validate_view_snapshot(envelope, expected_scope=current_scope)
                assert snapshots[view].state == "ready"
                assert snapshots[view].preferences["owner"] == "user-1"
                assert snapshots[view].source_manifest is not None
            assert reads.count("/runtime/snapshots/manifest") == 1
            assert reads.count("/runtime/snapshots") == 1
            assert len({snapshot.source_manifest.content_hash for snapshot in snapshots.values()}) == 1
            with cache._connect() as conn:
                assert conn.execute("select count(*) from verified_snapshots").fetchone()[0] == 1
            grid = Grid()
            allocation_commands = []
            try:
                for view in ("cost_code", "supplier", "fee_category", "cost_summary_detail"):
                    rows, _, row_metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
                        SimpleNamespace(_v2_hidden_keys=set()), snapshots[view], ViewMode(view))
                    grid.apply_state(rows=rows, mode=ViewMode(view))
                    grid.resize(1000, 500)
                    grid.show()
                    qapp.processEvents()
                    assert grid.isVisible() and grid.grid_model().rowCount() == len(rows) > 0
                    if view == "cost_code":
                        header = next(row for row in rows if row.row_id == "scope:01-01-0010")
                        assert header.cells["bg_qty"] in {"4.0", "4.00"}
                        assert header.cells["bg_unit"] == "SF" and header.cells["bg_price"] == "25.00"
                        detail = next(row for row in rows if row.source_row_id == "published-1-0")
                        assert detail.cells["sw_cost_code"] == "RAW source code"
                        assert "sw_cost_code" not in detail.cell_backgrounds
                        assert "sw_cost_code" not in detail.tooltips
                        assert "Labor agreement" in detail.cells["attributed_contract"]
                        assert detail.raw_cells["contract_ids"] == ["contract-child"]
                        model = grid.grid_model()
                        unassigned = next(row for row in rows if row.source_row_id == "published-1-1")
                        index = model.index(rows.index(unassigned), next(i for i, column in enumerate(model.columns())
                                                                   if column.key == "attributed_contract"))
                        editor = grid.itemDelegate().createEditor(grid, QStyleOptionViewItem(), index)
                        labels = [editor._list.item(i).text() for i in range(editor._list.count())]
                        assert len(labels) == 1 and "Labor agreement" in labels[0]
                        edited = []
                        grid.cellEdited.connect(lambda *args, target=edited: target.append(args))
                        editor.set_value(labels[0])
                        grid.itemDelegate().setModelData(editor, model, index)
                        assert edited[-1][-1] == "line-child"
                        assert model.data(index, Qt.ItemDataRole.DisplayRole) == labels[0]
                        host = SimpleNamespace(_v2_cloud_runtime_instance=lambda: runtime, _v2_dyn_grid=grid)
                        assert CloudAuthorityMixin._v2_submit_authoritative_cell_edit(
                            host, unassigned.row_id, "attributed_contract", "", edited[-1][-1],
                            authority_snapshot=snapshots[view], authority_meta=row_metadata[unassigned.row_id],
                            authority_mode=ViewMode.COST_CODE, commands_out=allocation_commands)
                        assert len(allocation_commands) == 1
                        assert allocation_commands[0].payload["expected_allocation_revision"] == 1
                    elif view == "cost_summary_detail":
                        from costflow.views.presenter import build_footer_row
                        assert rows[0].cells["csd_code"] == "01-00-0000 General"
                        footer = build_footer_row(rows, grid.grid_model().columns(), ViewMode(view))
                        grid.set_footer_row(footer)
                        assert footer.raw_cells["csd_building_budget"] == 1
                        assert footer.raw_cells["csd_living_budget"] == 1.25
                        assert footer.raw_cells["csd_building_cost"] == footer.raw_cells["csd_cost"] / 100
                        assert footer.raw_cells["csd_living_cost"] == footer.raw_cells["csd_cost"] / 80
                exported = _visible_exports(snapshots["payment"].presentation["widget_payload"], qapp)
                assert set(exported) == {"month", "week", "half_month", "quarter"}
                widget = snapshots["payment"].presentation["widget_payload"]
                assert widget["budget_total_by_project"]["project-1"] == 100
                financial = snapshots["payment"].payload["presentation"]["metadata"]["financial_contract"]
                assert widget["incurred_total_by_project"]["project-1"] == financial["metrics"]["incurred_cost"]
            finally:
                grid.close()
                grid.deleteLater()
                qapp.processEvents()
            # Independent caches observe the same revised leaf content after
            # explicit refresh; the sibling source remains unchanged.
            second_cache = VerifiedSnapshotStore(tmp_path / "second-client.sqlite", protector=_Protector())
            second_runtime = HttpCloudRuntime(adapter, cache=second_cache, authorized_project_ids=("project-1",))
            before = second_runtime.load_authoritative_snapshot(scope)

            async def edit_leaf_and_publish():
                from business_api.models import UserContext
                from tests.test_master_edit_history_postgres import _commit

                repository = PostgresBusinessRepository(postgres_dsn)
                try:
                    async with repository._pool.connection() as connection:
                        async with connection.cursor() as cur:
                            await cur.execute("insert into business_revisions(entity_key,revision) values"
                                              "('split_row:published-1-0',1),('split_row:published-1-1',1) on conflict do nothing")
                    command = allocation_commands[0]
                    await _commit(repository, UserContext(user_id="leaf-editor", role="super_admin"),
                                  command.entity_type, command.entity_id, operation=command.operation,
                                  revision=int(command.expected_revision), payload=command.payload)
                    await _commit(repository, UserContext(user_id="leaf-editor", role="super_admin"),
                                  "split_row", "published-1-0", operation="update", revision=1,
                                  payload={"project_id": "project-1", "field_key": "remark", "new_value": "Only this leaf"})
                    jobs = await repository.run_queued_compute_jobs(max_jobs=50)
                    assert jobs.items and all(item.status == "succeeded" for item in jobs.items), jobs
                finally:
                    await repository._pool.close()

            _run_async(edit_leaf_and_publish())
            from business_api.postgres_read_models import (
                _decode_flow_inventory_values,
                _flow_details_content_hash,
            )
            from costflow.services.cloud_runtime import _canonical_flow_row_bytes
            from costflow.services.runtime_presentation import flow_display_aliases

            inventories = []
            original_inventory = provider._flow_content_inventory
            def capture_inventory(*args, **kwargs):
                result = original_inventory(*args, **kwargs)
                inventories.extend(result[2])
                return result
            provider._flow_content_inventory = capture_inventory
            complete_flow = provider.flow_projection(project_ids=("project-1",), limit=200)
            assert not complete_flow["has_more"]
            scoped_row = next(row for row in complete_flow["details"] if row["row_id"] == "published-1-0")
            assert scoped_row["record_row_ids"] == ["published-1-0", "published-1-1"]
            from business_api.runtime_snapshots import normalize_runtime_snapshot
            normalized_flow = normalize_runtime_snapshot("flow", complete_flow)
            normalized_row = next(row for row in normalized_flow["rows"] if row["row_key"] == "published-1-0")
            assert normalized_row["field_mutations"]["flow_amount"]["payload"]["affected_row_ids"] == scoped_row["record_row_ids"]
            for row_id, _, serialized in inventories:
                row = next(item for item in complete_flow["details"] if item["row_id"] == row_id)
                native_values = _decode_flow_inventory_values(serialized)
                client_values = _decode_flow_inventory_values(_canonical_flow_row_bytes({**row, **flow_display_aliases(row)}).decode())
                assert native_values == client_values
            assert complete_flow["full_content_hash"] == _flow_details_content_hash(complete_flow["details"])
            assert next(row for row in complete_flow["details"] if row["row_id"] == "published-1-1")["allocation_line_id"] == "line-child"
            revisions = []
            for independent_runtime in (runtime, second_runtime):
                independent_runtime.invalidate_snapshot(scope)
                fresh = independent_runtime.load_authoritative_snapshot(scope)
                assert fresh.manifest.revision != before.manifest.revision
                revisions.append((fresh.manifest.revision, fresh.manifest.content_hash))
                validated = validate_view_snapshot(fresh, expected_scope=scope)
                refreshed_rows, _, _ = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
                    SimpleNamespace(_v2_hidden_keys=set()), validated, ViewMode.COST_CODE)
                selected = next(row for row in refreshed_rows if row.source_row_id == "published-1-0")
                sibling = next(row for row in refreshed_rows if row.source_row_id == "published-1-1")
                assert selected.raw_cells["remark"] == "Only this leaf"
                assert sibling.raw_cells["remark"] != "Only this leaf"
                assert sibling.raw_cells["allocation_line_id"] == "line-child"
                assert sibling.raw_cells["contract_ids"] == ["contract-child"]
                assert selected.raw_cells["allocation_line_id"] == ""
            assert revisions[0] == revisions[1]
    finally:
        provider.close()
