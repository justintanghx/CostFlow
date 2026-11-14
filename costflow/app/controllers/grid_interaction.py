"""Unified grid context menu, sort/filter channel wiring for MainWindow."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PyQt6.QtCore import QPoint

from costflow.services.i18n import t as _ui_t
from costflow.services.right_click_actions import (
    ACTION_DOWNLOAD,
    ACTION_MODIFY_DETAILS,
    MenuAction,
    SelectionResolver,
)
from costflow.views.grid_context_menu import (
    GridContextMenuRequest,
    GridContextMenuSection,
    build_grid_context_menu,
    show_standard_grid_context_menu,
)


class GridInteractionMixin:
    """Standard right-click menu and multi-cell selection for all v2 grids."""

    def _v2_source_data_context_actions(self, grid, row_id: str):
        """Adapt the cloud source-data controller actions to grid-menu entries."""
        if not hasattr(self, "_v2_source_data_menu_actions"):
            return []
        menu_actions = []
        labels = {
            "source_data.row": "menu.source_data.row",
            "source_data.project": "menu.source_data.project",
        }
        for action in self._v2_source_data_menu_actions(grid, row_id):
            if action.action_id == "source_data.row":
                callback = partial(self._v2_open_source_row_data, action.identity)
            elif action.action_id == "source_data.project":
                callback = partial(self._v2_open_project_source_data, action.project_id)
            else:
                continue
            menu_actions.append(
                (
                    _ui_t(labels[action.action_id], action.label),
                    callback,
                    action.enabled,
                    action.action_id,
                )
            )
        return menu_actions

    def _v2_selection_context_from_grid(
        self,
        grid,
        row_id: str,
        col_key: str,
        *,
        view_mode=None,
    ):
        """Build ``SelectionContext`` honoring current multi-cell / multi-row selection."""
        if grid is None:
            return self._v2_selection_context_for_action_service(
                row_id,
                col_key,
                grid=grid,
                view_mode=view_mode,
            )
        model = grid.grid_model()
        row_payloads = []
        for row in model.rows():
            values = dict(row.raw_cells or {})
            values.update(row.cells or {})
            source_row_id = str(values.get("row_id") or row.source_row_id or "")
            row_payloads.append(
                {
                    **values,
                    "source_row_id": source_row_id,
                    # Selection coordinates use the stable GridRow identity.
                    # A source projection also carries its own ``row_id``;
                    # allowing that value to overwrite this key makes every
                    # selected cloud row disappear from the action context.
                    "row_id": row.row_id,
                    "record_id": row.record_id,
                }
            )
        selected_cells: list[tuple[str, str]] = []
        try:
            for ix in grid.selectionModel().selectedIndexes():
                if not ix.isValid():
                    continue
                r = model.rows()[ix.row()]
                c = model.columns()[ix.column()]
                selected_cells.append((r.row_id, c.key))
        except Exception:
            selected_cells = []
        if not selected_cells:
            selected_cells = [(row_id, col_key)]
        active_mode = view_mode if view_mode is not None else self._v2_view_mode
        view_key = str(getattr(active_mode, "value", active_mode))
        return SelectionResolver().resolve(
            view_key=view_key,
            rows=row_payloads,
            selected_cells=selected_cells,
            anchor=(row_id, col_key),
        )

    def _v2_right_click_service_actions_from_grid(
        self,
        grid,
        row_id: str,
        col_key: str,
        *,
        view_mode=None,
    ):
        context = self._v2_selection_context_from_grid(
            grid,
            row_id,
            col_key,
            view_mode=view_mode,
        )
        # 条 6: 成本汇总视角去掉 翻译/下载/AI 等标准右键动作(那里用不上)。
        try:
            from costflow.views.grid_columns import ViewMode

            eff_mode = view_mode if view_mode is not None else getattr(self, "_v2_view_mode", None)
            if eff_mode == ViewMode.COST_SUMMARY:
                return ()
        except Exception:
            pass
        if self._v2_cloud_authority_active():
            return self._v2_cloud_right_click_actions(context, grid=grid)
        if self._costflow_db is None:
            return ()
        from costflow.services.right_click_actions import RightClickActionService

        return RightClickActionService(self._costflow_db).available_actions(context)

    def _v2_cloud_right_click_actions(self, context, *, grid=None):
        """Local downloads/details use already-visible rows, without permission HTTP."""
        reason = self._v2_download_context_error(context, grid=grid)
        allowed = not reason
        has_cells = bool(context.cells)
        has_download = any(str(row.flow_url or "").strip() for row in context.rows)
        return (
            MenuAction(
                ACTION_DOWNLOAD,
                "Download selected rows",
                allowed and has_download,
                reason or ("" if has_download else "no authoritative download link"),
            ),
            MenuAction(
                ACTION_MODIFY_DETAILS,
                "Modify details",
                allowed and has_cells,
                reason or ("" if has_cells else "no selected cell"),
            ),
        )

    def _v2_dispatch_right_click_action(
        self,
        action_id: str,
        *,
        grid,
        row_id: str,
        col_key: str,
        view_mode=None,
        context=None,
    ) -> None:
        if context is None:
            context = self._v2_selection_context_from_grid(
                grid,
                row_id,
                col_key,
                view_mode=view_mode,
            )
        if action_id == ACTION_DOWNLOAD:
            if self._v2_cloud_authority_active():
                self._v2_download_authoritative_selection(context, grid=grid)
                return
            seen: set[int] = set()
            for row in context.rows:
                rec_id = int(getattr(row, "record_id", -1))
                if rec_id < 0 or rec_id in seen:
                    continue
                seen.add(rec_id)
                self._v2_download_single_row(rec_id)
        elif action_id == ACTION_MODIFY_DETAILS:
            if self._v2_cloud_authority_active():
                self._v2_show_cloud_right_click_details(context)
                return
            self._v2_show_right_click_details(
                row_id,
                col_key,
                grid=grid,
                view_mode=view_mode,
                context=context,
            )

    def _v2_show_cloud_right_click_details(self, context) -> None:
        """Show only lineage/current values carried by the verified snapshot."""
        from PyQt6.QtWidgets import QMessageBox

        cell = context.anchor or (context.cells[0] if context.cells else None)
        if cell is None:
            QMessageBox.information(self, _ui_t('ui.modify_details.title'), _ui_t('ui.modify_details.no_selected_cell'))
            return
        details = (
            {
                "kind": "formula",
                "field_key": cell.field_key,
                "lineage": dict(cell.lineage),
            }
            if cell.lineage
            else {
                "kind": "authoritative",
                "field_key": cell.field_key,
                "current_value": cell.display_text,
                "message_key": "ui.modify_details.no_lineage",
            }
        )
        QMessageBox.information(
            self,
            _ui_t('ui.modify_details.title'),
            self._v2_format_modify_details_payload({"details": details}),
        )

    def _v2_build_grid_context_menu(
        self,
        grid,
        row_id: str,
        col_key: str,
        *,
        view_mode=None,
        hide_columns_fn=None,
        extra_sections=None,
    ):
        service_actions = self._v2_right_click_service_actions_from_grid(
            grid,
            row_id,
            col_key,
            view_mode=view_mode,
        )
        context = self._v2_selection_context_from_grid(
            grid,
            row_id,
            col_key,
            view_mode=view_mode,
        )

        download_binding = self._v2_download_binding(grid)

        def on_service(action_id: str) -> None:
            if action_id == ACTION_DOWNLOAD and download_binding != self._v2_download_binding(grid):
                self._v2_show_download_problem(_ui_t("download.selection.changed"))
                return
            self._v2_dispatch_right_click_action(
                action_id,
                grid=grid,
                row_id=row_id,
                col_key=col_key,
                view_mode=view_mode,
                context=context,
            )

        copy_fn = paste_fn = None
        if grid is not None:
            copy_fn = grid.copy_selection
            paste_fn = grid.paste_clipboard
        if hide_columns_fn is None and grid is self._v2_dyn_grid:
            def hide_columns_fn() -> None:
                self._v2_hide_selected_columns(col_key)

        return build_grid_context_menu(
            GridContextMenuRequest(
                parent=self,
                global_pos=grid.mapToGlobal(grid.rect().topLeft())
                if grid is not None
                else self.rect().topLeft(),
                service_actions=service_actions,
                on_service_action=on_service,
                copy_fn=copy_fn,
                paste_fn=paste_fn,
                hide_columns_fn=hide_columns_fn,
                extra_sections=tuple(extra_sections or ()),
            )
        )

    def _v2_dispatch_right_click_service_action(
        self,
        action_id: str,
        *,
        grid,
        row_id: str,
        col_key: str,
        view_mode=None,
    ) -> None:
        self._v2_dispatch_right_click_action(
            action_id,
            grid=grid,
            row_id=row_id,
            col_key=col_key,
            view_mode=view_mode,
        )

    def _v2_show_standard_grid_context_menu(
        self,
        grid,
        row_id: str,
        col_key: str,
        global_pos: QPoint,
        *,
        view_mode=None,
        hide_columns_fn=None,
        extra_sections=None,
    ) -> None:
        """Unified PyQt right-click menu for main and scoped grids."""
        service_actions = self._v2_right_click_service_actions_from_grid(
            grid,
            row_id,
            col_key,
            view_mode=view_mode,
        )
        context = self._v2_selection_context_from_grid(
            grid,
            row_id,
            col_key,
            view_mode=view_mode,
        )

        def on_service(action_id: str) -> None:
            self._v2_dispatch_right_click_action(
                action_id,
                grid=grid,
                row_id=row_id,
                col_key=col_key,
                view_mode=view_mode,
                context=context,
            )

        copy_fn = paste_fn = None
        if grid is not None:
            copy_fn = grid.copy_selection
            paste_fn = grid.paste_clipboard
        if hide_columns_fn is None and grid is self._v2_dyn_grid:
            def hide_columns_fn() -> None:
                self._v2_hide_selected_columns(col_key)

        show_standard_grid_context_menu(
            GridContextMenuRequest(
                parent=self,
                global_pos=global_pos,
                service_actions=service_actions,
                on_service_action=on_service,
                copy_fn=copy_fn,
                paste_fn=paste_fn,
                hide_columns_fn=hide_columns_fn,
                extra_sections=tuple(extra_sections or ()),
            )
        )

    def _v2_show_cell_history(
        self, record_id: int, col_key: str, *, grid=None, row_id: str = ""
    ) -> None:
        """打开「单元格历史」对话框，展示该 (record_id, 列) 的全部 old→new 修改。

        条 6: 原「查看修改详情 / 公式来源」已并入本弹窗——顶部附带 公式来源 / 覆盖 / 冲突。
        """
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            from costflow.views.cell_history_dialog import CellHistoryDialog
            from costflow.views.grid_columns import COLUMN_BY_KEY

            # 审计重做(owner 2026-06-16): 读统一审计账 audit_log(entity_type='cell'), 按
            # (record_id, 列) 聚合 → 上云后显示该格**所有人**的修改历史(不再只看本地本人)。
            history = self._v2_cell_history_rows(record_id, col_key)
            col = COLUMN_BY_KEY.get(col_key)
            label = col.label if col is not None else col_key
            details_text = self._v2_cell_details_text(row_id or "", col_key, grid=grid)
            CellHistoryDialog(
                history,
                column_key=col_key,
                column_label=label,
                details_text=details_text,
                parent=self,
            ).exec()
        except Exception as e:
            print(f"_v2_show_cell_history warning: {e}")

    def _v2_cell_history_rows(self, record_id: int, col_key: str) -> list:
        """该单元格 (record_id, 列) 的全员修改时间线(旧→新), 取自统一审计账 audit_log。

        适配成 CellHistoryDialog 期望的键(时间 / 用户 / 原值 / 新值)。上云后 audit_log 汇总各机
        对同一格(record_id=确定性哈希, 跨机一致)的改动 → 自动呈现所有用户的历史。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return []
        try:
            from datetime import datetime, timedelta

            from costflow.db import AuditLogDAO

            rows = AuditLogDAO(db).for_entity("cell", str(record_id))
        except Exception as e:
            print(f"_v2_cell_history_rows warning: {e}")
            return []
        out: list[dict] = []
        for r in rows:
            if str(r.get("field_key") or "") != str(col_key or ""):
                continue
            ts = r.get("created_at")
            when = ""
            try:
                if ts:
                    bj = datetime.utcfromtimestamp(float(ts)) + timedelta(hours=8)
                    when = bj.strftime("%Y/%m/%d %H:%M")
            except Exception:
                when = ""
            out.append(
                {
                    "adjusted_date": when,
                    "user_name": str(r.get("created_by") or "未知用户"),
                    "original_value": str(r.get("old_value") or ""),
                    "new_value": str(r.get("new_value") or ""),
                }
            )
        if not out:
            # 兼容回退: 审计重做 Step1 之前的单元格历史只在旧表 adjustment_log(本地本人)。新表
            # audit_log 没有这格的记录(=该格只在升级前改过)时回退取旧表, 不让历史"凭空消失"。
            # 升级后再改一次即写入 audit_log → 之后走全员聚合路径(out 非空, 不再回退)。
            try:
                from costflow.db import AdjustmentLogDAO

                legacy = AdjustmentLogDAO(db).for_cell(record_id, col_key)
                return list(legacy)
            except Exception as e:
                print(f"_v2_cell_history_rows legacy fallback warning: {e}")
        return out

    def _v2_cell_details_text(self, row_id: str, col_key: str, *, grid=None) -> str:
        """条 6: 取该单元格「修改详情 / 公式来源 / 覆盖 / 冲突」格式化文本(并入单元格历史弹窗)。"""
        if self._costflow_db is None or not col_key:
            return ""
        try:
            from costflow.services.right_click_actions import RightClickActionService

            target_grid = grid if grid is not None else self._v2_dyn_grid
            if target_grid is not None and row_id:
                context = self._v2_selection_context_from_grid(target_grid, row_id, col_key)
            else:
                context = self._v2_selection_context_for_action_service(row_id, col_key)
            result = RightClickActionService(self._costflow_db).modify_details(context)
            if result.allowed:
                return self._v2_format_modify_details_payload(result.payload)
        except Exception as e:
            print(f"_v2_cell_details_text warning: {e}")
        return ""

    def _v2_build_grid_context_extra_sections(self, row_id: str, col_key: str, *, grid=None):
        """View-specific entries that sit below the standard service/clipboard block."""
        contract_link_section = GridContextMenuSection(
            actions=[
                (
                    _ui_t("ui.chrome.open_source_record"),
                    lambda: self._v2_open_contract_links(grid, row_id, col_key, "source_record_url"),
                    True,
                    "contract.open_source_record",
                ),
                (
                    _ui_t("ui.chrome.preview_file_or_source_record"),
                    lambda: self._v2_open_contract_links(
                        grid, row_id, col_key, "preview_url"
                    ),
                    True,
                    "contract.open_preview_link",
                ),
                (
                    _ui_t("ui.chrome.open_download_link"),
                    lambda: self._v2_open_contract_links(
                        grid, row_id, col_key, "download_url"
                    ),
                    True,
                    "contract.open_download_link",
                ),
            ],
            separator_before=True,
        )
        if self._v2_cloud_authority_active():
            # Most legacy extras depend on local records, audit tables or split
            # engines. Contract links are already backed by verified snapshot
            # metadata in ``_v2_open_contract_links`` and remain safe online.
            sections: list[GridContextMenuSection] = []
            metadata = (self.__dict__.get("_v2_cloud_row_metadata") or {}).get(row_id, {})
            incurred_descriptor = (metadata.get("field_mutations") or {}).get("subject_incurred_dynamic_cost") or {}
            if (incurred_descriptor.get("payload") or {}).get("field_key") == "incurred_manual":
                values = self._v2_cloud_row_payload(row_id)
                sections.append(GridContextMenuSection(actions=[(
                    _ui_t("ui.edit.incurred.use_manual"),
                    lambda: self._v2_submit_authoritative_cell_edit(
                        row_id, "subject_incurred_dynamic_cost",
                        values.get("subject_incurred_dynamic_cost"), values.get("subject_incurred_dynamic_cost"),
                    ),
                    not bool(values.get("incurred_manual_active")), "cost_code.use_manual_incurred",
                ), (
                    _ui_t("ui.edit.incurred.restore_auto"),
                    lambda: self._v2_submit_authoritative_cell_edit(
                        row_id, "subject_incurred_dynamic_cost",
                        values.get("subject_incurred_dynamic_cost"), None, restore_auto=True,
                    ),
                    bool(values.get("incurred_manual_active")), "cost_code.restore_incurred_auto",
                )], separator_before=True))
            if metadata.get("entity_type") in {"contract_ledger", "contract_ledger_line"}:
                actions = [(
                    _ui_t("ui.chrome.add_detail_row"),
                    lambda: self._v2_ledger_add_line(row_id), True, "contract.add_detail",
                )]
                if metadata.get("entity_type") == "contract_ledger_line":
                    actions.append((
                        _ui_t("ui.chrome.delete_detail_row"),
                        lambda: self._v2_ledger_delete_line(row_id), True, "contract.delete_detail",
                    ))
                sections.append(GridContextMenuSection(actions=actions, separator_before=True))
            if str(row_id or "").startswith("scope:") and col_key in {
                "bg_item", "bg_desc", "bg_qty", "bg_unit", "bg_price", "bg_amount", "bg_remark", "cc_code", "cc_desc",
            }:
                sections.append(GridContextMenuSection(actions=[(
                    _ui_t("ui.chrome.view_budget_detail"),
                    lambda: self._v2_show_budget_detail_for_code(grid, row_id),
                    True,
                    "budget.view_detail",
                )], separator_before=True))
            if col_key in {
                "subject_contract_names",
                "subject_contract_amount",
                "attributed_contract",
            }:
                sections.append(contract_link_section)
            try:
                from costflow.views.grid_columns import ViewMode

                _cloud_link_ok = getattr(self, "_v2_view_mode", None) in (
                    ViewMode.FLOW,
                    ViewMode.COST_CODE,
                )
            except Exception:
                _cloud_link_ok = False
            cloud_row_actions = []
            if _cloud_link_ok:
                values = self._v2_grid_row_values_for_context(row_id, grid=grid)
                from costflow.services.link_opening import normalize_authoritative_url

                has_authoritative_link = bool(
                    normalize_authoritative_url(
                        values.get("flow_url")
                        or values.get("url")
                        or values.get("attachment")
                    )
                )
                cloud_row_actions.append(
                    (
                        _ui_t("menu.table.open_row_link"),
                        lambda: self._v2_on_row_double_clicked(row_id, "flow_url", grid=grid),
                        has_authoritative_link,
                        "source_row.open_link",
                    )
                )
            parent_identity_reader = getattr(
                self,
                "_v2_parent_full_row_identity",
                None,
            )
            parent_identity = (
                parent_identity_reader(grid, row_id)
                if callable(parent_identity_reader) and grid is not None
                else None
            )
            if parent_identity is not None:
                cloud_row_actions.append(
                    (
                        _ui_t("ui.chrome.open_parent_full_row"),
                        lambda: self._v2_open_parent_full_row_data(row_id, grid=grid),
                        True,
                        "source_row.open_parent_full_row",
                    )
                )
            if cloud_row_actions:
                sections.append(
                    GridContextMenuSection(
                        actions=cloud_row_actions,
                        separator_before=True,
                    )
                )
            return sections
        sections: list[GridContextMenuSection] = []
        summary_actions: list[tuple[str, Callable[[], None], bool]] = []
        if str(row_id or "").startswith("summary-"):
            # 条 6: 「调整项目映射」整功能退役(现按识别项目名称统计, 不再需要项目映射)。
            summary_actions.extend(
                [
                    (
                        _ui_t("ui.chrome.go_to_project_s_cost_code_detail"),
                        lambda: self._v2_open_cost_summary_project(row_id),
                        True,
                    ),
                    (
                        _ui_t("ui.chrome.open_project_in_separate_window"),
                        lambda: self._v2_open_scoped_project_window(row_id),
                        True,
                    ),
                ]
            )
        if summary_actions:
            sections.append(GridContextMenuSection(actions=summary_actions, separator_before=True))

        if str(row_id or "").startswith("offproc-") and row_id != "offproc-":
            sections.append(
                GridContextMenuSection(
                    actions=[
                        (
                            _ui_t("ui.chrome.view_payment_details"),
                            lambda: self._v2_show_off_process_payment_details(grid, row_id),
                            True,
                        )
                    ],
                    separator_before=True,
                )
            )

        explain_actions: list[tuple[str, Callable[[], None], bool]] = []
        # 条 6: 成本汇总视角(summary- 行)右键去掉「显示科目详细解释」。
        if self._costflow_cost_codes is not None and not str(row_id or "").startswith("summary-"):
            if grid is not None and grid is not self._v2_dyn_grid:
                explain_actions.append(
                    (
                        _ui_t("ui.chrome.show_cost_code_explanation"),
                        lambda: self._v2_show_cost_code_explanation_for_grid(grid, row_id, col_key),
                        True,
                    )
                )
            else:
                explain_actions.append(
                    (
                        _ui_t("ui.chrome.show_cost_code_explanation"),
                        lambda: self._v2_show_cost_code_explanation(row_id, col_key),
                        True,
                    )
                )
        if explain_actions:
            sections.append(GridContextMenuSection(actions=explain_actions, separator_before=True))

        rec_id = self._v2_record_id_for_grid_row(grid, row_id)
        download_actions: list[tuple[str, Callable[[], None], bool]] = []
        # 条 6: 下载附件去重 + 只在流程/科目视角显示(其它视角不需要); 单行下载即可。
        try:
            from costflow.views.grid_columns import ViewMode

            _download_ok = getattr(self, "_v2_view_mode", None) in (
                ViewMode.FLOW,
                ViewMode.COST_CODE,
            )
        except Exception:
            _download_ok = False
        if rec_id >= 0 and _download_ok:
            download_actions.extend(
                [
                    (
                        _ui_t("menu.table.open_row_link"),
                        lambda: self._v2_on_row_double_clicked(row_id, "flow_url", grid=grid),
                        True,
                        "source_row.open_link",
                    ),
                    (_ui_t("ui.chrome.download_this_row_s_attachments"), lambda: self._v2_download_single_row(rec_id), True),
                    (_ui_t("ui.chrome.open_download_folder"), lambda: self._v2_open_row_folder(rec_id), True),
                ]
            )
            # AI 分析此流程造价(单条·owner 大改造III): 同 FLOW/COST_CODE 门控 + 取 record_id。
            if hasattr(self, "_v2_ai_cost_analysis_single"):
                download_actions.append(
                    (
                        _ui_t("dlg.ai_cost.title"),
                        lambda rid=rec_id: self._v2_ai_cost_analysis_single(rid),
                        True,
                    )
                )
        if download_actions:
            sections.append(GridContextMenuSection(actions=download_actions, separator_before=True))

        # 查看单元格历史 (adjustment_log 已记录每次 old→new+用户+时间)。
        history_actions: list[tuple[str, Callable[[], None], bool]] = []
        if rec_id >= 0 and col_key:
            history_actions.append(
                (
                    _ui_t("ui.chrome.view_cell_history"),
                    lambda: self._v2_show_cell_history(rec_id, col_key, grid=grid, row_id=row_id),
                    True,
                )
            )
        # 条23: 交易行右键查看本项目「修改记录」(增/删/改 + 恢复被删的拆分行)。
        if rec_id >= 0 and hasattr(self, "_v2_show_change_log"):
            _pid = ""
            _eng = getattr(self, "_costflow_split_engine", None)
            if _eng is not None:
                _r = _eng.all_rows.get(row_id)
                if _r is not None:
                    _pid = str(getattr(_r, "recognized_project_id", "") or "")
            history_actions.append(
                (
                    _ui_t("ui.chrome.view_project_change_log"),
                    lambda p=_pid: self._v2_show_change_log(project_id=p or None),
                    True,
                )
            )
        if history_actions:
            sections.append(GridContextMenuSection(actions=history_actions, separator_before=True))

        source_data_actions = self._v2_source_data_context_actions(grid, row_id)
        if source_data_actions:
            sections.append(
                GridContextMenuSection(actions=source_data_actions, separator_before=True)
            )

        split_actions: list[tuple[str, Callable[[], None], bool]] = []
        eng = getattr(self, "_costflow_split_engine", None)
        if col_key in {
            "contract_name",
            "contract_amount",
            "contract_split_subject",
            "contract_split_amount",
            "contract_kind",
        }:
            split_actions.append(
                (_ui_t("ui.chrome.insert_contract_split_row"), lambda: self._v2_insert_contract_split_row(row_id), True)
            )
        if eng is not None and row_id in eng.all_rows:
            sr = eng.all_rows[row_id]
            if sr.level in (2, 3) and sr.parent_row_id and sr.parent_row_id in eng.all_rows:
                split_actions.append(
                    (_ui_t("ui.chrome.open_parent_full_row"), lambda: self._v2_show_parent_row_content(row_id), True)
                )
            if sr.level in (0, 1, 2):
                split_actions.append(
                    (_ui_t("ui.chrome.insert_split_row"), lambda: self._v2_insert_split_child(row_id), True)
                )
            if sr.level in (2, 3):
                split_actions.append(
                    (_ui_t("ui.chrome.delete_this_split_row"), lambda: self._v2_delete_split_row(row_id), True)
                )
        if split_actions:
            sections.append(GridContextMenuSection(actions=split_actions, separator_before=True))

        # 第二验收批·本批5: 科目/流程视角合同列右键「查看该笔合同」→ 弹台账只读窗。
        if col_key in {"subject_contract_names", "subject_contract_amount", "attributed_contract"}:
            sections.append(
                GridContextMenuSection(
                    actions=[
                        (
                            _ui_t("ui.chrome.view_this_contract"),
                            lambda: self._v2_show_contract_for_row(grid, row_id, col_key),
                            True,
                        ),
                        # owner 2026-06-27: 合同范围/归属合同右键打开该合同预览/下载网址(全部命中合同各开一个)。
                        *contract_link_section.actions,
                    ],
                    separator_before=True,
                )
            )

        # 科目视角重做 Step 3(owner 2026-06-13): 严格一行一码后, 逐条预算明细移到右键弹窗。
        # 在预算列(或科目码行)右键「查看该码预算明细」→ 只读弹窗(检索/排序/拖选求和)。
        if str(row_id or "").startswith("cc-") and col_key in {
            "bg_item",
            "bg_desc",
            "bg_qty",
            "bg_unit",
            "bg_price",
            "bg_amount",
            "bg_remark",
            "cc_code",
            "cc_desc",
        }:
            sections.append(
                GridContextMenuSection(
                    actions=[
                        (
                            _ui_t("ui.chrome.view_budget_detail"),
                            lambda: self._v2_show_budget_detail_for_code(grid, row_id),
                            True,
                        )
                    ],
                    separator_before=True,
                )
            )

        # 合同台账(反馈4a): 去掉了每份合同的幽灵空白行 → 用右键「新增明细行」手动补一条明细。
        # 条 5: 合同行右键「打开该合同涉及流程…」→ 弹窗按流程展示该合同涉及的全部流程/拆分行。
        if str(row_id or "").startswith("ledger-"):
            _lid = str(row_id)[len("ledger-") :]
            if _lid.startswith("ct-"):
                _lid = _lid[3:]
            _cid = _lid.split("::", 1)[0]
            # 取该合同的范围名(=合同台账 contract_name, 落在该合同块首行 cells["led_scope"]),
            # 传给「涉及流程」弹窗当标题(否则只显裸 contract_id)。明细行无 led_scope → 扫同 cid 行兜底。
            _clabel = ""
            try:
                if grid is not None:
                    for _r in grid.grid_model().rows():
                        if str(_r.raw_cells.get("contract_id") or "") == _cid:
                            _nm = str(_r.cells.get("led_scope") or "").strip()
                            if _nm:
                                _clabel = _nm
                                break
            except Exception:
                _clabel = ""
            # bug#4 4d(owner): 明细行(有 ::line_id)右键加「删除明细行」; 合同头行(无 line_id)不显。
            _line_id = (_lid.split("::", 1)[1] if "::" in _lid else "").strip()
            _ledger_actions: list = [
                (_ui_t("ui.chrome.add_detail_row"), lambda: self._v2_ledger_add_line(row_id), True),
            ]
            if _line_id:
                _ledger_actions.append(
                    (_ui_t("ui.chrome.delete_detail_row"), lambda r=row_id: self._v2_ledger_delete_line(r), True)
                )
            _ledger_actions.append(
                (
                    _ui_t("ui.chrome.open_flows_of_this_contract"),
                    lambda c=_cid, lb=_clabel: self._v2_show_contract_processes(c, lb),
                    True,
                )
            )
            sections.append(
                GridContextMenuSection(
                    actions=_ledger_actions,
                    separator_before=True,
                )
            )

        # 识别项目名称列(item #4 S3)：返回上一步(现有撤销栈) / 返回初始(本流程重置为自动拆分)。
        recog_actions: list[tuple[str, Callable[[], None], bool]] = []
        if col_key == "recognized_project_name" and rec_id >= 0:
            stack = getattr(self, "_v2_undo_stack", None)
            recog_actions.append(
                (
                    _ui_t("ui.chrome.back_one_step"),
                    lambda: stack.undo() if stack is not None else None,
                    bool(stack is not None and stack.canUndo()),
                )
            )
            recog_actions.append((_ui_t("ui.chrome.reset_to_start"), lambda: self._v2_reset_record_split(row_id), True))
        if recog_actions:
            sections.append(GridContextMenuSection(actions=recog_actions, separator_before=True))

        # 条 6: 右键「批量替换…」已按 owner 要求移除(所有视角)。
        return sections

    def _v2_show_off_process_payment_details(self, grid, row_id: str, *, payment_id: str = "") -> bool:
        from costflow.services.off_process_payment_edit import payment_actions
        from costflow.views.off_process_payment_dialog import OffProcessPaymentDialog

        rows = grid.grid_model().rows() if grid is not None else ()
        selected = next((row for row in rows if row.row_id == row_id), None)
        payments = (
            list((selected.raw_cells or {}).get("off_process_payments") or [])
            if selected is not None
            else []
        )
        off_process_cost_id = (
            str((selected.raw_cells or {}).get("off_process_cost_id") or "")
            if selected is not None
            else ""
        )
        identity = (self.__dict__.get("_v2_cloud_org_id"), self.__dict__.get("_v2_cloud_account_id"))

        def submit(payments, *, delete=False) -> bool:
            if identity != (self.__dict__.get("_v2_cloud_org_id"), self.__dict__.get("_v2_cloud_account_id")):
                return False
            actions = payment_actions(off_process_cost_id, row_id, payments, delete=delete)
            return self._v2_submit_authoritative_action_batch(actions, mutation_dialog=dialog)

        dialog = OffProcessPaymentDialog(
            payments,
            on_save=submit,
            on_delete=lambda payment: submit([payment], delete=True),
            parent=self,
        )
        if payment_id and not dialog.locate_payment(payment_id):
            dialog.deleteLater()
            return False
        dialog.exec()
        dialog.deleteLater()
        return True

    def _v2_open_contract_links(
        self,
        grid,
        row_id: str,
        col_key: str,
        url_field: str,
    ) -> bool:
        """Open only the exact selected contract's deduplicated authoritative URL.

        A cell may represent several contracts. In that case the user chooses one
        candidate; the controller never opens all sibling contracts implicitly.
        """

        if grid is None or self._costflow_db is None:
            return False
        cell = ""
        for row in grid.grid_model().rows():
            if row.row_id == row_id:
                cell = str(row.cells.get(col_key) or "")
                break
        if not cell.strip():
            return False
        from PyQt6.QtWidgets import QInputDialog, QMessageBox

        from costflow.db import ContractLedgerDAO
        from costflow.services.i18n import t
        from costflow.services.link_opening import (
            contract_link_candidates,
            dispatch_authoritative_links,
            link_dispatch_message_key,
        )

        cloud_active = getattr(self, "_v2_cloud_authority_active", None)
        if callable(cloud_active) and cloud_active():
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            presentation = getattr(snapshot, "presentation", None)
            metadata = presentation.get("metadata") if isinstance(presentation, dict) else None
            authoritative = metadata.get("contract_links") if isinstance(metadata, dict) else None
            if isinstance(authoritative, dict):
                projection_revision = getattr(snapshot, "projection_revision", "")
                if (authoritative.get("schema_version") == "contract_links.v1"
                        and isinstance(authoritative.get("revision"), str)
                        and authoritative["revision"]
                        and projection_revision
                        and authoritative.get("projection_revision") == projection_revision):
                    authoritative = authoritative.get("items")
                else:
                    authoritative = None
            if not isinstance(authoritative, list):
                QMessageBox.information(
                    self,
                    t("link.title"),
                    t("link.cloud_metadata_missing"),
                )
                return False
            heads = [item for item in authoritative if isinstance(item, dict)]
        else:
            heads = [
                head
                for head, _lines in ContractLedgerDAO(self._costflow_db).list_with_lines("local")
            ]
        candidates = contract_link_candidates(cell, heads, url_field)
        if not candidates:
            key = (
                "link.contract.none_preview"
                if url_field == "preview_url"
                else "link.contract.none_download"
            )
            message = ("没有可验证的源记录链接 / No verified source record link."
                       if url_field == "source_record_url" else t(key))
            QMessageBox.information(self, t("link.title"), message)
            return False
        candidate = candidates[0]
        if len(candidates) > 1:
            items = [f"{item.name} — {item.url}" for item in candidates]
            selected, ok = QInputDialog.getItem(
                self,
                t("link.contract.choose_title"),
                t("link.contract.choose_prompt"),
                items,
                0,
                False,
            )
            if not ok:
                return False
            candidate = candidates[items.index(selected)]
        if candidate.requires_resolution:
            return self._v2_resolve_source_proposals(candidate.contract_id)
        try:
            self.statusBar().showMessage(t("link.opening"), 1500)
        except (AttributeError, RuntimeError):
            pass
        result = dispatch_authoritative_links([candidate.url])
        if result.ok:
            return True
        QMessageBox.information(
            self,
            t("link.title"),
            t(link_dispatch_message_key(result.error_code)),
        )
        return False

    def _v2_resolve_source_proposals(self, contract_id):
        from urllib.parse import urlsplit

        from PyQt6.QtWidgets import QInputDialog, QMessageBox

        from costflow.services.business_api_client import build_business_api_client_from_cloud
        from costflow.services.link_opening import (
            dispatch_authoritative_links,
            normalize_authoritative_url,
        )
        from costflow.workers.contract_proposal_worker import ContractProposalWorker

        workers = self.__dict__.setdefault("_contract_proposal_workers", {})
        if contract_id in workers:
            return False
        try:
            client = build_business_api_client_from_cloud(self._costflow_db, getattr(self, "_costflow_cloud", None))
            if not client.is_available():
                raise ValueError("api_unavailable")
        except Exception:
            QMessageBox.information(self, "Proposal", "Authorized API unavailable; attachment was not opened.")
            return False
        epoch = self.__dict__.get("_v2_cloud_transport_epoch")
        user = self.__dict__.get("_v2_cloud_user_id")
        worker = ContractProposalWorker(client, contract_id)
        workers[contract_id] = worker
        def current():
            from PyQt6 import sip
            if sip.isdeleted(self):
                return False
            return (epoch, user) == (self.__dict__.get("_v2_cloud_transport_epoch"), self.__dict__.get("_v2_cloud_user_id"))
        def failed(code):
            if current():
                QMessageBox.information(self, "Proposal", "Attachment not opened. The official link is unavailable, access was denied, or the source changed.\n" + code)
        def resolved(value):
            if not current():
                return
            attachments = value.get("attachments", [])
            if not attachments:
                failed("contract_proposal_official_link_unavailable")
                return
            index = 0
            if len(attachments) > 1:
                names = [f"{i+1}. {a.get('name', 'Proposal')}" for i, a in enumerate(attachments)]
                selection, ok = QInputDialog.getItem(self, "Proposal", "Select original attachment", names, 0, False)
                if not ok:
                    return
                index = names.index(selection)
            url = normalize_authoritative_url(attachments[index].get("url"))
            host = urlsplit(url).hostname or ""
            if not url.startswith("https://") or not (host == "larksuite.com" or host.endswith(".larksuite.com")):
                failed("contract_proposal_unapproved_link")
                return
            if not dispatch_authoritative_links([url]).ok:
                failed("contract_proposal_browser_open_failed")
        worker.resolved.connect(resolved)
        worker.failed.connect(failed)
        worker.finished.connect(lambda: workers.pop(contract_id, None))
        worker.finished.connect(worker.deleteLater)
        self.statusBar().showMessage("Resolving original Proposal attachment...", 5000)
        worker.start()
        return True

    def _v2_grid_context_stub(self, row_id, col_key, global_pos, *, grid=None):
        """Phase 11+ — unified right-click menu for the main v2 grid."""
        target_grid = grid if grid is not None else self._v2_dyn_grid
        extra = self._v2_build_grid_context_extra_sections(
            row_id,
            col_key,
            grid=target_grid,
        )
        self._v2_show_standard_grid_context_menu(
            target_grid,
            row_id,
            col_key,
            global_pos,
            extra_sections=extra,
        )

    def _v2_scoped_grid_context_stub(self, dlg, row_id, col_key, global_pos):
        """Unified right-click menu for scoped workbench grids."""
        extra = self._v2_build_grid_context_extra_sections(row_id, col_key, grid=dlg.grid)
        self._v2_show_standard_grid_context_menu(
            dlg.grid,
            row_id,
            col_key,
            global_pos,
            view_mode=dlg._mode,
            hide_columns_fn=lambda: dlg.hide_selected_columns(col_key),
            extra_sections=extra,
        )

    def _v2_show_view_filters_dialog(self) -> None:
        """Show a readable summary of the active filter/sort channel."""
        lines = self._v2_active_filter_summary_lines()
        if not lines:
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.information(self, _ui_t("dlg.scoped.summary.title"), _ui_t("status.filter.none_tip"))
            return
        from PyQt6.QtWidgets import QMessageBox

        QMessageBox.information(self, _ui_t("dlg.scoped.summary.title"), "\n".join(lines))

    def _v2_active_filter_summary_lines(self) -> list[str]:
        lines: list[str] = []
        pf = getattr(self, "_v2_project_filter", None)
        if pf is not None:
            try:
                state = pf.state()
                names = sorted(getattr(state, "selected_names", set()) or set())
                if names:
                    lines.append(
                        f"项目筛选：{len(names)} 项（{', '.join(names[:5])}{'…' if len(names) > 5 else ''}）"
                    )
            except Exception:
                pass
        cp = getattr(self, "_v2_combo_panel", None)
        if cp is not None:
            try:
                conditions = getattr(cp, "applied_conditions", cp.conditions)()
                conds = [c for c in conditions if not c.is_empty()]
                if conds:
                    logic = getattr(cp, "applied_logic", cp.logic)() if hasattr(cp, "logic") else "all"
                    lines.append(
                        f"组合筛选：{len(conds)} 条条件（{'任一' if logic == 'any' else '全部'}满足）"
                    )
            except Exception:
                pass
        try:
            source_payload = self._v2_collect_source_filter_payload()
            flow_types = source_payload.get("flow_types", [])
            if flow_types:
                lines.append(f"数据源类型：{', '.join(flow_types)}")
            statuses = source_payload.get("statuses", [])
            if statuses:
                lines.append(f"流程状态：{', '.join(statuses)}")
        except Exception:
            pass
        header_filters = getattr(self, "_v2_grid_header_filters", {}) or {}
        if header_filters:
            lines.append(f"表头筛选：{len(header_filters)} 列")
            try:
                cols = self._v2_dyn_grid.grid_model().columns() if self._v2_dyn_grid else []
                label_by_key = {c.key: c.label for c in cols}
            except Exception:
                label_by_key = {}
            for key in header_filters:
                lines.append(f"  · {label_by_key.get(key, key)}")
        header_sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        if header_sorts:
            try:
                cols = self._v2_dyn_grid.grid_model().columns() if self._v2_dyn_grid else []
                label_by_key = {c.key: c.label for c in cols}
            except Exception:
                label_by_key = {}
            sort_parts = []
            for i, (key, direction) in enumerate(header_sorts.items(), start=1):
                arrow = "升序" if direction != "desc" else "降序"
                sort_parts.append(f"{i}.{label_by_key.get(key, key)}{arrow}")
            lines.append("表头排序：" + " → ".join(sort_parts))
        display_state = getattr(self, "_v2_summary_display_filter", None)
        if display_state and any(
            getattr(display_state, attr, None)
            for attr in ("cost_owners", "project_types", "project_ids")
        ):
            lines.append("成本汇总展示筛选：已启用")
        return lines
