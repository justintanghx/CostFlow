"""Reuse acbea800 recognition regressions at the current strict flow seam.

Master-import identity remains on its separate default index. Suggested
candidate names remain visible but are not effective flow owner IDs.
"""

import string

import pytest

from costflow.project_map import (
    ProjectIndex,
    ProjectResolver,
    VendorIndex,
    VendorResolver,
    make_project,
    make_vendor,
)

SHORT_NAMES = list(string.ascii_lowercase + string.digits) + ["中", "é", "Ω", ".", "-"]


@pytest.mark.parametrize("short", SHORT_NAMES)
def test_single_character_supplier_does_not_capture_unrelated_long_names(short):
    resolver = VendorResolver(VendorIndex([make_vendor("short", short)], strict_contains=True))
    result = resolver.resolve(short + "lpha")
    assert not result.vendor_id
    assert result.raw_name == short + "lpha"
    assert resolver.resolve(short).vendor_id == "short"


@pytest.mark.parametrize("short", SHORT_NAMES)
def test_short_supplier_query_requires_an_exact_name_or_explicit_alias(short):
    index = VendorIndex([make_vendor("long", short + "lpha")], strict_contains=True)
    result = VendorResolver(index).resolve(short)
    assert not result.vendor_id
    assert VendorResolver(index, aliases={short: "long"}).resolve(short).vendor_id == "long"


@pytest.mark.parametrize("short", list(string.ascii_lowercase) + ["中", "é", "Ω", ".", "-"])
def test_single_character_project_does_not_capture_an_address_or_named_project(short):
    index = ProjectIndex([make_project("long", "125 " + short + "lpha Road")])
    assert not ProjectResolver(index).resolve_token(short).project_id
    exact = ProjectResolver(ProjectIndex([make_project("short", short)]))
    assert exact.resolve_token(short).project_id == "short"
    assert ProjectResolver(index, aliases={short: "long"}).resolve_token(short).project_id == "long"


@pytest.mark.parametrize("raw,standard", [("李四 Supply", "张三 Supply"), ("Jos", "José"), ("Acme上海", "Acme北京")])
def test_supplier_normalization_keeps_distinctive_unicode_characters(raw, standard):
    result = VendorResolver(VendorIndex([make_vendor("other", standard)], strict_contains=True)).resolve(raw)
    assert result.state != "confirmed"
    assert result.method != "normalized"


@pytest.mark.parametrize("raw", ["１２５　Example Avenue", "125 Example Ａｖｅｎｕｅ", "125 Example Ave."])
def test_project_address_normalization_is_consistent_beyond_exact_strings(raw):
    index = ProjectIndex([make_project("one", "125 Example Ave"), make_project("other", "1250 Example Ave")])
    result = ProjectResolver(index).resolve_token(raw)
    assert result.project_id == "one"
    assert result.method in {"norm_core", "exact_name"}


@pytest.mark.parametrize("short", ["Oak", "Map", "Ave", "Main"])
def test_project_partial_word_is_not_a_confirmed_identity(short):
    index = ProjectIndex([make_project("other", "125 " + short + "land Drive")])
    result = ProjectResolver(index).resolve_token(short)
    assert result.state != "confirmed"


@pytest.mark.parametrize("short", ["Li", "Lu", "AB", "AC", "PG", "中一"])
def test_two_character_names_are_exact_or_alias_only(short):
    index = VendorIndex([make_vendor("short", short)], strict_contains=True)
    resolver = VendorResolver(index)
    assert resolver.resolve(short).vendor_id == "short"
    assert not resolver.resolve(short + " Company").vendor_id
    project = ProjectResolver(ProjectIndex([make_project("long", "125 " + short + "land Rd")]))
    assert not project.resolve_token(short).project_id


@pytest.mark.parametrize("raw", ["CEDAR SUPPLY INC", "Cedar  Supply, Inc.", "Ｃｅｄａｒ　Ｓｕｐｐｌｙ Ｉｎｃ．", "Cedar Supply Incorporated"])
def test_unique_company_normalization_preserves_the_standard_identity(raw):
    resolver = VendorResolver(VendorIndex([make_vendor("one", "Cedar Supply Inc")], strict_contains=True))
    assert resolver.resolve(raw).vendor_id == "one"
    assert resolver.resolve(raw).state == "confirmed"


@pytest.mark.parametrize("kind", ["vendor", "project"])
def test_normalized_duplicate_standards_and_alias_collisions_do_not_pick_an_id(kind):
    if kind == "vendor":
        resolver = VendorResolver(VendorIndex([make_vendor("one", "Cedar  Supply"), make_vendor("two", "CEDAR Supply")], strict_contains=True),
                                  aliases={"Office  Name": "one", "OFFICE Name": "two"})
        resolve = resolver.resolve
    else:
        resolver = ProjectResolver(ProjectIndex([make_project("one", "125  Oak Ave"), make_project("two", "１２５ Oak Ave")]),
                                   aliases={"Office  Name": "one", "OFFICE Name": "two"})
        resolve = resolver.resolve_token
    assert resolve("office name").state == "ambiguous"
    assert resolve("CEDAR   Supply" if kind == "vendor" else "125 Oak Ave").state == "ambiguous"


@pytest.mark.parametrize("raw,standard", [("ABC", "Alpha Beta Construction"), ("Acme Supply payment", "Acme Supply"),
                                         ("Juan Carlos Alcanje", "Juan Carlos Alcaje Miralles")])
def test_partial_acronym_and_fuzzy_evidence_is_a_hint_not_a_confirmation(raw, standard):
    result = VendorResolver(VendorIndex([make_vendor("one", standard)], strict_contains=True)).resolve(raw)
    assert not result.vendor_id
    assert result.vendor_name == standard
    assert result.state == "suggested"


def test_project_weak_candidate_is_highlighted_but_unique_door_rule_is_retained():
    from costflow.project_map import recognize_split_project

    resolver = ProjectResolver(ProjectIndex([make_project("one", "125 Oak Drive")]))
    assert recognize_split_project(resolver, "Oak").needs_confirm
    assert not recognize_split_project(resolver, "125").needs_confirm


@pytest.mark.parametrize("prefix", ["ADU - ", "Phase One - ", "SB9ADU - "])
def test_project_prefixed_address_cannot_bypass_its_door_number(prefix):
    resolver = ProjectResolver(ProjectIndex([make_project("one", prefix + "1200 Sherwood Ave, San Jose")]))
    for raw in ["200", "12", "966 Sherwood Avenue", "843 Cedarwood Ln, San Jose"]:
        assert not resolver.resolve_token(raw).project_id
    assert resolver.resolve_token("1200").project_id == "one"
    assert resolver.resolve_token("1200 Sherwood Avenue").project_id == "one"


def test_exact_address_core_precedes_a_partial_doorless_street():
    resolver = ProjectResolver(ProjectIndex([make_project("one", "116 N Capitol Ave, San Jose"),
                                           make_project("other", "N Capitol Ave, San Jose")]))
    result = resolver.resolve_token("116 N Capitol Avenue")
    assert result.project_id == "one" and result.state == "confirmed"


@pytest.mark.parametrize("generic", ["Garage Doors Incorporated", "Garage Doors"])
@pytest.mark.parametrize("specific", ["West Garage Door", "West Garage Door Services"])
def test_supplier_complete_near_name_ranks_before_a_generic_subset(generic, specific):
    resolver = VendorResolver(VendorIndex([make_vendor("generic", generic),
                                          make_vendor("specific", specific)], strict_contains=True))
    result = resolver.resolve("West Garage Doors")
    assert not result.vendor_id and result.vendor_name == specific and result.state == "suggested"


@pytest.mark.parametrize("raw,standard", [("East Star Building Sup", "East Star Building Supply Fremont Inc"),
                                         ("Golden State Reprographics", "Golden State Reprog")])
def test_prefix_token_needs_other_identifying_words_and_remains_a_hint(raw, standard):
    result = VendorResolver(VendorIndex([make_vendor("one", standard)], strict_contains=True)).resolve(raw)
    assert not result.vendor_id and result.vendor_name == standard and result.state == "suggested"
    assert not VendorResolver(VendorIndex([make_vendor("one", standard)], strict_contains=True)).resolve(raw.split()[-1]).vendor_id


@pytest.mark.parametrize("raw,standard", [("Marion Vale", "Lee Mar Vale"), ("Homebright Appliance", "Airport Home Appliance"),
                                         ("Shoreline Plumbing", "Orange Shore Plumbing"), ("Example Panels", "Sunrise Example PAN")])
def test_one_shared_word_and_a_short_prefix_does_not_invent_an_identity(raw, standard):
    assert not VendorResolver(VendorIndex([make_vendor("other", standard)], strict_contains=True)).resolve(raw).vendor_id


@pytest.mark.parametrize("raw", ["1567 E San Antonio, San Jose", "525 Canton Dr, San Jose", "29 Palms, CA 92277"])
def test_city_similarity_cannot_attach_an_address_to_a_doorless_project(raw):
    resolver = ProjectResolver(ProjectIndex([make_project("other", "N Capitol Ave, San Jose, CA 95127")]))
    assert not resolver.resolve_token(raw).project_id


@pytest.mark.parametrize("raw,standard", [("2 South Maple Avenue", "2 Campo Bello Ln, Menlo Park"),
                                         ("1204 Sherwood Ave", "1200-1204 Smith Ave, Campbell"),
                                         ("125 N Cedar Road", "125 N Oak Avenue")])
def test_same_house_number_does_not_replace_the_street_name(raw, standard):
    assert not ProjectResolver(ProjectIndex([make_project("other", standard)])).resolve_token(raw).project_id


@pytest.mark.parametrize("raw", ["365 Nature Drive", "Nature Dr"])
def test_explicitly_different_street_types_are_not_fuzzy_synonyms(raw):
    resolver = ProjectResolver(ProjectIndex([make_project("other", "365 Nature Court, San Jose")]))
    assert not resolver.resolve_token(raw).project_id


def test_address_notes_can_keep_a_shared_distinctive_street_as_a_candidate():
    resolver = ProjectResolver(ProjectIndex([make_project("one", "10050 N Foothill Blvd, Cupertino")]))
    result = resolver.resolve_token("10050 N Foothill Office 54 Hours")
    assert result.project_id == "one" and result.state == "suggested"


def test_multiple_project_expression_is_not_collapsed_to_the_first_known_project():
    index = ProjectIndex([make_project("one", "125 Oak Ave"), make_project("two", "906 Pine St")])
    resolver = ProjectResolver(index)
    assert not resolver.resolve_token("125 Oak Ave | 906 Pine St").project_id
    assert [item.project_id for item in resolver.resolve_text("125 Oak Ave | 906 Pine St")] == ["one", "two"]
    assert ProjectResolver(index, aliases={"125 Oak Ave | 906 Pine St": "one"}).resolve_token("125 Oak Ave | 906 Pine St").project_id == "one"


def test_partial_word_neighbor_does_not_hide_a_whole_word_supplier_hint():
    resolver = VendorResolver(VendorIndex([make_vendor("whole", "Copper Supply"),
                                          make_vendor("partial", "Copperhead Steel")], strict_contains=True))
    result = resolver.resolve("Copper")
    assert not result.vendor_id and result.vendor_name == "Copper Supply" and result.state == "suggested"
    assert result.method == "contains"


def test_multiple_whole_word_supplier_hints_remain_ambiguous():
    index = VendorIndex([make_vendor("one", "FDX Distributor"),
                         make_vendor("two", "FDX Distribution")], strict_contains=True)
    result = VendorResolver(index).resolve("FDX")
    assert result.state == "ambiguous" and not result.vendor_id
    assert result.raw_name == "FDX"
    alias = VendorResolver(index, aliases={"FDX": "two"}).resolve("FDX")
    assert alias.state == "confirmed" and alias.vendor_id == "two"


def test_only_partial_word_supplier_neighbors_do_not_create_a_hint():
    resolver = VendorResolver(VendorIndex([make_vendor("one", "Capital Steel"),
                                          make_vendor("two", "Capetown Supply")], strict_contains=True))
    result = resolver.resolve("Cap")
    assert result.state == "unmatched" and not result.vendor_id
