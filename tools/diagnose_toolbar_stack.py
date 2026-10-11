#!/usr/bin/env python3
"""判断工具条「被遮罩盖住」还是「根本没画出来」.

在真实选区完成后：
1. 打印 root 的子窗口堆叠顺序（xwininfo -root -tree，自下而上）；
2. 打印工具条窗口自己的内容（XGetImage 直接抓工具条窗口，绕过遮挡）；
3. 用 XRaiseWindow 把工具条提到最前，再抓一次整屏看它是否出现。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DISPLAY", ":0")
os.environ.setdefault("SNAPFORGE_HOME", "/tmp/snapforge-toolbar-home")

from PIL import Image  # noqa: E402

WORK = Path("/tmp/snapforge-toolbar-diag")


def to_pil(raw: bytes, w: int, h: int, stride: int):
    return Image.frombytes("RGBA", (w, h), raw[:stride * h], "raw", "BGRA", stride, 1)


def stats(image: Image.Image, label: str) -> None:
    rgb = image.convert("RGB")
    mean = [round(sum(rgb.getchannel(c).getdata()) / (rgb.size[0] * rgb.size[1]), 1)
            for c in range(3)]
    print(f"  {label}: {rgb.size} 均值={mean} 极值={rgb.getextrema()}")


def main() -> int:
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    print("屏幕:", QGuiApplication.primaryScreen().geometry().getRect())

    from snapforge.app import SnapForgeApp
    from snapforge.core.x11 import X11

    controller = SnapForgeApp(app)
    if controller.tray is not None:
        controller.tray.hide()
    controller.settings.capture.snap_to_edges = False
    controller.settings.capture.auto_detect_window = False

    x11 = X11.instance()
    root_w, root_h = x11.screen_size()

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
    time.sleep(0.5)
    app.processEvents()

    toolbar = controller.overlay.toolbar
    win = int(toolbar.winId())
    print(f"\n工具条 winId={win} visible={toolbar.isVisible()}")
    print(f"工具条 Qt geometry={toolbar.geometry().getRect()}")
    print(f"工具条 X11 位置={x11.window_native_position(win)}"
          f" 几何={x11.window_geometry(win)}")

    print("\n--- 直接抓工具条窗口自身内容（绕过遮挡）---")
    raw, w, h, stride, bpp, *_ = x11.grab_window_raw(win)
    own = to_pil(raw, w, h, stride)
    own.save(WORK / "toolbar_own.png")
    stats(own, "工具条自身")

    print("\n--- root 子窗口堆叠顺序（自下而上，只看可见的）---")
    out = subprocess.run(["xwininfo", "-root", "-tree"], capture_output=True, text=True,
                         env=dict(os.environ)).stdout
    lines = [ln for ln in out.splitlines() if ln.strip().startswith("0x")]
    for ln in lines[-25:]:
        print("   ", ln.strip()[:150])
    print(f"    （工具条 0x{win:x} 是否在列表里："
          f"{any(f'0x{win:x}' in ln for ln in lines)}）")

    print("\n--- 整屏抓图（当前堆叠）---")
    raw, w, h, stride, bpp, *_ = x11.grab_raw(0, 0, root_w, root_h)
    before = to_pil(raw, w, h, stride)
    before.save(WORK / "stack_before_raise.png")
    geo = x11.window_geometry(win)
    if geo:
        gx, gy, gw, gh = geo
        stats(before.crop((gx, gy, gx + gw, gy + gh)), "工具条所在区域")

    print("\n--- 强制 XRaiseWindow 后再抓 ---")
    x11.raise_window(win)
    time.sleep(0.5)
    app.processEvents()
    raw, w, h, stride, bpp, *_ = x11.grab_raw(0, 0, root_w, root_h)
    after = to_pil(raw, w, h, stride)
    after.save(WORK / "stack_after_raise.png")
    if geo:
        gx, gy, gw, gh = geo
        stats(after.crop((gx, gy, gx + gw, gy + gh)), "raise 后工具条区域")
        left = before.crop((gx, gy, gx + gw, gy + gh)).convert("RGB")
        right = after.crop((gx, gy, gx + gw, gy + gh)).convert("RGB")
        from PIL import ImageChops

        histogram = ImageChops.difference(left, right).convert("L").histogram()
        total = sum(histogram)
        print(f"  raise 前后差异像素占比 = {(total - histogram[0]) / max(1, total) * 100:.1f}%")

    from PySide6.QtCore import QTimer

    QTimer.singleShot(150, app.quit)
    app.exec()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
