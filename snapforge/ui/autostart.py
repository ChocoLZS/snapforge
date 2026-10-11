"""开机自启：写入 / 移除 ``~/.config/autostart/snapforge.desktop``.

不依赖任何桌面环境特有的接口，XDG autostart 规范在 KDE / GNOME / XFCE 下通用。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from ..core.log import get_logger
from ..core.paths import autostart_path

log = get_logger(__name__)

__all__ = ["set_autostart", "is_autostart_enabled", "launch_command"]

_DESKTOP_TEMPLATE = """[Desktop Entry]
Type=Application
Version=1.0
Name=SnapForge
Name[zh_CN]=闪构
GenericName=Screenshot Tool
Comment=免费开源的截图 / 标注 / 贴图 / 录屏 / OCR 工具
Exec={command}
Icon={icon}
Terminal=false
Categories=Graphics;Utility;
StartupNotify=false
X-GNOME-Autostart-enabled=true
"""


def launch_command() -> str:
    """返回一条可在桌面环境下启动 SnapForge 的命令。"""
    executable = shutil.which("snapforge")
    if executable:
        return f"{executable} --tray"
    entry = shutil.which("snapforge-desktop") or shutil.which("snapforge-gui")
    if entry:
        return f"{entry} --tray"
    # 退回到模块方式（开发环境）
    return f"{sys.executable} -m snapforge --tray"


def _icon_path() -> str:
    for candidate in (
        Path.home() / ".local/share/icons/hicolor/256x256/apps/snapforge.png",
        Path("/usr/share/icons/hicolor/256x256/apps/snapforge.png"),
        Path("/usr/share/pixmaps/snapforge.png"),
    ):
        if candidate.exists():
            return str(candidate)
    return "snapforge"


def is_autostart_enabled() -> bool:
    return autostart_path().exists()


def set_autostart(enabled: bool) -> bool:
    """启用/禁用开机自启，返回是否成功。"""
    target = autostart_path()
    try:
        if enabled:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                _DESKTOP_TEMPLATE.format(command=launch_command(), icon=_icon_path()),
                encoding="utf-8")
            os.chmod(target, 0o644)
            log.info("已写入开机自启：%s", target)
        elif target.exists():
            target.unlink()
            log.info("已移除开机自启：%s", target)
        return True
    except OSError as exc:
        log.warning("设置开机自启失败：%s", exc)
        return False
