"""贴图：把截图“钉”在屏幕上（对标 PixPin / Snipaste 的贴图能力）.

特性：始终置顶、无边框、可拖动/缩放/旋转、滚轮缩放、Ctrl+滚轮调透明度、悬停工具条、
右键菜单、鼠标穿透、多张贴图自动吸附对齐、退出后可恢复。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (QAction, QColor, QCursor, QGuiApplication, QImage, QKeyEvent, QPainter,
                           QPen, QTransform, QWheelEvent)
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from ..core.capture import KIND_IMPORT, Capture
from ..core.clipboard import notify, set_clipboard_image, set_clipboard_text
from ..core.config import Settings
from ..core.exporter import ExportOptions, export_image, save_image
from ..core.log import get_logger
from ..core.paths import data_dir
from . import icons
from .theme import Theme, with_alpha
from .widgets.controls import IconButton
from .widgets.toast import toast

log = get_logger(__name__)

__all__ = ["PinWindow", "PinManager"]

_MIN_SCALE = 0.1
_MAX_SCALE = 8.0
_SNAP_DISTANCE = 8


def _tag_screen_scale(image: QImage) -> QImage:
    """给原生抓屏得到的图像打上屏幕缩放比（``devicePixelRatio``）。

    X11 抓屏返回的是设备像素，Qt 的几何是逻辑像素；只有把 dpr 标清楚，贴图/编辑器
    才能算出「100% 显示」到底是多大。Qt 自己 ``grabWindow()`` 拿到的图本来就带 dpr，
    X11 原生路径需要在这里补上。
    """
    if image.isNull() or float(image.devicePixelRatio() or 1.0) != 1.0:
        return image
    screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
    if screen is None:
        return image
    ratio = float(screen.devicePixelRatio() or 1.0)
    if ratio > 1.0:
        image.setDevicePixelRatio(ratio)
    return image


@dataclass
class PinState:
    """可持久化的贴图状态。"""

    path: str = ""
    x: int = 0
    y: int = 0
    scale: float = 1.0
    opacity: int = 100


class PinWindow(QWidget):
    """一张贴图窗口。"""

    closed = Signal(object)
    changed = Signal()

    def __init__(self, image: QImage, settings: Settings, theme: Theme, *,
                 rect: QRect | None = None, history=None, parent: QWidget | None = None,
                 scale: float | None = None, opacity: int | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.theme = theme
        self.history = history
        # RGB32 = 强制不透明：贴图显示的每一个像素都必须与截图一致，
        # 任何 alpha（源头抓帧/剪贴板/编辑器导出）都不允许透出壁纸
        self.image = image.convertToFormat(QImage.Format.Format_RGB32)
        self._scale = max(_MIN_SCALE, min(_MAX_SCALE, (scale if scale is not None
                                                       else self.settings.pin.scale / 100.0)))
        # 默认不透明（100）。restore_state 用覆盖参数恢复单张贴图自己的透明度，
        # 不再反过头污染全局默认（曾导致上一张半透明、之后所有新贴图都半透明）。
        # 透明度已移除：贴图恒为原图不透明（保留参数仅为兼容旧调用签名）
        self._rotation = 0
        self._dragging = False
        self._drag_offset = QPoint()
        self._resizing = False
        self._resize_start = (0, 0, QRect())
        self.hovered = False
        self._buttons: list[IconButton] = []
        self._source_path = ""

        # **绝不能**加 BypassWindowManagerHint：脱离 WM 的窗口堆叠不可控，
        # 在 Plasma 上会被压到桌面/壁纸组件层之下 —— 贴图像蒙了一层纱、
        # 时隐时现（实证：纯红贴图在屏幕上只剩 ~8% 红色）。受 WM 管理的
        # Tool + StaysOnTop 窗口永远位于桌面层之上，且不会出现在任务栏。
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        if self.settings.pin.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        from . import icons as _icons
        _icons.apply_window_icon(self)
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        # **绝不能**开 WA_TranslucentBackground：半透明 ARGB 窗口的合成
        # 路径在某些 KWin/NVIDIA 组合下不可靠（实测整窗内容无法上屏，
        # 用户看到的是半透明混合壁纸的"蒙纱"效果）。贴图恒为原图不透明，
        # 不需要任何透明能力。
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.SizeAllCursor)

        self._build_buttons()
        self._apply_size()
        if rect is not None and rect.isValid():
            # 新截图用原选区定位，避免按鼠标所在屏幕缩放或挪动跨屏选区。
            self.move(rect.topLeft())
        else:
            self._fit_scale_to_screen()
            if rect is not None:  # 恢复历史贴图时只有位置，屏幕布局可能已变化
                self.move(rect.topLeft())
            else:
                cursor = QCursor.pos()
                self.move(cursor.x() - self.width() // 2, cursor.y() - self.height() // 2)
            self._clamp_to_screen()
        # 鼠标穿透是**每张贴图自己的会话内开关**（右键菜单切换），
        # 不再读取全局配置：一旦持久化，之后所有新贴图都穿透，
        # 点击落到下层窗口 —— 用户看到的就是"贴图像透明了、点什么都没反应"。

    def _clamp_to_screen(self) -> None:
        """保证贴图至少有一部分在屏幕内，不会被移到看不见的地方。"""
        screen = QGuiApplication.screenAt(self.pos()) or QGuiApplication.screenAt(QCursor.pos()) \
            or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        x = max(area.x() - self.width() // 3,
                min(self.x(), area.x() + area.width() - self.width() // 3))
        y = max(area.y(), min(self.y(), area.y() + area.height() - 32))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    # ------------------------------------------------------------------ #
    def _build_buttons(self) -> None:
        specs = [
            ("copy", "复制到剪贴板", self.copy),
            ("save", "保存为图片", self.save),
            ("scan-text", "提取文字", self.ocr),
            ("pen", "在编辑器中打开", self.edit),
            ("pin", "鼠标穿透", self._toggle_click_through),
            ("close", "关闭贴图 (Esc)", self.close),
        ]
        for icon_name, tooltip, slot in specs:
            button = IconButton(icon_name, self.theme, tooltip=tooltip, size=14, parent=self)
            button.clicked.connect(lambda _=False, s=slot: s())
            button.setVisible(False)
            self._buttons.append(button)

    def _apply_size(self) -> None:
        """按「逻辑像素」确定贴图窗口大小。

        X11 原生抓屏给的是**设备像素**（比如 1920×1026），而 Qt 的窗口尺寸是**逻辑
        像素**。在 1.5× 缩放的屏幕上，如果把 1920 直接当逻辑宽度，窗口会变成
        2880×1539 设备像素 —— 比整块屏幕（1920×1080）还大，用户看到的现象是
        「一贴图就占满屏、拖不动也看不全」。实测就是这么溢出的。

        所以这里用图像自带的 ``devicePixelRatio`` 换算回逻辑尺寸：
        贴图 100% 时与用户截到的画面**视觉等大**。
        """
        ratio = float(self.image.devicePixelRatio() or 1.0)
        base_width = self.image.width() / ratio
        base_height = self.image.height() / ratio
        width = max(24, int(base_width * self._scale))
        height = max(24, int(base_height * self._scale))
        self.resize(width, height)
        self._layout_buttons()

    def _fit_scale_to_screen(self) -> None:
        """初始尺寸超过屏幕可用区域时按比例缩小（贴图必须完整可见）。"""
        ratio = float(self.image.devicePixelRatio() or 1.0)
        base_width = self.image.width() / ratio
        base_height = self.image.height() / ratio
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is None or base_width <= 0 or base_height <= 0:
            return
        area = screen.availableGeometry()
        factor = min(1.0, area.width() * 0.92 / base_width, area.height() * 0.92 / base_height)
        if factor < 1.0:
            self._scale = max(_MIN_SCALE, self._scale * factor)
            self._apply_size()
            log.info("贴图原始尺寸 %.0f×%.0f 超出屏幕，自动缩放到 %.0f%%",
                     base_width, base_height, self._scale * 100)

    def _layout_buttons(self) -> None:
        size = 22
        gap = 4
        total = len(self._buttons) * (size + gap) - gap
        x = max(4, self.width() - total - 6)
        y = 6
        for button in self._buttons:
            button.setFixedSize(size, size)
            button.move(x, y)
            x += size + gap

    # ------------------------------------------------------------------ #
    # 绘制
    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        # 半透明窗口移除后，"阴影环"只能画在图像自身边缘上（糊边），
        # 因此仅在不裁剪图像的前提下省略阴影 —— 边框（1px 白线）仍然保留
        # 由 self.settings.pin.border / hover 控制在下方绘制。

        target = QRectF(self.rect())
        painter.save()
        if self._rotation:
            painter.translate(target.center())
            painter.rotate(self._rotation)
            painter.translate(-target.center())
        painter.drawImage(target, self.image)
        painter.restore()

        if self.settings.pin.border or self.hovered:
            color = QColor(self.theme.accent) if self.hovered else QColor(with_alpha("#FFFFFF", 0.35))
            painter.setPen(QPen(color, 2 if self.hovered else 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rect)

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = True
        for button in self._buttons:
            button.setVisible(True)
        manager = getattr(self, "_manager", None)
        if manager is not None:
            manager.set_hovered(self)
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = False
        for button in self._buttons:
            button.setVisible(False)
        manager = getattr(self, "_manager", None)
        if manager is not None and manager.hovered() is self:
            manager.set_hovered(None)
        self.update()

    # ------------------------------------------------------------------ #
    # 交互
    # ------------------------------------------------------------------ #
    #: 单击（位移小于该值）视为「点击」→ 打开编辑器；按住拖动仍是移动贴图
    _CLICK_THRESHOLD_PX = 6.0

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            if self._near_edge(event.position().toPoint()):
                self._resizing = True
                self._resize_start = (event.globalPosition().x(), event.globalPosition().y(),
                                      QRect(self.geometry()))
            else:
                self._dragging = True
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        position = event.position().toPoint()
        if self._dragging:
            target = event.globalPosition().toPoint() - self._drag_offset
            self.move(target)
            self._snap_to_neighbours()
            event.accept()
            return
        if self._resizing:
            start_x, start_y, geometry = self._resize_start
            dx = event.globalPosition().x() - start_x
            ratio = self.image.width() / max(1, self.image.height())
            width = max(24, int(geometry.width() + dx))
            height = max(24, int(width / ratio))
            self._scale = max(_MIN_SCALE, min(_MAX_SCALE, width / self.image.width()))
            self.resize(width, height)
            self._layout_buttons()
            self.changed.emit()
            event.accept()
            return
        if self._near_edge(position):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        else:
            self.setCursor(Qt.CursorShape.SizeAllCursor)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        resizing = self._resizing
        press_global = getattr(self, "_press_global", None)
        moved = 0.0
        if press_global is not None:
            delta = event.globalPosition().toPoint() - press_global
            moved = (delta.x() ** 2 + delta.y() ** 2) ** 0.5
        self._dragging = False
        self._resizing = False
        self._press_global = None
        self.changed.emit()
        # **单击进入编辑**（与截图一致的编辑器）：按住拖动是移动、
        # 边缘拖动是缩放，都不算单击。这是 Snipaste 式贴图的核心交互。
        if (event.button() == Qt.MouseButton.LeftButton
                and not resizing and moved <= self._CLICK_THRESHOLD_PX):
            self.edit()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            # Ctrl+滚轮以前是调透明度；透明度已按需求移除（贴图恒为原图），
            # 保持与普通滚轮一致的缩放行为
            self.zoom_at(1.1 if delta > 0 else 1 / 1.1, event.position().toPoint())
        elif event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self._rotation = (self._rotation + (5 if delta > 0 else -5)) % 360
            self.update()
        else:
            factor = 1.1 if delta > 0 else 1 / 1.1
            self.zoom_at(factor, event.position().toPoint())
        event.accept()

    def zoom_at(self, factor: float, anchor: QPoint) -> None:
        """以鼠标位置为锚点缩放（保持锚点下的像素不动）。"""
        old_scale = self._scale
        new_scale = max(_MIN_SCALE, min(_MAX_SCALE, old_scale * factor))
        if abs(new_scale - old_scale) < 1e-6:
            return
        ratio = new_scale / old_scale
        self._scale = new_scale
        global_anchor = self.mapToGlobal(anchor)
        self._apply_size()
        new_local = self.mapFromGlobal(global_anchor)
        offset = QPoint(int((new_local.x() - anchor.x()) * ratio), int((new_local.y() - anchor.y()) * ratio))
        self.move(self.pos() + offset)
        self.changed.emit()

    def _near_edge(self, position: QPoint) -> bool:
        margin = 8
        return (position.x() > self.width() - margin and position.y() > self.height() - margin)

    def _snap_to_neighbours(self) -> None:
        """靠近其它贴图或屏幕边缘时自动吸附对齐。"""
        if not self.settings.pin.group_pins:
            return
        manager = getattr(self, "_manager", None)
        if manager is None:
            return
        geometry = self.geometry()
        best: tuple[int, int, int] | None = None
        for other in manager.windows:
            if other is self or not other.isVisible():
                continue
            target = other.geometry()
            for axis, (a, b, size) in enumerate((
                (geometry.left(), target.left(), "x"),
                (geometry.right(), target.right(), "x"),
                (geometry.top(), target.top(), "y"),
                (geometry.bottom(), target.bottom(), "y"),
            )):
                distance = abs(a - b)
                if distance <= _SNAP_DISTANCE and (best is None or distance < best[2]):
                    best = (axis // 2, b - a, distance)
        screen = QGuiApplication.screenAt(self.frameGeometry().center())
        if screen is not None:
            available = screen.availableGeometry()
            for edge, value in ((0, available.left() - geometry.left()),
                                (0, available.right() - geometry.right()),
                                (1, available.top() - geometry.top()),
                                (1, available.bottom() - geometry.bottom())):
                if abs(value) <= _SNAP_DISTANCE and (best is None or abs(value) < best[2]):
                    best = (edge, value, abs(value))
        if best is not None:
            axis, delta, _ = best
            self.move(self.x() + (delta if axis == 0 else 0),
                      self.y() + (delta if axis == 1 else 0))

    # ------------------------------------------------------------------ #
    # 菜单与动作
    # ------------------------------------------------------------------ #
    def contextMenuEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{ background: {self.theme.overlay}; color: {self.theme.text};
                     border: 1px solid {self.theme.border}; border-radius: 8px; padding: 6px; }}
            QMenu::item {{ padding: 5px 22px 5px 10px; border-radius: 5px; }}
            QMenu::item:selected {{ background: {with_alpha(self.theme.accent, 0.32)}; }}
            QMenu::separator {{ height: 1px; background: {self.theme.border}; margin: 4px 8px; }}
        """)

        def add(text: str, icon_name: str, slot, *, checkable: bool = False,  # type: ignore[no-untyped-def]
                checked: bool = False) -> QAction:
            action = QAction(icons.icon(icon_name, self.theme.text, 16), text, menu)
            action.setCheckable(checkable)
            action.setChecked(checked)
            action.triggered.connect(lambda _=False, s=slot: s())
            menu.addAction(action)
            return action

        add("复制图像", "copy", self.copy)
        add("复制图像路径", "link", self.copy_path)
        add("保存为图片…", "save", self.save)
        menu.addSeparator()
        add("提取文字 (OCR)", "scan-text", self.ocr)
        add("在编辑器中打开", "pen", self.edit)
        menu.addSeparator()
        zoom_menu = menu.addMenu(icons.icon("zoom-in", self.theme.text, 16), "缩放")
        for label, value in (("50%", 0.5), ("75%", 0.75), ("100%", 1.0), ("150%", 1.5),
                             ("200%", 2.0), ("适应内容", 1.0)):
            action = QAction(label, zoom_menu)
            action.triggered.connect(lambda _=False, v=value: self.set_scale(v))
            zoom_menu.addAction(action)
        rotate_menu = menu.addMenu(icons.icon("rotate", self.theme.text, 16), "旋转 / 翻转")
        for label, degrees in (("顺时针 90°", 90), ("逆时针 90°", -90), ("180°", 180)):
            action = QAction(label, rotate_menu)
            action.triggered.connect(lambda _=False, d=degrees: self.rotate(d))
            rotate_menu.addAction(action)
        flip_h = QAction("水平翻转", rotate_menu)
        flip_h.triggered.connect(lambda: self.flip(True))
        flip_v = QAction("垂直翻转", rotate_menu)
        flip_v.triggered.connect(lambda: self.flip(False))
        rotate_menu.addActions([flip_h, flip_v])

        add("鼠标穿透", "pin", self._toggle_click_through, checkable=True,
            checked=getattr(self, "_click_through", False))
        add("置顶显示", "upload", self._raise_top)
        menu.addSeparator()
        add("关闭贴图", "close", self.close)
        menu.addSeparator()
        add("关闭全部贴图", "trash", self._close_all)
        menu.exec(event.globalPos())

    def _toggle_click_through(self) -> None:
        self.set_click_through(not getattr(self, "_click_through", False))

    def set_click_through(self, enabled: bool) -> None:
        # 刻意**不**写回 settings：穿透是单张贴图的会话内开关。
        # 曾经持久化成全局默认，之后每张新贴图都穿透，
        # 用户视角是"贴图全透明、点哪都没反应、也没法关闭"。
        self._click_through = enabled
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enabled)
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, enabled)
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, enabled)
        self.show()  # 修改窗口标志后需要重新显示
        message = ("贴图已开启鼠标穿透（可在托盘菜单“贴图管理”中恢复）" if enabled
                   else "贴图已恢复鼠标交互")
        toast(message, self.theme)

    def _raise_top(self) -> None:
        self.raise_()
        self.activateWindow()

    def _close_all(self) -> None:
        manager = getattr(self, "_manager", None)
        if manager is not None:
            manager.close_all()
        else:
            self.close()

    def set_scale(self, scale: float) -> None:
        self._scale = max(_MIN_SCALE, min(_MAX_SCALE, scale))
        self._apply_size()
        self.changed.emit()

    def rotate(self, degrees: int) -> None:
        self._rotation = (self._rotation + degrees) % 360
        self.update()

    def flip(self, horizontal: bool) -> None:
        self.image = self.image.mirrored(horizontal, not horizontal)
        self.update()
        self.changed.emit()

    def copy(self) -> None:
        if set_clipboard_image(self.image):
            toast("贴图已复制", self.theme)
        self._record("copy")

    def copy_path(self) -> None:
        if self._source_path:
            set_clipboard_text(self._source_path)
            toast("路径已复制", self.theme)

    def save(self) -> None:
        options = ExportOptions(format=self.settings.save.format,
                                quality=self.settings.save.jpeg_quality,
                                copy_to_clipboard=False)
        path = export_image(self.image, options, self.settings)
        if path:
            self._source_path = str(path)
            self._record("save", path=str(path))
            toast(f"已保存：{path.name}", self.theme)

    def ocr(self) -> None:
        controller = getattr(self, "_controller", None)
        if controller is not None:
            controller.request_ocr(self.image)

    def edit(self) -> None:
        """单击贴图进入编辑（与截图一致的编辑器）。贴图本身保留。"""
        controller = getattr(self, "_controller", None)
        handler = getattr(controller, "request_edit", None)
        if handler is not None:
            handler(self.image)
        else:
            toast("编辑器不可用", self.theme)

    def _record(self, action: str, *, path: str = "") -> None:
        if self.history is None:
            return
        try:
            self.history.add(self.image, kind="pin", action=action, source_path=path)
        except Exception as exc:  # noqa: BLE001
            log.debug("贴图历史写入失败：%s", exc)

    # ------------------------------------------------------------------ #
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        if key == Qt.Key.Key_Escape:
            self.close()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            deltas = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0),
                      Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step)}
            dx, dy = deltas[key]
            self.move(self.x() + dx, self.y() + dy)
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.set_scale(self._scale * 1.1)
        elif key == Qt.Key.Key_Minus:
            self.set_scale(self._scale / 1.1)
        elif key == Qt.Key.Key_0:
            self.set_scale(1.0)
        elif key == Qt.Key.Key_C and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.copy()
        elif key == Qt.Key.Key_S and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.save()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if self.settings.pin.auto_save and self.history is not None:
            try:
                self.history.add(self.image, kind="pin", action="close")
            except Exception:  # noqa: BLE001
                pass
        self.closed.emit(self)
        super().closeEvent(event)

    def state(self) -> PinState:
        # opacity 恒为 100：贴图已按需求移除透明度（历史文件里的旧值会被忽略）
        return PinState(x=self.x(), y=self.y(), scale=self._scale, opacity=100,
                        path=self._source_path)


class PinManager:
    """管理所有贴图：创建、恢复、批量关闭、穿透开关、持久化。"""

    def __init__(self, settings: Settings, theme: Theme, *, history=None,
                 controller=None) -> None:
        self.settings = settings
        self.theme = theme
        self.history = history
        self.controller = controller
        self.windows: list[PinWindow] = []
        self._state_path = data_dir() / "pins.json"
        self._hovered: PinWindow | None = None

    # ---- 悬停与 Esc（鼠标悬停在贴图上时按 Esc 关闭它）----
    def hovered(self) -> "PinWindow | None":
        return self._hovered

    def set_hovered(self, window: "PinWindow | None") -> None:
        """鼠标进入/离开贴图时由 PinWindow 调用。

        悬停期间向 X11 **动态抓取全局 Esc**：无论当前焦点在哪个窗口，
        Esc 都会送达我们并关闭悬停中的贴图；离开贴图立即解除抓取，
        不影响其它场景的 Esc。抓取不可用（非 X11）时静默降级 ——
        此时 Esc 在贴图持焦点时仍然有效（keyPressEvent）。
        """
        self._hovered = window
        grabber = getattr(self.controller, "set_pin_esc_grab", None)
        if grabber is None:
            return
        try:
            grabber(window is not None)
        except Exception as exc:  # noqa: BLE001 - 抓取失败不影响贴图使用
            log.debug("Esc 动态抓取失败：%s", exc)

    def close_hovered(self) -> None:
        """关闭当前悬停的贴图（可能从热键线程调用，用排队方式切回 GUI 线程）。"""
        window = self._hovered
        if window is None:
            return
        from PySide6.QtCore import QMetaObject, Qt

        QMetaObject.invokeMethod(window, "close",
                                 Qt.ConnectionType.QueuedConnection)

    # ------------------------------------------------------------------ #
    def create_capture(self, capture: Capture, *, image: QImage | None = None) -> PinWindow:
        """将原生像素选区转换为 Qt 桌面坐标，编辑后的图片也沿用截图锚点。"""
        source = capture.image if image is None else image
        if capture.kind == KIND_IMPORT or not capture.qrect().isValid():
            return self.create(source)

        x, y, width, height = capture.rect
        monitor = capture.monitor
        ratio = monitor.scale if monitor else float(source.devicePixelRatio())
        if monitor:
            # 只有屏内偏移需要缩放，副屏原点可能为负。
            x = monitor.logical_x + round((x - monitor.x) / ratio)
            y = monitor.logical_y + round((y - monitor.y) / ratio)
        if self.settings.frame.enabled and source.width() > width and source.height() > height:
            from ..core.decorate import frame_content_offset

            dx, dy = frame_content_offset(self.settings.frame)
            x -= round(dx / ratio)
            y -= round(dy / ratio)
        pinned = QImage(source)
        pinned.setDevicePixelRatio(ratio)
        return self.create(pinned, rect=QRect(x, y, max(1, round(width / ratio)),
                                              max(1, round(height / ratio))))

    def create(self, image: QImage, *, rect: QRect | None = None,
               scale: float | None = None, opacity: int | None = None) -> PinWindow:
        if rect is None or not rect.isValid():
            image = _tag_screen_scale(image)
        window = PinWindow(image, self.settings, self.theme, rect=rect,
                           history=self.history, scale=scale, opacity=opacity)
        window._manager = self  # noqa: SLF001 - 贴图需要访问同组窗口做吸附
        window._controller = self.controller  # noqa: SLF001
        window.closed.connect(self._on_closed)
        window.changed.connect(self.save_state)
        self.windows.append(window)
        window.show()
        window.raise_()
        window.activateWindow()
        self.save_state()
        return window

    def _on_closed(self, window: PinWindow) -> None:
        if window in self.windows:
            self.windows.remove(window)
        window.deleteLater()
        self.save_state()

    def close_all(self) -> int:
        count = len(self.windows)
        for window in list(self.windows):
            window.close()
        return count

    def count(self) -> int:
        return len(self.windows)

    def set_click_through_all(self, enabled: bool) -> None:
        # 只影响当前存活贴图，不落盘为全局默认（教训见 PinWindow.set_click_through）
        for window in self.windows:
            window.set_click_through(enabled)

    def show_all(self) -> None:
        for window in self.windows:
            window.show()
            window.raise_()

    # ------------------------------------------------------------------ #
    def save_state(self) -> None:
        if not self.settings.pin.remember_transform:
            return
        try:
            payload = []
            for window in self.windows:
                state = window.state()
                if not state.path:
                    continue
                payload.append({"path": state.path, "x": state.x, "y": state.y,
                                "scale": state.scale, "opacity": state.opacity})
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
        except OSError as exc:
            log.debug("保存贴图状态失败：%s", exc)

    def restore_state(self) -> int:
        """启动时恢复上次未关闭的贴图（需图片文件仍存在）。"""
        if not self.settings.pin.remember_transform or not self._state_path.exists():
            return 0
        try:
            payload = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        restored = 0
        for entry in payload if isinstance(payload, list) else []:
            path = Path(str(entry.get("path", "")))
            if not path.exists():
                continue
            image = QImage(str(path))
            if image.isNull():
                continue
            window = self.create(image, rect=QRect(int(entry.get("x", 0)), int(entry.get("y", 0)), 0, 0),
                                 scale=float(entry.get("scale", 1.0)),
                                 opacity=int(entry.get("opacity", 100)))
            window._source_path = str(path)  # noqa: SLF001
            restored += 1
        log.info("恢复了 %d 张贴图", restored)
        return restored

    def clear_state(self) -> None:
        try:
            if self._state_path.exists():
                self._state_path.unlink()
        except OSError:
            pass
