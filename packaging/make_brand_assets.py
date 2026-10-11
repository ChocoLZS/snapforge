#!/usr/bin/env python3
"""生成品牌素材：应用图标 PNG（多尺寸）.

    python3 packaging/make_brand_assets.py

产出（写入 docs/images/）：
* ``00-logo.png``     512×512 透明底应用图标，README 里直接展示
* ``00-logo-128.png`` 128×128，用于小尺寸场景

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

from PySide6.QtCore import QByteArray, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QPainter, QPixmap  # noqa: E402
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


def main() -> int:
    app = QApplication.instance() or QApplication([])  # noqa: F841
    OUT.mkdir(parents=True, exist_ok=True)
    targets = {
        "00-logo.png": render_logo(512),
        "00-logo-256.png": render_logo(256),
        "00-logo-128.png": render_logo(128),
    }
    for name, pixmap in targets.items():
        path = OUT / name
        pixmap.save(str(path), "PNG")
        print(f"生成 {path}  {pixmap.width()}×{pixmap.height()}  {path.stat().st_size / 1024:.0f} KB")
    print(f"共 {len(targets)} 个品牌素材 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
