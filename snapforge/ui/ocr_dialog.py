"""OCR 结果窗口与“取字”流程.

OCR 在后台线程执行，界面立刻出现并显示进度，识别完成后填充文本；
识别失败时给出**可操作**的中文排错建议（缺语言包 / 缺后端 / 网络问题）。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Qt, Signal
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtWidgets import (QStackedWidget, QTextBrowser, QCheckBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
                               QVBoxLayout, QWidget)

from ..core.clipboard import notify, set_clipboard_text
from ..core.config import Settings
from ..core.log import get_logger
from . import icons
from .theme import Theme, with_alpha
from .widgets.controls import ComboRow, HintLabel, SegmentedControl
from .widgets.frameless import FramelessWindow
from .widgets.toast import toast

log = get_logger(__name__)

__all__ = ["OcrWorker", "OcrResultWindow"]


class OcrWorker(QObject):
    """在后台线程里跑识别，避免大图阻塞界面。"""

    finished = Signal(object)  # OcrResult

    def __init__(self, image: QImage, settings: Settings) -> None:
        super().__init__()
        self.image = image
        self.settings = settings

    def run(self) -> None:
        try:
            from ..core import ocr as ocr_module
        except ImportError as exc:  # pragma: no cover - 模块缺失时给出明确提示
            from ..core.ocr.base import error_result

            self.finished.emit(error_result("none", f"OCR 模块不可用：{exc}"))
            return
        config = self.settings.ocr
        result = ocr_module.recognize(
            self.image,
            languages=config.languages,
            backend=config.backend,
            preprocess=config.preprocess,
        )
        self.finished.emit(result)


LANGUAGE_CHOICES: list[tuple[str, str]] = [
    ("chi_sim+eng", "简体中文 + 英文"),
    ("chi_sim", "简体中文"),
    ("eng", "英文"),
    ("chi_tra+eng", "繁体中文 + 英文"),
    ("jpn+eng", "日文 + 英文"),
    ("kor+eng", "韩文 + 英文"),
    ("rus+eng", "俄文 + 英文"),
    ("deu+eng", "德文 + 英文"),
    ("fra+eng", "法文 + 英文"),
]


class OcrResultWindow(FramelessWindow):
    """识别结果窗口：可编辑、可复制、可重新识别。"""

    edit_requested = Signal()
    closed = Signal()

    def __init__(self, image: QImage, settings: Settings, theme: Theme, *,
                 parent: QWidget | None = None) -> None:
        super().__init__(theme, "文字识别", icon_name="scan-text")
        self.image = image
        self.settings = settings
        self.setMinimumSize(560, 420)
        self.resize(720, 540)
        self.result = None
        self.autoclose_after_run = False
        self._thread: QThread | None = None
        self._worker: OcrWorker | None = None

        layout = self.install_body_layout(QVBoxLayout())
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.language_row = ComboRow("语言", theme, LANGUAGE_CHOICES)
        self.language_row.set_value(settings.ocr.languages)
        self.language_row.current_changed.connect(self._on_language_changed)
        top.addWidget(self.language_row, 1)
        self.preprocess_check = QCheckBox("图像增强")
        self.preprocess_check.setChecked(settings.ocr.preprocess)
        self.preprocess_check.setToolTip("灰度 + 对比度增强 + 放大，小字识别率更高")
        self.preprocess_check.setStyleSheet(f"color: {theme.text}; font-size: 12px;")
        self.preprocess_check.toggled.connect(self._on_preprocess_changed)
        top.addWidget(self.preprocess_check)
        layout.addLayout(top)

        # 预览 / 编辑 两页：
        #   * 预览页用 QTextBrowser.setMarkdown() 渲染 —— 大模型还原出来的标题、
        #     列表、表格、代码块只有渲染出来才看得出效果；
        #   * 编辑页保留 QPlainTextEdit，用户可以改文本、按行复制。
        # 复制动作一律复制**原始 Markdown**（不是渲染后的富文本），
        # 这样粘到支持 Markdown 的地方能得到结构，粘到记事本也能得到源码。
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("正在识别…")
        self.editor.setStyleSheet(f"""
            QPlainTextEdit {{
                background: {theme.elevated}; color: {theme.text};
                border: none; padding: 10px; font-size: 13px;
                selection-background-color: {with_alpha(theme.accent, 0.5)};
            }}
        """)

        self.preview = QTextBrowser()
        self.preview.setOpenExternalLinks(True)
        self.preview.setStyleSheet(f"""
            QTextBrowser {{
                background: {theme.elevated}; color: {theme.text};
                border: none; padding: 10px;
                selection-background-color: {with_alpha(theme.accent, 0.5)};
            }}
        """)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet(
            f"QStackedWidget {{ background: {theme.elevated};"
            f" border: 1px solid {theme.border}; border-radius: 8px; }}")
        self.stack.addWidget(self.preview)      # 0 = 预览
        self.stack.addWidget(self.editor)       # 1 = 编辑
        layout.addWidget(self.stack, 1)

        view_row = QHBoxLayout()
        view_row.setSpacing(6)
        self.view_toggle = SegmentedControl(
            theme, [("preview", "预览"), ("edit", "编辑")])
        self.view_toggle.set_value("preview")
        self.view_toggle.changed.connect(self._on_view_changed)
        view_row.addWidget(self.view_toggle)
        view_row.addStretch(1)
        self.markdown_hint = HintLabel("", theme)
        view_row.addWidget(self.markdown_hint)
        layout.addLayout(view_row)

        self.status = HintLabel("正在识别，请稍候…", theme)
        layout.addWidget(self.status)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.rerun_button = self._button("重新识别", "refresh", self.run)
        self.copy_button = self._button("复制文本", "copy", self.copy_text)
        self.paste_button = self._button("复制并关闭", "check", self.copy_and_close)
        self.edit_button = self._button("在编辑器中打开", "pen", self.edit_requested.emit)
        bottom.addWidget(self.rerun_button)
        bottom.addStretch(1)
        bottom.addWidget(self.edit_button)
        bottom.addWidget(self.copy_button)
        bottom.addWidget(self.paste_button)
        layout.addLayout(bottom)

    def _button(self, text: str, icon_name: str, slot) -> QPushButton:  # type: ignore[no-untyped-def]
        button = QPushButton(icons.icon(icon_name, self.theme.text, 16), text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setStyleSheet(f"""
            QPushButton {{ background: {self.theme.elevated}; border: 1px solid {self.theme.border};
                           border-radius: 7px; color: {self.theme.text}; padding: 6px 12px;
                           font-size: 12px; }}
            QPushButton:hover {{ background: {with_alpha(self.theme.accent, 0.24)};
                                 border-color: {self.theme.accent}; }}
        """)
        button.clicked.connect(lambda _=False: slot())
        return button

    # ------------------------------------------------------------------ #
    def _on_language_changed(self, value: str) -> None:
        self.settings.ocr.languages = value

    def _on_preprocess_changed(self, checked: bool) -> None:
        self.settings.ocr.preprocess = checked

    # ------------------------------------------------------------------ #
    def run(self) -> None:
        if self._thread is not None:
            return
        self.status.setText("正在识别，请稍候…")
        self.editor.setPlaceholderText("正在识别…")
        self.rerun_button.setEnabled(False)

        self._thread = QThread(self)
        self._worker = OcrWorker(self.image, self.settings)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.finished.connect(self._on_finished)
        self._thread.start()

    def _on_finished(self, result) -> None:  # type: ignore[no-untyped-def]
        self.result = result
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait(2000)
            self._thread = None
        self._worker = None
        self.rerun_button.setEnabled(True)

        if result.error:
            self.status.setText(f"识别失败：{result.error}")
            self.editor.setPlaceholderText("未能识别出文字")
            self.editor.setPlainText("")
            self.preview.setPlainText("")
            self.markdown_hint.setText("")
            return
        text = result.text.strip()
        self.editor.setPlainText(text)
        # 大模型返回的是 Markdown：渲染出来才看得出标题/表格/列表的效果
        self._apply_preview(text, markdown=result.markdown)
        backend_name = {"vlm": "多模态大模型", "rapidocr": "RapidOCR（内置模型）",
                        "tesseract": "Tesseract"}.get(
            result.backend, result.backend or "未知")
        self.status.setText(
            f"识别完成 · {backend_name}"
            + ("（Markdown）" if result.markdown else "")
            + f" · {len(result.lines)} 行 · {len(text)} 字符 · "
              f"耗时 {result.elapsed:.2f}s")
        note = getattr(result, "note", "")
        if note:
            # 降级提示单独一行，不与"识别完成"混在一起，避免用户误以为失败
            self.status.setText(f"{self.status.text()}　⚠ {note}")
        if self.settings.ocr.auto_copy and text:
            set_clipboard_text(text)
            toast("文字已复制到剪贴板", self.theme)
        if self.autoclose_after_run:
            self.close()

    # ------------------------------------------------------------------ #
    def _apply_preview(self, text: str, *, markdown: bool) -> None:
        """把结果填进预览页；不是 Markdown 就退化成等宽纯文本。"""
        if markdown:
            try:
                self.preview.setMarkdown(text)
            except Exception:  # noqa: BLE001 - 极老的 Qt 没有 setMarkdown
                self.preview.setPlainText(text)
            self.markdown_hint.setText("已按 Markdown 渲染")
        else:
            # 本地 OCR 的结果没有结构，用等宽字体显示更接近原版面
            self.preview.setPlainText(text)
            self.markdown_hint.setText("本地识别（无版面结构）")
        # 有结构才值得默认看预览；纯文本直接进编辑页更顺手
        self.view_toggle.set_value("preview" if markdown else "edit")
        self.stack.setCurrentIndex(0 if markdown else 1)

    def _on_view_changed(self, value: str) -> None:
        self.stack.setCurrentIndex(0 if value == "preview" else 1)

    # ------------------------------------------------------------------ #
    def copy_text(self) -> None:
        text = self.editor.toPlainText().strip()
        if not text:
            toast("没有可复制的文本", self.theme)
            return
        set_clipboard_text(text)
        toast("已复制文本", self.theme)

    def copy_and_close(self) -> None:
        self.copy_text()
        self.close()

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait(1000)
            self._thread = None
        self.closed.emit()
        super().closeEvent(event)
