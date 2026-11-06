"""大改造III C2c: 指标单方计算(建面单方 + 基准单方 + 合同单方), 金额走科目口径÷面积。"""

import unittest

from costflow.services.indicator_views import (
    area_unit_rates_for_project,
    benchmark_unit_rates_for_project,
    build_name_to_code,
    contract_unit_rates,
    resolve_project_key,
    rollup_subject_amounts,
)

_AMOUNTS = {"01-11-0010": {"budget": 400000.0, "dynamic": 360000.0, "desc": "钢筋"}}
_INFO = {"building_area": 2000, "living_area": 1800, "plot_area": 5000}


class AreaUnitRatesTest(unittest.TestCase):
    def test_jianmian_danfang(self):
        out = area_unit_rates_for_project(_AMOUNTS, _INFO)
        r = out["01-11-0010"]
        self.assertEqual(r["desc"], "钢筋")
        self.assertEqual(r["budget"], 400000.0)
        self.assertEqual(r["budget_per_building"], 200.0)  # 400000/2000
        self.assertAlmostEqual(r["budget_per_living"], 400000 / 1800, places=4)
        self.assertEqual(r["dynamic_per_building"], 180.0)  # 360000/2000

    def test_missing_area_gives_none(self):
        out = area_unit_rates_for_project(_AMOUNTS, {"building_area": 0})
        self.assertIsNone(out["01-11-0010"]["budget_per_building"])  # 面积0 → 不可算
        self.assertIsNone(out["01-11-0010"]["budget_per_living"])  # 缺 living_area


class BenchmarkUnitRatesTest(unittest.TestCase):
    def test_benchmark_is_chosen_area(self):
        out = benchmark_unit_rates_for_project(_AMOUNTS, _INFO, "地块面积")
        r = out["01-11-0010"]
        self.assertEqual(r["benchmark_qty"], 5000.0)
        self.assertEqual(r["budget_per_benchmark"], 80.0)  # 400000/5000
        self.assertEqual(r["dynamic_per_benchmark"], 72.0)  # 360000/5000

    def test_unknown_benchmark_none(self):
        out = benchmark_unit_rates_for_project(_AMOUNTS, _INFO, "不存在指标")
        self.assertIsNone(out["01-11-0010"]["benchmark_qty"])
        self.assertIsNone(out["01-11-0010"]["budget_per_benchmark"])


class ContractUnitRatesTest(unittest.TestCase):
    def _areas(self):
        return {
            "P1": {"building_area": 2000, "living_area": 1800, "exterior_wall_area": 4000},
            "P2": {"building_area": 1000, "living_area": 900},
        }

    def test_single_project_single_line(self):
        contracts = [
            {
                "id": "C1",
                "name": "框架合同",
                "vendor_name": "甲供应商",
                "signed_date": "2024-03-01",
                "remark": "首期",
                "amount": 400000.0,
                "fallback_project_id": "P1",
                "lines": [{"code": "01-11-0010", "amount": 400000.0, "project_id": "P1"}],
            }
        ]
        rows = contract_unit_rates(
            contracts, self._areas(), {"P1": "麦德龙"}, {"01-11-0010": "钢筋"}
        )
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["contract_name"], "框架合同")
        self.assertEqual(r["project_name"], "麦德龙")
        self.assertEqual(r["cost_code_label"], "01-11-0010")
        self.assertEqual(r["desc_label"], "钢筋")
        self.assertEqual(r["amount"], 400000.0)
        self.assertEqual(r["amount_per_building"], 200.0)  # 400000/2000
        self.assertAlmostEqual(r["amount_per_living"], 400000 / 1800, places=4)
        self.assertEqual(r["remark"], "首期")

    def test_cost_code_label_shows_combined(self):
        # item6: 合同单方「对应Cost Code」也显 combined(code␠英文描述), 与科目视角一致。
        contracts = [
            {
                "id": "C1",
                "name": "框架合同",
                "fallback_project_id": "P1",
                "lines": [{"code": "01-11-0010", "amount": 400000.0, "project_id": "P1"}],
            }
        ]
        rows = contract_unit_rates(
            contracts,
            self._areas(),
            {"P1": "麦德龙"},
            {"01-11-0010": "钢筋"},
            combined_by_code={"01-11-0010": "01-11-0010 Rebar"},
        )
        self.assertEqual(rows[0]["cost_code_label"], "01-11-0010 Rebar")
        self.assertTrue(rows[0]["cost_code_matched"])
        self.assertEqual(rows[0]["desc_label"], "钢筋")  # 中文描述列仍是 desc_zh

    def test_cost_code_without_english_description_is_explicitly_unmatched(self):
        contracts = [
            {
                "id": "C1",
                "name": "框架合同",
                "fallback_project_id": "P1",
                "lines": [{"code": "99-99-9999", "amount": 10.0, "project_id": "P1"}],
            }
        ]
        rows = contract_unit_rates(contracts, self._areas(), combined_by_code={})
        self.assertEqual(rows[0]["cost_code_label"], "99-99-9999")
        self.assertFalse(rows[0]["cost_code_matched"])

    def test_direct_name_match_without_code_bridge(self):
        # owner #22: 合同项目文本是项目名(非编码), areas/names 按规范化名也建了键 → 直接命中面积/
        # 中文名, 不需「地址→编码」桥。大小写/多空白也能匹配。
        areas = {"560 madrone ave": {"building_area": 2000, "living_area": 1800}}
        names = {"560 madrone ave": "560 Madrone"}
        contracts = [
            {
                "id": "C9",
                "name": "框架合同",
                "amount": 400000.0,
                "fallback_project_id": "560 Madrone Ave",
                "lines": [
                    {"code": "06-11-0010", "amount": 400000.0, "project_id": "560 Madrone Ave"}
                ],
            }
        ]
        rows = contract_unit_rates(contracts, areas, names)
        r = rows[0]
        self.assertEqual(r["project_name"], "560 Madrone")
        self.assertEqual(r["building_area"], 2000.0)
        self.assertEqual(r["amount_per_building"], 200.0)  # 400000/2000

    def test_multi_project_splits_into_rows(self):
        contracts = [
            {
                "id": "C2",
                "name": "跨项目合同",
                "amount": 300000.0,
                "fallback_project_id": "P1",
                "lines": [
                    {"code": "01-11-0010", "amount": 200000.0, "project_id": "P1"},
                    {"code": "01-11-0010", "amount": 100000.0, "project_id": "P2"},
                ],
            }
        ]
        rows = contract_unit_rates(contracts, self._areas())
        self.assertEqual(len(rows), 2)
        by_pid = {r["project_id"]: r for r in rows}
        self.assertEqual(by_pid["P1"]["amount"], 200000.0)
        self.assertEqual(by_pid["P1"]["amount_per_building"], 100.0)  # 200000/2000
        self.assertEqual(by_pid["P2"]["amount"], 100000.0)
        self.assertEqual(by_pid["P2"]["amount_per_building"], 100.0)  # 100000/1000

    def test_same_project_same_code_multiple_contracts_are_aggregated(self):
        contracts = [
            {
                "id": "C6",
                "name": "给排水合同",
                "vendor_name": "甲供应商",
                "fallback_project_id": "P1",
                "lines": [{"code": "22-05-0030", "amount": 100000.0, "project_id": "P1"}],
            },
            {
                "id": "C7",
                "name": "给排水补充合同",
                "vendor_name": "乙供应商",
                "fallback_project_id": "P1",
                "lines": [{"code": "22-05-0030", "amount": 50000.0, "project_id": "P1"}],
            },
        ]
        rows = contract_unit_rates(
            contracts,
            self._areas(),
            {"P1": "Project One"},
            {"22-05-0030": "给排水工程"},
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["contract_ids"], ["C6", "C7"])
        self.assertEqual(rows[0]["amount"], 150000.0)
        self.assertEqual(rows[0]["vendor_name"], "甲供应商/乙供应商")
        self.assertEqual(rows[0]["contract_name"], "给排水合同/给排水补充合同")
        self.assertEqual(rows[0]["cost_code"], "22-05-0030")
        self.assertEqual(rows[0]["desc_label"], "给排水工程")

    def test_single_contract_multiple_cost_codes_split_into_rows(self):
        contracts = [
            {
                "id": "C8",
                "name": "组合合同",
                "vendor_name": "甲供应商",
                "fallback_project_id": "P1",
                "lines": [
                    {"code": "22-05-0030", "amount": 100000.0, "project_id": "P1"},
                    {"code": "26-05-0030", "amount": 70000.0, "project_id": "P1"},
                ],
            }
        ]
        rows = contract_unit_rates(contracts, self._areas())

        self.assertEqual(len(rows), 2)
        by_code = {r["cost_code"]: r for r in rows}
        self.assertEqual(by_code["22-05-0030"]["amount"], 100000.0)
        self.assertEqual(by_code["26-05-0030"]["amount"], 70000.0)
        self.assertEqual(by_code["22-05-0030"]["contract_ids"], ["C8"])
        self.assertEqual(by_code["26-05-0030"]["contract_ids"], ["C8"])

    def test_benchmark_metric_per_contract(self):
        contracts = [
            {
                "id": "C3",
                "name": "外墙合同",
                "amount": 80000.0,
                "fallback_project_id": "P1",
                "lines": [{"code": "07-00-0000", "amount": 80000.0, "project_id": "P1"}],
            }
        ]
        rows = contract_unit_rates(
            contracts, self._areas(), benchmark_by_contract={"C3": "外墙面积"}
        )
        r = rows[0]
        self.assertEqual(r["benchmark"], "外墙面积")
        self.assertEqual(r["benchmark_qty"], 4000.0)
        self.assertEqual(r["amount_per_benchmark"], 20.0)  # 80000/4000

    def test_no_benchmark_and_missing_area(self):
        contracts = [
            {
                "id": "C4",
                "name": "无面积项目合同",
                "amount": 50000.0,
                "fallback_project_id": "PX",  # 无面积数据
                "lines": [{"code": "01-11-0010", "amount": 50000.0, "project_id": "PX"}],
            }
        ]
        rows = contract_unit_rates(contracts, self._areas())
        r = rows[0]
        self.assertIsNone(r["amount_per_building"])  # 项目无面积
        self.assertIsNone(r["amount_per_benchmark"])  # 未选基准
        self.assertEqual(r["benchmark"], "")

    def test_contract_without_lines_still_emits_row(self):
        contracts = [
            {
                "id": "C5",
                "name": "空明细合同",
                "amount": 0.0,
                "fallback_project_id": "P1",
                "lines": [],
            }
        ]
        rows = contract_unit_rates(contracts, self._areas())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["project_id"], "P1")
        self.assertEqual(rows[0]["amount"], 0.0)
        self.assertEqual(rows[0]["cost_code_label"], "")


class RollupSubjectAmountsTest(unittest.TestCase):
    """建面/基准矩阵：每层按其完整卷起范围独立展示财务事实。"""

    def test_each_level_uses_its_complete_rolled_scope_without_cross_level_sum(self):
        own = {
            # The repeated 2,000 budgets are imported hierarchy subtotals, not
            # three independent allocations.  Incurred values are own atoms.
            "01-00-0000": {
                "budget": 2000.0,
                "incurred": 400.0,
                "unincurred": 9999.0,
                "dynamic": 9999.0,
            },
            "01-10-0000": {
                "budget": 2000.0,
                "incurred": 300.0,
                "unincurred": 9999.0,
                "dynamic": 9999.0,
            },
            "01-10-0010": {
                "budget": 2000.0,
                "incurred": 1200.0,
                "unincurred": 9999.0,
                "dynamic": 9999.0,
            },
        }

        out = rollup_subject_amounts(own)

        self.assertEqual(
            (
                out["01-10-0010"]["budget"],
                out["01-10-0010"]["incurred"],
                out["01-10-0010"]["unincurred"],
                out["01-10-0010"]["dynamic"],
            ),
            (2000.0, 1200.0, None, 1200.0),
        )
        self.assertEqual(
            (
                out["01-10-0000"]["budget"],
                out["01-10-0000"]["incurred"],
                out["01-10-0000"]["unincurred"],
                out["01-10-0000"]["dynamic"],
            ),
            (2000.0, 1500.0, 500.0, 2000.0),
        )
        self.assertEqual(
            (
                out["01-00-0000"]["budget"],
                out["01-00-0000"]["incurred"],
                out["01-00-0000"]["unincurred"],
                out["01-00-0000"]["dynamic"],
            ),
            (2000.0, 1900.0, 100.0, 2000.0),
        )

    def test_parents_get_rolled_cost_own_budget(self):
        # Current L3 pending is blank; dynamic retains its own incurred amount.
        own = {
            "06-11-0010": {
                "budget": 40000.0,
                "incurred": 30000.0,
                "unincurred": 10000.0,
                "dynamic": 40000.0,
                "desc": "框架人工",
            },
            "06-11-0020": {
                "budget": 60000.0,
                "incurred": 50000.0,
                "unincurred": 10000.0,
                "dynamic": 60000.0,
                "desc": "框架材料",
            },
        }
        out = rollup_subject_amounts(own, {"06-00-0000": "木作", "06-11-0000": "粗木工"})
        self.assertIn("06-11-0000", out)
        self.assertIn("06-00-0000", out)
        self.assertEqual(out["06-11-0000"]["dynamic"], 100000.0)
        self.assertEqual(out["06-00-0000"]["dynamic"], 100000.0)
        self.assertEqual(out["06-11-0000"]["incurred"], 80000.0)
        self.assertEqual(out["06-11-0000"]["unincurred"], 20000.0)
        self.assertEqual(out["06-00-0000"]["unincurred"], 20000.0)
        self.assertEqual(out["06-11-0000"]["budget"], 100000.0)
        self.assertEqual(out["06-00-0000"]["budget"], 100000.0)
        self.assertTrue(out["06-00-0000"]["has_budget"])
        self.assertEqual(out["06-00-0000"]["desc"], "木作")
        self.assertIsNone(out["06-11-0010"]["unincurred"])
        self.assertEqual(out["06-11-0010"]["dynamic"], 30000.0)
        self.assertEqual(out["06-11-0010"]["budget"], 40000.0)
        self.assertTrue(out["06-11-0010"]["has_budget"])

    def test_entered_parent_budget_is_preserved_when_child_budget_exists(self):
        # Entered source parent and child retain separate budgets; only incurred adds upward.
        own = {
            "06-11-0000": {
                "budget": 5000.0,
                "incurred": 2000.0,
                "unincurred": 0.0,
                "dynamic": 2000.0,
                "desc": "粗木(独立)",
            },
            "06-11-0010": {
                "budget": 40000.0,
                "incurred": 30000.0,
                "unincurred": 0.0,
                "dynamic": 30000.0,
            },
        }
        out = rollup_subject_amounts(own)
        self.assertEqual(out["06-11-0000"]["budget"], 5000.0)
        self.assertEqual(out["06-11-0010"]["budget"], 40000.0)
        self.assertEqual(out["06-11-0000"]["unincurred"], 0.0)
        self.assertEqual(out["06-11-0000"]["dynamic"], 32000.0)
        self.assertEqual(out["06-11-0000"]["overrun_display"], 27000.0)
        self.assertEqual(out["06-11-0000"]["incurred"], 32000.0)

    def test_parent_pending_uses_its_complete_scope_instead_of_child_pending_sum(self):
        # Each L1/L2 uses its own source scope; L3 forecast is inactive.
        own = {
            "01-00-0000": {
                "budget": 30.0,
                "incurred": 40.0,
            },
            "01-10-0000": {
                "budget": 100.0,
                "incurred": 120.0,
                "unincurred": 9999.0,
                "dynamic": 9999.0,
            },
            "01-20-0010": {
                "budget": 100.0,
                "incurred": 50.0,
                "unincurred": 9999.0,
                "dynamic": 9999.0,
            },
        }
        out = rollup_subject_amounts(own)
        l1 = out["01-00-0000"]
        overrun_l2 = out["01-10-0000"]
        unspent_l2 = out["01-20-0000"]
        l3 = out["01-20-0010"]

        self.assertEqual(overrun_l2["unincurred"], 0.0)
        self.assertEqual(overrun_l2["dynamic"], 120.0)
        self.assertEqual(overrun_l2["overrun_display"], 20.0)
        self.assertEqual(unspent_l2["unincurred"], 50.0)
        self.assertEqual(unspent_l2["dynamic"], 100.0)
        self.assertEqual(l1["budget"], 30.0)
        self.assertEqual(l1["incurred"], 210.0)
        self.assertEqual(l1["unincurred"], 0.0)
        self.assertEqual(l1["dynamic"], 210.0)
        self.assertEqual(l1["overrun_display"], 180.0)
        self.assertIsNone(l1["surplus_display"])
        self.assertEqual((l3["unincurred"], l3["dynamic"]), (None, 50.0))
        self.assertIsNone(l3["overrun_display"])

    def test_empty_input(self):
        self.assertEqual(rollup_subject_amounts({}), {})
        self.assertEqual(rollup_subject_amounts(None), {})


class ProjectKeyResolveTest(unittest.TestCase):
    """owner 反馈3: 合同台账 project_id 存地址名, 面积按主数据编码索引 → 须地址→编码解析。"""

    def _maps(self):
        rows = [
            {"project_id": "S0239", "project_name": "1374 Hampton Dr. Sunnyvale, CA 94087"},
            {"project_id": "S0042", "project_name": "560 Madrone Ave, Sunnyvale, CA 94085"},
        ]
        n2c = build_name_to_code(rows)
        known = {"S0239", "S0042"}
        return n2c, known

    def test_address_maps_to_code(self):
        n2c, known = self._maps()
        self.assertEqual(
            resolve_project_key("1374 Hampton Dr. Sunnyvale, CA 94087", n2c, known), "S0239"
        )

    def test_duplicate_project_name_is_not_arbitrarily_mapped(self):
        mapping = build_name_to_code(
            [
                {"project_id": "S0002", "project_name": "Shared Site"},
                {"project_id": "S0347", "project_name": "Shared Site"},
            ]
        )

        self.assertNotIn("shared site", mapping)
        self.assertEqual(
            resolve_project_key("Shared Site", mapping, {"S0002", "S0347"}),
            "Shared Site",
        )

    def test_address_with_extra_whitespace(self):
        n2c, known = self._maps()
        self.assertEqual(
            resolve_project_key("1374 Hampton Dr.   Sunnyvale, CA 94087  ", n2c, known), "S0239"
        )

    def test_code_prefixed_address(self):
        # 真实库边角: "S0042  560 Madrone Ave..." → 剥前导编码后按地址匹配。
        n2c, known = self._maps()
        self.assertEqual(
            resolve_project_key("S0042  560 Madrone Ave, Sunnyvale, CA 94085", n2c, known), "S0042"
        )

    def test_short_address_maps_to_parenthetical_standard_project(self):
        rows = [
            {
                "project_id": "S15549",
                "project_name": "15549 Miller Ave Fontana SCA 92336 (15505-15589 Miller Ave)",
            }
        ]
        n2c = build_name_to_code(rows)
        known = {"S15549"}
        self.assertEqual(
            resolve_project_key(
                "15549 Miller Ave Fontana SCA 92336",
                n2c,
                known,
            ),
            "S15549",
        )

    def test_already_code_passthrough(self):
        n2c, known = self._maps()
        self.assertEqual(resolve_project_key("S0239", n2c, known), "S0239")

    def test_code_like_address_not_misresolved(self):
        # 复核修: "S560 Main St" 以 S+数字 开头但 S560 非已知编码 → 不该被剥前缀错配到别的项目。
        n2c = build_name_to_code([{"project_id": "S0042", "project_name": "Main St"}])
        known = {"S0042"}
        self.assertEqual(resolve_project_key("S560 Main St", n2c, known), "S560 Main St")
        # 而真实编码前缀(S0042 已知)仍正常剥前缀解析。
        n2c2 = build_name_to_code([{"project_id": "S0042", "project_name": "560 Madrone Ave"}])
        self.assertEqual(resolve_project_key("S0042  560 Madrone Ave", n2c2, {"S0042"}), "S0042")

    def test_unresolved_returns_raw(self):
        n2c, known = self._maps()
        self.assertEqual(resolve_project_key("某未知地址", n2c, known), "某未知地址")

    def test_contract_unit_rates_with_resolved_keys(self):
        # 端到端: 合同 line 的地址先经 resolve 成编码, areas/names 按编码命中 → 项目名/面积不空。
        n2c, known = self._maps()
        areas = {"S0239": {"building_area": 2000, "living_area": 1800}}
        names = {"S0239": "1374 Hampton Dr. Sunnyvale, CA 94087"}
        addr = "1374 Hampton Dr. Sunnyvale, CA 94087"
        code = resolve_project_key(addr, n2c, known)
        contracts = [
            {
                "id": "C1",
                "name": "地基",
                "amount": 80000.0,
                "fallback_project_id": code,
                "lines": [{"code": "03-00-0000", "amount": 80000.0, "project_id": code}],
            }
        ]
        rows = contract_unit_rates(contracts, areas, names)
        r = rows[0]
        self.assertEqual(r["project_name"], "1374 Hampton Dr. Sunnyvale, CA 94087")
        self.assertEqual(r["building_area"], 2000)
        self.assertEqual(r["amount_per_building"], 40.0)  # 80000/2000

    def test_contract_unit_rates_standard_parenthetical_name_is_single_identity(self):
        standard = "15549 Miller Ave Fontana SCA 92336 (15505-15589 Miller Ave)"
        raw = "15549 Miller Ave Fontana SCA 92336"
        n2c = build_name_to_code([{"project_id": "S15549", "project_name": standard}])
        code = resolve_project_key(raw, n2c, {"S15549"})
        rows = contract_unit_rates(
            [
                {
                    "id": "C1",
                    "name": "Roofing",
                    "fallback_project_id": code,
                    "lines": [{"code": "07-40-0000", "amount": 457315.0, "project_id": code}],
                },
                {
                    "id": "C2",
                    "name": "Foundation",
                    "fallback_project_id": "S15549",
                    "lines": [{"code": "03-00-0000", "amount": 851382.0, "project_id": "S15549"}],
                },
            ],
            {"S15549": {"building_area": 10000, "living_area": 9000}},
            {"S15549": standard},
        )
        self.assertEqual({r["project_name"] for r in rows}, {standard})
        self.assertEqual({r["project_id"] for r in rows}, {"S15549"})

    def test_contract_unit_rates_dedupes_same_contract_after_project_alias_resolution(self):
        standard = "15549 Miller Ave Fontana SCA 92336 (15505-15589 Miller Ave)"
        n2c = build_name_to_code([{"project_id": "S15549", "project_name": standard}])
        short_code = resolve_project_key("15549 Miller Ave Fontana SCA 92336", n2c, {"S15549"})
        full_code = resolve_project_key(standard, n2c, {"S15549"})
        rows = contract_unit_rates(
            [
                {
                    "id": "old-short-id",
                    "name": "Foundation",
                    "vendor_name": "Green Bee",
                    "amount": 851382.0,
                    "fallback_project_id": short_code,
                    "lines": [{"code": "03-00-0000", "amount": 851382.0, "project_id": short_code}],
                },
                {
                    "id": "new-standard-id",
                    "name": "Foundation",
                    "vendor_name": "Green Bee",
                    "amount": 851382.0,
                    "fallback_project_id": full_code,
                    "lines": [{"code": "03-00-0000", "amount": 851382.0, "project_id": full_code}],
                },
            ],
            {"S15549": {"building_area": 10000, "living_area": 9000}},
            {"S15549": standard},
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["project_name"], standard)
        self.assertEqual(rows[0]["amount"], 851382.0)


if __name__ == "__main__":
    unittest.main()
