"""贴图（PinWindow / PinManager）交互的回归测试.

对应用户反馈的三个问题与一个根因：

* 「贴图像透明的、点什么都没反应」—— 鼠标穿透曾被持久化为全局默认，
  之后每张新贴图都穿透（点击落到下层窗口）。现在穿透只作为单张贴图的
  会话内开关，不再持久化、不再被新贴图继承；
* 「左键点击应该进入编辑」—— 单击（位移 ≤ 6px）打开与截图一致的编辑器；
  按住拖动仍是移动、边缘拖动仍是缩放；
* 「悬停按 Esc 应关闭贴图」—— 贴图持焦点时 Esc 直接关闭（keyPressEvent）；
  悬停状态会通知管理器（X11 下由管理器动态抓取全局 Esc）。

另修复：restore_state 不再把单张贴图的 scale/opacity 写回全局默认。
"""

from __future__ import annotations

import json

import pytest

QImage = pytest.importorskip("PySide6.QtGui").QImage
QEvent = pytest.importorskip("PySide6.QtCore").QEvent
QMouseEvent = pytest.importorskip("PySide6.QtGui").QMouseEvent
QKeyEvent = pytest.importorskip("PySide6.QtGui").QKeyEvent
QRect = pytest.importorskip("PySide6.QtCore").QRect
PointF = pytest.importorskip("PySide6.QtCore").QPointF
Qt = pytest.importorskip("PySide6.QtCore").Qt

from snapforge.core.config import Settings
from snapforge.core.history import HistoryStore
from snapforge.ui.pin import PinManager, PinWindow
from snapforge.ui.theme import DARK


def _image(w: int = 300, h: int = 200) -> QImage:
    image = QImage(w, h, QImage.Format.Format_ARGB32)
    image.fill(0xFF336699)
    return image


def _mouse(window, etype, button, buttons, x: float, y: float,
           *, gx: float | None = None, gy: float | None = None) -> None:
    """构造真实坐标系的鼠标事件：x/y 是局部坐标，gx/gy 是全局坐标。"""
    top_left = window.frameGeometry().topLeft()
    global_pos = PointF(top_left.x() + (x if gx is None else gx),
                        top_left.y() + (y if gy is None else gy))
    event = QMouseEvent(etype, PointF(x, y), global_pos, button, buttons,
                        Qt.KeyboardModifier.NoModifier)
    if etype == QEvent.Type.MouseButtonPress:
        window.mousePressEvent(event)
    elif etype == QEvent.Type.MouseMove:
        window.mouseMoveEvent(event)
    else:
        window.mouseReleaseEvent(event)


def _press_release(window, *, x: float = 50.0, y: float = 50.0, dx: float = 0.0,
                   dy: float = 0.0) -> None:
    """按下并松开（dx/dy 同时作用于局部与全局，模拟真实拖动）。"""
    _mouse(window, QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton,
           Qt.MouseButton.LeftButton, x, y)
    if dx or dy:
        _mouse(window, QEvent.Type.MouseMove, Qt.MouseButton.LeftButton,
               Qt.MouseButton.LeftButton, x + dx, y + dy)
    _mouse(window, QEvent.Type.MouseButtonRelease, Qt.MouseButton.LeftButton,
           Qt.MouseButton.NoButton, x + dx, y + dy)


class _StubController:
    """记录 request_edit / set_pin_esc_grab 调用的控制器替身。"""

    def __init__(self) -> None:
        self.edits: list = []
        self.grabs: list[bool] = []

    def request_edit(self, image) -> None:
        self.edits.append(image)

    def set_pin_esc_grab(self, enabled: bool) -> None:
        self.grabs.append(enabled)


@pytest.fixture
def manager(qapp, settings, theme):  # noqa: ARG001
    controller = _StubController()
    mgr = PinManager(settings, theme, controller=controller)
    mgr.controller = controller
    yield mgr, controller
    mgr.close_all()


# --------------------------------------------------------------------------- #
# 穿透不再持久化 / 不再被新贴图继承
# --------------------------------------------------------------------------- #
def test_new_pin_ignores_persisted_click_through(settings, theme):
    """历史遗留配置里 click_through=True 时，新贴图必须仍可交互。

    旧实现在 __init__ 里读取并应用该值 —— 一旦某次勾选过「鼠标穿透」，
    之后所有新贴图全部穿透，点击落到下层窗口，看起来"贴图是透明的"。
    """
    settings.pin.click_through = True
    window = PinWindow(_image(), settings, theme)
    try:
        assert not window.testAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents), \
            "新贴图不应继承持久化的鼠标穿透"
        assert window.windowOpacity() == pytest.approx(1.0), "贴图必须完全不透明"
    finally:
        window.close()


def test_pin_image_is_forced_opaque(settings, theme):
    """贴图必须与截图逐像素一致：带 alpha 的源图也要转成不透明 RGB32。"""
    from PySide6.QtCore import Qt as QtCore

    image = QImage(20, 10, QImage.Format.Format_ARGB32)
    image.fill(0x80FF0000)               # 半透明红：alpha=0x80
    window = PinWindow(image, settings, theme)
    try:
        assert not window.image.hasAlphaChannel(), "贴图图像仍带 alpha 通道"
        center = window.image.pixelColor(10, 5)
        assert center.alpha() == 255, "贴图图像 alpha 未强制为不透明"
        assert (center.red(), center.green(), center.blue()) == (255, 0, 0)
    finally:
        window.close()


def test_pin_has_no_opacity_menu(settings, theme):
    """按需求移除不透明度：右键菜单不得再有「不透明度」项，
    Ctrl+滚轮也只做缩放。"""
    import inspect

    window = PinWindow(_image(), settings, theme)
    try:
        # 菜单在 contextMenuEvent 里构建：源码层面不得再包含不透明度
        assert "不透明度" not in inspect.getsource(type(window).contextMenuEvent), \
            "右键菜单仍包含不透明度设置"
        assert "set_opacity" not in inspect.getsource(type(window).wheelEvent), \
            "Ctrl+滚轮仍在调整透明度"
    finally:
        window.close()


def test_click_through_toggle_does_not_persist(settings, theme):
    """穿透是单张贴图的会话内开关，绝不能写回全局配置。"""
    window = PinWindow(_image(), settings, theme)
    try:
        window.set_click_through(True)
        assert settings.pin.click_through is False, "穿透开关被持久化成全局默认"
        window.set_click_through(False)
        assert settings.pin.click_through is False
    finally:
        window.close()


# --------------------------------------------------------------------------- #
# 单击编辑 / 拖动移动
# --------------------------------------------------------------------------- #
def test_single_click_opens_editor(manager):
    mgr, controller = manager
    window = mgr.create(_image())
    _press_release(window)
    assert len(controller.edits) == 1, "单击贴图没有进入编辑"
    assert window.isVisible(), "编辑时贴图本身不应关闭"


def test_drag_moves_pin_without_opening_editor(manager):
    mgr, controller = manager
    window = mgr.create(_image())
    origin = (window.x(), window.y())
    # 按下后拖动 40px 再松开：不算单击
    _press_release(window, dx=40.0, dy=20.0)
    assert controller.edits == [], "拖动被误判为单击，打开了编辑器"
    assert (window.x(), window.y()) != origin, "拖动没有移动贴图"


def test_edge_resize_does_not_open_editor(manager):
    mgr, controller = manager
    window = mgr.create(_image())
    # 右下角边缘区域是缩放手柄
    _press_release(window, x=float(window.width() - 4),
                   y=float(window.height() - 4), dx=10.0, dy=0.0)
    assert controller.edits == [], "边缘缩放被误判为单击"


# --------------------------------------------------------------------------- #
# Esc 关闭
# --------------------------------------------------------------------------- #
def test_esc_closes_focused_pin(qapp, manager):  # noqa: ARG001
    mgr, controller = manager
    window = mgr.create(_image())
    assert window.isVisible()
    event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                      Qt.KeyboardModifier.NoModifier)
    window.keyPressEvent(event)
    assert not window.isVisible(), "Esc 没有关闭贴图"


def test_hover_notifies_manager_and_requests_esc_grab(manager):
    mgr, controller = manager
    window = mgr.create(_image())
    window.enterEvent(QEvent(QEvent.Type.Enter))
    assert mgr.hovered() is window
    assert controller.grabs == [True], "悬停时没有请求全局 Esc 抓取"
    window.leaveEvent(QEvent(QEvent.Type.Leave))
    assert mgr.hovered() is None
    assert controller.grabs == [True, False], "离开悬停时没有释放 Esc 抓取"


def test_close_hovered_closes_window(manager, qapp):  # noqa: ARG001
    mgr, controller = manager
    window = mgr.create(_image())
    mgr.set_hovered(window)
    mgr.close_hovered()
    qapp.processEvents()
    assert not window.isVisible(), "close_hovered 没有关闭悬停贴图"


# --------------------------------------------------------------------------- #
# 恢复状态不污染全局默认
# --------------------------------------------------------------------------- #
def test_restore_state_does_not_mutate_global_defaults(tmp_path, qapp, settings, theme):  # noqa: ARG001
    from PySide6.QtGui import QGuiApplication

    record_dir = tmp_path / "shots"
    record_dir.mkdir()
    from PIL import Image

    Image.new("RGBA", (40, 30), (90, 90, 90, 255)).save(record_dir / "p.png")

    settings.pin.remember_transform = True
    mgr = PinManager(settings, theme)
    mgr._state_path = tmp_path / "pins.json"  # noqa: SLF001
    mgr._state_path.write_text(json.dumps([{
        "path": str(record_dir / "p.png"), "x": 10, "y": 10,
        "scale": 0.5, "opacity": 60,
    }]), encoding="utf-8")

    restored = mgr.restore_state()
    try:
        assert restored == 1
        assert settings.pin.opacity == 100, "恢复贴图污染了全局默认透明度"
        assert settings.pin.scale == 100, "恢复贴图污染了全局默认缩放"
        pin = mgr.windows[0]
        # 透明度已整体移除：无论历史文件存了什么，贴图恒为不透明
        assert pin.windowOpacity() == pytest.approx(1.0)
        assert not pin.image.hasAlphaChannel()
        assert pin._scale == pytest.approx(0.5)
    finally:
        mgr.close_all()


@pytest.mark.parametrize("left,ratio", [(0, 1.0), (1920, 1.5), (-1920, 2.0)])
def test_pin_capture_stays_on_source_monitor(qapp, left, ratio):
    from snapforge.core.capture import Capture
    from snapforge.core.capture.backends import Monitor

    monitor = Monitor(1, "source", left, 0, 1920, 1080, ratio, False,
                      (left, 0, round(1920 / ratio), round(1080 / ratio)))
    source = Capture(_image(300, 180), (left + 120, 90, 300, 180), monitor=monitor)
    manager = PinManager(Settings(), DARK)
    try:
        window = manager.create_capture(source)
        assert window.geometry() == QRect(left + round(120 / ratio), round(90 / ratio),
                                          round(300 / ratio), round(180 / ratio))
        assert source.image.devicePixelRatio() == 1
    finally:
        manager.close_all()


def test_pin_frame_keeps_original_content_aligned(qapp):
    from snapforge.core.capture import Capture
    from snapforge.core.decorate import apply_frame, frame_content_offset

    settings = Settings()
    settings.frame.enabled = True
    settings.frame.padding = 12
    settings.frame.shadow = 6
    source = Capture(apply_frame(_image(), settings.frame), (120, 90, 300, 200))
    manager = PinManager(settings, DARK)
    try:
        window = manager.create_capture(source)
        dx, dy = frame_content_offset(settings.frame)
        assert (window.x() + dx, window.y() + dy) == (120, 90)
    finally:
        manager.close_all()


def test_import_has_no_screen_anchor(qapp, monkeypatch):
    from unittest.mock import Mock
    from snapforge.core.capture import Capture, KIND_IMPORT

    manager = PinManager(Settings(), DARK)
    create = Mock()
    monkeypatch.setattr(manager, "create", create)
    source = Capture(_image(), (0, 0, 300, 200), kind=KIND_IMPORT)
    manager.create_capture(source)
    create.assert_called_once_with(source.image)
