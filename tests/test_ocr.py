"""OCR 子系统测试：门面 API、后端参数传递、预处理分支、真实识别.

运行（在仓库根目录）::

    python3 -m pytest tests/test_ocr.py -q          # 安静模式
    python3 -m pytest tests/test_ocr.py -q -s       # 打印真实识别文本

约定：无 ``DISPLAY`` 时强制使用 Qt 的 ``offscreen`` 平台插件，保证纯终端环境也能跑
（否则 ``QGuiApplication`` 会因为连不上 X 而直接 abort）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

# 允许脱离 `python -m pytest`（例如 IDE 直接运行）时也能 import snapforge
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 必须在导入 PySide6 之前决定 Qt 平台插件
if not os.environ.get("DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QImage, QPainter  # noqa: E402

from snapforge.core import ocr  # noqa: E402
from snapforge.core.ocr.base import (  # noqa: E402
    OcrBackend,
    OcrLine,
    OcrResult,
    preprocess_image,
)
from snapforge.core.ocr.tesseract import TesseractBackend, language_package_hint  # noqa: E402

#: 测试用文本（中英混排 + 数字，与需求一致）
SAMPLE_TEXT = "闪构 SnapForge 测试 1234"
#: 首选中文字体，取不到时回退到字体库里的任意 CJK 字体
PREFERRED_FONT = "Noto Sans CJK SC"


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def qt_app() -> Any:
    """文本绘制需要 QGuiApplication（字体数据库依赖它）。"""
    app = QGuiApplication.instance()
    if app is None:
        app = QGuiApplication([])
    return app


@pytest.fixture(scope="module")
def sample_image(qt_app: Any) -> QImage:
    """用 QPainter 画一张含「闪构 SnapForge 测试 1234」的中文图。"""
    image = QImage(900, 180, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setPen(QColor("black"))
        painter.setFont(QFont(_pick_cjk_font(), 52))
        painter.drawText(24, 118, SAMPLE_TEXT)
    finally:
        painter.end()
    return image


def _pick_cjk_font() -> str:
    """从字体库里挑一个真实存在的 CJK 字体（找不到就返回空串用默认字体）。"""
    try:
        families = set(QFontDatabase.families())
    except Exception:  # noqa: BLE001 - 没有 QGuiApplication 时字体库不可用
        return ""
    if PREFERRED_FONT in families:
        return PREFERRED_FONT
    for family in sorted(families):
        if "CJK" in family or "Noto Sans SC" in family or "WenQuanYi" in family:
            return family
    return ""


class RecordingBackend(OcrBackend):
    """只记录调用参数的假后端，用来验证门面的参数传递与预处理分支。"""

    name = "recording"
    display_name = "测试用假后端"

    #: 类级别的调用记录（测试里逐条断言）
    calls: list[dict[str, Any]] = []
    #: 类级别的可用性开关
    is_available: bool = True

    @classmethod
    def available(cls) -> bool:
        return cls.is_available

    @classmethod
    def languages(cls) -> tuple[str, ...]:
        return ("chi_sim", "eng", "deu")

    def recognize(self, image: QImage, *, languages: str, preprocess: bool) -> OcrResult:
        # 与真实后端一致：preprocess=True 时先走共享的预处理（灰度 + 对比度 + 过采样）
        processed = preprocess_image(image) if preprocess else image
        RecordingBackend.calls.append(
            {
                "languages": languages,
                "preprocess": preprocess,
                "size": (image.width(), image.height()),
                "processed_size": (processed.width(), processed.height()),
            }
        )
        return OcrResult(
            text="假后端结果",
            lines=[OcrLine(text="假后端结果", box=(1, 2, 3, 4), confidence=0.9)],
            backend=self.name,
            elapsed=0.01,
        )


@pytest.fixture
def fake_backend(monkeypatch: pytest.MonkeyPatch) -> type[RecordingBackend]:
    """把假后端注册进门面，并在测试结束后自动还原。"""
    RecordingBackend.calls = []
    RecordingBackend.is_available = True
    monkeypatch.setitem(ocr._BACKENDS, RecordingBackend.name, RecordingBackend)  # noqa: SLF001
    monkeypatch.setattr(ocr, "_INSTANCES", {}, raising=False)
    yield RecordingBackend
    ocr.reset()


# --------------------------------------------------------------------------- #
# 结果模型
# --------------------------------------------------------------------------- #
def test_ocr_line_dict_is_json_serializable() -> None:
    line = OcrLine(text="你好", box=(1, 2, 30, 12), confidence=0.98765)
    payload = line.as_dict()
    assert payload == {"text": "你好", "box": [1, 2, 30, 12], "confidence": 0.9877}


def test_ocr_result_ok_and_empty_semantics() -> None:
    assert OcrResult(text="abc").ok is True
    assert OcrResult(text="abc").is_empty() is False
    # 有文本但带 error -> 不算成功
    assert OcrResult(text="abc", error="引擎挂了").ok is False
    # 引擎跑通但没文字 -> 空结果，不算错误
    empty = OcrResult(text="   ")
    assert empty.ok is False
    assert empty.is_empty() is True


def test_ocr_result_as_dict_round_trip() -> None:
    import json

    result = OcrResult(
        text="闪构",
        lines=[OcrLine(text="闪构", box=(0, 0, 10, 10), confidence=0.88)],
        backend="recording",
        elapsed=0.1234,
    )
    payload = json.loads(json.dumps(result.as_dict(), ensure_ascii=False))
    assert payload["text"] == "闪构"
    assert payload["ok"] is True
    assert payload["empty"] is False
    assert payload["lines"][0]["box"] == [0, 0, 10, 10]
    assert payload["backend"] == "recording"


# --------------------------------------------------------------------------- #
# 能力探测 / 门面
# --------------------------------------------------------------------------- #
def test_available_backends_never_raises() -> None:
    backends = ocr.available_backends()
    assert isinstance(backends, list)
    assert all(isinstance(name, str) for name in backends)
    assert ocr.is_available() == bool(backends)
    # 顺序必须遵循 rapidocr -> tesseract 的优先级
    ordered = [name for name in ocr.BACKEND_ORDER if name in backends]
    assert backends[: len(ordered)] == ordered


def test_backend_infos_shape() -> None:
    """设置界面按 ALL_BACKENDS 展示（含 VLM），而 auto 只在 BACKEND_ORDER 里挑。"""
    infos = ocr.backend_infos()
    assert [info["name"] for info in infos] == list(ocr.ALL_BACKENDS)
    assert "vlm" in [info["name"] for info in infos]
    for info in infos:
        assert isinstance(info["available"], bool)
        assert isinstance(info["languages"], list)


def test_vlm_is_not_in_auto_candidates() -> None:
    """VLM 会把截图发到远端，绝不能进 auto —— 必须是用户显式选择。"""
    assert "vlm" in ocr.ALL_BACKENDS
    assert "vlm" not in ocr.BACKEND_ORDER


def test_recognize_returns_error_when_no_backend_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """所有后端都不可用时：error 非空、ok=False，且不能抛异常。"""
    monkeypatch.setattr(ocr, "available_backends", lambda: [])
    monkeypatch.setattr(ocr, "_INSTANCES", {}, raising=False)
    image = QImage(20, 20, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))

    result = ocr.recognize(image)
    assert isinstance(result, OcrResult)
    assert result.ok is False
    assert result.error  # 非空的中文说明
    assert "rapidocr" in result.error.lower() or "tesseract" in result.error.lower()

    auto = ocr.get_backend("auto")
    assert auto is None


def test_recognize_empty_image_returns_error() -> None:
    result = ocr.recognize(QImage())
    assert result.ok is False
    assert "空" in result.error


def test_recognize_unknown_backend_returns_error(qt_app: Any) -> None:
    image = QImage(10, 10, QImage.Format.Format_RGB32)
    result = ocr.recognize(image, backend="no-such-backend")
    assert result.ok is False
    assert "未知" in result.error


def test_recognize_file_missing_returns_error() -> None:
    result = ocr.recognize_file("/tmp/snapforge-not-exists-12345.png")
    assert result.ok is False
    assert "不存在" in result.error


def test_get_backend_auto_prefers_rapidocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr, "_INSTANCES", {}, raising=False)
    backend = ocr.get_backend("auto")
    available = ocr.available_backends()
    if not available:
        assert backend is None
        return
    assert backend is not None
    assert backend.name == available[0]


# --------------------------------------------------------------------------- #
# 语言参数传递 + 预处理分支（假后端）
# --------------------------------------------------------------------------- #
def test_languages_are_passed_through(
    fake_backend: type[RecordingBackend], qt_app: Any
) -> None:
    image = QImage(120, 60, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))

    result = ocr.recognize(image, languages="eng+deu", backend=fake_backend.name)
    assert result.ok is True
    assert result.backend == fake_backend.name
    assert fake_backend.calls[-1]["languages"] == "eng+deu"

    ocr.recognize(image, languages="chi_sim", backend=fake_backend.name)
    assert fake_backend.calls[-1]["languages"] == "chi_sim"


def test_preprocess_branch_scales_image_up(
    fake_backend: type[RecordingBackend], qt_app: Any
) -> None:
    """preprocess=True 时必须把图放大（过采样），False 时保持原尺寸。"""
    image = QImage(200, 100, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.setPen(QColor("black"))
    painter.drawText(10, 60, "hello 闪构")
    painter.end()

    ocr.recognize(image, backend=fake_backend.name, preprocess=False)
    raw = fake_backend.calls[-1]
    assert raw["size"] == (200, 100)
    assert raw["processed_size"] == (200, 100)  # 关闭预处理 -> 尺寸不变
    assert raw["preprocess"] is False

    ocr.recognize(image, backend=fake_backend.name, preprocess=True)
    processed = fake_backend.calls[-1]
    assert processed["preprocess"] is True
    assert processed["size"] == (200, 100)  # 门面传给后端的是原图
    assert processed["processed_size"][0] > 200
    assert processed["processed_size"][1] > 100
    # 超采样倍率默认 1.8
    assert processed["processed_size"][0] == pytest.approx(int(200 * 1.8), abs=2)


def test_preprocess_image_handles_null_and_dark() -> None:
    # 空图必须原样返回，不能抛异常
    assert preprocess_image(QImage()).isNull()
    dark = QImage(80, 40, QImage.Format.Format_RGB32)
    dark.fill(QColor("#101014"))
    processed = preprocess_image(dark)
    assert not processed.isNull()
    assert processed.width() > dark.width()  # 深色底也要正常放大


def test_unavailable_named_backend_returns_error(
    fake_backend: type[RecordingBackend], qt_app: Any
) -> None:
    fake_backend.is_available = False
    ocr.reset()
    image = QImage(20, 20, QImage.Format.Format_RGB32)
    result = ocr.recognize(image, backend=fake_backend.name)
    assert result.ok is False
    assert result.error


# --------------------------------------------------------------------------- #
# 后端异常隔离
# --------------------------------------------------------------------------- #
def test_backend_exception_is_converted_to_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Boom(OcrBackend):
        name = "boom"
        display_name = "炸掉的后端"

        @classmethod
        def available(cls) -> bool:
            return True

        def recognize(self, image: QImage, *, languages: str, preprocess: bool) -> OcrResult:
            raise RuntimeError("模拟引擎崩溃")

    monkeypatch.setitem(ocr._BACKENDS, Boom.name, Boom)  # noqa: SLF001
    monkeypatch.setattr(ocr, "_INSTANCES", {}, raising=False)
    image = QImage(20, 20, QImage.Format.Format_RGB32)
    result = ocr.recognize(image, backend="boom")
    assert result.ok is False
    assert "模拟引擎崩溃" in result.error
    ocr.reset()


# --------------------------------------------------------------------------- #
# Tesseract 专属逻辑（本机可能没装，只测纯函数）
# --------------------------------------------------------------------------- #
def test_tesseract_available_never_raises() -> None:
    assert isinstance(TesseractBackend.available(), bool)
    assert isinstance(TesseractBackend.languages(), tuple)


def test_tesseract_returns_actionable_error_without_binary() -> None:
    backend = TesseractBackend(command="/nonexistent/tesseract-binary")
    image = QImage(50, 20, QImage.Format.Format_RGB32)
    result = backend.recognize(image, languages="chi_sim+eng", preprocess=False)
    assert result.ok is False
    assert result.error
    assert isinstance(result.error, str)


def test_language_package_hint() -> None:
    assert language_package_hint("chi_sim+eng") == (
        "sudo apt install tesseract-ocr-chi-sim tesseract-ocr-eng"
    )
    assert "tesseract-ocr-jpn" in language_package_hint("jpn")
    assert language_package_hint("") == "sudo apt install tesseract-ocr"


def test_tesseract_tsv_parsing() -> None:
    """TSV 里中文被逐字切分时要拼回去，不能出现「闪 构」。"""
    header = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
        "left\ttop\twidth\theight\tconf\ttext"
    )
    rows = [
        header,
        "5\t1\t1\t1\t1\t1\t10\t20\t20\t18\t96.5\t闪",
        "5\t1\t1\t1\t1\t2\t30\t20\t20\t18\t95.0\t构",
        "5\t1\t1\t1\t1\t3\t50\t20\t60\t18\t90.0\tSnapForge",
        "5\t1\t1\t1\t2\t1\t10\t50\t40\t18\t88.0\t测试",
        "5\t1\t1\t1\t2\t2\t60\t50\t40\t18\t80.0\t1234",
        "5\t1\t1\t1\t3\t1\t10\t80\t10\t10\t-1\t",  # 布局块，必须忽略
    ]
    lines = TesseractBackend._parse_tsv("\n".join(rows))  # noqa: SLF001
    assert [line.text for line in lines] == ["闪构 SnapForge", "测试 1234"]
    assert lines[0].box == (10, 20, 100, 18)  # 行包围盒 = 词包围盒并集
    assert lines[0].confidence == pytest.approx(0.9383, abs=1e-3)
    assert lines[1].confidence == pytest.approx(0.84, abs=1e-3)


def test_tesseract_tsv_parsing_handles_garbage() -> None:
    assert TesseractBackend._parse_tsv("") == []  # noqa: SLF001
    assert TesseractBackend._parse_tsv("not a tsv at all") == []  # noqa: SLF001


# --------------------------------------------------------------------------- #
# 真实识别（有可用后端时才跑；认不出来允许 skip）
# --------------------------------------------------------------------------- #
@pytest.mark.slow
def test_real_recognition_of_chinese_text(sample_image: QImage, qt_app: Any) -> None:
    backends = ocr.available_backends()
    if not backends:
        pytest.skip("本机没有任何可用 OCR 后端（rapidocr / tesseract 均缺失）")

    result = ocr.recognize(sample_image, languages="chi_sim+eng", backend=backends[0])
    print(f"\n[真实 OCR] 后端={result.backend} 耗时={result.elapsed:.2f}s 错误={result.error!r}")
    print(f"[真实 OCR] 识别文本={result.text!r}")
    print(f"[真实 OCR] 行数={len(result.lines)} 置信度="
          f"{[round(line.confidence, 2) for line in result.lines]}")

    assert result.error == ""
    if not result.text.strip():
        pytest.skip(f"后端 {result.backend} 未识别出任何文字（可能缺少中文字库）")

    compact = "".join(result.text.split())
    assert "闪构" in compact or "测试" in compact, f"识别结果不符合预期：{result.text!r}"
    assert "1234" in compact, f"识别结果里没有数字 1234：{result.text!r}"
    # 包围盒必须落在图片范围内
    for line in result.lines:
        if line.box is None:
            continue
        x, y, w, h = line.box
        assert 0 <= x <= sample_image.width()
        assert 0 <= y <= sample_image.height()
        assert w > 0 and h > 0


@pytest.mark.slow
def test_real_recognition_from_file(sample_image: QImage, tmp_path: Path, qt_app: Any) -> None:
    backends = ocr.available_backends()
    if not backends:
        pytest.skip("本机没有任何可用 OCR 后端")
    target = tmp_path / "闪构-测试.png"
    assert sample_image.save(str(target))
    result = ocr.recognize_file(target, backend=backends[0])
    print(f"\n[文件 OCR] {result.backend} -> {result.text!r} 错误={result.error!r}")
    assert result.error == ""
