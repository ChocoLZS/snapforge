"""美化外框「功能有、必须看得见」回归：编辑器实时预览 + 截图浮条就地美化.

用户报告的原话：「边框美化功能一点效果都没有」。根因有两个：

1. 编辑器画布**只画底图和标注**，``apply_frame`` 只在复制/保存时才跑 ——
   侧栏里怎么调，画布都纹丝不动；
2. 美化只能进独立编辑器窗口，截图浮条上根本没有入口。

这里把两条链路都钉住：画布预览层与 ``frame_content_offset`` 的对齐恒等式、
``render_result`` 与预览的一致性（不能双重外框）、工具条美化属性条按键路由、
覆盖层美化模式的状态机（开关/快捷键/互斥）与 ``build_capture`` 的按动作烘焙。
"""

from __future__ import annotations

import dataclasses
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QKeyEvent, QPainter  # noqa: E402

from snapforge.core.config import FrameConfig  # noqa: E402
from snapforge.core.decorate import (  # noqa: E402
    apply_frame, frame_content_offset, frame_decor_rect,
)

_W, _H = 900, 700


# --------------------------------------------------------------------------- #
# 测试替身（与 test_annotation_tools 同款，只保留美化需要的部分）
# --------------------------------------------------------------------------- #
class _FakeManager:
    monitors: list = []
    virtual_rect = (0, 0, _W, _H)

    def monitor_at(self, x: int, y: int):  # noqa: ARG002
        return None

    def window_at(self, x: int, y: int):  # noqa: ARG002
        return None

    def cursor_position(self) -> tuple[int, int]:
        return (0, 0)


@pytest.fixture
def shell(settings, theme, frame_cfg):
    """「已在选区内」的覆盖层控制器（不启动抓屏）。"""
    from snapforge.core.capture.backends import Monitor
    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    manager = _FakeManager()
    manager.monitors = [Monitor(index=0, name="TEST-1", x=0, y=0, width=_W, height=_H,
                                scale=1.0, primary=True, logical=(0, 0, _W, _H))]
    shell = CaptureOverlay(manager, settings, theme, None)
    image = QImage(_W, _H, QImage.Format.Format_ARGB32)
    image.fill(QColor("#FFFFFF"))
    shell.frozen = image
    shell.virtual = (0, 0, _W, _H)
    shell.bounds = QRectF(0, 0, _W, _H)
    shell.monitors = list(manager.monitors)
    shell.selection = QRectF(200, 200, 300, 200)
    yield shell
    shell.close()


@pytest.fixture
def frame_cfg(settings):
    """把会话级 settings.frame 重置成已知值，结束后还原（防止跨用例污染）。"""
    frame = settings.frame
    backup = FrameConfig(**{f.name: getattr(frame, f.name)
                            for f in dataclasses.fields(FrameConfig)})
    for field in dataclasses.fields(FrameConfig):
        setattr(frame, field.name, getattr(FrameConfig(), field.name))
    yield frame
    for field in dataclasses.fields(FrameConfig):
        setattr(frame, field.name, getattr(backup, field.name))


def _key(shell, key: Qt.Key, modifiers=Qt.KeyboardModifier.NoModifier) -> bool:
    return shell.handle_key(QKeyEvent(QEvent.Type.KeyPress, key, modifiers))


# --------------------------------------------------------------------------- #
# 几何：offset 恒等式（画布预览对齐的根基）
# --------------------------------------------------------------------------- #
def test_frame_content_offset_matches_apply_frame_geometry():
    frame = FrameConfig(enabled=True, padding=12, radius=8, shadow=20)
    ox, oy = frame_content_offset(frame)
    assert (ox, oy) == (12 + 40, 12 + 40), "阴影下坠只延伸底边，不移内容"
    base = QImage(100, 80, QImage.Format.Format_ARGB32)
    base.fill(QColor("#888888"))
    composed = apply_frame(base, frame)
    # 预览层靠这条恒等式把标注坐标对齐到成品图上
    assert composed.width() == base.width() + 2 * ox
    assert composed.height() == base.height() + 2 * oy + 20 // 3


def test_frame_offset_without_shadow_and_disabled():
    assert frame_content_offset(FrameConfig(enabled=True, padding=30, shadow=0)) == (30, 30)
    assert frame_content_offset(FrameConfig(enabled=False, padding=30, shadow=20)) == (0, 0)


def test_frame_decor_rect_covers_shadow_footprint():
    content = QRectF(10, 20, 100, 80)
    frame = FrameConfig(enabled=True, padding=10, shadow=20)
    rect = frame_decor_rect(content, frame)
    assert rect.left() == 10 - 50 and rect.top() == 20 - 50
    assert rect.width() == 100 + 100 and rect.height() == 80 + 100 + 20 // 3
    assert frame_decor_rect(content, FrameConfig(enabled=False)) == content


# --------------------------------------------------------------------------- #
# 编辑器画布：美化预览层
# --------------------------------------------------------------------------- #
def _solid_image(width: int, height: int, color: str) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    return image


def test_canvas_decor_preview_alignment(theme):
    from snapforge.ui.editor.canvas import AnnotationCanvas

    canvas = AnnotationCanvas(theme)
    canvas.resize(400, 300)
    canvas.set_image(_solid_image(100, 80, "#CC0000"))

    frame = FrameConfig(enabled=True, padding=10, radius=0, shadow=0,
                        background="solid", background_color="#0033AA")
    composed = apply_frame(canvas.image(), frame)
    offset_x, offset_y = frame_content_offset(frame)
    canvas.set_decor_preview(composed, QPointF(offset_x, offset_y))

    assert canvas._decor is not None and canvas._decor.width() == 120
    grabbed = canvas.grab().toImage()
    base_top_left = canvas.to_widget(QPointF(0, 0))
    # 外框区域（内容外、外框内）= 背景色；内容区仍是原图红色
    assert grabbed.pixelColor(int(base_top_left.x()) - 5,
                              int(base_top_left.y()) - 5) == QColor("#0033AA")
    assert grabbed.pixelColor(int(base_top_left.x()) + 10,
                              int(base_top_left.y()) + 10) == QColor("#CC0000")


def test_canvas_decor_clear_restores_base_view(theme):
    from snapforge.ui.editor.canvas import AnnotationCanvas

    canvas = AnnotationCanvas(theme)
    canvas.resize(400, 300)
    canvas.set_image(_solid_image(100, 80, "#CC0000"))
    frame = FrameConfig(enabled=True, padding=10, shadow=0,
                        background="solid", background_color="#0033AA")
    canvas.set_decor_preview(apply_frame(canvas.image(), frame), QPointF(10, 10))
    assert canvas._decor is not None
    canvas.set_decor_preview(None, QPointF(0, 0))
    assert canvas._decor is None
    grabbed = canvas.grab().toImage()
    center = canvas.to_widget(QPointF(50, 40))
    assert grabbed.pixelColor(int(center.x()), int(center.y())) == QColor("#CC0000")


# --------------------------------------------------------------------------- #
# 编辑器窗口：改动 → 预览刷新，render_result 与预览一致（不双重外框）
# --------------------------------------------------------------------------- #
def test_editor_beautify_has_live_preview(settings, theme, frame_cfg):
    from snapforge.core.capture import Capture
    from snapforge.ui.editor import EditorWindow

    capture = Capture(image=_solid_image(320, 200, "#CC0000"), kind="region",
                      rect=(0, 0, 320, 200))
    window = EditorWindow(capture, settings, theme)
    try:
        assert window.canvas._decor is None, "美化未启用时不应有预览层"
        frame_cfg.enabled = True
        frame_cfg.padding = 24
        frame_cfg.shadow = 0
        frame_cfg.radius = 0
        frame_cfg.background = "solid"
        frame_cfg.background_color = "#0033AA"
        window._refresh_decor_preview()

        decor = window.canvas._decor
        assert decor is not None, "启用美化后画布上必须出现预览层（用户报告的缺陷）"
        assert (decor.width(), decor.height()) == (320 + 48, 200 + 48)

        result = window.render_result()
        assert (result.width(), result.height()) == (decor.width(), decor.height()), \
            "导出结果与画布预览必须同尺寸（外框只套一层）"

        frame_cfg.enabled = False
        window._refresh_decor_preview()
        assert window.canvas._decor is None
    finally:
        window.close()


def test_editor_watermark_has_live_preview_without_frame(settings, theme, frame_cfg):
    """水印单独开启（美化外框关闭）也必须实时预览 —— 用户报告的缺陷。

    旧实现 ``_refresh_decor_preview`` 只在 ``frame.enabled`` 时渲染预览层，
    单开水印时画布纹丝不动，要等导出/复制才能看到水印。
    """
    from snapforge.core.capture import Capture
    from snapforge.ui.editor import EditorWindow

    capture = Capture(image=_solid_image(320, 200, "#CC0000"), kind="region",
                      rect=(0, 0, 320, 200))
    window = EditorWindow(capture, settings, theme)
    try:
        frame_cfg.enabled = False
        settings.watermark.enabled = True
        settings.watermark.text = "© SnapForge"
        window._refresh_decor_preview()

        decor = window.canvas._decor
        assert decor is not None, "启用水印后画布上必须出现预览层"
        assert (decor.width(), decor.height()) == (320, 200), \
            "无外框时预览层与原图同尺寸（水印不改画幅）"

        base = window.canvas.image()
        changed = any(decor.pixel(x, y) != base.pixel(x, y)
                      for x in range(decor.width() - 90, decor.width(), 6)
                      for y in range(decor.height() - 50, decor.height(), 5))
        assert changed, "水印必须真的画进了预览图（右下角应有像素变化）"

        result = window.render_result()
        assert (result.width(), result.height()) == (decor.width(), decor.height()), \
            "导出与预览必须同尺寸（不能预览一套、导出另一套）"

        settings.watermark.enabled = False
        window._refresh_decor_preview()
        assert window.canvas._decor is None, "关闭水印后预览层应清除"
    finally:
        window.close()


def test_editor_shape_change_schedules_preview_refresh(settings, theme, frame_cfg):
    from snapforge.core.capture import Capture
    from snapforge.ui.editor import EditorWindow

    capture = Capture(image=_solid_image(320, 200, "#CC0000"), kind="region",
                      rect=(0, 0, 320, 200))
    window = EditorWindow(capture, settings, theme)
    try:
        frame_cfg.enabled = True
        window._preview_timer.stop()
        window._on_shapes_changed()
        assert window._preview_timer.isActive(), "标注变化后必须调度美化预览刷新"
    finally:
        window.close()


# --------------------------------------------------------------------------- #
# 截图浮条：美化按钮 + 属性条 + 按键路由
# --------------------------------------------------------------------------- #
def test_toolbar_beautify_property_bar_routes_frame_keys(theme):
    from snapforge.ui.overlay.toolbar import CaptureToolbar

    toolbar = CaptureToolbar(theme)
    frame = FrameConfig(enabled=True, background="solid", background_color="#101014",
                        padding=24, radius=8, shadow=0, border_width=2)
    toolbar.set_decorate(True, frame)
    assert toolbar.decorate_button.isChecked()
    assert toolbar.property_bar._frame is frame
    for key in ("enabled", "background", "padding", "radius", "shadow",
                "border_width", "border_color"):
        assert key in toolbar.property_bar._widgets, f"美化属性缺控件：{key}"

    frame_events: list[tuple[str, object]] = []
    style_events: list[tuple[str, object]] = []
    toolbar.frame_changed.connect(lambda k, v: frame_events.append((k, v)))
    toolbar.style_changed.connect(lambda k, v: style_events.append((k, v)))

    slider = toolbar.property_bar._slider_padding
    slider.setValue(64)
    assert frame_events == [("padding", 64)], "美化滑杆必须走 frame_changed 通道"

    segment = toolbar.property_bar._segment_background
    segment[1].click()   # 纯色
    assert frame_events[-1] == ("background", "solid")

    toolbar.set_decorate(False, frame)
    assert not toolbar.decorate_button.isChecked()
    assert toolbar.property_bar._frame is None


def test_toolbar_style_keys_still_route_to_style_changed(theme):
    from snapforge.core.annotate import Style
    from snapforge.ui.overlay.toolbar import CaptureToolbar

    toolbar = CaptureToolbar(theme)
    toolbar.set_decorate(True, FrameConfig(enabled=False))
    toolbar.set_decorate(False, None)
    toolbar.set_tool("rect")
    toolbar.update_style_display(Style())

    style_events: list[tuple[str, object]] = []
    toolbar.style_changed.connect(lambda k, v: style_events.append((k, v)))
    # 宽度用的是圆点预设（不是滑杆）；mousePressEvent 只做 picked.emit，事件参数不参与
    toolbar.property_bar._width_buttons[3].mousePressEvent(None)   # 预设 5 px
    assert style_events == [("width", 5)], "标注样式不得被误路由到 frame_changed"


def test_toolbar_record_quick_menu_updates_settings(theme, settings, monkeypatch):
    """录屏按钮旁的小箭头：格式/画质/GIF 帧率不进设置页就能改，且立即持久化。

    用户反馈：录屏按钮没有二级菜单，设置里的 fps 也不生效（被画质档位
    无条件覆盖）。这里钉住快速菜单的三条通道都写回 settings.record。
    """
    from snapforge.ui.overlay.toolbar import CaptureToolbar

    toolbar = CaptureToolbar(theme, settings=settings)
    menu = toolbar._build_record_menu()
    assert menu is not None
    titles = [action.text() for action in menu.actions() if action.text()]
    assert "输出格式" in titles and "画质档位" in titles and "GIF 帧率" in titles

    notified: list[str] = []
    monkeypatch.setattr(settings, "notify", lambda section="*", **_: notified.append(section))

    # 当前值必须呈选中态
    fps_menu = next(a for a in menu.actions() if a.text() == "GIF 帧率").menu()
    current = next(a for a in fps_menu.actions() if a.isChecked())
    assert current.text() == f"{settings.record.gif_fps} fps"

    # GIF 帧率 20 → settings.record.gif_fps 且 notify("record")
    next(a for a in fps_menu.actions() if a.text() == "20 fps").trigger()
    assert settings.record.gif_fps == 20
    assert notified == ["record"], "快速设置必须立即持久化"

    fmt_menu = next(a for a in menu.actions() if a.text() == "输出格式").menu()
    next(a for a in fmt_menu.actions() if a.text() == "MP4 视频").trigger()
    assert settings.record.format == "mp4"

    quality_menu = next(a for a in menu.actions() if a.text() == "画质档位").menu()
    next(a for a in quality_menu.actions() if a.text().startswith("自定义")).trigger()
    assert settings.record.quality_preset == "custom"


def test_toolbar_record_menu_without_settings_is_noop(theme):
    """未接 settings 的旧构造（测试/兼容路径）：菜单返回 None，不炸。"""
    from snapforge.ui.overlay.toolbar import CaptureToolbar

    toolbar = CaptureToolbar(theme)
    assert toolbar._build_record_menu() is None


def test_toolbar_record_menu_can_launch_fullscreen_record(theme, settings):
    """录屏快速菜单顶部的「立即全屏录制」：触发后发出 record-fullscreen 动作。

    托盘精简为单一截图入口后，全屏录制必须也能只靠工具条触达。
    """
    from snapforge.ui.overlay.toolbar import CaptureToolbar

    toolbar = CaptureToolbar(theme, settings=settings)
    received: list[str] = []
    toolbar.action_requested.connect(received.append)
    menu = toolbar._build_record_menu()
    fullscreen = next(a for a in menu.actions() if a.text().startswith("立即全屏录制"))
    fullscreen.trigger()
    assert received == ["record-fullscreen"]


def test_overlay_record_fullscreen_action_skips_capture(settings, theme):
    """「立即全屏录制」：遮罩退出并上报动作，不要求先框选。"""
    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    manager = _FakeManager()
    overlay = CaptureOverlay(manager, settings, theme, None)
    try:
        emitted: list[tuple[object, str]] = []
        overlay.finished.connect(lambda capture, action: emitted.append((capture, action)))
        overlay.frozen = QImage(_W, _H, QImage.Format.Format_ARGB32)
        overlay.virtual = (0, 0, _W, _H)
        overlay.bounds = QRectF(0, 0, _W, _H)
        overlay._on_action("record-fullscreen")
        assert overlay._finished, "动作后遮罩必须退出"
        assert emitted == [(None, "record-fullscreen")]
    finally:
        overlay.close()


# --------------------------------------------------------------------------- #
# 覆盖层：美化模式状态机 + 烘焙 + 预览绘制
# --------------------------------------------------------------------------- #
def test_decorate_mode_requires_selection(settings, theme, frame_cfg):
    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    manager = _FakeManager()
    overlay = CaptureOverlay(manager, settings, theme, None)
    try:
        overlay.frozen = QImage(_W, _H, QImage.Format.Format_ARGB32)
        overlay.virtual = (0, 0, _W, _H)
        overlay.bounds = QRectF(0, 0, _W, _H)
        overlay.selection = None
        overlay.set_decorate_mode(True)
        assert overlay.decorate_mode is False
        assert frame_cfg.enabled is False
        assert "框选" in overlay.hint_text
    finally:
        overlay.close()


def test_decorate_mode_toggle_and_esc(settings, theme, shell, frame_cfg):
    shell.set_decorate_mode(True)
    assert shell.decorate_mode and frame_cfg.enabled is True
    assert "美化" in shell.hint_text

    assert _key(shell, Qt.Key.Key_Escape) is True
    assert shell.decorate_mode is False and frame_cfg.enabled is False
    assert shell._finished is False, "Esc 应先退出美化，而不是取消整次截图"

    assert _key(shell, Qt.Key.Key_F) is True
    assert shell.decorate_mode is True
    assert _key(shell, Qt.Key.Key_F) is True
    assert shell.decorate_mode is False


def test_annotation_tool_exits_decorate_mode(settings, theme, shell, frame_cfg):
    shell.set_decorate_mode(True)
    shell.set_tool("rect")
    assert shell.decorate_mode is False and frame_cfg.enabled is False


def test_frame_property_writes_back_to_settings(settings, theme, shell, frame_cfg):
    shell._on_frame_changed("padding", 24)
    assert frame_cfg.padding == 24
    shell._on_frame_changed("gradient", ("#111111", "#222222"))
    assert (frame_cfg.gradient_from, frame_cfg.gradient_to) == ("#111111", "#222222")
    shell._on_frame_changed("border_width", 6)
    assert frame_cfg.border_width == 6


def test_build_capture_bakes_frame_only_for_output_actions(settings, theme, shell, frame_cfg):
    frame_cfg.enabled = True
    frame_cfg.padding = 20
    frame_cfg.shadow = 0
    frame_cfg.radius = 0
    frame_cfg.background = "solid"
    frame_cfg.background_color = "#0033AA"

    copied = shell.build_capture("copy")
    assert (copied.width, copied.height) == (300 + 40, 200 + 40), "复制结果必须带外框"

    for action in ("editor", "ocr", "scroll", "record"):
        raw = shell.build_capture(action)
        assert (raw.width, raw.height) == (300, 200), \
            f"{action} 不应烘焙外框"

    frame_cfg.enabled = False
    plain = shell.build_capture("copy")
    assert (plain.width, plain.height) == (300, 200)


def _paint_decor(shell, frame: FrameConfig) -> QImage:
    """在图像坐标下直接调用 OverlayWindow._draw_decor（dpr=1 → 恒等变换）。"""
    from snapforge.ui.overlay.capture_overlay import OverlayWindow

    selection = shell.selection
    decor = frame_decor_rect(selection, frame)
    margin = 40
    canvas = QImage(int(decor.width()) + margin * 2, int(decor.height()) + margin * 2,
                    QImage.Format.Format_ARGB32)
    canvas.fill(QColor("#FFFFFF"))
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(margin - decor.left(), margin - decor.top())
    stub = SimpleNamespace(overlay=shell)
    OverlayWindow._draw_decor(stub, painter, selection)
    painter.end()
    return canvas, decor, margin


def test_decor_preview_paints_background_outside_content(settings, theme, shell, frame_cfg):
    frame_cfg.enabled = True
    frame_cfg.padding = 20
    frame_cfg.shadow = 0
    frame_cfg.radius = 0
    frame_cfg.background = "solid"
    frame_cfg.background_color = "#0033AA"

    canvas, decor, margin = _paint_decor(shell, frame_cfg)
    # 外框内、内容外 = 背景色；内容区 = 原图白色
    assert canvas.pixelColor(int(decor.left()) + 5 - int(decor.left()) + margin + 5,
                             margin + 5) == QColor("#0033AA")
    content_topleft = shell.selection.topLeft()
    assert canvas.pixelColor(int(content_topleft.x()) - int(decor.left()) + margin + 10,
                             int(content_topleft.y()) - int(decor.top()) + margin + 10
                             ) == QColor("#FFFFFF")


def test_decor_preview_paints_gradient_and_shadow(settings, theme, shell, frame_cfg):
    frame_cfg.enabled = True
    frame_cfg.padding = 20
    frame_cfg.shadow = 20
    frame_cfg.radius = 0
    frame_cfg.background = "gradient"
    frame_cfg.gradient_from = "#FF0000"
    frame_cfg.gradient_to = "#0000FF"

    canvas, decor, margin = _paint_decor(shell, frame_cfg)
    top_left = canvas.pixelColor(int(decor.left()) - int(decor.left()) + margin + 2,
                                 int(decor.top()) - int(decor.top()) + margin + 2)
    bottom_right = canvas.pixelColor(int(decor.right()) - int(decor.left()) + margin - 3,
                                     int(decor.bottom()) - int(decor.top()) + margin - 3)
    assert top_left.red() > 180 and top_left.blue() < 90, "渐变左上角应偏红"
    assert bottom_right.blue() > 180 and bottom_right.red() < 90, "渐变右下角应偏蓝"

    # 阴影：外框左侧 10px 处必须比纯白暗
    outside = canvas.pixelColor(margin - 10, margin + int(decor.height()) // 2)
    assert outside != QColor("#FFFFFF"), "外框四周应有可见阴影"


@pytest.mark.parametrize("action", ["cancel", "pin", "copy"])
def test_overlay_releases_large_images_before_finished(shell, action):
    """即使 Python 仍持有会话，也应立即释放原图和预览缓存。"""
    shell.renderer.source = shell.frozen
    shell._blur_cache = shell.frozen.copy()
    shell._blur_cache_key = (1, 2)
    results = []
    shell.finished.connect(lambda capture, kind: results.append(
        (shell.frozen.isNull(), shell.renderer.source, shell._blur_cache, capture)))
    if action == "cancel":
        shell.cancel()
    else:
        shell._confirm(action)
    assert results[0][:3] == (True, None, None)
    if action != "cancel":
        assert results[0][3].is_valid
