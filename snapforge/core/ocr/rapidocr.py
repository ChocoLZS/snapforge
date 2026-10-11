"""RapidOCR 后端：纯 CPU、自带中英文模型、无需任何系统依赖.

**这是本项目在没有 tesseract 时的主力方案。** ``rapidocr_onnxruntime`` 把
PP-OCR 的检测/方向分类/识别三个 ONNX 模型直接打包在 wheel 里（实测 16MB：
    PP-OCRv4 的 det 4.5MB + rec 10.4MB，加 PP-OCRv2 mobile 方向分类 0.6MB），
``pip install rapidocr-onnxruntime`` 之后立刻可用，不需要 apt、不需要下载模型、
不依赖网络。

实现要点：

* **惰性导入 + 单例引擎** —— 构建引擎约 0.3~1 秒、占用约 150MB 内存，因此只在
  真正识别时才导入并缓存；:meth:`close` 可主动释放。
* **串行调用** —— onnxruntime 的 ``InferenceSession`` 并发调用并不安全，用模块级
  锁把识别串行化（截图工具同时只会跑一次 OCR，没有性能损失）。
* **绝不抛异常** —— 所有失败都转成中文 ``error``。
"""

from __future__ import annotations

import importlib.util
import threading
import time
from typing import Any

from PySide6.QtGui import QImage

from ..log import get_logger
from .base import OcrBackend, OcrLine, OcrResult, empty_result, error_result, preprocess_image

log = get_logger(__name__)

__all__ = ["RapidOcrBackend"]

#: 发行包名（pip）
PACKAGE_NAME = "rapidocr-onnxruntime"

#: 导入名
MODULE_NAME = "rapidocr_onnxruntime"

_INSTALL_HINT = (
    f"pip install {PACKAGE_NAME} --timeout 120"
    "（若网络不稳定可加 --no-deps 并单独安装 onnxruntime）"
)

# 引擎单例与串行锁
_ENGINE: Any = None
_ENGINE_LOCK = threading.Lock()
_CALL_LOCK = threading.Lock()
_ENGINE_ERROR: str = ""

#: 单个像素的处理顺序：PIL -> numpy -> BGR（RapidOCR 期望 OpenCV 风格的 BGR）
_BOX_KEYS = ("box", "points", "dt_box")


def _module_available(module: str) -> bool:
    """``find_spec`` 的安全包装（缺父包或 ``__spec__`` 为 None 时会抛）。"""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError, AttributeError):
        return False


class RapidOcrBackend(OcrBackend):
    """RapidOCR（onnxruntime）后端。"""

    name = "rapidocr"
    display_name = "RapidOCR（ONNX Runtime，离线中英文）"

    # ------------------------------------------------------------------ #
    # 能力探测
    # ------------------------------------------------------------------ #
    @classmethod
    def available(cls) -> bool:
        """仅做 ``importlib.util.find_spec`` 探测，不导入、不加载模型、绝不抛异常。"""
        try:
            if not _module_available(MODULE_NAME):
                return False
            # onnxruntime 是硬依赖：缺失时 import 会失败，这里提前判掉
            return _module_available("onnxruntime")
        except Exception as exc:  # noqa: BLE001
            log.warning("探测 RapidOCR 失败：%s", exc)
            return False

    @classmethod
    def languages(cls) -> tuple[str, ...]:
        """RapidOCR 自带 PP-OCR 中文模型，覆盖简体/繁体中文 + 英文 + 数字/符号。

        模型版本由所装的 rapidocr-onnxruntime 决定（实测 1.4.4 带的是 PP-OCRv4），
        这里不写死具体版本号，避免包升级后文档变成错的。
        """
        return ("chi_sim", "eng") if cls.available() else ()

    @classmethod
    def version(cls) -> str:
        """已安装的 rapidocr-onnxruntime 版本号（探测不到返回空串）。"""
        try:
            from importlib.metadata import version as _version

            return _version(PACKAGE_NAME)
        except Exception:  # noqa: BLE001 - 元数据缺失不影响识别
            return ""

    # ------------------------------------------------------------------ #
    # 引擎生命周期
    # ------------------------------------------------------------------ #
    @staticmethod
    def _get_engine() -> Any:
        """惰性创建并缓存引擎；创建失败时抛出 ``RuntimeError``（中文说明）。"""
        global _ENGINE, _ENGINE_ERROR
        if _ENGINE is not None:
            return _ENGINE
        with _ENGINE_LOCK:
            if _ENGINE is not None:
                return _ENGINE
            if _ENGINE_ERROR:
                raise RuntimeError(_ENGINE_ERROR)
            try:
                from rapidocr_onnxruntime import RapidOCR  # 惰性导入：只在真正要用时加载
            except Exception as exc:  # noqa: BLE001 - 导入期的任何问题都转成中文说明
                _ENGINE_ERROR = f"导入 {MODULE_NAME} 失败：{exc}；可尝试重新安装：{_INSTALL_HINT}"
                raise RuntimeError(_ENGINE_ERROR) from exc
            try:
                _ENGINE = RapidOCR()
            except Exception as exc:  # noqa: BLE001 - 模型文件损坏 / 显存不足 / 版本不兼容
                _ENGINE_ERROR = (
                    f"初始化 RapidOCR 引擎失败：{exc}；"
                    f"请检查模型文件是否完整（重装：{_INSTALL_HINT}）"
                )
                raise RuntimeError(_ENGINE_ERROR) from exc
            log.info(
                "RapidOCR 引擎已就绪（版本 %s，模型随包分发、离线可用）",
                RapidOcrBackend.version() or "未知",
            )
            return _ENGINE

    def close(self) -> None:
        """释放共享引擎（下次识别会重新加载）。"""
        global _ENGINE, _ENGINE_ERROR
        with _ENGINE_LOCK:
            _ENGINE = None
            _ENGINE_ERROR = ""
        log.info("RapidOCR 引擎已释放")

    # ------------------------------------------------------------------ #
    # 识别
    # ------------------------------------------------------------------ #
    def recognize(self, image: QImage, *, languages: str, preprocess: bool) -> OcrResult:
        """识别图片。

        ``languages`` 会被忽略（RapidOCR 的模型是中英文混合的，不能按语言切换），
        参数保留是为了和其它后端保持同一套接口。
        """
        started = time.perf_counter()
        del languages  # 模型固定为中英文混合，无法按语言切换

        if image is None or image.isNull() or image.width() <= 0 or image.height() <= 0:
            return error_result(self.name, "图像为空，无法识别。")

        try:
            engine = self._get_engine()
        except RuntimeError as exc:
            return error_result(self.name, str(exc))
        except Exception as exc:  # noqa: BLE001 - 兜底
            return error_result(self.name, f"RapidOCR 引擎不可用：{exc}")

        source = preprocess_image(image) if preprocess else image
        try:
            array = self._to_bgr_array(source)
        except Exception as exc:  # noqa: BLE001 - 图像转换失败（缺 numpy 等）
            return error_result(
                self.name, f"图像转换失败（需要 numpy，可执行 pip install numpy）：{exc}"
            )

        try:
            with _CALL_LOCK:  # onnxruntime 会话不可并发调用
                output = engine(array)
        except Exception as exc:  # noqa: BLE001 - 推理异常绝不外泄
            return error_result(self.name, f"RapidOCR 推理失败：{exc}")

        elapsed = time.perf_counter() - started
        try:
            lines = self._parse_output(output, scale=self._scale_of(image, source))
        except Exception as exc:  # noqa: BLE001 - 输出结构随版本变化，解析失败不崩
            return error_result(self.name, f"解析 RapidOCR 输出失败：{exc}")

        if not lines:
            return empty_result(self.name, elapsed=elapsed)
        text = "\n".join(line.text for line in lines if line.text).strip()
        log.info("RapidOCR 识别完成：%d 行，耗时 %.2fs", len(lines), elapsed)
        return OcrResult(text=text, lines=lines, backend=self.name, elapsed=elapsed, error="")

    # ------------------------------------------------------------------ #
    # 内部工具
    # ------------------------------------------------------------------ #
    @staticmethod
    def _to_bgr_array(image: QImage) -> Any:
        """QImage -> BGR ``numpy.ndarray``（RapidOCR 期望 OpenCV 风格的输入）。"""
        import numpy as np

        from ..capture.imageutils import qimage_to_pil

        pil_image = qimage_to_pil(image).convert("RGB")
        rgb = np.array(pil_image, dtype=np.uint8)  # 复制一份，避免依赖 QImage 生命周期
        return np.ascontiguousarray(rgb[:, :, ::-1])

    @staticmethod
    def _scale_of(original: QImage, processed: QImage) -> float:
        """预处理放大倍率，用于把包围盒映射回原图坐标。"""
        try:
            if original is None or processed is None or original.width() <= 0:
                return 1.0
            return float(processed.width()) / float(original.width())
        except ZeroDivisionError:  # pragma: no cover
            return 1.0

    def _parse_output(self, output: Any, *, scale: float = 1.0) -> list[OcrLine]:
        """把 ``engine(img)`` 的返回值解析成 :class:`OcrLine` 列表。

        RapidOCR 的返回是 ``(result, elapse)``，``result`` 为
        ``[[box, text, score], ...]``；``box`` 是 4 个角点
        ``[[x0, y0], [x1, y1], [x2, y2], [x3, y3]]``。
        """
        payload = output
        if isinstance(output, tuple) and output:
            payload = output[0]
        if not payload:
            return []
        if isinstance(payload, dict):  # 少数版本会返回带键的字典
            payload = payload.get("result") or payload.get("dt_boxes") or []

        scale = scale if scale and scale > 0 else 1.0
        lines: list[OcrLine] = []
        for item in payload:
            parsed = self._parse_item(item, scale)
            if parsed is not None:
                lines.append(parsed)
        return lines

    @staticmethod
    def _parse_item(item: Any, scale: float) -> OcrLine | None:
        """解析单条结果，兼容 list/tuple/dict 三种形态。"""
        box: Any = None
        text = ""
        score: Any = 0.0

        if isinstance(item, dict):
            for key in _BOX_KEYS:
                if key in item:
                    box = item[key]
                    break
            text = str(item.get("text") or item.get("label") or "")
            score = item.get("score", item.get("confidence", 0.0))
        elif isinstance(item, (list, tuple)):
            if len(item) < 2:
                return None
            box = item[0]
            text = str(item[1])
            score = item[2] if len(item) > 2 else 0.0
        else:
            return None

        text = text.strip()
        if not text:
            return None
        try:
            confidence = float(score)
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence > 1.0:  # 有些版本给的是 0~100
            confidence /= 100.0

        rect = _box_to_rect(box, scale)
        return OcrLine(text=text, box=rect, confidence=max(0.0, min(1.0, confidence)))


def _box_to_rect(box: Any, scale: float) -> tuple[int, int, int, int] | None:
    """把 4 点多边形（或已有矩形）转成 ``(x, y, w, h)``，并映射回原图坐标。"""
    if box is None:
        return None
    try:
        points: list[tuple[float, float]] = []
        for point in box:
            if isinstance(point, (list, tuple)) and len(point) >= 2:
                points.append((float(point[0]), float(point[1])))
        if not points:
            return None
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        left, top = min(xs), min(ys)
        width, height = max(xs) - left, max(ys) - top
        return (
            int(round(left / scale)),
            int(round(top / scale)),
            max(1, int(round(width / scale))),
            max(1, int(round(height / scale))),
        )
    except (TypeError, ValueError, IndexError):  # pragma: no cover - 结构异常时放弃包围盒
        return None
