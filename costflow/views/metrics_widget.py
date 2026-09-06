"""指标分析复合控件 —— 大改造III C2f。

一个 QTabWidget: 建面单方 / 基准单方 / 合同单方 三子标签。前两者是横向列组矩阵(每项目一组列,
两行表头=项目名 + 列名), 合同单方是竖表。表用轻量 QTableView + QStandardItemModel; 可编辑列
(基准指标/合同备注)改动经 ``edited`` 信号上抛, 控制器接线步骤做持久化与双向同步(C2g/C2h)。

纯展示+发信号控件, 可 offscreen 冒烟测试。数据装配(按项目 scoped 的科目口径金额 + 面积)在控制器。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStyledItemDelegate,
    QTabBar,
    QTableView,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from costflow.cost_logic import area_type_translation_key
from costflow.services.i18n import t as _ui_t
from costflow.services.i18n import t_for_language as _ui_t_for_language

from .metrics_view import (
    G_FIXED,
    MetricTable,
    metric_column_title_for_language,
    metric_filtered_total_cells,
    metric_group_title_for_language,
)
from .table_column_filter import PINNED_TOTAL_ROW_ROLE, attach_excel_column_filter

_EDIT_ROLE = Qt.ItemDataRole.UserRole + 1
_CONTRACT_ID_ROLE = Qt.ItemDataRole.UserRole + 2  # 条 5: 合同单方行携带 contract_id 供右键
_AREA_TYPE_ROLE = Qt.ItemDataRole.UserRole + 3

# 基准指标可选面积类型(owner 决策 17 确认、project_info_values 有值的): 下拉项 + 默认。
BENCHMARK_OPTIONS = [
    "building_area",
    "living_area",
    "garage_area",
    "exterior_wall_area",
    "roof_area",
]
_AREA_OPTION_KEYS = {
    "building_area": "wd.metrics.area.building",
    "living_area": "wd.metrics.area.living",
    "garage_area": "wd.metrics.area.garage",
    "exterior_wall_area": "wd.metrics.area.exterior_wall",
    "roof_area": "wd.metrics.area.roof",
    "建筑面积": "wd.metrics.area.building",
    "生活面积": "wd.metrics.area.living",
    "车库面积": "wd.metrics.area.garage",
    "外墙面积": "wd.metrics.area.exterior_wall",
    "屋面面积": "wd.metrics.area.roof",
}


def _metric_header_label(
    table: MetricTable, column, language: str, *, include_group: bool
) -> str:
    group = metric_group_title_for_language(
        column.group_id,
        table.group_labels.get(column.group_id, ""),
        language,
    )
    title = metric_column_title_for_language(column, language)
    if include_group and group and column.group_id != G_FIXED:
        return f"{group}\n{title}"
    return title


def _metric_cell_text(value: object, column_key: str, language: str) -> str:
    raw = str(value or "")
    if column_key in {"mx_benchmark", "mc_benchmark"} and raw:
        return _ui_t_for_language(area_type_translation_key(raw), language, raw)
    return raw


class _AreaTypeDelegate(QStyledItemDelegate):
    """基准指标/指标名称列编辑为面积类型下拉(避免自由文本拼错→单方算不出)。复核修。

    选项可由控制器按当前项目信息表面积列动态更新(``set_options``, req#13)。
    """

    def __init__(self, options, parent=None):
        super().__init__(parent)
        self._options = list(options)

    def set_options(self, options) -> None:
        self._options = list(options) or list(BENCHMARK_OPTIONS)

    def clear_options(self) -> None:
        self._options = []

    def createEditor(self, parent, option, index):
        from costflow.services.i18n import current_language, t_for_language

        cb = QComboBox(parent)
        language = current_language()
        for value in self._options:
            key = _AREA_OPTION_KEYS.get(value, "")
            cb.addItem(t_for_language(key, language, value) if key else value, value)
        return cb

    def setEditorData(self, editor, index):
        cur = str(index.data(_AREA_TYPE_ROLE) or index.data() or "")
        i = editor.findData(cur)
        editor.setCurrentIndex(i if i >= 0 else 0)

    def setModelData(self, editor, model, index):
        from costflow.services.i18n import current_language

        value = str(editor.currentData() or "")
        model.setData(index, value, _AREA_TYPE_ROLE)
        model.setData(
            index,
            _ui_t_for_language(
                area_type_translation_key(value), current_language(), value
            ),
            Qt.ItemDataRole.EditRole,
        )


class MetricsViewWidget(QWidget):
    """指标分析: 建面单方 / 基准单方 / 合同单方 三子标签。

    ``edited(kind, ident, col_key, new_value)``: kind ∈ {"building","benchmark","contract"};
    ident = 该行身份 dict(合同单方含 contract_id/project_id; 基准矩阵含 cost_code)。
    """

    edited = pyqtSignal(str, dict, str, str)
    # 条 5: 合同单方表右键「打开该合同涉及流程」→ 把 contract_id 抛给控制器(它调 _v2_show_contract_processes)。
    contractProcessesRequested = pyqtSignal(str)
    # #16: 冻结状态变化(切子标签/冻结/取消)→ 控制器据此刷新工具条「冻结」按钮文案。
    freezeStateChanged = pyqtSignal()
    contractFilterChanged = pyqtSignal()

    TAB_BUILDING = "建面单方"
    TAB_BENCHMARK = "基准单方"
    TAB_CONTRACT = "合同单方"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._tabs = QTabWidget(self)
        self._tabs.setDocumentMode(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._tabs)
        self._loaded: dict[str, MetricTable | None] = {}
        self._suppress = False  # 填充模型时压制 itemChanged, 不误判为用户编辑
        self._area_delegate = _AreaTypeDelegate(BENCHMARK_OPTIONS, self)
        self._tab_state: dict = {}  # kind → 预算/动态/全部 切换状态(建面/基准)
        self._measure_groups: dict = {}  # 保活 QButtonGroup(否则按钮组被回收→切换失灵)
        # 大改造III Stage2b: 建面/基准 左上角只加「行」折叠(列由现有 预算/动态/全部 管, owner)。
        self._metric_row_level = 4  # 行层级(全展开默认); 切换列模式重建视图时保持
        self._metric_corners: dict = {}  # 保活 TableOutlineCorner(kind → ctl)
        # #16(owner 2026-06-18): 每子标签各记自己的冻结列数(Excel 式), 重建视图后重新套用。
        self._frozen_by_kind: dict[str, int] = {}
        self._frozen_ctls: dict = {}  # kind → 当前 _FrozenPaintTableView(单控件冻结, 随视图重建替换)
        self._contract_filter_options: list[tuple[str, str]] = []
        self._contract_filter_keys: set[str] = set()
        self._contract_filter_btn: QToolButton | None = None
        # 切子标签 → 通知外部(控制器)更新冻结按钮文案为该 tab 的冻结状态。
        self._tabs.currentChanged.connect(lambda _i: self.freezeStateChanged.emit())

    def tab_labels(self) -> list[str]:
        return [self._tabs.tabText(i) for i in range(self._tabs.count())]

    def table_view(self, kind: str):
        """取某子标签内层 QTableView: 建面/基准在 预算/动态/全部 切换容器内(随切换重建),
        合同单方直接是表。控制器/测试用(不要直接 _tabs.widget(i), 那是容器)。"""
        st = self._tab_state.get(kind)
        if st:
            return st["view"]
        idx = {"building": 0, "benchmark": 1, "contract": 2}.get(kind)
        return self._tabs.widget(idx) if idx is not None else None

    def locate_authoritative_cell(self, kind: str, row_id: str, column_key: str) -> bool:
        """Select a visible, verified metric cell while retaining its filters."""
        view = self.table_view(kind)
        if view is None or view.model() is None:
            return False
        model = view.model()
        for row in range(model.rowCount()):
            if view.isRowHidden(row):
                continue
            for column in range(model.columnCount()):
                index = model.index(row, column)
                data = index.data(_EDIT_ROLE) or {}
                if (not view.isColumnHidden(column) and data.get("key") == column_key
                        and (data.get("ident") or {}).get("_cloud_row_id") == row_id):
                    self._tabs.setCurrentIndex({"building": 0, "benchmark": 1, "contract": 2}[kind])
                    view.setCurrentIndex(index)
                    view.scrollTo(index)
                    view.setFocus()
                    return True
        return False

    def set_benchmark_options(self, options) -> None:
        """更新基准指标下拉候选(req#13: 随项目信息表面积列动态变化)。下次 ``load`` 生效。"""
        self._area_delegate.set_options(options)

    def retranslate(self) -> None:
        """语言切换后重译三子标签名 + 列名(req#4 E-M4 / 条28)。已加载过 → 重建表让列名即时随
        语言(保留当前子标签); 否则只改标签名(内容下次 load 随语言)。"""
        from costflow.services.i18n import current_language, t
        names = [
            t("wd.metrics.tab_building"),
            t("wd.metrics.tab_benchmark"),
            t("wd.metrics.tab_contract"),
        ]
        for i, name in enumerate(names):
            if i < self._tabs.count():
                self._tabs.setTabText(i, name)
        for button in self.findChildren(QPushButton):
            key = str(button.property("costflow_i18n_key") or "")
            if key:
                button.setText(t(key))
        lang = current_language()
        if self._contract_filter_btn is not None:
            self._contract_filter_btn.setToolTip(_ui_t_for_language("ui.chrome.filter_contract_unit_rate_cost_codes", lang))
        for kind in ("building", "benchmark", "contract"):
            self._retranslate_kind(kind, lang)

    def _retranslate_kind(self, kind: str, language: str) -> None:
        from PyQt6.QtGui import QStandardItemModel

        st = self._tab_state.get(kind)
        if st:
            table = self._filtered_table(st["table"], st.get("mode", "all"))
            view = st["view"]
        else:
            table = self._loaded.get(kind)
            view = self.table_view(kind)
        if table is None or view is None:
            return
        model = view.model()
        if model is None:
            return
        if hasattr(model, "sourceModel"):
            model = model.sourceModel()
        if not isinstance(model, QStandardItemModel):
            return
        headers = []
        for c in table.columns:
            headers.append(
                _metric_header_label(
                    table,
                    c,
                    language,
                    include_group=kind in ("building", "benchmark"),
                )
            )
        model.setHorizontalHeaderLabels(headers)
        last = model.rowCount() - 1
        if last >= 0 and table.rows[last].row_id == "__metric_total__":
            first = model.item(last, 0)
            if first is not None:
                first.setText(
                    _ui_t_for_language("status.current_filter_total", language)
                )
        for row_index in range(model.rowCount()):
            for column_index, column in enumerate(table.columns):
                if column.key not in {"mx_benchmark", "mc_benchmark"}:
                    continue
                item = model.item(row_index, column_index)
                if item is None:
                    continue
                value = str(item.data(_AREA_TYPE_ROLE) or "")
                if value:
                    item.setText(
                        _ui_t_for_language(
                            area_type_translation_key(value), language, value
                        )
                    )

    def load(
        self,
        building: MetricTable | None,
        benchmark: MetricTable | None,
        contract: MetricTable | None,
    ) -> None:
        """用三张 MetricTable 重建三子标签。None/空表 → 占位提示。"""
        self._loaded = {"building": building, "benchmark": benchmark, "contract": contract}
        # 删旧页 widget(它们 parent=self, clear() 不删 → 多次编辑重建会泄漏); 复核修。
        while self._tabs.count():
            old = self._tabs.widget(0)
            self._tabs.removeTab(0)
            if old is not None:
                old.deleteLater()
        from costflow.services.i18n import t

        self._tabs.addTab(
            self._make_tab("building", building, two_line=True), t("wd.metrics.tab_building")
        )
        self._tabs.addTab(
            self._make_tab("benchmark", benchmark, two_line=True), t("wd.metrics.tab_benchmark")
        )
        self._tabs.addTab(
            self._make_tab("contract", contract, two_line=False), t("wd.metrics.tab_contract")
        )
        self._install_contract_filter_button()

    def clear_authoritative(self) -> None:
        """Drop all metric tables and descriptors from a rejected cloud revision."""
        self._tab_state = {}
        self._measure_groups = {}
        self._metric_corners = {}
        self._frozen_ctls = {}
        self._contract_filter_options = []
        self._contract_filter_keys = set()
        self._area_delegate.clear_options()
        self.load(None, None, None)

    def set_contract_filter_options(self, options) -> None:
        clean: list[tuple[str, str]] = []
        seen: set[str] = set()
        for key, label in options or ():
            k = str(key or "").strip()
            if not k or k in seen:
                continue
            seen.add(k)
            clean.append((k, str(label or k)))
        self._contract_filter_options = clean
        valid = {k for k, _label in clean}
        self._contract_filter_keys = {k for k in self._contract_filter_keys if k in valid}
        self._install_contract_filter_button()

    def contract_filter_keys(self) -> set[str]:
        return set(self._contract_filter_keys)

    def _install_contract_filter_button(self) -> None:
        if self._tabs.count() < 3:
            return
        old_btn = self._contract_filter_btn
        if old_btn is not None:
            old_btn.deleteLater()
        btn = QToolButton(self._tabs)
        btn.setText("▾")
        btn.setAutoRaise(True)
        btn.setToolTip(_ui_t("ui.chrome.filter_contract_unit_rate_cost_codes"))
        btn.setEnabled(bool(self._contract_filter_options))
        btn.clicked.connect(self._open_contract_filter_menu)
        self._contract_filter_btn = btn
        self._tabs.tabBar().setTabButton(2, QTabBar.ButtonPosition.RightSide, btn)

    def _open_contract_filter_menu(self) -> None:
        btn = self._contract_filter_btn
        if btn is None:
            return
        menu = QMenu(self)
        all_action = menu.addAction(_ui_t("wd.report.filter_all"))
        all_action.setCheckable(True)
        all_action.setChecked(not self._contract_filter_keys)
        all_action.triggered.connect(self._clear_contract_filter)
        menu.addSeparator()
        for key, label in self._contract_filter_options:
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(key in self._contract_filter_keys)
            action.triggered.connect(
                lambda _checked=False, k=key: self._toggle_contract_filter(k)
            )
        menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

    def _clear_contract_filter(self) -> None:
        if self._contract_filter_keys:
            self._contract_filter_keys.clear()
            self.contractFilterChanged.emit()

    def _toggle_contract_filter(self, key: str) -> None:
        if key in self._contract_filter_keys:
            self._contract_filter_keys.remove(key)
        else:
            self._contract_filter_keys.add(key)
        self.contractFilterChanged.emit()

    def _make_tab(self, kind: str, table: MetricTable | None, two_line: bool) -> QWidget:
        if table is None or not table.rows:
            from costflow.services.i18n import t

            ph = QLabel(t("wd.metrics.placeholder"), self)
            ph.setStyleSheet("color:#9aa0a6; padding:16px;")
            ph.setWordWrap(True)
            return ph
        # 建面/基准单方: 顶部加 预算/动态/全部 列切换(owner 2026-06-12 验收答复②); 合同单方无切换。
        if kind in ("building", "benchmark"):
            return self._make_toggleable_tab(kind, table, two_line)
        return self._build_table_view(kind, table, two_line)

    def _make_toggleable_tab(self, kind: str, table: MetricTable, two_line: bool) -> QWidget:
        """建面/基准单方页 = 顶部 预算/动态/全部 切换条 + 下方矩阵(按当前模式过滤列)。"""
        container = QWidget(self)
        lay = QVBoxLayout(container)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        lay.addWidget(self._make_measure_bar(kind))
        view = self._build_table_view(kind, self._filtered_table(table, "all"), two_line)
        lay.addWidget(view)
        self._tab_state[kind] = {
            "layout": lay,
            "table": table,
            "two_line": two_line,
            "view": view,
            "mode": "all",
        }
        return container

    def _make_measure_bar(self, kind: str) -> QWidget:
        bar = QWidget(self)
        h = QHBoxLayout(bar)
        h.setContentsMargins(6, 2, 6, 0)
        h.setSpacing(4)
        grp = QButtonGroup(bar)
        grp.setExclusive(True)
        for mode, key, default in (
            ("all", "wd.metrics.measure.all", "全部"),
            ("budget", "wd.metrics.measure.budget", "预算"),
            ("dynamic", "wd.metrics.measure.dynamic", "动态"),
        ):
            btn = QPushButton(_ui_t(key, default), bar)
            btn.setProperty("costflow_i18n_key", key)
            btn.setCheckable(True)
            btn.setChecked(mode == "all")
            btn.setMaximumWidth(72)
            btn.clicked.connect(lambda _c=False, k=kind, m=mode: self._apply_measure_mode(k, m))
            grp.addButton(btn)
            h.addWidget(btn)
        h.addStretch(1)
        # 条5: 项目列太多不便横拖 → 「跳转项目」按钮, 弹可搜索项目浮层, 选中横向滚到该项目列组。
        jump = QPushButton(_ui_t("wd.payment.jump_empty_title") + " ▾", bar)
        jump.setProperty("costflow_i18n_key", "wd.metrics.jump")
        jump.setToolTip(_ui_t("ui.chrome.quick_locate_a_project_column"))
        jump.clicked.connect(lambda _c=False, k=kind: self._jump_to_project(k))
        h.addWidget(jump)
        self._measure_groups[kind] = grp  # 保活, 否则按钮组被回收
        return bar

    def _project_choices(self, table: MetricTable) -> list[dict]:
        """从矩阵列(group_id = ``mx_p::{pid}``)抽出项目列表给选择器。顺序同列。"""
        out: list[dict] = []
        seen: set[str] = set()
        for c in table.columns:
            gid = str(getattr(c, "group_id", "") or "")
            if gid.startswith("mx_p::") and gid not in seen:
                seen.add(gid)
                pid = gid[len("mx_p::") :]
                meta = dict((getattr(table, "project_meta", {}) or {}).get(pid) or {})
                out.append(
                    {
                        "pid": pid,
                        "name": str(table.group_labels.get(gid, "") or pid),
                        "project_type": str(meta.get("project_type") or ""),
                        "cost_owner": str(meta.get("cost_owner") or ""),
                    }
                )
        return out

    def _jump_to_project(self, kind: str) -> None:
        """条5: 弹项目选择浮层(搜索), 选中后把该项目的首列横向滚到可见(建面/基准单方)。"""
        from PyQt6.QtWidgets import QAbstractItemView, QDialog

        from .project_picker_dialog import ProjectPickerDialog

        st = self._tab_state.get(kind)
        if not st:
            return
        disp = self._filtered_table(st["table"], st.get("mode", "all"))
        choices = self._project_choices(disp)
        if not choices:
            return
        dlg = ProjectPickerDialog(
            choices,
            multi=False,
            title=_ui_t("wd.payment.jump_dialog_title"),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        sel = dlg.selected_ids()
        if not sel:
            return
        gid = f"mx_p::{sel[0]}"
        col = next(
            (i for i, c in enumerate(disp.columns) if str(getattr(c, "group_id", "")) == gid), None
        )
        if col is None:
            return
        view = st["view"]
        model = view.model()
        if model is not None and model.rowCount() > 0:
            idx = model.index(0, col)
            view.setCurrentIndex(idx)
            view.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
        else:  # 行被筛空时按列宽直接定位横向滚动条。
            view.horizontalScrollBar().setValue(sum(view.columnWidth(i) for i in range(col)))

    def _filtered_table(self, table: MetricTable, mode: str) -> MetricTable:
        """按 预算/动态/全部 过滤计量列。单一计量模式下「建筑面积/生活面积」中间表头(本是预算/动态
        分组)无意义 → 退 2 级表头(项目名 / 列名); 「全部」保留原三级表头。"""
        from .metrics_view import visible_measure_keys

        keys = visible_measure_keys(table.columns, mode)
        cols = [c for c in table.columns if c.key in keys]
        mid = (
            {k: v for k, v in (table.mid_labels or {}).items() if k in keys}
            if mode == "all"
            else {}
        )
        return MetricTable(
            columns=cols,
            rows=table.rows,
            group_labels=table.group_labels,
            mid_labels=mid,
            project_meta=getattr(table, "project_meta", {}) or {},
        )

    def _apply_measure_mode(self, kind: str, mode: str) -> None:
        st = self._tab_state.get(kind)
        if not st:
            return
        st["mode"] = mode
        old = st["view"]
        new_view = self._build_table_view(
            kind, self._filtered_table(st["table"], mode), st["two_line"]
        )
        st["layout"].removeWidget(old)
        old.deleteLater()
        st["layout"].addWidget(new_view)
        st["view"] = new_view

    def _build_table_view(self, kind: str, table: MetricTable, two_line: bool) -> QWidget:
        model = QStandardItemModel(len(table.rows), len(table.columns), self)
        model._costflow_rows = table.rows
        model._costflow_columns = table.columns
        model._costflow_view_key = f"metrics_{kind}"
        from costflow.services.i18n import current_language

        language = current_language()
        headers = [
            _metric_header_label(
                table, c, language, include_group=two_line
            )
            for c in table.columns
        ]
        model.setHorizontalHeaderLabels(headers)
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        from PyQt6.QtGui import QBrush, QColor

        self._suppress = True
        has_bg = False
        for r, row in enumerate(table.rows):
            bg = getattr(row, "background", "") or ""
            if bg:
                has_bg = True
            lvl = int(getattr(row, "cost_code_level", 0) or 0)
            for ci, col in enumerate(table.columns):
                raw_text = str(row.cells.get(col.key, ""))
                text = _metric_cell_text(raw_text, col.key, language)
                # owner 2026-06-12: 建面/基准矩阵 Cost Code 列按一/二/三级缩进显示(像科目视角缩进树);
                # 仅改显示, raw_cells 裸码 + 导出值(row.cells)不带缩进 → 筛选/编辑/导出不受影响。
                if col.key == "mx_code" and 1 < lvl <= 3:
                    text = "　　" * (lvl - 1) + text
                item = QStandardItem(text)
                if col.key in {"mx_benchmark", "mc_benchmark"}:
                    item.setData(raw_text, _AREA_TYPE_ROLE)
                # 条7: 合计行(is_group)整行不可编辑(基准指标列等也不让改)。
                editable = bool(col.editable or (col.key in row.editable_override)) and not getattr(
                    row, "is_group", False
                )
                item.setEditable(editable)
                if col.align == "right":
                    item.setTextAlignment(right)
                if bg:  # 行底色按 Cost Code 级别(同科目视角), owner req④。
                    item.setBackground(QBrush(QColor(bg)))
                if editable:
                    ident = dict(row.raw_cells)
                    ident.setdefault("cost_code", row.cells.get("mx_code", ""))
                    item.setData({"kind": kind, "key": col.key, "ident": ident}, _EDIT_ROLE)
                if kind == "contract":  # 条 5: 每格记 contract_id, 右键任意单元格都能取到该合同。
                    ids = row.raw_cells.get("contract_ids") or []
                    cid = "" if len(ids) > 1 else str(row.raw_cells.get("contract_id") or "")
                    item.setData(cid, _CONTRACT_ID_ROLE)
                if str(getattr(row, "row_id", "") or "") == "__metric_total__":
                    item.setData(True, PINNED_TOTAL_ROW_ROLE)
                model.setItem(r, ci, item)
        self._suppress = False
        model.itemChanged.connect(self._on_item_changed)
        # 单控件冻结(owner 2026-06-20): 表本身就是「原地绘制冻结列」的 _FrozenPaintTableView(无叠加表),
        # 与主网格同款思路统一; 退役 FrozenColumns overlay。
        from .grid import FreezeAwareHeaderView, _FrozenPaintTableView

        view = _FrozenPaintTableView(self)
        # owner req④: 建面/基准单方用 Excel 式合并多级表头(项目名合并/面积类型/列名)。先装自定义表头,
        # 再 attach_column_filter(它连当前表头的 sectionClicked → 必须连到这个自定义表头上)。
        if kind in ("building", "benchmark") and table.group_labels:
            from .metrics_header import MetricsHeaderView

            view.setHorizontalHeader(
                MetricsHeaderView(table.columns, table.group_labels, table.mid_labels, view)
            )
        else:
            # 普通表头(合同单方 / 无分组)也要能单控件冻结表头 → 用 FreezeAwareHeaderView。
            view.setHorizontalHeader(FreezeAwareHeaderView(Qt.Orientation.Horizontal, view))
        # 每列筛选(item5): 点列头弹**与科目视角完全一致**的 ExcelHeaderMenu(排序+勾选+文本+数值+颜色);
        # 套 ExcelColumnFilterProxy(列序不变, 委托/编辑仍按列生效)。
        proxy = attach_excel_column_filter(view, model)
        total_row = next(
            (
                index
                for index, row in enumerate(table.rows)
                if str(getattr(row, "row_id", "") or "") == "__metric_total__"
            ),
            -1,
        )
        initial_total = dict(table.rows[total_row].cells) if total_row >= 0 else {}

        def _refresh_filtered_total(source_rows) -> None:
            if total_row < 0:
                return
            cells = (
                metric_filtered_total_cells(
                    [
                        table.rows[index]
                        for index in source_rows
                        if 0 <= index < len(table.rows)
                    ],
                    table.columns,
                )
                if proxy.has_row_filter()
                else initial_total
            )
            for column_index, column in enumerate(table.columns):
                if (
                    not bool(getattr(column, "is_amount", False))
                    or bool(getattr(column, "is_percent", False))
                    or bool(getattr(column, "no_footer_sum", False))
                ):
                    continue
                item = model.item(total_row, column_index)
                if item is not None:
                    item.setText(str(cells.get(column.key, "")))

        proxy.visibleBusinessRowsChanged.connect(_refresh_filtered_total)
        if kind == "contract":  # 条 5: 合同单方一行=一合同, 右键「打开该合同涉及流程…」。
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(
                lambda pos, v=view: self._on_contract_context_menu(v, pos)
            )
        view.setAlternatingRowColors(not has_bg)  # 行已按级别上色 → 关交替色, 避免冲突
        # owner 2026-06-26 (560 后续): 单元格区域选择(与科目视角一致) → 选区合计可拖选某列求和。
        view.setSelectionBehavior(QTableView.SelectionBehavior.SelectItems)
        view.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        view.verticalHeader().setDefaultSectionSize(22)
        from costflow.views.shell.view_zoom import install_table_zoom

        install_table_zoom(view)  # B-3: Ctrl+滚轮 视角内缩放(与主网格一致)
        # 建面/基准 显示行号列(给左上角「行」折叠格子腾位); 合同单方仍隐藏。Stage2b。
        view.verticalHeader().setVisible(kind in ("building", "benchmark"))
        for ci, col in enumerate(table.columns):
            view.setColumnWidth(ci, int(getattr(col, "width", 100) or 100))
            # 基准指标/指标名称列 → 面积类型下拉(避免拼错), 复核修。
            if getattr(col, "dropdown", None) == "area_type":
                view.setItemDelegateForColumn(ci, self._area_delegate)
        # Stage2b: 建面/基准 左上角加「行」折叠(按 Cost Code 层级)。列由现有 预算/动态/全部 管 → 不加列轴。
        # 切换列模式会重建本视图, 故每次重新挂角落控件并套用保持的行级别。
        if kind in ("building", "benchmark"):
            from .outline_corner import TableOutlineCorner

            lvls = [int(getattr(r, "cost_code_level", 0) or 0) for r in table.rows]
            ctl = TableOutlineCorner(
                view,
                levels_provider=lambda lv=lvls: lv,
                col_field=lambda _c: None,
                column_sets={},  # 行 only(无列集 → 角落只显「行」轴)
                on_change=lambda r, _c: setattr(self, "_metric_row_level", int(r)),
            )
            ctl.set_levels(self._metric_row_level, 4)
            ctl.reapply()
            self._metric_corners[kind] = ctl  # 保活(否则被回收)
        # #16 / owner 2026-06-20 单控件冻结: 本表本身就是 _FrozenPaintTableView(原地绘制冻结列, 无第二
        # 个叠加表), 直接当冻结控制器(同 frozen_count/set_frozen_count/freeze_at_current API)。重建后
        # 重套该子标签记住的冻结列数(延后到布局定型, 列宽才是最终值)。
        from PyQt6.QtCore import QTimer

        self._frozen_ctls[kind] = view
        n = int(self._frozen_by_kind.get(kind, 0) or 0)
        if n > 0:
            QTimer.singleShot(0, lambda v=view, nn=n: v.set_frozen_count(nn))
        return view

    # ---- #16 冻结列(Excel 式, 各子标签独立) -----------------------------
    def current_kind(self) -> str:
        return {0: "building", 1: "benchmark", 2: "contract"}.get(self._tabs.currentIndex(), "")

    def frozen_count_current(self) -> int:
        fc = self._frozen_ctls.get(self.current_kind())
        return fc.frozen_count() if fc is not None else 0

    def toggle_freeze_current(self) -> int:
        """切换当前子标签的冻结: 已冻结(>0)→取消; 否则冻结到当前选中列(含)。返回冻结后列数。"""
        kind = self.current_kind()
        fc = self._frozen_ctls.get(kind)
        if fc is None:
            return 0
        if fc.frozen_count() > 0:
            fc.set_frozen_count(0)
        else:
            fc.freeze_at_current()
        self._frozen_by_kind[kind] = fc.frozen_count()  # 记住, 重建后重套
        self.freezeStateChanged.emit()
        return fc.frozen_count()

    def _on_contract_context_menu(self, view, pos) -> None:
        """条 5: 合同单方表右键「打开该合同涉及流程…」(一行=一合同, 一合同可涉多科目)。"""
        from PyQt6.QtWidgets import QMenu

        idx = view.indexAt(pos)
        if not idx.isValid():
            return
        cid = idx.data(_CONTRACT_ID_ROLE)
        if not cid:
            return
        menu = QMenu(view)
        act = menu.addAction(_ui_t("ui.chrome.open_contract_processes"))
        if menu.exec(view.viewport().mapToGlobal(pos)) is act:
            self.contractProcessesRequested.emit(str(cid))

    def _on_item_changed(self, item: QStandardItem) -> None:
        if self._suppress:
            return
        payload = item.data(_EDIT_ROLE)
        if not payload:
            return
        value = (
            str(item.data(_AREA_TYPE_ROLE) or "")
            if payload["key"] in {"mx_benchmark", "mc_benchmark"}
            else item.text()
        )
        self.edited.emit(payload["kind"], payload["ident"], payload["key"], value)

    def export_current_sheet(self, language: str | None = None) -> list:
        """Return a single ExportSheet for the currently visible metrics tab."""
        from ..services.excel_workbook_export import ExportCell, ExportColumn, ExportSheet
        from ..services.i18n import current_language, t_for_language

        kind = self.current_kind()
        lang = language or current_language()
        names = {
            "building": ("wd.metrics.tab_building", self.TAB_BUILDING),
            "benchmark": ("wd.metrics.tab_benchmark", self.TAB_BENCHMARK),
            "contract": ("wd.metrics.tab_contract", self.TAB_CONTRACT),
        }
        table = self._loaded.get(kind)
        st = self._tab_state.get(kind)
        if st:
            table = self._filtered_table(st["table"], st.get("mode", "all"))
        if table is None or not table.rows:
            return []
        ecols = []
        for c in table.columns:
            label = _metric_header_label(
                table, c, lang, include_group=True
            ).replace("\n", " ")
            ecols.append(
                ExportColumn(
                    c.key,
                    label,
                    width_chars=max(4.0, round((getattr(c, "width", 100) or 100) / 7.0, 1)),
                    align=getattr(c, "align", "left"),
                )
            )
        erows = [
            [
                ExportCell(value=_metric_cell_text(row.cells.get(c.key, ""), c.key, lang))
                for c in table.columns
            ]
            for row in table.rows
        ]
        if erows and erows[-1] and table.rows[-1].row_id == "__metric_total__":
            erows[-1][0].value = _ui_t_for_language(
                "status.current_filter_total", lang
            )
        return [
            ExportSheet(
                name=(
                    t_for_language(names[kind][0], lang, names[kind][1])
                    if kind in names
                    else _ui_t_for_language("view.metrics", lang)
                ),
                columns=ecols,
                rows=erows,
                freeze_header_rows=1,
            )
        ]

    def export_sheets(self, language: str | None = None) -> list:
        """三子标签整理成带样式导出用的 ExportSheet 列表; 无数据返回空。大改造III(req6)。"""
        from ..services.excel_workbook_export import ExportCell, ExportColumn, ExportSheet
        from ..services.i18n import current_language, t_for_language

        lang = language or current_language()

        def _sheet(name_key: str, name_default: str, table: MetricTable | None) -> ExportSheet | None:
            if table is None or not table.rows:
                return None
            ecols = []
            for c in table.columns:
                label = _metric_header_label(
                    table, c, lang, include_group=True
                ).replace("\n", " ")
                ecols.append(
                    ExportColumn(
                        c.key,
                        label,
                        width_chars=max(4.0, round((getattr(c, "width", 100) or 100) / 7.0, 1)),
                        align=getattr(c, "align", "left"),
                    )
                )
            erows = [
                [
                    ExportCell(
                        value=_metric_cell_text(row.cells.get(c.key, ""), c.key, lang)
                    )
                    for c in table.columns
                ]
                for row in table.rows
            ]
            if erows and erows[-1] and table.rows[-1].row_id == "__metric_total__":
                erows[-1][0].value = _ui_t_for_language(
                    "status.current_filter_total", lang
                )
            return ExportSheet(
                name=t_for_language(name_key, lang, name_default),
                columns=ecols,
                rows=erows,
                freeze_header_rows=1,
            )

        sheets = []
        for name_key, name_default, kind in (
            ("wd.metrics.tab_building", self.TAB_BUILDING, "building"),
            ("wd.metrics.tab_benchmark", self.TAB_BENCHMARK, "benchmark"),
            ("wd.metrics.tab_contract", self.TAB_CONTRACT, "contract"),
        ):
            s = _sheet(name_key, name_default, self._loaded.get(kind))
            if s is not None:
                sheets.append(s)
        return sheets
