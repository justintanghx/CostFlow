"""owner 2026-06-23 五处报障修复回归(合同台账可见性 + 归属合同删除/项目化下拉 + 下拉清空/已选 + 输入框放大)。

- bug1: 在某项目下新增合同 → 该合同预挂到该项目(在该项目台账可见可编辑)。
- bug2: 「归属合同」按 Delete / 清空选项 → 强制空(不再被自动识别填回)。
- bug3: 下拉编辑器有「清空选项」按钮 + 展示当前已选 + 已选项置顶。
- bug4: 单元格输入框字号放大(看得清打字)。
- bug5: 「归属合同」下拉只列**当前项目**合同, 富标签(拆分项目 ｜ 合同范围 ｜ 供应商 ｜ 金额), 标签可逆映射回 id。
"""

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QStyleOptionViewItem

from costflow.services.i18n import current_language, set_language
from costflow.views.grid import (
    _EDITOR_FONT_PT,
    FilterDropdownEditor,
    Grid,
    GridChoice,
    GridDelegate,
    GridRow,
    MultiFilterDropdownEditor,
    _selected_first,
)
from costflow.views.grid_columns import ViewMode

_app = QApplication.instance() or QApplication([])


@contextmanager
def _test_language(language):
    """Set only this test's UI language and restore its caller's state."""
    previous = current_language()
    try:
        set_language(language)
        yield
    finally:
        set_language(previous)


@pytest.fixture
def chinese_loaded_window(loaded_window):
    # MainWindow startup may choose a language, so set this after it is loaded.
    with _test_language("zh"):
        yield loaded_window


class SelectedFirstTest(unittest.TestCase):
    def test_checked_options_move_to_front_preserving_order(self):
        opts = ["A", "B", "C", "D"]
        self.assertEqual(_selected_first(opts, {"C"}), ["C", "A", "B", "D"])
        self.assertEqual(_selected_first(opts, {"A", "D"}), ["A", "D", "B", "C"])
        self.assertEqual(_selected_first(opts, set()), ["A", "B", "C", "D"])

    def test_matches_bare_code_prefix(self):
        opts = ["06-11-0010 Framing", "09-91-0010 Painting"]
        # 已选集只有裸码也能把对应富标签置顶。
        self.assertEqual(_selected_first(opts, {"09-91-0010"})[0], "09-91-0010 Painting")


class FilterDropdownEditorTest(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(_test_language("zh"))

    def test_contract_scope_explicit_unknown_reaches_cell_edit(self):
        known = "01-01-0010 Known"
        unknown = "01-10-9999 Unmatched scope"
        for initial in ("", known):
            with self.subTest(initial=initial):
                grid = Grid(dropdown_provider=lambda _key, _row: [known])
                self.addCleanup(grid.deleteLater)
                row = GridRow(
                    row_id="allocation-1", record_id=-1, level=0,
                    cells={"led_scope_code": initial},
                    raw_cells={"led_scope_code": initial},
                    editable_override={"led_scope_code"},
                )
                grid.apply_state(rows=[row], mode=ViewMode.CONTRACT_LEDGER)
                model = grid.grid_model()
                column = next(i for i, col in enumerate(model.columns())
                              if col.key == "led_scope_code")
                index = model.index(0, column)
                delegate = GridDelegate(lambda _key, _row: [known], grid)
                editor = delegate.createEditor(grid, QStyleOptionViewItem(), index)
                self.addCleanup(editor.deleteLater)
                emitted = []
                grid.cellEdited.connect(lambda *args, output=emitted: output.append(args))
                delegate.commitData.connect(
                    lambda ed, owner=delegate, target=model, cell=index: owner.setModelData(ed, target, cell)
                )
                editor._search.setText(unknown)
                assert emitted == []
                assert editor.currentText() == initial
                editor._search.returnPressed.emit()
                assert emitted == [("allocation-1", "led_scope_code", initial, unknown)]
                assert row.raw_cells["led_scope_code"] == initial

    def test_unknown_search_keeps_other_dropdowns_strict(self):
        editor = FilterDropdownEditor(["Known"], "Known")
        self.addCleanup(editor.deleteLater)
        emitted = []
        editor.list_item_clicked.connect(lambda: emitted.append(editor.currentText()))
        editor._search.setText("Unknown")
        editor._search.returnPressed.emit()
        assert emitted == []
        assert editor.currentText() == "Known"

    def test_custom_scope_escape_and_known_choice_preserve_commit_rules(self):
        editor = FilterDropdownEditor(["Known code"], "Known code", allow_custom=True)
        self.addCleanup(editor.deleteLater)
        emitted = []
        editor.list_item_clicked.connect(lambda: emitted.append(editor.currentText()))
        editor._search.setText("Unknown code")
        QTest.keyClick(editor._search, Qt.Key.Key_Escape)
        assert emitted == []
        assert editor.currentText() == "Known code"
        editor._search.setText("Known")
        editor._search.returnPressed.emit()
        assert emitted == ["Known code"]
        editor._search.setText("Known code")
        editor._clear_btn.click()
        assert emitted == ["Known code", ""]

    def test_contract_choice_with_pipe_keeps_its_whole_identity(self):
        choice = GridChoice("Plumbing | Phase 2", "contract-1")
        editor = FilterDropdownEditor([choice.label], choice.label)
        self.addCleanup(editor.deleteLater)
        editor._grid_choices = {choice.label: choice}
        calls = []
        model = SimpleNamespace(setData=lambda *args: calls.append(args))
        delegate = GridDelegate(lambda _key, _row: [], None)
        self.addCleanup(delegate.deleteLater)
        delegate.setModelData(editor, model, None)
        assert calls[0][1] == choice

    def test_search_focus_is_deferred_until_qt_installs_the_editor(self):
        with patch("costflow.views.grid.QTimer.singleShot") as defer_focus:
            ed = FilterDropdownEditor(["甲", "乙"], "甲")
        self.addCleanup(ed.deleteLater)

        defer_focus.assert_called_once_with(0, ed._search.setFocus)

    def test_has_clear_button_and_summary_shows_current(self):
        ed = FilterDropdownEditor(["甲", "乙", "丙"], "乙")
        self.addCleanup(ed.deleteLater)
        assert "乙" in ed._summary.text()  # bug3: 展示当前已选
        assert ed._clear_btn.text() == "清空选项"  # bug3: 清空按钮
        # bug4: 字号放大到可读
        assert ed._search.font().pointSize() >= _EDITOR_FONT_PT
        # 已选项置顶(bug3): "乙" 排到第一个
        assert ed._list.item(0).text() == "乙"

    def test_clear_empties_value_and_commits(self):
        ed = FilterDropdownEditor(["甲", "乙"], "甲")
        self.addCleanup(ed.deleteLater)
        fired = []
        ed.list_item_clicked.connect(lambda: fired.append(ed.currentText()))
        ed._clear()
        assert ed.currentText() == ""  # 清空 = 该格变空
        assert fired == [""]  # 立即提交空值
        assert "未选" in ed._summary.text()

    def test_typed_choice_displays_label_but_emits_semantic_value(self):
        choices = [
            GridChoice("Building Area", "building_area"),
            GridChoice("Living Area", "living_area"),
        ]
        grid = Grid(dropdown_provider=lambda _key, _row: choices)
        self.addCleanup(grid.deleteLater)
        row = GridRow(
            row_id="project-1",
            record_id=-1,
            level=0,
            cells={"project_info_area_type": "Building Area"},
            raw_cells={"project_info_area_type": "building_area"},
            editable_override={"project_info_area_type"},
        )
        grid.apply_state(rows=[row], mode=ViewMode.PROJECT_INFO)
        model = grid.grid_model()
        column = next(
            index
            for index, item in enumerate(model.columns())
            if item.key == "project_info_area_type"
        )
        index = model.index(0, column)
        delegate = GridDelegate(lambda _key, _row: choices, grid)
        editor = delegate.createEditor(grid, QStyleOptionViewItem(), index)
        self.addCleanup(editor.deleteLater)
        editor.set_value("Living Area")
        emitted = []
        grid.cellEdited.connect(lambda *args: emitted.append(args))

        delegate.setModelData(editor, model, index)

        assert model.data(index, Qt.ItemDataRole.DisplayRole) == "Living Area"
        assert model.data(index, model.SEMANTIC_EDIT_ROLE) == "living_area"
        assert row.raw_cells["project_info_area_type"] == "building_area"
        assert emitted == [
            ("project-1", "project_info_area_type", "building_area", "living_area")
        ]

    def test_typed_multi_choice_emits_project_names_not_display_numbers(self):
        choices = [
            GridChoice("DISPLAY-1  Alpha Project", "Alpha Project"),
            GridChoice("DISPLAY-2  Beta Project", "Beta Project"),
        ]
        grid = Grid(dropdown_provider=lambda _key, _row: choices)
        self.addCleanup(grid.deleteLater)
        row = GridRow(
            row_id="flow-1",
            record_id=1,
            level=1,
            cells={"recognized_project_name": "DISPLAY-1  Alpha Project"},
            raw_cells={"recognized_project_name": "Alpha Project"},
            semantic_edit_values={"recognized_project_name": "Alpha Project"},
            editable_override={"recognized_project_name"},
        )
        grid.apply_state(rows=[row], mode=ViewMode.FLOW)
        model = grid.grid_model()
        column = next(
            index
            for index, item in enumerate(model.columns())
            if item.key == "recognized_project_name"
        )
        index = model.index(0, column)
        delegate = GridDelegate(lambda _key, _row: choices, grid)
        editor = delegate.createEditor(grid, QStyleOptionViewItem(), index)
        self.addCleanup(editor.deleteLater)
        assert isinstance(editor, MultiFilterDropdownEditor)
        editor.set_value("DISPLAY-1  Alpha Project | DISPLAY-2  Beta Project")
        emitted = []
        grid.cellEdited.connect(lambda *args: emitted.append(args))

        delegate.setModelData(editor, model, index)

        assert model.data(index, Qt.ItemDataRole.DisplayRole) == (
            "DISPLAY-1  Alpha Project | DISPLAY-2  Beta Project"
        )
        assert model.data(index, model.SEMANTIC_EDIT_ROLE) == "Alpha Project | Beta Project"
        assert emitted == [
            (
                "flow-1",
                "recognized_project_name",
                "Alpha Project",
                "Alpha Project | Beta Project",
            )
        ]

    def test_plain_business_text_that_matches_a_system_label_is_not_canonicalized(self):
        grid = Grid()
        self.addCleanup(grid.deleteLater)
        row = GridRow(
            row_id="project-1",
            record_id=-1,
            level=0,
            cells={"project_info_project_name": "Building Area"},
            raw_cells={"project_info_project_name": "Building Area"},
            editable_override={"project_info_project_name"},
        )
        grid.apply_state(rows=[row], mode=ViewMode.PROJECT_INFO)
        model = grid.grid_model()
        column = next(
            index
            for index, item in enumerate(model.columns())
            if item.key == "project_info_project_name"
        )
        index = model.index(0, column)
        emitted = []
        grid.cellEdited.connect(lambda *args: emitted.append(args))

        assert model.setData(index, "Yes", Qt.ItemDataRole.EditRole)

        assert emitted == [("project-1", "project_info_project_name", "Building Area", "Yes")]


def test_system_dropdown_provider_uses_explicit_bilingual_keys_and_stable_values(
    loaded_window,
):
    row = GridRow(row_id="project-1", record_id=-1, level=0)
    with _test_language("en"):
        yes_no = loaded_window._dropdown_options("yes_no", row)
        project_areas = loaded_window._dropdown_options("project_area_types", row)
        sub_row = loaded_window._dropdown_options("sub_row", row)
        assert [(item.label, item.semantic_value) for item in yes_no] == [
            ("Yes", "yes"),
            ("No", "no"),
        ]
        assert [(item.label, item.semantic_value) for item in project_areas] == [
            ("Building Area", "building_area"),
            ("Living Area", "living_area"),
        ]
        assert [(item.label, item.semantic_value) for item in sub_row] == [
            ("Sub-row", "yes")
        ]


class MultiFilterDropdownEditorTest(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(_test_language("zh"))

    def test_search_focus_is_deferred_until_qt_installs_the_editor(self):
        with patch("costflow.views.grid.QTimer.singleShot") as defer_focus:
            ed = MultiFilterDropdownEditor(["A", "B"], "A")
        self.addCleanup(ed.deleteLater)

        defer_focus.assert_called_once_with(0, ed._search.setFocus)

    def test_summary_live_and_clear_unchecks_all(self):
        ed = MultiFilterDropdownEditor(["A", "B", "C"], "A | C")
        self.addCleanup(ed.deleteLater)
        # bug3: 已选项置顶 + 摘要显示已勾选
        assert {ed._list.item(0).text(), ed._list.item(1).text()} == {"A", "C"}
        assert "A" in ed._summary.text() and "C" in ed._summary.text()
        assert ed.currentText() == "A | C"
        # bug3: 清空选项 → 全部取消勾选(不立即关, 摘要更新)
        ed._clear()
        assert ed.currentText() == ""
        assert "未选" in ed._summary.text()
        assert ed._clear_btn.text() == "清空选项"
        assert ed._search.font().pointSize() >= _EDITOR_FONT_PT  # bug4


class DropdownLanguageIsolationTest(unittest.TestCase):
    def test_chinese_dropdown_cases_restore_each_incoming_language(self):
        self.addCleanup(set_language, current_language())
        cases = (
            (FilterDropdownEditorTest, "test_has_clear_button_and_summary_shows_current"),
            (FilterDropdownEditorTest, "test_clear_empties_value_and_commits"),
            (MultiFilterDropdownEditorTest, "test_summary_live_and_clear_unchecks_all"),
        )
        for language in ("en", "zh"):
            for case_type, method in cases:
                with self.subTest(language=language, method=method):
                    set_language(language)
                    result = unittest.TestResult()
                    case_type(method).run(result)
                    self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
                    self.assertEqual(current_language(), language)

    def test_language_scope_restores_after_failure(self):
        self.addCleanup(set_language, current_language())
        for language in ("en", "zh"):
            with self.subTest(language=language):
                set_language(language)
                with self.assertRaisesRegex(RuntimeError, "test failure"):
                    with _test_language("zh" if language == "en" else "en"):
                        raise RuntimeError("test failure")
                self.assertEqual(current_language(), language)


class GridDeleteKeyTest(unittest.TestCase):
    def test_delete_clears_current_cell_and_emits(self):
        # bug2: 选中单元格按 Delete → 清空该格 + 触发 cellEdited(new="")(归属合同据此强制空)。
        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QKeyEvent

        from costflow.views.grid import Grid, GridRow
        from costflow.views.grid_columns import ViewMode

        g = Grid()
        self.addCleanup(g.deleteLater)
        r = GridRow(row_id="leaf-1", record_id=1, level=3)
        r.cells["attributed_contract"] = "错误识别的合同"
        r.editable_override.add("attributed_contract")
        g.apply_state(rows=[r], mode=ViewMode.FLOW)
        _app.processEvents()
        model = g.grid_model()
        col = next(i for i, c in enumerate(model.columns()) if c.key == "attributed_contract")
        idx = model.index(0, col)
        g.setCurrentIndex(idx)
        fired = []
        g.cellEdited.connect(lambda rid, key, old, new: fired.append((rid, key, old, new)))
        g.keyPressEvent(
            QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
        )
        assert fired == [("leaf-1", "attributed_contract", "错误识别的合同", "")]
        assert model.data(idx, Qt.ItemDataRole.DisplayRole) == ""


# ---- 窗口级(bug1/2/5): 用 loaded_window fixture ---------------------------------


def test_ledger_add_contract_prefills_scoped_project(loaded_window):
    # bug1: 在某项目范围下新增合同 → 新合同 project_id = 该项目(故在该项目台账可见可编辑)。
    from costflow.db import ContractLedgerDAO
    from costflow.services.scoped_views import SCOPE_PROJECT_ID_KEY, Scope

    w = loaded_window
    dao = ContractLedgerDAO(w._costflow_db)
    before = {str(c["id"]) for c in dao.list_contracts("local")}
    w._nav_scope = Scope(SCOPE_PROJECT_ID_KEY, "P-A")
    w._v2_ledger_add_contract()
    new = [c for c in dao.list_contracts("local") if str(c["id"]) not in before]
    assert len(new) == 1
    assert str(new[0]["project_id"]) == "P-A"


def test_ledger_add_contract_global_no_prefill(loaded_window):
    from costflow.db import ContractLedgerDAO

    w = loaded_window
    dao = ContractLedgerDAO(w._costflow_db)
    before = {str(c["id"]) for c in dao.list_contracts("local")}
    w._nav_scope = None  # 全局
    w._v2_ledger_add_contract()
    new = [c for c in dao.list_contracts("local") if str(c["id"]) not in before]
    assert len(new) == 1
    assert str(new[0]["project_id"] or "") == ""  # 全局新增不预挂项目


def test_cloud_ledger_add_contract_requires_exact_single_project_scope(chinese_loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    window = chinese_loaded_window
    monkeypatch.setattr(window, "_v2_cloud_authority_active", lambda: True)
    submissions = []
    monkeypatch.setattr(
        window,
        "_v2_submit_authoritative_action",
        lambda **kwargs: submissions.append(kwargs),
    )
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, title, message: warnings.append((title, message))),
    )

    invalid_scopes = [
        None,
        SimpleNamespace(scope_type="project_id", keys=lambda: ("P-A", "P-B")),
    ]
    for scope in invalid_scopes:
        window._nav_scope = scope
        window._v2_ledger_add_contract()

    assert submissions == []
    assert warnings == [
        (
            "新增合同",
            "云端新增合同只能在单个项目范围内进行。请先进入一个项目的合同台账。",
        ),
        (
            "新增合同",
            "云端新增合同只能在单个项目范围内进行。请先进入一个项目的合同台账。",
        ),
    ]


def test_cloud_ledger_add_contract_cancel_or_blank_name_does_not_submit(chinese_loaded_window, monkeypatch):
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    window = chinese_loaded_window
    window._nav_scope = SimpleNamespace(scope_type="project_id", keys=lambda: ("P-A",))
    monkeypatch.setattr(window, "_v2_cloud_authority_active", lambda: True)
    answers = iter([("ignored", False), ("   ", True)])
    monkeypatch.setattr(
        QInputDialog,
        "getText",
        staticmethod(lambda *_args, **_kwargs: next(answers)),
    )
    submissions = []
    monkeypatch.setattr(
        window,
        "_v2_submit_authoritative_action",
        lambda **kwargs: submissions.append(kwargs),
    )
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, title, message: warnings.append((title, message))),
    )

    window._v2_ledger_add_contract()
    window._v2_ledger_add_contract()

    assert submissions == []
    assert warnings == [("新增合同", "合同名称不能为空。")]


def test_cloud_ledger_add_contract_submits_scoped_project_and_trimmed_name(
    loaded_window, monkeypatch
):
    from PyQt6.QtWidgets import QInputDialog

    window = loaded_window
    window._nav_scope = SimpleNamespace(scope_type="project_id", keys=lambda: ("P-A",))
    monkeypatch.setattr(window, "_v2_cloud_authority_active", lambda: True)
    monkeypatch.setattr(window, "_v2_cloud_runtime_instance", lambda: object())
    monkeypatch.setattr(
        QInputDialog,
        "getText",
        staticmethod(lambda *_args, **_kwargs: ("  Alpha Contract  ", True)),
    )
    window._v2_cloud_snapshot = SimpleNamespace()
    window._v2_cloud_mutation_factory = SimpleNamespace
    dispatched = []
    monkeypatch.setattr(
        window,
        "_v2_dispatch_authoritative_mutation",
        lambda command: dispatched.append(command),
    )

    window._v2_ledger_add_contract()

    assert len(dispatched) == 1
    command = dispatched[0]
    assert command.operation == "upsert"
    assert command.entity_type == "contract_ledger"
    assert command.expected_revision == "0"
    assert command.entity_id == command.payload["id"]
    assert command.payload["project_id"] == "P-A"
    assert command.payload["contract_name"] == "Alpha Contract"


def test_contract_options_for_project_scoped_and_rich(loaded_window):
    # bug5: 只列本项目合同, 富标签含 项目/合同范围/供应商/金额, 标签可逆映射回 id。
    from costflow.db import ContractLedgerDAO

    w = loaded_window
    dao = ContractLedgerDAO(w._costflow_db)
    cid_a = dao.upsert_contract(
        "local",
        contract_name="基础工程",
        vendor_name="ABC",
        contract_amount=300000,
        project_id="P-A",
    )
    dao.upsert_contract(
        "local",
        contract_name="电气工程",
        vendor_name="XYZ",
        contract_amount=80000,
        project_id="P-B",
    )
    opts = w._v2_contract_options_for_project("P-A")
    ids = [c for _label, c in opts]
    assert ids == [cid_a]  # 只含本项目
    label = opts[0][0]
    assert "基础工程" in label and "ABC" in label and "300,000" in label
    assert dict(opts)[label] == cid_a  # 标签可逆


def test_attributed_contract_clear_is_force_empty(loaded_window):
    # bug2: 清空(Delete/清空选项)→ 强制空覆盖 [](而非删除覆盖=恢复自动), 软件不再自动填回。
    from costflow.db import ContractRowOverrideDAO, SettingsDAO

    w = loaded_window
    SettingsDAO(w._costflow_db).set("cloud.business_api_read_models", "0")
    w._v2_save_attributed_contract("leaf-x", "")
    ov = ContractRowOverrideDAO(w._costflow_db).all_overrides("local")
    assert "leaf-x" in ov  # 覆盖存在...
    assert ov["leaf-x"] == []  # ...且为空列表 = 强制空


def test_attributed_contract_save_maps_rich_label_to_cid(loaded_window):
    # bug5: 选中富标签 → 解析回 contract id 写入覆盖。
    from costflow.db import ContractLedgerDAO, ContractRowOverrideDAO, SettingsDAO

    w = loaded_window
    SettingsDAO(w._costflow_db).set("cloud.business_api_read_models", "0")
    cid_a = ContractLedgerDAO(w._costflow_db).upsert_contract(
        "local",
        contract_name="基础工程",
        vendor_name="ABC",
        contract_amount=300000,
        project_id="P-A",
    )
    label = w._v2_contract_options_for_project("P-A")[0][0]
    w._v2_row_project_id = lambda rid: "P-A"  # 该行项目 = P-A
    w._v2_save_attributed_contract("leaf-y", label)
    ov = ContractRowOverrideDAO(w._costflow_db).all_overrides("local")
    assert ov.get("leaf-y") == [cid_a]


if __name__ == "__main__":
    unittest.main()
