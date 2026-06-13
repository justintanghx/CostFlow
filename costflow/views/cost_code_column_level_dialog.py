"""科目视角横向 outline「列集配置」弹窗 (大改造III Step5)。

右键左上角 Excel 格子 → 本弹窗: 为「列」级别 1/2/3 各自勾选要显示的列。
出厂默认见 ``grid_columns.COST_CODE_COLUMN_LEVELS``; 改完即生效并经 SettingsDAO 持久化,
**正式发布后无需改代码即可调整列集**(owner 2026-06-13 要求)。第 4 级恒=全部列, 不可配置。

纯 PyQt6、无业务依赖, 可 offscreen 冒烟。
"""

from __future__ import annotations

from typing import Dict, List, Optional

from PyQt6.QtCore import Qt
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

from .grid_columns import (
    COLUMN_BY_KEY,
    COST_CODE_COLUMN_LEVELS,
    COST_CODE_COLUMN_MANDATORY,
    COST_CODE_LAYOUT,
)


def _cost_code_column_options():
    """COST_CODE 视角可选列: [(key, 中文标签)], 按版面顺序; 跳过纯派生/无意义列。"""
    out: List[tuple] = []
    for _sid, keys in COST_CODE_LAYOUT:
        for k in keys:
            col = COLUMN_BY_KEY.get(k)
            if col is None:
                continue
            out.append((k, col.label or k))
    return out


class CostCodeColumnLevelDialog(QDialog):
    """为列级别 1/2/3 勾选显示哪些列; ``result_sets()`` 返回 ``{1:[...],2:[...],3:[...]}``。"""

    def __init__(self, custom: Optional[Dict[int, List[str]]] = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("配置「列」级别显示的列")
        self.resize(460, 540)
        self._options = _cost_code_column_options()
        self._checks: Dict[int, Dict[str, QCheckBox]] = {1: {}, 2: {}, 3: {}}

        # 当前生效的列集(自定义覆盖出厂默认)。
        sets = dict(COST_CODE_COLUMN_LEVELS)
        for lv, keys in (custom or {}).items():
            if keys:
                sets[int(lv)] = list(keys)

        root = QVBoxLayout(self)
        tip = QLabel(
            "勾选每个「列」级别要显示的列(第 4 级恒为全部列, 无需配置)。\n"
            "Cost Code 是身份列, 恒勾不可取消。改完保存即生效并永久记住。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#5b6573;")
        root.addWidget(tip)

        tabs = QTabWidget(self)
        for lv in (1, 2, 3):
            page = QWidget()
            pl = QVBoxLayout(page)
            pl.setContentsMargins(6, 6, 6, 6)
            pl.setSpacing(2)
            active = set(sets.get(lv) or []) | set(COST_CODE_COLUMN_MANDATORY)
            for key, label in self._options:
                cb = QCheckBox(f"{label}  ({key})", page)
                cb.setChecked(key in active)
                if key in COST_CODE_COLUMN_MANDATORY:
                    cb.setChecked(True)
                    cb.setEnabled(False)  # 身份列恒勾
                pl.addWidget(cb)
                self._checks[lv][key] = cb
            pl.addStretch(1)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            tabs.addTab(scroll, f"列 {lv}")
        root.addWidget(tabs, 1)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def result_sets(self) -> Dict[int, List[str]]:
        """返回每级勾选的列 key(按版面顺序), 恒含身份列。"""
        order = [k for k, _ in self._options]
        out: Dict[int, List[str]] = {}
        for lv in (1, 2, 3):
            chosen = {k for k, cb in self._checks[lv].items() if cb.isChecked()}
            chosen |= set(COST_CODE_COLUMN_MANDATORY)
            out[lv] = [k for k in order if k in chosen]
        return out
