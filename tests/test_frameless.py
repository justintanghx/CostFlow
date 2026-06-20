"""无边框窗口(owner 2026-06-20, 默认关): 启用/关闭不变量 + 工具菜单切换项。

默认关 → 普通带框窗口(零风险)。启用 = 去 OS 标题栏 + 顶栏当标题栏 + 四角缩放手柄 + min/max/close 控件;
关闭 = 完全还原。全部走 Qt 原生(startSystemMove/QSizeGrip), 不手算几何。
"""

import unittest

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QMainWindow, QWidget

from costflow.views.shell import frameless as F

_app = QApplication.instance() or QApplication([])


class FramelessTest(unittest.TestCase):
    def setUp(self):
        self.w = QMainWindow()
        self.bar = QWidget()
        QHBoxLayout(self.bar)
        self.w.setMenuWidget(self.bar)
        self.w.resize(800, 500)
        self.w.show()
        _app.processEvents()

    def tearDown(self):
        self.w.close()
        self.w.deleteLater()
        _app.processEvents()

    def _has_frameless_flag(self) -> bool:
        return bool(self.w.windowFlags() & Qt.WindowType.FramelessWindowHint)

    def test_default_is_normal_window(self):
        self.assertFalse(self._has_frameless_flag())
        self.assertFalse(getattr(self.w, "_frameless_on", False))

    def test_enable_sets_flag_controls_grips(self):
        F.enable_frameless(self.w, self.bar)
        self.assertTrue(self._has_frameless_flag())
        self.assertTrue(self.w._frameless_on)
        self.assertEqual(len(self.w._frameless_grips), 4)
        self.assertIsNotNone(self.w._frameless_controls)
        self.assertEqual(self.w._frameless_controls.layout().count(), 3)  # min/max/close

    def test_disable_fully_reverts(self):
        F.enable_frameless(self.w, self.bar)
        F.disable_frameless(self.w)
        self.assertFalse(self._has_frameless_flag())
        self.assertFalse(self.w._frameless_on)
        self.assertIsNone(self.w._frameless_grips)
        self.assertIsNone(self.w._frameless_controls)

    def test_enable_idempotent(self):
        F.enable_frameless(self.w, self.bar)
        F.enable_frameless(self.w, self.bar)  # 二次不应重复加
        self.assertEqual(len(self.w._frameless_grips), 4)
        # 顶栏只挂一个 controls。
        controls = [self.bar.layout().itemAt(i).widget() for i in range(self.bar.layout().count())]
        self.assertEqual(sum(1 for c in controls if c is self.w._frameless_controls), 1)

    def test_grips_reposition_on_resize(self):
        F.enable_frameless(self.w, self.bar)
        self.w.resize(1000, 700)
        _app.processEvents()
        br = next(g for g in self.w._frameless_grips if g._corner == Qt.Corner.BottomRightCorner)
        self.assertGreater(br.x(), 900)  # 跟到右下角
        self.assertGreater(br.y(), 600)

    def test_tools_menu_has_frameless_toggle(self):
        from costflow.views.shell.top_menu_bar import build_menus

        class _Stub(QMainWindow):
            def _v2_on_toolbar_action(self, *a, **k):
                pass

            def _v2_toggle_frameless(self, on):
                pass

            def _v2_reset_zoom(self):
                pass

        stub = _Stub()
        menus = build_menus(stub, stub)
        tools = next(m for (_label, kind, m) in menus if kind == "tools")
        frameless_actions = [a for a in tools.actions() if "无边框" in a.text()]
        self.assertEqual(len(frameless_actions), 1)
        self.assertTrue(frameless_actions[0].isCheckable())
        self.assertFalse(frameless_actions[0].isChecked())  # 默认关
        stub.close()


if __name__ == "__main__":
    unittest.main()
