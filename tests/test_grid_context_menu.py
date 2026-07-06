"""Tests for unified grid context menu and header filter serialization."""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
import unittest

from PyQt6.QtWidgets import QApplication, QWidget

from costflow.app.controllers.grid_interaction import GridInteractionMixin
from costflow.services.grid_filter_sort import (
    apply_header_state_to_rows,
    deserialize_header_filters,
    serialize_header_filters,
)
from costflow.services.i18n import label_for_language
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

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _grid_context_extra_section_label_audit():
    source = textwrap.dedent(
        inspect.getsource(GridInteractionMixin._v2_build_grid_context_extra_sections)
    )
    module = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(module):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    wrapped: list[str] = []
    raw: list[tuple[int, str]] = []
    for node in ast.walk(module):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        text = node.value
        if not CJK_RE.search(text):
            continue
        parent = parents.get(node)
        if (
            isinstance(parent, ast.Call)
            and isinstance(parent.func, ast.Name)
            and parent.func.id == "_lbl"
            and parent.args
            and parent.args[0] is node
        ):
            wrapped.append(text)
            continue
        raw.append((getattr(node, "lineno", -1), text))
    return wrapped, raw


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

    def test_grid_interaction_extra_section_labels_are_wrapped_and_translatable(self):
        wrapped, raw = _grid_context_extra_section_label_audit()
        self.assertFalse(raw, f"raw Chinese labels remain in extra-section seam: {raw}")
        self.assertTrue(wrapped, "expected wrapped labels in extra-section seam")
        bad = [text for text in wrapped if CJK_RE.search(label_for_language(text, "en"))]
        self.assertFalse(bad, f"wrapped labels still translate to Chinese in English mode: {bad}")


if __name__ == "__main__":
    unittest.main()
