"""长截图的浮动控制面板（HUD）+ 会话控制器.

## 关键设计取舍：**不做全屏遮罩**

旧的长截图会盖一层全屏遮罩。但用户驱动的长截图里，遮罩是**有害**的：

* 遮罩会抢走焦点/鼠标事件，用户就没法在目标窗口里拖滚动条、按 PageDown；
* PixPin 3.5.2.2 专门为长截图加了「鼠标穿透」且默认开启 ——
  一个自己合成滚轮事件的工具根本不需要这个选项，这反过来证明
  「选区必须让事件穿透到目标窗口」是这类功能的**必要条件**；
* 抓帧必须不含我们的 UI，否则拼出来的长图里会印着一块控制面板。

所以这里只放一个**小面板**，并且**尽量摆在选区之外**（`place_outside`）。
这样：目标窗口保持焦点、滚轮事件自然送达、抓帧天然干净 —— 三个问题一次解决。

只有当选区几乎占满整屏、面板无处可放时，才退化为「面板可能进入截图」，
并在面板上明确写出这条提示（不静默）。

## 与 08/10 号文档的对应

设计文档 §2.2 列了 8 个控件，本实现裁剪为 6 个（去掉方向切换 —— 本期只做垂直；
去掉位置指示条 —— 与预览缩略图信息重复），并补上必须可见的**缺口警告**。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..core.log import get_logger
from ..core.scroll.session import ScrollSession
from . import icons
from .theme import Theme, with_alpha

log = get_logger(__name__)

__all__ = ["ScrollHud", "ScrollCaptureController"]

_PANEL_WIDTH = 264
_PREVIEW_WIDTH = 96
_MARGIN = 12


class _Preview(QWidget):
    """已拼接长图的实时预览（降采样，**不是**全尺寸 QImage）。"""

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._image: QImage | None = None
        self.setFixedWidth(_PREVIEW_WIDTH)
        self.setMinimumHeight(120)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

    def set_array(self, array: Any) -> None:
        """接收 numpy 预览。

        画布内部存的是 **BGR**（直接来自抓帧的 BGRA 前三通道，零转换开销），
        所以这里用 ``Format_BGR888``；改成 ``Format_RGB888`` 会红蓝互换。
        """
        if array is None:
            return
        try:
            height, width = array.shape[:2]
            contiguous = array if array.flags["C_CONTIGUOUS"] else array.copy()
            # QImage 不持有 numpy 内存，必须 copy()
            self._image = QImage(contiguous.data, width, height, width * 3,
                                 QImage.Format.Format_BGR888).copy()
        except Exception as exc:  # noqa: BLE001 - 预览失败不该影响拼接
            log.debug("预览转换失败：%s", exc)
            return
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 6, 6)
        painter.fillPath(path, QColor(with_alpha(self.theme.bg, 0.85)))
        if self._image is None or self._image.isNull():
            painter.setPen(QColor(self.theme.text_faint))
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), "等待滚动")
            return
        painter.save()
        painter.setClipPath(path)
        # 整张缩略图塞进容器（长图会很扁，这是刻意的：要让用户看清"有多长了"）
        target = rect.adjusted(2, 2, -2, -2)
        scaled = self._image.size().scaled(target.size(),
                                           Qt.AspectRatioMode.KeepAspectRatio)
        x = target.x() + (target.width() - scaled.width()) // 2
        y = target.y() + (target.height() - scaled.height()) // 2
        painter.drawImage(QRect(x, y, scaled.width(), scaled.height()), self._image)
        painter.restore()
        painter.setPen(QPen(QColor(with_alpha(self.theme.border, 0.9)), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 6, 6)


class ScrollHud(QWidget):
    """浮在选区旁边的长截图控制面板。"""

    pause_toggled = Signal()
    finish_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, theme: Theme, *, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._paused = False
        self._outside = True

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.X11BypassWindowManagerHint   # override-redirect
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # 不抢焦点：目标窗口必须继续接收滚轮事件（§2.3 规则 A）
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        icons.apply_window_icon(self)
        self.setFixedWidth(_PANEL_WIDTH)
        self._build()

    # ------------------------------------------------------------------ #
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        title = QLabel("滚动长截图", self)
        title.setStyleSheet("color:#F2F2F7; font-size:13px; font-weight:700;"
                            " background: transparent;")
        layout.addWidget(title)
        # 文案随状态更新（静止抓帧引擎：状态即指引），统一由 set_state 驱动
        self.hint = QLabel("请在选区里滚动鼠标滚轮，画面停稳后自动拼接", self)
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#9A9AA8; font-size:11px; background: transparent;")
        layout.addWidget(self.hint)

        body = QHBoxLayout()
        body.setSpacing(10)
        self.preview = _Preview(self.theme, self)
        body.addWidget(self.preview)

        column = QVBoxLayout()
        column.setSpacing(4)
        self.size_label = QLabel("0 × 0 px", self)
        # 必须允许换行：dpr≠1 时尺寸行会带上「（逻辑 …）」，264px 宽的面板放不下，
        # 不允许换行就会被硬生生截断成「900 × 2455 px（逻辑 6」。
        self.size_label.setWordWrap(True)
        self.size_label.setStyleSheet("color:#F2F2F7; font-size:12px; font-weight:600;"
                                      " background: transparent;")
        # 尺寸用等宽数字，滚动时数字宽度不会跳动
        font = QFont(self.size_label.font())
        try:
            font.setFeature("tnum", 1)
        except Exception:  # noqa: BLE001
            pass
        self.size_label.setFont(font)
        column.addWidget(self.size_label)

        self.frames_label = QLabel("", self)
        self.frames_label.setStyleSheet("color:#9A9AA8; font-size:11px;"
                                        " background: transparent;")
        column.addWidget(self.frames_label)

        # 匹配状态指示（ShareX 三色状态机的本地化）：🟢 刚才一下拼上了 /
        # 🟡 拼上了但不太确定 / 🔴 没对上，放慢一点。颜色比文字更快被余光捕捉。
        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color:#9A9AA8; font-size:11px;"
                                        " background: transparent;")
        column.addWidget(self.status_label)

        self.gap_label = QLabel("", self)
        self.gap_label.setWordWrap(True)
        self.gap_label.setStyleSheet("color:#FF9F0A; font-size:11px;"
                                     " background: transparent;")
        column.addWidget(self.gap_label)
        column.addStretch(1)
        body.addLayout(column, 1)
        layout.addLayout(body)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.pause_button = self._button("暂停", "pause", self.pause_toggled.emit)
        self.finish_button = self._button("完成", "check", self.finish_requested.emit,
                                          primary=True)
        self.cancel_button = self._button("取消", "close", self.cancel_requested.emit,
                                          danger=True)
        for button in (self.pause_button, self.finish_button, self.cancel_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)

    def _button(self, text: str, icon_name: str, slot, *, primary: bool = False,  # noqa: ANN001
                danger: bool = False) -> QPushButton:
        button = QPushButton(text, self)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedHeight(30)
        button.setIcon(icons.icon(icon_name, "#FFFFFF" if primary else "#D8D8E2", 14))
        # 注意：每一段都必须是 f-string。混入普通字符串时 `}}` 不会被转义成 `}`，
        # 输出两个右花括号，Qt 会直接报 "Could not parse stylesheet"。
        if primary:
            style = (f"QPushButton {{ background:{self.theme.accent_solid}; border:none;"
                     f" border-radius:7px; color:#FFFFFF; font-size:12px; font-weight:600; }}"
                     f"QPushButton:hover {{ background:{self.theme.accent_solid_hover}; }}")
        else:
            color = self.theme.danger if danger else "#D8D8E2"
            style = (f"QPushButton {{ background:{with_alpha('#FFFFFF', 0.08)};"
                     f" border:1px solid {with_alpha('#FFFFFF', 0.14)}; border-radius:7px;"
                     f" color:{color}; font-size:12px; }}"
                     f"QPushButton:hover {{ background:{with_alpha('#FFFFFF', 0.16)}; }}")
        button.setStyleSheet(style)
        button.clicked.connect(lambda _=False: slot())
        return button

    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)
        # 材质化背景：alpha 0.94 保证在**任意**截图内容上文字都可读
        painter.fillPath(path, QColor(with_alpha(self.theme.tooltip_bg, 0.94)))
        painter.setPen(QPen(QColor(with_alpha("#FFFFFF", 0.12)), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 12, 12)

    # ------------------------------------------------------------------ #
    def set_progress(self, height: int, width: int, frames: int, dpr: float = 1.0) -> None:
        # 物理像素是权威值（匹配与拼接都在这个空间），逻辑尺寸只作参考。
        # 两个值分开写，避免 dpr≠1 时挤成一行被截断。
        self.size_label.setText(f"{width} × {height} px")
        if abs(dpr - 1.0) > 0.01:
            self.frames_label.setText(
                f"{frames} 帧 · 逻辑 {int(width / dpr)} × {int(height / dpr)}")
        else:
            self.frames_label.setText(f"{frames} 帧")

    #: 状态码 → 指示灯（ShareX 三色状态机）：绿=拼上了，黄=拼上但不确定，
    #: 红=没对上。恢复成中性灰的时机交给下一条状态，不闪回。
    _STATUS_MARKS = {
        "ok": ("● 拼接成功", "#30D158"),
        "best_guess": ("● 拼接成功（不确定）", "#FFD60A"),
        "failed": ("● 没对上，放慢一点", "#FF453A"),
        "gap": ("● 内容缺失", "#FF453A"),
        "rollback": ("↩ 已往回退", "#9A9AA8"),
        "bottom": ("✔ 到底了", "#30D158"),
        "done": ("✔ 完成", "#30D158"),
    }

    def set_state(self, code: str, message: str) -> None:
        if message:
            self.hint.setText(message)
        mark = self._STATUS_MARKS.get(code)
        if mark is not None:
            text, color = mark
            self.status_label.setText(text)
            self.status_label.setStyleSheet(f"color:{color}; font-size:11px;"
                                            " background: transparent;")
        elif code in ("capturing", "paused", "waiting"):
            self.status_label.setText("")
        if code == "gap":
            self.gap_label.setText("⚠ 此处内容缺失")
            self.gap_label.setStyleSheet("color:#FF9F0A; font-size:11px;"
                                         " background: transparent;")
        else:
            self.gap_label.setText("")

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self.pause_button.setText("继续" if paused else "暂停")
        self.pause_button.setIcon(icons.icon("play" if paused else "pause", "#D8D8E2", 14))
        if paused:
            self.hint.setText("已暂停：滚动不会拼接")
        else:
            self.hint.setText("请在选区里滚动鼠标滚轮，画面停稳后自动拼接")

    def set_outside_warning(self, outside: bool) -> None:
        """面板是否成功避开了选区；否的时候必须让用户知道。"""
        self._outside = bool(outside)
        if not outside:
            self.gap_label.setText("⚠ 选区太大，面板可能出现在长图里")
            self.gap_label.setStyleSheet("color:#FF9F0A; font-size:11px;"
                                         " background: transparent;")

    # ------------------------------------------------------------------ #
    def place_outside(self, region: QRect, screen: QRect) -> bool:
        """把面板摆到选区**之外**。返回 False 表示无处可放（会进入截图）。

        依次尝试：选区右侧 → 左侧 → 下方 → 上方。都不行就压在选区右下角并回报 False。
        """
        self.adjustSize()
        width, height = self.width(), self.height()

        def fits(candidate: QRect) -> bool:
            if not screen.contains(candidate):
                return False
            return not candidate.intersects(region)

        candidates = [
            QRect(region.right() + _MARGIN, region.top(), width, height),
            QRect(region.left() - width - _MARGIN, region.top(), width, height),
            QRect(region.left(), region.bottom() + _MARGIN, width, height),
            QRect(region.left(), region.top() - height - _MARGIN, width, height),
        ]
        for candidate in candidates:
            if fits(candidate):
                self.move(candidate.topLeft())
                return True

        # 无处可放：贴到屏幕右下角，并明确告诉用户
        fallback = QPoint(max(screen.left() + 8, screen.right() - width - 8),
                          max(screen.top() + 8, screen.bottom() - height - 8))
        self.move(fallback)
        return False

    # ------------------------------------------------------------------ #
    def keyPressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        key = event.key()
        if key == Qt.Key.Key_Space:
            self.pause_toggled.emit()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finish_requested.emit()
        elif key == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
        else:
            super().keyPressEvent(event)


class ScrollCaptureController(QObject):
    """把 :class:`ScrollSession` 与 :class:`ScrollHud` 接起来。

    UI 层（``app.py``）只需要 ``start()``，然后接 :attr:`finished` /
    :attr:`failed` 两个信号。
    """

    #: 成功：``(QImage, message)``
    finished = Signal(object, str)
    #: 失败：中文说明
    failed = Signal(str)

    def __init__(self, theme: Theme, *, dpr: float = 1.0,
                 origin: tuple[int, int] = (0, 0), parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.dpr = float(dpr) or 1.0
        self.origin = origin
        self.session: ScrollSession | None = None
        self.hud: ScrollHud | None = None
        self._document = None

    # ------------------------------------------------------------------ #
    def start(self, region_logical: tuple[int, int, int, int], *,
              screen_rect: QRect | None = None) -> bool:
        if self.session is not None:
            log.warning("长截图已经在进行中")
            return False
        x, y, width, height = (int(v) for v in region_logical)
        if width < 24 or height < 24:
            self.failed.emit("选区太小，无法长截图")
            return False

        hud = self.hud = ScrollHud(self.theme)
        hud.pause_toggled.connect(self._on_pause)
        hud.finish_requested.connect(self._on_finish)
        hud.cancel_requested.connect(self._on_cancel)
        region = QRect(x, y, width, height)
        area = screen_rect or QRect(0, 0, int(width * 2), int(height * 2))
        outside = hud.place_outside(region, area)
        hud.show()
        hud.raise_()
        if not outside:
            hud.set_outside_warning(False)

        session = self.session = ScrollSession(region_logical, dpr=self.dpr,
                                               origin=self.origin, parent=self)
        session.progress.connect(self._on_progress)
        session.state_changed.connect(hud.set_state)
        session.preview.connect(hud.preview.set_array)
        session.finished.connect(self._on_finished)
        session.start()
        return True

    # ------------------------------------------------------------------ #
    def _on_progress(self, height: int, width: int, frames: int) -> None:
        if self.hud is not None:
            self.hud.set_progress(height, width, frames, self.dpr)

    def _on_pause(self) -> None:
        if self.session is None:
            return
        self.session.toggle_pause()
        if self.hud is not None:
            self.hud.set_paused(self.session.paused)

    def _on_finish(self) -> None:
        if self.session is not None:
            self.session.stop()

    def _on_cancel(self) -> None:
        if self.session is not None:
            self.session.cancel()

    def _on_finished(self, document) -> None:  # noqa: ANN001
        self._teardown_ui()
        self.session = None
        if document is None or not getattr(document, "ok", False):
            message = getattr(document, "message", "") or "长截图失败"
            self.failed.emit(message)
            return
        image = ScrollSession.to_qimage(document)
        if image.isNull():
            self.failed.emit("长截图结果为空")
            return
        self._document = document
        self.finished.emit(image, document.message or "拼接完成")

    def _teardown_ui(self) -> None:
        hud, self.hud = self.hud, None
        if hud is not None:
            hud.hide()
            hud.deleteLater()

    def is_active(self) -> bool:
        return self.session is not None

    def stop(self) -> None:
        if self.session is not None:
            self.session.stop()

    def cancel(self) -> None:
        if self.session is not None:
            self.session.cancel()
