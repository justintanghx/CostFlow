import os
import tempfile
import unittest

from costflow.contract_engine import KIND_CHANGE, KIND_PRIMARY, ContractEngine
from costflow.db import Database
from costflow.split_engine import SplitRow


class ContractEngineTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        self.engine = ContractEngine(self.db)
        self.addCleanup(self.cleanup_db)

    def cleanup_db(self):
        self.db.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(self.db_path + suffix)
            except FileNotFoundError:
                pass

    def test_assign_unassign_and_contract_for(self):
        contract_id = self.engine.assign(["1-L2-0", "1-L2-1"], "Prime Contract", project_key="P1")

        meta = self.engine.contract_for("1-L2-0")
        self.assertIsNotNone(meta)
        self.assertEqual(meta.contract_id, contract_id)
        self.assertEqual(meta.name, "Prime Contract")
        self.assertIsNone(self.engine.contract_for("missing"))

        self.engine.unassign(["1-L2-0"])
        self.assertIsNone(self.engine.contract_for("1-L2-0"))
        self.assertIsNotNone(self.engine.contract_for("1-L2-1"))

    def test_aggregate_uses_override_planning_and_payment_totals(self):
        contract_id = self.engine.assign(["1-L2-0", "1-L2-1"], "Prime Contract", project_key="P1")
        self.engine.set_amount_override(contract_id, 500.0)
        self.engine.set_planned_amount(contract_id, 700.0)
        self.engine.set_planned_no(contract_id, "PC-001")
        self.engine.set_planned_name(contract_id, "Planned Prime")
        self.engine.set_split(contract_id, "Labor", 125.0)

        rows = {
            "1-L2-0": SplitRow("1-L2-0", 1, "1-L1", 2, 1, split_amount=100.0),
            "1-L2-1": SplitRow("1-L2-1", 1, "1-L1", 2, 2, split_amount=150.0),
        }
        agg = self.engine.aggregate(rows)[0]

        self.assertEqual(agg.contract_id, contract_id)
        self.assertEqual(agg.total_amount, 500.0)
        self.assertEqual(agg.primary_change_amount, 500.0)
        self.assertEqual(agg.cum_paid, 250.0)
        self.assertEqual(agg.remaining, 250.0)
        self.assertFalse(agg.overpaid)
        self.assertEqual(agg.planned_amount, 700.0)
        self.assertEqual(agg.planned_no, "PC-001")
        self.assertEqual(agg.planned_name, "Planned Prime")
        self.assertEqual(agg.split_subject, "Labor")
        self.assertEqual(agg.split_amount, 125.0)

    def test_standalone_change_excludes_primary_change_amount_and_sorts_last(self):
        primary_id = self.engine.assign(["1-L2-0"], "A Primary", kind=KIND_PRIMARY)
        change_id = self.engine.assign(["1-L2-1"], "B Change", kind=KIND_CHANGE)
        standalone_id = self.engine.assign(
            ["1-L2-2"], "C Standalone", kind=KIND_CHANGE, standalone_change=True
        )

        rows = {
            "1-L2-0": SplitRow("1-L2-0", 1, "1-L1", 2, 1, split_amount=100.0),
            "1-L2-1": SplitRow("1-L2-1", 1, "1-L1", 2, 2, split_amount=200.0),
            "1-L2-2": SplitRow("1-L2-2", 1, "1-L1", 2, 3, split_amount=300.0),
        }
        aggs = self.engine.aggregate(rows)

        self.assertEqual([a.contract_id for a in aggs], [primary_id, change_id, standalone_id])
        self.assertEqual(aggs[-1].primary_change_amount, 0.0)
        self.assertTrue(aggs[-1].standalone_change)


if __name__ == "__main__":
    unittest.main()
