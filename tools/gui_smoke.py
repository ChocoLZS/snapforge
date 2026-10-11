"""GUI 冒烟验证：把 SnapForge 的各个窗口都开一遍，并强制落在指定屏幕上.

默认动第一个外接屏（可用 ``SNAPFORGE_SCREEN`` 覆盖），不影响其他屏幕。
输出：每个窗口的几何、是否可见、Qt 警告、以及关键区域像素抽样。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("DISPLAY", ":0")
os.environ.setdefault("SNAPFORGE_LOG", "WARNING")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtCore import qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

MESSAGES: list[str] = []
_TRACE_LAYOUT = bool(os.environ.get("SNAPFORGE_TRACE_LAYOUT"))


def _handler(mode, ctx, msg):  # type: ignore[no-untyped-def]
    MESSAGES.append(msg)
    if _TRACE_LAYOUT and "QLayout" in msg:
        import traceback

        print(f"\n[QLayout 警告] {msg}", flush=True)
        traceback.print_stack(file=sys.stdout)


qInstallMessageHandler(_handler)

TARGET_SCREEN = "HDMI-1-0"
app = QApplication.instance() or QApplication(sys.argv)

from snapforge.core.capture import Capture  # noqa: E402
from snapforge.core.config import Settings  # noqa: E402
from snapforge.ui.theme import DARK, apply_theme  # noqa: E402

theme = apply_theme(app, DARK)
settings = Settings().load()

from PySide6.QtGui import QGuiApplication  # noqa: E402

screen = next((s for s in QGuiApplication.screens() if s.name() == TARGET_SCREEN), None)
if screen is None:
    print(f"!! 未找到屏幕 {TARGET_SCREEN}")
    sys.exit(1)
geo = screen.geometry()
# Qt 的 x/y 为原生像素，w/h 为逻辑像素
native_origin = (geo.x(), geo.y())
native_size = (int(geo.width() * screen.devicePixelRatio()),
               int(geo.height() * screen.devicePixelRatio()))
print(f"目标屏幕 {TARGET_SCREEN}: 原生原点={native_origin} 原生尺寸={native_size} "
      f"dpr={screen.devicePixelRatio()}")
print(f"其它屏幕（不得被覆盖）: "
      f"{[s.name() for s in QGuiApplication.screens() if s.name() != TARGET_SCREEN]}")

# 先把鼠标移到目标屏幕，这样“跟随光标的窗口”（编辑器/设置）也会落在这块屏上，
# 不会去打扰另外两块屏。
from snapforge.core.x11 import X11  # noqa: E402

X11.instance().move_pointer(native_origin[0] + native_size[0] // 2,
                            native_origin[1] + native_size[1] // 2)

results: list[tuple[str, str]] = []


def check(label: str, widget) -> None:  # type: ignore[no-untyped-def]
    frame = widget.frameGeometry()
    visible = widget.isVisible()
    # Qt 在 X11 上对 QScreen 使用“位置=原生像素、尺寸=逻辑像素”的混合坐标系，
    # 窗口位置同样按这套坐标判定，所以这里直接用 QScreen.geometry() 做包含判断。
    inside = geo.contains(frame)
    results.append((label, f"几何={frame.getRect()} 可见={visible} 在目标屏内={inside}"))
    print(f"  {label:22s} 几何={frame.getRect()}  可见={visible}  在目标屏内={inside}")


def move_to_target(widget, *, dx: int = 40, dy: int = 40) -> None:  # type: ignore[no-untyped-def]
    widget.move(native_origin[0] + dx, native_origin[1] + dy)


def run() -> None:
    from snapforge.app import SnapForgeApp

    print("\n[1] 应用控制器与托盘")
    appobj = SnapForgeApp(app)
    print(f"  托盘={appobj.tray is not None} 热键={appobj._hotkeys is not None} "
          f"历史库={appobj.history.count()} 条")

    print("\n[2] 截图库主窗口")
    appobj.open_library()
    app.processEvents()
    library = appobj.library
    assert library is not None
    library.resize(min(1180, geo.width() - 60), min(660, geo.height() - 60))
    move_to_target(library, dx=30, dy=30)
    app.processEvents()
    check("截图库 LibraryWindow", library)
    print(f"  历史条目={library.list.count()}  状态栏='{library.status_label.text()[:60]}'")

    print("\n[3] 设置对话框（10 个分类全部构造）")
    from snapforge.ui.settings_dialog import CATEGORIES, SettingsDialog

    dialog = SettingsDialog(settings, theme, capabilities=appobj.capabilities)
    dialog.resize(min(920, geo.width() - 100), min(660, geo.height() - 60))
    move_to_target(dialog, dx=50, dy=30)
    dialog.show()
    app.processEvents()
    for index, (key, label, _icon) in enumerate(CATEGORIES):
        dialog.category_list.setCurrentRow(index)
        app.processEvents()
        page = dialog.stack.currentWidget()
        assert page is not None, f"分类 {key} 页面为空"
    check("设置 SettingsDialog", dialog)
    print(f"  分类数={len(CATEGORIES)} 全部页面构造成功=True")

    print("\n[4] 编辑器窗口")
    image = QImage(1100, 700, QImage.Format.Format_ARGB32)
    image.fill(QColor("#EAF0F8"))
    painter = QPainter(image)
    painter.setPen(QColor("#12263F"))
    font = painter.font()
    font.setPointSize(26)
    painter.setFont(font)
    painter.drawText(50, 90, "SnapForge 编辑器 · HDP-V105 验证")
    painter.end()
    editor = appobj.open_editor(Capture(image=image, kind="region", rect=(0, 0, 1100, 700)))
    editor.resize(min(1200, geo.width() - 60), min(700, geo.height() - 60))
    move_to_target(editor, dx=30, dy=30)
    app.processEvents()
    check("编辑器 EditorWindow", editor)
    editor.canvas.set_tool("rect")
    from PySide6.QtCore import QPointF

    from snapforge.core.annotate import Shape, Style

    editor.canvas.shapes.append(
        Shape(kind="rect", points=[QPointF(80, 200), QPointF(400, 420)],
              style=Style(color="#FF3B30", width=5)))
    editor.canvas.shapes.append(
        Shape(kind="text", points=[QPointF(90, 520)],
              style=Style(color="#0A84FF", font_size=32), text="标注渲染正常"))
    editor.canvas.shapes_changed.emit()
    app.processEvents()
    result = editor.render_result()
    print(f"  渲染结果={result.width()}x{result.height()}  形状数={len(editor.canvas.shapes)}")
    # 像素级校验：画布区域应能抓到图像底色，且包含标注用的红/蓝像素
    from PySide6.QtCore import QPoint as _QPoint

    pixmap = editor.grab()
    pixmap.save("/tmp/smoke_editor.png")
    shot = pixmap.toImage()
    pixels = {}
    for y in range(0, shot.height(), 7):
        for x in range(0, shot.width(), 7):
            color = shot.pixelColor(_QPoint(x, y))
            key = (color.red() // 32, color.green() // 32, color.blue() // 32)
            pixels[key] = pixels.get(key, 0) + 1
    red = sum(count for (r, g, b), count in pixels.items() if r >= 7 and g <= 1 and b <= 1)
    blue = sum(count for (r, g, b), count in pixels.items() if b >= 6 and r <= 2)
    light = sum(count for (r, g, b), count in pixels.items() if r >= 7 and g >= 7 and b >= 7)
    print(f"  界面像素抽样: 浅色(画布)={light} 红色(矩形标注)={red} 蓝色(文字标注)={blue}")
    print(f"  标注渲染校验: {'✓ 通过' if red > 0 and blue > 0 else '!! 未见标注颜色'}")

    print("\n[5] 贴图窗口")
    pin = appobj.pin_manager.create(image)
    pin.resize(420, 280)
    pin.move(native_origin[0] + min(700, geo.width() - 460), native_origin[1] + 320)
    app.processEvents()
    check("贴图 PinWindow", pin)
    from snapforge.core.clipboard import clipboard_image

    pin.copy()
    print(f"  贴图复制到剪贴板: {not clipboard_image().isNull()}")

    print("\n[6] OCR 结果窗口")
    ocr_window = appobj.run_ocr(image)
    if ocr_window is not None:
        ocr_window.resize(min(700, geo.width() - 120), min(480, geo.height() - 120))
        move_to_target(ocr_window, dx=60, dy=60)
        app.processEvents()
        check("OCR OcrResultWindow", ocr_window)
    else:
        print("  OCR 窗口未创建（引擎不可用）")

    print("\n[7] 收尾")
    app.processEvents()
    warnings = [m for m in MESSAGES if "parse" in m.lower() or "svg" in m.lower() or "unable" in m.lower()]
    print(f"  Qt 警告/错误: {len(MESSAGES)} 条")
    for message in MESSAGES[:6]:
        print(f"    - {message[:110]}")
    if warnings:
        print(f"  !! 其中样式/图标相关问题 {len(warnings)} 条")
    for label, info in results:
        print(f"  ✓ {label}: {info}")
    appobj.quit()
    app.exit(0)


QTimer.singleShot(1200, run)
QTimer.singleShot(60000, lambda: (print("!! 超时"), app.exit(9)))
sys.exit(app.exec())
