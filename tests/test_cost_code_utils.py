import unittest

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.cost_code_utils import (
    dictionary_cost_code,
    flow_dictionary_cost_code,
    looks_like_cost_code,
    normalise_cost_code,
)

pytestmark = pytest.mark.unit


def test_bundled_trade_migrations_preserve_explicit_leaf_and_use_actual_item():
    from costflow.cost_code import bundled_cost_codes

    index = bundled_cost_codes()
    assert len(index.by_code) == len(index.ordered) == 442
    assert index.get("07-46-0030").description == "Siding Subcontractor"
    assert index.get("07-46-0020").description.lower() == "siding materials"
    for label, work, expected in (
        ("01-21-0019 SWPPP and Erosion Control", "", "01-57-0000"),
        ("003-3110 Slab on grade Labor", "concrete", "03-31-0010"),
        ("03-31-0030 Slab on grade Subcontractor", "concrete", "03-31-0030"),
        ("06-10-0020 Rough Carpentry Materials", "framing", "06-10-0020"),
        ("07-46-0030 Siding Subcontractor", "Framing Labor", "07-46-0030"),
        ("06-43-0020 Wood Stairs and Railings Materials", "", "06-43-0000"),
        ("07-84-0013 Penetration Firestopping", "", "07-84-0000"),
        ("08-40-0000 Entrances, Storefronts, and Curtain Walls", "", "08-00-0000"),
        ("09-24-0020 Stucco Material", "", "07-24-0020"),
        ("033-7000 Electrical Utilities", "service installation", "33-70-0000"),
        ("033-7000 Electrical Utilities", "Temp pole rental", "01-51-0013"),
        ("01-74-0019 Waste Management and Disposal", "site trash removal", "01-74-0019"),
        ("01-21-0018 Construction Admin", "inspection", "01-21-0018"),
        ("01-21-0018 Construction Admin", "Rebar inspection", "01-45-0030"),
        ("04-1400 Material", "Stone veneer", "04-42-0020"),
        ("04-1400 Material", "Natural stone", "04-43-0020"),
        ("04-1400 Material", "Junction boxes for cabinet lights for Test Construction Inc.", "26-05-0020"),
        ("04-1400 Material", "Window and floor materials for Test LLC", "09-02-0020"),
        ("04-1400 Material", "Inventory", "09-02-0020"),
    ):
        assert flow_dictionary_cost_code(label, index, work) == expected, (label, work)
    assert dictionary_cost_code("01-21-0019", index) == "01-21-0019"


def test_expense_corroboration_must_not_leak_between_items_or_fall_back_to_denied_text():
    from costflow.cost_code import bundled_cost_codes
    from costflow.services.budget_recognition import recognize_split_cost_code

    index = bundled_cost_codes()

    def code(work, **context):
        return recognize_split_cost_code("", work, index, expense_context=context)[0]

    assert code("Invoice", supplier="Oak Roofing LLC", attachments=["roofing-102.pdf"]) == "07-40-0000"
    assert not code("Invoice", supplier="Oak Roofing LLC")
    assert code("Invoice", reason="Window materials") == "08-50-0020"
    for word in ("Invoice", "Not window materials", "No roofing materials", "Window and glass cleaning",
                 "Office carpet cleaning", "Roofing and siding", "Heating repair and windows",
                 "Temporary toilet and dumpster rental", "72035-01 Professional Fee - Legal"):
        assert not code(word), word


def test_typed_rental_requires_item_scope_not_merchant_or_mixed_order():
    from costflow.services.cost_code_utils import expense_control_code

    index = CostCodeIndex([
        CostCodeEntry("01-74-0019", "Waste Management and Disposal Construction Waste Management and Disposal"),
        CostCodeEntry("01-56-0000", "Temp Fencing")])
    assert expense_control_code([], "Local Dumpster 411\n20 yard dumpster- $500", index) == "01-74-0019"
    assert expense_control_code([], "Fence rental for 24 months", index) == "01-56-0000"
    for work in ("Local Dumpster 411", "Permit for dumpster rental", "Dumpster rental & temp toilet",
                 "20 yard dumpster- $400\nConcrete- $20", "No dumpster rental"):
        assert not expense_control_code([], work, index)


def test_invoice_subject_requires_an_unambiguous_construction_trade():
    from costflow.services.cost_code_utils import expense_control_code

    index = CostCodeIndex([CostCodeEntry("08-50-0000", "Window"), CostCodeEntry("08-50-0020", "Window Materials")])
    assert expense_control_code([], "INV_1113 Windows for Payment\nN/A", index) == "08-50-0000"
    for text in ("Windows and plumbing payment", "Window supplier", "72035-01 Professional Fee - Legal"):
        assert not expense_control_code([], text, index)


class CostCodeUtilsTest(unittest.TestCase):
    def test_expense_replacements_and_same_trade_terminal_label_do_not_change_dictionary(self):
        self.assertEqual(normalise_cost_code("99-12-010103"), "99-12-010103")
        index = CostCodeIndex([CostCodeEntry("07-24-0030", "Exterior Stucco Subcontractor"),
                               CostCodeEntry("02-40-0010", "Demolition Labor"),
                               CostCodeEntry("02-40-0030", "Demolition Subcontractor"),
                               CostCodeEntry("01-21-0018", "Construction Admin")])
        for label, code in [("009-2400 Stucco", "07-24-0030"),
                            ("01-31-0021 | General Requirement - Deliver Fee", "01-21-0018"),
                            ("02-40-0010 Existing Conditions - Demolition - Demolition Subcontractor", "02-40-0030")]:
            self.assertEqual(flow_dictionary_cost_code(label, index), code)
        self.assertEqual(dictionary_cost_code("009-2400 Stucco", index), "")
        self.assertEqual(flow_dictionary_cost_code("02-40-0010", index), "02-40-0010")

    def test_incidental_fragments_cannot_choose_an_expense(self):
        from costflow.services.budget_recognition import recognize_split_cost_code

        index = CostCodeIndex([CostCodeEntry("07-21-0000", "Insulation"),
                               CostCodeEntry("08-70-0020", "Hardware Materials")])
        for detail in ("Consultation Fee", "For Record Only - Smith Hardware\nMaterials", "Materials",
                       "Hardware Materials - $500\nEquipment - $800", "Hardware materials and labor",
                       "Hardware Materials / Tools"):
            self.assertEqual(recognize_split_cost_code("", detail, index)[0], "")
        self.assertEqual(recognize_split_cost_code("", "Hardware materials delivery", index)[0], "08-70-0020")

    def test_expense_uses_scope_phrases_and_separate_work_lines(self):
        from costflow.services.budget_recognition import recognize_split_cost_code

        index = CostCodeIndex([CostCodeEntry("01-74-0019", "Waste Management", scope_en="Includes dumpster rental"),
                               CostCodeEntry("01-56-0000", "Temp Fencing"),
                               CostCodeEntry("22-00-0000", "Plumbing"), CostCodeEntry("32-36-0000", "Fence")])
        for detail, code in [("10 yard dumpster rental", "01-74-0019"), ("Fence repair", "32-36-0000"),
                             ("For record only (temporary fence rental)", "01-56-0000"),
                             ("Plumbing Pros\nMaterials", ""), ("Fence repair\nPlumbing work", "")]:
            self.assertEqual(recognize_split_cost_code("", detail, index)[0], code)

    def test_expense_code_recovery_keeps_strict_dictionary_lookup_separate(self):
        index = CostCodeIndex([CostCodeEntry("08-50-0020", "Window Materials")])
        self.assertEqual(flow_dictionary_cost_code("008-5020 Window Materials", index), "08-50-0020")
        self.assertEqual(dictionary_cost_code("008-5020 Window Materials", index), "")
        for value in ("008-50202", "008-5020 | 008-5030", "008-5020X", "008-5030"):
            self.assertEqual(flow_dictionary_cost_code(value, index), "")

    def test_legacy_parent_code_needs_same_family_item_description_for_child(self):
        index = CostCodeIndex([CostCodeEntry("08-50-0000", "Window"),
                               CostCodeEntry("08-50-0010", "Window Installation Labor"),
                               CostCodeEntry("08-50-0020", "Window Materials"),
                               CostCodeEntry("08-10-0020", "Door Materials")])
        for detail in ("Software and Subscriptions Refund", "Door Materials",
                       "Window materials and labor"):
            self.assertEqual(flow_dictionary_cost_code("008-5000 Window", index, detail), "08-50-0000")
        self.assertEqual(flow_dictionary_cost_code("008-5000 Window", index,
                                                  "Window material delivery"), "08-50-0020")

    def test_normalise_cost_code_pads_segments(self):
        self.assertEqual(normalise_cost_code("4-2-10"), "04-02-0010")
        self.assertEqual(normalise_cost_code("04 - 02 - 0010 extra"), "04-02-0010")
        self.assertEqual(normalise_cost_code("006-1110"), "06-11-0010")
        self.assertEqual(normalise_cost_code("010-1400 Signage"), "10-14-0000")
        self.assertEqual(normalise_cost_code("not a code"), "not a code")

    def test_retired_expense_requires_unique_label_in_same_division(self):
        index = CostCodeIndex([CostCodeEntry("09-02-0020", "Interior Finishes Materials"),
                               CostCodeEntry("09-02-0010", "Interior Finishes Labor"),
                               CostCodeEntry("01-74-0012", "Final Cleaning")])
        for text, expected in (("009-0020 Interior Finishes Material", "09-02-0020"),
                               ("01-74-0023 | Final Cleaning", "01-74-0012"),
                               ("09-00-0010 Finishes - Interior Finishes Labour", "09-02-0010")):
            self.assertEqual(flow_dictionary_cost_code(text, index), expected)
            self.assertEqual(dictionary_cost_code(text, index), "")
        for text in ("09-00-0020", "008-0020 Interior Finishes Material", "009-00201 Interior Finishes Material",
                     "009-0020 Interior Finishes Material | 009-0010", "09-04-0070 Materials"):
            self.assertEqual(flow_dictionary_cost_code(text, index), "")
        other = CostCodeIndex([*index.ordered, CostCodeEntry("09-15-0020", "Interior Finishes Material")])
        self.assertEqual(flow_dictionary_cost_code("009-0020 Interior Finishes Materials", other), "")

    def test_looks_like_cost_code_requires_canonical_shape(self):
        self.assertTrue(looks_like_cost_code("04-02-0010"))
        self.assertFalse(looks_like_cost_code("4-2-10"))
        self.assertFalse(looks_like_cost_code(""))


if __name__ == "__main__":
    unittest.main()
