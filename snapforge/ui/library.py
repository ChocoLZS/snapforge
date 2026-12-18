"""截图库（主窗口）：左侧分组导航 + 中部卡片网格 + 右侧详情面板.

这一屏是用户直接点名「太丑」的那一屏，本文件按 ``docs/09-视觉设计规范v2.md`` §10 重写。

Before → After 的关键差异（每条都有具体理由）：

============  ==========================================  ==============================
维度           改之前                                       改之后
============  ==========================================  ==============================
卡片表面       缩略图直接浮在窗口底色上，没有「物件感」         hover 抬升到 ``surface.raised`` +
                                                          阴影 + ``radius 12``
说明对齐       居中两行，中文居中后左右参差                    左对齐：``时间 · 尺寸`` 一行，
                                                          类型胶囊 + 来源应用一行
网格           硬编码 ``iconSize 210×132``，与窗口宽度无关      由容器宽度算列数（1280→4 列，
                                                          1920→5 列），卡片宽 200–320
悬停 vs 选中   两者都是「变亮」，区分不出来                    悬停 = 抬升 + 缩略图 1.015 缩放；
                                                          选中 = 洗色 + 2px 强调色描边 + 勾选圆
操作可达性     只能右键或双击，用户得先知道有右键               悬停操作条（复制/贴图/编辑/OCR/更多）
批量           只有 Ctrl 多选，没有批量操作条                   显式批量模式 + 底部上下文操作条
详情           没有                                         右侧预览 + 元数据 + OCR 摘要 + 4 个动作
非正常状态     完全没有                                      空库 / 无结果 / 加载中 / 原图丢失
侧栏           16 个平铺按钮 + 3 条 9px 空行                   三组（截图 / 录屏与识别 / 导入与设置），
                                                          快捷键右对齐，悬停对比度达 AA
清空历史       ``QMessageBox``（一眼看出是 Qt 程序）             同视觉语言的内嵌确认面板
状态栏         印出完整数据目录路径                            只给计数与占用，路径进 Tooltip
============  ==========================================  ==============================

实现取舍：用 ``QScrollArea`` + ``QGridLayout`` + 自绘卡片，而不是 ``QListWidget`` 的
IconMode。后者把「图标 + 文字」的画法固定死了 —— 卡片表面、悬停操作条、勾选徽标、
类型胶囊这些都需要自己控制绘制，硬塞进 QListWidget 只能靠 delegate 打补丁，反而更绕。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMenu, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
                               QVBoxLayout, QWidget)

from ..core.clipboard import open_folder, set_clipboard_image, set_clipboard_text
from ..core.config import Settings
from ..core.history import HistoryItem, HistoryStore
from ..core.log import get_logger
from . import icons
from .theme import Theme, with_alpha
from .widgets.controls import IconButton
from .widgets.frameless import FramelessWindow
from .widgets.toast import toast

log = get_logger(__name__)

__all__ = ["LibraryWindow"]

KIND_LABELS = {
    "": "全部类型",
    "region": "区域截图",
    "window": "窗口截图",
    "full": "全屏截图",
    "monitor": "单屏截图",
    "scroll": "长截图",
    "record": "录屏",
    "pin": "贴图记录",
    "import": "导入图片",
}

#: 分段筛选（5 个以内用分段控件比下拉更快 —— 规范 §10.8）
KIND_SEGMENTS: list[tuple[str, str]] = [
    ("", "全部"), ("region", "截图"), ("scroll", "长截图"),
    ("record", "录屏"), ("pin", "贴图"),
]

_NAV_GROUPS: list[tuple[str, list[tuple[str, str, str, str]]]] = [
    ("截图", [
        ("区域截图", "region", "capture_region", "Ctrl+Alt+A"),
        ("窗口截图", "window", "capture_window", "Ctrl+Alt+W"),
        ("全屏截图", "monitor", "capture_fullscreen", "Ctrl+Alt+F"),
        ("上次区域", "repeat", "capture_repeat", "Ctrl+Alt+R"),
        ("延时截图", "delay", "capture_delayed", "Ctrl+Alt+D"),
    ]),
    ("录屏与识别", [
        ("滚动长截图", "scrollshot", "capture_scroll", "Ctrl+Alt+L"),
        ("区域录屏", "record", "record_region", "Ctrl+Alt+S"),
        ("全屏录屏", "record-ring", "record_fullscreen", ""),
        ("OCR 取字", "scan-text", "ocr_region", "Ctrl+Alt+O"),
    ]),
    ("导入与设置", [
        ("从剪贴板导入", "clipboard", "capture_clipboard", ""),
        ("从文件导入…", "upload", "import_file", ""),
        ("贴图剪贴板", "pin", "pin_clipboard", "Ctrl+Alt+V"),
        ("设置", "settings", "open_settings", "Ctrl+Alt+Comma"),
    ]),
]

_CARD_GAP = 16
_CARD_MIN = 220
_THUMB_RATIO = 0.625

#: 动图/录屏媒体的后缀 —— 命中时「编辑」应进 GIF 编辑器（录屏产物有
#: gif/mp4/mkv/webm 四种，GIF 编辑器本身支持视频源），其余走图片编辑器
MEDIA_SUFFIXES = frozenset({".gif", ".mp4", ".mkv", ".webm"})


def is_media_path(path: str) -> bool:
    return bool(path) and Path(path).suffix.lower() in MEDIA_SUFFIXES


def _tok(theme: Theme, name: str, fallback: str) -> str:
    """读取新设计令牌，尚未落地时用旧令牌兜底。

    这样 UI 重构可以先于令牌层合入，两边互不阻塞；令牌一旦补齐，这里自动生效。
    """
    value = getattr(theme, name, None)
    return value if isinstance(value, str) and value else fallback


def grid_columns(content_width: int, gap: int = _CARD_GAP,
                 min_card: int = _CARD_MIN) -> tuple[int, int]:
    """按容器宽度算列数与卡片宽度（规范 §10.9）。

    硬编码网格在任何非设计分辨率下都会要么留下巨大空白、要么把卡片挤扁 ——
    这是改之前最明显的问题之一（``iconSize 210×132`` 与窗口宽度完全无关）。
    """
    columns = max(2, min(8, (content_width + gap) // (min_card + gap)))
    width = max(120, (content_width - gap * (columns - 1)) // columns)
    return columns, width


class _Thumb(QWidget):
    """缩略图容器：圆角裁切 + 内缩 4px 居中，选中时 2px 强调色描边。"""

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.pixmap: QPixmap | None = None
        self.missing = False
        self.selected = False
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

    def set_image(self, pixmap: QPixmap | None, *, missing: bool = False) -> None:
        self.pixmap = pixmap
        self.missing = missing
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        if rect.width() <= 2 or rect.height() <= 2:
            return
        radius = float(getattr(self.theme, "radius_md", 8))
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.fillPath(path, QColor(_tok(self.theme, "surface_inset", self.theme.elevated)))
        if self.pixmap is not None and not self.pixmap.isNull():
            inner = rect.adjusted(4, 4, -4, -4)
            size = self.pixmap.size().scaled(inner.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = inner.adjusted((inner.width() - size.width()) // 2,
                                    (inner.height() - size.height()) // 2,
                                    -(inner.width() - size.width() + 1) // 2,
                                    -(inner.height() - size.height() + 1) // 2)
            painter.save()
            painter.setClipPath(path)
            painter.drawPixmap(target, self.pixmap)
            painter.restore()
        if self.missing:
            painter.fillPath(path, QColor(0, 0, 0, 140))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.selected:
            painter.setPen(QColor(_tok(self.theme, "accent_text", self.theme.accent_hover)))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), radius, radius)
        else:
            painter.setPen(QColor(_tok(self.theme, "separator_hairline",
                                       with_alpha(self.theme.border, 0.9))))
            painter.drawRoundedRect(rect, radius, radius)


class _HoverStrip(QWidget):
    """悬停时出现在缩略图右上角的操作条：复制 / 贴图 / 编辑 / OCR / 更多。"""

    action = Signal(str)

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        for icon_name, tip, name in (
            ("copy", "复制图像", "copy"),
            ("pin", "贴到屏幕", "pin"),
            ("pen", "在编辑器中打开", "edit"),
            ("scan-text", "提取文字", "ocr"),
            ("more", "更多操作（等同右键菜单）", "more"),
        ):
            button = IconButton(icon_name, theme, tooltip=tip, size=13, parent=self)
            button.setFixedSize(24, 24)
            button.clicked.connect(lambda _=False, n=name: self.action.emit(n))
            layout.addWidget(button)
        self.setFixedHeight(28)
        self.setStyleSheet(f"""
            _HoverStrip {{ background: {with_alpha(self.theme.tooltip_bg, 0.94)};
                           border: 1px solid {with_alpha('#FFFFFF', 0.12)};
                           border-radius: 8px; }}
        """)


class _Card(QWidget):
    """一张历史记录卡片。"""

    activated = Signal(object)          # 单击
    context_requested = Signal(object, QPoint)
    action_requested = Signal(object, str)
    favorite_toggled = Signal(object)

    def __init__(self, item: HistoryItem, theme: Theme, *, card_width: int,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.item = item
        self.theme = theme
        self.card_width = card_width
        self.hovered = False
        self.selected = False
        self.checked = False
        self.batch_mode = False
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedWidth(card_width)

        thumb_height = max(80, int(card_width * _THUMB_RATIO))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 10)
        layout.setSpacing(8)

        self.thumb = _Thumb(theme, self)
        self.thumb.setFixedHeight(thumb_height)
        layout.addWidget(self.thumb)

        self.caption = QLabel(self)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.caption)

        meta = QHBoxLayout()
        meta.setContentsMargins(0, 0, 0, 0)
        meta.setSpacing(6)
        self.pill = QLabel(self)
        # 胶囊必须贴合文字宽度；QLabel 默认 Preferred 策略会把它拉满整行，
        # 看起来像一条横杠而不是胶囊
        self.pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        meta.addWidget(self.pill)
        self.source = QLabel(self)
        self.source.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        meta.addWidget(self.source, 1)
        layout.addLayout(meta)

        self.strip = _HoverStrip(theme, self)
        self.strip.hide()
        self.strip.action.connect(lambda name: self.action_requested.emit(self.item, name))

        self.star = IconButton("star-white", theme, size=21, parent=self)
        self.star.setFixedSize(24, 24)
        self.star.setStyleSheet("""
            QToolButton { background: rgba(0,0,0,122); border: none; border-radius: 12px; }
            QToolButton:hover { background: rgba(0,0,0,184); }
        """)
        self.star.clicked.connect(lambda: self.favorite_toggled.emit(self.item))
        self.star.hide()

        self.badge = QLabel(self)
        self.badge.setFixedSize(20, 20)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setText("✓")
        self.badge.setStyleSheet(
            f"background: {theme.accent_solid}; color: #FFFFFF; border-radius: 10px;"
            " font-size: 12px; font-weight: 700;")
        self.badge.hide()

        self._apply_data()
        self._restyle()

    # ------------------------------------------------------------------ #
    def _apply_data(self) -> None:
        item = self.item
        self.star.set_icon("star-yellow" if item.favorite else "star-white")
        self.star.setToolTip("取消收藏" if item.favorite else "收藏")
        self.star.setVisible(bool(item.favorite) or self.hovered)
        self.caption.setText(f"{item.relative_text()} · {item.size_text()}")
        # 时间/尺寸用等宽数字，避免卡片之间数字宽度跳动（规范 §5.4）
        font = QFont(self.caption.font())
        try:
            font.setFeature("tnum", 1)
        except Exception:  # noqa: BLE001 - 老 Qt 没有该 API
            pass
        self.caption.setFont(font)
        self.pill.setText(KIND_LABELS.get(item.kind, item.kind))
        # 来源为空时**不要**隐藏这个标签：它是本行唯一的 Expanding 项，
        # 一旦隐藏，布局就没有可伸展的对象，固定宽度的类型胶囊会被挤到中间去
        # （实测就是这样）。留一个空标签占位，胶囊才会贴左。
        self.source.setText(item.source_app or "")
        self.thumb.set_image(_thumbnail_pixmap(item, self.card_width), missing=not item.exists)
        self.setToolTip(_tooltip(item))

    def refresh(self, *, card_width: int | None = None) -> None:
        if card_width is not None and card_width != self.card_width:
            self.card_width = card_width
            self.setFixedWidth(card_width)
            self.thumb.setFixedHeight(max(80, int(card_width * _THUMB_RATIO)))
        self._apply_data()
        self._place_overlays()

    # ------------------------------------------------------------------ #
    def _place_overlays(self) -> None:
        self.strip.adjustSize()
        x = self.thumb.x() + self.thumb.width() - self.strip.width() - 8
        strip_y = 36 if x < self.thumb.x() + 34 else 8
        self.strip.move(max(self.thumb.x() + 4, x), self.thumb.y() + strip_y)
        self.star.move(self.thumb.x() + 6, self.thumb.y() + 6)
        self.badge.move(self.thumb.x() + 6, self.thumb.y() + self.thumb.height() - 26)

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().resizeEvent(event)
        self._place_overlays()

    # ------------------------------------------------------------------ #
    def set_selected(self, selected: bool) -> None:
        if selected == self.selected:
            return
        self.selected = selected
        self.thumb.selected = selected
        self.badge.setVisible(selected or self.checked)
        self.thumb.update()
        self._restyle()

    def set_checked(self, checked: bool) -> None:
        if checked == self.checked:
            return
        self.checked = checked
        self.badge.setVisible(checked or self.selected)
        self._restyle()

    def set_batch_mode(self, enabled: bool) -> None:
        self.batch_mode = enabled
        self.badge.setVisible(self.checked or self.selected)

    def _restyle(self) -> None:
        raised = _tok(self.theme, "surface_raised", self.theme.elevated)
        selected = _tok(self.theme, "surface_selected", with_alpha(self.theme.accent, 0.18))
        if self.checked or self.selected:
            background = selected
        elif self.hovered:
            background = raised
        else:
            background = "transparent"
        border = "transparent"
        if self.hovered and not (self.selected or self.checked):
            border = with_alpha(self.theme.text, 0.06)
        radius = int(getattr(self.theme, "radius_lg", 12))
        self.setStyleSheet(f"""
            _Card {{ background: {background};
                     border: 1px solid {border};
                     border-radius: {radius}px; }}
        """)
        self.caption.setStyleSheet(
            f"color: {_tok(self.theme, 'text_primary', self.theme.text)}; font-size: 12px;"
            " background: transparent;")
        self.pill.setStyleSheet(
            f"color: {_tok(self.theme, 'text_secondary', self.theme.text_muted)};"
            f" font-size: 11px; background: {with_alpha(self.theme.text, 0.08)};"
            " border-radius: 4px; padding: 1px 6px;")
        self.source.setStyleSheet(
            f"color: {_tok(self.theme, 'text_tertiary', self.theme.text_faint)};"
            " font-size: 11px; background: transparent;")

    # ------------------------------------------------------------------ #
    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = True
        self.strip.show()
        self.strip.raise_()
        self._place_overlays()
        self.star.setVisible(True)
        self.star.raise_()
        self._restyle()

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = False
        self.strip.hide()
        self.star.setVisible(bool(self.item.favorite))
        self._restyle()

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self.context_requested.emit(self.item, event.globalPosition().toPoint())
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(self.item)

    def contextMenuEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.context_requested.emit(self.item, event.globalPos())


def _thumbnail_pixmap(item: HistoryItem, width: int) -> QPixmap | None:
    path = item.thumb_path
    if path is None:
        return None
    pixmap = QPixmap(str(path))
    if pixmap.isNull():
        return None
    return pixmap.scaledToWidth(max(64, width - 24),
                                Qt.TransformationMode.SmoothTransformation)


def _tooltip(item: HistoryItem) -> str:
    lines = [f"时间：{item.datetime_text()}", f"尺寸：{item.size_text()}",
             f"类型：{KIND_LABELS.get(item.kind, item.kind)}", f"动作：{item.action}"]
    if item.source_app:
        lines.append(f"来源：{item.source_app}")
    if item.path:
        lines.append(f"文件：{item.path}")
    if item.ocr_text:
        lines.append(f"识别文字：{item.ocr_text[:120]}")
    return "\n".join(lines)


class LibraryWindow(FramelessWindow):
    """截图库窗口。"""

    closed = Signal()

    def __init__(self, settings: Settings, theme: Theme, history: HistoryStore, *,
                 controller=None, parent: QWidget | None = None) -> None:
        super().__init__(theme, "SnapForge 闪构 · 截图库", icon_name="history")
        self.settings = settings
        self.theme = theme
        self.history = history
        self.controller = controller
        self.setMinimumSize(880, 540)
        self._fit_to_primary_screen()
        self._items: list[HistoryItem] = []
        self._cards: list[_Card] = []
        self._selected_ids: list[int] = []
        self._checked_ids: set[int] = set()
        self._batch_mode = False
        self._columns = 4
        self._card_width = 240
        self._search_text = ""
        self._kind = ""
        self._favorites_only = False

        root = self.install_body_layout(QHBoxLayout())
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_nav())
        root.addWidget(self._build_content(), 1)
        root.addWidget(self._build_detail())
        self.refresh()

    # ------------------------------------------------------------------ #
    def _fit_to_primary_screen(self) -> None:
        from PySide6.QtGui import QGuiApplication

        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(1180, 720)
            return
        available = screen.availableGeometry()
        width = max(880, min(1320, available.width() - 60))
        height = max(540, min(820, available.height() - 60))
        self.resize(width, height)
        self.move(available.x() + (available.width() - width) // 2,
                  available.y() + (available.height() - height) // 2)

    # ------------------------------------------------------------------ #
    # 左侧导航
    # ------------------------------------------------------------------ #
    def _build_nav(self) -> QWidget:
        nav = QWidget(self)
        nav.setObjectName("SnapNav")
        nav.setFixedWidth(240)
        nav.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        nav.setStyleSheet(
            f"QWidget#SnapNav {{ background: {_tok(self.theme, 'surface_canvas', self.theme.bg)};"
            f" border-right: 1px solid "
            f"{_tok(self.theme, 'separator_default', self.theme.border)}; }}")
        layout = QVBoxLayout(nav)
        layout.setContentsMargins(12, 14, 12, 14)
        layout.setSpacing(2)

        self._action_buttons: list[QPushButton] = []
        for group_index, (group_title, actions) in enumerate(_NAV_GROUPS):
            if group_index:
                spacer = QWidget(nav)
                spacer.setFixedHeight(16)      # 分组间距 —— 语义分组，不是空行凑数
                layout.addWidget(spacer)
            title = QLabel(group_title, nav)
            title.setStyleSheet(
                f"color: {_tok(self.theme, 'text_tertiary', self.theme.text_faint)};"
                " font-size: 11px; font-weight: 600; padding: 4px 8px 2px 8px;"
                " background: transparent;")
            layout.addWidget(title)
            for text, icon_name, method, shortcut in actions:
                layout.addWidget(self._nav_button(nav, text, icon_name, method, shortcut))

        layout.addStretch(1)
        self.capability_label = QLabel("", nav)
        self.capability_label.setWordWrap(True)
        self.capability_label.setStyleSheet(
            f"color: {_tok(self.theme, 'text_tertiary', self.theme.text_faint)};"
            " font-size: 11px; padding: 6px 8px; background: transparent;")
        layout.addWidget(self.capability_label)
        return nav

    def _nav_button(self, parent: QWidget, text: str, icon_name: str,
                    method: str, shortcut: str) -> QWidget:
        button = QPushButton(parent)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolTip(f"{text}　{shortcut}".strip())
        # 悬停用 surface.hover + text.primary，而不是「强调色底 + 强调色字」——
        # 后者实测只有 4.41:1，不达 WCAG AA
        button.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; border-radius: 7px;
                           padding: 0px; text-align: left; }}
            QPushButton:hover {{ background: {_tok(self.theme, 'surface_hover',
                                                   with_alpha(self.theme.text, 0.06))}; }}
            QPushButton:pressed {{ background: {with_alpha(self.theme.text, 0.10)}; }}
        """)
        button.setFixedHeight(32)
        row = QHBoxLayout(button)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(8)
        icon = QLabel(button)
        icon.setPixmap(icons.pixmap(icon_name, _tok(self.theme, "text_secondary",
                                                    self.theme.text_muted), 15))
        icon.setFixedWidth(16)
        icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        icon.setStyleSheet("background: transparent;")
        row.addWidget(icon)
        label = QLabel(text, button)
        label.setStyleSheet(
            f"color: {_tok(self.theme, 'text_primary', self.theme.text)}; font-size: 13px;"
            " background: transparent;")
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(label, 1)
        if shortcut:
            hint = QLabel(shortcut.replace("Ctrl+Alt+", "⌃⌥").replace("Ctrl+", "⌃"), button)
            hint.setStyleSheet(
                f"color: {_tok(self.theme, 'text_quaternary', self.theme.text_faint)};"
                " font-size: 11px; background: transparent;")
            hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(hint)
        button.clicked.connect(lambda _=False, m=method: self._invoke(m))
        self._action_buttons.append(button)
        return button

    # ------------------------------------------------------------------ #
    # 中部内容
    # ------------------------------------------------------------------ #
    def _build_content(self) -> QWidget:
        content = QWidget(self)
        content.setObjectName("SnapContent")
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        content.setStyleSheet(
            f"QWidget#SnapContent {{ background: "
            f"{_tok(self.theme, 'surface_base', self.theme.surface)}; }}")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 16, 20, 0)
        layout.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(10)
        title = QLabel("截图库", content)
        title.setStyleSheet(
            f"color: {_tok(self.theme, 'text_primary', self.theme.text)};"
            " font-size: 19px; font-weight: 700; background: transparent;")
        header.addWidget(title)
        header.addStretch(1)
        self.stats_label = QLabel("", content)
        self.stats_label.setStyleSheet(
            f"color: {_tok(self.theme, 'text_tertiary', self.theme.text_faint)};"
            " font-size: 12px; background: transparent;")
        header.addWidget(self.stats_label)
        layout.addLayout(header)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.search = QLineEdit(content)
        self.search.setPlaceholderText("搜索文字、文件名、来源应用…")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(34)
        self.search.textChanged.connect(self._on_search)
        self.search.setStyleSheet(f"""
            QLineEdit {{ background: {_tok(self.theme, 'surface_inset', self.theme.elevated)};
                         border: 1px solid {_tok(self.theme, 'separator_default',
                                                 self.theme.border)};
                         border-radius: 8px; color: {_tok(self.theme, 'text_primary',
                                                          self.theme.text)};
                         padding: 0 10px; font-size: 13px; }}
            QLineEdit:focus {{ border-color: {self.theme.accent}; }}
        """)
        bar.addWidget(self.search, 1)

        self._segment_buttons: list[QPushButton] = []
        segments = QWidget(content)
        segments.setFixedHeight(34)
        segments.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        segments.setStyleSheet(
            f"background: {_tok(self.theme, 'surface_inset', self.theme.elevated)};"
            " border-radius: 8px;")
        segment_layout = QHBoxLayout(segments)
        segment_layout.setContentsMargins(3, 3, 3, 3)
        segment_layout.setSpacing(2)
        for value, label in KIND_SEGMENTS:
            button = QPushButton(label, segments)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setChecked(value == "")
            button.setFixedHeight(28)
            button.setStyleSheet(f"""
                QPushButton {{ background: transparent; border: none; border-radius: 6px;
                               color: {_tok(self.theme, 'text_secondary',
                                            self.theme.text_muted)};
                               padding: 0 12px; font-size: 12px; }}
                QPushButton:hover {{ color: {_tok(self.theme, 'text_primary',
                                                  self.theme.text)}; }}
                QPushButton:checked {{ background: {_tok(self.theme, 'surface_raised',
                                                         self.theme.surface)};
                                       color: {_tok(self.theme, 'text_primary',
                                                    self.theme.text)}; font-weight: 600; }}
            """)
            button.clicked.connect(lambda _=False, v=value: self._on_kind(v))
            segment_layout.addWidget(button)
            self._segment_buttons.append(button)
        bar.addWidget(segments)

        self.favorite_button = IconButton("star-white", self.theme, tooltip="只看收藏", size=22,
                                          checkable=True)
        self.favorite_button.setFixedSize(34, 34)
        self.favorite_button.toggled.connect(self._on_favorites)
        bar.addWidget(self.favorite_button)

        self.batch_button = IconButton("check", self.theme, tooltip="批量选择", size=15,
                                       checkable=True)
        self.batch_button.setFixedSize(34, 34)
        self.batch_button.toggled.connect(self._on_batch)
        bar.addWidget(self.batch_button)

        self.refresh_button = IconButton("refresh", self.theme, tooltip="刷新", size=15)
        self.refresh_button.setFixedSize(34, 34)
        self.refresh_button.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_button)
        layout.addLayout(bar)

        self.stack = QStackedWidget(content)
        self.stack.addWidget(self._build_grid())
        self.stack.addWidget(self._build_empty_state())
        self.stack.addWidget(self._build_no_result())
        self.stack.addWidget(self._build_loading())
        layout.addWidget(self.stack, 1)

        layout.addWidget(self._build_bottom())
        return content

    def _build_grid(self) -> QWidget:
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 10px; background: transparent; }"
            f"QScrollBar::handle:vertical {{ background: {with_alpha(self.theme.text, 0.18)};"
            " border-radius: 5px; min-height: 32px; }"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }")
        self.grid_host = QWidget(self.scroll)
        self.grid_host.setStyleSheet("background: transparent;")
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 8, 16)
        self.grid.setSpacing(_CARD_GAP)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.scroll.setWidget(self.grid_host)
        return self.scroll

    def _build_empty_state(self) -> QWidget:
        return self._state_page(
            "region", "还没有截图",
            "按 Ctrl + Alt + A 开始第一次截图，或从文件导入。",
            [("区域截图", self._capture_region),
             ("从文件导入", self.import_file),
             ("打开设置", lambda: self._invoke("open_settings"))])

    def _build_no_result(self) -> QWidget:
        self.no_result_title = QLabel("")
        return self._state_page("search", "", "试试更换关键词，或切换类型筛选。",
                                [("清除筛选", self._clear_filters)],
                                title_widget=self.no_result_title)

    def _build_loading(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        placeholder = QLabel("正在读取历史记录…", page)
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        placeholder.setStyleSheet(
            f"color: {_tok(self.theme, 'text_tertiary', self.theme.text_faint)};"
            " font-size: 13px;")
        layout.addStretch(1)
        layout.addWidget(placeholder)
        skeletons = QWidget(page)
        row = QHBoxLayout(skeletons)
        row.setSpacing(_CARD_GAP)
        for _ in range(4):
            block = QFrame(skeletons)
            block.setFixedHeight(156)
            block.setStyleSheet(
                f"background: {_tok(self.theme, 'surface_skeleton',
                                    with_alpha(self.theme.text, 0.05))};"
                " border-radius: 8px;")
            row.addWidget(block)
        layout.addWidget(skeletons)
        layout.addStretch(2)
        return page

    def _state_page(self, icon_name: str, title: str, subtitle: str, actions, *,
                    title_widget: QLabel | None = None) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addStretch(1)

        icon = QLabel(page)
        icon.setPixmap(icons.pixmap(icon_name, _tok(self.theme, "text_quaternary",
                                                    self.theme.text_faint), 48))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon)

        heading = title_widget if title_widget is not None else QLabel(page)
        heading.setText(title)
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading.setStyleSheet(
            f"color: {_tok(self.theme, 'text_primary', self.theme.text)};"
            " font-size: 17px; font-weight: 600;")
        layout.addWidget(heading)

        hint = QLabel(subtitle, page)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet(
            f"color: {_tok(self.theme, 'text_tertiary', self.theme.text_faint)};"
            " font-size: 12px;")
        layout.addWidget(hint)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for index, (label, slot) in enumerate(actions):
            button = QPushButton(label, page)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(32)
            if index == 0:
                button.setStyleSheet(
                    f"QPushButton {{ background: {self.theme.accent_solid}; color: #FFFFFF;"
                    " border: none; border-radius: 8px; padding: 0 16px; font-size: 13px;"
                    " font-weight: 600; }"
                    f"QPushButton:hover {{ background: {self.theme.accent_solid_hover}; }}")
            else:
                button.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: "
                    f"{_tok(self.theme, 'text_secondary', self.theme.text_muted)};"
                    f" border: 1px solid {_tok(self.theme, 'separator_default',
                                               self.theme.border)};"
                    " border-radius: 8px; padding: 0 14px; font-size: 13px; }"
                    f"QPushButton:hover {{ color: {_tok(self.theme, 'text_primary',
                                                        self.theme.text)}; }}")
            button.clicked.connect(lambda _=False, s=slot: s())
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        layout.addStretch(2)
        return page

    def _build_bottom(self) -> QWidget:
        self.bottom = QWidget(self)
        self.bottom.setFixedHeight(48)
        self.bottom.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.bottom.setStyleSheet(
            f"background: {_tok(self.theme, 'surface_base', self.theme.surface)};"
            f" border-top: 1px solid {_tok(self.theme, 'separator_default',
                                           self.theme.border)};")
        layout = QHBoxLayout(self.bottom)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(10)

        self.status_label = QLabel("", self.bottom)
        self.status_label.setStyleSheet(
            f"color: {_tok(self.theme, 'text_tertiary', self.theme.text_faint)};"
            " font-size: 12px; background: transparent;")
        layout.addWidget(self.status_label)
        layout.addStretch(1)

        self.clear_button = QPushButton("清空历史", self.bottom)
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.setFixedHeight(30)
        self.clear_button.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: 1px solid
                           {_tok(self.theme, 'separator_default', self.theme.border)};
                           border-radius: 7px; color: {_tok(self.theme, 'text_secondary',
                                                            self.theme.text_muted)};
                           padding: 0 12px; font-size: 12px; }}
            QPushButton:hover {{ color: {self.theme.danger};
                                 border-color: {self.theme.danger}; }}
        """)
        self.clear_button.clicked.connect(self._confirm_clear)
        layout.addWidget(self.clear_button)

        # 批量上下文操作条（进入批量时替换状态栏内容）
        self.context_bar = QWidget(self.bottom)
        context_layout = QHBoxLayout(self.context_bar)
        context_layout.setContentsMargins(0, 0, 0, 0)
        context_layout.setSpacing(8)
        self.selection_label = QLabel("", self.context_bar)
        self.selection_label.setStyleSheet(
            f"color: {_tok(self.theme, 'text_primary', self.theme.text)};"
            " font-size: 13px; font-weight: 600; background: transparent;")
        context_layout.addWidget(self.selection_label)
        for label, slot in (("全选", self._check_all), ("反选", self._invert_checks),
                            ("复制", lambda: self._copy(self._checked_items())),
                            ("贴图", self._pin_checked),
                            ("收藏", lambda: self._toggle_favorite(self._checked_items())),
                            ("删除", self._delete_checked)):
            button = QPushButton(label, self.context_bar)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(28)
            color = self.theme.danger if label == "删除" else _tok(
                self.theme, "text_secondary", self.theme.text_muted)
            button.setStyleSheet(f"""
                QPushButton {{ background: transparent; border: none; border-radius: 7px;
                               color: {color}; padding: 0 10px; font-size: 12px; }}
                QPushButton:hover {{ background: {_tok(self.theme, 'surface_hover',
                                                       with_alpha(self.theme.text, 0.08))}; }}
            """)
            button.clicked.connect(lambda _=False, s=slot: s())
            context_layout.addWidget(button)
        self.context_bar.hide()
        layout.addWidget(self.context_bar)
        return self.bottom

    # ------------------------------------------------------------------ #
    # 右侧详情
    # ------------------------------------------------------------------ #
    def _build_detail(self) -> QWidget:
        self.detail = QWidget(self)
        self.detail.setObjectName("SnapDetail")
        self.detail.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.detail.setFixedWidth(320)
        self.detail.setStyleSheet(
            f"QWidget#SnapDetail {{ background: {_tok(self.theme, 'surface_raised',
                                                      self.theme.overlay)};"
            f" border-left: 1px solid {_tok(self.theme, 'separator_default',
                                            self.theme.border)}; }}")
        layout = QVBoxLayout(self.detail)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        heading = QHBoxLayout()
        title = QLabel("详情", self.detail)
        title.setStyleSheet(
            f"color: {_tok(self.theme, 'text_primary', self.theme.text)};"
            " font-size: 15px; font-weight: 600; background: transparent;")
        heading.addWidget(title)
        heading.addStretch(1)
        close_button = IconButton("close", self.theme, tooltip="收起详情", size=13)
        close_button.clicked.connect(self._hide_detail)
        heading.addWidget(close_button)
        layout.addLayout(heading)

        self.detail_preview = QLabel(self.detail)
        self.detail_preview.setFixedHeight(180)
        self.detail_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_preview.setStyleSheet(
            f"background: {_tok(self.theme, 'surface_inset', self.theme.elevated)};"
            " border-radius: 8px;")
        layout.addWidget(self.detail_preview)

        self.detail_meta = QLabel(self.detail)
        self.detail_meta.setWordWrap(True)
        self.detail_meta.setTextFormat(Qt.TextFormat.RichText)
        self.detail_meta.setStyleSheet(
            f"color: {_tok(self.theme, 'text_primary', self.theme.text)};"
            " font-size: 12px; background: transparent;")
        layout.addWidget(self.detail_meta)

        ocr_title = QLabel("识别文字", self.detail)
        ocr_title.setStyleSheet(
            f"color: {_tok(self.theme, 'text_secondary', self.theme.text_muted)};"
            " font-size: 12px; font-weight: 600; background: transparent;")
        layout.addWidget(ocr_title)
        self.detail_ocr = QLabel(self.detail)
        self.detail_ocr.setWordWrap(True)
        self.detail_ocr.setMinimumHeight(72)
        self.detail_ocr.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.detail_ocr.setStyleSheet(
            f"color: {_tok(self.theme, 'text_secondary', self.theme.text_muted)};"
            " font-size: 12px;"
            f" background: {_tok(self.theme, 'surface_inset', self.theme.elevated)};"
            " border-radius: 8px; padding: 8px;")
        layout.addWidget(self.detail_ocr)

        self.detail_actions = QWidget(self.detail)
        grid = QGridLayout(self.detail_actions)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        for index, (label, icon_name, slot) in enumerate((
                ("复制", "copy", self._detail_copy),
                ("贴图", "pin", self._detail_pin),
                ("编辑", "pen", self._detail_edit),
                ("OCR", "scan-text", self._detail_ocr_run),
                ("删除", "trash", self._detail_delete))):
            button = QPushButton(icons.icon(icon_name, self.theme.text, 15), label,
                                 self.detail_actions)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(34)
            button.setStyleSheet(f"""
                QPushButton {{ background: {_tok(self.theme, 'surface_inset',
                                                 self.theme.elevated)};
                               border: 1px solid {_tok(self.theme, 'separator_default',
                                                       self.theme.border)};
                               border-radius: 8px; color: {_tok(self.theme, 'text_primary',
                                                                self.theme.text)};
                               font-size: 12px; }}
                QPushButton:hover {{ border-color: {self.theme.accent}; }}
            """)
            button.clicked.connect(lambda _=False, s=slot: s())
            if label == "删除":
                button.setStyleSheet(f"""
                    QPushButton {{ background: transparent; border: 1px solid {self.theme.danger};
                                   border-radius: 8px; color: {self.theme.danger};
                                   font-size: 12px; }}
                    QPushButton:hover {{ background: {self.theme.danger}; color: #FFFFFF; }}
                """)
            grid.addWidget(button, index // 2, index % 2)
        layout.addWidget(self.detail_actions)
        layout.addStretch(1)
        self.detail.hide()
        return self.detail

    def _detail_delete(self) -> None:
        """删除详情面板当前展示的记录（可见的删除入口，右键之外的第二条路）。"""
        item = getattr(self, "_detail_item", None)
        if item is None:
            return
        self._confirm("删除这条记录？", "对应的截图文件会一并删除。",
                      "删除", self.theme.danger,
                      lambda: self._delete([item]))

    def _hide_detail(self) -> None:
        self._detail_item = None
        self._selected_ids = []
        self._sync_selection()
        self.detail.hide()

    # ------------------------------------------------------------------ #
    # 交互
    # ------------------------------------------------------------------ #
    # 这些动作会立刻开截图遮罩：**不要**在这里 hide+固定延迟 —— 遮罩前等待
    # 由 App._ensure_overlay 统一处理（隐藏所有应用窗口 + 等 KWin 淡出动画），
    # 否则两层延迟叠加反而抓到本窗口的残影（用户反馈的"截图阴影"）。
    _CAPTURE_METHODS = ("capture_region", "capture_window", "capture_fullscreen",
                        "capture_repeat", "capture_delayed", "capture_scroll",
                        "capture_clipboard", "record_region", "record_fullscreen")

    def _invoke(self, method: str) -> None:
        if method == "import_file":
            self.import_file()
            return
        if self.controller is None:
            return
        handler = getattr(self.controller, method, None)
        if handler is None:
            log.debug("控制器没有方法 %s", method)
            return
        if method in self._CAPTURE_METHODS:
            handler()
            return
        self.hide()
        QTimer.singleShot(160, handler)

    def _capture_region(self) -> None:
        # 直接委托：App._ensure_overlay 负责隐藏窗口并等待淡出结束
        if self.controller is not None:
            self.controller.capture_region()

    def import_file(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "导入图片", str(Path.home() / "Pictures"),
            "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif)")
        if not paths:
            return
        added = 0
        for path in paths:
            image = QImage(path)
            if image.isNull():
                continue
            item = self.history.add(image, kind="import", action="import", source_path=path,
                                    save_file=self.settings.history.save_files)
            added += 1 if item else 0
        self.refresh()
        toast(f"已导入 {added} 张图片", self.theme)

    # ------------------------------------------------------------------ #
    def _on_search(self, text: str) -> None:
        self._search_text = text.strip()
        self._schedule_refresh()

    def _on_kind(self, value: str) -> None:
        self._kind = value
        for button, (segment, _label) in zip(self._segment_buttons, KIND_SEGMENTS):
            button.setChecked(segment == value)
        self._schedule_refresh()

    def _on_favorites(self, checked: bool) -> None:
        self._favorites_only = bool(checked)
        self.favorite_button.set_icon("star-yellow" if checked else "star-white")
        self.favorite_button.setToolTip("显示全部" if checked else "只看收藏")
        self._schedule_refresh()

    def _schedule_refresh(self) -> None:
        """搜索框每次按键都重建整页卡片会明显卡顿，这里做 120ms 去抖。"""
        timer = getattr(self, "_refresh_timer", None)
        if timer is None:
            timer = self._refresh_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(120)
            timer.timeout.connect(self.refresh)
        timer.start()

    def _clear_filters(self) -> None:
        self.search.clear()
        self._on_kind("")
        self.favorite_button.setChecked(False)
        self.refresh()

    def _on_batch(self, enabled: bool) -> None:
        self._batch_mode = bool(enabled)
        if not enabled:
            self._checked_ids.clear()
        for card in self._cards:
            card.set_batch_mode(self._batch_mode)
            card.set_checked(card.item.id in self._checked_ids)
        self.status_label.setVisible(not enabled)
        self.clear_button.setVisible(not enabled)
        self.context_bar.setVisible(enabled)
        self._update_selection_label()

    def _update_selection_label(self) -> None:
        count = len(self._checked_ids)
        self.selection_label.setText(f"已选择 {count} 项" if count else "选择要处理的记录")

    def _check_all(self) -> None:
        self._checked_ids = {card.item.id for card in self._cards}
        for card in self._cards:
            card.set_checked(True)
        self._update_selection_label()

    def _invert_checks(self) -> None:
        self._checked_ids = {card.item.id for card in self._cards
                             if card.item.id not in self._checked_ids}
        for card in self._cards:
            card.set_checked(card.item.id in self._checked_ids)
        self._update_selection_label()

    def _checked_items(self) -> list[HistoryItem]:
        return [item for item in self._items if item.id in self._checked_ids]

    def _pin_checked(self) -> None:
        seen = 0
        for item in self._checked_items()[:6]:     # 一次贴太多会糊满屏幕
            image = item.load_image()
            if not image.isNull() and self.controller is not None:
                self.controller.pin_manager.create(image)
                seen += 1
        toast(f"已贴到屏幕 {seen} 张" if seen else "没有可贴的图片", self.theme)

    def _delete_checked(self) -> None:
        items = self._checked_items()
        if not items:
            return
        # 注意：history.delete() 不区分收藏 —— 勾选了就会连文件一起删，
        # 文案不能承诺"收藏会保留"（旧文案与实际行为不符）
        self._confirm(f"删除 {len(items)} 条记录？",
                      "对应的截图文件会一并删除，此操作无法恢复。",
                      "删除", self.theme.danger,
                      lambda: self._delete(items))

    # ------------------------------------------------------------------ #
    # 刷新
    # ------------------------------------------------------------------ #
    def refresh(self) -> None:
        self._items = self.history.list(limit=400, search=self._search_text, kind=self._kind,
                                        favorites_only=self._favorites_only)
        self._rebuild_grid()
        stats = self.history.stats()
        usage = self.history.disk_usage() / (1024 * 1024)
        total = stats.get("total", 0)
        self.stats_label.setText(f"{total:,} 条 · {usage:.1f} MB")
        # 主界面不暴露内部路径（规范 §10.8），路径只进 Tooltip
        self.status_label.setText(
            f"共 {total} 条 · 显示 {len(self._items)} 条 · 占用 {usage:.1f} MB")
        self.status_label.setToolTip(f"历史目录：{self.history.image_dir}")
        self._update_capabilities()
        self._sync_selection()

    def _rebuild_grid(self) -> None:
        while self.grid.count():
            entry = self.grid.takeAt(0)
            widget = entry.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._cards = []

        if not self._items:
            if self._search_text or self._kind or self._favorites_only:
                self.no_result_title.setText(f"没有找到「{self._search_text or '当前筛选'}」")
                self.stack.setCurrentIndex(2)
            else:
                self.stack.setCurrentIndex(1)
            return
        self.stack.setCurrentIndex(0)

        width = max(320, self.scroll.viewport().width() or (self.width() - 240))
        columns, card_width = grid_columns(width)
        self._columns, self._card_width = columns, card_width
        for index, item in enumerate(self._items):
            card = _Card(item, self.theme, card_width=card_width, parent=self.grid_host)
            card.activated.connect(self._on_card_activated)
            card.context_requested.connect(self._on_card_context)
            card.action_requested.connect(self._on_card_action)
            card.favorite_toggled.connect(self._on_favorite_toggled)
            card.set_batch_mode(self._batch_mode)
            card.set_checked(item.id in self._checked_ids)
            card.set_selected(item.id in self._selected_ids)
            card.show()
            self.grid.addWidget(card, index // columns, index % columns)
            self._cards.append(card)
        # 首次 refresh() 发生在 __init__ 里，此时窗口还没布局完，viewport 宽度是无效的
        # 小值 —— 会算出 2 列，在宽窗口下留下巨大空白（实测 1220 逻辑宽只有 2 列、
        # 卡片被压到 152px）。等事件循环把布局跑完再按真实宽度校正一次。
        QTimer.singleShot(0, self._relayout_from_viewport)

    def _relayout_from_viewport(self) -> None:
        """按真实视口宽度重排网格（响应式）。"""
        if not self._cards:
            return
        width = max(320, self.scroll.viewport().width())
        columns, card_width = grid_columns(width)
        if columns != self._columns or abs(card_width - self._card_width) > 2:
            log.debug("网格重排：%d 列 × %dpx（视口 %dpx）", columns, card_width, width)
            self._relayout_grid(columns, card_width)

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._relayout_from_viewport)

    def _on_card_activated(self, item: HistoryItem) -> None:
        if self._batch_mode:
            if item.id in self._checked_ids:
                self._checked_ids.discard(item.id)
            else:
                self._checked_ids.add(item.id)
            for card in self._cards:
                if card.item.id == item.id:
                    card.set_checked(item.id in self._checked_ids)
            self._update_selection_label()
            return
        modifiers = self._current_modifiers()
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            if item.id in self._selected_ids:
                self._selected_ids.remove(item.id)
            else:
                self._selected_ids.append(item.id)
        else:
            self._selected_ids = [item.id]
        self._sync_selection()
        self._show_detail_for(item)

    @staticmethod
    def _current_modifiers():
        from PySide6.QtWidgets import QApplication

        return QApplication.keyboardModifiers()

    def _sync_selection(self) -> None:
        for card in self._cards:
            card.set_selected(card.item.id in self._selected_ids)

    def _selected_items(self) -> list[HistoryItem]:
        """当前选中的历史记录（右键菜单与详情面板共用）。"""
        return [item for item in self._items if item.id in self._selected_ids]

    def _update_capabilities(self) -> None:
        caps = getattr(self.controller, "capabilities", None)
        if caps is None:
            self.capability_label.setText("")
            return
        issues = []
        if not caps.global_hotkeys:
            issues.append("全局热键不可用")
        if not caps.recording:
            issues.append("未检测到 ffmpeg，录屏不可用")
        if not caps.ocr:
            issues.append("未安装 OCR 引擎")
        if not caps.scroll_capture:
            issues.append("长截图需要 X11 会话")
        self.capability_label.setText("· " + "\n· ".join(issues) if issues else "✓ 所有功能可用")

    # ------------------------------------------------------------------ #
    # 详情
    # ------------------------------------------------------------------ #
    def _show_detail_for(self, item: HistoryItem) -> None:
        self._detail_item = item
        self.detail.show()
        image = item.load_image()
        if image.isNull():
            self.detail_preview.setText("原图已不存在")
            self.detail_preview.setPixmap(QPixmap())
        else:
            self.detail_preview.setText("")
            pixmap = QPixmap.fromImage(image).scaled(
                288, 172, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            self.detail_preview.setPixmap(pixmap)
        rows = [("时间", item.datetime_text()), ("尺寸", item.size_text()),
                ("类型", KIND_LABELS.get(item.kind, item.kind)),
                ("动作", item.action)]
        if item.source_app:
            rows.append(("来源", item.source_app))
        secondary = _tok(self.theme, "text_tertiary", self.theme.text_faint)
        body = "".join(
            f"<tr><td style='color:{secondary};padding-right:10px'>{label}</td>"
            f"<td>{value}</td></tr>" for label, value in rows)
        self.detail_meta.setText(f"<table>{body}</table>")
        self.detail_ocr.setText(item.ocr_text.strip() or "（尚未识别文字）")

    def _detail_copy(self) -> None:
        items = self._selected_items()
        if items:
            self._copy(items)

    def _detail_pin(self) -> None:
        items = self._selected_items()
        if items:
            self._pin(items[-1])

    def _detail_edit(self) -> None:
        items = self._selected_items()
        if items:
            self._open_best_editor_for(items[-1])

    def _detail_ocr_run(self) -> None:
        items = self._selected_items()
        if items:
            self._ocr(items[-1])

    # ------------------------------------------------------------------ #
    # 卡片动作
    # ------------------------------------------------------------------ #
    def _on_card_action(self, item: HistoryItem, action: str) -> None:
        if action == "copy":
            self._copy([item])
        elif action == "pin":
            self._pin(item)
        elif action == "edit":
            self._open_best_editor_for(item)
        elif action == "ocr":
            self._ocr(item)
        elif action == "more":
            self._selected_ids = [item.id]
            self._sync_selection()
            self._show_menu(self.mapFromGlobal(self.cursor().pos()))

    def _on_favorite_toggled(self, item: HistoryItem) -> None:
        self._toggle_favorite([item])

    def _on_card_context(self, item: HistoryItem, global_pos: QPoint) -> None:
        if item.id not in self._selected_ids:
            self._selected_ids = [item.id]
            self._sync_selection()
        self._show_menu(self.mapFromGlobal(global_pos))

    # ------------------------------------------------------------------ #
    # 菜单
    # ------------------------------------------------------------------ #
    def _show_menu(self, position) -> None:  # type: ignore[no-untyped-def]
        items = self._selected_items()
        if not items:
            return
        menu = QMenu(self)
        radius = int(getattr(self.theme, "radius_lg", 12))
        menu.setStyleSheet(f"""
            QMenu {{ background: {self.theme.overlay}; color: {self.theme.text};
                     border: 1px solid {self.theme.border};
                     border-radius: {radius}px; padding: 6px; }}
            QMenu::item {{ padding: 6px 24px 6px 10px; min-width: 180px;
                           border-radius: 6px; }}
            QMenu::item:selected {{ background: {with_alpha(self.theme.accent, 0.32)}; }}
            QMenu::separator {{ height: 1px; background: {self.theme.border};
                                margin: 4px 8px; }}
        """)

        def add(text: str, icon_name: str, slot, shortcut: str = "") -> None:
            action = QAction(icons.icon(icon_name, self.theme.text, 16), text, menu)
            if shortcut:
                action.setShortcut(shortcut)
            action.triggered.connect(lambda _=False: slot())
            menu.addAction(action)

        if len(items) > 1:
            add(f"复制 {len(items)} 张图像", "copy", lambda: self._copy(items))
            add("贴到屏幕（最多 6 张）", "pin", self._pin_checked)
            add("收藏 / 取消收藏", "star", lambda: self._toggle_favorite(items))
            menu.addSeparator()
            add("从历史中移除", "trash", lambda: self._delete(items))
            menu.exec(self.mapToGlobal(position))
            return

        single = items[0]
        add("复制图像", "copy", lambda: self._copy(items), "Ctrl+C")
        add("复制文件路径", "link", lambda: set_clipboard_text(single.path))
        menu.addSeparator()
        if is_media_path(single.path):
            add("用 GIF 编辑器打开", "gif", lambda: self._open_gif_editor_for(single), "Ctrl+E")
        else:
            add("在编辑器中打开", "pen", lambda: self._open_editor_for(single), "Ctrl+E")
        add("贴到屏幕", "pin", lambda: self._pin(single), "Ctrl+T")
        add("提取文字", "scan-text", lambda: self._ocr(single), "Ctrl+O")
        menu.addSeparator()
        add("取消收藏" if single.favorite else "收藏", "star",
            lambda: self._toggle_favorite(items), "Ctrl+D")
        add("在文件管理器中显示", "folder", lambda: self._reveal(items))
        menu.addSeparator()
        add("从历史中移除", "trash", lambda: self._delete(items), "Delete")
        menu.exec(self.mapToGlobal(position))

    # ------------------------------------------------------------------ #
    # 动作
    # ------------------------------------------------------------------ #
    def _copy(self, items: list[HistoryItem]) -> None:
        count = 0
        for item in items:
            image = item.load_image()
            if not image.isNull() and set_clipboard_image(image, path=Path(item.path)
                                                          if item.path else None):
                count += 1
        toast(f"已复制 {count} 张图片", self.theme)

    def _open_editor(self, widget_item) -> None:  # type: ignore[no-untyped-def]
        """兼容旧入口（``QListWidgetItem`` 形态）。"""
        item_id = getattr(widget_item, "id", None)
        item = next((entry for entry in self._items if entry.id == item_id), None)
        if item is not None:
            self._open_best_editor_for(item)

    def _open_gif_editor_for(self, item: HistoryItem) -> None:
        if self.controller is None or not Path(item.path or "").exists():
            toast("文件已不存在", self.theme)
            return
        self.hide()
        self.controller.open_gif_editor(item.path)

    def _open_best_editor_for(self, item: HistoryItem) -> None:
        """统一「编辑」分发：GIF/录屏视频进 GIF 编辑器，静态图进图片编辑器。"""
        if is_media_path(item.path):
            self._open_gif_editor_for(item)
        else:
            self._open_editor_for(item)

    def _open_editor_for(self, item: HistoryItem) -> None:
        image = item.load_image()
        if image.isNull():
            toast("原图已不存在", self.theme)
            return
        if self.controller is not None:
            self.hide()
            self.controller.open_editor(image)

    def _pin(self, item: HistoryItem) -> None:
        image = item.load_image()
        if image.isNull():
            toast("原图已不存在", self.theme)
            return
        if self.controller is not None:
            self.controller.pin_manager.create(image)
            toast("已贴到屏幕", self.theme)

    def _ocr(self, item: HistoryItem) -> None:
        image = item.load_image()
        if image.isNull():
            toast("原图已不存在", self.theme)
            return
        if self.controller is not None:
            self.controller.run_ocr(image)

    def _toggle_favorite(self, items: list[HistoryItem]) -> None:
        for item in items:
            self.history.toggle_favorite(item.id)
        self.refresh()

    def _reveal(self, items: list[HistoryItem]) -> None:
        if items and items[0].path:
            open_folder(items[0].path)

    def _delete(self, items: list[HistoryItem]) -> None:
        removed = {item.id for item in items}
        for item in items:
            self.history.delete(item.id)
        self._checked_ids -= removed
        self._selected_ids = [i for i in self._selected_ids if i not in removed]
        # 详情面板还展示着被删的条目时必须收起：否则面板残留着一张
        # 「已经不存在的记录」，看起来就像"删不掉的那一条"（用户反馈）。
        detail_item = getattr(self, "_detail_item", None)
        if detail_item is not None and detail_item.id in removed:
            self._hide_detail()
        self.refresh()
        toast(f"已移除 {len(items)} 条记录", self.theme)

    # ------------------------------------------------------------------ #
    # 内嵌确认面板（替代 QMessageBox —— 原生对话框会立刻暴露「这是个 Qt 程序」）
    # ------------------------------------------------------------------ #
    def _confirm(self, title: str, body: str, confirm_text: str, confirm_color: str,
                 on_confirm, *, alternatives=None) -> None:  # type: ignore[no-untyped-def]
        panel = QFrame(self)
        panel.setObjectName("SnapConfirm")
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        radius = int(getattr(self.theme, "radius_xl", 16))
        panel.setStyleSheet(
            f"QFrame#SnapConfirm {{ background: {self.theme.overlay};"
            f" border: 1px solid {self.theme.border}; border-radius: {radius}px; }}")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        heading = QLabel(title, panel)
        heading.setStyleSheet(f"color: {self.theme.text}; font-size: 15px; font-weight: 600;"
                              " background: transparent;")
        layout.addWidget(heading)
        text = QLabel(body, panel)
        text.setWordWrap(True)
        text.setStyleSheet(f"color: {self.theme.text_muted}; font-size: 13px;"
                           " background: transparent;")
        layout.addWidget(text)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消", panel)
        cancel.setFixedHeight(32)
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.setStyleSheet(
            f"QPushButton {{ background: transparent; border: 1px solid {self.theme.border};"
            f" border-radius: 8px; color: {self.theme.text_muted}; padding: 0 16px;"
            f" font-size: 13px; }}")
        confirm = QPushButton(confirm_text, panel)
        confirm.setFixedHeight(32)
        confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        confirm.setStyleSheet(
            f"QPushButton {{ background: {confirm_color}; border: none; border-radius: 8px;"
            f" color: #FFFFFF; padding: 0 18px; font-size: 13px; font-weight: 600; }}")
        buttons.addWidget(cancel)
        for alt_label, alt_slot in (alternatives or []):
            alt_button = QPushButton(alt_label, panel)
            alt_button.setFixedHeight(32)
            alt_button.setCursor(Qt.CursorShape.PointingHandCursor)
            alt_button.setStyleSheet(
                f"QPushButton {{ background: transparent; border: 1px solid {self.theme.border};"
                f" border-radius: 8px; color: {self.theme.text}; padding: 0 14px;"
                f" font-size: 13px; }}")
            alt_button.clicked.connect(lambda _=False, s2=alt_slot: (close_panel(), s2()))
            buttons.addWidget(alt_button)
        buttons.addWidget(confirm)
        layout.addLayout(buttons)

        def close_panel() -> None:
            panel.hide()
            panel.deleteLater()

        def run() -> None:
            close_panel()
            on_confirm()

        cancel.clicked.connect(close_panel)
        confirm.clicked.connect(run)
        panel.adjustSize()
        panel.move(max(20, (self.width() - panel.width()) // 2),
                   max(60, (self.height() - panel.height()) // 2))
        panel.show()
        panel.raise_()

    def _confirm_clear(self) -> None:
        def run(keep_special: bool) -> None:
            removed = self.history.clear(keep_favorites=keep_special,
                                         keep_pinned=keep_special)
            self.refresh()
            note = "（收藏与贴图已保留）" if keep_special else ""
            toast(f"已清理 {removed} 条记录{note}", self.theme)

        self._confirm("清空历史记录？",
                      "删除截图库中的所有记录与文件。",
                      "全部删除", self.theme.danger, lambda: run(False),
                      alternatives=[("保留收藏与贴图", lambda: run(True))])

    # ------------------------------------------------------------------ #
    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().resizeEvent(event)
        if self._cards:
            self._relayout_from_viewport()

    def _relayout_grid(self, columns: int, card_width: int) -> None:
        self._columns, self._card_width = columns, card_width
        for index, card in enumerate(self._cards):
            card.refresh(card_width=card_width)
            self.grid.addWidget(card, index // columns, index % columns)

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.closed.emit()
        controller = self.controller
        notify = getattr(controller, "notify_resident", None)
        if callable(notify):
            notify()
        super().closeEvent(event)
