"""延时截图倒计时浮层。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..theme import Theme

__all__ = ["CountdownOverlay"]


class CountdownOverlay(QWidget):
    """屏幕中央的大号倒计时，可点击/Esc 取消。"""

    finished = Signal()
    cancelled = Signal()

    def __init__(self, seconds: int, theme: Theme) -> None:
        super().__init__(None)
        self.theme = theme
        self.remaining = max(1, int(seconds))
        from .. import icons as _icons
        _icons.apply_window_icon(self)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        size = 168
        screen = QGuiApplication.primaryScreen()
        geometry = screen.geometry() if screen else None
        if geometry is not None:
            self.setGeometry(
                geometry.x() + (geometry.width() - size) // 2,
                geometry.y() + (geometry.height() - size) // 2,
                size,
                size,
            )
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._timer.start()

    def _tick(self) -> None:
        self.remaining -= 1
        if self.remaining <= 0:
            self._timer.stop()
            self.hide()
            self.close()
            self.finished.emit()
            return
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(16, 16, 22, 214))
        painter.drawEllipse(rect)

        accent = QColor(self.theme.accent)
        pen = QPen(accent, 4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        span = int(360 * 16 * (self.remaining / max(1, self._total))) if hasattr(self, "_total") else 360 * 16
        if not hasattr(self, "_total"):
            self._total = self.remaining
            span = 360 * 16
        painter.drawArc(rect.adjusted(5, 5, -5, -5), 90 * 16, -span)

        font = QFont(self.theme.font_family or "sans-serif")
        font.setPointSizeF(46)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), str(self.remaining))

        font.setPointSizeF(9)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, 150))
        painter.drawText(rect.adjusted(0, 52, 0, 0), int(Qt.AlignmentFlag.AlignCenter), "点击取消")

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self._timer.stop()
        self.hide()
        self.close()
        self.cancelled.emit()

    def keyPressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._timer.stop()
            self.hide()
            self.close()
            self.cancelled.emit()
