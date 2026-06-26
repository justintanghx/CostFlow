"""按项目数据恢复对话框(救命功能·owner 第1问·计划 §5.5)。

选「项目 + 恢复到哪个时间点(本地快照)」→ **预览**会改哪些行(将改/将复活/将移除, 并标"快照后被别人
改过")→ 逐行勾选(陈旧行默认不勾, 决策①)→ **输项目名二次确认**(决策④)→ **执行恢复**(经
:func:`project_restore_apply.apply_restore` 集中闸前向写 + 入队 LWW 传播到别机)。

# owner 5 决策落地
①陈旧覆盖默认跳过(``contested`` 行默认不勾, 手动勾才覆盖) ②回溯深度=30 份快照 ③谁能恢复=**有该项目
写权限者**(执行恢复前查 ``PermissionService.check(edit_business_data, project_id)``, 无权限拦) ④二次审批=
执行前列将改 N 行 + **输项目名确认** ⑤PITR=不开(只能恢复到本地快照时间点)。

预览计算复用 :mod:`costflow.services.project_restore`(只读); 写回复用
:mod:`costflow.services.project_restore_apply`(每项目一事务、全有或全无、经对抗审查加固)。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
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
    """按项目+选时间点的数据恢复(预览 → 勾选 → 确认 → 写回)。

    ``db`` = 当前 Database; ``cache_dir`` = auto_cache 快照目录; ``user_id`` = 当前用户(执行恢复权限闸)。
    成功写回后发 :attr:`restored` 信号(主窗口接它重算刷新)。"""

    restored = pyqtSignal()  # 成功执行恢复后发出 → 主窗口重算刷新

    def __init__(self, db, cache_dir: str, user_id: str = "local", parent=None):
        super().__init__(parent)
        self._db = db
        self._cache_dir = cache_dir
        self._user_id = str(user_id or "local")
        self._snaps = []
        self._changes = []  # 与表格行一一对应的 RestoreChange
        self.setWindowTitle("数据恢复")
        self.resize(760, 500)

        lay = QVBoxLayout(self)
        tip = QLabel(
            "把某个项目恢复到某个历史时间点 —— 先预览会改哪些行, 勾选要恢复的, 再确认执行。\n"
            "标「是」的行是快照之后别人又改过的(恢复会覆盖他们的新改动), **默认不勾**; 要恢复请手动勾上。"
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

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["恢复?", "表", "主键", "改动", "快照后被他人改过"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)

        self.summary = QLabel("选好项目和时间点, 点「预览」。")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)

        bottom = QHBoxLayout()
        self.check_all = QPushButton("全选")
        self.check_all.clicked.connect(lambda: self._set_all(True))
        self.uncheck_all = QPushButton("全不选")
        self.uncheck_all.clicked.connect(lambda: self._set_all(False))
        self.check_all.setEnabled(False)
        self.uncheck_all.setEnabled(False)
        bottom.addWidget(self.check_all)
        bottom.addWidget(self.uncheck_all)
        bottom.addStretch(1)
        self.exec_btn = QPushButton("执行恢复")
        self.exec_btn.setEnabled(False)
        self.exec_btn.clicked.connect(self._do_execute)
        bottom.addWidget(self.exec_btn)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        bottom.addWidget(close)
        lay.addLayout(bottom)

        self._load_projects()
        self._load_snapshots()

    # ---- 加载 ----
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

    # ---- 权限闸(决策③) ----
    def _can_write(self, pid: str) -> bool:
        try:
            from ..services.permissions import ACTION_EDIT_BUSINESS, PermissionService

            return (
                PermissionService(self._db)
                .check(self._user_id, ACTION_EDIT_BUSINESS, scope={"project_id": pid})
                .allowed
            )
        except Exception:  # noqa: BLE001 — 取不到权限服务 → 保守视为无权限
            return False

    # ---- 预览 ----
    def _do_preview(self) -> None:
        pid = self.proj.currentText().strip()
        idx = self.snap.currentIndex()
        if not pid or idx < 0 or idx >= len(self._snaps):
            return
        snap = self._snaps[idx]
        try:
            conn, tmp = pr.open_snapshot_db(snap.path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "数据恢复", f"打开快照失败：\n{e}")
            return
        try:
            changes = pr.preview_project_restore(self._db._conn, conn, pid, snap.timestamp)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "数据恢复", f"预览失败：\n{e}")
            pr.close_snapshot_db(conn, tmp)
            return
        pr.close_snapshot_db(conn, tmp)
        self._fill(changes)

    def _fill(self, changes) -> None:
        self._changes = list(changes)
        self.table.setRowCount(0)
        for c in self._changes:
            r = self.table.rowCount()
            self.table.insertRow(r)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            # 决策①: 陈旧(contested)行默认不勾, 其余默认勾。
            chk.setCheckState(Qt.CheckState.Unchecked if c.contested else Qt.CheckState.Checked)
            self.table.setItem(r, 0, chk)
            self.table.setItem(r, 1, QTableWidgetItem(c.table))
            self.table.setItem(r, 2, QTableWidgetItem(str(c.key)))
            self.table.setItem(r, 3, QTableWidgetItem(_KIND_ZH.get(c.kind, c.kind)))
            self.table.setItem(r, 4, QTableWidgetItem("是" if c.contested else ""))
        n = len(self._changes)
        nc = sum(1 for c in self._changes if c.contested)
        pid = self.proj.currentText().strip()
        can = self._can_write(pid)
        has_rows = n > 0
        self.exec_btn.setEnabled(has_rows and can)
        self.check_all.setEnabled(has_rows)
        self.uncheck_all.setEnabled(has_rows)
        if n == 0:
            self.summary.setText("该项目当前与所选时间点**一致**,无需恢复(没有任何改动)。")
        elif not can:
            self.exec_btn.setToolTip(f"你没有项目「{pid}」的编辑权限,无法执行恢复(决策③)。")
            self.summary.setText(
                f"共 {n} 处改动(其中 {nc} 处快照后被他人改过)。"
                f"⚠ 你没有项目「{pid}」的写权限, 只能预览不能执行。"
            )
        else:
            self.exec_btn.setToolTip("")
            self.summary.setText(
                f"共 {n} 处改动;其中 {nc} 处是快照之后别人又改过的(默认不勾, 勾上才会覆盖)。"
                "勾选要恢复的行, 点「执行恢复」。"
            )

    def _set_all(self, on: bool) -> None:
        st = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it is not None:
                it.setCheckState(st)

    # ---- 执行恢复(决策③④ + 写回) ----
    def _selected_changes(self):
        out = []
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                out.append(self._changes[r])
        return out

    def _do_execute(self) -> None:
        pid = self.proj.currentText().strip()
        idx = self.snap.currentIndex()
        if not pid or idx < 0 or idx >= len(self._snaps):
            return
        if not self._can_write(pid):  # 决策③ 权限闸(双保险, 按钮已禁用)
            QMessageBox.warning(self, "执行恢复", f"你没有项目「{pid}」的编辑权限,无法恢复。")
            return
        selected = self._selected_changes()
        if not selected:
            QMessageBox.information(self, "执行恢复", "没有勾选任何要恢复的行。")
            return
        n_contested = sum(1 for c in selected if c.contested)
        warn = (
            f"\n\n⚠ 其中 {n_contested} 处是快照之后别人又改过的, 恢复会**覆盖他们的新改动**。"
            if n_contested
            else ""
        )
        # 决策④ 二次审批: 输项目名确认。
        text, ok = QInputDialog.getText(
            self,
            "确认执行恢复",
            f"将把项目「{pid}」的 {len(selected)} 处改动恢复到所选时间点。{warn}\n\n"
            "此操作会**真的修改数据**并自动同步到其他机器(可被后续编辑再覆盖)。\n"
            f"确认请输入项目名「{pid}」:",
        )
        if not ok or text.strip() != pid:
            QMessageBox.information(self, "执行恢复", "项目名不匹配, 已取消(未改动任何数据)。")
            return
        snap = self._snaps[idx]
        try:
            conn, tmp = pr.open_snapshot_db(snap.path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "执行恢复", f"打开快照失败：\n{e}")
            return
        try:
            from ..services.project_restore_apply import apply_restore

            res = apply_restore(self._db, conn, pid, selected, user_name=self._user_id)
        except Exception as e:  # noqa: BLE001 — 引擎已整批回滚, 这里只兜底报错
            pr.close_snapshot_db(conn, tmp)
            QMessageBox.critical(self, "执行恢复", f"恢复失败(已回滚, 未改动数据)：\n{e}")
            return
        pr.close_snapshot_db(conn, tmp)
        self._report(res)

    def _report(self, res) -> None:
        if res.errors:
            QMessageBox.critical(
                self,
                "执行恢复",
                "恢复失败(整批已回滚, 未改动任何数据):\n" + "; ".join(res.errors),
            )
            return
        bk = res.by_kind
        msg = f"已恢复 {res.applied} 处(改 {bk['change']} / 复活 {bk['revive']} / 移除 {bk['soft_delete']})。"
        extra = []
        if res.skipped_scope:
            extra.append(f"作用域不符跳过 {res.skipped_scope}")
        if res.skipped_lane_a:
            extra.append(f"单元格覆盖暂不支持 {res.skipped_lane_a}")
        if res.skipped_missing:
            extra.append(f"已不存在跳过 {res.skipped_missing}")
        if res.skipped_unknown:
            extra.append(f"非镜像表跳过 {res.skipped_unknown}")
        if extra:
            msg += "\n(" + "; ".join(extra) + ")"
        QMessageBox.information(self, "执行恢复", msg + "\n\n改动会自动同步到其他机器。")
        if res.applied:
            self.restored.emit()  # 主窗口重算刷新
        self._do_preview()  # 重新预览(应剩 0 或仅未勾选的)
