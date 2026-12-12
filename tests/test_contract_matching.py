"""动态成本大改造 M4: 合同匹配引擎(纯函数)。"""

import unittest

from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts


def _c(cid, name, vendor, project, amount, lines, *, award_status="Awarded", raw=None):
    return LedgerContract(
        contract_id=cid, name=name, vendor=vendor, project=project, amount=amount, lines=lines,
        award_status=award_status, raw=raw,
    )


def test_ineligible_awards_leave_real_payments_independent():
    code = "06-11-0000"
    awards = ("未中标", "Not awarded", "reviewing", "unknown", "", "won", False)
    contracts = [
        _c(str(i), f"Contract {i}", "Acme", "P1", 100, [(code, 100)], award_status=status)
        for i, status in enumerate(awards)
    ]
    contracts.append(_c("legacy", "Legacy", "Acme", "P1", 100, [(code, 100)], award_status="won",
                        raw={"award_status": "won", "raw": {"award_status": "Not Awarded"}}))
    leaf = LeafKey("payment", code=code, project="P1", vendor="Acme", amount=42)
    result = match_contracts([leaf], contracts)
    assert result.incurred_by_code == {}
    assert result.contracts_by_row == {}
    assert result.uncontracted_by_code == {code: 42}


def test_similar_supplier_name_does_not_auto_assign_a_payment():
    code = "06-11-0000"
    contract = _c("c", "Framing", "Acme Construction", "P1", 100, [(code, 100)])
    leaf = LeafKey("payment", code=code, project="P1", vendor="Acme", amount=42)
    result = match_contracts([leaf], [contract])
    assert result.incurred_by_code == {code: 100}
    assert result.contracts_by_row == {}
    assert result.uncontracted_by_code == {code: 42}


def test_manual_reference_to_losing_bid_preserves_actual_refund():
    from types import SimpleNamespace

    from costflow.cost_rollup import contract_incurred_amount

    code = "06-11-0000"
    contract = _c("c", "Framing", "Acme", "P1", 100, [(code, 100)], award_status="Not awarded")
    leaf = LeafKey("refund", code=code, project="P1", vendor="Acme", amount=-25)
    matched = match_contracts([leaf], [contract], overrides={"refund": ["c"]})
    assert matched.contracts_by_row["refund"]["contract_id"] == "c"
    assert contract_incurred_amount([(None, SimpleNamespace(row_id="refund", split_amount=-25))],
                                    matched.contracts_by_row) == -25


class IncurredAggregationTest(unittest.TestCase):
    def test_incurred_by_code_sums_contract_lines_independent_of_flows(self):
        contracts = [
            _c(
                "c1", "合同A", "ABC", "P1", 300000, [("04-42-0010", 200000), ("26-05-0010", 100000)]
            ),
            _c("c2", "合同B", "XYZ", "P1", 50000, [("04-42-0010", 50000)]),
        ]
        res = match_contracts([], contracts)  # 无流程也算已签订(承诺额)
        self.assertEqual(res.incurred_by_code["04-42-0010"], 250000.0)  # 200000 + 50000
        self.assertEqual(res.incurred_by_code["26-05-0010"], 100000.0)
        self.assertEqual(res.contract_names_by_code["04-42-0010"], ["合同A", "合同B"])  # 有序去重
        self.assertEqual(res.contract_names_by_code["26-05-0010"], ["合同A"])


class ProjectScopedAggregateTest(unittest.TestCase):
    def test_incurred_and_names_bucketed_by_project(self):
        # 第二验收批·本批5: 同一 Cost Code 在不同项目各有合同 → 按(项目,码)分桶, 让科目视角
        # 按当前在册项目 scoped 取, 不把别项目的合同算进来(560 不再冒出别项目 SWPPP + 金额离谱)。
        contracts = [
            _c("c1", "Framing", "Inhouse", "560 Madrone", 100000, [("06-11-0000", 40000)]),
            _c("c2", "Framing", "Other", "61 Irving", 999999, [("06-11-0000", 50000)]),
            _c("c3", "SWPPP", "Erosion Co", "61 Irving", 8000, [("01-56-0011", 8000)]),
        ]
        res = match_contracts([], contracts)
        # 全局聚合 = 两项目相加(旧科目视角就是用这个 → 离谱)。
        self.assertEqual(res.incurred_by_code["06-11-0000"], 90000.0)
        # 按项目分桶 → 560 只看到自己的 40000, 看不到 61 Irving 的 SWPPP。
        self.assertEqual(res.incurred_by_project_code[("560 madrone", "06-11-0000")], 40000.0)
        self.assertEqual(res.names_by_project_code[("560 madrone", "06-11-0000")], ["Framing"])
        self.assertNotIn(("560 madrone", "01-56-0011"), res.incurred_by_project_code)
        self.assertEqual(res.incurred_by_project_code[("61 irving", "01-56-0011")], 8000.0)


class DictsByProjectCodeTest(unittest.TestCase):
    """★Owner 2026-06-24 科目视角合同范围列 metadata 补漏: dicts_by_project_code 上行完整 dict
    (含 vendor/contract_method/total_amount), 供 presenter Branch B 显完整 metadata。"""

    def test_dicts_by_project_code_contains_full_metadata(self):
        contracts = [
            _c("c1", "Framing", "Inhouse", "560 Madrone", 100000, [("06-11-0000", 40000)]),
        ]
        res = match_contracts([], contracts)
        ds = res.dicts_by_project_code[("560 madrone", "06-11-0000")]
        self.assertEqual(len(ds), 1)
        d = ds[0]
        self.assertEqual(d["name"], "Framing")
        self.assertEqual(d["vendor"], "Inhouse")
        self.assertEqual(d["total_amount"], 100000)
        # contract_method 由 LedgerContract 默认 "" → 不在断言中(但字段存在)。
        self.assertIn("contract_method", d)

    def test_dicts_by_project_code_dedups_same_contract_per_pkey(self):
        # 同一合同在同 (项目, 码) 只入一次, 多 split lines 不重复。
        contracts = [
            _c("c1", "A", "V", "P", 100, [("06-11-0000", 60), ("06-11-0000", 40)]),
        ]
        res = match_contracts([], contracts)
        ds = res.dicts_by_project_code[("p", "06-11-0000")]
        self.assertEqual(len(ds), 1)


class FlowMatchTest(unittest.TestCase):
    def _contracts(self):
        return [_c("c1", "合同A", "ABC", "P1", 300000, [("04-42-0010", 200000)])]

    def test_unique_match_sets_contracts_by_row(self):
        leaf = LeafKey("r1", code="04-42-0010", project="P1", vendor="ABC", amount=120000)
        res = match_contracts([leaf], self._contracts())
        self.assertIn("r1", res.contracts_by_row)
        self.assertEqual(res.contracts_by_row["r1"]["name"], "合同A")
        self.assertEqual(res.contracts_by_row["r1"]["amount"], 200000)  # 该码合同拆分
        self.assertNotIn("04-42-0010", res.uncontracted_by_code)  # 已覆盖

    def test_single_contract_for_code_requires_matching_vendor(self):
        leaf = LeafKey("r1", code="04-42-0010", project="P1", vendor="Other Vendor", amount=120000)
        res = match_contracts([leaf], self._contracts())
        self.assertNotIn("r1", res.contracts_by_row)
        self.assertEqual(res.uncontracted_by_code["04-42-0010"], 120000.0)

    def test_vendor_code_prefix_still_matches_vendor_name(self):
        contracts = [
            _c("c1", "Interior", "VEN-0681  Cailong Li", "P1", 61300, [("09-02-0010", 30600)])
        ]
        leaf = LeafKey("r1", code="09-02-0010", project="P1", vendor="Cailong Li", amount=490)
        res = match_contracts([leaf], contracts)
        self.assertEqual(res.contracts_by_row["r1"]["contract_id"], "c1")
        self.assertEqual(res.contracts_by_row["r1"]["amount"], 30600)

    def test_leaf_code_attributes_to_section_contract_without_inflating_incurred(self):
        # 本批6: 叶子码 06-11-0010 归到 section 级合同码 06-11-0000(层级匹配); 但归属是
        # 纯展示, section 承诺额不在叶子级强加 → amount=0(已发生仍按实际流程算)。
        contracts = [_c("c1", "Framing", "Inhouse", "P1", 100000, [("06-11-0000", 40000)])]
        leaf = LeafKey("r1", code="06-11-0010", project="P1", vendor="Inhouse", amount=12000)
        res = match_contracts([leaf], contracts)
        self.assertEqual(res.contracts_by_row["r1"]["name"], "Framing")
        self.assertEqual(res.contracts_by_row["r1"]["cost_code"], "06-11-0000")
        self.assertEqual(res.contracts_by_row["r1"]["amount"], 0.0)

    def test_no_candidate_code_mismatch_is_uncontracted(self):
        leaf = LeafKey("r1", code="99-99-9999", project="P1", vendor="ABC", amount=5000)
        res = match_contracts([leaf], self._contracts())
        self.assertEqual(res.uncontracted_by_code["99-99-9999"], 5000.0)

    def test_multi_candidate_resolved_by_detail_contains_name(self):
        contracts = [
            _c("c1", "甲合同", "ABC", "P1", 100000, [("04-42-0010", 100000)]),
            _c("c2", "乙合同", "ABC", "P1", 80000, [("04-42-0010", 80000)]),
        ]
        leaf = LeafKey(
            "r1",
            code="04-42-0010",
            project="P1",
            vendor="ABC",
            amount=30000,
            detail="支付乙合同进度款",
        )
        res = match_contracts([leaf], contracts)
        self.assertEqual(res.contracts_by_row["r1"]["contract_id"], "c2")
        self.assertNotIn("r1", res.ambiguous_row_ids)

    def test_multi_candidate_ambiguous_without_hint(self):
        contracts = [
            _c("c1", "甲合同", "ABC", "P1", 100000, [("04-42-0010", 100000)]),
            _c("c2", "乙合同", "ABC", "P1", 80000, [("04-42-0010", 80000)]),
        ]
        leaf = LeafKey(
            "r1", code="04-42-0010", project="P1", vendor="ABC", amount=30000, detail="进度款"
        )
        res = match_contracts([leaf], contracts)
        self.assertIn("r1", res.ambiguous_row_ids)
        self.assertNotIn("r1", res.contracts_by_row)
        # 歧义 ≠ 无合同(确在某合同下, 只是归属未定)
        self.assertNotIn("04-42-0010", res.uncontracted_by_code)

    def test_override_takes_precedence_over_ambiguity(self):
        contracts = [
            _c("c1", "甲合同", "ABC", "P1", 100000, [("04-42-0010", 100000)]),
            _c("c2", "乙合同", "ABC", "P1", 80000, [("04-42-0010", 80000)]),
        ]
        leaf = LeafKey(
            "r1", code="04-42-0010", project="P1", vendor="ABC", amount=30000, detail="进度款"
        )
        res = match_contracts([leaf], contracts, overrides={"r1": ["c2"]})
        self.assertEqual(res.contracts_by_row["r1"]["contract_id"], "c2")
        self.assertNotIn("r1", res.ambiguous_row_ids)

    def test_force_empty_override_suppresses_auto_match(self):
        # bug2(owner 2026-06-23): 空列表覆盖 = 用户删掉了软件的错误归属 → 该行强制无合同,
        # 不被自动匹配填回。对照: 无覆盖(缺键)仍照常自动匹配。
        contracts = [_c("c1", "合同A", "ABC", "P1", 100000, [("04-42-0010", 100000)])]
        leaf = LeafKey("r1", code="04-42-0010", project="P1", vendor="ABC", amount=30000)
        # 无覆盖 → 自动匹配命中
        auto = match_contracts([leaf], contracts, overrides={})
        self.assertIn("r1", auto.contracts_by_row)
        # 空列表强制空 → 不匹配, 该行无归属合同
        forced = match_contracts([leaf], contracts, overrides={"r1": []})
        self.assertNotIn("r1", forced.contracts_by_row)
        # 非空覆盖仍然生效
        picked = match_contracts([leaf], contracts, overrides={"r1": ["c1"]})
        self.assertEqual(picked.contracts_by_row["r1"]["contract_id"], "c1")

    def test_same_code_two_suppliers_matches_by_supplier(self):
        contracts = [
            _c("c1", "合同A", "ABC", "P1", 100000, [("04-42-0010", 100000)]),
            _c("c2", "合同B", "XYZ", "P1", 80000, [("04-42-0010", 80000)]),
        ]
        leaf_a = LeafKey("rA", code="04-42-0010", project="P1", vendor="ABC", amount=10000)
        leaf_b = LeafKey("rB", code="04-42-0010", project="P1", vendor="XYZ", amount=20000)
        res = match_contracts([leaf_a, leaf_b], contracts)
        self.assertEqual(res.contracts_by_row["rA"]["contract_id"], "c1")
        self.assertEqual(res.contracts_by_row["rB"]["contract_id"], "c2")


class ContractColumnsRenderTest(unittest.TestCase):
    """M5: 归属合同列(流程视角) + 合同名列(科目视角) 渲染 + 歧义标黄。"""

    def _eng_rec(self):
        from costflow.cost_code import CostCodeEntry, CostCodeIndex
        from costflow.project_map import Project, ProjectIndex
        from costflow.schema import Record
        from costflow.split_engine import SplitEngine

        cc = CostCodeIndex([CostCodeEntry("04-42-0010", "Framing", desc_zh="框架")])
        pi = ProjectIndex([Project("S1", "P1", door_number="1", is_parent=True)])
        eng = SplitEngine(pi, cc)
        raw = {
            "sw_project_addr": "P1",
            "sw_cost_code": "04-42-0010",
            "amount": "120000",
            "flow_type": "Speed Lark",
            "status": "Approved",
        }
        rec = Record(record_id=1, excel_row=1, raw=raw, effective=dict(raw), derived={})
        eng.auto_split(rec)
        return cc, pi, eng, rec

    def test_attributed_contract_and_subject_names_render(self):
        from costflow import ui_colors
        from costflow.project_map import ProjectResolver
        from costflow.views.grid_columns import ViewMode
        from costflow.views.presenter import build_rows, set_contract_match_context

        cc, pi, eng, rec = self._eng_rec()
        row_id = "1-L1"  # 无需拆分行(L0)
        contracts_by_row = {row_id: {"contract_id": "c1", "name": "基础合同", "amount": 200000}}
        set_contract_match_context({"04-42-0010": ["基础合同", "变更合同"]}, set())
        flow_rows = build_rows(
            [rec],
            eng,
            cc,
            view_mode=ViewMode.FLOW,
            contracts_by_row=contracts_by_row,
            project_resolver=ProjectResolver(pi),
        )
        by_id = {r.row_id: r for r in flow_rows}
        self.assertEqual(by_id[row_id].cells.get("attributed_contract"), "基础合同")

        cc_rows = build_rows(
            [rec],
            eng,
            cc,
            view_mode=ViewMode.COST_CODE,
            contracts_by_row=contracts_by_row,
            project_resolver=ProjectResolver(pi),
        )
        headers = {r.raw_cells.get("cc_code"): r for r in cc_rows if r.is_group}
        # J1(owner 2026-06-23): 「合同范围」按合同台账拆分码显示该码的合同名(ledger-driven), 不再是
        # 流程派生的「N合同」摘要; 整块竖向合并(block_shared)→ 流程行复制小计行同值, 不按流程各自分段。
        _hdr_scope = headers["04-42-0010"].cells.get("subject_contract_names") or ""
        self.assertIn("基础合同", _hdr_scope)
        self.assertIn("变更合同", _hdr_scope)
        cc_by_id = {r.row_id: r for r in cc_rows}
        self.assertEqual(cc_by_id["1-L1"].cells.get("subject_contract_names"), _hdr_scope)
        set_contract_match_context()  # 复位线程局部, 不泄漏到其它用例
        _ = ui_colors  # imported for the next test

    def test_ambiguous_row_is_blank_and_yellow(self):
        from costflow import ui_colors
        from costflow.project_map import ProjectResolver
        from costflow.views.grid_columns import ViewMode
        from costflow.views.presenter import build_rows, set_contract_match_context

        cc, pi, eng, rec = self._eng_rec()
        row_id = "1-L1"
        set_contract_match_context({"04-42-0010": ["甲", "乙"]}, {row_id})
        rows = build_rows(
            [rec],
            eng,
            cc,
            view_mode=ViewMode.FLOW,
            contracts_by_row={},
            project_resolver=ProjectResolver(pi),
        )
        by_id = {r.row_id: r for r in rows}
        self.assertEqual(by_id[row_id].cells.get("attributed_contract"), "")
        self.assertEqual(
            by_id[row_id].cell_backgrounds.get("attributed_contract"),
            ui_colors.RECOGNITION_UNMATCHED,
        )


class MultiProjectContractTest(unittest.TestCase):
    """owner 2026-06-21: 一个合同跨多项目 —— load_ledger_contracts 按明细行项目拆成多份(同 contract_id
    不同 project), 引擎按 (contract_id, 项目) 索引。各项目流程归各自那份, 不串项目(修 by_id 撞键致错配)。"""

    def test_split_contract_matches_per_project_no_cross_leak(self):
        contracts = [
            _c("C1", "Found", "Acme", "PA", 300, [("03-32-0000", 100.0)]),
            _c("C1", "Found", "Acme", "PB", 300, [("06-11-0000", 200.0)]),
        ]
        leaves = [
            LeafKey("rA", code="03-32-0000", project="PA", vendor="Acme", amount=100.0),
            LeafKey("rB", code="06-11-0000", project="PB", vendor="Acme", amount=200.0),
            # PA 项目里没有 06-11 合同行 → 该流程不该被 PB 的 06-11 串过来。
            LeafKey("rX", code="06-11-0000", project="PA", vendor="Acme", amount=50.0),
        ]
        res = match_contracts(leaves, contracts)
        self.assertEqual(res.contracts_by_row["rA"]["contract_id"], "C1")  # PA 03-32 → C1(PA 份)
        self.assertEqual(res.contracts_by_row["rB"]["contract_id"], "C1")  # PB 06-11 → C1(PB 份)
        self.assertNotIn("rX", res.contracts_by_row)  # PA 的 06-11 无合同(不被 PB 串)
        # 合同金额/承诺按项目分桶。
        self.assertEqual(res.incurred_by_project_code[("pa", "03-32-0000")], 100.0)
        self.assertEqual(res.incurred_by_project_code[("pb", "06-11-0000")], 200.0)

    def test_override_resolves_to_row_project_copy(self):
        # 人工覆盖某行到合同 C1: 多项目合同有 PA/PB 两份, 该行在 PB → 落 PB 份(用其 06-11 码)。
        contracts = [
            _c("C1", "Found", "Acme", "PA", 300, [("03-32-0000", 100.0)]),
            _c("C1", "Found", "Acme", "PB", 300, [("06-11-0000", 200.0)]),
        ]
        leaves = [LeafKey("rB", code="06-11-0000", project="PB", vendor="X", amount=200.0)]
        res = match_contracts(leaves, contracts, overrides={"rB": ["C1"]})
        self.assertEqual(res.contracts_by_row["rB"]["contract_id"], "C1")

    def test_override_falls_back_when_row_project_differs_from_contract(self):
        # 回归防护(F2): 单项目合同 C1(项目 PA), 某行识别项目是 PZ(与合同项目不符), 用户覆盖到 C1 →
        # 仍归 C1(退回其唯一份), 不因 by_key 元组键、行项目不符而静默丢(改前是裸 contract_id, 会归)。
        contracts = [_c("C1", "F", "Acme", "PA", 100, [("03-32-0000", 100.0)])]
        leaves = [LeafKey("r1", code="03-32-0000", project="PZ", vendor="X", amount=100.0)]
        res = match_contracts(leaves, contracts, overrides={"r1": ["C1"]})
        self.assertEqual(res.contracts_by_row["r1"]["contract_id"], "C1")


if __name__ == "__main__":
    unittest.main()
