"""截图库分组/删除与录屏入库、截图阴影时序的回归测试.

覆盖用户反馈的三个问题：

* 录屏从未写入历史（kind="record" 零处调用）→「录屏」分组永远是空的；
* 删除体验：删除后详情面板残留已删条目（看起来像"总有一条删不掉"）、
  清空历史刻意保留收藏/贴图但没有「全部删除」入口；
* 托盘左键截图时窗口退出不及时（KWin 淡出 250ms > 旧 180ms 延迟）造成截图阴影。
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QImage = pytest.importorskip("PySide6.QtGui").QImage
QApplication = pytest.importorskip("PySide6.QtWidgets").QApplication

from snapforge.core.config import Settings
from snapforge.core.history import HistoryStore
from snapforge.ui.library import KIND_LABELS, LibraryWindow
from snapforge.ui.theme import DARK


def _image() -> QImage:
    image = QImage(40, 30, QImage.Format.Format_ARGB32)
    image.fill(0xFF336699)
    return image


@pytest.fixture
def library(qapp, tmp_path):  # noqa: ARG001
    store = HistoryStore(tmp_path / "history.db", image_dir=tmp_path / "img",
                         thumb_dir=tmp_path / "thumb")
    window = LibraryWindow(Settings(), DARK, store, controller=None)
    window.show()
    qapp.processEvents()
    yield window
    window.deleteLater()


# --------------------------------------------------------------------------- #
# 录屏分组
# --------------------------------------------------------------------------- #
def test_record_kind_label_exists() -> None:
    assert KIND_LABELS.get("record") == "录屏"


def test_history_records_media_size_for_videos(tmp_path) -> None:
    """录屏记录的尺寸来自媒体本身（media_size），不是缩略图。"""
    store = HistoryStore(tmp_path / "history.db", image_dir=tmp_path / "img",
                         thumb_dir=tmp_path / "thumb")
    # 缩略图 40×30，媒体真实 1280×720
    item = store.add(_image(), kind=HistoryStore.KIND_RECORD, action="record",
                     source_path=str(tmp_path / "clip.mp4"), save_file=False,
                     source_app="录屏", media_size=(1280, 720))
    assert (item.width, item.height) == (1280, 720)
    assert item.kind == "record"
    # 指向媒体原位文件，而不是把媒体复制进历史目录
    assert item.path == str(tmp_path / "clip.mp4")


def test_record_entry_lands_in_record_segment(qapp, tmp_path):  # noqa: ARG001
    """录屏入库后，「录屏」分段筛选能看到它（此前 kind=record 零处调用）。"""
    store = HistoryStore(tmp_path / "history.db", image_dir=tmp_path / "img",
                         thumb_dir=tmp_path / "thumb")
    store.add(_image(), kind=HistoryStore.KIND_RECORD, action="record",
              source_path=str(tmp_path / "a.gif"), save_file=False,
              media_size=(640, 480))
    store.add(_image(), kind="region", action="copy", save_file=True)

    window = LibraryWindow(Settings(), DARK, store, controller=None)
    window._on_kind("record")
    window.refresh()          # _on_kind 走 120ms 去抖定时器，测试里直接刷
    assert [item.kind for item in window._items] == ["record"]
    window.deleteLater()


# --------------------------------------------------------------------------- #
# 删除体验
# --------------------------------------------------------------------------- #
def _seed(store: HistoryStore, count: int = 3) -> list:
    return [store.add(_image(), kind="region", action="copy", save_file=True)
            for _ in range(count)]


def test_delete_hides_detail_showing_deleted_item(library):
    """删除详情面板正在展示的记录：面板必须收起。

    旧实现面板残留着已删条目，看起来就是「总有一条删不掉」。
    """
    items = _seed(library.history)
    library.refresh()
    library._show_detail_for(items[0])
    assert library.detail.isVisible()

    library._delete([items[0]])
    assert not library.detail.isVisible(), "删除后详情面板残留已删条目"
    assert library.history.get(items[0].id) is None


def test_detail_delete_button_removes_current_item(library):
    """详情面板新增的「删除」按钮：走确认面板后删除当前条目。"""
    items = _seed(library.history, count=1)
    library.refresh()
    library._show_detail_for(items[0])

    library._detail_delete()
    # 确认面板出现，从 SnapConfirm 容器里找「删除」按钮（详情面板也有同名按钮）
    from PySide6.QtCore import QElapsedTimer
    from PySide6.QtWidgets import QFrame, QPushButton

    panel = library.findChild(QFrame, "SnapConfirm")
    assert panel is not None and panel.isVisible(), "确认面板没有出现"
    confirm = next(b for b in panel.findChildren(QPushButton) if b.text() == "删除")
    confirm.click()
    assert library.history.get(items[0].id) is None
    assert not library.detail.isVisible()


def test_clear_offers_full_delete_including_favorites_and_pins(library):
    """「清空」确认面板必须提供「全部删除」：旧实现只保留收藏/贴图的清空，
    用户视角就是"总有一条删不掉"。"""
    items = _seed(library.history, count=2)
    library.history.toggle_favorite(items[0].id)
    from PySide6.QtWidgets import QFrame, QPushButton

    library._confirm_clear()

    panel = library.findChild(QFrame, "SnapConfirm")
    assert panel is not None, "确认面板没有出现"
    buttons = {b.text(): b for b in panel.findChildren(QPushButton)}
    assert "全部删除" in buttons, "清空面板缺少「全部删除」入口"
    assert "保留收藏与贴图" in buttons

    buttons["全部删除"].click()
    assert library.history.list() == [], "全部删除后仍有残留记录"


def test_clear_with_keep_special_preserves_favorites(library):
    items = _seed(library.history, count=2)
    library.history.toggle_favorite(items[0].id)
    from PySide6.QtWidgets import QFrame, QPushButton

    library._confirm_clear()

    panel = library.findChild(QFrame, "SnapConfirm")
    buttons = {b.text(): b for b in panel.findChildren(QPushButton)}
    buttons["保留收藏与贴图"].click()
    remaining = library.history.list()
    assert len(remaining) == 1 and remaining[0].id == items[0].id


# --------------------------------------------------------------------------- #
# 截图阴影时序
# --------------------------------------------------------------------------- #
def test_hide_app_windows_hides_all_surfaces(qapp):  # noqa: ARG001
    """开始截图前必须隐藏截图库/编辑器/GIF 编辑器/设置窗口（贴图除外）。"""
    from PySide6.QtWidgets import QWidget

    from snapforge.app import SnapForgeApp

    app_stub = SnapForgeApp.__new__(SnapForgeApp)
    app_stub.library = LibraryWindow(Settings(), DARK, HistoryStore(), controller=None)
    editor = QWidget()
    gif_editor = QWidget()
    settings_window = QWidget()
    app_stub.editor_windows = [editor]
    app_stub.gif_editors = [gif_editor]
    app_stub._settings_window = settings_window

    for widget in (app_stub.library, editor, gif_editor, settings_window):
        widget.show()
    qapp.processEvents()

    hidden = app_stub._hide_app_windows()
    qapp.processEvents()
    assert hidden is True
    assert not app_stub.library.isVisible()
    assert not editor.isVisible()
    assert not gif_editor.isVisible()
    assert not settings_window.isVisible()


def test_ensure_overlay_waits_longer_than_kwin_fade(qapp, monkeypatch):  # noqa: ARG001
    """有窗口被隐藏时必须走延迟路径，且延迟 ≥ 300ms（KWin 淡出 ~250ms）。"""
    from PySide6.QtWidgets import QWidget

    from snapforge.app import SnapForgeApp

    app_stub = SnapForgeApp.__new__(SnapForgeApp)
    app_stub.overlay = None
    app_stub._pending_screens = None
    app_stub.library = LibraryWindow(Settings(), DARK, HistoryStore(), controller=None)
    app_stub.library.show()
    app_stub.editor_windows = []
    app_stub.gif_editors = []
    app_stub._settings_window = None

    captured: dict = {}
    monkeypatch.setattr(SnapForgeApp, "_start_overlay",
                        lambda self, mode, delay: captured.setdefault("mode", mode))
    monkeypatch.setattr("snapforge.app.QTimer.singleShot",
                        lambda ms, callback: captured.setdefault("ms", ms))

    app_stub._ensure_overlay("region")
    assert captured.get("ms", 0) >= 300, (
        f"遮罩前等待仅 {captured.get('ms')}ms，短于 KWin 淡出动画（~250ms）")

    # 没有可见窗口时必须立即开始（保持旧的无延迟行为）
    captured.clear()
    app_stub.library.show()
    qapp.processEvents()
    app_stub._hide_app_windows()
    qapp.processEvents()
    app_stub._ensure_overlay("region")
    assert captured.get("mode") == "region", "无可见窗口时应立即开遮罩"


# --------------------------------------------------------------------------- #
# 录屏回填：旧录制文件补入「录屏」分组
# --------------------------------------------------------------------------- #
def _make_gif(path) -> None:
    from PIL import Image

    image = Image.new("RGBA", (32, 24), (200, 30, 30, 255))
    image.save(path, format="GIF")


def test_backfill_imports_existing_recordings(tmp_path, qapp):  # noqa: ARG001
    """启动回填：录制目录里从未入库的旧录屏文件要进「录屏」分组。

    录屏入库功能是后加的 —— 老用户的录屏文件只躺在磁盘上，
    「录屏」分组一直是空的（用户反馈：分组内容不还是没有）。
    """
    from snapforge.app import SnapForgeApp

    record_dir = tmp_path / "rec"
    record_dir.mkdir()
    _make_gif(record_dir / "old1.gif")
    _make_gif(record_dir / "old2.gif")
    (record_dir / "not-media.txt").write_text("x")

    settings = Settings()
    settings.record.directory = str(record_dir)
    store = HistoryStore(tmp_path / "h.db", image_dir=tmp_path / "img",
                         thumb_dir=tmp_path / "thumb")

    app_stub = SnapForgeApp.__new__(SnapForgeApp)
    app_stub.settings = settings
    app_stub.history = store

    app_stub._backfill_record_history()
    records = [item for item in store.list() if item.kind == "record"]
    assert len(records) == 2, f"应回填 2 条录屏，得到 {len(records)}"
    assert all(record.path.startswith(str(record_dir)) for record in records)

    # 幂等：再跑一遍不能产生重复
    app_stub._backfill_record_history()
    records = [item for item in store.list() if item.kind == "record"]
    assert len(records) == 2, "回填不幂等（产生重复记录）"


def test_qml_main_has_record_segment() -> None:
    """QML 主界面的分段列表必须包含「录屏」——它才是用户实际看到的界面。

    library.py 的 KIND_SEGMENTS 一直有录屏，但 QML Main.qml 里还有一份
    硬编码分段（漏了录屏），两套界面不同步就是这个后果。
    """
    from pathlib import Path

    main_qml = (Path(__file__).resolve().parent.parent
                / "snapforge" / "ui" / "qml" / "Main.qml")
    text = main_qml.read_text(encoding="utf-8")
    assert '["record", "录屏"]' in text, "QML 分段列表缺少录屏"


def test_qml_main_compiles_offscreen(qapp):  # noqa: ARG001
    """Main.qml 必须能完整编译（防止手改 QML 引入语法错误）。"""
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine, qmlRegisterSingletonType

    from snapforge.ui.qml_window import QML_DIR

    # Theme 是 QML 单例：与 QmlWindow.show 相同方式注册后再编译
    qmlRegisterSingletonType(QUrl.fromLocalFile(str(QML_DIR / "Theme.qml")),
                             "SnapForge.Theme", 1, 0, "Theme")
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(QML_DIR / "Main.qml")))
    assert not component.isError(), \
        "Main.qml 编译失败：" + "; ".join(e.toString() for e in component.errors()[:3])


def test_qml_batch_delete_dialog_flow(tmp_path, qapp):  # noqa: ARG001
    """端到端：勾选 → 「删除所选」→ 主题化确认框 → 记录真的被删。

    QML 的 win.records / checkedIds 都是 window 属性，可直接驱动；
    确认框按钮用 ThemedButton（text 属性定位），点击走 QMetaObject。
    """
    from PySide6.QtCore import QMetaObject, QObject
    from PySide6.QtGui import QImage
    from snapforge.app import SnapForgeApp
    from snapforge.ui.qml_window import QmlWindow

    store = HistoryStore(tmp_path / "h.db", image_dir=tmp_path / "img",
                         thumb_dir=tmp_path / "thumb")
    for color in (0xFF336699, 0xFF336699):
        image = QImage(40, 30, QImage.Format.Format_ARGB32)
        image.fill(color)
        store.add(image, kind="region", save_file=True)

    settings = Settings()
    app_stub = SnapForgeApp.__new__(SnapForgeApp)
    app_stub.settings = settings
    app_stub.history = store
    app_stub.theme = DARK
    app_stub.capabilities = None
    app_stub.pin_manager = None

    window = QmlWindow(app_stub, theme=DARK)
    assert window.show(), "QML 窗口加载失败"
    qapp.processEvents()
    root = window.root

    records = root.property("records")
    assert len(records) == 2, f"应显示 2 条记录，得到 {len(records)}"

    # 勾选全部 → 打开删除确认框
    root.setProperty("checkedIds", [r["id"] for r in records])
    dialogs = {d.property("title"): d for d in root.findChildren(QObject)
               if "Dialog" in d.metaObject().className()}
    dialog = dialogs["删除所选记录？"]
    dialog.open()
    qapp.processEvents()
    assert dialog.property("visible") is True

    # 点确认框里的「删除」
    confirm = next(b for b in dialog.findChildren(QObject)
                   if b.property("text") == "删除" and "ThemedButton" in b.metaObject().className())
    QMetaObject.invokeMethod(confirm, "click")
    qapp.processEvents()

    assert store.list() == [], "确认删除后记录仍在"
    checked = root.property("checkedIds")
    checked = checked.toVariant() if hasattr(checked, "toVariant") else (checked or [])
    assert list(checked) == [], "删除后勾选未清空"
    dialog.close()
    window.deleteLater()


# --------------------------------------------------------------------------- #
# 编辑入口分发：录屏媒体（GIF/视频）必须进 GIF 编辑器
# --------------------------------------------------------------------------- #
def _add_record_media(store: HistoryStore, directory, suffix: str):
    """入库一条指向真实媒体文件的录屏记录（历史里只存路径）。"""
    directory.mkdir(parents=True, exist_ok=True)
    media = directory / f"clip{suffix}"
    media.write_bytes(b"\x00")            # 只需存在，分发不看内容
    return store.add(_image(), kind=HistoryStore.KIND_RECORD, action="record",
                     source_path=str(media), save_file=False, source_app="录屏",
                     media_size=(64, 48))


def test_detail_edit_routes_record_media_to_gif_editor(library, monkeypatch):
    """详情面板点「编辑」：GIF/视频记录进 GIF 编辑器，静态截图进图片编辑器。

    旧实现详情按钮与卡片「编辑」都无条件走图片编辑器，录屏记录打开后
    看到的是第一帧的静态编辑（右键菜单反而是对的）。
    """
    from snapforge.ui.library import is_media_path

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(library, "_open_gif_editor_for",
                        lambda item: calls.append(("gif", item.path)))
    monkeypatch.setattr(library, "_open_editor_for",
                        lambda item: calls.append(("image", item.path)))

    for suffix in (".gif", ".mp4", ".mkv", ".webm"):
        item = _add_record_media(library.history, library.history.image_dir.parent,
                                 suffix)
        library.refresh()
        calls.clear()
        library._selected_ids = [item.id]
        library._detail_edit()
        assert is_media_path(item.path)
        assert calls == [("gif", item.path)], f"{suffix} 应进 GIF 编辑器"

    calls.clear()
    item = library.history.add(_image(), kind="region", action="copy", save_file=True)
    library.refresh()
    library._selected_ids = [item.id]
    library._detail_edit()
    assert calls == [("image", item.path)], "静态截图仍应进图片编辑器"


def test_card_edit_action_uses_same_dispatch(library, monkeypatch):
    """卡片悬停「编辑」与详情按钮共用 _open_best_editor_for 分发。"""
    calls: list[str] = []
    monkeypatch.setattr(library, "_open_gif_editor_for", lambda item: calls.append("gif"))
    monkeypatch.setattr(library, "_open_editor_for", lambda item: calls.append("image"))

    item = _add_record_media(library.history, library.history.image_dir.parent, ".mp4")
    library._on_card_action(item, "edit")
    assert calls == ["gif"]


def test_qml_bridge_open_editor_routes_media_to_gif_editor(tmp_path, qapp):  # noqa: ARG001
    """QML 主界面 openEditor 同样按媒体分发；视频不再被误报「原图已不存在」。"""
    from snapforge.ui.qml_bridge import UiBridge

    store = HistoryStore(tmp_path / "h.db", image_dir=tmp_path / "img",
                         thumb_dir=tmp_path / "thumb")
    opened: list[tuple[str, object]] = []

    class _Controller:
        def open_gif_editor(self, path):
            opened.append(("gif", path))
            return None

        def open_editor(self, image):
            opened.append(("image", image))

    bridge = UiBridge(_Controller(), history=store)

    video_item = _add_record_media(store, tmp_path, ".mp4")
    bridge.openEditor(video_item.id)
    assert opened == [("gif", video_item.path)], "视频记录应进 GIF 编辑器"

    gif_item = _add_record_media(store, tmp_path, ".gif")
    bridge.openEditor(gif_item.id)
    assert opened[-1] == ("gif", gif_item.path), "GIF 记录应进 GIF 编辑器"

    # 媒体文件被删：GIF 编辑器路径要给出可读提示而不是静默
    video_item.path and (tmp_path / "clip.mp4").unlink()
    opened.clear()
    bridge.openEditor(video_item.id)
    assert opened == [], "文件不存在时不该打开任何编辑器"


def test_qml_bridge_open_editor_static_image_unchanged(tmp_path, qapp):  # noqa: ARG001
    """静态截图的「编辑」行为保持不变：进图片编辑器。"""
    from snapforge.ui.qml_bridge import UiBridge

    store = HistoryStore(tmp_path / "h.db", image_dir=tmp_path / "img",
                         thumb_dir=tmp_path / "thumb")
    opened: list[str] = []

    class _Controller:
        def open_gif_editor(self, path):
            opened.append("gif")

        def open_editor(self, image):
            opened.append("image")

    bridge = UiBridge(_Controller(), history=store)
    item = store.add(_image(), kind="region", action="copy", save_file=True)
    bridge.openEditor(item.id)
    assert opened == ["image"]


def test_qml_capture_entry_uses_unified_settle(qapp, monkeypatch):  # noqa: ARG001
    """QML「开始截图」入口不得自带 hide+短延迟旁路。

    旧实现 bridge 里先 hide 再等 180ms 才调 controller —— 到达
    App._ensure_overlay 时窗口已隐藏，320ms 统一等待被跳过，
    遮罩背景里冻着整个截图库（KWin 淡出 ~250ms > 180ms）。
    现在必须经由 App.run_after_settle：窗口在等待前被隐藏、
    延迟 ≥ 300ms、回调指向正确的动作。
    """
    from snapforge.app import SnapForgeApp
    from snapforge.ui.qml_bridge import UiBridge
    from snapforge.ui.qml_window import QmlWindow

    app_stub = SnapForgeApp.__new__(SnapForgeApp)
    app_stub.overlay = None
    app_stub._pending_screens = None
    app_stub.library = QmlWindow(app_stub, theme=DARK)
    app_stub.library.show()
    app_stub.editor_windows = []
    app_stub.gif_editors = []
    app_stub._settings_window = None
    qapp.processEvents()
    assert app_stub.library.isVisible()

    bridge = UiBridge(app_stub)          # history 等字段走 controller 回退
    captured: dict = {}
    monkeypatch.setattr(SnapForgeApp, "_start_overlay",
                        lambda self, mode, delay: captured.setdefault("mode", mode))
    monkeypatch.setattr("snapforge.app.QTimer.singleShot",
                        lambda ms, callback: (captured.setdefault("ms", ms),
                                              captured.setdefault("cb", callback)))

    bridge.capture("region")

    assert app_stub.library.isVisible() is False, "QML 主窗口没有被隐藏"
    assert captured.get("ms", 0) >= 300, (
        f"统一等待只有 {captured.get('ms')}ms，短于 KWin 淡出动画")
    captured["cb"]()
    assert captured.get("mode") == "region", "回调没有指向正确的截图动作"
