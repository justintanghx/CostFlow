"""Phase 5c 权限个性化对话框: 三选一(跟随角色/单独允许/单独禁止)写 cloud_permission_rules。"""

from __future__ import annotations

from costflow.db import open_db
from costflow.services.permissions import PermissionService
from costflow.views.user_management_dialog import PermissionCustomizeDialog


def test_customize_dialog_saves_allow_and_deny(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    dlg = PermissionCustomizeDialog("u1", "张三", db)
    dlg._combos["import_budget"].setCurrentIndex(1)  # 单独允许
    dlg._combos["edit_contracts"].setCurrentIndex(2)  # 单独禁止
    dlg._save()
    rules = {r["action"]: r["effect"] for r in PermissionService(db).list_permission_rules("u1")}
    assert rules.get("import_budget") == "allow"
    assert rules.get("edit_contracts") == "deny"
    db.close()


def test_customize_dialog_prefills_existing_rule(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    PermissionService(db).set_permission_rule(
        subject_id="u1", action="import_budget", effect="allow"
    )
    dlg = PermissionCustomizeDialog("u1", "张三", db)
    assert dlg._combos["import_budget"].currentData() == "allow"  # 预填现有规则
    db.close()


def test_customize_dialog_follow_role_clears_rule(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    svc = PermissionService(db)
    svc.set_permission_rule(subject_id="u1", action="import_budget", effect="allow")
    dlg = PermissionCustomizeDialog("u1", "张三", db)
    dlg._combos["import_budget"].setCurrentIndex(0)  # 跟随角色 → 删规则
    dlg._save()
    assert svc.list_permission_rules("u1") == []
    db.close()
