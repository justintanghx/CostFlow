"""Summary views, data imports, AI analysis and translation for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
``AnalysisMixin`` in, so every ``self`` reference resolves through the normal
MRO and runtime behavior is unchanged.

Worker threads (``AIAnalyzeWorker``/``TranslationWorker``/``DataSourceImportWorker``)
already live in ``costflow.workers``; service-layer modules are imported lazily
inside the methods.
"""

from __future__ import annotations

import os
import webbrowser
from datetime import datetime

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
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
from costflow.constants import (
    SOURCE_PAYMENT_LARK,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.paths import inputs_dir
from costflow.text_utils import clean_text
from costflow.workers import DataSourceImportWorker


class AnalysisMixin:
    """Cost summary home view, imports, AI analysis and translation glue."""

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
            ("project_info", "项目信息", "view.project_info"),
            ("project_budget", "项目预算", "view.project_budget"),
            ("flow", "流程视角", "view.flow"),
            ("contract_ledger", "合同台账", "view.contract_ledger"),
            ("off_process_cost", "无流程成本", "view.off_process_cost"),
            ("worker_roster", "工人名单", "view.worker_roster"),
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
        """启动时按 SettingsDAO 存的 ui_language 设界面语言(req#4); 缺省中文。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            from costflow.db import SettingsDAO
            from costflow.services.i18n import set_language

            set_language(SettingsDAO(db).get("ui_language", "zh") or "zh")
        except Exception as e:  # noqa: BLE001
            print(f"_v2_apply_saved_language warning: {e}")

    def _v2_toggle_language(self) -> None:
        """中⇄英 互切 → 存 SettingsDAO → 重译界面(req#4)。"""
        from costflow.services.i18n import translator

        lang = translator().toggle()
        db = getattr(self, "_costflow_db", None)
        if db is not None:
            try:
                from costflow.db import SettingsDAO

                SettingsDAO(db).set("ui_language", lang)
            except Exception as e:  # noqa: BLE001
                print(f"_v2_toggle_language warning: {e}")
        self._v2_retranslate_ui()

    def _v2_update_lang_button(self) -> None:
        btn = getattr(self, "_v2_lang_btn", None)
        if btn is None:
            return
        from costflow.services.i18n import is_english, t

        # 中文界面显示目标语言 EN；英文界面显示目标语言 Chinese，避免英语模式里残留中文。
        target = (
            t("common.lang_toggle_to_zh")
            if is_english()
            else t("common.lang_toggle_to_en")
        )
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
        from costflow.services.i18n import t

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
        from costflow.services.i18n import label as _lbl

        rb = getattr(self, "_v2_ribbon", None)
        if rb is not None and hasattr(rb, "retranslate"):
            try:
                rb.retranslate()
            except Exception as e:  # noqa: BLE001
                print(f"ribbon retranslate warning: {e}")
        for attr, zh in (
            ("btn_auto_excel", "自动读取 Lark&Ramp动态数据"),
            ("btn_refresh_lark_data", "从 Lark/Ramp 更新数据源"),
            ("btn_select_excel", "选择 Excel 文件"),
            ("btn_excel_help", "格式说明"),
            ("btn_info", "软件信息"),
            ("_v2_project_info_btn", "项目信息列 ▾"),
        ):
            b = getattr(self, attr, None)
            if b is not None:
                try:
                    b.setText(_lbl(zh))
                except Exception:  # noqa: BLE001
                    pass
        for attr, key in (
            ("btn_columns", "tb.data_columns"),
            ("btn_export_excel", "tb.export_excel"),
            ("btn_export_csv", "tb.export_csv"),
            ("btn_find", "tb.search_window"),
            ("btn_detach_table", "tb.detach_window"),
            ("btn_import_format_tb", "tb.import_help"),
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
            ("btn_import_format_tb", "tb.import_help.main_tip"),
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
            w = getattr(self, attr, None)
            if w is not None and hasattr(w, "retranslate"):
                try:
                    w.retranslate()
                except Exception as e:  # noqa: BLE001
                    print(f"{attr} retranslate warning: {e}")
        # 全量 app i18n: 兜底遍历所有顶层窗口/对话框/持久控件, 据挂钩存下的原文双向重译
        # (上面是逐一重设主窗 chrome; 这步覆盖一切经全局挂钩落地过的文本)。详见 services/uitext.py。
        try:
            from costflow.services.uitext import retranslate_tree

            retranslate_tree()
        except Exception as e:  # noqa: BLE001
            print(f"retranslate_tree warning: {e}")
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
        self._v2_refresh_grid()

    def _v2_clear_summary_display_filter(self) -> None:
        self._v2_apply_summary_display_filter(persist=True)

    def _v2_open_scoped_cost_owner_picker(self) -> None:
        self._v2_open_scoped_profile_picker("cost_owner")

    def _v2_open_scoped_project_type_picker(self) -> None:
        self._v2_open_scoped_profile_picker("project_type")

    def _v2_open_scoped_profile_picker(self, field_key: str) -> None:
        from costflow.services.i18n import label as _label, t

        scope_key = {
            "cost_owner": "nav.cost_owner",
            "project_type": "nav.project_type",
        }.get(field_key, "dlg.scoped.scope.project_id")
        title = t("dlg.scoped.picker.title").format(scope=t(scope_key))
        if self._costflow_db is None:
            QMessageBox.warning(self, title, _label("数据库未初始化。"))
            return
        rows = self._costflow_db.fetchall(
            f"""
            SELECT DISTINCT {field_key} AS value
            FROM cloud_project_profile
            WHERE org_id='local' AND is_deleted=0 AND COALESCE({field_key}, '') <> ''
            ORDER BY {field_key}
            """
        )
        values = [str(row["value"]) for row in rows if str(row["value"] or "").strip()]
        if not values:
            QMessageBox.information(self, title, "当前没有可选择的值。")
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
            from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService

            # Phase 1.5 权限闸: 用真实操作者(离线/未登录仍是 local=super_admin)。
            decision = PermissionService(self._costflow_db).check(
                self._current_user_id(),
                ACTION_EDIT_BUSINESS,
                scope={},
            )
            if decision.allowed:
                return True
            QMessageBox.warning(
                self, "成本汇总自定义列", f"当前用户无权限管理自定义列：\n{decision.reason}"
            )
            return False
        except Exception as e:
            QMessageBox.warning(self, "成本汇总自定义列", f"权限检查失败：\n{e}")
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
        hidden_keys = set(getattr(self, "_v2_hidden_keys", set()) or set())
        if hidden:
            hidden_keys.add(column_key)
        else:
            hidden_keys.discard(column_key)
        self._v2_hidden_keys = hidden_keys
        if hasattr(self, "_v2_remember_hidden_keys_for_mode"):
            self._v2_remember_hidden_keys_for_mode()
        if hasattr(self, "_v2_persist_hidden_keys"):
            self._v2_persist_hidden_keys()
        self._v2_refresh_grid()

    # ----- 一键隐藏非关键列 (动态成本大改造 M8 / 需求11) -----------------------
    def _v2_set_grid_column_hidden(self, column_key: str, hidden: bool) -> None:
        """通用: 设/清某列在当前视角的隐藏态(改 _v2_hidden_keys + 记忆 + 持久 + 刷新)。"""
        column_key = str(column_key or "").strip()
        if not column_key:
            return
        hidden_keys = set(getattr(self, "_v2_hidden_keys", set()) or set())
        if hidden:
            hidden_keys.add(column_key)
        else:
            hidden_keys.discard(column_key)
        self._v2_hidden_keys = hidden_keys
        if hasattr(self, "_v2_remember_hidden_keys_for_mode"):
            self._v2_remember_hidden_keys_for_mode()
        if hasattr(self, "_v2_persist_hidden_keys"):
            self._v2_persist_hidden_keys()
        self._v2_refresh_grid()

    def _v2_toggle_all_columns_hidden(self, mode) -> None:
        """顶行「隐藏/显示全部列」: 还有列可见→隐藏全部(保留首列防整表空); 否则全部显示。"""
        from costflow.views.grid_columns import visible_columns

        all_keys = [c.key for c in visible_columns(mode, hidden_keys=set())]
        hideable = all_keys[1:]  # 保留第一列, 避免一键隐藏后整表空白
        if not hideable:
            return
        hidden_keys = set(getattr(self, "_v2_hidden_keys", set()) or set())
        if all(k in hidden_keys for k in hideable):
            hidden_keys.difference_update(hideable)  # 当前全隐 → 全部显示
        else:
            hidden_keys.update(hideable)  # 否则 → 隐藏全部(除首列)
        self._v2_hidden_keys = hidden_keys
        if hasattr(self, "_v2_remember_hidden_keys_for_mode"):
            self._v2_remember_hidden_keys_for_mode()
        if hasattr(self, "_v2_persist_hidden_keys"):
            self._v2_persist_hidden_keys()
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
        top = QAction("显示全部列" if all_hidden else "隐藏全部列(除首列)", self, checkable=True)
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
            QMessageBox.warning(self, "插入列", "数据库未初始化。")
            return
        label, ok = QInputDialog.getText(self, "插入成本汇总自定义列", "列名称：")
        if not ok:
            return
        try:
            self._v2_add_cost_summary_custom_column(label)
        except Exception as e:
            QMessageBox.warning(self, "插入列", f"新增自定义列失败：\n{e}")

    def _v2_open_cost_summary_columns_manager(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, "成本汇总列管理", "数据库未初始化。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("管理成本汇总自定义列 / 列显示")
        dlg.resize(640, 460)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            "勾选表示显示自定义列；取消勾选表示隐藏。固定列请使用“列显示/隐藏”，固定列不能删除。"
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
                item.setToolTip("该自定义列已软删除；点击“恢复所选列”后重新出现在成本汇总。")
        layout.addWidget(items, 1)

        buttons = QHBoxLayout()
        btn_apply_visibility = QPushButton("应用显示/隐藏", dlg)
        btn_delete = QPushButton("删除所选列", dlg)
        btn_restore = QPushButton("恢复所选列", dlg)
        btn_close = QPushButton("关闭", dlg)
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
            self._v2_refresh_grid()

        def delete_selected() -> None:
            column_key = selected_column_key()
            if not column_key:
                QMessageBox.information(dlg, "删除自定义列", "请先选择一个自定义列。")
                return
            try:
                self._v2_soft_delete_cost_summary_custom_column(column_key)
                dlg.accept()
            except Exception as e:
                QMessageBox.warning(dlg, "删除自定义列", f"删除失败：\n{e}")

        def restore_selected() -> None:
            column_key = selected_column_key()
            if not column_key:
                QMessageBox.information(dlg, "恢复自定义列", "请先选择一个自定义列。")
                return
            try:
                self._v2_restore_cost_summary_custom_column(column_key)
                dlg.accept()
            except Exception as e:
                QMessageBox.warning(dlg, "恢复自定义列", f"恢复失败：\n{e}")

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
            from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService

            # Phase 1.5 权限闸: 用真实操作者(离线/未登录仍是 local=super_admin)。
            decision = PermissionService(self._costflow_db).check(
                self._current_user_id(),
                ACTION_EDIT_BUSINESS,
                scope={},
            )
            if decision.allowed:
                return True
            QMessageBox.warning(
                self, "项目信息自定义列", f"当前用户无权限管理自定义列：\n{decision.reason}"
            )
            return False
        except Exception as e:
            QMessageBox.warning(self, "项目信息自定义列", f"权限检查失败：\n{e}")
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
        hidden_keys = set(getattr(self, "_v2_hidden_keys", set()) or set())
        if hidden:
            hidden_keys.add(column_key)
        else:
            hidden_keys.discard(column_key)
        self._v2_hidden_keys = hidden_keys
        if hasattr(self, "_v2_remember_hidden_keys_for_mode"):
            self._v2_remember_hidden_keys_for_mode()
        if hasattr(self, "_v2_persist_hidden_keys"):
            self._v2_persist_hidden_keys()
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
            QMessageBox.warning(self, "插入列", "数据库未初始化。")
            return
        label, ok = QInputDialog.getText(self, "插入项目信息自定义列", "列名称：")
        if not ok:
            return
        try:
            self._v2_add_project_info_custom_column(label)
        except Exception as e:
            QMessageBox.warning(self, "插入列", f"新增自定义列失败：\n{e}")

    def _v2_open_project_info_columns_manager(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, "项目信息列管理", "数据库未初始化。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("管理项目信息自定义列 / 列显示")
        dlg.resize(640, 460)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            "勾选表示显示自定义列；取消勾选表示隐藏。固定列请使用“列显示/隐藏”，固定列不能删除。"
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
                item.setToolTip("该自定义列已软删除；点击“恢复所选列”后重新出现在项目信息表。")
        layout.addWidget(items, 1)

        buttons = QHBoxLayout()
        btn_apply_visibility = QPushButton("应用显示/隐藏", dlg)
        btn_delete = QPushButton("删除所选列", dlg)
        btn_restore = QPushButton("恢复所选列", dlg)
        btn_close = QPushButton("关闭", dlg)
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
            self._v2_refresh_grid()

        def delete_selected() -> None:
            column_key = selected_column_key()
            if not column_key:
                QMessageBox.information(dlg, "删除自定义列", "请先选择一个自定义列。")
                return
            try:
                self._v2_soft_delete_project_info_custom_column(column_key)
                dlg.accept()
            except Exception as e:
                QMessageBox.warning(dlg, "删除自定义列", f"删除失败：\n{e}")

        def restore_selected() -> None:
            column_key = selected_column_key()
            if not column_key:
                QMessageBox.information(dlg, "恢复自定义列", "请先选择一个自定义列。")
                return
            try:
                self._v2_restore_project_info_custom_column(column_key)
                dlg.accept()
            except Exception as e:
                QMessageBox.warning(dlg, "恢复自定义列", f"恢复失败：\n{e}")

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
        menu.addAction("插入项目信息自定义列…", self._v2_open_project_info_custom_column_dialog)
        menu.addAction("管理项目信息自定义列/列显示…", self._v2_open_project_info_columns_manager)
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
        self._v2_refresh_grid()

    def _v2_toggle_summary_project(self, value: str, checked: bool) -> None:
        selected = self._v2_load_summary_project_filter()
        if checked:
            selected.add(value)
        else:
            selected.discard(value)
        self._v2_summary_project_filter = selected
        self._v2_save_summary_project_filter()
        self._v2_cost_summary_cache = None
        self._v2_refresh_grid()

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
        if self._costflow_db is None:
            raise RuntimeError("数据库未初始化。")
        state = self._v2_load_summary_display_filter()
        rows = self._costflow_db.fetchall(
            """
            SELECT m.project_id, m.project_name, p.cost_owner, p.project_type
            FROM cloud_project_master m
            LEFT JOIN cloud_project_profile p
              ON p.org_id=m.org_id AND p.project_id=m.project_id AND p.is_deleted=0
            WHERE m.org_id='local' AND m.is_deleted=0
            ORDER BY COALESCE(p.cost_owner, ''), COALESCE(p.project_type, ''), m.project_id
            """
        )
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
        dlg.setWindowTitle("筛选汇总展示项目")
        dlg.setObjectName("summary_display_filter_dialog")
        dlg.resize(760, 620)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            "该筛选只控制当前成本汇总表展示哪些项目；不影响项目数据源筛选，也不打开独立窗口。"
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
            "成本经办人",
            owners,
            state.get("cost_owners") or set(),
            "summary_display_owner_list",
        )
        type_list = make_list(
            "项目类型",
            types,
            state.get("project_types") or set(),
            "summary_display_type_list",
        )
        project_values = [f"{row['project_id']} | {row['project_name'] or ''}" for row in rows]
        project_list = make_list(
            "点选多选项目",
            project_values,
            set(),
            "summary_display_project_list",
        )
        checked_project_ids = state.get("project_ids") or set()
        for idx in range(project_list.count()):
            item = project_list.item(idx)
            project_id = str(item.text().split("|", 1)[0]).strip()
            item.setData(Qt.ItemDataRole.UserRole, project_id)
            item.setCheckState(
                Qt.CheckState.Checked
                if project_id in checked_project_ids
                else Qt.CheckState.Unchecked
            )

        buttons = QHBoxLayout()
        btn_clear = QPushButton("清除筛选", dlg)
        btn_clear.setObjectName("summary_display_clear_btn")
        btn_cancel = QPushButton("取消", dlg)
        btn_cancel.setObjectName("summary_display_cancel_btn")
        btn_save = QPushButton("保存为个人视图并应用", dlg)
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
        try:
            dlg = self._v2_build_summary_display_filter_dialog()
        except RuntimeError as e:
            QMessageBox.warning(self, "筛选汇总展示项目", str(e))
            return
        dlg.exec()

    def _v2_on_toolbar_action(self, action_id: str, payload: dict):
        """Single fan-out for every TopToolbar emit. Keeps the main window
        free of one-off slots."""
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
                self, "Project 更新", "Project 表的自动更新将在后续版本接入，敬请期待。"
            )
            return

        # --- 导入格式说明(M9/R11: 「手动导入」整组菜单去重移除, 各表导入已在对应视角; 此处仅留格式说明) ---
        if action_id == "manual_import.format_help":
            try:
                from costflow.views.import_help_dialog import ImportHelpDialog

                ImportHelpDialog(self).exec()
            except Exception as e:
                print(f"ImportHelpDialog failed: {e}")
                self.show_excel_requirements()  # 兜底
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
                        "导出项目层级表",
                        "「按项目导出」是多 sheet 的 Excel 文件，CSV 不支持多 sheet。\n请改用 Excel。",
                    )
                    return
                self._v2_export_project_hierarchy(
                    "selected" if action_id.startswith("export.selected") else "all"
                )
                return
            self.export_data(mode)  # 导出当前显示页(所见即所得)
            return

        # --- 保存及同步 ---
        if action_id == "save.local":
            self._v2_save_local()
            if hasattr(self, "_v2_clear_imported_marks"):
                self._v2_clear_imported_marks()  # 条27: 保存后清除「本次导入」高亮
            return
        if action_id == "sync.upload":
            self._cloud_sync_action(direction="upload")
            return
        if action_id == "sync.pull":
            self._cloud_sync_action(direction="pull")
            return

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
        if action_id == "view.contract_ledger" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.CONTRACT_LEDGER)
            return
        if action_id == "view.off_process_cost" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.OFF_PROCESS_COST)
            return
        if action_id == "view.worker_roster" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.WORKER_ROSTER)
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
        if action_id == "edit.recalc":
            self._v2_force_recalc()
            return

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
            self._v2_hide_split_rows = True
            if self._v2_top_toolbar is not None and hasattr(
                self._v2_top_toolbar, "set_split_rows_hidden"
            ):
                self._v2_top_toolbar.set_split_rows_hidden(True)
            self._v2_refresh_grid()
            return
        if action_id == "splits.show":
            self._v2_hide_split_rows = False
            if self._v2_top_toolbar is not None and hasattr(
                self._v2_top_toolbar, "set_split_rows_hidden"
            ):
                self._v2_top_toolbar.set_split_rows_hidden(False)
            self._v2_refresh_grid()
            return
        if action_id == "splits.open_parents":
            self._v2_open_current_project_split_parents()
            return

        # --- AI / 翻译 ---
        if action_id == "ai.install_translation_model":
            self._v2_install_local_translation_model()
            return
        if action_id == "update.check":
            self._v2_manual_check_update()
            return
        if action_id == "translate.cell":
            self._v2_translate_selected_cells()
            return

        # --- 在线表格 (Phase 20) ---
        try:
            from costflow.services.embed_browser import ONLINE_LINKS
        except Exception:
            ONLINE_LINKS = {}
        if action_id in ONLINE_LINKS:
            try:
                webbrowser.open(ONLINE_LINKS[action_id][1])
            except Exception as e:
                QMessageBox.warning(self, "在线表格", f"无法打开链接：{e}")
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
        """第二批 ④: 主数据(标准项目/供应商)保存后自动重识别未识别叶子行。

        范围(owner 确认): 识别为空 / 无法对应 / 多义 的行重认; 已识别成功(有 id)或用户
        人工确认(state=user)的冻结、不被覆盖。不做整体重拆(符合稳定性原则),只就地更新
        识别结果并持久化 + 刷新所有视图。
        """
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        from PyQt6.QtWidgets import QApplication

        # 真实库上重识别未识别叶子可能要几秒(同步) → 等待光标, 避免看起来像卡死。
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            from costflow.db import FlowTransactionDAO
            from costflow.master_data_sync import rerecognize_unmatched_vendors

            # 1) 用最新主数据重建索引(轻量; _v2_after_master_data_changed 已即时跑过一次让视图即现, 这里
            #    确保用最新索引重识别)。
            self._v2_reload_master_indexes()
            new_vendors = self._costflow_vendors

            # 2) 项目侧(重活): 重识别未识别叶子 → 增量持久化(故本方法防抖跑)。
            engine = getattr(self, "_costflow_split_engine", None)
            changed_pids = []
            if engine is not None:
                changed_pids = engine.rerecognize_unmatched()
                if changed_pids:
                    self._v2_persist_split_records(changed_pids)

            # 3) 供应商侧: 重识别未识别/孤儿流程 → 更新内存 derived + 落库。
            # 传入 valid_vendor_ids 以识别"指向已删供应商"的孤儿行(① 动态识别)。
            valid_vids = {str(v.vendor_id) for v in getattr(new_vendors, "all", []) if v.vendor_id}
            changed_recs = rerecognize_unmatched_vendors(
                getattr(self, "_costflow_records", None),
                self._v2_vendor_resolver(),
                valid_vendor_ids=valid_vids,
            )
            if changed_recs:
                dao = FlowTransactionDAO(db)
                with db.transaction():
                    for rec in changed_recs:
                        rk = getattr(rec, "record_key", "") or ""
                        d = getattr(rec, "derived", None) or {}
                        if not rk:
                            continue
                        dao.update_vendor_recognition(
                            rk,
                            vendor_id=d.get("recognized_vendor_id", ""),
                            vendor_name=d.get("recognized_vendor_name", ""),
                            state=d.get("recognized_vendor_state", ""),
                            method="auto",
                            score=1.0,
                        )

            # 4) 更新项目筛选候选池 + 重算筛选状态，保持以下三者一致:
            #    _v2_record_recognized_filter_text / _v2_filtered_ids / hide_split_ids
            # 直接调 _v2_refresh_all_views 会导致 _v2_compute_project_hide_ids 用
            # 最新识别状态隐藏行，但 _v2_filtered_ids 仍是旧快照 → record 在视图里
            # 但叶子行全被 hide_split_ids 隐藏 → 行"消失"(② 根因)。
            # 正确做法: 先更新候选池(含 rec_text 映射), 再重应用筛选让两个快照一致。
            if hasattr(self, "_refresh_project_filter_candidates"):
                self._refresh_project_filter_candidates()
            if hasattr(self, "_v2_apply_filters"):
                self._v2_apply_filters(immediate=True)
            print(
                f"④ 自动重识别: 项目 {len(changed_pids)} 条记录, "
                f"收款单位 {len(changed_recs)} 条流程"
            )
        except Exception as e:  # noqa: BLE001 — 重识别失败不应阻断保存
            print(f"_v2_rerecognize_after_master_change warning: {e}")
        finally:
            QApplication.restoreOverrideCursor()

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
            if self._v2_view_mode == ViewMode.WORKER_ROSTER:
                return "worker"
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
        if kind == "worker":
            self._v2_worker_add_row()
            return
        if kind == "off_process":
            self._v2_scroll_to_add_row()  # 末尾空白行直接录入, 不弹窗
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
        title = "新增标准项目"
        rows = list(dao.list_projects(LOCAL_ORG_ID))
        existing_ids = {str(r["project_id"]) for r in rows}
        existing_names = [str(r["project_name"] or "") for r in rows]
        new_id, ok = QInputDialog.getText(self, title, "项目编号：")
        if not ok:
            return
        new_id = str(new_id or "").strip()
        if not new_id:
            QMessageBox.warning(self, title, "项目编号不能为空。")
            return
        if new_id in existing_ids:
            QMessageBox.warning(self, title, f"项目编号「{new_id}」已存在。")
            return
        new_name, ok = QInputDialog.getText(self, title, "项目名称：")
        if not ok:
            return
        new_name = str(new_name or "").strip()
        if name_conflict(new_name, existing_names):
            QMessageBox.warning(self, title, f"已存在同名「{new_name}」，名称必须唯一。")
            return
        try:
            dao.upsert_project(LOCAL_ORG_ID, new_id, new_name, "")  # 默认顶层(非子行)
        except Exception as e:
            QMessageBox.warning(self, title, f"新增失败：\n{e}")
            return
        self._v2_enqueue_sync(  # M4.1d
            "project_master", new_id, {"org_id": "local", "project_id": new_id}
        )
        self._v2_after_master_data_changed()

    def _v2_master_delete_selected(self) -> None:
        """删除当前选中的标准项目 / 标准供应商行(软删除); 「无法对应」/「空」行不可删。"""
        if not self._v2_guard_edit("删除选中行"):
            return
        kind = self._v2_master_view_kind()
        if kind == "cost_code_dict":
            self._v2_dict_delete_selected()
            return
        if kind == "contract_ledger":
            self._v2_ledger_delete_selected()
            return
        if kind == "worker":
            self._v2_worker_delete_selected()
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
                "删除选中行",
                "请先选中要删除的标准项目 / 标准供应商行(「无法对应」/「空收款单位」行不可删)。",
            )
            return
        label = "标准项目" if kind == "project" else "标准供应商"
        if (
            QMessageBox.question(self, "删除选中行", f"确认删除 {len(ids)} 个{label}？")
            != QMessageBox.StandardButton.Yes
        ):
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
            QMessageBox.warning(self, "删除选中行", f"删除失败：\n{e}")
            return
        self._v2_after_master_data_changed()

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
            title = "本项目修改记录" if initial_pid else "修改记录"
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

            QMessageBox.warning(self, "修改记录", f"打开失败：\n{e}")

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
                QMessageBox.information(self, "管理日志", "仅管理员可查看管理日志。")
                return
            from costflow.db import ChangeLogDAO
            from costflow.views.change_log_dialog import ChangeLogDialog

            records = ChangeLogDAO(self._costflow_db).list_global(limit=500, kind="admin")
            records = self._v2_humanize_change_records(records)
            ChangeLogDialog(records, title="管理日志", on_restore=None, parent=self).exec()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "管理日志", f"打开失败：\n{e}")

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
            WorkerRosterDAO,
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
                    "恢复",
                    f"无法恢复：已存在同名「{name}」。请先给冲突项改名或删除后再恢复。",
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
            elif et == "worker":
                WorkerRosterDAO(self._costflow_db).restore(LOCAL_ORG_ID, key)
                self._v2_enqueue_sync("worker_master", key, {"org_id": "local", "id": key})  # M4.1d
            elif et == "split_row":
                payload = rec.get("payload") or {}
                snap = payload.get("rows") or []
                eng = getattr(self, "_costflow_split_engine", None)
                if eng is None or not snap:
                    QMessageBox.information(
                        self, "恢复", "无法恢复该拆分行(快照为空或引擎不可用)。"
                    )
                    return
                affected = eng.restore_rows(snap)  # is_user_modified=1 防重拆再删
                self._v2_persist_split_records(affected)
            else:
                QMessageBox.information(self, "恢复", "该类型暂不支持一键恢复。")
                return
            log.log_restore(audit_id, restored_by=self._v2_current_author())
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "恢复", f"恢复失败：\n{e}")
            return
        # 刷新: 科目释义影响识别→重建 index; 合同/工人/拆分行→联动重算; 项目/供应商→主数据刷新。
        if et == "cost_code":
            self._v2_reload_cost_code_index()
        elif et in ("contract", "worker", "split_row"):
            self._v2_recalc_and_refresh()
        else:
            self._v2_after_master_data_changed()
        QMessageBox.information(self, "恢复", "已恢复。")

    def _v2_ledger_add_contract(self) -> None:
        """合同台账新增一份**空**合同(Excel 式: 不弹窗, 直接在台账末尾插入一行空合同, 用户逐格
        填/选 合同范围/项目名称(多选)/供应商/金额)。填好合同范围+项目名称后软件自动按
        项目×合同范围识别码 拆分明细。"""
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
        # 显式 uuid id: 每次新增都是独立新合同(空内容 stable-id 会撞号→第二次新增覆盖第一条)。
        new_cid = uuid.uuid4().hex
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

    def _v2_import_contract_ledger(self) -> None:
        """合同台账导入(owner #1): 识别 sheet+列(识别不到让用户选/匹配)→ 追加/覆盖 → upsert
        合同头 → M1 识别管线自动按 项目×合同范围 拆分码。导入文件只含合同头。"""
        if self._costflow_db is None:
            return
        from costflow.services.permissions import ACTION_IMPORT_CONTRACT_LEDGER

        if not self._v2_guard_import(ACTION_IMPORT_CONTRACT_LEDGER, "合同台账导入"):
            return
        import json

        from PyQt6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMessageBox

        from costflow.db import ContractLedgerDAO
        from costflow.services.contract_ledger_import import (
            REQUIRED_FIELDS,
            award_label,
            detect_contract_columns,
            detect_header_row,
            detect_parent_items_columns,
            parse_contract_rows,
            resolve_amount,
            resolve_award_category,
            resolve_vendor,
        )

        path, _ = QFileDialog.getOpenFileName(
            self, "选择合同台账 Excel", self.script_dir(), "Excel (*.xlsx *.xlsm *.xls)"
        )
        if not path:
            return
        try:
            from costflow.services.excel_safe_read import safe_load_workbook

            wb = safe_load_workbook(path, data_only=True)
        except Exception as e:
            QMessageBox.warning(self, "合同台账导入", f"无法打开 Excel:\n{e}")
            return
        names = wb.sheetnames
        if not names:
            QMessageBox.information(self, "合同台账导入", "工作簿没有工作表。")
            return
        if len(names) == 1:
            sheet_name = names[0]
        else:
            sheet_name, ok = QInputDialog.getItem(
                self, "选择工作表", "该工作簿有多个工作表, 请选择合同台账所在表:", names, 0, False
            )
            if not ok:
                return
        ws = wb[sheet_name]
        values = [[c.value for c in row] for row in ws.iter_rows()]
        if not values:
            QMessageBox.information(self, "合同台账导入", "该工作表是空的。")
            return
        header_idx = detect_header_row(values)
        colmap = detect_contract_columns(values[header_idx])
        if not all(f in colmap for f in REQUIRED_FIELDS):
            from costflow.views.column_mapping_dialog import ColumnMappingDialog, TargetSpec

            src_cols = [str(v).strip() for v in values[header_idx] if str(v or "").strip()]
            targets = [
                TargetSpec("project", "项目名称"),
                TargetSpec("scope", "合同范围", required=True),
                TargetSpec("vendor", "供应商名称", required=True),
                TargetSpec("method", "承包方式"),
                TargetSpec("final_price", "Final Contract Price", hint="非空时以它为准"),
                TargetSpec("proposal_amount", "Proposal Amount", hint="Final 为空时用它"),
                TargetSpec("award_status", "投标状态 Award Status", hint="AL homes: 文字状态"),
                TargetSpec("awarded_flag", "Awarded (1/0)", hint="Apex: 1=中标旗标"),
                TargetSpec("awarded_bidder", "Awarded Bidder", hint="Apex: 中标供应商"),
                TargetSpec("signed_date", "报价/签订日期"),
                TargetSpec("preview_link", "预览链接", hint="可点开的合同预览网址"),
                TargetSpec("download_link", "下载链接", hint="可点开的合同下载网址"),
                TargetSpec("remark", "备注"),
            ]
            dlg = ColumnMappingDialog(src_cols, targets, title="合同台账列匹配", parent=self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            name_to_idx = {str(v).strip(): i for i, v in enumerate(values[header_idx])}
            colmap = {k: name_to_idx[v] for k, v in dlg.selection().items() if v in name_to_idx}
        parent_cols = detect_parent_items_columns(values[header_idx])  # owner #9 父供应商列
        rows = parse_contract_rows(values, header_idx, colmap, parent_cols)
        if not rows:
            QMessageBox.information(self, "合同台账导入", "未在该表里解析到任何合同行。")
            return
        # 条2: 识别格式 —— AL homes(文字状态) vs Apex Home(Awarded 1/0 + Awarded Bidder)。
        fmt = (
            "apex_home" if ("awarded_flag" in colmap and "awarded_bidder" in colmap) else "al_homes"
        )
        # owner #6/条2: 有投标状态(任一格式) → 让用户选导入范围(未中标一律不导入)。
        has_award = fmt == "apex_home" or "award_status" in colmap
        only_won = False
        if has_award:
            abox = QMessageBox(self)
            abox.setWindowTitle("投标状态")
            abox.setText("导入哪些投标状态的合同?\n\n（未中标 Awarded to Other Bidder 一律不导入）")
            won_btn = abox.addButton("只导入中标", QMessageBox.ButtonRole.AcceptRole)
            both_btn = abox.addButton("中标 + 在投标中", QMessageBox.ButtonRole.AcceptRole)
            abox.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            abox.exec()
            ac = abox.clickedButton()
            if ac not in (won_btn, both_btn):
                return
            only_won = ac is won_btn
        box = QMessageBox(self)
        box.setWindowTitle("导入方式")
        box.setText("如何导入合同台账?\n\n追加: 在现有合同后新增\n覆盖: 先软删现有全部合同再导入")
        append_btn = box.addButton("追加", QMessageBox.ButtonRole.AcceptRole)
        replace_btn = box.addButton("覆盖", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (append_btn, replace_btn):
            return
        dao = ContractLedgerDAO(self._costflow_db)
        # owner #8: 用与流程识别同一套 ProjectResolver 把原始项目名解析成「标准项目名」, 才能与流程
        # 的 recognized_project_name 对上(流程归属/科目挂接都按标准名)。按原名缓存避免重复解析。
        resolver = self._v2_project_resolver() if hasattr(self, "_v2_project_resolver") else None
        index = getattr(self, "_costflow_cost_codes", None)
        from costflow.services.budget_recognition import recognize_contract_scope
        from costflow.services.contract_ledger_split import rebuild_contract_lines

        std_cache: dict = {}

        def _std_project(raw: str) -> str:
            raw = str(raw or "").strip()
            if not raw:
                return ""
            if raw in std_cache:
                return std_cache[raw]
            std = raw
            if resolver is not None:
                try:
                    resn = resolver.resolve_token(raw)
                    std = getattr(resn, "project_name", "") or raw
                except Exception:
                    std = raw
            std_cache[raw] = std
            return std

        if clicked is replace_btn:
            for c, _lines in dao.list_with_lines("local"):
                dao.soft_delete_contract("local", str(c["id"]))
                self._v2_enqueue_contract_sync(
                    str(c["id"])
                )  # M4.1c: 覆盖导入软删旧合同 → 推 tombstone
        n = 0
        affected: set[str] = set()
        touched_cids: list[str] = []  # 条27: 本次导入的合同 id
        for rec in rows:
            cat = resolve_award_category(rec, fmt) if has_award else "unknown"
            if has_award:
                if cat == "lost":
                    continue  # 未中标永不导入
                if only_won and cat != "won":
                    continue
                if not only_won and cat not in ("won", "reviewing"):
                    continue
            pname = rec.get("project") or ""
            # owner 2026-06-21: 支持一个合同涉及**多项目** —— 与界面同约定用 "|" 分隔多个项目名(**不拆逗号**:
            # 项目名本身含逗号, 如 "560 Madrone Ave, Sunnyvale, CA 94085")。各自归一标准名(识别不出按原名,
            # owner #8), 去重保序; 合同头存第一项(与界面 pids[0] 一致), raw_json 存全部; 明细按 项目 × 识别
            # 码交叉拆分(rebuild_contract_lines), 每条明细落各自 project_id。单项目(无 "|")→ 一项, 行为不变。
            stds: list[str] = []
            for _pt in str(pname).split("|"):
                _s = _std_project(_pt.strip())
                if _s and _s not in stds:
                    stds.append(_s)
            std = stds[0] if stds else ""
            if pname:
                affected.add(pname)
            scope = rec.get("scope") or ""
            vendor_name = resolve_vendor(rec)
            amount = resolve_amount(rec)  # owner #7 Final Price 优先
            # 不传 contract_id → upsert_contract 按内容(项目+范围+供应商+金额)算**确定性** id:
            # 重导同一份合同表 / 别台机各自导入 → 算出同 id → ON CONFLICT UPSERT 到同一行, 不再生成孪生(幂等)。
            cid = dao.upsert_contract(
                "local",
                contract_name=scope,
                vendor_name=vendor_name,
                contract_amount=amount,
                signed_date=rec.get("signed_date") or "",
                contracting_method=rec.get("method") or "",
                remark=rec.get("remark") or "",
                project_id=std,
                award_status=award_label(cat) if has_award else "",
                preview_url=rec.get("preview_link") or "",  # owner 2026-06-27: 链接两列(空白保留)
                download_url=rec.get("download_link") or "",
                raw_json=json.dumps({"project_ids": stds}, ensure_ascii=False),
            )
            # owner #2: 导入即按「合同范围」识别 Cost Code, 与标准项目交叉生成拆分明细(金额平均)。
            codes = [
                c for c, _ in (recognize_contract_scope(scope, index) if index is not None else [])
            ]
            existing_lines = []
            for ln in dao.lines_for(str(cid), include_deleted=True):
                try:
                    user_edited = bool(json.loads(ln["raw_json"] or "{}").get("user_edited"))
                except (ValueError, TypeError, AttributeError):
                    user_edited = False
                existing_lines.append(
                    {
                        "id": str(ln["id"]),
                        "project_id": str(ln["project_id"] or ""),
                        "scope_cost_code": str(ln["scope_cost_code"] or ""),
                        "split_amount": ln["split_amount"],
                        "user_edited": user_edited,
                        "is_deleted": bool(ln["is_deleted"]),
                    }
                )
            allow_auto_lines = bool(
                stds and str(scope or "").strip() and str(vendor_name or "").strip()
            )
            specs = rebuild_contract_lines(
                stds, codes, amount, existing_lines, allow_auto=allow_auto_lines
            )
            keep_ids = {s.line_id for s in specs if s.line_id}
            for ln in existing_lines:
                if (
                    not ln.get("user_edited")
                    and not ln.get("is_deleted")
                    and str(ln.get("id") or "") not in keep_ids
                ):
                    dao.soft_delete_line("local", str(ln.get("id") or ""))
            for s in specs:
                dao.upsert_line(
                    "local",
                    cid,
                    line_id=(s.line_id or None),
                    scope_cost_code=s.scope_cost_code,
                    split_amount=s.split_amount,
                    project_id=s.project_id,
                    raw_json=json.dumps({"user_edited": bool(s.user_edited)}),
                )
            touched_cids.append(str(cid))
            n += 1
        for c in touched_cids:
            self._v2_enqueue_contract_sync(c)  # M4.1c: 导入的合同 + 其明细一起入队
        if hasattr(self, "_v2_mark_imported"):
            self._v2_mark_imported("contract_ledger", touched_cids)  # 条27: 高亮到保存
        self._v2_recalc_and_refresh()  # 联动刷新(R10); 合同匹配缓存已在此置空, 下次 build 重匹配
        verb = "覆盖导入" if clicked is replace_btn else "追加"
        msg = f"{verb}完成: 合同 {n} 份。"
        if clicked is append_btn and affected:
            preview = "、".join(sorted(affected)[:5])
            more = f" 等 {len(affected)} 个项目" if len(affected) > 5 else ""
            msg += f"\n涉及项目: {preview}{more}。"
        QMessageBox.information(self, "合同台账导入", msg)
        # ★Bug1 修改记录补漏(owner 2026-06-24): 一次导入 = 一条汇总「修改记录」(行数+文件名), 不淹账本。
        import os as _os

        self._v2_log_bulk_import(
            entity_type="contract_line",
            row_count=n,
            file_name=_os.path.basename(path or ""),
            view_label="合同台账导入",
            label=f"{verb} 合同台账·{n} 份",
        )

    def _v2_import_project_areas(self) -> None:
        """项目面积导入(owner #2 / M8): 解析竖排面积表 → 按地块名匹配系统项目 → 写
        ProjectProfile 面积字段(地块/主屋/一层/二层/车库/ADU 面积)。识别不到列让用户匹配。"""
        if self._costflow_db is None:
            return
        from costflow.services.permissions import ACTION_IMPORT_PROJECT_AREA

        if not self._v2_guard_import(ACTION_IMPORT_PROJECT_AREA, "项目面积导入"):
            return
        from PyQt6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMessageBox

        from costflow.db import MasterDataMirrorDAO
        from costflow.services.project_area_import import detect_area_columns, parse_area_rows
        from costflow.services.project_views import ProjectProfileService

        path, _ = QFileDialog.getOpenFileName(
            self, "选择面积表 Excel", self.script_dir(), "Excel (*.xlsx *.xlsm *.xls)"
        )
        if not path:
            return
        try:
            from costflow.services.excel_safe_read import safe_load_workbook

            wb = safe_load_workbook(path, data_only=True)
        except Exception as e:
            QMessageBox.warning(self, "面积导入", f"无法打开 Excel:\n{e}")
            return
        names = wb.sheetnames
        if not names:
            QMessageBox.information(self, "面积导入", "工作簿没有工作表。")
            return
        if len(names) == 1:
            sheet_name = names[0]
        else:
            sheet_name, ok = QInputDialog.getItem(
                self, "选择工作表", "请选择面积表所在工作表:", names, 0, False
            )
            if not ok:
                return
        ws = wb[sheet_name]
        values = [[c.value for c in row] for row in ws.iter_rows()]
        if not values:
            QMessageBox.information(self, "面积导入", "该工作表是空的。")
            return
        header = values[0]
        cols = detect_area_columns(header)
        if not all(k in cols for k in ("name", "value", "project")):
            from costflow.views.column_mapping_dialog import ColumnMappingDialog, TargetSpec

            src = [str(v).strip() for v in header if str(v or "").strip()]
            targets = [
                TargetSpec(
                    "name", "属性名列", required=True, hint="如 Lot Size / Main House Living Area"
                ),
                TargetSpec("value", "数值列", required=True, hint="面积数值, 如 Notes"),
                TargetSpec(
                    "project", "项目名列", required=True, hint="如 Project(用于匹配标准项目)"
                ),
            ]
            dlg = ColumnMappingDialog(src, targets, title="面积表列匹配", parent=self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            n2i = {str(v).strip(): i for i, v in enumerate(header)}
            cols = {k: n2i[v] for k, v in dlg.selection().items() if v in n2i}
            if not all(k in cols for k in ("name", "value", "project")):
                return
        by_project = parse_area_rows(values, cols["name"], cols["value"], cols["project"])
        if not by_project:
            QMessageBox.information(
                self,
                "面积导入",
                "未解析到面积数据。请确认属性名如 Lot Size / Main House Living Area / ADU / "
                "First Floor / Second Floor / Garage / Construction Type / Zone。",
            )
            return
        projects = [
            (str(r["project_id"]), str(r["project_name"] or "").strip())
            for r in MasterDataMirrorDAO(self._costflow_db).list_projects("local")
        ]
        by_name = {nm.casefold(): pid for pid, nm in projects if nm}
        svc = ProjectProfileService(self._costflow_db)
        matched, unmatched = 0, []
        touched_pids: list[str] = []
        for lot, fields in by_project.items():
            key = lot.casefold().strip()
            pid = by_name.get(key)
            if pid is None:  # 退而求其次: 包含匹配
                for nm_cf, p in by_name.items():
                    if key and (key in nm_cf or nm_cf in key):
                        pid = p
                        break
            if pid is None:
                unmatched.append(lot)
                continue
            for fk, val in fields.items():
                try:
                    svc.update_field(pid, fk, val, source_window="project_info")
                except Exception as e:  # noqa: BLE001
                    print(f"area import field warning ({fk}): {e}")
            matched += 1
            touched_pids.append(pid)
        for pid in dict.fromkeys(touched_pids):  # M4.1d: 面积写入 project_profile → 入队
            self._v2_enqueue_sync("project_profile", pid, {"org_id": "local", "project_id": pid})
        if hasattr(self, "_v2_refresh_all_views"):
            try:
                self._v2_refresh_all_views()
            except Exception:
                pass
        msg = f"面积导入完成: 匹配并更新 {matched} 个地块/项目。"
        if unmatched:
            preview = "、".join(unmatched[:5])
            more = f" 等 {len(unmatched)} 个" if len(unmatched) > 5 else ""
            msg += f"\n未匹配到系统项目: {preview}{more}。"
        QMessageBox.information(self, "面积导入", msg)

    def _v2_import_vendor_scope(self) -> None:
        """供应商承包范围导入(R3 / owner #5): 工作簿含 供应商名单列 + 承包范围列, 按供应商名匹配
        写 vendor scope_of_work。识别不到列让用户匹配。"""
        if self._costflow_db is None:
            return
        from costflow.services.permissions import ACTION_IMPORT_CONTRACT_SCOPE

        if not self._v2_guard_import(ACTION_IMPORT_CONTRACT_SCOPE, "承包范围导入"):
            return
        from PyQt6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMessageBox

        from costflow.db import MasterDataMirrorDAO

        path, _ = QFileDialog.getOpenFileName(
            self, "选择承包范围 Excel", self.script_dir(), "Excel (*.xlsx *.xlsm *.xls)"
        )
        if not path:
            return
        try:
            from costflow.services.excel_safe_read import safe_load_workbook

            wb = safe_load_workbook(path, data_only=True)
        except Exception as e:
            QMessageBox.warning(self, "承包范围导入", f"无法打开 Excel:\n{e}")
            return
        names = wb.sheetnames
        if not names:
            QMessageBox.information(self, "承包范围导入", "工作簿没有工作表。")
            return
        if len(names) == 1:
            sheet_name = names[0]
        else:
            sheet_name, ok = QInputDialog.getItem(
                self, "选择工作表", "请选择承包范围所在工作表:", names, 0, False
            )
            if not ok:
                return
        ws = wb[sheet_name]
        values = [[c.value for c in row] for row in ws.iter_rows()]
        if not values:
            QMessageBox.information(self, "承包范围导入", "该工作表是空的。")
            return
        header = [str(v or "").strip() for v in values[0]]

        def _find(aliases):
            for i, h in enumerate(header):
                hl = h.casefold()
                if hl and any(a in hl for a in aliases):
                    return i
            return None

        vcol = _find(["供应商", "收款单位", "vendor", "contractor", "company", "供方"])
        scol = _find(["承包范围", "scope of work", "scope", "范围", "工种"])
        if vcol is None or scol is None:
            from costflow.views.column_mapping_dialog import ColumnMappingDialog, TargetSpec

            src = [h for h in header if h]
            dlg = ColumnMappingDialog(
                src,
                [
                    TargetSpec("vendor", "供应商名称列", required=True),
                    TargetSpec("scope", "承包范围列", required=True),
                ],
                title="承包范围列匹配",
                parent=self,
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            n2i = {h: i for i, h in enumerate(header)}
            sel = dlg.selection()
            vcol = n2i.get(sel.get("vendor", ""))
            scol = n2i.get(sel.get("scope", ""))
            if vcol is None or scol is None:
                return
        dao = MasterDataMirrorDAO(self._costflow_db)
        # 条4: 旧版只精确匹配(几百行只进 25 个)。改为 精确 → 模糊(VendorIndex) → 都不中则自动新增供应商。
        from costflow.db import _normalize_master_name
        from costflow.project_map import Vendor
        from costflow.services.vendor_scope_import import plan_vendor_scope_import

        vendors = [
            Vendor(vendor_id=str(v["vendor_id"]), name=str(v["vendor_name"] or ""))
            for v in dao.list_vendors("local")
        ]
        pairs: list[tuple[str, str]] = []
        for r in range(1, len(values)):
            row = values[r]
            vname = str(row[vcol]).strip() if vcol < len(row) and row[vcol] is not None else ""
            scope = str(row[scol]).strip() if scol < len(row) and row[scol] is not None else ""
            if vname and scope:
                pairs.append((vname, scope))
        plan = plan_vendor_scope_import(pairs, vendors, new_vendor_id=_normalize_master_name)
        touched_vids: list[str] = []
        try:
            for vid, name in plan.new_vendors:
                dao.upsert_vendor("local", vid, name, source="import")  # 条4: 自动新增供应商
            for a in plan.assignments:
                dao.set_vendor_scope("local", a.vendor_id, a.scope)
                touched_vids.append(a.vendor_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "承包范围导入", f"写入失败:\n{e}")
            return
        for vid in dict.fromkeys([v for v, _ in plan.new_vendors] + touched_vids):  # M4.1d
            self._v2_enqueue_sync("vendor_master", vid, {"org_id": "local", "vendor_id": vid})
        if hasattr(self, "_v2_mark_imported"):
            self._v2_mark_imported("vendor", touched_vids)  # 条27: 高亮新导入/新增行, 持续到保存
        if hasattr(self, "_v2_refresh_all_views"):
            try:
                self._v2_refresh_all_views()
            except Exception:
                pass
        msg = (
            f"承包范围导入完成: 精确匹配 {plan.n_exact} 个、模糊匹配 {plan.n_fuzzy} 个、"
            f"自动新增供应商 {plan.n_new} 个。"
        )
        if plan.ambiguous:
            uniq = list(dict.fromkeys(plan.ambiguous))
            preview = "、".join(uniq[:5])
            more = f" 等 {len(uniq)} 个" if len(uniq) > 5 else ""
            msg += f"\n有多个相近供应商、无法确定(已跳过, 请手动核对): {preview}{more}。"
        QMessageBox.information(self, "承包范围导入", msg)

    def _v2_ledger_delete_selected(self) -> None:
        """删除当前选中的合同(含其全部 Cost Code 明细, 软删)。"""
        if self._costflow_db is None or self._v2_dyn_grid is None:
            return
        from PyQt6.QtWidgets import QMessageBox

        from costflow.db import ContractLedgerDAO

        model = self._v2_dyn_grid.grid_model()
        all_rows = model.rows() if model is not None else []
        sel = sorted({ix.row() for ix in self._v2_dyn_grid.selectionModel().selectedIndexes()})
        cids: list[str] = []
        clabels: dict[str, str] = {}
        cprojs: dict[str, str] = {}
        for i in sel:
            if 0 <= i < len(all_rows):
                r = all_rows[i]
                cid = str(r.raw_cells.get("contract_id") or "")
                if cid:
                    cids.append(cid)
                    clabels[cid] = str(
                        r.cells.get("contract_name") or r.raw_cells.get("contract_name") or cid
                    )
                    cprojs[cid] = str(r.raw_cells.get("project_id") or "")
        cids = [c for c in dict.fromkeys(cids) if c]
        if not cids:
            QMessageBox.information(self, "删除选中行", "请先选中要删除的合同行。")
            return
        if (
            QMessageBox.question(self, "删除选中行", f"确认删除 {len(cids)} 份合同(含其明细)？")
            != QMessageBox.StandardButton.Yes
        ):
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
            QMessageBox.warning(self, "删除选中行", f"删除失败：\n{e}")
            return
        self._v2_recalc_and_refresh()  # R10

    def _v2_worker_add_row(self) -> None:
        """条8: 工人名单改「直接在表里末尾空白行新增」(去弹窗): 滚动到末尾空白「新增工人」行,
        逐格填 姓名/工种 即新建(工种自动识别 Cost Code, 可在表里改)。

        一名工人多工种 = 多行(在末尾空白行再填一次, 姓名相同、换工种)。已申请支付金额流程实时算。"""
        self._v2_scroll_to_add_row()

    def _v2_worker_delete_selected(self) -> None:
        """删除当前选中的工人行(软删)。"""
        if self._costflow_db is None or self._v2_dyn_grid is None:
            return
        from PyQt6.QtWidgets import QMessageBox

        from costflow.db import WorkerRosterDAO

        model = self._v2_dyn_grid.grid_model()
        all_rows = model.rows() if model is not None else []
        sel = sorted({ix.row() for ix in self._v2_dyn_grid.selectionModel().selectedIndexes()})
        wids: list[str] = []
        wlabels: dict[str, str] = {}
        for i in sel:
            if 0 <= i < len(all_rows):
                r = all_rows[i]
                wid = str(r.raw_cells.get("worker_id") or "")
                if wid:
                    wids.append(wid)
                    wlabels[wid] = str(r.cells.get("wk_name") or r.cells.get("worker_name") or wid)
        wids = [w for w in dict.fromkeys(wids) if w]
        if not wids:
            QMessageBox.information(self, "删除选中行", "请先选中要删除的工人行。")
            return
        if (
            QMessageBox.question(self, "删除选中行", f"确认删除 {len(wids)} 名工人？")
            != QMessageBox.StandardButton.Yes
        ):
            return
        dao = WorkerRosterDAO(self._costflow_db)
        try:
            for w in wids:
                dao.soft_delete("local", w)
                self._v2_enqueue_sync("worker_master", w, {"org_id": "local", "id": w})  # M4.1d
                self._v2_log_master_change("delete", "worker", w, label=wlabels.get(w, w))  # 条23
        except Exception as e:
            QMessageBox.warning(self, "删除选中行", f"删除失败：\n{e}")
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
        for i in sel:
            if 0 <= i < len(all_rows):
                r = all_rows[i]
                oid = str(r.raw_cells.get("off_process_id") or "")
                if oid:
                    oids.append(oid)
                    olabels[oid] = str(
                        r.cells.get("op_cost_item") or r.cells.get("op_payee") or oid
                    )
                    oprojects[oid] = str(r.cells.get("op_project") or "")
        oids = [o for o in dict.fromkeys(oids) if o]
        if not oids:
            QMessageBox.information(self, "删除选中行", "请先选中要删除的无流程成本行。")
            return
        if (
            QMessageBox.question(self, "删除选中行", f"确认删除 {len(oids)} 条无流程成本？")
            != QMessageBox.StandardButton.Yes
        ):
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
                QMessageBox.warning(self, "Off-process Costs", f"Delete failed:\n{e}")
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
            QMessageBox.warning(self, "删除选中行", f"删除失败：\n{e}")
            return
        self._v2_recalc_and_refresh()

    def _v2_import_worker_roster(self) -> None:
        """工人名单导入(req#7): 选 Excel → 解析(姓名/工种/日薪/时薪/Cost Code) → 按 姓名+工种
        合并 upsert(已存在则更新, 不重复建行); 无 Cost Code 的按工种自动识别。仿科目释义/合同导入。"""
        if self._costflow_db is None:
            return
        from costflow.services.permissions import ACTION_IMPORT_WORKER_ROSTER

        if not self._v2_guard_import(ACTION_IMPORT_WORKER_ROSTER, "工人名单导入"):
            return
        from PyQt6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

        from costflow.db import WorkerRosterDAO
        from costflow.services.worker_roster_import import parse_worker_rows
        from costflow.services.worker_trade_codes import recognize_worker_code

        path, _ = QFileDialog.getOpenFileName(
            self, "选择工人名单 Excel", self.script_dir(), "Excel (*.xlsx *.xlsm *.xls)"
        )
        if not path:
            return
        try:
            from costflow.services.excel_safe_read import safe_load_workbook

            wb = safe_load_workbook(path, data_only=True)
        except Exception as e:
            QMessageBox.warning(self, "工人名单导入", f"无法打开 Excel:\n{e}")
            return
        names = wb.sheetnames
        if not names:
            QMessageBox.information(self, "工人名单导入", "工作簿没有工作表。")
            return
        if len(names) == 1:
            sheet_name = names[0]
        else:
            sheet_name, ok = QInputDialog.getItem(
                self, "选择工作表", "请选择工人名单所在工作表:", names, 0, False
            )
            if not ok:
                return
        ws = wb[sheet_name]
        values = [[c.value for c in row] for row in ws.iter_rows()]
        parsed = parse_worker_rows(values)
        if not parsed:
            QMessageBox.information(
                self,
                "工人名单导入",
                "未识别到工人。请确认表中有一行表头含「工人姓名/姓名/Name」列。",
            )
            return
        dao = WorkerRosterDAO(self._costflow_db)
        # 按 姓名+工种 去重(已存在→更新对应行, 不新建; owner: 重导同名单不应翻倍)。
        existing = {}
        for r in dao.list("local"):
            key = (
                str(r["worker_name"] or "").strip().lower(),
                str(r["labor_trade"] or "").strip().lower(),
            )
            existing.setdefault(key, str(r["id"]))
        index = getattr(self, "_costflow_cost_codes", None)
        added = updated = 0
        touched_wids: list[str] = []
        try:
            for w in parsed:
                code = w.scope_cost_code
                if not code and w.labor_trade and index is not None:
                    # 条11-2: 中文工种 → Cost Code(工种对照表优先, 字典模糊兜底)。
                    code = recognize_worker_code(w.labor_trade, index)
                key = (w.worker_name.strip().lower(), w.labor_trade.strip().lower())
                wid = existing.get(key)
                wid_new = dao.upsert(
                    "local",
                    wid,
                    worker_name=w.worker_name,
                    labor_trade=w.labor_trade,
                    scope_cost_code=code,
                    day_rate=w.day_rate,
                    hour_rate=w.hour_rate,
                )
                touched_wids.append(wid_new)
                if wid:
                    updated += 1
                else:
                    added += 1
                    existing[key] = wid_new  # 同文件内重复姓名+工种第二条→更新同一行(用真实 id)
            # 条11 后续(owner 2026-06-15): 清掉历史导入残留的「空工种」行 —— 凡这次导入里拿到真实
            # 工种的工人, 软删其名下 labor_trade 为空的旧行(工种列曾被丢留下的空行, 否则视角出现空行)。
            named_with_trade = {
                w.worker_name.strip().lower() for w in parsed if w.labor_trade.strip()
            }
            purged = 0
            for r in dao.list("local"):
                if str(r["labor_trade"] or "").strip():
                    continue
                if str(r["worker_name"] or "").strip().lower() in named_with_trade:
                    dao.soft_delete("local", str(r["id"]))
                    purged += 1
        except Exception as e:
            QMessageBox.warning(self, "工人名单导入", f"导入失败：\n{e}")
            return
        for w in touched_wids:  # M4.1d
            self._v2_enqueue_sync("worker_master", w, {"org_id": "local", "id": w})
        if hasattr(self, "_v2_mark_imported"):
            self._v2_mark_imported("worker_roster", touched_wids)  # 条27: 高亮到保存
        self._v2_recalc_and_refresh()  # R10: 工人 Cost Code 影响科目/费用类别归位
        msg = f"导入完成：新增 {added} 名、更新 {updated} 名（按姓名+工种合并）。"
        if purged:
            msg += f"\n清理历史空工种行 {purged} 条。"
        QMessageBox.information(self, "工人名单导入", msg)
        # ★Bug1 修改记录补漏(owner 2026-06-24): 一次导入 = 一条汇总「修改记录」(新增/更新/清理 行数)。
        import os as _os

        self._v2_log_bulk_import(
            entity_type="worker",
            row_count=int(added + updated),
            file_name=_os.path.basename(path or ""),
            view_label="工人名单导入",
            label=f"工人名单导入·新增{added}·更新{updated}",
        )

    def _v2_import_off_process_cost(self) -> None:
        """无流程成本导入: 选 Excel → 选工作表 → **用户用列匹配弹窗挑各列对应字段** → 逐行 upsert。

        owner 2026-06-16: 导入由用户选择匹配列。项目/收款单位/Cost Code 解析回 id/裸码; 计入动态
        默认「是」。新行高亮到保存; 接审计 + 同步(整表覆盖含软删 tombstone)。"""
        if self._costflow_db is None:
            return
        from costflow.services.permissions import ACTION_IMPORT_OFF_PROCESS_COST

        if not self._v2_guard_import(ACTION_IMPORT_OFF_PROCESS_COST, "无流程成本导入"):
            return
        from PyQt6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

        from costflow.services.business_api_read_models import business_api_read_models_enabled
        from costflow.services.excel_safe_read import safe_load_workbook
        from costflow.views.column_mapping_dialog import ColumnMappingDialog, TargetSpec

        path, _ = QFileDialog.getOpenFileName(
            self, "选择无流程成本 Excel", self.script_dir(), "Excel (*.xlsx *.xlsm *.xls)"
        )
        if not path:
            return
        try:
            wb = safe_load_workbook(path, data_only=True)
        except Exception as e:
            QMessageBox.warning(self, "无流程成本导入", f"无法打开 Excel:\n{e}")
            return
        names = wb.sheetnames
        if not names:
            QMessageBox.information(self, "无流程成本导入", "工作簿没有工作表。")
            return
        if len(names) == 1:
            sheet_name = names[0]
        else:
            sheet_name, ok = QInputDialog.getItem(
                self, "选择工作表", "请选择无流程成本所在工作表:", names, 0, False
            )
            if not ok:
                return
        ws = wb[sheet_name]
        values = [[c.value for c in row] for row in ws.iter_rows()]
        if len(values) < 2:
            QMessageBox.information(self, "无流程成本导入", "工作表没有数据行。")
            return
        header = [str(v or "").strip() for v in values[0]]
        src_cols = [h for h in header if h]
        # 由用户挑各列匹配哪个字段(owner: 导入由用户选择匹配列)。
        targets = [
            TargetSpec("project_name", "项目名称", required=True),
            TargetSpec("cost_code", "费用所属Cost Code", required=True),
            TargetSpec("amount", "费用金额", required=True),
            TargetSpec("pay_date", "支付时间", required=True, hint="8 位 YYYYMMDD"),
            TargetSpec("payee", "收款单位"),
            TargetSpec("cost_item", "费用事项"),
            TargetSpec("cost_desc", "费用描述"),
        ]
        dlg = ColumnMappingDialog(src_cols, targets, title="无流程成本 列匹配", parent=self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        sel = dlg.selection()  # {target_key: source_column_name}
        col_idx = {k: header.index(v) for k, v in sel.items() if v and v in header}

        def _cell(row, key):
            i = col_idx.get(key)
            if i is None or i >= len(row):
                return ""
            return str(row[i] if row[i] is not None else "").strip()

        resolver = self._v2_project_resolver()
        vres = self._v2_vendor_resolver()
        idx = getattr(self, "_costflow_cost_codes", None)
        business_api_mode = business_api_read_models_enabled(self._costflow_db)
        added = 0
        bad_date = 0
        touched: list[str] = []
        try:
            for row in values[1:]:
                pname = _cell(row, "project_name")
                code_raw = _cell(row, "cost_code")
                amount = _cell(row, "amount")
                if not (pname or code_raw or amount):
                    continue
                pid = ""
                if resolver and pname:
                    res = resolver.resolve_token(pname)
                    pid = getattr(res, "project_id", "") or ""
                    pname = getattr(res, "project_name", "") or pname
                code = code_raw
                if idx is not None and code_raw:
                    ent = idx.get(code_raw)
                    if ent is not None:
                        code = ent.code
                payee = _cell(row, "payee")
                vid = ""
                if vres and payee:
                    vr = vres.resolve_one(payee)
                    vid = getattr(vr, "vendor_id", "") or ""
                    payee = getattr(vr, "vendor_name", "") or payee
                pay_date = _cell(row, "pay_date")
                if pay_date and len(pay_date) >= 8 and pay_date[:8].isdigit():
                    pay_date = pay_date[:8]
                elif pay_date:
                    bad_date += 1
                oid = self._v2_import_off_process_row(
                    project_id=pid,
                    project_name=pname,
                    cost_code=code,
                    amount=amount,
                    cost_item=_cell(row, "cost_item"),
                    cost_desc=_cell(row, "cost_desc"),
                    vendor_id=vid,
                    payee=payee,
                    pay_date=pay_date,
                    include_in_dynamic="是",
                    source_window="off_process_import",
                )
                touched.append(oid)
                added += 1
        except Exception as e:
            QMessageBox.warning(self, "无流程成本导入", f"导入失败：\n{e}")
            return
        if not business_api_mode:
            self._v2_enqueue_master_table_full("off_process_cost", "cloud_off_process_cost", "id")
        if hasattr(self, "_v2_mark_imported"):
            self._v2_mark_imported("off_process", touched)
        self._v2_recalc_and_refresh()
        msg = f"导入完成：新增 {added} 条无流程成本。"
        if bad_date:
            msg += f"\n其中 {bad_date} 条支付时间非 8 位 YYYYMMDD(已照原样导入, 但不会进付款视角分月, 请在表里更正)。"
        QMessageBox.information(self, "无流程成本导入", msg)
        # ★Bug1 修改记录补漏(owner 2026-06-24): 在已有逐行 insert 之上加一条汇总「修改记录」, 方便 owner
        # 在记录里一眼看到"哪天/谁/从哪个文件导了多少条"——逐行记保留细节, 汇总记给纵览。
        import os as _os

        self._v2_log_bulk_import(
            entity_type="off_process_cost",
            row_count=added,
            file_name=_os.path.basename(path or ""),
            view_label="无流程成本导入",
            label=f"无流程成本导入·{added} 条",
        )

    def _v2_import_off_process_row(
        self,
        *,
        project_id: str,
        project_name: str,
        cost_code: str,
        amount: str,
        cost_item: str,
        cost_desc: str,
        vendor_id: str,
        payee: str,
        pay_date: str,
        include_in_dynamic: str,
        source_window: str = "off_process_import",
    ) -> str:
        if self._costflow_db is None:
            return ""
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        fields = {
            "project_id": str(project_id or "").strip(),
            "project_name": str(project_name or "").strip(),
            "cost_code": str(cost_code or "").strip(),
            "amount": str(amount or "").strip(),
            "cost_item": str(cost_item or "").strip(),
            "cost_desc": str(cost_desc or "").strip(),
            "vendor_id": str(vendor_id or "").strip(),
            "payee": str(payee or "").strip(),
            "pay_date": str(pay_date or "").strip(),
            "include_in_dynamic": str(include_in_dynamic or "").strip(),
        }
        if business_api_read_models_enabled(self._costflow_db):
            from costflow.services.business_api_master_mutations import (
                BusinessApiOffProcessCostMutationAdapter,
            )

            return BusinessApiOffProcessCostMutationAdapter(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).save_row(
                row_id="",
                fields=fields,
                source_window=source_window,
            )

        from costflow.db import OffProcessCostDAO

        oid = OffProcessCostDAO(self._costflow_db).upsert(
            "local",
            "",
            **fields,
        )
        self._v2_enqueue_sync("off_process_cost", oid, {"org_id": "local", "id": oid})
        self._v2_log_master_change(
            "insert",
            "off_process_cost",
            oid,
            project_id=fields["project_id"],
            label=(fields["payee"] or fields["project_name"] or oid),
        )
        return oid

    def _v2_master_import_excel(self) -> None:
        """从含 Project / Vendor 工作表的 Excel 批量导入标准项目与供应商(合并 / 覆盖)。"""
        if self._costflow_db is None:
            return
        if not self._v2_guard_edit("导入"):
            return
        if self._v2_master_view_kind() == "cost_code_dict":
            self._v2_import_scope_file()
            return
        try:
            from costflow.views.grid_columns import ViewMode

            if self._v2_view_mode == ViewMode.CONTRACT_LEDGER:
                self._v2_import_contract_ledger()
                return
            if self._v2_view_mode == ViewMode.WORKER_ROSTER:
                self._v2_import_worker_roster()
                return
            if self._v2_view_mode == ViewMode.OFF_PROCESS_COST:
                self._v2_import_off_process_cost()
                return
            if self._v2_view_mode == ViewMode.PROJECT_INFO:
                from PyQt6.QtWidgets import QMessageBox as _QMB

                box = _QMB(self)
                box.setWindowTitle("导入")
                box.setText("导入什么？")
                m_btn = box.addButton("项目/供应商主数据", _QMB.ButtonRole.AcceptRole)
                a_btn = box.addButton("面积表", _QMB.ButtonRole.ActionRole)
                box.addButton("取消", _QMB.ButtonRole.RejectRole)
                box.exec()
                cb = box.clickedButton()
                if cb is a_btn:
                    self._v2_import_project_areas()
                    return
                if cb is not m_btn:
                    return
                # 选「主数据」→ 落到下面的项目/供应商导入流程
            if self._v2_view_mode == ViewMode.SUPPLIER:
                from PyQt6.QtWidgets import QMessageBox as _QMB

                box = _QMB(self)
                box.setWindowTitle("导入")
                box.setText("导入什么？")
                m_btn = box.addButton("项目/供应商主数据", _QMB.ButtonRole.AcceptRole)
                s_btn = box.addButton("承包范围表", _QMB.ButtonRole.ActionRole)
                box.addButton("取消", _QMB.ButtonRole.RejectRole)
                box.exec()
                cb = box.clickedButton()
                if cb is s_btn:
                    self._v2_import_vendor_scope()
                    return
                if cb is not m_btn:
                    return
        except Exception:
            pass
        # 落到这里 = 导入「标准项目名称 + 标准供应商库」主数据(两者同批导入)。两项导入各自可控权,
        # 任一被禁则整体拦下(权限重做 Step4)。
        from costflow.services.permissions import (
            ACTION_IMPORT_PROJECT_MASTER,
            ACTION_IMPORT_VENDOR_MASTER,
        )

        if not self._v2_guard_import(ACTION_IMPORT_PROJECT_MASTER, "导入标准项目名称"):
            return
        if not self._v2_guard_import(ACTION_IMPORT_VENDOR_MASTER, "导入标准供应商库"):
            return
        from PyQt6.QtWidgets import QFileDialog, QMessageBox

        from costflow.db import MasterDataMirrorDAO
        from costflow.master_data_sync import (
            LOCAL_ORG_ID,
            import_master_indexes,
            preview_master_import,
        )
        from costflow.project_map import load_projects, load_vendors

        path, _ = QFileDialog.getOpenFileName(
            self, "选择主数据 Excel", "", "Excel (*.xlsx *.xlsm);;所有文件 (*.*)"
        )
        if not path:
            return
        box = QMessageBox(self)
        box.setWindowTitle("导入方式")
        box.setText(
            "如何导入？\n\n合并：更新已有 + 新增（不删除已有的行）\n"
            "覆盖：以 Excel 为准（Excel 中没有的将被软删除）"
        )
        merge_btn = box.addButton("合并", QMessageBox.ButtonRole.AcceptRole)
        replace_btn = box.addButton("覆盖", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked not in (merge_btn, replace_btn):
            return
        mode = "replace" if clicked is replace_btn else "merge"
        # 先读文件 → 才能做「导入前预览」。
        try:
            projects = load_projects(path, "")
            vendors = load_vendors(path, "")
        except Exception as e:  # pragma: no cover - defensive
            QMessageBox.warning(self, "导入失败", f"读取 Excel 出错：{e}")
            return
        if not projects.all and not vendors.all:
            QMessageBox.warning(
                self, "导入失败", "未读到任何项目/供应商。请确认 Excel 含 Project / Vendor 工作表。"
            )
            return
        dao = MasterDataMirrorDAO(self._costflow_db)
        # ★硬化 A3 导入前云端 diff 预览: 先尽力把本地镜像刷到最新云端(否则可能拿陈旧本地做对比),
        # 再算这次导入会「覆盖」多少已有数据 → 有覆盖才弹确认, 让覆盖成为用户的有意识选择
        # (owner 最担心的「陈旧导入悄悄盖掉别人的修改」)。
        self._v2_pull_latest_before_import()
        try:
            preview = preview_master_import(dao, LOCAL_ORG_ID, projects, vendors, mode=mode)
        except Exception:  # noqa: BLE001 — 预览失败不该拦住导入(降级为无预览)
            preview = None
        if preview is not None and not self._v2_confirm_master_overwrite(preview, mode):
            return
        try:
            res = import_master_indexes(dao, LOCAL_ORG_ID, projects, vendors, mode=mode)
        except Exception as e:  # pragma: no cover - defensive
            QMessageBox.warning(self, "导入失败", f"导入出错：{e}")
            return
        # M4.1d: 覆盖式导入会软删旧行 → 整表入队(更新+tombstone 都同步)。
        self._v2_enqueue_master_table_full("project_master", "cloud_project_master", "project_id")
        self._v2_enqueue_master_table_full("vendor_master", "cloud_vendor_master", "vendor_id")
        self._v2_after_master_data_changed()
        QMessageBox.information(
            self,
            "导入完成",
            f"项目：新增 {res.projects_added}，更新 {res.projects_updated}，软删 {res.projects_deleted}\n"
            f"供应商：新增 {res.vendors_added}，更新 {res.vendors_updated}，软删 {res.vendors_deleted}\n"
            "（重导同一文件时「新增」应为 0，仅「更新」）",
        )

    def _v2_pull_latest_before_import(self) -> None:
        """硬化 A3: 导入前尽力把本地镜像刷到最新云端(只在已配置+已登录时; 失败/离线静默跳过)。

        这样导入前预览是拿「最新云端」做对比, 不会因本地落后而漏报「会覆盖别人的修改」。"""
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
        lines = [
            f"本次导入将改动 {preview.projects_changed + preview.vendors_changed} 行已有数据"
            + (
                f"、软删 {preview.projects_deleted + preview.vendors_deleted} 行"
                if mode == "replace"
                else ""
            )
            + "。",
            "这些改动可能覆盖别人最近的修改。请确认后再继续。",
        ]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("导入前确认")
        box.setText("\n".join(lines))
        # 抽样清单(旧值 → 新值)放「详细信息」, 不挤主窗。
        samples = getattr(preview, "changed_samples", ()) or ()
        if samples:
            detail = "\n".join(
                f"[{kind}] {sid}: 「{old}」→「{new}」" for (kind, sid, old, new) in samples
            )
            if preview.projects_changed + preview.vendors_changed > len(samples):
                detail += "\n…(仅显示前若干条)"
            box.setDetailedText(detail)
        go = box.addButton("继续导入", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is go

    def _v2_install_local_translation_model(self):
        """把「随软件附带」的本地翻译模型移植进 Ollama 仓库(纯本地文件拷贝, 免下载)。

        owner 2026-06-18: 模型随软件发, 用户不必单独 `ollama pull`(1GB 下载很慢)。开发态/未附带
        模型时给清晰提示。详见 services/model_provision。"""
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services import model_provision as mp

        if mp.bundle_dir() is None:
            QMessageBox.information(
                self,
                "本地翻译模型",
                "当前程序未附带本地翻译模型（开发态运行时如此）。\n"
                "正式发布的 EXE 会附带模型，无需单独下载。\n\n"
                f"如需手动获取，可运行：ollama pull {mp.DEFAULT_MODEL}",
            )
            return
        try:
            result = mp.provision()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "本地翻译模型", f"安装失败：\n{e}")
            return
        status = result.get("status")
        if status == "provisioned":
            QMessageBox.information(
                self,
                "本地翻译模型",
                "本地翻译模型已从附带文件安装完成（未走网络下载）。\n"
                "请确认已安装并启动 Ollama，即可使用单元格/文件翻译。",
            )
        elif status == "present":
            QMessageBox.information(self, "本地翻译模型", "本地翻译模型已就绪，无需重复安装。")
        elif status == "no_bundle":
            QMessageBox.information(self, "本地翻译模型", "当前程序未附带本地翻译模型。")
        else:
            QMessageBox.warning(
                self, "本地翻译模型", f"安装未完成：{result.get('detail') or status}"
            )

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
                self, "本地核对", "没有可写回的拆分（请在「拆分编辑」里填项目/科目/金额）。"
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
        body = (
            f"将用你编辑的 {len(rows)} 条拆分，替换本流程现有的 {len(existing)} 条拆分行。\n\n"
            "现有（将被删除）：\n" + ("\n".join(lines) if lines else "（无）")
        )
        if user_edited:
            body += "\n\n⚠ 现有拆分里有手动修改过的行，替换会覆盖你的修改。"
        if (
            QMessageBox.question(
                self,
                "应用拆分（替换现有）",
                body + "\n\n确定替换吗？",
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
            QMessageBox.warning(self, "本地核对", f"写回失败：{e}")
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
            self, "本地核对", f"已替换为 {len(rows)} 条拆分（紫色标记、可撤销）。"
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
        ``analyze_one`` 两段式 → 主线程弹确认窗 → 应用 ``apply_ai_cost_split`` 回填 / 保存待确认。
        """
        from costflow.db import DownloadsIndexDAO
        from costflow.services.ai_cost_log import log_ai

        rid = int(record_id)
        rec = self._record_by_id(rid) if hasattr(self, "_record_by_id") else None
        if rec is None:
            # owner 真机报障(2026-06-26): 实库取证证此 record_id **确实可加载**(在 flow_transactions 且
            # load_flow_transactions 收它)、且科目/流程视角 0 条 record_id 落在 _costflow_records 之外、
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
                QMessageBox.information(self, "AI 造价分析", "未找到该行对应的流程数据。")
                return
            log_ai("record_recovered_from_db", record_id=rid)
        db = getattr(self, "_costflow_db", None)
        if db is None:
            QMessageBox.warning(self, "AI 造价分析", "数据库未初始化，无法分析。")
            return
        di = DownloadsIndexDAO(db)
        path = self._v2_attachment_path_for(rec, di)
        if not path:
            # 未下载 → 弹窗引导先下载, 下载完自动续分析(复用现有下载器与回调链, 不重造)。
            reply = QMessageBox.question(
                self,
                "AI 造价分析",
                "该流程附件尚未下载。需要先下载附件才能分析。\n\n是否立即下载并分析？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            self._v2_ai_cost_download_then_analyze(rid)
            return
        self._v2_ai_cost_run_analysis(rid, rec, path)

    def _v2_ai_cost_reload_record_from_db(self, rid):
        """兜底: 内存 ``_record_by_id`` 取不到时, 从 DB(真理来源)重取该 record_id 的 Record。

        owner 真机报障(2026-06-26)「未找到该行对应的流程数据」: 实库取证证该记录确实可加载, 内存
        偶发取不到。本助手用与启动同一管线 ``load_flow_transactions`` 重读 flow_transactions, 按 id
        命中返回 —— 让单条 AI 分析不死在这一步。仅在 miss(罕见)时调, 一次全量重读(~1-2s)可接受。
        失败 → None。
        """
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return None
        try:
            from costflow.loader import hydrate_recognition_from_db, load_flow_transactions

            recs = load_flow_transactions(db).records
            hydrate_recognition_from_db(db, recs)
            for r in recs:
                if int(getattr(r, "record_id", -1)) == int(rid):
                    return r
        except Exception as e:  # noqa: BLE001 — 兜底失败按取不到处理, 不抛
            from costflow.services.ai_cost_log import log_ai

            log_ai("record_reload_error", record_id=int(rid), error=f"{type(e).__name__}: {e}")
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
        from costflow.cost_code import load_cost_codes_from_db
        from costflow.services.ai_cost_log import log_ai, wrap_logged
        from costflow.services.cloud_ai import build_gateway_client

        db = getattr(self, "_costflow_db", None)
        if db is None:
            return None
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
            "vision_fn": wrap_logged(vision_fn, "vision"),
            "chat_fn": wrap_logged(chat_fn, "chat"),
            "client": client,
        }

    def _v2_ai_cost_run_analysis(self, record_id, rec, path) -> None:
        """已下载: 读附件 → 构造 index/vision_fn/chat_fn → 后台 worker 跑两段式分析。"""
        from costflow.services.ai_cost_analysis import read_attachment_payload
        from costflow.services.ai_cost_log import log_ai
        from costflow.workers.ai_cost_worker import AICostAnalysisWorker

        if getattr(self, "_v2_ai_cost_worker", None) is not None:
            QMessageBox.information(self, "AI 造价分析", "已有一条流程正在分析，请等它完成后再试。")
            return
        if getattr(self, "_v2_ai_cost_batch_worker", None) is not None:
            QMessageBox.information(self, "AI 造价分析", "正在批量分析，请等批量完成后再单条分析。")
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
            QMessageBox.warning(self, "AI 造价分析", "附件无法读取或内容为空，无法分析。")
            return

        flow_amount = ac._to_float(rec.get("amount"))
        fns = self._v2_ai_cost_prepare_fns()
        # 段二配码恒需 chat_fn(归集匹配); 图片/扫描件段一还需 vision_fn。任一缺位 → 早退, 别白跑/白花
        # token。文本类(数字 PDF/Excel/txt)只靠 chat_fn 即可两段都走。
        is_image = payload.get("kind") == "image"
        if fns is None or (is_image and fns.get("vision_fn") is None):
            QMessageBox.warning(
                self,
                "AI 造价分析",
                "云端 AI 不可用（未登录或网络/网关不可用）。请登录后重试。",
            )
            return
        index = fns["index"]
        vision_fn = fns["vision_fn"]
        chat_fn = fns["chat_fn"]

        # 进度提示(不可取消的忙等; 分析在后台线程, 不阻塞 UI)。
        progress = QProgressDialog("正在分析此流程造价（云端 AI，可能需要几十秒）…", "", 0, 0, self)
        progress.setWindowTitle("AI 造价分析")
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.show()

        worker = AICostAnalysisWorker(
            payload, index, flow_amount, vision_fn=vision_fn, chat_fn=chat_fn, parent=self
        )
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
            lambda msg: QMessageBox.warning(self, "AI 造价分析", f"分析失败：\n{msg}")
        )
        worker.start()

    def _v2_ai_cost_on_analyzed(self, rec, flow_amount, result) -> None:
        """分析完成(主线程槽): 有 error → 提示退回; 否则弹确认窗 → 应用 / 保存待确认。"""
        from costflow.services.ai_cost_log import log_ai
        from costflow.views.ai_cost_analysis_dialog import AICostAnalysisDialog

        rid = int(getattr(rec, "record_id", 0) or 0)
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
            QMessageBox.warning(self, "AI 造价分析", f"未能完成分析：{err}")
            return
        if not rows:
            QMessageBox.information(self, "AI 造价分析", "AI 未能从附件读出可配码的费用明细。")
            return

        label = str(rec.get("desc_project_addr") or rec.get("sw_project_addr") or f"流程 {rid}")
        engine = getattr(self, "_costflow_split_engine", None)
        dlg = AICostAnalysisDialog(
            rows,
            flow_amount,
            advice=result.get("advice") or "",
            warnings=result.get("warnings") or {},
            project_picklist=self._v2_project_picklist(),
            cost_code_picklist=self._v2_cost_code_picklist(),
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

    def _v2_ai_cost_apply(self, record_id, rec, flow_amount, rows, result, dao_id=None) -> None:
        """应用: ``apply_ai_cost_split`` 落拆分行 → 持久化/刷新/审计 → 落 applied 记录。

        ``dao_id`` 给定(汇总窗确认一条已有 pending)→ 原地把该行更新为 applied(不另建新行);
        缺省(右键单条首次应用)→ upsert 生成新 uuid。
        """
        import json

        from costflow.db import AICostAnalysisDAO
        from costflow.services.ai_cost_analysis import apply_ai_cost_split

        rid = int(record_id)
        eng = getattr(self, "_costflow_split_engine", None)
        if eng is None:
            QMessageBox.warning(self, "AI 造价分析", "拆分引擎未就绪，无法写回。")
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
            QMessageBox.warning(self, "AI 造价分析", f"写回失败：\n{e}")
            return
        if not res.get("ok"):
            QMessageBox.information(
                self, "AI 造价分析", f"未写回：{res.get('reason') or '没有可落账的拆分'}"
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
            "AI 造价分析",
            f"已写回 {res.get('leaf_count', 0)} 条拆分（涉及 {res.get('project_count', 0)} 个项目，"
            f"合计 {ac._to_float(res.get('anchored_total')):,.2f}）。",
        )

    def _v2_ai_cost_save_pending(
        self, record_id, rec, flow_amount, rows, result, dao_id=None
    ) -> None:
        """保存待确认: 只落 pending 记录(不写流程拆分行), 汇总窗可重开继续。

        ``dao_id`` 给定(汇总窗里再存一次)→ 原地更新该 pending 行; 缺省 → 生成新 uuid。
        """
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
                self, "AI 造价分析", "已保存为待确认（未写回流程）。可稍后在汇总窗继续。"
            )
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "AI 造价分析", f"保存待确认失败：\n{e}")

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
            return f"流程 {rid}"
        info = self._v2_ai_cost_flow_info(rec)
        bits = []
        if info.get("request_no"):
            bits.append(str(info["request_no"]))
        payee = info.get("recognized_payee") or info.get("payee")
        if payee:
            bits.append(str(payee))
        if info.get("project"):
            bits.append(str(info["project"]))
        return " · ".join(bits) if bits else f"流程 {rid}"

    def _v2_ai_cost_flow_info(self, rec, *, engine=None, downloaded=None) -> dict:
        """流程的富信息(批量选流程窗多列显示用)。

        owner 报障(2026-06-26): 批量选流程窗只有「流程(项目地址)/金额/附件」, 无法分辨同项目多条
        流程。本助手汇集: 流程编号(request_no) / 流程详情(desc_details) / 项目地址 / 收款单位(payee) /
        识别收款单位(derived.recognized_vendor_name) / 流程金额 / 识别拆分金额(取数叶子求和, 需 engine) /
        状态。``Record.get`` 只读 effective, 故识别收款单位从 ``rec.derived`` 取。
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
            QMessageBox.information(self, "批量 AI 造价分析", "已有批量分析在进行，请等它完成。")
            return
        if getattr(self, "_v2_ai_cost_worker", None) is not None:
            QMessageBox.information(
                self, "批量 AI 造价分析", "有单条分析正在进行，请等它完成后再批量。"
            )
            return
        db = getattr(self, "_costflow_db", None)
        if db is None:
            QMessageBox.warning(self, "批量 AI 造价分析", "数据库未初始化，无法分析。")
            return
        records = self._v2_visible_flow_records()
        if not records:
            QMessageBox.information(self, "批量 AI 造价分析", "当前视角没有可分析的流程。")
            return
        di = DownloadsIndexDAO(db)
        engine = getattr(self, "_costflow_split_engine", None)
        rec_by_id = {}
        flows = []
        for rec in records:
            rid = int(getattr(rec, "record_id", 0) or 0)
            if rid <= 0:
                continue
            rec_by_id[rid] = rec
            # 富信息(编号/详情/收款单位/识别收款单位/金额/识别拆分/状态/附件)给选流程窗多列显示。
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
                "批量 AI 造价分析",
                "云端 AI 不可用（未登录或网络/网关不可用）。请登录后重试。",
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
                        self, "批量 AI 造价分析", "今日云端 AI 额度已用完，请明天再来。"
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
                self, "批量 AI 造价分析", "选中的流程都没有可读的附件，无法分析。"
            )
            return
        self._v2_ai_cost_batch_start(jobs, fns, rec_by_id)

    def _v2_ai_cost_batch_start(self, jobs, fns, rec_by_id) -> None:
        """启动批量后台 worker + 进度条(可「在后台继续」), 接 per-flow 落 pending 与完成汇总。"""
        from costflow.workers.ai_cost_worker import AICostBatchWorker

        self._v2_ai_cost_batch_recs = rec_by_id
        self._v2_ai_cost_batch_stats = {"saved": 0, "empty": 0, "failures": []}
        total = len(jobs)

        # owner 报障(2026-06-26)「进度条没动」: 原来用确定型(0..total), 单条批量时值恒为 0 看着像卡死。
        # 改**不确定型(0,0)忙等动画**——逐条云端调用时长不可知, 动画转圈表示在跑, 标签显「第 i/n 条」。
        progress = QProgressDialog(
            f"正在批量分析流程造价（共 {total} 条，云端 AI 逐条，每条可能十几秒）…",
            "在后台继续",
            0,
            0,
            self,
        )
        progress.setWindowTitle("批量 AI 造价分析")
        progress.setWindowModality(Qt.WindowModality.NonModal)
        progress.setMinimumDuration(0)
        progress.canceled.connect(progress.close)  # 「在后台继续」只藏进度条, worker 不停
        progress.show()

        worker = AICostBatchWorker(
            jobs,
            fns["index"],
            vision_fn=fns["vision_fn"],
            chat_fn=fns["chat_fn"],
            parent=self,
        )
        self._v2_ai_cost_batch_worker = worker
        self._v2_ai_cost_batch_progress = progress

        def _on_progress(i, n, label):
            try:
                # 不确定型进度条: 只更新标签(忙等动画自转), 不再 setValue(否则会停掉动画停在 0)。
                progress.setLabelText(f"正在分析第 {i}/{n} 条：{label}")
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
            lambda msg: QMessageBox.warning(self, "批量 AI 造价分析", f"批量分析失败：\n{msg}")
        )
        worker.start()

    def _v2_ai_cost_batch_on_one(self, record_id, result) -> None:
        """批量逐条完成(主线程槽): 有 rows → 落 pending 表; 无明细 → 计 empty。"""
        import json

        from costflow.db import AICostAnalysisDAO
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
            reason = str(result.get("error") or "未读出可配码的费用明细")
            label = self._v2_ai_cost_flow_label(rec) if rec is not None else f"流程 {rid}"
            stats.setdefault("failures", []).append((label, reason))
            self._v2_ai_cost_batch_stats = stats
            return
        rec = (getattr(self, "_v2_ai_cost_batch_recs", None) or {}).get(rid)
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

    def _v2_ai_cost_batch_on_done(self, completed, total, quota_stopped) -> None:
        """批量全部跑完(主线程槽): 弹完成提醒 → 打开汇总窗逐条确认。"""
        stats = getattr(self, "_v2_ai_cost_batch_stats", None) or {}
        saved = int(stats.get("saved", 0))
        empty = int(stats.get("empty", 0))
        failures = list(stats.get("failures") or [])
        parts = [f"批量分析完成：处理 {int(completed)}/{int(total)} 条"]
        if saved:
            parts.append(f"成功 {saved} 条已存为待确认")
        if empty:
            parts.append(f"{empty} 条未读出可配码费用")
        msg = "，".join(parts) + "。"
        # 失败逐条列真因(最多列 8 条, 防弹窗过长), 让用户能定位是网关/登录还是附件问题。
        if failures:
            shown = failures[:8]
            lines = "\n".join(f"· {lbl}：{reason}" for lbl, reason in shown)
            more = f"\n…另有 {len(failures) - len(shown)} 条" if len(failures) > len(shown) else ""
            msg += f"\n\n未成功的流程及原因：\n{lines}{more}"
        if quota_stopped:
            remain = max(0, int(total) - int(completed))
            msg += (
                f"\n\n⚠ 因今日云端 AI 额度用完，已停在第 {int(completed)} 条，"
                f"剩余 {remain} 条请明日继续。"
            )
        msg += "\n\n现在打开汇总窗，逐条「查看并确认」回填到流程。"
        QMessageBox.information(self, "批量 AI 造价分析", msg)
        self._v2_open_ai_cost_summary()

    # ---- 汇总窗(可重开; 读 pending 表) ----------------------------------

    def _v2_ai_cost_summary_entries(self):
        """从 ``AICostAnalysisDAO.list_pending`` 解析出汇总窗要的 entries(含可读流程标签/警告摘要)。"""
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
                    "label": self._v2_ai_cost_flow_label(rec) if rec is not None else f"流程 {rid}",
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
        """打开/重开 AI 造价分析汇总窗(读 pending 表; 逐条确认/丢弃)。菜单与批量完成后均可调。"""
        from costflow.views.ai_cost_batch_dialog import AICostSummaryDialog

        db = getattr(self, "_costflow_db", None)
        if db is None:
            QMessageBox.warning(self, "AI 造价分析汇总", "数据库未初始化。")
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
        rec = self._record_by_id(rid) if rid and hasattr(self, "_record_by_id") else None
        if rec is None:
            QMessageBox.information(
                self, "AI 造价分析", "找不到该流程数据，无法回填。可在汇总窗「丢弃」此结果。"
            )
            return
        flow_amount = ac._to_float(rec.get("amount"))
        result = {
            "total": entry.get("total"),
            "advice": entry.get("advice"),
            "warnings": entry.get("warnings") or {},
        }
        engine = getattr(self, "_costflow_split_engine", None)
        dlg = AICostAnalysisDialog(
            entry.get("rows") or [],
            flow_amount,
            advice=str(entry.get("advice") or ""),
            warnings=entry.get("warnings") or {},
            project_picklist=self._v2_project_picklist(),
            cost_code_picklist=self._v2_cost_code_picklist(),
            record_label=str(entry.get("label") or f"流程 {rid}"),
            flow_info=self._v2_ai_cost_flow_info(rec, engine=engine),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        final_rows = dlg.result_rows()
        dao_id = str(entry.get("id") or "")
        if dlg.outcome == "pending":
            self._v2_ai_cost_save_pending(rid, rec, flow_amount, final_rows, result, dao_id=dao_id)
        elif dlg.outcome == "apply":
            self._v2_ai_cost_apply(rid, rec, flow_amount, final_rows, result, dao_id=dao_id)

    def _v2_ai_cost_summary_discard(self, entry) -> None:
        """汇总窗「丢弃」: 软删该 pending 记录(status=discarded + is_deleted, 多机同步)。"""
        from costflow.db import AICostAnalysisDAO

        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            AICostAnalysisDAO(db).soft_delete(str(entry.get("id") or ""))
        except Exception as e:  # noqa: BLE001
            print(f"AI 造价分析丢弃 warning: {e}")

    def _v2_translate_selected_cells(self) -> None:
        """Translate selected v2 grid cells in one provider call."""
        if self._v2_dyn_grid is None:
            return
        try:
            model = self._v2_dyn_grid.grid_model()
            cols = model.columns()
            indexes = []
            sm = self._v2_dyn_grid.selectionModel()
            if sm is not None:
                indexes = sm.selectedIndexes()
            if not indexes:
                ix = self._v2_dyn_grid.currentIndex()
                indexes = [ix] if ix.isValid() else []
            indexes = sorted(
                (ix for ix in indexes if ix.isValid()),
                key=lambda ix: (ix.row(), ix.column()),
            )
            items = []
            for ix in indexes:
                label = (
                    cols[ix.column()].label
                    if 0 <= ix.column() < len(cols)
                    else f"列{ix.column() + 1}"
                )
                text = clean_text(model.data(ix, Qt.ItemDataRole.DisplayRole))
                if text:
                    items.append((ix.row() + 1, label, text))
            self.translate_cell_texts(items)
        except Exception as e:
            QMessageBox.warning(self, "翻译失败", f"读取选区失败：\n{e}")

    def _v2_import_scope_file(self) -> None:
        """导入「科目释义」Excel。

        解析后按 Cost Code **合并**进 DB 字典(cloud_cost_code_dict), 并**保护**用户手动改过
        的行(⑤导入不覆盖手动行)。DB 是唯一来源; 同时把文件复制到 inputs/ 规范名作备份。
        合并后重建内存 CostCodeIndex/SplitEngine 并刷新, 让识别与下拉立即跟随。
        """
        import shutil

        if self._costflow_db is None:
            return
        from costflow.services.permissions import ACTION_IMPORT_COST_CODE_DICT

        if not self._v2_guard_import(ACTION_IMPORT_COST_CODE_DICT, "科目释义导入"):
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择科目释义文件",
            self.script_dir(),
            "Excel Files (*.xlsx *.xls)",
        )
        if not path:
            return
        try:
            from costflow.cost_code import load_cost_codes
            from costflow.db import CostCodeDictDAO

            parsed = load_cost_codes(path)
            if not parsed.ordered:
                QMessageBox.warning(
                    self, "导入科目释义", "未从文件解析到任何科目(请检查表头与列名)。"
                )
                return
            upserted, skipped = CostCodeDictDAO(self._costflow_db).merge_import(
                "local", parsed.ordered, protect_manual=True
            )
        except Exception as e:
            QMessageBox.warning(self, "导入科目释义", f"解析/合并失败:\n{e}")
            return
        # 备份一份到 inputs/ 规范名(仅备份, DB 才是来源)。
        target = os.path.join(inputs_dir(self.script_dir()), "Explanation of Scope 中英文.xlsx")
        try:
            if os.path.abspath(path) != os.path.abspath(target):
                shutil.copy2(path, target)
        except Exception as e:
            print(f"scope file backup copy warning: {e}")
        # M4.1d: 字典合并导入 → 整表入队(同步给别机; 单机/未登录不积压)。
        self._v2_enqueue_master_table_full("cost_code_dict", "cloud_cost_code_dict", "code")
        # 条27: 标记本次导入涉及的科目码(排除被保护的手动行)→ 高亮到保存。
        try:
            manual_codes = {
                str(r["code"])
                for r in self._costflow_db.fetchall(
                    "SELECT code FROM cloud_cost_code_dict WHERE org_id=? "
                    "AND source='manual' AND COALESCE(is_deleted,0)=0",
                    ("local",),
                )
            }
            touched_codes = []
            for e in parsed.ordered:
                code = str(getattr(e, "code", "") or "").strip()
                if code and code not in manual_codes:
                    touched_codes.append(code)
            if hasattr(self, "_v2_mark_imported"):
                self._v2_mark_imported("cost_code_dict", touched_codes)
        except Exception as e:  # noqa: BLE001
            print(f"scope import flash warning: {e}")
        # 重建 index/SplitEngine + 失效缓存 + 刷新所有视图。
        self._v2_reload_cost_code_index()
        QMessageBox.information(
            self,
            "导入成功",
            f"已合并导入科目释义：更新/新增 {upserted:,} 条，跳过(保护手动修改) {skipped:,} 条。",
        )
        try:
            from costflow.db import SettingsDAO

            SettingsDAO(self._costflow_db).set("scope.explanation.path", target)
            SettingsDAO(self._costflow_db).set(
                "scope.explanation.updated_at", datetime.now().isoformat()
            )
        except Exception as e:
            print(f"scope settings warning: {e}")
        # item3(第二验收批): 导入科目释义后**只在已登录时**静默上传, 绝不弹登录窗——本地导入不该
        # 强制用户登录云端(owner 多次反馈)。要同步云端请点工具栏的「上传」按钮(那里才提示登录)。
        try:
            self._cloud_sync_action(direction="upload", silent_if_logged_out=True)
        except Exception as e:
            print(f"scope cloud upload warning: {e}")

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
        for i in sel:
            if 0 <= i < len(all_rows):
                c = str(all_rows[i].raw_cells.get("code") or "")
                if c:
                    codes.append(c)
        codes = [c for c in dict.fromkeys(codes) if c]
        if not codes:
            QMessageBox.information(self, "删除选中行", "请先选中要删除的科目释义行。")
            return
        if (
            QMessageBox.question(self, "删除选中行", f"确认删除 {len(codes)} 条科目释义？")
            != QMessageBox.StandardButton.Yes
        ):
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
            QMessageBox.warning(self, "删除选中行", f"删除失败：\n{e}")
            return
        self._v2_reload_cost_code_index()

    def _v2_import_project_budget(self) -> None:
        """项目预算工作簿「导入预算…」: 多选预算文件 → 扫描每个工作表(表头/列标签/项目匹配)
        → 弹窗确认匹配(可改/可不导入) → 逐个建版本(识别 Cost Code + 取汇总行金额) → 刷新工作簿。"""
        if self._costflow_db is None:
            return
        from costflow.services.permissions import ACTION_IMPORT_BUDGET

        if not self._v2_guard_import(ACTION_IMPORT_BUDGET, "项目预算导入"):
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
            "选择预算文件(可多选)",
            self.script_dir(),
            "Excel/CSV (*.xlsx *.xls *.xlsm *.csv)",
        )
        if not paths:
            return
        resolver = self._v2_project_resolver() if hasattr(self, "_v2_project_resolver") else None
        try:
            scans = scan_budget_files(self._costflow_db, paths, resolver)
        except Exception as e:
            QMessageBox.warning(self, "导入预算", f"读取预算文件失败：\n{e}")
            return
        if not scans:
            QMessageBox.information(self, "导入预算", "未在所选文件里找到工作表。")
            return
        projects = [
            (str(r["project_id"]), str(r["project_name"] or ""))
            for r in MasterDataMirrorDAO(self._costflow_db).list_projects("local")
        ]
        dlg = BudgetProjectMatchDialog(scans, projects, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        selections = dlg.selections()
        if not selections:
            QMessageBox.information(
                self, "导入预算", "没有可导入的工作表(未选择项目或全部勾选了不导入)。"
            )
            return
        user = self._v2_current_user_name() if hasattr(self, "_v2_current_user_name") else "local"
        business_api_mode = business_api_read_models_enabled(self._costflow_db)
        dao = None if business_api_mode else ProjectBudgetVersionDAO(self._costflow_db)
        budget_api = (
            BusinessApiProjectBudgetVersionMutationAdapter(self._costflow_db, self._costflow_cloud)
            if business_api_mode
            else None
        )
        from costflow.services.project_budget_workbook import read_styled_sheets

        imported = 0
        # #1 加速: 扫描只读值; 这里只对「选中的 sheet」按文件重读完整带样式网格(每文件一次、
        # only_sheets 限定), 没选的 sheet 不做昂贵的带样式解析。富快照仅用于选中导入的 sheet。
        styled_by_file: dict = {}
        for scan, pid, pname in selections:
            path = scan.get("path")
            if scan.get("values_only") and path:
                cache = styled_by_file.get(path)
                if cache is None:
                    wanted = {
                        s.get("sheet_name") for s, _p, _n in selections if s.get("path") == path
                    }
                    try:
                        sheets, _err = read_styled_sheets(
                            path, with_styles=True, only_sheets=wanted
                        )
                        cache = {str(n): g for n, g in sheets}
                    except Exception as e:  # noqa: BLE001
                        print(f"budget styled re-read warning: {e}")
                        cache = {}
                    styled_by_file[path] = cache
                full = cache.get(str(scan.get("sheet_name")))
                if full is not None:
                    scan = {**scan, "grid": full, "values_only": False}
            try:
                payload = build_version_payload(
                    scan, pid, pname, self._costflow_cost_codes, imported_by=user
                )
                payload["version_id"] = str(uuid.uuid4())
                payload["tab_alias"] = pname or pid
                if business_api_mode:
                    budget_api.import_version(
                        project_uid=pid,
                        version=payload,
                        source_window="project_budget_import",
                    )
                else:
                    dao.add_version("local", pid, payload)
                imported += 1
            except Exception as e:  # noqa: BLE001 — 单个 sheet 失败不应中断其它
                if business_api_mode:
                    QMessageBox.warning(self, "导入预算", f"导入预算失败：\n{e}")
                    return
                print(f"budget import warning ({scan.get('sheet_name')}): {e}")
        # ★只 reload 一次: 从非预算视角导入时, 切换视角的刷新链已 reload 工作簿; 若再 explicit
        # reload 一次 → 主线程把每个项目预算重解析两遍 → owner 报障「导入后重算卡死」。
        # 故: 不在预算视角 → 靠切换链 reload; 已在预算视角(切换会短路不刷新) → 手动 reload 一次。
        wb = getattr(self, "_v2_budget_workbook", None)
        try:
            from costflow.views.grid_columns import ViewMode

            if getattr(self, "_v2_view_mode", None) != ViewMode.PROJECT_BUDGET:
                self._v2_on_view_mode_changed(ViewMode.PROJECT_BUDGET)
            elif wb is not None:
                wb.reload()
        except Exception as e:
            print(f"budget view switch warning: {e}")
            if wb is not None:
                wb.reload()
        QMessageBox.information(self, "导入预算", f"已导入 {imported} 个项目预算。")
        # ★Bug1 修改记录补漏(owner 2026-06-24): 一次导入 = 一条汇总「修改记录」(导入的预算版本数 + 文件清单)。
        import os as _os

        self._v2_log_bulk_import(
            entity_type="budget",
            row_count=imported,
            file_name=", ".join(_os.path.basename(p or "") for p in (paths or [])),
            view_label="项目预算导入",
            label=f"项目预算导入·{imported} 个项目",
        )

    def _v2_import_budget_file(self) -> None:
        """Top-toolbar "手动导入 → Budget 文件" entry point.

        Auto-detects column headers; falls back to a manual mapping dialog
        when the required ``cost_code`` column can't be located.
        """
        if self._costflow_db is None:
            QMessageBox.warning(self, "导入 Budget", "数据库未初始化，无法导入。")
            return
        from costflow.services.permissions import ACTION_IMPORT_BUDGET

        if not self._v2_guard_import(ACTION_IMPORT_BUDGET, "导入 Budget"):
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 Budget 文件",
            self.script_dir(),
            "Tabular Files (*.xlsx *.xls *.csv);;Excel Files (*.xlsx *.xls);;CSV Files (*.csv)",
        )
        if not path:
            return
        try:
            from costflow.services.budget_import import import_budget_file
        except Exception as e:
            QMessageBox.critical(self, "导入 Budget", f"加载导入模块失败:\n{e}")
            return

        report = import_budget_file(
            path,
            self._costflow_db,
            valid_cost_codes=self._v2_valid_cost_codes(),
        )
        if report.needs_manual_mapping:
            try:
                from costflow.views.column_mapping_dialog import (
                    ColumnMappingDialog,
                    TargetSpec,
                )

                targets = [
                    TargetSpec("cost_code", "Cost Code", required=True, hint="例如 01-00-0000"),
                    TargetSpec("item", "预算清单项"),
                    TargetSpec("description", "清单说明"),
                    TargetSpec("quantity", "工程量"),
                    TargetSpec("unit", "单位"),
                    TargetSpec("unit_price", "单价"),
                    TargetSpec("budget", "预算金额"),
                    TargetSpec("remark", "备注"),
                ]
                dlg = ColumnMappingDialog(
                    report.source_columns, targets, title="Budget 列匹配", parent=self
                )
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
                column_map = {k: v for k, v in dlg.selection().items() if v}
                report = import_budget_file(
                    path,
                    self._costflow_db,
                    column_map=column_map,
                    valid_cost_codes=self._v2_valid_cost_codes(),
                )
            except Exception as e:
                QMessageBox.critical(self, "导入 Budget", f"列匹配失败:\n{e}")
                return

        if report.errors:
            QMessageBox.warning(self, "导入 Budget", "导入失败:\n" + "\n".join(report.errors))
            return
        QMessageBox.information(
            self,
            "导入完成",
            f"已导入 {report.rows_imported:,} 行（跳过 {report.rows_skipped:,} 行）。\n\n"
            "识别到的列映射:\n"
            + "\n".join(f"  • {k}: {v}" for k, v in report.matched_columns.items()),
        )
        self._v2_refresh_grid()

    def _v2_import_online_source_file(self, source_key: str) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, "导入线上源文件", "数据库未初始化，无法导入。")
            return
        from costflow.services.permissions import ACTION_IMPORT_SOURCE_DATA

        if not self._v2_guard_import(ACTION_IMPORT_SOURCE_DATA, "导入线上源文件"):
            return
        if source_key == SOURCE_RAMP:
            title = "选择 Ramp 导出文件"
            file_filter = (
                "Ramp Files (*.xlsx *.xlsm *.csv *.zip);;"
                "Excel Files (*.xlsx *.xlsm);;CSV Files (*.csv);;ZIP Files (*.zip)"
            )
        elif source_key == SOURCE_PAYMENT_LARK:
            title = "选择 Payment Lark 导出工作簿"
            file_filter = "Excel/CSV Files (*.xlsx *.xlsm *.csv);;Excel Files (*.xlsx *.xlsm);;CSV Files (*.csv)"
        else:
            title = "选择 Speed Lark 导出工作簿"
            file_filter = "Excel/CSV Files (*.xlsx *.xlsm *.csv);;Excel Files (*.xlsx *.xlsm);;CSV Files (*.csv)"
        path, _ = QFileDialog.getOpenFileName(self, title, self.script_dir(), file_filter)
        if not path:
            return
        try:
            from costflow.constants import SOURCE_LABELS
            from costflow.integrations.source_ingestion import ingest_source_artifact

            business_api_mode, import_adapter, import_adapter_error = (
                self._build_flow_source_import_adapter()
            )
            if business_api_mode and import_adapter is None:
                message = "cloud source import setup failed"
                if import_adapter_error is not None:
                    message = f"{message}:\n{import_adapter_error}"
                QMessageBox.warning(self, title, message)
                return
            report = ingest_source_artifact(
                source_key,
                path,
                self._costflow_db,
                import_adapter=import_adapter,
            )
        except Exception as e:
            QMessageBox.critical(self, title, f"导入模块执行失败:\n{e}")
            return
        label = SOURCE_LABELS.get(source_key, source_key)
        if report.errors:
            QMessageBox.warning(self, title, f"{label} 导入失败:\n" + "\n".join(report.errors))
            return
        QMessageBox.information(self, title, f"{label} 已导入 {report.rows_imported:,} 行。")
        self.load_default_excel(startup=True, allow_during_refresh=True)

    def _v2_import_external_cost_file(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, "导入线上动态成本", "数据库未初始化，无法导入。")
            return
        from costflow.services.permissions import ACTION_IMPORT_SOURCE_DATA

        if not self._v2_guard_import(ACTION_IMPORT_SOURCE_DATA, "导入线上动态成本"):
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择线上动态成本文件",
            self.script_dir(),
            "Tabular Files (*.xlsx *.xls *.csv);;Excel Files (*.xlsx *.xls);;CSV Files (*.csv)",
        )
        if not path:
            return
        self._start_data_source_import("file", path)

    def _v2_import_external_cost_feishu(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, "导入飞书数据源", "数据库未初始化，无法导入。")
            return
        from costflow.services.permissions import ACTION_IMPORT_SOURCE_DATA

        if not self._v2_guard_import(ACTION_IMPORT_SOURCE_DATA, "导入飞书数据源"):
            return
        url, ok = QInputDialog.getText(
            self,
            "飞书线上动态成本链接",
            "请输入飞书 base/wiki/sheets 表格链接：",
        )
        if not ok or not clean_text(url):
            return
        app_id = ""
        app_secret = ""
        try:
            from costflow.services.data_sources import (
                load_feishu_credentials,
                store_feishu_credentials,
            )

            app_id, app_secret = load_feishu_credentials()
            if not app_id:
                app_id, ok = QInputDialog.getText(self, "飞书鉴权", "请输入 Feishu/Lark App ID：")
                if not ok or not clean_text(app_id):
                    return
            if not app_secret:
                app_secret, ok = QInputDialog.getText(
                    self,
                    "飞书鉴权",
                    "请输入 Feishu/Lark App Secret：",
                    QLineEdit.EchoMode.Password,
                )
                if not ok or not clean_text(app_secret):
                    return
            store_feishu_credentials(clean_text(app_id), clean_text(app_secret))
        except Exception as e:
            QMessageBox.warning(self, "飞书鉴权", f"读取或保存飞书凭据失败：\n{e}")
            return
        self._start_data_source_import(
            "feishu", clean_text(url), app_id=clean_text(app_id), app_secret=clean_text(app_secret)
        )

    def _start_data_source_import(
        self, mode: str, value: str, *, app_id: str = "", app_secret: str = ""
    ) -> None:
        if (
            self._data_source_import_worker is not None
            and self._data_source_import_worker.isRunning()
        ):
            QMessageBox.information(self, "数据源导入", "已有数据源导入任务正在运行，请稍候。")
            return
        import_adapter = None
        business_api_mode = False
        import_adapter_error: Exception | None = None
        try:
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            business_api_mode = business_api_read_models_enabled(self._costflow_db)
            if business_api_mode:
                from costflow.services.business_api_source_imports import (
                    BusinessApiExternalCostImportAdapter,
                )

                import_adapter = BusinessApiExternalCostImportAdapter(
                    self._costflow_db,
                    getattr(self, "_costflow_cloud", None),
                )
        except Exception as e:
            import_adapter_error = e
            print(f"data source import adapter warning: {e}")
        if business_api_mode and import_adapter is None:
            message = "cloud source import setup failed"
            if import_adapter_error is not None:
                message = f"{message}:\n{import_adapter_error}"
            QMessageBox.warning(self, "Data Source Import", message)
            return
        worker = DataSourceImportWorker(
            mode,
            value,
            self._costflow_db,
            import_adapter=import_adapter,
            source_key="scope.dynamic_cost",
            app_id=app_id,
            app_secret=app_secret,
            valid_cost_codes=self._v2_valid_cost_codes(),
            parent=self,
        )
        self._data_source_import_worker = worker
        dlg = QProgressDialog("正在导入并校验数据源…", "取消", 0, 0, self)
        dlg.setWindowTitle("数据源导入")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.canceled.connect(worker.requestInterruption)
        self._data_source_import_progress = dlg
        worker.finished_ok.connect(self._on_data_source_import_finished)
        worker.failed.connect(self._on_data_source_import_failed)
        worker.finished.connect(lambda: setattr(self, "_data_source_import_worker", None))
        worker.finished.connect(
            lambda: (
                self._data_source_import_progress.close()
                if self._data_source_import_progress
                else None
            )
        )
        worker.start()
        dlg.show()

    def _on_data_source_import_finished(self, report) -> None:
        try:
            self._load_source_meta()
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=False)
            QMessageBox.information(
                self,
                "数据源导入完成",
                f"已导入 {report.rows_imported:,} 行线上动态成本（跳过 {report.rows_skipped:,} 行）。\n\n"
                "识别到的列映射:\n"
                + "\n".join(f"  • {k}: {v}" for k, v in report.matched_columns.items()),
            )
            self._v2_refresh_grid()
        except Exception as e:
            QMessageBox.warning(self, "数据源导入", f"导入后刷新失败：\n{e}")

    def _on_data_source_import_failed(self, message: str) -> None:
        self._load_source_meta()
        QMessageBox.warning(self, "数据源导入失败", message or "未知错误")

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
        import json
        from collections import defaultdict

        out: dict = defaultdict(list)
        if self._costflow_db is None:
            return dict(out)

        def _cell(values, f2i, r, field):
            i = f2i.get(field)
            if i is None or not (0 <= r < len(values)):
                return ""
            row = values[r]
            return row[i] if 0 <= i < len(row) else ""

        try:
            from costflow.db import ProjectBudgetVersionDAO
            from costflow.services.cost_code_utils import normalise_cost_code
            from costflow.services.project_budget_workbook import field_index_map

            idx = getattr(self, "_costflow_cost_codes", None)
            dao = ProjectBudgetVersionDAO(self._costflow_db)
            pids = [str(p) for p in (project_ids or [])]
            # 修#9.2: version_override 为空时一次批量取当前版本(替代逐 pid current_for_project
            # 的 N+1); version_override(后评估选特定历史版本)仍逐 pid get_version(通常单项目)。
            current_by_pid = {} if version_override else dao.current_for_projects("local", pids)
            for pid in pids:
                if version_override:
                    ver = dao.get_version("local", pid, str(version_override))
                else:
                    ver = current_by_pid.get(pid)
                if ver is None or int(ver["is_deleted"] or 0):
                    continue
                try:
                    grid = json.loads(ver["snapshot_json"] or "{}")
                    recognized = json.loads(ver["recognized_json"] or "{}")
                    label_map = json.loads(ver["column_label_map_json"] or "{}")
                except (ValueError, TypeError):
                    continue
                values = (grid or {}).get("values") or []
                f2i = field_index_map(label_map)
                # Step 1b (owner Q2): 汇总行若是「用户手动指定」(summary_row_manual=1), 只统计该行
                # 及以上的预算明细——其下面的行(项目级加价 / 被排除明细)不计入逐码预算与合计;
                # 自动检测的汇总行 / 旧库(manual=0) 则照计全部行(向后兼容)。合计行(footer)另由
                # _v2_budget_grand_total 锚定 budget_amount(=汇总行金额, 手动时即手动汇总行金额)。
                summary_manual = False
                summary_idx = -1
                try:
                    summary_manual = bool(ver["summary_row_manual"])
                    summary_idx = int(ver["summary_row_index"])
                except (KeyError, IndexError, TypeError, ValueError):
                    pass
                # 按行序处理, 给每行打两个标记(求和「身份证」+ 三态用):
                #   is_breakdown: Cost Code 单元格为空、靠继承上一行得到码的行 = 明细拆解行。
                #     presenter._budget_contrib_rows 据科目行形态三态求和(带量价=清单明细+拆解都计 / 无量价
                #     有金额=纯小计只计自己 / 无量价无金额=码头计拆解)。
                #   is_rolled: 锚行「写明的码规范化后 != 识别码」= 它被归并/改配到别的码(如 Basement
                #     03-30-0000→03-00-0000 / Stucco 09-24-0000→07-24-0000)。明细行继承同码锚行。
                #     presenter._code_budget_own 据此「逐码 own 只算 explicit==识别码的自身行」, 归并进来的
                #     is_rolled 行当该码 breakdown 不重复加(防 03-00-0000 的 L1 小计被 Basement 双计成 738k)。
                cur_bare = None
                cur_rolled = False
                cur_explicit = ""
                for r_str, rec in sorted(
                    (recognized or {}).items(),
                    key=lambda kv: int(kv[0]) if str(kv[0]).lstrip("-").isdigit() else 0,
                ):
                    try:
                        r = int(r_str)
                    except (ValueError, TypeError):
                        continue
                    if summary_manual and 0 <= summary_idx < r:
                        continue  # Step 1b: 手动汇总行之下的明细不计入
                    combined = str((rec or {}).get("cost_code") or "")
                    if not combined:
                        continue
                    bare = combined
                    if idx is not None:
                        ent = idx.get(combined)
                        bare = ent.code if ent is not None else combined
                    raw_cc = str(_cell(values, f2i, r, "cost_code") or "").strip()
                    if raw_cc:
                        ex_tok = raw_cc.split()[0] if raw_cc.split() else ""
                        ex = normalise_cost_code(ex_tok)
                        cur_bare = bare
                        cur_rolled = bool(ex) and ex != bare
                        cur_explicit = ex
                        is_rolled = cur_rolled
                        row_explicit = ex
                    else:
                        is_rolled = cur_rolled if cur_bare == bare else False
                        # 明细拆解行继承锚行的「写明码」(供 #2 跨围栏校验按分部/段统计移入移出)。
                        row_explicit = cur_explicit if cur_bare == bare else ""
                    out[bare].append(
                        {
                            "item": str(_cell(values, f2i, r, "item") or ""),
                            "description": str(_cell(values, f2i, r, "description") or ""),
                            "quantity": _cell(values, f2i, r, "quantity"),
                            "unit": str(_cell(values, f2i, r, "unit") or ""),
                            "unit_price": _cell(values, f2i, r, "unit_price"),
                            "budget": _cell(values, f2i, r, "budget"),
                            "remark": str(_cell(values, f2i, r, "remark") or ""),
                            "project_id": str(pid),
                            "is_breakdown": not bool(raw_cc),
                            "is_rolled": is_rolled,
                            "explicit": row_explicit,
                        }
                    )
        except Exception as e:
            print(f"_v2_load_project_budgets_by_code warning: {e}")
        return dict(out)

    def _v2_budget_grand_total(self, project_ids) -> float:
        """各项目当前预算版本的「合计行金额」(``budget_amount`` = Excel 合计行/权威总额)之和。

        owner 2026-06-13「求和身份证」: 科目视角预算合计直接锚定此值, 不靠逐码累加凑——归并到上级码
        的非标预算(Basement 等)会被叶子去重丢、或尾部加价(61 Irving Contingency)在分部层级之外,
        任何逐码求和都凑不出 Excel 总额; 唯有预算表自己的合计行金额是权威。"""
        if self._costflow_db is None:
            return 0.0
        total = 0.0
        try:
            from costflow.db import ProjectBudgetVersionDAO

            dao = ProjectBudgetVersionDAO(self._costflow_db)
            # 修#9.2: 一次批量取当前版本(替代逐 pid current_for_project 的 N+1);
            # 按 project_ids 原顺序累加, float 求和顺序不变 → 与逐条逐字节相同。
            ver_by_pid = dao.current_for_projects("local", [str(p) for p in (project_ids or [])])
            for pid in project_ids or []:
                ver = ver_by_pid.get(str(pid))
                if ver is None:
                    continue
                try:
                    total += float(ver["budget_amount"] or 0.0)
                except (TypeError, ValueError, KeyError):
                    pass
        except Exception as e:  # noqa: BLE001 — 取数失败不应中断渲染
            print(f"_v2_budget_grand_total warning: {e}")
        return round(total, 2)

    def _v2_budget_total_by_project(self, project_ids) -> dict:
        """各项目「合计行金额」(``budget_amount``)逐项目返回 ``{project_id: round(amount, 2)}``。

        修#9.4: 付款视角原先逐 pid 调 ``_v2_budget_grand_total({pid})``(N 次 current_for_project);
        这里一次批量取当前版本。每项目值 = ``round(float(budget_amount or 0), 2)``, 与
        ``_v2_budget_grand_total`` 单项目调用**逐字节相同**(单 pid 求和即该值)。无当前版本 / 取数失败
        的项目记 ``0.0``(与老逐 pid 的 ``continue`` / 异常吞掉返回 0.0 一致)。"""
        pids = [str(p) for p in (project_ids or [])]
        if self._costflow_db is None:
            return {pid: 0.0 for pid in pids}
        try:
            from costflow.db import ProjectBudgetVersionDAO

            dao = ProjectBudgetVersionDAO(self._costflow_db)
            ver_by_pid = dao.current_for_projects("local", pids)
        except Exception as e:  # noqa: BLE001 — 取数失败不应中断渲染
            print(f"_v2_budget_total_by_project warning: {e}")
            ver_by_pid = {}
        out: dict = {}
        for pid in pids:
            ver = ver_by_pid.get(pid)
            if ver is None:
                out[pid] = 0.0
                continue
            try:
                out[pid] = round(float(ver["budget_amount"] or 0.0), 2)
            except (TypeError, ValueError, KeyError):
                out[pid] = 0.0
        return out

    def _v2_load_external_costs(self) -> dict:
        """Return imported online dynamic-cost snapshots keyed by Cost Code."""
        return self._v2_cached_refresh_input(
            "external_costs", self._v2_load_external_costs_uncached
        )

    def _v2_load_external_costs_uncached(self) -> dict:
        if self._costflow_db is None:
            return {}
        try:
            from costflow.services.business_api_read_models import (
                load_external_costs_for_desktop,
            )

            result = load_external_costs_for_desktop(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
                source_key="scope.dynamic_cost",
            )
            return dict(result.rows_by_cost_code)
        except Exception as e:
            print(f"_v2_load_external_costs warning: {e}")
            return {}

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

    def _v2_cost_code_override_service(self):
        """惰性初始化 CostCodeOverrideService 单例(与 main_window 同生命周期)。"""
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
        """owner 2026-06-24 大改造: 把科目视角的待发生/已发生/备注手改路由到新表 + 三态切换。

        row_id 形如 ``cc-{code}``; col_key ∈ {subject_unincurred_dynamic_cost,
        subject_incurred_dynamic_cost, subject_unincurred_remark}。返回 True 表示已落新表;
        False 表示项目 scope 不唯一无法归属, 调用方应回退到 ``_v2_save_analysis_override``。

        若该码在 cost_codes 字典里有后代 → set_parent(级联软删后代叶子覆盖); 否则 set_leaf
        (顺手作废祖先覆盖)。两者在 CostCodeOverrideService 内部统一审计 + 同步入队。
        """
        try:
            rid = str(row_id or "")
            if not rid.startswith("cc-"):
                return False
            cost_code = rid[3:]
            if not cost_code:
                return False
            field_map = {
                "subject_unincurred_dynamic_cost": "unincurred",
                "subject_incurred_dynamic_cost": "incurred",
                "subject_unincurred_remark": "unincurred_remark",
            }
            fk = field_map.get(str(col_key))
            if not fk:
                return False
            project_id = self._v2_active_scope_single_project_id()
            if not project_id:
                return False  # 跨项目 scope, 回退到旧 blob 兜底
            service = self._v2_cost_code_override_service()
            if service is None:
                return False
            from costflow.cost_rollup import code_ancestors, code_level

            # 后代集合: 字典里所有 code 的祖先链含本 code 的, 都是后代
            cc_idx = getattr(self, "_costflow_cost_codes", None)
            descendants: list[str] = []
            if cc_idx is not None:
                for ent in getattr(cc_idx, "ordered", []) or []:
                    other = str(getattr(ent, "code", "") or "")
                    if not other or other == cost_code:
                        continue
                    if cost_code in code_ancestors(other):
                        descendants.append(other)
            user_id = ""
            try:
                user_id = self._current_user_id() or ""
            except Exception:
                pass
            # owner 2026-06-26 (560 报障): 待发生可编辑层 = 二级 + 一级(三级只读)。**按层级路由**(不再按
            # 有无后代 —— 二级有三级后代会被误判成父级):
            #   一级 → set_parent: 清空其下后代(二级)的同字段覆盖(三态: 父改→子空)。
            #   二级 → set_leaf: 作废一级祖先覆盖(三态: 改子→父回归 Σ二级)。三级只读不应到达。
            if code_level(cost_code) == 1:
                service.set_parent(
                    project_id,
                    cost_code,
                    fk,
                    value,
                    all_descendants=descendants,
                    user_id=user_id,
                )
            else:
                service.set_leaf(
                    project_id,
                    cost_code,
                    fk,
                    value,
                    user_id=user_id,
                )
            return True
        except Exception as e:
            print(f"_v2_save_cost_code_override warning: {e}")
            return False
