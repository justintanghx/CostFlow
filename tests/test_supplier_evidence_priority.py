import unittest

from costflow.services import supplier_identity as m


def row(i, n, s=False, a=()):
    return dict(vendor_id=i, vendor_name=n, is_supplemental=s, recognition_aliases=list(a))


class Tests(unittest.TestCase):
    def test_payment_contact_and_instruction_are_not_additional_merchants(self):
        label = "For Records Only Zelle: Vincent May 202 555 0123"
        resolver = m.supplier_resolver([
            row("person", "Vincent May"), row("imported", label, True),
            row("card", "Company Card", True), row("other", "May Vincent", True),
        ], prefer_standard=True)
        for value in [label, "(202) 555-0123 Vincent May", "May Vincent",
                      "Pay to: Vincent May. Zelle: example@example.org"]:
            result = resolver.resolve(value)
            self.assertEqual(result.raw_name, value)
            self.assertEqual(result.vendor_id, "person", value)
        for value in ["Zelle 2025550123", "Company Card", "见明细", "工地卡付款"]:
            self.assertFalse(resolver.resolve(value).vendor_id)
            self.assertFalse(m._payee_label(value))
        both = m.supplier_resolver([row("a", "Vincent May"), row("b", "May Vincent")], prefer_standard=True)
        self.assertEqual(both.resolve("May Vincent").vendor_id, "b")
        self.assertEqual(m._payee_label("Paul Cole and Jay Lee"), "Paul Cole and Jay Lee")

    def test_trade_words_allow_minor_errors_without_merging_legal_forms(self):
        pairs = [
            ("Green Tree Managemant", "Green Tree Management"),
            ("R Engineering Concultants Inc.", "R Engineering Consultants Inc."),
            ("Vista Arborist Services LL", "Vista Arborists Services LLC"),
            ("Pacific Building Sup", "Pacific Building Supply"),
        ]
        captions = m.unlisted_supplier_captions([name for pair in pairs for name in pair])
        for left, right in pairs:
            self.assertEqual(captions[left], captions[right])
        self.assertNotEqual(m._unlisted_spelling_key("Vista Arborist Services LLC"),
                            m._unlisted_spelling_key("Vista Arborist Services Inc."))

    def test_attested_trade_stems_and_short_reversed_names(self):
        resolver = m.supplier_resolver([
            row("merchant", "88 Lumber & Hardware", True), row("old", "88 Lumber", True),
            row("brand", "Aquiva Coast (Aquiva Inc.)dba Serena Bath & Shower"),
            row("installer", "BSI - Best Stone Tile Installation Inc"),
            row("owner", "Bin He"), row("company", "BMP Solutions", True),
        ], prefer_standard=True)
        for value, key in [("88 Lumber", "merchant"), ("88 Lumber & Hardwar", "merchant"),
                           ("AquivaCoast", "brand"), ("Best Stone Installer", "installer"),
                           ("BSI -Best stone tile installer Inc", "installer"),
                           ("He Bin", "owner"), ("BMP Solutions Michelle Moris", "company")]:
            self.assertEqual(resolver.resolve(value).vendor_id, key, value)

    def test_record_only_requires_a_unique_directory_merchant(self):
        from costflow.integrations.source_flow_evidence import _recorded_payee

        resolver = m.supplier_resolver([row("one", "Sample Shop"), row("two", "Local Store")],
                                      prefer_standard=True)
        self.assertEqual(_recorded_payee("For record only - Sample Shop materials", resolver), "Sample Shop")
        self.assertEqual(_recorded_payee("For record only - Sample Shop, Local Store", resolver), "")
        self.assertEqual(_recorded_payee("For record only - refund", resolver), "")

    def test_memberships_use_the_same_merchant(self):
        resolver = m.supplier_resolver([
            row("store", "Meridian"),
            row("plan", "Meridian Business Prime"),
        ], prefer_standard=True)
        for raw in ("Meridian Prime", "Meridian Business Prime", "Meridian"):
            self.assertEqual(resolver.resolve(raw).vendor_id, "store")

    def test_trade_name_order_and_vendor_label_preserve_source(self):
        resolver = m.supplier_resolver([
            row("owner", "Hefei Wu (WAWJ Construction)"),
            row("old", "WAWJ Construction (Don't Use)"),
            row("short", "WAWJ", True),
            row("other", "Haifeng Wu"),
            row("shop", "Office Equipment"),
        ], prefer_standard=True)
        for raw in ("Hefei", "Wu Hefei", "Wu Heifei", "Wuhefei", "hefei wu(wawj)",
                    "WAWJ", "WAWJ Construction", "VEN0123 Hefei Wu"):
            result = resolver.resolve(raw)
            self.assertEqual(result.raw_name, raw)
            self.assertEqual(result.vendor_id, "owner", raw)
        self.assertEqual(resolver.resolve("Haifeng Wu").vendor_id, "other")
        self.assertNotEqual(resolver.resolve("Wuhefei, Smith").vendor_id, "owner")
        self.assertEqual(resolver.resolve("VEN-1234 Office Equipment").vendor_id, "shop")
        self.assertEqual(resolver.resolve("VEN1234 Unlisted Studio").unlisted_name, "Unlisted Studio")

    def test_separate_joint_payee_and_conflicting_trade(self):
        resolver = m.supplier_resolver([
            row("one", "Roger May (ABCD Construction)"),
            row("two", "Lance May (ABCD Construction)"),
        ], prefer_standard=True)
        self.assertFalse(resolver.resolve("ABCD").vendor_id)
        names = ["Jan May and Jim May", "Jim May and Jan May", "Jan May"]
        captions = m.unlisted_supplier_captions(names)
        self.assertEqual(captions[names[0]], captions[names[1]])
        self.assertNotEqual(captions[names[0]], captions[names[2]])

    def test_attested_complete_forms_and_conflicting_candidates(self):
        rows = [
            row("hvac", "Bluefficient"),
            row("written", "Blueficient", True),
            row("district", "Campbell Union Elementary School District"),
            row("district-other", "Campbell Union High School District"),
            row("worker", "Miguel Fernandez"),
            row("typo", "Miguel Fernandrz", True),
            row("person-a", "Chris Cong", True),
            row("person-b", "Chris Tran", True),
            row("paint", "California Paint Company"),
            row("painting", "California Painting"),
        ]
        resolver = m.supplier_resolver(rows, prefer_standard=True)
        for raw, owner in [
            ("Blueficient", "hvac"),
            ("Campbell Union Elem School District", "district"),
            ("Miguel Fernandrz", "worker"),
            ("Chris Cong", "person-a"),
            ("Chris Tran", "person-b"),
            ("California Painting", "painting"),
            ("California Paint Company", "paint"),
        ]:
            self.assertEqual(resolver.resolve(raw).vendor_id, owner, raw)

    def test_directory_forms_keep_currency_and_distinct_people_unbound(self):
        rows = [
            row("shop", "Eden Appliance"),
            row("other", "Eden Appliance Repairs"),
            row("first", "Minh Lu", True),
            row("second", "Minh Luu", True),
            row("senior", "Antonio Sr", True),
            row("junior", "Antonio Jr", True),
        ]
        resolver = m.supplier_resolver(rows, prefer_standard=True)
        self.assertNotEqual(
            resolver.resolve("Minh Lu").vendor_id, resolver.resolve("Minh Luu").vendor_id
        )
        self.assertFalse(resolver.resolve("Antonio").vendor_id)
        self.assertFalse(resolver.resolve("8,000.00").vendor_id)

    def test_standard_observation_annotations_and_attested_brand_errors(self):
        directory = [
            row("brand", "Rufficient"),
            row("spelling", "Ruficient", True),
            row("typo", "Ruificient", True),
            row("other", "Proficient Contracting"),
            row("merchant", "Fairview Electric,LLC"),
            row("trade", "Perry F Electric Inc."),
            row("short", "Perry Electric", True),
            row("association", "CA Builders（Bay Area Construction Association）"),
        ]
        resolver = m.supplier_resolver(directory, prefer_standard=True)
        for raw, uid in [
            ("Ruificient", "brand"),
            ("Fairview Electric LLC (Owner LLC)", "merchant"),
            ("Fairview Electric LLC-1099", "merchant"),
            ("Perry Electric", "trade"),
            ("Construction Asscociation of the Bay Area", "association"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(resolver.resolve(raw).vendor_id, uid)
        self.assertNotEqual(resolver.resolve("Proficient Contracting").vendor_id, "brand")
        self.assertNotEqual(
            resolver.resolve("Fairview Electric Inc. (Owner LLC)").vendor_id, "merchant"
        )

    def test_lexical_correction_keeps_possible_brands_distinct(self):
        names = ["Evergreen Warmhouse", "Evergreen Warehouse", "Stone Installed", "Stone Installer"]
        self.assertEqual(m.unlisted_supplier_captions(names), {name: name for name in names})

    def test_numeric_directory_identity_does_not_authorize_numeric_source_text(self):
        resolver = m.supplier_resolver([row("processor", "76"), row("project", "1697")], prefer_standard=True)
        for number in ["76", "1697"]:
            self.assertTrue(resolver.resolve(number).vendor_id)
            for source in ["payment_lark", "ramp"]:
                actual = m.observed_vendor_resolution({"payee": number, "source_key": source}, resolver)
                self.assertFalse(actual.vendor_id)
                self.assertFalse(actual.vendor_name)

    def test_merchant_location_is_not_a_civic_name(self):
        directory = [
            row("merchant", "Atlas Rentals"),
            row("branch", "Atlas Rentals Redwood City", True),
            row("city", "City of Redwood City"),
        ]
        resolver = m.supplier_resolver(directory, prefer_standard=True)
        self.assertEqual(resolver.resolve("Atlas Rentals Redwood City").vendor_id, "merchant")
        self.assertEqual(resolver.resolve("City of Redwood City").vendor_id, "city")

    def test_short_payee_with_competing_catalog_extensions(self):
        directory = [
            row("hauler", "Metro State Hauling", True),
            row("lumber", "Metro State Lumber", True),
            row("printer", "Metro State Reprographics"),
            row("payee", "Metro State", True),
            row("power", "River City Utilities"),
            row("agency", "City of River City"),
        ]
        resolver = m.supplier_resolver(directory, prefer_standard=True)
        for caption in ("Metro State", "River City"):
            with self.subTest(caption=caption):
                recognized = m.observed_vendor_resolution({"payee": caption}, resolver)
                self.assertEqual(recognized.vendor_name, caption)
                self.assertFalse(recognized.vendor_id)

    def test_auto_alias_does_not_override_standard_suggestion(self):
        r = m.supplier_resolver(
            [
                row("A", "Acme Plumbing Services"),
                row("B", "Different Legal Entity", True, ["Acme Plumbing"]),
            ],
            prefer_standard=True,
        ).resolve("Acme Plumbing")
        self.assertEqual((r.state, r.vendor_id), ("suggested", ""))
        self.assertEqual(r.raw_name, "Acme Plumbing")

    def test_supplemental_normalized_name_does_not_override_standard_suggestion(self):
        r = m.supplier_resolver(
            [row("A", "Acme Plumbing Services"), row("B", "Acme Plumbing LLC", True)],
            prefer_standard=True,
        ).resolve("Acme Plumbing, LLC")
        self.assertEqual((r.state, r.vendor_id), ("suggested", ""))
        self.assertEqual(r.raw_name, "Acme Plumbing, LLC")

    def test_supplemental_aliases_do_not_replace_standard_suggestion(self):
        r = m.supplier_resolver(
            [
                row("A", "Acme Plumbing Services"),
                row("B", "Something Else", True, ["Acme Plumbing"]),
                row("C", "Third Entity", True, ["Acme Plumbing"]),
            ],
            prefer_standard=True,
        ).resolve("Acme Plumbing")
        self.assertEqual((r.state, r.vendor_id), ("suggested", ""))

    def test_exact_vs_alias_conflict(self):
        r = m.supplier_resolver(
            [row("A", "ABC"), row("B", "Other Company", True, ["ABC"])], prefer_standard=True
        ).resolve("ABC")
        self.assertEqual((r.state, r.vendor_id), ("confirmed", "A"))

    def test_no_weak_upgrade(self):
        r = m.supplier_resolver(
            [row("A", "Acme Plumbing Services"), row("B", "Unrelated", True)], prefer_standard=True
        ).resolve("Acme Plumbing")
        self.assertNotEqual(r.state, "confirmed")
        self.assertEqual(r.vendor_id, "")

    def test_default_unchanged(self):
        r = m.supplier_resolver(
            [row("A", "ABC"), row("B", "Other Company", True)], prefer_standard=False
        ).resolve("ABC")
        self.assertEqual((r.state, r.vendor_id), ("confirmed", "A"))

    def test_pure_standard_unchanged(self):
        rows = [row("A", "Acme Plumbing Services"), row("B", "Other Company", False, ["Acme"])]
        for token, expected in [
            ("Acme", ("confirmed", "B")),
            ("Acme Plumbing", ("suggested", "")),
            ("Unknown", ("unmatched", "")),
        ]:
            result = m.supplier_resolver(rows, prefer_standard=True).resolve(token)
            self.assertEqual((result.state, result.vendor_id), expected)

    def test_pure_supplemental_unchanged(self):
        rows = [row("A", "Acme Plumbing Services", True), row("B", "Other Company", True, ["Acme"])]
        for token, expected in [
            ("Acme", ("confirmed", "B")),
            ("Acme Plumbing", ("suggested", "")),
            ("Unknown", ("unmatched", "")),
        ]:
            result = m.supplier_resolver(rows, prefer_standard=True).resolve(token)
            self.assertEqual((result.state, result.vendor_id), expected)


if __name__ == "__main__":
    unittest.main()


def test_desktop_contract_uses_the_authoritative_directory_and_keeps_manual_choices():
    from costflow.services.business_api_read_models import _vendors_from_envelope
    from costflow.services.supplier_directory import contract_supplier, supplier_resolver_from_index

    items = [
        row("active", "Hefei Wu (WAWJ Construction)", a=("Original Payee",)),
        row("old", "WAWJ", True),
    ]
    index = _vendors_from_envelope({"payload": items})
    resolver = supplier_resolver_from_index(index)
    names = {v.vendor_id: v.name for v in index.all}
    head = {"id": "c", "vendor_id": "old", "vendor_name": "WAWJ"}
    assert resolver.resolve("Original Payee").vendor_id == "active"
    assert contract_supplier(head, resolver, names, {}) == (names["active"], "active", "confirmed")
    assert contract_supplier(head, resolver, names, {"c": "old"}) == ("WAWJ", "old", "user")
    assert contract_supplier(head, resolver, names, {"c": ""}) == ("", "", "user")
    assert head["vendor_name"] == "WAWJ"


def test_substring_or_same_caption_with_different_authority_cannot_deduct_contract():
    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts

    contract = LedgerContract("c", vendor="Stone Construction", vendor_id="construction",
                              project="p", lines=[("01-01-0001", 100)])
    for name, uid in [("Stone", ""), ("Stone Construction", "another")]:
        leaf = LeafKey("f", code="01-01-0001", project="p", vendor=name, vendor_id=uid, amount=10)
        assert not match_contracts([leaf], [contract]).contracts_by_row


def test_legacy_contract_keeps_observed_cell_across_directory_renames():
    from costflow.services.supplier_directory import source_contract_supplier

    head = {"vendor_name": "Original Payee", "vendor_id": "old"}
    raw = {"fields": {"bidder": "Original Payee"}}
    packet = {"source_contract": {"supplier_key": "old"}, "raw_record": raw,
              "display": {"vendor_name": "Original Payee"}}
    for uid, caption in [("A", "Alpha Electric"), ("B", "Bravo Plumbing")]:
        resolver = m.supplier_resolver([row(uid, caption, a=("Original Payee",))], prefer_standard=True)
        name, identity, packet = source_contract_supplier(head, packet, resolver)
        assert (name, identity) == (caption, uid)
        assert packet["raw_record"] == raw
        assert packet["source_supplier"]["name"] == "Original Payee"
        head.update(vendor_name=name, vendor_id=identity)
        assert source_contract_supplier(head, packet, resolver)[2] is packet


def test_ordinary_contract_supplier_honors_directory_number_and_conflicting_evidence():
    from costflow.services.supplier_directory import resolve_ordinary_contract_supplier

    catalog = [{**row("primary", "North Coast Electric"), "vendor_number": "VEN1234"}]
    resolver = m.supplier_resolver(catalog, prefer_standard=True)
    assert resolve_ordinary_contract_supplier("VEN1234", resolver) == (
        "North Coast Electric", "primary", "confirmed"
    )
    catalog.append({**row("other", "Coast Plumbing"), "vendor_number": "VEN1234"})
    resolver = m.supplier_resolver(catalog, prefer_standard=True)
    assert resolve_ordinary_contract_supplier("VEN1234", resolver) == ("VEN1234", "", "ambiguous")
