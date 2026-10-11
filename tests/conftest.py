"""pytest 全局配置：统一 Qt 平台、隔离配置目录、提供共享 QApplication.

要点：
* 必须在**任何** Qt 导入之前决定平台插件，否则多个测试文件混跑时会因平台不一致而崩溃；
* ``SNAPFORGE_HOME`` 指向临时目录，测试绝不污染用户真实的 ``~/.config/snapforge``；
* 全局只允许存在一个 QApplication（Qt 的硬性限制）。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

# --------------------------------------------------------------------------- #
# 环境准备：必须在导入 PySide6 之前完成
# --------------------------------------------------------------------------- #
_RUN_GUI_TESTS = os.environ.get("SNAPFORGE_TEST_DISPLAY", "") == "1"
if not _RUN_GUI_TESTS:
    # 默认全部走 offscreen，保证 CI / 无显示环境下也能跑完整测试集
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
else:  # pragma: no cover - 真机 GUI 测试用
    os.environ.setdefault("DISPLAY", os.environ.get("SNAPFORGE_TEST_DISPLAY_VALUE", ":0"))

_HOME = Path(tempfile.mkdtemp(prefix="snapforge-test-"))
os.environ["SNAPFORGE_HOME"] = str(_HOME)
os.environ.setdefault("SNAPFORGE_LOG", "WARNING")


@pytest.fixture(scope="session", autouse=True)
def qapp():
    """全局唯一的 QApplication（autouse：必须最先创建）。

    注意：某些测试模块自己会写 ``QGuiApplication([])``。若先创建的是纯 QGuiApplication，
    后面再创建 QWidget（例如录制浮动词条）会直接 abort。这里在会话最开始就建好完整的
    QApplication，其它模块的 ``QGuiApplication.instance()`` 会复用它，从而避免崩溃。
    """
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app
    _shutdown_qt(app)


def _shutdown_qt(app) -> None:  # type: ignore[no-untyped-def]
    """收尾清理：先关掉所有残留顶层窗口，再让 Qt 完成销毁.

    不做这一步时，整个测试集跑完会在解释器退出阶段核心转储（pytest 已经打印
    "全部通过"、返回码 0，随后进程被信号打死）。原因是测试里建过的 QWidget
    还挂在 Qt 的对象树上，而 QApplication 已经开始析构 —— Qt 直接 abort。
    这里显式关窗 + 处理事件，把对象树清干净。
    """
    try:
        for widget in list(app.topLevelWidgets()):
            widget.close()
            widget.deleteLater()
        app.processEvents()
        app.sendPostedEvents(None, 0)  # QEvent.DeferredDelete
        app.processEvents()
    except RuntimeError:  # pragma: no cover - 已经销毁时忽略
        pass


# --------------------------------------------------------------------------- #
# 退出阶段：绕开 PySide6 的剪贴板静态析构缺陷
# --------------------------------------------------------------------------- #
# 只要测试里调用过 QApplication.clipboard().setMimeData()/setText()，进程在退出时
# 就会段错误（exit 139）：Qt 销毁全局静态 q_clipboardData，PySide6 的析构钩子去动
# 已经 finalize 的解释器。gdb 回溯：
#   Q_QGS_q_clipboardData::~Holder() → Shiboken::Object::destroy → _PyErr_Fetch(tstate=0)
# 应用侧已经在 snapforge/__main__.py 用同款办法绕开；测试侧在这里收尾，
# 否则「测试全绿但进程核心转储」，既吓人也会掩盖真正的崩溃。
_SESSION_STATUS = 0


def pytest_sessionfinish(session, exitstatus) -> None:  # noqa: ARG001
    global _SESSION_STATUS
    _SESSION_STATUS = int(exitstatus)


def pytest_unconfigure(config) -> None:  # noqa: ARG001
    """测试报告打印完之后，直接 os._exit 跳过 Qt 的 C++ 静态析构。"""
    if os.environ.get("SNAPFORGE_TEST_NO_HARD_EXIT", "") == "1":
        return
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    os._exit(_SESSION_STATUS)


@pytest.fixture(scope="session")
def sf_home() -> Path:
    """隔离后的配置/数据目录，测试可以安全读写。"""
    return _HOME


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """每个测试拿到一份独立配置。"""
    from snapforge.core.config import Settings

    monkeypatch.setenv("SNAPFORGE_HOME", str(tmp_path / "home"))
    config = Settings(path=tmp_path / "config.json")
    config.load()
    return config


@pytest.fixture
def theme(qapp):  # noqa: ARG001 - 依赖 qapp，构造 QColor/QFont 前必须先有 QApplication
    """深色主题单例（UI 测试用，避免每个测试自己造一份）。"""
    from snapforge.ui.theme import DARK

    return DARK


@pytest.fixture
def sample_image(qapp):  # noqa: ARG001 - 依赖 qapp 确保 QApplication 已就绪
    """一张 400x300 的测试图（带文字与色块，便于 OCR / 拼接断言）。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QImage, QPainter

    image = QImage(400, 300, QImage.Format.Format_ARGB32)
    image.fill(QColor("#FFFFFF"))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setPen(QColor("#111111"))
    font = QFont()
    font.setPointSize(22)
    painter.setFont(font)
    painter.drawText(20, 60, "SnapForge 闪构 12345")
    painter.fillRect(20, 120, 160, 60, QColor("#0A84FF"))
    painter.fillRect(220, 120, 160, 60, QColor("#FF453A"))
    painter.end()
    return image
