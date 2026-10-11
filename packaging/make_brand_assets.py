#!/usr/bin/env python3
"""生成品牌素材：应用图标 PNG（多尺寸）+ README 顶栏图.

    python3 packaging/make_brand_assets.py

产出（写入 docs/images/）：
* ``00-logo.png``     512×512 透明底应用图标，README 里直接展示
* ``00-logo-128.png`` 128×128，用于小尺寸场景
* ``00-banner.png``   1280×360 顶栏：图标 + 产品名 + 一句话定位 + 能力标签

全部用 Qt 从 ``packaging/snapforge.svg`` 离屏渲染，不依赖任何设计软件。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "images"

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import (QColor, QFont, QLinearGradient, QPainter, QPainterPath,  # noqa: E402
                           QPen, QPixmap)
from PySide6.QtSvg import QSvgRenderer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


def render_logo(size: int) -> QPixmap:
    """从 SVG 渲染任意尺寸的图标（透明底）。"""
    svg = (ROOT / "packaging" / "snapforge.svg").read_text(encoding="utf-8")
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pixmap


def make_banner(width: int = 1280, height: int = 360) -> QPixmap:
    """README 顶栏：深色渐变背景 + 图标 + 名称 + 定位语 + 能力标签。"""
    pixmap = QPixmap(width, height)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # 背景：与界面主题同源的深色渐变 + 右上角强调色光晕
    background = QLinearGradient(0, 0, width, height)
    background.setColorAt(0.0, QColor("#101014"))
    background.setColorAt(1.0, QColor("#161A24"))
    painter.fillRect(0, 0, width, height, background)
    glow = QLinearGradient(width * 0.62, 0, width, height * 0.7)
    glow.setColorAt(0.0, QColor(10, 132, 255, 0))
    glow.setColorAt(1.0, QColor(10, 132, 255, 46))
    painter.fillRect(int(width * 0.5), 0, int(width * 0.5), height, glow)
    painter.setPen(QPen(QColor("#2A2F3C"), 1))
    painter.drawLine(0, height - 1, width, height - 1)

    # 左侧图标
    logo_size = 200
    logo_x, logo_y = 84, (height - logo_size) // 2
    shadow = QPainterPath()
    shadow.addRoundedRect(QRectF(logo_x + 6, logo_y + 10, logo_size, logo_size), 52, 52)
    painter.fillPath(shadow, QColor(0, 0, 0, 90))
    painter.drawPixmap(logo_x, logo_y, logo_size, logo_size, render_logo(logo_size))

    # 右侧文字
    text_x = logo_x + logo_size + 64
    painter.setPen(QColor("#F4F6FB"))
    title_font = QFont()
    title_font.setPointSize(46)
    title_font.setBold(True)
    painter.setFont(title_font)
    painter.drawText(QPointF(text_x, 132), "SnapForge")
    painter.setPen(QColor("#5AA9FF"))
    painter.drawText(QPointF(text_x + 336, 132), "闪构")

    painter.setPen(QColor("#B7BECF"))
    sub_font = QFont()
    sub_font.setPointSize(18)
    painter.setFont(sub_font)
    painter.drawText(QPointF(text_x, 178), "免费开源的 Linux 截图 · 标注 · 贴图 · 录屏 · 取字 一体化工具")

    # 能力标签
    chips = ["区域/窗口截图", "12 种标注", "贴图钉屏", "滚动长截图", "录屏", "OCR 取字"]
    chip_font = QFont()
    chip_font.setPointSize(13)
    painter.setFont(chip_font)
    x = text_x
    y = 214
    metrics = painter.fontMetrics()
    for index, text in enumerate(chips):
        text_width = metrics.horizontalAdvance(text) + 28
        if x + text_width > width - 60:
            break
        chip = QRectF(x, y, text_width, 36)
        tint = QColor("#0A84FF") if index % 2 == 0 else QColor("#2A3346")
        tint.setAlpha(56 if index % 2 == 0 else 210)
        painter.setPen(QPen(QColor(90, 169, 255, 120) if index % 2 == 0 else QColor("#3A4356"), 1))
        painter.setBrush(tint)
        painter.drawRoundedRect(chip, 18, 18)
        painter.setPen(QColor("#DCE4F5"))
        painter.drawText(chip, int(Qt.AlignmentFlag.AlignCenter), text)
        x += text_width + 12

    painter.end()
    return pixmap


def main() -> int:
    app = QApplication.instance() or QApplication([])  # noqa: F841
    OUT.mkdir(parents=True, exist_ok=True)
    targets = {
        "00-logo.png": render_logo(512),
        "00-logo-256.png": render_logo(256),
        "00-logo-128.png": render_logo(128),
        "00-banner.png": make_banner(),
    }
    for name, pixmap in targets.items():
        path = OUT / name
        pixmap.save(str(path), "PNG")
        print(f"生成 {path}  {pixmap.width()}×{pixmap.height()}  {path.stat().st_size / 1024:.0f} KB")
    print(f"共 {len(targets)} 个品牌素材 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
