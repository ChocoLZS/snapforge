#!/usr/bin/env python3
"""开发 / 自测用具：直接拉起截图遮罩，把结果写盘并以 JSON 汇报。

用途：
* 在真实 X11 会话里用 xdotool 驱动做端到端验证（见 ``tools/e2e_capture.sh``）；
* 排查遮罩层的坐标换算、快捷键、工具条定位问题。

示例::

    DISPLAY=:0 python3 tools/dev_capture.py --mode region --out /tmp/shot.png
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from snapforge.core.capture import CaptureManager  # noqa: E402
from snapforge.core.config import Settings  # noqa: E402
from snapforge.core.log import setup_logging  # noqa: E402
from snapforge.core.platform import detect_capabilities  # noqa: E402
from snapforge.ui import theme as theme_module  # noqa: E402
from snapforge.ui.overlay import CaptureOverlay  # noqa: E402


def report(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="SnapForge 遮罩层开发自测")
    parser.add_argument("--mode", default="region",
                        choices=["region", "window", "full", "monitor", "repeat", "delay"])
    parser.add_argument("--out", default="/tmp/snapforge_dev.png")
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--theme", default="dark", choices=["dark", "light"])
    parser.add_argument("--no-toolbar", action="store_true")
    parser.add_argument("--log", default="INFO")
    parser.add_argument("--screen", default=os.environ.get("SNAPFORGE_SCREEN", ""),
                        help="限定屏幕：all/cursor/primary/屏幕名（默认读环境变量 SNAPFORGE_SCREEN）")
    args = parser.parse_args()

    setup_logging(args.log)
    if os.environ.get("SNAPFORGE_TRACE_QT"):
        # 排查 Qt 警告来源：把 Qt 消息与 Python 调用栈一起打出来
        import traceback

        from PySide6.QtCore import qInstallMessageHandler

        def _handler(mode, context, message):  # type: ignore[no-untyped-def]
            print(f"[qt] {message}", file=sys.stderr, flush=True)
            traceback.print_stack(file=sys.stderr)

        qInstallMessageHandler(_handler)
    if os.environ.get("SNAPFORGE_TRACE_CLICK"):
        # 排查“幽灵点击”：谁触发了工具切换
        import traceback

        from snapforge.ui.overlay.toolbar import CaptureToolbar

        _original_toggle = CaptureToolbar._toggle_tool

        def _traced_toggle(self, name):  # type: ignore[no-untyped-def]
            print(f"### _toggle_tool({name!r})", file=sys.stderr, flush=True)
            traceback.print_stack(file=sys.stderr)
            return _original_toggle(self, name)

        CaptureToolbar._toggle_tool = _traced_toggle  # type: ignore[method-assign]
    app = QApplication(sys.argv)
    settings = Settings().load()
    if args.no_toolbar:
        settings.capture.show_toolbar = False
    theme = theme_module.DARK if args.theme == "dark" else theme_module.LIGHT
    theme = theme_module.apply_theme(app, theme)
    capabilities = detect_capabilities()
    manager = CaptureManager()

    overlay = CaptureOverlay(manager, settings, theme, capabilities,
                             screens=args.screen or None)
    state = {"done": False}

    def on_finished(capture, action: str) -> None:
        state["done"] = True
        if capture is None:
            report({"ok": False, "action": action, "reason": "cancelled"})
            app.exit(2)
            return
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        saved = capture.image.save(str(out))
        report({
            "ok": saved,
            "action": action,
            "path": str(out),
            "size": [capture.width, capture.height],
            "rect": list(capture.rect),
            "kind": capture.kind,
            "window": capture.window.label() if capture.window else None,
        })
        app.exit(0 if saved else 4)

    overlay.finished.connect(on_finished)

    def on_timeout() -> None:
        if not state["done"]:
            report({"ok": False, "action": "timeout"})
            app.exit(3)

    QTimer.singleShot(int(args.timeout * 1000), on_timeout)
    QTimer.singleShot(0, lambda: overlay.start(args.mode))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
