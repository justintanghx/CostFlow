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
    "cost_summary": ("成本汇总", "所有项目成本汇总"),
    "cost_summary_detail": ("成本汇总明细", "项目一级科目成本比较"),
    "project_info": ("项目信息", "项目资料和面积信息"),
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
    "cost_code_dict": ("科目释义", "Cost Code 释义字典"),
}


def _verified_project_owner_catalog(rows, snapshot):
    """Read only identity metadata from a verified complete organization catalog."""
    import re

    total = int(getattr(snapshot, "total_count", len(rows)) or 0)
    if total != len(rows):
        raise ValueError("project owner catalog is incomplete")
    metadata = (getattr(snapshot, "presentation", {}) or {}).get("metadata", {})
    expected = metadata.get("project_ids")
    if not isinstance(expected, list) or len(expected) != len(set(expected)):
        raise ValueError("project owner catalog identities are invalid")
    entries, aliases, bindings = {}, {}, set()
    has_metadata = False
    for row in rows:
        values = dict(getattr(row, "raw_cells", {}) or {})
        uid = str(values.get("project_uid") or values.get("project_id") or values.get("entity_id") or "").strip()
        if not uid or uid in entries:
            raise ValueError("project owner catalog identities are invalid")
        entries[uid] = values
        present = "legacy_project_uids" in values or "owner_binding_hash" in values
        has_metadata = has_metadata or present
        if not present:
            continue
        old_ids, binding = values.get("legacy_project_uids"), values.get("owner_binding_hash")
        if (not isinstance(old_ids, list)
                or not isinstance(binding, str) or not re.fullmatch(r"[0-9a-f]{64}", binding)
                or any(not isinstance(old, str) or not old.strip() or old != old.strip() for old in old_ids)):
            raise ValueError("project owner catalog metadata is invalid")
        bindings.add(binding)
        for old in old_ids:
            if old in aliases or old == uid:
                raise ValueError("project owner catalog mapping is invalid")
            aliases[old] = uid
    if set(entries) != set(expected):
        raise ValueError("project owner catalog membership changed")
    if has_metadata and (len(bindings) != 1 or any(
            "legacy_project_uids" not in values or "owner_binding_hash" not in values
            for values in entries.values())):
        raise ValueError("project owner catalog metadata is incomplete")
    if set(aliases) & set(entries):
        raise ValueError("project owner catalog mapping is invalid")
    return aliases, next(iter(bindings), "")


class NavigationMixin:
    """左侧导航 + 范围状态机（Phase3：全局）。"""

    def _nav_build_sidebar(self):
        """构建左侧主侧边栏并接线；返回 widget 供 initUI 放进布局。"""
        from costflow.views.shell.primary_sidebar import PrimarySidebar

        self._nav_scope = None  # None=全局；Phase4 起可为 services.scoped_views.Scope
        self._nav_active_cascade = None  # 体验感#1: 记住当前末端级联(展开侧边栏直接回到窄菜单)
        sb = PrimarySidebar(self, dark=True, collapsed=True)
        sb.primaryActivated.connect(self._nav_on_primary)
        sb.dynamicBranchRequested.connect(self._nav_on_dynamic_branch)
        sb.scopeChosen.connect(self._nav_on_scope_chosen)
        sb.collapsedChanged.connect(self._nav_on_sidebar_collapsed)
        sb.widthChanged.connect(self._nav_position_overlays)  # bug#3: 浮层紧贴右边跟随(无空档)
        self._v2_sidebar = sb
        self._nav_refresh_user()
        return sb

    def _nav_refresh_user(self) -> None:
        """把当前登录身份(姓名 + 角色)填进侧边栏底部账号块。"""
        from costflow.services.i18n import t

        sb = getattr(self, "_v2_sidebar", None)
        if sb is None:
            return
        name, sub = t("nav.user.local"), "CostFlow_X"
        sess = getattr(self, "session", None)
        if sess is not None:
            label = getattr(sess, "label", "") or getattr(sess, "username", "") or ""
            if label and label != "local":
                name = str(label)
            roles = getattr(sess, "roles", ()) or ()
            if roles:
                sub = " · ".join(
                    t(f"dlg.user_mgmt.role.{str(role)}", str(role)) for role in roles
                )
        sb.set_user(name, sub)
        from PyQt6.QtGui import QIcon

        from costflow.views.shell.user_avatar import UserAvatar

        def publish(pixmap):
            sb.set_avatar(pixmap)
            button = getattr(self, "_v2_account_btn", None)
            if button is not None:
                button.setIcon(QIcon(pixmap))

        loader = getattr(self, "_nav_user_avatar", None)
        if loader is None:
            loader = self._nav_user_avatar = UserAvatar(self, publish)
        loader.set_user(str(getattr(sess, "user_id", "") or ""),
                        str(getattr(sess, "avatar_url", "") or ""))
        button = getattr(self, "_v2_account_btn", None)
        if button is not None:
            button.setText(name)
            button.setToolTip(name + " / " + sub)
            button.setAccessibleName(name)

    # ---- 侧边栏信号 -------------------------------------------------------
    def _nav_on_primary(self, view_mode: str) -> None:
        """5 个直达项（成本汇总/项目信息/项目预算/指标分析/科目释义）→ 全局视角。"""
        self._nav_apply(None, view_mode)

    def _nav_on_dynamic_branch(self, scope_type: str) -> None:
        """动态成本 → 项目类型 / 成本经办人: 从项目信息数据去重填充动态范围列表(SFH.../汤怀鑫...)。"""
        sb = getattr(self, "_v2_sidebar", None)
        db = getattr(self, "_costflow_db", None)
        if sb is None or db is None:
            return
        if self._nav_cloud_authority_active():
            if self._nav_populate_cloud_scope_items(scope_type):
                return
            self._nav_pending_dynamic_branch = str(scope_type or "")
            if str(
                getattr(self, "_nav_cloud_project_catalog_revision", "") or ""
            ).strip():
                # A revision-bound empty directory is a completed empty result;
                # repeatedly clicking the local picker must not redownload it.
                self._nav_complete_pending_dynamic_branch()
                return
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                from costflow.services.i18n import t

                hint.setText(t("status.cloud.loading_scope_catalog"))
                hint.setStyleSheet("color: #b06000; font-weight: bold;")
            # Navigation is a picker concern.  Load the complete organization
            # directory independently so the current project/view and its
            # verified rows remain visible while that read is in flight.
            request_catalog = getattr(
                self,
                "_v2_request_navigation_project_catalog",
                None,
            )
            if callable(request_catalog) and request_catalog():
                return
            self._nav_complete_pending_dynamic_branch()
            return
        try:
            from costflow.services.permissions import (
                distinct_cost_owners,
                distinct_project_types,
            )

            keys = (
                distinct_project_types(db)
                if scope_type == "project_type"
                else distinct_cost_owners(db)
            )
            sb.set_scope_items(scope_type, [(k, k) for k in keys])
        except Exception as e:  # noqa: BLE001
            print(f"_nav_on_dynamic_branch warning: {e}")

    def _nav_cloud_authority_active(self) -> bool:
        active = getattr(self, "_v2_cloud_authority_active", None)
        return bool(callable(active) and active())

    def _nav_accept_cloud_catalog(self, rows, snapshot) -> None:
        """Persist project dimensions from one complete Project Info revision."""
        scope = getattr(snapshot, "scope", None)
        if (
            str(getattr(scope, "view_key", "") or "") != "project_info"
            or str(getattr(scope, "project_id", "") or "") != "__org__"
            or tuple(getattr(scope, "project_ids", ()) or ())
        ):
            return
        snapshot_state = str(getattr(snapshot, "state", "ready") or "ready")
        total_count = int(getattr(snapshot, "total_count", len(rows)) or 0)
        if snapshot_state not in {"ready", "verified_empty"}:
            return
        if snapshot_state == "verified_empty" and total_count != 0:
            return
        aliases, owner_binding = _verified_project_owner_catalog(rows, snapshot)
        catalog: dict[str, dict[str, str]] = {}
        for row in rows:
            values = dict(getattr(row, "raw_cells", {}) or {})
            project_id = str(
                values.get("project_uid")
                or values.get("project_id")
                or values.get("entity_id")
                or ""
            ).strip()
            if not project_id:
                continue
            catalog[project_id] = {
                "project_id": project_id,
                "project_number": str(values.get("project_info_project_id") or "").strip(),
                "house_type": str(values.get("project_info_house_type") or ""),
                "floor_count": values.get("project_info_floor_count"),
                "building_area": values.get("project_info_building_area"),
                # Project numbers/IDs are storage handles only.  A missing
                # authoritative name must stay missing so the UI can fail
                # visibly instead of silently presenting the number as the
                # business identity.
                "project_name": str(
                    values.get("project_info_project_name") or ""
                ).strip(),
                "project_type": str(
                    values.get("project_info_project_type") or ""
                ).strip(),
                "cost_owner": str(
                    values.get("project_info_cost_owner") or ""
                ).strip(),
            }
        self._v2_cloud_project_owner_aliases = aliases
        self._v2_cloud_project_owner_binding = owner_binding
        self._v2_cloud_project_owner_context = (
            self.__dict__.get("_v2_cloud_account_id"),
            self.__dict__.get("_v2_cloud_org_id"),
            self.__dict__.get("_v2_cloud_transport_epoch"),
        )
        self._nav_cloud_project_catalog = catalog
        self._nav_cloud_project_catalog_revision = str(
            getattr(snapshot, "revision", "") or ""
        )
        workbook = self.__dict__.get("_v2_budget_workbook")
        refresh_directory = getattr(workbook, "set_project_directory", None)
        if callable(refresh_directory):
            refresh_directory(catalog, self._nav_cloud_project_catalog_revision,
                              context=self._v2_cloud_project_owner_context)
        cascade = self.__dict__.get("_nav_active_cascade")
        if cascade is not None:
            selected = cascade["scope"]
            if (getattr(selected, "scope_type", "") == "project_id"
                    and not set(selected.keys()) <= (set(catalog) | set(aliases))):
                self._nav_active_cascade = None
                self._nav_close_overlays()
                if self.__dict__.get("_v2_cloud_project_id") in set(selected.keys()):
                    self._nav_apply_scoped(selected, cascade["view_mode"], cascade["sub_mode"])

    def _nav_populate_cloud_scope_items(self, scope_type: str) -> bool:
        catalog = dict(getattr(self, "_nav_cloud_project_catalog", {}) or {})
        if not catalog:
            return False
        field = "project_type" if scope_type == "project_type" else "cost_owner"
        values = sorted(
            {
                str(item.get(field) or "").strip()
                for item in catalog.values()
                if str(item.get(field) or "").strip()
            }
        )
        sb = getattr(self, "_v2_sidebar", None)
        if sb is None:
            return False
        sb.set_scope_items(scope_type, [(value, value) for value in values])
        return True

    def _nav_complete_pending_dynamic_branch(self) -> None:
        scope_type = str(
            self.__dict__.pop("_nav_pending_dynamic_branch", "") or ""
        ).strip()
        if not scope_type:
            return
        if self._nav_populate_cloud_scope_items(scope_type):
            return
        # A verified empty Project Info result is a successful empty result, not a
        # catalog outage.  Keep its neutral empty terminal instead of
        # overwriting it with the red "project list unavailable" state.
        if bool(getattr(self, "_v2_cloud_session_loss_applied", False)):
            return
        catalog_revision = str(
            getattr(self, "_nav_cloud_project_catalog_revision", "") or ""
        )
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            from costflow.services.i18n import t

            if catalog_revision:
                hint.setText(t("scope.verified_project_empty.message"))
                hint.setStyleSheet("color: #107c41; font-weight: bold;")
            else:
                hint.setText(t("status.cloud.empty_scope_catalog"))
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")

    def _nav_on_scope_chosen(self, scope_type: str, scope_key: str) -> None:
        """选定具体类型/经办人(SFH / 汤怀鑫) → 弹第二侧边栏(该范围的项目列表)。"""
        self._nav_open_secondary(scope_type, scope_key)

    # ---- 第二侧边栏 + 窄菜单(动态成本级联) -------------------------------
    def _nav_project_names(self) -> dict:
        """{project_id: project_name}(项目名称是唯一索引)。"""
        if self._nav_cloud_authority_active():
            from costflow.services.project_directory import current_project_directory

            return {
                project_id: str(item.get("project_name") or "").strip()
                for project_id, item in (current_project_directory(self) or {}).items()
                if str(item.get("project_name") or "").strip()
            }
        cache = getattr(self, "_nav_pid_names_cache", None)
        if cache is not None:
            return cache
        names: dict[str, str] = {}
        db = getattr(self, "_costflow_db", None)
        if db is not None:
            try:
                from costflow.services.permissions import distinct_projects

                names = {pid: name for pid, name in distinct_projects(db)}
            except Exception as e:  # noqa: BLE001
                print(f"_nav_project_names warning: {e}")
        self._nav_pid_names_cache = names
        return names

    def _nav_resolve_project_ids(self, scope) -> set:
        if self._nav_cloud_authority_active():
            status, project_ids = self._nav_cloud_scope_resolution(scope)
            self._nav_last_scope_resolution_status = status
            return project_ids
        db = getattr(self, "_costflow_db", None)
        if db is None or scope is None:
            self._nav_last_scope_resolution_status = "unavailable"
            return set()
        try:
            from costflow.services.scoped_views import ScopedViewService

            project_ids = ScopedViewService(db).project_ids_for_scope(scope)
            self._nav_last_scope_resolution_status = (
                "resolved" if project_ids else "verified_empty"
            )
            return project_ids
        except Exception as e:  # noqa: BLE001
            from costflow.services.error_guard import record_error_diagnostic
            from costflow.services.i18n import t

            diagnostics_id = record_error_diagnostic(
                e,
                context="navigation._nav_resolve_project_ids",
            )
            self._nav_last_scope_resolution_status = "failed"
            self._nav_last_scope_diagnostics_id = diagnostics_id
            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(
                    t("dlg.scoped.authority.load_failed").format(
                        diagnostics_id=diagnostics_id
                    )
                )
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            return set()

    def _nav_cloud_scope_resolution(self, scope) -> tuple[str, set[str]]:
        """Resolve a cloud scope without conflating empty and unavailable.

        Project IDs remain storage handles; the verified catalog supplies the
        business-name/dimension relationship.  The status lets callers keep a
        successful zero-match result neutral while still failing closed when
        the session or catalog is unavailable.
        """

        if bool(getattr(self, "_v2_cloud_session_loss_applied", False)):
            return "session_invalid", set()
        catalog_revision = str(
            getattr(self, "_nav_cloud_project_catalog_revision", "") or ""
        )
        if not catalog_revision:
            return "catalog_unavailable", set()
        catalog = dict(getattr(self, "_nav_cloud_project_catalog", {}) or {})
        if not catalog:
            return "catalog_verified_empty", set()
        if scope is None:
            return "invalid_scope", set()
        scope_type = str(getattr(scope, "scope_type", "") or "")
        keys = {
            str(value or "").strip()
            for value in scope.keys()
            if str(value or "").strip()
        }
        if not keys or scope_type not in {"project_id", "project_type", "cost_owner"}:
            return "invalid_scope", set()
        if scope_type == "project_id":
            project_ids = keys & set(catalog)
        else:
            field = "project_type" if scope_type == "project_type" else "cost_owner"
            project_ids = {
                project_id
                for project_id, item in catalog.items()
                if str(item.get(field) or "").strip() in keys
            }
        return ("resolved", project_ids) if project_ids else ("scope_zero_match", set())

    def _nav_open_secondary(self, scope_type: str, scope_key: str) -> None:
        from costflow.services.scoped_views import Scope

        scope = Scope(scope_type, scope_key)
        ids = self._nav_resolve_project_ids(scope)
        names = self._nav_project_names()
        projects = sorted(
            ((project_id, names[project_id]) for project_id in ids if names.get(project_id)),
            key=lambda item: item[1].casefold(),
        )
        sec = self._nav_ensure_secondary()
        sec.show_scope(scope_type, scope_key, projects)
        self._nav_branch = (scope_type, scope_key)
        nm = getattr(self, "_v2_narrow_menu", None)
        if nm is not None:
            nm.hide()
        sec.show()
        sec.raise_()
        self._nav_position_overlays()

    def _nav_ensure_secondary(self):
        sec = getattr(self, "_v2_second_sidebar", None)
        if sec is None:
            from costflow.views.shell.secondary_sidebar import SecondarySidebar

            sec = SecondarySidebar(self.centralWidget())
            sec.summarySelected.connect(self._nav_secondary_summary)
            sec.projectSelected.connect(self._nav_secondary_project)
            sec.collapseRequested.connect(self._nav_collapse_secondary)
            self._v2_second_sidebar = sec
            sidebar = getattr(self, "_v2_sidebar", None)
            if sidebar is not None:
                sidebar.add_hover_companion(sec)
        return sec

    def _nav_collapse_secondary(self) -> None:
        """«(第二侧栏): 关掉整条级联(第二+窄菜单)回到第一侧栏, 并忘记末端级联(展开不再恢复)。"""
        self._nav_active_cascade = None
        self._nav_close_overlays()

    def _nav_collapse_narrow(self) -> None:
        """«(窄菜单): 只关窄菜单, 保留第二侧栏(可重选项目/汇总)。"""
        nm = getattr(self, "_v2_narrow_menu", None)
        if nm is not None:
            nm.hide()

    def _nav_secondary_summary(self) -> None:
        from costflow.services.scoped_views import Scope

        st, sk = getattr(self, "_nav_branch", ("project_type", ""))
        self._nav_open_narrow_menu(Scope(st, sk), sk)

    def _nav_secondary_project(self, pid: str) -> None:
        from costflow.services.scoped_views import Scope

        name = str(self._nav_project_names().get(pid) or "").strip()
        if not name:
            from costflow.services.i18n import t

            hint = getattr(self, "lbl_table_hint", None)
            if hint is not None:
                hint.setText(t("status.scope_project_name_unavailable"))
                hint.setStyleSheet("color: #b3261e; font-weight: bold;")
            return
        self._nav_open_narrow_menu(Scope("project_id", pid), name)

    def _nav_open_project_row(self, row_id: str, *, grid=None) -> None:
        from costflow.services.scoped_views import Scope

        values = self._v2_grid_row_values_for_context(row_id, grid=grid)
        project_id = str(values.get("summary_project_id") or values.get("project_id") or "").strip()
        name = str(values.get("summary_project_name") or values.get("project_name") or "").strip()
        if not project_id or not name:
            from costflow.services.i18n import t

            self.lbl_table_hint.setText(t("status.scope_project_name_unavailable"))
            return
        self._nav_pending_scope = Scope("project_id", project_id)
        self._nav_narrow_label = name
        self._nav_narrow_label_template_key = None
        self._nav_narrow_view_chosen("cost_code", "")

    def _nav_open_narrow_menu(self, scope, label: str) -> None:
        nm = self._nav_ensure_narrow()
        label_template_key = (
            None if getattr(scope, "scope_type", "") == "project_id" else "navigation.scope_summary"
        )
        nm.set_scope_label(label, template_key=label_template_key)
        self._nav_pending_scope = scope
        self._nav_narrow_label = label
        self._nav_narrow_label_template_key = label_template_key
        nm.show()
        nm.raise_()
        self._nav_position_overlays()

    def _nav_ensure_narrow(self):
        nm = getattr(self, "_v2_narrow_menu", None)
        if nm is None:
            from costflow.views.shell.narrow_view_menu import NarrowViewMenu

            nm = NarrowViewMenu(self.centralWidget())
            nm.viewChosen.connect(self._nav_narrow_view_chosen)
            nm.collapseRequested.connect(self._nav_collapse_narrow)
            self._v2_narrow_menu = nm
            sidebar = getattr(self, "_v2_sidebar", None)
            if sidebar is not None:
                sidebar.add_hover_companion(nm)
        return nm

    def _nav_narrow_view_chosen(self, view_mode: str, sub_mode: str) -> None:
        scope = getattr(self, "_nav_pending_scope", None)
        self.__dict__.pop("_nav_pending_project_navigation", None)
        cloud_navigation = self._nav_cloud_authority_active() and view_mode != "metrics"
        self.__dict__.pop("_nav_pending_authoritative_cascade", None)
        if cloud_navigation:
            self._nav_active_cascade = None
            status, projects = self._nav_cloud_scope_resolution(scope)
            if status == "catalog_unavailable":
                self._nav_pending_project_navigation = (
                    scope, getattr(self, "_nav_narrow_label", ""), view_mode, sub_mode,
                    (self.__dict__.get("_v2_cloud_transport_epoch"),
                     self.__dict__.get("_v2_cloud_project_id"), self._v2_view_mode))
                self._nav_apply_scoped(scope, view_mode, sub_mode)
                self._v2_request_navigation_project_catalog()
                return
            if not projects:
                self._nav_apply_scoped(scope, view_mode, sub_mode)
                return
            if getattr(scope, "scope_type", "") == "project_id" and len(projects) == 1:
                project_id = next(iter(projects))
                catalog = self._nav_cloud_project_catalog
                item = catalog[project_id]
                scope_type, scope_key = "project_type", str(item.get("project_type") or "")
                self._nav_branch = (scope_type, scope_key)
                sec = self._nav_ensure_secondary()
                sec.show_scope(scope_type, scope_key, sorted(
                    ((pid, entry["project_name"]) for pid, entry in catalog.items()
                     if str(entry.get(scope_type) or "") == scope_key),
                    key=lambda pair: pair[1].casefold()))
                sec.set_active_key(project_id)
        # 体验感#1: 记住当前末端级联状态, 供「再展开第一侧边栏直接回到此窄菜单」快速切同层级视角。
        sec = getattr(self, "_v2_second_sidebar", None)
        cascade = {
            "branch": getattr(self, "_nav_branch", ("project_type", "")),
            "projects": list(getattr(sec, "_projects", []) or []) if sec is not None else [],
            "secondary_key": getattr(sec, "_active", "") if sec is not None else "",
            "narrow_label": getattr(self, "_nav_narrow_label", ""),
            "narrow_label_template_key": getattr(
                self, "_nav_narrow_label_template_key", None
            ),
            "scope": scope,
            "view_mode": view_mode,
            "sub_mode": sub_mode,
        }
        if cloud_navigation:
            self._nav_pending_authoritative_cascade = (
                self.__dict__.get("_v2_cloud_transport_epoch"), tuple(sorted(projects)), view_mode, cascade)
        else:
            self._nav_active_cascade = cascade
        self._nav_apply_scoped(scope, view_mode, sub_mode)
        self._nav_close_overlays()
        # 选了末端视角 → 自动收起第一侧边栏(数据区最大化); 再展开会回到此窄菜单。
        sb = getattr(self, "_v2_primary_sidebar", None)
        if sb is not None and hasattr(sb, "set_collapsed") and not sb.is_collapsed():
            sb.set_collapsed(True)

    def _nav_resume_pending_project_navigation(self) -> None:
        pending = self.__dict__.pop("_nav_pending_project_navigation", None)
        if pending is None:
            return
        scope, label, mode, sub_mode, binding = pending
        if binding != (self.__dict__.get("_v2_cloud_transport_epoch"),
                       self.__dict__.get("_v2_cloud_project_id"), self._v2_view_mode):
            return
        self._nav_pending_scope = scope
        self._nav_narrow_label = label
        self._nav_narrow_view_chosen(mode, sub_mode)

    def _nav_complete_authoritative_navigation(self, snapshot) -> None:
        """Remember a cloud cascade only after its actual target was installed."""
        pending = self.__dict__.pop("_nav_pending_authoritative_cascade", None)
        if pending is None:
            return
        epoch, projects, mode, cascade = pending
        scope = snapshot.scope
        actual = tuple(sorted(scope.project_ids)) if scope.project_id == "__org__" else (scope.project_id,)
        if (epoch != self.__dict__.get("_v2_cloud_transport_epoch")
                or mode != scope.view_key or actual != projects
                or snapshot is not self.__dict__.get("_v2_cloud_snapshot")
                or snapshot.state not in {"ready", "verified_empty"}):
            return
        self._nav_active_cascade = cascade
        branch_type, branch_key = cascade["branch"]
        self._nav_populate_cloud_scope_items(branch_type)
        sidebar = getattr(self, "_v2_sidebar", None)
        if sidebar is not None:
            sidebar.set_active_scope(branch_type, branch_key)

    def _nav_restore_cascade(self) -> None:
        """体验感#1: 展开第一侧边栏时, 直接重开「当前末端」的第二侧栏+窄菜单(高亮当前选择),
        让用户在同一范围下快速切换同层级的其它视角, 不用从头逐级下钻。"""
        c = getattr(self, "_nav_active_cascade", None)
        if not c:
            return
        st, sk = c["branch"]
        sec = self._nav_ensure_secondary()
        sec.show_scope(st, sk, c["projects"])
        if hasattr(sec, "set_active_key"):
            sec.set_active_key(c["secondary_key"])
        self._nav_branch = (st, sk)
        sec.show()
        sec.raise_()
        nm = self._nav_ensure_narrow()
        nm.set_scope_label(
            c["narrow_label"], template_key=c.get("narrow_label_template_key")
        )
        if hasattr(nm, "set_active_view"):
            nm.set_active_view(c["view_mode"], c["sub_mode"])
        self._nav_pending_scope = c["scope"]
        self._nav_narrow_label = c["narrow_label"]
        self._nav_narrow_label_template_key = c.get("narrow_label_template_key")
        nm.show()
        nm.raise_()
        self._nav_position_overlays()

    def _nav_close_overlays(self) -> None:
        for attr in ("_v2_second_sidebar", "_v2_narrow_menu"):
            w = getattr(self, attr, None)
            if w is not None:
                w.hide()

    def _nav_position_overlays(self) -> None:
        central = self.centralWidget()
        sb = getattr(self, "_v2_primary_sidebar", None)
        if central is None or sb is None:
            return
        # 与浮起的第一侧边栏对齐: 同样的顶/高, 之间留 8px 间距 → 一排浮起圆角面板。
        geo = sb.geometry()
        top = geo.top()
        h = sb.height() or central.height()
        x = geo.right() + 8
        sec = getattr(self, "_v2_second_sidebar", None)
        if sec is not None and not sec.isHidden():  # 已 show 即定位(不依赖窗口在屏)
            sec.setGeometry(x, top, sec.width(), h)
            sec.raise_()
            x = sec.geometry().right() + 8
        nm = getattr(self, "_v2_narrow_menu", None)
        if nm is not None and not nm.isHidden():
            nm.setGeometry(x, top, nm.width(), h)
            nm.raise_()

    def resizeEvent(self, event):  # type: ignore[override]
        """窗口尺寸变化时, 让动态成本级联浮层跟随重定位(高度与第一侧边栏一致)。"""
        super().resizeEvent(event)
        try:
            self._nav_position_overlays()
        except Exception:
            pass

    # 主数据视角(项目信息/合同台账/无流程付款): 按 _nav_filter_master_rows + _nav_scope 缩范围,
    # 不依赖按记录的 _v2_filtered_ids(它们的行由 build_*_rows 直接产, 不走 record 过滤)。
    _NAV_MASTER_VIEWS = frozenset({"project_info", "contract_ledger", "off_process_cost"})

    def _nav_apply_scoped(self, scope, view_mode: str, sub_mode: str = "") -> None:
        """按选定范围(scope)展示某视角(动态成本级联)。Phase5: 各视角按其口径真正接范围。

        - 按记录视角(流程/科目/供应商/费用类别/工人/付款): set_confirmed_names + **立即重算
          _v2_filtered_ids**(否则范围只改了筛选状态、根本没作用到视图); 付款视角自动跟随
          (它读 filtered_ids), 无流程成本另按 pid 裁(见 _v2_load_payment_view)。
        - 成本汇总: 走专属展示过滤(按类型/经办人/项目维度)。
        - 主数据(项目信息/合同台账/无流程付款): 走 _nav_filter_master_rows + _nav_scope。
        - 指标分析: 永远请求全组织组合视图；级联范围只保留为标题上下文。
        """
        commit_editor = getattr(getattr(self, "_v2_dyn_grid", None), "commit_active_editor", None)
        if callable(commit_editor):
            commit_editor()
        if self._nav_cloud_authority_active():
            if view_mode == "metrics":
                self._nav_scope = scope
                self._nav_sub_mode = sub_mode
                self._v2_cloud_project_id = "__org__"
                self._v2_cloud_selected_project_ids = ()
                self._v2_on_toolbar_action("view.metrics", {})
                self._nav_update_header(view_mode)
                self._nav_animate_content()
                return
            scope_status, project_ids = self._nav_cloud_scope_resolution(scope)
            if scope is not None and not project_ids:
                from costflow.services.i18n import t
                from costflow.views.grid_columns import ViewMode

                if scope_status == "session_invalid":
                    # Session loss already published the precise sign-in state.
                    # Do not overwrite it with a misleading project-scope error.
                    return
                if scope_status in {"catalog_unavailable", "invalid_scope"}:
                    # Resolve first, commit second. A transient catalog failure
                    # or malformed request must not destroy the valid project
                    # and rows the user is already viewing.
                    hint = getattr(self, "lbl_table_hint", None)
                    if hint is not None:
                        hint.setText(
                            t(
                                "scope.project_catalog_unavailable.message"
                                if scope_status == "catalog_unavailable"
                                else "scope.invalid.message"
                            )
                        )
                        hint.setStyleSheet("color: #b3261e; font-weight: bold;")
                    return
                neutral_empty = scope_status in {
                    "catalog_verified_empty",
                    "scope_zero_match",
                }
                self._nav_scope = scope
                self._nav_sub_mode = sub_mode
                self._v2_cloud_project_id = ""
                self._v2_cloud_selected_project_ids = ()
                retire = getattr(self, "_v2_retire_authoritative_view_request", None)
                if callable(retire):
                    retire()
                message = t(
                    "scope.verified_project_empty.message"
                    if neutral_empty
                    else "status.cloud.empty_scope_catalog"
                )
                publish = getattr(self, "_v2_publish_cloud_empty_state", None)
                if callable(publish):
                    publish(
                        ViewMode(view_mode),
                        message,
                        tone="empty" if neutral_empty else "error",
                    )
                else:
                    hint = getattr(self, "lbl_table_hint", None)
                    if hint is not None:
                        hint.setText(message)
                        hint.setStyleSheet(
                            "color: #107c41; font-weight: bold;"
                            if neutral_empty
                            else "color: #b3261e; font-weight: bold;"
                        )
                return
            self._nav_scope = scope
            self._nav_sub_mode = sub_mode
            self._v2_cloud_project_id = (
                next(iter(project_ids))
                if len(project_ids) == 1
                else "__org__"
            )
            self._v2_cloud_selected_project_ids = tuple(sorted(project_ids))
            self._v2_on_toolbar_action(f"view.{view_mode}", {})
            self._nav_update_header(view_mode)
            self._nav_animate_content()
            return
        self._nav_scope = scope
        self._nav_sub_mode = sub_mode
        pf = getattr(self, "_v2_project_filter", None)
        # 防 set_confirmed_names / apply_filters 触发 _v2_handle_project_filter_change 强切流程。
        self._v2_suppress_project_default_view = True
        try:
            if view_mode == "metrics":
                # 指标分析: 全局。清范围过滤 + filtered_ids=None(全量), 再切视角。
                if pf is not None and hasattr(pf, "clear"):
                    try:
                        pf.clear()
                    except Exception:
                        pass
                self._v2_filtered_ids = None
                self._v2_on_toolbar_action("view.metrics", {})
            elif view_mode == "cost_summary":
                # 成本汇总: 先切视角, 再按范围走专属展示过滤(内部刷新)。
                self._v2_on_toolbar_action("view.cost_summary", {})
                self._nav_apply_summary_scope(scope)
            elif scope is not None and view_mode in self._NAV_MASTER_VIEWS:
                # 主数据: _nav_scope 已设, 切视角时 _nav_filter_master_rows 自动缩行。
                self._v2_on_toolbar_action(f"view.{view_mode}", {})
            elif scope is not None and pf is not None and hasattr(pf, "set_confirmed_names"):
                ids = self._nav_resolve_project_ids(scope)
                names = self._nav_project_names()
                if self._nav_cloud_authority_active():
                    sel = [names[p] for p in ids if names.get(p)]
                else:
                    # The legacy local scope stores the project *name* itself
                    # in Scope.project_id.  Preserve that name-only contract;
                    # this is not a project-number fallback.
                    sel = [names.get(project_name) or project_name for project_name in ids]
                if self._nav_cloud_authority_active() and len(sel) != len(ids):
                    from costflow.services.i18n import t

                    hint = getattr(self, "lbl_table_hint", None)
                    if hint is not None:
                        hint.setText(t("status.scope_project_name_unavailable"))
                        hint.setStyleSheet("color: #b3261e; font-weight: bold;")
                    return
                try:
                    pf.set_confirmed_names(sel, emit=False)
                    # ★关键: set_confirmed_names 只改筛选状态, 必须重算 _v2_filtered_ids,
                    # 范围才真正作用到按记录的视角(Phase4 漏了这步 → 范围形同虚设)。
                    if hasattr(self, "_v2_apply_filters"):
                        self._v2_apply_filters(immediate=True)
                except Exception as e:  # noqa: BLE001
                    print(f"_nav_apply_scoped filter warning: {e}")
                self._v2_on_toolbar_action(f"view.{view_mode}", {})
            else:
                # scope is None 或无项目筛选: 直接切视角。
                self._v2_on_toolbar_action(f"view.{view_mode}", {})
        finally:
            self._v2_suppress_project_default_view = False
        self._nav_update_header(view_mode)
        self._nav_animate_content()

    def _nav_apply_summary_scope(self, scope) -> None:
        """成本汇总按范围展示: scope_type → _v2_apply_summary_display_filter 对应维度。"""
        if scope is None:
            if hasattr(self, "_v2_clear_summary_display_filter"):
                try:
                    self._v2_clear_summary_display_filter()
                except Exception:
                    pass
            return
        st = getattr(scope, "scope_type", "")
        keys = set(scope.keys())
        kwargs: dict = {}
        if st == "project_type":
            kwargs["project_types"] = keys
        elif st == "cost_owner":
            kwargs["cost_owners"] = keys
        elif st == "project_id":
            kwargs["project_ids"] = keys
        if kwargs and hasattr(self, "_v2_apply_summary_display_filter"):
            try:
                self._v2_apply_summary_display_filter(**kwargs)
            except Exception as e:  # noqa: BLE001
                print(f"_nav_apply_summary_scope warning: {e}")

    def _nav_filter_master_rows(self, rows, view_mode: str):
        """主数据视角(项目信息/合同台账/无流程付款)按当前范围(_nav_scope)缩小行。

        全局(_nav_scope is None)→ 逐字返回原行(零改动)。仅级联下钻时生效:
        - 项目信息: 行 ``raw_cells['project_id']`` ∈ 范围项目 id。
        - 无流程付款: 行 ``cells['op_project']``(项目名) ∈ 范围项目名; 末尾「新增」空行恒留。
        - 合同台账: 按合同块(contract_id)整体保留——块内任一行项目命中即留整块(合同跨多
          项目, 且块内 span 竖向合并不能逐行裁)。
        合计行(build_footer_row)在此过滤后的行上算 → 合计随范围动态(铁律: 合计=过滤后行)。
        """
        scope = getattr(self, "_nav_scope", None)
        if scope is None:
            return rows
        ids = self._nav_resolve_project_ids(scope)
        if not ids:
            return []
        names = self._nav_project_names()
        scope_names = (
            {names[i] for i in ids if names.get(i)}
            if self._nav_cloud_authority_active()
            else {names.get(project_name) or project_name for project_name in ids}
        )
        if view_mode == "project_info":
            return [r for r in rows if str(r.raw_cells.get("project_id", "")) in ids]
        if view_mode == "off_process_cost":
            return [
                r
                for r in rows
                if r.raw_cells.get("is_blank_add")
                or str(r.cells.get("op_project", "")) in scope_names
            ]
        if view_mode == "contract_ledger":
            # bug1: 刚在本项目新增的合同恒留(即便项目还没渲染进 raw_cells), 供就地编辑。
            keep: set = set(getattr(self, "_v2_ledger_just_added", None) or set())
            for r in rows:
                cid = str(r.raw_cells.get("contract_id", ""))
                if not cid:
                    continue
                pid = str(r.raw_cells.get("split_project_raw", "")).strip()
                if pid and pid in ids:
                    keep.add(cid)
                    continue
                praw = r.raw_cells.get("projects_raw", "")
                if praw and any(p.strip() in ids for p in str(praw).split("|")):
                    keep.add(cid)
            return [r for r in rows if str(r.raw_cells.get("contract_id", "")) in keep]
        return rows

    def _nav_filter_cloud_authoritative_rows(self, rows, mode):
        """Return a verified server-scoped snapshot without legacy row filtering."""
        from costflow.services.flow_ready_grid import canonical_row_sequence

        del mode
        return canonical_row_sequence(rows)

    def _nav_on_sidebar_collapsed(self, collapsed: bool) -> None:
        """侧边栏收/展导致数据区宽度变化 → 让 Grid 冻结列几何重新核对（防错位）。

        体验感#1: 展开第一侧边栏且记着「当前末端级联」时, 直接回到该窄菜单(快速切同层级视角)。
        """
        self._nav_nudge_grid_reconcile()
        if collapsed:
            self._nav_close_overlays()
        elif getattr(self, "_nav_active_cascade", None):
            self._nav_restore_cascade()

    # ---- 唯一入口 --------------------------------------------------------
    def _nav_apply(self, scope, view_mode: str) -> None:
        """选范围 + 选视角 → 驱动既有刷新。全局直达项(scope=None)走这里。"""
        commit_editor = getattr(getattr(self, "_v2_dyn_grid", None), "commit_active_editor", None)
        if callable(commit_editor):
            commit_editor()
        old_view_mode = getattr(getattr(self, "_v2_view_mode", None), "value", "")
        self._nav_scope = scope
        # 点全局直达项 → 收起动态成本级联浮层 + 忘记末端级联(展开侧边栏不再回到旧窄菜单)。
        self.__dict__.pop("_nav_pending_project_navigation", None)
        self.__dict__.pop("_nav_pending_authoritative_cascade", None)
        self._nav_active_cascade = None
        if hasattr(self, "_nav_close_overlays"):
            self._nav_close_overlays()
        # 全局：清掉范围过滤。
        if scope is None:
            self._nav_clear_scope_filter()
            if self._nav_cloud_authority_active():
                self._v2_cloud_project_id = "__org__"
                self._v2_cloud_selected_project_ids = ()
        # 走既有视角切换路径（action_id 与现有按钮完全一致）。
        try:
            self._v2_on_toolbar_action(f"view.{view_mode}", {})
        except Exception as e:  # noqa: BLE001
            print(f"_nav_apply view switch warning: {e}")
        if (
            old_view_mode == view_mode
            and hasattr(self, "_v2_refresh_grid")
            and not self._nav_cloud_authority_active()
        ):
            try:
                repaint = getattr(self, "_v2_apply_current_cloud_rows_locally", None)
                if not (callable(repaint) and repaint()):
                    self._v2_refresh_grid()
            except Exception as e:  # noqa: BLE001
                print(f"_nav_apply same-view refresh warning: {e}")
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
        try:
            from costflow.services.i18n import t

            title = t(f"view.{view_mode}", title)
            sub = t(f"view_subtitle.{view_mode}", sub)
        except Exception:
            pass
        # 有范围时副标题补上范围信息(Phase4 起 scope 非空)。
        scope = getattr(self, "_nav_scope", None)
        if scope is not None:
            try:
                disp = self._nav_scope_display_values(scope)
                keys = "、".join(disp)
                from costflow.services.i18n import t

                scope_text = t("status.scope_suffix").format(scope=keys)
                sub = f"{sub} · {scope_text}" if sub else scope_text
            except Exception:
                pass
        title_lbl.setText(title)
        if sub_lbl is not None:
            sub_lbl.setText(sub)

    def _nav_scope_display_values(self, scope) -> list[str]:
        """Resolve project scope identities to user-facing authoritative names.

        Project numbers remain transport/storage identities.  They are never a
        readable project label and must not leak into headers when the verified
        catalog is temporarily being refreshed.
        """
        raw_keys = [
            str(value or "").strip()
            for value in scope.keys()
            if str(value or "").strip()
        ]
        if getattr(scope, "scope_type", "") != "project_id":
            return raw_keys
        names = self._nav_project_names()
        pending_scope = getattr(self, "_nav_pending_scope", None)
        pending_keys = (
            [
                str(value or "").strip()
                for value in pending_scope.keys()
                if str(value or "").strip()
            ]
            if pending_scope is not None
            and getattr(pending_scope, "scope_type", "") == "project_id"
            else []
        )
        selected_label = str(getattr(self, "_nav_narrow_label", "") or "").strip()
        if (
            len(raw_keys) == 1
            and pending_keys == raw_keys
            and selected_label
            and selected_label != raw_keys[0]
        ):
            names = {**names, raw_keys[0]: selected_label}
        from costflow.services.i18n import t

        return [
            str(names.get(project_id) or "").strip()
            or t("status.scope_project_name_unavailable")
            for project_id in raw_keys
        ]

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
        """全局(scope=None): 清掉所有范围过滤, 让按记录的视角显全量(全公司)。

        ★关键: 直接把 ``_v2_filtered_ids`` 置 None(全量)。否则从「级联范围」切回「全局」项
        (项目信息 → 供应商名单 = 全公司)会残留上一个范围的 filtered_ids → 只显局部。
        成本汇总展示过滤就地置空(不在此刷新, 由随后的视角切换统一刷新一次)。
        """
        pf = getattr(self, "_v2_project_filter", None)
        if pf is not None and hasattr(pf, "clear"):
            try:
                pf.clear()
            except Exception:
                pass
        self._v2_filtered_ids = None
        if hasattr(self, "_v2_summary_display_filter"):
            self._v2_summary_display_filter = {
                "cost_owners": set(),
                "project_types": set(),
                "project_ids": set(),
            }
            self._v2_cost_summary_cache = None

    def _nav_nudge_grid_reconcile(self) -> None:
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is not None and hasattr(grid, "_schedule_frozen_reconcile"):
            try:
                grid._schedule_frozen_reconcile()
            except Exception as e:  # noqa: BLE001
                print(f"_nav_nudge_grid_reconcile warning: {e}")

    def _v2_show_command_panel(self, page) -> None:
        """Select and expand one command page, including a previously hidden host."""
        if page is None:
            return
        container = getattr(self, "controls_container", None)
        if container is not None:
            container.show()
        ribbon = getattr(self, "_v2_ribbon", None)
        if ribbon is not None:
            ribbon.show_page(page)
        else:
            tabs = getattr(self, "function_tabs", None)
            if tabs is not None:
                tabs.setCurrentWidget(page)

    def _v2_open_combination_filter_panel(self) -> None:
        self._v2_show_command_panel(getattr(self, "combo_tab", None))

    def _v2_open_tools_panel(self) -> None:
        self._v2_show_command_panel(getattr(self, "_v2_top_toolbar", None))

