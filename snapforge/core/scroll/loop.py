"""拼接主循环：消费稳定帧 → 匹配 → 拼接 → 状态广播.

状态机（每个稳定帧到来时走一遍）::

    same       ── 连续 bottom_frames 次 ──▶ 判定到底（提示，不强制收工）
    ok         ──▶ 硬拼（绿）
    best_guess ──▶ 用该偏移拼一次并标黄（ShareX bestMatchCount 兜底）
    failed     ──▶ 丢帧 + 提示滚太快；连续 3 次失败 → 插缺口带（缺失可见）

用户往回滚：新帧与画布尾部内容的对齐点即新的画布尾 —— 游标回退，
不把已滚过的内容拼重。

「完成」由外部事件（HUD 按钮/停止标志）触发；到底判定只提示、不强制
结束 —— 用户可能还想往回检查，ShareX v16「强制滚到底」被大量投诉的
教训（#7334）。

本模块**不 import PySide6 / x11**：抓帧线程注入（``grabber`` 参数），
L1 单测可在无显示环境跑。
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from ..log import get_logger
from .matcher import estimate_offset, gray_from_bgr
from .params import ScrollParams
from .stitcher import ScrollDocument, StitchCanvas
from .watcher import CaptureThread

log = get_logger(__name__)

__all__ = ["LoopCallbacks", "ScrollStitcher", "run_stitch_loop"]

#: 连续匹配失败 N 次后插入缺口带（3 次 ≈ 用户连滚 3 下都对不上，
#: 与其继续丢帧不如让缺失可见）
FAIL_GAP_AFTER = 3

#: 单条缺口带的最大行数（PHYS px）。真实缺失量无法得知，巨大的斜纹带
#: 是在伪造内容；一条适度的标记足以让用户知道「这里缺了，可回滚补拍」。
GAP_MAX_ROWS = 240

#: 回滚探测的最大画布尾长（PHYS px）与行步进。回滚是低频操作，
#: 探测成本一次 ~1ms，不值得为它做增量索引。
_ROLLBACK_PROBE = 2000
_ROLLBACK_STEP = 4


@dataclass
class LoopCallbacks:
    """主循环 → UI 的事件回调（全部可选，纯函数层不依赖 Qt 信号）。"""

    on_state: Callable[[str, str], None] | None = None
    on_progress: Callable[[int, int, int], None] | None = None
    on_preview: Callable[[object], None] | None = None
    is_paused: Callable[[], bool] | None = None
    is_stop_requested: Callable[[], bool] | None = None
    is_cancelled: Callable[[], bool] | None = None

    def emit_state(self, code: str, message: str) -> None:
        if self.on_state is not None:
            self.on_state(code, message)

    def emit_progress(self, height: int, width: int, frames: int) -> None:
        if self.on_progress is not None:
            self.on_progress(height, width, frames)

    def emit_preview(self, image) -> None:  # noqa: ANN001
        if self.on_preview is not None:
            self.on_preview(image)

    def paused(self) -> bool:
        return bool(self.is_paused()) if self.is_paused else False

    def stop_requested(self) -> bool:
        return bool(self.is_stop_requested()) if self.is_stop_requested else False

    def cancelled(self) -> bool:
        return bool(self.is_cancelled()) if self.is_cancelled else False


class ScrollStitcher:
    """稳定帧 → 画布 的状态机（纯逻辑，可脱离线程单测）。

    ``feed()`` 是唯一入口：每帧稳定帧喂一次，返回状态码。
    """

    def __init__(self, width: int, params: ScrollParams,
                 callbacks: LoopCallbacks | None = None) -> None:
        self.params = params
        self.callbacks = callbacks or LoopCallbacks()
        self.canvas = StitchCanvas(width, max_height=params.max_height,
                                   chunk=params.canvas_chunk)
        self.first_frame = None        # 首帧（含固定区），finish_fixed 还顶带用
        self.prev_frame = None         # 上一帧稳定帧（固定区检测的比对侧）
        self.prev_gray = None          # 上一帧灰度（匹配基准）
        self.last_frame = None         # 最近一帧稳定帧（finish_fixed 还底带用）
        self.last_shift = 0            # 上一次成功净位移（搜索窗外推）
        self.same_streak = 0           # 连续 same 计数（判停）
        self.fail_streak = 0           # 连续失败计数（插缺口）
        self.fixed_bottom = 0          # 固定底高（跨帧取最大，ShareX 策略）
        self.fixed_top = 0             # 固定顶高（第二帧后检测，模板避开它）
        self.fixed_top_pending = False
        self._canvas_origin = 0        # 画布坐标 → 帧内容坐标的偏移（trim_top 后为顶带高）
        self._prev_page_pos = 0        # 上一帧顶部的页面位置（一致性验证几何用）
        self._bottom_trimmed = False   # 固定底带是否已从画布尾部回溯裁剪过
        self.bottom_reached = False    # 已判定到底
        self.frames_seen = 0
        self.gaps: list[tuple[int, int]] = field(default_factory=list)

    # ------------------------------------------------------------------ #
    def feed(self, frame) -> str:  # noqa: ANN001
        """喂入一帧稳定帧。返回 ``ok / best_guess / failed / gap / same / bottom``。"""
        import numpy as np

        self.frames_seen += 1
        self.last_frame = frame

        if self.prev_gray is None:
            self._seed_first(frame)
            return "ok"

        new_gray = gray_from_bgr(frame)
        # 固定底区检测只在「画面动过」时有意义：两帧全同 = 用户停手，
        # 没有任何滚动证据，此时全图恒常会被误判成巨大的固定区。
        frames_identical = (self.prev_frame is not None
                            and self.prev_frame.shape == frame.shape
                            and bool(np.array_equal(self.prev_frame, frame)))
        if not frames_identical:
            detected = detect_fixed_bottom_safe(self.prev_frame, frame, self.params)
            if detected > self.fixed_bottom:
                grew = detected - self.fixed_bottom
                self.fixed_bottom = detected
                if grew > 0 and not self._bottom_trimmed:
                    # 首帧写入时固定底区还未可知 —— 检测出来后回溯裁掉画布尾部
                    # 混入的固定底带（它由 finish_fixed 统一还原一次）。只裁一次：
                    # 之后各帧的追加行数公式已把底界算进去。
                    self.canvas.rollback(grew)
                    self._bottom_trimmed = True
                    log.debug("回溯裁掉画布尾部固定底带 %d 行", grew)

        # 固定顶带高度（跨帧记忆）：模板匹配必须避开它，否则吸顶导航
        # 会作为「最强的固定特征」主导模板，把匹配拖向错误对齐。
        if self.fixed_top_pending:
            self.fixed_top = self._detect_fixed_top_now(frame)
            self.fixed_top_pending = False
            if self.fixed_top > 0:
                # 首帧写入时顶带还未可知 —— 检测出来后回溯裁掉画布头部的
                # 顶带（deepin「每帧裁顶带、末尾还原一次」语义；不裁会
                # 与 finish_fixed 还原的顶带重复一段）。
                trimmed = self.canvas.trim_top(self.fixed_top)
                if trimmed:
                    # 画布坐标系原点随之后移：canvas[0] 现在对应帧内容的
                    # 第 fixed_top 行。后续几何计算（画布一致性验证的
                    # 对齐点）都要加回这个偏移。
                    self._canvas_origin += trimmed
                    log.debug("回溯裁掉画布头部固定顶带 %d 行", trimmed)

        result = estimate_offset(self.prev_gray, new_gray, self.params,
                                 last_shift=self.last_shift,
                                 fixed_top=self.fixed_top)

        if result.status == "same":
            return self._on_same_or_back(frame)
        self.same_streak = 0
        self.bottom_reached = False

        if result.status == "ok":
            self.fail_streak = 0
            # 追加前的画布一致性验证（公式依赖追加前的画布高）。大步进时
            # 重叠薄、验无可验（放行）；周期内容的帧间假峰在可验证的
            # 重叠区会被画布证伪 —— 不符即回滚检测（方向反转帧间必给假峰，
            # 因为搜索域只有正向）。
            consistent = self._canvas_consistent(frame, result.shift)
            if consistent:
                self._append_shift(result.shift, frame, new_gray, best_guess=False)
                return "ok"
            removed = self.try_rollback(frame)
            if removed > 0:
                return "rollback"
            self.callbacks.emit_state(
                "failed", "有一下没对上（可能滚太快）：请放慢一点")
            return "failed"

        if result.status == "best_guess":
            # 黄 = 帧间证据不足。**绝不安全拼**：周期内容（聊天记录的重复
            # 头像/气泡、重复表头）的假峰一旦拼上就是整段重复（实拍复现）。
            # 交给画布尾部匹配重新对齐 —— 全局唯一对齐是唯一的真值锚。
            canvas_shift = self._match_against_canvas(frame)
            if canvas_shift is not None and canvas_shift >= self.params.min_shift:
                self.fail_streak = 0
                self._append_shift(canvas_shift, frame, new_gray, best_guess=False)
                return "ok"
            if canvas_shift is not None:
                removed = self.try_rollback(frame)
                return "rollback" if removed > 0 else "same"
            return self._on_failed(frame, new_gray)

        # failed：可能是帧间跨度过大（猛滚一档，位移超出视口可检测上限）。
        # 画布尾部比上一帧长得多，能覆盖更大的位移 —— 先问画布。
        canvas_shift = self._match_against_canvas(frame)
        if canvas_shift is not None:
            if canvas_shift >= self.params.min_shift:
                self.fail_streak = 0
                self._append_shift(canvas_shift, frame, new_gray, best_guess=False)
                return "ok"
            # 对齐成功但没有新内容：用户往回滚到了已拼接的位置。
            removed = self.try_rollback(frame)
            return "rollback" if removed > 0 else "same"
        return self._on_failed(frame, new_gray)

    # ------------------------------------------------------------------ #
    def _seed_first(self, frame) -> None:  # noqa: ANN001
        self.first_frame = frame
        bottom = self._content_bottom(frame)
        self.canvas.append_first(frame, bottom=bottom)
        self.prev_frame = frame
        self.prev_gray = gray_from_bgr(frame)
        self.last_frame = frame
        # 固定顶带要等第二帧才能检测（需要「动过」的对照）
        self.fixed_top_pending = True
        self._broadcast()
        self.callbacks.emit_state("capturing", "请在选区里滚动鼠标滚轮；滚多快都可以，"
                                                "画面停稳后自动拼接")

    def _detect_fixed_top_now(self, frame) -> int:  # noqa: ANN001
        """用首帧 vs 当前帧的顶部逐行比对得出固定顶带高度。"""
        import numpy as np

        first = self.first_frame
        if first is None or frame is None or first.shape != frame.shape:
            return 0
        limit = min(int(self.params.fixed_edge_max_ratio * first.shape[0]),
                    max(8, self.params.fixed_edge_px * 3))
        eps = self.params.fixed_equal_eps
        a = first.astype(np.int16)
        b = frame.astype(np.int16)
        fixed = 0
        for row in range(limit):
            if not bool((np.abs(a[row] - b[row]) <= eps).all()):
                break
            fixed = row + 1
        return fixed

    def _on_same_or_back(self, frame) -> str:  # noqa: ANN001
        """"same" 有两种：停手/到底（内容没动）与**往回滚到已拼过的位置**。

        先做回滚检测：新帧与画布尾部吻合 → 回退游标；否则按停手处理。
        """
        import numpy as np

        if self.frames_seen > 2 and self.canvas.height > 64:
            new_gray = gray_from_bgr(frame)
            tail = np.ascontiguousarray(
                gray_from_bgr(self.canvas.region()[-self._CANVAS_TAIL:].copy()))
            overlap = min(tail.shape[0], new_gray.shape[0])
            if overlap >= 64:
                diff = np.abs(tail[-overlap:].astype(np.int16)
                              - new_gray[:overlap].astype(np.int16))
                if float(diff.mean()) <= self._CANVAS_RESIDUAL:
                    # 新帧顶与画布尾完全衔接 = 纯回滚（没有新内容）
                    return self._on_same_counted()
        self.same_streak = 0
        return self._handle_back_scroll(frame) if self._looks_like_rollback(frame) \
            else self._on_same_counted()

    def _looks_like_rollback(self, frame) -> bool:  # noqa: ANN001
        import numpy as np

        new_gray = gray_from_bgr(frame)
        if new_gray is None or self.canvas.height < 128:
            return False
        tail = np.ascontiguousarray(
            gray_from_bgr(self.canvas.region()[-self._CANVAS_TAIL:].copy()))
        probe = min(1024, tail.shape[0], new_gray.shape[0])
        if probe < 64:
            return False
        diff = np.abs(tail[-probe:].astype(np.int16)
                      - new_gray[:probe].astype(np.int16))
        return bool(float(diff.mean()) <= self._CANVAS_RESIDUAL)

    def _handle_back_scroll(self, frame) -> str:  # noqa: ANN001
        removed = self.try_rollback(frame)
        if removed > 0:
            return "rollback"
        return self._on_same_counted()

    def _on_same_counted(self) -> str:
        self.same_streak += 1
        self.fail_streak = 0
        if self.same_streak >= self.params.bottom_frames and not self.bottom_reached:
            self.bottom_reached = True
            self.callbacks.emit_state("bottom", "画面不再变化：可能已经到底。"
                                                "点「完成」取图，或继续滚动")
            return "bottom"
        return "same"

    def _on_failed(self, frame=None, new_gray=None) -> str:  # noqa: ANN001
        # 失败也要推进基准帧：不推进的话下一帧相对旧基准的位移继续变大，
        # 只会越错越远（实拍复现：连续失败 → 每帧一条缺口 → 雪崩）。
        # 推进后下一帧的帧间位移回到「单帧步进」，重新对上的概率大得多。
        if frame is not None and new_gray is not None:
            self.prev_frame = frame
            self.prev_gray = new_gray
            self.last_shift = 0
        self.fail_streak += 1
        if self.fail_streak >= FAIL_GAP_AFTER:
            self.fail_streak = 0
            # 缺口带只标一次、尺寸封顶：真实缺失多少没人知道，标一片
            # 巨大的斜纹是在伪造「我们有内容」的假象（实拍里那半屏蓝带）。
            gap = min(GAP_MAX_ROWS, max(64, self.canvas.height // 20))
            self.canvas.append_gap(gap, message="连续匹配失败")
            self.callbacks.emit_state("gap", "⚠ 此处内容缺失（滚动过快或画面异常），"
                                             "可往回滚重试")
            self._broadcast()
            return "gap"
        self.callbacks.emit_state("failed", "有一下没对上：请放慢滚动速度")
        return "failed"

    # ------------------------------------------------------------------ #
    def _append_shift(self, shift: int, frame, new_gray, *,  # noqa: ANN001
                      best_guess: bool) -> None:
        """净位移 ``shift``（视口下移 shift 行）：追加画布没有的页面区间。

        页面坐标：画布尾 = ``origin + canvas.height``（追加前），本帧顶
        ``p_new = _prev_page_pos + shift``。追加段 = 页面
        ``[canvas_end, canvas_end + shift)`` 在本帧内的切片，帧内起点
        ``i0 = canvas_end − p_new``，行数截断到内容底界之内（固定底区
        由 ``finish_fixed`` 统一还原，不参与拼接）。
        """
        canvas_end = self._canvas_origin + self.canvas.height
        p_new = self._prev_page_pos + shift
        i0 = canvas_end - p_new
        bottom = self._content_bottom(frame)
        rows = max(0, min(shift, bottom - i0))
        if rows <= 0:
            self._prev_page_pos = p_new
            self.last_shift = shift
            self.prev_frame = frame
            self.prev_gray = new_gray
            return
        self.canvas.append_slice(frame, i0, rows, best_guess=best_guess)
        self.last_shift = shift
        self.prev_frame = frame
        self.prev_gray = new_gray
        self._prev_page_pos = p_new
        self._broadcast()

    def _content_bottom(self, frame) -> int:  # noqa: ANN001
        return content_bottom_safe(int(frame.shape[0]), self.fixed_bottom, self.params)

    def _canvas_consistent(self, frame, shift: int) -> bool:  # noqa: ANN001
        """验证 matcher 的对齐与画布全局一致（重叠区逐像素比对）。

        页面坐标推导：上一帧顶的页面位置 ``p_prev``（跨帧记忆，首帧为 0），
        本帧顶 ``p_new = p_prev + shift``。画布覆盖页面区间
        ``[origin, origin + canvas_h)``。帧内行 ``i`` 对应页面 ``p_new + i``，
        因此重叠区 = ``i ∈ [max(fixed_top, origin − p_new), canvas_end − p_new)``
        （固定顶带不在画布里，跳过；固定底区下的行不存在于画布）。比对
        全部重叠行；可验行数不足时放行（无更强证据）。

        直接比对 **BGR**（画布与帧同域，零转换）：灰度会把不同颜色的
        条纹压成相近值（同相位假峰的灰度残差可低到 4），BGR 能识破。
        """
        import numpy as np

        canvas_h = self.canvas.height
        if canvas_h < 128:
            return True

        origin = self._canvas_origin
        canvas_end = origin + canvas_h
        p_new = self._prev_page_pos + shift
        i_start = max(self.fixed_top, origin - p_new, 0)
        i_end = min(int(frame.shape[0]), canvas_end - p_new)
        if i_end - i_start < 56:
            return True  # 与 matcher 的最小重叠一致：无可验之行，放行
        c_start = p_new + i_start - origin
        c_end = p_new + i_end - origin
        if c_start < 0 or c_end > canvas_h:
            return False
        tail = self.canvas.region()[c_start:c_end, :, :3]
        seg = frame[i_start:i_end, : self.canvas.width, :3]
        diff = np.abs(tail.astype(np.int16) - seg.astype(np.int16))
        return bool(float(diff.mean()) <= self._CANVAS_RESIDUAL)

    # ------------------------------------------------------------------ #
    #: 画布尾部搜索窗的长度（PHYS px）。画布比视口长得多，尾部 4096 行
    #: 足以覆盖「上一帧 + 若干次失败帧」跨度的位移。
    _CANVAS_TAIL = 4096
    #: 画布搜索命中所需的重叠区最小残差（灰阶）。与 matcher 的 ok 阈值一致。
    _CANVAS_RESIDUAL = 12.0

    def _match_against_canvas(self, frame) -> int | None:  # noqa: ANN001
        """拿画布尾部当搜索图匹配新帧顶部，返回应追加的行数。

        用途：帧间跨度过大（猛滚，位移 > 视口可检测上限）时上一帧帮不上忙，
        但画布尾部记录了更长的一段内容 —— 新帧顶部一定出现在其中（只要
        这段内容没被滚出画布尾部窗口）。命中条件：NCC 峰 + 重叠区像素级
        残差达标（与 matcher 同一标准，防止周期内容假峰）。

        返回 ``None`` 表示画布也给不出可信对齐。
        """
        import numpy as np

        if self.canvas.height < 128:
            return None
        from .matcher import HAS_CV2, gray_from_bgr

        new_gray = gray_from_bgr(frame)
        if new_gray is None:
            return None
        # 画布是 BGR；匹配在灰度域进行（与 matcher 同域，残差验证也用灰度）
        tail_bgr = np.ascontiguousarray(self.canvas.region()[-self._CANVAS_TAIL:])
        tail = np.ascontiguousarray(gray_from_bgr(tail_bgr))
        template_h = min(max(self.params.template_min, tail.shape[0] // 4),
                         new_gray.shape[0] // 2, 256)
        if template_h < 24:
            return None
        template = np.ascontiguousarray(new_gray[:template_h])

        tail_len = tail.shape[0]
        if HAS_CV2:
            import cv2

            scores = cv2.matchTemplate(tail, template, cv2.TM_CCOEFF_NORMED).ravel()
        else:
            from .matcher import _numpy_scores

            scores = _numpy_scores(template, tail, tail_len)
        if scores.size == 0:
            return None

        order = np.argsort(scores)[::-1][:5]
        for index in order:
            y_tail = int(index)
            score = float(scores[y_tail])
            if score < 0.5:
                break
            overlap_tail = tail_len - y_tail    # 搜索图内剩余行数
            overlap_new = min(overlap_tail, new_gray.shape[0])
            if overlap_new < 64:
                continue
            # 重叠区残差验证：画布尾部 vs 新帧顶部
            canvas_seg = tail[y_tail: y_tail + overlap_new]
            diff = np.abs(canvas_seg.astype(np.int16)
                          - new_gray[:overlap_new].astype(np.int16))
            if float(diff.mean()) > self._CANVAS_RESIDUAL:
                continue
            # 新帧顶对齐画布 y_tail 处 → 画布尾(=y_tail+overlap_tail)对应
            # 新帧的 overlap_tail 行。追加行数 = 帧高 − overlap_tail
            # （截断到内容底界之内，固定底区由 finish_fixed 还原）。
            appended = min(new_gray.shape[0] - overlap_new,
                           self._content_bottom(frame) - overlap_new)
            if appended >= self.params.min_shift:
                return int(appended)
            return 0  # 对齐成功但没有新内容（画布已包含全部）
        return None

    def _verify_against_canvas(self, frame, shift: int) -> int | None:  # noqa: ANN001
        """黄帧的画布复核：画布给出的对齐是否与模板对齐一致。

        一致（返回画布行数）→ 用画布结果拼（绿）；不一致 → 保持模板黄。
        """
        import numpy as np

        if self.canvas.height < 128:
            return None
        from .matcher import gray_from_bgr

        new_gray = gray_from_bgr(frame)
        if new_gray is None:
            return None
        probe = min(self._CANVAS_TAIL, self.canvas.height)
        tail = np.ascontiguousarray(
            gray_from_bgr(self.canvas.region()[-probe:].copy()))
        overlap = min(probe, new_gray.shape[0] - shift)
        if overlap < 64:
            return None
        # 假设：模板对齐正确 → 画布尾部 overlap 行 == 新帧 [shift, shift+overlap)
        canvas_seg = tail[-overlap:]
        new_seg = new_gray[shift: shift + overlap]
        diff = np.abs(canvas_seg.astype(np.int16) - new_seg.astype(np.int16))
        if float(diff.mean()) <= self._CANVAS_RESIDUAL:
            return shift
        return None

    def _broadcast(self) -> None:
        self.callbacks.emit_progress(self.canvas.height, self.canvas.width,
                                     self.canvas.frames)
        self.callbacks.emit_preview(self.canvas.preview(self.params.preview_width))

    # ------------------------------------------------------------------ #
    def try_rollback(self, frame) -> int:  # noqa: ANN001
        """用户往回滚：新帧与画布尾部的对齐点即新的画布尾。

        从画布尾部向回探测（步进 ``_ROLLBACK_STEP``）：找到新帧与画布
        重叠且逐像素吻合的最长段，回退「画布尾 − 对齐点」行。
        返回实际回滚行数（0 = 不是回滚，只是普通失败帧）。
        """
        import numpy as np

        if self.first_frame is None or self.canvas.height < 64:
            return 0
        new_gray = gray_from_bgr(frame)
        if new_gray is None:
            return 0
        tail = np.ascontiguousarray(
            gray_from_bgr(self.canvas.region().copy()))
        probe = min(_ROLLBACK_PROBE, tail.shape[0])
        # 找「残差最小」的对齐点：确定性渲染下真实对齐残差 ≈ 0，
        # 周期内容在多个 offset 上残差都低 —— 取最小者唯真。
        # （mean<1 的硬门槛排除巧合；不 break，让最小残差自己胜出。）
        best_removed = 0
        best_diff = None
        for offset in range(0, probe, _ROLLBACK_STEP):
            length = min(new_gray.shape[0], tail.shape[0] - offset)
            if length < 32:
                break
            canvas_seg = tail[tail.shape[0] - offset - length:
                              tail.shape[0] - offset]
            diff = float(np.abs(canvas_seg.astype(np.int16)
                                - new_gray[:length].astype(np.int16)).mean())
            if diff < 1.0 and (best_diff is None or diff < best_diff):
                best_diff = diff
                # 对齐点 = 画布 y = len(tail) − offset − length（新帧顶对齐处），
                # 回滚量 = 对齐点之后的行数 = offset + length。
                best_removed = offset + length
        if best_removed <= 0:
            return 0
        removed = self.canvas.rollback(best_removed)
        if removed > 0:
            # 画布尾已对齐到本帧顶部：本帧内容全部在画布之外，立即整帧追加
            # （否则下一帧只按 shift 追加，会漏掉回滚帧携带的中间内容）。
            # 页面位置同步回退：本帧顶 = 画布尾的页面位置。
            bottom = self._content_bottom(frame)
            self.canvas.append_slice(frame, 0, min(int(frame.shape[0]), bottom))
            self._prev_page_pos = self._canvas_origin + self.canvas.height \
                - min(int(frame.shape[0]), bottom)
            self.prev_frame = frame
            self.prev_gray = new_gray
            self.last_shift = 0
            self.same_streak = 0
            self.bottom_reached = False
            self._broadcast()
            self.callbacks.emit_state("rollback", f"已往回退 {removed} px")
        return removed

    # ------------------------------------------------------------------ #
    def finish(self, message: str = "") -> ScrollDocument:
        """收尾：固定区还原 + 产出文档。"""
        text = message or ("拼接完成" + ("（含缺口）" if self.canvas.gaps else ""))
        document = self.canvas.finish_fixed(
            text, ok=self.canvas.height > 0,
            first_frame=self.first_frame, last_frame=self.last_frame,
            fixed_top=self.fixed_top, fixed_bottom=self.fixed_bottom)
        self.callbacks.emit_state("done", text)
        return document


# --------------------------------------------------------------------------- #
# 纯函数包装（fixed.py 的可注入版本，np 不可用时安全返回）
# --------------------------------------------------------------------------- #
def detect_fixed_bottom_safe(prev_frame, new_frame, params: ScrollParams) -> int:  # noqa: ANN001
    from .fixed import detect_fixed_bottom

    try:
        return detect_fixed_bottom(prev_frame, new_frame, params)
    except Exception:  # noqa: BLE001 - 固定区检测失败不影响主流程
        return 0


def content_bottom_safe(frame_height: int, fixed_bottom: int,
                        params: ScrollParams) -> int:
    from .fixed import content_bottom

    return content_bottom(frame_height, fixed_bottom, params)


# --------------------------------------------------------------------------- #
# 阻塞主循环
# --------------------------------------------------------------------------- #
def run_stitch_loop(region_width: int, params: ScrollParams, callbacks: LoopCallbacks, *,
                    cancel_event: threading.Event, grabber,  # noqa: ANN001
                    capture_thread: bool = True) -> ScrollDocument:
    """阻塞式主循环：消费采集线程的连续帧，直到停止/取消/采集结束。

    ``grabber`` 需满足 :class:`~snapforge.core.scroll.grabber.GrabberProtocol`；
    测试注入假抓帧器即可（``capture_thread=False`` 时由调用方直接喂帧）。
    """
    stitcher = ScrollStitcher(region_width, params, callbacks)
    frame_queue: queue.Queue = queue.Queue(maxsize=8)
    thread: CaptureThread | None = None
    if capture_thread:
        thread = CaptureThread(grabber, params, frame_queue, cancel_event)
        thread.start()
    callbacks.emit_state("capturing", "请在选区里滚动鼠标滚轮")

    try:
        while not cancel_event.is_set() and not callbacks.stop_requested():
            if callbacks.cancelled():
                return ScrollDocument(message="已取消", ok=False)
            if callbacks.paused():
                time.sleep(0.05)
                continue
            try:
                item = frame_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if item is None:
                break
            frame, _timestamp = item
            if not hasattr(frame, "shape"):
                continue  # 错误哨兵

            status = stitcher.feed(frame)
            if status == "failed" and stitcher.frames_seen > 2:
                stitcher.try_rollback(frame)
    finally:
        cancel_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    return stitcher.finish()
