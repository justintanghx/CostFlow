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
from threading import Event
from types import MappingProxyType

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


def test_guard_edit_allows_local_blocks_guest(loaded_window, monkeypatch):
    window = loaded_window
    # This test pins the legacy-role compatibility seam only.  A real cloud
    # session always resolves the effective decision through the online
    # permissions read model; it must not consult the local permission tables.
    monkeypatch.setattr(window, "_v2_business_api_mode", lambda: False)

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


def test_source_authority_flow_columns_are_never_admin_editable():
    from costflow.schema import EDITABLE_KEYS
    from costflow.views.grid_columns import ADMIN_EDITABLE_KEYS, COLUMNS

    assert "flow_amount" in ADMIN_EDITABLE_KEYS
    locked = {
        "sw_cost_code",
        "project_name",
        "flow_detail",
        "payer",
        "payee",
        "flow_type",
        "request_no",
        "flow_status",
        "attachment",
        "split_row_type",
        "split_basis",
    }
    assert ADMIN_EDITABLE_KEYS.isdisjoint(locked)
    assert {"sw_cost_code", "sw_project_addr"}.isdisjoint(EDITABLE_KEYS)
    definitions = {column.key: column for column in COLUMNS}
    assert all(definitions[key].editable is False for key in locked)
    assert definitions["recognized_project_name"].editable is True
    assert definitions["recognized_cost_code"].editable is True


def test_source_authority_flow_fields_ignore_direct_grid_edits(loaded_window):
    """Imported source facts stay immutable even for the local super-admin.

    Recognition/override fields are the user-editable seam.  The visible flow
    payer and payee remain the exact Speed/Payment/Ramp source facts and must
    never be rewritten through a grid edit path.  Flow amount is the explicit
    administrator-editable exception and is covered by the preceding test.
    """
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    target = next(
        row
        for row in window._v2_dyn_grid.grid_model().rows()
        if getattr(row, "record_id", -1) >= 0
    )
    record = window._record_by_id(target.record_id)
    window.session.reset_local()

    split_row = window._costflow_split_engine.all_rows[target.row_id]
    original_split = (split_row.project_name, split_row.cost_code)
    locked_fields = (
        ("project_name", "sw_project_addr", "Changed Raw Project"),
        ("sw_cost_code", "sw_cost_code", "99-99-9999"),
        ("flow_detail", "desc_details", "Changed Details"),
        ("payer", "payer", "Changed Payer"),
        ("payee", "payee", "Changed Payee"),
        ("flow_type", "flow_type", "Changed Flow Type"),
        ("request_no", "request_no", "Changed Request Number"),
        ("flow_status", "status", "Changed Status"),
        ("attachment", "url", "https://changed.invalid"),
        ("split_row_type", "split_row_type", "Changed Row Type"),
        ("split_basis", "split_basis", "Changed Basis"),
    )
    for column, raw_key, new_value in locked_fields:
        old_value = record.get(raw_key)
        window._v2_on_cell_edited(target.row_id, column, old_value, new_value)
        assert record.get(raw_key) == old_value
        assert (record.record_id, raw_key) not in window._v2_user_modified_cells()
    assert (split_row.project_name, split_row.cost_code) == original_split


def test_edit_scope_for_row_resolves_project_context(loaded_window):
    """权限重做 Step4: 行 → 项目上下文解析(流程/项目信息/汇总有项目, 主数据/全局无)。"""
    w = loaded_window
    assert w._v2_edit_scope_for_row("project-info-S42") == {"project_id": "S42"}
    assert w._v2_edit_scope_for_row("summary-P1") == {"project_id": "P1"}
    assert w._v2_edit_scope_for_row("summary-unconfirmed:x") == {}
    for rid in ("supplier-7", "ledger-9", "cost-code-dict-01-00", "worker-3", "contractsplit-c-0"):
        assert w._v2_edit_scope_for_row(rid) == {}


def test_guard_import_respects_per_import_deny(loaded_window, monkeypatch, qapp):
    """云端权限分项闸：服务端可逐项 deny，客户端不回退本地权限表。"""
    from types import MappingProxyType

    from costflow.services import business_api_read_models
    from costflow.services.permission_contract import RULE_OVERRIDABLE_ACTIONS

    w = loaded_window
    assert w._v2_guard_import("import_project_master", "x") is True  # local 超管
    w.session.apply_login(user_id="ed_imp", roles=(ROLE_EDITOR,))

    denied_actions: set[str] = set()

    def _permission_snapshot(_db, _cloud, *, user_id, project_uids):
        assert user_id == "ed_imp"
        assert project_uids == ()
        return business_api_read_models.BusinessPermissionSnapshotReadResult(
            user_id=user_id,
            project_uids=(),
            decisions=MappingProxyType(
                {
                    ("", action): business_api_read_models.EditBusinessPermissionResult(
                        allowed=action not in denied_actions,
                        reason="online permission decision",
                        source="api_live",
                        snapshot_version="permission_self:test",
                    )
                    for action in RULE_OVERRIDABLE_ACTIONS
                }
            ),
            source="api_live",
            snapshot_versions=MappingProxyType({"": "permission_self:test"}),
        )

    monkeypatch.setattr(
        business_api_read_models,
        "load_business_permission_snapshot_for_desktop",
        _permission_snapshot,
    )
    # First real entry starts one worker and visibly fails closed while pending.
    assert w._v2_guard_import("import_project_master", "x") is False
    deadline = time.time() + 2
    while w.__dict__.get("_v2_permission_snapshot_state") != "ready":
        assert time.time() < deadline
        qapp.processEvents()
        time.sleep(0.01)
    assert w._v2_guard_import("import_project_master", "x") is True
    denied_actions.add("import_project_master")
    assert w._v2_prefetch_business_permissions(force=True)
    deadline = time.time() + 2
    while w.__dict__.get("_v2_permission_snapshot_state") != "ready":
        assert time.time() < deadline
        qapp.processEvents()
        time.sleep(0.01)
    assert w._v2_guard_import("import_project_master", "x") is False  # 该项被禁
    assert w._v2_guard_import("import_cost_code_dict", "x") is True  # 其它导入不受影响
    w.session.reset_local()


def test_permission_status_and_pending_import_do_not_depend_on_chinese_text(
    loaded_window,
    monkeypatch,
) -> None:
    from costflow.services.ports import PermissionCheck

    window = loaded_window
    window._v2_publish_permission_status("Checking permissions", error=False)
    assert window.lbl_table_hint.text() == "Checking permissions"
    window._v2_publish_permission_status("", error=False)
    assert window.lbl_table_hint.text() == ""

    request = ("user", (), 7, "request-id")
    window._v2_permission_snapshot_state = "loading"
    window._v2_permission_snapshot_request = request
    monkeypatch.setattr(
        window,
        "_v2_permission_decision",
        lambda _action: PermissionCheck(False, "permission_verifying"),
    )
    monkeypatch.setattr(
        "costflow.app.controllers.authority_access.QMessageBox.warning",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("loading authorization must queue instead of warning")
        ),
    )
    def callback() -> None:
        return None

    assert window._v2_guard_import("import_project_master", "Import", callback) is False
    assert window._v2_pending_import_authorization == (
        request,
        "import_project_master",
        "Import",
        callback,
    )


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


def test_real_cell_edit_permission_pending_denied_and_error_are_async_fail_closed(
    loaded_window,
    monkeypatch,
    qapp,
    request,
):
    """The visible cell-edit entry never blocks or consults local permissions."""
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QMessageBox

    from costflow.db import SettingsDAO
    from costflow.services import business_api_read_models, i18n
    from costflow.services.permission_contract import RULE_OVERRIDABLE_ACTIONS
    from costflow.services.permissions import PermissionService

    previous_language = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(previous_language))
    i18n.set_language("zh")

    window = loaded_window
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "1")
    _select_projects(window, ["100 Main St"])
    target = next(
        row for row in window._v2_dyn_grid.grid_model().rows() if getattr(row, "record_id", -1) >= 0
    )
    record = window._record_by_id(target.record_id)
    old_amount = record.get("amount")
    window.session.apply_login(user_id="online-editor", roles=(ROLE_EDITOR,))

    started = Event()
    release = Event()

    def _snapshot(*_args, user_id, project_uids, **_kwargs):
        started.set()
        assert release.wait(2)
        decisions = {
            (project_uid, action): business_api_read_models.EditBusinessPermissionResult(
                allowed=False,
                reason="permission rule denies this action",
                source="api_live",
                snapshot_version="permission_self:test",
            )
            for project_uid in ("", *project_uids)
            for action in RULE_OVERRIDABLE_ACTIONS
        }
        return business_api_read_models.BusinessPermissionSnapshotReadResult(
            user_id=user_id,
            project_uids=project_uids,
            decisions=MappingProxyType(decisions),
            source="api_live",
            snapshot_versions=MappingProxyType(
                {project_uid: "permission_self:test" for project_uid in ("", *project_uids)}
            ),
        )

    monkeypatch.setattr(
        business_api_read_models,
        "load_business_permission_snapshot_for_desktop",
        _snapshot,
    )
    monkeypatch.setattr(
        PermissionService,
        "check",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud permission path must not read local permission tables")
        ),
    )
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, title, message: warnings.append((title, message))),
    )

    ticked = []
    QTimer.singleShot(0, lambda: ticked.append(True))
    started_at = time.perf_counter()
    window._v2_on_cell_edited(
        target.row_id,
        "flow_amount",
        old_amount,
        "999999",
    )
    elapsed = time.perf_counter() - started_at
    assert elapsed < 0.2
    assert started.wait(1)
    qapp.processEvents()
    assert ticked
    assert record.get("amount") == old_amount
    assert not warnings
    assert "正在验证" in window.lbl_table_hint.text()

    release.set()
    deadline = time.time() + 2
    while window.__dict__.get("_v2_permission_snapshot_state") != "ready":
        assert time.time() < deadline
        qapp.processEvents()
        time.sleep(0.01)
    window._v2_on_cell_edited(
        target.row_id,
        "flow_amount",
        old_amount,
        "888888",
    )
    assert record.get("amount") == old_amount
    assert warnings[-1][1] == "当前用户没有执行此编辑的权限。"

    monkeypatch.setattr(
        business_api_read_models,
        "load_business_permission_snapshot_for_desktop",
        lambda *_args, user_id, project_uids, **_kwargs: (
            business_api_read_models.BusinessPermissionSnapshotReadResult(
                user_id=user_id,
                project_uids=project_uids,
                decisions=MappingProxyType({}),
                source=business_api_read_models.API_UNAVAILABLE_SOURCE,
                snapshot_versions=MappingProxyType({}),
                diagnostic="network unavailable",
            )
        ),
    )
    assert window._v2_prefetch_business_permissions(
        (window._v2_edit_scope_for_row(target.row_id)["project_id"],),
        force=True,
    )
    deadline = time.time() + 2
    while window.__dict__.get("_v2_permission_snapshot_state") != "unavailable":
        assert time.time() < deadline
        qapp.processEvents()
        time.sleep(0.01)
    window._v2_on_cell_edited(
        target.row_id,
        "flow_amount",
        old_amount,
        "777777",
    )
    assert record.get("amount") == old_amount
    assert warnings[-1][1] == "云端权限验证不可用，编辑保持禁用。"
    assert window.__dict__.get("_v2_permission_snapshot_error") == "network unavailable"
