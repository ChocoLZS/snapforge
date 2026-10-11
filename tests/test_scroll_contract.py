"""长截图模块的**契约测试**：跨模块的属性/签名一致性.

写这个测试的原因很具体：``core/scroll/`` 是按文档拆成多个纯函数模块的，
出现过「matcher 用 ``params.X``，而 ``params.py`` 里还没有这个字段」这种
**只有跑到那行才炸**的断裂 —— 而且它出现在长截图主循环的数据路径上，
单测各自的模块都不会发现。

这里用 AST 静态扫描替代"跑一遍看看"：只要有人访问了 ``params.X``，
就断言 ``ScrollParams`` 真的有 ``X``。同类检查还包括：

* ``loop.py`` 依赖的引擎函数确实存在且可调用；
* ``ScrollDocument`` 的字段被 UI 层用到时确实存在；
* 纯函数模块**不 import PySide6 / 不 import x11**（这是 L1 单测能脱屏跑的
  前提，也是文档写死的依赖方向）；
* 自动滚动模式的删除被钉死（``ScrollSession`` 不得再有 enable_auto）。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCROLL_DIR = ROOT / "snapforge" / "core" / "scroll"

#: 必须保持"纯计算"的模块：不得依赖 Qt / X11
PURE_MODULES = ("matcher.py", "fixed.py", "stitcher.py", "params.py", "loop.py")
FORBIDDEN_IMPORTS = ("PySide6", "shiboken6", "x11", "PyQt")


def _parse(name: str) -> ast.Module:
    return ast.parse((SCROLL_DIR / name).read_text(encoding="utf-8"), filename=name)


def test_scroll_params_attributes_all_exist() -> None:
    """`params.X` 访问的每个属性都必须在 `ScrollParams` 上真实存在。"""
    from snapforge.core.scroll.params import ScrollParams

    available = set(ScrollParams.__dataclass_fields__)
    available.update(name for name in dir(ScrollParams) if not name.startswith("__"))

    missing: dict[str, set[str]] = {}
    for path in sorted(SCROLL_DIR.glob("*.py")):
        tree = _parse(path.name)
        used: set[str] = set()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "params"):
                used.add(node.attr)
        unknown = {name for name in used if name not in available}
        if unknown:
            missing[path.name] = unknown

    assert not missing, (
        "有模块访问了 ScrollParams 上不存在的字段（会在运行到那一行时才炸）：\n"
        + "\n".join(f"  {name}: {sorted(attrs)}" for name, attrs in missing.items()))


def test_pure_modules_do_not_import_qt_or_x11() -> None:
    """纯函数模块不得 import PySide6 / x11（文档写死的依赖方向）。"""
    offenders: list[str] = []
    for name in PURE_MODULES:
        path = SCROLL_DIR / name
        if not path.exists():
            continue
        tree = _parse(name)
        for node in ast.walk(tree):
            module = None
            if isinstance(node, ast.Import):
                module = ",".join(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                # 相对导入：from ..x11 import X11 / from ...core import ...
                if node.level:
                    module = "." * node.level + module
            if module and any(token in module for token in FORBIDDEN_IMPORTS):
                offenders.append(f"{name}:{node.lineno} → {module}")
    assert not offenders, (
        "纯函数模块引入了 Qt / X11 依赖，会导致 L1 单测无法脱离显示环境运行：\n"
        + "\n".join(offenders))


def test_loop_only_calls_existing_engine_functions() -> None:
    """`loop.py` 依赖的引擎函数必须真实存在（防止并行开发时的接口漂移）。"""
    from snapforge.core.scroll import fixed, matcher, stitcher, watcher

    expected = {
        "matcher": (matcher, ["gray_from_bgr", "estimate_offset"]),
        "fixed": (fixed, ["detect_fixed_bottom", "content_bottom"]),
        "stitcher": (stitcher, ["ScrollDocument", "StitchCanvas"]),
        "watcher": (watcher, ["CaptureThread"]),
    }
    problems: list[str] = []
    for module_name, (module, names) in expected.items():
        for name in names:
            if not hasattr(module, name):
                problems.append(f"{module_name}.{name} 不存在")
    assert not problems, "长截图引擎接口漂移：\n" + "\n".join(problems)


def test_scroll_document_contract() -> None:
    """`ScrollDocument` 必须提供 UI 层依赖的字段与方法。"""
    from snapforge.core.scroll.stitcher import ScrollDocument

    document = ScrollDocument()
    for attribute in ("rgb", "width", "height", "frames", "gaps",
                      "best_guesses", "fixed_top", "fixed_bottom",
                      "message", "ok"):
        assert hasattr(document, attribute), f"ScrollDocument 缺少 {attribute}"
    assert document.is_valid() is False
    document.ok, document.width, document.height = True, 10, 10
    assert document.is_valid() is True


def test_session_does_not_expose_auto_scroll() -> None:
    """自动滚动已删除：ScrollSession 不得再有 enable_auto/disable_auto。"""
    from snapforge.core.scroll.session import ScrollSession

    assert not hasattr(ScrollSession, "enable_auto"), (
        "自动滚动模式已删除，ScrollSession 不应再有 enable_auto")
    assert not hasattr(ScrollSession, "disable_auto")


def test_scroll_session_converts_bgr_correctly() -> None:
    """颜色通道不能反：画布内部是 BGR，转 QImage 必须用 ``Format_BGR888``。

    这个坑很隐蔽 —— 通道反了以后图片"能显示"，只是红蓝互换，
    截图类工具里这意味着用户拿到一张颜色错误的图。
    """
    pytest.importorskip("PySide6")
    from snapforge.core.scroll.stitcher import ScrollDocument
    from snapforge.core.scroll.session import ScrollSession

    numpy = pytest.importorskip("numpy")
    # 纯蓝 (B=255, G=0, R=0)：若误用 RGB888 会变成纯红
    array = numpy.zeros((4, 4, 3), dtype=numpy.uint8)
    array[:, :, 0] = 255
    document = ScrollDocument(rgb=array, width=4, height=4, ok=True)
    image = ScrollSession.to_qimage(document)
    assert not image.isNull()
    color = image.pixelColor(1, 1)
    assert (color.red(), color.green(), color.blue()) == (0, 0, 255), (
        f"颜色通道反了：得到 RGB({color.red()},{color.green()},{color.blue()})")
