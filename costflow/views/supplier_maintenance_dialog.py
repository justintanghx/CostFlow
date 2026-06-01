"""Complete PyQt supplier-maintenance workbench."""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.special_modules import (
    SupplierMappingRow,
    SupplierMappingService,
    SupplierUnmappedPayeeRow,
    SupplierVendorRow,
)


VENDOR_COLUMNS = (
    ("vendor_id", "Vendor ID"),
    ("vendor_name", "Vendor Name"),
    ("mapped_payee_count", "Raw Payee 数"),
    ("flow_count", "流程数"),
    ("split_amount_total", "拆分金额合计"),
)

MAPPING_COLUMNS = (
    ("raw_payee_name", "Raw Lark/Ramp Payee"),
    ("vendor_id", "Vendor ID"),
    ("vendor_name", "Vendor Name"),
    ("mapping_state", "状态"),
    ("mapping_method", "方法"),
    ("confidence", "置信度"),
    ("flow_count", "流程数"),
    ("split_amount_total", "拆分金额合计"),
    ("updated_at", "最后更新时间"),
    ("updated_by", "最后修改人"),
)

UNMAPPED_COLUMNS = (
    ("raw_payee_name", "未确认 Raw Payee"),
    ("flow_count", "流程数"),
    ("split_amount_total", "拆分金额合计"),
    ("recognized_vendor_id", "系统识别 Vendor ID"),
    ("recognized_vendor_name", "系统识别 Vendor Name"),
    ("recognized_vendor_state", "系统识别状态"),
)


class SupplierMaintenanceDialog(QDialog):
    """User-facing supplier mapping module backed by ``vendor_mapping``."""

    def __init__(
        self,
        service: SupplierMappingService,
        *,
        on_saved: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("supplier_maintenance_dialog")
        self.setWindowTitle("供应商维护")
        self.resize(1320, 760)
        self.service = service
        self._on_saved = on_saved
        self._vendors: tuple[SupplierVendorRow, ...] = ()
        self._mappings: tuple[SupplierMappingRow, ...] = ()
        self._unmapped: tuple[SupplierUnmappedPayeeRow, ...] = ()
        self._build_ui()
        self.reload_data()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        intro = QLabel(
            "维护 Vendor 主数据与 Lark/Ramp 原始 payee 的映射；保存后写入 vendor_mapping，"
            "并更新相关流程行的 recognized_vendor_* 缓存。",
            self,
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#555;")
        layout.addWidget(intro)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        layout.addWidget(splitter, 1)

        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("供应商库名单（Vendor master）", left))
        self.vendor_table = QTableWidget(left)
        self.vendor_table.setObjectName("supplier_maintenance_vendor_table")
        self.vendor_table.setColumnCount(len(VENDOR_COLUMNS))
        self.vendor_table.setHorizontalHeaderLabels([label for _key, label in VENDOR_COLUMNS])
        self.vendor_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.vendor_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        left_layout.addWidget(self.vendor_table, 1)

        right = QWidget(splitter)
        right_layout = QVBoxLayout(right)
        right_layout.addWidget(QLabel("该供应商对应的数据源识别名称", right))
        self.mapping_table = QTableWidget(right)
        self.mapping_table.setObjectName("supplier_maintenance_mapping_table")
        self.mapping_table.setColumnCount(len(MAPPING_COLUMNS))
        self.mapping_table.setHorizontalHeaderLabels([label for _key, label in MAPPING_COLUMNS])
        self.mapping_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.mapping_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        right_layout.addWidget(self.mapping_table, 2)

        right_layout.addWidget(QLabel("未确认 Raw Payee（尚未写 vendor_mapping）", right))
        self.unmapped_table = QTableWidget(right)
        self.unmapped_table.setObjectName("supplier_maintenance_unmapped_table")
        self.unmapped_table.setColumnCount(len(UNMAPPED_COLUMNS))
        self.unmapped_table.setHorizontalHeaderLabels([label for _key, label in UNMAPPED_COLUMNS])
        self.unmapped_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.unmapped_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        right_layout.addWidget(self.unmapped_table, 1)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.raw_payee_edit = QLineEdit(self)
        self.raw_payee_edit.setObjectName("supplier_maintenance_raw_payee_edit")
        self.vendor_id_edit = QLineEdit(self)
        self.vendor_id_edit.setObjectName("supplier_maintenance_vendor_id_edit")
        self.vendor_name_edit = QLineEdit(self)
        self.vendor_name_edit.setObjectName("supplier_maintenance_vendor_name_edit")
        form.addRow("Raw Payee *", self.raw_payee_edit)
        form.addRow("Vendor ID *", self.vendor_id_edit)
        form.addRow("Vendor Name *", self.vendor_name_edit)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        self.btn_save = QPushButton("保存供应商映射", self)
        self.btn_save.setObjectName("supplier_maintenance_save_btn")
        self.btn_refresh = QPushButton("刷新", self)
        self.btn_refresh.setObjectName("supplier_maintenance_refresh_btn")
        self.btn_clear = QPushButton("清空表单", self)
        self.btn_clear.setObjectName("supplier_maintenance_clear_btn")
        self.status_label = QLabel("", self)
        self.status_label.setObjectName("supplier_maintenance_status_label")
        buttons.addWidget(self.btn_save)
        buttons.addWidget(self.btn_refresh)
        buttons.addWidget(self.btn_clear)
        buttons.addWidget(self.status_label, 1)
        layout.addLayout(buttons)

        self.vendor_table.cellClicked.connect(self._select_vendor)
        self.mapping_table.cellDoubleClicked.connect(self._select_mapping)
        self.unmapped_table.cellDoubleClicked.connect(self._select_unmapped)
        self.btn_save.clicked.connect(self.save_mapping)
        self.btn_refresh.clicked.connect(self.reload_data)
        self.btn_clear.clicked.connect(self.clear_form)

    def reload_data(self) -> None:
        self._vendors = self.service.list_vendors()
        self._mappings = self.service.list_mappings()
        self._unmapped = self.service.list_unmapped_payees()
        self._render_vendor_table()
        self._render_mapping_table()
        self._render_unmapped_table()
        self.status_label.setText(
            f"供应商 {len(self._vendors)} 个；映射 {len(self._mappings)} 条；未确认 {len(self._unmapped)} 个。"
        )

    def clear_form(self) -> None:
        self.raw_payee_edit.clear()
        self.vendor_id_edit.clear()
        self.vendor_name_edit.clear()

    def save_mapping(self) -> None:
        raw_payee = self.raw_payee_edit.text().strip()
        vendor_id = self.vendor_id_edit.text().strip()
        vendor_name = self.vendor_name_edit.text().strip()
        try:
            result = self.service.map_payee(
                raw_payee_name=raw_payee,
                vendor_id=vendor_id,
                vendor_name=vendor_name,
                updated_by="local",
            )
        except Exception as e:
            QMessageBox.warning(self, "供应商维护", f"保存失败：\n{e}")
            return
        self.reload_data()
        self._select_vendor_by_id(result.vendor_id)
        self.status_label.setText(
            f"已保存 {result.raw_payee_name} → {result.vendor_id}，更新 {len(result.affected_record_keys)} 行流程。"
        )
        if self._on_saved is not None:
            self._on_saved()

    def _render_vendor_table(self) -> None:
        self.vendor_table.setRowCount(len(self._vendors))
        for row_idx, row in enumerate(self._vendors):
            for col_idx, (key, _label) in enumerate(VENDOR_COLUMNS):
                item = QTableWidgetItem(_display(getattr(row, key)))
                if col_idx == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row)
                self.vendor_table.setItem(row_idx, col_idx, item)
        self.vendor_table.resizeColumnsToContents()

    def _render_mapping_table(self, vendor_id: str = "") -> None:
        mappings = [
            row
            for row in self._mappings
            if not vendor_id or row.vendor_id.casefold() == vendor_id.casefold()
        ]
        self.mapping_table.setRowCount(len(mappings))
        for row_idx, row in enumerate(mappings):
            for col_idx, (key, _label) in enumerate(MAPPING_COLUMNS):
                item = QTableWidgetItem(_display(getattr(row, key)))
                if col_idx == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row)
                self.mapping_table.setItem(row_idx, col_idx, item)
        self.mapping_table.resizeColumnsToContents()

    def _render_unmapped_table(self) -> None:
        self.unmapped_table.setRowCount(len(self._unmapped))
        for row_idx, row in enumerate(self._unmapped):
            for col_idx, (key, _label) in enumerate(UNMAPPED_COLUMNS):
                item = QTableWidgetItem(_display(getattr(row, key)))
                if col_idx == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row)
                self.unmapped_table.setItem(row_idx, col_idx, item)
        self.unmapped_table.resizeColumnsToContents()

    def _select_vendor(self, row: int, _column: int) -> None:
        item = self.vendor_table.item(row, 0)
        vendor = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(vendor, SupplierVendorRow):
            return
        self.vendor_id_edit.setText(vendor.vendor_id)
        self.vendor_name_edit.setText(vendor.vendor_name)
        self._render_mapping_table(vendor.vendor_id)

    def _select_vendor_by_id(self, vendor_id: str) -> None:
        for row_idx in range(self.vendor_table.rowCount()):
            item = self.vendor_table.item(row_idx, 0)
            if item is not None and item.text().casefold() == vendor_id.casefold():
                self.vendor_table.selectRow(row_idx)
                self._select_vendor(row_idx, 0)
                return

    def _select_mapping(self, row: int, _column: int) -> None:
        item = self.mapping_table.item(row, 0)
        mapping = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(mapping, SupplierMappingRow):
            return
        self.raw_payee_edit.setText(mapping.raw_payee_name)
        self.vendor_id_edit.setText(mapping.vendor_id)
        self.vendor_name_edit.setText(mapping.vendor_name)

    def _select_unmapped(self, row: int, _column: int) -> None:
        item = self.unmapped_table.item(row, 0)
        payee = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(payee, SupplierUnmappedPayeeRow):
            return
        self.raw_payee_edit.setText(payee.raw_payee_name)
        if payee.recognized_vendor_id:
            self.vendor_id_edit.setText(payee.recognized_vendor_id)
            self.vendor_name_edit.setText(payee.recognized_vendor_name)


def _display(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)
