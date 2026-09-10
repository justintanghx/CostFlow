from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDialog, QPushButton, QVBoxLayout

from costflow.views.grid_columns import ViewMode


def test_tools_and_download_have_separate_click_open_bands(loaded_window, qapp):
    window = loaded_window
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    window.show()
    qapp.processEvents()
    tools, download = (window.menuWidget()._menu_buttons[i] for i in (2, 4))
    assert tools.menu() is None
    assert download.menu() is None
    assert not window.controls_container.isVisible()
    QTest.mouseClick(tools, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    ribbon = window._v2_ribbon
    assert window.controls_container.isVisible()
    assert [key for i, key in enumerate(ribbon._tab_keys)
            if ribbon.tab_bar.isTabVisible(i)] == [
                "ribbon.tab.start", "ribbon.tab.sources", "ribbon.tab.combined_filter"]
    QTest.mouseClick(download, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert ribbon.pages.currentWidget() is window.download_tab
    assert not ribbon.tab_bar.isVisible()
    grid = window._v2_dyn_grid
    assert grid.grid_model().download_selection.enabled
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert not window.controls_container.isVisible()
    assert grid.grid_model().download_selection.enabled
    QTest.mouseClick(download, Qt.MouseButton.LeftButton)
    QTest.keyClick(window, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert not window.controls_container.isVisible()


def test_download_band_stays_open_for_its_owned_dialog(loaded_window, qapp):
    window = loaded_window
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    window.show()
    window._v2_open_download_panel()
    dialog = QDialog(window.download_tab)
    layout = QVBoxLayout(dialog)
    button = QPushButton("choose", dialog)
    layout.addWidget(button)
    dialog.show()
    qapp.processEvents()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert window.controls_container.isVisible()
    dialog.close()
    dialog.deleteLater()
