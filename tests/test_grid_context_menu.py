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
from costflow.services.i18n import current_language, set_language, t, t_for_language
from costflow.services.right_click_actions import (
    ACTION_DOWNLOAD,
    ACTION_MODIFY_DETAILS,
    MenuAction,
)
from costflow.views.excel_header_menu import TEXT_CONTAINS, HeaderFilterSpec
from costflow.views.grid import GridRow
from costflow.views.grid_columns import ViewMode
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
    keys: list[str] = []
    raw: list[tuple[int, str]] = []
    for node in ast.walk(module):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_ui_t"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            keys.append(node.args[0].value)
            continue
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        text = node.value
        if not CJK_RE.search(text):
            continue
        raw.append((getattr(node, "lineno", -1), text))
    return keys, raw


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
        previous_language = current_language()
        self.addCleanup(set_language, previous_language)
        set_language("zh")

        parent = QWidget()
        menu_actions = (
            MenuAction(ACTION_MODIFY_DETAILS, "Modify details", True),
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
        self.assertNotIn("translate.selected_cells", [a.property("costflow_action_id") for a in qmenu.actions()])
        self.assertNotIn(ACTION_LABELS_ZH[ACTION_MODIFY_DETAILS], labels)
        self.assertNotIn(ACTION_LABELS_ZH[ACTION_DOWNLOAD], labels)
        self.assertTrue(any("复制" in label for label in labels))
        self.assertNotIn("统一动作服务", labels)

    def test_menu_labels_translate_to_english(self):
        # E-M3(req#4): 英文界面右键菜单从稳定 key 解析为英文。
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import set_language
        from costflow.views.grid_context_menu import GridContextMenuSection

        self.addCleanup(set_language, current_language())
        parent = QWidget()
        set_language("en")
        from PyQt6.QtWidgets import QMenu

        qmenu = QMenu(parent)
        populate_standard_grid_context_menu(
            qmenu,
            GridContextMenuRequest(
                parent=parent,
                global_pos=parent.mapToGlobal(parent.rect().topLeft()),
                service_actions=(),
                on_service_action=lambda _aid: None,
                copy_fn=lambda: None,
                extra_sections=(
                    GridContextMenuSection(
                        actions=[(t("ui.chrome.view_this_contract"), lambda: None, True)]
                    ),
                ),
            ),
        )
        labels = [a.text() for a in qmenu.actions() if not a.isSeparator()]
        self.assertNotIn("Translate Selected Cell", labels)
        self.assertIn("Copy Cell (Ctrl+C)", labels)
        self.assertIn("View This Contract", labels)

    def test_build_grid_context_menu_returns_actions(self):
        parent = QWidget()
        menu = build_grid_context_menu(
            GridContextMenuRequest(
                parent=parent,
                global_pos=parent.mapToGlobal(parent.rect().topLeft()),
                service_actions=(),
                copy_fn=lambda: None,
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
        keys, raw = _grid_context_extra_section_label_audit()
        self.assertFalse(raw, f"raw Chinese labels remain in extra-section seam: {raw}")
        self.assertTrue(keys, "expected stable translation keys in extra-section seam")
        bad = [key for key in keys if CJK_RE.search(t_for_language(key, "en"))]
        self.assertFalse(bad, f"stable keys still resolve to Chinese in English mode: {bad}")

    def test_cloud_selection_keeps_grid_identity_and_authoritative_flow_url(self):
        url = "https://www.larksuite.com/base/authoritative-row"
        row = GridRow(
            "wire-row-key",
            7,
            0,
            cells={"attachment": "有/1"},
            raw_cells={
                "row_id": "source-row-1",
                "source_key": "speed_lark",
                "record_key": "record-1",
                "flow_url": url,
            },
        )

        class Model:
            def rows(self):
                return [row]

        class Grid:
            def grid_model(self):
                return Model()

            def selectionModel(self):
                raise RuntimeError("use context-menu anchor")

        class Window(GridInteractionMixin):
            _v2_view_mode = "flow"

        context = Window()._v2_selection_context_from_grid(
            Grid(), "wire-row-key", "attachment"
        )

        self.assertEqual(len(context.rows), 1)
        self.assertEqual(context.rows[0].row_id, "wire-row-key")
        self.assertEqual(context.rows[0].flow_url, url)

    def test_cloud_link_action_is_disabled_without_a_unique_authoritative_url(self):
        class Window(GridInteractionMixin):
            _v2_view_mode = ViewMode.FLOW

            def _v2_cloud_authority_active(self):
                return True

            def _v2_grid_row_values_for_context(self, row_id, grid=None):
                del row_id, grid
                return {"attachment": "有/1"}

        sections = Window()._v2_build_grid_context_extra_sections(
            "group-row", "attachment", grid=None
        )

        self.assertEqual(len(sections), 1)
        self.assertEqual(sections[0].actions[0][3], "source_row.open_link")
        self.assertFalse(sections[0].actions[0][2])


if __name__ == "__main__":
    unittest.main()
