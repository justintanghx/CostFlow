"""Project filter widget (重构版).

设计要点（按用户最新需求）：
  * 不再与 Project 工作表做勾稽关系；候选项目名称完全来自 ``sw_project_addr``
    列的实际单元格内容（按 ``|`` 拆分去重后形成候选池）。
  * 主筛选输入框：输入项目名称片段（例如 ``1049`` / ``214``），下方候选列表
    立即列出所有 **包含该片段** 的项目名称（默认全部勾选）。
  * 二次"包含 / 不包含"两个输入框：在主筛选结果上进一步收窄候选 ——
        - 二次包含：候选必须同时包含所有这些关键词
        - 二次不包含：候选不得包含任何一个这些关键词
    多个关键词用空格 / 逗号 / 分号分隔。
  * 用户可以手动取消勾选某些候选；取消勾选的条目通过内部
    ``_user_unchecked`` 集合记忆，跨主/二次输入变化都会保留，直到用户点击
    "清空"。
  * 模式 ``包括`` / ``不包括`` 控制最终筛选语义 ——
        - 包括：record 的 ``sw_project_addr`` 中任意一个 ``|`` 分隔片段命中
          已勾选候选即通过；
        - 不包括：所有片段都没命中已勾选候选才通过。

兼容性：
  * 旧的 ``selected_ids`` / ``selected_unmatched`` / ``set_index`` /
    ``set_unmatched`` 接口保留为空壳/兼容路径，避免外部调用炸掉。
  * 新 API：``set_project_names(names)`` —— 主程序在 records 加载后调用。
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Iterable, List, Set

from PyQt6.QtCore import QEvent, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from costflow.services.i18n import t as _ui_t

from ..constants import BUCKET_TRANSLATION_KEYS
from ..filter_terms import parse_filter_terms
from .app_widgets import CheckListWidget

log = logging.getLogger(__name__)

# 刷新耗时超过该阈值(毫秒)则记一条诊断日志, 便于事后定位偶发卡顿。
_SLOW_REFRESH_MS = 150


# Filter behavior uses stable identities. Display labels are translated separately.
MODE_INCLUDE = "include"
MODE_EXCLUDE = "exclude"

MODE_INCLUDE_ANY = MODE_INCLUDE
MODE_INCLUDE_ALL = MODE_INCLUDE
MODE_EXCLUDE_ALL = MODE_EXCLUDE
MODE_OR = MODE_INCLUDE
MODE_AND = MODE_INCLUDE
MODE_NOT = MODE_EXCLUDE
MODE_CONTAINS_ALL = MODE_INCLUDE
MODE_CONTAINS_ANY = MODE_INCLUDE
MODE_CONTAINS_NONE = MODE_EXCLUDE

MATCH_EXACT = "exact"
MATCH_FUZZY = "fuzzy"

_MODE_KEYS = {
    MODE_INCLUDE: "project_filter.mode.include",
    MODE_EXCLUDE: "project_filter.mode.exclude",
}
_MATCH_MODE_KEYS = {
    MATCH_EXACT: "project_filter.match.exact",
    MATCH_FUZZY: "project_filter.match.fuzzy",
}
_LEGACY_MODES = {"包括": MODE_INCLUDE, "不包括": MODE_EXCLUDE}
_LEGACY_MATCH_MODES = {"精确匹配": MATCH_EXACT, "模糊匹配": MATCH_FUZZY}


def _canonical_mode(value: object) -> str:
    text = str(value or "")
    return text if text in _MODE_KEYS else _LEGACY_MODES.get(text, MODE_INCLUDE)


def _canonical_match_mode(value: object) -> str:
    text = str(value or "")
    return text if text in _MATCH_MODE_KEYS else _LEGACY_MATCH_MODES.get(text, MATCH_EXACT)


def _project_identity_display(value: object) -> str:
    identity = str(value or "")
    key = BUCKET_TRANSLATION_KEYS.get(identity)
    return _ui_t(key) if key else identity


def _split_terms(text: str) -> List[str]:
    """Split a refinement input into individual keyword terms.

    Commas are treated as normal text. Use newlines, ``||``, or a JSON array
    for multiple values.
    """
    return parse_filter_terms(text)


@dataclass
class FilterGroup:
    """一组用户分批次"添加筛选项目"形成的项目分组。

    每次用户在搜索框输入关键字并点击「添加筛选项目」时, 当前列表里勾选的
    所有项目名 (``members``) 会和搜索关键字 (``label``) 一起冻结成一个 group;
    在矩阵视角中, 每个 group 会被渲染成一个独立列, 列名 = ``label``,
    列下面的数据 = 该 group 的 ``members`` 在 record 中命中。
    """

    label: str
    members: Set[str] = field(default_factory=set)

    def is_empty(self) -> bool:
        return not self.members


@dataclass
class ProjectFilterState:
    """筛选状态快照。

    ``selected_names`` 是核心字段；``selected_ids`` / ``selected_unmatched``
    保留为空集合仅供旧代码读到时不会 KeyError。``groups`` 给矩阵视角使用,
    为按"添加批次"分组的展现入口; 若用户没有分批次添加, 默认只有 1 个 group。
    """

    selected_names: Set[str] = field(default_factory=set)
    keyword: str = ""
    include_terms: List[str] = field(default_factory=list)
    exclude_terms: List[str] = field(default_factory=list)
    mode: str = MODE_INCLUDE
    match_mode: str = MATCH_EXACT
    confirmed: bool = False
    groups: List[FilterGroup] = field(default_factory=list)
    # 兼容旧字段（不再使用，恒为空）。
    selected_ids: Set[str] = field(default_factory=set)
    selected_unmatched: Set[str] = field(default_factory=set)

    def is_empty(self) -> bool:
        return not self.selected_names


class ProjectFilterWidget(QWidget):
    filterChanged = pyqtSignal()
    # 点输入框/列表时请求把候选区放大(True)/失焦缩回(False); 宿主(ribbon)据此放高。
    listExpandChanged = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_names: List[str] = []
        # casefold keys of items the user explicitly unchecked.
        self._user_unchecked: Set[str] = set()
        self._filter_terms: List[str] = []
        # 每次「添加筛选项目」固化一个 FilterGroup; 未确认时存在 pending 中。
        self._pending_groups: List[FilterGroup] = []
        self._confirmed_terms: List[str] = []
        self._confirmed_selected_names: Set[str] = set()
        self._confirmed_groups: List[FilterGroup] = []
        self._confirmed_mode = MODE_INCLUDE
        self._confirmed_match_mode = MATCH_EXACT
        self._confirmed = False
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(200)
        self._refresh_timer.timeout.connect(self._refresh_list)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # Row 1 — 模式 + 匹配方式 + 主筛选输入框 + 添加/确认/清空。
        row1 = QHBoxLayout()
        row1.setSpacing(4)
        self.lbl_title = QLabel(_ui_t("project_filter.title"), self)
        row1.addWidget(self.lbl_title)
        self.mode_combo = QComboBox(self)
        for mode, key in _MODE_KEYS.items():
            self.mode_combo.addItem(_ui_t(key), mode)
        self.mode_combo.setToolTip(
            _ui_t("ui.chrome.include_records_pass_if_any_checked_project_name_matches_exclude_records_are_excluded_if_any_checked_project_name_matches")
        )
        self.mode_combo.currentIndexChanged.connect(self._mark_pending)
        row1.addWidget(self.mode_combo)
        self.match_combo = QComboBox(self)
        for mode, key in _MATCH_MODE_KEYS.items():
            self.match_combo.addItem(_ui_t(key), mode)
        self.match_combo.setToolTip(
            _ui_t("ui.chrome.exact_match_61_matches_standalone_61_or_61_irving_ave_not_6113_761_fuzzy_match_61_matches_any_field_containing_61")
        )
        self.match_combo.currentIndexChanged.connect(self._on_match_mode_changed)
        row1.addWidget(self.match_combo)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(_ui_t("ui.chrome.enter_project_name_or_address_fragment_e_g_61_1049_214"))
        self.search.textChanged.connect(self._on_search)
        row1.addWidget(self.search, 1)
        self.btn_add_term = QPushButton(_ui_t("project_filter.add_term"), self)
        self.btn_add_term.setToolTip(_ui_t("ui.chrome.add_current_input_to_filter_tags_above_does_not_refresh_the_data_display_panel"))
        self.btn_add_term.clicked.connect(self.add_current_term)
        row1.addWidget(self.btn_add_term)
        from . import CONFIRM_FILTER_BTN_STYLE
        self.btn_apply = QPushButton(_ui_t("filter.apply"), self)
        self.btn_apply.setStyleSheet(CONFIRM_FILTER_BTN_STYLE)
        self.btn_apply.setToolTip(_ui_t("ui.chrome.confirm_current_project_filter_conditions_and_refresh_the_data_display_panel"))
        self.btn_apply.clicked.connect(self.apply_filter)
        row1.addWidget(self.btn_apply)
        self.btn_clear = QPushButton(_ui_t("common.clear"), self)
        self.btn_clear.setToolTip(_ui_t("ui.chrome.clear_main_filter_tags_secondary_inputs_and_all_manual_unchecked_selections"))
        self.btn_clear.clicked.connect(self.clear)
        row1.addWidget(self.btn_clear)
        layout.addLayout(row1)

        # Row 1.5 — selected project chips.
        self.chip_row = QHBoxLayout()
        self.chip_row.setSpacing(4)
        self.lbl_added_terms = QLabel(_ui_t("project_filter.added_terms.label"), self)
        self.chip_row.addWidget(self.lbl_added_terms)
        self.chip_container = QWidget(self)
        self.chip_layout = QHBoxLayout(self.chip_container)
        self.chip_layout.setContentsMargins(0, 0, 0, 0)
        self.chip_layout.setSpacing(4)
        self.chip_row.addWidget(self.chip_container, 1)
        layout.addLayout(self.chip_row)

        # Row 2 — 二次包含 / 二次不包含。
        row2 = QHBoxLayout()
        row2.setSpacing(4)
        self.lbl_secondary_include = QLabel(
            _ui_t("project_filter.secondary_include.label"), self
        )
        row2.addWidget(self.lbl_secondary_include)
        self.include_input = QLineEdit(self)
        self.include_input.setPlaceholderText(_ui_t("ui.chrome.further_narrow_multiple_conditions_separated_by_newline_or_comma_treated_as_text"))
        self.include_input.textChanged.connect(self._on_refine)
        row2.addWidget(self.include_input, 1)
        self.lbl_secondary_exclude = QLabel(
            _ui_t("project_filter.secondary_exclude.label"), self
        )
        row2.addWidget(self.lbl_secondary_exclude)
        self.exclude_input = QLineEdit(self)
        self.exclude_input.setPlaceholderText(_ui_t("ui.chrome.further_exclude_multiple_conditions_separated_by_newline_or_comma_treated_as_text"))
        self.exclude_input.textChanged.connect(self._on_refine)
        row2.addWidget(self.exclude_input, 1)
        layout.addLayout(row2)

        # 候选区(列表 + 工具按钮 + 提示) 打包进一个面板 self._candidate_panel。
        # owner 2026-06-08: 候选太多、固定在 ribbon 里高度永远被夹住、滚动条显示不全 →
        # 改成「点输入框就像单元格下拉筛选那样弹出**浮层下拉**」。浮层是独立顶层窗口,
        # 高度按屏幕算, 不受 ribbon/控件区高度限制, 列表滚动条永远完整可用。
        # 平时(失焦)面板嵌在 self._panel_slot 里随筛选页显示; 聚焦输入/列表时整块移进浮层。
        self._candidate_panel = QWidget(self)
        cp = QVBoxLayout(self._candidate_panel)
        cp.setContentsMargins(0, 0, 0, 0)
        cp.setSpacing(4)

        # ④ 所见即所得：CheckListWidget = 点行或点 checkbox 都切换勾选(单次)，
        # NoSelection 去掉多选高亮，勾选(CheckState)是唯一筛选口径（Excel/WPS 式）。
        self.list_widget = CheckListWidget(self)
        self._list_default_h = 150
        self.list_widget.setMinimumHeight(self._list_default_h)
        self.list_widget.itemChanged.connect(self._on_item_changed)
        # WPS/Excel 式右键: 仅筛选此项 / 反选 / 全选 / 全不选 (统一筛选设计语言)。
        self.list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self._on_list_context_menu)
        cp.addWidget(self.list_widget, 1)

        # 统计 + 全选/反选/全不选 工具按钮。
        bottom = QHBoxLayout()
        bottom.setSpacing(4)
        self.lbl_stats = QLabel(_ui_t("project_filter.stats.empty"))
        self.lbl_stats.setStyleSheet("color:#5f6368;")
        bottom.addWidget(self.lbl_stats)
        bottom.addStretch()
        self.btn_select_all = QPushButton(_ui_t("project_filter.select_all_visible"), self)
        self.btn_select_all.clicked.connect(self._select_all_visible)
        self.btn_select_invert = QPushButton(_ui_t("ui.chrome.invert"), self)
        self.btn_select_invert.setToolTip(_ui_t("ui.chrome.toggle_checked_and_unchecked_in_visible_items"))
        self.btn_select_invert.clicked.connect(self._invert_visible)
        self.btn_select_none = QPushButton(_ui_t("project_filter.clear_visible"), self)
        self.btn_select_none.clicked.connect(self._select_none_visible)
        bottom.addWidget(self.btn_select_all)
        bottom.addWidget(self.btn_select_invert)
        bottom.addWidget(self.btn_select_none)
        cp.addLayout(bottom)

        cp.addWidget(self._hline())
        self.hint = QLabel(
            _ui_t("project_filter.interaction_hint")
        )
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#5f6368; font-size: 11px;")
        cp.addWidget(self.hint)

        # slot 永远留在主布局占位; 浮层打开时把 panel 移进浮层, 关闭时移回 slot
        # (只搬这一个 widget, 不动主布局, 避免重排出错)。
        self._panel_slot = QWidget(self)
        ps = QVBoxLayout(self._panel_slot)
        ps.setContentsMargins(0, 0, 0, 0)
        ps.setSpacing(0)
        ps.addWidget(self._candidate_panel, 1)
        layout.addWidget(self._panel_slot, 1)

        self._refresh_chips()

        # ---- 浮层下拉状态 -------------------------------------------------
        self._popup = None  # 顶层浮层窗(懒建)
        self._popup_layout = None
        self._popup_open = False
        self._list_is_expanded = False  # 兼容旧字段: 等同 _popup_open

        # 点输入框/列表 → 弹出浮层; 失焦(短延时, 焦点仍在筛选区/浮层内则不收)→ 收起。
        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.setInterval(180)
        self._collapse_timer.timeout.connect(self._maybe_collapse_list)
        self._expand_triggers = (
            self.search, self.include_input, self.exclude_input, self.list_widget,
        )
        for w in self._expand_triggers:
            w.installEventFilter(self)

    def retranslate_ui(self) -> None:
        """Render system chrome in the current language without changing filter state."""
        self.lbl_title.setText(_ui_t("project_filter.title"))
        for combo, keys in (
            (self.mode_combo, _MODE_KEYS),
            (self.match_combo, _MATCH_MODE_KEYS),
        ):
            current = combo.currentData()
            combo.blockSignals(True)
            try:
                for index in range(combo.count()):
                    value = str(combo.itemData(index) or "")
                    if value in keys:
                        combo.setItemText(index, _ui_t(keys[value]))
                selected = combo.findData(current)
                if selected >= 0:
                    combo.setCurrentIndex(selected)
            finally:
                combo.blockSignals(False)
        self.mode_combo.setToolTip(
            _ui_t("ui.chrome.include_records_pass_if_any_checked_project_name_matches_exclude_records_are_excluded_if_any_checked_project_name_matches")
        )
        self.match_combo.setToolTip(
            _ui_t("ui.chrome.exact_match_61_matches_standalone_61_or_61_irving_ave_not_6113_761_fuzzy_match_61_matches_any_field_containing_61")
        )
        self.search.setPlaceholderText(
            _ui_t("ui.chrome.enter_project_name_or_address_fragment_e_g_61_1049_214")
        )
        self.btn_add_term.setText(_ui_t("project_filter.add_term"))
        self.btn_add_term.setToolTip(
            _ui_t("ui.chrome.add_current_input_to_filter_tags_above_does_not_refresh_the_data_display_panel")
        )
        self.btn_apply.setText(_ui_t("filter.apply"))
        self.btn_apply.setToolTip(
            _ui_t("ui.chrome.confirm_current_project_filter_conditions_and_refresh_the_data_display_panel")
        )
        self.btn_clear.setText(_ui_t("common.clear"))
        self.btn_clear.setToolTip(
            _ui_t("ui.chrome.clear_main_filter_tags_secondary_inputs_and_all_manual_unchecked_selections")
        )
        self.lbl_added_terms.setText(_ui_t("project_filter.added_terms.label"))
        self.lbl_secondary_include.setText(_ui_t("project_filter.secondary_include.label"))
        self.lbl_secondary_exclude.setText(_ui_t("project_filter.secondary_exclude.label"))
        self.include_input.setPlaceholderText(
            _ui_t("ui.chrome.further_narrow_multiple_conditions_separated_by_newline_or_comma_treated_as_text")
        )
        self.exclude_input.setPlaceholderText(
            _ui_t("ui.chrome.further_exclude_multiple_conditions_separated_by_newline_or_comma_treated_as_text")
        )
        self.btn_select_all.setText(_ui_t("project_filter.select_all_visible"))
        self.btn_select_invert.setText(_ui_t("ui.chrome.invert"))
        self.btn_select_invert.setToolTip(
            _ui_t("ui.chrome.toggle_checked_and_unchecked_in_visible_items")
        )
        self.btn_select_none.setText(_ui_t("project_filter.clear_visible"))
        self.hint.setText(_ui_t("project_filter.interaction_hint"))
        self._update_stats()
        self._refresh_chips()
        self._refresh_list(mark_pending=False)

    # ---- 候选区浮层下拉 (owner 2026-06-08, Excel 单元格筛选式) -------------
    def eventFilter(self, obj, event):  # noqa: N802 (Qt override)
        et = event.type()
        if obj in self._expand_triggers:
            if et == QEvent.Type.FocusIn:
                self._collapse_timer.stop()
                self._expand_list()
            elif et == QEvent.Type.FocusOut:
                self._collapse_timer.start()
        return super().eventFilter(obj, event)

    def _ensure_popup(self) -> None:
        if self._popup is not None:
            return
        # 顶层无边框工具窗: 浮在主窗之上, 不进任务栏, 不抢焦点(WA_ShowWithoutActivating
        # → 弹出时输入框仍保持焦点, 可继续打字过滤)。高度按屏幕算, 不受 ribbon 限制。
        host = self.window() or self
        popup = QWidget(
            host,
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint,
        )
        popup.setObjectName("projFilterPopup")
        popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        popup.setStyleSheet(
            "#projFilterPopup { background:#ffffff; border:1px solid #9aa0a6; }"
        )
        pl = QVBoxLayout(popup)
        pl.setContentsMargins(6, 6, 6, 6)
        pl.setSpacing(4)
        self._popup = popup
        self._popup_layout = pl

    def _expand_list(self) -> None:
        """弹出浮层下拉, 把候选面板整块移进去(独立顶层窗, 不受高度上限)。"""
        if self._popup_open:
            return
        # 先在面板还嵌在 slot 里时取锚点(slot 左上角的全局坐标)。
        anchor_tl = self._panel_slot.mapToGlobal(QPoint(0, 0))
        anchor_w = max(self.width(), self._panel_slot.width(), 480)
        self._ensure_popup()
        self._popup_layout.addWidget(self._candidate_panel, 1)  # 从 slot 移入浮层
        self._popup_open = True
        self._list_is_expanded = True
        self._position_popup(anchor_tl, anchor_w)
        self._popup.show()
        self._popup.raise_()
        self.listExpandChanged.emit(True)

    def _position_popup(self, anchor_tl: QPoint, anchor_w: int) -> None:
        from PyQt6.QtWidgets import QApplication

        x, y = anchor_tl.x(), anchor_tl.y()
        screen = QApplication.screenAt(anchor_tl) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            # 从锚点往下铺到屏幕底部留 16px; 宽度不超出屏幕右缘。
            height = max(220, avail.bottom() - y - 16)
            width = min(anchor_w, avail.right() - x - 4)
        else:
            height, width = 480, anchor_w
        self._popup.setGeometry(x, y, max(320, width), height)

    def _collapse_list(self) -> None:
        """收起浮层, 把候选面板移回 slot(嵌回筛选页)。"""
        if not self._popup_open:
            return
        self._popup_open = False
        self._list_is_expanded = False
        if self._popup is not None:
            self._popup.hide()
        # 移回 slot(布局自动从浮层摘出再嵌回)。
        self._panel_slot.layout().addWidget(self._candidate_panel, 1)
        self.listExpandChanged.emit(False)

    def _maybe_collapse_list(self) -> None:
        from PyQt6.QtWidgets import QApplication

        fw = QApplication.focusWidget()
        if fw is not None:
            # 焦点仍在筛选输入/候选列表 → 保持。
            if fw in self._expand_triggers or self.isAncestorOf(fw):
                return
            # 焦点落在浮层内的控件(列表/全选按钮等) → 保持。
            if self._popup is not None and (
                fw is self._popup or self._popup.isAncestorOf(fw)
            ):
                return
        self._collapse_list()

    # ---- public API ------------------------------------------------------
    def set_project_names(self, names: Iterable[str]) -> None:
        """Replace the candidate pool with these project-name strings.

        Duplicates are collapsed case-insensitively. The list is sorted
        by case-folded name so the UI is stable across reloads.
        """
        seen: Set[str] = set()
        ordered: List[str] = []
        for n in names or []:
            s = str(n or "").strip()
            if not s:
                continue
            key = s.casefold()
            if key in seen:
                continue
            seen.add(key)
            ordered.append(s)
        ordered.sort(key=lambda s: s.casefold())
        self._all_names = ordered
        # Drop unchecks for names that no longer exist (workbook changed).
        existing = {n.casefold() for n in ordered}
        self._user_unchecked &= existing
        self._confirmed_selected_names = {
            n for n in self._confirmed_selected_names if n.casefold() in existing
        }
        self._refresh_list(mark_pending=False)

    # 兼容旧接口：传入 ProjectIndex 时，从中抽取 parent 项目名称作为候选。
    def set_index(self, index) -> None:
        if index is None:
            return
        try:
            names = [p.name for p in index.parent_projects() if getattr(p, "name", "")]
        except Exception:
            names = []
        if names:
            self.set_project_names(names)

    # 兼容旧接口：旧版会把未匹配地址塞回 widget；新流程不再需要。
    def set_unmatched(self, _tokens) -> None:  # pragma: no cover - legacy shim
        return

    def state(self) -> ProjectFilterState:
        selected: Set[str] = set(self._confirmed_selected_names)
        groups = [FilterGroup(label=g.label, members=set(g.members))
                  for g in self._confirmed_groups if g.members]
        return ProjectFilterState(
            selected_names=selected,
            keyword=self.search.text().strip(),
            include_terms=_split_terms(self.include_input.text()),
            exclude_terms=_split_terms(self.exclude_input.text()),
            mode=self._confirmed_mode,
            match_mode=self._confirmed_match_mode,
            confirmed=self._confirmed,
            groups=groups,
        )

    def set_confirmed_names(
        self,
        names: Iterable[str],
        *,
        emit: bool = True,
        group_label: str = "",
    ) -> None:
        """以"一组"项目名直接固化筛选 (供成本汇总钻取等外部调用使用)。

        默认把传入 names 作为单一 group; 调用方若想跳过矩阵, 不传 group_label
        即可(单 group 不会触发矩阵)。
        """
        selected = {str(n or "").strip() for n in (names or []) if str(n or "").strip()}
        self.search.blockSignals(True)
        self.include_input.blockSignals(True)
        self.exclude_input.blockSignals(True)
        try:
            self.search.clear()
            self.include_input.clear()
            self.exclude_input.clear()
        finally:
            self.search.blockSignals(False)
            self.include_input.blockSignals(False)
            self.exclude_input.blockSignals(False)
        self._filter_terms = []
        self._pending_groups = []
        label = (group_label or "").strip() or (next(iter(selected), "") if selected else "")
        self._confirmed_terms = list(selected)
        self._confirmed_selected_names = set(selected)
        self._confirmed_groups = (
            [
                FilterGroup(
                    label=label or _ui_t("project_filter.group.all"),
                    members=set(selected),
                )
            ]
            if selected else []
        )
        self._confirmed_mode = MODE_INCLUDE
        self._confirmed_match_mode = MATCH_EXACT
        self._confirmed = True
        self.mode_combo.setCurrentIndex(self.mode_combo.findData(MODE_INCLUDE))
        self.match_combo.setCurrentIndex(self.match_combo.findData(MATCH_EXACT))
        self._refresh_chips()
        self._refresh_list(mark_pending=False)
        if emit:
            self.filterChanged.emit()

    def clear(self) -> None:
        self.search.blockSignals(True)
        self.include_input.blockSignals(True)
        self.exclude_input.blockSignals(True)
        try:
            self.search.clear()
            self.include_input.clear()
            self.exclude_input.clear()
        finally:
            self.search.blockSignals(False)
            self.include_input.blockSignals(False)
            self.exclude_input.blockSignals(False)
        self._user_unchecked.clear()
        self._filter_terms.clear()
        self._pending_groups.clear()
        self._confirmed_terms.clear()
        self._confirmed_selected_names.clear()
        self._confirmed_groups.clear()
        self._confirmed_mode = _canonical_mode(self.mode_combo.currentData())
        self._confirmed_match_mode = _canonical_match_mode(self.match_combo.currentData())
        self._confirmed = False
        self._refresh_chips()
        self._refresh_list(mark_pending=False)

    def add_current_term(self) -> None:
        """把当前搜索关键字 + 列表里勾选/选中的项目名冻结成一个 group。"""
        term = self.search.text().strip()
        # ④ 只认勾选：当前 group 的成员 = 列表里「已勾选」的可见项目名（不含高亮选中）。
        members = set(self._checked_visible_names())
        candidate_set = set(self._matched_names())
        if candidate_set:
            members &= candidate_set
        if not members and not term:
            return
        label = term or (
            sorted(members, key=str.casefold)[0]
            if members
            else _ui_t("project_filter.group.unnamed")
        )
        # 同一 label 的 group 已存在时,把 members 合并进去而不是重复添加
        existing = next(
            (g for g in self._pending_groups if g.label.casefold() == label.casefold()),
            None,
        )
        if existing is not None:
            existing.members |= members
        else:
            self._pending_groups.append(FilterGroup(label=label, members=set(members)))
        if term:
            self._add_term(term)
        # 重置搜索输入框 + 重置勾选状态, 准备添加下一组
        self.search.blockSignals(True)
        try:
            self.search.clear()
        finally:
            self.search.blockSignals(False)
        self._user_unchecked.clear()
        self._refresh_chips()
        self._refresh_list(mark_pending=True)

    def apply_filter(self) -> None:
        """把 pending_groups + 当前列表勾选合并为 confirmed_groups 并 emit。

        如果当前搜索框/列表里还有未"添加筛选项目"的内容, 会自动当作一个匿名
        group 加入 (兼容用户只想做"单 batch"筛选的旧用法)。
        """
        current = self.search.text().strip()
        if current:
            self._add_term(current)
            self.search.blockSignals(True)
            try:
                self.search.clear()
            finally:
                self.search.blockSignals(False)
        # 兜底 group: 列表里勾选了但还没点"添加筛选项目"的项目名当作单批（只认勾选）
        candidate_names = self._matched_names()
        checked_visible = set(self._checked_visible_names())
        if candidate_names:
            candidate_set = set(candidate_names)
            stray = {n for n in checked_visible if n in candidate_set}
        else:
            stray = set()
        # 去掉已经在 pending_groups 里出现过的成员, 避免重复
        already_in_groups = set().union(*(g.members for g in self._pending_groups))
        stray -= already_in_groups
        groups: List[FilterGroup] = list(self._pending_groups)
        if stray:
            label = current or (
                sorted(stray, key=str.casefold)[0]
                if stray
                else _ui_t("project_filter.group.unnamed")
            )
            # 与已有 group 同名时合并
            existing = next(
                (g for g in groups if g.label.casefold() == label.casefold()),
                None,
            )
            if existing is not None:
                existing.members |= stray
            else:
                groups.append(FilterGroup(label=label, members=set(stray)))
        # 如果什么也没勾、也没 chip,则退化为 chip 关键字本身 (兼容旧行为)
        if not groups and self._filter_terms:
            groups = [
                FilterGroup(label=t, members={t})
                for t in self._filter_terms
            ]
        self._confirmed_groups = [g for g in groups if g.members]
        self._confirmed_terms = list(self._filter_terms)
        self._confirmed_selected_names = set()
        for g in self._confirmed_groups:
            self._confirmed_selected_names |= g.members
        # 重置 pending 以便下次重新分批
        self._pending_groups = []
        self._confirmed_mode = _canonical_mode(self.mode_combo.currentData())
        self._confirmed_match_mode = _canonical_match_mode(self.match_combo.currentData())
        self._confirmed = True
        self._refresh_chips()
        self._refresh_list(mark_pending=False)
        # 「确认筛选」是终点动作 → 收起浮层下拉, 别再挡着下方数据展示栏。
        self._collapse_list()
        self.filterChanged.emit()

    # ---- helpers ---------------------------------------------------------
    def _hline(self) -> QFrame:
        f = QFrame(self)
        f.setFrameShape(QFrame.Shape.HLine)
        f.setFrameShadow(QFrame.Shadow.Sunken)
        return f

    def _matched_names(self) -> List[str]:
        q = self.search.text().strip()
        term_filters = list(self._filter_terms)
        inc = _split_terms(self.include_input.text())
        exc = _split_terms(self.exclude_input.text())
        matched: List[str] = []
        for n in self._all_names:
            primary_terms = [t for t in term_filters + ([q] if q else []) if t]
            if primary_terms and not any(self._name_matches(n, t) for t in primary_terms):
                continue
            if inc and not all(self._name_matches(n, t) for t in inc):
                continue
            if exc and any(self._name_matches(n, t) for t in exc):
                continue
            matched.append(n)
        return matched

    def _refresh_list(self, *, mark_pending: bool = True) -> None:
        t0 = time.perf_counter()
        self.list_widget.blockSignals(True)
        try:
            self.list_widget.clear()
            if self._confirmed and self._confirmed_selected_names:
                names = [
                    name for name in self._all_names
                    if name in self._confirmed_selected_names
                ]
            else:
                names = self._matched_names()
            for name in names:
                it = QListWidgetItem(_project_identity_display(name))
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                checked = name.casefold() not in self._user_unchecked
                it.setCheckState(
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                )
                it.setData(Qt.ItemDataRole.UserRole, name)
                self.list_widget.addItem(it)
            # A3: 没有候选时给一条说明占位行(不可勾选/不可选/灰色), 区分「数据未就绪」与「无匹配」,
            # 取代纯空白带来的困惑。占位行无 UserRole, 故不进统计/不进勾选范围。
            if not names:
                self.list_widget.addItem(self._make_placeholder_item())
        finally:
            self.list_widget.blockSignals(False)
        self._update_stats()
        if mark_pending:
            self._mark_pending()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if not self._all_names:
            log.warning(
                "项目筛选候选为空: _all_names 未填充(数据可能尚未加载完成)。"
            )
        elif elapsed_ms >= _SLOW_REFRESH_MS:
            log.warning(
                "项目筛选刷新较慢: %.0fms, 候选池=%d, 命中=%d。",
                elapsed_ms, len(self._all_names), len(names),
            )
        else:
            log.debug(
                "项目筛选刷新 %.1fms, 候选池=%d, 命中=%d。",
                elapsed_ms, len(self._all_names), len(names),
            )

    def _make_placeholder_item(self) -> QListWidgetItem:
        key = (
            "project_filter.placeholder.not_ready"
            if not self._all_names
            else "project_filter.placeholder.no_match"
        )
        text = _ui_t(key)
        it = QListWidgetItem(text)
        # 不可勾选/不可选中/禁用样式; 不设 UserRole → 统计与勾选逻辑都会跳过它。
        it.setFlags(Qt.ItemFlag.NoItemFlags)
        it.setForeground(Qt.GlobalColor.gray)
        return it

    def _update_stats(self) -> None:
        # 只统计真实候选项(带 UserRole 的), 跳过占位说明行。
        real = 0
        checked = 0
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.data(Qt.ItemDataRole.UserRole) is None:
                continue
            real += 1
            if item.checkState() == Qt.CheckState.Checked:
                checked += 1
        if not self._all_names:
            self.lbl_stats.setText(_ui_t("project_filter.names_not_loaded"))
        else:
            self.lbl_stats.setText(
                _ui_t("project_filter.stats").format(candidate_count=real, selected_count=checked, total_count=len(self._all_names))
            )

    def _checked_visible_names(self) -> List[str]:
        names: List[str] = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() != Qt.CheckState.Checked:
                continue
            name = item.data(Qt.ItemDataRole.UserRole)
            if name:
                names.append(str(name))
        return names

    def _on_search(self, _text: str) -> None:
        # 主搜索变化时不重置已手动取消勾选的条目，保留用户偏好；
        # 用户主动点"清空"才会重置。
        self._schedule_refresh_list()

    def _on_refine(self, _text: str) -> None:
        self._schedule_refresh_list()

    def _schedule_refresh_list(self) -> None:
        self._refresh_timer.start()

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        name = item.data(Qt.ItemDataRole.UserRole)
        if not name:
            return
        key = str(name).casefold()
        if item.checkState() == Qt.CheckState.Checked:
            self._user_unchecked.discard(key)
        else:
            self._user_unchecked.add(key)
        self._update_stats()
        self._mark_pending()

    def _select_all_visible(self) -> None:
        self.list_widget.blockSignals(True)
        try:
            for i in range(self.list_widget.count()):
                it = self.list_widget.item(i)
                it.setCheckState(Qt.CheckState.Checked)
                name = it.data(Qt.ItemDataRole.UserRole)
                if name:
                    self._user_unchecked.discard(str(name).casefold())
        finally:
            self.list_widget.blockSignals(False)
        self._update_stats()
        self._mark_pending()

    def _select_none_visible(self) -> None:
        self.list_widget.blockSignals(True)
        try:
            for i in range(self.list_widget.count()):
                it = self.list_widget.item(i)
                it.setCheckState(Qt.CheckState.Unchecked)
                name = it.data(Qt.ItemDataRole.UserRole)
                if name:
                    self._user_unchecked.add(str(name).casefold())
        finally:
            self.list_widget.blockSignals(False)
        self._update_stats()
        self._mark_pending()

    def _select_only_visible(self, target: QListWidgetItem) -> None:
        """WPS"仅筛选此项": 只勾选 target, 其余可见项全不勾 —— 例如一键只看"未识别"。"""
        if target is None:
            return
        self.list_widget.blockSignals(True)
        try:
            for i in range(self.list_widget.count()):
                it = self.list_widget.item(i)
                name = it.data(Qt.ItemDataRole.UserRole)
                if it is target:
                    it.setCheckState(Qt.CheckState.Checked)
                    if name:
                        self._user_unchecked.discard(str(name).casefold())
                else:
                    it.setCheckState(Qt.CheckState.Unchecked)
                    if name:
                        self._user_unchecked.add(str(name).casefold())
        finally:
            self.list_widget.blockSignals(False)
        self._update_stats()
        self._mark_pending()

    def _invert_visible(self) -> None:
        """反选可见项的勾选状态。"""
        self.list_widget.blockSignals(True)
        try:
            for i in range(self.list_widget.count()):
                it = self.list_widget.item(i)
                name = it.data(Qt.ItemDataRole.UserRole)
                now_checked = it.checkState() == Qt.CheckState.Checked
                it.setCheckState(Qt.CheckState.Unchecked if now_checked else Qt.CheckState.Checked)
                if name:
                    if now_checked:
                        self._user_unchecked.add(str(name).casefold())
                    else:
                        self._user_unchecked.discard(str(name).casefold())
        finally:
            self.list_widget.blockSignals(False)
        self._update_stats()
        self._mark_pending()

    def _on_list_context_menu(self, pos) -> None:
        menu = QMenu(self)
        item = self.list_widget.itemAt(pos)
        if item is not None:
            menu.addAction(_ui_t("project_filter.only_this_item"), lambda: self._select_only_visible(item))
            menu.addSeparator()
        menu.addAction(_ui_t("project_filter.select_all_visible"), self._select_all_visible)
        menu.addAction(_ui_t("ui.chrome.invert"), self._invert_visible)
        menu.addAction(_ui_t("project_filter.clear_visible"), self._select_none_visible)
        menu.exec(self.list_widget.viewport().mapToGlobal(pos))

    def _add_term(self, term: str) -> None:
        clean = str(term or "").strip()
        if not clean:
            return
        existing = {t.casefold() for t in self._filter_terms}
        if clean.casefold() not in existing:
            self._filter_terms.append(clean)
        self._mark_pending()

    def _remove_term(self, term: str) -> None:
        key = str(term or "").casefold()
        self._filter_terms = [t for t in self._filter_terms if t.casefold() != key]
        self._mark_pending()
        self._refresh_chips()
        self._refresh_list()

    def _chip_names(self) -> List[str]:
        """⑦ 「已添加」要显示的项目名 = 当前(pending 优先, 否则已确认)分组成员 +
        外部固化的 confirmed_selected_names 之并集, 去重后一名一 chip(不再合并成 "N项")。"""
        groups = self._pending_groups if self._pending_groups else (
            self._confirmed_groups if self._confirmed else []
        )
        seen: set = set()
        out: List[str] = []
        for g in groups:
            for m in g.members:
                k = str(m).casefold()
                if k not in seen:
                    seen.add(k)
                    out.append(m)
        if not self._pending_groups:
            for n in self._confirmed_selected_names:
                k = str(n).casefold()
                if k not in seen:
                    seen.add(k)
                    out.append(n)
        return sorted(out, key=str.casefold)

    def _refresh_chips(self) -> None:
        while self.chip_layout.count():
            item = self.chip_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        # 只显示实际被筛选的项目名称 chip（一名一个 ×）。
        # 搜索关键字是内部候选过滤器，不单独渲染成 chip，避免"1343"与
        # "1343 Encina Dr…"同时出现造成混乱。
        names = self._chip_names()
        if not names:
            empty = QLabel(_ui_t("project_filter.no_terms"))
            empty.setStyleSheet("color:#9aa0a6;")
            self.chip_layout.addWidget(empty)
            self.chip_layout.addStretch()
            return
        for name in names:
            self.chip_layout.addWidget(self._make_name_chip(name))
        self.chip_layout.addStretch()

    def _make_name_chip(self, name: str) -> QPushButton:
        btn = QPushButton(f"{_project_identity_display(name)}  ×", self)
        btn.setToolTip(_ui_t("ui.chrome.click_to_cancel_filtering_by_this_project_name"))
        btn.setStyleSheet(
            "QPushButton { background:#E8F0FE; color:#174EA6; "
            "border:1px solid #C6DAFC; border-radius:10px; padding:2px 10px; }"
        )
        btn.clicked.connect(lambda _c=False, n=name: self._remove_chip_name(n))
        return btn

    def _remove_chip_name(self, name: str) -> None:
        """删除单个项目名称的筛选: 从所有分组成员/已确认集合里移除 + 列表取消勾选 + 刷新。"""
        key = str(name or "").strip().casefold()
        if not key:
            return
        for glist in (self._pending_groups, self._confirmed_groups):
            for g in glist:
                g.members = {m for m in g.members if str(m).casefold() != key}
            glist[:] = [g for g in glist if g.members]
        self._confirmed_selected_names = {
            n for n in self._confirmed_selected_names if str(n).casefold() != key
        }
        # 同步取消候选列表里的勾选(所见即所得)。
        self._user_unchecked.add(key)
        self.list_widget.blockSignals(True)
        try:
            for i in range(self.list_widget.count()):
                it = self.list_widget.item(i)
                if str(it.data(Qt.ItemDataRole.UserRole) or "").casefold() == key:
                    it.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self.list_widget.blockSignals(False)
        self._update_stats()
        self._refresh_chips()
        if self._confirmed:
            # 已确认状态删一个名字 → 立即按剩余条件重新筛选。
            self.filterChanged.emit()
        else:
            self._mark_pending()

    def _make_term_chip(self, term: str) -> QPushButton:
        btn = QPushButton(f"{term}  ×", self)
        btn.setToolTip(_ui_t("ui.chrome.click_to_cancel_this_project_filter_keyword"))
        btn.setStyleSheet(
            "QPushButton { background:#E8F0FE; color:#174EA6; "
            "border:1px solid #C6DAFC; border-radius:10px; padding:2px 8px; }"
        )
        btn.clicked.connect(lambda _c=False, t=term: self._remove_term(t))
        return btn

    def _all_visible_groups(self) -> List[FilterGroup]:
        """返回 _refresh_chips 实际正在展示的 groups 列表的引用,以便编辑。"""
        if self._pending_groups:
            return self._pending_groups
        return self._confirmed_groups

    def _show_group_menu(self, idx: int) -> None:
        groups = self._all_visible_groups()
        if idx < 0 or idx >= len(groups):
            return
        group = groups[idx]
        menu = QMenu(self)
        rename_act = QAction(_ui_t("project_filter.group.rename_action"), menu)
        delete_act = QAction(_ui_t("project_filter.group.delete_action"), menu)
        list_act = QAction(_ui_t("project_filter.group.view_members_action").format(member_count=len(group.members)), menu)
        menu.addAction(rename_act)
        menu.addAction(list_act)
        menu.addSeparator()
        menu.addAction(delete_act)

        def do_rename():
            new_label, ok = QInputDialog.getText(
                self, _ui_t("project_filter.group.rename_title"), _ui_t("project_filter.group.new_name_prompt"), text=group.label,
            )
            if not ok:
                return
            new_label = (new_label or "").strip()
            if not new_label:
                return
            group.label = new_label
            self._refresh_chips()
            self._mark_pending_if_needed()

        def do_list():
            names = sorted(group.members, key=str.casefold)
            text = (
                "\n".join(_project_identity_display(name) for name in names)
                if names
                else _ui_t("project_filter.group.none")
            )
            QInputDialog.getMultiLineText(
                self, _ui_t('project_filter.group.members_title').format(group_name=group.label),
                _ui_t('project_filter.group.members_prompt'), text,
            )

        def do_delete():
            self._remove_group(idx)

        rename_act.triggered.connect(do_rename)
        delete_act.triggered.connect(do_delete)
        list_act.triggered.connect(do_list)
        menu.exec(self.cursor().pos())

    def _remove_group(self, idx: int) -> None:
        groups = self._all_visible_groups()
        if idx < 0 or idx >= len(groups):
            return
        del groups[idx]
        # 同步重算 _confirmed_selected_names
        if groups is self._confirmed_groups:
            self._confirmed_selected_names = set().union(
                *(g.members for g in self._confirmed_groups)
            )
            self.filterChanged.emit()
        self._refresh_chips()
        if groups is self._pending_groups:
            self._mark_pending()

    def _mark_pending_if_needed(self) -> None:
        # rename 只是改 label,本身不影响数据,但矩阵列名会变,因此 emit
        if self._confirmed:
            self.filterChanged.emit()

    def _mark_pending(self, *_args) -> None:
        self._confirmed = False

    def _on_match_mode_changed(self, *_args) -> None:
        self._mark_pending()
        self._refresh_list()

    def _name_matches(self, name: str, term: str) -> bool:
        return project_name_matches(name, term, self.match_combo.currentData())


def project_name_matches(name: str, term: str, match_mode: str = MATCH_EXACT) -> bool:
    """Return whether one project token matches a user-entered filter term."""
    needle = str(term or "").strip().casefold()
    hay = _project_identity_display(name).strip().casefold()
    if not needle:
        return True
    # R14: 中文输入扩展英文同义词一起匹配(命中任一即可, 含 contains 口径)。英文/无扩展 → 原逻辑。
    from costflow.services.filter_synonyms import expand_query

    expanded = expand_query(term)
    if len(expanded) > 1:
        return any(t in hay for t in expanded)
    if _canonical_match_mode(match_mode) == MATCH_FUZZY:
        return needle in hay
    if hay == needle:
        return True
    # Exact mode treats the input as a standalone word/number inside a token.
    # This lets "61" match "61 Irving Ave" while excluding "6113" and "761".
    pattern = r"(?<![0-9A-Za-z])" + re.escape(needle) + r"(?![0-9A-Za-z])"
    return re.search(pattern, hay) is not None
