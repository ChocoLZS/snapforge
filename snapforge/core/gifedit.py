"""GIF 编辑核心：帧列表模型、重复帧消除、延时编辑、调色板导出.

借鉴 ScreenToGif 的编辑器模型 —— 它把"动图编辑"拆成三层，本模块同样：

1. **帧列表**（frames + 每帧延时，单位厘秒）：GIF 的时间轴就是
   「帧 + delay」的线性序列，一切操作（删帧/重排/变速）都是对这个序列的
   纯函数变换 —— 可单测、可撤销；
2. **智能精简**（remove duplicates）：录屏产物里有大量视觉上相同的帧
   （用户没动鼠标的时段）。ScreenToGif 的 "Reduce Frame Count" 用逐帧
   像素差阈值把连续相同帧合并成"一帧 + 更长延时"—— 观感不变、体积大降；
3. **两遍调色板导出**：GIF 只有 256 色全局调色板。直接编码会产生明显色带，
   标准做法是 ffmpeg ``palettegen``（先分析全片生成最优调色板）+
   ``paletteuse``（用它量化每一帧）。ScreenToGif 的导出质量就来自这里。
   没有 ffmpeg 时退化为 PIL 逐帧量化（质量略差但零依赖）。

延时单位：对外一律**厘秒**（1/100 秒，GIF 规范的原生单位）；与毫秒的换算
只发生在 UI 层。ffmpeg 时间基是 1/fps，载入时换算成厘秒并保证 ≥ 2（浏览器
把 <2cs 的延时钳到 10cs，是 GIF 生态的历史包袱，这里同样保底）。

安全注记：所有 subprocess 调用都是**参数列表**形式，文件路径与滤镜参数
作为独立 argv 传递，不经过任何命令行解释器；滤镜参数由本模块内部的常量
与数值格式化构成，不接受外部字符串拼接。
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .log import get_logger

log = get_logger(__name__)

__all__ = [
    "GifFrame",
    "GifDocument",
    "has_ffmpeg",
    "gifski_path",
    "set_gifski_path",
    "has_gifski",
    "load_animation",
    "encode_gif",
    "encode_gif_gifski",
    "encode_video_to_gifski",
    "remove_duplicate_frames",
    "scale_delays",
    "set_uniform_delay",
    "reorder",
    "reverse_frames",
    "thin_frames",
    "crop_frames",
    "resize_frames",
]

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

#: 浏览器/看图软件对 delay < 2cs 的 GIF 会钳到 10cs —— 我们自己保底 2cs
MIN_DELAY_CS = 2
#: 删除重复帧时两帧的平均像素差低于它（0~255）视为"视觉相同"
DUPLICATE_THRESHOLD = 2.0
#: 视频载入的抽帧上限（录屏 60fps 载入会产生上千帧，编辑器直接卡死）
DEFAULT_MAX_FPS = 30.0

#: GIF 量化抖动（录制与编辑器共用一份定义，调优过程见 recorder 模块）：
#: ``bayer:bayer_scale=5`` 的细点阵与误差扩散的文字锐度肉眼无差，但快 2.4 倍
#: 且文件小 ~40%（scale=3 的粗点阵才会糊小字）。
GIF_DITHER = "bayer:bayer_scale=5"


def has_ffmpeg() -> bool:
    """ffmpeg 是否可用（决定导出走调色板管线还是 PIL 兜底）。"""
    return shutil.which("ffmpeg") is not None


# --------------------------------------------------------------------------- #
# gifski（可选质量档：逐帧调色板 + 多线程流水线）
# --------------------------------------------------------------------------- #
#: 探测结果缓存（``""`` 表示本机没有；``None`` 表示还没探测过，测试可注入）
_GIFSKI: str | None = None


def gifski_path() -> str:
    """gifski 可执行文件路径；未安装返回空串（结果进程内缓存，测试可注入）。

    除了 ``PATH`` 还会探测 ``~/.cargo/bin/gifski``（gifski 官方推荐 cargo
    安装，cargo 的 PATH 通常只进了登录终端环境，托盘拉起的进程不一定继承）。
    """
    global _GIFSKI
    if _GIFSKI is None:
        found = shutil.which("gifski") or ""
        if not found:
            candidate = Path.home() / ".cargo" / "bin" / "gifski"
            try:
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    found = str(candidate)
            except OSError:
                pass
        _GIFSKI = found
    return _GIFSKI


def set_gifski_path(path: str | None) -> None:
    """注入/清除 gifski 探测缓存（测试用）；``None`` = 下次重新探测。"""
    global _GIFSKI
    _GIFSKI = path


def has_gifski() -> bool:
    """gifski 是否可用（决定是否提供「极致」导出档）。"""
    return bool(gifski_path())


def encode_video_to_gifski(source: Path, output: Path, *,
                           fps: float, quality: int = 100) -> Path:
    """gifski 把视频转 GIF：先抽 y4m 中转文件，再逐帧调色板编码。

    实测（8.2s / 123 帧 / 1610×898 录屏）：总计 7.4s vs ffmpeg 两遍法 12s，
    文件 4.8MB vs 20.7MB —— 逐帧调色板对「大量平色 + 少量变化」的屏幕内容
    效率碾压全局 256 色。代价是 gifski 要把全部帧解码进内存（约 5.8MB/帧），
    长素材由调用方把关（录制收尾按时长门控回退两遍法）。y4m 用 4:4:4 中转，
    色度不丢；两段都是纯参数列表命令，失败抛 :class:`RuntimeError`。
    """
    exe = gifski_path()
    if not exe:
        raise RuntimeError("gifski 未安装")
    source, output = Path(source), Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    fps_text = format(max(0.1, float(fps)), "g")
    quality_text = str(max(1, min(100, int(quality))))
    y4m = output.with_suffix(".y4m.tmp")
    try:
        extract = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-i", str(source), "-f", "yuv4mpegpipe", "-pix_fmt", "yuv444p",
             str(y4m)],
            capture_output=True, check=False)
        if extract.returncode != 0 or not y4m.exists():
            message = extract.stderr.decode(errors="replace")[:200]
            raise RuntimeError(f"y4m 抽取失败（ffmpeg 退出码 {extract.returncode}）：{message}")
        encode = subprocess.run(
            [exe, "--fps", fps_text, "--quality", quality_text,
             "-o", str(output), str(y4m)],
            capture_output=True, check=False)
        if encode.returncode != 0 or not output.exists():
            message = encode.stderr.decode(errors="replace")[:200]
            raise RuntimeError(f"gifski 编码失败（退出码 {encode.returncode}）：{message}")
    finally:
        y4m.unlink(missing_ok=True)
    log.info("GIF 导出（gifski 逐帧调色板）：%s", output)
    return output


def encode_gif_gifski(frames: list[GifFrame], output: Path, *,
                      fps: float, quality: int = 100) -> Path:
    """把帧序列经 rawvideo 管道喂给 ffmpeg 出 y4m，再交给 gifski 编码。

    ``fps``：统一帧率（gifski CLI 只接受单一 fps；帧延时不均匀的素材
    由调用方决定是否回退）。所有命令均为独立 argv 纯字面量列表。
    """
    if not frames:
        raise ValueError("没有可导出的帧")
    if not has_gifski():
        raise RuntimeError("gifski 未安装")
    import tempfile

    from PySide6.QtGui import QImage

    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    first = frames[0].image
    size_text = "%dx%d" % (int(first.width()), int(first.height()))
    fps_text = format(max(0.1, float(fps)), "g")
    with tempfile.TemporaryDirectory(prefix="snapforge-gs-") as tmp:
        y4m = Path(tmp) / "frames.y4m"
        feed = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "rawvideo", "-pix_fmt", "rgba", "-s", size_text,
             "-r", fps_text, "-i", "-",
             "-f", "yuv4mpegpipe", "-pix_fmt", "yuv444p", str(y4m)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        assert feed.stdin is not None
        try:
            for frame in frames:
                converted = frame.image.convertToFormat(QImage.Format.Format_RGBA8888)
                feed.stdin.write(bytes(converted.constBits().tobytes()))
            feed.stdin.close()
        except (OSError, ValueError) as exc:
            feed.kill()
            raise RuntimeError(f"向 ffmpeg 管道写帧失败：{exc}") from exc
        _stderr = feed.stderr.read() if feed.stderr is not None else b""
        if feed.wait() != 0 or not y4m.exists():
            message = _stderr.decode(errors="replace")[:200]
            raise RuntimeError(f"帧序列转 y4m 失败：{message}")
        return encode_video_to_gifski(y4m, output, fps=fps, quality=quality)


@dataclass
class GifFrame:
    """一帧：``QImage``（ARGB32）+ 延时（厘秒）。"""

    image: object                    # QImage
    delay_cs: int = 10               # 1/100 s

    def clone(self) -> "GifFrame":
        return GifFrame(self.image.copy(), int(self.delay_cs))


@dataclass
class GifDocument:
    """帧列表文档。UI 层负责撤销栈（快照 ``frames`` 的浅拷贝即可）。"""

    frames: list[GifFrame] = field(default_factory=list)
    source: Path | None = None
    revisions: int = 0

    @property
    def duration_cs(self) -> int:
        """总时长（厘秒）。"""
        return sum(max(MIN_DELAY_CS, f.delay_cs) for f in self.frames)

    @property
    def fps(self) -> float:
        """平均帧率（仅展示用；真实回放按每帧各自的 delay）。"""
        if not self.frames:
            return 0.0
        return 100.0 * len(self.frames) / max(1, self.duration_cs)

    @property
    def size(self) -> tuple[int, int]:
        if not self.frames:
            return (0, 0)
        image = self.frames[0].image
        return (int(image.width()), int(image.height()))

    def touch(self) -> None:
        self.revisions += 1


def _to_numpy(image: object) -> "np.ndarray | None":
    """QImage → (H, W, 3) uint8 numpy（RGB）。失败返回 None。"""
    if np is None or image is None:
        return None
    try:
        from PySide6.QtGui import QImage

        converted = image.convertToFormat(QImage.Format.Format_RGBX8888)
        height, width = converted.height(), converted.width()
        raw = converted.constBits().tobytes()
        arr = np.frombuffer(raw, dtype=np.uint8)
        return arr.reshape(height, width, 4)[:, :, :3]
    except Exception as exc:  # noqa: BLE001
        log.debug("QImage→numpy 失败：%s", exc)
        return None


def frame_difference(a: object, b: object) -> float:
    """两帧的平均像素差（0~255 灰阶口径）。任一帧不可用时返回 ``inf``。"""
    na, nb = _to_numpy(a), _to_numpy(b)
    if na is None or nb is None or na.shape != nb.shape:
        return float("inf")
    if na.size == 0:
        return 0.0
    return float(np.abs(na.astype(np.int16) - nb.astype(np.int16)).mean())


# --------------------------------------------------------------------------- #
# 载入
# --------------------------------------------------------------------------- #
def load_animation(path: Path, *, max_fps: float = DEFAULT_MAX_FPS) -> GifDocument:
    """从 GIF / 视频（mp4/mkv/webm/...）载入帧序列。

    * **GIF**：PIL 逐帧解码（尊重每帧自己的 disposal/延时）；
    * **视频**：ffmpeg 抽帧（``max_fps`` 限流，默认 30）。
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(str(path))
    if path.suffix.lower() == ".gif":
        frames = _load_gif_pil(path)
    elif has_ffmpeg():
        frames = _load_video_ffmpeg(path, max_fps=max_fps)
    else:
        raise RuntimeError("载入视频需要 ffmpeg（未安装）")
    return GifDocument(frames=frames, source=path)


def _load_gif_pil(path: Path) -> list[GifFrame]:
    from PIL import Image
    from PySide6.QtGui import QImage

    frames: list[GifFrame] = []
    with Image.open(path) as animated:
        animated.seek(0)
        while True:
            delay_cs = int(animated.info.get("duration", 100) / 10)
            converted = animated.convert("RGBA")
            data = converted.tobytes("raw", "BGRA")
            image = QImage(data, converted.width, converted.height,
                           QImage.Format.Format_ARGB32)
            # QImage 不持有 data：必须 copy（下一次 seek 会重用缓冲）
            frames.append(GifFrame(image.copy(), max(MIN_DELAY_CS, delay_cs)))
            try:
                animated.seek(animated.tell() + 1)
            except EOFError:
                break
    return frames


def _load_video_ffmpeg(path: Path, *, max_fps: float) -> list[GifFrame]:
    """ffmpeg 抽帧：rawvideo 管道一次进程拿全所有帧。"""
    from PySide6.QtGui import QImage

    fps = min(float(max_fps), 60.0)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    width = height = 0
    if probe.returncode == 0 and probe.stdout.strip():
        parts = probe.stdout.strip().split(",")[0].split("x")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            width, height = int(parts[0]), int(parts[1])
    if width <= 0 or height <= 0:
        raise RuntimeError(f"无法探测视频尺寸：{probe.stderr.strip()[:120]}")

    vf_arg = "fps=" + format(fps, ".4f")
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vf", vf_arg,
         "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
        capture_output=True)
    frame_bytes = width * height * 4
    if raw.returncode != 0 or len(raw.stdout) < frame_bytes:
        raise RuntimeError("ffmpeg 抽帧失败："
                           + raw.stderr.decode(errors="replace")[:160])
    delay_cs = max(MIN_DELAY_CS, int(round(100.0 / fps)))
    frames: list[GifFrame] = []
    for offset in range(0, len(raw.stdout) - frame_bytes + 1, frame_bytes):
        chunk = raw.stdout[offset: offset + frame_bytes]
        image = QImage(chunk, width, height, width * 4, QImage.Format.Format_ARGB32)
        frames.append(GifFrame(image.copy(), delay_cs))
    return frames


# --------------------------------------------------------------------------- #
# 帧序列变换（纯函数，全部可直接单测）
# --------------------------------------------------------------------------- #
def remove_duplicate_frames(frames: list[GifFrame],
                            *, threshold: float = DUPLICATE_THRESHOLD) -> list[GifFrame]:
    """合并连续的视觉相同帧：``k`` 帧相同 → 1 帧，延时取和（总时长不变）。"""
    result: list[GifFrame] = []
    for frame in frames:
        if (result and frame_difference(result[-1].image, frame.image) <= threshold):
            result[-1].delay_cs += frame.delay_cs
            continue
        result.append(frame.clone())
    return result


def scale_delays(frames: list[GifFrame], factor: float) -> list[GifFrame]:
    """整体变速：``factor > 1`` 放慢（延时变长）。保底 ``MIN_DELAY_CS``。"""
    if factor <= 0:
        raise ValueError(f"变速系数必须为正，得到 {factor!r}")
    return [GifFrame(f.image, max(MIN_DELAY_CS, int(round(f.delay_cs * factor))))
            for f in frames]


def set_uniform_delay(frames: list[GifFrame], delay_cs: int) -> list[GifFrame]:
    return [GifFrame(f.image, max(MIN_DELAY_CS, int(delay_cs))) for f in frames]


def reorder(frames: list[GifFrame], source: int, target: int) -> list[GifFrame]:
    """把第 ``source`` 帧移动到 ``target`` 位置（其余相对次序不变）。"""
    count = len(frames)
    if not (0 <= source < count) or not (0 <= target < count):
        raise IndexError(f"reorder 越界：{source} → {target}，共 {count} 帧")
    result = list(frames)
    frame = result.pop(source)
    result.insert(target, frame)
    return result


def reverse_frames(frames: list[GifFrame]) -> list[GifFrame]:
    return [f.clone() for f in reversed(frames)]


def thin_frames(frames: list[GifFrame], keep_every: int) -> list[GifFrame]:
    """每隔 ``keep_every`` 帧保留一帧（丢帧提速）。延时补偿保证总时长不变。"""
    if keep_every <= 0:
        raise ValueError(f"keep_every 必须 ≥ 1，得到 {keep_every!r}")
    if keep_every == 1:
        return [f.clone() for f in frames]
    picked = frames[::keep_every]
    delays = [sum(f.delay_cs for f in frames[i:i + keep_every])
              for i in range(0, len(frames), keep_every)]
    return [GifFrame(f.image, max(MIN_DELAY_CS, d))
            for f, d in zip(picked, delays)]


def crop_frames(frames: list[GifFrame], x: int, y: int, w: int, h: int) -> list[GifFrame]:
    """裁剪所有帧到同一矩形（ScreenToGif 的 Crop）。"""
    if w <= 0 or h <= 0:
        raise ValueError(f"裁剪尺寸必须为正，得到 {w}x{h}")
    from PySide6.QtCore import QRect

    result: list[GifFrame] = []
    for frame in frames:
        image = frame.image.copy(QRect(int(x), int(y), int(w), int(h)))
        if image.isNull():
            raise ValueError(f"裁剪矩形 ({x},{y},{w},{h}) 超出帧尺寸 "
                             f"{frame.image.width()}x{frame.image.height()}")
        result.append(GifFrame(image, frame.delay_cs))
    return result


def resize_frames(frames: list[GifFrame], width: int,
                  height: int | None = None) -> list[GifFrame]:
    """等比（默认）缩放所有帧。"""
    from PySide6.QtCore import QSize
    from PySide6.QtGui import Qt

    if width <= 0:
        raise ValueError(f"宽度必须为正，得到 {width!r}")
    result: list[GifFrame] = []
    for frame in frames:
        image = frame.image
        if height is None:
            ratio = width / max(1, image.width())
            target = QSize(width, max(1, int(round(image.height() * ratio))))
        else:
            target = QSize(width, height)
        scaled = image.scaled(target, Qt.AspectRatioMode.IgnoreAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
        result.append(GifFrame(scaled, frame.delay_cs))
    return result


# --------------------------------------------------------------------------- #
# 导出
# --------------------------------------------------------------------------- #
def encode_gif(frames: list[GifFrame], output: Path, *,
               loop: int = 0, quality: str = "good") -> Path:
    """导出 GIF。按 ``quality`` 路由：

    * ``"gifski"`` —— gifski 逐帧调色板（质量/体积最优，需本机装有 gifski；
      未安装时回退 ffmpeg 调色板管线）；
    * ``"best"`` —— 256 色 diff 统计调色板；
    * ``"good"`` —— 128 色全幅统计；
    * ``"fast"`` 或无 ffmpeg —— PIL 逐帧量化兜底。

    ``loop``：0 = 无限循环（GIF 语义），n = 循环 n 次后停。
    """
    output = Path(output)
    if not frames:
        raise ValueError("没有可导出的帧")
    if quality == "gifski" and has_gifski():
        average_delay = sum(max(MIN_DELAY_CS, f.delay_cs) for f in frames) / len(frames)
        fps = 100.0 / max(MIN_DELAY_CS, average_delay)
        try:
            return encode_gif_gifski(frames, output, fps=fps)
        except (RuntimeError, OSError) as exc:
            log.warning("gifski 导出失败，回退 ffmpeg 调色板管线：%s", exc)
    if quality == "fast" or not has_ffmpeg():
        return _encode_gif_pil(frames, output, loop=loop)
    return _encode_gif_ffmpeg(frames, output, loop=loop, quality=quality)


def _frames_to_pngs(frames: list[GifFrame], directory: Path) -> tuple[str, float]:
    """把帧序列写成 PNG + concat 清单，返回 ``(清单文本, 总时长秒)``。

    concat demuxer 用每帧 ``duration`` 忠实还原不均匀的帧间距
    （变速后的常态），比「PNG 序列 + 固定 fps」更准确。
    """
    from PIL import Image
    from PySide6.QtGui import QImage

    directory.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    printed: list[float] = []
    for index, frame in enumerate(frames):
        converted = frame.image.convertToFormat(QImage.Format.Format_RGBA8888)
        data = bytes(converted.constBits().tobytes())
        name = "f_%05d.png" % index
        path = directory / name
        # compress_level=1：临时 PNG 只会被 gifski/ffmpeg 立刻读走，不归档，
        # 压缩级别拉满纯浪费（实测几十帧能省一半落盘时间）
        Image.frombytes("RGBA", (converted.width(), converted.height()),
                        data).save(path, compress_level=1)
        seconds = max(MIN_DELAY_CS, frame.delay_cs) / 100.0
        printed.append(round(seconds, 3))
        lines.append("file '%s'" % name)
        lines.append("duration %.3f" % seconds)
    # concat demuxer 无法给最后一个条目设时长 —— 官方做法是重复一次；
    # 这条重复项会被下面的 ``-t 总时长`` 精确裁掉，不会变成多余的尾帧。
    lines.append("file 'f_%05d.png'" % (len(frames) - 1))
    return "\n".join(lines), round(sum(printed) + 0.001, 3)


def _encode_gif_ffmpeg(frames: list[GifFrame], output: Path, *,
                       loop: int, quality: str) -> Path:
    """两遍调色板导出：``palettegen``（统计全片）→ ``paletteuse``（逐帧量化）。"""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="snapforge-gif-") as tmp:
        tmp_dir = Path(tmp)
        manifest, total_seconds = _frames_to_pngs(frames, tmp_dir)
        concat_list = tmp_dir / "list.txt"
        concat_list.write_text(manifest, encoding="utf-8")

        palette = tmp_dir / "palette.png"
        colors = 256 if quality == "best" else 128
        stats = "diff" if quality == "best" else "full"
        vf_arg = "palettegen=max_colors=%d:stats_mode=%s" % (colors, stats)
        gen = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "concat", "-safe", "0",
             "-i", str(concat_list), "-vf", vf_arg, "-y", str(palette)],
            cwd=tmp_dir, capture_output=True)
        if gen.returncode != 0 or not palette.exists():
            log.warning("palettegen 失败：%s",
                        gen.stderr.decode(errors="replace")[:160])
            return _encode_gif_pil(frames, output, loop=loop)
        use_arg = "paletteuse=dither=%s:diff_mode=rectangle" % GIF_DITHER
        duration_arg = "-t " + format(total_seconds, ".3f")
        use = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "concat", "-safe", "0",
             "-i", str(concat_list), "-i", str(palette),
             "-lavfi", use_arg, duration_arg, "-loop", str(int(loop)),
             "-y", str(output)],
            cwd=tmp_dir, capture_output=True)
        if use.returncode != 0 or not output.exists():
            log.warning("paletteuse 失败：%s",
                        use.stderr.decode(errors="replace")[:160])
            return _encode_gif_pil(frames, output, loop=loop)
    log.info("GIF 导出（ffmpeg 调色板）：%s（%d 帧）", output, len(frames))
    return output


def _encode_gif_pil(frames: list[GifFrame], output: Path, *, loop: int) -> Path:
    """PIL 兜底导出（无 ffmpeg 时）：逐帧转 RGBA → P 模式自适应量化。"""
    from PIL import Image
    from PySide6.QtGui import QImage

    pil_frames: list[Image.Image] = []
    durations: list[int] = []
    for frame in frames:
        converted = frame.image.convertToFormat(QImage.Format.Format_RGBA8888)
        data = bytes(converted.constBits().tobytes())
        pil_frames.append(Image.frombytes(
            "RGBA", (converted.width(), converted.height()), data))
        durations.append(max(MIN_DELAY_CS, frame.delay_cs) * 10)  # PIL 用毫秒
    first, rest = pil_frames[0], pil_frames[1:]
    first.save(output, format="GIF", save_all=True, append_images=rest,
               duration=durations, loop=loop, disposal=2, optimize=True)
    log.info("GIF 导出（PIL 兜底）：%s（%d 帧）", output, len(frames))
    return output
