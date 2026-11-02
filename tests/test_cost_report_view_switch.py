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


def test_capture_snapshot_persists_and_renders(loaded_window, request):
    """直接调拍照装配路径(不弹窗): 用真实助手装快照 → 存库 → 列表 → 选中渲染报告。"""
    import json

    from costflow.db import CostSnapshotDAO
    from costflow.services.cost_snapshot import build_cost_snapshot
    from costflow.services.i18n import current_language, set_language

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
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
    # 条20 合并后的四节(项目信息/预算与动态对比/上期对比/预警)。
    assert "项目信息" in html
    assert "预算与动态成本对比" in html  # 条20: 二预算 + 三动态对比 合并节
    assert "预算执行比例" in html
    assert "成本预警" in html
    assert "与上期动态成本对比" in html
    # 成本后评估子标签(反馈6: 三节 + 三级明细 + 总结分析)。
    post = win._v2_cost_report_widget._report_post.toHtml()
    assert "成本后评估" in post
    assert "决算" in post  # 三、动态成本与预算对比（决算）
    assert "总结分析" in post
    assert "评估总结" in post


def test_current_author_nonempty(loaded_window):
    """拍照人解析: 未登录云端 → 兜底系统用户名(非空)。"""
    win = loaded_window
    assert win._v2_current_author()  # 非空(getpass 兜底)


def test_cost_report_verified_empty_scope_does_not_show_all_snapshots(
    loaded_window, monkeypatch
):
    from costflow.db import CostSnapshotDAO

    win = loaded_window
    CostSnapshotDAO(win._costflow_db).create_snapshot(
        "local",
        project_id="P1",
        snapshot_json="{}",
        total_budget=100.0,
        total_dynamic=100.0,
    )
    monkeypatch.setattr(win, "_v2_cloud_authority_active", lambda: False)
    win._nav_scope = object()
    win._nav_resolve_project_ids = lambda scope: set()

    win._v2_load_cost_report_view()

    assert win._v2_cost_report_widget._all_snapshots == []


def test_build_cost_report_multi_project_merge(loaded_window):
    """D-M2e: _v2_build_cost_report 合并多项目, 每项目取最新快照=本次/次新=上次。"""
    import json
    import time

    from costflow.db import CostSnapshotDAO
    from costflow.services.cost_snapshot import build_cost_snapshot

    win = loaded_window
    dao = CostSnapshotDAO(win._costflow_db)

    def _cap(pid, name, dyn, ts):
        snap = build_cost_snapshot(
            pid,
            name,
            # incurred=dyn, 预算0 → totals.dynamic = 已发生 + max(0,0−已发生) = dyn(科目视角口径)。
            {
                "01-11-0010": {
                    "budget": 0.0,
                    "incurred": dyn,
                    "dynamic": dyn,
                    "has_budget": False,
                    "desc": "x",
                }
            },
        )
        return dao.create_snapshot(
            "local",
            project_id=pid,
            snapshot_json=json.dumps(snap, ensure_ascii=False),
            total_budget=100.0,
            total_dynamic=dyn,
            created_at=str(ts),
        )

    base = time.time()
    _cap("PA", "项目甲", 80.0, base)  # 甲 上次
    _cap("PA", "项目甲", 120.0, base + 10)  # 甲 本次(更晚=最新)
    _cap("PB", "项目乙", 90.0, base + 5)  # 乙 仅一次

    report = win._v2_build_cost_report(["PA", "PB"])
    assert len(report["projects"]) == 2
    by_name = {p["snapshot"]["project_name"]: p for p in report["projects"]}
    # 甲: 本次=120(最新), 上次=80
    self_a = by_name["项目甲"]
    assert self_a["snapshot"]["totals"]["dynamic"] == 120.0
    assert self_a["previous"]["totals"]["dynamic"] == 80.0
    assert self_a["snapshot_meta"]["current_snapshot_id"]
    assert self_a["snapshot_meta"]["previous_snapshot_id"]
    # 乙: 仅一次 → 无上次
    assert by_name["项目乙"]["previous"] is None
    assert report["generated_by"]  # 编制人非空


def test_build_cost_report_honors_version_overrides(loaded_window):
    """item1: 用户显式选「本次/上次对比」快照版本时, 报告用所选版本(不强制用最新)。"""
    import json
    import time

    from costflow.db import CostSnapshotDAO
    from costflow.services.cost_snapshot import build_cost_snapshot

    win = loaded_window
    dao = CostSnapshotDAO(win._costflow_db)

    def _cap(pid, name, dyn, ts):
        snap = build_cost_snapshot(
            pid,
            name,
            # incurred=dyn, 预算0 → totals.dynamic = 已发生 + max(0,0−已发生) = dyn(科目视角口径)。
            {
                "01-11-0010": {
                    "budget": 0.0,
                    "incurred": dyn,
                    "dynamic": dyn,
                    "has_budget": False,
                    "desc": "x",
                }
            },
        )
        return dao.create_snapshot(
            "local",
            project_id=pid,
            snapshot_json=json.dumps(snap, ensure_ascii=False),
            total_budget=100.0,
            total_dynamic=dyn,
            created_at=str(ts),
        )

    base = time.time()
    old_id = _cap("PC", "项目丙", 70.0, base)  # 旧
    _cap("PC", "项目丙", 130.0, base + 10)  # 新(最新)
    # 用户选: 本次=旧快照(70), 不做上期对比。报告应以 70 为本次、无上次(而非默认 130/70)。
    overrides = {"PC": {"current": old_id, "previous": ""}}
    report = win._v2_build_cost_report(["PC"], overrides=overrides)
    p = report["projects"][0]
    assert p["snapshot"]["totals"]["dynamic"] == 70.0  # 用了所选的旧快照
    assert p["previous"] is None  # 上次对比=无


def test_formal_report_versions_are_not_cached_without_business_snapshot(loaded_window):
    from costflow.db import ReportVersionDAO, SettingsDAO
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS

    win = loaded_window
    SettingsDAO(win._costflow_db).set(SETTING_BUSINESS_API_READ_MODELS, "1")

    win._v2_persist_report_versions(
        ["P1"],
        "动态报告",
        "后评估报告",
        "<div>dynamic</div>",
        "<div>post</div>",
        dynamic_snapshot_result=None,
        post_snapshot_result=None,
    )

    assert ReportVersionDAO(win._costflow_db).list_versions("local") == []


def test_cost_report_export_requires_cloud_snapshot_in_business_api_mode(
    loaded_window, monkeypatch, tmp_path
):
    from PyQt6.QtWidgets import QFileDialog, QMessageBox

    import costflow.services.report_export as report_export
    from costflow.db import SettingsDAO
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS

    win = loaded_window
    SettingsDAO(win._costflow_db).set(SETTING_BUSINESS_API_READ_MODELS, "1")
    win._v2_cost_report_widget.set_report_html(dynamic_html="<p>dynamic</p>", dynamic_meta={})
    warnings = []
    calls = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *a, **k: warnings.append((a, k)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *a, **k: (str(tmp_path / "blocked.doc"), "")),
    )
    monkeypatch.setattr(
        report_export,
        "export_word_doc",
        lambda html, path, **kwargs: calls.append((html, path, kwargs)) or True,
    )

    win._v2_on_cost_report_export("word")

    assert calls == []
    assert warnings, "cloud mode export without formal snapshot should warn"


def test_cost_report_export_allows_cached_cloud_snapshot_metadata(
    loaded_window, monkeypatch, tmp_path
):
    from PyQt6.QtWidgets import QFileDialog, QMessageBox

    import costflow.services.report_export as report_export
    from costflow.db import SettingsDAO
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS

    win = loaded_window
    SettingsDAO(win._costflow_db).set(SETTING_BUSINESS_API_READ_MODELS, "1")
    win._v2_cost_report_widget.set_report_html(
        dynamic_html="<p>dynamic</p>",
        dynamic_meta={"report_id": "report-1", "snapshot_version": "report_snapshot:abc"},
    )
    infos = []
    calls = []
    target = tmp_path / "formal.doc"
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda *a, **k: infos.append((a, k)) or QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *a, **k: (str(target), "")),
    )
    monkeypatch.setattr(
        report_export,
        "export_word_doc",
        lambda html, path, **kwargs: calls.append((html, path, kwargs)) or True,
    )

    win._v2_on_cost_report_export("word")

    from costflow.services.i18n import current_language, t

    assert calls == [
        (
            "<p>dynamic</p>",
            str(target),
            {
                "document_title": t("report.title.dynamic_plain"),
                "language": current_language(),
            },
        )
    ]
    assert infos, "successful export should still show completion message"
