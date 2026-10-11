"""拼接画布：追加写入 + 回滚 + 固定区还原 + 缺口标记.

与旧实现的差异：没有「延迟提交/接缝选择/回滚窗」——静止抓帧下每一步
都是验证过的整数偏移硬拼（业界通行做法，deepin/ShareX/GoFullPage 无一
使用接缝优化），画布只是个「预分配 + 翻倍增长」的纵向缓冲。

保留的能力：

* **回滚**：用户往回滚时撤销已写行（游标回退，不擦数据）；
* **缺口标记**：匹配失败时让用户**看见**内容缺失，而不是静默少一块
  （橙色斜纹带）；
* **固定区还原**：``finish_fixed()`` 把首帧顶带 / 末帧底带各还原一次
  （deepin 方案），长图观感与手动截图一致。

不 import PySide6：画布只产出 numpy 数组（BGR）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..log import get_logger

log = get_logger(__name__)

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

__all__ = ["ScrollDocument", "StitchCanvas"]

_GAP_STRIPE = 8


@dataclass
class ScrollDocument:
    """长截图的最终结果。**不持有 QImage**，由上层转换。"""

    rgb: object = None                      # (H, W, 3) uint8 BGR，或 None
    width: int = 0
    height: int = 0
    frames: int = 0
    gaps: list[tuple[int, int]] = field(default_factory=list)
    best_guesses: int = 0                   # 黄色降级拼接的次数
    fixed_top: int = 0                      # 还原的固定顶带高度
    fixed_bottom: int = 0                   # 还原的固定底带高度
    message: str = ""
    ok: bool = False

    def is_valid(self) -> bool:
        return bool(self.ok and self.height > 0 and self.width > 0)


class StitchCanvas:
    """纵向增长的 BGR 画布（预分配 + 翻倍增长，均摊 O(n) 追加）。"""

    def __init__(self, width: int, *, max_height: int = 32768, chunk: int = 2048) -> None:
        if np is None:
            raise RuntimeError("numpy 不可用")
        if width <= 0:
            raise ValueError("画布宽度必须为正")
        self.width = int(width)
        self.max_height = int(max_height)
        self._chunk = max(256, int(chunk))
        capacity = min(self.max_height, max(self._chunk, 1080))
        self._buffer = np.zeros((capacity, self.width, 3), dtype=np.uint8)
        self._capacity = capacity
        self._height = 0
        self.frames = 0
        self.gaps: list[tuple[int, int]] = []
        self.best_guesses = 0

    # ------------------------------------------------------------------ #
    @property
    def height(self) -> int:
        return self._height

    @property
    def full(self) -> bool:
        return self._height >= self.max_height

    @property
    def remaining(self) -> int:
        return max(0, self.max_height - self._height)

    # ------------------------------------------------------------------ #
    def _ensure(self, rows: int) -> int:
        """确保还能再写 ``rows`` 行，返回实际可写行数（受 max_height 截断）。"""
        rows = min(int(rows), self.remaining)
        if rows <= 0:
            return 0
        needed = self._height + rows
        if needed <= self._capacity:
            return rows
        target = min(self.max_height, max(needed, self._capacity * 2))
        grown = np.zeros((target, self.width, 3), dtype=np.uint8)
        grown[: self._height] = self._buffer[: self._height]
        self._buffer = grown
        self._capacity = target
        return rows

    # ------------------------------------------------------------------ #
    def append_first(self, frame, bottom: int | None = None) -> int:
        """写入第一帧的内容区（``bottom`` 之上）。返回实际写入行数。"""
        rows = int(frame.shape[0]) if bottom is None else min(int(bottom),
                                                              int(frame.shape[0]))
        rows = min(rows, self.remaining)
        if rows <= 0:
            return 0
        self._ensure(rows)
        self._buffer[:rows] = frame[:rows, : self.width, :3]
        self._height = rows
        self.frames = 1
        return rows

    def append_slice(self, frame, start: int, count: int, *,
                     best_guess: bool = False) -> int:
        """从 ``frame`` 的第 ``start`` 行起追加 ``count`` 行。"""
        start = max(0, int(start))
        count = min(int(count), int(frame.shape[0]) - start)
        allowed = self._ensure(count)
        if allowed <= 0:
            return 0
        self._buffer[self._height: self._height + allowed] = \
            frame[start:start + allowed, : self.width, :3]
        self._height += allowed
        self.frames += 1
        if best_guess:
            self.best_guesses += 1
        return allowed

    def rollback(self, rows: int) -> int:
        """用户往回滚：撤销 ``rows`` 行。返回实际回滚行数。"""
        rows = max(0, min(int(rows), self._height))
        if rows:
            self._height -= rows
            self.gaps = [gap for gap in self.gaps if gap[1] <= self._height]
        return rows

    def trim_top(self, rows: int) -> int:
        """裁掉画布**头部** ``rows`` 行（首帧的固定顶带回溯裁剪）。

        首帧写入时固定顶带尚未检测出来，只能等第二帧确认后补裁。
        画布数据是「头尾游标」式的连续区，这里通过重置缓冲区实现：
        把内容整体前移 ``rows`` 行（只动一次，量级 = 一条顶带的高度）。
        """
        rows = max(0, min(int(rows), self._height))
        if rows == 0:
            return 0
        remaining = self._height - rows
        self._buffer[:remaining] = self._buffer[rows:self._height]
        self._height = remaining
        # 缺口标记整体前移
        self.gaps = [(max(0, start - rows), max(0, end - rows))
                     for start, end in self.gaps]
        self.frames = max(1, self.frames)
        return rows

    def append_gap(self, rows: int, *, message: str = "") -> None:
        """插入一条橙色斜纹缺口带（内容缺失，让用户看见）。"""
        rows = self._ensure(int(rows))
        if rows <= 0:
            return
        top = self._height
        band = self._buffer[top: top + rows]
        band[:] = (18, 18, 22)
        columns = np.arange(self.width)
        for row in range(rows):
            mask = ((columns + row * 2) // _GAP_STRIPE) % 2 == 0
            band[row, mask] = (255, 149, 0)
        self._height = top + rows
        self.gaps.append((top, self._height))
        if message:
            log.info("长截图缺口：%s（%d 行 @ %d）", message, rows, top)

    # ------------------------------------------------------------------ #
    def region(self):  # noqa: ANN201
        """返回已提交区域的视图 ``(H, W, 3)``（**共享内存**，需要长期持有请 copy）。"""
        return self._buffer[: self._height]

    def to_rgb(self):  # noqa: ANN201
        """返回已提交区域的独立拷贝。"""
        return self._buffer[: self._height].copy()

    def preview(self, target_width: int = 96):  # noqa: ANN201
        """实时预览缩略图（等间隔抽行抽列，长图缩略不需要平滑缩放）。"""
        if self._height <= 0:
            return None
        ratio = max(1, self.width // max(1, int(target_width)))
        step = max(1, ratio)
        small = self._buffer[: self._height: step, ::ratio]
        if small.shape[0] > 4096:
            small = small[:: max(1, small.shape[0] // 2048)]
        return small.copy()

    # ------------------------------------------------------------------ #
    def finish(self, message: str = "", *, ok: bool = True) -> ScrollDocument:
        """收尾并产出结果（不做固定区还原 —— 见 :meth:`finish_fixed`）。"""
        return self._emit(message, ok=ok, image=self._buffer[: self._height])

    def finish_fixed(self, message: str = "", *, ok: bool = True,
                     first_frame=None, last_frame=None,  # noqa: ANN001
                     fixed_top: int = 0, fixed_bottom: int = 0) -> ScrollDocument:
        """收尾 + 固定区还原（deepin 方案）。

        首帧的顶部 ``fixed_top`` 行还原到长图最顶端（吸顶导航只出现一次，
        且在最顶端 —— 与它「视觉上属于页面顶部」的语义一致）；末帧的底部
        ``fixed_bottom`` 行还原到最底端。

        ``first_frame``/``last_frame`` 为完整帧（含固定区）；还原带从帧的
        底部起算（吸顶栏贴着视口顶、吸底栏贴着视口底，位置由用户选区决定，
        这里按帧边缘取带）。``fixed_top``/``fixed_bottom`` 为 0 时不还原。
        """
        image = self._buffer[: self._height]
        if first_frame is not None and fixed_top > 0 and self.frames >= 1:
            band = np.ascontiguousarray(first_frame[:int(fixed_top), : self.width, :3])
            image = np.concatenate([band, image], axis=0)
        if last_frame is not None and fixed_bottom > 0 and self.frames >= 1:
            band = np.ascontiguousarray(
                last_frame[-int(fixed_bottom):, : self.width, :3])
            image = np.concatenate([image, band], axis=0)
        return self._emit(message, ok=ok, image=image,
                          fixed_top=int(fixed_top) if fixed_top > 0 else 0,
                          fixed_bottom=int(fixed_bottom) if fixed_bottom > 0 else 0)

    # ------------------------------------------------------------------ #
    def _emit(self, message: str, *, ok: bool, image,  # noqa: ANN001
              fixed_top: int = 0, fixed_bottom: int = 0) -> ScrollDocument:
        if image.shape[0] <= 0:
            return ScrollDocument(message=message, ok=False)
        return ScrollDocument(rgb=image.copy(), width=int(image.shape[1]),
                              height=int(image.shape[0]), frames=self.frames,
                              gaps=list(self.gaps), best_guesses=self.best_guesses,
                              fixed_top=fixed_top, fixed_bottom=fixed_bottom,
                              message=message, ok=bool(ok and image.shape[0] > 0))
