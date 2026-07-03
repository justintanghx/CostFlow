"""Tests for unified grid context menu and header filter serialization."""

from __future__ import annotations

import unittest

from PyQt6.QtWidgets import QApplication, QWidget

from costflow.services.grid_filter_sort import (
    apply_header_state_to_rows,
    deserialize_header_filters,
    serialize_header_filters,
)
from costflow.services.right_click_actions import (
    ACTION_DOWNLOAD,
    ACTION_MODIFY_DETAILS,
    ACTION_TRANSLATE,
    MenuAction,
)
from costflow.views.excel_header_menu import TEXT_CONTAINS, HeaderFilterSpec
from costflow.views.grid import GridRow
from costflow.views.grid_context_menu import (
    ACTION_LABELS_ZH,
    GridContextMenuRequest,
    build_grid_context_menu,
    populate_standard_grid_context_menu,
)


class HeaderFilterSpecSerializationTest(unittest.TestCase):
    def test_round_trip(self):
        spec = HeaderFilterSpec(
            column_key="flow_type",
            sort="asc",
            selected_values={"A", "B"},
            text_mode=TEXT_CONTAINS,
            text_query="pay",
            num_min=1.5,
            num_max=99.0,
        )
        restored = HeaderFilterSpec.from_dict(spec.to_dict())
        self.assertEqual(restored.column_key, "flow_type")
        self.assertEqual(restored.sort, "asc")
        self.assertEqual(restored.selected_values, {"A", "B"})
        self.assertEqual(restored.text_query, "pay")
        self.assertEqual(restored.num_min, 1.5)
        self.assertEqual(restored.num_max, 99.0)

    def test_serialize_map_round_trip(self):
        specs = {"k1": HeaderFilterSpec(column_key="k1", text_query="x")}
        blob = serialize_header_filters(specs)
        restored = deserialize_header_filters(blob)
        self.assertIn("k1", restored)
        self.assertTrue(restored["k1"].matches("prefix x suffix"))


class GridFilterSortTest(unittest.TestCase):
    def test_apply_header_filter_reduces_rows(self):
        rows = [
            GridRow("r1", 1, 0, cells={"name": "Alpha"}),
            GridRow("r2", 2, 0, cells={"name": "Beta"}),
        ]
        filters = {"name": HeaderFilterSpec(column_key="name", text_query="Alpha")}
        out = apply_header_state_to_rows(rows, filters, {}, column_keys={"name"})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].row_id, "r1")


class GridContextMenuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_standard_menu_uses_chinese_top_level_labels(self):
        parent = QWidget()
        menu_actions = (
            MenuAction(ACTION_MODIFY_DETAILS, "Modify details", True),
            MenuAction(ACTION_TRANSLATE, "Translate selected cells", True),
            MenuAction(ACTION_DOWNLOAD, "Download selected rows", True),
        )
        from PyQt6.QtWidgets import QMenu

        qmenu = QMenu(parent)
        populate_standard_grid_context_menu(
            qmenu,
            GridContextMenuRequest(
                parent=parent,
                global_pos=parent.mapToGlobal(parent.rect().topLeft()),
                service_actions=menu_actions,
                on_service_action=lambda _aid: None,
                copy_fn=lambda: None,
            ),
        )
        labels = [action.text() for action in qmenu.actions() if not action.isSeparator()]
        # 条 6: 标准块已去掉「查看修改详情/公式来源」(并入单元格历史) 与「下载所选行附件」
        # (去重并限到流程/科目视角), 故首项现为「翻译所选单元格」。
        self.assertEqual(labels[0], ACTION_LABELS_ZH[ACTION_TRANSLATE])
        self.assertNotIn(ACTION_LABELS_ZH[ACTION_MODIFY_DETAILS], labels)
        self.assertNotIn(ACTION_LABELS_ZH[ACTION_DOWNLOAD], labels)
        self.assertTrue(any("复制" in label for label in labels))
        self.assertNotIn("统一动作服务", labels)

    def test_menu_labels_translate_to_english(self):
        # E-M3(req#4): 英文界面右键菜单显英文(菜单每次重建, 经 i18n.label 翻译)。
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import set_language
        from costflow.views.grid_context_menu import GridContextMenuSection

        self.addCleanup(lambda: set_language("zh"))
        parent = QWidget()
        set_language("en")
        from PyQt6.QtWidgets import QMenu

        qmenu = QMenu(parent)
        populate_standard_grid_context_menu(
            qmenu,
            GridContextMenuRequest(
                parent=parent,
                global_pos=parent.mapToGlobal(parent.rect().topLeft()),
                service_actions=(MenuAction(ACTION_TRANSLATE, "x", True),),
                on_service_action=lambda _aid: None,
                copy_fn=lambda: None,
                extra_sections=(
                    GridContextMenuSection(actions=[("查看该笔合同", lambda: None, True)]),
                ),
            ),
        )
        labels = [a.text() for a in qmenu.actions() if not a.isSeparator()]
        self.assertIn("Translate Selected Cell", labels)
        self.assertIn("Copy Cell (Ctrl+C)", labels)
        self.assertIn("View This Contract", labels)

    def test_build_grid_context_menu_returns_actions(self):
        parent = QWidget()
        menu = build_grid_context_menu(
            GridContextMenuRequest(
                parent=parent,
                global_pos=parent.mapToGlobal(parent.rect().topLeft()),
                service_actions=(MenuAction(ACTION_TRANSLATE, "t", True),),
                on_service_action=lambda _aid: None,
            )
        )
        self.assertTrue(menu.actions())

    def test_extra_action_trigger_ignores_checked_argument(self):
        from costflow.views.grid_context_menu import GridContextMenuSection

        parent = QWidget()
        calls = []
        menu = build_grid_context_menu(
            GridContextMenuRequest(
                parent=parent,
                global_pos=parent.mapToGlobal(parent.rect().topLeft()),
                service_actions=(),
                on_service_action=lambda _aid: None,
                extra_sections=(
                    GridContextMenuSection(
                        actions=[("删除明细行", lambda: calls.append("deleted"), True)]
                    ),
                ),
            )
        )
        action = next(a for a in menu.actions() if a.text() == "删除明细行")
        action.triggered.emit(True)
        self.assertEqual(calls, ["deleted"])


if __name__ == "__main__":
    unittest.main()
