"""OCR 取字子系统：后端自动选择 + 统一门面 API.

应用层只需要用这里的三个函数：

.. code-block:: python

    from snapforge.core import ocr

    if ocr.is_available():
        result = ocr.recognize(image, languages="chi_sim+eng")
        if result.ok:
            print(result.text)
        elif result.error:
            print("识别失败：", result.error)

后端优先级（``backend="auto"``）：**rapidocr → tesseract**。

* ``rapidocr``：``pip install rapidocr-onnxruntime``，模型随包分发、离线、纯 CPU、
  自带中英文，是**没有 tesseract 时的主力方案**；
* ``tesseract``：系统命令行，需要 ``sudo apt install tesseract-ocr tesseract-ocr-chi-sim``。

无论后端是否可用、识别是否成功，本模块的 API **永远不会抛异常**。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtGui import QImage

from ..log import get_logger
from .base import DEFAULT_LANGUAGES, OcrBackend, OcrLine, OcrResult, error_result
from .rapidocr import RapidOcrBackend
from .tesseract import TesseractBackend
from .vlm import VlmBackend

log = get_logger(__name__)

__all__ = [
    "OcrBackend",
    "OcrLine",
    "OcrResult",
    "DEFAULT_LANGUAGES",
    "BACKEND_ORDER",
    "ALL_BACKENDS",
    "available_backends",
    "get_backend",
    "recognize",
    "recognize_file",
    "is_available",
    "backend_infos",
    "default_languages",
    "reset",
]

#: ``auto`` 模式的挑选顺序（前者优先）。
#:
#: **本地后端排在前面是刻意的**：VLM 会把截图发到服务商（或本机 Ollama），
#: 属于"用户明确要求才用"的能力，不能因为配了 Key 就默认接管所有识别。
#: 用户想用 VLM 只需在设置里把「识别引擎」选成「多模态大模型」。
BACKEND_ORDER: tuple[str, ...] = ("rapidocr", "tesseract")

#: 声明式列出所有后端（含 VLM），设置界面按这个顺序展示
ALL_BACKENDS: tuple[str, ...] = ("vlm", "rapidocr", "tesseract")

#: 注册表：标识 -> 后端类
_BACKENDS: dict[str, type[OcrBackend]] = {
    VlmBackend.name: VlmBackend,
    RapidOcrBackend.name: RapidOcrBackend,
    TesseractBackend.name: TesseractBackend,
}

#: 后端实例缓存（RapidOCR 构建一次约 0.3~1 秒，必须复用）
_INSTANCES: dict[str, OcrBackend] = {}
_INSTANCE_LOCK = threading.RLock()


# --------------------------------------------------------------------------- #
# 能力探测
# --------------------------------------------------------------------------- #
def available_backends() -> list[str]:
    """返回本机可用的后端标识列表（按优先级排序，绝不抛异常）。

    注意 VLM 不进 ``auto`` 的候选（见 :data:`BACKEND_ORDER` 的说明），
    但它会出现在这里 —— 设置界面需要知道"VLM 配置好了没有"。
    """
    result: list[str] = []
    for name in ALL_BACKENDS:
        backend_cls = _BACKENDS.get(name)
        if backend_cls is None:
            continue
        try:
            if backend_cls.available():
                result.append(name)
        except Exception as exc:  # noqa: BLE001 - 探测失败视为不可用，不影响其它后端
            log.warning("后端 %s 探测异常：%s", name, exc)
    # 注册表里有、但不在 ALL_BACKENDS 中的后端也一并列出
    for name, backend_cls in _BACKENDS.items():
        if name in result or name in ALL_BACKENDS:
            continue
        try:
            if backend_cls.available():
                result.append(name)
        except Exception:  # noqa: BLE001
            continue
    return result


def is_available() -> bool:
    """本机是否存在任何可用的 OCR 后端。"""
    return bool(available_backends())


def backend_infos() -> list[dict[str, Any]]:
    """所有后端的能力摘要（设置界面用，顺序同 :data:`BACKEND_ORDER`）。"""
    infos: list[dict[str, Any]] = []
    for name in ALL_BACKENDS:
        backend_cls = _BACKENDS.get(name)
        if backend_cls is None:
            continue
        try:
            infos.append(backend_cls.info())
        except Exception as exc:  # noqa: BLE001
            infos.append(
                {
                    "name": name,
                    "display_name": name,
                    "available": False,
                    "languages": [],
                    "error": str(exc),
                }
            )
    return infos


def default_languages(backend: str = "auto") -> str:
    """给出该后端可用的默认语言串（自动降级为 ``eng``）。"""
    backend_cls = _resolve_class(backend)
    if backend_cls is None:
        return DEFAULT_LANGUAGES
    try:
        langs = tuple(backend_cls.languages())
    except Exception:  # noqa: BLE001
        langs = ()
    if not langs:
        return DEFAULT_LANGUAGES
    if "chi_sim" in langs and "eng" in langs:
        return "chi_sim+eng"
    return "+".join(langs)


def _resolve_class(name: str) -> type[OcrBackend] | None:
    """把 ``auto`` / 具体标识解析成后端类（不检查可用性）。"""
    key = (name or "auto").strip().lower()
    if key in ("auto", ""):
        return None
    return _BACKENDS.get(key)


# --------------------------------------------------------------------------- #
# 实例管理
# --------------------------------------------------------------------------- #
def get_backend(name: str = "auto") -> OcrBackend | None:
    """获取后端实例；不可用或名字非法时返回 ``None``（绝不抛异常）。

    ``name="auto"`` 时按 :data:`BACKEND_ORDER` 顺序挑第一个可用的后端。
    实例会被缓存复用 —— RapidOCR 的引擎加载代价不低。
    """
    key = (name or "auto").strip().lower()
    try:
        if key in ("auto", ""):
            # auto **不选 VLM**：它会把截图发到远端，必须是用户显式选择
            candidates = [name for name in available_backends()
                          if name in BACKEND_ORDER]
            if not candidates:
                log.info("没有可用的 OCR 后端（rapidocr / tesseract 均未安装）")
                return None
            key = candidates[0]
        backend_cls = _BACKENDS.get(key)
        if backend_cls is None:
            log.warning("未知的 OCR 后端：%s", name)
            return None
        with _INSTANCE_LOCK:
            instance = _INSTANCES.get(key)
            if instance is not None:
                return instance
            if not backend_cls.available():
                return None
            instance = backend_cls()
            _INSTANCES[key] = instance
            log.info("OCR 后端已启用：%s", key)
            return instance
    except Exception as exc:  # noqa: BLE001 - 后端构造失败不能让调用方崩
        log.exception("创建 OCR 后端 %s 失败：%s", name, exc)
        return None


def reset() -> None:
    """释放所有后端实例（改设置或测试收尾时调用）。"""
    with _INSTANCE_LOCK:
        for instance in _INSTANCES.values():
            try:
                instance.close()
            except Exception:  # noqa: BLE001
                pass
        _INSTANCES.clear()


# --------------------------------------------------------------------------- #
# 识别入口
# --------------------------------------------------------------------------- #
def recognize(
    image: QImage,
    *,
    languages: str = DEFAULT_LANGUAGES,
    backend: str = "auto",
    preprocess: bool = True,
    tesseract_cmd: str | None = None,
    config: Any = None,
) -> OcrResult:
    """识别一张 QImage。

    参数
    ----
    image: 待识别图片。
    languages: 语言串（如 ``"chi_sim+eng"``）；RapidOCR 会忽略它。
    backend: ``"auto"`` / ``"rapidocr"`` / ``"tesseract"``。
    preprocess: 是否做灰度 + 对比度 + 过采样预处理。
    tesseract_cmd: 覆盖 tesseract 可执行文件路径（对应 ``OcrConfig.tesseract_cmd``）。

    返回
    ----
    :class:`OcrResult`；**任何情况下都不会抛异常**。
    """
    try:
        if tesseract_cmd:
            TesseractBackend.configure(tesseract_cmd)
        # VLM 需要知道接口地址/模型/Key，这些都在 OcrConfig 上
        if config is None:
            try:
                from ..config import Settings

                config = Settings().load().ocr
            except Exception:  # noqa: BLE001
                config = None
        if config is not None:
            VlmBackend.configure(config)

        if image is None or image.isNull() or image.width() <= 0 or image.height() <= 0:
            return error_result(backend, "图像为空，无法识别。")

        key = (backend or "auto").strip().lower()
        if key not in ("auto", "") and key not in _BACKENDS:
            return error_result(
                backend,
                f"未知的 OCR 后端「{backend}」，可选：auto、{'、'.join(ALL_BACKENDS)}。",
            )

        instance = get_backend(backend)
        if instance is None:
            return error_result(backend or "auto", _unavailable_message(backend))

        result = instance.recognize(image, languages=languages, preprocess=preprocess)
        if not isinstance(result, OcrResult):  # pragma: no cover - 防御性检查
            return error_result(
                getattr(instance, "name", backend), "后端返回了非 OcrResult 的对象。"
            )

        # ---- VLM 失败时回退到本地 OCR ----
        # 网络抖动、Key 过期、服务商限流都会让 VLM 失败。此时**必须**还能出字，
        # 否则用户会以为"升级之后反而不能用了"。回退后把原因写在结果里，
        # 让用户知道这次是本地识别的（没有 Markdown 结构）。
        if instance.name == "vlm" and result.error:
            fallback_enabled = bool(getattr(config, "vlm_fallback", True)) if config else True
            if not fallback_enabled:
                return result
            local = _fallback_local(image, languages=languages, preprocess=preprocess)
            if local is None:
                return result
            # 写进 note 而不是 error：这是一次**成功**的结果，只是降级了。
            # 写 error 会让 result.ok 变成 False，UI 会把好消息显示成坏消息。
            local.note = f"多模态模型不可用，已回退到本地识别（无 Markdown 结构）。原因：{result.error}"
            log.warning("VLM 失败已回退本地 OCR：%s", result.error)
            return local
        return result
    except Exception as exc:  # noqa: BLE001 - 门面层的最终兜底
        log.exception("OCR 识别异常：%s", exc)
        return error_result(backend, f"OCR 识别异常：{exc}")


def recognize_file(path: str | Path, **kwargs: Any) -> OcrResult:
    """识别一个图片文件（支持中文路径）；参数同 :func:`recognize`。"""
    backend = str(kwargs.get("backend", "auto"))
    try:
        target = Path(path)
        if not target.exists():
            return error_result(backend, f"文件不存在：{target}")
        image = QImage()
        if not image.load(str(target)):
            return error_result(backend, f"无法读取图片（格式不支持或文件损坏）：{target}")
        return recognize(image, **kwargs)
    except Exception as exc:  # noqa: BLE001
        log.exception("OCR 识别文件异常：%s", exc)
        return error_result(backend, f"读取图片失败：{exc}")


def _fallback_local(image: QImage, *, languages: str,
                    preprocess: bool) -> OcrResult | None:
    """VLM 失败时用本地后端兜底；本地也没有就返回 None（保留原始错误）。"""
    for name in BACKEND_ORDER:
        backend_cls = _BACKENDS.get(name)
        if backend_cls is None:
            continue
        try:
            if not backend_cls.available():
                continue
            instance = get_backend(name)
            if instance is None:
                continue
            result = instance.recognize(image, languages=languages,
                                        preprocess=preprocess)
            if isinstance(result, OcrResult):
                return result
        except Exception as exc:  # noqa: BLE001 - 回退路径更不能抛
            log.debug("回退后端 %s 失败：%s", name, exc)
    return None


def _unavailable_message(backend: str) -> str:
    """没有可用后端时给出可操作的中文说明。"""
    key = (backend or "auto").strip().lower()
    if key in ("auto", ""):
        return (
            "未检测到可用的 OCR 后端。推荐安装离线中英文引擎："
            f"pip install rapidocr-onnxruntime --timeout 120"
            "（或安装系统包：sudo apt install tesseract-ocr tesseract-ocr-chi-sim）。"
        )
    hints = {
        "vlm": (
            "多模态大模型未配置完整。请在「设置 → 文字识别 → 多模态大模型」里填写"
            "接口地址与模型名，并设置 API Key（推荐用环境变量 "
            "SNAPFORGE_VLM_API_KEY）。本地模型可用 Ollama：ollama pull qwen2.5vl:7b"
        ),
        "rapidocr": f"RapidOCR 不可用，请执行：pip install rapidocr-onnxruntime --timeout 120",
        "tesseract": (
            "Tesseract 不可用：未找到 tesseract 命令，请执行 "
            "sudo apt install tesseract-ocr tesseract-ocr-chi-sim；"
            "若无法使用 apt，请在设置中改用 RapidOCR 后端。"
        ),
    }
    return hints.get(key, f"OCR 后端「{backend}」不可用，请检查安装。")
