"""Step 0b: 标准项目·供应商 管理界面.

Pure save-diff / validation logic is tested without Qt; a headless smoke test
drives the dialog itself (list → add → save → soft-delete) against a temp DB.
"""

from costflow.views.master_data_dialog import (
    compute_master_save_plan,
    derive_parent_id,
    validate_rows,
)


def test_derive_parent_id():
    assert derive_parent_id("S0069-01") == "S0069-00"
    assert derive_parent_id("S0069-00") == ""
    assert derive_parent_id("924 Magnolia") == ""
    assert derive_parent_id("") == ""


def test_validate_rows_flags_empty_and_duplicate_ids():
    assert validate_rows([("S1", "a"), ("S2", "b")]) == []
    assert any("空" in p for p in validate_rows([("", "a")]))
    dup = validate_rows([("S1", "a"), ("S1", "b")])
    assert any("重复" in p for p in dup)


def test_compute_master_save_plan_upserts_present_deletes_missing():
    plan = compute_master_save_plan(
        original_ids=["S1", "S2", "S3"],
        rows=[("S1", "new name"), ("S2", "b"), ("S4", "added")],
    )
    assert ("S1", "new name") in plan.upserts
    assert ("S4", "added") in plan.upserts
    assert set(plan.deletes) == {"S3"}  # S3 removed from table → soft-delete


def test_dialog_lists_adds_and_deletes(qapp, tmp_path):
    from costflow.db import Database, MasterDataMirrorDAO
    from costflow.views.master_data_dialog import MasterDataDialog

    db = Database(str(tmp_path / "md.db"))
    try:
        dao = MasterDataMirrorDAO(db)
        dao.upsert_project("local", "S1", "1 Larch")
        dao.upsert_vendor("local", "V1", "Supply Co")

        dlg = MasterDataDialog(dao, org_id="local")
        # tables populate from DB
        assert dlg.project_panel.table.rowCount() == 1
        assert dlg.vendor_panel.table.rowCount() == 1

        # add a project row and save → DB gets it
        dlg.project_panel._append_row("S2", "924 Magnolia Dr")
        assert dlg.project_panel.save() is True
        assert {r["project_id"] for r in dao.list_projects("local")} == {"S1", "S2"}

        # remove the S1 row (find by id — visual order depends on sorting) → soft-delete
        table = dlg.project_panel.table
        for row in range(table.rowCount()):
            if table.item(row, 0).text() == "S1":
                table.removeRow(row)
                break
        dlg.project_panel.save()
        remaining = {r["project_id"] for r in dao.list_projects("local")}
        assert remaining == {"S2"}
    finally:
        db.close()


def test_import_button_no_file_is_safe_noop(qapp, tmp_path):
    # QFileDialog.getOpenFileName is stubbed to ("", "") by conftest → early return.
    from costflow.db import Database, MasterDataMirrorDAO
    from costflow.views.master_data_dialog import MasterDataDialog

    db = Database(str(tmp_path / "md3.db"))
    try:
        dao = MasterDataMirrorDAO(db)
        dao.upsert_project("local", "S1", "a")
        dlg = MasterDataDialog(dao, org_id="local")
        dlg._import_from_excel()  # must not raise; no file chosen → unchanged
        assert len(dao.list_projects("local")) == 1
    finally:
        db.close()


def test_dialog_parent_override_round_trips(qapp, tmp_path):
    from costflow.db import Database, MasterDataMirrorDAO
    from costflow.master_data_sync import load_projects_from_db
    from costflow.views.master_data_dialog import MasterDataDialog

    db = Database(str(tmp_path / "mdp.db"))
    try:
        dao = MasterDataMirrorDAO(db)
        dao.upsert_project("local", "S0069-00", "Parent")
        dao.upsert_project("local", "100", "Child")  # no convention → top-level by default
        dlg = MasterDataDialog(dao, org_id="local")
        # ① 新 UX: 在第三列填「子行」使其不参与识别(不再填父项目编号)。
        table = dlg.project_panel.table
        for row in range(table.rowCount()):
            if table.item(row, 0).text() == "100":
                table.item(row, 2).setText("子行")
                break
        assert dlg.project_panel.save() is True
        idx = load_projects_from_db(db)
        child = next(p for p in idx.all if p.project_id == "100")
        # ID "100" 没有约定格式的父项目 → parent_id="__child__" 哨兵, is_parent=False
        assert child.is_parent is False
    finally:
        db.close()


def test_dialog_blocks_save_on_duplicate_id(qapp, tmp_path):
    from costflow.db import Database, MasterDataMirrorDAO
    from costflow.views.master_data_dialog import MasterDataDialog

    db = Database(str(tmp_path / "md2.db"))
    try:
        dao = MasterDataMirrorDAO(db)
        dao.upsert_project("local", "S1", "a")
        dlg = MasterDataDialog(dao, org_id="local")
        dlg.project_panel._append_row("S1", "dup")  # duplicate id
        assert dlg.project_panel.save() is False  # blocked
        # DB unchanged (still one row)
        assert len(dao.list_projects("local")) == 1
    finally:
        db.close()
