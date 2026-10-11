"""可复用的设置控件：色彩按钮、滑杆行、开关行、下拉行、分段选择、可折叠区块.

设置对话框与编辑器侧栏共用这批控件，保证全应用视觉与交互一致。
"""

from __future__ import annotations

from typing import Callable, Iterable, Sequence

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QSizePolicy, QSlider, QSpinBox, QToolButton,
                               QVBoxLayout, QWidget)

from .. import icons
from ..theme import Theme, with_alpha

__all__ = [
    "PanelSection", "ColorButton", "SliderRow", "SwitchRow", "ComboRow",
    "SegmentedControl", "NumberRow", "TextRow", "HintLabel", "Separator", "IconButton",
    "ButtonRow",
]


class Separator(QFrame):
    """一条细分隔线。"""

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(1)
        self.setStyleSheet(f"background: {with_alpha(theme.border, 0.65)};")


class HintLabel(QLabel):
    """次要说明文字。"""

    def __init__(self, text: str, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setWordWrap(True)
        self.setStyleSheet(f"color: {theme.text_faint}; font-size: 11px;")


class PanelSection(QWidget):
    """可折叠的区块标题 + 内容容器。"""

    def __init__(self, title: str, theme: Theme, *, expanded: bool = True,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._expanded = expanded
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.header = QToolButton(self)
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setChecked(expanded)
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setIcon(icons.icon("chevron-down", theme.text_muted, 14))
        self.header.setStyleSheet(f"""
            QToolButton {{
                background: transparent; border: none; color: {theme.text};
                font-weight: 600; font-size: 12px; padding: 4px 2px; text-align: left;
            }}
            QToolButton:hover {{ color: {theme.accent_hover}; }}
        """)
        self.header.toggled.connect(self._on_toggled)
        layout.addWidget(self.header)

        self.body = QWidget(self)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(2, 2, 2, 4)
        self.body_layout.setSpacing(8)
        self.body.setVisible(expanded)
        layout.addWidget(self.body)

    def _on_toggled(self, checked: bool) -> None:
        self._expanded = checked
        self.body.setVisible(checked)
        self.header.setIcon(icons.icon("chevron-down" if checked else "chevron-right",
                                       self.theme.text_muted, 14))

    def add(self, widget: QWidget) -> QWidget:
        self.body_layout.addWidget(widget)
        return widget

    def add_layout(self, layout) -> None:  # type: ignore[no-untyped-def]
        self.body_layout.addLayout(layout)

    def set_expanded(self, expanded: bool) -> None:
        self.header.setChecked(expanded)


class ColorButton(QToolButton):
    """点击弹出取色器；支持预设色板。"""

    color_changed = Signal(str)

    def __init__(self, color: str, theme: Theme, *, size: int = 24,
                 palette: Sequence[str] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._color = color
        self._size = size
        self._palette = list(palette) if palette else list(theme.palette)
        self.setFixedSize(QSize(size + 8, size + 8))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self._choose)

    def color(self) -> str:
        return self._color

    def set_color(self, color: str, *, emit: bool = True) -> None:
        self._color = color
        self.update()
        if emit:
            self.color_changed.emit(color)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(3, 3, -3, -3)
        painter.setPen(QColor(with_alpha(self.theme.border_strong, 0.9)))
        painter.setBrush(QColor(self._color))
        painter.drawRoundedRect(rect, 5, 5)

    def _choose(self) -> None:
        from PySide6.QtWidgets import QMenu, QWidgetAction

        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{ background: {self.theme.overlay}; border: 1px solid {self.theme.border};
                     border-radius: 8px; padding: 6px; }}
        """)
        holder = QWidget()
        grid = QHBoxLayout(holder)
        grid.setContentsMargins(4, 4, 4, 4)
        grid.setSpacing(4)
        for value in self._palette[:14]:
            button = QToolButton()
            button.setFixedSize(20, 20)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(
                f"QToolButton {{ background: {value}; border-radius: 4px; border: 1px solid rgba(0,0,0,0.35); }}"
                "QToolButton:hover { border: 2px solid #FFFFFF; }"
            )
            button.clicked.connect(lambda _=False, v=value: (self.set_color(v), menu.close()))
            grid.addWidget(button)
        action = QWidgetAction(menu)
        action.setDefaultWidget(holder)
        menu.addAction(action)
        menu.addSeparator()
        custom = menu.addAction(icons.icon("palette", self.theme.text, 16), "自定义颜色…")
        custom.triggered.connect(self._open_dialog)
        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def _open_dialog(self) -> None:
        color = QColorDialog.getColor(QColor(self._color), self, "选择颜色",
                                      QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if color.isValid():
            self.set_color(color.name(QColor.NameFormat.HexRgb))


class SliderRow(QWidget):
    """标签 + 滑杆 + 数值。"""

    value_changed = Signal(int)

    def __init__(self, label: str, theme: Theme, minimum: int = 0, maximum: int = 100,
                 value: int = 0, suffix: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._suffix = suffix
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.label = QLabel(label)
        self.label.setMinimumWidth(56)
        self.label.setStyleSheet(f"color: {theme.text_muted}; font-size: 12px;")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(minimum, maximum)
        self.slider.setValue(value)
        self.slider.valueChanged.connect(self._on_change)
        self.value_label = QLabel(f"{value}{suffix}")
        self.value_label.setFixedWidth(44)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.value_label.setStyleSheet(f"color: {theme.text}; font-size: 12px;")
        layout.addWidget(self.label)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.value_label)

    def _on_change(self, value: int) -> None:
        self.value_label.setText(f"{value}{self._suffix}")
        self.value_changed.emit(value)

    def value(self) -> int:
        return self.slider.value()

    def set_value(self, value: int) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(int(value))
        self.slider.blockSignals(False)
        self.value_label.setText(f"{int(value)}{self._suffix}")


class SwitchRow(QWidget):
    """标签 + 开关（用复选框伪装成开关，避免自绘带来的可访问性损失）。"""

    toggled = Signal(bool)

    def __init__(self, label: str, theme: Theme, checked: bool = False,
                 description: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        self.checkbox = QCheckBox(label)
        self.checkbox.setChecked(checked)
        self.checkbox.setStyleSheet(f"color: {theme.text}; font-size: 12px;")
        self.checkbox.toggled.connect(self.toggled.emit)
        row.addWidget(self.checkbox)
        row.addStretch(1)
        layout.addLayout(row)
        if description:
            layout.addWidget(HintLabel(description, theme))

    def isChecked(self) -> bool:  # noqa: N802
        return self.checkbox.isChecked()

    def setChecked(self, value: bool) -> None:  # noqa: N802
        self.checkbox.setChecked(value)


class ComboRow(QWidget):
    """标签 + 下拉框。"""

    current_changed = Signal(str)

    def __init__(self, label: str, theme: Theme, items: Iterable[tuple[str, str]] = (),
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.label = QLabel(label)
        self.label.setMinimumWidth(56)
        self.label.setStyleSheet(f"color: {theme.text_muted}; font-size: 12px;")
        self.combo = QComboBox()
        for value, text in items:
            self.combo.addItem(text, value)
        self.combo.currentIndexChanged.connect(
            lambda _: self.current_changed.emit(self.value())
        )
        self.combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.label)
        layout.addWidget(self.combo, 1)

    def value(self) -> str:
        return str(self.combo.currentData() or "")

    def set_value(self, value: str) -> None:
        index = self.combo.findData(value)
        if index >= 0:
            self.combo.setCurrentIndex(index)

    def set_items(self, items: Iterable[tuple[str, str]], *, keep: bool = True) -> None:
        current = self.value() if keep else ""
        self.combo.blockSignals(True)
        self.combo.clear()
        for value, text in items:
            self.combo.addItem(text, value)
        self.combo.blockSignals(False)
        if current:
            self.set_value(current)


class NumberRow(QWidget):
    """标签 + 数字输入。"""

    value_changed = Signal(int)

    def __init__(self, label: str, theme: Theme, minimum: int = 0, maximum: int = 9999,
                 value: int = 0, suffix: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.label = QLabel(label)
        self.label.setMinimumWidth(56)
        self.label.setStyleSheet(f"color: {theme.text_muted}; font-size: 12px;")
        self.spin = QSpinBox()
        self.spin.setRange(minimum, maximum)
        self.spin.setValue(value)
        if suffix:
            self.spin.setSuffix(f" {suffix}")
        self.spin.valueChanged.connect(self.value_changed.emit)
        layout.addWidget(self.label)
        layout.addWidget(self.spin, 1)

    def value(self) -> int:
        return self.spin.value()

    def set_value(self, value: int) -> None:
        self.spin.blockSignals(True)
        self.spin.setValue(int(value))
        self.spin.blockSignals(False)


class TextRow(QWidget):
    """标签 + 单行输入。"""

    text_changed = Signal(str)

    def __init__(self, label: str, theme: Theme, value: str = "", placeholder: str = "",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QLineEdit

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.label = QLabel(label)
        self.label.setMinimumWidth(56)
        self.label.setStyleSheet(f"color: {theme.text_muted}; font-size: 12px;")
        self.edit = QLineEdit(value)
        self.edit.setPlaceholderText(placeholder)
        self.edit.textChanged.connect(self.text_changed.emit)
        layout.addWidget(self.label)
        layout.addWidget(self.edit, 1)

    def value(self) -> str:
        return self.edit.text()

    def set_value(self, value: str) -> None:
        self.edit.blockSignals(True)
        self.edit.setText(value)
        self.edit.blockSignals(False)


class SegmentedControl(QWidget):
    """分段选择（背景类型、格式选择等）。"""

    changed = Signal(str)

    def __init__(self, theme: Theme, items: Sequence[tuple[str, str]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._buttons: dict[str, QPushButton] = {}
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        for index, (value, text) in enumerate(items):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setProperty("segment", True)
            button.clicked.connect(lambda _=False, v=value: self.set_value(v, emit=True))
            radius_left = "6px" if index == 0 else "0px"
            radius_right = "6px" if index == len(items) - 1 else "0px"
            button.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; border: 1px solid {theme.border};
                    border-left-width: {1 if index == 0 else 0}px;
                    border-top-left-radius: {radius_left}; border-bottom-left-radius: {radius_left};
                    border-top-right-radius: {radius_right}; border-bottom-right-radius: {radius_right};
                    color: {theme.text_muted}; padding: 5px 10px; font-size: 12px;
                }}
                QPushButton:hover {{ color: {theme.text}; }}
                QPushButton:checked {{ background: {theme.accent_solid}; color: #FFFFFF;
                                       border-color: {theme.accent_solid}; }}
            """)
            layout.addWidget(button)
            self._buttons[value] = button
        if items:
            self._buttons[items[0][0]].setChecked(True)

    def value(self) -> str:
        for value, button in self._buttons.items():
            if button.isChecked():
                return value
        return ""

    def set_value(self, value: str, *, emit: bool = False) -> None:
        for key, button in self._buttons.items():
            button.setChecked(key == value)
        if emit:
            self.changed.emit(value)


class IconButton(QToolButton):
    """图标按钮（带主题悬停样式）。"""

    def __init__(self, name: str, theme: Theme, tooltip: str = "", size: int = 18,
                 checkable: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._icon_name = name
        self.setIcon(icons.icon(name, theme.text, size))
        self.setIconSize(QSize(size, size))
        self.setToolTip(tooltip)
        self.setCheckable(checkable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(QSize(size + 14, size + 14))
        self.setStyleSheet(f"""
            QToolButton {{ background: transparent; border: none; border-radius: 7px; }}
            QToolButton:hover {{ background: {with_alpha(theme.text, 0.10)}; }}
            QToolButton:checked {{ background: {with_alpha(theme.accent, 0.30)}; }}
            QToolButton:disabled {{ opacity: 0.4; }}
        """)

    def set_icon(self, name: str, color: str | None = None) -> None:
        self._icon_name = name
        self.setIcon(icons.icon(name, color or self.theme.text, self.iconSize().width()))


class ButtonRow(QWidget):
    """一组左右排列的按钮。"""

    def __init__(self, theme: Theme, buttons: Sequence[tuple[str, str, Callable[[], None]]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.buttons: list[QPushButton] = []
        for text, icon_name, slot in buttons:
            button = QPushButton(icons.icon(icon_name, theme.text, 16), text)
            self.buttons.append(button)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet(f"""
                QPushButton {{ background: {theme.surface}; border: 1px solid {theme.border};
                               border-radius: 7px; color: {theme.text}; padding: 6px 10px;
                               font-size: 12px; }}
                QPushButton:hover {{ background: {with_alpha(theme.accent, 0.22)};
                                     border-color: {theme.accent}; }}
            """)
            button.clicked.connect(lambda _=False, s=slot: s())
            layout.addWidget(button)
        layout.addStretch(1)


def color_swatch(color: str, size: int = 16) -> QPixmap:
    """生成一枚色块图标（历史记录列表等处使用）。"""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(QColor(color))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(0, 0, size, size, 4, 4)
    painter.end()
    return pixmap


def icon_of(name: str, theme: Theme, size: int = 16) -> QIcon:
    return icons.icon(name, theme.text, size)
