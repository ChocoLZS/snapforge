"""主编辑器窗口：工具条 + 属性条 + 画布 + 侧栏 + 导出动作.

设计原则：
* 遮罩层里的“就地快标”负责 80% 的场景，编辑器负责精修与导出；
* 两者共用 :class:`~snapforge.core.annotate.ShapeRenderer`，所见即所得；
* 所有导出都经过 :meth:`EditorWindow.render_result`，保证“导出结果 = 画布所见 + 水印 + 美化”。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, QSize, Qt, Signal, QTimer
from PySide6.QtGui import QAction, QGuiApplication, QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton,
                               QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout,
                               QWidget)

from ...core.annotate import Style
from ...core.config import DEFAULT_PALETTE
from ...core.capture import Capture
from ...core.clipboard import notify, set_clipboard_image, set_clipboard_text
from ...core.config import Settings
from ...core.decorate import apply_frame, apply_watermark, frame_content_offset
from ...core.exporter import ExportOptions, export_image, format_filter, save_image
from ...core.log import get_logger
from .. import icons
from ..overlay.toolbar import ANNOTATION_TOOLS, MASK_TOOLS, ToolButton
from ..theme import Theme, with_alpha
from ..widgets.controls import ColorButton, IconButton, SliderRow
from ..widgets.frameless import FramelessWindow
from ..widgets.toast import toast
from .canvas import AnnotationCanvas
from .panels import BeautifyPanel, ExportPanel, InfoPanel, WatermarkPanel

log = get_logger(__name__)

__all__ = ["EditorWindow"]

EXTRA_TOOLS: list[tuple[str, str, str]] = [
    ("crop", "crop", "裁剪 (C)"),
]


class EditorWindow(FramelessWindow):
    """截图编辑器。"""

    saved = Signal(str)             # 保存后的文件路径
    pin_requested = Signal(QImage)  # 请求把结果贴到屏幕
    ocr_requested = Signal(QImage)  # 请求 OCR 识别结果图
    closed = Signal()

    def __init__(self, source: Capture | QImage, settings: Settings, theme: Theme, *,
                 history=None, source_label: str = "", parent: QWidget | None = None) -> None:
        super().__init__(theme, "SnapForge 编辑器", icon_name="pen")
        self.settings = settings
        self.history = history
        self.capture: Capture | None = source if isinstance(source, Capture) else None
        image = source.image if isinstance(source, Capture) else source
        self.source_label = source_label or (self.capture.kind if self.capture else "")
        self._result_cache: QImage | None = None
        #: 美化/水印的**实时预览**刷新防抖：滑杆拖动会高频触发 changed，
        #: 每次都全量重渲美化外框（阴影最多几十次圆角矩形叠加）会卡顿，
        #: 90ms 单发定时器把一串改动合并成一次重渲。
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(90)
        self._preview_timer.timeout.connect(self._refresh_decor_preview)

        self.setMinimumSize(760, 520)
        width, height = self.fit_size(1280, 820)
        self.resize(width, height)
        # 居中到当前屏幕，避免出现在另一块屏上
        from PySide6.QtGui import QCursor

        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.x() + max(0, (area.width() - width) // 2),
                      area.y() + max(0, (area.height() - height) // 2))
        self.setObjectName("SnapForgeFrameless")

        self._create_center()          # 先建画布，工具条需要引用它
        self._build_toolbar()
        self._build_property_bar()
        self.body_layout.addWidget(self.center_container, 1)
        self._build_side_panel()
        self._build_status_bar()
        self._build_shortcuts()

        self.canvas.apply_editor_preferences(settings.editor)
        self.canvas.set_image(image)
        self._refresh_decor_preview()   # 打开时若已启用美化，立即呈现外框
        self.info_panel.set_image_info(
            image, source=self.source_label,
            path=self.capture.source_path if self.capture else "")
        self.canvas.shapes_changed.connect(self._on_shapes_changed)
        self.canvas.selection_changed.connect(self._on_selection_changed)
        self.canvas.status_message.connect(self._flash)
        self.canvas.zoom_changed.connect(self._on_zoom_changed)
        self.canvas.cursor_moved.connect(self._on_cursor_moved)
        self.title_bar.set_subtitle(f"{image.width()} × {image.height()}")

        self._select_tool(settings.editor.default_tool or "rect")
        self._sync_undo_buttons()
        self.setFocus()

    # ------------------------------------------------------------------ #
    # 构建界面
    # ------------------------------------------------------------------ #
    def _build_toolbar(self) -> None:
        bar = QWidget(self)
        bar.setFixedHeight(46)
        bar.setStyleSheet(f"background: {self.theme.surface};"
                          f"border-bottom: 1px solid {with_alpha(self.theme.border, 0.8)};")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(2)

        self._tool_buttons: dict[str, ToolButton] = {}
        # 小手放第一位：平移是高频动作，但此前只有 Space+拖 / 中键这类隐性入口
        hand_button = ToolButton("hand", "拖动画布", checkable=True)
        hand_button.clicked.connect(lambda: self._select_tool("hand"))
        layout.addWidget(hand_button)
        self._tool_buttons["hand"] = hand_button

        select_button = ToolButton("cursor", "选择 / 移动标注 (V)")
        select_button.clicked.connect(lambda: self._select_tool(""))
        layout.addWidget(select_button)
        self._tool_buttons[""] = select_button
        select_button.setCheckable(True)
        select_button.setChecked(True)

        self._mask_actions = {}
        self._mask_tool = "mosaic"
        for name, icon_name, tip in ANNOTATION_TOOLS:
            if name in self._mask_actions:
                continue
            if name == "mosaic":
                button = ToolButton(icon_name, "马赛克", checkable=True)
                button.setFixedWidth(44)
                menu = QMenu(button)
                for kind, icon, label in MASK_TOOLS:
                    action = menu.addAction(icons.icon(icon, self.theme.text, 18), label)
                    action.setCheckable(True)
                    action.triggered.connect(lambda _=False, n=kind: self._select_tool(n))
                    self._mask_actions[kind] = action
                button.setMenu(menu)
                button.setPopupMode(ToolButton.ToolButtonPopupMode.MenuButtonPopup)
                button.clicked.connect(lambda: self._select_tool(self._mask_tool))
                layout.addWidget(button)
                self._tool_buttons[name] = button
                continue
            button = ToolButton(icon_name, tip, checkable=True)
            button.clicked.connect(lambda _=False, n=name: self._select_tool(n))
            layout.addWidget(button)
            self._tool_buttons[name] = button

        layout.addWidget(self._separator())
        for name, icon_name, tip in EXTRA_TOOLS:
            button = ToolButton(icon_name, tip, checkable=True)
            button.clicked.connect(lambda _=False, n=name: self._select_tool(n))
            layout.addWidget(button)
            self._tool_buttons[name] = button

        layout.addWidget(self._separator())
        self.rotate_left_button = ToolButton("rotate", "逆时针旋转 90°")
        self.rotate_left_button.clicked.connect(lambda: self.canvas.rotate(False))
        self.rotate_right_button = ToolButton("rotate", "顺时针旋转 90°")
        self.rotate_right_button.clicked.connect(lambda: self.canvas.rotate(True))
        self.flip_h_button = ToolButton("flip", "水平翻转")
        self.flip_h_button.clicked.connect(lambda: self.canvas.flip(True))
        self.flip_v_button = ToolButton("flip", "垂直翻转")
        self.flip_v_button.clicked.connect(lambda: self.canvas.flip(False))
        for button in (self.rotate_left_button, self.rotate_right_button,
                       self.flip_h_button, self.flip_v_button):
            layout.addWidget(button)

        layout.addWidget(self._separator())
        self.undo_button = ToolButton("undo", "撤销 (Ctrl+Z)")
        self.undo_button.clicked.connect(self.canvas.undo)
        self.redo_button = ToolButton("redo", "重做 (Ctrl+Y)")
        self.redo_button.clicked.connect(self.canvas.redo)
        self.delete_button = ToolButton("trash", "删除选中标注 (Delete)")
        self.delete_button.clicked.connect(self.canvas.delete_selected)
        for button in (self.undo_button, self.redo_button, self.delete_button):
            layout.addWidget(button)

        layout.addStretch(1)
        self.panel_button = ToolButton("sliders", "显示/隐藏右侧面板 (Ctrl+B)", checkable=True)
        self.panel_button.setChecked(True)
        self.panel_button.clicked.connect(self._toggle_panel)
        layout.addWidget(self.panel_button)

        self.body_layout.addWidget(bar)
        self._toolbar_bar = bar

    def _separator(self) -> QFrame:
        line = QFrame()
        line.setFixedWidth(1)
        line.setFixedHeight(24)
        line.setStyleSheet(f"background: {with_alpha(self.theme.border, 0.9)};")
        return line

    def _build_property_bar(self) -> None:
        bar = QWidget(self)
        bar.setFixedHeight(40)
        bar.setStyleSheet(f"background: {with_alpha(self.theme.surface, 0.72)};"
                          f"border-bottom: 1px solid {with_alpha(self.theme.border, 0.6)};")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 4, 10, 4)
        layout.setSpacing(10)

        self.color_button = ColorButton(self.settings.editor.palette[0] if
                                        self.settings.editor.palette else DEFAULT_PALETTE[0],
                                        self.theme, size=20, palette=self.settings.editor.palette)
        self.color_button.color_changed.connect(self._on_color_changed)
        self.color_label = QLabel("颜色")
        layout.addWidget(self.color_label)
        layout.addWidget(self.color_button)

        self.width_row = SliderRow("粗细", self.theme, 1, 40, self.settings.editor.stroke_width, " px")
        self.width_row.setFixedWidth(200)
        self.width_row.value_changed.connect(self._on_width_changed)
        layout.addWidget(self.width_row)

        self._mask_rows = {}
        for key, title, low, high, value in (
            ("block", "方块", 3, 40, self.settings.editor.mosaic_block),
            ("brush_size", "笔刷", 4, 160, 32),
            ("blur_radius", "模糊", 2, 40, self.settings.editor.blur_radius),
        ):
            row = SliderRow(title, self.theme, low, high, value, " px")
            row.setFixedWidth(200)
            row.value_changed.connect(lambda value, k=key: self._on_mask_changed(k, value))
            layout.addWidget(row)
            self._mask_rows[key] = row
        self._mask_values = {}
        self._mask_defaults = {key: row.value() for key, row in self._mask_rows.items()}

        self.font_row = SliderRow("字号", self.theme, 8, 96, self.settings.editor.font_size, " px")
        self.font_row.setFixedWidth(200)
        self.font_row.value_changed.connect(self._on_font_changed)
        layout.addWidget(self.font_row)

        self.opacity_row = SliderRow("不透明度", self.theme, 5, 100, 100, "%")
        self.opacity_row.setFixedWidth(200)
        self.opacity_row.value_changed.connect(self._on_opacity_changed)
        layout.addWidget(self.opacity_row)

        self.fill_button = ToolButton("rect", "填充 / 描边", checkable=True)
        self.fill_button.clicked.connect(self._on_fill_toggled)
        layout.addWidget(self.fill_button)
        layout.addStretch(1)

        self.tool_hint = QLabel("")
        self.tool_hint.setStyleSheet(f"color: {self.theme.text_faint}; font-size: 12px;")
        layout.addWidget(self.tool_hint)
        self.body_layout.addWidget(bar)
        self._property_bar = bar
        bar.setVisible(bool(self.settings.editor.show_property_bar))

    def _create_center(self) -> None:
        """创建画布与侧栏（先不插入布局，保证标题栏→工具条→属性条→画布的顺序）。"""
        container = self.center_container = QWidget(self)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, container)
        self.splitter.setHandleWidth(1)
        self.splitter.setStyleSheet(f"QSplitter::handle {{ background: {self.theme.border}; }}")

        canvas_holder = QWidget(self.splitter)
        canvas_layout = QVBoxLayout(canvas_holder)
        canvas_layout.setContentsMargins(0, 0, 0, 0)
        self.canvas = AnnotationCanvas(self.theme, canvas_holder)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        canvas_layout.addWidget(self.canvas)
        self.splitter.addWidget(canvas_holder)

        self.side_panel = QWidget(self.splitter)
        self.side_panel.setMinimumWidth(260)
        self.side_panel.setMaximumWidth(420)
        side_layout = QVBoxLayout(self.side_panel)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(0)

        tabs = QWidget(self.side_panel)
        tabs.setFixedHeight(38)
        tabs.setStyleSheet(f"background: {self.theme.surface};"
                           f"border-bottom: 1px solid {with_alpha(self.theme.border, 0.8)};")
        tab_layout = QHBoxLayout(tabs)
        tab_layout.setContentsMargins(6, 4, 6, 0)
        tab_layout.setSpacing(2)
        self._tab_buttons: list[QPushButton] = []
        self.panel_stack = QStackedWidget(self.side_panel)
        from .panels import BeautifyPanel as _BP  # noqa: F401  仅用于类型提示可读性

        self.beautify_panel = BeautifyPanel(self.theme, self.settings.frame)
        self.watermark_panel = WatermarkPanel(self.theme, self.settings.watermark)
        self.export_panel = ExportPanel(self.theme, self.settings)
        self.info_panel = InfoPanel(self.theme)
        pages = [("美化", "beautify", self.beautify_panel),
                 ("水印", "watermark", self.watermark_panel),
                 ("导出", "download", self.export_panel),
                 ("信息", "info", self.info_panel)]
        for index, (title, icon_name, widget) in enumerate(pages):
            button = QPushButton(icons.icon(icon_name, self.theme.text_muted, 14), title)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(f"""
                QPushButton {{ background: transparent; border: none; color: {self.theme.text_muted};
                               padding: 6px 8px; font-size: 12px; border-radius: 6px; }}
                QPushButton:hover {{ color: {self.theme.text};
                                     background: {with_alpha(self.theme.text, 0.07)}; }}
                QPushButton:checked {{ color: {self.theme.accent};
                                       background: {with_alpha(self.theme.accent, 0.16)}; }}
            """)
            button.clicked.connect(lambda _=False, i=index: self._select_panel(i))
            tab_layout.addWidget(button)
            self._tab_buttons.append(button)
            scroll = QScrollArea(self.side_panel)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(widget)
            scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
            self.panel_stack.addWidget(scroll)
        tab_layout.addStretch(1)
        side_layout.addWidget(tabs)
        side_layout.addWidget(self.panel_stack, 1)
        self.splitter.addWidget(self.side_panel)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([900, 320])
        layout.addWidget(self.splitter)

        self.beautify_panel.changed.connect(self._on_decorate_changed)
        self.watermark_panel.changed.connect(self._on_decorate_changed)
        self.export_panel.changed.connect(lambda: self.settings.save_to_disk())
        self.export_panel.save_requested.connect(self.save)
        self.export_panel.save_as_requested.connect(self.save_as)
        self.info_panel.ocr_requested.connect(self.run_ocr)
        self.info_panel.pin_requested.connect(self.pin)

    def _build_side_panel(self) -> None:
        self._select_panel(0)

    def _build_status_bar(self) -> None:
        bar = QWidget(self)
        bar.setFixedHeight(48)
        bar.setStyleSheet(f"background: {self.theme.surface};"
                          f"border-top: 1px solid {with_alpha(self.theme.border, 0.8)};")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(6)

        self.zoom_out_button = IconButton("zoom-out", self.theme, tooltip="缩小 (Ctrl+-)", size=16)
        self.zoom_in_button = IconButton("zoom-in", self.theme, tooltip="放大 (Ctrl++)", size=16)
        self.zoom_fit_button = IconButton("fit", self.theme, tooltip="适应窗口 (Ctrl+0)", size=16)
        self.zoom_reset_button = IconButton("fit", self.theme, tooltip="实际大小 (Ctrl+1)", size=16)
        self.zoom_out_button.clicked.connect(self.canvas.zoom_out)
        self.zoom_in_button.clicked.connect(self.canvas.zoom_in)
        self.zoom_fit_button.clicked.connect(self.canvas.fit_to_window)
        self.zoom_reset_button.clicked.connect(self.canvas.zoom_reset)
        for button in (self.zoom_out_button, self.zoom_fit_button, self.zoom_reset_button,
                       self.zoom_in_button):
            layout.addWidget(button)

        self.zoom_label = QLabel("100%")
        self.zoom_label.setFixedWidth(46)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setStyleSheet(f"color: {self.theme.text_muted}; font-size: 12px;")
        layout.addWidget(self.zoom_label)
        for widget in (self.zoom_out_button, self.zoom_fit_button, self.zoom_reset_button,
                       self.zoom_in_button, self.zoom_label):
            widget.setVisible(bool(self.settings.editor.show_zoom_bar))

        self.status_label = QLabel("")
        self.status_label.setStyleSheet(f"color: {self.theme.text_faint}; font-size: 12px;")
        layout.addWidget(self.status_label)
        layout.addStretch(1)

        self.coord_label = QLabel("")
        self.coord_label.setStyleSheet(f"color: {self.theme.text_faint}; font-size: 12px;")
        layout.addWidget(self.coord_label)

        buttons = [
            ("复制", "copy", self.copy, "把结果复制到剪贴板 (Ctrl+C)"),
            ("贴图", "pin", self.pin, "把结果贴到屏幕上 (Ctrl+D)"),
            ("OCR", "scan-text", self.run_ocr, "识别图中的文字 (Ctrl+T)"),
            ("保存", "save", self.save, "保存到文件 (Ctrl+S)"),
            ("关闭", "close", self.close, "关闭编辑器 (Esc)"),
        ]
        for text, icon_name, slot, tip in buttons:
            button = QPushButton(icons.icon(icon_name, self.theme.text, 16), text)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(tip)
            accent = text == "保存"
            # 实心强调底 + 白字 → accent_solid（accent 只做文字/图标色）
            fill = self.theme.accent_solid if accent else self.theme.surface
            border = self.theme.accent_solid if accent else self.theme.border
            hover = (self.theme.accent_solid_hover if accent
                     else with_alpha(self.theme.accent, 0.24))
            button.setStyleSheet(f"""
                QPushButton {{ background: {fill};
                               border: 1px solid {border};
                               border-radius: 7px; color: #FFFFFF; padding: 6px 12px; font-size: 12px; }}
                QPushButton:hover {{ background: {hover}; }}
            """)
            button.clicked.connect(lambda _=False, s=slot: s())
            layout.addWidget(button)
        self.body_layout.addWidget(bar)

    def _build_shortcuts(self) -> None:
        bindings = [
            ("Ctrl+C", self.copy), ("Ctrl+S", self.save),
            ("Ctrl+Shift+S", self.save_as), ("Ctrl+Z", self.canvas.undo),
            ("Ctrl+Shift+Z", self.canvas.redo), ("Ctrl+Y", self.canvas.redo),
            ("Ctrl+0", self.canvas.fit_to_window), ("Ctrl+1", self.canvas.zoom_reset),
            ("Ctrl+Equal", self.canvas.zoom_in), ("Ctrl+Minus", self.canvas.zoom_out),
            ("Ctrl+D", self.pin), ("Ctrl+T", self.run_ocr),
            ("Ctrl+B", lambda: self.panel_button.click()),
            ("Delete", self.canvas.delete_selected),
        ]
        self._shortcuts: list[QShortcut] = []
        for keys, slot in bindings:
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

        for name, _icon, tip in ANNOTATION_TOOLS:
            letter = tip.rsplit("(", 1)[-1].rstrip(")") if "(" in tip else ""
            if len(letter) == 1 and letter.isalpha():
                shortcut = QShortcut(QKeySequence(letter), self)
                shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
                shortcut.activated.connect(lambda n=name: self._select_tool(n))
                self._shortcuts.append(shortcut)
        crop_shortcut = QShortcut(QKeySequence("C"), self)
        crop_shortcut.activated.connect(lambda: self._select_tool("crop"))
        self._shortcuts.append(crop_shortcut)
        select_shortcut = QShortcut(QKeySequence("V"), self)
        select_shortcut.activated.connect(lambda: self._select_tool(""))
        self._shortcuts.append(select_shortcut)

    # ------------------------------------------------------------------ #
    # 工具与样式
    # ------------------------------------------------------------------ #
    def _select_panel(self, index: int) -> None:
        self.panel_stack.setCurrentIndex(index)
        for position, button in enumerate(self._tab_buttons):
            button.setChecked(position == index)

    def _toggle_panel(self) -> None:
        visible = self.panel_button.isChecked()
        self.side_panel.setVisible(visible)

    def _select_tool(self, name: str) -> None:
        self.canvas.set_tool(name or None)
        for key, button in self._tool_buttons.items():
            button.setChecked(key == ("mosaic" if name in self._mask_actions else name))
        if name in self._mask_actions:
            self._mask_tool = name
            button = self._tool_buttons["mosaic"]
            for kind, action in self._mask_actions.items():
                action.setChecked(kind == name)
            current = self._mask_actions[name]
            button.setIcon(current.icon())
            button.setToolTip(f"{current.text()} · 点击箭头切换马赛克类型")
            for key, row in self._mask_rows.items():
                row.set_value(self._mask_values.get((name, key), self._mask_defaults[key]))
            if name == "redact":
                self.opacity_row.set_value(100)
            self.canvas.set_style(self._current_style())
        hints = {
            "": "拖动可移动标注；拖动控制点可缩放；Delete 删除",
            "hand": "按住左键拖动即可平移画布；滚轮缩放，Ctrl+0 适应窗口",
            "crop": "拖出裁剪范围，Enter 或双击确认，Esc 取消",
            "text": "点击输入文字，支持换行；Enter 确认，Esc 取消",
            "number": "点击放置递增序号",
            "mosaic": "框选区域，调整马赛克方块大小",
            "blur": "拖动模糊敏感区域",
            "blur_brush": "按住鼠标，沿需要模糊的部分涂抹",
            "frosted": "框选区域，添加颗粒和柔和模糊",
            "gel": "框选区域，添加高光和折射效果",
            "redact": "遮挡敏感内容请保持 100% 不透明度",
            "spotlight": "拖动放置聚光灯",
            "highlight": "拖动标记重点（半透明）",
        }
        self.tool_hint.setText(hints.get(name, "按住 Shift 可画正方形 / 直线吸附 45°"))
        self._update_style_visibility(name)

    #: 工具 → 该工具真正用得上的属性行。之前这里写的是 "border" / "magic"，
    #: 而实际的工具名是 "redact" / "mosaic" —— 两个键**永远匹配不上**，
    #: 后果是「选中色块遮挡时，不透明度滑杆永远不出现」。
    #: 工具名必须取自 ANNOTATION_TOOLS，否则就是死键。
    _TOOL_STYLE_ROWS: dict[str, tuple[str, ...]] = {
        "hand": (),
        "text": ("font",),
        "number": ("font",),
        "rect": ("width", "fill", "opacity"),
        "ellipse": ("width", "fill", "opacity"),
        "redact": ("opacity",),
        "highlight": ("width", "opacity"),
        "mosaic": ("block",),
        "blur": ("blur_radius",),
        "blur_brush": ("brush_size", "blur_radius"),
        "frosted": ("blur_radius",),
        "gel": ("blur_radius",),
        "spotlight": ("opacity",),
        "arrow": ("width", "opacity"),
        "line": ("width", "opacity"),
        "pen": ("width", "opacity"),
    }

    def _update_style_visibility(self, name: str) -> None:
        rows = self._TOOL_STYLE_ROWS.get(name, ("width", "opacity"))
        for key, row in self._mask_rows.items():
            row.setVisible(key in rows)
        color_visible = name not in self._mask_actions or name == "redact"
        self.color_label.setVisible(color_visible)
        self.color_button.setVisible(color_visible)
        self.font_row.setVisible("font" in rows)
        self.width_row.setVisible("width" in rows and name != "")
        self.fill_button.setVisible("fill" in rows)
        self.opacity_row.setVisible("opacity" in rows and name != "")

    def _current_style(self) -> Style:
        style = Style(
            color=self.color_button.color(),
            width=self.width_row.value(),
            **{key: row.value() for key, row in self._mask_rows.items()},
            font_size=self.font_row.value(),
            opacity=int(self.opacity_row.value() * 255 / 100),
        )
        selected = self.canvas.selected
        if (selected.kind if selected else self.canvas.tool) == "redact":
            style.fill_color = style.color
            style.fill_opacity = self.opacity_row.value()
        style.fill = self.fill_button.isChecked()
        return style

    def _on_mask_changed(self, key: str, value: int) -> None:
        shape = self.canvas.selected
        kind = shape.kind if shape else self.canvas.tool
        self._mask_values[kind, key] = value
        base = shape.style if shape else self.canvas.style
        self.canvas.set_style(base.copy(**{key: value}))

    def _on_color_changed(self, color: str) -> None:
        self.canvas.set_style(self._current_style())
        self._sync_style_from_selection()

    def _on_width_changed(self, value: int) -> None:
        if self.canvas.selected is not None:
            self.canvas.apply_style_to_selected(width=value)
        self.canvas.set_style(self._current_style())

    def _on_font_changed(self, value: int) -> None:
        if self.canvas.selected is not None:
            self.canvas.apply_style_to_selected(font_size=value)
        self.canvas.set_style(self._current_style())

    def _on_opacity_changed(self, value: int) -> None:
        self.canvas.set_style(self._current_style())

    def _on_fill_toggled(self) -> None:
        if self.canvas.selected is not None:
            self.canvas.apply_style_to_selected(fill=self.fill_button.isChecked())
        self.canvas.set_style(self._current_style())

    def _on_selection_changed(self) -> None:
        self._sync_style_from_selection()
        self._sync_undo_buttons()

    def _sync_style_from_selection(self) -> None:
        shape = self.canvas.selected
        if shape is None:
            return
        self._update_style_visibility(shape.kind)
        for key, row in self._mask_rows.items():
            row.set_value(getattr(shape.style, key))
        self.color_button.set_color(shape.style.color, emit=False)
        self.width_row.set_value(int(shape.style.width))
        self.font_row.set_value(int(shape.style.font_size))
        self.opacity_row.set_value(round(shape.style.opacity * 100 / 255))
        self.fill_button.setChecked(bool(shape.style.fill))

    def _on_shapes_changed(self) -> None:
        self._result_cache = None
        self._sync_undo_buttons()
        if self.capture is not None:
            self.info_panel.set_image_info(self.canvas.image(), source=self.source_label)
        # 标注变了 → 成品（含美化外框）也要跟着重渲预览
        if self.settings.frame.enabled or self.settings.watermark.enabled:
            self._preview_timer.start()

    def _sync_undo_buttons(self) -> None:
        self.undo_button.setEnabled(self.canvas.can_undo)
        self.redo_button.setEnabled(self.canvas.can_redo)
        self.delete_button.setEnabled(self.canvas.selected is not None)

    def _on_zoom_changed(self, zoom: float) -> None:
        self.zoom_label.setText(f"{int(round(zoom * 100))}%")

    def _on_cursor_moved(self, point) -> None:  # type: ignore[no-untyped-def]
        self.coord_label.setText(f"x: {int(point.x())}  y: {int(point.y())}")

    def _flash(self, message: str, *, popup: bool = False) -> None:
        self.status_label.setText(message)
        if popup:
            toast(message, self.theme)

    def _on_decorate_changed(self) -> None:
        self._result_cache = None
        self.beautify_panel.update_size_hint(self.canvas.image())
        self.settings.notify("frame")
        self.settings.notify("watermark")
        self._preview_timer.start()

    # ------------------------------------------------------------------ #
    # 美化实时预览（WYSIWYG：画布所见 = 导出所得）
    # ------------------------------------------------------------------ #
    def _apply_decorations(self, image: QImage) -> QImage:
        """成品管线（不含标注烘焙）：水印 → 美化外框。与 ``render_result`` 共用。"""
        if self.settings.watermark.enabled:
            image = apply_watermark(image, self.settings.watermark)
        if self.settings.frame.enabled:
            image = apply_frame(image, self.settings.frame)
        return image

    def _refresh_decor_preview(self) -> None:
        """把「画布成品」（标注 + 水印 + 美化）作为预览层交给画布。

        预览层只改变**显示**，不改标注坐标：画布靠 ``frame_content_offset``
        把原内容坐标系对齐到成品图上（见 ``AnnotationCanvas.set_decor_preview``）。

        水印同样必须走这条预览链路 —— 旧实现只在美化外框开启时才渲染预览层，
        单开水印时画布纹丝不动，要等导出/复制才能看到水印（用户反馈）。
        """
        frame = self.settings.frame
        baked = self.canvas.result_image()
        offset_x, offset_y = frame_content_offset(frame)
        if frame.enabled or self.settings.watermark.enabled:
            composed = self._apply_decorations(baked)
            self.canvas.set_decor_preview(
                composed, QPointF(offset_x, offset_y),
                clip_radius=float(frame.radius) if frame.enabled else 0.0)
        else:
            self.canvas.set_decor_preview(None, QPointF(0, 0))
        self.beautify_panel.update_size_hint(self.canvas.image())

    # ------------------------------------------------------------------ #
    # 渲染与导出
    # ------------------------------------------------------------------ #
    def render_result(self) -> QImage:
        """成品图 = 画布（含标注）→ 水印 → 美化外框。"""
        if self._result_cache is not None:
            return self._result_cache
        image = self._apply_decorations(self.canvas.result_image())
        self._result_cache = image
        return image

    def copy(self) -> None:
        image = self.render_result()
        if set_clipboard_image(image, text=f"SnapForge {image.width()}×{image.height()}"):
            self._record("copy", image)
            self._flash("已复制到剪贴板", popup=True)
        else:
            self._flash("复制失败：剪贴板不可用")

    def save(self) -> None:
        options = self.export_panel.options()
        image = self.render_result()
        path = export_image(image, options, self.settings)
        if path:
            self._record("save", image, path=str(path))
            self.saved.emit(str(path))
            self._flash(f"已保存：{path.name}", popup=True)
            if options.close_after:
                self.close()
        else:
            self._flash("保存失败")

    def save_as(self) -> None:
        options = self.export_panel.options()
        suggested = str(options.resolve_path(self.settings))
        path, _ = QFileDialog.getSaveFileName(self, "另存为", suggested, format_filter())
        if not path:
            return
        image = self.render_result()
        if save_image(image, path, quality=options.quality):
            if options.copy_to_clipboard:
                set_clipboard_image(image, path=Path(path))
            self._record("save", image, path=path)
            self.saved.emit(path)
            self._flash(f"已保存：{Path(path).name}", popup=True)
        else:
            QMessageBox.warning(self, "保存失败", f"无法写入文件：\n{path}")

    def pin(self) -> None:
        image = self.render_result()
        self._record("pin", image)
        self.pin_requested.emit(image)

    def run_ocr(self) -> None:
        image = self.render_result()
        self.ocr_requested.emit(image)

    def show_ocr_result(self, text: str) -> None:
        self.info_panel.set_ocr_text(text)
        self._select_panel(3)
        self._flash("识别完成", popup=True)

    def _record(self, action: str, image: QImage, *, path: str = "") -> None:
        if self.history is None:
            return
        try:
            self.history.add(image, kind=self.source_label or "region", action=action,
                             source_path=path)
        except Exception as exc:  # noqa: BLE001 - 历史记录失败不影响主流程
            log.warning("写入历史失败：%s", exc)

    # ------------------------------------------------------------------ #
    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        # 编辑后自动复制 / 自动保存（设置项 editor.auto_copy_after_edit / auto_save_after_edit）
        if self._result_cache is None and (self.settings.editor.auto_copy_after_edit
                                           or self.settings.editor.auto_save_after_edit):
            image = self.render_result()
            if self.settings.editor.auto_copy_after_edit:
                set_clipboard_image(image)
            if self.settings.editor.auto_save_after_edit:
                export_image(image, self.export_panel.options(), self.settings)
        self.settings.save_to_disk()
        self.closed.emit()
        super().closeEvent(event)

    def keyPressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and self.canvas._crop_rect is None:  # noqa: SLF001
            self.close()
            return
        super().keyPressEvent(event)
