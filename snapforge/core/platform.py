"""运行平台探测与能力矩阵.

SnapForge 坚持“零 apt 依赖”：能力探测只做只读检查，缺失的能力在界面上
明确降级提示，而不是崩溃。
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache

from .log import get_logger

log = get_logger(__name__)

__all__ = [
    "SessionType",
    "detect_session",
    "detect_desktop",
    "is_x11",
    "is_wayland",
    "has_command",
    "command_path",
    "Capabilities",
    "detect_capabilities",
    "screen_scale_hint",
    "DESKTOP_LABELS",
]

DESKTOP_LABELS = {
    "KDE": "KDE Plasma",
    "GNOME": "GNOME",
    "XFCE": "XFCE",
    "MATE": "MATE",
    "CINNAMON": "Cinnamon",
    "LXQt": "LXQt",
    "LXDE": "LXDE",
    "Deepin": "Deepin",
    "DDE": "Deepin",
    "UKUI": "UKUI",
    "Unity": "Unity",
    "Budgie": "Budgie",
    "Pantheon": "Pantheon",
    "Hyprland": "Hyprland",
    "sway": "Sway",
    "i3": "i3",
}


class SessionType(str):
    X11 = "x11"
    WAYLAND = "wayland"
    UNKNOWN = "unknown"


def detect_session() -> str:
    """判断当前是 X11 还是 Wayland（Qt 平台插件优先，其次是环境变量）。"""
    platform_name = os.environ.get("QT_QPA_PLATFORM", "").lower()
    if platform_name.startswith("wayland"):
        return SessionType.WAYLAND
    if platform_name.startswith("xcb"):
        return SessionType.X11

    session = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if session == "wayland":
        return SessionType.WAYLAND
    if session == "x11":
        return SessionType.X11
    if os.environ.get("WAYLAND_DISPLAY"):
        return SessionType.WAYLAND
    if os.environ.get("DISPLAY"):
        return SessionType.X11
    return SessionType.UNKNOWN


def is_x11() -> bool:
    return detect_session() == SessionType.X11


def is_wayland() -> bool:
    return detect_session() == SessionType.WAYLAND


def _desktop_from_processes() -> str:
    """环境变量缺失时（例如从 tty/服务启动）按进程名兜底识别桌面环境。"""
    probes = (
        ("plasmashell", "KDE Plasma"), ("gnome-shell", "GNOME"), ("xfce4-session", "Xfce"),
        ("cinnamon", "Cinnamon"), ("mate-session", "MATE"), ("lxqt-session", "LXQt"),
        ("sway", "Sway"), ("hyprland", "Hyprland"), ("i3", "i3"), ("openbox", "Openbox"),
    )
    for token, label in probes:
        try:
            if subprocess.run(["pgrep", "-x", token], capture_output=True, timeout=3,
                              check=False).returncode == 0:
                return label
        except (OSError, subprocess.SubprocessError):
            continue
    return ""


def detect_desktop() -> str:
    raw = (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("XDG_SESSION_DESKTOP")
           or os.environ.get("DESKTOP_SESSION") or "")
    for key in raw.split(":"):
        key = key.strip()
        if not key:
            continue
        for token, label in DESKTOP_LABELS.items():
            if token.lower() in key.lower():
                return label
    if raw:
        return raw
    detected = _desktop_from_processes()
    return detected or "未知桌面环境"


def command_path(name: str) -> str | None:
    return shutil.which(name)


def has_command(name: str) -> bool:
    return shutil.which(name) is not None


@lru_cache(maxsize=32)
def _ffmpeg_encoders() -> frozenset[str]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return frozenset()
    try:
        out = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    names: set[str] = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("V"):
            names.add(parts[1])
    return frozenset(names)


@lru_cache(maxsize=1)
def _pulse_sources() -> tuple[str, ...]:
    if not shutil.which("pactl"):
        return ()
    try:
        out = subprocess.run(
            ["pactl", "list", "short", "sources"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    return tuple(line.split("\t")[1] for line in out.splitlines() if "\t" in line)


def screen_scale_hint() -> float:
    """从环境变量粗略推断缩放比例（真实值以 Qt 为准）。"""
    for key in ("GDK_SCALE", "QT_SCALE_FACTOR"):
        raw = os.environ.get(key, "").strip()
        if raw:
            try:
                return float(raw)
            except ValueError:
                pass
    return 1.0


@dataclass
class Capabilities:
    """当前机器的能力矩阵 —— UI 据此决定启用/灰显功能。"""

    session: str = SessionType.UNKNOWN
    desktop: str = "未知桌面环境"
    native_capture: bool = False  # ctypes/libX11 高速抓屏
    window_detect: bool = False  # 窗口枚举与自动识别
    global_hotkeys: bool = False  # 全局快捷键
    fake_input: bool = False  # XTest 模拟输入（滚动截图）
    cursor_capture: bool = False
    multi_monitor: bool = False
    recording: bool = False  # ffmpeg 可用
    audio_recording: bool = False
    encoders: frozenset[str] = field(default_factory=frozenset)
    ocr_tesseract: bool = False
    ocr_rapidocr: bool = False
    ocr_languages: tuple[str, ...] = ()
    scroll_capture: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def ocr(self) -> bool:
        return self.ocr_tesseract or self.ocr_rapidocr

    def summary(self) -> str:
        return (
            f"会话={self.session} 桌面={self.desktop} 原生抓屏={self.native_capture} "
            f"窗口识别={self.window_detect} 全局热键={self.global_hotkeys} "
            f"录屏={self.recording} 音频={self.audio_recording} OCR={self.ocr}"
        )


def _detect_tesseract_langs(cmd: str) -> tuple[str, ...]:
    try:
        out = subprocess.run(
            [cmd, "--list-langs"], capture_output=True, text=True, timeout=6, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    langs = [line.strip() for line in out.stdout.splitlines()[1:] if line.strip()]
    return tuple(langs)


def detect_capabilities() -> Capabilities:
    """一次性探测所有能力，结果缓存在调用方（GUI 启动时调用一次）。"""
    caps = Capabilities(session=detect_session(), desktop=detect_desktop())

    if caps.session == SessionType.X11:
        from .x11 import x11_available

        caps.native_capture = x11_available()
        caps.window_detect = caps.native_capture
        caps.global_hotkeys = caps.native_capture
        caps.fake_input = caps.native_capture
        caps.cursor_capture = caps.native_capture
        caps.multi_monitor = caps.native_capture
        caps.scroll_capture = caps.native_capture
    elif caps.session == SessionType.WAYLAND:
        caps.notes.append(
            "Wayland 会话：全局快捷键与窗口自动识别受协议限制，已自动降级为 portal 截图。"
        )
        caps.native_capture = has_command("grim")
        if not caps.native_capture:
            caps.notes.append("建议安装 grim / slurp 以提升 Wayland 下的截图体验。")

    caps.recording = has_command("ffmpeg")
    if caps.recording:
        encoders = _ffmpeg_encoders()
        caps.encoders = encoders
        if not ({"libx264", "libx265", "h264_vaapi", "h264_nvenc"} & set(encoders)):
            caps.notes.append("ffmpeg 缺少 H.264 编码器，录屏将回退到 webm/VP9 或原始格式。")
    else:
        caps.notes.append("未检测到 ffmpeg，录屏功能不可用（sudo apt install ffmpeg）。")

    sources = _pulse_sources()
    caps.audio_recording = bool(sources)
    if not caps.audio_recording:
        caps.notes.append("未检测到 PulseAudio/PipeWire 音频源，录屏将不包含声音。")

    if has_command("tesseract"):
        caps.ocr_tesseract = True
        caps.ocr_languages = _detect_tesseract_langs("tesseract")
    try:
        import importlib.util

        if importlib.util.find_spec("rapidocr_onnxruntime") is not None:
            caps.ocr_rapidocr = True
    except (ImportError, ValueError):
        pass
    if not caps.ocr:
        caps.notes.append("OCR 不可用：可安装 tesseract-ocr（系统包）或 rapidocr-onnxruntime（pip）。")

    log.info("能力探测：%s", caps.summary())
    for note in caps.notes:
        log.info("能力提示：%s", note)
    return caps
