"""标注工具条与样式的**完备性**测试.

这个文件里的每一条都对应一个真实缺陷 —— 而且都是「功能实现了，用户却用不到」
那一类：渲染器写好了、快捷键绑好了、配置项加了，但界面上没有入口，
或者入口的键名写错了导致控件永远不出现。这类缺陷跑单元测试是发现不了的，
因为它们不报错、不抛异常，只是**什么都没发生**。

来源：``docs/12-截图工具栏交互规范.md`` 的现状取证（D3–D6）。
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from snapforge.core.annotate import KINDS, STYLE_FIELDS, Style  # noqa: E402
from snapforge.ui.overlay.toolbar import (ANNOTATION_TOOLS, TOOL_GROUPS, TOOL_PROPS,  # noqa: E402
                                          CaptureToolbar)

pytestmark = pytest.mark.usefixtures("qapp")


def _style_shell():
    """一个只借用 ``_on_style_changed`` 的替身。

    ``_STYLE_CASTS`` / ``_on_style_changed`` 都是 ``CaptureOverlay`` 的类成员，
    但直接实例化会触发真实抓屏。所以取一个空壳 + 显式借用那两个类属性。
    """
    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    class _Shell:
        _STYLE_CASTS = CaptureOverlay._STYLE_CASTS
        _on_style_changed = CaptureOverlay._on_style_changed

        def __init__(self):
            self.style = Style()
            self.tool = None
            self.selected_shape = None
            self.toolbar = None

        def notify_repaint(self):
            return None

    return _Shell()


# --------------------------------------------------------------------------- #
# 可达性：有渲染器就必须有入口
# --------------------------------------------------------------------------- #
def _reachable_tools() -> list[str]:
    return [tool for _group, _default, members in TOOL_GROUPS
            for tool, _icon, _tip in members]


def test_every_annotatable_kind_has_a_toolbar_entry():
    """``KINDS`` 里每个能画的形状都必须能从工具条点到。

    ``spotlight`` 曾经就是反例：渲染器实现了、快捷键 ``S`` 绑了、
    ``KINDS`` 里有它，但工具条上**没有按钮** —— 用户永远用不到。
    """
    unreachable = sorted(set(KINDS) - set(_reachable_tools()))
    assert not unreachable, (
        f"这些形状有渲染器但工具条上没有入口，用户点不到：{unreachable}")


def test_toolbar_entries_are_all_real_kinds():
    """反过来也要成立：工具条上不能有渲染器不认识的工具。"""
    bogus = sorted(set(_reachable_tools()) - set(KINDS))
    assert not bogus, f"工具条上有渲染器不认识的工具：{bogus}"


def test_annotation_tools_list_matches_groups():
    """扁平清单（编辑器在用）与分组（工具条在用）必须是同一批工具。"""
    flat = {name for name, _icon, _tip in ANNOTATION_TOOLS}
    grouped = set(_reachable_tools())
    assert flat == grouped, (
        f"两者不一致 —— 编辑器与截图工具条会显示出不同的工具集：\n"
        f"  只在扁平清单里：{sorted(flat - grouped)}\n"
        f"  只在分组里    ：{sorted(grouped - flat)}")


# --------------------------------------------------------------------------- #
# 属性：每个工具都要有得可调，且键必须是真字段
# --------------------------------------------------------------------------- #
def test_every_tool_exposes_at_least_one_property():
    empty = sorted(tool for tool in _reachable_tools() if not TOOL_PROPS.get(tool))
    assert not empty, f"这些工具选中后属性条是空的：{empty}"


def test_tool_properties_are_real_style_fields():
    """属性条上的键必须能在 ``Style`` 上找到 —— 否则点了没有任何反应。

    用白名单校验而不是 setattr，就是为了不让拼错的键静默变成一个幽灵属性。
    """
    bad: list[str] = []
    for tool, keys in TOOL_PROPS.items():
        for key in keys:
            if key not in STYLE_FIELDS:
                bad.append(f"{tool}.{key}")
    assert not bad, f"这些属性键不是 Style 字段（改了不会生效）：{bad}"


def test_colour_is_adjustable_for_every_painting_tool():
    """除了纯几何的遮盖类（马赛克/模糊），每个工具都应该能改颜色。"""
    no_color = [tool for tool in _reachable_tools()
                if tool not in ("mosaic", "blur", "blur_brush", "frosted", "gel", "spotlight")
                and "color" not in TOOL_PROPS.get(tool, [])]
    assert not no_color, f"这些工具改不了颜色：{no_color}"


# --------------------------------------------------------------------------- #
# 属性条真的会把控件建出来
# --------------------------------------------------------------------------- #
def test_property_bar_builds_widgets_for_every_tool():
    """``set_state`` 之后属性条必须真的建出控件，而不只是"看起来有配置"。"""
    toolbar = CaptureToolbar.__new__(CaptureToolbar)   # 不建窗口，只验映射
    from snapforge.ui.overlay.toolbar import _PropertyBar
    from snapforge.ui.theme import DARK

    bar = _PropertyBar(DARK)
    style = Style()
    missing: list[str] = []
    for tool in sorted(set(_reachable_tools())):
        bar.update_for(tool, style)
        if not bar._widgets:
            missing.append(tool)
    assert not missing, f"这些工具的属性条建不出任何控件：{missing}"
    del toolbar


def test_property_bar_builds_every_declared_key():
    """**每个声明了的属性键都必须真的建出控件**，一个都不能静默丢失。

    ``text_outline``（文字描边）就这样消失了几个版本：``TOOL_PROPS`` 里声明了，
    ``_build`` 没有对应分支返回 None，``update_for`` 直接 ``continue`` ——
    渲染器支持、模型有字段、用户却永远调不了。旧的"至少一个控件"断言
    抓不住这种"六个里丢了第五个"的缺陷。
    """
    from snapforge.ui.overlay.toolbar import _PropertyBar
    from snapforge.ui.theme import DARK

    bar = _PropertyBar(DARK)
    style = Style()
    dropped: list[str] = []
    for tool, keys in TOOL_PROPS.items():
        bar.update_for(tool, style)
        for key in keys:
            if key not in bar._widgets:
                dropped.append(f"{tool}.{key}")
    assert not dropped, f"这些属性在 TOOL_PROPS 里声明了、属性条上却没有控件：{dropped}"


def test_text_tool_exposes_full_typography():
    """文字工具的二级属性条必须有完整的排版设置：字体/字号/颜色/粗斜体/描边/底色。

    对应需求「文字的大小，颜色，字体等设置也要在二级工具栏中完善」：
    ``font_family`` 曾经完全没有 UI，``text_outline`` 声明了却建不出控件，
    ``text_background`` 只能开/关、不能选色（渲染写死黑色）。
    """
    required = {"color", "font_family", "font_size", "bold", "italic",
                "text_outline", "text_background", "text_bg_color"}
    missing = required - set(TOOL_PROPS.get("text", []))
    assert not missing, f"文字工具的二级属性条缺少这些设置：{sorted(missing)}"


# --------------------------------------------------------------------------- #
# D3：属性之间必须正交，不能互相改写
# --------------------------------------------------------------------------- #
def test_width_no_longer_overwrites_font_size():
    """改粗细不能改字号。

    曾经 ``font_size = width × 6``：用户把字号调到 24，再动一下粗细，字号就被
    悄悄改掉；粗细 8px 还会强制字号变成 48px。属性之间必须各自记住自己的值。
    """
    style = Style(font_size=24, width=3)

    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    shell = _style_shell()
    shell.style = style
    shell.tool = None
    shell.selected_shape = None
    shell.toolbar = None
    shell.notify_repaint = lambda: None
    CaptureOverlay._on_style_changed(shell, "width", 8)
    assert style.width == 8
    assert style.font_size == 24, "改粗细把字号带跑了"


def test_font_size_does_not_overwrite_width():
    style = Style(font_size=24, width=3)

    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    shell = _style_shell()
    shell.style = style
    shell.tool = "text"
    shell.selected_shape = None
    shell.toolbar = None
    shell.notify_repaint = lambda: None
    CaptureOverlay._on_style_changed(shell, "font_size", 40)
    assert style.font_size == 40
    assert style.width == 3, "改字号把线宽带跑了"


def test_colour_change_keeps_fill_colour_in_sync():
    """唯一**保留**的联动：改描边色要同步填充色，否则红框里填着上次的蓝色。"""
    style = Style(color="#111111", fill_color="#222222")

    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    shell = _style_shell()
    shell.style = style
    shell.tool = "rect"
    shell.selected_shape = None
    shell.toolbar = None
    shell.notify_repaint = lambda: None
    CaptureOverlay._on_style_changed(shell, "color", "#CA312E")
    assert style.color == "#CA312E"
    assert style.fill_color == "#CA312E"


def test_style_change_rejects_unknown_keys():
    """未知键必须被忽略，而不是静默写进对象（拼错一个字母就等于没生效）。"""
    style = Style()

    from snapforge.ui.overlay.capture_overlay import CaptureOverlay

    shell = _style_shell()
    shell.style = style
    shell.tool = "rect"
    shell.selected_shape = None
    shell.toolbar = None
    shell.notify_repaint = lambda: None
    CaptureOverlay._on_style_changed(shell, "colour", "#FF0000")     # 英式拼写
    assert not hasattr(style, "colour"), "拼错的键被静默写进了 Style"


# --------------------------------------------------------------------------- #
# 默认样式必须符合设计规范
# --------------------------------------------------------------------------- #
def test_default_colour_comes_from_the_annotation_palette():
    """默认色必须来自 §4.9 的色板，而不是旧的 iOS 霓虹色。

    ``#FF3B30`` 被 §4.11 禁令⑦ 明确排除；色板里的色都解到相对亮度 [0.10, 0.30]，
    保证对纯白与纯黑同时 ≥3:1。
    """
    from snapforge.core.config import DEFAULT_PALETTE

    style = Style()
    assert style.color in DEFAULT_PALETTE, (
        f"默认描边色 {style.color} 不在设计规范色板里")
    assert style.fill_color in DEFAULT_PALETTE
