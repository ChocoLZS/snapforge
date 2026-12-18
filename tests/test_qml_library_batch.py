"""截图库 QML 交互回归：批量勾选点击分区 + 确认框居中.

用户报告的两个缺陷（附截图取证）：

1. 「清空历史记录?」对话框弹在**窗口左上角**：ThemedDialog 是 Popup，
   不设 ``anchors.centerIn`` 默认落在 (0,0)。顺带让用户以为「点删除没反应」。
2. 「没有办法自定义批量勾选然后进行删除」：Card 的背景 MouseArea 声明在
   **最后**（QML 兄弟项后者在上），把批量勾选框、收藏星标、悬停操作条的
   点击**全部吃掉** —— 探针实测点击勾选框只触发 activated、从不到 toggled，
   悬停操作条五个按钮全部点不动。

这里的测试把三个点击分区（勾选框 / 悬停条按钮 / 卡片空白）和对话框几何
都钉死，防止再被「顺手调整声明顺序」改回去。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QObject, QUrl, Qt  # noqa: E402
from PySide6.QtQml import qmlRegisterSingletonType  # noqa: E402
from PySide6.QtQuick import QQuickView  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from snapforge.ui.qml_window import QML_DIR  # noqa: E402


@pytest.fixture(scope="module")
def theme_registered(qapp):  # noqa: ARG001
    qmlRegisterSingletonType(QUrl.fromLocalFile(str(QML_DIR / "Theme.qml")),
                             "SnapForge.Theme", 1, 0, "Theme")


def _click(view: QQuickView, x: int, y: int) -> None:
    QTest.mouseClick(view, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, QPoint(x, y))
    QTest.qWait(30)


def test_qml_card_click_zones_reach_their_own_controls(theme_registered):
    """勾选框/悬停条/卡片空白三块点击区必须各归其位。

    背景点击区（点空白 = 选中）必须**沉底**：它声明在前、子控件在后，
    才能既接住空白点击、又不挡住勾选框与悬停条。曾经的层级反转让批量
    勾选与悬停操作同时失效。
    """
    view = QQuickView()
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.resize(420, 320)
    view.setSource(QUrl.fromLocalFile(str(QML_DIR / "components" / "Card.qml")))
    view.show()
    from PySide6.QtWidgets import QApplication

    qapp = QApplication.instance()
    try:
        card = view.rootObject()
        card.setProperty("api", None)
        card.setProperty("item", {"thumb": "", "relative": "1 小时前",
                                  "size": "100 × 80", "kindLabel": "区域截图", "id": 7})
        events: list[str] = []
        card.activated.connect(lambda: events.append("activated"))
        card.toggled.connect(lambda: events.append("toggled"))
        card.action.connect(lambda name: events.append(f"action:{name}"))
        QTest.qWait(50)
        qapp.processEvents()

        # ---- 批量模式：勾选框点击 = toggled；点空白 = activated（批量切换）----
        card.setProperty("batchMode", True)
        qapp.processEvents()
        box = card.findChild(QObject, "batchBox")
        center = box.mapToScene(box.boundingRect().center()).toPoint()
        _click(view, center.x(), center.y())
        assert events == ["toggled"], f"勾选框点击被吞：{events}"
        events.clear()
        _click(view, 210, 160)          # 卡片正文（说明文字区）
        assert events == ["activated"], f"卡片空白点击应触发选中/批量切换：{events}"
        events.clear()

        # ---- 非批量模式：悬停操作条按钮可点，且悬停不闪烁 ----
        card.setProperty("batchMode", False)
        qapp.processEvents()
        strip_x = 420 - 8 - 8 - 4 - 13  # 最右「更多」按钮中心
        strip_y = 8 + 8 + 2 + 12
        strip = next(o for o in card.findChildren(QObject, "hoverStrip"))
        QTest.mouseMove(view, QPoint(strip_x, strip_y))
        QTest.qWait(250)                # 等 130ms 淡入动画完成
        qapp.processEvents()
        assert card.property("hovered") is True, "HoverHandler 必须能跟踪悬停"
        assert strip.property("visible") is True, "悬停在操作条上时它不能消失"
        _click(view, strip_x, strip_y)
        assert events == ["action:more"], f"悬停条按钮点击被吞：{events}"
        events.clear()
        _click(view, 210, 160)
        assert events == ["activated"]
    finally:
        view.close()
        view.deleteLater()


def test_qml_confirm_dialogs_open_centered(tmp_path, qapp, theme_registered):  # noqa: ARG001
    """清空/删除确认框必须出现在窗口正中，而不是左上角 (0,0)。"""
    from snapforge.app import SnapForgeApp
    from snapforge.core.config import Settings
    from snapforge.core.history import HistoryStore
    from snapforge.ui.qml_window import QmlWindow

    store = HistoryStore(tmp_path / "h.db", image_dir=tmp_path / "img",
                         thumb_dir=tmp_path / "thumb")
    settings = Settings()
    stub = SnapForgeApp.__new__(SnapForgeApp)
    stub.settings = settings
    stub.history = store
    from snapforge.ui.theme import DARK

    stub.theme = DARK
    stub.capabilities = None
    stub.pin_manager = None

    window = QmlWindow(stub, theme=stub.theme)
    assert window.show(), "QML 窗口加载失败"
    qapp.processEvents()
    try:
        root = window.root
        width = float(root.property("width"))
        dialogs: dict[str, QObject] = {}
        for child in root.findChildren(QObject):
            try:
                if "Dialog" in child.metaObject().className() and child.property("title"):
                    dialogs[child.property("title")] = child
            except Exception:  # noqa: BLE001
                pass
        assert "清空历史记录？" in dialogs, f"找不到清空确认框：{list(dialogs)}"
        assert "删除所选记录？" in dialogs

        for title in ("清空历史记录？", "删除所选记录？"):
            dialog = dialogs[title]
            dialog.open()
            qapp.processEvents()
            expect = (width - float(dialog.property("width"))) / 2
            actual = float(dialog.property("x"))
            assert abs(actual - expect) <= 2, \
                f"{title} 弹在 x={actual}，应居中 x≈{expect}"
            dialog.close()
            qapp.processEvents()
    finally:
        window.deleteLater()
