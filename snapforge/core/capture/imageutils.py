"""图像工具：QImage / PIL 互转、光标合成、缩放与高质量保存.

Qt 是唯一的图像底座（截图、绘制、保存都走 Qt），PIL 只在需要时做重处理
（例如 OCR 预处理）；numpy/opencv 完全可选。
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

from PySide6.QtCore import QBuffer, QByteArray, QPoint, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPixmap

from ..log import get_logger

if TYPE_CHECKING:  # pragma: no cover
    from PIL.Image import Image as PILImage

log = get_logger(__name__)

__all__ = [
    "raw_to_qimage",
    "qimage_to_pil",
    "pil_to_qimage",
    "qimage_from_file",
    "qimage_to_bytes",
    "qimage_to_png_bytes",
    "save_qimage",
    "compose_cursor",
    "scale_image",
    "image_size",
    "is_blank",
    "desaturate",
]


def raw_to_qimage(
    data: bytes,
    width: int,
    height: int,
    stride: int,
    bpp: int = 32,
    byte_order: int = 0,
    masks: tuple[int, int, int] = (0xFF0000, 0xFF00, 0xFF),
) -> QImage:
    """把 X11 ``XGetImage`` 的原始字节包装成 QImage。

    支持最常见的 32bpp/24bpp（BGRA）与 16bpp（RGB565）两种情况；其余格式抛
    ``ValueError``，由调用方回退到 Qt 抓屏。
    """
    if width <= 0 or height <= 0:
        raise ValueError("空图像")
    if bpp == 32:
        # LSBFirst + red_mask=0xFF0000 → 内存布局 BGRA，正好等于 Format_RGB32
        image = QImage(data, width, height, stride, QImage.Format.Format_RGB32)
        return image.copy()
    if bpp == 24:
        image = QImage(data, width, height, stride, QImage.Format.Format_RGB888)
        return image.copy()
    if bpp == 16:
        image = QImage(data, width, height, stride, QImage.Format.Format_RGB16)
        return image.copy()
    raise ValueError(f"不支持的位深：bpp={bpp} byte_order={byte_order} masks={masks}")


def qimage_to_pil(image: QImage) -> "PILImage":
    """QImage → PIL.Image（RGB）。"""
    from PIL import Image as PILImageModule

    if image.format() != QImage.Format.Format_RGB888:
        image = image.convertToFormat(QImage.Format.Format_RGB888)
    width, height = image.width(), image.height()
    buffer = image.constBits()
    return PILImageModule.frombuffer("RGB", (width, height), bytes(buffer), "raw", "RGB", image.bytesPerLine(), 1)


def pil_to_qimage(image: "PILImage") -> QImage:
    """PIL.Image → QImage（拷贝数据，PIL 对象可以被安全回收）。"""
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGB")
    data = image.tobytes("raw", image.mode)
    fmt = QImage.Format.Format_RGB888 if image.mode == "RGB" else QImage.Format.Format_RGBA8888
    qimage = QImage(data, image.width, image.height, image.width * len(image.mode), fmt)
    return qimage.copy()


def qimage_from_file(path: str) -> QImage:
    """读取图片文件（支持中文路径）。"""
    image = QImage()
    image.load(path)
    return image


def qimage_to_bytes(image: QImage, fmt: str = "PNG", quality: int = 95) -> bytes:
    """编码为字节流（用于剪贴板、网络、写文件）。"""
    buffer = QBuffer(QByteArray())
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    fmt_upper = fmt.upper()
    if fmt_upper in ("JPG", "JPEG"):
        image.save(buffer, "JPEG", quality)
    elif fmt_upper == "WEBP":
        image.save(buffer, "WEBP", quality)
    else:
        image.save(buffer, fmt_upper if fmt_upper in ("PNG", "BMP", "TIFF") else "PNG")
    data = bytes(buffer.data())
    buffer.close()
    return data


def qimage_to_png_bytes(image: QImage) -> bytes:
    return qimage_to_bytes(image, "PNG")


def save_qimage(image: QImage, path: str, fmt: str | None = None, quality: int = 92) -> bool:
    """保存图片；``fmt`` 为空时由扩展名决定。"""
    fmt_upper = (fmt or path.rsplit(".", 1)[-1]).upper()
    if fmt_upper in ("JPG", "JPEG"):
        return bool(image.save(path, "JPEG", quality))
    if fmt_upper == "WEBP":
        return bool(image.save(path, "WEBP", quality))
    return bool(image.save(path, fmt_upper if fmt_upper in ("PNG", "BMP", "TIFF") else "PNG"))


def compose_cursor(image: QImage, cursor: tuple[bytes, int, int, int, int] | None, x: int, y: int,
                   *, offset: tuple[int, int] = (0, 0)) -> QImage:
    """把 XFixes 取到的光标像素叠加到图片上（``x, y`` 为光标在图片中的位置）。"""
    if not cursor:
        return image
    data, width, height, xhot, yhot = cursor
    if width <= 0 or height <= 0:
        return image
    cursor_image = QImage(data, width, height, width * 4, QImage.Format.Format_ARGB32).copy()
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    painter.drawImage(QPoint(x - xhot - offset[0], y - yhot - offset[1]), cursor_image)
    painter.end()
    return image


def scale_image(image: QImage, max_width: int, *, smooth: bool = True) -> QImage:
    """按最大宽度等比缩放（不放大）。"""
    if max_width <= 0 or image.width() <= max_width:
        return image
    return image.scaledToWidth(
        max_width,
        Qt.TransformationMode.SmoothTransformation if smooth else Qt.TransformationMode.FastTransformation,
    )


def image_size(image: QImage | QPixmap) -> tuple[int, int]:
    return (image.width(), image.height())


def is_blank(image: QImage, *, tolerance: int = 2) -> bool:
    """判断图片是否几乎纯色（用于检测抓屏失败的黑屏）。"""
    if image.isNull() or image.width() < 2 or image.height() < 2:
        return True
    first = image.pixel(0, 0)
    step_x = max(1, image.width() // 24)
    step_y = max(1, image.height() // 24)
    for y in range(0, image.height(), step_y):
        for x in range(0, image.width(), step_x):
            pixel = image.pixel(x, y)
            r1, g1, b1 = QColor(first).red(), QColor(first).green(), QColor(first).blue()
            r2, g2, b2 = QColor(pixel).red(), QColor(pixel).green(), QColor(pixel).blue()
            if abs(r1 - r2) > tolerance or abs(g1 - g2) > tolerance or abs(b1 - b2) > tolerance:
                return False
    return True


def desaturate(image: QImage, factor: float = 1.0) -> QImage:
    """去饱和（0=原图，1=完全灰度）；用于选中区域外的视觉弱化。"""
    from PySide6.QtGui import QColorMatrix  # noqa: F401  (仅 Qt6.5+ 提供，缺少时下面回退)

    del QColorMatrix
    result = image.convertToFormat(QImage.Format.Format_ARGB32)
    # 逐像素处理大图较慢，用 QPainter 的灰度合成更快
    gray = QImage(result.size(), QImage.Format.Format_ARGB32)
    gray.fill(Qt.GlobalColor.transparent)
    painter = QPainter(gray)
    painter.drawImage(0, 0, result)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(gray.rect(), QColor(120, 120, 120, int(255 * factor)))
    painter.end()
    return gray


def screen_for_point(point: QPoint):  # type: ignore[no-untyped-def]
    """返回包含指定全局点的屏幕。"""
    for screen in QGuiApplication.screens():
        if screen.geometry().contains(point):
            return screen
    return QGuiApplication.primaryScreen()


def encode_png(image: QImage) -> bytes:
    buffer = io.BytesIO()
    buffer.write(qimage_to_png_bytes(image))
    return buffer.getvalue()
