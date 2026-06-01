"""PyQt report browser for weekly/monthly CostFlow snapshots."""

from __future__ import annotations

import json
import tempfile
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QMarginsF, Qt
from PyQt6.QtGui import QPageLayout, QPageSize, QPdfWriter
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from costflow.services.reports import (
    REPORT_TYPE_MONTHLY,
    REPORT_TYPE_WEEKLY,
    ReportScope,
    ReportService,
)


class ReportBrowserDialog(QDialog):
    """Browse report time versions, revisions and formatted snapshot sections."""

    def __init__(
        self,
        service: ReportService,
        *,
        scope: ReportScope | None = None,
        generated_by: str = "local",
        parent=None,
    ):
        super().__init__(parent)
        self.service = service
        self.scope = scope or ReportScope()
        self.generated_by = generated_by
        self._active_report_version_id = ""
        self._active_snapshot_id = ""

        title = "成本周报/月报浏览"
        if self.scope.scope_type != "global":
            title = f"{title} - {self.scope.scope_type}: {self.scope.scope_key}"
        self.setWindowTitle(title)
        self.resize(1180, 760)

        root = QVBoxLayout(self)
        root.addWidget(self._build_toolbar())
        root.addWidget(self._build_splitter(), 1)
        self._load_schedule()
        self.refresh_versions()

    def _build_toolbar(self) -> QWidget:
        bar = QWidget(self)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)

        self.report_type_combo = QComboBox(bar)
        self.report_type_combo.setObjectName("report_browser_type_combo")
        self.report_type_combo.addItem("全部类型", "")
        self.report_type_combo.addItem("周报", REPORT_TYPE_WEEKLY)
        self.report_type_combo.addItem("月报", REPORT_TYPE_MONTHLY)
        self.report_type_combo.currentIndexChanged.connect(self.refresh_versions)
        layout.addWidget(QLabel("类型：", bar))
        layout.addWidget(self.report_type_combo)

        self.period_edit = QLineEdit(_default_weekly_period(), bar)
        self.period_edit.setObjectName("report_browser_period_edit")
        self.period_edit.setPlaceholderText("周报 2026-W23 / 月报 2026-06")
        layout.addWidget(QLabel("期间：", bar))
        layout.addWidget(self.period_edit)

        self.btn_generate_weekly = QPushButton("生成周报", bar)
        self.btn_generate_weekly.setObjectName("report_browser_generate_weekly_btn")
        self.btn_generate_weekly.clicked.connect(lambda: self.generate_report(REPORT_TYPE_WEEKLY))
        layout.addWidget(self.btn_generate_weekly)

        self.btn_generate_monthly = QPushButton("生成月报", bar)
        self.btn_generate_monthly.setObjectName("report_browser_generate_monthly_btn")
        self.btn_generate_monthly.clicked.connect(lambda: self.generate_report(REPORT_TYPE_MONTHLY))
        layout.addWidget(self.btn_generate_monthly)

        self.btn_refresh = QPushButton("刷新", bar)
        self.btn_refresh.setObjectName("report_browser_refresh_btn")
        self.btn_refresh.clicked.connect(self.refresh_versions)
        layout.addWidget(self.btn_refresh)

        self.btn_export_word = QPushButton("导出 Word", bar)
        self.btn_export_word.setObjectName("report_browser_export_word_btn")
        self.btn_export_word.clicked.connect(self.export_word)
        layout.addWidget(self.btn_export_word)

        self.btn_export_pdf = QPushButton("导出 PDF", bar)
        self.btn_export_pdf.setObjectName("report_browser_export_pdf_btn")
        self.btn_export_pdf.clicked.connect(self.export_pdf)
        layout.addWidget(self.btn_export_pdf)

        layout.addStretch(1)
        return bar

    def _build_splitter(self) -> QSplitter:
        splitter = QSplitter(Qt.Orientation.Vertical, self)
        top = QSplitter(Qt.Orientation.Horizontal, splitter)

        self.version_table = QTableWidget(top)
        self.version_table.setObjectName("report_browser_version_table")
        self.version_table.setColumnCount(8)
        self.version_table.setHorizontalHeaderLabels(
            ["类型", "作用域", "作用域值", "期间", "修订数", "最新修订", "生成时间", "生成人"]
        )
        self.version_table.setAlternatingRowColors(True)
        self.version_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.version_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.version_table.itemSelectionChanged.connect(self._on_version_selected)
        self.version_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        top.addWidget(self.version_table)

        self.revision_table = QTableWidget(top)
        self.revision_table.setObjectName("report_browser_revision_table")
        self.revision_table.setColumnCount(5)
        self.revision_table.setHorizontalHeaderLabels(["修订", "生成时间", "生成人", "Revision ID", "Snapshot ID"])
        self.revision_table.setAlternatingRowColors(True)
        self.revision_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.revision_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.revision_table.itemSelectionChanged.connect(self._on_revision_selected)
        self.revision_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        top.addWidget(self.revision_table)
        top.setSizes([700, 480])
        splitter.addWidget(top)

        bottom = QTabWidget(splitter)
        bottom.setObjectName("report_browser_snapshot_tabs")
        self.final_report_editor = QTextEdit(bottom)
        self.final_report_editor.setObjectName("report_browser_final_editor")
        self.final_report_editor.setAcceptRichText(True)
        self.final_report_editor.setPlaceholderText("选择报表修订后，这里会显示可编辑的最终报表成稿。")
        bottom.addTab(self.final_report_editor, "可编辑成稿")
        self.summary_table = self._table_tab(bottom, "首页摘要", "report_browser_summary_table")
        self.project_table = self._table_tab(bottom, "项目明细", "report_browser_project_table")
        self.change_table = self._table_tab(bottom, "本期变化", "report_browser_change_table")
        self.risk_table = self._table_tab(bottom, "风险异常", "report_browser_risk_table")
        self.source_table = self._table_tab(bottom, "数据来源", "report_browser_source_table")

        schedule_tab = self._build_schedule_tab(bottom)
        bottom.addTab(schedule_tab, "自动生成规则")

        self.raw_json_text = QTextEdit(bottom)
        self.raw_json_text.setObjectName("report_browser_raw_json_text")
        self.raw_json_text.setReadOnly(True)
        bottom.addTab(self.raw_json_text, "原始 JSON")
        splitter.addWidget(bottom)
        splitter.setSizes([330, 430])
        return splitter

    def _build_schedule_tab(self, parent: QWidget) -> QWidget:
        tab = QWidget(parent)
        form = QFormLayout(tab)
        self.schedule_enabled = QCheckBox("启用自动生成", tab)
        self.schedule_enabled.setObjectName("report_browser_schedule_enabled")
        form.addRow("状态", self.schedule_enabled)

        self.schedule_report_type = QComboBox(tab)
        self.schedule_report_type.setObjectName("report_browser_schedule_type_combo")
        self.schedule_report_type.addItem("周报", REPORT_TYPE_WEEKLY)
        self.schedule_report_type.addItem("月报", REPORT_TYPE_MONTHLY)
        self.schedule_report_type.currentIndexChanged.connect(self._load_schedule)
        form.addRow("报表类型", self.schedule_report_type)

        self.schedule_frequency = QComboBox(tab)
        self.schedule_frequency.setObjectName("report_browser_schedule_frequency_combo")
        self.schedule_frequency.addItems(["weekly", "monthly"])
        form.addRow("频率", self.schedule_frequency)

        self.schedule_time = QLineEdit("09:00", tab)
        self.schedule_time.setObjectName("report_browser_schedule_time_edit")
        form.addRow("生成时间", self.schedule_time)

        self.btn_save_schedule = QPushButton("保存自动生成规则", tab)
        self.btn_save_schedule.setObjectName("report_browser_save_schedule_btn")
        self.btn_save_schedule.clicked.connect(self.save_schedule)
        form.addRow("", self.btn_save_schedule)
        return tab

    def _table_tab(self, tabs: QTabWidget, label: str, object_name: str) -> QTableWidget:
        table = QTableWidget(tabs)
        table.setObjectName(object_name)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        tabs.addTab(table, label)
        return table

    def refresh_versions(self) -> None:
        report_type = str(self.report_type_combo.currentData() or "")
        versions = self.service.list_report_versions(report_type=report_type, scope=self.scope)
        self.version_table.setRowCount(len(versions))
        for row_idx, version in enumerate(versions):
            values = [
                version.report_type,
                version.scope_type,
                version.scope_key,
                version.period_key,
                version.revision_count,
                version.latest_revision_label,
                version.latest_created_at,
                version.generated_by,
            ]
            for col_idx, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                item.setData(Qt.ItemDataRole.UserRole, version.report_version_id)
                self.version_table.setItem(row_idx, col_idx, item)
        if versions:
            self.version_table.selectRow(0)
        else:
            self.revision_table.setRowCount(0)
            self._render_sections({})

    def generate_report(self, report_type: str) -> None:
        period_key = self.period_edit.text().strip() or _default_period(report_type)
        try:
            self.service.generate_report(
                report_type=report_type,
                period_key=period_key,
                scope=self.scope,
                generated_by=self.generated_by,
            )
        except Exception as exc:
            QMessageBox.warning(self, "报表生成", f"生成报表失败：\n{exc}")
            return
        self.report_type_combo.setCurrentIndex(
            1 if report_type == REPORT_TYPE_WEEKLY else 2
        )
        self.refresh_versions()

    def save_schedule(self) -> None:
        report_type = str(self.schedule_report_type.currentData() or REPORT_TYPE_WEEKLY)
        try:
            self.service.configure_schedule(
                report_type=report_type,
                scope=self.scope,
                enabled=self.schedule_enabled.isChecked(),
                frequency=self.schedule_frequency.currentText(),
                run_time=self.schedule_time.text().strip() or "09:00",
                updated_by=self.generated_by,
            )
        except Exception as exc:
            QMessageBox.warning(self, "自动生成规则", f"保存失败：\n{exc}")
            return
        QMessageBox.information(self, "自动生成规则", "已保存自动生成规则。")

    def export_word(self, path: str = "") -> str:
        target = path or self._ask_export_path("Word 文档 (*.doc)", ".doc")
        if not target:
            return ""
        Path(target).write_text(self._editable_report_html(), encoding="utf-8")
        if not path:
            QMessageBox.information(self, "导出 Word", f"已导出：\n{target}")
        return target

    def export_pdf(self, path: str = "") -> str:
        target = path or self._ask_export_path("PDF 文件 (*.pdf)", ".pdf")
        if not target:
            return ""
        writer = QPdfWriter(target)
        writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        writer.setPageMargins(QMarginsF(12, 12, 12, 12), QPageLayout.Unit.Millimeter)
        document = self.final_report_editor.document().clone()
        document.print(writer)
        if not path:
            QMessageBox.information(self, "导出 PDF", f"已导出：\n{target}")
        return target

    def _ask_export_path(self, file_filter: str, suffix: str) -> str:
        default_name = self._default_export_name(suffix)
        path, _ = QFileDialog.getSaveFileName(self, "导出报表", default_name, file_filter)
        if not path:
            return ""
        if not Path(path).suffix:
            path = f"{path}{suffix}"
        return path

    def _default_export_name(self, suffix: str) -> str:
        base = f"costflow_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        try:
            first_row = self.version_table.currentRow()
            if first_row >= 0:
                report_type = self.version_table.item(first_row, 0).text()
                period_key = self.version_table.item(first_row, 3).text()
                base = f"costflow_{report_type}_{period_key}"
        except Exception:
            pass
        return str(Path(tempfile.gettempdir()) / f"{base}{suffix}")

    def _load_schedule(self) -> None:
        report_type = str(self.schedule_report_type.currentData() or REPORT_TYPE_WEEKLY)
        config = self.service.schedule_config(report_type=report_type, scope=self.scope)
        self.schedule_enabled.setChecked(bool(config.get("enabled")))
        frequency = str(config.get("frequency") or "weekly")
        index = self.schedule_frequency.findText(frequency)
        self.schedule_frequency.setCurrentIndex(max(index, 0))
        self.schedule_time.setText(str(config.get("run_time") or "09:00"))

    def _on_version_selected(self) -> None:
        row_idx = self.version_table.currentRow()
        if row_idx < 0:
            return
        item = self.version_table.item(row_idx, 0)
        report_version_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        if not report_version_id or report_version_id == self._active_report_version_id:
            return
        self._active_report_version_id = report_version_id
        revisions = self.service.list_report_revisions(report_version_id)
        self.revision_table.setRowCount(len(revisions))
        for rev_idx, revision in enumerate(revisions):
            values = [
                revision.revision_label,
                revision.created_at,
                revision.created_by,
                revision.revision_id,
                revision.snapshot_id,
            ]
            for col_idx, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                item.setData(Qt.ItemDataRole.UserRole, revision.snapshot_id)
                self.revision_table.setItem(rev_idx, col_idx, item)
        if revisions:
            self.revision_table.selectRow(len(revisions) - 1)
        else:
            self._render_sections({})

    def _on_revision_selected(self) -> None:
        row_idx = self.revision_table.currentRow()
        if row_idx < 0:
            return
        item = self.revision_table.item(row_idx, 0)
        snapshot_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
        if not snapshot_id or snapshot_id == self._active_snapshot_id:
            return
        self._active_snapshot_id = snapshot_id
        self._render_sections(self.service.snapshot_sections(snapshot_id))

    def _render_sections(self, sections: dict | Any) -> None:
        sections = sections or {}
        _fill_mapping_table(self.summary_table, sections.get("summary", []))
        _fill_mapping_table(self.project_table, sections.get("project_details", []))
        _fill_mapping_table(self.change_table, sections.get("period_changes", []))
        _fill_mapping_table(self.risk_table, sections.get("risk_exceptions", []))
        _fill_mapping_table(self.source_table, sections.get("data_sources", []))
        self.final_report_editor.setHtml(_final_report_html(sections))
        raw_json = sections.get("raw_json", {})
        self.raw_json_text.setPlainText(json.dumps(raw_json, ensure_ascii=False, indent=2))

    def _editable_report_html(self) -> str:
        html = self.final_report_editor.toHtml()
        return (
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
            "<style>body{font-family:Arial,'Microsoft YaHei',sans-serif;}"
            "table{border-collapse:collapse;width:100%;margin:8px 0 18px 0;}"
            "th,td{border:1px solid #999;padding:4px 6px;font-size:10pt;}"
            "th{background:#eef3f8;} h1,h2{color:#1f2937;}</style>"
            "</head><body>"
            f"{html}"
            "</body></html>"
        )


def _fill_mapping_table(table: QTableWidget, rows: list[dict[str, Any]]) -> None:
    keys: list[str] = []
    for row in rows:
        for key in row:
            if key not in keys:
                keys.append(key)
    table.clear()
    table.setColumnCount(len(keys))
    table.setHorizontalHeaderLabels(keys)
    table.setRowCount(len(rows))
    for row_idx, row in enumerate(rows):
        for col_idx, key in enumerate(keys):
            table.setItem(row_idx, col_idx, QTableWidgetItem(str(row.get(key, ""))))
    table.resizeColumnsToContents()


def _final_report_html(sections: dict[str, Any]) -> str:
    raw_json = sections.get("raw_json", {}) or {}
    metadata = raw_json.get("metadata", {})
    scope = raw_json.get("scope", {})
    title = "CostFlow 成本周报/月报"
    report_type = metadata.get("report_type", "")
    if report_type == REPORT_TYPE_WEEKLY:
        title = "CostFlow 成本周报"
    elif report_type == REPORT_TYPE_MONTHLY:
        title = "CostFlow 成本月报"
    parts = [
        "<html><body>",
        f"<h1>{escape(title)}</h1>",
        "<p>"
        f"期间：{escape(str(metadata.get('period_key', '')))}<br>"
        f"作用域：{escape(str(scope.get('scope_type', '')))} "
        f"{escape(str(scope.get('scope_key', '')))}<br>"
        f"生成时间：{escape(str(metadata.get('generated_at', '')))}<br>"
        f"生成人：{escape(str(metadata.get('generated_by', '')))}"
        "</p>",
        _html_table("首页摘要", sections.get("summary", [])),
        _html_table("项目明细", sections.get("project_details", [])),
        _html_table("本期变化", sections.get("period_changes", [])),
        _html_table("风险和异常", sections.get("risk_exceptions", [])),
        _html_table("数据来源", sections.get("data_sources", [])),
        "</body></html>",
    ]
    return "".join(parts)


def _html_table(title: str, rows: list[dict[str, Any]]) -> str:
    if not rows:
        return f"<h2>{escape(title)}</h2><p>无记录</p>"
    keys: list[str] = []
    for row in rows:
        for key in row:
            if key not in keys:
                keys.append(key)
    header = "".join(f"<th>{escape(str(key))}</th>" for key in keys)
    body_rows = []
    for row in rows:
        cells = "".join(f"<td>{escape(str(row.get(key, '')))}</td>" for key in keys)
        body_rows.append(f"<tr>{cells}</tr>")
    return (
        f"<h2>{escape(title)}</h2>"
        "<table cellspacing=\"0\" cellpadding=\"4\" border=\"1\">"
        f"<thead><tr>{header}</tr></thead><tbody>{''.join(body_rows)}</tbody></table>"
    )


def _default_weekly_period() -> str:
    year, week, _ = datetime.now().isocalendar()
    return f"{year}-W{week:02d}"


def _default_period(report_type: str) -> str:
    if report_type == REPORT_TYPE_MONTHLY:
        return datetime.now().strftime("%Y-%m")
    return _default_weekly_period()
