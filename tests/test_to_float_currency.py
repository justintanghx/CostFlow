"""大改造III 第二批 item8: 金额解析必须去掉 $ 货币符号。

owner 预算 Excel 金额带 $(如 "$40,141.50"), 原 _to_float 只去 "," 不去 "$" → 解析成 0 →
科目视角预算列恒空(owner 提了 3 次)。presenter / project_views 两个 _to_float 同源, 一并修。
"""

import unittest

import pytest

from costflow.services.project_views import _to_float as pv_to_float
from costflow.views.presenter import _to_float as presenter_to_float

pytestmark = pytest.mark.unit


class ToFloatCurrencyTest(unittest.TestCase):
    def _check(self, fn):
        self.assertEqual(fn("$40,141.50"), 40141.5)  # ★ item8 根因: 带 $ 也要解析
        self.assertEqual(fn("40,141.50"), 40141.5)
        self.assertEqual(fn("$1,234"), 1234.0)
        self.assertEqual(fn(" $ 500 ".replace(" ", "")), 500.0)
        self.assertEqual(fn("(1,234.00)"), -1234.0)  # 会计负数括号
        self.assertEqual(fn(""), 0.0)
        self.assertEqual(fn(None), 0.0)
        self.assertEqual(fn("1.2%"), 0.0)  # % 仍解析失败→0(不改原语义)
        self.assertEqual(fn(1234.5), 1234.5)

    def test_presenter_to_float(self):
        self._check(presenter_to_float)

    def test_project_views_to_float(self):
        self._check(pv_to_float)


if __name__ == "__main__":
    unittest.main()
