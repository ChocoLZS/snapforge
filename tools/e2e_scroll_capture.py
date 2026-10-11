#!/usr/bin/env python3
"""端到端验证：**用户驱动滚动长截图**在真实桌面上能跑通.

和 `tests/test_scroll_loop.py` 的区别：那边用合成页 + 假抓帧器验证**算法**，
这边用真实窗口 + 真实 XTest 滚轮事件验证**整条链路**：坐标换算 → 抓帧 →
拼接 → HUD → 取回结果。两者覆盖的是完全不同的失败模式。

坐标换算是这里最容易错的地方，多屏上下叠放时尤其：Qt 在 X11 上
``QScreen.geometry()`` 的 x/y 是**原生像素**、宽高是**逻辑像素**，
而抓屏与算法全在原生像素上工作。本脚本会把它打印出来，便于对账。

用法::

    DISPLAY=:0 python3 tools/e2e_scroll_capture.py                # 主屏
    DISPLAY=:0 python3 tools/e2e_scroll_capture.py --screen DP-1
    DISPLAY=:0 python3 tools/e2e_scroll_capture.py --steps 20 --clicks 2

退出码 0 = 通过。**只会在 --screen 指定的那一块屏上做实验**，不打扰其它屏幕。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DISPLAY", ":0")
os.environ.setdefault("SNAPFORGE_LOG", "WARNING")
os.environ.setdefault("SNAPFORGE_HOME", "/tmp/snapforge-e2e-scroll")


def main() -> int:
    parser = argparse.ArgumentParser(description="用户驱动滚动长截图端到端验证")
    parser.add_argument("--screen", default="", help="在哪块屏上实验（默认主屏）")
    parser.add_argument("--steps", type=int, default=14, help="滚动多少次")
    parser.add_argument("--clicks", type=int, default=2, help="每次滚几格")
    parser.add_argument("--min-height", type=int, default=0,
                        help="期望的最小长图高度（0 = 只要求超过一屏）")
    parser.add_argument("--max-gaps", type=int, default=0,
                        help="允许的最大缺口条数（0 = 要求零缺口）")
    args = parser.parse_args()

    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    screens = QGuiApplication.screens()
    screen = next((s for s in screens if s.name() == args.screen),
                  QGuiApplication.primaryScreen()) if args.screen \
        else QGuiApplication.primaryScreen()
    if screen is None:
        print("找不到任何屏幕")
        return 2
    dpr = float(screen.devicePixelRatio())
    print(f"实验屏：{screen.name()}  逻辑={screen.geometry().getRect()}  dpr={dpr}")
    print(f"全部屏幕：{[s.name() for s in screens]}（只使用 {screen.name()}）")

    from snapforge.app import SnapForgeApp
    from snapforge.core.x11 import X11

    controller = SnapForgeApp(app)
    if controller.tray is not None:
        controller.tray.hide()

    monitors = controller.capture_manager.monitors
    target = next((m for m in monitors if m.name == screen.name()), monitors[0])
    print(f"显示器：{[(m.name, m.x, m.y, m.width, m.height, m.scale) for m in monitors]}")
    print(f"目标屏原生原点=({target.x},{target.y}) 原生尺寸={target.width}x{target.height}")

    # 目标窗口：一块可滚动的长内容
    window = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "scroll_target_window.py"),
         "--screen", screen.name()],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=dict(os.environ))
    time.sleep(5.0)
    for _ in range(40):
        app.processEvents()
        time.sleep(0.03)

    x11 = X11.instance()
    region_native = (target.x + 200, target.y + 160, 900, 520)
    region_logical = (int(round((region_native[0] - target.x) / dpr)),
                      int(round((region_native[1] - target.y) / dpr)),
                      int(round(region_native[2] / dpr)),
                      int(round(region_native[3] / dpr)))
    print(f"选区：原生={region_native} → 逻辑={region_logical}")

    from snapforge.ui.scroll_hud import ScrollCaptureController

    outcome: dict = {}
    sc = ScrollCaptureController(controller.theme, dpr=dpr,
                                 origin=(target.x, target.y), parent=controller)
    sc.finished.connect(lambda image, message: outcome.update(
        ok=True, size=(image.width(), image.height()), message=message))
    sc.failed.connect(lambda message: outcome.update(ok=False, message=message))

    if not sc.start(region_logical):
        print("启动长截图失败")
        return 1
    hud_geo = sc.hud.geometry().getRect() if sc.hud is not None else None
    print(f"HUD 位置（逻辑）={hud_geo}")
    outside = hud_geo is not None and not (
        region_logical[0] <= hud_geo[0] < region_logical[0] + region_logical[2]
        and region_logical[1] <= hud_geo[1] < region_logical[1] + region_logical[3])
    print(f"HUD 是否在选区之外：{'是' if outside else '否（会进入长图，已提示用户）'}")

    # 真实的滚轮事件 —— 模拟用户自己滚。开始前先做**滚动预检**：确认
    # XTest 滚轮真的送达了目标窗口（窗口管理器的防抢焦点会让滚轮落到
    # 别处，长图只会拼到静止画面 —— 与拼接算法无关的环境失败）。
    center_x = region_native[0] + region_native[2] // 2
    center_y = region_native[1] + region_native[3] // 2
    x11.move_pointer(center_x, center_y)
    time.sleep(0.4)

    try:
        from tools.scroll_preflight import ensure_scroll_delivered

        preflight = ensure_scroll_delivered(x11.scroll, (center_x, center_y),
                                            clicks=args.clicks)
    except Exception as exc:  # noqa: BLE001 - 预检是辅助设施，失败不致命
        preflight = None
        print(f"预检异常（忽略）：{exc}")
    if preflight is not None and not preflight.skipped and not preflight.delivered:
        print(f"\033[1;31m{preflight.message} —— 本次结果与拼接算法无关\033[0m")
        sc.stop()
        window.terminate()
        return 1
    if preflight is not None:
        print(f"预检：{preflight.message}")

    for _ in range(args.steps):
        x11.scroll(center_x, center_y, args.clicks, direction="down")
        for _ in range(14):
            app.processEvents()
            time.sleep(0.02)
        time.sleep(0.22)
    time.sleep(1.2)
    for _ in range(80):
        app.processEvents()
        time.sleep(0.05)

    sc.stop()
    for _ in range(240):
        app.processEvents()
        time.sleep(0.05)
        if outcome:
            break

    window.terminate()
    time.sleep(0.5)

    print("\n" + "=" * 60)
    if not outcome:
        print("\033[1;31m结果：超时，没有取回长图\033[0m")
        return 1
    if not outcome.get("ok"):
        print(f"\033[1;31m结果：失败 — {outcome.get('message')}\033[0m")
        return 1

    width, height = outcome["size"]
    print(f"拼接结果：{width} × {height} px   （{outcome.get('message')}）")
    checks = [
        ("宽度等于选区宽度（允许裁掉滚动条列）",
         abs(width - region_native[2]) <= 24 and width <= region_native[2]),
        ("高度超过一屏（确实拼上了内容）",
         height > region_native[3] * 1.5),
        ("HUD 摆在选区之外（不污染长图）", outside),
    ]
    if args.min_height:
        checks.append((f"高度至少 {args.min_height} px", height >= args.min_height))
    # 缺口把关：橙色标记带 = 没拼上的内容。虚拟显示（Xvfb）上画面是
    # 确定性渲染的，要求零缺口；真机快速甩滚允许少量可回滚的小缺口
    #（用 --max-gaps 放宽）。
    document = getattr(sc, "_document", None)
    gaps = list(getattr(document, "gaps", []) or [])
    print(f"缺口：{len(gaps)} 条 {gaps}")
    checks.append((f"缺口 ≤ {args.max_gaps} 条", len(gaps) <= args.max_gaps))

    failed = 0
    for name, ok in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
        failed += 0 if ok else 1
    print("=" * 60)
    if failed:
        print(f"\033[1;31m{failed} 项未通过\033[0m")
        return 1
    print("\033[1;32m全部通过\033[0m")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
