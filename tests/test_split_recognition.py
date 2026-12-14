"""1C-2: per-二级行 project recognition.

Each 二级行 already carries its split project name, so we recognise that string
directly (no re-splitting the 一级 address). Yellow 待确认 only for 多义/识别不出;
a unique match (even door-only) is a settled recognition.
"""

import unittest

from costflow.project_map import (
    Project,
    ProjectIndex,
    ProjectResolver,
    recognize_split_project,
)


def _resolver():
    return ProjectResolver(
        ProjectIndex(
            [
                Project("S2000-00", "9 Oak Avenue", door_number="9", is_parent=True),
                Project(
                    "S3000-00", "9 Oak Street", door_number="9", is_parent=True
                ),  # same door# → 多义
                Project(
                    "S1000-00", "2 Lowery Drive", door_number="2", is_parent=True
                ),  # unique door#
                Project("S4000-00", "924 Magnolia Dr", door_number="924", is_parent=True),
            ]
        )
    )


class SplitRecognitionTest(unittest.TestCase):
    def test_unique_door_number_is_recognised_not_yellow(self):
        # 只有一个门牌号 2 的项目 → 唯一匹配 → 识别成功，不标黄。
        r = recognize_split_project(_resolver(), "2")
        self.assertEqual(r.project_id, "S1000-00")
        self.assertEqual(r.project_name, "2 Lowery Drive")
        self.assertFalse(r.needs_confirm)

    def test_exact_name_is_recognised(self):
        r = recognize_split_project(_resolver(), "924 Magnolia Dr")
        self.assertEqual(r.project_id, "S4000-00")
        self.assertFalse(r.needs_confirm)

    def test_ambiguous_door_number_is_yellow_with_no_single_name(self):
        # 门牌号 9 对应两个项目 → 多义 → 标黄待确认，不强行选一个。
        r = recognize_split_project(_resolver(), "9")
        self.assertEqual(r.state, "ambiguous")
        self.assertEqual(r.project_id, "")
        self.assertTrue(r.needs_confirm)

    def test_unmatched_is_yellow(self):
        r = recognize_split_project(_resolver(), "99999 Nowhere Rd")
        self.assertEqual(r.state, "unmatched")
        self.assertEqual(r.project_name, "99999 Nowhere Rd")
        self.assertEqual(r.project_id, "")
        self.assertTrue(r.needs_confirm)

    def test_empty_token_is_unmatched(self):
        r = recognize_split_project(_resolver(), "")
        self.assertTrue(r.needs_confirm)


if __name__ == "__main__":
    unittest.main()
