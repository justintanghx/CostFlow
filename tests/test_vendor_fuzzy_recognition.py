"""修复批2·条11 后续(owner 2026-06-15「开启强化识别」): 供应商识别容忍单 token 拼写小误差,
但不误并不同实体, 且精确匹配永远优先, 排除名单永久拦截已知误并。"""

import unittest
from unittest.mock import patch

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
        self.assertEqual(r.score, 1.0)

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


def test_supplemental_names_do_not_override_standard_supplier_candidates():
    from copy import deepcopy

    from costflow.services.supplier_identity import supplier_resolver

    standards = [
        {"vendor_id": "V-LUMBER", "vendor_name": "Example State Lumber"},
        {"vendor_id": "V-REPRO", "vendor_name": "Example State Reprog"},
    ]
    for name, expected in (
        ("Example State Lumber + Showroom", ("confirmed", "contains", "V-LUMBER")),
        ("The Example State Lumber", ("confirmed", "contains", "V-LUMBER")),
        ("Example State Lumer", ("suggested", "fuzzy_token", "")),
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
    assert supplier_resolver(rows, prefer_standard=True).resolve("Example Prime").vendor_id == "specific"
    assert supplier_resolver(rows).resolve("Example Prime").vendor_id == "supplement"


def test_strict_contains_and_legacy_identity_do_not_share_cached_results():
    vendors = [Vendor(vendor_id="retained", name="An")]
    legacy = VendorResolver(VendorIndex(vendors))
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
        assert result.vendor_id == ""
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
    index = _idx(["Example State Lumber"])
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
