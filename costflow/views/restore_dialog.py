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

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)

from ..services import project_restore as pr
from ..services.i18n import t

_KIND_LABEL_KEYS = {
    "change": "dlg.restore.kind.change",
    "revive": "dlg.restore.kind.revive",
    "soft_delete": "dlg.restore.kind.soft_delete",
}

_TABLE_LABELS = {
    "cloud_project_profile": "项目信息",
    "cloud_project_cost_overrides": "项目成本覆盖",
    "cloud_project_mapping": "项目映射",
    "cloud_project_master": "项目主数据",
    "cloud_vendor_master": "供应商主数据",
    "cloud_vendor_mapping": "供应商映射",
    "cloud_cost_code_dict": "科目释义",
    "cloud_custom_cell_values": "自定义列",
    "cloud_contract_ledger": "合同台账",
    "cloud_contract_ledger_lines": "合同明细",
    "cloud_worker_master": "工人名单",
    "cloud_permission_rules": "权限规则",
    "split_rows": "拆分行（仅手动）",
    "cell_state": "单元格修改",
}


def _table_label(table: str) -> str:
    mapped = _TABLE_LABELS.get(table)
    if mapped:
        return t(f"dlg.table.{table}", mapped)
    return table


def _kind_label(kind: str) -> str:
    key = _KIND_LABEL_KEYS.get(kind)
    return t(key, kind) if key else kind


class RestoreDialog(QDialog):
    restored = pyqtSignal()

    def __init__(self, db, cache_dir: str, user_id: str = "local", parent=None):
        super().__init__(parent)
        self._db = db
        self._cache_dir = cache_dir
        self._user_id = str(user_id or "local")
        self._snaps = []
        self._changes = []
        self.resize(760, 500)

        lay = QVBoxLayout(self)

        self._tip = QLabel()
        self._tip.setWordWrap(True)
        lay.addWidget(self._tip)

        row = QHBoxLayout()
        self._project_label = QLabel()
        row.addWidget(self._project_label)
        self.proj = QComboBox()
        self.proj.setMinimumWidth(280)
        row.addWidget(self.proj)
        self._restore_to_label = QLabel()
        row.addWidget(self._restore_to_label)
        self.snap = QComboBox()
        self.snap.setMinimumWidth(190)
        row.addWidget(self.snap)
        self.btn = QPushButton()
        self.btn.clicked.connect(self._do_preview)
        row.addWidget(self.btn)
        row.addStretch(1)
        lay.addLayout(row)

        self.table = QTableWidget(0, 5)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)

        bottom = QHBoxLayout()
        self.check_all = QPushButton()
        self.check_all.clicked.connect(lambda: self._set_all(True))
        self.uncheck_all = QPushButton()
        self.uncheck_all.clicked.connect(lambda: self._set_all(False))
        self.check_all.setEnabled(False)
        self.uncheck_all.setEnabled(False)
        bottom.addWidget(self.check_all)
        bottom.addWidget(self.uncheck_all)
        bottom.addStretch(1)
        self.exec_btn = QPushButton()
        self.exec_btn.setEnabled(False)
        self.exec_btn.clicked.connect(self._do_execute)
        bottom.addWidget(self.exec_btn)
        self._close_btn = QPushButton()
        self._close_btn.clicked.connect(self.accept)
        bottom.addWidget(self._close_btn)
        lay.addLayout(bottom)

        self._apply_texts()
        self._load_projects()
        self._load_snapshots()

    def _apply_texts(self) -> None:
        self.setWindowTitle(t("dlg.restore.title"))
        self._tip.setText(t("dlg.restore.intro"))
        self._project_label.setText(t("dlg.restore.project"))
        self._restore_to_label.setText(t("dlg.restore.restore_to"))
        self.btn.setText(t("dlg.restore.preview"))
        self.table.setHorizontalHeaderLabels(
            [
                t("dlg.restore.col_restore"),
                t("dlg.restore.col_table"),
                t("dlg.restore.col_key"),
                t("dlg.restore.col_change"),
                t("dlg.restore.col_contested"),
            ]
        )
        if not self.summary.text():
            self.summary.setText(t("dlg.restore.summary_idle"))
        self.check_all.setText(t("dlg.restore.select_all"))
        self.uncheck_all.setText(t("dlg.restore.clear_all"))
        self.exec_btn.setText(t("dlg.restore.execute"))
        self._close_btn.setText(t("common.close"))

    def _load_projects(self) -> None:
        ids: set[str] = set()
        for table in ("cloud_contract_ledger", "cloud_off_process_cost", "cloud_project_master"):
            try:
                for row in self._db.fetchall(
                    f"SELECT DISTINCT project_id FROM {table} WHERE COALESCE(project_id,'')<>''"
                ):
                    ids.add(str(row["project_id"]))
            except Exception:
                pass
        for pid in sorted(ids):
            self.proj.addItem(pid)
        if self.proj.count() == 0:
            self.btn.setEnabled(False)
            self.summary.setText(t("dlg.restore.no_project_data"))

    def _load_snapshots(self) -> None:
        self._snaps = pr.list_snapshots(self._cache_dir)
        for snap in self._snaps:
            self.snap.addItem(snap.label)
        if not self._snaps:
            self.snap.addItem(t("dlg.restore.no_snapshot_placeholder"))
            self.btn.setEnabled(False)
            self.summary.setText(t("dlg.restore.no_snapshot_summary"))

    def _can_write(self, pid: str) -> bool:
        try:
            from ..services.permissions import ACTION_EDIT_BUSINESS, PermissionService

            return (
                PermissionService(self._db)
                .check(self._user_id, ACTION_EDIT_BUSINESS, scope={"project_id": pid})
                .allowed
            )
        except Exception:
            return False

    def _do_preview(self) -> None:
        pid = self.proj.currentText().strip()
        idx = self.snap.currentIndex()
        if not pid or idx < 0 or idx >= len(self._snaps):
            return
        snap = self._snaps[idx]
        try:
            conn, tmp = pr.open_snapshot_db(snap.path)
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.restore.title"),
                _ui_error_message('dlg.restore.open_snapshot_failed', exc, context='restore_dialog._do_preview'),
            )
            return
        try:
            changes = pr.preview_project_restore(self._db._conn, conn, pid, snap.timestamp)
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.restore.title"),
                _ui_error_message('dlg.restore.preview_failed', exc, context='restore_dialog._do_preview'),
            )
            pr.close_snapshot_db(conn, tmp)
            return
        pr.close_snapshot_db(conn, tmp)
        self._fill(changes)

    def _fill(self, changes) -> None:
        self._changes = list(changes)
        self.table.setRowCount(0)
        for change in self._changes:
            row = self.table.rowCount()
            self.table.insertRow(row)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(
                Qt.CheckState.Unchecked if change.contested else Qt.CheckState.Checked
            )
            self.table.setItem(row, 0, chk)
            self.table.setItem(row, 1, QTableWidgetItem(_table_label(change.table)))
            self.table.setItem(row, 2, QTableWidgetItem(str(change.key)))
            self.table.setItem(row, 3, QTableWidgetItem(_kind_label(change.kind)))
            self.table.setItem(
                row,
                4,
                QTableWidgetItem(t("common.yes") if change.contested else ""),
            )

        count = len(self._changes)
        contested = sum(1 for change in self._changes if change.contested)
        pid = self.proj.currentText().strip()
        can_write = self._can_write(pid)
        has_rows = count > 0
        self.exec_btn.setEnabled(has_rows and can_write)
        self.check_all.setEnabled(has_rows)
        self.uncheck_all.setEnabled(has_rows)

        if count == 0:
            self.summary.setText(t("dlg.restore.summary_match"))
            return
        if not can_write:
            self.exec_btn.setToolTip(t("dlg.restore.no_permission_tooltip").format(project=pid))
            self.summary.setText(
                t("dlg.restore.summary_no_permission").format(
                    total=count,
                    contested=contested,
                    project=pid,
                )
            )
            return

        self.exec_btn.setToolTip("")
        self.summary.setText(
            t("dlg.restore.summary_ready").format(total=count, contested=contested)
        )

    def _set_all(self, on: bool) -> None:
        state = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                item.setCheckState(state)

    def _selected_changes(self):
        out = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                out.append(self._changes[row])
        return out

    def _do_execute(self) -> None:
        pid = self.proj.currentText().strip()
        idx = self.snap.currentIndex()
        if not pid or idx < 0 or idx >= len(self._snaps):
            return
        if not self._can_write(pid):
            QMessageBox.warning(
                self,
                t("dlg.restore.execute_title"),
                t("dlg.restore.err_no_permission_execute").format(project=pid),
            )
            return

        selected = self._selected_changes()
        if not selected:
            QMessageBox.information(
                self,
                t("dlg.restore.execute_title"),
                t("dlg.restore.info_none_selected"),
            )
            return

        contested = sum(1 for change in selected if change.contested)
        overwrite_warning = ""
        if contested:
            overwrite_warning = "\n\n" + t("dlg.restore.confirm_overwrite_warning").format(
                count=contested
            )
        text, ok = QInputDialog.getText(
            self,
            t("dlg.restore.confirm_title"),
            t("dlg.restore.confirm_message").format(
                project=pid,
                count=len(selected),
                overwrite=overwrite_warning,
            ),
        )
        if not ok or text.strip() != pid:
            QMessageBox.information(
                self,
                t("dlg.restore.execute_title"),
                t("dlg.restore.confirm_name_mismatch"),
            )
            return

        snap = self._snaps[idx]
        try:
            conn, tmp = pr.open_snapshot_db(snap.path)
        except Exception as exc:
            QMessageBox.warning(
                self,
                t("dlg.restore.execute_title"),
                _ui_error_message('dlg.restore.err_open_snapshot_execute', exc, context='restore_dialog._do_execute'),
            )
            return
        try:
            from ..services.project_restore_apply import apply_restore

            res = apply_restore(self._db, conn, pid, selected, user_name=self._user_id)
        except Exception as exc:
            pr.close_snapshot_db(conn, tmp)
            QMessageBox.critical(
                self,
                t("dlg.restore.execute_title"),
                _ui_error_message('dlg.restore.err_execute_failed', exc, context='restore_dialog._do_execute'),
            )
            return
        pr.close_snapshot_db(conn, tmp)
        self._report(res)

    def _report(self, res) -> None:
        if res.errors:
            QMessageBox.critical(
                self,
                t("dlg.restore.execute_title"),
                _ui_error_message('dlg.restore.err_batch_failed', res.errors, context='restore_dialog._report'),
            )
            return

        by_kind = res.by_kind
        msg = t("dlg.restore.report_applied").format(
            applied=res.applied,
            change=by_kind["change"],
            revive=by_kind["revive"],
            soft_delete=by_kind["soft_delete"],
        )
        extra = []
        if res.skipped_scope:
            extra.append(t("dlg.restore.report_skipped_scope").format(count=res.skipped_scope))
        if res.skipped_lane_a:
            extra.append(t("dlg.restore.report_skipped_lane_a").format(count=res.skipped_lane_a))
        if res.skipped_missing:
            extra.append(t("dlg.restore.report_skipped_missing").format(count=res.skipped_missing))
        if res.skipped_unknown:
            extra.append(t("dlg.restore.report_skipped_unknown").format(count=res.skipped_unknown))
        if extra:
            msg += "\n(" + "; ".join(extra) + ")"

        QMessageBox.information(
            self,
            t("dlg.restore.execute_title"),
            msg + "\n\n" + t("dlg.restore.report_auto_sync"),
        )
        if res.applied:
            self.restored.emit()
        self._do_preview()
