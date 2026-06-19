"""可复用「冻结左 N 列」overlay —— 给任意 QTableView 加 Excel 式冻结列(#16, owner 2026-06-18)。

指标分析(metrics_widget)的建面/基准是很宽的「项目×科目」矩阵, owner 要能像科目视角/Excel 一样
冻结到任意列、再取消, 且**绝不导致展示混乱/错位**。主 grid(grid.py)的冻结历经多轮几何修才稳, 本
组件把那些**硬教训**从一开始就内建, 避免重蹈覆辙:

* overlay 纵向表头默认行高 = 主视图默认行高(否则隐藏/未定高的行回落到 Qt 默认 30px → 逐行漂移、
  冻结列整体下移、行对不齐)。
* 双轴 ScrollPerPixel(否则横滚后某列半压在 overlay 右缘 → 露出「空的断开列」)。
* 横滚后把 overlay 重新提到最上(主视图重绘可能盖住 overlay/丢层级)。
* overlay 横向表头高度 = 主视图表头高度(建面/基准是两/三行合并表头 MetricsHeaderView, 高度更大)→
  保证数据行起始 y 一致 = 行永远对齐(根除「合并块文字串位」)。
* 列宽/纵向滚动/选择与主视图双向同步; 几何核对延后到布局结束再做一次(读到定型后的列宽)。

用法::

    fc = FrozenColumns(view)         # 安装(view 是 QTableView)
    fc.set_frozen_count(2)           # 冻结前 2 列
    fc.freeze_at_current()           # 冻结到当前选中列(含)→ 返回冻结列数
    fc.set_frozen_count(0)           # 取消冻结
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QTableView


class FrozenColumns(QObject):
    """管理一个 QTableView 的「冻结左 N 列」overlay(共享 model)。"""

    def __init__(self, view: QTableView):
        super().__init__(view)
        self._view = view
        self._n = 0
        view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

        ov = QTableView(view)
        ov.setObjectName("frozenOverlay")
        ov.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        ov.setModel(view.model())
        if view.selectionModel() is not None:
            ov.setSelectionModel(view.selectionModel())
        ov.setSelectionBehavior(view.selectionBehavior())
        ov.setSelectionMode(view.selectionMode())
        ov.setEditTriggers(view.editTriggers())
        ov.verticalHeader().hide()
        # ★行高对齐: overlay 纵表头默认行高 = 主视图默认行高(防未定高行回落 30px 致逐行漂移)。
        ov.verticalHeader().setDefaultSectionSize(view.verticalHeader().defaultSectionSize())
        ov.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ov.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ov.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        ov.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        ov.setAlternatingRowColors(view.alternatingRowColors())
        ov.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        ov.setStyleSheet(
            "QTableView{border:none;border-right:3px solid #107c41;background:#FFFFFF;"
            "gridline-color:#d9d9d9;}"
        )
        ov.hide()
        self._overlay = ov

        # 同步: 纵向滚动双向、列宽变化、行高变化。
        view.verticalScrollBar().valueChanged.connect(ov.verticalScrollBar().setValue)
        ov.verticalScrollBar().valueChanged.connect(view.verticalScrollBar().setValue)
        view.horizontalHeader().sectionResized.connect(lambda *_: self._reconcile())
        view.verticalHeader().sectionResized.connect(lambda *_: self._sync_geometry())
        # 横滚后把 overlay 重新提到最上(防被主视图重绘盖住)。
        view.horizontalScrollBar().valueChanged.connect(self._raise_on_hscroll)
        view.viewport().installEventFilter(self)
        view.installEventFilter(self)

    # ---- public ----------------------------------------------------------
    def frozen_count(self) -> int:
        return self._n

    def set_frozen_count(self, n: int) -> None:
        cols = self._view.model().columnCount() if self._view.model() is not None else 0
        # 冻结全部可见列没意义(无可滚动列)→ 夹在 [0, cols-1]。
        self._n = max(0, min(int(n or 0), max(cols - 1, 0)))
        self._reconcile()

    def freeze_at_current(self) -> int:
        idx = self._view.currentIndex()
        col = idx.column() if idx.isValid() else -1
        if col < 0:
            # 没选中列 → 默认冻结第 1 列(最常见: 钉住科目列)。
            self.set_frozen_count(1)
        else:
            self.set_frozen_count(col + 1)
        return self._n

    def refresh(self) -> None:
        """外部(列变化/重建后)强制重核对几何。"""
        self._reconcile()

    # ---- internal --------------------------------------------------------
    def eventFilter(self, obj, event):  # noqa: N802 — Qt 事件名
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._sync_geometry()
        return super().eventFilter(obj, event)

    def _raise_on_hscroll(self, *_):
        if self._n > 0 and self._overlay.isVisible():
            self._overlay.raise_()

    def _reconcile(self) -> None:
        ov = self._overlay
        view = self._view
        model = view.model()
        cols = model.columnCount() if model is not None else 0
        if self._n <= 0 or cols == 0:
            ov.hide()
            return
        n = min(self._n, max(cols - 1, 0))
        # overlay 只显前 n 列, 隐藏其余; 列宽镜像主视图。
        for c in range(cols):
            hidden = c >= n
            ov.setColumnHidden(c, hidden)
            if not hidden:
                ov.setColumnWidth(c, view.columnWidth(c))
        # overlay 表头高度 = 主视图表头高度 → 数据行起始 y 一致 = 行永远对齐。
        ov.horizontalHeader().setFixedHeight(view.horizontalHeader().height())
        ov.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        ov.verticalScrollBar().setValue(view.verticalScrollBar().value())
        ov.show()
        ov.raise_()
        self._sync_geometry()

    def _sync_geometry(self) -> None:
        ov = self._overlay
        view = self._view
        if self._n <= 0 or not ov.isVisible():
            return
        model = view.model()
        cols = model.columnCount() if model is not None else 0
        n = min(self._n, max(cols - 1, 0))
        width = sum(view.columnWidth(c) for c in range(n))
        if width <= 0:
            ov.hide()
            return
        # overlay 高度 = 主视图视口可见高度 + 表头(钉满左侧)。x=0 顶左。
        ov.setGeometry(0, 0, width, view.viewport().height() + view.horizontalHeader().height())
        ov.verticalScrollBar().setValue(view.verticalScrollBar().value())
