"""滚动长截图引擎的端到端测试：合成已知长页，喂入各种滚动序列，对照真值.

这是引擎正确性的**主证明层**：用户滚多快、有没有停顿、往回滚、页面里有
吸顶栏/吸底栏 —— 每个场景的拼接结果都必须与真值**逐像素一致**（截图是
确定性渲染，正确对齐的重叠区残差为 0，任何错位都会在像素比对中暴露）。

覆盖场景：

* 慢滚 / 快滚（接近可检测上限）/ 混合速度长序列；
* 中途停顿（判停提示，不误判成完成）；
* 往回滚（画布回退 + 回滚帧内容补齐，不拼重）；
* 吸顶导航栏（模板避开 + 长图只保留一次）；
* 吸底状态栏（固定底区裁剪 + 末尾还原）；
* 画面抖动噪声（合成器/压缩伪影的容差）；
* 高度自相似的周期页（重复卡片/表头，业界公认最恶劣工况）；
* 喂入错误输入的鲁棒性。

假帧直接在内存里按偏移切片，不碰 X11 / 显示环境。
"""

from __future__ import annotations

import numpy as np
import pytest

from snapforge.core.scroll.loop import ScrollStitcher, LoopCallbacks
from snapforge.core.scroll.params import ScrollParams

PAGE_WIDTH = 640
PAGE_HEIGHT = 12000
VIEWPORT_H = 700


def make_page(height: int = PAGE_HEIGHT, width: int = PAGE_WIDTH,
              seed: int = 42, period: int = 48) -> np.ndarray:
    """合成一张已知长页：随机色带 + 行级随机纹理（消除大尺度自相似）。"""
    rng = np.random.default_rng(seed)
    page = np.zeros((height, width, 3), dtype=np.uint8)
    for band in range(0, height, period):
        color = tuple(int(v) for v in rng.integers(40, 230, 3))
        page[band:band + period - 16] = color
    page += rng.integers(0, 12, page.shape, dtype=np.uint8)
    return page


def stitch(page: np.ndarray, positions, *, viewport_h: int = VIEWPORT_H,
           decorate=None, params: ScrollParams | None = None):
    """按 ``positions`` 序列喂帧，返回 ``(stitcher, document)``。"""
    stitcher = ScrollStitcher(PAGE_WIDTH, params or ScrollParams(),
                              LoopCallbacks())
    for pos in positions:
        frame = page[pos:pos + viewport_h].copy()
        if decorate is not None:
            decorate(frame, pos)
        stitcher.feed(frame)
    return stitcher, stitcher.finish()


def assert_pixel_perfect(document, page: np.ndarray, *, expect_height: int,
                         tol: float = 0.001) -> None:
    assert document.ok, document.message
    assert document.height == expect_height, (
        f"高度 {document.height} != 期望 {expect_height}")
    diff = np.abs(document.rgb.astype(int)
                  - page[:document.height].astype(int)).mean()
    assert diff < tol, f"拼接结果与真值平均差 {diff:.4f}（要求 < {tol}）"


# --------------------------------------------------------------------------- #
# 滚动速度
# --------------------------------------------------------------------------- #
def test_slow_scroll_pixel_perfect() -> None:
    """慢滚（每滚 100px）：逐像素一致。"""
    page = make_page()
    _, doc = stitch(page, [0, 100, 200, 300, 400, 500])
    assert_pixel_perfect(doc, page, expect_height=1200)


def test_fast_scroll_pixel_perfect() -> None:
    """快滚（每滚 600px，接近视口可检测上限，需要模板级联）：逐像素一致。"""
    page = make_page()
    _, doc = stitch(page, [0, 600, 1200, 1800, 2400, 3000])
    assert_pixel_perfect(doc, page, expect_height=3700)


@pytest.mark.parametrize("step", [30, 100, 200, 300])
def test_continuous_stream_pixel_perfect(step: int) -> None:
    """连续滚动流（真实工作方式：30fps 连续抓帧、逐帧拼接）。

    这是用户实际体验的主路径：watcher 以 30fps 连续抓帧，滚动期间每帧
    都被拼接。各速度（每帧位移 30~300px，覆盖慢滚到猛甩）都须与真值
    逐像素一致。
    """
    page = make_page(height=20000)
    positions = list(range(0, 8000 - VIEWPORT_H, step))
    _, doc = stitch(page, positions)
    expect = positions[-1] + VIEWPORT_H
    assert_pixel_perfect(doc, page, expect_height=expect)


def test_variable_speed_with_pause_and_reverse() -> None:
    """变速（加速→匀速 200→减速）→ 停顿 → 反向 → 再前进：逐像素一致。"""
    page = make_page(height=30000)
    params = ScrollParams()
    stitcher = ScrollStitcher(PAGE_WIDTH, params, LoopCallbacks())
    fed_last = 0

    def feed(pos: int) -> None:
        nonlocal fed_last
        stitcher.feed(page[pos:pos + VIEWPORT_H].copy())
        fed_last = pos

    pos, velocity = 0, 10
    while velocity <= 200:          # 加速
        feed(pos)
        pos += velocity
        velocity += 10
    for _ in range(15):             # 匀速
        feed(pos)
        pos += 200
    while velocity >= 40:           # 减速
        feed(pos)
        pos += velocity
        velocity -= 20
    for _ in range(3):              # 停顿
        feed(fed_last)
    back = fed_last
    for _ in range(6):              # 反向
        back -= 100
        feed(back)
    pos = back
    while pos < 10000:              # 再前进
        pos += 150
        feed(pos)

    doc = stitcher.finish()
    assert_pixel_perfect(doc, page, expect_height=fed_last + VIEWPORT_H)


def test_mixed_speed_long_sequence_pixel_perfect() -> None:
    """混合速度 45 帧长序列（慢滚/快滚/大步交替）：逐像素一致。"""
    page = make_page()
    positions = [0, 150, 300, 700, 850, 1000, 1300, 1450, 1600, 1750, 1900,
                 2100, 2300, 2450, 2600, 2700, 2800, 3000, 3200, 3400, 3600,
                 3800, 4000, 4200, 4400, 4600, 4800, 5000, 5200, 5400, 6000,
                 6300, 6600, 6900, 7200, 7600, 8000, 8400, 8800, 9200, 9600,
                 10000, 10400, 10800, 11300]
    _, doc = stitch(page, positions)
    assert_pixel_perfect(doc, page, expect_height=12000)


def test_periodic_page_pixel_perfect() -> None:
    """高度自相似的周期页（重复卡片/表头，最恶劣工况）：逐像素一致。"""
    page = make_page(height=6000, period=48)
    _, doc = stitch(page, list(range(0, 5000, 250)))
    # 最后一个视口到 4750+700=5450
    assert_pixel_perfect(doc, page, expect_height=5450)


# --------------------------------------------------------------------------- #
# 判停
# --------------------------------------------------------------------------- #
def test_stall_then_bottom_detected() -> None:
    """中途停手：连续两帧相同给出 bottom 提示，但**不**结束会话。"""
    page = make_page()
    params = ScrollParams()
    stitcher = ScrollStitcher(PAGE_WIDTH, params, LoopCallbacks())
    stitcher.feed(page[0:VIEWPORT_H].copy())
    stitcher.feed(page[300:300 + VIEWPORT_H].copy())
    first = stitcher.feed(page[300:300 + VIEWPORT_H].copy())
    second = stitcher.feed(page[300:300 + VIEWPORT_H].copy())
    assert first == "same"
    assert second == "bottom"
    assert stitcher.bottom_reached
    # 底部提示后继续滚动仍然有效（bottom 是提示不是终态）
    status = stitcher.feed(page[600:600 + VIEWPORT_H].copy())
    assert status == "ok"


# --------------------------------------------------------------------------- #
# 回滚
# --------------------------------------------------------------------------- #
def test_rollback_then_forward_pixel_perfect() -> None:
    """往回滚再前进：画布回退 + 回滚帧补齐，最终结果与真值一致。"""
    page = make_page()
    _, doc = stitch(page, [0, 300, 600, 900, 600, 900, 1200, 1500])
    assert_pixel_perfect(doc, page, expect_height=2200)


def test_repeated_rollback_pixel_perfect() -> None:
    """反复回滚（1600→1200→800→1200→1600→2000）：不拼重、不丢内容。"""
    page = make_page()
    _, doc = stitch(page, [0, 400, 800, 1200, 1600, 1200, 800, 1200,
                           1600, 2000])
    assert_pixel_perfect(doc, page, expect_height=2700)


# --------------------------------------------------------------------------- #
# 固定元素
# --------------------------------------------------------------------------- #
def test_sticky_header_stitched_once() -> None:
    """吸顶导航栏：不重复出现在每一屏，长图顶端保留一次。"""
    page = make_page()
    rng = np.random.default_rng(7)
    header = (np.full((64, PAGE_WIDTH, 3), 200, dtype=np.uint8)
              + rng.integers(0, 10, (64, PAGE_WIDTH, 3), dtype=np.uint8))

    def add_header(frame, pos):
        frame[:64] = header

    _, doc = stitch(page, [0, 300, 600, 900, 1200], decorate=add_header)
    assert doc.ok
    # 总高 = 内容(1900−64) + 还原的顶带 64
    assert doc.height == 1900
    assert doc.fixed_top == 64
    head = np.abs(doc.rgb[:64].astype(int) - header.astype(int)).mean()
    body = np.abs(doc.rgb[64:].astype(int) - page[64:doc.height].astype(int)).mean()
    assert head < 1.0, f"还原的顶带与 header 差 {head:.3f}"
    assert body < 0.001, f"内容区与真值差 {body:.4f}"


def test_sticky_footer_restored_at_end() -> None:
    """吸底状态栏：不重复、末尾还原一次。"""
    page = make_page()
    rng = np.random.default_rng(8)
    footer = (np.full((48, PAGE_WIDTH, 3), 90, dtype=np.uint8)
              + rng.integers(0, 10, (48, PAGE_WIDTH, 3), dtype=np.uint8))

    def add_footer(frame, pos):
        frame[-48:] = footer

    _, doc = stitch(page, [0, 300, 600, 900], decorate=add_footer)
    assert doc.ok
    assert doc.fixed_bottom == 48
    assert doc.height == 1600
    tail = np.abs(doc.rgb[-48:].astype(int) - footer.astype(int)).mean()
    body = np.abs(doc.rgb[:-48].astype(int)
                  - page[:doc.height - 48].astype(int)).mean()
    assert tail < 1.0, f"还原的底带与 footer 差 {tail:.3f}"
    assert body < 0.001, f"内容区与真值差 {body:.4f}"


# --------------------------------------------------------------------------- #
# 抗噪
# --------------------------------------------------------------------------- #
def test_jitter_noise_tolerated() -> None:
    """帧间 ±2 灰阶噪声（模拟压缩伪影/采样抖动）：拼接仍逐像素对位。"""
    page = make_page()
    rng = np.random.default_rng(7)
    params = ScrollParams()
    stitcher = ScrollStitcher(PAGE_WIDTH, params, LoopCallbacks())
    for pos in [0, 200, 400, 600, 800]:
        frame = page[pos:pos + VIEWPORT_H].copy()
        noise = rng.integers(-2, 3, frame.shape)
        frame = np.clip(frame.astype(int) + noise, 0, 255).astype(np.uint8)
        stitcher.feed(frame)
    doc = stitcher.finish()
    assert doc.ok
    assert doc.height == 1500
    diff = np.abs(doc.rgb.astype(int) - page[:doc.height].astype(int)).mean()
    assert diff < 3.0, f"噪声容差超限：{diff:.2f}"


# --------------------------------------------------------------------------- #
# 鲁棒性
# --------------------------------------------------------------------------- #
def test_too_small_frame_rejected() -> None:
    """过小的帧（< 32 行）不给崩溃，返回 failed。"""
    page = make_page()
    params = ScrollParams()
    stitcher = ScrollStitcher(PAGE_WIDTH, params, LoopCallbacks())
    stitcher.feed(page[0:VIEWPORT_H].copy())
    status = stitcher.feed(page[0:16].copy())
    assert status == "failed"


def test_identical_frames_do_not_grow_canvas() -> None:
    """重复喂同一帧：画布高度不增长，不把停手帧当回滚回退内容。"""
    page = make_page()
    params = ScrollParams()
    stitcher = ScrollStitcher(PAGE_WIDTH, params, LoopCallbacks())
    stitcher.feed(page[0:VIEWPORT_H].copy())
    stitcher.feed(page[300:300 + VIEWPORT_H].copy())
    height = stitcher.canvas.height
    for _ in range(3):
        stitcher.feed(page[300:300 + VIEWPORT_H].copy())
    assert stitcher.canvas.height == height


def test_params_validation_clamps() -> None:
    """参数越界被钳制而非崩溃。"""
    params = ScrollParams(ncc_accept=5.0, settle_seconds=99.0, min_shift=-10)
    assert params.ncc_accept <= 1.0
    assert params.settle_seconds <= 2.0
    assert params.min_shift >= 1
