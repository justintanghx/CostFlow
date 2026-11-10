"""Tests for the editable 科目释义 Cost Code dictionary (M1).

Covers the DB-backed dictionary store that replaces the read-only xlsx load:
seed-when-empty (idempotent), DB-backed CostCodeIndex round-trip, merge-import
protecting manual rows, and soft-delete.
"""

import os
import tempfile
import unittest

from openpyxl import Workbook

from costflow.cost_code import (
    CostCodeEntry,
    classify_level,
    load_cost_codes_from_db,
    seed_dict_if_empty,
)
from costflow.db import CostCodeDictDAO, Database


def _write_scope_xlsx(folder: str) -> str:
    """Write a minimal 'Explanation of Scope 中英文.xlsx' shaped like the real
    file: a merged title on row 1, the real header on row 2 (load_cost_codes
    reads with header=1)."""
    wb = Workbook()
    ws = wb.active
    ws.append(["Explanation of Scope 中英文"])  # row 1 — merged title
    ws.append(["Cost Code", "Description", "中文描述", "Explanation of Scope", "科目释义"])
    ws.append(["01-00-0000", "General", "总则", "all general", "总则范围"])
    ws.append(["04-42-0010", "Labor", "人工", "labour scope", "人工范围"])
    path = os.path.join(folder, "Explanation of Scope 中英文.xlsx")
    wb.save(path)
    return path


class CostCodeDictTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = Database(os.path.join(self.tmp, "t.db"))

    def tearDown(self):
        self.db.close()

    def test_seed_when_empty_then_idempotent(self):
        _write_scope_xlsx(self.tmp)
        dao = CostCodeDictDAO(self.db)
        self.assertEqual(dao.count("local"), 0)
        idx = seed_dict_if_empty(self.db, self.tmp)
        self.assertEqual([e.code for e in idx.ordered], ["01-00-0000", "04-42-0010"])
        self.assertEqual(dao.count("local"), 2)
        # Second call must not re-seed / duplicate.
        seed_dict_if_empty(self.db, self.tmp)
        self.assertEqual(dao.count("local"), 2)

    def test_db_backed_index_roundtrip(self):
        dao = CostCodeDictDAO(self.db)
        dao.upsert(
            "local",
            "04-42-0010",
            description="Labor",
            desc_zh="人工",
            scope_en="labour",
            scope_zh="范围B",
        )
        idx = load_cost_codes_from_db(self.db)
        entry = idx.get("04-42-0010")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.desc_zh, "人工")
        self.assertEqual(entry.scope_zh, "范围B")
        self.assertIn("04-42-0010 Labor", idx.dropdown_options())
        self.assertEqual(entry.level, classify_level("04-42-0010"))

    def test_merge_import_protects_manual_rows(self):
        dao = CostCodeDictDAO(self.db)
        dao.upsert("local", "04-42-0010", description="Mine", desc_zh="我改的", source="manual")
        entries = [
            CostCodeEntry(
                code="04-42-0010", description="FromFile", desc_zh="文件", level=3, sort_index=0
            ),
            CostCodeEntry(
                code="05-00-0000", description="New", desc_zh="新", level=1, sort_index=1
            ),
        ]
        upserted, skipped = dao.merge_import("local", entries, protect_manual=True)
        self.assertEqual((upserted, skipped), (1, 1))
        # Manual row preserved, new row added.
        self.assertEqual(dao.get("local", "04-42-0010")["desc_zh"], "我改的")
        self.assertIsNotNone(dao.get("local", "05-00-0000"))

    def test_soft_delete_hides_row(self):
        dao = CostCodeDictDAO(self.db)
        dao.upsert("local", "01-00-0000", description="G")
        dao.soft_delete("local", "01-00-0000")
        self.assertEqual(dao.count("local"), 0)
        self.assertEqual([e.code for e in load_cost_codes_from_db(self.db).ordered], [])

    def test_dict_rows_sorted_by_cost_code(self):
        # #18(owner 2026-06-18): 新增科目按 Cost Code 自动排序——presenter 构建时按规范化码排序,
        # 不论 DAO 插入(sort_index 追加末尾)顺序; 末尾空白「新增行」永远置底。
        from costflow.views.presenter import build_cost_code_dict_rows

        dao = CostCodeDictDAO(self.db)
        for code, description in [
            ("10-00-0000", "Specialties"),
            ("02-00-0000", "Existing Conditions"),
            ("06-11-0010", "Wood Framing Labor"),
            ("06-09-0000", "Wood and Plastics"),
        ]:
            dao.upsert("local", code, description=description)  # 乱序插入
        rows = build_cost_code_dict_rows(self.db)
        codes = [r.raw_cells.get("code", "") for r in rows]
        self.assertEqual(codes[-1], "")  # 空白新增行置底
        self.assertEqual(codes[:-1], ["02-00-0000", "06-09-0000", "06-11-0010", "10-00-0000"])
        self.assertEqual(
            [r.cells["ccd_code"] for r in rows[:-1]],
            [
                "02-00-0000 Existing Conditions",
                "06-09-0000 Wood and Plastics",
                "06-11-0010 Wood Framing Labor",
                "10-00-0000 Specialties",
            ],
        )

    def test_dictionary_business_text_is_never_translated_by_ui_language(self):
        from costflow.services.i18n import current_language, set_language
        from costflow.views.presenter import build_cost_code_dict_rows

        self.addCleanup(set_language, current_language())
        dao = CostCodeDictDAO(self.db)
        dao.upsert(
            "local",
            "01-00-0000",
            description="Description",
            desc_zh="公司标准中文释义",
            scope_en="Explanation of Scope",
            scope_zh="公司标准范围",
        )

        for language in ("zh", "en"):
            set_language(language)
            row = build_cost_code_dict_rows(self.db)[0]
            self.assertEqual(row.cells["ccd_desc"], "Description")
            self.assertEqual(row.cells["ccd_desc_zh"], "公司标准中文释义")
            self.assertEqual(row.cells["ccd_scope_en"], "Explanation of Scope")
            self.assertEqual(row.cells["ccd_scope_zh"], "公司标准范围")

    def test_subject_view_uses_normalized_cost_code_order_for_manual_additions(self):
        from costflow.project_map import ProjectIndex, ProjectResolver
        from costflow.split_engine import SplitEngine
        from costflow.views.grid_columns import ViewMode
        from costflow.views.presenter import build_rows

        dao = CostCodeDictDAO(self.db)
        dao.upsert("local", "33-80-0000", description="Communications Utilities")
        dao.upsert("local", "07-10-0020", description="Waterproofing Materials")

        idx = load_cost_codes_from_db(self.db)
        self.assertEqual([e.code for e in idx.ordered], ["07-10-0020", "33-80-0000"])

        rows = build_rows(
            [],
            SplitEngine(ProjectIndex([]), idx),
            idx,
            view_mode=ViewMode.COST_CODE,
            project_resolver=ProjectResolver(ProjectIndex([])),
        )
        codes = [r.raw_cells.get("cc_code") for r in rows if r.is_group]
        self.assertEqual(codes[:2], ["07-10-0020", "33-80-0000"])


if __name__ == "__main__":
    unittest.main()
