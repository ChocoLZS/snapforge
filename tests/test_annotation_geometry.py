"""标注工具的**几何语义**测试.

这里的每一个用例都来自真实缺陷。最典型的是箭头/直线：曾经的实现把所有形状统一走
``normalize_rect``（把两点归一成「左上→右下」的正矩形），于是「从左下拖到右上」
会被翻转成「左上→右下」—— 用户看到的现象就是"画左下到右上的线结果是横线"。

向量语义（line/arrow/pen）必须保留「起点→终点」的真实顺序；
矩形语义（rect/ellipse/highlight/redact）才需要 topLeft/bottomRight。
这两件事混在一个分支里，就是这个 bug 的根因。
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF  # noqa: E402

from snapforge.core.annotate import Shape, Style  # noqa: E402


@pytest.fixture
def overlay():
    """只借用 ``_update_active_shape`` 的几何逻辑，不触发真实抓屏。"""

    class _Shell:
        active_shape = None
        _update_active_shape = None

    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    class _Overlay:
        active_shape = None
        _update_active_shape = CaptureOverlay._update_active_shape

    return _Overlay()


def _draw(overlay, kind, start, end, *, shift=False, ctrl=False):
    shape = Shape(kind=kind, style=Style())
    shape.points = [QPointF(*start)]
    overlay.active_shape = shape
    overlay._update_active_shape(QPointF(*end), shift=shift, control=ctrl)
    return shape.points


def _at(point, expected, tol=0.6):
    return abs(point.x() - expected[0]) < tol and abs(point.y() - expected[1]) < tol


# --------------------------------------------------------------------------- #
# 向量语义：方向必须保留
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", ["line", "arrow"])
@pytest.mark.parametrize("start,end", [
    ((100, 500), (700, 100)),     # 左下 → 右上（曾经的失败案例）
    ((700, 100), (100, 500)),     # 右上 → 左下
    ((100, 100), (700, 500)),     # 左上 → 右下
    ((700, 500), (100, 100)),     # 右下 → 左上
    ((100, 300), (700, 300)),     # 水平
    ((300, 100), (300, 500)),     # 垂直
])
def test_vector_shapes_keep_direction(overlay, kind, start, end):
    points = _draw(overlay, kind, start, end)
    assert _at(points[0], start), f"起点被移动了：{points[0]} != {start}"
    assert _at(points[1], end), f"终点被移动了：{points[1]} != {end}"


def test_arrow_ctrl_snaps_to_45_degrees(overlay):
    points = _draw(overlay, "arrow", (100, 100), (300, 300), ctrl=True)
    assert _at(points[0], (100, 100))
    dx, dy = points[1].x() - points[0].x(), points[1].y() - points[0].y()
    assert abs(abs(dx) - abs(dy)) < 1.0, f"45° 吸附失败：dx={dx} dy={dy}"


def test_arrow_ctrl_snaps_keeps_horizontal(overlay):
    points = _draw(overlay, "arrow", (100, 100), (500, 100), ctrl=True)
    assert _at(points[1], (500, 100)), "原本水平的线被 Ctrl 吸附拉歪了"


# --------------------------------------------------------------------------- #
# 矩形语义：归一化 + Shift 正方形
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", ["rect", "ellipse", "redact", "mosaic", "blur", "spotlight"])
def test_rect_shapes_are_normalized(overlay, kind):
    """无论往哪个方向拖， topLeft 必须是左上角 —— 渲染时依赖这个约定。"""
    points = _draw(overlay, kind, (400, 500), (100, 200))
    assert _at(points[0], (100, 200)), f"{kind} 的 topLeft 不在左上角"
    assert _at(points[1], (400, 500)), f"{kind} 的 bottomRight 不在右下角"


@pytest.mark.parametrize("kind", ["rect", "ellipse"])
def test_rect_shift_makes_square(overlay, kind):
    points = _draw(overlay, kind, (100, 100), (400, 200), shift=True)
    width = points[1].x() - points[0].x()
    height = points[1].y() - points[0].y()
    assert abs(width - height) < 1.0, f"{kind} + Shift 不是正方形：{width}x{height}"


# --------------------------------------------------------------------------- #
# 自由笔 / 序号
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", ["pen", "highlight"])
def test_freehand_appends_points_without_reordering(overlay, kind):
    """荧光笔和画笔都是**自由笔**（荧光笔走 _draw_highlight 的粗半透明描边），
    不是矩形 —— 它们必须持续追加路径点，不能做矩形归一。"""
    shape = Shape(kind=kind, style=Style())
    shape.points = [QPointF(10, 10)]
    overlay.active_shape = shape
    for point in ((30, 40), (60, 20), (90, 80)):
        overlay._update_active_shape(QPointF(*point))
    assert len(shape.points) == 4, f"{kind} 没有持续追加路径点"
    assert _at(shape.points[-1], (90, 80)), f"{kind} 的最后一个点不是鼠标当前位置"


def test_number_is_single_click_placement(overlay):
    points = _draw(overlay, "number", (200, 200), (600, 400))
    assert len(points) == 1 and _at(points[0], (600, 400)), "序号应跟随当前点"


# --------------------------------------------------------------------------- #
# 有效性判定（太小的形状不该被提交）
# --------------------------------------------------------------------------- #
def test_tiny_shape_is_rejected(overlay):
    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    class _O:
        active_shape = None

    shell = _O()
    shell.active_shape = Shape(kind="rect", style=Style())
    shell.active_shape.points = [QPointF(10, 10), QPointF(11, 11)]
    # _shape_is_valid 是实例方法但只读形状字段，借用即可
    assert CaptureOverlay._shape_is_valid(shell, shell.active_shape) is False


# --------------------------------------------------------------------------- #
# 编辑器画布：曾经**同时**有同一个箭头 bug
# --------------------------------------------------------------------------- #
# 遮罩层修好之后，编辑器画布里的这段代码还是老样子（无条件 normalize_rect），
# 于是"在编辑器里画箭头，左下到右上还是错的"。两处必须一起修 —— 用户不会知道
# 自己遇到的是哪一层。
@pytest.fixture
def canvas(qapp):  # noqa: ARG001 - 需要 QApplication
    from snapforge.ui.editor.canvas import AnnotationCanvas
    from snapforge.ui.theme import DARK

    target = AnnotationCanvas(DARK)
    yield target
    target.deleteLater()


def _canvas_draw(canvas, kind, start, end, *, shift=False, ctrl=False):  # noqa: ANN001
    from PySide6.QtCore import Qt

    modifiers = Qt.KeyboardModifier.NoModifier
    if shift:
        modifiers |= Qt.KeyboardModifier.ShiftModifier
    if ctrl:
        modifiers |= Qt.KeyboardModifier.ControlModifier
    canvas.tool = kind
    canvas._draw_anchor = QPointF(*start)
    canvas.active_shape = canvas._new_shape(QPointF(*start))
    canvas._update_active_shape(QPointF(*end), modifiers)
    return canvas.active_shape.points


@pytest.mark.parametrize("kind", ["line", "arrow"])
@pytest.mark.parametrize("start,end", [
    ((100, 500), (700, 100)),
    ((700, 100), (100, 500)),
    ((100, 100), (700, 500)),
    ((700, 500), (100, 100)),
])
def test_canvas_vector_shapes_keep_direction(canvas, kind, start, end):
    points = _canvas_draw(canvas, kind, start, end)
    assert _at(points[0], start), f"{kind} 的起点被改了：{points[0]} != {start}"
    assert _at(points[1], end), f"{kind} 的终点被改了：{points[1]} != {end}"


def test_canvas_rect_is_normalised_around_the_press_point(canvas):
    """矩形从左下往右上拖：锚点必须留在按下处，不能自己往左上爬。

    这是「框不跟手 / 越拖越小」的根因 —— 曾经每帧拿被归一化过的 points[0] 当锚点，
    于是锚点一路向左上漂移。
    """
    points = _canvas_draw(canvas, "rect", (400, 500), (100, 200))
    assert _at(points[0], (100, 200))
    assert _at(points[1], (400, 500))

    # 连续移动（模拟真实拖拽的每一帧）后仍是同一个框
    from PySide6.QtCore import Qt

    canvas._draw_anchor = QPointF(400, 500)
    canvas.active_shape = canvas._new_shape(QPointF(400, 500))
    for step in ((350, 450), (300, 400), (200, 300), (100, 200)):
        canvas._update_active_shape(QPointF(*step), Qt.KeyboardModifier.NoModifier)
    points = canvas.active_shape.points
    assert _at(points[0], (100, 200)), f"锚点漂移了：{points[0]}"
    assert _at(points[1], (400, 500)), f"对角点不对：{points[1]}"


def test_canvas_text_keeps_its_anchor(canvas):
    """文字落点不能被矩形归一化搬走。"""
    points = _canvas_draw(canvas, "text", (300, 400), (600, 100))
    assert len(points) == 1
    assert _at(points[0], (300, 400)), f"文字落点漂到 {points[0]}"


def test_canvas_rejects_zero_length_pen(canvas):
    """点一下不拖不该提交一个看不见的画笔形状。"""
    canvas.tool = "pen"
    canvas._draw_anchor = QPointF(500, 500)
    shape = canvas._new_shape(QPointF(500, 500))
    assert not canvas._valid(shape), "零长度画笔被判为有效"

    shape.points.append(QPointF(500, 500))
    assert not canvas._valid(shape), "两个完全相同的点仍被判为有效"

    shape.points.append(QPointF(540, 520))
    assert canvas._valid(shape), "真实笔迹被判为无效"


# --------------------------------------------------------------------------- #
# 画布视图：锚点缩放 + 左键拖动平移
# --------------------------------------------------------------------------- #
def _make_canvas_with_image(canvas, width=800, height=600):
    from PySide6.QtGui import QImage

    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(0xFF336699)
    canvas.set_image(image, reset_view=True)
    return canvas


def test_zoom_keeps_cursor_anchor_point_still(canvas):
    """缩放锚点守恒：光标下的图像点在缩放前后必须是同一个点。

    旧实现把锚点补偿写反（``offset += after - before``），偏移被镜像放大，
    实际观感是"缩放永远朝着左上角跑"—— 用户反馈的原话。守恒的判据是：
    ``to_image(anchor)`` 在缩放前后相等。
    """
    _make_canvas_with_image(canvas)
    anchor = QPointF(canvas.width() * 0.7, canvas.height() * 0.3)
    before = canvas.to_image(anchor)
    canvas.zoom_to(canvas.zoom * 2.0, anchor=anchor)
    after = canvas.to_image(anchor)
    assert (after - before).manhattanLength() < 1e-6, (
        f"锚点漂移 {before} → {after}（缩放没有围绕光标）")
    # 小幅缩小：图像仍大于视口时锚点必须继续守恒
    #（缩到图像小于视口后 _clamp_offset 合法接管，锚点守恒不再成立）
    canvas.zoom_to(canvas.zoom * 0.8, anchor=anchor)
    again = canvas.to_image(anchor)
    assert (again - before).manhattanLength() < 1e-6


def test_left_drag_on_empty_area_pans_the_view(canvas):
    """默认（选择）模式下，左键拖空白 = 平移画布。

    先放大到图像大于视口再拖：避免 ``_clamp_offset`` 的 80 px 余量
    把小图限制在视口中央（那是正确的边界行为，但不属于本用例）。
    """
    _make_canvas_with_image(canvas)
    from PySide6.QtCore import QEvent, QPointF as QPf, Qt
    from PySide6.QtGui import QMouseEvent

    canvas.tool = None
    canvas.zoom_to(2.0)
    canvas._offset = QPf(400, 300)
    press = QMouseEvent(QEvent.Type.MouseButtonPress, QPf(200, 200),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    canvas.mousePressEvent(press)
    assert canvas._drag.mode == "pan", "左键拖空白没有进入平移模式"
    assert canvas._drag.offset_origin == QPf(400, 300)

    move = QMouseEvent(QEvent.Type.MouseMove, QPf(320, 180),
                       Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    canvas.mouseMoveEvent(move)
    delta = canvas._offset - QPf(400, 300)
    # offset = origin − 拖动位移/zoom：向右拖 → 内容跟手往右 → offset 减小
    assert abs(delta.x() + 120.0 / canvas.zoom) < 1e-6, f"水平平移量错误：{delta}"
    assert abs(delta.y() - 20.0 / canvas.zoom) < 1e-6, f"垂直平移量错误：{delta}"

    release = QMouseEvent(QEvent.Type.MouseButtonRelease, QPf(320, 180),
                          Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                          Qt.KeyboardModifier.NoModifier)
    canvas.mouseReleaseEvent(release)
    assert canvas._drag.mode == ""


def test_hand_tool_pans_with_left_drag(canvas):
    """小手工具：左键拖动 = 平移画布（显性入口），且不创建任何标注。

    用户反馈原话：「对截图的拖动是空格+鼠标左键，这个快捷方式还是有些隐藏」
    —— 工具条第一位的小手按钮就是给这个动作的可见入口。
    """
    _make_canvas_with_image(canvas)
    from PySide6.QtCore import QEvent, QPointF as QPf, Qt
    from PySide6.QtGui import QMouseEvent

    canvas.set_tool("hand")
    assert canvas.tool == "hand"
    assert canvas.cursor().shape() == Qt.CursorShape.OpenHandCursor

    canvas.zoom_to(2.0)
    canvas._offset = QPf(400, 300)
    press = QMouseEvent(QEvent.Type.MouseButtonPress, QPf(200, 200),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    canvas.mousePressEvent(press)
    assert canvas._drag.mode == "pan", "小手模式下左键必须进入平移"
    assert canvas.active_shape is None, "小手模式不得创建标注"
    assert canvas.cursor().shape() == Qt.CursorShape.ClosedHandCursor

    move = QMouseEvent(QEvent.Type.MouseMove, QPf(320, 180),
                       Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    canvas.mouseMoveEvent(move)
    delta = canvas._offset - QPf(400, 300)
    # offset = origin − 拖动位移/zoom：向右拖 → 内容跟手往右 → offset 减小
    assert abs(delta.x() + 120.0 / canvas.zoom) < 1e-6, f"水平平移量错误：{delta}"
    assert abs(delta.y() - 20.0 / canvas.zoom) < 1e-6, f"垂直平移量错误：{delta}"

    release = QMouseEvent(QEvent.Type.MouseButtonRelease, QPf(320, 180),
                          Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                          Qt.KeyboardModifier.NoModifier)
    canvas.mouseReleaseEvent(release)
    assert canvas._drag.mode == ""
    assert canvas.cursor().shape() == Qt.CursorShape.OpenHandCursor, "松手后应回到开手型"
    assert canvas.shapes == [], "小手模式下不得产生任何标注"


def test_switching_back_to_select_restores_arrow_and_blank_pan(canvas):
    """小手切回选择工具：光标恢复箭头，空白处左键拖动恢复平移。"""
    _make_canvas_with_image(canvas)
    from PySide6.QtCore import QEvent, QPointF as QPf, Qt
    from PySide6.QtGui import QMouseEvent

    canvas.set_tool("hand")
    canvas.set_tool(None)
    assert canvas.cursor().shape() == Qt.CursorShape.ArrowCursor

    press = QMouseEvent(QEvent.Type.MouseButtonPress, QPf(30, 30),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    canvas.mousePressEvent(press)
    assert canvas._drag.mode == "pan", "切回选择工具后空白拖动必须还是平移"


def test_left_drag_on_a_shape_still_moves_the_shape(canvas):
    """左键平移不能抢走形状的移动：点在形状上时仍然走 shape-move。"""
    from PySide6.QtCore import QEvent, QPointF as QPf, Qt
    from PySide6.QtGui import QMouseEvent

    _make_canvas_with_image(canvas)
    canvas.tool = None
    points = _canvas_draw(canvas, "rect", (300, 400), (600, 100))
    assert points, "矩形没有画上"
    # _canvas_draw 只构造 active_shape，不提交进 shapes —— 手动落库并选中
    canvas.shapes.append(canvas.active_shape)
    canvas.selected = canvas.active_shape
    canvas.active_shape = None
    canvas.set_tool(None)              # _canvas_draw 留下了 rect 工具，先回到选择模式
    # 未填充矩形的命中区域是边框带（不是内部）：点打在左边框上
    press = QMouseEvent(QEvent.Type.MouseButtonPress, canvas.to_widget(QPf(301, 250)),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    canvas.mousePressEvent(press)
    assert canvas._drag.mode == "shape-move", (
        f"点在形状上却进入了 {canvas._drag.mode!r}")


def test_wheel_zoom_reports_and_stays_in_bounds(canvas):
    _make_canvas_with_image(canvas)
    from PySide6.QtCore import QPoint, QPointF as QPf, Qt
    from PySide6.QtGui import QWheelEvent

    def _wheel(dy: int) -> QWheelEvent:
        # 参数顺序：pos, globalPos, pixelDelta, angleDelta, buttons, modifiers, phase, inverted
        return QWheelEvent(QPf(100, 100), QPf(canvas.mapToGlobal(QPf(100, 100))),
                           QPoint(0, 0), QPoint(0, dy), Qt.MouseButton.NoButton,
                           Qt.KeyboardModifier.NoModifier,
                           Qt.ScrollPhase.NoScrollPhase, False)

    before_zoom = canvas.zoom
    canvas.wheelEvent(_wheel(120))
    assert canvas.zoom > before_zoom, "滚轮向上没有放大"
    for _ in range(40):
        canvas.wheelEvent(_wheel(120))
    assert canvas.zoom <= 16.0 + 1e-9, "缩放上限失效"
    for _ in range(80):
        canvas.wheelEvent(_wheel(-120))
    assert canvas.zoom >= 0.05 - 1e-9, "缩放下限失效"
