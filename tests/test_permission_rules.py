"""Phase 5a 个性化权限规则(``cloud_permission_rules``)叠加在 ``check()`` 的基础角色矩阵上。

owner 决策: 3 基础角色(超级管理员/编制人/访客)+ 可给「某用户×某业务操作」单独开/关。规则层只作用于
**业务操作**(查看/改业务/导入/合同/报告/识别映射), 用户/权限/系统管理等敏感操作绝不可经规则授予;
super_admin 不受规则约束; **无规则时与历史完全一致**(守 test_redesign_phase_10_13)。
"""

from __future__ import annotations

from costflow.db import SyncQueueDAO, open_db
from costflow.services.permissions import (
    ACTION_EDIT_CONTRACTS,
    ACTION_IMPORT_BUDGET,
    ACTION_MANAGE_USERS,
    ROLE_GUEST,
    ROLE_SPECIAL_EDITOR,
    PermissionService,
)


def _active_user(db, user_id, roles):
    db.execute(
        "INSERT OR REPLACE INTO cloud_profiles(user_id, org_id, display_name, email, status, "
        "created_at, updated_at) VALUES(?, 'local', ?, ?, 'active', '1', '1')",
        (user_id, user_id, f"{user_id}@example.test"),
    )
    PermissionService(db).set_roles(user_id, set(roles))


def test_no_rules_matches_base_role(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _active_user(db, "g", {ROLE_GUEST})
    svc = PermissionService(db)
    assert not svc.check("g", ACTION_IMPORT_BUDGET).allowed  # 访客默认不能导入
    db.close()


def test_allow_rule_grants_business_action_to_guest(tmp_path):
    """owner「谁都能导入」: 给访客单独开 import → 允许。"""
    db = open_db(str(tmp_path / "t.db"))
    _active_user(db, "g", {ROLE_GUEST})
    svc = PermissionService(db)
    svc.set_permission_rule(subject_id="g", action=ACTION_IMPORT_BUDGET, effect="allow")
    assert svc.check("g", ACTION_IMPORT_BUDGET).allowed
    db.close()


def test_deny_rule_overrides_role_allow(tmp_path):
    """给编制人单独禁某业务操作 → 拒绝(deny 越过角色 allow)。"""
    db = open_db(str(tmp_path / "t.db"))
    _active_user(db, "e", {ROLE_SPECIAL_EDITOR})
    svc = PermissionService(db)
    assert svc.check("e", ACTION_EDIT_CONTRACTS).allowed  # 基础角色本可
    svc.set_permission_rule(subject_id="e", action=ACTION_EDIT_CONTRACTS, effect="deny")
    assert not svc.check("e", ACTION_EDIT_CONTRACTS).allowed
    db.close()


def test_deny_takes_precedence_over_allow(tmp_path):
    """同时适用 allow(项目级)+ deny(全局)→ deny 优先。"""
    db = open_db(str(tmp_path / "t.db"))
    _active_user(db, "g", {ROLE_GUEST})
    svc = PermissionService(db)
    svc.set_permission_rule(
        subject_id="g",
        action=ACTION_IMPORT_BUDGET,
        effect="allow",
        scope_type="project",
        scope_value="P1",
    )
    svc.set_permission_rule(subject_id="g", action=ACTION_IMPORT_BUDGET, effect="deny")
    assert not svc.check("g", ACTION_IMPORT_BUDGET, scope={"project_id": "P1"}).allowed
    db.close()


def test_rule_cannot_grant_sensitive_action(tmp_path):
    """敏感操作(管用户)不在可覆盖集 → 即便有 allow 规则也拒绝。"""
    db = open_db(str(tmp_path / "t.db"))
    _active_user(db, "g", {ROLE_GUEST})
    svc = PermissionService(db)
    svc.set_permission_rule(subject_id="g", action=ACTION_MANAGE_USERS, effect="allow")
    assert not svc.check("g", ACTION_MANAGE_USERS).allowed
    db.close()


def test_super_admin_unaffected_by_deny_rule(tmp_path):
    """super_admin(local 兜底)不受个性化规则约束。"""
    db = open_db(str(tmp_path / "t.db"))
    svc = PermissionService(db)
    svc.set_permission_rule(subject_id="local", action=ACTION_IMPORT_BUDGET, effect="deny")
    assert svc.check("local", ACTION_IMPORT_BUDGET).allowed  # 仍 super_admin 全通
    db.close()


def test_project_scoped_rule_only_applies_to_that_project(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _active_user(db, "g", {ROLE_GUEST})
    svc = PermissionService(db)
    svc.set_permission_rule(
        subject_id="g",
        action=ACTION_IMPORT_BUDGET,
        effect="allow",
        scope_type="project",
        scope_value="P1",
    )
    assert svc.check("g", ACTION_IMPORT_BUDGET, scope={"project_id": "P1"}).allowed
    assert not svc.check("g", ACTION_IMPORT_BUDGET, scope={"project_id": "P2"}).allowed
    assert not svc.check("g", ACTION_IMPORT_BUDGET).allowed  # 无项目上下文 → 项目级规则不适用
    db.close()


def test_clear_rule_reverts_to_role(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _active_user(db, "g", {ROLE_GUEST})
    svc = PermissionService(db)
    svc.set_permission_rule(subject_id="g", action=ACTION_IMPORT_BUDGET, effect="allow")
    assert svc.check("g", ACTION_IMPORT_BUDGET).allowed
    svc.clear_permission_rule(subject_id="g", action=ACTION_IMPORT_BUDGET)
    assert not svc.check("g", ACTION_IMPORT_BUDGET).allowed
    db.close()


def test_set_rule_updates_in_place_and_enqueues(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _active_user(db, "g", {ROLE_GUEST})
    svc = PermissionService(db)
    rid1 = svc.set_permission_rule(subject_id="g", action=ACTION_IMPORT_BUDGET, effect="allow")
    rid2 = svc.set_permission_rule(subject_id="g", action=ACTION_IMPORT_BUDGET, effect="deny")
    assert rid1 == rid2  # 同键原地更新, 不重复建
    rules = svc.list_permission_rules("g")
    assert len(rules) == 1 and rules[0]["effect"] == "deny"
    pend = [p for p in SyncQueueDAO(db).pending() if p["entity_type"] == "permission_rule"]
    assert any(p["entity_key"] == rid1 for p in pend)
    db.close()
