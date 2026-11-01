"""截图工具条摆放位置回归：必须贴在**选区正下方**，不能飘到屏幕左下角.

用户报告的原话：「首次自定义截图拉方框后，悬浮工具条没有显示到方框下面的
正确位置，而是出现在屏幕左下角，需要重新调整方框后才正常」。

根因在 :meth:`CaptureToolbar.reposition`：它只算「工具条中心 = 选区中心」，
再把结果夹进屏幕。工具条宽 889px，而 1366/1280 屏上大多数选区都比它窄；
只要选区中心偏左一点，``center - 889/2`` 就是负数，夹边后 x=6 —— 正好是
屏幕左边缘。再加上选区靠下时 y 也被夹到底边，视觉上就是「跑到左下角」。

正确行为：居中放得下就居中；放不下就**与选区对齐**（左半屏贴选区左边，
右半屏贴选区右边），始终在选区正下方，而不是脱离选区飘到屏幕角落。
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QRectF  # noqa: E402

from snapforge.ui.overlay.toolbar import CaptureToolbar  # noqa: E402

pytestmark = pytest.mark.usefixtures("qapp")

_SCREEN = QRect(0, 0, 1280, 800)


def _place(toolbar: CaptureToolbar, selection: QRectF) -> QRect:
    """按覆盖层的方式摆放：锚点 = 选区底边中心。"""
    anchor = QPoint(int(selection.center().x()), int(selection.bottom()))
    toolbar.reposition(anchor, _SCREEN, selection)
    return toolbar.geometry()


def _toolbar(theme) -> CaptureToolbar:
    toolbar = CaptureToolbar(theme)
    toolbar.set_state(has_selection=True, tool="")
    return toolbar


# --------------------------------------------------------------------------- #
# 居中能放下：保持居中
# --------------------------------------------------------------------------- #
def test_centered_selection_keeps_toolbar_centered(theme):
    toolbar = _toolbar(theme)
    try:
        selection = QRectF(400, 200, 480, 300)   # 中心 x=640，居中放得下
        geo = _place(toolbar, selection)
        expected = int(selection.center().x()) - geo.width() // 2
        assert abs(geo.x() - expected) <= 1, (
            f"选区居中时工具条也应居中：got x={geo.x()} want {expected}")
    finally:
        toolbar.deleteLater()


def test_wide_selection_centers_under_it(theme):
    toolbar = _toolbar(theme)
    try:
        selection = QRectF(60, 150, 1150, 400)
        geo = _place(toolbar, selection)
        expected = int(selection.center().x()) - geo.width() // 2
        assert abs(geo.x() - expected) <= 1
    finally:
        toolbar.deleteLater()


# --------------------------------------------------------------------------- #
# 居中放不下：与选区对齐，不跑到屏幕角落
# --------------------------------------------------------------------------- #
def test_narrow_left_selection_aligns_to_its_left_edge(theme):
    """核心回归：窄选区偏左时，工具条必须贴在选区正下方，而不是 x=6。"""
    toolbar = _toolbar(theme)
    try:
        selection = QRectF(150, 300, 470, 400)   # 居中会算出负 x
        geo = _place(toolbar, selection)
        assert geo.x() != 6, "工具条被夹到屏幕左边缘（用户看到的「左下角」）"
        assert abs(geo.x() - selection.left()) <= 1, (
            f"应与选区左边缘对齐：got x={geo.x()} want {selection.left()}")
        assert geo.left() <= selection.center().x() <= geo.right(), (
            "工具条应覆盖选区中心，才算「在框下面」")
    finally:
        toolbar.deleteLater()


def test_narrow_right_selection_aligns_to_its_right_edge(theme):
    toolbar = _toolbar(theme)
    try:
        selection = QRectF(980, 300, 260, 400)   # 居中会越过右边界
        geo = _place(toolbar, selection)
        assert abs(geo.right() - int(selection.right())) <= 1, (
            f"应与选区右边缘对齐：got right={geo.right()} want {selection.right()}")
        assert geo.right() <= _SCREEN.right() - 5, "工具条不应超出让屏幕"
    finally:
        toolbar.deleteLater()


def test_toolbar_never_lands_in_a_screen_corner_for_mid_screen_boxes(theme):
    """扫一遍各种框选位置：工具条都不能退化到屏幕左右角落。"""
    toolbar = _toolbar(theme)
    bad = []
    try:
        for left in (40, 150, 300, 450, 600, 750, 900, 1050):
            for width in (200, 380, 520, 700):
                if left + width > _SCREEN.width():
                    continue
                selection = QRectF(left, 250, width, 300)
                geo = _place(toolbar, selection)
                # 工具条的水平中心不能离选区中心超过半个工具条宽太多
                drift = abs(geo.center().x() - selection.center().x())
                limit = max(geo.width(), int(selection.width())) // 2
                if drift > limit:
                    bad.append((selection.getRect(), geo.getRect(), drift))
    finally:
        toolbar.deleteLater()
    assert not bad, f"这些框选下工具条明显偏离选区：{bad}"


# --------------------------------------------------------------------------- #
# 垂直方向：贴在选区下方；下方放不下时翻到上方
# --------------------------------------------------------------------------- #
def test_toolbar_sits_below_the_selection(theme):
    toolbar = _toolbar(theme)
    try:
        selection = QRectF(400, 200, 480, 300)
        geo = _place(toolbar, selection)
        assert geo.top() >= int(selection.bottom()), (
            f"工具条应在选区下方：toolbar.top={geo.top()} "
            f"selection.bottom={selection.bottom()}")
        assert geo.top() - int(selection.bottom()) <= 20, "间距不应过大"
    finally:
        toolbar.deleteLater()


def test_toolbar_flips_above_when_no_room_below(theme):
    toolbar = _toolbar(theme)
    try:
        selection = QRectF(400, 600, 480, 190)   # 底边贴到屏幕底
        geo = _place(toolbar, selection)
        assert geo.bottom() <= int(selection.top()), (
            f"下方放不下时应翻到选区上方：toolbar.bottom={geo.bottom()} "
            f"selection.top={selection.top()}")
    finally:
        toolbar.deleteLater()


def test_toolbar_always_stays_inside_the_screen(theme):
    toolbar = _toolbar(theme)
    bad = []
    try:
        for left in (0, 30, 600, 1200):
            for top in (0, 200, 700):
                selection = QRectF(left, top, min(500, 1280 - left - 20),
                                   min(300, 800 - top - 20))
                geo = _place(toolbar, selection)
                if not _SCREEN.contains(geo):
                    bad.append((selection.getRect(), geo.getRect()))
    finally:
        toolbar.deleteLater()
    assert not bad, f"工具条跑出屏幕：{bad}"


# --------------------------------------------------------------------------- #
# 双屏 + 缩放：坐标换算（真实机型配置，DP-5/DP-1 各 2560x1440 @1.5x）
# --------------------------------------------------------------------------- #
class _FakeMonitor:
    def __init__(self, name, x, y, w, h, scale, logical, primary=False):
        self.name = name
        self.index = 0
        self.x, self.y, self.width, self.height = x, y, w, h
        self.scale = scale
        self.logical_x, self.logical_y, self.logical_width, self.logical_height = logical
        self.primary = primary


def test_selection_local_rect_is_relative_to_its_own_monitor():
    """第二块屏上的选区必须换算成该屏内的局部坐标，而不是相对原点。"""
    from snapforge.ui.overlay import capture_overlay

    shell = capture_overlay.CaptureOverlay.__new__(capture_overlay.CaptureOverlay)
    shell.virtual = (0, 0, 2560, 2880)
    bottom = _FakeMonitor("DP-5", 0, 1440, 2560, 1440, 1.5, (0, 1440, 1707, 960),
                          primary=True)
    shell.selection = QRectF(300, 2000, 600, 300)   # 原生像素，落在下屏

    local = capture_overlay.CaptureOverlay._selection_local_rect(shell, bottom)
    assert local is not None
    # 相对该屏左上角（y=1440）再除以 1.5
    assert abs(local.x() - 300 / 1.5) <= 0.5, f"x 换算错误：{local.x()}"
    assert abs(local.y() - (2000 - 1440) / 1.5) <= 0.5, f"y 换算错误：{local.y()}"
    assert abs(local.width() - 600 / 1.5) <= 0.5
    assert abs(local.height() - 300 / 1.5) <= 0.5


def test_toolbar_aligned_to_box_on_the_second_screen(theme):
    """下屏（DP-5）上框一个窄框：工具条要贴在框正下方，不能跑到屏幕左缘。

    这是用户实测报告的场景 —— 旧代码在两块 2560x1440 @1.5x 的屏幕上
    把 bbox 中心换算成负数后夹边，工具条就停在屏幕左下角。
    """
    toolbar = _toolbar(theme)
    bottom = _FakeMonitor("DP-5", 0, 1440, 2560, 1440, 1.5, (0, 1440, 1707, 960),
                          primary=True)
    screen_rect = QRect(bottom.logical_x, bottom.logical_y,
                        bottom.logical_width, bottom.logical_height)
    # 原生 (200,2250)-(700,2750) → 该屏局部逻辑坐标
    local = QRectF((200 - 0) / 1.5, (2250 - 1440) / 1.5, 500 / 1.5, 500 / 1.5)
    on_screen = QRectF(local)
    on_screen.translate(screen_rect.x(), screen_rect.y())
    anchor = QPoint(int(on_screen.center().x()), int(on_screen.bottom()))
    try:
        toolbar.reposition(anchor, screen_rect, on_screen)
        geo = toolbar.geometry()
        assert screen_rect.contains(geo), f"工具条跑出该屏：{geo.getRect()}"
        assert geo.top() >= int(on_screen.bottom()), (
            f"工具条应在选区下方：toolbar.top={geo.top()} "
            f"selection.bottom={on_screen.bottom()}")
        assert abs(geo.x() - int(on_screen.left())) <= 2, (
            f"窄框在左半屏时应与选区左缘对齐：got x={geo.x()} "
            f"want {on_screen.left():.0f}（旧实现会夹到屏幕左缘 x=6）")
    finally:
        toolbar.deleteLater()


def test_toolbar_position_stays_on_the_screen_it_is_anchored_to(theme):
    """工具条不能跨屏跑：锚在第二块屏时整体必须留在那一块屏里。"""
    toolbar = _toolbar(theme)
    bottom = _FakeMonitor("DP-5", 0, 1440, 2560, 1440, 1.5, (0, 1440, 1707, 960))
    screen_rect = QRect(bottom.logical_x, bottom.logical_y,
                        bottom.logical_width, bottom.logical_height)
    bad = []
    try:
        for left_ratio in (0.0, 0.25, 0.5, 0.75):
            for top_ratio in (0.0, 0.3, 0.6):
                x = screen_rect.x() + int(screen_rect.width() * left_ratio)
                y = screen_rect.y() + int(screen_rect.height() * top_ratio)
                sel = QRectF(x, y, 320, 200)
                anchor = QPoint(int(sel.center().x()), int(sel.bottom()))
                toolbar.reposition(anchor, screen_rect, sel)
                geo = toolbar.geometry()
                if not screen_rect.contains(geo):
                    bad.append((sel.getRect(), geo.getRect(), screen_rect.getRect()))
    finally:
        toolbar.deleteLater()
    assert not bad, f"工具条跑出锚定屏：{bad}"


# --------------------------------------------------------------------------- #
# 属性条出现后宽度变化，位置仍要跟着收边
# --------------------------------------------------------------------------- #
def test_wider_property_bar_still_keeps_toolbar_on_screen(theme):
    """选中工具后属性条会把工具条撑宽；此时仍不能跑出屏幕。"""
    toolbar = _toolbar(theme)
    try:
        selection = QRectF(150, 300, 470, 400)
        _place(toolbar, selection)
        toolbar.set_tool("rect")
        toolbar.set_state(has_selection=True, tool="rect",
                          region_size=(470, 400), region_pos=(150, 300))
        geo = toolbar.geometry()
        assert _SCREEN.contains(geo), f"属性条出现后工具条跑出屏幕：{geo.getRect()}"
    finally:
        toolbar.deleteLater()
