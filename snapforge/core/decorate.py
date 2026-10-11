"""导出美化：圆角 / 阴影 / 内边距 / 背景 / 边框 / 水印（纯图像处理，不依赖界面）.

对标 iShot / Xnip / CleanShot 的“美化导出”。所有函数都返回**新图**，不修改入参，
因此可以被 GUI、CLI、批处理安全共用。
"""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QImage, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPixmap)

from .config import FrameConfig, WatermarkConfig
from .log import get_logger

log = get_logger(__name__)

__all__ = [
    "round_corners", "add_border", "add_shadow", "compose_background",
    "apply_frame", "apply_watermark", "decorate", "frame_content_offset",
    "frame_decor_rect",
]

POSITIONS = (
    "top-left", "top-center", "top-right",
    "center-left", "center", "center-right",
    "bottom-left", "bottom-center", "bottom-right",
)


def _as_argb(image: QImage) -> QImage:
    return image.convertToFormat(QImage.Format.Format_ARGB32)


def round_corners(image: QImage, radius: int) -> QImage:
    """给图片加圆角（保留透明通道）。"""
    radius = max(0, int(radius))
    if radius <= 0:
        return _as_argb(image)
    source = _as_argb(image)
    result = QImage(source.size(), QImage.Format.Format_ARGB32)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(QRectF(source.rect()), radius, radius)
    painter.setClipPath(path)
    painter.drawImage(0, 0, source)
    painter.end()
    return result


def add_border(image: QImage, width: int, color: str = "#FFFFFF", opacity: int = 60) -> QImage:
    """给图片描边（描边画在内侧，不改变尺寸）。"""
    width = max(0, int(width))
    if width <= 0:
        return _as_argb(image)
    result = _as_argb(image)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    stroke = QColor(color)
    stroke.setAlpha(max(0, min(255, int(opacity * 255 / 100))))
    pen = QPen(stroke)
    pen.setWidth(width)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    inset = width / 2
    painter.drawRect(QRectF(result.rect()).adjusted(inset, inset, -inset, -inset))
    painter.end()
    return result


def add_shadow(image: QImage, radius: int, opacity: int = 45, *, color: str = "#000000",
               offset_y: int | None = None) -> QImage:
    """给图片加投影，返回**扩大后**的图（四周留出阴影空间）。"""
    radius = max(0, int(radius))
    if radius <= 0:
        return _as_argb(image)
    source = _as_argb(image)
    pad = radius * 2
    offset_y = radius // 3 if offset_y is None else int(offset_y)
    result = QImage(source.width() + pad * 2, source.height() + pad * 2 + abs(offset_y),
                    QImage.Format.Format_ARGB32)
    result.fill(Qt.GlobalColor.transparent)

    # 用逐步收缩的黑色圆角矩形叠加近似高斯阴影：比 QGraphicsDropShadowEffect 更可控
    steps = max(6, radius)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    base_alpha = max(0.0, min(1.0, opacity / 100.0))
    shadow_rect = QRectF(pad, pad + offset_y, source.width(), source.height())
    for index in range(steps, 0, -1):
        spread = radius * index / steps
        alpha = int(255 * base_alpha * (1 - index / steps) ** 0.9 * (1.6 / steps) * 8)
        alpha = max(0, min(255, alpha))
        if alpha == 0:
            continue
        tint = QColor(color)
        tint.setAlpha(alpha)
        painter.setBrush(QBrush(tint))
        rect = shadow_rect.adjusted(-spread, -spread, spread, spread)
        painter.drawRoundedRect(rect, radius + spread * 0.6, radius + spread * 0.6)
    painter.end()

    compose = QPainter(result)
    compose.drawImage(QPoint(pad, pad), source)
    compose.end()
    return result


def _blurred_copy(image: QImage, strength: int = 36) -> QImage:
    """对图片做重度模糊（用于“毛玻璃”背景）。"""
    source = _as_argb(image)
    if source.isNull():
        return source
    factor = max(2, strength // 3)
    small = source.scaled(max(1, source.width() // factor), max(1, source.height() // factor),
                          Qt.AspectRatioMode.IgnoreAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
    return small.scaled(source.width(), source.height(), Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)


def compose_background(image: QImage, frame: FrameConfig, *, padding: int | None = None) -> QImage:
    """把图片放到带背景的更大画布上（纯色 / 渐变 / 透明 / 壁纸 / 毛玻璃）。"""
    source = _as_argb(image)
    pad = int(frame.padding if padding is None else padding)
    width = source.width() + pad * 2
    height = source.height() + pad * 2
    result = QImage(width, height, QImage.Format.Format_ARGB32)
    result.fill(Qt.GlobalColor.transparent)

    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    mode = (frame.background or "solid").lower()

    if mode == "solid":
        painter.fillRect(result.rect(), QColor(frame.background_color))
    elif mode == "gradient":
        gradient = QLinearGradient(0, 0, width, height)
        gradient.setColorAt(0.0, QColor(frame.gradient_from))
        gradient.setColorAt(1.0, QColor(frame.gradient_to))
        painter.fillRect(result.rect(), QBrush(gradient))
    elif mode == "blur":
        painter.drawImage(result.rect(), _blurred_copy(source))
        overlay = QColor(0, 0, 0, 40)
        painter.fillRect(result.rect(), overlay)
    elif mode == "wallpaper":
        path = Path(frame.wallpaper_path) if frame.wallpaper_path else None
        if path and path.exists():
            wallpaper = QImage(str(path))
            if not wallpaper.isNull():
                scaled = wallpaper.scaled(result.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                          Qt.TransformationMode.SmoothTransformation)
                painter.drawImage(QPoint((width - scaled.width()) // 2,
                                         (height - scaled.height()) // 2), scaled)
            else:
                painter.fillRect(result.rect(), QColor(frame.background_color))
        else:
            painter.fillRect(result.rect(), QColor(frame.background_color))
    else:  # transparent
        pass

    content = source
    if frame.border_width > 0:
        content = add_border(content, frame.border_width, frame.border_color, frame.border_opacity)
    if frame.radius > 0:
        content = round_corners(content, frame.radius)
    painter.drawImage(QPoint(pad, pad), content)
    painter.end()
    return result


def apply_frame(image: QImage, frame: FrameConfig) -> QImage:
    """完整美化流程：背景 + 圆角 + 边框 + 阴影。"""
    if not frame.enabled:
        return _as_argb(image)
    result = compose_background(image, frame)
    if frame.shadow > 0:
        result = add_shadow(result, frame.shadow, frame.shadow_opacity)
    elif frame.padding > 0 and (frame.background or "").lower() != "transparent":
        pass
    return result


def frame_content_offset(frame: FrameConfig) -> tuple[int, int]:
    """美化后**原内容 (0,0) 落在成品图里的坐标**（画布实时预览靠它对齐）。

    与 :func:`apply_frame` 的实现严格对应：

    * ``compose_background`` 把内容放在 ``(padding, padding)``；
    * ``add_shadow`` 再把整张合成图四周外扩 ``shadow*2``。阴影的 ``offset_y``
      只把**阴影**往下挪、并且只让**底边**多留 ``shadow//3``，内容本身不动。

    因此 ``成品宽 = 原宽 + 2*offset_x``、``成品高 = 原高 + 2*offset_y + shadow//3``
    两条恒等式成立，编辑器画布据此把标注坐标（原内容坐标系）对齐到成品图上。
    """
    if not frame.enabled:
        return (0, 0)
    pad = max(0, int(frame.padding))
    shadow = max(0, int(frame.shadow))
    extra = shadow * 2 if shadow > 0 else 0
    return (pad + extra, pad + extra)


def frame_decor_rect(content: QRectF, frame: FrameConfig) -> QRectF:
    """内容矩形在屏幕预览下应扩成的「美化外框」矩形（含阴影占位）。"""
    if not frame.enabled:
        return QRectF(content)
    pad = max(0.0, float(frame.padding))
    shadow = max(0, int(frame.shadow))
    outer = pad + (shadow * 2 if shadow > 0 else 0.0)
    extra_bottom = (shadow // 3) if shadow > 0 else 0.0
    return QRectF(content.left() - outer, content.top() - outer,
                  content.width() + outer * 2,
                  content.height() + outer * 2 + extra_bottom)


def _position_point(pos: str, canvas: QRect, item: tuple[int, int], margin: int) -> QPoint:
    """按九宫格方位计算左上角坐标。"""
    width, height = item
    pos = pos if pos in POSITIONS else "bottom-right"
    vertical, _, horizontal = pos.partition("-") if "-" in pos else ("center", "", pos)
    if pos == "center":
        vertical, horizontal = "center", "center"

    if horizontal == "left":
        x = canvas.left() + margin
    elif horizontal == "right":
        x = canvas.right() - width - margin
    else:
        x = canvas.left() + (canvas.width() - width) // 2

    if vertical == "top":
        y = canvas.top() + margin
    elif vertical == "bottom":
        y = canvas.bottom() - height - margin
    else:
        y = canvas.top() + (canvas.height() - height) // 2
    return QPoint(max(canvas.left(), x), max(canvas.top(), y))


def apply_watermark(image: QImage, watermark: WatermarkConfig) -> QImage:
    """添加文字水印或图片水印（支持九宫格定位与平铺）。"""
    if not watermark.enabled:
        return _as_argb(image)
    result = _as_argb(image)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    opacity = max(0, min(100, int(watermark.opacity))) / 100.0

    if watermark.image_path and Path(watermark.image_path).exists():
        logo = QImage(watermark.image_path)
        if not logo.isNull():
            target_w = max(24, int(watermark.font_size * 6))
            logo = logo.scaledToWidth(target_w, Qt.TransformationMode.SmoothTransformation)
            painter.setOpacity(opacity)
            if watermark.tile:
                step_x = logo.width() + watermark.margin * 4
                step_y = logo.height() + watermark.margin * 4
                for y in range(-logo.height(), result.height() + step_y, step_y):
                    for x in range(-logo.width(), result.width() + step_x, step_x):
                        painter.drawImage(QPoint(x, y), logo)
            else:
                point = _position_point(watermark.position, result.rect(),
                                        (logo.width(), logo.height()), watermark.margin)
                painter.drawImage(point, logo)
            painter.setOpacity(1.0)
            painter.end()
            return result

    text = watermark.text or "SnapForge"
    font = QFont()
    font.setPointSizeF(max(6.0, watermark.font_size))
    font.setBold(True)
    painter.setFont(font)
    metrics = QFontMetrics(font)
    color = QColor(watermark.color)
    color.setAlpha(int(255 * opacity))

    if watermark.tile:
        step_x = metrics.horizontalAdvance(text) + watermark.margin * 4
        step_y = metrics.height() + watermark.margin * 4
        painter.setPen(QPen(color))
        painter.translate(result.width() / 2, result.height() / 2)
        painter.rotate(-24)
        painter.translate(-result.width() / 2, -result.height() / 2)
        for y in range(-result.height(), result.height() * 2, step_y):
            for x in range(-result.width(), result.width() * 2, step_x):
                painter.drawText(QPoint(x, y), text)
        painter.end()
        return result

    width = metrics.horizontalAdvance(text)
    height = metrics.height()
    point = _position_point(watermark.position, result.rect(), (width, height), watermark.margin)
    # 描边提升可读性
    outline = QPen(QColor(0, 0, 0, int(150 * opacity)))
    outline.setWidthF(max(1.6, watermark.font_size / 8))
    path = QPainterPath()
    path.addText(QPointF(point.x(), point.y() + metrics.ascent()), font, text)
    painter.setPen(outline)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.setPen(QPen(color))
    painter.drawText(point.x(), point.y() + metrics.ascent(), text)
    painter.end()
    return result


def decorate(image: QImage, frame: FrameConfig | None = None,
             watermark: WatermarkConfig | None = None, *,
             corner_radius: int = 0) -> QImage:
    """便捷组合：先加圆角，再水印，最后美化外框。"""
    result = _as_argb(image)
    if corner_radius > 0 and (frame is None or not frame.enabled):
        result = round_corners(result, corner_radius)
    if watermark is not None:
        result = apply_watermark(result, watermark)
    if frame is not None and frame.enabled:
        result = apply_frame(result, frame)
    return result


def estimate_output_size(image: QImage, frame: FrameConfig) -> tuple[int, int]:
    """预估美化后的输出尺寸（界面显示用）。"""
    if not frame.enabled:
        return (image.width(), image.height())
    width = image.width() + frame.padding * 2
    height = image.height() + frame.padding * 2
    if frame.shadow > 0:
        width += frame.shadow * 4
        height += frame.shadow * 4 + math.ceil(frame.shadow / 3)
    return (width, height)
