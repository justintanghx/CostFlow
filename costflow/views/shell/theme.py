"""CostFlow 外壳主题 —— 绿 + 黑 + 白 设计令牌 + QSS（大改造 Part 1）。

**唯一的「外壳 chrome」配色 / 字体来源**。窗口、按钮、菜单、工具条、表头、滚动条等
非数据格元素的样式都从这里取。

★★★ 边界（铁律）★★★
  单元格「语义色」仍由 :mod:`costflow.ui_colors` 独家定义（紫=用户手改 / 黄=识别有误 /
  灰=识别为空 / 红=复核 / 金=合计行 / 蓝=层级 …）。本模块 **绝不** 重定义或覆盖这些含义；
  这里的绿只是「强调 / 选中 / 激活」chrome 色，与单元格语义无关。

设计语言：绿 + 黑 + 白
  * 绿 ``ACCENT`` = 强调 / 选中 / 激活 / 主行动（沿用品牌绿 #107C41）。
  * 黑 ``INK`` / ``INK_BODY`` = 文字、深色主按钮、（可选）深色侧边栏。
  * 白 ``SURFACE`` / ``CANVAS`` = 卡片背景 / 应用底。
整体克制单色 + 绿点缀（参考 owner 给的 Atlassian / FreshCart / Peakfolio）。
"""

from __future__ import annotations

# ── 绿（强调）────────────────────────────────────────────────────────────
ACCENT = "#107C41"  # 强调 / 选中 / 激活 / CTA（品牌绿，沿用现状）
ACCENT_HOVER = "#0E6E3A"  # 绿按下 / 深一档
ACCENT_SOFT = "#DFF0E6"  # 选中 / 激活底（浅绿）

# ── 黑（文字 / 主按钮 / 深色侧栏）─────────────────────────────────────────
INK = "#1C1C1E"  # 文字最深 / 黑底主按钮
INK_BODY = "#24292F"  # 正文文字
INK_MUTED = "#5F6B7A"  # 次要文字 / 占位 / 表头标签

# ── 白（背景 / 卡片）─────────────────────────────────────────────────────
SURFACE = "#FFFFFF"  # 卡片 / 输入框 / 网格底
CANVAS = "#EEF1F6"  # 应用底（冷灰画布，白卡片浮其上 → 大厂卡片感）
RAISED = "#F6F8FA"  # 表头 / 工具条浅底
HOVER = "#EEF1F4"  # 中性悬停
LINE = "#E6E8EE"  # 描边 / 分隔（更柔）
LINE_SOFT = "#EEF0F4"  # 极淡分隔（卡内行/列线）
LINE_STRONG = "#D6DBE4"  # 较重描边（输入框 / 按钮）

# ── premium 令牌（卡片 / 间距 / 字阶，参考 Linear/Stripe 克制风）──────────
CARD_RADIUS = 14  # 卡片圆角
GAP = 16  # 卡片外留白（画布与卡之间）
PAD = 16  # 卡片内边距
TITLE = 18  # 内容标题字号
SUBTITLE = 12  # 副标题字号

# ── 网格（沿用现有绿系选择，保持既有观感不破坏）────────────────────────────
SELECT_BG = "#C6E0B4"  # 选中底（浅绿）
SELECT_FG = "#111111"  # 选中字
GRID_LINE = "#D9D9D9"  # 网格线
GRID_ALT = "#FBFBFB"  # 隔行底
GRID_HOVER = "#EEF6EE"  # 悬停底（浅绿，沿用现值）

# ── 滚动条 ───────────────────────────────────────────────────────────────
SCROLL_HANDLE = "#C7CDD4"
SCROLL_HANDLE_HOVER = "#AEB6BF"

# ── 字体（大公司字体风格；不打包字体，优先取各平台最现代的企业级无衬线）──────────
# Latin 先取 Win11 现代字 Segoe UI Variable / Segoe UI（微软全线产品同款，"大厂感"），
# 缺则 Inter；CJK 落到 Microsoft YaHei UI / PingFang SC / 思源黑体。Qt6 按 setFamilies
# 逐字回退：英文数字走 Segoe（更挺拔克制），中文走雅黑（干净商务）。
FONT_FAMILIES = (
    "Segoe UI Variable Text",
    "Segoe UI Variable",
    "Segoe UI",
    "Inter",
    "Microsoft YaHei UI",
    "PingFang SC",
    "Source Han Sans SC",
    "Noto Sans CJK SC",
    "Microsoft YaHei",
)
FONT_STACK = ", ".join(f'"{f}"' for f in FONT_FAMILIES) + ", sans-serif"


def base_font(point_size: int = 9):
    """全局基准字体（大公司风格无衬线 + 抗锯齿），供 ``apply_global_font`` 用。"""
    from PyQt6.QtGui import QFont

    f = QFont()
    f.setFamilies(list(FONT_FAMILIES))
    f.setPointSize(point_size)
    try:
        f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        f.setHintingPreference(QFont.HintingPreference.PreferDefaultHinting)
    except Exception:
        pass
    return f


def apply_global_font(app, point_size: int = 9) -> None:
    """给 QApplication 设全局字体，让所有控件（含原生菜单/对话框/表头）统一企业级字体。"""
    try:
        app.setFont(base_font(point_size))
    except Exception as e:  # noqa: BLE001
        print(f"apply_global_font warning: {e}")


def _scrollbars() -> str:
    """滚动滑块与两端原生步进箭头，保留鼠标长按和DPI缩放。"""
    from costflow.paths import asset_path

    arrows = {name: asset_path(f"scroll-{name}.svg").replace("\\", "/")
              for name in ("up", "down", "left", "right")}
    return f"""
        QScrollBar:vertical {{ background: transparent; width: 16px; margin: 16px 0; }}
        QScrollBar::handle:vertical {{ background: {SCROLL_HANDLE}; border-radius: 6px; min-height: 30px; }}
        QScrollBar::handle:vertical:hover {{ background: {SCROLL_HANDLE_HOVER}; }}
        QScrollBar::add-line:vertical {{ height: 16px; subcontrol-origin: margin; subcontrol-position: bottom; background: {SURFACE}; }}
        QScrollBar::sub-line:vertical {{ height: 16px; subcontrol-origin: margin; subcontrol-position: top; background: {SURFACE}; }}
        QScrollBar::up-arrow:vertical, QScrollBar::down-arrow:vertical {{ width: 8px; height: 8px; }}
        QScrollBar::up-arrow:vertical {{ image: url("{arrows['up']}"); }}
        QScrollBar::down-arrow:vertical {{ image: url("{arrows['down']}"); }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
        QScrollBar:horizontal {{ background: transparent; height: 16px; margin: 0 16px; }}
        QScrollBar::handle:horizontal {{ background: {SCROLL_HANDLE}; border-radius: 6px; min-width: 30px; }}
        QScrollBar::handle:horizontal:hover {{ background: {SCROLL_HANDLE_HOVER}; }}
        QScrollBar::add-line:horizontal {{ width: 16px; subcontrol-origin: margin; subcontrol-position: right; background: {SURFACE}; }}
        QScrollBar::sub-line:horizontal {{ width: 16px; subcontrol-origin: margin; subcontrol-position: left; background: {SURFACE}; }}
        QScrollBar::left-arrow:horizontal, QScrollBar::right-arrow:horizontal {{ width: 8px; height: 8px; }}
        QScrollBar::left-arrow:horizontal {{ image: url("{arrows['left']}"); }}
        QScrollBar::right-arrow:horizontal {{ image: url("{arrows['right']}"); }}
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: none; }}
    """


def app_qss() -> str:
    """主窗口全局样式（替代 ``main_window.initUI`` 里的内联字符串）。

    沿用原有结构与绿强调；改：冷白底、更柔描边、圆角加大、系统字体、现代滚动条。
    """
    return f"""
        QMainWindow, QDialog {{ background: {CANVAS}; }}
        QWidget {{ font-family: {FONT_STACK}; color: {INK_BODY}; }}
        QGroupBox {{ border: 1px solid {LINE}; border-radius: 8px; margin-top: 6px; padding: 8px 10px; background: {SURFACE}; }}
        QPushButton {{ padding: 5px 12px; border-radius: 6px; background: {SURFACE}; border: 1px solid {LINE_STRONG}; color: {INK_BODY}; }}
        QPushButton:hover {{ background: {HOVER}; border-color: {LINE_STRONG}; }}
        QPushButton:pressed {{ background: {ACCENT_SOFT}; }}
        QPushButton:disabled {{ color: #8C959F; background: {RAISED}; border-color: {LINE}; }}
        QToolButton {{ padding: 5px 10px; border-radius: 6px; color: {INK_BODY}; }}
        QToolButton:hover {{ background: {HOVER}; }}
        QToolButton:checked {{ background: {ACCENT_SOFT}; color: {ACCENT}; border: 1px solid {ACCENT}; }}
        QLineEdit, QComboBox, QDateEdit {{ padding: 5px 8px; border: 1px solid {LINE_STRONG}; border-radius: 6px; background: {SURFACE}; selection-background-color: {SELECT_BG}; }}
        QLineEdit:focus, QComboBox:focus, QDateEdit:focus {{ border: 1px solid {ACCENT}; }}
        QMenu {{ background: {SURFACE}; border: 1px solid {LINE_STRONG}; border-radius: 8px; padding: 5px; }}
        QMenu::item {{ padding: 6px 28px 6px 24px; border-radius: 4px; }}
        QMenu::item:selected {{ background: {HOVER}; color: {INK_BODY}; }}
        QMenu::separator {{ height: 1px; background: {LINE}; margin: 4px 6px; }}
        QToolTip {{ background: {SURFACE}; color: {INK_BODY}; border: 1px solid {LINE_STRONG}; border-radius: 6px; padding: 5px 8px; font-family: {FONT_STACK}; }}
        QTableView {{ background: {SURFACE}; gridline-color: {GRID_LINE}; selection-background-color: {SELECT_BG}; selection-color: {SELECT_FG}; }}
        QHeaderView::section {{ background: {RAISED}; border: none; border-right: 1px solid {LINE}; border-bottom: 1px solid {LINE}; padding: 4px 8px; color: {INK_MUTED}; font-weight: 600; }}
        QTabWidget::pane {{ border: 1px solid {LINE}; border-radius: 8px; background: {SURFACE}; }}
        QTabBar::tab {{ padding: 6px 14px; margin-right: 1px; border: none; background: transparent; color: {INK_BODY}; }}
        QTabBar::tab:hover {{ background: {HOVER}; border-radius: 6px; }}
        QTabBar::tab:selected {{ background: {SURFACE}; color: {ACCENT}; border-bottom: 2px solid {ACCENT}; font-weight: bold; }}
        QLabel {{ padding: 0px; }}
        #DataCol {{ background: {CANVAS}; }}
        #DataCard {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: {CARD_RADIUS}px; }}
        #ContentTitle {{ color: {INK}; font-size: {TITLE}px; font-weight: 700; background: transparent; }}
        #ContentSubtitle {{ color: {INK_MUTED}; font-size: {SUBTITLE}px; background: transparent; }}
        #CtxToolbar {{ background: transparent; }}
        #CtxToolbar QPushButton, #CtxToolbar QToolButton {{
            padding: 5px 12px; border-radius: 8px; background: {RAISED};
            border: 1px solid transparent; color: {INK_BODY}; font-size: 12.5px; }}
        #CtxToolbar QPushButton:hover, #CtxToolbar QToolButton:hover {{ background: {HOVER}; }}
        #CtxToolbar QPushButton:checked, #CtxToolbar QToolButton:checked {{
            background: {ACCENT_SOFT}; color: {ACCENT}; border: 1px solid {ACCENT}; }}
        #CtxToolbar QLabel {{ color: {INK_MUTED}; font-size: 12px; background: transparent; }}
        {_scrollbars()}
    """


def grid_qss() -> str:
    """主数据网格 :class:`costflow.views.grid.Grid` 的样式。

    值与原内联样式等价（仅集中到主题）：白底、隔行、绿选择、绿选中描边。
    表头自绘（``GroupedHeader.paintEvent``），故此处 ``QHeaderView::section`` 仅对
    退化场景生效，保留以维持其它简单表的一致观感。
    """
    return f"""
        Grid {{
            background: {SURFACE};
            alternate-background-color: {GRID_ALT};
            gridline-color: {GRID_LINE};
            selection-background-color: {SELECT_BG};
            selection-color: {SELECT_FG};
            border: none;
        }}
        Grid::item {{ padding: 3px 6px; }}
        Grid::item:hover {{ background: {GRID_HOVER}; }}
        Grid::item:selected {{ background: {SELECT_BG}; color: {SELECT_FG}; border: 1px solid {ACCENT}; }}
        QHeaderView::section {{ background: {RAISED}; border: 1px solid {GRID_LINE}; padding: 3px 6px; }}
        {_scrollbars()}
    """
