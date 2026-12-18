"""标注编辑画布：缩放 / 平移 / 创建 / 选中 / 移动 / 缩放 / 裁剪 / 旋转 / 翻转 + 撤销栈.

自绘而不是 QGraphicsView 的原因：需要与截图遮罩层共用同一套 :mod:`snapforge.core.annotate`
渲染逻辑（保证“遮罩里看到的”和“编辑器里看到的”像素一致），并且要精确控制 HiDPI 与马赛克
采样源。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, QSizeF, Qt, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QCursor, QImage, QKeyEvent, QPainter,
                           QPainterPath, QPen, QTransform, QWheelEvent)
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from ...core.annotate import Shape, ShapeRenderer, Style, apply_shapes, normalize_rect
from ...core.log import get_logger
from ..theme import Theme
from ..widgets.text_input import TextInputPopup

log = get_logger(__name__)

__all__ = ["AnnotationCanvas", "CanvasOp", "ShapesOp", "CropOp", "RotateOp", "FlipOp"]

_HANDLE_SIZE = 7.0
_HANDLE_HIT = 9.0


# --------------------------------------------------------------------------- #
# 撤销栈
# --------------------------------------------------------------------------- #
class CanvasOp:
    """可撤销操作。"""

    label = "操作"

    def undo(self, canvas: "AnnotationCanvas") -> None:  # pragma: no cover - 抽象
        raise NotImplementedError

    def redo(self, canvas: "AnnotationCanvas") -> None:  # pragma: no cover - 抽象
        raise NotImplementedError


def _clone_shapes(shapes: list[Shape]) -> list[Shape]:
    return [shape.clone() for shape in shapes]


class ShapesOp(CanvasOp):
    """形状列表的整体快照（形状是轻量数据类，快照成本远低于图像）。"""

    def __init__(self, before: list[Shape], after: list[Shape], label: str = "标注") -> None:
        self.before = before
        self.after = after
        self.label = label

    def undo(self, canvas: "AnnotationCanvas") -> None:
        canvas.shapes = _clone_shapes(self.before)

    def redo(self, canvas: "AnnotationCanvas") -> None:
        canvas.shapes = _clone_shapes(self.after)


class CropOp(CanvasOp):
    """裁剪；撤销时把图贴回原尺寸画布（无损）。"""

    label = "裁剪"

    def __init__(self, rect: QRect, original_size: QSize) -> None:
        self.rect = QRect(rect)
        self.original_size = QSize(original_size)

    def redo(self, canvas: "AnnotationCanvas") -> None:
        canvas._base_image = canvas._base_image.copy(self.rect)  # noqa: SLF001
        canvas._shift_shapes(-self.rect.x(), -self.rect.y())  # noqa: SLF001

    def undo(self, canvas: "AnnotationCanvas") -> None:
        restored = QImage(self.original_size, QImage.Format.Format_ARGB32)
        restored.fill(Qt.GlobalColor.transparent)
        painter = QPainter(restored)
        painter.drawImage(self.rect.topLeft(), canvas._base_image)  # noqa: SLF001
        painter.end()
        canvas._base_image = restored  # noqa: SLF001
        canvas._shift_shapes(self.rect.x(), self.rect.y())  # noqa: SLF001


class RotateOp(CanvasOp):
    """90° 旋转（对底图与所有标注点一起变换，保持可编辑）。"""

    label = "旋转"

    def __init__(self, clockwise: bool = True) -> None:
        self.clockwise = clockwise

    def _transform(self, canvas: "AnnotationCanvas") -> None:
        image = canvas._base_image  # noqa: SLF001
        rotated = image.transformed(
            QTransform().rotate(90 if self.clockwise else -90),
            Qt.TransformationMode.SmoothTransformation,
        )
        canvas._base_image = rotated  # noqa: SLF001
        width, height = image.width(), image.height()
        if self.clockwise:
            canvas._apply_point_transform(lambda x, y: (height - 1 - y, x))  # noqa: SLF001
        else:
            canvas._apply_point_transform(lambda x, y: (y, width - 1 - x))  # noqa: SLF001

    def redo(self, canvas: "AnnotationCanvas") -> None:
        self._transform(canvas)

    def undo(self, canvas: "AnnotationCanvas") -> None:
        RotateOp(not self.clockwise)._transform(canvas)  # noqa: SLF001


class FlipOp(CanvasOp):
    """水平 / 垂直翻转。"""

    label = "翻转"

    def __init__(self, horizontal: bool = True) -> None:
        self.horizontal = horizontal

    def _transform(self, canvas: "AnnotationCanvas") -> None:
        image = canvas._base_image  # noqa: SLF001
        canvas._base_image = image.mirrored(self.horizontal, not self.horizontal)  # noqa: SLF001
        width, height = image.width(), image.height()
        if self.horizontal:
            canvas._apply_point_transform(lambda x, y: (width - 1 - x, y))  # noqa: SLF001
        else:
            canvas._apply_point_transform(lambda x, y: (x, height - 1 - y))  # noqa: SLF001

    def redo(self, canvas: "AnnotationCanvas") -> None:
        self._transform(canvas)

    def undo(self, canvas: "AnnotationCanvas") -> None:
        self._transform(canvas)


class ResizeOp(CanvasOp):
    """缩放底图到指定尺寸。"""

    label = "缩放"

    def __init__(self, size: QSize) -> None:
        self.size = QSize(size)
        self.previous = QSize()

    def redo(self, canvas: "AnnotationCanvas") -> None:
        self.previous = canvas._base_image.size()  # noqa: SLF001
        self._apply(canvas, self.size)

    def undo(self, canvas: "AnnotationCanvas") -> None:
        self._apply(canvas, self.previous)

    def _apply(self, canvas: "AnnotationCanvas", size: QSize) -> None:
        image = canvas._base_image  # noqa: SLF001
        if image.isNull() or size.isEmpty():
            return
        ratio_x = size.width() / image.width()
        ratio_y = size.height() / image.height()
        canvas._base_image = image.scaled(size, Qt.AspectRatioMode.IgnoreAspectRatio,  # noqa: SLF001
                                         Qt.TransformationMode.SmoothTransformation)
        canvas._apply_point_transform(lambda x, y: (x * ratio_x, y * ratio_y))  # noqa: SLF001


# --------------------------------------------------------------------------- #
# 画布
# --------------------------------------------------------------------------- #
@dataclass
class _DragState:
    mode: str = ""            # create / move / resize / shape-move / shape-resize / pan / crop
    start: QPointF = None     # type: ignore[assignment]
    origin: QRectF | None = None
    handle: int = -1
    shape: Shape | None = None
    pan_origin: QPointF | None = None
    offset_origin: QPointF | None = None


class AnnotationCanvas(QWidget):
    """可交互的标注画布。"""

    shapes_changed = Signal()
    selection_changed = Signal()
    cursor_moved = Signal(QPointF)
    zoom_changed = Signal(float)
    status_message = Signal(str)

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._base_image = QImage()
        self.shapes: list[Shape] = []
        self.tool: str | None = None
        self.style = Style()
        self.selected: Shape | None = None
        self.active_shape: Shape | None = None
        self.renderer = ShapeRenderer()
        self.zoom = 1.0
        self._offset = QPointF(0, 0)
        self._drag = _DragState()
        self._undo: list[CanvasOp] = []
        self._redo: list[CanvasOp] = []
        self._max_undo = 80
        self._show_handles = True
        self._space_pan = False
        self._crop_rect: QRectF | None = None
        self._hover_shape: Shape | None = None
        self._text_popup: TextInputPopup | None = None
        self._checkerboard = True
        self.magnifier_enabled = True
        #: 美化实时预览层（WYSIWYG）。``None`` = 未启用美化，直接显示底图。
        #: 预览图是「标注烘焙 → 水印 → 美化外框」的成品；标注仍画在**原内容坐标系**，
        #: ``_decor_offset`` 是原内容 (0,0) 在预览图里的落点 —— 绘制时把预览图
        #: 反向平移即可，鼠标/标注/裁剪的坐标换算一概不动。
        self._decor: QImage | None = None
        self._decor_offset = QPointF(0, 0)

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMinimumSize(420, 300)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)

    # ------------------------------------------------------------------ #
    # 数据
    # ------------------------------------------------------------------ #
    def apply_editor_preferences(self, editor_config) -> None:  # type: ignore[no-untyped-def]
        """把设置里的编辑器偏好灌进画布（棋盘格与放大镜开关）。"""
        self._checkerboard = bool(getattr(editor_config, "checkerboard", True))
        self.magnifier_enabled = bool(getattr(editor_config, "magnifier_in_editor", True))
        self.update()

    def set_image(self, image: QImage, *, reset_view: bool = True) -> None:
        self._base_image = image.convertToFormat(QImage.Format.Format_ARGB32)
        self.renderer.source = self._base_image
        self.shapes = []
        self.selected = None
        self.active_shape = None
        #: 本次绘制的**落点**（图像坐标）。不能每帧从 ``shape.points[0]`` 反推 ——
        #: 矩形类形状每帧都会被归一化成 topLeft，于是"锚点"自己会往左上爬，
        #: 从左下往右上拖时框的高度一路缩水（用户看到的是"框不跟手/越拖越小"）。
        self._draw_anchor: QPointF | None = None
        self._undo.clear()
        self._redo.clear()
        if reset_view:
            self.fit_to_window()
        self.update()
        self.shapes_changed.emit()

    def image(self) -> QImage:
        return self._base_image

    # ------------------------------------------------------------------ #
    # 美化预览层
    # ------------------------------------------------------------------ #
    def set_decor_preview(self, image: QImage | None, offset: QPointF,
                          *, clip_radius: float = 0.0) -> None:
        """设置/清除美化预览层。

        ``offset`` 是原内容 (0,0) 在 ``image`` 里的落点
        （:func:`snapforge.core.decorate.frame_content_offset`）。
        ``clip_radius`` 是内容的圆角半径（>0 时标注被裁进圆角内，与导出一致）。
        传 ``None`` 清除预览。视图是否重排由调用方决定，这里不自动 fit。
        """
        had = self._decor is not None
        if image is None or image.isNull():
            self._decor = None
        else:
            self._decor = QImage(image)
        self._decor_offset = QPointF(offset)
        self._decor_clip_radius = float(clip_radius)
        if had != (self._decor is not None):
            # 预览层出现/消失 = 可视尺寸结构性变化，重新适应窗口
            self.fit_to_window()
        self.update()

    def _display_image(self) -> QImage:
        """当前应绘制的展示图（美化成品或底图）。"""
        return self._decor if self._decor is not None else self._base_image

    def _display_size(self) -> QSize:
        image = self._display_image()
        return image.size() if not image.isNull() else QSize(0, 0)

    def result_image(self) -> QImage:
        """烘焙全部标注后的成品图。"""
        if not self.shapes:
            return self._base_image.copy()
        return apply_shapes(self._base_image, self.shapes, source=self._base_image)

    def preview_image(self) -> QImage:
        """含正在绘制中的形状（用于实时预览）。"""
        shapes = list(self.shapes)
        if self.active_shape is not None:
            shapes.append(self.active_shape)
        if not shapes:
            return self._base_image.copy()
        return apply_shapes(self._base_image, shapes, source=self._base_image)

    def set_tool(self, tool: str | None) -> None:
        if self.tool == "crop" and tool != "crop":
            self._crop_rect = None
        self.tool = tool or None
        self.selected = None if self.tool else self.selected
        self.setCursor(self._idle_cursor())
        self.update()
        self.selection_changed.emit()

    def _idle_cursor(self) -> Qt.CursorShape:
        """非拖拽状态的光标：小手工具=开手型，标注工具=十字，否则箭头。"""
        if self.tool == "hand":
            return Qt.CursorShape.OpenHandCursor
        return Qt.CursorShape.CrossCursor if self.tool else Qt.CursorShape.ArrowCursor

    def set_style(self, style: Style) -> None:
        self.style = style
        if self.selected is not None:
            self._push_undo("修改样式")
            keep_kind = self.selected.kind
            merged = style.copy()
            self.selected.style = merged
            self.selected.kind = keep_kind
            self._sync_undo_after()
            self.update()

    def apply_style_to_selected(self, **overrides: object) -> None:
        if self.selected is None:
            return
        self._push_undo("修改样式")
        for key, value in overrides.items():
            if hasattr(self.selected.style, key):
                setattr(self.selected.style, key, value)
        self.update()

    # ------------------------------------------------------------------ #
    # 视图
    # ------------------------------------------------------------------ #
    def fit_to_window(self) -> None:
        display = self._display_size()
        if display.isNull():
            return
        available_w = max(50, self.width() - 32)
        available_h = max(50, self.height() - 32)
        self.zoom = min(available_w / display.width(),
                        available_h / display.height(), 1.0)
        self.zoom = max(0.05, self.zoom)
        self._center_image()
        self.zoom_changed.emit(self.zoom)
        self.update()

    def zoom_to(self, value: float, *, anchor: QPointF | None = None) -> None:
        """缩放到 ``value``，保持 ``anchor``（widget 坐标）下的图像点不动。

        锚点守恒的推导：``to_image(a) = a/zoom + offset``，要求缩放前后
        ``a`` 对应同一图像点，则
        ``offset_new = offset_old + a/zoom_old − a/zoom_new``。
        **减号方向写反的症状**：光标处的点不守恒、偏移项被镜像放大，
        实际观感就是"缩放永远朝着左上角跑"（用户反馈的原话）。
        """
        value = max(0.05, min(16.0, value))
        if anchor is None:
            anchor = QPointF(self.width() / 2, self.height() / 2)
        before = self.to_image(anchor)
        self.zoom = value
        after = self.to_image(anchor)
        self._offset += before - after
        self._clamp_offset()
        self.zoom_changed.emit(self.zoom)
        self.update()

    def zoom_in(self) -> None:
        self.zoom_to(self.zoom * 1.25)

    def zoom_out(self) -> None:
        self.zoom_to(self.zoom / 1.25)

    def zoom_reset(self) -> None:
        self.zoom_to(1.0)

    def _center_image(self) -> None:
        display = self._display_size()
        if display.isNull():
            return
        self._offset = QPointF(
            (display.width() - self.width() / self.zoom) / 2,
            (display.height() - self.height() / self.zoom) / 2,
        )

    def _clamp_offset(self) -> None:
        display = self._display_size()
        if display.isNull():
            return
        view_w = self.width() / self.zoom
        view_h = self.height() / self.zoom
        margin = 80 / self.zoom
        max_x = max(margin, display.width() - view_w + margin)
        max_y = max(margin, display.height() - view_h + margin)
        self._offset = QPointF(
            max(-margin, min(self._offset.x(), max_x)),
            max(-margin, min(self._offset.y(), max_y)),
        )

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().resizeEvent(event)
        if self._display_size().isNull():
            return
        # 若之前是“适应窗口”状态，则跟随缩放
        previous = getattr(self, "_last_fit_zoom", None)
        if previous is None or abs(self.zoom - previous) < 1e-6:
            self.fit_to_window()
        self._last_fit_zoom = self.zoom

    # ------------------------------------------------------------------ #
    # 坐标换算
    # ------------------------------------------------------------------ #
    def to_image(self, point: QPointF) -> QPointF:
        return QPointF(point.x() / self.zoom + self._offset.x(),
                       point.y() / self.zoom + self._offset.y())

    def to_widget(self, point: QPointF) -> QPointF:
        return QPointF((point.x() - self._offset.x()) * self.zoom,
                       (point.y() - self._offset.y()) * self.zoom)

    def _image_rect_widget(self) -> QRectF:
        display = self._display_image()
        if display.isNull():
            return QRectF()
        top_left = self.to_widget(QPointF(-self._decor_offset.x(), -self._decor_offset.y())
                                  if self._decor is not None else QPointF(0, 0))
        return QRectF(top_left, QSizeF(display.width() * self.zoom,
                                       display.height() * self.zoom))

    # ------------------------------------------------------------------ #
    # 绘制
    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.theme.bg))
        if self._base_image.isNull():
            painter.setPen(QColor(self.theme.text_muted))
            painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), "没有图像")
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self.zoom < 1.0)
        image_rect = self._image_rect_widget()

        # 透明棋盘格
        display = self._display_image()
        if self._checkerboard and display.hasAlphaChannel():
            self._draw_checkerboard(painter, image_rect)

        painter.save()
        painter.translate(-self._offset.x() * self.zoom, -self._offset.y() * self.zoom)
        painter.scale(self.zoom, self.zoom)
        if self._decor is not None:
            # 美化成品：内容 (0,0) 在成品里的落点是 _decor_offset，反向平移后
            # 标注/鼠标的「原内容坐标系」一概不变。
            painter.drawImage(QPointF(-self._decor_offset.x(), -self._decor_offset.y()),
                              self._decor)
        else:
            painter.drawImage(0, 0, self._base_image)

        self.renderer.source = self._base_image
        if self._decor is not None:
            # 成品里标注被圆角/外框包住：预览同样把标注裁进圆角内容区，
            # 保证「画布所见 = 导出所得」。
            radius = float(getattr(self, "_decor_clip_radius", 0) or 0)
            if radius > 0:
                clip = QPainterPath()
                clip.addRoundedRect(QRectF(0, 0, self._base_image.width(),
                                           self._base_image.height()), radius, radius)
                painter.setClipPath(clip)
        self.renderer.draw_all(painter, self.shapes)
        if self.active_shape is not None:
            self.renderer.draw(painter, self.active_shape)

        if self._crop_rect is not None:
            self._draw_crop_overlay(painter)
        painter.restore()

        # 选中框与手柄（屏幕坐标，保证手柄大小恒定）
        if self._show_handles:
            if self.selected is not None:
                self._draw_shape_frame(painter, self.selected, accent=True)
            elif self._hover_shape is not None and self.tool is None:
                self._draw_shape_frame(painter, self._hover_shape, accent=False)

        self._draw_border(painter, image_rect)
        self._draw_zoom_badge(painter)

    def _draw_checkerboard(self, painter: QPainter, rect: QRectF) -> None:
        size = 10
        light = QColor(58, 58, 66)
        dark = QColor(46, 46, 53)
        painter.fillRect(rect, dark)
        painter.setClipRect(rect)
        rows = int(rect.height() // size) + 2
        columns = int(rect.width() // size) + 2
        for row in range(rows):
            for column in range(columns):
                if (row + column) % 2 == 0:
                    painter.fillRect(QRectF(rect.left() + column * size, rect.top() + row * size,
                                            size, size), light)
        painter.setClipping(False)

    def _draw_border(self, painter: QPainter, rect: QRectF) -> None:
        painter.setPen(QPen(QColor(255, 255, 255, 26), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)

    def _draw_shape_frame(self, painter: QPainter, shape: Shape, *, accent: bool) -> None:
        rect = shape.bbox()
        top_left = self.to_widget(rect.topLeft())
        bottom_right = self.to_widget(rect.bottomRight())
        frame = QRectF(top_left, bottom_right)
        color = QColor(self.theme.accent) if accent else QColor(255, 255, 255, 90)
        pen = QPen(color, 1.2)
        if not accent:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(frame)
        if not accent:
            return
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        for point in self._handles_screen(shape):
            painter.drawEllipse(point, _HANDLE_SIZE / 2, _HANDLE_SIZE / 2)

    def _draw_crop_overlay(self, painter: QPainter) -> None:
        rect = self._crop_rect
        if rect is None:
            return
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(Qt.PenStyle.NoPen)
        # 在图像坐标下绘制，配合外面的变换。调暗范围按**展示图**算：
        # 美化预览开启时展示图比底图大一圈，否则外框区域不会被调暗。
        outer = QRectF(self._display_image().rect())
        dark = QPainterPathHelper.dim_path(outer.toRect(), rect)
        painter.fillPath(dark, QColor(0, 0, 0, 140))
        painter.setPen(QPen(QColor(255, 255, 255), 1.0 / max(0.05, self.zoom)))
        painter.drawRect(rect)
        third_pen = QPen(QColor(255, 255, 255, 90), 1.0 / max(0.05, self.zoom),
                         Qt.PenStyle.DashLine)
        painter.setPen(third_pen)
        for ratio in (1 / 3, 2 / 3):
            x = rect.left() + rect.width() * ratio
            y = rect.top() + rect.height() * ratio
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        painter.restore()

    def _draw_zoom_badge(self, painter: QPainter) -> None:
        text = f"{int(round(self.zoom * 100))}%"
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(12, 12, 16, 180))
        rect = QRectF(self.width() - 74, self.height() - 32, 62, 22)
        painter.drawRoundedRect(rect, 6, 6)
        painter.setPen(QColor("#C9C9D4"))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)

    # ------------------------------------------------------------------ #
    # 手柄与命中
    # ------------------------------------------------------------------ #
    def _handles_screen(self, shape: Shape) -> list[QPointF]:
        return [self.to_widget(point) for point in shape.handles()]

    def _shape_at(self, point: QPointF) -> Shape | None:
        tolerance = 6.0 / max(0.05, self.zoom)
        for shape in reversed(self.shapes):
            if shape.hit_test(point, tolerance):
                return shape
        return None

    def _handle_at(self, shape: Shape, point: QPointF) -> int:
        tolerance = _HANDLE_HIT / max(0.05, self.zoom)
        for index, handle in enumerate(shape.handles()):
            if abs(handle.x() - point.x()) <= tolerance and abs(handle.y() - point.y()) <= tolerance:
                return index
        return -1

    # ------------------------------------------------------------------ #
    # 鼠标
    # ------------------------------------------------------------------ #
    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        point = self.to_image(event.position())
        if event.button() == Qt.MouseButton.MiddleButton or self._space_pan:
            self._drag = _DragState(mode="pan", pan_origin=event.position(), offset_origin=QPointF(self._offset))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return

        if self.tool == "hand":
            # 小手工具：左键拖动 = 平移画布。Space+拖 / 中键 / 空白处拖动
            # 都是隐性操作，工具条上的小手按钮才是可发现的入口（用户反馈）。
            self._drag = _DragState(mode="pan", pan_origin=event.position(),
                                    offset_origin=QPointF(self._offset))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return

        if self.tool == "crop":
            self._drag = _DragState(mode="crop", start=point)
            self._crop_rect = QRectF(point, point)
            self.update()
            return

        if self.tool is None:
            if self.selected is not None:
                handle = self._handle_at(self.selected, point)
                if handle >= 0:
                    self._push_undo("缩放标注")
                    self._drag = _DragState(mode="shape-resize", start=point, handle=handle,
                                            shape=self.selected.clone())
                    return
            target = self._shape_at(point)
            if target is not None:
                self.selected = target
                self._push_undo("移动标注")
                self._drag = _DragState(mode="shape-move", start=point, shape=target.clone())
                self.selection_changed.emit()
                self.update()
                return
            self.selected = None
            self.selection_changed.emit()
            # **左键拖空白 = 平移画布**。此前只有中键 / Space+拖动能平移，
            # 用户反馈"无法手动控制拖动截图的位置"—— 默认（选择）模式下
            # 空白处左键拖动就应该直接平移，这是看图工具的通用直觉。
            self._drag = _DragState(mode="pan", pan_origin=event.position(),
                                    offset_origin=QPointF(self._offset))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
            return

        # 创建新形状
        self._push_undo("添加标注")
        self._draw_anchor = QPointF(point)
        shape = self._new_shape(point)
        self.active_shape = shape
        self._drag = _DragState(mode="create", start=point, shape=shape)
        self.update()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        position = event.position()
        point = self.to_image(position)
        self.cursor_moved.emit(point)
        mode = self._drag.mode

        if mode == "pan" and self._drag.pan_origin is not None \
                and self._drag.offset_origin is not None:
            # 注意必须判 ``is not None``：QPointF(0, 0) 是 falsy，用真值判断
            # 会让"从原点 offset 开始的平移"整个失效。
            delta = position - self._drag.pan_origin
            self._offset = self._drag.offset_origin - QPointF(delta.x() / self.zoom, delta.y() / self.zoom)
            self._clamp_offset()
            self.update()
            return

        if mode == "crop" and self._drag.start is not None:
            rect = normalize_rect(self._drag.start, point)
            self._crop_rect = self._intersect_image(rect)
            self.update()
            return

        if mode == "create" and self.active_shape is not None:
            self._update_active_shape(point, event.modifiers())
            self.update()
            return

        if mode == "shape-move" and self._drag.shape is not None and self.selected is not None:
            delta = point - self._drag.start
            self.selected.points = [QPointF(p.x() + delta.x(), p.y() + delta.y())
                                    for p in self._drag.shape.points]
            self.update()
            return

        if mode == "shape-resize" and self._drag.shape is not None and self.selected is not None:
            self.selected.points = [QPointF(p) for p in self._drag.shape.points]
            self.selected.move_handle(self._drag.handle, point)
            self.update()
            return

        # 悬停高亮与光标形状
        if self.tool is None:
            hover = self._shape_at(point)
            if hover is not self._hover_shape:
                self._hover_shape = hover
                self.update()
            cursor = Qt.CursorShape.ArrowCursor
            if self.selected is not None and self._handle_at(self.selected, point) >= 0:
                cursor = Qt.CursorShape.SizeFDiagCursor
            elif hover is not None:
                cursor = Qt.CursorShape.SizeAllCursor
            self.setCursor(cursor)
        else:
            self.setCursor(self._idle_cursor())

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        mode = self._drag.mode
        self._drag = _DragState()
        if mode == "pan":
            self.setCursor(self._idle_cursor())
            return
        if mode == "crop":
            if self._crop_rect is not None and (self._crop_rect.width() < 4 or self._crop_rect.height() < 4):
                self._crop_rect = None
                self.status_message.emit("裁剪区域太小，已取消")
            elif self._crop_rect is not None:
                self.apply_crop(self._crop_rect.toRect())
            self.update()
            return
        if mode == "create" and self.active_shape is not None:
            shape = self.active_shape
            self.active_shape = None
            if shape.kind == "text":
                self._edit_text(shape)
            elif self._valid(shape):
                self.shapes.append(shape)
                self.selected = shape
                self._sync_undo_after()
            else:
                self._drop_last_undo()
            self.shapes_changed.emit()
            self.selection_changed.emit()
            self.update()
            return
        if mode in ("shape-move", "shape-resize"):
            self._sync_undo_after()
            self.shapes_changed.emit()
            self.update()

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        point = self.to_image(event.position())
        target = self._shape_at(point)
        if target is not None and target.kind == "text":
            self.selected = target
            self._edit_text(target, existing=True)
            return
        if self.tool == "crop" and self._crop_rect is not None:
            self.apply_crop(self._crop_rect.toRect())

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta()
        if delta.y() != 0:
            # 纵向滚轮 = 以光标为锚点缩放（Ctrl 同效，幅度略大）。
            self.zoom_to(self.zoom * (1.15 if delta.y() > 0 else 1 / 1.15)
                         if event.modifiers() & Qt.KeyboardModifier.ControlModifier
                         else self.zoom * (1.12 if delta.y() > 0 else 1 / 1.12),
                         anchor=event.position())
        elif delta.x() != 0:
            # 横向滚轮（触摸板双指左右滑）= 水平平移。一格 120/8° 滚约 48 widget px。
            self._offset = QPointF(
                self._offset.x() + delta.x() / 120.0 * 48.0 / self.zoom,
                self._offset.y())
            self._clamp_offset()
            self.update()
        event.accept()

    def contextMenuEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        point = self.to_image(QPointF(event.pos()))
        target = self._shape_at(point)
        if target is not None:
            self.selected = target
            self.update()
        menu = QMenu(self)
        if target is not None:
            menu.addAction(self._action("删除标注", "trash", self.delete_selected))
            menu.addAction(self._action("置于顶层", "layers", lambda: self.raise_shape(target)))
            menu.addAction(self._action("置于底层", "layers", lambda: self.lower_shape(target)))
            menu.addSeparator()
        menu.addAction(self._action("适应窗口", "fit", self.fit_to_window))
        menu.addAction(self._action("实际大小 100%", "zoom-in", self.zoom_reset))
        if menu.actions():
            menu.exec(event.globalPos())

    def _action(self, text: str, icon_name: str, slot: Callable[[], None]) -> QAction:
        from .. import icons

        action = QAction(icons.icon(icon_name, self.theme.text, 16), text, self)
        action.triggered.connect(lambda _=False: slot())
        return action

    # ------------------------------------------------------------------ #
    # 键盘
    # ------------------------------------------------------------------ #
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space:
            self._space_pan = True
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.delete_selected()
            return
        step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        deltas = {
            Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0),
            Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step),
        }
        if event.key() in deltas and self.selected is not None:
            dx, dy = deltas[event.key()]
            self.selected.translate(dx, dy)
            self.update()
            self.shapes_changed.emit()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._crop_rect is not None:
            self.apply_crop(self._crop_rect.toRect())
            return
        if event.key() == Qt.Key.Key_Escape and self._crop_rect is not None:
            self._crop_rect = None
            self.update()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space:
            self._space_pan = False
            self.setCursor(self._idle_cursor())
            return
        super().keyReleaseEvent(event)

    # ------------------------------------------------------------------ #
    # 形状操作
    # ------------------------------------------------------------------ #
    def _new_shape(self, point: QPointF) -> Shape:
        tool = self.tool or "rect"
        style = self.style.copy()
        shape = Shape(kind=tool, points=[QPointF(point), QPointF(point)], style=style)
        if tool in ("text", "number"):
            shape.points = [QPointF(point)]
        if tool == "number":
            numbers = [s.number for s in self.shapes if s.kind == "number"]
            shape.number = (max(numbers) + 1) if numbers else 1
        if tool == "highlight":
            shape.style.opacity = max(60, min(255, int(style.opacity * 0.5) or 110))
        return shape

    def _update_active_shape(self, point: QPointF, modifiers) -> None:  # type: ignore[no-untyped-def]
        shape = self.active_shape
        if shape is None:
            return
        if shape.kind in ("pen", "highlight", "blur_brush"):
            if not shape.points or (shape.points[-1] - point).manhattanLength() > 1.2:
                shape.points.append(QPointF(point))
            return
        if shape.kind == "number":
            shape.points = [QPointF(point)]
            return
        # 锚点用按下时记录的落点，**不是** ``points[0]``（后者已被归一化改写）
        start = self._draw_anchor if self._draw_anchor is not None else (
            shape.points[0] if shape.points else point)
        end = QPointF(point)

        # ---- 向量语义：line / arrow 必须保留「起点→终点」的真实顺序 ----
        # 这里原来对所有形状无条件走 normalize_rect，于是「从左下拖到右上」被翻转成
        # 「左上→右下」—— 编辑器里画出来的箭头方向是错的（与截图遮罩曾经的问题同源）。
        if shape.kind in ("line", "arrow"):
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                dx, dy = end.x() - start.x(), end.y() - start.y()
                angle = round(math.atan2(dy, dx) / (math.pi / 4)) * (math.pi / 4)
                length = math.hypot(dx, dy)
                end = QPointF(start.x() + math.cos(angle) * length,
                              start.y() + math.sin(angle) * length)
            shape.points = [QPointF(start), end]
            return

        # ---- 文字：落点就是落点，不能被矩形归一化搬走 ----
        if shape.kind == "text":
            shape.points = [QPointF(start)]
            return

        # ---- 矩形语义 ----
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            rect = normalize_rect(start, end)
            side = max(rect.width(), rect.height())
            end = QPointF(start.x() + (side if end.x() >= start.x() else -side),
                          start.y() + (side if end.y() >= start.y() else -side))
        rect = normalize_rect(start, end)
        shape.points = [rect.topLeft(), rect.bottomRight()]

    def _valid(self, shape: Shape) -> bool:
        if shape.kind in ("pen", "highlight", "blur_brush"):
            # 只看点数是不够的：``_new_shape`` 一开始就塞了两个**相同**的点，
            # 点一下不拖也会"有效"，于是提交一个看不见的退化形状。
            # 必须看实际外扩范围。
            if len(shape.points) < 2:
                return False
            xs = [p.x() for p in shape.points]
            ys = [p.y() for p in shape.points]
            return (max(xs) - min(xs)) >= 2 or (max(ys) - min(ys)) >= 2
        if shape.kind in ("text", "number"):
            return True
        if len(shape.points) < 2:
            return False
        rect = normalize_rect(shape.points[0], shape.points[1])
        return rect.width() >= 3 or rect.height() >= 3

    def delete_selected(self) -> None:
        if self.selected is None:
            return
        self._push_undo("删除标注")
        self.shapes = [s for s in self.shapes if s is not self.selected]
        self.selected = None
        self._sync_undo_after()
        self.shapes_changed.emit()
        self.selection_changed.emit()
        self.update()

    def raise_shape(self, shape: Shape) -> None:
        if shape not in self.shapes:
            return
        self._push_undo("调整层级")
        self.shapes.remove(shape)
        self.shapes.append(shape)
        self._sync_undo_after()
        self.update()

    def lower_shape(self, shape: Shape) -> None:
        if shape not in self.shapes:
            return
        self._push_undo("调整层级")
        self.shapes.remove(shape)
        self.shapes.insert(0, shape)
        self._sync_undo_after()
        self.update()

    def clear_shapes(self) -> None:
        if not self.shapes:
            return
        self._push_undo("清空标注")
        self.shapes = []
        self.selected = None
        self._sync_undo_after()
        self.shapes_changed.emit()
        self.update()

    # ------------------------------------------------------------------ #
    # 文字
    # ------------------------------------------------------------------ #
    def _edit_text(self, shape: Shape, *, existing: bool = False) -> None:
        popup = TextInputPopup(self.theme, shape, self)
        self._text_popup = popup

        def on_commit(committed: Shape) -> None:
            if not committed.text.strip():
                if not existing and self._undo:
                    self._drop_last_undo()
            else:
                if not existing:
                    self.shapes.append(committed)
                    self.selected = committed
                    self._sync_undo_after()
                else:
                    self.shapes_changed.emit()
            self.shapes_changed.emit()
            self.update()

        def on_cancel() -> None:
            if not existing:
                self._drop_last_undo()
            self.update()

        popup.committed.connect(on_commit)
        popup.cancelled.connect(on_cancel)
        position = self.mapToGlobal(QPoint(int(self.to_widget(shape.points[0]).x()),
                                           int(self.to_widget(shape.points[0]).y()) + 18))
        popup.show_near(position)
        if existing and shape.text:
            popup.editor.setPlainText(shape.text)

    # ------------------------------------------------------------------ #
    # 图像操作
    # ------------------------------------------------------------------ #
    def apply_crop(self, rect: QRect) -> None:
        rect = rect.intersected(self._base_image.rect())
        if rect.width() < 8 or rect.height() < 8:
            self.status_message.emit("裁剪区域太小")
            return
        if rect == self._base_image.rect():
            self._crop_rect = None
            self.update()
            return
        operation = CropOp(rect, self._base_image.size())
        operation.redo(self)
        self._push_op(operation)
        self._crop_rect = None
        self.tool = None
        self.fit_to_window()
        self.status_message.emit(f"已裁剪为 {rect.width()}×{rect.height()}")

    def rotate(self, clockwise: bool = True) -> None:
        operation = RotateOp(clockwise)
        operation.redo(self)
        self._push_op(operation)
        self.fit_to_window()
        self.status_message.emit("已旋转 90°")

    def flip(self, horizontal: bool = True) -> None:
        operation = FlipOp(horizontal)
        operation.redo(self)
        self._push_op(operation)
        self.status_message.emit("已翻转")

    def resize_image(self, size: QSize) -> None:
        if size.isEmpty() or size == self._base_image.size():
            return
        operation = ResizeOp(size)
        operation.redo(self)
        self._push_op(operation)
        self.fit_to_window()
        self.status_message.emit(f"已缩放到 {size.width()}×{size.height()}")

    def _shift_shapes(self, dx: float, dy: float) -> None:
        for shape in self.shapes:
            shape.translate(dx, dy)

    def _apply_point_transform(self, fn: Callable[[float, float], tuple[float, float]]) -> None:
        for shape in self.shapes:
            shape.points = [QPointF(*fn(p.x(), p.y())) for p in shape.points]

    def _intersect_image(self, rect: QRectF) -> QRectF:
        return rect.intersected(QRectF(self._base_image.rect()))

    # ------------------------------------------------------------------ #
    # 撤销栈
    # ------------------------------------------------------------------ #
    def _push_op(self, operation: CanvasOp) -> None:
        self._undo.append(operation)
        if len(self._undo) > self._max_undo:
            self._undo.pop(0)
        self._redo.clear()
        self.shapes_changed.emit()

    def _push_undo(self, label: str = "操作") -> None:
        """开始一次改动：记录当前形状快照，结束时调用 :meth:`_sync_undo_after`。"""
        self._pending_undo = _clone_shapes(self.shapes)
        self._pending_label = label

    def _sync_undo_after(self) -> None:
        before = getattr(self, "_pending_undo", None)
        if before is None:
            return
        after = _clone_shapes(self.shapes)
        if len(before) == len(after) and all(
            b.kind == a.kind and b.points == a.points and b.style == a.style and b.text == a.text
            and b.number == a.number
            for b, a in zip(before, after)
        ):
            self._pending_undo = None
            return
        self._push_op(ShapesOp(before, after, getattr(self, "_pending_label", "标注")))
        self._pending_undo = None

    def _drop_last_undo(self) -> None:
        if self._undo:
            self._undo.pop()
        self._pending_undo = None

    def undo(self) -> None:
        if not self._undo:
            self.status_message.emit("没有可撤销的操作")
            return
        operation = self._undo.pop()
        operation.undo(self)
        self._redo.append(operation)
        self.selected = None
        self.renderer.source = self._base_image
        self.shapes_changed.emit()
        self.update()

    def redo(self) -> None:
        if not self._redo:
            return
        operation = self._redo.pop()
        operation.redo(self)
        self._undo.append(operation)
        self.selected = None
        self.renderer.source = self._base_image
        self.shapes_changed.emit()
        self.update()

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def next_undo_label(self) -> str:
        return self._undo[-1].label if self._undo else ""


class QPainterPathHelper:
    """集中放置需要 QPainterPath 的小工具（避免在方法里反复 import）。"""

    @staticmethod
    def dim_path(outer: QRect, hole: QRectF):  # type: ignore[no-untyped-def]
        from PySide6.QtGui import QPainterPath

        path = QPainterPath()
        path.addRect(QRectF(outer))
        inner = QPainterPath()
        inner.addRect(hole)
        return path.subtracted(inner)
