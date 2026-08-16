"""Column show/hide dialog (Batch B4).

Presents the visible columns of the current view mode grouped by their
GroupedHeader band. Each column is a checkbox; unchecked columns are added
to ``MainWindow._v2_hidden_keys`` and persisted via ``AutoCacheService``.

Used by:
    * TopToolbar "列显示/隐藏 ▾" button -> MainWindow._v2_open_column_dialog
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Dict, List, Optional, Set

from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import t as _ui_t

from .grid_columns import GROUP_BY_ID, GridColumn, GridGroup


class ColumnVisibilityDialog(QDialog):
    def __init__(
        self,
        columns: Sequence[GridColumn],
        group_by_id: Optional[Dict[str, GridGroup]] = None,
        *,
        hidden_keys: Optional[Set[str]] = None,
        parent=None,
    ):
        super().__init__(parent)

        self.setWindowTitle(_ui_t("ui.chrome.show_hide_columns"))
        self.setMinimumSize(480, 520)
        self._columns: List[GridColumn] = list(columns)
        self._group_by_id = group_by_id or GROUP_BY_ID
        self._hidden_initial: Set[str] = set(hidden_keys or ())
        self._checkboxes: Dict[str, QCheckBox] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        # Header buttons (select all / deselect all / reset).
        bar = QHBoxLayout()
        bar.addWidget(QLabel(_ui_t("ui.chrome.check_the_columns_to_show")))
        bar.addStretch(1)
        btn_all = QPushButton(_ui_t("ui.chrome.show_all"))
        btn_all.clicked.connect(self._select_all)
        btn_none = QPushButton(_ui_t("ui.chrome.hide_all"))
        btn_none.clicked.connect(self._deselect_all)
        bar.addWidget(btn_all)
        bar.addWidget(btn_none)
        outer.addLayout(bar)

        # Scrollable column list grouped by band.
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(4, 4, 4, 4)
        content_layout.setSpacing(8)

        # Bucket columns by their top group + (optional) sub-group label.
        groups_in_order: List[str] = []
        bucket: Dict[str, List[GridColumn]] = {}
        for c in self._columns:
            g = self._group_by_id.get(c.group_id)
            label = ""
            if g and g.parent_group:
                top = self._group_by_id.get(g.parent_group)
                label = f"{top.label} / {g.label}" if top else g.label
            elif g:
                label = g.label
            else:
                label = _ui_t("ui.view.column_dialog.init.text")
            if label not in bucket:
                bucket[label] = []
                groups_in_order.append(label)
            bucket[label].append(c)

        for label in groups_in_order:
            gb = QGroupBox(label, self)
            gb_layout = QVBoxLayout(gb)
            gb_layout.setContentsMargins(8, 6, 8, 6)
            gb_layout.setSpacing(4)
            for c in bucket[label]:
                cb = QCheckBox(c.label, gb)
                cb.setChecked(c.key not in self._hidden_initial)
                cb.setToolTip(_ui_t("ui.view.column_dialog.init.tooltip").format(internal_key=c.key))
                self._checkboxes[c.key] = cb
                gb_layout.addWidget(cb)
            content_layout.addWidget(gb)
        content_layout.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        # OK / Cancel.
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def hidden_keys(self) -> Set[str]:
        """Return keys whose checkboxes are unchecked (i.e. should be hidden)."""
        return {key for key, cb in self._checkboxes.items() if not cb.isChecked()}

    def visible_keys(self) -> Set[str]:
        return {key for key, cb in self._checkboxes.items() if cb.isChecked()}

    # ---- helpers ---------------------------------------------------------
    def _select_all(self) -> None:
        for cb in self._checkboxes.values():
            cb.setChecked(True)

    def _deselect_all(self) -> None:
        for cb in self._checkboxes.values():
            cb.setChecked(False)
