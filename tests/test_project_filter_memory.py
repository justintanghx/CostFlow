"""项目筛选不再跨会话记忆 (owner 决定 2026-06-06)。

历史 bug: 一份"全选"项目名单被存进 user_prefs，重启后按精确匹配逐个二级行比对，
凡项目名不在旧名单里的二级行被静默隐藏 → 主界面只显示部分项目，与"打开被拆分行"
窗口不一致。修复: 项目筛选永不持久化/恢复 (source/header/combo 记忆保留)。
"""

import types
import unittest

from costflow.app.controllers.filtering import FilteringMixin


class _Stub:
    pass


def _bind(method):
    stub = _Stub()
    return stub, types.MethodType(method, stub)


class ProjectFilterMemoryTest(unittest.TestCase):
    def test_collect_project_filter_payload_is_always_empty(self):
        # 即便存在一个选了项目的项目筛选，也不再序列化它。
        stub, collect = _bind(FilteringMixin._v2_collect_project_filter_payload)

        class _State:
            selected_names = {"1538 San Fernando", "905 Warehouse"}
            mode = "包含"
            match_mode = "精确匹配"

        class _PF:
            def state(self):
                return _State()

        stub._v2_project_filter = _PF()
        self.assertEqual(collect(), {})

    def test_restore_active_filters_skips_project(self):
        # 恢复 source/header/combo，但不恢复 project（忽略历史"全选"快照）。
        stub, restore = _bind(FilteringMixin._v2_restore_active_filters)
        called = []

        class _Cache:
            def get_user_pref(self, key, default=None):
                return {
                    "source": {"flow_types": ["A"]},
                    "header": {"filters": {}},
                    "combo": {"conditions": []},
                    "project": {"selected_names": ["1538 San Fernando"]},
                }

        stub._costflow_cache = _Cache()
        stub._v2_restore_source_filter = lambda p: called.append(("source", p))
        stub._v2_restore_header_filter = lambda p: called.append(("header", p))
        stub._v2_restore_combo_filter = lambda p: called.append(("combo", p))
        stub._v2_restore_project_filter = lambda p: called.append(("project", p))

        restore()

        kinds = [k for k, _ in called]
        self.assertIn("source", kinds)
        self.assertIn("header", kinds)
        self.assertIn("combo", kinds)
        self.assertNotIn("project", kinds)  # project filter not restored


class ProjectFilterRecognizedCandidatesTest(unittest.TestCase):
    """项目筛选候选 = 「识别项目名称」字面值去重(非标准名各自成项, 无合成桶), 并预算每条记录匹配文本。"""

    def _stub(self, records):
        from costflow.app.controllers.project_resolution import ProjectResolutionMixin
        from costflow.project_map import Project, ProjectIndex

        captured = {}

        class _PF:
            def set_project_names(self, names):
                captured["names"] = list(names)

        class _Stub(ProjectResolutionMixin):
            pass

        stub = _Stub()
        stub._v2_project_filter = _PF()
        stub._costflow_projects = ProjectIndex(
            [Project("S1", "1049 Woodland Ave", door_number="1049", is_parent=True)]
        )
        stub._costflow_records = records
        return stub, captured

    def _rec(self, rid, addr):
        from costflow.schema import Record

        raw = {"sw_project_addr": addr}
        return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw))

    def test_candidates_are_recognized_names_literal_no_bucket(self):
        stub, captured = self._stub(
            [self._rec(1, "1049 Woodland Ave"), self._rec(2, "99999 Nowhere Rd")]
        )
        stub._refresh_project_filter_candidates()
        names = captured["names"]
        self.assertIn("1049 Woodland Ave", names)  # 识别项目名(命中标准)
        # 两层(owner 2026-06-07): 未匹配名按字面保留, 不归并到「无法对应」桶。
        self.assertIn("99999 Nowhere Rd", names)
        self.assertNotIn("无法与标准项目名称对应", names)
        # per-record match text precomputed
        self.assertEqual(stub._v2_record_recognized_filter_text[1], "1049 Woodland Ave")
        self.assertIn("99999 Nowhere Rd", stub._v2_record_recognized_filter_text[2])


if __name__ == "__main__":
    unittest.main()
