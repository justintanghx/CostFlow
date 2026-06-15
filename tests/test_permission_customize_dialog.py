"""权限配置对话框(权限重做): 给编辑者圈「可编辑范围」(edit_scope) + 逐项「导入权限」(import_* deny)。"""

from __future__ import annotations

import time

from PyQt6.QtCore import Qt

from costflow.db import open_db
from costflow.services.permissions import PermissionService
from costflow.views.user_management_dialog import PermissionCustomizeDialog


def _seed_project(db, pid, name, ptype):
    now = str(time.time())
    db.execute(
        "INSERT OR REPLACE INTO cloud_project_master(org_id, project_id, project_name, "
        "created_at, updated_at, revision, is_deleted) VALUES('local',?,?,?,?,1,0)",
        (pid, name, now, now),
    )
    db.execute(
        "INSERT OR REPLACE INTO cloud_project_profile(org_id, project_id, project_type, "
        "cost_owner, created_at, updated_at, revision, is_deleted) VALUES('local',?,?,?,?,?,1,0)",
        (pid, ptype, "Amy", now, now),
    )


def _check(items, key):
    for k, it in items:
        if k == key:
            it.setCheckState(Qt.CheckState.Checked)


def test_dialog_saves_edit_scope_and_import_deny(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _seed_project(db, "S1", "100 Main", "新建")
    _seed_project(db, "S2", "200 Oak", "改建")
    dlg = PermissionCustomizeDialog("u1", "张三", db)
    _check(dlg._project_items, "S1")
    _check(dlg._type_items, "改建")
    dlg._import_checks["import_project_master"].setChecked(False)  # 禁止该用户导入标准项目名称
    dlg._save()
    svc = PermissionService(db)
    assert svc.list_edit_scope("u1") == {"projects": ["S1"], "types": ["改建"]}
    rules = {
        r["action"]: r["effect"]
        for r in svc.list_permission_rules("u1")
        if r["scope_type"] == "global"
    }
    assert rules.get("import_project_master") == "deny"
    db.close()


def test_dialog_prefills_existing_scope_and_imports(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _seed_project(db, "S1", "100 Main", "新建")
    svc = PermissionService(db)
    svc.set_edit_scope("u1", project_ids=["S1"])
    svc.set_permission_rule(subject_id="u1", action="import_budget", effect="deny")
    dlg = PermissionCustomizeDialog("u1", "张三", db)
    pstate = {pid: it.checkState() for pid, it in dlg._project_items}
    assert pstate["S1"] == Qt.CheckState.Checked
    assert dlg._import_checks["import_budget"].isChecked() is False  # 预填: 该项已被禁
    assert dlg._import_checks["import_cost_code_dict"].isChecked() is True  # 其它默认允许
    db.close()


def test_dialog_unchecking_all_reverts_to_edit_all(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _seed_project(db, "S1", "100 Main", "新建")
    svc = PermissionService(db)
    svc.set_edit_scope("u1", project_ids=["S1"])
    dlg = PermissionCustomizeDialog("u1", "张三", db)
    for pid, it in dlg._project_items:
        if pid == "S1":
            it.setCheckState(Qt.CheckState.Unchecked)
    dlg._save()
    assert svc.list_edit_scope("u1") == {"projects": [], "types": []}  # 空 = 可编辑全部
    db.close()
