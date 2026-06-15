"""Phase 5 角色传播: 登录后把 JWT 里的角色桥接进本地库, 让 PermissionService.check() 生效。

没有这步, 登录的非 ``local`` 用户在本机被判成「没角色」→ 处处被拒(单机 local 兜底超管不受影响)。
"""

from __future__ import annotations

from costflow.db import open_db
from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService
from costflow.services.session import SessionContext
from costflow.views.cloud_login_dialog import _apply_session


class _Cloud:
    def __init__(self, role):
        self._role = role

    def current_role(self):
        return self._role


class _Win:
    pass


def _win(db, role):
    w = _Win()
    w._costflow_db = db
    w._costflow_cloud = _Cloud(role)
    w.session = SessionContext()
    return w


def test_online_login_seeds_role_so_business_edit_allowed(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _apply_session(_win(db, "special_editor"), "u-1", "zhang", offline=False)
    svc = PermissionService(db)
    assert "special_editor" in svc.user_context("u-1").roles
    assert svc.user_context("u-1").is_active  # 登录即 active
    assert svc.check("u-1", ACTION_EDIT_BUSINESS).allowed  # 编制人可改业务数据
    db.close()


def test_online_login_guest_is_read_only(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _apply_session(_win(db, "guest"), "u-2", "lee", offline=False)
    svc = PermissionService(db)
    assert svc.user_context("u-2").roles == frozenset({"guest"})
    assert not svc.check("u-2", ACTION_EDIT_BUSINESS).allowed  # 访客只读
    db.close()


def test_offline_login_keeps_prior_role(qapp, tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    # 先一次在线登录把 super_admin 存进本地
    _apply_session(_win(db, "super_admin"), "u-3", "justin", offline=False)
    # 再离线登录(拿不到新 JWT, current_role="")—— 不应清掉上次的角色
    _apply_session(_win(db, ""), "u-3", "justin", offline=True)
    svc = PermissionService(db)
    assert "super_admin" in svc.user_context("u-3").roles  # 离线沿用上次
    db.close()


def test_local_user_untouched(qapp, tmp_path):
    """user_id='local' 不写本地表(它走 user_context 的 super_admin 兜底)。"""
    db = open_db(str(tmp_path / "t.db"))
    _apply_session(_win(db, "super_admin"), "local", "", offline=False)
    row = db.fetchone("SELECT 1 FROM cloud_profiles WHERE user_id='local'")
    assert row is None  # 没给 local 写 profile
    db.close()
