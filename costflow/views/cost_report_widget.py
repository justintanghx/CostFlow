"""成本报告复合控件 —— 大改造III D-M1b。

布局: 顶部「拍照」按钮 + QSplitter(左=历次拍照伸缩列表[时间/项目/动态合计/拍照人] | 右=QTabWidget
两子标签 动态成本报告 / 成本后评估)。本步只搭骨架 + 拍照列表 + 信号; 报告正文渲染(D-M2)、拍照按钮
接线与项目选弹窗(D-M1c)在后续步骤。纯展示+发信号控件, 可 offscreen 冒烟。
"""

from __future__ import annotations

from datetime import datetime

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

# 左栏排序选项(req#2): 稳定 id → i18n label key。
_SORT_NEW_FIRST = "time_desc"
_SORT_OLD_FIRST = "time_asc"
_SORT_AMT_DESC = "amount_desc"
_SORT_AMT_ASC = "amount_asc"
_SORT_PROJECT = "project"
_SORT_AUTHOR = "author"
_SORT_OPTIONS = (
    _SORT_NEW_FIRST,
    _SORT_OLD_FIRST,
    _SORT_AMT_DESC,
    _SORT_AMT_ASC,
    _SORT_PROJECT,
    _SORT_AUTHOR,
)
_SORT_LABEL_KEYS = {
    _SORT_NEW_FIRST: "wd.report.sort.time_desc",
    _SORT_OLD_FIRST: "wd.report.sort.time_asc",
    _SORT_AMT_DESC: "wd.report.sort.amount_desc",
    _SORT_AMT_ASC: "wd.report.sort.amount_asc",
    _SORT_PROJECT: "wd.report.sort.project",
    _SORT_AUTHOR: "wd.report.sort.author",
}

TAB_DYNAMIC = "动态成本报告"
TAB_POST = "成本后评估"
_SNAPSHOT_ID_ROLE = Qt.ItemDataRole.UserRole + 1


def _fmt_ts(ts) -> str:
    """unix 时间戳字符串 → 可读 ``2024-06-11 14:30``; 解析失败原样返回。"""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return str(ts or "")


def _fmt_amount(x) -> str:
    try:
        v = float(x or 0.0)
    except (TypeError, ValueError):
        return ""
    return f"{v:,.2f}" if v else "0.00"


class CostReportWidget(QWidget):
    """成本报告: 历次拍照列表 + 两子标签报告区 + 拍照按钮。"""

    snapshot_requested = pyqtSignal()  # 点「拍照」(控制器弹项目选窗 + 装料 + 存库)
    snapshot_selected = pyqtSignal(str)  # 选中某历史快照(id) → 控制器渲染其报告
    snapshot_delete_requested = pyqtSignal(str)  # 右键「删除该拍照」(id) → 控制器软删+刷新, req#19
    report_requested = pyqtSignal()  # 点「生成报告」(控制器弹多项目选窗 + 合并渲染, 决策29)
    export_requested = pyqtSignal(str)  # 点「导出」, 参数 = "pdf"/"word"(控制器弹文件窗 + 导出)
    history_requested = pyqtSignal()  # 点「历次报告」(控制器弹已缓存报告版本列表, 反馈6)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        from costflow.services.i18n import t

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        # 顶部操作栏。
        bar = QHBoxLayout()
        bar.setContentsMargins(6, 4, 6, 4)
        self._btn_capture = QPushButton(t("wd.report.btn_capture"), self)
        self._btn_capture.clicked.connect(lambda: self.snapshot_requested.emit())
        bar.addWidget(self._btn_capture)
        self._btn_report = QPushButton(t("wd.report.btn_report"), self)
        self._btn_report.clicked.connect(lambda: self.report_requested.emit())
        bar.addWidget(self._btn_report)
        self._btn_history = QPushButton(t("wd.report.btn_history"), self)
        self._btn_history.setToolTip(t("wd.report.btn_history_tip"))
        self._btn_history.clicked.connect(lambda: self.history_requested.emit())
        bar.addWidget(self._btn_history)
        self._btn_pdf = QPushButton(t("wd.report.btn_pdf"), self)
        self._btn_pdf.clicked.connect(lambda: self.export_requested.emit("pdf"))
        bar.addWidget(self._btn_pdf)
        self._btn_word = QPushButton(t("wd.report.btn_word"), self)
        self._btn_word.clicked.connect(lambda: self.export_requested.emit("word"))
        bar.addWidget(self._btn_word)
        bar.addStretch(1)
        self._hint = QLabel("", self)
        self._hint.setStyleSheet("color:#5f6368;")
        bar.addWidget(self._hint)
        root.addLayout(bar)
        # 左右分栏(可伸缩)。
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        # 左侧 = 检索框(req#2) + 历次拍照列表(右键可删, req#19)。
        left = QWidget(splitter)
        left.setMaximumWidth(320)
        left_box = QVBoxLayout(left)
        left_box.setContentsMargins(4, 4, 4, 4)
        left_box.setSpacing(4)
        self._search = QLineEdit(left)
        self._search.setPlaceholderText(t("wd.report.search_ph"))
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._apply_snap_filter)
        left_box.addWidget(self._search)
        # req#2: 排序 + 筛选(项目/编制人)。与检索框一起作用于左栏拍照列表。
        sort_row = QHBoxLayout()
        sort_row.setSpacing(3)
        self._sort_label = QLabel(t("wd.report.sort_label"), left)
        sort_row.addWidget(self._sort_label)
        self._sort = QComboBox(left)
        self._sort.currentIndexChanged.connect(self._apply_snap_filter)
        sort_row.addWidget(self._sort, 1)
        left_box.addLayout(sort_row)
        filt_row = QHBoxLayout()
        filt_row.setSpacing(3)
        self._filter_project = QComboBox(left)
        self._filter_project.currentIndexChanged.connect(self._apply_snap_filter)
        self._filter_author = QComboBox(left)
        self._filter_author.currentIndexChanged.connect(self._apply_snap_filter)
        self._filter_project_label = QLabel(t("wd.report.filter_project"), left)
        filt_row.addWidget(self._filter_project_label)
        filt_row.addWidget(self._filter_project, 1)
        self._filter_author_label = QLabel(t("wd.report.filter_author"), left)
        filt_row.addWidget(self._filter_author_label)
        filt_row.addWidget(self._filter_author, 1)
        left_box.addLayout(filt_row)
        self._snap_list = QListWidget(left)
        self._snap_list.currentItemChanged.connect(self._on_snap_changed)
        self._snap_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._snap_list.customContextMenuRequested.connect(self._on_snap_context_menu)
        left_box.addWidget(self._snap_list, 1)
        self._all_snapshots: list = []  # 完整列表(检索框据此过滤, req#2)
        splitter.addWidget(left)
        self._tabs = QTabWidget(splitter)
        self._tabs.setDocumentMode(True)
        self._report_dynamic = QTextBrowser(self._tabs)
        self._report_post = QTextBrowser(self._tabs)
        # B-3: Ctrl+滚轮 视角内缩放(HTML 报告用 QTextBrowser 原生 zoomIn/zoomOut)。
        from costflow.views.shell.view_zoom import install_browser_zoom

        install_browser_zoom(self._report_dynamic)
        install_browser_zoom(self._report_post)
        self._tabs.addTab(self._report_dynamic, TAB_DYNAMIC)
        self._tabs.addTab(self._report_post, TAB_POST)
        splitter.addWidget(self._tabs)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)
        self._set_placeholder()
        self.retranslate()  # 按当前语言渲染按钮/tab/占位(req#4 E-M4)

    def retranslate(self) -> None:
        """语言切换后重译成本报告控件的持久化文字(按钮 / 两子标签名 / 检索占位)。"""
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import t

        self._btn_capture.setText(t("wd.report.btn_capture"))
        self._btn_report.setText(t("wd.report.btn_report"))
        self._btn_history.setText(t("wd.report.btn_history"))
        self._btn_history.setToolTip(t("wd.report.btn_history_tip"))
        self._btn_pdf.setText(t("wd.report.btn_pdf"))
        self._btn_word.setText(t("wd.report.btn_word"))
        self._search.setPlaceholderText(t("wd.report.search_ph"))
        self._sort_label.setText(t("wd.report.sort_label"))
        self._filter_project_label.setText(t("wd.report.filter_project"))
        self._filter_author_label.setText(t("wd.report.filter_author"))
        self._retranslate_sort_options()
        if self._tabs.count() >= 2:
            self._tabs.setTabText(0, t("wd.report.tab_dynamic"))
            self._tabs.setTabText(1, t("wd.report.tab_post"))
        self._rebuild_filter_options()
        self._apply_snap_filter()
        if not (getattr(self, "_dynamic_html", "") or getattr(self, "_post_html", "")):
            self._set_placeholder()
        else:
            # Keep rendered report HTML intact; only chrome/list text should change on language toggle.
            pass

    def _retranslate_sort_options(self) -> None:
        from costflow.services.i18n import t

        prev = self._sort.currentData() or _SORT_NEW_FIRST
        self._sort.blockSignals(True)
        self._sort.clear()
        for option in _SORT_OPTIONS:
            self._sort.addItem(t(_SORT_LABEL_KEYS[option]), option)
        index = self._sort.findData(prev)
        self._sort.setCurrentIndex(index if index >= 0 else 0)
        self._sort.blockSignals(False)

    def _set_placeholder(self) -> None:
        from costflow.services.i18n import t

        msg = f"<p style='color:#9aa0a6; padding:12px;'>{t('wd.report.placeholder')}</p>"
        self._report_dynamic.setHtml(msg)
        self._report_post.setHtml(msg)

    def load_snapshots(self, snapshots: list) -> None:
        """填充左侧历次拍照列表。``snapshots`` = ``[{id,label,created_at,author,total_dynamic,project_name}]``,
        最新在前(DAO 已排序)。保留全集供检索/排序/筛选(req#2)。"""
        self._all_snapshots = list(snapshots or [])
        self._rebuild_filter_options()
        self._apply_snap_filter()

    def clear_authoritative(self) -> None:
        """Drop snapshots and rendered reports from a rejected cloud revision."""
        self.load_snapshots([])
        self._dynamic_html = ""
        self._post_html = ""
        self._dynamic_meta = {}
        self._post_meta = {}
        self._set_placeholder()

    def _rebuild_filter_options(self) -> None:
        """据当前全集刷新「项目 / 编制人」筛选下拉(保留用户已选, 失效则回「全部」)。req#2。"""
        from costflow.services.i18n import t

        def _fill(combo: QComboBox, values: list[str]) -> None:
            prev = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(t("wd.report.filter_all"))
            for v in values:
                combo.addItem(v)
            i = combo.findText(prev)
            combo.setCurrentIndex(i if i >= 0 else 0)
            combo.blockSignals(False)

        projects, authors = [], []
        seen_p, seen_a = set(), set()
        for s in self._all_snapshots:
            p = str(s.get("project_name") or "").strip()
            if p and p not in seen_p:
                seen_p.add(p)
                projects.append(p)
            a = str(s.get("author") or "").strip()
            if a and a not in seen_a:
                seen_a.add(a)
                authors.append(a)
        _fill(self._filter_project, sorted(projects))
        _fill(self._filter_author, sorted(authors))

    def _apply_snap_filter(self) -> None:
        """按 检索框 + 项目/编制人筛选 + 排序 重建历次拍照列表(req#2)。"""
        from costflow.services.i18n import t

        query = str(self._search.text() or "").strip().casefold()
        want_proj = (
            self._filter_project.currentText() if self._filter_project.currentIndex() > 0 else ""
        )
        want_author = (
            self._filter_author.currentText() if self._filter_author.currentIndex() > 0 else ""
        )

        def _num(x) -> float:
            try:
                return float(x or 0.0)
            except (TypeError, ValueError):
                return 0.0

        def _ts(x) -> float:
            try:
                return float(x or 0.0)
            except (TypeError, ValueError):
                return 0.0

        rows = []
        for s in self._all_snapshots:
            label = str(s.get("label") or "").strip()
            head = label or _fmt_ts(s.get("created_at"))
            proj = str(s.get("project_name") or "")
            who = str(s.get("author") or "")
            sub = t("wd.report.snapshot_summary").format(
                project=proj,
                amount=_fmt_amount(s.get("total_dynamic")),
            )
            text = "{head}\n{sub}\n{meta}".format(
                head=head,
                sub=sub,
                meta=t("wd.report.snapshot_meta").format(
                    time=_fmt_ts(s.get("created_at")),
                    author=who,
                ),
            )
            if query and query not in text.casefold():
                continue
            if want_proj and proj != want_proj:
                continue
            if want_author and who != want_author:
                continue
            rows.append((s, text))

        sort_key = self._sort.currentData() or _SORT_NEW_FIRST
        if sort_key == _SORT_OLD_FIRST:
            rows.sort(key=lambda rt: _ts(rt[0].get("created_at")))
        elif sort_key == _SORT_AMT_DESC:
            rows.sort(key=lambda rt: _num(rt[0].get("total_dynamic")), reverse=True)
        elif sort_key == _SORT_AMT_ASC:
            rows.sort(key=lambda rt: _num(rt[0].get("total_dynamic")))
        elif sort_key == _SORT_PROJECT:
            rows.sort(key=lambda rt: str(rt[0].get("project_name") or "").casefold())
        elif sort_key == _SORT_AUTHOR:
            rows.sort(key=lambda rt: str(rt[0].get("author") or "").casefold())
        else:  # 默认 时间新→旧
            rows.sort(key=lambda rt: _ts(rt[0].get("created_at")), reverse=True)

        self._snap_list.blockSignals(True)
        self._snap_list.clear()
        for s, text in rows:
            item = QListWidgetItem(text)
            item.setData(_SNAPSHOT_ID_ROLE, str(s.get("id") or ""))
            self._snap_list.addItem(item)
        self._snap_list.blockSignals(False)
        total = len(self._all_snapshots)
        shown = len(rows)
        if not total:
            self._hint.setText(t("wd.report.hint.none"))
        elif shown < total:
            self._hint.setText(t("wd.report.hint.shown").format(shown=shown, total=total))
        else:
            self._hint.setText(t("wd.report.hint.total").format(total=total))

    def _on_snap_context_menu(self, pos) -> None:
        """历次拍照右键菜单: 删除该拍照(req#19; 软删, 控制器确认后执行)。"""
        item = self._snap_list.itemAt(pos)
        if item is None:
            return
        sid = str(item.data(_SNAPSHOT_ID_ROLE) or "")
        if not sid:
            return
        from costflow.services.i18n import t

        menu = QMenu(self._snap_list)
        act_del = QAction(t("wd.report.del_snapshot"), menu)
        act_del.triggered.connect(lambda: self.snapshot_delete_requested.emit(sid))
        menu.addAction(act_del)
        menu.exec(self._snap_list.viewport().mapToGlobal(pos))

    def current_snapshot_id(self) -> str:
        item = self._snap_list.currentItem()
        return str(item.data(_SNAPSHOT_ID_ROLE)) if item is not None else ""

    def set_report_html(
        self,
        dynamic_html: str = "",
        post_html: str = "",
        *,
        dynamic_meta: dict | None = None,
        post_meta: dict | None = None,
    ) -> None:
        """设置两子标签的报告正文(D-M2 调用)。空串保留占位。

        先把内嵌 base64 图注册成文档资源(否则 QTextBrowser 不显示), 再 setHtml; 并存原始 HTML
        供导出(D-M3, 预览=导出零差异)。"""
        from costflow.services.report_export import register_data_images

        if dynamic_html:
            self._dynamic_html = dynamic_html
            self._dynamic_meta = dict(dynamic_meta or {})
            register_data_images(self._report_dynamic.document(), dynamic_html)
            self._report_dynamic.setHtml(dynamic_html)
        if post_html:
            self._post_html = post_html
            self._post_meta = dict(post_meta or {})
            register_data_images(self._report_post.document(), post_html)
            self._report_post.setHtml(post_html)

    def current_report_html(self) -> str:
        """当前显示子标签的报告 HTML(供导出); 没有则空串。"""
        if self._tabs.currentWidget() is self._report_post:
            return getattr(self, "_post_html", "")
        return getattr(self, "_dynamic_html", "")

    def current_report_snapshot_meta(self) -> dict:
        """当前显示子标签对应的报告快照元数据; 无正式快照则空 dict。"""
        if self._tabs.currentWidget() is self._report_post:
            return dict(getattr(self, "_post_meta", {}) or {})
        return dict(getattr(self, "_dynamic_meta", {}) or {})

    def show_report_version(self, report_type: str, html: str, *, meta: dict | None = None) -> None:
        """把某历次报告版本 HTML 显示到对应子标签并切过去(反馈6 回看)。"""
        if report_type == "post_eval":
            self.set_report_html(post_html=html, post_meta=meta)
            self._tabs.setCurrentWidget(self._report_post)
        else:
            self.set_report_html(dynamic_html=html, dynamic_meta=meta)
            self._tabs.setCurrentWidget(self._report_dynamic)

    def _on_snap_changed(self, current, _previous) -> None:
        if current is None:
            return
        sid = str(current.data(_SNAPSHOT_ID_ROLE) or "")
        if sid:
            self.snapshot_selected.emit(sid)
