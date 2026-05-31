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
            patch(
                "costflow.workers.load_worker.load_cost_codes", return_value=cost_codes
            ) as load_cost_codes,
            patch(
                "costflow.workers.load_worker.load_projects", return_value=projects
            ) as load_projects,
            patch(
                "costflow.workers.load_worker.load_vendors", return_value=vendors
            ) as load_vendors,
        ):
            load_total_sheet.return_value = LoadResult(records, ["warning"], "raw.xlsx")
            db = Mock()

            bundle = load_workbook_bundle("workbook.xlsx", "script-dir", db)

        load_total_sheet.assert_called_once_with("workbook.xlsx", db=db)
        inputs_dir.assert_called_once_with("script-dir")
        load_cost_codes.assert_called_once_with("script-dir/inputs")
        load_projects.assert_called_once_with("workbook.xlsx", "script-dir/inputs")
        load_vendors.assert_called_once_with("workbook.xlsx", "script-dir/inputs")
        self.assertEqual(bundle.path, "workbook.xlsx")
        self.assertIs(bundle.records, records)
        self.assertIs(bundle.cost_codes, cost_codes)
        self.assertIs(bundle.projects, projects)
        self.assertIs(bundle.vendors, vendors)
        self.assertEqual(bundle.warnings, ["warning"])


if __name__ == "__main__":
    unittest.main()
