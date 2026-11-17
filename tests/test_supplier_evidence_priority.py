import unittest

from costflow.services import supplier_identity as m


def row(i, n, s=False, a=()):
    return dict(vendor_id=i, vendor_name=n, is_supplemental=s, recognition_aliases=list(a))


class Tests(unittest.TestCase):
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
