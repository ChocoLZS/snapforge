"""剪贴板、通知、文件操作等系统集成小工具. 

剪贴板同时写入 ``image`` / ``text(路径)`` / ``uri-list`` 三种格式，这样粘贴到
聊天工具得到图片、粘贴到终端得到路径、粘贴到文件管理器得到文件——一个动作三种效果。
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from PySide6.QtCore import QByteArray, QMimeData, QUrl
from PySide6.QtGui import QGuiApplication, QImage

from .log import get_logger

log = get_logger(__name__)

__all__ = [
    "set_clipboard_image", "set_clipboard_text", "set_clipboard_files",
    "set_clipboard_media", "clipboard_image", "clipboard_text",
    "notify", "open_path", "open_folder", "play_sound",
]

#: 可以直接作为「图片」写进剪贴板的扩展名
IMAGE_SUFFIXES = frozenset({".gif", ".png", ".jpg", ".jpeg", ".webp", ".bmp"})
#: 可以把整个文件作为附件写进剪贴板的扩展名（录屏产物）
MEDIA_SUFFIXES = IMAGE_SUFFIXES | frozenset({".mp4", ".mkv", ".webm", ".mov", ".avi"})


def _clipboard():  # type: ignore[no-untyped-def]
    return QGuiApplication.clipboard()


def set_clipboard_image(image: QImage, *, path: Path | None = None, text: str | None = None) -> bool:
    """把图片写入剪贴板；若给出 ``path`` 则同时提供文件 URI。"""
    if image.isNull():
        return False
    mime = QMimeData()
    mime.setImageData(image)
    if path is not None:
        mime.setUrls([QUrl.fromLocalFile(str(path))])
        mime.setText(text if text is not None else str(path))
    elif text is not None:
        mime.setText(text)
    try:
        _clipboard().setMimeData(mime)
        return True
    except Exception as exc:  # noqa: BLE001 - 无 X11 剪贴板时不应崩溃
        log.warning("写入剪贴板失败：%s", exc)
        return False


def set_clipboard_text(text: str) -> bool:
    try:
        _clipboard().setText(text)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("写入剪贴板文本失败：%s", exc)
        return False


def set_clipboard_files(paths: list[Path], *, text: str | None = None) -> bool:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    mime.setText(text if text is not None else "\n".join(str(p) for p in paths))
    try:
        _clipboard().setMimeData(mime)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("写入剪贴板文件失败：%s", exc)
        return False


def set_clipboard_media(path: str | Path, *, as_image: bool = True) -> str:
    """把录制/导出产物写进剪贴板，返回可读的产物描述（失败返回空串）。

    「复制到剪贴板」对录屏来说不能只是复制路径 —— 用户真正想要的是**直接粘贴**：

    * ``.gif``：写入 ``image/gif`` 原始字节（保留动画）**并且**写入静态首帧
      （``image/png``），这样不支持动图的程序也能粘贴出一张图；
    * 其它图片：写入解码后的图像；
    * 视频（mp4/mkv/webm…）：不读进内存，只写 ``text/uri-list`` 让聊天工具当附件发送。

    所有情况都会附带文件 URI 与纯文本路径，于是粘贴到文件管理器是文件、粘贴到
    终端是路径 —— 一个动作多种效果。
    """
    target = Path(path)
    if not target.is_file():
        return ""
    suffix = target.suffix.lower()
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(target))])
    mime.setText(str(target))
    kind = "文件"

    if as_image and suffix in IMAGE_SUFFIXES:
        try:
            data = target.read_bytes()
        except OSError as exc:
            log.warning("读取录制产物失败：%s", exc)
            data = b""
        if data:
            if suffix == ".gif":
                # 动图原始数据：Telegram / Slack / 部分浏览器可直接粘贴出动画
                mime.setData("image/gif", QByteArray(data))
            image = QImage()
            if image.loadFromData(data):
                mime.setImageData(image)
                kind = "GIF 动图" if suffix == ".gif" else "图片"

    try:
        _clipboard().setMimeData(mime)
    except Exception as exc:  # noqa: BLE001 - 无 X11 剪贴板时不应崩溃
        log.warning("写入剪贴板失败：%s", exc)
        return ""
    return kind


def clipboard_image() -> QImage:
    try:
        return _clipboard().image()
    except Exception:  # noqa: BLE001
        return QImage()


def clipboard_text() -> str:
    try:
        return _clipboard().text()
    except Exception:  # noqa: BLE001
        return ""


def notify(title: str, body: str = "", *, icon: str = "camera", urgency: str = "normal") -> None:
    """桌面通知：优先 ``notify-send``（在各桌面环境下最可靠），失败则忽略。"""
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(
                ["notify-send", "-a", "SnapForge", "-i", icon, "-u", urgency, title, body],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError as exc:
            log.debug("notify-send 调用失败：%s", exc)
    log.info("通知：%s %s", title, body)


def open_path(path: str | Path) -> bool:
    """用系统默认程序打开文件。"""
    target = Path(path)
    if not target.exists():
        return False
    for command in (["xdg-open", str(target)], ["gio", "open", str(target)]):
        if shutil.which(command[0]):
            try:
                subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except OSError:
                continue
    return False


def open_folder(path: str | Path) -> bool:
    """在文件管理器中定位文件（选中该文件）。"""
    target = Path(path)
    if target.is_file():
        for command in (["xdg-open", str(target.parent)],
                        ["dolphin", "--select", str(target)],
                        ["nautilus", "--select", str(target)]):
            if shutil.which(command[0]):
                try:
                    subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return True
                except OSError:
                    continue
    return open_path(target if target.is_dir() else target.parent)


def play_sound(name: str = "camera-shutter") -> None:
    """播放提示音（可选，失败静默）。"""
    candidates = [
        Path("/usr/share/sounds/freedesktop/stereo") / f"{name}.oga",
        Path("/usr/share/sounds/KDE-Im-Sms.ogg"),
    ]
    player = shutil.which("paplay") or shutil.which("aplay") or shutil.which("ffplay")
    if not player:
        return
    for candidate in candidates:
        if candidate.exists():
            try:
                subprocess.Popen([player, str(candidate)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return
            except OSError:
                continue


def reveal_in_file_manager(path: str | Path) -> None:
    open_folder(path)


def system_env() -> dict[str, str]:
    """返回一份保证有 DISPLAY 的环境变量副本（用于子进程）。"""
    env = dict(os.environ)
    if not env.get("DISPLAY"):
        env["DISPLAY"] = ":0"
    return env
