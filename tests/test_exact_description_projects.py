"""Exact standalone description addresses and global-bucket identity boundaries."""
import pytest

from costflow.project_map import ProjectResolver, explicit_description_addresses, make_project
from tests.test_source_project_evidence import adapt, assert_no_project_expense, resolver


@pytest.mark.parametrize("label", ["1151 Hazel", "1417 Meadow Glen", "1677 Meadowlark", "4328 Bayne"])
def test_standalone_abbreviation_requires_unique_exact_name(label):
    projects = resolver([make_project("EXACT", label + " Avenue, Example City")])
    assert explicit_description_addresses(label) == []
    assert explicit_description_addresses(label, projects) == [label.casefold()]
    result = adapt("Multiple Projects", "20661.07", label, projects=projects)
    assert result.ready and result.details[0].project_id == "EXACT"
    assert result.details[0].amount_minor == 2066107
    assert result.raw_details[0]["work_description"] == label
    duplicate = resolver([make_project("A1", label + " Avenue, One City"),
                          make_project("A2", label + " Avenue, Other City")])
    assert_no_project_expense(adapt("", work=label, projects=duplicate))


@pytest.mark.parametrize("text", [
    "123 Maple Street", "123 Mople", "123", "Andres", "Homero",
    "123 Maple and 456 Birch", "123 Maple and 999 Unknown",
])
def test_new_description_path_never_repairs_or_truncates(text):
    assert_no_project_expense(adapt("", work=text))


def test_mixed_descriptions_keep_original_positions_amounts_and_pending():
    descriptions = "123 Maple|456 Birch St|Andres|Homero"
    result = adapt("Multiple Projects", "2146.50|8947.97|2500|2500", descriptions)
    assert result.ready
    assert [item.project_id for item in result.details] == ["A", "B", "", ""]
    assert [item.amount_minor for item in result.details] == [214650, 894797, 250000, 250000]
    assert [item.work_description for item in result.details] == descriptions.split("|")
    assert {reason for reason in result.diagnostics if reason.endswith(":no_project_name")} == {
        "item:2:no_project_name", "item:3:no_project_name"
    }


@pytest.mark.parametrize("label", [
    "All Day Inspections", "Mutiple Projects", "ADU Projects", "Socal Projects", "All", "All Company's Project",
])
def test_nonliteral_global_bucket_requires_manual_authority(label):
    projects = resolver()
    assert not projects.resolve_token(label).project_id
    result = adapt(label, projects=projects)
    assert result.ready, result.reasons
    assert result.source_identity == ("speed_lark", "anonymous-source")
    assert len(result.details) == 1
    assert result.details[0].project_id == "raw:" + label
    assert result.details[0].project_id not in {"A", "B", "ALL"}
    assert result.details[0].amount_minor == result.total_minor == 1113
    assert result.raw_details[0]["project"] == label
    assert "item:0:project_original_name" in result.diagnostics
    manual = ProjectResolver(projects.index, aliases={label: "ALL"})
    assert adapt(label, projects=manual).details[0].project_id == "ALL"
    ignored = ProjectResolver(projects.index, ignores=[label])
    assert ignored.resolve_token(label).state == "ignored"
    ignored_result = adapt(label, projects=ignored)
    assert not ignored_result.ready
    assert all(not item.project_id for item in ignored_result.details)
    assert ignored_result.source_identity == result.source_identity
    assert ignored_result.total_minor == 1113


@pytest.mark.parametrize("label", ["All Project", "All Projects", "  ALL projects  "])
def test_literal_global_bucket_is_preserved(label):
    assert adapt(label).details[0].project_id == "ALL"


@pytest.mark.parametrize("text", ["123 Maple Gas for Example Person", "123 Maple - Gas for Example Person"])
def test_exact_address_before_bounded_gas_annotation(text):
    result = adapt("Multiple Projects", work=text)
    assert result.ready and result.details[0].project_id == "A"
    assert result.details[0].work_description == text


@pytest.mark.parametrize("text", [
    "123 Maple and 456 Birch - Gas for Example Person",
    "123 Maple Ave and 456 Birch - Gas for Example Person",
    "123 Maple Street - Gas for Example Person",
    "123 Mople - Gas for Example Person",
    "123 Maple - Gas for work at 456 Birch",
])
def test_gas_annotation_never_hides_second_project_or_repairs_suffix(text):
    assert_no_project_expense(adapt("Multiple Projects", work=text))


def test_independent_exact_address_line_preserves_invoice_evidence():
    projects = resolver([make_project("POPLAR", "1343 Poplar Avenue")])
    text = "Framex Construction\n1343 Poplar\nPayment per submitted list\nInvoice Amount: $6,452.70\nPercentage: 100%"
    result = adapt("Multiple Projects", "6452.70", text, projects=projects)
    assert result.ready and result.details[0].project_id == "POPLAR"
    assert result.details[0].amount_minor == 645270
    assert result.details[0].work_description == text


@pytest.mark.parametrize("text", [
    "Vendor\n123 Maple\n456 Birch\nInvoice Amount: $11.13",
    "Vendor\n123 Maple\n999 Unknown\nInvoice Amount: $11.13",
    "Vendor\n123 Maple Street\nInvoice Amount: $11.13",
    "Vendor\nAndres\nInvoice Amount: $11.13",
])
def test_independent_lines_preserve_conflicts_and_missing_address(text):
    assert_no_project_expense(adapt("Multiple Projects", work=text))
