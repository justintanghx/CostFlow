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
from types import SimpleNamespace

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
        self.refresh_count = 0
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

    def _v2_refresh_grid(self):
        self.refresh_count += 1
        self.calls.append(("refresh_grid",))

    def _v2_apply_summary_display_filter(self, **kwargs):
        self.calls.append(("summary_filter", kwargs))

    def _v2_clear_summary_display_filter(self):
        self.calls.append(("summary_clear",))

    def _names_of(self, tag):
        return [c for c in self.calls if c[0] == tag]


class _Mode:
    def __init__(self, value):
        self.value = value


class _CloudScopeSidebar:
    def __init__(self):
        self.items = {}

    def set_scope_items(self, scope_type, items):
        self.items[scope_type] = list(items)


class _CloudNavStub(_NavStub):
    def __init__(self):
        super().__init__()
        self._costflow_db = object()
        self._v2_sidebar = _CloudScopeSidebar()
        self._v2_cloud_project_id = "__org__"
        self._v2_cloud_selected_project_ids = ()

    def _v2_cloud_authority_active(self):
        return True

    def _nav_resolve_project_ids(self, scope):
        return NavigationMixin._nav_resolve_project_ids(self, scope)

    def _nav_project_names(self):
        return NavigationMixin._nav_project_names(self)

    def _v2_publish_cloud_empty_state(self, mode, message, *, tone="error"):
        self.calls.append(("scope_error", mode.value, message, tone))

    def _v2_retire_authoritative_view_request(self):
        self.calls.append(("retire_authoritative_view",))

    def _v2_request_navigation_project_catalog(self):
        self.calls.append(("project_catalog",))
        return True


def test_local_scope_resolution_failure_is_visible_and_fails_closed(monkeypatch):
    from costflow.services import error_guard
    from costflow.services.scoped_views import ScopedViewService

    class _LocalStub(NavigationMixin):
        _costflow_db = object()
        lbl_table_hint = _HeaderLabel()

        def _nav_cloud_authority_active(self):
            return False

    monkeypatch.setattr(
        ScopedViewService,
        "project_ids_for_scope",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("resolver failed")),
    )
    monkeypatch.setattr(
        error_guard,
        "record_error_diagnostic",
        lambda *_args, **_kwargs: "scope-diagnostic",
    )
    stub = _LocalStub()

    assert stub._nav_resolve_project_ids(Scope("project_id", "P1")) == set()
    assert stub._nav_last_scope_resolution_status == "failed"
    assert stub._nav_last_scope_diagnostics_id == "scope-diagnostic"
    assert "scope-diagnostic" in stub.lbl_table_hint.value
    assert "#b3261e" in stub.lbl_table_hint.style


class _HeaderLabel:
    def __init__(self):
        self.value = ""
        self.style = ""

    def setText(self, value):
        self.value = str(value)

    def setStyleSheet(self, value):
        self.style = str(value)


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

    def test_same_master_view_scope_change_refreshes_grid(self):
        """合同台账已打开时切另一个项目: view mode 不变也必须重刷, 防止标题和表格错位。"""
        stub = _NavStub(scope_ids={"P560"}, names={"P560": "560 Madrone"})
        stub._v2_view_mode = _Mode("contract_ledger")
        scope = Scope("project_id", "P560")

        stub._nav_apply(scope, "contract_ledger")

        self.assertEqual(stub._nav_scope, scope)
        self.assertIn(("toolbar", "view.contract_ledger"), stub.calls)
        self.assertIn(("refresh_grid",), stub.calls)
        self.assertEqual(stub.refresh_count, 1)

    def test_cost_summary_cost_owner_dimension(self):
        stub = _NavStub(scope_ids={"P1"}, names={"P1": "项目甲"})
        stub._nav_apply_scoped(Scope("cost_owner", "汤怀鑫"), "cost_summary")
        sf = stub._names_of("summary_filter")
        self.assertEqual(sf[0][1], {"cost_owners": {"汤怀鑫"}})


class CloudNavAuthorityTest(unittest.TestCase):
    @staticmethod
    def _catalog_snapshot(
        revision="catalog-rev",
        *,
        project_id="__org__",
        state="ready",
        total_count=2,
    ):
        return SimpleNamespace(
            revision=revision,
            state=state,
            total_count=total_count,
            presentation={"metadata": {"project_ids": ["P1", "P2"]}},
            scope=SimpleNamespace(
                view_key="project_info",
                project_id=project_id,
                project_ids=(),
            ),
        )

    @staticmethod
    def _catalog_rows():
        first = GridRow(row_id="P1", record_id=-1, level=0)
        first.raw_cells.update(
            {
                "project_uid": "P1",
                "project_info_project_id": "BUSINESS-101",
                "project_info_project_name": "Project One",
                "project_info_project_type": "SFH",
                "project_info_cost_owner": "Owner A",
            }
        )
        second = GridRow(row_id="P2", record_id=-1, level=0)
        second.raw_cells.update(
            {
                "project_uid": "P2",
                "project_info_project_id": "BUSINESS-202",
                "project_info_project_name": "Project Two",
                "project_info_project_type": "ADU",
                "project_info_cost_owner": "Owner B",
            }
        )
        return [first, second]

    def test_dynamic_branch_uses_verified_cloud_catalog(self):
        stub = _CloudNavStub()
        snapshot = self._catalog_snapshot("rev-1")
        stub._nav_accept_cloud_catalog(self._catalog_rows(), snapshot)

        stub._nav_on_dynamic_branch("project_type")

        self.assertEqual(
            stub._v2_sidebar.items["project_type"],
            [("ADU", "ADU"), ("SFH", "SFH")],
        )
        self.assertNotIn(("toolbar", "view.project_info"), stub.calls)

    def test_missing_catalog_loads_directory_without_replacing_current_scope(self):
        stub = _CloudNavStub()
        stub._v2_cloud_project_id = "current-project"
        stub._v2_cloud_selected_project_ids = ("current-project",)

        stub._nav_on_dynamic_branch("cost_owner")

        self.assertIn(("project_catalog",), stub.calls)
        self.assertNotIn(("toolbar", "view.project_info"), stub.calls)
        self.assertEqual(stub._nav_pending_dynamic_branch, "cost_owner")
        self.assertEqual(stub._v2_cloud_project_id, "current-project")
        self.assertEqual(
            stub._v2_cloud_selected_project_ids,
            ("current-project",),
        )
        snapshot = self._catalog_snapshot("rev-2")
        stub._nav_accept_cloud_catalog(self._catalog_rows(), snapshot)
        stub._nav_complete_pending_dynamic_branch()
        self.assertEqual(
            stub._v2_sidebar.items["cost_owner"],
            [("Owner A", "Owner A"), ("Owner B", "Owner B")],
        )

    def test_cloud_scope_resolves_from_catalog_and_never_local_service(self):
        stub = _CloudNavStub()
        snapshot = self._catalog_snapshot("rev-3")
        stub._nav_accept_cloud_catalog(self._catalog_rows(), snapshot)

        self.assertEqual(
            stub._nav_resolve_project_ids(Scope("project_type", "SFH")),
            {"P1"},
        )
        self.assertEqual(
            stub._nav_resolve_project_ids(Scope("cost_owner", "Owner B")),
            {"P2"},
        )
        self.assertEqual(stub._nav_project_names()["P1"], "Project One")

    def test_cloud_project_names_never_fall_back_to_project_number(self):
        stub = _CloudNavStub()
        stub._nav_cloud_project_catalog_revision = "verified-directory"
        stub._v2_cloud_project_owner_context = (None, None, None)
        stub._nav_cloud_project_catalog = {
            "S0062": {"project_name": ""},
            "P1": {"project_name": "Project One"},
        }

        self.assertEqual(stub._nav_project_names(), {"P1": "Project One"})

    def test_cloud_catalog_preserves_missing_project_name_instead_of_using_number(self):
        stub = _CloudNavStub()
        snapshot = self._catalog_snapshot("rev-missing-name")
        rows = self._catalog_rows()
        rows[0].raw_cells["project_info_project_name"] = ""

        stub._nav_accept_cloud_catalog(rows, snapshot)

        self.assertEqual(stub._nav_cloud_project_catalog["P1"]["project_name"], "")
        self.assertNotIn("P1", stub._nav_project_names())

    def test_project_scoped_project_info_never_replaces_organization_catalog(self):
        stub = _CloudNavStub()
        org_snapshot = self._catalog_snapshot("org-rev")
        stub._nav_accept_cloud_catalog(self._catalog_rows(), org_snapshot)
        original = dict(stub._nav_cloud_project_catalog)

        project_rows = self._catalog_rows()[:1]
        project_rows[0].raw_cells["project_info_project_name"] = "Wrong partial catalog"
        stub._nav_accept_cloud_catalog(
            project_rows,
            self._catalog_snapshot("project-rev", project_id="P1"),
        )

        self.assertEqual(stub._nav_cloud_project_catalog, original)
        self.assertEqual(stub._nav_cloud_project_catalog_revision, "org-rev")

    def test_incomplete_project_info_never_replaces_complete_catalog(self):
        stub = _CloudNavStub()
        stub._nav_accept_cloud_catalog(
            self._catalog_rows(),
            self._catalog_snapshot("complete-rev"),
        )
        original = dict(stub._nav_cloud_project_catalog)
        incomplete_rows = self._catalog_rows()[:1]
        incomplete_rows[0].raw_cells["project_info_project_name"] = "Partial"

        stub._nav_accept_cloud_catalog(
            incomplete_rows,
            self._catalog_snapshot(
                "incomplete-rev",
                state="incomplete",
                total_count=2,
            ),
        )

        self.assertEqual(stub._nav_cloud_project_catalog, original)
        self.assertEqual(stub._nav_cloud_project_catalog_revision, "complete-rev")

    def test_project_scope_header_uses_selected_authoritative_name_not_project_number(self):
        stub = _CloudNavStub()
        scope = Scope("project_id", "S0062")
        stub._nav_scope = scope
        stub._nav_pending_scope = scope
        stub._nav_narrow_label = "1049 Woodland AVE Menlo Park CA 95025"
        stub._v2_content_title = _HeaderLabel()
        stub._v2_content_subtitle = _HeaderLabel()

        stub._nav_update_header("cost_code")

        self.assertIn("1049 Woodland AVE Menlo Park CA 95025", stub._v2_content_subtitle.value)
        self.assertNotIn("S0062", stub._v2_content_subtitle.value)

    def test_cloud_scoped_view_uses_cloud_scope_without_local_filters(self):
        stub = _CloudNavStub()
        snapshot = self._catalog_snapshot("rev-4")
        stub._nav_accept_cloud_catalog(self._catalog_rows(), snapshot)

        stub._nav_apply_scoped(Scope("project_id", "P2"), "flow")

        self.assertEqual(stub._v2_cloud_project_id, "P2")
        self.assertIn(("toolbar", "view.flow"), stub.calls)
        self.assertNotIn("set_confirmed_names", [call[0] for call in stub.calls])
        self.assertNotIn("apply_filters", [call[0] for call in stub.calls])

    def test_cloud_scoped_metrics_keeps_global_contract(self):
        stub = _CloudNavStub()
        snapshot = self._catalog_snapshot("rev-4")
        stub._nav_accept_cloud_catalog(self._catalog_rows(), snapshot)

        stub._nav_apply_scoped(Scope("project_id", "P2"), "metrics")

        self.assertEqual(stub._v2_cloud_project_id, "__org__")
        self.assertEqual(stub._v2_cloud_selected_project_ids, ())
        self.assertIn(("toolbar", "view.metrics"), stub.calls)

    def test_unknown_cloud_project_scope_fails_closed_without_loading_org_data(self):
        stub = _CloudNavStub()

        stub._nav_apply_scoped(Scope("project_id", "UNKNOWN"), "supplier")

        self.assertEqual(stub._v2_cloud_project_id, "__org__")
        self.assertNotIn(("toolbar", "view.supplier"), stub.calls)
        self.assertFalse(any(call[0] == "scope_error" for call in stub.calls))

    def test_transient_catalog_failure_preserves_current_project_and_rows(self):
        stub = _CloudNavStub()
        prior = Scope("project_id", "P1")
        stub._nav_scope = prior
        stub._v2_cloud_project_id = "P1"
        stub._v2_cloud_selected_project_ids = ("P1",)
        stub.lbl_table_hint = _HeaderLabel()

        stub._nav_apply_scoped(Scope("project_id", "P2"), "supplier")

        self.assertIs(stub._nav_scope, prior)
        self.assertEqual(stub._v2_cloud_project_id, "P1")
        self.assertEqual(stub._v2_cloud_selected_project_ids, ("P1",))
        self.assertNotIn(("toolbar", "view.supplier"), stub.calls)
        self.assertTrue(stub.lbl_table_hint.value)
        self.assertIn("#b3261e", stub.lbl_table_hint.style)

    def test_invalid_scope_type_preserves_current_project(self):
        stub = _CloudNavStub()
        stub._nav_cloud_project_catalog_revision = "catalog-rev"
        stub._nav_cloud_project_catalog = {
            "P1": {"project_name": "Project One"}
        }
        prior = Scope("project_id", "P1")
        stub._nav_scope = prior
        stub._v2_cloud_project_id = "P1"
        stub._v2_cloud_selected_project_ids = ("P1",)
        stub.lbl_table_hint = _HeaderLabel()

        stub._nav_apply_scoped(Scope("unknown_scope", "P2"), "supplier")

        self.assertIs(stub._nav_scope, prior)
        self.assertEqual(stub._v2_cloud_project_id, "P1")
        self.assertEqual(stub._v2_cloud_selected_project_ids, ("P1",))
        self.assertNotIn(("toolbar", "view.supplier"), stub.calls)

    def test_verified_empty_cloud_catalog_is_a_neutral_empty_result(self):
        stub = _CloudNavStub()
        stub._nav_cloud_project_catalog_revision = "catalog-empty-rev"
        stub._nav_cloud_project_catalog = {}

        stub._nav_apply_scoped(Scope("project_id", "P1"), "supplier")

        self.assertEqual(stub._v2_cloud_project_id, "")
        self.assertNotIn(("toolbar", "view.supplier"), stub.calls)
        self.assertIn(("retire_authoritative_view",), stub.calls)
        self.assertEqual(stub.calls[-1][0], "scope_error")
        self.assertEqual(stub.calls[-1][-1], "empty")

    def test_verified_empty_dynamic_catalog_does_not_redownload_on_local_click(self):
        stub = _CloudNavStub()
        stub._nav_cloud_project_catalog_revision = "catalog-empty-rev"
        stub._nav_cloud_project_catalog = {}
        stub.lbl_table_hint = _HeaderLabel()

        stub._nav_on_dynamic_branch("project_type")

        self.assertNotIn(("project_catalog",), stub.calls)
        self.assertNotIn(("toolbar", "view.project_info"), stub.calls)
        self.assertTrue(stub.lbl_table_hint.value)
        self.assertIn("#107c41", stub.lbl_table_hint.style)

    def test_zero_match_in_verified_catalog_is_not_reported_as_catalog_failure(self):
        stub = _CloudNavStub()
        stub._nav_cloud_project_catalog_revision = "catalog-rev"
        stub._nav_cloud_project_catalog = {
            "P1": {
                "project_name": "Project One",
                "project_type": "SFH",
                "cost_owner": "Owner A",
            }
        }

        stub._nav_apply_scoped(Scope("project_id", "UNKNOWN"), "supplier")

        self.assertEqual(stub.calls[-1][-1], "empty")

    def test_session_loss_is_not_overwritten_by_a_scope_message(self):
        stub = _CloudNavStub()
        prior = Scope("project_id", "P1")
        stub._nav_scope = prior
        stub._v2_cloud_project_id = "P1"
        stub._v2_cloud_selected_project_ids = ("P1",)
        stub._v2_cloud_session_loss_applied = True

        stub._nav_apply_scoped(Scope("project_id", "P2"), "supplier")

        self.assertFalse(any(call[0] == "scope_error" for call in stub.calls))
        self.assertIs(stub._nav_scope, prior)
        self.assertEqual(stub._v2_cloud_project_id, "P1")
        self.assertEqual(stub._v2_cloud_selected_project_ids, ("P1",))

    def test_verified_cloud_rows_are_not_filtered_again_by_legacy_scope(self):
        stub = _CloudNavStub()
        stub._nav_scope = Scope("project_type", "Unknown")
        row = GridRow(row_id="P1", record_id=-1, level=0)
        row.raw_cells["project_id"] = "P1"

        self.assertEqual(
            stub._nav_filter_cloud_authoritative_rows([row], _Mode("flow")),
            [row],
        )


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

    def test_empty_scope_fails_closed_instead_of_showing_the_whole_database(self):
        """范围解析为已验证空集时显式空态，不能把全库误当当前项目。"""
        stub = _NavStub(scope_ids=set(), names={})
        stub._nav_scope = Scope("project_type", "未知")
        rows = [_pinfo_row("P1"), _pinfo_row("P2")]
        out = stub._nav_filter_master_rows(rows, "project_info")
        self.assertEqual(out, [])


class NavClearScopeTest(unittest.TestCase):
    def test_clear_sets_filtered_ids_none(self):
        """全局清范围 → filtered_ids=None(全公司供应商/工人名单不残留上一个范围)。"""
        stub = _NavStub()
        stub._v2_filtered_ids = {"old", "scope", "ids"}
        stub._nav_clear_scope_filter()
        self.assertIsNone(stub._v2_filtered_ids)
        self.assertIn(("clear",), stub.calls)  # 项目筛选控件被清
        self.assertEqual(stub._v2_summary_display_filter["project_types"], set())


# --------------------------------------------------------------------------
# 端到端: 真 MainWindow(loaded_window 含合成数据), 验证级联范围真正缩了流程视角记录,
# 而不只是改了筛选状态(Phase4 缺口 → Phase5a 修复的根因)。
# --------------------------------------------------------------------------


# 合成数据(conftest)的三个项目地址 = 项目身份(项目名称是唯一索引)。project_id 范围
# 直接按地址解析(无需 profile), set_confirmed_names 按地址匹配记录。
_E2E_ADDR = "100 Main St"  # 该地址下有 2 条记录(REQ-001 + PAY-001)


def test_scoped_flow_narrows_filtered_ids_e2e(loaded_window):
    w = loaded_window
    all_ids = {r.record_id for r in w._costflow_records}
    assert len(all_ids) >= 3  # 合成数据共 5 条、跨 3 个项目

    # 全局基线: 流程视角不缩范围。
    w._nav_apply(None, "flow")
    # 下钻到单个项目。
    w._nav_apply_scoped(Scope("project_id", _E2E_ADDR), "flow")
    scoped = w._v2_filtered_ids
    # ★关键: Phase4 这里仍是 None/陈旧(范围没生效); Phase5a 后必是「重算出的集合」。
    assert scoped is not None
    assert isinstance(scoped, set)
    assert scoped.issubset(all_ids)
    # 真的缩了(该项目记录数 < 全量)。
    assert 0 < len(scoped) < len(all_ids)


def test_metrics_stays_global_after_scoped_flow_e2e(loaded_window):
    """先下钻流程缩了范围, 再点指标分析 → filtered_ids 必回到 None(指标永远全局)。"""
    w = loaded_window
    w._nav_apply_scoped(Scope("project_id", _E2E_ADDR), "flow")  # 缩范围
    w._nav_apply_scoped(Scope("project_id", _E2E_ADDR), "metrics")  # 指标: 应清范围
    assert w._v2_filtered_ids is None


def test_global_supplier_clears_stale_scope_e2e(loaded_window):
    """下钻流程缩范围后, 点全局「供应商名单」(全公司) → filtered_ids 必清成 None。"""
    w = loaded_window
    w._nav_apply_scoped(Scope("project_id", _E2E_ADDR), "flow")  # 缩范围
    w._nav_apply(None, "supplier")  # 全局供应商名单(项目信息展开项)
    assert w._v2_filtered_ids is None


# --------------------------------------------------------------------------
# 端到端: 项目预算工作簿按级联范围只显范围内项目标签(Phase5b)。
# --------------------------------------------------------------------------


def _seed_budget_tab(db, pid):
    from costflow.db import ProjectBudgetVersionDAO

    ProjectBudgetVersionDAO(db).add_version(
        "local",
        pid,
        {
            "version_id": f"v-{pid}",
            "imported_at": "100",
            "imported_by": "t",
            "budget_amount": 1000.0,
            "source_file_name": "b.xlsx",
            "source_sheet_name": "A",
            "header_row_number": 1,
            "summary_row_index": 1,
            "original_columns": ["Cost Code", "Amount"],
            "snapshot": {
                "values": [["Cost Code", "Amount"], ["04-42-0010", "1000"]],
                "styles": {},
                "merges": [],
                "col_widths": [12.0, 12.0],
                "freeze_row": 1,
                "freeze_col": 0,
                "outline": [0, 0],
                "n_rows": 2,
                "n_cols": 2,
            },
            "column_label_map": {"0": "cost_code", "1": "budget"},
            "recognized": {},
        },
    )


def test_budget_workbook_scope_filters_tabs(qapp, tmp_path):
    from costflow.db import Database
    from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

    db = Database(str(tmp_path / "b.db"))
    try:
        _seed_budget_tab(db, "PID_A")
        _seed_budget_tab(db, "PID_B")

        class _Win:
            _costflow_db = db
            _costflow_cost_codes = None

        wb = ProjectBudgetWorkbookWidget(window=_Win())
        # 全局: 汇总表 + 两个项目标签 = 3; 汇总标签与「汇总」按钮均可见。
        wb.set_project_scope(None)
        wb.reload()
        assert wb.tabs.count() == 3
        assert wb.tabs.isTabVisible(0) is True
        assert wb.btn_summary.isHidden() is False
        # 范围只含 PID_A: 汇总表 + 1 个项目标签 = 2; D1: 汇总标签隐藏 + 「汇总」按钮一并隐藏。
        wb.set_project_scope({"PID_A"})
        wb.reload()
        assert wb.tabs.count() == 2
        assert wb.tabs.isTabVisible(0) is False
        assert wb.btn_summary.isHidden() is True
        # D1 防御: 单项目下「汇总」按钮被触发也不得跳到隐藏的汇总页(否则停在空白页)。
        wb.tabs.setCurrentIndex(1)
        wb._go_summary()
        assert wb.tabs.currentIndex() == 1
        # 已验证空范围不得被解释为全局，两个项目标签都必须消失。
        wb.set_project_scope(set())
        wb.reload()
        assert wb._scope_pids == set()
        assert wb.tabs.count() == 1
        # 切回全局: 汇总标签 + 按钮恢复, 「汇总」可正常跳转。
        wb.set_project_scope(None)
        wb.reload()
        assert wb.tabs.isTabVisible(0) is True
        assert wb.btn_summary.isHidden() is False
        wb._go_summary()
        assert wb.tabs.currentIndex() == 0
        wb.deleteLater()
    finally:
        db.close()


def test_budget_refresh_preserves_verified_empty_project_scope():
    from costflow.app.controllers.grid_controller import GridMixin
    from costflow.views.grid_columns import ViewMode

    class _Workbook:
        def __init__(self):
            self.scopes = []

        def set_project_scope(self, scope):
            self.scopes.append(scope)

        def reload(self):
            return None

    class _Stack:
        def setCurrentWidget(self, _widget):
            return None

    class _Window(GridMixin):
        _v2_dyn_grid = object()
        _v2_metric_strip = None
        _v2_view_mode = ViewMode.PROJECT_BUDGET
        _v2_center_stack = _Stack()
        _v2_budget_workbook = _Workbook()
        _nav_scope = object()

        def _v2_cloud_authority_active(self):
            return False

        def _v2_uses_cloud_analysis_projection(self):
            return False

        def _v2_uses_cloud_flow_projection(self):
            return False

        def _nav_resolve_project_ids(self, _scope):
            return set()

    window = _Window()
    window._v2_refresh_grid()

    assert window._v2_budget_workbook.scopes == [set()]


# --------------------------------------------------------------------------
# #6: 级联各层级范围匹配 —— 第二层级(汇总)= 类型/经办人范围; 末端(项目)= project_id 范围。
# --------------------------------------------------------------------------


class NavCascadeLevelTest(unittest.TestCase):
    def _stub(self):
        s = _NavStub()
        s._narrow_calls = []
        s._nav_open_narrow_menu = lambda scope, label: s._narrow_calls.append((scope, label))
        return s

    def test_summary_uses_project_type_branch(self):
        s = self._stub()
        s._nav_branch = ("project_type", "ADU")
        s._nav_secondary_summary()
        scope, label = s._narrow_calls[-1]
        self.assertEqual(scope.scope_type, "project_type")
        self.assertEqual(scope.keys(), ("ADU",))
        self.assertEqual(label, "ADU")

    def test_summary_uses_cost_owner_branch(self):
        s = self._stub()
        s._nav_branch = ("cost_owner", "汤怀鑫")
        s._nav_secondary_summary()
        scope, _ = s._narrow_calls[-1]
        self.assertEqual(scope.scope_type, "cost_owner")
        self.assertEqual(scope.keys(), ("汤怀鑫",))

    def test_project_row_uses_project_id_scope(self):
        s = self._stub()
        s._names = {"P1": "甲项目"}
        s._nav_secondary_project("P1")
        scope, label = s._narrow_calls[-1]
        self.assertEqual(scope.scope_type, "project_id")
        self.assertEqual(scope.keys(), ("P1",))
        self.assertEqual(label, "甲项目")


# --------------------------------------------------------------------------
# #1: 选末端视角 → 自动收起 + 记住级联; 再展开 → 恢复级联高亮; 切全局 → 忘记。
# --------------------------------------------------------------------------


class _FakeSidebar:
    def __init__(self):
        self._collapsed = False

    def is_collapsed(self):
        return self._collapsed

    def set_collapsed(self, c):
        self._collapsed = c


class _FakeSec:
    def __init__(self):
        self._projects = [("P1", "甲")]
        self._active = "__summary__"
        self.shown = True
        self.active_key = None

    def show_scope(self, st, sk, projects):
        self._st = (st, sk)
        self._projects = list(projects)

    def set_active_key(self, k):
        self.active_key = k

    def show(self):
        self.shown = True

    def raise_(self):
        pass

    def hide(self):
        self.shown = False

    def isHidden(self):
        return not self.shown


class _FakeNarrow:
    def __init__(self):
        self.label = ""
        self.active = None
        self.shown = True

    def set_scope_label(self, t, *, template_key=None):
        self.label = t
        self.template_key = template_key

    def set_active_view(self, vm, sm):
        self.active = (vm, sm)

    def show(self):
        self.shown = True

    def raise_(self):
        pass

    def hide(self):
        self.shown = False

    def isHidden(self):
        return not self.shown


class NavCascadeRestoreTest(unittest.TestCase):
    def _stub(self):
        s = _NavStub(scope_ids={"P1"}, names={"P1": "甲"})
        s._nav_branch = ("project_type", "ADU")
        s._nav_narrow_label = "ADU"
        s._nav_narrow_label_template_key = "navigation.scope_summary"
        sec, nm, sb = _FakeSec(), _FakeNarrow(), _FakeSidebar()
        s._v2_second_sidebar = sec
        s._v2_narrow_menu = nm
        s._nav_ensure_secondary = lambda: sec
        s._nav_ensure_narrow = lambda: nm
        s._nav_position_overlays = lambda: None
        s._v2_primary_sidebar = sb
        s._nav_pending_scope = Scope("project_type", "ADU")
        return s, sec, nm, sb

    def test_choose_view_remembers_and_collapses(self):
        s, sec, nm, sb = self._stub()
        s._nav_narrow_view_chosen("flow", "")
        self.assertTrue(sb.is_collapsed())  # 自动收起第一侧边栏
        self.assertIsNotNone(s._nav_active_cascade)  # 记住级联
        self.assertTrue(sec.isHidden())  # 浮层收起
        self.assertEqual(s._nav_active_cascade["view_mode"], "flow")

    def test_expand_restores_cascade_highlight(self):
        s, sec, nm, sb = self._stub()
        s._nav_narrow_view_chosen("payment", "")
        s._nav_on_sidebar_collapsed(False)  # 模拟展开第一侧边栏
        self.assertTrue(sec.shown)  # 第二侧栏恢复
        self.assertTrue(nm.shown)  # 窄菜单恢复
        self.assertEqual(nm.active, ("payment", ""))  # 高亮上次视角
        self.assertEqual(sec.active_key, "__summary__")  # 高亮上次汇总/项目行

    def test_global_nav_forgets_cascade(self):
        s, sec, nm, sb = self._stub()
        s._nav_narrow_view_chosen("flow", "")
        s._nav_apply(None, "project_info")  # 点全局项目信息 → 忘记
        s._nav_on_sidebar_collapsed(False)  # 展开不应恢复
        self.assertIsNone(s._nav_active_cascade)

    def test_collapse_narrow_hides_only_narrow(self):
        # «(窄菜单): 只关窄菜单, 第二侧栏保留(owner: 第二/三栏要能各自缩回)。
        s, sec, nm, sb = self._stub()
        s._nav_collapse_narrow()
        self.assertFalse(nm.shown)
        self.assertTrue(sec.shown)

    def test_collapse_secondary_closes_all_and_forgets(self):
        # «(第二侧栏): 关整条级联 + 忘记末端(展开不再恢复)。
        s, sec, nm, sb = self._stub()
        s._nav_active_cascade = {"branch": ("project_type", "ADU")}
        s._nav_collapse_secondary()
        self.assertFalse(sec.shown)
        self.assertFalse(nm.shown)
        self.assertIsNone(s._nav_active_cascade)


if __name__ == "__main__":
    unittest.main()
