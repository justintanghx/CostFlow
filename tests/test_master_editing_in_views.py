"""项目信息视角 / 供应商视角 = 可编辑的标准项目 / 标准供应商主数据表 (owner 2026-06-07)。

- 供应商视角: 仅 4 列、每收款单位一行(无明细)、标准供应商全显(含 0 流程)、
  「无法对应」/「空收款单位」行只读; 编号/名称可编辑且写回 cloud_vendor_master、名称强唯一。
- 项目信息视角: 改名/标记子行 写回 cloud_project_master。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from types import SimpleNamespace

_DIAGNOSTICS_ID_RE = re.compile(r"\b[0-9a-f]{32}\b", re.IGNORECASE)


def _assert_sanitized_diagnostics(message: str, *private_details: str) -> None:
    assert _DIAGNOSTICS_ID_RE.search(message)
    for detail in private_details:
        assert detail not in message


def _select(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def _enter_recovery_mode(window) -> None:
    from costflow.db import SettingsDAO
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS

    SettingsDAO(window._costflow_db).set(SETTING_BUSINESS_API_READ_MODELS, "0")


def test_project_add_uses_opaque_uid_and_keeps_user_number_as_metadata(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QInputDialog

    window = loaded_window
    answers = iter([("S0062", True), ("560 Madrone Ave", True)])
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *_a, **_k: next(answers)))
    monkeypatch.setattr(window, "_v2_cloud_authority_active", lambda: True)
    submitted = []
    monkeypatch.setattr(
        window,
        "_v2_submit_authoritative_action",
        lambda **kwargs: submitted.append(kwargs),
    )

    assert window._v2_business_api_add_project() is True
    assert len(submitted) == 1
    mutation = submitted[0]
    assert re.fullmatch(r"project-[0-9a-f]{32}", mutation["entity_id"])
    assert mutation["entity_id"] != "S0062"
    assert mutation["payload"]["project_id"] == mutation["entity_id"]
    assert mutation["payload"]["project_number"] == "S0062"
    assert mutation["payload"]["new_value"] == "560 Madrone Ave"


def _enter_verified_online_authority(window, monkeypatch) -> None:
    from costflow.services.ports import PermissionCheck

    window._costflow_cloud = SimpleNamespace(
        is_configured=True,
        is_logged_in=True,
        session_id=lambda: "master-edit-test-session",
    )
    monkeypatch.setattr(window, "_current_user_id", lambda: "master-edit-test-user")
    monkeypatch.setattr(window, "_v2_business_api_mode", lambda: True)
    monkeypatch.setattr(
        window,
        "_v2_permission_decision",
        lambda *_args, **_kwargs: PermissionCheck(
            True,
            "verified online test permission",
        ),
    )


def _seed_cost_summary_project(window, *, project_id: str = "project-uid"):
    from costflow.db import MasterDataMirrorDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.views.grid_columns import ViewMode

    _enter_recovery_mode(window)
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(LOCAL_ORG_ID, project_id, "Summary Project", "", project_number="S0500")
    db.execute(
        """
        INSERT OR REPLACE INTO cloud_project_profile(
            org_id, project_id, cost_owner, show_in_cost_summary, created_at, updated_at, revision, is_deleted
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", project_id, "Owner A", "是", "1", "1", 3, 0),
    )
    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    row = next(
        r
        for r in window._v2_dyn_grid.grid_model().rows()
        if r.raw_cells.get("project_id") == project_id
    )
    return db, row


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
    _enter_recovery_mode(window)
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
    _enter_recovery_mode(window)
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
    from PyQt6.QtCore import Qt

    from costflow.db import MasterDataMirrorDAO
    from costflow.master_data_sync import LOCAL_ORG_ID, load_projects_from_db
    from costflow.services.i18n import set_language
    from costflow.views.grid import GridChoice
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    _enter_recovery_mode(window)
    dao = MasterDataMirrorDAO(window._costflow_db)
    dao.upsert_project(LOCAL_ORG_ID, "S0500", "原始名", "")  # 顶层项目
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)

    # 改名 → 写回 cloud_project_master。
    window._v2_on_cell_edited("project-info-S0500", "project_info_project_name", "原始名", "新名字")
    names = {r["project_name"] for r in dao.list_projects(LOCAL_ORG_ID)}
    assert "新名字" in names

    # 标记为子行只写展示元数据，不制造项目编号推导出来的业务父级。
    try:
        set_language("en")
        model = window._v2_dyn_grid.grid_model()
        row_index = model.row_for_id("project-info-S0500")
        column_index = next(
            index
            for index, column in enumerate(model.columns())
            if column.key == "project_info_is_sub_row"
        )
        assert row_index is not None
        assert model.setData(
            model.index(row_index, column_index),
            GridChoice("Sub-row", "yes"),
            Qt.ItemDataRole.EditRole,
        )
    finally:
        set_language("zh")
    idx = load_projects_from_db(window._costflow_db)
    proj = next(p for p in idx.all if p.project_id == "S0500")
    assert proj.is_parent is True
    stored = next(
        row for row in dao.list_projects(LOCAL_ORG_ID) if row["project_id"] == "S0500"
    )
    payload = json.loads(stored["raw_json"])
    assert payload["is_sub_row"] is True
    assert "parent_id" not in payload


def test_project_number_edit_only_updates_display_field(loaded_window, monkeypatch):
    from costflow.db import MasterDataMirrorDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    _enter_recovery_mode(window)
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
    _enter_recovery_mode(window)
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


def test_project_toolbar_add_uses_authoritative_api_without_local_side_effects(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QInputDialog

    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.services import business_api_read_models as read_models
    from costflow.services import sync_engine
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    local_before = [dict(row) for row in MasterDataMirrorDAO(db).list_projects("local")]
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    answers = iter([("P-NEW", True), ("New Project", True)])
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *_a, **_k: next(answers)))

    authoritative = []
    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_projects(self):
            return {"payload": [dict(row) for row in authoritative]}

        def commit_mutation(self, payload):
            commits.append(payload)
            authoritative.append(
                {
                    "project_uid": payload["entity_id"],
                    "project_number": payload["payload"]["project_number"],
                    "project_name": payload["payload"]["new_value"],
                    "explicit_parent_uid": "",
                    "revision": 1,
                }
            )
            return {"ok": True, "revision": 1}

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )
    monkeypatch.setattr(
        window,
        "_v2_enqueue_sync",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("sync queue used")),
    )
    monkeypatch.setattr(
        sync_engine,
        "SyncEngine",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("SyncEngine used")),
    )
    repaints = []
    monkeypatch.setattr(window, "_v2_after_master_data_changed", lambda: repaints.append(True))

    window._v2_on_toolbar_action("master.add_row", {})

    assert len(authoritative) == 1
    row = authoritative[0]
    assert re.fullmatch(r"project-[0-9a-f]{32}", row["project_uid"])
    assert row["project_uid"] != "P-NEW"
    assert row["project_number"] == "P-NEW"
    assert row["project_name"] == "New Project"
    assert commits[0]["entity_type"] == "project_master"
    assert commits[0]["base_revision"] == 0
    assert commits[0]["entity_id"] == row["project_uid"]
    assert commits[0]["payload"]["project_id"] == row["project_uid"]
    assert commits[0]["payload"]["project_number"] == "P-NEW"
    assert [dict(row) for row in MasterDataMirrorDAO(db).list_projects("local")] == local_before
    assert repaints == [True]


def test_project_master_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(LOCAL_ORG_ID, "project-uid", "Original Name", "", project_number="S0500")
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _enter_verified_online_authority(window, monkeypatch)

    commits = []
    authoritative = {
        "project_uid": "project-uid",
        "project_number": "S0500",
        "project_name": "Original Name",
        "explicit_parent_uid": "",
        "revision": 3,
    }

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_projects(self):
            return {"payload": [dict(authoritative)]}

        def commit_mutation(self, payload):
            commits.append(payload)
            authoritative["project_name"] = payload["payload"]["new_value"]
            authoritative["revision"] = 4
            return {
                "ok": True,
                "revision": 4,
                "audit_id": "audit-1",
                "operation_id": "op-1",
                "diagnostics_id": "diag-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "project_master",
                    "direct_tables": ["project_master"],
                    "read_models": ["project_resolution"],
                    "compute_jobs": ["rebuild_project_resolution"],
                    "cache_scopes": ["project"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    refresh_hints = []
    monkeypatch.setattr(
        window,
        "_v2_apply_master_edit_refresh_hint",
        lambda hint, *, changed: refresh_hints.append((hint, changed)),
    )
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *args, **_kwargs: warnings.append(str(args[2]))),
    )

    window._v2_save_project_master_field(
        "project-info-project-uid",
        "project_info_project_name",
        "Original Name",
        "Renamed Via API",
    )

    rows = dao.list_projects(LOCAL_ORG_ID)
    assert [
        (r["project_id"], r["project_name"]) for r in rows if r["project_id"] == "project-uid"
    ] == [("project-uid", "Original Name")]
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "project_master",
            "entity_id": "project-uid",
            "base_revision": 3,
            "payload": {
                "field_key": "project_info_project_name",
                "new_value": "Renamed Via API",
                "source_window": "project_info",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]
    assert warnings == []
    assert refresh_hints == [("master_data_changed", True)]


def test_project_master_edit_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(LOCAL_ORG_ID, "project-uid", "Original Name", "", project_number="S0500")
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _enter_verified_online_authority(window, monkeypatch)

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )

    window._v2_save_project_master_field(
        "project-info-project-uid",
        "project_info_project_name",
        "Original Name",
        "Should Not Persist",
    )

    rows = dao.list_projects(LOCAL_ORG_ID)
    assert [
        (r["project_id"], r["project_name"]) for r in rows if r["project_id"] == "project-uid"
    ] == [("project-uid", "Original Name")]


def test_project_master_api_permission_stale_and_network_errors_are_visible(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.services import repository_adapters, sync_engine

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(LOCAL_ORG_ID, "project-uid", "Original Name", "", project_number="S0500")
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _enter_verified_online_authority(window, monkeypatch)
    current_error = ["permission denied"]

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_projects(self):
            return {
                "payload": [
                    {
                        "project_uid": "project-uid",
                        "project_number": "S0500",
                        "project_name": "Original Name",
                        "explicit_parent_uid": "",
                        "revision": 3,
                    }
                ]
            }

        def commit_mutation(self, _payload):
            raise RuntimeError(current_error[0])

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )

    def explode(*_args, **_kwargs):
        raise AssertionError("legacy path used")

    monkeypatch.setattr(repository_adapters, "SQLiteProjectRepositoryAdapter", explode)
    monkeypatch.setattr(repository_adapters, "SQLiteBusinessMutationAdapter", explode)
    monkeypatch.setattr(sync_engine, "SyncEngine", explode)
    warnings = []
    refreshes = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *args, **_kwargs: warnings.append(str(args[2]))),
    )
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda: refreshes.append(True))

    for error in ("permission denied", "stale revision", "network unavailable"):
        current_error[0] = error
        window._v2_save_project_master_field(
            "project-info-project-uid",
            "project_info_project_name",
            "Original Name",
            "Rejected Name",
        )

    assert len(warnings) == 3
    for warning in warnings:
        _assert_sanitized_diagnostics(
            warning,
            "permission denied",
            "stale revision",
            "network unavailable",
        )
    assert refreshes == [True, True, True]
    row = next(
        item for item in dao.list_projects(LOCAL_ORG_ID) if item["project_id"] == "project-uid"
    )
    assert row["project_name"] == "Original Name"


def test_project_info_profile_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, cost_owner, created_at, updated_at, revision, is_deleted
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "project-uid", "Local Owner", "1", "1", 3, 0),
    )
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_project_info(self):
            return {
                "payload": {
                    "view_key": "project_info",
                    "rows": [
                        {
                            "row_key": "project-uid",
                            "section": "confirmed",
                            "values": {"project_info_cost_owner": "Cloud Owner"},
                        }
                    ],
                    "hidden_columns": [],
                    "custom_columns": [],
                    "entity_revisions": {"project-uid": 6},
                }
            }

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 7,
                "audit_id": "audit-project-profile-1",
                "operation_id": "op-project-profile-1",
                "diagnostics_id": "diag-project-profile-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "project_profile",
                    "direct_tables": ["project_profiles"],
                    "read_models": ["project_info", "project_cost_summary"],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )

    window._v2_save_project_info_field(
        "project-info-project-uid",
        "project_info_cost_owner",
        "Dana",
    )

    row = db.fetchone(
        "SELECT cost_owner, revision FROM cloud_project_profile WHERE org_id='local' AND project_id='project-uid'"
    )
    assert row["cost_owner"] == "Local Owner"
    assert int(row["revision"]) == 3
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-uid",
            "base_revision": 6,
            "payload": {
                "field_key": "cost_owner",
                "new_value": "Dana",
                "source_window": "project_info",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]


def test_project_info_profile_edit_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    db.execute(
        """
        INSERT INTO cloud_project_profile(
            org_id, project_id, cost_owner, created_at, updated_at, revision, is_deleted
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("local", "project-uid", "Local Owner", "1", "1", 3, 0),
    )
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )

    window._v2_save_project_info_field(
        "project-info-project-uid",
        "project_info_cost_owner",
        "Should Not Persist",
    )

    row = db.fetchone(
        "SELECT cost_owner, revision FROM cloud_project_profile WHERE org_id='local' AND project_id='project-uid'"
    )
    assert row["cost_owner"] == "Local Owner"
    assert int(row["revision"]) == 3


def test_cost_summary_profile_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db, row = _seed_cost_summary_project(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_project_info(self):
            return {
                "payload": {
                    "view_key": "project_info",
                    "rows": [
                        {
                            "row_key": "project-uid",
                            "section": "confirmed",
                            "values": {"project_cost_owner": "Cloud Owner"},
                        }
                    ],
                    "hidden_columns": [],
                    "custom_columns": [],
                    "entity_revisions": {"project-uid": 6},
                }
            }

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 7,
                "audit_id": "audit-cost-summary-profile-1",
                "operation_id": "op-cost-summary-profile-1",
                "diagnostics_id": "diag-cost-summary-profile-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "project_profile",
                    "direct_tables": ["project_profiles"],
                    "read_models": ["project_info", "project_cost_summary"],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )

    window._v2_save_cost_summary_field(row.row_id, "summary_cost_owner", "Dana")

    stored = db.fetchone(
        "SELECT cost_owner, revision FROM cloud_project_profile WHERE org_id='local' AND project_id='project-uid'"
    )
    assert stored["cost_owner"] == "Owner A"
    assert int(stored["revision"]) == 3
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "project_profile",
            "entity_id": "project-uid",
            "base_revision": 6,
            "payload": {
                "field_key": "cost_owner",
                "new_value": "Dana",
                "source_window": "cost_summary",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]


def test_cost_summary_pending_cost_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db, row = _seed_cost_summary_project(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    expected_default = row.raw_cells.get("default_pending_cost", "")

    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_cost_summary(self, **_kwargs):
            return {
                "payload": {
                    "view_key": "cost_summary",
                    "rows": [
                        {
                            "row_key": "project-uid",
                            "section": "confirmed",
                            "values": {
                                "summary_project_id": "project-uid",
                                "summary_pending_cost": 0.0,
                            },
                        }
                    ],
                    "hidden_columns": [],
                    "custom_columns": [],
                    "entity_revisions": {
                        "project-uid:override_pending_cost": 4,
                        "project-uid:override_pending_cost_note": 2,
                    },
                }
            }

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 5,
                "audit_id": "audit-cost-summary-override-1",
                "operation_id": "op-cost-summary-override-1",
                "diagnostics_id": "diag-cost-summary-override-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "project_cost_override",
                    "direct_tables": ["project_cost_overrides"],
                    "read_models": ["project_cost_summary"],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )

    window._v2_save_cost_summary_field(row.row_id, "summary_pending_cost", "1234")

    stored = db.fetchone(
        """
        SELECT override_value FROM cloud_project_cost_overrides
        WHERE org_id='local' AND project_id='project-uid' AND field_key='override_pending_cost'
        """
    )
    assert stored is None
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "project_cost_override",
            "entity_id": "project-uid:override_pending_cost",
            "base_revision": 4,
            "payload": {
                "project_id": "project-uid",
                "field_key": "override_pending_cost",
                "new_value": "1234",
                "default_value_at_edit": expected_default,
                "reason": "",
                "source_window": "cost_summary",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]


def test_cost_summary_pending_cost_note_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db, row = _seed_cost_summary_project(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_cost_summary(self, **_kwargs):
            return {
                "payload": {
                    "view_key": "cost_summary",
                    "rows": [
                        {
                            "row_key": "project-uid",
                            "section": "confirmed",
                            "values": {
                                "summary_project_id": "project-uid",
                                "summary_pending_cost_note": "",
                            },
                        }
                    ],
                    "hidden_columns": [],
                    "custom_columns": [],
                    "entity_revisions": {
                        "project-uid:override_pending_cost": 4,
                        "project-uid:override_pending_cost_note": 2,
                    },
                }
            }

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 3,
                "audit_id": "audit-cost-summary-note-1",
                "operation_id": "op-cost-summary-note-1",
                "diagnostics_id": "diag-cost-summary-note-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "project_cost_override",
                    "direct_tables": ["project_cost_overrides"],
                    "read_models": ["project_cost_summary"],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )

    window._v2_save_cost_summary_field(row.row_id, "summary_pending_cost_note", "owner review")

    stored = db.fetchone(
        """
        SELECT override_value FROM cloud_project_cost_overrides
        WHERE org_id='local' AND project_id='project-uid' AND field_key='override_pending_cost_note'
        """
    )
    assert stored is None
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "project_cost_override",
            "entity_id": "project-uid:override_pending_cost_note",
            "base_revision": 2,
            "payload": {
                "project_id": "project-uid",
                "field_key": "override_pending_cost_note",
                "new_value": "owner review",
                "default_value_at_edit": "",
                "reason": "owner review",
                "source_window": "cost_summary",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]


def test_project_info_custom_cell_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(LOCAL_ORG_ID, "project-uid", "Original Name", "", project_number="S0500")
    db.execute(
        """
        INSERT INTO cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index, created_at, updated_at
        ) VALUES('local', 'project_info', 'custom_note', 'Note', 'text', 1, '1', '1')
        """
    )
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_project_info(self):
            return {
                "payload": {
                    "rows": [
                        {
                            "row_key": "project-uid",
                            "section": "confirmed",
                            "values": {"project_id": "project-uid"},
                        }
                    ],
                    "custom_columns": [{"column_key": "custom_note", "label": "Note"}],
                    "entity_revisions": {"project_info:project-uid:custom_note": 3},
                }
            }

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 4,
                "audit_id": "audit-1",
                "operation_id": "op-1",
                "diagnostics_id": "diag-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "custom_cell_value",
                    "direct_tables": ["custom_cell_values"],
                    "read_models": ["project_info"],
                    "compute_jobs": [],
                    "cache_scopes": ["project"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )

    window._v2_save_project_info_field("project-info-project-uid", "custom_note", "Checked")

    assert db.fetchone("SELECT 1 FROM cloud_custom_cell_values") is None
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "custom_cell_value",
            "entity_id": "project_info:project-uid:custom_note",
            "base_revision": 3,
            "payload": {
                "view_key": "project_info",
                "row_key": "project-uid",
                "column_key": "custom_note",
                "project_id": "project-uid",
                "new_value": "Checked",
                "source_window": "project_info",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]


def test_cost_summary_custom_cell_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db, row = _seed_cost_summary_project(window)
    db.execute(
        """
        INSERT INTO cloud_custom_columns(
            org_id, view_key, column_key, label, value_type, order_index, created_at, updated_at
        ) VALUES('local', 'cost_summary', 'custom_note', 'Note', 'text', 1, '1', '1')
        """
    )
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_cost_summary(self, **_kwargs):
            return {
                "payload": {
                    "rows": [
                        {
                            "row_key": "project-uid",
                            "section": "confirmed",
                            "values": {"summary_project_id": "project-uid"},
                        }
                    ],
                    "custom_columns": [{"column_key": "custom_note", "label": "Note"}],
                    "entity_revisions": {"cost_summary:project-uid:custom_note": 2},
                }
            }

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 3,
                "audit_id": "audit-1",
                "operation_id": "op-1",
                "diagnostics_id": "diag-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "custom_cell_value",
                    "direct_tables": ["custom_cell_values"],
                    "read_models": ["project_cost_summary"],
                    "compute_jobs": [],
                    "cache_scopes": ["project"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )

    window._v2_save_cost_summary_field(row.row_id, "custom_note", "Checked")

    assert db.fetchone("SELECT 1 FROM cloud_custom_cell_values") is None
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "custom_cell_value",
            "entity_id": "cost_summary:project-uid:custom_note",
            "base_revision": 2,
            "payload": {
                "view_key": "cost_summary",
                "row_key": "project-uid",
                "column_key": "custom_note",
                "project_id": "project-uid",
                "new_value": "Checked",
                "source_window": "cost_summary",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]


def test_attributed_contract_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-contract-row-override-1",
                "operation_id": "op-contract-row-override-1",
                "diagnostics_id": "diag-contract-row-override-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "contract_row_override",
                    "direct_tables": ["contract_row_overrides"],
                    "read_models": [
                        "contract_planning",
                        "project_cost_summary",
                        "analysis_views",
                    ],
                    "compute_jobs": [
                        "recalculate_contract_rollups",
                        "recalculate_project_rollups",
                    ],
                    "cache_scopes": ["project", "contract", "record"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    monkeypatch.setattr(window, "_v2_row_project_id", lambda row_id: "project-uid")
    monkeypatch.setattr(
        window,
        "_v2_contract_options_for_project",
        lambda _project_uid: [("Base Contract", "contract-1")],
    )

    window._v2_save_attributed_contract("leaf-1", "Base Contract")

    assert (
        db.fetchone(
            "SELECT 1 FROM cloud_contract_row_overrides WHERE org_id='local' AND row_id='leaf-1'"
        )
        is None
    )
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "contract_row_override",
            "entity_id": "leaf-1",
            "base_revision": 0,
            "payload": {
                "row_id": "leaf-1",
                "project_id": "project-uid",
                "contract_ids": ["contract-1"],
                "source_window": "flow",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]


def test_attributed_contract_edit_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    monkeypatch.setattr(window, "_v2_row_project_id", lambda row_id: "project-uid")
    monkeypatch.setattr(
        window,
        "_v2_contract_options_for_project",
        lambda _project_uid: [("Base Contract", "contract-1")],
    )

    window._v2_save_attributed_contract("leaf-1", "Base Contract")

    assert (
        db.fetchone(
            "SELECT 1 FROM cloud_contract_row_overrides WHERE org_id='local' AND row_id='leaf-1'"
        )
        is None
    )


def test_off_process_edit_uses_business_api_authority_when_flag_enabled(loaded_window, monkeypatch):
    from costflow.db import OffProcessCostDAO, SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    dao = OffProcessCostDAO(db)
    dao.upsert(
        "local",
        "opc-1",
        project_id="project-uid",
        project_name="Alpha",
        cost_code="03-32",
        amount="100",
        cost_item="Permit",
        cost_desc="City permit",
        payee="Acme Co",
        pay_date="20260701",
        include_in_dynamic="是",
    )
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_off_process_costs(self):
            return {
                "payload": {
                    "rows": [
                        {
                            "id": "opc-1",
                            "project_id": "project-uid",
                            "project_name": "Alpha",
                            "cost_code": "03-32",
                            "amount": "100",
                            "cost_item": "Permit",
                            "cost_desc": "City permit",
                            "payee": "Acme Co",
                            "pay_date": "20260701",
                            "include_in_dynamic": "是",
                            "revision": 4,
                        }
                    ]
                }
            }

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 5,
                "audit_id": "audit-off-process-1",
                "operation_id": "op-off-process-1",
                "diagnostics_id": "diag-off-process-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "off_process_cost",
                    "direct_tables": ["off_process_cost"],
                    "read_models": [
                        "off_process_costs",
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )

    window._v2_save_off_process_field("offproc-opc-1", "op_amount", "100", "150")

    stored = db.fetchone(
        "SELECT amount FROM cloud_off_process_cost WHERE org_id='local' AND id='opc-1'"
    )
    assert stored is not None
    assert stored["amount"] == "100"
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "off_process_cost",
            "entity_id": "opc-1",
            "base_revision": 4,
            "payload": {
                "row_id": "opc-1",
                "project_id": "project-uid",
                "project_name": "Alpha",
                "cost_code": "03-32",
                "amount": "150",
                "cost_item": "Permit",
                "cost_desc": "City permit",
                "vendor_id": "",
                "payee": "Acme Co",
                "pay_date": "20260701",
                "include_in_dynamic": "是",
                "source_window": "off_process_cost",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]


def test_off_process_edit_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )

    window._v2_save_off_process_field("offproc-", "op_cost_item", "", "Permit")

    assert db.fetchone("SELECT 1 FROM cloud_off_process_cost WHERE org_id='local'") is None


def test_off_process_delete_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from PyQt6.QtCore import QItemSelectionModel
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import OffProcessCostDAO, SettingsDAO
    from costflow.services import business_api_read_models as read_models
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    OffProcessCostDAO(db).upsert(
        "local",
        "opc-1",
        project_id="project-uid",
        project_name="Alpha",
        cost_code="03-32",
        amount="100",
        cost_item="Permit",
        payee="Acme Co",
        pay_date="20260701",
        include_in_dynamic="是",
    )
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    monkeypatch.setattr(
        read_models,
        "load_off_process_costs_for_desktop",
        lambda db, cloud: read_models.OffProcessCostReadResult(
            rows=[
                {
                    "id": "opc-1",
                    "project_id": "project-uid",
                    "project_name": "Alpha",
                    "cost_code": "03-32",
                    "amount": "100",
                    "cost_item": "Permit",
                    "cost_desc": "",
                    "vendor_id": "",
                    "payee": "Acme Co",
                    "pay_date": "20260701",
                    "include_in_dynamic": "是",
                }
            ],
            source="api_live",
            snapshot_version="off_process_costs:delete",
        ),
    )

    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_off_process_costs(self):
            return {
                "payload": {
                    "rows": [
                        {
                            "id": "opc-1",
                            "project_id": "project-uid",
                            "project_name": "Alpha",
                            "cost_code": "03-32",
                            "amount": "100",
                            "cost_item": "Permit",
                            "payee": "Acme Co",
                            "pay_date": "20260701",
                            "include_in_dynamic": "是",
                            "revision": 2,
                        }
                    ]
                }
            }

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 3,
                "audit_id": "audit-off-process-delete-1",
                "operation_id": "op-off-process-delete-1",
                "diagnostics_id": "diag-off-process-delete-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "off_process_cost",
                    "direct_tables": ["off_process_cost"],
                    "read_models": [
                        "off_process_costs",
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )
    monkeypatch.setattr(window, "_v2_cloud_authority_active", lambda: False)

    window._v2_on_view_mode_changed(ViewMode.OFF_PROCESS_COST)
    grid = window._v2_dyn_grid
    model = grid.grid_model()
    row_index = next(
        idx
        for idx, row in enumerate(model.rows())
        if row.raw_cells.get("off_process_id") == "opc-1"
    )
    grid.selectionModel().select(
        model.index(row_index, 0),
        QItemSelectionModel.SelectionFlag.ClearAndSelect,
    )

    window._v2_off_process_delete_selected()

    stored = db.fetchone(
        "SELECT is_deleted FROM cloud_off_process_cost WHERE org_id='local' AND id='opc-1'"
    )
    assert stored is not None
    assert int(stored["is_deleted"]) == 0
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "off_process_cost",
            "entity_id": "opc-1",
            "base_revision": 2,
            "payload": {
                "row_id": "opc-1",
                "project_id": "project-uid",
                "is_deleted": True,
                "source_window": "off_process_cost",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]


def test_off_process_delete_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from PyQt6.QtCore import QItemSelectionModel
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import OffProcessCostDAO, SettingsDAO
    from costflow.services import business_api_read_models as read_models
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    OffProcessCostDAO(db).upsert(
        "local",
        "opc-1",
        project_id="project-uid",
        project_name="Alpha",
        cost_code="03-32",
        amount="100",
        cost_item="Permit",
        payee="Acme Co",
        pay_date="20260701",
        include_in_dynamic="是",
    )
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    monkeypatch.setattr(
        read_models,
        "load_off_process_costs_for_desktop",
        lambda _db, _cloud: read_models.OffProcessCostReadResult(
            rows=[
                {
                    "id": "opc-1",
                    "project_id": "project-uid",
                    "project_name": "Alpha",
                    "cost_code": "03-32",
                    "amount": "100",
                    "cost_item": "Permit",
                    "cost_desc": "",
                    "vendor_id": "",
                    "payee": "Acme Co",
                    "pay_date": "20260701",
                    "include_in_dynamic": "是",
                }
            ],
            source="api_live",
            snapshot_version="off_process_costs:offline-delete",
        ),
    )

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )

    window._v2_on_view_mode_changed(ViewMode.OFF_PROCESS_COST)
    grid = window._v2_dyn_grid
    model = grid.grid_model()
    row_index = next(
        idx
        for idx, row in enumerate(model.rows())
        if row.raw_cells.get("off_process_id") == "opc-1"
    )
    grid.selectionModel().select(
        model.index(row_index, 0),
        QItemSelectionModel.SelectionFlag.ClearAndSelect,
    )

    window._v2_off_process_delete_selected()

    stored = db.fetchone(
        "SELECT is_deleted FROM cloud_off_process_cost WHERE org_id='local' AND id='opc-1'"
    )
    assert stored is not None
    assert int(stored["is_deleted"]) == 0


def _configure_off_process_import_entry(window, monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QDialog, QFileDialog

    from costflow.services import excel_safe_read
    from costflow.views import column_mapping_dialog

    rows = [
        ["Project", "Cost Code", "Amount", "Pay Date", "Payee", "Item", "Desc"],
        ["Alpha Project", "OPS-001", "150", "20260701", "Vendor Raw", "Permit", "City permit"],
    ]

    class _Cell:
        def __init__(self, value):
            self.value = value

    class _Sheet:
        def iter_rows(self):
            for row in rows:
                yield [_Cell(value) for value in row]

    class _Workbook:
        sheetnames = ["Sheet1"]

        def __getitem__(self, _name):
            return _Sheet()

    class _Dialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, *_args, **_kwargs):
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def selection(self):
            return {
                "project_name": "Project",
                "cost_code": "Cost Code",
                "amount": "Amount",
                "pay_date": "Pay Date",
                "payee": "Payee",
                "cost_item": "Item",
                "cost_desc": "Desc",
            }

    monkeypatch.setattr(window, "_v2_guard_import", lambda *a, **k: True)
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *a, **k: ("C:/fake/off-process.xlsx", "")),
    )
    monkeypatch.setattr(excel_safe_read, "safe_load_workbook", lambda *a, **k: _Workbook())
    monkeypatch.setattr(column_mapping_dialog, "ColumnMappingDialog", _Dialog)
    monkeypatch.setattr(
        window,
        "_v2_project_resolver",
        lambda: SimpleNamespace(
            resolve_token=lambda _token: SimpleNamespace(
                project_id="project-uid",
                project_name="Alpha",
            )
        ),
    )
    monkeypatch.setattr(
        window,
        "_v2_vendor_resolver",
        lambda: SimpleNamespace(
            resolve_one=lambda _token: SimpleNamespace(
                vendor_id="vendor-uid",
                vendor_name="Acme Co",
            )
        ),
    )
    window._costflow_cost_codes = {"OPS-001": SimpleNamespace(code="03-32")}


def _configure_project_budget_import_entry(window, monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox

    from costflow.services import project_budget_workbook
    from costflow.views import budget_workbook
    from costflow.views.grid_columns import ViewMode

    scan = {
        "path": "C:/fake/project-budget.xlsx",
        "sheet_name": "Alpha Budget",
        "header_row_number": 1,
        "column_label_map": {"0": "cost_code", "1": "budget"},
        "grid": {
            "values": [["Cost Code", "Budget"], ["01-00-0010", "1000"], ["", "3000"]],
            "styles": {},
            "merges": [],
            "col_widths": [18.0, 14.0],
            "freeze_row": 1,
            "freeze_col": 0,
            "outline": [0, 0, 0],
            "n_rows": 3,
            "n_cols": 2,
        },
        "values_only": False,
    }
    info_calls = []
    warning_calls = []
    reload_calls = []

    class _Dialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, *_args, **_kwargs):
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def selections(self):
            return [(dict(scan), "project-1", "Alpha")]

    monkeypatch.setattr(window, "_v2_guard_import", lambda *a, **k: True)
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        staticmethod(lambda *a, **k: (["C:/fake/project-budget.xlsx"], "")),
    )
    monkeypatch.setattr(
        project_budget_workbook,
        "scan_budget_files",
        lambda *_args, **_kwargs: [dict(scan)],
    )
    monkeypatch.setattr(
        project_budget_workbook,
        "build_version_payload",
        lambda *_args, **_kwargs: {
            "imported_at": "1",
            "imported_by": "tester",
            "budget_amount": 3000.0,
            "source_file_name": "project-budget.xlsx",
            "source_sheet_name": "Alpha Budget",
            "header_row_number": 1,
            "summary_row_index": 2,
            "original_columns": ["Cost Code", "Budget"],
            "snapshot": dict(scan["grid"]),
            "column_label_map": {"0": "cost_code", "1": "budget"},
            "recognized": {"1": {"cost_code": "01-00-0010 Framing", "desc_zh": "Framing"}},
        },
    )
    monkeypatch.setattr(budget_workbook, "BudgetProjectMatchDialog", _Dialog)
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(
            lambda *args, **kwargs: (
                info_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )
    window._v2_view_mode = ViewMode.PROJECT_BUDGET
    window._v2_budget_workbook = SimpleNamespace(reload=lambda: reload_calls.append(True))
    return {
        "info_calls": info_calls,
        "warning_calls": warning_calls,
        "reload_calls": reload_calls,
    }


def _seed_project_budget_history(window, *, project_id: str = "project-1"):
    from costflow.db import MasterDataMirrorDAO, ProjectBudgetVersionDAO
    from costflow.master_data_sync import LOCAL_ORG_ID

    db = window._costflow_db
    MasterDataMirrorDAO(db).upsert_project(
        LOCAL_ORG_ID, project_id, "Alpha", "", project_number="P-001"
    )
    dao = ProjectBudgetVersionDAO(db)

    def _version(version_id: str, amount: float, *, source_file_name: str) -> dict[str, object]:
        text_amount = str(int(amount))
        return {
            "version_id": version_id,
            "imported_at": version_id[-1],
            "imported_by": "tester",
            "budget_amount": amount,
            "source_file_name": source_file_name,
            "source_sheet_name": "Alpha Budget",
            "header_row_number": 1,
            "summary_row_index": 2,
            "original_columns": ["Cost Code", "Budget"],
            "snapshot": {
                "values": [["Cost Code", "Budget"], ["01-00-0010", text_amount], ["", text_amount]],
                "styles": {},
                "merges": [],
                "col_widths": [18.0, 14.0],
                "freeze_row": 1,
                "freeze_col": 0,
                "outline": [0, 0, 0],
                "n_rows": 3,
                "n_cols": 2,
            },
            "column_label_map": {"0": "cost_code", "1": "budget"},
            "recognized": {"1": {"cost_code": "01-00-0010 Framing", "desc_zh": "Framing"}},
        }

    dao.add_version(
        LOCAL_ORG_ID, project_id, _version("budget-v1", 1000.0, source_file_name="v1.xlsx")
    )
    dao.add_version(
        LOCAL_ORG_ID, project_id, _version("budget-v2", 2000.0, source_file_name="v2.xlsx")
    )
    return db


def test_off_process_import_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _configure_off_process_import_entry(window, monkeypatch)

    commits = []
    full_sync_calls = []
    mark_imported_calls = []
    recalc_calls = []
    bulk_calls = []
    before_count = int(
        db.fetchone("SELECT COUNT(1) AS c FROM cloud_off_process_cost WHERE org_id='local'")["c"]
    )

    class _Client:
        def is_available(self) -> bool:
            return True

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-off-process-import-1",
                "operation_id": "op-off-process-import-1",
                "diagnostics_id": "diag-off-process-import-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "off_process_cost",
                    "direct_tables": ["off_process_cost"],
                    "read_models": [
                        "off_process_costs",
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.BusinessApiFileImportAdapter",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(
        window,
        "_v2_enqueue_master_table_full",
        lambda *args: full_sync_calls.append(args),
    )
    monkeypatch.setattr(
        window,
        "_v2_mark_imported",
        lambda kind, ids: mark_imported_calls.append((kind, list(ids))),
    )
    monkeypatch.setattr(window, "_v2_recalc_and_refresh", lambda: recalc_calls.append(True))
    monkeypatch.setattr(window, "_v2_log_bulk_import", lambda **kwargs: bulk_calls.append(kwargs))
    lifecycle_calls = []
    refresh_calls = []
    monkeypatch.setattr(
        window,
        "_v2_run_business_import_file_lifecycle",
        lambda **kwargs: lifecycle_calls.append(kwargs) or ("confirmed", {"rows_imported": 1}),
    )
    monkeypatch.setattr(
        window,
        "_v2_refresh_after_business_import",
        lambda import_type: refresh_calls.append(import_type),
    )

    window._v2_import_off_process_cost()

    after_count = int(
        db.fetchone("SELECT COUNT(1) AS c FROM cloud_off_process_cost WHERE org_id='local'")["c"]
    )
    assert after_count == before_count
    assert full_sync_calls == []
    assert recalc_calls == []
    assert bulk_calls == []
    assert mark_imported_calls == []
    assert commits == []
    assert lifecycle_calls[0]["import_type"] == "off_process_cost"
    assert refresh_calls == ["off_process_cost"]


def test_off_process_import_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _configure_off_process_import_entry(window, monkeypatch)

    warnings = []
    full_sync_calls = []
    mark_imported_calls = []
    recalc_calls = []
    bulk_calls = []
    before_count = int(
        db.fetchone("SELECT COUNT(1) AS c FROM cloud_off_process_cost WHERE org_id='local'")["c"]
    )

    from costflow.services.business_api_client import BusinessApiUnavailable

    def unavailable_adapter(*_args, **_kwargs):
        raise BusinessApiUnavailable("business API unavailable")

    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.BusinessApiFileImportAdapter",
        unavailable_adapter,
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *args, **kwargs: warnings.append((args, kwargs))),
    )
    monkeypatch.setattr(
        window,
        "_v2_enqueue_master_table_full",
        lambda *args: full_sync_calls.append(args),
    )
    monkeypatch.setattr(
        window,
        "_v2_mark_imported",
        lambda kind, ids: mark_imported_calls.append((kind, list(ids))),
    )
    monkeypatch.setattr(window, "_v2_recalc_and_refresh", lambda: recalc_calls.append(True))
    monkeypatch.setattr(window, "_v2_log_bulk_import", lambda **kwargs: bulk_calls.append(kwargs))

    window._v2_import_off_process_cost()

    after_count = int(
        db.fetchone("SELECT COUNT(1) AS c FROM cloud_off_process_cost WHERE org_id='local'")["c"]
    )
    assert after_count == before_count
    assert full_sync_calls == []
    assert mark_imported_calls == []
    assert recalc_calls == []
    assert bulk_calls == []
    assert len(warnings) == 1
    from costflow.services.i18n import t

    warning_text = warnings[0][0][2]
    assert t("import.failed.code").format(code="business_api_error") in warning_text
    assert "BusinessApiUnavailable" not in warnings[0][0][2]
    assert t("import.failed.diagnostics").format(diagnostics_id="").rstrip() in warning_text


def test_project_budget_import_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    ui = _configure_project_budget_import_entry(window, monkeypatch)

    commits = []
    bulk_calls = []
    before_count = int(
        db.fetchone("SELECT COUNT(1) AS c FROM cloud_project_budget_versions WHERE org_id='local'")[
            "c"
        ]
    )

    class _Client:
        def is_available(self) -> bool:
            return True

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-project-budget-1",
                "operation_id": "op-project-budget-1",
                "diagnostics_id": "diag-project-budget-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "project_budget_version",
                    "direct_tables": ["project_budget_versions", "project_budget_tabs"],
                    "read_models": [
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    monkeypatch.setattr(window, "_v2_log_bulk_import", lambda **kwargs: bulk_calls.append(kwargs))

    window._v2_import_project_budget()

    after_count = int(
        db.fetchone("SELECT COUNT(1) AS c FROM cloud_project_budget_versions WHERE org_id='local'")[
            "c"
        ]
    )
    assert after_count == before_count
    assert ui["warning_calls"] == []
    assert ui["reload_calls"] == [True]
    assert len(ui["info_calls"]) == 1
    assert bulk_calls == [
        {
            "entity_type": "budget",
            "row_count": 1,
            "file_name": "project-budget.xlsx",
            "view_label": "项目预算导入",
            "label": "项目预算导入·1 个项目",
        }
    ]
    assert len(commits) == 1
    assert commits[0]["entity_type"] == "project_budget_version"
    assert commits[0]["entity_id"] == "project-1"
    assert commits[0]["base_revision"] == 0
    assert commits[0]["payload"]["project_id"] == "project-1"
    assert commits[0]["payload"]["source_window"] == "project_budget_import"
    assert commits[0]["payload"]["version"]["tab_alias"] == "Alpha"
    assert commits[0]["payload"]["version"]["source_file_name"] == "project-budget.xlsx"
    assert commits[0]["payload"]["version"]["version_id"]


def test_project_budget_import_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models as read_models

    window = loaded_window
    db = window._costflow_db
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    ui = _configure_project_budget_import_entry(window, monkeypatch)

    bulk_calls = []
    before_count = int(
        db.fetchone("SELECT COUNT(1) AS c FROM cloud_project_budget_versions WHERE org_id='local'")[
            "c"
        ]
    )

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    monkeypatch.setattr(window, "_v2_log_bulk_import", lambda **kwargs: bulk_calls.append(kwargs))

    window._v2_import_project_budget()

    after_count = int(
        db.fetchone("SELECT COUNT(1) AS c FROM cloud_project_budget_versions WHERE org_id='local'")[
            "c"
        ]
    )
    assert after_count == before_count
    assert ui["reload_calls"] == []
    assert ui["info_calls"] == []
    assert len(ui["warning_calls"]) == 1
    _assert_sanitized_diagnostics(
        ui["warning_calls"][0][0][2],
        "business api is unavailable",
        "online cloud authority",
    )
    assert bulk_calls == []


def test_project_budget_sheet_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    import json

    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []
    warning_calls = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-project-budget-update-current-1",
                "operation_id": "op-project-budget-update-current-1",
                "diagnostics_id": "diag-project-budget-update-current-1",
                "impacted": {
                    "operation": "update_current",
                    "entity_type": "project_budget_version",
                    "direct_tables": ["project_budget_versions"],
                    "read_models": [
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        sheet = workbook.tabs.widget(1)
        assert sheet is not None
        assert sheet.model.setData(sheet.model.index(1, 3), "EDITED") is True
    finally:
        workbook.deleteLater()

    current = ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-1")
    assert current is not None
    assert json.loads(current["snapshot_json"])["values"][1][1] == "2000"
    assert warning_calls == []
    assert len(commits) == 1
    assert commits[0]["operation"] == "update_current"
    assert commits[0]["entity_type"] == "project_budget_version"
    assert commits[0]["entity_id"] == "project-1"
    assert commits[0]["base_revision"] == 0
    assert commits[0]["payload"]["project_id"] == "project-1"
    assert commits[0]["payload"]["snapshot"]["values"][1][1] == "EDITED"
    assert commits[0]["payload"]["recognized"]["1"]["cost_code"] == "01-00-0010 Framing"
    assert commits[0]["payload"]["column_label_map"] == {"0": "cost_code", "1": "budget"}
    assert commits[0]["payload"]["summary_row_index"] == 2
    assert commits[0]["payload"]["summary_row_manual"] is False
    assert commits[0]["payload"]["budget_amount"] == 2000.0
    assert commits[0]["payload"]["source_window"] == "project_budget_sheet"


def test_project_budget_sheet_edit_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    import json

    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    warning_calls = []

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        sheet = workbook.tabs.widget(1)
        assert sheet is not None
        assert sheet.model.setData(sheet.model.index(1, 3), "EDITED") is True
        reverted = workbook.tabs.widget(1)
        assert reverted is not None
        assert reverted.model.data(reverted.model.index(1, 3)) == "2000"
    finally:
        workbook.deleteLater()

    current = ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-1")
    assert current is not None
    assert json.loads(current["snapshot_json"])["values"][1][1] == "2000"
    assert len(warning_calls) == 1
    _assert_sanitized_diagnostics(
        warning_calls[0][0][2],
        "business api is unavailable",
        "online cloud authority",
    )


def test_project_budget_set_current_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QDialog, QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import (
        BudgetVersionHistoryDialog,
        ProjectBudgetWorkbookWidget,
    )

    window = loaded_window
    db = _seed_project_budget_history(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []
    reload_calls = []
    recalc_calls = []
    info_calls = []
    warning_calls = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-project-budget-set-current-1",
                "operation_id": "op-project-budget-set-current-1",
                "diagnostics_id": "diag-project-budget-set-current-1",
                "impacted": {
                    "operation": "set_current",
                    "entity_type": "project_budget_version",
                    "direct_tables": ["project_budget_versions", "project_budget_tabs"],
                    "read_models": [
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [],
            }

    def _exec(self):
        self._set_current("budget-v1")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    monkeypatch.setattr(BudgetVersionHistoryDialog, "exec", _exec)
    monkeypatch.setattr(window, "_v2_recalc_and_refresh", lambda: recalc_calls.append(True))
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(
            lambda *args, **kwargs: (
                info_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        workbook.open_version_history("project-1")
    finally:
        workbook.deleteLater()

    current = ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-1")
    assert current is not None
    assert current["version_id"] == "budget-v2"
    assert reload_calls == [True]
    assert recalc_calls == [True]
    assert len(info_calls) == 1
    assert warning_calls == []
    assert len(commits) == 1
    assert commits[0]["operation"] == "set_current"
    assert commits[0]["entity_type"] == "project_budget_version"
    assert commits[0]["entity_id"] == "project-1"
    assert commits[0]["base_revision"] == 0
    assert commits[0]["payload"]["project_id"] == "project-1"
    assert commits[0]["payload"]["version_id"] == "budget-v1"
    assert commits[0]["payload"]["source_window"] == "project_budget_history"


def test_project_budget_set_current_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QDialog, QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import (
        BudgetVersionHistoryDialog,
        ProjectBudgetWorkbookWidget,
    )

    window = loaded_window
    db = _seed_project_budget_history(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    reload_calls = []
    recalc_calls = []
    info_calls = []
    warning_calls = []

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    def _exec(self):
        self._set_current("budget-v1")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    monkeypatch.setattr(BudgetVersionHistoryDialog, "exec", _exec)
    monkeypatch.setattr(window, "_v2_recalc_and_refresh", lambda: recalc_calls.append(True))
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(
            lambda *args, **kwargs: (
                info_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        workbook.open_version_history("project-1")
    finally:
        workbook.deleteLater()

    current = ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-1")
    assert current is not None
    assert current["version_id"] == "budget-v2"
    assert reload_calls == []
    assert recalc_calls == []
    assert info_calls == []
    assert len(warning_calls) == 1
    _assert_sanitized_diagnostics(
        warning_calls[0][0][2],
        "business api is unavailable",
        "online cloud authority",
    )


def test_project_budget_soft_delete_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []
    reload_calls = []
    warning_calls = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-project-budget-soft-delete-1",
                "operation_id": "op-project-budget-soft-delete-1",
                "diagnostics_id": "diag-project-budget-soft-delete-1",
                "impacted": {
                    "operation": "soft_delete",
                    "entity_type": "project_budget_version",
                    "direct_tables": ["project_budget_versions", "project_budget_tabs"],
                    "read_models": [
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        workbook._soft_delete_tab("project-1")
    finally:
        workbook.deleteLater()

    assert [str(t["project_id"]) for t in ProjectBudgetVersionDAO(db).list_tabs(LOCAL_ORG_ID)] == [
        "project-1"
    ]
    assert reload_calls == [True]
    assert warning_calls == []
    assert len(commits) == 1
    assert commits[0]["operation"] == "soft_delete"
    assert commits[0]["entity_type"] == "project_budget_version"
    assert commits[0]["entity_id"] == "project-1"
    assert commits[0]["base_revision"] == 0
    assert commits[0]["payload"]["project_id"] == "project-1"
    assert commits[0]["payload"]["source_window"] == "project_budget_tab_menu"


def test_project_budget_soft_delete_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    reload_calls = []
    warning_calls = []

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        workbook._soft_delete_tab("project-1")
    finally:
        workbook.deleteLater()

    assert [str(t["project_id"]) for t in ProjectBudgetVersionDAO(db).list_tabs(LOCAL_ORG_ID)] == [
        "project-1"
    ]
    assert reload_calls == []
    assert len(warning_calls) == 1
    _assert_sanitized_diagnostics(
        warning_calls[0][0][2],
        "business api is unavailable",
        "online cloud authority",
    )


def test_project_budget_restore_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    ProjectBudgetVersionDAO(db).soft_delete_tab(LOCAL_ORG_ID, "project-1")
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []
    reload_calls = []
    select_calls = []
    warning_calls = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-project-budget-restore-1",
                "operation_id": "op-project-budget-restore-1",
                "diagnostics_id": "diag-project-budget-restore-1",
                "impacted": {
                    "operation": "restore",
                    "entity_type": "project_budget_version",
                    "direct_tables": ["project_budget_versions", "project_budget_tabs"],
                    "read_models": [
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    monkeypatch.setattr(
        QInputDialog,
        "getItem",
        staticmethod(lambda *args, **kwargs: ("Alpha", True)),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        monkeypatch.setattr(
            workbook, "select_project_tab", lambda pid: select_calls.append(pid) or True
        )
        workbook._on_restore_clicked()
    finally:
        workbook.deleteLater()

    assert [
        str(t["project_id"]) for t in ProjectBudgetVersionDAO(db).deleted_tabs(LOCAL_ORG_ID)
    ] == ["project-1"]
    assert reload_calls == [True]
    assert select_calls == ["project-1"]
    assert warning_calls == []
    assert len(commits) == 1
    assert commits[0]["operation"] == "restore"
    assert commits[0]["entity_type"] == "project_budget_version"
    assert commits[0]["entity_id"] == "project-1"
    assert commits[0]["base_revision"] == 0
    assert commits[0]["payload"]["project_id"] == "project-1"
    assert commits[0]["payload"]["source_window"] == "project_budget_restore"


def test_project_budget_restore_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    ProjectBudgetVersionDAO(db).soft_delete_tab(LOCAL_ORG_ID, "project-1")
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    reload_calls = []
    select_calls = []
    warning_calls = []

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    monkeypatch.setattr(
        QInputDialog,
        "getItem",
        staticmethod(lambda *args, **kwargs: ("Alpha", True)),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        monkeypatch.setattr(
            workbook, "select_project_tab", lambda pid: select_calls.append(pid) or True
        )
        workbook._on_restore_clicked()
    finally:
        workbook.deleteLater()

    assert [
        str(t["project_id"]) for t in ProjectBudgetVersionDAO(db).deleted_tabs(LOCAL_ORG_ID)
    ] == ["project-1"]
    assert reload_calls == []
    assert select_calls == []
    assert len(warning_calls) == 1
    _assert_sanitized_diagnostics(
        warning_calls[0][0][2],
        "business api is unavailable",
        "online cloud authority",
    )


def test_project_budget_rename_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.db import MasterDataMirrorDAO, ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    MasterDataMirrorDAO(db).upsert_project(
        LOCAL_ORG_ID, "project-2", "Beta", "", project_number="P-002"
    )
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []
    reload_calls = []
    select_calls = []
    warning_calls = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-project-budget-rename-1",
                "operation_id": "op-project-budget-rename-1",
                "diagnostics_id": "diag-project-budget-rename-1",
                "impacted": {
                    "operation": "rename",
                    "entity_type": "project_budget_version",
                    "direct_tables": [
                        "project_budget_versions",
                        "project_budget_tabs",
                        "budget_rows",
                    ],
                    "read_models": [
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [
                    {
                        "job_id": "job-project-budget-rename-1",
                        "job_type": "recalculate_project_rollups",
                        "status": "queued",
                        "cache_scopes": ["project", "global"],
                        "project_ids": ["project-1", "project-2"],
                        "source_key": "",
                        "source_batch_id": "",
                    }
                ],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    monkeypatch.setattr(
        QInputDialog,
        "getItem",
        staticmethod(lambda *args, **kwargs: ("Beta  (project-2)", True)),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        monkeypatch.setattr(
            workbook, "select_project_tab", lambda pid: select_calls.append(pid) or True
        )
        workbook._rename_tab("project-1")
    finally:
        workbook.deleteLater()

    assert ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-1") is not None
    assert ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-2") is None
    assert reload_calls == [True]
    assert select_calls == ["project-2"]
    assert warning_calls == []
    assert len(commits) == 1
    assert commits[0]["operation"] == "rename"
    assert commits[0]["entity_type"] == "project_budget_version"
    assert commits[0]["entity_id"] == "project-1"
    assert commits[0]["base_revision"] == 0
    assert commits[0]["guard_revisions"] == {"project_budget_version:project-2": 0}
    assert commits[0]["payload"]["project_id"] == "project-1"
    assert commits[0]["payload"]["new_project_id"] == "project-2"
    assert commits[0]["payload"]["new_alias"] == "Beta"
    assert commits[0]["payload"]["source_window"] == "project_budget_tab_menu"


def test_project_budget_rename_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.db import MasterDataMirrorDAO, ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    MasterDataMirrorDAO(db).upsert_project(
        LOCAL_ORG_ID, "project-2", "Beta", "", project_number="P-002"
    )
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    reload_calls = []
    select_calls = []
    warning_calls = []

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    monkeypatch.setattr(
        QInputDialog,
        "getItem",
        staticmethod(lambda *args, **kwargs: ("Beta  (project-2)", True)),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        monkeypatch.setattr(
            workbook, "select_project_tab", lambda pid: select_calls.append(pid) or True
        )
        workbook._rename_tab("project-1")
    finally:
        workbook.deleteLater()

    assert ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-1") is not None
    assert ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-2") is None
    assert reload_calls == []
    assert select_calls == []
    assert len(warning_calls) == 1
    _assert_sanitized_diagnostics(
        warning_calls[0][0][2],
        "business api is unavailable",
        "online cloud authority",
    )


def test_project_budget_hard_delete_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []
    reload_calls = []
    recalc_calls = []
    warning_calls = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def commit_mutation(self, payload):
            commits.append(payload)
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-project-budget-hard-delete-1",
                "operation_id": "op-project-budget-hard-delete-1",
                "diagnostics_id": "diag-project-budget-hard-delete-1",
                "impacted": {
                    "operation": "hard_delete",
                    "entity_type": "project_budget_version",
                    "direct_tables": [
                        "project_budget_versions",
                        "project_budget_tabs",
                        "budget_rows",
                    ],
                    "read_models": [
                        "project_cost_summary",
                        "analysis_views",
                        "report_snapshots",
                    ],
                    "compute_jobs": ["recalculate_project_rollups"],
                    "cache_scopes": ["project", "global"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )
    monkeypatch.setattr(window, "_v2_recalc_and_refresh", lambda: recalc_calls.append(True))

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        workbook._hard_delete_tab("project-1")
    finally:
        workbook.deleteLater()

    assert ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-1") is not None
    assert [str(t["project_id"]) for t in ProjectBudgetVersionDAO(db).list_tabs(LOCAL_ORG_ID)] == [
        "project-1"
    ]
    assert reload_calls == [True]
    assert recalc_calls == [True]
    assert warning_calls == []
    assert len(commits) == 1
    assert commits[0]["operation"] == "hard_delete"
    assert commits[0]["entity_type"] == "project_budget_version"
    assert commits[0]["entity_id"] == "project-1"
    assert commits[0]["base_revision"] == 0
    assert commits[0]["payload"]["project_id"] == "project-1"
    assert commits[0]["payload"]["source_window"] == "project_budget_tab_menu"


def test_project_budget_hard_delete_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import ProjectBudgetVersionDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    window = loaded_window
    db = _seed_project_budget_history(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    reload_calls = []
    recalc_calls = []
    warning_calls = []

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda *args, **kwargs: (
                warning_calls.append((args, kwargs)) or QMessageBox.StandardButton.Ok
            )
        ),
    )
    monkeypatch.setattr(window, "_v2_recalc_and_refresh", lambda: recalc_calls.append(True))

    workbook = ProjectBudgetWorkbookWidget(window=window)
    try:
        monkeypatch.setattr(workbook, "reload", lambda: reload_calls.append(True))
        workbook._hard_delete_tab("project-1")
    finally:
        workbook.deleteLater()

    assert ProjectBudgetVersionDAO(db).current_for_project(LOCAL_ORG_ID, "project-1") is not None
    assert [str(t["project_id"]) for t in ProjectBudgetVersionDAO(db).list_tabs(LOCAL_ORG_ID)] == [
        "project-1"
    ]
    assert reload_calls == []
    assert recalc_calls == []
    assert len(warning_calls) == 1
    _assert_sanitized_diagnostics(
        warning_calls[0][0][2],
        "business api is unavailable",
        "online cloud authority",
    )


def test_project_info_custom_column_structure_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import ProjectInfoPresenter
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(LOCAL_ORG_ID, "project-uid", "Original Name", "", project_number="S0500")
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []
    state: dict[str, dict[str, object]] = {}

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_project_info(self):
            view = ProjectInfoPresenter(db, org_id=LOCAL_ORG_ID).build_view()
            payload = asdict(view)
            payload["custom_columns"] = [
                dict(item)
                for item in sorted(
                    state.values(), key=lambda item: int(item.get("order_index") or 1000)
                )
                if not bool(item.get("is_deleted"))
            ]
            payload["all_custom_columns"] = [
                dict(item)
                for item in sorted(
                    state.values(), key=lambda item: int(item.get("order_index") or 1000)
                )
            ]
            payload["entity_revisions"] = {}
            return {"payload": payload}

        def commit_mutation(self, payload):
            commits.append(payload)
            body = payload["payload"]
            column_key = str(body["column_key"])
            current = dict(state.get(column_key) or {})
            next_revision = int(current.get("revision") or 0) + 1
            state[column_key] = {
                "view_key": "project_info",
                "column_key": column_key,
                "label": str(body.get("label") or current.get("label") or column_key),
                "value_type": str(body.get("value_type") or current.get("value_type") or "text"),
                "order_index": int(body.get("order_index") or current.get("order_index") or 1000),
                "created_by": str(body.get("created_by") or current.get("created_by") or "local"),
                "revision": next_revision,
                "is_deleted": 1 if body.get("is_deleted") else 0,
            }
            return {
                "ok": True,
                "revision": next_revision,
                "audit_id": f"audit-project-info-custom-column-{next_revision}",
                "operation_id": f"op-project-info-custom-column-{next_revision}",
                "diagnostics_id": f"diag-project-info-custom-column-{next_revision}",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "custom_column",
                    "direct_tables": ["custom_columns"],
                    "read_models": ["project_info", "project_cost_summary"],
                    "compute_jobs": [],
                    "cache_scopes": ["global"],
                },
                "queued_jobs": [],
            }

    client = _Client()
    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )
    monkeypatch.setattr(
        "costflow.services.business_api_read_models.build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )

    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    window._v2_add_project_info_custom_column("Reviewer Note", "custom_note")

    assert (
        db.fetchone(
            """
        SELECT 1 FROM cloud_custom_columns
        WHERE org_id='local' AND view_key='project_info' AND column_key='custom_note'
        """
        )
        is None
    )
    assert "custom_note" in [col.key for col in window._v2_dyn_grid.grid_model().columns()]

    window._v2_soft_delete_project_info_custom_column("custom_note")

    assert (
        db.fetchone(
            """
        SELECT 1 FROM cloud_custom_columns
        WHERE org_id='local' AND view_key='project_info' AND column_key='custom_note'
        """
        )
        is None
    )
    assert "custom_note" not in [col.key for col in window._v2_dyn_grid.grid_model().columns()]

    window._v2_hidden_keys.add("custom_note")
    window._v2_restore_project_info_custom_column("custom_note")

    assert "custom_note" not in window._v2_hidden_keys
    assert "custom_note" in [col.key for col in window._v2_dyn_grid.grid_model().columns()]
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "custom_column",
            "entity_id": "project_info:custom_note",
            "base_revision": 0,
            "payload": {
                "view_key": "project_info",
                "column_key": "custom_note",
                "label": "Reviewer Note",
                "value_type": "text",
                "order_index": 1000,
                "created_by": "local",
                "is_deleted": 0,
                "source_window": "project_info",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        },
        {
            "operation": "upsert",
            "entity_type": "custom_column",
            "entity_id": "project_info:custom_note",
            "base_revision": 1,
            "payload": {
                "view_key": "project_info",
                "column_key": "custom_note",
                "is_deleted": 1,
                "source_window": "project_info",
            },
            "client_mutation_id": commits[1]["client_mutation_id"],
        },
        {
            "operation": "upsert",
            "entity_type": "custom_column",
            "entity_id": "project_info:custom_note",
            "base_revision": 2,
            "payload": {
                "view_key": "project_info",
                "column_key": "custom_note",
                "label": "Reviewer Note",
                "value_type": "text",
                "order_index": 1000,
                "created_by": "local",
                "is_deleted": 0,
                "source_window": "project_info",
            },
            "client_mutation_id": commits[2]["client_mutation_id"],
        },
    ]


def test_cost_summary_custom_column_structure_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.services.project_views import CostSummaryFilter, CostSummaryPresenter
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db, _row = _seed_cost_summary_project(window)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    commits = []
    state: dict[str, dict[str, object]] = {}

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_cost_summary(
            self,
            *,
            project_ids=(),
            project_types=(),
            cost_owners=(),
            include_unconfirmed=True,
            cached_only=False,
        ):
            filters = CostSummaryFilter(
                cost_owners=frozenset(cost_owners),
                project_types=frozenset(project_types),
                project_ids=frozenset(project_ids),
            )
            view = CostSummaryPresenter(db, org_id=LOCAL_ORG_ID).build_view(
                filters=filters,
                user_id=window._current_user_id(),
                include_unconfirmed=include_unconfirmed,
                cached_only=cached_only,
            )
            payload = (
                asdict(view)
                if view is not None
                else {
                    "view_key": "cost_summary",
                    "rows": [],
                    "hidden_columns": [],
                }
            )
            payload["custom_columns"] = [
                dict(item)
                for item in sorted(
                    state.values(), key=lambda item: int(item.get("order_index") or 1000)
                )
                if not bool(item.get("is_deleted"))
            ]
            payload["all_custom_columns"] = [
                dict(item)
                for item in sorted(
                    state.values(), key=lambda item: int(item.get("order_index") or 1000)
                )
            ]
            payload["entity_revisions"] = {}
            return {"payload": payload}

        def commit_mutation(self, payload):
            commits.append(payload)
            body = payload["payload"]
            column_key = str(body["column_key"])
            current = dict(state.get(column_key) or {})
            next_revision = int(current.get("revision") or 0) + 1
            state[column_key] = {
                "view_key": "cost_summary",
                "column_key": column_key,
                "label": str(body.get("label") or current.get("label") or column_key),
                "value_type": str(body.get("value_type") or current.get("value_type") or "text"),
                "order_index": int(body.get("order_index") or current.get("order_index") or 1000),
                "created_by": str(body.get("created_by") or current.get("created_by") or "local"),
                "revision": next_revision,
                "is_deleted": 1 if body.get("is_deleted") else 0,
            }
            return {
                "ok": True,
                "revision": next_revision,
                "audit_id": f"audit-cost-summary-custom-column-{next_revision}",
                "operation_id": f"op-cost-summary-custom-column-{next_revision}",
                "diagnostics_id": f"diag-cost-summary-custom-column-{next_revision}",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "custom_column",
                    "direct_tables": ["custom_columns"],
                    "read_models": ["project_info", "project_cost_summary"],
                    "compute_jobs": [],
                    "cache_scopes": ["global"],
                },
                "queued_jobs": [],
            }

    client = _Client()
    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )
    monkeypatch.setattr(
        "costflow.services.business_api_read_models.build_business_api_client_from_cloud",
        lambda db, cloud: client,
    )

    window._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
    window._v2_add_cost_summary_custom_column("Reviewer Note", "custom_note")

    assert (
        db.fetchone(
            """
        SELECT 1 FROM cloud_custom_columns
        WHERE org_id='local' AND view_key='cost_summary' AND column_key='custom_note'
        """
        )
        is None
    )
    assert "custom_note" in [col.key for col in window._v2_dyn_grid.grid_model().columns()]

    window._v2_soft_delete_cost_summary_custom_column("custom_note")

    assert (
        db.fetchone(
            """
        SELECT 1 FROM cloud_custom_columns
        WHERE org_id='local' AND view_key='cost_summary' AND column_key='custom_note'
        """
        )
        is None
    )
    assert "custom_note" not in [col.key for col in window._v2_dyn_grid.grid_model().columns()]

    window._v2_hidden_keys.add("custom_note")
    window._v2_restore_cost_summary_custom_column("custom_note")

    assert "custom_note" not in window._v2_hidden_keys
    assert "custom_note" in [col.key for col in window._v2_dyn_grid.grid_model().columns()]
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "custom_column",
            "entity_id": "cost_summary:custom_note",
            "base_revision": 0,
            "payload": {
                "view_key": "cost_summary",
                "column_key": "custom_note",
                "label": "Reviewer Note",
                "value_type": "text",
                "order_index": 1000,
                "created_by": "local",
                "is_deleted": 0,
                "source_window": "cost_summary",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        },
        {
            "operation": "upsert",
            "entity_type": "custom_column",
            "entity_id": "cost_summary:custom_note",
            "base_revision": 1,
            "payload": {
                "view_key": "cost_summary",
                "column_key": "custom_note",
                "is_deleted": 1,
                "source_window": "cost_summary",
            },
            "client_mutation_id": commits[1]["client_mutation_id"],
        },
        {
            "operation": "upsert",
            "entity_type": "custom_column",
            "entity_id": "cost_summary:custom_note",
            "base_revision": 2,
            "payload": {
                "view_key": "cost_summary",
                "column_key": "custom_note",
                "label": "Reviewer Note",
                "value_type": "text",
                "order_index": 1000,
                "created_by": "local",
                "is_deleted": 0,
                "source_window": "cost_summary",
            },
            "client_mutation_id": commits[2]["client_mutation_id"],
        },
    ]


def test_vendor_master_edit_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.project_map import Vendor, VendorIndex
    from costflow.services import business_api_read_models as read_models
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_vendor(LOCAL_ORG_ID, "vendor-uid", "Acme Co", vendor_number="V1")
    window._costflow_vendors = VendorIndex(
        [Vendor(vendor_id="vendor-uid", name="Acme Co", vendor_number="V1")]
    )
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _enter_verified_online_authority(window, monkeypatch)

    commits = []
    authoritative = {
        "vendor_uid": "vendor-uid",
        "vendor_number": "V1",
        "vendor_name": "Acme Co",
        "scope_of_work": "",
        "revision": 5,
    }

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_vendors(self):
            return {"payload": [dict(authoritative)]}

        def commit_mutation(self, payload):
            commits.append(payload)
            authoritative["vendor_name"] = payload["payload"]["new_value"]
            authoritative["revision"] = 6
            return {
                "ok": True,
                "revision": 6,
                "audit_id": "audit-vendor-1",
                "operation_id": "op-vendor-1",
                "diagnostics_id": "diag-vendor-1",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "vendor_master",
                    "direct_tables": ["vendor_master"],
                    "read_models": ["vendor_resolution"],
                    "compute_jobs": ["rebuild_vendor_resolution"],
                    "cache_scopes": ["vendor"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    after_calls = []
    monkeypatch.setattr(window, "_v2_after_master_data_changed", lambda: after_calls.append(True))

    window._v2_on_cell_edited(
        "supplier-vendor-uid",
        "supplier_name",
        "Acme Co",
        "Renamed Via API",
    )

    rows = dao.list_vendors(LOCAL_ORG_ID)
    assert [(r["vendor_id"], r["vendor_name"]) for r in rows if r["vendor_id"] == "vendor-uid"] == [
        ("vendor-uid", "Acme Co")
    ]
    assert commits == [
        {
            "operation": "upsert",
            "entity_type": "vendor_master",
            "entity_id": "vendor-uid",
            "base_revision": 5,
            "payload": {
                "field_key": "supplier_name",
                "new_value": "Renamed Via API",
                "source_window": "supplier",
            },
            "client_mutation_id": commits[0]["client_mutation_id"],
        }
    ]
    assert after_calls == [True]


def test_vendor_master_blank_create_uses_business_api_authority_when_flag_enabled(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.project_map import VendorIndex
    from costflow.services import business_api_read_models as read_models
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    window._costflow_vendors = VendorIndex([])
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _enter_verified_online_authority(window, monkeypatch)

    commits = []
    authoritative = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_vendors(self):
            return {"payload": [dict(row) for row in authoritative]}

        def commit_mutation(self, payload):
            commits.append(payload)
            authoritative.append(
                {
                    "vendor_uid": payload["entity_id"],
                    "vendor_number": payload["payload"]["vendor_number"],
                    "vendor_name": "",
                    "scope_of_work": "",
                    "revision": 1,
                }
            )
            return {
                "ok": True,
                "revision": 1,
                "audit_id": "audit-vendor-create",
                "operation_id": "op-vendor-create",
                "diagnostics_id": "diag-vendor-create",
                "impacted": {
                    "operation": "upsert",
                    "entity_type": "vendor_master",
                    "direct_tables": ["vendor_master"],
                    "read_models": ["vendor_resolution"],
                    "compute_jobs": ["rebuild_vendor_resolution"],
                    "cache_scopes": ["vendor"],
                },
                "queued_jobs": [],
            }

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _Client(),
    )
    refresh_hints = []
    monkeypatch.setattr(
        window,
        "_v2_apply_master_edit_refresh_hint",
        lambda hint, *, changed: refresh_hints.append((hint, changed)),
    )
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *args, **_kwargs: warnings.append(str(args[2]))),
    )

    window._v2_save_vendor_master_field("supplier-", "vendor_id", "", "VX")

    assert dao.list_vendors(LOCAL_ORG_ID) == []
    assert len(commits) == 1
    assert commits[0]["operation"] == "upsert"
    assert commits[0]["entity_type"] == "vendor_master"
    assert commits[0]["entity_id"].startswith("vendor-")
    assert commits[0]["base_revision"] == 0
    assert commits[0]["payload"] == {
        "field_key": "vendor_id",
        "new_value": "VX",
        "vendor_number": "VX",
        "source_window": "supplier",
    }
    assert warnings == []
    assert refresh_hints == [("master_data_changed", True)]


def test_project_toolbar_delete_confirms_then_uses_authoritative_api(loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.services import business_api_read_models as read_models
    from costflow.services import sync_engine
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_project(LOCAL_ORG_ID, "project-uid", "Alpha", "", project_number="P-001")
    _enter_recovery_mode(window)
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    model = window._v2_dyn_grid.grid_model()
    target = next(
        i for i, row in enumerate(model.rows()) if row.row_id == "project-info-project-uid"
    )
    window._v2_dyn_grid.selectRow(target)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    authoritative = [
        {
            "project_uid": "project-uid",
            "project_number": "P-001",
            "project_name": "Alpha",
            "explicit_parent_uid": "",
            "revision": 4,
        }
    ]
    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_projects(self):
            return {"payload": [dict(row) for row in authoritative]}

        def commit_mutation(self, payload):
            commits.append(payload)
            authoritative.clear()
            return {"ok": True, "revision": 5}

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Yes),
    )

    def explode(*_args, **_kwargs):
        raise AssertionError("legacy path used")

    monkeypatch.setattr(MasterDataMirrorDAO, "soft_delete_project", explode)
    monkeypatch.setattr(sync_engine, "SyncEngine", explode)
    repaints = []
    monkeypatch.setattr(window, "_v2_after_master_data_changed", lambda: repaints.append(True))

    window._v2_on_toolbar_action("master.del_row", {})

    assert authoritative == []
    assert commits[0]["operation"] == "delete"
    assert commits[0]["entity_type"] == "project_master"
    assert commits[0]["base_revision"] == 4
    assert any(row["project_id"] == "project-uid" for row in dao.list_projects(LOCAL_ORG_ID))
    assert repaints == [True]


def test_vendor_toolbar_delete_confirms_then_uses_authoritative_api(loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.project_map import Vendor, VendorIndex
    from costflow.services import business_api_read_models as read_models
    from costflow.services import sync_engine
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_vendor(LOCAL_ORG_ID, "vendor-uid", "Acme", vendor_number="V-001")
    window._costflow_vendors = VendorIndex(
        [Vendor(vendor_id="vendor-uid", name="Acme", vendor_number="V-001")]
    )
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    model = window._v2_dyn_grid.grid_model()
    target = next(i for i, row in enumerate(model.rows()) if row.row_id == "supplier-vendor-uid")
    window._v2_dyn_grid.selectRow(target)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")

    authoritative = [
        {
            "vendor_uid": "vendor-uid",
            "vendor_number": "V-001",
            "vendor_name": "Acme",
            "scope_of_work": "",
            "revision": 7,
        }
    ]
    commits = []

    class _Client:
        def is_available(self) -> bool:
            return True

        def read_vendors(self):
            return {"payload": [dict(row) for row in authoritative]}

        def commit_mutation(self, payload):
            commits.append(payload)
            authoritative.clear()
            return {"ok": True, "revision": 8}

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda _db, _cloud: _Client(),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Yes),
    )

    def explode(*_args, **_kwargs):
        raise AssertionError("legacy path used")

    monkeypatch.setattr(MasterDataMirrorDAO, "soft_delete_vendor", explode)
    monkeypatch.setattr(sync_engine, "SyncEngine", explode)
    repaints = []
    monkeypatch.setattr(window, "_v2_after_master_data_changed", lambda: repaints.append(True))

    window._v2_on_toolbar_action("master.del_row", {})

    assert authoritative == []
    assert commits[0]["operation"] == "delete"
    assert commits[0]["entity_type"] == "vendor_master"
    assert commits[0]["base_revision"] == 7
    assert any(row["vendor_id"] == "vendor-uid" for row in dao.list_vendors(LOCAL_ORG_ID))
    assert repaints == [True]


def test_vendor_master_edit_does_not_fallback_to_local_write_when_api_is_unavailable(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.project_map import Vendor, VendorIndex
    from costflow.services import business_api_read_models as read_models
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    db = window._costflow_db
    dao = MasterDataMirrorDAO(db)
    dao.upsert_vendor(LOCAL_ORG_ID, "vendor-uid", "Acme Co", vendor_number="V1")
    window._costflow_vendors = VendorIndex(
        [Vendor(vendor_id="vendor-uid", name="Acme Co", vendor_number="V1")]
    )
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    SettingsDAO(db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "1")
    _enter_verified_online_authority(window, monkeypatch)

    class _OfflineClient:
        def is_available(self) -> bool:
            return False

    monkeypatch.setattr(
        "costflow.services.business_api_master_mutations.build_business_api_client_from_cloud",
        lambda db, cloud: _OfflineClient(),
    )
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *args, **_kwargs: warnings.append(str(args[2]))),
    )

    window._v2_save_vendor_master_field(
        "supplier-vendor-uid",
        "supplier_name",
        "Acme Co",
        "Should Not Persist",
    )

    rows = dao.list_vendors(LOCAL_ORG_ID)
    assert [(r["vendor_id"], r["vendor_name"]) for r in rows if r["vendor_id"] == "vendor-uid"] == [
        ("vendor-uid", "Acme Co")
    ]
    assert len(warnings) == 1
    _assert_sanitized_diagnostics(
        warnings[0],
        "business api is unavailable",
        "unavailable",
        "online cloud authority",
    )
