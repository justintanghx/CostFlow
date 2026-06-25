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

    _COL_PICK = 0
    _COL_AMOUNT = 1
    _COL_STATUS = 2
    _HEADERS = ["流程", "金额", "附件"]

    def __init__(self, flows, *, parent=None):
        super().__init__(parent)
        self._flows = [self._norm(f) for f in (flows or [])]
        self.setObjectName("ai_cost_batch_select_dialog")
        self.setWindowTitle("批量 AI 分析流程造价 — 选择流程")
        self.resize(720, 520)
        self._build()
        self._fill()

    @staticmethod
    def _norm(f) -> dict:
        f = f or {}
        return {
            "record_id": int(f.get("record_id") or 0),
            "label": str(f.get("label") or f.get("desc") or f"流程 {f.get('record_id')}"),
            "amount": _to_float(f.get("amount")),
            "downloaded": bool(f.get("downloaded")),
        }

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        n_total = len(self._flows)
        n_dl = sum(1 for f in self._flows if f["downloaded"])
        head = QLabel(
            f"当前视角共 {n_total} 条流程，其中 {n_dl} 条附件已下载可分析。"
            "勾选要批量分析的流程（未下载附件的已置灰，需先下载）。",
            self,
        )
        head.setWordWrap(True)
        layout.addWidget(head)

        tools = QHBoxLayout()
        btn_all = QPushButton("全选（已下载）", self)
        btn_none = QPushButton("全不选", self)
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
        hdr.setSectionResizeMode(self._COL_PICK, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(self._COL_AMOUNT, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemChanged.connect(lambda _it: self._refresh_count())
        layout.addWidget(self._table)

        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        box.button(QDialogButtonBox.StandardButton.Ok).setText("开始分析")
        box.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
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

                pick = QTableWidgetItem(f["label"])
                if f["downloaded"]:
                    pick.setFlags(
                        Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                    )
                    pick.setCheckState(Qt.CheckState.Unchecked)
                else:
                    # 未下载: 不可勾 + 置灰(owner: 未下载附件无法分析)。
                    pick.setFlags(Qt.ItemFlag.ItemIsSelectable)
                    pick.setForeground(_GREY)
                    pick.setBackground(_DISABLED_BG)
                pick.setData(Qt.ItemDataRole.UserRole, f["record_id"])
                self._table.setItem(row, self._COL_PICK, pick)

                amt = QTableWidgetItem(_fmt_amount(f["amount"]))
                amt.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                if not f["downloaded"]:
                    amt.setForeground(_GREY)
                self._table.setItem(row, self._COL_AMOUNT, amt)

                st = QTableWidgetItem("已下载" if f["downloaded"] else "未下载")
                if not f["downloaded"]:
                    st.setForeground(_GREY)
                self._table.setItem(row, self._COL_STATUS, st)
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
        self._lbl_count.setText(f"已选 {n} 条")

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
            QMessageBox.information(self, "批量 AI 造价分析", "请先勾选至少一条已下载附件的流程。")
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

    _COL_FLOW = 0
    _COL_AMOUNT = 1
    _COL_STATUS = 2
    _COL_WARN = 3
    _COL_ADVICE = 4
    _COL_OPS = 5
    _HEADERS = ["流程", "AI 合计", "状态", "提示", "AI 建议摘要", "操作"]

    _STATUS_ZH = {"pending": "待确认", "applied": "已应用", "discarded": "已弃用"}

    def __init__(self, entries, *, open_cb=None, discard_cb=None, reload_cb=None, parent=None):
        super().__init__(parent)
        self._entries = list(entries or [])
        self._open_cb = open_cb
        self._discard_cb = discard_cb
        self._reload_cb = reload_cb
        self.setObjectName("ai_cost_summary_dialog")
        self.setWindowTitle("AI 造价分析汇总（待确认）")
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
        hdr.setSectionResizeMode(self._COL_FLOW, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(self._COL_AMOUNT, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_WARN, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self._COL_ADVICE, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(self._COL_OPS, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setColumnWidth(self._COL_FLOW, 240)
        layout.addWidget(self._table)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        btn_refresh = box.addButton("刷新", QDialogButtonBox.ButtonRole.ActionRole)
        btn_refresh.clicked.connect(self._reload)
        box.rejected.connect(self.reject)
        box.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        layout.addWidget(box)

    def _render(self) -> None:
        self._table.setRowCount(0)
        for entry in self._entries:
            self._append_entry(entry)
        n = len(self._entries)
        if n:
            self._lbl_head.setText(
                f"共 {n} 条待确认的 AI 造价分析结果。逐条「查看并确认」回填到流程，或「丢弃」。"
                "本窗可从菜单「AI」→「AI 造价分析汇总…」随时重开，结果不会因误关而丢失。"
            )
        else:
            self._lbl_head.setText("暂无待确认的 AI 造价分析结果。")

    def _append_entry(self, entry: dict) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)

        flow = QTableWidgetItem(str(entry.get("label") or f"流程 {entry.get('record_id')}"))
        self._table.setItem(row, self._COL_FLOW, flow)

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
        btn_open = QPushButton("查看并确认", ops)
        btn_discard = QPushButton("丢弃", ops)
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
                QMessageBox.warning(self, "AI 造价分析", f"打开确认窗失败：\n{e}")
        self._reload()

    def _on_discard(self, entry: dict) -> None:
        reply = QMessageBox.question(
            self,
            "丢弃 AI 造价分析",
            f"确定丢弃「{entry.get('label') or entry.get('record_id')}」的这份分析结果吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if self._discard_cb is not None:
            try:
                self._discard_cb(entry)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "AI 造价分析", f"丢弃失败：\n{e}")
        self._reload()

    def _reload(self) -> None:
        if self._reload_cb is not None:
            try:
                self._entries = list(self._reload_cb() or [])
            except Exception as e:  # noqa: BLE001
                print(f"AICostSummaryDialog reload warning: {e}")
        self._render()
