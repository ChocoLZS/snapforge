"""QML 与 Python 核心之间的桥.

设计原则（照抄 ``docs/08-UI技术选型报告.md`` §6.1.2 的约束）：

* **只传可序列化的数据**。服务、窗口、QPixmap 这些活对象一律不过桥 —— 桥这边把
  ``HistoryItem`` 压成扁平 dict，QML 那边只认 JS 对象。
* **QML 不做业务判断**。搜索/筛选/排序全部走 :class:`HistoryStore`，QML 只负责画。
  这样「哪些记录应该显示」只有一处实现，不会出现两边规则不一致。
* **所有槽都可能被 QML 调用，必须自己兜异常**。QML 侧拿不到 Python 的栈回溯，
  一个未捕获异常会让整个界面静默失效。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal, Slot

from ..core.log import get_logger
from .library import is_media_path

log = get_logger(__name__)

__all__ = ["UiBridge"]

KIND_LABELS = {
    "region": "区域截图", "window": "窗口截图", "full": "全屏截图",
    "monitor": "单屏截图", "scroll": "长截图", "pin": "贴图记录",
    "import": "导入图片", "record": "录屏",
}


def _file_url(path: str) -> str:
    """本地路径 → QML ``Image.source`` 能用的 URL。

    QML 直接吃 ``/home/x/a.png`` 会当成相对路径而加载失败，必须给 ``file://``。
    """
    target = Path(path)
    return QUrl.fromLocalFile(str(target)).toString() if target.exists() else ""


def _relative(created_at: float) -> str:
    import time

    delta = time.time() - created_at
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{int(delta // 60)} 分钟前"
    if delta < 86400:
        return f"{int(delta // 3600)} 小时前"
    if delta < 86400 * 2:
        return "昨天"
    if delta < 86400 * 30:
        return f"{int(delta // 86400)} 天前"
    from datetime import datetime

    return datetime.fromtimestamp(created_at).strftime("%Y-%m-%d")


class UiBridge(QObject):
    """暴露给 QML 的 ``api`` 对象。"""

    #: 数据变了（历史记录增删、设置保存），QML 收到后应重新拉取
    changed = Signal()
    #: 需要提示用户（QML 显示 toast）
    toast = Signal(str)
    #: 请求切换主题
    themeChanged = Signal(bool)

    def __init__(self, controller, history=None, theme=None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.history = history if history is not None else getattr(controller, "history", None)
        self._theme = theme
        self._icons_cache: dict[str, str] = {}

    # ------------------------------------------------------------------ #
    # 主题 / 图标
    # ------------------------------------------------------------------ #
    @Slot(result=bool)
    def isDark(self) -> bool:  # noqa: N802
        """当前是否深色主题（``system`` 时跟随系统）。"""
        try:
            name = str(self.controller.settings.general.theme or "dark").lower()
        except Exception:  # noqa: BLE001
            return True
        if name == "light":
            return False
        if name == "system":
            return bool(self.controller._system_is_dark())  # noqa: SLF001
        return True

    @Slot(str, result=str)
    def iconSvg(self, name: str) -> str:  # noqa: N802
        """把一个图标渲染成 data-URI。

        复用 ``snapforge/ui/icons.py`` 里已有的 48 个 SVG —— 不在 QML 侧重画一遍，
        否则同一个图标会有两处定义，改一处忘一处。
        """
        cached = self._icons_cache.get(name)
        if cached is not None:
            return cached
        try:
            import base64

            from . import icons

            svg = icons._ICONS.get(name)  # type: ignore[attr-defined]
            if not svg:
                return ""
            markup = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
                      'fill="none" stroke="currentColor" stroke-width="1.8" '
                      'stroke-linecap="round" stroke-linejoin="round">' + svg + "</svg>")
            encoded = base64.b64encode(markup.encode()).decode()
            uri = f"data:image/svg+xml;base64,{encoded}"
        except Exception as exc:  # noqa: BLE001
            log.debug("图标 %s 生成失败：%s", name, exc)
            uri = ""
        self._icons_cache[name] = uri
        return uri

    @Slot(str, result=str)
    def iconDataUri(self, name: str) -> str:  # noqa: N802
        """带颜色的 SVG data-URI（QML 里 ``Image`` 不能改 SVG 描边色，只能生成）。"""
        cache_key = f"c:{name}"
        cached = self._icons_cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            import base64

            from . import icons

            svg = icons._ICONS.get(name)  # type: ignore[attr-defined]
            if not svg:
                return ""
            color = "#EDEFF4" if self.isDark() else "#17181A"
            markup = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
                      f'fill="none" stroke="{color}" stroke-width="1.8" '
                      f'stroke-linecap="round" stroke-linejoin="round">{svg}</svg>')
            uri = "data:image/svg+xml;base64," + base64.b64encode(markup.encode()).decode()
        except Exception as exc:  # noqa: BLE001
            log.debug("图标 %s 生成失败：%s", name, exc)
            uri = ""
        self._icons_cache[cache_key] = uri
        return uri

    # ------------------------------------------------------------------ #
    # 设置
    # ------------------------------------------------------------------ #
    @Slot(result="QVariantList")
    def settingsSpec(self):  # noqa: N802
        """整份设置规格（分类 → 分组 → 行）。

        快捷键页的行是**动态生成**的：动作清单来自 ``HOTKEY_HANDLERS``，
        当前键位来自配置。这样新增一个热键动作不需要动设置界面。
        """
        from ..core.config import HOTKEY_ACTIONS
        from .settings_spec import spec_for_qml

        hotkeys: list[tuple[str, str, str]] = []
        try:
            # settings.hotkeys 是 **dict**（action → 键位），不是对象，
            # 所以只能 .get()，不能 getattr()
            bindings = self.controller.settings.hotkeys or {}
            for action, label in HOTKEY_ACTIONS.items():
                hotkeys.append((action, label, str(bindings.get(action, "") or "")))
        except Exception as exc:  # noqa: BLE001 - 快捷键读不到不该让整页设置打不开
            log.debug("读取快捷键失败：%s", exc)
        return spec_for_qml(hotkeys=hotkeys)

    @Slot(str, str, result=bool)
    def setHotkey(self, action: str, accelerator: str) -> bool:  # noqa: N802
        """改一个热键并**立刻重新注册** —— 否则用户要重启才生效。"""
        from ..core.config import HOTKEY_ACTIONS

        if action not in HOTKEY_ACTIONS:
            return False
        settings = self.controller.settings
        if accelerator:
            settings.hotkeys[action] = str(accelerator)
        else:
            settings.hotkeys.pop(action, None)     # 留空 = 不注册该快捷键
        settings.save_to_disk()
        try:
            self.controller.reload_hotkeys()
        except Exception as exc:  # noqa: BLE001
            log.warning("重新注册热键失败：%s", exc)
            return False
        self.toast.emit(f"{HOTKEY_ACTIONS[action]} → {accelerator or '未设置'}")
        return True

    @Slot(str, result="QVariant")
    def settingValue(self, key: str):  # noqa: N802
        from .settings_spec import dotted_get

        try:
            value = dotted_get(self.controller.settings, key)
        except Exception as exc:  # noqa: BLE001
            log.debug("读取设置 %s 失败：%s", key, exc)
            return None
        return value

    @Slot("QVariantMap", result=bool)
    def applySettings(self, values) -> bool:  # noqa: N802
        """批量写回设置。

        QML 侧一次提交整页的改动（而不是每改一个控件就回写一次），
        这样"应用/取消"的语义才成立，也避免频繁触发配置落盘。
        """
        from .settings_spec import dotted_set

        settings = self.controller.settings
        changed_groups: set[str] = set()
        failed: list[str] = []
        for key, value in dict(values or {}).items():
            if dotted_set(settings, str(key), value):
                changed_groups.add(str(key).split(".", 1)[0])
            else:
                failed.append(str(key))
        if failed:
            log.warning("这些设置项写入失败（键不存在或类型不符）：%s", failed)
        try:
            settings.save_to_disk()
        except Exception as exc:  # noqa: BLE001
            log.error("保存配置失败：%s", exc)
            return False
        for group in changed_groups or {"*"}:
            try:
                self.controller._on_settings_applied(group)  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001
                log.debug("应用设置分组 %s 失败：%s", group, exc)
        self.changed.emit()
        return not failed

    @Slot(str, result=str)
    def pickDirectory(self, current: str) -> str:  # noqa: N802
        """打开目录选择框；用户取消则返回原值（QML 侧据此判断"没改"）。"""
        from PySide6.QtWidgets import QFileDialog

        chosen = QFileDialog.getExistingDirectory(None, "选择目录", current or str(Path.home()))
        return chosen or current

    @Slot(str, result=str)
    def pickFile(self, current: str) -> str:  # noqa: N802
        from PySide6.QtWidgets import QFileDialog

        chosen, _ = QFileDialog.getOpenFileName(None, "选择文件", current or str(Path.home()))
        return chosen or current

    @Slot(str, str, result=str)
    def pickColor(self, current: str, title: str) -> str:  # noqa: N802
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QColorDialog

        chosen = QColorDialog.getColor(QColor(current or "#FFFFFF"), None,
                                       title or "选择颜色")
        return chosen.name() if chosen.isValid() else current

    @Slot(int, result=str)
    def keyName(self, qt_key: int) -> str:
        """把 Qt 的按键枚举转成 X11 keysym 名称（``Ctrl+Alt+A`` 里的 ``A``）。

        必须在 Python 侧转：QML 只给得到 ``event.key`` 这个数字，
        而注册热键需要的是 keysym 名字。转不出来就返回空串，
        QML 那边会提示"需要修饰键"而不是录进一个无效组合。
        """
        from PySide6.QtCore import Qt

        try:
            key = Qt.Key(int(qt_key))
        except ValueError:
            return ""
        if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            return chr(ord("A") + (key - Qt.Key.Key_A))
        if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
            return chr(ord("0") + (key - Qt.Key.Key_0))
        if Qt.Key.Key_F1 <= key <= Qt.Key.Key_F35:
            return f"F{key - Qt.Key.Key_F1 + 1}"
        specials = {
            Qt.Key.Key_Comma: "comma", Qt.Key.Key_Period: "period",
            Qt.Key.Key_Slash: "slash", Qt.Key.Key_Semicolon: "semicolon",
            Qt.Key.Key_Apostrophe: "apostrophe", Qt.Key.Key_BracketLeft: "bracketleft",
            Qt.Key.Key_BracketRight: "bracketright", Qt.Key.Key_Backslash: "backslash",
            Qt.Key.Key_Minus: "minus", Qt.Key.Key_Equal: "equal",
            Qt.Key.Key_QuoteLeft: "grave", Qt.Key.Key_Space: "space",
            Qt.Key.Key_Return: "Return", Qt.Key.Key_Enter: "Return",
            Qt.Key.Key_Tab: "Tab", Qt.Key.Key_Home: "Home", Qt.Key.Key_End: "End",
            Qt.Key.Key_PageUp: "Prior", Qt.Key.Key_PageDown: "Next",
            Qt.Key.Key_Insert: "Insert", Qt.Key.Key_Delete: "Delete",
            Qt.Key.Key_Left: "Left", Qt.Key.Key_Right: "Right",
            Qt.Key.Key_Up: "Up", Qt.Key.Key_Down: "Down",
        }
        return specials.get(key, "")

    @Slot()
    def resetHotkeys(self) -> None:  # noqa: N802
        """把全部快捷键恢复成默认值，并重新注册。"""
        from ..core.config import DEFAULT_HOTKEYS

        settings = self.controller.settings
        settings.hotkeys = dict(DEFAULT_HOTKEYS)
        settings.save_to_disk()
        try:
            self.controller.reload_hotkeys()
        except Exception as exc:  # noqa: BLE001
            log.warning("恢复默认快捷键后重新注册失败：%s", exc)
            self.toast.emit("已恢复默认值，但重新注册失败")
            self.changed.emit()
            return
        self.toast.emit("已恢复默认快捷键")
        self.changed.emit()

    @Slot()
    def openConfigFolder(self) -> None:  # noqa: N802
        from ..core.clipboard import open_folder
        from ..core.paths import config_dir

        open_folder(config_dir())

    # ------------------------------------------------------------------ #
    # 历史记录
    # ------------------------------------------------------------------ #
    @Slot(result="QVariantMap")
    def stats(self):  # noqa: ANN201
        try:
            data = self.history.stats() if self.history else {}
            usage = (self.history.disk_usage() / (1024 * 1024)) if self.history else 0.0
            return {"total": int(data.get("total", 0)),
                    "favorites": int(data.get("favorites", 0)),
                    "mb": round(float(usage), 1)}
        except Exception as exc:  # noqa: BLE001
            log.warning("stats 失败：%s", exc)
            return {"total": 0, "favorites": 0, "mb": 0.0}

    @Slot(str, str, bool, int, result="QVariantList")
    def items(self, search: str, kind: str, favorites_only: bool, limit: int):  # noqa: N802, ANN201
        """拉取历史记录列表（扁平化，只含 QML 需要画的字段）。"""
        if self.history is None:
            return []
        try:
            records = self.history.list(limit=int(limit) or 200, search=search or "",
                                        kind=kind or "",
                                        favorites_only=bool(favorites_only))
        except Exception as exc:  # noqa: BLE001
            log.warning("读取历史失败：%s", exc)
            return []
        out = []
        for item in records:
            out.append({
                "id": int(item.id),
                "thumb": _file_url(item.thumb or item.path),
                "full": _file_url(item.path),
                "relative": _relative(item.created_at),
                "exact": item.datetime_text(),
                "size": item.size_text(),
                "width": int(item.width),
                "height": int(item.height),
                "kind": item.kind,
                "kindLabel": KIND_LABELS.get(item.kind, item.kind),
                "action": item.action,
                "sourceApp": item.source_app or "",
                "favorite": bool(item.favorite),
                "pinned": bool(item.pinned),
                "exists": bool(item.exists),
                "ocr": (item.ocr_text or "").strip()[:400],
                "path": item.path or "",
            })
        return out

    @Slot(int, result="QVariantMap")
    def item(self, item_id: int):  # noqa: ANN201, N802
        for entry in self.items("", "", False, 400):
            if entry["id"] == int(item_id):
                return entry
        return {}

    # ------------------------------------------------------------------ #
    # 记录动作
    # ------------------------------------------------------------------ #
    def _load(self, item_id: int):  # noqa: ANN201
        if self.history is None:
            return None, None
        record = self.history.get(int(item_id))
        if record is None:
            return None, None
        return record, record.load_image()

    @Slot(int)
    def openEditor(self, item_id: int) -> None:  # noqa: N802
        """「编辑」统一分发：录屏媒体（GIF/视频）进 GIF 编辑器，静态图进图片编辑器。

        媒体判断必须先于图片加载 —— 视频的 ``load_image()`` 拿到的是空图，
        先判空会把视频记录误报成「原图已不存在」。
        """
        record, _ = self._load(item_id)
        if record is None:
            self.toast.emit("原图已不存在")
            return
        if is_media_path(record.path):
            if not Path(record.path).exists():
                self.toast.emit("文件已不存在")
                return
            self.controller.open_gif_editor(record.path)
            return
        image = record.load_image()
        if image is None or image.isNull():
            self.toast.emit("原图已不存在")
            return
        self.controller.open_editor(image)

    @Slot(int)
    def pin(self, item_id: int) -> None:
        record, image = self._load(item_id)
        if image is None or image.isNull():
            self.toast.emit("原图已不存在")
            return
        self.controller.pin_manager.create(image)
        self.toast.emit("已贴到屏幕")

    @Slot(int)
    def runOcr(self, item_id: int) -> None:  # noqa: N802
        record, image = self._load(item_id)
        if image is None or image.isNull():
            self.toast.emit("原图已不存在")
            return
        self.controller.run_ocr(image)

    @Slot("QVariantList")
    def copyMany(self, ids) -> None:  # noqa: N802
        from ..core.clipboard import set_clipboard_image

        count = 0
        last = None
        for raw in ids or []:
            record, image = self._load(int(raw))
            if image is not None and not image.isNull():
                last = (image, record)
                count += 1
        if last is not None:
            record, image = last[1], last[0]
            set_clipboard_image(image, path=Path(record.path) if record.path else None)
        self.toast.emit(f"已复制 {count} 张图片" if count else "没有可复制的图片")

    @Slot("QVariantList")
    def remove(self, ids) -> None:  # noqa: N802
        if self.history is None:
            return
        removed = 0
        for raw in ids or []:
            try:
                if self.history.delete(int(raw)):
                    removed += 1
            except Exception as exc:  # noqa: BLE001
                log.debug("删除 %s 失败：%s", raw, exc)
        self.changed.emit()
        self.toast.emit(f"已移除 {removed} 条记录")

    @Slot(int, result=bool)
    def toggleFavorite(self, item_id: int) -> bool:  # noqa: N802
        if self.history is None:
            return False
        try:
            state = self.history.toggle_favorite(int(item_id))
        except Exception as exc:  # noqa: BLE001
            log.debug("收藏切换失败：%s", exc)
            return False
        self.changed.emit()
        return bool(state)

    @Slot(int)
    def reveal(self, item_id: int) -> None:
        from ..core.clipboard import open_folder

        record, _image = self._load(item_id)
        if record is not None and record.path:
            open_folder(record.path)

    @Slot(int)
    def copyPath(self, item_id: int) -> None:
        from ..core.clipboard import set_clipboard_text

        record, _image = self._load(item_id)
        if record is not None and record.path:
            set_clipboard_text(record.path)
            self.toast.emit("已复制文件路径")

    @Slot(str)
    def clearHistory(self, mode: str) -> None:
        if self.history is None:
            return
        try:
            keep_special = mode != "all"
            removed = self.history.clear(keep_favorites=keep_special,
                                         keep_pinned=keep_special)
        except Exception as exc:  # noqa: BLE001
            log.warning("清空历史失败：%s", exc)
            self.toast.emit("清空失败")
            return
        self.changed.emit()
        self.toast.emit(f"已清理 {removed} 条记录")

    # ------------------------------------------------------------------ #
    # 截图动作
    # ------------------------------------------------------------------ #
    @Slot(str)
    def capture(self, mode: str) -> None:
        handler = {
            "region": "capture_region",
            "window": "capture_window",
            "full": "capture_fullscreen",
            "repeat": "capture_repeat",
            "delay": "capture_delayed",
            "scroll": "capture_scroll",
            "record": "record_region",
            "record-full": "record_fullscreen",
            "ocr": "ocr_region",
            "clipboard": "capture_clipboard",
            "pin-clipboard": "pin_clipboard",
        }.get(mode)
        if handler is None:
            log.debug("未知截图动作 %s", mode)
            return
        # 隐藏主窗口 + 等待淡出动画，统一由 App.run_after_settle 处理。
        # **不要**在这里自己 hide()+短延迟：那会绕开 App 的统一等待，
        # 遮罩背景里会残留整个界面（实测 KWin 淡出 ~250ms > 180ms）。
        self.controller.run_after_settle(
            lambda: getattr(self.controller, handler)())

    @Slot()
    def openSettings(self) -> None:  # noqa: N802
        self.controller.open_settings()

    @Slot()
    def quitApp(self) -> None:  # noqa: N802
        self.controller.quit()

    # ------------------------------------------------------------------ #
    @Slot()
    def refresh(self) -> None:
        self.changed.emit()
