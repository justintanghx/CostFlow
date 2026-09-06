"""视角窄菜单（大改造 Part1 Phase4）——动态成本级联的最后一级。

点了第二侧边栏的「{key}汇总」或某项目 → 右边伸出这块窄菜单, 13 个视角。
风格与第一侧边栏统一: 图标 + 左对齐文字 + 绿色激活药丸。点某视角 →
``viewChosen(view_mode, sub_mode)``。两个成本报告项都映射 ``cost_report``。
"""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QToolButton, QVBoxLayout

from costflow.services.i18n import t as _ui_t
from costflow.views.shell.sidebar_icons import make_icon


def _t(key: str, default: str) -> str:
    try:
        from costflow.services.i18n import t

        return t(key, default)
    except Exception:
        return default


WIDTH = 164  # 逐级变窄: 第一(210) > 第二(186) > 窄菜单(164)

# (view_mode, label, sub_mode, icon)
NARROW_VIEWS = (
    ("cost_summary", "成本汇总", "", "summary"),
    ("cost_summary_detail", "成本汇总明细", "", "summary"),
    ("project_info", "项目信息", "", "project"),
    ("project_budget", "项目预算", "", "budget"),
    ("cost_code", "科目视角", "", "dict"),
    ("contract_ledger", "合同台账", "", "contract"),
    ("flow", "流程视角", "", "flow"),
    ("off_process_cost", "无流程成本", "", "payment"),
    ("supplier", "供应商视角", "", "vendor"),
    ("fee_category", "费用类别视角", "", "type"),
    ("payment", "付款视角", "", "payment"),
    ("cost_report", "成本报告·动态报告", "dynamic", "report"),
    ("cost_report", "成本报告·后评估", "post_eval", "report"),
    ("worker_roster", "工人名单", "", "worker"),
)

_ICON = "#8A94A6"


class NarrowViewMenu(QFrame):
    viewChosen = pyqtSignal(str, str)  # (view_mode, sub_mode)
    collapseRequested = pyqtSignal()  # « 收起按钮 → 控制器关掉本窄菜单(回到第二侧栏)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("NarrowViewMenu")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(WIDTH)
        self._active = ""
        self._scope_value = ""
        self._scope_template_key: str | None = None
        self._rows: list[tuple[QToolButton, str, str]] = []  # (btn, key, icon)
        self._build()
        self._apply_style()

    def _build(self) -> None:
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 14, 10, 12)
        v.setSpacing(2)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        self.lbl_scope = QLabel("", self)
        self.lbl_scope.setObjectName("NvScope")
        self.lbl_scope.setWordWrap(True)
        top.addWidget(self.lbl_scope, 1)
        self.btn_collapse = QToolButton(self)
        self.btn_collapse.setObjectName("NvCollapse")
        self.btn_collapse.setText("«")
        self.btn_collapse.setToolTip(_ui_t("nav.collapse", "收起"))
        self.btn_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_collapse.setFixedSize(22, 22)
        self.btn_collapse.clicked.connect(self.collapseRequested.emit)
        top.addWidget(self.btn_collapse, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(top)
        v.addSpacing(4)
        for view_mode, label, sub, icon in NARROW_VIEWS:
            btn = QToolButton(self)
            btn.setObjectName("NvItem")
            btn.setProperty("active", "false")
            tkey = f"cost_report.{sub}" if view_mode == "cost_report" else f"view.{view_mode}"
            tlabel = _t(tkey, label)  # 跟随中/EN(view.* / cost_report.* 词条已注册)
            btn.setProperty("i18n_key", tkey)
            btn.setProperty("i18n_fallback", label)
            btn.setText(tlabel)
            btn.setIcon(make_icon(icon, _ICON, 20))
            btn.setIconSize(QSize(20, 20))
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            btn.setToolTip(tlabel)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(34)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            key = f"{view_mode}:{sub}"
            btn.clicked.connect(lambda _=False, vm=view_mode, s=sub, k=key: self._on_click(vm, s, k))
            v.addWidget(btn)
            self._rows.append((btn, key, icon))
        v.addStretch(1)

    def retranslate(self) -> None:
        """Retranslate system view labels without changing the business scope label."""
        self.btn_collapse.setToolTip(_ui_t("nav.collapse", "收起"))
        self._render_scope_label()
        for btn, _key, _icon in self._rows:
            i18n_key = str(btn.property("i18n_key") or "")
            fallback = str(btn.property("i18n_fallback") or "")
            label = _t(i18n_key, fallback)
            btn.setText(label)
            btn.setToolTip(label)

    def set_scope_label(self, text: str, *, template_key: str | None = None) -> None:
        self._scope_value = text
        self._scope_template_key = template_key
        self._render_scope_label()
        for button, key, _icon in self._rows:
            if key == "cost_summary_detail:":
                button.setVisible(template_key is None)

    def _render_scope_label(self) -> None:
        if self._scope_template_key:
            self.lbl_scope.setText(
                _ui_t(self._scope_template_key, "{scope}汇总").format(scope=self._scope_value)
            )
        else:
            self.lbl_scope.setText(self._scope_value)

    def set_active_view(self, view_mode: str, sub_mode: str) -> None:
        """恢复高亮(体验感#1: 展开侧边栏重开级联时, 高亮上次选中的视角), 不发信号。"""
        key = f"{view_mode}:{sub_mode}"
        self._active = key
        for btn, k, icon in self._rows:
            on = k == key
            btn.setProperty("active", "true" if on else "false")
            btn.setIcon(make_icon(icon, "#FFFFFF" if on else _ICON, 20))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _on_click(self, view_mode: str, sub: str, key: str) -> None:
        self._active = key
        for btn, k, icon in self._rows:
            on = k == key
            btn.setProperty("active", "true" if on else "false")
            btn.setIcon(make_icon(icon, "#FFFFFF" if on else _ICON, 20))
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.viewChosen.emit(view_mode, sub)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            #NarrowViewMenu { background: #15181F; border: 1px solid #232A3A;
                              border-radius: 16px; }
            #NvScope { color: #6E7889; font-size: 11px; font-weight: 600; letter-spacing: 1px;
                       padding-left: 6px; background: transparent; }
            #NvCollapse { border: none; background: transparent; color: #8A94A6;
                          font-size: 15px; border-radius: 11px; }
            #NvCollapse:hover { background: #20283A; color: #F4F7FB; }
            #NvItem { border: none; background: transparent; color: #C3CCDA; text-align: left;
                      padding-left: 10px; border-radius: 10px; font-size: 12.5px; }
            #NvItem:hover { background: #20283A; }
            #NvItem[active="true"] { color: #FFFFFF; font-weight: 600;
                      background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #1FA052, stop:1 #16833E); }
            """
        )
