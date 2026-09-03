"""bug#3(owner 2026-06-27「删待发生」): 科目码覆盖(待发生/已发生/备注)写后必 bump ``_v2_db_generation``。

真因(workflow w5cnngden synthesis 取证): ``_v2_save_cost_code_override`` 写 cloud_cost_code_overrides
表但**不 bump data_gen**; 而 grid_sig 的内容指纹(grid_controller.py:1844)只含 flow/split, 不含 override
表 → 后续 ``_v2_refresh_grid`` 命中 base-rows 缓存 → 返回旧行**盖掉乐观补丁** = 清空/改了又显旧
(=待发生"删了又还原"的显示根)。修=覆盖写后 ``_v2_bump_data_gen()``(不 mark_dirty: 覆盖不改拆分行→
不重拆、零额外卡顿)。与场景2 honor-empty 修配合: 清空既算空白又真重建显示。本测钉死 gen 必增。
"""

from __future__ import annotations


def _stub_main_window():
    from costflow.app.main_window import MainWindow

    w = MainWindow.__new__(MainWindow)
    w._v2_db_generation = 5
    w._v2_row_id_to_record_id = lambda rid: -1  # cc- 科目汇总行 = 负 record_id → 走 override 分支
    w._v2_active_scope_single_project_id = lambda: "project-1"
    w._v2_save_analysis_override = lambda *a: None
    w._v2_optimistic_three_cols_patch = lambda *a: None
    w._v2_refresh_grid = lambda *a, **k: None
    return w


def test_unincurred_override_bumps_data_gen():
    # L1 待发生写入(新表路径成功)→ gen 必增, 使 refresh 真重建。
    w = _stub_main_window()
    w._v2_save_cost_code_override = lambda *a: True
    w._v2_apply_cell_edit("cc-03-00-0000", "subject_unincurred_dynamic_cost", "", "100")
    assert w._v2_db_generation > 5, "★待发生覆盖写后必 bump data_gen(否则 refresh 缓存命中显旧)"


def test_incurred_formula_output_is_not_saved_or_bumped():
    w = _stub_main_window()
    calls = []
    w._v2_save_cost_code_override = lambda *a: calls.append(a) or True
    w._v2_apply_cell_edit("cc-03-00-0000", "subject_incurred_dynamic_cost", "200", "")
    assert w._v2_db_generation == 5
    assert calls == []


def test_legacy_fallback_path_also_bumps():
    # 多项目作用域 → _v2_save_cost_code_override 返 False → 走 legacy analysis_override + 我加的 bump 仍生效。
    w = _stub_main_window()
    w._v2_save_cost_code_override = lambda *a: False
    w._v2_apply_cell_edit("cc-03-31-0010", "subject_unincurred_remark", "备注", "")
    assert w._v2_db_generation > 5
