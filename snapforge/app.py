"""应用控制器：托盘、全局热键、抓屏流程编排、各窗口生命周期.

职责边界：
* 本模块负责“把用户意图变成一个动作”，不实现具体抓屏/标注算法；
* 所有窗口都通过信号与本控制器通信，控制器持有唯一一份 Settings / HistoryStore / PinManager；
* 任何可选子系统（OCR / 录屏 / 长截图）缺失时都优雅降级，不影响截图主流程。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QImage
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from .core.capture import KIND_IMPORT, KIND_REGION, Capture, CaptureManager
from .core.clipboard import clipboard_image, set_clipboard_image
from .core.config import Settings
from .core.exporter import ExportOptions, export_image
from .core.history import HistoryStore
from .core.ipc import SingleInstance
from .core.log import get_logger, setup_logging
from .core.paths import ensure_all
from .core.platform import Capabilities, detect_capabilities
from .ui import icons
from .ui.editor import EditorWindow
from .ui.ocr_dialog import OcrResultWindow
from .ui.overlay import CaptureOverlay
from .ui.pin import PinManager
from .ui.theme import DARK, LIGHT, Theme, apply_theme
from .ui.widgets.toast import toast

log = get_logger(__name__)

__all__ = ["SnapForgeApp", "create_app", "HOTKEY_HANDLERS"]

#: 全局热键动作名 -> :class:`SnapForgeApp` 方法名
HOTKEY_HANDLERS: dict[str, str] = {
    "capture_region": "capture_region",
    "capture_full": "capture_fullscreen",
    "capture_window": "capture_window",
    "capture_repeat": "capture_repeat",
    "capture_delayed": "capture_delayed",
    "record_region": "record_region",
    "record_full": "record_fullscreen",
    "record_toggle": "toggle_recording",
    "pin_clipboard": "pin_clipboard",
    "ocr_region": "ocr_region",
    "ocr_clipboard": "ocr_clipboard",
    "history": "open_library",
    "settings": "open_settings",
    "scroll_capture": "capture_scroll",
    "show_all_pins": "toggle_all_pins",
}


class SnapForgeApp(QObject):
    """应用级控制器（单例语义，由 :func:`create_app` 创建）。"""

    capture_finished = Signal(object, str)  # Capture, action
    hotkey_pressed = Signal(str)            # 全局热键（从监听线程切回 GUI 线程）

    def __init__(self, application: QApplication) -> None:
        super().__init__()
        ensure_all()
        self.application = application
        self.settings = Settings().load()
        setup_logging(self.settings.advanced.log_level)
        self.capabilities: Capabilities = detect_capabilities()
        self.theme: Theme = self._build_theme()
        self.history = HistoryStore()
        self.capture_manager = CaptureManager(prefer_native=self.settings.advanced.native_x11_capture)
        self.pin_manager = PinManager(self.settings, self.theme, history=self.history,
                                      controller=self)
        self.overlay: CaptureOverlay | None = None
        # 连拍时复用堆空间；空闲后再归还 Qt 大图和窗口缓冲区释放的页。
        self._capture_idle = QTimer(self)
        self._capture_idle.setSingleShot(True)
        self._capture_idle.setInterval(800)
        self._capture_idle.timeout.connect(self._trim_capture_memory)
        self.editor_windows: list[EditorWindow] = []
        self.gif_editors: list = []
        self.ocr_windows: list[OcrResultWindow] = []
        self.library = None
        self.recorder_controller = None
        self._backfill_record_history()
        self.scroll_controller = None
        self.tray: QSystemTrayIcon | None = None
        self._quitting = False
        self._hotkeys = None
        self._pending_action = "copy"

        self.hotkey_pressed.connect(self._dispatch_hotkey)
        self._failed_hotkeys: list[str] = []
        self._ipc = SingleInstance(parent=self)
        self._ipc_pending: dict | None = None
        if self.settings.advanced.single_instance and self._ipc.listen():
            self._ipc.message_received.connect(self._on_ipc_message)
        self._build_tray()
        self._install_hotkeys()
        self._prune_history()
        if self.settings.pin.remember_transform:
            QTimer.singleShot(600, self.pin_manager.restore_state)

    # ------------------------------------------------------------------ #
    # 主题与外观
    # ------------------------------------------------------------------ #
    def _build_theme(self) -> Theme:
        name = (self.settings.general.theme or "dark").lower()
        if name == "system":
            name = "dark" if self._system_is_dark() else "light"
        theme = LIGHT if name == "light" else DARK
        accent = self.settings.general.accent
        if accent and accent != theme.accent:
            theme = theme.derive(accent=accent)
        return apply_theme(self.application, theme)

    @staticmethod
    def _system_is_dark() -> bool:
        try:
            from PySide6.QtGui import QGuiApplication

            hints = QGuiApplication.styleHints()
            scheme = hints.colorScheme()
            return scheme == Qt.ColorScheme.Dark
        except Exception:  # noqa: BLE001
            return True

    def reload_theme(self) -> None:
        """设置变更后重建主题（已打开的窗口保持原样，新窗口使用新主题）。"""
        self.theme = self._build_theme()
        self.pin_manager.theme = self.theme

    # ------------------------------------------------------------------ #
    # 进程间通信（第二次启动 / 脚本调用）
    # ------------------------------------------------------------------ #
    def _on_ipc_message(self, message: dict) -> None:
        command = str(message.get("command", ""))
        log.debug("处理 IPC 命令：%s", command)
        if command == "capture":
            self._ipc_pending = message
            mode = str(message.get("mode", "region"))
            delay = int(message.get("delay", 0) or 0)
            screens = str(message.get("screen", "") or "") or None
            self._ensure_overlay(mode, delay=delay, screens=screens)
            return
        if command == "activate":
            # 先回包再打开窗口：打开截图库要读缩略图，可能耗时数百毫秒，
            # 若先做动作再回包，调用方（例如 snapforge capture）会等超时。
            self._ipc.respond({"ok": True})
            if message.get("show", True):
                QTimer.singleShot(0, self.open_library)
            return
        self._ipc.respond({"ok": True, "delegated": True, "command": command})
        if command == "open_library":
            self.open_library()
        elif command == "open_settings":
            self.open_settings()
        elif command == "pin_clipboard":
            self.pin_clipboard()
        elif command == "ocr_region":
            self.ocr_region()
        elif command == "record_region":
            self.record_region()
        elif command == "scroll_capture":
            self.capture_scroll()
        elif command == "show_pins":
            self.pin_manager.show_all()
        elif command == "quit":
            self._ipc.respond({"ok": True})
            self.quit()
            return
        else:
            self._ipc.respond({"ok": False, "error": f"未知命令：{command}"})

    def _respond_capture(self, capture: Capture | None, action: str) -> None:
        """把 IPC 截图请求的结果回写给调用方。"""
        request, self._ipc_pending = self._ipc_pending, None
        if request is None:
            return
        if capture is None or not capture.is_valid:
            self._ipc.respond({"ok": False, "reason": "cancelled"})
            return
        saved: str | None = None
        output = request.get("output")
        if not request.get("no_save"):
            if output:
                from .core.exporter import save_image

                if save_image(capture.image, output):
                    saved = str(output)
            else:
                path = self._save_capture(capture, silent=True)
                saved = str(path) if path else None
        if request.get("copy"):
            set_clipboard_image(capture.image, path=Path(saved) if saved else None)
        if request.get("pin"):
            self.pin_manager.create_capture(capture)
        if request.get("edit"):
            self.open_editor(capture)
        self._ipc.respond({
            "ok": True,
            "path": saved,
            "size": [capture.width, capture.height],
            "rect": list(capture.rect),
            "kind": capture.kind,
            "action": action,
            "window": (capture.window.title if capture.window else None),
        })

    # ------------------------------------------------------------------ #
    # 托盘
    # ------------------------------------------------------------------ #
    def _build_tray(self) -> None:
        if not self.settings.general.show_tray_icon:
            log.info("设置里关闭了托盘图标")
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            # 没有托盘时不能再“隐身运行”，否则用户既看不到窗口也找不到进程。
            # 退化为普通窗口应用：关掉最后一个窗口就退出。
            log.warning("当前桌面没有系统托盘，SnapForge 将以普通窗口模式运行（关闭窗口即退出）")
            self.application.setQuitOnLastWindowClosed(True)
            self._tray_unavailable = True
            return
        tray = QSystemTrayIcon(icons.app_icon(), self)
        tray.setToolTip("SnapForge 闪构 · 截图 / 标注 / 贴图 / 录屏")
        tray.setContextMenu(self._build_tray_menu())
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray = tray
        self._tray_notice_shown = False
        log.info("系统托盘图标已就绪（%s）", tray.toolTip())

    def _build_tray_menu(self) -> QMenu:
        menu = QMenu()
        def add(text: str, icon_name: str, slot, shortcut: str = "") -> QAction:  # type: ignore[no-untyped-def]
            action = QAction(icons.icon(icon_name, self.theme.text, 16), text, menu)
            action.triggered.connect(lambda _=False: slot())
            if shortcut:
                action.setShortcut(shortcut)
            menu.addAction(action)
            return action

        # 单一截图入口：悬浮工具条本身就是完整的模式/动作选择器
        # （区域/窗口/全屏/单屏/重复/延时 + 复制/保存/贴图/编辑器/OCR/长截图/录屏），
        # 托盘里罗列八个入口只会让菜单变长 —— 其中四个开的是同一个框选遮罩。
        # 直接路径仍然保留：全局热键（Ctrl+Alt+A/W/F/S/L/O）与主窗口侧栏。
        add("开始截图", "region", self.capture_region)
        add("从剪贴板导入", "clipboard", self.capture_clipboard)
        menu.addSeparator()
        add("显示 / 隐藏主窗口", "window", self.toggle_library)
        add("截图库", "history", self.open_library)
        add("设置", "settings", self.open_settings)
        menu.addSeparator()
        pin_menu = menu.addMenu(icons.icon("pin", self.theme.text, 16), "贴图管理")
        pin_action = QAction("显示全部贴图", pin_menu)
        pin_action.triggered.connect(self.pin_manager.show_all)
        pin_menu.addAction(pin_action)
        for label, enabled in (("开启鼠标穿透", True), ("关闭鼠标穿透", False)):
            action = QAction(label, pin_menu)
            action.triggered.connect(lambda _=False, v=enabled: self.pin_manager.set_click_through_all(v))
            pin_menu.addAction(action)
        close_all = QAction("关闭全部贴图", pin_menu)
        close_all.triggered.connect(lambda: self._toast(f"已关闭 {self.pin_manager.close_all()} 张贴图"))
        pin_menu.addAction(close_all)
        menu.addSeparator()
        add("关于 SnapForge", "info", self.show_about)
        add("退出", "power", self.quit)
        return menu

    def toggle_library(self, *_args) -> None:  # type: ignore[no-untyped-def]
        """托盘菜单用：主窗口开着就收起来，收起了就显示出来。"""
        if self.library is not None and self.library.isVisible():
            self.library.hide()
        else:
            self.open_library()

    def notify_resident(self) -> None:
        """关闭最后一个窗口时提示“仍在托盘常驻”（每次运行只提示一次）。"""
        if self._quitting or self.tray is None or getattr(self, "_tray_notice_shown", True):
            return
        self._tray_notice_shown = True
        self.tray.showMessage(
            "SnapForge 仍在后台常驻",
            "图标在任务栏右下角的托盘里（点小箭头展开即可看到）。\n"
            "随时按 Ctrl+Alt+A 截图，右键图标可打开菜单。",
            QSystemTrayIcon.MessageIcon.Information, 4000)

    def _on_tray_activated(self, reason) -> None:  # type: ignore[no-untyped-def]
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.capture_region()
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open_library()

    def refresh_tray_menu(self) -> None:
        if self.tray is not None:
            self.tray.setContextMenu(self._build_tray_menu())

    # ------------------------------------------------------------------ #
    # 全局热键
    # ------------------------------------------------------------------ #
    def _install_hotkeys(self) -> None:
        if not self.settings.advanced.enable_global_hotkeys:
            return
        try:
            from .core.x11 import HotkeyManager
        except ImportError as exc:
            log.warning("全局热键不可用：%s", exc)
            return
        bindings: dict[str, str] = {}
        for name, sequence in self.settings.hotkeys.items():
            if not sequence or not self.settings.hotkeys_enabled.get(name, True):
                continue
            if name in HOTKEY_HANDLERS:
                bindings[name] = sequence
        if not bindings:
            return
        try:
            manager = HotkeyManager(self._on_hotkey)
            failed = manager.start(bindings)
        except Exception as exc:  # noqa: BLE001
            log.warning("初始化全局热键失败：%s", exc)
            return
        self._hotkeys = manager
        log.info("已注册 %d 个全局热键%s", len(bindings) - len(failed),
                 f"，失败：{failed}" if failed else "")
        self._failed_hotkeys = failed

    def _on_hotkey(self, action: str) -> None:
        """热键回调运行在监听线程，用信号切回 GUI 线程执行。"""
        self.hotkey_pressed.emit(action)

    def _dispatch_hotkey(self, action: str) -> None:
        if action == "pin-esc-close":
            if self.pin_manager is not None:
                self.pin_manager.close_hovered()
            return
        handler = HOTKEY_HANDLERS.get(action)
        if handler is None:
            return
        try:
            getattr(self, handler)()
        except Exception as exc:  # noqa: BLE001
            log.error("执行热键动作 %s 失败：%s", action, exc)

    def reload_hotkeys(self) -> None:
        if self._hotkeys is not None:
            try:
                self._hotkeys.stop()
            except Exception:  # noqa: BLE001
                pass
            self._hotkeys = None
        self._install_hotkeys()

    # ------------------------------------------------------------------ #
    # 截图流程
    # ------------------------------------------------------------------ #
    #: 点开始截图后等应用窗口消失的延迟。KWin 对取消映射的窗口有 ~250ms 的
    #: 淡出动画（compositor 效果），180ms 时截图背景仍会抓到窗口残影
    #: （用户反馈的"截图上有软件界面阴影"）；320ms 覆盖默认动画时长。
    _OVERLAY_SETTLE_MS = 320

    def _ensure_overlay(self, mode: str, *, delay: int = 0, screens: str | None = None) -> None:
        if self.overlay is not None:
            log.debug("已有截图会话进行中，忽略新的请求")
            return
        self._pending_screens = screens
        self.run_after_settle(lambda: self._start_overlay(mode, delay))

    def run_after_settle(self, callback) -> None:  # noqa: ANN001
        """隐藏所有应用窗口，等它们的淡出动画播完后再执行 ``callback``。

        **所有**截屏入口（遮罩截图、录屏、全屏录屏、滚动、OCR…）都必须经由
        本方法启动 —— 任何自己 hide()+固定短延迟的旁路都会绕开统一的等待，
        把窗口残影冻进截图背景（实测：QML 入口自带 180ms 预延迟，短于
        KWin 的 ~250ms 淡出，导致遮罩背景里留着整个截图库界面）。
        """
        if self._hide_app_windows():
            QTimer.singleShot(self._OVERLAY_SETTLE_MS, callback)
        else:
            callback()

    def _hide_app_windows(self) -> bool:
        """隐藏所有带阴影的应用窗口（截图背景不应包含它们自己）。

        贴图（pin）**不隐藏**：钉在屏幕上的内容本来就是用户想截的画面。
        返回是否有窗口被隐藏（决定是否需要等待淡出）。
        """
        surfaces = []
        if self.library is not None and self.library.isVisible():
            surfaces.append(self.library)
        surfaces.extend(window for window in self.editor_windows if window.isVisible())
        surfaces.extend(window for window in getattr(self, "gif_editors", [])
                        if window.isVisible())
        settings_window = getattr(self, "_settings_window", None)
        if settings_window is not None and settings_window.isVisible():
            surfaces.append(settings_window)
        # 右下角 toast 也是独立窗口，会被一起冻进截图背景
        try:
            from .ui.widgets.toast import Toast

            surfaces.extend(toast for toast in Toast._active if toast.isVisible())  # noqa: SLF001
        except Exception:  # noqa: BLE001 - toast 只是锦上添花
            pass
        for window in surfaces:
            window.hide()
        return bool(surfaces)

    def _start_overlay(self, mode: str, delay: int) -> None:
        screens = getattr(self, "_pending_screens", None)
        self._capture_idle.stop()
        overlay = CaptureOverlay(self.capture_manager, self.settings, self.theme,
                                 screens=screens,
                                 default_action=self._pending_action)
        self.overlay = overlay
        overlay.finished.connect(self._on_capture_finished)
        overlay.start(mode, delay=delay)

    def capture_region(self, *_args) -> None:  # type: ignore[no-untyped-def]
        self._pending_action = "copy"
        self._ensure_overlay("region")

    def capture_window(self, *_args) -> None:  # type: ignore[no-untyped-def]
        self._pending_action = "copy"
        self._ensure_overlay("window")

    def capture_fullscreen(self, *_args) -> None:  # type: ignore[no-untyped-def]
        self._pending_action = "copy"
        self._ensure_overlay("full")

    def capture_repeat(self, *_args) -> None:  # type: ignore[no-untyped-def]
        self._pending_action = "copy"
        self._ensure_overlay("repeat")

    def capture_delayed(self, *_args) -> None:  # type: ignore[no-untyped-def]
        self._pending_action = "copy"
        self._ensure_overlay("region", delay=max(3, self.settings.capture.default_delay))

    def capture_clipboard(self, *_args) -> None:  # type: ignore[no-untyped-def]
        image = clipboard_image()
        if image.isNull():
            self._toast("剪贴板里没有图片")
            return
        capture = Capture(image=image, kind=KIND_IMPORT)
        self._handle_capture(capture, "editor")

    def capture_scroll(self, *_args) -> None:  # type: ignore[no-untyped-def]
        self._pending_action = "scroll"
        self._ensure_overlay("region")

    def ocr_region(self, *_args) -> None:  # type: ignore[no-untyped-def]
        self._pending_action = "ocr"
        self._ensure_overlay("region")

    def record_region(self, *_args) -> None:  # type: ignore[no-untyped-def]
        controller = self._ensure_recorder()
        if controller is None:
            return
        self._pending_action = "record"
        self._ensure_overlay("region")

    def record_fullscreen(self, *_args) -> None:  # type: ignore[no-untyped-def]
        controller = self._ensure_recorder()
        if controller is None:
            return
        controller.start_fullscreen()

    def ocr_clipboard(self, *_args) -> None:  # type: ignore[no-untyped-def]
        image = clipboard_image()
        if image.isNull():
            self._toast("剪贴板里没有图片")
            return
        self.run_ocr(image)

    def toggle_recording(self, *_args) -> None:  # type: ignore[no-untyped-def]
        controller = self.recorder_controller
        if controller is not None and controller.is_active():
            controller.stop()
        else:
            self.record_region()

    def toggle_all_pins(self, *_args) -> None:  # type: ignore[no-untyped-def]
        if not self.pin_manager.windows:
            self._toast("当前没有贴图")
            return
        visible = any(window.isVisible() for window in self.pin_manager.windows)
        if visible:
            for window in self.pin_manager.windows:
                window.hide()
            self._toast("已隐藏全部贴图")
        else:
            self.pin_manager.show_all()
            self._toast("已显示全部贴图")

    def pin_clipboard(self, *_args) -> None:  # type: ignore[no-untyped-def]
        image = clipboard_image()
        if image.isNull():
            self._toast("剪贴板里没有图片")
            return
        self.pin_manager.create(image)

    # ------------------------------------------------------------------ #
    def _trim_capture_memory(self) -> None:
        import ctypes

        # glibc 可能长期保留已释放的多屏缓冲区。其他 libc 没有此接口时跳过。
        trim = getattr(ctypes.CDLL(None), "malloc_trim", None)
        if trim is not None:
            trim(ctypes.c_size_t(0))

    def _on_capture_finished(self, capture: Capture | None, action: str) -> None:
        if action == "restart-delay":
            return  # 倒计时结束后仍由同一个遮罩控制器继续截图
        self.overlay = None
        self._capture_idle.start()
        if self._ipc_pending is not None:
            self._respond_capture(capture, action)
            return
        if action == "record-fullscreen" and capture is None:
            # 工具条录屏快速菜单发起的全屏录制：无需截图，遮罩已退出
            controller = self._ensure_recorder()
            if controller is not None:
                controller.start_fullscreen()
            return
        if self.library is not None and not self.library.isVisible() and self.settings.general.start_minimized:
            pass
        if capture is None or not capture.is_valid:
            log.debug("截图已取消")
            return
        if action == "cancel":
            return
        self._handle_capture(capture, action)

    def _handle_capture(self, capture: Capture, action: str) -> None:
        self.capture_finished.emit(capture, action)
        image = capture.image

        if action == "editor":
            self.open_editor(capture)
            return
        if action == "pin":
            self.pin_manager.create_capture(capture)
            self._record(capture, "pin")
            self._toast("已贴到屏幕")
            return
        if action == "save":
            self._save_capture(capture)
            return
        if action == "ocr":
            self.run_ocr(image, capture=capture)
            return
        if action == "scroll":
            self.start_scroll_capture(capture)
            return
        if action == "record":
            controller = self._ensure_recorder()
            if controller is not None:
                controller.start_region(capture.rect)
            return

        # 默认：复制到剪贴板（+ 可选自动保存）
        self._copy_capture(capture)

    def _copy_capture(self, capture: Capture) -> None:
        saved = self._save_capture(capture, silent=True) if self.settings.save.auto_save_after_capture else None
        if set_clipboard_image(capture.image, path=saved):
            self._record(capture, "copy", path=str(saved) if saved else "")
            message = f"已复制 {capture.width}×{capture.height}"
            if saved:
                message += f" · 已保存 {saved.name}"
            self._toast(message)
        else:
            self._toast("复制失败：剪贴板不可用")

    def _save_capture(self, capture: Capture, *, silent: bool = False) -> Path | None:
        options = ExportOptions(format=self.settings.save.format,
                                quality=self.settings.save.jpeg_quality,
                                copy_to_clipboard=self.settings.save.copy_path_after_save or not silent,
                                open_folder=self.settings.save.open_folder_after_save and not silent)
        path = export_image(capture.image, options, self.settings)
        if path:
            self._record(capture, "save", path=str(path))
            if not silent:
                self._toast(f"已保存：{path.name}")
        elif not silent:
            self._toast("保存失败，请检查保存目录权限")
        return path

    def _record(self, capture: Capture, action: str, *, path: str = "") -> None:
        if not self.settings.history.enabled:
            return
        try:
            source_app = ""
            if capture.window is not None:
                source_app = capture.window.app_name or capture.window.title
            self.history.add(capture.image, kind=capture.kind, action=action,
                             source_path=path, source_app=source_app,
                             save_file=self.settings.history.save_files,
                             thumbnail_width=self.settings.history.thumbnail_width)
        except Exception as exc:  # noqa: BLE001
            log.warning("写入历史失败：%s", exc)

    # ------------------------------------------------------------------ #
    # 编辑器 / OCR / 长截图 / 录屏
    # ------------------------------------------------------------------ #
    def open_editor(self, source: Capture | QImage) -> EditorWindow:
        capture = source if isinstance(source, Capture) else Capture(image=source, kind=KIND_REGION)
        window = EditorWindow(capture, self.settings, self.theme, history=self.history,
                              source_label=capture.kind)
        window.pin_requested.connect(lambda image: self._pin_from_editor(capture, image))
        window.ocr_requested.connect(lambda image: self.run_ocr(image, from_editor=window))
        window.closed.connect(lambda: self._forget_editor(window))
        self.editor_windows.append(window)
        window.show()
        window.raise_()
        window.activateWindow()
        return window

    def _backfill_record_history(self) -> None:
        """启动时回扫录制目录，把从未入库的旧录屏文件补进「录屏」分组。

        录屏入库功能是后加的 —— 在那之前录的 gif/mp4 只躺在磁盘上，
        截图库里永远看不到。按路径去重，已在库里的文件跳过。
        """
        if self.history is None:
            return
        try:
            record_dir = self.settings.record_dir
        except Exception:  # noqa: BLE001 - 配置异常时跳过回填
            return
        if not record_dir.is_dir():
            return
        extensions = (".gif", ".mp4", ".mkv", ".webm")
        try:
            candidates = sorted(path for path in record_dir.rglob("*")
                                if path.is_file() and path.suffix.lower() in extensions)
        except OSError as exc:
            log.warning("扫描录制目录失败：%s", exc)
            return
        added = 0
        for media in candidates:
            if self.history.has_path(str(media)):
                continue
            before = self.history.stats().get("total", 0)
            self._add_record_to_history(str(media))
            if self.history.stats().get("total", 0) > before:
                added += 1
        if added:
            log.info("已回填 %d 条历史录屏记录（%s）", added, record_dir)

    def _add_record_to_history(self, path: str) -> None:
        """把录屏产物写进截图库（kind="record"），否则「录屏」分组永远是空的。

        * 媒体文件本身保留在原位（``save_file=False`` + ``source_path``），
          历史里只存一张缩略图；
        * 缩略图：GIF 用 QImage 直接读首帧；视频 QImage 读不了，
          用 ffmpeg 抽第一帧到临时 PNG；
        * 尺寸用 ffprobe 探测（缩略图尺寸不是媒体的真实尺寸）。
        ffmpeg 缺席时退化为占位缩略图 —— 能入库名字，至少分组可筛选。
        """
        media = Path(path)
        if self.history is None or not media.exists():
            return
        from snapforge.core.history import HistoryStore

        image = QImage(str(media))          # GIF：首帧
        width = height = 0
        if image.isNull() and shutil.which("ffmpeg"):
            image, width, height = self._video_poster_frame(media)
        elif not image.isNull():
            width, height = image.width(), image.height()
        if image.isNull():
            # 没有任何办法出图：给 1×1 占位，保证记录可入库、可筛选、可删
            image = QImage(1, 1, QImage.Format.Format_ARGB32)
        if not width:
            width, height = max(1, image.width()), max(1, image.height())
        try:
            self.history.add(image, kind=HistoryStore.KIND_RECORD, action="record",
                             source_path=str(media), save_file=False,
                             source_app="录屏",
                             media_size=(width, height) if width else None)
        except Exception as exc:  # noqa: BLE001 - 入库失败不影响录屏本体
            log.warning("录屏入库失败：%s", exc)

    def _video_poster_frame(self, media: Path) -> "tuple[QImage, int, int]":
        """ffmpeg 抽视频首帧 + ffprobe 探测尺寸；失败返回空图。"""
        import tempfile

        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", str(media)],
            capture_output=True, text=True)
        width = height = 0
        if probe.returncode == 0 and probe.stdout.strip():
            parts = probe.stdout.strip().splitlines()[0].split(",")
            if len(parts) == 2 and parts[0].strip().isdigit() and parts[1].strip().isdigit():
                width, height = int(parts[0]), int(parts[1])
        with tempfile.TemporaryDirectory(prefix="snapforge-poster-") as tmp:
            poster = Path(tmp) / "poster.png"
            done = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(media), "-frames:v", "1",
                 "-y", str(poster)],
                capture_output=True)
            if done.returncode == 0 and poster.exists():
                image = QImage(str(poster))
                if not image.isNull():
                    if not width:
                        width, height = image.width(), image.height()
                    return image, width, height
        return QImage(), width, height

    def request_edit(self, image: QImage) -> None:
        """贴图单击进入编辑（与截图编辑器一致）。"""
        self.open_editor(image)

    def set_pin_esc_grab(self, enabled: bool) -> None:
        """贴图悬停期间动态抓取/释放全局 Esc（非 X11 或热键关闭时为空操作）。"""
        if self._hotkeys is None:
            return
        try:
            if enabled:
                self._hotkeys.grab_dynamic("Escape", "pin-esc-close")
            else:
                self._hotkeys.release_dynamic("pin-esc-close")
        except Exception as exc:  # noqa: BLE001
            log.debug("Esc 动态抓取失败：%s", exc)

    def open_gif_editor(self, source: str | Path) -> "object | None":
        """打开 GIF 编辑器（录制的 .gif / 视频文件都可以）。"""
        try:
            from .ui.gif_editor import GifEditorWindow
        except ImportError as exc:
            log.warning("GIF 编辑器不可用：%s", exc)
            self._toast("GIF 编辑器不可用")
            return None
        window = GifEditorWindow(source, self.theme)
        window.saved.connect(lambda target: self._toast(f"GIF 已导出：{Path(target).name}"))
        self.gif_editors.append(window)
        window.closed.connect(lambda: self._forget_gif_editor(window))
        window.show()
        window.raise_()
        window.activateWindow()
        return window

    def _forget_gif_editor(self, window) -> None:
        if window in self.gif_editors:
            self.gif_editors.remove(window)

    def _forget_editor(self, window: EditorWindow) -> None:
        if window in self.editor_windows:
            self.editor_windows.remove(window)

    def _pin_from_editor(self, capture: Capture, image: QImage) -> None:
        self.pin_manager.create_capture(capture, image=image)
        self._toast("已贴到屏幕")

    def run_ocr(self, image: QImage, *, capture: Capture | None = None,
                from_editor: EditorWindow | None = None) -> OcrResultWindow | None:
        try:
            from .core import ocr as ocr_module
        except ImportError:
            ocr_module = None  # type: ignore[assignment]
        if ocr_module is None or not ocr_module.is_available():
            self._show_ocr_missing_hint()
            return None
        if not self.settings.ocr.show_result_window:
            # 设置里关掉了结果窗口：识别完直接复制文本，不打扰用户
            window = OcrResultWindow(image, self.settings, self.theme)
            window.autoclose_after_run = True
        else:
            window = OcrResultWindow(image, self.settings, self.theme)
        window.edit_requested.connect(lambda: self.open_editor(image))
        window.closed.connect(lambda: self._forget_ocr(window))
        if from_editor is not None and hasattr(from_editor, "show_ocr_result"):
            window.ocr_ready = from_editor.show_ocr_result  # type: ignore[attr-defined]
        self.ocr_windows.append(window)
        window.show()
        window.raise_()
        window.activateWindow()
        window.run()
        if capture is not None:
            self._record(capture, "ocr")
        return window

    def _forget_ocr(self, window: OcrResultWindow) -> None:
        if window in self.ocr_windows:
            self.ocr_windows.remove(window)

    def _show_ocr_missing_hint(self) -> None:
        QMessageBox.information(
            None, "OCR 不可用",
            "未检测到可用的 OCR 引擎。\n\n"
            "推荐安装（无需管理员权限，离线中英文模型）：\n"
            "    python3 -m pip install rapidocr-onnxruntime\n\n"
            "或安装系统 Tesseract（可支持更多语言）：\n"
            "    sudo apt install tesseract-ocr tesseract-ocr-chi-sim")

    def start_scroll_capture(self, capture: Capture) -> None:
        """启动长截图：用户自己滚，画面静止后自动抓帧拼接。

        算法与业界调研见 ``docs/13-长截图重写设计.md``。旧的 XTest 自动滚动
        已删除 —— 注入滚轮在 Linux/X11 上不可靠（滚动事件语义随工具包而异、
        KWin 防抢焦点会把滚轮落到别的窗口），ShareX v16 的同类实现也被
        大量投诉后回退。
        """
        self._start_user_scroll_capture(capture)

    # ------------------------------------------------------------------ #
    def _start_user_scroll_capture(self, capture: Capture) -> bool:
        """用户驱动滚动：不盖遮罩，目标窗口保持焦点，滚轮事件自然送达。"""
        try:
            from .ui.scroll_hud import ScrollCaptureController
        except ImportError as exc:
            log.warning("长截图 HUD 不可用：%s", exc)
            return False
        x, y, width, height = (int(v) for v in capture.rect)
        monitor = self.capture_manager.monitor_at(x, y)
        scale = float(getattr(monitor, "scale", 1.0) or 1.0)
        origin = (int(getattr(monitor, "x", 0)), int(getattr(monitor, "y", 0)))
        # 控制器要的是 Qt 逻辑坐标；capture.rect 是原生像素，这里做唯一一次换算
        region_logical = (int(round((x - origin[0]) / scale)),
                          int(round((y - origin[1]) / scale)),
                          int(round(width / scale)),
                          int(round(height / scale)))
        screen_rect = QRect(int(getattr(monitor, "logical_x", 0)),
                            int(getattr(monitor, "logical_y", 0)),
                            int(getattr(monitor, "logical_width", region_logical[2])),
                            int(getattr(monitor, "logical_height", region_logical[3])))

        controller = ScrollCaptureController(self.theme, dpr=scale, origin=origin, parent=self)
        controller.finished.connect(self._on_user_scroll_finished)
        controller.failed.connect(self._on_user_scroll_failed)
        if not controller.start(region_logical, screen_rect=screen_rect):
            return False
        self.scroll_controller = controller
        self._toast("长截图：在选区里滚动，画面停稳后自动拼接；滚多快都可以")
        return True

    def _on_user_scroll_finished(self, image: QImage, message: str) -> None:
        self.scroll_controller = None
        if image.isNull():
            self._toast("长截图结果为空")
            return
        self._toast(f"长截图完成：{image.width()} × {image.height()} px")
        result = Capture(image=image, kind="scroll")
        self._record(result, "scroll")
        self._handle_capture(result, "editor")

    def _on_user_scroll_failed(self, message: str) -> None:
        self.scroll_controller = None
        self._toast(f"长截图失败：{message}")

    def _ensure_recorder(self):  # type: ignore[no-untyped-def]
        if self.recorder_controller is not None:
            return self.recorder_controller
        try:
            from .ui.record_ui import RecordingController
        except ImportError as exc:
            log.warning("录屏模块不可用：%s", exc)
            self._toast("录屏模块不可用（需要 ffmpeg）")
            return None
        if not self.capabilities.recording:
            self._toast("未检测到 ffmpeg，无法录屏")
            return None
        controller = RecordingController(self.settings, self.theme, self.capabilities)
        def _on_record_finished(path: str) -> None:
            if not path:
                self._toast("录制已取消")
                return
            self._add_record_to_history(path)
            self._toast(f"录屏已保存：{Path(path).name}")
            # ScreenToGif 的核心 UX：录完即进编辑器。GIF 是「拿来就要修剪」
            # 的产物（删重复帧/截头去尾），自动打开；视频保持只提示。
            if Path(path).suffix.lower() == ".gif":
                self.open_gif_editor(path)
        controller.finished.connect(_on_record_finished)
        controller.failed.connect(lambda message: self._toast(f"录制失败：{message}"))
        self.recorder_controller = controller
        return controller

    # ------------------------------------------------------------------ #
    # 窗口
    # ------------------------------------------------------------------ #
    def open_library(self, *_args) -> None:  # type: ignore[no-untyped-def]
        """打开截图库（主窗口）。

        两套界面实现并存，由 ``general.ui_engine`` 选择：

        * ``"qml"``（默认）—— QtQuick/QML 版（``ui/qml_window.py``）。
          声明式 + GPU 场景图，能做真阴影/渐变/动画，且与遮罩同进程同技术栈。
        * ``"widgets"`` —— 原来的 QWidget 版，作为 QtQuick 缺失时的回退。

        两套都实现了同一组接口（``refresh/show/hide/raise_/close`` + ``closed`` 信号），
        所以控制器不需要知道自己拿到的是哪一种。
        """
        if self.library is None:
            self.library = self._build_library()
            if self.library is not None:
                self.library.closed.connect(lambda: setattr(self, "library", None))
        if self.library is None:
            return
        self.library.refresh()
        self.library.show()
        self.library.raise_()
        self.library.activateWindow()

    def _build_library(self):  # type: ignore[no-untyped-def]
        """按设置挑界面实现；QML 不可用时**自动回退**，不让用户开不出主窗口。"""
        engine = str(getattr(self.settings.general, "ui_engine", "qml")).lower()
        if engine != "widgets":
            try:
                from .ui.qml_window import QmlWindow, qml_available

                if qml_available():
                    window = QmlWindow(self)
                    if window.show():
                        # QML 窗口在构造时就 show() 了一次（要拿到 rootObjects），
                        # 这里先收起来，让调用方统一决定何时显示
                        window.hide()
                        log.info("截图库使用 QML 界面")
                        return window
                    log.warning("QML 界面启动失败，回退到 QWidget 界面")
                else:
                    log.warning("当前环境没有 QtQuick，回退到 QWidget 界面")
            except Exception as exc:  # noqa: BLE001 - 界面起不来不能让主窗口也打不开
                log.warning("QML 界面异常（%s），回退到 QWidget 界面", exc)
        from .ui.library import LibraryWindow

        return LibraryWindow(self.settings, self.theme, self.history, controller=self)

    def open_settings(self, *_args) -> None:  # type: ignore[no-untyped-def]
        from .ui.settings_dialog import SettingsDialog

        dialog = SettingsDialog(self.settings, self.theme, capabilities=self.capabilities)
        dialog.applied.connect(self._on_settings_applied)
        dialog.exec()
        if getattr(self, "_settings_window", None) is None:
            self._settings_window = dialog

    def _on_settings_applied(self, changed: str = "*") -> None:
        log.info("设置已更新：%s", changed)
        self.refresh_tray_menu()
        if changed in ("*", "advanced"):
            self.reload_hotkeys()
        if changed in ("*", "general"):
            self.reload_theme()
        if changed in ("*", "pin"):
            self.pin_manager.settings = self.settings
        self.settings.save_to_disk()

    def show_about(self) -> None:
        from . import __app_name_zh__, __tagline__, __version__

        QMessageBox.about(
            None, f"关于 {__app_name_zh__}",
            f"<h3>SnapForge 闪构 v{__version__}</h3>"
            f"<p>{__tagline__}</p>"
            "<p>免费开源的 Linux 截图 · 标注 · 贴图 · 录屏 · OCR 一体化工具。</p>"
            "<p>会话类型：{} · 原生抓屏：{} · 全局热键：{} · 录屏：{} · OCR：{}</p>"
            "<p style='color:#888'>GPL-3.0-or-later</p>".format(
                self.capabilities.session, self.capabilities.native_capture,
                self.capabilities.global_hotkeys, self.capabilities.recording,
                self.capabilities.ocr))

    # ------------------------------------------------------------------ #
    def _toast(self, message: str) -> None:
        if self.settings.general.notifications and self.tray is not None:
            self.tray.showMessage("SnapForge", message,
                                  QSystemTrayIcon.MessageIcon.Information, 2500)
        else:
            toast(message, self.theme)

    def _prune_history(self) -> None:
        if not self.settings.history.enabled:
            return
        try:
            self.history.prune(max_items=self.settings.history.max_items,
                               keep_days=self.settings.history.keep_days)
        except Exception as exc:  # noqa: BLE001
            log.debug("历史清理失败：%s", exc)

    def quit(self) -> None:
        if self._quitting:
            return
        # 关闭截图库也会触发 notify_resident，必须先标记整应用退出。
        self._quitting = True
        log.info("SnapForge 退出")

        def cleanup(action) -> None:
            try:
                action()
            except Exception:  # 单个清理步骤失败不能让后台进程一直驻留
                log.exception("退出清理失败：%s", action)

        if self.tray is not None:
            cleanup(self.tray.hide)
        if self._hotkeys is not None:
            cleanup(self._hotkeys.stop)
        cleanup(self.pin_manager.save_state)
        for window in [*self.editor_windows, *self.gif_editors]:
            cleanup(window.close)
        if self.library is not None:
            cleanup(self.library.close)
        cleanup(self.settings.save_to_disk)
        cleanup(self.history.close)
        if self._ipc is not None:
            cleanup(self._ipc.stop)
        self.application.quit()


def create_app(argv: list[str] | None = None) -> tuple[QApplication, SnapForgeApp]:
    """创建 QApplication 与控制器（供 main 与测试共用）。"""
    argv = list(argv if argv is not None else sys.argv)
    application = QApplication.instance() or QApplication(argv)
    application.setApplicationName("SnapForge")
    application.setApplicationDisplayName("SnapForge 闪构")
    application.setOrganizationName("SnapForge")
    application.setDesktopFileName("snapforge")
    # 任务栏 / 窗口列表 / Alt+Tab 都用这个图标；不设置的话 KDE 会显示 Qt 默认图标
    application.setWindowIcon(icons.app_icon())
    application.setQuitOnLastWindowClosed(False)
    app = SnapForgeApp(application)
    return application, app
