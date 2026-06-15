"""权限重做 Step2 引擎语义(owner 2026-06-16):

- 查看「只读非隐藏」对所有活跃用户始终放行(编辑者 / 访客都能看全部)。
- 编辑者(editor / 历史 special_editor)默认可编辑全部; 设 edit_scope 白名单后按项目 ∪ 类型收窄,
  范围外只读; 类型白名单能就地从项目查类型命中。
- 「导入分项控权」: 编辑者默认可导入, 可对某项导入单独 deny(不影响其它导入)。
- 访客只读, 不能编辑 / 导入。
"""

from __future__ import annotations

import time

from costflow.db import open_db
from costflow.services.permissions import (
    ACTION_EDIT_BUSINESS,
    ACTION_IMPORT_COST_CODE_DICT,
    ACTION_IMPORT_PROJECT_MASTER,
    ACTION_VIEW,
    ROLE_EDITOR,
    ROLE_GUEST,
    ROLE_SPECIAL_EDITOR,
    STATUS_ACTIVE,
    PermissionService,
)


def _make_user(db, user_id, roles):
    now = str(time.time())
    db.execute(
        "INSERT OR REPLACE INTO cloud_profiles("
        "user_id, org_id, display_name, email, status, created_at, updated_at, raw_json) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (user_id, "local", user_id, f"{user_id}@x", STATUS_ACTIVE, now, now, "{}"),
    )
    PermissionService(db).set_roles(user_id, set(roles))


def _profile(db, pid, ptype):
    now = str(time.time())
    db.execute(
        "INSERT INTO cloud_project_profile(org_id, project_id, project_type, cost_owner, "
        "created_at, updated_at, revision, is_deleted) VALUES('local',?,?,?,?,?,1,0)",
        (pid, ptype, "Amy", now, now),
    )


def test_editor_edits_all_by_default(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "ed", {ROLE_EDITOR})
    svc = PermissionService(db)
    assert svc.check("ed", ACTION_EDIT_BUSINESS, scope={"project_id": "S1"}).allowed
    assert svc.check("ed", ACTION_EDIT_BUSINESS, scope={"project_id": "S2"}).allowed
    db.close()


def test_editor_scope_by_project_whitelist(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "ed", {ROLE_EDITOR})
    svc = PermissionService(db)
    svc.set_edit_scope("ed", project_ids=["S1"])
    assert svc.check("ed", ACTION_EDIT_BUSINESS, scope={"project_id": "S1"}).allowed
    d = svc.check("ed", ACTION_EDIT_BUSINESS, scope={"project_id": "S2"})
    assert not d.allowed and "只读" in d.reason
    # 清空范围 → 恢复默认可编辑全部。
    svc.set_edit_scope("ed", project_ids=[])
    assert svc.list_edit_scope("ed") == {"projects": [], "types": []}
    assert svc.check("ed", ACTION_EDIT_BUSINESS, scope={"project_id": "S2"}).allowed
    db.close()


def test_editor_scope_by_project_type_resolves_from_project(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "ed", {ROLE_EDITOR})
    _profile(db, "S1", "新建")
    _profile(db, "S2", "改建")
    svc = PermissionService(db)
    svc.set_edit_scope("ed", project_types=["新建"])
    # 只给 project_id, 引擎就地查该项目类型 → S1=新建 命中, S2=改建 不命中。
    assert svc.check("ed", ACTION_EDIT_BUSINESS, scope={"project_id": "S1"}).allowed
    assert not svc.check("ed", ACTION_EDIT_BUSINESS, scope={"project_id": "S2"}).allowed
    assert svc.list_edit_scope("ed") == {"projects": [], "types": ["新建"]}
    db.close()


def test_editor_global_edit_not_restricted_by_scope(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "ed", {ROLE_EDITOR})
    svc = PermissionService(db)
    svc.set_edit_scope("ed", project_ids=["S1"])
    # 无项目上下文的全局 / 主数据编辑 → 不受项目范围约束。
    assert svc.check("ed", ACTION_EDIT_BUSINESS, scope={}).allowed
    db.close()


def test_special_editor_same_as_editor(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "se", {ROLE_SPECIAL_EDITOR})
    svc = PermissionService(db)
    assert svc.check("se", ACTION_EDIT_BUSINESS, scope={"project_id": "S1"}).allowed
    svc.set_edit_scope("se", project_ids=["S1"])
    assert not svc.check("se", ACTION_EDIT_BUSINESS, scope={"project_id": "S9"}).allowed
    db.close()


def test_view_always_allowed_for_active_users(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "g", {ROLE_GUEST})
    _make_user(db, "ed", {ROLE_EDITOR})
    svc = PermissionService(db)
    assert svc.check("g", ACTION_VIEW, scope={"project_id": "S1"}).allowed
    assert svc.check("ed", ACTION_VIEW, scope={"project_id": "S9"}).allowed
    db.close()


def test_guest_cannot_edit_or_import(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "g", {ROLE_GUEST})
    svc = PermissionService(db)
    assert not svc.check("g", ACTION_EDIT_BUSINESS, scope={"project_id": "S1"}).allowed
    assert not svc.check("g", ACTION_IMPORT_PROJECT_MASTER).allowed
    db.close()


def test_editor_import_per_action_deny(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "ed", {ROLE_EDITOR})
    svc = PermissionService(db)
    # 默认每项导入都可。
    assert svc.check("ed", ACTION_IMPORT_PROJECT_MASTER).allowed
    assert svc.check("ed", ACTION_IMPORT_COST_CODE_DICT).allowed
    # 单独禁「标准项目名称」导入 → 仅该项被关, 其它导入不受影响。
    svc.set_permission_rule(subject_id="ed", action=ACTION_IMPORT_PROJECT_MASTER, effect="deny")
    assert not svc.check("ed", ACTION_IMPORT_PROJECT_MASTER).allowed
    assert svc.check("ed", ACTION_IMPORT_COST_CODE_DICT).allowed
    db.close()
