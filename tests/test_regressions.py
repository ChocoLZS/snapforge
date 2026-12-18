"""回归测试：编辑器可达性、录制产物剪贴板、贴图尺寸.

这三个问题都来自真实用户反馈，而且当时的测试全绿 —— 说明测试维度不对：

* **编辑器打不开**：``EditorWindow.__init__`` 里 ``settings`` 未定义抛 ``NameError``，
  历史库右键「在编辑器中打开」、工具条「编辑」按钮全部静默失效。原测试从不构造
  ``EditorWindow``，所以完全没覆盖到。
* **GIF 录完没进剪贴板**：只写了纯文本路径，用户真正想要的是把动图**粘贴**进聊天窗口。
* **贴图比屏幕还大**：X11 抓屏得到的是设备像素，Qt 几何是逻辑像素；1.5× 屏上把
  1920 当逻辑宽度，窗口会变成 2880×1539，溢出 1920×1080 的屏幕。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage, QPainter


def _image(width: int = 320, height: int = 200) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor("#204060"))
    painter = QPainter(image)
    painter.setPen(QColor("#FFCC00"))
    painter.drawText(20, 60, "SnapForge")
    painter.end()
    return image


# --------------------------------------------------------------------------- #
# 编辑器可达性
# --------------------------------------------------------------------------- #
def test_editor_window_constructs(settings, theme):
    """编辑器必须能被构造出来（曾经的 NameError 让它在任何入口都打不开）。"""
    from snapforge.core.capture import Capture
    from snapforge.ui.editor import EditorWindow

    capture = Capture(image=_image(), kind="region", rect=(0, 0, 320, 200))
    window = EditorWindow(capture, settings, theme)
    try:
        assert window.canvas.image().width() == 320
        assert window._property_bar is not None
        # 设置项必须真的被接线（之前就是这里写漏了 self.）
        settings.editor.show_property_bar = False
        settings.editor.show_zoom_bar = False
        window2 = EditorWindow(capture, settings, theme)
        try:
            assert not window2._property_bar.isVisible()
        finally:
            window2.close()
    finally:
        window.close()


def test_editor_toolbar_has_hand_drag_tool(settings, theme):
    """小手拖动工具必须存在且放在工具条第一位（此前平移只有 Space+拖 隐性入口）。"""
    from snapforge.core.capture import Capture
    from snapforge.ui.editor import EditorWindow

    capture = Capture(image=_image(), kind="region", rect=(0, 0, 320, 200))
    window = EditorWindow(capture, settings, theme)
    try:
        hand = window._tool_buttons.get("hand")
        assert hand is not None, "工具条缺少小手（拖动画布）按钮"
        layout = hand.parentWidget().layout()
        assert layout.itemAt(0).widget() is hand, "小手应放在工具条开头"

        window._select_tool("hand")
        assert window.canvas.tool == "hand"
        assert hand.isChecked(), "小手按钮应呈选中态"
        assert "平移" in window.tool_hint.text(), "提示语要说明怎么拖"
        # 小手没有可调属性：宽度和不透明度滑杆都应隐藏
        assert window.width_row.isHidden() and window.opacity_row.isHidden()

        window._select_tool("")
        assert window.canvas.tool is None
        # 属性行只对标注工具显示（选择/小手模式下本来就隐藏），用 rect 验证恢复
        window._select_tool("rect")
        assert not window.width_row.isHidden(), "切回标注工具后属性行应恢复"
    finally:
        window.close()


def test_overlay_record_fullscreen_starts_controller(monkeypatch):
    """遮罩上报 record-fullscreen → 直接启动全屏录制控制器（无需截图）。"""
    from snapforge.app import SnapForgeApp

    app_stub = SnapForgeApp.__new__(SnapForgeApp)
    from PySide6.QtCore import QTimer

    app_stub._capture_idle = QTimer()
    app_stub._capture_idle.setSingleShot(True)
    app_stub._ipc_pending = None
    started: list[str] = []

    class _Controller:
        def start_fullscreen(self):
            started.append("full")

    monkeypatch.setattr(SnapForgeApp, "_ensure_recorder", lambda self: _Controller())
    app_stub._on_capture_finished(None, "record-fullscreen")
    assert started == ["full"], "全屏录制必须立即启动"


def test_settings_dialog_exposes_vlm_ocr_config(settings, theme):
    """旧设置对话框必须暴露 VLM 取字配置（此前 OCR 页一个字段都没有）。

    用户反馈「OCR 两种模式的 VLM 配置在哪里，好像不能正常使用」——QML
    设置页有完整分组，但托盘打开的 SettingsDialog 缺失全部 VLM 字段，
    连「多模态大模型」后端都不在引擎下拉里，配置无从下手。
    """
    from PySide6.QtWidgets import QComboBox, QLabel, QLineEdit

    from snapforge.ui.settings_dialog import SettingsDialog

    dialog = SettingsDialog(settings, theme, capabilities=None)
    try:
        labels = {label.text() for label in dialog.findChildren(QLabel)}
        for expected in ("服务商", "接口地址", "模型名", "API Key", "自定义提示词"):
            assert expected in labels, f"OCR 设置缺少「{expected}」行"

        # 引擎下拉必须含 vlm 选项（此前缺失，saved backend=vlm 时也回显不了）
        engine = next(combo for combo in dialog.findChildren(QComboBox)
                      if any(combo.itemData(i) == "vlm" for i in range(combo.count())))
        vlm_index = next(i for i in range(engine.count()) if engine.itemData(i) == "vlm")
        engine.setCurrentIndex(vlm_index)
        assert settings.ocr.backend == "vlm"

        # 编辑模型名 → 写回配置
        model_row = next(row for row in dialog.findChildren(QLineEdit)
                         if row.placeholderText().startswith("如 gpt-4o"))
        model_row.setText("qwen-vl-max")
        assert settings.ocr.vlm_model == "qwen-vl-max", "编辑模型名必须写回配置"

        # 已保存的 vlm 配置必须能回显
        settings.ocr.vlm_model = "gpt-4o-mini"
        dialog2 = SettingsDialog(settings, theme, capabilities=None)
        try:
            restored = next(row for row in dialog2.findChildren(QLineEdit)
                            if row.placeholderText().startswith("如 gpt-4o"))
            assert restored.text() == "gpt-4o-mini", "已保存的模型名必须回显"
        finally:
            dialog2.close()
    finally:
        dialog.close()


def test_vlm_probe_button_selects_model(settings, theme, monkeypatch):
    """「探测可用模型」按钮：探测结果弹选择框，选中后写回配置。"""
    import snapforge.ui.settings_dialog as settings_dialog_module
    from snapforge.ui.settings_dialog import SettingsDialog

    dialog = SettingsDialog(settings, theme, capabilities=None)
    try:
        probe = dialog._probe_button
        assert probe is not None and probe.isEnabled(), "探测按钮必须存在且可用"
        assert probe.text() == "探测可用模型"

        settings.ocr.vlm_model = ""
        monkeypatch.setattr(settings_dialog_module.QInputDialog, "getItem",
                            staticmethod(lambda *args, **kwargs: ("qwen-vl-max", True)))
        dialog._on_models_probed(["gpt-4o", "qwen-vl-max"], "")
        assert settings.ocr.vlm_model == "qwen-vl-max", "选中模型必须写回配置"
        assert probe.isEnabled() and probe.text() == "探测可用模型", "探测后按钮必须恢复"

        # 错误路径：弹警告框而不是选择框，已填模型保持不变
        settings.ocr.vlm_model = "gpt-4o"
        warnings: list[str] = []
        monkeypatch.setattr(settings_dialog_module.QMessageBox, "warning",
                            staticmethod(lambda *args, **kwargs: warnings.append(args[2])))
        dialog._on_models_probed([], "无法连接服务商")
        assert warnings == ["无法连接服务商"], "错误必须以警告框呈现"
        assert settings.ocr.vlm_model == "gpt-4o", "失败时不得改动已填模型"

        # 取消选择：不写回
        monkeypatch.setattr(settings_dialog_module.QInputDialog, "getItem",
                            staticmethod(lambda *args, **kwargs: ("gpt-4o", False)))
        dialog._on_models_probed(["gpt-4o"], "")
        assert settings.ocr.vlm_model == "gpt-4o"
    finally:
        dialog.close()


def test_library_open_editor_invokes_controller(settings, theme, sf_home):
    """历史库「在编辑器中打开」必须真的把图像交给控制器（而不是静默失败）。"""
    from snapforge.core.history import HistoryStore
    from snapforge.ui.library import LibraryWindow

    history = HistoryStore(db_path=Path(sf_home) / "lib.db",
                           image_dir=Path(sf_home) / "images",
                           thumb_dir=Path(sf_home) / "thumbs")
    item = history.add(_image(), kind="region", action="copy", save_file=True,
                       thumbnail_width=160)
    assert item is not None

    received: list[QImage] = []

    class Controller:
        capabilities = None

        def open_editor(self, image):  # noqa: ANN001
            received.append(image)
            return None

    library = LibraryWindow(settings, theme, history, controller=Controller())
    try:
        library.refresh()
        target = next(entry for entry in library._items if entry.id == item.id)
        library._open_editor_for(target)
        assert received, "控制器没有收到图像：右键菜单仍然是死路"
        assert received[0].width() == 320
    finally:
        library.close()
        history.close()


# --------------------------------------------------------------------------- #
# 录制产物剪贴板
# --------------------------------------------------------------------------- #
def _real_gif(path: Path) -> bytes:
    """用 Pillow 造一个**真正可解码**的 GIF。

    Qt 只能读不能写 GIF（``QImageWriter.supportedImageFormats()`` 里没有 gif），
    所以这里必须借 Pillow；没有 Pillow 就跳过而不是给一个假字节串 ——
    假字节串会让 ``loadFromData`` 失败，测试就会变成在测错误的分支。
    """
    pillow = pytest.importorskip("PIL.Image", reason="需要 Pillow 生成真实的 GIF")
    frames = [pillow.new("P", (8, 8), color=index) for index in (1, 2, 3)]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=120, loop=0)
    return path.read_bytes()


def test_set_clipboard_media_gif(qapp, tmp_path, monkeypatch):
    """GIF 必须同时提供动图原始数据、静态首帧、文件 URI 与路径文本。"""
    from snapforge.core import clipboard

    captured: dict = {}

    class FakeClipboard:
        def setMimeData(self, mime):  # noqa: N802
            captured["formats"] = set(mime.formats())
            captured["data"] = bytes(mime.data("image/gif"))
            captured["text"] = mime.text()
            captured["urls"] = [url.toLocalFile() for url in mime.urls()]
            captured["has_image"] = mime.hasImage()

    monkeypatch.setattr(clipboard, "_clipboard", lambda: FakeClipboard())

    gif = tmp_path / "clip.gif"
    payload = _real_gif(gif)

    kind = clipboard.set_clipboard_media(gif)
    assert kind == "GIF 动图"
    assert "image/gif" in captured["formats"], "缺少 image/gif，聊天窗口粘不出动图"
    assert captured["data"] == payload
    assert captured["has_image"], "缺少静态首帧，不支持动图的程序会粘不出东西"
    assert captured["urls"] == [str(gif)]
    assert captured["text"] == str(gif)


def test_set_clipboard_media_video_is_file(qapp, tmp_path, monkeypatch):
    """视频不应被读进内存，只作为文件附件 + 路径。"""
    from snapforge.core import clipboard

    captured: dict = {}
    big = tmp_path / "clip.mp4"
    big.write_bytes(b"\x00" * 64)

    class FakeClipboard:
        def setMimeData(self, mime):  # noqa: N802
            captured["formats"] = set(mime.formats())
            captured["text"] = mime.text()

    monkeypatch.setattr(clipboard, "_clipboard", lambda: FakeClipboard())
    kind = clipboard.set_clipboard_media(big)
    assert kind == "文件"
    assert "text/uri-list" in captured["formats"]
    assert captured["text"] == str(big)


def test_set_clipboard_media_missing_file(qapp, tmp_path):
    """文件不存在时返回空串且不抛异常。"""
    from snapforge.core.clipboard import set_clipboard_media

    assert set_clipboard_media(tmp_path / "nope.gif") == ""


def test_record_config_has_copy_after_stop():
    """默认必须开启「停止后复制到剪贴板」，否则用户拿不到 GIF。"""
    from snapforge.core.config import RecordConfig

    assert RecordConfig().copy_after_stop is True
    assert "copy_after_stop" in RecordConfig().__dataclass_fields__


# --------------------------------------------------------------------------- #
# 贴图尺寸（HiDPI）
# --------------------------------------------------------------------------- #
def test_pin_size_uses_device_pixel_ratio(settings, theme):
    """900×600 的设备像素图，在 dpr=1.5 下应显示为 600×400 逻辑像素。

    图刻意取小尺寸，避免触发 `_fit_scale_to_screen()` 的自动缩小 ——
    那会把「dpr 换算对不对」和「超出屏幕要不要缩」两件事混在一起测。
    """
    from snapforge.ui.pin import PinWindow

    image = _image(900, 600)
    image.setDevicePixelRatio(1.5)
    settings.pin.scale = 100
    window = PinWindow(image, settings, theme)
    try:
        assert window.width() == 600, f"实际 {window.width()}"
        assert window.height() == 400, f"实际 {window.height()}"
    finally:
        window.close()


def test_pin_never_exceeds_screen(settings, theme):
    """超大截图（4K）贴图后必须完整落在屏幕内。"""
    from PySide6.QtGui import QGuiApplication

    from snapforge.ui.pin import PinWindow

    image = _image(3840, 2160)
    image.setDevicePixelRatio(1.0)
    window = PinWindow(image, settings, theme)
    try:
        screen = QGuiApplication.screenAt(window.pos()) or QGuiApplication.primaryScreen()
        if screen is None:
            pytest.skip("无可用屏幕")
        area = screen.availableGeometry()
        assert window.width() <= area.width(), f"{window.width()} > {area.width()}"
        assert window.height() <= area.height(), f"{window.height()} > {area.height()}"
    finally:
        window.close()


def test_pin_without_dpr_keeps_original_size(settings, theme):
    """没有 dpr 信息时保持 1:1，避免把普通图片也缩小。"""
    from snapforge.ui.pin import PinWindow

    window = PinWindow(_image(400, 300), settings, theme)
    try:
        assert (window.width(), window.height()) == (400, 300)
    finally:
        window.close()
