"""条4: 供应商承包范围导入 = 精确 → 模糊(VendorIndex) → 都不中则自动新增供应商。

旧版只精确匹配, 几百行只进 25 个。本测试守住 ``plan_vendor_scope_import`` 的三类路由 +
多义跳过 + 同名去重 + 新增 id 幂等。纯函数, 无 Qt。
"""

from __future__ import annotations

import unittest

import pytest

from costflow.db import _normalize_master_name
from costflow.project_map import Vendor, VendorResolution
from costflow.services import vendor_scope_import as vsi
from costflow.services.vendor_scope_import import plan_vendor_scope_import

pytestmark = pytest.mark.unit


def _vendors():
    return [
        Vendor(vendor_id="V1", name="Acme Co"),
        Vendor(vendor_id="V2", name="Bright Electric Inc"),
    ]


class VendorScopePlanTest(unittest.TestCase):
    def test_exact_match_updates_existing(self):
        plan = plan_vendor_scope_import(
            [("Acme Co", "Framing")], _vendors(), new_vendor_id=_normalize_master_name
        )
        self.assertEqual(plan.n_exact, 1)
        self.assertEqual(plan.n_fuzzy, 0)
        self.assertEqual(plan.n_new, 0)
        self.assertFalse(plan.new_vendors)
        a = plan.assignments[0]
        self.assertEqual((a.vendor_id, a.scope, a.kind), ("V1", "Framing", "exact"))

    def test_fuzzy_match_when_not_exact(self):
        # "Bright Electric" ⊂ "Bright Electric Inc" → 模糊命中(非新增)。
        plan = plan_vendor_scope_import(
            [("Bright Electric", "Wiring")], _vendors(), new_vendor_id=_normalize_master_name
        )
        self.assertEqual(plan.n_fuzzy, 1)
        self.assertEqual(plan.n_new, 0)
        self.assertEqual(plan.assignments[0].vendor_id, "V2")
        self.assertEqual(plan.assignments[0].kind, "fuzzy")

    def test_auto_create_when_unmatched(self):
        plan = plan_vendor_scope_import(
            [("Brand New Co", "Painting")], _vendors(), new_vendor_id=_normalize_master_name
        )
        self.assertEqual(plan.n_new, 1)
        vid = _normalize_master_name("Brand New Co")
        self.assertIn((vid, "Brand New Co"), plan.new_vendors)
        a = plan.assignments[0]
        self.assertEqual((a.vendor_id, a.scope, a.kind), (vid, "Painting", "new"))

    def test_empty_index_all_new(self):
        plan = plan_vendor_scope_import(
            [("A Co", "x"), ("B Co", "y")], [], new_vendor_id=_normalize_master_name
        )
        self.assertEqual(plan.n_new, 2)
        self.assertEqual(len(plan.new_vendors), 2)

    def test_same_name_dedup_last_scope_wins(self):
        plan = plan_vendor_scope_import(
            [("Acme Co", "A"), ("Acme Co", "B")], _vendors(), new_vendor_id=_normalize_master_name
        )
        self.assertEqual(len(plan.assignments), 1)  # 同一供应商只规划一条
        self.assertEqual(plan.assignments[0].scope, "B")  # 后者覆盖

    def test_same_new_name_not_created_twice(self):
        plan = plan_vendor_scope_import(
            [("New Guy", "a"), ("New Guy", "b")], _vendors(), new_vendor_id=_normalize_master_name
        )
        self.assertEqual(len(plan.new_vendors), 1)  # 同名新供应商只新增一次
        self.assertEqual(plan.assignments[0].scope, "b")

    def test_empty_name_or_scope_skipped(self):
        plan = plan_vendor_scope_import(
            [("", "X"), ("Y", ""), ("  ", "Z")], _vendors(), new_vendor_id=_normalize_master_name
        )
        self.assertEqual(plan.assignments, [])
        self.assertEqual(plan.new_vendors, [])

    def test_ambiguous_is_skipped_not_guessed(self):
        # 多义(resolve_one 返回 ambiguous)→ 既不匹配也不新增, 收集报告给 owner。
        orig = vsi.VendorIndex.resolve_one
        try:
            vsi.VendorIndex.resolve_one = lambda self, name: VendorResolution(
                raw_name=name, state="ambiguous"
            )
            plan = plan_vendor_scope_import(
                [("Foggy Name", "scope")], _vendors(), new_vendor_id=_normalize_master_name
            )
        finally:
            vsi.VendorIndex.resolve_one = orig
        self.assertEqual(plan.assignments, [])
        self.assertEqual(plan.new_vendors, [])
        self.assertEqual(plan.ambiguous, ["Foggy Name"])

    def test_new_vendor_id_is_idempotent(self):
        # 再次导入同名 → 同一 vid(收敛同行, 不重复建)。
        vid1 = _normalize_master_name("Same Vendor LLC")
        plan = plan_vendor_scope_import(
            [("Same Vendor LLC", "s")], [], new_vendor_id=_normalize_master_name
        )
        self.assertEqual(plan.new_vendors[0][0], vid1)


if __name__ == "__main__":
    unittest.main()
