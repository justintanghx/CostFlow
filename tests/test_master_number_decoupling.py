from openpyxl import Workbook

from costflow.db import MasterDataMirrorDAO, SyncQueueDAO, open_db
from costflow.master_data_sync import (
    LOCAL_ORG_ID,
    FlowRecognitionService,
    load_projects_from_db,
    load_vendors_from_db,
)
from costflow.project_map import ProjectIndex, VendorIndex, load_projects, make_project, make_vendor
from costflow.schema import record_id_for_key
from costflow.services.indicator_views import area_unit_rates_for_project
from costflow.services.payment_timeline import aggregate_monthly_payments
from costflow.services.sync_engine import SyncEngine
from costflow.views.grid_columns import ViewMode
from costflow.views.metrics_view import build_building_matrix


class _PushCloud:
    is_configured = True
    is_logged_in = True

    def __init__(self):
        self.pushed = []

    def push_rows(self, table, rows):
        self.pushed.append((table, [dict(r) for r in rows]))
        return len(rows)

    def push_local_changes(self, progress=None):
        return 0


def test_project_number_edit_skips_full_refresh_and_split_rewrite(main_window, monkeypatch):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models
    from costflow.services.ports import PermissionCheck

    window = main_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(
        LOCAL_ORG_ID,
        "project-uid",
        "100 Main St",
        project_number="S0500",
    )
    db.execute(
        "INSERT INTO split_rows(row_id, record_id, record_key, level, sort_order, "
        "project_name, recognized_project_id, recognized_project_name, split_amount, "
        "updated_at, org_id, revision, is_deleted) "
        "VALUES('rk-1-L0', ?, 'rk-1', 0, 0, '100 Main St', 'project-uid', "
        "'100 Main St', 123.0, '1.0', 'local', 1, 0)",
        (record_id_for_key("rk-1"),),
    )
    db.execute(
        "INSERT INTO cloud_project_budget_tabs(org_id, project_id, tab_alias, tab_order, "
        "created_at, updated_at, revision, is_deleted) "
        "VALUES('local', 'project-uid', 'Budget A', 1, '1.0', '1.0', 1, 0)"
    )
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    monkeypatch.setattr(window, "_v2_business_api_mode", lambda: True)
    monkeypatch.setattr(window, "_current_user_id", lambda: "master-number-test-user")
    monkeypatch.setattr(
        window,
        "_v2_permission_decision",
        lambda *_args, **_kwargs: PermissionCheck(True, "test authority"),
    )
    after_calls = []
    monkeypatch.setattr(window, "_v2_after_master_data_changed", lambda: after_calls.append(True))
    refresh_hints = []
    monkeypatch.setattr(
        window,
        "_v2_apply_master_edit_refresh_hint",
        lambda hint, *, changed: refresh_hints.append((hint, changed)),
    )
    authoritative = {
        "project_uid": "project-uid",
        "project_number": "S0500",
        "project_name": "100 Main St",
        "explicit_parent_uid": "",
        "revision": 3,
    }
    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_projects(self):
            return {"payload": [dict(authoritative)]}

        def commit_mutation(self, payload):
            commits.append(payload)
            authoritative["project_number"] = payload["payload"]["new_value"]
            authoritative["revision"] = 4
            return {"ok": True, "revision": 4}

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )
    before_split = [
        dict(row)
        for row in db.fetchall(
            "SELECT row_id, recognized_project_id, recognized_project_name, split_amount, "
            "COALESCE(is_deleted,0) AS is_deleted FROM split_rows ORDER BY row_id"
        )
    ]

    window._v2_on_cell_edited(
        "project-info-project-uid",
        "project_info_project_id",
        "S0500",
        "S0999",
    )

    assert after_calls == []
    assert refresh_hints == [("current_row_only", True)]
    assert authoritative["project_uid"] == "project-uid"
    assert authoritative["project_number"] == "S0999"
    assert commits[0]["entity_id"] == "project-uid"
    assert commits[0]["payload"] == {
        "field_key": "project_info_project_id",
        "new_value": "S0999",
        "source_window": "project_info",
    }
    assert [
        (row["project_id"], row["project_number"], row["project_name"])
        for row in dao.list_projects(LOCAL_ORG_ID)
    ] == [("project-uid", "S0500", "100 Main St")]
    assert [
        dict(row)
        for row in db.fetchall(
            "SELECT row_id, recognized_project_id, recognized_project_name, split_amount, "
            "COALESCE(is_deleted,0) AS is_deleted FROM split_rows ORDER BY row_id"
        )
    ] == before_split
    budget_tabs = db.fetchall(
        "SELECT project_id, COALESCE(is_deleted,0) AS is_deleted "
        "FROM cloud_project_budget_tabs ORDER BY project_id"
    )
    assert [(row["project_id"], row["is_deleted"]) for row in budget_tabs] == [("project-uid", 0)]


def test_replace_projects_keeps_hidden_uid_for_same_name_number_change(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(
        LOCAL_ORG_ID,
        "project-uid",
        "100 Main St",
        project_number="S0500",
        source="import",
    )
    db.execute(
        "INSERT INTO cloud_project_profile(org_id, project_id, main_living_area, updated_at, "
        "revision, is_deleted) VALUES('local','project-uid',120.0,'1.0',1,0)"
    )
    db.set_outbox_enabled(True)
    db.execute("DELETE FROM sync_queue")

    dao.replace_projects(
        LOCAL_ORG_ID,
        [make_project("S0999", "100 Main St", project_number="S0999")],
        import_batch_id="batch-2",
        source_file_hash="hash-2",
    )

    rows = dao.list_projects(LOCAL_ORG_ID, include_deleted=True)
    assert [
        (row["project_id"], row["project_number"], row["project_name"], int(row["is_deleted"] or 0))
        for row in rows
    ] == [("project-uid", "S0999", "100 Main St", 0)]
    profile = db.fetchall(
        "SELECT project_id, COALESCE(is_deleted,0) AS is_deleted FROM cloud_project_profile"
    )
    assert [(row["project_id"], row["is_deleted"]) for row in profile] == [("project-uid", 0)]
    pending = db.fetchall(
        "SELECT entity_type, entity_key, action FROM sync_queue WHERE status='pending'"
    )
    assert not any(
        row["entity_type"] == "project_master"
        and row["entity_key"] == "project-uid"
        and row["action"] == "delete"
        for row in pending
    )
    assert not any(
        "S0500" in str(row["entity_key"]) or "S0999" in str(row["entity_key"]) for row in pending
    )
    db.close()


def test_project_workbook_number_is_not_loaded_as_hidden_uid(tmp_path):
    path = tmp_path / "projects.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Project"
    sheet.append(["Project ID", "Project Name"])
    sheet.append(["S0062", "560 Madrone Ave"])
    workbook.save(path)

    projects = load_projects(str(path), "").all

    assert len(projects) == 1
    assert projects[0].project_id == ""
    assert projects[0].project_number == "S0062"
    assert projects[0].name == "560 Madrone Ave"


def test_project_upsert_generates_opaque_uid_and_preserves_parent_metadata(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    generated = dao.upsert_project(
        LOCAL_ORG_ID,
        "",
        "560 Madrone Ave",
        parent_id="parent-hidden-uid",
        project_number="S0062",
    )
    assert generated.startswith("project-")
    assert generated != "S0062"

    dao.upsert_project(
        LOCAL_ORG_ID,
        generated,
        "560 Madrone Ave",
        project_number="S0999",
    )
    row = dao.list_projects(LOCAL_ORG_ID)[0]
    assert row["project_id"] == generated
    assert row["project_number"] == "S0999"
    assert '"parent_id": "parent-hidden-uid"' in row["raw_json"]
    db.close()


def test_project_number_token_stays_unmatched_but_project_name_still_resolves(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(
        LOCAL_ORG_ID,
        "project-uid",
        "100 Main St",
        project_number="S0999",
    )
    service = FlowRecognitionService.from_indexes(load_projects_from_db(db), VendorIndex([]))

    number_only = service.recognize_project({"source_project_token": "S0999"})
    by_name = service.recognize_project({"sw_project_addr": "100 Main St"})

    assert number_only.project_id == ""
    assert number_only.state == "unmatched"
    assert by_name.project_id == "project-uid"
    assert by_name.project_name == "100 Main St"
    db.close()


def test_vendor_number_change_keeps_uid_and_vendor_recognition_by_name(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_vendor(
        LOCAL_ORG_ID,
        "vendor-uid",
        "Acme Co",
        vendor_number="V1",
        source="import",
    )
    db.set_outbox_enabled(True)
    db.execute("DELETE FROM sync_queue")

    dao.replace_vendors(
        LOCAL_ORG_ID,
        [make_vendor("V99", "Acme Co", vendor_number="V99")],
        source_file_hash="hash-2",
    )

    rows = dao.list_vendors(LOCAL_ORG_ID, include_deleted=True)
    assert [
        (row["vendor_id"], row["vendor_number"], row["vendor_name"], int(row["is_deleted"] or 0))
        for row in rows
    ] == [("vendor-uid", "V99", "Acme Co", 0)]
    pending = db.fetchall(
        "SELECT entity_type, entity_key, action FROM sync_queue WHERE status='pending'"
    )
    assert not any(
        row["entity_type"] == "vendor_master"
        and row["entity_key"] == "vendor-uid"
        and row["action"] == "delete"
        for row in pending
    )

    service = FlowRecognitionService.from_indexes(ProjectIndex([]), load_vendors_from_db(db))
    payee_only_number = service.recognize_vendor({"payee": "V99"})
    payee_name = service.recognize_vendor({"payee": "Acme Co"})
    assert payee_only_number.vendor_id == ""
    assert payee_only_number.state == "unmatched"
    assert payee_name.vendor_id == "vendor-uid"
    assert payee_name.vendor_name == "Acme Co"
    db.close()


def test_vendor_number_edit_keeps_existing_recognized_vendor_id(loaded_window, monkeypatch):
    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_vendor(
        LOCAL_ORG_ID,
        "vendor-uid",
        "Acme Co",
        vendor_number="V1",
    )
    window._costflow_vendors = VendorIndex(
        [make_vendor("vendor-uid", "Acme Co", vendor_number="V1")]
    )
    record = window._costflow_records[0]
    record.derived = {
        **(record.derived or {}),
        "recognized_vendor_id": "vendor-uid",
        "recognized_vendor_name": "Acme Co",
        "recognized_vendor_state": "confirmed",
    }
    after_calls = []
    monkeypatch.setattr(window, "_v2_after_master_data_changed", lambda: after_calls.append(True))

    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    window._v2_on_cell_edited("supplier-vendor-uid", "vendor_id", "V1", "V99")

    assert after_calls == []
    assert record.derived["recognized_vendor_id"] == "vendor-uid"
    assert record.derived["recognized_vendor_name"] == "Acme Co"


def test_project_number_never_derives_parent_but_explicit_parent_wins(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(
        LOCAL_ORG_ID,
        "project-parent-uid",
        "100 Main St",
        project_number="S9000-00",
    )
    dao.upsert_project(
        LOCAL_ORG_ID,
        "project-child-uid",
        "100 Main St Unit B",
        project_number="S9000-01",
    )

    top_level_child = next(
        project
        for project in load_projects_from_db(db).all
        if project.project_id == "project-child-uid"
    )
    assert top_level_child.parent_id is None
    assert top_level_child.is_parent

    dao.upsert_project(
        LOCAL_ORG_ID,
        "project-child-uid",
        "100 Main St Unit B",
        parent_id="manual-parent",
        project_number="S9000-01",
    )
    manual_child = next(
        project
        for project in load_projects_from_db(db).all
        if project.project_id == "project-child-uid"
    )
    assert manual_child.parent_id == "manual-parent"
    db.close()


def test_project_number_change_keeps_payment_owner_and_filter_scope_on_hidden_uid(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(
        LOCAL_ORG_ID,
        "project-uid",
        "100 Main St",
        project_number="S0999",
    )
    flow_rows = [
        {
            "record_key": "rk-1",
            "source_key": "speed_lark",
            "source_row": 1,
            "request_no": "20240415-R1",
            "flow_type": "Speed Lark",
            "status": "Approved",
            "imported_at": 1,
            "updated_at": 1,
        }
    ]
    db.execute(
        "INSERT INTO split_rows(row_id, record_id, record_key, parent_row_id, level, sort_order, "
        "recognized_cost_code, recognized_project_id, recognized_project_name, split_amount, updated_at) "
        "VALUES('rk-1-L0', ?, 'rk-1', NULL, 0, 0, '06-11-0010', 'project-uid', '100 Main St', 200.0, 1.0)",
        (record_id_for_key("rk-1"),),
    )

    out = aggregate_monthly_payments(db, flow_rows=flow_rows)
    scoped = aggregate_monthly_payments(db, project_ids={"project-uid"}, flow_rows=flow_rows)
    wrong_scope = aggregate_monthly_payments(db, project_ids={"S0999"}, flow_rows=flow_rows)

    assert set(out) == {"project-uid"}
    assert set(scoped) == {"project-uid"}
    assert wrong_scope == {}
    db.close()


def test_project_number_change_keeps_metrics_and_sync_identity_on_hidden_uid(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(
        LOCAL_ORG_ID,
        "project-uid",
        "100 Main St",
        project_number="S0999",
    )

    table = build_building_matrix(
        {
            "project-uid": area_unit_rates_for_project(
                {"01-11-0010": {"budget": 400000.0, "dynamic": 360000.0, "desc": "Rebar"}},
                {"building_area": 2000, "living_area": 1800},
            )
        },
        ["project-uid"],
        {"project-uid": "100 Main St"},
    )
    assert "mx_p::project-uid" in table.group_labels
    assert "mx_p::S0999" not in table.group_labels

    q = SyncQueueDAO(db)
    q.enqueue(
        entity_type="project_master",
        entity_key="project-uid",
        action="upsert",
        payload={"org_id": "local", "project_id": "project-uid"},
    )
    cloud = _PushCloud()
    res = SyncEngine(cloud, db).push()

    assert res["pushed"] == 1
    pushed_table, rows = cloud.pushed[0]
    assert pushed_table == "cloud_project_master"
    assert rows[0]["project_id"] == "project-uid"
    assert rows[0]["project_number"] == "S0999"
    db.close()
