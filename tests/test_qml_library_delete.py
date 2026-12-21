"""QML 截图库删除交互回归：右键菜单必须弹出且能删除单条记录.

用户报告：右键卡片「根本没有任何反应」。根因：Main.qml 的 ``cardMenu.openAt()``
把 **Window** 传给了 ``Menu.popup()`` 的第一个参数 —— 该参数只接受 QQuickItem，
QML 抛 TypeError 后被引擎静默吞掉，菜单从未弹出。悬停条「更多」按钮走同一条
路径，同样全灭；「自定义勾选批量删除」入口本身可用但藏在一个裸图标后面。

本文件在真实 Main.qml 上端到端钉死：

1. 右键卡片 → 菜单弹出，且贴着光标（不是飘到窗口左上角/不弹）；
2. 菜单「从历史中移除」→ 记录与文件被删除；
3. 悬停条「更多」→ 同一菜单弹出（同一 TypeError 路径）；
4. 详情面板有「删除」动作（此前比 QWidget 版少一个），经确认框后删除。

批量勾选删除的点击分区由 ``test_qml_library_batch.py`` 钉死，这里不重复。

注意：QML 动态对象在 Python 侧是 ``QObject`` 包装，方法/属性一律走
``property()`` / ``findChildren``，不能直接 ``obj.method()``。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QPoint, QUrl, Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtQml import qmlRegisterSingletonType  # noqa: E402
from PySide6.QtQuick import QQuickItem  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from snapforge.ui.qml_window import QML_DIR, QmlWindow  # noqa: E402


@pytest.fixture(scope="module")
def theme_registered(qapp):  # noqa: ARG001
    qmlRegisterSingletonType(QUrl.fromLocalFile(str(QML_DIR / "Theme.qml")),
                             "SnapForge.Theme", 1, 0, "Theme")


def _image() -> QImage:
    image = QImage(80, 50, QImage.Format.Format_ARGB32)
    image.fill(0xFF336699)
    return image


@pytest.fixture
def window(tmp_path, qapp, theme_registered):  # noqa: ARG001
    """真实 Main.qml + 真实 HistoryStore（3 条记录）的 QML 库窗口。"""
    from snapforge.app import SnapForgeApp
    from snapforge.core.config import Settings
    from snapforge.core.history import HistoryStore
    from snapforge.ui.theme import DARK

    store = HistoryStore(tmp_path / "h.db", image_dir=tmp_path / "img",
                         thumb_dir=tmp_path / "thumb")
    for _ in range(3):
        store.add(_image(), kind="region", action="copy", save_file=True)

    stub = SnapForgeApp.__new__(SnapForgeApp)
    stub.settings = Settings()
    stub.history = store
    stub.theme = DARK
    stub.capabilities = None
    stub.pin_manager = None

    window = QmlWindow(stub, theme=DARK)
    assert window.show(), "QML 窗口加载失败"
    QTest.qWaitForWindowExposed(window.root, 3000)
    qapp.processEvents()
    yield window
    window.root.deleteLater()
    window.deleteLater()


def _class_name(obj: QObject) -> str:
    """QML 对象可能在迭代中途销毁（DeferredDelete 竞态），读取要兜异常。"""
    try:
        return obj.metaObject().className()
    except RuntimeError:
        return ""


def _has_property(obj: QObject, name: str) -> bool:
    try:
        return obj.metaObject().indexOfProperty(name) >= 0
    except RuntimeError:
        return False


def _cards(root: QQuickItem) -> list[QQuickItem]:
    """网格卡片。delegate 的 QObject 父链不在窗口树上，必须按视觉树遍历。"""
    out: list[QQuickItem] = []
    grids = [c for c in root.findChildren(QQuickItem)
             if "GridView" in c.metaObject().className()]
    for grid in grids:
        content = grid.property("contentItem")
        stack = list(content.childItems()) if content else []
        while stack:
            item = stack.pop()
            if _has_property(item, "batchMode"):
                out.append(item)
            stack.extend(item.childItems())
    return out


def _wait_cards(root: QQuickItem, timeout_ms: int = 5000) -> list[QQuickItem]:
    for _ in range(max(1, timeout_ms // 100)):
        cards = _cards(root)
        if cards:
            return cards
        QTest.qWait(100)
    return []


def _context_menu(root: QObject) -> QObject:
    """cardMenu：QML 复合类型名不稳定，用「Menu 特有的 count 属性」识别。"""
    menus = [o for o in root.findChildren(QObject)
             if _class_name(o).startswith("Menu") and _has_property(o, "count")]
    assert len(menus) == 1, f"应恰好有一个右键菜单，实际 {len(menus)}"
    return menus[0]


def _menu_items(menu: QObject) -> list[QObject]:
    return [o for o in menu.findChildren(QObject)
            if _class_name(o).startswith("MenuItem") and _has_property(o, "text")]


def _trigger_menu_item(menu: QObject, text: str) -> None:
    """编程触发菜单项：QQuickAbstractButton.click() 是 Q_INVOKABLE。"""
    from PySide6.QtCore import QMetaObject

    target = next(o for o in _menu_items(menu) if o.property("text") == text)
    QMetaObject.invokeMethod(target, "click")


def _close_menu(menu: QObject) -> None:
    from PySide6.QtCore import QMetaObject

    QMetaObject.invokeMethod(menu, "close")
    QTest.qWait(60)


def _click(root: QQuickItem, item: QQuickItem, button: Qt.MouseButton) -> None:
    pos = item.mapToScene(QPoint(int(item.width() / 2),
                                 int(item.height() / 2))).toPoint()
    QTest.mouseClick(root, button, Qt.KeyboardModifier.NoModifier, pos)
    QTest.qWait(120)


def _find_visible_by_property(root: QQuickItem, prop: str) -> list[QQuickItem]:
    """视觉树深度遍历找带某属性的可见项（Repeater 代理不在 QObject 链上）。"""
    content = root.property("contentItem")
    out: list[QQuickItem] = []
    stack = list(content.childItems()) if content else []
    while stack:
        item = stack.pop()
        try:
            visible = item.isVisible()
        except RuntimeError:
            continue
        if _has_property(item, prop) and bool(item.property(prop)) and visible:
            out.append(item)
        stack.extend(item.childItems())
    return out


# --------------------------------------------------------------------------- #
# 1. 右键 → 菜单贴着光标弹出
# --------------------------------------------------------------------------- #
def test_right_click_opens_menu_at_cursor(window, qapp):  # noqa: ARG001
    root = window.root
    cards = _wait_cards(root)
    assert cards, "网格卡片没有实例化"
    qapp.processEvents()

    card = cards[0]
    click_pos = card.mapToScene(QPoint(int(card.width() * 0.5),
                                       int(card.height() * 0.5))).toPoint()
    QTest.mouseClick(root, Qt.MouseButton.RightButton,
                     Qt.KeyboardModifier.NoModifier, click_pos)
    QTest.qWait(120)
    qapp.processEvents()

    menu = _context_menu(root)
    try:
        # QQuickPopup 的打开状态属性叫 opened（不是 isOpen）
        assert menu.property("opened"), "右键后菜单没有弹出（曾经直接 TypeError 全灭）"
        # 菜单应贴着光标：坐标钳制只发生在窗口边缘附近
        assert abs(float(menu.property("x")) - click_pos.x()) <= 8, \
            f"菜单 x={menu.property('x')}，点击 x={click_pos.x()}"
        assert abs(float(menu.property("y")) - click_pos.y()) <= 8, \
            f"菜单 y={menu.property('y')}，点击 y={click_pos.y()}"
        texts = [o.property("text") for o in _menu_items(menu)]
        assert "从历史中移除" in texts, f"右键菜单缺少删除项：{texts}"
    finally:
        _close_menu(menu)


# --------------------------------------------------------------------------- #
# 2. 右键菜单「从历史中移除」→ 记录与文件删除
# --------------------------------------------------------------------------- #
def test_context_menu_remove_deletes_record(window, qapp):  # noqa: ARG001
    root = window.root
    store = window.controller.history
    cards = _wait_cards(root)
    assert cards
    qapp.processEvents()

    card = cards[0]
    item = card.property("item").toVariant()
    record_id = int(item["id"])
    file_path = Path(str(item["path"]))
    assert file_path.exists(), "测试前置：记录文件应存在"

    click_pos = card.mapToScene(QPoint(int(card.width() * 0.5),
                                       int(card.height() * 0.5))).toPoint()
    QTest.mouseClick(root, Qt.MouseButton.RightButton,
                     Qt.KeyboardModifier.NoModifier, click_pos)
    QTest.qWait(120)
    menu = _context_menu(root)
    assert menu.property("opened")
    _trigger_menu_item(menu, "从历史中移除")
    QTest.qWait(150)
    qapp.processEvents()

    assert store.get(record_id) is None, "「从历史中移除」后记录仍在库中"
    assert not file_path.exists(), "记录删除后截图文件应一并删除"


# --------------------------------------------------------------------------- #
# 3. 悬停条「更多」→ 同一菜单弹出
# --------------------------------------------------------------------------- #
def test_hover_strip_more_button_opens_context_menu(window, qapp):  # noqa: ARG001
    root = window.root
    cards = _wait_cards(root)
    assert cards
    qapp.processEvents()

    card = cards[0]
    card.action.emit("more")     # 悬停条按钮的信号处理最终走这条路径
    QTest.qWait(120)
    qapp.processEvents()

    menu = _context_menu(root)
    try:
        assert menu.property("opened"), \
            "悬停条「更多」没有弹出菜单（与右键同一个 TypeError）"
    finally:
        _close_menu(menu)


# --------------------------------------------------------------------------- #
# 4. 详情面板「删除」动作 → 确认框 → 删除
# --------------------------------------------------------------------------- #
def test_detail_panel_delete_action(window, qapp):  # noqa: ARG001
    root = window.root
    store = window.controller.history
    cards = _wait_cards(root)
    assert cards
    qapp.processEvents()

    card = cards[0]
    record_id = int(card.property("item").toVariant()["id"])

    # 单击卡片 = 选中 → 详情面板出现
    _click(root, card, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    # 详情面板的删除按钮是 Repeater 代理（不在 QObject 链上），按视觉树找
    # isDanger=True 的可见项（即「删除」动作按钮）
    del_buttons = _find_visible_by_property(root, "isDanger")
    assert del_buttons, "详情面板缺少「删除」动作按钮"
    _click(root, del_buttons[0], Qt.MouseButton.LeftButton)
    QTest.qWait(150)
    qapp.processEvents()

    dialogs = {}
    for o in root.findChildren(QObject):
        if "Dialog" not in _class_name(o):
            continue
        if _has_property(o, "title") and o.property("title"):
            dialogs[o.property("title")] = o
    assert "删除这条记录？" in dialogs, f"单条删除确认框没有出现：{list(dialogs)}"
    dialog = dialogs["删除这条记录？"]
    confirm = next(o for o in dialog.findChildren(QObject)
                   if "Button" in _class_name(o) and o.property("text") == "删除")
    confirm.click()
    QTest.qWait(150)
    qapp.processEvents()

    assert store.get(record_id) is None, "确认删除后记录仍在库中"


def test_detail_preview_releases_source_when_hidden(window, qapp):
    root = window.root
    item = _wait_cards(root)[0].property("item").toVariant()
    root.setProperty("selectedId", item["id"])
    qapp.processEvents()
    preview = root.findChild(QQuickItem, "detailPreview")
    expected = item["thumb"] if root.devicePixelRatio() <= 1 else item["full"]
    assert preview.property("source") == QUrl(expected)
    window.hide()
    qapp.processEvents()
    assert preview.property("source").isEmpty()
    window.show()
    qapp.processEvents()
    assert preview.property("source") == QUrl(expected)


def test_favorite_star_and_filter(window, qapp):
    root = window.root
    card = _wait_cards(root)[0]
    record_id = card.property("item").toVariant()["id"]
    badge = card.findChild(QQuickItem, "favoriteBadge")
    star = badge.findChild(QQuickItem, "favoriteStar")
    button = root.findChild(QQuickItem, "favoritesFilter")
    assert button.property("iconName") == "star-white"
    pos = badge.mapToScene(badge.boundingRect().center()).toPoint()
    QTest.mouseMove(root, pos)
    QTest.qWait(80)
    assert badge.isVisible() and star.property("name") == "star-white"
    _click(root, badge, Qt.MouseButton.LeftButton)
    QTest.mouseMove(root, QPoint(10, 10))
    QTest.qWait(150)
    _click(root, button, Qt.MouseButton.LeftButton)
    QTest.qWait(150)
    assert button.property("iconName") == "star-yellow"
    assert root.property("records")[0]["id"] == record_id
    assert len(root.property("records")) == 1
    card = _wait_cards(root)[0]
    badge = card.findChild(QQuickItem, "favoriteBadge")
    assert not card.property("hovered")
    assert badge.isVisible()
    assert badge.findChild(QQuickItem, "favoriteStar").property("name") == "star-yellow"
    _click(root, badge, Qt.MouseButton.LeftButton)
    QTest.qWait(150)
    assert root.property("records") == []
