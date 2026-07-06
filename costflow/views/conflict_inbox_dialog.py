"""同步冲突收件箱 (硬化 B4 ·「提醒被覆盖者」).

# 大白话
两个人改了同一处时, 当前显示以云端版本为准; 本机输掉的修改不会静默丢失, 会作为草稿进入
这个窗口。用户可以确认采用云端, 也可以在有编辑权限时显式「用我的覆盖云端」生成一次新写入。

数据来自本地 ``conflict_log`` 表(车道 A cell_state + 车道 B 镜像表的冲突都汇总到这里), 纯本地
读写、不需要联网。``resolved_by`` 是当前登录用户名(谁点的已处理)。
"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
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

from ..db import ConflictLogDAO
from ..services.i18n import label, t
from ..services.ports import ConflictEntry
from ..services.repository_adapters import SQLiteConflictMutationAdapter
from ..services.use_cases import ConflictResolutionUseCase


def _fmt_time(ts) -> str:
    # bug D3: 统一北京时间口径(不随本机时区), 见 services.time_format。
    from costflow.services.time_format import beijing_str

    return beijing_str(ts) if ts not in (None, "") else ""


_TYPE_LABELS = {
    "cell_state": ("单元格", "dlg.conflict.entity.cell_state"),
    "project_profile": ("项目信息", "dlg.conflict.entity.project_profile"),
    "project_cost_override": ("项目成本覆盖", "dlg.conflict.entity.project_cost_override"),
    "project_master": ("项目主数据", "dlg.conflict.entity.project_master"),
    "vendor_master": ("供应商主数据", "dlg.conflict.entity.vendor_master"),
    "cost_code_dict": ("科目释义", "dlg.conflict.entity.cost_code_dict"),
    "contract_ledger": ("合同台账", "dlg.conflict.entity.contract_ledger"),
    "contract_ledger_line": ("合同明细", "dlg.conflict.entity.contract_ledger_line"),
    "worker_master": ("工人名单", "dlg.conflict.entity.worker_master"),
    "custom_cell_value": ("自定义列", "dlg.conflict.entity.custom_cell_value"),
    "flow_transaction": ("流程·重导", "dlg.conflict.entity.flow_transaction"),
    "source_batch": ("源流水·整批", "dlg.conflict.entity.source_batch"),
    "source_row": ("源流水", "dlg.conflict.entity.source_row"),
    "split_row": ("拆分行", "dlg.conflict.entity.split_row"),
    "cost_code_override": ("成本科目覆盖", "dlg.conflict.entity.cost_code_override"),
    "rescue_request": ("本地数据救援", "dlg.conflict.entity.rescue_request"),
}

_FIELD_LABELS = {
    "cost_owner": ("成本负责人", "dlg.conflict.field.cost_owner"),
    "project_manager": ("项目经理", "dlg.conflict.field.project_manager"),
    "cost_code": ("Cost Code", "dlg.conflict.field.cost_code"),
    "recognized_cost_code": ("识别 Cost Code", "dlg.conflict.field.recognized_cost_code"),
    "recognized_project_id": ("项目编号", "dlg.conflict.field.recognized_project_id"),
    "recognized_project_name": ("识别项目", "dlg.conflict.field.recognized_project_name"),
    "project_name": ("项目", "dlg.conflict.field.project_name"),
    "split_amount": ("拆分金额", "dlg.conflict.field.split_amount"),
    "split_basis": ("拆分说明", "dlg.conflict.field.split_basis"),
    "status": ("流程状态", "dlg.conflict.field.status"),
    "sw_cost_code": ("成本码", "dlg.conflict.field.sw_cost_code"),
    "desc_cost_code": ("成本码(描述)", "dlg.conflict.field.desc_cost_code"),
    "sw_project_addr": ("项目地址", "dlg.conflict.field.sw_project_addr"),
    "desc_project_addr": ("项目地址(描述)", "dlg.conflict.field.desc_project_addr"),
    "amount": ("金额", "dlg.conflict.field.amount"),
    "unincurred": ("待发生", "dlg.conflict.field.unincurred"),
    "incurred": ("已发生", "dlg.conflict.field.incurred"),
    "note": ("备注", "dlg.conflict.field.note"),
    "payload": ("数据内容", "dlg.conflict.field.payload"),
    "value": ("单元格值", "dlg.conflict.field.value"),
}

_SOURCE_LABELS = {
    "speed_lark": "Speed Lark",
    "payment_lark": "Payment Lark",
    "ramp": "Ramp",
}

_KNOWN_NOTE_KEYS = {
    "本地保留了你的修改; 云端有一条更新的修改未被采用。": "dlg.conflict.note.local_kept_cloud_newer"
}


def _short(value: object, limit: int = 160) -> str:
    text = str(value or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _payload(row: dict) -> dict:
    obj = row.get("payload") or {}
    return obj if isinstance(obj, dict) else {}


def _payload_row(payload: dict, *names: str) -> dict:
    for name in names:
        obj = payload.get(name)
        if isinstance(obj, dict):
            return obj
    return {}


def _first(row: dict, *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _field_label(key: object) -> str:
    text = str(key or "")
    mapped = _FIELD_LABELS.get(text)
    if mapped:
        default, trans_key = mapped
        return t(trans_key, default)
    return text


def _type_label(key: object) -> str:
    text = str(key or "")
    mapped = _TYPE_LABELS.get(text)
    if mapped:
        default, trans_key = mapped
        return t(trans_key, default)
    return text


def _source_label(key: object) -> str:
    text = str(key or "")
    return _SOURCE_LABELS.get(text, text)


def _translate_note(text: str) -> str:
    key = _KNOWN_NOTE_KEYS.get(text)
    if key:
        return t(key, text)
    return label(text)


def _row_summary(row: dict) -> str:
    if not row:
        return ""
    parts: list[str] = []
    project = _first(row, "recognized_project_name", "project_name", "project_id")
    code = _first(row, "recognized_cost_code", "cost_code")
    amount = _first(row, "split_amount", "amount", "value")
    basis = _first(row, "split_basis", "reason", "description", "flow_detail")
    payee = _first(row, "payee", "vendor_name", "matched_vendor_name")
    request_no = _first(row, "request_no", "record_key")
    if project:
        parts.append(t("dlg.conflict.summary.project").format(value=project))
    if code:
        parts.append(t("dlg.conflict.summary.cost_code").format(value=code))
    if amount:
        parts.append(t("dlg.conflict.summary.amount").format(value=amount))
    if payee:
        parts.append(t("dlg.conflict.summary.payee").format(value=payee))
    if request_no:
        parts.append(t("dlg.conflict.summary.request_no").format(value=request_no))
    if basis:
        parts.append(t("dlg.conflict.summary.basis").format(value=_short(basis, 80)))
    return "；".join(parts) or _short(row)


def _conflict_note(payload: dict) -> str:
    """冲突「说明」列文案。R2 重导冲突按事实/解释列分两种语气; 其余回退 payload.note。"""
    kind = str(payload.get("reimport_kind") or "")
    if kind == "fact":
        return t("dlg.conflict.note.fact")
    if kind == "interp":
        return t("dlg.conflict.note.interp")
    return _translate_note(str(payload.get("note") or ""))


def _reimport_local_value(payload: dict) -> str:
    kind = str(payload.get("reimport_kind") or "")
    if kind == "fact":
        return t("dlg.conflict.reimport.local.fact")
    if kind == "interp":
        return t("dlg.conflict.reimport.local.interp")
    return ""


def _reimport_remote_value(payload: dict) -> str:
    changed = payload.get("changed") or {}
    if not isinstance(changed, dict):
        return ""
    parts: list[str] = []
    for field, values in changed.items():
        if not isinstance(values, dict):
            continue
        old = values.get("old")
        new = values.get("new")
        parts.append(
            t("dlg.conflict.reimport.remote.change").format(
                field=_field_label(field),
                old="" if old is None else old,
                new="" if new is None else new,
            )
        )
    return "; ".join(parts)


class ConflictInboxDialog(QDialog):
    """列出未处理的同步冲突, 可逐条 / 一键标记已处理。

    R3(重导冲突复核): 对**重导冲突**(payload 带 ``reimport_kind``)额外给两个动作 ——
    「采用源值」(清除本地手改让重导源值生效) / 「保持我的」(仅确认不写)。owner D6·最安全:
    只对重导冲突开放写回, 且只清单格覆盖、绝不碰手改拆分行。采用源值后发 ``changed_applied`` 信号让主窗刷新。
    """

    #: 「采用源值」清掉了本地覆盖、数据变了 → 主窗连此信号 recalc/刷新视图。
    changed_applied = pyqtSignal()

    def __init__(
        self,
        db,
        *,
        resolved_by: str = "local",
        can_force_local: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self._db = db
        self._dao = ConflictLogDAO(db)
        self._resolved_by = resolved_by or "local"
        self._can_force_local = bool(can_force_local)
        self._rows: list[dict] = []
        self.setMinimumSize(820, 440)
        self._build_ui()
        self._apply_texts()
        self.refresh()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        self._hint = QLabel(self)
        self._hint.setStyleSheet("color:#5f6368;")
        self._hint.setWordWrap(True)
        outer.addWidget(self._hint)

        bar = QHBoxLayout()
        self.btn_resolve = QPushButton(self)
        self.btn_resolve.clicked.connect(self._on_resolve_selected)
        bar.addWidget(self.btn_resolve)
        self.btn_resolve_all = QPushButton(self)
        self.btn_resolve_all.clicked.connect(self._on_resolve_all)
        bar.addWidget(self.btn_resolve_all)
        self.btn_adopt_cloud = QPushButton(self)
        self.btn_adopt_cloud.clicked.connect(self._on_adopt_cloud)
        bar.addWidget(self.btn_adopt_cloud)
        self.btn_force_local = QPushButton(self)
        self.btn_force_local.clicked.connect(self._on_force_local)
        bar.addWidget(self.btn_force_local)
        self.btn_copy_local = QPushButton(self)
        self.btn_copy_local.clicked.connect(self._on_copy_local)
        bar.addWidget(self.btn_copy_local)
        # R3: 重导冲突专用两键(仅对选中的重导冲突生效, 详见 _on_adopt_source / _on_keep_local)。
        self.btn_adopt = QPushButton(self)
        self.btn_adopt.clicked.connect(self._on_adopt_source)
        bar.addWidget(self.btn_adopt)
        self.btn_keep = QPushButton(self)
        self.btn_keep.clicked.connect(self._on_keep_local)
        bar.addWidget(self.btn_keep)
        bar.addStretch(1)
        self.btn_refresh = QPushButton(self)
        self.btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(self.btn_refresh)
        outer.addLayout(bar)

        self.table = QTableWidget(0, 5, self)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(True)
        outer.addWidget(self.table)

        self.lbl_status = QLabel("", self)
        self.lbl_status.setStyleSheet("color:#5f6368;")
        outer.addWidget(self.lbl_status)

    def _apply_texts(self) -> None:
        self.setWindowTitle(t("dlg.conflict.title"))
        self._hint.setText(t("dlg.conflict.intro"))
        self.btn_resolve.setText(t("dlg.conflict.resolve"))
        self.btn_resolve_all.setText(t("dlg.conflict.resolve_all"))
        self.btn_adopt_cloud.setText(t("dlg.conflict.adopt_cloud"))
        self.btn_adopt_cloud.setToolTip(t("dlg.conflict.adopt_cloud_tip"))
        self.btn_force_local.setText(t("dlg.conflict.force_local"))
        self.btn_force_local.setToolTip(
            t("dlg.conflict.force_local_no_permission_tip")
            if not self._can_force_local
            else t("dlg.conflict.force_local_tip")
        )
        self.btn_copy_local.setText(t("dlg.conflict.copy_local"))
        self.btn_adopt.setText(t("dlg.conflict.adopt_source"))
        self.btn_adopt.setToolTip(t("dlg.conflict.adopt_source_tip"))
        self.btn_keep.setText(t("dlg.conflict.keep_local"))
        self.btn_keep.setToolTip(t("dlg.conflict.keep_local_tip"))
        self.btn_refresh.setText(t("dlg.conflict.refresh"))
        self.table.setHorizontalHeaderLabels(
            [
                t("dlg.conflict.col.time"),
                t("dlg.conflict.col.location"),
                t("dlg.conflict.col.local"),
                t("dlg.conflict.col.remote"),
                t("dlg.conflict.col.note"),
            ]
        )

    def _location(self, row: dict) -> str:
        etype = str(row.get("entity_type") or "")
        label_text = _type_label(etype) or "?"
        key = str(row.get("entity_key") or "")
        field = str(row.get("field_key") or "")
        payload = _payload(row)
        local_row = _payload_row(payload, "local_row")
        server_row = _payload_row(payload, "server_row", "remote_row")
        data = server_row or local_row
        if etype == "split_row":
            project = self._project_display(
                _first(data, "recognized_project_id", "project_id"),
                _first(data, "recognized_project_name", "project_name"),
            )
            code = _first(data, "recognized_cost_code", "cost_code") or t(
                "dlg.conflict.location.unrecognized_code"
            )
            level = _first(data, "level_label", "level")
            return " · ".join(
                part
                for part in [
                    t("dlg.conflict.location.split_row"),
                    project or t("dlg.conflict.location.unrecognized_project"),
                    f"Cost Code {code}",
                    t("dlg.conflict.location.level").format(level=level) if level else "",
                ]
                if part
            )
        if etype in {"project_profile", "project_master"}:
            project_id = _first(data, "project_id") or key
            return (
                f"{label_text} · "
                f"{self._project_display(project_id, _first(data, 'project_name'))}"
            )
        if etype in {"project_cost_override", "cost_code_override"}:
            project_id = _first(data, "project_id")
            code = _first(data, "cost_code")
            return " · ".join(
                part
                for part in [
                    label_text,
                    self._project_display(project_id, ""),
                    f"Cost Code {code}" if code else "",
                    _field_label(field or data.get("field_key")),
                ]
                if part
            )
        if etype in {"source_batch", "source_row"}:
            source_key = payload.get("source_key") or data.get("source_key") or key.split(":", 1)[0]
            record_key = data.get("record_key") or payload.get("record_key")
            return " · ".join(
                part
                for part in [
                    t("dlg.conflict.location.data_source"),
                    _source_label(source_key),
                    (
                        t("dlg.conflict.location.workflow").format(
                            record_key=_short(record_key, 40)
                        )
                        if record_key
                        else t("dlg.conflict.location.batch_source")
                    ),
                ]
                if part
            )
        if etype == "cell_state":
            record_id = _first(data, "record_id") or key.split(":", 1)[0]
            column = _field_label(field or data.get("column") or key.split(":", 1)[-1])
            return " 路 ".join(
                part
                for part in [
                    label_text,
                    t("dlg.conflict.location.cell_record").format(
                        record_id=record_id,
                        column=column,
                    ),
                ]
                if part
            )
        parts = [label_text]
        if key:
            parts.append(_short(key, 80))
        if field and field != key:
            parts.append(_field_label(field))
        return " · ".join(parts)

    def _project_display(self, project_id: object, fallback: object = "") -> str:
        pid = str(project_id or "").strip()
        name = str(fallback or "").strip()
        if pid:
            try:
                row = self._db.fetchone(
                    "SELECT project_name FROM cloud_project_master WHERE project_id=? LIMIT 1",
                    (pid,),
                )
                if row and row["project_name"]:
                    name = str(row["project_name"])
            except Exception:  # noqa: BLE001
                pass
        if pid and name:
            return f"{name} ({pid})"
        return name or pid

    def _display_values(self, row: dict) -> tuple[str, str]:
        payload = _payload(row)
        local_row = _payload_row(payload, "local_row")
        server_row = _payload_row(payload, "server_row", "remote_row")
        if local_row or server_row:
            return (
                _row_summary(local_row) or str(row.get("local_value") or ""),
                _row_summary(server_row) or str(row.get("remote_value") or ""),
            )
        if self._is_reimport(row):
            return (
                _reimport_local_value(payload) or str(row.get("local_value") or ""),
                _reimport_remote_value(payload) or str(row.get("remote_value") or ""),
            )
        return str(row.get("local_value") or ""), str(row.get("remote_value") or "")

    def refresh(self) -> None:
        self._apply_texts()
        self._rows = self._dao.unresolved()
        self.table.setRowCount(len(self._rows))
        for i, c in enumerate(self._rows):
            payload = c.get("payload") or {}
            note = _conflict_note(payload) if isinstance(payload, dict) else ""
            local_value, remote_value = self._display_values(c)
            cells = [
                _fmt_time(c.get("created_at")),
                self._location(c),
                local_value,
                remote_value,
                note,
            ]
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QTableWidgetItem(text))
        self.table.resizeColumnsToContents()
        n = len(self._rows)
        self.lbl_status.setText(
            t("dlg.conflict.status.none")
            if not n
            else t("dlg.conflict.status.count").format(n=n)
        )
        self.btn_resolve.setEnabled(n > 0)
        self.btn_resolve_all.setEnabled(n > 0)
        self.btn_adopt_cloud.setEnabled(n > 0)
        self.btn_force_local.setEnabled(n > 0 and self._can_force_local)
        self.btn_copy_local.setEnabled(n > 0)
        # R3 两键只在存在重导冲突时可点(对非重导冲突无意义)。
        has_reimport = any(self._is_reimport(c) for c in self._rows)
        self.btn_adopt.setEnabled(has_reimport)
        self.btn_keep.setEnabled(has_reimport)

    def _selected_ids(self) -> list[int]:
        rows = {idx.row() for idx in self.table.selectionModel().selectedRows()}
        return [int(self._rows[r]["id"]) for r in sorted(rows) if 0 <= r < len(self._rows)]

    def _selected_conflicts(self) -> list[dict]:
        rows = {idx.row() for idx in self.table.selectionModel().selectedRows()}
        return [self._rows[r] for r in sorted(rows) if 0 <= r < len(self._rows)]

    def _conflict_resolution_use_case(self) -> ConflictResolutionUseCase:
        return ConflictResolutionUseCase(
            conflicts=SQLiteConflictMutationAdapter(self._db),
        )

    @staticmethod
    def _to_conflict_entry(conflict: dict) -> ConflictEntry:
        payload = conflict.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        return ConflictEntry(
            conflict_id=int(conflict.get("id") or 0),
            entity_type=str(conflict.get("entity_type") or ""),
            entity_key=str(conflict.get("entity_key") or ""),
            field_key=str(conflict.get("field_key") or ""),
            local_value=str(conflict.get("local_value") or ""),
            remote_value=str(conflict.get("remote_value") or ""),
            payload=payload,
        )

    def _on_resolve_selected(self) -> None:
        ids = self._selected_ids()
        if not ids:
            QMessageBox.information(
                self, t("dlg.conflict.title"), t("dlg.conflict.select_resolve")
            )
            return
        for cid in ids:
            self._dao.resolve(cid, resolution="acknowledged", resolved_by=self._resolved_by)
        self.refresh()

    def _on_resolve_all(self) -> None:
        if not self._rows:
            return
        if (
            QMessageBox.question(
                self,
                t("dlg.conflict.resolve_all"),
                t("dlg.conflict.resolve_all_confirm").format(n=len(self._rows)),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self._dao.resolve_all(resolution="acknowledged", resolved_by=self._resolved_by)
        self.refresh()

    def _on_adopt_cloud(self) -> None:
        sel = self._selected_conflicts()
        if not sel:
            QMessageBox.information(
                self,
                t("dlg.conflict.adopt_cloud"),
                t("dlg.conflict.select_adopt_cloud"),
            )
            return
        use_case = self._conflict_resolution_use_case()
        for c in sel:
            use_case.adopt_cloud(self._to_conflict_entry(c), resolved_by=self._resolved_by)
        self.refresh()

    def _on_force_local(self) -> None:
        if not self._can_force_local:
            QMessageBox.warning(
                self,
                t("dlg.conflict.force_local"),
                t("dlg.conflict.force_local_no_permission"),
            )
            return
        sel = self._selected_conflicts()
        if not sel:
            QMessageBox.information(
                self,
                t("dlg.conflict.force_local"),
                t("dlg.conflict.force_local_select"),
            )
            return
        if (
            QMessageBox.question(
                self,
                t("dlg.conflict.force_local"),
                t("dlg.conflict.force_local_confirm").format(n=len(sel)),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        use_case = self._conflict_resolution_use_case()
        ok, failed = 0, 0
        for c in sel:
            result = use_case.force_local_over_cloud(
                self._to_conflict_entry(c),
                resolved_by=self._resolved_by,
            )
            if result.ok:
                ok += 1
            else:
                failed += 1
        self.refresh()
        msg = t("dlg.conflict.force_local_done").format(ok=ok)
        if failed:
            msg += f"\n{t('dlg.conflict.force_local_failed').format(failed=failed)}"
        QMessageBox.information(self, t("dlg.conflict.force_local"), msg)

    def _on_copy_local(self) -> None:
        sel = self._selected_conflicts()
        if not sel:
            QMessageBox.information(
                self,
                t("dlg.conflict.copy_local"),
                t("dlg.conflict.copy_local_select"),
            )
            return
        QApplication.clipboard().setText("\n".join(self._display_values(c)[0] for c in sel))

    # ---- R3: 重导冲突复核 -------------------------------------------------
    @staticmethod
    def _is_reimport(conflict: dict) -> bool:
        payload = conflict.get("payload") or {}
        return isinstance(payload, dict) and bool(payload.get("reimport_kind"))

    def _reimport_selected(self) -> list[dict]:
        rows = {idx.row() for idx in self.table.selectionModel().selectedRows()}
        return [
            self._rows[r]
            for r in sorted(rows)
            if 0 <= r < len(self._rows) and self._is_reimport(self._rows[r])
        ]

    def _on_adopt_source(self) -> None:
        """采用源值: 对选中的重导冲突, 清除变化字段上的本地单格手改(让源值生效), 再标记已处理。"""
        sel = self._reimport_selected()
        if not sel:
            QMessageBox.information(
                self,
                t("dlg.conflict.adopt_source"),
                t("dlg.conflict.adopt_source_select"),
            )
            return
        from costflow.services import reimport_conflicts

        cleared, errors = 0, 0
        for c in sel:
            payload = c.get("payload") or {}
            changed = list((payload.get("changed") or {}).keys())
            record_key = str(c.get("entity_key") or "")
            try:
                cleared += reimport_conflicts.adopt_source(self._db, record_key, changed)
                # 仅在清除成功后才标记已处理(失败则留着供重试, 不静默丢)。
                self._dao.resolve(
                    int(c["id"]), resolution="adopt_source", resolved_by=self._resolved_by
                )
            except Exception:  # noqa: BLE001 — 单条失败不连累其余, 计数上报
                errors += 1
        if cleared:
            self.changed_applied.emit()  # 数据变了 → 主窗 recalc/刷新
        self.refresh()
        msg = t("dlg.conflict.adopt_source_done").format(
            resolved=len(sel) - errors,
            cleared=cleared,
        )
        if errors:
            msg += f"\n{t('dlg.conflict.adopt_source_failed').format(errors=errors)}"
        QMessageBox.information(self, t("dlg.conflict.adopt_source"), msg)

    def _on_keep_local(self) -> None:
        """保持我的: 对选中的重导冲突, 保留手改、仅标记已处理(不写数据)。"""
        sel = self._reimport_selected()
        if not sel:
            QMessageBox.information(
                self,
                t("dlg.conflict.keep_local"),
                t("dlg.conflict.keep_local_select"),
            )
            return
        for c in sel:
            self._dao.resolve(int(c["id"]), resolution="keep_local", resolved_by=self._resolved_by)
        self.refresh()


def unresolved_conflict_count(db) -> int:
    """给账户菜单角标用的轻量计数(放这里避免 main_window 直接碰 DAO)。"""
    try:
        return ConflictLogDAO(db).unresolved_count()
    except Exception:
        return 0


__all__ = ["ConflictInboxDialog", "unresolved_conflict_count"]
