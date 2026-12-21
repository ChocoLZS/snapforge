"""局部玻璃效果。按选区生成纹理，预览和成品使用相同的采样方式。"""
from __future__ import annotations

import math
import random
from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen


@lru_cache(maxsize=1)
def _grain() -> QImage:
    # 固定随机种子，拖拽时颗粒不闪动。只缓存一张与截图无关的灰度纹理。
    data = random.Random(42).randbytes(192 * 192)
    return QImage(data, 192, 192, 192, QImage.Format.Format_Grayscale8).copy()


def frosted(blurred: QImage) -> QImage:
    painter = QPainter(blurred)
    try:
        painter.fillRect(blurred.rect(), QColor(255, 255, 255, 36))
        painter.setOpacity(0.23)
        painter.fillRect(blurred.rect(), QBrush(_grain()))
    finally:
        painter.end()
    return blurred


def _refract(blurred: QImage, strength: int) -> QImage:
    """在低分辨率底图上用网格模拟凸起边缘和轻微波纹，限制拖动开销。"""
    from PIL import Image
    from .capture.imageutils import pil_to_qimage, qimage_to_pil

    w, h = blurred.width(), blurred.height()
    if min(w, h) < 8:
        return blurred
    scale = min(1.0, 640 / max(w, h))
    size = (max(2, round(w * scale)), max(2, round(h * scale)))
    image = qimage_to_pil(blurred.scaled(*size, Qt.AspectRatioMode.IgnoreAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation))
    width, height = size
    amount = min(strength * scale, min(size) * 0.18)

    def sample(x, y):
        u, v = x / width, y / height
        dx = (1 - 2*u)**5 + 0.45 * math.sin(8*v + 3*u) * math.sin(math.pi*u)
        dy = (1 - 2*v)**5 + 0.5 * math.sin(10*u + 2*v) * math.sin(math.pi*v)
        return (min(width, max(0, x + amount * dx)),
                min(height, max(0, y + amount * dy)))

    mesh = []
    step = max(4, max(size) // 24)
    for y in range(0, height, step):
        for x in range(0, width, step):
            r, b = min(width, x + step), min(height, y + step)
            quad = sample(x, y) + sample(x, b) + sample(r, b) + sample(r, y)
            mesh.append(((x, y, r, b), quad))
    # Pillow 9.0 尚未引入 Transform / Resampling 枚举。
    mesh_mode = getattr(Image, "Transform", Image).MESH
    bilinear = getattr(Image, "Resampling", Image).BILINEAR
    result = image.transform(size, mesh_mode, mesh, bilinear)
    return pil_to_qimage(result)


def draw_gel(painter: QPainter, area: QRectF, blurred: QImage, strength: int) -> None:
    texture = _refract(blurred, strength)
    radius = min(area.width() / 2, area.height() / 2, 12 + strength * 1.6)
    path = QPainterPath()
    path.addRoundedRect(area, radius, radius)
    painter.setClipPath(path, Qt.ClipOperation.IntersectClip)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.drawImage(area, texture)
    sheen = QLinearGradient(area.topLeft(), area.bottomLeft())
    for stop, alpha in ((0, 170), (.08, 68), (.35, 15), (.8, 32), (1, 95)):
        sheen.setColorAt(stop, QColor(255, 255, 255, alpha))
    painter.fillPath(path, sheen)
    rim = QLinearGradient(area.topLeft(), area.bottomRight())
    for stop, color in ((0, "#ffffff"), (.4, "#88ffffff"), (.7, "#55304066"), (1, "#edffffff")):
        rim.setColorAt(stop, QColor(color))
    painter.strokePath(path, QPen(QBrush(rim), min(6.0, radius * 0.24)))
