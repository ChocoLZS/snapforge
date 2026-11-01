"""工具条悬浮提示（HoverTip）：不依赖窗口激活状态的文字气泡.

## 为什么不用 QToolTip

截图工具条是 override-redirect 的独立顶层窗口，而截图期间键盘焦点始终由
遮罩窗口持有（``capture_overlay._grab_keyboard_focus`` 直接 ``XSetInputFocus``）。
Qt 只在**激活窗口**里派发 ``QEvent.ToolTip``：实测遮罩在前时，把鼠标移到工具条
按钮上，按钮只收到 ``Enter``/``MouseMove``，没有任何 ToolTip 事件，
``setToolTip()`` 设好的文案一条都显示不出来；手动 ``activateWindow()`` 之后
才正常。工具条上 30 多个图标全靠悬停说明，这条路径断了，等于图标没有说明。

## 本模块做什么

* :class:`HoverTip` —— 自绘顶层气泡：主题化圆角、透明无输入、绝不抢焦点；
* :class:`ToolTipController` —— 轮询光标位置 + 拦截子控件事件，找出光标下
  真正带提示的控件（**包括 disabled 按钮**，它们收不到鼠标事件），
  稳定悬停一小段时间后弹出气泡，并抑制 QToolTip 的原生提示避免重复。

轮询而不是纯事件：工具条的二级属性条会随工具重建控件，且禁用按钮不派发
``Enter``。每 90ms 比对一次 ``QApplication.widgetAt()`` 既覆盖这两点，
开销也只有一次 childAt 遍历。
"""

from __future__ import annotations

import time
import weakref
from typing import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QCursor, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QApplication, QToolTip, QWidget

from ..theme import Theme

__all__ = ["HoverTip", "ToolTipController"]

#: 鼠标进入控件后多久弹出（ms）。Qt 原生默认约 700ms；工具条按钮密集，
#: 450ms 既不误触也足够快。
DEFAULT_DELAY_MS = 450
#: 光标采样间隔（ms）
DEFAULT_POLL_MS = 90
#: 气泡与控件之间的间距（px）
_ANCHOR_GAP = 8
#: 光标离开控件到气泡消失的宽限（秒）。走过 1px 分隔线时不闪。
_HIDE_GRACE_S = 0.18


class HoverTip(QWidget):
    """主题化文字气泡：圆角、无边框、透明、不接收任何输入。"""

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        # 挂在宿主窗口下：宿主销毁时气泡自动跟着销毁，不会留下孤儿顶层窗口。
        super().__init__(parent)
        self.theme = theme
        self.text = ""
        #: 已经排了一次延迟抬升（避免每次改文案都重复排队）
        self._raise_pending = False
        metrics = dict(getattr(theme, "component_metrics", {}).get("tooltip", {}))
        self._pad_x = int(metrics.get("padX", 10))
        self._pad_y = int(metrics.get("padY", 6))
        self._radius = int(metrics.get("radius", 8))
        self._max_width = int(metrics.get("maxWidth", 320))
        self._font = theme.font("caption")
        self._font.setPixelSize(int(metrics.get("fontSize", theme.font_px("caption"))))

        self.setWindowTitle("SnapForge 提示")
        self.setWindowFlags(
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.BypassWindowManagerHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    # ------------------------------------------------------------------ #
    def size_for(self, text: str) -> tuple[int, int]:
        """按 maxWidth 折行后的气泡尺寸（逻辑像素）。"""
        metrics = QFontMetrics(self._font)
        max_text_width = max(40, self._max_width - 2 * self._pad_x)
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        flags |= int(Qt.TextFlag.TextWordWrap)
        bounds = metrics.boundingRect(QRect(0, 0, max_text_width, 10000), flags, text)
        width = min(max_text_width, max(40, bounds.width())) + 2 * self._pad_x
        height = max(metrics.height(), bounds.height()) + 2 * self._pad_y
        return int(width), int(height)

    def show_text(self, text: str, anchor: QRect, *,
                  host_rect: QRect | None = None) -> None:
        """在 ``anchor``（控件全局矩形）上方弹出；上方放不下时落到下方。

        ``host_rect`` 是宿主控件（工具条）的全局矩形。二级属性条上的控件位于
        工具条内部，若按控件自身向上弹，气泡会压住主行那一排图标；改成贴着
        **整个工具条的上沿**弹就不挡操作了。

        **改文案改尺寸时先收起再映射，不在已映射的窗口上 resize。**
        这是两个悬停场景的差别所在：单独悬停一个图标时窗口处于隐藏态，
        总是「按最终尺寸首次映射」，屏幕上一开始就是完整内容；而在图标之间
        滑动时窗口已经映射，旧实现直接 ``setFixedSize`` + ``move``，新尺寸的
        内容要等下一轮 expose 才画出来 —— 期间合成器手里还是旧尺寸的纹理，
        新增区域没有内容，看起来就是文字被切掉/被遮挡。先 hide 再改尺寸再
        show，让每次变文案都退回「全新映射」这条干净路径。
        """
        text = text.strip()
        if not text:
            self.hide()
            return
        self.text = text
        width, height = self.size_for(text)
        resized = (self.width(), self.height()) != (width, height)
        if resized and self.isVisible():
            self.hide()
        if resized:
            self.setFixedSize(width, height)
        position = self._placement(anchor, width, height, host_rect)
        self.move(position)
        if not self.isVisible():
            self.show()
        # 同步重绘：新尺寸的完整内容在本次调用返回前就画好，不留给下一轮事件循环。
        self.repaint()
        self._raise_native()
        # 刚重新映射的窗口可能被合成器/工具条在下一拍重新压下去；再补一次
        # 抬升，保证气泡始终在最上层（只影响堆叠，不改变内容）。
        if not self._raise_pending:
            self._raise_pending = True
            QTimer.singleShot(0, self._raise_again)

    def _raise_again(self) -> None:
        self._raise_pending = False
        if self.isVisible():
            self._raise_native()

    def _placement(self, anchor: QRect, width: int, height: int,
                   host_rect: QRect | None = None) -> QPoint:
        screen = QGuiApplication.screenAt(anchor.center())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        bounds = screen.geometry() if screen is not None else QRect(0, 0, 1280, 800)
        x = anchor.center().x() - width // 2
        top = host_rect.top() if host_rect is not None else anchor.top()
        bottom = host_rect.bottom() if host_rect is not None else anchor.bottom()
        y = top - height - _ANCHOR_GAP
        if y < bounds.top() + 4:
            # 工具条贴在屏幕顶部（窗口/全屏模式）时翻到下方
            y = bottom + _ANCHOR_GAP
        x = max(bounds.left() + 4, min(x, bounds.right() - width - 4))
        y = max(bounds.top() + 4, min(y, bounds.bottom() - height - 4))
        return QPoint(int(x), int(y))

    def _raise_native(self) -> None:
        """提到遮罩 / 工具条之上：三者都是 override-redirect，堆叠顺序得自己维护。

        只在真正的 X11 平台走原生路径。offscreen 测试平台下 ``winId()`` 不是
        X 窗口 ID，拿它去 ``XRaiseWindow`` 会直接段错误（实测），而且完全没必要。
        """
        self.raise_()
        if not QGuiApplication.platformName().startswith("xcb"):
            return
        try:
            from ...core.x11 import X11

            connection = X11.instance()
            if not connection.display_pointer:
                return
            connection.raise_window(int(self.winId()))
        except Exception:  # noqa: BLE001 - 非 X11 / 窗口尚未映射时退化为 Qt raise_
            pass

    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(self.theme.color("separator_on_material"), 1))
        painter.setBrush(self.theme.color("tooltip_bg"))
        painter.setOpacity(0.97)
        painter.drawRoundedRect(rect, self._radius, self._radius)
        painter.setOpacity(1.0)

        painter.setPen(self.theme.color("tooltip_text"))
        painter.setFont(self._font)
        text_rect = self.rect().adjusted(self._pad_x, self._pad_y,
                                         -self._pad_x, -self._pad_y)
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        flags |= int(Qt.TextFlag.TextWordWrap)
        painter.drawText(text_rect, flags, self.text)


class ToolTipController(QObject):
    """给一个宿主控件（及其全部子孙）提供悬停气泡.

    宿主通常是截图工具条：它自己不会激活，子控件又会被动态重建。
    """

    def __init__(self, host: QWidget, theme: Theme, *,
                 delay_ms: int = DEFAULT_DELAY_MS,
                 poll_ms: int = DEFAULT_POLL_MS,
                 enabled: Callable[[], bool] | None = None,
                 tip_provider: Callable[[QWidget], str] | None = None) -> None:
        super().__init__(host)
        self._host = host
        self._tip = HoverTip(theme, host)
        self._delay = max(0.0, delay_ms / 1000.0)
        self._enabled = enabled or (lambda: True)
        #: 可选的动态文案提供者：返回非空字符串时追加到控件自身 tooltip 后面。
        #: 工具条用它给「禁用按钮」补一句为什么不能点（例如「请先拖动框选区域」），
        #: 这样不用在每个状态切换点维护一份会过期的 tooltip 文本。
        self._tip_provider = tip_provider
        #: 已安装事件过滤器的子控件（弱引用，属性条重建时自动淘汰）
        self._watched: weakref.WeakSet[QWidget] = weakref.WeakSet()
        #: 当前光标下的提示控件
        self._current: QWidget | None = None
        #: 本次稳定悬停的起始时刻
        self._hover_since = 0.0
        #: 最近一次有提示控件的时刻（离开宽限用）
        self._last_target = 0.0
        #: 点击/菜单打开后暂时压住气泡，直到光标换到别的控件
        self._suppressed: QWidget | None = None
        #: 气泡当前的锚点（控件全局矩形）。工具条会随属性条高度变化而移动，
        #: 锚点变了就得收起重等，否则气泡悬在旧位置。
        self._anchor: QRect | None = None

        self._poll = QTimer(self)
        self._poll.setInterval(max(30, int(poll_ms)))
        self._poll.timeout.connect(self._on_poll)
        #: 属性条会随工具重建控件，新控件需要补装事件过滤器；但整棵控件树
        #: 每个采样周期都遍历一遍没必要 —— 每 9 次采样（约 0.8s）补扫一次。
        self._rescan_every = 9
        self._ticks = 0
        host.destroyed.connect(self._on_host_destroyed)

    # ------------------------------------------------------------------ #
    @property
    def tip(self) -> HoverTip:
        return self._tip

    def start(self) -> None:
        """宿主显示时调用。"""
        self._install_filters()
        self._tip.hide()
        if not self._poll.isActive():
            self._poll.start()

    def stop(self) -> None:
        """宿主隐藏/销毁时调用：立即收起气泡并停止采样。"""
        self._poll.stop()
        self._current = None
        self._suppressed = None
        self._hover_since = 0.0
        self._anchor = None
        self._tip.hide()

    def hide(self) -> None:
        """用户点击或菜单展开：先收起，光标不换控件就不再弹。"""
        self._suppressed = self._current
        self._tip.hide()
        self._anchor = None

    def raise_tip(self) -> None:
        """遮罩被提到前面之后，把正在显示的气泡重新提上来。"""
        if self._tip.isVisible():
            self._tip._raise_native()  # noqa: SLF001 - 同模块协作

    # ------------------------------------------------------------------ #
    # 目标解析
    # ------------------------------------------------------------------ #
    def resolve_target(self, widget: QWidget | None) -> QWidget | None:
        """从光标下的控件向上找第一个带 tooltip 文案的宿主子孙。"""
        host = self._host
        while widget is not None:
            if widget is host:
                return None
            try:
                if widget.toolTip().strip() or self._extra_hint(widget):
                    return widget
            except RuntimeError:  # 遍历途中控件被属性条重建销毁
                return None
            widget = widget.parentWidget()
        return None

    def _extra_hint(self, widget: QWidget) -> str:
        """动态补充文案（禁用原因等）；没接提供者就返回空。"""
        if self._tip_provider is None:
            return ""
        try:
            return str(self._tip_provider(widget) or "").strip()
        except Exception:  # noqa: BLE001 - 提示失败不得影响交互
            return ""

    def _text_for(self, target: QWidget) -> str:
        """控件自身 tooltip + 动态补充；两者都有时换行分隔，没文案返回空串。"""
        try:
            parts = [target.toolTip().strip(), self._extra_hint(target)]
        except RuntimeError:
            return ""
        return "\n".join(part for part in parts if part)

    def tip_target_at(self, global_pos: QPoint) -> QWidget | None:
        """返回 ``global_pos`` 下应当显示提示的控件（不可见/不属于宿主则 None）。"""
        host = self._host
        if not host.isVisible() or not self._enabled():
            return None
        widget = QApplication.widgetAt(global_pos)
        if widget is None:
            return None
        if widget is self._tip or self._tip.isAncestorOf(widget):
            # 气泡是 WindowTransparentForInput，正常不会出现在这里；真出现了
            # 说明光标在气泡覆盖范围内 —— 保持当前提示，不要闪掉。
            return self._current
        if widget is not host and not host.isAncestorOf(widget):
            return None
        return self.resolve_target(widget)

    # ------------------------------------------------------------------ #
    # 事件：点击收起、原生 tooltip 抑制、Enter 预热
    # ------------------------------------------------------------------ #
    def eventFilter(self, obj, event) -> bool:  # type: ignore[no-untyped-def]
        etype = event.type()
        if etype == QEvent.Type.ToolTip:
            # 原生 QToolTip 只在激活窗口里派发；真派发了也统一由我们自己画，
            # 避免出现两款气泡叠在一起。
            QToolTip.hideText()
            target = self.tip_target_at(QCursor.pos())
            if target is not None:
                self._show(target)
            return True
        if etype == QEvent.Type.MouseButtonPress:
            self.hide()
            return False
        if etype == QEvent.Type.Enter and isinstance(obj, QWidget):
            target = self._host if obj is self._host else self.resolve_target(obj)
            if target is None:
                return False
            self._note_target(target)
        return False

    def _install_filters(self) -> None:
        widgets = [self._host, *self._host.findChildren(QWidget)]
        for widget in widgets:
            if widget in self._watched:
                continue
            self._watched.add(widget)
            widget.installEventFilter(self)

    def _note_target(self, target: QWidget) -> None:
        now = time.monotonic()
        if target is self._suppressed:
            return
        self._last_target = now
        if target is self._current:
            return
        self._current = target
        if self._tip.isVisible():
            # 在两个按钮之间滑动：直接换文案，不重新等延迟
            self._show(target)
        else:
            self._hover_since = now

    # ------------------------------------------------------------------ #
    # 轮询
    # ------------------------------------------------------------------ #
    def _on_poll(self) -> None:
        if not self._host.isVisible():
            self.stop()
            return
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            # 拖拽中（框选、拖滑杆、调色板）不弹提示：光标扫过工具条时
            # 冒出一个气泡会挡住正在拖的选区，也容易误以为点击生效了。
            if self._tip.isVisible():
                self._tip.hide()
                self._anchor = None
            self._current = None
            self._suppressed = None
            self._hover_since = 0.0
            return
        self._ticks += 1
        if self._ticks % self._rescan_every == 1:
            self._install_filters()
        now = time.monotonic()
        target = self.tip_target_at(QCursor.pos())

        if target is None:
            if self._tip.isVisible() and now - self._last_target > _HIDE_GRACE_S:
                self._tip.hide()
                self._anchor = None
            self._current = None
            self._suppressed = None
            self._hover_since = 0.0
            return

        self._last_target = now
        if target is self._suppressed:
            if self._tip.isVisible():
                self._tip.hide()
                self._anchor = None
            return
        if target is not self._current:
            self._hover_since = now
            self._current = target
            if self._tip.isVisible():
                # 两个按钮之间滑动：直接换文案，不重新等延迟
                self._show(target)
                return
            # 首次命中：记下起点，落到下面统一判断延迟（delay=0 时本帧就弹）
        try:
            current_text = self._text_for(target)
            anchor = QRect(target.mapToGlobal(QPoint(0, 0)), target.size())
        except RuntimeError:
            self._current = None
            return
        if self._tip.isVisible():
            # 文案变了（工具组切换成员）或控件挪了（属性条改变工具条高度）：
            # 就地刷新；纯挪动时重等一次延迟，避免气泡跟着鼠标满屏跳。
            if current_text and current_text != self._tip.text:
                self._show(target)
            elif self._anchor != anchor:
                self._tip.hide()
                self._anchor = None
                self._hover_since = now
            return
        if now - self._hover_since >= self._delay:
            self._show(target)

    def _show(self, target: QWidget) -> None:
        try:
            text = self._text_for(target)
            if not text:
                self._tip.hide()
                self._anchor = None
                return
            anchor = QRect(target.mapToGlobal(QPoint(0, 0)), target.size())
            host_rect = QRect(self._host.mapToGlobal(QPoint(0, 0)), self._host.size())
        except RuntimeError:
            self._current = None
            return
        self._anchor = anchor
        self._tip.show_text(text, anchor, host_rect=host_rect)

    # ------------------------------------------------------------------ #
    def _on_host_destroyed(self, *_args) -> None:  # noqa: ANN002
        try:
            self._poll.stop()
            self._tip.hide()
            self._tip.deleteLater()
        except RuntimeError:  # pragma: no cover - 宿主销毁顺序异常时忽略
            pass
