"""owner 2026-06-24: 进项目后流程视角显示该项目**全部流程**(不分类型/状态)。

真因=全局「数据源筛选栏」默认只勾选了部分流程类型/状态, 在最底层就把打回/撤回/其它类型的
流程丢掉了。改造=默认全部勾选 + 全勾视为不限制(连列表外状态也放行) + 一次性迁移重置老用户旧窄选择。
"""

import types
import unittest


# ---------------------------------------------------------------------------
# A1 + A2: 默认全部勾选, 且全勾 → selected_* 返回空集(不过滤)。用真实窗口端到端验证。
# ---------------------------------------------------------------------------
def test_source_status_filters_default_all_checked(main_window):
    w = main_window
    src_all = {d for _, d in w.cmb_source_filter.items_data()}
    sts_all = {d for _, d in w.cmb_status_filter.items_data()}
    # 默认全部勾选(显示全部流程)。
    assert set(w.cmb_source_filter.checked_data()) == src_all
    assert set(w.cmb_status_filter.checked_data()) == sts_all
    # 全勾 → selected_* 返回空集(accepts_primary_filters 视空集为不过滤)。
    assert w.selected_sources() == set()
    assert w.selected_statuses() == set()


def test_selected_sources_partial_returns_subset(main_window):
    w = main_window
    box = w.cmb_source_filter
    drop = box.items_data()[0][1]
    box.set_checked_data([d for _, d in box.items_data() if d != drop])
    # 勾选只编辑待确认条件；真实按钮确认后才影响下游过滤。
    assert w.selected_sources() == set()
    assert w._v2_source_filter_pending
    w.btn_apply_source_filter.click()
    sel = w.selected_sources()
    assert not w._v2_source_filter_pending
    # 确认部分勾选 → 开始过滤，返回剩余勾选集。
    assert drop not in sel
    assert len(sel) == box.model().rowCount() - 1


def test_checked_or_unrestricted_helper():
    from costflow.app.main_window import MainWindow

    class _Box:
        def __init__(self, checked, total):
            self._checked, self._total = checked, total

        def checked_data(self):
            return list(self._checked)

        def model(self):
            total = self._total

            class _M:
                def rowCount(self):
                    return total

            return _M()

    # 全勾 → 空集; 部分 → 子集; 空框 → 空集。
    assert MainWindow._checked_or_unrestricted(_Box(["A", "B", "C"], 3)) == set()
    assert MainWindow._checked_or_unrestricted(_Box(["A"], 3)) == {"A"}
    assert MainWindow._checked_or_unrestricted(_Box([], 0)) == set()


# ---------------------------------------------------------------------------
# A3: 一次性迁移——首次把数据源/状态强制全勾并落标志; 之后尊重用户手动选择。
# ---------------------------------------------------------------------------
class _Cache:
    def __init__(self, store):
        self.store = store

    def get_user_pref(self, key, default=None):
        return self.store.get(key, default)

    def set_user_pref(self, key, value):
        self.store[key] = value


class _Box:
    def __init__(self):
        self.all_checked_calls = []

    def set_all_checked(self, checked):
        self.all_checked_calls.append(checked)


def _bind_restore(store):
    from costflow.app.controllers.filtering import FilteringMixin

    stub = types.SimpleNamespace()
    stub._costflow_cache = _Cache(store)
    stub.cmb_source_filter = _Box()
    stub.cmb_status_filter = _Box()
    stub.resetting_filters = False
    calls = []
    stub._v2_restore_source_filter = lambda p: calls.append("source")
    stub._v2_restore_header_filter = lambda p: calls.append("header")
    stub._v2_restore_combo_filter = lambda p: calls.append("combo")
    stub._v2_persist_active_filters = lambda: calls.append("persist")
    restore = types.MethodType(FilteringMixin._v2_restore_active_filters, stub)
    return stub, restore, calls


class ShowAllFlowsMigrationTest(unittest.TestCase):
    def test_first_run_forces_all_checked_and_sets_flag_and_skips_source_restore(self):
        store = {
            "active_filters": {"source": {"flow_types": ["Speed Lark"]}, "header": {}, "combo": {}}
        }
        stub, restore, calls = _bind_restore(store)
        restore()
        # 两个筛选框被强制全勾。
        self.assertEqual(stub.cmb_source_filter.all_checked_calls, [True])
        self.assertEqual(stub.cmb_status_filter.all_checked_calls, [True])
        # 迁移标志落盘。
        self.assertTrue(store.get("show_all_flows_migrated_v1"))
        # 迁移当次跳过数据源还原(保持全勾), 但还原 header/combo, 并持久化。
        self.assertNotIn("source", calls)
        self.assertIn("header", calls)
        self.assertIn("combo", calls)
        self.assertIn("persist", calls)

    def test_second_run_respects_user_selection(self):
        store = {
            "show_all_flows_migrated_v1": True,
            "active_filters": {"source": {"flow_types": ["Speed Lark"]}, "header": {}, "combo": {}},
        }
        stub, restore, calls = _bind_restore(store)
        restore()
        # 已迁移 → 不再强制全勾, 正常还原用户保存的数据源选择。
        self.assertEqual(stub.cmb_source_filter.all_checked_calls, [])
        self.assertEqual(stub.cmb_status_filter.all_checked_calls, [])
        self.assertIn("source", calls)


if __name__ == "__main__":
    unittest.main()
