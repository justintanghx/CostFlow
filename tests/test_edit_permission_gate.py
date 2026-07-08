"""Phase 1.5 粗粒度编辑权限闸 —— the coarse edit-permission gate.

Before multi-person sync (Phase 4) goes live, every business-data write path must
refuse users who have no edit right, so a read-only ``guest`` (or a disabled / not-
yet-approved account) cannot silently push bad edits that then sync to everyone.

These tests pin the two invariants the rest of the batch depends on:
  * the offline / not-logged-in ``local`` identity stays a super-admin → the app and
    the whole test suite keep editing exactly as before (zero behaviour change);
  * a logged-in ``guest`` is blocked at the gate — both the helper ``_v2_guard_edit``
    and the real cell-edit path (``_v2_on_cell_edited``) leave the data untouched;
  * ``special_editor`` (full business edit, no user management) still passes the gate.
"""

from __future__ import annotations

import time

from costflow.services.permissions import (
    ROLE_EDITOR,
    ROLE_GUEST,
    ROLE_SPECIAL_EDITOR,
    STATUS_ACTIVE,
    PermissionService,
)


def _select_projects(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def _make_user(db, user_id: str, roles: set[str]) -> None:
    """Seed an active cloud profile + roles so ``user_context`` resolves them."""
    now = str(time.time())
    db.execute(
        "INSERT OR REPLACE INTO cloud_profiles("
        "user_id, org_id, display_name, email, status, created_at, updated_at, raw_json) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (user_id, "local", user_id, f"{user_id}@costflow.local", STATUS_ACTIVE, now, now, "{}"),
    )
    PermissionService(db).set_roles(user_id, set(roles))


def test_guard_edit_allows_local_blocks_guest(loaded_window):
    window = loaded_window

    # Default identity = offline local super-admin → allowed + counts as admin.
    assert window._v2_guard_edit("编辑") is True
    assert window._v2_is_admin_user() is True

    # A logged-in read-only guest → blocked, and not an admin (menu/grid lock).
    _make_user(window._costflow_db, "guest1", {ROLE_GUEST})
    window.session.apply_login(user_id="guest1", username="guest1", roles=(ROLE_GUEST,))
    assert window._v2_guard_edit("编辑") is False
    assert window._v2_is_admin_user() is False

    # special_editor has full business-edit rights → passes the coarse gate.
    _make_user(window._costflow_db, "se1", {ROLE_SPECIAL_EDITOR})
    window.session.apply_login(user_id="se1", username="se1", roles=(ROLE_SPECIAL_EDITOR,))
    assert window._v2_guard_edit("编辑") is True

    # Back to local → allowed again.
    window.session.reset_local()
    assert window._v2_guard_edit("编辑") is True


def test_readonly_version_gate_blocks_even_local(loaded_window):
    """硬化 A4: 版本过旧 → 即便是 local 超管也不能编辑(只读), 清除原因后恢复。"""
    window = loaded_window
    assert window._v2_guard_edit("编辑") is True  # 正常
    window._costflow_readonly_reason = "当前版本 1.0.0，服务器要求至少 2.0.0。"
    assert window._v2_guard_edit("编辑") is False  # 旧版只读, 一律拦下
    window._costflow_readonly_reason = None
    assert window._v2_guard_edit("编辑") is True  # 解除后恢复


def test_session_readonly_gate_blocks_edit_import_and_admin(loaded_window):
    window = loaded_window
    window._costflow_session_readonly_reason = "已超过 7 天未在线重新登录。"
    assert window._v2_guard_edit("编辑") is False
    assert window._v2_guard_import("import_project_master", "导入") is False
    assert window._v2_is_admin_user() is False


def test_guest_cannot_edit_flow_amount_through_cell_edit(loaded_window):
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    target = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0
    )
    record = window._record_by_id(target.record_id)
    old_amount = record.get("amount")

    _make_user(window._costflow_db, "guest9", {ROLE_GUEST})
    window.session.apply_login(user_id="guest9", roles=(ROLE_GUEST,))

    # The hottest write path is fully gated: a guest's edit is dropped, value unchanged.
    window._v2_on_cell_edited(target.row_id, "flow_amount", old_amount, "999999")
    assert record.get("amount") == old_amount
    assert (record.record_id, "amount") not in window._v2_user_modified_cells()

    # Same identity, after returning to local, the very same edit now lands.
    window.session.reset_local()
    window._v2_on_cell_edited(target.row_id, "flow_amount", old_amount, "26500")
    assert record.get("amount") == "26500"


def test_edit_scope_for_row_resolves_project_context(loaded_window):
    """权限重做 Step4: 行 → 项目上下文解析(流程/项目信息/汇总有项目, 主数据/全局无)。"""
    w = loaded_window
    assert w._v2_edit_scope_for_row("project-info-S42") == {"project_id": "S42"}
    assert w._v2_edit_scope_for_row("summary-P1") == {"project_id": "P1"}
    assert w._v2_edit_scope_for_row("summary-unconfirmed:x") == {}
    for rid in ("supplier-7", "ledger-9", "cost-code-dict-01-00", "worker-3", "contractsplit-c-0"):
        assert w._v2_edit_scope_for_row(rid) == {}


def test_guard_import_respects_per_import_deny(loaded_window):
    """权限重做 Step4: 导入分项闸 —— local 放行; 编辑者默认可导入; 单项 deny 后只关那一项。"""
    w = loaded_window
    assert w._v2_guard_import("import_project_master", "x") is True  # local 超管
    _make_user(w._costflow_db, "ed_imp", {ROLE_EDITOR})
    w.session.apply_login(user_id="ed_imp", roles=(ROLE_EDITOR,))
    assert w._v2_guard_import("import_project_master", "x") is True  # 编辑者默认允许
    PermissionService(w._costflow_db).set_permission_rule(
        subject_id="ed_imp", action="import_project_master", effect="deny"
    )
    assert w._v2_guard_import("import_project_master", "x") is False  # 该项被禁
    assert w._v2_guard_import("import_cost_code_dict", "x") is True  # 其它导入不受影响
    w.session.reset_local()


def test_editor_scope_blocks_out_of_scope_flow_edit(loaded_window):
    """权限重做 Step4: 编辑者改「范围外」项目的流程单元格 → 被拦; 范围内 → 可改。"""
    w = loaded_window
    _select_projects(w, ["100 Main St"])
    target = next(r for r in w._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0)
    record = w._record_by_id(target.record_id)
    old_amount = record.get("amount")
    pid = str(record.get("recognized_project_id") or "")

    _make_user(w._costflow_db, "ed_scope", {ROLE_EDITOR})
    # 范围 = 某个别的项目(不含本记录所属项目)→ 范围外只读。
    PermissionService(w._costflow_db).set_edit_scope("ed_scope", project_ids=["__OTHER__"])
    w.session.apply_login(user_id="ed_scope", roles=(ROLE_EDITOR,))
    w._v2_on_cell_edited(target.row_id, "flow_amount", old_amount, "111111")
    assert record.get("amount") == old_amount  # 范围外 → 编辑被拦

    if pid:  # 把范围改成本记录的项目 → 可改。
        PermissionService(w._costflow_db).set_edit_scope("ed_scope", project_ids=[pid])
        w._v2_on_cell_edited(target.row_id, "flow_amount", old_amount, "222222")
        assert record.get("amount") == "222222"
    w.session.reset_local()
