"""录制界面：录制中的浮动词条、区域高亮边框与录制控制器.

三层职责：

* :class:`RecordingBar` —— 录制中的浮动词条（计时 / 暂停 / 停止 / 静音提示），可拖动；
* :class:`RegionBorderOverlay` —— 正在录制区域的高亮边框，**鼠标完全穿透**，
  且边框画在录制区域**之外**，不会被录进画面；
* :class:`RecordingController` —— 把「倒计时 → 开始录制 → 控制条 → 停止保存」串起来，
  应用层只需要调用 :meth:`RecordingController.start_region` /
  :meth:`RecordingController.start_fullscreen` / :meth:`RecordingController.stop`。

坐标系：控制器的入参 ``rect`` 是**原生像素**（与 :mod:`snapforge.core.capture` 一致），
界面窗口用 Qt 逻辑坐标，转换集中在 :func:`native_to_logical`。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..core.capture import CaptureManager
from ..core.clipboard import set_clipboard_media, set_clipboard_text
from ..core.log import get_logger
from ..core.recorder import RecordingOptions, ScreenRecorder, format_duration
from . import icons
from .overlay.toolbar import ToolButton
from .theme import Theme
from .widgets.countdown import CountdownOverlay
from .widgets.toast import toast

if TYPE_CHECKING:  # pragma: no cover
    from ..core.config import Settings
    from ..core.platform import Capabilities

log = get_logger(__name__)

__all__ = ["RecordingBar", "RegionBorderOverlay", "RecordingController", "AUDIO_LABELS"]

#: 音频来源 → 界面文案（静音提示用）
AUDIO_LABELS: dict[str, str] = {
    "none": "无声音",
    "system": "系统音",
    "mic": "麦克风",
    "both": "系统音 + 麦克风",
}

#: 音频来源 → 图标
_AUDIO_ICONS: dict[str, str] = {
    "none": "mute",
    "system": "volume",
    "mic": "mic",
    "both": "volume",
}

_MONITORS: list | None = None


def reset_screen_cache() -> None:
    """清空显示器几何缓存（每次开始录制时调用，兼容热插拔 / 改分辨率）。"""
    global _MONITORS
    _MONITORS = None


def _monitors() -> list:  # type: ignore[type-arg]
    """当前显示器列表（惰性缓存，失败时返回空列表）。"""
    global _MONITORS
    if _MONITORS is None:
        try:
            _MONITORS = list(CaptureManager().monitors)
        except Exception as exc:  # noqa: BLE001 - 屏幕信息拿不到时必须能降级
            log.warning("获取显示器信息失败，按 1:1 处理坐标：%s", exc)
            _MONITORS = []
    return _MONITORS


def native_to_logical(x: int, y: int, width: int, height: int) -> QRect:
    """原生像素矩形 → Qt 逻辑坐标矩形（多屏 + HiDPI 缩放安全）。"""
    for monitor in _monitors():
        scale = float(getattr(monitor, "scale", 1.0) or 1.0)
        if monitor.x <= x < monitor.x + monitor.width and monitor.y <= y < monitor.y + monitor.height:
            return QRect(
                round(monitor.logical_x + (x - monitor.x) / scale),
                round(monitor.logical_y + (y - monitor.y) / scale),
                max(1, round(width / scale)),
                max(1, round(height / scale)),
            )
    return QRect(int(x), int(y), max(1, int(width)), max(1, int(height)))


def _short(text: str, limit: int = 68) -> str:
    """提示气泡只显示第一行前若干字（ffmpeg 的 stderr 尾部不该撑爆气泡）。"""
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else "录制失败"
    return first if len(first) <= limit else first[: limit - 1] + "…"


# --------------------------------------------------------------------------- #
# 录制中的浮动词条
# --------------------------------------------------------------------------- #
class RecordingBar(QWidget):
    """录制中的浮动词条：计时、暂停/继续、停止、静音提示；可拖动；无边框置顶。"""

    stop_requested = Signal()
    pause_requested = Signal()
    resume_requested = Signal()

    HEIGHT = 52
    DOT_SIZE = 12

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._paused = False
        self._busy = False
        self._blink = True
        self._drag_offset: QPoint | None = None

        self.setObjectName("RecordingBar")
        # 与截图工具条（CaptureToolbar）保持同一套窗口策略：无边框 + 置顶 + 绕过窗口管理器。
        # 绕过 WM 让 X11 下用 move() 精确定位且不会被 WM 重新摆布（多屏坐标算得准）。
        from . import icons as _icons
        _icons.apply_window_icon(self)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.BypassWindowManagerHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(self.HEIGHT)
        self.setMinimumWidth(260)
        self.setCursor(Qt.CursorShape.SizeAllCursor)

        self._build()

        # 录制指示点的呼吸动画（暂停时停止闪烁）
        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(620)
        self._blink_timer.timeout.connect(self._toggle_blink)
        self._blink_timer.start()

    # ------------------------------------------------------------------ #
    def _build(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16 + self.DOT_SIZE + 6, 8, 12, 8)
        layout.setSpacing(10)

        text_column = QVBoxLayout()
        text_column.setContentsMargins(0, 0, 0, 0)
        text_column.setSpacing(1)
        self.title_label = QLabel("录制中", self)
        self.title_label.setStyleSheet(
            f"color: {self.theme.text}; font-size: 10pt; font-weight: 700; background: transparent;"
        )
        self.note_label = QLabel("", self)
        self.note_label.setStyleSheet(
            f"color: {self.theme.text_muted}; font-size: 8.5pt; background: transparent;"
        )
        self.note_label.hide()
        text_column.addWidget(self.title_label)
        text_column.addWidget(self.note_label)
        layout.addLayout(text_column)
        layout.addStretch(1)

        self.time_label = QLabel("00:00", self)
        font = QFont(self.theme.font_family or "monospace")
        font.setPointSizeF(15)
        font.setBold(True)
        self.time_label.setFont(font)
        self.time_label.setStyleSheet(
            f"color: {self.theme.text}; background: transparent; letter-spacing: 1px;"
        )
        layout.addWidget(self.time_label)

        self.pause_button = ToolButton("pause", "暂停 / 继续", size=30, icon_size=18)
        self.pause_button.clicked.connect(self._on_pause_clicked)
        layout.addWidget(self.pause_button)

        self.stop_button = ToolButton("stop", "停止 (Ctrl+Alt+P)", size=30, icon_size=18,
                                      color=self.theme.danger)
        self.stop_button.clicked.connect(self._on_stop_clicked)
        layout.addWidget(self.stop_button)

    # ------------------------------------------------------------------ #
    # 公开 API
    # ------------------------------------------------------------------ #
    def set_elapsed(self, seconds: float) -> None:
        """更新计时显示（``MM:SS`` / ``H:MM:SS``）。"""
        self.time_label.setText(format_duration(seconds))

    def set_paused(self, paused: bool) -> None:
        """切换暂停/继续外观。"""
        self._paused = bool(paused)
        self.pause_button.setIcon(
            icons.icon("play" if self._paused else "pause", "#E8E8EF", 18)
        )
        self.pause_button.setToolTip(
            "继续录制" if self._paused else "暂停录制"
        )
        if self._paused:
            self._blink_timer.stop()
        else:
            self._blink_timer.start()
        self._blink = True
        self.update()

    def set_muted_note(self, text: str) -> None:
        """设置副标题（静音提示 / 音频来源）。空字符串表示隐藏。"""
        self.note_label.setText(text or "")
        self.note_label.setVisible(bool(text))
        self.adjustSize()

    def set_text(self, text: str) -> None:
        """设置主标题，例如“录制中 · 1920×1080 · 30fps”。"""
        self.title_label.setText(text or "录制中")
        self.adjustSize()

    def set_busy(self, busy: bool) -> None:
        """收尾阶段（GIF 转码等）禁用暂停/停止按钮。"""
        self._busy = bool(busy)
        self.pause_button.setEnabled(not busy)
        self.stop_button.setEnabled(not busy)

    def is_paused(self) -> bool:
        return self._paused

    # ------------------------------------------------------------------ #
    # 交互
    # ------------------------------------------------------------------ #
    def _on_pause_clicked(self) -> None:
        if self._busy:
            return
        (self.resume_requested if self._paused else self.pause_requested).emit()

    def _on_stop_clicked(self) -> None:
        if not self._busy:
            self.stop_requested.emit()

    def _toggle_blink(self) -> None:
        self._blink = not self._blink
        self.update()

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self._drag_offset = None

    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor(255, 255, 255, 28), 1))
        painter.setBrush(QColor(16, 16, 22, 240))
        painter.drawRoundedRect(rect, self.theme.toolbar_radius, self.theme.toolbar_radius)

        # 录制指示点：录制中红色呼吸，暂停时变成暗黄常亮
        if self._paused:
            color = QColor(self.theme.warning)
        else:
            color = QColor(self.theme.danger)
            color.setAlpha(255 if self._blink else 90)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        size = self.DOT_SIZE
        top = (self.height() - size) / 2
        painter.drawEllipse(QRect(16, int(top), size, size))


# --------------------------------------------------------------------------- #
# 正在录制的区域边框
# --------------------------------------------------------------------------- #
class RegionBorderOverlay(QWidget):
    """录制时高亮显示正在录制的区域边框.

    鼠标完全穿透、不抢焦点；边框绘制在录制矩形**之外**的一圈留白里，
    因此不会污染录制的画面内容。

    窗口做成 **override-redirect**（``BypassWindowManagerHint``），与截图工具条一致：
    X11 上不会被窗口管理器重新摆放、也不会出现“托管窗口 + raise_() 导致
    窗口始终未映射”的竞态（Qt 6.9 + KWin 实测）。
    """

    #: 边框线条宽度（逻辑像素）
    BORDER_WIDTH = 3
    #: 边框与录制区域之间的留白
    MARGIN = 5

    def __init__(
        self,
        theme: Theme,
        rect: tuple[int, int, int, int],
        parent: QWidget | None = None,
        *,
        color: str = "",
        width: int = BORDER_WIDTH,
    ) -> None:
        super().__init__(parent)
        self.theme = theme
        self._color = color or theme.danger
        self._width = max(1, int(width))
        self._rect = tuple(int(value) for value in rect)
        self._phase = 0.0

        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.BypassWindowManagerHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        # 呼吸动画让“正在录制”一眼可见；40ms ≈ 25fps，开销可忽略
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._pulse)
        self._timer.start()

        self.update_rect(rect)

    # ------------------------------------------------------------------ #
    def update_rect(self, rect: tuple[int, int, int, int]) -> None:
        """更新高亮区域（原生像素坐标）。"""
        self._rect = tuple(int(value) for value in rect)
        inner = native_to_logical(*self._rect)
        pad = self._width + self.MARGIN
        self.setGeometry(inner.adjusted(-pad, -pad, pad, pad))
        self.update()

    def set_color(self, color: str) -> None:
        """设置边框颜色（来自 ``record.region_border_color``）。"""
        if color:
            self._color = color
            self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pad = self._width + self.MARGIN
        frame = self.rect().adjusted(pad // 2, pad // 2, -pad // 2, -pad // 2)

        color = QColor(self._color)
        # 外发光：让边框在浅色背景上也清晰
        glow = QColor(color)
        glow.setAlpha(int(46 + 34 * self._phase))
        painter.setPen(QPen(glow, self._width + 6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(frame, 4, 4)

        color.setAlpha(int(215 + 40 * self._phase))
        painter.setPen(QPen(color, self._width))
        painter.drawRoundedRect(frame, 3, 3)

    def _pulse(self) -> None:
        self._phase = (self._phase + 0.05) % 1.0
        self.update()


# --------------------------------------------------------------------------- #
# 录制控制器
# --------------------------------------------------------------------------- #
class RecordingController(QObject):
    """把倒计时 → 开始录制 → 控制条 → 停止保存 串起来的控制器."""

    finished = Signal(str)   # 输出路径（用户取消则为空字符串）
    failed = Signal(str)

    def __init__(
        self,
        settings: "Settings",
        theme: Theme,
        capabilities: "Capabilities | None" = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.theme = theme
        self.capabilities = capabilities

        self._recorder: ScreenRecorder | None = None
        self._bar: RecordingBar | None = None
        self._border: RegionBorderOverlay | None = None
        self._countdown: CountdownOverlay | None = None
        self._options: RecordingOptions | None = None
        self._rect: tuple[int, int, int, int] | None = None
        self._active = False
        self._paused = False

    # ------------------------------------------------------------------ #
    # 公开 API
    # ------------------------------------------------------------------ #
    def start_region(self, rect: tuple[int, int, int, int], *, countdown: int | None = None) -> None:
        """开始区域录制。``countdown=None`` 时使用 ``settings.record.countdown``。"""
        if self._active:
            log.warning("已有录制在进行中，忽略本次 start_region()")
            return
        try:
            rect = tuple(int(value) for value in rect)  # type: ignore[assignment]
        except (TypeError, ValueError):
            self._fail("录制区域无效，请重新框选")
            return
        if len(rect) != 4 or rect[2] < 8 or rect[3] < 8:  # type: ignore[arg-type]
            self._fail("录制区域太小（至少 8×8 像素），请重新框选")
            return

        seconds = int(self.settings.record.countdown if countdown is None else countdown)
        reset_screen_cache()
        self._rect = rect  # type: ignore[assignment]
        self._active = True
        self._paused = False

        if seconds > 0:
            overlay = CountdownOverlay(seconds, self.theme)
            overlay.finished.connect(lambda: self._begin(rect))  # type: ignore[arg-type]
            overlay.cancelled.connect(self._on_countdown_cancelled)
            self._countdown = overlay
            overlay.start()
            return
        self._begin(rect)  # type: ignore[arg-type]

    def start_fullscreen(self) -> None:
        """录制整块虚拟桌面（多屏时是全部屏幕的并集）。"""
        self.start_region(self._virtual_rect())

    def is_active(self) -> bool:
        """是否处于录制流程中（含倒计时与 GIF 收尾阶段）。"""
        return self._active

    def stop(self) -> None:
        """停止录制（倒计时阶段则取消倒计时）。"""
        if self._countdown is not None:
            self._on_countdown_cancelled()
            return
        recorder = self._recorder
        if recorder is None or not recorder.is_recording():
            return
        if self._bar is not None:
            self._bar.set_busy(True)
            self._bar.set_paused(False)
        self._paused = False
        recorder.stop()

    # ------------------------------------------------------------------ #
    # 内部：流程
    # ------------------------------------------------------------------ #
    def _begin(self, rect: tuple[int, int, int, int]) -> None:
        """倒计时结束：真正启动 ffmpeg 并挂好信号。"""
        self._countdown = None
        if not self._active:  # 倒计时期间被取消
            return
        recorder = ScreenRecorder(self.settings, self.capabilities, parent=self)
        recorder.started.connect(self._on_started)
        recorder.stopped.connect(self._on_stopped)
        recorder.failed.connect(self._on_failed)
        recorder.tick.connect(self._on_tick)
        recorder.paused.connect(lambda: self._on_paused(True))
        recorder.resumed.connect(lambda: self._on_paused(False))
        recorder.finalizing.connect(self._on_finalizing)
        self._recorder = recorder

        options = RecordingOptions.from_config(self.settings.record, rect=rect)
        self._options = options
        log.info("准备录制：区域=%s 格式=%s 音频=%s", rect, options.format, options.audio_source)
        if not recorder.start(options):
            # start() 内部已 emit failed → _on_failed 已清理
            log.warning("录制启动失败")

    def _on_started(self, path: str) -> None:
        record = self.settings.record
        if record.show_control_bar:
            self._show_bar()
        if record.region_border and self._rect is not None:
            self._show_border()
        if self._bar is not None:
            self._bar.set_text(self._title_text())
            self._bar.set_muted_note(self._audio_note())

    def _on_tick(self, seconds: float) -> None:
        if self._bar is not None:
            self._bar.set_elapsed(seconds)

    def _on_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        if self._bar is not None:
            self._bar.set_paused(self._paused)

    def _on_finalizing(self, text: str) -> None:
        if self._bar is not None:
            self._bar.set_busy(True)
            self._bar.set_text(text or "正在生成 GIF…")

    def _on_stopped(self, path: str, duration: float) -> None:
        self._teardown_ui()
        self._active = False
        self._paused = False
        self._recorder = None

        record = self.settings.record
        copied = ""
        if path and getattr(record, "copy_after_stop", True):
            # 录制产物直接进剪贴板：GIF 是动图本身，视频是文件附件
            copied = set_clipboard_media(path)
        if path and not copied and record.copy_path_after_stop:
            if set_clipboard_text(path):
                copied = "文件路径"
        message = f"录制完成 · {format_duration(duration)}"
        if copied:
            message += f" · 已复制{copied}"
        _toast(message, self.theme, icon="film")
        log.info("录制完成：%s（%.1fs，剪贴板=%s）", path, duration, copied or "无")
        self.finished.emit(path)

    def _on_failed(self, message: str) -> None:
        self._fail(message)

    def _fail(self, message: str) -> None:
        """统一的失败出口：清浮层、提示气泡、转发 ``failed``。"""
        self._teardown_ui()
        self._active = False
        self._paused = False
        self._recorder = None
        _toast(_short(message), self.theme, icon="alert")
        log.error("录制失败：%s", message)
        self.failed.emit(message)

    def _on_countdown_cancelled(self) -> None:
        """倒计时被用户取消：不启动录制，按“取消”收尾。"""
        overlay = self._countdown
        self._countdown = None
        if overlay is not None:
            overlay.hide()
            overlay.deleteLater()
        self._active = False
        self._recorder = None
        log.info("倒计时被取消，录制未开始")
        self.finished.emit("")

    # ------------------------------------------------------------------ #
    # 内部：界面
    # ------------------------------------------------------------------ #
    def _show_bar(self) -> None:
        bar = RecordingBar(self.theme)
        bar.stop_requested.connect(self.stop)
        bar.pause_requested.connect(self._on_pause_requested)
        bar.resume_requested.connect(self._on_resume_requested)
        bar.set_elapsed(0.0)
        self._bar = bar
        self._place_bar(bar)
        bar.show()
        bar.raise_()

    def _show_border(self) -> None:
        assert self._rect is not None
        border = RegionBorderOverlay(
            self.theme,
            self._rect,
            color=self.settings.record.region_border_color,
        )
        self._border = border
        border.show()
        border.raise_()

    # 说明（真机实测，Qt 6.9 + KWin/X11）：两个浮层都带 BypassWindowManagerHint，
    # 即 override-redirect 窗口 —— 由客户端直接 map，不再经过窗口管理器的
    # MapRequest 竞态。早期版本用普通托管窗口 + 立即 raise_()，实测会出现窗口
    # 一直处于 IsUnMapped（Qt 仍报 isVisible()==True）而屏幕上根本不显示的问题；
    # 换成 override-redirect 后连续 3 轮真实录制 100% 可见。

    def _on_pause_requested(self) -> None:
        if self._recorder is not None:
            self._recorder.pause()

    def _on_resume_requested(self) -> None:
        if self._recorder is not None:
            self._recorder.resume()

    def _place_bar(self, bar: RecordingBar) -> None:
        """摆放控制条：优先放在**录制区域之外**，避免被录进画面。"""
        bar.adjustSize()
        size = QSize(bar.width(), bar.height())
        region = native_to_logical(*self._rect) if self._rect else QRect(0, 0, size.width(), size.height())
        screen = QGuiApplication.screenAt(region.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)
        gap = 10

        candidates = [
            QPoint(region.right() - size.width(), region.top() - size.height() - gap),   # 区域上方
            QPoint(region.right() - size.width(), region.bottom() + gap),               # 区域下方
            QPoint(region.left() - size.width() - gap, region.top()),                    # 区域左侧
            QPoint(area.center().x() - size.width() // 2, area.bottom() - size.height() - gap),  # 屏幕底部居中
        ]
        for point in candidates:
            if area.contains(QRect(point, size)):
                bar.move(point)
                return
        # 屏幕实在放不下：退回区域右上角内侧
        bar.move(
            max(area.left(), min(region.right() - size.width(), area.right() - size.width())),
            max(area.top(), region.top() + gap),
        )

    def _teardown_ui(self) -> None:
        """关闭并释放所有浮层（幂等）。"""
        for widget in (self._bar, self._border, self._countdown):
            if widget is None:
                continue
            try:
                widget.hide()
                widget.close()
                widget.deleteLater()
            except RuntimeError:  # C++ 对象已随父对象销毁
                pass
        self._bar = None
        self._border = None
        self._countdown = None

    # ------------------------------------------------------------------ #
    def _virtual_rect(self) -> tuple[int, int, int, int]:
        """整块虚拟桌面（原生像素）。"""
        try:
            rect = CaptureManager().virtual_rect
            if rect and rect[2] > 0 and rect[3] > 0:
                return (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
        except Exception as exc:  # noqa: BLE001 - 取不到就退回 Qt
            log.warning("获取虚拟桌面尺寸失败：%s", exc)
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return (0, 0, 1920, 1080)
        geometry = screen.virtualGeometry()
        ratio = float(screen.devicePixelRatio() or 1.0)
        return (
            round(geometry.x() * ratio),
            round(geometry.y() * ratio),
            max(1, round(geometry.width() * ratio)),
            max(1, round(geometry.height() * ratio)),
        )

    def _title_text(self) -> str:
        """主标题：``录制中 · 1920×1080 · 30fps``。"""
        options = self._options
        if options is None or not options.rect:
            return "录制中（整屏）"
        _, _, width, height = options.rect
        fps = options.gif_fps if options.format == "gif" else options.fps
        return f"录制中 · {width}×{height} · {fps}fps"

    def _audio_note(self) -> str:
        """副标题：音频来源（静音时明确提示「无声音」）。"""
        options = self._options
        source = (options.audio_source if options else "none") or "none"
        label = AUDIO_LABELS.get(source, source)
        if options is not None and options.format == "gif":
            return f"{label} · GIF 无音轨"
        return label


def _toast(text: str, theme: Theme, *, icon: str) -> None:
    """统一的提示气泡出口（Toast 内部保持引用，无需外部持有）。"""
    try:
        toast(text, theme, icon=icon)
    except Exception:  # noqa: BLE001 - 提示失败不应影响录制收尾
        log.exception("显示提示气泡失败：%s", text)
