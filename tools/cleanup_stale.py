"""清理遗留的测试进程（按 cmdline 关键字匹配，排除自身与父进程）。

单独放成文件是为了避免在 bash 命令行里出现关键字导致误杀当前 shell。
"""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

KEYWORDS = (
    "t_hotkey", "dev_capture.py", "t_editor", "t_scroll_target", "t_scroll_run",
    "t_scroll_probe", "t_shift", "scroll_target_window", "t_pix", "acceptance_test",
)
SELF = {os.getpid(), os.getppid()}


def main() -> int:
    killed = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid in SELF:
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                "utf-8", "replace")
        except OSError:
            continue
        if not cmdline or "python" not in cmdline:
            continue
        if any(keyword in cmdline for keyword in KEYWORDS):
            try:
                os.kill(pid, signal.SIGKILL)
                killed.append((pid, cmdline[:90]))
            except OSError:
                pass
    for pid, cmdline in killed:
        print(f"killed {pid}: {cmdline}")
    print(f"共清理 {len(killed)} 个进程")
    return 0


if __name__ == "__main__":
    sys.exit(main())
