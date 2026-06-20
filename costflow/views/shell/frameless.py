"""无边框窗口(owner 2026-06-20, **默认关**): 去掉 OS 标题栏, 用既有深色顶栏(ShellTopBar)当标题栏。

设计要点(安全/稳健优先, owner 不在场无法肉眼验, 故全部走 Qt 原生委托 OS 窗管, 不手算几何):
- **默认关** → 普通带框窗口, 与原来**完全一致**(零风险)。owner 在「视图」菜单勾选「无边框窗口」才启用。
- **拖动**: 顶栏空白处按下 → ``windowHandle().startSystemMove()``(OS 处理多屏/贴边吸附, 不手算)。
- **双击顶栏**: 最大化/还原切换。
- **缩放**: 四角放 ``QSizeGrip``(Qt 原生缩放手柄, 委托 OS, 不写边缘检测易错代码)。
- **窗口控件**: 顶栏最右加 最小化 / 最大化·还原 / 关闭 三个自绘深色按钮。
- 关闭无边框时**完全还原**(去 flag、撤控件、撤 grip、撤事件过滤器), 回到原生窗口。
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QSizeGrip, QToolButton, QWidget

_BTN_TXT = "#C3CCDA"
_BTN_HOT = "#FFFFFF"
_CLOSE_HOT_BG = QColor(0xE8, 0x11, 0x23)  # 关闭按钮悬停红(Windows 风格)
_HOVER_BG = QColor(255, 255, 255, 28)


class _CtlButton(QToolButton):
    """无边框窗口控件按钮(最小化/最大化·还原/关闭), 自绘深色图标 + 悬停高亮。"""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self._kind = kind  # "min" | "max" | "restore" | "close"
        self._hot = False
        self.setFixedSize(44, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def set_kind(self, kind: str) -> None:
        if kind != self._kind:
            self._kind = kind
            self.update()

    def enterEvent(self, e):  # type: ignore[override]
        self._hot = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):  # type: ignore[override]
        self._hot = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _e):  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        is_close = self._kind == "close"
        if self._hot:
            p.fillRect(self.rect(), _CLOSE_HOT_BG if is_close else _HOVER_BG)
        col = QColor(_BTN_HOT if (self._hot or not is_close) else _BTN_TXT)
        if self._hot and is_close:
            col = QColor("#FFFFFF")
        p.setPen(QPen(col, 1.4))
        cx, cy = self.width() / 2.0, self.height() / 2.0
        r = 5.0
        if self._kind == "min":
            p.drawLine(int(cx - r), int(cy + 3), int(cx + r), int(cy + 3))
        elif self._kind == "max":
            p.drawRect(QRectF(cx - r, cy - r, 2 * r, 2 * r))
        elif self._kind == "restore":
            p.drawRect(QRectF(cx - r, cy - r + 2, 2 * r - 2, 2 * r - 2))
            p.drawPolyline(
                [
                    self._pt(cx - r + 2, cy - r + 2),
                    self._pt(cx - r + 2, cy - r),
                    self._pt(cx + r, cy - r),
                    self._pt(cx + r, cy + r - 2),
                    self._pt(cx + r - 2, cy + r - 2),
                ]
            )
        elif self._kind == "close":
            p.drawLine(int(cx - r), int(cy - r), int(cx + r), int(cy + r))
            p.drawLine(int(cx - r), int(cy + r), int(cx + r), int(cy - r))
        p.end()

    @staticmethod
    def _pt(x, y):
        from PyQt6.QtCore import QPointF

        return QPointF(x, y)


class _DragFilter(QObject):
    """装在顶栏上: 空白处按下 → startSystemMove; 双击 → 最大化/还原切换。"""

    def __init__(self, window, top_bar):
        super().__init__(top_bar)
        self._window = window
        self._bar = top_bar

    def eventFilter(self, obj, e):  # type: ignore[override]
        et = e.type()
        if et == QEvent.Type.MouseButtonPress and e.button() == Qt.MouseButton.LeftButton:
            # 点在子控件(按钮/菜单)上不拖窗; 仅顶栏空白处拖。
            child = self._bar.childAt(e.position().toPoint())
            if child is None or child is self._bar:
                wh = self._window.windowHandle()
                if wh is not None:
                    wh.startSystemMove()
                    return True
        elif et == QEvent.Type.MouseButtonDblClick and e.button() == Qt.MouseButton.LeftButton:
            child = self._bar.childAt(e.position().toPoint())
            if child is None or child is self._bar:
                _toggle_max(self._window)
                return True
        return False


def _toggle_max(window) -> None:
    if window.isMaximized():
        window.showNormal()
    else:
        window.showMaximized()


def _make_controls(window) -> QWidget:
    holder = QWidget()
    holder.setObjectName("FramelessControls")
    lay = QHBoxLayout(holder)
    lay.setContentsMargins(6, 0, 0, 0)
    lay.setSpacing(0)
    b_min = _CtlButton("min", holder)
    b_max = _CtlButton("restore" if window.isMaximized() else "max", holder)
    b_close = _CtlButton("close", holder)
    b_min.clicked.connect(window.showMinimized)
    b_close.clicked.connect(window.close)

    def _toggle():
        _toggle_max(window)
        b_max.set_kind("restore" if window.isMaximized() else "max")

    b_max.clicked.connect(_toggle)
    for b in (b_min, b_max, b_close):
        lay.addWidget(b)
    holder._btn_max = b_max  # type: ignore[attr-defined]  供外部最大化状态同步
    return holder


def enable_frameless(window, top_bar) -> None:
    """启用无边框: 装窗口控件 + 顶栏拖动 + 四角缩放手柄 + 去 OS 标题栏。幂等。"""
    if getattr(window, "_frameless_on", False):
        return
    was_max = window.isMaximized()
    window.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)

    controls = _make_controls(window)
    if top_bar is not None and top_bar.layout() is not None:
        top_bar.layout().addWidget(controls)
        drag = _DragFilter(window, top_bar)
        top_bar.installEventFilter(drag)
        window._frameless_drag = drag  # type: ignore[attr-defined]
    window._frameless_controls = controls  # type: ignore[attr-defined]

    # 四角缩放手柄(Qt 原生, 委托 OS 缩放; 不写易错的边缘检测)。
    grips = []
    for corner in (
        Qt.Corner.TopLeftCorner,
        Qt.Corner.TopRightCorner,
        Qt.Corner.BottomLeftCorner,
        Qt.Corner.BottomRightCorner,
    ):
        g = QSizeGrip(window)
        g._corner = corner  # type: ignore[attr-defined]
        g.resize(16, 16)
        g.show()
        grips.append(g)
    window._frameless_grips = grips  # type: ignore[attr-defined]
    _reposition_grips(window)

    filt = _GripReposFilter(window)
    window.installEventFilter(filt)
    window._frameless_resize_filter = filt  # type: ignore[attr-defined]

    window._frameless_on = True  # type: ignore[attr-defined]
    window.show()
    if was_max:
        window.showMaximized()


def disable_frameless(window) -> None:
    """关闭无边框, 完全还原成原生带框窗口。幂等。"""
    if not getattr(window, "_frameless_on", False):
        return
    was_max = window.isMaximized()
    for attr, action in (
        ("_frameless_controls", lambda w: w.setParent(None)),
        ("_frameless_grips", None),
        ("_frameless_drag", None),
        ("_frameless_resize_filter", None),
    ):
        obj = getattr(window, attr, None)
        if obj is None:
            continue
        if attr == "_frameless_grips":
            for g in obj:
                g.setParent(None)
                g.deleteLater()
        elif attr == "_frameless_controls":
            obj.setParent(None)
            obj.deleteLater()
        elif attr == "_frameless_drag":
            tb = window.menuWidget()
            if tb is not None:
                tb.removeEventFilter(obj)
        elif attr == "_frameless_resize_filter":
            window.removeEventFilter(obj)
        setattr(window, attr, None)
    window.setWindowFlag(Qt.WindowType.FramelessWindowHint, False)
    window._frameless_on = False  # type: ignore[attr-defined]
    window.show()
    if was_max:
        window.showMaximized()


def _reposition_grips(window) -> None:
    grips = getattr(window, "_frameless_grips", None)
    if not grips:
        return
    w, h, s = window.width(), window.height(), 16
    for g in grips:
        c = getattr(g, "_corner", Qt.Corner.BottomRightCorner)
        if c == Qt.Corner.TopLeftCorner:
            g.move(0, 0)
        elif c == Qt.Corner.TopRightCorner:
            g.move(w - s, 0)
        elif c == Qt.Corner.BottomLeftCorner:
            g.move(0, h - s)
        else:
            g.move(w - s, h - s)
        g.raise_()


class _GripReposFilter(QObject):
    """窗口 resize 时重定位四角缩放手柄。"""

    def __init__(self, window):
        super().__init__(window)
        self._window = window

    def eventFilter(self, obj, e):  # type: ignore[override]
        if obj is self._window and e.type() == QEvent.Type.Resize:
            _reposition_grips(self._window)
        return False


def control_button_size() -> QSize:
    return QSize(44, 32)
