"""抓屏后端：X11 原生 / Qt 通用 / Wayland 降级.

统一约定：**所有后端都返回“物理像素”图像**。缩放（HiDPI）只在界面层处理，
这样跨屏拼接、坐标换算、录屏区域计算都只有一套坐标系。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from typing import Protocol

from PySide6.QtGui import QGuiApplication, QImage, QPainter, QPixmap

from ..log import get_logger
from .imageutils import qimage_from_file, raw_to_qimage

log = get_logger(__name__)

__all__ = ["Monitor", "Backend", "X11Backend", "QtBackend", "WaylandBackend", "list_monitors",
           "create_backend"]


class Monitor:
    """一块显示器。

    Qt 在 X11 上返回的 ``QScreen.geometry()`` 是“位置为原生像素、尺寸为逻辑像素”
    的混合坐标系，这里统一换算为**纯原生像素矩形**，避免后续反复换算出错。
    """

    __slots__ = ("index", "name", "x", "y", "width", "height", "scale", "primary",
                 "logical_x", "logical_y", "logical_width", "logical_height")

    def __init__(self, index: int, name: str, x: int, y: int, width: int, height: int,
                 scale: float, primary: bool, logical: tuple[int, int, int, int]) -> None:
        self.index = index
        self.name = name
        self.x = x
        self.y = y
        self.width = width
        self.height = height
        self.scale = scale
        self.primary = primary
        self.logical_x, self.logical_y, self.logical_width, self.logical_height = logical

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.width, self.height)

    def contains(self, x: int, y: int) -> bool:
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return (f"Monitor(#{self.index} {self.name} {self.width}x{self.height}+{self.x}+{self.y} "
                f"@{self.scale}x{'*' if self.primary else ''})")


def list_monitors() -> list[Monitor]:
    """枚举显示器（原生像素坐标）。"""
    monitors: list[Monitor] = []
    primary = QGuiApplication.primaryScreen()
    for index, screen in enumerate(QGuiApplication.screens()):
        geometry = screen.geometry()
        scale = float(screen.devicePixelRatio() or 1.0)
        native_x, native_y = geometry.x(), geometry.y()
        native_w = int(round(geometry.width() * scale))
        native_h = int(round(geometry.height() * scale))
        monitors.append(
            Monitor(
                index=index,
                name=screen.name(),
                x=native_x,
                y=native_y,
                width=native_w,
                height=native_h,
                scale=scale,
                primary=(screen is primary),
                logical=(geometry.x(), geometry.y(), geometry.width(), geometry.height()),
            )
        )
    return monitors


def virtual_geometry(monitors: list[Monitor] | None = None) -> tuple[int, int, int, int]:
    """所有显示器的最小外接矩形（原生像素）。"""
    monitors = monitors if monitors is not None else list_monitors()
    if not monitors:
        return (0, 0, 0, 0)
    left = min(m.x for m in monitors)
    top = min(m.y for m in monitors)
    right = max(m.x + m.width for m in monitors)
    bottom = max(m.y + m.height for m in monitors)
    return (left, top, right - left, bottom - top)


class Backend(Protocol):  # pragma: no cover - 仅用于类型提示
    name: str

    def available(self) -> bool: ...

    def grab(self, x: int, y: int, width: int, height: int) -> QImage: ...


class X11Backend:
    """ctypes + libX11 原生抓屏：一次 XGetImage 拿全屏，速度最快。"""

    name = "x11"

    def __init__(self) -> None:
        self._conn = None
        self._failed = False

    def _connection(self):  # type: ignore[no-untyped-def]
        if self._conn is None:
            from ..x11 import X11

            self._conn = X11.instance()
        return self._conn

    def available(self) -> bool:
        if self._failed:
            return False
        try:
            from ..x11 import x11_available

            return x11_available()
        except Exception:  # noqa: BLE001
            return False

    def grab(self, x: int, y: int, width: int, height: int) -> QImage:
        try:
            conn = self._connection()
            data, w, h, stride, bpp, order, _depth, masks = conn.grab_raw(
                int(x), int(y), int(width), int(height)
            )
            return raw_to_qimage(data, w, h, stride, bpp, order, masks)
        except Exception as exc:  # noqa: BLE001
            self._failed = True
            log.warning("X11 原生抓屏失败，回退 Qt：%s", exc)
            raise

    def cursor(self) -> tuple[bytes, int, int, int, int] | None:
        try:
            return self._connection().cursor_image()
        except Exception:  # noqa: BLE001
            return None

    def cursor_position(self) -> tuple[int, int]:
        try:
            return self._connection().cursor_pos()
        except Exception:  # noqa: BLE001
            return (-1, -1)

    def has_composite(self) -> bool:
        try:
            return self._connection().has_composite()
        except Exception:  # noqa: BLE001
            return False

    def grab_window_pixmap(self, window_id: int) -> QImage | None:
        try:
            conn = self._connection()
            raw = conn.grab_window_composited(int(window_id))
            if raw is None:
                return None
            data, w, h, stride, bpp, order, _depth, masks = raw
            return raw_to_qimage(data, w, h, stride, bpp, order, masks)
        except Exception:  # noqa: BLE001
            return None


class QtBackend:
    """Qt 通用抓屏（Wayland 下返回的是 portal 允许的内容）。

    逐屏 ``grabWindow(0)`` 再按原生坐标拼成整块虚拟桌面。
    """

    name = "qt"

    def available(self) -> bool:
        return bool(QGuiApplication.screens())

    def grab(self, x: int, y: int, width: int, height: int) -> QImage:
        full = self.grab_virtual()
        if full.isNull():
            return QImage()
        return full.copy(int(x), int(y), int(width), int(height))

    def grab_virtual(self) -> QImage:
        monitors = list_monitors()
        vx, vy, vw, vh = virtual_geometry(monitors)
        if vw <= 0 or vh <= 0:
            return QImage()
        canvas = QImage(vw, vh, QImage.Format.Format_RGB32)
        canvas.fill(0)
        painter = QPainter(canvas)
        screens = QGuiApplication.screens()
        for monitor in monitors:
            if monitor.index >= len(screens):
                continue
            pixmap: QPixmap = screens[monitor.index].grabWindow(0)
            if pixmap.isNull():
                continue
            target_x = monitor.x - vx
            target_y = monitor.y - vy
            painter.drawPixmap(target_x, target_y, monitor.width, monitor.height, pixmap,
                               0, 0, pixmap.width(), pixmap.height())
        painter.end()
        return canvas

    def cursor_position(self) -> tuple[int, int]:
        from PySide6.QtGui import QCursor

        pos = QCursor.pos()
        return (pos.x(), pos.y())


class WaylandBackend:
    """Wayland 降级后端：优先 grim + slurp，其次各桌面自带工具。"""

    name = "wayland"

    def available(self) -> bool:
        return bool(shutil.which("grim"))

    def grab(self, x: int, y: int, width: int, height: int) -> QImage:
        grim = shutil.which("grim")
        if not grim:
            return QImage()
        geometry = f"{int(x)},{int(y)} {int(width)}x{int(height)}"
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
            path = handle.name
        try:
            result = subprocess.run(
                [grim, "-g", geometry, path], capture_output=True, timeout=20, check=False
            )
            if result.returncode != 0:
                log.warning("grim 抓屏失败：%s", result.stderr.decode("utf-8", "replace")[:200])
                return QImage()
            return qimage_from_file(path)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("grim 调用异常：%s", exc)
            return QImage()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def grab_region_interactive(self) -> QImage | None:
        """使用 slurp 让用户选区域（Wayland 下无法自绘全屏遮罩时的兜底）。"""
        grim, slurp = shutil.which("grim"), shutil.which("slurp")
        if not grim or not slurp:
            return None
        try:
            selection = subprocess.run(
                [slurp], capture_output=True, text=True, timeout=120, check=False
            )
            if selection.returncode != 0 or not selection.stdout.strip():
                return None
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
                path = handle.name
            subprocess.run(
                [grim, "-g", selection.stdout.strip(), path],
                capture_output=True, timeout=20, check=False,
            )
            image = qimage_from_file(path)
            os.unlink(path)
            return image
        except (OSError, subprocess.SubprocessError):
            return None


def create_backend(prefer_native: bool = True) -> X11Backend | QtBackend | WaylandBackend:
    """按会话类型挑选后端，失败时自动降级。"""
    from ..platform import SessionType, detect_session

    session = detect_session()
    if session == SessionType.X11 and prefer_native:
        backend = X11Backend()
        if backend.available():
            log.info("抓屏后端：X11 原生（libX11）")
            return backend
        log.warning("X11 原生后端不可用，回退 Qt 抓屏")
    if session == SessionType.WAYLAND:
        backend = WaylandBackend()
        if backend.available():
            log.info("抓屏后端：Wayland（grim）")
            return backend
        log.warning("Wayland 缺少 grim，回退 Qt 抓屏（可能仅能抓到自己）")
    log.info("抓屏后端：Qt 通用")
    return QtBackend()
