#!/usr/bin/env python3
"""把内置矢量 Logo 导出为各尺寸 PNG 图标（安装脚本 / AppImage / .deb 共用）。

用法::

    python3 packaging/make_icons.py [输出目录]
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

SIZES = (16, 24, 32, 48, 64, 128, 256, 512)


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("packaging/icons")
    target.mkdir(parents=True, exist_ok=True)
    # 同步产出到包内资源目录：运行时直接读 PNG，完全不依赖 Qt 的 SVG 插件
    package_dir = Path(__file__).resolve().parent.parent / "snapforge" / "resources" / "icons"
    package_dir.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])  # noqa: F841 - 需要 QApplication 才能用字体/渲染
    from snapforge.ui import icons

    written: list[Path] = []
    for size in SIZES:
        pixmap = icons.app_icon().pixmap(size, size)
        path = target / f"snapforge-{size}.png"
        pixmap.save(str(path), "PNG")

        # 高 DPI 变体（hicolor 规范：2x 放在 @2x 目录）
        image = QImage(size * 2, size * 2, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(0, 0, size * 2, size * 2, pixmap)
        painter.end()
        hires = target / f"snapforge-{size}@2x.png"
        image.save(str(hires), "PNG")
        written.extend([path, hires])
        # 包内只保留 1x 的常用档位（体积小、够用）
        if size in (16, 24, 32, 48, 64, 128, 256):
            pixmap.save(str(package_dir / f"app-{size}.png"), "PNG")

    # 主图标（供 .desktop / AppImage 使用）
    main_icon = target / "snapforge.png"
    icons.app_icon().pixmap(256, 256).save(str(main_icon), "PNG")
    written.append(main_icon)
    icons.app_icon().pixmap(256, 256).save(str(package_dir / "app.png"), "PNG")

    for path in written:
        print(f"生成 {path} ({path.stat().st_size} 字节)")
    print(f"共 {len(written)} 个文件 → {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
