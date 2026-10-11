"""轻量提示气泡（保存成功、复制成功等即时反馈）。"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..theme import Theme

__all__ = ["Toast"]


class Toast(QWidget):
    """右下角淡入淡出的提示条，自动消失，不抢焦点。"""

    _active: list["Toast"] = []

    def __init__(self, text: str, theme: Theme, *, icon: str = "check",
                 duration: int = 2200, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.text = text
        self.icon_name = icon
        from .. import icons as _icons
        _icons.apply_window_icon(self)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        font = QFont(theme.font_family or "sans-serif")
        font.setPointSizeF(10)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(text) + 66
        height = max(44, metrics.height() + 22)
        self.setFixedSize(width, height)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._dismiss)
        self._duration = duration

    def show_toast(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geometry = screen.geometry()
            x = geometry.x() + geometry.width() - self.width() - 28
            y = geometry.y() + geometry.height() - self.height() - 64
            self.move(QPoint(x, y))
        Toast._active.append(self)
        self.show()
        self.raise_()
        self._timer.start(self._duration)

    def _dismiss(self) -> None:
        self.hide()
        self.close()
        try:
            Toast._active.remove(self)
        except ValueError:
            pass

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        from .. import icons

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor(255, 255, 255, 30), 1))
        painter.setBrush(QColor(20, 20, 26, 238))
        painter.drawRoundedRect(rect, 12, 12)

        accent = QColor(self.theme.accent)
        painter.setBrush(accent)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(12, self.height() / 2 - 13, 26, 26))
        icons.draw_icon(painter, self.icon_name, QRectF(17, self.height() / 2 - 8, 16, 16), "#FFFFFF", 2.0)

        painter.setPen(QColor("#F2F2F7"))
        font = QFont(self.theme.font_family or "sans-serif")
        font.setPointSizeF(10)
        painter.setFont(font)
        painter.drawText(rect.adjusted(48, 0, -14, 0), int(Qt.AlignmentFlag.AlignVCenter), self.text)


def toast(text: str, theme: Theme, *, icon: str = "check", duration: int = 2200) -> Toast:
    """快捷提示。若设置里关闭了界面动画，则不做淡入淡出（直接显示更长时间）。"""
    """快捷函数：显示一个提示并返回对象（对象由内部保持引用避免被回收）。"""
    widget = Toast(text, theme, icon=icon, duration=duration)
    widget.show_toast()
    return widget
