"""全屏截图遮罩：区域选择 + 窗口识别 + 放大镜 + 就地标注.

架构：
* :class:`CaptureOverlay` —— 会话控制器，持有冻结底图、选区、标注、撤销栈等全部状态；
* :class:`OverlayWindow` —— **每块显示器一个**遮罩窗口，只负责绘制与把输入换算成图像坐标。

坐标系统一为「冻结底图的像素坐标 = 虚拟桌面原生像素」，覆盖层通过
``QPainter.translate/scale`` 变换后在图像坐标里绘制，避免到处手写换算。
"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import (QPoint, QPointF, QRect, QRectF, QSizeF, Qt, QTimer,
                            Signal)
from PySide6.QtGui import (QBrush, QColor, QCursor, QFont, QFontMetrics, QImage,
                           QKeyEvent, QLinearGradient, QPainter, QPainterPath, QPen, QRegion)
from PySide6.QtWidgets import QWidget

from ...core.annotate import Shape, ShapeRenderer, Style, apply_shapes, normalize_rect
from ...core.capture import Capture, CaptureManager, Monitor
from ...core.config import Settings
from ...core.decorate import apply_frame, frame_decor_rect
from ...core.log import get_logger
from ..theme import Theme
from .toolbar import CaptureToolbar

if TYPE_CHECKING:  # 仅为注解服务（运行时按需惰性导入，保持启动零成本）
    from ..widgets.text_input import TextInputPopup

log = get_logger(__name__)

__all__ = ["CaptureOverlay", "CaptureMode"]

# 抓取模式
class CaptureMode:
    REGION = "region"
    WINDOW = "window"
    FULL = "full"
    MONITOR = "monitor"
    REPEAT = "repeat"
    DELAY = "delay"


_HANDLE_SIZE = 8          # 手柄边长（逻辑像素）
_HANDLE_HIT = 12          # 手柄命中半径（逻辑像素）
_MIN_SELECTION = 2        # 最小选区（图像像素）
_MAGNIFIER_INFO_HEIGHT = 34.0
_MAGNIFIER_CELLS = (17, 11)   # 放大镜显示的源像素格数（奇数，便于中心对齐）

#: 支持「两次点击式」（click-move-click）绘制的工具。
#:
#: 这些工具的形状由**两个点**决定（起点、终点），因此「先点落点、再点终点」
#: 与「按住拖」是等价的手感。画笔/荧光笔是连续笔迹、序号/文字是单击落点，
#: 都不参与（拖拽才是它们的唯一手势）。
_ANCHOR_TOOLS = frozenset({
    "rect", "ellipse", "line", "arrow", "redact", "mosaic", "blur", "frosted", "gel", "spotlight",
})

#: 判定「形状是否太退化、不该提交」的最小尺寸（图像像素）。
#: 与 :meth:`CaptureOverlay._shape_is_valid` 共用，保证「按住拖」与「两次点击」
#: 两条路径对「有效」的判断完全一致。
_MIN_SHAPE_EXTENT = 3.0

#: 选区确认（Enter / 双击）允许的默认动作白名单（:attr:`default_action`）。
_CONFIRM_ACTIONS = frozenset({"copy", "save", "editor", "pin", "ocr", "scroll", "record"})

#: 动作 → 提示语文案（让「Enter 完成」这类提示与真实默认动作一致）
_ACTION_LABELS = {
    "copy": "复制", "save": "保存", "editor": "编辑", "pin": "贴图",
    "ocr": "OCR 取字", "scroll": "长截图", "record": "录屏",
}


class OverlayWindow(QWidget):
    """单块显示器上的遮罩层。"""

    def __init__(self, overlay: "CaptureOverlay", monitor: Monitor) -> None:
        super().__init__(None)
        self.overlay = overlay
        self.monitor = monitor
        self.dpr = float(monitor.scale or 1.0)
        # 本窗口覆盖的图像坐标偏移（图像原点 = 虚拟桌面原点）
        self.ox = monitor.x - overlay.virtual[0]
        self.oy = monitor.y - overlay.virtual[1]

        # 关键：必须绕过窗口管理器（override-redirect）。
        # 否则 KWin 会按屏幕的“可用区域”压缩窗口 —— 实测每块屏底部会少 54px
        # （正好是任务栏高度），导致任务栏那一条不在遮罩范围内：用户拖选区时
        # 点到的是任务栏本身，永远选不到它，也就会出现“任务栏内容截不到”。
        # 焦点不依赖 WM：控制器用 XSetInputFocus 直接抢键盘焦点（见 _grab_keyboard_focus）。
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.BypassWindowManagerHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(monitor.logical_x, monitor.logical_y,
                         monitor.logical_width, monitor.logical_height)
        self.setWindowTitle("SnapForge 截图")
        from .. import icons as _icons

        _icons.apply_window_icon(self)
        self._cursor_local = QPointF(monitor.logical_width / 2, monitor.logical_height / 2)
        log.debug(
            "遮罩窗口 #%d %s: 逻辑=%s 原生偏移=(%d,%d) dpr=%.2f",
            monitor.index, monitor.name,
            (monitor.logical_x, monitor.logical_y, monitor.logical_width, monitor.logical_height),
            self.ox, self.oy, self.dpr,
        )

    # ------------------------------------------------------------------ #
    # 坐标换算
    # ------------------------------------------------------------------ #
    def to_image(self, point: QPointF) -> QPointF:
        return QPointF(self.ox + point.x() * self.dpr, self.oy + point.y() * self.dpr)

    def from_image(self, point: QPointF) -> QPointF:
        return QPointF((point.x() - self.ox) / self.dpr, (point.y() - self.oy) / self.dpr)

    def image_rect_local(self, rect: QRectF) -> QRectF:
        top_left = self.from_image(rect.topLeft())
        return QRectF(top_left, QSizeF(rect.width() / self.dpr, rect.height() / self.dpr))

    # ------------------------------------------------------------------ #
    # 绘制
    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        overlay = self.overlay
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

        # ---- 1) 图像坐标层：底图 / 遮罩 / 标注 ----
        painter.save()
        painter.translate(-self.ox / self.dpr, -self.oy / self.dpr)
        painter.scale(1.0 / self.dpr, 1.0 / self.dpr)

        # 只把**脏区域**对应的那部分底图 blit 出去。
        # 局部重绘时 Qt 虽然会裁剪，但 drawImage(0, 0, 全图) 仍要把整张 1920×1080
        # 过一遍缩放/裁剪管线；直接给出源矩形可以省掉这部分（实测 10.0ms → 3.2ms，
        # 加上这里的源矩形裁剪还能再降）。坐标已在上面的变换里，所以目标矩形与源
        # 矩形同为图像坐标。
        dirty = QRectF(event.rect())
        src = QRectF(dirty.x() * self.dpr + self.ox, dirty.y() * self.dpr + self.oy,
                     dirty.width() * self.dpr, dirty.height() * self.dpr)
        src = src.intersected(QRectF(overlay.frozen.rect()))
        if not src.isEmpty():
            painter.drawImage(src, overlay.frozen, src)

        selection = overlay.selection
        dim = overlay.dim_alpha
        frame = overlay.settings.frame
        frame_on = bool(frame.enabled) and selection is not None
        if selection is not None and dim > 0:
            path = QPainterPath()
            path.addRect(QRectF(overlay.frozen.rect()))
            # 美化开启时「挖空」要扩到外框（含阴影占位），否则背景那一圈
            # 会被压暗、预览与导出结果对不上。
            hole = QPainterPath()
            hole.addRect(frame_decor_rect(selection, frame) if frame_on else selection)
            painter.fillPath(path.subtracted(hole), QColor(0, 0, 0, dim))
        elif selection is None and dim > 0:
            painter.fillRect(QRectF(overlay.frozen.rect()), QColor(0, 0, 0, min(dim, 70)))

        if frame_on:
            self._draw_decor(painter, selection)

        if overlay.shapes or overlay.active_shape:
            renderer = overlay.renderer
            renderer.source = overlay.frozen
            if frame_on:
                # 导出时标注被圆角裁进内容区，预览必须同样裁，保证所见=所得
                radius = float(frame.radius)
                if radius > 0:
                    clip = QPainterPath()
                    clip.addRoundedRect(selection, radius, radius)
                    painter.setClipPath(clip)
            renderer.draw_all(painter, overlay.shapes)
            if overlay.active_shape is not None:
                renderer.draw(painter, overlay.active_shape)
        painter.restore()

        # ---- 2) 屏幕坐标层：装饰 ----
        if selection is None:
            hover = overlay.hover_window
            if hover is not None:
                self._draw_window_highlight(painter, hover)
            self._draw_crosshair(painter)
        else:
            self._draw_selection(painter, selection)
            if overlay.hover_window is not None and not overlay.shapes and overlay.active_shape is None:
                self._draw_window_highlight(painter, overlay.hover_window, subtle=True)
            self._draw_shape_selection(painter)

        self._draw_magnifier(painter)
        self._draw_hint(painter)

    # ---- 装饰元素 ---- #
    def _draw_crosshair(self, painter: QPainter) -> None:
        overlay = self.overlay
        if not overlay.show_crosshair:
            return
        cursor_image = overlay.cursor_image_pos
        if cursor_image is None:
            return
        local = self.from_image(QPointF(*cursor_image))
        width, height = self.width(), self.height()
        # 只有光标坐标落在本屏幕范围内才画对应的线，从而在跨屏时形成连续十字线
        pen = QPen(QColor(255, 255, 255, 150))
        pen.setWidth(1)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        if 0 <= local.y() <= height:
            painter.drawLine(QPointF(0, local.y()), QPointF(width, local.y()))
        if 0 <= local.x() <= width:
            painter.drawLine(QPointF(local.x(), 0), QPointF(local.x(), height))

    def _draw_window_highlight(self, painter: QPainter, window, *, subtle: bool = False) -> None:
        rect = self.image_rect_local(QRectF(window.x, window.y, window.width, window.height))
        if rect.isEmpty():
            return
        accent = QColor(self.overlay.theme.accent)
        pen = QPen(accent, 2 if not subtle else 1)
        if subtle:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(QBrush(QColor(accent.red(), accent.green(), accent.blue(), 26 if not subtle else 12)))
        painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 4, 4)
        if subtle:
            return
        label = f"{window.label()[:60]}  ·  {window.width}×{window.height}"
        self._draw_badge(painter, rect, label)

    def _draw_selection(self, painter: QPainter, selection: QRectF) -> None:
        overlay = self.overlay
        rect = self.image_rect_local(selection)
        accent = QColor(overlay.theme.accent)

        painter.setPen(QPen(accent, 1.4))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)

        # 三分构图辅助线
        if rect.width() > 60 and rect.height() > 60:
            guide = QPen(QColor(255, 255, 255, 46), 1, Qt.PenStyle.DashLine)
            painter.setPen(guide)
            for ratio in (1 / 3, 2 / 3):
                x = rect.left() + rect.width() * ratio
                y = rect.top() + rect.height() * ratio
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))

        # 尺寸 / 位置徽标
        badge = f"{int(selection.width())} × {int(selection.height())}"
        self._draw_badge(painter, rect, badge, inside=True)

        # 缩放手柄
        if overlay.tool is None:
            painter.setPen(QPen(accent, 1.2))
            painter.setBrush(QBrush(QColor("#FFFFFF")))
            for point in overlay.selection_handles():
                local = self.from_image(point)
                if not self._in_window(local):
                    continue
                painter.drawEllipse(local, _HANDLE_SIZE / 2, _HANDLE_SIZE / 2)

    def _draw_decor(self, painter: QPainter, selection: QRectF) -> None:
        """在选区四周就地绘制美化外框预览（阴影 → 背景 → 圆角内容 → 边框）。

        分层顺序与 :func:`snapforge.core.decorate.apply_frame` 严格一致，
        保证「遮罩里看到的」与「复制/保存得到的」像素一致。
        """
        overlay = self.overlay
        frame = overlay.settings.frame
        radius = float(max(0, int(frame.radius)))

        # ---- 1) 阴影：从外框矩形逐步外扩的半透明圆角矩形（预览降步数提帧率，
        #         导出走 apply_frame 的全精度实现，视觉差异可忽略）----
        decor = frame_decor_rect(selection, frame)
        shadow = max(0, int(frame.shadow))
        if shadow > 0:
            steps = max(6, min(shadow, 24))
            base_alpha = max(0.0, min(1.0, frame.shadow_opacity / 100.0))
            painter.save()
            painter.setPen(Qt.PenStyle.NoPen)
            for index in range(steps, 0, -1):
                spread = shadow * index / steps
                alpha = int(255 * base_alpha * (1 - index / steps) ** 0.9 * (1.6 / steps) * 8)
                alpha = max(0, min(255, alpha))
                if alpha == 0:
                    continue
                painter.setBrush(QColor(0, 0, 0, alpha))
                rect = decor.adjusted(-spread, -spread, spread, spread)
                painter.drawRoundedRect(rect, radius + spread * 0.6, radius + spread * 0.6)
            painter.restore()

        # ---- 2) 背景（透明 = 什么都不画）----
        mode = (frame.background or "solid").lower()
        painter.save()
        if mode == "solid":
            painter.fillRect(decor, QColor(frame.background_color))
        elif mode == "gradient":
            gradient = QLinearGradient(decor.topLeft(), decor.bottomRight())
            gradient.setColorAt(0.0, QColor(frame.gradient_from))
            gradient.setColorAt(1.0, QColor(frame.gradient_to))
            painter.fillRect(decor, QBrush(gradient))
        elif mode == "blur":
            blurred = overlay._blur_background(selection)
            if blurred is not None:
                painter.drawImage(decor, blurred)

        # ---- 3) 内容重绘（盖回背景之上）+ 圆角裁剪 + 边框 ----
        if radius > 0:
            clip = QPainterPath()
            clip.addRoundedRect(selection, radius, radius)
            painter.setClipPath(clip)
        painter.drawImage(selection, overlay.frozen, selection)
        if int(frame.border_width) > 0:
            stroke = QColor(frame.border_color)
            stroke.setAlpha(max(0, min(255, int(frame.border_opacity * 255 / 100))))
            width = float(frame.border_width)
            painter.setPen(QPen(stroke, width))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            inset = width / 2
            painter.drawRect(selection.adjusted(inset, inset, -inset, -inset))
        painter.restore()

    def _draw_shape_selection(self, painter: QPainter) -> None:
        shape = self.overlay.selected_shape
        if shape is None:
            return
        rect = self.image_rect_local(shape.bbox())
        accent = QColor(self.overlay.theme.accent)
        pen = QPen(accent, 1, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.setPen(QPen(accent, 1.2))
        for point in shape.handles():
            local = self.from_image(point)
            if self._in_window(local):
                painter.drawEllipse(local, _HANDLE_SIZE / 2, _HANDLE_SIZE / 2)

    def _draw_badge(self, painter: QPainter, rect: QRectF, text: str, *, inside: bool = False) -> None:
        font = QFont(self.overlay.theme.font_family or "sans-serif")
        font.setPointSizeF(9.5)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(text) + 16
        height = metrics.height() + 8
        if inside:
            x = rect.left()
            y = rect.top() - height - 6
            if y < 0:
                y = rect.top() + 6
        else:
            x = rect.left()
            y = rect.top() - height - 6
            if y < 0:
                y = rect.top() + 4
        badge = QRectF(x, y, width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(12, 12, 16, 216)))
        painter.drawRoundedRect(badge, 6, 6)
        painter.setPen(QPen(QColor("#F2F2F7")))
        painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), text)

    def _magnifier_rect(self, cx: int, cy: int) -> QRectF:
        zoom = max(2, int(self.overlay.magnifier_zoom))
        cells_x, cells_y = _MAGNIFIER_CELLS
        panel_w = cells_x * zoom / self.dpr
        panel_h = cells_y * zoom / self.dpr
        info_h = _MAGNIFIER_INFO_HEIGHT
        margin = 18.0

        cursor_local = self.from_image(QPointF(cx, cy))
        x = cursor_local.x() + margin
        y = cursor_local.y() + margin
        if x + panel_w > self.width() - 8:
            x = cursor_local.x() - panel_w - margin
        if y + panel_h + info_h > self.height() - 8:
            y = cursor_local.y() - panel_h - info_h - margin
        x = max(8.0, x)
        y = max(8.0, y)

        return QRectF(x, y, panel_w, panel_h + info_h)

    def cursor_region(self, position: tuple[int, int] | None) -> QRegion:
        """在每块屏幕的逻辑坐标中分别计算十字线和放大镜，保留不相连的窄带。"""
        region = QRegion()
        if position is None:
            return region
        overlay = self.overlay
        if overlay.selection is None and overlay.show_crosshair:
            local = self.from_image(QPointF(*position))
            if 0 <= local.y() <= self.height():
                region |= QRect(0, int(local.y()) - 2, self.width(), 5)
            if 0 <= local.x() <= self.width():
                region |= QRect(int(local.x()) - 2, 0, 5, self.height())
        if overlay.show_magnifier and overlay.tool is None:
            panel = self._magnifier_rect(*position).toAlignedRect()
            region |= panel.adjusted(-2, -2, 2, 2)
        return region.intersected(self.rect())

    def _draw_magnifier(self, painter: QPainter) -> None:
        overlay = self.overlay
        if not overlay.show_magnifier or overlay.cursor_image_pos is None:
            return
        if overlay.tool is not None:
            return
        cx, cy = overlay.cursor_image_pos
        frozen = overlay.frozen
        if not (0 <= cx < frozen.width() and 0 <= cy < frozen.height()):
            return

        bounds = self._magnifier_rect(cx, cy)
        info_h = _MAGNIFIER_INFO_HEIGHT
        panel = bounds.adjusted(0, 0, 0, -info_h)
        x, y, panel_w, panel_h = panel.getRect()
        cells_x, cells_y = _MAGNIFIER_CELLS
        self._rounded_panel(painter, bounds, 10)

        # 源区域（以光标为中心）
        half_x = cells_x // 2
        half_y = cells_y // 2
        src = QRectF(cx - half_x, cy - half_y, cells_x, cells_y)

        painter.save()
        painter.setClipRect(panel)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.drawImage(panel, frozen, src)

        # 像素网格
        cell = panel_w / cells_x
        grid_pen = QPen(QColor(255, 255, 255, 40), 1)
        painter.setPen(grid_pen)
        for index in range(1, cells_x):
            gx = panel.left() + index * cell
            painter.drawLine(QPointF(gx, panel.top()), QPointF(gx, panel.bottom()))
        for index in range(1, cells_y):
            gy = panel.top() + index * cell
            painter.drawLine(QPointF(panel.left(), gy), QPointF(panel.right(), gy))

        # 中心像素高亮
        center = QRectF(panel.left() + half_x * cell, panel.top() + half_y * cell, cell, cell)
        painter.setPen(QPen(QColor(overlay.theme.accent), 1.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(center)
        painter.restore()

        # 颜色与坐标信息
        pixel = frozen.pixelColor(int(cx), int(cy))
        hex_color = pixel.name().upper()
        info_rect = QRectF(x, y + panel_h, panel_w, info_h)
        painter.setPen(QPen(QColor("#E8E8EF")))
        font = QFont(overlay.theme.font_family or "sans-serif")
        font.setPointSizeF(9.0)
        painter.setFont(font)
        painter.drawText(info_rect.adjusted(9, 3, -9, -info_h / 2),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         f"{int(cx)}, {int(cy)}")
        if overlay.settings.capture.show_color_picker:
            painter.setPen(QPen(QColor("#9C9CAB")))
            painter.drawText(info_rect.adjusted(9, info_h / 2 - 1, -9, -2),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                             f"{hex_color}   RGB({pixel.red()}, {pixel.green()}, {pixel.blue()})")
        swatch = QRectF(info_rect.right() - 30, info_rect.top() + 7, 22, info_h - 14)
        painter.setPen(QPen(QColor(255, 255, 255, 90), 1))
        painter.setBrush(QBrush(pixel))
        painter.drawRoundedRect(swatch, 5, 5)

    def _draw_hint(self, painter: QPainter) -> None:
        text = self.overlay.hint_text
        if not text:
            return
        font = QFont(self.overlay.theme.font_family or "sans-serif")
        font.setPointSizeF(9.5)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(text) + 24
        height = metrics.height() + 12
        x = (self.width() - width) / 2
        y = 26.0
        rect = QRectF(x, y, width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(12, 12, 16, 190)))
        painter.drawRoundedRect(rect, height / 2, height / 2)
        painter.setPen(QPen(QColor("#D8D8E2")))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)

    def _rounded_panel(self, painter: QPainter, rect: QRectF, radius: float) -> None:
        painter.setPen(QPen(QColor(255, 255, 255, 36), 1))
        painter.setBrush(QBrush(QColor(14, 14, 18, 232)))
        painter.drawRoundedRect(rect, radius, radius)

    def _in_window(self, local: QPointF) -> bool:
        return 0 <= local.x() <= self.width() and 0 <= local.y() <= self.height()

    # ------------------------------------------------------------------ #
    # 输入
    # ------------------------------------------------------------------ #
    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if not self.overlay._input_ready:
            event.accept()
            return
        point = self.to_image(event.position())
        button = event.button()
        if button == Qt.MouseButton.LeftButton:
            self.overlay.on_press(point, int(event.modifiers().value))
        elif button == Qt.MouseButton.RightButton:
            self.overlay.on_right_click(point)
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        point = self.to_image(event.position())
        self._cursor_local = event.position()
        self.overlay.on_move(point, int(event.modifiers().value))
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if not self.overlay._input_ready:
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.overlay.on_release(self.to_image(event.position()), int(event.modifiers().value))
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.overlay.on_double_click(self.to_image(event.position()))
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self.overlay.handle_key(event):
            event.accept()
            return
        super().keyPressEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.overlay.on_leave(self)
        super().leaveEvent(event)


class CaptureOverlay(QWidget):
    """截图会话控制器。

    用法::

        overlay = CaptureOverlay(manager, settings, theme, capabilities)
        overlay.finished.connect(on_finished)   # (Capture | None, action: str)
        overlay.start("region")
    """

    finished = Signal(object, str)

    def __init__(self, manager: CaptureManager, settings: Settings, theme: Theme,
                 capabilities=None, parent: QWidget | None = None, *,
                 screens: str | list[str] | None = None,
                 default_action: str = "copy") -> None:
        super().__init__(parent)
        self.manager = manager
        self.settings = settings
        self.theme = theme
        self.capabilities = capabilities
        #: 限定本次截图走哪些屏幕：None/"all"=全部，"cursor"=光标所在屏，"primary"=主屏，
        #: 也可以传屏幕名（如 "HDMI-1-0"）或索引列表。多屏用户可借此“只在某块屏上截图”。
        if screens is None:
            screens = getattr(getattr(settings, "capture", None), "overlay_monitor", "all")
        self.screens = screens

        self.frozen: QImage = QImage()
        self.virtual: tuple[int, int, int, int] = (0, 0, 0, 0)
        self.monitors: list[Monitor] = []
        #: 本次会话的捕获边界（多屏时默认是整块虚拟桌面；限定屏幕时是这些屏幕的并集）
        self.bounds: QRectF = QRectF()
        self.windows: list[OverlayWindow] = []
        self.toolbar: CaptureToolbar | None = None

        self.selection: QRectF | None = None
        self.shapes: list[Shape] = []
        self.active_shape: Shape | None = None
        self.selected_shape: Shape | None = None
        self.tool: str | None = None
        self.style = Style()
        #: 每个工具一份样式。``Style`` 的 docstring 早就写着「切换工具时各自保留
        #: 上次设置」，但实现里只有一个全局 Style —— 于是「矩形用红色粗线、
        #: 文字用白色细体」这种再正常不过的搭配做不到，改一个就污染另一个。
        self._styles_by_tool: dict[str, Style] = {}
        self.renderer = ShapeRenderer()

        self.hover_window = None
        self.cursor_image_pos: tuple[int, int] | None = None
        self.dim_alpha = 0
        self.hint_text = ""
        self.show_crosshair = True
        self.show_magnifier = True
        self.magnifier_zoom = 8

        self._undo: list[list[Shape]] = []
        self._redo: list[list[Shape]] = []
        self._drag: str | None = None
        self._drag_start = QPointF()
        self._drag_origin: QRectF | None = None
        self._handle_index = -1
        self._shape_origin: Shape | None = None
        #: 本次绘制的**真实锚点**（按下点）。矩形语义的形状会把 ``points`` 归一化成
        #: topLeft/bottomRight，归一化之后 points[0] 就不再是按下点了 —— 拖动过程中
        #: 必须靠这个字段才能保证「框跟手」，而不是一边拖一边往左上缩。
        self._draw_anchor: QPointF | None = None
        #: click-move-click 的**落点**。`None` = 当前没有待完成的形状。
        #: 第一次左键按下即落下锚点；若这次拖拽没形成有效形状（按下即抬起），
        #: 锚点保持待定 —— 鼠标移动实时拉长预览，下一次左键才收尾提交。
        self._armed_anchor: QPointF | None = None
        #: 本次手势是否已经压过撤销栈。
        #: 采用**懒压栈**：只有真正改变形状集合/几何的动作才记一步，
        #: 避免「只是点选一下」「按下又 Esc 放弃」也留下一步什么都没变的空撤销。
        self._undo_pushed_for_drag = False
        self._redo_backup: list[list[Shape]] = []
        self._number_counter = 1
        #: 当前打开的文字输入弹窗（同一时刻最多一个）。
        #: 曾经不跟踪它：弹窗开着时再点一下画面就会叠开第二个弹窗、Esc 直接取消
        # 整次截图、Enter 直接确认复制 —— 已输入的文字全部丢失。
        self._text_popup: "TextInputPopup | None" = None
        #: 该弹窗是否处于二次编辑（形状已在画布上）——决定 `_settle_text_popup`
        #: 收场时走 `_commit_text_edit`（原地更新）还是 `_commit_text`（append）。
        self._text_popup_editing = False
        self._started = False
        self._finished = False
        self._input_ready = False
        self._mode = CaptureMode.REGION
        self._last_window_check = 0.0
        self._last_monitor_index = -1
        #: 美化外框模式：选区四周实时呈现 背景/圆角/阴影/边框，
        #: 确认时把外框烘焙进结果（编辑器入口除外，编辑器自己会再实时预览）。
        self.decorate_mode = False
        #: 「毛玻璃」背景的预览缓存：(尺寸等参数, 模糊图)。冻结底图在会话内不变，
        #: 只有选区尺寸/美化参数变化才需要重算。
        self._blur_cache_key: tuple | None = None
        self._blur_cache = None
        #: 选区确认（Enter/双击）默认执行的动作。全局热键 Ctrl+Alt+L/O/R 进入时
        #: 是 "scroll"/"ocr"/"record" —— 曾经 ``app._pending_action`` 只写不读，
        #: 选完区按 Enter 永远是"复制"，用户以为长截图入口是坏的。
        self.default_action = default_action if default_action in _CONFIRM_ACTIONS else "copy"

    # ------------------------------------------------------------------ #
    # 启动 / 结束
    # ------------------------------------------------------------------ #
    def start(self, mode: str = CaptureMode.REGION, *, delay: int = 0) -> None:
        """冻结屏幕并显示遮罩。``delay`` 为倒计时秒数（0 = 立即）。"""
        self._mode = mode
        self._finished = False
        if delay > 0:
            self._run_countdown(delay)
            return
        self._present()

    def _run_countdown(self, seconds: int) -> None:
        from ..widgets.countdown import CountdownOverlay

        self._countdown = CountdownOverlay(seconds, self.theme)
        self._countdown.finished.connect(self._present)
        self._countdown.cancelled.connect(lambda: self._emit(None, "cancel"))
        self._countdown.start()

    def _present(self) -> None:
        self.manager.refresh()
        self.monitors = self._select_monitors(self.manager.monitors)
        self.bounds = self._union_bounds(self.monitors)
        self.virtual = self.manager.virtual_rect
        capture_settings = self.settings.capture
        try:
            capture = self.manager.grab_virtual(include_cursor=capture_settings.include_cursor)
        except Exception as exc:  # noqa: BLE001
            log.error("抓屏失败：%s", exc)
            self._emit(None, "cancel")
            return
        self.frozen = capture.image
        self.renderer.source = self.frozen
        self.dim_alpha = max(0, min(255, capture_settings.dim_outside))
        self.show_crosshair = capture_settings.show_crosshair
        self.show_magnifier = capture_settings.magnifier
        self.magnifier_zoom = capture_settings.magnifier_zoom
        self._number_counter = self.settings.editor.number_start
        self.style = self._default_style()
        self._styles_by_tool = {}
        self._started = True
        self._finished = False
        self._input_ready = False

        for monitor in self.monitors:
            window = OverlayWindow(self, monitor)
            self.windows.append(window)
            window.show()
            window.raise_()

        self._build_toolbar()
        self._update_hint()
        # 立刻夺取键盘焦点（KWin 等窗口管理器会忽略 activateWindow，直接调 XSetInputFocus
        # 才能让 Esc / Enter / 工具快捷键在没有点击的情况下立即生效）
        QTimer.singleShot(30, self._grab_keyboard_focus)

        # 光标位置：优先 X11 精确坐标
        position = self.manager.cursor_position()
        self.cursor_image_pos = position
        self._focus_window_at(position)
        if self._mode == CaptureMode.REPEAT:
            self._apply_last_region()
        elif self._mode == CaptureMode.WINDOW:
            self._select_hovered_window()
        elif self._mode == CaptureMode.FULL:
            # 全屏模式：直接选中当前捕获边界（多屏时=所有屏幕；限定屏幕时=那些屏幕）
            self.selection = QRectF(self.bounds)
        elif self._mode == CaptureMode.MONITOR:
            monitor = self._monitor_for_cursor()
            self.selection = QRectF(monitor.x, monitor.y, monitor.width, monitor.height)
        QTimer.singleShot(0, self._first_paint)
        # 等窗口真正映射并完成首次绘制后再接受输入，避免启动瞬间的坐标错位
        QTimer.singleShot(140, self._enable_input)

    # ------------------------------------------------------------------ #
    # 显示器选择
    # ------------------------------------------------------------------ #
    def _select_monitors(self, monitors: list[Monitor]) -> list[Monitor]:
        """按 :attr:`screens` 过滤出本次要覆盖的屏幕。"""
        if not monitors:
            return []
        request = self.screens
        if request is None or request == "" or request == "all":
            return list(monitors)
        if isinstance(request, str):
            lowered = request.strip().lower()
            if lowered == "cursor":
                position = self.manager.cursor_position()
                for monitor in monitors:
                    if (monitor.x <= position[0] < monitor.x + monitor.width
                            and monitor.y <= position[1] < monitor.y + monitor.height):
                        return [monitor]
                return [monitors[0]]
            if lowered == "primary":
                for monitor in monitors:
                    if monitor.primary:
                        return [monitor]
                return [monitors[0]]
            wanted = [part.strip() for part in request.split(",") if part.strip()]
        else:
            wanted = [str(part).strip() for part in request]
        selected: list[Monitor] = []
        for token in wanted:
            for monitor in monitors:
                if token.lower() in (monitor.name.lower(), str(monitor.index)):
                    if monitor not in selected:
                        selected.append(monitor)
        if not selected:
            log.warning("指定的屏幕 %r 未找到，回退为全部屏幕", request)
            return list(monitors)
        log.info("截图限定屏幕：%s", ", ".join(m.name for m in selected))
        return selected

    @staticmethod
    def _union_bounds(monitors: list[Monitor]) -> QRectF:
        """多块屏幕在图像坐标下的并集。"""
        if not monitors:
            return QRectF()
        left = min(m.x for m in monitors)
        top = min(m.y for m in monitors)
        right = max(m.x + m.width for m in monitors)
        bottom = max(m.y + m.height for m in monitors)
        return QRectF(left, top, right - left, bottom - top)

    def _enable_input(self) -> None:
        self._input_ready = True

    def _grab_keyboard_focus(self, attempt: int = 0) -> None:
        """把键盘焦点交给光标所在屏幕的遮罩窗口。

        遮罩是 override-redirect 窗口（为了盖住任务栏那一条），窗口管理器不会给它
        派发焦点，必须直接 ``XSetInputFocus``；而且映射是异步的，过早调用会 BadMatch，
        所以这里带**校验 + 重试**，最多约 0.6 秒，确保 Esc / Enter 立刻可用。
        """
        window = self._window_for_cursor()
        if window is None:
            return
        target = 0
        handle = window.windowHandle()
        if handle is not None:
            target = int(handle.winId())
        focused = False
        if target:
            try:
                from ...core.x11 import X11

                x11 = X11.instance()
                x11.set_input_focus(target)
                focused = x11.get_input_focus() == target
            except Exception as exc:  # noqa: BLE001
                log.debug("X11 抢焦失败：%s", exc)
        if not focused:
            window.activateWindow()
            window.raise_()
            window.setFocus(Qt.FocusReason.OtherFocusReason)
            self._raise_toolbar()   # 遮罩被提到前面了，工具条必须再抢回来
            if attempt < 6:
                QTimer.singleShot(90, lambda: self._grab_keyboard_focus(attempt + 1))
        else:
            log.debug("键盘焦点已交给遮罩窗口（第 %d 次尝试）", attempt + 1)

    def _window_for_cursor(self) -> "OverlayWindow | None":
        position = self.manager.cursor_position()
        for window in self.windows:
            if window.monitor.contains(*position):
                return window
        return self.windows[0] if self.windows else None

    def _raise_toolbar(self) -> None:
        """把工具条提到遮罩窗口之上。

        遮罩窗口和工具条都是 override-redirect 窗口，谁在前面**完全**由 X 的堆叠顺序
        决定，KWin 不会替我们维持层级。而抢键盘焦点、切换悬停窗口都会 ``raise_()``
        遮罩窗口（见 :meth:`_grab_keyboard_focus` / :meth:`_focus_window_at`），
        于是工具条被整块盖住。

        实测（tools/diagnose_toolbar_stack.py）：工具条窗口自身内容完全正常
        （直接抓它的窗口能拿到完整像素与图标），但整屏抓图在它的矩形里显示的是遮罩
        内容 —— 用户看到的现象就是「框选完没有工具条」。而且焦点第一次就抢到时不会
        触发 raise，所以这个 bug 表现为**时有时无**。

        因此：任何 raise 遮罩的地方之后都必须调用本方法把工具条重新提到最前。
        """
        toolbar = self.toolbar
        if toolbar is None or not toolbar.isVisible():
            return
        toolbar.raise_()
        try:
            from ...core.x11 import X11

            X11.instance().raise_window(int(toolbar.winId()))
        except Exception as exc:  # noqa: BLE001 - 没有 X11 时退化为 Qt 的 raise_
            log.debug("原生 raise 工具条失败，仅用 Qt raise_：%s", exc)
        # 悬停气泡也是 override-redirect 顶层窗口，只提工具条会让它沉到遮罩后面
        toolbar.tip_controller.raise_tip()

    def _first_paint(self) -> None:
        for window in self.windows:
            window.update()
        self._raise_toolbar()
        position = self.manager.cursor_position()
        self.cursor_image_pos = position
        self._update_hover_window(position)

    def _build_toolbar(self) -> None:
        if not self.settings.capture.show_toolbar:
            return
        self.toolbar = CaptureToolbar(self.theme, capabilities=self.capabilities,
                                      settings=self.settings)
        self.toolbar.mode_requested.connect(self._on_mode_requested)
        self.toolbar.tool_changed.connect(self.set_tool)
        self.toolbar.action_requested.connect(self._on_action)
        self.toolbar.style_changed.connect(self._on_style_changed)
        self.toolbar.frame_changed.connect(self._on_frame_changed)
        self.toolbar.decorate_toggled.connect(self.set_decorate_mode)
        self.toolbar.undo_requested.connect(self.undo)
        self.toolbar.redo_requested.connect(self.redo)
        self.toolbar.delete_requested.connect(self.delete_selected)
        self.toolbar.key_handler = self.handle_key
        self.toolbar.update_style_display(self.style)
        # 会话开始时就恢复上一次的美化设置（enabled 持久化在 settings.frame）
        if self.settings.frame.enabled:
            self.decorate_mode = True
            self.toolbar.set_decorate(True, self.settings.frame)
        self.toolbar.set_state(has_selection=False, tool="",
                               hint="拖动选择区域 · 悬停自动识别窗口 · 双击确认")
        # 顺序很重要：必须**先 show 再定位**。工具条是 override-redirect 窗口，
        # show() 时会按 Qt 的内部几何映射；若先定位后 show，位置会被重置回默认
        # （左上角），用户看到的现象就是“框选完看不到浮动工具条”。
        self.toolbar.show()
        self.toolbar.raise_()
        self._place_toolbar(initial=True)

    def _default_style(self) -> Style:
        editor = self.settings.editor
        return Style(
            color=(editor.palette[0] if editor.palette else "#FF3B30"),
            width=editor.stroke_width,
            font_size=editor.font_size,
            font_family=editor.font_family,
            arrow_style=editor.arrow_style,
            block=editor.mosaic_block,
            blur_radius=editor.blur_radius,
            number_style=editor.number_style,
            fill_color="#FF3B30",
            fill_opacity=45,
        )

    def _emit(self, capture: Capture | None, action: str) -> None:
        if self._finished:
            return
        self._finished = True
        self._teardown()
        self.finished.emit(capture, action)
        # 延时重拍会复用当前控制器；其余会话在事件回调结束后销毁。
        if action != "restart-delay":
            self.deleteLater()

    def _teardown(self) -> None:
        self._started = False
        # 文字弹窗是独立顶层窗口，不收场会残留成孤儿窗口（遮罩都关了它还在）
        self._settle_text_popup()
        for window in self.windows:
            window.hide()
            window.close()
            window.deleteLater()
        self.windows.clear()
        if self.toolbar is not None:
            self.toolbar.hide()
            self.toolbar.deleteLater()
            self.toolbar = None
        # 渲染器和毛玻璃预览也持有大图，不能等 Python 回收信号引用环。
        self.renderer.source = None
        self._blur_cache = None
        self._blur_cache_key = None
        self.frozen = QImage()
        self.hide()

    def cancel(self) -> None:
        log.info("截图已取消")
        self._emit(None, "cancel")

    # ------------------------------------------------------------------ #
    # 结果构建
    # ------------------------------------------------------------------ #
    #: 美化外框要烘焙进结果的动作。编辑器自己会实时预览并再次套框（不能双重外框）；
    #: OCR/长截图/录屏只关心原始内容与区域坐标，套框只会添乱。
    _FRAME_BAKE_ACTIONS = frozenset({"copy", "save", "pin"})

    def build_capture(self, action: str | None = None) -> Capture | None:
        """裁剪选区并烘焙标注，返回最终图像。

        美化外框开启时，``copy/save/pin`` 的结果 = 内容 + 外框
        （与编辑器 ``render_result`` 走同一个 :func:`apply_frame`，保证一致）。
        """
        if self.selection is None or self.selection.width() < _MIN_SELECTION:
            return None
        rect = self.selection.toRect().intersected(self.frozen.rect())
        if rect.isEmpty():
            return None
        cropped = self.frozen.copy(rect)
        if self.shapes:
            shapes = [shape.clone() for shape in self.shapes]
            dx, dy = -rect.x(), -rect.y()
            for shape in shapes:
                shape.translate(dx, dy)
            cropped = apply_shapes(cropped, shapes, source=cropped)
        vx, vy, _vw, _vh = self.virtual
        capture = Capture(
            image=cropped,
            rect=(vx + rect.x(), vy + rect.y(), rect.width(), rect.height()),
            kind=self._mode if self._mode in ("window", "full", "monitor") else "region",
            window=self.hover_window if self._mode == CaptureMode.WINDOW else None,
            monitor=self.manager.monitor_at(vx + rect.x(), vy + rect.y()),
        )
        if action in self._FRAME_BAKE_ACTIONS and self.settings.frame.enabled:
            capture.image = apply_frame(cropped, self.settings.frame)
        return capture

    def _confirm(self, action: str) -> None:
        capture = self.build_capture(action)
        if capture is None:
            self._flash_hint("请先选择要截取的区域")
            return
        if self.settings.capture.remember_last_region:
            x, y, w, h = capture.rect
            self.settings.last_region = [int(x), int(y), int(w), int(h)]
        self._emit(capture, action)

    # ------------------------------------------------------------------ #
    # 状态更新
    # ------------------------------------------------------------------ #
    def notify_repaint(self, rect: QRectF | None = None) -> None:
        """请求重绘遮罩。

        ``rect=None`` —— 结构性变化（选区、工具、标注集合），整屏重绘。
        ``rect`` 为**图像坐标**下的脏矩形 —— 只重绘该处。

        为什么要做局部重绘（``docs/08-UI技术选型报告.md`` 实测）：
        1920×1080 全层重绘 **5.28 ms**，而一个放大镜大小的脏矩形只要 **0.12 ms** ——
        相差 30~40 倍。放大镜跟随鼠标、拖动标注这些每秒几十次的操作，全层重绘会把
        帧预算吃光；改成局部重绘后亚帧延迟有充足余量。
        """
        if rect is None:
            for window in self.windows:
                window.update()
            return
        box = rect.adjusted(-6, -6, 6, 6)   # 留一点余量吃掉抗锯齿溢出的边缘像素
        for window in self.windows:
            local = window.image_rect_local(box)
            if local.isEmpty():
                continue
            window.update(local.toRect().adjusted(-2, -2, 2, 2))

    def _shape_dirty_rect(self) -> QRectF | None:
        """绘制标注时的脏矩形：上一次与这一次的活动形状**含描边外扩**的并集。

        必须用 :meth:`Shape.bbox` —— 它把线宽、箭头头部尺寸都算进去。曾经这里
        探测的是一个并不存在的 ``bounding_rect``（``hasattr`` 恒为 False），于是
        退回「点的最小包围盒」：宽描边与箭头的头部永远落在脏矩形外，拖动/擦除时
        屏幕上就留下残影（用户看到的「拖一下留一道」）。
        """
        rect: QRectF | None = None
        for shape in (self.active_shape, self.selected_shape):
            if shape is None or not shape.points:
                continue
            bounds = shape.bbox()
            if bounds.width() <= 0 and bounds.height() <= 0:
                # 只有一个点（落点预览）：按描边宽度撑开，否则 united() 会把它当空矩形丢掉
                pad = max(2.0, float(shape.style.width))
                bounds = bounds.adjusted(-pad, -pad, pad, pad)
            rect = bounds if rect is None else rect.united(bounds)
        previous = getattr(self, "_last_shape_dirty", None)
        if rect is None:
            return previous
        if previous is not None:
            rect = rect.united(previous)
        return rect

    def _remember_shape_dirty(self) -> None:
        self._last_shape_dirty = self._shape_dirty_rect()

    def show_color_value(self) -> bool:
        """是否在放大镜里显示十六进制色值（设置项 capture.show_color_picker）。"""
        return bool(getattr(self.settings.capture, "show_color_picker", True))

    def show_crosshair(self) -> bool:
        return bool(getattr(self.settings.capture, "show_crosshair", True))

    def _update_hint(self) -> None:
        mode = self._mode
        action_label = _ACTION_LABELS.get(self.default_action, "复制")
        if mode == CaptureMode.WINDOW:
            text = "点击要截取的窗口 · Esc 取消"
        elif mode == CaptureMode.REPEAT:
            text = f"已套用上次区域 · 可直接拖动调整 · Enter {action_label}"
        else:
            text = (f"拖动选择区域 · 单击选窗口 · 右键取消 · "
                    f"Enter {action_label} · Ctrl+S 保存")
        if self.decorate_mode:
            text = ("美化外框：渐变/纯色/毛玻璃/透明背景 · 圆角 · 阴影 · 边框 · "
                    f"Enter {action_label} · Esc 退出美化")
        elif self.tool is not None:
            from ...core.annotate import TOOL_LABELS

            text = f"{TOOL_LABELS.get(self.tool, self.tool)}：拖动绘制 · Esc 退出标注 · Enter 完成"
        self.hint_text = text
        if self.toolbar is not None:
            size = None
            pos = None
            if self.selection is not None:
                size = (int(self.selection.width()), int(self.selection.height()))
                pos = (int(self.selection.x()) + self.virtual[0], int(self.selection.y()) + self.virtual[1])
            self.toolbar.set_state(
                has_selection=self.selection is not None and self.selection.width() >= _MIN_SELECTION,
                tool=self.tool or "",
                region_size=size,
                region_pos=pos,
                hint=text if self.selection is None else "",
            )
            self.toolbar.set_undo_redo(bool(self._undo), bool(self._redo))

    def _place_toolbar(self, *, initial: bool = False) -> None:
        if self.toolbar is None:
            return
        # 锚定**选区所在的屏幕**：工具条要贴在选区旁边。
        # 用“鼠标所在屏”会在多屏下跑偏（实测：在 HDMI 屏框选、工具条跑到 DP-5），
        # 用户看到的现象就是“框选完没有工具条”。
        monitor = self._monitor_for_selection() or self._monitor_for_cursor()
        rect = QRect(monitor.logical_x, monitor.logical_y, monitor.logical_width, monitor.logical_height)
        if initial or self.selection is None:
            self.toolbar.reposition_at_bottom_center(rect)
            self._raise_toolbar()
            return
        bottom = QPoint(int(rect.x() + rect.width() / 2), int(rect.y() + rect.height()))
        selection_local = self._selection_local_rect(monitor)
        if selection_local is not None:
            anchor = QPoint(int(rect.x() + selection_local.center().x()),
                            int(rect.y() + selection_local.bottom()))
            # 工具条按**屏幕逻辑坐标**摆放，选区矩形必须一并平移过去，
            # 否则多屏时右/下屏的选区会被当成原点上的一块（对齐到屏幕左缘）。
            selection_on_screen = QRectF(selection_local)
            selection_on_screen.translate(rect.x(), rect.y())
        else:
            anchor = bottom
            selection_on_screen = None
        self.toolbar.reposition(anchor, rect, selection_on_screen)
        self._raise_toolbar()

    def _selection_local_rect(self, monitor: Monitor) -> QRectF | None:
        if self.selection is None:
            return None
        return QRectF((self.selection.x() - (monitor.x - self.virtual[0])) / monitor.scale,
                      (self.selection.y() - (monitor.y - self.virtual[1])) / monitor.scale,
                      self.selection.width() / monitor.scale,
                      self.selection.height() / monitor.scale)

    def _monitor_for_selection(self) -> "Monitor | None":
        """选区中心所在的屏幕（决定工具条贴到哪块屏上）。"""
        if self.selection is None:
            return None
        center = self.selection.center()
        for monitor in self.monitors:
            if (monitor.x <= center.x() < monitor.x + monitor.width
                    and monitor.y <= center.y() < monitor.y + monitor.height):
                return monitor
        return None

    def _monitor_for_cursor(self) -> Monitor:
        if self.cursor_image_pos:
            monitor = self.manager.monitor_at(*self.cursor_image_pos)
            if monitor is not None:
                return monitor
        for monitor in self.monitors:
            if monitor.primary:
                return monitor
        return self.monitors[0]

    def _focus_window_at(self, position: tuple[int, int]) -> None:
        for window in self.windows:
            if window.monitor.contains(*position):
                window.activateWindow()
                window.raise_()
                window.setFocus(Qt.FocusReason.OtherFocusReason)
                self._raise_toolbar()
                return

    # ------------------------------------------------------------------ #
    # 鼠标交互
    # ------------------------------------------------------------------ #
    def selection_handles(self) -> list[QPointF]:
        if self.selection is None:
            return []
        rect = self.selection
        return [
            rect.topLeft(), QPointF(rect.center().x(), rect.top()), rect.topRight(),
            QPointF(rect.left(), rect.center().y()), QPointF(rect.right(), rect.center().y()),
            rect.bottomLeft(), QPointF(rect.center().x(), rect.bottom()), rect.bottomRight(),
        ]

    def _hit_handle(self, point: QPointF) -> int:
        if self.selection is None or self.tool is not None:
            return -1
        tolerance = _HANDLE_HIT * (self.monitors[0].scale if self.monitors else 1.0)
        for index, handle in enumerate(self.selection_handles()):
            if abs(handle.x() - point.x()) <= tolerance and abs(handle.y() - point.y()) <= tolerance:
                return index
        return -1

    def on_press(self, point: QPointF, modifiers: int = 0) -> None:
        log.debug("按下 图像坐标=(%.1f, %.1f)", point.x(), point.y())
        if self._text_popup is not None:
            # 文字弹窗开着时点在画面上 = 收场当前文字（有字提交/没字放弃），
            # 这一击不再开启新的手势 —— 否则会叠出孤儿弹窗，旧文字悄悄丢失。
            self._settle_text_popup()
            return
        self._drag_start = point
        if self.tool is not None and self._armed_anchor is not None:
            # click-move-click 第二步：这一次点击就是终点，直接收尾提交。
            # 注意**不**重置 _undo_pushed_for_drag —— 这仍属同一次手势，
            # 整段「落点 → 拉长 → 收尾」只能记一步撤销。
            self._finish_armed_shape(point, modifiers)
            return
        self._undo_pushed_for_drag = False
        if self.tool is not None:
            # 按下即落下锚点（落点）。**不**在这里压撤销栈：压栈推迟到形状真正
            # 成型/提交时（见 _begin_drag_undo），否则「点一下又放弃」会留下幽灵撤销步。
            self._draw_anchor = QPointF(point)
            shape = self._new_shape(point)
            self.active_shape = shape
            self.selected_shape = None
            self._drag = "draw"
            self.notify_repaint()
            return

        selected = self._shape_at(point)
        if selected is not None:
            self.selected_shape = selected
            self._shape_origin = selected.clone()
            handle = self._shape_handle_at(selected, point)
            self._drag = "shape-resize" if handle >= 0 else "shape-move"
            self._handle_index = handle
            self.notify_repaint()
            return

        handle = self._hit_handle(point)
        if handle >= 0:
            self._drag = "resize"
            self._handle_index = handle
            self._drag_origin = QRectF(self.selection) if self.selection else None
            return

        if self.selection is not None and self.selection.contains(point):
            self._drag = "move"
            self._drag_origin = QRectF(self.selection)
            return

        self.selected_shape = None
        self._drag = "select"
        self._drag_origin = QRectF(point, point)
        self.selection = None
        self.hover_window = None
        self.notify_repaint()

    def on_move(self, point: QPointF, modifiers: int = 0) -> None:
        previous = self.cursor_image_pos
        self.cursor_image_pos = (int(point.x()), int(point.y()))
        shift = bool(modifiers & int(Qt.KeyboardModifier.ShiftModifier.value))
        control = bool(modifiers & int(Qt.KeyboardModifier.ControlModifier.value))

        if self._drag is None:
            if self._armed_anchor is not None and self.active_shape is not None:
                # 落点已按下、等待第二次点击：鼠标一动就实时拉长（用户要的
                # 「第一个左键是落点，然后拉长线条」）。
                self._update_active_shape(point, shift=shift, control=control)
                self.notify_repaint(self._shape_dirty_rect())
                self._remember_shape_dirty()
                return
            self._update_hover_window((int(point.x()), int(point.y())))
            monitor = self.manager.monitor_at(int(point.x()), int(point.y()))
            if monitor is not None and monitor.index != self._last_monitor_index:
                self._last_monitor_index = monitor.index
            self._update_cursor_shape(point)
            if previous != self.cursor_image_pos:
                for window in self.windows:
                    dirty = window.cursor_region(previous) | window.cursor_region(self.cursor_image_pos)
                    if not dirty.isEmpty():
                        window.update(dirty)
            return

        if self._drag == "select":
            rect = normalize_rect(self._drag_start, point)
            if shift:  # 正方形
                side = max(rect.width(), rect.height())
                rect.setWidth(side)
                rect.setHeight(side)
                if point.x() < self._drag_start.x():
                    rect.moveLeft(self._drag_start.x() - side)
                if point.y() < self._drag_start.y():
                    rect.moveTop(self._drag_start.y() - side)
            self.selection = rect
            self.hover_window = None
        elif self._drag == "move" and self._drag_origin is not None:
            self._begin_drag_undo()
            delta = point - self._drag_start
            moved = QRectF(self._drag_origin)
            moved.translate(delta)
            self.selection = self._clamp_rect(moved)
        elif self._drag == "resize" and self._drag_origin is not None:
            self._begin_drag_undo()
            self.selection = self._resize_rect(self._drag_origin, self._handle_index, point, shift)
        elif self._drag == "draw" and self.active_shape is not None:
            # 绘制期间**不**动撤销栈：形状要到 on_release/第二次点击才入库，
            # 压栈统一放在 _commit_shape 里 —— 这样「正在画」时撤销栈依然是干净的。
            self._update_active_shape(point, shift=shift, control=control)
        elif self._drag == "shape-move" and self.selected_shape is not None and self._shape_origin:
            self._begin_drag_undo()
            delta = point - self._drag_start
            moved = self._shape_origin.clone()
            moved.translate(delta.x(), delta.y())
            self.selected_shape.points = moved.points
        elif self._drag == "shape-resize" and self.selected_shape is not None and self._shape_origin:
            self._begin_drag_undo()
            self.selected_shape.points = [QPointF(p) for p in self._shape_origin.points]
            self.selected_shape.move_handle(self._handle_index, point)

        if self._drag in ("draw", "shape-move", "shape-resize"):
            dirty = self._shape_dirty_rect()
            self.notify_repaint(dirty)
            self._remember_shape_dirty()
            return
        # 拖动选区/移动选区会同时改变遮罩挖空与所有装饰，整屏重绘最稳妥
        self._last_shape_dirty = None
        self.notify_repaint()

    def on_release(self, point: QPointF, modifiers: int = 0) -> None:
        log.debug("释放 图像坐标=(%.1f, %.1f) 选区=%s", point.x(), point.y(),
                  None if self.selection is None else (
                      round(self.selection.x()), round(self.selection.y()),
                      round(self.selection.width()), round(self.selection.height())))
        drag = self._drag
        self._drag = None
        self._handle_index = -1

        if drag == "draw" and self.active_shape is not None:
            shape = self.active_shape
            if not self._shape_is_valid(shape):
                if shape.kind in _ANCHOR_TOOLS:
                    # 「按下即抬起」或拖拽幅度太小：**不**提交退化形状，也**不**退出工具。
                    # 落点保持待定，鼠标移动实时拉长，下一次左键才收尾
                    # —— 这正是用户要的「第一个左键是落点，然后拉长线条」。
                    self._arm_active_shape(shape)
                else:
                    # 自由笔迹「点一下没动」：没有内容可留，直接丢弃（不留幽灵撤销步）
                    self._cancel_active_shape()
                return
            self.active_shape = None
            self._commit_shape(shape)
            return

        if drag in ("select", "resize", "move"):
            if self.selection is not None:
                self.selection = self._clamp_rect(self.selection)
                if self.selection.width() < 4 or self.selection.height() < 4:
                    self.selection = None
            self._settle_drag_undo()
            self._update_hint()
            self._place_toolbar()
            self.notify_repaint()
            return

        if drag in ("shape-move", "shape-resize"):
            self._settle_drag_undo()
            self._update_hint()
            self.notify_repaint()
            return
        self._update_hint()

    def on_right_click(self, point: QPointF) -> None:
        log.debug("右键 (%.0f, %.0f)", point.x(), point.y())
        if self.tool is not None:
            self.set_tool("")
            return
        if self.selected_shape is not None:
            self.selected_shape = None
            self.notify_repaint()
            return
        if self.selection is not None:
            self.selection = None
            self._update_hint()
            self._place_toolbar(initial=True)
            self.notify_repaint()
            return
        self.cancel()

    def on_double_click(self, point: QPointF) -> None:
        log.debug("双击 (%.0f, %.0f) 选区=%s", point.x(), point.y(), self.selection)
        if self.selection is not None and self.selection.contains(point):
            # 双击已有的文字标注 = 进入二次编辑（与编辑器一致），而不是确认截图
            for shape in reversed(self.shapes):
                if shape.kind == "text" and shape.hit_test(point, 5.0):
                    self.selected_shape = shape
                    self._edit_text_shape(shape)
                    return
            self._confirm(self.default_action)
            return
        window = self.manager.window_at(int(point.x()), int(point.y()))
        if window is not None:
            self.selection = QRectF(window.x, window.y, window.width, window.height)
            self.hover_window = window
            self._mode = CaptureMode.WINDOW
            self._confirm(self.default_action)
            return
        self._confirm(self.default_action)

    def on_leave(self, window: OverlayWindow) -> None:
        del window

    # ---- 内部几何 ---- #
    def _clamp_rect(self, rect: QRectF) -> QRectF:
        bounds = QRectF(self.bounds if not self.bounds.isNull() else QRectF(*[float(v) for v in self.virtual]))
        rect = QRectF(rect)
        if rect.width() > bounds.width():
            rect.setWidth(bounds.width())
        if rect.height() > bounds.height():
            rect.setHeight(bounds.height())
        if rect.left() < bounds.left():
            rect.moveLeft(bounds.left())
        if rect.top() < bounds.top():
            rect.moveTop(bounds.top())
        if rect.right() > bounds.right():
            rect.moveRight(bounds.right())
        if rect.bottom() > bounds.bottom():
            rect.moveBottom(bounds.bottom())
        return rect

    def _resize_rect(self, origin: QRectF, handle: int, point: QPointF, shift: bool) -> QRectF:
        rect = QRectF(origin)
        x, y = point.x(), point.y()
        if shift and handle in (0, 2, 5, 7):  # 角手柄 → 等比
            dx = abs(x - origin.center().x())
            dy = abs(y - origin.center().y())
            side = max(dx, dy)
            if handle in (0, 5):
                x = origin.center().x() - side
            else:
                x = origin.center().x() + side
            if handle in (0, 2):
                y = origin.center().y() - side
            else:
                y = origin.center().y() + side
        if handle in (0, 3, 5):
            rect.setLeft(x)
        if handle in (2, 4, 7):
            rect.setRight(x)
        if handle in (0, 1, 2):
            rect.setTop(y)
        if handle in (5, 6, 7):
            rect.setBottom(y)
        return self._clamp_rect(rect.normalized())

    def _update_cursor_shape(self, point: QPointF) -> None:
        handle = self._hit_handle(point)
        cursor = Qt.CursorShape.CrossCursor
        if handle in (0, 7):
            cursor = Qt.CursorShape.SizeFDiagCursor
        elif handle in (2, 5):
            cursor = Qt.CursorShape.SizeBDiagCursor
        elif handle in (1, 6):
            cursor = Qt.CursorShape.SizeVerCursor
        elif handle in (3, 4):
            cursor = Qt.CursorShape.SizeHorCursor
        elif self.selection is not None and self.selection.contains(point):
            cursor = Qt.CursorShape.SizeAllCursor
        if self.tool is not None:
            cursor = Qt.CursorShape.CrossCursor
        for window in self.windows:
            if window.cursor().shape() != cursor:
                window.setCursor(cursor)

    def _update_hover_window(self, position: tuple[int, int]) -> None:
        if not self.settings.capture.auto_detect_window or self.selection is not None:
            if self.hover_window is not None and self.selection is not None:
                self.hover_window = None
            return
        now = time.monotonic()
        if now - self._last_window_check < 0.05:
            return
        self._last_window_check = now
        window = self.manager.window_at(*position)
        if (window is None) != (self.hover_window is None) or (
            window is not None and self.hover_window is not None
            and window.window_id != self.hover_window.window_id
        ):
            self.hover_window = window
            self.notify_repaint()

    def _select_hovered_window(self) -> None:
        position = self.cursor_image_pos or self.manager.cursor_position()
        window = self.manager.window_at(*position)
        if window is not None:
            self.selection = QRectF(window.x, window.y, window.width, window.height)
            self.hover_window = window
            self._update_hint()
            self.notify_repaint()

    def _apply_last_region(self) -> None:
        region = self.settings.last_region
        if not region or len(region) != 4:
            self._flash_hint("没有可用的上次区域记录")
            return
        x, y, w, h = region
        self.selection = self._clamp_rect(QRectF(x, y, w, h))
        self._update_hint()
        self._place_toolbar()
        self.notify_repaint()

    # ------------------------------------------------------------------ #
    # 标注
    # ------------------------------------------------------------------ #
    # ---- 手势生命周期（撤销栈 / click-move-click）---- #
    def _begin_drag_undo(self) -> None:
        """懒压栈：一次手势只记**一步**撤销，而且只在真正改变状态时才记。

        为什么不在 ``on_press`` 里压栈：仅点选已有标注、按下后用 Esc 放弃、
        两次点击式绘制中还没成型的预览，形状集合都还没变 —— 提前压栈会在撤销栈里
        留下「按了一次 Ctrl+Z 却什么都没变」的幽灵步，用户会以为撤销坏了。
        """
        if self._undo_pushed_for_drag:
            return
        self._redo_backup = [snapshot for snapshot in self._redo]
        self._push_undo()
        self._undo_pushed_for_drag = True

    def _settle_drag_undo(self) -> None:
        """手势正常结束：保留这一步撤销，并丢弃 redo 备份（新操作作废重做）。"""
        self._undo_pushed_for_drag = False
        self._redo_backup = []

    def _drop_drag_undo(self) -> None:
        """手势被放弃（Esc / 换工具 / 空文本）：撤回刚才的懒压栈。

        redo 栈在这里要还原：用户什么都没做，重做历史不该被清掉。
        """
        if not self._undo_pushed_for_drag:
            return
        if self._undo:
            self._undo.pop()
        self._redo = [snapshot for snapshot in self._redo_backup]
        self._redo_backup = []
        self._undo_pushed_for_drag = False

    def _commit_shape(self, shape: Shape) -> None:
        """提交一个标注：先压入唯一的一步撤销，再入库。"""
        self._begin_drag_undo()
        if shape.kind == "text":
            # 文字要等用户敲完才决定提交还是放弃，撤销步延后到 _commit_text 结算
            self._prompt_text(shape)
            return
        self.shapes.append(shape)
        self.selected_shape = shape
        self._settle_drag_undo()
        self.notify_repaint()
        self._update_hint()

    def _arm_active_shape(self, shape: Shape) -> None:
        """把「没画完」的形状挂起为待定锚点（click-move-click 的第一步）。

        注意保留 ``active_shape`` —— 用户必须看得见落点，鼠标一动就实时拉长。
        """
        self._armed_anchor = QPointF(shape.points[0]) if shape.points else QPointF()
        self.active_shape = shape
        self.notify_repaint()
        self._update_hint()

    def _finish_armed_shape(self, point: QPointF, modifiers: int) -> None:
        """第二次点击：以点击点收尾待定形状并提交。"""
        shape = self.active_shape
        if shape is None:                     # 理论上不会发生，兜底清状态
            self._armed_anchor = None
            return
        shift = bool(modifiers & int(Qt.KeyboardModifier.ShiftModifier.value))
        control = bool(modifiers & int(Qt.KeyboardModifier.ControlModifier.value))
        self._update_active_shape(point, shift=shift, control=control)
        if not self._shape_is_valid(shape):
            # 第二次点回落点（或仍在原地）：依旧不提交退化形状，保持待定
            self.notify_repaint()
            return
        self.active_shape = None
        self._armed_anchor = None
        self._commit_shape(shape)

    def _cancel_active_shape(self) -> None:
        """放弃正在绘制/已落点待完成的形状，保证不留下半成品。

        这里还负责把序号计数回滚（``_renumber``）与撤销栈回滚，因此
        「换工具」「Esc」「右键」都必须走这一个出口。
        """
        self._drop_drag_undo()
        self.active_shape = None
        self._armed_anchor = None
        self._draw_anchor = None
        self._drag = None
        self._handle_index = -1
        self._last_shape_dirty = None
        self._renumber()
        self.notify_repaint()
        self._update_hint()

    def _new_shape(self, point: QPointF) -> Shape:
        tool = self.tool or "rect"
        style = self.style.copy()
        if tool == "mosaic":
            style.width = 1
        if tool == "redact":
            # 用户手册承诺「一块**不透明**色」，而 Style 默认 fill_opacity=45%
            # 会让底下的内容依然可读 —— 「色块遮挡」就白给了。
            style.fill_opacity = round(style.opacity * 100 / 255)
            style.fill_color = style.color
        shape = Shape(kind=tool, style=style)
        if tool in ("pen", "highlight", "blur_brush", "text", "number"):
            # 自由笔迹只放**一个**起点，之后持续追加；文字/序号是单击落点。
            # 曾经统一放两个相同的点，导致：画笔多出一个重叠手柄、
            # 「点一下」就成为一个零长度的「合法」形状（看不见却进列表）。
            shape.points = [QPointF(point)]
        else:
            # 两点语义（矩形/椭圆/直线/箭头/马赛克/模糊/遮挡/聚光灯）：
            # 先落在锚点上，等第一次移动（或第二次点击）才确定终点。
            shape.points = [QPointF(point), QPointF(point)]
        if tool == "number":
            shape.number = self._number_counter
            self._number_counter += 1
        if tool == "highlight":
            # 上界取 254 而不是 255：渲染器把 255 当作「未设置」的哨兵值
            # （用默认 110 的柔和高亮），若映射到 255 就会出现
            # 「设 100% 反而比 99% 更淡」的倒挂。
            percent = max(0, min(100, int(self.settings.editor.highlight_opacity)))
            shape.style.opacity = max(60, min(254, percent * 255 // 100))
        return shape

    def _update_active_shape(self, point: QPointF, *, shift: bool = False, control: bool = False) -> None:
        shape = self.active_shape
        if shape is None:
            return
        if shape.kind in ("pen", "highlight", "blur_brush"):
            if not shape.points or (shape.points[-1] - point).manhattanLength() > 1.2:
                shape.points.append(QPointF(point))
            return
        if shape.kind == "number":
            shape.points = [QPointF(point)]
            return
        if shape.kind == "text":
            # 文字是「单击落点」：落点不能被矩形归一化带着跑 ——
            # 曾经从左下往右上拖会把文字原点平移到左上，落点自己跳了位置。
            return
        # ---- 向量语义：line / arrow 必须保留「起点→终点」的真实顺序 ----
        # **不能**走 normalize_rect：它会把两点归一成「左上→右下」的正矩形，
        # 于是「从左下拖到右上」会被翻转成「左上→右下」，箭头方向就错了
        # （这正是用户报告的「画左下到右上的线结果是横线」的根因）。
        # 矩形语义（rect/ellipse/highlight/redact）才需要 topLeft/bottomRight。
        if shape.kind in ("line", "arrow"):
            start = shape.points[0]
            if control:
                # 按住 Ctrl 吸附到 45° 方向
                dx, dy = point.x() - start.x(), point.y() - start.y()
                angle = round(math.atan2(dy, dx) / (math.pi / 4)) * (math.pi / 4)
                length = math.hypot(dx, dy)
                point = QPointF(start.x() + math.cos(angle) * length,
                                start.y() + math.sin(angle) * length)
            shape.points = [start, point]
            return

        # ---- 矩形语义 ----
        # 关键：锚点必须用**按下时记住的那一点**（``_draw_anchor``），
        # 不能读 ``shape.points[0]`` —— 后者每次都被归一化成 topLeft，于是拖动过程中
        # 锚点会自己往左上爬：从左下往右上拖时框的高度一路缩水，用户看到的是
        # 「框不跟手 / 越拖越小」。向量语义没有这个问题（points[0] 始终是起点）。
        # 直接调用本方法（不经 on_press）时 ``_draw_anchor`` 可能不存在，退回 points[0]。
        anchor = getattr(self, "_draw_anchor", None)
        if anchor is None:
            anchor = shape.points[0] if shape.points else point
        rect = normalize_rect(anchor, point)
        if shift:
            side = max(rect.width(), rect.height())
            rect.setWidth(side)
            rect.setHeight(side)
            # 往左上拖时正方形要朝左上扩，而不是从 topLeft 往右下长
            if point.x() < anchor.x():
                rect.moveLeft(anchor.x() - side)
            if point.y() < anchor.y():
                rect.moveTop(anchor.y() - side)
        shape.points = [rect.topLeft(), rect.bottomRight()]

    def _shape_is_valid(self, shape: Shape) -> bool:
        if shape.kind in ("text", "number"):
            return True
        if shape.kind in ("pen", "highlight", "blur_brush"):
            # 自由笔迹至少要有两个点，并且真的走出了一段距离；
            # 否则「点一下」会往标注列表里塞一个看不见的零长度形状。
            if len(shape.points) < 2:
                return False
            xs = [p.x() for p in shape.points]
            ys = [p.y() for p in shape.points]
            return (max(xs) - min(xs) >= _MIN_SHAPE_EXTENT
                    or max(ys) - min(ys) >= _MIN_SHAPE_EXTENT)
        if len(shape.points) < 2:
            return False
        rect = normalize_rect(shape.points[0], shape.points[1])
        return rect.width() >= _MIN_SHAPE_EXTENT or rect.height() >= _MIN_SHAPE_EXTENT

    def _shape_at(self, point: QPointF) -> Shape | None:
        tolerance = 5.0 * (self.monitors[0].scale if self.monitors else 1.0)
        for shape in reversed(self.shapes):
            if shape.hit_test(point, tolerance):
                return shape
        return None

    def _shape_handle_at(self, shape: Shape, point: QPointF) -> int:
        tolerance = _HANDLE_HIT * (self.monitors[0].scale if self.monitors else 1.0)
        for index, handle in enumerate(shape.handles()):
            if abs(handle.x() - point.x()) <= tolerance and abs(handle.y() - point.y()) <= tolerance:
                return index
        return -1

    def _prompt_text(self, shape: Shape) -> None:
        from ..widgets.text_input import TextInputPopup

        # 同一时刻只允许一个弹窗：理论上到不了这里（on_press 会先收场旧弹窗），
        # 兜底关掉，避免叠出孤儿弹窗。
        self._settle_text_popup()
        popup = TextInputPopup(self.theme, shape, self, bypass_window_manager=True)
        self._text_popup = popup
        popup.committed.connect(self._commit_text)
        # 取消也必须走同一个「放弃」出口，否则那次懒压栈会留成一步空撤销
        popup.cancelled.connect(self._cancel_text_prompt)
        popup.destroyed.connect(self._on_text_popup_destroyed)
        popup.show_near(self._text_popup_position(shape),
                        bounds=self._text_popup_bounds())
        self._raise_toolbar()   # 弹窗与工具条都是 OR 窗口，明确一次堆叠顺序
        # 把 X 键盘焦点从遮罩手里交给弹窗。没有这一步，用户敲的每个键都还在进
        # 遮罩：Enter 变成「确认截图」、字母变成「切工具」——「文字没法输入」
        # 的直接根源。带校验重试（窗口映射是异步的，过早 set_input_focus 会失败）。
        QTimer.singleShot(0, lambda: self._focus_text_popup(popup))

    def _focus_text_popup(self, popup, attempt: int = 0) -> None:
        if self._text_popup is not popup or not popup.isVisible():
            return
        focused = False
        try:
            target = int(popup.winId())
        except Exception:  # noqa: BLE001 - 测试替身没有 winId
            target = 0
        if target:
            try:
                from ...core.x11 import X11

                x11 = X11.instance()
                x11.raise_window(target)
                x11.set_input_focus(target)
                focused = x11.get_input_focus() == target
            except Exception as exc:  # noqa: BLE001 - 无 X11 时走 Qt 兜底
                log.debug("X11 弹窗抢焦失败：%s", exc)
        if not focused and attempt < 6:
            popup.raise_()
            popup.activateWindow()
            popup.focusEditor()
            QTimer.singleShot(90, lambda: self._focus_text_popup(popup, attempt + 1))
            return
        popup.focusEditor()
        log.debug("文字弹窗已拿到键盘焦点（第 %d 次尝试）", attempt + 1)

    def _text_popup_bounds(self) -> QRect:
        """弹窗允许出现的范围：文字落点所在屏幕的逻辑矩形。"""
        monitor = self._monitor_for_cursor()
        return QRect(monitor.logical_x, monitor.logical_y,
                     monitor.logical_width, monitor.logical_height)

    def _on_text_popup_destroyed(self, obj=None) -> None:
        if obj is None or self._text_popup is obj:
            self._text_popup = None

    def _settle_text_popup(self) -> None:
        """收场当前文字弹窗：有字按「确定」处理，没字按「取消」处理。

        「点在画面别处」「切换工具」「会话销毁」都必须先经过这里 —— 曾经不跟踪
        弹窗：再点一下画面就叠开第二个弹窗、Esc 直接取消整次截图、Enter 直接
        确认复制，已输入的文字全部丢失。

        二次编辑（`_text_popup_editing`）的形状已在画布上，走 `_commit_text_edit`
        原地更新 —— 走 `_commit_text` 会把同一个形状 append 两次。
        """
        popup, self._text_popup = self._text_popup, None
        if popup is None:
            return
        editing = self._text_popup_editing
        self._text_popup_editing = False
        popup.blockSignals(True)
        shape = popup.shape
        shape.text = popup.editor.toPlainText()
        popup.hide()
        popup.close()
        popup.deleteLater()
        if editing:
            self._commit_text_edit(shape)
        else:
            self._commit_text(shape)

    def _cancel_text_prompt(self) -> None:
        """文字输入被取消：撤回懒压栈，别在撤销栈里留下一步什么都没变的操作。"""
        self._text_popup = None
        self._drop_drag_undo()
        self.notify_repaint()
        self._update_hint()
        # 焦点还给遮罩，Esc / Enter / 快捷键立刻恢复可用
        QTimer.singleShot(0, self._grab_keyboard_focus)

    def _edit_text_shape(self, shape: Shape) -> None:
        """双击已有文字标注：重开输入框二次编辑（与编辑器行为一致）。"""
        from ..widgets.text_input import TextInputPopup

        self._settle_text_popup()
        popup = TextInputPopup(self.theme, shape, self, bypass_window_manager=True)
        self._text_popup = popup
        #: 二次编辑的形状**已经在画布上**：收场时不能走 `_commit_text`（它会把
        #: 形状再 append 一次），必须走 `_commit_text_edit`（原地更新/删除）。
        self._text_popup_editing = True
        popup.editor.setPlainText(shape.text)
        popup.committed.connect(self._commit_text_edit)
        popup.cancelled.connect(self._cancel_text_edit)
        popup.destroyed.connect(self._on_text_popup_destroyed)
        popup.show_near(self._text_popup_position(shape),
                        bounds=self._text_popup_bounds())
        self._raise_toolbar()
        QTimer.singleShot(0, lambda: self._focus_text_popup(popup))

    def _commit_text_edit(self, shape: Shape) -> None:
        self._text_popup = None
        self._text_popup_editing = False
        if not shape.text.strip():
            # 编辑成空文本 = 删除该标注
            self._push_undo()
            self.shapes = [s for s in self.shapes if s is not shape]
        self.selected_shape = shape
        self.notify_repaint()
        self._update_hint()
        QTimer.singleShot(0, self._grab_keyboard_focus)

    def _cancel_text_edit(self) -> None:
        self._text_popup = None
        self._text_popup_editing = False
        self.notify_repaint()
        QTimer.singleShot(0, self._grab_keyboard_focus)

    def _text_popup_position(self, shape: Shape) -> QPoint:
        monitor = self._monitor_for_cursor()
        if shape.points:
            local = QPointF((shape.points[0].x() - (monitor.x - self.virtual[0])) / monitor.scale,
                            (shape.points[0].y() - (monitor.y - self.virtual[1])) / monitor.scale)
            return QPoint(int(monitor.logical_x + local.x()), int(monitor.logical_y + local.y() + 24))
        return QCursor.pos()

    def _commit_text(self, shape: Shape) -> None:
        self._text_popup = None
        if shape.text.strip():
            # _begin_drag_undo 是幂等的：正常路径上 _commit_shape 已经压过栈，
            # 这里补一次是为了兜住「先取消、又把同一个形状交回来」的情况。
            self._begin_drag_undo()
            self.shapes.append(shape)
            self.selected_shape = shape
            self._settle_drag_undo()
        else:
            # 空文本 = 放弃这次标注：撤销栈与 redo 都要回到绘制之前
            self._drop_drag_undo()
        self.notify_repaint()
        self._update_hint()
        # 键盘焦点还给遮罩：文字弹窗拿走了 X 输入焦点，不还回去的话，
        # 加完文字 Esc / Enter / 快捷键就全哑了
        QTimer.singleShot(0, self._grab_keyboard_focus)

    # ---- 撤销 ---- #
    def _push_undo(self) -> None:
        self._undo.append([shape.clone() for shape in self.shapes])
        if len(self._undo) > 60:
            self._undo.pop(0)
        self._redo.clear()

    def undo(self) -> None:
        if self._text_popup is not None:
            # 弹窗还开着就撤销：先按「有字提交/没字放弃」收场，否则弹窗一关
            # 又把形状 append 回来，撤销立刻被"抵消"
            self._settle_text_popup()
        if self._armed_anchor is not None or self.active_shape is not None:
            # 还没入库的半成品（正在画 / 已落点待收尾）不进撤销栈，先丢掉它，
            # 否则画布上会留着一个「撤销不掉的落点」。
            self._cancel_active_shape()
        if not self._undo:
            return
        self._redo.append([shape.clone() for shape in self.shapes])
        self.shapes = self._undo.pop()
        self.selected_shape = None
        self.active_shape = None
        self._armed_anchor = None
        self._undo_pushed_for_drag = False
        self._redo_backup = []
        self._renumber()
        self.notify_repaint()
        self._update_hint()

    def redo(self) -> None:
        if self._text_popup is not None:
            self._settle_text_popup()
        if not self._redo:
            return
        self._undo.append([shape.clone() for shape in self.shapes])
        self.shapes = self._redo.pop()
        self.selected_shape = None
        self.active_shape = None
        self._armed_anchor = None
        self.notify_repaint()
        self._update_hint()

    def delete_selected(self) -> None:
        if self.selected_shape is None:
            return
        self._push_undo()
        self.shapes = [s for s in self.shapes if s is not self.selected_shape]
        self.selected_shape = None
        self._renumber()
        self.notify_repaint()
        self._update_hint()

    def _renumber(self) -> None:
        counter = self.settings.editor.number_start
        for shape in self.shapes:
            if shape.kind == "number":
                shape.number = counter
                counter += 1
        self._number_counter = counter

    # ------------------------------------------------------------------ #
    # 美化外框（就地预览）
    # ------------------------------------------------------------------ #
    def set_decorate_mode(self, on: bool) -> None:
        """开/关美化外框。开启要求已有选区；状态持久化在 ``settings.frame.enabled``。"""
        on = bool(on)
        if on and (self.selection is None or self.selection.width() < _MIN_SELECTION):
            if self.toolbar is not None:
                self.toolbar.decorate_button.setChecked(False)
            self._flash_hint("请先框选区域，再开启美化外框")
            return
        if self.decorate_mode != on:
            self.decorate_mode = on
            if on:
                # 美化与标注工具互斥（set_tool 会收场文字弹窗/半成品形状）；
                # 必须先切工具条状态再清工具，否则属性条会被重建回标注属性。
                if self.toolbar is not None:
                    self.toolbar.set_decorate(True, self.settings.frame)
                self.set_tool("")
            else:
                if self.toolbar is not None:
                    self.toolbar.set_decorate(False, self.settings.frame)
        self.settings.frame.enabled = on
        self.settings.notify("frame")
        self._blur_cache = None
        self._blur_cache_key = None
        self._update_hint()
        self.notify_repaint()

    def _on_frame_changed(self, key: str, value) -> None:
        """美化属性条改了一个值：写回 settings.frame 并整屏重绘预览。"""
        frame = self.settings.frame
        if key == "enabled":
            # 属性条上的「启用」开关 = 美化模式开关（保持两处状态一致）
            self.set_decorate_mode(bool(value))
            return
        if key == "background":
            frame.background = str(value)
        elif key == "gradient":
            frame.gradient_from, frame.gradient_to = str(value[0]), str(value[1])
        elif key == "padding":
            frame.padding = max(0, int(value))
        elif key == "radius":
            frame.radius = max(0, int(value))
        elif key == "shadow":
            frame.shadow = max(0, int(value))
        elif key == "border_width":
            frame.border_width = max(0, int(value))
        elif key == "border_color":
            frame.border_color = str(value)
        else:
            log.debug("忽略未知美化属性键：%s", key)
            return
        self._blur_cache = None
        self._blur_cache_key = None
        self.settings.notify("frame")
        self.notify_repaint()

    def _blur_background(self, selection: QRectF):
        """毛玻璃背景的预览缓存（降采样模糊，与 decorate._blurred_copy 同思路）。"""
        frame = self.settings.frame
        decor = frame_decor_rect(selection, frame)
        key = (int(selection.width()), int(selection.height()),
               int(decor.width()), int(decor.height()))
        if self._blur_cache_key == key and self._blur_cache is not None:
            return self._blur_cache
        rect = selection.toRect().intersected(self.frozen.rect())
        if rect.isEmpty():
            return None
        crop = self.frozen.copy(rect)
        factor = 12
        small = crop.scaled(max(1, crop.width() // factor), max(1, crop.height() // factor),
                            Qt.AspectRatioMode.IgnoreAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        blurred = small.scaled(max(1, int(decor.width())), max(1, int(decor.height())),
                               Qt.AspectRatioMode.IgnoreAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        self._blur_cache_key = key
        self._blur_cache = blurred
        return blurred

    # ------------------------------------------------------------------ #
    # 工具 / 样式 / 动作
    # ------------------------------------------------------------------ #
    def set_tool(self, tool: str) -> None:
        log.debug("切换工具 -> %r（当前选区=%s）", tool, self.selection)
        if self._text_popup is not None:
            # 换工具前先收场文字弹窗，避免「弹窗挂着、键盘全被吞」的僵局
            self._settle_text_popup()
        if tool and self.decorate_mode:
            # 标注工具与美化模式互斥：退出美化（设置保留在 settings.frame 里）
            self.decorate_mode = False
            self.settings.frame.enabled = False
            self.settings.notify("frame")
            if self.toolbar is not None:
                self.toolbar.set_decorate(False, self.settings.frame)
        if self.active_shape is not None or self._armed_anchor is not None:
            # 换工具时必须清掉「已落点但没画完」的形状：
            # 否则下一次鼠标移动还会去拉长上一个工具的预览，留下半成品。
            self._cancel_active_shape()
        if tool and self.selection is None:
            # 允许先选工具再框选：把整屏作为工作区
            self.selection = QRectF(*[float(v) for v in (
                self.virtual[0], self.virtual[1], self.virtual[2], self.virtual[3])])
        previous = self.tool
        self.tool = tool or None
        if self.tool is not None:
            # 先存旧的，再取新的（或为这个工具建一份默认样式）
            if previous and previous != self.tool:
                self._styles_by_tool[previous] = self.style
            self.style = self._styles_by_tool.get(self.tool)
            if self.style is None:
                self.style = self._default_style()
                self._styles_by_tool[self.tool] = self.style
        self.selected_shape = None
        if self.toolbar is not None:
            self.toolbar.set_tool(tool)
            self.toolbar.update_style_display(self.style)
        self._update_hint()
        self.notify_repaint()

    #: 属性键 → Style 字段的类型转换。之前这里只硬编码处理了 color 和 width，
    #: 于是属性条上其他控件（填充、箭头样式、不透明度、字号、马赛克块大小…）
    #: 点了完全没有反应 —— 用户看到的正是「功能有但是不能用」。
    _STYLE_CASTS = {
        "color": str, "fill_color": str,
        "width": int, "opacity": int, "font_size": int,
        "fill_opacity": int, "block": int, "brush_size": int, "blur_radius": int, "corner_radius": int,
        "fill": bool, "bold": bool, "italic": bool, "shadow": bool,
        "text_outline": bool, "text_background": bool,
        "arrow_style": str, "number_style": str, "font_family": str,
        "text_bg_color": str,
    }

    def _on_style_changed(self, key: str, value) -> None:  # type: ignore[no-untyped-def]
        """属性条改了一个值。

        语义：**改的是"接下来要画的形状"的默认样式**；如果当前正好选中了某个形状，
        就把这次改动也应用到它身上（这是用户在编辑已有标注时最自然的预期）。
        """
        from ...core.annotate import STYLE_FIELDS

        if key not in STYLE_FIELDS:
            log.debug("忽略未知样式键：%s", key)
            return
        cast = self._STYLE_CASTS.get(key, lambda v: v)
        try:
            typed = cast(value)
        except (TypeError, ValueError) as exc:
            log.debug("样式 %s 取值 %r 无法转换：%s", key, value, exc)
            return

        setattr(self.style, key, typed)
        # 改描边颜色时同步填充色，否则会出现「红框里填着上一次的蓝色」。
        # 除此之外**不做任何跨属性联动** —— 曾经让粗细驱动字号（font_size = width×6），
        # 后果是用户把字号调成 24 之后再动一下粗细，字号就被改掉了，
        # 而且粗细 8 px 会强制字号 48 px。属性之间必须正交，各自记住自己的值。
        if key == "color":
            self.style.fill_color = typed

        if self.selected_shape is not None:
            setattr(self.selected_shape.style, key, typed)
            if key == "color":
                self.selected_shape.style.fill_color = typed
            if key == "opacity" and self.selected_shape.kind == "redact":
                self.selected_shape.style.fill_opacity = round(typed * 100 / 255)

        if self.toolbar is not None:
            self.toolbar.update_style_display(self.style)
        self.notify_repaint()

    def _on_mode_requested(self, mode: str) -> None:
        log.debug("切换模式 -> %s", mode)
        if mode == "delay":
            seconds = self.settings.capture.default_delay or 3
            self._emit(None, "restart-delay")
            QTimer.singleShot(0, lambda: self._restart_with_delay(seconds))
            return
        if mode == "window":
            self._mode = CaptureMode.WINDOW
            self.tool = None
            self._update_hint()
            self._select_hovered_window()
            return
        if mode == "full":
            self.selection = QRectF(self.bounds)
            self._mode = CaptureMode.FULL
            self._update_hint()
            self.notify_repaint()
            return
        if mode == "monitor":
            monitor = self._monitor_for_cursor()
            self.selection = QRectF(monitor.x, monitor.y, monitor.width, monitor.height)
            self._mode = CaptureMode.MONITOR
            self._update_hint()
            self.notify_repaint()
            return
        if mode == "repeat":
            self._mode = CaptureMode.REPEAT
            self._apply_last_region()
            return
        self._mode = CaptureMode.REGION
        self._update_hint()

    def _restart_with_delay(self, seconds: int) -> None:
        self.start(CaptureMode.REGION, delay=seconds)

    def _on_action(self, action: str) -> None:
        if action == "cancel":
            self.cancel()
        elif action == "editor":
            self._confirm("editor")
        elif action == "scroll":
            self._confirm("scroll")
        elif action == "record":
            self._confirm("record")
        elif action == "record-fullscreen":
            # 录屏快速菜单的「立即全屏录制」：无需截图，遮罩直接退出
            self._emit(None, "record-fullscreen")
        elif action == "ocr":
            self._confirm("ocr")
        else:
            self._confirm(action)

    def _flash_hint(self, text: str) -> None:
        self.hint_text = text
        self.notify_repaint()
        QTimer.singleShot(1400, self._update_hint)

    # ------------------------------------------------------------------ #
    # 键盘
    # ------------------------------------------------------------------ #
    def handle_key(self, event: QKeyEvent) -> bool:
        if self._text_popup is not None:
            # 文字弹窗开着时，遮罩绝不处理任何按键：焦点万一还在遮罩手里
            # （X 抢焦失败兜底），也不能让 Enter 把整次截图确认掉、
            # Esc 把整次截图取消掉 —— 丢文字是比丢按键严重得多的错。
            return True
        key = event.key()
        modifiers = event.modifiers()
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)

        if key == Qt.Key.Key_Escape:
            if not self.settings.capture.esc_cancels:
                return True   # 用户明确关掉了「Esc 取消截图」，这里吞掉按键
            if self.decorate_mode:
                # 第一次 Esc：退出美化（外框设置保留，下次开启还在）
                self.set_decorate_mode(False)
                return True
            if self.active_shape is not None or self._armed_anchor is not None:
                # 第一次 Esc：放弃「已落点待完成」的形状（工具保留，可以接着画）；
                # 再按一次才退出标注工具，第三次才取消整次截图。
                self._cancel_active_shape()
                return True
            if self.tool is not None:
                self.set_tool("")
                return True
            self.cancel()
            return True

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._confirm(self.default_action)
            return True

        if ctrl and key == Qt.Key.Key_C:
            self._confirm("copy")
            return True
        if ctrl and key == Qt.Key.Key_S:
            self._confirm("save")
            return True
        if ctrl and key == Qt.Key.Key_E:
            self._confirm("editor")
            return True
        if ctrl and key in (Qt.Key.Key_T, Qt.Key.Key_P):
            self._confirm("pin")
            return True
        if ctrl and key == Qt.Key.Key_Z:
            self.redo() if shift else self.undo()
            return True
        if ctrl and key == Qt.Key.Key_Y:
            self.redo()
            return True
        if ctrl and key == Qt.Key.Key_A:
            self.selection = QRectF(self.bounds)
            self.notify_repaint()
            return True
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.delete_selected()
            return True

        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            self._nudge(key, 10 if shift else 1)
            return True

        if ctrl and key == Qt.Key.Key_O:
            self._confirm("ocr")
            return True
        if ctrl and key == Qt.Key.Key_R:
            self._confirm("record")
            return True
        if ctrl and key == Qt.Key.Key_L:
            self._confirm("scroll")
            return True
        if key == Qt.Key.Key_V and not ctrl:
            # 与编辑器保持一致：V = 选择/移动已画的标注（清空当前工具）
            self.set_tool("")
            return True
        if key == Qt.Key.Key_F and not ctrl and not shift:
            # F = 美化外框开关（与工具条上的魔法棒按钮一致）
            self.set_decorate_mode(not self.decorate_mode)
            return True
        if key == Qt.Key.Key_O and not ctrl:
            self._confirm("ocr")
            return True
        if key == Qt.Key.Key_Tab:
            self._mode = CaptureMode.WINDOW if self._mode != CaptureMode.WINDOW else CaptureMode.REGION
            self._update_hint()
            return True

        if not ctrl and not shift:
            mapping = {
                Qt.Key.Key_R: "rect", Qt.Key.Key_E: "ellipse", Qt.Key.Key_A: "arrow",
                Qt.Key.Key_L: "line", Qt.Key.Key_P: "pen", Qt.Key.Key_H: "highlight",
                Qt.Key.Key_T: "text", Qt.Key.Key_N: "number", Qt.Key.Key_M: "mosaic",
                Qt.Key.Key_B: "blur", Qt.Key.Key_D: "redact",
                # 聚光灯在渲染器/命中测试里早就实现了，但工具栏与快捷键都没有入口，
                # 属于「功能在、用户摸不到」。这里补上键盘入口（工具栏由并行开发负责）。
                Qt.Key.Key_S: "spotlight",
            }
            tool = mapping.get(key)
            if tool is not None:
                self.set_tool("" if self.tool == tool else tool)
                return True
        return False

    def _nudge(self, key: int, step: int) -> None:
        target = self.selected_shape
        if target is not None:
            dx = -step if key == Qt.Key.Key_Left else (step if key == Qt.Key.Key_Right else 0)
            dy = -step if key == Qt.Key.Key_Up else (step if key == Qt.Key.Key_Down else 0)
            target.translate(dx, dy)
            self.notify_repaint()
            return
        if self.selection is None:
            return
        rect = QRectF(self.selection)
        if key == Qt.Key.Key_Left:
            rect.translate(-step, 0)
        elif key == Qt.Key.Key_Right:
            rect.translate(step, 0)
        elif key == Qt.Key.Key_Up:
            rect.translate(0, -step)
        elif key == Qt.Key.Key_Down:
            rect.translate(0, step)
        self.selection = self._clamp_rect(rect)
        self._update_hint()
        self._place_toolbar()
        self.notify_repaint()
