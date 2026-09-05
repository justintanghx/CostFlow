"""侧边栏线性图标（大改造 Part1 Phase3）。

用 QPainter 画一组极简单色线性图标，返回 ``QIcon``，可按颜色着色（激活=绿、常态=灰）。
不依赖任何图标字体/素材，跨机稳定；风格统一、克制（商务）。
"""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)


def make_icon(kind: str, color: str, size: int = 22) -> QIcon:
    """返回 ``kind`` 对应的单色线性图标（``color`` 描边色）。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color))
    pen.setWidthF(1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    m = size * 0.16  # 内边距
    r = QRectF(m, m, size - 2 * m, size - 2 * m)
    fn = _DRAWERS.get(kind, _draw_dot)
    fn(p, r)
    p.end()
    return QIcon(pm)


def _draw_summary(p: QPainter, r: QRectF) -> None:
    """成本汇总：柱状图。"""
    base = r.bottom()
    n = 3
    gap = r.width() / (n * 2)
    heights = (0.45, 0.8, 0.62)
    for i in range(n):
        x = r.x() + gap * (i * 2 + 0.5)
        h = r.height() * heights[i]
        p.drawLine(QPointF(x, base), QPointF(x, base - h))
    p.drawLine(QPointF(r.x(), base), QPointF(r.right(), base))


def _draw_project(p: QPainter, r: QRectF) -> None:
    """项目信息：房子。"""
    path = QPainterPath()
    apex = QPointF(r.center().x(), r.y())
    path.moveTo(r.x(), r.center().y())
    path.lineTo(apex)
    path.lineTo(r.right(), r.center().y())
    p.drawPath(path)
    body = QRectF(r.x() + r.width() * 0.16, r.center().y(), r.width() * 0.68, r.height() * 0.5)
    p.drawRect(body)


def _draw_budget(p: QPainter, r: QRectF) -> None:
    """项目预算：带横线的清单。"""
    p.drawRoundedRect(r, 2.5, 2.5)
    for f in (0.32, 0.55, 0.78):
        y = r.y() + r.height() * f
        p.drawLine(QPointF(r.x() + r.width() * 0.2, y), QPointF(r.right() - r.width() * 0.2, y))


def _draw_dynamic(p: QPainter, r: QRectF) -> None:
    """动态成本：上升折线 + 箭头。"""
    pts = [
        QPointF(r.x(), r.bottom()),
        QPointF(r.x() + r.width() * 0.35, r.y() + r.height() * 0.55),
        QPointF(r.x() + r.width() * 0.6, r.y() + r.height() * 0.7),
        QPointF(r.right(), r.y() + r.height() * 0.12),
    ]
    path = QPainterPath()
    path.moveTo(pts[0])
    for pt in pts[1:]:
        path.lineTo(pt)
    p.drawPath(path)
    # 箭头
    tip = pts[-1]
    p.drawLine(tip, QPointF(tip.x() - r.width() * 0.22, tip.y()))
    p.drawLine(tip, QPointF(tip.x(), tip.y() + r.height() * 0.22))


def _draw_metrics(p: QPainter, r: QRectF) -> None:
    """指标分析：仪表盘。"""
    arc = QRectF(r.x(), r.y() + r.height() * 0.1, r.width(), r.height() * 1.1)
    p.drawArc(arc, 30 * 16, 120 * 16)
    cx, cy = r.center().x(), r.center().y() + r.height() * 0.18
    p.drawLine(QPointF(cx, cy), QPointF(r.right() - r.width() * 0.18, r.y() + r.height() * 0.28))
    p.drawEllipse(QPointF(cx, cy), 1.4, 1.4)


def _draw_dict(p: QPainter, r: QRectF) -> None:
    """科目释义：书。"""
    p.drawRect(r)
    p.drawLine(QPointF(r.center().x(), r.y()), QPointF(r.center().x(), r.bottom()))


def _draw_type(p: QPainter, r: QRectF) -> None:
    """项目类型：标签。"""
    path = QPainterPath()
    path.moveTo(r.x(), r.y())
    path.lineTo(r.x() + r.width() * 0.62, r.y())
    path.lineTo(r.right(), r.center().y())
    path.lineTo(r.x() + r.width() * 0.62, r.bottom())
    path.lineTo(r.x(), r.bottom())
    path.closeSubpath()
    p.drawPath(path)
    p.drawEllipse(QPointF(r.x() + r.width() * 0.2, r.center().y()), 1.3, 1.3)


def _draw_owner(p: QPainter, r: QRectF) -> None:
    """成本经办人：人。"""
    head_r = r.width() * 0.18
    p.drawEllipse(QPointF(r.center().x(), r.y() + head_r + 1), head_r, head_r)
    body = QPainterPath()
    body.moveTo(r.x() + r.width() * 0.16, r.bottom())
    body.cubicTo(
        QPointF(r.x() + r.width() * 0.16, r.center().y() + r.height() * 0.1),
        QPointF(r.right() - r.width() * 0.16, r.center().y() + r.height() * 0.1),
        QPointF(r.right() - r.width() * 0.16, r.bottom()),
    )
    p.drawPath(body)


def _draw_vendor(p: QPainter, r: QRectF) -> None:
    """供应商：购物袋。"""
    body = QRectF(r.x() + r.width() * 0.16, r.y() + r.height() * 0.34, r.width() * 0.68, r.height() * 0.58)
    p.drawRoundedRect(body, 2.5, 2.5)
    handle = QRectF(r.x() + r.width() * 0.3, r.y() + r.height() * 0.1, r.width() * 0.4, r.height() * 0.46)
    p.drawArc(handle, 0, 180 * 16)


def _draw_worker(p: QPainter, r: QRectF) -> None:
    """工人：安全帽。"""
    dome = QRectF(r.x() + r.width() * 0.2, r.y() + r.height() * 0.26, r.width() * 0.6, r.height() * 0.62)
    p.drawArc(dome, 0, 180 * 16)
    brim = r.center().y() + r.height() * 0.13
    p.drawLine(QPointF(r.x() + r.width() * 0.1, brim), QPointF(r.right() - r.width() * 0.1, brim))
    p.drawLine(QPointF(r.center().x(), r.y() + r.height() * 0.16), QPointF(r.center().x(), r.y() + r.height() * 0.26))


def _draw_contract(p: QPainter, r: QRectF) -> None:
    """合同台账：带签名线的文件。"""
    doc = QRectF(r.x() + r.width() * 0.16, r.y(), r.width() * 0.68, r.height())
    p.drawRoundedRect(doc, 2.5, 2.5)
    for f in (0.28, 0.46):
        y = doc.y() + doc.height() * f
        p.drawLine(QPointF(doc.x() + 5, y), QPointF(doc.right() - 5, y))
    # 签名波浪
    yy = doc.y() + doc.height() * 0.72
    path = QPainterPath()
    path.moveTo(doc.x() + 5, yy)
    path.cubicTo(
        QPointF(doc.x() + doc.width() * 0.3, yy - 5),
        QPointF(doc.x() + doc.width() * 0.5, yy + 5),
        QPointF(doc.right() - 5, yy - 2),
    )
    p.drawPath(path)


def _draw_flow(p: QPainter, r: QRectF) -> None:
    """流程视角：连接的节点。"""
    rad = r.width() * 0.12
    a = QPointF(r.x() + rad, r.y() + rad)
    b = QPointF(r.right() - rad, r.center().y())
    c = QPointF(r.x() + rad, r.bottom() - rad)
    p.drawLine(a, b)
    p.drawLine(c, b)
    for pt in (a, b, c):
        p.drawEllipse(pt, rad, rad)


def _draw_payment(p: QPainter, r: QRectF) -> None:
    """付款：银行卡。"""
    card = QRectF(r.x() + r.width() * 0.08, r.y() + r.height() * 0.2, r.width() * 0.84, r.height() * 0.6)
    p.drawRoundedRect(card, 2.5, 2.5)
    p.drawLine(QPointF(card.x(), card.y() + card.height() * 0.32), QPointF(card.right(), card.y() + card.height() * 0.32))
    p.drawLine(
        QPointF(card.x() + 4, card.bottom() - 4),
        QPointF(card.x() + card.width() * 0.4, card.bottom() - 4),
    )


def _draw_report(p: QPainter, r: QRectF) -> None:
    """成本报告：带柱图的文件。"""
    doc = QRectF(r.x() + r.width() * 0.16, r.y(), r.width() * 0.68, r.height())
    p.drawRoundedRect(doc, 2.5, 2.5)
    base = doc.bottom() - doc.height() * 0.2
    heights = (0.28, 0.46, 0.36)
    n = 3
    gap = (doc.width() - 10) / (n * 2)
    for i in range(n):
        x = doc.x() + 5 + gap * (i * 2 + 0.5)
        p.drawLine(QPointF(x, base), QPointF(x, base - doc.height() * heights[i]))


def _draw_data(p: QPainter, r: QRectF) -> None:
    """数据：数据库圆柱。"""
    ew = r.width()
    eh = r.height() * 0.26
    top = QRectF(r.x(), r.y(), ew, eh)
    p.drawEllipse(top)
    p.drawLine(QPointF(r.x(), r.y() + eh / 2), QPointF(r.x(), r.bottom() - eh / 2))
    p.drawLine(QPointF(r.right(), r.y() + eh / 2), QPointF(r.right(), r.bottom() - eh / 2))
    p.drawArc(QRectF(r.x(), r.bottom() - eh, ew, eh), 180 * 16, 180 * 16)
    p.drawArc(QRectF(r.x(), r.center().y() - eh / 2, ew, eh), 180 * 16, 180 * 16)


def _draw_export(p: QPainter, r: QRectF) -> None:
    """导出：向上的箭头 + 托盘。"""
    cx = r.center().x()
    p.drawLine(QPointF(cx, r.y()), QPointF(cx, r.center().y() + r.height() * 0.08))
    d = r.width() * 0.2
    p.drawLine(QPointF(cx, r.y()), QPointF(cx - d, r.y() + d))
    p.drawLine(QPointF(cx, r.y()), QPointF(cx + d, r.y() + d))
    tray = r.bottom() - r.height() * 0.14
    p.drawLine(QPointF(r.x(), tray), QPointF(r.x(), r.bottom()))
    p.drawLine(QPointF(r.right(), tray), QPointF(r.right(), r.bottom()))
    p.drawLine(QPointF(r.x(), r.bottom()), QPointF(r.right(), r.bottom()))


def _draw_download(p: QPainter, r: QRectF) -> None:
    cx = r.center().x()
    tip = r.center().y() + r.height() * 0.15
    d = r.width() * 0.2
    p.drawLine(QPointF(cx, r.y()), QPointF(cx, tip))
    p.drawLine(QPointF(cx, tip), QPointF(cx - d, tip - d))
    p.drawLine(QPointF(cx, tip), QPointF(cx + d, tip - d))
    p.drawLine(QPointF(r.x(), r.bottom() - d), QPointF(r.x(), r.bottom()))
    p.drawLine(QPointF(r.right(), r.bottom() - d), QPointF(r.right(), r.bottom()))
    p.drawLine(QPointF(r.x(), r.bottom()), QPointF(r.right(), r.bottom()))


def _draw_save(p: QPainter, r: QRectF) -> None:
    """保存/同步：云 + 双向箭头。"""
    cloud = QRectF(r.x(), r.y() + r.height() * 0.1, r.width(), r.height() * 0.5)
    p.drawArc(cloud, 20 * 16, 140 * 16)
    p.drawArc(QRectF(r.x() + r.width() * 0.4, r.y(), r.width() * 0.6, r.height() * 0.5), 0, 180 * 16)
    p.drawLine(QPointF(r.x(), r.center().y() + r.height() * 0.1), QPointF(r.right(), r.center().y() + r.height() * 0.1))
    y = r.bottom() - r.height() * 0.04
    p.drawLine(QPointF(r.x() + r.width() * 0.3, r.center().y() + r.height() * 0.22), QPointF(r.right() - r.width() * 0.3, y - r.height() * 0.16))


def _draw_tools(p: QPainter, r: QRectF) -> None:
    """工具：扳手。"""
    p.drawLine(QPointF(r.x() + r.width() * 0.28, r.bottom() - r.height() * 0.28),
               QPointF(r.right() - r.width() * 0.3, r.y() + r.height() * 0.3))
    head = QRectF(r.x() + r.width() * 0.5, r.y() + r.height() * 0.04, r.width() * 0.44, r.height() * 0.44)
    p.drawArc(head, -30 * 16, 300 * 16)
    foot = QRectF(r.x() + r.width() * 0.04, r.bottom() - r.height() * 0.46, r.width() * 0.34, r.height() * 0.34)
    p.drawEllipse(foot)


def _draw_ai(p: QPainter, r: QRectF) -> None:
    """AI：四角星火花。"""
    cx, cy = r.center().x(), r.center().y()
    big = r.width() * 0.42
    path = QPainterPath()
    path.moveTo(cx, cy - big)
    path.cubicTo(QPointF(cx + big * 0.16, cy - big * 0.16), QPointF(cx + big * 0.16, cy - big * 0.16), QPointF(cx + big, cy))
    path.cubicTo(QPointF(cx + big * 0.16, cy + big * 0.16), QPointF(cx + big * 0.16, cy + big * 0.16), QPointF(cx, cy + big))
    path.cubicTo(QPointF(cx - big * 0.16, cy + big * 0.16), QPointF(cx - big * 0.16, cy + big * 0.16), QPointF(cx - big, cy))
    path.cubicTo(QPointF(cx - big * 0.16, cy - big * 0.16), QPointF(cx - big * 0.16, cy - big * 0.16), QPointF(cx, cy - big))
    p.drawPath(path)
    s = r.width() * 0.16
    p.drawLine(QPointF(r.right() - s, r.y() + s * 0.4), QPointF(r.right() - s, r.y() + s * 1.6))
    p.drawLine(QPointF(r.right() - s * 1.6, r.y() + s), QPointF(r.right() - s * 0.4, r.y() + s))


def _draw_globe(p: QPainter, r: QRectF) -> None:
    """语言：地球。"""
    p.drawEllipse(r)
    p.drawArc(QRectF(r.x() + r.width() * 0.28, r.y(), r.width() * 0.44, r.height()), 90 * 16, 180 * 16)
    p.drawArc(QRectF(r.x() + r.width() * 0.28, r.y(), r.width() * 0.44, r.height()), -90 * 16, 180 * 16)
    p.drawLine(QPointF(r.x(), r.center().y()), QPointF(r.right(), r.center().y()))


def _draw_dot(p: QPainter, r: QRectF) -> None:
    p.drawEllipse(r.center(), 2.0, 2.0)


def chevron(color: str, size: int = 14, *, down: bool = False) -> QIcon:
    """展开/折叠用的小箭头。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color))
    pen.setWidthF(1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    cx, cy = size / 2, size / 2
    d = size * 0.2
    if down:
        poly = QPolygonF([QPointF(cx - d, cy - d * 0.6), QPointF(cx, cy + d * 0.6), QPointF(cx + d, cy - d * 0.6)])
    else:  # right
        poly = QPolygonF([QPointF(cx - d * 0.6, cy - d), QPointF(cx + d * 0.6, cy), QPointF(cx - d * 0.6, cy + d)])
    p.drawPolyline(poly)
    p.end()
    return QIcon(pm)


def logo_pixmap(size: int = 32) -> QPixmap:
    """品牌徽标：绿色渐变圆角方块 + 白色「流」折线标记。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    r = QRectF(1, 1, size - 2, size - 2)
    path = QPainterPath()
    path.addRoundedRect(r, size * 0.28, size * 0.28)
    grad = QLinearGradient(r.topLeft(), r.bottomRight())
    grad.setColorAt(0.0, QColor("#22C55E"))
    grad.setColorAt(1.0, QColor("#0E7C3A"))
    p.fillPath(path, QBrush(grad))
    pen = QPen(QColor("#FFFFFF"))
    pen.setWidthF(size * 0.085)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    m = size * 0.3
    p.drawPolyline(
        QPolygonF(
            [
                QPointF(m, size * 0.62),
                QPointF(size * 0.43, size * 0.44),
                QPointF(size * 0.57, size * 0.56),
                QPointF(size - m, size * 0.36),
            ]
        )
    )
    p.end()
    return pm


def avatar_icon_pixmap(size: int = 32) -> QPixmap:
    """符合软件风格的圆形头像图标：绿色渐变圆（同品牌徽标）+ 白色人形剪影，不显文字。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    r = QRectF(1, 1, size - 2, size - 2)
    grad = QLinearGradient(r.topLeft(), r.bottomRight())
    grad.setColorAt(0.0, QColor("#22C55E"))
    grad.setColorAt(1.0, QColor("#0E7C3A"))
    p.setBrush(QBrush(grad))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(r)
    clip = QPainterPath()
    clip.addEllipse(r)
    p.setClipPath(clip)  # 人形剪影裁进圆内
    p.setBrush(QColor("#FFFFFF"))
    head_r = size * 0.155
    p.drawEllipse(QPointF(size / 2.0, size * 0.40), head_r, head_r)
    sh = QRectF(size * 0.24, size * 0.58, size * 0.52, size * 0.46)
    body = QPainterPath()
    body.addRoundedRect(sh, size * 0.24, size * 0.24)
    p.drawPath(body)
    p.end()
    return pm


def avatar_pixmap(initials: str, size: int = 34, *, bg: str = "#1E2A44", fg: str = "#9FB3CC", ring: str = "") -> QPixmap:
    """圆形头像占位：底色圆 + 居中缩写文字（可选描边环）。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    r = QRectF(1, 1, size - 2, size - 2)
    p.setBrush(QBrush(QColor(bg)))
    if ring:
        pen = QPen(QColor(ring))
        pen.setWidthF(1.6)
        p.setPen(pen)
    else:
        p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(r)
    p.setPen(QColor(fg))
    f = QFont("Segoe UI", int(size * 0.36), QFont.Weight.DemiBold)
    p.setFont(f)
    p.drawText(pm.rect(), int(Qt.AlignmentFlag.AlignCenter), (initials or "?")[:2].upper())
    p.end()
    return pm


_DRAWERS = {
    "summary": _draw_summary,
    "project": _draw_project,
    "budget": _draw_budget,
    "dynamic": _draw_dynamic,
    "metrics": _draw_metrics,
    "dict": _draw_dict,
    "type": _draw_type,
    "owner": _draw_owner,
    "vendor": _draw_vendor,
    "worker": _draw_worker,
    "contract": _draw_contract,
    "flow": _draw_flow,
    "payment": _draw_payment,
    "report": _draw_report,
    "data": _draw_data,
    "export": _draw_export,
    "download": _draw_download,
    "save": _draw_save,
    "tools": _draw_tools,
    "ai": _draw_ai,
    "globe": _draw_globe,
}
