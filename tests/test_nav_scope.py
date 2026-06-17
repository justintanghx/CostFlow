"""UI 重构 Part1 · Phase5 —— 动态成本级联各视角「真正接范围」的单元测试。

不构造重量级 MainWindow; 用一个挂了 ``NavigationMixin`` 的轻量桩对象, 记录它对既有
``_v2_*`` 管线的调用, 验证:

1. 按记录视角(流程/科目/供应商/费用类别/工人/付款): set_confirmed_names **且** 立即
   _v2_apply_filters(immediate=True) —— 这是 Phase4 漏掉、导致范围形同虚设的关键修复。
2. 指标分析: 永远全局(filtered_ids=None, 不调 apply_filters/set_confirmed_names)。
3. 成本汇总: 走 _v2_apply_summary_display_filter, scope_type → 正确维度。
4. 主数据(项目信息/合同台账/无流程付款): 不碰 record 过滤, 靠 _nav_filter_master_rows。
5. _nav_filter_master_rows 按各自口径(project_id / 项目名 / 合同块)缩行。
6. 全局清范围把 _v2_filtered_ids 置 None(全公司供应商/工人名单不残留上一个范围)。
"""

import unittest

from costflow.app.controllers.navigation import NavigationMixin
from costflow.services.scoped_views import Scope
from costflow.views.grid import GridRow


class _NavStub(NavigationMixin):
    """挂 NavigationMixin 的桩: 把对既有管线的调用记录下来, 不真渲染。"""

    def __init__(self, scope_ids=None, names=None):
        self._nav_scope = None
        self._nav_sub_mode = ""
        self._v2_filtered_ids = "SENTINEL"  # 便于断言是否被改成 None
        self._v2_suppress_project_default_view = False
        self._v2_summary_display_filter = {
            "cost_owners": set(),
            "project_types": set(),
            "project_ids": set(),
        }
        self._v2_cost_summary_cache = "DIRTY"
        self._scope_ids = set(scope_ids or set())
        self._names = dict(names or {})
        self.calls = []
        self._v2_project_filter = self._FakeFilter(self.calls)

    class _FakeFilter:
        def __init__(self, calls):
            self._calls = calls

        def set_confirmed_names(self, names, *, emit=True, group_label=""):
            self._calls.append(("set_confirmed_names", sorted(names), emit))

        def clear(self):
            self._calls.append(("clear",))

    # --- 桩掉 NavigationMixin 依赖的解析助手 ---
    def _nav_resolve_project_ids(self, scope):
        return set(self._scope_ids)

    def _nav_project_names(self):
        return dict(self._names)

    # --- 桩掉既有管线方法, 仅记录调用 ---
    def _v2_apply_filters(self, *, immediate=False):
        self.calls.append(("apply_filters", immediate))

    def _v2_on_toolbar_action(self, action_id, payload):
        self.calls.append(("toolbar", action_id))

    def _v2_apply_summary_display_filter(self, **kwargs):
        self.calls.append(("summary_filter", kwargs))

    def _v2_clear_summary_display_filter(self):
        self.calls.append(("summary_clear",))

    def _names_of(self, tag):
        return [c for c in self.calls if c[0] == tag]


def _pinfo_row(pid):
    r = GridRow(row_id=f"pinfo-{pid}", record_id=-1, level=0)
    r.raw_cells["project_id"] = pid
    return r


def _offproc_row(project_name, *, blank=False):
    r = GridRow(row_id="offproc", record_id=-1, level=0)
    if blank:
        r.raw_cells["is_blank_add"] = True
    else:
        r.cells["op_project"] = project_name
    return r


def _ledger_row(cid, pid="", projects_raw=""):
    r = GridRow(row_id=f"led-{cid}", record_id=-1, level=0, merge_group=f"ledger-ct-{cid}")
    r.raw_cells["contract_id"] = cid
    if pid:
        r.raw_cells["split_project_raw"] = pid
    if projects_raw:
        r.raw_cells["projects_raw"] = projects_raw
    return r


class NavApplyScopedRoutingTest(unittest.TestCase):
    def test_records_view_recomputes_filtered_ids(self):
        """流程视角: set_confirmed_names + 立即 apply_filters(immediate=True)(Phase4 缺口修复)。"""
        stub = _NavStub(scope_ids={"P1", "P2"}, names={"P1": "项目甲", "P2": "项目乙"})
        stub._nav_apply_scoped(Scope("project_type", "SFH"), "flow")
        kinds = [c[0] for c in stub.calls]
        self.assertIn("set_confirmed_names", kinds)
        self.assertIn("apply_filters", kinds)
        # apply_filters 必须 immediate=True(否则 200ms 去抖后才生效, 切视角时仍读旧 ids)。
        self.assertTrue(any(c == ("apply_filters", True) for c in stub.calls))
        # set_confirmed_names 用范围解析出的项目名(身份=项目名)。
        sc = stub._names_of("set_confirmed_names")[0]
        self.assertEqual(sc[1], ["项目乙", "项目甲"])
        self.assertEqual(sc[2], False)  # emit=False
        # apply_filters 必须发生在切视角(toolbar)之前。
        self.assertLess(kinds.index("apply_filters"), kinds.index("toolbar"))

    def test_payment_follows_scope_like_records(self):
        stub = _NavStub(scope_ids={"P1"}, names={"P1": "项目甲"})
        stub._nav_apply_scoped(Scope("project_id", "P1"), "payment")
        kinds = [c[0] for c in stub.calls]
        self.assertIn("apply_filters", kinds)  # 付款跟随范围(读 filtered_ids)

    def test_metrics_stays_global(self):
        """指标分析: filtered_ids=None, 绝不 set_confirmed_names / apply_filters。"""
        stub = _NavStub(scope_ids={"P1"}, names={"P1": "项目甲"})
        stub._nav_apply_scoped(Scope("project_type", "SFH"), "metrics")
        kinds = [c[0] for c in stub.calls]
        self.assertIsNone(stub._v2_filtered_ids)
        self.assertNotIn("set_confirmed_names", kinds)
        self.assertNotIn("apply_filters", kinds)
        self.assertIn(("toolbar", "view.metrics"), stub.calls)

    def test_master_view_skips_record_filter(self):
        """主数据视角: 不碰 record 过滤(靠 _nav_filter_master_rows)。"""
        for vm in ("project_info", "contract_ledger", "off_process_cost"):
            stub = _NavStub(scope_ids={"P1"}, names={"P1": "项目甲"})
            stub._nav_apply_scoped(Scope("project_type", "SFH"), vm)
            kinds = [c[0] for c in stub.calls]
            self.assertNotIn("set_confirmed_names", kinds, vm)
            self.assertNotIn("apply_filters", kinds, vm)
            self.assertIn(("toolbar", f"view.{vm}"), stub.calls, vm)
            # _nav_scope 已记录 → 主数据分支据此缩行。
            self.assertIsNotNone(stub._nav_scope)

    def test_cost_summary_uses_display_filter(self):
        stub = _NavStub(scope_ids={"P1"}, names={"P1": "项目甲"})
        stub._nav_apply_scoped(Scope("project_type", "SFH"), "cost_summary")
        sf = stub._names_of("summary_filter")
        self.assertEqual(len(sf), 1)
        self.assertEqual(sf[0][1], {"project_types": {"SFH"}})

    def test_cost_summary_cost_owner_dimension(self):
        stub = _NavStub(scope_ids={"P1"}, names={"P1": "项目甲"})
        stub._nav_apply_scoped(Scope("cost_owner", "汤怀鑫"), "cost_summary")
        sf = stub._names_of("summary_filter")
        self.assertEqual(sf[0][1], {"cost_owners": {"汤怀鑫"}})


class NavFilterMasterRowsTest(unittest.TestCase):
    def test_global_passthrough(self):
        """_nav_scope=None → 逐字返回(全局零改动)。"""
        stub = _NavStub()
        rows = [_pinfo_row("P1"), _pinfo_row("P9")]
        self.assertIs(stub._nav_filter_master_rows(rows, "project_info"), rows)

    def test_project_info_filter_by_id(self):
        stub = _NavStub(scope_ids={"P1", "P2"}, names={"P1": "甲", "P2": "乙"})
        stub._nav_scope = Scope("project_type", "SFH")
        rows = [_pinfo_row("P1"), _pinfo_row("P9"), _pinfo_row("P2")]
        out = stub._nav_filter_master_rows(rows, "project_info")
        self.assertEqual([r.raw_cells["project_id"] for r in out], ["P1", "P2"])

    def test_off_process_filter_by_name_keeps_blank(self):
        stub = _NavStub(scope_ids={"P1"}, names={"P1": "项目甲"})
        stub._nav_scope = Scope("project_id", "P1")
        rows = [
            _offproc_row("项目甲"),
            _offproc_row("项目乙"),
            _offproc_row("", blank=True),
        ]
        out = stub._nav_filter_master_rows(rows, "off_process_cost")
        self.assertEqual(len(out), 2)  # 项目甲 + 末尾「新增」空行
        self.assertTrue(any(r.raw_cells.get("is_blank_add") for r in out))
        self.assertFalse(any(r.cells.get("op_project") == "项目乙" for r in out))

    def test_contract_ledger_keeps_whole_block(self):
        """合同块: 块内任一行项目命中 → 整块保留(跨多项目合同、span 合并不能逐行裁)。"""
        stub = _NavStub(scope_ids={"P1"}, names={"P1": "甲"})
        stub._nav_scope = Scope("project_id", "P1")
        rows = [
            _ledger_row("c1", pid="P1"),  # 命中
            _ledger_row("c1", pid="P9"),  # 同块另一项目行 → 也留
            _ledger_row("c2", pid="P9"),  # 整块未命中 → 去掉
            _ledger_row("c2", pid="P8"),
        ]
        out = stub._nav_filter_master_rows(rows, "contract_ledger")
        self.assertEqual({r.raw_cells["contract_id"] for r in out}, {"c1"})
        self.assertEqual(len(out), 2)  # c1 整块两行都在

    def test_contract_ledger_matches_projects_raw(self):
        """合同首行只在 projects_raw 里带多项目(明细行 pid 为空)也能命中整块。"""
        stub = _NavStub(scope_ids={"P2"}, names={"P2": "乙"})
        stub._nav_scope = Scope("project_id", "P2")
        rows = [
            _ledger_row("c5", projects_raw="P1 | P2 | P3"),
            _ledger_row("c5", pid=""),
        ]
        out = stub._nav_filter_master_rows(rows, "contract_ledger")
        self.assertEqual(len(out), 2)

    def test_empty_scope_does_not_blank_everything(self):
        """范围解析不出项目(空) → 不过滤(显全量胜过显空白)。"""
        stub = _NavStub(scope_ids=set(), names={})
        stub._nav_scope = Scope("project_type", "未知")
        rows = [_pinfo_row("P1"), _pinfo_row("P2")]
        out = stub._nav_filter_master_rows(rows, "project_info")
        self.assertEqual(len(out), 2)


class NavClearScopeTest(unittest.TestCase):
    def test_clear_sets_filtered_ids_none(self):
        """全局清范围 → filtered_ids=None(全公司供应商/工人名单不残留上一个范围)。"""
        stub = _NavStub()
        stub._v2_filtered_ids = {"old", "scope", "ids"}
        stub._nav_clear_scope_filter()
        self.assertIsNone(stub._v2_filtered_ids)
        self.assertIn(("clear",), stub.calls)  # 项目筛选控件被清
        self.assertEqual(stub._v2_summary_display_filter["project_types"], set())


if __name__ == "__main__":
    unittest.main()
