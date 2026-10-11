"""编辑器右侧面板：美化、水印、导出、信息."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QFileDialog, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from ...core.config import FrameConfig, Settings, WatermarkConfig
from ...core.decorate import estimate_output_size
from ...core.exporter import FORMATS
from .. import icons
from ..theme import Theme, with_alpha
from ..widgets.controls import (ButtonRow, ColorButton, ComboRow, HintLabel, NumberRow,
                                PanelSection, SegmentedControl, Separator, SliderRow, SwitchRow,
                                TextRow)

__all__ = ["BeautifyPanel", "WatermarkPanel", "ExportPanel", "InfoPanel"]

PRESET_GRADIENTS: list[tuple[str, str, str]] = [
    ("海蓝", "#3A7BD5", "#00D2FF"),
    ("暮橙", "#FF8008", "#FFC837"),
    ("薄荷", "#11998E", "#38EF7D"),
    ("紫罗兰", "#8E2DE2", "#4A00E0"),
    ("樱花", "#FF9A9E", "#FAD0C4"),
    ("石墨", "#232526", "#414345"),
]


class BeautifyPanel(QWidget):
    """美化：圆角 / 内边距 / 阴影 / 背景。"""

    changed = Signal()

    def __init__(self, theme: Theme, frame: FrameConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.frame = frame
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 12)
        layout.setSpacing(10)

        section = PanelSection("美化外框", theme)
        layout.addWidget(section)

        self.enable = SwitchRow("启用美化", theme, checked=frame.enabled,
                                description="为截图添加背景、圆角与阴影，适合直接分享")
        self.enable.toggled.connect(self._on_enable)
        section.add(self.enable)

        self.background = SegmentedControl(theme, [
            ("gradient", "渐变"), ("solid", "纯色"), ("blur", "毛玻璃"), ("transparent", "透明"),
        ])
        self.background.set_value(frame.background)
        self.background.changed.connect(self._on_background)
        section.add(self.background)

        self.gradient_row = QWidget()
        gradient_layout = QHBoxLayout(self.gradient_row)
        gradient_layout.setContentsMargins(0, 0, 0, 0)
        gradient_layout.setSpacing(6)
        self.gradient_from = ColorButton(frame.gradient_from, theme, size=20)
        self.gradient_to = ColorButton(frame.gradient_to, theme, size=20)
        gradient_layout.addWidget(QLabel("渐变"))
        gradient_layout.addWidget(self.gradient_from)
        gradient_layout.addWidget(self.gradient_to)
        gradient_layout.addStretch(1)
        for name, start, end in PRESET_GRADIENTS:
            chip = QPushButton(name)
            chip.setFixedHeight(22)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setStyleSheet(f"""
                QPushButton {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1,
                                stop:0 {start}, stop:1 {end});
                               border: none; border-radius: 5px; color: #FFFFFF;
                               font-size: 10px; padding: 2px 6px; }}
                QPushButton:hover {{ border: 1px solid #FFFFFF; }}
            """)
            chip.clicked.connect(lambda _=False, a=start, b=end: self._apply_gradient(a, b))
            gradient_layout.addWidget(chip)
        section.add(self.gradient_row)

        self.solid_color = ColorButton(frame.background_color, theme, size=20)
        solid_row = QWidget()
        solid_layout = QHBoxLayout(solid_row)
        solid_layout.setContentsMargins(0, 0, 0, 0)
        solid_layout.addWidget(QLabel("背景色"))
        solid_layout.addWidget(self.solid_color)
        solid_layout.addStretch(1)
        section.add(solid_row)

        self.padding = SliderRow("内边距", theme, 0, 200, frame.padding, " px")
        self.radius = SliderRow("圆角", theme, 0, 60, frame.radius, " px")
        self.shadow = SliderRow("阴影", theme, 0, 80, frame.shadow, " px")
        self.shadow_opacity = SliderRow("阴影浓度", theme, 0, 100, frame.shadow_opacity, "%")
        for row in (self.padding, self.radius, self.shadow, self.shadow_opacity):
            row.value_changed.connect(self._collect)
            section.add(row)

        border_section = PanelSection("边框", theme, expanded=False)
        layout.addWidget(border_section)
        self.border_width = SliderRow("宽度", theme, 0, 20, frame.border_width, " px")
        self.border_opacity = SliderRow("不透明度", theme, 0, 100, frame.border_opacity, "%")
        self.border_color = ColorButton(frame.border_color, theme, size=20)
        border_row = QWidget()
        border_layout = QHBoxLayout(border_row)
        border_layout.setContentsMargins(0, 0, 0, 0)
        border_layout.addWidget(QLabel("颜色"))
        border_layout.addWidget(self.border_color)
        border_layout.addStretch(1)
        for widget in (self.border_width, self.border_opacity, border_row):
            border_section.add(widget)
        self.border_width.value_changed.connect(self._collect)
        self.border_opacity.value_changed.connect(self._collect)
        self.border_color.color_changed.connect(lambda _: self._collect())

        self.size_label = HintLabel("", theme)
        layout.addWidget(self.size_label)
        layout.addStretch(1)
        self._on_background(frame.background)

    # ------------------------------------------------------------------ #
    def _apply_gradient(self, start: str, end: str) -> None:
        self.gradient_from.set_color(start, emit=False)
        self.gradient_to.set_color(end, emit=False)
        self.background.set_value("gradient")
        self._on_background("gradient")
        self._collect()

    def _on_enable(self, checked: bool) -> None:
        self._collect()

    def _on_background(self, value: str) -> None:
        self.gradient_row.setVisible(value == "gradient")
        self.solid_color.parentWidget().setVisible(value in ("solid", "wallpaper"))
        self._collect()

    def _collect(self) -> None:
        frame = self.frame
        frame.enabled = self.enable.isChecked()
        frame.background = self.background.value()
        frame.gradient_from = self.gradient_from.color()
        frame.gradient_to = self.gradient_to.color()
        frame.background_color = self.solid_color.color()
        frame.padding = self.padding.value()
        frame.radius = self.radius.value()
        frame.shadow = self.shadow.value()
        frame.shadow_opacity = self.shadow_opacity.value()
        frame.border_width = self.border_width.value()
        frame.border_opacity = self.border_opacity.value()
        frame.border_color = self.border_color.color()
        self.changed.emit()

    def update_size_hint(self, image) -> None:  # type: ignore[no-untyped-def]
        width, height = estimate_output_size(image, self.frame)
        self.size_label.setText(f"导出尺寸 {width} × {height} px")

    def set_from(self, frame: FrameConfig) -> None:
        self.frame = frame
        self.enable.setChecked(frame.enabled)
        self.background.set_value(frame.background)
        self.padding.set_value(frame.padding)
        self.radius.set_value(frame.radius)
        self.shadow.set_value(frame.shadow)
        self.shadow_opacity.set_value(frame.shadow_opacity)
        self.border_width.set_value(frame.border_width)
        self.border_opacity.set_value(frame.border_opacity)
        self._on_background(frame.background)


class WatermarkPanel(QWidget):
    """水印：文字 / 图片、位置、透明度、平铺。"""

    changed = Signal()

    def __init__(self, theme: Theme, watermark: WatermarkConfig,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.watermark = watermark
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 12)
        layout.setSpacing(10)

        section = PanelSection("水印", theme)
        layout.addWidget(section)
        self.enable = SwitchRow("启用水印", theme, checked=watermark.enabled)
        self.enable.toggled.connect(self._collect)
        section.add(self.enable)

        self.text = TextRow("文字", theme, value=watermark.text, placeholder="例如：© 你的名字")
        self.text.text_changed.connect(self._collect)
        section.add(self.text)

        self.position = ComboRow("位置", theme, [
            ("top-left", "左上"), ("top-center", "上中"), ("top-right", "右上"),
            ("center-left", "左中"), ("center", "居中"), ("center-right", "右中"),
            ("bottom-left", "左下"), ("bottom-center", "下中"), ("bottom-right", "右下"),
        ])
        self.position.set_value(watermark.position)
        self.position.current_changed.connect(lambda _: self._collect())
        section.add(self.position)

        self.opacity = SliderRow("不透明度", theme, 5, 100, watermark.opacity, "%")
        self.font_size = SliderRow("字号", theme, 8, 72, watermark.font_size, " px")
        self.margin = SliderRow("边距", theme, 0, 80, watermark.margin, " px")
        for row in (self.opacity, self.font_size, self.margin):
            row.value_changed.connect(self._collect)
            section.add(row)

        self.color = ColorButton(watermark.color, theme, size=20)
        color_row = QWidget()
        color_layout = QHBoxLayout(color_row)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.addWidget(QLabel("颜色"))
        color_layout.addWidget(self.color)
        color_layout.addStretch(1)
        self.color.color_changed.connect(lambda _: self._collect())
        section.add(color_row)

        self.tile = SwitchRow("平铺水印", theme, checked=watermark.tile,
                              description="密铺整张图，适合防搬运")
        self.tile.toggled.connect(self._collect)
        section.add(self.tile)

        image_section = PanelSection("图片水印", theme, expanded=False)
        layout.addWidget(image_section)
        self.image_path = TextRow("路径", theme, value=watermark.image_path, placeholder="留空则用文字水印")
        image_section.add(self.image_path)
        image_section.add(ButtonRow(theme, [
            ("选择图片…", "image", self._choose_image),
            ("清除", "trash", self._clear_image),
        ]))
        self.image_path.text_changed.connect(self._collect)
        layout.addStretch(1)

    def _choose_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择水印图片", str(Path.home()),
                                              "图片 (*.png *.jpg *.jpeg *.webp *.svg)")
        if path:
            self.image_path.set_value(path)
            self.enable.setChecked(True)
            self._collect()

    def _clear_image(self) -> None:
        self.image_path.set_value("")
        self._collect()

    def _collect(self) -> None:
        watermark = self.watermark
        watermark.enabled = self.enable.isChecked()
        watermark.text = self.text.value()
        watermark.position = self.position.value()
        watermark.opacity = self.opacity.value()
        watermark.font_size = self.font_size.value()
        watermark.margin = self.margin.value()
        watermark.color = self.color.color()
        watermark.tile = self.tile.isChecked()
        watermark.image_path = self.image_path.value()
        self.changed.emit()

    def set_from(self, watermark: WatermarkConfig) -> None:
        self.watermark = watermark
        self.enable.setChecked(watermark.enabled)
        self.text.set_value(watermark.text)
        self.position.set_value(watermark.position)
        self.opacity.set_value(watermark.opacity)
        self.font_size.set_value(watermark.font_size)
        self.margin.set_value(watermark.margin)
        self.tile.setChecked(watermark.tile)
        self.image_path.set_value(watermark.image_path)


class ExportPanel(QWidget):
    """导出：格式、质量、目录、文件名、后续动作。"""

    changed = Signal()
    save_requested = Signal()
    save_as_requested = Signal()

    def __init__(self, theme: Theme, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.settings = settings
        save = settings.save
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 12)
        layout.setSpacing(10)

        section = PanelSection("导出设置", theme)
        layout.addWidget(section)

        self.format = ComboRow("格式", theme, [(key, text) for key, (text, _) in FORMATS.items()])
        self.format.set_value(save.format)
        self.format.current_changed.connect(self._on_format)
        section.add(self.format)

        self.quality = SliderRow("质量", theme, 40, 100, save.jpeg_quality, "%")
        self.quality.value_changed.connect(self._collect)
        section.add(self.quality)

        self.directory = TextRow("目录", theme, value=str(settings.resolve_save_dir()))
        self.directory.text_changed.connect(self._collect)
        section.add(self.directory)
        section.add(ButtonRow(theme, [
            ("选择目录…", "folder", self._choose_dir),
            ("打开目录", "external", self._open_dir),
        ]))

        self.template = TextRow("文件名", theme, value=save.filename_template,
                                placeholder="SnapForge_{date}_{time}")
        self.template.text_changed.connect(self._collect)
        section.add(self.template)
        section.add(HintLabel("可用变量：{date} {time} {datetime} {seq} {app} {type}", theme))

        self.copy_path = SwitchRow("保存后复制文件路径", theme, checked=save.copy_path_after_save)
        self.open_folder = SwitchRow("保存后打开所在目录", theme, checked=save.open_folder_after_save)
        self.close_after = SwitchRow("保存后关闭编辑器", theme, checked=False)
        for row in (self.copy_path, self.open_folder, self.close_after):
            row.toggled.connect(lambda _: self.changed.emit())
            section.add(row)

        actions = PanelSection("导出", theme)
        layout.addWidget(actions)
        actions.add(ButtonRow(theme, [
            ("保存 (Ctrl+S)", "save", self.save_requested.emit),
            ("另存为…", "copy", self.save_as_requested.emit),
        ]))
        layout.addStretch(1)
        self._on_format(save.format)

    # ------------------------------------------------------------------ #
    def _on_format(self, value: str) -> None:
        lossy = FORMATS.get(value, ("", False))[1]
        self.quality.setVisible(lossy)
        self._collect()

    def _choose_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择保存目录", self.directory.value())
        if path:
            self.directory.set_value(path)

    def _open_dir(self) -> None:
        from ...core.clipboard import open_path

        open_path(self.directory.value())

    def _collect(self) -> None:
        save = self.settings.save
        save.format = self.format.value()
        save.jpeg_quality = self.quality.value()
        save.webp_quality = self.quality.value()
        save.directory = self.directory.value()
        save.filename_template = self.template.value() or "SnapForge_{date}_{time}"
        save.copy_path_after_save = self.copy_path.isChecked()
        save.open_folder_after_save = self.open_folder.isChecked()
        self.changed.emit()

    # ------------------------------------------------------------------ #
    def options(self):  # type: ignore[no-untyped-def]
        from ...core.exporter import ExportOptions

        return ExportOptions(
            format=self.format.value(),
            quality=self.quality.value(),
            directory=Path(self.directory.value()) if self.directory.value() else None,
            copy_to_clipboard=self.copy_path.isChecked(),
            open_folder=self.open_folder.isChecked(),
            close_after=self.close_after.isChecked(),
        )


class InfoPanel(QWidget):
    """信息：尺寸、文件、来源、OCR 文本。"""

    changed = Signal()
    ocr_requested = Signal()
    pin_requested = Signal()

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 12)
        layout.setSpacing(10)

        section = PanelSection("图像信息", theme)
        layout.addWidget(section)
        self.info_label = QLabel("—")
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet(f"color: {theme.text_muted}; font-size: 12px;")
        section.add(self.info_label)

        tools = PanelSection("快捷操作", theme)
        layout.addWidget(tools)
        tools.add(ButtonRow(theme, [
            ("提取文字 (OCR)", "scan-text", self.ocr_requested.emit),
        ]))
        tools.add(ButtonRow(theme, [
            ("贴到屏幕", "pin", self.pin_requested.emit),
        ]))
        self.ocr_text = QLabel("")
        self.ocr_text.setWordWrap(True)
        self.ocr_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.ocr_text.setStyleSheet(
            f"color: {theme.text}; font-size: 12px; background: {with_alpha(theme.elevated, 0.8)};"
            f"border: 1px solid {theme.border}; border-radius: 6px; padding: 6px;")
        self.ocr_text.setVisible(False)
        tools.add(self.ocr_text)
        layout.addStretch(1)

    def set_image_info(self, image, *, source: str = "", path: str = "") -> None:  # type: ignore[no-untyped-def]
        lines = [f"尺寸：{image.width()} × {image.height()} px"]
        lines.append(f"比例：{image.width() / max(1, image.height()):.2f} : 1")
        lines.append(f"格式：{'带透明通道' if image.hasAlphaChannel() else '不透明'}")
        if source:
            lines.append(f"来源：{source}")
        if path:
            lines.append(f"文件：{path}")
        self.info_label.setText("\n".join(lines))

    def set_ocr_text(self, text: str) -> None:
        self.ocr_text.setVisible(bool(text))
        self.ocr_text.setText(text)
