"""权限重做·地基: 动态项目类型读取 + 按「项目类型」范围的权限规则匹配(additive, 不破老行为)。"""

from __future__ import annotations

import time

from costflow.db import open_db
from costflow.services.permissions import (
    ACTION_EDIT_BUSINESS,
    ROLE_EDITOR,
    STATUS_ACTIVE,
    PermissionService,
    distinct_project_types,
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


def test_distinct_project_types_dynamic(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _profile(db, "S1", "新建")
    _profile(db, "S2", "改建")
    _profile(db, "S3", "新建")  # 重复类型
    _profile(db, "S4", "")  # 空类型不计
    assert distinct_project_types(db) == ["改建", "新建"]  # 去重 + 排序 + 排除空
    db.close()


def test_project_type_scoped_rule_matches_only_that_type(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "ed1", {ROLE_EDITOR})
    svc = PermissionService(db)
    # 给 ed1 加一条「项目类型=新建 → 禁止编辑」的规则。
    svc.set_permission_rule(
        subject_id="ed1",
        action=ACTION_EDIT_BUSINESS,
        effect="deny",
        scope_type="project_type",
        scope_value="新建",
    )
    # 改「新建」类型项目 → 规则命中 → 被禁(拒因来自个性化规则)。
    d_new = svc.check(
        "ed1", ACTION_EDIT_BUSINESS, scope={"project_type": "新建", "project_id": "S1"}
    )
    assert not d_new.allowed and "个性化权限规则" in d_new.reason
    # 改「改建」类型 → 规则不命中 → 落回基础角色判定(拒因不是个性化规则)。
    d_old = svc.check(
        "ed1", ACTION_EDIT_BUSINESS, scope={"project_type": "改建", "project_id": "S2"}
    )
    assert "个性化权限规则" not in d_old.reason
    db.close()


def test_project_id_rule_still_works(tmp_path):
    """回归: 原有「按项目」范围规则不受新增项目类型匹配影响。"""
    db = open_db(str(tmp_path / "t.db"))
    _make_user(db, "ed2", {ROLE_EDITOR})
    svc = PermissionService(db)
    svc.set_permission_rule(
        subject_id="ed2",
        action=ACTION_EDIT_BUSINESS,
        effect="deny",
        scope_type="project",
        scope_value="S9",
    )
    d = svc.check("ed2", ACTION_EDIT_BUSINESS, scope={"project_id": "S9"})
    assert not d.allowed and "个性化权限规则" in d.reason
    db.close()
