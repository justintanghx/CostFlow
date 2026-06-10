"""M9 / R13: 导入/更新「新增行」短暂标色——流程视角把新增 record 行就地标浅黄。"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from costflow.app.controllers.grid_controller import GridMixin  # noqa: E402
from costflow.schema import record_id_for_key  # noqa: E402
from costflow.views.grid import GridRow  # noqa: E402
from costflow.views.grid_columns import ViewMode  # noqa: E402

FLASH = "#FFF6C8"


class _Stub:
    pass


def _rows():
    return [
        GridRow(row_id="a", record_id=record_id_for_key("k1"), level=0, is_group=False),
        GridRow(row_id="b", record_id=record_id_for_key("k2"), level=0, is_group=False),
        GridRow(row_id="g", record_id=record_id_for_key("k1"), level=0, is_group=True),
    ]


class ImportFlashTest(unittest.TestCase):
    def test_flow_view_flashes_only_new_leaf_rows(self):
        s = _Stub()
        s._v2_view_mode = ViewMode.FLOW
        s._v2_flash_record_ids = {record_id_for_key("k1")}
        rows = _rows()
        GridMixin._v2_apply_import_flash(s, rows)
        self.assertEqual(rows[0].background, FLASH)  # 新增叶子行标色
        self.assertNotEqual(rows[1].background, FLASH)  # 非新增行不动
        self.assertNotEqual(rows[2].background, FLASH)  # 分组行不动

    def test_non_flow_view_no_flash(self):
        s = _Stub()
        s._v2_view_mode = ViewMode.COST_CODE
        s._v2_flash_record_ids = {record_id_for_key("k1")}
        rows = _rows()
        GridMixin._v2_apply_import_flash(s, rows)
        self.assertIsNone(rows[0].background)

    def test_no_flash_set_is_noop(self):
        s = _Stub()
        s._v2_view_mode = ViewMode.FLOW
        s._v2_flash_record_ids = None
        rows = _rows()
        GridMixin._v2_apply_import_flash(s, rows)  # 不抛
        self.assertIsNone(rows[0].background)


if __name__ == "__main__":
    unittest.main()
