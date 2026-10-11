"""长截图算法内核（观测式静止抓帧引擎）.

依赖方向（``tests/test_scroll_contract.py`` 钉死）::

    session.py → loop.py → {matcher, fixed, stitcher} → numpy (+cv2 可选)
                         → watcher.py → grabber.py → x11.py → ctypes

* **纯数值半区**（本文件导出的部分）：``params`` / ``matcher`` / ``fixed`` /
  ``stitcher`` / ``loop``。它们不 import PySide6、不 import ``..x11``，
  全部单测可以在**没有 DISPLAY** 的环境里跑。
* **系统耦合半区**：``grabber``（XShm 零拷贝抓帧）、``watcher``（采集线程）、
  ``session``（QThread 封装）。

核心思想（业界共识，详见 ``docs/13-长截图重写设计.md``）：**只在画面静止后
抓帧** —— 用户滚轮停下的瞬间合成器把画面稳定到整数滚动位置，静止帧之间
永远是整数偏移。滚多快都无所谓：快滚只是让步进变大，每帧都是干净的。

所有算法的距离/高度/位移单位都是 **PHYS 像素（设备像素）**，不是 Qt 逻辑像素。
"""

from __future__ import annotations

from .fixed import content_bottom, detect_fixed_bottom
from .matcher import HAS_CV2, MatchResult, estimate_offset, gray_from_bgr
from .params import DEFAULT_PARAMS, ScrollParams
from .stitcher import ScrollDocument, StitchCanvas

__all__ = [
    # params
    "ScrollParams",
    "DEFAULT_PARAMS",
    # matcher
    "HAS_CV2",
    "MatchResult",
    "gray_from_bgr",
    "estimate_offset",
    # fixed
    "detect_fixed_bottom",
    "content_bottom",
    # stitcher
    "ScrollDocument",
    "StitchCanvas",
]
