"""``python -m snapforge`` 入口。"""

from __future__ import annotations

import os
import sys

# 让 X11 的 WM_CLASS.res_name 显示为 snapforge 而不是 "__main__.py"：
# Qt 用 argv[0] 的 basename 生成 res_name，而 ``python -m`` 会把它设成 __main__.py，
# 部分任务栏/Dock 会据此匹配启动器，名字不对就可能显示成默认图标。
if __name__ == "__main__" or __package__:
    sys.argv[0] = "snapforge"

from .cli import main  # noqa: E402


def _exit_without_qt_static_destructors(code: int) -> None:  # pragma: no cover
    """绕过 Qt 的 C++ 静态析构，直接用 ``os._exit`` 结束进程。

    这不是偷懒，是在绕开 PySide6 6.9.2 的一个真实缺陷：

    ``QApplication.clipboard().setMimeData(...)`` 之后，Qt 会在进程退出时销毁全局
    静态对象 ``q_clipboardData``；PySide6 挂在上面的析构钩子会去销毁 Python 包装
    对象，而此时解释器已经 finalize（``tstate`` 为 NULL），于是 **必然段错误**。
    最小复现：:

        QT_QPA_PLATFORM=offscreen python -c "
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QMimeData
        app = QApplication([]); m = QMimeData(); m.setText('x')
        QApplication.clipboard().setMimeData(m)"     # → SIGSEGV (exit 139)

    gdb 回溯：``Q_QGS_q_clipboardData::~Holder()`` → ``Shiboken::Object::destroy``
    → ``_PyErr_Fetch(tstate=0x0)``。

    对一个「截图工具」来说这尤其致命 —— 每次都往剪贴板写图，也就是**每次退出都
    崩溃**，桌面环境会弹出崩溃报告，用户以为程序坏了。

    ``os._exit()`` 跳过所有 C++ 静态析构，进程干净退出（退出码照常返回给调用方）。
    我们在调用它之前已经把能自己控制的清理做完了（见 :func:`main`）。
    """
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    os._exit(int(code))


if __name__ == "__main__":
    _status = main()
    if os.environ.get("SNAPFORGE_NO_HARD_EXIT", "") == "1":
        sys.exit(_status)
    _exit_without_qt_static_destructors(_status)
