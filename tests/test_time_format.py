"""bug D3(owner 2026-06-23): 全软件统一北京时间口径(云端 UTC → 显示 UTC+8, 不随本机时区)。"""

import unittest

import pytest

from costflow.services.time_format import beijing_str

pytestmark = pytest.mark.unit


class BeijingStrTest(unittest.TestCase):
    def test_iso_utc_z_to_beijing(self):
        self.assertEqual(beijing_str("2026-06-23T02:30:45Z"), "2026-06-23 10:30:45")

    def test_iso_utc_offset_to_beijing(self):
        self.assertEqual(beijing_str("2026-06-23T02:30:45+00:00"), "2026-06-23 10:30:45")

    def test_iso_naive_treated_as_utc(self):
        self.assertEqual(beijing_str("2026-06-23T02:30:45"), "2026-06-23 10:30:45")

    def test_tz_aware_not_double_added(self):
        # 已带 +08:00 → 归一到 UTC 再 +8, 不重复加。
        self.assertEqual(beijing_str("2026-06-23T02:30:45+08:00"), "2026-06-23 02:30:45")

    def test_epoch_seconds(self):
        # 0 epoch = 1970-01-01 00:00:00 UTC → 北京 08:00:00。
        self.assertEqual(beijing_str("0"), "1970-01-01 08:00:00")
        self.assertEqual(beijing_str(0), "1970-01-01 08:00:00")

    def test_without_seconds(self):
        self.assertEqual(
            beijing_str("2026-06-23T02:30:45Z", with_seconds=False), "2026-06-23 10:30"
        )

    def test_bad_values_returned_as_is(self):
        self.assertEqual(beijing_str(""), "")
        self.assertEqual(beijing_str(None), "")
        self.assertEqual(beijing_str("not-a-time"), "not-a-time")


if __name__ == "__main__":
    unittest.main()
