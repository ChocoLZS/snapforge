"""任务栏图标诊断：对比"启动应用前后"的面板截图，定位新建的任务按钮并分析其像素.

我看不到屏幕，所以用像素统计判断任务栏到底画出了什么：
* 找到启动后**新增/变化**的那块按钮区域；
* 统计该区域的颜色分布，判断是不是我们的图标（强调蓝 #0A84FF + 暖白 + 琥珀 #FFC24B）；
* 若主色是灰/黑/白且无蓝色，说明任务栏没拿到我们的图标。

用法::

    DISPLAY=:0 python3 tools/diagnose_taskbar_icon.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("DISPLAY", ":0")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = Path("/tmp/taskbar-diag2")
OUT.mkdir(parents=True, exist_ok=True)

PANEL_HEIGHT = 54           # 面板高度（由 wmctrl 测得）
ICON_BLUE = (10, 132, 255)  # 强调蓝
ICON_AMBER = (255, 194, 75)  # 琥珀笔触


def grab(rect: tuple[int, int, int, int], name: str) -> Path:
    path = OUT / name
    x, y, w, h = rect
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "x11grab",
         "-video_size", f"{w}x{h}", "-i", f":0.0+{x},{y}", "-frames:v", "1", "-y", str(path)],
        env={**os.environ, "DISPLAY": ":0"}, check=True, capture_output=True)
    return path


def panels() -> list[tuple[str, tuple[int, int, int, int]]]:
    """用 wmctrl 找出所有 Plasma 面板的位置。"""
    out = subprocess.run(["wmctrl", "-l", "-G"], env={**os.environ, "DISPLAY": ":0"},
                         capture_output=True, text=True).stdout
    result = []
    for line in out.splitlines():
        parts = line.split(None, 7)
        if len(parts) < 8 or "Plasma" not in parts[-1]:
            continue
        x, y, w, h = (int(parts[i]) for i in (2, 3, 4, 5))
        if h < 120 and w > 200:          # 面板：细长条
            result.append((f"panel-{x}-{y}", (x, y, w, h)))
    return result


def analyse(path: Path, box: tuple[int, int, int, int] | None = None) -> dict:
    from PIL import Image

    image = Image.open(path).convert("RGB")
    if box:
        x, y, w, h = box          # box 是 (左, 上, 宽, 高)，PIL 需要 (左, 上, 右, 下)
        image = image.crop((x, y, x + w, y + h))
    width, height = image.size
    blue = amber = white = grey = dark = 0
    for y in range(height):
        for x in range(width):
            r, g, b = image.getpixel((x, y))
            if abs(r - ICON_BLUE[0]) < 60 and abs(g - ICON_BLUE[1]) < 60 and abs(b - ICON_BLUE[2]) < 60:
                blue += 1
            elif abs(r - ICON_AMBER[0]) < 55 and abs(g - ICON_AMBER[1]) < 55 and abs(b - ICON_AMBER[2]) < 55:
                amber += 1
            elif r > 205 and g > 205 and b > 205:
                white += 1
            elif abs(r - g) < 12 and abs(g - b) < 14:
                grey += 1
            else:
                dark += 1
    return {"size": (width, height), "blue": blue, "amber": amber,
            "white": white, "grey": grey, "other": dark,
            "total": width * height}


def diff_boxes(before: Path, after: Path, threshold: int = 26) -> list[tuple[int, int, int, int]]:
    """找出两张同尺寸图里发生变化的横向区段（用于定位新出现的任务按钮）。"""
    from PIL import Image, ImageChops

    a = Image.open(before).convert("RGB")
    b = Image.open(after).convert("RGB")
    diff = ImageChops.difference(a, b).convert("L")
    width, height = diff.size
    columns: list[int] = []
    for x in range(width):
        column = [diff.getpixel((x, y)) for y in range(height)]
        columns.append(max(column))
    boxes: list[tuple[int, int, int, int]] = []
    start: int | None = None
    for x, value in enumerate(columns + [0]):
        if value > threshold and start is None:
            start = x
        elif value <= threshold and start is not None:
            if x - start >= 8:                 # 忽略 1~2px 的抖动
                boxes.append((start, 0, x - start, height))
            start = None
    return boxes


def main() -> int:
    from snapforge.core.x11 import X11

    targets = panels()
    if not targets:
        print("未找到 Plasma 面板")
        return 2
    print("面板：")
    for name, rect in targets:
        print(f"  {name}: {rect}")

    print("\n[1] 采集「启动前」面板基线")
    before = {name: grab(rect, f"{name}-before.png") for name, rect in targets}

    print("[2] 启动 SnapForge（窗口开在主屏，不覆盖其它屏幕）")
    env = {**os.environ, "DISPLAY": ":0", "SNAPFORGE_HOME": "/tmp/taskbar-diag2-home"}
    app = subprocess.Popen([sys.executable, "-m", "snapforge", "--show"],
                           cwd=str(ROOT), env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(11)

    print("[3] 采集「启动后」面板")
    after = {name: grab(rect, f"{name}-after.png") for name, rect in targets}

    print("\n[4] 分析变化区域（新出现的任务按钮）")
    verdict: list[str] = []
    for name, rect in targets:
        boxes = diff_boxes(before[name], after[name])
        if not boxes:
            print(f"  {name}: 面板无变化（该屏上没有本应用的任务条目）")
            continue
        best: tuple[int, int, int] | None = None      # (蓝, 白, x)
        for box in boxes:
            x, _y, w, h = box
            stats = analyse(after[name], box)
            marker = ""
            if stats["blue"] > 200 and stats["white"] > 40:
                marker = "   ← 本应用图标（强调蓝 + 白色火花）"
                if best is None or stats["blue"] > best[0]:
                    best = (stats["blue"], stats["white"], x)
            print(f"  {name}: 变化区 x={x:4d} 宽={w:3d}px  "
                  f"蓝={stats['blue']:4d} 白={stats['white']:4d} "
                  f"琥珀={stats['amber']:3d} 灰={stats['grey']:4d}{marker}")
        if best:
            verdict.append(f"✓ {name}: 图标已正确显示（x={best[2]}，蓝={best[0]} 像素）")
        else:
            verdict.append(f"✗ {name}: 本应用的任务条目上没有我们的图标")

    print("\n[5] 结论")
    for line in verdict:
        print(f"  {line}")
    ok = sum(1 for v in verdict if v.startswith("✓"))
    print(f"\n  汇总：{ok}/{len(verdict)} 个面板已显示应用图标")

    print(f"\n截图已保存到 {OUT}（可直接查看 *_before/*_after.png）")
    app.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
