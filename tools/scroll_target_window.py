"""长截图验收用的“目标窗口”：一个可滚动的长文本窗口.

窗口只出现在 ``--screen`` 指定的屏幕上（默认取 SNAPFORGE_SCREEN 或主屏），
并把滚动位置写进窗口标题（``SFPOS=``），便于外部验证滚动是否真的发生。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys

os.environ.setdefault("DISPLAY", ":0")
sys.path.insert(0, str(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PySide6.QtGui import QGuiApplication, QTextCursor  # noqa: E402
from PySide6.QtWidgets import QApplication, QTextEdit  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--screen", default=os.environ.get("SNAPFORGE_SCREEN", ""))
    parser.add_argument("--lines", type=int, default=800)
    parser.add_argument("--offset", type=int, default=200, help="距屏幕左上的 x 偏移")
    parser.add_argument("--top", type=int, default=160, help="距屏幕左上的 y 偏移")
    parser.add_argument("--width", type=int, default=900)
    parser.add_argument("--height", type=int, default=520)
    args = parser.parse_args()

    app = QApplication(sys.argv)
    screen = next((s for s in QGuiApplication.screens() if s.name() == args.screen), None)
    screen = screen or QGuiApplication.primaryScreen()
    assert screen is not None
    geometry = screen.geometry()

    # 内容刻意做成非周期：每行的色块长度、缩进、符号都不同，
    # 避免拼接算法被重复纹理误导（这是真实网页的常见形态）。
    # 用 blake2b 逐行派生（而不是随机数）：逐次运行完全可复现，
    # 又与随机数生成器无涉 —— 这里不是安全用途，只是要"确定性 + 非周期"。
    lines = []
    for index in range(1, args.lines + 1):
        digest = hashlib.blake2b(f"sfrow-{index}".encode(), digest_size=3).digest()
        bar = "█" * (3 + digest[0] % 54)
        pad = " " * (digest[1] % 19)
        symbol = "◆●▲■★"[digest[2] % 5]
        lines.append(f"{index:04d} {bar}{pad}{symbol} 验收行内容 {index * 7919 % 99991:05d}")

    view = QTextEdit()
    view.setStyleSheet("QTextEdit{background:#FFFFFF;color:#111111;font-size:15px;}")
    view.setPlainText("\n".join(lines))
    view.setGeometry(geometry.x() + args.offset, geometry.y() + args.top,
                     args.width, args.height)
    view.show()
    view.raise_()
    view.activateWindow()
    view.setFocus()
    view.moveCursor(QTextCursor.MoveOperation.Start)
    bar = view.verticalScrollBar()
    bar.valueChanged.connect(lambda value: view.setWindowTitle(f"SFPOS={value}"))
    view.setWindowTitle("SFPOS=0")
    print(f"目标窗口就绪：{screen.name()} 区域="
          f"({geometry.x()+args.offset},{geometry.y()+args.top},{args.width},{args.height})",
          flush=True)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
