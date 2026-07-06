import unittest

import pytest

from costflow.field_catalog import (
    FIELD_CATALOG,
    FIELD_DEFINITIONS,
    FIELD_PREFIX_BY_KEY,
    FLOW_COST_CODE,
    SCOPE_COST_CODE,
    fields_by_prefix,
    physical_columns_for,
    validate_field_catalog,
)
from costflow.views.grid_columns import COLUMNS

pytestmark = pytest.mark.unit


class FieldCatalogTest(unittest.TestCase):
    def test_field_keys_are_unique_and_prefixes_are_registered(self):
        self.assertEqual(validate_field_catalog(), [])
        self.assertEqual(len(FIELD_CATALOG), len(FIELD_DEFINITIONS))

        required_prefixes = {
            "flow",
            "source",
            "recognized",
            "project",
            "vendor",
            "scope",
            "budget",
            "contract",
            "labor",
            "report",
            "override",
            "audit",
        }

        self.assertTrue(required_prefixes.issubset(FIELD_PREFIX_BY_KEY))
        for prefix in required_prefixes:
            self.assertTrue(fields_by_prefix(prefix), prefix)

    def test_required_phase2_fields_exist(self):
        required_fields = {
            "source_key",
            "source_project_text",
            "recognized_project_id",
            "recognized_vendor_id",
            "project_id",
            "project_name",
            "vendor_id",
            "vendor_name",
            SCOPE_COST_CODE,
            FLOW_COST_CODE,
            "budget_amount",
            "contract_amount",
            "labor_hours",
            "report_period_key",
            "override_pending_cost",
            "audit_action",
        }

        self.assertTrue(required_fields.issubset(FIELD_CATALOG))

    def test_scope_and_flow_cost_codes_are_distinct(self):
        scope = FIELD_CATALOG[SCOPE_COST_CODE]
        flow = FIELD_CATALOG[FLOW_COST_CODE]

        self.assertNotEqual(scope.key, flow.key)
        self.assertEqual(scope.prefix, "scope")
        self.assertEqual(flow.prefix, "flow")
        self.assertEqual(physical_columns_for(SCOPE_COST_CODE), ("scope_cost_code",))
        self.assertEqual(physical_columns_for(FLOW_COST_CODE), ("sw_cost_code", "desc_cost_code"))

    def test_grid_columns_can_reference_standard_field_keys(self):
        field_by_grid_key = {column.key: column.field_key for column in COLUMNS}

        self.assertEqual(field_by_grid_key["cc_code"], SCOPE_COST_CODE)
        self.assertEqual(field_by_grid_key["metric_cc_code"], SCOPE_COST_CODE)
        self.assertEqual(field_by_grid_key["fee_cc_code"], SCOPE_COST_CODE)
        self.assertEqual(field_by_grid_key["sw_cost_code"], FLOW_COST_CODE)


if __name__ == "__main__":
    unittest.main()
