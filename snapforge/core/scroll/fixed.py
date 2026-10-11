"""固定区（sticky header/footer）检测与还原.

固定元素是滚动截图的第一大敌人：吸顶导航栏在每一屏的同一位置重复出现，
直接拼接会在长图里把它印 N 遍。

业界做法（ShareX AutoIgnoreBottomEdge + deepin「裁剪并还原」）：

1. **检测**：相邻两帧稳定帧在最底部逐行比对，连续相同的行数 = 固定底高
   （ShareX 从 ``max(50, H/10)`` 起扫、上限 ``H/3``，检测结果跨帧记忆取最大）。
   稳定帧是确定性渲染 —— 相同内容逐位相等，逐行比对既快又准。
   顶部固定区不需要检测：模板取自新帧「固定区之下」，底部固定区在
   匹配前裁掉即可（:func:`content_bottom`）。
2. **还原**：拼接完成后，把**第一帧**的固定顶带还原到长图最顶端、
   **最后一帧**的固定底带还原到最底端（deepin 方案）——
   长图保留一次完整的 header/footer，观感与手动截图一致。

所有单位为 PHYS 像素；图像为 BGR uint8。
"""

from __future__ import annotations

from .params import ScrollParams

__all__ = ["detect_fixed_bottom", "content_bottom"]

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

#: 固定区判定的最少确信行数：连续相同少于该值视为巧合，不计。
_MIN_CONFIDENT = 8


def detect_fixed_bottom(prev_frame, new_frame, params: ScrollParams) -> int:
    """检测相邻两帧稳定帧的底部固定区高度（PHYS px）。

    从**最末行**向上逐行比对两帧：连续相同的行数即固定底高，少于
    ``_MIN_CONFIDENT`` 行视为 0（几行的巧合相同不足为信）。固定区高度
    不需要预设 —— 内容行两帧不同会把计数自然截断在固定区边界。
    记忆/取最大值由调用方完成（跨帧状态不属于纯函数）。
    """
    if prev_frame is None or new_frame is None or np is None:
        return 0
    if prev_frame.shape != new_frame.shape:
        return 0
    height = int(prev_frame.shape[0])
    if height < 16:
        return 0

    scan_max = min(max(8, int(params.fixed_edge_max_ratio * height)),
                   height - 4)
    a = prev_frame.astype(np.int16)
    b = new_frame.astype(np.int16)
    fixed = 0
    for row in range(height - 1, height - 1 - scan_max, -1):
        diff = np.abs(a[row] - b[row])
        if not bool((diff <= params.fixed_equal_eps).all()):
            break
        fixed = height - row
    if fixed < _MIN_CONFIDENT:
        return 0
    return int(fixed)


def content_bottom(frame_height: int, fixed_bottom: int, params: ScrollParams) -> int:
    """裁掉固定底区后的「内容底界」（匹配与拼接共用这个边界）。

    固定区不参与匹配也不参与拼接（它会被还原到最后）。
    """
    if fixed_bottom <= 0:
        return int(frame_height)
    cap = max(8, int(params.fixed_edge_max_ratio * frame_height))
    return max(int(frame_height) - min(fixed_bottom, cap), 8)
