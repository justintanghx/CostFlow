"""Name identity and fallback boundaries shared by source and cloud recognition."""

import pytest

from costflow.project_map import (
    ProjectIndex,
    ProjectResolver,
    Vendor,
    VendorIndex,
    VendorResolver,
    make_project,
    make_vendor,
)


@pytest.mark.parametrize("short_name", ["n", "nan", "None"])
def test_literal_short_supplier_does_not_preempt_normalized_standard_name(short_name):
    resolver = VendorResolver(VendorIndex([
        Vendor("standard", "Golden Gate Group Inc"),
        Vendor("literal", short_name),
    ]))
    result = resolver.resolve("Golden Gate Group, Inc.")
    assert result.vendor_id == "standard"
    assert result.vendor_name == "Golden Gate Group Inc"
    assert resolver.resolve(short_name).vendor_id == "literal"


def test_short_supplier_substring_cannot_replace_unmatched_original():
    result = VendorResolver(VendorIndex([Vendor("literal", "n")])).resolve("Unlisted Fixture Co.")
    assert result.vendor_id == ""
    assert result.raw_name == "Unlisted Fixture Co."


@pytest.mark.parametrize("raw", [None, float("nan")])
def test_actual_missing_vendor_is_not_a_literal_name(raw):
    result = VendorResolver(VendorIndex([Vendor("literal", "nan")])).resolve(raw)
    assert result.vendor_id == ""
    assert result.raw_name == ""


@pytest.mark.parametrize("raw", ["CEDAR   SUPPLY LLC", "Cedar\u00a0Supply LLC", "\uff23\uff45\uff44\uff41\uff52 Supply LLC"])
def test_unique_supplier_typographic_equivalent(raw):
    result = VendorResolver(VendorIndex([Vendor("standard", "Cedar Supply LLC")])).resolve(raw)
    assert result.vendor_id == "standard"


def test_equivalent_standard_supplier_collision_is_not_arbitrarily_resolved():
    resolver = VendorResolver(VendorIndex([
        Vendor("one", "Cedar Supply LLC"), Vendor("two", "Cedar  Supply LLC"),
    ]))
    assert resolver.resolve("CEDAR   SUPPLY LLC").state == "ambiguous"


@pytest.mark.parametrize("raw", ["125   Example Ave", "\uff11\uff12\uff15 Example Ave"])
def test_unique_project_typographic_equivalent_preserves_door(raw):
    index = ProjectIndex([make_project("one", "125 Example Ave"), make_project("other", "1250 Example Ave")])
    result = ProjectResolver(index).resolve_token(raw)
    assert result.project_id == "one"


@pytest.mark.parametrize("raw", [None, float("nan")])
def test_actual_missing_project_is_not_a_literal_name(raw):
    result = ProjectResolver(ProjectIndex([make_project("literal", "nan")])).resolve_token(raw)
    assert result.project_id == ""
    assert result.raw_token == ""
def test_alias_typography_and_conflicting_aliases_stay_conservative():
    vendors = VendorIndex([make_vendor("a", "Supplier Alpha"), make_vendor("b", "Supplier Beta")])
    aliases = {"Acme  nickname": "a"}
    assert VendorResolver(vendors, aliases=aliases).resolve("ＡＣＭＥ nickname").vendor_id == "a"
    collision = VendorResolver(vendors, aliases={"Acme  nickname": "a", "ACME nickname": "b"})
    assert collision.resolve("acme nickname").state == "ambiguous"
    projects = ProjectIndex([make_project("a", "125 Kirk Ave"), make_project("b", "1250 Kirk Ave")])
    resolver = ProjectResolver(projects, aliases={"Site  One": "a"})
    assert resolver.resolve_token("Ｓｉｔｅ One").project_id == "a"
    assert ProjectResolver(projects, aliases={"Site  One": "a", "SITE One": "b"}).resolve_token("site one").state == "ambiguous"


def test_literal_null_word_cannot_match_inside_an_unrelated_word():
    resolver = VendorResolver(VendorIndex([make_vendor("literal", "nan")]))
    assert resolver.resolve("Financial Works").state == "unmatched"
    assert resolver.resolve("nan").vendor_id == "literal"


def test_filtering_partial_words_does_not_confirm_a_short_person_name():
    resolver = VendorResolver(VendorIndex([make_vendor("one", "Dat T. Nguyen"),
                                          make_vendor("two", "Database Solutions")]))
    assert resolver.resolve("Dat").state != "confirmed"


def test_normalized_cache_keeps_each_unmatched_original_spelling():
    vendors = VendorResolver(VendorIndex([]))
    projects = ProjectResolver(ProjectIndex([]))
    for raw in ["My  Unknown Name", "MY Unknown NAME", "My  Unknown Name"]:
        assert vendors.resolve(raw).raw_name == raw
        assert projects.resolve_token(raw).raw_token == raw


def test_source_name_columns_distinguish_real_nulls_from_literal_names():
    from costflow.loader import _clean_column
    from costflow.services.supplier_identity import supplier_resolver

    for field in ["payee", "payer", "desc_project", "desc_project_addr", "sw_project_addr"]:
        assert _clean_column(field, float("nan")) == ""
        assert _clean_column(field, None) == ""
        for name in ["n", "nan", "None", "123.0"]:
            assert _clean_column(field, name) == name
    resolver = supplier_resolver([{"vendor_id": "empty", "vendor_name": float("nan")},
                                 {"vendor_id": "real", "vendor_name": "nan"}])
    assert resolver.resolve(float("nan")).vendor_id == ""
    assert resolver.resolve("nan").vendor_id == "real"


def test_server_resolution_preserves_manual_override_and_unmatched_raw_name():
    from business_api.vendor_supplier_jobs import _resolve_row
    from costflow.schema import record_id_for_key

    resolver = VendorResolver(VendorIndex([make_vendor("a", "Supplier Alpha")]))
    row = {"record_key": "lark::fixture", "payee": "Unknown Original"}
    result = _resolve_row(row, resolver=resolver, master_by_id={}, overrides={})
    assert result.raw_payee == result.vendor_name == "Unknown Original" and not result.vendor_id
    overrides = {record_id_for_key(row["record_key"]): {"recognized_vendor_id": "manual", "recognized_vendor_name": "Chosen Name"}}
    result = _resolve_row({**row, "payee": "Supplier Alpha"}, resolver=resolver, master_by_id={}, overrides=overrides)
    assert result.is_user_override and result.vendor_id == "manual" and result.vendor_name == "Chosen Name"


def test_master_workbook_retains_literal_null_words_without_inventing_blank_names(tmp_path):
    from openpyxl import Workbook

    from costflow.project_map import MASTER_DATA_FILENAME, load_projects, load_vendors

    path = tmp_path / MASTER_DATA_FILENAME
    workbook = Workbook()
    vendors = workbook.active
    vendors.title = "Vendor"
    vendors.append(["Vendor ID", "Name"])
    vendors.append(["V1", "nan"])
    vendors.append(["V2", "None"])
    vendors.append(["V3", None])
    projects = workbook.create_sheet("Project")
    projects.append(["Project ID", "Name"])
    projects.append(["P1", "nan"])
    projects.append(["P2", "None"])
    projects.append(["P3", None])
    workbook.save(path)
    workbook.close()

    index = load_vendors(str(path))
    assert [(vendor.vendor_id, vendor.name) for vendor in index.all] == [
        ("V1", "nan"), ("V2", "None"), ("V3", ""),
    ]
    resolver = VendorResolver(index)
    assert resolver.resolve("nan").vendor_id == "V1"
    assert resolver.resolve("None").vendor_id == "V2"
    assert not resolver.resolve(float("nan")).vendor_id
    project_index = load_projects(str(path))
    assert [(project.project_number, project.name) for project in project_index.all] == [
        ("P1", "nan"), ("P2", "None"),
    ]
    assert all(not project.project_id for project in project_index.all)

