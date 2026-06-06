"""Grid rendering, matrix mode and column-state behavior for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
``GridMixin`` in, so every ``self`` reference resolves through the normal MRO
and runtime behavior is unchanged.

The v2 Grid widget, column metadata and row presenters
(``costflow.views.grid``/``grid_columns``/``presenter`` ...) are imported lazily
inside the methods.
"""

from __future__ import annotations

import time

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)


class GridMixin:
    """v2 grid refresh, view modes, matrix expansion, freeze and column state."""

    def _v2_refresh_all_views(self, records=None):
        """刷新主网格 + 所有已打开的子窗口（owner ROUND4 ① 编辑联动地基）。

        核心原则：任何地方改了单元格，都要让「所有界面/视角/窗口」同步、不失真。
        主网格走 ``_v2_refresh_grid``；子窗口各自带一个 ``_v2_refresh`` 刷新回调
        （打开上级完整行 / 当前项目被拆分行），独立作用域工作台回退用 ``reload_rows``。
        已关闭/销毁的窗口（PyQt 包装的 C++ 对象失效）用 RuntimeError 兜底跳过
        （参考 ribbon eventFilter 的兜底）。
        """
        self._v2_refresh_grid(records)
        for attr in (
            "_v2_parent_row_dialogs",
            "_v2_split_parent_dialogs",
            "_v2_scoped_dialogs",
        ):
            for dlg in list(getattr(self, attr, None) or []):
                refresh = getattr(dlg, "_v2_refresh", None) or getattr(dlg, "reload_rows", None)
                if refresh is None:
                    continue
                try:
                    refresh()
                except RuntimeError:
                    pass  # 窗口已关闭/销毁，跳过
                except Exception as e:  # noqa: BLE001 — 单个子窗口刷新失败不应中断其它
                    print(f"_v2_refresh_all_views warning: {e}")

    def _v2_refresh_grid(self, records=None):
        """Rebuild GridRow payloads via presenter and push to the new Grid."""
        if self._v2_dyn_grid is None:
            return
        refresh_start = time.perf_counter()
        try:
            from costflow.views.presenter import (
                build_cost_summary_rows,
                build_footer_row,
                build_project_info_rows,
                build_rows,
            )

            if hasattr(self, "lbl_table_hint"):
                self.lbl_table_hint.setText("正在应用筛选...")
                self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                QApplication.processEvents()
            # is_cost_summary 必须在 records is None 与否两条分支前定义；
            # _v2_apply_filters 会显式传入 survivors（非 None），此时仍要根据
            # 当前视角决定是否再做一次 summary 兜底过滤。早期版本把定义放在
            # `if records is None:` 内部，导致组合筛选 → records 已经传入时
            # 触发 UnboundLocalError，外层 try/except 吞掉异常，数据展示栏
            # 维持上一次的内容，看起来像“筛选不起作用”。
            try:
                from costflow.views.grid_columns import ViewMode as _GridViewMode

                is_cost_summary = self._v2_view_mode == _GridViewMode.COST_SUMMARY
            except Exception:
                is_cost_summary = False
            if records is None:
                if is_cost_summary:
                    records = [
                        r for r in self._costflow_records if self._v2_summary_record_allowed(r)
                    ]
                elif self._v2_filtered_ids is None:
                    records = list(self._costflow_records)
                else:
                    records = [
                        r for r in self._costflow_records if r.record_id in self._v2_filtered_ids
                    ]
            if is_cost_summary:
                records = [r for r in records if self._v2_summary_record_allowed(r)]
            if getattr(self._v2_view_mode, "value", "") == "project_info":
                rows = build_project_info_rows(self._costflow_db) if self._costflow_db is not None else []
                self._v2_apply_project_info_ui_permissions(rows)
                self._v2_base_grid_rows = list(rows)
                rows = self._v2_apply_header_filters_to_rows(rows)
                mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
                frozen_count = int(
                    (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
                )
                runtime_columns = None
                runtime_groups = None
                try:
                    from costflow.views.grid_columns import GridColumn, GridGroup, visible_columns

                    static_columns = visible_columns(self._v2_view_mode, self._v2_hidden_keys)
                    custom_columns = []
                    if self._costflow_db is not None:
                        for custom in self._costflow_db.fetchall(
                            """
                            SELECT column_key, label FROM cloud_custom_columns
                            WHERE org_id='local' AND view_key='project_info' AND is_deleted=0
                            ORDER BY order_index ASC, column_key ASC
                            """
                        ):
                            key = str(custom["column_key"] or "")
                            if key and key not in (self._v2_hidden_keys or set()):
                                custom_columns.append(
                                    GridColumn(
                                        key,
                                        str(custom["label"] or key),
                                        "project_info_custom_band",
                                        editable=False,
                                        width=140,
                                        visible_modes={self._v2_view_mode},
                                    )
                                )
                    if custom_columns:
                        runtime_columns = [*static_columns, *custom_columns]
                        runtime_groups = {
                            "project_info_custom_band": GridGroup(
                                "project_info_custom_band",
                                "项目信息自定义列",
                                visible_modes={self._v2_view_mode},
                                bg="#F1ECE3",
                                fg="#5D4037",
                            )
                        }
                except Exception as e:
                    print(f"project info custom columns warning: {e}")
                self._v2_dyn_grid.apply_state(
                    rows=rows,
                    footer=None,
                    mode=self._v2_view_mode,
                    hidden_keys=self._v2_hidden_keys,
                    matrix_columns=runtime_columns,
                    matrix_groups=runtime_groups,
                    frozen_count=frozen_count,
                    collapsed_groups=self._v2_collapsed_groups_for_mode(),
                )
                self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
                self._v2_update_header_markers()
                self._v2_update_grid_summary_bar(records, rows)
                self._v2_update_matrix_ui(matrix_active=False)
                if hasattr(self, "lbl_table_hint"):
                    self.lbl_table_hint.setText(
                        f"项目信息表：共 {len(rows):,} 个 Project master 项目。"
                    )
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            if is_cost_summary:
                filters = None
                if hasattr(self, "_v2_cost_summary_filter_for_presenter"):
                    filters = self._v2_cost_summary_filter_for_presenter()
                rows = (
                    build_cost_summary_rows(self._costflow_db, filters=filters, user_id="local")
                    if self._costflow_db is not None
                    else []
                )
                if not rows and self._costflow_split_engine is not None and self._costflow_cost_codes is not None:
                    self._v2_ensure_splits_for_records(records)
                    rows = build_rows(
                        records,
                        self._costflow_split_engine,
                        self._costflow_cost_codes,
                        view_mode=self._v2_view_mode,
                        contracts_by_row=self._v2_build_contracts_by_row(
                            self._costflow_split_engine, records
                        ),
                        budgets=self._v2_load_budgets(),
                        external_costs=self._v2_load_external_costs(),
                        analysis_overrides=self._v2_analysis_overrides(),
                        project_resolver=self._v2_project_resolver(),
                        vendor_resolver=self._v2_vendor_resolver(),
                        cost_summary_token_overrides=self._v2_get_cost_summary_token_overrides(),
                    )
                self._v2_apply_cost_summary_ui_permissions(rows)
                self._v2_base_grid_rows = list(rows)
                rows = self._v2_apply_header_filters_to_rows(rows)
                mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
                frozen_count = int(
                    (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
                )
                try:
                    from costflow.views.grid_columns import (
                        GridColumn,
                        GridGroup,
                        visible_columns,
                    )

                    runtime_columns = visible_columns(self._v2_view_mode, self._v2_hidden_keys)
                    custom_columns = []
                    if self._costflow_db is not None:
                        for custom in self._costflow_db.fetchall(
                            """
                            SELECT column_key, label FROM cloud_custom_columns
                            WHERE org_id='local' AND view_key='cost_summary' AND is_deleted=0
                            ORDER BY order_index ASC, column_key ASC
                            """
                        ):
                            key = str(custom["column_key"] or "")
                            if key and key not in (self._v2_hidden_keys or set()):
                                custom_columns.append(
                                    GridColumn(
                                        key,
                                        str(custom["label"] or key),
                                        "summary_custom_band",
                                        editable=True,
                                        width=140,
                                        visible_modes={self._v2_view_mode},
                                    )
                                )
                    runtime_columns = [*runtime_columns, *custom_columns]
                    footer = build_footer_row(
                        rows,
                        runtime_columns,
                        self._v2_view_mode,
                    )
                except Exception as e:
                    print(f"footer build warning: {e}")
                    footer = None
                    runtime_columns = None
                    custom_columns = []
                self._v2_dyn_grid.apply_state(
                    rows=rows,
                    footer=footer,
                    mode=self._v2_view_mode,
                    hidden_keys=self._v2_hidden_keys,
                    matrix_columns=runtime_columns if custom_columns else None,
                    matrix_groups={
                        "summary_custom_band": GridGroup(
                            "summary_custom_band",
                            "自定义列",
                            visible_modes={self._v2_view_mode},
                            bg="#F1ECE3",
                            fg="#5D4037",
                        )
                    }
                    if custom_columns
                    else None,
                    frozen_count=frozen_count,
                    collapsed_groups=self._v2_collapsed_groups_for_mode(),
                )
                self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
                self._v2_update_header_markers()
                self._v2_update_grid_summary_bar(records, rows)
                self._v2_update_matrix_ui(matrix_active=False)
                if hasattr(self, "lbl_table_hint"):
                    confirmed = sum(1 for row in rows if row.raw_cells.get("section") == "confirmed")
                    unconfirmed = len(rows) - confirmed
                    self.lbl_table_hint.setText(
                        f"成本汇总：Project master {confirmed:,} 行，未确认区域 {unconfirmed:,} 行。"
                    )
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            split_engine = self._costflow_split_engine
            cost_codes = self._costflow_cost_codes
            if split_engine is None or cost_codes is None:
                self._v2_dyn_grid.set_rows([])
                return
            t0 = time.perf_counter()
            self._v2_ensure_splits_for_records(records)
            self._v2_perf("v2_refresh.ensure_splits", t0, records=len(records))
            if hasattr(self, "lbl_table_hint"):
                self.lbl_table_hint.setText("正在渲染数据展示栏...")
                self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                QApplication.processEvents()
            warn_too_many = len(records) > self.V2_GRID_WARN_RECORD_COUNT
            # Fix 4: when the user has actively narrowed by project, only show
            # the L2 / L3 sub-rows whose project matches. If a record only has
            # one matching child, also hide its aggregate L1 so the column
            # cleanly shows the single project.
            t0 = time.perf_counter()
            hide_split_ids = self._v2_compute_project_hide_ids(records)
            parent_split_ids = set(split_engine.rows_to_hide_when_split_hidden())
            # ?????? (toolbar toggle, bullet ?): hide L1 + parent L2's.
            if self._v2_hide_split_rows:
                hide_split_ids = set(hide_split_ids)
                hide_split_ids.update(parent_split_ids)
            else:
                # When explicitly showing split parents, project-filter collapse
                # must not keep aggregate parent rows hidden.
                hide_split_ids = set(hide_split_ids) - parent_split_ids
            # Phase 5.1/5.4 — pull contract aggregations from the engine so
            # the presenter can fill contract-band cells. Falls back to {}
            # when no contracts have been assigned yet (legacy / first-run).
            self._v2_perf("v2_refresh.hide_ids", t0, hide=len(hide_split_ids))
            contracts_by_row = self._v2_build_contracts_by_row(split_engine, records)
            budgets = self._v2_load_budgets()
            user_modified_cells = self._v2_user_modified_cells()
            adjustment_logs = self._v2_adjustment_logs()
            external_costs = self._v2_load_external_costs()
            analysis_overrides = self._v2_analysis_overrides()
            is_cost_summary = getattr(self._v2_view_mode, "value", "") == "cost_summary"
            cache_key = None
            if is_cost_summary:
                cache_key = (
                    len(records),
                    sum(int(getattr(r, "record_id", 0) or 0) for r in records),
                    len(getattr(split_engine, "all_rows", {}) or {}),
                    len(contracts_by_row),
                    len(budgets),
                    len(external_costs),
                    len(analysis_overrides),
                    getattr(self, "_v2_project_alias_version", 0),
                    tuple(sorted(self._v2_summary_flow_types or set())),
                    tuple(sorted(self._v2_summary_statuses or set())),
                    tuple(sorted(self._v2_load_summary_project_filter(), key=str.casefold)),
                    tuple(sorted((self._v2_get_cost_summary_token_overrides() or {}).items())),
                )
            cached = getattr(self, "_v2_cost_summary_cache", None)
            # 多项目矩阵视角:用户在 ProjectFilterWidget 选了 >=2 项目并切换到
            # 供应商 / 指标 / 合约 / 科目视角时,直接走 build_matrix_rows()
            # + Grid.set_matrix_columns(),跳过常规 build_rows + set_view_mode 路径。
            matrix_projects = self._v2_matrix_eligible_projects()
            if matrix_projects:
                from costflow.views.grid_columns import build_matrix_columns
                from costflow.views.presenter import build_matrix_rows

                expanded = set(self._v2_matrix_expanded_for_mode())
                # 过滤掉已经不存在于当前选中项目集合的展开记录。
                expanded &= set(matrix_projects)
                detail_keys = self._v2_matrix_detail_keys_for_mode()
                cols, groups = build_matrix_columns(
                    self._v2_view_mode,
                    matrix_projects,
                    expanded_projects=expanded,
                    detail_keys=detail_keys,
                )
                # 新语义: 矩阵列对应 ProjectFilter 的 chip groups, 不再依赖
                # canonical project_id; 列名即 group.label。
                matrix_groups = self._v2_matrix_groups()
                t0 = time.perf_counter()
                rows = build_matrix_rows(
                    records,
                    split_engine,
                    cost_codes,
                    view_mode=self._v2_view_mode,
                    project_names=matrix_projects,
                    contracts_by_row=contracts_by_row,
                    budgets=budgets,
                    analysis_overrides=analysis_overrides,
                    external_costs=external_costs,
                    hide_split_row_ids=hide_split_ids,
                    vendor_resolver=self._v2_vendor_resolver(),
                    project_resolver=self._v2_project_resolver(),
                    project_groups=matrix_groups,
                )
                self._v2_perf(
                    "v2_refresh.build_matrix_rows", t0, rows=len(rows), records=len(records)
                )
                # 矩阵模式：自动冻结锚定列（vendor_id/supplier_name 等主维度），
                # 但不污染用户在普通模式下的 frozen_count 设置。
                anchor_count = self._v2_matrix_anchor_count()
                # 同步状态条文案，加"(矩阵锚定)"后缀。
                fs = getattr(self, "_v2_freeze_status", None)
                if fs is not None and anchor_count:
                    fs.setText(f"已冻结左侧 {anchor_count} 列 (矩阵锚定)")
                    fs.setStyleSheet("color: #107c41; font-weight: bold;")
                # 脚部合计行由列内自带,故清空 footer。
                self._v2_base_grid_rows = list(rows)
                rows = self._v2_apply_header_filters_to_rows(rows)
                t0 = time.perf_counter()
                self._v2_dyn_grid.apply_state(
                    rows=rows,
                    footer=None,
                    matrix_columns=cols,
                    matrix_groups=groups,
                    frozen_count=anchor_count,
                    collapsed_groups=set(),
                )
                self._v2_perf("v2_refresh.grid_apply", t0, rows=len(rows), matrix=1)
                self._v2_update_header_markers()
                self._v2_update_grid_summary_bar(records, rows)
                self._v2_update_matrix_ui(matrix_active=True, matrix_projects=matrix_projects)
                print(
                    f"[v2_grid] 矩阵渲染 {len(rows)} 行 / 项目 {len(matrix_projects)} 个 / 输入 {len(records)} 条 record，视角={self._v2_view_mode}"
                )
                if hasattr(self, "lbl_table_hint"):
                    self.lbl_table_hint.setText(
                        f"多项目矩阵模式：共 {len(matrix_projects)} 个项目并列展示。"
                        f"点击项目列头 +/- 可展开/折叠该项目明细列。"
                    )
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                self._v2_perf(
                    "v2_refresh.total", refresh_start, rows=len(rows), records=len(records)
                )
                return
            if is_cost_summary and cached and cached.get("key") == cache_key:
                rows = list(cached.get("rows") or [])
            else:
                t0 = time.perf_counter()
                rows = build_rows(
                    records,
                    split_engine,
                    cost_codes,
                    view_mode=self._v2_view_mode,
                    contracts_by_row=contracts_by_row,
                    budgets=budgets,
                    external_costs=external_costs,
                    download_status=getattr(self, "_v2_download_status_by_record", {}),
                    hide_split_row_ids=hide_split_ids,
                    flow_group_by_cost_code=self._v2_flow_group_by_cost_code,
                    user_modified_cells=user_modified_cells,
                    adjustment_logs=adjustment_logs,
                    analysis_overrides=analysis_overrides,
                    metric_mode=getattr(self, "_v2_metric_mode", "unit_price"),
                    project_resolver=self._v2_project_resolver(),
                    vendor_resolver=self._v2_vendor_resolver(),
                    cost_summary_token_overrides=self._v2_get_cost_summary_token_overrides(),
                )
                self._v2_perf(
                    "v2_refresh.build_rows",
                    t0,
                    rows=len(rows),
                    records=len(records),
                    view=getattr(self._v2_view_mode, "value", self._v2_view_mode),
                )
                if is_cost_summary:
                    self._v2_cost_summary_cache = {"key": cache_key, "rows": list(rows)}
            if is_cost_summary:
                rows = self._v2_filter_cost_summary_rows(rows)
            self._v2_base_grid_rows = list(rows)
            rows = self._v2_apply_header_filters_to_rows(rows)
            try:
                from costflow.views.grid_columns import visible_columns

                footer = build_footer_row(
                    rows,
                    visible_columns(self._v2_view_mode, self._v2_hidden_keys),
                    self._v2_view_mode,
                )
            except Exception as e:
                print(f"footer build warning: {e}")
                footer = None
            mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
            frozen_count = int(
                (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
            )
            t0 = time.perf_counter()
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self._v2_dyn_grid.apply_state(
                    rows=rows,
                    footer=footer,
                    mode=self._v2_view_mode,
                    hidden_keys=self._v2_hidden_keys,
                    frozen_count=frozen_count,
                    collapsed_groups=self._v2_collapsed_groups_for_mode(),
                )
            finally:
                QApplication.restoreOverrideCursor()
            self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
            self._v2_perf("v2_refresh.grid_apply", t0, rows=len(rows), matrix=0)
            self._v2_update_header_markers()
            self._v2_update_grid_summary_bar(records, rows)
            self._v2_update_matrix_ui(matrix_active=False)
            # 项目 5: 调试日志确认数据流（首次启动空白排查使用）。
            print(
                f"[v2_grid] 渲染 {len(rows)} 行 / 输入 {len(records)} 条 record，视角={self._v2_view_mode}"
            )
            self._v2_perf("v2_refresh.total", refresh_start, rows=len(rows), records=len(records))
            if hasattr(self, "lbl_table_hint"):
                if warn_too_many:
                    self.lbl_table_hint.setText(
                        f"当前显示 {len(records):,} 条筛选后记录（{len(rows):,} 行）；"
                        f"超过 {self.V2_GRID_WARN_RECORD_COUNT:,} 条时建议进一步收窄筛选条件。"
                    )
                    self.lbl_table_hint.setStyleSheet("color: #d93025; font-weight: bold;")
                else:
                    self.lbl_table_hint.setText("")
                    self.lbl_table_hint.setStyleSheet("")
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"_v2_refresh_grid error: {e}")

    def _v2_on_view_mode_changed(self, mode=None):
        """Switch between 流程视角 / 合约视角 / 科目视角. ``mode`` is a
        ViewMode value (passed from TopToolbar dispatcher) or None to cycle."""
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            if mode is None:
                # Cycle through the common workbook views.
                cycle = [
                    ViewMode.COST_SUMMARY,
                    ViewMode.PROJECT_INFO,
                    ViewMode.FLOW,
                    ViewMode.CONTRACT,
                    ViewMode.COST_CODE,
                    ViewMode.SUPPLIER,
                    ViewMode.METRICS,
                    ViewMode.FEE_CATEGORY,
                ]
                try:
                    idx = cycle.index(self._v2_view_mode)
                except ValueError:
                    idx = 0
                mode = cycle[(idx + 1) % len(cycle)]
            if mode == self._v2_view_mode:
                return
            # 视角切换默认退出成本汇总钻取（_v2_open_cost_summary_project 流程会
            # 通过 _v2_suppress_project_default_view 抑制这里的清理）。
            if not getattr(self, "_v2_suppress_project_default_view", False):
                self._v2_summary_drilldown_active = False
            self._v2_remember_hidden_keys_for_mode()
            self._v2_remember_header_state_for_mode()
            self._v2_remember_frozen_count_for_mode()
            self._v2_view_mode = mode
            self._v2_hidden_keys = self._v2_hidden_keys_for_mode(mode)
            self._v2_load_header_state_for_mode(mode)
            self._v2_update_flow_group_cost_button()
            self._v2_update_metric_mode_button()
            self._v2_update_subject_group_buttons()
            self._v2_refresh_grid()
            # Keep TopToolbar toggle in sync (avoid recursion via blockSignals).
            if self._v2_top_toolbar is not None:
                self._v2_top_toolbar.set_view_mode(mode.value)
            self._v2_set_home_view_mode(mode.value)
        except Exception as e:
            print(f"_v2_on_view_mode_changed error: {e}")

    def _v2_update_flow_group_cost_button(self) -> None:
        btn = getattr(self, "_v2_flow_group_cost_btn", None)
        if btn is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            is_flow = self._v2_view_mode == ViewMode.FLOW
        except Exception:
            is_flow = False
        btn.setVisible(is_flow)
        btn.blockSignals(True)
        btn.setChecked(bool(self._v2_flow_group_by_cost_code))
        btn.blockSignals(False)

    def _v2_on_flow_group_cost_toggled(self, checked: bool) -> None:
        self._v2_flow_group_by_cost_code = bool(checked)
        self._v2_refresh_grid()

    def _v2_update_metric_mode_button(self) -> None:
        btn = getattr(self, "_v2_metric_mode_btn", None)
        if btn is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            is_metrics = self._v2_view_mode == ViewMode.METRICS
        except Exception:
            is_metrics = False
        btn.setVisible(is_metrics)
        btn.blockSignals(True)
        is_area = getattr(self, "_v2_metric_mode", "unit_price") == "area"
        btn.setChecked(is_area)
        btn.setText("指标：单方" if is_area else "指标：单价")
        btn.blockSignals(False)

    def _v2_on_metric_mode_toggled(self, checked: bool) -> None:
        self._v2_metric_mode = "area" if checked else "unit_price"
        self._v2_hidden_keys = self._v2_hidden_keys_for_mode(self._v2_view_mode)
        self._v2_update_metric_mode_button()
        self._v2_refresh_grid()

    def _v2_update_subject_group_buttons(self) -> None:
        # 折叠/展开/预算栏按钮已被表头 +/- 图标取代，这里仅保留接口避免调用方报错。
        return

    def _v2_column_keys_for_group(self, group_id: str, mode=None) -> list:
        try:
            from costflow.views.grid_columns import COLUMNS

            target_mode = mode or self._v2_view_mode
            return [c.key for c in COLUMNS if c.group_id == group_id and c.visible_in(target_mode)]
        except Exception:
            return []

    def _v2_current_column_group_id(self) -> str:
        if self._v2_dyn_grid is None:
            return ""
        try:
            ix = self._v2_dyn_grid.currentIndex()
            if not ix.isValid():
                return ""
            cols = self._v2_dyn_grid.grid_model().columns()
            if 0 <= ix.column() < len(cols):
                return cols[ix.column()].group_id
        except Exception:
            return ""
        return ""

    def _v2_on_group_toggle(self, group_id: str) -> None:
        """处理 Excel 风格列组 +/- 折叠/展开。

        - 折叠：把该组除首列外的所有列加入 hidden_keys，并记录到当前视角的
          ``_v2_collapsed_groups_by_mode``。
        - 展开：把该组所有列从 hidden_keys 中移除，并从折叠集中移除。
        - 多项目矩阵下点击项目列头 +/- 走 _v2_toggle_matrix_project,
          切换该项目的关键金额列/全部明细列。
        """
        if not group_id or self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        # 矩阵模式下:matrix_proj_<N> 切换该项目的展开/折叠;其它矩阵组(锚定/合计)
        # 暂不响应 toggle,以免误折叠主维度列。
        try:
            from costflow.views.grid_columns import (
                is_matrix_group_id,
                parse_matrix_project_group_id,
            )

            if is_matrix_group_id(group_id):
                proj_idx = parse_matrix_project_group_id(group_id)
                if proj_idx is not None:
                    self._v2_toggle_matrix_project(proj_idx)
                return
        except Exception as e:
            print(f"_v2_on_group_toggle matrix dispatch warning: {e}")
        try:
            keys = self._v2_column_keys_for_group(group_id)
            if not keys:
                return
            mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
            collapsed_map = getattr(self, "_v2_collapsed_groups_by_mode", None)
            if collapsed_map is None:
                collapsed_map = {}
                self._v2_collapsed_groups_by_mode = collapsed_map
            collapsed_set = set(collapsed_map.get(mode_key, set()))
            hidden = set(self._v2_hidden_keys or set())
            if group_id in collapsed_set:
                hidden.difference_update(keys)
                collapsed_set.discard(group_id)
            else:
                # 至少保留首列以便表头 +/- 仍然可点击。
                hidden.update(k for k in keys[1:])
                collapsed_set.add(group_id)
            self._v2_hidden_keys = hidden
            collapsed_map[mode_key] = collapsed_set
            self._v2_collapsed_groups_by_mode = collapsed_map
            if not self._v2_apply_grid_column_state_only():
                self._v2_refresh_grid()
            self._v2_persist_hidden_keys()
            self._v2_persist_collapsed_groups()
        except Exception as e:
            print(f"_v2_on_group_toggle warning: {e}")

    def _v2_apply_grid_column_state_only(self) -> bool:
        """Apply hidden/frozen/collapsed column state without rebuilding rows."""
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return False
        base_rows = getattr(self, "_v2_base_grid_rows", None)
        if base_rows is None:
            return False
        try:
            from costflow.views.grid_columns import visible_columns
            from costflow.views.presenter import build_footer_row

            rows = self._v2_apply_header_filters_to_rows(list(base_rows))
            mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
            frozen_count = int(
                (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
            )
            cols = visible_columns(self._v2_view_mode, self._v2_hidden_keys)
            footer = build_footer_row(rows, cols, self._v2_view_mode)
            start = time.perf_counter()
            self._v2_dyn_grid.apply_state(
                rows=rows,
                footer=footer,
                mode=self._v2_view_mode,
                hidden_keys=self._v2_hidden_keys,
                frozen_count=frozen_count,
                collapsed_groups=self._v2_collapsed_groups_for_mode(),
            )
            self._v2_perf("v2_column_state_only", start, rows=len(rows))
            self._v2_update_header_markers()
            self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
            return True
        except Exception as e:
            print(f"_v2_apply_grid_column_state_only warning: {e}")
            return False

    def _v2_collapsed_groups_for_mode(self, mode=None) -> set:
        mode = mode or self._v2_view_mode
        if mode is None:
            return set()
        key = getattr(mode, "value", str(mode))
        return set((getattr(self, "_v2_collapsed_groups_by_mode", {}) or {}).get(key, set()))

    def _v2_matrix_eligible_projects(self) -> list:
        """矩阵(多项目并列)功能已按 owner 要求移除 (2026-06-06)：永不进入矩阵模式。

        这是矩阵激活的唯一闸口——恒返回 [] 即让 _v2_refresh_grid 始终走常规
        build_rows 路径。其余 _v2_matrix_* 方法/build_matrix_* 已成死代码，留待
        清理(见 plan)。"""
        return []

    def _v2_matrix_eligible_projects_legacy(self) -> list:
        try:
            from costflow.views.grid_columns import is_matrix_supported
        except Exception:
            return []
        if self._v2_view_mode is None or not is_matrix_supported(self._v2_view_mode):
            return []
        if getattr(self, "_v2_summary_drilldown_active", False):
            return []
        if str(getattr(self, "_v2_project_drilldown_key", "") or ""):
            return []
        if self._v2_project_filter is None:
            return []
        try:
            state = self._v2_project_filter.state()
        except Exception:
            return []
        # 用户禁用矩阵时，即使条件满足也返回 []
        mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        disabled = (getattr(self, "_v2_matrix_disabled_by_mode", {}) or {}).get(mode_key, False)
        if disabled:
            return []
        groups = [g for g in (getattr(state, "groups", []) or []) if g.members]
        if len(groups) >= 2:
            return [g.label for g in groups]
        return []

    def _v2_matrix_groups(self) -> list:
        """返回当前矩阵列对应的 (label, members_set) 列表; 矩阵未激活时返回 []。"""
        if self._v2_project_filter is None:
            return []
        try:
            state = self._v2_project_filter.state()
        except Exception:
            return []
        return [
            (g.label, set(g.members)) for g in (getattr(state, "groups", []) or []) if g.members
        ]

    def _v2_matrix_canonical_projects(self, raw_names) -> list:
        """把用户在 ProjectFilter 里选中的 raw 名称按 ProjectResolver canonical
        归并，返回去重后的展示名列表（按 casefold 排序）。

        - 解析得到 canonical key 优先用 ``project_id``；解析失败 / unmatched
          则退回 ``casefold(raw_name)`` 作为 key，确保不会误并未识别的名字。
        - 每个 canonical key 选择最长的 raw 名字作为展示名，便于在矩阵列头
          看清完整地址（避免 "2 lowery" 这种短形式覆盖 "2 lowery dr"）。
        """
        try:
            resolver = self._v2_project_resolver()
        except Exception:
            resolver = None
        canonical_to_display: dict = {}
        for raw in raw_names:
            canonical = None
            if resolver is not None:
                try:
                    res = resolver.resolve_token(raw)
                    if res and getattr(res, "project_id", ""):
                        canonical = res.project_id.upper()
                    elif res and getattr(res, "project_name", ""):
                        canonical = res.project_name.casefold()
                except Exception:
                    canonical = None
            if not canonical:
                canonical = raw.casefold()
            cur = canonical_to_display.get(canonical)
            if cur is None or len(raw) > len(cur):
                canonical_to_display[canonical] = raw
        return sorted(canonical_to_display.values(), key=str.casefold)

    def _v2_matrix_expanded_for_mode(self, mode=None) -> set:
        mode = mode or self._v2_view_mode
        if mode is None:
            return set()
        key = getattr(mode, "value", str(mode))
        return set((getattr(self, "_v2_matrix_expanded_by_mode", {}) or {}).get(key, set()))

    def _v2_toggle_matrix_project(self, project_index: int) -> None:
        """点击矩阵项目列组的 +/- 时调用:切换该项目的展开/折叠状态。"""
        if self._v2_view_mode is None:
            return
        matrix_projects = self._v2_matrix_eligible_projects()
        if project_index < 0 or project_index >= len(matrix_projects):
            return
        name = matrix_projects[project_index]
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_expanded_by_mode", None)
        if store is None:
            store = {}
            self._v2_matrix_expanded_by_mode = store
        expanded = set(store.get(key, set()))
        if name in expanded:
            expanded.discard(name)
        else:
            expanded.add(name)
        store[key] = expanded
        self._v2_matrix_expanded_by_mode = store
        try:
            self._v2_persist_matrix_expanded()
        except Exception as e:
            print(f"_v2_persist_matrix_expanded warning: {e}")
        self._v2_refresh_grid()

    def _v2_persist_matrix_expanded(self) -> None:
        if getattr(self, "_costflow_cache", None) is None:
            return
        try:
            payload = {
                k: sorted(v)
                for k, v in (getattr(self, "_v2_matrix_expanded_by_mode", {}) or {}).items()
                if v
            }
            self._costflow_cache.set_user_pref("matrix_expanded_by_mode", payload)
        except Exception as e:
            print(f"_v2_persist_matrix_expanded set_user_pref warning: {e}")

    def _v2_toggle_matrix_disabled(self) -> None:
        """切换当前视角的矩阵启用 / 禁用状态。"""
        if self._v2_view_mode is None:
            return
        try:
            from costflow.views.grid_columns import is_matrix_supported

            if not is_matrix_supported(self._v2_view_mode):
                return
        except Exception:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_disabled_by_mode", None) or {}
        store[key] = not bool(store.get(key, False))
        self._v2_matrix_disabled_by_mode = store
        try:
            self._v2_persist_matrix_disabled()
        except Exception as e:
            print(f"persist matrix_disabled warning: {e}")
        self._v2_refresh_grid()

    def _v2_matrix_expand_all(self) -> None:
        """把当前视角的矩阵所有项目都加入"已展开"集合。"""
        if self._v2_view_mode is None:
            return
        # 这里临时清掉 disabled 标记的影响：用 raw canonical 列表，不需要矩阵真激活
        try:
            from costflow.views.grid_columns import is_matrix_supported

            if not is_matrix_supported(self._v2_view_mode):
                return
        except Exception:
            return
        if self._v2_project_filter is None:
            return
        try:
            state = self._v2_project_filter.state()
        except Exception:
            return
        raw_names = [
            str(n or "").strip()
            for n in (getattr(state, "selected_names", set()) or set())
            if str(n or "").strip()
        ]
        if not raw_names:
            return
        canon = self._v2_matrix_canonical_projects(raw_names)
        if not canon:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_expanded_by_mode", None) or {}
        store[key] = set(canon)
        self._v2_matrix_expanded_by_mode = store
        try:
            self._v2_persist_matrix_expanded()
        except Exception as e:
            print(f"persist matrix_expanded warning: {e}")
        self._v2_refresh_grid()

    def _v2_matrix_collapse_all(self) -> None:
        if self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_expanded_by_mode", None) or {}
        store[key] = set()
        self._v2_matrix_expanded_by_mode = store
        try:
            self._v2_persist_matrix_expanded()
        except Exception as e:
            print(f"persist matrix_expanded warning: {e}")
        self._v2_refresh_grid()

    def _v2_matrix_detail_keys_for_mode(self, mode=None) -> list:
        """返回当前视角下矩阵展开态使用的明细列 key 列表。"""
        try:
            from costflow.views.grid_columns import MATRIX_DETAIL_KEYS
        except Exception:
            return []
        mode = mode or self._v2_view_mode
        if mode is None:
            return []
        key = getattr(mode, "value", str(mode))
        custom = (getattr(self, "_v2_matrix_detail_keys_by_mode", {}) or {}).get(key)
        if custom is None:
            return list(MATRIX_DETAIL_KEYS.get(mode, []))
        # 空列表 = 用户明确选择"无明细"
        return list(custom)

    def _v2_open_matrix_detail_dialog(self) -> None:
        """打开矩阵展开态明细列设置对话框。"""
        if self._v2_view_mode is None:
            QMessageBox.information(self, "矩阵设置", "请先选择数据视角。")
            return
        try:
            from costflow.views.grid_columns import (
                COLUMN_BY_KEY,
                MATRIX_DETAIL_AVAILABLE,
                MATRIX_DETAIL_KEYS,
                is_matrix_supported,
            )
        except Exception as e:
            QMessageBox.warning(self, "矩阵设置", f"无法加载矩阵列定义：{e}")
            return
        if not is_matrix_supported(self._v2_view_mode):
            QMessageBox.information(self, "矩阵设置", "当前视角不支持矩阵展示。")
            return
        available = MATRIX_DETAIL_AVAILABLE.get(self._v2_view_mode, [])
        if not available:
            QMessageBox.information(self, "矩阵设置", "当前视角暂无可配置的明细列。")
            return
        current = set(self._v2_matrix_detail_keys_for_mode())
        dlg = QDialog(self)
        dlg.setWindowTitle("矩阵展开态明细列设置")
        dlg.resize(520, 480)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            "勾选你希望在点击项目列头『＋』时展开显示的明细列。\n"
            "未勾选的列在折叠态保持隐藏（折叠态固定显示『流程金额』『流程拆分金额』）。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#5f6368;background:#f1f3f4;border-radius:4px;padding:6px;")
        layout.addWidget(hint)
        list_widget = QListWidget(dlg)
        for col_key, label in available:
            src = COLUMN_BY_KEY.get(col_key)
            display = label or (src.label if src else col_key)
            item = QListWidgetItem(f"{display}  [{col_key}]", list_widget)
            item.setData(Qt.ItemDataRole.UserRole, col_key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if col_key in current else Qt.CheckState.Unchecked
            )
        layout.addWidget(list_widget, 1)
        btns = QHBoxLayout()
        btn_default = QPushButton("恢复默认", dlg)
        btn_cancel = QPushButton("取消", dlg)
        btn_ok = QPushButton("确认", dlg)
        btn_ok.setStyleSheet(
            "QPushButton { background:#107c41; color:white; font-weight:bold;"
            " border:1px solid #0e6e3a; border-radius:4px; padding:6px 14px; }"
            "QPushButton:hover { background:#0e6e3a; }"
        )

        def apply_default():
            defaults = set(MATRIX_DETAIL_KEYS.get(self._v2_view_mode, []))
            for i in range(list_widget.count()):
                it = list_widget.item(i)
                it.setCheckState(
                    Qt.CheckState.Checked
                    if it.data(Qt.ItemDataRole.UserRole) in defaults
                    else Qt.CheckState.Unchecked
                )

        btn_default.clicked.connect(apply_default)
        btn_cancel.clicked.connect(dlg.reject)
        btn_ok.clicked.connect(dlg.accept)
        btns.addWidget(btn_default)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        layout.addLayout(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = []
        for i in range(list_widget.count()):
            it = list_widget.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                chosen.append(it.data(Qt.ItemDataRole.UserRole))
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        store = getattr(self, "_v2_matrix_detail_keys_by_mode", None) or {}
        store[key] = chosen
        self._v2_matrix_detail_keys_by_mode = store
        try:
            self._v2_persist_matrix_detail_keys()
        except Exception as e:
            print(f"persist matrix_detail_keys warning: {e}")
        self._v2_refresh_grid()

    def _v2_matrix_anchor_count(self, mode=None) -> int:
        try:
            from costflow.views.grid_columns import MATRIX_ANCHOR_KEYS
        except Exception:
            return 0
        mode = mode or self._v2_view_mode
        return len(MATRIX_ANCHOR_KEYS.get(mode, []))

    def _v2_update_matrix_ui(self, *, matrix_active: bool, matrix_projects=None) -> None:
        """矩阵功能已移除——工具栏不再有矩阵 widget，故此处为 no-op。"""
        return

    def _v2_update_matrix_ui_legacy(self, *, matrix_active: bool, matrix_projects=None) -> None:
        matrix_projects = matrix_projects or []
        try:
            from costflow.views.grid_columns import is_matrix_supported
        except Exception:
            is_matrix_supported = lambda _m: False  # noqa: E731
        mode = self._v2_view_mode
        mode_key = getattr(mode, "value", str(mode)) if mode else ""
        supported = bool(mode and is_matrix_supported(mode))
        disabled = bool(
            (getattr(self, "_v2_matrix_disabled_by_mode", {}) or {}).get(mode_key, False)
        )
        # 判断"如果不禁用是否本来就能进入矩阵"——根据当前已选 canonical 项目数推断
        eligible_count = 0
        try:
            if supported and self._v2_project_filter is not None:
                state = self._v2_project_filter.state()
                raw = [n for n in (state.selected_names or set()) if str(n or "").strip()]
                eligible_count = len(self._v2_matrix_canonical_projects(raw))
        except Exception:
            eligible_count = 0

        btn = getattr(self, "_v2_matrix_btn", None)
        if btn is not None:
            btn.setVisible(supported)
        toggle_action = getattr(self, "_v2_matrix_toggle_action", None)
        if toggle_action is not None:
            toggle_action.setEnabled(supported and eligible_count >= 2)
            toggle_action.blockSignals(True)
            toggle_action.setChecked(disabled)
            toggle_action.blockSignals(False)
            toggle_action.setText("重新启用横向矩阵模式" if disabled else "退出横向矩阵模式")

        label = getattr(self, "_v2_matrix_status", None)
        if label is None:
            return
        if not supported:
            label.setText("矩阵：当前视角不支持")
            label.setStyleSheet("color:#9e9e9e;")
            label.setToolTip("仅供应商 / 指标 / 合约 / 科目视角支持多项目矩阵展示。")
            return
        if matrix_active:
            label.setText(f"矩阵：{len(matrix_projects)} 个项目并列")
            label.setStyleSheet("color:#107c41;font-weight:bold;")
            label.setToolTip(
                "已激活多项目矩阵："
                + "、".join(matrix_projects[:6])
                + ("…" if len(matrix_projects) > 6 else "")
            )
            return
        if disabled and eligible_count >= 2:
            label.setText("矩阵：已手动关闭")
            label.setStyleSheet("color:#e8710a;font-weight:bold;")
            label.setToolTip(
                f"满足条件 ({eligible_count} 个 canonical 项目),但你已手动退出矩阵；"
                "通过『矩阵 ▾』菜单可重新启用。"
            )
            return
        if eligible_count >= 2:
            label.setText(f"矩阵：未启用 (待激活,{eligible_count} 个项目)")
            label.setStyleSheet("color:#5f6368;")
            label.setToolTip("满足条件但因钻取或汇总场景暂未进入矩阵。")
            return
        label.setText("矩阵：未启用 (需 ≥2 项目)")
        label.setStyleSheet("color:#5f6368;")
        label.setToolTip(
            "矩阵在 ProjectFilter 确认 ≥2 个 canonical 项目时自动激活。"
            '("2 lowery" 与 "2 lowery dr" 视为同一个项目)'
        )

    def _v2_restore_matrix_expanded(self) -> None:
        if getattr(self, "_costflow_cache", None) is None:
            return
        try:
            payload = self._costflow_cache.get_user_pref("matrix_expanded_by_mode") or {}
            self._v2_matrix_expanded_by_mode = {str(k): set(v or []) for k, v in payload.items()}
        except Exception as e:
            print(f"_v2_restore_matrix_expanded warning: {e}")
        try:
            disabled = self._costflow_cache.get_user_pref("matrix_disabled_by_mode") or {}
            self._v2_matrix_disabled_by_mode = {str(k): bool(v) for k, v in disabled.items()}
        except Exception as e:
            print(f"restore matrix_disabled_by_mode warning: {e}")
        try:
            details = self._costflow_cache.get_user_pref("matrix_detail_keys_by_mode") or {}
            self._v2_matrix_detail_keys_by_mode = {
                str(k): list(v or []) for k, v in details.items()
            }
        except Exception as e:
            print(f"restore matrix_detail_keys_by_mode warning: {e}")

    def _v2_persist_matrix_disabled(self) -> None:
        if getattr(self, "_costflow_cache", None) is None:
            return
        try:
            payload = {
                k: bool(v)
                for k, v in (getattr(self, "_v2_matrix_disabled_by_mode", {}) or {}).items()
            }
            self._costflow_cache.set_user_pref("matrix_disabled_by_mode", payload)
        except Exception as e:
            print(f"_v2_persist_matrix_disabled warning: {e}")

    def _v2_persist_matrix_detail_keys(self) -> None:
        if getattr(self, "_costflow_cache", None) is None:
            return
        try:
            payload = {
                k: list(v or [])
                for k, v in (getattr(self, "_v2_matrix_detail_keys_by_mode", {}) or {}).items()
            }
            self._costflow_cache.set_user_pref("matrix_detail_keys_by_mode", payload)
        except Exception as e:
            print(f"_v2_persist_matrix_detail_keys warning: {e}")

    def _v2_persist_collapsed_groups(self) -> None:
        try:
            if self._costflow_cache is None:
                return
            payload = {
                k: sorted(list(v or set()))
                for k, v in (getattr(self, "_v2_collapsed_groups_by_mode", {}) or {}).items()
            }
            self._costflow_cache.set_user_pref("collapsed_groups_by_mode", payload)
        except Exception as e:
            print(f"_v2_persist_collapsed_groups warning: {e}")

    def _v2_freeze_at_current(self):
        if self._v2_dyn_grid is None:
            return
        n = self._v2_dyn_grid.freeze_at_current()
        self._v2_remember_frozen_count_for_mode()
        self._v2_persist_frozen_counts()
        self._v2_update_freeze_status(n)

    def _v2_unfreeze(self):
        if self._v2_dyn_grid is None:
            return
        self._v2_dyn_grid.set_frozen_count(0)
        self._v2_remember_frozen_count_for_mode()
        self._v2_persist_frozen_counts()
        self._v2_update_freeze_status(0)

    def _v2_update_freeze_status(self, n: int):
        if not hasattr(self, "_v2_freeze_status") or self._v2_freeze_status is None:
            return
        if n <= 0:
            self._v2_freeze_status.setText("当前未冻结")
            self._v2_freeze_status.setStyleSheet("color: #5f6368;")
        else:
            self._v2_freeze_status.setText(f"已冻结左侧 {n} 列")
            self._v2_freeze_status.setStyleSheet("color: #1a73e8; font-weight: bold;")

    def _v2_apply_frozen_count_for_mode(self) -> None:
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        n = int((getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(key, 0) or 0)
        self._v2_dyn_grid.set_frozen_count(n)
        self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())

    def _v2_remember_frozen_count_for_mode(self) -> None:
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        self._v2_frozen_count_by_mode[key] = int(self._v2_dyn_grid.frozen_count())

    def _v2_persist_frozen_counts(self) -> None:
        try:
            if self._costflow_cache is not None:
                self._v2_remember_frozen_count_for_mode()
                self._costflow_cache.set_user_pref(
                    "frozen_columns_by_mode",
                    {k: int(v or 0) for k, v in (self._v2_frozen_count_by_mode or {}).items()},
                )
        except Exception as e:
            print(f"_v2_persist_frozen_counts warning: {e}")

    def _v2_remember_header_state_for_mode(self) -> None:
        if self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        self._v2_header_filters_by_mode[key] = dict(
            getattr(self, "_v2_grid_header_filters", {}) or {}
        )
        self._v2_header_sorts_by_mode[key] = dict(getattr(self, "_v2_grid_header_sorts", {}) or {})

    def _v2_load_header_state_for_mode(self, mode) -> None:
        key = getattr(mode, "value", str(mode))
        self._v2_grid_header_filters = dict(
            (getattr(self, "_v2_header_filters_by_mode", {}) or {}).get(key, {}) or {}
        )
        self._v2_grid_header_sorts = dict(
            (getattr(self, "_v2_header_sorts_by_mode", {}) or {}).get(key, {}) or {}
        )

    def _v2_open_column_dialog(self):
        """Open the column-show/hide dialog (Batch B4)."""
        if self._v2_dyn_grid is None:
            return
        try:
            from costflow.views.column_dialog import ColumnVisibilityDialog
            from costflow.views.grid_columns import GROUP_BY_ID, visible_columns

            visible = visible_columns(self._v2_view_mode)
            dlg = ColumnVisibilityDialog(
                visible, GROUP_BY_ID, hidden_keys=set(self._v2_hidden_keys), parent=self
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self._v2_hidden_keys = set(dlg.hidden_keys())
                self._v2_refresh_grid()
                self._v2_persist_hidden_keys()
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"_v2_open_column_dialog error: {e}")

    def _v2_apply_cost_summary_ui_permissions(self, rows) -> None:
        """Disable cost-summary edits in the PyQt grid when permissions deny them."""
        if self._costflow_db is None:
            return
        try:
            from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService

            service = PermissionService(self._costflow_db)
            editable_keys = {
                "summary_project_type",
                "summary_cost_owner",
                "summary_latest_progress",
                "summary_area_type",
                "summary_pending_cost",
                "summary_pending_cost_note",
            }
            for row in rows:
                project_id = str(row.raw_cells.get("project_id") or row.raw_cells.get("summary_project_id") or "")
                if not project_id:
                    row.editable_override.difference_update(editable_keys)
                    row.editable_override.difference_update(
                        key for key in list(row.editable_override) if key.startswith("custom_")
                    )
                    continue
                decision = service.check(
                    "local",
                    ACTION_EDIT_BUSINESS,
                    scope={"project_id": project_id},
                )
                if decision.allowed:
                    continue
                row.editable_override.difference_update(editable_keys)
                row.editable_override.difference_update(
                    key for key in list(row.editable_override) if key.startswith("custom_")
                )
                row.tooltips["summary_project_name"] = f"当前用户无编辑权限：{decision.reason}"
        except Exception as e:
            print(f"_v2_apply_cost_summary_ui_permissions warning: {e}")

    def _v2_apply_project_info_ui_permissions(self, rows) -> None:
        """Disable project-info edits in the PyQt grid when permissions deny them."""
        if self._costflow_db is None:
            return
        try:
            from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService

            service = PermissionService(self._costflow_db)
            editable_keys = {
                "project_info_project_type",
                "project_info_cost_owner",
                "project_info_latest_progress",
                "project_info_area_type",
                "project_info_house_type",
                "project_info_floor_count",
                "project_info_main_living_area",
                "project_info_main_floor_1_area",
                "project_info_main_floor_2_area",
                "project_info_main_garage_area",
                "project_info_main_porch_area",
                "project_info_main_balcony_deck_area",
                "project_info_main_exterior_wall_area",
                "project_info_main_roof_area",
                "project_info_adu_living_area",
                "project_info_adu_garage_area",
                "project_info_adu_porch_area",
                "project_info_adu_balcony_deck_area",
            }
            for row in rows:
                project_id = str(row.raw_cells.get("project_id") or "")
                if not project_id:
                    row.editable_override.difference_update(editable_keys)
                    row.editable_override.difference_update(
                        key for key in list(row.editable_override) if key.startswith("custom_")
                    )
                    continue
                decision = service.check(
                    "local",
                    ACTION_EDIT_BUSINESS,
                    scope={"project_id": project_id},
                )
                if decision.allowed:
                    continue
                row.editable_override.difference_update(editable_keys)
                row.editable_override.difference_update(
                    key for key in list(row.editable_override) if key.startswith("custom_")
                )
                row.tooltips["project_info_project_name"] = f"当前用户无编辑权限：{decision.reason}"
        except Exception as e:
            print(f"_v2_apply_project_info_ui_permissions warning: {e}")

    def _v2_default_hidden_keys_for_mode(self, mode) -> set:
        try:
            from costflow.views.grid_columns import ViewMode

            if mode == ViewMode.COST_CODE:
                return {
                    "adjustment_log",
                    "contract_planned_no",
                    "contract_planned_name",
                    "contract_planned",
                    "incurred_dynamic_cost",
                    "contract_name",
                    "contract_total",
                    "contract_amount",
                    "contract_split_subject",
                    "contract_split_amount",
                    "contract_kind",
                    "contract_standalone",
                }
            if mode == ViewMode.CONTRACT:
                return {"adjustment_log", "contract_total"}
            if mode == ViewMode.METRICS:
                if getattr(self, "_v2_metric_mode", "unit_price") == "area":
                    return {
                        "adjustment_log",
                        "metric_qty",
                        "metric_unit",
                        "budget_unit_metric",
                        "dynamic_unit_metric",
                    }
                return {
                    "adjustment_log",
                    "metric_area_type",
                    "metric_area",
                    "budget_area_metric",
                    "dynamic_area_metric",
                }
            return {"adjustment_log"}
        except Exception:
            return {"adjustment_log"}

    def _v2_hidden_keys_for_mode(self, mode) -> set:
        key = getattr(mode, "value", str(mode))
        store = getattr(self, "_v2_hidden_keys_by_mode", {}) or {}
        if key in store:
            hidden = set(store.get(key) or [])
            try:
                from costflow.views.grid_columns import ViewMode

                if mode == ViewMode.METRICS:
                    hidden.difference_update(
                        {
                            "metric_qty",
                            "metric_unit",
                            "budget_unit_metric",
                            "dynamic_unit_metric",
                            "metric_area_type",
                            "metric_area",
                            "budget_area_metric",
                            "dynamic_area_metric",
                        }
                    )
                    hidden.update(self._v2_default_hidden_keys_for_mode(mode))
                elif mode == ViewMode.COST_CODE:
                    hidden.update(self._v2_default_hidden_keys_for_mode(mode))
            except Exception:
                pass
            return hidden
        hidden = self._v2_default_hidden_keys_for_mode(mode)
        try:
            from costflow.services.project_views import (
                VIEW_COST_SUMMARY,
                VIEW_PROJECT_INFO,
                ColumnPreferenceService,
            )
            from costflow.views.grid_columns import ViewMode

            if mode == ViewMode.COST_SUMMARY and self._costflow_db is not None:
                hidden.update(
                    ColumnPreferenceService(self._costflow_db).hidden_columns(
                        "local", VIEW_COST_SUMMARY
                    )
                )
            if mode == ViewMode.PROJECT_INFO and self._costflow_db is not None:
                hidden.update(
                    ColumnPreferenceService(self._costflow_db).hidden_columns(
                        "local", VIEW_PROJECT_INFO
                    )
                )
        except Exception as e:
            print(f"_v2_hidden_keys_for_mode service preference warning: {e}")
        return hidden

    def _v2_remember_hidden_keys_for_mode(self) -> None:
        if self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        self._v2_hidden_keys_by_mode[key] = set(self._v2_hidden_keys or set())

    def _v2_persist_hidden_keys(self):
        """Persist v2 hidden-column set to the costflow cache JSON."""
        try:
            if self._costflow_cache is not None:
                self._v2_remember_hidden_keys_for_mode()
                payload = {
                    key: sorted(values)
                    for key, values in (self._v2_hidden_keys_by_mode or {}).items()
                }
                self._costflow_cache.set_user_pref("hidden_columns_by_mode", payload)
        except Exception as e:
            print(f"persist hidden_columns failed: {e}")
        try:
            from costflow.services.project_views import (
                VIEW_COST_SUMMARY,
                VIEW_PROJECT_INFO,
                ColumnPreferenceService,
            )
            from costflow.views.grid_columns import ViewMode

            if self._v2_view_mode == ViewMode.COST_SUMMARY and self._costflow_db is not None:
                ColumnPreferenceService(self._costflow_db).set_hidden_columns(
                    "local",
                    VIEW_COST_SUMMARY,
                    self._v2_hidden_keys or set(),
                )
            if self._v2_view_mode == ViewMode.PROJECT_INFO and self._costflow_db is not None:
                ColumnPreferenceService(self._costflow_db).set_hidden_columns(
                    "local",
                    VIEW_PROJECT_INFO,
                    self._v2_hidden_keys or set(),
                )
        except Exception as e:
            print(f"persist cost summary column preferences failed: {e}")

    def _v2_adjust_project_mapping(self, row_id: str) -> None:
        row = self._v2_grid_row_by_id(row_id)
        if row is None:
            return
        if str(row.row_id or "").startswith("summary-") and hasattr(self, "_v2_open_mapping_editor"):
            self._v2_open_mapping_editor(row_id)
            return
        raw_tokens = list(row.raw_cells.get("raw_tokens") or [])
        raw_token = raw_tokens[0] if raw_tokens else row.cells.get("summary_project_name", "")
        options = []
        if self._costflow_projects is not None:
            options = [p.display for p in self._costflow_projects.parent_projects()]
        if not options:
            QMessageBox.information(self, "项目映射", "Project 表暂无可选项目。")
            return
        choice, ok = QInputDialog.getItem(
            self,
            "调整项目映射",
            f"将原始项目名「{raw_token}」映射到：",
            options,
            0,
            False,
        )
        if not ok or not choice:
            return
        project_id = choice.split()[0].strip()
        if not project_id:
            return
        if hasattr(self, "_v2_cost_summary_mapping_allowed") and not self._v2_cost_summary_mapping_allowed(project_id):
            return
        self._v2_save_project_alias(raw_token, project_id)
        self._v2_refresh_grid()
