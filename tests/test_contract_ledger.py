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
        self.assertEqual(len(rows), 3)  # 两条明细 + 末尾空白"加明细"行
        first, second, blank = rows
        # 头列只在首行填值, 且都在 shared_columns(跨块竖向合并)
        self.assertEqual(first.cells.get("led_seq"), "1")
        self.assertEqual(first.cells.get("led_contract_name"), "基础合同")
        self.assertEqual(float(first.cells["led_contract_amount"].replace(",", "")), 300000.0)
        self.assertIn("led_contract_name", first.shared_columns)
        self.assertEqual(first.merge_group, second.merge_group)
        self.assertEqual(first.merge_group, blank.merge_group)
        self.assertEqual(second.cells.get("led_contract_name", ""), "")  # 非首行头列空(靠合并显示)
        # 明细列每行各自
        self.assertEqual(first.cells.get("led_scope_code"), "04-42-0010")
        self.assertEqual(second.cells.get("led_scope_code"), "26-05-0010")
        self.assertEqual(float(second.cells["led_scope_split_amount"].replace(",", "")), 100000.0)
        self.assertEqual(blank.cells.get("led_scope_code", ""), "")  # 末尾空白行供新增明细

    def test_build_rows_contract_with_no_lines_renders_one_row(self):
        from costflow.views.presenter import build_contract_ledger_rows

        self.dao.upsert_contract("local", contract_name="空合同")
        rows = build_contract_ledger_rows(self.db)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].cells.get("led_contract_name"), "空合同")
        self.assertEqual(rows[0].cells.get("led_scope_code", ""), "")

    def _stub_window(self):
        from costflow.app.main_window import MainWindow

        w = MainWindow.__new__(MainWindow)
        w._costflow_db = self.db
        w._costflow_cost_codes = None  # _peel falls back to literal code
        w._v2_refresh_grid = lambda *a, **k: None
        return w

    def test_save_header_field_writes_contract(self):
        cid = self.dao.upsert_contract("local", contract_name="A")
        w = self._stub_window()
        w._v2_save_contract_ledger_field(f"ledger-{cid}::", "led_contract_name", "A", "A改")
        w._v2_save_contract_ledger_field(f"ledger-{cid}::", "led_contract_amount", "", "300000")
        c = self.dao.list_contracts("local")[0]
        self.assertEqual(c["contract_name"], "A改")
        self.assertEqual(float(c["contract_amount"]), 300000.0)

    def test_save_line_field_creates_then_updates_same_line(self):
        cid = self.dao.upsert_contract("local", contract_name="A")
        w = self._stub_window()
        # 在空白明细行(line_id="")填 Cost Code → 新建一条明细
        w._v2_save_contract_ledger_field(f"ledger-{cid}::", "led_scope_code", "", "04-42-0010")
        lines = self.dao.lines_for(cid)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["scope_cost_code"], "04-42-0010")
        lid = str(lines[0]["id"])
        # 在该明细行填拆分金额 → 更新同一条(不新建), 原 scope 保留
        w._v2_save_contract_ledger_field(
            f"ledger-{cid}::{lid}", "led_scope_split_amount", "", "150000"
        )
        lines = self.dao.lines_for(cid)
        self.assertEqual(len(lines), 1)
        self.assertEqual(float(lines[0]["split_amount"]), 150000.0)
        self.assertEqual(lines[0]["scope_cost_code"], "04-42-0010")

    def test_row_overrides_roundtrip(self):
        from costflow.db import ContractRowOverrideDAO

        dao = ContractRowOverrideDAO(self.db)
        self.assertEqual(dao.all_overrides("local"), {})
        dao.set("local", "r1", ["c1", "c2"])
        dao.set("local", "r2", ["c9"])
        self.assertEqual(dao.all_overrides("local"), {"r1": ["c1", "c2"], "r2": ["c9"]})
        dao.set("local", "r1", ["c3"])  # 覆写
        self.assertEqual(dao.all_overrides("local")["r1"], ["c3"])
        dao.clear("local", "r1")  # 软删
        self.assertEqual(set(dao.all_overrides("local")), {"r2"})


if __name__ == "__main__":
    unittest.main()
