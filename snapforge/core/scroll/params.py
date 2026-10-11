"""长截图参数（观测式静止抓帧引擎）.

设计路线来自业界成熟实现的交叉验证（详见 ``docs/13-长截图重写设计.md``）：

* **只在画面静止后抓帧**（ShareX ``ScrollDelay=300ms``、PixPin「滚一下拼一段」、
  GoFullPage 等合成器静置后抓帧）—— 静止帧之间永远是**整数偏移**，
  从根上消灭亚像素/撕裂/模糊帧三类问题；
* **受限窗口 NCC 模板匹配**（deepin 实测选型 ``TM_CCOEFF_NORMED``，
  峰值 ≥0.8 才接受）；
* **固定区裁剪 + 还原**（ShareX AutoIgnoreBottomEdge、deepin「首帧还顶、末帧还底」）;
* **三色状态机**（ShareX 绿=成功 / 黄=best-guess / 红=失败）。

**长度单位一律为 PHYS 像素（设备像素）**。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["ScrollParams", "DEFAULT_PARAMS"]


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _clamp_int(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


@dataclass(frozen=True)
class ScrollParams:
    """一次长截图会话的全部参数。"""

    # ------------------------------------------------------------------ #
    # 抓帧
    # ------------------------------------------------------------------ #
    #: 采集线程的抓帧节奏（fps）。**连续抓帧**（PixPin/ShareX 工作方式）：
    #: 画面一变就投递，拼接端逐帧估计位移。30fps 下瞬时 6000 px/s 的快滚
    #: 每帧位移 200px，远在可匹配范围内 —— 抓得越密位移越小越容易匹配，
    #: 这是「滚多快都识别得到」的物理前提。静止时自动降频省 CPU。
    watch_fps: float = 30.0
    #: 画面静止 ``settle_seconds`` 秒 → 判停提示（「可能到底了」）并降频。
    #: 不再门控抓帧 —— 旧版「静止才抓一帧」导致持续滚动期间一帧不抓，
    #: 滚过的内容根本没被拍到（用户感知：反应慢 + 快滚识别不到）。
    settle_seconds: float = 0.25
    #: 两帧稳定帧之间允许的最小净位移（PHYS px）。滚动一档通常是
    #: 100~160 逻辑 px，dpr≥1 的物理像素远大于此；真值小于该阈值时内容
    #: 变化太小，直接沿用已有画布（避免把同一屏内容重复拼接）。
    min_shift: int = 8

    # ------------------------------------------------------------------ #
    # 偏移估计（受限窗口 NCC 模板匹配）
    # ------------------------------------------------------------------ #
    #: NCC 峰值接受阈值（deepin：0.8）。达到即「绿色」硬拼。
    ncc_accept: float = 0.80
    #: NCC 降级下限。``best_guess_floor ≤ score < ncc_accept`` 时用该偏移
    #: 拼接一次并标黄（ShareX bestMatchCount 兜底，黄色 = 部分成功）；
    #: 低于下限丢帧（红色提示），连续丢帧按用户滚太快提示。
    best_guess_floor: float = 0.55
    #: 匹配模板的高度占视口高度的比例（long-shot-rs 用 20%）。
    template_ratio: float = 0.20
    #: 模板高度下限（PHYS px）。视口太矮（用户只框了一条）时保证模板
    #: 仍有足够信息量；同时模板高度不超过视口的一半，保证永远留有重叠区。
    template_min: int = 48
    #: 搜索窗口：上一次净位移 × ``search_gain`` + ``search_pad``（PHYS px）。
    #: 匀速/加速滚动外推（baotlake predict 思路）；上限由
    #: ``search_max_ratio`` 兜底。
    search_gain: float = 2.0
    search_pad: int = 240
    #: 搜索上限占视口高度的比例（long-shot-rs：≤500px 且 ≤0.6·H；
    #: 重叠不足 40% 的位移物理上已不可靠，这是硬约束不是调优项）。
    search_max_ratio: float = 0.60
    #: 搜索下限（PHYS px），保证起步第一帧有窗口。
    search_min: int = 240

    # ------------------------------------------------------------------ #
    # 判停
    # ------------------------------------------------------------------ #
    #: 连续 ``bottom_frames`` 帧稳定帧完全相同（无净位移）→ 判定到底，
    #: 自动收工（ShareX：最近两帧全等即 break）。双帧确认避免
    #: 「用户停手阅读」被误判成「到底」—— 判停给出的是完成态，停手只是等待。
    bottom_frames: int = 2

    # ------------------------------------------------------------------ #
    # 固定区（sticky header/footer）检测与还原
    # ------------------------------------------------------------------ #
    #: 底部固定区检测：从「倒数第 ``fixed_edge_px`` 行」开始向上逐行比对
    #: （ShareX 起点策略 max(50, H/10)，扫描上限 ``fixed_edge_max_ratio``）。
    #: 连续相同的行数 = 固定底高。
    fixed_edge_px: int = 56
    #: 底部固定区扫描上限占视口高度比例（ShareX 用 H/3）。
    fixed_edge_max_ratio: float = 0.30
    #: 两行视为「相同」的容差（灰阶 0~255）。截图是确定性渲染，
    #: 相同内容逐位相等，容差只吸收极少的抖动（时钟/动画除外）。
    fixed_equal_eps: int = 2

    # ------------------------------------------------------------------ #
    # 超时与画布
    # ------------------------------------------------------------------ #
    #: 无任何输入且画面长时间不变时自动收工（防止用户忘记「完成」空转）。
    idle_timeout_s: float = 90.0
    #: 画布最大高度（PHYS px）。约 32768 是常见图像格式的安全线。
    max_height: int = 32768
    #: 预分配块行数（画布按块翻倍增长，均摊 O(n)）。
    canvas_chunk: int = 2048
    #: 实时预览的目标宽度（PHYS px）。
    preview_width: int = 96

    # ------------------------------------------------------------------ #
    # 校验
    # ------------------------------------------------------------------ #
    def __post_init__(self) -> None:
        object.__setattr__(self, "watch_fps", _clamp(self.watch_fps, 5.0, 60.0))
        object.__setattr__(self, "settle_seconds", _clamp(self.settle_seconds, 0.05, 2.0))
        object.__setattr__(self, "min_shift", _clamp_int(self.min_shift, 1, 400))
        object.__setattr__(self, "ncc_accept", _clamp(self.ncc_accept, 0.5, 1.0))
        object.__setattr__(self, "best_guess_floor", _clamp(self.best_guess_floor, 0.3, 0.95))
        if self.best_guess_floor > self.ncc_accept:
            object.__setattr__(self, "best_guess_floor", self.ncc_accept)
        object.__setattr__(self, "template_ratio", _clamp(self.template_ratio, 0.1, 0.4))
        object.__setattr__(self, "template_min", _clamp_int(self.template_min, 16, 400))
        object.__setattr__(self, "search_gain", _clamp(self.search_gain, 1.0, 6.0))
        object.__setattr__(self, "search_pad", _clamp_int(self.search_pad, 32, 2000))
        object.__setattr__(self, "search_max_ratio", _clamp(self.search_max_ratio, 0.3, 0.9))
        object.__setattr__(self, "search_min", _clamp_int(self.search_min, 64, 2000))
        object.__setattr__(self, "bottom_frames", _clamp_int(self.bottom_frames, 1, 10))
        object.__setattr__(self, "fixed_edge_px", _clamp_int(self.fixed_edge_px, 0, 1000))
        object.__setattr__(self, "fixed_edge_max_ratio",
                           _clamp(self.fixed_edge_max_ratio, 0.0, 0.5))
        object.__setattr__(self, "fixed_equal_eps", _clamp_int(self.fixed_equal_eps, 0, 32))
        object.__setattr__(self, "idle_timeout_s", _clamp(self.idle_timeout_s, 10.0, 3600.0))
        object.__setattr__(self, "max_height", _clamp_int(self.max_height, 1024, 200000))
        object.__setattr__(self, "canvas_chunk", _clamp_int(self.canvas_chunk, 256, 16384))
        object.__setattr__(self, "preview_width", _clamp_int(self.preview_width, 48, 480))


DEFAULT_PARAMS = ScrollParams()
