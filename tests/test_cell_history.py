"""单元格历史右键查看: AdjustmentLogDAO.for_cell + CellHistoryDialog."""

import os
import tempfile
import unittest

from costflow.db import AdjustmentLogDAO, Database


class CellHistoryDaoTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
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

    def test_for_cell_returns_history_oldest_first(self):
        dao = AdjustmentLogDAO(self.db)
        dao.append(
            record_id=7,
            row_id="7-L1",
            column_key="payee",
            original_value="A",
            old_value="A",
            new_value="B",
            user_name="alice",
        )
        dao.append(
            record_id=7,
            row_id="7-L1",
            column_key="payee",
            original_value="A",
            old_value="B",
            new_value="C",
            user_name="bob",
        )
        # a different cell must not leak in
        dao.append(
            record_id=7,
            row_id="7-L1",
            column_key="remark",
            original_value="",
            old_value="",
            new_value="note",
            user_name="alice",
        )
        hist = dao.for_cell(7, "payee")
        self.assertEqual([r["new_value"] for r in hist], ["B", "C"])
        self.assertEqual([r["user_name"] for r in hist], ["alice", "bob"])

    def test_for_cell_empty_when_no_history(self):
        self.assertEqual(AdjustmentLogDAO(self.db).for_cell(99, "payee"), [])


def test_dialog_smoke(qapp):
    from costflow.views.cell_history_dialog import CellHistoryDialog

    history = [
        {
            "adjusted_date": "2026/06/06",
            "user_name": "alice",
            "original_value": "A",
            "new_value": "B",
        },
        {
            "adjusted_date": "2026/06/07",
            "user_name": "bob",
            "original_value": "A",
            "new_value": "C",
        },
    ]
    dlg = CellHistoryDialog(history, column_label="流程收款单位")
    assert dlg.table.rowCount() == 2
    assert dlg.table.item(1, 3).text() == "C"
    # empty history must not crash
    assert CellHistoryDialog([]).table.rowCount() == 0


if __name__ == "__main__":
    unittest.main()
