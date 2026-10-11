"""Tesseract 后端：走系统 ``tesseract`` 命令行，用 TSV 输出取行级文本/置信度/包围盒.

为什么用子进程而不是 pytesseract：本项目坚持“零 Python 依赖”，只要能找到
``tesseract`` 二进制就能用；``subprocess`` 还顺便解决了语言包缺失时的
友好报错（stderr 里有明确原因）。

已知限制：本机（Ubuntu 24.04 + anaconda）默认**没有** tesseract 二进制，
且安装它需要 ``sudo apt``。因此
:meth:`TesseractBackend.available` 会返回 ``False``，实际识别由 RapidOCR 承担。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from PySide6.QtGui import QImage

from ..capture.imageutils import qimage_to_png_bytes
from ..log import get_logger
from .base import OcrBackend, OcrLine, OcrResult, error_result, empty_result, preprocess_image

log = get_logger(__name__)

__all__ = ["TesseractBackend", "language_package_hint"]

#: 默认二进制名（可用环境变量或 :meth:`TesseractBackend.configure` 覆盖）
DEFAULT_COMMAND = "tesseract"

#: 单次识别的超时（秒）——超大截图在低配机器上可能跑十几秒
_TIMEOUT = 120.0

#: 语言代码 -> Debian/Ubuntu 语言包名
_APT_PACKAGES: dict[str, str] = {
    "chi_sim": "tesseract-ocr-chi-sim",
    "chi_tra": "tesseract-ocr-chi-tra",
    "eng": "tesseract-ocr-eng",
    "jpn": "tesseract-ocr-jpn",
    "kor": "tesseract-ocr-kor",
    "rus": "tesseract-ocr-rus",
    "deu": "tesseract-ocr-deu",
    "fra": "tesseract-ocr-fra",
    "spa": "tesseract-ocr-spa",
    "ita": "tesseract-ocr-ita",
    "por": "tesseract-ocr-por",
    "ara": "tesseract-ocr-ara",
    "hin": "tesseract-ocr-hin",
}

#: 报错里出现这些字样就说明语言包没装
_MISSING_LANG_PATTERN = re.compile(
    r"(Failed loading language|Error opening data file|"
    r"Could not initialize tesseract|Tesseract couldn't load any languages|"
    r"please make sure the TESSDATA_PREFIX)",
    re.IGNORECASE,
)

_ENV_OVERRIDE = "SNAPFORGE_TESSERACT_CMD"


def language_package_hint(languages: str) -> str:
    """把 ``"chi_sim+eng"`` 翻译成可操作的 apt 安装提示。"""
    codes = [code.strip() for code in (languages or "").split("+") if code.strip()]
    packages = [_APT_PACKAGES.get(code, f"tesseract-ocr-{code}") for code in codes]
    packages = list(dict.fromkeys(packages))  # 去重且保持顺序
    if not packages:
        return "sudo apt install tesseract-ocr"
    return f"sudo apt install {' '.join(packages)}"


class TesseractBackend(OcrBackend):
    """基于 ``tesseract`` 命令行的 OCR 后端。"""

    name = "tesseract"
    display_name = "Tesseract OCR（系统命令行）"

    #: 进程内覆盖的命令路径（由 :meth:`configure` 写入，来源于 ``OcrConfig.tesseract_cmd``）
    _cmd_override: str | None = None
    #: ``--list-langs`` 结果缓存：None 表示还没探测过
    _langs_cache: tuple[str, ...] | None = None

    def __init__(self, command: str | None = None) -> None:
        self._command = (command or "").strip() or None
        # 统计信息，便于日志排查
        self.last_stderr: str = ""

    # ------------------------------------------------------------------ #
    # 能力探测
    # ------------------------------------------------------------------ #
    @classmethod
    def configure(cls, command: str | None) -> None:
        """设置 ``tesseract`` 可执行文件路径（来自 ``OcrConfig.tesseract_cmd``）。"""
        cls._cmd_override = (command or "").strip() or None

    @classmethod
    def command(cls) -> str:
        """当前解析到的二进制名/路径（不保证存在）。"""
        return cls._cmd_override or os.environ.get(_ENV_OVERRIDE, "").strip() or DEFAULT_COMMAND

    @classmethod
    def executable(cls) -> str | None:
        """返回可执行文件的绝对路径；找不到返回 ``None``。"""
        try:
            return shutil.which(cls.command())
        except Exception:  # noqa: BLE001 - which 在畸形 PATH 下也可能抛
            return None

    @classmethod
    def available(cls) -> bool:
        """``shutil.which`` + ``--list-langs`` 双重探测；绝不抛异常。"""
        try:
            exe = cls.executable()
            if not exe:
                return False
            return bool(cls.languages())
        except Exception as exc:  # noqa: BLE001
            log.warning("探测 tesseract 失败：%s", exc)
            return False

    @classmethod
    def languages(cls) -> tuple[str, ...]:
        """已安装的语言包列表（``tesseract --list-langs``）。"""
        exe = cls.executable()
        if not exe:
            return ()
        cache_key = exe
        if cls._langs_cache is not None and getattr(cls, "_langs_cache_exe", None) == cache_key:
            return cls._langs_cache
        try:
            proc = subprocess.run(
                [exe, "--list-langs"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("tesseract --list-langs 执行失败：%s", exc)
            return ()
        # 不同版本的 tesseract 把语言列表写到 stdout 或 stderr
        text = (proc.stdout or b"").decode("utf-8", "replace")
        if not text.strip():
            text = (proc.stderr or b"").decode("utf-8", "replace")
        langs: list[str] = []
        for raw in text.splitlines():
            line = raw.strip().lstrip("*").strip()
            if not line or line.lower().startswith("list of available"):
                continue
            if " " in line:  # 过滤提示语
                continue
            langs.append(line)
        result = tuple(langs)
        cls._langs_cache = result
        cls._langs_cache_exe = cache_key  # type: ignore[attr-defined]
        return result

    # ------------------------------------------------------------------ #
    # 识别
    # ------------------------------------------------------------------ #
    def _resolve(self) -> str:
        """解析实例级命令路径。"""
        if self._command:
            return shutil.which(self._command) or self._command
        return self.executable() or self.command()

    def recognize(self, image: QImage, *, languages: str, preprocess: bool) -> OcrResult:
        """调用 tesseract 识别，返回行级文本 + 置信度 + 包围盒。"""
        started = time.perf_counter()
        exe = self._resolve()
        if not shutil.which(exe) and not Path(exe).exists():
            backend = self.name
            return error_result(
                backend,
                "未找到 tesseract 命令：请安装 tesseract-ocr（本机不能使用 apt 时，"
                "可在设置中改用 RapidOCR 后端）。",
            )
        if image is None or image.isNull() or image.width() <= 0 or image.height() <= 0:
            return error_result(self.name, "图像为空，无法识别。")

        source = preprocess_image(image) if preprocess else image
        langs = (languages or "").strip() or "eng"

        tmp_path: str | None = None
        try:
            tmp_path = self._write_temp_png(source)
            proc = subprocess.run(
                [exe, tmp_path, "stdout", "-l", langs, "--psm", "6", "tsv"],
                capture_output=True,
                timeout=_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return error_result(
                self.name, f"Tesseract 识别超时（>{int(_TIMEOUT)} 秒），请缩小选区后重试。"
            )
        except OSError as exc:
            return error_result(self.name, f"无法启动 tesseract：{exc}")
        except Exception as exc:  # noqa: BLE001 - 兜底：绝不让异常穿透
            return error_result(self.name, f"Tesseract 调用失败：{exc}")
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        stderr = (proc.stderr or b"").decode("utf-8", "replace").strip()
        self.last_stderr = stderr
        stdout = (proc.stdout or b"").decode("utf-8", "replace")

        if proc.returncode != 0:
            return self._explain_failure(proc.returncode, stderr, langs, started)
        if _MISSING_LANG_PATTERN.search(stderr) or _MISSING_LANG_PATTERN.search(stdout):
            return self._explain_failure(proc.returncode, stderr or stdout, langs, started)

        try:
            lines = self._parse_tsv(stdout, scale=self._preprocess_scale(image, source))
        except Exception as exc:  # noqa: BLE001 - TSV 结构异常也不崩
            return error_result(self.name, f"解析 Tesseract 输出失败：{exc}")

        elapsed = time.perf_counter() - started
        if not lines:
            return empty_result(self.name, elapsed=elapsed)
        text = "\n".join(line.text for line in lines if line.text).strip()
        result = OcrResult(text=text, lines=lines, backend=self.name, elapsed=elapsed, error="")
        log.info("Tesseract 识别完成：%d 行，耗时 %.2fs", len(lines), elapsed)
        return result

    # ------------------------------------------------------------------ #
    # 内部工具
    # ------------------------------------------------------------------ #
    @staticmethod
    def _write_temp_png(image: QImage) -> str:
        """把 QImage 写成临时 PNG（tesseract 读文件比读 stdin 稳）。"""
        data = qimage_to_png_bytes(image)
        handle = tempfile.NamedTemporaryFile(suffix=".png", prefix="snapforge-ocr-", delete=False)
        try:
            handle.write(data)
            handle.flush()
        finally:
            handle.close()
        return handle.name

    @staticmethod
    def _preprocess_scale(original: QImage, processed: QImage) -> float:
        """预处理放大倍率，用于把包围盒映射回原图坐标。"""
        if original is None or processed is None or original.width() <= 0:
            return 1.0
        try:
            return float(processed.width()) / float(original.width())
        except ZeroDivisionError:  # pragma: no cover
            return 1.0

    def _explain_failure(
        self, returncode: int, stderr: str, languages: str, started: float
    ) -> OcrResult:
        """把 tesseract 的英文报错翻译成可操作的中文提示。"""
        elapsed = time.perf_counter() - started
        detail = " ".join(stderr.split())[:300]
        if _MISSING_LANG_PATTERN.search(stderr):
            return error_result(
                self.name,
                f"缺少语言包「{languages}」，请执行：{language_package_hint(languages)}"
                f"（若已安装仍报错，可设置环境变量 TESSDATA_PREFIX 指向 tessdata 目录）。",
                elapsed=elapsed,
            )
        return error_result(
            self.name,
            f"Tesseract 退出码 {returncode}：{detail or '未知错误'}",
            elapsed=elapsed,
        )

    @staticmethod
    def _parse_tsv(payload: str, *, scale: float = 1.0) -> list[OcrLine]:
        """解析 ``tesseract ... tsv`` 的输出。

        TSV 表头为::

            level page_num block_num par_num line_num word_num left top width height conf text

        同一 ``(block, par, line)`` 的多个 word 会合并成一行；中文被逐字切分时用空串
        连接（否则会出现“闪 构”这种被空格拆开的结果）。
        """
        if not payload.strip():
            return []
        rows = payload.splitlines()
        header_index = -1
        for index, raw in enumerate(rows):
            if raw.startswith("level") and "text" in raw:
                header_index = index
                break
        if header_index < 0:
            return []

        scale = scale if scale and scale > 0 else 1.0
        grouped: dict[tuple[int, int, int], list[tuple[str, int, int, int, int, float]]] = {}
        order: list[tuple[int, int, int]] = []

        for raw in rows[header_index + 1:]:
            if not raw.strip():
                continue
            fields = raw.split("\t")
            if len(fields) < 12:
                continue
            try:
                block = int(fields[2])
                par = int(fields[3])
                line_no = int(fields[4])
                left = int(fields[6])
                top = int(fields[7])
                width = int(fields[8])
                height = int(fields[9])
                conf = float(fields[10])
            except (ValueError, IndexError):
                continue
            text = fields[11].strip()
            if not text or conf < 0:  # conf == -1 是纯布局块（非文字）
                continue
            key = (block, par, line_no)
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append((text, left, top, width, height, conf))

        lines: list[OcrLine] = []
        for key in order:
            words = grouped[key]
            if not words:
                continue
            text = _smart_join([word[0] for word in words])
            left = min(word[1] for word in words)
            top = min(word[2] for word in words)
            right = max(word[1] + word[3] for word in words)
            bottom = max(word[2] + word[4] for word in words)
            scores = [word[5] for word in words if word[5] > 0]
            confidence = (sum(scores) / len(scores) / 100.0) if scores else 0.0
            box = (
                int(round(left / scale)),
                int(round(top / scale)),
                max(1, int(round((right - left) / scale))),
                max(1, int(round((bottom - top) / scale))),
            )
            lines.append(
                OcrLine(text=text, box=box, confidence=max(0.0, min(1.0, confidence)))
            )
        return lines


def _is_wide(char: str) -> bool:
    """是否为“宽字符”（CJK / 假名 / 谚文 / 全角符号）—— 这些字符之间不加空格。"""
    if not char:
        return False
    code = ord(char)
    return (
        0x2E80 <= code <= 0x9FFF
        or 0xAC00 <= code <= 0xD7AF
        or 0xF900 <= code <= 0xFAFF
        or 0xFF00 <= code <= 0xFF60
        or 0x3000 <= code <= 0x303F
    )


def _smart_join(tokens: list[str]) -> str:
    """按字符宽度智能拼接 Tesseract 切出的词，避免中文被空格拆散。"""
    out = ""
    for token in tokens:
        if not token:
            continue
        if not out:
            out = token
            continue
        out += token if (_is_wide(out[-1]) and _is_wide(token[0])) else " " + token
    return out
