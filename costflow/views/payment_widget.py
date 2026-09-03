"""付款视角复合控件 —— 大改造III C1d。

一个 QTabWidget: 第一个标签「汇总」(所有项目并成一张表), 其后每个项目一个标签。每个标签上半部是
按月时间轴表(Cost Code / 描述 / 累计已付款 / 各月支付额), 下半部是柱状+折线图。

表用轻量 QTableView + QStandardItemModel(只读展示); 图用 payment_chart(matplotlib, 优雅降级)。
预算/动态成本两列(需走科目视角口径)留待控制器接线步骤补充。纯展示控件, 可冒烟测试。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableView,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import t_for_language as _ui_t_for_language

from ..services.payment_timeline import (
    GRANULARITIES,
    GRANULARITY_LABELS,
    MonthlyPaymentTimeline,
    merge_timelines,
    period_label_for_language,
)
from .payment_chart import payment_chart_widget
from .payment_view import (
    build_payment_columns,
    build_payment_rows,
    is_payment_total_row,
    payment_column_title_for_language,
    payment_filtered_total_cells,
)
from .table_column_filter import PINNED_TOTAL_ROW_ROLE, attach_excel_column_filter

SUMMARY_TAB_LABEL = "汇总"
PAYMENT_TOTAL_ROW_ROLE = PINNED_TOTAL_ROW_ROLE


def _merge_amounts(amounts_by_project: dict) -> dict:
    """跨项目把科目口径金额按 Cost Code 相加(汇总标签的预算/动态成本列)。"""

    own_keys = ("budget", "incurred", "unincurred", "dynamic")
    display_keys = (
        "budget_display",
        "unincurred_display",
        "dynamic_display",
        "overrun_display",
        "surplus_display",
    )
    out: dict = {}
    for amounts in (amounts_by_project or {}).values():
        for code, rec in (amounts or {}).items():
            o = out.setdefault(code, {"desc": rec.get("desc", "")})
            for key in own_keys:
                if key in rec:
                    o[key] = float(o.get(key) or 0.0) + float(rec.get(key) or 0.0)
            for key in display_keys:
                if key not in rec:
                    continue
                value = rec.get(key)
                if value is not None:
                    o[key] = float(o.get(key) or 0.0) + float(value)
                elif key not in o:
                    # None-aware: all-project None stays blank; a later numeric
                    # project promotes the merged fact to its numeric sum.
                    o[key] = None
            if "has_budget" in rec:
                o["has_budget"] = bool(o.get("has_budget")) or bool(rec.get("has_budget"))
            if "has_budget_display" in rec:
                o["has_budget_display"] = bool(o.get("has_budget_display")) or bool(
                    rec.get("has_budget_display")
                )
            if not o.get("desc"):
                o["desc"] = rec.get("desc", "")
    return out


class PaymentViewWidget(QWidget):
    """付款视角: 汇总 + 各项目子标签, 每标签 = 按月表 + 柱线图; 顶部可切时间粒度。"""

    MAX_PROJECT_TABS = 24  # 防止项目过多时建几百个表+图卡死; 超出请用项目筛选

    def _project_or_portfolio_total(self, totals: dict, project_id: str):
        """Resolve a project anchor, or sum project anchors for the summary tab."""
        if project_id in (totals or {}):
            return totals[project_id]
        timelines = (getattr(self, "_loaded", None) or ({}, {}, {}))[0]
        if len(timelines or {}) > 1 and project_id not in timelines:
            values = [totals[pid] for pid in timelines if pid in (totals or {})]
            return sum(values) if values else None
        return None

    # 时间粒度切换(月/周/半月/季度); 控制器据此按新粒度重新聚合。
    granularity_changed = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        from costflow.services.i18n import t

        # 顶部粒度切换栏。
        bar = QHBoxLayout()
        bar.setContentsMargins(6, 2, 6, 2)
        self._gran_label = QLabel(t("wd.payment.gran_label"))
        bar.addWidget(self._gran_label)

        self._granularity_combo = QComboBox(self)
        for g in GRANULARITIES:
            self._granularity_combo.addItem(t(f"gran.{g}", GRANULARITY_LABELS.get(g, g)), g)
        self._granularity_combo.currentIndexChanged.connect(self._on_granularity_changed)
        bar.addWidget(self._granularity_combo)
        # 条 2: WPS 式快速跳转——项目标签太多时, 弹可搜索清单跳到目标项目。
        self._btn_jump = QPushButton(t("wd.payment.jump"), self)
        self._btn_jump.setObjectName("payment_jump_project")
        self._btn_jump.setProperty("costflow_action_id", "payment.jump_project")
        self._btn_jump.setToolTip(t("wd.payment.jump_tip"))
        self._btn_jump.clicked.connect(self._on_jump_clicked)
        bar.addWidget(self._btn_jump)
        bar.addStretch(1)
        layout.addLayout(bar)
        self._tabs = QTabWidget(self)
        self._tabs.setDocumentMode(True)
        layout.addWidget(self._tabs)
        # 最近一次 load 的数据(供「所见即所得」导出复用)。
        self._loaded: tuple[dict, dict, dict] = ({}, {}, {})
        self._amounts_by_project: dict = {}
        self._budget_total_by_project: dict = {}  # {pid: 项目预算工作簿合计(锚)}, 付款合计预算与科目同源
        self._incurred_total_by_project: dict = {}  # {pid: 承诺口径已发生(锚)}, 付款合计已发生与状态栏同源
        self._combined_by_code: dict = {}  # {code: "码␠英文描述"}; retranslate 重载时保留
        self._all_codes: list = []  # 整套科目释义的码(字典顺序), 上表按此排全套科目(科目视角口径)
        # 大改造III Stage2c: 各表左上角只加「行」折叠(列由现有 月/周/半月/季度 粒度管, owner)。
        self._payment_row_level = 4  # 行层级(全展开默认), 重 load/切粒度时保持
        self._payment_corners: list = []  # 保活 TableOutlineCorner
        self.retranslate()  # 按当前语言渲染粒度标签(req#4 E-M4)

    def retranslate(self) -> None:
        """Update visible chrome in place without reloading payment data."""
        from costflow.services.i18n import current_language, t

        self._gran_label.setText(t("wd.payment.gran_label"))
        # 粒度下拉项按当前语言重设(userData=g 不变, 仅显示文字)。
        for i in range(self._granularity_combo.count()):
            g = self._granularity_combo.itemData(i)
            self._granularity_combo.setItemText(i, t(f"gran.{g}", GRANULARITY_LABELS.get(g, g)))
        lang = current_language()
        self._btn_jump.setText(t("wd.payment.jump"))
        self._btn_jump.setToolTip(t("wd.payment.jump_tip"))
        timelines, _desc, _names = self._loaded
        if not timelines:
            if self._tabs.count():
                self._tabs.setTabText(0, t("view.payment"))
            return
        if len(timelines) > 1 and self._tabs.count():
            self._tabs.setTabText(0, t("wd.payment.summary_tab"))
        for i in range(self._tabs.count()):
            self._retranslate_tab_content(i, lang)
        for corner in self._payment_corners:
            if hasattr(corner, "retranslate"):
                corner.retranslate()

    def current_granularity(self) -> str:
        return self._granularity_combo.currentData() or "month"

    def summary_text(self) -> str:
        """底部「当前展示」状态文案(付款视角自己的口径, 替代误导性的「流程 0」)。

        付款视角是 widget 视图、不走主 Grid → 主网格 summary 读不到数据会显示全 0; 这里给出
        项目数/Cost Code 数/累计已付款/当前时间粒度, 让 owner 看到真实汇总。
        """
        from costflow.services.i18n import current_language

        return self._summary_text_for_language(current_language())

    def _on_granularity_changed(self, _index: int) -> None:
        self.granularity_changed.emit(self.current_granularity())

    def tab_labels(self) -> list[str]:
        return [self._tabs.tabText(i) for i in range(self._tabs.count())]

    def _summary_text_for_language(self, language: str) -> str:
        from costflow.services.i18n import t_for_language

        timelines, _desc, _names = self._loaded
        if not timelines:
            return _ui_t_for_language("ui.chrome.payments_no_payment_data_is_available_in_the_current_scope_select_projects_that_contain_payment_data", language)
        merged = merge_timelines(timelines, granularity=self.current_granularity())
        paid = sum(float(v or 0.0) for v in merged.code_total.values())
        gran = t_for_language(
            f"gran.{self.current_granularity()}",
            language,
            GRANULARITY_LABELS.get(self.current_granularity(), "月"),
        )
        return t_for_language("wd.payment.summary_status", language).format(
            project_count=len(timelines),
            code_count=len(merged.by_code),
            paid=paid,
            granularity=gran,
        )

    def _tab_timeline(self, index: int) -> MonthlyPaymentTimeline | None:
        timelines, _desc, _names = self._loaded
        items = list(timelines.items())[: self.MAX_PROJECT_TABS]
        if not items:
            return None
        if len(items) > 1:
            if index == 0:
                return merge_timelines(timelines, granularity=self.current_granularity())
            data_index = index - 1
        else:
            data_index = index
        if 0 <= data_index < len(items):
            return items[data_index][1]
        return None

    def _retranslate_tab_content(self, index: int, language: str) -> None:
        from PyQt6.QtWidgets import QLabel, QTableView

        from costflow.services.i18n import t_for_language

        from .payment_chart import monthly_totals

        timelines, _desc, _names = self._loaded
        page = self._tabs.widget(index)
        if page is None:
            return
        table = page.findChild(QTableView)
        if table is not None:
            self._retranslate_table_view(table, self._tab_timeline(index), language)
        placeholder = page if isinstance(page, QLabel) else None
        if placeholder is not None:
            role = placeholder.property("i18n_role")
            if role == "overflow":
                placeholder.setText(
                    t_for_language("wd.payment.overflow_note", language).format(
                        total=len(timelines),
                        limit=self.MAX_PROJECT_TABS,
                    )
                )
                self._tabs.setTabText(index, t_for_language("wd.payment.more_tab", language))
            else:
                placeholder.setText(
                    _ui_t_for_language("ui.chrome.charts_require_matplotlib_run_pip_install_matplotlib", language)
                )
            return
        chart = None
        lay = page.layout() if hasattr(page, "layout") else None
        if lay is not None and lay.count() >= 2:
            item = lay.itemAt(1)
            chart = item.widget() if item is not None else None
        timeline = self._tab_timeline(index)
        if chart is None or timeline is None:
            return
        if hasattr(chart, "figure") and getattr(chart.figure, "axes", None):
            from costflow.services.i18n import t_for_language

            months, _totals = monthly_totals(timeline)
            period = t_for_language(
                f"gran.{self.current_granularity()}",
                language,
                GRANULARITY_LABELS.get(self.current_granularity(), "月"),
            )
            ax = chart.figure.axes[0]
            ax.set_title(t_for_language("wd.payment.chart_title", language).format(p=period))
            legend = ax.get_legend()
            if legend is not None:
                texts = legend.get_texts()
                if texts:
                    texts[0].set_text(
                        t_for_language("wd.payment.chart_legend_bar", language).format(p=period)
                    )
                if len(texts) > 1:
                    texts[1].set_text(t_for_language("wd.payment.chart_legend_line", language))
            if months:
                ax.set_xticklabels(
                    [
                        period_label_for_language(
                            month, self.current_granularity(), language
                        )
                        for month in months
                    ],
                    rotation=45,
                    ha="right",
                    fontsize=8,
                )
            chart.draw_idle()
        elif isinstance(chart, QLabel):
            chart.setText(
                _ui_t_for_language(
                    "ui.chrome.charts_require_matplotlib_run_pip_install_matplotlib",
                    language,
                )
            )

    def _retranslate_table_view(
        self, view: QTableView, timeline: MonthlyPaymentTimeline | None, language: str
    ) -> None:
        model = view.model()
        if model is None or timeline is None:
            return
        while hasattr(model, "sourceModel") and model.sourceModel() is not None:
            model = model.sourceModel()
        cols = build_payment_columns(
            timeline.months, language=language, granularity=self.current_granularity()
        )
        model.setHorizontalHeaderLabels(
            [payment_column_title_for_language(c, language) for c in cols]
        )
        last = model.rowCount() - 1
        if last >= 0:
            first = model.item(last, 0)
            if first is not None and bool(first.data(PAYMENT_TOTAL_ROW_ROLE)):
                first.setText(_ui_t_for_language("grid.column.collapsed_total", language))

    def _on_jump_clicked(self) -> None:
        """条 2: WPS 式快速跳转——弹可搜索项目清单, 选中即跳到该项目标签。"""
        from PyQt6.QtWidgets import QDialog, QMessageBox

        from costflow.services.i18n import t
        from costflow.views.project_picker_dialog import ProjectPickerDialog

        projects = []
        timelines, _desc, _names = self._loaded
        has_summary = len(timelines) > 1
        for i in range(self._tabs.count()):
            label = self._tabs.tabText(i)
            page = self._tabs.widget(i)
            is_overflow = isinstance(page, QLabel) and page.property("i18n_role") == "overflow"
            if (has_summary and i == 0) or is_overflow:
                continue
            projects.append({"pid": label, "name": label, "project_type": "", "cost_owner": ""})
        if not projects:
            QMessageBox.information(
                self,
                t("wd.payment.jump_empty_title"),
                t("wd.payment.jump_empty_body"),
            )
            return
        dlg = ProjectPickerDialog(
            projects,
            multi=False,
            title=t("wd.payment.jump_dialog_title"),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            ids = dlg.selected_ids()
            if ids:
                for i in range(self._tabs.count()):
                    if self._tabs.tabText(i) == ids[0]:
                        self._tabs.setCurrentIndex(i)
                        break

    def load(
        self,
        timelines: dict[str, MonthlyPaymentTimeline],
        *,
        desc_by_code: dict[str, str] | None = None,
        project_names: dict[str, str] | None = None,
        amounts_by_project: dict[str, dict] | None = None,
        combined_by_code: dict[str, str] | None = None,
        all_codes: list[str] | None = None,
        budget_total_by_project: dict[str, float] | None = None,
        incurred_total_by_project: dict[str, float] | None = None,
    ) -> None:
        """用 {project_id: 时间轴} 重建所有标签(汇总在最前)。

        ``amounts_by_project`` = ``{project_id: {code: {budget,dynamic,desc}}}``(科目口径),
        给每标签的预算/动态成本列; 汇总标签按码跨项目相加。
        ``combined_by_code`` = ``{code: "code␠英文描述"}``(item6): Code 列显 combined, 与科目视角一致。
        ``all_codes`` = 整套科目释义的码(字典顺序): 上表按此排全套科目(没金额的也显示空), 与科目视角口径一致。
        owner 2026-06-15。``combined_by_code``/``all_codes`` 缺省(如切语言 retranslate 重载)时保留上次值。
        """
        from costflow.services.i18n import t

        self._loaded = (timelines, desc_by_code or {}, project_names or {})
        self._amounts_by_project = amounts_by_project or {}
        if budget_total_by_project is not None:
            self._budget_total_by_project = budget_total_by_project
        if incurred_total_by_project is not None:
            self._incurred_total_by_project = incurred_total_by_project
        if combined_by_code is not None:
            self._combined_by_code = combined_by_code
        if all_codes is not None:
            self._all_codes = all_codes
        self._payment_corners = []  # 重建标签前清掉旧角落控件(防累积)
        self._tabs.clear()
        if not timelines:
            placeholder = QLabel(t("wd.payment.placeholder"), self)
            placeholder.setStyleSheet("color:#9aa0a6; padding:16px;")
            self._tabs.addTab(placeholder, t("view.payment"))
            return
        items = list(timelines.items())
        # #8(owner 2026-06-18): 单项目时去掉「汇总」标签——只有一个项目无可汇总, 汇总=该项目本身, 标签冗余。
        # 多项目才加汇总标签(跨项目按码相加)。
        if len(items) > 1:
            merged = merge_timelines(timelines, granularity=self.current_granularity())
            merged_amounts = _merge_amounts(self._amounts_by_project)
            self._tabs.addTab(
                self._make_tab(merged, desc_by_code, merged_amounts), t("wd.payment.summary_tab")
            )
        for pid, tl in items[: self.MAX_PROJECT_TABS]:
            label = (project_names or {}).get(pid, pid)
            self._tabs.addTab(
                self._make_tab(tl, desc_by_code, self._amounts_by_project.get(pid)), label
            )
        if len(items) > self.MAX_PROJECT_TABS:
            note = QLabel(
                t("wd.payment.overflow_note").format(
                    total=len(items),
                    limit=self.MAX_PROJECT_TABS,
                ),
                self,
            )
            note.setWordWrap(True)
            note.setStyleSheet("color:#b06000; padding:16px;")
            note.setProperty("i18n_role", "overflow")
            self._tabs.addTab(note, t("wd.payment.more_tab"))

    def clear_authoritative(self) -> None:
        """Drop all payment data retained from a rejected cloud revision."""
        self.load(
            {},
            desc_by_code={},
            project_names={},
            amounts_by_project={},
            combined_by_code={},
            all_codes=[],
            budget_total_by_project={},
            incurred_total_by_project={},
        )

    def _make_tab(
        self,
        timeline: MonthlyPaymentTimeline,
        desc_by_code: dict[str, str] | None,
        amounts_by_code: dict[str, dict] | None = None,
    ) -> QWidget:
        page = QWidget(self)
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        v.addWidget(self._make_table(timeline, desc_by_code, amounts_by_code), 3)
        v.addWidget(payment_chart_widget(timeline, page, self.current_granularity()), 2)
        return page

    def _make_table(
        self,
        timeline: MonthlyPaymentTimeline,
        desc_by_code: dict[str, str] | None,
        amounts_by_code: dict[str, dict] | None = None,
    ) -> QTableView:
        cols = build_payment_columns(
            timeline.months, granularity=self.current_granularity()
        )
        # 付款合计预算用项目预算工作簿合计(锚, 与科目 footer 同源); 汇总标签的合并时间轴查不到 pid →
        # None 退回叶子去重和。
        _pid = getattr(timeline, "project_id", "") or ""
        budget_total = self._project_or_portfolio_total(
            self._budget_total_by_project, _pid
        )
        # 已发生锚 = 该项目承诺口径(与状态栏/科目同源); 汇总标签(合并时间轴无 pid)→ 各项目之和。
        incurred_total = self._project_or_portfolio_total(
            self._incurred_total_by_project, _pid
        )
        rows = build_payment_rows(
            timeline,
            desc_by_code,
            amounts_by_code,
            getattr(self, "_combined_by_code", None),
            getattr(self, "_all_codes", None),  # 整套科目释义口径(与科目视角一致)
            budget_total=budget_total,
            incurred_total=incurred_total,
        )
        model = QStandardItemModel(len(rows), len(cols), self)
        model._costflow_rows = rows
        model._costflow_columns = cols
        model._costflow_view_key = "payment"
        from costflow.services.i18n import current_language

        language = current_language()
        model.setHorizontalHeaderLabels(
            [payment_column_title_for_language(c, language) for c in cols]
        )
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        from PyQt6.QtGui import QBrush, QColor

        total_bg = QBrush(QColor("#eef2f7"))  # 条18: 底部合计行浅灰底 + 加粗
        for r, row in enumerate(rows):
            is_total = is_payment_total_row(row)
            # owner 2026-06-15: 上表配色与科目视角一致——按 Cost Code 层级上底色(GridRow.background)。
            _bg = getattr(row, "background", None)
            row_bg = QBrush(QColor(_bg)) if _bg and _bg != "#FFFFFF" else None
            for c, col in enumerate(cols):
                item = QStandardItem(str(row.cells.get(col.key, "")))
                item.setEditable(False)
                if col.align == "right":
                    item.setTextAlignment(right)
                if is_total:
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
                    item.setBackground(total_bg)
                    item.setData(True, PAYMENT_TOTAL_ROW_ROLE)
                elif row_bg is not None:
                    item.setBackground(row_bg)
                model.setItem(r, c, item)
        view = QTableView(self)
        # 每列筛选(item5): 点列头弹**与科目视角完全一致**的 ExcelHeaderMenu(排序+勾选+文本+数值+颜色)。
        proxy = attach_excel_column_filter(view, model)
        total_row = next(
            (index for index, row in enumerate(rows) if is_payment_total_row(row)),
            -1,
        )
        initial_total = dict(rows[total_row].cells) if total_row >= 0 else {}

        def _refresh_filtered_total(source_rows) -> None:
            if total_row < 0:
                return
            cells = (
                payment_filtered_total_cells(
                    [rows[index] for index in source_rows if 0 <= index < len(rows)],
                    cols,
                )
                if proxy.has_row_filter()
                else initial_total
            )
            for column_index, column in enumerate(cols):
                if not bool(getattr(column, "is_amount", False)):
                    continue
                item = model.item(total_row, column_index)
                if item is not None:
                    item.setText(str(cells.get(column.key, "")))

        proxy.visibleBusinessRowsChanged.connect(_refresh_filtered_total)
        # 按层级底色后不再要斑马纹(否则与层级色相互干扰), 与科目视角一致。
        view.setAlternatingRowColors(False)
        # owner 2026-06-26 (560 后续): 单元格区域选择(与科目视角一致) → 选区合计可拖选某列金额求和。
        view.setSelectionBehavior(QTableView.SelectionBehavior.SelectItems)
        view.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        view.verticalHeader().setDefaultSectionSize(22)
        from costflow.views.shell.view_zoom import install_table_zoom

        install_table_zoom(view)  # B-3: Ctrl+滚轮 视角内缩放(与主网格一致)
        view.verticalHeader().setVisible(True)  # 显示行号列给左上角「行」折叠格子腾位 Stage2c
        for c, col in enumerate(cols):
            view.setColumnWidth(c, int(getattr(col, "width", 90) or 90))
        # Stage2c: 左上角只加「行」折叠(按 Cost Code 层级); 列由现有 月/周/半月/季度 粒度管 → 不加列轴。
        from .outline_corner import TableOutlineCorner

        lvls = [int(getattr(r, "cost_code_level", 0) or 0) for r in rows]
        ctl = TableOutlineCorner(
            view,
            levels_provider=lambda lv=lvls: lv,
            col_field=lambda _c: None,
            column_sets={},  # 行 only
            on_change=lambda r, _c: setattr(self, "_payment_row_level", int(r)),
        )
        ctl.set_levels(self._payment_row_level, 4)
        ctl.reapply()
        self._payment_corners.append(ctl)
        return view

    def export_sheets(self, language: str | None = None) -> list:
        """把当前各标签整理成带样式导出用的 ExportSheet 列表(汇总 + 各项目); 无数据返回空。大改造III(req6)。"""
        from ..services.excel_workbook_export import (
            ExportCell,
            ExportChart,
            ExportColumn,
            ExportSheet,
        )
        from ..services.i18n import current_language, t_for_language

        timelines, desc, names = self._loaded
        if not timelines:
            return []
        lang = language or current_language()

        def _sheet(
            name: str, timeline: MonthlyPaymentTimeline, amounts: dict | None
        ) -> ExportSheet:
            cols = build_payment_columns(
                timeline.months, language=lang, granularity=self.current_granularity()
            )
            project_id = getattr(timeline, "project_id", "") or ""
            budget_total = self._project_or_portfolio_total(
                self._budget_total_by_project, project_id
            )
            incurred_total = self._project_or_portfolio_total(
                self._incurred_total_by_project, project_id
            )
            rows = build_payment_rows(
                timeline,
                desc,
                amounts,
                getattr(self, "_combined_by_code", None),
                getattr(self, "_all_codes", None),
                budget_total=budget_total,
                incurred_total=incurred_total,
                language=lang,
            )
            ecols = [
                ExportColumn(
                    c.key,
                    payment_column_title_for_language(c, lang),
                    width_chars=max(4.0, round((getattr(c, "width", 90) or 90) / 7.0, 1)),
                    align=getattr(c, "align", "left"),
                )
                for c in cols
            ]
            erows = [[ExportCell(value=row.cells.get(c.key, "")) for c in cols] for row in rows]
            sheet = ExportSheet(
                name=name,
                columns=ecols,
                rows=erows,
                freeze_header_rows=1,
            )
            # 付款视角的「重中之重」= 柱状+折线图(owner 2026-06-19): 用**原生 Excel 图**(从每月支付额数据
            # 生成 Excel 自带的组合图, 可编辑/缩放), 不再是渲染图片。
            try:
                from .payment_chart import monthly_totals

                months, totals = monthly_totals(timeline)
                if months:
                    period = t_for_language(f"gran.{self.current_granularity()}", lang, "月")
                    sheet.charts.append(
                        ExportChart(
                            title=t_for_language("wd.payment.chart_title", lang).format(p=period),
                            categories=months,
                            values=totals,
                            value_title=t_for_language(
                                "wd.payment.chart_legend_bar", lang
                            ).format(p=period),
                        )
                    )
            except Exception as e:  # noqa: BLE001 — 图生成失败不毁表
                from .payment_chart import log as _plog

                _plog.info("付款导出图表跳过: %s", e)
            return sheet

        merged_amounts = _merge_amounts(self._amounts_by_project)
        merged_tl = merge_timelines(timelines, granularity=self.current_granularity())
        sheets = [_sheet(t_for_language("wd.payment.summary_tab", lang, SUMMARY_TAB_LABEL), merged_tl, merged_amounts)]
        for pid, tl in list(timelines.items())[: self.MAX_PROJECT_TABS]:
            sheets.append(_sheet(names.get(pid, pid), tl, self._amounts_by_project.get(pid)))
        return sheets
