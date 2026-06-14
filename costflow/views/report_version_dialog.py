"""报告版本选择弹窗 —— 大改造III 第二验收批 item1。

owner: 生成成本报告时不能总用「最新」拍照, 要能**自己选**用哪次动态快照。本弹窗按项目各给:
- 「本次动态快照」下拉 —— 默认最新, 可选任一历史拍照(报告正文/图表/后评估都基于它)。
- 「上次对比快照」下拉 —— 默认次新, 「(无)」= 不做上期对比。

★预算是**拍照时定格在该快照里**(决策24 完整定格), 所以选了哪次快照=用那次的预算; 故本弹窗不单列
「预算版本」下拉(避免动态/预算口径错配)。每个下拉标签带该快照的时间/动态合计/编制人, 一目了然。

纯 Qt、可离屏冒烟测试: ``selections()`` 返回 ``{pid: {"current": id, "previous": id_or_""}}``。
"""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

_NONE_LABEL = "（无：不做上期对比）"


class ReportVersionDialog(QDialog):
    """按项目选择 本次/上次对比 动态快照版本。"""

    def __init__(self, projects: list, parent=None):
        """``projects`` = ``[{pid, name, snapshots:[{id, label}]}]`` (snapshots 最新在前)。"""
        super().__init__(parent)
        from costflow.services.i18n import label as _lbl  # 条28

        self.setWindowTitle(_lbl("生成报告 — 选择分析版本"))
        self.setMinimumWidth(460)
        self._combos: dict[str, tuple[QComboBox, QComboBox]] = {}
        root = QVBoxLayout(self)
        root.addWidget(
            QLabel(
                _lbl(
                    "为每个项目选择用于本次报告的动态快照版本。\n"
                    "（预算在拍照时已定格进该快照，选哪次快照即用那次的预算。）"
                )
            )
        )
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        inner = QWidget(scroll)
        iv = QVBoxLayout(inner)
        for proj in projects or []:
            pid = str(proj.get("pid") or "")
            snaps = list(proj.get("snapshots") or [])
            box = QGroupBox(str(proj.get("name") or pid), inner)
            form = QFormLayout(box)
            cur = QComboBox(box)
            prev = QComboBox(box)
            for s in snaps:
                label = str(s.get("label") or s.get("id") or "")
                cur.addItem(label, str(s.get("id") or ""))
                prev.addItem(label, str(s.get("id") or ""))
            prev.addItem(_lbl(_NONE_LABEL), "")
            # 默认: 本次=最新(第0项); 上次对比=次新(第1项), 只有一张快照则=（无）。
            cur.setCurrentIndex(0)
            prev.setCurrentIndex(1 if len(snaps) >= 2 else prev.count() - 1)
            form.addRow(_lbl("本次动态快照："), cur)
            form.addRow(_lbl("上次对比快照："), prev)
            iv.addWidget(box)
            self._combos[pid] = (cur, prev)
        iv.addStretch(1)
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)
        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        root.addWidget(bb)

    def selections(self) -> dict:
        """``{pid: {"current": snapshot_id, "previous": snapshot_id_or_""}}``。

        若用户把「本次」「上次对比」选成同一张, 上次对比按「无」处理(自身不和自身比)。"""
        out: dict = {}
        for pid, (cur, prev) in self._combos.items():
            cur_id = str(cur.currentData() or "")
            prev_id = str(prev.currentData() or "")
            if prev_id and prev_id == cur_id:
                prev_id = ""
            out[pid] = {"current": cur_id, "previous": prev_id}
        return out
