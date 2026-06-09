"""动态成本大改造 II — M0: schema v19 + WorkerRosterDAO/FilterSynonymDAO + 同义词脚手架。

校验 ``_apply_v19`` 的守卫式 ALTER 落地、幂等重跑、新表存在，以及两个新 DAO 与
``services.filter_synonyms.expand_query`` 的行为。
"""

import os
import tempfile
import unittest

from costflow.db import (
    ContractLedgerDAO,
    FilterSynonymDAO,
    WorkerRosterDAO,
    open_db,
)
from costflow.services.filter_synonyms import (
    SEED_SYNONYMS,
    expand_query,
    merged_synonyms,
)


class SchemaV19Test(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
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

    def test_v19_columns_and_table_present(self):
        self.assertIn("project_id", self.db._table_columns("cloud_contract_ledger_lines"))
        self.assertIn("contracting_method", self.db._table_columns("cloud_contract_ledger"))
        self.assertIn("scope_of_work", self.db._table_columns("cloud_vendor_master"))
        self.assertIn("plot_area", self.db._table_columns("cloud_project_profile"))
        self.assertTrue(self.db._table_columns("cloud_filter_synonyms"))

    def test_v19_idempotent_rerun(self):
        # _ensure_current_schema 随每次开库重跑；直接再调一次不应报错、列仍在。
        self.db._ensure_current_schema()
        self.db._ensure_current_schema()
        self.assertIn("plot_area", self.db._table_columns("cloud_project_profile"))

    def test_contract_line_project_id_roundtrip(self):
        dao = ContractLedgerDAO(self.db)
        cid = dao.upsert_contract("local", contract_name="合同A", contracting_method="包工包料")
        lid = dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=5000, project_id="S0042"
        )
        contract = dao.list_contracts("local")[0]
        self.assertEqual(contract["contracting_method"], "包工包料")
        line = dao.lines_for(cid)[0]
        self.assertEqual(str(line["id"]), lid)
        self.assertEqual(line["project_id"], "S0042")
        self.assertEqual(line["scope_cost_code"], "03-31-0010")

    def test_worker_roster_dao_roundtrip(self):
        dao = WorkerRosterDAO(self.db)
        self.assertEqual(dao.count("local"), 0)
        # 同一工人两个工种 → 两行
        w1 = dao.upsert(
            "local", worker_name="张三", labor_trade="木工", scope_cost_code="06-11-0010"
        )
        dao.upsert("local", worker_name="张三", labor_trade="油漆", scope_cost_code="09-91-0010")
        rows = dao.list("local")
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["worker_name"] for r in rows}, {"张三"})
        self.assertEqual({r["labor_trade"] for r in rows}, {"木工", "油漆"})
        # 更新保持同一 id + bump revision
        dao.upsert(
            "local", w1, worker_name="张三", labor_trade="木工", scope_cost_code="06-11-0020"
        )
        rows = dao.list("local")
        self.assertEqual(len(rows), 2)
        updated = dao.get("local", w1)
        self.assertEqual(updated["scope_cost_code"], "06-11-0020")
        self.assertGreaterEqual(int(updated["revision"]), 2)
        # 软删
        dao.soft_delete("local", w1)
        self.assertEqual(dao.count("local"), 1)

    def test_filter_synonym_dao_roundtrip(self):
        dao = FilterSynonymDAO(self.db)
        self.assertEqual(dao.all_synonyms("local"), {})
        dao.upsert("local", "钢筋", "rebar")
        dao.upsert("local", "钢筋", "reinforcement")
        dao.upsert("local", "木工", "carpenter")
        syn = dao.all_synonyms("local")
        self.assertEqual(set(syn.keys()), {"钢筋", "木工"})
        self.assertEqual(syn["钢筋"], ["rebar", "reinforcement"])
        # 同 (zh,en) 再 upsert 不重复
        dao.upsert("local", "钢筋", "rebar", weight=2.0)
        self.assertEqual(dao.all_synonyms("local")["钢筋"], ["rebar", "reinforcement"])
        # 软删一条
        dao.soft_delete("local", "钢筋", "rebar")
        self.assertEqual(dao.all_synonyms("local")["钢筋"], ["reinforcement"])

    def test_expand_query_chinese_expands_english_does_not(self):
        # 中文 → 原词 + 英文同义词
        terms = expand_query("木工")
        self.assertIn("木工", terms)
        self.assertIn("carpenter", terms)
        self.assertIn("framing", terms)
        # 英文 → 只返回原词(小写)，不扩展
        self.assertEqual(expand_query("Carpenter"), ["carpenter"])
        # 空串 → 空列表
        self.assertEqual(expand_query("  "), [])

    def test_expand_query_uses_merged_user_synonyms(self):
        table = merged_synonyms({"木工": ["timber framer"], "新工种": ["new trade"]})
        # 用户增量追加到种子之后
        self.assertIn("carpenter", table["木工"])
        self.assertIn("timber framer", table["木工"])
        self.assertEqual(table["新工种"], ["new trade"])
        terms = expand_query("新工种", synonyms=table)
        self.assertIn("new trade", terms)
        # 种子不被原地污染
        self.assertNotIn("新工种", SEED_SYNONYMS)


if __name__ == "__main__":
    unittest.main()
