"""按项目数据恢复·**只读预览**对话框(救命功能·owner 第1问·计划 §5.5)。

选「项目 + 恢复到哪个时间点(本地快照)」→ 看**会改哪些行**(将改/将复活/将移除, 并标"快照后被别人改过")。
**本窗口只预览, 绝不写库**(写回功能待 owner 拍板 5 决策后开放, 见 services/project_restore.py 模块说明)。
计算全部复用 :mod:`costflow.services.project_restore`(已单测 + 实库验证)。
"""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..services import project_restore as pr

_KIND_ZH = {"change": "将改", "revive": "将复活", "soft_delete": "将移除"}


class RestoreDialog(QDialog):
    """按项目+选时间点的只读恢复预览。``db`` = 当前 Database; ``cache_dir`` = auto_cache 快照目录。"""

    def __init__(self, db, cache_dir: str, parent=None):
        super().__init__(parent)
        self._db = db
        self._cache_dir = cache_dir
        self._snaps = []
        self.setWindowTitle("数据恢复预览（只读）")
        self.resize(740, 480)

        lay = QVBoxLayout(self)
        tip = QLabel(
            "把某个项目恢复到某个历史时间点 —— 先看会改哪些行。\n"
            "本窗口**只预览、不会真的改数据**;标「是」的行是快照之后别人又改过的(恢复会覆盖他们的新改动,默认先别恢复这些)。"
        )
        tip.setWordWrap(True)
        lay.addWidget(tip)

        row = QHBoxLayout()
        row.addWidget(QLabel("项目:"))
        self.proj = QComboBox()
        self.proj.setMinimumWidth(280)
        row.addWidget(self.proj)
        row.addWidget(QLabel("恢复到:"))
        self.snap = QComboBox()
        self.snap.setMinimumWidth(190)
        row.addWidget(self.snap)
        self.btn = QPushButton("预览")
        self.btn.clicked.connect(self._do_preview)
        row.addWidget(self.btn)
        row.addStretch(1)
        lay.addLayout(row)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["表", "主键", "改动", "快照后被他人改过"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)

        self.summary = QLabel("选好项目和时间点, 点「预览」。")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)

        bottom = QHBoxLayout()
        self.exec_btn = QPushButton("执行恢复（开发中）")
        self.exec_btn.setEnabled(False)
        self.exec_btn.setToolTip("写回功能待 owner 拍板 5 项决策后开放;当前仅只读预览。")
        bottom.addWidget(self.exec_btn)
        bottom.addStretch(1)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        bottom.addWidget(close)
        lay.addLayout(bottom)

        self._load_projects()
        self._load_snapshots()

    def _load_projects(self) -> None:
        ids: set = set()
        for t in ("cloud_contract_ledger", "cloud_off_process_cost", "cloud_project_master"):
            try:
                for r in self._db.fetchall(
                    f"SELECT DISTINCT project_id FROM {t} WHERE COALESCE(project_id,'')<>''"  # noqa: S608
                ):
                    ids.add(str(r["project_id"]))
            except Exception:  # noqa: BLE001 — 某表不存在不影响其余
                pass
        for pid in sorted(ids):
            self.proj.addItem(pid)
        if self.proj.count() == 0:
            self.btn.setEnabled(False)
            self.summary.setText("当前库里没有带项目归属的数据可恢复。")

    def _load_snapshots(self) -> None:
        self._snaps = pr.list_snapshots(self._cache_dir)
        for s in self._snaps:
            self.snap.addItem(s.label)
        if not self._snaps:
            self.snap.addItem("(无本地快照)")
            self.btn.setEnabled(False)
            self.summary.setText("没有找到本地快照(auto_cache),暂无可恢复的时间点。")

    def _do_preview(self) -> None:
        pid = self.proj.currentText().strip()
        idx = self.snap.currentIndex()
        if not pid or idx < 0 or idx >= len(self._snaps):
            return
        snap = self._snaps[idx]
        try:
            conn, tmp = pr.open_snapshot_db(snap.path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "数据恢复预览", f"打开快照失败：\n{e}")
            return
        try:
            # live 用当前库的只读查询(preview 只读, 绝不写); snapshot 用刚打开的只读连接。
            changes = pr.preview_project_restore(self._db._conn, conn, pid, snap.timestamp)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "数据恢复预览", f"预览失败：\n{e}")
            pr.close_snapshot_db(conn, tmp)
            return
        pr.close_snapshot_db(conn, tmp)
        self._fill(changes)

    def _fill(self, changes) -> None:
        self.table.setRowCount(0)
        for c in changes:
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, QTableWidgetItem(c.table))
            self.table.setItem(r, 1, QTableWidgetItem(str(c.key)))
            self.table.setItem(r, 2, QTableWidgetItem(_KIND_ZH.get(c.kind, c.kind)))
            self.table.setItem(r, 3, QTableWidgetItem("是" if c.contested else ""))
        n = len(changes)
        nc = sum(1 for c in changes if c.contested)
        if n == 0:
            self.summary.setText("该项目当前与所选时间点**一致**,无需恢复(没有任何改动)。")
        else:
            self.summary.setText(
                f"共 {n} 处改动;其中 {nc} 处是快照之后别人又改过的(恢复会覆盖他们的新改动,需谨慎)。"
                "（本窗口只预览,不会真的改数据。）"
            )
