"""项目信息视角 / 供应商视角 = 可编辑的标准项目 / 标准供应商主数据表 (owner 2026-06-07)。

- 供应商视角: 仅 4 列、每收款单位一行(无明细)、标准供应商全显(含 0 流程)、
  「无法对应」/「空收款单位」行只读; 编号/名称可编辑且写回 cloud_vendor_master、名称强唯一。
- 项目信息视角: 改名/标记子行 写回 cloud_project_master。
"""

from __future__ import annotations


def _select(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def test_supplier_view_four_columns_master_seeded_and_unmatched_readonly(
    loaded_window, sample_projects
):
    from costflow.project_map import Vendor, VendorIndex
    from costflow.views.grid_columns import ViewMode, visible_columns

    window = loaded_window
    window._costflow_vendors = VendorIndex(
        [
            Vendor(vendor_id="V1", name="Acme Co", vendor_number="V1"),
            Vendor(vendor_id="V2", name="Zeta LLC", vendor_number="V2"),
        ]
    )
    # 一条流程识别到 V1(用于核对汇总), 一条流程未匹配(原始 payee)。保留项目识别以便通过筛选。
    rec = window._costflow_records[0]
    rec.derived = {
        **(rec.derived or {}),
        "recognized_vendor_id": "V1",
        "recognized_vendor_name": "Acme Co",
        "recognized_vendor_state": "confirmed",
    }
    rec2 = window._costflow_records[1]
    rec2.derived = {
        k: v for k, v in (rec2.derived or {}).items() if str(k).startswith("recognized_project")
    }
    rec2.effective["payee"] = "Random Payee Co"

    _select(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)

    # 动态成本大改造 II R3: 删「流程金额」列, 加「承包范围」列; 拆分金额列标题=「流程拆分金额」。
    cols = visible_columns(ViewMode.SUPPLIER)
    assert [c.key for c in cols] == [
        "vendor_id",
        "supplier_name",
        "vendor_scope_of_work",
        "split_amount",
    ]
    assert next(c for c in cols if c.key == "split_amount").label == "流程拆分金额"

    rows = list(window._v2_dyn_grid.grid_model().rows())
    assert rows and all(getattr(r, "record_id", -1) == -1 for r in rows)  # 全是聚合行(无明细)
    by_name = {r.cells.get("supplier_name"): r for r in rows}

    # 标准供应商全显(含 0 流程的 Zeta), 且编号/名称可编辑。
    assert "Acme Co" in by_name and "Zeta LLC" in by_name
    acme = by_name["Acme Co"]
    assert acme.raw_cells.get("is_master") is True
    assert {"vendor_id", "supplier_name", "vendor_scope_of_work"} <= acme.editable_override
    assert acme.cells.get("vendor_id") == "V1"
    assert acme.cells.get("split_amount")  # 有流程 → 流程拆分金额非空字符串
    assert by_name["Zeta LLC"].raw_cells.get("is_master") is True

    # 「无法对应」行: 展示原始 payee, 只读, 非主数据。
    assert "Random Payee Co" in by_name
    na = by_name["Random Payee Co"]
    assert na.raw_cells.get("is_master") is False
    assert na.raw_cells.get("is_unmatched") is True
    assert "supplier_name" not in na.editable_override
    assert "vendor_id" not in na.editable_override

    # 合计行: 流程拆分金额要有总计(聚合行 record_id=-1 也要相加, 不能为空)。
    from costflow.views.presenter import build_footer_row

    footer = build_footer_row(rows, cols, ViewMode.SUPPLIER)
    assert footer is not None
    assert footer.cells.get("split_amount")  # 流程拆分金额合计非空


def test_supplier_master_rename_persists_and_blocks_duplicate(loaded_window):
    from costflow.db import MasterDataMirrorDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.project_map import Vendor, VendorIndex
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    dao = MasterDataMirrorDAO(window._costflow_db)
    dao.upsert_vendor(LOCAL_ORG_ID, "V1", "Acme Co")
    dao.upsert_vendor(LOCAL_ORG_ID, "V2", "Zeta LLC")
    window._costflow_vendors = VendorIndex(
        [
            Vendor(vendor_id="V1", name="Acme Co", vendor_number="V1"),
            Vendor(vendor_id="V2", name="Zeta LLC", vendor_number="V2"),
        ]
    )
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)

    # 改名 → 写回 cloud_vendor_master。
    window._v2_on_cell_edited("supplier-V1", "supplier_name", "Acme Co", "Acme Renamed")
    names = {r["vendor_name"] for r in dao.list_vendors(LOCAL_ORG_ID)}
    assert "Acme Renamed" in names and "Acme Co" not in names

    # 改成与现有供应商完全同名 → 强制阻止(不持久化)。
    window._v2_on_cell_edited("supplier-V1", "supplier_name", "Acme Renamed", "Zeta LLC")
    final = [r["vendor_name"] for r in dao.list_vendors(LOCAL_ORG_ID)]
    assert final.count("Zeta LLC") == 1  # 没有第二个 Zeta LLC


def test_supplier_number_edit_only_updates_display_field(loaded_window, monkeypatch):
    from costflow.db import MasterDataMirrorDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.project_map import Vendor, VendorIndex
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    dao = MasterDataMirrorDAO(window._costflow_db)
    dao.upsert_vendor(LOCAL_ORG_ID, "vendor-uid", "Acme Co", vendor_number="V1")
    window._costflow_vendors = VendorIndex(
        [Vendor(vendor_id="vendor-uid", name="Acme Co", vendor_number="V1")]
    )
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    after_calls = []
    monkeypatch.setattr(window, "_v2_after_master_data_changed", lambda: after_calls.append(True))

    window._v2_on_cell_edited("supplier-vendor-uid", "vendor_id", "V1", "V99")

    rows = dao.list_vendors(LOCAL_ORG_ID)
    assert [(r["vendor_id"], r["vendor_number"], r["vendor_name"]) for r in rows] == [
        ("vendor-uid", "V99", "Acme Co")
    ]
    assert after_calls == []
    assert "vendor-uid" in {r["vendor_id"] for r in rows}
    assert "V99" not in {r["vendor_id"] for r in rows}


def test_project_master_rename_and_subrow_persist(loaded_window):
    from costflow.db import MasterDataMirrorDAO
    from costflow.master_data_sync import LOCAL_ORG_ID, load_projects_from_db
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    dao = MasterDataMirrorDAO(window._costflow_db)
    dao.upsert_project(LOCAL_ORG_ID, "S0500", "原始名", "")  # 顶层项目
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)

    # 改名 → 写回 cloud_project_master。
    window._v2_on_cell_edited("project-info-S0500", "project_info_project_name", "原始名", "新名字")
    names = {r["project_name"] for r in dao.list_projects(LOCAL_ORG_ID)}
    assert "新名字" in names

    # 标记为子行 → 写入 parent override → load_projects_from_db 该项目 is_parent=False。
    window._v2_on_cell_edited("project-info-S0500", "project_info_is_sub_row", "", "子行")
    idx = load_projects_from_db(window._costflow_db)
    proj = next(p for p in idx.all if p.project_id == "S0500")
    assert proj.is_parent is False


def test_project_number_edit_only_updates_display_field(loaded_window, monkeypatch):
    from costflow.db import MasterDataMirrorDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(LOCAL_ORG_ID, "project-uid", "Original Name", "", project_number="S0500")
    db.execute(
        "INSERT INTO cloud_project_profile(org_id, project_id, main_living_area, updated_at, "
        "revision, is_deleted) VALUES('local','project-uid',123.0,'1.0',1,0)"
    )
    db.execute(
        "INSERT INTO cloud_custom_cell_values(org_id, view_key, row_key, column_key, value, "
        "updated_at, revision, is_deleted) "
        "VALUES('local','project_info','project-uid','c1','x','1.0',1,0)"
    )
    db.set_outbox_enabled(True)
    db.execute("DELETE FROM sync_queue")
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    after_calls = []
    monkeypatch.setattr(window, "_v2_after_master_data_changed", lambda: after_calls.append(True))

    window._v2_on_cell_edited(
        "project-info-project-uid", "project_info_project_id", "S0500", "S0999"
    )

    rows = dao.list_projects(LOCAL_ORG_ID)
    assert [(r["project_id"], r["project_number"], r["project_name"]) for r in rows] == [
        ("project-uid", "S0999", "Original Name")
    ]
    assert after_calls == []
    profile = db.fetchall("SELECT project_id, is_deleted FROM cloud_project_profile")
    assert [(r["project_id"], r["is_deleted"]) for r in profile] == [("project-uid", 0)]
    custom = db.fetchall("SELECT row_key, is_deleted FROM cloud_custom_cell_values")
    assert [(r["row_key"], r["is_deleted"]) for r in custom] == [("project-uid", 0)]
    q = db.fetchall("SELECT entity_type, entity_key, action FROM sync_queue WHERE status='pending'")
    assert not any(r["entity_type"] == "project_profile" for r in q), [dict(r) for r in q]
    assert not any(r["entity_type"] == "custom_cell_value" for r in q), [dict(r) for r in q]
    assert not any("S0500" in str(r["entity_key"]) or "S0999" in str(r["entity_key"]) for r in q)


def test_master_add_vendor_inline_blank_row_and_delete(loaded_window, monkeypatch):
    """条8: 供应商改「直接在末尾空白行新增」(去弹窗)。点「新增」只滚动到末尾空白行;
    在空白行填 Vendor ID 即落库, 再补名称; 选中该行可删。"""
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import MasterDataMirrorDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    dao = MasterDataMirrorDAO(window._costflow_db)
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)

    # 点「新增」= 不弹窗(只滚动到末尾空白行 supplier-); 还没落库。
    window._v2_on_toolbar_action("master.add_row", {})
    rows = window._v2_dyn_grid.grid_model().rows()
    assert any(r.row_id == "supplier-" for r in rows)  # 末尾空白新增行存在
    assert "VX" not in {r["vendor_number"] for r in dao.list_vendors(LOCAL_ORG_ID)}

    # 在空白行先填 Vendor ID → 落库(空名); 再补名称。
    window._v2_on_cell_edited("supplier-", "vendor_id", "", "VX")
    created = next(r for r in dao.list_vendors(LOCAL_ORG_ID) if r["vendor_number"] == "VX")
    created_id = created["vendor_id"]
    assert created_id != "VX"
    window._v2_on_cell_edited(f"supplier-{created_id}", "supplier_name", "", "New Vendor")
    by = {r["vendor_number"]: r["vendor_name"] for r in dao.list_vendors(LOCAL_ORG_ID)}
    assert by.get("VX") == "New Vendor"

    # 删除: 选中该供应商行(supplier-VX), question→Yes → 软删。
    model = window._v2_dyn_grid.grid_model()
    rows = model.rows()
    target = next(i for i, r in enumerate(rows) if r.row_id == f"supplier-{created_id}")
    window._v2_dyn_grid.selectRow(target)
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    window._v2_on_toolbar_action("master.del_row", {})
    assert "VX" not in {r["vendor_number"] for r in dao.list_vendors(LOCAL_ORG_ID)}


def test_blank_add_row_materializes_for_dict_and_worker(loaded_window):
    """条8: 科目释义/工人 末尾空白行 → 填关键列即新建(去弹窗)。"""
    from costflow.db import CostCodeDictDAO, WorkerRosterDAO
    from costflow.views.grid_columns import ViewMode

    window = loaded_window

    # 科目释义: 末尾有空白行; 在「Cost Code」列填编号即新建。
    window._v2_on_view_mode_changed(ViewMode.COST_CODE_DICT)
    assert any(r.row_id == "cost-code-dict-" for r in window._v2_dyn_grid.grid_model().rows())
    window._v2_on_cell_edited("cost-code-dict-", "ccd_code", "", "44-55-0066")
    assert CostCodeDictDAO(window._costflow_db).get("local", "44-55-0066") is not None

    # 工人: 末尾有空白行; 在空白行填姓名即新建。
    window._v2_on_view_mode_changed(ViewMode.WORKER_ROSTER)
    assert any(r.row_id == "worker-" for r in window._v2_dyn_grid.grid_model().rows())
    window._v2_on_cell_edited("worker-", "wk_name", "", "张三")
    names = {str(r["worker_name"]) for r in WorkerRosterDAO(window._costflow_db).list("local")}
    assert "张三" in names


def test_master_add_buttons_visible_only_in_master_views(loaded_window):
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    tb = window._v2_top_toolbar
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert tb.btn_master_add_row.isVisibleTo(tb)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert not tb.btn_master_add_row.isVisibleTo(tb)
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    assert tb.btn_master_add_row.isVisibleTo(tb)
