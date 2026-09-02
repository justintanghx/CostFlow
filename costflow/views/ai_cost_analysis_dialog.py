"""「AI 分析此流程造价」确认窗(owner 大改造III, P4·2026-06-25)。

owner 流水线: 右键/菜单 → 两段式云端造价分析 → **本窗让用户确认/编辑** → 回填流程的
「识别项目名称 / 识别 Cost Code / 识别拆分金额」三列。本文件**纯 UI**: 只读 ``rows`` 渲染、
让用户改值/增删行、把最终结果经 ``result_rows()`` 交回控制器, **不碰 DB / SplitEngine**
(落地由 ``analysis._v2_ai_cost_analysis_single`` 调 ``apply_ai_cost_split`` 负责)。

铁律对齐:
  * 「识别项目名称」可改但**只列系统已有项目**(owner: 项目名称是唯一索引, 下拉不让随便填新项目)。
  * 「识别 Cost Code」下拉只列科目释义字典里的码；字典外原值仍显示，并由本窗标黄待确认。
  * 部位(室内/室外…)**只读**——按 owner 口径不落拆分行, 仅展示参考。
  * Σ金额实时对 流程金额: 相等→绿; 不等→橙(应用时后端把差吸收到末行, 见 ``apply_ai_cost_split``)。

返回约定(控制器读):
  * ``exec()`` == Accepted 且 ``self.outcome == "apply"``   → 调 ``result_rows()`` 落账(applied)。
  * ``exec()`` == Accepted 且 ``self.outcome == "pending"`` → 落 pending 待确认(不写流程)。
  * 其它(取消/关窗)→ outcome == "cancel", 不动。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from costflow.services.i18n import t

# 表格列序(部位只读、AI 建议只读, 其余三列可编辑)。
_COL_PROJECT = 0
_COL_CODE = 1
_COL_LOCATION = 2
_COL_AMOUNT = 3
_COL_ADVICE = 4
_HEADER_COUNT = 5

_OUT_OF_DICT_BG = QColor("#fff3cd")  # 字典外/空码行标黄(交人工)。
_OK_COLOR = "#188038"
_WARN_COLOR = "#e8710a"


def _to_float(x) -> float:
    """容忍 "$1,234.50" / "1,234" / None / "" → float(失败 0.0)。"""
    if x is None:
        return 0.0
    try:
        return float(str(x).replace(",", "").replace("$", "").strip() or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _fmt_amount(v: float) -> str:
    """金额展示: 整数省小数, 否则两位。"""
    f = float(v or 0.0)
    return str(int(f)) if f.is_integer() else f"{f:.2f}"


class AICostAnalysisDialog(QDialog):
    """AI 造价分析结果确认窗(单条流程)。

    入参:
      * ``rows``            —— ``analyze_one`` 出的 ``[{project, code, amount, location}]``。
      * ``flow_amount``     —— 本流程金额(一笔付款; Σ拆分应 = 它)。
      * ``advice``          —— AI 造价合理性建议(整体, 显在每行 AI 建议列 / 顶部)。
      * ``warnings``        —— ``{bad_json, out_of_dict}``; out_of_dict>0 → 顶部提示。
      * ``project_picklist``—— ``[(name, name)]`` 或 ``[name]`` 系统已有项目(下拉)。
      * ``cost_code_picklist`` —— ``[(code, English description)]`` 或
        ``["code English description"]`` 字典内码(下拉)。
      * ``record_label``    —— 流程描述(窗口标题/顶部)。

    ``result_rows()`` 读表格当前值 → ``[{project, code, amount, location}]``。
    """

    def __init__(
        self,
        rows,
        flow_amount=0.0,
        *,
        advice="",
        warnings=None,
        project_picklist=None,
        cost_code_picklist=None,
        record_label="",
        flow_info=None,
        parent=None,
    ):
        super().__init__(parent)
        self._flow_amount = _to_float(flow_amount)
        self._advice = str(advice or "")
        self._warnings = dict(warnings or {})
        self._projects = self._norm_pairs(project_picklist)
        self._codes, self._matched_codes = self._norm_code_pairs(cost_code_picklist)
        self._code_by_display = {display: code for code, display in self._codes}
        self._display_by_code = {code: display for code, display in self._codes}
        self._record_label = str(record_label or "")
        # owner 报障(2026-06-26): 确认窗要能看到**本流程上下文**(编号/详情/收款单位/识别供应商名称/金额),
        # 否则不知道在给哪笔流程配码。flow_info 由控制器用 _v2_ai_cost_flow_info 提供(可空)。
        self._flow_info = dict(flow_info or {})
        # AI 原始行(供「重置」)。深拷贝, 防表格编辑回写影响。
        self._original_rows = [self._norm_row(r) for r in (rows or [])]
        self.outcome = "cancel"  # apply / pending / cancel

        self.setObjectName("ai_cost_analysis_dialog")
        self.resize(900, 520)
        self._build()
        self.retranslate()
        self._fill_rows(self._original_rows)
        self._recompute_total()

    # ---- 入参归一 --------------------------------------------------------

    @staticmethod
    def _norm_pairs(items):
        """``[(a,b)]`` / ``[a]`` / None → ``[(value, label)]``(value 用于回写, label 显示)。"""
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for it in items or []:
            if isinstance(it, (tuple, list)):
                value = str(it[0] if len(it) else "").strip()
                label = str(it[1] if len(it) > 1 else value).strip() or value
            else:
                value = str(it or "").strip()
                label = value
            if value and value not in seen:
                seen.add(value)
                out.append((value, label))
        return out

    @staticmethod
    def _norm_code_pairs(items):
        """Normalize picklist entries while keeping the persisted value a bare code."""

        out: list[tuple[str, str]] = []
        matched: set[str] = set()
        seen: set[str] = set()
        for item in items or []:
            if isinstance(item, (tuple, list)):
                code = str(item[0] if item else "").strip()
                label = str(item[1] if len(item) > 1 else "").strip()
            else:
                text = str(item or "").strip()
                code, _sep, label = text.partition(" ")
                code = code.strip()
                label = label.strip()
            if not code or code in seen:
                continue
            seen.add(code)
            if label.startswith(f"{code} "):
                label = label[len(code) :].strip()
            has_english = any(ch.isascii() and ch.isalpha() for ch in label)
            display = f"{code} {label}" if has_english else code
            if has_english:
                matched.add(code)
            out.append((code, display))
        return out, matched

    @staticmethod
    def _norm_row(r) -> dict:
        r = r or {}
        return {
            "project": str(r.get("project") or r.get("project_name") or "").strip(),
            "code": str(r.get("code") or "").strip(),
            "amount": _to_float(r.get("amount")),
            "location": str(r.get("location") or "").strip(),
        }

    # ---- 构建 ------------------------------------------------------------

    def _build(self) -> None:
        layout = QVBoxLayout(self)

        # 流程上下文(owner 报障: 要看到在给哪笔流程配码)。
        ctx = self._flow_context_text()
        if ctx:
            self._ctx_label = QLabel(ctx, self)
            self._ctx_label.setWordWrap(True)
            self._ctx_label.setStyleSheet(
                "background:#f1f3f4; border:1px solid #dadce0; border-radius:6px;"
                " padding:6px 8px; color:#202124;"
            )
            layout.addWidget(self._ctx_label)
        else:
            self._ctx_label = None

        # 顶部说明 + 警告(字典外码标黄提示)。
        self._head_label = QLabel(self)
        self._head_label.setWordWrap(True)
        layout.addWidget(self._head_label)

        self._advice_label = QLabel(self)
        self._advice_label.setWordWrap(True)
        self._advice_label.setStyleSheet("color:#5f6368;")
        layout.addWidget(self._advice_label)

        # 工具栏: 插入 / 删除 / 重置。
        tools = QHBoxLayout()
        self._btn_insert = QPushButton(self)
        self._btn_delete = QPushButton(self)
        self._btn_reset = QPushButton(self)
        self._btn_insert.clicked.connect(self._on_insert)
        self._btn_delete.clicked.connect(self._on_delete)
        self._btn_reset.clicked.connect(self._on_reset)
        tools.addWidget(self._btn_insert)
        tools.addWidget(self._btn_delete)
        tools.addWidget(self._btn_reset)
        tools.addStretch()
        layout.addLayout(tools)

        # 表格。
        self._table = QTableWidget(0, _HEADER_COUNT, self)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(_COL_PROJECT, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(_COL_CODE, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(_COL_LOCATION, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(_COL_AMOUNT, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(_COL_ADVICE, QHeaderView.ResizeMode.Stretch)
        self._table.setColumnWidth(_COL_PROJECT, 220)
        self._table.setColumnWidth(_COL_CODE, 180)
        # 金额编辑后实时刷新合计。
        self._table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._table)

        # 底部合计状态。
        self._lbl_total = QLabel("", self)
        self._lbl_total.setWordWrap(True)
        layout.addWidget(self._lbl_total)

        # 按钮: 应用 / 保存待确认 / 取消。
        box = QDialogButtonBox(self)
        self._btn_apply = QPushButton(self)
        self._btn_pending = QPushButton(self)
        self._btn_cancel = QPushButton(self)
        box.addButton(self._btn_apply, QDialogButtonBox.ButtonRole.AcceptRole)
        box.addButton(self._btn_pending, QDialogButtonBox.ButtonRole.ActionRole)
        box.addButton(self._btn_cancel, QDialogButtonBox.ButtonRole.RejectRole)
        self._btn_apply.clicked.connect(lambda: self._finish("apply"))
        self._btn_pending.clicked.connect(lambda: self._finish("pending"))
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def retranslate(self) -> None:
        title = t("dlg.ai_cost.title")
        if self._record_label:
            title += f" — {self._record_label}"
        self.setWindowTitle(title)
        if self._ctx_label is not None:
            self._ctx_label.setText(self._flow_context_text())
        self._head_label.setText(self._head_text())
        if self._advice:
            self._advice_label.setText(
                t("dlg.ai_cost.advice").format(advice=self._advice)
            )
            self._advice_label.show()
        else:
            self._advice_label.hide()
        self._btn_insert.setText(t("dlg.ai_cost.insert"))
        self._btn_delete.setText(t("common.delete_selected"))
        self._btn_reset.setText(t("dlg.ai_cost.reset"))
        self._btn_apply.setText(t("dlg.ai_cost.apply"))
        self._btn_pending.setText(t("dlg.ai_cost.pending"))
        self._btn_cancel.setText(t("common.cancel"))
        self._table.setHorizontalHeaderLabels(
            [
                t("dlg.ai_cost.header.project"),
                t("dlg.ai_cost.header.code"),
                t("dlg.ai_cost.header.location"),
                t("dlg.ai_cost.header.amount"),
                t("dlg.ai_cost.header.advice"),
            ]
        )

    def _flow_context_text(self) -> str:
        """本流程上下文一行(编号 / 详情 / 收款单位 / 识别供应商名称 / 流程金额)。无信息 → 空串。"""
        fi = self._flow_info or {}
        bits = []
        if fi.get("request_no"):
            bits.append(t("dlg.ai_cost.flow.request_no").format(value=fi["request_no"]))
        if fi.get("desc"):
            bits.append(t("dlg.ai_cost.flow.desc").format(value=fi["desc"]))
        if fi.get("payee"):
            bits.append(t("dlg.ai_cost.flow.payee").format(value=fi["payee"]))
        if fi.get("recognized_payee"):
            bits.append(
                t("dlg.ai_cost.flow.recognized_payee").format(
                    value=fi["recognized_payee"]
                )
            )
        # 流程金额优先用 flow_info, 缺则用确认窗已知的 flow_amount。
        amt = fi.get("amount")
        if amt in (None, "") and self._flow_amount:
            amt = self._flow_amount
        if amt not in (None, ""):
            bits.append(t("dlg.ai_cost.flow.amount").format(value=_fmt_amount(amt)))
        return "　|　".join(bits)

    def _head_text(self) -> str:
        parts = [t("dlg.ai_cost.head_intro")]
        n = int(self._warnings.get("out_of_dict") or 0)
        if n > 0:
            parts.append(t("dlg.ai_cost.warn_out_of_dict").format(count=n))
        if self._warnings.get("bad_json"):
            parts.append(t("dlg.ai_cost.warn_bad_json"))
        return "  ".join(parts)

    # ---- 行渲染 ----------------------------------------------------------

    def _fill_rows(self, rows) -> None:
        """用给定 rows 重建表格(重置/初始化共用)。"""
        self._table.blockSignals(True)
        try:
            self._table.setRowCount(0)
            for r in rows or []:
                self._append_row(self._norm_row(r))
        finally:
            self._table.blockSignals(False)

    def _append_row(self, r: dict) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)

        # 识别项目名称: 可编辑下拉(只列系统已有项目; 允许空)。
        proj_combo = self._make_combo(self._projects, r.get("project", ""))
        self._table.setCellWidget(row, _COL_PROJECT, proj_combo)

        # 识别 Cost Code: 可编辑下拉(只列字典内码)。
        code_combo = self._make_code_combo(r.get("code", ""))
        code_combo.currentTextChanged.connect(lambda _t, rw=row: self._restyle_row(rw))
        self._table.setCellWidget(row, _COL_CODE, code_combo)

        # 部位: 只读。
        loc = QTableWidgetItem(str(r.get("location", "")))
        loc.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
        self._table.setItem(row, _COL_LOCATION, loc)

        # 识别拆分金额: 可编辑。
        amt = QTableWidgetItem(_fmt_amount(r.get("amount", 0.0)))
        amt.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._table.setItem(row, _COL_AMOUNT, amt)

        # AI 建议: 只读(整体建议显在首行, 其余留空避免重复刷屏)。
        advice_text = self._advice if row == 0 else ""
        adv = QTableWidgetItem(advice_text)
        adv.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
        adv.setToolTip(self._advice)
        self._table.setItem(row, _COL_ADVICE, adv)

        self._restyle_row(row)

    def _make_combo(self, pairs, current: str) -> QComboBox:
        """可编辑下拉: 选项 = pairs(只列系统已有项目/字典码); 预选 current。

        允许用户清空(空串)交人工。
        """
        combo = QComboBox(self)
        combo.setEditable(True)
        combo.addItem("")  # 允许留空(交人工)。
        cur = str(current or "").strip()
        found = False
        for value, label in pairs:
            combo.addItem(label, value)
            if value == cur or label == cur:
                found = True
        # current 不在候选里（例如字典外原值）→ 仍显示原值，并由调用方标黄待确认。
        if cur and not found:
            combo.addItem(cur, cur)
        combo.setCurrentText(cur)
        return combo

    def _make_code_combo(self, current: str) -> QComboBox:
        """Build a combined-label selector whose item data remains the bare code."""

        combo = QComboBox(self)
        combo.setEditable(True)
        combo.addItem("", "")
        cur = str(current or "").strip()
        selected = -1
        for code, display in self._codes:
            combo.addItem(display, code)
            if code == cur or display == cur:
                selected = combo.count() - 1
        if selected >= 0:
            combo.setCurrentIndex(selected)
        elif cur:
            combo.addItem(cur, cur)
            combo.setCurrentIndex(combo.count() - 1)
        else:
            combo.setCurrentIndex(0)
        return combo

    # ---- 工具栏动作 ------------------------------------------------------

    def _on_insert(self) -> None:
        self._append_row({"project": "", "code": "", "amount": 0.0, "location": ""})
        self._recompute_total()

    def _on_delete(self) -> None:
        rows = sorted({ix.row() for ix in self._table.selectedIndexes()}, reverse=True)
        # 没选中具体单元格时, 删当前行。
        if not rows and self._table.currentRow() >= 0:
            rows = [self._table.currentRow()]
        for row in rows:
            self._table.removeRow(row)
        self._recompute_total()

    def _on_reset(self) -> None:
        self._fill_rows(self._original_rows)
        self._recompute_total()

    # ---- 合计 / 配色 -----------------------------------------------------

    def _on_item_changed(self, item) -> None:
        if item is not None and item.column() == _COL_AMOUNT:
            self._recompute_total()

    def _row_code(self, row: int) -> str:
        w = self._table.cellWidget(row, _COL_CODE)
        if not isinstance(w, QComboBox):
            return ""
        text = str(w.currentText()).strip()
        index = w.currentIndex()
        if index >= 0 and text == str(w.itemText(index)).strip():
            return str(w.itemData(index) or "").strip()
        if text in self._code_by_display:
            return self._code_by_display[text]
        if text in self._matched_codes:
            return text
        return text

    def _row_project(self, row: int) -> str:
        w = self._table.cellWidget(row, _COL_PROJECT)
        return str(w.currentText()).strip() if isinstance(w, QComboBox) else ""

    def _row_amount(self, row: int) -> float:
        it = self._table.item(row, _COL_AMOUNT)
        return _to_float(it.text()) if it is not None else 0.0

    def _restyle_row(self, row: int) -> None:
        """空码行(交人工)标黄, 已配码行清常态。"""
        code = self._row_code(row)
        code_widget = self._table.cellWidget(row, _COL_CODE)
        canonical = self._display_by_code.get(code, "")
        if (
            canonical
            and isinstance(code_widget, QComboBox)
            and str(code_widget.currentText()).strip() != canonical
        ):
            code_widget.blockSignals(True)
            try:
                code_widget.setCurrentText(canonical)
            finally:
                code_widget.blockSignals(False)
        unmatched = not code or code not in self._matched_codes
        for col in range(self._table.columnCount()):
            cw = self._table.cellWidget(row, col)
            it = self._table.item(row, col)
            if unmatched:
                if it is not None:
                    it.setBackground(_OUT_OF_DICT_BG)
                if cw is not None:
                    cw.setStyleSheet("background-color:#fff3cd;")
            else:
                if it is not None:
                    it.setBackground(QColor(Qt.GlobalColor.transparent))
                if cw is not None:
                    cw.setStyleSheet("")

    def _recompute_total(self) -> None:
        """实时合计 Σ金额 vs 流程金额 + 重刷各行黄标。"""
        total = 0.0
        for row in range(self._table.rowCount()):
            total += self._row_amount(row)
            self._restyle_row(row)
        flow = self._flow_amount
        diff = round(total - flow, 2)
        if flow <= 0:
            self._lbl_total.setText(
                t("dlg.ai_cost.total.unknown").format(total=_fmt_amount(total))
            )
            self._lbl_total.setStyleSheet(f"color:{_OK_COLOR};")
        elif abs(diff) < 0.01:
            self._lbl_total.setText(
                t("dlg.ai_cost.total.match").format(flow=_fmt_amount(flow))
            )
            self._lbl_total.setStyleSheet(f"color:{_OK_COLOR}; font-weight:bold;")
        else:
            self._lbl_total.setText(
                t("dlg.ai_cost.total.diff").format(
                    total=_fmt_amount(total),
                    flow=_fmt_amount(flow),
                    diff=_fmt_amount(diff),
                )
            )
            self._lbl_total.setStyleSheet(f"color:{_WARN_COLOR}; font-weight:bold;")

    # ---- 结果 ------------------------------------------------------------

    def result_rows(self) -> list[dict]:
        """读表格当前值 → ``[{project, code, amount, location}]``(按表格顺序)。"""
        out: list[dict] = []
        for row in range(self._table.rowCount()):
            loc_item = self._table.item(row, _COL_LOCATION)
            out.append(
                {
                    "project": self._row_project(row),
                    "code": self._row_code(row),
                    "amount": self._row_amount(row),
                    "location": str(loc_item.text()).strip() if loc_item is not None else "",
                }
            )
        return out

    def _finish(self, outcome: str) -> None:
        self.outcome = outcome
        self.accept()
