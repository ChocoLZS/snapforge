"""原生 X11 绑定（ctypes 直连 libX11 / libXtst / libXfixes / libXcomposite）.

为什么不用 python-xlib / mss：本项目要求**零额外依赖**即可运行，且需要窗口枚举、
XTest 模拟输入、XGrabKey 全局热键、XFixes 光标合成、XComposite 窗口截图等底层能力。
用 ctypes 直接调用系统库既省依赖又最快（单次全屏抓取 ~15ms）。

线程模型：Xlib 需要显式 ``XInitThreads()``；每个线程通过 :class:`X11` 使用**独立连接**
（``threading.local``），互不干扰。
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Iterator

from .log import get_logger

log = get_logger(__name__)

__all__ = [
    "x11_available",
    "X11",
    "WindowInfo",
    "HotkeyManager",
    "parse_sequence",
    "X11Error",
]

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #
AllPlanes = ctypes.c_ulong(0xFFFFFFFFFFFFFFFF).value
ZPixmap = 2
IsViewable = 2
AnyPropertyType = 0
GrabModeAsync = 1
ShiftMask, LockMask, ControlMask, Mod1Mask = 1, 2, 4, 8
Mod2Mask, Mod3Mask, Mod4Mask, Mod5Mask = 16, 32, 64, 128

# 需要跳过的窗口类型（桌面、任务栏等）
_SKIP_WM_TYPES = {
    "_NET_WM_WINDOW_TYPE_DESKTOP",
    "_NET_WM_WINDOW_TYPE_DOCK",
    "_NET_WM_WINDOW_TYPE_TOOLTIP",
    "_NET_WM_WINDOW_TYPE_NOTIFICATION",
    "_NET_WM_WINDOW_TYPE_MENU",
    "_NET_WM_WINDOW_TYPE_DROPDOWN_MENU",
    "_NET_WM_WINDOW_TYPE_POPUP_MENU",
    "_NET_WM_WINDOW_TYPE_SPLASH",
}


class X11Error(RuntimeError):
    """X11 调用失败。"""


# --------------------------------------------------------------------------- #
# ctypes 结构体
# --------------------------------------------------------------------------- #
class XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("class_", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("obdata", ctypes.c_void_p),
        ("f_create_image", ctypes.c_void_p),
        ("f_destroy_image", ctypes.c_void_p),
        ("f_get_pixel", ctypes.c_void_p),
        ("f_put_pixel", ctypes.c_void_p),
        ("f_sub_image", ctypes.c_void_p),
        ("f_add_pixel", ctypes.c_void_p),
    ]


class XClassHint(ctypes.Structure):
    # 必须用 c_void_p 而不是 c_char_p：后者读取字段时会自动转成 Python bytes，
    # 再把它传给 XFree 会导致 free() 非法指针而崩溃。
    _fields_ = [("res_name", ctypes.c_void_p), ("res_class", ctypes.c_void_p)]


class XKeyEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("root", ctypes.c_ulong),
        ("subwindow", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("x_root", ctypes.c_int),
        ("y_root", ctypes.c_int),
        ("state", ctypes.c_uint),
        ("keycode", ctypes.c_uint),
        ("same_screen", ctypes.c_int),
    ]


class XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("xkey", XKeyEvent), ("pad", ctypes.c_long * 24)]


class XFixesCursorImage(ctypes.Structure):
    # libXfixes >= 5.0 的真实字段顺序：cursor_serial 在 pixels **之前**
    # （实测字节 dump 校验：offset 16 = serial, 24 = pixels）
    _fields_ = [
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("width", ctypes.c_ushort),
        ("height", ctypes.c_ushort),
        ("xhot", ctypes.c_ushort),
        ("yhot", ctypes.c_ushort),
        ("cursor_serial", ctypes.c_ulong),
        ("pixels", ctypes.POINTER(ctypes.c_ulong)),
        ("name", ctypes.c_ulong),
    ]


XErrorHandler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


# --------------------------------------------------------------------------- #
# 库加载
# --------------------------------------------------------------------------- #
def _load(name: str) -> ctypes.CDLL | None:
    """加载系统 X 库。

    注意：conda 环境自带的 libXfixes/libX11 版本可能偏旧（缺少新符号），因此**优先**
    使用系统路径下的库，最后才回退到 ``find_library`` 的结果。
    """
    machine = os.uname().machine
    multiarch = f"{machine}-linux-gnu"
    candidates = [
        f"/lib/{multiarch}/lib{name}.so.6",
        f"/usr/lib/{multiarch}/lib{name}.so.6",
        f"/lib64/lib{name}.so.6",
        f"/usr/lib64/lib{name}.so.6",
        ctypes.util.find_library(name),
        f"lib{name}.so.6",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            return ctypes.CDLL(candidate)
        except OSError:
            continue
    return None


def _bind(lib: ctypes.CDLL | None, name: str, argtypes: list, restype=None):  # type: ignore[no-untyped-def]
    """安全绑定一个符号：缺失时返回 False，由调用方决定降级策略。"""
    if lib is None or not hasattr(lib, name):
        return False
    func = getattr(lib, name)
    func.argtypes = argtypes
    if restype is not None:
        func.restype = restype
    return True


_x11 = _load("X11")
_xtst = _load("Xtst")
_xfixes = _load("Xfixes")
_xcomposite = _load("Xcomposite")

_LOAD_ERROR: str | None = None
if _x11 is None:
    _LOAD_ERROR = "无法加载 libX11"
elif not os.environ.get("DISPLAY"):
    _LOAD_ERROR = "当前环境没有 DISPLAY（非 X11 会话）"

_initialised = False


def _setup_prototypes() -> None:
    global _initialised
    if _initialised or _x11 is None:
        return
    _initialised = True
    X = _x11
    # XInitThreads 必须在**任何** XOpenDisplay 之前调用，否则从多个线程使用同一个
    # Display 连接（全局热键线程、长截图工作线程）会有竞态与随机崩溃。
    try:
        X.XInitThreads()
    except Exception:  # noqa: BLE001 - 少数精简版 libX11 没有该符号
        pass
    X.XOpenDisplay.argtypes = [ctypes.c_char_p]
    X.XOpenDisplay.restype = ctypes.c_void_p
    X.XCloseDisplay.argtypes = [ctypes.c_void_p]
    X.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    X.XDefaultRootWindow.restype = ctypes.c_ulong
    X.XDisplayWidth.argtypes = [ctypes.c_void_p, ctypes.c_int]
    X.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
    # XDefaultScreen 在 Xlib 中是宏，不是导出符号；有则用，没有就用 0（默认屏恒为 0）
    if hasattr(X, "XDefaultScreen"):
        X.XDefaultScreen.argtypes = [ctypes.c_void_p]
        X.XDefaultScreen.restype = ctypes.c_int
    # XDefaultVisual / XDefaultDepth 也常是宏，存在时优先用真符号，否则走 XGetWindowAttributes
    X.XDefaultVisual.argtypes = [ctypes.c_void_p, ctypes.c_int]
    X.XDefaultVisual.restype = ctypes.c_void_p
    X.XDefaultDepth.argtypes = [ctypes.c_void_p, ctypes.c_int]
    X.XDefaultDepth.restype = ctypes.c_int
    X.XGetWindowAttributes.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(XWindowAttributes)
    ]
    X.XGetImage.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
        ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong, ctypes.c_int,
    ]
    X.XGetImage.restype = ctypes.POINTER(XImage)
    X.XDestroyImage.argtypes = [ctypes.POINTER(XImage)]
    X.XQueryTree.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
        ctypes.POINTER(ctypes.c_uint),
    ]
    X.XFree.argtypes = [ctypes.c_void_p]
    X.XTranslateCoordinates.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_ulong),
    ]
    X.XFetchName.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_char_p)]
    X.XGetClassHint.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(XClassHint)
    ]
    X.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    X.XInternAtom.restype = ctypes.c_ulong
    X.XGetWindowProperty.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long,
        ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
    ]
    X.XQueryPointer.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint),
    ]
    X.XStringToKeysym.argtypes = [ctypes.c_char_p]
    X.XStringToKeysym.restype = ctypes.c_ulong
    X.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    X.XKeysymToKeycode.restype = ctypes.c_ubyte
    X.XGrabKey.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong,
        ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ]
    X.XUngrabKey.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong
    ]
    X.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
    X.XPending.argtypes = [ctypes.c_void_p]
    X.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(XEvent)]
    X.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    X.XFlush.argtypes = [ctypes.c_void_p]
    X.XSetErrorHandler.argtypes = [XErrorHandler]
    X.XSetErrorHandler.restype = ctypes.c_void_p
    X.XGetInputFocus.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int)
    ]
    X.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    if hasattr(X, "XGetInputFocus"):
        X.XGetInputFocus.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_int)]
    X.XRaiseWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    if hasattr(X, "XTranslateCoordinates"):
        X.XTranslateCoordinates.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.POINTER(ctypes.c_int),
                                            ctypes.POINTER(ctypes.c_int),
                                            ctypes.POINTER(ctypes.c_ulong)]
    if hasattr(X, "XMoveResizeWindow"):
        X.XMoveResizeWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
    X.XkbSetDetectableAutoRepeat.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)
    ]

    if _xtst is not None:
        _xtst.XTestFakeMotionEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong
        ]
        _xtst.XTestFakeButtonEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong
        ]
        _xtst.XTestFakeKeyEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong
        ]
        _xtst.XTestQueryExtension.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ]
    if _xfixes is not None:
        _bind(_xfixes, "XFixesGetCursorImage", [ctypes.c_void_p], ctypes.POINTER(XFixesCursorImage))
        _bind(_xfixes, "XFixesFreeCursorImage", [ctypes.POINTER(XFixesCursorImage)])
        _bind(_xfixes, "XFixesSelectCursorInput", [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong])
    if _xcomposite is not None:
        _bind(_xcomposite, "XCompositeQueryExtension", [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)
        ])
        _bind(_xcomposite, "XCompositeQueryVersion", [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)
        ])
        _bind(_xcomposite, "XCompositeRedirectWindow", [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int
        ])
        _bind(_xcomposite, "XCompositeNameWindowPixmap", [ctypes.c_void_p, ctypes.c_ulong],
              ctypes.c_ulong)
        _bind(_xcomposite, "XCompositeUnredirectWindow", [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int
        ])


def x11_available() -> bool:
    """当前环境是否可以使用原生 X11 后端。"""
    if _x11 is None or _LOAD_ERROR:
        return False
    _setup_prototypes()
    try:
        display = _x11.XOpenDisplay(None)
    except OSError:
        return False
    if not display:
        return False
    _x11.XCloseDisplay(display)
    return True


@dataclass
class WindowInfo:
    """一个可截图的窗口（坐标为根窗口绝对坐标，含窗口边框）。"""

    window_id: int
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    title: str = ""
    app_name: str = ""
    app_class: str = ""
    pid: int = 0
    wm_type: str = ""
    is_top_level: bool = True
    depth: int = 0
    frame_id: int = 0  # 装饰框架窗口（截图时优先使用它的几何）
    hidden: bool = False  # 已最小化

    @property
    def geometry(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.width, self.height)

    @property
    def area(self) -> int:
        return max(0, self.width) * max(0, self.height)

    def label(self) -> str:
        return self.title or self.app_class or f"窗口 {self.window_id:#x}"


class X11:
    """一个线程内共享的 X11 连接（惰性打开）。"""

    _local = threading.local()

    def __init__(self, display_name: str | None = None) -> None:
        # 必须在任何 ctypes 调用之前完成签名声明，否则 Display* 会被
        # 当作 32 位整数截断，XTest 模拟输入将静默失效。
        _setup_prototypes()
        _setup_prototypes()
        if _x11 is None:
            raise X11Error("libX11 不可用")
        name = (display_name or os.environ.get("DISPLAY") or "").encode()
        self._dpy = _x11.XOpenDisplay(name or None)
        if not self._dpy:
            raise X11Error(f"无法打开 X11 显示 {display_name or os.environ.get('DISPLAY')!r}")
        self._lock = threading.RLock()
        self._screen = int(_x11.XDefaultScreen(self._dpy)) if hasattr(_x11, "XDefaultScreen") else 0
        self._root = _x11.XDefaultRootWindow(self._dpy)
        self._atoms: dict[str, int] = {}
        self._prev_error_handler: int | None = None
        self._error_handler: XErrorHandler | None = None

    # ---------------------------------------------------------------- #
    # 生命周期
    # ---------------------------------------------------------------- #
    @classmethod
    def instance(cls) -> "X11":
        """获取当前线程的连接（首次调用时创建）。"""
        obj = getattr(cls._local, "conn", None)
        if obj is None:
            obj = cls()
            cls._local.conn = obj
        return obj

    @classmethod
    def close_current(cls) -> None:
        obj = getattr(cls._local, "conn", None)
        if obj is not None:
            obj.close()
            cls._local.conn = None

    def push_silent_error_handler(self) -> None:
        """临时接管 X 错误处理（XGrabKey 冲突会产生 BadAccess 异步错误，
        默认处理器会直接打印并 ``exit()``，必须在抓键期间静默掉）。"""
        if self._error_handler is None:

            def _handler(_dpy, _event):  # type: ignore[no-untyped-def]
                return 0

            self._error_handler = XErrorHandler(_handler)
        self._prev_error_handler = _x11.XSetErrorHandler(self._error_handler)

    def pop_silent_error_handler(self) -> None:
        if self._prev_error_handler:
            _x11.XSetErrorHandler(ctypes.cast(self._prev_error_handler, XErrorHandler))
            self._prev_error_handler = None

    def close(self) -> None:
        with self._lock:
            if self._dpy:
                _x11.XCloseDisplay(self._dpy)
                self._dpy = None

    # ---------------------------------------------------------------- #
    # 基础信息
    # ---------------------------------------------------------------- #
    @property
    def root(self) -> int:
        return self._root

    @property
    def screen(self) -> int:
        return self._screen

    @property
    def display_pointer(self) -> int:
        """底层 ``Display*`` 的整数值。

        给需要自己绑定 X 扩展的模块用（例如 ``core/scroll/grabber.py`` 里的 XShm）。
        返回 int 而不是 ``c_void_p``：ctypes 要求所有接 ``Display*`` 的函数显式声明
        ``argtypes``，否则指针会被截断成 32 位并静默失败；调用方拿到 int 后包一层
        ``ctypes.c_void_p(...)`` 最直接。
        """
        return int(self._dpy or 0)

    def default_visual(self) -> int:
        """默认屏幕的 ``Visual*``。

        ``XShmCreateImage`` 必须传真实 visual —— 传 NULL 会直接段错误（它不做空指针
        检查，却要用 visual 算 bpp 与字节序）。
        """
        if _x11 is None or self._dpy is None:
            return 0
        try:
            return int(_x11.XDefaultVisual(self._dpy, self._screen) or 0)
        except Exception:  # noqa: BLE001 - 极少见，退化为 0 由调用方处理
            return 0

    def default_depth(self) -> int:
        """默认屏幕的位深（XShmCreateImage 需要）。"""
        if _x11 is None or self._dpy is None:
            return 0
        try:
            return int(_x11.XDefaultDepth(self._dpy, self._screen))
        except Exception:  # noqa: BLE001
            return 0

    def destroy_image(self, image) -> None:  # type: ignore[no-untyped-def]
        """销毁一个 ``XImage*``（XShm 与 XGetImage 都要用）。"""
        if _x11 is None or not image:
            return
        try:
            _x11.XDestroyImage(image)
        except Exception as exc:  # noqa: BLE001
            log.debug("XDestroyImage 失败：%s", exc)

    def screen_size(self) -> tuple[int, int]:
        return (
            int(_x11.XDisplayWidth(self._dpy, self._screen)),
            int(_x11.XDisplayHeight(self._dpy, self._screen)),
        )

    def atom(self, name: str) -> int:
        cached = self._atoms.get(name)
        if cached:
            return cached
        value = int(_x11.XInternAtom(self._dpy, name.encode(), False))
        self._atoms[name] = value
        return value

    def move_resize_window(self, window_id: int, x: int, y: int, width: int, height: int,
                           *, raise_window: bool = True) -> bool:
        """按**原生像素**精确摆放一个窗口。

        遮罩/工具条这类 override-redirect 浮层用 Qt 的 ``move()`` 会踩到
        “位置=原生、尺寸=逻辑”的混合坐标系，多屏下算出来的坐标会跑到别的屏幕；
        直接调 XMoveResizeWindow 就没有任何歧义。
        """
        if not window_id:
            return False
        try:
            _x11.XMoveResizeWindow(self._dpy, ctypes.c_ulong(window_id),
                                   int(x), int(y), max(1, int(width)), max(1, int(height)))
            if raise_window:
                _x11.XRaiseWindow(self._dpy, ctypes.c_ulong(window_id))
            _x11.XFlush(self._dpy)
            return True
        except Exception as exc:  # noqa: BLE001
            log.debug("移动窗口失败：%s", exc)
            return False

    def window_native_position(self, window_id: int) -> tuple[int, int]:
        """窗口左上角在虚拟桌面中的**真实原生坐标**（0,0 表示查询失败）。"""
        if not window_id or not hasattr(_x11, "XTranslateCoordinates"):
            return (0, 0)
        root_ret = ctypes.c_ulong(0)
        x = ctypes.c_int(0)
        y = ctypes.c_int(0)
        try:
            _x11.XTranslateCoordinates(self._dpy, ctypes.c_ulong(window_id), self._root,
                                       0, 0, ctypes.byref(x), ctypes.byref(y),
                                       ctypes.byref(root_ret))
            return (int(x.value), int(y.value))
        except Exception:  # noqa: BLE001
            return (0, 0)

    def set_input_focus(self, window_id: int, *, revert_to: int = 1) -> bool:
        """把键盘焦点直接给某个 X11 窗口。

        用途：遮罩层出现后需要立刻响应 Esc / Enter，但窗口管理器的“防焦点抢占”策略
        会忽略 ``activateWindow()``。直接调用 ``XSetInputFocus`` 可以稳定夺焦。
        ``revert_to=1`` 表示焦点丢失后回到 PointerRoot。
        """
        if not window_id:
            return False
        try:
            _x11.XSetInputFocus(self._dpy, ctypes.c_ulong(window_id), revert_to, 0)
            _x11.XFlush(self._dpy)
            return True
        except Exception as exc:  # noqa: BLE001 - 抢焦失败不应影响截图
            log.debug("设置输入焦点失败：%s", exc)
            return False

    def get_input_focus(self) -> int:
        """当前拥有键盘焦点的窗口 id（0 表示查询失败）。"""
        if not hasattr(_x11, "XGetInputFocus"):
            return 0
        window = ctypes.c_ulong(0)
        revert = ctypes.c_int(0)
        try:
            _x11.XGetInputFocus(self._dpy, ctypes.byref(window), ctypes.byref(revert))
            return int(window.value)
        except Exception:  # noqa: BLE001
            return 0

    def cursor_pos(self) -> tuple[int, int]:
        root = ctypes.c_ulong()
        child = ctypes.c_ulong()
        rx, ry, wx, wy = (ctypes.c_int() for _ in range(4))
        mask = ctypes.c_uint()
        ok = _x11.XQueryPointer(
            self._dpy, self._root, ctypes.byref(root), ctypes.byref(child),
            ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(wx), ctypes.byref(wy),
            ctypes.byref(mask),
        )
        if not ok:
            return (-1, -1)
        return (rx.value, ry.value)

    def modifier_state(self) -> int:
        root = ctypes.c_ulong()
        child = ctypes.c_ulong()
        vals = [ctypes.c_int() for _ in range(4)]
        mask = ctypes.c_uint()
        _x11.XQueryPointer(
            self._dpy, self._root, ctypes.byref(root), ctypes.byref(child),
            ctypes.byref(vals[0]), ctypes.byref(vals[1]), ctypes.byref(vals[2]),
            ctypes.byref(vals[3]), ctypes.byref(mask),
        )
        return int(mask.value)

    # ---------------------------------------------------------------- #
    # 窗口属性
    # ---------------------------------------------------------------- #
    def _attributes(self, window: int) -> XWindowAttributes | None:
        attrs = XWindowAttributes()
        ok = _x11.XGetWindowAttributes(self._dpy, window, ctypes.byref(attrs))
        return attrs if ok else None

    def window_geometry(self, window: int) -> tuple[int, int, int, int] | None:
        """返回根坐标下的 ``(x, y, w, h)``（含边框宽度）。"""
        attrs = self._attributes(window)
        if attrs is None:
            return None
        rx, ry = ctypes.c_int(), ctypes.c_int()
        child = ctypes.c_ulong()
        ok = _x11.XTranslateCoordinates(
            self._dpy, window, self._root, 0, 0,
            ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(child),
        )
        if not ok:
            rx.value, ry.value = attrs.x, attrs.y
        border = int(attrs.border_width)
        return (
            rx.value - border,
            ry.value - border,
            int(attrs.width) + 2 * border,
            int(attrs.height) + 2 * border,
        )

    def children(self, window: int | None = None) -> list[int]:
        """返回子窗口列表（**自底向上**的堆叠顺序，最后一个在最上层）。"""
        root_return = ctypes.c_ulong()
        parent_return = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        count = ctypes.c_uint()
        ok = _x11.XQueryTree(
            self._dpy, window or self._root, ctypes.byref(root_return),
            ctypes.byref(parent_return), ctypes.byref(children), ctypes.byref(count),
        )
        if not ok or not children:
            return []
        try:
            return [int(children[i]) for i in range(count.value)]
        finally:
            _x11.XFree(children)

    def get_property(self, window: int, name: str, max_items: int = 64) -> tuple[int, list[int], bytes]:
        """读取窗口属性，返回 ``(type_atom, values, raw_bytes)``。"""
        atom = self.atom(name)
        actual_type = ctypes.c_ulong()
        actual_format = ctypes.c_int()
        nitems = ctypes.c_ulong()
        bytes_after = ctypes.c_ulong()
        prop = ctypes.POINTER(ctypes.c_ubyte)()
        status = _x11.XGetWindowProperty(
            self._dpy, window, atom, 0, max_items, False, AnyPropertyType,
            ctypes.byref(actual_type), ctypes.byref(actual_format),
            ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(prop),
        )
        if status != 0 or not prop:
            return (0, [], b"")
        try:
            if actual_format.value == 32:
                values = [
                    int(ctypes.cast(prop, ctypes.POINTER(ctypes.c_ulong))[i])
                    for i in range(nitems.value)
                ]
                raw = bytes(
                    ctypes.string_at(ctypes.cast(prop, ctypes.c_void_p), nitems.value * 4)
                )
            elif actual_format.value == 8:
                raw = ctypes.string_at(ctypes.cast(prop, ctypes.c_void_p), nitems.value)
                values = list(raw)
            else:
                raw = ctypes.string_at(
                    ctypes.cast(prop, ctypes.c_void_p), nitems.value * 2
                )
                values = []
            return (int(actual_type.value), values, raw)
        finally:
            _x11.XFree(prop)

    def window_title(self, window: int) -> str:
        # 优先 _NET_WM_NAME（UTF-8），回退 WM_NAME
        _type, _values, raw = self.get_property(window, "_NET_WM_NAME")
        if raw:
            try:
                text = raw.decode("utf-8", "replace").strip("\x00").strip()
                if text:
                    return text
            except UnicodeDecodeError:
                pass
        name = ctypes.c_char_p()
        if _x11.XFetchName(self._dpy, window, ctypes.byref(name)) and name.value:
            try:
                return name.value.decode("utf-8", "replace")
            finally:
                _x11.XFree(name)
        return ""

    def window_class(self, window: int) -> tuple[str, str]:
        hint = XClassHint()
        if not _x11.XGetClassHint(self._dpy, window, ctypes.byref(hint)):
            return ("", "")
        try:
            name = ctypes.string_at(hint.res_name).decode("utf-8", "replace") if hint.res_name else ""
            cls = ctypes.string_at(hint.res_class).decode("utf-8", "replace") if hint.res_class else ""
            return (name, cls)
        finally:
            if hint.res_name:
                _x11.XFree(hint.res_name)
            if hint.res_class:
                _x11.XFree(hint.res_class)

    def window_pid(self, window: int) -> int:
        _type, values, _raw = self.get_property(window, "_NET_WM_PID", 1)
        return values[0] if values else 0

    def window_type(self, window: int) -> str:
        _type, values, _raw = self.get_property(window, "_NET_WM_WINDOW_TYPE", 8)
        if not values:
            return ""
        names = {self.atom(name): name for name in _SKIP_WM_TYPES | {"_NET_WM_WINDOW_TYPE_NORMAL"}}
        for value in values:
            if value in names:
                return names[value]
        return ""

    def _is_viewable(self, window: int) -> bool:
        attrs = self._attributes(window)
        return bool(attrs and attrs.map_state == IsViewable)

    def _info(self, window: int, *, top_level: bool, depth: int = 0) -> WindowInfo | None:
        attrs = self._attributes(window)
        if attrs is None or attrs.map_state != IsViewable:
            return None
        geometry = self.window_geometry(window)
        if geometry is None:
            return None
        x, y, w, h = geometry
        name, cls = self.window_class(window)
        return WindowInfo(
            window_id=int(window),
            x=x,
            y=y,
            width=w,
            height=h,
            title=self.window_title(window),
            app_name=name,
            app_class=cls,
            pid=self.window_pid(window),
            wm_type=self.window_type(window),
            is_top_level=top_level,
            depth=depth,
        )

    def top_ancestor(self, window: int) -> int:
        """返回 root 之下最顶层的祖先窗口（KWin 的装饰框架窗口）。"""
        current = window
        for _ in range(12):
            parent = self.parent(current)
            if parent in (0, self._root):
                return current
            current = parent
        return current

    def is_hidden(self, window: int) -> bool:
        """窗口是否被最小化（``_NET_WM_STATE_HIDDEN``）。"""
        _type, values, _raw = self.get_property(window, "_NET_WM_STATE", 16)
        hidden = self.atom("_NET_WM_STATE_HIDDEN")
        return hidden in values

    def client_list(self, *, stacking: bool = True) -> list[int]:
        """EWMH 客户端窗口列表（``_NET_CLIENT_LIST_STACKING`` 为自底向上顺序）。"""
        prop = "_NET_CLIENT_LIST_STACKING" if stacking else "_NET_CLIENT_LIST"
        _type, values, _raw = self.get_property(self._root, prop, 512)
        if not values:
            _type, values, _raw = self.get_property(self._root, "_NET_CLIENT_LIST", 512)
        return [int(v) for v in values if v]

    def _ewmh_info(self, window: int, *, frame: bool = True) -> WindowInfo | None:
        """把 EWMH 客户端窗口补齐为可截图信息（含装饰边框）。"""
        attrs = self._attributes(window)
        if attrs is None:
            return None
        target = self.top_ancestor(window) if frame else window
        geometry = self.window_geometry(target)
        if geometry is None:
            return None
        x, y, w, h = geometry
        name, cls = self.window_class(window)
        return WindowInfo(
            window_id=int(window),
            x=x,
            y=y,
            width=w,
            height=h,
            title=self.window_title(window),
            app_name=name,
            app_class=cls,
            pid=self.window_pid(window),
            wm_type=self.window_type(window),
            is_top_level=True,
            depth=0,
            frame_id=int(target),
            hidden=self.is_hidden(window),
        )

    def list_windows(
        self,
        *,
        exclude_pids: Iterable[int] = (),
        min_size: int = 32,
        skip_types: bool = True,
        include_hidden: bool = False,
    ) -> list[WindowInfo]:
        """列出所有可截图窗口（自底向上的堆叠顺序）。

        优先使用 EWMH（KWin / Mutter / XFWM 均支持），它给出的是真正的“用户窗口”，
        比 XQueryTree 的原始窗口树准确得多；不可用时回退到窗口树扫描。
        """
        excluded = {int(pid) for pid in exclude_pids}
        clients = self.client_list(stacking=True)
        result: list[WindowInfo] = []
        if clients:
            for window in clients:
                info = self._ewmh_info(window)
                if info is None:
                    continue
                if info.width < min_size or info.height < min_size:
                    continue
                if info.pid and info.pid in excluded:
                    continue
                if info.hidden and not include_hidden:
                    continue
                if skip_types and info.wm_type in _SKIP_WM_TYPES:
                    continue
                result.append(info)
            return result

        # --- 回退：窗口树扫描 ---
        for child in self.children(self._root):
            attrs = self._attributes(child)
            if attrs is None or attrs.override_redirect:
                continue
            info = self._info(child, top_level=True)
            if info is None:
                continue
            if info.width < min_size or info.height < min_size:
                continue
            if info.pid and info.pid in excluded:
                continue
            if skip_types and info.wm_type in _SKIP_WM_TYPES:
                continue
            result.append(info)
        return result

    def window_at(
        self,
        x: int,
        y: int,
        *,
        deepest: bool = False,
        exclude_pids: Iterable[int] = (),
        skip_types: bool = True,
        max_window: tuple[int, int] | None = None,
    ) -> WindowInfo | None:
        """返回指定根坐标下最上层的窗口（自动窗口识别用）。

        基于 EWMH 堆叠顺序取“包含该点的最上层客户端窗口”，这与用户的直觉一致
        （所见即所得）；``deepest=True`` 时改用窗口树下钻到最深层子窗口。
        """
        excluded = {int(pid) for pid in exclude_pids}

        if not deepest:
            for window in reversed(self.client_list(stacking=True)):
                info = self._ewmh_info(window)
                if info is None or info.hidden:
                    continue
                if info.width < 32 or info.height < 32:
                    continue
                if info.pid and info.pid in excluded:
                    continue
                if skip_types and info.wm_type in _SKIP_WM_TYPES:
                    continue
                if max_window and info.width >= max_window[0] and info.height >= max_window[1]:
                    continue
                if (
                    info.x <= x < info.x + info.width
                    and info.y <= y < info.y + info.height
                ):
                    return info
            return None

        top: int | None = None
        current = self._root
        depth = 0
        while True:
            found: int | None = None
            for child in reversed(self.children(current)):
                attrs = self._attributes(child)
                if attrs is None or attrs.map_state != IsViewable:
                    continue
                geometry = self.window_geometry(child)
                if geometry is None:
                    continue
                cx, cy, cw, ch = geometry
                if not (cx <= x < cx + cw and cy <= y < cy + ch):
                    continue
                if max_window and cw >= max_window[0] and ch >= max_window[1] and depth == 0:
                    continue
                found = child
                break
            if found is None:
                break
            if top is None:
                top = found
            current = found
            depth += 1
            if depth > 12:
                break
        if current == self._root:
            return None
        info = self._info(current, top_level=current == top, depth=depth)
        if info is None:
            return None
        if info.pid and info.pid in excluded:
            return None
        return info

    def active_window(self, exclude_pids: Iterable[int] = ()) -> WindowInfo | None:
        """通过 ``_NET_ACTIVE_WINDOW`` 获取当前活动窗口。"""
        _type, values, _raw = self.get_property(self._root, "_NET_ACTIVE_WINDOW", 1)
        if not values or not values[0]:
            focus = ctypes.c_ulong()
            revert = ctypes.c_int()
            _x11.XGetInputFocus(self._dpy, ctypes.byref(focus), ctypes.byref(revert))
            window = int(focus.value)
            while window and window != self._root:
                attrs = self._attributes(window)
                if attrs is None:
                    return None
                if attrs.root == window and attrs.override_redirect:
                    return None
                parent = self.parent(window)
                if parent in (0, self._root):
                    break
                window = parent
        else:
            window = int(values[0])
        if not window:
            return None
        info = self._info(window, top_level=True)
        if info and info.pid and info.pid in {int(p) for p in exclude_pids}:
            return None
        return info

    def parent(self, window: int) -> int:
        root_return = ctypes.c_ulong()
        parent_return = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        count = ctypes.c_uint()
        ok = _x11.XQueryTree(
            self._dpy, window, ctypes.byref(root_return), ctypes.byref(parent_return),
            ctypes.byref(children), ctypes.byref(count),
        )
        if children:
            _x11.XFree(children)
        return int(parent_return.value) if ok else 0

    def raise_window(self, window: int) -> None:
        _x11.XRaiseWindow(self._dpy, window)
        _x11.XSync(self._dpy, False)

    # ---------------------------------------------------------------- #
    # 抓屏
    # ---------------------------------------------------------------- #
    def grab_raw(
        self, x: int, y: int, width: int, height: int, *, drawable: int | None = None
    ) -> tuple[bytes, int, int, int, int, int, int, int]:
        """抓取矩形区域，返回 ``(data, w, h, stride, bpp, byte_order, depth, masks)``。

        调用方负责把原始数据包装成 QImage。坐标为相对 ``drawable``（默认根窗口）的像素。
        """
        if width <= 0 or height <= 0:
            raise X11Error("抓屏区域为空")
        target = drawable or self._root
        image = _x11.XGetImage(
            self._dpy, target, int(x), int(y), int(width), int(height), AllPlanes, ZPixmap
        )
        if not image:
            raise X11Error(f"XGetImage 失败：{width}x{height}+{x}+{y}")
        try:
            img = image.contents
            stride = int(img.bytes_per_line)
            data = ctypes.string_at(img.data, stride * int(img.height))
            return (
                data,
                int(img.width),
                int(img.height),
                stride,
                int(img.bits_per_pixel),
                int(img.byte_order),
                int(img.depth),
                (int(img.red_mask), int(img.green_mask), int(img.blue_mask)),
            )
        finally:
            _x11.XDestroyImage(image)

    def grab_window_raw(self, window: int) -> tuple[bytes, int, int, int, int, int, int, int]:
        """抓取指定窗口自身内容（可能被遮挡，见 :meth:`grab_window_composited`）。"""
        attrs = self._attributes(window)
        if attrs is None:
            raise X11Error("窗口不存在")
        return self.grab_raw(0, 0, int(attrs.width), int(attrs.height), drawable=window)

    def grab_window_composited(
        self, window: int
    ) -> tuple[bytes, int, int, int, int, int, int, int] | None:
        """用 XComposite 抓取窗口真实像素（即使窗口被其它窗口遮挡）。"""
        if not self.has_composite():
            return None
        try:
            _xcomposite.XCompositeRedirectWindow(self._dpy, window, 1)  # RedirectAutomatic
            _x11.XSync(self._dpy, False)
            pixmap = int(_xcomposite.XCompositeNameWindowPixmap(self._dpy, window))
            if not pixmap:
                return None
            attrs = self._attributes(window)
            if attrs is None:
                return None
            return self.grab_raw(0, 0, int(attrs.width), int(attrs.height), drawable=pixmap)
        except Exception:  # noqa: BLE001 - 合成器不支持时静默降级
            return None

    def has_composite(self) -> bool:
        if _xcomposite is None or not hasattr(_xcomposite, "XCompositeNameWindowPixmap"):
            return False
        major, minor = ctypes.c_int(), ctypes.c_int()
        if not _xcomposite.XCompositeQueryExtension(
            self._dpy, ctypes.byref(major), ctypes.byref(minor)
        ):
            return False
        return bool(
            _xcomposite.XCompositeQueryVersion(
                self._dpy, ctypes.byref(major), ctypes.byref(minor)
            )
        )

    def cursor_image(self) -> tuple[bytes, int, int, int, int] | None:
        """获取当前光标像素（ARGB），返回 ``(data, w, h, xhot, yhot)``。

        libXfixes 不导出专门的释放函数，约定用 Xlib 的 ``XFree`` 释放其分配的内存。
        """
        if _xfixes is None or not hasattr(_xfixes, "XFixesGetCursorImage"):
            return None
        try:
            pointer = _xfixes.XFixesGetCursorImage(self._dpy)
        except OSError:
            return None
        if not pointer:
            return None
        try:
            cursor = pointer.contents
            width, height = int(cursor.width), int(cursor.height)
            if width <= 0 or height <= 0 or not cursor.pixels:
                return None
            buffer = bytearray(width * height * 4)
            raw = ctypes.cast(cursor.pixels, ctypes.POINTER(ctypes.c_ulong))
            for index in range(width * height):
                pixel = int(raw[index])
                buffer[index * 4 + 0] = pixel & 0xFF
                buffer[index * 4 + 1] = (pixel >> 8) & 0xFF
                buffer[index * 4 + 2] = (pixel >> 16) & 0xFF
                buffer[index * 4 + 3] = (pixel >> 24) & 0xFF
            return (bytes(buffer), width, height, int(cursor.xhot), int(cursor.yhot))
        finally:
            _x11.XFree(ctypes.cast(pointer, ctypes.c_void_p))

    # ---------------------------------------------------------------- #
    # XTest 模拟输入
    # ---------------------------------------------------------------- #
    def xtest_available(self) -> bool:
        if _xtst is None:
            return False
        a, b, c, d = (ctypes.c_int() for _ in range(4))
        return bool(
            _xtst.XTestQueryExtension(
                self._dpy, ctypes.byref(a), ctypes.byref(b), ctypes.byref(c), ctypes.byref(d)
            )
        )

    def move_pointer(self, x: int, y: int) -> None:
        if _xtst is None:
            raise X11Error("libXtst 不可用")
        _xtst.XTestFakeMotionEvent(self._dpy, self._screen, int(x), int(y), 0)
        _x11.XFlush(self._dpy)

    def click(self, x: int, y: int, button: int = 1, *, delay: float = 0.02) -> None:
        self.move_pointer(x, y)
        time.sleep(delay)
        _xtst.XTestFakeButtonEvent(self._dpy, button, True, 0)
        _x11.XFlush(self._dpy)
        time.sleep(delay)
        _xtst.XTestFakeButtonEvent(self._dpy, button, False, 0)
        _x11.XFlush(self._dpy)

    def scroll(self, x: int, y: int, clicks: int, *, direction: str = "down", interval: float = 0.0) -> None:
        """在指定位置模拟滚轮（4=上, 5=下），用于长截图拼接。"""
        if _xtst is None:
            raise X11Error("libXtst 不可用")
        button = 4 if direction == "up" else 5
        self.move_pointer(x, y)
        for _ in range(max(1, clicks)):
            _xtst.XTestFakeButtonEvent(self._dpy, button, True, 0)
            _xtst.XTestFakeButtonEvent(self._dpy, button, False, 0)
            _x11.XFlush(self._dpy)
            if interval:
                time.sleep(interval)
        _x11.XFlush(self._dpy)

    def button_press(self, button: int = 1) -> None:
        """按下鼠标键（XTest）。拖拽需要与 :meth:`button_release` 配对使用。"""
        if _xtst is None:
            raise X11Error("libXtst 不可用")
        _xtst.XTestFakeButtonEvent(self._dpy, int(button), True, 0)
        _x11.XFlush(self._dpy)

    def button_release(self, button: int = 1) -> None:
        """抬起鼠标键（XTest）。"""
        if _xtst is None:
            raise X11Error("libXtst 不可用")
        _xtst.XTestFakeButtonEvent(self._dpy, int(button), False, 0)
        _x11.XFlush(self._dpy)

    def drag(self, start: tuple[int, int], end: tuple[int, int], *, steps: int = 4,
             settle: float = 0.12, button: int = 1) -> None:
        """用 XTest 完成一次拖拽（截图遮罩的自动化测试与脚本化选区都用它）。

        比外部调用 xdotool 更可靠：事件与抓屏走同一条 X 连接，不存在两个进程
        争抢指针导致“按下位置对不上”的问题。
        """
        x1, y1 = start
        x2, y2 = end
        self.move_pointer(x1, y1)
        time.sleep(settle)
        self.button_press(button)
        time.sleep(settle)
        for index in range(1, steps + 1):
            self.move_pointer(int(x1 + (x2 - x1) * index / steps),
                              int(y1 + (y2 - y1) * index / steps))
            time.sleep(settle * 0.6)
        time.sleep(settle)
        self.button_release(button)
        _x11.XFlush(self._dpy)

    def send_key(self, keysym_name: str, modifiers: tuple[str, ...] = ()) -> None:
        if _xtst is None:
            raise X11Error("libXtst 不可用")
        mod_masks = {"ctrl": ControlMask, "alt": Mod1Mask, "shift": ShiftMask, "super": Mod4Mask}
        keysym = _x11.XStringToKeysym(keysym_name.encode())
        keycode = _x11.XKeysymToKeycode(self._dpy, keysym)
        mod_codes = [
            _x11.XKeysymToKeycode(self._dpy, _x11.XStringToKeysym(name.encode()))
            for name in modifiers
        ]
        for code in mod_codes:
            _xtst.XTestFakeKeyEvent(self._dpy, code, True, 0)
        _xtst.XTestFakeKeyEvent(self._dpy, keycode, True, 0)
        _xtst.XTestFakeKeyEvent(self._dpy, keycode, False, 0)
        for code in reversed(mod_codes):
            _xtst.XTestFakeKeyEvent(self._dpy, code, False, 0)
        _x11.XFlush(self._dpy)
        del mod_masks


# --------------------------------------------------------------------------- #
# 全局热键
# --------------------------------------------------------------------------- #
_QT_KEY_ALIASES = {
    "Comma": "comma",
    "Period": "period",
    "Semicolon": "semicolon",
    "Quote": "apostrophe",
    "Slash": "slash",
    "Backslash": "backslash",
    "BracketLeft": "bracketleft",
    "BracketRight": "bracketright",
    "Minus": "minus",
    "Equal": "equal",
    "Plus": "plus",
    "Space": "space",
    "Return": "Return",
    "Enter": "Return",
    "Escape": "Escape",
    "Esc": "Escape",
    "Tab": "Tab",
    "Backspace": "BackSpace",
    "Delete": "Delete",
    "Insert": "Insert",
    "Home": "Home",
    "End": "End",
    "PageUp": "Prior",
    "PageDown": "Next",
    "Up": "Up",
    "Down": "Down",
    "Left": "Left",
    "Right": "Right",
    "Print": "Print",
    "Grave": "grave",
    "Backquote": "grave",
    "Apostrophe": "apostrophe",
    "§": "section",
    "`": "grave",
    "-": "minus",
    "=": "equal",
    ",": "comma",
    ".": "period",
    "/": "slash",
    ";": "semicolon",
    "'": "apostrophe",
    "[": "bracketleft",
    "]": "bracketright",
    "\\": "backslash",
}

_MOD_MASKS = {
    "ctrl": ControlMask,
    "control": ControlMask,
    "alt": Mod1Mask,
    "shift": ShiftMask,
    "meta": Mod4Mask,
    "super": Mod4Mask,
    "win": Mod4Mask,
    "cmd": Mod4Mask,
}


#: 各种写法的修饰键统一到规范名（Ctrl / Alt / Shift / Super）
_MOD_ALIASES: dict[str, str] = {
    "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl",
    "alt": "alt", "mod1": "alt", "option": "alt", "opt": "alt",
    "shift": "shift", "shft": "shift",
    "super": "super", "meta": "super", "win": "super", "cmd": "super",
    "command": "super", "mod4": "super",
}


def parse_sequence(sequence: str) -> tuple[int, str, int] | None:
    """把 ``"Ctrl+Alt+A"`` 解析为 ``(modifier_mask, keysym_name, qt_modifier_mask)``。"""
    if not sequence or not isinstance(sequence, str):
        return None
    parts = [part.strip() for part in sequence.split("+") if part.strip()]
    if not parts:
        return None
    mask = 0
    qt_mask = 0
    key_part = parts[-1]
    for part in parts[:-1]:
        lowered = part.lower()
        canonical = _MOD_ALIASES.get(lowered)
        if canonical is None:
            return None
        mask |= _MOD_MASKS[canonical]
        qt_mask |= {
            "ctrl": ControlMask,
            "alt": Mod1Mask,
            "shift": ShiftMask,
            "super": Mod4Mask,
        }[canonical]
    if key_part in _QT_KEY_ALIASES:
        keysym_name = _QT_KEY_ALIASES[key_part]
    elif len(key_part) == 1:
        keysym_name = key_part.lower() if key_part.isalpha() else key_part
    else:
        keysym_name = key_part
    return (mask, keysym_name, qt_mask)


class HotkeyManager:
    """基于 ``XGrabKey`` 的全局快捷键（X11 专属，无需 D-Bus / 桌面环境配合）。

    在独立线程里持有一条 X11 连接并阻塞在 ``XNextEvent``；触发时通过回调通知
    调用方（回调运行在热键线程，GUI 侧需自行用信号切回主线程）。
    """

    def __init__(self, on_trigger: Callable[[str], None]) -> None:
        self._on_trigger = on_trigger
        self._bindings: dict[tuple[int, int], str] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._conn: X11 | None = None
        self._registered: list[tuple[str, str]] = []
        self._lock = threading.RLock()

    @property
    def registered(self) -> list[tuple[str, str]]:
        return list(self._registered)

    def start(self, bindings: dict[str, str]) -> list[str]:
        """注册快捷键并启动监听线程，返回**注册失败**的动作列表。"""
        _setup_prototypes()
        if _x11 is None or not os.environ.get("DISPLAY"):
            return list(bindings)
        self.stop()
        with self._lock:
            try:
                conn = X11()
            except X11Error as exc:
                log.warning("全局热键不可用：%s", exc)
                return list(bindings)
            self._conn = conn
            failures: list[str] = []
            self._bindings.clear()
            self._registered = []
            root = conn.root
            conn.push_silent_error_handler()
            for action, sequence in bindings.items():
                parsed = parse_sequence(sequence)
                if not parsed:
                    failures.append(action)
                    continue
                mask, keysym_name, _qt = parsed
                keysym = _x11.XStringToKeysym(keysym_name.encode())
                keycode = _x11.XKeysymToKeycode(conn._dpy, keysym)  # noqa: SLF001
                if not keycode:
                    log.warning("快捷键 %s (%s) 无法映射到键码", action, sequence)
                    failures.append(action)
                    continue
                # CapsLock / NumLock 组合都要抓，否则开着大写锁定就失效
                for extra in (0, LockMask, Mod2Mask, LockMask | Mod2Mask):
                    _x11.XGrabKey(
                        conn._dpy, keycode, mask | extra, root, True,
                        GrabModeAsync, GrabModeAsync,
                    )
                _x11.XSync(conn._dpy, False)
                self._bindings[(keycode, mask)] = action
                self._registered.append((action, sequence))

            _x11.XSelectInput(conn._dpy, root, 1)  # KeyPressMask
            _x11.XSync(conn._dpy, False)
            conn.pop_silent_error_handler()

            detect = ctypes.c_int()
            _x11.XkbSetDetectableAutoRepeat(conn._dpy, True, ctypes.byref(detect))

            # 用一个独立连接检查能否真正独占按键：已经被别的程序占用的组合不会报错，
            # 但我们可以通过尝试重新抓取并捕获 BadAccess 来近似判断（此处从简，仅记录）。
            if failures:
                log.warning("以下快捷键注册失败：%s", ", ".join(failures))
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="snapforge-hotkeys", daemon=True
            )
            self._thread.start()
            log.info(
                "全局热键已注册 %d 个：%s",
                len(self._registered),
                ", ".join(f"{a}={s}" for a, s in self._registered),
            )
            return failures

    def _loop(self) -> None:
        conn = self._conn
        if conn is None:
            return
        event = XEvent()
        while not self._stop.is_set():
            try:
                if _x11.XPending(conn._dpy) == 0:  # noqa: SLF001
                    time.sleep(0.02)
                    continue
                _x11.XNextEvent(conn._dpy, ctypes.byref(event))  # noqa: SLF001
            except Exception:  # noqa: BLE001 - 连接关闭时退出循环
                break
            if event.type != 2:  # KeyPress
                continue
            key = event.xkey
            mods = int(key.state) & ~(LockMask | Mod2Mask)
            action = self._bindings.get((int(key.keycode), mods))
            if action is None:
                continue
            try:
                self._on_trigger(action)
            except Exception:  # noqa: BLE001
                log.exception("快捷键回调异常：%s", action)

    def grab_dynamic(self, sequence: str, action: str) -> bool:
        """运行时追加抓取一个全局键（如贴图悬停时的 Esc）。成功返回 True。

        与 ``start()`` 共用同一条连接与绑定表：抓取立即生效，
        ``stop()`` 时会一并解除。
        """
        _setup_prototypes()
        conn = self._conn
        if _x11 is None or conn is None or not action:
            return False
        parsed = parse_sequence(sequence)
        if not parsed:
            return False
        mask, keysym_name, _qt = parsed
        keysym = _x11.XStringToKeysym(keysym_name.encode())
        keycode = _x11.XKeysymToKeycode(conn._dpy, keysym)  # noqa: SLF001
        if not keycode:
            return False
        with self._lock:
            if (keycode, mask) in self._bindings:
                return False                       # 已被其它动作占用
            conn.push_silent_error_handler()
            for extra in (0, LockMask, Mod2Mask, LockMask | Mod2Mask):
                _x11.XGrabKey(conn._dpy, keycode, mask | extra, conn.root, True,
                              GrabModeAsync, GrabModeAsync)
            _x11.XSync(conn._dpy, False)
            conn.pop_silent_error_handler()
            self._bindings[(keycode, mask)] = action
            self._registered.append((action, sequence))
        return True

    def release_dynamic(self, action: str) -> None:
        """解除 ``grab_dynamic`` 抓取的键。"""
        conn = self._conn
        if _x11 is None or conn is None:
            return
        with self._lock:
            targets = [(keycode, mask) for (keycode, mask), name
                       in list(self._bindings.items()) if name == action]
            if not targets:
                return
            conn.push_silent_error_handler()
            for keycode, mask in targets:
                for extra in (0, LockMask, Mod2Mask, LockMask | Mod2Mask):
                    _x11.XUngrabKey(conn._dpy, keycode, mask | extra, conn.root)
                self._bindings.pop((keycode, mask), None)
            _x11.XSync(conn._dpy, False)
            conn.pop_silent_error_handler()
            self._registered = [entry for entry in self._registered
                                if entry[0] != action]

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=1.0)
        self._thread = None
        conn = self._conn
        if conn is not None:
            with self._lock:
                conn.push_silent_error_handler()
                for keycode, mask in list(self._bindings):
                    try:
                        for extra in (0, LockMask, Mod2Mask, LockMask | Mod2Mask):
                            _x11.XUngrabKey(conn._dpy, keycode, mask | extra, conn.root)  # noqa: SLF001
                        _x11.XSync(conn._dpy, False)  # noqa: SLF001
                    except Exception:  # noqa: BLE001
                        pass
                conn.pop_silent_error_handler()
                self._bindings.clear()
                conn.close()
            self._conn = None
        self._registered = []
