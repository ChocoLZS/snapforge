"""命令行接口：让 SnapForge 可以被脚本、快捷键、其它程序自由调用.

示例::

    snapforge capture --mode region --copy
    snapforge capture --mode full --output ~/shot.png --json
    snapforge ocr --clipboard --json
    snapforge record --duration 10 --output /tmp/demo.mp4
    snapforge history --limit 5
    snapforge settings --set general.theme=light
    snapforge info
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path

from . import __app_name__, __app_name_zh__, __tagline__, __version__
from .core.log import get_logger, setup_logging

log = get_logger(__name__)

__all__ = ["build_parser", "main", "run"]

CAPTURE_MODES = ("region", "window", "full", "monitor", "repeat", "clipboard")
AUDIO_SOURCES = ("none", "system", "mic", "both")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="snapforge",
        description=f"{__app_name_zh__} {__app_name__} v{__version__} —— {__tagline__}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="无子命令时在后台启动图形界面，初始化后释放终端。",
    )
    parser.add_argument("-V", "--version", action="version",
                        version=f"{__app_name__} {__version__}")
    parser.add_argument("--foreground", action="store_true", help="前台运行图形界面，保留终端日志")
    parser.add_argument("--tray", action="store_true", help="启动后仅驻留托盘，不显示主窗口")
    parser.add_argument("--show", action="store_true", help="启动时显示截图库主窗口")
    parser.add_argument("--install-desktop", action="store_true",
                        help="安装桌面项与图标（修复任务栏/应用菜单图标不显示），装完即退出")
    parser.add_argument("--uninstall-desktop", action="store_true",
                        help="移除桌面项与图标，装完即退出")
    parser.add_argument("--settings", action="store_true", help="启动后直接打开设置窗口")
    parser.add_argument("--log", default=None, choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                        help="日志级别")
    subparsers = parser.add_subparsers(dest="command")

    capture = subparsers.add_parser("capture", help="截图")
    capture.add_argument("-m", "--mode", default="region", choices=CAPTURE_MODES,
                         help="截图模式（默认 region，可用遮罩交互选择）")
    capture.add_argument("-o", "--output", help="保存到指定路径（留空则按设置自动命名）")
    capture.add_argument("-d", "--delay", type=int, default=0, help="延时秒数")
    capture.add_argument("--monitor", type=int, default=0, help="指定显示器索引（mode=monitor）")
    capture.add_argument("--region", help="直接抓取指定区域，格式 x,y,w,h（不需要交互）")
    capture.add_argument("--copy", action="store_true", help="复制到剪贴板")
    capture.add_argument("--pin", action="store_true", help="贴到屏幕")
    capture.add_argument("--edit", action="store_true", help="打开编辑器")
    capture.add_argument("--no-save", action="store_true", help="不写入文件")
    capture.add_argument("--screen", default="",
                         help="限定要覆盖的屏幕：all / cursor / primary / 屏幕名（如 HDMI-1-0）")
    capture.add_argument("--json", action="store_true", help="以 JSON 输出结果")

    record = subparsers.add_parser("record", help="录屏")
    record.add_argument("-o", "--output", help="输出文件（含扩展名）")
    record.add_argument("-t", "--duration", type=int, default=0, help="录制秒数（0 为手动停止）")
    record.add_argument("--region", help="录制区域 x,y,w,h（默认全屏）")
    record.add_argument("--fps", type=int, default=0, help="帧率（默认取设置）")
    record.add_argument("--audio", default="", choices=["", *AUDIO_SOURCES], help="音源")
    record.add_argument("--format", default="", choices=["", "mp4", "mkv", "webm", "gif"],
                        help="容器格式")
    record.add_argument("--pick-region", action="store_true",
                        help="先用遮罩交互选择区域，再开始录制")
    record.add_argument("--screen", default="", help="区域选择时限定屏幕（all/cursor/primary/屏幕名）")
    record.add_argument("--json", action="store_true", help="以 JSON 输出结果")

    ocr = subparsers.add_parser("ocr", help="文字识别")
    ocr.add_argument("-f", "--file", help="识别指定图片文件")
    ocr.add_argument("--clipboard", action="store_true", help="识别剪贴板中的图片")
    ocr.add_argument("--region", help="先截取区域再识别，格式 x,y,w,h")
    ocr.add_argument("--lang", default="", help="识别语言，如 chi_sim+eng")
    ocr.add_argument("--backend", default="",
                     help="指定后端 vlm / rapidocr / tesseract（默认按配置的 auto）")
    ocr.add_argument("--markdown", action="store_true",
                     help="输出 Markdown（只有 vlm 后端能真正还原版面结构）")
    ocr.add_argument("--plain", action="store_true", help="强制输出纯文本（覆盖 --markdown）")
    ocr.add_argument("--no-preprocess", action="store_true", help="关闭图像增强")
    ocr.add_argument("--pick-region", action="store_true",
                     help="先用遮罩交互选择区域，再识别其中的文字")
    ocr.add_argument("--screen", default="", help="区域选择时限定屏幕（all/cursor/primary/屏幕名）")
    ocr.add_argument("--json", action="store_true", help="以 JSON 输出结果")

    scroll = subparsers.add_parser("scroll", help="滚动长截图")
    scroll.add_argument("--region", help="滚动区域 x,y,w,h（与 --region-picker 二选一）")
    scroll.add_argument("-o", "--output", help="输出 PNG 路径")
    scroll.add_argument("--region-picker", action="store_true",
                        help="先用遮罩交互选择区域，再开始滚动拼接")
    scroll.add_argument("--screen", default="", help="区域选择时限定屏幕（all/cursor/primary/屏幕名）")
    scroll.add_argument("--json", action="store_true", help="以 JSON 输出结果")

    pin = subparsers.add_parser("pin", help="把图片贴到屏幕")
    pin.add_argument("-f", "--file", help="图片文件（默认读取剪贴板）")
    pin.add_argument("--clipboard", action="store_true", help="从剪贴板贴图")

    history = subparsers.add_parser("history", help="查看历史记录")
    history.add_argument("-l", "--limit", type=int, default=20, help="显示条数")
    history.add_argument("--search", default="", help="搜索关键字")
    history.add_argument("--json", action="store_true", help="以 JSON 输出")
    history.add_argument("--clear", action="store_true", help="清空非收藏记录")

    settings = subparsers.add_parser("settings", help="读写配置")
    settings.add_argument("--get", metavar="KEY", help="读取配置项，如 save.format")
    settings.add_argument("--set", metavar="KEY=VALUE", action="append", default=[],
                          help="修改配置项，可重复")
    settings.add_argument("--json", action="store_true", help="以 JSON 输出全部配置")
    settings.add_argument("--path", action="store_true", help="显示配置文件路径")

    info = subparsers.add_parser("info", help="显示环境与能力自检")
    info.add_argument("--json", action="store_true", help="以 JSON 输出")
    subparsers.add_parser("version", help="显示版本")

    quit_parser = subparsers.add_parser("quit", help="让正在运行的实例退出（托盘常驻时很有用）")
    quit_parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    return parser


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #
def _parse_region(value: str) -> tuple[int, int, int, int] | None:
    try:
        parts = [int(float(part)) for part in value.replace(" ", "").split(",")]
    except ValueError:
        return None
    if len(parts) != 4:
        return None
    x, y, width, height = parts
    if width <= 0 or height <= 0:
        return None
    return (x, y, width, height)


def _print(payload: dict, as_json: bool, human: str = "") -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    elif human:
        print(human)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def _require_qt(argv: list[str]):
    """按需创建 QApplication（无 DISPLAY 时给出清晰提示）。"""

    from PySide6.QtWidgets import QApplication

    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        print("错误：当前环境没有图形显示（DISPLAY/WAYLAND_DISPLAY 未设置）", file=sys.stderr)
        return None
    return QApplication.instance() or QApplication(argv)


def _resolve_monitors(monitors: list, request: str) -> list:
    """按 ``--screen`` 的语义挑选屏幕（all/cursor/primary/名字/序号）。"""
    request = (request or "").strip()
    if not monitors or not request or request.lower() == "all":
        return list(monitors)
    lowered = request.lower()
    if lowered == "primary":
        return [m for m in monitors if getattr(m, "primary", False)] or [monitors[0]]
    if lowered == "cursor":
        from .core.x11 import X11

        try:
            px, py = X11.instance().cursor_pos()
        except Exception:  # noqa: BLE001
            return [monitors[0]]
        for monitor in monitors:
            if (monitor.x <= px < monitor.x + monitor.width
                    and monitor.y <= py < monitor.y + monitor.height):
                return [monitor]
        return [monitors[0]]
    wanted = [part.strip().lower() for part in request.split(",") if part.strip()]
    selected = [m for m in monitors
                if m.name.lower() in wanted or str(m.index) in wanted]
    return selected or list(monitors)


def _capture_direct(mode: str, args: argparse.Namespace):
    """无需交互的抓屏（full / monitor / window / 指定 region）。"""
    from .core.capture import CaptureManager

    manager = CaptureManager()
    requested_screen = getattr(args, "screen", "") or ""
    if args.region:
        region = _parse_region(args.region)
        if region is None:
            print("错误：--region 需要形如 x,y,w,h 的格式", file=sys.stderr)
            return None
        return manager.grab_region(region)
    if mode == "monitor":
        monitors = manager.monitors
        if not monitors:
            print("错误：未检测到显示器", file=sys.stderr)
            return None
        index = max(0, min(args.monitor, len(monitors) - 1))
        return manager.grab_monitor(monitors[index])
    if mode == "window":
        return manager.grab_active_window()
    # full / 其它：若用 --screen 限定了屏幕，只抓这些屏幕的并集
    selected = _resolve_monitors(manager.monitors, requested_screen)
    if selected and len(selected) < len(manager.monitors):
        left = min(m.x for m in selected)
        top = min(m.y for m in selected)
        right = max(m.x + m.width for m in selected)
        bottom = max(m.y + m.height for m in selected)
        return manager.grab_region((left, top, right - left, bottom - top))
    return manager.grab_virtual()


# --------------------------------------------------------------------------- #
# 子命令实现
# --------------------------------------------------------------------------- #
def _forward_capture(args: argparse.Namespace) -> dict | None:
    """把交互式截图请求转发给托盘实例；没有实例时返回 None。"""
    from .core.ipc import send_to_running_instance

    return send_to_running_instance({
        "command": "capture",
        "mode": args.mode,
        "delay": args.delay,
        "output": args.output,
        "copy": args.copy,
        "pin": args.pin,
        "edit": args.edit,
        "no_save": args.no_save,
        "screen": getattr(args, "screen", ""),
        "wait": True,
    })


def _delegate_or_none(command: str, **payload: object) -> dict | None:
    from .core.ipc import send_to_running_instance

    return send_to_running_instance({"command": command, "wait": True, **payload})


def _interactive_flow(kind: str, args: argparse.Namespace) -> int:
    """区域选择类流程：连续滚动长截图 / 区域录屏 / 区域取字。

    优先把请求转发给已在托盘常驻的实例（保持单实例语义），没有实例时本地起一个。
    """
    commands = {"scroll": "scroll_capture", "record": "record_region", "ocr": "ocr_region"}
    command = commands[kind]
    delegated = _delegate_or_none(command, screen=getattr(args, "screen", ""))
    if delegated is not None:
        _print(delegated, getattr(args, "json", False),
               "已交给正在运行的 SnapForge 实例处理" if delegated.get("ok") else "转发失败")
        return 0 if delegated.get("ok") else 1

    application = _require_qt(sys.argv)
    if application is None:
        return 3
    from .app import create_app

    application, app = create_app(sys.argv)
    screens = getattr(args, "screen", "") or None
    if kind == "scroll":
        app._pending_screens = screens  # noqa: SLF001
        app.capture_scroll()
    elif kind == "record":
        app._pending_screens = screens  # noqa: SLF001
        app.record_region()
    else:
        app._pending_screens = screens  # noqa: SLF001
        app.ocr_region()
    return application.exec()


def _cmd_capture(args: argparse.Namespace) -> int:
    from .core.capture import Capture
    from .core.clipboard import clipboard_image, set_clipboard_image
    from .core.config import Settings
    from .core.exporter import ExportOptions, export_image

    settings = Settings().load()
    if args.mode == "clipboard":
        image = clipboard_image()
        if image.isNull():
            print("错误：剪贴板里没有图片", file=sys.stderr)
            return 2
        capture = Capture(image=image, kind="import")
    elif args.mode == "region" and not args.region:
        # 需要交互遮罩：优先转发给已在运行的实例，否则本地启动
        application = _require_qt(sys.argv)
        if application is None:
            return 3
        forwarded = _forward_capture(args)
        if forwarded is not None:
            ok = bool(forwarded.get("ok"))
            _print(forwarded, args.json,
                   forwarded.get("path") or ("已取消" if not ok else ""))
            return 0 if ok else 1
        from .app import create_app

        application, app = create_app(sys.argv)
        state: dict[str, object] = {}

        def on_finished(capture, action) -> None:  # type: ignore[no-untyped-def]
            state["capture"] = capture
            state["action"] = action
            if capture is not None and args.output:
                from .core.exporter import save_image

                save_image(capture.image, args.output)
            application.quit()

        app.capture_finished.connect(on_finished)
        app._ensure_overlay("region", delay=args.delay)  # noqa: SLF001
        application.exec()
        capture = state.get("capture")  # type: ignore[assignment]
        if capture is None:
            _print({"ok": False, "reason": "cancelled"}, args.json, "已取消")
            return 1
    else:
        # 即使不做交互也要建 QApplication：显示器枚举依赖 QGuiApplication.screens()
        if _require_qt(sys.argv) is None:
            return 3
        capture = _capture_direct(args.mode, args)
        if capture is None or capture.image.isNull():
            print("错误：抓屏失败", file=sys.stderr)
            return 4

    saved: str | None = None
    if not args.no_save:
        options = ExportOptions(format=settings.save.format,
                                quality=settings.save.jpeg_quality,
                                copy_to_clipboard=False)
        path = export_image(capture.image, options, settings, path=args.output)
        saved = str(path) if path else None
        if path is None and args.output:
            print(f"错误：无法写入 {args.output}", file=sys.stderr)
            return 5
    if args.copy or (not args.no_save and settings.save.copy_path_after_save and args.output is None):
        set_clipboard_image(capture.image, path=Path(saved) if saved else None)

    payload = {
        "ok": True,
        "path": saved,
        "size": [capture.width, capture.height],
        "rect": list(capture.rect),
        "kind": capture.kind,
        "window": (capture.window.title if capture.window else None),
    }
    human = saved or f"{capture.width}×{capture.height}"
    _print(payload, args.json, human)

    if args.pin or args.edit:
        command = "pin_clipboard" if args.pin else None
        if command:
            delegated = _delegate_or_none(command)
            if delegated is not None:
                return 0
        application = _require_qt(sys.argv)
        if application is None:
            return 3
        from .app import create_app

        application, app = create_app(sys.argv)
        if args.pin:
            app.pin_manager.create_capture(capture)
        if args.edit:
            app.open_editor(capture)
        application.exec()
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    if getattr(args, "pick_region", False):
        return _interactive_flow("record", args)
    from .core.config import Settings
    from .core.platform import detect_capabilities
    from .core.recorder import RecordingOptions, ScreenRecorder

    if not ScreenRecorder.available():
        print("错误：未找到 ffmpeg，无法录屏（sudo apt install ffmpeg）", file=sys.stderr)
        return 2
    settings = Settings().load()
    record = settings.record
    region = _parse_region(args.region) if args.region else None
    from .core.recorder import apply_quality_preset

    preset_fields = apply_quality_preset(record)
    options = RecordingOptions(
        rect=region,
        output_path=Path(args.output) if args.output else None,
        fps=args.fps or record.fps,
        format=args.format or record.format,
        crf=int(preset_fields.get("crf", record.crf)),
        preset=str(preset_fields.get("preset", record.preset)),
        encoder=record.encoder,
        capture_cursor=record.capture_cursor,
        audio_source=args.audio or record.audio_source,
        audio_system_device=record.audio_system_device,
        audio_mic_device=record.audio_mic_device,
        audio_bitrate=record.audio_bitrate,
        gif_fps=int(preset_fields.get("gif_fps", record.gif_fps)),
        gif_width=int(preset_fields.get("gif_width", record.gif_width)),
        max_duration=args.duration or record.max_duration,
        extra_args=record.extra_args,
    )
    application = _require_qt(sys.argv)
    if application is None:
        return 3
    from PySide6.QtCore import QTimer

    recorder = ScreenRecorder(settings, detect_capabilities())
    state: dict[str, object] = {}

    def on_stopped(path: str, seconds: float) -> None:
        state.update({"path": path, "seconds": seconds})
        application.quit()

    def on_failed(message: str) -> None:
        state.update({"error": message})
        application.quit()

    recorder.stopped.connect(on_stopped)
    recorder.failed.connect(on_failed)
    if not recorder.start(options):
        print("错误：录制启动失败，请查看日志", file=sys.stderr)
        return 4
    duration = args.duration or record.max_duration
    if duration <= 0:
        print("提示：按 Ctrl+C 停止录制", file=sys.stderr)
        QTimer.singleShot(3600 * 1000, lambda: recorder.stop())
    application.exec()
    if "error" in state:
        print(f"错误：{state['error']}", file=sys.stderr)
        return 5
    payload = {"ok": True, "path": state.get("path"), "seconds": round(float(state.get("seconds", 0)), 2)}
    _print(payload, args.json, str(state.get("path", "")))
    return 0


def _cmd_ocr(args: argparse.Namespace) -> int:
    if getattr(args, "pick_region", False):
        return _interactive_flow("ocr", args)
    from .core.config import Settings

    settings = Settings().load()
    application = _require_qt(sys.argv)
    if application is None:
        return 3
    from PySide6.QtGui import QImage

    from .core import ocr as ocr_module
    from .core.clipboard import clipboard_image, set_clipboard_text

    if not ocr_module.is_available():
        print("错误：未检测到可用的 OCR 引擎。\n"
              "      推荐：pip install rapidocr-onnxruntime\n"
              "      或：  sudo apt install tesseract-ocr tesseract-ocr-chi-sim",
              file=sys.stderr)
        return 2
    image = QImage()
    if args.file:
        image = QImage(args.file)
        if image.isNull():
            print(f"错误：无法读取图片 {args.file}", file=sys.stderr)
            return 4
    elif args.clipboard:
        image = clipboard_image()
    elif args.region:
        from .core.capture import CaptureManager

        region = _parse_region(args.region)
        if region is None:
            print("错误：--region 需要形如 x,y,w,h 的格式", file=sys.stderr)
            return 4
        capture = CaptureManager().grab_region(region)
        image = capture.image if capture else QImage()
    else:
        print("错误：请指定 --file、--clipboard、--region 或 --pick-region", file=sys.stderr)
        return 4
    if image.isNull():
        print("错误：没有可识别的图像", file=sys.stderr)
        return 4

    # CLI 的 --markdown / --plain 要覆盖配置：脚本化场景下配置文件不该拖后腿
    if getattr(args, "plain", False):
        settings.ocr.output_markdown = False
    elif getattr(args, "markdown", False):
        settings.ocr.output_markdown = True
        # 想要 Markdown 结构就必须用能理解版面的后端。用户没显式指定后端时，
        # 自动改用 VLM —— 否则本地 OCR 只能给出没有结构的纯文本，
        # --markdown 就成了一个静默无效的开关。
        if not args.backend and settings.ocr.backend in ("", "auto"):
            settings.ocr.backend = "vlm"

    result = ocr_module.recognize(
        image,
        languages=args.lang or settings.ocr.languages,
        backend=args.backend or settings.ocr.backend,
        preprocess=not args.no_preprocess,
        config=settings.ocr,
    )
    if result.error:
        print(f"错误：{result.error}", file=sys.stderr)
        return 5
    if getattr(result, "note", ""):
        print(f"提示：{result.note}", file=sys.stderr)
    if result.text and settings.ocr.auto_copy:
        set_clipboard_text(result.text)
    payload = {"ok": True, "text": result.text, "backend": result.backend,
               "elapsed": round(result.elapsed, 3), "lines": len(result.lines)}
    _print(payload, args.json, result.text)
    return 0


def _cmd_scroll(args: argparse.Namespace) -> int:
    if getattr(args, "region_picker", False):
        return _interactive_flow("scroll", args)
    if not args.region:
        print("错误：请用 --region x,y,w,h 指定区域，或用 --region-picker 交互选择",
              file=sys.stderr)
        return 2
    region = _parse_region(args.region)
    if region is None:
        print("错误：--region 需要形如 x,y,w,h 的格式", file=sys.stderr)
        return 4
    application = _require_qt(sys.argv)
    if application is None:
        return 3
    from PySide6.QtCore import QObject, Signal

    from .core.exporter import save_image
    from .core.scroll.session import ScrollSession

    session = ScrollSession(region, dpr=1.0, origin=(0, 0))
    state: dict[str, object] = {}

    class _Bridge(QObject):
        finished = Signal(object)
        failed = Signal(str)

        def __init__(self) -> None:
            super().__init__()
            session.finished.connect(self._on_done)

        def _on_done(self, document) -> None:  # noqa: ANN001
            if document is not None and getattr(document, "ok", False):
                image = ScrollSession.to_qimage(document)
                if not image.isNull():
                    self.finished.emit(image)
                    return
            self.failed.emit(getattr(document, "message", "") or "长截图失败")

    bridge = _Bridge()

    def on_finished(result) -> None:  # type: ignore[no-untyped-def]
        state["result"] = result
        application.quit()

    def on_failed(message: str) -> None:
        state["error"] = message
        application.quit()

    bridge.finished.connect(on_finished)
    bridge.failed.connect(on_failed)
    print("滚动拼接中：请在选区里滚动鼠标滚轮，完成后 Ctrl+C 结束", file=sys.stderr)
    session.start()
    application.exec()
    if "error" in state:
        print(f"错误：{state['error']}", file=sys.stderr)
        return 5
    result = state.get("result")
    if result is None or result.isNull():
        print("错误：长截图失败", file=sys.stderr)
        return 5
    saved = None
    if args.output:
        if save_image(result, args.output):
            saved = args.output
    payload = {"ok": True, "path": saved, "height": result.height,
               "width": result.width}
    _print(payload, args.json, saved or f"{result.width}×{result.height}px")
    return 0


def _cmd_pin(args: argparse.Namespace) -> int:
    application = _require_qt(sys.argv)
    if application is None:
        return 3
    from PySide6.QtGui import QImage

    from .app import create_app
    from .core.clipboard import clipboard_image

    application, app = create_app(sys.argv)
    image = QImage(args.file) if args.file else clipboard_image()
    if image.isNull():
        print("错误：没有可贴图的图片", file=sys.stderr)
        return 2
    app.pin_manager.create(image)
    return application.exec()


def _cmd_history(args: argparse.Namespace) -> int:
    from .core.history import HistoryStore

    store = HistoryStore()
    if args.clear:
        removed = store.clear(keep_favorites=True)
        print(f"已清理 {removed} 条记录")
        return 0
    items = store.list(limit=args.limit, search=args.search)
    payload = [{
        "id": item.id, "path": item.path, "kind": item.kind, "action": item.action,
        "size": [item.width, item.height], "time": item.datetime_text(),
        "favorite": item.favorite, "source_app": item.source_app,
    } for item in items]
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        if not items:
            print("（暂无历史记录）")
        for item in items:
            star = "★" if item.favorite else " "
            print(f"{star} #{item.id:<5} {item.datetime_text()}  {item.width}×{item.height}  "
                  f"{item.kind:<8} {item.path}")
    return 0


def _cmd_settings(args: argparse.Namespace) -> int:
    from .core.config import Settings
    from .core.paths import config_path

    settings = Settings().load()
    if args.path:
        print(config_path())
        return 0
    if args.set:
        data = settings.to_dict()
        for pair in args.set:
            if "=" not in pair:
                print(f"错误：--set 需要 KEY=VALUE 形式：{pair}", file=sys.stderr)
                return 2
            key, _, raw = pair.partition("=")
            section, _, field = key.partition(".")
            if not field:
                print(f"错误：键名需要形如 section.field：{key}", file=sys.stderr)
                return 2
            if section not in data or not isinstance(data[section], dict):
                print(f"错误：未知分类 {section}", file=sys.stderr)
                return 2
            current = data[section].get(field)
            if isinstance(current, bool):
                value: object = raw.strip().lower() in ("1", "true", "yes", "on", "是")
            elif isinstance(current, int):
                value = int(float(raw))
            elif isinstance(current, float):
                value = float(raw)
            elif isinstance(current, list):
                value = [part.strip() for part in raw.split(",") if part.strip()]
            else:
                value = raw
            data[section][field] = value
        settings.load_dict(data)
        settings.save_to_disk()
        print("设置已更新")
        return 0
    if args.get:
        section, _, field = args.get.partition(".")
        data = settings.to_dict()
        if section not in data:
            print(f"错误：未知分类 {section}", file=sys.stderr)
            return 2
        if not field:
            print(json.dumps(data[section], ensure_ascii=False, indent=2))
            return 0
        if field not in data[section]:
            print(f"错误：未知配置项 {args.get}", file=sys.stderr)
            return 2
        value = data[section][field]
        print(json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value)
        return 0
    print(json.dumps(settings.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _cmd_info(args: argparse.Namespace) -> int:
    from .core.paths import config_path, data_dir
    from .core.platform import detect_capabilities

    caps = detect_capabilities()
    payload = {
        "app": __app_name__, "version": __version__,
        "session": str(caps.session), "desktop": caps.desktop,
        "native_capture": caps.native_capture, "window_detect": caps.window_detect,
        "global_hotkeys": caps.global_hotkeys, "fake_input": caps.fake_input,
        "recording": caps.recording, "audio_recording": caps.audio_recording,
        "ocr": caps.ocr, "ocr_tesseract": caps.ocr_tesseract, "ocr_rapidocr": caps.ocr_rapidocr,
        "encoders": sorted(caps.encoders), "notes": caps.notes,
        "config": str(config_path()), "data_dir": str(data_dir()),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    print(f"{__app_name_zh__} {__app_name__} v{__version__}")
    print(f"  会话类型   : {caps.session}")
    print(f"  桌面环境   : {caps.desktop}")
    print(f"  原生抓屏   : {'✓' if caps.native_capture else '✗'}")
    print(f"  窗口识别   : {'✓' if caps.window_detect else '✗'}")
    print(f"  全局快捷键 : {'✓' if caps.global_hotkeys else '✗'}")
    print(f"  模拟输入   : {'✓' if caps.fake_input else '✗'}（长截图需要）")
    print(f"  录屏       : {'✓' if caps.recording else '✗'}"
          f"{'  音频 ✓' if caps.audio_recording else '  音频 ✗'}")
    print(f"  OCR        : {'✓' if caps.ocr else '✗'}"
          f"（rapidocr={caps.ocr_rapidocr} tesseract={caps.ocr_tesseract}）")
    interesting = ["libx264", "libx265", "libvpx-vp9", "h264_vaapi", "h264_nvenc",
                   "hevc_vaapi", "hevc_nvenc", "gif"]
    available = [name for name in interesting if name in caps.encoders]
    if available:
        print(f"  可用编码器 : {', '.join(available)}")
    for note in caps.notes:
        print(f"  提示       : {note}")
    print(f"  配置       : {config_path()}")
    print(f"  数据目录   : {data_dir()}")
    return 0


# --------------------------------------------------------------------------- #
def _manage_desktop_entry(args: argparse.Namespace) -> int:
    # 生成图标需要 QGuiApplication；本命令只是渲染 PNG，用 offscreen 即可，不依赖桌面

    from PySide6.QtGui import QGuiApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = QGuiApplication.instance() or QGuiApplication([])
    from .core.desktop_entry import desktop_entry_path, install_desktop_entry

    if getattr(args, "uninstall_desktop", False):
        target = desktop_entry_path()
        removed = 0
        if target.exists():
            target.unlink()
            removed += 1
        from .core.paths import home_override

        root = home_override()
        base = (root / "icons") if root is not None else (Path.home() / ".local/share/icons")
        for icon in base.glob("hicolor/*/apps/snapforge.png"):
            icon.unlink()
            removed += 1
        for command in (["update-desktop-database", str(target.parent)],
                        ["gtk-update-icon-cache", "-f", "-t", str(base / "hicolor")]):
            import shutil as _shutil
            import subprocess as _subprocess

            if _shutil.which(command[0]):
                _subprocess.run(command, capture_output=True, check=False)
        print(f"已移除 {removed} 个文件")
        return 0
    return 0 if install_desktop_entry() else 1


def run(args: argparse.Namespace) -> int:
    """按子命令分发；无子命令时启动 GUI。"""
    if getattr(args, "install_desktop", False) or getattr(args, "uninstall_desktop", False):
        return _manage_desktop_entry(args)
    handlers = {
        "capture": _cmd_capture,
        "record": _cmd_record,
        "ocr": _cmd_ocr,
        "scroll": _cmd_scroll,
        "pin": _cmd_pin,
        "history": _cmd_history,
        "settings": _cmd_settings,
        "info": _cmd_info,
    }
    if args.command == "version":
        print(f"{__app_name__} {__version__}")
        return 0
    if args.command == "quit":
        return _cmd_quit(args)
    handler = handlers.get(args.command or "")
    if handler is not None:
        return handler(args)
    if args.foreground:
        return _start_gui(args)
    return _launch_background(args)


def _launch_background(args: argparse.Namespace) -> int:
    """在独立会话启动 GUI，等事件循环就绪或已有实例响应后再返回。"""
    import subprocess

    cmd = [sys.executable, "-m", "snapforge", "--foreground"]
    for option in ("tray", "show", "settings"):
        if getattr(args, option):
            cmd.append("--" + option)
    if args.log:
        cmd.extend(["--log", args.log])

    parent, child = socket.socketpair()
    with parent, child:
        fd = child.fileno()
        proc = subprocess.Popen(
            cmd, start_new_session=True, pass_fds=(fd,),
            env={**os.environ, "SNAPFORGE_READY_FD": str(fd)},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        child.close()
        parent.settimeout(15)
        try:
            if parent.recv(1) == b"1":
                return 0
        except TimeoutError:
            proc.kill()
            proc.wait()
            print("SnapForge 启动超时，请用 --foreground 查看日志。", file=sys.stderr)
            return 1
        print("SnapForge 启动失败，请用 --foreground 查看日志。", file=sys.stderr)
        return 1


def _cmd_quit(args: argparse.Namespace) -> int:
    """让常驻实例退出。

    托盘常驻意味着「关掉窗口 ≠ 退出」，脚本或重启流程需要一个明确的出口；
    也让「重新加载最新代码」这件事变成一条命令。
    """
    application = _require_qt(sys.argv)
    if application is None:
        return 3
    from .core.ipc import send_to_running_instance

    result = send_to_running_instance({"command": "quit", "wait": True}, timeout_ms=4000)
    ok = bool(result and result.get("ok"))
    _print({"ok": ok, "running": result is not None},
           getattr(args, "json", False),
           "已通知 SnapForge 退出" if ok else "没有正在运行的 SnapForge 实例")
    return 0 if ok else 1


def _start_gui(args: argparse.Namespace) -> int:
    from .app import create_app
    from .core.config import Settings

    ready_fd = os.environ.pop("SNAPFORGE_READY_FD", None)
    ready = socket.socket(fileno=int(ready_fd)) if ready_fd is not None else None

    def notify_ready() -> None:
        if ready is not None:
            with ready:
                try:
                    ready.sendall(b"1")
                except BrokenPipeError:
                    pass  # 用户在初始化期间关闭了终端

    application = _require_qt(sys.argv)
    if application is None:
        return 3
    if Settings().load().advanced.single_instance:
        from .core.ipc import send_to_running_instance

        existing = send_to_running_instance(
            {"command": "open_settings" if args.settings else "activate",
             "show": args.show or not args.tray, "wait": True},
            timeout_ms=3000)
        if existing is not None:
            notify_ready()
            print("SnapForge 已在运行，已唤起现有实例。")
            return 0
    application, app = create_app(sys.argv)
    if getattr(args, "settings", False):
        app.open_settings()
    elif not getattr(args, "tray", False):
        app.open_library()
    elif getattr(app, "_tray_unavailable", False):
        # 想静默驻留托盘，但这台机器没有托盘 → 至少把主窗口显示出来
        app.open_library()
    elif args.show:
        app.open_library()
    if not app.settings.general.first_run_done:
        app.settings.general.first_run_done = True
        app.settings.save_to_disk()
        app._toast(f"{__app_name_zh__} 已就绪：按 Ctrl+Alt+A 开始截图")  # noqa: SLF001
    if ready is not None:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, notify_ready)
        return application.exec()
    return _run_foreground(application, app)


def _run_foreground(application, app) -> int:
    """让 Ctrl+C 唤醒 Qt 主循环，避免 KeyboardInterrupt 打断下一个托盘回调。"""
    import signal

    from PySide6.QtCore import QSocketNotifier

    reader, writer = socket.socketpair()
    with reader, writer:
        reader.setblocking(False)
        writer.setblocking(False)
        notifier = QSocketNotifier(reader.fileno(), QSocketNotifier.Type.Read)

        def on_signal() -> None:
            # wakeup_fd 也会收到其他已注册 Python 处理器的信号。
            if signal.SIGINT in reader.recv(4096):
                notifier.setEnabled(False)
                app.quit()

        notifier.activated.connect(on_signal)
        previous_fd = signal.set_wakeup_fd(writer.fileno())
        previous_handler = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            return application.exec()
        finally:
            notifier.setEnabled(False)
            signal.signal(signal.SIGINT, previous_handler)
            signal.set_wakeup_fd(previous_fd)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(args.log)
    try:
        return run(args)
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI 顶层兜底，避免栈回溯吓到用户
        log.exception("命令执行失败")
        print(f"错误：{exc}", file=sys.stderr)
        return 1
