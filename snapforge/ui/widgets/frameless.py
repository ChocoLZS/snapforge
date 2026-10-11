"""无边框窗口外壳：自定义标题栏 + 交给窗口管理器处理的拖动与缩放.

X11 下使用 ``QWindow.startSystemMove()`` / ``startSystemResize()``，由 KWin 负责真正的
移动与缩放（支持贴边、吸附、快捷键），比手工 SetGeometry 稳定得多。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QCursor, QMouseEvent, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import icons
from ..theme import Theme, with_alpha
from .controls import IconButton

__all__ = ["FramelessWindow", "TitleBar"]

_EDGE = 6  # 边缘拖拽热区宽度


class TitleBar(QWidget):
    """窗口标题栏：图标 + 标题 + 副标题 + 右侧窗口按钮。"""

    minimize_requested = Signal()
    maximize_requested = Signal()
    close_requested = Signal()

    def __init__(self, theme: Theme, title: str, *, icon_name: str = "region",
                 subtitle: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.setFixedHeight(40)
        self.setObjectName("SnapForgeTitleBar")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 8, 0)
        layout.setSpacing(8)

        self.icon_label = QLabel(self)
        self.icon_label.setPixmap(icons.pixmap(icon_name, theme.accent, 18))
        layout.addWidget(self.icon_label)

        self.title_label = QLabel(title, self)
        self.title_label.setStyleSheet(f"color: {theme.text}; font-size: 13px; font-weight: 600;")
        layout.addWidget(self.title_label)

        self.subtitle_label = QLabel(subtitle, self)
        self.subtitle_label.setStyleSheet(f"color: {theme.text_faint}; font-size: 12px;")
        layout.addWidget(self.subtitle_label)
        layout.addStretch(1)

        self.extra_area = QWidget(self)
        self.extra_layout = QHBoxLayout(self.extra_area)
        self.extra_layout.setContentsMargins(0, 0, 0, 0)
        self.extra_layout.setSpacing(4)
        layout.addWidget(self.extra_area)

        self.minimize_button = IconButton("minus", theme, tooltip="最小化", size=14)
        self.maximize_button = IconButton("fullscreen", theme, tooltip="最大化", size=14)
        self.close_button = IconButton("close", theme, tooltip="关闭", size=14)
        self.minimize_button.clicked.connect(self.minimize_requested.emit)
        self.maximize_button.clicked.connect(self.maximize_requested.emit)
        self.close_button.clicked.connect(self.close_requested.emit)
        for button in (self.minimize_button, self.maximize_button, self.close_button):
            layout.addWidget(button)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.theme.surface)
        painter.setPen(with_alpha(self.theme.border, 0.9))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)

    def add_widget(self, widget: QWidget) -> None:
        self.extra_layout.addWidget(widget)

    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.setText(text)


class FramelessWindow(QWidget):
    """带自绘标题栏的窗口，支持标题栏拖动与四边/四角缩放。"""

    def __init__(self, theme: Theme, title: str, *, icon_name: str = "region",
                 resizable: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._resizable = resizable
        self._drag_offset: QPoint | None = None
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setMouseTracking(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        # 每个顶层窗口都显式设图标：X11 任务栏读窗口自身的 _NET_WM_ICON，
        # 只在 QApplication 上设一次在部分窗口管理器下仍会显示默认图标。
        icons.apply_window_icon(self)
        self.title_bar = TitleBar(theme, title, icon_name=icon_name, parent=self)
        self.title_bar.minimize_requested.connect(self.showMinimized)
        self.title_bar.maximize_requested.connect(self.toggle_maximized)
        self.title_bar.close_requested.connect(self.close)
        root.addWidget(self.title_bar)

        self.body = QWidget(self)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(0)
        root.addWidget(self.body, 1)

        self.title_bar.installEventFilter(self)
        self.setStyleSheet(f"QWidget#SnapForgeFrameless {{ background: {theme.bg}; }}")

    # ------------------------------------------------------------------ #
    def install_body_layout(self, layout):  # type: ignore[no-untyped-def]
        """给 ``body`` 换上一个新布局。

        ``FramelessWindow`` 构造时已经给 ``body`` 装了一个纵向布局；子类若直接
        ``QLayout(self.body)``，Qt 会丢弃新布局并打印
        “Attempting to add QLayout ... which already has a layout”，
        结果整个界面元素全部堆在左上角。这里先把旧布局转交给临时 widget 解除绑定。
        """
        existing = self.body.layout()
        if existing is not None:
            QWidget().setLayout(existing)
        self.body_layout = layout
        self.body.setLayout(layout)
        return layout

    @staticmethod
    def fit_size(width: int, height: int, *, margin: int = 60) -> tuple[int, int]:
        """把期望尺寸收缩到**当前屏幕可用区域**内（防止窗口比屏幕还大而被挪走）。"""
        from PySide6.QtGui import QGuiApplication

        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is None:
            return width, height
        available = screen.availableGeometry()
        return (max(320, min(width, available.width() - margin)),
                max(240, min(height, available.height() - margin)))

    def toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
            self.title_bar.maximize_button.set_icon("fullscreen")
            self.title_bar.maximize_button.setToolTip("最大化")
        else:
            self.showMaximized()
            self.title_bar.maximize_button.set_icon("resize")
            self.title_bar.maximize_button.setToolTip("还原")

    def set_title(self, title: str) -> None:
        self.title_bar.title_label.setText(title)

    def set_subtitle(self, text: str) -> None:
        self.title_bar.set_subtitle(text)

    # ------------------------------------------------------------------ #
    def eventFilter(self, obj, event) -> bool:  # type: ignore[no-untyped-def]  # noqa: N802
        if obj is self.title_bar and self._resizable:
            if event.type() == event.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if event.position().y() < self.title_bar.height():
                    handle = self.windowHandle()
                    if handle is not None and not self.isMaximized():
                        handle.startSystemMove()
                        return True
            if event.type() == event.Type.MouseButtonDblClick:
                self.toggle_maximized()
                return True
        return super().eventFilter(obj, event)

    def _edges_at(self, position: QPoint) -> Qt.Edge:
        edges = Qt.Edge(0)
        if position.x() <= _EDGE:
            edges |= Qt.Edge.LeftEdge
        elif position.x() >= self.width() - _EDGE:
            edges |= Qt.Edge.RightEdge
        if position.y() <= _EDGE:
            edges |= Qt.Edge.TopEdge
        elif position.y() >= self.height() - _EDGE:
            edges |= Qt.Edge.BottomEdge
        return edges

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._resizable or self.isMaximized():
            return super().mouseMoveEvent(event)
        edges = self._edges_at(event.position().toPoint())
        cursors = {
            int(Qt.Edge.LeftEdge): Qt.CursorShape.SizeHorCursor,
            int(Qt.Edge.RightEdge): Qt.CursorShape.SizeHorCursor,
            int(Qt.Edge.TopEdge): Qt.CursorShape.SizeVerCursor,
            int(Qt.Edge.BottomEdge): Qt.CursorShape.SizeVerCursor,
            int(Qt.Edge.LeftEdge | Qt.Edge.TopEdge): Qt.CursorShape.SizeFDiagCursor,
            int(Qt.Edge.RightEdge | Qt.Edge.BottomEdge): Qt.CursorShape.SizeFDiagCursor,
            int(Qt.Edge.RightEdge | Qt.Edge.TopEdge): Qt.CursorShape.SizeBDiagCursor,
            int(Qt.Edge.LeftEdge | Qt.Edge.BottomEdge): Qt.CursorShape.SizeBDiagCursor,
        }
        self.setCursor(cursors.get(int(edges), Qt.CursorShape.ArrowCursor))
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if (self._resizable and event.button() == Qt.MouseButton.LeftButton
                and not self.isMaximized()):
            edges = self._edges_at(event.position().toPoint())
            if int(edges) and self.windowHandle() is not None:
                self.windowHandle().startSystemResize(edges)
                return
        super().mousePressEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.setCursor(Qt.CursorShape.ArrowCursor)
        super().leaveEvent(event)
