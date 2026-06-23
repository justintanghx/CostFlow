import unittest

from costflow.project_map import (
    Project,
    ProjectIndex,
    ProjectResolver,
    expanded_address_cores,
    normalize_address_core,
)


def make_index():
    return ProjectIndex(
        [
            Project("S0069-00", "1152 & 1172 Pierce St", door_number="1152", is_parent=True),
            Project(
                "S0069-01",
                "1152 Pierce St Child",
                door_number="1152",
                is_parent=False,
                parent_id="S0069-00",
            ),
            Project("S1000-00", "2 Lowery Drive", door_number="2", is_parent=True),
            Project("S2000-00", "9 Oak Avenue", door_number="9", is_parent=True),
            Project("S3000-00", "9 Oak Street", door_number="9", is_parent=True),
            Project("S4000-00", "Hidden Door Project", door_number="77", is_parent=True),
        ]
    )


class ProjectFamilyCollapseTest(unittest.TestCase):
    def test_parent_with_children_collapses_to_parent_not_ambiguous(self):
        # 同门牌号的 父 + -00 + 子项目 → 视为一个项目家族，识别到父项目(不标多义)。
        idx = ProjectIndex(
            [
                Project("S0069", "20860 McClellan Rd", door_number="20860", is_parent=True),
                Project("S0069-00", "20860 McClellan Rd - H", door_number="20860", is_parent=True),
                Project(
                    "S0069-01", "20860 McClellan Rd - LOT01", door_number="20860", is_parent=False
                ),
                Project(
                    "S0069-02", "20860 McClellan Rd - LOT02", door_number="20860", is_parent=False
                ),
            ]
        )
        m = idx.resolve_one("20860")
        self.assertIsNotNone(m.matched)
        self.assertEqual(m.matched.project_id, "S0069")
        self.assertFalse(m.ambiguous)

    def test_different_projects_same_door_stay_ambiguous(self):
        idx = ProjectIndex(
            [
                Project("S0100", "1343 Poplar", door_number="1343", is_parent=True),
                Project("S0200", "1343 Encina", door_number="1343", is_parent=True),
            ]
        )
        self.assertTrue(idx.resolve_one("1343").ambiguous)

    def test_fuzzy_respects_door_number_boundary(self):
        # bug D5(owner 2026-06-23): 门牌号是首要条件。同街道(Hampton)但门牌号不同(1381 vs 1374)
        # 绝不能模糊匹配成同一项目 → 留未识别(不擅自归错项目)。
        idx = ProjectIndex(
            [
                Project(
                    "S0239",
                    "1374 Hampton Dr. Sunnyvale, CA 94087",
                    door_number="1374",
                    is_parent=True,
                ),
            ]
        )
        m = idx.resolve_one("1381 Hampton")
        self.assertIsNone(m.matched, f"门牌号不符却误配到 {m.matched}")
        # 同门牌号仍能匹配。
        self.assertIsNotNone(idx.resolve_one("1374 Hampton").matched)


class ProjectMapTest(unittest.TestCase):
    def test_normalize_address_core_compacts_to_door_street_suffix(self):
        self.assertEqual(normalize_address_core("2 Lowery Drive, Atherton CA 94027"), "2 lowery dr")
        self.assertEqual(normalize_address_core("2 Lowery Dr. Unit B"), "2 lowery dr")

    def test_expanded_address_cores_include_split_door_variants(self):
        self.assertEqual(
            expanded_address_cores("1152 & 1172 Pierce St"),
            ["1152 & 1172 pierce st", "1152 pierce st", "1172 pierce st"],
        )

    def test_resolve_exact_child_id_collapses_to_parent(self):
        match = make_index().resolve_one("S0069-01")

        self.assertTrue(match.is_matched)
        self.assertEqual(match.raw_match.project_id, "S0069-01")
        self.assertEqual(match.matched.project_id, "S0069-00")
        self.assertEqual(match.method, "exact_id")

    def test_resolve_normalized_address_match(self):
        match = make_index().resolve_one("2 Lowery Dr Atherton")

        self.assertTrue(match.is_matched)
        self.assertEqual(match.matched.project_id, "S1000-00")
        self.assertEqual(match.method, "norm_core")

    def test_resolve_ambiguous_door_number(self):
        match = make_index().resolve_one("9")

        self.assertFalse(match.is_matched)
        self.assertEqual(match.method, "door")
        self.assertEqual({p.project_id for p in match.ambiguous}, {"S2000-00", "S3000-00"})

    def test_project_resolver_alias_ignore_and_suggested_door(self):
        index = make_index()
        resolver = ProjectResolver(
            index, aliases={"custom lowery": "S1000-00"}, ignores={"skip me"}
        )

        self.assertEqual(resolver.resolve_token("custom lowery").state, "confirmed")
        self.assertEqual(resolver.resolve_token("skip me").state, "ignored")
        res = resolver.resolve_token("77")
        self.assertEqual(res.state, "suggested")
        self.assertEqual(res.project_id, "S4000-00")


if __name__ == "__main__":
    unittest.main()
