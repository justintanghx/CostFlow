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
            try:
                for view in ("cost_code", "supplier", "fee_category", "cost_summary_detail"):
                    rows, _, _ = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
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
                        assert edited[-1][-1] == "contract-child"
                        assert model.data(index, Qt.ItemDataRole.DisplayRole) == labels[0]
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
    finally:
        provider.close()
