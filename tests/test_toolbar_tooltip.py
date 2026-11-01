"""截图工具条悬停提示（HoverTip）的行为与覆盖率测试.

背景：截图期间键盘焦点始终由遮罩窗口持有，而 Qt 只在**激活窗口**里派发
``QEvent.ToolTip``。实测在真实遮罩里把鼠标移到工具条按钮上，按钮只收到
``Enter``/``MouseMove``，``setToolTip()`` 的文案一条都不显示。工具条上 30+
个图标没有悬停说明就等于没有说明，所以改成了自绘气泡 + 光标轮询。

这里守住三件事：
1. 每个图标按钮、每个属性控件都必须有悬停说明（不能有哑巴按钮）；
2. 气泡在宿主**未激活**时也能弹出（这正是原生 QToolTip 失效的场景）；
3. 气泡不抢焦点、不接收鼠标，离开即收、点击即收。
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QCursor, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QToolButton, QWidget  # noqa: E402

from snapforge.core.annotate import Style  # noqa: E402
from snapforge.ui.overlay.toolbar import (  # noqa: E402
    PROP_HINTS, PROP_LABELS, TOOL_DESCRIPTIONS, TOOL_GROUPS, TOOL_PROPS, CaptureToolbar)
from snapforge.ui.widgets.tooltip import HoverTip, ToolTipController  # noqa: E402

pytestmark = pytest.mark.usefixtures("qapp")

_FRAME_KEYS = ("enabled", "background", "gradient", "padding", "radius",
               "shadow", "border_width", "border_color")


def _hover_button(button: QWidget) -> None:
    """把虚拟光标移到控件中心（offscreen 平台也支持）。"""
    QCursor.setPos(button.mapToGlobal(button.rect().center()))
    QApplication.processEvents()


def _has_tooltip(widget: QWidget) -> bool:
    """控件自身或任一子孙带非空 tooltip。"""
    try:
        if widget.toolTip().strip():
            return True
        return any(child.toolTip().strip() for child in widget.findChildren(QWidget))
    except RuntimeError:  # pragma: no cover - 控件已在重建时销毁
        return False


# --------------------------------------------------------------------------- #
# 覆盖率：不能有哑巴图标
# --------------------------------------------------------------------------- #
def test_every_toolbar_button_has_a_tooltip(theme):
    toolbar = CaptureToolbar(theme)
    toolbar.set_state(has_selection=True, tool="rect")
    QApplication.processEvents()

    silent = []
    for button in toolbar.findChildren(QToolButton):
        if not button.toolTip().strip():
            silent.append(button.objectName() or type(button).__name__)
    assert not silent, f"这些按钮悬停时没有任何说明：{silent}"


def test_mode_buttons_explain_what_they_do(theme):
    """模式按钮的说明必须比图标名多一句「会发生什么」。"""
    toolbar = CaptureToolbar(theme)
    weak = []
    for name, button in toolbar.mode_buttons.items():
        text = button.toolTip().strip()
        if len(text) < 6 or text == name:
            weak.append((name, text))
    assert not weak, f"这些模式按钮的说明太薄：{weak}"


def test_tool_group_tooltip_describes_tool_and_variant_switch(theme):
    toolbar = CaptureToolbar(theme)
    for _group, _default, members in TOOL_GROUPS:
        for tool, _icon, label in members:
            toolbar.set_tool(tool)
            button = next(b for b in toolbar._groups.values() if b.current == tool)
            tip = button.toolTip()
            assert label in tip, f"{tool} 的提示里没有工具名：{tip!r}"
            assert TOOL_DESCRIPTIONS[tool] in tip, (
                f"{tool} 的提示里没有一句功能说明：{tip!r}")
            if len(members) > 1:
                assert "再点一次切换同族工具" in tip, (
                    f"{tool} 属于多成员组，提示应说明如何切换同族：{tip!r}")


def test_every_tool_exposes_hover_hints_in_property_bar(theme):
    """属性条里每个控件都要能说清自己是干什么的。"""
    from snapforge.ui.overlay.toolbar import _PropertyBar

    bar = _PropertyBar(theme)
    style = Style()
    silent: list[str] = []
    for tool, keys in TOOL_PROPS.items():
        bar.update_for(tool, style)
        for key in keys:
            widget = bar._widgets.get(key)
            if widget is None:
                continue
            if not _has_tooltip(widget):
                silent.append(f"{tool}.{key}")
    assert not silent, f"这些属性控件悬停时没有任何说明：{silent}"

    bar.update_frame_controls(_FrameStub())
    for key in _FRAME_KEYS:
        widget = bar._widgets.get(key)
        assert widget is not None, f"美化属性 {key} 没有控件"
        assert _has_tooltip(widget), f"美化属性 {key} 没有悬停说明"


def test_property_hints_cover_every_property_key():
    """新增属性键时必须同时补一句悬停说明，否则用户只能猜滑杆的作用。"""
    used = {key for keys in TOOL_PROPS.values() for key in keys} | set(_FRAME_KEYS)
    missing = sorted(used - set(PROP_HINTS))
    assert not missing, f"这些属性有控件但没有悬停说明：{missing}"
    assert set(PROP_HINTS) <= set(PROP_LABELS) | set(_FRAME_KEYS), (
        "PROP_HINTS 里有拼错的键（既不是 Style 属性也不是美化属性）")


def test_colour_swatches_show_name_and_hex(theme):
    """色板提示给「中文色名 + HEX」，只给 HEX 用户还得自己脑补颜色。"""
    from snapforge.ui.overlay.toolbar import _PropertyBar

    bar = _PropertyBar(theme)
    bar.update_for("rect", Style())
    swatches = bar._swatches
    assert swatches, "色板没有建出来"
    for swatch in swatches:
        tip = swatch.toolTip()
        assert swatch.color in tip, f"色板提示缺少 HEX：{tip!r}"
    first = swatches[0]
    assert any("\u4e00" <= ch <= "\u9fff" for ch in first.toolTip()), (
        f"色板提示缺少中文色名：{first.toolTip()!r}")


# --------------------------------------------------------------------------- #
# HoverTip 本体
# --------------------------------------------------------------------------- #
class _FrameStub:
    """美化属性条只需要这些字段。"""

    enabled = True
    background = "gradient"
    padding = 24
    radius = 12
    shadow = 8
    border_width = 1
    border_color = "#FFFFFF"


def test_hover_tip_is_input_transparent_and_focus_free(theme):
    tip = HoverTip(theme)
    flags = tip.windowFlags()
    assert flags & Qt.WindowType.WindowTransparentForInput
    assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
    assert tip.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert tip.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert tip.focusPolicy() == Qt.FocusPolicy.NoFocus


def test_hover_tip_wraps_long_text_within_max_width(theme):
    tip = HoverTip(theme)
    long_text = "很长的说明文字，" * 30
    width, height = tip.size_for(long_text)
    max_width = tip._max_width
    assert width <= max_width, f"气泡宽度 {width} 超过 maxWidth {max_width}"
    assert height > tip._pad_y * 2, "长文本没有折行成多行"


def test_hover_tip_flips_below_when_no_room_above(theme):
    tip = HoverTip(theme)
    screen = QApplication.primaryScreen().geometry()
    anchor = QRect(screen.left() + 100, screen.top() + 2, 40, 30)
    tip.show_text("顶部按钮", anchor)
    assert tip.y() >= anchor.bottom(), "上方空间不足时应翻到按钮下方"
    tip.hide()


# --------------------------------------------------------------------------- #
# 已映射窗口的尺寸/重绘契约（「滑动切换图标时文字被切掉」的回归）
# --------------------------------------------------------------------------- #
def test_tip_never_resizes_while_visible(theme):
    """改文案改尺寸时必须先收起，不能在已映射的窗口上 resize。

    这是两个悬停场景的差别：单独悬停一个图标时窗口处于隐藏态，首次映射就是
    最终尺寸；在图标之间滑动时窗口已映射，旧实现直接 resize + move，新尺寸的
    内容要等下一轮 expose 才画，合成器手里还是旧尺寸的纹理 —— 用户看到的就是
    「文字被切掉/被遮挡」。
    """
    tip = HoverTip(theme)
    events: list[tuple[bool, tuple[int, int]]] = []
    original_set_fixed_size = tip.setFixedSize

    def spy(width, height):  # noqa: ANN001
        events.append((tip.isVisible(), (int(width), int(height))))
        original_set_fixed_size(width, height)

    tip.setFixedSize = spy  # type: ignore[method-assign]
    tip.show()
    QApplication.processEvents()
    assert tip.isVisible()

    # 从短文案切到长文案、再切回：每次尺寸变化都不允许发生在可见状态。
    tip.show_text("取消 (Esc)", QRect(400, 400, 32, 32))
    tip.show_text("录屏快速设置（输出格式 / 画质档位 / GIF 帧率）", QRect(400, 400, 32, 32))
    tip.show_text("取消 (Esc)", QRect(400, 400, 32, 32))

    visible_resizes = [size for visible, size in events if visible]
    assert not visible_resizes, (
        f"这些尺寸是在气泡可见时改的（会留下被切的文字）：{visible_resizes}")
    assert len(events) >= 3, "测试没有覆盖到尺寸变化"
    tip.hide()
    tip.deleteLater()


def test_tip_paints_the_whole_text_area(theme):
    """绘制区域必须覆盖整个窗口 —— 任何裁切都会让字显示不全。

    旧实现在已映射窗口上 resize 后只 ``update()``，新区域要等下一轮 expose
    才画；这里断言每次显示后的绘制矩形就是窗口矩形，且文本行数放得下。
    """
    tip = HoverTip(theme)
    painted: list[tuple[int, int]] = []
    original_paint = tip.paintEvent

    def spy(event):  # noqa: ANN001
        painted.append((event.region().boundingRect().width(),
                        event.region().boundingRect().height()))
        original_paint(event)

    tip.paintEvent = spy  # type: ignore[method-assign]
    for text in ("复制到剪贴板 (Enter)",
                 "矩形 (R)\n拖动画框，可调粗细、填充与圆角\n再点一次切换同族工具（右键也可展开）"):
        tip.show_text(text, QRect(400, 400, 32, 32))
        QApplication.processEvents()
        painted.clear()
        tip.repaint()
        assert painted, "没有发生重绘"
        width, height = painted[-1]
        assert (width, height) == (tip.width(), tip.height()), (
            f"绘制区域 {width}x{height} 与窗口 {tip.width()}x{tip.height()} 不一致，"
            "文字会被裁切")
    tip.hide()
    tip.deleteLater()


def test_tip_window_always_matches_the_size_the_text_needs(theme):
    """每次显示后窗口尺寸都必须等于该文案所需尺寸，否则文字会被裁。"""
    tip = HoverTip(theme)
    texts = [
        "取消 (Esc)",
        "复制到剪贴板 (Enter)",
        "OCR 取字 (O)：识别选区里的文字",
        "录屏快速设置（输出格式 / 画质档位 / GIF 帧率）",
        "矩形 (R)\n拖动画框，可调粗细、填充与圆角\n再点一次切换同族工具（右键也可展开）",
    ]
    for text in texts:
        tip.show_text(text, QRect(500, 500, 32, 32))
        QApplication.processEvents()
        need = tip.size_for(text)
        assert (tip.width(), tip.height()) == need, (
            f"文案 {text[:12]!r} 需要 {need}，窗口却是 "
            f"{tip.width()}x{tip.height()}")
    tip.hide()
    tip.deleteLater()


def test_multiline_hint_is_taller_than_single_line(theme):
    """多行说明（同族工具）必须得到更高的气泡，否则后几行会被裁掉。"""
    tip = HoverTip(theme)
    single = tip.size_for("矩形 (R)")
    multi = tip.size_for(
        "矩形 (R)\n拖动画框，可调粗细、填充与圆角\n再点一次切换同族工具（右键也可展开）")
    lines = tip._font.pixelSize() and 3
    assert multi[1] > single[1], "多行文案的高度没有跟着增加"
    assert multi[1] >= single[1] + (lines - 1) * tip._font.pixelSize(), (
        f"高度 {multi[1]} 放不下 {lines} 行文字（单行 {single[1]}）")


# --------------------------------------------------------------------------- #
# 控制器：未激活窗口也能弹
# --------------------------------------------------------------------------- #
def _make_host(theme):
    host = QWidget()
    host.setGeometry(200, 200, 300, 80)
    host.show()
    button = QToolButton(host)
    button.setText("copy")
    button.setToolTip("复制到剪贴板 (Enter)")
    button.setGeometry(20, 20, 60, 32)
    button.show()
    QApplication.processEvents()
    return host, button


def _deactivate(host: QWidget) -> QWidget:
    """让另一个窗口成为激活窗口，模拟「焦点在截图遮罩上」的真实场景。"""
    blocker = QWidget()
    blocker.setGeometry(0, 0, 120, 120)
    blocker.show()
    blocker.activateWindow()
    QApplication.processEvents()
    if host.isActiveWindow():  # pragma: no cover - 平台不支持时退回弱断言
        blocker.hide()
    return blocker


def test_controller_shows_tip_without_active_window(theme):
    """核心回归：宿主窗口不是激活窗口时，气泡也必须出现。

    真实截图流程里键盘焦点一直在遮罩窗口上，工具条从来不是激活窗口；
    原生 QToolTip 正是在这种状态下彻底失效。
    """
    host, button = _make_host(theme)
    blocker = _deactivate(host)
    controller = ToolTipController(host, theme, delay_ms=0)
    controller.start()
    try:
        _hover_button(button)
        controller._on_poll()
        assert controller.tip.isVisible(), "未激活的宿主窗口上气泡没有出现"
        assert controller.tip.text == "复制到剪贴板 (Enter)"
        geometry = controller.tip.geometry()
        assert geometry.center().y() < button.mapToGlobal(button.rect().center()).y(), (
            "气泡应位于按钮上方")
    finally:
        controller.stop()
        host.close()
        host.deleteLater()
        blocker.deleteLater()


def test_controller_ignores_widgets_outside_host(theme):
    host, _button = _make_host(theme)
    outsider = QToolButton()
    outsider.setText("outside")
    outsider.setToolTip("不属于工具条的控件")
    outsider.setGeometry(600, 200, 80, 32)
    outsider.show()
    controller = ToolTipController(host, theme, delay_ms=0)
    controller.start()
    try:
        _hover_button(outsider)
        controller._on_poll()
        assert not controller.tip.isVisible(), "宿主之外的控件不应触发工具条气泡"
        assert controller.tip_target_at(
            outsider.mapToGlobal(outsider.rect().center())) is None
    finally:
        controller.stop()
        outsider.close()
        outsider.deleteLater()
        host.close()
        host.deleteLater()


def _click(widget: QWidget) -> None:
    """给控件派发一次左键按下（QWidget 会把它当 QMouseEvent 读字段，
    所以必须给真正的 QMouseEvent，不能塞一个裸 QEvent，否则段错误）。"""
    local = QPointF(widget.rect().center())
    event = QMouseEvent(QEvent.Type.MouseButtonPress, local,
                        QPointF(widget.mapToGlobal(widget.rect().center())),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


def test_controller_hides_on_click_and_stays_suppressed(theme):
    host, button = _make_host(theme)
    controller = ToolTipController(host, theme, delay_ms=0)
    controller.start()
    try:
        _hover_button(button)
        controller._on_poll()
        assert controller.tip.isVisible()

        _click(button)
        assert not controller.tip.isVisible(), "点击后气泡没有收起"

        controller._on_poll()
        assert not controller.tip.isVisible(), (
            "同一控件上点击后仍在弹提示（会挡住刚展开的菜单）")
    finally:
        controller.stop()
        host.close()
        host.deleteLater()


def test_controller_reappears_when_moving_to_another_button(theme):
    host, button = _make_host(theme)
    other = QToolButton(host)
    other.setText("save")
    other.setToolTip("保存文件 (Ctrl+S)")
    other.setGeometry(100, 20, 60, 32)
    other.show()
    QApplication.processEvents()
    controller = ToolTipController(host, theme, delay_ms=0)
    controller.start()
    try:
        _hover_button(button)
        controller._on_poll()
        assert controller.tip.isVisible()
        _click(button)
        assert not controller.tip.isVisible()

        _hover_button(other)
        controller._on_poll()
        assert controller.tip.isVisible(), "换到另一个按钮后气泡应重新出现"
        assert controller.tip.text == "保存文件 (Ctrl+S)"
    finally:
        controller.stop()
        host.close()
        host.deleteLater()


def test_controller_shows_tips_for_disabled_buttons(theme):
    """禁用按钮（例如缺少 OCR 依赖）也要能说明「为什么不能用」。"""
    host, button = _make_host(theme)
    button.setEnabled(False)
    button.setToolTip("OCR 不可用：请安装 tesseract-ocr")
    controller = ToolTipController(host, theme, delay_ms=0)
    controller.start()
    try:
        _hover_button(button)
        controller._on_poll()
        assert controller.tip.isVisible(), "禁用按钮上的提示没弹出来"
        assert "OCR 不可用" in controller.tip.text
    finally:
        controller.stop()
        host.close()
        host.deleteLater()


def test_disabled_buttons_get_an_actionable_reason(theme):
    """禁用按钮除了功能说明，还要告诉用户「怎么才能用」。"""
    toolbar = CaptureToolbar(theme)
    toolbar.set_state(has_selection=False, tool="")
    QApplication.processEvents()

    hint = toolbar.copy_button.toolTip()
    extra = toolbar._disabled_reason(toolbar.copy_button)
    assert "复制到剪贴板" in hint, f"禁用按钮丢了功能说明：{hint!r}"
    assert "框选" in extra, f"禁用按钮没有可执行的下一步：{extra!r}"
    # 已启用的按钮不该被追加「先框选」这类无关说明
    toolbar.set_state(has_selection=True, tool="rect")
    QApplication.processEvents()
    assert toolbar._disabled_reason(toolbar.copy_button) == ""
    toolbar.deleteLater()


def test_controller_does_not_pop_up_during_a_drag(theme, monkeypatch):
    """拖拽中（鼠标按键按下）不弹气泡，避免挡住正在拖的选区。"""
    host, button = _make_host(theme)
    controller = ToolTipController(host, theme, delay_ms=0)
    controller.start()
    _hover_button(button)
    controller._on_poll()
    assert controller.tip.isVisible()

    class _Dragging:
        """只回答「左键按着」的假 QApplication（全局按键状态没法从测试里设）。"""

        @staticmethod
        def mouseButtons():
            return Qt.MouseButton.LeftButton

        @staticmethod
        def widgetAt(pos):
            return QApplication.widgetAt(pos)

    monkeypatch.setattr("snapforge.ui.widgets.tooltip.QApplication", _Dragging)
    try:
        controller._on_poll()
        assert not controller.tip.isVisible(), "拖拽中仍然弹着提示气泡"
    finally:
        controller.stop()
        host.close()
        host.deleteLater()


def test_controller_stops_with_toolbar(theme):
    toolbar = CaptureToolbar(theme)
    toolbar.set_state(has_selection=True, tool="rect")
    toolbar.show()
    QApplication.processEvents()
    controller = toolbar.tip_controller
    controller._delay = 0.0
    _hover_button(toolbar.copy_button)
    controller._on_poll()
    assert controller.tip.isVisible()

    toolbar.hide()
    QApplication.processEvents()
    assert not controller.tip.isVisible(), "工具条隐藏后气泡还留在屏幕上"
    assert not controller._poll.isActive(), "工具条隐藏后仍在轮询光标"
    toolbar.deleteLater()


def test_tip_position_stays_on_screen(theme):
    """工具条贴在屏幕最下方/最上方时，气泡都不能跑出屏幕。"""
    screen = QApplication.primaryScreen().geometry()
    host = QWidget()
    host.setGeometry(screen.left() + 100, screen.bottom() - 100, 300, 80)
    host.show()
    button = QToolButton(host)
    button.setText("copy")
    button.setToolTip("复制到剪贴板 (Enter)")
    button.setGeometry(20, 20, 60, 32)
    button.show()
    QApplication.processEvents()
    controller = ToolTipController(host, theme, delay_ms=0)
    controller.start()
    try:
        _hover_button(button)
        controller._on_poll()
        assert controller.tip.isVisible()
        geometry = controller.tip.geometry()
        assert screen.contains(geometry), (
            f"气泡跑出屏幕：气泡={geometry.getRect()} 屏幕={screen.getRect()}")
    finally:
        controller.stop()
        host.close()
        host.deleteLater()
