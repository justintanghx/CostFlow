"""条27: 主数据视角「本次导入/新增行」高亮(浅黄, 持续到保存)。

R13 流程视角瞬时高亮 + 条27 主数据持久高亮 共用 ``_v2_apply_import_flash``。本测试守住:
- ``_v2_mark_imported`` 按 scope 累积实体 id;
- 各主数据视角按 ``raw_cells`` 实体 id 命中即标 ``IMPORTED_NEW``, 未标记/别 scope 不动;
- ``_v2_clear_imported_marks`` 清空并刷新(保存后);
- R13 流程视角 record_id 瞬时高亮仍生效。
"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from costflow.app.controllers.grid_controller import GridMixin  # noqa: E402
from costflow.schema import record_id_for_key  # noqa: E402
from costflow.ui_colors import IMPORTED_NEW  # noqa: E402
from costflow.views.grid import GridRow  # noqa: E402
from costflow.views.grid_columns import ViewMode  # noqa: E402


class _Stub:
    pass


def _supplier_rows():
    return [
        GridRow(row_id="supplier-V1", record_id=-1, level=0, raw_cells={"vendor_id": "V1"}),
        GridRow(row_id="supplier-V2", record_id=-1, level=0, raw_cells={"vendor_id": "V2"}),
    ]


class MarkImportedTest(unittest.TestCase):
    def test_mark_imported_accumulates_per_scope(self):
        s = _Stub()
        GridMixin._v2_mark_imported(s, "vendor", ["V1"])
        GridMixin._v2_mark_imported(s, "vendor", ["V3", ""])  # 空串忽略
        GridMixin._v2_mark_imported(s, "off_process_cost", ["W9"])
        self.assertEqual(s._v2_imported_ids["vendor"], {"V1", "V3"})
        self.assertEqual(s._v2_imported_ids["off_process_cost"], {"W9"})

    def test_mark_imported_empty_is_noop(self):
        s = _Stub()
        GridMixin._v2_mark_imported(s, "vendor", [])
        self.assertFalse(getattr(s, "_v2_imported_ids", None))

    def test_supplier_view_highlights_marked_vendor(self):
        s = _Stub()
        s._v2_view_mode = ViewMode.SUPPLIER
        s._v2_imported_ids = {"vendor": {"V2"}}
        rows = _supplier_rows()
        GridMixin._v2_apply_import_flash(s, rows)
        self.assertIsNone(rows[0].background)  # V1 未标
        self.assertEqual(rows[1].background, IMPORTED_NEW)  # V2 标黄

    def test_other_scope_does_not_leak_into_supplier(self):
        s = _Stub()
        s._v2_view_mode = ViewMode.SUPPLIER
        s._v2_imported_ids = {"off_process_cost": {"V2"}}  # 错 scope
        rows = _supplier_rows()
        GridMixin._v2_apply_import_flash(s, rows)
        self.assertIsNone(rows[1].background)

    def test_cost_code_dict_view_highlights_by_code(self):
        s = _Stub()
        s._v2_view_mode = ViewMode.COST_CODE_DICT
        s._v2_imported_ids = {"cost_code_dict": {"01-00-0000"}}
        rows = [
            GridRow(
                row_id="cost-code-dict-01-00-0000",
                record_id=-1,
                level=0,
                raw_cells={"code": "01-00-0000"},
            ),
            GridRow(
                row_id="cost-code-dict-02-00-0000",
                record_id=-1,
                level=0,
                raw_cells={"code": "02-00-0000"},
            ),
        ]
        GridMixin._v2_apply_import_flash(s, rows)
        self.assertEqual(rows[0].background, IMPORTED_NEW)
        self.assertIsNone(rows[1].background)

    def test_no_marks_is_noop(self):
        s = _Stub()
        s._v2_view_mode = ViewMode.SUPPLIER
        rows = _supplier_rows()
        GridMixin._v2_apply_import_flash(s, rows)  # 无 _v2_imported_ids 不抛
        self.assertIsNone(rows[0].background)

    def test_clear_imported_marks_empties_and_repaints_locally(self):
        s = _Stub()
        s._v2_imported_ids = {"vendor": {"V1"}}
        calls = []
        s._v2_repaint_local_highlight_state = lambda: calls.append("local-repaint")
        s._v2_refresh_grid = lambda *a, **k: calls.append("cloud-read")
        GridMixin._v2_clear_imported_marks(s)
        self.assertEqual(s._v2_imported_ids, {})
        self.assertEqual(calls, ["local-repaint"])

    def test_flow_record_flash_still_works(self):
        s = _Stub()
        s._v2_view_mode = ViewMode.FLOW
        s._v2_flash_record_ids = {record_id_for_key("k1")}
        rows = [
            GridRow(row_id="a", record_id=record_id_for_key("k1"), level=0, is_group=False),
            GridRow(row_id="b", record_id=record_id_for_key("k2"), level=0, is_group=False),
        ]
        GridMixin._v2_apply_import_flash(s, rows)
        self.assertEqual(rows[0].background, IMPORTED_NEW)
        self.assertIsNone(rows[1].background)


if __name__ == "__main__":
    unittest.main()
