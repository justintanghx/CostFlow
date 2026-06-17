"""核对结果弹窗(大改造III F·核对结果重做, owner 2026-06-15/16 详规) —— 专业表格 + 可编辑拆分。

渲染 ``review_result.ReviewResult``:
  一、文件分析结果(每个附件一块, 只读): 基本信息 + (5)AI读到的成本科目拆分 + (6)AI管理建议
       (按需点生成) + (7)识别小票表(序号/金额 + 一致性校验)
  二、与流程信息比对(只读, 参考): 收款单位 / 项目 / 总额 是否一致
  三、拆分编辑(★可编辑, 写回流程的就是这个): 项目 / Cost Code / 金额, ＋加行/－删行,
       底部实时 Σ拆分 vs 流程总额 —— 对不上标红、禁用「应用」(owner: 在弹窗里调平, 不往流程塞余额行)
  四、应用: 控制器据 ``split_rows()`` 替换流程拆分(先弹确认列出将删除的现有行)

owner 2026-06-16 铁律: 流程拆分行 = 一个项目 + 一个科目; Σ拆分必 = 流程总额(在此调平);
项目/Cost Code **复用现有 FilterDropdownEditor 搜索浮层**(不重复造轮子); 码只认科目释义字典。
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


def _money(x) -> str:
    try:
        return f"${float(x):,.2f}"
    except (TypeError, ValueError):
        return "—"


def _parse_amount(text):
    s = str(text or "").replace(",", "").replace("$", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _split_label(label: str):
    """ "26-05-0020 Rough Electrical Materials" → ("26-05-0020", "Rough Electrical Materials")。"""
    s = str(label or "").strip()
    if not s:
        return ("", "")
    parts = s.split(" ", 1)
    return (parts[0], parts[1] if len(parts) > 1 else "")


def _section_title(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet("font-size:14px; font-weight:600; color:#1f2937; margin-top:6px;")
    return lab


def _readonly_item(text, *, align_right: bool = False) -> QTableWidgetItem:
    it = QTableWidgetItem("" if text is None else str(text))
    it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
    if align_right:
        it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return it


def _fit_table(table: QTableWidget) -> None:
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    h = table.horizontalHeader().height() + 2
    for r in range(table.rowCount()):
        h += table.rowHeight(r) or 26
    table.setFixedHeight(h + 2)


class PickerButton(QPushButton):
    """搜索单选按钮: 点击弹 ``FilterDropdownEditor``(顶部搜索 + 单选浮层, 与网格同款)。

    复用现有选择器(owner: 不重复造轮子)。``items`` = [(value, display)]; ``value()`` 取选中值。
    """

    picked = pyqtSignal(str)

    def __init__(self, items, current="", placeholder="（点击选择）", parent=None):
        super().__init__(parent)
        self._opts: list[str] = []
        self._disp_to_val: dict[str, str] = {}
        self._val_to_disp: dict[str, str] = {}
        for val, disp in items or []:
            d = str(disp)
            self._opts.append(d)
            self._disp_to_val[d] = str(val)
            self._val_to_disp[str(val)] = d
        self._val = ""
        self._placeholder = placeholder
        self.setStyleSheet("QPushButton{text-align:left; padding:2px 8px;}")
        self.clicked.connect(self._open)
        self.set_value(current)

    def set_value(self, val) -> None:
        self._val = str(val or "")
        self.setText(self._val_to_disp.get(self._val, self._placeholder))

    def value(self) -> str:
        return self._val

    def display(self) -> str:
        return self._val_to_disp.get(self._val, "")

    def _open(self) -> None:
        from costflow.views.grid import FilterDropdownEditor

        popup = FilterDropdownEditor(self._opts, self._val_to_disp.get(self._val, ""), self)
        popup.setWindowFlags(Qt.WindowType.Popup)
        popup.setMinimumWidth(max(self.width(), 340))
        popup.list_item_clicked.connect(lambda p=popup: self._pick(p))
        popup.move(self.mapToGlobal(self.rect().bottomLeft()))
        popup.show()
        line = popup.findChild(QLineEdit)
        if line is not None:
            line.setFocus()

    def _pick(self, popup) -> None:
        val = self._disp_to_val.get(popup.currentText(), "")
        popup.close()
        popup.deleteLater()
        if val:
            self.set_value(val)
            self.picked.emit(val)


class DocAnalysisDialog(QDialog):
    """核对结果(新版): 一文件分析 / 二比对(只读) / 三拆分编辑(可编辑) / 四应用。

    ``result``: ReviewResult。``projects``: [(pid, name)]。``cost_codes``: [(code, "code 英文名")]。
    ``flow_total``: 流程总额(Σ 校验锚)。``default_project``: 新行默认项目 pid(AI/流程的项目)。
    ``advice_provider``: (6)建议按需生成回调。
    """

    def __init__(
        self,
        parent=None,
        *,
        result=None,
        labels=None,
        advice_provider=None,
        projects=None,
        cost_codes=None,
        flow_total=None,
        default_project="",
    ):
        super().__init__(parent)
        self._result = result
        self._labels = dict(labels or {})
        self._advice_provider: Callable | None = advice_provider
        self._projects = list(projects or [])
        self._code_items = [(c, f"{c} {d}".strip()) for c, d in (cost_codes or [])]
        self._flow_total = None if flow_total is None else round(float(flow_total), 2)
        self._default_project = str(default_project or "")
        self._rows: list[tuple] = []  # (project_btn, code_btn, amount_edit)
        self._applied = False
        rid = getattr(result, "record_id", -1)
        name = self._labels.get(rid) or self._labels.get(str(rid)) or f"流程 {rid}"
        self.setWindowTitle(f"核对结果 — {name}")
        self.setMinimumSize(860, 680)
        self._build()

    # ---- 构建 ----
    def _build(self):
        outer = QVBoxLayout(self)
        intro = QLabel(
            "金额由软件代码核对；成本科目码与释义取自科目释义字典。下方「拆分编辑」是要写回本流程的内容，"
            "可加行/删行/改项目/改科目/改金额；拆分合计必须等于流程总额才能应用（紫色标记、可撤销）。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#6b7280; font-size:12px;")
        outer.addWidget(intro)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        self._body = QVBoxLayout(body)
        self._body.setSpacing(10)

        self._body.addWidget(_section_title("一、文件分析结果"))
        for fa in getattr(self._result, "files", []) or []:
            self._add_file_block(fa)

        cons = getattr(self._result, "consistency", []) or []
        if cons:
            self._body.addWidget(_section_title("二、与流程信息比对（参考）"))
            self._add_consistency_table(cons)

        self._body.addWidget(
            _section_title("三、拆分编辑（写回本流程：一行 = 一个项目 + 一个科目）")
        )
        self._add_split_editor()

        self._body.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self._footer = QLabel("")
        self._footer.setStyleSheet("font-size:13px; font-weight:600;")
        outer.addWidget(self._footer)

        bb = QDialogButtonBox(self)
        self._btn_apply = QPushButton("应用勾选写回", self)
        self._btn_apply.setDefault(True)
        self._btn_apply.clicked.connect(self._on_apply)
        bb.addButton(self._btn_apply, QDialogButtonBox.ButtonRole.AcceptRole)
        btn_close = QPushButton("关闭", self)
        btn_close.clicked.connect(self.reject)
        bb.addButton(btn_close, QDialogButtonBox.ButtonRole.RejectRole)
        outer.addWidget(bb)
        self._recompute()

    # ---- 一、文件分析(只读) ----
    def _add_file_block(self, fa):
        name = QLabel(f"文件：{getattr(fa, 'file_name', '')}")
        name.setStyleSheet("font-size:12px; color:#374151; font-weight:600; margin-top:4px;")
        self._body.addWidget(name)
        # 「读取方式」单独一整行: 自动换行 + 可选中复制 + 配色(云端=绿 / 本地或失败=红)。表格单元格
        # 装不下长错误、又不让拉宽/悬停(owner 反馈)→ 直接全宽铺开, 完整错误(如 502 详情)一眼可见、可复制。
        rs = str(getattr(fa, "read_source", "") or "（未知）")
        rs_lbl = QLabel(f"读取方式：{rs}")
        rs_lbl.setWordWrap(True)
        rs_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rs_lbl.setStyleSheet(
            "font-size:12px; padding:6px; border-radius:4px; margin:2px 0; "
            + (
                "color:#047857; background:#ECFDF5;"
                if rs.startswith("云端")
                else "color:#8a1f11; background:#FDECEA;"
            )
        )
        self._body.addWidget(rs_lbl)
        info = QTableWidget(4, 2)
        info.setHorizontalHeaderLabels(["项目", "值"])
        for r, (k, v) in enumerate(
            [
                ("项目名称", getattr(fa, "project", "") or "—"),
                ("收款单位", getattr(fa, "payee", "") or "—"),
                ("文件类型", getattr(fa, "doc_type", "") or "—"),
                ("文件金额", _money(getattr(fa, "total", None))),
            ]
        ):
            info.setItem(r, 0, _readonly_item(k))
            info.setItem(r, 1, _readonly_item(v))
        _fit_table(info)
        self._body.addWidget(info)

        splits = list(getattr(fa, "cost_splits", []) or [])
        cap = QLabel("AI 读到的成本科目拆分（来自科目释义字典，仅供参考；以下方「拆分编辑」为准）")
        cap.setStyleSheet("font-size:12px; color:#6b7280;")
        self._body.addWidget(cap)
        st = QTableWidget(len(splits), 3)
        st.setHorizontalHeaderLabels(["成本科目码", "名称", "金额"])
        for r, (label, amt) in enumerate(splits):
            code, desc = _split_label(label)
            st.setItem(r, 0, _readonly_item(code))
            st.setItem(r, 1, _readonly_item(desc))
            st.setItem(r, 2, _readonly_item(_money(amt), align_right=True))
        _fit_table(st)
        self._body.addWidget(st)

        self._add_raw_lines_block(fa)
        self._add_advice_block(fa)
        self._add_receipts_block(fa)

    def _add_raw_lines_block(self, fa):
        """(8) AI 读到的明细行透视(owner 2026-06-18): 逐行 商品 + 金额 → 配到的码 + 来源。

        让 owner 一眼看清"AI 到底读出了什么、每行配到哪个码、是 AI 对释义还是本地兜底还是没认出"。
        可选中复制、描述自动换行(owner 反馈: 表格要能看清/能选)。
        """
        raw = list(getattr(fa, "raw_lines", []) or [])
        if not raw:
            return
        cap = QLabel("AI 读到的明细行（逐行：读出的商品 + 金额 → 配到的成本科目；“未识别”交人工填）")
        cap.setStyleSheet("font-size:12px; color:#6b7280; margin-top:6px;")
        self._body.addWidget(cap)
        t = QTableWidget(len(raw), 4)
        t.setHorizontalHeaderLabels(["明细描述", "金额", "配到的成本科目", "来源"])
        t.setWordWrap(True)
        for r, (desc, amt, label, src) in enumerate(raw):
            t.setItem(r, 0, _readonly_item(desc))
            t.setItem(r, 1, _readonly_item(_money(amt), align_right=True))
            t.setItem(r, 2, _readonly_item(label or "—"))
            src_item = _readonly_item(src or "—")
            if src == "AI 对释义":
                src_item.setForeground(QColor("#047857"))  # 绿: AI 按释义配中
            elif src == "未识别":
                src_item.setForeground(QColor("#b45309"))  # 琥珀: 交人工
            t.setItem(r, 3, src_item)
        t.verticalHeader().setVisible(False)
        t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        t.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)  # owner: 要能选中看/复制
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)  # 描述占大头
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        t.resizeRowsToContents()
        h = hh.height() + 2
        for r in range(t.rowCount()):
            h += t.rowHeight(r) or 26
        if h + 2 > 300:  # 行多 → 限高 + 给滚动条(否则弹窗无限长)
            t.setFixedHeight(300)
            t.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            t.setFixedHeight(h + 2)
            t.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body.addWidget(t)

    def _add_advice_block(self, fa):
        row = QHBoxLayout()
        cap = QLabel("AI 管理建议")
        cap.setStyleSheet("font-size:12px; color:#6b7280;")
        row.addWidget(cap)
        row.addStretch(1)
        adv = QLabel(getattr(fa, "advice", "") or "（点右侧按钮生成，避免不必要的用量）")
        adv.setWordWrap(True)
        adv.setStyleSheet("font-size:12px; color:#374151; background:#f9fafb; padding:6px 8px;")
        if self._advice_provider is not None and not getattr(fa, "advice", ""):
            btn = QPushButton("生成 AI 管理建议", self)

            def _gen(_=False, fa=fa, adv=adv, btn=btn):
                btn.setEnabled(False)
                btn.setText("生成中…")
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                try:
                    text = self._advice_provider(fa) or ""
                except Exception:  # noqa: BLE001
                    text = ""
                finally:
                    QApplication.restoreOverrideCursor()
                adv.setText(text or "（未生成，可能未登录或网络不可用）")
                btn.setText("重新生成" if text else "生成 AI 管理建议")
                btn.setEnabled(True)

            btn.clicked.connect(_gen)
            row.addWidget(btn)
        self._body.addLayout(row)
        self._body.addWidget(adv)

    def _add_receipts_block(self, fa):
        amts = list(getattr(fa, "receipt_amounts", []) or [])
        if not amts:
            return
        cap = QLabel("识别小票数量（校验识别可信度）")
        cap.setStyleSheet("font-size:12px; color:#6b7280;")
        self._body.addWidget(cap)
        rt = QTableWidget(len(amts) + 1, 2)
        rt.setHorizontalHeaderLabels(["序号", "单张金额"])
        for r, a in enumerate(amts):
            rt.setItem(r, 0, _readonly_item(str(r + 1)))
            rt.setItem(r, 1, _readonly_item(_money(a), align_right=True))
        cnt = getattr(fa, "receipt_count", None) or len(amts)
        rt.setItem(len(amts), 0, _readonly_item(f"合计（{cnt} 张）"))
        rt.setItem(
            len(amts), 1, _readonly_item(_money(getattr(fa, "receipts_sum", 0.0)), align_right=True)
        )
        _fit_table(rt)
        self._body.addWidget(rt)
        ok = getattr(fa, "receipts_consistent", None)
        if ok is True:
            txt, color = "各张小票合计与文件金额一致，识别结果可信。", "#047857"
        elif ok is False:
            txt, color = (
                f"各张小票合计 {_money(getattr(fa, 'receipts_sum', 0.0))} 与文件金额 "
                f"{_money(getattr(fa, 'total', None))} 不一致，建议人工复核。",
                "#b45309",
            )
        else:
            txt, color = "", ""
        if txt:
            status = QLabel(txt)
            status.setWordWrap(True)
            status.setStyleSheet(f"font-size:12px; color:{color};")
            self._body.addWidget(status)

    def _add_consistency_table(self, cons):
        ct = QTableWidget(len(cons), 4)
        ct.setHorizontalHeaderLabels(["比对项", "文件识别值", "流程现有值", "是否一致"])
        for r, c in enumerate(cons):
            ct.setItem(r, 0, _readonly_item(getattr(c, "field_name", "")))
            ct.setItem(r, 1, _readonly_item(getattr(c, "file_value", "")))
            ct.setItem(r, 2, _readonly_item(getattr(c, "flow_value", "")))
            ok = getattr(c, "ok", False)
            it = _readonly_item("一致" if ok else "不一致")
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it.setForeground(Qt.GlobalColor.darkGreen if ok else Qt.GlobalColor.darkYellow)
            ct.setItem(r, 3, it)
        _fit_table(ct)
        self._body.addWidget(ct)

    # ---- 三、拆分编辑(可编辑) ----
    def _add_split_editor(self):
        self._tbl = QTableWidget(0, 4)
        self._tbl.setHorizontalHeaderLabels(["项目", "成本科目（Cost Code）", "金额", "操作"])
        hh = self._tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._tbl.verticalHeader().setVisible(False)
        self._tbl.setMinimumHeight(180)
        self._body.addWidget(self._tbl)

        bar = QHBoxLayout()
        add = QPushButton("＋ 加一行", self)
        add.clicked.connect(lambda: self._add_split_row())
        bar.addWidget(add)
        bar.addStretch(1)
        self._body.addLayout(bar)

        # 预填: 各文件 AI 读到的拆分(默认项目 = AI/流程项目)。
        for fa in getattr(self._result, "files", []) or []:
            for label, amt in getattr(fa, "cost_splits", []) or []:
                code, _desc = _split_label(label)
                self._add_split_row(self._default_project, code, amt)
        if not self._rows:
            self._add_split_row(self._default_project, "", None)

    def _add_split_row(self, project="", code="", amount=None):
        r = self._tbl.rowCount()
        self._tbl.insertRow(r)
        proj = PickerButton(self._projects, project or self._default_project, "（选择项目）", self)
        proj.picked.connect(lambda *_: self._recompute())
        self._tbl.setCellWidget(r, 0, proj)
        cc = PickerButton(self._code_items, code, "（选择 Cost Code）", self)
        cc.picked.connect(lambda *_: self._recompute())
        self._tbl.setCellWidget(r, 1, cc)
        amt = QLineEdit(self)
        amt.setPlaceholderText("0.00")
        amt.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if amount is not None:
            amt.setText(f"{float(amount):.2f}")
        amt.textChanged.connect(lambda *_: self._recompute())
        self._tbl.setCellWidget(r, 2, amt)
        rm = QPushButton("－ 删除", self)
        rm.clicked.connect(lambda *_a, w=proj: self._remove_split_row(w))
        self._tbl.setCellWidget(r, 3, rm)
        self._rows.append((proj, cc, amt))
        self._tbl.setRowHeight(r, 34)
        self._recompute()

    def _remove_split_row(self, project_btn):
        for i, (proj, _cc, _amt) in enumerate(self._rows):
            if proj is project_btn:
                self._rows.pop(i)
                self._tbl.removeRow(i)
                break
        self._recompute()

    def _recompute(self):
        if not hasattr(self, "_btn_apply") or not hasattr(self, "_footer"):
            return  # 构建期(footer/按钮还没建)预填行会触发, 跳过; _build 末尾再算一次
        total = 0.0
        for _proj, _cc, amt in self._rows:
            v = _parse_amount(amt.text())
            if v is not None:
                total += v
        total = round(total, 2)
        if self._flow_total is None:
            self._footer.setText(f"拆分合计 = {_money(total)}（流程总额未知，无法自动校验）")
            self._footer.setStyleSheet("font-size:13px; font-weight:600; color:#6b7280;")
            self._btn_apply.setEnabled(True)
            return
        diff = round(total - self._flow_total, 2)
        if abs(diff) <= 0.005:
            self._footer.setText(
                f"拆分合计 {_money(total)} ＝ 流程总额 {_money(self._flow_total)} ✓ 可应用"
            )
            self._footer.setStyleSheet("font-size:13px; font-weight:600; color:#047857;")
            self._btn_apply.setEnabled(True)
        else:
            self._footer.setText(
                f"拆分合计 {_money(total)} ≠ 流程总额 {_money(self._flow_total)}"
                f"（差 {_money(diff)}）— 请调平后再应用"
            )
            self._footer.setStyleSheet("font-size:13px; font-weight:600; color:#b91c1c;")
            self._btn_apply.setEnabled(False)

    # ---- 应用 ----
    def _on_apply(self):
        self._applied = True
        self.accept()

    def split_rows(self):
        """编辑后的拆分 [(project_pid, project_name, code, amount), …](供控制器替换写回)。"""
        out = []
        for proj, cc, amt in self._rows:
            v = _parse_amount(amt.text())
            code = cc.value()
            if not code or v is None:
                continue
            out.append((proj.value(), proj.display(), code, round(v, 2)))
        return out

    @property
    def applied(self) -> bool:
        return self._applied
