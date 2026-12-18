"""标注模型与渲染引擎（截图覆盖层 / 编辑器 / 导出共用同一套实现）.

设计要点：
* :class:`Shape` 是**纯数据**（可序列化），因此撤销栈、历史库、贴图存档都能直接复用；
* :class:`ShapeRenderer` 只依赖 QPainter，覆盖层可直接画在屏幕上，导出时可画到离屏
  QImage 上，保证“所见即所得”；
* 马赛克 / 模糊从**原始底图**采样，因此多次绘制、移动、缩放都不会累积失真。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any, Iterable

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QImage, QPainter,
                           QPainterPath, QPainterPathStroker, QPen, QPolygonF)

from .log import get_logger

log = get_logger(__name__)

__all__ = [
    "Style", "Shape", "ShapeRenderer", "KINDS", "TOOL_LABELS",
    "point_segment_distance", "rect_from_points", "normalize_rect",
    "pixelate", "blur_region", "text_bounding_rect",
]

KINDS = (
    "rect", "ellipse", "line", "arrow", "pen", "highlight", "text",
    "number", "blur_brush", "mosaic", "blur", "frosted", "gel", "redact", "spotlight",
)

TOOL_LABELS = {
    "rect": "矩形",
    "ellipse": "椭圆",
    "line": "直线",
    "arrow": "箭头",
    "pen": "画笔",
    "highlight": "荧光笔",
    "text": "文字",
    "number": "序号",
    "mosaic": "马赛克",
    "blur": "模糊",
    "blur_brush": "手绘模糊",
    "frosted": "磨砂玻璃",
    "gel": "透明凝胶",
    "redact": "色块遮挡",
    "spotlight": "聚光灯",
}

_CJK_FONT_CACHE: str | None = None


def _ui_font_family() -> str:
    global _CJK_FONT_CACHE
    if _CJK_FONT_CACHE is None:
        try:
            from ..ui.theme import pick_cjk_font

            _CJK_FONT_CACHE = pick_cjk_font()
        except Exception:  # noqa: BLE001 - 无 GUI 环境下退回默认字体
            _CJK_FONT_CACHE = ""
    return _CJK_FONT_CACHE


# --------------------------------------------------------------------------- #
# 几何工具
# --------------------------------------------------------------------------- #
def point_segment_distance(point: QPointF, start: QPointF, end: QPointF) -> float:
    """点到线段的最短距离。"""
    dx, dy = end.x() - start.x(), end.y() - start.y()
    if dx == 0 and dy == 0:
        return math.hypot(point.x() - start.x(), point.y() - start.y())
    t = ((point.x() - start.x()) * dx + (point.y() - start.y()) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    proj_x, proj_y = start.x() + t * dx, start.y() + t * dy
    return math.hypot(point.x() - proj_x, point.y() - proj_y)


def normalize_rect(a: QPointF, b: QPointF) -> QRectF:
    return QRectF(QPointF(min(a.x(), b.x()), min(a.y(), b.y())),
                  QPointF(max(a.x(), b.x()), max(a.y(), b.y()))).normalized()


def rect_from_points(points: Iterable[QPointF]) -> QRectF:
    xs = [p.x() for p in points]
    ys = [p.y() for p in points]
    if not xs:
        return QRectF()
    return QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


# --------------------------------------------------------------------------- #
# 像素效果
# --------------------------------------------------------------------------- #
def pixelate(image: QImage, rect: QRect, block: int = 12) -> QImage:
    """马赛克：把区域缩小再放大（最近邻），得到方块化效果。"""
    rect = rect.intersected(image.rect())
    if rect.isEmpty():
        return QImage()
    block = max(2, int(block))
    source = image.copy(rect)
    small_w = max(1, rect.width() // block)
    small_h = max(1, rect.height() // block)
    small = source.scaled(small_w, small_h, Qt.AspectRatioMode.IgnoreAspectRatio,
                          Qt.TransformationMode.FastTransformation)
    return small.scaled(rect.width(), rect.height(), Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.FastTransformation)


def blur_region(image: QImage, rect: QRect, radius: int = 12) -> QImage:
    """模糊：降采样 + 平滑放大，近似高斯模糊但快得多（大图也不卡）。"""
    rect = rect.intersected(image.rect())
    if rect.isEmpty():
        return QImage()
    radius = max(2, int(radius))
    factor = max(2, radius // 2)
    source = image.copy(rect)
    small = source.scaled(max(1, rect.width() // factor), max(1, rect.height() // factor),
                          Qt.AspectRatioMode.IgnoreAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
    # 往返两次让过渡更柔和
    for _ in range(2):
        small = small.scaled(max(1, small.width() // 2), max(1, small.height() // 2),
                             Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        small = small.scaled(max(1, small.width() * 2), max(1, small.height() * 2),
                             Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    return small.scaled(rect.width(), rect.height(), Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)


def text_bounding_rect(shape: "Shape") -> QRectF:
    """文字外框（用于命中测试与选中框）。"""
    font = shape.font()
    metrics = QFontMetricsF(font)
    lines = (shape.text or " ").split("\n")
    width = max((metrics.horizontalAdvance(line) for line in lines), default=1.0)
    height = metrics.height() * len(lines)
    origin = shape.points[0] if shape.points else QPointF()
    padding = 4.0
    return QRectF(origin.x() - padding, origin.y() - padding,
                  width + padding * 2, height + padding * 2)


# --------------------------------------------------------------------------- #
# 样式与形状
# --------------------------------------------------------------------------- #
#: :class:`Style` 上可被属性条修改的字段白名单。
#: 用白名单而不是任意 ``setattr``，是因为属性名来自 UI 字符串 ——
#: 拼错一个字母会静默创建一个新属性，表现是「设置看起来成功了但毫无效果」。
STYLE_FIELDS: frozenset[str] = frozenset({
    "color", "width", "opacity", "fill", "fill_color", "fill_opacity",
    "font_size", "font_family", "bold", "italic", "text_outline",
    "text_background", "text_bg_color", "arrow_style", "block", "blur_radius",
    "number_style", "corner_radius", "shadow", "brush_size",
})


@dataclass
class Style:
    """标注样式（与具体形状无关，切换工具时各自保留上次设置）。"""

    #: 默认取自 design/tokens/annotation.json §4.9 的色板首色（朱砂）。
    #: 旧值是 iOS 霓虹红 #FF3B30（相对亮度 0.24 但饱和度过高，在浅色截图上刺眼），
    #: 已被 §4.11 禁令⑦ 明确排除。
    color: str = "#CA312E"
    width: int = 3
    opacity: int = 255
    fill: bool = False
    fill_color: str = "#CA312E"
    fill_opacity: int = 40
    font_size: int = 22
    font_family: str = ""
    bold: bool = False
    italic: bool = False
    text_outline: bool = False
    text_background: bool = False
    #: 文字底色（``text_background`` 打开时生效）。曾经写死黑色：
    #: 深色截图上黑底黑字直接隐形，用户却没有任何办法换色。
    text_bg_color: str = "#101014"
    arrow_style: str = "solid"        # solid / hollow / double
    block: int = 12                   # 马赛克块大小
    blur_radius: int = 12
    brush_size: int = 32
    number_style: str = "circle"      # circle / square / plain
    corner_radius: int = 0
    shadow: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Style":
        base = cls()
        for key, value in (data or {}).items():
            if hasattr(base, key):
                try:
                    setattr(base, key, value)
                except (TypeError, ValueError):
                    pass
        return base

    def copy(self, **overrides: Any) -> "Style":
        return replace(self, **overrides)

    def pen(self, scale: float = 1.0) -> QPen:
        color = QColor(self.color)
        color.setAlpha(max(0, min(255, int(self.opacity))))
        pen = QPen(color)
        pen.setWidthF(max(1.0, self.width * scale))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        return pen


@dataclass
class Shape:
    """一个标注对象。``points`` 使用**图像像素坐标**。"""

    kind: str
    points: list[QPointF] = field(default_factory=list)
    style: Style = field(default_factory=Style)
    text: str = ""
    number: int = 0
    extra: dict[str, Any] = field(default_factory=dict)
    selected: bool = False
    editing: bool = False

    # ---------------------------------------------------------------- #
    def clone(self) -> "Shape":
        return Shape(
            kind=self.kind,
            points=[QPointF(p) for p in self.points],
            style=self.style.copy(),
            text=self.text,
            number=self.number,
            extra=dict(self.extra),
        )

    def font(self) -> QFont:
        family = self.style.font_family or _ui_font_family()
        font = QFont(family) if family else QFont()
        font.setPointSizeF(max(6.0, self.style.font_size))
        font.setBold(self.style.bold)
        font.setItalic(self.style.italic)
        return font

    def bbox(self) -> QRectF:
        """形状包围盒（图像坐标）。"""
        if self.kind == "text":
            return text_bounding_rect(self)
        if self.kind == "number":
            size = self.number_size()
            origin = self.points[0] if self.points else QPointF()
            return QRectF(origin.x() - size / 2, origin.y() - size / 2, size, size)
        if self.kind in ("pen", "highlight", "blur_brush"):
            rect = rect_from_points(self.points)
            # 荧光笔用的是 5 倍线宽的粗笔触（见 ShapeRenderer._draw_highlight），
            # 外扩必须按**真实笔触**的一半来算，否则选中虚线框会切进笔迹、
            # 局部重绘的脏矩形会留下残影。
            half = self.style.width * 2.5 if self.kind == "highlight" else self.style.width / 2
            if self.kind == "blur_brush":
                half = self.style.brush_size / 2
            pad = max(2.0, half)
            return rect.adjusted(-pad, -pad, pad, pad)
        if len(self.points) >= 2:
            rect = normalize_rect(self.points[0], self.points[1])
            pad = max(2.0, self.style.width / 2 + 1)
            if self.kind == "arrow":
                pad = max(pad, self.arrow_size())
            return rect.adjusted(-pad, -pad, pad, pad)
        if self.points:
            return QRectF(self.points[0], self.points[0])
        return QRectF()

    def number_size(self) -> float:
        return max(18.0, self.style.font_size * 1.5)

    def arrow_size(self) -> float:
        return max(8.0, self.style.width * 3.4)

    def geometry_rect(self) -> QRectF:
        """仅几何形状的有效矩形（不含描边外扩）。"""
        if len(self.points) >= 2:
            return normalize_rect(self.points[0], self.points[1])
        return rect_from_points(self.points)

    # ---------------------------------------------------------------- #
    def hit_test(self, point: QPointF, tolerance: float = 6.0) -> bool:
        tol = tolerance + (self.style.brush_size if self.kind == "blur_brush" else self.style.width) / 2
        if self.kind == "text":
            return text_bounding_rect(self).adjusted(-tol, -tol, tol, tol).contains(point)
        if self.kind == "number":
            return self.bbox().adjusted(-tol, -tol, tol, tol).contains(point)
        if self.kind in ("pen", "highlight", "blur_brush"):
            if self.style.fill and self.kind == "pen":
                if QPolygonF(self.points).containsPoint(point, Qt.FillRule.WindingFill):
                    return True
            for index in range(len(self.points) - 1):
                if point_segment_distance(point, self.points[index], self.points[index + 1]) <= tol:
                    return True
            return False
        if len(self.points) >= 2:
            start, end = self.points[0], self.points[1]
            if self.kind in ("line", "arrow"):
                return point_segment_distance(point, start, end) <= tol
            rect = normalize_rect(start, end)
            if self.style.fill or self.kind in ("mosaic", "blur", "frosted", "gel", "redact", "spotlight"):
                return rect.adjusted(-tol, -tol, tol, tol).contains(point)
            inner = rect.adjusted(tol, tol, -tol, -tol)
            outer = rect.adjusted(-tol, -tol, tol, tol)
            return outer.contains(point) and not inner.contains(point)
        return False

    def handles(self, scale: float = 1.0) -> list[QPointF]:
        """选择手柄（图像坐标）。"""
        if self.kind in ("pen", "highlight", "blur_brush", "line", "arrow"):
            return [QPointF(p) for p in self.points]
        if self.kind in ("text", "number"):
            return []
        rect = self.geometry_rect()
        return [
            QPointF(rect.left(), rect.top()),
            QPointF(rect.right(), rect.top()),
            QPointF(rect.left(), rect.bottom()),
            QPointF(rect.right(), rect.bottom()),
        ]

    def translate(self, dx: float, dy: float) -> None:
        self.points = [QPointF(p.x() + dx, p.y() + dy) for p in self.points]

    def move_handle(self, index: int, point: QPointF) -> None:
        """拖动某个手柄（矩形类形状约束为对角缩放）。"""
        if self.kind in ("pen", "highlight", "blur_brush", "line", "arrow"):
            if 0 <= index < len(self.points):
                self.points[index] = QPointF(point)
            return
        if len(self.points) < 2:
            return
        rect = self.geometry_rect()
        corners = {"tl": rect.topLeft(), "tr": rect.topRight(),
                   "bl": rect.bottomLeft(), "br": rect.bottomRight()}
        opposite = {0: "br", 1: "bl", 2: "tr", 3: "tl"}
        fixed = corners[opposite[index]]
        self.points = [QPointF(fixed), QPointF(point)]

    def set_rect(self, rect: QRectF) -> None:
        self.points = [rect.topLeft(), rect.bottomRight()]

    # ---------------------------------------------------------------- #
    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "points": [[round(p.x(), 2), round(p.y(), 2)] for p in self.points],
            "style": self.style.to_dict(),
            "text": self.text,
            "number": self.number,
            "extra": {k: v for k, v in self.extra.items() if isinstance(v, (str, int, float, bool))},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Shape":
        points = [QPointF(float(p[0]), float(p[1])) for p in data.get("points", [])]
        return cls(
            kind=str(data.get("kind", "rect")),
            points=points,
            style=Style.from_dict(data.get("style", {})),
            text=str(data.get("text", "")),
            number=int(data.get("number", 0)),
            extra=dict(data.get("extra", {})),
        )


# --------------------------------------------------------------------------- #
# 渲染
# --------------------------------------------------------------------------- #
class ShapeRenderer:
    """把 :class:`Shape` 画到 QPainter 上。线程无关、无状态。"""

    def __init__(self, source: QImage | None = None) -> None:
        self.source = source          # 马赛克 / 模糊的采样底图
        self.preview: Shape | None = None

    # ---------------------------------------------------------------- #
    def draw_all(self, painter: QPainter, shapes: Iterable[Shape], *,
                 skip: Shape | None = None) -> None:
        for shape in shapes:
            if shape is skip:
                continue
            self.draw(painter, shape)

    def draw(self, painter: QPainter, shape: Shape) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            drawer = getattr(self, f"_draw_{shape.kind}", None)
            if drawer is None:
                self._draw_rect(painter, shape)
            else:
                drawer(painter, shape)
        finally:
            painter.restore()

    # ---------------------------------------------------------------- #
    def _draw_rect(self, painter: QPainter, shape: Shape) -> None:
        if len(shape.points) < 2:
            return
        rect = normalize_rect(shape.points[0], shape.points[1])
        radius = float(shape.style.corner_radius)
        if shape.style.fill:
            fill = QColor(shape.style.fill_color)
            fill.setAlpha(max(0, min(255, int(shape.style.fill_opacity * 255 / 100))))
            painter.setBrush(QBrush(fill))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(shape.style.pen())
        if radius > 0:
            painter.drawRoundedRect(rect, radius, radius)
        else:
            painter.drawRect(rect)

    def _draw_ellipse(self, painter: QPainter, shape: Shape) -> None:
        if len(shape.points) < 2:
            return
        rect = normalize_rect(shape.points[0], shape.points[1])
        if shape.style.fill:
            fill = QColor(shape.style.fill_color)
            fill.setAlpha(int(shape.style.fill_opacity * 255 / 100))
            painter.setBrush(QBrush(fill))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(shape.style.pen())
        painter.drawEllipse(rect)

    def _draw_line(self, painter: QPainter, shape: Shape) -> None:
        if len(shape.points) < 2:
            return
        painter.setPen(shape.style.pen())
        painter.drawLine(shape.points[0], shape.points[1])

    def _draw_arrow(self, painter: QPainter, shape: Shape) -> None:
        if len(shape.points) < 2:
            return
        start, end = shape.points[0], shape.points[1]
        pen = shape.style.pen()
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        size = shape.arrow_size()
        dx, dy = end.x() - start.x(), end.y() - start.y()
        if math.hypot(dx, dy) < 1e-6:
            # 零长度：angle 会退化成 0，箭头会朝左画出一个莫名其妙的「反向块」。
            # 落点预览（刚按下、还没拖动）正好落在这个分支上，所以必须早退。
            return
        angle = math.atan2(dy, dx)
        # 箭身缩短一点，避免穿透箭头
        body_end = QPointF(end.x() - math.cos(angle) * size * 0.75,
                           end.y() - math.sin(angle) * size * 0.75)
        painter.drawLine(start, body_end)

        left = QPointF(end.x() - math.cos(angle - math.pi / 7) * size,
                       end.y() - math.sin(angle - math.pi / 7) * size)
        right = QPointF(end.x() - math.cos(angle + math.pi / 7) * size,
                        end.y() - math.sin(angle + math.pi / 7) * size)

        if shape.style.arrow_style == "hollow":
            head = QPolygonF([end, left, right])
            color = QColor(shape.style.color)
            color.setAlpha(max(0, min(255, int(shape.style.opacity))))
            painter.setBrush(QBrush(color))
            painter.drawPolygon(head)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(start, body_end)
            return

        painter.drawLine(end, left)
        painter.drawLine(end, right)
        if shape.style.arrow_style == "double":
            back_left = QPointF(start.x() + math.cos(angle - math.pi / 7) * size * 0.8,
                                start.y() + math.sin(angle - math.pi / 7) * size * 0.8)
            back_right = QPointF(start.x() + math.cos(angle + math.pi / 7) * size * 0.8,
                                 start.y() + math.sin(angle + math.pi / 7) * size * 0.8)
            painter.drawLine(start, back_left)
            painter.drawLine(start, back_right)

    def _draw_pen(self, painter: QPainter, shape: Shape) -> None:
        if len(shape.points) < 2:
            if shape.points:
                pen = shape.style.pen()
                painter.setPen(pen)
                painter.drawPoint(shape.points[0])
            return
        pen = shape.style.pen()
        painter.setPen(pen)
        path = QPainterPath(shape.points[0])
        for point in shape.points[1:]:
            path.lineTo(point)
        if shape.style.fill:
            fill = QColor(shape.style.fill_color)
            fill.setAlpha(int(shape.style.fill_opacity * 255 / 100))
            painter.setBrush(QBrush(fill))
            path.closeSubpath()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    def _draw_highlight(self, painter: QPainter, shape: Shape) -> None:
        if len(shape.points) < 2:
            return
        color = QColor(shape.style.color)
        # 255 是「未显式设置」的哨兵值（Style 默认值 = 完全不透明），落到这里说明
        # 形状不是由荧光笔工具创建的（例如历史记录导入），用默认的柔和高亮。
        # 工具侧因此把「100% 不透明度」映射到 254 而不是 255 —— 否则会出现
        # 「设 100% 比 99% 更淡」的倒挂。
        base_alpha = shape.style.opacity if shape.style.opacity < 255 else 110
        color.setAlpha(max(20, min(255, base_alpha)))
        pen = QPen(color)
        pen.setWidthF(max(4.0, shape.style.width * 5))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath(shape.points[0])
        for point in shape.points[1:]:
            path.lineTo(point)
        painter.drawPath(path)

    def _draw_text(self, painter: QPainter, shape: Shape) -> None:
        if not shape.points:
            return
        text = shape.text or ""
        font = shape.font()
        metrics = QFontMetricsF(font)
        lines = text.split("\n")
        line_height = metrics.height()
        rect = text_bounding_rect(shape)

        if shape.style.text_background:
            background = QColor(shape.style.text_bg_color or "#101014")
            background.setAlpha(150)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(background))
            painter.drawRoundedRect(rect, 6, 6)

        color = QColor(shape.style.color)
        color.setAlpha(max(0, min(255, int(shape.style.opacity))))
        painter.setFont(font)
        baseline = shape.points[0].y() + metrics.ascent()
        for index, line in enumerate(lines):
            y = baseline + index * line_height
            if shape.style.text_outline:
                outline = QPen(QColor(0, 0, 0, 190))
                outline.setWidthF(max(2.0, font.pointSizeF() / 5))
                path = QPainterPath()
                path.addText(QPointF(shape.points[0].x(), y), font, line)
                painter.setPen(outline)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
            painter.setPen(QPen(color))
            painter.drawText(QPointF(shape.points[0].x(), y), line)

    def _draw_number(self, painter: QPainter, shape: Shape) -> None:
        if not shape.points:
            return
        size = shape.number_size()
        center = shape.points[0]
        rect = QRectF(center.x() - size / 2, center.y() - size / 2, size, size)
        color = QColor(shape.style.color)
        color.setAlpha(max(0, min(255, int(shape.style.opacity))))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(color))
        if shape.style.number_style == "circle":
            painter.drawEllipse(rect)
        elif shape.style.number_style == "square":
            painter.drawRoundedRect(rect, size * 0.22, size * 0.22)

        font = shape.font()
        font.setPointSizeF(max(8.0, size * 0.5))
        font.setBold(True)
        painter.setFont(font)
        if shape.style.number_style == "plain":
            # 纯数字样式没有底色，白字画在浅色截图上等于隐形
            # （实测 200x200 白底整格 0 像素变化）—— 直接用标注色画。
            painter.setPen(QPen(color))
        else:
            painter.setPen(QPen(QColor("#FFFFFF")))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), str(shape.number))

    # ---- 像素类 ---- #
    def _pixel_rect(self, shape: Shape) -> QRect:
        rect = shape.geometry_rect().toRect()
        return rect.intersected(self.source.rect()) if self.source is not None else rect

    def _draw_mosaic(self, painter: QPainter, shape: Shape) -> None:
        if self.source is None or len(shape.points) < 2:
            self._placeholder(painter, shape)
            return
        rect = self._pixel_rect(shape)
        if rect.isEmpty():
            return
        painter.drawImage(rect.topLeft(), pixelate(self.source, rect, shape.style.block))

    def _draw_blur(self, painter: QPainter, shape: Shape) -> None:
        if self.source is None or len(shape.points) < 2:
            self._placeholder(painter, shape)
            return
        rect = self._pixel_rect(shape)
        if rect.isEmpty():
            return
        painter.drawImage(rect.topLeft(), blur_region(self.source, rect, shape.style.blur_radius))

    def _draw_blur_brush(self, painter: QPainter, shape: Shape) -> None:
        if self.source is None or not shape.points:
            return
        rect = shape.bbox().toAlignedRect().intersected(self.source.rect())
        if rect.isEmpty():
            return
        path = QPainterPath(shape.points[0])
        for point in shape.points[1:]:
            path.lineTo(point)
        width = shape.style.brush_size
        if path.isEmpty():
            path.addEllipse(shape.points[0], width / 2, width / 2)
        else:
            stroke = QPainterPathStroker()
            stroke.setWidth(width)
            stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
            stroke.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            path = stroke.createStroke(path)
        painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
        painter.drawImage(rect.topLeft(), blur_region(self.source, rect, shape.style.blur_radius))

    def _draw_glass(self, painter: QPainter, shape: Shape) -> None:
        if self.source is None or len(shape.points) < 2:
            return
        rect = self._pixel_rect(shape)
        if rect.isEmpty():
            return
        from .glass import draw_gel, frosted

        strength = shape.style.blur_radius
        blurred = blur_region(self.source, rect, strength)
        if shape.kind == "frosted":
            painter.drawImage(rect.topLeft(), frosted(blurred))
        else:
            draw_gel(painter, QRectF(rect), blurred, strength)

    _draw_frosted = _draw_gel = _draw_glass

    def _draw_redact(self, painter: QPainter, shape: Shape) -> None:
        if len(shape.points) < 2:
            return
        rect = normalize_rect(shape.points[0], shape.points[1])
        color = QColor(shape.style.fill_color)
        color.setAlpha(max(0, min(255, int(shape.style.fill_opacity * 255 / 100))))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawRect(rect)

    def _draw_spotlight(self, painter: QPainter, shape: Shape) -> None:
        """聚光灯：整图压暗，只留选区明亮。"""
        if self.source is None or len(shape.points) < 2:
            self._placeholder(painter, shape)
            return
        rect = normalize_rect(shape.points[0], shape.points[1])
        color = QColor(0, 0, 0, max(40, min(220, int(shape.style.opacity * 0.75))))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(color))
        path = QPainterPath()
        path.addRect(QRectF(self.source.rect()))
        hole = QPainterPath()
        hole.addRoundedRect(rect, 8, 8)
        painter.drawPath(path.subtracted(hole))

    def _placeholder(self, painter: QPainter, shape: Shape) -> None:
        """没有底图时的虚线占位（例如从文件导入历史记录时）。"""
        painter.setPen(QPen(QColor(shape.style.color), 1, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(shape.geometry_rect())


def apply_shapes(image: QImage, shapes: Iterable[Shape], *, source: QImage | None = None) -> QImage:
    """把标注烘焙进图片，返回**新**图像（导出 / 复制 / 贴图用）。"""
    result = image.convertToFormat(QImage.Format.Format_ARGB32)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer = ShapeRenderer(source if source is not None else image)
    renderer.draw_all(painter, shapes)
    painter.end()
    return result
