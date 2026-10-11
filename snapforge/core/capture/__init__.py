"""截图引擎：把后端能力包装成“一次调用拿到结果”的高层 API.

对外统一使用**原生像素**坐标（虚拟桌面坐标系），界面层负责与逻辑坐标互转。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication, QImage

from ..log import get_logger
from .backends import (  # noqa: F401 - 对外导出
    Monitor,
    QtBackend,
    WaylandBackend,
    X11Backend,
    create_backend,
    list_monitors,
    virtual_geometry,
)
from .imageutils import compose_cursor, image_size

if TYPE_CHECKING:  # pragma: no cover
    from ..x11 import WindowInfo

log = get_logger(__name__)

__all__ = [
    "Monitor",
    "Capture",
    "CaptureManager",
    "CaptureError",
    "list_monitors",
    "virtual_geometry",
    "create_backend",
]

# 截图类型
KIND_FULL = "full"
KIND_MONITOR = "monitor"
KIND_REGION = "region"
KIND_WINDOW = "window"
KIND_SCROLL = "scroll"
KIND_IMPORT = "import"


class CaptureError(RuntimeError):
    """抓屏失败。"""


@dataclass
class Capture:
    """一次截图结果。``rect`` 为图像在虚拟桌面中的原生像素矩形。"""

    image: QImage
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    kind: str = KIND_REGION
    monitor: Monitor | None = None
    window: "WindowInfo | None" = None
    timestamp: float = field(default_factory=time.time)
    source_path: str = ""

    @property
    def width(self) -> int:
        return self.image.width() if not self.image.isNull() else 0

    @property
    def height(self) -> int:
        return self.image.height() if not self.image.isNull() else 0

    @property
    def is_valid(self) -> bool:
        return not self.image.isNull() and self.width > 0 and self.height > 0

    def qrect(self) -> QRect:
        x, y, w, h = self.rect
        return QRect(x, y, w, h)

    def label(self) -> str:
        if self.kind == KIND_WINDOW and self.window is not None:
            return self.window.label()
        return f"{self.width}×{self.height}"


class CaptureManager:
    """截图引擎入口（进程内单例即可，无状态、线程不安全 → 只在 GUI 线程使用）。"""

    def __init__(self, *, prefer_native: bool = True) -> None:
        self._prefer_native = prefer_native
        self._backend = None
        self._monitors: list[Monitor] = []
        self._virtual: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._exclude_pids: set[int] = {os.getpid()}
        self.refresh()

    # ------------------------------------------------------------------ #
    # 显示器
    # ------------------------------------------------------------------ #
    def refresh(self) -> None:
        self._monitors = list_monitors()
        self._virtual = virtual_geometry(self._monitors)
        log.info(
            "显示器布局：虚拟桌面 %dx%d+%d+%d，%d 块屏幕",
            self._virtual[2], self._virtual[3], self._virtual[0], self._virtual[1],
            len(self._monitors),
        )

    @property
    def monitors(self) -> list[Monitor]:
        return list(self._monitors)

    @property
    def virtual_rect(self) -> tuple[int, int, int, int]:
        return self._virtual

    def monitor_at(self, x: int, y: int) -> Monitor | None:
        for monitor in self._monitors:
            if monitor.contains(x, y):
                return monitor
        return None

    @property
    def backend(self):  # type: ignore[no-untyped-def]
        if self._backend is None:
            self._backend = create_backend(self._prefer_native)
        return self._backend

    # ------------------------------------------------------------------ #
    # 光标
    # ------------------------------------------------------------------ #
    def cursor_position(self) -> tuple[int, int]:
        """全局光标位置（原生像素）。"""
        getter = getattr(self.backend, "cursor_position", None)
        if callable(getter):
            x, y = getter()
            if x >= 0 and y >= 0:
                return (int(x), int(y))
        from PySide6.QtGui import QCursor

        pos = QCursor.pos()
        return (pos.x(), pos.y())

    def _with_cursor(self, image: QImage, rect: tuple[int, int, int, int]) -> QImage:
        """按需把鼠标指针合成进图像。"""
        getter = getattr(self.backend, "cursor", None)
        if not callable(getter):
            return image
        cursor = getter()
        if not cursor:
            return image
        cx, cy = self.cursor_position()
        x, y, w, h = rect
        if not (x <= cx < x + w and y <= cy < y + h):
            return image
        return compose_cursor(image, cursor, cx - x, cy - y)

    # ------------------------------------------------------------------ #
    # 抓取
    # ------------------------------------------------------------------ #
    def grab_virtual(self, *, include_cursor: bool = False) -> Capture:
        """抓取整个虚拟桌面（所有显示器）。"""
        vx, vy, vw, vh = self._virtual
        if vw <= 0 or vh <= 0:
            raise CaptureError("没有检测到显示器")
        image = self._grab(vx, vy, vw, vh)
        if include_cursor:
            image = self._with_cursor(image, (vx, vy, vw, vh))
        return Capture(image=image, rect=(vx, vy, vw, vh), kind=KIND_FULL)

    def grab_monitor(self, index: int, *, include_cursor: bool = False) -> Capture:
        """抓取指定显示器。"""
        if not self._monitors:
            raise CaptureError("没有检测到显示器")
        index = max(0, min(index, len(self._monitors) - 1))
        monitor = self._monitors[index]
        image = self._grab(*monitor.rect)
        if include_cursor:
            image = self._with_cursor(image, monitor.rect)
        return Capture(image=image, rect=monitor.rect, kind=KIND_MONITOR, monitor=monitor)

    def grab_region(self, rect: tuple[int, int, int, int], *, include_cursor: bool = False) -> Capture:
        """按原生像素矩形抓取（会自动裁剪到虚拟桌面内）。"""
        x, y, w, h = (int(v) for v in rect)
        vx, vy, vw, vh = self._virtual
        x = max(vx, min(x, vx + vw - 1))
        y = max(vy, min(y, vy + vh - 1))
        w = max(1, min(w, vx + vw - x))
        h = max(1, min(h, vy + vh - y))
        image = self._grab(x, y, w, h)
        if include_cursor:
            image = self._with_cursor(image, (x, y, w, h))
        return Capture(
            image=image, rect=(x, y, w, h), kind=KIND_REGION, monitor=self.monitor_at(x, y)
        )

    def grab_window(self, window: "WindowInfo", *, include_cursor: bool = False) -> Capture:
        """抓取窗口（优先 XComposite 拿未被遮挡的真实像素）。"""
        image = None
        grabber = getattr(self.backend, "grab_window_pixmap", None)
        if callable(grabber):
            image = grabber(window.frame_id or window.window_id)
            if image is not None and image.isNull():
                image = None
        if image is None:
            image = self._grab(*window.geometry)
        if include_cursor:
            image = self._with_cursor(image, window.geometry)
        return Capture(
            image=image,
            rect=window.geometry,
            kind=KIND_WINDOW,
            window=window,
            monitor=self.monitor_at(window.x, window.y),
        )

    def grab_active_window(self, *, include_cursor: bool = False) -> Capture:
        """抓取当前活动窗口（无 X11 时退化为整屏）。"""
        window = self.active_window()
        if window is None:
            return self.grab_virtual(include_cursor=include_cursor)
        return self.grab_window(window, include_cursor=include_cursor)

    def grab_clipboard(self) -> Capture | None:
        """从剪贴板取图（贴图、二次标注用）。"""
        clipboard = QGuiApplication.clipboard()
        image = clipboard.image()
        if image.isNull():
            return None
        return Capture(image=image.convertToFormat(QImage.Format.Format_RGB32),
                       rect=(0, 0, image.width(), image.height()), kind=KIND_IMPORT)

    def from_image(self, image: QImage, *, kind: str = KIND_IMPORT, source_path: str = "") -> Capture:
        return Capture(image=image, rect=(0, 0, image.width(), image.height()), kind=kind,
                       source_path=source_path)

    def from_file(self, path: str) -> Capture:
        from .imageutils import qimage_from_file

        image = qimage_from_file(path)
        if image.isNull():
            raise CaptureError(f"无法读取图片：{path}")
        return self.from_image(image, kind=KIND_IMPORT, source_path=path)

    # ------------------------------------------------------------------ #
    # 窗口辅助
    # ------------------------------------------------------------------ #
    def _x11(self):  # type: ignore[no-untyped-def]
        from ..x11 import X11

        return X11.instance()

    def active_window(self) -> "WindowInfo | None":
        try:
            return self._x11().active_window(exclude_pids=self._exclude_pids)
        except Exception:  # noqa: BLE001
            return None

    def window_at(self, x: int, y: int, *, deepest: bool = False) -> "WindowInfo | None":
        try:
            return self._x11().window_at(
                int(x), int(y), deepest=deepest, exclude_pids=self._exclude_pids
            )
        except Exception:  # noqa: BLE001
            return None

    def list_windows(self) -> list["WindowInfo"]:
        try:
            return self._x11().list_windows(exclude_pids=self._exclude_pids)
        except Exception:  # noqa: BLE001
            return []

    # ------------------------------------------------------------------ #
    # 内部
    # ------------------------------------------------------------------ #
    def _grab(self, x: int, y: int, width: int, height: int) -> QImage:
        if width <= 0 or height <= 0:
            raise CaptureError("抓屏区域无效")
        try:
            image = self.backend.grab(x, y, width, height)
        except Exception as exc:  # noqa: BLE001
            log.warning("抓屏后端异常，尝试 Qt 回退：%s", exc)
            self._backend = QtBackend()
            image = self._backend.grab(x, y, width, height)
        if image.isNull() or image.width() == 0:
            raise CaptureError("抓屏返回空图像")
        return image

    def screen_size(self) -> tuple[int, int]:
        vx, vy, vw, vh = self._virtual
        del vx, vy
        return (vw, vh)

    def image_size_of(self, capture: Capture) -> tuple[int, int]:
        return image_size(capture.image)
