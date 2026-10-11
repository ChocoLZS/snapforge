#!/usr/bin/env python3
"""复现 #5：历史截图右键「在编辑器中打开」无效果.

用法::

    DISPLAY=:0 python3 tools/repro_issue5.py

脚本会：
1. 建一个真实的 QApplication + SnapForgeApp 控制器（不启用托盘/热键监听干扰）；
2. 往历史库里塞一张真实图片；
3. 打开截图库窗口，调用它自己的 ``_open_editor_for``（右键菜单走的就是这条路径）；
4. 检查 ``controller.editor_windows`` 与真实 X11 窗口是否出现。
"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


def make_image(w: int = 640, h: int = 400) -> QImage:
    image = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor("#123456"))
    painter = QPainter(image)
    painter.setPen(QColor("#FFCC00"))
    painter.drawText(40, 80, "SnapForge repro")
    painter.end()
    return image


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("snapforge")

    from snapforge.app import SnapForgeApp

    controller = SnapForgeApp(app)
    # 关掉与本次复现无关的东西，避免它们抢焦点/弹窗
    if controller.tray is not None:
        controller.tray.hide()

    image = make_image()
    item = controller.history.add(image, kind="region", action="copy",
                                  save_file=True, thumbnail_width=320)
    print(f"[1] 历史写入: id={item.id} path={item.path!r} exists={item.exists}")
    assert item is not None, "history.add 返回 None"

    from snapforge.ui.library import LibraryWindow

    library = LibraryWindow(controller.settings, controller.theme, controller.history,
                            controller=controller)
    controller.library = library
    library.show()
    app.processEvents()

    reloaded = next((e for e in library._items if e.id == item.id), None)
    print(f"[2] 列表里找到该条目: {reloaded is not None}")
    if reloaded is None:
        print("    !! refresh() 没有把刚写入的记录列出来")
        return 2
    print(f"[3] load_image() 有效: {not reloaded.load_image().isNull()}"
          f" ({reloaded.load_image().width()}x{reloaded.load_image().height()})")

    errors: list[str] = []
    original_hook = sys.excepthook

    def hook(exc_type, exc, tb):  # type: ignore[no-untyped-def]
        errors.append("".join(traceback.format_exception(exc_type, exc, tb)))
        original_hook(exc_type, exc, tb)

    sys.excepthook = hook

    print("[4] 调用 _open_editor_for() …")
    try:
        library._open_editor_for(reloaded)
    except Exception:  # noqa: BLE001
        errors.append(traceback.format_exc())
    app.processEvents()

    print(f"[5] controller.editor_windows 数量: {len(controller.editor_windows)}")
    for window in controller.editor_windows:
        print(f"    - title={window.windowTitle()!r} visible={window.isVisible()}"
              f" winId={int(window.winId())}")
    print(f"[6] 捕获到的异常: {len(errors)}")
    for text in errors:
        print(text)

    if not controller.editor_windows:
        print("\n>>> 复现成功：编辑器窗口根本没有被创建")
        return 1
    if not controller.editor_windows[0].isVisible():
        print("\n>>> 复现成功：编辑器被创建了但不可见")
        return 1
    print("\n>>> 未能复现，编辑器已正常打开")
    QTimer.singleShot(300, app.quit)
    app.exec()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
