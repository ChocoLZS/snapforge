#!/usr/bin/env python3
"""诊断 #3：截图流程里浮动工具条到底有没有真的画到屏幕上，贴图能不能用.

这是**像素级**验证，不看窗口状态位，直接抓屏比对：

1. 起一个真实的 SnapForgeApp（关掉托盘/热键，避免干扰桌面上的其它程序）；
2. 触发区域截图，等遮罩映射；
3. 抓屏得到 before；
4. 用项目自己的 X11 XTest 拖出一个选区；
5. 抓屏得到 after，比对：
   * 遮罩是不是真的盖住了整屏（选区外应该变暗）；
   * 工具条窗口的**真实 root 坐标**（XTranslateCoordinates）是否落在屏幕内；
   * 该矩形内的像素相对 before 是否发生了显著变化（证明工具条真的画出来了）；
6. 点工具条的「贴图」按钮，验证 PinWindow 出现并同样做像素校验；
7. 打印所有中间量（Qt 逻辑坐标 / 原生坐标 / dpr），便于定位坐标换算问题。

用法::

    DISPLAY=:0 python3 tools/diagnose_toolbar.py
    DISPLAY=:0 python3 tools/diagnose_toolbar.py --mode window
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DISPLAY", ":0")

WORK = Path("/tmp/snapforge-toolbar-diag")


def grab(x11, rect=None):
    """抓整屏或指定矩形，返回 (bytes, w, h) BGRA。"""
    root = x11.root
    from snapforge.core.x11 import X11  # noqa: F401

    data, *_rest = x11.grab_raw(root)
    width, height = x11.screen_size()
    return data, width, height


def pil_from_raw(data: bytes, width: int, height: int, stride: int, bpp: int):
    from PIL import Image

    image = Image.frombytes("RGBA", (width, height), data[:stride * height],
                            "raw", "BGRA", stride, 1)
    return image


def region_stats(image, box) -> tuple[float, float]:
    """返回 (平均亮度, 与全屏平均亮度的差)。"""
    crop = image.crop(box).convert("L")
    pixels = list(crop.getdata())
    mean = sum(pixels) / max(1, len(pixels))
    return mean, 0.0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", default="region", choices=("region", "window", "full"))
    parser.add_argument("--keep", action="store_true", help="结束后不自动关闭窗口（便于人工查看）")
    args = parser.parse_args()

    WORK.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("SNAPFORGE_HOME", "/tmp/snapforge-toolbar-home")

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio()
    geo = screen.geometry()
    print(f"屏幕 {screen.name()}  逻辑={geo.getRect()}  dpr={dpr}")

    from snapforge.app import SnapForgeApp
    from snapforge.core.x11 import X11

    controller = SnapForgeApp(app)
    if controller.tray is not None:
        controller.tray.hide()
    # 诊断需要确定性的选区：关掉吸附与窗口识别
    # 并且**只在一块屏上做实验** —— 遮罩默认会盖住所有显示器，多屏用户会看到
    # 另一块屏也被压暗一下，那是打扰。
    controller.settings.capture.overlay_monitor = screen.name()
    controller.settings.capture.snap_to_edges = False
    if args.mode in ("region", "full"):
        controller.settings.capture.auto_detect_window = False

    x11 = X11.instance()
    native_w, native_h = x11.screen_size()
    print(f"X11 root 尺寸 {native_w}x{native_h}")
    monitors = controller.capture_manager.monitors
    print("显示器：", [(m.name, m.x, m.y, m.width, m.height, m.scale) for m in monitors])
    print("虚拟桌面：", controller.capture_manager.virtual_rect)

    # 目标屏幕的**原生原点**。多屏上下/左右叠放时原点不是 (0,0)，
    # 直接用屏幕内坐标当根窗口坐标会把拖拽打到另一块屏上 —— 这个坑在
    # 「两块 2560×1440 上下叠放」的布局下必然踩到。
    target = next((m for m in monitors if m.name == screen.name()), monitors[0])
    ox, oy = int(target.x), int(target.y)
    screen_native_w, screen_native_h = int(target.width), int(target.height)
    print(f"实验屏：{target.name} 原生原点=({ox},{oy}) 原生尺寸={screen_native_w}x{screen_native_h}")
    print("（本次只在这块屏上做实验，另一块屏不受影响）")

    failures: list[str] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        mark = "\033[1;32mPASS\033[0m" if ok else "\033[1;31mFAIL\033[0m"
        print(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""), flush=True)
        if not ok:
            failures.append(f"{name}: {detail}")

    def screenshot(tag: str):
        raw, width, height, stride, bpp, *_ = x11.grab_raw(0, 0, native_w, native_h)
        image = pil_from_raw(raw, width, height, stride, bpp)
        image.save(WORK / f"{tag}.png")
        return image

    if args.mode == "region":
        controller.capture_region()
    elif args.mode == "window":
        controller.capture_window()
    else:
        controller.capture_fullscreen()

    # 等遮罩映射
    overlay = None
    for _ in range(80):
        app.processEvents()
        overlay = controller.overlay
        if overlay is not None and overlay.windows:
            states = []
            for window in overlay.windows:
                states.append(window.isVisible())
            if all(states):
                break
        time.sleep(0.1)
    if overlay is None:
        print("遮罩未创建，无法继续")
        return 2
    for _ in range(30):
        app.processEvents()
        time.sleep(0.05)
    time.sleep(1.0)
    app.processEvents()

    before = screenshot("before_select")

    # 拖一个选区
    w, h = min(700, screen_native_w - 500), min(430, screen_native_h - 400)
    x1, y1 = ox + 420, oy + 220
    print(f"拖拽：({x1},{y1}) → ({x1 + w},{y1 + h})")
    x11.drag((x1, y1), (x1 + w, y1 + h), steps=5, settle=0.18)
    for _ in range(40):
        app.processEvents()
        time.sleep(0.05)
    time.sleep(0.4)
    app.processEvents()

    after = screenshot("after_select")

    # --- 选区是否生效 ---
    print(f"\n选区(Qt/图像像素，含原点 {ox},{oy}) = {overlay.selection}")
    record("拖拽产生了选区", overlay.selection is not None
           and int(overlay.selection.width()) > 100,
           f"{overlay.selection}")

    # --- 工具条 ---
    toolbar = overlay.toolbar
    if toolbar is None:
        record("工具条已创建", False, "overlay.toolbar is None（settings.capture.show_toolbar 关掉了？）")
        print("配置 show_toolbar =", controller.settings.capture.show_toolbar)
        return 1
    record("工具条已创建", True)

    win_id = int(toolbar.winId())
    native_pos = x11.window_native_position(win_id)
    native_geo = x11.window_geometry(win_id)
    print(f"  工具条 Qt geometry = {toolbar.geometry().getRect()}")
    print(f"  工具条 Qt size     = {toolbar.size().width()}x{toolbar.size().height()}")
    print(f"  winId              = {win_id}")
    print(f"  X11 原生位置       = {native_pos}")
    print(f"  X11 原生几何       = {native_geo}")
    print(f"  isVisible          = {toolbar.isVisible()}")

    record("工具条窗口已映射", bool(native_geo) and toolbar.isVisible(),
           f"geo={native_geo}")

    if native_geo:
        gx, gy, gw, gh = native_geo
        inside = (gx + gw > 0 and gy + gh > 0 and gx < native_w and gy < native_h)
        record("工具条落在屏幕可见范围内", inside,
               f"({gx},{gy}) {gw}x{gh} 屏幕 {native_w}x{native_h}")
        # 内容校验：屏幕那一块应该**等于工具条自己画的像素**。
        # 只比“有没有变化”是不够的 —— 遮罩本身也会让画面变化，实测就是被遮罩盖住时
        # 差异率同样很高（95%），但那说明工具条根本没露出来。
        box = (max(0, gx), max(0, gy), min(native_w, gx + gw), min(native_h, gy + gh))
        if box[2] > box[0] and box[3] > box[1]:
            screen_crop = after.crop(box)
            own_raw, own_w, own_h, own_stride, own_bpp, *_ = x11.grab_window_raw(win_id)
            own = pil_from_raw(own_raw, own_w, own_h, own_stride, own_bpp).convert("RGB")
            offset_x, offset_y = box[0] - gx, box[1] - gy
            own = own.crop((offset_x, offset_y,
                            offset_x + (box[2] - box[0]), offset_y + (box[3] - box[1])))
            screen_crop.convert("RGB").save(WORK / "toolbar_crop.png")
            own.save(WORK / "toolbar_own_crop.png")
            match = 1.0 - _diff_ratio(screen_crop, own, (0, 0, box[2] - box[0], box[3] - box[1]))
            record("工具条确实显示在遮罩之上（屏幕像素 == 工具条自身像素）", match > 0.97,
                   f"一致度 {match*100:.1f}% @ {box}")
        else:
            record("工具条区域可裁剪", False, f"box={box}")

    # --- 遮罩覆盖整屏？（窗口/全屏模式下整屏都是选区，没有“选区外”，跳过）---
    # 采样点必须落在**实验屏**内：本次只在这块屏上建遮罩，另一块屏故意不碰。
    if args.mode == "region":
        probe = (ox + 20, oy + 20, ox + 200, oy + 140)
        veil = _diff_ratio(before, after, probe)
        record("选区外画面变暗（遮罩覆盖本屏）", veil > 0.05,
               f"变化 {veil*100:.1f}% @ {probe}")

    # --- 贴图：用真实鼠标点击工具条上的「贴图」按钮（而不是直接调 Qt 槽）---
    print("\n用 XTest 真实点击「贴图」按钮 …")
    controller.settings.last_region = None
    button = toolbar.pin_button
    # **不要**用 mapToGlobal × dpr：Qt 在 X11 上全局逻辑坐标的 x/y 是**原生像素**
    # （只是宽高是逻辑像素）。两块 2560×1440 上下叠放时，下方那块的原点是 (0,1440)，
    # 于是 mapToGlobal().y() 里已经含了原生原点，再乘 dpr 就把原点也放大了 1.5 倍。
    # 改成「工具条窗口的原生原点 + 按钮在窗口内的偏移 × dpr」，与屏幕原点无关。
    local = button.mapTo(toolbar, button.rect().center())
    win_x, win_y = x11.window_native_position(int(toolbar.winId()))
    click_x = win_x + int(round(local.x() * dpr))
    click_y = win_y + int(round(local.y() * dpr))
    print(f"  按钮在工具条内=({local.x()},{local.y()}) 窗口原生原点=({win_x},{win_y})"
          f" → 原生点击 ({click_x},{click_y})")
    x11.click(click_x, click_y)
    for _ in range(60):
        app.processEvents()
        time.sleep(0.05)
    time.sleep(0.8)
    app.processEvents()

    pins = controller.pin_manager.windows
    record("贴图窗口已创建", len(pins) >= 1, f"{len(pins)} 个")
    if pins:
        pin = pins[0]
        pin_geo = x11.window_geometry(int(pin.winId()))
        print(f"  贴图 Qt geometry = {pin.geometry().getRect()}  visible={pin.isVisible()}")
        print(f"  贴图 X11 几何    = {pin_geo}")
        record("贴图窗口可见", pin.isVisible() and bool(pin_geo), f"{pin_geo}")
        if pin_geo:
            px, py, pw, ph = pin_geo
            box = (max(0, px), max(0, py), min(native_w, px + pw), min(native_h, py + ph))
            shot = screenshot("after_pin")
            if box[2] > box[0] and box[3] > box[1]:
                diff = _diff_ratio(after, shot, box)
                record("贴图像素已上屏", diff > 0.10, f"变化 {diff*100:.1f}% @ {box}")
                shot.crop(box).save(WORK / "pin_crop.png")

    # --- 历史记录 ---
    items = controller.history.list(limit=5)
    print(f"\n历史记录（最近 5 条）：")
    for item in items:
        print(f"  #{item.id} {item.kind:8s} {item.width}x{item.height} {item.action}")

    print()
    if failures:
        print(f"\033[1;31m{len(failures)} 项未通过：\033[0m")
        for line in failures:
            print("  -", line)
    else:
        print("\033[1;32m全部通过\033[0m")
    print(f"截图产物：{WORK}")

    if not args.keep:
        QTimer.singleShot(200, app.quit)
        app.exec()
    return 1 if failures else 0


def _diff_ratio(a, b, box) -> float:
    from PIL import ImageChops

    box = (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    if box[2] <= box[0] or box[3] <= box[1]:
        return 0.0
    diff = ImageChops.difference(a.crop(box).convert("RGB"), b.crop(box).convert("RGB"))
    histogram = diff.convert("L").histogram()
    total = sum(histogram)
    return (total - histogram[0]) / max(1, total)


if __name__ == "__main__":
    raise SystemExit(main())
