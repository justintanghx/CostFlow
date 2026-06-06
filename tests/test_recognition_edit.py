"""①c 识别项目名称简单写入(S1) + ③b 用户手动编辑色。

S1：双击「识别项目名称」(L0/L2 行)输入或选一个名字 → 解析到主数据(命中存冻结 id、
展示随主数据改名跟随；未命中存字面名)，记为人工确认(state=user，不再标黄)，并标记整行
user-modified。③b：用户手动修改过的数据单元格上专属"已编辑"色(ui_colors.USER_EDITED)，
区别于补充绿/识别黄/复核红。
"""

from __future__ import annotations

from costflow import ui_colors
from costflow.project_map import Project, ProjectIndex


def _select_projects(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def _grid_row(window, row_id):
    for r in window._v2_dyn_grid.grid_model().rows():
        if r.row_id == row_id:
            return r
    return None


def _req001_l0(window):
    engine = window._costflow_split_engine
    record = next(r for r in window._costflow_records if r.get("request_no") == "REQ-001")
    return engine, engine.rows_by_record[record.record_id][0]


def test_set_recognized_project_literal_and_resolved(loaded_window):
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    engine, l0 = _req001_l0(window)
    assert l0.level == 0

    # 未命中主数据 → 存字面名，人工确认冻结、整行 user-modified。
    engine.set_recognized_project(l0.row_id, "我手工指定的项目")
    row = engine.all_rows[l0.row_id]
    assert row.recognized_project_name == "我手工指定的项目"
    assert row.recognized_project_id == ""
    assert row.recognized_project_state == "user"
    assert row.is_user_modified

    # 命中主数据 → 记录冻结 project_id（展示名随主数据改名跟随）。
    engine.project_index = ProjectIndex([Project(project_id="P-9", name="Maple Villa")])
    engine._project_resolver = None  # 重建 resolver 以用新索引
    engine.set_recognized_project(l0.row_id, "Maple Villa")
    row = engine.all_rows[l0.row_id]
    assert row.recognized_project_id == "P-9"
    assert row.recognized_project_state == "user"


def test_edit_recognized_cell_propagates_and_colors(loaded_window):
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    engine, l0 = _req001_l0(window)

    window._v2_on_cell_edited(l0.row_id, "recognized_project_name", "", "手工项目X")

    assert engine.all_rows[l0.row_id].recognized_project_name == "手工项目X"
    assert engine.all_rows[l0.row_id].recognized_project_state == "user"
    main = _grid_row(window, l0.row_id)
    assert main is not None
    assert main.cells.get("recognized_project_name") == "手工项目X"
    # 人工确认后该格显"用户编辑"色，而不是识别黄。
    assert main.cell_backgrounds.get("recognized_project_name") == ui_colors.USER_EDITED


def test_l0_multi_select_restructures_via_write_path(loaded_window):
    # C5: 双击无需拆分行识别项目名称、多选两个项目 → 写回链路把该行拆成一级+两条二级。
    window = loaded_window
    _select_projects(window, ["100 Main St"])  # 让 REQ-001 可见并 auto_split
    engine, l0 = _req001_l0(window)
    assert l0.level == 0
    rid = l0.record_id
    window._v2_on_cell_edited(l0.row_id, "recognized_project_name", "", "项目甲 | 项目乙")
    rows = engine.rows_by_record[rid]
    l2 = [r for r in rows if r.level == 2]
    assert len(l2) == 2
    assert any(r.level == 1 for r in rows)
    assert [r.split_amount for r in l2] == [500.0, 500.0]  # 1000 平均分
    assert all(r.split_basis == "平均拆分" for r in l2)
    assert all(r.is_user_modified for r in l2)


def test_recognized_editor_multi_for_l0_l1_single_for_l2(qapp):
    # C5: 识别项目名称编辑器按行层级 — 无需拆分/一级=多选下拉，二级=单选下拉。
    from PyQt6.QtWidgets import QStyleOptionViewItem

    from costflow.views.grid import (
        FilterDropdownEditor,
        GridDelegate,
        GridModel,
        GridRow,
        MultiFilterDropdownEditor,
    )
    from costflow.views.grid_columns import ViewMode

    model = GridModel()
    model.set_state(
        rows=[
            GridRow(row_id="r-L1", record_id=1, level=1),
            GridRow(row_id="r-L2-0", record_id=1, level=2),
        ],
        mode=ViewMode.FLOW,
    )
    delegate = GridDelegate(lambda key, row: ["S1  A", "S2  B"])
    col_idx = next(i for i, c in enumerate(model._cols) if c.key == "recognized_project_name")
    opt = QStyleOptionViewItem()
    ed_l1 = delegate.createEditor(None, opt, model.index(0, col_idx))
    ed_l2 = delegate.createEditor(None, opt, model.index(1, col_idx))
    assert isinstance(ed_l1, MultiFilterDropdownEditor)
    assert isinstance(ed_l2, FilterDropdownEditor)


def test_cost_code_editor_multi_for_l0_l2_single_for_l3(qapp):
    # C8: 流程Cost Code 编辑器按行层级 — 无需拆分/拆分项目行=多选，拆分科目行=单选。
    from PyQt6.QtWidgets import QStyleOptionViewItem

    from costflow.views.grid import (
        FilterDropdownEditor,
        GridDelegate,
        GridModel,
        GridRow,
        MultiFilterDropdownEditor,
    )
    from costflow.views.grid_columns import ViewMode

    model = GridModel()
    model.set_state(
        rows=[
            GridRow(row_id="r-L2-0", record_id=1, level=2),
            GridRow(row_id="r-L3-0-0", record_id=1, level=3),
        ],
        mode=ViewMode.FLOW,
    )
    delegate = GridDelegate(lambda key, row: ["A", "B"])
    col_idx = next(i for i, c in enumerate(model._cols) if c.key == "sw_cost_code")
    opt = QStyleOptionViewItem()
    ed_l2 = delegate.createEditor(None, opt, model.index(0, col_idx))  # 拆分项目行→多选
    ed_l3 = delegate.createEditor(None, opt, model.index(1, col_idx))  # 拆分科目行→单选
    assert isinstance(ed_l2, MultiFilterDropdownEditor)
    assert isinstance(ed_l3, FilterDropdownEditor)


def test_cost_code_structural_edit_is_undoable(loaded_window):
    # C8: 无需拆分行多选成本码 → 经撤销栈展开嵌套(1项目2科目); 撤销恢复。
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    engine, l0 = _req001_l0(window)
    rid = l0.record_id
    window._v2_on_cell_edited(l0.row_id, "sw_cost_code", "", "A-01 | A-02")
    rows = engine.rows_by_record[rid]
    assert len([r for r in rows if r.level == 3]) == 2
    window._v2_undo_stack.undo()
    rows = engine.rows_by_record[rid]
    assert len(rows) == 1
    assert rows[0].level == 0


def test_restructure_is_undoable(loaded_window):
    # C6: 识别多选重构走可撤销命令 — 撤销恢复原结构、重做再次重构。
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    engine, l0 = _req001_l0(window)
    rid = l0.record_id
    assert l0.level == 0
    window._v2_on_cell_edited(l0.row_id, "recognized_project_name", "", "项目甲 | 项目乙")
    assert len([r for r in engine.rows_by_record[rid] if r.level == 2]) == 2
    # 撤销 → 恢复成原来的单条无需拆分行
    window._v2_undo_stack.undo()
    rows = engine.rows_by_record[rid]
    assert len(rows) == 1
    assert rows[0].level == 0
    # 重做 → 再次拆成两条
    window._v2_undo_stack.redo()
    assert len([r for r in engine.rows_by_record[rid] if r.level == 2]) == 2


def test_reset_record_split_is_undoable(loaded_window):
    # C7: 返回初始把本流程重置为自动拆分，且可再撤销回手动重构。
    from costflow.app.controllers.editing import ResetSplitCommand

    window = loaded_window
    _select_projects(window, ["100 Main St"])
    engine, l0 = _req001_l0(window)
    rid = l0.record_id
    window._v2_on_cell_edited(l0.row_id, "recognized_project_name", "", "项目甲 | 项目乙")
    assert len([r for r in engine.rows_by_record[rid] if r.level == 2]) == 2
    # 返回初始 → 回到单条无需拆分行(REQ-001 源为单项目)
    window._v2_undo_stack.push(ResetSplitCommand(window, rid))
    rows = engine.rows_by_record[rid]
    assert len(rows) == 1
    assert rows[0].level == 0
    # 撤销「返回初始」→ 恢复手动重构的两条
    window._v2_undo_stack.undo()
    assert len([r for r in engine.rows_by_record[rid] if r.level == 2]) == 2


def test_user_edited_amount_gets_edited_color(loaded_window):
    window = loaded_window
    _select_projects(window, ["100 Main St"])
    target = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0
    )
    record = window._record_by_id(target.record_id)

    window._v2_on_cell_edited(target.row_id, "flow_amount", record.get("amount"), "26500")

    main = _grid_row(window, target.row_id)
    assert main is not None
    assert main.cell_backgrounds.get("flow_amount") == ui_colors.USER_EDITED
