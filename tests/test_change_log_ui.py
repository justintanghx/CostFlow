"""条23 修改记录与恢复 —— UI/控制器接线(对话框 + 删除记一笔 + 一键恢复 + 唯一性护栏)。

DB 地基(ChangeLogDAO/restore_*)在 test_change_log_dao.py。本文件守住:
- ChangeLogDialog 删除行带「恢复」按钮, 点击经回调传 audit_id;
- 主数据视角删除 → 记一笔可恢复;
- 控制器 _v2_restore_change 按类型恢复主数据 + 留痕;
- 恢复前名称唯一性护栏(项目名唯一索引铁律): 已有同名活跃行 → 拒绝恢复。
"""

from __future__ import annotations


def test_dialog_restore_button_calls_callback(qapp):
    from costflow.views.change_log_dialog import ChangeLogDialog

    calls = []
    recs = [
        {
            "id": 5,
            "action": "delete",
            "entity_type": "vendor",
            "entity_key": "V1",
            "payload": {"label": "Acme"},
            "created_at": 0,
            "restored_at": None,
        },
        {  # 已恢复的行: 不应有按钮。
            "id": 6,
            "action": "delete",
            "entity_type": "vendor",
            "entity_key": "V2",
            "payload": {"label": "Zeta"},
            "created_at": 0,
            "restored_at": 123.0,
        },
    ]
    dlg = ChangeLogDialog(recs, on_restore=lambda a: calls.append(a))
    last = dlg.table.columnCount() - 1
    btn = dlg.table.cellWidget(0, last)
    assert btn is not None  # 可恢复行有按钮
    assert dlg.table.cellWidget(1, last) is None  # 已恢复行无按钮
    btn.click()
    assert calls == [5]


def test_master_delete_is_logged_and_restorable(loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import ChangeLogDAO, MasterDataMirrorDAO, SettingsDAO
    from costflow.project_map import Vendor, VendorIndex
    from costflow.views.grid_columns import ViewMode

    win = loaded_window
    SettingsDAO(win._costflow_db).set("cloud.business_api_read_models", "0")
    dao = MasterDataMirrorDAO(win._costflow_db)
    dao.upsert_vendor("local", "VX", "Acme Co")
    win._costflow_vendors = VendorIndex([Vendor(vendor_id="VX", name="Acme Co")])
    win._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    rows = win._v2_dyn_grid.grid_model().rows()
    target = next(i for i, r in enumerate(rows) if r.raw_cells.get("vendor_id") == "VX")
    win._v2_dyn_grid.selectRow(target)
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    win._v2_on_toolbar_action("master.del_row", {})
    restorable = ChangeLogDAO(win._costflow_db).deleted_restorable()
    assert any(r["entity_type"] == "vendor" and r["entity_key"] == "VX" for r in restorable)


def test_restore_change_brings_back_vendor(loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import ChangeLogDAO, MasterDataMirrorDAO

    win = loaded_window
    dao = MasterDataMirrorDAO(win._costflow_db)
    dao.upsert_vendor("local", "V1", "Acme")
    dao.soft_delete_vendor("local", "V1")
    log = ChangeLogDAO(win._costflow_db)
    aid = log.log_delete(entity_type="vendor", entity_key="V1", payload={"label": "Acme"})
    assert "V1" not in {r["vendor_id"] for r in dao.list_vendors("local")}
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    win._v2_restore_change(aid)
    assert "V1" in {r["vendor_id"] for r in dao.list_vendors("local")}
    assert log.get(aid)["restored_at"] is not None  # 留痕


def test_restore_blocked_when_active_same_name_exists(loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import ChangeLogDAO, MasterDataMirrorDAO

    win = loaded_window
    dao = MasterDataMirrorDAO(win._costflow_db)
    dao.upsert_vendor("local", "V1", "Acme")
    dao.soft_delete_vendor("local", "V1")
    log = ChangeLogDAO(win._costflow_db)
    aid = log.log_delete(entity_type="vendor", entity_key="V1", payload={"label": "Acme"})
    # 删除后又新建了一个同名活跃供应商 → 恢复 V1 会重名 → 应被护栏拒绝。
    dao.upsert_vendor("local", "V2", "Acme")
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warned.append(a)))
    win._v2_restore_change(aid)
    assert warned  # 弹了警告
    assert "V1" not in {r["vendor_id"] for r in dao.list_vendors("local")}  # 未恢复
    assert log.get(aid)["restored_at"] is None  # 未留恢复痕
