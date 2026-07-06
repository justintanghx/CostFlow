"""Excel 式左上角「行列 outline 格子」控件 + 可复用挂载器 (大改造III Step4/5 + 多视图推广)。

- ``OutlineCornerControl``: 纯控件(从 grid.py 抽出, 主网格与独立表格共用)。竖排「列」贴右、
  横排「行」贴底, L 形塞进表头左上角; 右键 → configRequested。
- ``TableOutlineCorner``: 把上面的控件挂到任意 ``QTableView`` 的左上角格子, 提供
  「行折叠(按每行 level)」+「列集切换(按列→字段映射)」, 供 项目预算/指标/付款 等独立表格复用。
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Sequence

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QLabel, QTableView, QToolButton


class OutlineCornerControl(QFrame):
    """Excel 式左上角「格子」: 列(竖排, 贴右竖线) + 行(横排, 贴底), 合成 L 形。

    - 横排「行 ①②③④」= 纵向层级折叠 → ``rowLevelClicked``。
    - 竖排「列 ①②③④」= 横向列集切换 → ``colLevelClicked``。
    - 右键格子 → ``configRequested``。
    ``set_axes`` 决定显哪根轴(有行层级显行, 启用列级别显列)。owner 拍板的 Excel 角落布局。
    """

    rowLevelClicked = pyqtSignal(int)
    colLevelClicked = pyqtSignal(int)
    configRequested = pyqtSignal()

    MIN_W = 72  # 角落格子(=行号列)最小宽度: 容纳行横排 + 列竖排

    _BTN_QSS = (
        "QToolButton { background:#ffffff; border:1px solid #b9c2cf; border-radius:2px;"
        " color:#374151; font-weight:bold; padding:0; }"
        " QToolButton:hover { background:#eaf2ff; border-color:#5b8def; }"
        " QToolButton:checked { background:#2f6fde; border-color:#2459b8; color:#ffffff; }"
    )
    _ROW_TIP_KEYS = {
        1: "wd.outline.row.tip1",
        2: "wd.outline.row.tip2",
        3: "wd.outline.row.tip3",
        4: "wd.outline.row.tip4",
    }
    _COL_TIP_KEYS = {
        1: "wd.outline.col.tip1",
        2: "wd.outline.col.tip2",
        3: "wd.outline.col.tip3",
        4: "wd.outline.col.tip4",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("outlineCorner")
        self.setStyleSheet(
            "#outlineCorner { background:#eef1f5; border-right:2px solid #aab4c2;"
            " border-bottom:2px solid #aab4c2; }"
        )
        self._col_label = QLabel("", self)
        self._col_label.setStyleSheet(
            "color:#5b6573; font-size:9px; font-weight:bold; background:transparent;"
        )
        self._row_label = QLabel("", self)
        self._row_label.setStyleSheet(
            "color:#5b6573; font-size:9px; font-weight:bold; background:transparent;"
        )
        self._col_btns: List[QToolButton] = self._make_btns(self.colLevelClicked)
        self._row_btns: List[QToolButton] = self._make_btns(self.rowLevelClicked)
        self._show_row = True
        self._show_col = True
        self.retranslate()

    def _make_btns(self, sig) -> "List[QToolButton]":
        btns: List[QToolButton] = []
        for n in (1, 2, 3, 4):
            b = QToolButton(self)
            b.setText(str(n))
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(self._BTN_QSS)
            b.clicked.connect(lambda _checked=False, lv=n: sig.emit(lv))
            btns.append(b)
        return btns

    def retranslate(self) -> None:
        from costflow.services.i18n import t

        self.setToolTip(t("wd.outline.corner_tip"))
        col_text = t("wd.outline.col_label")
        row_text = t("wd.outline.row_label")
        self._col_label.setText(col_text)
        self._col_label.setToolTip(t("wd.outline.col_axis_tip"))
        self._row_label.setText(row_text)
        self._row_label.setToolTip(t("wd.outline.row_axis_tip"))
        for i, button in enumerate(self._col_btns, start=1):
            button.setToolTip(
                t("wd.outline.button_tip").format(
                    axis=col_text,
                    n=i,
                    tip=t(self._COL_TIP_KEYS[i]),
                )
            )
        for i, button in enumerate(self._row_btns, start=1):
            button.setToolTip(
                t("wd.outline.button_tip").format(
                    axis=row_text,
                    n=i,
                    tip=t(self._ROW_TIP_KEYS[i]),
                )
            )

    def set_axes(self, show_row: bool, show_col: bool) -> None:
        """按能力决定显哪根轴: 有行层级显「行」横排, 启用列级别显「列」竖排。"""
        self._show_row = bool(show_row)
        self._show_col = bool(show_col)
        self._row_label.setVisible(self._show_row)
        for b in self._row_btns:
            b.setVisible(self._show_row)
        self._col_label.setVisible(self._show_col)
        for b in self._col_btns:
            b.setVisible(self._show_col)

    def relayout(self, w: int, h: int) -> None:
        """据角落格子尺寸(行号列宽 w × 表头高 h)摆放: 列竖排贴右(列字在「1」左), 行横排贴底(行字在上)。"""
        self.setFixedSize(w, h)
        bw = bh = 12
        gap = 1
        if self._show_col:
            col_x = w - bw - 2  # 列竖排紧贴右竖线(只留 2px), 仍在线左边
            self._col_label.setGeometry(col_x - 13, 2, 12, bh)  # 列字在竖排「1」左边
            for i, b in enumerate(self._col_btns):
                b.setGeometry(col_x, 2 + i * (bh + gap), bw, bh)
        if self._show_row:
            row_y = h - bh - 3
            self._row_label.setGeometry(3, row_y - bh - 1, bw, bh)  # 行字在横排上方
            for i, b in enumerate(self._row_btns):
                b.setGeometry(3 + i * (bw + gap), row_y, bw, bh)

    def set_active(self, row_lv: int, col_lv: int) -> None:
        """高亮当前 行/列 级别(超出 1..4 = 不高亮, 如逐组手动折叠后的混合态)。"""
        for i, b in enumerate(self._row_btns, start=1):
            b.setChecked(i == row_lv)
        for i, b in enumerate(self._col_btns, start=1):
            b.setChecked(i == col_lv)

    def contextMenuEvent(self, e):  # 右键格子(含按钮, 事件冒泡到此) → 配置列集
        self.configRequested.emit()
        e.accept()


class TableOutlineCorner(QObject):
    """把 ``OutlineCornerControl`` 挂到独立 ``QTableView`` 的左上角格子(项目预算/指标/付款复用)。

    参数:
      - ``view``: 主 QTableView(角落控件挂它左上角; 行/列隐藏作用它)。
      - ``extra_views``: 同模型的附属视图(如冻结视图), 行隐藏同步。
      - ``levels_provider()`` → ``list[int]``: 每行层级(0=不参与折叠)。
      - ``col_field(c)`` → str|None: 模型列 c 对应的字段键(None=未归类列, 仅全部级显示)。
      - ``column_sets`` {1:[字段...],2,3}: 各列级别显示哪些字段(第4级=全部)。``mandatory``: 恒显字段。
      - ``on_change(row_lv,col_lv)``: 用户改级别后的持久化回调(可选)。
    """

    def __init__(
        self,
        view: QTableView,
        *,
        levels_provider: Callable[[], Sequence[int]],
        col_field: Callable[[int], Optional[str]],
        column_sets: Dict[int, List[str]],
        mandatory: Sequence[str] = (),
        extra_views: Sequence[QTableView] = (),
        base_hidden: Optional[Callable[[int], bool]] = None,
        position_view: Optional[QTableView] = None,
        on_change: Optional[Callable[[int, int], None]] = None,
        on_config: Optional[Callable[[], None]] = None,
        parent=None,
    ):
        super().__init__(parent or view)
        self._view = view  # 行折叠 + 列隐藏 的主视图
        # 角落控件挂哪个视图的左上角(默认主视图; 预算这种「冻结表头在上」的布局传冻结视图 → 钉最顶)。
        self._pos_view = position_view or view
        self._extra = list(extra_views or [])
        self._levels_provider = levels_provider
        self._col_field = col_field
        self._column_sets = dict(column_sets or {})
        self._mandatory = set(mandatory or ())
        # 该行因「非 outline 原因」(如预算冻结表头行)本就该隐藏 → 行折叠须与之合并, 不能反隐藏。
        self._base_hidden = base_hidden or (lambda _r: False)
        self._on_change = on_change
        self._on_config = on_config
        self._row_level = 4
        self._col_level = 4
        self.corner = OutlineCornerControl(self._pos_view)
        self.corner.rowLevelClicked.connect(self._on_row)
        self.corner.colLevelClicked.connect(self._on_col)
        self.corner.configRequested.connect(lambda: on_config() if on_config else None)
        self.corner.hide()
        view.installEventFilter(self)
        if self._pos_view is not view:
            self._pos_view.installEventFilter(self)

    # ---- public ----------------------------------------------------------
    def set_levels(self, row_lv: int, col_lv: int) -> None:
        """注入(恢复)级别, 不触发持久化回调; 随后 reapply() 套用。"""
        self._row_level = int(row_lv)
        self._col_level = int(col_lv)

    def levels(self):
        return (self._row_level, self._col_level)

    def column_sets(self):
        return dict(self._column_sets)

    def set_column_sets(self, sets: Dict[int, List[str]]) -> None:
        self._column_sets = {int(k): list(v) for k, v in (sets or {}).items() if v}

    def reapply(self) -> None:
        """重套当前 行/列 级别(数据刷新后调用)。"""
        self._apply_columns(self._col_level)
        self._apply_rows(self._row_level)
        self.reposition()

    def retranslate(self) -> None:
        self.corner.retranslate()
        self.reposition()

    def reposition(self) -> None:
        """据视图是否有行层级/列集决定显隐, 加宽行号列, 把格子钉在左上角。"""
        has_rows = any(self._levels_provider() or [])
        has_cols = bool(self._column_sets)
        if not (has_rows or has_cols):
            self.corner.hide()
            return
        num_w = self._view.fontMetrics().horizontalAdvance(str(max(self._view.model().rowCount(), 1)))
        w = max(OutlineCornerControl.MIN_W, num_w + 16)
        # 行号列加宽到容纳格子(主视图 + 定位视图 + 附属视图都对齐)。
        for v in {self._view, self._pos_view, *self._extra}:
            v.verticalHeader().setFixedWidth(w)
        h = self._pos_view.horizontalHeader().height()
        fw = self._pos_view.frameWidth()
        self.corner.set_axes(has_rows, has_cols)
        self.corner.relayout(w, h)
        self.corner.move(fw, fw)  # 钉在定位视图左上角格子
        self.corner.set_active(self._row_level, self._col_level)
        self.corner.show()
        self.corner.raise_()

    # ---- internal --------------------------------------------------------
    def _level_keys(self, n: int):
        keys = self._column_sets.get(int(n))
        if not keys:
            return None  # n>=4 / 无定义 = 全部列
        return set(keys) | self._mandatory

    def _apply_columns(self, n: int) -> None:
        self._col_level = int(n)
        keys = self._level_keys(n)
        model = self._view.model()
        if model is None:
            return
        for c in range(model.columnCount()):
            hide = keys is not None and (self._col_field(c) not in keys)
            self._view.setColumnHidden(c, hide)
            for ev in self._extra:
                ev.setColumnHidden(c, hide)

    def _apply_rows(self, n: int) -> None:
        # 行折叠只作用主视图; 附属视图(如预算的冻结表头)各自管自己的行, 不在此动
        # (列隐藏才同步到附属视图)。
        self._row_level = int(n) if int(n) >= 1 else 4
        levels = list(self._levels_provider() or [])
        for r, lvl in enumerate(levels):
            fold = self._row_level >= 1 and int(lvl or 0) > self._row_level
            self._view.setRowHidden(r, bool(self._base_hidden(r)) or fold)

    def _on_row(self, n: int) -> None:
        self._apply_rows(n)
        self.reposition()
        if self._on_change:
            self._on_change(self._row_level, self._col_level)

    def _on_col(self, n: int) -> None:
        self._apply_columns(n)
        self.reposition()
        if self._on_change:
            self._on_change(self._row_level, self._col_level)

    def eventFilter(self, obj, ev):  # 视图尺寸变化 → 重新定位角落格子
        from PyQt6.QtCore import QEvent

        if obj in (self._view, self._pos_view) and ev.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self.reposition()
        return False
