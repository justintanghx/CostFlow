"""守卫: VendorResolver 按内容指纹共享 resolve memo(2026-06-28 卡顿根治)。

成本汇总承诺已发生锚 / 合同台账视角每次新建一个**冷** VendorResolver 解析 ~700 收款单位 → 冷模糊
实测 ~11-16s。改为按 (供应商 id+名/别名/模糊排除 token) 内容指纹跨实例共享 memo。本测钉死:
  ① 共享 memo 的结果与"全新独立实例"逐字一致(纯加速, 绝不改识别);
  ② 同内容的两个实例**确实**复用同一 memo 对象(去冷模糊的关键);
  ③ 不同主数据 → 不同指纹 → 绝不串内容(防错配 = 财务正确性红线)。
"""

import unittest

import costflow.project_map as pm
from costflow.project_map import Vendor, VendorIndex, VendorResolver


def _key(res):
    return (
        res.state,
        getattr(res, "method", ""),
        round(float(getattr(res, "score", 0.0) or 0.0), 6),
        getattr(getattr(res, "vendor", None), "vendor_id", None),
    )


class SharedVendorMemoTest(unittest.TestCase):
    def setUp(self):
        pm._VENDOR_RESOLVE_MEMO.clear()
        pm._VENDOR_RESOLVE_MEMO_ORDER.clear()

    def _vendors(self):
        return [
            Vendor("V-1", "Home Depot"),
            Vendor("V-2", "Lowes Companies"),
            Vendor("V-3", "Acme Concrete"),
        ]

    NAMES = ["Home Depot", "home  depot", "Lowes", "Acme Concrete LLC", "Totally Unknown XYZ"]

    def test_shared_memo_matches_isolated(self):
        # 基线: 每个名字都在"全新清空 memo"的独立实例上解析(= 不共享时的结果)。
        base = []
        for n in self.NAMES:
            pm._VENDOR_RESOLVE_MEMO.clear()
            pm._VENDOR_RESOLVE_MEMO_ORDER.clear()
            base.append(_key(VendorResolver(VendorIndex(self._vendors())).resolve(n)))
        # 共享: 第一个实例填 memo, 第二个实例复用暖 memo。
        pm._VENDOR_RESOLVE_MEMO.clear()
        pm._VENDOR_RESOLVE_MEMO_ORDER.clear()
        warm = VendorResolver(VendorIndex(self._vendors()))
        for n in self.NAMES:
            warm.resolve(n)
        reuse = VendorResolver(VendorIndex(self._vendors()))
        got = [_key(reuse.resolve(n)) for n in self.NAMES]
        self.assertEqual(got, base)

    def test_same_content_shares_one_memo(self):
        a = VendorResolver(VendorIndex(self._vendors()))
        b = VendorResolver(VendorIndex(self._vendors()))
        self.assertIs(a._cache, b._cache)

    def test_different_content_isolated(self):
        a = VendorResolver(VendorIndex([Vendor("V-1", "Home Depot")]))
        a.resolve("Home Depot")  # 在 a 上缓存一个 confirmed 命中
        b = VendorResolver(VendorIndex([Vendor("V-9", "Different Vendor")]))
        self.assertIsNot(a._cache, b._cache)  # 不同主数据 → 不同 memo
        self.assertEqual(b.resolve("Home Depot").state, "unmatched")  # 绝不串到 a 的命中

    def test_aliases_part_of_fingerprint(self):
        # 别名不同 → 不同指纹 → 不共享(否则别名映射会被错误复用)。
        a = VendorResolver(VendorIndex(self._vendors()), aliases={"hd": "V-1"})
        b = VendorResolver(VendorIndex(self._vendors()), aliases={})
        self.assertIsNot(a._cache, b._cache)


if __name__ == "__main__":
    unittest.main()
