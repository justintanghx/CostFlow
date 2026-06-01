"""PyQt contract-ledger browser, editor and import confirmation UI."""

from __future__ import annotations

from typing import Any, Mapping

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from costflow.services.special_modules import (
    ContractImportPreview,
    ContractLedgerRow,
    ContractLedgerService,
)


CONTRACT_FIELDS = [
    ("contract_no", "合同编号", True),
    ("contract_name", "合同名称", True),
    ("vendor", "供应商", True),
    ("vendor_id", "供应商 ID", False),
    ("contract_amount", "合同金额", True),
    ("contract_split_scope_cost_code", "合同拆分 Scope Cost Code", True),
    ("contract_split_amount", "合同拆分金额", True),
    ("signed_date", "签约日期", False),
    ("payment_terms", "付款条件", False),
    ("remark", "备注", False),
    ("contract_plan_no", "合约规划编号", False),
    ("contract_plan_name", "合约规划名称", False),
    ("project_id", "Project ID", False),
    ("project_name", "项目名称", False),
    ("contract_type", "合同类型", False),
    ("contract_status", "合同状态", False),
    ("contract_kind", "主合同/变更合同", False),
    ("attachment_url", "附件链接", False),
]

FORM_FIELD_KEYS = [key for key, _label, _required in CONTRACT_FIELDS if key != "project_name"]

TABLE_HEADERS = [label for _key, label, _required in CONTRACT_FIELDS] + ["版本"]


class ContractLedgerDialog(QDialog):
    """Complete user-facing contract ledger module."""

    def __init__(
        self,
        service: ContractLedgerService,
        *,
        can_edit: bool = True,
        deny_reason: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("contract_ledger_dialog")
        self.setWindowTitle("合同台账（本地）")
        self.resize(1320, 760)
        self.service = service
        self.can_edit = can_edit
        self.deny_reason = deny_reason
        self._fields: dict[str, QLineEdit | QTextEdit] = {}
        self._build_ui()
        self._apply_permissions()
        self.reload_rows()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        intro = QLabel("本地合同台账：手动维护或导入 Excel/CSV，写入 cloud_contract_ledger。")
        intro.setStyleSheet("color:#555;")
        layout.addWidget(intro)

        tabs = QTabWidget(self)
        tabs.setObjectName("contract_ledger_tabs")
        layout.addWidget(tabs, 1)

        edit_tab = QWidget(tabs)
        edit_layout = QVBoxLayout(edit_tab)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for key, label, required in CONTRACT_FIELDS:
            if key == "project_name":
                widget = QLineEdit(edit_tab)
                widget.setReadOnly(True)
                widget.setPlaceholderText("保存后按 Project ID 从项目主数据带出")
            elif key == "remark":
                widget = QTextEdit(edit_tab)
                widget.setFixedHeight(58)
            else:
                widget = QLineEdit(edit_tab)
            widget.setObjectName(f"contract_ledger_field_{key}")
            self._fields[key] = widget
            suffix = " *" if required else ""
            form.addRow(f"{label}{suffix}", widget)
        edit_layout.addLayout(form)

        buttons = QHBoxLayout()
        self.btn_save = QPushButton("保存/更新合同", edit_tab)
        self.btn_save.setObjectName("contract_ledger_save_btn")
        self.btn_clear = QPushButton("清空表单", edit_tab)
        self.btn_import = QPushButton("导入合同台账 Excel/CSV...", edit_tab)
        self.btn_import.setObjectName("contract_ledger_import_btn")
        buttons.addWidget(self.btn_save)
        buttons.addWidget(self.btn_clear)
        buttons.addWidget(self.btn_import)
        buttons.addStretch()
        edit_layout.addLayout(buttons)
        tabs.addTab(edit_tab, "录入 / 导入")

        list_tab = QWidget(tabs)
        list_layout = QVBoxLayout(list_tab)
        self.table = QTableWidget(list_tab)
        self.table.setObjectName("contract_ledger_table")
        self.table.setColumnCount(len(TABLE_HEADERS))
        self.table.setHorizontalHeaderLabels(TABLE_HEADERS)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        list_layout.addWidget(self.table, 1)
        tabs.addTab(list_tab, "合同台账列表")

        close_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        close_buttons.rejected.connect(self.reject)
        layout.addWidget(close_buttons)

        self.btn_save.clicked.connect(self.save_current_row)
        self.btn_clear.clicked.connect(self.clear_form)
        self.btn_import.clicked.connect(self.import_file)
        self.table.cellDoubleClicked.connect(self.populate_form_from_table)

    def _apply_permissions(self) -> None:
        if self.can_edit:
            return
        for widget in self._fields.values():
            widget.setEnabled(False)
        self.btn_save.setEnabled(False)
        self.btn_clear.setEnabled(False)
        self.btn_import.setEnabled(False)
        self.btn_save.setToolTip(self.deny_reason or "当前用户无编辑合同台账权限")
        self.btn_import.setToolTip(self.deny_reason or "当前用户无编辑合同台账权限")

    def reload_rows(self) -> None:
        rows = self.service.list_contracts()
        self.table.setRowCount(len(rows))
        for row_idx, row in enumerate(rows):
            values = [
                row.contract_no,
                row.contract_name,
                row.vendor,
                row.vendor_id,
                row.contract_amount,
                row.contract_split_scope_cost_code,
                row.contract_split_amount,
                row.signed_date,
                row.payment_terms,
                row.remark,
                row.contract_plan_no,
                row.contract_plan_name,
                row.project_id,
                row.project_name,
                row.contract_type,
                row.contract_status,
                row.contract_kind,
                row.attachment_url,
                row.revision,
            ]
            for col_idx, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                if col_idx == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row)
                self.table.setItem(row_idx, col_idx, item)
        self.table.resizeColumnsToContents()

    def populate_form_from_table(self, row: int, _column: int) -> None:
        item = self.table.item(row, 0)
        data = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if data is None:
            return
        values = {
            "contract_no": data.contract_no,
            "contract_name": data.contract_name,
            "vendor": data.vendor,
            "vendor_id": data.vendor_id,
            "contract_amount": data.contract_amount,
            "contract_split_scope_cost_code": data.contract_split_scope_cost_code,
            "contract_split_amount": data.contract_split_amount,
            "signed_date": data.signed_date,
            "payment_terms": data.payment_terms,
            "remark": data.remark,
            "contract_plan_no": data.contract_plan_no,
            "contract_plan_name": data.contract_plan_name,
            "project_id": data.project_id,
            "project_name": data.project_name,
            "contract_type": data.contract_type,
            "contract_status": data.contract_status,
            "contract_kind": data.contract_kind,
            "attachment_url": data.attachment_url,
        }
        for key, value in values.items():
            widget = self._fields[key]
            if isinstance(widget, QTextEdit):
                widget.setPlainText(str(value or ""))
            else:
                widget.setText(str(value or ""))

    def clear_form(self) -> None:
        for widget in self._fields.values():
            if isinstance(widget, QTextEdit):
                widget.clear()
            else:
                widget.clear()

    def save_current_row(self) -> str | None:
        try:
            row = self._row_from_form()
            if not row.contract_no or not row.contract_name:
                raise ValueError("合同编号和合同名称不能为空")
            contract_id = self.service.upsert_contract(row, updated_by="local")
            self.reload_rows()
            QMessageBox.information(self, "合同台账", "合同已保存。")
            return contract_id
        except Exception as exc:
            QMessageBox.warning(self, "合同台账", f"保存失败：\n{exc}")
            return None

    def import_file(self) -> tuple[str, ...]:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入合同台账",
            "",
            "Contract files (*.xlsx *.xls *.csv);;All files (*.*)",
        )
        if not path:
            return ()
        try:
            data = _read_import_data(path)
            import_dialog = ContractLedgerImportDialog(data, self.service, parent=self)
            if import_dialog.exec() != QDialog.DialogCode.Accepted:
                return ()
            ids = self.service.commit_preview(
                import_dialog.preview,
                imported_by="local",
                duplicate_policy=import_dialog.duplicate_policy,
            )
            self.reload_rows()
            QMessageBox.information(self, "合同台账导入", f"已导入/更新 {len(ids)} 条合同。")
            return ids
        except Exception as exc:
            QMessageBox.warning(self, "合同台账导入", f"导入失败：\n{exc}")
            return ()

    def _row_from_form(self) -> ContractLedgerRow:
        values = {key: _widget_text(self._fields[key]) for key in FORM_FIELD_KEYS}
        return ContractLedgerRow(
            contract_no=values["contract_no"].strip(),
            contract_name=values["contract_name"].strip(),
            vendor=values["vendor"].strip(),
            vendor_id=values["vendor_id"].strip(),
            contract_amount=_to_float(values["contract_amount"]),
            contract_split_scope_cost_code=values["contract_split_scope_cost_code"].strip(),
            contract_split_amount=_to_float(values["contract_split_amount"]),
            signed_date=values["signed_date"].strip(),
            payment_terms=values["payment_terms"].strip(),
            remark=values["remark"].strip(),
            contract_plan_no=values["contract_plan_no"].strip(),
            contract_plan_name=values["contract_plan_name"].strip(),
            project_id=values["project_id"].strip(),
            contract_type=values["contract_type"].strip(),
            contract_status=(values["contract_status"].strip() or "draft"),
            contract_kind=values["contract_kind"].strip(),
            attachment_url=values["attachment_url"].strip(),
        )


class ContractLedgerImportDialog(QDialog):
    """User confirmation for contract-ledger Excel/CSV imports."""

    def __init__(
        self,
        data: Any,
        service: ContractLedgerService,
        *,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("contract_ledger_import_dialog")
        self.setWindowTitle("确认合同台账导入")
        self.resize(1180, 720)
        self.data = data
        self.service = service
        self.source_columns = _source_columns(data)
        self._combos: dict[str, QComboBox] = {}
        self.preview: ContractImportPreview = self.service.preview_rows(data)
        self.duplicate_policy = "update"
        self._build_ui()
        self._apply_auto_matches()
        self.refresh_preview()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("请确认列匹配、项目/供应商匹配和重复合同处理后再导入。"))

        body = QHBoxLayout()
        form = QFormLayout()
        for key, label, required in CONTRACT_FIELDS:
            if key == "project_name":
                continue
            combo = QComboBox(self)
            combo.addItem("(不导入)", "")
            for column in self.source_columns:
                combo.addItem(column, column)
            combo.currentIndexChanged.connect(self.refresh_preview)
            combo.setObjectName(f"contract_import_match_{key}")
            self._combos[key] = combo
            star = " *" if required else ""
            form.addRow(f"{label}{star}", combo)
        left = QWidget(self)
        left.setLayout(form)
        body.addWidget(left, 0)

        right = QVBoxLayout()
        self.message = QTextEdit(self)
        self.message.setReadOnly(True)
        self.message.setFixedHeight(110)
        self.message.setObjectName("contract_import_messages")
        right.addWidget(self.message)

        self.preview_table = QTableWidget(self)
        self.preview_table.setObjectName("contract_import_preview_table")
        self.preview_table.setColumnCount(8)
        self.preview_table.setHorizontalHeaderLabels(
            ["合同编号", "合同名称", "供应商", "合同金额", "Scope Cost Code", "拆分金额", "Project ID", "状态"]
        )
        right.addWidget(self.preview_table, 1)
        body.addLayout(right, 1)
        layout.addLayout(body, 1)

        options = QHBoxLayout()
        self.chk_project_vendor = QCheckBox("我已确认项目和供应商匹配", self)
        self.chk_project_vendor.setObjectName("contract_import_confirm_project_vendor")
        self.chk_cost_code = QCheckBox("我已确认非标准 Cost Code 可按 scope_cost_code 导入", self)
        self.chk_cost_code.setObjectName("contract_import_confirm_cost_code")
        self.duplicate_combo = QComboBox(self)
        self.duplicate_combo.setObjectName("contract_import_duplicate_policy")
        self.duplicate_combo.addItem("重复合同编号：更新现有合同", "update")
        self.duplicate_combo.addItem("重复合同编号：跳过导入", "skip")
        self.duplicate_combo.currentIndexChanged.connect(self._set_duplicate_policy)
        options.addWidget(self.chk_project_vendor)
        options.addWidget(self.chk_cost_code)
        options.addWidget(self.duplicate_combo)
        options.addStretch()
        layout.addLayout(options)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _apply_auto_matches(self) -> None:
        auto = self.service.preview_rows(self.data).column_matches
        for key, combo in self._combos.items():
            source = auto.get(key, "")
            idx = combo.findData(source)
            if idx >= 0:
                combo.setCurrentIndex(idx)

    def _set_duplicate_policy(self) -> None:
        self.duplicate_policy = str(self.duplicate_combo.currentData() or "update")

    def column_matches(self) -> dict[str, str]:
        return {key: str(combo.currentData() or "") for key, combo in self._combos.items() if combo.currentData()}

    def refresh_preview(self) -> None:
        self.preview = self.service.preview_rows(self.data, self.column_matches())
        duplicates = self.service.duplicate_contract_nos(self.preview.rows)
        notes = []
        if self.preview.errors:
            notes.extend(f"错误：{msg}" for msg in self.preview.errors)
        if self.preview.warnings:
            notes.extend(f"警告：{msg}" for msg in self.preview.warnings)
        if duplicates:
            notes.append("重复合同编号：" + ", ".join(duplicates))
        if not notes:
            notes.append(f"可导入 {len(self.preview.rows)} 行。")
        self.message.setPlainText("\n".join(notes))
        self.chk_cost_code.setEnabled(bool(self.preview.warnings))
        if not self.preview.warnings:
            self.chk_cost_code.setChecked(True)
        self._populate_preview_table()

    def _populate_preview_table(self) -> None:
        rows = self.preview.rows
        self.preview_table.setRowCount(len(rows))
        for row_idx, row in enumerate(rows):
            values = [
                row.contract_no,
                row.contract_name,
                row.vendor,
                row.contract_amount,
                row.contract_split_scope_cost_code,
                row.contract_split_amount,
                row.project_id,
                row.contract_status,
            ]
            for col_idx, value in enumerate(values):
                self.preview_table.setItem(row_idx, col_idx, QTableWidgetItem(str(value or "")))
        self.preview_table.resizeColumnsToContents()

    def _accept_if_valid(self) -> None:
        if not self.preview.can_import:
            QMessageBox.warning(self, "合同台账导入", "列匹配仍有错误，不能导入。")
            return
        if not self.chk_project_vendor.isChecked():
            QMessageBox.warning(self, "合同台账导入", "请先确认项目和供应商匹配。")
            return
        if self.preview.warnings and not self.chk_cost_code.isChecked():
            QMessageBox.warning(self, "合同台账导入", "请确认 Cost Code 口径后再导入。")
            return
        self._set_duplicate_policy()
        self.accept()


def _read_import_data(path: str) -> Any:
    import pandas as pd

    return pd.read_csv(path) if path.lower().endswith(".csv") else pd.read_excel(path)


def _source_columns(data: Any) -> list[str]:
    if hasattr(data, "columns"):
        return [str(column) for column in data.columns]
    if isinstance(data, list) and data:
        return [str(key) for key in data[0]]
    return []


def _widget_text(widget: QLineEdit | QTextEdit) -> str:
    if isinstance(widget, QTextEdit):
        return widget.toPlainText()
    return widget.text()


def _to_float(value: Any) -> float:
    try:
        return float(str(value or "0").replace(",", "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0
