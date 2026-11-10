"""M9 / R13: 数据源导入「追加报告」——新增条数 + 涉及项目 + 摘要文案。"""

import unittest

from costflow.app.controllers.refresh import format_ingest_summary
from costflow.db import Database, FlowTransactionDAO
from costflow.services.i18n import current_language, set_language


class FormatIngestSummaryTest(unittest.TestCase):
    def setUp(self):
        previous_language = current_language()
        self.addCleanup(set_language, previous_language)
        set_language("zh")

    def test_no_new(self):
        self.assertEqual(
            format_ingest_summary("Speed Lark", 100, 0, []), "Speed Lark：本次共 100 行"
        )

    def test_new_with_projects(self):
        s = format_ingest_summary("Ramp", 120, 3, ["A 项目", "B 项目"])
        self.assertIn("本次共 120 行", s)
        self.assertIn("新增 3 条", s)
        self.assertIn("涉及项目：A 项目、B 项目", s)

    def test_many_projects_truncated(self):
        s = format_ingest_summary("L", 50, 9, [f"P{i}" for i in range(9)])
        self.assertIn("新增 9 条", s)
        self.assertIn("等 9 个项目", s)

    def test_reimport_migration_and_conflicts(self):
        # R1/R2: 迁移数 + 待复核数追加进摘要。
        s = format_ingest_summary("Speed Lark", 100, 0, [], conflicts_logged=3, identity_migrated=2)
        self.assertIn("本次共 100 行", s)
        self.assertIn("自动迁移 2 笔", s)
        self.assertIn("3 笔流程源已变更", s)
        self.assertIn("待复核", s)

    def test_reimport_zero_stays_backward_compatible(self):
        # 0 迁移 / 0 冲突 → 不显示, 文案与旧版完全一致。
        self.assertEqual(
            format_ingest_summary("L", 10, 0, [], conflicts_logged=0, identity_migrated=0),
            "L：本次共 10 行",
        )

    def test_english_templates_preserve_business_values(self):
        set_language("en")
        s = format_ingest_summary(
            "Speed Lark",
            120,
            3,
            ["A 项目", "560 Madrone Ave"],
            conflicts_logged=2,
            identity_migrated=1,
        )
        self.assertIn("Speed Lark: 120 rows in this update", s)
        self.assertIn("3 new records", s)
        self.assertIn("projects: A 项目, 560 Madrone Ave", s)
        self.assertIn("Migrated manual edits for 1 renamed records", s)
        self.assertIn("2 source records changed", s)
        self.assertIn("A 项目", s)


class RecordKeysForSourceTest(unittest.TestCase):
    def test_keys_for_source_diff(self):
        db = Database(":memory:")
        dao = FlowTransactionDAO(db)
        dao.replace_source(
            "speed_lark",
            [
                {"record_key": "speed_lark:a", "source_key": "speed_lark"},
                {"record_key": "speed_lark:b", "source_key": "speed_lark"},
            ],
        )
        dao.replace_source("ramp", [{"record_key": "ramp:x", "source_key": "ramp"}])
        self.assertEqual(dao.record_keys_for_source("speed_lark"), {"speed_lark:a", "speed_lark:b"})
        self.assertEqual(dao.record_keys_for_source("ramp"), {"ramp:x"})
        self.assertEqual(dao.record_keys_for_source("nope"), set())
        # 再次 replace 加一条 → diff 出"新增"。
        before = dao.record_keys_for_source("speed_lark")
        dao.replace_source(
            "speed_lark",
            [
                {"record_key": "speed_lark:a", "source_key": "speed_lark"},
                {"record_key": "speed_lark:b", "source_key": "speed_lark"},
                {"record_key": "speed_lark:c", "source_key": "speed_lark"},
            ],
        )
        after = dao.record_keys_for_source("speed_lark")
        self.assertEqual(after - before, {"speed_lark:c"})


if __name__ == "__main__":
    unittest.main()
