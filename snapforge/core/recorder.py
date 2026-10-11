"""录屏引擎：把 ffmpeg ``x11grab`` 包装成一个可暂停、可停止的录制会话.

设计要点：
* **命令行构造是纯函数**（:func:`ScreenRecorder.build_command`），只依赖
  :class:`RecordingOptions` 与进程内缓存的编码器能力，因此可以脱离 GUI 单测；
* **零新依赖**：只调用系统 ``ffmpeg`` / ``pactl``，缺失时给出中文降级提示而不是崩溃；
* **不阻塞 GUI**：``start()`` 只做一次 ≤120ms 的启动健康检查，``stop()`` 先写 ``q``
  给 ffmpeg 的 stdin，最多同步等 200ms，剩下的交给 ``QTimer`` 短轮询；
* **暂停 = 暂停管道**：X11 下用 ``SIGSTOP``/``SIGCONT``，简单可靠，但**不暂停时钟**
  （详见 :meth:`ScreenRecorder.pause` 与设计文档 ``docs/06-录屏模块设计.md``）。

坐标系约定：``rect`` 一律为**原生像素**虚拟桌面坐标 ``(x, y, w, h)``，
与 :mod:`snapforge.core.capture` 保持一致。
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable, Sequence

from PySide6.QtCore import QObject, QTimer, Signal

from . import paths
from . import platform as platform_mod
from .config import QUALITY_PRESETS, RecordConfig, Settings
from .gifedit import GIF_DITHER  # noqa: F401  (再出口：单一来源在 gifedit)
from .gifedit import gifski_path, has_gifski
from .log import get_logger

log = get_logger(__name__)

__all__ = [
    "RecorderError",
    "RecordingOptions",
    "ScreenRecorder",
    "available_encoders",
    "set_encoders",
    "ffmpeg_path",
    "format_duration",
    "friendly_error",
    "list_audio_sources",
    "parse_audio_sources",
    "resolve_pulse_device",
    "apply_quality_preset",
    "GIF_DITHER",
]

# --------------------------------------------------------------------------- #
# 常量：集中在这里，测试可以整段替换
# --------------------------------------------------------------------------- #
#: 缺省 X11 显示（DISPLAY 未设置时的兜底，与 PRD 的“X11 优先”一致）
DEFAULT_DISPLAY = ":0"

#: 启动健康检查时长（秒）—— 让“编码器不存在/显示器打不开”这类错误立刻暴露，
#: 同时保证单次阻塞不超过 200ms 的 GUI 预算。
STARTUP_PROBE_SECONDS = 0.12

#: stop() 允许同步等待 ffmpeg 退出的时间（秒），超过则交给 QTimer 后台轮询
STOP_SYNC_BUDGET = 0.20

#: 后台等待阶梯：先 terminate，再 kill
TERMINATE_AFTER = 2.5
KILL_AFTER = 5.0

#: 后台轮询间隔（毫秒）
WAIT_INTERVAL_MS = 50

#: 录制看门狗间隔（毫秒）—— 捕获 ffmpeg 意外退出（磁盘满、显示器断开）
WATCHDOG_INTERVAL_MS = 500

#: 自动编码器优先级（``encoder="auto"`` 时按序取第一个可用者）
ENCODER_LADDER: tuple[str, ...] = ("libx264", "libx265", "h264_vaapi", "h264_nvenc")

#: gifski 收尾的时长门控（秒）：gifski 会把全部解码帧驻留内存（1080p 级别约
#: 5.8MB/帧 × 15fps），30s ≈ 2.6GB；更长的录制回退到内存恒定的 ffmpeg 两遍法
GIFSKI_MAX_SECONDS = 30.0

#: ``encoder`` 配置值 → 候选 ffmpeg 编码器
ENCODER_ALIASES: dict[str, tuple[str, ...]] = {
    "auto": ENCODER_LADDER,
    "libx264": ("libx264",),
    "libx265": ("libx265",),
    "vaapi": ("h264_vaapi",),
    "nvenc": ("h264_nvenc",),
    "h264_vaapi": ("h264_vaapi",),
    "h264_nvenc": ("h264_nvenc",),
    "vp9": ("libvpx-vp9",),
    "libvpx-vp9": ("libvpx-vp9",),
}

#: 支持的容器
FORMATS: tuple[str, ...] = ("mp4", "mkv", "webm", "gif")

#: VAAPI 渲染节点（可用 ``SNAPFORGE_VAAPI_DEVICE`` 覆盖）
VAAPI_DEVICE_ENV = "SNAPFORGE_VAAPI_DEVICE"
DEFAULT_VAAPI_DEVICE = "/dev/dri/renderD128"

_BITRATE_RE = re.compile(r"^\d{2,4}[kKmM]?$")
_TICK_INTERVAL_MS = 1000


class RecorderError(RuntimeError):
    """录制前置条件不满足（缺 ffmpeg / 无音频源 / 编码器不可用 …）。"""


# --------------------------------------------------------------------------- #
# 编码器能力探测（进程内缓存，可注入）
# --------------------------------------------------------------------------- #
_ENCODERS: frozenset[str] | None = None


def available_encoders() -> frozenset[str]:
    """当前 ffmpeg 支持的**视频**编码器集合（进程内缓存）。

    探测复用 :mod:`snapforge.core.platform` 里已有的 ``ffmpeg -encoders`` 缓存，
    避免重复 fork 子进程；结果可用 :func:`set_encoders` 注入（测试与能力矩阵复用）。
    """
    global _ENCODERS
    if _ENCODERS is None:
        _ENCODERS = platform_mod._ffmpeg_encoders()  # noqa: SLF001 - 同包内复用平台探测缓存
    return _ENCODERS


def set_encoders(encoders: Iterable[str] | None) -> None:
    """注入编码器能力集合；``None`` 表示清除缓存、下次重新探测。"""
    global _ENCODERS
    _ENCODERS = None if encoders is None else frozenset(encoders)


def ffmpeg_path() -> str:
    """ffmpeg 可执行文件路径（缺失时回退裸名，便于报错信息可读）。"""
    return shutil.which("ffmpeg") or "ffmpeg"


def ffprobe_path() -> str:
    """ffprobe 可执行文件路径（仅用于自检与测试）。"""
    return shutil.which("ffprobe") or "ffprobe"


def display_name() -> str:
    """当前 X11 显示名；未设置时回退 ``:0`` 并记一条日志。"""
    value = (os.environ.get("DISPLAY") or "").strip()
    if value:
        return value
    log.warning("环境变量 DISPLAY 为空，回退到 %s（x11grab 可能无法连接显示）", DEFAULT_DISPLAY)
    return DEFAULT_DISPLAY


def vaapi_device() -> str:
    """VAAPI 渲染节点路径。"""
    return (os.environ.get(VAAPI_DEVICE_ENV) or "").strip() or DEFAULT_VAAPI_DEVICE


def vaapi_available() -> bool:
    """本机是否存在可用的 VAAPI 渲染节点。"""
    return Path(vaapi_device()).exists()


def format_duration(seconds: float) -> str:
    """秒 → ``MM:SS`` / ``H:MM:SS``（控制条计时显示用）。"""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def normalize_rect(rect: Sequence[int] | None) -> tuple[int, int, int, int] | None:
    """规范化录制矩形：宽高取偶数（H.264 要求 4:2:0 偶数尺寸），非法值报错。"""
    if rect is None:
        return None
    if len(rect) != 4:
        raise RecorderError("录制区域必须是 (x, y, 宽, 高) 四个整数")
    try:
        x, y, width, height = (int(value) for value in rect)
    except (TypeError, ValueError) as exc:
        raise RecorderError("录制区域包含非整数：" + repr(rect)) from exc
    if width <= 1 or height <= 1:
        raise RecorderError(f"录制区域太小（{width}×{height}），至少需要 2×2 像素")
    if width % 2 or height % 2:
        log.warning("录制区域 %d×%d 含奇数边长，已各减 1 像素以适配 H.264 4:2:0", width, height)
        width -= width % 2
        height -= height % 2
    return x, y, width, height


def _normalize_format(fmt: str) -> str:
    value = (fmt or "mp4").strip().lower().lstrip(".")
    if value not in FORMATS:
        raise RecorderError(f"不支持的录制格式：{fmt!r}（可选 {'/'.join(FORMATS)}）")
    return value


def _normalize_bitrate(value: str) -> str:
    raw = (value or "").strip()
    return raw if _BITRATE_RE.match(raw) else "160k"


def _normalize_fps(value: int, *, upper: int = 240) -> int:
    try:
        fps = int(value)
    except (TypeError, ValueError):
        return 30
    return max(1, min(upper, fps))


# --------------------------------------------------------------------------- #
# 音频：pactl 设备枚举与 "default" 推导
# --------------------------------------------------------------------------- #
def _pactl_env() -> dict[str, str]:
    """强制 C locale：pactl 的字段名会被本地化（中文环境下是“名称/描述”）。"""
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    return env


def _run_quiet(args: Sequence[str], *, timeout: float = 5.0) -> str:
    """执行只读命令并返回 stdout（失败返回空串，绝不抛异常）。"""
    try:
        result = subprocess.run(  # noqa: S603 - 参数为固定白名单命令
            list(args),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_pactl_env(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("执行 %s 失败：%s", args[0] if args else "?", exc)
        return ""
    return result.stdout or ""


def parse_audio_sources(short_output: str, detail_output: str = "") -> list[tuple[str, str]]:
    """解析 ``pactl list short sources`` / ``pactl list sources`` 输出（纯函数）。

    :param short_output: ``index\\tname\\tdriver\\tspec\\tstate`` 每行一条
    :param detail_output: ``pactl list sources`` 全文，用于取人类可读的 Description
    :return: ``[(设备 id, 人类可读描述)]``；monitor 源会带“系统输出监听”后缀
    """
    descriptions: dict[str, str] = {}
    current: str | None = None
    for line in detail_output.splitlines():
        stripped = line.strip()
        if stripped.startswith("Name:"):
            current = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Description:") and current:
            descriptions[current] = stripped.split(":", 1)[1].strip()
            current = None

    items: list[tuple[str, str]] = []
    for line in short_output.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        name = parts[1].strip()
        if not name:
            continue
        label = descriptions.get(name, name)
        label = f"{label}（系统输出监听）" if name.endswith(".monitor") else f"{label}（输入设备）"
        items.append((name, label))
    return items


def list_audio_sources() -> list[tuple[str, str]]:
    """枚举可录制的 PulseAudio/PipeWire 音频源。

    :return: ``[(设备 id, 人类可读描述)]``；pactl 缺失或无音频服务时返回空列表，
        首项固定为 ``("default", …)`` 便于界面提供“默认设备”选项。
    """
    if not platform_mod.has_command("pactl"):
        log.info("未找到 pactl，录屏音频源不可用（仅支持无声录制）")
        return []
    short = _run_quiet(["pactl", "list", "short", "sources"])
    if not short.strip():
        return []
    detail = _run_quiet(["pactl", "list", "sources"])
    items = parse_audio_sources(short, detail)
    return [("default", "默认设备（系统=默认输出监听 / 麦克风=默认输入）"), *items]


#: ``pactl`` 查询结果缓存（同一进程内设备列表变化极小）
_PACTL_CACHE: dict[str, str] = {}


def _pactl_get(what: str) -> str:
    """``pactl get-default-sink`` / ``get-default-source``（带缓存）。"""
    if what not in _PACTL_CACHE:
        _PACTL_CACHE[what] = _run_quiet(["pactl", what], timeout=3.0).strip()
    return _PACTL_CACHE[what]


def refresh_audio_cache() -> None:
    """清空 pactl 缓存（设备热插拔后由界面调用）。"""
    _PACTL_CACHE.clear()


def _cached_source_names() -> set[str]:
    if "sources" not in _PACTL_CACHE:
        names = {
            line.split("\t")[1].strip()
            for line in _run_quiet(["pactl", "list", "short", "sources"]).splitlines()
            if len(line.split("\t")) >= 2
        }
        _PACTL_CACHE["sources"] = "\n".join(sorted(names))
    return {name for name in _PACTL_CACHE["sources"].splitlines() if name}


def resolve_pulse_device(role: str, name: str) -> str:
    """把配置里的设备名解析成 ffmpeg 能用的 PulseAudio 源名。

    * 具体设备名原样返回（``.monitor`` 结尾即系统输出监听）；
    * ``default`` + ``role="system"`` → ``pactl get-default-sink`` + ``.monitor``；
    * ``default`` + ``role="mic"`` → ``pactl get-default-source``。

    :raise RecorderError: 无法确定设备（缺 pactl / 无默认设备 / 无 monitor 源）
    """
    raw = (name or "").strip()
    if raw and raw != "default":
        if role == "system" and not raw.endswith(".monitor"):
            sources = _cached_source_names()
            if raw not in sources and f"{raw}.monitor" in sources:
                return f"{raw}.monitor"
        return raw

    if not platform_mod.has_command("pactl"):
        raise RecorderError(
            "无法确定音频设备：未安装 pactl（pulseaudio-utils）。"
            "请在设置里填写具体设备名，或把音频设为「无声」。"
        )
    if role == "system":
        sink = _pactl_get("get-default-sink")
        if sink:
            return f"{sink}.monitor"
        monitors = [src for src in sorted(_cached_source_names()) if src.endswith(".monitor")]
        if monitors:
            return monitors[0]
        raise RecorderError(
            "未找到系统音频监听源（*.monitor）：请在设置里手动选择，或把音频设为「无声」。"
        )
    source = _pactl_get("get-default-source")
    if source:
        return source
    inputs = [src for src in sorted(_cached_source_names()) if not src.endswith(".monitor")]
    if inputs:
        return inputs[0]
    raise RecorderError("未找到麦克风输入源：请检查音频设备，或把音频设为「无声」。")


# --------------------------------------------------------------------------- #
# 错误翻译
# --------------------------------------------------------------------------- #
_ERROR_PATTERNS: tuple[tuple[str, str], ...] = (
    ("cannot open display", "无法连接 X11 显示：请确认 DISPLAY / XAUTHORITY（Wayland 会话下 x11grab 不可用）"),
    ("unable to open display", "无法连接 X11 显示：请确认 DISPLAY / XAUTHORITY"),
    ("server does not have the extension", "X 服务器缺少必要扩展，无法用 x11grab 录屏"),
    ("unknown encoder", "ffmpeg 缺少所选编码器：请把编码器改为「自动」或安装完整版 ffmpeg"),
    ("encoder not found", "ffmpeg 缺少所选编码器：请把编码器改为「自动」"),
    ("no such filter", "ffmpeg 缺少滤镜（palettegen/paletteuse）：请安装完整版 ffmpeg"),
    ("no such file or directory", "找不到设备或文件：请检查音频源 / 输出目录"),
    ("connection refused", "无法连接音频服务（PulseAudio/PipeWire）：请确认服务正在运行"),
    ("no such entity", "音频设备不存在或已被拔出：请在设置里重新选择音频源"),
    ("device or resource busy", "设备被占用：请关闭其它录制 / 播放程序后重试"),
    ("no space left on device", "磁盘空间不足，录制已中止"),
    ("permission denied", "权限不足：无法读取屏幕或写入输出目录"),
    ("invalid argument", "参数无效：请检查分辨率 / 帧率 / 编码器设置"),
    ("conversion failed", "编码失败：请降低分辨率或帧率，或更换编码器"),
    ("immediate exit requested", "录制被立即中断"),
)


def friendly_error(stderr_text: str, code: int | None = None) -> str:
    """把 ffmpeg 的 stderr 翻译成简明中文错误（纯函数，便于单测）。"""
    text = (stderr_text or "").strip()
    lowered = text.lower()
    for needle, message in _ERROR_PATTERNS:
        if needle in lowered:
            return _with_tail(message, text, code)
    if code in (None, 0):
        return _with_tail("录制进程异常结束", text, code)
    if code is not None and code < 0:
        return _with_tail(f"录制进程被信号 {-code} 终止（可能内存不足或被系统杀死）", text, code)
    return _with_tail(f"ffmpeg 退出码 {code}", text, code)


def _with_tail(message: str, text: str, code: int | None) -> str:
    if code is not None and code > 0:
        message = f"{message}（ffmpeg 退出码 {code}）"
    tail = " ".join(text.split())
    if tail:
        message = f"{message}\n{tail[-280:]}"
    return message


def _read_stderr(handle) -> str:  # type: ignore[no-untyped-def]
    """读取临时文件里的 ffmpeg stderr（最多 8KB 尾部）。"""
    if handle is None:
        return ""
    try:
        handle.flush()
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - 8192))
        return handle.read().decode("utf-8", "replace")
    except (OSError, ValueError, AttributeError):
        return ""


# --------------------------------------------------------------------------- #
# 录制选项
# --------------------------------------------------------------------------- #
@dataclass
class RecordingOptions:
    """一次录制的全部参数（与 :class:`~snapforge.core.config.RecordConfig` 一一对应）。

    ``rect`` 为原生像素虚拟桌面矩形；``None`` 表示整块虚拟桌面
    （此时不传 ``-video_size``，由 x11grab 自动取全屏尺寸）。
    """

    rect: tuple[int, int, int, int] | None = None
    output_path: Path | None = None
    fps: int = 30
    format: str = "mp4"
    crf: int = 20
    preset: str = "veryfast"
    encoder: str = "auto"
    #: 像素格式。默认 yuv420p（兼容一切播放器）；GIF 两遍法的**中间流**用
    #: yuv444p —— 4:2:0 会把文字彩色边缘的水平色度砍半，是「录 GIF 文字发糊」
    #: 的隐藏原因之一；中间流仅被 ffmpeg 自己读回，不需要考虑播放器兼容。
    pix_fmt: str = "yuv420p"
    capture_cursor: bool = True
    audio_source: str = "none"
    audio_system_device: str = "default"
    audio_mic_device: str = "default"
    audio_bitrate: str = "160k"
    extra_args: str = ""
    gif_fps: int = 12
    gif_width: int = 800
    max_duration: int = 0

    # ------------------------------------------------------------------ #
    @classmethod
    def from_config(
        cls,
        config: RecordConfig,
        *,
        rect: tuple[int, int, int, int] | None = None,
        output_path: Path | None = None,
    ) -> "RecordingOptions":
        """从用户配置构造录制选项（``countdown`` / ``region_border`` 等界面项不参与）。

        画质档位（``quality_preset``）在这里展开成具体参数：档位是入口，
        细项（crf/preset/gif_*）是真实生效的值 —— 用户手动改过细项后，
        档位下次仍会覆盖它们，这正是「一键换档」的语义。
        """
        merged = apply_quality_preset(config)
        return cls(
            rect=rect,
            output_path=output_path,
            fps=config.fps,
            format=config.format,
            crf=int(merged.get("crf", config.crf)),
            preset=str(merged.get("preset", config.preset)),
            encoder=config.encoder,
            capture_cursor=config.capture_cursor,
            audio_source=config.audio_source,
            audio_system_device=config.audio_system_device,
            audio_mic_device=config.audio_mic_device,
            audio_bitrate=config.audio_bitrate,
            extra_args=config.extra_args,
            gif_fps=int(merged.get("gif_fps", config.gif_fps)),
            gif_width=int(merged.get("gif_width", config.gif_width)),
            max_duration=config.max_duration,
        )


def apply_quality_preset(config: RecordConfig) -> dict[str, int | str]:
    """解析配置里的画质档位，返回应覆盖到录制参数的字段（纯函数）。

    档位是「一键改参数」的入口；``custom`` 档返回空 dict —— 什么都不覆盖，
    用户设置的 CRF / 编码预设 / GIF 帧率与宽度原样生效。未知档位按
    ``balanced`` 处理，绝不抛异常 —— 配置文件里可能残留旧值。
    """
    return dict(QUALITY_PRESETS.get((config.quality_preset or "balanced").strip(),
                                    QUALITY_PRESETS["balanced"]))


# --------------------------------------------------------------------------- #
# 编码器选择
# --------------------------------------------------------------------------- #
def resolve_video_codec(encoder: str, fmt: str) -> tuple[str, str, str]:
    """决定本次录制使用的视频编码器。

    :param encoder: 配置值（``auto`` / ``libx264`` / ``libx265`` / ``vaapi`` / ``nvenc``）
    :param fmt: 目标容器
    :return: ``(ffmpeg 编码器名, 实际容器, 说明)``，说明非空代表发生了降级
    :raise RecorderError: 显式指定的编码器不可用，或本机没有任何可用编码器
    """
    available = available_encoders()

    if fmt == "webm":
        for candidate in ("libvpx-vp9", "libvpx"):
            if not available or candidate in available:
                return candidate, "webm", ""
        raise RecorderError("webm 容器需要 libvpx-vp9 编码器，本机 ffmpeg 未提供")

    if fmt == "gif":
        return "gif", "gif", ""

    requested = (encoder or "auto").strip().lower()
    candidates = ENCODER_ALIASES.get(requested)
    if candidates is None:
        raise RecorderError(
            f"未知编码器选项：{encoder!r}（可选 {'/'.join(sorted(ENCODER_ALIASES))}）"
        )

    for candidate in candidates:
        usable = (not available) or (candidate in available)
        if candidate == "h264_vaapi" and not vaapi_available():
            usable = False
        if usable:
            return candidate, fmt, ""

    if requested != "auto":
        raise RecorderError(
            f"编码器 {requested} 不可用：ffmpeg 未提供 "
            f"{'/'.join(candidates)}（请改用「自动」，或安装带硬件编码的 ffmpeg）"
        )

    if "libvpx-vp9" in available:
        note = "本机 ffmpeg 无可用 H.264 编码器，已自动回退 webm/VP9（libvpx-vp9）"
        log.warning(note)
        return "libvpx-vp9", "webm", note
    raise RecorderError(
        "本机 ffmpeg 既没有 H.264 编码器也没有 libvpx-vp9，无法录制视频。"
        "请安装完整版 ffmpeg（sudo apt install ffmpeg）。"
    )


def _codec_args(codec: str, options: RecordingOptions) -> list[str]:
    """编码器专属参数。"""
    crf = max(0, min(51, int(options.crf)))
    preset = (options.preset or "veryfast").strip() or "veryfast"
    pix_fmt = (options.pix_fmt or "yuv420p").strip() or "yuv420p"
    if codec in ("libx264", "libx265"):
        return ["-c:v", codec, "-preset", preset, "-crf", str(crf),
                "-pix_fmt", pix_fmt]
    if codec == "h264_vaapi":
        return [
            "-vaapi_device", vaapi_device(),
            "-c:v", codec, "-qp", str(crf),
            "-vf", "format=nv12,hwupload",
        ]
    if codec == "h264_nvenc":
        # nvenc 的 preset 是 p1~p7，与 x264 的 veryfast/slow 不通用
        return [
            "-c:v", codec, "-preset", "p5", "-rc", "vbr",
            "-cq", str(crf), "-b:v", "0", "-pix_fmt", pix_fmt,
        ]
    if codec in ("libvpx-vp9", "libvpx"):
        return ["-c:v", codec, "-crf", str(crf), "-b:v", "0", "-row-mt", "1",
                "-pix_fmt", pix_fmt]
    return ["-c:v", codec, "-pix_fmt", pix_fmt]


def _audio_codec_args(container: str, options: RecordingOptions) -> list[str]:
    bitrate = _normalize_bitrate(options.audio_bitrate)
    if container == "webm":
        return ["-c:a", "libopus", "-b:a", bitrate]
    return ["-c:a", "aac", "-b:a", bitrate]


def _input_args(options: RecordingOptions, fmt: str, rect: tuple[int, int, int, int] | None) -> list[str]:
    """x11grab 输入参数（``-thread_queue_size`` 防止“Thread message queue blocking”丢帧）。"""
    fps = _normalize_fps(options.gif_fps if fmt == "gif" else options.fps)
    args = [
        "-thread_queue_size", "1024",
        "-f", "x11grab",
        "-framerate", str(fps),
        "-draw_mouse", "1" if options.capture_cursor else "0",
    ]
    display = display_name()
    if rect is None:
        args += ["-i", f"{display}+0,0"]
    else:
        x, y, width, height = rect
        args += ["-video_size", f"{width}x{height}", "-i", f"{display}+{x},{y}"]
    return args


def _audio_inputs(
    options: RecordingOptions, container: str
) -> tuple[list[str], list[str], list[str]]:
    """构造音频输入 / 映射 / 编码参数。

    :return: ``(输入参数, 映射与滤镜参数, 音频编码参数)``
    """
    source = (options.audio_source or "none").strip().lower()
    if source == "none":
        return [], [], []
    if source not in ("system", "mic", "both"):
        raise RecorderError(
            f"未知音频来源：{options.audio_source!r}（可选 none / system / mic / both）"
        )

    inputs: list[str] = []
    roles: list[str] = []
    if source in ("system", "both"):
        device = resolve_pulse_device("system", options.audio_system_device)
        inputs += ["-thread_queue_size", "1024", "-f", "pulse", "-i", device]
        roles.append("system")
    if source in ("mic", "both"):
        device = resolve_pulse_device("mic", options.audio_mic_device)
        inputs += ["-thread_queue_size", "1024", "-f", "pulse", "-i", device]
        roles.append("mic")

    if len(roles) == 2:
        # 系统音 + 麦克风混音成一路；duration=longest 保证不因某一路先断而丢尾音
        graph = "[1:a][2:a]amix=inputs=2:duration=longest:dropout_transition=0[aout]"
        maps = ["-filter_complex", graph, "-map", "0:v", "-map", "[aout]"]
    else:
        maps = ["-map", "0:v", "-map", "1:a"]

    return inputs, maps, _audio_codec_args(container, options)


def _extra_args(options: RecordingOptions) -> list[str]:
    raw = (options.extra_args or "").strip()
    if not raw:
        return []
    try:
        return shlex.split(raw)
    except ValueError as exc:  # 引号不配对
        raise RecorderError(f"附加 ffmpeg 参数无法解析（引号是否配对？）：{exc}") from exc


def _gif_scale_width(options: RecordingOptions, rect: tuple[int, int, int, int] | None) -> int:
    """GIF 输出宽度：只缩小不放大；``gif_width<=0`` 表示保持原始尺寸。"""
    width = int(options.gif_width or 0)
    if rect is not None and 0 < rect[2] < width:
        return rect[2]
    return max(0, width)


def _gif_prefix(options: RecordingOptions, rect: tuple[int, int, int, int] | None) -> list[str]:
    """GIF 公共滤镜前缀：``fps=…[,scale=…]``。"""
    prefix = [f"fps={_normalize_fps(options.gif_fps, upper=60)}"]
    width = _gif_scale_width(options, rect)
    if width > 0:
        prefix.append(f"scale={width}:-1:flags=lanczos")
    return prefix


def _gif_filter(options: RecordingOptions, rect: tuple[int, int, int, int] | None) -> str:
    """GIF 单进程滤镜链：``fps → scale → split → palettegen/paletteuse``。

    注意这是**单进程直录**形式：``palettegen`` 要到流结束才输出调色板，
    因此 ``paletteuse`` 会把全部帧缓存在内存里，只适合短录制
    （实测 800px 宽 / 12fps ≈ 17 MB/s；:meth:`ScreenRecorder.start` 因此改用两遍法）。
    """
    chain = _gif_prefix(options, rect)
    return (
        ",".join(chain)
        + ",split[a][b];[a]palettegen=stats_mode=diff[p];"
          f"[b][p]paletteuse=dither={GIF_DITHER}:diff_mode=rectangle"
    )


def _gif_palette_filter(options: RecordingOptions, rect: tuple[int, int, int, int] | None) -> str:
    """GIF 两遍法第一遍滤镜：``fps → scale → palettegen``（只生成调色板）。"""
    chain = _gif_prefix(options, rect)
    return ",".join(chain) + ",palettegen=stats_mode=diff"


# --------------------------------------------------------------------------- #
# 录制器
# --------------------------------------------------------------------------- #
@dataclass
class _Job:
    """一次录制的执行计划：录制命令 + 收尾命令（GIF 两遍法 / gifski 管线）。"""

    capture: list[str]
    output: Path
    intermediate: Path | None = None
    palette: Path | None = None
    y4m: Path | None = None
    stages: tuple[tuple[list[str], Path], ...] = ()
    #: 每个收尾阶段展示给界面的文案（空 = 用两遍法的默认文案）
    stage_labels: tuple[str, ...] = ()
    duration_hint: float = 0.0


class ScreenRecorder(QObject):
    """ffmpeg 录制会话（GUI 线程独占调用）。

    信号：
        * ``started(str)`` —— 输出路径
        * ``stopped(str, float)`` —— 输出路径, 录制时长（不含暂停）
        * ``failed(str)`` —— 中文错误信息
        * ``tick(float)`` —— 每秒一次，已录制秒数（不含暂停）
        * ``paused()`` / ``resumed()``
        * ``finalizing(str)`` —— GIF 收尾转换开始（附加信号，界面可显示“正在生成…”）
    """

    started = Signal(str)
    stopped = Signal(str, float)
    failed = Signal(str)
    tick = Signal(float)
    paused = Signal()
    resumed = Signal()
    finalizing = Signal(str)

    # ------------------------------------------------------------------ #
    # 静态工具
    # ------------------------------------------------------------------ #
    @staticmethod
    def available() -> bool:
        """ffmpeg 是否存在。"""
        return platform_mod.has_command("ffmpeg")

    @staticmethod
    def list_audio_sources() -> list[tuple[str, str]]:
        """枚举可录制音频源，见 :func:`list_audio_sources`。"""
        return list_audio_sources()

    @staticmethod
    def build_command(options: RecordingOptions) -> list[str]:
        """构造 ffmpeg 命令行（**纯函数**，只读编码器能力缓存，可单测）。

        返回值的**最后一项一定是输出文件路径**；当容器因编码器降级而改变时
        （mp4 → webm），后缀会随之调整，调用方应以该路径为准。

        ``format="gif"`` 时返回单进程直录形式；:meth:`start` 对 GIF 实际采用
        暂存 + 两遍法（见 :meth:`build_gif_palette_command`）。
        """
        if options.output_path is None:
            raise RecorderError("未指定输出路径（RecordingOptions.output_path）")
        fmt = _normalize_format(options.format)
        rect = normalize_rect(options.rect)
        output = Path(options.output_path)
        cmd: list[str] = [ffmpeg_path(), "-hide_banner", "-loglevel", "warning", "-y"]
        cmd += _input_args(options, fmt, rect)

        if fmt == "gif":
            if (options.audio_source or "none").lower() != "none":
                log.warning("GIF 不含音轨，已忽略音频设置")
            cmd += ["-vf", _gif_filter(options, rect), "-loop", "0"]
            cmd += _extra_args(options)
            cmd.append(str(output))
            return cmd

        codec, container, note = resolve_video_codec(options.encoder, fmt)
        if note:
            log.warning("%s（原定容器 %s）", note, fmt)
        if container != fmt:
            output = output.with_suffix(f".{container}")

        audio_inputs, audio_maps, audio_codec = _audio_inputs(options, container)
        cmd += audio_inputs
        cmd += audio_maps
        # VAAPI 的 -vf 由 _codec_args 提供，此时不能再叠加 -vf
        cmd += _codec_args(codec, options)
        cmd += audio_codec
        if container == "mp4":
            cmd += ["-movflags", "+faststart"]
        max_duration = int(options.max_duration or 0)
        if max_duration > 0:
            cmd += ["-t", str(max_duration)]
        cmd += _extra_args(options)
        cmd.append(str(output))
        return cmd

    # ------------------------------------------------------------------ #
    # GIF 两遍法（离线 / 收尾转换用）
    # ------------------------------------------------------------------ #
    @staticmethod
    def build_gif_palette_command(
        source: Path, palette_path: Path, options: RecordingOptions
    ) -> list[str]:
        """GIF 两遍法**第一遍**：生成调色板到临时 PNG 文件。"""
        return [
            ffmpeg_path(), "-hide_banner", "-loglevel", "warning", "-y",
            "-i", str(source),
            "-vf", _gif_palette_filter(options, None),
            str(palette_path),
        ]

    @staticmethod
    def build_gif_encode_command(
        source: Path, palette_path: Path, output_path: Path, options: RecordingOptions,
        *, source_matches_fps: bool = True,
    ) -> list[str]:
        """GIF 两遍法**第二遍**：用第一遍的调色板编码 GIF。

        ``source_matches_fps=True``（录制流程的默认）：中间流就是按 ``gif_fps``
        录的，再挂 ``fps`` 滤镜只会让 paletteuse 多一遍无谓的重采样 —— 实测
        8.2s 素材白耗 ~0.7s。离线转换未知视频（``convert_to_gif`` 传 False）
        仍保留 fps 滤镜兜底。
        """
        width = int(options.gif_width or 0)
        chain: list[str] = []
        if not source_matches_fps:
            chain.append(f"fps={_normalize_fps(options.gif_fps, upper=60)}")
        if width > 0:
            chain.append(f"scale={width}:-1:flags=lanczos")
        prefix = ",".join(chain) + ("[x];" if chain else "")
        graph = (f"{prefix}[0:v][1:v]"
                 f"paletteuse=dither={GIF_DITHER}:diff_mode=rectangle")
        return [
            ffmpeg_path(), "-hide_banner", "-loglevel", "warning", "-y",
            # -vsync 0（passthrough，ScreenToGif 的 ffmpeg 预设同款）：
            # x11grab 时间戳有抖动，默认 vsync 会隐式复制/丢帧，白白多出重复帧
            "-vsync", "0",
            "-i", str(source), "-i", str(palette_path),
            "-filter_complex", graph,
            "-loop", "0",
            str(output_path),
        ]

    @staticmethod
    def convert_to_gif(
        source: str | Path,
        target: str | Path | None = None,
        *,
        gif_fps: int | None = None,
        gif_width: int | None = None,
        options: RecordingOptions | None = None,
    ) -> Path:
        """把已有视频（或录制暂存文件）转成 GIF——真实两遍法，内存占用恒定。

        调色板写入 :func:`snapforge.core.paths.cache_dir` 下的临时 PNG，转换结束即删除。
        这是长录制导出动图的推荐路径（对比 :meth:`build_command` 的单进程直录形式）。

        :raise RecorderError: 源文件不存在或 ffmpeg 执行失败
        """
        src = Path(source)
        if not src.exists():
            raise RecorderError(f"找不到源文件：{src}")
        opts = options or RecordingOptions()
        if gif_fps is not None or gif_width is not None:
            opts = replace(
                opts,
                gif_fps=gif_fps if gif_fps is not None else opts.gif_fps,
                gif_width=gif_width if gif_width is not None else opts.gif_width,
            )
        dst = Path(target) if target else src.with_suffix(".gif")
        dst.parent.mkdir(parents=True, exist_ok=True)
        palette = _temp_work_path("palette", ".png")
        try:
            _run_ffmpeg_or_raise(ScreenRecorder.build_gif_palette_command(src, palette, opts))
            # 离线转换的源是任意视频，帧率不可信 → 保留 fps 滤镜兜底
            _run_ffmpeg_or_raise(ScreenRecorder.build_gif_encode_command(
                src, palette, dst, opts, source_matches_fps=False))
        finally:
            palette.unlink(missing_ok=True)
        return dst

    # ------------------------------------------------------------------ #
    # 会话
    # ------------------------------------------------------------------ #
    def __init__(
        self,
        settings: Settings,
        capabilities=None,  # type: ignore[no-untyped-def]  # Capabilities | None
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.capabilities = capabilities

        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._stage_proc: subprocess.Popen[bytes] | None = None
        self._stderr = None  # type: ignore[var-annotated]
        self._stage_stderr = None  # type: ignore[var-annotated]
        self._stage_progress = None  # type: ignore[var-annotated]
        self._stage_total_us = 0.0
        self._job: _Job | None = None
        self._options: RecordingOptions | None = None
        self._output: Path | None = None
        self._running = False
        self._stop_requested = False
        self._paused = False
        self._stage_index = 0
        self._accumulated = 0.0
        self._segment_start: float | None = None
        self._term_deadline = 0.0
        self._kill_deadline = 0.0
        self._stage_timeout = 0.0

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(_TICK_INTERVAL_MS)
        self._tick_timer.timeout.connect(self._on_tick)

        self._wait_timer = QTimer(self)
        self._wait_timer.setInterval(WAIT_INTERVAL_MS)
        self._wait_timer.timeout.connect(self._poll_wait)

        self._watchdog = QTimer(self)
        self._watchdog.setInterval(WATCHDOG_INTERVAL_MS)
        self._watchdog.timeout.connect(self._check_alive)

    # ------------------------------------------------------------------ #
    def resolve_output_path(self, options: RecordingOptions) -> Path:
        """决定输出文件路径（配置目录 + 文件名模板 + 去重）。

        :raise RecorderError: 目录不可创建
        """
        fmt = _normalize_format(options.format)
        if options.output_path:
            base = Path(options.output_path)
        else:
            directory = Path(self.settings.record_dir)
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise RecorderError(f"无法创建录制目录 {directory}：{exc}") from exc
            base = directory / self.settings.render_filename(fmt, kind="video")
        try:
            base.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RecorderError(f"无法创建输出目录 {base.parent}：{exc}") from exc
        return paths.unique_path(base)

    # ------------------------------------------------------------------ #
    def start(self, options: RecordingOptions) -> bool:
        """启动录制。返回是否成功；失败时已 emit ``failed``。"""
        with self._lock:
            if self._running:
                log.warning("已有录制在进行中，忽略本次 start()")
                return False
            if not self.available():
                self._fail("未检测到 ffmpeg，无法录屏（Ubuntu：sudo apt install ffmpeg）")
                return False
            try:
                paths.ensure_all()
                if self.capabilities is not None and self.capabilities.encoders:
                    set_encoders(self.capabilities.encoders)
                job = self._plan(options)
                cmd = job.capture
                stderr_file = tempfile.TemporaryFile()
                proc = subprocess.Popen(  # noqa: S603 - 命令由 build_command 生成
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_file,
                    env=self._child_env(),
                )
            except RecorderError as exc:
                self._fail(str(exc))
                return False
            except OSError as exc:
                self._fail(f"启动 ffmpeg 失败：{exc}")
                return False

            self._job = job
            self._options = options
            self._output = job.output
            self._proc = proc
            self._stderr = stderr_file
            self._running = True
            self._stop_requested = False
            self._paused = False
            self._stage_index = 0
            self._accumulated = 0.0
            self._segment_start = time.monotonic()

            code = self._probe_startup(proc)
            if code is not None:
                # 起来就挂：把 ffmpeg 的中文翻译结果直接抛给界面
                message = friendly_error(_read_stderr(stderr_file), code)
                self._teardown_processes()
                self._running = False
                self._proc = None
                self._segment_start = None
                self._fail(message)
                return False

        self._tick_timer.start()
        self._watchdog.start()
        log.info("开始录制：[%s] %s", job.output, shlex.join(cmd))
        self.started.emit(str(job.output))
        return True

    # ------------------------------------------------------------------ #
    def pause(self) -> None:
        """暂停录制：向 ffmpeg 发 ``SIGSTOP``。

        ⚠️ 这是“暂停管道”而不是“暂停时钟”：停止期间 x11grab 不再抓帧，
        但 X 服务器会把暴露事件排队，恢复后 ffmpeg 会把这些事件作为**重复帧**
        补进时间轴（实测：2 秒暂停 + 4.2 秒录制 → 6.2 秒、62 帧的输出）。
        因此界面计时（不含暂停）会短于文件时长，详见设计文档「已知限制」。
        """
        with self._lock:
            proc = self._proc
            if not self._running or self._paused or proc is None:
                return
            self._accumulate()
            self._paused = True
        if not _signal_process(proc, signal.SIGSTOP):
            with self._lock:
                self._paused = False
                self._segment_start = time.monotonic()
            return
        log.info("录制已暂停：%s", self._output)
        self.paused.emit()

    def resume(self) -> None:
        """继续录制：``SIGCONT``，计时从当前位置继续累加。"""
        with self._lock:
            proc = self._proc
            if not self._running or not self._paused or proc is None:
                return
            self._paused = False
            self._segment_start = time.monotonic()
        _signal_process(proc, signal.SIGCONT)
        log.info("录制已继续：%s", self._output)
        self.resumed.emit()

    # ------------------------------------------------------------------ #
    def stop(self) -> None:
        """优雅收尾：写 ``q`` 到 stdin → 超时 terminate → 再超时 kill。

        同步等待不超过 :data:`STOP_SYNC_BUDGET`，更长的等待交给 ``QTimer``，
        因此不会卡住 GUI；最终结果通过 ``stopped`` / ``failed`` 异步返回。
        """
        with self._lock:
            if not self._running or self._stop_requested:
                return
            self._stop_requested = True
            proc = self._proc
            was_paused = self._paused
            self._accumulate()
            self._segment_start = None
        self._tick_timer.stop()
        self._watchdog.stop()

        if was_paused and proc is not None:
            # SIGSTOP 状态下 ffmpeg 读不到 stdin，必须先恢复
            _signal_process(proc, signal.SIGCONT)
            with self._lock:
                self._paused = False

        if proc is not None:
            self._request_quit(proc)
            if self._wait_sync(proc):
                self._on_capture_exit(proc.poll())
                return
            log.info("ffmpeg 未在 %.0fms 内退出，转后台轮询", STOP_SYNC_BUDGET * 1000)
        self._start_waiting(proc)

    def is_recording(self) -> bool:
        """是否有录制会话在进行（含停止后的 GIF 收尾转换阶段）。"""
        with self._lock:
            return self._running

    def elapsed(self) -> float:
        """已录制秒数（**不含**暂停时间）。"""
        with self._lock:
            total = self._accumulated
            if self._running and not self._paused and self._segment_start is not None:
                total += time.monotonic() - self._segment_start
            return max(0.0, total)

    def _accumulate(self) -> None:
        """把当前时间片并入累计时长（调用方需持有 :attr:`_lock`）。"""
        if self._segment_start is not None:
            self._accumulated += max(0.0, time.monotonic() - self._segment_start)
            self._segment_start = None

    # ------------------------------------------------------------------ #
    # 内部：计划与进程
    # ------------------------------------------------------------------ #
    def _plan(self, options: RecordingOptions) -> _Job:
        """把选项编译成 :class:`_Job`（录制命令 + 收尾命令）。"""
        if self.capabilities is not None and not self.capabilities.recording and not self.available():
            raise RecorderError("当前环境不支持录屏：未检测到 ffmpeg")
        output = self.resolve_output_path(options)
        options = replace(options, output_path=output)
        fmt = _normalize_format(options.format)

        if fmt != "gif":
            cmd = self.build_command(options)
            return _Job(capture=cmd, output=Path(cmd[-1]))

        # GIF：先录一条高保真临时 MKV，停止后再走真实两遍法。
        # 原因：单进程 split 直录时 paletteuse 必须缓存全部帧，内存随时长线性增长
        # （实测 800px/12fps ≈ 17 MB/s），长录制会吃光内存。
        # 中间流画质就是 GIF 的画质上限：crf 锁 18、yuv444p 保住文字彩色边缘的
        # 色度（yuv420p 会在转 GIF 前就把色度砍半）、preset 用 medium 补压缩效率。
        # 编码器优先 NVENC（RTX 3090 实测 yuv444p 可用、比 x264-medium 快约一倍），
        # 探测失败或未缓存时回退 libx264 —— 硬件编码只加速中间流，GIF 本体
        # 始终由 palettegen/paletteuse 产出，画质路径不受影响。
        intermediate_hint = _temp_work_path("rec", ".mkv")
        encoders = available_encoders()
        hw = _nvenc_intermediate_codec() if (not encoders or "h264_nvenc" in encoders) else ""
        capture_options = replace(
            options,
            format="mkv",
            output_path=intermediate_hint,
            audio_source="none",
            encoder=hw or ("libx264" if (not encoders or "libx264" in encoders) else "auto"),
            preset="medium",
            crf=18,
            pix_fmt="yuv444p",
            extra_args="",
        )
        cmd = self.build_command(capture_options)
        intermediate = Path(cmd[-1])
        palette = _temp_work_path("palette", ".png")
        stages = (
            (self.build_gif_palette_command(intermediate, palette, options), palette),
            (self.build_gif_encode_command(intermediate, palette, output, options), output),
        )
        return _Job(
            capture=cmd,
            output=output,
            intermediate=intermediate,
            palette=palette,
            stages=stages,
        )

    @staticmethod
    def _child_env() -> dict[str, str]:
        """子进程环境：确保 DISPLAY 存在（从 systemd/桌面启动器拉起时可能缺失）。"""
        env = dict(os.environ)
        if not (env.get("DISPLAY") or "").strip():
            env["DISPLAY"] = DEFAULT_DISPLAY
        return env

    @staticmethod
    def _probe_startup(proc: subprocess.Popen[bytes]) -> int | None:
        """启动健康检查：短暂等待，返回退出码；``None`` 表示仍在运行。"""
        if STARTUP_PROBE_SECONDS <= 0:
            code = proc.poll()
            return code if isinstance(code, int) else None
        deadline = time.monotonic() + STARTUP_PROBE_SECONDS
        while time.monotonic() < deadline:
            code = proc.poll()
            if code is not None:
                return code if isinstance(code, int) else None
            time.sleep(0.01)
        return None

    @staticmethod
    def _request_quit(proc: subprocess.Popen[bytes]) -> None:
        """优先写 ``q`` 让 ffmpeg 写完容器尾部（moov atom）。"""
        try:
            if proc.poll() is not None:  # 已自行退出（例如 -t 到点），无需再写
                return
        except (OSError, ValueError):
            pass
        stdin = getattr(proc, "stdin", None)
        if stdin is not None:
            try:
                stdin.write(b"q\n")
                stdin.flush()
                return
            except (OSError, ValueError) as exc:
                log.debug("写入 ffmpeg stdin 失败：%s", exc)
        _signal_process(proc, signal.SIGTERM)

    def _wait_sync(self, proc: subprocess.Popen[bytes]) -> bool:
        """在 GUI 预算内同步等待进程退出。"""
        deadline = time.monotonic() + STOP_SYNC_BUDGET
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return True
            time.sleep(0.01)
        return proc.poll() is not None

    def _start_waiting(self, proc: subprocess.Popen[bytes] | None) -> None:
        """进程仍未退出：交给事件循环轮询，并按阶梯升级信号。"""
        now = time.monotonic()
        self._term_deadline = now + TERMINATE_AFTER
        self._kill_deadline = now + KILL_AFTER
        self._wait_timer.start()

    def _poll_wait(self) -> None:
        """``QTimer`` 轮询：等待当前进程退出，并按需 terminate → kill。"""
        self._poll_stage_progress()
        with self._lock:
            proc = self._stage_proc if self._stage_proc is not None else self._proc
        if proc is None:
            self._wait_timer.stop()
            self._advance()
            return
        code = proc.poll()
        if code is None:
            now = time.monotonic()
            if now >= self._kill_deadline:
                log.error("ffmpeg 无响应，强制 kill")
                _signal_process(proc, signal.SIGKILL)
            elif now >= self._term_deadline:
                log.warning("ffmpeg 未及时退出，发送 SIGTERM")
                _signal_process(proc, signal.SIGTERM)
            return
        self._wait_timer.stop()
        if self._stage_proc is not None:
            self._on_stage_exit(code if isinstance(code, int) else 1)
        else:
            self._on_capture_exit(code if isinstance(code, int) else 1)

    def _check_alive(self) -> None:
        """看门狗：ffmpeg 意外退出（非用户停止）时立即失败，而不是傻等。"""
        with self._lock:
            proc = self._proc
            if not self._running or proc is None or self._stop_requested:
                return
        code = proc.poll()
        if code is not None:
            log.warning("ffmpeg 意外退出：code=%s", code)
            self._on_capture_exit(code if isinstance(code, int) else 1)

    # ------------------------------------------------------------------ #
    # 内部：收尾
    # ------------------------------------------------------------------ #
    def _on_capture_exit(self, code: int | None) -> None:
        """录制进程退出后的分支：失败 / 进入收尾命令 / 成功。"""
        with self._lock:
            stderr_text = _read_stderr(self._stderr)
            job = self._job
        if code not in (0, None):
            self._fail(friendly_error(stderr_text, code))
            return
        if stderr_text.strip():
            log.debug("ffmpeg 输出：%s", " ".join(stderr_text.split())[-500:])
        if job is not None and job.stages:
            self._select_final_stages(job)
            self._run_stages(job)
            return
        self._finish_success()

    def _select_final_stages(self, job: _Job) -> None:
        """停止时才确定收尾管线：gifski 在场且素材不长 → 逐帧调色板管线。

        时长只有停止时才知道（录制中 ffmpeg 参数已冻结），所以收尾命令在
        这里替换：y4m（4:4:4，色度不丢）中转 + gifski 逐帧调色板。
        gifski 缺席或素材超长（:data:`GIFSKI_MAX_SECONDS`）时保持两遍法不动。
        """
        if job.intermediate is None or not has_gifski():
            return
        duration = self.elapsed()
        if duration > GIFSKI_MAX_SECONDS:
            log.info("录制 %.0fs 超过 gifski 内存预算（%ds），回退 ffmpeg 两遍法",
                     duration, GIFSKI_MAX_SECONDS)
            return
        options = self._options
        fps = max(1, int(options.gif_fps)) if options is not None else 15
        fps_text = format(float(fps), "g")
        y4m = _temp_work_path("rec", ".y4m")
        extract = [
            ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(job.intermediate), "-f", "yuv4mpegpipe",
            "-pix_fmt", "yuv444p", str(y4m),
        ]
        encode = [
            gifski_path(), "--fps", fps_text, "--quality", "100",
            "-o", str(job.output), str(y4m),
        ]
        job.stages = ((extract, y4m), (encode, job.output))
        job.stage_labels = ("正在抽取帧（gifski 管线）…", "正在生成 GIF（gifski 逐帧调色板）…")
        job.y4m = y4m
        log.info("GIF 收尾选用 gifski 管线（%.1fs 素材）", duration)

    def _run_stages(self, job: _Job) -> None:
        """执行收尾命令（GIF 两遍法），全程由 ``QTimer`` 推进，不阻塞 GUI。"""
        self.finalizing.emit("正在生成 GIF…")
        self._advance()

    def _advance(self) -> None:
        """启动下一条收尾命令；没有剩余命令则收尾成功。

        收尾命令挂 ``-progress pipe:1``（stdout 输出 ``out_time_us``），
        让 ``_poll_stage_progress`` 换算成百分比发 ``finalizing`` ——
        paletteuse 可能要几十秒，用户不该面对一个没有进度的黑盒。
        """
        with self._lock:
            job = self._job
            index = self._stage_index
            if job is None or index >= len(job.stages):
                self._stage_proc = None
                cmd = None
                stage_timeout = 0.0
            else:
                cmd, _product = job.stages[index]
                self._stage_index = index + 1
                stage_timeout = max(120.0, job.duration_hint * 20.0)
        if cmd is None:
            self._finish_success()
            return
        # -progress 只能喂给 ffmpeg；gifski 阶段没有等价机制，走「仅阶段名」
        is_ffmpeg = Path(cmd[0]).name.lower().startswith("ffmpeg")
        argv = [*cmd[:1], "-progress", "pipe:1", *cmd[1:]] if is_ffmpeg else list(cmd)
        try:
            stderr_file = tempfile.TemporaryFile()
            progress_file = tempfile.TemporaryFile()
            proc = subprocess.Popen(  # noqa: S603 - 命令由本模块构造
                argv,
                stdin=subprocess.DEVNULL,
                stdout=progress_file,
                stderr=stderr_file,
                env=self._child_env(),
            )
        except OSError as exc:
            self._fail(f"GIF 转换失败：无法启动 ffmpeg（{exc}）")
            return
        with self._lock:
            self._stage_proc = proc
            self._stage_stderr = stderr_file
            self._stage_progress = progress_file
            self._stage_timeout = stage_timeout
            total = float(self._accumulated) or (job.duration_hint if job else 0.0)
        log.info("GIF 收尾：%s", shlex.join(cmd))
        now = time.monotonic()
        self._term_deadline = now + stage_timeout
        self._kill_deadline = self._term_deadline + 5.0
        self._stage_total_us = max(0.0, total) * 1_000_000
        self._wait_timer.start()
        self._poll_stage_progress()

    def _poll_stage_progress(self) -> None:
        """从 ``-progress`` 输出读当前编码时刻，按占总时长比例汇报进度。

        gifski 阶段没有等价的机器可读进度，按「仅阶段名」汇报。
        """
        with self._lock:
            handle = self._stage_progress
            done = not self._running or self._stage_proc is None
            total_us = self._stage_total_us
            index = self._stage_index
            job = self._job
        if done or handle is None:
            return
        legacy = ("正在生成 GIF（分析调色板）…", "正在生成 GIF（逐帧量化）…")
        labels = job.stage_labels if job is not None and job.stage_labels else legacy
        label = labels[max(0, min(len(labels) - 1, index - 1))]
        try:
            handle.seek(0)
            text = handle.read().decode("utf-8", "replace")
        except (OSError, ValueError):
            return
        current_us = 0.0
        for line in text.splitlines():
            if line.startswith("out_time_us="):
                try:
                    current_us = max(current_us, float(line.split("=", 1)[1]))
                except ValueError:
                    continue
        if total_us > 0 and current_us > 0:
            percent = max(0, min(99, int(current_us / total_us * 100)))
            self.finalizing.emit(f"{label} {percent}%")
        else:
            self.finalizing.emit(label)

    def _on_stage_exit(self, code: int) -> None:
        with self._lock:
            stderr_text = _read_stderr(self._stage_stderr)
            job = self._job
            index = self._stage_index - 1
        if code != 0:
            self._fail(friendly_error(stderr_text, code) if stderr_text.strip() else
                       f"GIF 转换失败（ffmpeg 退出码 {code}）")
            return
        product = job.stages[index][1] if job and 0 <= index < len(job.stages) else None
        if product is not None and not _is_usable_file(product):
            self._fail(f"GIF 转换未生成有效文件：{product}")
            return
        self._advance()

    def _finish_success(self) -> None:
        """确认产物存在且非空后 emit ``stopped``。"""
        with self._lock:
            # ffmpeg 可能自己退出（-t 到点），此时也要把当前时间片结算进去
            self._accumulate()
            output = self._output
            duration = self._accumulated
            limit = int(self._options.max_duration) if self._options else 0
            if limit > 0:
                duration = min(duration, float(limit))
            job = self._job
            self._job = None
            self._running = False
            self._stop_requested = False
            self._paused = False
            self._segment_start = None
            self._proc = None
            self._stage_proc = None
            self._stage_index = 0
        self._tick_timer.stop()
        self._wait_timer.stop()
        self._watchdog.stop()
        self._teardown_processes()
        _cleanup_temp(job)

        if output is None or not _is_usable_file(output):
            self._fail(f"录制已结束，但输出文件缺失或为空：{output}")
            return
        log.info("录制完成：%s（%.1fs）", output, duration)
        self.stopped.emit(str(output), duration)

    def _fail(self, message: str) -> None:
        """统一的失败出口：清理进程与临时文件，emit ``failed``。"""
        with self._lock:
            job = self._job
            self._job = None
            self._running = False
            self._stop_requested = False
            self._paused = False
            self._segment_start = None
            self._proc = None
            self._stage_proc = None
            self._stage_index = 0
        self._tick_timer.stop()
        self._wait_timer.stop()
        self._watchdog.stop()
        self._teardown_processes()
        _cleanup_temp(job)
        log.error("录制失败：%s", message)
        self.failed.emit(message)

    def _teardown_processes(self) -> None:
        """关闭句柄并确保没有残留的 ffmpeg 进程（失败路径调用）。"""
        with self._lock:
            proc, self._proc = self._proc, None
            stage, self._stage_proc = self._stage_proc, None
            handles = [self._stderr, self._stage_stderr, self._stage_progress]
            self._stderr = None
            self._stage_stderr = None
            self._stage_progress = None
        for child in (stage, proc):
            if child is None:
                continue
            try:
                if child.poll() is None:  # 仍在跑：先礼后兵，绝不留下僵尸录制进程
                    log.warning("清理未退出的 ffmpeg 进程 pid=%s", getattr(child, "pid", "?"))
                    _signal_process(child, signal.SIGTERM)
            except (OSError, ValueError):
                pass
            stdin = getattr(child, "stdin", None)
            try:
                if stdin is not None:
                    stdin.close()
            except (OSError, ValueError):
                pass
        for handle in handles:
            try:
                if handle is not None:
                    handle.close()
            except (OSError, ValueError):
                pass

    # ------------------------------------------------------------------ #
    def _on_tick(self) -> None:
        """每秒一次：上报时长，并按 ``max_duration`` 自动停止。"""
        value = self.elapsed()
        self.tick.emit(value)
        limit = int(self._options.max_duration) if self._options else 0
        if limit > 0 and value >= limit:
            log.info("达到最长录制时长 %ss，自动停止", limit)
            self.stop()


# --------------------------------------------------------------------------- #
# 模块级小工具
# --------------------------------------------------------------------------- #
def _signal_process(proc: subprocess.Popen[bytes], sig: int) -> bool:
    """给子进程发信号（进程已退出时静默忽略）。"""
    pid = getattr(proc, "pid", None)
    if not isinstance(pid, int):
        return False
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError, OSError) as exc:
        log.debug("向 pid=%s 发送信号 %s 失败：%s", pid, sig, exc)
        return False
    return True


def _is_usable_file(path: Path | None) -> bool:
    """文件存在且非空。"""
    try:
        return path is not None and path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


#: NVENC 中间流探测结果（进程内缓存）：``"h264_nvenc"`` 可用 / ``""`` 不可用。
#: 探测 = 用 lavfi 测试源真编 0.3s（yuv444p），比只查 ``-encoders`` 列表严格：
#: 驱动缺 yuv444p / 会话数占满 / 无 /dev/nvidia 时都会失败，失败就老实用 x264。
_NVENC_INTERMEDIATE: str | None = None


def _nvenc_intermediate_codec() -> str:
    """探测 NVENC 能否给 GIF 中间流编 yuv444p H.264（结果进程内缓存，可测试注入）。

    返回编码器名（``"h264_nvenc"``）或空串。探测一次 ≈ 0.3s lavfi 编码，
    只在第一次 GIF 录制时发生；失败缓存空串，后续录制零开销。
    """
    global _NVENC_INTERMEDIATE
    if _NVENC_INTERMEDIATE is not None:
        return _NVENC_INTERMEDIATE
    if not platform_mod.has_command("ffmpeg"):
        _NVENC_INTERMEDIATE = ""
        return ""
    probe_args = [
        ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=0.3:size=640x360:rate=15",
        "-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr",
        "-cq", "18", "-b:v", "0", "-pix_fmt", "yuv444p",
        "-f", "matroska", os.devnull,
    ]
    try:
        result = subprocess.run(  # noqa: S603 - 固定白名单命令
            probe_args, capture_output=True, timeout=15, check=False,
            stdin=subprocess.DEVNULL)
        ok = result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    _NVENC_INTERMEDIATE = "h264_nvenc" if ok else ""
    if ok:
        log.info("GIF 中间流将使用 NVENC 硬件编码（yuv444p）")
    else:
        log.info("NVENC 不可用或编不了 yuv444p，GIF 中间流回退 libx264")
    return _NVENC_INTERMEDIATE


def set_nvenc_intermediate(codec: str | None) -> None:
    """注入/清除 NVENC 探测缓存（测试用）；``None`` = 下次重新探测。"""
    global _NVENC_INTERMEDIATE
    _NVENC_INTERMEDIATE = codec


def _temp_work_path(stem: str, suffix: str) -> Path:
    """录制中间产物路径（优先放缓存目录，失败回退系统临时目录）。"""
    directory = Path(paths.cache_dir()) / "rec"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        directory = Path(tempfile.gettempdir())
    return directory / f"snapforge-{stem}-{os.getpid()}-{int(time.time() * 1000)}{suffix}"


def _cleanup_temp(job: _Job | None) -> None:
    """删除 GIF 暂存文件与调色板 / y4m 中转。"""
    if job is None:
        return
    for path in (job.palette, job.intermediate, job.y4m):
        if path is None:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            log.debug("删除临时文件 %s 失败：%s", path, exc)


def _run_ffmpeg_or_raise(cmd: Sequence[str]) -> None:
    """同步执行一条 ffmpeg 命令，失败抛 :class:`RecorderError`（离线转换用）。"""
    try:
        result = subprocess.run(  # noqa: S603 - 命令由本模块构造
            list(cmd),
            capture_output=True,
            text=True,
            timeout=3600,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RecorderError(f"执行 ffmpeg 失败：{exc}") from exc
    if result.returncode != 0:
        raise RecorderError(friendly_error(result.stderr, result.returncode))
