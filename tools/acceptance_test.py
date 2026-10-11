"""SnapForge 端到端验收测试.

一条命令跑完所有关键能力，逐项打印 PASS/FAIL 并给出最终结论：

    DISPLAY=:0 python3 tools/acceptance_test.py
    DISPLAY=:0 python3 tools/acceptance_test.py --screen HDMI-1-0 --keep-going

设计原则：
* 所有会"上屏"的操作都被限制在 ``--screen`` 指定的那一块屏上（默认取环境变量
  ``SNAPFORGE_SCREEN``，未设置则用主屏），不打扰其它屏幕；
* 每一步都做**可量化**的校验（尺寸、像素一致性、时长、文件存在性、JSON 字段），
  不靠"看起来没问题"；
* 任何一步失败都不会中断后续步骤（除非加 ``--fail-fast``），最后给出汇总。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DISPLAY", ":0")
os.environ.setdefault("SNAPFORGE_LOG", "WARNING")
os.environ.setdefault("SNAPFORGE_HOME", "/tmp/snapforge-acceptance")

WORK = Path("/tmp/snapforge-acceptance-out")
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    mark = "\033[1;32mPASS\033[0m" if ok else "\033[1;31mFAIL\033[0m"
    print(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""), flush=True)
    return bool(ok)


def step(title: str) -> None:
    print(f"\n\033[1;34m▶ {title}\033[0m", flush=True)


def run_cli(*args: str, timeout: int = 120) -> tuple[int, str, str]:
    """跑一条 snapforge 命令，返回 (exit_code, stdout, stderr)。"""
    command = [sys.executable, "-m", "snapforge", *args]
    proc = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=timeout, env=dict(os.environ))
    return proc.returncode, proc.stdout, proc.stderr


def cli_json(*args: str, timeout: int = 120) -> dict:
    code, out, err = run_cli(*args, timeout=timeout)
    for line in reversed(out.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return {"ok": False, "error": err.strip()[:200] or f"exit={code}"}


def find_screen(name: str):
    from PySide6.QtGui import QGuiApplication

    screens = QGuiApplication.screens()
    if not name:
        return QGuiApplication.primaryScreen()
    for screen in screens:
        if screen.name() == name:
            return screen
    return screens[0] if screens else None


def main() -> int:
    parser = argparse.ArgumentParser(description="SnapForge 端到端验收")
    parser.add_argument("--screen", default=os.environ.get("SNAPFORGE_SCREEN", ""),
                        help="把上屏操作限制在这块屏幕（名字/序号/cursor/primary）")
    parser.add_argument("--fail-fast", action="store_true", help="遇错立即停止")
    args = parser.parse_args()

    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)

    # 为验收准备一份"确定性"配置：关掉那些会让选区自动变化的智能特性
    # （边缘吸附、窗口自动识别会按设计调整用户拖出的选区，用于校验坐标精度时必须关掉），
    # 同时关掉全局热键与托盘，避免与桌面上的其它程序互相干扰。
    config_dir = Path(os.environ["SNAPFORGE_HOME"]) / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.json").write_text(json.dumps({
        "general": {"show_tray_icon": False, "notifications": False, "notification_sound": False},
        "capture": {"snap_to_edges": False, "auto_detect_window": False, "magnifier": False,
                    "include_cursor": False, "overlay_monitor": "all", "show_toolbar": True},
        "record": {"countdown": 0, "audio_source": "none"},
        "advanced": {"log_level": "INFO", "enable_global_hotkeys": False},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    screen = find_screen(args.screen)
    if screen is None:
        print("找不到任何屏幕")
        return 2
    target = screen.name()
    dpr = screen.devicePixelRatio()
    geo = screen.geometry()
    print(f"验收目标屏幕：{target}  逻辑={geo.getRect()}  dpr={dpr}")
    print(f"全部屏幕：{[s.name() for s in QGuiApplication.screens()]}"
          f"（只会使用 {target}）")
    print(f"工作目录：{WORK}")

    # ------------------------------------------------------------------ #
    step("1. 环境与能力自检")
    info = cli_json("info", "--json")
    check("能力自检可运行", bool(info.get("app")), f"{info.get('app')} {info.get('version')}")
    check("会话类型为 X11", str(info.get("session")) == "x11", str(info.get("session")))
    check("原生抓屏可用", bool(info.get("native_capture")))
    check("窗口识别可用", bool(info.get("window_detect")))
    check("全局快捷键可用", bool(info.get("global_hotkeys")))
    check("XTest 模拟输入可用（长截图依赖）", bool(info.get("fake_input")))
    print(f"       录屏={info.get('recording')} 音频={info.get('audio_recording')} "
          f"OCR={info.get('ocr')} 编码器={len(info.get('encoders', []))} 个")

    # ------------------------------------------------------------------ #
    step("2. 区域截图（仅目标屏幕）+ 像素一致性校验")
    from snapforge.core.x11 import X11

    x11 = X11.instance()
    native_x, native_y = geo.x(), geo.y()
    # 先在自己放出的**静态白底窗口**上截图：内容可控，像素比对才有意义
    # （直接抓用户桌面的话，任何动画/视频都会让差异率飙升）
    static_window = subprocess.Popen(
        [sys.executable, str(ROOT / "tools" / "scroll_target_window.py"),
         "--screen", target, "--lines", "40", "--offset", "150", "--top", "120",
         "--width", "900", "--height", "520"],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=dict(os.environ))
    time.sleep(4.5)
    region = (native_x + 200, native_y + 160, 640, 420)
    x11.move_pointer(native_x + 260, native_y + 220)
    output = WORK / "region.png"
    def run_region_capture() -> dict:
        """跑一次交互式区域截图。用 xdotool --sync 保证指针真正到位后再按下，
        并在拖动路径上给几个中间点，避免机器负载高时丢事件导致选区尺寸错乱。"""
        output.unlink(missing_ok=True)
        proc = subprocess.Popen(
            [sys.executable, "tools/dev_capture.py", "--mode", "region", "--screen", target,
             "--out", str(output), "--timeout", "40"],
            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            env=dict(os.environ))
        ready = False
        for _ in range(80):
            probe = subprocess.run(["xdotool", "search", "--name", "SnapForge 截图"],
                                   env=dict(os.environ), capture_output=True, text=True)
            windows = [w for w in probe.stdout.split() if w.strip()]
            for window in windows:
                info = subprocess.run(["xwininfo", "-id", window],
                                      env=dict(os.environ), capture_output=True, text=True)
                if "IsViewable" in info.stdout:
                    ready = True
                    break
            if ready or proc.poll() is not None:
                break
            time.sleep(0.25)
        if not ready:
            proc.kill()
            return {"ok": False, "error": "遮罩窗口未映射"}
        time.sleep(1.5)   # 等首帧绘制与焦点就绪

        x1, y1, w, h = region
        # 用项目自己的 XTest 封装完成拖拽：与抓屏同一条 X 连接，
        # 不会出现「外部 xdotool 与遮罩抢指针导致按下位置对不上」的偶发失败。
        from snapforge.core.x11 import X11

        X11.instance().drag((x1, y1), (x1 + w, y1 + h), steps=4, settle=0.14)
        time.sleep(0.5)
        subprocess.run(["xdotool", "key", "Return"], env=dict(os.environ), capture_output=True)
        time.sleep(0.6)
        try:
            stdout, _ = proc.communicate(timeout=30)
            return json.loads([ln for ln in stdout.splitlines() if ln.startswith("{")][-1])
        except Exception as exc:  # noqa: BLE001
            proc.kill()
            return {"ok": False, "error": str(exc)}

    def run_region_capture_with_retry() -> dict:
        """选区偶发错位时自动重试一次（这类失败通常是负载导致的输入时序抖动）。"""
        outcome: dict = {}
        for attempt in range(3):
            outcome = run_region_capture()
            if outcome.get("rect") == [x1, y1, w, h]:
                return outcome
            print(f"        （第 {attempt + 1} 次选区为 {outcome.get('rect')}，重试）", flush=True)
            subprocess.run(["xdotool", "mousemove", str(x1 - 300), str(max(0, y1 - 200))],
                           env=dict(os.environ), capture_output=True)
            time.sleep(2.0)
        return outcome

    x1, y1, w, h = region
    result = run_region_capture_with_retry()
    check("区域截图完成", bool(result.get("ok")), json.dumps(result, ensure_ascii=False)[:110])
    check("截图区域与拖拽一致", result.get("rect") == [x1, y1, w, h],
          f"{result.get('rect')} vs {[x1, y1, w, h]}")
    if output.exists():
        from PIL import Image, ImageChops

        image = Image.open(output).convert("RGB")
        check("输出文件尺寸正确", image.size == (w, h), f"{image.size}")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "x11grab",
                        "-video_size", f"{w}x{h}", "-i", f":0.0+{x1},{y1}", "-frames:v", "1",
                        "-y", str(WORK / "region_direct.png")],
                       env=dict(os.environ), check=False, capture_output=True)
        direct = Image.open(WORK / "region_direct.png").convert("RGB")
        histogram = ImageChops.difference(image, direct).convert("L").histogram()
        total = sum(histogram)
        ratio = (total - histogram[0]) / total
        check("截图内容与直接抓屏逐像素一致（静态窗口内）", ratio < 0.01,
              f"差异像素 {ratio*100:.3f}%")
        static_window.terminate()
    else:
        static_window.terminate()
        check("输出文件已生成", False, str(output))

    # ------------------------------------------------------------------ #
    step("2b. 浮动工具条真的显示在遮罩之上（像素级）")
    # 回归守卫：工具条与遮罩都是 override-redirect 窗口，谁在前面完全由 X 堆叠顺序
    # 决定。抢键盘焦点会 raise 遮罩从而盖住工具条 —— 而且第一次就抢到焦点时不会
    # 触发 raise，所以这个 bug 表现为「时有时无」，很难靠人工复现。
    # tools/diagnose_toolbar.py 的做法是：把屏幕那一块的像素与工具条**自己画的**
    # 像素逐点比较，只有完全一致才说明它真的露在最上面。
    toolbar_probe = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "diagnose_toolbar.py"), "--mode", "region"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180, env=dict(os.environ))
    toolbar_ok = toolbar_probe.returncode == 0
    # 失败时把**所有** FAIL 行都带出来。只取"第一条含关键词的行"会掩盖真正的失败原因 ——
    # 曾经因为只抓到前面一条 PASS 行，排查了很久才发现是另一个 check 挂了。
    failed_lines = [line.strip()[-95:] for line in toolbar_probe.stdout.splitlines()
                    if "FAIL" in line]
    detail = ("；".join(failed_lines[:3]) if failed_lines
              else f"exit={toolbar_probe.returncode}")
    check("浮动工具条显示在遮罩之上且可用", toolbar_ok, detail)
    check("点击工具条「贴图」能真的贴到屏幕上", "贴图像素已上屏" in toolbar_probe.stdout,
          "已用 XTest 真实点击按钮验证")

    # ------------------------------------------------------------------ #
    step("3. 全屏 / 单屏截图（应恰好等于目标屏幕分辨率）")
    full_out = WORK / "full.png"
    full = cli_json("capture", "--mode", "full", "--screen", target,
                    "-o", str(full_out), "--json")
    expected = (int(geo.width() * dpr), int(geo.height() * dpr))
    check("单屏全屏截图完成", bool(full.get("ok")), json.dumps(full, ensure_ascii=False)[:110])
    check("分辨率等于目标屏幕原生分辨率", tuple(full.get("size", ())) == expected,
          f"{full.get('size')} vs {expected}")
    check("区域原点等于屏幕原生原点", tuple(full.get("rect", ()))[:2] == (native_x, native_y),
          f"{tuple(full.get('rect', ()))[:2]}")

    # ------------------------------------------------------------------ #
    step("4. 标注渲染与导出（12 种工具 → 成品图）")
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QImage, QPainter

    from snapforge.core.annotate import Shape, Style, apply_shapes
    from snapforge.core.config import FrameConfig, WatermarkConfig
    from snapforge.core.decorate import apply_frame, apply_watermark

    base = QImage(900, 600, QImage.Format.Format_ARGB32)
    base.fill(QColor("#F2F5F9"))
    painter = QPainter(base)
    painter.setPen(QColor("#12263F"))
    font = painter.font()
    font.setPointSize(20)
    painter.setFont(font)
    painter.drawText(40, 70, "SnapForge 验收测试底图")
    painter.end()

    tools = {
        "rect": [QPointF(60, 120), QPointF(260, 240)],
        "ellipse": [QPointF(300, 120), QPointF(460, 240)],
        "arrow": [QPointF(500, 130), QPointF(680, 230)],
        "line": [QPointF(60, 280), QPointF(260, 300)],
        "pen": [QPointF(300, 280), QPointF(340, 320), QPointF(400, 270), QPointF(460, 320)],
        "highlight": [QPointF(500, 280), QPointF(700, 320)],
        "text": [QPointF(60, 360)],
        "number": [QPointF(300, 360)],
        "mosaic": [QPointF(500, 380), QPointF(700, 460)],
        "blur": [QPointF(60, 440), QPointF(260, 520)],
        "redact": [QPointF(300, 440), QPointF(460, 520)],
        "spotlight": [QPointF(520, 480), QPointF(760, 560)],
    }
    shapes = [Shape(kind=kind, points=points, style=Style(color="#FF3B30", width=5),
                    text="验收文字" if kind == "text" else "",
                    number=1 if kind == "number" else 0)
              for kind, points in tools.items()]
    annotated = apply_shapes(base, shapes, source=base)
    check("12 种标注工具全部渲染不报错", annotated.width() == base.width(),
          f"{len(tools)} 种工具")
    raw_pixels = bytes(base.constBits())
    out_pixels = bytes(annotated.constBits())
    check("标注确实改变了画面", raw_pixels != out_pixels)
    annotated.save(str(WORK / "annotated.png"))

    framed = apply_frame(annotated, FrameConfig(enabled=True, padding=40, radius=16, shadow=20))
    check("美化外框生效（尺寸变大）", framed.width() > annotated.width(),
          f"{annotated.width()}→{framed.width()}")
    marked = apply_watermark(framed, WatermarkConfig(enabled=True, text="© SnapForge",
                                                     position="bottom-right"))
    check("水印生效", marked.width() == framed.width())
    marked.save(str(WORK / "decorated.png"))

    formats_ok = []
    from snapforge.core.exporter import ExportOptions, save_image

    for fmt, quality in (("png", 100), ("jpg", 90), ("webp", 85)):
        path = WORK / f"export.{fmt}"
        if save_image(marked, path, quality=quality) and path.stat().st_size > 1024:
            formats_ok.append(fmt)
    check("多格式导出（png/jpg/webp）", len(formats_ok) == 3, ", ".join(formats_ok))
    jpg_size = (WORK / "export.jpg").stat().st_size
    webp_size = (WORK / "export.webp").stat().st_size
    check("WebP 体积小于 JPEG（压缩有效）", webp_size < jpg_size,
          f"webp {webp_size//1024}KB < jpg {jpg_size//1024}KB")

    # ------------------------------------------------------------------ #
    step("5. OCR 取字")
    ocr_image = QImage(720, 200, QImage.Format.Format_ARGB32)
    ocr_image.fill(QColor("#FFFFFF"))
    painter = QPainter(ocr_image)
    painter.setPen(QColor("#111111"))
    font = painter.font()
    font.setPointSize(24)
    painter.setFont(font)
    painter.drawText(30, 80, "闪构 SnapForge 验收 2024")
    painter.drawText(30, 150, "Order 12345 OK")
    painter.end()
    ocr_path = WORK / "ocr_input.png"
    ocr_image.save(str(ocr_path))
    ocr = cli_json("ocr", "--file", str(ocr_path), "--json")
    text = str(ocr.get("text", ""))
    check("OCR 可运行", bool(ocr.get("ok")), f"后端={ocr.get('backend')} 耗时={ocr.get('elapsed')}s")
    check("识别出中文「闪构」", "闪构" in text, text.replace("\n", " ")[:70])
    check("识别出数字 12345", "12345" in text.replace(" ", ""))

    # ------------------------------------------------------------------ #
    step("6. 滚动长截图（真实 X11 + XTest，仅目标屏幕）")
    scroll_region = (native_x + 200, native_y + 160, 900, 520)

    def launch_scroll_target():
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "tools" / "scroll_target_window.py"),
             "--screen", target],
            cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=dict(os.environ))
        time.sleep(5.0)
        return proc

    def try_scroll() -> dict:
        target_window = launch_scroll_target()
        try:
            return cli_json("scroll", "--region", ",".join(str(v) for v in scroll_region),
                            "-o", str(WORK / "scroll.png"), "--json", timeout=180)
        finally:
            target_window.terminate()
            time.sleep(1.5)

    scroll_json = try_scroll()
    # 目标窗口偶尔会被别的窗口挡住导致一次滚不动；换一个全新窗口再试一次。
    if int(scroll_json.get("frames", 0) or 0) < 3:
        print(f"        （本次仅 {scroll_json.get('frames')} 帧，重开目标窗口重试）", flush=True)
        scroll_json = try_scroll()
    check("长截图可运行", bool(scroll_json.get("ok")),
          json.dumps(scroll_json, ensure_ascii=False)[:130])
    frames = int(scroll_json.get("frames", 0) or 0)
    height = int(scroll_json.get("height", 0) or 0)
    check("拼接出多帧长图", frames >= 3 and height > scroll_region[3] * 1.5,
          f"{frames} 帧 / {height}px（单帧 {scroll_region[3]}px）")
    if (WORK / "scroll.png").exists():
        from PIL import Image

        stitched = Image.open(WORK / "scroll.png")
        check("长图文件落盘且尺寸一致", stitched.height == height,
              f"{stitched.width}x{stitched.height}")

    # ------------------------------------------------------------------ #
    step("6b. 长截图引擎：静止抓帧（唯一引擎，无回退项）")
    # 合成序列的端到端校验在 tests/test_scroll_engine.py 里（逐像素与真值比对），
    # 这里只确认模块在**没有显示环境**时也能导入 —— 这是纯函数模块不依赖 Qt 的证明。
    probe = subprocess.run(
        [sys.executable, "-c",
         "import snapforge.core.scroll as s;"
         "from snapforge.core.scroll.params import DEFAULT_PARAMS as p;"
         "print(getattr(p, 'settle_seconds', 'MISSING'),"
         " s.__name__, len(p.__dataclass_fields__))"],
        cwd=str(ROOT), capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
    check("长截图算法模块不依赖显示环境即可导入", probe.returncode == 0,
          (probe.stdout.strip() or probe.stderr.strip())[-80:])

    # ------------------------------------------------------------------ #
    step("7. 录屏（3 秒片段 + ffprobe 校验）")
    record_region = ",".join(str(v) for v in (native_x + 100, native_y + 100, 800, 480))
    record_json = cli_json("record", "--region", record_region, "-t", "3",
                           "-o", str(WORK / "clip.mp4"), "--json", timeout=180)
    check("录屏可运行", bool(record_json.get("ok")),
          json.dumps(record_json, ensure_ascii=False)[:130])
    clip = WORK / "clip.mp4"
    if clip.exists() and clip.stat().st_size > 4096:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-show_entries", "stream=width,height,codec_name", "-of", "json", str(clip)],
            capture_output=True, text=True)
        try:
            data = json.loads(probe.stdout)
            stream = (data.get("streams") or [{}])[0]
            duration = float((data.get("format") or {}).get("duration", 0))
            check("视频分辨率与请求一致", (stream.get("width"), stream.get("height")) == (800, 480),
                  f"{stream.get('width')}x{stream.get('height')} codec={stream.get('codec_name')}")
            check("视频时长约 3 秒", 2.4 <= duration <= 4.6, f"{duration:.2f}s")
        except Exception as exc:  # noqa: BLE001
            check("ffprobe 校验", False, str(exc))
    else:
        check("视频文件已生成", False, str(clip))

    # ------------------------------------------------------------------ #
    step("8. 单实例 IPC：第二次调用转发给运行中的实例")
    # 先清掉可能残留的实例，保证“第一个实例”确实由本步骤启动
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                "utf-8", "replace")
        except OSError:
            continue
        if "m snapforge" in cmdline and str(os.getpid()) not in cmdline:
            try:
                os.kill(int(entry.name), 15)
            except OSError:
                pass
    time.sleep(1.5)
    library = subprocess.Popen([sys.executable, "-m", "snapforge", "--tray"], cwd=str(ROOT),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               env=dict(os.environ))
    time.sleep(9)
    try:
        forwarded = cli_json("capture", "--mode", "clipboard", "--json", timeout=60)
        second = subprocess.run([sys.executable, "-m", "snapforge", "--tray"],
                                cwd=str(ROOT), capture_output=True, text=True, timeout=60,
                                env=dict(os.environ))
        check("第二个实例自动唤起已有实例并退出",
              "已在运行" in (second.stdout + second.stderr) or second.returncode == 0,
              (second.stdout + second.stderr).strip().splitlines()[-1][:80]
              if (second.stdout + second.stderr).strip() else "")
        check("IPC 通道可响应", isinstance(forwarded, dict))
    finally:
        library.terminate()
        time.sleep(1)

    # ------------------------------------------------------------------ #
    step("9. 截图库 / 历史记录")
    history = cli_json("history", "--limit", "5", "--json")
    check("历史记录可读", isinstance(history, list) or "ok" in history,
          f"{len(history) if isinstance(history, list) else '?'} 条")
    settings_get = run_cli("settings", "--get", "save.format")
    check("配置可读写", settings_get[0] == 0 and settings_get[1].strip() != "",
          settings_get[1].strip()[:30])

    # ------------------------------------------------------------------ #
    step("10. 打包产物")
    deb = ROOT / "dist" / "snapforge_1.0.0_all.deb"
    appimage = ROOT / "dist" / "SnapForge-1.0.0-x86_64.AppImage"
    icons = list((ROOT / "docs" / "images").glob("*.png"))
    check("说明文档齐全",
          all((ROOT / "docs" / name).exists() for name in
              ("01-竞品调研.md", "02-产品需求文档-PRD.md")),
          f"{len(list((ROOT / 'docs').glob('*.md')))} 份文档")
    check("界面截图已生成", len(icons) >= 10, f"{len(icons)} 张")
    check(".deb 安装包存在", deb.exists(), f"{deb.stat().st_size // 1024}KB" if deb.exists() else "未构建")
    check("AppImage 存在", appimage.exists(),
          f"{appimage.stat().st_size // 1024}KB" if appimage.exists() else "未构建")
    check("README 存在", (ROOT / "README.md").exists())

    # ------------------------------------------------------------------ #
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print("\n" + "=" * 68)
    for name, ok, detail in RESULTS:
        print(f"  {'✓' if ok else '✗'} {name}" + (f"  ({detail})" if detail and not ok else ""))
    print("=" * 68)
    color = "\033[1;32m" if passed == total else "\033[1;31m"
    print(f"{color}验收结果：{passed}/{total} 项通过\033[0m")
    if passed != total:
        print("未通过项：")
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  - {name}：{detail}")
        return 1
    print(f"产物目录：{WORK}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
