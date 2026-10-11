"""帧采集线程：连续抓帧 + 静止降频.

架构（PixPin / ShareX 的实际工作方式）：

**连续抓帧**——巡检线程以 ``watch_fps``（默认 30fps）持续抓屏，画面一变
就把新帧拷贝投入队列；拼接端逐帧估计位移。静止检测只用于两件事：

1. **判停**：画面连续 ``settle_seconds`` 无变化 → 通知消费端（不再门控抓帧；
   旧版「静止才抓一帧」的结构性错误在于：持续滚动期间一帧不抓，滚过的
   内容根本没被拍到，用户感知就是"反应慢 + 快滚识别不到"）；
2. **降频**：画面长时间不变时降到 ``idle_fps`` 省电省 CPU，画面一变立即
   恢复全速。

帧率与位移的关系：30fps 下瞬时 6000 px/s 的快滚每帧位移 200px，
远在可匹配范围内（可检测上限 ≈ 视口高 − 最小模板）。抓得越密、
每帧位移越小、越容易匹配 —— 这是「滚多快都识别得到」的物理前提。

巡检抽样：中央一行 + 底部一行各 64 像素。采样 instead of 整帧比较：
变化检测 ~0.1ms；只在「画面变了」或「判停」时才拷贝整帧。
"""

from __future__ import annotations

import queue
import threading
import time

from ..log import get_logger
from .grabber import GrabberProtocol
from .params import ScrollParams

log = get_logger(__name__)

__all__ = ["CaptureThread", "STOP_SENTINEL"]

#: 巡检抽样点：中央一行 + 底部一行（相对视口高度的比例）
_PROBE_ROWS = (0.5, 0.92)
_PROBE_COLS = 64

#: 采集队列的收尾哨兵（``None`` 让消费端自然退出）
STOP_SENTINEL = None


class CaptureThread(threading.Thread):
    """生产者：连续抓帧，画面变化即投递，静止则降频 + 报告判停。

    ``queue_out`` 中元素为 ``(bgr ndarray, monotime)`` 元组；结束时放入
    :data:`STOP_SENTINEL`。
    """

    def __init__(self, grabber: GrabberProtocol, params: ScrollParams,
                 queue_out: "queue.Queue",  # noqa: ANN401
                 cancel_event: threading.Event, *, depth: int = 8) -> None:
        super().__init__(name="scroll-capture", daemon=True)
        self.grabber = grabber
        self.params = params
        self.queue_out = queue_out
        self.cancel_event = cancel_event
        self._interval = 1.0 / max(1.0, float(params.watch_fps))
        self._idle_interval = self._interval * 6.0
        self.bottom_reached = threading.Event()

    # ------------------------------------------------------------------ #
    def _sample(self, frame) -> bytes:  # noqa: ANN001
        """低成本巡检签名：两条探针行的字节串。静止 = 签名不变。"""
        height = frame.shape[0]
        width = frame.shape[1]
        cols = min(_PROBE_COLS, width)
        x0 = max(0, (width - cols) // 2)
        rows = []
        for ratio in _PROBE_ROWS:
            y = min(height - 1, max(0, int(height * ratio)))
            rows.append(frame[y, x0:x0 + cols])
        return b"".join(row.tobytes() for row in rows)

    def run(self) -> None:  # noqa: C901 - 单线程状态机，拆函数反而难读
        params = self.params
        settle = float(params.settle_seconds)
        last_signature: bytes | None = None
        idle_since: float | None = None

        try:
            while not self.cancel_event.is_set():
                loop_started = time.monotonic()
                frame = self.grabber.grab()
                if frame is None:
                    time.sleep(self._interval)
                    continue

                signature = self._sample(frame)
                if signature == last_signature:
                    # 画面没动：累计静止时长（判停），切换到低频巡检
                    now = time.monotonic()
                    if idle_since is None:
                        idle_since = now
                    elif (now - idle_since >= settle
                          and not self.bottom_reached.is_set()):
                        self.bottom_reached.set()
                        self._emit(frame, now)  # 判停帧（供消费端确认/收尾用）
                    elapsed = time.monotonic() - loop_started
                    time.sleep(max(0.001, self._idle_interval - elapsed))
                    continue
                # 画面动了：恢复全速，静止计时清零，帧拷贝投递
                idle_since = None
                last_signature = signature
                self.bottom_reached.clear()
                self._emit(frame, loop_started)

                elapsed = time.monotonic() - loop_started
                time.sleep(max(0.001, self._interval - elapsed))
        except Exception as exc:  # noqa: BLE001 - 线程里绝不抛出
            log.exception("长截图采集线程异常")
            self._emit_error(exc)
        finally:
            try:
                self.queue_out.put_nowait(STOP_SENTINEL)
            except RuntimeError:  # pragma: no cover
                pass

    def _emit(self, frame, now: float) -> None:  # noqa: ANN001
        # XShm 的 grab() 返回共享内存视图，下一帧会覆盖 —— 必须拷贝
        payload = (frame.copy(), now)
        while not self.cancel_event.is_set():
            try:
                self.queue_out.put_nowait(payload)
                return
            except queue.Full:
                # 队列满：消费端卡了。丢最旧的一帧，保住最新帧
                # （长截图只关心「最新画面」，旧帧的内容会被更新的帧覆盖）
                try:
                    self.queue_out.get_nowait()
                except queue.Empty:
                    pass

    def _emit_error(self, exc: Exception) -> None:
        payload = ("__error__", exc)
        try:
            self.queue_out.put_nowait(payload)
        except queue.Full:  # pragma: no cover
            pass
