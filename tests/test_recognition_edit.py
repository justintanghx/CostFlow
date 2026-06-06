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
