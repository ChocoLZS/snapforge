"""OCR 抽象层：结果模型、后端接口与共享预处理.

设计要点：

* **纯数据模型，不依赖具体引擎** —— :class:`OcrResult` 可 JSON 序列化，能直接进历史
  记录、写进 CLI 输出或塞进剪贴板，不需要认识任何 OCR 引擎的对象。
* **后端不可抛异常契约** —— :meth:`OcrBackend.recognize` 的实现必须自己吞掉所有异常，
  失败时返回 ``error`` 为中文说明的 :class:`OcrResult`。截图工具的后台线程一旦被打断
  就会让用户丢掉刚截的图，宁可返回空结果也不能抛。
* **预处理只用 PIL** —— 灰度 + 自动对比度 + 图案增强 + 1.5~2 倍过采样，对屏幕小字
  （12~14px 的界面文字）识别率提升非常明显，且不引入任何新依赖。
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtGui import QImage

from ..capture.imageutils import pil_to_qimage, qimage_to_pil
from ..log import get_logger

log = get_logger(__name__)

__all__ = [
    "OcrLine",
    "OcrResult",
    "OcrBackend",
    "error_result",
    "empty_result",
    "preprocess_image",
    "DEFAULT_LANGUAGES",
    "PREPROCESS_SCALE",
]

#: 默认语言组合：简体中文 + 英文（与 :class:`snapforge.core.config.OcrConfig` 保持一致）
DEFAULT_LANGUAGES = "chi_sim+eng"

#: 预处理时默认的过采样倍率（屏幕小字放大后识别率提升明显；过大反而变慢且无收益）
PREPROCESS_SCALE = 1.8

#: 预处理放大的上限：超过该边长就不再放大，避免 4K 长截图把内存吃满
_MAX_PREPROCESS_EDGE = 4200


@dataclass
class OcrLine:
    """一行（或一个文本块）的识别结果。"""

    text: str
    box: tuple[int, int, int, int] | None = None  # (x, y, w, h)，相对**原图**坐标
    confidence: float = 0.0  # 0.0 ~ 1.0

    def as_dict(self) -> dict[str, Any]:
        """转成可 JSON 序列化的字典。"""
        return {
            "text": self.text,
            "box": list(self.box) if self.box else None,
            "confidence": round(float(self.confidence), 4),
        }


@dataclass
class OcrResult:
    """一次 OCR 的完整结果。

    ``error`` 为空表示引擎**正常执行完毕**（此时 ``text`` 仍可能为空，代表画面里
    没有文字）；``error`` 非空表示这次识别没有成功，内容是可以直接展示给用户的中文说明。
    """

    text: str = ""
    lines: list[OcrLine] = field(default_factory=list)
    backend: str = ""
    elapsed: float = 0.0
    error: str = ""
    #: ``text`` 是否为 Markdown。只有多模态大模型（VLM）后端能真正还原版面，
    #: 本地 OCR 输出的是一堆没有结构的行，此时该字段为 False —— 结果窗口据此
    #: 决定是"渲染 Markdown"还是"按纯文本显示"。
    markdown: bool = False
    #: 非致命提示（例如"VLM 失败已回退到本地识别"）。
    #: **不能写进 ``error``** —— ``ok`` 的定义是"没有 error 且有文本"，
    #: 把提示塞进 error 会让一次**成功**的回退显示成失败。
    note: str = ""

    @property
    def ok(self) -> bool:
        """是否识别成功且拿到了非空文本。"""
        return not self.error and bool(self.text.strip())

    def is_empty(self) -> bool:
        """引擎跑完了，但一个字符都没认出来。"""
        return not self.error and not self.text.strip()

    def as_dict(self) -> dict[str, Any]:
        """转成可 JSON 序列化的字典（历史记录 / CLI 用）。"""
        return {
            "text": self.text,
            "lines": [line.as_dict() for line in self.lines],
            "backend": self.backend,
            "elapsed": round(float(self.elapsed), 4),
            "error": self.error,
            "ok": self.ok,
            "markdown": self.markdown,
            "note": self.note,
            "empty": self.is_empty(),
        }

    def __str__(self) -> str:  # pragma: no cover - 仅用于日志/调试
        if self.error:
            return f"<OcrResult {self.backend} 失败：{self.error}>"
        return f"<OcrResult {self.backend} {len(self.text)}字 {self.elapsed:.2f}s>"


def error_result(backend: str, message: str, *, elapsed: float = 0.0) -> OcrResult:
    """构造一个失败结果（统一出口，避免各处漏填 backend）。"""
    log.warning("OCR(%s) 失败：%s", backend or "?", message)
    return OcrResult(text="", lines=[], backend=backend, elapsed=elapsed, error=message)


def empty_result(backend: str, *, elapsed: float = 0.0) -> OcrResult:
    """构造一个“跑通了但没文字”的结果。"""
    return OcrResult(text="", lines=[], backend=backend, elapsed=elapsed, error="")


def preprocess_image(
    image: QImage,
    *,
    scale: float = PREPROCESS_SCALE,
    contrast: float = 1.55,
    grayscale: bool = True,
) -> QImage:
    """OCR 前的图像增强：灰度 + 自动对比度 + 对比度增强 + 过采样。

    参数
    ----
    image:
        原始截图（QImage）。
    scale:
        过采样倍率，``1.0`` 表示不放大；建议 1.5~2.0。
    contrast:
        ``PIL.ImageEnhance.Contrast`` 的增强系数，``1.0`` 表示不变。
    grayscale:
        是否转灰度。多数引擎对灰度图更稳（尤其深色主题截图）。

    返回
    ----
    处理后的 QImage（RGB）。任何一步失败都会退化为原图，绝不抛异常。
    """
    if image is None or image.isNull() or image.width() <= 0 or image.height() <= 0:
        return image
    try:
        pil_image = qimage_to_pil(image)

        if grayscale:
            from PIL import ImageOps

            # 深色主题截图（浅字深底）反相后更接近常规 OCR 训练数据
            pil_image = ImageOps.grayscale(pil_image)
            try:
                pil_image = ImageOps.autocontrast(pil_image, cutoff=1)
            except (OSError, ValueError):  # pragma: no cover - 极端尺寸才会触发
                pass
            if _is_dark(pil_image):
                pil_image = ImageOps.invert(pil_image)

        if contrast and abs(contrast - 1.0) > 1e-3:
            from PIL import ImageEnhance

            pil_image = ImageEnhance.Contrast(pil_image).enhance(float(contrast))

        if scale and scale > 1.0:
            width, height = pil_image.size
            longest = max(width, height)
            if longest > 0 and longest < _MAX_PREPROCESS_EDGE:
                factor = min(float(scale), _MAX_PREPROCESS_EDGE / float(longest))
                if factor > 1.0:
                    from PIL import Image as PILImageModule

                    pil_image = pil_image.resize(
                        (max(1, int(width * factor)), max(1, int(height * factor))),
                        PILImageModule.Resampling.LANCZOS,
                    )

        return pil_to_qimage(pil_image)
    except Exception as exc:  # noqa: BLE001 - 预处理失败就退回原图，不能影响识别主流程
        log.warning("OCR 预处理失败，改用原图：%s", exc)
        return image


def _is_dark(pil_image: Any, *, threshold: int = 110) -> bool:
    """粗略判断图片是否为“深底浅字”（用缩略图均值，代价可忽略）。"""
    try:
        thumb = pil_image.copy()
        thumb.thumbnail((32, 32))
        values: list[int] = []
        for pixel in thumb.getdata():
            if isinstance(pixel, tuple):  # 彩色图：按亮度加权
                values.append(int(0.299 * pixel[0] + 0.587 * pixel[1] + 0.114 * pixel[2]))
            else:
                values.append(int(pixel))
        if not values:
            return False
        return (sum(values) / len(values)) < threshold
    except Exception:  # noqa: BLE001 - 判断失败就当作浅底
        return False


class OcrBackend(ABC):
    """OCR 后端接口。

    子类必须实现 :meth:`recognize`，并且**保证不向调用方抛异常**；同时提供
    ``available()`` / ``languages()`` 两个只读能力探测接口供设置界面与自动选择使用。
    """

    #: 内部标识（配置里写入的值）
    name: str = ""
    #: 界面上展示的中文名称
    display_name: str = ""

    @classmethod
    def available(cls) -> bool:
        """能力探测：本机是否可以使用该后端。**不允许抛异常**。"""
        return False

    @classmethod
    def languages(cls) -> tuple[str, ...]:
        """该后端支持的语言代码（不可用时返回空元组）。**不允许抛异常**。"""
        return ()

    @classmethod
    def info(cls) -> dict[str, Any]:
        """给设置界面用的能力摘要。"""
        try:
            available = bool(cls.available())
        except Exception:  # noqa: BLE001 - 探测本身出问题也算不可用
            available = False
        try:
            languages = tuple(cls.languages()) if available else ()
        except Exception:  # noqa: BLE001
            languages = ()
        return {
            "name": cls.name,
            "display_name": cls.display_name,
            "available": available,
            "languages": list(languages),
        }

    @abstractmethod
    def recognize(self, image: QImage, *, languages: str, preprocess: bool) -> OcrResult:
        """识别一张图。

        参数
        ----
        image: 待识别图片（QImage，通常来自截图）。
        languages: 语言代码，如 ``"chi_sim+eng"``；不支持的实现可以忽略。
        preprocess: 是否在识别前做灰度/对比度/过采样增强。

        返回
        ----
        :class:`OcrResult`；失败时 ``error`` 为中文说明，**不得抛异常**。
        """
        raise NotImplementedError

    def close(self) -> None:
        """释放后端占用的资源（引擎句柄、临时文件等）。默认无操作。"""
        return None

    @staticmethod
    def _timed() -> float:
        """返回当前时间戳，供子类统计耗时。"""
        return time.perf_counter()
