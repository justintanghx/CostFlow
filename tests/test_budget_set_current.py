"""预算版本「设为当前执行版」(owner 需求5)。

ProjectBudgetVersionDAO.set_current 把某历史版提升为当前(is_current=1, 其余 0);
下游动态成本视图按 is_current=1 取数, 故自动引用该版。BudgetVersionHistoryDialog
每个非当前版有「设为当前」按钮, 点击经回调落库并刷新。
"""

import os
import tempfile
import unittest

from PyQt6.QtWidgets import QPushButton


class SetCurrentVersionDAOTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        from costflow.db import open_db

        self.db = open_db(self.db_path)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def _add(self, dao, vid, amount):
        dao.add_version(
            "local",
            "S1",
            {
                "version_id": vid,
                "budget_amount": amount,
                "header_row_number": 1,
                "summary_row_index": -1,
                # snapshot 含金额 → 各版内容指纹不同, 不触发"相同内容不另存"去重。
                "snapshot": {"values": [["Cost Code", "预算金额"], ["01-00-0000", str(amount)]]},
                "column_label_map": {"0": "cost_code", "1": "budget"},
                "recognized": {},
            },
        )

    def test_set_current_promotes_history_version(self):
        from costflow.db import ProjectBudgetVersionDAO

        dao = ProjectBudgetVersionDAO(self.db)
        self._add(dao, "v1", 100)
        self._add(dao, "v2", 200)  # add_version 使最新版成为当前
        self.assertEqual(dao.current_for_project("local", "S1")["version_id"], "v2")

        self.assertTrue(dao.set_current("local", "S1", "v1"))
        cur = dao.current_for_project("local", "S1")
        self.assertEqual(cur["version_id"], "v1")
        self.assertEqual(cur["budget_amount"], 100)
        n = self.db.fetchone(
            "SELECT COUNT(*) c FROM cloud_project_budget_versions "
            "WHERE org_id='local' AND project_id='S1' AND is_current=1"
        )["c"]
        self.assertEqual(n, 1)  # 恒只有一个当前版

    def test_set_current_unknown_version_returns_false(self):
        from costflow.db import ProjectBudgetVersionDAO

        dao = ProjectBudgetVersionDAO(self.db)
        self._add(dao, "v1", 100)
        self.assertFalse(dao.set_current("local", "S1", "does-not-exist"))
        self.assertEqual(dao.current_for_project("local", "S1")["version_id"], "v1")


def test_dialog_set_current_button_invokes_callback(qapp):
    from costflow.views.budget_workbook import BudgetVersionHistoryDialog

    versions = [
        {
            "version_id": "v2",
            "is_current": True,
            "budget_amount": 200,
            "imported_at": "1",
            "imported_by": "u",
            "source_file_name": "f",
        },
        {
            "version_id": "v1",
            "is_current": False,
            "budget_amount": 100,
            "imported_at": "1",
            "imported_by": "u",
            "source_file_name": "f",
        },
    ]
    calls = []

    def cb(vid):
        calls.append(vid)
        return [
            {
                "version_id": "v2",
                "is_current": False,
                "budget_amount": 200,
                "imported_at": "1",
                "imported_by": "u",
                "source_file_name": "f",
            },
            {
                "version_id": "v1",
                "is_current": True,
                "budget_amount": 100,
                "imported_at": "1",
                "imported_by": "u",
                "source_file_name": "f",
            },
        ]

    dlg = BudgetVersionHistoryDialog(versions, "Proj", on_set_current=cb)
    # row 0 (v2, 当前) → 无按钮(显示"✓ 当前版本"); row 1 (v1) → 有「设为当前」按钮。
    assert dlg.table.cellWidget(0, 5).findChild(QPushButton) is None
    btn = dlg.table.cellWidget(1, 5).findChild(QPushButton)
    assert btn is not None and btn.isEnabled()
    btn.click()
    assert calls == ["v1"]
    # 回调回传后 v1 变当前 → 重绘后 row 1 变成"✓ 当前版本"(无按钮)。
    assert dlg.table.cellWidget(1, 5).findChild(QPushButton) is None
