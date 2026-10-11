"""设置对话框：左侧分类 + 右侧表单，支持“应用/确定/取消”与能力自检.

所有控件直接读写 ``Settings`` 的 dataclass；点“应用”后按分类发出 :attr:`applied`，
由控制器决定要重载热键、主题还是仅保存。
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout,
                               QInputDialog, QKeySequenceEdit, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QScrollArea,
                               QStackedWidget, QVBoxLayout, QWidget)

from ..core.config import DEFAULT_HOTKEYS, HOTKEY_ACTIONS, Settings
from ..core.log import get_logger
from ..core.ocr.vlm import list_models as vlm_list_models
from ..core.paths import autostart_path, config_path
from ..core.platform import Capabilities
from . import icons
from .theme import Theme, with_alpha
from .widgets.controls import (ButtonRow, ColorButton, ComboRow, HintLabel, NumberRow,
                               PanelSection, SegmentedControl, Separator, SliderRow, SwitchRow,
                               TextRow)

log = get_logger(__name__)

__all__ = ["SettingsDialog"]


class _ModelProbeWorker(QObject):
    """后台探测 VLM 服务商的可用模型（结果经队列连接回主线程）。

    网络请求放在工作线程：探测可能要等几秒，绝不能让设置界面卡住。
    """

    probed = Signal(list, str)          # (models, error)——error 非空表示失败

    def __init__(self, provider: str, base_url: str, api_key: str, timeout: int) -> None:
        super().__init__()
        self._args = (provider, base_url, api_key, timeout)

    def run(self) -> None:
        provider, base_url, api_key, timeout = self._args
        try:
            models = vlm_list_models(provider, base_url=base_url,
                                     api_key=api_key, timeout=timeout)
            self.probed.emit(models, "")
        except Exception as exc:  # noqa: BLE001 - 全部转成可读文案
            self.probed.emit([], str(exc))

CATEGORIES: list[tuple[str, str, str]] = [
    ("general", "通用", "settings"),
    ("capture", "截图", "region"),
    ("save", "保存与导出", "save"),
    ("editor", "编辑器", "pen"),
    ("pin", "贴图", "pin"),
    ("record", "录屏", "record"),
    ("ocr", "文字识别", "scan-text"),
    ("history", "历史记录", "history"),
    ("hotkeys", "快捷键", "keyboard"),
    ("advanced", "高级", "chip"),
]


class SettingsDialog(QDialog):
    """设置窗口。"""

    applied = Signal(str)  # 变更的分类名，"*" 表示全部

    def __init__(self, settings: Settings, theme: Theme, *,
                 capabilities: Capabilities | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.theme = theme
        self.capabilities = capabilities
        self._dirty: set[str] = set()
        self.setWindowTitle("SnapForge 设置")
        self.setWindowIcon(icons.app_icon())
        self.setMinimumSize(880, 620)
        self.resize(940, 680)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_sidebar())
        root.addWidget(self._build_pages(), 1)
        self._apply_style()

    # ------------------------------------------------------------------ #
    def _apply_style(self) -> None:
        theme = self.theme
        self.setStyleSheet(f"""
            QDialog {{ background: {theme.bg}; color: {theme.text}; }}
            QLabel {{ color: {theme.text}; }}
            QComboBox, QLineEdit, QSpinBox, QKeySequenceEdit {{
                background: {theme.elevated}; border: 1px solid {theme.border};
                border-radius: 7px; color: {theme.text}; padding: 5px 8px; font-size: 12px;
                min-height: 18px;
            }}
            QComboBox:hover, QLineEdit:hover, QSpinBox:hover {{ border-color: {theme.border_strong}; }}
            QComboBox:focus, QLineEdit:focus, QSpinBox:focus {{ border-color: {theme.accent}; }}
            QComboBox::drop-down {{ border: none; width: 18px; }}
            QComboBox QAbstractItemView {{
                background: {theme.overlay}; color: {theme.text};
                border: 1px solid {theme.border}; selection-background-color: {theme.accent};
            }}
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
            QScrollBar::handle:vertical {{ background: {with_alpha(theme.text, 0.22)};
                                           border-radius: 5px; min-height: 30px; }}
            QScrollBar::handle:vertical:hover {{ background: {with_alpha(theme.text, 0.34)}; }}
            QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
            QSlider::groove:horizontal {{ height: 4px; background: {theme.border}; border-radius: 2px; }}
            QSlider::sub-page:horizontal {{ background: {theme.accent}; border-radius: 2px; }}
            QSlider::handle:horizontal {{ background: #FFFFFF; width: 12px; height: 12px;
                                          margin: -5px 0; border-radius: 6px; }}
            QCheckBox {{ color: {theme.text}; font-size: 12px; spacing: 6px; }}
            QCheckBox::indicator {{ width: 15px; height: 15px; border-radius: 4px;
                                    border: 1px solid {theme.border_strong};
                                    background: {theme.elevated}; }}
            QCheckBox::indicator:checked {{ background: {theme.accent_solid};
                                            border-color: {theme.accent_solid}; }}
        """)

    def _build_sidebar(self) -> QWidget:
        holder = QWidget(self)
        holder.setFixedWidth(190)
        holder.setStyleSheet(f"background: {self.theme.surface};"
                             f"border-right: 1px solid {self.theme.border};")
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(10, 14, 10, 12)
        layout.setSpacing(2)

        self.category_list = QListWidget()
        self.category_list.setStyleSheet(f"""
            QListWidget {{ background: transparent; border: none; outline: none; }}
            QListWidget::item {{ color: {self.theme.text_muted}; padding: 8px 10px;
                                 border-radius: 7px; font-size: 13px; }}
            QListWidget::item:hover {{ background: {with_alpha(self.theme.text, 0.07)}; }}
            QListWidget::item:selected {{ background: {with_alpha(self.theme.accent, 0.24)};
                                          color: {self.theme.text}; }}
        """)
        for key, label, icon_name in CATEGORIES:
            item = QListWidgetItem(icons.icon(icon_name, self.theme.text_muted, 16), label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.category_list.addItem(item)
        self.category_list.currentRowChanged.connect(lambda row: self.stack.setCurrentIndex(max(0, row)))
        layout.addWidget(self.category_list, 1)

        self.capability_box = HintLabel("", self.theme)
        layout.addWidget(self.capability_box)
        return holder

    def _build_pages(self) -> QWidget:
        holder = QWidget(self)
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.stack = QStackedWidget()
        builders = {
            "general": self._page_general,
            "capture": self._page_capture,
            "save": self._page_save,
            "editor": self._page_editor,
            "pin": self._page_pin,
            "record": self._page_record,
            "ocr": self._page_ocr,
            "history": self._page_history,
            "hotkeys": self._page_hotkeys,
            "advanced": self._page_advanced,
        }
        for key, _label, _icon in CATEGORIES:
            page = QScrollArea()
            page.setWidgetResizable(True)
            page.setFrameShape(QScrollArea.Shape.NoFrame)
            page.setWidget(builders[key]())
            self.stack.addWidget(page)
        layout.addWidget(self.stack, 1)

        bar = QWidget()
        bar.setStyleSheet(f"background: {self.theme.surface};"
                          f"border-top: 1px solid {self.theme.border};")
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(14, 10, 14, 10)
        self.hint_label = HintLabel("", self.theme)
        bar_layout.addWidget(self.hint_label, 1)

        reset_button = self._button("恢复默认", "refresh", self._reset_defaults)
        cancel_button = self._button("取消", "close", self.reject)
        apply_button = self._button("应用", "check", self._apply)
        ok_button = self._button("确定", "check", self._apply_and_close, accent=True)
        for button in (reset_button, cancel_button, apply_button, ok_button):
            bar_layout.addWidget(button)
        layout.addWidget(bar)

        self.category_list.setCurrentRow(0)
        self._update_capability_box()
        return holder

    def _button(self, text: str, icon_name: str, slot, *, accent: bool = False) -> QPushButton:  # type: ignore[no-untyped-def]
        button = QPushButton(icons.icon(icon_name, "#FFFFFF" if accent else self.theme.text, 15), text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        # 白字压在实心强调色上必须用 accent_solid（白字 4.92:1）；
        # accent 只做文字/图标色，白字压它只有 2.70:1
        fill = (self.theme.accent_solid if accent else self.theme.surface)
        border = (self.theme.accent_solid if accent else self.theme.border)
        hover = (self.theme.accent_solid_hover if accent
                 else with_alpha(self.theme.accent, 0.24))
        button.setStyleSheet(f"""
            QPushButton {{ background: {fill};
                           border: 1px solid {border};
                           border-radius: 7px; color: {self.theme.text if not accent else "#FFFFFF"};
                           padding: 6px 14px; font-size: 12px; }}
            QPushButton:hover {{ background: {hover}; }}
        """)
        button.clicked.connect(lambda _=False: slot())
        return button

    def _page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        layout.addStretch(0)
        return page, layout

    def _section(self, layout: QVBoxLayout, title: str, *, expanded: bool = True) -> PanelSection:
        section = PanelSection(title, self.theme, expanded=expanded)
        layout.addWidget(section)
        return section

    def _track(self, widget: QWidget, section: str) -> QWidget:
        """把控件变更记入对应分类，便于“应用”时按需重载。"""
        for signal_name in ("toggled", "value_changed", "current_changed", "text_changed",
                            "changed", "color_changed"):
            signal = getattr(widget, signal_name, None)
            if signal is not None:
                try:
                    signal.connect(lambda *_: self._mark(section))
                except (TypeError, RuntimeError):
                    continue
        return widget

    def _mark(self, section: str) -> None:
        self._dirty.add(section)
        self.hint_label.setText(f"有未应用的更改：{', '.join(sorted(self._dirty))}")

    # ------------------------------------------------------------------ #
    # 各分类页面
    # ------------------------------------------------------------------ #
    def _page_general(self) -> QWidget:
        page, layout = self._page()
        general = self.settings.general

        appearance = self._section(layout, "外观")
        theme_row = ComboRow("主题", self.theme, [("dark", "深色"), ("light", "浅色"),
                                                  ("system", "跟随系统")])
        theme_row.set_value(general.theme)
        theme_row.current_changed.connect(lambda value: setattr(general, "theme", value))
        self._track(theme_row, "general")
        appearance.add(theme_row)

        accent_row = QWidget()
        accent_layout = QHBoxLayout(accent_row)
        accent_layout.setContentsMargins(0, 0, 0, 0)
        accent_layout.addWidget(QLabel("强调色"))
        accent = ColorButton(general.accent, self.theme, size=20)
        accent.color_changed.connect(lambda value: setattr(general, "accent", value))
        self._track(accent, "general")
        accent_layout.addWidget(accent)
        accent_layout.addStretch(1)
        appearance.add(accent_row)

        language_row = ComboRow("语言", self.theme, [("zh_CN", "简体中文"), ("en_US", "English")])
        language_row.set_value(general.language)
        language_row.current_changed.connect(lambda value: setattr(general, "language", value))
        appearance.add(language_row)
        appearance.add(HintLabel("英文界面仍在完善中，界面文案以简体中文为主。", self.theme))

        behaviour = self._section(layout, "行为")
        for label, attribute, description in (
            ("显示系统托盘图标", "show_tray_icon", "关闭后只能通过命令行或快捷键唤起"),
            ("显示桌面通知", "notifications", ""),
            ("通知时播放提示音", "notification_sound", ""),
            ("界面动画", "play_animations", ""),
            ("开机自动启动", "autostart", "写入 ~/.config/autostart/snapforge.desktop"),
            ("启动时不显示主窗口", "start_minimized", ""),
        ):
            row = SwitchRow(label, self.theme, checked=bool(getattr(general, attribute)),
                            description=description)
            row.toggled.connect(lambda value, a=attribute: (setattr(general, a, value),
                                                            self._mark("general")))
            behaviour.add(row)
        self._sync_autostart_button = ButtonRow(self.theme, [
            ("立即应用开机自启设置", "check", self._apply_autostart),
            ("打开配置目录", "folder", lambda: self._open(config_path().parent)),
        ])
        behaviour.add(self._sync_autostart_button)
        layout.addStretch(1)
        return page

    def _page_capture(self) -> QWidget:
        page, layout = self._page()
        capture = self.settings.capture

        basics = self._section(layout, "截图行为")
        for label, attribute in (
            ("抓取鼠标指针", "include_cursor"),
            ("自动识别窗口边界", "auto_detect_window"),
            ("选区时显示放大镜", "magnifier"),
            ("显示十字辅助线", "show_crosshair"),
            ("显示取色器 / 十六进制色值", "show_color_picker"),
            ("记住上次选区", "remember_last_region"),
            ("记住上次使用的标注工具", "remember_last_tool"),
            ("选区边缘吸附", "snap_to_edges"),
            ("先冻结屏幕再显示遮罩", "freeze_screen"),
            ("Esc 取消截图", "esc_cancels"),
            ("选区完成后显示工具条", "show_toolbar"),
        ):
            row = SwitchRow(label, self.theme, checked=bool(getattr(capture, attribute)))
            row.toggled.connect(lambda value, a=attribute: (setattr(capture, a, value),
                                                            self._mark("capture")))
            basics.add(row)

        detail = self._section(layout, "细节")
        zoom_row = SliderRow("放大镜倍数", self.theme, 2, 20, capture.magnifier_zoom, "×")
        zoom_row.value_changed.connect(lambda value: (setattr(capture, "magnifier_zoom", value),
                                                      self._mark("capture")))
        detail.add(zoom_row)
        dim_row = SliderRow("遮罩暗度", self.theme, 0, 220, capture.dim_outside, "")
        dim_row.value_changed.connect(lambda value: (setattr(capture, "dim_outside", value),
                                                     self._mark("capture")))
        detail.add(dim_row)
        delay_row = NumberRow("延时截图秒数", self.theme, 0, 60, capture.default_delay, "秒")
        delay_row.value_changed.connect(lambda value: (setattr(capture, "default_delay", value),
                                                       self._mark("capture")))
        detail.add(delay_row)
        action_row = ComboRow("截图后默认动作", self.theme, [
            ("editor", "打开编辑器"), ("copy", "复制到剪贴板"),
            ("save", "直接保存文件"), ("pin", "贴到屏幕"),
        ])
        action_row.set_value(capture.default_action)
        action_row.current_changed.connect(lambda value: (setattr(capture, "default_action", value),
                                                          self._mark("capture")))
        detail.add(action_row)

        scroll = self._section(layout, "长截图", expanded=False)
        scroll.add(HintLabel("框选内容区后滚动鼠标滚轮即可：画面停稳时自动抓帧拼接，"
                             "滚动快慢不影响结果。固定不动的导航栏会自动去掉，"
                             "只保留一次。", self.theme))
        layout.addStretch(1)
        return page

    def _page_save(self) -> QWidget:
        page, layout = self._page()
        save = self.settings.save

        location = self._section(layout, "保存位置")
        directory_row = TextRow("目录", self.theme, value=str(self.settings.resolve_save_dir()))
        directory_row.text_changed.connect(lambda value: (setattr(save, "directory", value),
                                                          self._mark("save")))
        location.add(directory_row)
        location.add(ButtonRow(self.theme, [
            ("选择目录…", "folder", lambda: self._choose_dir(directory_row)),
            ("打开目录", "external", lambda: self._open(self.settings.resolve_save_dir())),
        ]))
        template_row = TextRow("文件名模板", self.theme, value=save.filename_template)
        template_row.text_changed.connect(lambda value: (setattr(save, "filename_template", value),
                                                         self._mark("save")))
        location.add(template_row)
        location.add(HintLabel("可用变量：{date} {time} {datetime} {seq} {app} {type}，"
                               "例如 SnapForge_{date}_{time}", self.theme))

        format_section = self._section(layout, "格式")
        format_row = ComboRow("格式", self.theme, [("png", "PNG 无损"), ("jpg", "JPEG"),
                                                   ("webp", "WebP"), ("bmp", "BMP")])
        format_row.set_value(save.format)
        format_row.current_changed.connect(lambda value: (setattr(save, "format", value),
                                                          self._mark("save")))
        format_section.add(format_row)
        quality_row = SliderRow("JPEG 质量", self.theme, 40, 100, save.jpeg_quality, "%")
        quality_row.value_changed.connect(lambda value: (setattr(save, "jpeg_quality", value),
                                                         self._mark("save")))
        format_section.add(quality_row)

        after = self._section(layout, "保存后")
        for label, attribute in (
            ("按日期建立子目录", "subfolder_by_date"),
            ("复制文件路径到剪贴板", "copy_path_after_save"),
            ("自动打开文件管理器", "open_folder_after_save"),
            ("截图后立即保存（不弹编辑器）", "auto_save_after_capture"),
        ):
            row = SwitchRow(label, self.theme, checked=bool(getattr(save, attribute)))
            row.toggled.connect(lambda value, a=attribute: (setattr(save, a, value),
                                                            self._mark("save")))
            after.add(row)
        layout.addStretch(1)
        return page

    def _page_editor(self) -> QWidget:
        page, layout = self._page()
        editor = self.settings.editor

        basics = self._section(layout, "默认样式")
        tool_row = ComboRow("默认工具", self.theme, [
            ("rect", "矩形"), ("ellipse", "椭圆"), ("arrow", "箭头"), ("line", "直线"),
            ("pen", "画笔"), ("highlight", "荧光笔"), ("text", "文字"), ("number", "序号"),
            ("mosaic", "马赛克"), ("blur", "模糊"), ("redact", "色块遮挡"),
        ])
        tool_row.set_value(editor.default_tool)
        tool_row.current_changed.connect(lambda value: (setattr(editor, "default_tool", value),
                                                        self._mark("editor")))
        basics.add(tool_row)
        width_row = SliderRow("默认线宽", self.theme, 1, 30, editor.stroke_width, " px")
        width_row.value_changed.connect(lambda value: (setattr(editor, "stroke_width", value),
                                                       self._mark("editor")))
        basics.add(width_row)
        font_row = SliderRow("默认字号", self.theme, 8, 72, editor.font_size, " px")
        font_row.value_changed.connect(lambda value: (setattr(editor, "font_size", value),
                                                      self._mark("editor")))
        basics.add(font_row)
        arrow_row = ComboRow("箭头样式", self.theme, [("solid", "实心"), ("hollow", "空心"),
                                                     ("double", "双向")])
        arrow_row.set_value(editor.arrow_style)
        arrow_row.current_changed.connect(lambda value: (setattr(editor, "arrow_style", value),
                                                         self._mark("editor")))
        basics.add(arrow_row)
        number_row = ComboRow("序号样式", self.theme, [("circle", "圆形"), ("square", "方形"),
                                                      ("plain", "纯数字")])
        number_row.set_value(editor.number_style)
        number_row.current_changed.connect(lambda value: (setattr(editor, "number_style", value),
                                                          self._mark("editor")))
        basics.add(number_row)

        privacy = self._section(layout, "隐私处理")
        block_row = SliderRow("马赛克块大小", self.theme, 4, 40, editor.mosaic_block, " px")
        block_row.value_changed.connect(lambda value: (setattr(editor, "mosaic_block", value),
                                                       self._mark("editor")))
        privacy.add(block_row)
        blur_row = SliderRow("模糊半径", self.theme, 2, 40, editor.blur_radius, " px")
        blur_row.value_changed.connect(lambda value: (setattr(editor, "blur_radius", value),
                                                      self._mark("editor")))
        privacy.add(blur_row)

        view = self._section(layout, "视图")
        for label, attribute, description in (
            ("显示属性栏", "show_property_bar", ""),
            ("显示缩放控件", "show_zoom_bar", ""),
            ("编辑器内显示放大镜", "magnifier_in_editor", ""),
            ("透明区域显示棋盘格", "checkerboard", ""),
            ("智能选择（对象级选中/拖动）", "smart_select", ""),
            ("编辑后自动复制", "auto_copy_after_edit", ""),
            ("编辑后自动保存", "auto_save_after_edit", ""),
        ):
            row = SwitchRow(label, self.theme, checked=bool(getattr(editor, attribute)),
                            description=description)
            row.toggled.connect(lambda value, a=attribute: (setattr(editor, a, value),
                                                            self._mark("editor")))
            view.add(row)
        layout.addStretch(1)
        return page

    def _page_pin(self) -> QWidget:
        page, layout = self._page()
        pin = self.settings.pin

        basics = self._section(layout, "贴图行为")
        opacity_row = SliderRow("初始不透明度", self.theme, 10, 100, pin.opacity, "%")
        opacity_row.value_changed.connect(lambda value: (setattr(pin, "opacity", value),
                                                         self._mark("pin")))
        basics.add(opacity_row)
        scale_row = SliderRow("初始缩放", self.theme, 10, 400, pin.scale, "%")
        scale_row.value_changed.connect(lambda value: (setattr(pin, "scale", value),
                                                       self._mark("pin")))
        basics.add(scale_row)
        for label, attribute, description in (
            ("始终置顶", "always_on_top", "关闭后贴图会被普通窗口盖住"),
            ("新贴图默认鼠标穿透", "click_through", "穿透后不能拖动，可用托盘菜单或 Ctrl+Alt+X 恢复"),
            ("显示边框", "border", ""),
            ("显示阴影", "shadow", ""),
            ("多张贴图自动吸附对齐", "group_pins", "拖动到其它贴图或屏幕边缘附近时自动对齐"),
            ("关闭时自动存档到历史", "auto_save", ""),
            ("记住缩放与不透明度", "remember_transform", "下次启动时恢复上次的贴图"),
        ):
            row = SwitchRow(label, self.theme, checked=bool(getattr(pin, attribute)),
                            description=description)
            row.toggled.connect(lambda value, a=attribute: (setattr(pin, a, value),
                                                            self._mark("pin")))
            basics.add(row)
        layout.addStretch(1)
        return page

    def _page_record(self) -> QWidget:
        page, layout = self._page()
        record = self.settings.record
        caps = self.capabilities

        output = self._section(layout, "输出")
        directory_row = TextRow("目录", self.theme, value=str(self.settings.record_dir))
        directory_row.text_changed.connect(lambda value: (setattr(record, "directory", value),
                                                          self._mark("record")))
        output.add(directory_row)
        output.add(ButtonRow(self.theme, [
            ("选择目录…", "folder", lambda: self._choose_dir(directory_row, target="record")),
        ]))
        format_row = ComboRow("格式", self.theme, [("mp4", "MP4（通用）"), ("mkv", "MKV（容错）"),
                                                   ("webm", "WebM（VP9）"), ("gif", "GIF 动图")])
        format_row.set_value(record.format)
        format_row.current_changed.connect(lambda value: (setattr(record, "format", value),
                                                          self._mark("record")))
        output.add(format_row)

        video = self._section(layout, "画质")
        quality_row = ComboRow("画质档位", self.theme, [
            ("text", "高清文字（录文档/代码，crf 18 · 原始尺寸）"),
            ("balanced", "平衡（默认，crf 20 · 原始尺寸）"),
            ("compact", "小体积（crf 26 · 960px，适合聊天窗口）"),
            ("custom", "自定义（细项按下方设置生效）"),
        ])

        def _drop_to_custom() -> None:
            """手动改任一细项 → 档位自动落到「自定义」，否则会被档位覆盖回去。"""
            if record.quality_preset != "custom":
                record.quality_preset = "custom"
                quality_row.blockSignals(True)
                quality_row.set_value("custom")
                quality_row.blockSignals(False)

        quality_row.set_value(record.quality_preset)
        quality_row.current_changed.connect(lambda value: (setattr(record, "quality_preset", value),
                                                           self._mark("record")))
        video.add(quality_row)
        video.add(HintLabel("画质档位一键换参数，会覆盖下面的 CRF / 编码预设 / GIF 帧率与宽度；"
                            "选「自定义」（或手动改任一细项）后细项完全生效。", self.theme))
        fps_row = NumberRow("帧率", self.theme, 5, 120, record.fps, "fps")
        fps_row.value_changed.connect(lambda value: (setattr(record, "fps", value),
                                                     self._mark("record")))
        video.add(fps_row)
        crf_row = SliderRow("质量 CRF", self.theme, 0, 51, record.crf, "")
        crf_row.value_changed.connect(lambda value: (_drop_to_custom(),
                                                     setattr(record, "crf", value),
                                                     self._mark("record")))
        video.add(crf_row)
        video.add(HintLabel("CRF 越小画质越好、体积越大；屏幕文字建议 18~20。"
                            "手动修改会自动切到「自定义」档，不再被档位覆盖。", self.theme))
        preset_row = ComboRow("编码预设", self.theme, [
            ("ultrafast", "ultrafast（最省 CPU）"), ("veryfast", "veryfast（推荐）"),
            ("faster", "faster"), ("medium", "medium（体积更小）"), ("slow", "slow"),
        ])
        preset_row.set_value(record.preset)
        preset_row.current_changed.connect(lambda value: (_drop_to_custom(),
                                                          setattr(record, "preset", value),
                                                          self._mark("record")))
        video.add(preset_row)

        encoder_items = [("auto", "自动选择")]
        if caps is not None and caps.encoders:
            for name, label in (("libx264", "libx264 (CPU)"), ("libx265", "libx265 (CPU)"),
                                ("h264_vaapi", "VAAPI 硬件编码"), ("h264_nvenc", "NVIDIA NVENC")):
                if name in caps.encoders:
                    encoder_items.append((name, label))
        encoder_row = ComboRow("编码器", self.theme, encoder_items)
        encoder_row.set_value(record.encoder)
        encoder_row.current_changed.connect(lambda value: (setattr(record, "encoder", value),
                                                           self._mark("record")))
        video.add(encoder_row)

        audio = self._section(layout, "音频", expanded=False)
        audio_row = ComboRow("音源", self.theme, [
            ("none", "不录音"), ("system", "系统声音"), ("mic", "麦克风"), ("both", "系统 + 麦克风"),
        ])
        audio_row.set_value(record.audio_source)
        audio_row.current_changed.connect(lambda value: (setattr(record, "audio_source", value),
                                                         self._mark("record")))
        audio.add(audio_row)
        if caps is not None and not caps.audio_recording:
            audio.add(HintLabel("未检测到 PulseAudio/PipeWire，音频录制可能不可用。", self.theme))

        behaviour = self._section(layout, "录制体验")
        countdown_row = NumberRow("开始前倒计时", self.theme, 0, 10, record.countdown, "秒")
        countdown_row.value_changed.connect(lambda value: (setattr(record, "countdown", value),
                                                           self._mark("record")))
        behaviour.add(countdown_row)
        max_row = NumberRow("自动停止（0 为不限）", self.theme, 0, 7200, record.max_duration, "秒")
        max_row.value_changed.connect(lambda value: (setattr(record, "max_duration", value),
                                                     self._mark("record")))
        behaviour.add(max_row)
        for label, attribute in (
            ("录制鼠标指针", "capture_cursor"),
            ("显示选区边框", "region_border"),
            ("显示浮动控制条", "show_control_bar"),
            ("开始录制后最小化窗口", "minimize_on_start"),
            ("停止后复制到剪贴板（GIF 可直接粘贴）", "copy_after_stop"),
            ("停止后复制文件路径", "copy_path_after_stop"),
        ):
            row = SwitchRow(label, self.theme, checked=bool(getattr(record, attribute)))
            row.toggled.connect(lambda value, a=attribute: (setattr(record, a, value),
                                                            self._mark("record")))
            behaviour.add(row)
        behaviour.add(HintLabel("开启后停止录制即把产物放进剪贴板：GIF 会带上动图与首帧，"
                                "视频以文件形式，可直接粘贴到聊天窗口。", self.theme))

        gif = self._section(layout, "GIF 动图", expanded=False)
        gif.add(HintLabel("GIF 只有 256 色，天生不适合长文字 —— 文档/代码录屏请优先 MP4。"
                          "宽度 0 = 保持原始尺寸，缩小是文字发糊的第一原因。", self.theme))
        gif_fps = NumberRow("GIF 帧率", self.theme, 5, 30, record.gif_fps, "fps")
        gif_fps.value_changed.connect(lambda value: (_drop_to_custom(),
                                                     setattr(record, "gif_fps", value),
                                                     self._mark("record")))
        gif.add(gif_fps)
        gif_width = NumberRow("GIF 宽度（0 = 原始尺寸）", self.theme, 0, 1920, record.gif_width, "px")
        gif_width.value_changed.connect(lambda value: (_drop_to_custom(),
                                                       setattr(record, "gif_width", value),
                                                       self._mark("record")))
        gif.add(gif_width)
        layout.addStretch(1)
        return page

    def _page_ocr(self) -> QWidget:
        page, layout = self._page()
        ocr = self.settings.ocr
        caps = self.capabilities

        engine = self._section(layout, "识别引擎")
        items = [("auto", "自动（本地，离线）"), ("vlm", "多模态大模型（理解版面，输出 Markdown）")]
        if caps is not None:
            if caps.ocr_rapidocr:
                items.append(("rapidocr", "RapidOCR（本地离线，推荐）"))
            if caps.ocr_tesseract:
                items.append(("tesseract", "Tesseract（本地，需系统安装）"))
        engine_row = ComboRow("后端", self.theme, items)
        engine_row.set_value(ocr.backend)
        engine_row.current_changed.connect(lambda value: (setattr(ocr, "backend", value),
                                                          self._mark("ocr")))
        engine.add(engine_row)
        engine.add(HintLabel("「自动」只会在本地引擎里挑，不会把截图发到网上。"
                             "要用大模型请显式选「多模态大模型」，并在下方分组里填好配置。", self.theme))

        markdown_row = SwitchRow("输出 Markdown（还原标题/列表/表格/代码块）", self.theme,
                                 checked=bool(ocr.output_markdown),
                                 description="只有多模态大模型能真正理解版面；本地引擎会退回纯文本")
        markdown_row.toggled.connect(lambda value: (setattr(ocr, "output_markdown", value),
                                                    self._mark("ocr")))
        engine.add(markdown_row)

        language_items = [("chi_sim+eng", "简体中文 + 英文"), ("chi_sim", "简体中文"),
                          ("eng", "英文"), ("chi_tra+eng", "繁体中文 + 英文"),
                          ("jpn+eng", "日文 + 英文"), ("kor+eng", "韩文 + 英文")]
        if caps is not None and caps.ocr_languages:
            available = {lang.split("+")[0] for lang in dict(language_items)}
            extra = [lang for lang in caps.ocr_languages if lang not in available and lang != "osd"]
            for lang in extra[:8]:
                language_items.append((lang, f"Tesseract: {lang}"))
        language_row = ComboRow("语言", self.theme, language_items)
        language_row.set_value(ocr.languages)
        language_row.current_changed.connect(lambda value: (setattr(ocr, "languages", value),
                                                            self._mark("ocr")))
        engine.add(language_row)

        if caps is not None and not caps.ocr:
            engine.add(HintLabel(
                "未检测到本地 OCR 引擎。推荐在终端执行：\n"
                "    pip install rapidocr-onnxruntime\n"
                "或安装系统引擎：\n"
                "    sudo apt install tesseract-ocr tesseract-ocr-chi-sim", self.theme))

        # ---- 多模态大模型（VLM）----
        vlm = self._section(layout, "多模态大模型")
        vlm.add(HintLabel("⚠ 截图会发送到你配置的服务商。想完全不外发，用本地 Ollama"
                          "（ollama pull qwen2.5vl:7b），数据不出本机。", self.theme))
        provider_row = ComboRow("服务商", self.theme, [
            ("openai", "OpenAI 兼容（OpenAI / DeepSeek / 通义千问 / 智谱 / Moonshot / vLLM / LM Studio）"),
            ("anthropic", "Anthropic Claude"),
            ("ollama", "Ollama（本地模型）"),
            ("custom", "自定义（OpenAI 兼容协议）"),
        ])
        provider_row.set_value(ocr.vlm_provider)
        provider_row.current_changed.connect(lambda value: (setattr(ocr, "vlm_provider", value),
                                                            self._mark("ocr")))
        vlm.add(provider_row)
        base_row = TextRow("接口地址", self.theme, value=ocr.vlm_base_url,
                           placeholder="留空用该服务商的默认地址")
        base_row.text_changed.connect(lambda value: (setattr(ocr, "vlm_base_url", value),
                                                     self._mark("ocr")))
        vlm.add(base_row)
        model_row = TextRow("模型名", self.theme, value=ocr.vlm_model,
                            placeholder="如 gpt-4o / qwen-vl-max / qwen2.5vl:7b")
        model_row.text_changed.connect(lambda value: (setattr(ocr, "vlm_model", value),
                                                      self._mark("ocr")))
        vlm.add(model_row)
        self.model_row = model_row
        probe_row = ButtonRow(self.theme, [("探测可用模型", "refresh", self._probe_models)])
        self._probe_button = probe_row.buttons[0]
        self._probe_button.setToolTip("按当前服务商/接口地址/Key 请求模型列表，弹出选择框")
        vlm.add(probe_row)
        key_row = TextRow("API Key", self.theme, value=ocr.vlm_api_key, placeholder="")
        key_row.text_changed.connect(lambda value: (setattr(ocr, "vlm_api_key", value),
                                                    self._mark("ocr")))
        vlm.add(key_row)
        vlm.add(HintLabel("API Key 会明文保存在配置文件里；更安全的做法是设置环境变量"
                          " SNAPFORGE_VLM_API_KEY（优先于这里）。Ollama 不需要 Key。", self.theme))
        edge_row = SliderRow("发送前缩放到长边", self.theme, 640, 4096, ocr.vlm_max_edge, "px")
        edge_row.value_changed.connect(lambda value: (setattr(ocr, "vlm_max_edge", value),
                                                      self._mark("ocr")))
        vlm.add(edge_row)
        timeout_row = NumberRow("单次请求超时", self.theme, 10, 600, ocr.vlm_timeout, "秒")
        timeout_row.value_changed.connect(lambda value: (setattr(ocr, "vlm_timeout", value),
                                                         self._mark("ocr")))
        vlm.add(timeout_row)
        temp_row = SliderRow("采样温度", self.theme, 0, 10, int(ocr.vlm_temperature * 10), "/10")
        temp_row.value_changed.connect(lambda value: (setattr(ocr, "vlm_temperature", value / 10),
                                                      self._mark("ocr")))
        vlm.add(temp_row)
        fallback_row = SwitchRow("大模型失败时回退到本地识别", self.theme,
                                 checked=bool(ocr.vlm_fallback),
                                 description="网络不通/Key 失效时仍能出字，并在结果里说明")
        fallback_row.toggled.connect(lambda value: (setattr(ocr, "vlm_fallback", value),
                                                    self._mark("ocr")))
        vlm.add(fallback_row)
        prompt_row = TextRow("自定义提示词", self.theme, value=ocr.vlm_prompt,
                             placeholder="留空使用内置的「还原成 Markdown」提示词")
        prompt_row.text_changed.connect(lambda value: (setattr(ocr, "vlm_prompt", value),
                                                       self._mark("ocr")))
        vlm.add(prompt_row)

        behaviour = self._section(layout, "识别行为")
        for label, attribute, description in (
            ("识别后自动复制文本", "auto_copy", ""),
            ("显示结果窗口", "show_result_window", ""),
            ("图像预处理（灰度 + 增强 + 放大）", "preprocess", "对小字识别率提升明显"),
            ("保留版面换行", "detect_layout", ""),
        ):
            row = SwitchRow(label, self.theme, checked=bool(getattr(ocr, attribute)),
                            description=description)
            row.toggled.connect(lambda value, a=attribute: (setattr(ocr, a, value),
                                                            self._mark("ocr")))
            behaviour.add(row)
        cmd_row = TextRow("Tesseract 路径", self.theme, value=ocr.tesseract_cmd,
                          placeholder="tesseract")
        cmd_row.text_changed.connect(lambda value: (setattr(ocr, "tesseract_cmd", value),
                                                    self._mark("ocr")))
        behaviour.add(cmd_row)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ #
    # VLM 模型探测（模型名手填极易拼错，让用户从服务商实际列表里选）
    # ------------------------------------------------------------------ #
    def _probe_models(self) -> None:
        """按当前配置在后台线程探测可用模型，完成后弹出选择框。"""
        ocr = self.settings.ocr
        api_key = os.environ.get("SNAPFORGE_VLM_API_KEY", "").strip() or ocr.vlm_api_key
        self._probe_button.setEnabled(False)
        self._probe_button.setText("探测中…")

        self._probe_thread = QThread(self)
        self._probe_worker = _ModelProbeWorker(
            str(ocr.vlm_provider), str(ocr.vlm_base_url), api_key, 15)
        self._probe_worker.moveToThread(self._probe_thread)
        self._probe_thread.started.connect(self._probe_worker.run)
        self._probe_worker.probed.connect(self._on_models_probed)
        self._probe_worker.probed.connect(self._probe_thread.quit)
        self._probe_thread.start()

    def _on_models_probed(self, models: list, error: str) -> None:
        self._probe_button.setEnabled(True)
        self._probe_button.setText("探测可用模型")
        if error:
            QMessageBox.warning(self, "探测可用模型", error)
            return
        current = str(self.settings.ocr.vlm_model or "")
        index = models.index(current) if current in models else 0
        chosen, ok = QInputDialog.getItem(self, "选择模型",
                                          f"共 {len(models)} 个可用模型：",
                                          models, index, False)
        if not ok or not chosen:
            return
        # TextRow.set_value 会屏蔽信号，配置在这里显式写回
        self.model_row.set_value(chosen)
        self.settings.ocr.vlm_model = chosen
        self._mark("ocr")

    def _page_history(self) -> QWidget:
        page, layout = self._page()
        history = self.settings.history

        basics = self._section(layout, "历史记录")
        for label, attribute in (
            ("启用历史记录", "enabled"),
            ("保存原图文件", "save_files"),
            ("记录贴图", "record_pins"),
        ):
            row = SwitchRow(label, self.theme, checked=bool(getattr(history, attribute)))
            row.toggled.connect(lambda value, a=attribute: (setattr(history, a, value),
                                                            self._mark("history")))
            basics.add(row)
        max_row = NumberRow("最多保留条数", self.theme, 20, 100000, history.max_items, "条")
        max_row.value_changed.connect(lambda value: (setattr(history, "max_items", value),
                                                     self._mark("history")))
        basics.add(max_row)
        days_row = NumberRow("保留天数（0 为永久）", self.theme, 0, 3650, history.keep_days, "天")
        days_row.value_changed.connect(lambda value: (setattr(history, "keep_days", value),
                                                      self._mark("history")))
        basics.add(days_row)
        thumb_row = SliderRow("缩略图宽度", self.theme, 120, 640, history.thumbnail_width, "px")
        thumb_row.value_changed.connect(lambda value: (setattr(history, "thumbnail_width", value),
                                                       self._mark("history")))
        basics.add(thumb_row)

        maintenance = self._section(layout, "维护")
        maintenance.add(ButtonRow(self.theme, [
            ("立即清理旧记录", "trash", self._prune_history),
            ("打开历史目录", "folder", self._open_history_dir),
        ]))
        maintenance.add(HintLabel("清理规则：超过条数或天数的记录（收藏与贴图不会被删除）。",
                                  self.theme))
        layout.addStretch(1)
        return page

    def _page_hotkeys(self) -> QWidget:
        page, layout = self._page()
        info = self._section(layout, "全局快捷键")
        info.add(HintLabel("点击输入框后按下组合键即可录制。留空表示不注册该快捷键。"
                           "若与系统或其它程序冲突，会注册失败并记录到日志。", self.theme))
        self._hotkey_editors: dict[str, QKeySequenceEdit] = {}
        for name, label in HOTKEY_ACTIONS.items():
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            text = QLabel(label)
            text.setMinimumWidth(120)
            text.setStyleSheet(f"color: {self.theme.text_muted}; font-size: 12px;")
            editor = QKeySequenceEdit(QKeySequence(self.settings.hotkeys.get(name, "")))
            editor.setMaximumSequenceLength(1)
            editor.keySequenceChanged.connect(
                lambda sequence, n=name: self._on_hotkey_changed(n, sequence))
            editor.setStyleSheet(f"""
                QKeySequenceEdit {{ background: {self.theme.elevated};
                                    border: 1px solid {self.theme.border}; border-radius: 7px;
                                    color: {self.theme.text}; padding: 4px 8px; font-size: 12px; }}
                QKeySequenceEdit:focus {{ border-color: {self.theme.accent}; }}
            """)
            row_layout.addWidget(text)
            row_layout.addWidget(editor, 1)
            clear = QPushButton("清除")
            clear.setCursor(Qt.CursorShape.PointingHandCursor)
            clear.setStyleSheet(f"""
                QPushButton {{ background: transparent; border: 1px solid {self.theme.border};
                               border-radius: 6px; color: {self.theme.text_muted};
                               padding: 4px 8px; font-size: 11px; }}
                QPushButton:hover {{ color: {self.theme.danger}; border-color: {self.theme.danger}; }}
            """)
            clear.clicked.connect(lambda _=False, e=editor: e.clear())
            row_layout.addWidget(clear)
            info.add(row)
            self._hotkey_editors[name] = editor

        conflict = self._section(layout, "冲突检测")
        conflict.add(ButtonRow(self.theme, [
            ("恢复默认快捷键", "refresh", self._reset_hotkeys),
            ("重新注册", "check", lambda: self._mark("hotkeys")),
        ]))
        failed = getattr(self.parent(), "_failed_hotkeys", None)
        conflict.add(HintLabel(
            f"上次注册失败的快捷键：{', '.join(failed)}" if failed else "上次注册未检测到冲突。",
            self.theme))
        layout.addStretch(1)
        return page

    def _page_advanced(self) -> QWidget:
        page, layout = self._page()
        advanced = self.settings.advanced

        capture = self._section(layout, "抓屏后端")
        for label, attribute, description in (
            ("使用原生 X11 抓屏（推荐）", "native_x11_capture",
             "通过 ctypes 直接调用 libX11，比 Qt 快 3~5 倍；Wayland 下自动回退"),
            ("启用全局快捷键", "enable_global_hotkeys", "基于 XGrabKey，仅 X11 可用"),
            ("单实例运行", "single_instance", "再次启动时唤起已有实例"),
        ):
            row = SwitchRow(label, self.theme, checked=bool(getattr(advanced, attribute)),
                            description=description)
            row.toggled.connect(lambda value, a=attribute: (setattr(advanced, a, value),
                                                            self._mark("advanced")))
            capture.add(row)
        wayland_row = ComboRow("Wayland 回退策略", self.theme, [
            ("auto", "自动"), ("portal", "XDG Portal"), ("grim", "grim"), ("off", "禁用"),
        ])
        wayland_row.set_value(advanced.wayland_fallback)
        wayland_row.current_changed.connect(lambda value: (setattr(advanced, "wayland_fallback", value),
                                                           self._mark("advanced")))
        capture.add(wayland_row)

        diagnostics = self._section(layout, "诊断")
        level_row = ComboRow("日志级别", self.theme, [("DEBUG", "DEBUG（排查问题）"),
                                                    ("INFO", "INFO"), ("WARNING", "WARNING"),
                                                    ("ERROR", "ERROR")])
        level_row.set_value(advanced.log_level)
        level_row.current_changed.connect(lambda value: (setattr(advanced, "log_level", value),
                                                         self._mark("advanced")))
        diagnostics.add(level_row)
        cache_row = NumberRow("缓存上限", self.theme, 64, 8192, advanced.cache_limit_mb, "MB")
        cache_row.value_changed.connect(lambda value: (setattr(advanced, "cache_limit_mb", value),
                                                       self._mark("advanced")))
        diagnostics.add(cache_row)
        diagnostics.add(ButtonRow(self.theme, [
            ("打开配置目录", "folder", lambda: self._open(config_path().parent)),
            ("查看能力自检", "info", self._show_capabilities),
        ]))
        telemetry = SwitchRow("匿名使用统计", self.theme, checked=advanced.telemetry,
                              description="本工具完全离线，永远不会上传任何数据；此项仅保留开关位")
        telemetry.toggled.connect(lambda value: (setattr(advanced, "telemetry", value),
                                                 self._mark("advanced")))
        diagnostics.add(telemetry)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ #
    # 辅助动作
    # ------------------------------------------------------------------ #
    def _choose_dir(self, row: TextRow, *, target: str = "save") -> None:
        """选择目录。``target`` 决定写回哪个配置段（save / record），避免张冠李戴。"""
        path = QFileDialog.getExistingDirectory(self, "选择目录", row.value() or str(Path.home()))
        if not path:
            return
        row.set_value(path)
        if target == "record":
            self.settings.record.directory = path
            self._mark("record")
        else:
            self.settings.save.directory = path
            self._mark("save")

    def _open(self, path) -> None:  # type: ignore[no-untyped-def]
        from ..core.clipboard import open_path

        Path(path).mkdir(parents=True, exist_ok=True)
        open_path(path)

    def _on_hotkey_changed(self, name: str, sequence: QKeySequence) -> None:
        text = sequence.toString()
        self.settings.hotkeys[name] = text
        self._mark("hotkeys")

    def _reset_hotkeys(self) -> None:
        for name, sequence in DEFAULT_HOTKEYS.items():
            self.settings.hotkeys[name] = sequence
            editor = self._hotkey_editors.get(name)
            if editor is not None:
                editor.blockSignals(True)
                editor.setKeySequence(QKeySequence(sequence))
                editor.blockSignals(False)
        self._mark("hotkeys")
        self.hint_label.setText("快捷键已恢复默认值，点击“应用”生效。")

    def _apply_autostart(self) -> None:
        from .autostart import set_autostart

        ok = set_autostart(self.settings.general.autostart)
        self.hint_label.setText("开机自启已更新" if ok else "写入自启文件失败，请检查权限")

    def _open_history_dir(self) -> None:
        """打开真正的历史原图目录（不是保存目录）。"""
        from ..core.paths import data_dir

        self._open(data_dir() / "history")

    def _prune_history(self) -> None:
        from ..core.history import HistoryStore

        store = HistoryStore()
        removed = store.prune(max_items=self.settings.history.max_items,
                              keep_days=self.settings.history.keep_days)
        store.close()
        self.hint_label.setText(f"已清理 {removed} 条历史记录")

    def _show_capabilities(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        caps = self.capabilities
        if caps is None:
            return
        lines = [caps.summary(), "", "说明："]
        lines.extend(f"· {note}" for note in (caps.notes or ["无"]))
        QMessageBox.information(self, "能力自检", "\n".join(lines))

    def _update_capability_box(self) -> None:
        caps = self.capabilities
        if caps is None:
            self.capability_box.setText("")
            return
        missing = []
        if not caps.recording:
            missing.append("录屏(缺 ffmpeg)")
        if not caps.ocr:
            missing.append("OCR(未安装引擎)")
        if not caps.global_hotkeys:
            missing.append("全局热键")
        text = "环境：" + str(caps.session).upper()
        if missing:
            text += "\n不可用：" + "、".join(missing)
        self.capability_box.setText(text)

    def _reset_defaults(self) -> None:
        self.settings.load_dict({})
        for name, sequence in DEFAULT_HOTKEYS.items():
            self.settings.hotkeys[name] = sequence
        self._dirty = {"*"}
        self.hint_label.setText("已恢复默认设置，点击“应用”生效。")

    def _apply(self) -> None:
        changed = "*" if "*" in self._dirty else ",".join(sorted(self._dirty)) or "*"
        self.settings.save_to_disk()
        self._dirty.clear()
        self.hint_label.setText("设置已应用")
        self.applied.emit(changed)

    def _apply_and_close(self) -> None:
        self._apply()
        self.accept()

    def reject(self) -> None:  # type: ignore[override]
        """取消：把内存里的配置回滚成磁盘上的内容，避免“取消了却已生效”。"""
        if self._dirty:
            self.settings.load()
            self.hint_label.setText("已放弃未应用的更改")
        super().reject()
