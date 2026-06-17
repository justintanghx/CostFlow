"""导航控制器（大改造 Part1 Phase3 起）。

承载「范围(scope) + 视角(view_mode)」导航状态机，把左侧 PrimarySidebar（及后续
二级侧边栏 / 窄菜单）的点击，汇入唯一入口 ``_nav_apply``，再驱动既有的视角刷新管线。

* Phase3（本提交）：只实现 **全局**（scope=None）—— 5 个主导航项点击 → 对应全局视角。
* Phase4 起：补 类型/经办人/单项目 范围（复用 ``services.scoped_views`` + 项目筛选钩子）。

设计要点：不重写任何视角计算，只是「选范围 + 选视角」后调用现有
``_v2_on_toolbar_action`` / ``_v2_on_view_mode_changed``。
"""

from __future__ import annotations

# 视角 → (内容页眉标题, 副标题)。premium 卡片式数据区的页眉文案。
_VIEW_HEADER = {
    "cost_summary": ("成本汇总", "跨项目成本大盘"),
    "project_info": ("项目信息", "项目主数据与面积信息"),
    "project_budget": ("项目预算", "各项目预算工作簿"),
    "cost_code": ("科目视角", "按 Cost Code 的动态成本"),
    "contract_ledger": ("合同台账", "合同与变更台账"),
    "flow": ("流程视角", "Lark / Ramp 流程明细"),
    "off_process_cost": ("无流程成本", "未走流程的费用录入"),
    "supplier": ("供应商视角", "按供应商汇总"),
    "fee_category": ("费用类别视角", "人工 / 材料 / 分包 / 其他"),
    "metrics": ("指标分析", "单方 / 单价指标"),
    "payment": ("付款视角", "付款时间线与节奏"),
    "cost_report": ("成本报告", "动态成本报告 / 成本后评估"),
    "worker_roster": ("工人名单", "工人与工时"),
    "cost_code_dict": ("科目释义", "Cost Code 释义字典"),
}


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
        self._nav_refresh_user()
        return sb

    def _nav_refresh_user(self) -> None:
        """把当前登录身份(姓名 + 角色)填进侧边栏底部账号块。"""
        sb = getattr(self, "_v2_sidebar", None)
        if sb is None:
            return
        name, sub = "本机用户", "CostFlow_X"
        sess = getattr(self, "session", None)
        if sess is not None:
            label = getattr(sess, "label", "") or getattr(sess, "username", "") or ""
            if label and label != "local":
                name = str(label)
            roles = getattr(sess, "roles", ()) or ()
            if roles:
                from costflow.services.permissions import ROLE_LABELS_ZH

                sub = " · ".join(ROLE_LABELS_ZH.get(str(r), str(r)) for r in roles)
        try:
            sb.set_user(name, sub)
        except Exception:
            pass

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
        # 更新内容页眉(标题 + 副标题)。
        self._nav_update_header(view_mode)
        # 内容区淡入(轻动效, 切视角/标签有「滑入」观感)。
        self._nav_animate_content()

    def _nav_update_header(self, view_mode: str) -> None:
        """根据当前视角设置卡片式数据区的页眉标题 + 副标题(随范围补充)。"""
        title_lbl = getattr(self, "_v2_content_title", None)
        sub_lbl = getattr(self, "_v2_content_subtitle", None)
        if title_lbl is None:
            return
        title, sub = _VIEW_HEADER.get(view_mode, (view_mode, ""))
        # 有范围时副标题补上范围信息(Phase4 起 scope 非空)。
        scope = getattr(self, "_nav_scope", None)
        if scope is not None:
            try:
                keys = "、".join(scope.keys())
                sub = f"{sub} · 范围：{keys}" if sub else f"范围：{keys}"
            except Exception:
                pass
        try:
            from costflow.services.i18n import t

            title = t(f"view.{view_mode}", title)
        except Exception:
            pass
        title_lbl.setText(title)
        if sub_lbl is not None:
            sub_lbl.setText(sub)

    def _nav_animate_content(self) -> None:
        """视角切换时给中央内容区一个快速淡入 —— 高级感的「切换动画」。

        作用在中央 QStackedWidget 容器上(整体快照淡入), 不直接碰网格 viewport;
        ~190ms 后移除效果, 网格恢复正常渲染。测试/离屏渲染下跳过(取干净末态)。
        """
        import os

        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        stack = getattr(self, "_v2_center_stack", None)
        if stack is None:
            return
        try:
            from PyQt6.QtCore import QEasingCurve, QPropertyAnimation
            from PyQt6.QtWidgets import QGraphicsOpacityEffect

            eff = QGraphicsOpacityEffect(stack)
            stack.setGraphicsEffect(eff)
            a = QPropertyAnimation(eff, b"opacity", stack)
            a.setDuration(190)
            a.setStartValue(0.3)
            a.setEndValue(1.0)
            a.setEasingCurve(QEasingCurve.Type.OutCubic)
            a.finished.connect(lambda: stack.setGraphicsEffect(None))
            a.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
            self._nav_content_anim = a
        except Exception as e:  # noqa: BLE001
            print(f"_nav_animate_content warning: {e}")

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
