"""② 管理员放开数据列编辑（计算/派生列仍只读）。

owner ROUND4 ②：管理员先放开所有数据单元格编辑限制（完整权限模块以后单独做）。
范围（owner 拍板）：放开所有数据列（项目名/各种金额含流程金额/Cost Code/付款收款单位…），
纯计算/派生/汇总列保持只读。local 用户本来就是 super_admin。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt


def _select_projects(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def _row_index(window, row_id):
    rows = window._v2_dyn_grid.grid_model().rows()
    for i, r in enumerate(rows):
        if r.row_id == row_id:
            return i
    return -1


def _col_index(window, key):
    return [c.key for c in window._v2_dyn_grid.grid_model().columns()].index(key)


def _is_editable(window, row_id, col_key):
    model = window._v2_dyn_grid.grid_model()
    idx = model.index(_row_index(window, row_id), _col_index(window, col_key))
    return bool(model.flags(idx) & Qt.ItemFlag.ItemIsEditable)


def test_admin_opens_flow_amount_but_not_derived_columns(loaded_window):
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    target = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0
    )

    # local 用户是 super_admin → 数据列「流程金额」可编辑（原 editable=False）。
    assert _is_editable(window, target.row_id, "flow_amount")
    # 派生/标识列仍只读：流程类型、流程编号、流程状态。
    assert not _is_editable(window, target.row_id, "flow_type")
    assert not _is_editable(window, target.row_id, "request_no")
    assert not _is_editable(window, target.row_id, "flow_status")


def test_non_admin_flow_amount_stays_readonly(loaded_window):
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    target = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0
    )
    # 关掉管理员放开 → 流程金额回到只读（普通用户行为）。
    window._v2_dyn_grid.set_admin_edit_all(False)
    assert not _is_editable(window, target.row_id, "flow_amount")


def test_non_admin_direct_flow_amount_write_is_rejected(loaded_window, monkeypatch):
    """A stale grid or direct callback cannot bypass the administrator boundary."""

    window = loaded_window
    _select_projects(window, ["100 Main St"])
    target = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0
    )
    record = window._record_by_id(target.record_id)
    old_amount = record.get("amount")
    old_modified = set(window._v2_user_modified_cells())
    refresh_calls = []
    monkeypatch.setattr(window, "_v2_is_admin_user", lambda: False)
    monkeypatch.setattr(window, "_v2_refresh_grid", lambda: refresh_calls.append(True))

    window._v2_write_cell(
        target.record_id,
        "flow_amount",
        "26500",
        row_id=target.row_id,
        old_value=old_amount,
    )

    assert record.get("amount") == old_amount
    assert set(window._v2_user_modified_cells()) == old_modified
    assert refresh_calls == [True]


def test_admin_edit_flow_amount_persists_and_resplits(loaded_window):
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    target = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0
    )
    record = window._record_by_id(target.record_id)
    record_id_before = record.record_id
    old_amount = record.get("amount")

    window._v2_on_cell_edited(target.row_id, "flow_amount", old_amount, "26500")

    # ① 写回单一数据源（流程金额），record_id 不变。
    assert record.get("amount") == "26500"
    assert record.record_id == record_id_before
    # ② 落到用户改动集合（供「用户编辑色」与历史使用）。
    assert (record.record_id, "amount") in window._v2_user_modified_cells()
    # ③ 主网格同步显示新值。
    main_idx = _row_index(window, target.row_id)
    assert main_idx >= 0
    assert "26500" in window._v2_dyn_grid.grid_model().rows()[main_idx].cells.get("flow_amount", "")
