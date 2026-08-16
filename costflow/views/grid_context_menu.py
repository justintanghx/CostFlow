"""Unified standard grid right-click menu (UI redesign §11.1 / §23).

All grids (main workbench and scoped sub-windows) build context menus through
this module so translate / download / AI / modify-details share one entry layout
and call ``RightClickActionService`` instead of duplicating action wiring.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QMenu, QWidget

from costflow.services.i18n import t as _ui_t
from costflow.services.right_click_actions import (
    ACTION_DOWNLOAD,
    ACTION_MODIFY_DETAILS,
    ACTION_TRANSLATE,
    MenuAction,
)

# Chinese labels shown in PyQt menus (service registry keeps English internally).
ACTION_LABELS_ZH = {
    ACTION_MODIFY_DETAILS: "查看修改详情 / 公式来源",
    ACTION_TRANSLATE: "翻译所选单元格",
    ACTION_DOWNLOAD: "下载所选行附件",
}
ACTION_TRANSLATION_KEYS = {
    ACTION_MODIFY_DETAILS: "menu.table.modify_details",
    ACTION_TRANSLATE: "menu.table.translate_cell",
    ACTION_DOWNLOAD: "menu.table.download_row_attachments",
}

# 条 6(右键梳理): 「查看修改详情/公式来源」已并入「查看单元格历史」, 故标准块去掉 MODIFY_DETAILS;
# 下载附件去重并限到 流程/科目视角(改由额外区的「下载此行附件」单项), 故标准块去掉 DOWNLOAD。
# 2026-06-24 大改造: 旧「AI 分析所选行」已退役; 新「AI 分析此流程造价」改走额外区右键项。
STANDARD_ACTION_ORDER = (ACTION_TRANSLATE,)


@dataclass
class GridContextMenuSection:
    """A block of custom menu entries inserted after the standard service block."""

    actions: list[
        tuple[str, Callable[[], None], bool]
        | tuple[str, Callable[[], None], bool, str]
    ] = field(default_factory=list)
    separator_before: bool = True


@dataclass
class GridContextMenuRequest:
    parent: QWidget
    global_pos: QPoint
    service_actions: Sequence[MenuAction]
    on_service_action: Callable[[str], None]
    copy_fn: Callable[[], None] | None = None
    paste_fn: Callable[[], None] | None = None
    hide_columns_fn: Callable[[], None] | None = None
    extra_sections: Sequence[GridContextMenuSection] = ()


def populate_standard_grid_context_menu(menu: QMenu, request: GridContextMenuRequest) -> None:
    """Fill *menu* with the redesign-standard action order.

    Menu entries are rebuilt on demand from stable action identities. Extra
    section labels are already localized by their owning feature."""

    actions_by_id = {action.action_id: action for action in request.service_actions}
    for action_id in STANDARD_ACTION_ORDER:
        action = actions_by_id.get(action_id)
        if action is None:
            continue
        label = _ui_t(
            ACTION_TRANSLATION_KEYS.get(action_id, ""),
            ACTION_LABELS_ZH.get(action_id, action.label),
        )
        act = menu.addAction(label)
        act.setProperty("costflow_action_id", action_id)
        act.setEnabled(action.allowed)
        if not action.allowed and action.reason:
            act.setToolTip(_ui_t("grid.action.unavailable"))
        act.triggered.connect(lambda _checked=False, aid=action_id: request.on_service_action(aid))

    has_standard = any(aid in actions_by_id for aid in STANDARD_ACTION_ORDER)
    if has_standard:
        menu.addSeparator()

    if request.copy_fn is not None:
        act_copy = menu.addAction(_ui_t("ui.chrome.copy_cell_ctrl_c"))
        act_copy.setProperty("costflow_action_id", "clipboard.copy_cell")
        act_copy.triggered.connect(request.copy_fn)
    if request.paste_fn is not None:
        act_paste = menu.addAction(_ui_t("ui.chrome.paste_ctrl_v"))
        act_paste.setProperty("costflow_action_id", "clipboard.paste")
        act_paste.triggered.connect(request.paste_fn)
    if request.hide_columns_fn is not None:
        act_hide = menu.addAction(_ui_t("ui.chrome.hide_selected_columns"))
        act_hide.setProperty("costflow_action_id", "columns.hide_selected")
        act_hide.triggered.connect(request.hide_columns_fn)

    clipboard_block = any(
        fn is not None for fn in (request.copy_fn, request.paste_fn, request.hide_columns_fn)
    )
    for section in request.extra_sections:
        if not section.actions:
            continue
        if section.separator_before and (has_standard or clipboard_block or menu.actions()):
            menu.addSeparator()
        for entry in section.actions:
            label, handler, enabled = entry[:3]
            act = menu.addAction(label)
            if len(entry) == 4 and str(entry[3] or "").strip():
                act.setProperty("costflow_action_id", str(entry[3]).strip())
            act.setEnabled(enabled)
            act.triggered.connect(lambda _checked=False, h=handler: h())


def build_grid_context_menu(request: GridContextMenuRequest) -> QMenu:
    """Build (do not exec) the standard grid context menu — useful for tests."""
    menu = QMenu(request.parent)
    populate_standard_grid_context_menu(menu, request)
    return menu


def show_standard_grid_context_menu(request: GridContextMenuRequest) -> None:
    menu = build_grid_context_menu(request)
    if not menu.actions():
        return
    menu.exec(request.global_pos)
