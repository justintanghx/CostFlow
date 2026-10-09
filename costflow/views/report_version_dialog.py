"""报告版本选择弹窗 —— 大改造III 第二验收批 item1 + 全量上云批(2026-06-17)。

owner: 生成成本报告时不能总用「最新」, 要能**自己选**版本。本弹窗按项目各给:
- 「本次动态快照」下拉 —— 默认最新, 可选任一历史拍照(报告正文/图表/后评估的动态成本侧基于它)。
- 「上次对比快照」下拉 —— 默认次新, 「(无)」= 不做上期对比。
- 「预算版本(用于后评估)」下拉 —— 默认最新(当前)版本, 可选任一历史预算版本。

★owner 2026-06-17:「动态成本与预算是两个概念」——成本后评估报告要能**独立**选预算版本与动态版本
(默认 预算=最新版本、动态=最近一期快照)。故新增「预算版本」下拉: 选了哪版预算, 后评估报告的预算
列就按那版现算(不再被定格在快照里的旧预算); 动态成本报告仍用快照内的动态成本侧。

纯 Qt、可离屏冒烟测试: ``selections()`` 返回
``{pid: {"current": id, "previous": id_or_"", "budget_version_id": id_or_""}}``。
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


class ReportVersionDialog(QDialog):
    """按项目选择 本次/上次对比 动态快照版本 + 预算版本(后评估用)。"""

    def __init__(self, projects: list, parent=None):
        """``projects`` = ``[{pid, name, snapshots:[{id,label}], budget_versions:[{id,label}]}]``
        (snapshots / budget_versions 均最新在前; budget_versions 可缺省=空)。"""
        super().__init__(parent)
        from costflow.services.i18n import t

        self.setWindowTitle(t("dlg.report_version.title"))
        self.setMinimumWidth(460)
        # pid -> (本次快照, 上次对比快照, 预算版本)
        self._combos: dict[str, tuple[QComboBox, QComboBox, QComboBox | None]] = {}
        root = QVBoxLayout(self)
        root.addWidget(
            QLabel(
                t("dlg.report_version.intro")
            )
        )
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        inner = QWidget(scroll)
        iv = QVBoxLayout(inner)
        for proj in projects or []:
            pid = str(proj.get("pid") or "")
            snaps = list(proj.get("snapshots") or [])
            budgets = list(proj.get("budget_versions") or [])
            box = QGroupBox(str(proj.get("name") or pid), inner)
            form = QFormLayout(box)
            cur = QComboBox(box)
            prev = QComboBox(box)
            for s in snaps:
                label = str(s.get("label") or s.get("id") or "")
                cur.addItem(label, str(s.get("id") or ""))
                prev.addItem(label, str(s.get("id") or ""))
            prev.addItem(t("dlg.report_version.none_label"), "")
            # 默认: 本次=最新(第0项); 上次对比=次新(第1项), 只有一张快照则=（无）。
            cur.setCurrentIndex(0)
            prev.setCurrentIndex(1 if len(snaps) >= 2 else prev.count() - 1)
            form.addRow(t("dlg.report_version.current_snapshot"), cur)
            form.addRow(t("dlg.report_version.previous_snapshot"), prev)
            budget_combo: QComboBox | None = None
            if budgets:
                budget_combo = QComboBox(box)
                for b in budgets:
                    budget_combo.addItem(
                        str(b.get("label") or b.get("id") or ""), str(b.get("id") or "")
                    )
                budget_combo.setCurrentIndex(0)  # 默认最新(当前)预算版本
                form.addRow(t("dlg.report_version.budget_version"), budget_combo)
            iv.addWidget(box)
            self._combos[pid] = (cur, prev, budget_combo)
        iv.addStretch(1)
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)
        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(t("common.ok"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        root.addWidget(bb)

    def selections(self) -> dict:
        """``{pid: {"current": id, "previous": id_or_"", "budget_version_id": id_or_""}}``。

        若用户把「本次」「上次对比」选成同一张, 上次对比按「无」处理。预算版本缺省(无预算)→ 空串。"""
        out: dict = {}
        for pid, (cur, prev, budget) in self._combos.items():
            cur_id = str(cur.currentData() or "")
            prev_id = str(prev.currentData() or "")
            if prev_id and prev_id == cur_id:
                prev_id = ""
            bv_id = str(budget.currentData() or "") if budget is not None else ""
            out[pid] = {"current": cur_id, "previous": prev_id, "budget_version_id": bv_id}
        return out
