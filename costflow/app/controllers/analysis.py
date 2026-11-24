"""Summary views, data imports, AI analysis and UI language for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
``AnalysisMixin`` in, so every ``self`` reference resolves through the normal
MRO and runtime behavior is unchanged.

Worker threads (``AIAnalyzeWorker``)
already live in ``costflow.workers``; service-layer modules are imported lazily
inside the methods.
"""

from __future__ import annotations

import inspect
import os
import uuid

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QToolButton,
    QVBoxLayout,
)

from costflow import amount_classifier as ac
from costflow.app.controllers.financial_ledger import FinancialLedgerMixin
from costflow.app.controllers.independent_views import IndependentViewsMixin
from costflow.app.controllers.supplier_recode import SupplierRecodeMixin
from costflow.constants import (
    SOURCE_PAYMENT_LARK,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.paths import inputs_dir
from costflow.services.error_guard import (
    record_error_diagnostic,
)
from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t as _ui_t


class AnalysisMixin(FinancialLedgerMixin, SupplierRecodeMixin, IndependentViewsMixin):
    """Cost summary home view, imports, AI analysis and UI language glue."""

    def _build_v2_home_view_bar(self):
        """Homepage-only view switcher; the rest of TopToolbar stays in Start."""
        bar = QFrame(self)
        bar.setObjectName("home_view_bar")
        bar.setStyleSheet(
            "#home_view_bar { background:#F6F8FA; border:1px solid #D0D7DE; border-radius:6px; }"
            "#home_view_bar QToolButton { padding:4px 14px; border-radius:4px; font-weight:bold; }"
            "#home_view_bar QToolButton:hover { background:#E9EEF6; }"
            "#home_view_bar QToolButton:checked { background:#DFF0E6; color:#107C41; border:1px solid #107C41; }"
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)
        # i18n(req#4): 词条表导入即注册进全局单例; 先应用已保存语言再建文字。
        import costflow.i18n_strings  # noqa: F401 — 导入触发 install()
        from costflow.services.i18n import t

        self._v2_apply_saved_language()
        self._v2_views_label = QLabel(t("common.views_label", "常用视角："))
        layout.addWidget(self._v2_views_label)
        self._v2_home_view_buttons = {}
        for mode_value, label, action_id in (
            ("cost_summary", "成本汇总", "view.cost_summary"),
            ("cost_summary_detail", "成本汇总明细", "view.cost_summary_detail"),
            ("project_info", "项目信息", "view.project_info"),
            ("project_budget", "项目预算", "view.project_budget"),
            ("flow", "流程视角", "view.flow"),
            ("contract_ledger", "合同台账", "view.contract_ledger"),
            ("off_process_cost", "无流程成本", "view.off_process_cost"),
            ("cost_code", "科目视角", "view.cost_code"),
            ("supplier", "供应商视角", "view.supplier"),
            ("metrics", "指标分析", "view.metrics"),
            ("fee_category", "费用类别视角", "view.fee_category"),
            ("payment", "付款视角", "view.payment"),
            ("cost_report", "成本报告", "view.cost_report"),
            ("cost_code_dict", "科目释义", "view.cost_code_dict"),
        ):
            btn = QToolButton(bar)
            btn.setText(t(f"view.{mode_value}", label))
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.clicked.connect(
                lambda _checked=False, aid=action_id: self._v2_on_toolbar_action(aid, {})
            )
            layout.addWidget(btn)
            self._v2_home_view_buttons[mode_value] = btn
        layout.addStretch()
        # 中/EN 语言切换按钮(req#4): 点一下整界面中英互切。
        self._v2_lang_btn = QToolButton(bar)
        self._v2_lang_btn.clicked.connect(self._v2_toggle_language)
        layout.addWidget(self._v2_lang_btn)
        self._v2_update_lang_button()
        return bar

    def _v2_apply_saved_language(self) -> None:
        """Apply the shared login/application language and one-time English default."""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            from costflow.services.ui_language_preferences import apply_saved_language

            apply_saved_language(db)
        except Exception as e:  # noqa: BLE001
            print(f"_v2_apply_saved_language warning: {e}")

    def _v2_toggle_language(self) -> None:
        """中⇄英 互切 → 存 SettingsDAO → 重译界面(req#4)。"""
        from costflow.services.i18n import translator

        lang = translator().toggle()
        db = getattr(self, "_costflow_db", None)
        if db is not None:
            try:
                from costflow.services.ui_language_preferences import save_language

                save_language(db, lang)
            except Exception as e:  # noqa: BLE001
                print(f"_v2_toggle_language warning: {e}")
        self._v2_retranslate_ui()

    def _v2_update_lang_button(self) -> None:
        btn = getattr(self, "_v2_lang_btn", None)
        if btn is None:
            return
        from costflow.services.i18n import is_english, t

        # 中文界面显示目标语言 EN；英文界面显示目标语言 Chinese，避免英语模式里残留中文。
        target = t("common.lang_toggle_to_zh") if is_english() else t("common.lang_toggle_to_en")
        setter = getattr(type(btn).setText, "_i18n_orig", None)
        prop = getattr(type(btn).setText, "_i18n_prop", None)
        if prop:
            try:
                btn.setProperty(prop, target)
            except Exception:  # noqa: BLE001
                pass
        if callable(setter):
            setter(btn, target)
        else:
            btn.setText(target)
        btn.setToolTip(t("common.lang_toggle_tip"))

    def _v2_retranslate_ui(self) -> None:
        """语言切换后重译界面文字(req#4)。E-M0b 先重译常用视角栏 + 语言按钮; 后续里程碑
        在此追加 顶部工具栏 / 列名 / 右键菜单 / 对话框 等模块的 retranslate。"""
        from costflow.services.i18n import t, t_for_language

        render_readonly = getattr(self, "_v2_render_readonly_chrome", None)
        if callable(render_readonly):
            render_readonly()

        # The content-card header is owned by the navigation state machine,
        # not by the toolbar/sidebar widgets below.  Re-render it from the
        # current semantic view identity so a language toggle cannot leave the
        # page title/subtitle in the previous language.  Project names remain
        # authoritative business values and are intentionally not translated.
        update_header = getattr(self, "_nav_update_header", None)
        current_mode = getattr(getattr(self, "_v2_view_mode", None), "value", "")
        if callable(update_header) and current_mode:
            update_header(str(current_mode))

        for attr in (
            "_v2_sidebar",
            "_v2_primary_sidebar",
            "_v2_second_sidebar",
            "_v2_narrow_menu",
        ):
            sidebar = getattr(self, attr, None)
            if sidebar is not None and hasattr(sidebar, "retranslate"):
                try:
                    sidebar.retranslate()
                except Exception as error:  # noqa: BLE001
                    print(f"{attr} retranslate warning: {error}")

        refresh_user = getattr(self, "_nav_refresh_user", None)
        if callable(refresh_user):
            refresh_user()

        freeze_label = getattr(self, "_v2_freeze_label", None)
        if freeze_label is not None:
            freeze_label.setText(t("grid.freeze.label"))
        update_freeze = getattr(self, "_v2_update_freeze_status", None)
        grid = getattr(self, "_v2_dyn_grid", None)
        if callable(update_freeze) and grid is not None:
            frozen_count = getattr(grid, "frozen_count", None)
            update_freeze(frozen_count() if callable(frozen_count) else 0)

        # Preserve dynamic import/projection messages.  Only the initial idle
        # message is replaced when its text is still one of that key's two
        # registered translations.
        source_status = getattr(self, "lbl_excel_status", None)
        if source_status is not None and source_status.text() in {
            t_for_language("status.cloud.not_refreshed", "zh"),
            t_for_language("status.cloud.not_refreshed", "en"),
        }:
            source_status.setText(t("status.cloud.not_refreshed"))

        zoom_label = getattr(self, "lbl_zoom", None)
        if zoom_label is not None:
            zoom_level = getattr(grid, "zoom_level", None)
            self._v2_on_zoom_changed(zoom_level() if callable(zoom_level) else 1.0)
            zoom_label.setToolTip(t("tooltip.view_zoom_controls"))

        if getattr(self, "_v2_views_label", None) is not None:
            self._v2_views_label.setText(t("common.views_label", "常用视角："))
        for mode_value, btn in (getattr(self, "_v2_home_view_buttons", {}) or {}).items():
            btn.setText(t(f"view.{mode_value}", btn.text()))
        # 顶部工具栏(E-M1)。
        tb = getattr(self, "_v2_top_toolbar", None)
        if tb is not None and hasattr(tb, "retranslate"):
            try:
                tb.retranslate()
            except Exception as e:  # noqa: BLE001
                print(f"toolbar retranslate warning: {e}")
        top_bar = getattr(self, "menuWidget", lambda: None)()
        if top_bar is not None and hasattr(top_bar, "retranslate"):
            try:
                top_bar.retranslate()
            except Exception as e:  # noqa: BLE001
                print(f"top bar retranslate warning: {e}")
        # 条28: 合并下拉(筛选/排序 ▾, 保存/备份 ▾)+ 汇总筛选钮——按 key 重设文字(QToolButton/QAction 同 setText)。
        for obj, key in getattr(self, "_v2_menu_i18n", []) or []:
            try:
                obj.setText(t(key))
            except Exception as e:  # noqa: BLE001
                print(f"menu retranslate warning: {e}")
        if hasattr(self, "_v2_rebuild_summary_project_menu"):
            try:
                self._v2_rebuild_summary_project_menu()
            except Exception as e:  # noqa: BLE001
                print(f"summary project menu retranslate warning: {e}")
        if hasattr(self, "_v2_refresh_account_menu"):
            try:
                self._v2_refresh_account_menu()
            except Exception as e:  # noqa: BLE001
                print(f"account menu retranslate warning: {e}")
        # 条4: 功能区标签页(开始/数据源/组合筛选/下载)+ 顶部静态按钮 随语言。
        rb = getattr(self, "_v2_ribbon", None)
        if rb is not None and hasattr(rb, "retranslate"):
            try:
                rb.retranslate()
            except Exception as e:  # noqa: BLE001
                print(f"ribbon retranslate warning: {e}")
        legacy_tabs = getattr(self, "function_tabs", None)
        if legacy_tabs is not None:
            for index, key in enumerate(
                (
                    "ribbon.legacy.project_sources",
                    "ribbon.tab.combined_filter",
                    "ribbon.tab.download",
                )
            ):
                if index < legacy_tabs.count():
                    legacy_tabs.setTabText(index, t(key))
        legacy_panel = getattr(self, "function_panel", None)
        if legacy_panel is not None:
            legacy_panel.title = t("ribbon.legacy.panel")
            title_label = getattr(legacy_panel, "lbl_title", None)
            if title_label is not None:
                title_label.setText(legacy_panel.title)
        for attr, key in (
            ("btn_refresh_lark_data", "menu.refresh_source"),
            ("btn_info", "about.title"),
            ("_v2_project_info_btn", "ui.chrome.project_info_columns"),
            ("btn_apply_source_filter", "filter.apply"),
            ("_v2_combo_filter_tab_label", "ribbon.tab.combined_filter"),
            ("lbl_source_flow_type", "filter.source.flow_type"),
            ("lbl_source_flow_status", "grid.column.flow_status"),
            ("lbl_source_filter_toolbar", "filter.source.toolbar"),
            ("lbl_project_filter_title", "filter.project.title"),
        ):
            b = getattr(self, attr, None)
            if b is not None:
                try:
                    b.setText(t(key))
                except Exception:  # noqa: BLE001
                    pass
        for attr in ("_v2_project_filter", "_v2_combo_panel"):
            widget = getattr(self, attr, None)
            if widget is None or not hasattr(widget, "retranslate_ui"):
                continue
            try:
                widget.retranslate_ui()
            except Exception as error:  # noqa: BLE001
                from costflow.services.error_guard import record_error_diagnostic

                record_error_diagnostic(
                    error,
                    context=f"analysis.retranslate.{attr}",
                )
        for attr, key in (
            ("cmb_source_filter", "filter.source.flow_type.placeholder"),
            ("cmb_status_filter", "filter.source.status.placeholder"),
        ):
            combo = getattr(self, attr, None)
            if combo is not None and combo.lineEdit() is not None:
                combo.placeholder = t(key)
                combo.lineEdit().setPlaceholderText(t(key))
        pending_label = getattr(self, "lbl_source_filter_pending", None)
        if pending_label is not None:
            pending_label.setText(
                t("ui.chrome.pending_filter_changes_click_confirm_filter_on_the_right_to_apply")
                if getattr(self, "_v2_source_filter_pending", False)
                else ""
            )
        for attr, key in (
            ("btn_columns", "tb.data_columns"),
            ("btn_export_excel", "tb.export_excel"),
            ("btn_export_csv", "tb.export_csv"),
            ("btn_find", "tb.search_window"),
            ("btn_detach_table", "tb.detach_window"),
            ("_v2_flow_group_cost_btn", "tb.flow_group_cost"),
            ("_v2_columns_btn", "tb.columns_dialog"),
        ):
            b = getattr(self, attr, None)
            if b is not None:
                try:
                    b.setText(t(key))
                except Exception:  # noqa: BLE001
                    pass
        for attr, key in (
            ("btn_row_height", "tb.row_height.tip_detail"),
            ("btn_undo_tb", "tb.undo.tip_detail"),
            ("btn_redo_tb", "tb.redo.tip_detail"),
            ("_v2_flow_group_cost_btn", "tb.flow_group_cost.tip"),
            ("_v2_columns_btn", "tb.columns_dialog.tip"),
        ):
            b = getattr(self, attr, None)
            if b is not None:
                try:
                    b.setToolTip(t(key))
                except Exception:  # noqa: BLE001
                    pass
        if getattr(self, "btn_row_height", None) is not None:
            try:
                self.btn_row_height.setText(
                    t("tb.row_height.auto")
                    if getattr(self, "auto_row_height_enabled", False)
                    else t("tb.row_height.default")
                )
            except Exception:  # noqa: BLE001
                pass
        if getattr(self, "btn_group_cost", None) is not None:
            try:
                self.btn_group_cost.setText(
                    t("tb.group_cost.hide")
                    if getattr(self, "group_by_cost_code", False)
                    else t("tb.group_cost.show")
                )
            except Exception:  # noqa: BLE001
                pass
        if getattr(self, "btn_undo_tb", None) is not None:
            try:
                self.btn_undo_tb.setText(t("tb.undo"))
            except Exception:  # noqa: BLE001
                pass
        if getattr(self, "btn_redo_tb", None) is not None:
            try:
                self.btn_redo_tb.setText(t("tb.redo"))
            except Exception:  # noqa: BLE001
                pass
        # 主数据增删改/导入按钮文案按视角上下文化重设(随语言变)。
        if hasattr(self, "_v2_update_master_edit_buttons"):
            try:
                self._v2_update_master_edit_buttons()
            except Exception as e:  # noqa: BLE001
                print(f"master buttons retranslate warning: {e}")
        record_model = getattr(self, "table_model", None)
        if record_model is not None and hasattr(record_model, "retranslate"):
            try:
                record_model.retranslate()
            except Exception as e:  # noqa: BLE001
                print(f"record table retranslate warning: {e}")
        # 已加载的云端行从 stable raw_cells 原地重译；不触发网络或数据重载。
        retranslate_rows = getattr(self, "_v2_retranslate_loaded_cloud_rows", None)
        if callable(retranslate_rows):
            try:
                retranslate_rows()
            except Exception as e:  # noqa: BLE001
                print(f"cloud rows retranslate warning: {e}")
        # 主网格表头列名/分组名(E-M2): 重绘即按当前语言翻译。
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is not None and hasattr(grid, "retranslate_headers"):
            try:
                grid.retranslate_headers()
            except Exception as e:  # noqa: BLE001
                print(f"grid headers retranslate warning: {e}")
        # B-D 批新视图控件(付款/指标/成本报告/项目预算工作簿)的 tab 名 + 按钮(E-M4 / 条28)。
        for attr in (
            "_v2_payment_widget",
            "_v2_metrics_widget",
            "_v2_cost_report_widget",
            "_v2_budget_workbook",
        ):
            w = self.__dict__.get(attr)
            if w is not None and hasattr(w, "retranslate"):
                try:
                    w.retranslate()
                except Exception as e:  # noqa: BLE001
                    print(f"{attr} retranslate warning: {e}")
        for attr, key in (
            ("_v2_view_filters_btn", "menu.view_filters"),
            ("_v2_clear_filters_btn", "menu.clear_all_filters"),
        ):
            btn = getattr(self, attr, None)
            if btn is not None:
                try:
                    btn.setText(t(key))
                except Exception as e:  # noqa: BLE001
                    print(f"{attr} retranslate warning: {e}")
        for fn in ("_v2_update_filter_status_label", "_v2_update_sort_status_label"):
            cb = getattr(self, fn, None)
            if callable(cb):
                try:
                    cb()
                except Exception as e:  # noqa: BLE001
                    print(f"{fn} retranslate warning: {e}")
        for fn in ("update_data_stats", "update_selection_stats"):
            cb = getattr(self, fn, None)
            if callable(cb):
                try:
                    cb()
                except Exception as e:  # noqa: BLE001
                    print(f"{fn} retranslate warning: {e}")
        retranslate_download = getattr(self, "_v2_retranslate_download_ui", None)
        if callable(retranslate_download):
            retranslate_download()
        render_source_refresh = getattr(self, "_v2_render_source_refresh_statuses", None)
        if callable(render_source_refresh):
            render_source_refresh()
        update_source_meta = getattr(self, "_update_source_meta_label", None)
        if callable(update_source_meta):
            update_source_meta()
        render_projection = getattr(self, "_render_business_api_flow_projection_status", None)
        if callable(render_projection):
            render_projection()
        dialogs = [
            getattr(self, "search_dialog", None),
            getattr(self, "detached_table_window", None),
            *(getattr(self, "_v2_detached_dialogs", None) or ()),
            *(getattr(self, "_v2_parent_row_dialogs", None) or ()),
            *(getattr(self, "_v2_split_parent_dialogs", None) or ()),
            *(getattr(self, "_v2_source_data_objects", None) or ()),
        ]
        seen_dialogs: set[int] = set()
        for dialog in dialogs:
            if dialog is None or id(dialog) in seen_dialogs:
                continue
            seen_dialogs.add(id(dialog))
            retranslate = getattr(dialog, "retranslate", None)
            if callable(retranslate):
                try:
                    retranslate()
                except RuntimeError:
                    # Qt may already have destroyed a just-closed non-modal dialog.
                    continue
        self._v2_update_lang_button()

    def _v2_create_summary_filter_button(self, parent=None):
        from costflow.services.i18n import t

        btn = QToolButton(parent or self)
        btn.setText(t("menu.cost_summary_filter"))
        btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(btn)
        for value in ("Speed Lark", "Ramp", "Payment - Project Expense (Hard Cost)"):
            act = QAction(value, menu)
            act.setCheckable(True)
            act.setChecked(value in self._v2_summary_flow_types)
            act.triggered.connect(
                lambda checked, v=value: self._v2_toggle_summary_filter("flow", v, checked)
            )
            menu.addAction(act)
        menu.addSeparator()
        for value in ("Approved", "Under Review", "Ramp"):
            act = QAction(value, menu)
            act.setCheckable(True)
            act.setChecked(value in self._v2_summary_statuses)
            act.triggered.connect(
                lambda checked, v=value: self._v2_toggle_summary_filter("status", v, checked)
            )
            menu.addAction(act)
        btn.setMenu(menu)
        return btn

    def _v2_toggle_summary_filter(self, kind: str, value: str, checked: bool) -> None:
        target = self._v2_summary_flow_types if kind == "flow" else self._v2_summary_statuses
        if checked:
            target.add(value)
        else:
            target.discard(value)
        self._v2_cost_summary_cache = None
        self._v2_refresh_summary_display_locally()

    def _v2_refresh_summary_display_locally(self) -> None:
        """Apply Cost Summary toolbar state without downloading the snapshot."""

        repaint = getattr(self, "_v2_apply_current_cloud_rows_locally", None)
        if callable(repaint) and repaint():
            return
        cloud_active = getattr(self, "_v2_cloud_authority_active", None)
        if callable(cloud_active) and cloud_active():
            publish_error = getattr(self, "_v2_publish_local_presentation_error", None)
            if callable(publish_error):
                publish_error(_ui_t("status.cloud.local_display_failed"))
            return
        self._v2_refresh_grid()

    def _v2_set_home_view_mode(self, mode_value: str) -> None:
        for key, btn in (getattr(self, "_v2_home_view_buttons", {}) or {}).items():
            btn.blockSignals(True)
            btn.setChecked(key == mode_value)
            btn.blockSignals(False)
        if getattr(self, "_v2_summary_filter_btn", None) is not None:
            self._v2_summary_filter_btn.setVisible(mode_value == "cost_summary")
        if getattr(self, "_v2_summary_project_btn", None) is not None:
            self._v2_summary_project_btn.setVisible(mode_value == "cost_summary")
        if getattr(self, "_v2_project_info_btn", None) is not None:
            self._v2_project_info_btn.setVisible(mode_value == "project_info")

    def _v2_summary_record_allowed(self, rec) -> bool:
        flow_type = str(getattr(rec, "display_flow_type", "") or rec.get("flow_type") or "").strip()
        status = str(getattr(rec, "status_text", "") or rec.get("status") or "").strip()
        return flow_type in (self._v2_summary_flow_types or set()) and status in (
            self._v2_summary_statuses or set()
        )

    def _v2_default_summary_projects(self) -> list:
        raw = """
899 N 19th St
3244 Riddle Rd
931 McKendrie St( TWO ADUS)
374 S 21st St || ADU
850 Villa Ave
634 Elmbrook Way
1620 Lucretia Ct
88 Melrose Ave
4328 Bayne Pl
1073 Crosswind Ct
528 Downing Ave
771 N 16th St
432 N 7th St
125 Kirk Ave
1417 Meadow Glen Way
940 N 7th St
2 Lowery Dr, Atherton
10690 & 10692 Santa Lucia Rd
15549 Miller Ave
4271 Ogden Dr
234 Kirk Ave
1990 Creek Dr
560 Madrone, Sunnyvale
1682 Jamestown Dr
99 Llewellyn Ave
2496 Glen Angus Way
2432 Quimby Rd
14781 McVay Ave
16970 Cypress Way, Los Gatos
2316 Loma Prieta Ln, Menlo Park
1345 Olympia, Campbell
214 Sequoia Ave, Redwood City
280 Yerba Buena Pl, Los Altos
645 Jackson St, Santa Clara
1049 Woodland Ave, Menlo Park
4179 Moreland Way, San Jose
1343 Poplar Ave, Sunnyvale
669 17th Ave
1151 Hazel Ave
2311 Warner Range Ave
10341 Haga Way
20 Castle Ct
1374 Hampton Dr
4041 Marianne Dr
1589 Keesling Ave
975 Berry Ave
298 W Duane Ave
22645 San Juan Rd
215 O'Keefe St
1585 Holt Ave
699 S 9th St
1213 Almaden Ave
410 Mayellen Ave
970-972 S 8th St
83 N King Rd
1065 Tenth Ave
1933 Everglade Ave
1221 Michigan Ave
10620 Culbertson Dr
10812 Hubbard Way
10582 Santa Lucia Rd
812 S 8th St
102 E Maude Ave
1266 Candia Dr
785 Lewiston Ct
3781 Nathan Way
2724 Glen Ferguson Cir
1257 Bracebridge Ct
1424 Grant Rd
222 Southside Dr
10566 John Way
15035 Stratford Dr
1183 Shoreland Dr
6932 Serenity Way
33305 Sandpiper Pl
444 Pocatello Dr
733 Old Orchard Rd
1059 Ernst Way
3228 Camby Rd
755 E Monterey Ave
1258 Doral Ct
2161 W Cerritos Avenue
6418 Elmhurst Ave
11891 Berlyn Dove Ct
916 W Doublegrove St
1232 Fieldgate Ave
3 Blue River
8120 & 8126 White Oak Ave
"""
        return [line.strip() for line in raw.splitlines() if line.strip()]

    def _v2_load_summary_project_filter(self) -> set:
        if self._v2_summary_project_filter is not None:
            return set(self._v2_summary_project_filter)
        values = []
        try:
            import json as _json

            from costflow.db import SettingsDAO

            if self._costflow_db is not None:
                raw = SettingsDAO(self._costflow_db).get("cost_summary_project_filter")
                if raw:
                    data = _json.loads(raw)
                    if isinstance(data, list):
                        values = [str(v).strip() for v in data if str(v).strip()]
        except Exception as e:
            print(f"_v2_load_summary_project_filter warning: {e}")
        self._v2_summary_project_filter = set(values)
        return set(values)

    def _v2_load_summary_display_filter(self) -> dict:
        current = getattr(self, "_v2_summary_display_filter", None)
        if isinstance(current, dict):
            return {
                "cost_owners": set(current.get("cost_owners") or set()),
                "project_types": set(current.get("project_types") or set()),
                "project_ids": set(current.get("project_ids") or set()),
            }
        data = {"cost_owners": set(), "project_types": set(), "project_ids": set()}
        try:
            import json as _json

            from costflow.db import SettingsDAO

            if self._costflow_db is not None:
                raw = SettingsDAO(self._costflow_db).get("cost_summary_display_filter")
                if raw:
                    payload = _json.loads(raw)
                    if isinstance(payload, dict):
                        data = {
                            "cost_owners": set(map(str, payload.get("cost_owners") or [])),
                            "project_types": set(map(str, payload.get("project_types") or [])),
                            "project_ids": set(map(str, payload.get("project_ids") or [])),
                        }
        except Exception as e:
            print(f"_v2_load_summary_display_filter warning: {e}")
        self._v2_summary_display_filter = data
        return data

    def _v2_save_summary_display_filter(self) -> None:
        try:
            import json as _json

            from costflow.db import SettingsDAO

            if self._costflow_db is not None:
                state = self._v2_load_summary_display_filter()
                SettingsDAO(self._costflow_db).set(
                    "cost_summary_display_filter",
                    _json.dumps(
                        {key: sorted(values) for key, values in state.items()},
                        ensure_ascii=False,
                    ),
                )
        except Exception as e:
            print(f"_v2_save_summary_display_filter warning: {e}")

    def _v2_cost_summary_filter_for_presenter(self):
        from costflow.services.project_views import CostSummaryFilter

        state = self._v2_load_summary_display_filter()
        legacy_projects = self._v2_load_summary_project_filter()
        return CostSummaryFilter(
            cost_owners=frozenset(state.get("cost_owners") or set()),
            project_types=frozenset(state.get("project_types") or set()),
            project_ids=frozenset((state.get("project_ids") or set()) | legacy_projects),
        )

    def _v2_apply_summary_display_filter(
        self,
        *,
        cost_owners=None,
        project_types=None,
        project_ids=None,
        persist: bool = True,
        refresh: bool = True,
    ) -> None:
        self._v2_summary_display_filter = {
            "cost_owners": {str(v).strip() for v in (cost_owners or set()) if str(v).strip()},
            "project_types": {str(v).strip() for v in (project_types or set()) if str(v).strip()},
            "project_ids": {str(v).strip() for v in (project_ids or set()) if str(v).strip()},
        }
        self._v2_summary_project_filter = set()
        if persist:
            self._v2_save_summary_display_filter()
        self._v2_cost_summary_cache = None
        self._v2_rebuild_summary_project_menu()
        if refresh:
            self._v2_refresh_summary_display_locally()

    def _v2_clear_summary_display_filter(self, *, refresh: bool = True) -> None:
        self._v2_apply_summary_display_filter(persist=True, refresh=refresh)

    def _v2_open_scoped_cost_owner_picker(self) -> None:
        self._v2_open_scoped_profile_picker("cost_owner")

    def _v2_open_scoped_project_type_picker(self) -> None:
        self._v2_open_scoped_profile_picker("project_type")

    def _v2_scoped_workbench_authority_available(self) -> bool:
        """Expose why a scoped workbench cannot use authoritative business data."""
        if (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            runtime = getattr(self, "_v2_cloud_runtime_instance", lambda: None)()
            if runtime is not None:
                return True
            message = _ui_t("scope.cloud_unavailable.session_message")
            self.lbl_table_hint.setText(message)
            self.lbl_table_hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            QMessageBox.warning(self, _ui_t('scope.cloud_unavailable.title'), message)
            return False
        if self._costflow_db is None:
            QMessageBox.warning(self, _ui_t("ui.chrome.scoped_window"), _ui_t("ui.chrome.database_not_initialized"))
            return False
        from costflow.recovery.runtime_mode import local_flow_recovery_explicitly_enabled

        if not local_flow_recovery_explicitly_enabled(self._costflow_db):
            message = _ui_t("scope.cloud_unavailable.snapshot_required_message")
            self.lbl_table_hint.setText(message)
            self.lbl_table_hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            QMessageBox.warning(self, _ui_t('scope.cloud_unavailable.title'), message)
            return False
        return True

    def _v2_open_scoped_profile_picker(self, field_key: str) -> None:
        from costflow.services.i18n import t

        scope_key = {
            "cost_owner": "nav.cost_owner",
            "project_type": "nav.project_type",
        }.get(field_key, "dlg.scoped.scope.project_id")
        title = t("dlg.scoped.picker.title").format(scope=t(scope_key))
        if self._v2_cloud_authority_active():
            catalog = dict(getattr(self, "_nav_cloud_project_catalog", {}) or {})
            revision = str(
                getattr(self, "_nav_cloud_project_catalog_revision", "") or ""
            ).strip()
            if not catalog or not revision:
                QMessageBox.warning(
                    self,
                    title,
                    _ui_t('scope.project_catalog_unavailable.message'),
                )
                return
            values = sorted(
                {
                    str(item.get(field_key) or "").strip()
                    for item in catalog.values()
                    if str(item.get(field_key) or "").strip()
                }
            )
        else:
            if self._costflow_db is None:
                QMessageBox.warning(self, title, _ui_t("ui.chrome.database_not_initialized"))
                return
            rows = self._costflow_db.fetchall(
                f"""
                SELECT DISTINCT {field_key} AS value
                FROM cloud_project_profile
                WHERE org_id='local' AND is_deleted=0 AND COALESCE({field_key}, '') <> ''
                ORDER BY {field_key}
                """
            )
            values = [
                str(row["value"])
                for row in rows
                if str(row["value"] or "").strip()
            ]
        if not values:
            QMessageBox.information(self, title, _ui_t("ui.controller.analysis.v2_open_scoped_profile_picker.message"))
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setObjectName("scoped_profile_picker_dialog")
        dlg.resize(420, 520)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel(t("dlg.scoped.picker.select_prompt"), dlg))
        selector = QListWidget(dlg)
        selector.setObjectName("scoped_profile_picker_list")
        for value in values:
            item = QListWidgetItem(value, selector)
            item.setData(Qt.ItemDataRole.UserRole, value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
        layout.addWidget(selector, 1)
        buttons = QHBoxLayout()
        btn_cancel = QPushButton(t("common.cancel"), dlg)
        btn_open = QPushButton(t("dlg.scoped.picker.open_btn"), dlg)
        btn_open.setObjectName("scoped_profile_picker_open_btn")
        btn_open.setStyleSheet("font-weight:bold;")
        buttons.addStretch()
        buttons.addWidget(btn_cancel)
        buttons.addWidget(btn_open)
        layout.addLayout(buttons)
        btn_cancel.clicked.connect(dlg.reject)

        def open_checked() -> None:
            chosen = [
                str(selector.item(idx).data(Qt.ItemDataRole.UserRole))
                for idx in range(selector.count())
                if selector.item(idx).checkState() == Qt.CheckState.Checked
            ]
            if not chosen and selector.currentItem() is not None:
                chosen = [str(selector.currentItem().data(Qt.ItemDataRole.UserRole))]
            if not chosen:
                QMessageBox.information(dlg, title, t("dlg.scoped.picker.empty"))
                return
            self._v2_open_scoped_cost_summary_window(field_key, chosen[0], scope_keys=chosen)
            dlg.accept()

        btn_open.clicked.connect(open_checked)
        dlg.exec()

    def _v2_add_cost_summary_custom_column(self, label: str, column_key: str = "") -> None:
        from costflow.services.project_views import VIEW_COST_SUMMARY, CustomColumnService

        if not self._v2_cost_summary_custom_columns_allowed():
            return
        label = str(label or "").strip()
        if not label:
            raise ValueError("自定义列名称不能为空")
        if not column_key:
            import re
            import time

            slug = re.sub(r"[^0-9a-zA-Z_]+", "_", label).strip("_").lower() or "custom"
            column_key = f"custom_{slug}_{int(time.time())}"
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            from costflow.services.business_api_master_mutations import (
                BusinessApiCustomColumnMutationAdapter,
            )

            BusinessApiCustomColumnMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).add_column(
                view_key=VIEW_COST_SUMMARY,
                column_key=column_key,
                label=label,
                created_by=self._current_user_id(),
            )
        else:
            CustomColumnService(self._costflow_db).add_column(
                VIEW_COST_SUMMARY,
                column_key,
                label,
                created_by=self._current_user_id(),
            )
        self._v2_refresh_grid()

    def _v2_cost_summary_custom_columns_allowed(self) -> bool:
        if self._costflow_db is None:
            return False
        try:
            from costflow.services.permission_contract import ACTION_EDIT_BUSINESS

            decision = self._v2_permission_decision(
                ACTION_EDIT_BUSINESS,
                scope={},
            )
            if decision.allowed:
                return True
            QMessageBox.warning(
                self, _ui_t("ui.chrome.cost_summary_custom_columns"), _ui_t("permission.denied")
            )
            return False
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.cost_summary_custom_columns"), _ui_error_message('common.permission_check_failed', e, context='analysis._v2_cost_summary_custom_columns_allowed'))
            return False

    def _v2_cost_summary_custom_column_records(self, *, include_deleted: bool = True) -> list[dict]:
        from costflow.services.project_views import VIEW_COST_SUMMARY, CustomColumnService

        if self._costflow_db is None:
            return []
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            from costflow.services.business_api_master_mutations import (
                BusinessApiCustomColumnMutationAdapter,
            )

            return BusinessApiCustomColumnMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).list_columns(
                view_key=VIEW_COST_SUMMARY,
                include_deleted=include_deleted,
            )
        return CustomColumnService(self._costflow_db).list_columns(
            VIEW_COST_SUMMARY,
            include_deleted=include_deleted,
        )

    def _v2_set_cost_summary_column_hidden(self, column_key: str, hidden: bool) -> None:
        column_key = str(column_key or "").strip()
        if not column_key:
            return
        previous_hidden = set(getattr(self, "_v2_hidden_keys", set()) or set())
        hidden_keys = set(previous_hidden)
        if hidden:
            hidden_keys.add(column_key)
        else:
            hidden_keys.discard(column_key)
        self._v2_hidden_keys = hidden_keys
        apply_local = getattr(self, "_v2_apply_grid_column_state_only", None)
        cloud_active = getattr(self, "_v2_cloud_authority_active", None)
        if callable(cloud_active) and cloud_active():
            if not (callable(apply_local) and apply_local()):
                self._v2_hidden_keys = previous_hidden
                publish_error = getattr(self, "_v2_publish_local_presentation_error", None)
                if callable(publish_error):
                    publish_error(_ui_t("status.cloud.local_display_failed"))
                return
        if hasattr(self, "_v2_remember_hidden_keys_for_mode"):
            self._v2_remember_hidden_keys_for_mode()
        if hasattr(self, "_v2_persist_hidden_keys"):
            self._v2_persist_hidden_keys()
        if callable(cloud_active) and cloud_active():
            return
        self._v2_refresh_grid()

    # ----- 一键隐藏非关键列 (动态成本大改造 M8 / 需求11) -----------------------
    def _v2_set_grid_column_hidden(self, column_key: str, hidden: bool) -> None:
        """通用: 设/清某列在当前视角的隐藏态(改 _v2_hidden_keys + 记忆 + 持久 + 刷新)。"""
        column_key = str(column_key or "").strip()
        if not column_key:
            return
        previous_hidden = set(getattr(self, "_v2_hidden_keys", set()) or set())
        hidden_keys = set(previous_hidden)
        if hidden:
            hidden_keys.add(column_key)
        else:
            hidden_keys.discard(column_key)
        self._v2_hidden_keys = hidden_keys
        apply_local = getattr(self, "_v2_apply_grid_column_state_only", None)
        cloud_active = getattr(self, "_v2_cloud_authority_active", None)
        if callable(cloud_active) and cloud_active():
            if not (callable(apply_local) and apply_local()):
                self._v2_hidden_keys = previous_hidden
                publish_error = getattr(self, "_v2_publish_local_presentation_error", None)
                if callable(publish_error):
                    publish_error(_ui_t("status.cloud.local_display_failed"))
                return
        if hasattr(self, "_v2_remember_hidden_keys_for_mode"):
            self._v2_remember_hidden_keys_for_mode()
        if hasattr(self, "_v2_persist_hidden_keys"):
            self._v2_persist_hidden_keys()
        if callable(cloud_active) and cloud_active():
            return
        self._v2_refresh_grid()

    def _v2_toggle_all_columns_hidden(self, mode) -> None:
        """顶行「隐藏/显示全部列」: 还有列可见→隐藏全部(保留首列防整表空); 否则全部显示。"""
        from costflow.views.grid_columns import visible_columns

        all_keys = [c.key for c in visible_columns(mode, hidden_keys=set())]
        hideable = all_keys[1:]  # 保留第一列, 避免一键隐藏后整表空白
        if not hideable:
            return
        previous_hidden = set(getattr(self, "_v2_hidden_keys", set()) or set())
        hidden_keys = set(previous_hidden)
        if all(k in hidden_keys for k in hideable):
            hidden_keys.difference_update(hideable)  # 当前全隐 → 全部显示
        else:
            hidden_keys.update(hideable)  # 否则 → 隐藏全部(除首列)
        self._v2_hidden_keys = hidden_keys
        apply_local = getattr(self, "_v2_apply_grid_column_state_only", None)
        cloud_active = getattr(self, "_v2_cloud_authority_active", None)
        if callable(cloud_active) and cloud_active():
            if not (callable(apply_local) and apply_local()):
                self._v2_hidden_keys = previous_hidden
                publish_error = getattr(self, "_v2_publish_local_presentation_error", None)
                if callable(publish_error):
                    publish_error(_ui_t("status.cloud.local_display_failed"))
                return
        if hasattr(self, "_v2_remember_hidden_keys_for_mode"):
            self._v2_remember_hidden_keys_for_mode()
        if hasattr(self, "_v2_persist_hidden_keys"):
            self._v2_persist_hidden_keys()
        if callable(cloud_active) and cloud_active():
            return
        self._v2_refresh_grid()

    def _v2_open_column_hide_menu(self, mode=None) -> None:
        """一键隐藏非关键列(需求11): Win11 式勾选菜单——顶行隐藏/显示全部列, 其下每列一项,
        勾选=隐藏。流程/科目视角专用。"""
        from PyQt6.QtGui import QAction
        from PyQt6.QtWidgets import QMenu

        from costflow.views.grid_columns import visible_columns

        mode = mode or self._v2_view_mode
        hidden_keys = set(getattr(self, "_v2_hidden_keys", set()) or set())
        all_cols = list(visible_columns(mode, hidden_keys=set()))
        if not all_cols:
            return
        hideable = [c.key for c in all_cols[1:]]
        all_hidden = bool(hideable) and all(k in hidden_keys for k in hideable)
        menu = QMenu(self)
        top = QAction(_ui_t('grid.columns.show_all') if all_hidden else _ui_t('grid.columns.hide_all_except_first'), self, checkable=True)
        top.setChecked(all_hidden)
        top.triggered.connect(lambda _c=False, m=mode: self._v2_toggle_all_columns_hidden(m))
        menu.addAction(top)
        menu.addSeparator()
        for col in all_cols:
            act = QAction(str(getattr(col, "label", "") or col.key), self, checkable=True)
            act.setChecked(col.key in hidden_keys)  # 勾选=隐藏
            act.triggered.connect(
                lambda checked, k=col.key: self._v2_set_grid_column_hidden(k, checked)
            )
            menu.addAction(act)
        btn = getattr(self, "_v2_hide_columns_btn", None)
        if btn is not None:
            menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))
        else:
            menu.exec()

    def _v2_soft_delete_cost_summary_custom_column(self, column_key: str) -> None:
        from costflow.services.project_views import VIEW_COST_SUMMARY, CustomColumnService

        if self._costflow_db is None or not self._v2_cost_summary_custom_columns_allowed():
            return
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            from costflow.services.business_api_master_mutations import (
                BusinessApiCustomColumnMutationAdapter,
            )

            BusinessApiCustomColumnMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).soft_delete_column(
                view_key=VIEW_COST_SUMMARY,
                column_key=str(column_key or ""),
            )
        else:
            CustomColumnService(self._costflow_db).soft_delete_column(
                VIEW_COST_SUMMARY,
                str(column_key or ""),
                user_id=self._current_user_id(),
            )
        self._v2_hidden_keys.discard(str(column_key or ""))
        self._v2_persist_hidden_keys()
        self._v2_refresh_grid()

    def _v2_restore_cost_summary_custom_column(self, column_key: str) -> None:
        from costflow.services.project_views import VIEW_COST_SUMMARY, CustomColumnService

        if self._costflow_db is None or not self._v2_cost_summary_custom_columns_allowed():
            return
        column_key = str(column_key or "")
        row = next(
            (
                item
                for item in self._v2_cost_summary_custom_column_records(include_deleted=True)
                if str(item.get("column_key") or "") == column_key
            ),
            None,
        )
        if row is None:
            raise ValueError(f"未知自定义列：{column_key}")
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            from costflow.services.business_api_master_mutations import (
                BusinessApiCustomColumnMutationAdapter,
            )

            BusinessApiCustomColumnMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).add_column(
                view_key=VIEW_COST_SUMMARY,
                column_key=column_key,
                label=str(row.get("label") or column_key),
                value_type=str(row.get("value_type") or "text"),
                order_index=int(row.get("order_index") or 1000),
                created_by=self._current_user_id(),
            )
        else:
            CustomColumnService(self._costflow_db).add_column(
                VIEW_COST_SUMMARY,
                column_key,
                str(row.get("label") or column_key),
                value_type=str(row.get("value_type") or "text"),
                order_index=int(row.get("order_index") or 1000),
                created_by=self._current_user_id(),
            )
        self._v2_hidden_keys.discard(column_key)
        self._v2_persist_hidden_keys()
        self._v2_refresh_grid()

    def _v2_open_cost_summary_custom_column_dialog(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, _ui_t("ui.chrome.insert_column"), _ui_t("ui.chrome.database_not_initialized"))
            return
        label, ok = QInputDialog.getText(self, _ui_t("ui.controller.analysis.v2_open_cost_summary_custom_column_dialog.title"), _ui_t("custom_columns.name_prompt"))
        if not ok:
            return
        try:
            self._v2_add_cost_summary_custom_column(label)
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.insert_column"), _ui_error_message('custom_columns.add_failed', e, context='analysis._v2_open_cost_summary_custom_column_dialog'))

    def _v2_open_cost_summary_columns_manager(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, _ui_t("ui.chrome.cost_summary_column_management"), _ui_t("ui.chrome.database_not_initialized"))
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(_ui_t("ui.controller.analysis.v2_open_cost_summary_columns_manager.title"))
        dlg.resize(640, 460)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            _ui_t("custom_columns.visibility_help")
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        items = QListWidget(dlg)
        hidden = set(getattr(self, "_v2_hidden_keys", set()) or set())
        for row in self._v2_cost_summary_custom_column_records(include_deleted=True):
            column_key = str(row.get("column_key") or "")
            if not column_key:
                continue
            deleted = bool(row.get("is_deleted"))
            label = str(row.get("label") or column_key)
            text = f"{label} ({column_key})" + (" - 已删除，可恢复" if deleted else "")
            item = QListWidgetItem(text, items)
            item.setData(Qt.ItemDataRole.UserRole, column_key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Unchecked
                if deleted or column_key in hidden
                else Qt.CheckState.Checked
            )
            if deleted:
                item.setToolTip(_ui_t("ui.controller.analysis.v2_open_cost_summary_columns_manager.tooltip"))
        layout.addWidget(items, 1)

        buttons = QHBoxLayout()
        btn_apply_visibility = QPushButton(_ui_t("custom_columns.apply_visibility"), dlg)
        btn_delete = QPushButton(_ui_t("custom_columns.delete_selected"), dlg)
        btn_restore = QPushButton(_ui_t("custom_columns.restore_selected"), dlg)
        btn_close = QPushButton(_ui_t("common.close"), dlg)
        buttons.addWidget(btn_apply_visibility)
        buttons.addWidget(btn_delete)
        buttons.addWidget(btn_restore)
        buttons.addStretch()
        buttons.addWidget(btn_close)
        layout.addLayout(buttons)

        def selected_column_key() -> str:
            selected = items.selectedItems()
            return str(selected[0].data(Qt.ItemDataRole.UserRole)) if selected else ""

        def apply_visibility() -> None:
            hidden_keys = set(getattr(self, "_v2_hidden_keys", set()) or set())
            for i in range(items.count()):
                item = items.item(i)
                column_key = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if not column_key:
                    continue
                if item.checkState() == Qt.CheckState.Checked:
                    hidden_keys.discard(column_key)
                else:
                    hidden_keys.add(column_key)
            self._v2_hidden_keys = hidden_keys
            self._v2_persist_hidden_keys()
            if not self._v2_apply_grid_column_state_only():
                self._v2_refresh_presentation_only()

        def delete_selected() -> None:
            column_key = selected_column_key()
            if not column_key:
                QMessageBox.information(dlg, _ui_t("ui.chrome.delete_custom_column"), _ui_t("ui.chrome.please_select_a_custom_column_first"))
                return
            try:
                self._v2_soft_delete_cost_summary_custom_column(column_key)
                dlg.accept()
            except Exception as e:
                QMessageBox.warning(dlg, _ui_t("ui.chrome.delete_custom_column"), _ui_error_message('common.delete_failed', e, context='analysis.delete_selected'))

        def restore_selected() -> None:
            column_key = selected_column_key()
            if not column_key:
                QMessageBox.information(dlg, _ui_t("ui.chrome.restore_custom_column"), _ui_t("ui.chrome.please_select_a_custom_column_first"))
                return
            try:
                self._v2_restore_cost_summary_custom_column(column_key)
                dlg.accept()
            except Exception as e:
                QMessageBox.warning(dlg, _ui_t("ui.chrome.restore_custom_column"), _ui_error_message('common.restore_failed', e, context='analysis.restore_selected'))

        btn_apply_visibility.clicked.connect(apply_visibility)
        btn_delete.clicked.connect(delete_selected)
        btn_restore.clicked.connect(restore_selected)
        btn_close.clicked.connect(dlg.accept)
        dlg.exec()

    def _v2_add_project_info_custom_column(self, label: str, column_key: str = "") -> None:
        from costflow.services.project_views import VIEW_PROJECT_INFO, CustomColumnService

        if not self._v2_project_info_custom_columns_allowed():
            return
        label = str(label or "").strip()
        if not label:
            raise ValueError("自定义列名称不能为空")
        if not column_key:
            import re
            import time

            slug = re.sub(r"[^0-9a-zA-Z_]+", "_", label).strip("_").lower() or "custom"
            column_key = f"custom_{slug}_{int(time.time())}"
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            from costflow.services.business_api_master_mutations import (
                BusinessApiCustomColumnMutationAdapter,
            )

            BusinessApiCustomColumnMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).add_column(
                view_key=VIEW_PROJECT_INFO,
                column_key=column_key,
                label=label,
                created_by=self._current_user_id(),
            )
        else:
            CustomColumnService(self._costflow_db).add_column(
                VIEW_PROJECT_INFO,
                column_key,
                label,
                created_by=self._current_user_id(),
            )
        self._v2_refresh_grid()

    def _v2_project_info_custom_columns_allowed(self) -> bool:
        if self._costflow_db is None:
            return False
        try:
            from costflow.services.permission_contract import ACTION_EDIT_BUSINESS

            decision = self._v2_permission_decision(
                ACTION_EDIT_BUSINESS,
                scope={},
            )
            if decision.allowed:
                return True
            QMessageBox.warning(
                self, _ui_t("ui.chrome.project_info_custom_columns"), _ui_t("permission.denied")
            )
            return False
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.project_info_custom_columns"), _ui_error_message('common.permission_check_failed', e, context='analysis._v2_project_info_custom_columns_allowed'))
            return False

    def _v2_project_info_custom_column_records(self, *, include_deleted: bool = True) -> list[dict]:
        from costflow.services.project_views import VIEW_PROJECT_INFO, CustomColumnService

        if self._costflow_db is None:
            return []
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            from costflow.services.business_api_master_mutations import (
                BusinessApiCustomColumnMutationAdapter,
            )

            return BusinessApiCustomColumnMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).list_columns(
                view_key=VIEW_PROJECT_INFO,
                include_deleted=include_deleted,
            )
        return CustomColumnService(self._costflow_db).list_columns(
            VIEW_PROJECT_INFO,
            include_deleted=include_deleted,
        )

    def _v2_set_project_info_column_hidden(self, column_key: str, hidden: bool) -> None:
        column_key = str(column_key or "").strip()
        if not column_key:
            return
        previous_hidden = set(getattr(self, "_v2_hidden_keys", set()) or set())
        hidden_keys = set(previous_hidden)
        if hidden:
            hidden_keys.add(column_key)
        else:
            hidden_keys.discard(column_key)
        self._v2_hidden_keys = hidden_keys
        apply_local = getattr(self, "_v2_apply_grid_column_state_only", None)
        cloud_active = getattr(self, "_v2_cloud_authority_active", None)
        if callable(cloud_active) and cloud_active():
            if not (callable(apply_local) and apply_local()):
                self._v2_hidden_keys = previous_hidden
                publish_error = getattr(self, "_v2_publish_local_presentation_error", None)
                if callable(publish_error):
                    publish_error(_ui_t("status.cloud.local_display_failed"))
                return
        if hasattr(self, "_v2_remember_hidden_keys_for_mode"):
            self._v2_remember_hidden_keys_for_mode()
        if hasattr(self, "_v2_persist_hidden_keys"):
            self._v2_persist_hidden_keys()
        if callable(cloud_active) and cloud_active():
            return
        self._v2_refresh_grid()

    def _v2_soft_delete_project_info_custom_column(self, column_key: str) -> None:
        from costflow.services.project_views import VIEW_PROJECT_INFO, CustomColumnService

        if self._costflow_db is None or not self._v2_project_info_custom_columns_allowed():
            return
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            from costflow.services.business_api_master_mutations import (
                BusinessApiCustomColumnMutationAdapter,
            )

            BusinessApiCustomColumnMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).soft_delete_column(
                view_key=VIEW_PROJECT_INFO,
                column_key=str(column_key or ""),
            )
        else:
            CustomColumnService(self._costflow_db).soft_delete_column(
                VIEW_PROJECT_INFO,
                str(column_key or ""),
                user_id=self._current_user_id(),
            )
        self._v2_hidden_keys.discard(str(column_key or ""))
        self._v2_persist_hidden_keys()
        self._v2_refresh_grid()

    def _v2_restore_project_info_custom_column(self, column_key: str) -> None:
        from costflow.services.project_views import VIEW_PROJECT_INFO, CustomColumnService

        if self._costflow_db is None or not self._v2_project_info_custom_columns_allowed():
            return
        column_key = str(column_key or "")
        row = next(
            (
                item
                for item in self._v2_project_info_custom_column_records(include_deleted=True)
                if str(item.get("column_key") or "") == column_key
            ),
            None,
        )
        if row is None:
            raise ValueError(f"未知自定义列：{column_key}")
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            from costflow.services.business_api_master_mutations import (
                BusinessApiCustomColumnMutationAdapter,
            )

            BusinessApiCustomColumnMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).add_column(
                view_key=VIEW_PROJECT_INFO,
                column_key=column_key,
                label=str(row.get("label") or column_key),
                value_type=str(row.get("value_type") or "text"),
                order_index=int(row.get("order_index") or 1000),
                created_by=self._current_user_id(),
            )
        else:
            CustomColumnService(self._costflow_db).add_column(
                VIEW_PROJECT_INFO,
                column_key,
                str(row.get("label") or column_key),
                value_type=str(row.get("value_type") or "text"),
                order_index=int(row.get("order_index") or 1000),
                created_by=self._current_user_id(),
            )
        self._v2_hidden_keys.discard(column_key)
        self._v2_persist_hidden_keys()
        self._v2_refresh_grid()

    def _v2_open_project_info_custom_column_dialog(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, _ui_t("ui.chrome.insert_column"), _ui_t("ui.chrome.database_not_initialized"))
            return
        label, ok = QInputDialog.getText(self, _ui_t("ui.controller.analysis.v2_open_project_info_custom_column_dialog.title"), _ui_t("custom_columns.name_prompt"))
        if not ok:
            return
        try:
            self._v2_add_project_info_custom_column(label)
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.insert_column"), _ui_error_message('custom_columns.add_failed', e, context='analysis._v2_open_project_info_custom_column_dialog'))

    def _v2_open_project_info_columns_manager(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, _ui_t("ui.chrome.project_info_column_management"), _ui_t("ui.chrome.database_not_initialized"))
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(_ui_t("ui.controller.analysis.v2_open_project_info_columns_manager.title"))
        dlg.resize(640, 460)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            _ui_t("custom_columns.visibility_help")
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        items = QListWidget(dlg)
        hidden = set(getattr(self, "_v2_hidden_keys", set()) or set())
        for row in self._v2_project_info_custom_column_records(include_deleted=True):
            column_key = str(row.get("column_key") or "")
            if not column_key:
                continue
            deleted = bool(row.get("is_deleted"))
            label = str(row.get("label") or column_key)
            text = f"{label} ({column_key})" + (" - 已删除，可恢复" if deleted else "")
            item = QListWidgetItem(text, items)
            item.setData(Qt.ItemDataRole.UserRole, column_key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Unchecked
                if deleted or column_key in hidden
                else Qt.CheckState.Checked
            )
            if deleted:
                item.setToolTip(_ui_t("ui.controller.analysis.v2_open_project_info_columns_manager.tooltip"))
        layout.addWidget(items, 1)

        buttons = QHBoxLayout()
        btn_apply_visibility = QPushButton(_ui_t("custom_columns.apply_visibility"), dlg)
        btn_delete = QPushButton(_ui_t("custom_columns.delete_selected"), dlg)
        btn_restore = QPushButton(_ui_t("custom_columns.restore_selected"), dlg)
        btn_close = QPushButton(_ui_t("common.close"), dlg)
        buttons.addWidget(btn_apply_visibility)
        buttons.addWidget(btn_delete)
        buttons.addWidget(btn_restore)
        buttons.addStretch()
        buttons.addWidget(btn_close)
        layout.addLayout(buttons)

        def selected_column_key() -> str:
            selected = items.selectedItems()
            return str(selected[0].data(Qt.ItemDataRole.UserRole)) if selected else ""

        def apply_visibility() -> None:
            hidden_keys = set(getattr(self, "_v2_hidden_keys", set()) or set())
            for i in range(items.count()):
                item = items.item(i)
                column_key = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if not column_key:
                    continue
                if item.checkState() == Qt.CheckState.Checked:
                    hidden_keys.discard(column_key)
                else:
                    hidden_keys.add(column_key)
            self._v2_hidden_keys = hidden_keys
            self._v2_persist_hidden_keys()
            if not self._v2_apply_grid_column_state_only():
                self._v2_refresh_presentation_only()

        def delete_selected() -> None:
            column_key = selected_column_key()
            if not column_key:
                QMessageBox.information(dlg, _ui_t("ui.chrome.delete_custom_column"), _ui_t("ui.chrome.please_select_a_custom_column_first"))
                return
            try:
                self._v2_soft_delete_project_info_custom_column(column_key)
                dlg.accept()
            except Exception as e:
                QMessageBox.warning(dlg, _ui_t("ui.chrome.delete_custom_column"), _ui_error_message('common.delete_failed', e, context='analysis.delete_selected'))

        def restore_selected() -> None:
            column_key = selected_column_key()
            if not column_key:
                QMessageBox.information(dlg, _ui_t("ui.chrome.restore_custom_column"), _ui_t("ui.chrome.please_select_a_custom_column_first"))
                return
            try:
                self._v2_restore_project_info_custom_column(column_key)
                dlg.accept()
            except Exception as e:
                QMessageBox.warning(dlg, _ui_t("ui.chrome.restore_custom_column"), _ui_error_message('common.restore_failed', e, context='analysis.restore_selected'))

        btn_apply_visibility.clicked.connect(apply_visibility)
        btn_delete.clicked.connect(delete_selected)
        btn_restore.clicked.connect(restore_selected)
        btn_close.clicked.connect(dlg.accept)
        dlg.exec()

    def _v2_rebuild_project_info_menu(self) -> None:
        btn = getattr(self, "_v2_project_info_btn", None)
        if btn is None:
            return
        menu = QMenu(btn)
        menu.addAction(_ui_t("ui.controller.analysis.v2_rebuild_project_info_menu.action"), self._v2_open_project_info_custom_column_dialog)
        menu.addAction(_ui_t("ui.controller.analysis.v2_rebuild_project_info_menu.action_2"), self._v2_open_project_info_columns_manager)
        btn.setMenu(menu)

    def _v2_save_summary_project_filter(self) -> None:
        try:
            import json as _json

            from costflow.db import SettingsDAO

            if self._costflow_db is not None:
                SettingsDAO(self._costflow_db).set(
                    "cost_summary_project_filter",
                    _json.dumps(
                        sorted(self._v2_load_summary_project_filter(), key=str.casefold),
                        ensure_ascii=False,
                    ),
                )
        except Exception as e:
            print(f"_v2_save_summary_project_filter warning: {e}")

    def _v2_rebuild_summary_project_menu(self) -> None:
        from costflow.services.i18n import t

        btn = getattr(self, "_v2_summary_project_btn", None)
        if btn is None:
            return
        menu = QMenu(btn)
        state = self._v2_load_summary_display_filter()
        active_count = sum(len(values) for values in state.values()) + len(
            self._v2_load_summary_project_filter()
        )
        menu.addAction(t("menu.summary_open_dialog"), self._v2_open_summary_display_filter_dialog)
        menu.addAction(
            t("menu.summary_clear_display_filter"), self._v2_clear_summary_display_filter
        )
        menu.addSeparator()
        menu.addAction(
            t("menu.summary_insert_custom_column"),
            self._v2_open_cost_summary_custom_column_dialog,
        )
        menu.addAction(
            t("menu.summary_manage_custom_columns"),
            self._v2_open_cost_summary_columns_manager,
        )
        menu.addAction(t("menu.summary_scope_cost_owner"), self._v2_open_scoped_cost_owner_picker)
        menu.addAction(
            t("menu.summary_scope_project_type"), self._v2_open_scoped_project_type_picker
        )
        if active_count:
            menu.addSeparator()
            menu.addAction(t("menu.summary_selected_count").format(count=active_count)).setEnabled(
                False
            )
        btn.setMenu(menu)

    def _v2_set_all_summary_projects(self, checked: bool) -> None:
        self._v2_summary_project_filter = (
            set(self._v2_default_summary_projects()) if checked else set()
        )
        self._v2_save_summary_project_filter()
        self._v2_rebuild_summary_project_menu()
        self._v2_cost_summary_cache = None
        self._v2_refresh_summary_display_locally()

    def _v2_toggle_summary_project(self, value: str, checked: bool) -> None:
        selected = self._v2_load_summary_project_filter()
        if checked:
            selected.add(value)
        else:
            selected.discard(value)
        self._v2_summary_project_filter = selected
        self._v2_save_summary_project_filter()
        self._v2_cost_summary_cache = None
        self._v2_refresh_summary_display_locally()

    def _v2_project_filter_key(self, text: str) -> set:
        try:
            from costflow.project_map import address_prefix_core, normalize_address_core

            return {
                v
                for v in {
                    str(text or "").strip().casefold(),
                    normalize_address_core(text).casefold(),
                    address_prefix_core(text).casefold(),
                }
                if v
            }
        except Exception:
            return {str(text or "").strip().casefold()} if str(text or "").strip() else set()

    def _v2_filter_cost_summary_rows(self, rows):
        """成本汇总视角的项目筛选门槛 (修复: 优先尊重侧栏 ProjectFilterWidget)。

        - 若 ProjectFilterWidget 已确认且有选中项目, 直接以它的 selected_names
          作为白名单 (用户最新需求: 数据源筛选确认后应立即体现在数据展示)。
        - 否则 fallback 到 toolbar 上独立的「成本汇总项目下拉」白名单。
        - 若两者都为空, 不展示任何 summary 行 (与原行为保持一致)。
        """
        proj_filter_names: set = set()
        if self._v2_project_filter is not None:
            try:
                state = self._v2_project_filter.state()
                if not state.is_empty():
                    proj_filter_names = {
                        str(n or "").strip()
                        for n in (getattr(state, "selected_names", set()) or set())
                        if str(n or "").strip()
                    }
            except Exception:
                proj_filter_names = set()
        if proj_filter_names:
            selected = proj_filter_names
        else:
            selected = self._v2_load_summary_project_filter()
        if not selected:
            return list(rows)
        selected_keys = set()
        for item in selected:
            selected_keys.update(self._v2_project_filter_key(item))
        out = []
        for row in rows:
            values = [
                row.cells.get("summary_project_name", ""),
            ]
            values.extend(row.raw_cells.get("filter_names") or [])
            row_keys = set()
            for value in values:
                row_keys.update(self._v2_project_filter_key(str(value or "")))
            if row_keys & selected_keys:
                out.append(row)
        return out

    def _v2_build_summary_display_filter_dialog(self) -> QDialog:
        state = self._v2_load_summary_display_filter()
        if self._v2_cloud_authority_active():
            catalog = dict(getattr(self, "_nav_cloud_project_catalog", {}) or {})
            revision = str(
                getattr(self, "_nav_cloud_project_catalog_revision", "") or ""
            ).strip()
            if not revision:
                raise RuntimeError(_ui_t("scope.project_catalog_unavailable.message"))
            rows = [
                {
                    "project_id": str(project_id or "").strip(),
                    "project_name": str(item.get("project_name") or "").strip(),
                    "cost_owner": str(item.get("cost_owner") or "").strip(),
                    "project_type": str(item.get("project_type") or "").strip(),
                }
                for project_id, item in catalog.items()
                if str(project_id or "").strip()
                and isinstance(item, dict)
                and str(item.get("project_name") or "").strip()
            ]
            rows.sort(
                key=lambda row: (
                    row["cost_owner"].casefold(),
                    row["project_type"].casefold(),
                    row["project_name"].casefold(),
                )
            )
        else:
            if self._costflow_db is None:
                raise RuntimeError("数据库未初始化。")
            rows = [
                dict(row)
                for row in self._costflow_db.fetchall(
                    """
                    SELECT m.project_id, m.project_name, p.cost_owner, p.project_type
                    FROM cloud_project_master m
                    LEFT JOIN cloud_project_profile p
                      ON p.org_id=m.org_id AND p.project_id=m.project_id AND p.is_deleted=0
                    WHERE m.org_id='local' AND m.is_deleted=0
                    ORDER BY COALESCE(p.cost_owner, ''), COALESCE(p.project_type, ''), m.project_id
                    """
                )
            ]
        owners = sorted(
            {str(row["cost_owner"] or "") for row in rows if str(row["cost_owner"] or "").strip()}
        )
        types = sorted(
            {
                str(row["project_type"] or "")
                for row in rows
                if str(row["project_type"] or "").strip()
            }
        )

        dlg = QDialog(self)
        dlg.setWindowTitle(_ui_t("ui.chrome.filter_summary_display_projects"))
        dlg.setObjectName("summary_display_filter_dialog")
        dlg.resize(760, 620)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            _ui_t("ui.controller.analysis.v2_build_summary_display_filter_dialog.text")
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        def make_list(
            title: str,
            values: list[str],
            checked: set[str],
            object_name: str,
        ) -> QListWidget:
            layout.addWidget(QLabel(title))
            widget = QListWidget(dlg)
            widget.setObjectName(object_name)
            for value in values:
                item = QListWidgetItem(value, widget)
                item.setData(Qt.ItemDataRole.UserRole, value)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if value in checked else Qt.CheckState.Unchecked
                )
            layout.addWidget(widget, 1)
            return widget

        owner_list = make_list(
            _ui_t("ui.controller.analysis.v2_build_summary_display_filter_dialog.title"),
            owners,
            state.get("cost_owners") or set(),
            "summary_display_owner_list",
        )
        type_list = make_list(
            _ui_t("ui.controller.analysis.v2_build_summary_display_filter_dialog.title_2"),
            types,
            state.get("project_types") or set(),
            "summary_display_type_list",
        )
        project_values = [str(row["project_name"] or "") for row in rows]
        project_list = make_list(
            _ui_t("ui.controller.analysis.v2_build_summary_display_filter_dialog.title_3"),
            project_values,
            set(),
            "summary_display_project_list",
        )
        checked_project_ids = state.get("project_ids") or set()
        for idx, row in enumerate(rows):
            item = project_list.item(idx)
            project_id = str(row["project_id"] or "").strip()
            item.setData(Qt.ItemDataRole.UserRole, project_id)
            item.setCheckState(
                Qt.CheckState.Checked
                if project_id in checked_project_ids
                else Qt.CheckState.Unchecked
            )

        buttons = QHBoxLayout()
        btn_clear = QPushButton(_ui_t("ui.controller.analysis.v2_build_summary_display_filter_dialog.text_2"), dlg)
        btn_clear.setObjectName("summary_display_clear_btn")
        btn_cancel = QPushButton(_ui_t("common.cancel"), dlg)
        btn_cancel.setObjectName("summary_display_cancel_btn")
        btn_save = QPushButton(_ui_t("ui.controller.analysis.v2_build_summary_display_filter_dialog.text_4"), dlg)
        btn_save.setObjectName("summary_display_save_btn")
        btn_save.setStyleSheet("font-weight:bold;")
        buttons.addWidget(btn_clear)
        buttons.addStretch()
        buttons.addWidget(btn_cancel)
        buttons.addWidget(btn_save)
        layout.addLayout(buttons)
        btn_cancel.clicked.connect(dlg.reject)
        btn_clear.clicked.connect(lambda: (self._v2_clear_summary_display_filter(), dlg.accept()))

        def checked_values(widget: QListWidget) -> set[str]:
            return {
                str(widget.item(i).data(Qt.ItemDataRole.UserRole))
                for i in range(widget.count())
                if widget.item(i).checkState() == Qt.CheckState.Checked
            }

        def apply() -> None:
            self._v2_apply_summary_display_filter(
                cost_owners=checked_values(owner_list),
                project_types=checked_values(type_list),
                project_ids=checked_values(project_list),
            )
            dlg.accept()

        btn_save.clicked.connect(apply)
        return dlg

    def _v2_open_summary_display_filter_dialog(self) -> None:
        if self._v2_cloud_authority_active():
            revision = str(
                getattr(self, "_nav_cloud_project_catalog_revision", "") or ""
            ).strip()
            if not revision:
                self._v2_pending_summary_filter_dialog = True
                request_catalog = getattr(
                    self,
                    "_v2_request_navigation_project_catalog",
                    None,
                )
                if callable(request_catalog) and request_catalog():
                    return
                self.__dict__.pop("_v2_pending_summary_filter_dialog", None)
        try:
            dlg = self._v2_build_summary_display_filter_dialog()
        except RuntimeError as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.filter_summary_display_projects"), _ui_error_message('error.operation_failed.message', e, context='analysis._v2_open_summary_display_filter_dialog'))
            return
        dlg.exec()

    def _v2_on_toolbar_action(self, action_id: str, payload: dict):
        """Single fan-out for every TopToolbar emit. Keeps the main window
        free of one-off slots."""
        if action_id.startswith("view.") and action_id != "view.open_independent":
            self.__dict__.pop("_nav_pending_project_navigation", None)
        if action_id == "view.open_independent":
            self._v2_open_independent_view()
            return
        if action_id == "supplier.recode":
            self._v2_open_supplier_recode()
            return
        if action_id == "ledger.import":
            self._v2_import_financial_ledger()
            return
        if action_id == "ledger.reopen":
            self._v2_reopen_financial_ledger()
            return
        try:
            from costflow.views.grid_columns import ViewMode
        except Exception:
            ViewMode = None  # noqa: N806

        # --- AI 造价分析(批量 + 汇总窗) ---
        if action_id == "ai.batch_cost_analysis":
            self._v2_batch_ai_cost_analysis()
            return
        if action_id == "ai.cost_analysis_summary":
            self._v2_open_ai_cost_summary()
            return

        if action_id == "manual_import.format_help":
            from costflow.services.i18n import t

            try:
                from costflow.views.import_help_dialog import ImportHelpDialog

                ImportHelpDialog(self).exec()
            except Exception as exc:  # noqa: BLE001 — user action must fail visibly
                QMessageBox.warning(
                    self,
                    t("dlg.import_help.open_failed_title", "导入格式说明"),
                    _ui_error_message('dlg.import_help.open_failed', exc, context='analysis._v2_on_toolbar_action'),
                )
            return

        # --- 自动更新数据库 ---
        if action_id == "auto_update.speed_lark":
            self.start_lark_data_refresh(sources={SOURCE_SPEED_LARK})
            return
        if action_id == "auto_update.ramp":
            self.start_lark_data_refresh(sources={SOURCE_RAMP})
            return
        if action_id == "auto_update.payment_lark":
            self.start_lark_data_refresh(sources={SOURCE_PAYMENT_LARK})
            return
        if action_id == "auto_update.project":
            QMessageBox.information(
                self, _ui_t("ui.controller.analysis.v2_on_toolbar_action.title"), _ui_t("ui.controller.analysis.v2_on_toolbar_action.message")
            )
            return

        # --- 导出 ---
        if action_id.startswith("export."):
            mode = "excel" if action_id.endswith(".xlsx") else "csv"
            # #15(owner 2026-06-19): 「导出选择项目/所有项目」= 每个项目一个多-sheet Excel(全项目汇总 +
            # 各视角)。CSV 不支持多 sheet → 提示改用 Excel。「导出当前显示页」仍走原 export_data(所见即所得)。
            if action_id.startswith("export.selected") or action_id.startswith("export.all"):
                if mode == "csv":
                    QMessageBox.information(
                        self,
                        _ui_t("ui.controller.analysis.v2_on_toolbar_action.title_2"),
                        _ui_t("ui.controller.analysis.v2_on_toolbar_action.message_2"),
                    )
                    return
                self._v2_export_project_hierarchy(
                    "selected" if action_id.startswith("export.selected") else "all"
                )
                return
            self.export_data(mode)  # 导出当前显示页(所见即所得)
            return

        # --- 保存及同步 ---

        # --- 视角切换 ---
        if action_id == "view.cost_summary" and ViewMode is not None:
            self._v2_project_drilldown_key = ""
            self._v2_summary_drilldown_active = False
            self._v2_on_view_mode_changed(ViewMode.COST_SUMMARY)
            return
        if action_id == "view.project_info" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
            return
        if action_id == "view.project_budget" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.PROJECT_BUDGET)
            return
        if action_id == "view.cost_code" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.COST_CODE)
            return
        if action_id == "view.cost_summary_detail" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.COST_SUMMARY_DETAIL)
            return
        if action_id == "view.contract_ledger" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.CONTRACT_LEDGER)
            return
        if action_id == "view.off_process_cost" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.OFF_PROCESS_COST)
            return
        if action_id == "view.flow" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.FLOW)
            return
        if action_id == "view.supplier" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.SUPPLIER)
            return
        if action_id == "view.metrics" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.METRICS)
            return
        if action_id == "view.fee_category" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.FEE_CATEGORY)
            return
        if action_id == "view.payment" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.PAYMENT)
            return
        if action_id == "view.cost_report" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.COST_REPORT)
            return
        if action_id == "view.cost_code_dict" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.COST_CODE_DICT)
            return
        if action_id == "master.add_row":
            self._v2_master_add_row()
            return
        if action_id == "master.del_row":
            self._v2_master_delete_selected()
            return
        if action_id == "master.import":
            self._v2_master_import_excel()
            return
        if action_id == "master.changelog":
            self._v2_show_change_log()
            return

        # --- 重算(owner: 手动强制按当前数据重算所有视角) ---

        # --- 撤销 / 重做 ---
        if action_id == "edit.undo":
            if self._v2_undo_stack is not None:
                self._v2_undo_stack.undo()
            return
        if action_id == "edit.redo":
            if self._v2_undo_stack is not None:
                self._v2_undo_stack.redo()
            return

        # --- 列显示 / 隐藏 ---
        if action_id == "columns.toggle":
            self._v2_open_column_dialog()
            return

        # --- 隐藏被拆分行 ---
        if action_id == "splits.hide":
            from costflow.views.grid_columns import ViewMode

            if self._v2_view_mode != ViewMode.FLOW:
                return
            self._v2_hide_split_rows = True
            if self._v2_top_toolbar is not None and hasattr(
                self._v2_top_toolbar, "set_split_rows_hidden"
            ):
                self._v2_top_toolbar.set_split_rows_hidden(True)
            apply_local = getattr(self, "_v2_apply_current_cloud_flow_presentation", None)
            if callable(apply_local) and apply_local():
                return
            cloud_active = getattr(self, "_v2_cloud_authority_active", None)
            if callable(cloud_active) and cloud_active():
                publish_error = getattr(self, "_v2_publish_local_presentation_error", None)
                if callable(publish_error):
                    publish_error(_ui_t("status.cloud.local_display_failed"))
                return
            self._v2_refresh_grid()
            return
        if action_id == "splits.open_parents":
            self._v2_open_current_project_split_parents()
            return

        # --- AI / 翻译 ---
        if action_id == "update.check":
            self._v2_manual_check_update()
            return

        print(f"unknown toolbar action: {action_id} payload={payload}")

    def _v2_reload_master_indexes(self) -> None:
        """轻量: 用最新主数据重建 项目/供应商 索引(resolver / presenter 名字映射、供应商主数据视图行
        都从这取)。**即时**跑(很便宜, 只 load_*_from_db)→ 主数据视图新增/改名/删除即现; 重活(重识别
        未识别的流程叶子)另由防抖的 :meth:`_v2_rerecognize_after_master_change` 做(C2)。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            from costflow.services.business_api_read_models import load_master_indexes_for_desktop

            master_indexes = load_master_indexes_for_desktop(
                db,
                getattr(self, "_costflow_cloud", None),
            )
            self._costflow_projects = master_indexes.projects
            self._costflow_vendors = master_indexes.vendors
            self._business_api_master_index_source = master_indexes.source
            self._business_api_master_index_snapshot_versions = dict(
                master_indexes.snapshot_versions
            )
            engine = getattr(self, "_costflow_split_engine", None)
            if engine is not None:
                engine.project_index = self._costflow_projects
                engine._project_resolver = None
        except Exception as e:  # noqa: BLE001 — 索引重建失败不应中断保存
            print(f"_v2_reload_master_indexes warning: {e}")

    def _v2_rerecognize_after_master_change(self) -> None:
        """Dispatch master-data completion to cloud projection or explicit recovery."""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            from costflow.services.business_api_read_models import (
                business_api_read_models_enabled,
            )

            cloud_mode = business_api_read_models_enabled(db)
        except Exception as exc:  # fail closed: never infer local authority
            print(f"business api mode check warning: {exc}")
            cloud_mode = True
        if cloud_mode:
            self._v2_schedule_authoritative_flow_projection_refresh()
            return

        from costflow.recovery.legacy_master_recognition import (
            rerecognize_after_master_change,
        )

        rerecognize_after_master_change(self)

    def _v2_schedule_authoritative_flow_projection_refresh(self) -> None:
        """Mark the cloud projection pending, then queue the existing B5b1 worker."""
        self._business_api_flow_projection_state = "loading"
        self._business_api_flow_projection_read_only = True
        self._business_api_flow_projection_error = ""
        label = getattr(self, "lbl_excel_status", None)
        if label is not None:
            label.setText(_ui_t('flow.projection.pending_readonly.status'))
            label.setStyleSheet("color: #b06000; font-weight: bold;")
            label.setToolTip(
                _ui_t('flow.projection.queued_readonly.tooltip')
            )
        if hasattr(self, "_v2_refresh_grid"):
            self._v2_refresh_grid()

        def start_refresh() -> None:
            try:
                self._start_business_api_flow_projection_refresh()
            except Exception as exc:  # noqa: BLE001 - surface transport startup failure
                self._set_business_api_flow_projection_unavailable(str(exc))

        try:
            from PyQt6.QtCore import QTimer

            QTimer.singleShot(0, start_refresh)
        except Exception as exc:  # scheduling failure must stay fail-closed and visible
            self._set_business_api_flow_projection_unavailable(str(exc))

    def _v2_analysis_projection_view_key(self, mode=None) -> str:
        value = str(getattr(mode or getattr(self, "_v2_view_mode", None), "value", "") or "")
        return value if value in {"cost_code", "fee_category", "metrics"} else ""

    def _v2_stop_business_api_analysis_projection(self) -> None:
        for worker in list(getattr(self, "_business_api_analysis_projection_workers", ()) or ()):
            if worker.isRunning():
                worker.cancel()
        guard = getattr(self, "_business_api_analysis_projection_guard", None)
        if guard is not None:
            guard.begin()
        self._business_api_analysis_projection_worker = None
        self._business_api_analysis_projection_state = "idle"
        self._business_api_analysis_projection_result = None
        self._business_api_analysis_projection_view_key = ""
        self._business_api_analysis_projection_read_only = True
        self._business_api_analysis_projection_error = ""

    def _v2_prepare_business_api_analysis_projection(self, mode) -> bool:
        """Enter one cloud analysis mode, or leave legacy local mode unchanged."""
        view_key = self._v2_analysis_projection_view_key(mode)
        if not view_key:
            self._v2_stop_business_api_analysis_projection()
            return False
        cloud_source = str(getattr(self, "excel_path", "") or "").startswith("business-api://")
        if not cloud_source:
            self._v2_stop_business_api_analysis_projection()
            return False
        db = getattr(self, "_costflow_db", None)
        if db is None:
            self._set_business_api_analysis_projection_unavailable(
                view_key,
                "Business API analysis projection has no database session",
            )
            return True
        try:
            from costflow.services.business_api_read_models import (
                business_api_read_models_enabled,
            )

            enabled = business_api_read_models_enabled(db)
        except Exception as exc:  # fail closed when authority mode cannot be determined
            self._set_business_api_analysis_projection_unavailable(view_key, str(exc))
            return True
        if not enabled:
            self._v2_stop_business_api_analysis_projection()
            return False
        if (
            self._business_api_analysis_projection_view_key == view_key
            and self._business_api_analysis_projection_state != "idle"
        ):
            return True
        try:
            self._start_business_api_analysis_projection_refresh(view_key)
        except Exception as exc:  # noqa: BLE001 - startup failure stays visible and fail-closed
            self._set_business_api_analysis_projection_unavailable(view_key, str(exc))
        return True

    def _start_business_api_analysis_projection_refresh(self, view_key: str) -> None:
        """Run the complete B5c-a loader in a generation-guarded QThread."""
        from costflow.services.business_api_read_models import (
            load_analysis_projection_for_desktop,
        )
        from costflow.workers.business_api_read_worker import (
            AnalysisProjectionReadWorker,
            ReadGenerationGuard,
        )

        previous = getattr(self, "_business_api_analysis_projection_worker", None)
        if previous is not None and previous.isRunning():
            previous.cancel()
        guard = getattr(self, "_business_api_analysis_projection_guard", None)
        if guard is None:
            guard = ReadGenerationGuard()
            self._business_api_analysis_projection_guard = guard
        generation = guard.begin()
        project_ids = ()
        if view_key == "metrics":
            project_ids = tuple(
                sorted(
                    {
                        str(project_id or "").strip()
                        for project_id in (getattr(self, "_v2_metrics_scope_pids", None) or ())
                        if str(project_id or "").strip()
                    }
                )
            )
        db = self._costflow_db
        cloud = getattr(self, "_costflow_cloud", None)
        self._business_api_analysis_projection_state = "loading"
        self._business_api_analysis_projection_result = None
        self._business_api_analysis_projection_view_key = view_key
        self._business_api_analysis_projection_read_only = True
        self._business_api_analysis_projection_error = ""
        worker = AnalysisProjectionReadWorker(
            generation=generation,
            guard=guard,
            load=lambda: load_analysis_projection_for_desktop(
                db,
                cloud,
                view_key=view_key,
                project_ids=project_ids,
                read_models_enabled=True,
            ),
            parent=self,
        )
        worker.loaded.connect(self._on_business_api_analysis_projection_loaded)
        worker.failed.connect(self._on_business_api_analysis_projection_failed)
        worker.finished.connect(
            lambda: self._release_business_api_analysis_projection_worker(worker)
        )
        workers = getattr(self, "_business_api_analysis_projection_workers", None)
        if workers is None:
            workers = []
            self._business_api_analysis_projection_workers = workers
        workers.append(worker)
        self._business_api_analysis_projection_worker = worker
        worker.start()

    def _release_business_api_analysis_projection_worker(self, worker) -> None:
        workers = getattr(self, "_business_api_analysis_projection_workers", None)
        if workers is not None and worker in workers:
            workers.remove(worker)
        if worker is not getattr(self, "_business_api_analysis_projection_worker", None):
            worker.deleteLater()

    def _on_business_api_analysis_projection_loaded(self, generation: int, result) -> None:
        guard = getattr(self, "_business_api_analysis_projection_guard", None)
        if guard is None or not guard.is_current(generation):
            return
        expected = self._v2_analysis_projection_view_key()
        if not expected or str(getattr(result, "view_key", "") or "") != expected:
            self._set_business_api_analysis_projection_unavailable(
                expected,
                "Business API analysis projection view changed before repaint",
            )
            self._v2_refresh_grid()
            return
        self._apply_business_api_analysis_projection_result(result)
        self._v2_refresh_grid()

    def _on_business_api_analysis_projection_failed(self, generation: int, error: object) -> None:
        guard = getattr(self, "_business_api_analysis_projection_guard", None)
        if guard is None or not guard.is_current(generation):
            return
        from costflow.services.business_api_client import BusinessApiAuthError

        if isinstance(error, BusinessApiAuthError):
            session_lost = getattr(self, "_v2_queue_business_api_session_lost", None)
            if callable(session_lost):
                session_lost(error)
                return
        view_key = self._v2_analysis_projection_view_key()
        if not view_key:
            return
        self._set_business_api_analysis_projection_unavailable(view_key, error)
        self._v2_refresh_grid()

    def _set_business_api_analysis_projection_unavailable(
        self,
        view_key: str,
        error: str,
    ) -> None:
        self._business_api_analysis_projection_state = "api_unavailable"
        self._business_api_analysis_projection_result = None
        self._business_api_analysis_projection_view_key = str(view_key or "")
        self._business_api_analysis_projection_read_only = True
        self._business_api_analysis_projection_error = str(
            error or "Business API analysis projection is unavailable"
        )

    def _apply_business_api_analysis_projection_result(self, result) -> None:
        source = str(getattr(result, "source", "") or "")
        if source == "api_unavailable" or source == "api_cache_stale" or bool(
            getattr(result, "stale", False)
        ):
            self._set_business_api_analysis_projection_unavailable(
                str(getattr(result, "view_key", "") or ""),
                str(getattr(result, "diagnostic", "") or ""),
            )
            return
        if source not in {"api_live", "api_cache"}:
            self._set_business_api_analysis_projection_unavailable(
                str(getattr(result, "view_key", "") or ""),
                "Business API analysis projection returned an invalid source",
            )
            return
        self._business_api_analysis_projection_result = result
        self._business_api_analysis_projection_state = source
        self._business_api_analysis_projection_view_key = str(result.view_key or "")
        self._business_api_analysis_projection_read_only = True
        self._business_api_analysis_projection_error = str(result.diagnostic or "")

    def _v2_after_master_data_changed(self) -> None:
        """主数据(标准项目/供应商)在视角里被增/删/改/导入后的统一收尾:
        标记 DB 脏 → (防抖)用新主数据重识别未识别行 → 刷新当前视图。与旧弹窗 refresh_after_save 同口径。"""
        db = getattr(self, "_costflow_db", None)
        if db is not None:
            try:
                from costflow.services.business_api_read_models import (
                    invalidate_read_model_caches_for_refresh_hint,
                )

                invalidate_read_model_caches_for_refresh_hint(
                    db,
                    "master_data_changed",
                    changed=True,
                )
            except Exception as e:
                print(f"_v2_after_master_data_changed read-model invalidate warning: {e}")
        if hasattr(self, "_v2_mark_db_dirty"):
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=False)
        # #8(owner 2026-06-18): 改了项目名后, 让左侧导航的项目名缓存失效→下次开侧栏读到新名称。
        self._nav_pid_names_cache = None
        # 主数据改动本身(新增/改名/删除)**即时**生效: 先轻量重建主数据索引(供应商/项目视图的行从这取),
        # 再刷新当前视图 → 新行 materialize / 改名即现(主数据视图行数少, build_rows 快 + C1 缓存)。
        self._v2_reload_master_indexes()
        if hasattr(self, "_v2_refresh_grid"):
            self._v2_refresh_grid()
        # C2(项目信息编辑卡, owner 2026-06-18): 但「用新主数据重识别**未识别的流程叶子**」是重活(扫全库 +
        # 重算筛选)。原来每次编辑都同步跑(WaitCursor 几秒)→ 逐次编辑都卡。改为**防抖**: 连续编辑只在停手
        # ~350ms 后跑一次重识别 + 再刷新。★编辑已即时落盘 + 上面已即时刷, 重识别延后绝不丢数据(同 #19 铁律)。
        self._v2_schedule_rerecognize()

    def _v2_schedule_rerecognize(self, delay_ms: int = 350) -> None:
        """防抖调度主数据改动后的重识别+刷新——连续编辑合并成一次, 杜绝逐字卡顿。"""
        try:
            from PyQt6.QtCore import QTimer
        except Exception:  # 无 Qt(极少) → 直接同步跑, 不丢功能
            self._v2_run_scheduled_rerecognize()
            return
        t = getattr(self, "_v2_rerecognize_timer", None)
        if t is None:
            t = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self._v2_run_scheduled_rerecognize)
            self._v2_rerecognize_timer = t
        t.start(int(delay_ms))

    def _v2_run_scheduled_rerecognize(self) -> None:
        """防抖到点: 跑一次重识别 + 刷新(测试无事件循环时可直接调本方法模拟到点)。"""
        try:
            self._v2_rerecognize_after_master_change()
        except Exception as e:  # noqa: BLE001 — 重识别失败不应中断
            print(f"scheduled rerecognize warning: {e}")
        if hasattr(self, "_v2_refresh_grid"):
            self._v2_refresh_grid()

    def _v2_scroll_to_add_row(self) -> None:
        """条8: 主数据表(供应商/科目释义/工人)末尾恒有空白「新增」行 → 滚动到底让其可见可编辑
        (替代弹窗式新增, 与合同台账同款 Excel 体验: 直接在表里逐格输入即新建)。"""
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is None:
            return
        try:
            grid.scrollToBottom()
        except Exception:
            pass

    def _v2_master_view_kind(self):
        """当前视角是否可编辑主数据表: 项目信息→'project', 供应商→'vendor', 否则 None。"""
        try:
            from costflow.views.grid_columns import ViewMode

            if self._v2_view_mode == ViewMode.PROJECT_INFO:
                return "project"
            if self._v2_view_mode == ViewMode.SUPPLIER:
                return "vendor"
            if self._v2_view_mode == ViewMode.COST_CODE_DICT:
                return "cost_code_dict"
            if self._v2_view_mode == ViewMode.CONTRACT_LEDGER:
                return "contract_ledger"
            if self._v2_view_mode == ViewMode.OFF_PROCESS_COST:
                return "off_process"
        except Exception:
            pass
        return None

    def _v2_master_add_row(self) -> None:
        """新增一行标准项目(弹窗输入编号+名称, 名称强唯一)。

        条8: 供应商/科目释义/工人 改为「直接在表里末尾空白行新增」(去弹窗) → 委派各自处理;
        项目信息仍走弹窗(其视图无内联空白行)。"""
        if not self._v2_guard_edit("新增行"):
            return
        kind = self._v2_master_view_kind()
        if kind == "cost_code_dict":
            self._v2_dict_add_row()
            return
        if kind == "contract_ledger":
            self._v2_ledger_add_contract()
            return
        if kind == "off_process":
            self._v2_scroll_to_add_row()  # 末尾空白行直接录入, 不弹窗
            return
        if kind == "project" and self._v2_business_api_add_project():
            return
        if kind == "vendor":
            self._v2_scroll_to_add_row()  # 条8: 末尾空白行直接编辑, 不弹窗
            return
        if kind == "project":
            drafts = getattr(self, "_v2_project_info_drafts", None)
            if drafts is None:
                self._v2_project_info_drafts = []
                drafts = self._v2_project_info_drafts
            drafts.append({})
            self._v2_refresh_grid()
            self._v2_scroll_to_add_row()
            return
        if kind != "project" or self._costflow_db is None:
            return
        from PyQt6.QtWidgets import QInputDialog, QMessageBox

        from costflow.db import MasterDataMirrorDAO
        from costflow.master_data_sync import LOCAL_ORG_ID
        from costflow.services.master_data_edit import name_conflict

        dao = MasterDataMirrorDAO(self._costflow_db)
        title = _ui_t("ui.controller.analysis.v2_master_add_row.title")
        rows = list(dao.list_projects(LOCAL_ORG_ID))
        existing_names = [str(r["project_name"] or "") for r in rows]
        project_number, ok = QInputDialog.getText(self, title, _ui_t("ui.controller.analysis.v2_master_add_row.prompt"))
        if not ok:
            return
        project_number = str(project_number or "").strip()
        if not project_number:
            QMessageBox.warning(self, title, _ui_t("master.project.add.id_required"))
            return
        new_name, ok = QInputDialog.getText(self, title, _ui_t("ui.controller.analysis.v2_master_add_row.prompt_2"))
        if not ok:
            return
        new_name = str(new_name or "").strip()
        if name_conflict(new_name, existing_names):
            QMessageBox.warning(self, title, _ui_t("ui.controller.analysis.v2_master_add_row.message_2").format(project_name=new_name))
            return
        try:
            new_id = dao.upsert_project(
                LOCAL_ORG_ID,
                "",
                new_name,
                "",
                project_number=project_number,
            )
        except Exception as e:
            QMessageBox.warning(self, title, _ui_error_message('ui.controller.analysis.v2_master_add_row.message_3', e, context='analysis._v2_master_add_row'))
            return
        self._v2_enqueue_sync(  # M4.1d
            "project_master", new_id, {"org_id": "local", "project_id": new_id}
        )
        self._v2_after_master_data_changed()

    def _v2_master_delete_selected(self) -> None:
        """删除当前选中的标准项目 / 标准供应商行(软删除); 「无法对应」/「空」行不可删。"""
        from costflow.services.i18n import t

        if not self._v2_guard_edit(
            t("master.delete.title"), on_allowed=self._v2_master_delete_selected,
        ):
            return
        kind = self._v2_master_view_kind()
        if kind == "cost_code_dict":
            self._v2_dict_delete_selected()
            return
        if kind == "contract_ledger":
            self._v2_ledger_delete_selected()
            return
        if kind == "off_process":
            self._v2_off_process_delete_selected()
            return
        if kind is None or self._costflow_db is None or self._v2_dyn_grid is None:
            return
        from PyQt6.QtWidgets import QMessageBox

        from costflow.db import MasterDataMirrorDAO
        from costflow.master_data_sync import LOCAL_ORG_ID

        model = self._v2_dyn_grid.grid_model()
        all_rows = model.rows() if model is not None else []
        sel = sorted({ix.row() for ix in self._v2_dyn_grid.selectionModel().selectedIndexes()})
        selected = [all_rows[i] for i in sel if 0 <= i < len(all_rows)]
        ids: list[str] = []
        for r in selected:
            if kind == "project":
                pid = str(r.raw_cells.get("project_id") or "")
                if pid:
                    ids.append(pid)
            elif r.raw_cells.get("is_master"):
                vid = str(r.raw_cells.get("vendor_id") or "")
                if vid:
                    ids.append(vid)
        ids = [i for i in dict.fromkeys(ids) if i]
        if not ids:
            QMessageBox.information(
                self,
                t("master.delete.title"),
                t("master.delete.select_required"),
            )
            return
        confirm_key = (
            "master.delete.confirm_project"
            if kind == "project"
            else "master.delete.confirm_vendor"
        )
        if (
            QMessageBox.question(
                self,
                t("master.delete.title"),
                t(confirm_key).format(count=len(ids)),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self._v2_business_api_delete_master_rows(kind, ids):
            return
        labels = {}
        proj_names = {}
        for r in selected:
            if kind == "project":
                pid = str(r.raw_cells.get("project_id") or "")
                nm = str(r.cells.get("project_info_project_name") or pid)
                labels[pid] = nm
                proj_names[pid] = nm
            else:
                vid = str(r.raw_cells.get("vendor_id") or "")
                labels[vid] = str(r.cells.get("supplier_name") or vid)
        dao = MasterDataMirrorDAO(self._costflow_db)
        try:
            for i in ids:
                if kind == "project":
                    dao.soft_delete_project(LOCAL_ORG_ID, i)
                    self._v2_enqueue_sync(  # M4.1d: tombstone
                        "project_master", i, {"org_id": "local", "project_id": i}
                    )
                    self._v2_log_master_change(
                        "delete",
                        "project",
                        i,
                        project_id=i,
                        project_name=proj_names.get(i, ""),
                        label=labels.get(i, i),
                    )
                else:
                    dao.soft_delete_vendor(LOCAL_ORG_ID, i)
                    self._v2_enqueue_sync(  # M4.1d: tombstone
                        "vendor_master", i, {"org_id": "local", "vendor_id": i}
                    )
                    self._v2_log_master_change("delete", "vendor", i, label=labels.get(i, i))
        except Exception as e:
            QMessageBox.warning(self, _ui_t("master.delete.title"), _ui_error_message('common.delete_failed', e, context='analysis._v2_master_delete_selected'))
            return
        self._v2_after_master_data_changed()

    def _v2_business_api_add_project(self) -> bool:
        """Use the typed API for the project-add QAction in cloud-authoritative mode."""
        if self._v2_cloud_authority_active():
            from costflow.services.i18n import t

            title = t("master.project.add.title")
            project_number, accepted = QInputDialog.getText(
                self,
                title,
                t("master.project.add.id_prompt"),
            )
            if not accepted:
                return True
            project_number = str(project_number or "").strip()
            if not project_number:
                QMessageBox.warning(self, title, t("master.project.add.id_required"))
                return True
            project_name, accepted = QInputDialog.getText(
                self,
                title,
                t("master.project.add.name_prompt"),
            )
            if not accepted:
                return True
            project_id = f"project-{uuid.uuid4().hex}"
            self._v2_submit_authoritative_action(
                operation="upsert",
                entity_type="project_master",
                entity_id=project_id,
                create=True,
                payload={
                    "project_id": project_id,
                    "project_number": project_number,
                    "field_key": "project_info_project_name",
                    "new_value": str(project_name or "").strip(),
                    "source_window": "project_info",
                },
            )
            return True
        try:
            from costflow.services.business_api_master_mutations import (
                BusinessApiProjectRepositoryAdapter,
            )
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            if not business_api_read_models_enabled(self._costflow_db):
                return False
            project_number, accepted = QInputDialog.getText(self, _ui_t('project.add.title'), _ui_t('project.add.project_id.prompt'))
            if not accepted:
                return True
            project_name, accepted = QInputDialog.getText(self, _ui_t('project.add.title'), _ui_t('project.add.project_name.prompt'))
            if not accepted:
                return True
            BusinessApiProjectRepositoryAdapter(
                self._costflow_db, getattr(self, "_costflow_cloud", None)
            ).create_project(project_number=project_number, project_name=project_name)
            self._v2_after_master_data_changed()
            return True
        except Exception as exc:
            diagnostic_id = uuid.uuid4().hex
            QMessageBox.warning(
                self,
                _ui_t('project.add.title'),
                _ui_error_message('project.create.failed.message', exc, context='analysis._v2_business_api_add_project', correlation_id=diagnostic_id, diagnostic_id=diagnostic_id),
            )
            self._v2_refresh_grid()
            return True

    def _v2_business_api_delete_master_rows(self, kind: str, ids: list[str]) -> bool:
        """Commit master deletes to cloud authority before any local side effect."""
        if self._v2_cloud_authority_active():
            entity_type = "project_master" if kind == "project" else "vendor_master"
            source_window = "project_info" if kind == "project" else "supplier"
            key = "project_id" if kind == "project" else "vendor_id"
            actions = []
            for entity_id in ids:
                row_id = self._v2_cloud_metadata_row_id(entity_id)
                metadata = (self.__dict__.get("_v2_cloud_row_metadata") or {}).get(
                    row_id,
                    {},
                )
                expected_revision = None
                if kind == "project":
                    descriptor = (metadata.get("field_mutations") or {}).get(
                        "project_info_project_name"
                    )
                    if isinstance(descriptor, dict):
                        expected_revision = descriptor.get("expected_revision")
                actions.append(
                    {
                        "operation": "delete",
                        "entity_type": entity_type,
                        "entity_id": entity_id,
                        "metadata_row_id": row_id,
                        "expected_revision": expected_revision,
                        "payload": {key: entity_id, "source_window": source_window},
                    }
                )
            self._v2_submit_authoritative_action_batch(actions)
            return True
        try:
            from costflow.services.business_api_master_mutations import (
                BusinessApiProjectRepositoryAdapter,
                BusinessApiVendorRepositoryAdapter,
            )
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            if not business_api_read_models_enabled(self._costflow_db):
                return False
            adapter = (
                BusinessApiProjectRepositoryAdapter(
                    self._costflow_db, getattr(self, "_costflow_cloud", None)
                )
                if kind == "project"
                else BusinessApiVendorRepositoryAdapter(
                    self._costflow_db, getattr(self, "_costflow_cloud", None)
                )
            )
            for entity_id in ids:
                if kind == "project":
                    adapter.delete_project(project_uid=entity_id)
                else:
                    adapter.delete_vendor(vendor_uid=entity_id)
            self._v2_after_master_data_changed()
            return True
        except Exception as exc:
            diagnostic_id = uuid.uuid4().hex
            QMessageBox.warning(
                self,
                _ui_t('master.delete_selected.title'),
                _ui_error_message('master.delete.failed.message', exc, context='analysis._v2_business_api_delete_master_rows', correlation_id=diagnostic_id, diagnostic_id=diagnostic_id),
            )
            self._v2_refresh_grid()
            return True

    def _v2_log_master_change(
        self,
        action: str,
        entity_type: str,
        entity_key: str,
        *,
        project_id: str = "",
        project_name: str = "",
        label: str = "",
        field_key: str = "",
        old_value: str = "",
        new_value: str = "",
    ) -> None:
        """条23: 往修改记录(ChangeLogDAO)记一笔主数据 增(insert)/删(delete)/改(modify)。
        主数据是软删, 恢复只需 entity_type+key; payload 仅存 ``label`` 供弹窗显示。失败不影响主流程。"""
        if self._costflow_db is None:
            return
        try:
            from costflow.db import ChangeLogDAO

            log = ChangeLogDAO(self._costflow_db)
            common = dict(
                entity_type=entity_type,
                entity_key=str(entity_key),
                project_id=project_id,
                project_name=project_name,
                created_by=self._v2_current_author(),
            )
            if action == "delete":
                log.log_delete(payload={"label": label}, **common)
            elif action == "insert":
                log.log_insert(payload={"label": label}, **common)
            elif action == "modify":
                log.log_modify(
                    field_key=field_key, old_value=old_value, new_value=new_value, **common
                )
        except Exception as e:  # noqa: BLE001 — 记录失败绝不阻断主操作
            print(f"_v2_log_master_change warning: {e}")

    def _v2_humanize_change_records(self, records):
        """审计重做(owner 2026-06-16): 把记录里的「内部 UUID」换成人看得懂的名字 —— ``created_by``
        若是用户 UUID → 取 ``cloud_profiles.display_name``; ``project_name`` 为空但有 ``project_id``
        → 补项目名。让「修改记录」不再显原始 UUID(owner 的主要抱怨)。永不抛错(失败原样显示)。"""
        db = getattr(self, "_costflow_db", None)
        if db is None or not records:
            return records
        uid_map: dict[str, str] = {}
        proj_map: dict[str, str] = {}
        try:
            for r in db.fetchall(
                "SELECT user_id, display_name FROM cloud_profiles WHERE display_name IS NOT NULL"
            ):
                name = str(r["display_name"] or "").strip()
                if name:
                    uid_map[str(r["user_id"])] = name
        except Exception as e:  # noqa: BLE001
            print(f"_v2_humanize_change_records profiles warning: {e}")
        try:
            from costflow.db import MasterDataMirrorDAO
            from costflow.master_data_sync import LOCAL_ORG_ID

            for r in MasterDataMirrorDAO(db).list_projects(LOCAL_ORG_ID):
                pid = str(r["project_id"])
                pname = str(r["project_name"] or "").strip()
                if pid and pname:
                    proj_map[pid] = pname
        except Exception as e:  # noqa: BLE001
            print(f"_v2_humanize_change_records projects warning: {e}")
        for rec in records:
            who = str(rec.get("created_by") or "")
            if who in uid_map:
                rec["created_by"] = uid_map[who]
            if not str(rec.get("project_name") or "").strip():
                pid = str(rec.get("project_id") or "")
                if pid in proj_map:
                    rec["project_name"] = proj_map[pid]
        return records

    def _v2_show_change_log(self, project_id=None) -> None:
        """条23: 打开「修改记录」对话框, 显示增/删/改 + 恢复被删行。

        ``project_id`` 非空 → 只看该项目(交易行右键入口); 否则全部(主数据工具条入口)。
        ★Bug2(owner 2026-06-24): 对话框现在带「项目↔全部」切换按钮, 传入 ``on_reload`` 回调让用户在
        弹窗内手动切换数据源; ``initial_project_id`` 记下入口默认的项目作用域(为空=以全局开)。
        """
        if self._v2_cloud_authority_active():
            self._v2_show_cloud_recoverable_changes(project_id=project_id)
            return
        if self._costflow_db is None:
            return
        try:
            from costflow.db import ChangeLogDAO
            from costflow.views.change_log_dialog import ChangeLogDialog

            dao = ChangeLogDAO(self._costflow_db)
            initial_pid = str(project_id or "")

            def _load(pid: str):
                if pid:
                    recs = dao.list_by_project(pid, limit=500)
                else:
                    recs = dao.list_global(limit=500)
                return self._v2_humanize_change_records(recs)

            # 入口默认作用域: 给项目 id → 显本项目; 否则显全局。
            records = _load(initial_pid)
            from costflow.services.i18n import t

            title = (
                t("dlg.change_log.title.project")
                if initial_pid
                else t("dlg.change_log.title")
            )
            # 给「切回当前项目」按钮一个可读项目名(如有)。
            initial_pname = ""
            if initial_pid:
                try:
                    res = (
                        self._v2_project_resolver().resolve_token(initial_pid)
                        if hasattr(self, "_v2_project_resolver")
                        else None
                    )
                    initial_pname = str(getattr(res, "project_name", "") or "") if res else ""
                except Exception:
                    initial_pname = ""
            dlg = ChangeLogDialog(
                records,
                title=title,
                on_restore=self._v2_restore_change,
                on_reload=_load,
                initial_project_id=initial_pid,
                initial_project_name=initial_pname,
                parent=self,
            )
            dlg.exec()
        except Exception as e:  # noqa: BLE001
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.warning(self, _ui_t("dlg.change_log.title"), _ui_error_message('common.open_failed', e, context='analysis._v2_show_change_log'))

    def _v2_show_cloud_recoverable_changes(self, project_id=None) -> None:
        """Show only server-authoritative deletes that the current user may restore."""

        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.i18n import t
        from costflow.views.change_log_dialog import ChangeLogDialog

        runtime = self._v2_cloud_runtime_instance()
        if runtime is None:
            QMessageBox.warning(
                self,
                t("dlg.change_log.cloud_title"),
                t("dlg.change_log.cloud_unavailable"),
            )
            return
        try:
            items = runtime.list_recoverable_mutations(limit=500)
        except Exception as error:  # noqa: BLE001 - visible authority failure
            diagnostics_id = str(getattr(error, "diagnostics_id", "") or "")
            QMessageBox.warning(
                self,
                t("dlg.change_log.cloud_title"),
                t("dlg.change_log.cloud_load_failed").format(
                    diagnostics=(diagnostics_id or t("common.not_available"))
                ),
            )
            return

        requested_project = str(project_id or "").strip()
        records = []
        recoverable_by_audit = {}
        for item in items:
            payload = dict(item.payload)
            item_project_ids = [
                str(value or "").strip()
                for value in (
                    payload.get("project_id"),
                    payload.get("project_uid"),
                )
                if str(value or "").strip()
            ]
            raw_project_ids = payload.get("project_ids")
            if isinstance(raw_project_ids, (list, tuple)):
                item_project_ids.extend(
                    str(value or "").strip()
                    for value in raw_project_ids
                    if str(value or "").strip()
                )
            if item.entity_type == "project_master" and item.entity_id:
                item_project_ids.append(str(item.entity_id))
            item_project_ids = list(dict.fromkeys(item_project_ids))
            if requested_project and requested_project not in item_project_ids:
                continue
            label = next(
                (
                    str(payload.get(key) or "").strip()
                    for key in (
                        "project_name",
                        "vendor_name",
                        "contract_name",
                        "worker_name",
                        "cost_item",
                        "code",
                    )
                    if str(payload.get(key) or "").strip()
                ),
                str(item.entity_id),
            )
            recoverable_by_audit[str(item.audit_id)] = item
            records.append(
                {
                    "id": str(item.audit_id),
                    "action": "delete",
                    "created_at": str(item.created_at),
                    "created_by": str(item.user_id),
                    "entity_type": str(item.entity_type),
                    "entity_key": str(item.entity_id),
                    "project_id": item_project_ids[0] if item_project_ids else "",
                    "payload": {**payload, "label": label},
                    "diagnostics_id": str(item.diagnostics_id),
                }
            )
        self._v2_cloud_recoverable_by_audit = recoverable_by_audit
        ChangeLogDialog(
            records,
            title=t("dlg.change_log.cloud_title"),
            on_restore=self._v2_restore_cloud_change,
            parent=self,
        ).exec()

    def _v2_restore_cloud_change(self, audit_id) -> None:
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.i18n import t

        item = (self.__dict__.get("_v2_cloud_recoverable_by_audit") or {}).get(
            str(audit_id)
        )
        if item is None:
            QMessageBox.warning(
                self,
                t("dlg.change_log.cloud_title"),
                t("dlg.change_log.restore_stale"),
            )
            return
        factory = self.__dict__.get("_v2_cloud_mutation_factory")
        if factory is None:
            from costflow.services.cloud_runtime import MutationCommand

            factory = MutationCommand
        operation_id = uuid.uuid4().hex
        kwargs = {
            "operation": "restore",
            "entity_type": str(item.entity_type),
            "entity_id": str(item.entity_id),
            "field_key": "",
            "expected_revision": str(item.expected_revision),
            "payload": dict(item.payload),
            "idempotency_key": operation_id,
            "client_mutation_id": operation_id,
        }
        self._v2_cloud_mutation_context = {
            "factory": factory,
            "kwargs": kwargs,
            "proposed_value": dict(item.payload),
        }
        self._v2_dispatch_authoritative_mutation(factory(**kwargs))

    def _v2_current_changelog_project_id(self):
        """★Bug2(owner 2026-06-24): 顶部项目筛选**单选 1 个项目**时返回该项目 id(=「当前项目」语义);
        0 选 / 全部 / 多选 → 返回 None(= 全局)。供「账户▾→修改记录…」智能入口判默认作用域。

        项目筛选 state 里 ``selected_names`` 是项目名集合, 用 ProjectResolver 解析回 project_id。
        失败一律退化到 None(全局), 永不抛错断送菜单。"""
        try:
            pf = getattr(self, "_v2_project_filter", None)
            if pf is None:
                return None
            state = pf.state()
            names = getattr(state, "selected_names", None) or set()
            if len(names) != 1:
                return None
            name = next(iter(names))
            resolver = (
                self._v2_project_resolver() if hasattr(self, "_v2_project_resolver") else None
            )
            if resolver is None:
                return None
            res = resolver.resolve_token(str(name))
            pid = str(getattr(res, "project_id", "") or "")
            return pid or None
        except Exception:
            return None

    def _v2_show_change_log_smart(self) -> None:
        """★Bug2(owner 2026-06-24): 账户▾→「修改记录…」智能入口。

        顶部项目筛选**单选**了 1 个项目 → 默认按该项目作用域打开; 否则 → 默认全局。
        对话框顶上有「项目↔全部」切换按钮, owner 可手切。
        """
        pid = self._v2_current_changelog_project_id()
        self._v2_show_change_log(project_id=pid)

    def _v2_show_admin_log(self) -> None:
        """审计重做 Step3: 打开「管理日志」—— 只显权限/角色/账号等**管理操作**(kind='admin'),
        与数据改动「修改记录」分离, 不糊普通用户的眼。仅管理员可见/可开(菜单已隐藏, 这里再兜底)。
        管理操作不是「可恢复的数据行」→ 不带恢复按钮(on_restore=None)。"""
        if self._costflow_db is None:
            return
        from PyQt6.QtWidgets import QMessageBox

        try:
            if hasattr(self, "_v2_is_admin_user") and not self._v2_is_admin_user():
                QMessageBox.information(self, _ui_t("ui.chrome.admin_log"), _ui_t("ui.chrome.only_administrators_can_view_the_admin_log"))
                return
            from costflow.db import ChangeLogDAO
            from costflow.views.change_log_dialog import ChangeLogDialog

            records = ChangeLogDAO(self._costflow_db).list_global(limit=500, kind="admin")
            records = self._v2_humanize_change_records(records)
            ChangeLogDialog(
                records,
                title=_ui_t("ui.chrome.admin_log"),
                on_restore=None,
                parent=self,
            ).exec()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("ui.chrome.admin_log"), _ui_error_message('common.open_failed', e, context='analysis._v2_show_admin_log'))

    def _v2_restore_change(self, audit_id: int) -> None:
        """条23: 恢复某条「删除」记录对应的行。主数据=翻 is_deleted=0(项目/供应商先复核名称唯一性,
        防覆盖当前不同数据—项目名唯一索引铁律); 恢复后 log_restore 留痕 + 刷新对应视角。"""
        if self._costflow_db is None:
            return
        from PyQt6.QtWidgets import QMessageBox

        from costflow.db import (
            ChangeLogDAO,
            ContractLedgerDAO,
            CostCodeDictDAO,
            MasterDataMirrorDAO,
        )
        from costflow.master_data_sync import LOCAL_ORG_ID

        log = ChangeLogDAO(self._costflow_db)
        rec = log.get(audit_id)
        if not rec or rec.get("action") != "delete":
            return
        et = str(rec.get("entity_type") or "")
        key = str(rec.get("entity_key") or "")
        # 唯一性护栏(项目/供应商名强唯一): 删除后若已新建同名活跃行, 拒绝恢复以免重名。
        if et in ("project", "vendor"):
            from costflow.services.master_data_edit import name_conflict

            mdao = MasterDataMirrorDAO(self._costflow_db)
            if et == "project":
                deleted = {
                    str(r["project_id"]): str(r["project_name"] or "")
                    for r in mdao.list_projects(LOCAL_ORG_ID, include_deleted=True)
                }
                actives = [str(r["project_name"] or "") for r in mdao.list_projects(LOCAL_ORG_ID)]
            else:
                deleted = {
                    str(r["vendor_id"]): str(r["vendor_name"] or "")
                    for r in mdao.list_vendors(LOCAL_ORG_ID, include_deleted=True)
                }
                actives = [str(r["vendor_name"] or "") for r in mdao.list_vendors(LOCAL_ORG_ID)]
            name = deleted.get(key, "")
            if name and name_conflict(name, actives):
                QMessageBox.warning(
                    self,
                    _ui_t("dlg.change_log.action.restore"),
                    _ui_t("ui.controller.analysis.v2_restore_change.message").format(name=name),
                )
                return
        try:
            if et == "project":
                MasterDataMirrorDAO(self._costflow_db).restore_project(LOCAL_ORG_ID, key)
                self._v2_enqueue_sync(  # M4.1d
                    "project_master", key, {"org_id": "local", "project_id": key}
                )
            elif et == "vendor":
                MasterDataMirrorDAO(self._costflow_db).restore_vendor(LOCAL_ORG_ID, key)
                self._v2_enqueue_sync(  # M4.1d
                    "vendor_master", key, {"org_id": "local", "vendor_id": key}
                )
            elif et == "cost_code":
                CostCodeDictDAO(self._costflow_db).restore(LOCAL_ORG_ID, key)
                self._v2_enqueue_sync(  # M4.1d
                    "cost_code_dict", key, {"org_id": "local", "code": key}
                )
            elif et == "contract":
                ContractLedgerDAO(self._costflow_db).restore_contract(LOCAL_ORG_ID, key)
                self._v2_enqueue_contract_sync(key)  # M4.1c: 恢复合同 → 同步头+明细
            elif et == "split_row":
                payload = rec.get("payload") or {}
                snap = payload.get("rows") or []
                eng = getattr(self, "_costflow_split_engine", None)
                if eng is None or not snap:
                    QMessageBox.information(
                        self, _ui_t("dlg.change_log.action.restore"), _ui_t("ui.controller.analysis.v2_restore_change.message_3")
                    )
                    return
                affected = eng.restore_rows(snap)  # is_user_modified=1 防重拆再删
                self._v2_persist_split_records(affected)
            else:
                QMessageBox.information(self, _ui_t("dlg.change_log.action.restore"), _ui_t("ui.chrome.this_type_does_not_support_one_click_restore_yet"))
                return
            log.log_restore(audit_id, restored_by=self._v2_current_author())
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("dlg.change_log.action.restore"), _ui_error_message('common.restore_failed', e, context='analysis._v2_restore_change'))
            return
        # 刷新: 科目释义影响识别→重建 index; 合同/工人/拆分行→联动重算; 项目/供应商→主数据刷新。
        if et == "cost_code":
            self._v2_reload_cost_code_index()
        elif et in ("contract", "split_row"):
            self._v2_recalc_and_refresh()
        else:
            self._v2_after_master_data_changed()
        QMessageBox.information(self, _ui_t("dlg.change_log.action.restore"), _ui_t("ui.chrome.restored"))

    def _v2_ledger_add_contract(self) -> None:
        """Add a contract through the active authority's supported workflow.

        Cloud authority requires one project scope plus a non-empty contract
        name. Local mode keeps the Excel-style blank draft row for later edits.
        """
        if self._costflow_db is None:
            return
        import json
        import uuid

        from costflow.db import ContractLedgerDAO

        # bug1(owner 2026-06-23): 在「某项目范围」下新增合同时, 把新合同**预挂到该项目**。否则空合同
        # 没有项目 → 被项目级过滤(navigation._nav_filter_master_rows)挡在该项目台账视图外(只在「全部
        # 合同台账」末尾才看得到), 用户在该项目里看不到也没法编辑。在哪个项目新增就属于哪个项目。
        pid = ""
        scope = getattr(self, "_nav_scope", None)
        if scope is not None and getattr(scope, "scope_type", "") == "project_id":
            try:
                keys = list(scope.keys())
            except Exception:
                keys = []
            if len(keys) == 1:  # 仅「单项目」范围才预挂(项目类型/经办人等多项目范围不擅自指定)
                pid = str(keys[0] or "").strip()
        cloud_authority = self._v2_cloud_authority_active()
        if cloud_authority and not pid:
            QMessageBox.warning(
                self,
                _ui_t("ui.controller.analysis.v2_ledger_add_contract.title"),
                _ui_t("ui.controller.analysis.v2_ledger_add_contract.message"),
            )
            return
        contract_name = ""
        if cloud_authority:
            contract_name, accepted = QInputDialog.getText(
                self, _ui_t("ui.controller.analysis.v2_ledger_add_contract.title_2"), _ui_t("ui.controller.analysis.v2_ledger_add_contract.prompt")
            )
            if not accepted:
                return
            contract_name = str(contract_name or "").strip()
            if not contract_name:
                QMessageBox.warning(self, _ui_t("ui.controller.analysis.v2_ledger_add_contract.title_3"), _ui_t("ui.controller.analysis.v2_ledger_add_contract.message_2"))
                return
        # 显式 uuid id: 每次新增都是独立新合同, 不以可编辑内容派生 identity。
        new_cid = uuid.uuid4().hex
        if cloud_authority:
            self._v2_submit_authoritative_action(
                operation="upsert",
                entity_type="contract_ledger",
                entity_id=new_cid,
                create=True,
                payload={
                    "id": new_cid,
                    "project_id": pid,
                    "contract_no": "",
                    "contract_name": contract_name,
                    "vendor_id": "",
                    "vendor_name": "",
                    "contract_amount": None,
                    "signed_date": "",
                    "remark": "",
                    "contract_kind": "",
                    "contracting_method": "",
                    "award_status": "",
                    "preview_url": "",
                    "download_url": "",
                    "raw_json": {"project_ids": [pid]} if pid else {},
                },
            )
            return
        ContractLedgerDAO(self._costflow_db).upsert_contract(
            "local",
            new_cid,
            contract_name="",
            project_id=pid,
            raw_json=json.dumps({"project_ids": [pid]}) if pid else None,
        )
        # 条 26: 记下刚新增的合同, 即便处于列筛选态也让它的行绕过筛选显示出来供编辑。
        self._v2_ledger_mark_just_added(new_cid)
        self._v2_enqueue_contract_sync(new_cid)  # M4.1c
        self._v2_recalc_and_refresh()  # R10 → 刷新台账, 末尾出现空白行供编辑
        # 滚动到末尾让新空行可见。
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is not None:
            try:
                grid.scrollToBottom()
            except Exception:
                pass

    def _v2_business_file_import_adapter(self):
        from costflow.services.business_api_source_imports import BusinessApiFileImportAdapter

        return BusinessApiFileImportAdapter(
            self._costflow_db, self._costflow_cloud,
            org_id=str(self.__dict__.get("_v2_cloud_org_id") or ""),
        )

    def _v2_upload_import_file_to_cloud(
        self,
        *,
        import_type: str,
        title: str,
        file_filter: str = "Excel/CSV (*.xlsx *.xls *.xlsm *.csv)",
        allow_multiple: bool = False,
    ) -> None:
        if self._costflow_db is None:
            return
        from PyQt6.QtWidgets import QFileDialog, QMessageBox

        from costflow.services.i18n import t

        if getattr(self, "_v2_business_import_batch_active", False):
            QMessageBox.information(
                self, title, t("import.batch.preview_active")
            )
            return

        native_json_allowed = (import_type == "contract_ledger" and self._v2_business_api_mode()
                               and self._v2_is_admin_user())
        if native_json_allowed:
            file_filter += ";;Feishu JSON (*.json)"
        if allow_multiple:
            paths, _ = QFileDialog.getOpenFileNames(self, title, self.script_dir(), file_filter)
        else:
            path, _ = QFileDialog.getOpenFileName(self, title, self.script_dir(), file_filter)
            paths = [path] if path else []
        paths = [str(path or "").strip() for path in paths if str(path or "").strip()]
        if not paths:
            return
        if (any(os.path.splitext(path)[1].casefold() == ".json" for path in paths)
                and (not native_json_allowed or not self._v2_is_admin_user())):
            QMessageBox.warning(self, title, t("import.preview.contract_json.admin_only"))
            return
        from costflow.app.controllers.refresh import format_source_import_failure
        try:
            adapter = self._v2_business_file_import_adapter()
        except Exception as exc:  # noqa: BLE001 - safe lifecycle diagnostics are user-visible
            QMessageBox.warning(self, title, format_source_import_failure(exc))
            return

        confirmed = 0
        cancelled = 0
        failed = 0
        imported = 0
        skipped = 0
        unchanged = 0
        refresh_needed = False
        close_cancelled = False
        self._v2_business_import_batch_active = True
        try:
            for file_path in paths:
                status, payload = self._v2_run_business_import_file_lifecycle(
                    adapter=adapter,
                    import_type=import_type,
                    file_path=file_path,
                    title=title,
                )
                if status == "close_cancelled":
                    close_cancelled = True
                    break
                if status == "confirmed":
                    confirmed += 1
                    response = payload if isinstance(payload, dict) else {}
                    imported += int(
                        response.get("rows_imported") or response.get("records_imported") or 0
                    )
                    skipped += int(response.get("rows_skipped") or 0)
                    if response.get("business_changed") is False:
                        unchanged += 1
                    else:
                        refresh_needed = True
                elif status == "recovery_deferred":
                    break
                elif status == "cancelled":
                    cancelled += 1
                else:
                    failed += 1
                    error = (
                        payload if isinstance(payload, Exception) else RuntimeError(str(payload))
                    )
                    QMessageBox.warning(
                        self,
                        title,
                        f"{os.path.basename(file_path)}\n" + format_source_import_failure(error),
                    )
        finally:
            self._v2_business_import_batch_active = False

        if close_cancelled:
            return
        if refresh_needed:
            try:
                self._v2_refresh_after_business_import(import_type)
            except Exception as exc:  # noqa: BLE001
                print(f"cloud import refresh warning: {exc}")
        summary = t("import.batch.summary").format(
            selected=len(paths), confirmed=confirmed, cancelled=cancelled,
            failed=failed, rows=imported, skipped=skipped,
        )
        if unchanged:
            summary += "\n" + t("import.batch.unchanged").format(count=unchanged)
        QMessageBox.information(self, title, summary)

    def _v2_wait_for_budget_project_catalog(self, *, timeout_ms: int = 30000) -> bool:
        """Read the verified directory before local selection; never upload here."""
        from PyQt6.QtCore import QEventLoop, QTimer

        from costflow.services.budget_import_selection import BudgetProjectCatalogUnavailable

        def ready():
            return bool(self.__dict__.get("_nav_cloud_project_catalog")
                        and self.__dict__.get("_nav_cloud_project_catalog_revision"))

        def binding():
            cloud = self.__dict__.get("_costflow_cloud")
            return (str(cloud.session_id() or "") if cloud is not None else "",
                    self.__dict__.get("_v2_cloud_org_id"),
                    self.__dict__.get("_v2_cloud_account_id"),
                    self.__dict__.get("_v2_cloud_transport_epoch"))

        if ready():
            return True
        initial = binding()
        request = getattr(self, "_v2_request_navigation_project_catalog", None)
        if not initial[0] or not initial[1] or not callable(request) or not request():
            raise BudgetProjectCatalogUnavailable(_ui_t("scope.project_catalog_unavailable.message"))
        if binding() != initial:
            raise BudgetProjectCatalogUnavailable(_ui_t("scope.project_catalog_unavailable.message"))
        if ready():
            return True
        worker = self.__dict__.get("_v2_navigation_catalog_worker")
        if worker is None:
            raise BudgetProjectCatalogUnavailable(_ui_t("scope.project_catalog_unavailable.message"))

        loop = QEventLoop(self)
        timer = QTimer(loop)
        timer.setSingleShot(True)
        progress = QProgressDialog(_ui_t("import.progress.project_catalog"),
                                   _ui_t("common.cancel"), 0, 0, self)
        progress.setObjectName("budget_project_catalog_progress")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        connected = []

        def finish(*_args):
            loop.quit()

        try:
            for name in ("loaded", "failed", "finished"):
                signal = getattr(worker, name, None)
                if signal is not None:
                    signal.connect(finish)
                    connected.append(signal)
            timer.timeout.connect(loop.quit)
            progress.canceled.connect(loop.quit)
            timer.start(max(1, int(timeout_ms)))
            progress.show()
            if not ready():
                if not worker.isRunning():
                    QTimer.singleShot(0, loop.quit)
                loop.exec()
            cancelled = progress.wasCanceled()
        finally:
            timer.stop()
            for signal in connected:
                try:
                    signal.disconnect(finish)
                except (RuntimeError, TypeError):
                    pass
            progress.close()
            progress.deleteLater()
        if cancelled:
            return False
        if binding() != initial or not ready():
            raise BudgetProjectCatalogUnavailable(_ui_t("scope.project_catalog_unavailable.message"))
        return True

    def _v2_choose_budget_import(self, file_path):
        from costflow.services.budget_import_selection import BudgetProjectCatalogUnavailable
        from costflow.views.budget_import_selection_dialog import BudgetWorkbookBatchDialog

        if not (self.__dict__.get("_nav_cloud_project_catalog")
                and self.__dict__.get("_nav_cloud_project_catalog_revision")):
            if not self._v2_wait_for_budget_project_catalog():
                return None
        catalog = dict(getattr(self, "_nav_cloud_project_catalog", {}) or {})
        revision = str(getattr(self, "_nav_cloud_project_catalog_revision", "") or "")
        session = str(self._costflow_cloud.session_id() or "")
        org = str(getattr(self, "_v2_cloud_org_id", "") or "")
        if not catalog or not revision or not session or not org:
            raise BudgetProjectCatalogUnavailable(_ui_t("scope.project_catalog_unavailable.message"))
        projects = [dict(item, project_id=str(pid)) for pid, item in catalog.items()
                    if pid and isinstance(item, dict) and item.get("project_name")]
        projects.sort(key=lambda row: str(row["project_name"]).casefold())
        dialog = BudgetWorkbookBatchDialog(
            file_path, projects, self, cached=getattr(self, "_v2_budget_import_catalog", None))
        try:
            accepted = dialog.exec() == dialog.DialogCode.Accepted
            if dialog.catalog is not None:
                self._v2_budget_import_catalog = dialog.catalog
            if not accepted:
                return None
            def current():
                return (str(getattr(self, "_nav_cloud_project_catalog_revision", "") or "") == revision
                        and str(self._costflow_cloud.session_id() or "") == session
                        and str(getattr(self, "_v2_cloud_org_id", "") or "") == org)
            return dialog.selection(), dialog.preview_text(), current, dialog.expected_groups()
        finally:
            dialog.deleteLater()

    def _v2_run_business_import_file_lifecycle(
        self,
        *,
        adapter,
        import_type: str,
        file_path: str,
        title: str,
        review_lifecycle=None,
        preview_detail: str = "",
        review_current=None,
        budget_choice=None,
        budget_expected=None,
    ) -> tuple[str, object]:
        from PyQt6.QtCore import QEventLoop

        from costflow.services.i18n import t

        column_mapping = budget_choice
        if import_type == "vendor_master":
            from costflow.views.supplier_import_dialog import SupplierImportDialog

            mapping_dialog = SupplierImportDialog(file_path, self)
            if mapping_dialog.exec() != mapping_dialog.DialogCode.Accepted:
                return "cancelled", None
            column_mapping = mapping_dialog.selection()

        if import_type == "project_budget" and budget_choice is None:
            try:
                choice = self._v2_choose_budget_import(file_path)
            except Exception as exc:
                return "failed", exc
            if choice is None:
                return "cancelled", None
            groups, preview_detail, budget_current, expected_groups = choice
            prior_review = review_current
            def current():
                return budget_current() and (not callable(prior_review) or prior_review())
            combined = {"rows_imported": 0, "rows_skipped": 0, "business_changed": False}
            for index, (mapping, expected) in enumerate(zip(groups, expected_groups, strict=True)):
                status, payload = self._v2_run_business_import_file_lifecycle(
                    adapter=adapter, import_type=import_type, file_path=file_path,
                    title=f"{title} ({index + 1}/{len(groups)})", review_current=current,
                    budget_choice=mapping, budget_expected=expected,
                )
                if status != "confirmed":
                    if index:
                        # Earlier groups are committed; refresh them and never
                        # describe a partial import as a complete rollback.
                        try:
                            self._v2_refresh_after_business_import(import_type)
                        except Exception:
                            pass
                    if status == "close_cancelled":
                        return status, payload
                    from costflow.services.budget_import_selection import BudgetImportBatchFailed

                    return "failed", BudgetImportBatchFailed(
                        payload or status, completed_groups=index, total_groups=len(groups))
                response = payload if isinstance(payload, dict) else {}
                combined["rows_imported"] += int(response.get("rows_imported") or response.get("records_imported") or 0)
                combined["rows_skipped"] += int(response.get("rows_skipped") or 0)
                combined["business_changed"] |= response.get("business_changed") is not False
            return "confirmed", combined

        def build_lifecycle():
            if import_type == "project_budget" and callable(review_current) and not review_current():
                raise RuntimeError(_ui_t("scope.project_catalog_unavailable.message"))
            if review_lifecycle is not None:
                return review_lifecycle()
            return adapter.begin_import(
                import_type=import_type,
                file_path=file_path,
                source_detail=os.path.basename(file_path),
                **({"column_mapping": column_mapping} if column_mapping is not None else {}),
            )

        from costflow.workers.business_api_source_import_worker import (
            BusinessApiSourceImportWorker,
        )

        loop = QEventLoop(self)
        worker = BusinessApiSourceImportWorker(build_lifecycle, parent=self)
        self._v2_business_import_loop = loop
        self._v2_business_import_worker = worker
        self._v2_business_import_preview_label = f"{title}: {os.path.basename(file_path)}"
        self._v2_business_import_preview_detail = preview_detail
        self._v2_business_import_review_current = review_current
        self._v2_budget_expected_preview = budget_expected
        self._v2_budget_preview_error = None
        self._v2_business_import_result = (
            "failed",
            RuntimeError("business import worker finished without a terminal result"),
        )
        self._v2_business_import_terminal = False
        progress = QProgressDialog(
            t("import.progress.uploading").format(file=os.path.basename(file_path)),
            t("common.cancel"),
            0,
            0,
            self,
        )
        progress.setObjectName("costflow_business_import_progress")
        progress.setWindowTitle(t("import.title"))
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        self._v2_business_import_progress_dialog = progress
        progress.canceled.connect(
            lambda active_worker=worker: self._v2_cancel_business_import(active_worker)
        )
        worker.progress.connect(
            lambda sent, total, active_worker=worker: self._v2_on_business_import_progress(
                active_worker,
                sent,
                total,
            )
        )
        worker.preview_ready.connect(
            lambda preview, active_worker=worker: self._v2_on_business_import_preview(
                active_worker, preview
            )
        )
        worker.confirmed.connect(
            lambda response, active_worker=worker: self._v2_on_business_import_confirmed(
                active_worker, response
            )
        )
        worker.cancelled.connect(
            lambda response, active_worker=worker: self._v2_on_business_import_cancelled(
                active_worker, response
            )
        )
        worker.failed.connect(
            lambda error, active_worker=worker: self._v2_on_business_import_failed(
                active_worker, error
            )
        )
        worker.finished.connect(
            lambda active_worker=worker: self._v2_on_business_import_worker_finished(active_worker)
        )
        try:
            progress.show()
            worker.start()
            loop.exec()
            worker.wait()
            if self._v2_budget_preview_error is not None:
                return "failed", self._v2_budget_preview_error
            return self._v2_business_import_result
        finally:
            self._v2_close_business_import_progress()
            self._v2_business_import_loop = None
            self._v2_business_import_preview_detail = ""
            self._v2_business_import_review_current = None
            self._v2_budget_expected_preview = None
            self._v2_budget_preview_error = None
            self._v2_business_import_worker = None
            worker.deleteLater()

    def _v2_on_business_import_progress(self, worker, sent: int, total: int) -> None:
        if worker is not getattr(self, "_v2_business_import_worker", None):
            return
        dialog = getattr(self, "_v2_business_import_progress_dialog", None)
        if dialog is None:
            return
        from costflow.services.i18n import t

        sent = max(0, int(sent))
        total = max(0, int(total))
        if total and sent < total:
            dialog.setRange(0, total)
            dialog.setValue(min(sent, total))
            return
        dialog.setRange(0, 0)
        dialog.setLabelText(t("import.progress.server_preview"))

    def _v2_cancel_business_import(self, worker) -> None:
        if worker is not getattr(self, "_v2_business_import_worker", None):
            return
        from costflow.services.i18n import t

        dialog = getattr(self, "_v2_business_import_progress_dialog", None)
        if dialog is not None:
            dialog.setRange(0, 0)
            dialog.setLabelText(t("import.progress.cancelling"))
        request_user_cancel = getattr(worker, "request_user_cancel", None)
        if callable(request_user_cancel):
            request_user_cancel()
        else:
            worker.cancel()

    def _v2_close_business_import_progress(self) -> None:
        dialog = getattr(self, "_v2_business_import_progress_dialog", None)
        self._v2_business_import_progress_dialog = None
        if dialog is None:
            return
        dialog.blockSignals(True)
        dialog.close()
        dialog.deleteLater()

    def _v2_on_business_import_preview(self, worker, preview: dict) -> None:
        from costflow.app.controllers.refresh import format_source_import_preview
        from costflow.services.i18n import t

        if worker is not getattr(self, "_v2_business_import_worker", None):
            return
        if bool(getattr(worker, "close_cancel_requested", False)):
            return
        expected = getattr(self, "_v2_budget_expected_preview", None)
        if expected is not None and preview.get("status") != "recovery_confirmation_required":
            from costflow.services.budget_import_selection import budget_preview_matches_selection
            review = getattr(self, "_v2_business_import_review_current", None)
            if (callable(review) and not review()) or not budget_preview_matches_selection(preview, expected):
                self._v2_budget_preview_error = RuntimeError(
                    "budget_batch_preview_mismatch: server preview differs from confirmed workbook selection; not imported")
                worker.cancel_preview()
            else:
                worker.confirm_preview()
            return
        self._v2_close_business_import_progress()
        try:
            detail = str(getattr(self, "_v2_business_import_preview_detail", "") or "")
            prompt = format_source_import_preview(str(getattr(self, '_v2_business_import_preview_label', '') or _ui_t('import.preview.cloud_import')), preview)
            if detail:
                from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
                decision = SourceImportPreviewDialog.question(
                    self, t("import.preview.confirm.title"), detail + "\n\n" + prompt)
            else:
                decision = QMessageBox.question(
                    self, t("import.preview.confirm.title"), prompt,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
        except Exception:  # pragma: no cover - UI failure defaults to server cancel
            decision = QMessageBox.StandardButton.Cancel
        review_current = getattr(self, "_v2_business_import_review_current", None)
        if callable(review_current) and not review_current():
            worker.cancel_preview()
        elif decision == QMessageBox.StandardButton.Yes:
            worker.confirm_preview()
        else:
            worker.cancel_preview()

    def _v2_on_business_import_confirmed(self, worker, response: dict) -> None:
        if worker is not getattr(self, "_v2_business_import_worker", None):
            return
        if bool(getattr(worker, "close_cancel_requested", False)):
            return
        self._v2_close_business_import_progress()
        self._v2_business_import_terminal = True
        self._v2_business_import_result = ("confirmed", response)
        self._v2_quit_business_import_loop()

    def _v2_on_business_import_cancelled(self, worker, response: dict) -> None:
        if worker is not getattr(self, "_v2_business_import_worker", None):
            return
        if bool(getattr(worker, "close_cancel_requested", False)):
            return
        self._v2_close_business_import_progress()
        self._v2_business_import_terminal = True
        deferred = response.get("status") == "recovery_deferred"
        self._v2_business_import_result = ("recovery_deferred" if deferred else "cancelled", response)
        if deferred:
            from costflow.app.controllers.refresh import recovery_deferred_message
            QMessageBox.information(self, *recovery_deferred_message())
        self._v2_quit_business_import_loop()

    def _v2_on_business_import_failed(self, worker, error: Exception) -> None:
        if worker is not getattr(self, "_v2_business_import_worker", None):
            return
        if bool(getattr(worker, "close_cancel_requested", False)):
            return
        self._v2_close_business_import_progress()
        self._v2_business_import_terminal = True
        self._v2_business_import_result = ("failed", error)
        self._v2_quit_business_import_loop()

    def _v2_on_business_import_worker_finished(self, worker) -> None:
        if worker is not getattr(self, "_v2_business_import_worker", None):
            return
        self._v2_close_business_import_progress()
        if not getattr(self, "_v2_business_import_terminal", False):
            if bool(getattr(worker, "close_cancel_requested", False)):
                self._v2_business_import_terminal = True
                self._v2_business_import_result = ("close_cancelled", None)
                self._v2_quit_business_import_loop()
                return
            failure = getattr(worker, "failure", None)
            if failure is not None:
                self._v2_on_business_import_failed(worker, failure)
            else:
                self._v2_quit_business_import_loop()

    def _v2_quit_business_import_loop(self) -> None:
        loop = getattr(self, "_v2_business_import_loop", None)
        if loop is not None and loop.isRunning():
            loop.quit()

    def _v2_refresh_after_business_import(self, import_type: str) -> None:
        if self._v2_cloud_authority_active():
            if import_type in {"project_budget", "project_master", "project_area"}:
                self._v2_request_navigation_project_catalog(force=True)
            self._v2_request_authoritative_view()
            return
        if import_type in {"project_master", "vendor_master", "project_area"}:
            self._v2_after_master_data_changed()
        if import_type == "cost_code_dict" and hasattr(self, "_v2_reload_cost_code_index"):
            self._v2_reload_cost_code_index()
        if import_type in {
            "contract_ledger",
            "off_process_cost",
            "project_budget",
        }:
            self._v2_recalc_and_refresh()
        elif hasattr(self, "_v2_refresh_all_views"):
            self._v2_refresh_all_views()

    def _v2_run_guarded_cloud_file_import(
        self,
        action: str,
        guard_title: str,
        **upload_options,
    ) -> None:
        def continue_import() -> None:
            self._v2_upload_import_file_to_cloud(**upload_options)

        guard = self._v2_guard_import
        try:
            inspect.signature(guard).bind(action, guard_title, continue_import)
        except TypeError:
            allowed = guard(action, guard_title)
        else:
            allowed = guard(action, guard_title, continue_import)
        if allowed:
            continue_import()

    def _v2_import_contract_ledger(self) -> None:
        from costflow.services.i18n import t
        from costflow.services.permission_contract import ACTION_IMPORT_CONTRACT_LEDGER

        self._v2_run_guarded_cloud_file_import(
            ACTION_IMPORT_CONTRACT_LEDGER,
            "contract ledger import",
            import_type="contract_ledger",
            title=t("import.type.contract_ledger"),
            file_filter="Excel/CSV/JSON (*.xlsx *.xls *.xlsm *.csv *.json)",
        )

    def _v2_import_project_areas(self) -> None:
        from costflow.services.i18n import t
        from costflow.services.permission_contract import ACTION_IMPORT_PROJECT_AREA

        self._v2_run_guarded_cloud_file_import(
            ACTION_IMPORT_PROJECT_AREA,
            "project area import",
            import_type="project_area",
            title=t("import.type.project_area"),
        )


    def _v2_import_off_process_cost(self) -> None:
        from costflow.services.i18n import t
        from costflow.services.permission_contract import ACTION_IMPORT_OFF_PROCESS_COST

        self._v2_run_guarded_cloud_file_import(
            ACTION_IMPORT_OFF_PROCESS_COST,
            "off-process cost import",
            import_type="off_process_cost",
            title=t("import.type.off_process_cost"),
        )

    def _v2_open_project_directory_review(self) -> None:
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.i18n import t
        from costflow.services.permission_contract import ACTION_IMPORT_PROJECT_MASTER

        def start():
            if getattr(self, "_v2_business_import_batch_active", False):
                QMessageBox.information(self, t("project_review.title"), t("import.batch.preview_active"))
                return
            try:
                adapter = self._v2_business_file_import_adapter()
                client = adapter.project_directory_review_client()
            except Exception as error:
                from costflow.app.controllers.refresh import format_source_import_failure
                QMessageBox.warning(self, t("project_review.title"), format_source_import_failure(error))
                return
            self._v2_business_import_batch_active = True
            context = {}

            def failed(result):
                self._v2_business_import_batch_active = False
                if not getattr(self, "_v2_close_requested", False):
                    QMessageBox.warning(self, t("project_review.title"),
                                        self._v2_project_mapping_failure_text(result))

            def loaded(result):
                guard, generation = context["guard"], context["generation"]
                def current():
                    return guard.is_current(generation) and not getattr(self, "_v2_close_requested", False)
                try:
                    if current():
                        self._v2_choose_project_directory_reviews(adapter, client, result, current)
                except Exception as error:
                    from costflow.app.controllers.refresh import format_source_import_failure
                    if current():
                        QMessageBox.warning(self, t("project_review.title"), format_source_import_failure(error))
                finally:
                    self._v2_business_import_batch_active = False

            started = self._v2_start_project_mapping_mutation(
                lambda: (client.read_project_directory_reviews(), client.read_projects()),
                pending_message=t("project_review.loading"), completed=loaded, failed=failed, aborted=failed)
            if started:
                context["guard"] = self._v2_project_mapping_mutation_guard
                context["generation"] = self._v2_project_mapping_mutation_context["generation"]
            else:
                self._v2_business_import_batch_active = False

        guard = self._v2_guard_import
        try:
            inspect.signature(guard).bind(ACTION_IMPORT_PROJECT_MASTER, "project directory review", start)
        except TypeError:
            allowed = guard(ACTION_IMPORT_PROJECT_MASTER, "project directory review")
        else:
            allowed = guard(ACTION_IMPORT_PROJECT_MASTER, "project directory review", start)
        if allowed:
            start()

    def _v2_choose_project_directory_reviews(self, adapter, client, result, current) -> None:
        from PyQt6.QtWidgets import QDialog, QMessageBox

        from costflow.app.controllers.refresh import format_source_import_failure
        from costflow.services.i18n import t
        from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog

        status, catalog = result
        pending = status.get("pending_review")
        projects = catalog.get("payload")
        if not isinstance(pending, list) or not isinstance(projects, list):
            raise ValueError("invalid project review catalogue")
        for row in projects:
            if (not isinstance(row, dict) or not row.get("project_uid")
                    or not isinstance(row.get("project_name"), str)
                    or type(row.get("master_revision")) is not int):
                raise ValueError("incomplete project review catalogue")
        origins = {str(item.get("origin_run_id") or "") for item in pending
                   if isinstance(item, dict) and item.get("actionable") is True}
        if len(origins) > 1 or "" in origins:
            raise ValueError("project review source changed; reopen to refresh pending entries")
        if not pending:
            QMessageBox.information(self, t("project_review.title"), t("project_review.empty"))
            return
        dialog = SourceImportPreviewDialog.project_reviews(self, pending, projects)
        self.__dict__.setdefault("_v2_project_mapping_dialogs", []).append(dialog)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted or not current():
                return
            selected = dialog.review_selection()
        finally:
            self._v2_project_mapping_dialogs = [d for d in self.__dict__.get(
                "_v2_project_mapping_dialogs", []) if d is not dialog]
            dialog.deleteLater()
        groups = {}
        for origin, entry, item in selected:
            groups.setdefault(origin, []).append((entry, item))
        for origin, chosen in groups.items():
            if not current():
                return
            entries = [entry for entry, _ in chosen]
            detail = "\n\n".join(
                t("project_review.standard") + "\n" + str(item.get("standard_name") or "") +
                "\n" + t("project_review.previous") + "\n" + str(item.get("previous_name") or "") +
                "\n" + t("project_review.decision") + "\n" +
                (t("project_review.new") if entry.get("new") else next(
                    (str(p["project_number"] or "") + " | " + p["project_name"]
                     for p in projects if p["project_uid"] == entry["adoption"]["entity_id"]), ""))
                for entry, item in chosen)
            state, response = self._v2_run_business_import_file_lifecycle(
                adapter=None, import_type="project_master", file_path="", title=t("project_review.title"),
                review_lifecycle=lambda origin=origin, entries=entries: adapter.begin_project_directory_review(
                    client=client, origin_run_id=origin, entries=entries),
                preview_detail=detail, review_current=current)
            if state == "close_cancelled" or not current():
                return
            if state == "failed":
                QMessageBox.warning(self, t("project_review.title"), format_source_import_failure(response))
                return
            if state != "confirmed":
                return
            # Read the original view; do not invoke the old master-change re-identification hook.
            self._v2_request_authoritative_view()
        if current():
            QMessageBox.information(self, t("project_review.title"), t("project_review.saved"))

    def _v2_master_import_excel(self) -> None:
        from PyQt6.QtWidgets import QMessageBox

        kind = self._v2_master_view_kind()
        if kind == "cost_code_dict":
            self._v2_import_scope_file()
            return
        if kind == "contract_ledger":
            self._v2_import_contract_ledger()
            return
        if kind == "off_process":
            self._v2_import_off_process_cost()
            return
        if kind == "project":
            from costflow.services.i18n import t
            from costflow.services.permission_contract import ACTION_IMPORT_PROJECT_MASTER

            choice = QMessageBox(self)
            choice.setObjectName("project_info_import_choice_dialog")
            choice.setWindowTitle(t("dlg.project_info.import.title"))
            choice.setText(t("dlg.project_info.import.prompt"))
            project_button = choice.addButton(
                t("dlg.project_info.import.project"), QMessageBox.ButtonRole.AcceptRole
            )
            project_button.setObjectName("project_info_import_project")
            project_button.setProperty("costflow_action_id", "project_info.import.project")
            area_button = choice.addButton(
                t("dlg.project_info.import.area"), QMessageBox.ButtonRole.ActionRole
            )
            area_button.setObjectName("project_info_import_area")
            area_button.setProperty("costflow_action_id", "project_info.import.area")
            review_button = choice.addButton(t("project_review.title"), QMessageBox.ButtonRole.ActionRole)
            review_button.setObjectName("project_info_import_api_review")
            review_button.setProperty("costflow_action_id", "project_info.import.api_review")
            choice.addButton(t("common.cancel"), QMessageBox.ButtonRole.RejectRole)
            choice.exec()
            clicked = choice.clickedButton()
            if clicked is review_button:
                self._v2_open_project_directory_review()
            elif clicked is area_button:
                self._v2_import_project_areas()
            elif clicked is project_button:
                self._v2_run_guarded_cloud_file_import(
                    ACTION_IMPORT_PROJECT_MASTER,
                    "project master import",
                    import_type="project_master",
                    title=t("import.type.project_master"),
                )
            return
        if kind == "vendor":
            from costflow.services.i18n import t
            from costflow.services.permission_contract import ACTION_IMPORT_VENDOR_MASTER

            self._v2_run_guarded_cloud_file_import(
                ACTION_IMPORT_VENDOR_MASTER,
                "vendor master import",
                import_type="vendor_master",
                title=t("import.type.vendor_master"),
                file_filter="Excel (*.xlsx *.xlsm)",
            )
            return
        QMessageBox.information(self, _ui_t('common.import'), _ui_t('import.cloud.unsupported_view.message'))

    def _v2_import_scope_file(self) -> None:
        from costflow.services.i18n import t
        from costflow.services.permission_contract import ACTION_IMPORT_COST_CODE_DICT

        self._v2_run_guarded_cloud_file_import(
            ACTION_IMPORT_COST_CODE_DICT,
            "cost-code dictionary import",
            import_type="cost_code_dict",
            title=t("import.type.cost_code_dict"),
        )

    def _v2_import_project_budget(self) -> None:
        """Import budget workbooks through the authoritative version mutation seam."""
        from costflow.services.i18n import t
        from costflow.services.permission_contract import ACTION_IMPORT_BUDGET

        if self._v2_cloud_authority_active():
            self._v2_run_guarded_cloud_file_import(
                ACTION_IMPORT_BUDGET,
                "project budget import",
                import_type="project_budget",
                title=t("import.type.project_budget"),
                allow_multiple=True,
            )
            return
        if not self._v2_guard_import(ACTION_IMPORT_BUDGET, "project budget import"):
            return
        if self._costflow_db is None:
            return
        import uuid

        from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox

        from costflow.db import MasterDataMirrorDAO, ProjectBudgetVersionDAO
        from costflow.services.business_api_master_mutations import (
            BusinessApiProjectBudgetVersionMutationAdapter,
        )
        from costflow.services.business_api_read_models import business_api_read_models_enabled
        from costflow.services.project_budget_workbook import (
            build_version_payload,
            scan_budget_files,
        )
        from costflow.views.budget_workbook import BudgetProjectMatchDialog

        paths, _ = QFileDialog.getOpenFileNames(
            self,
            _ui_t("ui.controller.analysis.v2_import_project_budget.title"),
            self.script_dir(),
            "Excel/CSV (*.xlsx *.xls *.xlsm *.csv)",
        )
        if not paths:
            return
        resolver = self._v2_project_resolver() if hasattr(self, "_v2_project_resolver") else None
        try:
            scans = scan_budget_files(self._costflow_db, paths, resolver)
        except Exception as exc:  # noqa: BLE001 - visible import failure
            QMessageBox.warning(self, _ui_t("dlg.permission_customize.import_budget"), _ui_error_message('ui.controller.analysis.v2_import_project_budget.message_3', exc, context='analysis._v2_import_project_budget'))
            return
        if not scans:
            QMessageBox.information(self, _ui_t("dlg.permission_customize.import_budget"), _ui_t("ui.chrome.no_sheets_found_in_selected_files"))
            return
        projects = [
            (str(row["project_id"]), str(row["project_name"] or ""))
            for row in MasterDataMirrorDAO(self._costflow_db).list_projects("local")
        ]
        dialog = BudgetProjectMatchDialog(scans, projects, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selections = dialog.selections()
        if not selections:
            QMessageBox.information(self, _ui_t("dlg.permission_customize.import_budget"), _ui_t("ui.controller.analysis.v2_import_project_budget.message_2"))
            return
        api_adapter = None
        if business_api_read_models_enabled(self._costflow_db):
            api_adapter = BusinessApiProjectBudgetVersionMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            )
        local_dao = ProjectBudgetVersionDAO(self._costflow_db)
        user = self._v2_current_user_name() if hasattr(self, "_v2_current_user_name") else "local"
        imported = 0
        for scan, project_id, project_name in selections:
            try:
                payload = build_version_payload(
                    scan,
                    project_id,
                    project_name,
                    self._costflow_cost_codes,
                    imported_by=user,
                )
                payload["version_id"] = str(uuid.uuid4())
                payload["tab_alias"] = project_name or project_id
                if api_adapter is not None:
                    api_adapter.import_version(project_uid=project_id, version=payload)
                else:
                    local_dao.add_version("local", project_id, payload)
                imported += 1
                self._v2_log_bulk_import(
                    entity_type="budget",
                    row_count=1,
                    file_name=os.path.basename(str(scan.get("path") or paths[0])),
                    view_label="项目预算导入",
                    label=f"项目预算导入·{imported} 个项目",
                )
            except Exception as exc:  # noqa: BLE001 - one sheet must not write locally on failure
                QMessageBox.warning(self, _ui_t("dlg.permission_customize.import_budget"), _ui_error_message('ui.controller.analysis.v2_import_project_budget.message_4', exc, context='analysis._v2_import_project_budget'))
        if not imported:
            return
        from costflow.views.grid_columns import ViewMode

        self._v2_on_view_mode_changed(ViewMode.PROJECT_BUDGET)
        workbook = getattr(self, "_v2_budget_workbook", None)
        if workbook is not None:
            workbook.reload()
        QMessageBox.information(self, _ui_t("dlg.permission_customize.import_budget"), _ui_t("ui.controller.analysis.v2_import_project_budget.message").format(count=imported))

    def _v2_ledger_delete_selected(self) -> None:
        """删除当前选中的合同(含其全部 Cost Code 明细, 软删)。"""
        if self._costflow_db is None or self._v2_dyn_grid is None:
            return
        from PyQt6.QtWidgets import QMessageBox

        from costflow.db import ContractLedgerDAO

        model = self._v2_dyn_grid.grid_model()
        all_rows = model.rows() if model is not None else []
        sel = sorted({ix.row() for ix in self._v2_dyn_grid.selectionModel().selectedIndexes()})
        cloud_mode = self._v2_cloud_authority_active()
        headers_by_id = {}
        for row in all_rows:
            raw = row.raw_cells or {}
            if str(raw.get("row_kind") or "") == "line":
                continue
            header_id = str(raw.get("id") or raw.get("row_key") or "").strip()
            if header_id:
                headers_by_id[header_id] = row
        cids: list[str] = []
        clabels: dict[str, str] = {}
        cprojs: dict[str, str] = {}
        crow_ids: dict[str, str] = {}
        for i in sel:
            if 0 <= i < len(all_rows):
                r = all_rows[i]
                raw = r.raw_cells or {}
                cid = str(
                    raw.get("contract_id")
                    if str(raw.get("row_kind") or "") == "line"
                    else raw.get("id") or raw.get("contract_id") or raw.get("row_key") or ""
                ).strip()
                if cid:
                    header = headers_by_id.get(cid)
                    if cloud_mode and header is None:
                        QMessageBox.warning(self, _ui_t("master.delete.title"), _ui_t("status.cloud.selected_row_version_missing"))
                        return
                    cids.append(cid)
                    crow_ids[cid] = str(header.row_id if header is not None else r.row_id)
                    source = header if header is not None else r
                    clabels[cid] = str(
                        source.cells.get("contract_name") or source.raw_cells.get("contract_name") or cid
                    )
                    cprojs[cid] = str(source.raw_cells.get("project_id") or "")
        cids = [c for c in dict.fromkeys(cids) if c]
        if not cids:
            QMessageBox.information(self, _ui_t("master.delete.title"), _ui_t("ui.chrome.please_select_the_contract_row_to_delete_first"))
            return
        if (
            QMessageBox.question(self, _ui_t("master.delete.title"), _ui_t("ui.controller.analysis.v2_ledger_delete_selected.message").format(count=len(cids)))
            != QMessageBox.StandardButton.Yes
        ):
            return
        if cloud_mode:
            actions = []
            for cid in cids:
                row_id = crow_ids[cid]
                current = self._v2_cloud_row_payload(row_id)
                actions.append(
                    {
                        "operation": "delete",
                        "entity_type": "contract_ledger",
                        "entity_id": cid,
                        "metadata_row_id": row_id,
                        "payload": {
                            "id": cid,
                            "project_id": str(current.get("project_id") or ""),
                            "contract_no": str(current.get("contract_no") or ""),
                            "contract_name": str(current.get("contract_name") or ""),
                            "vendor_id": str(current.get("vendor_id") or ""),
                            "vendor_name": str(current.get("vendor_name") or ""),
                            "contract_amount": current.get("contract_amount"),
                            "signed_date": str(current.get("signed_date") or ""),
                            "remark": str(current.get("remark") or ""),
                            "contract_kind": str(current.get("contract_kind") or ""),
                            "contracting_method": str(
                                current.get("contracting_method") or ""
                            ),
                            "award_status": str(current.get("award_status") or ""),
                            "preview_url": str(current.get("preview_url") or ""),
                            "download_url": str(current.get("download_url") or ""),
                            "raw_json": current.get("raw_json"),
                        },
                    }
                )
            if not self._v2_submit_authoritative_action_batch(actions):
                QMessageBox.warning(self, _ui_t("master.delete.title"), _ui_t("status.cloud.business_actions_rejected"))
            return
        dao = ContractLedgerDAO(self._costflow_db)
        try:
            for c in cids:
                dao.soft_delete_contract("local", c)
                self._v2_enqueue_contract_sync(c)  # M4.1c: 删合同 → 推 tombstone(头+明细)
                self._v2_log_master_change(  # 条23
                    "delete", "contract", c, project_id=cprojs.get(c, ""), label=clabels.get(c, c)
                )
        except Exception as e:
            QMessageBox.warning(self, _ui_t("master.delete.title"), _ui_error_message('common.delete_failed', e, context='analysis._v2_ledger_delete_selected'))
            return
        self._v2_recalc_and_refresh()  # R10



    def _v2_off_process_delete_selected(self) -> None:
        """删除当前选中的无流程成本行(软删)。删除后该行的动态成本贡献自动从各视角消失
        (合成行每次刷新从 DAO 重建, soft_delete 后 list() 不再含它 → 不再注入)。"""
        if self._costflow_db is None or self._v2_dyn_grid is None:
            return
        from PyQt6.QtWidgets import QMessageBox

        from costflow.db import OffProcessCostDAO

        model = self._v2_dyn_grid.grid_model()
        all_rows = model.rows() if model is not None else []
        sel = sorted({ix.row() for ix in self._v2_dyn_grid.selectionModel().selectedIndexes()})
        oids: list[str] = []
        olabels: dict[str, str] = {}
        oprojects: dict[str, str] = {}
        orow_ids: dict[str, str] = {}
        for i in sel:
            if 0 <= i < len(all_rows):
                r = all_rows[i]
                oid = str(r.raw_cells.get("off_process_id") or "")
                if oid:
                    oids.append(oid)
                    orow_ids[oid] = str(r.row_id)
                    olabels[oid] = str(
                        r.cells.get("op_cost_item") or r.cells.get("op_payee") or oid
                    )
                    oprojects[oid] = str(r.cells.get("op_project") or "")
        oids = [o for o in dict.fromkeys(oids) if o]
        if not oids:
            QMessageBox.information(self, _ui_t("master.delete.title"), _ui_t("ui.chrome.please_select_the_off_process_cost_row_to_delete_first"))
            return
        if (
            QMessageBox.question(self, _ui_t("master.delete.title"), _ui_t("ui.controller.analysis.v2_off_process_delete_selected.message").format(count=len(oids)))
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self._v2_cloud_authority_active():
            self._v2_submit_authoritative_action_batch(
                [
                    {
                        "operation": "delete",
                        "entity_type": "off_process_cost",
                        "entity_id": oid,
                        "metadata_row_id": orow_ids[oid],
                        "payload": {
                            "row_id": oid,
                            "project_id": oprojects.get(oid, ""),
                            "source_window": "off_process_cost",
                        },
                    }
                    for oid in oids
                ]
            )
            return
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            try:
                from costflow.services.business_api_master_mutations import (
                    BusinessApiOffProcessCostMutationAdapter,
                )

                adapter = BusinessApiOffProcessCostMutationAdapter(
                    self._costflow_db,
                    getattr(self, "_costflow_cloud", None),
                )
                for o in oids:
                    adapter.soft_delete_row(row_id=o, source_window="off_process_cost")
            except Exception as e:
                QMessageBox.warning(self, _ui_t('view.off_process_cost'), _ui_error_message('off_process.delete.failed.message', e, context='analysis._v2_off_process_delete_selected'))
                return
            self._v2_recalc_and_refresh()
            return
        dao = OffProcessCostDAO(self._costflow_db)
        try:
            for o in oids:
                dao.soft_delete("local", o)
                self._v2_enqueue_sync("off_process_cost", o, {"org_id": "local", "id": o})
                self._v2_log_master_change(
                    "delete",
                    "off_process_cost",
                    o,
                    project_id=oprojects.get(o, ""),
                    label=olabels.get(o, o),
                )
        except Exception as e:
            QMessageBox.warning(self, _ui_t("master.delete.title"), _ui_error_message('common.delete_failed', e, context='analysis._v2_off_process_delete_selected'))
            return
        self._v2_recalc_and_refresh()

    def _v2_pull_latest_before_import(self) -> None:
        """硬化 A3: 导入前尽力把本地镜像刷到最新云端(只在已配置+已登录时; 失败/离线静默跳过)。

        这样导入前预览是拿「最新云端」做对比, 不会因本地落后而漏报「会覆盖别人的修改」。"""
        if self._v2_cloud_authority_active():
            return
        try:
            cloud = getattr(self, "_costflow_cloud", None)
            if cloud is None or not getattr(cloud, "is_configured", False):
                return
            if not getattr(cloud, "is_logged_in", False):
                return
            from PyQt6.QtCore import Qt as _Qt
            from PyQt6.QtGui import QGuiApplication

            from costflow.services.sync_engine import SyncEngine

            QGuiApplication.setOverrideCursor(_Qt.CursorShape.WaitCursor)
            try:
                SyncEngine(cloud, self._costflow_db).pull()
            finally:
                QGuiApplication.restoreOverrideCursor()
        except Exception as e:  # noqa: BLE001 — 刷新失败不该拦住导入
            print(f"pre-import pull warning: {e}")

    def _v2_confirm_master_overwrite(self, preview, mode: str) -> bool:
        """硬化 A3: 导入会「覆盖已有数据」时弹确认; 没有覆盖(纯新增/无变化)则直接放行不打扰。

        返回 True=继续导入, False=用户取消。"""
        from PyQt6.QtWidgets import QMessageBox

        if getattr(preview, "overwrites", 0) <= 0:
            return True  # 只新增 / 没改动 → 无覆盖风险, 不打扰
        changed_count = preview.projects_changed + preview.vendors_changed
        deleted_count = preview.projects_deleted + preview.vendors_deleted
        lines = [
            _ui_t("master_import.overwrite.summary").format(changed_count=changed_count)
            + (
                " "
                + _ui_t("master_import.overwrite.deleted").format(
                    deleted_count=deleted_count
                )
                if mode == "replace"
                else ""
            ),
            _ui_t("master_import.overwrite.risk"),
        ]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(_ui_t("ui.chrome.import_confirmation"))
        box.setText("\n".join(lines))
        # 抽样清单(旧值 → 新值)放「详细信息」, 不挤主窗。
        samples = getattr(preview, "changed_samples", ()) or ()
        if samples:
            kind_keys = {
                "project": "master_import.entity.project",
                "vendor": "master_import.entity.vendor",
            }
            detail = "\n".join(
                _ui_t("master_import.overwrite.detail").format(
                    kind=_ui_t(kind_keys.get(str(kind), "master_import.entity.unknown")),
                    identity=sid,
                    old=old,
                    new=new,
                )
                for (kind, sid, old, new) in samples
            )
            if preview.projects_changed + preview.vendors_changed > len(samples):
                detail += "\n" + _ui_t("master_import.overwrite.truncated")
            box.setDetailedText(detail)
        go = box.addButton(_ui_t('common.continue_import'), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(_ui_t('common.cancel'), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is go


    def _v2_selected_records(self):
        """当前主网格选中行对应的 Record 列表(去重, 仅有效 record_id)。"""
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is None:
            return []
        model = grid.grid_model()
        rows = model.rows() if model is not None else []
        try:
            sel = sorted({ix.row() for ix in grid.selectionModel().selectedIndexes()})
        except Exception:
            sel = []
        out, seen = [], set()
        for i in sel:
            if 0 <= i < len(rows):
                rid = getattr(rows[i], "record_id", -1)
                if rid is not None and rid >= 0 and rid not in seen:
                    seen.add(rid)
                    rec = self._record_by_id(rid)
                    if rec is not None:
                        out.append(rec)
        return out

    def _v2_gateway_token_provider(self):
        """返回 ()->token 回调: 取**当前登录主客户端**的 Supabase access_token(给 AI 网关鉴权;
        未登录/离线/异常 → None → 网关 is_available()=False → vision_eye 自动退回本地)。

        ★修(2026-06-17, owner 明明登录了云视觉却恒走本地): 旧实现新建一个一次性 CloudClient + 调
        ``restore_user_from_settings()`` —— 但它**只恢复 user_id/email/username、不建立 live session**,
        于是 ``_access_token()`` 恒空 → 网关令牌恒 None → 即便已登录, 云视觉也永远拿不到 token、退回
        本地。改为**复用 app 已登录的 ``_costflow_cloud``**(在线心跳/同步都用它, 确有 live token)。"""

        def _get():
            try:
                cloud = getattr(self, "_costflow_cloud", None)
                if cloud is None:
                    return None
                tok = cloud._access_token() or ""
                if tok:
                    return tok
                # ★离线「记住密码」会话: 心跳靠 session_id 仍显示「在线」, 但**没有实时 JWT** →
                #   _access_token() 空 → 网关认证失败 → 云视觉用不了(owner 明明在线却恒走本地的真因)。
                #   用记住的密码静默在线登录一次, 建立 live session 拿到令牌(同 change_password 的手法)。
                try:
                    pw = cloud.remembered_password()
                except Exception:  # noqa: BLE001
                    pw = None
                email = getattr(cloud, "_user_email", "") or ""
                if pw and email and cloud.login(email, pw):
                    return cloud._access_token() or None
                return None
            except Exception:  # noqa: BLE001 — 取 token 失败按未登录处理(退回本地)
                return None

        return _get

    def _v2_attachment_path_for(self, rec, di=None):
        """找这条流程已下载的附件路径(供 AI 分析读取)。

        owner 报「明明下载了却说没下载」根因: 网格右键「下载此行附件」走 legacy 下载器(DownloadWorker),
        它把文件存进 ``build_task_dir(save_dir, 下载器同款 legacy dict)`` 文件夹, **但不写 downloads_index
        表**; 而本地核对原来只查那张表 → 永远说没下载。这里加兜底: 索引查不到就**用下载器同款 legacy dict
        + save_mode** 复算出同一个文件夹去扫(早先 bug 是直接拿 v2 Record 算, process_id 取不到→文件夹名
        对不上→永远扫不到), 找不到再宽松扫 save_dir 下名字含本行单号的子文件夹; 命中即回填索引自愈。
        查不到一律返回 None(与原行为一致, 不引入回归)。"""
        import os

        rid = getattr(rec, "record_id", None)
        # ① 下载索引(ACTION_DOWNLOAD 适配器路径会写这张表)。
        if di is not None and rid is not None:
            try:
                p = di.first_existing_path(rid)
                if p:
                    return p
            except Exception:  # noqa: BLE001
                pass
        # ② 兜底: 扫真实下载文件夹(legacy 下载器存这里但不写索引)。
        base = getattr(self, "save_dir", "") or ""
        if not base or not os.path.isdir(base):
            return None

        def _first_file(folder):
            try:
                if folder and os.path.isdir(folder):
                    for n in sorted(os.listdir(folder)):
                        fp = os.path.join(folder, n)
                        if os.path.isfile(fp):
                            return fp
            except OSError:
                pass
            return None

        found = None
        try:
            from costflow.text_utils import build_task_dir

            # ★关键: 用下载器**同款** legacy dict 复算文件夹(下载就是用它存的, 同样输入→同一文件夹)。
            legacy = self._record_to_legacy_dict(rec)
            try:
                legacy["save_mode"] = self.cmb_save_mode.currentData()
            except Exception:  # noqa: BLE001 — 无该控件就让 build_task_dir 走默认(命名子文件夹)
                pass
            found = _first_file(build_task_dir(base, legacy))
            # 宽松兜底: save_mode/命名有出入时, 扫 base 下名字含本行单号的子文件夹。
            if not found:
                token = str(legacy.get("process_id") or legacy.get("request_no") or "").strip()
                if token:
                    for n in sorted(os.listdir(base)):
                        sub = os.path.join(base, n)
                        if os.path.isdir(sub) and token in n:
                            found = _first_file(sub)
                            if found:
                                break
        except Exception as e:  # noqa: BLE001 — 扫描失败按"没下载"处理, 不阻断
            print(f"attachment folder scan warning rid={rid}: {e}")
        if found and di is not None and rid is not None:
            try:
                di.mark_downloaded(rid, "", found)  # 自愈: 回填索引, 下次直接命中
            except Exception:  # noqa: BLE001
                pass
        return found

    def _v2_gateway_code_matcher(self):
        """AI 按「科目释义」配码的 chat_fn(owner 2026-06-18): 把全本 277 码字典交云端 AI 逐行对号。

        复用建议同款网关 /ai/chat 通路; 未登录 / 网关不可用 / 断网 → None → worker 退回本地 TF-IDF/
        嵌入匹配。返回的码由 ``ai_cost_match`` 逐一核验"必在科目释义字典里"(防幻觉假码), 金额仍代码算。
        """
        try:
            from costflow.services.cloud_ai import build_gateway_client
            from costflow.services.doc_intelligence.ai_cost_match import make_gateway_chat_fn

            client = build_gateway_client(self._costflow_db, self._v2_gateway_token_provider())
            return make_gateway_chat_fn(client)
        except Exception:  # noqa: BLE001
            return None

    def _v2_project_picklist(self):
        """[(name, name)] 项目清单(name = owner 唯一索引), 给弹窗项目选择器。"""
        idx = getattr(self, "_costflow_projects", None)
        out, seen = [], set()
        for p in getattr(idx, "all", []) or []:
            name = str(getattr(p, "name", "") or "").strip()
            if name and name not in seen:
                seen.add(name)
                out.append((name, name))
        return out

    def _v2_cost_code_picklist(self):
        """[(code, 英文名)] 成本科目清单, 给弹窗 Cost Code 选择器(只认科目释义字典)。"""
        idx = getattr(self, "_costflow_cost_codes", None)
        out = []
        for e in getattr(idx, "ordered", []) or []:
            code = str(getattr(e, "code", "") or "").strip()
            if code:
                desc = str(getattr(e, "description", "") or getattr(e, "desc_zh", "") or "").strip()
                out.append((code, desc))
        return out

    def _v2_apply_split_edit(self, rid, rows) -> None:
        """采纳写回(owner 2026-06-16): 把整笔流程的拆分**替换**为弹窗里编辑好的(一行=一项目+一科目)。

        ★Σ拆分=流程总额已在弹窗保证(对不上点不了应用)。应用前**弹确认列出将删除的现有拆分行**
        (手动改过的额外提醒)。多项目=多 branch 一并替换。复用 rebuild_record_structure(=auto_split
        同构路径)+ _v2_replace_record_rows 持久化 + _v2_log_adjustment 记账(紫色/可撤销)。
        """
        from PyQt6.QtWidgets import QMessageBox

        rows = [r for r in (rows or []) if r and r[2]]  # 有 Cost Code 的行
        if not rows:
            QMessageBox.information(
                self, _ui_t("ui.chrome.local_reconciliation"), _ui_t("ui.chrome.no_splits_to_write_back_please_fill_in_project_cost_code_amount_in_split_edit")
            )
            return
        eng = getattr(self, "_costflow_split_engine", None)
        if eng is None or not hasattr(eng, "rebuild_record_structure"):
            return
        existing = []
        try:
            existing = list(eng._record_leaf_rows(int(rid)))
        except Exception:  # noqa: BLE001
            existing = []
        lines = [
            f"　{str(getattr(lf, 'project_name', '') or '?')}　"
            f"{str(getattr(lf, 'cost_code', '') or '?')}　"
            f"${float(getattr(lf, 'split_amount', 0) or 0):,.2f}"
            for lf in existing
        ]
        user_edited = any(getattr(lf, "is_user_modified", False) for lf in existing)
        body = _ui_t("split.replace.confirmation").format(
            new_count=len(rows),
            existing_count=len(existing),
            existing_lines="\n".join(lines) if lines else _ui_t("split.replace.none"),
            manual_warning=(
                _ui_t("split.replace.manual_warning") if user_edited else ""
            ),
        )
        if (
            QMessageBox.question(
                self,
                _ui_t("ui.chrome.apply_splits_replace_existing"),
                body,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        groups: dict = {}
        for _pid, pname, code, amount in rows:
            groups.setdefault(str(pname or ""), []).append(
                (str(code), round(float(amount), 2), "AI核对拆分", [])
            )
        branches = [{"name": pn, "pick": pn, "codes": cs} for pn, cs in groups.items()]
        try:
            eng.rebuild_record_structure(int(rid), branches)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("ui.chrome.local_reconciliation"), _ui_error_message('ui.controller.analysis.v2_apply_split_edit.message_3', e, context='analysis._v2_apply_split_edit'))
            return
        self._v2_replace_record_rows([int(rid)])
        self._v2_log_adjustment(
            record_id=int(rid),
            row_id=f"{rid}-L1",
            column_key="ai_reconcile_split",
            original_value="",
            old_value=f"{len(existing)}行",
            new_value=f"{len(rows)}行",
            action="ai_reconcile_split",
        )
        # 审计(owner 2026-06-16): 替换拆分=删旧→换新 → 进统一「修改记录」可读一笔(删了哪几行/换成哪几行/
        # 谁/手动改过标⚠), 取代上面那条糊成单元格的 "ai_reconcile_split"(已从单元格审计账排除)。
        self._v2_log_split_replace(int(rid), existing, rows)
        self._v2_refresh_grid()
        QMessageBox.information(
            self, _ui_t("ui.chrome.local_reconciliation"), _ui_t("ui.controller.analysis.v2_apply_split_edit.message").format(count=len(rows))
        )

    # =====================================================================
    # AI 分析此流程造价(单条·owner 大改造III P4, 2026-06-25)
    # =====================================================================

    def _v2_ai_cost_vision_fn(self, client):
        """视觉适配器: ``analyze_one`` 要 ``(image_bytes, prompt) -> reply_text``(给 ``parse_stage1``
        当 JSON 文本解析); 但 ``GatewayClient.vision`` 返回 **dict** ``{"result": {...AI出的JSON...}}``。

        故适配 = 取 ``result`` 子对象转回 JSON 文本。client 不可用 → 返回 "" → ``analyze_one`` 段一
        解析空 → 走 error 分支(优雅降级, 不抛)。
        """
        import json

        if client is None:
            return None

        from costflow.services.cloud_ai import (
            GatewayAuthError,
            GatewayQuotaError,
            GatewayUnavailable,
        )

        def _vision(image_bytes, prompt):
            try:
                resp = client.vision(image_bytes, prompt or "")
                result = (resp or {}).get("result")
                if result is None:
                    # 有的供应商把 JSON 直接放在 reply / content; 退而取之。
                    result = (resp or {}).get("reply") or (resp or {}).get("content")
                if isinstance(result, (dict, list)):
                    return json.dumps(result, ensure_ascii=False)
                return str(result or "")
            except (GatewayQuotaError, GatewayAuthError, GatewayUnavailable):
                # owner 报障(2026-06-26): 这些**网关真因**(额度用尽/未登录/网关不可用)原来被吞成空回复,
                # 用户只看到「未读出费用」泛泛提示, 且批量 429 停机制(靠 _wrap_quota 捕 Quota)失效。
                # 改为**原样抛出** → analyze_one 捕获带 error 返回(真因可见) + 批量 _wrap_quota 能触发 429 停。
                raise
            except Exception as e:  # noqa: BLE001 — 其它意外(解析/IO)仍按空回复降级
                print(f"_v2_ai_cost_vision_fn warning: {e}")
                return ""

        return _vision

    def _v2_ai_cost_analysis_single(self, record_id) -> None:
        """右键「AI 分析此流程造价」入口(单条; 科目/流程视角)。

        流程(对齐计划 §3.1): 取 record → 查附件是否下载 → 未下载弹窗[立即下载并分析](复用
        ``_v2_download_single_row``, 下载完自动续) → 已下载则 ``read_attachment_payload`` → 后台
        ``analyze_one`` 两段式 → 主线程弹确认窗。云模式提交 typed AI result / server apply
        job；legacy 模式保留本地 ``apply_ai_cost_split`` / pending DAO。
        """
        from costflow.db import DownloadsIndexDAO
        from costflow.services.ai_cost_log import log_ai

        rid = int(record_id)
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        rec = (
            self._v2_ai_cost_authoritative_record(rid)
            if cloud_active
            else (self._record_by_id(rid) if hasattr(self, "_record_by_id") else None)
        )
        if rec is None:
            if cloud_active:
                log_ai(
                    "authoritative_record_not_found",
                    record_id=rid,
                    view_mode=str(getattr(self, "_v2_view_mode", "")),
                )
                QMessageBox.information(
                    self,
                    _ui_t("ai.cost_analysis.title"),
                    _ui_t("ui.controller.analysis.v2_ai_cost_analysis_single.message_3"),
                )
                return
            # owner 真机报障(2026-06-26): 实库取证证此 record_id **确实可加载**，且科目/流程视角
            # 0 条 record_id 落在 _costflow_records 之外、
            # 0 条无流程成本行 —— 故内存里取不到必是**运行态偶发**(不是数据/逻辑问题, 静态复现不出)。
            # ① 记诊断日志(rid/记录数/rid是否在集合/视角), 一次真机复现即定位真因(替代瞎猜)。
            recs = getattr(self, "_costflow_records", None) or []
            try:
                in_set = any(int(getattr(r, "record_id", -1)) == rid for r in recs)
            except Exception:  # noqa: BLE001
                in_set = None
            log_ai(
                "record_not_found",
                record_id=rid,
                n_records=len(recs),
                rid_in_records=in_set,
                view_mode=str(getattr(self, "_v2_view_mode", "")),
            )
            # ② 兜底自愈: 不信任单一内存缓存, 直接回**数据库(真理来源)**重取该条记录, 让功能不死在这里。
            rec = self._v2_ai_cost_reload_record_from_db(rid)
            if rec is None:
                QMessageBox.information(self, _ui_t("ai.cost_analysis.title"), _ui_t("ui.chrome.record_not_found"))
                return
            log_ai("record_recovered_from_db", record_id=rid)
        db = getattr(self, "_costflow_db", None)
        if db is None:
            QMessageBox.warning(self, _ui_t("ai.cost_analysis.title"), _ui_t("ai.cost_analysis.database_unavailable"))
            return
        di = DownloadsIndexDAO(db)
        path = self._v2_attachment_path_for(rec, di)
        if not path:
            # 未下载 → 弹窗引导先下载, 下载完自动续分析(复用现有下载器与回调链, 不重造)。
            reply = QMessageBox.question(
                self,
                _ui_t("ai.cost_analysis.title"),
                _ui_t("ui.controller.analysis.v2_ai_cost_analysis_single.message_2"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            self._v2_ai_cost_download_then_analyze(rid)
            return
        self._v2_ai_cost_run_analysis(rid, rec, path)

    def _v2_ai_cost_authoritative_record(self, record_id):
        """Return one flow from the currently verified grid, never legacy business state."""
        from costflow.services.cloud_ai_result_authority import AuthoritativeAIFlowRecord

        rid = int(record_id)
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        if model is None:
            return None
        for row in model.rows():
            if int(getattr(row, "record_id", -1)) != rid:
                continue
            values = dict(getattr(row, "raw_cells", None) or {})
            values.setdefault("row_id", str(getattr(row, "row_id", "") or ""))
            values.setdefault("level", int(getattr(row, "level", 0) or 0))
            return AuthoritativeAIFlowRecord(record_id=rid, values=values)
        return None

    @staticmethod
    def _v2_ai_cost_record_id(rec) -> int:
        value = getattr(rec, "record_id", None)
        if value is None and hasattr(rec, "get"):
            value = rec.get("record_id", 0)
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    def _v2_ai_cost_reload_record_from_db(self, rid):
        """Recover a record cache miss from the current cloud source snapshot."""
        try:
            recs = list(getattr(self, "_costflow_records", None) or [])
            for rec in recs:
                if int(getattr(rec, "record_id", -1)) == int(rid):
                    return rec
        except Exception as e:  # noqa: BLE001
            from costflow.services.ai_cost_log import log_ai

            log_ai(
                "record_snapshot_lookup_error",
                record_id=int(rid),
                error=f"{type(e).__name__}: {e}",
            )
        return None

    def _v2_ai_cost_download_then_analyze(self, record_id) -> None:
        """触发单行下载, 并登记「下载完成后自动续分析」一次性钩子(复用现有 ``finished_signal``)。

        ``on_download_finished`` 是所有下载共用的回调; 这里不改它, 而是连到本次 ``self.worker`` 的
        ``finished_signal`` 一次性槽——下载结束后重新走 ``_v2_ai_cost_analysis_single`` (此时附件已回填
        ``downloads_index``, 会命中已下载分支)。下载没真正启动(无链接/已在下载)则不挂钩。
        """
        rid = int(record_id)
        self._v2_download_single_row(rid)
        worker = getattr(self, "worker", None)
        if worker is None or not getattr(self, "download_active", False):
            # 下载未真正启动(无链接 / 已有任务在跑 / 找不到行)→ 不挂续分析钩子。
            return

        def _after():
            try:
                worker.finished_signal.disconnect(_after)
            except (TypeError, RuntimeError):
                pass
            # 下载失败(该行仍无附件)时, _v2_ai_cost_analysis_single 会再次提示未下载, 不会死循环
            # (用户点否即止)。成功则命中已下载分支直接分析。
            self._v2_ai_cost_analysis_single(rid)

        try:
            worker.finished_signal.connect(_after)
        except Exception as e:  # noqa: BLE001
            print(f"_v2_ai_cost_download_then_analyze hook warning: {e}")

    def _v2_ai_cost_prepare_fns(self):
        """构造两段式造价分析所需的共享件 → ``{"index", "vision_fn", "chat_fn", "client"}`` 或 None。

        单条(``_v2_ai_cost_run_analysis``)与批量(``_v2_batch_ai_cost_analysis``)共用同一套构造,
        避免重复造轮子。段二配码**恒需** ``chat_fn``(归集匹配); 取不到 chat_fn(未登录/网关不可用/
        断网)→ 返回 ``None``(上层提示登录重试)。``vision_fn``(图片/扫描件段一)可能为 None, 由调用方
        按附件是否为图片自行判定是否早退。``client`` 供批量 ``usage()`` 预检与 429 判定。
        """
        from costflow.services.ai_cost_log import log_ai, wrap_logged
        from costflow.services.cloud_ai import build_gateway_client

        db = getattr(self, "_costflow_db", None)
        if db is None:
            return None
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        index_provider = self._v2_ai_cost_cloud_index_provider() if cloud_active else None
        if cloud_active:
            index = None
        else:
            from costflow.cost_code import load_cost_codes_from_db

            index = load_cost_codes_from_db(db, "local")
        # chat_fn(段二配码 + 数字 PDF/Excel 文本段一): 复用现有网关 chat 通路。
        chat_fn = self._v2_gateway_code_matcher()
        # vision_fn(图片/扫描件段一): 适配 GatewayClient.vision 的 dict 返回 → JSON 文本。
        client = None
        try:
            client = build_gateway_client(db, self._v2_gateway_token_provider())
        except Exception as e:  # noqa: BLE001
            log_ai("gateway_client_error", error=f"{type(e).__name__}: {e}")
            print(f"AI 造价分析 gateway client warning: {e}")
        vision_fn = self._v2_ai_cost_vision_fn(client)
        if chat_fn is None:
            log_ai("prepare_fns_abort", reason="chat_fn=None(未登录/网关不可用)")
            return None
        # owner 真机报障(2026-06-26): 把视觉/对话**原始回复**落 ai_cost.log, 空/截断/非JSON 一目了然。
        return {
            "index": index,
            "index_provider": index_provider,
            "vision_fn": wrap_logged(vision_fn, "vision"),
            "chat_fn": wrap_logged(chat_fn, "chat"),
            "client": client,
        }

    def _v2_ai_cost_cloud_index_provider(self):
        """Return a worker-thread provider for the verified cloud dictionary."""
        runtime = self._v2_cloud_runtime_instance()
        scope = self._v2_cloud_scope_for_mode("cost_code_dict")

        def _load():
            from costflow.services.cloud_ai_result_authority import (
                cost_code_index_from_snapshot,
            )

            return cost_code_index_from_snapshot(runtime.load_authoritative_snapshot(scope))

        return _load

    def _v2_ai_cost_run_analysis(self, record_id, rec, path) -> None:
        """已下载: 读附件 → 构造 index/vision_fn/chat_fn → 后台 worker 跑两段式分析。"""
        from costflow.services.ai_cost_analysis import read_attachment_payload
        from costflow.services.ai_cost_log import log_ai
        from costflow.workers.ai_cost_worker import AICostAnalysisWorker

        if getattr(self, "_v2_ai_cost_worker", None) is not None:
            QMessageBox.information(self, _ui_t("ai.cost_analysis.title"), _ui_t("ui.controller.analysis.v2_ai_cost_run_analysis.message"))
            return
        if getattr(self, "_v2_ai_cost_batch_worker", None) is not None:
            QMessageBox.information(self, _ui_t("ai.cost_analysis.title"), _ui_t("ui.controller.analysis.v2_ai_cost_run_analysis.message_2"))
            return
        payload = read_attachment_payload(path)
        log_ai(
            "single_start",
            record_id=int(record_id),
            attach_kind=str((payload or {}).get("kind")),
            n_images=len((payload or {}).get("images") or []),
            text_len=len((payload or {}).get("text") or ""),
            path=str(path),
        )
        if not payload or payload.get("kind") == "empty":
            QMessageBox.warning(self, _ui_t("ai.cost_analysis.title"), _ui_t("ui.controller.analysis.v2_ai_cost_run_analysis.message_3"))
            return

        flow_amount = ac._to_float(rec.get("amount"))
        fns = self._v2_ai_cost_prepare_fns()
        # 段二配码恒需 chat_fn(归集匹配); 图片/扫描件段一还需 vision_fn。任一缺位 → 早退, 别白跑/白花
        # token。文本类(数字 PDF/Excel/txt)只靠 chat_fn 即可两段都走。
        is_image = payload.get("kind") == "image"
        if fns is None or (is_image and fns.get("vision_fn") is None):
            QMessageBox.warning(
                self,
                _ui_t("ai.cost_analysis.title"),
                _ui_t("ai.cost_analysis.cloud_unavailable"),
            )
            return
        index = fns["index"]
        vision_fn = fns["vision_fn"]
        chat_fn = fns["chat_fn"]

        # 进度提示(不可取消的忙等; 分析在后台线程, 不阻塞 UI)。
        progress = QProgressDialog(_ui_t("ui.controller.analysis.v2_ai_cost_run_analysis.text"), "", 0, 0, self)
        progress.setWindowTitle(_ui_t("ai.cost_analysis.title"))
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.show()

        worker_kwargs = {
            "vision_fn": vision_fn,
            "chat_fn": chat_fn,
            "parent": self,
        }
        if fns.get("index_provider") is not None:
            worker_kwargs["index_provider"] = fns["index_provider"]
        worker = AICostAnalysisWorker(payload, index, flow_amount, **worker_kwargs)
        self._v2_ai_cost_worker = worker
        self._v2_ai_cost_progress = progress

        def _cleanup():
            self._v2_ai_cost_worker = None
            try:
                progress.close()
            except Exception:  # noqa: BLE001
                pass

        worker.done.connect(
            lambda result, r=rec, fa=flow_amount: self._v2_ai_cost_on_analyzed(r, fa, result)
        )
        worker.done.connect(_cleanup)
        worker.failed.connect(_cleanup)
        worker.failed.connect(
            lambda error: QMessageBox.warning(
                self,
                _ui_t("ai.cost_analysis.title"),
                _ui_error_message(
                    "ui.controller.analysis.v2_ai_cost_run_analysis.message_5",
                    error,
                    context="analysis._v2_ai_cost_run_analysis",
                ),
            )
        )
        worker.start()

    def _v2_ai_cost_on_analyzed(self, rec, flow_amount, result) -> None:
        """分析完成(主线程槽): 有 error → 提示退回; 否则弹确认窗 → 应用 / 保存待确认。"""
        from costflow.services.ai_cost_log import log_ai
        from costflow.views.ai_cost_analysis_dialog import AICostAnalysisDialog

        rid = self._v2_ai_cost_record_id(rec)
        result = result or {}
        rows = result.get("rows") or []
        err = result.get("error")
        log_ai(
            "single_result",
            record_id=rid,
            n_items=len(result.get("items") or []),
            n_rows=len(rows),
            total=result.get("total"),
            error=str(err or ""),
        )
        if err and not rows:
            QMessageBox.warning(self, _ui_t("ai.cost_analysis.title"), _ui_error_message('ui.controller.analysis.v2_ai_cost_on_analyzed.message', err, context='analysis._v2_ai_cost_on_analyzed'))
            return
        if not rows:
            QMessageBox.information(self, _ui_t("ai.cost_analysis.title"), _ui_t("ui.controller.analysis.v2_ai_cost_on_analyzed.message_2"))
            return

        label = str(
            rec.get("desc_project_addr")
            or rec.get("sw_project_addr")
            or _ui_t("ai.cost.flow_fallback").format(record_id=rid)
        )
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        engine = None if cloud_active else getattr(self, "_costflow_split_engine", None)
        project_picklist = (
            self._v2_ai_cost_cloud_project_picklist()
            if cloud_active
            else self._v2_project_picklist()
        )
        cost_code_picklist = (
            self._v2_ai_cost_cloud_code_picklist()
            if cloud_active
            else self._v2_cost_code_picklist()
        )
        dlg = AICostAnalysisDialog(
            rows,
            flow_amount,
            advice=result.get("advice") or "",
            warnings=result.get("warnings") or {},
            project_picklist=project_picklist,
            cost_code_picklist=cost_code_picklist,
            record_label=label,
            flow_info=self._v2_ai_cost_flow_info(rec, engine=engine),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        final_rows = dlg.result_rows()
        if dlg.outcome == "pending":
            self._v2_ai_cost_save_pending(rid, rec, flow_amount, final_rows, result)
        elif dlg.outcome == "apply":
            self._v2_ai_cost_apply(rid, rec, flow_amount, final_rows, result)

    def _v2_ai_cost_cloud_project_picklist(self) -> list[str]:
        values = []
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        for row in model.rows() if model is not None else ():
            payload = dict(getattr(row, "raw_cells", None) or {})
            for key in (
                "recognized_project_name",
                "project_name",
                "desc_project_addr",
                "sw_project_addr",
            ):
                value = str(payload.get(key) or "").strip()
                if value:
                    values.append(value)
                    break
        return list(dict.fromkeys(values))

    def _v2_ai_cost_cloud_code_picklist(self) -> list[str]:
        worker = getattr(self, "_v2_ai_cost_worker", None)
        index = getattr(worker, "resolved_index", None)
        return list(index.dropdown_options()) if index is not None else []

    def _v2_ai_cost_apply(
        self,
        record_id,
        rec,
        flow_amount,
        rows,
        result,
        dao_id=None,
        dao_revision=None,
    ) -> None:
        """Apply reviewed rows through the cloud job or the legacy local split path.

        ``dao_id`` 给定(汇总窗确认一条已有 pending)→ 原地把该行更新为 applied(不另建新行);
        缺省(右键单条首次应用)→ upsert 生成新 uuid。
        """
        if hasattr(self, "_v2_cloud_authority_active") and self._v2_cloud_authority_active():
            self._v2_ai_cost_submit_cloud_result(
                apply=True,
                record_id=int(record_id),
                rec=rec,
                flow_amount=flow_amount,
                rows=rows,
                result=result,
                analysis_id=str(dao_id or ""),
                expected_revision=str(dao_revision or "0"),
            )
            return

        import json

        from costflow.db import AICostAnalysisDAO
        from costflow.services.ai_cost_analysis import apply_ai_cost_split

        rid = int(record_id)
        eng = getattr(self, "_costflow_split_engine", None)
        if eng is None:
            QMessageBox.warning(self, _ui_t("ai.cost_analysis.title"), _ui_t("ui.controller.analysis.v2_ai_cost_apply.message_2"))
            return
        # 写回前快照现有叶子(供审计「替换拆分」一笔)。
        existing = []
        try:
            existing = list(eng._record_leaf_rows(rid))
        except Exception:  # noqa: BLE001
            existing = []
        try:
            res = apply_ai_cost_split(eng, rid, rows, record=rec, flow_amount=flow_amount)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("ai.cost_analysis.title"), _ui_error_message('ui.controller.analysis.v2_ai_cost_apply.message_4', e, context='analysis._v2_ai_cost_apply'))
            return
        if not res.get("ok"):
            QMessageBox.information(
                self, _ui_t("ai.cost_analysis.title"), _ui_error_message('ai.cost_apply.no_postable_split.message', res.get('reason'), context='analysis._v2_ai_cost_apply')
            )
            return
        # 持久化拆分行 + 刷新视图(同 _v2_apply_split_edit 的写回链)。
        self._v2_replace_record_rows([rid])
        # 审计: 删旧→换新 进统一「修改记录」可读一笔(new_rows 形 (pid, pname, code, amount))。
        new_for_log = [
            ("", r.get("project", ""), r.get("code", ""), r.get("amount", 0.0)) for r in rows
        ]
        try:
            self._v2_log_split_replace(rid, existing, new_for_log)
        except Exception as e:  # noqa: BLE001
            print(f"AI 造价分析 audit warning: {e}")
        self._v2_refresh_grid()
        # 落 applied 记录(汇总窗可查 + 多机同步)。
        try:
            dao = AICostAnalysisDAO(self._costflow_db)
            dao.upsert(
                id=str(dao_id or ""),
                org_id="local",
                record_id=rid,
                project_id=self._v2_ai_cost_project_id(rec),
                status="applied",
                reported_total=ac._to_float(result.get("total")),
                rows_json=json.dumps(rows, ensure_ascii=False),
                advice=str(result.get("advice") or ""),
                warnings_json=json.dumps(result.get("warnings") or {}, ensure_ascii=False),
                created_by=self._v2_ai_cost_user_name(),
            )
        except Exception as e:  # noqa: BLE001 — 记账失败不连累已落账的拆分
            print(f"AI 造价分析 DAO upsert(applied) warning: {e}")
        QMessageBox.information(
            self,
            _ui_t("ai.cost_analysis.title"),
            _ui_t("ui.controller.analysis.v2_ai_cost_apply.message").format(leaf_count=res.get('leaf_count', 0), project_count=res.get('project_count', 0), total=ac._to_float(res.get('anchored_total'))),
        )

    def _v2_ai_cost_save_pending(
        self,
        record_id,
        rec,
        flow_amount,
        rows,
        result,
        dao_id=None,
        dao_revision=None,
    ) -> None:
        """保存待确认: 只落 pending 记录(不写流程拆分行), 汇总窗可重开继续。

        ``dao_id`` 给定(汇总窗里再存一次)→ 原地更新该 pending 行; 缺省 → 生成新 uuid。
        """
        if hasattr(self, "_v2_cloud_authority_active") and self._v2_cloud_authority_active():
            self._v2_ai_cost_submit_cloud_result(
                apply=False,
                record_id=int(record_id),
                rec=rec,
                flow_amount=flow_amount,
                rows=rows,
                result=result,
                analysis_id=str(dao_id or ""),
                expected_revision=str(dao_revision or "0"),
            )
            return

        import json

        from costflow.db import AICostAnalysisDAO

        rid = int(record_id)
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            dao = AICostAnalysisDAO(db)
            dao.upsert(
                id=str(dao_id or ""),
                org_id="local",
                record_id=rid,
                project_id=self._v2_ai_cost_project_id(rec),
                status="pending",
                reported_total=ac._to_float(result.get("total")),
                rows_json=json.dumps(rows, ensure_ascii=False),
                advice=str(result.get("advice") or ""),
                warnings_json=json.dumps(result.get("warnings") or {}, ensure_ascii=False),
                created_by=self._v2_ai_cost_user_name(),
            )
            QMessageBox.information(
                self, _ui_t("ai.cost_analysis.title"), _ui_t("ui.controller.analysis.v2_ai_cost_save_pending.message")
            )
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("ai.cost_analysis.title"), _ui_error_message('ui.controller.analysis.v2_ai_cost_save_pending.message_2', e, context='analysis._v2_ai_cost_save_pending'))

    def _v2_ai_cost_submit_cloud_result(
        self,
        *,
        apply: bool,
        record_id: int,
        rec,
        flow_amount,
        rows,
        result,
        analysis_id: str,
        expected_revision: str,
    ) -> None:
        """Persist reviewed AI rows, optionally delegating application to the server job."""
        runtime = self._v2_cloud_runtime_instance()
        command = self._v2_ai_cost_build_cloud_result_command(
            record_id=record_id,
            rec=rec,
            rows=rows,
            result=result,
            analysis_id=analysis_id,
            expected_revision=expected_revision,
        )
        action = "apply" if apply else "pending"
        self._v2_ai_cost_start_cloud_worker(
            action=action,
            runtime=runtime,
            command=command,
            scope=self._v2_cloud_scope_for_mode(getattr(self, "_v2_view_mode", "flow")),
        )

    def _v2_ai_cost_build_cloud_result_command(
        self,
        *,
        record_id: int,
        rec,
        rows,
        result,
        analysis_id: str = "",
        expected_revision: str = "0",
    ):
        """Build one typed AI-result command without any split-row payload."""
        import uuid

        from costflow.services.cloud_ai_result_authority import build_ai_result_mutation

        factory = self.__dict__.get("_v2_cloud_mutation_factory")
        if factory is None:
            from costflow.services.cloud_runtime import MutationCommand

            factory = MutationCommand
        clean_id = str(analysis_id or "").strip() or uuid.uuid4().hex
        return build_ai_result_mutation(
            factory,
            analysis_id=clean_id,
            expected_revision=str(expected_revision or "0"),
            record_id=int(record_id),
            project_id=self._v2_ai_cost_project_id(rec),
            rows=[dict(row) for row in rows],
            result=dict(result or {}),
            created_by=self._v2_ai_cost_user_name(),
        )

    def _v2_ai_cost_build_cloud_discard_command(self, entry):
        from costflow.services.cloud_ai_result_authority import build_ai_discard_mutation

        factory = self.__dict__.get("_v2_cloud_mutation_factory")
        if factory is None:
            from costflow.services.cloud_runtime import MutationCommand

            factory = MutationCommand
        return build_ai_discard_mutation(
            factory,
            analysis_id=str(entry.get("id") or ""),
            expected_revision=str(entry.get("revision") or ""),
        )

    def _v2_ai_cost_start_cloud_worker(
        self,
        *,
        action: str,
        runtime,
        command=None,
        scope=None,
    ) -> None:
        from costflow.workers.cloud_ai_result_worker import CloudAIResultWorker

        previous = self.__dict__.get("_v2_ai_cost_authority_worker")
        if previous is not None and previous.isRunning():
            previous.cancel()
        job_factory = self.__dict__.get("_v2_cloud_job_factory")
        if job_factory is None and action == "apply":
            from costflow.services.cloud_runtime import JobCommand

            job_factory = JobCommand
        worker = CloudAIResultWorker(
            runtime=runtime,
            action=action,
            command=command,
            scope=scope,
            job_factory=job_factory,
            parent=self,
        )
        worker.completed.connect(self._v2_ai_cost_on_cloud_result_completed)
        worker.failed.connect(self._v2_ai_cost_on_cloud_result_failed)
        self._v2_ai_cost_authority_worker = worker
        retain = getattr(self, "_v2_retain_cloud_worker", None)
        if callable(retain):
            retain(worker)
        worker.start()

    def _v2_ai_cost_on_cloud_result_completed(self, action: str, result) -> None:
        if action == "load_context":
            from costflow.services.cloud_ai_result_authority import (
                cost_code_index_from_snapshot,
            )

            summary_snapshot, cost_code_snapshot = result
            self._v2_ai_cost_summary_snapshot = summary_snapshot
            self._v2_ai_cost_summary_index = cost_code_index_from_snapshot(
                cost_code_snapshot
            )
            self._v2_open_ai_cost_summary_from_snapshot()
            return
        if action == "batch_pending":
            state = self.__dict__.pop(
                "_v2_ai_cost_batch_completion_state",
                {"completed": 0, "total": 0, "saved": 0, "empty": 0, "failures": []},
            )
            QMessageBox.information(
                self,
                _ui_t("ai.cost_analysis.batch.title"),
                self._v2_ai_cost_batch_completion_text(state),
            )
            self._v2_open_ai_cost_summary()
            return
        if action == "discard":
            self._v2_open_ai_cost_summary()
            return
        if action == "pending":
            QMessageBox.information(
                self,
                _ui_t("ai.cost_analysis.title"),
                _ui_t("ui.controller.analysis.v2_ai_cost_on_cloud_result_completed.message"),
            )
        elif action == "apply":
            QMessageBox.information(
                self,
                _ui_t("ai.cost_analysis.title"),
                _ui_t("ui.controller.analysis.v2_ai_cost_on_cloud_result_completed.message_2"),
            )
        if hasattr(self, "_v2_request_authoritative_view"):
            self._v2_request_authoritative_view()

    def _v2_ai_cost_on_cloud_result_failed(self, action: str, error: str) -> None:
        QMessageBox.warning(self, _ui_t("ai.cost_analysis.title"), _ui_error_message('ui.controller.analysis.v2_ai_cost_on_cloud_result_failed.message', error, context='analysis._v2_ai_cost_on_cloud_result_failed', action=action))
        if hasattr(self, "_v2_request_authoritative_view"):
            self._v2_request_authoritative_view()

    def _v2_ai_cost_project_id(self, rec) -> str:
        """取该流程的项目 id(落库 project_id 字段; 取不到留空)。"""
        for attr in ("recognized_project_id", "project_id"):
            try:
                v = rec.get(attr)
            except Exception:  # noqa: BLE001
                v = None
            if v:
                return str(v)
        return ""

    def _v2_ai_cost_user_name(self) -> str:
        if hasattr(self, "_v2_current_user_name"):
            try:
                return self._v2_current_user_name()
            except Exception:  # noqa: BLE001
                pass
        return "local"

    def _v2_ai_cost_flow_label(self, rec) -> str:
        """流程的可读标签(进度条/汇总窗一列显示)。

        owner 报障(2026-06-26): 原来只取项目地址 → 同项目多条流程标签全一样无法分辨。改为
        「编号 · 收款单位 · 项目地址」(有啥拼啥), 取不到回退「流程 N」。
        """
        rid = int(getattr(rec, "record_id", 0) or 0) if rec is not None else 0
        if rec is None:
            return _ui_t("ai.cost.flow_fallback").format(record_id=rid)
        info = self._v2_ai_cost_flow_info(rec)
        bits = []
        if info.get("request_no"):
            bits.append(str(info["request_no"]))
        payee = info.get("recognized_payee") or info.get("payee")
        if payee:
            bits.append(str(payee))
        if info.get("project"):
            bits.append(str(info["project"]))
        return (
            " · ".join(bits)
            if bits
            else _ui_t("ai.cost.flow_fallback").format(record_id=rid)
        )

    def _v2_ai_cost_flow_info(self, rec, *, engine=None, downloaded=None) -> dict:
        """流程的富信息(批量选流程窗多列显示用)。

        owner 报障(2026-06-26): 批量选流程窗只有「流程(项目地址)/金额/附件」, 无法分辨同项目多条
        流程。本助手汇集: 流程编号(request_no) / 流程详情(desc_details) / 项目地址 / 收款单位(payee) /
        识别供应商名称(derived.recognized_vendor_name) / 流程金额 / 识别拆分金额(取数叶子求和, 需 engine) /
        状态。``Record.get`` 只读 effective, 故识别供应商名称从 ``rec.derived`` 取。
        """
        if rec is None:
            return {}
        rid = int(getattr(rec, "record_id", 0) or 0)
        derived = getattr(rec, "derived", {}) or {}

        def _g(key: str) -> str:
            try:
                return str(rec.get(key) or "").strip()
            except Exception:  # noqa: BLE001
                return ""

        project = _g("desc_project_addr") or _g("sw_project_addr")
        try:
            status = str(getattr(rec, "status_text", "") or "").strip() or _g("status")
        except Exception:  # noqa: BLE001
            status = _g("status")
        # 识别拆分金额 = 该流程取数叶子拆分额之和(需拆分引擎; 取不到留空, 非关键列)。
        recognized_split = None
        if engine is not None:
            try:
                leaves = engine._record_leaf_rows(rid)
                recognized_split = round(
                    sum(float(getattr(lf, "split_amount", 0) or 0) for lf in leaves), 2
                )
            except Exception:  # noqa: BLE001
                recognized_split = None
        return {
            "record_id": rid,
            "request_no": _g("request_no"),
            "desc": _g("desc_details"),
            "project": project,
            "payee": _g("payee"),
            "recognized_payee": str(derived.get("recognized_vendor_name") or "").strip(),
            "amount": ac._to_float(rec.get("amount")),
            "recognized_split": recognized_split,
            "status": status,
            "downloaded": (bool(downloaded) if downloaded is not None else None),
        }

    def _v2_ai_cost_is_downloaded(self, rec, di) -> bool:
        """批量选流程窗的「附件是否已下载」轻量判定(只查下载索引, 不扫文件夹, 防卡)。

        owner 口径「未下载置灰不可勾」。这里**只看下载索引**(快): 索引里有路径 = 已下载。legacy
        下载器存盘但没写索引的老数据可能误判为「未下载」→ 用户对那条先右键单条分析(会自愈回填
        索引)即可在下次批量里点亮; 批量真正起跑时仍用 ``_v2_attachment_path_for`` 全量解析(含自愈)。
        """
        rid = getattr(rec, "record_id", None)
        if rid is None:
            return False
        try:
            return bool(di.first_existing_path(rid))
        except Exception:  # noqa: BLE001
            return False

    def _v2_visible_flow_records(self):
        """当前主网格里所有流程对应的 Record(按 record_id 去重; 组头/拆分叶子折叠成一条)。

        批量分析「按当前视角列流程」用(COST_CODE/FLOW 视角)。同 ``_v2_selected_records`` 的取数路径,
        但不限选中——遍历全部可见行。
        """
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is None:
            return []
        model = grid.grid_model()
        rows = model.rows() if model is not None else []
        out, seen = [], set()
        for r in rows or []:
            rid = getattr(r, "record_id", -1)
            if rid is None or rid < 0 or rid in seen:
                continue
            seen.add(rid)
            rec = self._record_by_id(rid)
            if rec is not None:
                out.append(rec)
        return out

    def _v2_batch_ai_cost_analysis(self) -> None:
        """菜单「批量 AI 分析流程造价」: 按当前视角列流程(未下载置灰)→ 选 → 后台逐条分析 → 落 pending。"""
        from costflow.db import DownloadsIndexDAO
        from costflow.views.ai_cost_batch_dialog import AICostBatchSelectDialog

        if getattr(self, "_v2_ai_cost_batch_worker", None) is not None:
            QMessageBox.information(self, _ui_t("ai.cost_analysis.batch.title"), _ui_t("ui.controller.analysis.v2_batch_ai_cost_analysis.message"))
            return
        if getattr(self, "_v2_ai_cost_worker", None) is not None:
            QMessageBox.information(
                self, _ui_t("ai.cost_analysis.batch.title"), _ui_t("ui.controller.analysis.v2_batch_ai_cost_analysis.message_2")
            )
            return
        db = getattr(self, "_costflow_db", None)
        if db is None:
            QMessageBox.warning(self, _ui_t("ai.cost_analysis.batch.title"), _ui_t("ai.cost_analysis.database_unavailable"))
            return
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        records = (
            self._v2_ai_cost_cloud_visible_records()
            if cloud_active
            else self._v2_visible_flow_records()
        )
        if not records:
            QMessageBox.information(self, _ui_t("ai.cost_analysis.batch.title"), _ui_t("ui.controller.analysis.v2_batch_ai_cost_analysis.message_4"))
            return
        di = DownloadsIndexDAO(db)
        engine = None if cloud_active else getattr(self, "_costflow_split_engine", None)
        rec_by_id = {}
        flows = []
        for rec in records:
            rid = self._v2_ai_cost_record_id(rec)
            if rid <= 0:
                continue
            rec_by_id[rid] = rec
            # 富信息(编号/详情/收款单位/识别供应商名称/金额/识别拆分/状态/附件)给选流程窗多列显示。
            flows.append(
                self._v2_ai_cost_flow_info(
                    rec, engine=engine, downloaded=self._v2_ai_cost_is_downloaded(rec, di)
                )
            )
        dlg = AICostBatchSelectDialog(flows, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = list(dict.fromkeys(dlg.selected_record_ids()))  # 去重保序
        if not chosen:
            return

        fns = self._v2_ai_cost_prepare_fns()
        if fns is None:
            QMessageBox.warning(
                self,
                _ui_t("ai.cost_analysis.batch.title"),
                _ui_t("ai.cost_analysis.cloud_unavailable"),
            )
            return
        # usage() 预检: 已 429(今日额度用完)→ 直接停, 别白跑一圈(其它错误不阻断, 让逐条时再判)。
        client = fns.get("client")
        if client is not None:
            try:
                client.usage()
            except Exception as e:  # noqa: BLE001
                from costflow.services.cloud_ai import GatewayQuotaError

                if isinstance(e, GatewayQuotaError):
                    QMessageBox.information(
                        self, _ui_t("ai.cost_analysis.batch.title"), _ui_t("ui.controller.analysis.v2_batch_ai_cost_analysis.message_7")
                    )
                    return
        # 建 jobs(选中且能解析出真实附件路径的; 全量解析含自愈)。
        jobs = []
        for rid in chosen:
            rec = rec_by_id.get(rid)
            if rec is None:
                continue
            path = self._v2_attachment_path_for(rec, di)
            if not path:
                continue  # 选时索引说已下载但此刻找不到文件 → 稳妥跳过
            jobs.append(
                {
                    "record_id": rid,
                    "path": path,
                    "flow_amount": ac._to_float(rec.get("amount")),
                    "label": self._v2_ai_cost_flow_label(rec),
                }
            )
        if not jobs:
            QMessageBox.information(
                self, _ui_t("ai.cost_analysis.batch.title"), _ui_t("ui.controller.analysis.v2_batch_ai_cost_analysis.message_6")
            )
            return
        self._v2_ai_cost_batch_start(jobs, fns, rec_by_id)

    def _v2_ai_cost_cloud_visible_records(self):
        """Return unique records from the verified cloud grid only."""
        records = []
        seen = set()
        grid = getattr(self, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None else None
        for row in model.rows() if model is not None else ():
            rid = int(getattr(row, "record_id", -1))
            if rid < 0 or rid in seen:
                continue
            seen.add(rid)
            record = self._v2_ai_cost_authoritative_record(rid)
            if record is not None:
                records.append(record)
        return records

    def _v2_ai_cost_batch_start(self, jobs, fns, rec_by_id) -> None:
        """启动批量后台 worker + 进度条(可「在后台继续」), 接 per-flow 落 pending 与完成汇总。"""
        from costflow.workers.ai_cost_worker import AICostBatchWorker

        self._v2_ai_cost_batch_recs = rec_by_id
        self._v2_ai_cost_batch_stats = {"saved": 0, "empty": 0, "failures": []}
        self._v2_ai_cost_batch_cloud_commands = []
        total = len(jobs)

        # owner 报障(2026-06-26)「进度条没动」: 原来用确定型(0..total), 单条批量时值恒为 0 看着像卡死。
        # 改**不确定型(0,0)忙等动画**——逐条云端调用时长不可知, 动画转圈表示在跑, 标签显「第 i/n 条」。
        progress = QProgressDialog(
            _ui_t("ui.controller.analysis.v2_ai_cost_batch_start.text").format(total=total),
            _ui_t("ui.controller.analysis.v2_ai_cost_batch_start.text_2"),
            0,
            0,
            self,
        )
        progress.setWindowTitle(_ui_t("ai.cost_analysis.batch.title"))
        progress.setWindowModality(Qt.WindowModality.NonModal)
        progress.setMinimumDuration(0)
        progress.canceled.connect(progress.close)  # 「在后台继续」只藏进度条, worker 不停
        progress.show()

        worker_kwargs = {
            "vision_fn": fns["vision_fn"],
            "chat_fn": fns["chat_fn"],
            "parent": self,
        }
        if fns.get("index_provider") is not None:
            worker_kwargs["index_provider"] = fns["index_provider"]
        worker = AICostBatchWorker(jobs, fns["index"], **worker_kwargs)
        self._v2_ai_cost_batch_worker = worker
        self._v2_ai_cost_batch_progress = progress

        def _on_progress(i, n, label):
            try:
                # 不确定型进度条: 只更新标签(忙等动画自转), 不再 setValue(否则会停掉动画停在 0)。
                progress.setLabelText(_ui_t("ui.controller.analysis.on_progress.progress").format(index=i, count=n, label=label))
            except Exception:  # noqa: BLE001
                pass

        def _cleanup():
            self._v2_ai_cost_batch_worker = None
            try:
                progress.close()
            except Exception:  # noqa: BLE001
                pass

        worker.progress.connect(_on_progress)
        worker.one_done.connect(self._v2_ai_cost_batch_on_one)
        worker.finished_all.connect(self._v2_ai_cost_batch_on_done)
        worker.finished_all.connect(lambda *_: _cleanup())
        worker.failed.connect(lambda *_: _cleanup())
        worker.failed.connect(
            lambda error: QMessageBox.warning(
                self,
                _ui_t("ai.cost_analysis.batch.title"),
                _ui_error_message(
                    "ui.controller.analysis.v2_ai_cost_batch_start.message",
                    error,
                    context="analysis._v2_ai_cost_batch_start",
                ),
            )
        )
        worker.start()

    def _v2_ai_cost_batch_on_one(self, record_id, result) -> None:
        """批量逐条完成(主线程槽): 有 rows → 落 pending 表; 无明细 → 计 empty。"""
        from costflow.services.ai_cost_log import log_ai

        rid = int(record_id or 0)
        result = result or {}
        rows = result.get("rows") or []
        log_ai(
            "batch_result",
            record_id=rid,
            n_items=len(result.get("items") or []),
            n_rows=len(rows),
            total=result.get("total"),
            error=str(result.get("error") or ""),
        )
        stats = getattr(self, "_v2_ai_cost_batch_stats", None) or {
            "saved": 0,
            "empty": 0,
            "failures": [],
        }
        if not rows:
            # owner 报障(2026-06-26): 原来空结果被静默计入 empty, 用户看汇总是空的、毫无头绪。
            # 现收集每条的**真因**(analyze_one 的 error, 缺则泛述), 完成弹窗里逐条列出可诊断。
            stats["empty"] = int(stats.get("empty", 0)) + 1
            rec = (getattr(self, "_v2_ai_cost_batch_recs", None) or {}).get(rid)
            label = (
                self._v2_ai_cost_flow_label(rec)
                if rec is not None
                else _ui_t("ai.cost.flow_fallback").format(record_id=rid)
            )
            raw_error = result.get("error")
            failure = {"label": label, "reason_code": "no_details", "diagnostics_id": ""}
            if raw_error:
                failure["reason_code"] = "analysis_failed"
                failure["diagnostics_id"] = record_error_diagnostic(
                    raw_error,
                    context=f"analysis._v2_ai_cost_batch_on_one record_id={rid}",
                )
            stats.setdefault("failures", []).append(failure)
            self._v2_ai_cost_batch_stats = stats
            return
        rec = (getattr(self, "_v2_ai_cost_batch_recs", None) or {}).get(rid)
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        if cloud_active:
            command = self._v2_ai_cost_build_cloud_result_command(
                record_id=rid,
                rec=rec,
                rows=rows,
                result=result,
            )
            commands = self.__dict__.setdefault("_v2_ai_cost_batch_cloud_commands", [])
            commands.append(command)
            stats["saved"] = int(stats.get("saved", 0)) + 1
            self._v2_ai_cost_batch_stats = stats
            return

        import json

        from costflow.db import AICostAnalysisDAO

        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            dao = AICostAnalysisDAO(db)
            dao.upsert(
                org_id="local",
                record_id=rid,
                project_id=self._v2_ai_cost_project_id(rec) if rec is not None else "",
                status="pending",
                reported_total=ac._to_float(result.get("total")),
                rows_json=json.dumps(rows, ensure_ascii=False),
                advice=str(result.get("advice") or ""),
                warnings_json=json.dumps(result.get("warnings") or {}, ensure_ascii=False),
                created_by=self._v2_ai_cost_user_name(),
            )
            stats["saved"] = int(stats.get("saved", 0)) + 1
        except Exception as e:  # noqa: BLE001 — 单条落库失败不连累整批
            print(f"批量 AI 造价分析 DAO upsert warning rid={rid}: {e}")
        self._v2_ai_cost_batch_stats = stats

    def _v2_ai_cost_batch_completion_text(self, state: dict) -> str:
        """Render semantic batch state in the currently selected UI language."""

        completed = int(state.get("completed") or 0)
        total = int(state.get("total") or 0)
        saved = int(state.get("saved") or 0)
        empty = int(state.get("empty") or 0)
        failures = list(state.get("failures") or [])
        parts = [
            _ui_t("ai.cost.batch.summary.processed").format(
                completed=completed,
                total=total,
            )
        ]
        if saved:
            parts.append(_ui_t("ai.cost.batch.summary.saved").format(saved=saved))
        if empty:
            parts.append(_ui_t("ai.cost.batch.summary.empty").format(empty=empty))
        message = _ui_t("ai.cost.batch.summary.joiner").join(parts) + _ui_t(
            "ai.cost.batch.summary.period"
        )
        if failures:
            lines = []
            for failure in failures[:8]:
                reason_code = str(failure.get("reason_code") or "no_details")
                if reason_code == "analysis_failed":
                    reason = _ui_t("error.detail.diagnostics_reference").format(
                        diagnostics_id=failure.get("diagnostics_id") or "-"
                    )
                else:
                    reason = _ui_t("ai.cost.batch.failure.no_details")
                lines.append(
                    _ui_t("ai.cost.batch.failure.line").format(
                        label=str(failure.get("label") or ""),
                        reason=reason,
                    )
                )
            message += _ui_t("ai.cost.batch.failure.section").format(lines="\n".join(lines))
            if len(failures) > len(lines):
                message += _ui_t("ai.cost.batch.failure.more").format(
                    count=len(failures) - len(lines)
                )
        if state.get("quota_stopped"):
            message += _ui_t("ai.cost.batch.summary.quota_stopped").format(
                completed=completed,
                remaining=max(0, total - completed),
            )
        return message + _ui_t("ai.cost.batch.summary.next_step")

    def _v2_ai_cost_batch_on_done(self, completed, total, quota_stopped) -> None:
        """批量全部跑完(主线程槽): 弹完成提醒 → 打开汇总窗逐条确认。"""
        stats = getattr(self, "_v2_ai_cost_batch_stats", None) or {}
        state = {
            "completed": int(completed),
            "total": int(total),
            "saved": int(stats.get("saved", 0)),
            "empty": int(stats.get("empty", 0)),
            "failures": list(stats.get("failures") or []),
            "quota_stopped": bool(quota_stopped),
        }
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        commands = tuple(getattr(self, "_v2_ai_cost_batch_cloud_commands", ()) or ())
        self._v2_ai_cost_batch_cloud_commands = []
        if cloud_active and commands:
            self._v2_ai_cost_batch_completion_state = state
            self._v2_ai_cost_start_cloud_worker(
                action="batch_pending",
                runtime=self._v2_cloud_runtime_instance(),
                command=commands,
                scope=self._v2_cloud_scope_for_mode("ai_cost_analysis"),
            )
            return
        QMessageBox.information(
            self,
            _ui_t("ai.cost_analysis.batch.title"),
            self._v2_ai_cost_batch_completion_text(state),
        )
        self._v2_open_ai_cost_summary()

    # ---- 汇总窗(可重开; 读 pending 表) ----------------------------------

    def _v2_ai_cost_summary_entries(self):
        """Build summary entries from verified cloud rows or the legacy local DAO."""
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        if cloud_active:
            from costflow.services.cloud_ai_result_authority import (
                pending_entries_from_snapshot,
            )

            snapshot = getattr(self, "_v2_ai_cost_summary_snapshot", None)
            if snapshot is None:
                return []
            entries = pending_entries_from_snapshot(snapshot)
            for entry in entries:
                rec = self._v2_ai_cost_authoritative_record(entry["record_id"])
                if rec is None:
                    continue
                info = self._v2_ai_cost_flow_info(rec, engine=None)
                entry.update(
                    {
                        "label": self._v2_ai_cost_flow_label(rec),
                        "request_no": str(info.get("request_no") or ""),
                        "desc": str(info.get("desc") or ""),
                        "payee": str(
                            info.get("payee") or info.get("recognized_payee") or ""
                        ),
                        "flow_amount": info.get("amount"),
                    }
                )
            return entries

        import json

        from costflow.db import AICostAnalysisDAO

        db = getattr(self, "_costflow_db", None)
        if db is None:
            return []
        dao = AICostAnalysisDAO(db)
        out = []
        for r in dao.list_pending("local"):
            try:
                rid = int(r["record_id"] or 0)
            except Exception:  # noqa: BLE001
                rid = 0
            rec = self._record_by_id(rid) if rid and hasattr(self, "_record_by_id") else None
            try:
                rows = json.loads(r["rows_json"] or "[]")
            except Exception:  # noqa: BLE001
                rows = []
            try:
                warns = json.loads(r["warnings_json"] or "{}") or {}
            except Exception:  # noqa: BLE001
                warns = {}
            ood = int(warns.get("out_of_dict") or 0)
            warn_bits = []
            if ood:
                warn_bits.append(f"{ood} 行待人工配码")
            if warns.get("bad_json"):
                warn_bits.append("解析异常")
            # owner 报障(2026-06-26): 汇总窗要能分辨是哪笔流程 → 带流程编号/详情/收款单位/金额。
            fi = self._v2_ai_cost_flow_info(rec) if rec is not None else {}
            out.append(
                {
                    "id": str(r["id"]),
                    "record_id": rid,
                    "label": (
                        self._v2_ai_cost_flow_label(rec)
                        if rec is not None
                        else _ui_t("ai.cost.flow_fallback").format(record_id=rid)
                    ),
                    "request_no": str(fi.get("request_no") or ""),
                    "desc": str(fi.get("desc") or ""),
                    "payee": str(fi.get("payee") or fi.get("recognized_payee") or ""),
                    "flow_amount": fi.get("amount"),
                    "total": r["reported_total"],
                    "status": str(r["status"] or "pending"),
                    "advice": str(r["advice"] or ""),
                    "warn_text": " · ".join(warn_bits),
                    "rows": rows,
                    "warnings": warns,
                }
            )
        return out

    def _v2_open_ai_cost_summary(self) -> None:
        """Open the AI summary after loading its cloud context or legacy pending rows."""
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        if cloud_active:
            runtime = self._v2_cloud_runtime_instance()
            self._v2_ai_cost_start_cloud_worker(
                action="load_context",
                runtime=runtime,
                scope=(
                    self._v2_cloud_scope_for_mode("ai_cost_analysis"),
                    self._v2_cloud_scope_for_mode("cost_code_dict"),
                ),
            )
            return
        self._v2_open_ai_cost_summary_from_snapshot()

    def _v2_open_ai_cost_summary_from_snapshot(self) -> None:
        """Open the summary dialog from local rows or a verified cloud snapshot."""
        from costflow.views.ai_cost_batch_dialog import AICostSummaryDialog

        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        db = getattr(self, "_costflow_db", None)
        if not cloud_active and db is None:
            QMessageBox.warning(self, _ui_t("ui.controller.analysis.v2_open_ai_cost_summary_from_snapshot.title"), _ui_t("ui.chrome.database_not_initialized"))
            return
        entries = self._v2_ai_cost_summary_entries()
        dlg = AICostSummaryDialog(
            entries,
            open_cb=self._v2_ai_cost_summary_open,
            discard_cb=self._v2_ai_cost_summary_discard,
            reload_cb=self._v2_ai_cost_summary_entries,
            parent=self,
        )
        dlg.exec()

    def _v2_ai_cost_summary_open(self, entry) -> None:
        """汇总窗「查看并确认」: 用 pending 行重弹确认窗 → 应用回填(标 applied)/再存待确认。"""
        from costflow.views.ai_cost_analysis_dialog import AICostAnalysisDialog

        rid = int(entry.get("record_id") or 0)
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        rec = (
            self._v2_ai_cost_authoritative_record(rid)
            if cloud_active
            else (self._record_by_id(rid) if rid and hasattr(self, "_record_by_id") else None)
        )
        if rec is None:
            QMessageBox.information(
                self, _ui_t("ai.cost_analysis.title"), _ui_t("ui.controller.analysis.v2_ai_cost_summary_open.message")
            )
            return
        flow_amount = ac._to_float(rec.get("amount"))
        result = {
            "total": entry.get("total"),
            "advice": entry.get("advice"),
            "warnings": entry.get("warnings") or {},
        }
        engine = None if cloud_active else getattr(self, "_costflow_split_engine", None)
        project_picklist = (
            self._v2_ai_cost_cloud_project_picklist()
            if cloud_active
            else self._v2_project_picklist()
        )
        if cloud_active:
            index = getattr(self, "_v2_ai_cost_summary_index", None)
            cost_code_picklist = list(index.dropdown_options()) if index is not None else []
        else:
            cost_code_picklist = self._v2_cost_code_picklist()
        dlg = AICostAnalysisDialog(
            entry.get("rows") or [],
            flow_amount,
            advice=str(entry.get("advice") or ""),
            warnings=entry.get("warnings") or {},
            project_picklist=project_picklist,
            cost_code_picklist=cost_code_picklist,
            record_label=str(
                entry.get("label")
                or _ui_t("ai.cost.flow_fallback").format(record_id=rid)
            ),
            flow_info=self._v2_ai_cost_flow_info(rec, engine=engine),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        final_rows = dlg.result_rows()
        dao_id = str(entry.get("id") or "")
        dao_revision = str(entry.get("revision") or "0")
        if dlg.outcome == "pending":
            self._v2_ai_cost_save_pending(
                rid,
                rec,
                flow_amount,
                final_rows,
                result,
                dao_id=dao_id,
                dao_revision=dao_revision,
            )
        elif dlg.outcome == "apply":
            self._v2_ai_cost_apply(
                rid,
                rec,
                flow_amount,
                final_rows,
                result,
                dao_id=dao_id,
                dao_revision=dao_revision,
            )

    def _v2_ai_cost_summary_discard(self, entry) -> None:
        """Discard through a typed cloud delete or the legacy local soft-delete path."""
        cloud_active = bool(
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        )
        if cloud_active:
            self._v2_ai_cost_start_cloud_worker(
                action="discard",
                runtime=self._v2_cloud_runtime_instance(),
                command=self._v2_ai_cost_build_cloud_discard_command(entry),
                scope=self._v2_cloud_scope_for_mode("ai_cost_analysis"),
            )
            return

        from costflow.db import AICostAnalysisDAO

        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            AICostAnalysisDAO(db).soft_delete(str(entry.get("id") or ""))
        except Exception as e:  # noqa: BLE001
            print(f"AI 造价分析丢弃 warning: {e}")


    def _v2_reload_cost_code_index(self) -> None:
        """字典(科目释义)增删改/导入后的统一收尾: 用 DB 重建内存 CostCodeIndex,
        用新 index 重建 SplitEngine(projects 不变), 失效成本汇总缓存, 刷新所有视图——
        让费用类别识别 + cost_code 下拉 + 项目预算科目识别立即跟随 (与主数据 after_change 同口径)。"""
        if self._costflow_db is None:
            return
        try:
            from costflow.cost_code import load_cost_codes_from_db

            self._costflow_cost_codes = load_cost_codes_from_db(self._costflow_db)
        except Exception as e:
            print(f"_v2_reload_cost_code_index load warning: {e}")
            return
        # ★P3 hole#1(增补15): 字典变是「导入完成」全量重拆的真实 runtime 触发——原先这里**重建空
        # SplitEngine**(丢掉已 hydrate 的全部 flow 拆分行)、从不 re_recognize_flows 也不落 flow split_rows
        # → DB 留旧码、下次启动 compute_source_revision 含新 dict_fp → status.fresh=False → 全量重拆 30k(卡)。
        # 修: flag 开且引擎已对全量 records 完整 hydrate 时, **复用现有引擎**(换字典→re_recognize_flows
        # →落库→推进指纹), 秒级增量重识别替代全量重拆; 仅当 flag 关或未 hydrate 才退回原「重建空引擎」
        # 行为(不推进指纹→下次启动全量自愈, 安全)。
        from costflow.app.controllers.grid_controller import _INCREMENTAL_RECOG_RESPLIT

        used_incremental = False
        if (
            _INCREMENTAL_RECOG_RESPLIT
            and hasattr(self, "_v2_incremental_recog_realign")
            and getattr(self, "_costflow_split_engine", None) is not None
            and self._v2_engine_fully_hydrated()
        ):
            try:
                # 复用现有 hydrate 引擎: 换字典在 _v2_incremental_recog_realign 内做(engine.cost_code_index
                # 刷新 + 重对齐索引 + re_recognize_flows + 落库 + 推进指纹)。不重建空引擎=不丢 flow 拆分行。
                self._v2_incremental_recog_realign("dict")
                used_incremental = True
            except Exception as e:  # noqa: BLE001 — 增量失败退回重建空引擎(全量自愈)
                print(f"_v2_reload_cost_code_index incremental warning: {e}")
        if not used_incremental:
            # 退回原行为: SplitEngine 持有 cost_codes 引用 → 用新 index 重建空引擎(projects 不变)。
            # 不推进指纹 → 下次启动按指纹失配走全量重拆(旧路径, 安全但慢)。
            projects = getattr(self, "_costflow_projects", None)
            if projects is not None:
                try:
                    from costflow.split_engine import SplitEngine

                    self._costflow_split_engine = SplitEngine(projects, self._costflow_cost_codes)
                except Exception as e:
                    print(f"_v2_reload_cost_code_index split engine warning: {e}")
        # 成本汇总/费用类别等聚合缓存失效。
        try:
            from costflow.services.cache_coordinator import CacheCoordinator

            CacheCoordinator(self._costflow_db).invalidate("cost_summary")
        except Exception as e:
            print(f"_v2_reload_cost_code_index cache warning: {e}")
        # R14: 刷新中→英筛选同义词。SEED 内置始终生效, 这里叠加 (a)用户增量同义词;
        # (b)科目释义字典派生(owner 建议借鉴科目释义: 中文描述→英文描述, 覆盖随字典自动增长)。
        try:
            from costflow.db import FilterSynonymDAO
            from costflow.services.filter_synonyms import (
                set_dict_synonyms,
                set_user_synonyms,
            )

            set_user_synonyms(FilterSynonymDAO(self._costflow_db).all_synonyms("local"))
            idx = self._costflow_cost_codes
            pairs = [
                (getattr(e, "desc_zh", ""), getattr(e, "description", ""))
                for e in (getattr(idx, "ordered", None) or [])
                if getattr(e, "desc_zh", "") and getattr(e, "description", "")
            ]
            set_dict_synonyms(pairs)
        except Exception as e:
            print(f"_v2_reload_cost_code_index synonyms warning: {e}")
        # item10/owner: 导入科目释义后, 用新字典重识别**所有合同范围→Cost Code**并重建明细
        # (否则合同拆分 Cost Code 恒空——只在手动编辑时才识别)。保留用户改过的明细行。
        if hasattr(self, "_v2_recognize_all_contract_scopes"):
            try:
                self._v2_recognize_all_contract_scopes()
            except Exception as e:
                print(f"_v2_reload_cost_code_index contract rerecognize warning: {e}")
        # item5/item4 落地: 用新字典重识别所有 current 预算版本(否则 item4 的"字典没有的码留空"修复
        # 不会作用到 existing 预算——预算识别冻结在导入时, 完整重算不动它)。保留用户 override 行。
        if hasattr(self, "_v2_recognize_all_budgets"):
            try:
                self._v2_recognize_all_budgets()
            except Exception as e:
                print(f"_v2_reload_cost_code_index budget rerecognize warning: {e}")
        # 重载科目字典 + 重识别预算/合同 = 识别结果变了。提升 data_gen + 清派生输入缓存, 否则切视角
        # 仍用旧 gen 缓存的预算/合同(滞后)。C1 防滞后。
        self._v2_bump_data_gen()
        if hasattr(self, "_v2_refresh_grid"):
            self._v2_refresh_grid()
        if hasattr(self, "_v2_refresh_all_views"):
            self._v2_refresh_all_views()

    def _v2_dict_add_row(self) -> None:
        """条8: 科目释义改「直接在表里末尾空白行新增」(去弹窗): 滚动到末尾空白行, 在「Cost Code」
        列直接输入编号即新建(其余字段可随后在表里补)。code 唯一。"""
        self._v2_scroll_to_add_row()

    def _v2_dict_delete_selected(self) -> None:
        """软删除当前选中的科目释义行。"""
        if self._costflow_db is None or self._v2_dyn_grid is None:
            return
        from PyQt6.QtWidgets import QMessageBox

        from costflow.db import CostCodeDictDAO

        model = self._v2_dyn_grid.grid_model()
        all_rows = model.rows() if model is not None else []
        sel = sorted({ix.row() for ix in self._v2_dyn_grid.selectionModel().selectedIndexes()})
        codes: list[str] = []
        code_row_ids: dict[str, str] = {}
        for i in sel:
            if 0 <= i < len(all_rows):
                c = str(all_rows[i].raw_cells.get("code") or "")
                if c:
                    codes.append(c)
                    code_row_ids[c] = str(all_rows[i].row_id)
        codes = [c for c in dict.fromkeys(codes) if c]
        if not codes:
            QMessageBox.information(self, _ui_t("master.delete.title"), _ui_t("ui.chrome.please_select_the_cost_code_dictionary_row_to_delete"))
            return
        if (
            QMessageBox.question(self, _ui_t("master.delete.title"), _ui_t("ui.controller.analysis.v2_dict_delete_selected.message").format(count=len(codes)))
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self._v2_cloud_authority_active():
            self._v2_submit_authoritative_action_batch(
                [
                    {
                        "operation": "delete",
                        "entity_type": "cost_code_dict",
                        "entity_id": code,
                        "metadata_row_id": code_row_ids[code],
                        "payload": {"code": code},
                    }
                    for code in codes
                ]
            )
            return
        dao = CostCodeDictDAO(self._costflow_db)
        try:
            for c in codes:
                dao.soft_delete("local", c)
                self._v2_enqueue_sync(  # M4.1d: tombstone
                    "cost_code_dict", c, {"org_id": "local", "code": c}
                )
                self._v2_log_master_change("delete", "cost_code", c, label=c)  # 条23
        except Exception as e:
            QMessageBox.warning(self, _ui_t("master.delete.title"), _ui_error_message('common.delete_failed', e, context='analysis._v2_dict_delete_selected'))
            return
        self._v2_reload_cost_code_index()

    def _v2_load_budgets(self) -> dict:
        """Return presenter budget mapping keyed by (project_key, cost_code)."""
        return self._v2_cached_refresh_input("budgets", self._v2_load_budgets_uncached)

    def _v2_load_budgets_uncached(self) -> dict:
        if self._costflow_db is None:
            return {}
        try:
            rows = self._costflow_db.fetchall("SELECT * FROM budgets")
            return {
                (str(r["project_key"] or "*"), str(r["cost_code"] or "")): dict(r)
                for r in rows
                if r["cost_code"]
            }
        except Exception as e:
            print(f"_v2_load_budgets warning: {e}")
            return {}

    def _v2_load_project_budgets_by_code(self, project_ids, version_override=None) -> dict:
        """从项目预算工作簿按 Cost Code 取预算明细（动态成本大改造 M6）。

        ``version_override``(全量上云批: 后评估独立选预算版本): 给定 version_id 则取该指定版本
        (``get_version``)而非当前版本——用于成本后评估报告按所选预算版本现算。仅对单项目调用有意义。

        返回 ``{裸码: [行dict,...]}``；每行 = item/description/quantity/unit/unit_price/budget/
        remark/project_id。逐选中项目取当前版本(``ProjectBudgetVersionDAO.current_for_project``)→
        ``recognized_json``(行→combined码)命中码的行 → 用 ``column_label_map`` 的
        ``field_index_map`` 从 ``snapshot_json["values"]`` 取 7 字段；多项目(D7)合并；combined 码经
        字典 peel 成裸码(与识别码分组键一致)。"""
        from collections import defaultdict

        out: dict = defaultdict(list)
        if self._costflow_db is None:
            return dict(out)

        try:
            from costflow.db import ProjectBudgetVersionDAO
            from costflow.services.project_budget_projection import (
                budget_rows_by_project_and_code,
            )

            idx = getattr(self, "_costflow_cost_codes", None)
            dao = ProjectBudgetVersionDAO(self._costflow_db)
            pids = [str(p) for p in (project_ids or [])]
            # 修#9.2: version_override 为空时一次批量取当前版本(替代逐 pid current_for_project
            # 的 N+1); version_override(后评估选特定历史版本)仍逐 pid get_version(通常单项目)。
            current_by_pid = {} if version_override else dao.current_for_projects("local", pids)
            versions = []
            for pid in pids:
                if version_override:
                    ver = dao.get_version("local", pid, str(version_override))
                else:
                    ver = current_by_pid.get(pid)
                if ver is None or int(ver["is_deleted"] or 0):
                    continue
                versions.append(ver)

            def _resolve(combined):
                if idx is None:
                    return combined
                entry = idx.get(combined)
                return entry.code if entry is not None else combined

            by_project = budget_rows_by_project_and_code(
                versions,
                resolve_cost_code=_resolve,
            )
            for pid in pids:
                for code, rows in by_project.get(pid, {}).items():
                    out[code].extend(rows)
        except Exception as e:
            print(f"_v2_load_project_budgets_by_code warning: {e}")
        return dict(out)

    def _v2_budget_authoritative_totals(self, project_ids) -> dict:
        """Return detail-reconciled current budget totals by project."""
        pids = [str(value) for value in (project_ids or [])]
        out = {pid: 0.0 for pid in pids}
        if self._costflow_db is None:
            return out
        try:
            from costflow.db import ProjectBudgetVersionDAO
            from costflow.services.project_budget_projection import (
                budget_rows_by_project_and_code,
                reconciled_budget_allocation,
            )

            dao = ProjectBudgetVersionDAO(self._costflow_db)
            versions_by_pid = dao.current_for_projects("local", pids)
            versions = [versions_by_pid[pid] for pid in pids if pid in versions_by_pid]
            idx = getattr(self, "_costflow_cost_codes", None)

            def _resolve(combined):
                if idx is None:
                    return combined
                entry = idx.get(combined)
                return entry.code if entry is not None else combined

            rows_by_project = budget_rows_by_project_and_code(
                versions,
                resolve_cost_code=_resolve,
            )
            for pid, version in versions_by_pid.items():
                project_id = str(pid)
                allocation = reconciled_budget_allocation(
                    rows_by_project.get(project_id, {}),
                    authoritative_total=version["budget_amount"],
                )
                out[project_id] = allocation.authoritative_total
        except Exception as e:  # noqa: BLE001 — 取数失败不应中断渲染
            print(f"_v2_budget_authoritative_totals warning: {e}")
        return out

    def _v2_budget_grand_total(self, project_ids) -> float:
        """Return the sum of current budgets after detail reconciliation."""
        totals = self._v2_budget_authoritative_totals(project_ids)
        return round(sum(totals.values()), 2)

    def _v2_budget_total_by_project(self, project_ids) -> dict:
        """Return detail-reconciled current budget totals by project."""
        return self._v2_budget_authoritative_totals(project_ids)

    def _v2_valid_cost_codes(self) -> set:
        try:
            if self._costflow_cost_codes is None:
                from costflow.cost_code import load_cost_codes, seed_dict_if_empty

                if self._costflow_db is not None:
                    self._costflow_cost_codes = seed_dict_if_empty(
                        self._costflow_db, inputs_dir(self.script_dir())
                    )
                else:
                    self._costflow_cost_codes = load_cost_codes(inputs_dir(self.script_dir()))
            return {entry.code for entry in self._costflow_cost_codes.ordered if entry.code}
        except Exception:
            return set()

    def _v2_analysis_overrides(self) -> dict:
        self._v2_assert_local_analysis_authority_allowed(
            "read local analysis overrides"
        )
        try:
            scope_key = self._v2_active_scope_single_project_id()
            if not scope_key:
                scope_key = repr(getattr(self, "_nav_scope", None))
        except Exception:
            scope_key = ""
        return self._v2_cached_refresh_input(
            f"analysis_overrides:{scope_key}", self._v2_analysis_overrides_uncached
        )

    def _v2_analysis_overrides_uncached(self) -> dict:
        """两路合并: 新表 cloud_cost_code_overrides (当前 scope 单项目时, 含 lazy 迁移) 覆盖在
        旧 settings.analysis_overrides JSON blob (其它范围/历史数据) 之上。owner 2026-06-24 大改造:
        新表为权威源, 旧 blob 作过渡期兜底; M5 阶段彻底切干净。"""
        self._v2_assert_local_analysis_authority_allowed(
            "read uncached local analysis overrides"
        )
        if self._costflow_db is None:
            return {}
        merged: dict = {}
        # 1) 旧 blob 兜底 (跨项目/历史数据仍可见)
        try:
            import json as _json

            from costflow.db import SettingsDAO

            raw = SettingsDAO(self._costflow_db).get("analysis_overrides")
            data = _json.loads(raw) if raw else {}
            if isinstance(data, dict):
                merged.update(data)
        except Exception as e:
            print(f"_v2_analysis_overrides legacy warning: {e}")
        # 2) 新表覆盖 (单项目 scope 才有意义; 顺手触发 lazy 迁移)
        try:
            project_id = self._v2_active_scope_single_project_id()
            if project_id:
                service = self._v2_cost_code_override_service()
                if service is not None:
                    new = service.snapshot_overrides_for_project(
                        project_id,
                        legacy_analysis_overrides=merged if merged else None,
                    )
                    if isinstance(new, dict):
                        for k, v in new.items():
                            if isinstance(v, dict):
                                merged.setdefault(k, {}).update(v)
        except Exception as e:
            print(f"_v2_analysis_overrides new-table warning: {e}")
        return merged

    def _v2_save_analysis_override(self, row_id: str, col_key: str, value: str) -> None:
        self._v2_assert_local_analysis_authority_allowed(
            "write local analysis overrides"
        )
        if self._costflow_db is None:
            return
        try:
            import json as _json

            from costflow.db import SettingsDAO

            dao = SettingsDAO(self._costflow_db)
            raw = dao.get("analysis_overrides")
            data = _json.loads(raw) if raw else {}
            if not isinstance(data, dict):
                data = {}
            row = data.setdefault(str(row_id), {})
            row[str(col_key)] = str(value or "")
            dao.set("analysis_overrides", _json.dumps(data, ensure_ascii=False))
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=False)
        except Exception as e:
            print(f"_v2_save_analysis_override warning: {e}")

    def _v2_active_scope_single_project_id(self) -> str | None:
        """如果当前导航范围正好锁定到 1 个项目, 返回该 project_id; 否则 None。

        owner 2026-06-24 大改造科目码级覆盖需 project_id 维度持久化(避免跨项目串错)。
        典型场景: 用户在科目视角浏览某项目时手改某码 → 写入新表 cloud_cost_code_overrides。
        多项目 scope (全局或多选) 时无法唯一归属 → 回退旧 settings.analysis_overrides 兜底,
        过渡期保证不丢覆盖功能, M5 阶段彻底切到新表。"""
        try:
            scope = getattr(self, "_nav_scope", None)
            if scope is None:
                return None
            resolver = getattr(self, "_nav_resolve_project_ids", None)
            if resolver is None:
                return None
            ids = resolver(scope) or set()
            if len(ids) == 1:
                only = next(iter(ids))
                return str(only) if only else None
        except Exception:
            return None
        return None

    def _v2_assert_local_analysis_authority_allowed(self, operation: str) -> None:
        """Keep the legacy recovery/dev seam unreachable from shipping cloud UI."""
        authority_active = getattr(self, "_v2_cloud_authority_active", None)
        if not callable(authority_active) or not authority_active():
            return
        detail = (
            "Local analysis authority is disabled while cloud authority is active: "
            f"{str(operation or 'business access')}."
        )
        reject = getattr(self, "_v2_reject_local_business_authority", None)
        if callable(reject):
            reject(detail)
        raise RuntimeError(detail)

    def _v2_cost_code_override_service(self):
        """惰性初始化 CostCodeOverrideService 单例(与 main_window 同生命周期)。"""
        self._v2_assert_local_analysis_authority_allowed(
            "open local cost-code override service"
        )
        if self._costflow_db is None:
            return None
        svc = getattr(self, "_cost_code_override_service", None)
        if svc is not None:
            return svc
        try:
            from costflow.services.cost_code_override_service import CostCodeOverrideService

            def _enqueue(entity_type, entity_key, payload):
                try:
                    self._v2_enqueue_sync(entity_type, entity_key, payload)
                except Exception:
                    pass

            def _invalidate(namespace):
                try:
                    from costflow.services.cache_coordinator import CacheCoordinator

                    CacheCoordinator(self._costflow_db).invalidate(namespace)
                except Exception:
                    pass

            svc = CostCodeOverrideService(
                self._costflow_db,
                enqueue_sync=_enqueue,
                invalidate_cache=_invalidate,
            )
            self._cost_code_override_service = svc
            return svc
        except Exception as e:
            print(f"cost_code_override_service init warning: {e}")
            return None

    def _v2_save_cost_code_override(self, row_id: str, col_key: str, value: str) -> bool:
        """把科目视角的待发生/备注手改路由到项目×科目节点覆盖表。

        row_id 形如 ``cc-{code}``; col_key ∈ {subject_unincurred_dynamic_cost,
        subject_incurred_dynamic_cost, subject_unincurred_remark}。返回 True 表示已落新表;
        False 表示项目 scope 不唯一无法归属, 调用方应回退到 ``_v2_save_analysis_override``。

        L1/L2 均走单节点 ``set_leaf`` 写入；清空待发生会把当前节点持久化为
        数字 ``0`` 的人工锁（页面仍显示为空），不会恢复默认公式。
        控制器不枚举或删除祖先/后代锁，向上重算由共享科目计算函数负责。
        """
        self._v2_assert_local_analysis_authority_allowed(
            "write local cost-code override"
        )
        self._v2_last_cost_code_override_error = ""
        try:
            rid = str(row_id or "")
            if not rid.startswith("cc-"):
                self._v2_last_cost_code_override_error = "unsupported_target"
                return False
            cost_code = rid[3:]
            if not cost_code:
                self._v2_last_cost_code_override_error = "unsupported_target"
                return False
            field_map = {
                "subject_unincurred_dynamic_cost": "unincurred",
                "subject_incurred_dynamic_cost": "incurred",
                "subject_unincurred_remark": "unincurred_remark",
            }
            fk = field_map.get(str(col_key))
            if not fk:
                self._v2_last_cost_code_override_error = "unsupported_field"
                return False
            if fk == "unincurred":
                from costflow.cost_rollup import code_level

                if code_level(cost_code) not in {1, 2}:
                    self._v2_last_cost_code_override_error = "level_required"
                    return False
            project_id = self._v2_active_scope_single_project_id()
            if not project_id:
                self._v2_last_cost_code_override_error = "single_project_required"
                return False
            service = self._v2_cost_code_override_service()
            if service is None:
                self._v2_last_cost_code_override_error = "save_failed"
                return False
            user_id = ""
            try:
                user_id = self._current_user_id() or ""
            except Exception:
                pass
            service.set_leaf(
                project_id,
                cost_code,
                fk,
                value,
                user_id=user_id,
            )
            return True
        except Exception as e:
            self._v2_last_cost_code_override_error = "save_failed"
            print(f"_v2_save_cost_code_override warning: {e}")
            return False

