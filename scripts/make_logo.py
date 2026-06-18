"""生成 CostFlow_X 品牌徽标(绿色「流」图标)的高清 PNG + 多尺寸 ICO。

owner 2026-06-18: 把软件 Logo 换成左上角那个绿色图标, 且要高清不糊。本脚本用 QPainter 矢量
绘制(与 ``views/shell/sidebar_icons.logo_pixmap`` 同款: 绿色渐变圆角方块 + 白色流折线), 在
1024px 渲染 → ``costflow/assets/logo.png``(运行时窗口/任务栏图标), 并生成 ``logo.ico``
(EXE 文件图标, 多尺寸)。矢量绘制 → 任意分辨率都清晰。

用法: python scripts/make_logo.py [out_png]
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PyQt6.QtGui import (  # noqa: E402
    QBrush,
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PyQt6.QtWidgets import QApplication  # noqa: E402


def render_logo(size: int = 1024) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    margin = size * 0.07
    r = QRectF(margin, margin, size - 2 * margin, size - 2 * margin)
    radius = r.width() * 0.26
    body = QPainterPath()
    body.addRoundedRect(r, radius, radius)

    # 主体: 对角绿色渐变(左上亮 → 右下深)。
    grad = QLinearGradient(r.topLeft(), r.bottomRight())
    grad.setColorAt(0.0, QColor("#2BD46B"))
    grad.setColorAt(1.0, QColor("#0E7C3A"))
    p.fillPath(body, QBrush(grad))

    # 顶部柔光(白色低透明, 裁进圆角内 → 立体光泽)。
    p.save()
    p.setClipPath(body)
    gloss = QLinearGradient(r.topLeft(), QPointF(r.left(), r.center().y()))
    gloss.setColorAt(0.0, QColor(255, 255, 255, 60))
    gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(r, QBrush(gloss))
    p.restore()

    # 白色「流」折线(同 sidebar logo_pixmap, 加深度: 先画半透明深绿影, 再画白线)。
    pts = [
        QPointF(size * 0.30, size * 0.62),
        QPointF(size * 0.45, size * 0.45),
        QPointF(size * 0.57, size * 0.56),
        QPointF(size * 0.71, size * 0.37),
    ]
    poly = QPolygonF(pts)

    shadow = QPen(QColor(8, 70, 38, 90))
    shadow.setWidthF(size * 0.085)
    shadow.setCapStyle(Qt.PenCapStyle.RoundCap)
    shadow.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(shadow)
    p.save()
    p.translate(0, size * 0.012)
    p.drawPolyline(poly)
    p.restore()

    pen = QPen(QColor("#FFFFFF"))
    pen.setWidthF(size * 0.078)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.drawPolyline(poly)

    # 末端小圆点(数据节点感)。
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#FFFFFF"))
    p.drawEllipse(pts[-1], size * 0.052, size * 0.052)
    p.setBrush(QColor("#0E7C3A"))
    p.drawEllipse(pts[-1], size * 0.022, size * 0.022)

    p.end()
    return pm


def main(argv: list[str]) -> int:
    out_png = argv[1] if len(argv) > 1 else os.path.join("costflow", "assets", "logo.png")
    _app = QApplication.instance() or QApplication([])
    pm = render_logo(1024)
    out_dir = os.path.dirname(out_png)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    if not pm.save(out_png, "PNG"):
        print(f"[x] 保存 PNG 失败: {out_png}")
        return 1
    print(f"[ok] logo.png 已写: {out_png} ({pm.width()}x{pm.height()})")

    # 多尺寸 ICO(EXE 文件图标)。用 Pillow(若有); 没有则跳过, PyInstaller 也能直接吃 PNG。
    ico_path = os.path.splitext(out_png)[0] + ".ico"
    try:
        from PIL import Image  # type: ignore

        img = Image.open(out_png).convert("RGBA")
        sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
        img.save(ico_path, format="ICO", sizes=sizes)
        print(f"[ok] logo.ico 已写: {ico_path} {sizes}")
    except Exception as e:  # noqa: BLE001
        print(f"[-] skip: ICO 生成(无 Pillow 或失败: {e}); PyInstaller 可直接用 PNG。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
