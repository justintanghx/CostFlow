"""Unified standard grid right-click menu (UI redesign §11.1 / §23).

All grids (main workbench and scoped sub-windows) build context menus through
this module so translate / download / AI / modify-details share one entry layout
and call ``RightClickActionService`` instead of duplicating action wiring.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QMenu, QWidget

from costflow.services.right_click_actions import (
    ACTION_AI_ANALYZE,
    ACTION_DOWNLOAD,
    ACTION_MODIFY_DETAILS,
    ACTION_RECONCILE,
    ACTION_TRANSLATE,
    MenuAction,
)

# Chinese labels shown in PyQt menus (service registry keeps English internally).
ACTION_LABELS_ZH = {
    ACTION_MODIFY_DETAILS: "查看修改详情 / 公式来源",
    ACTION_TRANSLATE: "翻译所选单元格",
    ACTION_DOWNLOAD: "下载所选行附件",
    ACTION_AI_ANALYZE: "AI 分析所选行…",
    ACTION_RECONCILE: "本地核对所选行（OCR对账）…",
}

# 条 6(右键梳理): 「查看修改详情/公式来源」已并入「查看单元格历史」, 故标准块去掉 MODIFY_DETAILS;
# 下载附件去重并限到 流程/科目视角(改由额外区的「下载此行附件」单项), 故标准块去掉 DOWNLOAD。
STANDARD_ACTION_ORDER = (
    ACTION_TRANSLATE,
    ACTION_AI_ANALYZE,
    ACTION_RECONCILE,
)


@dataclass
class GridContextMenuSection:
    """A block of custom menu entries inserted after the standard service block."""

    actions: list[tuple[str, Callable[[], None], bool]] = field(default_factory=list)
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

    E-M3(req#4): 菜单每次打开都重建, 故各项文字经 ``i18n.label`` 按中文原文翻译 → 自动随当前
    语言(英文界面显英文), 无需 retranslate; owner 特别强调右键菜单也要切。"""
    import costflow.i18n_strings  # noqa: F401 — 确保菜单标签已注册
    from costflow.services.i18n import label as _ml

    actions_by_id = {action.action_id: action for action in request.service_actions}
    for action_id in STANDARD_ACTION_ORDER:
        action = actions_by_id.get(action_id)
        if action is None:
            continue
        label = _ml(ACTION_LABELS_ZH.get(action_id, action.label))
        act = menu.addAction(label)
        act.setEnabled(action.allowed)
        if not action.allowed and action.reason:
            act.setToolTip(action.reason)
        act.triggered.connect(lambda _checked=False, aid=action_id: request.on_service_action(aid))

    has_standard = any(aid in actions_by_id for aid in STANDARD_ACTION_ORDER)
    if has_standard:
        menu.addSeparator()

    if request.copy_fn is not None:
        act_copy = menu.addAction(_ml("复制单元格 (Ctrl+C)"))
        act_copy.triggered.connect(request.copy_fn)
    if request.paste_fn is not None:
        act_paste = menu.addAction(_ml("粘贴 (Ctrl+V)"))
        act_paste.triggered.connect(request.paste_fn)
    if request.hide_columns_fn is not None:
        act_hide = menu.addAction(_ml("隐藏所选列"))
        act_hide.triggered.connect(request.hide_columns_fn)

    clipboard_block = any(
        fn is not None for fn in (request.copy_fn, request.paste_fn, request.hide_columns_fn)
    )
    for section in request.extra_sections:
        if not section.actions:
            continue
        if section.separator_before and (has_standard or clipboard_block or menu.actions()):
            menu.addSeparator()
        for label, handler, enabled in section.actions:
            act = menu.addAction(_ml(label))
            act.setEnabled(enabled)
            act.triggered.connect(handler)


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
