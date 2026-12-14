import unittest
from unittest.mock import patch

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
    def test_named_street_and_lot_require_same_independent_part(self):
        resolver = ProjectResolver(ProjectIndex([
            Project("parent", "N Capitol Ave, San Jose"),
            Project("lot2", "N Capitol Ave Lot 2 / 2720 Gay Avenue"),
            Project("lot3", "N Capitol Ave Lot 3 / 148 N Capitol"),
            Project("unit3", "N Capitol Ave Unit 3"),
        ]))
        self.assertEqual(resolver.resolve_token("N. Capitol Ave. - Lot #3").project_id, "lot3")
        self.assertEqual(resolver.resolve_token("N. Capitol Avenue Unit #3").project_id, "unit3")
        self.assertFalse(resolver.resolve_token("N Capitol Avenue - Lot #4").project_id)

    def test_exact_duplicate_name_across_project_families_is_ambiguous(self):
        first = Project("uuid-a", "LOT 1", is_parent=True, project_number="S0143-01")
        second = Project("uuid-b", "LOT 1", is_parent=True, project_number="S0247-01")

        match = ProjectIndex([first, second]).resolve_one("LOT 1")
        resolution = ProjectResolver(ProjectIndex([first, second])).resolve_token("LOT 1")

        self.assertIsNone(match.matched)
        self.assertEqual(match.method, "exact_name")
        self.assertEqual({project.project_id for project in match.ambiguous}, {"uuid-a", "uuid-b"})
        self.assertEqual(resolution.state, "ambiguous")
        self.assertEqual(
            {project.project_id for project in resolution.candidates},
            {"uuid-a", "uuid-b"},
        )

    def test_exact_duplicate_name_within_one_number_family_is_ambiguous(self):
        parent = Project("uuid-parent", "Shared Site", is_parent=True, project_number="S0143")
        child = Project(
            "uuid-child",
            "Shared Site",
            is_parent=False,
            parent_id="uuid-parent",
            project_number="S0143-01",
        )

        match = ProjectIndex([parent, child]).resolve_one("Shared Site")

        self.assertIsNone(match.matched)
        self.assertEqual(
            {project.project_id for project in match.ambiguous},
            {"uuid-parent", "uuid-child"},
        )

    def test_normalized_hits_keep_2_1_27_master_order_without_exact_preemption(self):
        projects = [
            Project(
                "S0205",
                "399 N Capitol Ave, San Jose, CA 95133",
                door_number="399",
                is_parent=True,
            ),
            Project(
                "S0143",
                "N Capitol Ave, San Jose, CA 95127",
                is_parent=True,
            ),
        ]
        hits = ProjectIndex(projects)._normalized_core_hits("N Capitol Ave, San Jose")

        self.assertEqual([project.project_id for project in hits], ["S0205", "S0143"])

    def test_equal_fuzzy_scores_across_project_families_stay_ambiguous(self):
        first = Project(
            "uuid-a", "Alpha Development East", is_parent=True, project_number="S1000"
        )
        second = Project(
            "uuid-b", "Alpha Development West", is_parent=True, project_number="S2000"
        )
        index = ProjectIndex([first, second])

        match = index.resolve_one("Alfa Develop")
        resolution = ProjectResolver(index).resolve_token("Alfa Develop")

        self.assertIsNone(match.matched)
        self.assertEqual(match.method, "fuzzy")
        self.assertAlmostEqual(match.score, 0.75)
        self.assertEqual({project.project_id for project in match.ambiguous}, {"uuid-a", "uuid-b"})
        self.assertEqual(resolution.project_id, "")
        self.assertEqual(resolution.method, "fuzzy")
        self.assertEqual(resolution.state, "ambiguous")

    def test_cross_family_substring_hits_do_not_prefer_the_only_parent(self):
        parent = Project("uuid-a", "Alpha Project Main", is_parent=True, project_number="S1000")
        other_family_child = Project(
            "uuid-b-child",
            "Alpha Project Annex",
            is_parent=False,
            project_number="S2000-01",
        )

        match = ProjectIndex([parent, other_family_child]).resolve_one("Alpha Project")

        self.assertIsNone(match.matched)
        self.assertEqual(match.method, "exact_name")
        self.assertEqual(
            {project.project_id for project in match.ambiguous},
            {"uuid-a", "uuid-b-child"},
        )

    def test_same_door_number_family_stays_ambiguous(self):
        # 项目编号仅用于显示；同门牌号的多条项目仍须由项目名称消歧。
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
        self.assertIsNone(m.matched)
        self.assertEqual(
            {project.project_id for project in m.ambiguous},
            {"S0069", "S0069-00", "S0069-01", "S0069-02"},
        )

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

    # ---- ★Owner 2026-06-24 铁律(项目名称识别·门牌号严格匹配) 守卫 -----------
    # a67de51 D5 只修了 Step 4 fuzzy 与 Step 2.5 主循环, 漏了 Step 2.5 fuzzy 回退 + Step 2 substring
    # → 11893 被误识到 11891 / 1232 Fieldgate 被误识到 234 Kirk。本批补漏 + 守卫"多门牌号项目仍能
    # 正确识别"(1348 Miller → 1334 & 1348 Miller Ave)与"别名表不被门牌号闸越权"。

    def test_normalized_fuzzy_fallback_respects_door_number(self):
        # owner case 1 真因: rapidfuzz WRatio("11893 berlyn dove ct", "11891 berlyn dove ct")
        # 仅差一位数字 → 极高分, 旧代码经 Step 2.5 fuzzy 回退(line 455)无门牌号闸 → 误识到 11891。
        idx = ProjectIndex(
            [
                Project(
                    "S1234-00",
                    "11891 Berlyn Dove Ct, Jurupa",
                    door_number="11891",
                    is_parent=True,
                ),
            ]
        )
        m = idx.resolve_one("11893 Berlyn Dove Ct")
        self.assertIsNone(m.matched, f"门牌号 11893≠11891 严禁经 fuzzy 回退误配到 {m.matched}")
        # 门牌号相同仍可识别(回归): 确认我们没把正路也堵了。
        self.assertIsNotNone(idx.resolve_one("11891 Berlyn Dove Ct").matched)

    def test_substring_path_respects_door_number(self):
        # owner 范围扩展: substring 路径也扛门牌号闸。input "1234 X St" 是 "12345 X St" 的子串,
        # 但 1234≠12345 是不同项目 → 不许匹配。
        idx = ProjectIndex(
            [
                Project("S0002", "12345 Maple St", door_number="12345", is_parent=True),
                Project("S0003", "1234 Maple St", door_number="1234", is_parent=True),
            ]
        )
        m = idx.resolve_one("1234 Maple St")
        # 应唯一命中 1234(S0003), 不命中 12345(尽管 "1234 maple st" 是 "12345 maple st" 子串)。
        self.assertIsNotNone(m.matched)
        self.assertEqual(m.matched.project_id, "S0003")

    def test_multi_door_project_each_door_resolves(self):
        # owner case 3: 多门牌号项目 1334 & 1348 Miller Ave —— 1348 与 1334 input 都应命中。
        # 1347(不在项目门牌号集里)严禁命中。
        idx = ProjectIndex(
            [
                Project(
                    "S0500",
                    "1334 & 1348 Miller Ave, San Jose",
                    door_number="1334",
                    is_parent=True,
                ),
            ]
        )
        self.assertIsNotNone(idx.resolve_one("1348 Miller Avenue").matched)
        self.assertEqual(idx.resolve_one("1348 Miller Avenue").matched.project_id, "S0500")
        self.assertIsNotNone(idx.resolve_one("1334 Miller Ave").matched)
        self.assertEqual(idx.resolve_one("1334 Miller Ave").matched.project_id, "S0500")
        # 1347 不在 {1334, 1348} 内 → 严禁。
        self.assertIsNone(idx.resolve_one("1347 Miller Ave").matched)

    def test_completely_different_address_stays_unmatched(self):
        # owner case 2: 1232 Fieldgate Ave 街道+门牌号都与 234 Kirk Ave 不同, 严禁错配。
        idx = ProjectIndex(
            [
                Project("S0700", "234 Kirk Ave", door_number="234", is_parent=True),
            ]
        )
        m = idx.resolve_one("1232 Fieldgate Ave")
        self.assertIsNone(m.matched, f"门牌号 1232≠234 严禁误配到 {m.matched}")

    def test_alias_table_respects_user_intent_even_on_door_mismatch(self):
        # 别名表是 owner 手工 {token: project_id} 映射, 走 ProjectResolver.aliases 直查 project_id;
        # 用户**明确意图**, 自动闸不该越权。即便门牌号不同, 别名命中仍走 confirmed。
        idx = ProjectIndex([Project("S0700", "234 Kirk Ave", door_number="234", is_parent=True)])
        resolver = ProjectResolver(index=idx, aliases={"1232 fieldgate ave": "S0700"})
        res = resolver.resolve_token("1232 Fieldgate Ave")
        self.assertEqual(res.state, "confirmed", f"别名表未生效, state={res.state}")
        self.assertEqual(res.project_id, "S0700")


class ProjectMapTest(unittest.TestCase):
    def test_core_fuzzy_preserves_actual_score_and_does_not_claim_normalization(self):
        project = Project("uuid-1", "12 Cedar Street", door_number="12", is_parent=True)
        index = ProjectIndex([project])
        with patch.object(index, "_fuzzy_lookup", return_value=([project], 84.0)):
            match = index.resolve_one("12 Ceder St")
            resolution = ProjectResolver(index).resolve_token("12 Ceder St")
        self.assertEqual((match.method, match.score), ("fuzzy", 0.84))
        self.assertEqual((resolution.method, resolution.score, resolution.state), ("fuzzy", 0.84, "suggested"))

    def test_normalize_address_core_compacts_to_door_street_suffix(self):
        self.assertEqual(normalize_address_core("2 Lowery Drive, Atherton CA 94027"), "2 lowery dr")
        self.assertEqual(normalize_address_core("2 Lowery Dr. Unit B"), "2 lowery dr")

    def test_expanded_address_cores_include_split_door_variants(self):
        self.assertEqual(
            expanded_address_cores("1152 & 1172 Pierce St"),
            ["1152 & 1172 pierce st", "1152 pierce st", "1172 pierce st"],
        )

    def test_project_number_token_does_not_resolve(self):
        match = make_index().resolve_one("S0069-01")

        self.assertFalse(match.is_matched)
        self.assertEqual(match.method, "none")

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

def test_directory_range_and_zip_need_corroborating_location():
    from costflow.project_map import make_project

    resolver = ProjectResolver(ProjectIndex([
        make_project("parent", "50 Oak Ave Mesa SCA 91234 (60-82 Redstone Ln)"),
        make_project("unit", "62 Redstone Ln Lot 1, Mesa, CA 91234"),
        make_project("site", "700 Pine Ct, Alpine, CA 94501"),
    ]))

    def ids(label):
        return [p.project_id for p in resolver.field_projects(label, project_field=True)]

    assert ids("Red Stone Mesa") == ["parent"]
    assert not any(ids("Red Stone Aurora"))
    assert ids("700 Pine, Ct Alpina CA 94501") == ["site"]
    assert not any(ids("700 Pine Ct, Alpina CA 90210"))
    assert ids("62 Redstone Ln Lot 1, Mesa, CA 91234") == ["unit"]
    phase = resolver.field_projects("The Terrace @ Ninth Street – Phase 4", project_field=True)
    assert len(phase) == 1 and "phase 4" in phase[0].original_name.casefold()
