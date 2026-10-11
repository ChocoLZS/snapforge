"""录屏模块测试：命令行构造（纯函数）、进程生命周期（mock）、界面（offscreen）与真机冒烟.

测试策略：

* :meth:`ScreenRecorder.build_command` 是纯函数 —— 逐项检查 argv，不依赖当前机器
  装了哪些编码器（能力用 ``set_encoders()`` 注入）；
* 进程生命周期用 :func:`unittest.mock.patch` 替换 ``subprocess.Popen``，用
  :class:`_FakeProc` 精确控制「退出码 / 退出时机 / stderr / 产物文件」；
* 界面测试跑在 ``QT_QPA_PLATFORM=offscreen`` 下，不需要真实 X 会话；
* 最后一个 ``@pytest.mark.gui`` 冒烟测试会**真的录 2 秒 640×480** 并用 ffprobe 校验，
  没有 DISPLAY 时自动跳过。
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

# 界面测试必须在创建 QApplication 之前把平台插件切到 offscreen
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from snapforge.core import recorder as rec  # noqa: E402
from snapforge.core.config import Settings  # noqa: E402
from snapforge.core.recorder import replace  # noqa: E402  (dataclasses.replace 转出口)
from snapforge.ui import record_ui  # noqa: E402
from snapforge.ui.theme import DARK  # noqa: E402

#: 测试用的“完整”编码器集合
FULL_ENCODERS = frozenset({"libx264", "libx265", "h264_vaapi", "h264_nvenc", "libvpx-vp9", "gif"})

PACTL_SHORT = (
    "50\talsa_output.pci-0000_00_1b.0.iec958-stereo.monitor\tPipeWire\ts32le 2ch 48000Hz\tSUSPENDED\n"
    "53\talsa_input.usb-Mic-00.mono-fallback\tPipeWire\ts16le 1ch 48000Hz\tSUSPENDED\n"
)
PACTL_DETAIL = """\
Source #50
\tState: SUSPENDED
\tName: alsa_output.pci-0000_00_1b.0.iec958-stereo.monitor
\tDescription: Monitor of Built-in Audio
Source #53
\tState: SUSPENDED
\tName: alsa_input.usb-Mic-00.mono-fallback
\tDescription: USB Microphone
"""


# --------------------------------------------------------------------------- #
# 公共夹具与工具
# --------------------------------------------------------------------------- #
# 注意：这里**不要**再定义自己的 ``qapp`` 夹具。本模块曾经有一个同名 session 夹具，
# 它把 conftest 里带收尾清理的那个覆盖掉了，于是整个测试集跑完会在解释器退出阶段
# 核心转储（SIGSEGV）：Qt 的对象树里还挂着 RecordingBar 之类的窗口没有销毁。
# 平台插件已由 conftest 在导入 PySide6 之前设为 offscreen，这里直接复用即可。


@pytest.fixture(autouse=True)
def fixed_encoders():
    """注入固定的编码器能力，让 build_command 的断言与真实机器无关。"""
    rec.set_encoders(FULL_ENCODERS)
    yield
    rec.set_encoders(None)


@pytest.fixture(autouse=True)
def fast_startup(monkeypatch):
    """跳过 120ms 启动健康检查，让单测跑得快。"""
    monkeypatch.setattr(rec, "STARTUP_PROBE_SECONDS", 0.0)
    monkeypatch.setattr(rec, "STOP_SYNC_BUDGET", 0.05)


@pytest.fixture(autouse=True)
def clean_pactl_cache():
    rec.refresh_audio_cache()
    yield
    rec.refresh_audio_cache()


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """把 SnapForge 的所有目录重定向到 tmp_path（不碰真实 HOME）。"""
    monkeypatch.setenv("SNAPFORGE_HOME", str(tmp_path / "home"))
    return Settings(tmp_path / "config.json")


def value_of(cmd: list[str], flag: str) -> str:
    """取 ``flag`` 后紧跟的值（找不到就断言失败）。"""
    assert flag in cmd, f"命令行缺少 {flag}：{cmd}"
    return cmd[cmd.index(flag) + 1]


def has_pair(cmd: list[str], first: str, second: str) -> bool:
    """命令行里是否存在相邻的 ``first second``。"""
    return any(cmd[i] == first and cmd[i + 1] == second for i in range(len(cmd) - 1))


def pulse_device(cmd: list[str], index: int = 0) -> str:
    """取第 ``index`` 路 ``-f pulse -i <设备>`` 的设备名。"""
    positions = [i for i, item in enumerate(cmd) if item == "pulse"]
    assert len(positions) > index, f"命令行里的 pulse 输入不足：{cmd}"
    return cmd[positions[index] + 2]


class _FakeStdin:
    """替代 ffmpeg 的 stdin：记录写入内容；收到 ``q`` 时让进程“退出”。"""

    def __init__(self, owner: "_FakeProc") -> None:
        self.owner = owner
        self.data: list[bytes] = []
        self.closed = False

    def write(self, payload: bytes) -> int:
        self.data.append(payload)
        if b"q" in payload and not self.owner.ignore_quit:
            self.owner.quit()
        return len(payload)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _FakeProc:
    """极简 ffmpeg 进程替身（供 ``mock.patch("subprocess.Popen")`` 使用）。"""

    def __init__(self, *, returncode: int = 0, product: Path | None = None,
                 stderr_text: bytes = b"", exit_on_start: bool = False,
                 ignore_quit: bool = False, auto_output: bool = False) -> None:
        self.pid = 987654  # 不存在的 pid：真实信号一律由测试打桩
        self.returncode = returncode
        self.running = not exit_on_start
        self.product = product
        self.auto_output = auto_output
        self.stderr_text = stderr_text
        self.ignore_quit = ignore_quit
        self.signals: list[int] = []
        self.stdin = _FakeStdin(self)
        self.cmd: list[str] = []

    # --- 进程接口 ---
    def poll(self):  # type: ignore[no-untyped-def]
        return None if self.running else self.returncode

    def wait(self, timeout: float | None = None) -> int:
        self.running = False
        return self.returncode

    def quit(self) -> None:
        """模拟 ffmpeg 收到 ``q`` 后写完容器尾部退出，并落盘产物。"""
        target = self.product
        if target is None and self.auto_output and self.cmd:
            target = Path(self.cmd[-1])
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"fake-media" * 128)
        self.running = False

    def terminate(self) -> None:
        self.signals.append(int(signal.SIGTERM))
        self.running = False

    def kill(self) -> None:
        self.signals.append(int(signal.SIGKILL))
        self.running = False


def popen_side_effect(fake: _FakeProc):
    """构造 ``subprocess.Popen`` 的 side_effect：把 stderr 写进 recorder 给的临时文件。"""

    def factory(cmd, **kwargs):  # type: ignore[no-untyped-def]
        fake.cmd = list(cmd)
        handle = kwargs.get("stderr")
        if handle is not None and fake.stderr_text:
            handle.write(fake.stderr_text)
            handle.flush()
        return fake

    return factory


@pytest.fixture
def quiet_signals(monkeypatch):
    """拦截真实信号（fake 进程的 pid 并不存在）。"""
    sent: list[tuple[int, int]] = []

    def fake_signal(proc, sig):  # type: ignore[no-untyped-def]
        sent.append((getattr(proc, "pid", 0), int(sig)))
        return True

    monkeypatch.setattr(rec, "_signal_process", fake_signal)
    return sent


def collect(recorder: rec.ScreenRecorder) -> dict[str, list[Any]]:
    """收集录制器信号，便于断言。"""
    seen: dict[str, list[Any]] = {"started": [], "stopped": [], "failed": [], "tick": [],
                                  "paused": [], "resumed": [], "finalizing": []}
    recorder.started.connect(lambda p: seen["started"].append(p))
    recorder.stopped.connect(lambda p, d: seen["stopped"].append((p, d)))
    recorder.failed.connect(lambda m: seen["failed"].append(m))
    recorder.tick.connect(lambda s: seen["tick"].append(s))
    recorder.paused.connect(lambda: seen["paused"].append(True))
    recorder.resumed.connect(lambda: seen["resumed"].append(True))
    recorder.finalizing.connect(lambda t: seen["finalizing"].append(t))
    return seen


def start_recording(recorder: rec.ScreenRecorder, options: rec.RecordingOptions) -> bool:
    """启动录制（调小同步预算，避免测试里白等）。"""
    return recorder.start(options)


# --------------------------------------------------------------------------- #
# 1. build_command：纯函数单测
# --------------------------------------------------------------------------- #
def test_build_command_default_silent_mp4(tmp_path, monkeypatch):
    """默认：真空、无声、libx264、指定区域的 mp4。"""
    monkeypatch.setenv("DISPLAY", ":0")
    options = rec.RecordingOptions(rect=(100, 200, 640, 480), output_path=tmp_path / "a.mp4")
    cmd = rec.ScreenRecorder.build_command(options)

    assert cmd[0].endswith("ffmpeg")
    assert cmd[-1] == str(tmp_path / "a.mp4"), "最后一项必须是输出路径"
    assert has_pair(cmd, "-f", "x11grab")
    assert value_of(cmd, "-framerate") == "30"
    assert value_of(cmd, "-video_size") == "640x480"
    assert value_of(cmd, "-i") == ":0+100,200"
    assert value_of(cmd, "-draw_mouse") == "1"
    assert value_of(cmd, "-c:v") == "libx264"
    assert value_of(cmd, "-preset") == "veryfast"
    assert value_of(cmd, "-crf") == "20", "默认 CRF 20：屏幕文字在 23 下已发糊"
    assert value_of(cmd, "-pix_fmt") == "yuv420p"
    assert "-movflags" in cmd
    assert "pulse" not in cmd
    assert "-c:a" not in cmd, "无声录制不应出现音频编码参数"
    assert "-filter_complex" not in cmd
    assert "-t" not in cmd, "max_duration=0 表示不限时"


def test_build_command_full_desktop_without_rect(tmp_path, monkeypatch):
    """rect=None → 不传 -video_size，由 x11grab 自动取整块虚拟桌面。"""
    monkeypatch.setenv("DISPLAY", ":1")
    options = rec.RecordingOptions(rect=None, output_path=tmp_path / "b.mp4")
    cmd = rec.ScreenRecorder.build_command(options)

    assert "-video_size" not in cmd
    assert value_of(cmd, "-i") == ":1+0,0"


def test_build_command_custom_fps_cursor_and_region(tmp_path):
    """自定义帧率 / 区域 / 光标开关 / 画质档。"""
    options = rec.RecordingOptions(
        rect=(0, 0, 1280, 720), output_path=tmp_path / "c.mp4",
        fps=60, capture_cursor=False, crf=18, preset="slow",
    )
    cmd = rec.ScreenRecorder.build_command(options)

    assert value_of(cmd, "-framerate") == "60"
    assert value_of(cmd, "-video_size") == "1280x720"
    assert value_of(cmd, "-i").endswith("+0,0")
    assert value_of(cmd, "-draw_mouse") == "0"
    assert value_of(cmd, "-crf") == "18"
    assert value_of(cmd, "-preset") == "slow"


def test_build_command_odd_size_is_evenized(tmp_path):
    """H.264 要求偶数尺寸：奇数区域自动减 1 像素。"""
    options = rec.RecordingOptions(rect=(0, 0, 641, 481), output_path=tmp_path / "d.mp4")
    cmd = rec.ScreenRecorder.build_command(options)
    assert value_of(cmd, "-video_size") == "640x480"


def test_build_command_rejects_bad_options(tmp_path):
    with pytest.raises(rec.RecorderError):
        rec.ScreenRecorder.build_command(rec.RecordingOptions(rect=(0, 0, 100, 100)))
    with pytest.raises(rec.RecorderError):
        rec.ScreenRecorder.build_command(
            rec.RecordingOptions(output_path=tmp_path / "x.avi", format="avi")
        )
    with pytest.raises(rec.RecorderError):
        rec.ScreenRecorder.build_command(
            rec.RecordingOptions(rect=(0, 0, 1, 1), output_path=tmp_path / "x.mp4")
        )


def test_build_command_system_audio(tmp_path):
    """系统音：一路 pulse 输入 + 直接映射。"""
    options = rec.RecordingOptions(
        rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4",
        audio_source="system", audio_system_device="sink.monitor", audio_bitrate="192k",
    )
    cmd = rec.ScreenRecorder.build_command(options)

    assert has_pair(cmd, "-f", "pulse")
    assert pulse_device(cmd) == "sink.monitor"
    assert has_pair(cmd, "-map", "0:v")
    assert has_pair(cmd, "-map", "1:a")
    assert value_of(cmd, "-c:a") == "aac"
    assert value_of(cmd, "-b:a") == "192k"
    assert "-filter_complex" not in cmd


def test_build_command_mic_audio(tmp_path):
    options = rec.RecordingOptions(
        rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4",
        audio_source="mic", audio_mic_device="mic-source",
    )
    cmd = rec.ScreenRecorder.build_command(options)
    assert pulse_device(cmd) == "mic-source"
    assert cmd.count("-i") == 2


def test_build_command_both_audio_uses_amix(tmp_path):
    """系统音 + 麦克风：两路输入 + amix 混音成一路。"""
    options = rec.RecordingOptions(
        rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4",
        audio_source="both", audio_system_device="sink.monitor", audio_mic_device="mic",
    )
    cmd = rec.ScreenRecorder.build_command(options)

    assert pulse_device(cmd, 0) == "sink.monitor"
    assert pulse_device(cmd, 1) == "mic"
    rule = value_of(cmd, "-filter_complex")
    assert "amix=inputs=2" in rule
    assert "duration=longest" in rule
    assert rule.startswith("[1:a][2:a]")
    assert has_pair(cmd, "-map", "[aout]")
    assert cmd.count("-f") == 3  # x11grab + 2 路 pulse
    assert cmd.index("-filter_complex") < cmd.index("-map"), "滤镜图必须先于 -map 声明"


def test_build_command_rejects_unknown_audio_source(tmp_path):
    options = rec.RecordingOptions(
        rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4", audio_source="bluetooth",
    )
    with pytest.raises(rec.RecorderError, match="未知音频来源"):
        rec.ScreenRecorder.build_command(options)


def test_build_command_gif_two_pass_filter(tmp_path):
    """GIF：palettegen + paletteuse 两趟（split 图），且不含音轨。"""
    options = rec.RecordingOptions(
        rect=(0, 0, 1280, 720), output_path=tmp_path / "a.gif", format="gif",
        gif_fps=15, gif_width=640, fps=30, audio_source="mic", audio_mic_device="mic",
    )
    cmd = rec.ScreenRecorder.build_command(options)

    rule = value_of(cmd, "-vf")
    assert "fps=15" in rule
    assert "scale=640:-1:flags=lanczos" in rule
    assert "split[a][b]" in rule
    assert "[a]palettegen" in rule and "[b][p]paletteuse" in rule
    assert value_of(cmd, "-framerate") == "15", "GIF 输入帧率用 gif_fps，省 CPU"
    assert value_of(cmd, "-loop") == "0"
    assert "-c:v" not in cmd and "pulse" not in cmd
    assert cmd[-1] == str(tmp_path / "a.gif")


def test_build_command_gif_never_upscales(tmp_path):
    """动图宽度大于录制区域时按原始宽度输出，不放大。"""
    options = rec.RecordingOptions(
        rect=(0, 0, 400, 300), output_path=tmp_path / "a.gif", format="gif",
        gif_fps=12, gif_width=800,
    )
    cmd = rec.ScreenRecorder.build_command(options)
    assert "scale=400:-1:flags=lanczos" in value_of(cmd, "-vf")


def test_gif_palette_and_encode_commands_use_temp_palette(tmp_path):
    """两遍法：第一遍写调色板 PNG，第二遍拿调色板编码（临时文件真的参与）。"""
    options = rec.RecordingOptions(output_path=tmp_path / "a.gif", format="gif",
                                   gif_fps=10, gif_width=320)
    source = tmp_path / "intermediate.mkv"
    palette = tmp_path / "palette.png"
    first = rec.ScreenRecorder.build_gif_palette_command(source, palette, options)
    second = rec.ScreenRecorder.build_gif_encode_command(source, palette, tmp_path / "a.gif", options)

    assert first[-1] == str(palette)
    assert "palettegen" in value_of(first, "-vf")
    assert "paletteuse" in value_of(second, "-filter_complex")
    assert second.count("-i") == 2
    assert value_of(second, "-loop") == "0"
    assert second[-1] == str(tmp_path / "a.gif")


def test_convert_to_gif_runs_two_passes(tmp_path, monkeypatch):
    """离线转 GIF：两遍命令 + 临时调色板文件用完即删。"""
    source = tmp_path / "clip.mkv"
    source.write_bytes(b"fake")
    target = tmp_path / "clip.gif"
    calls: list[list[str]] = []

    def fake_run(cmd):  # type: ignore[no-untyped-def]
        calls.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"gif" if cmd[-1].endswith(".gif") else b"png")

    monkeypatch.setattr(rec, "_run_ffmpeg_or_raise", fake_run)
    result = rec.ScreenRecorder.convert_to_gif(source, target, gif_fps=8, gif_width=200)

    assert result == target and target.exists()
    assert len(calls) == 2
    palette = Path(calls[0][-1])
    assert palette.suffix == ".png" and "palettegen" in value_of(calls[0], "-vf")
    assert not palette.exists(), "临时调色板文件应被删除"
    assert calls[1][calls[1].index("-i") + 1] == str(source)


def test_convert_to_gif_missing_source(tmp_path):
    with pytest.raises(rec.RecorderError, match="找不到源文件"):
        rec.ScreenRecorder.convert_to_gif(tmp_path / "nope.mp4")


@pytest.mark.parametrize(
    ("encoder", "expected"),
    [("libx264", "libx264"), ("libx265", "libx265"), ("nvenc", "h264_nvenc")],
)
def test_build_command_explicit_encoders(tmp_path, encoder, expected):
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4",
                                   encoder=encoder)
    cmd = rec.ScreenRecorder.build_command(options)
    assert value_of(cmd, "-c:v") == expected


def test_build_command_vaapi_encoder(tmp_path, monkeypatch):
    monkeypatch.setattr(rec, "vaapi_available", lambda: True)
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4",
                                   encoder="vaapi")
    cmd = rec.ScreenRecorder.build_command(options)
    assert value_of(cmd, "-c:v") == "h264_vaapi"
    assert value_of(cmd, "-vaapi_device")
    assert "hwupload" in value_of(cmd, "-vf")


def test_auto_encoder_skips_unavailable_hardware(tmp_path):
    """auto：libx264 不可用时按梯队选 libx265。"""
    rec.set_encoders(frozenset({"libx265", "h264_nvenc"}))
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4")
    cmd = rec.ScreenRecorder.build_command(options)
    assert value_of(cmd, "-c:v") == "libx265"


def test_auto_encoder_falls_back_to_webm(tmp_path):
    """没有任何 H.264 编码器 → 回退 webm/VP9，并把输出后缀改成 .webm。"""
    rec.set_encoders(frozenset({"libvpx-vp9", "gif"}))
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4")
    cmd = rec.ScreenRecorder.build_command(options)
    assert value_of(cmd, "-c:v") == "libvpx-vp9"
    assert cmd[-1].endswith(".webm")


def test_webm_container_uses_vp9_and_opus(tmp_path):
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.webm",
                                   format="webm", audio_source="system",
                                   audio_system_device="sink.monitor")
    cmd = rec.ScreenRecorder.build_command(options)
    assert value_of(cmd, "-c:v") == "libvpx-vp9"
    assert value_of(cmd, "-c:a") == "libopus"


def test_explicit_encoder_unavailable_raises(tmp_path):
    rec.set_encoders(frozenset({"libx264", "libvpx-vp9"}))
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4",
                                   encoder="nvenc")
    with pytest.raises(rec.RecorderError, match="编码器 nvenc 不可用"):
        rec.ScreenRecorder.build_command(options)


def test_no_usable_encoder_at_all(tmp_path):
    rec.set_encoders(frozenset({"gif"}))
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4")
    with pytest.raises(rec.RecorderError, match="无法录制视频"):
        rec.ScreenRecorder.build_command(options)


def test_build_command_max_duration(tmp_path):
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4",
                                   max_duration=42)
    cmd = rec.ScreenRecorder.build_command(options)
    assert value_of(cmd, "-t") == "42"

    unlimited = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "b.mp4",
                                     max_duration=0)
    assert "-t" not in rec.ScreenRecorder.build_command(unlimited)


def test_build_command_extra_args_before_output(tmp_path):
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4",
                                   extra_args='-g 30 -threads 2 -metadata title="测试 视频"')
    cmd = rec.ScreenRecorder.build_command(options)
    assert value_of(cmd, "-g") == "30"
    assert value_of(cmd, "-threads") == "2"
    assert any("测试 视频" in item for item in cmd)
    assert cmd[-1] == str(tmp_path / "a.mp4"), "附加参数必须插在输出路径之前"


def test_build_command_extra_args_syntax_error(tmp_path):
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4",
                                   extra_args='-metadata title="没闭合')
    with pytest.raises(rec.RecorderError, match="附加 ffmpeg 参数"):
        rec.ScreenRecorder.build_command(options)


def test_movflags_only_for_mp4(tmp_path):
    mp4 = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mp4")
    mkv = rec.RecordingOptions(rect=(0, 0, 640, 480), output_path=tmp_path / "a.mkv",
                               format="mkv")
    assert "-movflags" in rec.ScreenRecorder.build_command(mp4)
    assert "-movflags" not in rec.ScreenRecorder.build_command(mkv)


# --------------------------------------------------------------------------- #
# 2. 音频设备枚举与解析
# --------------------------------------------------------------------------- #
def test_parse_audio_sources_marks_monitors():
    items = rec.parse_audio_sources(PACTL_SHORT, PACTL_DETAIL)
    assert items[0][0].endswith(".monitor")
    assert "系统输出监听" in items[0][1]
    assert "输入设备" in items[1][1]
    assert "USB Microphone" in items[1][1]


def test_list_audio_sources_without_pactl(monkeypatch):
    """pactl 缺失时必须安静地返回空列表，不抛异常。"""
    monkeypatch.setattr(rec.platform_mod, "has_command", lambda name: False)
    assert rec.list_audio_sources() == []
    assert rec.ScreenRecorder.list_audio_sources() == []


def test_list_audio_sources_when_service_is_down(monkeypatch):
    """pactl 存在但服务不可用（stdout 为空）→ 空列表。"""
    monkeypatch.setattr(rec.platform_mod, "has_command", lambda name: True)
    monkeypatch.setattr(rec, "_run_quiet", lambda args, timeout=5.0: "")
    assert rec.list_audio_sources() == []


def test_list_audio_sources_parses_pactl(monkeypatch):
    monkeypatch.setattr(rec.platform_mod, "has_command", lambda name: True)

    def fake_run(args, timeout=5.0):  # type: ignore[no-untyped-def]
        return PACTL_SHORT if args[1:3] == ["list", "short"] else PACTL_DETAIL

    monkeypatch.setattr(rec, "_run_quiet", fake_run)
    items = rec.list_audio_sources()
    assert items[0] == ("default", "默认设备（系统=默认输出监听 / 麦克风=默认输入）")
    assert any(name.endswith(".monitor") for name, _ in items)


def test_resolve_pulse_device_passthrough():
    assert rec.resolve_pulse_device("system", "my.monitor") == "my.monitor"
    assert rec.resolve_pulse_device("mic", "my-mic") == "my-mic"


def test_resolve_pulse_device_default_derivation(monkeypatch):
    monkeypatch.setattr(rec.platform_mod, "has_command", lambda name: True)
    monkeypatch.setattr(
        rec, "_pactl_get", lambda what: "sink-A" if what.endswith("sink") else "mic-A"
    )
    assert rec.resolve_pulse_device("system", "default") == "sink-A.monitor"
    assert rec.resolve_pulse_device("mic", "default") == "mic-A"


def test_resolve_pulse_device_without_pactl_raises(monkeypatch):
    monkeypatch.setattr(rec.platform_mod, "has_command", lambda name: False)
    with pytest.raises(rec.RecorderError, match="pactl"):
        rec.resolve_pulse_device("system", "default")


# --------------------------------------------------------------------------- #
# 3. 错误翻译与时长格式化（纯函数）
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("stderr_text", "needle"),
    [
        ("[x11grab @ 0x1] Cannot open display :0, error 1", "无法连接 X11 显示"),
        ("Unknown encoder 'libx264'", "缺少所选编码器"),
        ("[pulse @ 0x2] Connection refused", "无法连接音频服务"),
        ("[out#0/mp4 @ 0x3] Could not open file : No space left on device", "磁盘空间不足"),
        ("No such filter: 'palettegen'", "缺少滤镜"),
    ],
)
def test_friendly_error_translates_common_failures(stderr_text, needle):
    message = rec.friendly_error(stderr_text, 1)
    assert needle in message
    assert "ffmpeg 退出码 1" in message


def test_friendly_error_unknown_and_signal():
    assert "退出码 7" in rec.friendly_error("boom", 7)
    assert "信号 9" in rec.friendly_error("", -9)
    assert "异常结束" in rec.friendly_error("", None)


def test_format_duration():
    assert rec.format_duration(0) == "00:00"
    assert rec.format_duration(9.7) == "00:09"
    assert rec.format_duration(75) == "01:15"
    assert rec.format_duration(3661) == "1:01:01"


def test_available_reflects_ffmpeg_presence(monkeypatch):
    assert rec.ScreenRecorder.available() is (shutil.which("ffmpeg") is not None)
    assert rec.ffmpeg_path().endswith("ffmpeg")
    monkeypatch.setattr(rec.platform_mod, "has_command", lambda name: False)
    assert rec.ScreenRecorder.available() is False


# --------------------------------------------------------------------------- #
# 4. 生命周期（mock subprocess.Popen）
# --------------------------------------------------------------------------- #
def test_start_stop_lifecycle(settings, tmp_path):
    """start → started；stop → 写 q → 进程退出 → stopped(路径, 时长)。"""
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)
    out = tmp_path / "life.mp4"
    fake = _FakeProc(product=out)

    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)) as popen:
        assert start_recording(recorder, rec.RecordingOptions(rect=(0, 0, 320, 240),
                                                              output_path=out))
        assert recorder.is_recording()
        assert seen["started"] == [str(out)]
        spawn_cmd = list(popen.call_args[0][0])
        assert spawn_cmd[0].endswith("ffmpeg")
        time.sleep(0.02)
        recorder.stop()

    assert fake.stdin.data == [b"q\n"], "必须先把 q 写给 ffmpeg 的 stdin"
    assert recorder.is_recording() is False
    assert len(seen["stopped"]) == 1
    stopped_path, duration = seen["stopped"][0]
    assert stopped_path == str(out)
    assert 0.0 <= duration < 2.0
    assert seen["failed"] == []
    assert out.exists()


def test_stop_reports_ffmpeg_error(settings, tmp_path):
    """退出码非 0 → failed（中文翻译），且不 emit stopped。"""
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)
    fake = _FakeProc(returncode=1, stderr_text=b"[x11grab @ 0x1] Cannot open display :0\n")

    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
        assert start_recording(recorder, rec.RecordingOptions(rect=(0, 0, 320, 240),
                                                              output_path=tmp_path / "boom.mp4"))
        recorder.stop()

    assert seen["stopped"] == []
    assert len(seen["failed"]) == 1
    assert "无法连接 X11 显示" in seen["failed"][0]
    assert recorder.is_recording() is False


def test_stop_without_output_file_fails(settings, tmp_path):
    """ffmpeg 正常退出但没产出文件 → failed 明确指出文件缺失。"""
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)
    fake = _FakeProc()  # product=None → 不落盘

    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), output_path=tmp_path / "ghost.mp4"))
        recorder.stop()

    assert seen["stopped"] == []
    assert "输出文件缺失或为空" in seen["failed"][0]


def test_start_fails_fast_when_ffmpeg_dies(settings, tmp_path, monkeypatch):
    """启动健康检查：ffmpeg 一起来就挂 → start() 返回 False 并给出原因。"""
    monkeypatch.setattr(rec.platform_mod, "has_command", lambda name: True)
    fake = _FakeProc(returncode=1, exit_on_start=True,
                     stderr_text=b"Unknown encoder 'libx264'\n")
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)

    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
        ok = start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), output_path=tmp_path / "x.mp4"))

    assert ok is False
    assert "缺少所选编码器" in seen["failed"][0]
    assert seen["started"] == []


def test_start_without_ffmpeg(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(rec.platform_mod, "has_command", lambda name: False)
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)
    with mock.patch("subprocess.Popen") as popen:
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), output_path=tmp_path / "x.mp4")) is False
    assert "未检测到 ffmpeg" in seen["failed"][0]
    popen.assert_not_called()


def test_start_rejects_second_session(settings, tmp_path):
    fake = _FakeProc(product=tmp_path / "one.mp4")
    recorder = rec.ScreenRecorder(settings)
    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), output_path=tmp_path / "one.mp4"))
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), output_path=tmp_path / "two.mp4")) is False
        recorder.stop()


def test_pause_and_resume_send_signals(settings, tmp_path, quiet_signals):
    fake = _FakeProc(product=tmp_path / "p.mp4")
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)

    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), output_path=tmp_path / "p.mp4"))
        recorder.pause()
        assert seen["paused"] == [True]
        frozen = recorder.elapsed()
        time.sleep(0.06)
        assert recorder.elapsed() - frozen < 0.03, "暂停期间计时不应增长"
        recorder.pause()  # 幂等
        assert seen["paused"] == [True]
        recorder.resume()
        assert seen["resumed"] == [True]
        time.sleep(0.03)
        assert recorder.elapsed() > frozen
        recorder.stop()

    assert [sig for _, sig in quiet_signals] == [signal.SIGSTOP, signal.SIGCONT]


def test_stop_resumes_paused_process(settings, tmp_path, quiet_signals):
    """暂停中停止：必须先 SIGCONT，否则 ffmpeg 读不到 stdin 的 q。"""
    fake = _FakeProc(product=tmp_path / "q.mp4")
    recorder = rec.ScreenRecorder(settings)
    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), output_path=tmp_path / "q.mp4"))
        recorder.pause()
        recorder.stop()

    assert [sig for _, sig in quiet_signals] == [signal.SIGSTOP, signal.SIGCONT]
    assert fake.stdin.data == [b"q\n"]


def test_stop_escalates_terminate_then_kill(settings, tmp_path, quiet_signals, monkeypatch):
    """ffmpeg 卡死：先 TERM，再 KILL，全程不阻塞 GUI。"""
    monkeypatch.setattr(rec, "STOP_SYNC_BUDGET", 0.01)
    fake = _FakeProc(ignore_quit=True)  # 永不退出
    recorder = rec.ScreenRecorder(settings)

    try:
        with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
            assert start_recording(recorder, rec.RecordingOptions(
                rect=(0, 0, 320, 240), output_path=tmp_path / "hang.mp4"))
            recorder.stop()  # 同步预算内没等到 → 转后台轮询
            recorder._term_deadline = 0.0
            recorder._poll_wait()
            recorder._kill_deadline = 0.0
            recorder._poll_wait()
    finally:
        recorder._tick_timer.stop()
        recorder._wait_timer.stop()
        recorder._watchdog.stop()

    signals = [sig for _, sig in quiet_signals]
    assert signal.SIGTERM in signals and signal.SIGKILL in signals


def test_watchdog_detects_unexpected_exit(settings, tmp_path):
    """看门狗：ffmpeg 自己挂掉（非用户停止）→ 立刻 failed。"""
    fake = _FakeProc(product=tmp_path / "w.mp4", stderr_text=b"Conversion failed!\n")
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)

    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), output_path=tmp_path / "w.mp4"))
        fake.returncode = 1
        fake.running = False
        recorder._check_alive()

    assert len(seen["failed"]) == 1
    assert "编码失败" in seen["failed"][0]


def test_tick_and_max_duration_auto_stop(settings, tmp_path):
    """tick 上报时长；到 max_duration 自动 stop。"""
    fake = _FakeProc(product=tmp_path / "m.mp4")
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)

    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), output_path=tmp_path / "m.mp4", max_duration=3))
        recorder.elapsed = lambda: 1.5  # type: ignore[method-assign]
        recorder._on_tick()
        assert seen["tick"] == [1.5]
        assert fake.stdin.data == [], "未到时限不应停止"

        recorder.elapsed = lambda: 3.0  # type: ignore[method-assign]
        recorder._on_tick()

    assert fake.stdin.data == [b"q\n"]
    assert len(seen["stopped"]) == 1
    assert seen["stopped"][0][1] <= 3.0, "自动停止时时长按 max_duration 收口"


def test_gif_recording_uses_staged_two_pass(settings, tmp_path, no_nvenc, no_gifski):
    """GIF：先录到临时 MKV，停止后 palettegen → paletteuse，最后删掉中间文件。"""
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)
    out = tmp_path / "anim.gif"
    created: list[list[str]] = []
    capture = _FakeProc()

    def factory(cmd, **kwargs):  # type: ignore[no-untyped-def]
        created.append(list(cmd))
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"product")
        return capture if len(created) == 1 else _FakeProc(exit_on_start=True)

    with mock.patch("subprocess.Popen", side_effect=factory):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), format="gif", gif_fps=8, gif_width=200, output_path=out))
        intermediate = Path(created[0][-1])
        assert intermediate.suffix == ".mkv", "GIF 直录会随录制时长吃光内存，必须先录中间文件"
        assert value_of(created[0], "-c:v") == "libx264"
        recorder.stop()          # capture 收到 q 后退出 → 进入收尾
        recorder._poll_wait()    # 第一遍：生成调色板
        recorder._poll_wait()    # 第二遍：用调色板编码 GIF

    assert len(created) == 3
    assert "palettegen" in value_of(created[1], "-vf")
    assert "paletteuse" in value_of(created[2], "-filter_complex")
    assert seen["finalizing"], "收尾阶段应通知界面"
    assert seen["stopped"] and seen["stopped"][0][0] == str(out)
    assert not intermediate.exists(), "中间 MKV 用完必须删除"

    # 收尾命令必须挂 -progress pipe:1（paletteuse 动辄几十秒，不能让用户看黑盒）
    assert has_pair(created[1], "-progress", "pipe:1")
    assert has_pair(created[2], "-progress", "pipe:1")


def test_finalizing_reports_paletteuse_progress(settings, tmp_path, no_nvenc, no_gifski):
    """进度汇报：从 -progress 输出解析 out_time_us 并按占比发 finalizing。"""
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)
    out = tmp_path / "anim.gif"
    capture = _FakeProc()
    stage_procs: list[_FakeProc] = []

    def factory(cmd, **kwargs):  # type: ignore[no-untyped-def]
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"product")
        if cmd[0] == str(Path(rec.ffmpeg_path())):
            pass
        proc = _FakeProc(exit_on_start=True)
        if "-progress" in cmd:
            proc = _FakeProc(exit_on_start=True)
            # 模拟 ffmpeg -progress 输出：已编到 1/2 处
            stdout = kwargs.get("stdout")
            stdout.write(b"frame=10\nout_time_us=1500000\nprogress=continue\n")
            stdout.flush()
            stage_procs.append(proc)
        return capture if not stage_procs else proc

    with mock.patch("subprocess.Popen", side_effect=factory):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), format="gif", output_path=out))
        recorder._accumulated = 3.0  # 总时长 3s → 1.5s ≈ 50%
        recorder.stop()
        recorder._poll_wait()              # 进入第一阶段
        messages = list(seen["finalizing"])
        recorder._poll_wait()              # 进入第二阶段（paletteuse）
        recorder._poll_stage_progress()    # 手动拉一次进度

    assert any("49%" in m for m in messages), f"finalizing 应带百分比：{messages}"
    assert any("逐帧量化" in m for m in messages), f"第二阶段应标明阶段名：{messages}"


def test_resolve_output_path_uses_config_template(settings):
    recorder = rec.ScreenRecorder(settings)
    settings.record.filename_template = "录制_{date}_{time}"
    path = recorder.resolve_output_path(rec.RecordingOptions(format="mp4"))
    assert path.parent == settings.record_dir
    assert path.name.startswith("录制_") and path.suffix == ".mp4"
    path.write_bytes(b"x")
    again = recorder.resolve_output_path(rec.RecordingOptions(format="mp4"))
    assert again != path, "重名必须自动加序号"


# --------------------------------------------------------------------------- #
# 5. 界面（offscreen）
# --------------------------------------------------------------------------- #
def test_recording_bar_api(qapp):
    bar = record_ui.RecordingBar(DARK)
    events: list[str] = []
    bar.stop_requested.connect(lambda: events.append("stop"))
    bar.pause_requested.connect(lambda: events.append("pause"))
    bar.resume_requested.connect(lambda: events.append("resume"))

    bar.set_text("录制中 · 1920×1080 · 30fps")
    bar.set_muted_note("系统音 + 麦克风")
    bar.set_elapsed(65)
    assert bar.title_label.text().startswith("录制中")
    assert bar.time_label.text() == "01:05"
    assert bar.note_label.text() == "系统音 + 麦克风"
    assert bar.note_label.isHidden() is False

    bar.pause_button.click()
    assert events == ["pause"]
    bar.set_paused(True)
    assert bar.is_paused() is True
    bar.pause_button.click()
    assert events == ["pause", "resume"]
    bar.stop_button.click()
    assert events == ["pause", "resume", "stop"]

    bar.set_busy(True)
    bar.stop_button.click()
    assert events == ["pause", "resume", "stop"], "收尾阶段按钮应被禁用"
    bar.set_busy(False)

    bar.set_muted_note("")
    assert bar.note_label.isHidden() is True

    pixmap = bar.grab()  # 覆盖 paintEvent
    assert pixmap.width() > 100 and pixmap.height() == record_ui.RecordingBar.HEIGHT


def test_recording_bar_is_draggable(qapp):
    bar = record_ui.RecordingBar(DARK)
    bar.move(100, 100)

    class _Event:
        def __init__(self, x: int, y: int, *, buttons=Qt.MouseButton.LeftButton) -> None:
            self._point = QPointF(x, y)
            self._buttons = buttons

        def globalPosition(self):  # noqa: N802
            return self._point

        def button(self):  # noqa: N802
            return Qt.MouseButton.LeftButton

        def buttons(self):  # noqa: N802
            return self._buttons

        def accept(self) -> None:
            pass

    bar.mousePressEvent(_Event(160, 130))
    bar.mouseMoveEvent(_Event(260, 230))
    assert (bar.pos().x(), bar.pos().y()) == (200, 200)

    bar.mouseReleaseEvent(_Event(260, 230))
    bar.mouseMoveEvent(_Event(400, 400))
    assert (bar.pos().x(), bar.pos().y()) == (200, 200), "松开鼠标后不应继续拖动"


def test_region_border_overlay_is_click_through(qapp):
    overlay = record_ui.RegionBorderOverlay(DARK, (100, 100, 640, 480), color="#FF453A")
    flags = overlay.windowFlags()
    assert flags & Qt.WindowType.WindowTransparentForInput
    assert flags & Qt.WindowType.WindowStaysOnTopHint
    # X11 真机教训：托管窗口 + 立即 raise_() 会让窗口一直处于未映射状态，
    # 因此浮层必须用 override-redirect（与截图工具条同一策略）。
    assert flags & Qt.WindowType.BypassWindowManagerHint
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    inner = overlay.geometry()
    assert inner.width() > 640 and inner.height() > 480, "边框画在录制区域之外，不污染画面"
    overlay.update_rect((0, 0, 320, 240))
    assert overlay.geometry().width() < inner.width()
    overlay.set_color("#00FF00")
    assert overlay.grab().width() == overlay.width()


def test_overlays_use_override_redirect_windows(qapp):
    """回归：两个浮层都必须绕过窗口管理器，且不抢焦点。"""
    bar = record_ui.RecordingBar(DARK)
    overlay = record_ui.RegionBorderOverlay(DARK, (0, 0, 320, 240))
    for widget in (bar, overlay):
        flags = widget.windowFlags()
        assert flags & Qt.WindowType.BypassWindowManagerHint
        assert flags & Qt.WindowType.WindowStaysOnTopHint
        assert flags & Qt.WindowType.FramelessWindowHint
        assert widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert widget.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert bar.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput


def test_controller_start_stop_flow(settings, tmp_path, qapp):
    """控制器：启动 → 显示控制条/边框 → 停止 → 复制路径 + finished。"""
    settings.record.countdown = 0
    settings.record.copy_path_after_stop = True
    controller = record_ui.RecordingController(settings, DARK)
    finished: list[str] = []
    failures: list[str] = []
    controller.finished.connect(finished.append)
    controller.failed.connect(failures.append)

    fake = _FakeProc(auto_output=True)

    with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
        controller.start_region((0, 0, 640, 480))
        out = controller._recorder._output if controller._recorder else None
        assert controller.is_active() is True
        assert controller._bar is not None and controller._border is not None
        assert "640×480" in controller._bar.title_label.text()
        assert controller._bar.note_label.text() == "无声音"
        controller.stop()

    assert failures == []
    assert out is not None and out.exists()
    assert finished == [str(out)]
    assert controller.is_active() is False
    assert controller._bar is None and controller._border is None
    assert QApplication.clipboard().text() == str(out)


def test_controller_countdown_can_be_cancelled(settings, qapp):
    """倒计时期间按停止 = 取消：不开 ffmpeg、发空路径。"""
    settings.record.countdown = 3
    controller = record_ui.RecordingController(settings, DARK)
    finished: list[str] = []
    controller.finished.connect(finished.append)

    def _boom(*args, **kwargs):
        raise AssertionError("倒计时被取消时不应启动 ffmpeg")

    with mock.patch("subprocess.Popen", side_effect=_boom):
        controller.start_region((0, 0, 640, 480))
        assert controller.is_active() is True
        assert controller._countdown is not None
        controller.stop()

    assert finished == [""], "取消应发空路径"
    assert controller.is_active() is False


def test_controller_rejects_tiny_region(settings, qapp):
    controller = record_ui.RecordingController(settings, DARK)
    failures: list[str] = []
    controller.failed.connect(failures.append)
    controller.start_region((0, 0, 3, 3))
    assert failures and "太小" in failures[0]
    assert controller.is_active() is False


def test_controller_fullscreen_uses_virtual_rect(settings, qapp, monkeypatch):
    class _FakeManager:
        virtual_rect = (0, 0, 2560, 1440)
        monitors: list = []

    monkeypatch.setattr(record_ui, "CaptureManager", lambda *a, **k: _FakeManager())
    record_ui.reset_screen_cache()
    settings.record.countdown = 0
    controller = record_ui.RecordingController(settings, DARK)
    fake = _FakeProc(auto_output=True)
    try:
        with mock.patch("subprocess.Popen", side_effect=popen_side_effect(fake)):
            controller.start_fullscreen()
            assert controller._rect == (0, 0, 2560, 1440)
            assert "2560×1440" in controller._bar.title_label.text()
            controller.stop()
    finally:
        record_ui.reset_screen_cache()


def test_controller_reports_failed_start(settings, qapp, monkeypatch):
    """启动失败（缺 ffmpeg）→ failed 信号 + 浮层全部撤掉。"""
    monkeypatch.setattr(rec.platform_mod, "has_command", lambda name: False)
    settings.record.countdown = 0
    controller = record_ui.RecordingController(settings, DARK)
    failures: list[str] = []
    controller.failed.connect(failures.append)

    controller.start_region((0, 0, 640, 480))
    assert failures and "未检测到 ffmpeg" in failures[0]
    assert controller.is_active() is False
    assert controller._bar is None


def test_native_to_logical_maps_scaled_monitor(monkeypatch):
    class _Monitor:
        x, y, width, height = 2560, 0, 2560, 1440
        logical_x, logical_y, logical_width, logical_height = 2560, 0, 1280, 720
        scale = 2.0

    monkeypatch.setattr(record_ui, "_MONITORS", [_Monitor()])
    rect = record_ui.native_to_logical(2660, 100, 640, 480)
    assert (rect.x(), rect.y(), rect.width(), rect.height()) == (2610, 50, 320, 240)
    record_ui.reset_screen_cache()


# --------------------------------------------------------------------------- #
# 6. 真机冒烟：真的录 2 秒并用 ffprobe 校验
# --------------------------------------------------------------------------- #
@pytest.mark.gui
def test_real_region_recording_smoke(settings, tmp_path, qapp):
    """真实录制 2 秒 640×480，用 ffprobe 校验分辨率 / 时长 / 编码。"""
    if not os.environ.get("DISPLAY"):
        pytest.skip("无 DISPLAY，跳过真实录制冒烟测试")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("缺少 ffmpeg / ffprobe")

    settings.record.countdown = 0
    settings.record.copy_path_after_stop = False
    recorder = rec.ScreenRecorder(settings)
    seen = collect(recorder)
    out = tmp_path / "smoke.mp4"
    options = rec.RecordingOptions(rect=(0, 0, 640, 480), fps=15, format="mp4", output_path=out)

    if not recorder.start(options):
        message = seen["failed"][0] if seen["failed"] else "未知原因"
        if "无法连接 X11 显示" in message:
            pytest.skip(f"X11 显示不可用：{message}")
        pytest.fail(f"真实录制启动失败：{message}")

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    recorder.stop()

    deadline = time.monotonic() + 20.0
    while recorder.is_recording() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)

    assert seen["stopped"], f"录制未正常结束：{seen['failed']}"
    assert out.exists() and out.stat().st_size > 0

    probe = subprocess.run(
        ["ffprobe", "-v", "error",
         "-show_entries", "format=duration,size",
         "-show_entries", "stream=width,height,codec_name,codec_type",
         "-of", "json", str(out)],
        capture_output=True, text=True, check=False,
    )
    info = json.loads(probe.stdout or "{}")
    video = next(s for s in info.get("streams", []) if s.get("codec_type") == "video")
    duration = float(info["format"]["duration"])
    assert (video["width"], video["height"]) == (640, 480)
    assert video["codec_name"] == "h264"
    assert 2.5 <= duration <= 4.5, f"时长异常：{duration}"


# --------------------------------------------------------------------------- #
# 6. 画质档位与 GIF 画质管线（2026-10 文字发糊修复）
# --------------------------------------------------------------------------- #
def test_quality_preset_expands_into_options():
    """画质档位在 from_config 里展开成真实参数；未知档位回退 balanced。"""
    from snapforge.core.config import RecordConfig

    config = RecordConfig()
    options = rec.RecordingOptions.from_config(config)
    assert (options.crf, options.preset) == (20, "veryfast"), "balanced 档默认参数"

    config.quality_preset = "text"
    options = rec.RecordingOptions.from_config(config)
    assert options.crf == 18 and options.preset == "medium"
    assert options.gif_width == 0, "高清文字档必须保持原始尺寸"

    config.quality_preset = "compact"
    options = rec.RecordingOptions.from_config(config)
    assert options.crf == 26 and options.gif_width == 960 and options.gif_fps == 12

    config.quality_preset = "一年前配置里残留的脏值"
    options = rec.RecordingOptions.from_config(config)
    assert options.crf == 20, "未知档位按 balanced 处理，绝不抛异常"


def test_quality_preset_custom_keeps_user_settings():
    """custom 档不覆盖任何细项 —— 设置里改的 GIF 帧率/宽度必须原样生效。

    用户反馈：在设置里改了录屏 fps，实际录出来还是默认 15fps。根因是
    档位展开无条件覆盖 gif_fps，手动细项形同虚设；custom 档就是逃生门。
    """
    from snapforge.core.config import RecordConfig

    config = RecordConfig(quality_preset="custom", crf=23, preset="slow",
                          gif_fps=30, gif_width=1280)
    assert rec.apply_quality_preset(config) == {}, "custom 档不应返回任何覆盖项"
    options = rec.RecordingOptions.from_config(config)
    assert (options.crf, options.preset, options.gif_fps, options.gif_width) == \
        (23, "slow", 30, 1280)


def test_gif_intermediate_stream_keeps_text_quality(settings, tmp_path, no_nvenc, no_gifski):
    """GIF 中间流是 GIF 画质的上限：yuv444p + crf18，不能再用 ultrafast 糊它。"""
    recorder = rec.ScreenRecorder(settings)
    created: list[list[str]] = []
    capture = _FakeProc()

    def factory(cmd, **kwargs):  # type: ignore[no-untyped-def]
        created.append(list(cmd))
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"product")
        return capture if len(created) == 1 else _FakeProc(exit_on_start=True)

    with mock.patch("subprocess.Popen", side_effect=factory):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 640, 480), format="gif", output_path=tmp_path / "a.gif"))
        recorder.stop()
        recorder._poll_wait()
        recorder._poll_wait()

    assert value_of(created[0], "-crf") == "18"
    assert value_of(created[0], "-pix_fmt") == "yuv444p", \
        "yuv420p 在转 GIF 前就把文字彩色边缘的色度砍半"
    assert value_of(created[0], "-preset") == "medium"


def test_gif_dither_uses_fine_bayer(tmp_path):
    """抖动用 bayer_scale=5 细点阵：scale=3 的粗点阵糊小字，floyd 慢 2.4 倍。

    依据 2026-10 A/B 实测：合成文字卡上 scale=5 与 floyd_steinberg 文字锐度
    肉眼无差，paletteuse 却快 2.4 倍（8.2s 素材 9.6s vs 23.1s）。
    """
    from snapforge.core.recorder import GIF_DITHER

    assert GIF_DITHER == "bayer:bayer_scale=5"
    options = rec.RecordingOptions(
        rect=(0, 0, 1280, 720), output_path=tmp_path / "a.gif", format="gif")
    cmd = rec.ScreenRecorder.build_command(options)
    rule = value_of(cmd, "-vf")
    assert "dither=bayer:bayer_scale=5" in rule
    assert "bayer_scale=3" not in rule, "scale=3 的粗点阵会糊小字号"
    assert "diff_mode=rectangle" in rule, "只重画变化区域，静止文字不再被抖动点重涂"

    palette = tmp_path / "p.png"
    second = rec.ScreenRecorder.build_gif_encode_command(
        tmp_path / "src.mkv", palette, tmp_path / "a.gif", options,
        source_matches_fps=False)
    assert "dither=bayer:bayer_scale=5" in value_of(second, "-filter_complex")


def test_gif_width_zero_means_native_resolution(tmp_path):
    """gif_width=0（新默认）→ 不缩放；正数仍缩放且永不放大。"""
    options = rec.RecordingOptions(
        rect=(0, 0, 1920, 1080), output_path=tmp_path / "a.gif", format="gif",
        gif_width=0)
    cmd = rec.ScreenRecorder.build_command(options)
    assert "scale=" not in value_of(cmd, "-vf").split("paletteuse")[0], \
        "0 = 原始尺寸，缩小是文字发糊第一原因（量化参数里的 bayer_scale 不算缩放）"

    options = rec.RecordingOptions(
        rect=(0, 0, 400, 300), output_path=tmp_path / "b.gif", format="gif",
        gif_width=800)
    cmd = rec.ScreenRecorder.build_command(options)
    assert "scale=400:-1" in value_of(cmd, "-vf"), "宽度大于录制区域时不放大"


def test_two_pass_encode_drops_redundant_fps_filter(tmp_path):
    """录制流程的中间流已是 gif_fps：第二遍不再挂 fps 滤镜（实测白耗 ~0.7s）。"""
    options = rec.RecordingOptions(output_path=tmp_path / "a.gif", format="gif",
                                   gif_fps=15)
    palette = tmp_path / "p.png"
    staged = rec.ScreenRecorder.build_gif_encode_command(
        tmp_path / "src.mkv", palette, tmp_path / "a.gif", options)
    graph = value_of(staged, "-filter_complex")
    assert not graph.startswith("fps="), "中间流帧率已对齐，fps 滤镜是纯开销"
    assert "[0:v][1:v]paletteuse=" in graph

    offline = rec.ScreenRecorder.build_gif_encode_command(
        tmp_path / "src.mkv", palette, tmp_path / "a.gif", options,
        source_matches_fps=False)
    assert value_of(offline, "-filter_complex").startswith("fps="), \
        "离线转换未知视频仍保留 fps 兜底"


def test_intermediate_prefers_nvenc_when_available(settings, tmp_path):
    """NVENC 探测可用 → GIF 中间流用硬件编码；不可用 → 回退 libx264。"""
    recorder = rec.ScreenRecorder(settings)
    rec.set_nvenc_intermediate("h264_nvenc")
    try:
        options = rec.RecordingOptions(rect=(0, 0, 640, 480), format="gif",
                                       output_path=tmp_path / "a.gif")
        cmd = recorder.build_command(replace(options, output_path=rec._temp_work_path("rec", ".mkv"),
                                             format="mkv", audio_source="none",
                                             encoder=rec._nvenc_intermediate_codec() or "libx264",
                                             preset="medium", crf=18, pix_fmt="yuv444p",
                                             extra_args=""))
        assert value_of(cmd, "-c:v") == "h264_nvenc"

        rec.set_nvenc_intermediate("")
        cmd = recorder.build_command(replace(options, output_path=rec._temp_work_path("rec", ".mkv"),
                                             format="mkv", audio_source="none",
                                             encoder=rec._nvenc_intermediate_codec() or "libx264",
                                             preset="medium", crf=18, pix_fmt="yuv444p",
                                             extra_args=""))
        assert value_of(cmd, "-c:v") == "libx264"
    finally:
        rec.set_nvenc_intermediate(None)


@pytest.fixture
def no_nvenc(monkeypatch):
    """钉死 NVENC 探测结果为空：让中间流编码器选择在本机变得确定。"""
    monkeypatch.setattr(rec, "_NVENC_INTERMEDIATE", "")
    yield
    rec.set_nvenc_intermediate(None)


@pytest.fixture
def no_gifski(monkeypatch):
    """钉死 gifski 探测为空：让 GIF 收尾管线选择在本机变得确定。"""
    monkeypatch.setattr(rec, "has_gifski", lambda: False)


def test_gif_finalize_selects_gifski_when_available(settings, tmp_path, no_nvenc,
                                                    monkeypatch):
    """gifski 在场且素材短 → 收尾换成 y4m 抽取 + gifski 两阶段；超长回退两遍法。"""
    monkeypatch.setattr(rec, "has_gifski", lambda: True)
    monkeypatch.setattr(rec, "gifski_path", lambda: "/usr/bin/fake-gifski")
    recorder = rec.ScreenRecorder(settings)
    out = tmp_path / "anim.gif"
    created: list[list[str]] = []

    def factory(cmd, **kwargs):  # type: ignore[no-untyped-def]
        created.append(list(cmd))
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(b"product")
        if "-o" in cmd:  # gifski 阶段产物在 -o 参数
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"gif")
        # 每轮录制都用全新的 capture 替身（复用已退出的实例会被启动探活判死）
        return _FakeProc() if len(created) == 1 else _FakeProc(exit_on_start=True)

    with mock.patch("subprocess.Popen", side_effect=factory):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), format="gif", gif_fps=15, output_path=out))
        recorder._accumulated = 8.0
        recorder.stop()
        recorder._poll_wait()
        recorder._poll_wait()

    assert len(created) == 3
    assert "yuv4mpegpipe" in created[1], "第一阶段：中间流抽 4:4:4 y4m（色度不丢）"
    assert created[2][0] == "/usr/bin/fake-gifski"
    assert "--fps" in created[2] and value_of(created[2], "--fps") == "15"
    y4m_path = Path(created[1][-1])
    assert y4m_path.suffix == ".y4m"
    assert not y4m_path.exists(), "y4m 中转文件用完即删"
    assert not Path(created[0][-1]).exists(), "中间 MKV 用完必须删除"

    # 超长素材回退两遍法（gifski 内存随时长线性）
    created.clear()
    with mock.patch("subprocess.Popen", side_effect=factory):
        assert start_recording(recorder, rec.RecordingOptions(
            rect=(0, 0, 320, 240), format="gif", gif_fps=15, output_path=out))
        recorder._accumulated = 40.0
        recorder.stop()
        recorder._poll_wait()
        recorder._poll_wait()
    assert "palettegen" in value_of(created[1], "-vf"), "40s > 30s 门控 → 两遍法"


def test_codec_args_pix_fmt_is_configurable(tmp_path):
    """pix_fmt 透传到各软件编码器（VAAPI 走硬件格式，不受影响）。"""
    for encoder in ("libx264", "libx265"):
        options = rec.RecordingOptions(rect=(0, 0, 640, 480),
                                       output_path=tmp_path / "a.mp4",
                                       encoder=encoder, pix_fmt="yuv444p")
        cmd = rec.ScreenRecorder.build_command(options)
        assert value_of(cmd, "-pix_fmt") == "yuv444p"
        assert value_of(cmd, "-c:v") == encoder


if __name__ == "__main__":  # pragma: no cover
    sys.exit(pytest.main([__file__, "-q"]))
