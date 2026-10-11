"""帧采集原语：XShm 零拷贝抓帧 + XGetImage 降级.

为什么要单独做一层：长截图需要在用户滚动时连续抓帧，抓帧耗时直接决定了能达到的
最高采样率。实测（1920×1080，本机）：

===========================  ==========  ================================
方式                          单帧耗时    说明
===========================  ==========  ================================
``XGetImage``                6.48 ms     每帧一次完整内存拷贝到 Python
``XShmGetImage``             1.29 ms     共享内存零拷贝，**5.03×**
ffmpeg ``x11grab``           否决        30fps 要 297% CPU + 370MB RSS
===========================  ==========  ================================

XShm 在 X 服务器和客户端之间建立一块共享内存，X 服务器把像素**直接写进**这块内存，
我们通过 numpy 视图读它 —— 没有 per-frame 拷贝，也没有 ``XDestroyImage``。

ctypes 绑定 XShm 有两个必踩的坑（都来自实测）：

1. ``XShmCreateImage`` 的 ``visual`` 参数**必须**传 ``XDefaultVisual(dpy, screen)``，
   传 NULL 会直接段错误。根因是 XShm 要用 visual 算 bpp/字节序，它不做空指针检查。
2. 所有接收 ``Display*`` 的函数都必须显式声明 ``argtypes``。本机 ``Display*`` 是一个
   14 位十进制整数（95489833526112），不声明会被 ctypes 按 32 位 ``int`` 截断，
   表现为「调用成功但什么都没发生」或崩溃。
   ``snapforge/core/x11.py`` 里 ``XTest`` 曾经踩过同一个坑（修复见 bf6326f）。

本模块**不 import PySide6**：它只产出 numpy 数组，由上层决定怎么包装成 QImage。
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
from dataclasses import dataclass
from typing import Protocol

from ..log import get_logger

log = get_logger(__name__)

__all__ = ["FrameGrabber", "XShmGrabber", "XGetImageGrabber", "make_grabber",
           "shm_available"]

# --------------------------------------------------------------------------- #
# numpy 是硬依赖（长截图算法整体建立在它之上）
# --------------------------------------------------------------------------- #
try:
    import numpy as np
except ImportError:  # pragma: no cover - 打包环境必然有 numpy
    np = None  # type: ignore[assignment]


class GrabberProtocol(Protocol):
    """抓帧器的对外契约（测试可以注入假实现）。"""

    width: int
    height: int

    def grab(self):  # noqa: ANN201 - numpy.ndarray | None
        """返回 ``(H, W, 4)`` 的 BGRA uint8 数组；失败返回 ``None``。"""

    def close(self) -> None: ...


# --------------------------------------------------------------------------- #
# XShm 绑定
# --------------------------------------------------------------------------- #
class _XShmSegmentInfo(ctypes.Structure):
    _fields_ = [
        ("shmseg", ctypes.c_ulong),
        ("shmid", ctypes.c_int),
        ("shmaddr", ctypes.c_void_p),
        ("readOnly", ctypes.c_int),
    ]


class _XImage(ctypes.Structure):
    """``XImage`` 的前半段。

    我们只需要 width/height/bytes_per_line/data/bits_per_pixel 五个字段，
    但**必须**把前面的字段按真实布局补全，否则偏移全错。
    """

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
    ]


def _load_lib(name: str) -> ctypes.CDLL | None:
    machine = os.uname().machine
    multiarch = f"{machine}-linux-gnu"
    for candidate in (f"/lib/{multiarch}/lib{name}.so.6",
                      f"/usr/lib/{multiarch}/lib{name}.so.6",
                      f"/lib/{multiarch}/lib{name}.so",
                      ctypes.util.find_library(name),
                      f"lib{name}.so.6"):
        if not candidate:
            continue
        try:
            return ctypes.CDLL(candidate)
        except OSError:
            continue
    return None


_libxext = _load_lib("Xext")
_libc = ctypes.CDLL("libc.so.6", use_errno=True) if os.name == "posix" else None

_SHM_BOUND = False


def _bind_shm() -> bool:
    """绑定 XShm 符号。缺任何一个都返回 False（调用方降级到 XGetImage）。"""
    global _SHM_BOUND
    if _SHM_BOUND:
        return True
    if _libxext is None or _libc is None:
        return False
    try:
        _libxext.XShmQueryExtension.argtypes = [ctypes.c_void_p]
        _libxext.XShmQueryExtension.restype = ctypes.c_int

        _libxext.XShmCreateImage.argtypes = [
            ctypes.c_void_p,      # Display*
            ctypes.c_void_p,      # Visual*   ← 必须传 XDefaultVisual，不能是 NULL
            ctypes.c_uint,        # depth
            ctypes.c_int,         # format
            ctypes.c_char_p,      # data
            ctypes.POINTER(_XShmSegmentInfo),
            ctypes.c_uint,        # width
            ctypes.c_uint,        # height
        ]
        _libxext.XShmCreateImage.restype = ctypes.POINTER(_XImage)

        _libxext.XShmAttach.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo)]
        _libxext.XShmAttach.restype = ctypes.c_int
        _libxext.XShmDetach.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo)]
        _libxext.XShmDetach.restype = ctypes.c_int
        _libxext.XShmGetImage.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XImage),
            ctypes.c_int, ctypes.c_int, ctypes.c_ulong,
        ]
        _libxext.XShmGetImage.restype = ctypes.c_int

        _libc.shmget.argtypes = [ctypes.c_int, ctypes.c_size_t, ctypes.c_int]
        _libc.shmget.restype = ctypes.c_int
        _libc.shmat.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        _libc.shmat.restype = ctypes.c_void_p
        _libc.shmdt.argtypes = [ctypes.c_void_p]
        _libc.shmdt.restype = ctypes.c_int
        _libc.shmctl.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        _libc.shmctl.restype = ctypes.c_int
    except AttributeError as exc:
        log.debug("XShm 符号缺失：%s", exc)
        return False
    _SHM_BOUND = True
    return True


def shm_available() -> bool:
    """当前环境是否可用 XShm（有 X 会话 + libXext 符号齐全）。"""
    if not os.environ.get("DISPLAY") or not _bind_shm():
        return False
    try:
        from ..x11 import X11

        x11 = X11.instance()
        return bool(_libxext.XShmQueryExtension(ctypes.c_void_p(x11.display_pointer)))
    except Exception as exc:  # noqa: BLE001
        log.debug("XShmQueryExtension 失败：%s", exc)
        return False


# --------------------------------------------------------------------------- #
# 抓帧器
# --------------------------------------------------------------------------- #
@dataclass
class GrabStats:
    frames: int = 0
    failures: int = 0
    backend: str = ""


class XShmGrabber:
    """基于 XShm 的零拷贝抓帧器。

    ``grab()`` 返回的 numpy 数组**直接指向共享内存** —— 调用方如果要在下一帧之后
    继续使用它，必须自己 ``.copy()``。这是刻意的：长截图主循环只在两帧之间比较，
    之后只需要灰度图，不需要整帧，拷贝 8MB 是纯浪费。
    """

    def __init__(self, x: int, y: int, width: int, height: int) -> None:
        if np is None:
            raise RuntimeError("numpy 不可用")
        if width <= 0 or height <= 0:
            raise ValueError("抓帧区域为空")
        # 必须自己确保符号已绑定：直接构造本类（主循环的 make_grabber 就是这么
        # 用的）时没人调过 shm_available() —— 未绑定的 ctypes 函数没有 restype，
        # XShmCreateImage 会返回裸 int，下一步 image.contents 直接 AttributeError，
        # 于是**永远**降级到慢 5 倍的 XGetImage（实测日志："XShm 抓帧不可用
        # （'int' object has no attribute 'contents'）"）。
        if not _bind_shm():
            raise RuntimeError("libXext 的 XShm 符号不可用")
        self.x, self.y = int(x), int(y)
        self.width, self.height = int(width), int(height)
        self.stats = GrabStats(backend="xshm")

        from ..x11 import X11

        self._x11 = X11.instance()
        self._dpy = ctypes.c_void_p(self._x11.display_pointer)
        self._screen = self._x11.screen
        self._seg = _XShmSegmentInfo()
        self._image: ctypes.POINTER(_XImage) | None = None
        self._buffer = None
        self._attached = False
        self._open()

    # ------------------------------------------------------------------ #
    def _open(self) -> None:
        visual = self._x11.default_visual()
        depth = self._x11.default_depth()
        if not visual or not depth:
            raise RuntimeError("无法取得默认 Visual/Depth")
        # XShmCreateImage 的 visual 绝不能是 NULL（会段错误），这里显式取默认 visual
        image = _libxext.XShmCreateImage(self._dpy, ctypes.c_void_p(visual), depth, 2,
                                         None, ctypes.byref(self._seg),
                                         self.width, self.height)
        if not image:
            raise RuntimeError("XShmCreateImage 失败")
        self._image = image

        size = int(image.contents.bytes_per_line) * self.height
        shmid = _libc.shmget(0x53504631, size, 0o600 | 0o1000)  # IPC_PRIVATE | IPC_CREAT
        if shmid < 0:
            raise RuntimeError(f"shmget 失败（errno={ctypes.get_errno()}）")
        address = _libc.shmat(shmid, None, 0)
        if address in (None, ctypes.c_void_p(-1).value):
            raise RuntimeError("shmat 失败")
        self._seg.shmid = shmid
        self._seg.shmaddr = ctypes.c_void_p(address)
        self._seg.readOnly = 0
        image.contents.data = ctypes.c_void_p(address)
        if not _libxext.XShmAttach(self._dpy, ctypes.byref(self._seg)):
            raise RuntimeError("XShmAttach 失败")
        self._attached = True

        stride = int(image.contents.bytes_per_line)
        self._buffer = (ctypes.c_char * (stride * self.height)).from_address(address)
        # stride 可能大于 width*4（行对齐），视图必须用 stride 才是正确画面
        self._view = np.frombuffer(self._buffer, dtype=np.uint8).reshape(
            self.height, stride // 4, 4)[:, : self.width, :]
        self._stride = stride
        log.info("XShm 抓帧器就绪：%dx%d+%d+%d stride=%d", self.width, self.height,
                 self.x, self.y, stride)

    # ------------------------------------------------------------------ #
    def grab(self):  # noqa: ANN201
        """抓一帧。返回指向共享内存的 ``(H, W, 4)`` BGRA 视图（下一帧会覆盖它）。"""
        if self._image is None:
            return None
        ok = _libxext.XShmGetImage(self._dpy, ctypes.c_ulong(self._x11.root),
                                   self._image, self.x, self.y, ctypes.c_ulong(0xFFFFFFFF))
        if not ok:
            self.stats.failures += 1
            return None
        self.stats.frames += 1
        return self._view

    def grab_copy(self):  # noqa: ANN201
        """抓一帧并立即拷贝（调用方需要长期持有时用）。"""
        frame = self.grab()
        return None if frame is None else frame.copy()

    def close(self) -> None:
        if self._attached:
            try:
                _libxext.XShmDetach(self._dpy, ctypes.byref(self._seg))
            except Exception as exc:  # noqa: BLE001
                log.debug("XShmDetach 失败：%s", exc)
            self._attached = False
        if self._image is not None:
            self._x11.destroy_image(self._image)
            self._image = None
        if self._seg.shmaddr:
            try:
                _libc.shmdt(ctypes.c_void_p(self._seg.shmaddr))
            except Exception as exc:  # noqa: BLE001
                log.debug("shmdt 失败：%s", exc)
            self._seg.shmaddr = ctypes.c_void_p(None)
        if self._seg.shmid:
            try:
                _libc.shmctl(self._seg.shmid, 0, None)  # IPC_RMID
            except Exception as exc:  # noqa: BLE001
                log.debug("shmctl 失败：%s", exc)
            self._seg.shmid = 0
        self._view = None
        self._buffer = None

    def __enter__(self) -> "XShmGrabber":
        return self

    def __exit__(self, *_exc) -> None:  # type: ignore[no-untyped-def]
        self.close()


class XGetImageGrabber:
    """``XGetImage`` 降级路径：每帧一次完整拷贝，但到处都能用。

    只有在 XShm 不可用时才会被选中 —— 它慢 5 倍，会直接限制长截图能支持的最大
    滚动速度。
    """

    def __init__(self, x: int, y: int, width: int, height: int) -> None:
        if np is None:
            raise RuntimeError("numpy 不可用")
        self.x, self.y = int(x), int(y)
        self.width, self.height = int(width), int(height)
        self.stats = GrabStats(backend="xgetimage")
        from ..x11 import X11

        self._x11 = X11.instance()

    def grab(self):  # noqa: ANN201
        try:
            data, width, height, stride, bpp, *_ = self._x11.grab_raw(
                self.x, self.y, self.width, self.height)
        except Exception as exc:  # noqa: BLE001
            log.debug("XGetImage 抓帧失败：%s", exc)
            self.stats.failures += 1
            return None
        if bpp != 32:
            # 24bpp/16bpp 不常见；交给上层用 Qt 路径，这里只处理 32bpp
            self.stats.failures += 1
            return None
        self.stats.frames += 1
        return np.frombuffer(data, dtype=np.uint8).reshape(height, stride // 4, 4)[
            :, :width, :]

    def close(self) -> None:
        return None


def make_grabber(x: int, y: int, width: int, height: int, *, prefer_shm: bool = True):  # noqa: ANN201
    """按可用性挑选抓帧器：优先 XShm，失败自动降级到 XGetImage。"""
    if prefer_shm:
        try:
            return XShmGrabber(x, y, width, height)
        except Exception as exc:  # noqa: BLE001 - 任何失败都降级，不能中断截图
            log.warning("XShm 抓帧不可用（%s），降级到 XGetImage（约慢 5 倍）", exc)
    return XGetImageGrabber(x, y, width, height)


#: 类型别名，方便上层标注
FrameGrabber = XShmGrabber | XGetImageGrabber
