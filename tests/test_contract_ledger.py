"""动态成本大改造 M3: ContractLedgerDAO — 合同台账可编辑主数据(合同头 + Cost Code 明细)。"""

import os
import tempfile
import unittest

from costflow.db import ContractLedgerDAO, open_db


class ContractLedgerDAOTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = open_db(self.db_path)
        self.dao = ContractLedgerDAO(self.db)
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

    def test_upsert_contract_with_lines_and_list(self):
        cid = self.dao.upsert_contract(
            "local",
            contract_name="基础工程合同",
            vendor_name="ABC 建筑",
            contract_amount=300000,
            signed_date="2026-01-15",
            project_id="S0014",
        )
        self.dao.upsert_line("local", cid, scope_cost_code="04-42-0010", split_amount=200000)
        self.dao.upsert_line("local", cid, scope_cost_code="26-05-0010", split_amount=100000)
        with_lines = self.dao.list_with_lines("local")
        self.assertEqual(len(with_lines), 1)
        contract, lines = with_lines[0]
        self.assertEqual(contract["contract_name"], "基础工程合同")
        self.assertEqual(contract["vendor_name"], "ABC 建筑")
        self.assertEqual(float(contract["contract_amount"]), 300000.0)
        self.assertEqual(len(lines), 2)
        self.assertEqual(
            {(line["scope_cost_code"], float(line["split_amount"])) for line in lines},
            {("04-42-0010", 200000.0), ("26-05-0010", 100000.0)},
        )

    def test_update_contract_bumps_revision_keeps_id(self):
        cid = self.dao.upsert_contract("local", contract_name="A", contract_amount=100)
        self.dao.upsert_contract("local", cid, contract_name="A改", contract_amount=120)
        contracts = self.dao.list_contracts("local")
        self.assertEqual(len(contracts), 1)
        self.assertEqual(contracts[0]["id"], cid)
        self.assertEqual(contracts[0]["contract_name"], "A改")
        self.assertEqual(float(contracts[0]["contract_amount"]), 120.0)
        self.assertGreaterEqual(int(contracts[0]["revision"]), 2)

    def test_soft_delete_contract_cascades_lines(self):
        cid = self.dao.upsert_contract("local", contract_name="待删")
        self.dao.upsert_line("local", cid, scope_cost_code="04-42-0010", split_amount=50)
        self.dao.soft_delete_contract("local", cid)
        self.assertEqual(self.dao.list_contracts("local"), [])
        self.assertEqual(self.dao.lines_for(cid), [])
        # 软删: 含已删仍可查到
        self.assertEqual(len(self.dao.list_contracts("local", include_deleted=True)), 1)
        self.assertEqual(len(self.dao.lines_for(cid, include_deleted=True)), 1)

    def test_project_filter(self):
        self.dao.upsert_contract("local", contract_name="P1合同", project_id="S0001")
        self.dao.upsert_contract("local", contract_name="P2合同", project_id="S0002")
        p1 = self.dao.list_contracts("local", project_id="S0001")
        self.assertEqual(len(p1), 1)
        self.assertEqual(p1[0]["contract_name"], "P1合同")

    def test_build_rows_header_merged_with_line_subrows(self):
        from costflow.views.presenter import build_contract_ledger_rows

        cid = self.dao.upsert_contract(
            "local",
            contract_name="基础合同",
            vendor_name="ABC",
            contract_amount=300000,
            signed_date="2026-01-15",
            project_id="S0014",
        )
        self.dao.upsert_line("local", cid, scope_cost_code="04-42-0010", split_amount=200000)
        self.dao.upsert_line("local", cid, scope_cost_code="26-05-0010", split_amount=100000)
        rows = build_contract_ledger_rows(self.db)
        self.assertEqual(len(rows), 2)  # 两条明细 → 两行
        first, second = rows
        # 头列只在首行填值, 且都在 shared_columns(跨块竖向合并)
        self.assertEqual(first.cells.get("led_seq"), "1")
        self.assertEqual(first.cells.get("led_contract_name"), "基础合同")
        self.assertEqual(float(first.cells["led_contract_amount"].replace(",", "")), 300000.0)
        self.assertIn("led_contract_name", first.shared_columns)
        self.assertEqual(first.merge_group, second.merge_group)
        self.assertEqual(second.cells.get("led_contract_name", ""), "")  # 非首行头列空(靠合并显示)
        # 明细列每行各自
        self.assertEqual(first.cells.get("led_scope_code"), "04-42-0010")
        self.assertEqual(second.cells.get("led_scope_code"), "26-05-0010")
        self.assertEqual(float(second.cells["led_scope_split_amount"].replace(",", "")), 100000.0)

    def test_build_rows_contract_with_no_lines_renders_one_row(self):
        from costflow.views.presenter import build_contract_ledger_rows

        self.dao.upsert_contract("local", contract_name="空合同")
        rows = build_contract_ledger_rows(self.db)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].cells.get("led_contract_name"), "空合同")
        self.assertEqual(rows[0].cells.get("led_scope_code", ""), "")


if __name__ == "__main__":
    unittest.main()
