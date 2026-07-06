"""项目选择浮层对话框 —— 大改造III 反馈5。

成本拍照原来用 QInputDialog 巨型下拉(占满屏)。改成像「识别项目名称」单元格那样的可筛选选择器:
顶部 项目类型 / 成本经办人 二级筛选(来自项目信息) + 搜索框 + 单/多选清单(全选/清空)。多选确定后
``selected_ids()`` 返回项目编码列表(成本拍照按 owner 决策②给每个选中项目各拍一张快照)。

纯展示控件, 可离屏冒烟测试(构造后直接调 selected_ids / 改筛选)。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from costflow.services.i18n import t


class ProjectPickerDialog(QDialog):
    """项目选择: 搜索 + 项目类型/成本经办人筛选 + 单/多选清单。

    ``projects`` = ``[{pid, name, project_type, cost_owner}]``。``multi=True`` 用 checkbox 多选,
    否则单选。``selected_ids()`` 返回选中的 ``pid`` 列表(顺序同列表)。
    """

    def __init__(self, projects, *, multi: bool = True, title: str | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title or t("project_picker.default_title"))
        self.resize(560, 600)
        self._projects = [dict(p) for p in (projects or [])]
        self._multi = multi
        self._all_token = "__all__"
        # 多选时把选中 pid 存这里(不随筛选隐藏丢失): 过滤掉某项再放开仍保持勾选。
        self._selected: set[str] = set()

        lay = QVBoxLayout(self)
        # 二级筛选: 项目类型 / 成本经办人(来自项目信息)。
        frow = QHBoxLayout()
        frow.addWidget(QLabel(t("nav.project_type") + ":"))
        self._type_cb = QComboBox(self)
        self._type_cb.addItem(t("wd.report.filter_all"), self._all_token)
        for project_type in sorted({str(p.get("project_type") or "") for p in self._projects} - {""}):
            self._type_cb.addItem(project_type, project_type)
        frow.addWidget(self._type_cb, 1)
        frow.addWidget(QLabel(t("nav.cost_owner") + ":"))
        self._owner_cb = QComboBox(self)
        self._owner_cb.addItem(t("wd.report.filter_all"), self._all_token)
        for cost_owner in sorted({str(p.get("cost_owner") or "") for p in self._projects} - {""}):
            self._owner_cb.addItem(cost_owner, cost_owner)
        frow.addWidget(self._owner_cb, 1)
        lay.addLayout(frow)

        self._search = QLineEdit(self)
        self._search.setPlaceholderText(t("project_picker.search_placeholder"))
        lay.addWidget(self._search)

        if multi:
            brow = QHBoxLayout()
            ball = QPushButton(t("dlg.restore.select_all"), self)
            ball.clicked.connect(lambda: self._set_all(True))
            bclr = QPushButton(t("common.clear"), self)
            bclr.clicked.connect(lambda: self._set_all(False))
            brow.addWidget(ball)
            brow.addWidget(bclr)
            brow.addStretch(1)
            self._count = QLabel("", self)
            self._count.setStyleSheet("color:#5f6368;")
            brow.addWidget(self._count)
            lay.addLayout(brow)

        self._list = QListWidget(self)
        if not multi:
            self._list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        lay.addWidget(self._list, 1)

        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(t("common.ok"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self._type_cb.currentIndexChanged.connect(self._rebuild)
        self._owner_cb.currentIndexChanged.connect(self._rebuild)
        self._search.textChanged.connect(self._rebuild)
        if multi:
            self._list.itemChanged.connect(self._on_item_changed)
        self._rebuild()

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        pid = str(item.data(Qt.ItemDataRole.UserRole))
        if item.checkState() == Qt.CheckState.Checked:
            self._selected.add(pid)
        else:
            self._selected.discard(pid)
        self._update_count()

    # ---- filtering ---------------------------------------------------------
    def _passes(self, p: dict) -> bool:
        selected_type = self._type_cb.currentData()
        selected_owner = self._owner_cb.currentData()
        s = self._search.text().strip().casefold()
        if selected_type != self._all_token and str(p.get("project_type") or "") != selected_type:
            return False
        if selected_owner != self._all_token and str(p.get("cost_owner") or "") != selected_owner:
            return False
        if s:
            hay = f"{p.get('name') or ''} {p.get('pid') or ''}".casefold()
            if s not in hay:
                return False
        return True

    def _rebuild(self) -> None:
        self._list.blockSignals(True)  # 重建期 setCheckState 不触发 _on_item_changed
        self._list.clear()
        for p in self._projects:
            if not self._passes(p):
                continue
            pid = str(p.get("pid") or "")
            it = QListWidgetItem(f"{p.get('name') or pid} ({pid})")
            it.setData(Qt.ItemDataRole.UserRole, pid)
            if self._multi:
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(
                    Qt.CheckState.Checked if pid in self._selected else Qt.CheckState.Unchecked
                )
            self._list.addItem(it)
        self._list.blockSignals(False)
        self._update_count()

    def _set_all(self, checked: bool) -> None:
        st = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self._list.count()):
            self._list.item(i).setCheckState(st)

    def _update_count(self) -> None:
        if hasattr(self, "_count"):
            self._count.setText(t("project_picker.selected_count").format(count=len(self.selected_ids())))

    # ---- public ------------------------------------------------------------
    def selected_ids(self) -> list[str]:
        """多选: 全部选中 pid(项目原序, 含被筛选隐藏的); 单选: 当前列表选中项。"""
        if self._multi:
            return [str(p.get("pid")) for p in self._projects if str(p.get("pid")) in self._selected]
        out: list[str] = []
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it.isSelected():
                out.append(str(it.data(Qt.ItemDataRole.UserRole)))
        return out

    def preselect(self, pids) -> None:
        """预选中给定 pid(多选模式)。"""
        if not self._multi:
            return
        self._selected.update(str(x) for x in (pids or []))
        self._rebuild()
