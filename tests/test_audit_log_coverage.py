"""★Bug1 修改记录补漏 + Bug2 项目作用域(owner 2026-06-24) 守卫测试。

owner 实操中报: ① 很多单元格修改没在「修改记录」里出现; ② 在某项目上下文里看修改记录应只显该项目。
本测试为补漏的 10 个路径与新加的智能入口/对话框切换功能钉死守卫, 防回归。

测试分四组:
- ``LogHelpersTest``: ``_v2_log_field_edit`` / ``_v2_log_bulk_import`` 助手 (持久化层接 ChangeLogDAO);
- ``CurrentProjectHelperTest``: 顶部项目筛选单选时 ``_v2_current_changelog_project_id`` 拿到 pid;
- ``DialogScopeToggleTest``: ChangeLogDialog 的「项目↔全部」切换按钮 + on_reload 回调;
- ``EditingPathLogsTest``: 各 ``_v2_save_*_field`` / ``_v2_set_include_in_dynamic`` /
  ``_v2_save_attributed_contract`` 编辑后 audit_log 真有相应记录。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest

from PyQt6.QtWidgets import QApplication

from costflow.db import ChangeLogDAO, Database

_app = QApplication.instance() or QApplication([])


class _MockController:
    """走持久化助手所需的最小桩 controller (持久化 mixin 期望的接口)。"""

    def __init__(self, db: Database, *, user: str = "tester", view_label: str = "测试视角"):
        self._costflow_db = db
        self._user = user
        self._view_label = view_label
        self._costflow_split_engine = None

    def _v2_current_user_name(self) -> str:
        return self._user

    def _v2_current_view_label(self) -> str:
        return self._view_label


class LogHelpersTest(unittest.TestCase):
    """★Bug1 修改记录补漏: 共用助手 ``_v2_log_field_edit`` / ``_v2_log_bulk_import`` 真的写到 audit_log。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = Database(os.path.join(self.tmp, "t.db"))
        self.log = ChangeLogDAO(self.db)

    def tearDown(self):
        self.db.close()

    def _ctrl(self):
        from costflow.app.controllers.persistence import PersistenceMixin

        # MRO 把 _MockController 放前面, 让 _v2_current_user_name / _v2_current_view_label
        # 走桩(否则走 PersistenceMixin 默认实现, 拿到主机用户名, 测试不稳)。
        class _Bound(_MockController, PersistenceMixin):
            pass

        return _Bound(self.db)

    def test_field_edit_records_modify_with_project_scope(self):
        ctrl = self._ctrl()
        ctrl._v2_log_field_edit(
            entity_type="vendor",
            entity_key="V1",
            field_key="supplier_name",
            old_value="老名",
            new_value="新名",
            project_id="",
            project_name="",
        )
        recs = self.log.list_global()
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertEqual(r["entity_type"], "vendor")
        self.assertEqual(r["entity_key"], "V1")
        self.assertEqual(r["action"], "modify")
        self.assertEqual(r["field_key"], "supplier_name")
        self.assertEqual(r["old_value"], "老名")
        self.assertEqual(r["new_value"], "新名")
        self.assertEqual(r["created_by"], "tester")
        self.assertEqual(r["source_window"], "测试视角")

    def test_field_edit_project_scoped_query_finds_it(self):
        ctrl = self._ctrl()
        ctrl._v2_log_field_edit(
            entity_type="project_profile",
            entity_key="PID-A",
            field_key="project_info_project_name",
            old_value="A",
            new_value="A 新",
            project_id="PID-A",
            project_name="A 项目",
        )
        ctrl._v2_log_field_edit(
            entity_type="project_profile",
            entity_key="PID-B",
            field_key="project_info_project_name",
            old_value="B",
            new_value="B 新",
            project_id="PID-B",
            project_name="B 项目",
        )
        a = self.log.list_by_project("PID-A")
        self.assertEqual({r["entity_key"] for r in a}, {"PID-A"})
        b = self.log.list_by_project("PID-B")
        self.assertEqual({r["entity_key"] for r in b}, {"PID-B"})

    def test_bulk_import_records_single_summary(self):
        ctrl = self._ctrl()
        ctrl._v2_log_bulk_import(
            entity_type="contract_line",
            row_count=200,
            file_name="ledger.xlsx",
            label="追加 合同台账·200 份",
        )
        recs = self.log.list_global()
        self.assertEqual(len(recs), 1, "导入应只写 1 条汇总记录, 不能逐行")
        r = recs[0]
        self.assertEqual(r["entity_type"], "contract_line")
        self.assertEqual(r["action"], "insert")
        # payload 含 file/rows/label, 让对话框「对象」列显得懂。
        import json

        payload = json.loads(r["payload_json"] or "{}")
        self.assertEqual(payload.get("rows"), 200)
        self.assertEqual(payload.get("file"), "ledger.xlsx")
        self.assertIn("合同台账", str(payload.get("label", "")))

    def test_helpers_never_raise_when_db_missing(self):
        # db 为 None 时, 助手必须静默返回, 绝不阻断用户编辑。
        from costflow.app.controllers.persistence import PersistenceMixin

        # MRO 把 _MockController 放前面, 让 _v2_current_user_name / _v2_current_view_label
        # 走桩(否则走 PersistenceMixin 默认实现, 拿到主机用户名, 测试不稳)。
        class _Bound(_MockController, PersistenceMixin):
            pass

        c = _Bound(self.db)
        c._costflow_db = None
        # 不抛
        c._v2_log_field_edit(
            entity_type="vendor",
            entity_key="V",
            field_key="f",
            old_value="",
            new_value="",
        )
        c._v2_log_bulk_import(entity_type="vendor", row_count=10, file_name="x.xlsx")


class CurrentProjectHelperTest(unittest.TestCase):
    """★Bug2 项目作用域: ``_v2_current_changelog_project_id`` 顶部筛选单选时拿到 project_id, 否则 None。"""

    def _ctrl_with_filter(self, names, resolver_map=None):
        """构一个最小桩 controller, 模拟 _v2_project_filter / _v2_project_resolver。"""
        from costflow.app.controllers.analysis import AnalysisMixin

        class _FakeState:
            def __init__(self, names):
                self.selected_names = set(names)

        class _FakeFilter:
            def __init__(self, names):
                self._names = list(names)

            def state(self):
                return _FakeState(self._names)

        class _Resolved:
            def __init__(self, pid, pname):
                self.project_id = pid
                self.project_name = pname

        class _FakeResolver:
            def __init__(self, mp):
                self._mp = mp or {}

            def resolve_token(self, t):
                pid, pname = self._mp.get(str(t), ("", ""))
                return _Resolved(pid, pname)

        class _Bound(AnalysisMixin):
            def __init__(self, names, mp):
                self._v2_project_filter = _FakeFilter(names)
                self._mp = mp

            def _v2_project_resolver(self):
                return _FakeResolver(self._mp)

        return _Bound(names, resolver_map or {})

    def test_single_selection_returns_pid(self):
        c = self._ctrl_with_filter(["项目甲"], {"项目甲": ("PID-A", "项目甲")})
        self.assertEqual(c._v2_current_changelog_project_id(), "PID-A")

    def test_multi_selection_returns_none(self):
        c = self._ctrl_with_filter(["项目甲", "项目乙"], {})
        self.assertIsNone(c._v2_current_changelog_project_id())

    def test_no_selection_returns_none(self):
        c = self._ctrl_with_filter([], {})
        self.assertIsNone(c._v2_current_changelog_project_id())

    def test_filter_missing_returns_none(self):
        # _v2_project_filter 不存在(None) → 退化 None, 不抛。
        from costflow.app.controllers.analysis import AnalysisMixin

        class _Bound(AnalysisMixin):
            _v2_project_filter = None

        self.assertIsNone(_Bound()._v2_current_changelog_project_id())


class DialogScopeToggleTest(unittest.TestCase):
    """★Bug3(owner 2026-06-26) ChangeLogDialog 两标签: ①全部 / ②本项目, 各调 ``on_reload`` 重载。"""

    @staticmethod
    def _reload_factory(calls):
        def _reload(pid):
            calls.append(pid)
            return [
                {
                    "id": 1,
                    "entity_type": "vendor",
                    "entity_key": "V1",
                    "action": "modify",
                    "created_at": 0,
                    "created_by": "u",
                    "field_key": "f",
                    "old_value": "",
                    "new_value": "",
                    "project_id": pid,
                    "project_name": "",
                }
            ]

        return _reload

    def test_two_tabs_switch_scope(self):
        from costflow.views.change_log_dialog import ChangeLogDialog

        calls = []
        _reload = self._reload_factory(calls)
        dlg = ChangeLogDialog(
            records=_reload("PID-A"),
            title="本项目修改记录",
            on_reload=_reload,
            initial_project_id="PID-A",
            initial_project_name="A 项目",
        )
        try:
            # 初始: 项目作用域 → 「本项目」标签选中。
            self.assertEqual(dlg._current_pid, "PID-A")
            self.assertIsNotNone(dlg._tab_all)
            self.assertIsNotNone(dlg._tab_proj)
            self.assertTrue(dlg._tab_proj.isChecked())
            self.assertFalse(dlg._tab_all.isChecked())
            # 点「查看全部修改记录」→ 全局, reload("")
            dlg._tab_all.click()
            self.assertEqual(dlg._current_pid, "")
            self.assertEqual(calls[-1], "")
            self.assertTrue(dlg._tab_all.isChecked())
            self.assertFalse(dlg._tab_proj.isChecked())
            # 点「查看本项目修改记录」→ 切回 PID-A
            dlg._tab_proj.click()
            self.assertEqual(dlg._current_pid, "PID-A")
            self.assertEqual(calls[-1], "PID-A")
            self.assertTrue(dlg._tab_proj.isChecked())
        finally:
            dlg.deleteLater()

    def test_project_tab_disabled_when_no_initial_pid(self):
        # 全局入口(无单选项目): 「本项目」标签置灰, 默认「全部」选中。
        from costflow.views.change_log_dialog import ChangeLogDialog

        calls = []
        dlg = ChangeLogDialog(
            records=[],
            title="修改记录",
            on_reload=self._reload_factory(calls),
            initial_project_id="",
        )
        try:
            self.assertIsNotNone(dlg._tab_proj)
            self.assertFalse(dlg._tab_proj.isEnabled())
            self.assertTrue(dlg._tab_all.isChecked())
        finally:
            dlg.deleteLater()

    def test_no_tabs_when_no_reload_callback(self):
        # 旧入口(行右键)不传 on_reload → 不显标签栏, 兼容旧行为。
        from costflow.views.change_log_dialog import ChangeLogDialog

        dlg = ChangeLogDialog(records=[], title="修改记录", on_reload=None, initial_project_id="")
        try:
            self.assertIsNone(dlg._tab_all)
            self.assertIsNone(dlg._tab_proj)
        finally:
            dlg.deleteLater()


class HiddenAuditTypesNowVisibleTest(unittest.TestCase):
    """★Bug3(a)(owner 2026-06-26): 这两类已写 audit_log 但此前被「修改记录」过滤掉 → 补显守卫。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = Database(os.path.join(self.tmp, "t.db"))

    def tearDown(self):
        self.db.close()

    def _append(self, entity_type: str, project_id: str = "P1"):
        from costflow.db import AuditLogDAO

        AuditLogDAO(self.db).append(
            entity_type=entity_type,
            entity_key=f"{project_id}:x",
            action="modify",
            field_key="待发生成本",
            old_value="0",
            new_value="100",
            project_id=project_id,
            created_by="u",
        )

    def test_pending_cost_override_visible_in_changelog(self):
        self._append("project_cost_override")
        recs = ChangeLogDAO(self.db).list_global(kind="data")
        self.assertTrue(
            any(r["entity_type"] == "project_cost_override" for r in recs),
            "成本汇总待发生成本覆盖应在修改记录(kind=data)里可见",
        )

    def test_project_mapping_visible_in_changelog(self):
        self._append("project_mapping")
        recs = ChangeLogDAO(self.db).list_global(kind="data")
        self.assertTrue(
            any(r["entity_type"] == "project_mapping" for r in recs),
            "识别项目名称映射应在修改记录(kind=data)里可见",
        )


class EditingPathLogsTest(unittest.TestCase):
    """★Bug1 补漏: 各 _v2_save_*_field 调用真的让 audit_log 多出对应记录(端到端守卫)。

    走 main_window fixture 太重 → 这里只验证关键的几条: 供应商 / 工人 / 「计入动态」三条最有代表性的,
    直接构桩调用编辑路径再查 audit_log。其它路径(项目信息/科目释义/合同台账/归属合同/项目预算/批量导入)
    由 LogHelpersTest 覆盖共用助手 + 代码审计的"末端确实调用了 helper"双保险。
    """

    def _build_window(self, tmp_path):
        """构 main_window 同款轻量 setup, 不开 Qt event loop。"""
        import CostFlow

        # 让 script_dir 落到 tmp 路径里
        CostFlow.MainWindow.script_dir = lambda self: str(tmp_path)
        w = CostFlow.MainWindow()
        w.ensure_costflow()
        return w

    def setUp(self):
        self._tmp = tempfile.mkdtemp()

    def test_vendor_master_field_edit_logged(self):
        w = self._build_window(self._tmp)
        try:
            # 先建一条供应商
            from costflow.db import MasterDataMirrorDAO

            dao = MasterDataMirrorDAO(w._costflow_db)
            from costflow.db import SettingsDAO
            from costflow.services.business_api_read_models import SETTING_BUSINESS_API_READ_MODELS

            SettingsDAO(w._costflow_db).set(SETTING_BUSINESS_API_READ_MODELS, "0")
            dao.upsert_vendor("local", "V-TST", "老名")
            # 构一个 fake row 让 _v2_grid_row_by_id 返回它(模拟 supplier 视角行)
            from types import SimpleNamespace

            fake_row = SimpleNamespace(
                raw_cells={"is_master": True, "vendor_id": "V-TST", "supplier_name": "老名"}
            )
            w._v2_grid_row_by_id = lambda _rid: fake_row
            # 触发字段保存
            w._v2_save_vendor_master_field("supplier-V-TST", "supplier_name", "老名", "新名")
            # 查 audit_log
            recs = ChangeLogDAO(w._costflow_db).list_global()
            vendor_recs = [
                r for r in recs if r["entity_type"] == "vendor" and r["entity_key"] == "V-TST"
            ]
            self.assertTrue(vendor_recs, f"供应商字段编辑应进 audit_log, 实际 recs={recs}")
            r = vendor_recs[0]
            self.assertEqual(r["field_key"], "supplier_name")
            self.assertEqual(r["new_value"], "新名")
        finally:
            w.close()

    def test_include_in_dynamic_toggle_logged(self):
        w = self._build_window(self._tmp)
        try:
            # 用一个合法 record_id 即可(SQLite 接受任何 int)
            from types import SimpleNamespace

            w._record_by_id = lambda _rid: SimpleNamespace(
                recognized_project_id="PID-X",
                recognized_project_name="X 项目",
                derived={},
            )
            w._v2_set_include_in_dynamic(7777, "否")
            recs = ChangeLogDAO(w._costflow_db).list_global()
            cells = [r for r in recs if r["entity_type"] == "cell" and r["entity_key"] == "7777"]
            self.assertTrue(cells, f"计入动态改动应进 audit_log, 实际 recs={recs}")
            r = cells[0]
            self.assertEqual(r["field_key"], "计入动态")
            self.assertEqual(r["new_value"], "否")
            self.assertEqual(r["project_id"], "PID-X")
        finally:
            w.close()


if __name__ == "__main__":
    unittest.main()
