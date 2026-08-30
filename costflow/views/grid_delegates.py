"""数据表 premium 绘制：状态徽章 + 进度条（大改造 Part1 Phase6）。

只在**指定的只读计算列**上把纯文本渲染成更现代的「徽章 / 进度条」（参考 owner 给的 FreshCart）。

★铁律：单元格若已有**语义背景色**（紫=人工改 / 黄=识别有误 / 灰=识别为空 / 红=复核 / 金=合计…）
或处于选中态，则**让默认绘制接管**——语义色与选区永远优先，本模块绝不覆盖。逻辑见
:meth:`costflow.views.grid.GridDelegate.paint`，本文件只提供「画什么」的纯函数 + 列→样式映射。
"""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath

from costflow.dynamic_cost import parse_in_dynamic_override
from costflow.views.shell import theme

# ── 进度条列（值=百分比文本 "67.0%" 或 0-1 数）────────────────────────────
PROGRESS_KEYS = frozenset({"summary_paid_dynamic_ratio"})

# ── 徽章列 + 配色（柔和底 + 同色系深字，克制商务）────────────────────────────
BADGE_KEYS = frozenset({"op_include_dynamic", "led_award_status"})

_GREEN = ("#E4F3EA", "#1B7A45")
_BLUE = ("#E6EFFB", "#1B5FB8")
_AMBER = ("#FBF0DD", "#A86A12")
_GRAY = ("#EEF1F4", "#5F6B7A")
_RED = ("#FBE9E9", "#B3261E")


def badge_palette_for(col_key: str, text: str):
    """返回 (底色, 字色)；无可识别状态时返回 None（→ 不画徽章，走默认绘制）。"""
    t = str(text or "").strip()
    if not t:
        return None
    if col_key == "op_include_dynamic":  # 是否计入动态
        return _GREEN if parse_in_dynamic_override(t) is True else _GRAY
    if col_key == "led_award_status":  # 合同台账 招标/授标状态
        folded = t.casefold()
        if any(
            k in folded
            for k in (
                "作废",
                "失败",
                "终止",
                "流标",
                "废标",
                "void",
                "failed",
                "terminated",
                "cancelled",
            )
        ):
            return _RED
        if any(
            k in folded
            for k in ("草拟", "拟", "待", "未", "draft", "pending", "not awarded")
        ):
            return _AMBER
        if any(
            k in folded
            for k in (
                "已签",
                "签约",
                "完成",
                "授标",
                "中标",
                "awarded",
                "signed",
                "completed",
            )
        ):
            return _GREEN
        if any(
            k in folded
            for k in (
                "招标",
                "在途",
                "审核",
                "进行",
                "邀请",
                "under review",
                "in progress",
                "invited",
            )
        ):
            return _BLUE
        return _GRAY
    return None


def parse_ratio(text: str):
    """'67.0%'→0.67 / '0.67'→0.67 / 空或非数→None。结果钳在 [0,1]。"""
    s = str(text or "").strip()
    if not s:
        return None
    is_pct = s.endswith("%")
    body = s.rstrip("%").replace(",", "").strip()
    try:
        v = float(body)
    except ValueError:
        return None
    if is_pct:
        v /= 100.0
    return max(0.0, min(1.0, v))


def draw_badge(painter: QPainter, rect: QRectF, text: str, bg: str, fg: str) -> None:
    """在 rect 居中画一枚圆角药丸徽章。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    f = QFont(painter.font())
    f.setBold(False)
    painter.setFont(f)
    fm = painter.fontMetrics()
    tw = fm.horizontalAdvance(text)
    bh = min(rect.height() - 6.0, fm.height() + 6.0)
    bw = min(rect.width() - 6.0, tw + 18.0)
    bx = rect.left() + (rect.width() - bw) / 2.0
    by = rect.top() + (rect.height() - bh) / 2.0
    br = QRectF(bx, by, max(bw, 8.0), max(bh, 8.0))
    path = QPainterPath()
    path.addRoundedRect(br, br.height() / 2.0, br.height() / 2.0)
    painter.fillPath(path, QColor(bg))
    painter.setPen(QColor(fg))
    painter.drawText(br, int(Qt.AlignmentFlag.AlignCenter), text)
    painter.restore()


def draw_progress(painter: QPainter, rect: QRectF, frac: float, text: str) -> None:
    """在 rect 画 细圆角进度条(左) + 百分比文字(右)。低于 60% 用琥珀色提示。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    fm = painter.fontMetrics()
    tw = fm.horizontalAdvance(text) + 8.0
    bar_w = max(24.0, rect.width() - tw - 20.0)
    bar = QRectF(rect.left() + 10.0, rect.center().y() - 4.0, bar_w, 8.0)
    track = QPainterPath()
    track.addRoundedRect(bar, 4.0, 4.0)
    painter.fillPath(track, QColor("#E9ECF1"))
    if frac > 0:
        fill = QRectF(bar.left(), bar.top(), max(bar.height(), bar.width() * frac), bar.height())
        fp = QPainterPath()
        fp.addRoundedRect(fill, 4.0, 4.0)
        color = theme.ACCENT if frac >= 0.6 else "#D9941F"
        painter.fillPath(fp, QColor(color))
    painter.setPen(QColor(theme.INK_BODY))
    painter.drawText(
        QRectF(bar.right() + 8.0, rect.top(), tw, rect.height()),
        int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
        text,
    )
    painter.restore()
