"""轻量日志：控制台 + 滚动文件，供 GUI 与 CLI 共用。"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys

from .paths import ensure_all, log_dir

__all__ = ["setup_logging", "get_logger"]

_CONFIGURED = False
_FMT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"


def setup_logging(level: str | int | None = None, *, to_file: bool = True) -> logging.Logger:
    """初始化根日志器（幂等；重复调用只更新日志级别）。"""
    global _CONFIGURED
    root = logging.getLogger("snapforge")

    env_level = os.environ.get("SNAPFORGE_LOG", "").upper()
    if level is None:
        level = env_level or "INFO"
    if isinstance(level, str):
        level = getattr(logging, level, logging.INFO)

    if _CONFIGURED:
        root.setLevel(level)
        for handler in root.handlers:
            handler.setLevel(level)
        return root

    root.setLevel(level)
    root.propagate = False

    stream = logging.StreamHandler(stream=sys.stderr)
    stream.setFormatter(logging.Formatter(_FMT))
    stream.setLevel(level)
    root.addHandler(stream)

    if to_file:
        try:
            ensure_all()
            handler = logging.handlers.RotatingFileHandler(
                log_dir() / "snapforge.log",
                maxBytes=2 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter(_FMT))
            handler.setLevel(level)
            root.addHandler(handler)
        except OSError:
            pass

    _CONFIGURED = True
    return root


def get_logger(name: str) -> logging.Logger:
    """获取子日志器，自动挂到 ``snapforge`` 命名空间下。"""
    setup_logging()
    if name.startswith("snapforge"):
        return logging.getLogger(name)
    return logging.getLogger(f"snapforge.{name}")
