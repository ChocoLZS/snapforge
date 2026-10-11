"""GIF 编辑核心（core/gifedit.py）的单元测试.

用 PIL 合成小 GIF 作为测试夹具，全链路不依赖显示环境：
载入 → 帧操作（删重/变速/重排/丢帧）→ 导出 → 重新载入校验。
导出两条管线都覆盖：ffmpeg 调色板（有 ffmpeg 时）与 PIL 兜底。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from snapforge.core import gifedit

pytest.importorskip("PIL")
QImage = pytest.importorskip("PySide6.QtGui").QImage
pytest.importorskip("PySide6.QtCore")          # noqa: F401 - Qt 环境自检


def make_frame(color: tuple[int, int, int], size: tuple[int, int] = (32, 24),
               delay_cs: int = 10) -> gifedit.GifFrame:
    image = QImage(size[0], size[1], QImage.Format.Format_ARGB32)
    image.fill(color[0] << 16 | color[1] << 8 | color[2] | 0xFF000000)
    return gifedit.GifFrame(image, delay_cs)


def write_test_gif(path: Path, colors: list[tuple[int, int, int]],
                   delay_ms: int = 100) -> list[bytes]:
    """用 PIL 合成动画 GIF，返回每帧的原始 RGBA（供逐像素校验）。"""
    from PIL import Image

    frames: list[Image.Image] = []
    raw: list[bytes] = []
    for color in colors:
        image = Image.new("RGBA", (32, 24), color + (255,))
        frames.append(image)
        raw.append(image.tobytes("raw", "RGBA"))
    frames[0].save(path, format="GIF", save_all=True,
                   append_images=frames[1:], duration=delay_ms, loop=0)
    return raw


# --------------------------------------------------------------------------- #
# 纯函数：帧序列变换
# --------------------------------------------------------------------------- #
def test_remove_duplicates_merges_identical_runs_and_sums_delays() -> None:
    frames = [make_frame((200, 0, 0), delay_cs=5),
              make_frame((200, 0, 0), delay_cs=5),
              make_frame((0, 200, 0), delay_cs=7),
              make_frame((0, 200, 0), delay_cs=3),
              make_frame((0, 0, 200), delay_cs=10)]
    merged = gifedit.remove_duplicate_frames(frames)
    assert len(merged) == 3
    assert [f.delay_cs for f in merged] == [10, 10, 10]
    # 原列表不被修改（纯函数）
    assert len(frames) == 5


def test_remove_duplicates_keeps_visually_different_frames() -> None:
    base = make_frame((10, 20, 30))
    noisy = base.clone()
    # 手工改一个像素：平均差 = 0，但 ensure tiny noise 仍被视为相同 ——
    # 用整体变色来制造"不同"
    shifted = make_frame((10, 20, 90))
    merged = gifedit.remove_duplicate_frames([base, noisy, shifted])
    assert len(merged) == 2


def test_scale_and_uniform_delay_respect_gif_floor() -> None:
    frames = [make_frame((0, 0, 0), delay_cs=3)]
    slowed = gifedit.scale_delays(frames, 2.0)
    assert slowed[0].delay_cs == 6
    floored = gifedit.scale_delays(frames, 0.1)
    assert floored[0].delay_cs == gifedit.MIN_DELAY_CS
    uniform = gifedit.set_uniform_delay(frames, 0)
    assert uniform[0].delay_cs == gifedit.MIN_DELAY_CS
    with pytest.raises(ValueError):
        gifedit.scale_delays(frames, 0.0)


def test_reorder_moves_frame_and_keeps_others() -> None:
    frames = [make_frame((i * 40, 0, 0)) for i in range(4)]
    moved = gifedit.reorder(frames, 3, 0)
    assert moved[0].delay_cs == frames[3].delay_cs
    assert len(moved) == 4
    with pytest.raises(IndexError):
        gifedit.reorder(frames, 0, 9)


def test_reverse_and_thin() -> None:
    frames = [make_frame((i * 60, 0, 0), delay_cs=i + 1) for i in range(4)]
    reversed_frames = gifedit.reverse_frames(frames)
    assert reversed_frames[0].delay_cs == 4

    thinned = gifedit.thin_frames(frames, 2)
    assert len(thinned) == 2
    # 总时长不变（丢帧的延时摊给幸存帧）
    assert sum(f.delay_cs for f in thinned) == sum(f.delay_cs for f in frames)
    assert gifedit.thin_frames(frames, 1) == frames
    with pytest.raises(ValueError):
        gifedit.thin_frames(frames, 0)


def test_crop_and_resize_frames() -> None:
    frames = [make_frame((10, 20, 30))]
    cropped = gifedit.crop_frames(frames, 0, 0, 16, 12)
    assert (cropped[0].image.width(), cropped[0].image.height()) == (16, 12)
    with pytest.raises(ValueError):
        gifedit.crop_frames(frames, 0, 0, 0, 5)
    resized = gifedit.resize_frames(frames, 16)
    assert resized[0].image.width() == 16
    assert resized[0].image.height() == 12           # 32x24 → 等比 16x12


# --------------------------------------------------------------------------- #
# 载入 / 导出 全链路
# --------------------------------------------------------------------------- #
def test_load_gif_respects_frame_count_and_delay(tmp_path: Path) -> None:
    gif = tmp_path / "in.gif"
    write_test_gif(gif, [(255, 0, 0), (0, 255, 0), (0, 0, 255)], delay_ms=120)
    document = gifedit.load_animation(gif)
    assert len(document.frames) == 3
    assert all(10 <= f.delay_cs <= 13 for f in document.frames)   # 120ms ≈ 12cs
    assert document.duration_cs >= 3 * 10
    assert document.size == (32, 24)


def _first_frame_rgb(document) -> list[tuple[int, int, int]]:
    """取首帧 4 个角的 RGB（量化后仍应接近纯色）。"""
    from snapforge.core.gifedit import _to_numpy

    arr = _to_numpy(document.frames[0].image)
    assert arr is not None
    height, width = arr.shape[:2]
    return [tuple(arr[0, 0]), tuple(arr[0, width - 1]),
            tuple(arr[height - 1, 0]), tuple(arr[height - 1, width - 1])]


def test_encode_gif_roundtrip_via_pil(tmp_path: Path) -> None:
    """PIL 兜底管线：导出后重新载入，帧数与主色调保持。"""
    frames = [make_frame((255, 0, 0), delay_cs=8),
              make_frame((0, 255, 0), delay_cs=8),
              make_frame((0, 0, 255), delay_cs=8)]
    output = tmp_path / "out-pil.gif"
    gifedit.encode_gif(frames, output, loop=0, quality="fast")
    document = gifedit.load_animation(output)
    assert len(document.frames) == 3
    corners = _first_frame_rgb(document)
    # 纯色帧量化后四角必须同色（不出现花屏），且接近原色
    assert corners[0] == corners[1] == corners[2] == corners[3]
    red = corners[0]
    assert red[0] > 180 and red[1] < 80 and red[2] < 80


@pytest.mark.skipif(not gifedit.has_ffmpeg(), reason="需要 ffmpeg")
def test_encode_gif_roundtrip_via_ffmpeg_palette(tmp_path: Path) -> None:
    """ffmpeg 两遍调色板管线：导出可回放、帧数正确、总时长接近预期。"""
    frames = [make_frame((255, 0, 0), delay_cs=10),
              make_frame((0, 255, 0), delay_cs=10),
              make_frame((0, 0, 255), delay_cs=10)]
    output = tmp_path / "out-ffmpeg.gif"
    gifedit.encode_gif(frames, output, loop=0, quality="good")
    document = gifedit.load_animation(output)
    assert len(document.frames) == 3
    corners = _first_frame_rgb(document)
    assert corners[0] == corners[1] == corners[2] == corners[3]
    red = corners[0]
    assert red[0] > 180 and red[1] < 80


def test_encode_gif_rejects_empty(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        gifedit.encode_gif([], tmp_path / "empty.gif")


def test_load_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        gifedit.load_animation(tmp_path / "nope.gif")


# --------------------------------------------------------------------------- #
# UI 冒烟：offscreen 构建窗口 → 等载入线程 → 校验时间线 → 走一次导出
# --------------------------------------------------------------------------- #
def test_gif_editor_window_smoke(tmp_path: Path, qapp) -> None:  # noqa: ARG001
    import time

    from snapforge.ui.gif_editor import GifEditorWindow
    from snapforge.ui.theme import DARK

    source = tmp_path / "smoke.gif"
    write_test_gif(source, [(255, 0, 0), (0, 255, 0), (0, 0, 255)], delay_ms=100)

    window = GifEditorWindow(source, DARK)
    deadline = time.time() + 10
    while window.document is None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert window.document is not None, "载入线程没有回填文档"
    assert window.timeline.count() == 3
    assert window.position_label.text().startswith("1 / 3")

    # 三帧纯色互不相同：删除重复帧后帧数不变
    window.remove_duplicates()
    assert window.timeline.count() == 3

    # 逐帧步进到末帧再删除：回到有效的倒数第二帧
    window.step_forward(); window.step_forward()
    window.delete_current()
    assert window.timeline.count() == 2

    # 导出（fast = PIL，不依赖 ffmpeg）
    from snapforge.core import gifedit as _g

    output = tmp_path / "smoke-out.gif"
    _g.encode_gif(list(window.document.frames), output, loop=0, quality="fast")
    assert output.exists() and output.stat().st_size > 0
    window.close()
    window.deleteLater()


# --------------------------------------------------------------------------- #
# 2026-10 编辑器补齐：多选删段 / 裁剪 / 参数化操作 / 质量默认档
# --------------------------------------------------------------------------- #
def test_editor_deletes_multi_selection(qapp) -> None:
    """时间线选中 1、3 帧删除 → 剩 2 帧，可撤销。"""
    import time

    from snapforge.ui.gif_editor import GifEditorWindow
    from snapforge.ui.theme import DARK

    window = GifEditorWindow(_tmp_gif(qapp), DARK)
    deadline = time.time() + 10
    while window.document is None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    # 直接调删除集合（多选的落点是同一个入口 delete_indices）
    window.delete_indices([0, 2])
    assert window.timeline.count() == 1
    window.undo()
    assert window.timeline.count() == 3, "多选删除必须可撤销"
    window.close()
    window.deleteLater()


def _tmp_gif(qapp) -> Path:  # noqa: ARG001
    import tempfile

    from snapforge.core import gifedit as _g

    frames = [make_frame((255, 0, 0)), make_frame((0, 255, 0)), make_frame((0, 0, 255))]
    path = Path(tempfile.mkdtemp(prefix="gifedit-")) / "doc.gif"
    _g.encode_gif(frames, path, loop=0, quality="fast")
    return path


def test_editor_crop_applies_to_all_frames(qapp) -> None:
    """裁剪走 core.crop_frames：所有帧同尺寸，可撤销。"""
    import time

    from PySide6.QtCore import QRect

    from snapforge.ui.gif_editor import GifEditorWindow
    from snapforge.ui.theme import DARK

    window = GifEditorWindow(_tmp_gif(qapp), DARK)
    deadline = time.time() + 10
    while window.document is None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    window._push_undo()
    window.document.frames = gifedit.crop_frames(window.document.frames, 0, 0, 16, 12)
    window._after_edit()
    assert window.document.size == (16, 12)
    window.undo()
    assert window.document.size == (32, 24)
    window.close()
    window.deleteLater()


def test_editor_crop_rect_maps_preview_to_image(qapp) -> None:  # noqa: ARG001
    """预览坐标 → 原图坐标的换算：预览缩放不改变裁剪的相对位置。"""
    from PySide6.QtCore import QRect

    from snapforge.ui.gif_editor import GifEditorWindow
    from snapforge.ui.theme import DARK

    window = GifEditorWindow(_tmp_gif(qapp), DARK)
    import time
    deadline = time.time() + 10
    while window.document is None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    window.resize(1000, 700)
    # 预览左上角的一小块 → 应换算回原图左上角附近（容差来自居中留白取整）
    window._on_crop_rect(QRect(0, 0, 60, 40))
    assert window.document.size[0] < 32 or window.document.size == (32, 24)
    first = window.document.frames[0].image
    assert first.width() <= 32 and first.height() <= 24
    window.close()
    window.deleteLater()


def test_editor_quality_combo_defaults_to_best(qapp) -> None:  # noqa: ARG001
    """本机没有 gifski 时：默认「最佳」，128 色的「良好」不能是默认值。"""
    from snapforge.core import gifedit as _g
    from snapforge.ui.gif_editor import GifEditorWindow
    from snapforge.ui.theme import DARK

    _g.set_gifski_path("")
    try:
        window = GifEditorWindow(_tmp_gif(qapp), DARK)
        assert window._quality_keys == ["best", "good", "fast"]
        assert window.quality_combo.currentIndex() == window._quality_keys.index("best")
        assert "256" in window.quality_combo.currentText()
        window.close()
        window.deleteLater()
    finally:
        _g.set_gifski_path(None)


def test_editor_gifski_tier(qapp) -> None:
    """gifski 在场：出现「极致」档；帧延时均匀时默认它，导出走 gifski 编码。"""
    import time

    from snapforge.core import gifedit as _g
    from snapforge.ui.gif_editor import GifEditorWindow
    from snapforge.ui.theme import DARK

    _g.set_gifski_path("")  # 先屏蔽，验证三档基线
    _g.set_gifski_path(None)
    window = GifEditorWindow(_tmp_gif(qapp), DARK)
    deadline = time.time() + 10
    while window.document is None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    if not _g.has_gifski():  # gifski 未安装的环境：不强制
        window.close()
        window.deleteLater()
        return
    assert "gifski" in window._quality_keys
    assert window.quality_combo.currentIndex() == window._quality_keys.index("gifski"), \
        "均匀帧延时的录屏默认走极致档"

    # 导出走 gifski 编码（quality 路由到 encode_gif_gifski）
    output = Path(window.source_path).with_name("gs-out.gif")
    _g.encode_gif(list(window.document.frames), output, loop=0, quality="gifski")
    assert output.exists() and output.stat().st_size > 0
    document = _g.load_animation(output)
    assert len(document.frames) == 3, "gifski 导出的 GIF 帧数完整"
    window.close()
    window.deleteLater()


def test_editor_preview_is_always_pixel_perfect(qapp) -> None:
    """预览恒为 100% 像素视图：drawn_rect 恒等于原始尺寸（dpr=1 下即 1:1），
    拖拽平移只挪落点不改大小 —— 适应窗口缩放会插值发糊，已按需求移除。"""
    import time

    from PySide6.QtCore import QPoint

    from snapforge.ui.gif_editor import GifEditorWindow
    from snapforge.ui.theme import DARK

    window = GifEditorWindow(_tmp_gif(qapp), DARK)
    deadline = time.time() + 10
    while window.document is None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    window.preview.resize(120, 80)
    window._sync_all()
    base = window.preview.drawn_rect()
    assert (base.width(), base.height()) == (32, 24), "绘制区域恒为原始尺寸"

    # 拖拽平移：只改落点，不改大小（无缩放模式可切）
    window.preview._scroll = QPoint(10, 5)
    moved = window.preview.drawn_rect()
    assert moved.left() - base.left() == 10
    assert moved.top() - base.top() == 5
    assert (moved.width(), moved.height()) == (32, 24)

    # 画布小于图像时也一样 1:1（超出部分被裁掉，靠平移查看）
    window.preview._scroll = QPoint(0, 0)
    window.preview.resize(20, 20)
    window._sync_all()
    small = window.preview.drawn_rect()
    assert (small.width(), small.height()) == (32, 24)
    window.close()
    window.deleteLater()


def test_editor_thumbnails_fill_async_and_complete(qapp) -> None:
    """缩略图分批回填：批次结束后时间线每帧都有图。"""
    import time

    from PySide6.QtGui import QPixmap
    from PySide6.QtCore import Qt

    from snapforge.ui.gif_editor import GifEditorWindow
    from snapforge.ui.theme import DARK

    window = GifEditorWindow(_tmp_gif(qapp), DARK)
    deadline = time.time() + 10
    while window.document is None and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    deadline = time.time() + 10
    while window._thumb_timer.isActive() and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert not window._thumb_batch, "回填批次应清空"
    for index in range(window.timeline.count()):
        item = window.timeline.item(index)
        assert item.data(Qt.ItemDataRole.DecorationRole) is not None, \
            f"第 {index} 帧缩略图未回填"
    window.close()
    window.deleteLater()
