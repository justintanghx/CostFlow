"""全局界面英译挂钩(services/uitext)单测。

验证: 安装后 QLabel/按钮/动作/标题/工具提示 文本落地经 i18n.label() 反查; 中文界面与
未登记串完全直通(零副作用); 幂等; retranslate_tree 双向重译。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from costflow.services import i18n
from costflow.services.uitext import install_global_ui_translation, retranslate_tree


@pytest.fixture
def _app():
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    install_global_ui_translation()
    yield app
    i18n.set_language("zh")  # 复原, 不影响后续测试


def test_label_translates_in_english(_app):
    from PyQt6.QtWidgets import QPushButton

    i18n.set_language("en")
    b = QPushButton()
    b.setText("从 Excel 导入…")  # UI_LABELS -> 'Import from Excel…'
    assert b.text() == "Import from Excel…"


def test_chinese_mode_is_passthrough(_app):
    from PyQt6.QtWidgets import QPushButton

    i18n.set_language("zh")
    b = QPushButton()
    b.setText("从 Excel 导入…")
    assert b.text() == "从 Excel 导入…"


def test_chinese_mode_does_not_translate_business_values(_app):
    from PyQt6.QtWidgets import QLabel

    i18n.set_language("zh")
    value = QLabel()
    value.setText("Description")
    assert value.text() == "Description"


def test_unmapped_string_passthrough_even_in_english(_app):
    from PyQt6.QtWidgets import QLabel

    i18n.set_language("en")
    lbl = QLabel()
    lbl.setText("项目 S0042 — 任意数据值")  # 未登记 → 原样
    assert lbl.text() == "项目 S0042 — 任意数据值"


def test_window_title_and_tooltip(_app):
    from PyQt6.QtWidgets import QWidget

    i18n.set_language("en")
    w = QWidget()
    w.setWindowTitle("软件信息")  # UI_LABELS -> 'About'
    assert w.windowTitle() == "About"
    w.setToolTip("从 Excel 导入…")
    assert w.toolTip() == "Import from Excel…"


def test_placeholder_translates_in_english(_app):
    from PyQt6.QtWidgets import QLineEdit

    i18n.set_language("en")
    edit = QLineEdit()
    edit.setPlaceholderText("搜索 项目编号/名称/经办人…")
    assert edit.placeholderText() == "Search Project Code / Name / Cost Owner..."


def test_install_is_idempotent(_app):
    # 重复安装不应叠加包装(否则会双重 label/存属性)。
    assert install_global_ui_translation() is True
    assert install_global_ui_translation() is True
    from PyQt6.QtWidgets import QLabel

    i18n.set_language("en")
    lbl = QLabel()
    lbl.setText("软件信息")
    assert lbl.text() == "About"  # 仍只翻一次(label 幂等)


def test_retranslate_tree_switches_persistent_widget(_app):
    from PyQt6.QtWidgets import QLabel, QWidget

    i18n.set_language("zh")
    root = QWidget()
    lbl = QLabel(root)
    lbl.setText("从 Excel 导入…")
    assert lbl.text() == "从 Excel 导入…"
    # 运行中切英文 → retranslate_tree 应据存下的原文重译。
    i18n.set_language("en")
    retranslate_tree(root)
    assert lbl.text() == "Import from Excel…"
    # 切回中文 → 还原。
    i18n.set_language("zh")
    retranslate_tree(root)
    assert lbl.text() == "从 Excel 导入…"


def test_retranslate_tree_switches_placeholder(_app):
    from PyQt6.QtWidgets import QLineEdit, QWidget

    i18n.set_language("zh")
    root = QWidget()
    edit = QLineEdit(root)
    edit.setPlaceholderText("搜索 项目编号/名称/经办人…")
    assert edit.placeholderText() == "搜索 项目编号/名称/经办人…"

    i18n.set_language("en")
    retranslate_tree(root)
    assert edit.placeholderText() == "Search Project Code / Name / Cost Owner..."


def test_runtime_status_template_translates_in_english(_app):
    from PyQt6.QtWidgets import QLabel

    i18n.set_language("en")
    lbl = QLabel()
    lbl.setText("筛选范围：全部 ▾")
    assert lbl.text() == "Scope: All ▾"


def test_runtime_count_template_translates_in_english(_app):
    from PyQt6.QtWidgets import QLabel

    i18n.set_language("en")
    lbl = QLabel()
    lbl.setText("合同台账：共 3 行。")
    assert lbl.text() == "Contract Ledger: 3 rows."


def test_runtime_cost_code_dict_template_translates_in_english(_app):
    from PyQt6.QtWidgets import QLabel

    i18n.set_language("en")
    lbl = QLabel()
    lbl.setText("科目释义：共 3 条科目。")
    assert lbl.text() == "Cost Code Dictionary: 3 entries."
