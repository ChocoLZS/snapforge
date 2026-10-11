"""统一的路径与目录管理（XDG 规范）.

所有需要落盘的位置都集中在这里，方便测试时通过 ``SNAPFORGE_HOME`` 环境变量
整体重定向（测试与 CI 依赖该能力）。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .. import __app_id__

__all__ = [
    "home_override",
    "config_dir",
    "data_dir",
    "cache_dir",
    "runtime_dir",
    "state_dir",
    "log_dir",
    "shots_dir",
    "pictures_dir",
    "ensure_all",
    "expand_user_path",
    "unique_path",
]


def home_override() -> Path | None:
    """测试/便携模式：``SNAPFORGE_HOME`` 存在时所有目录都收敛到该前缀下。"""
    raw = os.environ.get("SNAPFORGE_HOME", "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def _xdg(env: str, default: str) -> Path:
    override = home_override()
    if override is not None:
        # <home>/config, <home>/data, ...
        return override / env.split("_")[1].lower()
    raw = os.environ.get(env, "").strip()
    base = Path(raw).expanduser() if raw else Path.home() / default
    return base / __app_id__


def config_dir() -> Path:
    """配置文件目录：``~/.config/snapforge``"""
    return _xdg("XDG_CONFIG_HOME", ".config")


def data_dir() -> Path:
    """持久数据目录（历史库、贴图存档）：``~/.local/share/snapforge``"""
    return _xdg("XDG_DATA_HOME", ".local/share")


def cache_dir() -> Path:
    """可丢弃缓存（缩略图、临时拼接帧）：``~/.cache/snapforge``"""
    return _xdg("XDG_CACHE_HOME", ".cache")


def state_dir() -> Path:
    """运行状态：``~/.local/state/snapforge``"""
    return _xdg("XDG_STATE_HOME", ".local/state")


def runtime_dir() -> Path:
    """单实例 socket 等易失文件。"""
    override = home_override()
    if override is not None:
        return override / "run"
    raw = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    base = Path(raw) if raw else Path("/tmp")  # noqa: S108 - 由 XDG 缺失时的兜底决定
    return base / __app_id__


def log_dir() -> Path:
    return state_dir() / "logs"


def pictures_dir() -> Path:
    """XDG 图片目录（读取 ``~/.config/user-dirs.dirs``），失败回退 ``~/Pictures``。"""
    override = home_override()
    if override is not None:
        return override / "Pictures"
    cfg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "user-dirs.dirs"
    try:
        text = cfg.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return Path.home() / "Pictures"
    match = re.search(r'^XDG_PICTURES_DIR="(.*)"', text, re.MULTILINE)
    if not match:
        return Path.home() / "Pictures"
    raw = match.group(1).replace("$HOME", str(Path.home()))
    return Path(raw).expanduser()


def shots_dir() -> Path:
    """默认截图保存目录：``~/Pictures/SnapForge``"""
    return pictures_dir() / "SnapForge"


def config_path() -> Path:
    """配置文件路径（``SNAPFORGE_HOME`` 可覆盖，便于测试）。"""
    override = home_override()
    if override is not None:
        return override / "config.json"
    return config_dir() / "config.json"


def autostart_path() -> Path:
    """开机自启的 .desktop 文件路径。"""
    override = home_override()
    base = override / "autostart" if override is not None else Path.home() / ".config" / "autostart"
    return base / "snapforge.desktop"


def ensure_all() -> None:
    """创建所有必需目录（幂等）。"""
    for path in (config_dir(), data_dir(), cache_dir(), state_dir(), log_dir(), shots_dir()):
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
    try:
        os.chmod(runtime_dir(), 0o700)
    except OSError:
        pass


def expand_user_path(raw: str) -> Path:
    """展开 ``~``、环境变量，并返回绝对路径。"""
    value = os.path.expandvars(str(raw or "").strip())
    return Path(value).expanduser() if value else shots_dir()


def unique_path(path: Path) -> Path:
    """若目标已存在，追加 ``-1``、``-2`` … 直到不冲突。"""
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    for index in range(1, 10000):
        candidate = parent / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
    return parent / f"{stem}-{os.getpid()}{suffix}"
