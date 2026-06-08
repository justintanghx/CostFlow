import unittest
from unittest.mock import Mock, patch

from costflow.loader import LoadResult
from costflow.schema import Record
from costflow.workers.load_worker import load_workbook_bundle


class LoadWorkerTest(unittest.TestCase):
    def test_load_workbook_bundle_returns_worker_signal_payload_parts(self):
        records = [Record(1, 2, {}, {"request_no": "REQ-001"})]
        cost_codes = object()
        projects = object()
        vendors = object()

        with (
            patch("costflow.workers.load_worker.load_total_sheet") as load_total_sheet,
            # Reference files now resolve under ``inputs/`` (see costflow.paths);
            # stub the resolver so the test has no filesystem side effects.
            patch(
                "costflow.workers.load_worker.inputs_dir", return_value="script-dir/inputs"
            ) as inputs_dir,
            # 科目释义字典现在走 DB(空时从 xlsx 播种)；stub 掉 DB-backed 载入。
            patch(
                "costflow.workers.load_worker.seed_dict_if_empty", return_value=cost_codes
            ) as seed_dict_if_empty,
            # 主数据现在统一走 resolve_master_indexes (DB 为准, 空时播种 xlsx)。
            patch(
                "costflow.workers.load_worker.resolve_master_indexes",
                return_value=(projects, vendors),
            ) as resolve_master_indexes,
        ):
            load_total_sheet.return_value = LoadResult(records, ["warning"], "raw.xlsx")
            db = Mock()

            bundle = load_workbook_bundle("workbook.xlsx", "script-dir", db)

        load_total_sheet.assert_called_once_with("workbook.xlsx", db=db)
        inputs_dir.assert_called_once_with("script-dir")
        seed_dict_if_empty.assert_called_once_with(db, "script-dir/inputs")
        resolve_master_indexes.assert_called_once_with(db, "workbook.xlsx", "script-dir/inputs")
        self.assertEqual(bundle.path, "workbook.xlsx")
        self.assertIs(bundle.records, records)
        self.assertIs(bundle.cost_codes, cost_codes)
        self.assertIs(bundle.projects, projects)
        self.assertIs(bundle.vendors, vendors)
        self.assertEqual(bundle.warnings, ["warning"])


if __name__ == "__main__":
    unittest.main()
