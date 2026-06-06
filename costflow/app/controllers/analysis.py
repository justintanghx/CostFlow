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
    QFormLayout,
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
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
)

from costflow.app.controllers.editing import CellEditCommand
from costflow.constants import (
    SOURCE_PAYMENT_LARK,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.paths import inputs_dir
from costflow.text_utils import clean_text
from costflow.workers import AIAnalyzeWorker, DataSourceImportWorker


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
        layout.addWidget(QLabel("常用视角："))
        self._v2_home_view_buttons = {}
        for mode_value, label, action_id in (
            ("cost_summary", "成本汇总", "view.cost_summary"),
            ("project_info", "项目信息", "view.project_info"),
            ("flow", "流程视角", "view.flow"),
            ("contract", "合约视角", "view.contract"),
            ("cost_code", "科目视角", "view.cost_code"),
            ("supplier", "供应商视角", "view.supplier"),
            ("metrics", "指标分析", "view.metrics"),
            ("fee_category", "费用类别视角", "view.fee_category"),
        ):
            btn = QToolButton(bar)
            btn.setText(label)
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.clicked.connect(
                lambda _checked=False, aid=action_id: self._v2_on_toolbar_action(aid, {})
            )
            layout.addWidget(btn)
            self._v2_home_view_buttons[mode_value] = btn
        layout.addStretch()
        return bar

    def _v2_create_summary_filter_button(self, parent=None):
        btn = QToolButton(parent or self)
        btn.setText("成本汇总筛选 ▾")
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
        self._v2_open_scoped_profile_picker("cost_owner", "按成本经办人展示")

    def _v2_open_scoped_project_type_picker(self) -> None:
        self._v2_open_scoped_profile_picker("project_type", "按项目类型展示")

    def _v2_open_scoped_profile_picker(self, field_key: str, title: str) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, title, "数据库未初始化。")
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
        layout.addWidget(QLabel("请选择一个或多个作用域：", dlg))
        selector = QListWidget(dlg)
        selector.setObjectName("scoped_profile_picker_list")
        for value in values:
            item = QListWidgetItem(value, selector)
            item.setData(Qt.ItemDataRole.UserRole, value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
        layout.addWidget(selector, 1)
        buttons = QHBoxLayout()
        btn_cancel = QPushButton("取消", dlg)
        btn_open = QPushButton("打开独立窗口", dlg)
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
                QMessageBox.information(dlg, title, "请至少选择一个作用域。")
                return
            self._v2_open_scoped_cost_summary_window(field_key, chosen[0], scope_keys=chosen)
            dlg.accept()

        btn_open.clicked.connect(open_checked)
        dlg.exec()

    def _v2_add_cost_summary_custom_column(self, label: str, column_key: str = "") -> None:
        from costflow.services.project_views import CustomColumnService, VIEW_COST_SUMMARY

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
        CustomColumnService(self._costflow_db).add_column(
            VIEW_COST_SUMMARY,
            column_key,
            label,
            created_by="local",
        )
        self._v2_refresh_grid()

    def _v2_cost_summary_custom_columns_allowed(self) -> bool:
        if self._costflow_db is None:
            return False
        try:
            from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService

            decision = PermissionService(self._costflow_db).check(
                "local",
                ACTION_EDIT_BUSINESS,
                scope={},
            )
            if decision.allowed:
                return True
            QMessageBox.warning(self, "成本汇总自定义列", f"当前用户无权限管理自定义列：\n{decision.reason}")
            return False
        except Exception as e:
            QMessageBox.warning(self, "成本汇总自定义列", f"权限检查失败：\n{e}")
            return False

    def _v2_cost_summary_custom_column_records(self, *, include_deleted: bool = True) -> list[dict]:
        from costflow.services.project_views import CustomColumnService, VIEW_COST_SUMMARY

        if self._costflow_db is None:
            return []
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

    def _v2_soft_delete_cost_summary_custom_column(self, column_key: str) -> None:
        from costflow.services.project_views import CustomColumnService, VIEW_COST_SUMMARY

        if self._costflow_db is None or not self._v2_cost_summary_custom_columns_allowed():
            return
        CustomColumnService(self._costflow_db).soft_delete_column(
            VIEW_COST_SUMMARY,
            str(column_key or ""),
            user_id="local",
        )
        self._v2_hidden_keys.discard(str(column_key or ""))
        self._v2_persist_hidden_keys()
        self._v2_refresh_grid()

    def _v2_restore_cost_summary_custom_column(self, column_key: str) -> None:
        from costflow.services.project_views import CustomColumnService, VIEW_COST_SUMMARY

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
        CustomColumnService(self._costflow_db).add_column(
            VIEW_COST_SUMMARY,
            column_key,
            str(row.get("label") or column_key),
            value_type=str(row.get("value_type") or "text"),
            order_index=int(row.get("order_index") or 1000),
            created_by="local",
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
                Qt.CheckState.Unchecked if deleted or column_key in hidden else Qt.CheckState.Checked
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
        from costflow.services.project_views import CustomColumnService, VIEW_PROJECT_INFO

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
        CustomColumnService(self._costflow_db).add_column(
            VIEW_PROJECT_INFO,
            column_key,
            label,
            created_by="local",
        )
        self._v2_refresh_grid()

    def _v2_project_info_custom_columns_allowed(self) -> bool:
        if self._costflow_db is None:
            return False
        try:
            from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService

            decision = PermissionService(self._costflow_db).check(
                "local",
                ACTION_EDIT_BUSINESS,
                scope={},
            )
            if decision.allowed:
                return True
            QMessageBox.warning(self, "项目信息自定义列", f"当前用户无权限管理自定义列：\n{decision.reason}")
            return False
        except Exception as e:
            QMessageBox.warning(self, "项目信息自定义列", f"权限检查失败：\n{e}")
            return False

    def _v2_project_info_custom_column_records(self, *, include_deleted: bool = True) -> list[dict]:
        from costflow.services.project_views import CustomColumnService, VIEW_PROJECT_INFO

        if self._costflow_db is None:
            return []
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
        from costflow.services.project_views import CustomColumnService, VIEW_PROJECT_INFO

        if self._costflow_db is None or not self._v2_project_info_custom_columns_allowed():
            return
        CustomColumnService(self._costflow_db).soft_delete_column(
            VIEW_PROJECT_INFO,
            str(column_key or ""),
            user_id="local",
        )
        self._v2_hidden_keys.discard(str(column_key or ""))
        self._v2_persist_hidden_keys()
        self._v2_refresh_grid()

    def _v2_restore_project_info_custom_column(self, column_key: str) -> None:
        from costflow.services.project_views import CustomColumnService, VIEW_PROJECT_INFO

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
        CustomColumnService(self._costflow_db).add_column(
            VIEW_PROJECT_INFO,
            column_key,
            str(row.get("label") or column_key),
            value_type=str(row.get("value_type") or "text"),
            order_index=int(row.get("order_index") or 1000),
            created_by="local",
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
                Qt.CheckState.Unchecked if deleted or column_key in hidden else Qt.CheckState.Checked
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
        btn = getattr(self, "_v2_summary_project_btn", None)
        if btn is None:
            return
        menu = QMenu(btn)
        state = self._v2_load_summary_display_filter()
        active_count = sum(len(values) for values in state.values()) + len(self._v2_load_summary_project_filter())
        menu.addAction("打开筛选汇总展示项目…", self._v2_open_summary_display_filter_dialog)
        menu.addAction("清除筛选，展示所有项目", self._v2_clear_summary_display_filter)
        menu.addSeparator()
        menu.addAction("插入成本汇总自定义列…", self._v2_open_cost_summary_custom_column_dialog)
        menu.addAction("管理成本汇总自定义列/列显示…", self._v2_open_cost_summary_columns_manager)
        menu.addAction("按成本经办人展示…", self._v2_open_scoped_cost_owner_picker)
        menu.addAction("按项目类型展示…", self._v2_open_scoped_project_type_picker)
        if active_count:
            menu.addSeparator()
            menu.addAction(f"当前已选条件：{active_count} 项").setEnabled(False)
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
                row.cells.get("summary_source_project_tokens", ""),
                row.cells.get("summary_mapped_projects", ""),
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
            {str(row["project_type"] or "") for row in rows if str(row["project_type"] or "").strip()}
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
                Qt.CheckState.Checked if project_id in checked_project_ids else Qt.CheckState.Unchecked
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

        # --- 手动导入数据库 ---
        if action_id.startswith("manual_import."):
            if action_id == "manual_import.format_help":
                try:
                    from costflow.views.import_help_dialog import ImportHelpDialog

                    ImportHelpDialog(self).exec()
                except Exception as e:
                    print(f"ImportHelpDialog failed: {e}")
                    # Fall back to the legacy summary if the new dialog fails.
                    self.show_excel_requirements()
            elif action_id == "manual_import.budget":
                self._v2_import_budget_file()
            elif action_id == "manual_import.dynamic_cost":
                self._v2_import_external_cost_file()
            elif action_id == "manual_import.feishu_dynamic_cost":
                self._v2_import_external_cost_feishu()
            elif action_id == "manual_import.scope":
                self._v2_import_scope_file()
            elif action_id == "manual_import.speed_lark":
                self._v2_import_online_source_file(SOURCE_SPEED_LARK)
            elif action_id == "manual_import.payment_lark":
                self._v2_import_online_source_file(SOURCE_PAYMENT_LARK)
            elif action_id == "manual_import.ramp":
                self._v2_import_online_source_file(SOURCE_RAMP)
            else:
                self.select_excel_file()
            return

        # --- 导出数据库 ---
        if action_id.startswith("export."):
            mode = "excel" if action_id.endswith(".xlsx") else "csv"
            self.export_data(mode)
            return

        # --- 保存及同步 ---
        if action_id == "save.local":
            self._v2_save_local()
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
        if action_id == "view.cost_code" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.COST_CODE)
            return
        if action_id == "view.contract" and ViewMode is not None:
            self._v2_on_view_mode_changed(ViewMode.CONTRACT)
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
        if action_id == "acceptance.open":
            self._v2_open_plan_acceptance()
            return
        if action_id == "reports.browser":
            self._v2_open_report_browser()
            return
        if action_id == "modules.contract_ledger":
            self._v2_open_contract_ledger_browser()
            return
        if action_id == "modules.labor_analysis":
            self._v2_open_labor_analysis()
            return
        if action_id == "modules.worker_maintenance":
            self._v2_open_worker_maintenance()
            return
        if action_id == "modules.supplier_maintenance":
            self._v2_open_supplier_maintenance()
            return
        if action_id == "modules.master_data":
            self._v2_open_master_data_dialog()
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
        if action_id == "ai.analyze_filtered":
            self._v2_prepare_ai_analysis()
            return
        if action_id == "ai.settings":
            self._open_ai_settings()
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

    def _v2_upsert_contract_ledger_row(self, values: dict) -> str:
        from costflow.services.special_modules import ContractLedgerRow, ContractLedgerService

        row = ContractLedgerRow(
            contract_no=str(values.get("contract_no") or "").strip(),
            contract_name=str(values.get("contract_name") or "").strip(),
            vendor=str(values.get("vendor") or "").strip(),
            vendor_id=str(values.get("vendor_id") or "").strip(),
            contract_amount=float(values.get("contract_amount") or 0.0),
            contract_split_scope_cost_code=str(
                values.get("contract_split_scope_cost_code") or values.get("scope_cost_code") or ""
            ).strip(),
            contract_split_amount=float(
                values.get("contract_split_amount") or values.get("split_amount") or 0.0
            ),
            payment_terms=str(values.get("payment_terms") or "").strip(),
            signed_date=str(values.get("signed_date") or "").strip(),
            remark=str(values.get("remark") or "").strip(),
            contract_plan_no=str(values.get("contract_plan_no") or "").strip(),
            contract_plan_name=str(values.get("contract_plan_name") or "").strip(),
            project_id=str(values.get("project_id") or "").strip(),
            contract_type=str(values.get("contract_type") or "").strip(),
            contract_status=str(values.get("contract_status") or "draft").strip(),
            contract_kind=str(values.get("contract_kind") or "").strip(),
            attachment_url=str(values.get("attachment_url") or "").strip(),
        )
        if not row.contract_no or not row.contract_name:
            raise ValueError("合同编号和合同名称不能为空")
        return ContractLedgerService(self._costflow_db).upsert_contract(row, updated_by="local")

    def _v2_parse_labor_entries_for_ui(self) -> list:
        from costflow.services.special_modules import (
            LaborProjectResolverService,
            LaborRecognitionService,
            WorkerMasterService,
        )

        service = LaborRecognitionService()
        entries = []
        for rec in list(getattr(self, "_costflow_records", []) or []):
            try:
                entries.extend(
                    service.parse_flow(
                        payee=rec.get("payee"),
                        desc_reason=rec.get("desc_reason"),
                        desc_details=rec.get("desc_details"),
                        amount=float(str(rec.get("amount") or 0).replace(",", "") or 0),
                        request_no=rec.get("request_no"),
                        flow_cost_code=rec.get("sw_cost_code") or rec.get("desc_cost_code"),
                    )
                )
            except Exception as e:
                print(f"labor parse warning: {e}")
        if self._costflow_db is not None and entries:
            try:
                workers = WorkerMasterService(self._costflow_db).list_workers()
                entries = list(service.apply_worker_defaults(tuple(entries), workers))
            except Exception as e:
                print(f"labor worker-default warning: {e}")
            try:
                entries = list(LaborProjectResolverService(self._costflow_db).apply_project_defaults(tuple(entries)))
            except Exception as e:
                print(f"labor project-default warning: {e}")
        return entries

    def _v2_confirm_labor_entries_for_ui(self, entries=None) -> int:
        if self._costflow_db is None:
            return 0
        import json
        import time
        import uuid

        from costflow.db import AuditLogDAO, SyncQueueDAO

        entries = list(entries if entries is not None else self._v2_parse_labor_entries_for_ui())
        now = str(time.time())
        count = 0
        with self._costflow_db.transaction() as conn:
            for entry in entries:
                row_id = str(
                    uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"local:{entry.source_request_no}:{entry.worker_name}:{entry.project_token}:{entry.raw_text}",
                    )
                )
                total_hours = entry.hours
                if total_hours is None and entry.days is not None:
                    total_hours = float(entry.days) * 8.0
                conn.execute(
                    """
                    INSERT INTO cloud_labor_entries(
                        id, org_id, project_id, worker_name, labor_trade,
                        labor_total_hours, labor_total_cost, labor_state,
                        labor_confidence, source_request_no, created_at, updated_at, raw_json
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET
                        project_id=excluded.project_id,
                        worker_name=excluded.worker_name,
                        labor_trade=excluded.labor_trade,
                        labor_total_hours=excluded.labor_total_hours,
                        labor_total_cost=excluded.labor_total_cost,
                        labor_state=excluded.labor_state,
                        labor_confidence=excluded.labor_confidence,
                        source_request_no=excluded.source_request_no,
                        updated_at=excluded.updated_at,
                        raw_json=excluded.raw_json,
                        revision=cloud_labor_entries.revision+1,
                        is_deleted=0,
                        deleted_at=NULL
                    """,
                    (
                        row_id,
                        "local",
                        entry.project_id,
                        entry.worker_name,
                        entry.trade,
                        total_hours,
                        entry.total_cost,
                        "confirmed",
                        entry.confidence,
                        entry.source_request_no,
                        now,
                        now,
                        json.dumps(entry.__dict__, ensure_ascii=False, sort_keys=True),
                    ),
                )
                count += 1
        AuditLogDAO(self._costflow_db).append(
            entity_type="labor_entries",
            entity_key="bulk_confirm",
            action="confirm",
            source_window="labor_analysis",
            created_by="local",
            payload={"count": count},
        )
        SyncQueueDAO(self._costflow_db).enqueue(
            entity_type="labor_entries",
            entity_key="bulk_confirm",
            action="upsert",
            payload={"org_id": "local", "count": count},
        )
        return count

    def _v2_list_confirmed_labor_entries_for_ui(self) -> list[dict]:
        if self._costflow_db is None:
            return []
        import json

        rows = self._costflow_db.fetchall(
            """
            SELECT worker_name, labor_trade, project_id, labor_total_hours,
                   labor_total_cost, labor_state, labor_confidence,
                   source_request_no, raw_json
            FROM cloud_labor_entries
            WHERE org_id='local' AND is_deleted=0
            ORDER BY updated_at DESC, worker_name
            """
        )
        out = []
        for row in rows:
            try:
                raw = json.loads(row["raw_json"] or "{}")
            except (TypeError, ValueError):
                raw = {}
            out.append(
                {
                    "worker_name": row["worker_name"],
                    "labor_trade": row["labor_trade"],
                    "project_id": row["project_id"],
                    "project_name": raw.get("project_name", ""),
                    "labor_total_hours": row["labor_total_hours"],
                    "labor_total_cost": row["labor_total_cost"],
                    "scope_cost_code": raw.get("scope_cost_code", ""),
                    "flow_cost_code": raw.get("flow_cost_code", ""),
                    "source_request_no": row["source_request_no"],
                    "labor_state": row["labor_state"],
                    "labor_confidence": row["labor_confidence"],
                }
            )
        return out

    def _v2_map_supplier_for_ui(self, raw_payee_name: str, vendor_id: str, vendor_name: str):
        from costflow.services.special_modules import SupplierMappingService

        if not raw_payee_name.strip() or not vendor_id.strip() or not vendor_name.strip():
            raise ValueError("Raw Payee、Vendor ID 和 Vendor Name 均不能为空")
        result = SupplierMappingService(self._costflow_db).map_payee(
            raw_payee_name=raw_payee_name.strip(),
            vendor_id=vendor_id.strip(),
            vendor_name=vendor_name.strip(),
            updated_by="local",
        )
        if hasattr(self, "_v2_mark_db_dirty"):
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=False)
        return result

    def _v2_import_contract_ledger_file(self, path: str) -> tuple[str, ...]:
        import pandas as pd

        from costflow.services.special_modules import ContractLedgerService

        data = pd.read_csv(path) if path.lower().endswith(".csv") else pd.read_excel(path)
        service = ContractLedgerService(self._costflow_db)
        preview = service.preview_rows(data)
        if not preview.can_import:
            raise ValueError("\n".join(preview.errors))
        return service.commit_preview(preview, imported_by="local")

    def _v2_open_contract_ledger_browser(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, "合同台账", "数据库未初始化。")
            return
        dlg = self._v2_build_contract_ledger_dialog()
        dlg.exec()

    def _v2_build_contract_ledger_dialog(self):
        from costflow.services.permissions import ACTION_EDIT_CONTRACTS, PermissionService
        from costflow.services.special_modules import ContractLedgerService
        from costflow.views.contract_ledger_dialog import ContractLedgerDialog

        decision = PermissionService(self._costflow_db).check("local", ACTION_EDIT_CONTRACTS, scope={})
        return ContractLedgerDialog(
            ContractLedgerService(self._costflow_db),
            can_edit=decision.allowed,
            deny_reason=decision.reason,
            parent=self,
        )

    def _v2_open_labor_analysis(self) -> None:
        dlg = self._v2_build_labor_analysis_dialog()
        dlg.exec()
        return dlg

    def _v2_build_labor_analysis_dialog(self):
        from costflow.views.labor_analysis_dialog import LaborAnalysisDialog

        return LaborAnalysisDialog(
            load_entries=self._v2_parse_labor_entries_for_ui,
            confirm_entries=self._v2_confirm_labor_entries_for_ui,
            load_confirmed_rows=self._v2_list_confirmed_labor_entries_for_ui,
            parent=self,
        )

    def _v2_open_worker_maintenance(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, "工人维护", "数据库未初始化。")
            return
        from costflow.services.special_modules import WorkerMasterRow, WorkerMasterService

        service = WorkerMasterService(self._costflow_db)
        dlg = QDialog(self)
        dlg.setWindowTitle("工人维护")
        dlg.resize(920, 560)
        layout = QVBoxLayout(dlg)
        form = QFormLayout()
        fields = {
            "worker_name": QLineEdit(dlg),
            "trade": QLineEdit(dlg),
            "day_rate": QLineEdit(dlg),
            "hour_rate": QLineEdit(dlg),
            "scope_cost_code": QLineEdit(dlg),
        }
        labels = {
            "worker_name": "工人姓名",
            "trade": "工种",
            "day_rate": "日薪",
            "hour_rate": "时薪",
            "scope_cost_code": "Scope Cost Code",
        }
        for key, widget in fields.items():
            form.addRow(labels[key], widget)
        layout.addLayout(form)
        btn_save = QPushButton("保存工人规则", dlg)
        layout.addWidget(btn_save)
        table = QTableWidget(dlg)
        headers = ["工人姓名", "工种", "日薪", "时薪", "Scope Cost Code"]
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        layout.addWidget(table, 1)

        def load_rows() -> None:
            rows = service.list_workers()
            table.setRowCount(len(rows))
            for r_idx, row in enumerate(rows):
                values = [row.worker_name, row.trade, row.day_rate, row.hour_rate, row.scope_cost_code]
                for c_idx, value in enumerate(values):
                    table.setItem(r_idx, c_idx, QTableWidgetItem("" if value is None else str(value)))
            table.resizeColumnsToContents()

        def save_row() -> None:
            try:
                service.upsert_worker(
                    WorkerMasterRow(
                        worker_name=fields["worker_name"].text().strip(),
                        trade=fields["trade"].text().strip(),
                        day_rate=float(fields["day_rate"].text() or 0) or None,
                        hour_rate=float(fields["hour_rate"].text() or 0) or None,
                        scope_cost_code=fields["scope_cost_code"].text().strip(),
                    ),
                    updated_by="local",
                )
                load_rows()
            except Exception as e:
                QMessageBox.warning(self, "工人维护", f"保存失败：\n{e}")

        btn_save.clicked.connect(save_row)
        load_rows()
        dlg.exec()

    def _v2_open_supplier_maintenance(self) -> None:
        if self._costflow_db is None:
            QMessageBox.warning(self, "供应商维护", "数据库未初始化。")
            return
        dlg = self._v2_build_supplier_maintenance_dialog()
        dlg.exec()

    def _v2_open_master_data_dialog(self) -> None:
        """标准项目·供应商 管理界面 (Step 0b)。DB 为准；保存后下次加载即用新数据。"""
        if self._costflow_db is None:
            QMessageBox.warning(self, "标准项目·供应商", "数据库未初始化。")
            return
        from costflow.db import MasterDataMirrorDAO
        from costflow.master_data_sync import LOCAL_ORG_ID
        from costflow.views.master_data_dialog import MasterDataDialog

        def refresh_after_save() -> None:
            # 主数据已变 → 标记需要刷新输入索引(下次刷新/加载用新主数据重建识别)。
            if hasattr(self, "_v2_mark_db_dirty"):
                self._v2_mark_db_dirty(refresh_inputs=True, contracts=False)
            # 第二批 ④: 立刻用新主数据重识别"还没认出来"的叶子行(已识别/人工确认的冻结)。
            self._v2_rerecognize_after_master_change()

        dlg = MasterDataDialog(
            MasterDataMirrorDAO(self._costflow_db),
            org_id=LOCAL_ORG_ID,
            on_saved=refresh_after_save,
            parent=self,
        )
        dlg.exec()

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
            from costflow.master_data_sync import (
                load_projects_from_db,
                load_vendors_from_db,
                rerecognize_unmatched_vendors,
            )

            # 1) 用最新主数据重建索引(resolver / presenter 名字映射都从这里取)。
            new_projects = load_projects_from_db(db)
            new_vendors = load_vendors_from_db(db)
            self._costflow_projects = new_projects
            self._costflow_vendors = new_vendors

            # 2) 项目侧: 换引擎 index + 清 resolver 缓存 → 重识别未识别叶子 → 增量持久化。
            engine = getattr(self, "_costflow_split_engine", None)
            changed_pids = []
            if engine is not None:
                engine.project_index = new_projects
                engine._project_resolver = None
                changed_pids = engine.rerecognize_unmatched()
                if changed_pids:
                    self._v2_persist_split_records(changed_pids)

            # 3) 供应商侧: 重识别未识别/孤儿流程 → 更新内存 derived + 落库。
            # 传入 valid_vendor_ids 以识别"指向已删供应商"的孤儿行(① 动态识别)。
            valid_vids = {
                str(v.vendor_id) for v in getattr(new_vendors, "all", []) if v.vendor_id
            }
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

    def _v2_build_supplier_maintenance_dialog(self):
        from costflow.services.special_modules import SupplierMappingService
        from costflow.views.supplier_maintenance_dialog import SupplierMaintenanceDialog

        def refresh_after_save() -> None:
            if hasattr(self, "_v2_mark_db_dirty"):
                self._v2_mark_db_dirty(refresh_inputs=True, contracts=False)
            self._v2_refresh_grid()

        return SupplierMaintenanceDialog(
            SupplierMappingService(self._costflow_db),
            on_saved=refresh_after_save,
            parent=self,
        )

    def _v2_generate_global_report(self, report_type: str):
        return self._v2_generate_scoped_report(report_type)

    def _v2_generate_scoped_report(self, report_type: str, scope_type: str = "global", scope_key: str = ""):
        from costflow.services.reports import ReportScope, ReportService

        now = datetime.now()
        if report_type == "weekly":
            year, week, _ = now.isocalendar()
            period_key = f"{year}-W{week:02d}"
        else:
            period_key = now.strftime("%Y-%m")
        scope = ReportScope(scope_type, scope_key)
        return ReportService(self._costflow_db).generate_report(
            report_type=report_type,
            period_key=period_key,
            scope=scope,
            generated_by="local",
        )

    def _v2_open_report_browser(self, scope_type: str = "", scope_key: str = ""):
        if self._costflow_db is None:
            QMessageBox.warning(self, "报表浏览", "数据库未初始化，无法打开报表。")
            return None
        scope_type = scope_type or "global"
        scope_key = scope_key or ""
        from costflow.services.reports import ReportScope, ReportService
        from costflow.views.report_browser import ReportBrowserDialog

        dlg = ReportBrowserDialog(
            ReportService(self._costflow_db),
            scope=ReportScope(scope_type, scope_key),
            generated_by="local",
            parent=self,
        )
        self._v2_last_report_browser = dlg
        dlg.exec()
        return dlg

    def _open_ai_settings(self, preferred_provider=None, preferred_model=None):
        try:
            from costflow.views.ai_settings_dialog import AISettingsDialog

            settings = None
            try:
                from costflow.db import SettingsDAO

                if self._costflow_db is not None:
                    settings = SettingsDAO(self._costflow_db)
            except Exception:
                settings = None
            dlg = AISettingsDialog(self, settings_dao=settings)
            if preferred_provider and hasattr(dlg, "set_provider_model"):
                dlg.set_provider_model(preferred_provider, preferred_model or "")
            if dlg.exec() == QDialog.DialogCode.Accepted:
                sel = dlg.selection()
                try:
                    if settings is not None:
                        for key in (
                            "provider",
                            "model",
                            "base_url",
                            "preset",
                            "tasks",
                            "include_attachments",
                            "batch_enabled",
                            "batch_mode",
                            "max_rows",
                        ):
                            settings.set(f"ai.{key}", str(sel.get(key, "")))
                except Exception as e:
                    print(f"AI settings persist warning: {e}")
                return True
        except Exception as e:
            import traceback

            traceback.print_exc()
            QMessageBox.warning(self, "AI 设置", f"无法打开 AI 设置：\n{e}")
        return False

    def _v2_prepare_ai_analysis(self, row_id=None):
        """Start AI analysis for a single row or the current filtered set."""
        if self._v2_ai_worker is not None and self._v2_ai_worker.isRunning():
            QMessageBox.information(self, "AI 分析", "已有 AI 分析任务正在运行，请等待完成或取消。")
            return

        config = self._v2_read_ai_config()
        provider = config["provider"]
        model = config["model"]
        include_attachments = config["include_attachments"]
        batch_enabled = config["batch_enabled"]
        batch_mode = config["batch_mode"]
        max_rows = config["max_rows"]
        tasks = config["tasks"]
        task_labels = config["task_labels"]
        has_key = config["has_key"]

        if not has_key:
            reply = QMessageBox.question(
                self,
                "AI 分析",
                "尚未配置当前 AI 服务商的 API Key。\n\n是否现在打开 AI 设置？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._v2_on_toolbar_action("ai.settings", {})
            return

        if row_id is not None:
            rec_id = self._v2_row_id_to_record_id(row_id)
            rec = self._record_by_id(rec_id)
            records = [rec] if rec is not None else []
            scope_text = f"单行分析：{row_id}"
        else:
            visible_ids = getattr(self, "_v2_filtered_ids", None)
            if visible_ids is not None:
                ids = sorted(int(x) for x in visible_ids)
                records = [self._record_by_id(i) for i in ids]
            else:
                records = list(getattr(self, "_costflow_records", []) or [])
            records = [r for r in records if r is not None]
            scope_text = f"当前筛选结果：{len(records)} 行"

        row_count = len(records)
        if row_count <= 0:
            QMessageBox.information(self, "AI 分析", "没有可分析的记录。")
            return
        if not tasks:
            QMessageBox.information(self, "AI 分析", "请先在 AI 设置中至少选择一个分析事项。")
            return

        mode_text = "Batch 模式" if batch_enabled and row_count > 1 else "即时模式"
        if batch_enabled and row_count > 1:
            mode_text += f"（{batch_mode}）"
        if row_count > max_rows:
            reply = QMessageBox.question(
                self,
                "AI 批量分析",
                f"当前选择 {row_count} 行，超过单次批量上限 {max_rows} 行。\n\n"
                f"是否只分析前 {max_rows} 行？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            records = records[:max_rows]
            row_count = len(records)

        reply = QMessageBox.question(
            self,
            "开始 AI 分析",
            f"{scope_text}\n"
            f"服务商：{provider}\n"
            f"模型：{model or '默认模型'}\n"
            f"执行方式：{mode_text}\n"
            f"读取附件摘要：{'是' if include_attachments else '否'}\n"
            f"分析事项：{', '.join(task_labels) if task_labels else '未选择'}\n\n"
            f"将提交 {row_count} 行给 AI，是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        payloads = [self._v2_ai_payload_for_record(rec) for rec in records]
        self._v2_start_ai_worker(config, payloads)

    def _v2_read_ai_config(self):
        settings = None
        try:
            from costflow.db import SettingsDAO

            if self._costflow_db is not None:
                settings = SettingsDAO(self._costflow_db)
        except Exception:
            settings = None

        def get_setting(key, default=""):
            if settings is None:
                return default
            try:
                return str(settings.get(key, default) or default)
            except Exception:
                return default

        provider = get_setting("ai.provider", "openai") or "openai"
        model = get_setting("ai.model", "")
        preset = get_setting("ai.preset", "quick_check") or "quick_check"
        tasks_raw = get_setting("ai.tasks", "")
        include_attachments = get_setting("ai.include_attachments", "0") == "1"
        batch_enabled = get_setting("ai.batch_enabled", "0") == "1"
        batch_mode = get_setting("ai.batch_mode", "auto") or "auto"
        base_url = get_setting("ai.base_url", "")
        try:
            max_rows = int(get_setting("ai.max_rows", "200") or "200")
        except ValueError:
            max_rows = 200
        try:
            from costflow.services.ai import AI_PRESETS, AI_TASKS, load_api_key

            if tasks_raw:
                tasks = [x.strip() for x in tasks_raw.split(",") if x.strip()]
            else:
                meta = AI_PRESETS.get(preset) or AI_PRESETS.get("quick_check") or {}
                tasks = list(meta.get("tasks") or [])
                include_attachments = bool(meta.get("include_attachments", include_attachments))
            task_labels = [AI_TASKS.get(t, t) for t in tasks]
            has_key = bool(load_api_key(provider))
        except Exception:
            tasks = [x.strip() for x in tasks_raw.split(",") if x.strip()]
            task_labels = tasks
            has_key = False
        return {
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "preset": preset,
            "tasks": tasks,
            "task_labels": task_labels,
            "include_attachments": include_attachments,
            "batch_enabled": batch_enabled,
            "batch_mode": batch_mode,
            "max_rows": max_rows,
            "has_key": has_key,
        }

    def _v2_ai_payload_for_record(self, rec):
        return {
            "row_id": str(rec.record_id),
            "record_key": getattr(rec, "record_key", ""),
            "flow_type": rec.get("flow_type"),
            "request_no": rec.get("request_no"),
            "status": rec.get("status"),
            "desc_project": rec.get("desc_project"),
            "has_attachment": rec.get("has_attachment"),
            "attachment_count": rec.get("attachment_count"),
            "url": rec.get("url"),
            "desc_reason": rec.get("desc_reason"),
            "desc_details": rec.get("desc_details"),
            "desc_cost_code": rec.get("desc_cost_code"),
            "sw_cost_code": rec.get("sw_cost_code"),
            "payer": rec.get("payer"),
            "payee": rec.get("payee"),
            "amount": rec.get("amount"),
            "flow_split_amount": rec.get("flow_split_amount"),
            "sw_split_amount": rec.get("sw_split_amount"),
            "desc_project_addr": rec.get("desc_project_addr"),
            "sw_project_addr": rec.get("sw_project_addr"),
            "remark": rec.get("remark"),
        }

    def _v2_ai_cost_code_reference(self, limit=160):
        idx = getattr(self, "_costflow_cost_codes", None)
        entries = list(getattr(idx, "ordered", []) or [])[:limit]
        lines = []
        for e in entries:
            text = " | ".join(
                x for x in [e.code, e.description, e.desc_zh, e.scope_zh or e.scope_en] if x
            )
            if text:
                lines.append(text)
        return "\n".join(lines)

    def _v2_ai_project_reference(self, limit=160):
        idx = getattr(self, "_costflow_projects", None)
        try:
            projects = list(idx.parent_projects())[:limit] if idx is not None else []
        except Exception:
            projects = []
        return "\n".join(p.display for p in projects if getattr(p, "display", ""))

    def _v2_start_ai_worker(self, config, payloads):
        provider_config = {
            "provider": config.get("provider", "openai"),
            "model": config.get("model", ""),
            "base_url": config.get("base_url", ""),
        }
        options_config = {
            "tasks": config.get("tasks", []),
            "preset": config.get("preset", "quick_check"),
            "batch_enabled": config.get("batch_enabled", False),
            "batch_mode": config.get("batch_mode", "auto"),
            "include_attachments": config.get("include_attachments", False),
            "max_rows": config.get("max_rows", 200),
        }
        worker = AIAnalyzeWorker(
            provider_config,
            payloads,
            options_config,
            cost_code_reference=self._v2_ai_cost_code_reference(),
            project_reference=self._v2_ai_project_reference(),
            parent=self,
        )
        self._v2_ai_worker = worker
        dlg = QProgressDialog("正在 AI 分析…", "取消", 0, len(payloads), self)
        dlg.setWindowTitle("AI 分析")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.canceled.connect(worker.request_abort)
        self._v2_ai_progress_dialog = dlg
        worker.progress.connect(self._v2_on_ai_progress)
        worker.finished_ok.connect(self._v2_on_ai_finished)
        worker.failed.connect(self._v2_on_ai_failed)
        worker.finished.connect(lambda: setattr(self, "_v2_ai_worker", None))
        worker.start()
        dlg.show()

    def _v2_on_ai_progress(self, done, total, message):
        dlg = getattr(self, "_v2_ai_progress_dialog", None)
        if dlg is not None:
            dlg.setMaximum(max(1, int(total or 1)))
            dlg.setValue(int(done or 0))
            dlg.setLabelText(message)

    def _v2_on_ai_finished(self, results):
        dlg = getattr(self, "_v2_ai_progress_dialog", None)
        if dlg is not None:
            dlg.close()
            self._v2_ai_progress_dialog = None
        self._v2_ai_last_results = list(results or [])
        self._v2_show_ai_results(self._v2_ai_last_results)

    def _v2_on_ai_failed(self, error):
        dlg = getattr(self, "_v2_ai_progress_dialog", None)
        if dlg is not None:
            dlg.close()
            self._v2_ai_progress_dialog = None
        QMessageBox.warning(self, "AI 分析", str(error))

    def _v2_show_ai_results(self, results):
        ok = [r for r in results if r.get("ok")]
        failed = [r for r in results if not r.get("ok")]
        suggestions = []
        for r in ok:
            suggestions.extend(r.get("suggestions") or [])
        lines = [
            f"完成 {len(ok)} 行，失败 {len(failed)} 行。",
            f"收到 {len(suggestions)} 条可审阅修改建议。",
        ]
        for r in ok[:5]:
            analysis = clean_text(r.get("analysis", ""))
            if analysis:
                lines.append(f"\n行 {r.get('row_id')}: {analysis[:350]}")
            row_suggestions = r.get("suggestions") or []
            for s in row_suggestions[:3]:
                lines.append(
                    f"  建议 {s.column}: {s.old_value} -> {s.new_value}（{s.reasoning[:120]}）"
                )
        if failed:
            preview = "; ".join(f"行 {r.get('row_id')}: {r.get('error')}" for r in failed[:3])
            lines.append("\n失败示例：" + preview)
        if suggestions:
            lines.append(
                "\n是否一键应用所有 AI 修改建议？应用后仍会走现有单元格写入、拆分刷新和审计日志。"
            )
            reply = QMessageBox.question(
                self,
                "AI 分析结果",
                "\n".join(lines),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                applied, skipped = self._v2_apply_ai_suggestions(suggestions)
                QMessageBox.information(
                    self,
                    "AI 建议应用完成",
                    f"已应用 {applied} 条建议，跳过 {skipped} 条。",
                )
            return
        lines.append("\n当前没有可一键应用的修改建议；分析结果已保存在本次会话内。")
        QMessageBox.information(self, "AI 分析结果", "\n".join(lines))

    def _v2_apply_ai_suggestions(self, suggestions):
        allowed = {"sw_cost_code", "sw_project_addr", "sw_split_amount", "payee", "remark"}
        applied = 0
        skipped = 0
        for s in suggestions or []:
            try:
                col = str(getattr(s, "column", "") or "")
                new_value = str(getattr(s, "new_value", "") or "")
                if col not in allowed or not new_value:
                    skipped += 1
                    continue
                rec_id = int(str(getattr(s, "row_id", "") or "-1"))
                rec = self._record_by_id(rec_id)
                if rec is None:
                    skipped += 1
                    continue
                old_value = rec.get(col)
                if str(old_value or "") == new_value:
                    skipped += 1
                    continue
                if self._v2_undo_stack is not None:
                    self._v2_undo_stack.push(
                        CellEditCommand(self, rec_id, col, old_value, new_value, row_id=str(rec_id))
                    )
                else:
                    self._v2_write_cell(
                        rec_id, col, new_value, row_id=str(rec_id), old_value=old_value
                    )
                applied += 1
            except Exception as e:
                print(f"_v2_apply_ai_suggestions warning: {e}")
                skipped += 1
        return applied, skipped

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
        """Import the "Explanation of Scope 中英文.xlsx" file.

        Copies the user-selected file to the script directory under the
        canonical name expected by ``CostCodeIndex.load``; subsequent
        loads pick it up automatically.
        """
        import shutil

        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择科目释义文件",
            self.script_dir(),
            "Excel Files (*.xlsx *.xls)",
        )
        if not path:
            return
        target = os.path.join(inputs_dir(self.script_dir()), "Explanation of Scope 中英文.xlsx")
        try:
            if os.path.abspath(path) != os.path.abspath(target):
                shutil.copy2(path, target)
        except Exception as e:
            QMessageBox.warning(self, "导入科目释义", f"复制文件失败:\n{e}")
            return
        try:
            from costflow.cost_code import load_cost_codes

            self._costflow_cost_codes = load_cost_codes(inputs_dir(self.script_dir()))
        except Exception as e:
            QMessageBox.warning(self, "导入科目释义", f"加载新文件失败:\n{e}")
            return
        QMessageBox.information(
            self,
            "导入成功",
            f"已导入科目释义并加载，共 {len(self._costflow_cost_codes.ordered):,} 条。",
        )
        try:
            from costflow.db import SettingsDAO

            if self._costflow_db is not None:
                SettingsDAO(self._costflow_db).set("scope.explanation.path", target)
                SettingsDAO(self._costflow_db).set(
                    "scope.explanation.updated_at", datetime.now().isoformat()
                )
        except Exception as e:
            print(f"scope settings warning: {e}")
        try:
            self._cloud_sync_action(direction="sync.upload")
        except Exception as e:
            print(f"scope cloud upload warning: {e}")
        self._v2_refresh_grid()

    def _v2_import_budget_file(self) -> None:
        """Top-toolbar "手动导入 → Budget 文件" entry point.

        Auto-detects column headers; falls back to a manual mapping dialog
        when the required ``cost_code`` column can't be located.
        """
        if self._costflow_db is None:
            QMessageBox.warning(self, "导入 Budget", "数据库未初始化，无法导入。")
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

            report = ingest_source_artifact(source_key, path, self._costflow_db)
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
        worker = DataSourceImportWorker(
            mode,
            value,
            self._costflow_db,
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

    def _v2_load_external_costs(self) -> dict:
        """Return imported online dynamic-cost snapshots keyed by Cost Code."""
        return self._v2_cached_refresh_input(
            "external_costs", self._v2_load_external_costs_uncached
        )

    def _v2_load_external_costs_uncached(self) -> dict:
        if self._costflow_db is None:
            return {}
        try:
            from costflow.db import ExternalCostSnapshotDAO

            return ExternalCostSnapshotDAO(self._costflow_db).all_latest()
        except Exception as e:
            print(f"_v2_load_external_costs warning: {e}")
            return {}

    def _v2_valid_cost_codes(self) -> set:
        try:
            if self._costflow_cost_codes is None:
                from costflow.cost_code import load_cost_codes

                self._costflow_cost_codes = load_cost_codes(inputs_dir(self.script_dir()))
            return {entry.code for entry in self._costflow_cost_codes.ordered if entry.code}
        except Exception:
            return set()

    def _v2_analysis_overrides(self) -> dict:
        return self._v2_cached_refresh_input(
            "analysis_overrides", self._v2_analysis_overrides_uncached
        )

    def _v2_analysis_overrides_uncached(self) -> dict:
        if self._costflow_db is None:
            return {}
        try:
            import json as _json

            from costflow.db import SettingsDAO

            raw = SettingsDAO(self._costflow_db).get("analysis_overrides")
            data = _json.loads(raw) if raw else {}
            return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"_v2_analysis_overrides warning: {e}")
            return {}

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
