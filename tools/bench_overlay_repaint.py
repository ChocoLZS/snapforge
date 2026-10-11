#!/usr/bin/env python3
"""实测遮罩重绘成本：整屏 ``update()`` vs 局部脏矩形 ``update(rect)``.

``docs/08-UI技术选型报告.md`` 的探针测出 1920×1080 全层重绘 5.28 ms、放大镜大小的
脏矩形 0.12 ms（30~40×）。本脚本在**当前的 capture_overlay 实现**上复核这个结论，
确认 ``notify_repaint(rect)`` 真的落到了实处。

方法：造一个真实的遮罩（冻结帧 + 已框选），然后

1. 整屏 update → processEvents → 计时；
2. 只脏放大镜大小的一块 → processEvents → 计时。

两者都经过 ``QApplication.processEvents()`` 真正走完 paintEvent + 提交。

用法::

    DISPLAY=:0 python3 tools/bench_overlay_repaint.py
"""

from __future__ import annotations

import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DISPLAY", ":0")
os.environ.setdefault("SNAPFORGE_LOG", "WARNING")
os.environ.setdefault("SNAPFORGE_HOME", "/tmp/snapforge-bench-overlay")


def main() -> int:
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio()
    print(f"屏幕 {screen.name()} 逻辑={screen.geometry().getRect()} dpr={dpr}")

    from snapforge.app import SnapForgeApp

    controller = SnapForgeApp(app)
    if controller.tray is not None:
        controller.tray.hide()
    controller.settings.capture.snap_to_edges = False
    controller.settings.capture.auto_detect_window = False

    from snapforge.core.x11 import X11

    x11 = X11.instance()
    controller.capture_region()
    for _ in range(120):
        app.processEvents()
        if controller.overlay and controller.overlay.windows:
            break
        time.sleep(0.05)
    time.sleep(1.2)
    app.processEvents()

    x11.drag((420, 220), (1120, 650), steps=5, settle=0.18)
    for _ in range(50):
        app.processEvents()
        time.sleep(0.04)
    time.sleep(0.4)
    app.processEvents()

    overlay = controller.overlay
    window = overlay.windows[0]

    def time_repaint(call, rounds=40):  # noqa: ANN001
        samples: list[float] = []
        for _ in range(rounds):
            start = time.perf_counter()
            call()
            app.processEvents()
            samples.append((time.perf_counter() - start) * 1000)
        return statistics.median(samples), min(samples)

    full_med, full_min = time_repaint(window.update)

    cursor = overlay.cursor_image_pos or (700, 400)
    rect = QRectF(cursor[0] - 220, cursor[1] - 220, 440, 440)

    def dirty() -> None:
        overlay.notify_repaint(rect)

    dirty_med, dirty_min = time_repaint(dirty)

    print(f"\n整屏重绘  中位 {full_med:.2f} ms  最快 {full_min:.2f} ms")
    print(f"局部重绘  中位 {dirty_med:.2f} ms  最快 {dirty_min:.2f} ms")
    if dirty_med > 0:
        print(f"加速比    {full_med / dirty_med:.1f}×")
    print(f"脏矩形    440×440 图像像素（放大镜 + 信息条 + 余量）")

    ok = dirty_med < full_med * 0.6
    print("\n\033[1;32m局部重绘确实更快\033[0m" if ok
          else "\n\033[1;31m局部重绘没有明显收益，需要检查\033[0m")

    from PySide6.QtCore import QTimer

    QTimer.singleShot(120, app.quit)
    app.exec()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
