"""Explicit-key UI translation boundaries.

System chrome must name a stable key. Business values are always rendered
verbatim, even when their text happens to equal a translated system label.
"""

from __future__ import annotations

import importlib.util
import os

import pytest

from costflow.services import i18n

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def _app():
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    i18n.set_language("zh")


@pytest.mark.parametrize(
    ("language", "expected"),
    (("zh", "从 Excel 导入…"), ("en", "Import from Excel…")),
)
def test_system_chrome_uses_explicit_key(_app, language, expected):
    from PyQt6.QtWidgets import QPushButton

    i18n.set_language(language)
    button = QPushButton(i18n.t("common.import_excel"))
    assert button.text() == expected


@pytest.mark.parametrize("language", ("zh", "en"))
@pytest.mark.parametrize(
    "business_value",
    ("预算", "Budget", "汇总", "Summary", "Cost Code", "科目代码"),
)
def test_chinese_mode_does_not_translate_business_values(_app, language, business_value):
    from PyQt6.QtWidgets import QLabel

    i18n.set_language(language)
    value = QLabel()
    value.setText(business_value)
    assert value.text() == business_value


def test_retired_global_qt_text_hook_is_not_importable():
    assert importlib.util.find_spec("costflow.services.uitext") is None


def test_persistent_keyed_widget_retranslates_explicitly(_app):
    from PyQt6.QtWidgets import QWidget

    from costflow.views.ribbon import ExcelRibbon

    ribbon = ExcelRibbon()
    ribbon.add_page("ribbon.tab.start", QWidget())
    i18n.set_language("en")
    ribbon.retranslate()
    assert ribbon.tab_bar.tabText(0) == "Start"
    i18n.set_language("zh")
    ribbon.retranslate()
    assert ribbon.tab_bar.tabText(0) == "开始"
