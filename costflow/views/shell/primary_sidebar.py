"""左侧主导航侧边栏（大改造 Part1 Phase3 / Phase3c 高级感重做 + 项目信息可展开）。

参考国际 B 端后台(WareTrack / Tenx / art-design-pro)的克制高级风:
品牌块 + 分区标签 + **圆角绿色渐变激活药丸** + 底部账号块 + 充裕留白。
默认收起=只图标; 展开=图标+文字。

导航树(NAV_TREE):
* "view"         → 直达全局视角(成本汇总/项目预算/指标分析/科目释义)。
* "view_group"   → 点了直达视角 + 在下面展开子项(项目信息 → 供应商名单, 全公司全局)。
* "branch_group" → 仅展开(动态成本 → 项目类型 / 成本经办人, 发范围分支信号)。
子项 child_kind: "view"(直达全局视角) / "branch"(范围分支)。

信号: ``primaryActivated(view_mode)`` / ``dynamicBranchRequested(scope_type)`` /
``collapsedChanged(bool)``。切视角的淡入动画在内容区做(NavigationMixin)。
"""

from __future__ import annotations

from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from costflow.views.shell import theme
from costflow.views.shell.sidebar_icons import avatar_icon_pixmap, logo_pixmap, make_icon

COLLAPSED_W = 66
EXPANDED_W = 210  # owner: 第一侧边栏窄一点, 别占太多窗口
_ROW_H = 46

# (key, label, icon, i18n_key, kind, children)
NAV_TREE = (
    ("cost_summary", "成本汇总", "summary", "view.cost_summary", "view", ()),
    (
        "project_info",
        "项目信息",
        "project",
        "view.project_info",
        "view_group",
        (
            ("supplier", "供应商名单", "vendor", "nav.supplier_list", "view"),
            # 合同台账展示全部合同。
            ("contract_ledger", "合同台账", "contract", "nav.contract_ledger", "view"),
        ),
    ),
    ("project_budget", "项目预算", "budget", "view.project_budget", "view", ()),
    # owner 2026-06-18(#2): 「流程查询(所有流程, 含未识别项目)」独立成顶层按钮, 放项目预算下、动态成本上。
    ("flow", "流程查询", "flow", "nav.flow_query", "view", ()),
    (
        "__dynamic__",
        "动态成本",
        "dynamic",
        "nav.dynamic_cost",
        "branch_group",
        (
            ("project_type", "项目类型", "type", "nav.project_type", "branch"),
            ("cost_owner", "成本经办人", "owner", "nav.cost_owner", "branch"),
        ),
    ),
    ("metrics", "指标分析", "metrics", "view.metrics", "view", ()),
    ("cost_code_dict", "科目释义", "dict", "view.cost_code_dict", "view", ()),
)


def _t(key: str, default: str) -> str:
    try:
        from costflow.services.i18n import t

        return t(key, default)
    except Exception:
        return default


class _Palette:
    def __init__(self, dark: bool):
        if dark:
            self.bg = "#0F1115"
            self.border = "#1B1F27"
            self.brand = "#F4F7FB"
            self.section = "#5C677A"
            self.text = "#C3CCDA"
            self.text_muted = "#7C879A"
            self.icon = "#8A94A6"
            self.hover = "#191D26"
            self.profile_name = "#E7ECF3"
            self.profile_sub = "#6E7889"
            self.profile_bg = "#171B23"
            self.avatar_bg = "#10301E"
        else:
            self.bg = theme.SURFACE
            self.border = theme.LINE
            self.brand = theme.INK
            self.section = "#9AA4B2"
            self.text = "#3A4453"
            self.text_muted = theme.INK_MUTED
            self.icon = "#7E8896"
            self.hover = theme.HOVER
            self.profile_name = theme.INK_BODY
            self.profile_sub = theme.INK_MUTED
            self.profile_bg = "#F4F6FA"
            self.avatar_bg = "#E4EAF2"


class PrimarySidebar(QWidget):
    primaryActivated = pyqtSignal(str)
    dynamicBranchRequested = pyqtSignal(str)  # 'project_type' | 'cost_owner' (请求填动态列表)
    scopeChosen = pyqtSignal(str, str)  # (scope_type, scope_key) 例: ('project_type','SFH')
    collapsedChanged = pyqtSignal(bool)
    widthChanged = pyqtSignal()  # 收/展宽度动画每帧发一次 → 让级联浮层紧贴右边跟随(无空档)

    def __init__(self, parent=None, *, dark: bool = True, collapsed: bool = True):
        super().__init__(parent)
        self.setObjectName("PrimarySidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._dark = dark
        self._pal = _Palette(dark)
        self._collapsed = collapsed
        self._active_key = ""
        self._user_name = "用户"
        self._user_sub = "CostFlow_X"
        self._buttons: dict[str, QToolButton] = {}
        self._icon_kind: dict[str, str] = {}
        self._label_map: dict[str, str] = {}
        self._item_kind: dict[str, str] = {}  # 顶层项 kind
        self._child_kind: dict[str, str] = {}  # 子项 kind
        self._group_children: dict[str, list[str]] = {}  # 组 → 子项 keys
        self._expanded: set[str] = set()  # 当前展开的组
        # 动态成本分支(项目类型/成本经办人)下的动态范围列表(SFH.../汤怀鑫...)。
        self._scope_box: dict[str, QWidget] = {}  # scope_type → 容器
        self._scope_vbox: dict[str, QVBoxLayout] = {}  # scope_type → 容器内布局
        self._scope_open: set[str] = set()  # 当前展开的分支(scope_type)
        self._scope_btns: dict[str, list[QToolButton]] = {}  # scope_type → 范围按钮
        # #13(owner 2026-06-18): 收起态悬停自动展开, 离开自动收起。区分「悬停临时展开」与「用户点切换
        # 按钮钉住展开」——钉住态不被悬停离开收起。_pinned = 用户显式展开(点切换按钮)的意图。
        self._hover_expanded = False
        self._hover_companions: list[QWidget] = []
        self._pinned = not collapsed
        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.setInterval(220)  # 防边界抖动: 短暂离开不立刻收
        self._collapse_timer.timeout.connect(self._hover_collapse_check)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setFixedWidth(COLLAPSED_W if collapsed else EXPANDED_W)
        self._build()
        self._apply_style()
        self._sync_labels()

    # ---- 构建 -------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 14, 12, 12)
        root.setSpacing(2)

        brand = QHBoxLayout()
        brand.setContentsMargins(2, 0, 0, 0)
        brand.setSpacing(10)
        self.lbl_logo = QLabel(self)
        self.lbl_logo.setPixmap(logo_pixmap(30))
        self.lbl_logo.setFixedSize(30, 30)
        brand.addWidget(self.lbl_logo)
        self.lbl_brand = QLabel("CostFlow_X", self)
        self.lbl_brand.setObjectName("NavBrand")
        brand.addWidget(self.lbl_brand)
        brand.addStretch(1)
        self.btn_toggle = QToolButton(self)
        self.btn_toggle.setObjectName("NavToggle")
        self.btn_toggle.setFixedSize(26, 26)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.clicked.connect(self.toggle)
        brand.addWidget(self.btn_toggle)
        root.addLayout(brand)
        root.addSpacing(12)

        self.lbl_section = QLabel(_t("nav.section", "导航"), self)
        self.lbl_section.setObjectName("NavSection")
        root.addWidget(self.lbl_section)
        root.addSpacing(2)

        for key, label, kind, i18n_key, item_kind, children in NAV_TREE:
            self._item_kind[key] = item_kind
            btn = self._make_item(key, label, kind, i18n_key)
            root.addWidget(btn)
            if children:
                self._group_children[key] = []
                for ckey, clabel, cicon, cikey, ckind in children:
                    cbtn = self._make_item(ckey, clabel, cicon, cikey, child=True)
                    cbtn.setVisible(False)
                    root.addWidget(cbtn)
                    self._group_children[key].append(ckey)
                    self._child_kind[ckey] = ckind
                    if ckind == "branch":
                        # 分支(项目类型/成本经办人)下放一个动态范围列表容器(SFH.../汤怀鑫...)。
                        # #14(owner 2026-06-18): 三级值原先挤作一团 → 容器加上下留白 + 行间距, 分清层级。
                        box = QWidget(self)
                        box.setObjectName("NavScopeBox")
                        bv = QVBoxLayout(box)
                        bv.setContentsMargins(0, 2, 0, 6)
                        bv.setSpacing(4)
                        box.setVisible(False)
                        root.addWidget(box)
                        self._scope_box[ckey] = box
                        self._scope_vbox[ckey] = bv
                        self._scope_btns[ckey] = []
        root.addStretch(1)

        self.profile = QFrame(self)
        self.profile.setObjectName("NavProfile")
        pv = QHBoxLayout(self.profile)
        pv.setContentsMargins(8, 7, 8, 7)
        pv.setSpacing(9)
        self.lbl_avatar = QLabel(self.profile)
        self.lbl_avatar.setFixedSize(34, 34)
        pv.addWidget(self.lbl_avatar)
        name_box = QVBoxLayout()
        name_box.setContentsMargins(0, 0, 0, 0)
        name_box.setSpacing(0)
        self.lbl_user = QLabel(self._user_name, self.profile)
        self.lbl_user.setObjectName("NavUser")
        self.lbl_user_sub = QLabel(self._user_sub, self.profile)
        self.lbl_user_sub.setObjectName("NavUserSub")
        name_box.addWidget(self.lbl_user)
        name_box.addWidget(self.lbl_user_sub)
        pv.addLayout(name_box, 1)
        root.addWidget(self.profile)
        self._refresh_avatar()

    def _make_item(self, key, label, icon_kind, i18n_key, *, child=False):
        btn = QToolButton(self)
        btn.setObjectName("NavChild" if child else "NavItem")
        btn.setProperty("active", "false")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedHeight(_ROW_H - (8 if child else 0))
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._icon_kind[key] = icon_kind
        self._label_map[key] = _t(i18n_key, label)
        btn.clicked.connect(lambda _=False, k=key: self._on_item_clicked(k))
        self._buttons[key] = btn
        return btn

    # ---- 交互 -------------------------------------------------------------
    def _on_item_clicked(self, key: str) -> None:
        kind = self._item_kind.get(key)
        if kind == "branch_group":  # 动态成本: 仅展开
            if self._collapsed:
                self.set_collapsed(False)
            self._toggle_group(key)
            return
        if kind == "view_group":  # 项目信息: 直达视角 + 展开子项
            if self._collapsed:
                self.set_collapsed(False)
            self.set_active(key)
            self.primaryActivated.emit(key)
            self._toggle_group(key)
            return
        # 子项 / 普通 view
        if self._child_kind.get(key) == "branch":  # 项目类型 / 成本经办人 → 展开动态范围列表
            self.set_active(key)
            if key in self._scope_open:
                self._scope_open.discard(key)
            else:
                self._scope_open.add(key)
                self.dynamicBranchRequested.emit(key)  # 让控制器填充范围按钮
            self._sync_scope_visibility()
            return
        # 直达全局视角(成本汇总/项目预算/指标分析/科目释义 + 供应商名单)
        self.set_active(key)
        self.primaryActivated.emit(key)

    def _sync_scope_visibility(self) -> None:
        for stype, box in self._scope_box.items():
            box.setVisible((stype in self._scope_open) and not self._collapsed)

    def set_scope_items(self, scope_type: str, items) -> None:
        """填充某分支(项目类型/成本经办人)下的动态范围按钮。``items=[(scope_key, label)]``。"""
        bv = self._scope_vbox.get(scope_type)
        if bv is None:
            return
        for b in self._scope_btns.get(scope_type, []):
            b.setParent(None)
            b.deleteLater()
        self._scope_btns[scope_type] = []
        for scope_key, label in items:
            btn = QToolButton(self)
            btn.setObjectName("NavScope")
            btn.setProperty("active", "false")
            btn.setProperty("scopeKey", scope_key)
            btn.setText(label)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(_ROW_H - 11)  # #14: 34px, 比原 32 略高, 行不挤
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(
                lambda _=False, st=scope_type, sk=scope_key: self._on_scope_clicked(st, sk)
            )
            bv.addWidget(btn)
            self._scope_btns[scope_type].append(btn)
        self._sync_scope_visibility()

    def set_active_scope(self, scope_type: str, scope_key: str) -> None:
        """Reflect an installed project navigation without emitting another action."""
        self.set_active(scope_type)
        for st, btns in self._scope_btns.items():
            for b in btns:
                is_active = (st == scope_type) and (b.property("scopeKey") == scope_key)
                b.setProperty("active", "true" if is_active else "false")
                b.style().unpolish(b)
                b.style().polish(b)

    def _on_scope_clicked(self, scope_type: str, scope_key: str) -> None:
        self.set_active_scope(scope_type, scope_key)
        self.scopeChosen.emit(scope_type, scope_key)

    def _toggle_group(self, key: str) -> None:
        if key in self._expanded:
            self._expanded.discard(key)
        else:
            self._expanded.add(key)
        self._sync_children_visibility()

    def _sync_children_visibility(self) -> None:
        for gkey, ckeys in self._group_children.items():
            show = (gkey in self._expanded) and not self._collapsed
            for ck in ckeys:
                self._buttons[ck].setVisible(show)

    def set_active(self, key: str) -> None:
        self._active_key = key
        self._refresh_active_styles()

    def toggle(self) -> None:
        self.set_collapsed(not self._collapsed)
        # 用户显式点切换按钮 → 记住钉住意图(展开=钉住、收起=取消钉住), 清掉悬停展开态。
        self._pinned = not self._collapsed
        self._hover_expanded = False

    # ---- #13 悬停自动展开 -------------------------------------------------
    def add_hover_companion(self, widget: QWidget) -> None:
        """Keep a visible project menu in the same temporary hover region."""
        if widget not in self._hover_companions:
            self._hover_companions.append(widget)

    def enterEvent(self, event):  # noqa: N802 — Qt 事件名
        self._collapse_timer.stop()
        if self._collapsed and not self._pinned:
            self._hover_expanded = True
            self.set_collapsed(False)
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802 — Qt 事件名
        if self._hover_expanded and not self._pinned:
            self._collapse_timer.start()  # 防抖后再判定是否真离开
        super().leaveEvent(event)

    def _hover_collapse_check(self) -> None:
        if not self._hover_expanded or self._pinned:
            return
        # The project menus are sibling overlays. Include their small gaps so
        # moving from the primary menu to a project view does not close it.
        region = QRect()
        for widget in (self, *self._hover_companions):
            if widget.isVisible():
                region = region.united(QRect(widget.mapToGlobal(QPoint()), widget.size()))
        if region.contains(QCursor.pos()):
            # Sibling leave events do not reach this widget. Keep the same
            # debounce alive until the pointer leaves the whole cascade.
            self._collapse_timer.start()
            return
        self._hover_expanded = False
        self.set_collapsed(True)

    def set_collapsed(self, collapsed: bool) -> None:
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed
        if collapsed:
            self._expanded.clear()
            self._scope_open.clear()
            self._sync_children_visibility()
            self._sync_scope_visibility()
        self._animate_width(COLLAPSED_W if collapsed else EXPANDED_W)
        self._sync_labels()
        self.collapsedChanged.emit(collapsed)

    def _animate_width(self, target: int) -> None:
        anim = QVariantAnimation(self)
        anim.setStartValue(self.width())
        anim.setEndValue(target)
        anim.setDuration(160)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)

        def _step(v):
            self.setFixedWidth(int(v))
            self.widthChanged.emit()  # 每帧通知级联浮层跟随(紧贴右边, 不留空档)

        anim.valueChanged.connect(_step)
        anim.start(QVariantAnimation.DeletionPolicy.DeleteWhenStopped)
        self._anim = anim

    # ---- 外观 -------------------------------------------------------------
    def _sync_labels(self) -> None:
        style = (
            Qt.ToolButtonStyle.ToolButtonIconOnly
            if self._collapsed
            else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        for key, btn in self._buttons.items():
            btn.setToolButtonStyle(style)
            full = self._label_map.get(key, "")
            btn.setText("" if self._collapsed else full)
            btn.setToolTip(full)
        show_text = not self._collapsed
        self.lbl_brand.setVisible(show_text)
        self.lbl_section.setVisible(show_text)
        self.lbl_user.setVisible(show_text)
        self.lbl_user_sub.setVisible(show_text)
        self.btn_toggle.setText("»" if self._collapsed else "«")
        self.btn_toggle.setToolTip(
            _t("nav.expand", "展开") if self._collapsed else _t("nav.collapse", "收起")
        )
        self._refresh_icons()

    def _refresh_icons(self) -> None:
        for key, btn in self._buttons.items():
            active = key == self._active_key
            color = "#FFFFFF" if active else self._pal.icon
            btn.setIcon(make_icon(self._icon_kind.get(key, ""), color, 22))
            btn.setIconSize(QSize(22, 22))

    def _refresh_active_styles(self) -> None:
        for key, btn in self._buttons.items():
            btn.setProperty("active", "true" if key == self._active_key else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._refresh_icons()

    def _refresh_avatar(self) -> None:
        # 用设计的人形头像图标(绿圆+白剪影, 同品牌徽标), 不显文字缩写(owner)。
        self.lbl_avatar.setPixmap(getattr(self, "_user_avatar", None) or avatar_icon_pixmap(34))

    def set_avatar(self, pixmap) -> None:
        self._user_avatar = pixmap
        self._refresh_avatar()

    def _apply_style(self) -> None:
        p = self._pal
        self.setStyleSheet(
            f"""
            #PrimarySidebar {{ background: {p.bg}; border: 1px solid {p.border};
                          border-radius: 18px; }}
            #PrimarySidebar QLabel {{ background: transparent; }}
            #NavBrand {{ color: {p.brand}; font-size: 15px; font-weight: 700; background: transparent; }}
            #NavToggle {{ border: none; background: transparent; color: {p.text_muted};
                          font-size: 15px; border-radius: 13px; }}
            #NavToggle:hover {{ background: {p.hover}; color: {p.brand}; }}
            #NavSection {{ color: {p.section}; font-size: 11px; font-weight: 600;
                           letter-spacing: 1px; padding-left: 6px; background: transparent; }}
            #NavItem, #NavChild {{ border: none; background: transparent; color: {p.text};
                          text-align: left; padding-left: 12px; border-radius: 11px; font-size: 13.5px; }}
            #NavChild {{ color: {p.text_muted}; padding-left: 30px; font-size: 12.5px; }}
            #NavItem:hover, #NavChild:hover {{ background: {p.hover}; }}
            #NavItem[active="true"], #NavChild[active="true"] {{
                          color: #FFFFFF; font-weight: 600;
                          background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                              stop:0 #1FA052, stop:1 #16833E); }}
            #NavScopeBox {{ background: transparent; }}
            #NavScope {{ border: none; background: transparent; color: {p.text_muted};
                          text-align: left; padding: 3px 8px 3px 44px; border-radius: 9px;
                          font-size: 12.5px; }}
            #NavScope:hover {{ background: {p.hover}; color: {p.text}; }}
            #NavScope[active="true"] {{ color: #FFFFFF; font-weight: 600;
                          background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                              stop:0 #1FA052, stop:1 #16833E); }}
            #NavProfile {{ background: {p.profile_bg}; border-radius: 12px; }}
            #NavProfile:hover {{ background: {p.hover}; }}
            #NavUser {{ color: {p.profile_name}; font-size: 13px; font-weight: 600; }}
            #NavUserSub {{ color: {p.profile_sub}; font-size: 11px; }}
            """
        )

    # ---- 公开 -------------------------------------------------------------
    def set_user(self, name: str, sub: str = "") -> None:
        self._user_name = name or "用户"
        if sub:
            self._user_sub = sub
        self.lbl_user.setText(self._user_name)
        self.lbl_user_sub.setText(self._user_sub)
        self._refresh_avatar()

    def set_dark(self, dark: bool) -> None:
        self._dark = dark
        self._pal = _Palette(dark)
        self._apply_style()
        self._refresh_active_styles()
        self._refresh_avatar()
        self._sync_labels()

    def is_collapsed(self) -> bool:
        return self._collapsed

    def retranslate(self) -> None:
        # 重建标签映射(语言切换)。
        self.lbl_section.setText(_t("nav.section", "导航"))
        for key, label, _kind, i18n_key, _ik, children in NAV_TREE:
            self._label_map[key] = _t(i18n_key, label)
            for ckey, clabel, _ci, cikey, _ck in children:
                self._label_map[ckey] = _t(cikey, clabel)
        self._sync_labels()
