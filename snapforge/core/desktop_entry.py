"""把桌面项与图标装进当前用户的 XDG 目录（任务栏图标 / 应用菜单 / 开机自启都要用它）.

为什么不依赖安装脚本：从源码目录直接 `python3 -m snapforge` 运行时，系统里没有
`snapforge.desktop`，KDE/GNOME 就找不到图标 → 任务栏显示成默认的问号图标。
本模块提供幂等的自助安装，`snapforge --install-desktop` 即可修复。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .log import get_logger

log = get_logger(__name__)

__all__ = ["install_desktop_entry", "is_desktop_entry_installed", "desktop_entry_path"]

_ENTRY = """[Desktop Entry]
Type=Application
Version=1.0
Name=SnapForge
Name[zh_CN]=闪构 SnapForge
GenericName=Screenshot & Annotation Tool
GenericName[zh_CN]=截图标注工具
Comment=Free and open-source screenshot, annotation, pin, recording and OCR suite
Comment[zh_CN]=免费开源的截图 · 标注 · 贴图 · 录屏 · 取字一体化工具
Exec={command}
TryExec={executable}
Icon={icon}
Terminal=false
Categories=Graphics;Qt;
Keywords=SnapForge;snapforge;snap;shot;screenshot;screen;capture;annotate;record;recorder;ocr;pin;sticker;闪构;截图;截屏;抓屏;标注;录屏;录视频;贴图;取字;文字识别;长截图;滚动截图;
StartupNotify=true
StartupWMClass=SnapForge
Actions=CaptureRegion;CaptureFullscreen;RecordRegion;OcrRegion;Library;Settings;

[Desktop Action CaptureRegion]
Name=区域截图
Exec={command} capture --mode region

[Desktop Action CaptureFullscreen]
Name=全屏截图
Exec={command} capture --mode full

[Desktop Action RecordRegion]
Name=区域录屏
Exec={command} record --pick-region

[Desktop Action OcrRegion]
Name=屏幕取字 (OCR)
Exec={command} ocr --pick-region

[Desktop Action Library]
Name=截图库
Exec={command} --show

[Desktop Action Settings]
Name=设置
Exec={command} --show --settings
"""

_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))


def desktop_entry_path() -> Path:
    return _data_home() / "applications" / "snapforge.desktop"


def is_desktop_entry_installed() -> bool:
    if not desktop_entry_path().exists():
        return False
    return any((_data_home() / "icons" / "hicolor" / f"{size}x{size}" / "apps"
                / "snapforge.png").exists() for size in _SIZES)


def _launch_command() -> tuple[str, str]:
    """返回 (Exec 命令, TryExec 可执行文件)。"""
    executable = shutil.which("snapforge")
    if executable:
        return f"{executable} %U", executable
    return f"{sys.executable} -m snapforge", sys.executable


def install_desktop_entry(*, verbose: bool = True) -> bool:
    """写入 .desktop 与各尺寸图标，并刷新桌面/图标缓存。返回是否成功。"""
    from ..ui import icons

    data_home = _data_home()
    entry_path = desktop_entry_path()
    command, executable = _launch_command()
    icon_path = data_home / "icons" / "hicolor" / "256x256" / "apps" / "snapforge.png"
    try:
        entry_path.parent.mkdir(parents=True, exist_ok=True)
        icon_path.parent.mkdir(parents=True, exist_ok=True)
        icons.app_icon().pixmap(256, 256).save(str(icon_path), "PNG")
        entry_path.write_text(
            _ENTRY.format(command=command, executable=executable, icon=icon_path),
            encoding="utf-8")
        os.chmod(entry_path, 0o644)

        written = 0
        for size in _SIZES:
            pixmap = icons.app_icon().pixmap(size, size)
            for suffix, scale in (("", 1), ("@2", 2)):
                target = (data_home / "icons" / "hicolor" / f"{size}x{size}{suffix}"
                          / "apps" / "snapforge.png")
                target.parent.mkdir(parents=True, exist_ok=True)
                hi = icons.app_icon().pixmap(size * scale, size * scale)
                if hi.save(str(target), "PNG"):
                    written += 1
        if verbose:
            print(f"已写入桌面项：{entry_path}")
            print(f"已写入图标：{written} 个文件（{len(_SIZES)} 种尺寸 × 1x/2x）")
    except OSError as exc:
        log.warning("安装桌面项失败：%s", exc)
        print(f"安装失败：{exc}", file=sys.stderr)
        return False

    cache = Path.home() / ".cache" / "icon-cache.kcache"
    try:
        if cache.exists():
            cache.unlink()
            if verbose:
                print("已清除 KDE 图标缓存（icon-cache.kcache）")
    except OSError:
        pass

    for command_line in (["update-desktop-database", str(entry_path.parent)],
                         ["gtk-update-icon-cache", "-f", "-t",
                          str(data_home / "icons" / "hicolor")],
                         ["kbuildsycoca6", "--noincremental"],
                         ["kbuildsycoca5", "--noincremental"]):
        if shutil.which(command_line[0]):
            try:
                subprocess.run(command_line, capture_output=True, timeout=25, check=False)
            except (OSError, subprocess.SubprocessError):
                pass
    if verbose:
        print("已刷新桌面与图标缓存。若任务栏仍显示旧图标，注销一次或重启任务栏即可。")
    return True
