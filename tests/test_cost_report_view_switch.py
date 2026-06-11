"""大改造III D-M1c: 成本报告视角接入 —— 切视角显示复合控件; 拍照写库 + 选快照渲染。"""


def test_switch_to_cost_report_view_shows_widget(loaded_window):
    from costflow.views.grid_columns import ViewMode

    win = loaded_window
    assert win._v2_cost_report_widget is not None  # 栈页已建
    win._v2_on_view_mode_changed(ViewMode.COST_REPORT)
    assert win._v2_center_stack.currentWidget() is win._v2_cost_report_widget
    # 不崩(无快照=空列表 + 占位)
    win._v2_on_view_mode_changed(ViewMode.FLOW)
    assert win._v2_center_stack.currentWidget() is win._v2_dyn_grid


def test_capture_snapshot_persists_and_renders(loaded_window):
    """直接调拍照装配路径(不弹窗): 用真实助手装快照 → 存库 → 列表 → 选中渲染报告。"""
    import json

    from costflow.db import CostSnapshotDAO
    from costflow.services.cost_snapshot import build_cost_snapshot

    win = loaded_window
    db = win._costflow_db
    # 构造一条快照(模拟拍照装配结果), 经 DAO 存库。
    snap = build_cost_snapshot(
        "PX",
        "测试项目",
        {
            "01-11-0010": {
                "budget": 100.0,
                "incurred": 50.0,
                "dynamic": 120.0,
                "has_budget": True,
                "desc": "钢筋",
            }
        },
        author=win._v2_current_author(),
    )
    sid = CostSnapshotDAO(db).create_snapshot(
        "local",
        project_id="PX",
        snapshot_json=json.dumps(snap, ensure_ascii=False),
        author=snap["author"],
        total_budget=snap["totals"]["budget"],
        total_dynamic=snap["totals"]["dynamic"],
    )
    # 列表刷新应至少含这条。
    win._v2_load_cost_report_view()
    assert win._v2_cost_report_widget._snap_list.count() >= 1
    # 选中渲染: 完整企业版式报告(D-M2d) —— 含五节 + 预警(动态120>预算100)。
    win._v2_on_cost_report_snapshot_selected(sid)
    html = win._v2_cost_report_widget._report_dynamic.toHtml()
    assert "测试项目" in html
    assert "项目信息" in html  # 完整版式各节
    assert "动态成本 vs 预算" in html
    assert "成本预警" in html
    assert "历次拍照趋势" in html


def test_current_author_nonempty(loaded_window):
    """拍照人解析: 未登录云端 → 兜底系统用户名(非空)。"""
    win = loaded_window
    assert win._v2_current_author()  # 非空(getpass 兜底)
