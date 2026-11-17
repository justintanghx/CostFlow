"""项目预算 工作簿视角 (Feature 2).

Excel 式多标签容器: 第一个标签 = 预算汇总表; 其后每个已导入项目一个标签
(标签名 = 项目名, 过长则截断 + 悬停看全名)。承载在 MainWindow 的 QStackedWidget
里, 切到 PROJECT_BUDGET 视角时显示本控件(取代普通单 Grid)。

M3 = 只读骨架: 汇总表列出全部项目信息项目(第 8/9 列在有导入后才有值); 项目标签
渲染当前版本的预算 sheet。导入向导(M4) / 编辑(M5) / 版本历史(M6) 后续接入。
"""

from __future__ import annotations

from PyQt6.QtCore import QSortFilterProxyModel, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QFontMetrics, QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t as _ui_t

from .budget_sheet import BudgetSheetWidget, parse_version_row
from .grid import FilterDropdownEditor
from .grid_columns import column_title

LOCAL_ORG = "local"
# Accepted asynchronously; not evidence that the current version changed.
_BUDGET_ACTION_PENDING = object()


def _fmt_ts(value) -> str:
    """epoch(秒)→ 北京时间 'YYYY-MM-DD HH:MM'(bug D3: 统一口径, 不随本机时区)。"""
    from costflow.services.time_format import beijing_str

    return beijing_str(value, with_seconds=False)


class ProjectBudgetWorkbookWidget(QWidget):
    """Tabbed workbook: 预算汇总表 + one tab per imported project."""

    def __init__(self, window=None, parent=None, *, autoload: bool = True):
        super().__init__(parent)
        self._window = window
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)

        from costflow.services.i18n import t as _t

        bar = QHBoxLayout()
        self.btn_import = QPushButton(_t("wd.budget.import"), self)
        self.btn_import.setProperty("costflow_action_id", "project_budget.import")
        self.btn_import.setToolTip(_ui_t("ui.chrome.batch_import_one_or_more_budget_excel_files"))
        self.btn_import.clicked.connect(self._on_import_clicked)
        bar.addWidget(self.btn_import)
        self.btn_summary = QPushButton(_t("wd.budget.summary_btn"), self)
        self.btn_summary.setToolTip(_ui_t("ui.chrome.quickly_return_to_budget_summary_always_the_first_tab"))
        self.btn_summary.clicked.connect(self._go_summary)
        bar.addWidget(self.btn_summary)
        # 条 2: WPS 式快速跳转——项目标签太多时, 弹可搜索清单跳到目标项目预算。
        self.btn_jump = QPushButton(_t("wd.budget.jump"), self)
        self.btn_jump.setObjectName("budget_jump_project")
        self.btn_jump.setProperty("costflow_action_id", "budget.jump_project")
        self.btn_jump.setToolTip(_ui_t("ui.chrome.when_there_are_many_projects_quickly_search_and_jump_to_a_project_budget_tab"))
        self.btn_jump.clicked.connect(self._on_jump_clicked)
        bar.addWidget(self.btn_jump)
        self.btn_restore = QPushButton(_t("wd.budget.restore"), self)
        self.btn_restore.setToolTip(_ui_t("ui.chrome.restore_previously_soft_deleted_project_budget_tabs"))
        self.btn_restore.clicked.connect(self._on_restore_clicked)
        bar.addWidget(self.btn_restore)
        bar.addStretch()
        self._status = QLabel("", self)
        self._status.setStyleSheet("color:#6b7280;")
        bar.addWidget(self._status)
        layout.addLayout(bar)

        self.tabs = QTabWidget(self)
        self.tabs.setTabPosition(QTabWidget.TabPosition.North)
        self.tabs.setDocumentMode(True)
        self.tabs.currentChanged.connect(self._materialize_authoritative_tab)
        # 右键项目标签 → 版本历史 / 重挂 / 软删除 (汇总表标签 idx 0 不弹菜单)
        self.tabs.tabBar().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.tabBar().customContextMenuRequested.connect(self._on_tab_menu)
        layout.addWidget(self.tabs, 1)

        # UI 重构 Part1·Phase5b: 动态成本级联范围。None=显式全局(显全部项目标签);
        # set 一个 project_id 集 → reload 只显范围内项目的预算标签，空 set=已验证空范围。
        self._scope_pids = None
        self._authoritative_payload = None
        self._authoritative_actions: dict[str, dict] = {}
        self._authoritative_submit = None
        self._authoritative_lazy_versions: dict[str, dict] = {}
        self._project_directory = None
        self._project_directory_revision = ""
        self._directory_project_ids = None
        self._directory_context = None
        # Loading is explicit at the controller authority boundary. Constructing
        # MainWindow before cloud session admission must not hydrate a hidden
        # workbook from a legacy local business database.
        if autoload:
            self.reload()

    def set_project_scope(self, pids) -> None:
        """设置动态成本级联范围。

        ``None`` 表示显式全局；空集合表示范围解析成功但没有项目。
        """
        self._scope_pids = None if pids is None else set(pids)

    # ---- data access ----
    def _db(self):
        return getattr(self._window, "_costflow_db", None) if self._window is not None else None

    def _budget_api(self):
        db = self._db()
        if db is None:
            return None
        from costflow.services.business_api_master_mutations import (
            BusinessApiProjectBudgetVersionMutationAdapter,
        )
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if not business_api_read_models_enabled(db):
            return None
        return BusinessApiProjectBudgetVersionMutationAdapter(
            db, getattr(self._window, "_costflow_cloud", None)
        )

    def _index(self):
        """Live CostCodeIndex from the app (for in-sheet Cost Code re-recognition + dropdown)."""
        return (
            getattr(self._window, "_costflow_cost_codes", None)
            if self._window is not None
            else None
        )

    def _project_name(self, project_id: str) -> str:
        if self._project_directory is not None and project_id in self._project_directory:
            return str(self._project_directory[project_id].get("project_name") or "")
        if self._authoritative_payload is not None:
            for tab in self._authoritative_payload.get("tabs") or ():
                if not isinstance(tab, dict):
                    continue
                if str(tab.get("project_id") or "") != str(project_id):
                    continue
                alias = str(tab.get("tab_alias") or "").strip()
                if alias:
                    return alias
            return str(project_id)
        db = self._db()
        if db is not None:
            try:
                row = db.fetchone(
                    "SELECT project_name FROM cloud_project_master WHERE org_id=? AND project_id=?",
                    (LOCAL_ORG, project_id),
                )
                if row and row["project_name"]:
                    return str(row["project_name"])
            except Exception:
                pass
        return str(project_id)

    def _tab_label(self, project_id: str, alias) -> str:
        if self._project_directory is not None and project_id in self._project_directory:
            return self._project_name(project_id)
        alias = str(alias or "").strip()
        return alias or self._project_name(project_id)

    def _directory_for_scope(self):
        if self._project_directory is None:
            return None
        selected = self._directory_project_ids
        if self._scope_pids is not None:
            selected = set(self._scope_pids) if selected is None else set(selected) & set(self._scope_pids)
        return {pid: dict(row) for pid, row in self._project_directory.items()
                if selected is None or pid in selected}

    def set_project_directory(self, projects, revision, *, context=None):
        """Refresh display identities only; leave version facts and edits intact."""
        if self._authoritative_payload is not None and context != self._directory_context:
            return
        self._project_directory = {str(pid): dict(row) for pid, row in projects.items()}
        self._project_directory_revision = str(revision)
        if self._authoritative_payload is None or not self.tabs.count():
            return
        summary = self.tabs.widget(0)
        if isinstance(summary, BudgetSummaryWidget):
            summary.load_authoritative(self._authoritative_payload,
                                       project_directory=self._directory_for_scope())
        for index in range(1, self.tabs.count()):
            project_id = str(self.tabs.widget(index).property("project_id") or "")
            full = self._tab_label(project_id, "")
            self.tabs.setTabText(index, QFontMetrics(self.tabs.font()).elidedText(
                full, Qt.TextElideMode.ElideRight, 160))
            self.tabs.setTabToolTip(index, full)

    # ---- rebuild ----
    def reload(self) -> None:
        if self._authoritative_payload is not None:
            self._render_authoritative()
            return
        from costflow.services.i18n import t as _t  # 条28

        self.tabs.clear()
        self.tabs.addTab(
            BudgetSummaryWidget(window=self._window, workbook=self, parent=self),
            _t("wd.budget.summary_tab"),
        )
        db = self._db()
        count = 0
        if db is not None:
            try:
                from costflow.db import ProjectBudgetVersionDAO

                dao = ProjectBudgetVersionDAO(db)
                budget_api = self._budget_api()
                index = self._index()
                fm = QFontMetrics(self.tabs.font())
                for tab in dao.list_tabs(LOCAL_ORG):
                    pid = str(tab["project_id"])
                    if self._scope_pids is not None and pid not in self._scope_pids:
                        continue  # Phase5b: 级联范围外的项目预算标签不显
                    cur = dao.current_for_project(LOCAL_ORG, pid)
                    sheet = BudgetSheetWidget(
                        parse_version_row(cur),
                        parent=self,
                        dao=budget_api or dao,
                        index=index,
                        org_id=LOCAL_ORG,
                        editable=True,
                    )
                    sheet.setProperty("project_id", pid)
                    self._wire_sheet_selection(sheet)
                    full = self._tab_label(pid, tab["tab_alias"])
                    idx = self.tabs.addTab(
                        sheet, fm.elidedText(full, Qt.TextElideMode.ElideRight, 160)
                    )
                    self.tabs.setTabToolTip(idx, full)
                    count += 1
            except Exception as e:  # noqa: BLE001
                print(f"budget workbook reload warning: {e}")
        # bug D1(owner 2026-06-23): 进到「某个项目」的项目预算视角(单项目范围)时, 只显该项目的
        # 预算标签, 隐藏「预算汇总表」标签(汇总跨项目, 单项目里没意义)。全局/多项目范围照常显汇总。
        single_project = self._scope_pids is not None and len(self._scope_pids) == 1
        if single_project and self.tabs.count() > 1:
            self.tabs.setTabVisible(0, False)
            self.btn_summary.setVisible(False)  # D1: 单项目里「汇总」按钮无意义, 一并隐藏
            if self.tabs.currentIndex() == 0:
                self.tabs.setCurrentIndex(1)  # 跳到该项目标签(别停在隐藏的汇总页)
        else:
            self.tabs.setTabVisible(0, True)  # 全局: 汇总表恢复可见
            self.btn_summary.setVisible(True)
        self._status.setText(
            _t("wd.budget.status_count").format(n=count) if count else _t("wd.budget.status_empty")
        )

    def load_authoritative(
        self,
        payload: dict,
        *,
        action_descriptors: dict[str, dict],
        submit_action,
        project_directory=None,
        directory_revision="",
        directory_project_ids=None,
        directory_context=None,
    ) -> None:
        """Render one verified cloud project budget without local business reads."""
        if not isinstance(payload, dict) or payload.get("schema_version") != (
            "project_budget_widget.v1"
        ):
            raise ValueError("project budget widget schema is unsupported")
        project_id = str(payload.get("project_id") or "")
        versions = payload.get("versions")
        tabs = payload.get("tabs")
        current_version_id = str(payload.get("current_version_id") or "")
        current_version = payload.get("current_version")
        current_versions = payload.get("current_versions")
        summary = payload.get("summary")
        if (
            not project_id
            or not isinstance(versions, list)
            or any(not isinstance(version, dict) for version in versions)
            or not isinstance(tabs, list)
            or any(not isinstance(tab, dict) for tab in tabs)
            or (current_version is not None and not isinstance(current_version, dict))
            or not isinstance(current_versions, list)
            or any(not isinstance(version, dict) for version in current_versions)
            or not isinstance(summary, dict)
        ):
            raise TypeError("project budget widget fields are malformed")
        version_ids = {str(version.get("version_id") or "") for version in versions}
        if "" in version_ids:
            raise ValueError("project budget version identity is missing")
        if current_version_id:
            if current_version_id not in version_ids:
                raise ValueError("current project budget version is not in history")
            if str((current_version or {}).get("version_id") or "") != current_version_id:
                raise ValueError("current project budget version identity mismatch")
        elif current_version is not None:
            raise ValueError("current project budget version id is missing")
        current_version_ids = {
            str(version.get("version_id") or "") for version in current_versions
        }
        if "" in current_version_ids or not current_version_ids.issubset(version_ids):
            raise ValueError("current project budget versions are not in history")
        version_projects = {
            str(version.get("version_id") or ""): str(
                version.get("project_id") or project_id
            )
            for version in versions
        }
        if set(action_descriptors) - version_ids:
            raise ValueError("project budget action identity mismatch")
        for version_id, descriptor in action_descriptors.items():
            if not _valid_budget_action_descriptor(
                descriptor,
                project_id=version_projects[version_id],
                version_id=version_id,
            ):
                raise ValueError("project budget action descriptor is malformed")
        if not callable(submit_action):
            raise TypeError("project budget action submitter is unavailable")
        self._authoritative_payload = {
            **dict(payload),
            "versions": [dict(version) for version in versions],
            "tabs": [dict(tab) for tab in tabs],
            "current_version": (
                dict(current_version) if current_version is not None else None
            ),
            "current_versions": [dict(version) for version in current_versions],
            "summary": dict(summary),
        }
        self._authoritative_actions = {
            str(version_id): dict(descriptor)
            for version_id, descriptor in action_descriptors.items()
        }
        self._authoritative_submit = submit_action
        self._project_directory = (
            {str(pid): dict(row) for pid, row in project_directory.items()}
            if project_directory is not None else None
        )
        self._project_directory_revision = str(directory_revision)
        self._directory_project_ids = (
            set(directory_project_ids) if directory_project_ids is not None else None
        )
        self._directory_context = directory_context
        self._authoritative_lazy_versions = {
            str(version.get("version_id") or ""): dict(version)
            for version in current_versions
        }
        self._render_authoritative()

    def clear_authoritative(self) -> None:
        """Drop a rejected cloud budget revision and all of its action handles."""
        self._authoritative_payload = None
        self._authoritative_actions = {}
        self._authoritative_submit = None
        self._authoritative_lazy_versions = {}
        self._project_directory = None
        self._project_directory_revision = ""
        self._directory_project_ids = None
        self._directory_context = None
        self.tabs.clear()

    def _build_authoritative_sheet(self, current: dict) -> BudgetSheetWidget:
        version_id = str(current.get("version_id") or "")
        payload = self._authoritative_payload or {}
        project_id = str(
            current.get("project_id") or payload.get("project_id") or ""
        )
        descriptor = self._authoritative_actions.get(version_id)
        editable = bool(
            descriptor and "update_current" in (descriptor.get("operations") or ())
        )
        dao = (
            _AuthoritativeBudgetMutationAdapter(
                descriptor=descriptor,
                submit_action=self._authoritative_submit,
            )
            if editable
            else None
        )
        sheet = BudgetSheetWidget(
            parse_version_row(current),
            parent=self,
            dao=dao,
            index=None,
            org_id="cloud",
            editable=editable,
        )
        sheet.setProperty("project_id", project_id)
        sheet.setProperty("costflow_authoritative_version_id", version_id)
        self._wire_sheet_selection(sheet)
        return sheet

    def _wire_sheet_selection(self, sheet):
        wire = getattr(self._window, "_v2_wire_selection_stats", None)
        if callable(wire):
            for table in sheet._all_views():
                wire(table)

    def locate_authoritative_version(self, project_id: str, version_id: str = "") -> bool:
        """Focus the exact published budget tab without changing its version."""
        for index in range(1, self.tabs.count()):
            widget = self.tabs.widget(index)
            if not self.tabs.isTabVisible(index) or (project_id and str(widget.property("project_id")) != project_id):
                continue
            if version_id and str(widget.property("costflow_authoritative_version_id")) != version_id:
                continue
            self.tabs.setCurrentIndex(index)
            self._materialize_authoritative_tab(index)
            self.tabs.currentWidget().setFocus()
            return True
        return False

    def _materialize_authoritative_tab(self, index: int) -> None:
        """Build only the selected cloud budget sheet, never all project sheets."""
        if index <= 0 or not self._authoritative_lazy_versions:
            return
        placeholder = self.tabs.widget(index)
        if placeholder is None or isinstance(placeholder, BudgetSheetWidget):
            return
        version_id = str(
            placeholder.property("costflow_authoritative_version_id") or ""
        )
        current = self._authoritative_lazy_versions.get(version_id)
        if not isinstance(current, dict):
            return
        text = self.tabs.tabText(index)
        tooltip = self.tabs.tabToolTip(index)
        visible = self.tabs.isTabVisible(index)
        sheet = self._build_authoritative_sheet(current)
        prior = self.tabs.blockSignals(True)
        try:
            self.tabs.removeTab(index)
            self.tabs.insertTab(index, sheet, text)
            self.tabs.setTabToolTip(index, tooltip)
            self.tabs.setTabVisible(index, visible)
            self.tabs.setCurrentIndex(index)
        finally:
            self.tabs.blockSignals(prior)
        placeholder.deleteLater()

    def _render_authoritative(self) -> None:
        from costflow.services.i18n import t as _t

        payload = self._authoritative_payload
        if not isinstance(payload, dict):
            return
        self.tabs.clear()
        summary = BudgetSummaryWidget(
            window=None,
            workbook=self,
            parent=self,
            autoload=False,
        )
        summary.load_authoritative(payload, project_directory=self._directory_for_scope())
        self.tabs.addTab(summary, _t("wd.budget.summary_tab"))
        project_id = str(payload["project_id"])
        current_versions = list(payload.get("current_versions") or ())
        count = 0
        for current in current_versions:
            version_id = str(current.get("version_id") or "")
            current_project_id = str(current.get("project_id") or project_id)
            placeholder = QWidget(self)
            placeholder.setProperty("project_id", current_project_id)
            placeholder.setProperty("costflow_authoritative_version_id", version_id)
            full = self._tab_label(current_project_id, "")
            fm = QFontMetrics(self.tabs.font())
            index = self.tabs.addTab(
                placeholder,
                fm.elidedText(full, Qt.TextElideMode.ElideRight, 160),
            )
            self.tabs.setTabToolTip(index, full)
            count += 1
        organization_scope = project_id == "__org__"
        self.tabs.setTabVisible(0, organization_scope or not current_versions)
        self.btn_summary.setVisible(organization_scope or not current_versions)
        if current_versions:
            self.tabs.setCurrentIndex(0 if organization_scope else 1)
            self._materialize_authoritative_tab(self.tabs.currentIndex())
        self.btn_restore.setEnabled(False)
        self._status.setText(
            _t("wd.budget.status_count").format(n=count)
            if count
            else _t("wd.budget.status_empty")
        )

    def _submit_authoritative_budget_action(
        self,
        version_id: str,
        operation: str,
        payload: dict | None = None,
    ) -> bool:
        descriptor = self._authoritative_actions.get(str(version_id))
        if not isinstance(descriptor, dict) or operation not in (
            descriptor.get("operations") or ()
        ):
            QMessageBox.warning(
                self,
                _ui_t('budget.cloud_action_unavailable.title'),
                _ui_t('budget.cloud_action_unavailable.message'),
            )
            return False
        return self._authoritative_submit(descriptor, operation, dict(payload or {})) is True

    def _go_summary(self) -> None:
        # bug D1(owner 2026-06-23): 汇总表在单项目范围被隐藏 →「汇总」按钮不得跳到隐藏页(否则
        # 停在空白汇总页), 防御性: 仅当汇总标签可见时才跳转。配合 reload 里隐藏按钮双保险。
        if self.tabs.count() > 0 and self.tabs.isTabVisible(0):
            self.tabs.setCurrentIndex(0)

    def retranslate(self) -> None:
        """条28: 语言切换后重译工具条按钮 + 重建标签(汇总表名/列名随语言)。"""
        from costflow.services.i18n import t as _t

        self.btn_import.setText(_t("wd.budget.import"))
        self.btn_import.setToolTip(_ui_t("ui.chrome.batch_import_one_or_more_budget_excel_files"))
        self.btn_summary.setText(_t("wd.budget.summary_btn"))
        self.btn_summary.setToolTip(_ui_t("ui.chrome.quickly_return_to_budget_summary_always_the_first_tab"))
        self.btn_jump.setText(_t("wd.budget.jump"))
        self.btn_jump.setToolTip(_ui_t("ui.chrome.when_there_are_many_projects_quickly_search_and_jump_to_a_project_budget_tab"))
        self.btn_restore.setText(_t("wd.budget.restore"))
        self.btn_restore.setToolTip(_ui_t("ui.chrome.restore_previously_soft_deleted_project_budget_tabs"))
        if self.tabs.count() > 0:
            self.tabs.setTabText(0, _t("wd.budget.summary_tab"))
        count = sum(
            1
            for i in range(self.tabs.count())
            if str((self.tabs.widget(i).property("project_id") if self.tabs.widget(i) is not None else "") or "")
        )
        self._status.setText(
            _t("wd.budget.status_count").format(n=count) if count else _t("wd.budget.status_empty")
        )
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if widget is not None and hasattr(widget, "retranslate"):
                try:
                    widget.retranslate()
                except Exception as e:  # noqa: BLE001
                    print(f"budget workbook retranslate warning: {e}")

    def select_project_tab(self, project_id) -> bool:
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if w is not None and str(w.property("project_id") or "") == str(project_id):
                self.tabs.setCurrentIndex(i)
                return True
        return False

    def _on_jump_clicked(self) -> None:
        """条 2: WPS 式快速跳转——弹可搜索项目清单, 选中即跳到该项目预算标签。"""
        from costflow.views.project_picker_dialog import ProjectPickerDialog

        projects = []
        for i in range(1, self.tabs.count()):  # 跳过 idx 0 = 预算汇总表
            w = self.tabs.widget(i)
            pid = str(w.property("project_id") or "") if w is not None else ""
            if not pid:
                continue
            projects.append(
                {
                    "pid": pid,
                    "name": self.tabs.tabToolTip(i) or self.tabs.tabText(i),
                    "project_type": "",
                    "cost_owner": "",
                }
            )
        if not projects:
            QMessageBox.information(self, _ui_t("wd.payment.jump_empty_title"), _ui_t("ui.chrome.no_project_budget_tabs_available"))
            return
        dlg = ProjectPickerDialog(projects, multi=False, title=_ui_t("ui.chrome.jump_to_project_budget"), parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            ids = dlg.selected_ids()
            if ids:
                self.select_project_tab(ids[0])

    # ---- tab management (M6) ----
    def _on_tab_menu(self, pos) -> None:
        bar = self.tabs.tabBar()
        idx = bar.tabAt(pos)
        if idx <= 0:  # idx 0 = 预算汇总表, no menu
            return
        w = self.tabs.widget(idx)
        pid = str(w.property("project_id") or "") if w is not None else ""
        if not pid:
            return

        menu = QMenu(self)
        act_hist = menu.addAction(_ui_t("ui.chrome.view_version_history"))
        act_rename = menu.addAction(_ui_t("ui.chrome.reassign_to_another_project"))
        menu.addSeparator()
        act_del = menu.addAction(_ui_t("ui.chrome.soft_delete_this_tab_recoverable"))
        act_hard = menu.addAction(_ui_t("ui.chrome.permanently_delete_this_tab"))
        chosen = menu.exec(bar.mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_hist:
            self.open_version_history(pid)
        elif chosen is act_rename:
            self._rename_tab(pid)
        elif chosen is act_del:
            self._soft_delete_tab(pid)
        elif chosen is act_hard:
            self._hard_delete_tab(pid)

    def open_version_history(self, project_id) -> None:

        if self._authoritative_payload is not None:
            versions = [
                parse_version_row(version)
                for version in self._authoritative_payload.get("versions") or ()
                if isinstance(version, dict)
            ]
            if not versions:
                QMessageBox.information(
                    self,
                    _ui_t("dlg.budget_history.title"),
                    _ui_t('budget.no_cloud_versions.message'),
                )
                return

            def _on_set_current(version_id):
                if self._submit_authoritative_budget_action(
                    str(version_id),
                    "set_current",
                ):
                    return _BUDGET_ACTION_PENDING
                return None

            BudgetVersionHistoryDialog(
                versions,
                self._project_name(project_id),
                parent=self,
                on_set_current=_on_set_current,
            ).exec()
            return

        db = self._db()
        if db is None:
            return
        from costflow.db import ProjectBudgetVersionDAO

        dao = ProjectBudgetVersionDAO(db)
        budget_api = self._budget_api()
        parsed = [parse_version_row(r) for r in dao.history_for_project(LOCAL_ORG, project_id)]
        if not parsed:
            QMessageBox.information(self, _ui_t("ui.chrome.version_history"), _ui_t("ui.chrome.this_project_has_no_budget_versions_yet"))
            return

        def _on_set_current(version_id):
            # 需求5: 把选中历史版设为当前执行版; 成功后刷新工作簿视图并回传最新版本列表。
            if budget_api is not None:
                budget_api.set_current_version(
                    project_uid=str(project_id),
                    version_id=str(version_id),
                    source_window="project_budget_history",
                )
            elif not dao.set_current(LOCAL_ORG, str(project_id), str(version_id)):
                return None
            self.reload()
            # R10: 预算调整(切换当前版)→ 通知主窗口重算科目动态成本和费用类别预算等视角。
            win = self._window
            if win is not None and hasattr(win, "_v2_recalc_and_refresh"):
                try:
                    win._v2_recalc_and_refresh()
                except Exception as e:  # noqa: BLE001 — 联动刷新失败不应中断设当前版
                    print(f"budget set_current recalc warning: {e}")
            return [parse_version_row(r) for r in dao.history_for_project(LOCAL_ORG, project_id)]

        BudgetVersionHistoryDialog(
            parsed, self._project_name(project_id), parent=self, on_set_current=_on_set_current
        ).exec()

    def _rename_tab(self, project_id) -> None:

        if self._authoritative_payload is not None:
            current_version_id = str(
                self._authoritative_payload.get("current_version_id") or ""
            )
            target_project_id, ok = QInputDialog.getText(
                self,
                _ui_t('budget.move.title'),
                _ui_t('budget.move.target_project.prompt'),
            )
            target_project_id = str(target_project_id or "").strip()
            if not ok or not target_project_id:
                return
            self._submit_authoritative_budget_action(
                current_version_id,
                "rename",
                {"new_project_id": target_project_id},
            )
            return

        db = self._db()
        if db is None:
            return
        from costflow.db import MasterDataMirrorDAO, ProjectBudgetVersionDAO

        budget_api = self._budget_api()
        mapping: dict[str, tuple[str, str]] = {}
        for r in MasterDataMirrorDAO(db).list_projects(LOCAL_ORG):
            pid = str(r["project_id"])
            if pid == str(project_id):
                continue
            pname = str(r["project_name"] or "")
            mapping[(f"{pname}  ({pid})" if pname else pid)] = (pid, pname)
        if not mapping:
            QMessageBox.information(self, _ui_t("ui.chrome.reattach_project"), _ui_t("ui.chrome.no_other_projects_available_to_reattach"))
            return
        choice, ok = QInputDialog.getItem(
            self,
            _ui_t("ui.chrome.reattach_to_another_project"),
            _ui_t("ui.chrome.select_a_project_to_reattach_to_must_not_have_budget_yet"),
            list(mapping.keys()),
            0,
            True,
        )
        if not ok or choice not in mapping:
            return
        new_pid, new_name = mapping[choice]
        try:
            if budget_api is not None:
                budget_api.rename_tab(
                    project_uid=str(project_id),
                    new_project_uid=new_pid,
                    new_alias=new_name,
                    source_window="project_budget_tab_menu",
                )
            elif not ProjectBudgetVersionDAO(db).rename_tab(
                LOCAL_ORG, str(project_id), new_pid, new_alias=new_name
            ):
                QMessageBox.warning(
                    self,
                    _ui_t("ui.chrome.reattach_project"),
                    _ui_t("ui.chrome.target_project_already_has_budget_data_and_cannot_be_reattached_please_delete_its_budget_first_or_select_a_project_without_budget"),
                )
                return
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("ui.chrome.reattach_project"), _ui_error_message('error.operation_failed.message', e, context='budget_workbook._rename_tab'))
            return
        self.reload()
        self.select_project_tab(new_pid)

    def _soft_delete_tab(self, project_id) -> None:

        if (
            QMessageBox.question(
                self,
                _ui_t("ui.chrome.soft_delete_tab"),
                _ui_t("ui.chrome.soft_delete_this_project_budget_tab_data_retained_can_be_restored_via_toolbar_deleted_tabs"),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self._authoritative_payload is not None:
            self._submit_authoritative_budget_action(
                str(self._authoritative_payload.get("current_version_id") or ""),
                "soft_delete",
            )
            return
        db = self._db()
        if db is None:
            return
        from costflow.db import ProjectBudgetVersionDAO

        budget_api = self._budget_api()
        try:
            if budget_api is not None:
                budget_api.soft_delete_tab(
                    project_uid=str(project_id),
                    source_window="project_budget_tab_menu",
                )
            else:
                ProjectBudgetVersionDAO(db).soft_delete_tab(LOCAL_ORG, str(project_id))
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("ui.chrome.soft_delete_tab"), _ui_error_message('ui.view.budget_workbook.soft_delete_tab.message', e, context='budget_workbook._soft_delete_tab'))
            return
        self.reload()

    def _hard_delete_tab(self, project_id) -> None:
        """真删除此项目预算(标签 + 全部版本快照), 不可恢复(owner 需求#4)。"""

        if (
            QMessageBox.question(
                self,
                _ui_t("ui.chrome.hard_delete_tab"),
                _ui_t("ui.chrome.permanently_delete_this_project_budget_and_all_of_its_historical_versions_this_cannot_be_undone_unlike_soft_delete_it_cannot_be_restored_from_deleted_tabs"),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self._authoritative_payload is not None:
            self._submit_authoritative_budget_action(
                str(self._authoritative_payload.get("current_version_id") or ""),
                "hard_delete",
            )
            return
        db = self._db()
        if db is None:
            return
        from costflow.db import ProjectBudgetVersionDAO

        budget_api = self._budget_api()
        try:
            if budget_api is not None:
                budget_api.hard_delete_tab(
                    project_uid=str(project_id),
                    source_window="project_budget_tab_menu",
                )
            else:
                ProjectBudgetVersionDAO(db).hard_delete_tab(LOCAL_ORG, str(project_id))
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("ui.chrome.hard_delete_tab"), _ui_error_message('ui.view.budget_workbook.hard_delete_tab.message', e, context='budget_workbook._hard_delete_tab'))
            return
        self.reload()
        # 真删除预算 → 联动重算动态成本视图(R10)。
        win = self._window
        if win is not None and hasattr(win, "_v2_recalc_and_refresh"):
            try:
                win._v2_recalc_and_refresh()
            except Exception as e:  # noqa: BLE001
                print(f"hard delete recalc warning: {e}")

    def _on_restore_clicked(self) -> None:

        if self._authoritative_payload is not None:
            QMessageBox.warning(
                self,
                _ui_t('budget.cloud_restore_unavailable.title'),
                _ui_t('budget.cloud_restore_unavailable.message'),
            )
            return

        db = self._db()
        if db is None:
            return
        from costflow.db import ProjectBudgetVersionDAO

        dao = ProjectBudgetVersionDAO(db)
        budget_api = self._budget_api()
        mapping: dict[str, str] = {}
        for t in dao.deleted_tabs(LOCAL_ORG):
            pid = str(t["project_id"])
            mapping[self._tab_label(pid, t["tab_alias"])] = pid
        if not mapping:
            QMessageBox.information(self, _ui_t("ui.chrome.restore_deleted_tabs"), _ui_t("ui.chrome.no_deleted_tabs"))
            return
        choice, ok = QInputDialog.getItem(
            self,
            _ui_t("ui.chrome.restore_deleted_tabs"),
            _ui_t("ui.chrome.select_a_tab_to_restore"),
            list(mapping.keys()),
            0,
            False,
        )
        if not ok or choice not in mapping:
            return
        try:
            if budget_api is not None:
                budget_api.restore_tab(
                    project_uid=mapping[choice],
                    source_window="project_budget_restore",
                )
            else:
                dao.restore_tab(LOCAL_ORG, mapping[choice])
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("ui.chrome.restore_deleted_tabs"), _ui_error_message('ui.view.budget_workbook.on_restore_clicked.message', e, context='budget_workbook._on_restore_clicked'))
            return
        self.reload()
        self.select_project_tab(mapping[choice])

    def _on_import_clicked(self) -> None:
        win = self._window
        if win is not None and hasattr(win, "_v2_import_project_budget"):
            win._v2_import_project_budget()
            return
        from PyQt6.QtWidgets import QMessageBox

        QMessageBox.information(self, _ui_t("dlg.permission_customize.import_budget"), _ui_t("ui.chrome.the_import_wizard_will_be_added_in_the_next_step"))


_SORT_ROLE = Qt.ItemDataRole.UserRole + 1  # 数值/文本排序键
_PID_ROLE = Qt.ItemDataRole.UserRole + 2  # 行所属 project_id (跳转/历史用)


def _summary_num(text, default: float = 0.0) -> float:
    s = str(text or "").strip().replace(",", "").replace("$", "")
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _valid_budget_action_descriptor(
    value,
    *,
    project_id: str,
    version_id: str,
) -> bool:
    """Validate the server-owned lifecycle descriptor for one budget version."""
    return bool(
        isinstance(value, dict)
        and value.get("entity_type") == "project_budget_version"
        and str(value.get("entity_id") or "") == str(project_id)
        and value.get("expected_revision") is not None
        and not isinstance(value.get("expected_revision"), bool)
        and isinstance(value.get("operations"), list)
        and bool(value["operations"])
        and all(isinstance(operation, str) and operation for operation in value["operations"])
        and isinstance(value.get("payload"), dict)
        and str(value["payload"].get("project_id") or "") == str(project_id)
        and str(value["payload"].get("version_id") or "") == str(version_id)
    )


class _AuthoritativeBudgetMutationAdapter:
    """Persist sheet edits through the verified server descriptor only."""

    api_authoritative = True
    db = None

    def __init__(self, *, descriptor: dict, submit_action):
        self._descriptor = dict(descriptor)
        self._submit_action = submit_action

    def update_current(
        self,
        _org_id,
        project_id,
        *,
        snapshot,
        recognized,
        column_label_map,
        summary_row_index,
        summary_row_manual,
        budget_amount,
    ) -> None:
        if str(project_id) != str(self._descriptor["payload"]["project_id"]):
            raise ValueError("cloud budget project identity changed during edit")
        accepted = self._submit_action(
            self._descriptor,
            "update_current",
            {
                "snapshot": snapshot,
                "recognized": recognized,
                "column_label_map": column_label_map,
                "summary_row_index": int(summary_row_index),
                "summary_row_manual": bool(summary_row_manual),
                "budget_amount": budget_amount,
            },
        )
        if accepted is not True:
            raise RuntimeError("Budget edit was not reliably accepted; the current input remains unsaved.")


class _SummaryFilterProxy(QSortFilterProxyModel):
    """预算汇总表筛选: 搜索(任意列含) + 项目类型 + 成本经办人 + 预算有无; 排序按 _SORT_ROLE
    (数值列存浮点 → 数值排序, 不是字符串排序)。"""

    COL_TYPE = 2
    COL_OWNER = 3
    COL_BUDGET = 7

    def __init__(self, parent=None):
        super().__init__(parent)
        self._search = ""
        self._type = ""
        self._owner = ""
        self._budget = ""  # "", "has", "none"
        self.setSortRole(_SORT_ROLE)

    def set_filters(self, *, search=None, type_=None, owner=None, budget=None) -> None:
        if search is not None:
            self._search = str(search).strip().casefold()
        if type_ is not None:
            self._type = str(type_)
        if owner is not None:
            self._owner = str(owner)
        if budget is not None:
            self._budget = str(budget)
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):  # Qt override (camelCase required)
        m = self.sourceModel()
        if m is None:
            return True

        def txt(c):
            return str(m.data(m.index(row, c, parent)) or "")

        if self._search and not any(
            self._search in txt(c).casefold() for c in range(m.columnCount())
        ):
            return False
        if self._type and txt(self.COL_TYPE) != self._type:
            return False
        if self._owner and txt(self.COL_OWNER) != self._owner:
            return False
        if self._budget == "has" and not txt(self.COL_BUDGET):
            return False
        if self._budget == "none" and txt(self.COL_BUDGET):
            return False
        return True


class BudgetSummaryWidget(QWidget):
    """预算汇总表: 全部项目信息项目 + 当前版本预算金额 + 版本入口, 带排序/筛选(owner #4)。

    第 1-7 列取自项目信息(复用 ProjectInfoPresenter 计算的面积等); 第 8 列预算金额取自
    当前版本(无导入则空)。点表头排序(数值列按数值)、上方筛选条按 类型/经办人/预算有无/搜索 过滤;
    点项目名称跳到该项目标签, 点预算版本打开历史。
    """

    HEADERS = (
        "项目编号",
        "项目名称",
        "项目类型",
        "成本经办人",
        "户型",
        "层数",
        "面积",
        "预算金额",
        "预算版本",
    )
    HEADER_KEYS = (
        "project_info_project_id",
        "project_info_project_name",
        "project_info_project_type",
        "project_info_cost_owner",
        "project_info_house_type",
        "project_info_floor_count",
        "project_info_building_area",
    )
    _CELL_KEYS = (
        "project_info_project_id",
        "project_info_project_name",
        "project_info_project_type",
        "project_info_cost_owner",
        "project_info_house_type",
        "project_info_floor_count",
        "project_info_building_area",
    )
    _NUMERIC_COLS = (5, 6)  # 层数, 面积 (预算金额 col 7 单独处理)

    def __init__(self, window=None, workbook=None, parent=None, *, autoload: bool = True):
        super().__init__(parent)
        self._window = window
        self._workbook = workbook
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # model → proxy → view
        self.src = QStandardItemModel(0, len(self.HEADERS), self)
        self.src.setHorizontalHeaderLabels(self._translated_headers())
        self.proxy = _SummaryFilterProxy(self)
        self.proxy.setSourceModel(self.src)
        self.table = QTableView(self)
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        # owner 2026-06-26 (560 后续): 单元格区域选择(与科目视角一致) → 选区合计可拖选求和。
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.clicked.connect(self._on_clicked)

        # filter bar (search + 类型 + 经办人 + 预算有无)
        bar = QHBoxLayout()
        self._search = QLineEdit(self)
        self._search.setPlaceholderText(_ui_t("ui.chrome.search_project_code_name_cost_owner"))
        self._search.setClearButtonEnabled(True)
        bar.addWidget(self._search, 2)
        self._type_label = QLabel(_ui_t("ui.chrome.type"), self)
        bar.addWidget(self._type_label)
        self._type_cb = QComboBox(self)
        bar.addWidget(self._type_cb, 1)
        self._owner_label = QLabel(_ui_t("ui.chrome.cost_owner"), self)
        bar.addWidget(self._owner_label)
        self._owner_cb = QComboBox(self)
        bar.addWidget(self._owner_cb, 1)
        self._budget_label = QLabel(_ui_t("ui.chrome.budget"), self)
        bar.addWidget(self._budget_label)
        self._budget_cb = QComboBox(self)
        self._budget_cb.addItem(_ui_t("ui.chrome.all"), "")
        self._budget_cb.addItem(_ui_t("ui.chrome.has_budget"), "has")
        self._budget_cb.addItem(_ui_t("ui.chrome.no_budget"), "none")
        bar.addWidget(self._budget_cb, 1)
        layout.addLayout(bar)
        layout.addWidget(self.table, 1)

        # 条7(owner): 汇总表底部固定合计行(面积 + 预算金额 求和), 随筛选动态。汇总表带排序/筛选 proxy,
        # 合计若塞进 model 会被排序/筛掉 → 用独立单行 footer 视图: 列宽/横滚跟主表, 数值按可见行重算。
        self.footer_model = QStandardItemModel(1, len(self.HEADERS), self)
        self.footer_view = QTableView(self)
        self.footer_view.setModel(self.footer_model)
        self.footer_view.horizontalHeader().setVisible(False)
        self.footer_view.verticalHeader().setVisible(False)
        self.footer_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.footer_view.setSelectionMode(QTableView.SelectionMode.NoSelection)
        self.footer_view.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.footer_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.footer_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.footer_view.horizontalHeader().setStretchLastSection(True)
        self.footer_view.setFixedHeight(28)
        self.footer_view.setStyleSheet(
            "QTableView { border-top: 2px solid #d6a300; background: #FFF8E1; }"
        )
        layout.addWidget(self.footer_view)
        # 列宽 / 横向滚动 跟随主表。
        self.table.horizontalHeader().sectionResized.connect(
            lambda i, _o, n: self.footer_view.setColumnWidth(i, n)
        )
        self.table.horizontalScrollBar().valueChanged.connect(
            self.footer_view.horizontalScrollBar().setValue
        )

        self._search.textChanged.connect(self._apply_filters)
        self._type_cb.currentIndexChanged.connect(self._apply_filters)
        self._owner_cb.currentIndexChanged.connect(self._apply_filters)
        self._budget_cb.currentIndexChanged.connect(self._apply_filters)
        wire = getattr(self._window, "_v2_wire_selection_stats", None)
        if callable(wire):
            wire(self.table)
        if autoload:
            self.reload()

    def _db(self):
        return getattr(self._window, "_costflow_db", None) if self._window is not None else None

    def reload(self) -> None:
        self.src.removeRows(0, self.src.rowCount())
        db = self._db()
        if db is None:
            return
        try:
            from costflow.db import ProjectBudgetVersionDAO
            from costflow.services.business_api_read_models import (
                load_project_info_view_for_desktop,
            )
            from costflow.views.presenter import build_project_info_rows

            read_result = load_project_info_view_for_desktop(
                db,
                getattr(self._window, "_costflow_cloud", None),
            )
            rows = build_project_info_rows(db, presented_view=read_result.view)
            dao = ProjectBudgetVersionDAO(db)
        except Exception as e:  # noqa: BLE001
            print(f"budget summary reload warning: {e}")
            return
        types_seen: set[str] = set()
        owners_seen: set[str] = set()
        for grow in rows:
            cells = grow.cells
            pid = str(cells.get("project_info_project_id") or "")
            scope_pids = (
                getattr(self._workbook, "_scope_pids", None)
                if self._workbook is not None
                else None
            )
            if scope_pids is not None and pid not in scope_pids:
                continue
            row_items = []
            for c, key in enumerate(self._CELL_KEYS):
                text = str(cells.get(key) or "")
                it = QStandardItem(text)
                it.setEditable(False)
                it.setData(
                    _summary_num(text) if c in self._NUMERIC_COLS else text.casefold(), _SORT_ROLE
                )
                if c == 1:  # 项目名称 → 可点跳转
                    it.setData(pid, _PID_ROLE)
                    it.setForeground(QBrush(Qt.GlobalColor.blue))
                row_items.append(it)
                if c == 2 and text:  # 项目类型 → 筛选下拉选项
                    types_seen.add(text)
                if c == 3 and text:  # 成本经办人 → 筛选下拉选项
                    owners_seen.add(text)
            cur = dao.current_for_project("local", pid) if pid else None
            has_amt = cur is not None and cur["budget_amount"] is not None
            amt_text = f"{float(cur['budget_amount']):,.2f}" if has_amt else ""
            amt_it = QStandardItem(amt_text)
            amt_it.setEditable(False)
            amt_it.setData(float(cur["budget_amount"]) if has_amt else -1.0, _SORT_ROLE)
            amt_it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            ver_text = _ui_t("ui.chrome.view_version") if cur is not None else ""
            ver_it = QStandardItem(ver_text)
            ver_it.setEditable(False)
            ver_it.setData(pid, _PID_ROLE)
            ver_it.setData(ver_text, _SORT_ROLE)
            if ver_text:
                ver_it.setForeground(QBrush(Qt.GlobalColor.blue))
            self.src.appendRow(row_items + [amt_it, ver_it])
        self._repopulate_options(sorted(types_seen), sorted(owners_seen))

    def load_authoritative(self, payload: dict, *, project_directory=None) -> None:
        """Populate the summary from verified widget data, without a database."""
        from costflow.services.project_directory import budget_directory_rows

        self.src.removeRows(0, self.src.rowCount())
        types_seen, owners_seen = set(), set()
        for directory_row in budget_directory_rows(payload, project_directory):
            project_id = directory_row["project_id"]
            current = directory_row["current_version"] or {}
            values = [directory_row[key] if directory_row[key] is not None else ""
                      for key in ("project_number", "project_name", "project_type", "cost_owner",
                                  "house_type", "floor_count", "building_area")]
            if directory_row["project_type"]:
                types_seen.add(directory_row["project_type"])
            if directory_row["cost_owner"]:
                owners_seen.add(directory_row["cost_owner"])
            items = []
            for column, text in enumerate(values):
                item = QStandardItem(str(text or ""))
                item.setEditable(False)
                item.setData(
                    _summary_num(text)
                    if column in self._NUMERIC_COLS
                    else str(text).casefold(),
                    _SORT_ROLE,
                )
                if column == 1:
                    item.setData(project_id, _PID_ROLE)
                    item.setForeground(QBrush(Qt.GlobalColor.blue))
                items.append(item)
            amount = current.get("authoritative_budget_amount")
            if amount is None:
                amount = current.get("budget_amount")
            amount_text = "" if amount is None else f"{float(amount):,.2f}"
            amount_item = QStandardItem(amount_text)
            amount_item.setEditable(False)
            amount_item.setData(float(amount or 0.0), _SORT_ROLE)
            version_item = QStandardItem(_ui_t("budget.view_versions") if directory_row["has_history"]
                                        else _ui_t("budget.no_snapshot_version"))
            version_item.setEditable(False)
            if directory_row["has_history"]:
                version_item.setData(project_id, _PID_ROLE)
            if directory_row["outside_directory"]:
                version_item.setToolTip(_ui_t("budget.historical_project"))
            version_item.setData(version_item.text(), _SORT_ROLE)
            version_item.setForeground(QBrush(Qt.GlobalColor.blue))
            self.src.appendRow(items + [amount_item, version_item])
        self._repopulate_options(sorted(types_seen), sorted(owners_seen))

    def _repopulate_options(self, types, owners) -> None:

        for cb, vals in ((self._type_cb, types), (self._owner_cb, owners)):
            prev = cb.currentData()
            cb.blockSignals(True)
            cb.clear()
            cb.addItem(_ui_t("ui.chrome.all"), "")
            for v in vals:
                cb.addItem(v, v)
            ix = cb.findData(prev)
            cb.setCurrentIndex(ix if ix >= 0 else 0)
            cb.blockSignals(False)
        prev_budget = self._budget_cb.currentData()
        self._budget_cb.blockSignals(True)
        self._budget_cb.clear()
        self._budget_cb.addItem(_ui_t("ui.chrome.all"), "")
        self._budget_cb.addItem(_ui_t("ui.chrome.has_budget"), "has")
        self._budget_cb.addItem(_ui_t("ui.chrome.no_budget"), "none")
        ix = self._budget_cb.findData(prev_budget)
        self._budget_cb.setCurrentIndex(ix if ix >= 0 else 0)
        self._budget_cb.blockSignals(False)
        self._apply_filters()

    def _apply_filters(self, *_args) -> None:
        self.proxy.set_filters(
            search=self._search.text(),
            type_=self._type_cb.currentData() or "",
            owner=self._owner_cb.currentData() or "",
            budget=self._budget_cb.currentData() or "",
        )
        self._update_total_footer()

    def _update_total_footer(self) -> None:
        """条7: 底部合计行 = 当前筛选可见行的 面积 + 预算金额 求和(层数等不合计)。"""
        n = self.proxy.rowCount()
        area = budget = 0.0
        for r in range(n):
            area += _summary_num(self.proxy.index(r, 6).data())
            budget += _summary_num(self.proxy.index(r, 7).data())
        cells = [""] * len(self.HEADERS)
        cells[0] = _ui_t("ui.chrome.total_current_filter")
        cells[6] = f"{area:,.2f}" if area else ""
        cells[7] = f"{budget:,.2f}" if budget else ""
        for c in range(len(self.HEADERS)):
            it = QStandardItem(cells[c])
            it.setEditable(False)
            if c in (6, 7):
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if c in (0, 6, 7):
                font = it.font()
                font.setBold(True)
                it.setFont(font)
            self.footer_model.setItem(0, c, it)
            self.footer_view.setColumnWidth(c, self.table.columnWidth(c))  # 列宽跟主表
        self.footer_view.setVisible(n > 0)

    def retranslate(self) -> None:
        self.src.setHorizontalHeaderLabels(self._translated_headers())
        self._search.setPlaceholderText(_ui_t("ui.chrome.search_project_code_name_cost_owner"))
        self._type_label.setText(_ui_t("ui.chrome.type"))
        self._owner_label.setText(_ui_t("ui.chrome.cost_owner"))
        self._budget_label.setText(_ui_t("ui.chrome.budget"))
        for row in range(self.src.rowCount()):
            item = self.src.item(row, 8)
            if item is not None and item.text():
                item.setText(_ui_t("ui.chrome.view_version"))
        self._repopulate_options(
            [
                self._type_cb.itemData(i)
                for i in range(1, self._type_cb.count())
                if self._type_cb.itemData(i)
            ],
            [
                self._owner_cb.itemData(i)
                for i in range(1, self._owner_cb.count())
                if self._owner_cb.itemData(i)
            ],
        )
        self._update_total_footer()

    def _translated_headers(self) -> list[str]:
        labels = [
            column_title(key, default)
            for key, default in zip(self.HEADER_KEYS, self.HEADERS[:7], strict=True)
        ]
        labels.extend(
            (
                _ui_t("wd.budget.summary.column.budget_amount"),
                _ui_t("wd.budget.summary.column.version"),
            )
        )
        return labels

    def _on_clicked(self, index) -> None:
        if not index.isValid() or self._workbook is None:
            return
        col = index.column()
        row = self.proxy.mapToSource(index).row()
        if col == 1:
            it = self.src.item(row, 1)
            pid = it.data(_PID_ROLE) if it is not None else None
            if pid:
                self._workbook.select_project_tab(pid)
        elif col == 8:
            it = self.src.item(row, 8)
            if it is not None and it.text():
                pid = it.data(_PID_ROLE)
                if pid:
                    self._workbook.open_version_history(pid)


class ProjectPickerButton(QPushButton):
    """匹配项目单元格: 点击弹出「识别项目名称」单元格同款 `FilterDropdownEditor`
    (顶部搜索框 + 单选宽列表 + 横向滚动, 点选即定), 替代原可编辑 QComboBox。"""

    picked = pyqtSignal()  # 选中某项目后发出(宿主据此自动取消「不导入」)
    PLACEHOLDER_KEY = "wd.budget.project_picker.placeholder"

    def __init__(self, projects, current_pid="", parent=None):
        super().__init__(parent)
        self._options: list[str] = []
        self._disp_to_pid: dict[str, str] = {}
        self._pid_to_disp: dict[str, str] = {}
        for pid, pname in projects:
            disp = f"{pname}  ({pid})" if pname else str(pid)
            self._options.append(disp)
            self._disp_to_pid[disp] = str(pid)
            self._pid_to_disp[str(pid)] = disp
        self._pid = ""
        self.setStyleSheet("QPushButton{text-align:left; padding:2px 8px;}")
        self.setToolTip(_ui_t("ui.chrome.click_to_search_and_select_a_project_single_selection"))
        self.clicked.connect(self._open_popup)
        self.set_pid(current_pid)

    def set_pid(self, pid) -> None:
        self._pid = str(pid or "")
        self.setText(self._pid_to_disp.get(self._pid, _ui_t(self.PLACEHOLDER_KEY)))

    def current_pid(self) -> str:
        return self._pid

    def _open_popup(self) -> None:
        popup = FilterDropdownEditor(self._options, self._pid_to_disp.get(self._pid, ""), self)
        popup.setWindowFlags(Qt.WindowType.Popup)
        popup.setMinimumWidth(max(self.width(), 320))
        popup.list_item_clicked.connect(lambda p=popup: self._on_pick(p))
        popup.move(self.mapToGlobal(self.rect().bottomLeft()))
        popup.show()
        line = popup.findChild(QLineEdit)
        if line is not None:
            line.setFocus()

    def _on_pick(self, popup) -> None:
        pid = self._disp_to_pid.get(popup.currentText(), "")
        popup.close()
        popup.deleteLater()
        if pid:
            self.set_pid(pid)
            self.picked.emit()


class BudgetProjectMatchDialog(QDialog):
    """导入向导第 2 步: 逐个确认工作表 → 项目的匹配。每行「匹配项目」= `ProjectPickerButton`
    (识别项目名称单元格同款搜索+单选浮层); 顶部搜索栏可快速定位行; 不需要导入的勾「不导入」。

    ``scans`` = scan_budget_files() 的输出; ``projects`` = [(project_id, name)]。
    """

    def __init__(self, scans, projects, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_ui_t("ui.chrome.confirm_budget_match"))
        self.resize(820, 500)
        self._scans = list(scans)
        self._projects = list(projects)
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(_ui_t("ui.chrome.please_confirm_the_project_for_each_worksheet_click_match_project_to_search_and_select_check_import_for_worksheets_to_import"))
        )
        # 顶部搜索栏: 按 文件/工作表/项目 过滤显示行, 便于在多工作表里快速定位(仅定位, 不影响导入范围)。
        self._row_search = QLineEdit(self)
        self._row_search.setPlaceholderText(_ui_t("ui.chrome.search_file_worksheet_project_to_quickly_locate_the_row_you_want_to_import"))
        self._row_search.setClearButtonEnabled(True)
        self._row_search.textChanged.connect(self._filter_rows)
        layout.addWidget(self._row_search)

        self.table = QTableWidget(len(self._scans), 4, self)
        self.table.setHorizontalHeaderLabels(
            [
                _ui_t("wd.budget.match.column.file"),
                _ui_t("wd.budget.match.column.sheet"),
                _ui_t("wd.budget.match.column.project"),
                _ui_t("wd.budget.match.column.import"),
            ]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setColumnWidth(0, 190)
        self.table.setColumnWidth(1, 150)
        self.table.setColumnWidth(2, 360)
        self.table.setColumnWidth(3, 60)
        self._pickers: list[ProjectPickerButton] = []
        self._checks: list[QCheckBox] = []
        for r, scan in enumerate(self._scans):
            f_item = QTableWidgetItem(str(scan.get("file_name", "")))
            f_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(r, 0, f_item)
            sheet_name = str(scan.get("sheet_name", ""))
            if scan.get("sheet_scope") == "whole_file":
                sheet_name = _ui_t("budget.scan.whole_file")
            error_code = str(scan.get("error_code") or "")
            visible_sheet = (
                _ui_t("budget.scan.sheet_failed").format(sheet=sheet_name)
                if error_code
                else sheet_name
            )
            s_item = QTableWidgetItem(visible_sheet)
            s_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            if error_code == "file_read_failed":
                s_item.setToolTip(
                    _ui_error_message(
                        "budget.scan.file_failed",
                        scan.get("error"),
                        context="budget_workbook.BudgetProjectMatchDialog.file_scan",
                    )
                )
            elif error_code == "cost_code_missing":
                s_item.setToolTip(_ui_t("budget.scan.cost_code_missing"))
            self.table.setItem(r, 1, s_item)
            sug = str(scan.get("suggested_project_id") or "")
            picker = ProjectPickerButton(self._projects, sug, self)
            picker.picked.connect(lambda _=None, row=r: self._checks[row].setChecked(True))
            self.table.setCellWidget(r, 2, picker)
            self._pickers.append(picker)
            chk = QCheckBox(self)
            chk.setChecked(bool(sug))  # 有匹配建议 → 默认勾「导入」; 无建议 → 不勾, 待用户处理
            holder = QWidget(self)
            h = QHBoxLayout(holder)
            h.setContentsMargins(0, 0, 0, 0)
            h.addStretch()
            h.addWidget(chk)
            h.addStretch()
            self.table.setCellWidget(r, 3, holder)
            self._checks.append(chk)
        # #2: 同一次导入里多个工作表匹配到"同一项目"→默认只保留最后一个, 其余勾「不导入」。
        from collections import Counter

        sug_ids = [str(s.get("suggested_project_id") or "") for s in self._scans]
        counts = Counter(p for p in sug_ids if p)
        last_index = {p: i for i, p in enumerate(sug_ids) if p}
        for i, p in enumerate(sug_ids):
            if p and counts[p] > 1 and i != last_index[p]:
                self._checks[i].setChecked(False)  # 重复 → 默认不勾「导入」(不导入)
                item = self.table.item(i, 1)
                if item is not None:
                    item.setToolTip(_ui_t("ui.chrome.duplicate_project_by_default_only_the_last_worksheet_is_imported_others_are_not_can_be_manually_changed"))
        layout.addWidget(self.table, 1)
        sel_bar = QHBoxLayout()
        btn_all = QPushButton(_ui_t("ui.chrome.import_all"), self)
        btn_all.clicked.connect(lambda: self._set_all_imported(True))
        btn_none = QPushButton(_ui_t("ui.chrome.import_none"), self)
        btn_none.clicked.connect(lambda: self._set_all_imported(False))
        sel_bar.addWidget(btn_all)
        sel_bar.addWidget(btn_none)
        sel_bar.addStretch()
        layout.addLayout(sel_bar)
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _filter_rows(self, text) -> None:
        """按关键字隐藏不匹配的行(文件/工作表/已选项目)。仅影响显示, 不改变导入范围。"""
        low = str(text or "").strip().casefold()
        for r in range(self.table.rowCount()):
            if not low:
                self.table.setRowHidden(r, False)
                continue
            hay = []
            for c in (0, 1):
                it = self.table.item(r, c)
                if it is not None:
                    hay.append(it.text())
            if r < len(self._pickers):
                hay.append(self._pickers[r].text())
            self.table.setRowHidden(r, low not in " ".join(hay).casefold())

    def _set_all_imported(self, imported: bool) -> None:
        for chk in self._checks:
            chk.setChecked(imported)

    def selections(self) -> list:
        """[(scan, project_id, project_name)] for rows ticked 「导入」 that picked a project
        (隐藏的行也照常计入——搜索仅用于定位, 不改变导入范围)。"""
        out = []
        name_by_id = {pid: pname for pid, pname in self._projects}
        for scan, picker, chk in zip(self._scans, self._pickers, self._checks, strict=True):
            if not chk.isChecked():  # 勾=导入; 没勾=不导入
                continue
            pid = picker.current_pid()
            if not pid:
                continue
            out.append((scan, pid, name_by_id.get(pid, "")))
        return out


class BudgetVersionHistoryDialog(QDialog):
    """项目预算的版本历史 (M6): 列出各版本(导入时间/用户/金额/来源/是否当前),
    双击某行 → 只读渲染该版本的预算 sheet。``versions`` = parse_version_row() 列表
    (按导入时间倒序, 来自 history_for_project)。"""

    HEADERS = (
        "dlg.budget_history.header.imported_at",
        "dlg.budget_history.header.imported_by",
        "dlg.budget_history.header.budget_amount",
        "dlg.budget_history.header.source_file",
        "dlg.budget_history.header.status",
        "dlg.budget_history.header.action",
    )

    def __init__(self, versions, project_name, parent=None, on_set_current=None):
        super().__init__(parent)
        from costflow.services.i18n import t

        self.setWindowTitle(t("dlg.budget_history.title").format(project=project_name))
        self.resize(800, 430)
        self._versions = list(versions)
        # on_set_current(version_id) -> 刷新后的版本列表(或 None 表示失败/无变化)。需求5。
        self._on_set_current = on_set_current
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                t("dlg.budget_history.summary").format(n=len(self._versions))
            )
        )
        self.table = QTableWidget(0, len(self.HEADERS), self)
        self.table.setHorizontalHeaderLabels([t(h) for h in self.HEADERS])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        # owner 2026-06-26 (560 后续): 单元格区域选择 → 选区合计可拖选求和(与科目视角一致)。
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellDoubleClicked.connect(self._open_version)
        layout.addWidget(self.table, 1)
        self._populate()
        hint = QLabel(t("dlg.budget_history.hint"))
        hint.setStyleSheet("color:#6b7280;")
        layout.addWidget(hint)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        close_btn = btns.button(QDialogButtonBox.StandardButton.Close)
        if close_btn is not None:
            close_btn.setText(t("common.close"))
        btns.rejected.connect(self.reject)
        btns.accepted.connect(self.accept)
        layout.addWidget(btns)

    def _populate(self) -> None:
        from costflow.services.i18n import t

        self.table.setRowCount(len(self._versions))
        for r, v in enumerate(self._versions):
            amt = v.get("budget_amount")
            amt_txt = "" if amt is None else f"{float(amt):,.2f}"
            is_cur = bool(v.get("is_current"))
            cells = (
                _fmt_ts(v.get("imported_at")),
                str(v.get("imported_by") or ""),
                amt_txt,
                str(v.get("source_file_name") or ""),
                t("dlg.budget_history.state.current")
                if is_cur
                else t("dlg.budget_history.state.history"),
            )
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if c == 2:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if is_cur:
                    it.setForeground(Qt.GlobalColor.darkGreen)
                self.table.setItem(r, c, it)
            self.table.setCellWidget(r, 5, self._action_widget(v, is_cur))

    def _action_widget(self, v, is_cur: bool) -> QWidget:
        from costflow.services.i18n import t

        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(4, 1, 4, 1)
        if is_cur:
            lbl = QLabel(t("dlg.budget_history.current_badge"))
            lbl.setStyleSheet("color:#107c41; font-weight:bold;")
            lay.addWidget(lbl)
        else:
            btn = QPushButton(t("dlg.budget_history.set_current"))
            btn.setEnabled(self._on_set_current is not None)
            vid = str(v.get("version_id") or "")
            btn.clicked.connect(lambda _=False, vid=vid: self._set_current(vid))
            lay.addWidget(btn)
        lay.addStretch(1)
        return w

    def _set_current(self, version_id: str) -> None:
        from costflow.services.i18n import t

        if not version_id or self._on_set_current is None:
            return
        try:
            new_versions = self._on_set_current(version_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("dlg.budget_history.set_current_title"), _ui_error_message('ui.view.budget_workbook.set_current.message', e, context='budget_workbook._set_current'))
            return
        if new_versions is _BUDGET_ACTION_PENDING:
            QMessageBox.information(
                self,
                t("dlg.budget_history.set_current_title"),
                t("dlg.budget_history.set_current_pending"),
            )
            return
        if new_versions is None or new_versions is False:
            QMessageBox.warning(
                self,
                t("dlg.budget_history.set_current_title"),
                t("dlg.budget_history.set_current_failed"),
            )
            return
        self._versions = list(new_versions)
        self._populate()
        QMessageBox.information(
            self,
            t("dlg.budget_history.set_current_title"),
            t("dlg.budget_history.set_current_done"),
        )

    def _open_version(self, row: int, _col: int) -> None:
        from costflow.services.i18n import t

        if not (0 <= row < len(self._versions)):
            return
        v = self._versions[row]
        dlg = QDialog(self)
        dlg.setWindowTitle(
            t("dlg.budget_history.readonly_title").format(ts=_fmt_ts(v.get("imported_at")))
        )
        dlg.resize(940, 620)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.addWidget(BudgetSheetWidget(v, editable=False, parent=dlg))
        dlg.exec()
