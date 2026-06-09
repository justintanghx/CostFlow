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


if __name__ == "__main__":
    unittest.main()
