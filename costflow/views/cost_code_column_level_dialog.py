"""横向 outline「列集配置」弹窗 (大改造III Step5 + owner 2026-06-13 推广多视图)。

右键左上角 Excel 格子 → 本弹窗: 为当前视图的「列」级别 1/2/3 各自勾选要显示的列。
出厂默认见 ``grid_columns.COLUMN_LEVELS_BY_MODE[mode]``; 改完即生效并按视图持久化
(**正式发布后无需改代码即可调整列集**)。第 4 级恒=全部列, 不可配置。

纯 PyQt6、无业务依赖, 可 offscreen 冒烟。
"""

from __future__ import annotations

from typing import Dict, List, Optional

from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import t as _ui_t

from .grid_columns import (
    COLUMN_BY_KEY,
    COLUMN_LEVEL_MANDATORY_BY_MODE,
    COLUMN_LEVELS_BY_MODE,
    COST_CODE_LAYOUT,
    ViewMode,
    column_title,
    visible_columns,
)


def _column_options(mode: ViewMode):
    """该视图可配置列: [(key, 中文标签)], 按显示顺序。COST_CODE 用版面顺序, 其它用 visible_columns。"""
    out: List[tuple] = []
    seen = set()
    if mode == ViewMode.COST_CODE:
        for _sid, keys in COST_CODE_LAYOUT:
            for k in keys:
                col = COLUMN_BY_KEY.get(k)
                if col is not None and k not in seen:
                    out.append((k, col.label or k))
                    seen.add(k)
        return out
    for col in visible_columns(mode):
        if col.key not in seen:
            out.append((col.key, col.label or col.key))
            seen.add(col.key)
    return out


class CostCodeColumnLevelDialog(QDialog):
    """为某视图的列级别 1/2/3 勾选显示哪些列; ``result_sets()`` 返回 ``{1:[...],2:[...],3:[...]}``。"""

    def __init__(
        self,
        custom: Optional[Dict[int, List[str]]] = None,
        parent=None,
        mode: ViewMode = ViewMode.COST_CODE,
        *,
        options: Optional[List[tuple]] = None,
        mandatory: Optional[List[str]] = None,
        defaults: Optional[Dict[int, List[str]]] = None,
        levels: tuple = (1, 2, 3),
        title: Optional[str] = None,
    ):
        super().__init__(parent)
        # 条1: 可传 options/levels 复用于项目预算等「动态列」表(默认仍按 ViewMode 取主网格列)。
        self.setWindowTitle(title or _ui_t("ui.chrome.configure_columns_per_level"))
        self.resize(460, 540)
        self._mode = mode
        self._options = list(options) if options is not None else _column_options(mode)
        self._mandatory = (
            set(mandatory) if mandatory is not None else set(COLUMN_LEVEL_MANDATORY_BY_MODE.get(mode, ()))
        )
        self._levels = tuple(levels)
        self._checks: Dict[int, Dict[str, QCheckBox]] = {lv: {} for lv in self._levels}

        # 当前生效列集(自定义覆盖出厂默认)。
        sets = dict(defaults if defaults is not None else COLUMN_LEVELS_BY_MODE.get(mode, {}))
        for lv, keys in (custom or {}).items():
            if keys:
                sets[int(lv)] = list(keys)

        root = QVBoxLayout(self)
        tip = QLabel(
            _ui_t("ui.chrome.check_the_columns_to_show_at_each_level_level_4_always_shows_all_identity_columns_are_always_on_saved_changes_apply_immediately_and_persist")
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#5b6573;")
        root.addWidget(tip)

        tabs = QTabWidget(self)
        for lv in self._levels:
            page = QWidget()
            pl = QVBoxLayout(page)
            pl.setContentsMargins(6, 6, 6, 6)
            pl.setSpacing(2)
            active = set(sets.get(lv) or []) | self._mandatory
            for key, label in self._options:
                display = column_title(key, label) if key in COLUMN_BY_KEY else str(label)
                cb = QCheckBox(f"{display}  ({key})", page)
                cb.setChecked(key in active)
                if key in self._mandatory:
                    cb.setChecked(True)
                    cb.setEnabled(False)  # 身份列恒勾
                pl.addWidget(cb)
                self._checks[lv][key] = cb
            pl.addStretch(1)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            tabs.addTab(scroll, f"{_ui_t("ui.chrome.set")} {lv}")
        root.addWidget(tabs, 1)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def result_sets(self) -> Dict[int, List[str]]:
        """返回每级勾选的列 key(按显示顺序), 恒含身份列。"""
        order = [k for k, _ in self._options]
        out: Dict[int, List[str]] = {}
        for lv in self._levels:
            chosen = {k for k, cb in self._checks[lv].items() if cb.isChecked()}
            chosen |= self._mandatory
            out[lv] = [k for k in order if k in chosen]
        return out
