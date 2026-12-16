"""修复批2·条11 后续(owner 2026-06-15「开启强化识别」): 供应商识别容忍单 token 拼写小误差,
但不误并不同实体, 且精确匹配永远优先, 排除名单永久拦截已知误并。"""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import costflow.project_map as project_map
from costflow.project_map import Vendor, VendorIndex, VendorResolver


def _idx(names):
    return VendorIndex([Vendor(vendor_id=f"V{i}", name=n) for i, n in enumerate(names)])


class VendorFuzzyMatchTest(unittest.TestCase):
    def test_ampersand_utility_name_matches_compact_and_spaced_forms(self):
        idx = _idx(["PG&E", "Other Electric Company"])
        for raw in ("PGE", "P G E", "PG and E"):
            with self.subTest(raw=raw):
                result = idx.resolve_one(raw)
                self.assertEqual((result.vendor_name, result.state), ("PG&E", "confirmed"))
                self.assertEqual(result.raw_name, raw)

    def test_trade_abbreviation_preserves_name_and_initial(self):
        idx = _idx(["E Rivas Plumbing, Inc.", "J Rivas Plumbing, Inc."])
        result = idx.resolve_one("E.Rivas plumb")
        self.assertEqual((result.vendor_name, result.state), ("E Rivas Plumbing, Inc.", "confirmed"))
        self.assertEqual(result.method, "normalized")
        self.assertEqual(result.raw_name, "E.Rivas plumb")

    def test_abbreviated_name_does_not_choose_between_distinct_suppliers(self):
        idx = _idx(["E Rivas Plumbing, Inc.", "E Rivas Plumb LLC"])
        self.assertEqual(idx.resolve_one("E.Rivas plbg").state, "ambiguous")
        duplicate = _idx(["Same Supplier", "Same Supplier"])
        self.assertEqual(duplicate.resolve_one("Same Supplier").state, "ambiguous")

    def test_vendor_number_does_not_resolve(self):
        idx = VendorIndex([Vendor(vendor_id="vendor-uid", name="Supply Co", vendor_number="V-100")])
        r = idx.resolve_one("V-100")
        self.assertEqual(r.vendor_id, "")
        self.assertEqual(r.state, "unmatched")

    def test_typo_in_one_token_matches_as_suggested(self):
        # Alcanje ↔ Alcaje(差一字) + Juan Carlos 完全对上 → 模糊命中(suggested 黄底待复核)。
        idx = _idx(["Juan Carlos Alcaje Miralles", "Some Other Vendor"])
        r = idx.resolve_one("Juan Carlos Alcanje")
        self.assertEqual(r.vendor_name, "Juan Carlos Alcaje Miralles")
        self.assertEqual(r.method, "fuzzy_token")
        self.assertEqual(r.state, "suggested")

    def test_different_surname_not_matched(self):
        # Guzman ≠ Alcaje/Miralles → 只 Juan Carlos 对上(2/3)→ 不匹配(不误并不同人)。
        idx = _idx(["Juan Carlos Alcaje Miralles"])
        r = idx.resolve_one("Juan Carlos Guzman")
        self.assertEqual(r.vendor_id, "")
        self.assertEqual(r.state, "unmatched")

    def test_exact_name_wins_over_fuzzy(self):
        # 同时存在 Armando Paz 与 Amando Paz Soriano → 精确匹配自己, 不会模糊到另一个人。
        idx = _idx(["Armando Paz", "Amando Paz Soriano"])
        r = idx.resolve_one("Armando Paz")
        self.assertEqual(r.vendor_name, "Armando Paz")
        self.assertEqual(r.method, "exact_name")

    def test_equal_vendor_scores_keep_2_1_27_ambiguous_state(self):
        idx = _idx(["Acme Supply East", "Acme Supply West"])

        r = idx.resolve_one("Acme Supply")

        self.assertEqual(r.vendor_id, "")
        self.assertEqual(r.vendor_name, "")
        self.assertEqual(r.method, "tokens")
        self.assertEqual(r.state, "ambiguous")
        self.assertEqual(r.score, 0.86)

    def test_short_tokens_not_fuzzed(self):
        # 短 token(<4)不做模糊: Li/Lu 不算近似, 仅 Wang 对上(1/2)→ 不匹配。
        idx = _idx(["Li Wang", "Other Co"])
        r = idx.resolve_one("Lu Wang")
        self.assertEqual(r.state, "unmatched")

    def test_typo_in_company_token(self):
        # Innovations ↔ Innovation + J N 对上 → 模糊命中。
        idx = _idx(["J N CONSTRUCTION INNOVATION"])
        r = idx.resolve_one("J N Innovations")
        self.assertEqual(r.method, "fuzzy_token")

    def test_dissimilar_vendor_profile_skips_full_sequence_ratio(self):
        class UpperBoundReject:
            def __init__(self, *_args):
                pass

            def real_quick_ratio(self):
                return 1.0

            def quick_ratio(self):
                return 0.5

            def ratio(self):
                raise AssertionError("full ratio must not run below its upper-bound threshold")

        with patch.object(project_map, "SequenceMatcher", UpperBoundReject):
            score, method = VendorIndex._profile_score(
                {
                    "key": "alpha",
                    "acronym": "",
                    "words": {"alpha"},
                    "token_key": "alpha",
                },
                {
                    "key": "omega",
                    "acronym": "",
                    "words": {"omega"},
                    "token_key": "omega",
                },
            )

        self.assertEqual((score, method), (0.0, "fuzzy"))


class VendorFuzzyBlocklistTest(unittest.TestCase):
    def test_default_blocklist_suppresses_supereva(self):
        # Supereva Floors and Decor(承包商) 不该模糊到 Floor and Decor(零售) → 默认排除名单拦截。
        idx = _idx(["Floor and Decor"])
        r = VendorResolver(idx).resolve("Supereva Floors and Decor Inc")
        self.assertEqual(r.state, "unmatched")
        self.assertEqual(r.vendor_id, "")

    def test_default_blocklist_suppresses_geoengineering(self):
        idx = _idx(["Calgeotech Engineering Consultants, Inc."])
        r = VendorResolver(idx).resolve("GeoEngineering Consultants, Inc.")
        self.assertEqual(r.state, "unmatched")

    def test_non_blocked_fuzzy_still_works_via_resolver(self):
        idx = _idx(["Juan Carlos Alcaje Miralles"])
        r = VendorResolver(idx).resolve("Juan Carlos Alcanje")
        self.assertEqual(r.vendor_name, "Juan Carlos Alcaje Miralles")
        self.assertEqual(r.method, "fuzzy_token")

    def test_custom_block_token_added(self):
        idx = _idx(["Juan Carlos Alcaje Miralles"])
        r = VendorResolver(idx, fuzzy_block_tokens={"alcanje"}).resolve("Juan Carlos Alcanje")
        self.assertEqual(r.state, "unmatched")

    def test_blocklist_does_not_affect_exact(self):
        # 排除名单只拦模糊; 若 Supereva 本身是供应商, 精确匹配不受影响。
        idx = _idx(["Supereva Floors and Decor Inc"])
        r = VendorResolver(idx).resolve("Supereva Floors and Decor Inc")
        self.assertEqual(r.method, "exact_name")
        self.assertEqual(r.state, "confirmed")


class VendorStrictEvidenceTest(unittest.TestCase):
    def resolve(self, raw, names, *, aliases=()):
        from costflow.services.supplier_identity import supplier_resolver

        rows = [{"vendor_id": f"standard-{i}", "vendor_name": name,
                 "recognition_aliases": list(aliases) if i == 0 else []}
                for i, name in enumerate(names)]
        return supplier_resolver(rows, prefer_standard=True).resolve(raw)

    def test_partial_name_and_erased_qualifiers_are_not_identity_evidence(self):
        cases = [
            ("Lucio", "South San Lucio Refuse Company"),
            ("Al", "Morgan Al Chen"),
            ("Tao", "Tao-Valley Aggregate LLC"),
            ("East Canyon Collection and Recycling", "Canyon Recycling"),
            ("Bay Electrical Service", "Consolidated Electrical Distributors DBA Bay Area"),
            ("Cedar Tree Service", "Cedar Tree Company"),
            ("Stone Consulting LLC", "Stone Consulting Inc"),
        ]
        for raw, candidate in cases:
            with self.subTest(raw=raw):
                result = self.resolve(raw, [candidate])
                self.assertNotEqual(result.state, "confirmed")
                self.assertEqual(result.vendor_id, "")

    def test_specific_name_survives_plural_variant_and_generic_competitor(self):
        result = self.resolve("CX Garage Doors", ["CX Garage Door", "Garage Doors Incorporated"])
        self.assertEqual((result.state, result.vendor_id), ("confirmed", "standard-0"))
        self.assertEqual(result.vendor_name, "CX Garage Door")

    def test_safe_full_name_variants_keep_the_same_identity(self):
        cases = [
            ("Harbor Plumbing Supply Warehouse", "Harbor Plumbing Inc"),
            ("Golden Gate Inc", "Golden Gate Group Inc"),
            ("Example State Lumber + Showroom", "Example State Lumber"),
            ("BULKBUILD INC.", "Bulk Build Inc"),
            ("E.Rivas plbg", "E Rivas Plumbing Inc"),
            ("PG and E", "PG&E"),
            ("HARBOR LUMBER, INC.", "Harbor Lumber Inc"),
            ("Ｈａｒｂｏｒ Ｌｕｍｂｅｒ", "Harbor Lumber"),
            ("The Example State Lumber", "Example State Lumber"),
        ]
        for raw, candidate in cases:
            with self.subTest(raw=raw):
                result = self.resolve(raw, [candidate])
                self.assertEqual((result.state, result.vendor_id), ("confirmed", "standard-0"))
                self.assertEqual(result.raw_name, raw)

    def test_name_fragments_and_reordered_tokens_remain_candidates_without_aliases(self):
        # Original acbea review did not establish these as actual identities.
        cases = [('Zhao Lin', 'Lin Zhao'), ('Harbor Appliance', 'Harbor Home Appliance'), ('Example Prime', 'Example Business Prime'), ('Greenlab', 'Delta Environmental LLC (DBA Greenlab)'), ('Nate Lin', 'Orbit Electric (Nate Lin)')]
        for raw, standard in cases:
            with self.subTest(raw=raw):
                result = self.resolve(raw, [standard])
                self.assertEqual((result.state, result.vendor_id), ("suggested", ""))
                self.assertEqual(result.vendor_name, standard)
                alias = self.resolve(raw, [standard], aliases=[raw])
                self.assertEqual((alias.state, alias.method, alias.vendor_id),
                                 ("confirmed", "alias", "standard-0"))

    def test_unicode_alias_cannot_override_another_existing_literal_name(self):
        from costflow.services.supplier_identity import supplier_resolver

        rows = [
            {"vendor_id": "A", "vendor_name": "Other Supplier", "recognition_aliases": ["ALPHA"]},
            {"vendor_id": "B", "vendor_name": "ＡＬＰＨＡ"},
        ]
        for strict in (False, True):
            result = supplier_resolver(rows, prefer_standard=strict).resolve("ALPHA")
            self.assertEqual((result.state, result.vendor_id), ("confirmed", "B"))

    def test_unique_typo_with_full_distinctive_name_confirms(self):
        result = self.resolve("Example State Lumer", ["Example State Lumber"])
        self.assertEqual((result.state, result.vendor_id), ("confirmed", "standard-0"))
        self.assertEqual(result.vendor_name, "Example State Lumber")

    def test_explicit_unique_alias_still_confirms_despite_form_difference(self):
        result = self.resolve("Stone Consulting LLC", ["Stone Consulting Inc"], aliases=["Stone Consulting LLC"])
        self.assertEqual((result.state, result.method, result.vendor_id), ("confirmed", "alias", "standard-0"))

    def test_unrelated_legal_suffixes_cannot_hide_an_exact_supplemental_payee(self):
        from costflow.services.supplier_identity import supplier_resolver

        rows = [{"vendor_id": "A", "vendor_name": "Quarry Equipment LLC"},
                {"vendor_id": "B", "vendor_name": "Coastal Accounting LLC"},
                {"vendor_id": "C", "vendor_name": "Hearth Lighting Inc", "is_supplemental": True}]
        resolver = supplier_resolver(rows, prefer_standard=True)
        self.assertEqual(resolver.resolve("Hearth Lighting Inc").vendor_id, "C")
        self.assertEqual(resolver.resolve("Another Industry Inc").state, "unmatched")
        self.assertFalse(resolver.resolve("Quarry Equipment Inc").vendor_id)

    def test_trade_inflection_needs_complete_name_same_explicit_form_and_unique_identity(self):
        names = ["Harbor Builder Corporation", "Harbor West Builders Corporation"]
        self.assertEqual(self.resolve("Harbor Builders Corp", names).vendor_id, "standard-0")
        for raw in ("Harbor Builders", "Harbors Builders Corp"):
            self.assertEqual(self.resolve(raw, names).vendor_id, "standard-0")
        self.assertFalse(self.resolve("Harbor Builders LLC", names).vendor_id)
        collision = self.resolve("Harbor Builders Windows Inc", [
            "Harbor Builder Windows Inc", "Harbor Builders Window Inc"])
        self.assertEqual((collision.state, collision.vendor_id), ("ambiguous", ""))

    def test_currency_and_explicit_missing_markers_remain_observations_without_an_owner(self):
        for raw in ("800.00", "7,440.00", "$1,000.00", "8,000.00", "N/A"):
            result = self.resolve(raw, [raw], aliases=[raw])
            self.assertEqual((result.vendor_id, result.raw_name, result.state), ("", raw, "unmatched"))
        self.assertEqual(self.resolve("NA", ["n/a"], aliases=["NA"]).vendor_id, "")
        for literal in ("3D Signs LLC", "7-Eleven", "123.0"):
            self.assertEqual(self.resolve(literal, [literal]).vendor_id, "standard-0")

    def test_government_names_retain_complete_jurisdiction_and_verify_abbreviations(self):
        names = ["City of San Jose", "County of San Jose", "City of Los Altos", "City of Los Altos Hills",
                 "California Franchise Tax Board", "Other Franchise Tax Board"]
        for raw, index in [("San Jose City", 0), ("City of San José", 0), ("San Jose County", 1),
                           ("Los Altos City", 2), ("Los Altos Hills City", 3),
                           ("California Franchise Tax Board (CA FTB)", 4)]:
            self.assertEqual(self.resolve(raw, names).vendor_id, f"standard-{index}")
        for raw in ("San Jose City Utilities", "Los Altos Town", "California Franchise Tax Board (XY FTB)"):
            self.assertFalse(self.resolve(raw, names).vendor_id)

    def test_spelling_cannot_bypass_a_standard_candidate_for_the_same_supplemental_name(self):
        from costflow.services.supplier_identity import (
            observed_vendor_resolution,
            supplier_resolver,
        )

        rows = [{"vendor_id": "standard", "vendor_name": "Hale Wen"},
                {"vendor_id": "supplemental", "vendor_name": "Wen Hale", "is_supplemental": True}]
        resolver = supplier_resolver(rows, prefer_standard=True)
        for raw in ("Wen Hale", "WenHale"):
            result = observed_vendor_resolution({"payee": raw}, resolver)
            self.assertEqual((result.state, result.vendor_id, result.vendor_name),
                             ("suggested", "", "Wen Hale"))

    def test_complete_typography_and_retained_aliases_do_not_assign_generic_or_other_legal_entities(self):
        from costflow.services.supplier_identity import (
            observed_vendor_resolution,
            supplier_resolver,
        )

        rows = [{"vendor_id": "A", "vendor_name": "NorthHarbor of Oakland"},
                {"vendor_id": "B", "vendor_name": "North Harbor", "is_supplemental": True},
                {"vendor_id": "C", "vendor_name": "Hearth Mechanical"},
                {"vendor_id": "D", "vendor_name": "Hearth Mechanical Studio", "is_supplemental": True,
                 "recognition_aliases": ["Hearth Mechanical Studio, Inc."]}]
        resolver = supplier_resolver(rows, prefer_standard=True)
        self.assertEqual(resolver.resolve("NorthHarbor").vendor_id, "B")
        result = observed_vendor_resolution({"payee": "Hearth Mechanical Studio, Inc."}, resolver)
        self.assertEqual((result.vendor_name, result.vendor_id, result.state),
                         ("Hearth Mechanical Studio", "", "suggested"))


class SupplierImportIdentityTest(unittest.TestCase):
    def test_weak_name_without_stable_identity_requires_confirmation(self):
        from business_api.supplier_master import supplier_import_identities

        cursor = AsyncMock()
        cursor.fetchall.return_value = [{
            "vendor_id": "existing", "vendor_number": "VEN-1", "vendor_name": "Cedar Supply East",
            "is_deleted": 0, "recognition_aliases": [],
        }]
        with self.assertRaisesRegex(ValueError, "supplier_name_requires_confirmation"):
            asyncio.run(supplier_import_identities(cursor, [{"vendor_name": "Cedar Supply"}]))

    def test_existing_literal_identity_is_not_replaced_by_standard_alias(self):
        from business_api.supplier_master import supplier_import_identities

        cursor = AsyncMock()
        cursor.fetchall.return_value = [
            {"vendor_id": "A", "vendor_number": "VEN-1", "vendor_name": "Cedar Supply East",
             "is_deleted": 0, "recognition_aliases": ["Cedar Supply"]},
            {"vendor_id": "B", "vendor_number": "VEN-2", "vendor_name": "Cedar Supply",
             "is_deleted": 0, "recognition_aliases": []},
        ]
        result = asyncio.run(supplier_import_identities(cursor, [
            {"vendor_id": "B", "vendor_number": "VEN-2", "vendor_name": "Cedar Supply"},
        ]))
        self.assertEqual(result, [("B", "VEN-2", "Cedar Supply")])


def test_supplemental_names_do_not_override_standard_supplier_candidates():
    from copy import deepcopy

    from costflow.services.supplier_identity import supplier_resolver

    standards = [
        {"vendor_id": "V-LUMBER", "vendor_name": "Example State Lumber"},
        {"vendor_id": "V-REPRO", "vendor_name": "Example State Reprog"},
    ]
    for name, expected in (
        ("Example State Lumber + Showroom", ("confirmed", "supplier_name_evidence", "V-LUMBER")),
        ("The Example State Lumber", ("confirmed", "normalized", "V-LUMBER")),
        ("Example State Lumer", ("confirmed", "supplier_name_evidence", "V-LUMBER")),
        ("Example State", ("ambiguous", "tokens", "")),
    ):
        rows = standards + [{"vendor_id": "supplement", "vendor_name": name,
                             "is_supplemental": True}]
        before = deepcopy(rows)
        result = supplier_resolver(rows, prefer_standard=True).resolve(name)
        assert (result.state, result.method, result.vendor_id) == expected
        assert rows == before  # Index selection never edits the retained master records.


def test_standard_preference_does_not_match_inside_an_unrelated_word():
    from costflow.services.supplier_identity import supplier_resolver

    rows = [{"vendor_id": "standard", "vendor_name": "Example Lumber"},
            {"vendor_id": "retained-an", "vendor_name": "An", "is_supplemental": True},
            {"vendor_id": "retained-tri", "vendor_name": "Tri", "is_supplemental": True}]
    resolver = supplier_resolver(rows, prefer_standard=True)
    for name in ("Airport Appliance", "Arias Electric Inc."):
        assert resolver.resolve(name).vendor_id not in {"retained-an", "retained-tri"}
    assert resolver.resolve("An").vendor_id == "retained-an"


def test_standard_preference_compares_contains_with_specific_profile():
    from costflow.services.supplier_identity import supplier_resolver

    rows = [{"vendor_id": "broad", "vendor_name": "Example"},
            {"vendor_id": "specific", "vendor_name": "Example Business Prime"},
            {"vendor_id": "supplement", "vendor_name": "Example Prime", "is_supplemental": True}]
    result = supplier_resolver(rows, prefer_standard=True).resolve("Example Prime")
    assert (result.state, result.vendor_id) == ("confirmed", "broad")
    assert supplier_resolver(rows).resolve("Example Prime").vendor_id == "supplement"


def test_strict_contains_and_legacy_identity_do_not_share_cached_results():
    vendors = [Vendor(vendor_id="retained", name="An")]
    legacy = VendorResolver(VendorIndex(vendors, strict_contains=False))
    strict = VendorResolver(VendorIndex(vendors, strict_contains=True))
    assert legacy.resolve("Airport Appliance").vendor_id == "retained"
    assert strict.resolve("Airport Appliance").vendor_id == ""
    assert legacy.resolve("Airport Appliance").vendor_id == "retained"


def test_standard_suggestion_does_not_fall_through_to_another_supplement():
    from costflow.services.supplier_identity import supplier_resolver

    rows = [{"vendor_id": "standard", "vendor_name": "Juan Carlos Alcaje Miralles"},
            {"vendor_id": "original", "vendor_name": "Juan Carlos Alcanje", "is_supplemental": True},
            {"vendor_id": "other", "vendor_name": "Juan Carlos Alcanje Team Member", "is_supplemental": True}]
    result = supplier_resolver(rows, prefer_standard=True).resolve("Juan Carlos Alcanje")
    assert (result.state, result.method, result.vendor_id) == ("suggested", "fuzzy_token", "")
    assert supplier_resolver(rows).resolve("Juan Carlos Alcanje").vendor_id == "original"


def test_standard_priority_does_not_assign_from_initials_or_spelling_score_alone():
    from costflow.services.supplier_identity import supplier_resolver

    for raw, standard in [("n", "NORTHBITS INC"), ("HVAC Example", "HE Inc"), ("Dan Example", "Dang Example")]:
        rows = [{"vendor_id": "standard", "vendor_name": standard},
                {"vendor_id": "original", "vendor_name": raw, "is_supplemental": True}]
        result = supplier_resolver(rows, prefer_standard=True).resolve(raw)
        assert result.vendor_id != "standard"
        if result.vendor_id:
            # No eligible standard candidate: the retained exact identity remains itself.
            assert (result.vendor_id, result.vendor_name, result.method) == ("original", raw, "exact_name")
        else:
            assert result.state == "suggested"
        assert supplier_resolver(rows).resolve(raw).vendor_id == "original"


def test_unrelated_supplement_and_retained_rename_alias_still_resolve():
    from costflow.services.supplier_identity import supplier_resolver

    rows = [
        {"vendor_id": "V-LUMBER", "vendor_name": "Example State Lumber"},
        {"vendor_id": "supplement", "vendor_name": "Canonical Plumbing",
         "is_supplemental": True, "recognition_aliases": ["New Plumber"]},
    ]
    result = supplier_resolver(iter(rows), prefer_standard=True).resolve("New Plumber")
    assert (result.state, result.method, result.vendor_id) == ("confirmed", "alias", "supplement")
    assert supplier_resolver(rows, prefer_standard=True).resolve("Canonical Plumbing").vendor_id == "supplement"


def test_suggestion_owner_policy_does_not_leak_through_shared_memo():
    index = VendorIndex([Vendor("V0", "Example State Lumber")], strict_contains=False)
    raw = "Example State Lumer"
    ordinary = VendorResolver(index)
    candidate = ordinary.resolve(raw)
    assert candidate.state == "suggested" and candidate.vendor_id
    guarded = VendorResolver(index, unconfirmed_names={raw}).resolve(raw)
    assert (guarded.state, guarded.vendor_id, guarded.vendor_name) == (
        "suggested", "", candidate.vendor_name)
    assert ordinary.resolve(raw).vendor_id == candidate.vendor_id
    assert VendorResolver(index, unconfirmed_names={"Different payee"}).resolve(raw).vendor_id == candidate.vendor_id
    confirmed_alias = VendorResolver(index, aliases={raw: candidate.vendor_id}, unconfirmed_names={raw}).resolve(raw)
    assert (confirmed_alias.state, confirmed_alias.method, confirmed_alias.vendor_id) == (
        "confirmed", "alias", candidate.vendor_id)


def test_standard_alias_confirms_flow_without_replacing_supplement_import_identity():
    from costflow.services.supplier_identity import supplier_resolver

    rows = [
        {"vendor_id": "standard-A", "vendor_name": "Example State Lumber",
         "recognition_aliases": ["Example State Lumer"]},
        {"vendor_id": "supplement-B", "vendor_name": "Example State Lumer", "is_supplemental": True},
    ]
    flow = supplier_resolver(rows, prefer_standard=True).resolve("Example State Lumer")
    assert (flow.state, flow.method, flow.vendor_id) == ("confirmed", "alias", "standard-A")
    imported = supplier_resolver(rows).resolve("Example State Lumer")
    assert (imported.state, imported.method, imported.vendor_id) == ("confirmed", "exact_name", "supplement-B")


if __name__ == "__main__":
    unittest.main()
