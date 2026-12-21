"""每个标注工具的**端到端**行为测试（控制器级 + 像素级）.

与 ``test_annotation_geometry.py`` 只借一个几何方法不同，这里构造真实的
:class:`CaptureOverlay` 实例，用 ``on_press / on_move / on_release`` 走完整链路，
再对 ``build_capture()`` 的成图做像素断言 —— 用户报告的「功能有、但不能正常使用」
这类缺陷，几乎都只在「几何 → 渲染 → 烘焙」的整条链路上才暴露。

覆盖矩阵：15 个工具 × {四方向几何、零拖拽、1 像素拖拽、命中/选中/移动、
resize 手柄、撤销/重做}，另有 arrow/line/rect/ellipse/mosaic/blur/spotlight
的像素级断言，以及用户报告的「左下 → 右上画成横线」回归用例。

约定（与实现保持一致，测试即规格）：

* **向量语义**（line/arrow）保留「起点 → 终点」的真实顺序；
* **矩形语义**（rect/ellipse/redact/mosaic/blur/spotlight）归一成 topLeft/bottomRight；
* **自由笔迹**（pen/highlight/blur_brush）持续追加路径点；
* **单击落点**（text 跟随落点、number 跟随光标）。
"""

from __future__ import annotations

import os
from typing import Iterable

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, Qt, Signal  # noqa: E402
from PySide6.QtGui import QColor, QImage, QKeyEvent, QPainter  # noqa: E402

from snapforge.core.annotate import (KINDS, Shape, Style,  # noqa: E402
                                     apply_shapes, pixelate, text_bounding_rect)

# --------------------------------------------------------------------------- #
# 测试替身
# --------------------------------------------------------------------------- #
_SIZE = (900, 700)
_W, _H = _SIZE

TOOLS = ("rect", "ellipse", "arrow", "line", "pen", "highlight",
         "text", "number", "mosaic", "blur", "blur_brush", "frosted", "gel", "redact", "spotlight")
VECTOR_KINDS = ("line", "arrow")
FREEHAND_KINDS = ("pen", "highlight", "blur_brush")
RECT_KINDS = ("rect", "ellipse", "redact", "mosaic", "blur", "frosted", "gel", "spotlight")
#: 支持「两次点击式」绘制的工具（点落点 → 移动拉长 → 再点收尾）
ANCHOR_KINDS = VECTOR_KINDS + RECT_KINDS

#: 四个拖拽方向：左下→右上（用户报告的那一种）、右上→左下、左上→右下、右下→左上
DIRECTIONS = (
    ((100, 500), (700, 100)),
    ((700, 100), (100, 500)),
    ((100, 100), (700, 500)),
    ((700, 500), (100, 100)),
)


class _FakeManager:
    """只提供控制器会用到的只读接口：不抓屏、不枚举窗口。"""

    def __init__(self) -> None:
        self.monitors: list = []
        self.virtual_rect = (0, 0, _W, _H)

    def monitor_at(self, x: int, y: int):  # noqa: ARG002 - 测试替身
        return None

    def window_at(self, x: int, y: int):  # noqa: ARG002 - 测试替身
        return None

    def cursor_position(self) -> tuple[int, int]:
        return (0, 0)


class _FakeEditor:
    """替身编辑框：``_settle_text_popup`` 会读它的 ``toPlainText``。"""

    def __init__(self, text: str = "") -> None:
        self._text = text

    def toPlainText(self) -> str:  # noqa: N802 - 对齐 Qt 命名
        return self._text

    def setPlainText(self, text: str) -> None:  # noqa: N802 - 对齐 Qt 命名
        self._text = text


class _FakeTextPopup(QObject):
    """替身输入框：只暴露控制器真正连接的两个信号。"""

    committed = Signal(object)
    cancelled = Signal()
    instances: list["_FakeTextPopup"] = []

    def __init__(self, theme, shape, parent=None, *,
                 bypass_window_manager: bool = False) -> None:  # noqa: ARG002 - 签名对齐
        super().__init__(parent)
        self.shape = shape
        self.shown_at = None
        self.editor = _FakeEditor()
        del bypass_window_manager
        _FakeTextPopup.instances.append(self)

    def show_near(self, position, *, bounds=None) -> None:
        self.shown_at = position
        del bounds

    def isVisible(self) -> bool:
        # 替身不参与真实焦点流程（_focus_text_popup 见它不可见就会直接返回）
        return False

    def raise_(self) -> None:
        pass

    def hide(self) -> None:
        pass

    def close(self) -> None:
        pass


def _background(size: tuple[int, int] = _SIZE) -> QImage:
    """高频棋盘底图：马赛克/模糊是否真的生效，要靠它才看得出来。"""
    image = QImage(size[0], size[1], QImage.Format.Format_ARGB32)
    image.fill(QColor("#FFFFFF"))
    painter = QPainter(image)
    for y in range(0, size[1], 8):
        for x in range(0, size[0], 8):
            if (x // 8 + y // 8) % 2 == 0:
                painter.fillRect(x, y, 8, 8, QColor("#111111"))
    painter.end()
    return image


@pytest.fixture
def overlay(settings, theme):
    """一个「已经在选区内」的覆盖层：不启动抓屏流程，但控制器完全可用。"""
    from snapforge.core.capture.backends import Monitor
    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    manager = _FakeManager()
    manager.monitors = [Monitor(index=0, name="TEST-1", x=0, y=0, width=_W, height=_H,
                                scale=1.0, primary=True, logical=(0, 0, _W, _H))]
    shell = CaptureOverlay(manager, settings, theme, None)
    shell.frozen = _background()
    shell.virtual = (0, 0, _W, _H)
    shell.bounds = QRectF(0, 0, _W, _H)
    shell.monitors = list(manager.monitors)
    shell.selection = QRectF(0, 0, _W, _H)
    # 文字工具会弹真实输入框；默认改成「只记录，由用例决定提交/取消」
    shell.prompted: list[Shape] = []

    def _record(shape: Shape) -> None:
        shell.prompted.append(shape)

    shell._prompt_text = _record  # type: ignore[method-assign]
    yield shell
    shell.close()


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def _at(point: QPointF, expected: tuple[float, float], tol: float = 0.6) -> bool:
    return abs(point.x() - expected[0]) < tol and abs(point.y() - expected[1]) < tol


def _points(shape: Shape) -> list[tuple[float, float]]:
    return [(round(p.x()), round(p.y())) for p in shape.points]


def _drag(shell, start, end, *, steps: int = 4, modifiers: int = 0) -> None:
    """按住拖拽：press → 多次 move（走真实增量路径）→ release。"""
    shell.on_press(QPointF(*start), modifiers)
    for index in range(1, steps + 1):
        ratio = index / steps
        shell.on_move(QPointF(start[0] + (end[0] - start[0]) * ratio,
                              start[1] + (end[1] - start[1]) * ratio), modifiers)
    shell.on_release(QPointF(*end), modifiers)


def _click(shell, point, *, modifiers: int = 0) -> None:
    """按下即抬起（零拖拽）。"""
    shell.on_press(QPointF(*point), modifiers)
    shell.on_release(QPointF(*point), modifiers)


def _key(shell, key: Qt.Key, modifiers=Qt.KeyboardModifier.NoModifier) -> bool:
    return shell.handle_key(QKeyEvent(QEvent.Type.KeyPress, key, modifiers))


def _commit_prompted(shell, text: str = "文字") -> Shape:
    """把（被替身记录下来的）文字形状真正提交。"""
    shape = shell.prompted[-1]
    shape.text = text
    shell._commit_text(shape)
    return shape


def _bake(shell) -> QImage:
    capture = shell.build_capture()
    assert capture is not None, "build_capture() 返回 None：选区/底图没准备好"
    return capture.image


def _changed(image: QImage, reference: QImage, box: tuple[int, int, int, int]) -> int:
    """统计 image 相对 reference 变化的像素数（box 为 x0,y0,x1,y1，右/下开区间）。"""
    x0, y0, x1, y1 = box
    x1 = min(x1, image.width(), reference.width())
    y1 = min(y1, image.height(), reference.height())
    count = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            if image.pixel(x, y) != reference.pixel(x, y):
                count += 1
    return count


def _region(image: QImage, box: tuple[int, int, int, int]) -> bytes:
    x0, y0, x1, y1 = box
    part = image.copy(QRect(x0, y0, x1 - x0, y1 - y0))
    return bytes(part.convertToFormat(QImage.Format.Format_ARGB32).constBits())


def _hit_point(shape: Shape) -> QPointF:
    """一个「一定落在形状上」的点（用于选中/拖动）。"""
    if shape.kind in VECTOR_KINDS:
        start, end = shape.points[0], shape.points[1]
        return QPointF((start.x() + end.x()) / 2, (start.y() + end.y()) / 2)
    if shape.kind in FREEHAND_KINDS:
        return QPointF(shape.points[len(shape.points) // 2])
    if shape.kind == "number":
        return QPointF(shape.points[0])
    if shape.kind == "text":
        return text_bounding_rect(shape).center()
    rect = shape.geometry_rect()
    return QPointF(rect.left(), rect.center().y())


# --------------------------------------------------------------------------- #
# 0. 覆盖矩阵本身
# --------------------------------------------------------------------------- #
def test_tool_matrix_covers_every_shape_kind():
    """工具清单必须与 KINDS 完全一致，否则新增工具会悄悄逃过覆盖。"""
    assert set(TOOLS) == set(KINDS), "标注工具清单与 KINDS 不同步，请补齐覆盖"
    assert set(VECTOR_KINDS) | set(FREEHAND_KINDS) | set(RECT_KINDS) | {"text", "number"} == set(TOOLS)


# --------------------------------------------------------------------------- #
# 1. 几何：四个拖拽方向
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", TOOLS)
@pytest.mark.parametrize("start,end", DIRECTIONS)
def test_geometry_follows_press_and_cursor_in_every_direction(overlay, kind, start, end):
    """起点必须是用户按下的那一点，终点必须跟着光标，四个方向都不能错位。"""
    overlay.set_tool(kind)
    _drag(overlay, start, end)

    if kind == "text":
        # 文字是两阶段的：拖拽只确定落点，提交后才进列表
        assert overlay.shapes == []
        assert len(overlay.prompted) == 1
        assert len(overlay.prompted[-1].points) == 1
        assert _at(overlay.prompted[-1].points[0], start), "文字落点被拖拽带跑了"
        _commit_prompted(overlay)
    assert len(overlay.shapes) == 1, f"{kind} 没有提交出形状"
    shape = overlay.shapes[0]

    if kind in VECTOR_KINDS:
        assert _at(shape.points[0], start), f"{kind} 起点被改动：{_points(shape)[0]}"
        assert _at(shape.points[1], end), f"{kind} 终点被改动：{_points(shape)[1]}"
    elif kind in RECT_KINDS:
        top_left = (min(start[0], end[0]), min(start[1], end[1]))
        bottom_right = (max(start[0], end[0]), max(start[1], end[1]))
        assert _at(shape.points[0], top_left), f"{kind} topLeft 不在左上角：{_points(shape)[0]}"
        assert _at(shape.points[1], bottom_right), f"{kind} bottomRight 不对：{_points(shape)[1]}"
    elif kind in FREEHAND_KINDS:
        assert _at(shape.points[0], start), f"{kind} 起点不对"
        assert _at(shape.points[-1], end), f"{kind} 路径末点不是光标位置"
        assert len(shape.points) >= 3, f"{kind} 没有把拖拽过程记成路径"
    elif kind == "number":
        assert len(shape.points) == 1 and _at(shape.points[0], end)
    assert overlay._shape_is_valid(shape), f"{kind} 提交了一个无效形状"


@pytest.mark.parametrize("kind", VECTOR_KINDS)
def test_vector_shape_keeps_true_direction(overlay, kind):
    """回归：左下 → 右上绝不能被翻转（用户报告的「画出来是横线」）。"""
    overlay.set_tool(kind)
    _drag(overlay, (100, 500), (700, 100))
    shape = overlay.shapes[0]
    assert shape.points[0].y() > shape.points[1].y(), "起点在下、终点在上，顺序被翻转了"
    assert shape.points[0].x() < shape.points[1].x(), "起点在左、终点在右，顺序被翻转了"


@pytest.mark.parametrize("kind", RECT_KINDS)
def test_shift_makes_a_square_for_every_rect_kind(overlay, kind):
    """Shift 吸附成正方形；鼠标在起点左上时仍要往左上扩，不能跳边。"""
    modifiers = int(Qt.KeyboardModifier.ShiftModifier.value)
    overlay.set_tool(kind)
    _drag(overlay, (400, 400), (500, 200), modifiers=modifiers)
    shape = overlay.shapes[0]
    width = shape.geometry_rect().width()
    height = shape.geometry_rect().height()
    assert abs(width - height) < 1.0, f"{kind} + Shift 不是正方形：{width}x{height}"


# --------------------------------------------------------------------------- #
# 2. 提交语义：零拖拽 / 1 像素拖拽
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", ANCHOR_KINDS + FREEHAND_KINDS)
def test_press_release_without_drag_never_commits(overlay, kind):
    """按下即抬起：不能产生退化形状，不能丢工具，也不能留下幽灵撤销步。"""
    overlay.set_tool(kind)
    _click(overlay, (300, 300))
    assert overlay.shapes == [], f"{kind} 提交了一个零尺寸形状"
    assert overlay._undo == [], f"{kind} 留下一了一步什么都没变的撤销"
    assert overlay.tool == kind, f"{kind} 被丢掉了（用户还指着它继续画）"
    if kind in ANCHOR_KINDS:
        # 落点保持待定：看得见锚点，鼠标一动就拉长，下一次左键收尾
        assert overlay._armed_anchor is not None
        assert overlay.active_shape is not None
    else:
        assert overlay._armed_anchor is None
        assert overlay.active_shape is None


@pytest.mark.parametrize("kind", ANCHOR_KINDS + FREEHAND_KINDS)
@pytest.mark.parametrize("delta", [1, 2])
def test_tiny_drag_is_not_committed(overlay, kind, delta):
    """1~2 像素的抖动同样不算一次绘制（阈值与 _shape_is_valid 一致）。

    2 像素这一档很关键：画笔会把它追加成第二个路径点（manhattanLength > 1.2），
    于是「点数够不够」不再能挡住退化笔迹，必须靠「走出了一段距离」来判定。
    """
    overlay.set_tool(kind)
    _drag(overlay, (300, 300), (300 + delta, 300), steps=1)
    assert overlay.shapes == [], f"{kind} 把 {delta} 像素抖动提交成了标注"
    assert overlay._undo == []


@pytest.mark.parametrize("kind", ("number",))
def test_number_is_placed_by_a_single_click(overlay, kind):
    """序号是单击落点，按下即抬起就该提交（并自动编号）。"""
    overlay.set_tool(kind)
    _click(overlay, (640, 480))
    assert len(overlay.shapes) == 1
    shape = overlay.shapes[0]
    assert _at(shape.points[0], (640, 480))
    assert shape.number == 1, "第一个序号应该是 1"
    assert len(overlay._undo) == 1


def test_text_is_committed_only_after_the_prompt(overlay):
    """文字必须等输入框提交；空文本等于放弃。"""
    overlay.set_tool("text")
    _click(overlay, (200, 200))
    assert overlay.shapes == [] and len(overlay.prompted) == 1

    overlay.prompted[-1].text = "  "
    overlay._commit_text(overlay.prompted[-1])
    assert overlay.shapes == [], "空白文本不该被提交"
    assert overlay._undo == [], "空白文本不该留下撤销步"

    overlay.set_tool("text")
    _click(overlay, (240, 260))
    _commit_prompted(overlay, "SnapForge")
    assert len(overlay.shapes) == 1 and overlay.shapes[0].text == "SnapForge"
    assert len(overlay._undo) == 1


# --------------------------------------------------------------------------- #
# 3. click-move-click（用户要的交互模型）
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", ANCHOR_KINDS)
def test_click_move_click_arms_then_extends_then_commits(overlay, kind):
    """第一个左键=落点；移动鼠标即拉长；第二个左键=收尾。整段只记一步撤销。"""
    overlay.set_tool(kind)
    _click(overlay, (100, 500))
    assert overlay.shapes == []
    assert overlay._armed_anchor is not None, "第一次点击没有落下锚点"
    assert overlay.active_shape is not None, "落点没有可见的预览"

    overlay.on_move(QPointF(400, 300))          # 不按键，纯移动
    preview = overlay.active_shape
    assert preview is not None
    if kind in VECTOR_KINDS:
        assert _at(preview.points[0], (100, 500))
        assert _at(preview.points[1], (400, 300)), "预览没有跟着鼠标拉长"
    else:
        assert _at(preview.points[0], (100, 300))
        assert _at(preview.points[1], (400, 500))

    overlay.on_press(QPointF(700, 100))         # 第二次点击收尾
    assert len(overlay.shapes) == 1, "第二次点击没有提交形状"
    assert overlay._armed_anchor is None and overlay.active_shape is None
    shape = overlay.shapes[0]
    if kind in VECTOR_KINDS:
        assert _points(shape) == [(100, 500), (700, 100)]
    else:
        assert _points(shape) == [(100, 100), (700, 500)]
    assert len(overlay._undo) == 1, f"{kind} 一整段两次点击手势记了多步撤销"

    overlay.undo()
    assert overlay.shapes == []
    overlay.redo()
    assert len(overlay.shapes) == 1


@pytest.mark.parametrize("kind", ("arrow", "line", "rect"))
def test_click_move_click_respects_shift_on_the_finishing_click(overlay, kind):
    """收尾那一次点击也要认 Shift/Ctrl 修饰键（与按住拖拽保持一致）。"""
    modifiers = int(Qt.KeyboardModifier.ShiftModifier.value)
    overlay.set_tool(kind)
    _click(overlay, (100, 100))
    overlay.on_move(QPointF(400, 300), modifiers)
    overlay.on_press(QPointF(400, 150), modifiers)
    assert len(overlay.shapes) == 1
    rect = overlay.shapes[0].geometry_rect() if kind == "rect" else None
    if rect is not None:
        assert abs(rect.width() - rect.height()) < 1.0, "收尾点击没认 Shift"


def test_click_move_click_never_commits_when_second_click_is_the_anchor(overlay):
    """第二次点回落点：依旧不提交、不报错，保持待定。"""
    overlay.set_tool("arrow")
    _click(overlay, (300, 300))
    overlay.on_press(QPointF(300, 300))
    assert overlay.shapes == []
    assert overlay._armed_anchor is not None and overlay.active_shape is not None


def test_second_click_after_arming_keeps_exactly_one_undo_step(overlay):
    """落点后移动（懒压栈）再收尾，不能因为两次 press 而记成两步。"""
    overlay.set_tool("line")
    _click(overlay, (100, 100))
    overlay.on_move(QPointF(200, 200))
    overlay.on_move(QPointF(400, 400))
    overlay.on_press(QPointF(500, 500))
    assert len(overlay._undo) == 1
    overlay.undo()
    assert overlay.shapes == []


# --------------------------------------------------------------------------- #
# 4. 落点不能残留：Esc / 换工具 / 右键
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", ("arrow", "line", "rect"))
def test_escape_cancels_the_armed_anchor_without_cancelling_the_capture(overlay, kind):
    """Esc 先放弃待定形状（工具还在），再按一次才退出标注，不能把截图取消掉。"""
    overlay.set_tool(kind)
    _click(overlay, (100, 100))
    overlay.on_move(QPointF(300, 300))
    assert overlay._armed_anchor is not None

    assert _key(overlay, Qt.Key.Key_Escape) is True
    assert overlay._armed_anchor is None, "Esc 之后落点还挂着"
    assert overlay.active_shape is None
    assert overlay.shapes == []
    assert overlay._undo == [], "Esc 放弃后仍然留下撤销步"
    assert overlay.tool == kind, "Esc 把标注工具也退掉了（应该只放弃这一笔）"
    assert overlay._finished is False, "Esc 不应该取消整次截图"

    # 放弃之后还能正常画
    _drag(overlay, (100, 100), (400, 400))
    assert len(overlay.shapes) == 1

    assert _key(overlay, Qt.Key.Key_Escape) is True
    assert overlay.tool is None, "第二次 Esc 应该退出标注工具"


@pytest.mark.parametrize("action", ["set_tool", "key_v", "right_click"])
def test_leaving_the_tool_leaves_no_half_armed_shape(overlay, action):
    """落点已按下却中途换工具：不能留半成品，也不能留下撤销步。"""
    overlay.set_tool("arrow")
    _click(overlay, (100, 100))
    overlay.on_move(QPointF(300, 300))
    assert overlay._armed_anchor is not None

    if action == "set_tool":
        overlay.set_tool("rect")
    elif action == "key_v":
        assert _key(overlay, Qt.Key.Key_V) is True
    else:
        overlay.on_right_click(QPointF(300, 300))

    assert overlay._armed_anchor is None
    assert overlay.active_shape is None
    assert overlay.shapes == []
    assert overlay._undo == []
    assert overlay.tool == ("rect" if action == "set_tool" else None)


def test_tool_switch_after_arming_still_draws_with_the_new_tool(overlay):
    """换工具后的第一笔必须归新工具，不能被上一个工具的预览抢走。"""
    overlay.set_tool("arrow")
    _click(overlay, (100, 100))
    overlay.on_move(QPointF(200, 200))
    overlay.set_tool("ellipse")
    _drag(overlay, (300, 300), (600, 500))
    assert len(overlay.shapes) == 1
    assert overlay.shapes[0].kind == "ellipse"


def test_undo_while_armed_clears_the_armed_anchor(overlay):
    """待定落点期间按 Ctrl+Z：不能把落点留在画布上。"""
    overlay.set_tool("arrow")
    _click(overlay, (100, 100))
    overlay.on_move(QPointF(300, 300))
    overlay.undo()
    assert overlay._armed_anchor is None and overlay.active_shape is None


# --------------------------------------------------------------------------- #
# 5. 撤销 / 重做
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", TOOLS)
def test_each_drawing_is_exactly_one_undo_step(overlay, kind):
    """一次绘制（即使中间移动了很多次）只记一步撤销。"""
    overlay.set_tool(kind)
    _drag(overlay, (120, 140), (500, 420), steps=8)
    if kind == "text":
        _commit_prompted(overlay)
    assert len(overlay.shapes) == 1
    assert len(overlay._undo) == 1, f"{kind} 一次绘制记了 {len(overlay._undo)} 步撤销"


@pytest.mark.parametrize("kind", TOOLS)
def test_undo_redo_restores_the_previous_geometry(overlay, kind):
    """撤销恢复的是**上一个状态**（几何逐字段相同），重做也一致。"""
    overlay.set_tool(kind)
    _drag(overlay, (120, 140), (500, 420))
    if kind == "text":
        _commit_prompted(overlay)
    before = overlay.shapes[0].to_dict()

    overlay.undo()
    assert overlay.shapes == [], f"{kind} 撤销没有清掉形状"
    overlay.redo()
    assert len(overlay.shapes) == 1, f"{kind} 重做没有恢复形状"
    assert overlay.shapes[0].to_dict() == before, f"{kind} 重做恢复的几何与原来不同"


@pytest.mark.parametrize("count", [1, 2, 3])
def test_undo_redo_stack_across_multiple_drawings(overlay, count):
    """连续画 N 个形状后逐步撤销，每一步都应回到上一状态。"""
    overlay.set_tool("rect")
    for index in range(count):
        _drag(overlay, (50 + index * 30, 50), (200 + index * 30, 200))
    assert len(overlay.shapes) == count
    for index in range(count):
        overlay.undo()
        assert len(overlay.shapes) == count - index - 1
    for index in range(count):
        overlay.redo()
        assert len(overlay.shapes) == index + 1


@pytest.mark.parametrize("kind", ("rect", "ellipse", "arrow", "line"))
def test_selecting_a_shape_does_not_push_an_undo_step(overlay, kind):
    """只点选（不移动）不该记撤销；真移动才记一步，且撤销能回到原位。"""
    overlay.set_tool(kind)
    _drag(overlay, (200, 200), (500, 400))
    original = overlay.shapes[0].to_dict()
    overlay.set_tool("")
    depth = len(overlay._undo)

    probe = _hit_point(overlay.shapes[0])
    overlay.on_press(probe)
    overlay.on_release(probe)
    assert overlay.selected_shape is overlay.shapes[0], f"{kind} 点不中自己"
    assert len(overlay._undo) == depth, f"{kind} 仅点选也压了一步撤销"

    overlay.on_press(probe)
    overlay.on_move(probe + QPointF(30, 40))
    overlay.on_release(probe + QPointF(30, 40))
    assert len(overlay._undo) == depth + 1, f"{kind} 移动没有记撤销"
    assert not _at(overlay.shapes[0].points[0], original["points"][0]) or kind == "ellipse"

    overlay.undo()
    assert overlay.shapes[0].to_dict() == original, f"{kind} 撤销没有把几何还原"


def test_delete_selected_is_undoable(overlay):
    """删除选中标注也应该是可撤销的一步。"""
    overlay.set_tool("rect")
    _drag(overlay, (200, 200), (400, 400))
    overlay.set_tool("")
    probe = _hit_point(overlay.shapes[0])
    overlay.on_press(probe)
    overlay.on_release(probe)
    overlay.delete_selected()
    assert overlay.shapes == []
    overlay.undo()
    assert len(overlay.shapes) == 1


# --------------------------------------------------------------------------- #
# 6. 命中测试 / 手柄 / 拖动 / 缩放
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", TOOLS)
def test_hit_test_matches_where_the_shape_is_drawn(overlay, kind):
    """形状画在哪里就必须在哪里命中；远处不能误命中。"""
    overlay.set_tool(kind)
    _drag(overlay, (200, 200), (500, 400))
    if kind == "text":
        _commit_prompted(overlay)
    shape = overlay.shapes[0]

    assert shape.hit_test(_hit_point(shape), 5.0), f"{kind} 在自身位置上命中失败"
    assert not shape.hit_test(QPointF(850, 650), 5.0), f"{kind} 误命中远处空白处"

    overlay.set_tool("")
    overlay.on_press(_hit_point(shape))
    overlay.on_release(_hit_point(shape))
    assert overlay.selected_shape is shape, f"{kind} 控制器无法选中"


@pytest.mark.parametrize("kind", RECT_KINDS)
def test_rect_handles_sit_on_the_geometry(overlay, kind):
    """四个手柄必须正好落在包围盒的四个角（否则用户抓不住形状）。"""
    overlay.set_tool(kind)
    _drag(overlay, (200, 200), (500, 400))
    shape = overlay.shapes[0]
    assert shape.geometry_rect() == QRectF(200, 200, 300, 200)
    handles = shape.handles()
    assert len(handles) == 4
    for handle, corner in zip(handles, [(200, 200), (500, 200), (200, 400), (500, 400)]):
        assert _at(handle, corner), f"{kind} 手柄不在角上：{handle}"


@pytest.mark.parametrize("kind", RECT_KINDS)
def test_move_handle_keeps_the_opposite_corner_fixed(overlay, kind):
    """拖任一角：对角必须钉死（对角缩放），几何矩形随之更新。"""
    overlay.set_tool(kind)
    _drag(overlay, (200, 200), (500, 400))
    shape = overlay.shapes[0]
    corners = [(200, 200), (500, 200), (200, 400), (500, 400)]
    opposite = {0: 3, 1: 2, 2: 1, 3: 0}
    for index in range(4):
        probe = shape.clone()
        probe.move_handle(index, QPointF(150, 150))
        rect = probe.geometry_rect()
        fixed = corners[opposite[index]]
        assert any(_at(QPointF(rect.left(), rect.top()), fixed)
                   or _at(QPointF(rect.right(), rect.top()), fixed)
                   or _at(QPointF(rect.left(), rect.bottom()), fixed)
                   or _at(QPointF(rect.right(), rect.bottom()), fixed)
                   for _ in (0,)), f"{kind} 手柄 {index} 把对角也拖走了：{rect}"
        assert rect.width() > 0 and rect.height() > 0


@pytest.mark.parametrize("kind", RECT_KINDS)
def test_controller_resize_from_a_handle(overlay, kind):
    """用鼠标抓右下角手柄拖动：形状跟着变大，且只记一步撤销。"""
    overlay.set_tool(kind)
    _drag(overlay, (200, 200), (400, 300))
    overlay.set_tool("")
    depth = len(overlay._undo)
    corner = QPointF(*[(200, 200), (500, 200), (200, 400), (500, 400)][3])
    corner = overlay.shapes[0].handles()[3]

    overlay.on_press(corner)
    overlay.on_move(corner + QPointF(80, 60))
    overlay.on_release(corner + QPointF(80, 60))
    rect = overlay.shapes[0].geometry_rect()
    assert rect.right() > 400 or rect.bottom() > 300, f"{kind} 拖手柄没有放大"
    assert len(overlay._undo) == depth + 1


@pytest.mark.parametrize("kind", FREEHAND_KINDS)
def test_freehand_handles_are_the_path_points(overlay, kind):
    """自由笔迹的手柄就是路径点，且不该出现重复的起点手柄。"""
    overlay.set_tool(kind)
    _drag(overlay, (200, 200), (500, 400), steps=4)
    shape = overlay.shapes[0]
    handles = shape.handles()
    assert len(handles) == len(shape.points)
    assert _at(handles[0], (200, 200))
    assert not _at(handles[1], (200, 200)), f"{kind} 起点手柄重复了"


@pytest.mark.parametrize("kind", VECTOR_KINDS)
def test_move_handle_on_vector_shapes_moves_only_that_end(overlay, kind):
    """向量形状的两个手柄分别对应起点/终点，互不影响。"""
    overlay.set_tool(kind)
    _drag(overlay, (100, 500), (700, 100))
    shape = overlay.shapes[0]
    assert len(shape.handles()) == 2
    probe = shape.clone()
    probe.move_handle(1, QPointF(800, 50))
    assert _at(probe.points[0], (100, 500)) and _at(probe.points[1], (800, 50))
    probe.move_handle(0, QPointF(120, 520))
    assert _at(probe.points[0], (120, 520)) and _at(probe.points[1], (800, 50))


def test_dirty_rect_covers_stroke_and_arrowhead():
    """局部重绘的脏矩形必须含描边/箭头头部的外扩（否则拖动留残影）。

    这里直接对 :meth:`Shape.bbox` 与控制器用的脏矩形做几何断言：箭头头部与
    粗笔迹都会超出「点的最小包围盒」，曾经的实现探测一个不存在的
    ``bounding_rect`` 属性后回退到点包围盒，导致外扩部分永远不重绘。
    """
    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    for kind, style in (("arrow", Style(width=8)), ("highlight", Style(width=6)),
                        ("line", Style(width=8))):
        shape = Shape(kind=kind, points=[QPointF(100, 100), QPointF(300, 300)], style=style)

        class _Shell:
            active_shape = shape
            selected_shape = None

        shell = _Shell()
        dirty = CaptureOverlay._shape_dirty_rect(shell)
        assert dirty is not None, f"{kind} 没有脏矩形"
        assert dirty.contains(shape.bbox()), f"{kind} 脏矩形没有覆盖描边外扩"

        raw = QRectF(100, 100, 200, 200)      # 只有点包围盒时的旧行为
        assert not raw.contains(shape.bbox()), f"{kind} 的 bbox 没有外扩，测试失去意义"
        assert dirty.width() > raw.width(), f"{kind} 脏矩形仍然只用点包围盒"


def _ink_bounds(image: QImage, reference: QImage, box: tuple[int, int, int, int]) -> QRectF:
    """渲染后真实墨迹的最小外接矩形（用于检验 bbox 是否算全了描边）。"""
    x0, y0, x1, y1 = box
    left, top, right, bottom = x1, y1, x0 - 1, y0 - 1
    for y in range(y0, y1):
        for x in range(x0, x1):
            if image.pixel(x, y) != reference.pixel(x, y):
                left, top = min(left, x), min(top, y)
                right, bottom = max(right, x), max(bottom, y)
    assert right >= left and bottom >= top, "墨迹框为空"
    return QRectF(left, top, right - left + 1, bottom - top + 1)


@pytest.mark.parametrize("kind,style", [
    ("arrow", Style(width=3)), ("line", Style(width=8)), ("highlight", Style(width=6)),
    ("pen", Style(width=6)), ("rect", Style(width=8)), ("ellipse", Style(width=8)),
])
def test_bbox_covers_the_rendered_ink(kind, style):
    """``Shape.bbox`` 必须把**真实画出来的墨迹**框住：选中框、脏矩形都靠它。

    荧光笔的笔触是 5 倍线宽，旧的 ``pad = width * 1.5`` 明显不够 ——
    选中虚线框会切进笔迹、局部重绘会留下残影。
    """
    base = QImage(400, 400, QImage.Format.Format_ARGB32)
    base.fill(QColor("#FFFFFF"))
    shape = Shape(kind=kind, points=[QPointF(120, 120), QPointF(280, 280)],
                  style=style.copy(color="#000000"))
    rendered = apply_shapes(base, [shape], source=base)
    ink = _ink_bounds(rendered, base, (0, 0, 400, 400))
    assert shape.bbox().contains(ink), \
        f"{kind} 的 bbox={shape.bbox()} 框不住真实墨迹 {ink}"


# --------------------------------------------------------------------------- #
# 7. 像素级：渲染 / 烘焙（所见即所得）
# --------------------------------------------------------------------------- #
def _bake_one(overlay, kind: str, start, end) -> QImage:
    overlay.set_tool(kind)
    _drag(overlay, start, end)
    assert len(overlay.shapes) == 1, f"{kind} 没有提交形状"
    return _bake(overlay)


def test_rendered_arrowhead_is_at_the_end_not_the_start(overlay):
    """箭头头部必须画在**终点**那一侧。

    做法：同一段几何分别按 line 和 arrow 烘焙，比较两端附近的墨量 ——
    箭头会在终点追加两笔头部（墨量增加），起点一侧则完全不变。
    """
    line_image = _bake_one(overlay, "line", (100, 500), (700, 100))

    overlay.set_tool("arrow")
    _drag(overlay, (100, 500), (700, 100))
    arrow_image = _bake(overlay)
    source = overlay.frozen

    end_box = (665, 65, 735, 135)     # 终点 (700,100) 附近
    start_box = (65, 465, 135, 535)   # 起点 (100,500) 附近
    arrow_end = _changed(arrow_image, line_image, end_box)
    arrow_start = _changed(arrow_image, line_image, start_box)
    assert _changed(arrow_image, source, end_box) > 0, "终点附近什么都没画"
    assert arrow_end > arrow_start, "箭头头部跑到起点那一侧去了"
    assert arrow_end > 0, "箭头没有在终点画出头部"


def test_regression_arrow_from_bottom_left_to_top_right(overlay):
    """用户报告的「左下到右上画成横线」回归用例。

    拖拽 (100, 500) → (700, 100)：箭头头部必须落在**右上**区域，
    右下区域（旧实现 normalize_rect 翻转后的终点 (700,500)）必须一个像素都不染。
    """
    image = _bake_one(overlay, "arrow", (100, 500), (700, 100))
    source = overlay.frozen

    top_right = _changed(image, source, (640, 60, 760, 140))      # 真正的终点附近
    bottom_right = _changed(image, source, (640, 460, 760, 540))  # 翻转后的假终点
    bottom_left = _changed(image, source, (60, 460, 160, 540))    # 真正的起点附近

    assert top_right > 0, "右上区域没有箭头头部"
    assert bottom_right == 0, "右下区域被画了东西：方向被翻转了"
    assert bottom_left > 0, "起点附近没有箭身"


def test_rendered_line_is_diagonal_not_horizontal(overlay):
    """直线必须走真实的斜线；旧实现会把它翻转成另一条对角线。"""
    image = _bake_one(overlay, "line", (100, 500), (700, 100))
    source = overlay.frozen

    assert _changed(image, source, (390, 290, 410, 310)) > 0, "真实对角线上没有墨"
    assert _changed(image, source, (90, 90, 110, 110)) == 0, "左上角被画了（翻转的起点）"
    assert _changed(image, source, (690, 490, 710, 510)) == 0, "右下角被画了（翻转的终点）"
    # 水平镜像位置（同一 y=500 的行、x=650 处）不该有墨
    assert _changed(image, source, (640, 495, 660, 505)) == 0, "被画成了横线"


def test_rendered_rect_border_matches_the_geometry(overlay):
    """矩形：四条边落在预期坐标上，内部（未填充）逐像素不变。"""
    image = _bake_one(overlay, "rect", (200, 200), (500, 400))
    source = overlay.frozen

    assert _changed(image, source, (200, 295, 201, 305)) > 0, "左边不在 x=200"
    assert _changed(image, source, (495, 295, 505, 305)) > 0, "右边不在 x=500"
    assert _changed(image, source, (345, 195, 355, 205)) > 0, "上边不在 y=200"
    assert _changed(image, source, (345, 395, 355, 405)) > 0, "下边不在 y=400"
    assert _changed(image, source, (330, 280, 370, 320)) == 0, "矩形内部被填充了（应为空心）"
    assert _changed(image, source, (100, 100, 150, 150)) == 0, "矩形外被画了东西"


def test_rendered_ellipse_is_inscribed_in_the_box(overlay):
    """椭圆：内切于包围盒 —— 四条边的中点有墨，四个角没有（否则画成了矩形）。"""
    image = _bake_one(overlay, "ellipse", (200, 200), (500, 400))
    source = overlay.frozen

    assert _changed(image, source, (345, 195, 355, 205)) > 0, "椭圆顶部不在包围盒上边"
    assert _changed(image, source, (195, 295, 205, 305)) > 0, "椭圆左侧不在包围盒左边"
    assert _changed(image, source, (190, 190, 210, 210)) == 0, "左上角被画了：画成了矩形"
    assert _changed(image, source, (490, 390, 510, 410)) == 0, "右下角被画了：画成了矩形"
    assert _changed(image, source, (340, 290, 360, 310)) == 0, "椭圆内部被填充了（应为空心）"


def test_rendered_mosaic_blurs_only_the_region_and_samples_after_crop_offset(overlay):
    """马赛克：只改选区、区域外逐字节不变，并且**按裁剪偏移**采样正确的源区域。

    ``build_capture()`` 会把形状平移 ``-rect.x()/-rect.y()`` 后再烘焙；如果采样
    忘了平移，马赛克就会糊到错误的像素上（看起来「糊了，但糊的是别的地方」）。
    """
    overlay.selection = QRectF(200, 150, 500, 400)     # 故意让选区不贴左上角
    overlay.set_tool("mosaic")
    _drag(overlay, (400, 300), (600, 400))
    image = _bake(overlay)

    assert image.width() == 500 and image.height() == 400, "裁剪尺寸不对"
    inside = (200, 150, 400, 250)      # 形状在裁剪图里的位置
    assert _changed(image, overlay.frozen, (0, 0, 0, 0)) == 0   # 占位：区域外见下

    # 区域外必须与源图（裁剪后）逐字节一致
    reference = overlay.frozen.copy(QRect(200, 150, 500, 400))
    assert _region(image, (0, 0, 199, 399)) == _region(reference, (0, 0, 199, 399)), \
        "马赛克区域左侧被改动了"
    assert _region(image, (401, 0, 500, 399)) == _region(reference, (401, 0, 500, 399)), \
        "马赛克区域右侧被改动了"

    # 区域内的像素必须等于「源图 (400,300) 处的马赛克」—— 证明平移正确
    expected = pixelate(overlay.frozen, QRect(400, 300, 200, 100), 12)
    actual = _region(image, inside)
    assert actual == bytes(expected.convertToFormat(QImage.Format.Format_ARGB32).constBits()), \
        "马赛克采样的源区域不对（裁剪偏移没有生效）"
    assert _changed(image, reference, inside) > 100, "马赛克几乎没有改变像素"


def test_rendered_blur_only_affects_its_region(overlay):
    """模糊：区域内变化明显，区域外逐字节不变。"""
    overlay.set_tool("blur")
    _drag(overlay, (300, 200), (600, 400))
    image = _bake(overlay)
    reference = overlay.frozen

    assert _changed(image, reference, (310, 210, 590, 390)) > 0, "模糊区域没有被模糊"
    assert _region(image, (0, 0, 299, 699)) == _region(reference, (0, 0, 299, 699))
    assert _region(image, (601, 0, 900, 699)) == _region(reference, (601, 0, 900, 699))


def test_rendered_spotlight_keeps_the_hole_untouched(overlay):
    """聚光灯：洞里保持原像素，洞外压暗。"""
    overlay.set_tool("spotlight")
    _drag(overlay, (300, 200), (600, 400))
    image = _bake(overlay)

    assert _changed(image, overlay.frozen, (320, 220, 580, 380)) == 0, "聚光灯的洞被画脏了"
    assert _changed(image, overlay.frozen, (0, 0, 250, 250)) > 0, "洞外没有被压暗"


def test_rendered_redact_covers_the_content_opaque(overlay):
    """色块遮挡必须是**不透明**的（用户手册：一块不透明色），否则等于没遮。"""
    overlay.set_tool("redact")
    _drag(overlay, (120, 120), (320, 240))
    shape = overlay.shapes[0]
    image = _bake(overlay)

    block = QColor(shape.style.fill_color)
    pixel = QColor(image.pixel(220, 180))
    assert pixel.rgb() == block.rgb(), f"遮挡块中心不是纯色：{pixel.name()} != {block.name()}"
    # 底下的棋盘格（黑/白）必须完全消失
    assert QColor(image.pixel(200, 160)).rgb() == block.rgb()
    assert QColor(image.pixel(205, 165)).rgb() == block.rgb()


def test_rendered_pen_follows_the_dragged_path(overlay):
    """画笔：墨迹必须落在拖拽路径上，且不会跑到路径之外。"""
    overlay.set_tool("pen")
    _drag(overlay, (200, 200), (600, 500), steps=8)
    shape = overlay.shapes[0]
    image = _bake(overlay)

    assert _changed(image, overlay.frozen, (395, 345, 405, 355)) > 0, "路径中点没有墨"
    assert _changed(image, overlay.frozen, (195, 195, 205, 205)) > 0, "路径起点没有墨"
    ink = _ink_bounds(image, overlay.frozen, (0, 0, 900, 700))
    assert shape.bbox().contains(ink), "画笔墨迹跑出了 bbox"


def test_rendered_text_is_anchored_at_the_press_point(overlay):
    """文字：墨迹从落点向右下展开（落点 = 文本左上角附近）。"""
    overlay.set_tool("text")
    _drag(overlay, (300, 300), (700, 100))       # 往右上拖，落点不能被带跑
    shape = _commit_prompted(overlay, "SnapForge")
    assert _at(shape.points[0], (300, 300))
    image = _bake(overlay)

    ink = _ink_bounds(image, overlay.frozen, (0, 0, 900, 700))
    assert ink.left() >= 295 and ink.top() >= 295, f"文字跑到落点左上方去了：{ink}"
    assert ink.left() < 340 and ink.top() < 340, f"文字没有贴着落点：{ink}"
    assert text_bounding_rect(shape).contains(ink), "文字墨迹超出了 text_bounding_rect"


@pytest.mark.parametrize("kind", ("text", "number"))
def test_click_placed_tools_expose_no_resize_handles(overlay, kind):
    """文字/序号是「单击落点」，没有可拖拽的缩放手柄（改尺寸走属性条）。"""
    shape = Shape(kind=kind, points=[QPointF(300, 300)], text="T", number=1, style=Style())
    assert shape.handles() == [], f"{kind} 不该有缩放手柄"


@pytest.mark.parametrize("kind", ("mosaic", "blur", "spotlight", "redact", "blur_brush", "frosted", "gel"))
def test_overlay_preview_matches_the_baked_output(overlay, kind):
    """所见即所得：覆盖层预览与 build_capture() 烘焙出来的像素必须完全一致。

    这两条路径共用 :class:`ShapeRenderer`，但底图不同（预览用整屏 ``frozen``，
    烘焙用裁剪后的图）。像素类工具（马赛克/模糊/聚光灯）要采样底图，一旦采样
    坐标系搞错，用户就会「预览看到糊这里、成图糊那里」。
    """
    from snapforge.core.annotate import ShapeRenderer

    overlay.set_tool(kind)
    _drag(overlay, (300, 200), (600, 400))

    preview = QImage(overlay.frozen)
    painter = QPainter(preview)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer = ShapeRenderer(source=overlay.frozen)
    for shape in overlay.shapes:
        renderer.draw(painter, shape)
    painter.end()

    baked = _bake(overlay)
    assert _region(preview, (0, 0, 900, 700)) == _region(baked, (0, 0, 900, 700)), \
        f"{kind} 的预览与成图不一致"


def test_rendered_highlight_is_translucent_and_visible(overlay):
    """荧光笔：半透明宽笔触 —— 既要看得见，又要透出底图。"""
    overlay.set_tool("highlight")
    _drag(overlay, (150, 300), (600, 300))
    image = _bake(overlay)
    changed = _changed(image, overlay.frozen, (200, 280, 500, 320))
    assert changed > 0, "荧光笔什么都没画出来"
    assert _changed(image, overlay.frozen, (200, 100, 500, 200)) == 0, "荧光笔画到了笔迹之外"


@pytest.mark.parametrize("style_name", ["circle", "square", "plain"])
def test_number_styles_are_all_visible_on_a_light_background(overlay, style_name):
    """三种序号样式都必须画得出来：纯色样式曾经是「白字画在白底上」= 隐形。"""
    base = QImage(200, 200, QImage.Format.Format_ARGB32)
    base.fill(QColor("#FFFFFF"))
    shape = Shape(kind="number", points=[QPointF(100, 100)], number=1,
                  style=Style(color="#FF3B30", number_style=style_name, font_size=22))
    rendered = apply_shapes(base, [shape], source=base)
    assert _changed(rendered, base, (60, 60, 140, 140)) > 0, \
        f"number_style={style_name} 在白底上完全不可见"


def test_highlight_opacity_setting_is_monotonic(overlay):
    """不透明度设置必须单调：100% 不能比 99% 更淡（255 是「未设置」哨兵值）。

    这里断言**渲染结果**而不是 ``style.opacity`` —— 旧的渲染器把 255 当作
    「未显式设置」而回落到 110，于是设置 100% 反而比 99% 透明得多（倒挂）。
    白底上叠 #FF3B30：覆盖越实，绿色通道越低，用 ``255 - green`` 表示覆盖率。
    """

    def coverage(percent: int) -> int:
        overlay.settings.editor.highlight_opacity = percent
        overlay.set_tool("highlight")
        overlay.on_press(QPointF(150, 300))
        overlay.on_move(QPointF(600, 300))
        overlay.on_release(QPointF(600, 300))
        shape = overlay.shapes[-1]
        shape.style.color = "#FF3B30"
        white = QImage(800, 500, QImage.Format.Format_ARGB32)
        white.fill(QColor("#FFFFFF"))
        rendered = apply_shapes(white, [shape], source=white)
        return 255 - QColor(rendered.pixel(400, 300)).green()

    cov = {percent: coverage(percent) for percent in (10, 45, 99, 100)}
    assert cov[10] < cov[45] < cov[99] <= cov[100], f"不透明度倒挂：{cov}"
    # #FF3B30 的绿通道是 59，所以理论最大覆盖率是 255-59=196；
    # 低于 190 就说明 100% 被哨兵值吞掉了（旧实现只剩 85）。
    assert cov[100] >= 190, f"100% 不透明度只渲染出覆盖率 {cov[100]}（被 255 哨兵吞掉了）"


def test_zero_length_arrow_draws_nothing(overlay):
    """零长度箭头不该画出反向的「箭头块」（落点预览正好会经过这个分支）。"""
    base = QImage(200, 200, QImage.Format.Format_ARGB32)
    base.fill(QColor("#FFFFFF"))
    shape = Shape(kind="arrow", points=[QPointF(100, 100), QPointF(100, 100)],
                  style=Style(color="#FF3B30", width=3))
    rendered = apply_shapes(base, [shape], source=base)
    assert _changed(rendered, base, (0, 0, 200, 200)) == 0, "零长度箭头画出了东西"


def test_armed_preview_is_drawn_at_the_anchor_without_a_blob(overlay):
    """落点待定时：预览可见，但线段本身是退化的 —— 渲染器不能画出东西。"""
    overlay.set_tool("arrow")
    _click(overlay, (400, 350))
    base = overlay.frozen
    rendered = apply_shapes(base, [overlay.active_shape], source=base)
    assert _changed(rendered, base, (0, 0, 900, 700)) == 0


# --------------------------------------------------------------------------- #
# 8. 其它用户可见行为
# --------------------------------------------------------------------------- #
def test_spotlight_has_a_keyboard_entry(overlay):
    """聚光灯在渲染器里早就实现了，但工具栏没有入口 —— 键盘必须能选中它。"""
    assert _key(overlay, Qt.Key.Key_S) is True
    assert overlay.tool == "spotlight"


def test_number_counter_is_not_wasted_when_the_shape_is_abandoned(overlay):
    """落点后 Esc 放弃，不能白白吃掉一个序号。"""
    overlay.set_tool("number")
    overlay.on_press(QPointF(120, 120))
    assert _key(overlay, Qt.Key.Key_Escape) is True
    assert overlay.shapes == []
    _click(overlay, (200, 200))
    assert [shape.number for shape in overlay.shapes] == [1]


def test_cancelling_the_text_prompt_leaves_no_phantom_undo(overlay, monkeypatch):
    """取消文字输入框 = 放弃这次标注：撤销栈必须回到绘制之前。"""
    monkeypatch.setattr("snapforge.ui.widgets.text_input.TextInputPopup", _FakeTextPopup)
    _FakeTextPopup.instances.clear()
    # 本用例要验证真实的 _prompt_text 接线，撤掉 fixture 里的替身记录器
    monkeypatch.delattr(overlay, "_prompt_text", raising=False)

    overlay.set_tool("text")
    overlay.on_press(QPointF(250, 250))
    overlay.on_release(QPointF(250, 250))
    assert len(_FakeTextPopup.instances) == 1, "没有弹出文字输入框"
    popup = _FakeTextPopup.instances[0]
    assert len(overlay._undo) == 1, "提交前就该有一步可撤回的撤销"

    popup.cancelled.emit()
    assert overlay.shapes == []
    assert overlay._undo == [], "取消文字输入后留下了幽灵撤销步"

    # 走 committed 路径则正常提交
    overlay.set_tool("text")
    overlay.on_press(QPointF(260, 260))
    overlay.on_release(QPointF(260, 260))
    popup = _FakeTextPopup.instances[-1]
    popup.shape.text = "ok"
    popup.committed.emit(popup.shape)
    assert len(overlay.shapes) == 1
    assert len(overlay._undo) == 1
    overlay.undo()
    assert overlay.shapes == [], "文字标注无法撤销"


def _real_prompt_overlay(overlay, monkeypatch):  # noqa: ANN001
    """接管 fixture：让 overlay 走**真实的** ``_prompt_text`` + 替身弹窗。"""
    monkeypatch.setattr("snapforge.ui.widgets.text_input.TextInputPopup", _FakeTextPopup)
    _FakeTextPopup.instances.clear()
    monkeypatch.delattr(overlay, "_prompt_text", raising=False)
    overlay.set_tool("text")
    overlay.on_press(QPointF(250, 250))
    overlay.on_release(QPointF(250, 250))
    assert _FakeTextPopup.instances, "没有弹出文字输入框"
    return _FakeTextPopup.instances[-1]


def test_keys_are_swallowed_while_the_text_popup_is_open(overlay, monkeypatch):
    """文字弹窗开着时，遮罩**绝不**处理按键。

    曾经焦点被遮罩抢回去之后：Enter 直接把整次截图确认成"复制"（文字丢失）、
    字母键在切工具、Esc 取消整次截图 ——「文字没法输入」的第二根源。
    """
    _real_prompt_overlay(overlay, monkeypatch)
    emitted: list[str] = []
    overlay.finished.connect(lambda _c, action: emitted.append(action))

    for key in (Qt.Key.Key_Return, Qt.Key.Key_Escape, Qt.Key.Key_T, Qt.Key.Key_S):
        assert _key(overlay, key) is True, f"{key} 没有被吞掉"
    assert emitted == [], "弹窗开着时 Enter 把截图确认掉了"
    assert overlay.tool == "text", "弹窗开着时字母键切走了工具"
    assert overlay._text_popup is not None, "弹窗被按键误关了"


def test_clicking_the_canvas_settles_the_text_popup(overlay, monkeypatch):
    """弹窗开着时点在画面别处 = 收场当前文字（有字提交），而不是叠开新弹窗。"""
    popup = _real_prompt_overlay(overlay, monkeypatch)
    popup.editor.setPlainText("你好")

    overlay.on_press(QPointF(80, 80))
    assert overlay._text_popup is None, "弹窗没有被收场"
    assert [s.text for s in overlay.shapes] == ["你好"], "已输入的文字丢了"

    # 收场之后再画一个文字：正常开启第二个弹窗（而不是叠出两个）
    overlay.on_press(QPointF(300, 300))
    overlay.on_release(QPointF(300, 300))
    assert len(_FakeTextPopup.instances) == 2
    assert all(p is not None for p in _FakeTextPopup.instances)


def test_clicking_the_canvas_with_empty_text_drops_the_shape(overlay, monkeypatch):
    """收场时文字是空的 = 放弃标注，撤销栈回到绘制之前（与「取消」一致）。"""
    popup = _real_prompt_overlay(overlay, monkeypatch)
    popup.editor.setPlainText("   ")

    overlay.on_press(QPointF(80, 80))
    assert overlay.shapes == []
    assert overlay._undo == [], "空文本收场留下了幽灵撤销步"
    assert overlay._text_popup is None


def test_switching_tool_or_undo_settles_the_text_popup(overlay, monkeypatch):
    """换工具 / 撤销前必须先收场文字弹窗，避免「弹窗挂着、键盘全被吞」。"""
    popup = _real_prompt_overlay(overlay, monkeypatch)
    popup.editor.setPlainText("记住我")

    overlay.set_tool("rect")
    assert overlay._text_popup is None
    assert [s.text for s in overlay.shapes] == ["记住我"], "换工具把已输入的文字弄丢了"


def test_settling_a_text_edit_does_not_duplicate_the_shape(overlay, monkeypatch):
    """二次编辑的弹窗点画布收场：原地更新，**不能**把同一形状 append 两次。

    二次编辑的形状已经在 ``overlay.shapes`` 里；``_settle_text_popup`` 若走
    ``_commit_text``（append 语义），点一下画面就会多出一个重叠的幽灵标注。
    """
    # 先提交一个文字标注
    shape = Shape(kind="text", points=[QPointF(120, 120)])
    shape.text = "初版"
    overlay.shapes.append(shape)

    # 双击进入二次编辑（真实 _edit_text_shape + 替身弹窗）
    monkeypatch.setattr("snapforge.ui.widgets.text_input.TextInputPopup", _FakeTextPopup)
    _FakeTextPopup.instances.clear()
    overlay._edit_text_shape(shape)
    assert overlay._text_popup is not None, "二次编辑弹窗没有打开"

    # 改文字后点画布收场
    overlay._text_popup.editor.setPlainText("改好了")
    overlay.on_press(QPointF(600, 600))

    assert len(overlay.shapes) == 1, (
        f"收场后形状数量 {len(overlay.shapes)}，二次编辑把形状复制了一份")
    assert overlay.shapes[0].text == "改好了", "编辑没有落到原形状上"
    assert overlay._text_popup is None

    # 编辑成空文本 = 删除该标注（且不与 append 语义混用）
    overlay._edit_text_shape(shape)
    overlay._text_popup.editor.setPlainText("")
    overlay.on_press(QPointF(600, 600))
    assert overlay.shapes == [], "编辑成空文本后形状没有被删除"


def test_enter_confirms_the_default_action(settings, theme):
    """全局热键（Ctrl+Alt+L 长截图等）进入时，Enter 必须执行对应动作。

    曾经 ``app._pending_action`` 只写不读：热键选完区按 Enter 得到的是"复制"，
    用户以为长截图入口是坏的。
    """
    from snapforge.core.capture.backends import Monitor
    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    manager = _FakeManager()
    manager.monitors = [Monitor(index=0, name="TEST-1", x=0, y=0, width=_W, height=_H,
                                scale=1.0, primary=True, logical=(0, 0, _W, _H))]
    shell = CaptureOverlay(manager, settings, theme, None, default_action="scroll")
    shell.frozen = _background()
    shell.virtual = (0, 0, _W, _H)
    shell.bounds = QRectF(0, 0, _W, _H)
    shell.monitors = list(manager.monitors)
    shell.selection = QRectF(0, 0, _W, _H)

    actions: list[str] = []
    shell.finished.connect(lambda _c, action: actions.append(action))
    assert _key(shell, Qt.Key.Key_Return) is True
    assert actions == ["scroll"], f"Enter 确认成了 {actions}，应为 scroll"

    # 默认（工具栏入口）仍是复制
    shell2 = CaptureOverlay(manager, settings, theme, None)
    shell2.frozen = _background()
    shell2.virtual = (0, 0, _W, _H)
    shell2.bounds = QRectF(0, 0, _W, _H)
    shell2.monitors = list(manager.monitors)
    shell2.selection = QRectF(0, 0, _W, _H)
    actions2: list[str] = []
    shell2.finished.connect(lambda _c, action: actions2.append(action))
    _key(shell2, Qt.Key.Key_Return)
    assert actions2 == ["copy"]
    shell.close()
    shell2.close()


def test_baking_translates_shapes_into_the_crop(overlay):
    """选区不在原点时，成图里的标注位置必须跟着平移（所见即所得）。"""
    overlay.selection = QRectF(300, 200, 400, 300)
    overlay.set_tool("rect")
    _drag(overlay, (400, 300), (600, 450))
    image = _bake(overlay)

    assert (image.width(), image.height()) == (400, 300)
    # 形状在图像坐标 (400,300)-(600,450) → 裁剪图坐标 (100,100)-(300,250)
    assert _changed(image, overlay.frozen, (0, 0, 0, 0)) == 0
    border = _changed(image, overlay.frozen.copy(QRect(300, 200, 400, 300)), (95, 95, 105, 255))
    assert border > 0, "矩形边没有落在平移后的位置"
    assert _changed(image, overlay.frozen.copy(QRect(300, 200, 400, 300)),
                    (0, 0, 80, 80)) == 0, "矩形被画到了错误的位置"


def test_apply_shapes_does_not_mutate_the_source_image(overlay):
    """烘焙必须返回新图：源图（覆盖层的底图）不能被动过。"""
    overlay.set_tool("rect")
    _drag(overlay, (150, 150), (400, 400))
    before = bytes(overlay.frozen.constBits())
    _bake(overlay)
    assert bytes(overlay.frozen.constBits()) == before, "烘焙把源图改了"


def test_renderer_draws_every_kind_without_error(overlay):
    """所有 KINDS 都能画一遍（覆盖渲染器分派表，防止拼错方法名）。"""
    shapes: list[Shape] = []
    for index, kind in enumerate(KINDS):
        offset = index * 10
        shapes.append(Shape(kind=kind, points=[QPointF(40 + offset, 40), QPointF(180 + offset, 160)],
                            style=Style(), text="T", number=index + 1))
    rendered = apply_shapes(overlay.frozen, shapes, source=overlay.frozen)
    assert rendered.size() == overlay.frozen.size()
    assert _changed(rendered, overlay.frozen, (0, 0, 900, 700)) > 0


def test_all_tools_can_be_selected_by_keyboard(overlay):
    """每个工具都要有键盘入口（工具栏之外的兜底通道）。"""
    mapping = {
        Qt.Key.Key_R: "rect", Qt.Key.Key_E: "ellipse", Qt.Key.Key_A: "arrow",
        Qt.Key.Key_L: "line", Qt.Key.Key_P: "pen", Qt.Key.Key_H: "highlight",
        Qt.Key.Key_T: "text", Qt.Key.Key_N: "number", Qt.Key.Key_M: "mosaic",
        Qt.Key.Key_B: "blur", Qt.Key.Key_D: "redact", Qt.Key.Key_S: "spotlight",
    }
    for key, tool in mapping.items():
        overlay.set_tool("")
        assert _key(overlay, key) is True, f"{tool} 没有快捷键"
        assert overlay.tool == tool


def test_blur_brush_follows_bent_stroke(overlay):
    overlay.set_tool("blur_brush")
    overlay._on_style_changed("brush_size", 36)
    overlay.on_press(QPointF(100, 100), 0)
    overlay.on_move(QPointF(400, 100), 0)
    overlay.on_move(QPointF(400, 400), 0)
    overlay.on_release(QPointF(400, 400), 0)
    image = _bake(overlay)
    assert _changed(image, overlay.frozen, (200, 88, 300, 112)) > 1000
    assert _changed(image, overlay.frozen, (390, 200, 410, 300)) > 1000
    assert _changed(image, overlay.frozen, (130, 130, 360, 360)) == 0
    assert Shape.from_dict(overlay.shapes[0].to_dict()).style.brush_size == 36


@pytest.mark.parametrize("kind", ["frosted", "gel"])
def test_glass_is_local_deterministic_and_adjustable(overlay, kind):
    image = _bake_one(overlay, kind, (100, 100), (400, 250))
    assert image == _bake(overlay)
    assert _changed(image, overlay.frozen, (0, 0, 90, 300)) == 0
    assert _changed(image, overlay.frozen, (120, 125, 380, 225)) > 20000
    overlay.shapes[0].style.blur_radius = 3
    assert _bake(overlay) != image
    if kind == "gel":
        assert image.pixel(100, 100) == overlay.frozen.pixel(100, 100)


def test_editor_mask_menu_and_sliders(settings, theme):
    from snapforge.ui.editor import EditorWindow

    window = EditorWindow(_background(), settings, theme)
    try:
        assert list(window._mask_actions) == [
            "mosaic", "blur", "blur_brush", "frosted", "gel", "redact"]
        assert "spotlight" in window._tool_buttons
        assert "blur" not in window._tool_buttons and "redact" not in window._tool_buttons
        for name in window._mask_actions:
            window._mask_actions[name].trigger()
            assert window.canvas.tool == name
            assert window._tool_buttons["mosaic"].isChecked()
        assert window.canvas.style.fill_opacity == 100
        window._select_tool("blur_brush")
        window._mask_rows["brush_size"].slider.setValue(48)
        window._mask_rows["blur_radius"].slider.setValue(25)
        window._select_tool("gel")
        window._mask_rows["blur_radius"].slider.setValue(8)
        window._select_tool("blur_brush")
        assert window.canvas.style.brush_size == 48
        assert window.canvas.style.blur_radius == 25
        window._select_tool("mosaic")
        window._mask_rows["block"].slider.setValue(16)
        assert window.canvas.style.block == 16
    finally:
        window.close()


@pytest.mark.parametrize("selected", [False, True])
def test_cursor_jump_repaints_old_and_new_regions(overlay, monkeypatch, selected):
    """从左上跳到右下时，放大镜翻边，十字线只在框选前贯穿屏幕。"""
    from PySide6.QtCore import QPoint
    from snapforge.ui.overlay.capture_overlay import OverlayWindow

    if not selected:
        overlay.selection = None
    window = OverlayWindow(overlay, overlay.monitors[0])
    overlay.windows = [window]
    updates = []
    monkeypatch.setattr(window, "update", updates.append)
    overlay.cursor_image_pos = (40, 40)
    overlay.on_move(QPointF(_W - 40, _H - 40))
    dirty, = updates
    for x, y in [(40, 40), (_W - 40, _H - 40)]:
        assert dirty.contains(window._magnifier_rect(x, y).center().toPoint())
        assert dirty.contains(QPoint(x, _H // 2)) == (not selected)
        assert dirty.contains(QPoint(_W // 2, y)) == (not selected)
    assert not dirty.contains(QPoint(_W // 2, _H // 2))
    window.close()
