"""导航控制器（大改造 Part1 Phase3 起）。

承载「范围(scope) + 视角(view_mode)」导航状态机，把左侧 PrimarySidebar（及后续
二级侧边栏 / 窄菜单）的点击，汇入唯一入口 ``_nav_apply``，再驱动既有的视角刷新管线。

* Phase3（本提交）：只实现 **全局**（scope=None）—— 5 个主导航项点击 → 对应全局视角。
* Phase4 起：补 类型/经办人/单项目 范围（复用 ``services.scoped_views`` + 项目筛选钩子）。

设计要点：不重写任何视角计算，只是「选范围 + 选视角」后调用现有
``_v2_on_toolbar_action`` / ``_v2_on_view_mode_changed``。
"""

from __future__ import annotations


class NavigationMixin:
    """左侧导航 + 范围状态机（Phase3：全局）。"""

    def _nav_build_sidebar(self):
        """构建左侧主侧边栏并接线；返回 widget 供 initUI 放进布局。"""
        from costflow.views.shell.primary_sidebar import PrimarySidebar

        self._nav_scope = None  # None=全局；Phase4 起可为 services.scoped_views.Scope
        sb = PrimarySidebar(self, dark=True, collapsed=True)
        sb.primaryActivated.connect(self._nav_on_primary)
        sb.dynamicBranchRequested.connect(self._nav_on_dynamic_branch)
        sb.collapsedChanged.connect(self._nav_on_sidebar_collapsed)
        self._v2_sidebar = sb
        return sb

    # ---- 侧边栏信号 -------------------------------------------------------
    def _nav_on_primary(self, view_mode: str) -> None:
        """5 个直达项（成本汇总/项目信息/项目预算/指标分析/科目释义）→ 全局视角。"""
        self._nav_apply(None, view_mode)

    def _nav_on_dynamic_branch(self, scope_type: str) -> None:
        """动态成本 → 项目类型 / 成本经办人。Phase4 接二级侧边栏 + 窄菜单。"""
        # Phase3 占位：先不弹二级侧栏；给用户一个温和提示，避免“点了没反应”。
        try:
            from PyQt6.QtWidgets import QMessageBox

            label = "项目类型" if scope_type == "project_type" else "成本经办人"
            QMessageBox.information(
                self,
                "动态成本",
                f"「{label}」级联导航将在下一步接入（二级侧边栏 + 视角窄菜单）。",
            )
        except Exception as e:  # noqa: BLE001
            print(f"_nav_on_dynamic_branch stub warning: {e}")

    def _nav_on_sidebar_collapsed(self, collapsed: bool) -> None:
        """侧边栏收/展导致数据区宽度变化 → 让 Grid 冻结列几何重新核对（防错位）。"""
        self._nav_nudge_grid_reconcile()

    # ---- 唯一入口 --------------------------------------------------------
    def _nav_apply(self, scope, view_mode: str) -> None:
        """选范围 + 选视角 → 驱动既有刷新。Phase3 只处理全局（scope=None）。"""
        self._nav_scope = scope
        # 全局：清掉范围过滤（Phase4 在此按 scope 设项目筛选）。
        if scope is None:
            self._nav_clear_scope_filter()
        # 走既有视角切换路径（action_id 与现有按钮完全一致）。
        try:
            self._v2_on_toolbar_action(f"view.{view_mode}", {})
        except Exception as e:  # noqa: BLE001
            print(f"_nav_apply view switch warning: {e}")
        # 同步侧边栏高亮。
        sb = getattr(self, "_v2_sidebar", None)
        if sb is not None:
            try:
                sb.set_active(view_mode)
            except Exception:
                pass

    def _nav_clear_scope_filter(self) -> None:
        """全局：清空项目范围过滤（Phase3 无范围，留作 Phase4 扩展点）。"""
        # Phase4：scope!=None 时这里改成 set_confirmed_names(scope 解析出的项目名)。
        return

    def _nav_nudge_grid_reconcile(self) -> None:
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is not None and hasattr(grid, "_schedule_frozen_reconcile"):
            try:
                grid._schedule_frozen_reconcile()
            except Exception as e:  # noqa: BLE001
                print(f"_nav_nudge_grid_reconcile warning: {e}")

    def _v2_toggle_legacy_panels(self) -> None:
        """开关旧功能面板(项目+数据源 / 组合筛选 / 批量下载)。

        Phase3b: 旧 Ribbon 默认隐藏让数据区只剩一条细工具条; 用户经「工具」菜单点此按需召出
        (再点收起)。组合筛选 / 批量下载等功能由此暂存可达, 后续阶段再各归其位。
        """
        c = getattr(self, "controls_container", None)
        if c is not None:
            c.setVisible(not c.isVisible())
