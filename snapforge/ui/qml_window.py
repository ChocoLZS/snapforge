"""QML 主窗口的 Python 宿主.

职责边界：**只做「把 QML 引擎立起来 + 把桥接对象挂上去」**，不掺业务逻辑。
业务全在 :class:`~snapforge.ui.qml_bridge.UiBridge` 与 ``core/`` 里。

为什么用 ``QQmlApplicationEngine`` 而不是 ``QQuickView``：前者按 QML 里的 ``Window``
建顶层窗口，窗口标志（无边框、置顶、尺寸）可以在 QML 里声明，改样式不用动 Python。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine, qmlRegisterSingletonType

from ..core.log import get_logger
from .theme import Theme

log = get_logger(__name__)

__all__ = ["QmlWindow", "qml_available"]

QML_DIR = Path(__file__).resolve().parent / "qml"


def qml_available() -> bool:
    """当前环境能不能跑 QML（缺 QtQuick 时主程序要能优雅退回 QWidget 界面）。"""
    try:
        import PySide6.QtQml  # noqa: F401
        import PySide6.QtQuick  # noqa: F401

        return (QML_DIR / "Main.qml").exists()
    except ImportError:
        return False


class QmlWindow(QObject):
    """承载 QML 界面的宿主；对 ``app.py`` 暴露的接口与旧的 ``LibraryWindow`` 一致。"""

    closed = Signal()

    def __init__(self, controller, *, theme: Theme | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.theme = theme if theme is not None else getattr(controller, "theme", None)
        self.engine: QQmlApplicationEngine | None = None
        self.bridge = None
        self.root = None
        #: 供 :class:`UiBridge` 找到承载窗口以便「截图前先隐藏自己」
        self._qml_window = self

    # ------------------------------------------------------------------ #
    def show(self) -> bool:
        if self.engine is not None:
            self._present()
            return True

        if not qml_available():
            log.warning("QtQuick/QML 不可用，无法启动 QML 界面")
            return False

        from .qml_bridge import UiBridge

        # Theme 是 QML 单例：注册成单例类型，QML 里直接 `import` 后写 `Theme.xxx`。
        # 不用 qmldir 声明模块是为了少一层目录约定 —— 单例类型注册更直接。
        try:
            qmlRegisterSingletonType(QUrl.fromLocalFile(str(QML_DIR / "Theme.qml")),
                                     "SnapForge.Theme", 1, 0, "Theme")
        except Exception as exc:  # noqa: BLE001 - 重复注册不是错误
            log.debug("Theme 单例注册：%s", exc)

        engine = QQmlApplicationEngine()
        self.engine = engine
        # 让 QML 里的 `import "components"` 与 `import SnapForge.Theme 1.0` 都能解析
        engine.addImportPath(str(QML_DIR.parent))

        self.bridge = UiBridge(self.controller, parent=self)
        engine.rootContext().setContextProperty("api", self.bridge)
        engine.rootContext().setContextProperty("appTheme", self.theme)

        engine.load(QUrl.fromLocalFile(str(QML_DIR / "Main.qml")))
        if not engine.rootObjects():
            log.error("QML 加载失败：%s", QML_DIR / "Main.qml")
            self.engine = None
            return False

        self.root = engine.rootObjects()[0]
        # 常驻托盘时保留界面状态，允许 Qt Quick 回收隐藏窗口的渲染资源。
        self.root.setPersistentSceneGraph(False)
        self.root.setPersistentGraphics(False)
        self.root.setProperty("api", self.bridge)
        engine.quit.connect(self._on_quit)
        self._present()
        return True

    def _present(self) -> None:
        root = self.root
        if root is None:
            return
        root.setProperty("visible", True)
        try:
            root.raise_()
            root.requestActivate()
        except Exception as exc:  # noqa: BLE001 - 部分平台没有这些方法
            log.debug("置顶/激活 QML 窗口失败：%s", exc)

    # ------------------------------------------------------------------ #
    # 与 LibraryWindow 对齐的接口
    # ------------------------------------------------------------------ #
    def refresh(self) -> None:
        if self.bridge is not None:
            self.bridge.changed.emit()

    def grab(self):  # noqa: ANN201
        """把当前界面渲染成 ``QImage``。

        与 ``QWidget.grab()`` 同名同义 —— 这样 ``tools/make_screenshots.py`` 之类的
        自动化工具不需要知道自己拿到的是 QWidget 还是 QML 窗口。
        QML 侧没有离屏渲染入口时返回空图（调用方自行判断）。
        """
        from PySide6.QtGui import QImage

        if self.root is None:
            return QImage()
        try:
            return self.root.grabWindow()
        except Exception as exc:  # noqa: BLE001 - 截图失败不该让工具崩掉
            log.warning("QML 窗口抓图失败：%s", exc)
            return QImage()

    def resize(self, width: int, height: int) -> None:
        """与 QWidget.resize 对齐（QML 窗口的尺寸是属性）。"""
        if self.root is None:
            return
        self.root.setProperty("width", int(width))
        self.root.setProperty("height", int(height))

    def isVisible(self) -> bool:  # noqa: N802
        return bool(self.root is not None and self.root.property("visible"))

    def hide(self) -> None:
        if self.root is not None:
            self.root.setProperty("visible", False)

    def show_again(self) -> None:
        self._present()

    def raise_(self) -> None:  # noqa: N802 - 对齐 QWidget API
        self._present()

    def activateWindow(self) -> None:  # noqa: N802
        self._present()

    def close(self) -> bool:
        if self.root is not None:
            self.root.setProperty("visible", False)
        self.closed.emit()
        # 关闭主窗口 ≠ 退出：控制器据此提示「还在托盘里」
        notify = getattr(self.controller, "notify_resident", None)
        if callable(notify):
            notify()
        return True

    def _on_quit(self) -> None:
        """QML 侧窗口被关掉（点 ✕）时同步给控制器。"""
        self.closed.emit()
        notify = getattr(self.controller, "notify_resident", None)
        if callable(notify):
            notify()


def screen_name_for(window) -> str:
    """窗口当前所在屏幕名（多屏时用于把遮罩限定在同一块屏上）。"""
    screen = window.screen() if hasattr(window, "screen") else None
    return screen.name() if screen is not None else ""


__all__ += ["screen_name_for"]
