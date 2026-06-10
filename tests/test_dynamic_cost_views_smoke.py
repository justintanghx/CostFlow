"""动态成本大改造端到端冒烟: 经 MainWindow 完整刷新链(构造→载入→选项目→切视角→
渲染)验证新增/重构最重的视角不崩且新列就位与排位正确。

test_mainwindow_smoke.py 覆盖了 FLOW/COST_SUMMARY/PROJECT_INFO, 但没覆盖本次改造
核心的 COST_CODE(嵌套合并块+匹配器+预算+footer)与 CONTRACT_LEDGER(合同台账)。
这两条刷新链最易出"presenter 单测过、控制层刷新没接好"的缝隙(已抓到预算漏传一例),
故在这里系统性补端到端冒烟。
"""

from costflow.views.grid_columns import ViewMode


def _select_projects(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def test_cost_code_view_renders_with_new_columns(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.COST_CODE)
    assert window._v2_view_mode == ViewMode.COST_CODE

    model = window._v2_dyn_grid.grid_model()
    keys = [c.key for c in model.columns()]
    # 需求3: Cost Code 合一列在(cc_code 加宽显示 code␠desc), Code Description 旧列已摘掉。
    assert "cc_code" in keys
    assert "cc_desc" not in keys
    # 需求5/7: 合同名列 + 动态/已发生/待发生列就位。
    assert "subject_contract_names" in keys
    assert "subject_dynamic_cost" in keys
    assert "subject_incurred_dynamic_cost" in keys
    assert "subject_unincurred_dynamic_cost" in keys
    # 完整刷新链(嵌套合并块 + 匹配器 + footer)跑通并产出行。
    assert model.rows()


def test_flow_view_attributed_and_recognized_columns_placed(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.FLOW)

    keys = [c.key for c in window._v2_dyn_grid.grid_model().columns()]
    assert "sw_cost_code" in keys
    # 需求6: 归属合同列在流程Cost Code 左侧。
    assert "attributed_contract" in keys
    assert keys.index("attributed_contract") < keys.index("sw_cost_code")
    # 需求1: 识别Cost Code 列在流程Cost Code 右侧。
    assert "recognized_cost_code" in keys
    assert keys.index("recognized_cost_code") > keys.index("sw_cost_code")
    # 流程视角应产出记录行(完整链不崩)。
    assert window._v2_dyn_grid.grid_model().rows()


def test_contract_ledger_view_renders(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.CONTRACT_LEDGER)
    assert window._v2_view_mode == ViewMode.CONTRACT_LEDGER

    model = window._v2_dyn_grid.grid_model()
    keys = [c.key for c in model.columns()]
    # 动态成本大改造 II R1: 合同台账两层嵌套列就位(项目名称多选/合同范围/拆分项目/拆分Cost Code)。
    for k in (
        "led_projects",
        "led_scope",
        "led_vendor_name",
        "led_contracting_method",
        "led_contract_amount",
        "led_split_project",
        "led_scope_code",
        "led_scope_split_amount",
        "led_remark",
    ):
        assert k in keys, f"缺合同台账列 {k}"
    # 空台账也应安全渲染(不崩, 行列表可取)。
    assert model.rows() == [] or model.rows()


def test_recalc_and_refresh_rebuilds_all_views(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.COST_CODE)
    # R10: 统一重算钩子跑通完整刷新链不崩, 主网格列/行仍在(派生上下文重算)。
    window._v2_recalc_and_refresh()
    assert window._v2_view_mode == ViewMode.COST_CODE
    assert window._v2_dyn_grid.grid_model().columns()
    assert window._v2_dyn_grid.grid_model().rows()


def test_worker_roster_view_renders(loaded_window, sample_projects):
    window = loaded_window
    _select_projects(window, sample_projects)
    window._v2_on_view_mode_changed(ViewMode.WORKER_ROSTER)
    assert window._v2_view_mode == ViewMode.WORKER_ROSTER
    keys = [c.key for c in window._v2_dyn_grid.grid_model().columns()]
    # R2: 工人名单列就位。
    for k in ("wk_name", "wk_trade", "wk_cost_code", "wk_applied_amount"):
        assert k in keys, f"缺工人名单列 {k}"
    # 空名单也安全渲染(至少末尾新增工人行), 不崩。
    rows = window._v2_dyn_grid.grid_model().rows()
    assert rows == [] or rows


def test_view_round_trip_through_all_dynamic_views(loaded_window, sample_projects):
    """连续切换 流程↔科目↔合同台账↔工人名单↔流程, 每步刷新链都不崩, 末态列与视角自洽。"""
    window = loaded_window
    _select_projects(window, sample_projects)
    for mode in (
        ViewMode.COST_CODE,
        ViewMode.CONTRACT_LEDGER,
        ViewMode.WORKER_ROSTER,
        ViewMode.FLOW,
        ViewMode.COST_CODE,
        ViewMode.FLOW,
    ):
        window._v2_on_view_mode_changed(mode)
        assert window._v2_view_mode == mode
        assert window._v2_dyn_grid.grid_model().columns()
    # 回到流程视角仍渲染记录行。
    assert window._v2_dyn_grid.grid_model().rows()
