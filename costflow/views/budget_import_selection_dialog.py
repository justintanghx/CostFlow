"""Explicit project/version/amount/summary choices before any budget upload."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from costflow.services.budget_import_selection import BudgetImportSelection
from costflow.services.i18n import current_language
from costflow.workers.budget_import_selection_worker import BudgetImportSelectionWorker


class BudgetImportSelectionDialog(QDialog):
    def __init__(self, path, projects, parent=None, *, cached=None, catalog=None):
        super().__init__(parent)
        self.english = current_language() == "en"
        self.setWindowTitle(self.text("选择预算版本与总额", "Choose budget versions and totals"))
        self.setObjectName("budget_import_selection")
        self.projects = list(projects)
        self.catalog, self.model, self.worker = None, None, None
        self.project_id = None
        self.closing = False
        layout = QVBoxLayout(self)
        self.status = QLabel(
            self.text("正在本地只读核对文件，尚未上传…", "Reading locally; nothing uploaded…")
        )
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        form = QFormLayout()
        self.sheet, self.column, self.total = QComboBox(), QComboBox(), QComboBox()
        self.project = QPushButton(self.text("选择项目…", "Choose project…"))
        self.project.setObjectName("budget_select_project")
        self.project.setEnabled(False)
        for label, control in (
            (self.text("预算页签 / 版本", "Worksheet / version"), self.sheet),
            (self.text("目标项目", "Target project"), self.project),
            (self.text("金额列", "Amount column"), self.column),
            (self.text("源项目总额行", "Source project total row"), self.total),
        ):
            form.addRow(label, control)
        layout.addLayout(form)
        self.version_ok = QCheckBox(
            self.text("已确认这是本次要采用的正式版本", "This is the intended formal version")
        )
        self.total_ok = QCheckBox(
            self.text(
                "已核对所选行是该版本的项目总额", "The chosen row is this version's project total"
            )
        )
        layout.addWidget(self.version_ok)
        layout.addWidget(self.total_ok)
        actions = QHBoxLayout()
        self.add = QPushButton(self.text("加入本组预览", "Add to preview group"))
        self.remove = QPushButton(self.text("移除选中项", "Remove selected"))
        actions.addWidget(self.add)
        actions.addWidget(self.remove)
        layout.addLayout(actions)
        self.chosen = QListWidget()
        self.chosen.setMaximumHeight(120)
        layout.addWidget(self.chosen)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details, 1)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            self.text("提交云端预览", "Request cloud preview")
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        layout.addWidget(self.buttons)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.sheet.currentIndexChanged.connect(self._sheet_changed)
        self.column.currentIndexChanged.connect(self._column_changed)
        self.total.currentIndexChanged.connect(self._total_changed)
        self.project.clicked.connect(self._pick_project)
        self.add.clicked.connect(self._add)
        self.remove.clicked.connect(self._remove)
        available = self.screen().availableGeometry()
        self.setMaximumSize(max(1, available.width() - 32), max(1, available.height() - 64))
        self.resize(min(900, self.maximumWidth()), min(760, self.maximumHeight()))
        if catalog is not None:
            self._set_catalog(catalog)
        else:
            self.worker = BudgetImportSelectionWorker(path, self, cached=cached)
            self.worker.finished.connect(self._loaded)
            self.worker.start()

    def text(self, zh, en):
        return en if self.english else zh

    def _loaded(self):
        if self.closing or self.worker.cancelled:
            super().reject()
        elif self.worker.error:
            self.status.setText(
                self.text("读取失败，未创建导入请求：", "Read failed; no import request created: ")
                + str(self.worker.error)
            )
        else:
            self._set_catalog(self.worker.catalog)

    def _set_catalog(self, catalog):
        self.catalog = catalog
        self.model = BudgetImportSelection(catalog, self.projects)
        self.project.setEnabled(True)
        self.sheet.addItem(self.text("请选择版本", "Choose a version"), None)
        for row in catalog["sheets"]:
            if row.get("amount_columns"):
                self.sheet.addItem(row["sheet_name"], row["sheet_name"])
        self.status.setText(
            self.text(
                "本地候选，未上传。每组最多 8 页；同一项目只能选一个版本。总额候选不代表正式版本，未选择页保留。",
                "Local candidates; not uploaded. Up to 8 sheets per group and one version per project. Candidates do not establish formal totals; unselected sheets remain untouched.",
            )
        )
        self._render()

    def _sheet_changed(self):
        self.project_id = None
        self.project.setText(self.text("选择项目…", "Choose project…"))
        self.version_ok.setChecked(False)
        self.total_ok.setChecked(False)
        self.column.clear()
        self.column.addItem(self.text("请选择金额列", "Choose an amount column"), None)
        if self.model and self.sheet.currentData():
            source = self.model.sheets[self.sheet.currentData()]
            for column in source["amount_columns"]:
                self.column.addItem(f"{column['column']}: {column['label']}", column["column"])
        self._render()

    def _column_changed(self):
        self.total_ok.setChecked(False)
        self.total.clear()
        self.total.addItem(self.text("请选择源总额行", "Choose a source total row"), None)
        if self.model and self.sheet.currentData() and self.column.currentData() is not None:
            for row in self.model.summary_candidates(
                self.sheet.currentData(), self.column.currentData()
            ):
                label = " | ".join(row["labels"])[:160]
                self.total.addItem(f"{row['row']}: {row['amount']} — {label}", row["row"])
        self._render()

    def _total_changed(self):
        self.total_ok.setChecked(False)
        self._render()

    def set_project(self, project_id):
        if not self.model or project_id not in self.model.projects:
            raise ValueError("budget_selection_choose_project")
        self.project_id = project_id
        self.project.setText(self.model.projects[project_id]["project_name"])
        self.version_ok.setChecked(False)

    def _pick_project(self):
        if not self.model:
            return
        from costflow.views.project_picker_dialog import ProjectPickerDialog

        rows = [
            dict(
                pid=p["project_id"],
                name=p["project_name"],
                project_type=p.get("project_type", ""),
                cost_owner=p.get("cost_owner", ""),
            )
            for p in self.projects
        ]
        dialog = ProjectPickerDialog(rows, multi=False, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_ids():
            self.set_project(dialog.selected_ids()[0])
        dialog.deleteLater()

    def _add(self):
        if not self.model or not self.version_ok.isChecked() or not self.total_ok.isChecked():
            self.status.setText(
                self.text(
                    "请先明确项目、版本、金额列和总额行，并核对两个确认项。",
                    "Choose the project, version, amount column and total row, then review both confirmations.",
                )
            )
            return
        try:
            self.model.add(
                self.sheet.currentData(),
                self.project_id,
                self.column.currentData(),
                self.total.currentData(),
            )
        except (ValueError, KeyError, StopIteration):
            self.status.setText(
                self.text(
                    "选择不完整、同一项目重复或超出本组限额。请检查；更换同项目版本前须先移除原选项。",
                    "Incomplete selection, duplicate project or group limit exceeded. Remove a project's existing choice before replacing its version.",
                )
            )
            return
        self._render_chosen()

    def _remove(self):
        if self.model and self.chosen.currentRow() >= 0:
            self.model.remove(self.model.chosen[self.chosen.currentRow()]["sheet_name"])
            self._render_chosen()

    def _render_chosen(self):
        self.chosen.clear()
        for row in self.model.chosen:
            self.chosen.addItem(
                f"{self.model.projects[row['project_id']]['project_name']} ← {row['sheet_name']}"
            )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.model.chosen))
        self._render()

    def _render(self):
        if not self.model:
            return
        text = self.model.preview_text(self.english)
        if self.sheet.currentData():
            sheet = self.model.sheets[self.sheet.currentData()]
            text += (
                "\n\n"
                + self.text("当前页签原表标题：", "Source title cells: ")
                + " | ".join(str(v) for v in sheet.get("source_title_cells", []) if str(v).strip())
            )
            text += (
                "\n"
                + self.text("版本标记仅供核对：", "Version markers for review: ")
                + ", ".join(sheet.get("version_flags", []))
            )
            text += "\n" + self.text(
                "总额行候选可能是父项、费用或算法定位结果；请按原表角色确认，不按最大金额自动决定。",
                "A total candidate may be a parent, fee or heuristic locator. Confirm its source role; the largest amount is not automatically authoritative.",
            )
        self.details.setPlainText(text)

    def selection(self):
        return self.model.selection()

    def preview_text(self):
        return self.model.preview_text(self.english)

    def accept(self):
        if self.model and self.model.chosen:
            self.selection()
            super().accept()

    def reject(self):
        if self.worker is not None and self.worker.isRunning():
            self.closing = True
            self.worker.requestInterruption()
            self.status.setText(
                self.text(
                    "正在取消本地读取，未创建导入请求…",
                    "Cancelling local read; no import request created…",
                )
            )
        else:
            super().reject()

    def closeEvent(self, event):
        if self.worker is not None and self.worker.isRunning():
            event.ignore()
            self.reject()
        else:
            super().closeEvent(event)
