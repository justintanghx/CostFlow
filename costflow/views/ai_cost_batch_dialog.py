"""批量「AI 分析流程造价」选流程窗 + 可重开的汇总窗(owner 大改造III, P4.2·2026-06-25)。

owner 流水线:
  * **批量入口**(菜单「批量AI分析流程造价」)→ ``AICostBatchSelectDialog`` 按当前视角列流程,
    **未下载附件的置灰不可勾**(owner 钉死)→ 选中若干 → 后台逐条分析(不打包)→ 结果落 pending 表。
  * **汇总窗**(菜单「AI造价分析汇总」, 挂批量旁防误关丢结果)→ ``AICostSummaryDialog`` 读 pending 表,
    逐条「查看并确认」(复用单条确认窗 ``AICostAnalysisDialog`` 应用回填)或「丢弃」; 关掉可从菜单重开。

本文件**纯 UI**: 选流程窗只回 ``selected_record_ids()``; 汇总窗只调控制器注入的 ``open_cb``/
``discard_cb``/``reload_cb`` 三个回调(DB/应用都在控制器主线程做), 不碰 DB/SplitEngine。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t as _ui_t

_GREY = QColor("#9aa0a6")  # 未下载行置灰
_DISABLED_BG = QColor("#f1f3f4")


def _to_float(x) -> float:
    if x is None:
        return 0.0
    try:
        return float(str(x).replace(",", "").replace("$", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _fmt_amount(v) -> str:
    f = _to_float(v)
    return str(int(f)) if float(f).is_integer() else f"{f:,.2f}"


# ===========================================================================
# 1) 批量选流程窗
# ===========================================================================


class AICostBatchSelectDialog(QDialog):
    """按当前视角列流程, 勾选要批量分析的(未下载附件置灰不可勾)。

    入参 ``flows``: ``[{"record_id", "label", "amount", "downloaded"}]``(控制器按当前视角枚举)。
    ``selected_record_ids()`` 回选中(且已下载)流程的 record_id 列表。
    """

    # owner 报障(2026-06-26): 原来只有「流程(项目地址)/金额/附件」三列, 且标签全是项目地址,
    # 同项目多条流程显示完全一样无法分辨。改成富列: 编号/详情/收款单位/识别供应商名称/金额/识别拆分/状态/附件。
    _COL_PICK = 0  # 流程编号 + 勾选框
    _COL_DESC = 1  # 流程详情
    _COL_PAYEE = 2  # 收款单位
    _COL_RECOG = 3  # 识别供应商名称
    _COL_AMOUNT = 4  # 流程金额
    _COL_SPLIT = 5  # 识别拆分金额
    _COL_STATUS = 6  # 流程状态
    _COL_DL = 7  # 附件下载状态
    _HEADERS = [
        "流程编号",
        "流程详情",
        "收款单位",
        "识别供应商名称",
        "流程金额",
        "识别拆分金额",
        "状态",
        "附件",
    ]

    def __init__(self, flows, *, parent=None):
        super().__init__(parent)
        self._flows = [self._norm(f) for f in (flows or [])]
        self.setObjectName("ai_cost_batch_select_dialog")
        self.setWindowTitle(_ui_t("ui.view.ai_cost_batch_dialog.init.title"))
        self.resize(1040, 560)
        self._build()
        self._fill()

    @staticmethod
    def _norm(f) -> dict:
        f = f or {}
        rid = int(f.get("record_id") or 0)
        # 流程编号(request_no)缺省 → 回退「流程 N」, 始终给勾选框一个可见锚点。
        request_no = str(f.get("request_no") or "").strip() or f"流程 {rid}"
        return {
            "record_id": rid,
            # 兼容旧入参(只有 label)→ 当作流程详情兜底。
            "request_no": request_no,
            "desc": str(f.get("desc") or f.get("label") or "").strip(),
            "project": str(f.get("project") or "").strip(),
            "payee": str(f.get("payee") or "").strip(),
            "recognized_payee": str(f.get("recognized_payee") or "").strip(),
            "amount": _to_float(f.get("amount")),
            "recognized_split": f.get("recognized_split"),
            "status": str(f.get("status") or "").strip(),
            "downloaded": bool(f.get("downloaded")),
        }

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        n_total = len(self._flows)
        n_dl = sum(1 for f in self._flows if f["downloaded"])
        head = QLabel(
            _ui_t("ui.view.ai_cost_batch_dialog.build.text").format(total=n_total, downloaded=n_dl),
            self,
        )
        head.setWordWrap(True)
        layout.addWidget(head)

        tools = QHBoxLayout()
        btn_all = QPushButton(_ui_t("ui.view.ai_cost_batch_dialog.build.text_2"), self)
        btn_none = QPushButton(_ui_t("ui.view.ai_cost_batch_dialog.build.text_3"), self)
        btn_all.clicked.connect(lambda: self._set_all(True))
        btn_none.clicked.connect(lambda: self._set_all(False))
        tools.addWidget(btn_all)
        tools.addWidget(btn_none)
        tools.addStretch()
        self._lbl_count = QLabel("", self)
        tools.addWidget(self._lbl_count)
        layout.addLayout(tools)

        self._table = QTableWidget(0, len(self._HEADERS), self)
        self._table.setHorizontalHeaderLabels(self._HEADERS)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hdr = self._table.horizontalHeader()
        # 流程详情/收款单位/识别供应商名称 给伸缩与较宽固定; 数字/状态/附件按内容。
        hdr.setSectionResizeMode(self._COL_PICK, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_DESC, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(self._COL_PAYEE, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(self._COL_RECOG, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(self._COL_AMOUNT, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_SPLIT, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_DL, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setColumnWidth(self._COL_PAYEE, 160)
        self._table.setColumnWidth(self._COL_RECOG, 160)
        self._table.itemChanged.connect(lambda _it: self._refresh_count())
        layout.addWidget(self._table)

        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        box.button(QDialogButtonBox.StandardButton.Ok).setText(_ui_t("ui.view.ai_cost_batch_dialog.build.text_4"))
        box.button(QDialogButtonBox.StandardButton.Cancel).setText(_ui_t("common.cancel"))
        box.accepted.connect(self._on_ok)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def _fill(self) -> None:
        self._table.blockSignals(True)
        try:
            self._table.setRowCount(0)
            for f in self._flows:
                row = self._table.rowCount()
                self._table.insertRow(row)
                dl = f["downloaded"]

                # 流程编号 + 勾选框(勾选锚点)。未下载 → 不可勾 + 置灰背景。
                pick = QTableWidgetItem(f["request_no"])
                if dl:
                    pick.setFlags(
                        Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                    )
                    pick.setCheckState(Qt.CheckState.Unchecked)
                else:
                    pick.setFlags(Qt.ItemFlag.ItemIsSelectable)
                    pick.setBackground(_DISABLED_BG)
                pick.setData(Qt.ItemDataRole.UserRole, f["record_id"])
                self._table.setItem(row, self._COL_PICK, pick)

                # 流程详情(项目地址放进 tooltip, 便于辨认而不挤占列宽)。
                desc = QTableWidgetItem(f["desc"])
                tip_bits = [b for b in (f["desc"], f["project"]) if b]
                if tip_bits:
                    desc.setToolTip("\n".join(tip_bits))
                self._table.setItem(row, self._COL_DESC, desc)

                self._table.setItem(row, self._COL_PAYEE, QTableWidgetItem(f["payee"]))
                self._table.setItem(
                    row, self._COL_RECOG, QTableWidgetItem(f["recognized_payee"])
                )

                amt = QTableWidgetItem(_fmt_amount(f["amount"]))
                amt.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                self._table.setItem(row, self._COL_AMOUNT, amt)

                split_txt = (
                    _fmt_amount(f["recognized_split"])
                    if f["recognized_split"] is not None
                    else ""
                )
                split = QTableWidgetItem(split_txt)
                split.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                self._table.setItem(row, self._COL_SPLIT, split)

                self._table.setItem(row, self._COL_STATUS, QTableWidgetItem(f["status"]))

                dlcell = QTableWidgetItem(_ui_t('download.status.downloaded') if dl else _ui_t('download.status.not_downloaded'))
                self._table.setItem(row, self._COL_DL, dlcell)

                # 未下载: 全行置灰(owner: 未下载附件无法分析)。
                if not dl:
                    for col in range(len(self._HEADERS)):
                        it = self._table.item(row, col)
                        if it is not None:
                            it.setForeground(_GREY)
        finally:
            self._table.blockSignals(False)
        self._refresh_count()

    def _set_all(self, checked: bool) -> None:
        self._table.blockSignals(True)
        try:
            for row in range(self._table.rowCount()):
                it = self._table.item(row, self._COL_PICK)
                if it is not None and (it.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                    it.setCheckState(
                        Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                    )
        finally:
            self._table.blockSignals(False)
        self._refresh_count()

    def _refresh_count(self) -> None:
        n = len(self.selected_record_ids())
        self._lbl_count.setText(_ui_t("ui.view.ai_cost_batch_dialog.refresh_count.text").format(count=n))

    def selected_record_ids(self) -> list[int]:
        out: list[int] = []
        for row in range(self._table.rowCount()):
            it = self._table.item(row, self._COL_PICK)
            if (
                it is not None
                and (it.flags() & Qt.ItemFlag.ItemIsUserCheckable)
                and it.checkState() == Qt.CheckState.Checked
            ):
                rid = it.data(Qt.ItemDataRole.UserRole)
                if rid:
                    out.append(int(rid))
        return out

    def _on_ok(self) -> None:
        if not self.selected_record_ids():
            QMessageBox.information(self, _ui_t("ai.cost_analysis.batch.title"), _ui_t("ui.view.ai_cost_batch_dialog.on_ok.message"))
            return
        self.accept()


# ===========================================================================
# 2) 可重开的汇总窗
# ===========================================================================


class AICostSummaryDialog(QDialog):
    """AI 造价分析结果汇总窗(读 pending 表; 误关后可从菜单重开)。

    入参:
      * ``entries``    —— ``[{id, record_id, label, total, status, advice, warn_text}]``
        (控制器从 ``AICostAnalysisDAO.list_pending`` 解析好)。
      * ``open_cb(entry)``    —— 「查看并确认」: 控制器弹单条确认窗、应用/保存/丢弃。
      * ``discard_cb(entry)`` —— 「丢弃」: 控制器软删该 pending 记录。
      * ``reload_cb()``       —— 返回最新 entries(每次操作后刷新表; 应用/丢弃后该行消失)。
    """

    # owner 报障(2026-06-26): 原来只一列「流程」(项目地址)无法分辨。加 流程编号/收款单位/流程金额。
    _COL_NO = 0
    _COL_FLOW = 1
    _COL_PAYEE = 2
    _COL_FLOWAMT = 3
    _COL_AMOUNT = 4
    _COL_STATUS = 5
    _COL_WARN = 6
    _COL_ADVICE = 7
    _COL_OPS = 8
    _HEADERS = [
        "流程编号",
        "流程详情",
        "收款单位",
        "流程金额",
        "AI 合计",
        "状态",
        "提示",
        "AI 建议摘要",
        "操作",
    ]

    _STATUS_ZH = {"pending": "待确认", "applied": "已应用", "discarded": "已弃用"}

    def __init__(self, entries, *, open_cb=None, discard_cb=None, reload_cb=None, parent=None):
        super().__init__(parent)
        self._entries = list(entries or [])
        self._open_cb = open_cb
        self._discard_cb = discard_cb
        self._reload_cb = reload_cb
        self.setObjectName("ai_cost_summary_dialog")
        self.setWindowTitle(_ui_t("ui.view.ai_cost_batch_dialog.init.title_2"))
        self.resize(960, 560)
        self._build()
        self._render()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        self._lbl_head = QLabel("", self)
        self._lbl_head.setWordWrap(True)
        layout.addWidget(self._lbl_head)

        self._table = QTableWidget(0, len(self._HEADERS), self)
        self._table.setHorizontalHeaderLabels(self._HEADERS)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(self._COL_NO, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_FLOW, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(self._COL_PAYEE, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(self._COL_FLOWAMT, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_AMOUNT, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_WARN, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_ADVICE, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(self._COL_OPS, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setColumnWidth(self._COL_FLOW, 220)
        self._table.setColumnWidth(self._COL_PAYEE, 150)
        layout.addWidget(self._table)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        btn_refresh = box.addButton(_ui_t('common.refresh'), QDialogButtonBox.ButtonRole.ActionRole)
        btn_refresh.clicked.connect(self._reload)
        box.rejected.connect(self.reject)
        box.button(QDialogButtonBox.StandardButton.Close).setText(_ui_t("about.close"))
        layout.addWidget(box)

    def _render(self) -> None:
        self._table.setRowCount(0)
        for entry in self._entries:
            self._append_entry(entry)
        n = len(self._entries)
        if n:
            self._lbl_head.setText(
                _ui_t("ui.view.ai_cost_batch_dialog.render.text").format(count=n)
            )
        else:
            self._lbl_head.setText(_ui_t("ui.view.ai_cost_batch_dialog.render.text_2"))

    def _append_entry(self, entry: dict) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)

        no = QTableWidgetItem(str(entry.get('request_no') or _ui_t('flow.record_fallback').format(record_id=entry.get('record_id'))))
        self._table.setItem(row, self._COL_NO, no)

        # 流程详情缺省回退 label(项目地址)。
        flow = QTableWidgetItem(
            str(entry.get('desc') or entry.get('label') or _ui_t('flow.record_fallback').format(record_id=entry.get('record_id')))
        )
        flow.setToolTip(str(entry.get("label") or ""))
        self._table.setItem(row, self._COL_FLOW, flow)

        self._table.setItem(row, self._COL_PAYEE, QTableWidgetItem(str(entry.get("payee") or "")))

        famt = QTableWidgetItem(
            _fmt_amount(entry.get("flow_amount")) if entry.get("flow_amount") is not None else ""
        )
        famt.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._table.setItem(row, self._COL_FLOWAMT, famt)

        amt = QTableWidgetItem(_fmt_amount(entry.get("total")))
        amt.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._table.setItem(row, self._COL_AMOUNT, amt)

        status = str(entry.get("status") or "pending")
        st = QTableWidgetItem(self._STATUS_ZH.get(status, status))
        self._table.setItem(row, self._COL_STATUS, st)

        warn = QTableWidgetItem(str(entry.get("warn_text") or ""))
        if entry.get("warn_text"):
            warn.setForeground(QColor("#e8710a"))
        self._table.setItem(row, self._COL_WARN, warn)

        advice = QTableWidgetItem(str(entry.get("advice") or ""))
        advice.setToolTip(str(entry.get("advice") or ""))
        self._table.setItem(row, self._COL_ADVICE, advice)

        ops = QWidget(self)
        h = QHBoxLayout(ops)
        h.setContentsMargins(4, 2, 4, 2)
        h.setSpacing(6)
        btn_open = QPushButton(_ui_t("ui.view.ai_cost_batch_dialog.append_entry.text"), ops)
        btn_discard = QPushButton(_ui_t("ui.view.ai_cost_batch_dialog.append_entry.text_2"), ops)
        btn_open.clicked.connect(lambda _c=False, e=entry: self._on_open(e))
        btn_discard.clicked.connect(lambda _c=False, e=entry: self._on_discard(e))
        h.addWidget(btn_open)
        h.addWidget(btn_discard)
        h.addStretch()
        self._table.setCellWidget(row, self._COL_OPS, ops)

    # ---- 行操作(委托控制器回调) -----------------------------------------

    def _on_open(self, entry: dict) -> None:
        if self._open_cb is not None:
            try:
                self._open_cb(entry)
            except Exception as e:  # noqa: BLE001 — 单条出错不连累汇总窗
                QMessageBox.warning(self, _ui_t("ai.cost_analysis.title"), _ui_error_message('ui.view.ai_cost_batch_dialog.on_open.message', e, context='ai_cost_batch_dialog._on_open'))
        self._reload()

    def _on_discard(self, entry: dict) -> None:
        reply = QMessageBox.question(
            self,
            _ui_t("ui.view.ai_cost_batch_dialog.on_discard.title"),
            _ui_t("ui.view.ai_cost_batch_dialog.on_discard.message").format(label=entry.get('label') or entry.get('record_id')),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if self._discard_cb is not None:
            try:
                self._discard_cb(entry)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, _ui_t("ai.cost_analysis.title"), _ui_error_message('ui.view.ai_cost_batch_dialog.on_discard.message_2', e, context='ai_cost_batch_dialog._on_discard'))
        self._reload()

    def _reload(self) -> None:
        if self._reload_cb is not None:
            try:
                self._entries = list(self._reload_cb() or [])
            except Exception as e:  # noqa: BLE001
                print(f"AICostSummaryDialog reload warning: {e}")
        self._render()
