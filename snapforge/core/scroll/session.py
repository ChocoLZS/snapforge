"""长截图会话：把阻塞主循环包装成 Qt 线程 + 信号，并负责坐标换算.

UI 层只需要：构造 → ``start()`` → 接信号 → ``stop()`` / ``cancel()``。

坐标约定（多屏 + HiDPI 下最容易错的地方）：

* UI 层（Qt）用**逻辑像素**，``QScreen.geometry()`` 给的 x/y 在 X11 上又是**原生**
  像素，而抓屏与算法全部在**原生/PHYS 像素**上工作；
* 抓帧用 ``XGetImage``/``XShmGetImage``，坐标系是根窗口的原生像素；
* 所以本模块把「Qt 逻辑矩形 + 该屏的 dpr + 该屏在 X11 里的原生原点」三者拼起来，
  换算成 PHYS 矩形再交给主循环。换算只在这里做一次，其它模块一律 PHYS。

``ScrollSession`` 刻意**不持有窗口**、不碰任何 UI：HUD 由 ``ui/scroll_hud.py`` 负责。
"""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from ..log import get_logger

log = get_logger(__name__)

__all__ = ["ScrollSession", "physical_region"]


def physical_region(region_logical: tuple[int, int, int, int], *, dpr: float = 1.0,
                    origin: tuple[int, int] = (0, 0)) -> tuple[int, int, int, int]:
    """把 Qt 逻辑矩形换算成 X11 原生（PHYS）矩形。

    ``origin`` 是该屏幕在**根窗口原生坐标系**里的原点。X11 下 ``QScreen.geometry()``
    的 x/y 是原生像素、宽高是逻辑像素（Qt 的历史遗留行为），所以两者不能混用 ——
    这个函数就是那道唯一的边界。
    """
    x, y, width, height = (int(v) for v in region_logical)
    scale = float(dpr) or 1.0
    physical = (int(round(x * scale)) + int(origin[0]),
                int(round(y * scale)) + int(origin[1]),
                int(round(width * scale)),
                int(round(height * scale)))
    even = (physical[0], physical[1], physical[2] - physical[2] % 2,
            physical[3] - physical[3] % 2)
    return even


class _LoopWorker(QThread):
    """在后台线程里跑阻塞主循环。"""

    state_changed = Signal(str, str)
    progress_changed = Signal(int, int, int)
    preview_ready = Signal(object)
    done = Signal(object)

    def __init__(self, region_phys, params, parent: QObject | None = None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self.region_phys = region_phys
        self.params = params
        self._cancel = threading.Event()
        self._paused = threading.Event()
        self._stop = threading.Event()

    # ---- 主线程调用（只置标志，线程安全）-------------------------------- #
    def request_pause(self, paused: bool) -> None:
        if paused:
            self._paused.set()
        else:
            self._paused.clear()

    def request_stop(self) -> None:
        self._stop.set()

    def request_cancel(self) -> None:
        self._cancel.set()
        self._stop.set()

    # ---- 工作线程 -------------------------------------------------------- #
    def run(self) -> None:  # noqa: D102
        from .loop import LoopCallbacks

        callbacks = LoopCallbacks(
            on_state=lambda code, message: self.state_changed.emit(code, message),
            on_progress=lambda h, w, frames: self.progress_changed.emit(h, w, frames),
            on_preview=lambda preview: self.preview_ready.emit(preview),
            is_paused=self._paused.is_set,
            is_stop_requested=self._stop.is_set,
            is_cancelled=self._cancel.is_set,
        )
        try:
            document = self._run_loop(callbacks)
        except Exception as exc:  # noqa: BLE001 - 线程里绝不能抛出去
            log.exception("长截图线程异常")
            from .stitcher import ScrollDocument

            document = ScrollDocument(message=f"长截图失败：{exc}", ok=False)
        self.done.emit(document)

    def _run_loop(self, callbacks):  # noqa: ANN001
        from .grabber import make_grabber
        from .loop import run_stitch_loop

        x, _y, width, height = self.region_phys
        grabber = make_grabber(x, _y, width, height)
        try:
            return run_stitch_loop(width, self.params, callbacks,
                                   cancel_event=self._cancel,
                                   grabber=grabber, capture_thread=True)
        finally:
            grabber.close()


class ScrollSession(QObject):
    """非阻塞长截图会话（UI 层用这个）。"""

    #: ``(画布高度 PHYS, 画布宽度 PHYS, 已用帧数)``
    progress = Signal(int, int, int)
    #: ``(状态码, 用户可读中文)``
    state_changed = Signal(str, str)
    #: 实时预览（numpy ``(h, w, 3)``，BGR 顺序）
    preview = Signal(object)
    #: 完成（``ScrollDocument``）
    finished = Signal(object)

    def __init__(self, region_logical: tuple[int, int, int, int], *,
                 dpr: float = 1.0, origin: tuple[int, int] = (0, 0),
                 params: Any = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        from .params import DEFAULT_PARAMS

        self.region_logical = region_logical
        self.region_phys = physical_region(region_logical, dpr=dpr, origin=origin)
        self.params = params or DEFAULT_PARAMS
        self._worker: _LoopWorker | None = None
        self._document = None
        self._state = "idle"

    # ------------------------------------------------------------------ #
    @property
    def state(self) -> str:
        return self._state

    @property
    def height(self) -> int:
        """当前已拼接高度（PHYS px）。"""
        return int(getattr(self, "_height", 0))

    @property
    def paused(self) -> bool:
        return bool(self._worker is not None and self._worker._paused.is_set())  # noqa: SLF001

    # ------------------------------------------------------------------ #
    def start(self) -> None:
        """开始抓帧。必须在用户已经确认选区之后调用。"""
        if self._worker is not None:
            log.warning("长截图会话已经在运行")
            return
        worker = self._worker = _LoopWorker(self.region_phys, self.params, parent=self)
        worker.state_changed.connect(self._on_state)
        worker.progress_changed.connect(self._on_progress)
        worker.preview_ready.connect(self.preview.emit)
        worker.done.connect(self._on_done)
        self._state = "capturing"
        worker.start()

    def pause(self) -> None:
        """暂停并**保留**已拼接内容。"""
        if self._worker is not None:
            self._worker.request_pause(True)

    def resume(self) -> None:
        """从暂停恢复。"""
        if self._worker is not None:
            self._worker.request_pause(False)

    def toggle_pause(self) -> bool:
        if self.paused:
            self.resume()
        else:
            self.pause()
        return self.paused

    def stop(self) -> None:
        """停止并取回结果。结果通过 :attr:`finished` 异步返回。"""
        if self._worker is not None:
            self._worker.request_stop()

    def cancel(self) -> None:
        """放弃本次结果。"""
        if self._worker is not None:
            self._worker.request_cancel()

    def wait(self, timeout_ms: int = 8000) -> bool:
        """等待线程结束（CLI / 测试用）。"""
        if self._worker is None:
            return True
        return self._worker.wait(timeout_ms)

    # ------------------------------------------------------------------ #
    def _on_state(self, code: str, message: str) -> None:
        self._state = code
        self.state_changed.emit(code, message)

    def _on_progress(self, height: int, width: int, frames: int) -> None:
        self._height = height
        self.progress.emit(height, width, frames)

    def _on_done(self, document) -> None:  # noqa: ANN001
        self._document = document
        self._state = "done" if getattr(document, "ok", False) else "failed"
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.wait(2000)
            worker.deleteLater()
        self.finished.emit(document)

    # ------------------------------------------------------------------ #
    @staticmethod
    def to_qimage(document):  # noqa: ANN001, ANN205
        """把 ``ScrollDocument`` 转成 ``QImage``。

        画布内部存的是 **BGR**（直接来自抓帧的 BGRA 前三通道，零转换开销），
        所以这里用 ``Format_BGR888`` —— 不要改成 ``Format_RGB888``，否则红蓝互换。
        """
        from PySide6.QtGui import QImage

        rgb = document.rgb
        if rgb is None:
            return QImage()
        array = rgb if rgb.flags["C_CONTIGUOUS"] else rgb.copy()
        height, width = array.shape[:2]
        # QImage 不持有 numpy 的内存，必须 copy()，否则 buffer 被回收后就是野指针
        return QImage(array.data, width, height, width * 3,
                      QImage.Format.Format_BGR888).copy()
