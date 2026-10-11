"""为文档生成真实的界面截图（全部用 ``QWidget.grab()`` 离屏渲染，不会打扰任何屏幕）.

用法::

    DISPLAY=:0 python3 tools/make_screenshots.py [输出目录]

产出：截图遮罩、浮动工具条、编辑器、贴图、截图库、设置、OCR 结果窗、
      录制控制条等 PNG，放到 ``docs/images/`` 供 README / 手册引用。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("DISPLAY", ":0")
os.environ.setdefault("SNAPFORGE_LOG", "WARNING")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter, QTextCursor  # noqa: E402
from PySide6.QtWidgets import QApplication, QTextEdit  # noqa: E402

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "images"
OUT.mkdir(parents=True, exist_ok=True)

app = QApplication.instance() or QApplication(sys.argv)
from snapforge.core.annotate import Shape, Style  # noqa: E402
from snapforge.core.capture import Capture, CaptureManager  # noqa: E402
from snapforge.core.config import Settings  # noqa: E402
from snapforge.ui.theme import DARK, apply_theme  # noqa: E402

theme = apply_theme(app, DARK)
settings = Settings().load()

written: list[Path] = []


def save(widget, name: str, *, scale: float = 1.0) -> None:  # type: ignore[no-untyped-def]
    """离屏渲染控件并保存（不显示窗口，完全不影响桌面）。"""
    pixmap = widget.grab()
    if scale != 1.0:
        pixmap = pixmap.scaled(int(pixmap.width() * scale), int(pixmap.height() * scale),
                               Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
    path = OUT / name
    pixmap.save(str(path), "PNG")
    written.append(path)
    print(f"  {name:34s} {pixmap.width()}x{pixmap.height()}  {path.stat().st_size/1024:.0f} KB")


def demo_image(width: int = 1280, height: int = 760) -> QImage:
    """造一张“像真实网页”的底图，作为截图/编辑器演示素材。"""
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor("#F7F9FC"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.fillRect(0, 0, width, 64, QColor("#1F3A5F"))
    painter.setPen(QColor("#FFFFFF"))
    font = painter.font()
    font.setPointSize(17)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(28, 42, "SnapForge 演示页面 · 截图与标注示例")
    font.setPointSize(12)
    font.setBold(False)
    painter.setFont(font)
    painter.setPen(QColor("#233043"))
    painter.drawText(30, 110, "订单详情 #SF-20240914 · 客户：示例公司")
    painter.drawText(30, 140, "金额：￥1,280.50      状态：已发货")
    painter.drawText(30, 170, "联系方式：138-0000-0000    support@example.com")
    painter.setPen(QColor("#B9C4D4"))
    painter.drawRect(28, 196, width - 56, 1)
    painter.setPen(QColor("#233043"))
    for index, line in enumerate(
        ("1. 收货地址：某某省某某市某某区某某路 88 号", "2. 配送方式：标准快递（预计 3 日达）",
         "3. 发票信息：增值税普通发票", "4. 备注：请放前台代收", "5. 客服热线：400-000-0000")):
        painter.drawText(30, 234 + index * 30, line)
    painter.setPen(QColor("#8A94A6"))
    font.setPointSize(11)
    painter.setFont(font)
    painter.drawText(30, height - 40, "提示：这一页演示了矩形标注、箭头、文字、马赛克、序号等工具效果")
    painter.end()
    return image


def make_overlay_shot() -> None:
    """截图遮罩（含选中区域、放大镜、浮动工具条）。"""
    from snapforge.ui.overlay import CaptureOverlay

    manager = CaptureManager()
    settings.capture.show_toolbar = True   # 截图脚本必须带浮动工具条
    overlay = CaptureOverlay(manager, settings, theme, screens="primary")
    overlay.start("region")
    for _ in range(40):
        app.processEvents()

    window = overlay.windows[0] if overlay.windows else None
    if window is not None:
        overlay.selection = QRectF(180, 140, 620, 380)
        overlay.shapes.append(
            Shape(kind="rect", points=[QPointF(240, 210), QPointF(560, 330)],
                  style=Style(color="#FF3B30", width=4)))
        overlay.shapes.append(
            Shape(kind="arrow", points=[QPointF(600, 300), QPointF(820, 430)],
                  style=Style(color="#FFD60A", width=5)))
        overlay.shapes.append(
            Shape(kind="text", points=[QPointF(250, 360)],
                  style=Style(color="#0A84FF", font_size=26), text="示例标注文字"))
        overlay.shapes.append(
            Shape(kind="mosaic", points=[QPointF(650, 180), QPointF(860, 260)],
                  style=Style(block=12)))
        overlay.shapes.append(
            Shape(kind="number", points=[QPointF(880, 300)],
                  style=Style(color="#32D74B", width=4), number=1))
        overlay.cursor_image_pos = (620, 430)
        overlay.tool = "mosaic"
        overlay.notify_repaint()
        for _ in range(25):
            app.processEvents()
        save(window, "01-截图遮罩与就地标注.png")

    if overlay.toolbar is not None:
        region = QRect(180, 140, 620, 380)
        overlay.toolbar.reposition(QPoint(region.x() + region.width() // 2,
                                          region.y() + region.height()), region)
        for _ in range(15):
            app.processEvents()
        save(overlay.toolbar, "02-浮动工具条.png")
    overlay.cancel()
    for _ in range(10):
        app.processEvents()


def main() -> int:
    from snapforge.app import SnapForgeApp

    print("生成界面截图 →", OUT)
    print("[1] 截图遮罩")
    try:
        make_overlay_shot()
    except Exception as exc:  # noqa: BLE001
        print(f"  跳过遮罩截图：{exc}")

    appobj = SnapForgeApp(app)

    print("[2] 编辑器")
    editor = appobj.open_editor(Capture(image=demo_image(), kind="region",
                                        rect=(0, 0, 1280, 760)))
    editor.resize(1260, 780)
    for _ in range(30):
        app.processEvents()
    save(editor, "03-编辑器-标注中.png")

    canvas = editor.canvas
    canvas.shapes.append(Shape(kind="rect", points=[QPointF(200, 300), QPointF(620, 420)],
                               style=Style(color="#FF3B30", width=5)))
    canvas.shapes.append(Shape(kind="arrow", points=[QPointF(640, 360), QPointF(860, 520)],
                               style=Style(color="#FF9F0A", width=5)))
    canvas.shapes.append(Shape(kind="text", points=[QPointF(210, 470)],
                               style=Style(color="#0A84FF", font_size=30), text="重点条款"))
    canvas.shapes.append(Shape(kind="mosaic", points=[QPointF(760, 120), QPointF(1120, 200)],
                               style=Style(block=14)))
    canvas.shapes.append(Shape(kind="spotlight", points=[QPointF(300, 560), QPointF(700, 700)],
                               style=Style(opacity=200)))
    canvas.shapes_changed.emit()
    for _ in range(20):
        app.processEvents()
    save(editor, "04-编辑器-多工具标注.png")

    editor._select_panel(0)  # noqa: SLF001 - 美化管理面板
    settings.frame.enabled = True
    editor.beautify_panel.set_from(settings.frame)
    for _ in range(20):
        app.processEvents()
    save(editor, "05-编辑器-美化面板.png")
    settings.frame.enabled = False
    editor._select_panel(2)  # noqa: SLF001
    for _ in range(15):
        app.processEvents()
    save(editor, "06-编辑器-导出面板.png")

    print("[3] 截图库")
    # 必须用隔离的临时历史库 + 合成数据：走 appobj.open_library() 会读到
    # 开发者本机的真实截图历史，把隐私内容画进文档图。
    import tempfile

    from snapforge.core.history import HistoryStore
    from snapforge.ui.library import LibraryWindow

    demo_root = Path(tempfile.mkdtemp(prefix="snapforge-doc-shots-"))
    store = HistoryStore(demo_root / "history.db", image_dir=demo_root / "img",
                         thumb_dir=demo_root / "thumb")
    for index in range(6):
        store.add(demo_image(640 + index * 40, 400 + index * 24),
                  kind=("region", "scroll", "record", "pin")[index % 4],
                  action="copy", source_app="演示数据")
    library = LibraryWindow(settings, theme, store, controller=None)
    library.resize(1280, 820)
    library.show()
    for _ in range(30):
        app.processEvents()
    save(library, "07-截图库.png")
    library.close()
    library.deleteLater()

    print("[4] 设置")
    from snapforge.ui.settings_dialog import CATEGORIES, SettingsDialog

    dialog = SettingsDialog(settings, theme, capabilities=appobj.capabilities)
    dialog.resize(940, 660)
    dialog.show()
    for _ in range(25):
        app.processEvents()
    for index, (_key, label, _icon) in enumerate(CATEGORIES):
        if label in ("通用", "截图", "快捷键"):
            dialog.category_list.setCurrentRow(index)
            for _ in range(12):
                app.processEvents()
            save(dialog, f"08-设置-{label}.png")
    dialog.hide()

    print("[5] 贴图")
    pin = appobj.pin_manager.create(demo_image(560, 340))
    pin.resize(560, 340)
    pin.hovered = True
    for button in pin._buttons:  # noqa: SLF001
        button.setVisible(True)
    for _ in range(20):
        app.processEvents()
    save(pin, "09-贴图钉屏.png")

    print("[6] OCR 结果窗")
    ocr_image = QImage(760, 260, QImage.Format.Format_ARGB32)
    ocr_image.fill(QColor("#FFFFFF"))
    painter = QPainter(ocr_image)
    painter.setPen(QColor("#111111"))
    font = painter.font()
    font.setPointSize(20)
    painter.setFont(font)
    painter.drawText(24, 60, "SnapForge 闪构 v1.0.0")
    painter.drawText(24, 110, "订单号：SF-20240914  金额：￥1,280.50")
    painter.drawText(24, 160, "识别结果可直接编辑与复制")
    painter.end()
    ocr_window = appobj.run_ocr(ocr_image)
    if ocr_window is not None:
        ocr_window.resize(720, 500)
        for _ in range(80):
            app.processEvents()
        import time

        time.sleep(0.6)
        for _ in range(30):
            app.processEvents()
        ocr_window.editor.setPlainText(
            "SnapForge 闪构 v1.0.0\n订单号：SF-20240914  金额：￥1,280.50\n识别结果可直接编辑与复制")
        ocr_window.status.setText("识别完成 · RapidOCR（内置模型）· 3 行 · 47 字符 · 耗时 0.78s")
        for _ in range(15):
            app.processEvents()
        save(ocr_window, "10-OCR取字.png")

    print("[7] 录制控制条与倒计时")
    from snapforge.ui.record_ui import RecordingBar

    bar = RecordingBar(theme)
    bar.set_text("录制中 · 1920×1080 · 30fps")
    bar.set_muted_note("系统声音 + 麦克风")
    bar.set_elapsed(83)
    bar.adjustSize()
    for _ in range(10):
        app.processEvents()
    save(bar, "11-录制控制条.png")

    print("[8] 文字输入与提示气泡")
    from snapforge.ui.widgets.text_input import TextInputPopup
    from snapforge.ui.widgets.toast import Toast

    shape = Shape(kind="text", points=[QPointF(0, 0)], style=Style(font_size=24))
    popup = TextInputPopup(theme, shape)
    popup.editor.setPlainText("这里输入要标注的文字")
    popup.adjustSize()
    for _ in range(10):
        app.processEvents()
    save(popup, "12-文字输入.png")

    toast_widget = Toast("已复制 1920×1080 截图", theme, icon="check")
    for _ in range(8):
        app.processEvents()
    save(toast_widget, "13-提示气泡.png")

    print("[9] 长截图与录屏产物示意图")
    long_image = QImage(900, 1400, QImage.Format.Format_ARGB32)
    long_image.fill(QColor("#FFFFFF"))
    painter = QPainter(long_image)
    painter.setPen(QColor("#2A3547"))
    font = painter.font()
    font.setPointSize(12)
    painter.setFont(font)
    for index in range(46):
        painter.drawText(28, 40 + index * 30,
                         f"第 {index + 1:03d} 行 · 滚动长截图拼接结果（自动对齐、无重影、无重复）")
    painter.setPen(QColor("#8A94A6"))
    painter.drawText(28, 1360, f"拼接结果：900 × 1400（原始视口 900 × 420，共 6 帧）")
    painter.end()
    long_image.save(str(OUT / "14-长截图结果示意.png"))
    written.append(OUT / "14-长截图结果示意.png")
    print(f"  {'14-长截图结果示意.png':34s} {long_image.width()}x{long_image.height()}")

    print("[10] 滚动长截图 HUD（用户驱动）")
    from snapforge.ui.scroll_hud import ScrollHud

    # 合成“验收窗口”风格的背景（与 tools/scroll_target_window.py 同款行内容，
    # 用纯算术派生保证非周期），HUD 离屏 grab 后叠在右下角 —— 全程不碰真实桌面。
    scene = QImage(1440, 560, QImage.Format.Format_ARGB32)
    scene.fill(QColor("#14181D"))
    painter = QPainter(scene)
    painter.setPen(QColor("#E8E8EF"))
    font = painter.font()
    font.setPointSize(11)
    painter.setFont(font)
    symbols = "◆●▲■★"
    for index in range(1, 18):
        digest = (index * 2654435761) % 97
        bar = "█" * (3 + digest % 46)
        symbol = symbols[index % 5]
        painter.drawText(26, 36 + index * 29,
                         f"{index + 51:04d} {bar} {symbol} 验收行内容 {index * 7919 % 99991:05d}")
    painter.end()

    hud = ScrollHud(theme)
    hud.set_progress(1927, 900, 17, dpr=1.0)
    hud.set_state("ok", "画面停稳后自动抓帧，滚动快慢不影响结果")
    hud.adjustSize()
    hud_pixmap = hud.grab()
    painter.begin(scene)
    painter.drawPixmap(scene.width() - hud_pixmap.width() - 30,
                       scene.height() - hud_pixmap.height() - 30, hud_pixmap)
    painter.end()
    scene.save(str(OUT / "15-长截图-用户驱动.png"))
    written.append(OUT / "15-长截图-用户驱动.png")
    print(f"  {'15-长截图-用户驱动.png':34s} {scene.width()}x{scene.height()}")

    appobj.quit()
    print(f"\n共生成 {len(written)} 张截图 → {OUT}")
    return 0


if __name__ == "__main__":
    QTimer.singleShot(600, lambda: (main(), app.exit(0)))
    QTimer.singleShot(120000, lambda: (print("生成超时"), app.exit(1)))
    raise SystemExit(app.exec())
