import unittest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.split_engine import LABEL_L1, LABEL_L2, LABEL_NONE, SplitEngine


def make_record(record_id=1, **values):
    raw = {key: str(value) for key, value in values.items()}
    return Record(record_id=record_id, excel_row=record_id + 1, raw=dict(raw), effective=dict(raw))


def make_engine(valid_codes=None):
    entries = [CostCodeEntry(code=code, description=code) for code in (valid_codes or [])]
    return SplitEngine(ProjectIndex([]), CostCodeIndex(entries))


class SplitEngineTest(unittest.TestCase):
    def test_auto_split_returns_unsplit_row_for_single_project_and_code(self):
        record = make_record(
            sw_project_addr="Project A",
            sw_cost_code="01-00-0000",
            amount="123.45",
        )

        rows = make_engine(["01-00-0000"]).auto_split(record)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].level_label, LABEL_NONE)
        self.assertEqual(rows[0].split_dim, "none")
        self.assertEqual(rows[0].project_name, "Project A")
        self.assertEqual(rows[0].cost_code, "01-00-0000")
        self.assertEqual(rows[0].split_amount, 123.45)

    def test_auto_split_leaves_item_16_blank_when_amount_and_flow_split_are_blank(self):
        record = make_record(
            sw_project_addr="Project A",
            sw_cost_code="01-00-0000",
            amount="",
            flow_split_amount="",
        )

        rows = make_engine(["01-00-0000"]).auto_split(record)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].level_label, LABEL_NONE)
        self.assertEqual(rows[0].cost_code, "")
        self.assertEqual(rows[0].split_amount, 0.0)
        self.assertEqual(rows[0].split_basis, "")

    def test_auto_split_by_project_uses_flow_split_amounts(self):
        record = make_record(
            sw_project_addr="Project A | Project B",
            sw_cost_code="01-00-0000",
            amount="300",
            flow_split_amount="100|200",
        )

        rows = make_engine(["01-00-0000"]).auto_split(record)

        self.assertEqual([r.level_label for r in rows], [LABEL_L1, LABEL_L2, LABEL_L2])
        self.assertEqual(rows[0].split_dim, "project")
        self.assertEqual(
            [(r.project_name, r.cost_code, r.split_amount) for r in rows[1:]],
            [
                ("Project A", "01-00-0000", 100.0),
                ("Project B", "01-00-0000", 200.0),
            ],
        )

    def test_auto_split_warns_when_cost_code_counts_do_not_match_projects(self):
        record = make_record(
            sw_project_addr="Project A | Project B",
            sw_cost_code="01-00-0000 | 02-00-0000 | 03-00-0000",
            amount="300",
            flow_split_amount="100|200",
        )

        rows = make_engine(["01-00-0000", "02-00-0000", "03-00-0000"]).auto_split(record)

        self.assertEqual(rows[0].split_dim, "both")
        self.assertTrue(all("cost_code_count_mismatch" in r.warning_flags for r in rows[1:]))


if __name__ == "__main__":
    unittest.main()
