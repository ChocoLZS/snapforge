"""就地文字输入弹窗（覆盖层里输入标注文字用）。

焦点模型（很重要，曾经整个文字功能都坏在这里）
------------------------------------------------
截图遮罩是 override-redirect 全屏窗口，并用 ``XSetInputFocus`` 直接持有
X 键盘焦点（见 ``capture_overlay._grab_keyboard_focus``）。本弹窗如果只靠
``activateWindow()``（一个**经窗口管理器**的请求）去要焦点，遮罩不会放手，
用户敲的每个键仍在进遮罩 —— Enter 变成「确认截图」、字母变成「切工具」、
画面看起来就是「没法输入文字」。

所以分层负责：

* 控制层（``CaptureOverlay._prompt_text``）：show 之后像对待工具条一样，
  X11 ``raise_window`` 提到遮罩之上 + ``set_input_focus`` 直接把焦点打进来，
  带校验重试；弹窗关闭后把焦点还给遮罩。
* 本类：窗口 flags 与工具条一致（绕过 WM，否则 KWin 不会让我们盖住遮罩），
  并把 Qt 层的输入焦点交给编辑框。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QTextEdit, QVBoxLayout,
                               QWidget)

from ...core.annotate import Shape
from ..theme import Theme, with_alpha

__all__ = ["TextInputPopup"]


class TextInputPopup(QWidget):
    """一个轻量的无边框文字输入框，回车提交、Esc 取消。"""

    committed = Signal(object)
    cancelled = Signal()

    def __init__(self, theme: Theme, shape: Shape, parent: QWidget | None = None, *,
                 bypass_window_manager: bool = False) -> None:
        super().__init__(parent)
        self.theme = theme
        self.shape = shape
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        if bypass_window_manager:
            # 截图遮罩场景专用：遮罩是 override-redirect 窗口，弹窗必须同样绕过 WM
            # 才能被 X11 raise 盖在遮罩上、被 set_input_focus 抢到焦点。
            # 编辑器等普通窗口场景不要开 —— OR 窗口点下去 WM 不会给它焦点。
            flags |= Qt.WindowType.BypassWindowManagerHint
        self.setWindowFlags(flags)
        # 输入法（fcitx/ibus）挂在窗口上；不开这个，中文候选框根本不出现
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(360)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel = QWidget(self)
        panel.setObjectName("TextPanel")
        panel.setStyleSheet(f"""
            QWidget#TextPanel {{
                background: {with_alpha(theme.tooltip_bg, 0.97)};
                border: 1px solid {with_alpha('#FFFFFF', 0.12)};
                border-radius: 12px;
            }}
            QTextEdit {{
                background: {with_alpha('#FFFFFF', 0.06)};
                border: 1px solid {with_alpha('#FFFFFF', 0.10)};
                border-radius: 8px;
                color: #F2F2F7;
                padding: 6px;
            }}
            QLabel {{ color: #9C9CAB; }}
        """)
        outer.addWidget(panel)

        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        self.editor = QTextEdit(panel)
        self.editor.setPlaceholderText("输入文字…（Enter 确认，Shift+Enter 换行）")
        self.editor.setFixedHeight(78)
        self.editor.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        # 所见即所得：编辑框字体与最终渲染同一份 QFont（字族/字号/粗斜体一致），
        # 文字颜色也同步 —— 曾经编辑框永远是 11pt 灰白字，确认后却按 22px 标注色
        # 渲染，输入时根本猜不到结果长什么样。
        self.editor.setFont(shape.font())
        self.editor.setStyleSheet(
            self.editor.styleSheet() + f"\nQTextEdit {{ color: {shape.style.color}; }}")
        layout.addWidget(self.editor)

        row = QHBoxLayout()
        row.setSpacing(8)
        hint = QLabel("字号、颜色、字体在下方工具条调整", panel)
        hint.setStyleSheet("font-size:9pt;")
        row.addWidget(hint)
        row.addStretch(1)
        cancel = QPushButton("取消", panel)
        cancel.clicked.connect(self._cancel)
        row.addWidget(cancel)
        confirm = QPushButton("确定", panel)
        confirm.setProperty("primary", True)
        confirm.clicked.connect(self._commit)
        row.addWidget(confirm)
        layout.addLayout(row)

        self.editor.installEventFilter(self)

    # ------------------------------------------------------------------ #
    def eventFilter(self, obj, event) -> bool:  # type: ignore[no-untyped-def]  # noqa: N802
        if obj is self.editor and event.type() == event.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                # 输入法组词中（候选框开着）：这个 Return 是「确认候选词」，
                # 必须交还给输入法，不能当成提交 —— 否则中文打字每打一个词
                # 就直接把标注提交了。
                if QGuiApplication.inputMethod().isVisible():
                    return False
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    return False
                self._commit()
                return True
            if event.key() == Qt.Key.Key_Escape:
                self._cancel()
                return True
        return super().eventFilter(obj, event)

    def show_near(self, position: QPoint, *, bounds: QRect | None = None) -> None:
        """显示在 ``position``（全局坐标）附近；``bounds`` 给定时钳进屏幕范围。"""
        self.adjustSize()
        target = QPoint(position)
        if bounds is not None and not bounds.isNull():
            target.setX(max(bounds.left() + 8,
                            min(target.x(), bounds.right() - self.width() - 8)))
            target.setY(max(bounds.top() + 8,
                            min(target.y(), bounds.bottom() - self.height() - 8)))
        self.move(target)
        self.show()
        self.raise_()
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def focusEditor(self) -> None:
        self.raise_()
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def _commit(self) -> None:
        text = self.editor.toPlainText()
        self.shape.text = text
        self.hide()
        self.close()
        self.committed.emit(self.shape)

    def _cancel(self) -> None:
        self.hide()
        self.close()
        self.cancelled.emit()
