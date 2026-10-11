#!/usr/bin/env python3
"""滚动预检：确认 XTest 滚轮真的送达了目标窗口.

为什么需要这一步（实测教训）：窗口管理器的焦点策略（KWin 的防抢焦点）
会让 XTest 合成的滚轮事件落到别的窗口上 —— 此时长截图只会拼到静止画面，
失败原因与拼接算法无关，却极难排查。

scroll_target_window.py 把垂直滚动条的值写进窗口标题（``SFPOS=<value>``），
所以「标题变没变」就是「滚轮有没有生效」的客观判据。本模块:

1. 找到目标窗口 id（xdotool）；
2. 用 wmctrl 强制激活（Qt 的 ``activateWindow`` 会被 KWin 拒绝）；
3. 调用方提供的 ``scroll_fn`` 试滚一次，读标题确认变化，失败重试。

xdotool / wmctrl 缺席时返回 ``skipped``（预检能力不可用 ≠ 环境异常）。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from typing import Callable

__all__ = ["PreflightResult", "ensure_scroll_delivered"]

#: 窗口 id 只接受纯数字（xdotool 输出直接进命令参数，先校验再使用）
_WID_RE = re.compile(r"^\d+$")


class PreflightResult:
    """预检结论。``delivered`` 才代表滚轮确认送达；``skipped`` 是能力缺失。"""

    def __init__(self, delivered: bool, skipped: bool, message: str) -> None:
        self.delivered = delivered
        self.skipped = skipped
        self.message = message

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"PreflightResult(delivered={self.delivered}, skipped={self.skipped}, {self.message!r})"


def ensure_scroll_delivered(
    scroll_fn: Callable[[int, int, int, str], None],
    center: tuple[int, int],
    *,
    window_hint: str = "^SFPOS=",
    clicks: int = 2,
    attempts: int = 5,
) -> PreflightResult:
    """激活目标窗口并试滚一次，确认滚动条真的动了。

    ``scroll_fn(x, y, clicks, direction)`` 是调用方的滚轮注入函数
    （e2e 里就是 ``X11.scroll``，与生产路径完全相同）。
    """
    if shutil.which("xdotool") is None:
        return PreflightResult(False, True, "xdotool 不可用，跳过预检")
    have_wmctrl = shutil.which("wmctrl") is not None

    found = subprocess.run(
        ["xdotool", "search", "--name", window_hint],
        capture_output=True, text=True).stdout.split()
    wid = ""
    for candidate in reversed(found):
        if _WID_RE.match(candidate):
            wid = candidate
            break
    if not wid:
        return PreflightResult(False, False, "找不到目标窗口")

    def _title() -> str:
        return subprocess.run(
            ["xdotool", "getwindowname", wid],
            capture_output=True, text=True).stdout.strip()

    for attempt in range(max(1, attempts)):
        if have_wmctrl:
            subprocess.run(["wmctrl", "-i", "-a", wid], capture_output=True)
        time.sleep(0.3)
        # direction 必须按关键字传：X11.scroll 的签名是
        # scroll(x, y, clicks, *, direction)（与生产调用方式一致）
        scroll_fn(center[0], center[1], clicks, direction="down")
        time.sleep(0.5)
        title = _title()
        if title.startswith("SFPOS=") and title != "SFPOS=0":
            return PreflightResult(True, False,
                                   f"滚轮已送达（{title}，第 {attempt + 1} 次）")
    return PreflightResult(False, False, f"滚轮未送达（{_title()!r}）")


def window_geometry(window_hint: str = "^SFPOS=") -> tuple[int, int] | None:
    """返回目标窗口的原生坐标 ``(x, y)``（取不到时 ``None``）。"""
    if shutil.which("xdotool") is None:
        return None
    found = subprocess.run(
        ["xdotool", "search", "--name", window_hint],
        capture_output=True, text=True).stdout.split()
    wid = ""
    for candidate in reversed(found):
        if _WID_RE.match(candidate):
            wid = candidate
            break
    if not wid:
        return None
    text = subprocess.run(
        ["xdotool", "getwindowgeometry", "--shell", wid],
        capture_output=True, text=True).stdout
    values: dict[str, int] = {}
    for item in text.split():
        if "=" in item:
            key, value = item.split("=", 1)
            if key in ("X", "Y") and re.match(r"^-?\d+$", value):
                values[key] = int(value)
    if "X" in values and "Y" in values:
        return values["X"], values["Y"]
    return None
