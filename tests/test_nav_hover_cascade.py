"""Mouse navigation must close the whole temporary project cascade on leave."""

from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QMainWindow, QWidget

from costflow.app.controllers.navigation import NavigationMixin


class _NavigationWindow(NavigationMixin, QMainWindow):
    """Production navigation widgets with the data-loading terminal isolated."""

    def __init__(self):
        super().__init__()
        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        self._v2_primary_sidebar = self._nav_build_sidebar()
        layout.addWidget(self._v2_primary_sidebar)
        self.content = QWidget(central)
        layout.addWidget(self.content, 1)
        self.resize(1100, 800)
        self.selected = None

    def _nav_project_names(self):
        return {"S0043": "16970 Cypress Way"}

    def _nav_resolve_project_ids(self, _scope):
        return {"S0043"}

    def _nav_apply_scoped(self, scope, view_mode, sub_mode=""):
        self.selected = (scope, view_mode, sub_mode)

    def _nav_nudge_grid_reconcile(self):
        pass


def _move(widget, point=None, wait=450):
    QTest.mouseMove(widget, point or widget.rect().center())
    QTest.qWait(wait)


def test_hover_restored_project_cascade_closes_after_leaving_all_menus():
    app = QApplication.instance() or QApplication([])
    win = _NavigationWindow()
    try:
        win.show()
        _move(win.content, QPoint(800, 700))
        win._nav_open_secondary("project_type", "SFH")
        sec = win._v2_second_sidebar
        QTest.mouseClick(sec._buttons["S0043"], Qt.MouseButton.LeftButton)
        narrow = win._v2_narrow_menu
        cost_code = next(button for button, key, _icon in narrow._rows if key == "cost_code:")
        QTest.mouseClick(cost_code, Qt.MouseButton.LeftButton)
        assert win.selected[1] == "cost_code"
        assert sec.isHidden() and narrow.isHidden()

        sidebar = win._v2_primary_sidebar
        _move(sidebar, QPoint(20, 70))
        assert not sidebar.is_collapsed()
        assert sec.isVisible() and narrow.isVisible()

        # Crossing the siblings and their 8 px gaps must keep the cascade usable.
        gap = QPoint(sidebar.geometry().right() + 4, sidebar.geometry().top() + 80)
        _move(win.centralWidget(), gap)
        _move(sec, QPoint(30, 30))
        _move(narrow, QPoint(30, 30))
        assert not sidebar.is_collapsed()
        assert sec.isVisible() and narrow.isVisible()

        # Leaving the entire cascade must dismiss both restored project menus.
        _move(win.content, QPoint(800, 700))
        assert sidebar.is_collapsed()
        assert sec.isHidden() and narrow.isHidden()
        assert win.selected[1] == "cost_code"

        # Leaving dismisses the temporary UI, but preserves project selection.
        _move(sidebar, QPoint(20, 70))
        assert sec.isVisible() and narrow.isVisible()
        flow = next(button for button, key, _icon in narrow._rows if key == "flow:")
        QTest.mouseClick(flow, Qt.MouseButton.LeftButton)
        assert win.selected[0].scope_key == "S0043"
        assert win.selected[1] == "flow"
        assert sidebar.is_collapsed() and sec.isHidden() and narrow.isHidden()
    finally:
        win.close()
        win.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
