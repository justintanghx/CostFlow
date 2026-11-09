"""WPS 式多步撤销/重做 + 全量可撤销 + 跳转高亮 (owner 2026-06-26)。

守卫:
  * 原先「直接保存后 return、不进撤销栈」的主数据/附表字段编辑现一律可撤销(=修复 owner 报的
    「改了某格点撤销没反应」);
  * 撤销历史限 10 步;
  * 撤销/重做后跳到那一格并高亮, 跨表自动切视图;
  * 撤销下拉只列最近 ≤10 步、最新在上、点第 k 项一次撤到那一步;
  * 科目码级覆盖的撤销靠快照恢复，同时保留其它层级的手工锁。
"""

from __future__ import annotations


def _seed_vendor(window, vendor_id="V1", name="Acme Co"):
    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.project_map import Vendor, VendorIndex
    from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS
    from costflow.views.grid_columns import ViewMode

    SettingsDAO(window._costflow_db).set(SETTING_BUSINESS_API_READ_MODELS, "0")
    dao = MasterDataMirrorDAO(window._costflow_db)
    dao.upsert_vendor(LOCAL_ORG_ID, vendor_id, name)
    window._costflow_vendors = VendorIndex([Vendor(vendor_id=vendor_id, name=name)])
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    return dao


def _vendor_names(dao):
    from costflow.master_data_sync import LOCAL_ORG_ID

    return {r["vendor_name"] for r in dao.list_vendors(LOCAL_ORG_ID)}


def test_vendor_rename_is_undoable_roundtrip(loaded_window):
    """供应商改名(原本不进撤销栈)现可撤销: 改→撤→旧值, 重做→新值。"""
    window = loaded_window
    from costflow.db import SettingsDAO

    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    dao = _seed_vendor(window)

    before = window._v2_undo_stack.count()
    window._v2_on_cell_edited("supplier-V1", "supplier_name", "Acme Co", "Acme Renamed")
    assert window._v2_undo_stack.count() == before + 1
    assert "Acme Renamed" in _vendor_names(dao) and "Acme Co" not in _vendor_names(dao)

    window._v2_undo_stack.undo()
    assert "Acme Co" in _vendor_names(dao) and "Acme Renamed" not in _vendor_names(dao)

    window._v2_undo_stack.redo()
    assert "Acme Renamed" in _vendor_names(dao)


def test_project_info_rename_is_undoable(loaded_window):
    from costflow.db import MasterDataMirrorDAO, SettingsDAO
    from costflow.master_data_sync import LOCAL_ORG_ID
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    dao = MasterDataMirrorDAO(window._costflow_db)
    dao.upsert_project(LOCAL_ORG_ID, "S0500", "原始名", "")
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)

    window._v2_on_cell_edited("project-info-S0500", "project_info_project_name", "原始名", "新名字")
    assert "新名字" in {r["project_name"] for r in dao.list_projects(LOCAL_ORG_ID)}

    window._v2_undo_stack.undo()
    names = {r["project_name"] for r in dao.list_projects(LOCAL_ORG_ID)}
    assert "原始名" in names and "新名字" not in names




def test_undo_limit_caps_at_10(loaded_window):
    window = loaded_window
    _seed_vendor(window)
    prev = "Acme Co"
    for i in range(12):
        nxt = f"Name{i}"
        window._v2_on_cell_edited("supplier-V1", "supplier_name", prev, nxt)
        prev = nxt
    assert window._v2_undo_stack.count() == 10  # 最老两步被丢弃, 控制内存


def test_redo_invalidated_by_new_edit(loaded_window):
    window = loaded_window
    _seed_vendor(window)
    window._v2_on_cell_edited("supplier-V1", "supplier_name", "Acme Co", "Name1")
    window._v2_undo_stack.undo()
    assert window._v2_undo_stack.canRedo()
    # 撤销后又做了新修改 → 重做失效(QUndoStack 原生)。
    window._v2_on_cell_edited("supplier-V1", "supplier_name", "Acme Co", "Name2")
    assert not window._v2_undo_stack.canRedo()


def test_undo_jumps_to_owning_view_and_highlights(loaded_window):
    """撤销的格在别的表里 → 自动切到那张表并高亮那一格(owner 选「自动跳转并高亮」)。"""
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    _seed_vendor(window)  # 现在在 SUPPLIER 视图
    window._v2_on_cell_edited("supplier-V1", "supplier_name", "Acme Co", "Renamed")
    # 切到别的视图再撤销。
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert window._v2_view_mode == ViewMode.FLOW
    window._v2_undo_stack.undo()
    # 自动切回供应商视图 + 高亮被改的那一格。
    assert window._v2_view_mode == ViewMode.SUPPLIER
    model = window._v2_dyn_grid.grid_model()
    assert model._highlight_cell == ("supplier-V1", "supplier_name")


def test_undo_history_menu_lists_recent_steps_newest_first(loaded_window, request):
    from costflow.services.i18n import current_language, set_language
    from costflow.views.undo_history_menu import UndoHistoryMenu

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
    window = loaded_window
    _seed_vendor(window)
    prev = "Acme Co"
    for i in range(3):
        nxt = f"N{i}"
        window._v2_on_cell_edited("supplier-V1", "supplier_name", prev, nxt)
        prev = nxt

    menu = UndoHistoryMenu(window._v2_undo_stack, "undo")
    menu._populate()
    content = menu._content
    assert content._list.count() == 3  # 3 步
    # 最新在上: 第 0 项是最后一次编辑, 标签可读(含区名「供应商」)。
    assert "供应商" in content._list.item(0).text()
    # 底部默认「撤销 1 步」(高亮首项)。
    assert content._footer.text() == "撤销 1 步"
    # 点第 3 项(最老)→ 一次撤回 3 步 → index 归 0。
    idx_before = window._v2_undo_stack.index()
    assert idx_before == 3
    menu._on_step_chosen(content._targets[2])
    assert window._v2_undo_stack.index() == 0
    # 全撤销后再开重做下拉, 镜像前进。
    redo_menu = UndoHistoryMenu(window._v2_undo_stack, "redo")
    redo_menu._populate()
    assert redo_menu._content._list.count() == 3
    assert redo_menu._content._footer.text() == "重做 1 步"


def test_undo_history_menu_cumulative_highlight_count(loaded_window, request):
    from costflow.services.i18n import current_language, set_language
    from costflow.views.undo_history_menu import UndoHistoryMenu

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
    window = loaded_window
    _seed_vendor(window)
    prev = "Acme Co"
    for i in range(4):
        nxt = f"M{i}"
        window._v2_on_cell_edited("supplier-V1", "supplier_name", prev, nxt)
        prev = nxt
    menu = UndoHistoryMenu(window._v2_undo_stack, "undo")
    menu._populate()
    content = menu._content
    content._apply_highlight(2)  # 悬停第 3 项 → 前 3 项高亮 + 底部「撤销 3 步」
    assert content._footer.text() == "撤销 3 步"


def test_undo_history_footer_uses_active_language(loaded_window):
    from costflow.services.i18n import set_language
    from costflow.views.undo_history_menu import _UndoHistoryContent

    set_language("en")
    try:
        content = _UndoHistoryContent("undo")
        content.set_items([("Edit value", 0)], "undo")
        assert content._footer.text() == "Undo 1 step(s)"
        content.set_items([], "redo")
        assert content._footer.text() == "Nothing to redo"
    finally:
        set_language("zh")


def test_long_undo_labels_keep_full_row_height_and_tooltip(qapp):
    from costflow.views.undo_history_menu import _UndoHistoryContent

    content = _UndoHistoryContent("undo")
    content.set_items([("Long edit description " * 80, 0)], "undo")
    content.resize(450, content.sizeHint().height())
    content.show()
    qapp.processEvents()
    assert not content._list.horizontalScrollBar().isVisible()
    item = content._list.item(0)
    assert content._list.viewport().height() >= content._list.visualItemRect(item).height()
    assert item.toolTip() == item.text()
    content.close()


def test_override_service_snapshot_restore_roundtrip(loaded_window):
    """父子待发生锁可共存；撤销父级编辑不会破坏既有子级锁。

    注意: ``CostCodeOverrideService.get``/DAO.get 不过滤软删, 故这里以「活跃覆盖」(include_deleted=False)
    判断 —— 这正是显示层(snapshot_overrides_for_project → by_code)看到的口径。"""
    from costflow.services.cost_code_override_service import CostCodeOverrideService

    db = loaded_window._costflow_db
    svc = CostCodeOverrideService(db)
    pid = "S0500"

    def _active():
        return {
            (r["cost_code"], r["field_key"]): r["override_value"]
            for r in svc.dao.list_for_project(svc.org_id, pid, include_deleted=False)
        }

    # Pending overrides are writable on standard L1/L2 rows only.
    svc.set_leaf(pid, "09-02-0000", "unincurred", "100")
    svc.set_leaf(pid, "09-03-0000", "unincurred", "200")
    before = svc.export_project(pid)
    assert _active() == {
        ("09-02-0000", "unincurred"): "100",
        ("09-03-0000", "unincurred"): "200",
    }

    # 父级手改只锁定父级；两个后代锁继续保留，供向上计算识别边界。
    svc.set_parent(
        pid, "09-00-0000", "unincurred", "1000", all_descendants=["09-02-0000", "09-03-0000"]
    )
    assert _active() == {
        ("09-00-0000", "unincurred"): "1000",
        ("09-02-0000", "unincurred"): "100",
        ("09-03-0000", "unincurred"): "200",
    }

    # 撤销 = 整体恢复快照: 子级不变，父级这次新建的锁被软删。
    svc.restore_project(pid, before)
    assert _active() == {
        ("09-02-0000", "unincurred"): "100",
        ("09-03-0000", "unincurred"): "200",
    }


def test_structural_vs_field_command_routing(loaded_window):
    """回归: 全量可撤销改造后命令路由不串——结构性编辑(识别项目名称)走 SplitRestructureCommand,
    普通主数据字段编辑走 FieldEditCommand。**真断言撤销栈顶的命令类型**(不只看数量), 且不 skip
    (选中项目物化引擎行后真跑)。"""
    from costflow.app.controllers.editing import FieldEditCommand, SplitRestructureCommand

    window = loaded_window
    # 选中项目 → REQ-001 可见并 auto_split, 物化引擎拆分行(否则 all_rows 为空)。
    window._v2_project_filter.set_confirmed_names(["100 Main St"], emit=False)
    window._v2_apply_filters(immediate=True)
    engine = window._costflow_split_engine
    record = next(r for r in window._costflow_records if r.get("request_no") == "REQ-001")
    l0 = engine.rows_by_record[record.record_id][0]
    stack = window._v2_undo_stack

    # 结构性编辑(识别项目名称) → 栈顶是 SplitRestructureCommand。
    window._v2_on_cell_edited(l0.row_id, "recognized_project_name", "", "某手工项目")
    top_structural = stack.command(stack.index() - 1)
    assert isinstance(top_structural, SplitRestructureCommand)

    # 普通主数据字段编辑(供应商名) → 栈顶是 FieldEditCommand(全量可撤销新路由), 不是结构命令。
    _seed_vendor(window)
    window._v2_on_cell_edited("supplier-V1", "supplier_name", "Acme Co", "Renamed Co")
    top_field = stack.command(stack.index() - 1)
    assert isinstance(top_field, FieldEditCommand)
    assert not isinstance(top_field, SplitRestructureCommand)
