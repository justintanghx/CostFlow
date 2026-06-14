"""条23 Step2b: 拆分行(流程明细, 唯一硬删数据)删除前快照 + 恢复 —— 引擎层纯单测。

守住数据完整性核心(不依赖窗口/cache):
- snapshot_subtree 抓「该行 + 全部后代」;
- delete_row 后这些行从引擎消失;
- restore_rows 把它们装回引擎, **强制 is_user_modified=True**(下次重拆 update_for_records
  安全阀只删 is_user_modified=0, 故恢复行不会被再删——这是「恢复后存活」的关键不变量);
- 存活兄弟不丢、顺序按 sort_order 还原、重复恢复幂等。
"""

from __future__ import annotations

import unittest

from costflow.split_engine import SplitEngine, SplitRow


def _engine_with_rows(rows):
    eng = SplitEngine(None, None)
    by_rid = {}
    for r in rows:
        by_rid.setdefault(r.record_id, []).append(r)
    for rid, rs in by_rid.items():
        eng._install(rid, rs)
    return eng


class SplitRowRestoreTest(unittest.TestCase):
    def _rows(self):
        return [
            SplitRow(
                row_id="L1",
                record_id=1,
                parent_row_id=None,
                level=1,
                sort_order=1,
                split_amount=100.0,
            ),
            SplitRow(
                row_id="L2a",
                record_id=1,
                parent_row_id="L1",
                level=2,
                sort_order=2,
                split_amount=60.0,
                project_name="P",
                recognized_project_id="S1",
            ),
            SplitRow(
                row_id="L2b",
                record_id=1,
                parent_row_id="L1",
                level=2,
                sort_order=3,
                split_amount=40.0,
                project_name="Q",
            ),
        ]

    def test_snapshot_leaf_then_delete_then_restore(self):
        eng = _engine_with_rows(self._rows())
        snap = eng.snapshot_subtree("L2a")
        self.assertEqual([d["row_id"] for d in snap], ["L2a"])
        self.assertEqual(snap[0]["recognized_project_id"], "S1")  # 快照带识别项目
        eng.delete_row("L2a")
        self.assertNotIn("L2a", eng.all_rows)
        affected = eng.restore_rows(snap)
        self.assertEqual(affected, [1])
        self.assertIn("L2a", eng.all_rows)
        self.assertTrue(eng.all_rows["L2a"].is_user_modified)  # 防重拆再删的关键不变量
        # 存活兄弟未丢, 顺序按 sort_order 还原。
        self.assertEqual([r.row_id for r in eng.rows_by_record[1]], ["L1", "L2a", "L2b"])

    def test_snapshot_includes_descendants(self):
        rows = [
            SplitRow(row_id="A", record_id=2, parent_row_id=None, level=1, sort_order=1),
            SplitRow(row_id="B", record_id=2, parent_row_id="A", level=2, sort_order=2),
            SplitRow(row_id="C", record_id=2, parent_row_id="B", level=3, sort_order=3),
            SplitRow(row_id="D", record_id=2, parent_row_id="A", level=2, sort_order=4),
        ]
        eng = _engine_with_rows(rows)
        snap = eng.snapshot_subtree("B")
        self.assertEqual({d["row_id"] for d in snap}, {"B", "C"})  # B + 其子 C
        eng.delete_row("B")
        self.assertNotIn("B", eng.all_rows)
        self.assertNotIn("C", eng.all_rows)
        self.assertIn("D", eng.all_rows)  # 兄弟 D 不受影响
        eng.restore_rows(snap)
        self.assertIn("B", eng.all_rows)
        self.assertIn("C", eng.all_rows)
        self.assertTrue(eng.all_rows["C"].is_user_modified)

    def test_restore_is_idempotent(self):
        eng = _engine_with_rows(self._rows())
        snap = eng.snapshot_subtree("L2a")
        eng.delete_row("L2a")
        eng.restore_rows(snap)
        # 再次恢复同一快照不应重复插入(已存在 row_id 跳过)。
        eng.restore_rows(snap)
        self.assertEqual(sum(1 for r in eng.rows_by_record[1] if r.row_id == "L2a"), 1)

    def test_snapshot_missing_row_is_empty(self):
        eng = _engine_with_rows(self._rows())
        self.assertEqual(eng.snapshot_subtree("nope"), [])
        self.assertEqual(eng.restore_rows([]), [])


if __name__ == "__main__":
    unittest.main()
