"""杀掉正在运行的 SnapForge 实例（排除自身与父进程，避免误杀调用它的 shell）.

单独放成文件：命令行里只出现文件名，不会再出现关键字导致 pkill 自杀。
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

SELF = {os.getpid(), os.getppid()}


def is_snapforge_process(argv: list[str]) -> bool:
    """按 argv 精确判断，避免误伤（例如命令行里出现 "from snapforge" 的脚本）。"""
    if not argv:
        return False
    first = os.path.basename(argv[0])
    if first.startswith("python"):
        # python -m snapforge ...
        return len(argv) >= 3 and argv[1] == "-m" and argv[2] == "snapforge"
    # 安装后的启动器：~/.local/bin/snapforge
    return first in ("snapforge", "snapforge-gui", "snapforge-desktop")


def main() -> int:
    killed = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid in SELF:
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [part for part in raw.decode("utf-8", "replace").split("\0") if part]
        if is_snapforge_process(argv):
            try:
                os.kill(pid, signal.SIGTERM)
                killed.append(pid)
            except OSError:
                pass
    if killed:
        time.sleep(1.5)
        for pid in killed:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    print(f"已停止 {len(killed)} 个实例" + (f"：{killed}" if killed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
