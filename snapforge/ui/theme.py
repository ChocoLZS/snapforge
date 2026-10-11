"""设计系统：`design/tokens/*.json` → 语义令牌 → 全局 QSS.

**唯一真相源是 ``design/tokens/*.json``**（见 ``docs/09-视觉设计规范v2.md`` §0.3）。
令牌在构建期由 ``tools/gen_theme_tokens.py`` 编译成 ``snapforge/ui/_tokens.py``，
本模块只从那里取值 —— 运行期不读 JSON、不依赖 ``design/`` 目录（它不进 .deb/AppImage/wheel）。

三层结构
--------
1. **令牌组**：JSON 分组原样挂在 :class:`Theme` 上（``theme.surfaces["base"]``、
   ``theme.radii["xl"]``、``theme.durations["base"]["ms"]`` …），映射规则见
   :data:`TOKEN_GROUPS`，测试逐条比对 JSON，防止规范与代码漂移；
2. **语义标量**：把令牌落到具体属性（``theme.text_faint``、``theme.accent_solid``、
   ``theme.surface_hover`` …），映射表见 :data:`TOKEN_ALIASES`；
3. **v1 兼容名**：``bg`` / ``surface`` / ``elevated`` / ``text_muted`` / ``text_faint`` /
   ``accent`` / ``accent_hover`` / ``tooltip_bg`` / ``radius`` / ``font_size`` /
   ``animation_ms`` / ``toolbar_height`` / ``palette`` … 全部保留，只是取值换成 v2 的
   实测值。**没有任何 v1 名字被删除或改名。**

v1 名字 → v2 语义（值来自令牌，语义不变）
----------------------------------------
============================  ==========================  ==========================================
v1 属性                        v2 令牌                     说明
============================  ==========================  ==========================================
``bg``                        ``surface.base``            窗口底色
``surface``                   ``surface.raised``          卡片 / 面板
``elevated``                  ``surface.inset``           **凹**的输入井（v1 把输入框与浮层混用同一色）
``overlay``                   ``surface.overlay``         菜单 / 弹出层
``border``                    ``border.interactive``      控件静息描边（alpha 发丝线，非不透明灰）
``border_strong``             ``border.interactive-hover``
``text``                      ``text.primary``
``text_muted``                ``text.secondary``
``text_faint``                ``text.tertiary``           v1 的 3.63:1 失败 → 5.15:1
``accent``                    ``accent.text``             唯一可作为文字/图标的强调值
``accent_hover``              ``accent.text-hover``
``accent_pressed``            ``accent.text-pressed``
``danger`` / ``warning`` /    ``semantic.*-text``
``success``
``tooltip_bg``                ``surface.float``（深色）   见字段注释：浅色主题保留 v1 值以免打断存量调用方
``radius`` / ``radius_sm`` /  ``radius.md`` / ``radius.sm`` / 6 档圆角阶梯
``radius_lg``                 ``radius.lg``
``toolbar_radius``            ``componentMetrics.captureToolbar.radius``
``font_size``                 ``typography scale[body].px``  **单位改为 px**（v1 是 pt，规范 §5.2 禁止混用）
``animation_ms``              ``motion duration.base.ms``
``toolbar_height``            ``componentMetrics.captureToolbar.height``
``palette``                   ``annotation.palette``       编辑器的快速色板（10 色 + 3 中性）
============================  ==========================  ==========================================

**实心强调色填充必须用 ``accent_solid``**（白字 4.92:1）；``accent`` 只做文字/图标色
（规范 §4.5：``#0A84FF`` 同时承担两种角色正是白字只有 3.65:1 的根因）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QEasingCurve, QPointF
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette

from . import _tokens as _T

__all__ = [
    "Theme",
    "DARK",
    "LIGHT",
    "build_qss",
    "apply_theme",
    "pick_cjk_font",
    "with_alpha",
    "mix",
    "flatten",
    "parse_color",
    "toolbar_qss",
    "TOKEN_GROUPS",
    "TOKEN_ALIASES",
    "SHARED_TOKEN_FILES",
]


# --------------------------------------------------------------------------- #
# 颜色工具
# --------------------------------------------------------------------------- #
_RGBA_RE = re.compile(
    r"^rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*(?:,\s*([0-9.]+)\s*)?\)$",
    re.IGNORECASE,
)


def parse_color(value: str) -> QColor:
    """解析 ``#RGB`` / ``#RRGGBB`` / ``#AARRGGBB`` / ``rgb()`` / ``rgba()``。

    Qt 的 ``QColor(str)`` **不认** ``rgba(...)``（实测 PySide6 6.9.2 返回无效颜色），
    而 v2 令牌里有大量 ``rgba(...)`` alpha 层，所以这里自己解析。
    """
    text = str(value).strip()
    match = _RGBA_RE.match(text)
    if match:
        red, green, blue = (int(round(float(match.group(i)))) for i in (1, 2, 3))
        alpha = match.group(4)
        alpha_byte = 255 if alpha is None else int(round(float(alpha) * 255))
        return QColor(red, green, blue, max(0, min(255, alpha_byte)))
    return QColor(text)


def with_alpha(color: str, alpha: float) -> str:
    """把任意颜色令牌换成指定透明度的 ``rgba(...)`` 字符串。

    * ``with_alpha("#0A84FF", 0.2)`` → ``"rgba(10, 132, 255, 0.200)"``（v1 行为）；
    * 入参本身是 ``rgba(...)`` 时保留其 RGB、替换 alpha（v1 会退化成黑色，属缺陷）。
    """
    qcolor = parse_color(color)
    clamped = max(0.0, min(1.0, float(alpha)))
    return f"rgba({qcolor.red()}, {qcolor.green()}, {qcolor.blue()}, {clamped:.3f})"


def mix(color_a: str, color_b: str, ratio: float) -> str:
    """线性混色，``ratio=0`` 返回 a（不透明 ``#RRGGBB``）。"""
    a, b = parse_color(color_a), parse_color(color_b)
    ratio = max(0.0, min(1.0, float(ratio)))
    return QColor(
        int(a.red() + (b.red() - a.red()) * ratio),
        int(a.green() + (b.green() - a.green()) * ratio),
        int(a.blue() + (b.blue() - a.blue()) * ratio),
    ).name()


def flatten(color: str, backdrop: str) -> str:
    """把 alpha 层 ``color`` 合成到不透明背景 ``backdrop`` 上，返回 ``#RRGGBB``。

    QSS 里 ``:hover`` 会**替换**控件自身背景而不是叠在它上面，所以按钮/标签页的悬停底色
    必须预先合成成不透明色；列表项、菜单项这类背景透明的元素则可直接用 alpha 令牌。
    """
    top = parse_color(color)
    base = parse_color(backdrop)
    if top.alpha() == 255:
        return top.name()
    ratio = top.alphaF()
    return QColor(
        int(round(top.red() * ratio + base.red() * (1.0 - ratio))),
        int(round(top.green() * ratio + base.green() * (1.0 - ratio))),
        int(round(top.blue() * ratio + base.blue() * (1.0 - ratio))),
    ).name()


# --------------------------------------------------------------------------- #
# 令牌映射表（规范 ↔ 代码的机器可读契约，由测试逐条校验）
# --------------------------------------------------------------------------- #
#: ``design/tokens/<文件>.json`` 的顶层分组 → :class:`Theme` 上与 JSON **逐字对应**的属性。
#: 映射规则：``<文件>`` 的 ``<组>.<键…>`` ⇒ ``getattr(theme, TOKEN_GROUPS[文件][组])[<键…>]``。
TOKEN_GROUPS: dict[str, dict[str, str]] = {
    "dark": {
        "meta": "meta",
        "neutral": "neutrals",
        "surface": "surfaces",
        "text": "texts",
        "separator": "separators",
        "border": "borders",
        "focus": "focus",
        "accent": "accents",
        "semantic": "semantics",
        "scrim": "scrims",
        "material": "materials",
        "elevation": "elevation",
    },
    "light": {
        "meta": "meta",
        "neutral": "neutrals",
        "surface": "surfaces",
        "text": "texts",
        "separator": "separators",
        "border": "borders",
        "focus": "focus",
        "accent": "accents",
        "semantic": "semantics",
        "scrim": "scrims",
        "material": "materials",
        "elevation": "elevation",
    },
    "annotation": {
        "meta": "annotation_meta",
        "palette": "annotation_palette",
        "neutral": "annotation_neutral",
        "defaults": "annotation_defaults",
        "usageRules": "annotation_usage_rules",
        "halo": "annotation_halo",
    },
    "motion": {
        "meta": "motion_meta",
        "duration": "durations",
        "easing": "easings",
        "animation": "animation_table",
        "reducedMotionScale": "reduced_motion_scale",
        "reducedMotionKeep": "reduced_motion_keep",
    },
    "typography": {
        "meta": "typography_meta",
        "fontStack": "font_stack",
        "fontStackNotes": "font_stack_notes",
        "scale": "type_scale",
        "tabularNumerals": "tabular_numerals",
        "cjkRules": "cjk_rules",
        "lineHeight": "line_height",
    },
    "geometry": {
        "meta": "geometry_meta",
        "spacing": "spacing",
        "radius": "radii",
        "border": "border_widths",
        "elevation": "elevation_semantics",
        "icons": "icons",
        "componentMetrics": "component_metrics",
        "responsive": "responsive",
    },
}

#: 与主题无关的令牌文件（深/浅主题共用同一份值）。
SHARED_TOKEN_FILES: tuple[str, ...] = ("annotation", "motion", "typography", "geometry")

#: ``<令牌文件>:<JSON 路径>`` → :class:`Theme` 属性名（语义标量映射）。
#: ``dark`` / ``light`` 的条目逐主题校验，其余四个文件两个主题都校验。
TOKEN_ALIASES: dict[str, str] = {
    # ---- surface ----
    "dark:surface.canvas": "canvas",
    "dark:surface.base": "bg",
    "dark:surface.raised": "surface",
    "dark:surface.overlay": "overlay",
    "dark:surface.float": "float_surface",
    "dark:surface.inset": "elevated",
    "dark:surface.inset-raised": "inset_raised",
    "dark:surface.hover": "surface_hover",
    "dark:surface.hover-strong": "surface_hover_strong",
    "dark:surface.pressed": "surface_pressed",
    "dark:surface.selected": "surface_selected",
    "dark:surface.selected-strong": "surface_selected_strong",
    "dark:surface.selected-bar": "surface_selected_bar",
    "dark:surface.disabled": "surface_disabled",
    "dark:surface.skeleton": "surface_skeleton",
    "dark:surface.skeleton-shine": "surface_skeleton_shine",
    # ---- text ----
    "dark:text.primary": "text",
    "dark:text.secondary": "text_muted",
    "dark:text.tertiary": "text_faint",
    "dark:text.quaternary": "text_quaternary",
    "dark:text.disabled": "text_disabled",
    "dark:text.inverse": "text_inverse",
    "dark:text.on-accent": "text_on_accent",
    "dark:text.link": "text_link",
    "dark:text.on-material-primary": "on_material_primary",
    "dark:text.on-material-secondary": "on_material_secondary",
    "dark:text.on-material-tertiary": "on_material_tertiary",
    "dark:text.on-material-disabled": "on_material_disabled",
    # ---- separator / border / focus ----
    "dark:separator.hairline": "separator_hairline",
    "dark:separator.default": "separator",
    "dark:separator.strong": "separator_strong",
    "dark:separator.on-material": "separator_on_material",
    "dark:border.interactive": "border",
    "dark:border.interactive-hover": "border_strong",
    "dark:border.interactive-focus": "border_focus",
    "dark:border.hc": "border_hc",
    "dark:border.danger": "border_danger",
    "dark:focus.ring": "focus_ring",
    "dark:focus.ring-width": "focus_ring_width",
    "dark:focus.ring-offset": "focus_ring_offset",
    "dark:focus.ring-contrast-base": "focus_ring_contrast_base",
    "dark:focus.ring-contrast-card": "focus_ring_contrast_card",
    # ---- accent ----
    "dark:accent.text": "accent",
    "dark:accent.text-hover": "accent_hover",
    "dark:accent.text-pressed": "accent_pressed",
    "dark:accent.solid": "accent_solid",
    "dark:accent.solid-hover": "accent_solid_hover",
    "dark:accent.solid-pressed": "accent_solid_pressed",
    "dark:accent.on-solid": "accent_on_solid",
    "dark:accent.tint": "accent_tint",
    "dark:accent.tint-strong": "accent_tint_strong",
    "dark:accent.bar": "accent_bar",
    "dark:accent.ring": "accent_ring",
    # ---- semantic ----
    "dark:semantic.success-text": "success",
    "dark:semantic.success-solid": "success_solid",
    "dark:semantic.success-tint": "success_tint",
    "dark:semantic.warn-text": "warning",
    "dark:semantic.warn-solid": "warn_solid",
    "dark:semantic.warn-tint": "warn_tint",
    "dark:semantic.danger-text": "danger",
    "dark:semantic.danger-solid": "danger_solid",
    "dark:semantic.danger-tint": "danger_tint",
    "dark:semantic.info-text": "info",
    "dark:semantic.info-solid": "info_solid",
    "dark:semantic.info-tint": "info_tint",
    "dark:semantic.recording": "recording",
    "dark:semantic.recording-pulse": "recording_pulse",
    # ---- scrim ----
    "dark:scrim.veil": "scrim_veil",
    "dark:scrim.veil-strong": "scrim_veil_strong",
    "dark:scrim.veil-desaturate": "scrim_desaturate",
    "dark:scrim.veil-brightness": "scrim_brightness",
    "dark:scrim.dialog": "scrim_dialog",
    "dark:scrim.local": "scrim_local",
    # ---- material ----
    "dark:material.tint": "material_tint",
    "dark:material.tint-thin": "material_tint_thin",
    "dark:material.backdrop-blur": "material_blur",
    "dark:material.backdrop-downscale": "material_downscale",
    "dark:material.backdrop-saturate": "material_saturate",
    "dark:material.inner-highlight-top": "material_highlight_top",
    "dark:material.inner-highlight-bottom": "material_highlight_bottom",
    "dark:material.outer-stroke": "material_stroke",
    "dark:material.effective-over-white": "material_over_white",
    "dark:material.effective-over-black": "material_over_black",
    "dark:material.guarantee": "material_guarantee",
    # ---- elevation ----
    "dark:elevation.e0": "shadow_e0",
    "dark:elevation.e1": "shadow_e1",
    "dark:elevation.e2": "shadow_e2",
    "dark:elevation.e3": "shadow_e3",
    "dark:elevation.e4": "shadow_e4",
    "dark:elevation.e5": "shadow_e5",
    "dark:elevation.e5-ring": "shadow_ring",
    # ---- geometry：圆角阶梯 / 描边宽度 / 部件度量 ----
    "geometry:radius.none": "radius_none",
    "geometry:radius.xs": "radius_xs",
    "geometry:radius.sm": "radius_sm",
    "geometry:radius.md": "radius",
    "geometry:radius.lg": "radius_lg",
    "geometry:radius.xl": "radius_xl",
    "geometry:radius.full": "radius_full",
    "geometry:border.hairline.logical": "border_hairline",
    "geometry:border.default.logical": "border_width",
    "geometry:border.emphasis.logical": "border_emphasis",
    "geometry:border.focus.logical": "border_focus_width",
    "geometry:componentMetrics.captureToolbar.height": "toolbar_height",
    "geometry:componentMetrics.captureToolbar.radius": "toolbar_radius",
    "geometry:componentMetrics.toast.durationDefault": "toast_duration_ms",
    "geometry:componentMetrics.countdown.windowSize": "countdown_size",
    "geometry:componentMetrics.scrollbar.thickness": "scrollbar_thickness",
    "geometry:componentMetrics.pinWindow.minSize": "pin_min_size",
    "geometry:componentMetrics.recordBar.height": "record_bar_height",
    "geometry:spacing.semantic.pad-card": "pad_card",
    "geometry:spacing.semantic.pad-panel": "pad_panel",
    "geometry:spacing.semantic.row-height": "row_height",
    "geometry:spacing.semantic.gap-stack": "gap_stack",
    "geometry:spacing.semantic.gap-inline": "gap_inline",
    "geometry:spacing.semantic.titlebar-height": "titlebar_height",
    "geometry:spacing.semantic.statusbar-height": "statusbar_height",
    "geometry:spacing.semantic.nav-rail-width": "nav_rail_width",
    "geometry:spacing.semantic.setting-nav-width": "setting_nav_width",
    "geometry:spacing.semantic.detail-pane-width": "detail_pane_width",
    # ---- motion ----
    "motion:duration.base.ms": "animation_ms",
    # ---- typography ----
    "typography:scale": "type_scale",
    # ---- annotation ----
    "annotation:halo.width": "halo_width",
    "annotation:halo.dark": "halo_dark",
    "annotation:halo.light": "halo_light",
}

#: 深/浅主题同名别名（同一套路径在 light.json 上再校验一遍）
for _path in [p for p in TOKEN_ALIASES if p.startswith("dark:")]:
    TOKEN_ALIASES["light:" + _path.split(":", 1)[1]] = TOKEN_ALIASES[_path]
del _path

#: ``theme.token()`` 的前缀 → 候选属性（同名分组在不同文件里含义不同，按序尝试）
_TOKEN_ROOTS: dict[str, tuple[str, ...]] = {
    "neutral": ("neutrals",),
    "surface": ("surfaces",),
    "text": ("texts",),
    "separator": ("separators",),
    "border": ("borders", "border_widths"),
    "focus": ("focus", "border_widths"),
    "accent": ("accents",),
    "semantic": ("semantics",),
    "scrim": ("scrims",),
    "material": ("materials",),
    "elevation": ("elevation", "elevation_semantics"),
    "spacing": ("spacing",),
    "radius": ("radii",),
    "radii": ("radii",),
    "icons": ("icons",),
    "componentMetrics": ("component_metrics",),
    "responsive": ("responsive",),
    "duration": ("durations",),
    "easing": ("easings",),
    "animation": ("animation_table",),
    "scale": ("type_scale_by_key",),
    "fontStack": ("font_stack",),
    "palette": ("annotation_palette",),
    "halo": ("annotation_halo",),
    "defaults": ("annotation_defaults",),
    "usageRules": ("annotation_usage_rules",),
}


# --------------------------------------------------------------------------- #
# 主题
# --------------------------------------------------------------------------- #
@dataclass
class Theme:
    """一套完整的视觉令牌（v2）。

    字段分三类：**v1 兼容名**、**v2 语义标量**、**令牌组**（与 JSON 逐字对应的 dict/tuple）。
    所有取值都来自 ``snapforge/ui/_tokens.py``，本类不做任何硬编码颜色。
    """

    # ---------------- 元信息 ---------------- #
    name: str = "dark"
    scheme: str = "dark"                       # dark / light（== JSON meta.colorScheme）

    # ---------------- v1 兼容名（值 = v2 令牌） ---------------- #
    bg: str = ""                               # surface.base
    surface: str = ""                          # surface.raised
    elevated: str = ""                         # surface.inset（凹的输入井）
    overlay: str = ""                          # surface.overlay
    border: str = ""                           # border.interactive
    border_strong: str = ""                    # border.interactive-hover
    text: str = ""                             # text.primary
    text_muted: str = ""                       # text.secondary
    text_faint: str = ""                       # text.tertiary
    accent: str = ""                           # accent.text（文字/图标专用）
    accent_hover: str = ""                     # accent.text-hover
    accent_pressed: str = ""                   # accent.text-pressed
    danger: str = ""                           # semantic.danger-text
    warning: str = ""                          # semantic.warn-text
    success: str = ""                          # semantic.success-text
    #: v1 遗留：**永远深色**的浮层底。toolbar.py / text_input.py 里写死了浅色文字
    #: （#E8E8EF / #C9C9D4 / #F2F2F7），所以浅色主题也不能换成 surface.overlay（白）。
    #: 深色主题取规范令牌 surface.float；浅色主题保留 v1 值，等 §9.5 属性浮层重构时统一。
    tooltip_bg: str = ""
    tooltip_text: str = ""                     # 与 tooltip_bg 配对的前景色
    radius_sm: int = 0                         # radius.sm = 6
    radius: int = 0                            # radius.md = 8（标准控件）
    radius_lg: int = 0                         # radius.lg = 12（卡片/弹出层）
    toolbar_radius: int = 0                    # captureToolbar.radius = 16
    font_family: str = ""                      # 解析后的界面字体（apply_theme 回填）
    font_size: int = 0                         # **px**（v1 是 pt；规范 §5.2 禁止混用）
    animation_ms: int = 0                      # duration.base.ms = 200
    toolbar_height: int = 0                    # captureToolbar.height = 44
    palette: tuple[str, ...] = ()               # 编辑器快速色板（标注色板 10 色 + 3 中性）

    # ---------------- v2 语义标量：表面 ---------------- #
    canvas: str = ""
    float_surface: str = ""
    inset_raised: str = ""
    surface_hover: str = ""
    surface_hover_strong: str = ""
    surface_pressed: str = ""
    surface_selected: str = ""
    surface_selected_strong: str = ""
    surface_selected_bar: str = ""
    surface_disabled: str = ""
    surface_skeleton: str = ""
    surface_skeleton_shine: str = ""

    # ---------------- v2 语义标量：文本 ---------------- #
    text_quaternary: str = ""
    text_disabled: str = ""
    text_inverse: str = ""
    text_on_accent: str = ""
    text_link: str = ""
    on_material_primary: str = ""
    on_material_secondary: str = ""
    on_material_tertiary: str = ""
    on_material_disabled: str = ""

    # ---------------- v2 语义标量：分隔线 / 描边 / 焦点 ---------------- #
    separator_hairline: str = ""
    separator: str = ""
    separator_strong: str = ""
    separator_on_material: str = ""
    border_focus: str = ""
    border_hc: str = ""
    border_danger: str = ""
    focus_ring: str = ""
    focus_ring_width: int = 0
    focus_ring_offset: int = 0
    focus_ring_contrast_base: float = 0.0
    focus_ring_contrast_card: float = 0.0

    # ---------------- v2 语义标量：强调色 ---------------- #
    accent_solid: str = ""
    accent_solid_hover: str = ""
    accent_solid_pressed: str = ""
    accent_on_solid: str = ""
    accent_tint: str = ""
    accent_tint_strong: str = ""
    accent_bar: str = ""
    accent_ring: str = ""

    # ---------------- v2 语义标量：语义色 ---------------- #
    success_solid: str = ""
    success_tint: str = ""
    warn_solid: str = ""
    warn_tint: str = ""
    danger_solid: str = ""
    danger_tint: str = ""
    info: str = ""
    info_solid: str = ""
    info_tint: str = ""
    recording: str = ""
    recording_pulse: str = ""

    # ---------------- v2 语义标量：遮罩 / 材质 ---------------- #
    scrim_veil: str = ""
    scrim_veil_strong: str = ""
    scrim_desaturate: float = 0.0
    scrim_brightness: float = 0.0
    scrim_dialog: str = ""
    scrim_local: str = ""
    material_tint: str = ""
    material_tint_thin: str = ""
    material_blur: int = 0
    material_downscale: int = 0
    material_saturate: float = 0.0
    material_highlight_top: str = ""
    material_highlight_bottom: str = ""
    material_stroke: str = ""
    material_over_white: str = ""
    material_over_black: str = ""

    # ---------------- v2 语义标量：几何 / 动效 / 排版 ---------------- #
    radius_none: int = 0
    radius_xs: int = 0
    radius_xl: int = 0
    radius_full: int = 0
    border_hairline: float = 0.0
    border_width: float = 0.0
    border_emphasis: float = 0.0
    border_focus_width: float = 0.0
    font_size_px: int = 0
    pad_card: int = 0
    pad_panel: int = 0
    row_height: int = 0
    gap_stack: int = 0
    gap_inline: int = 0
    titlebar_height: int = 0
    statusbar_height: int = 0
    nav_rail_width: int = 0
    setting_nav_width: int = 0
    detail_pane_width: int = 0
    toast_duration_ms: int = 0
    countdown_size: int = 0
    scrollbar_thickness: int = 0
    pin_min_size: int = 0
    record_bar_height: int = 0

    # ---------------- v2 语义标量：标注 ---------------- #
    halo_width: float = 0.0
    halo_dark: str = ""
    halo_light: str = ""
    #: 5×2 蛇形排列的显示顺序（规范 §4.9 强制），元素是 ``annotation_palette`` 的 key
    annotation_grid: tuple[str, ...] = ()

    # ---------------- 令牌组（与 JSON 逐字对应） ---------------- #
    meta: dict[str, Any] = field(default_factory=dict)                 # dark/light.json 的 meta
    annotation_meta: dict[str, Any] = field(default_factory=dict)
    motion_meta: dict[str, Any] = field(default_factory=dict)
    typography_meta: dict[str, Any] = field(default_factory=dict)
    geometry_meta: dict[str, Any] = field(default_factory=dict)
    neutrals: dict[str, Any] = field(default_factory=dict)
    surfaces: dict[str, Any] = field(default_factory=dict)
    texts: dict[str, Any] = field(default_factory=dict)
    separators: dict[str, Any] = field(default_factory=dict)
    borders: dict[str, Any] = field(default_factory=dict)
    focus: dict[str, Any] = field(default_factory=dict)
    accents: dict[str, Any] = field(default_factory=dict)
    semantics: dict[str, Any] = field(default_factory=dict)
    scrims: dict[str, Any] = field(default_factory=dict)
    materials: dict[str, Any] = field(default_factory=dict)
    material_guarantee: dict[str, Any] = field(default_factory=dict)
    elevation: dict[str, Any] = field(default_factory=dict)          # dark/light：e0–e5 + e5-ring
    elevation_semantics: dict[str, Any] = field(default_factory=dict)  # geometry：语义说明
    shadow_e0: dict[str, Any] = field(default_factory=dict)
    shadow_e1: dict[str, Any] = field(default_factory=dict)
    shadow_e2: dict[str, Any] = field(default_factory=dict)
    shadow_e3: dict[str, Any] = field(default_factory=dict)
    shadow_e4: dict[str, Any] = field(default_factory=dict)
    shadow_e5: dict[str, Any] = field(default_factory=dict)
    shadow_ring: str = ""
    spacing: dict[str, Any] = field(default_factory=dict)
    radii: dict[str, Any] = field(default_factory=dict)
    border_widths: dict[str, Any] = field(default_factory=dict)
    icons: dict[str, Any] = field(default_factory=dict)
    component_metrics: dict[str, Any] = field(default_factory=dict)
    responsive: dict[str, Any] = field(default_factory=dict)
    durations: dict[str, Any] = field(default_factory=dict)
    easings: dict[str, Any] = field(default_factory=dict)
    animation_table: tuple[dict[str, Any], ...] = ()
    reduced_motion_scale: float = 1.0
    reduced_motion_keep: tuple[str, ...] = ()
    font_stack: dict[str, Any] = field(default_factory=dict)
    font_stack_notes: dict[str, Any] = field(default_factory=dict)
    type_scale: tuple[dict[str, Any], ...] = ()
    type_scale_by_key: dict[str, Any] = field(default_factory=dict)
    tabular_numerals: dict[str, Any] = field(default_factory=dict)
    cjk_rules: dict[str, Any] = field(default_factory=dict)
    line_height: dict[str, Any] = field(default_factory=dict)
    annotation_palette: tuple[dict[str, Any], ...] = ()
    annotation_neutral: tuple[dict[str, Any], ...] = ()
    annotation_defaults: dict[str, Any] = field(default_factory=dict)
    annotation_usage_rules: dict[str, Any] = field(default_factory=dict)
    annotation_halo: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------ #
    # 基础查询
    # ------------------------------------------------------------------ #
    def color(self, name: str) -> QColor:
        """取颜色令牌为 :class:`QColor`（支持 ``rgba(...)``，v1 只支持 ``#RRGGBB``）。"""
        value = getattr(self, name, self.text)
        if not isinstance(value, str):
            return parse_color(self.text)
        parsed = parse_color(value)
        return parsed if parsed.isValid() else parse_color(self.text)

    def css(self, name: str) -> str:
        """取令牌的字符串形式（供 QSS 拼接）。"""
        return str(getattr(self, name, self.text))

    def is_dark(self) -> bool:
        return self.name != "light"

    def derive(self, **overrides: object) -> "Theme":
        """复制一份主题并覆盖指定字段（其余令牌原样保留）。"""
        data = {f: getattr(self, f) for f in self.__dataclass_fields__}  # type: ignore[attr-defined]
        data.update(overrides)
        return Theme(**data)  # type: ignore[arg-type]

    def token(self, path: str) -> Any:
        """按 JSON 路径取令牌：``theme.token("surface.base")`` / ``theme.token("radii.xl")``。

        这是 :data:`TOKEN_GROUPS` 的便捷入口；同名分组按 :data:`_TOKEN_ROOTS` 的顺序尝试。
        """
        head, _, rest = str(path).partition(".")
        for attr in _TOKEN_ROOTS.get(head, ()):
            node: Any = getattr(self, attr, None)
            if node is None:
                continue
            for key in [k for k in rest.split(".") if k]:
                if isinstance(node, dict) and key in node:
                    node = node[key]
                else:
                    node = None
                    break
            if node is not None:
                return node
        raise KeyError(f"未知令牌：{path}")

    # ------------------------------------------------------------------ #
    # 几何
    # ------------------------------------------------------------------ #
    def space(self, key: str | int) -> int:
        """取 4pt 栅格间距：``space("gap-stack")`` / ``space(12)``。"""
        table = {**self.spacing, **self.spacing.get("semantic", {})}
        return int(table.get(str(key), key))

    def radius_for_height(self, height: float) -> int:
        """按元素高度取圆角（规范 §6.2 的机械规则）。"""
        for band in self.radii.get("byHeight", ()):
            if float(height) <= float(band["heightMax"]):
                return int(band["radius"])
        return int(self.radii.get("xl", self.radius_lg))

    def shadow(self, level: str) -> dict[str, Any]:
        """取多层阴影配方（``e0``–``e5``）；配合 §6.4 的 ``paint_shadow`` 使用。"""
        return self.elevation.get(str(level), {})

    def shadow_layers(self, level: str) -> tuple[tuple[float, float], ...]:
        """``(dilate, alpha)`` 逐层展开，直接喂给逐层 ``drawRoundedRect``。"""
        spec = self.shadow(level)
        return tuple(zip(spec.get("dilate", ()), spec.get("layers", ())))

    # ------------------------------------------------------------------ #
    # 动效
    # ------------------------------------------------------------------ #
    def duration_ms(self, key: str, default: int | None = None) -> int:
        """时长令牌的毫秒值（``instant`` / ``micro`` / … / ``cinematic``）。"""
        entry = self.durations.get(str(key))
        if isinstance(entry, dict) and "ms" in entry:
            return int(entry["ms"])
        if default is not None:
            return int(default)
        digits = re.findall(r"\d+", str(key))
        return int(digits[-1]) if digits else self.animation_ms

    def easing(self, key: str) -> QEasingCurve:
        """缓动令牌 → :class:`QEasingCurve`（``qt`` 字段 + ``control`` 控制点）。"""
        spec = self.easings.get(str(key)) or self.easings.get("standard") or {}
        curve = QEasingCurve()
        type_name = str(spec.get("qt", "")).rsplit(".", 1)[-1]
        curve_type = getattr(QEasingCurve.Type, type_name, None)
        if curve_type is not None:
            curve.setType(curve_type)
        control = spec.get("control")
        if control and type_name == "BezierSpline":
            first = QPointF(float(control[0]), float(control[1]))
            second = QPointF(float(control[2]), float(control[3]))
            # 规范 §7.1 写的是 addCubicBezierSpline，但 PySide6 6.9.2 只绑定了
            # addCubicBezierSegment（C++ 侧两者等价：(0,0)→c1→c2→(1,1)）。
            if hasattr(curve, "addCubicBezierSpline"):
                curve.addCubicBezierSpline(first, second)
            else:
                curve.addCubicBezierSegment(first, second, QPointF(1.0, 1.0))
        if "amplitude" in spec and type_name in ("OutBack", "InBack", "InOutBack"):
            curve.setAmplitude(float(spec["amplitude"]))
        return curve

    def animation(self, key: str) -> dict[str, Any] | None:
        """按 key 取动画清单条目（``motion.json`` 的 ``animation`` 表）。"""
        for entry in self.animation_table:
            if entry.get("key") == key:
                return entry
        return None

    def animation_duration(self, key: str, reduced: bool = False) -> int:
        """动画时长（ms）；``reduced=True`` 时按 §7.3 降级为 90ms 交叉淡入。"""
        entry = self.animation(key)
        if entry is None:
            return 0
        if reduced and key not in self.reduced_motion_keep:
            return self.duration_ms("micro")
        return self.duration_ms(str(entry.get("duration", "base")))

    # ------------------------------------------------------------------ #
    # 排版
    # ------------------------------------------------------------------ #
    def type_style(self, key: str) -> dict[str, Any]:
        """取字号阶梯条目（``display`` / ``title-1`` / … / ``mono``）。"""
        entry = self.type_scale_by_key.get(str(key))
        if entry is None:
            entry = self.type_scale_by_key.get("body", {})
        return entry

    def font_px(self, key: str) -> int:
        return int(self.type_style(key).get("px", self.font_size))

    def line_px(self, key: str) -> int:
        return int(self.type_style(key).get("linePx", self.font_px(key)))

    def font_weight(self, key: str) -> int:
        return int(self.type_style(key).get("weight", 400))

    def letter_spacing_px(self, key: str) -> float:
        """``letterSpacingEm`` → 逻辑像素（中文一律 0，规范 §5.5）。"""
        style = self.type_style(key)
        return float(style.get("letterSpacingEm", 0.0)) * float(style.get("px", 0))

    def font(self, key: str = "body") -> QFont:
        """按字号令牌构造 :class:`QFont`（**px** + 字体栈 + 字距）。

        规范 §5.2/§5.4 的硬性要求：只用 ``setPixelSize``（禁止 pt）、用
        ``setFamilies`` 让拉丁走 Inter、汉字回退思源黑体。
        """
        style = self.type_style(key)
        font = QFont()
        families = list(self.font_stack.get("mono" if key == "mono" else "sans", ()))
        if families:
            font.setFamilies(families)
        font.setPixelSize(int(style.get("px", self.font_size)))
        try:
            font.setWeight(QFont.Weight(int(style.get("weight", 400))))
        except ValueError:  # pragma: no cover - 令牌只允许 400/500/600/700
            font.setWeight(QFont.Weight.Normal)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, self.letter_spacing_px(key))
        return font

    # ------------------------------------------------------------------ #
    # 标注
    # ------------------------------------------------------------------ #
    def annotation_entry(self, key: str) -> dict[str, Any]:
        """按 key 取标注色（``vermilion`` … ``rose``）。"""
        for entry in self.annotation_palette:
            if entry.get("key") == key:
                return entry
        return self.annotation_palette[0] if self.annotation_palette else {}

    def annotation_color(self, key: str) -> str:
        """按 key 取标注主色 ``base``。"""
        return str(self.annotation_entry(key).get("base", ""))

    def halo_color(self, background_luminance: float) -> str:
        """自适应护边颜色：局部亮度 > 0.30 → 深护边，否则浅护边（规范 §4.9）。"""
        return self.halo_dark if background_luminance > 0.30 else self.halo_light


# --------------------------------------------------------------------------- #
# v1 遗留常量（唯一保留在代码里的两个字面值）
# --------------------------------------------------------------------------- #
#: 浅色主题下**依然深色**的浮层底与配对前景：``toolbar.py`` 的颜色/线宽菜单与
#: ``widgets/text_input.py`` 都把浅色文字（#E8E8EF / #C9C9D4 / #F2F2F7）写死在
#: 深色浮层上，若浅色主题改用 ``surface.overlay``（纯白）会直接变成白底白字。
#: 保留 v1 数值还有一个好处：这两个值不在 dark.json / light.json 里，因此不触犯
#: §4.11 ⑧「浅色主题禁止复用深色主题的色值」。等 §9.5「属性浮层」重构时再换成
#: ``surface.overlay`` + ``e3`` 阴影 + ``text.primary``。
_V1_TOOLTIP_BG = "#2B2B33"
_V1_TOOLTIP_TEXT = "#F2F2F7"


# --------------------------------------------------------------------------- #
# 从令牌构建主题
# --------------------------------------------------------------------------- #
def _index_by_key(entries: Any, key: str = "key") -> dict[str, Any]:
    return {str(entry[key]): entry for entry in entries if key in entry}


def _build_theme(scheme: str) -> Theme:
    """按 ``scheme``（``dark`` / ``light``）从生成令牌构建主题。"""
    tokens = _T.DARK_TOKENS if scheme == "dark" else _T.LIGHT_TOKENS
    ann = _T.ANNOTATION_TOKENS
    mot = _T.MOTION_TOKENS
    typ = _T.TYPOGRAPHY_TOKENS
    geo = _T.GEOMETRY_TOKENS

    surface = tokens["surface"]
    text = tokens["text"]
    separator = tokens["separator"]
    border = tokens["border"]
    focus = tokens["focus"]
    accent = tokens["accent"]
    semantic = tokens["semantic"]
    scrim = tokens["scrim"]
    material = tokens["material"]
    elevation = tokens["elevation"]
    spacing = geo["spacing"]
    semantic_spacing = spacing["semantic"]
    radius = geo["radius"]
    widths = geo["border"]
    metrics = geo["componentMetrics"]
    scale = typ["scale"]
    scale_by_key = _index_by_key(scale)
    durations = mot["duration"]

    # 标注色板：§4.9 强制的 5 列 × 2 行蛇形顺序 —— 第 1 行暖→冷（槽位 1–5），
    # 第 2 行冷→暖（槽位 10→6），中性三色排在最后。顺序由 JSON 的 slot 推导，不手写。
    by_slot = sorted(ann["palette"], key=lambda entry: entry["slot"])
    display_order = by_slot[:5] + list(reversed(by_slot[5:10]))
    grid = tuple(entry["key"] for entry in display_order)
    palette_hexes = [entry["base"] for entry in display_order]
    neutral_hexes = [entry["base"] for entry in ann["neutral"]]

    # tooltip_bg / tooltip_text：深色主题取规范令牌 surface.float，浅色主题保留 v1 的
    # 「永远深色浮层」配色（见 _V1_TOOLTIP_* 注释）。
    if scheme == "dark":
        tooltip_bg, tooltip_text = surface["float"], text["on-material-primary"]
    else:
        tooltip_bg, tooltip_text = _V1_TOOLTIP_BG, _V1_TOOLTIP_TEXT

    data: dict[str, Any] = {
        "name": scheme,
        "scheme": str(tokens["meta"].get("colorScheme", scheme)),
        # ---------------- v1 兼容名 ---------------- #
        "bg": surface["base"],
        "surface": surface["raised"],
        "elevated": surface["inset"],
        "overlay": surface["overlay"],
        "border": border["interactive"],
        "border_strong": border["interactive-hover"],
        "text": text["primary"],
        "text_muted": text["secondary"],
        "text_faint": text["tertiary"],
        "accent": accent["text"],
        "accent_hover": accent["text-hover"],
        "accent_pressed": accent["text-pressed"],
        "danger": semantic["danger-text"],
        "warning": semantic["warn-text"],
        "success": semantic["success-text"],
        "tooltip_bg": tooltip_bg,
        "tooltip_text": tooltip_text,
        "radius_sm": radius["sm"],
        "radius": radius["md"],
        "radius_lg": radius["lg"],
        "toolbar_radius": metrics["captureToolbar"]["radius"],
        "font_family": "",
        "font_size": scale_by_key["body"]["px"],
        "font_size_px": scale_by_key["body"]["px"],
        "animation_ms": durations["base"]["ms"],
        "toolbar_height": metrics["captureToolbar"]["height"],
        "palette": tuple(palette_hexes + neutral_hexes),
        # ---------------- 表面 ---------------- #
        "canvas": surface["canvas"],
        "float_surface": surface["float"],
        "inset_raised": surface["inset-raised"],
        "surface_hover": surface["hover"],
        "surface_hover_strong": surface["hover-strong"],
        "surface_pressed": surface["pressed"],
        "surface_selected": surface["selected"],
        "surface_selected_strong": surface["selected-strong"],
        "surface_selected_bar": surface["selected-bar"],
        "surface_disabled": surface["disabled"],
        "surface_skeleton": surface["skeleton"],
        "surface_skeleton_shine": surface["skeleton-shine"],
        # ---------------- 文本 ---------------- #
        "text_quaternary": text["quaternary"],
        "text_disabled": text["disabled"],
        "text_inverse": text["inverse"],
        "text_on_accent": text["on-accent"],
        "text_link": text["link"],
        "on_material_primary": text["on-material-primary"],
        "on_material_secondary": text["on-material-secondary"],
        "on_material_tertiary": text["on-material-tertiary"],
        "on_material_disabled": text["on-material-disabled"],
        # ---------------- 分隔线 / 描边 / 焦点 ---------------- #
        "separator_hairline": separator["hairline"],
        "separator": separator["default"],
        "separator_strong": separator["strong"],
        "separator_on_material": separator["on-material"],
        "border_focus": border["interactive-focus"],
        "border_hc": border["hc"],
        "border_danger": border["danger"],
        "focus_ring": focus["ring"],
        "focus_ring_width": focus["ring-width"],
        "focus_ring_offset": focus["ring-offset"],
        "focus_ring_contrast_base": focus["ring-contrast-base"],
        "focus_ring_contrast_card": focus["ring-contrast-card"],
        # ---------------- 强调色 ---------------- #
        "accent_solid": accent["solid"],
        "accent_solid_hover": accent["solid-hover"],
        "accent_solid_pressed": accent["solid-pressed"],
        "accent_on_solid": accent["on-solid"],
        "accent_tint": accent["tint"],
        "accent_tint_strong": accent["tint-strong"],
        "accent_bar": accent["bar"],
        "accent_ring": accent["ring"],
        # ---------------- 语义色 ---------------- #
        "success_solid": semantic["success-solid"],
        "success_tint": semantic["success-tint"],
        "warn_solid": semantic["warn-solid"],
        "warn_tint": semantic["warn-tint"],
        "danger_solid": semantic["danger-solid"],
        "danger_tint": semantic["danger-tint"],
        "info": semantic["info-text"],
        "info_solid": semantic["info-solid"],
        "info_tint": semantic["info-tint"],
        "recording": semantic["recording"],
        "recording_pulse": semantic["recording-pulse"],
        # ---------------- 遮罩 / 材质 ---------------- #
        "scrim_veil": scrim["veil"],
        "scrim_veil_strong": scrim["veil-strong"],
        "scrim_desaturate": scrim["veil-desaturate"],
        "scrim_brightness": scrim["veil-brightness"],
        "scrim_dialog": scrim["dialog"],
        "scrim_local": scrim["local"],
        "material_tint": material["tint"],
        "material_tint_thin": material["tint-thin"],
        "material_blur": material["backdrop-blur"],
        "material_downscale": material["backdrop-downscale"],
        "material_saturate": material["backdrop-saturate"],
        "material_highlight_top": material["inner-highlight-top"],
        "material_highlight_bottom": material["inner-highlight-bottom"],
        "material_stroke": material["outer-stroke"],
        "material_over_white": material["effective-over-white"],
        "material_over_black": material["effective-over-black"],
        "material_guarantee": material["guarantee"],
        # ---------------- 几何 ---------------- #
        "radius_none": radius["none"],
        "radius_xs": radius["xs"],
        "radius_xl": radius["xl"],
        "radius_full": radius["full"],
        "border_hairline": widths["hairline"]["logical"],
        "border_width": widths["default"]["logical"],
        "border_emphasis": widths["emphasis"]["logical"],
        "border_focus_width": widths["focus"]["logical"],
        "pad_card": semantic_spacing["pad-card"],
        "pad_panel": semantic_spacing["pad-panel"],
        "row_height": semantic_spacing["row-height"],
        "gap_stack": semantic_spacing["gap-stack"],
        "gap_inline": semantic_spacing["gap-inline"],
        "titlebar_height": semantic_spacing["titlebar-height"],
        "statusbar_height": semantic_spacing["statusbar-height"],
        "nav_rail_width": semantic_spacing["nav-rail-width"],
        "setting_nav_width": semantic_spacing["setting-nav-width"],
        "detail_pane_width": semantic_spacing["detail-pane-width"],
        "toast_duration_ms": metrics["toast"]["durationDefault"],
        "countdown_size": metrics["countdown"]["windowSize"],
        "scrollbar_thickness": metrics["scrollbar"]["thickness"],
        "pin_min_size": metrics["pinWindow"]["minSize"],
        "record_bar_height": metrics["recordBar"]["height"],
        # ---------------- 标注 ---------------- #
        "halo_width": ann["halo"]["width"],
        "halo_dark": ann["halo"]["dark"],
        "halo_light": ann["halo"]["light"],
        "annotation_grid": grid,
        # ---------------- 令牌组 ---------------- #
        "meta": tokens["meta"],
        "annotation_meta": ann["meta"],
        "motion_meta": mot["meta"],
        "typography_meta": typ["meta"],
        "geometry_meta": geo["meta"],
        "neutrals": tokens["neutral"],
        "surfaces": surface,
        "texts": text,
        "separators": separator,
        "borders": border,
        "focus": focus,
        "accents": accent,
        "semantics": semantic,
        "scrims": scrim,
        "materials": material,
        "elevation": elevation,
        "elevation_semantics": geo["elevation"],
        "shadow_e0": elevation["e0"],
        "shadow_e1": elevation["e1"],
        "shadow_e2": elevation["e2"],
        "shadow_e3": elevation["e3"],
        "shadow_e4": elevation["e4"],
        "shadow_e5": elevation["e5"],
        "shadow_ring": elevation["e5-ring"],
        "spacing": spacing,
        "radii": radius,
        "border_widths": widths,
        "icons": geo["icons"],
        "component_metrics": metrics,
        "responsive": geo["responsive"],
        "durations": durations,
        "easings": mot["easing"],
        "animation_table": tuple(mot["animation"]),
        "reduced_motion_scale": mot["reducedMotionScale"],
        "reduced_motion_keep": tuple(mot["reducedMotionKeep"]),
        "font_stack": typ["fontStack"],
        "font_stack_notes": typ["fontStackNotes"],
        "type_scale": tuple(scale),
        "type_scale_by_key": scale_by_key,
        "tabular_numerals": typ["tabularNumerals"],
        "cjk_rules": typ["cjkRules"],
        "line_height": typ["lineHeight"],
        "annotation_palette": tuple(ann["palette"]),
        "annotation_neutral": tuple(ann["neutral"]),
        "annotation_defaults": ann["defaults"],
        "annotation_usage_rules": ann["usageRules"],
        "annotation_halo": ann["halo"],
    }
    return Theme(**data)


DARK = _build_theme("dark")

LIGHT = _build_theme("light")


# --------------------------------------------------------------------------- #
# 字体
# --------------------------------------------------------------------------- #
def _font_candidates() -> tuple[str, ...]:
    """字体回退链：令牌 ``fontStack.sans`` 里能覆盖中文的排前面，其余保持原序。

    ``pick_cjk_font()`` 返回的单一字体名会被 ``QPainter`` 直接使用（标注文字），
    所以必须优先返回**含汉字字形**的族；v1 把 Ubuntu/Noto Sans 排在 CJK 前面，
    在 Ubuntu 上会挑到纯拉丁字体（靠 Qt 逐字回退兜底）。
    """
    stack = list(_T.TYPOGRAPHY_TOKENS["fontStack"]["sans"])
    cjk = [name for name in stack if any(tag in name for tag in ("CJK", "Han", "SC"))]
    rest = [name for name in stack if name not in cjk]
    return tuple(cjk + rest)


_FONT_CANDIDATES: tuple[str, ...] = _font_candidates()


def pick_cjk_font() -> str:
    """挑选一个存在且覆盖中文的界面字体。"""
    families = set(QFontDatabase.families())
    for candidate in _FONT_CANDIDATES:
        if candidate in families:
            return candidate
    for family in sorted(families):
        if "CJK" in family and "Sans" in family:
            return family
    return ""


# --------------------------------------------------------------------------- #
# QSS
# --------------------------------------------------------------------------- #
def build_qss(theme: Theme, *, toolbar: bool = True) -> str:
    """生成全局样式表；``toolbar`` 控制是否包含截图工具条专用规则。

    选择器与 v1 保持一致（不改动窗口/控件结构），但取值全部来自令牌，并修正了
    规范 §4.10 点名的三处失败：主按钮白字、标签页选中、浅色分隔线。
    """
    t = theme
    accent = t.accent                    # 文字/图标强调色 accent.text
    accent_fill = t.accent_solid         # 实心填充 accent.solid（白字 4.92:1）
    muted = t.text_muted
    handle = t.float_surface
    # :hover / :pressed 会替换控件自身背景，必须先合成到表面色上
    hover_bg = flatten(t.surface_hover, t.surface)
    pressed_bg = flatten(t.surface_pressed, t.surface)
    flat_hover = flatten(t.surface_hover, t.bg)
    disabled_bg = flatten(t.surface_disabled, t.surface)
    mono_stack = ", ".join(f'"{name}"' for name in t.font_stack.get("mono", ())[:2]) + ", monospace"
    qss = f"""
* {{
    outline: none;  /* TODO(P1 焦点环)：规范 §12.1 要求删除本行并由自绘 focus.ring 接管；
                       移除会让所有控件立刻套用 Fusion 默认虚线焦点框，故留给控件重构一并处理 */
}}
QWidget {{
    background: {t.bg};
    color: {t.text};
    font-family: "{t.font_family}", "Noto Sans CJK SC", sans-serif;
    font-size: {t.font_size}px;
}}
QToolTip {{
    background: {t.tooltip_bg};
    color: {t.tooltip_text};
    border: 1px solid {t.separator_on_material};
    border-radius: {t.radius}px;
    padding: 6px 9px;
    font-size: {t.font_px('caption')}px;
}}
QLabel {{ background: transparent; }}
QLabel[role="title"] {{ font-size: {t.font_px('title-1')}px; font-weight: 700; }}
QLabel[role="subtitle"] {{ font-size: {t.font_px('title-3')}px; font-weight: 600; }}
QLabel[role="muted"], QLabel[muted="true"] {{ color: {muted}; }}
QLabel[role="hint"] {{ color: {t.text_faint}; font-size: {t.font_px('caption')}px; }}
QLabel[role="mono"] {{ font-family: {mono_stack}; }}

/* ---------------- 卡片 / 面板 ---------------- */
QFrame[card="true"], QWidget[card="true"] {{
    background: {t.surface};
    border: 1px solid {t.separator_hairline};
    border-radius: {t.radius_lg}px;
}}
QFrame[panel="true"] {{
    background: {t.surface};
    border: none;
    border-radius: {t.radius_xl}px;
}}
QFrame[separator="true"] {{
    background: {t.separator};
    max-height: 1px;
    border: none;
}}
QScrollArea {{ background: transparent; border: none; }}

/* ---------------- 按钮 ---------------- */
QPushButton {{
    background: {t.surface};
    color: {t.text};
    border: 1px solid {t.border};
    border-radius: {t.radius}px;
    padding: 7px 16px;
    font-weight: 600;
    min-height: 18px;
}}
QPushButton:hover {{ background: {hover_bg}; border-color: {t.border_strong}; }}
QPushButton:pressed {{ background: {pressed_bg}; }}
QPushButton:disabled {{ color: {t.text_disabled}; background: {disabled_bg}; }}
QPushButton[primary="true"] {{
    background: {accent_fill}; border-color: {accent_fill}; color: {t.accent_on_solid};
}}
QPushButton[primary="true"]:hover {{ background: {t.accent_solid_hover}; border-color: {t.accent_solid_hover}; }}
QPushButton[primary="true"]:pressed {{ background: {t.accent_solid_pressed}; }}
QPushButton[primary="true"]:disabled {{ background: {disabled_bg}; border-color: {t.border}; color: {t.text_disabled}; }}
QPushButton[danger="true"] {{ background: transparent; border-color: {t.border_danger}; color: {t.danger}; }}
QPushButton[danger="true"]:hover {{ background: {t.danger_tint}; }}
QPushButton[flat="true"] {{
    background: transparent; border: none; padding: 6px 10px; color: {muted};
}}
QPushButton[flat="true"]:hover {{ background: {flat_hover}; color: {t.text}; }}
QPushButton[flat="true"]:checked {{ background: {t.accent_tint}; color: {t.text}; }}
/* 选中态 = accent.tint 底 + text.primary 字（规范 §4.5 禁止 accent 压在 tint 上：实测仅 4.04:1） */
QPushButton:checked {{ background: {t.accent_tint}; border-color: {accent}; color: {t.text}; }}

/* ---------------- 输入控件 ---------------- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
    background: {t.elevated};
    border: 1px solid {t.border};
    border-radius: {t.radius}px;
    padding: 6px 10px;
    selection-background-color: {accent_fill};
    selection-color: {t.accent_on_solid};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus,
QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {t.border_focus}; }}
QLineEdit:disabled, QComboBox:disabled {{ color: {t.text_disabled}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: none; border-left: 4px solid transparent; border-right: 4px solid transparent;
    border-top: 5px solid {muted}; margin-right: 8px; }}
QComboBox QAbstractItemView {{
    background: {t.overlay};
    border: 1px solid {t.separator};
    border-radius: {t.radius_lg}px;
    padding: 4px;
    selection-background-color: {t.accent_tint};
    selection-color: {t.text};
    outline: none;
}}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    background: transparent; border: none; width: 16px;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    border-left: 3px solid transparent; border-right: 3px solid transparent;
    border-bottom: 4px solid {muted};
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    border-left: 3px solid transparent; border-right: 3px solid transparent;
    border-top: 4px solid {muted};
}}
QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 17px; height: 17px; border-radius: {t.radius_xs}px;
    border: {t.border_emphasis}px solid {t.border_strong}; background: {t.elevated};
}}
QRadioButton::indicator {{ border-radius: 9px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ border-color: {accent}; }}
QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
    background: {accent_fill}; border-color: {accent_fill};
    image: none;
}}
QCheckBox::indicator:checked {{ border-radius: {t.radius_xs}px; }}

/* ---------------- 滑块 ---------------- */
QSlider::groove:horizontal {{ height: 4px; background: {t.elevated}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {accent_fill}; border-radius: 2px; }}
QSlider::handle:horizontal {{
    background: {handle}; width: 14px; height: 14px; margin: -6px 0; border-radius: 7px;
    border: 1px solid {t.border_strong};
}}
QSlider::handle:horizontal:hover {{ background: {t.accent_solid_hover}; }}
QSlider::groove:vertical {{ width: 4px; background: {t.elevated}; border-radius: 2px; }}
QSlider::sub-page:vertical {{ background: {accent_fill}; border-radius: 2px; }}
QSlider::handle:vertical {{ background: {handle}; width: 14px; height: 14px; margin: 0 -6px; border-radius: 7px; }}

/* ---------------- 滚动条 ---------------- */
QScrollBar:vertical {{ background: transparent; width: {t.scrollbar_thickness}px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {with_alpha(muted, 0.42)}; border-radius: 5px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: {with_alpha(muted, 0.68)}; }}
QScrollBar:horizontal {{ background: transparent; height: {t.scrollbar_thickness}px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {with_alpha(muted, 0.42)}; border-radius: 5px; min-width: 32px; }}
QScrollBar::handle:horizontal:hover {{ background: {with_alpha(muted, 0.68)}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---------------- 列表 / 表格 ---------------- */
QListWidget, QListView, QTreeWidget, QTableWidget {{
    background: {t.surface}; border: 1px solid {t.separator};
    border-radius: {t.radius_lg}px; padding: 4px; outline: none;
}}
QListWidget::item, QListView::item, QTreeWidget::item {{
    padding: 7px 9px; border-radius: {t.radius_sm}px; color: {t.text};
}}
QListWidget::item:hover, QListView::item:hover, QTreeWidget::item:hover {{
    background: {t.surface_hover};
}}
/* 悬停/选中一律 text.primary：v1 的 accent_hover 压在 accent@0.22 上只有 4.41:1 */
QListWidget::item:selected, QListView::item:selected, QTreeWidget::item:selected {{
    background: {t.surface_selected}; color: {t.text};
}}
QHeaderView::section {{
    background: {t.surface}; color: {muted}; border: none; padding: 6px;
    border-bottom: 1px solid {t.separator};
}}

/* ---------------- 标签页 ---------------- */
QTabWidget::pane {{ border: none; background: transparent; }}
QTabBar::tab {{
    background: transparent; color: {muted}; padding: 8px 14px; margin-right: 4px;
    border-radius: {t.radius_sm}px; font-weight: 600;
}}
QTabBar::tab:hover {{ background: {hover_bg}; color: {t.text}; }}
/* 修复 §4.10：v1 的 accent 字压在 accent@0.18 底上只有 4.04:1 */
QTabBar::tab:selected {{ background: {t.accent_tint}; color: {t.text}; }}

/* ---------------- 菜单 ---------------- */
QMenu {{
    background: {t.overlay}; border: 1px solid {t.separator};
    border-radius: {t.radius_lg}px; padding: 6px;
}}
QMenu::item {{ padding: 7px 26px 7px 12px; border-radius: {t.radius_sm}px; }}
QMenu::item:selected {{ background: {t.accent_tint}; color: {t.text}; }}
QMenu::item:disabled {{ color: {t.text_disabled}; }}
QMenu::separator {{ height: 1px; background: {t.separator}; margin: 5px 8px; }}
QMenu::icon {{ padding-left: 6px; }}

/* ---------------- 其它 ---------------- */
QGroupBox {{
    border: 1px solid {t.separator}; border-radius: {t.radius_xl}px;
    margin-top: 14px; padding: 14px 12px 10px 12px; font-weight: 600;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {muted}; }}
QProgressBar {{
    background: {t.elevated}; border: none; border-radius: 4px; height: 6px; text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{ background: {accent_fill}; border-radius: 4px; }}
QStatusBar {{ background: {t.bg}; color: {muted}; }}
QToolBar {{ background: {t.surface}; border: none; spacing: 4px; padding: 4px; }}
QSplitter::handle {{ background: {t.separator}; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
"""
    return qss


def toolbar_qss(theme: Theme) -> str:
    """截图工具条 / 浮层专用 QSS —— 规范 §3.2 的材质四层（着色 + 外描边）落在 QSS 层。

    工具条**永远**是深色材质（toolbar.py 里写死了浅色图标），所以默认取 :data:`DARK`
    的令牌，而不是当前主题的。
    """
    t = theme
    return f"""
QWidget#CaptureToolbar {{
    background: {t.material_tint};
    border: 1px solid {t.material_stroke};
    border-radius: {t.toolbar_radius}px;
}}
QWidget#CaptureToolbar QToolButton {{
    background: transparent;
    border: none;
    border-radius: {t.radius}px;
    padding: 4px;
    color: {t.on_material_primary};
}}
QWidget#CaptureToolbar QToolButton:hover {{
    background: {t.surface_hover_strong};
}}
QWidget#CaptureToolbar QToolButton:checked {{
    background: {t.accent_tint_strong};
}}
QWidget#CaptureToolbar QToolButton:pressed {{
    background: {t.surface_pressed};
}}
QWidget#CaptureToolbar QLabel {{
    color: {t.on_material_secondary};
}}
QWidget#CaptureToolbar QFrame[separator="true"] {{
    background: {t.separator_on_material};
    max-width: 1px;
    border: none;
}}
"""


#: v1 常量：截图工具条的深色材质 QSS（由 :func:`toolbar_qss` 从 DARK 令牌生成）
TOOLBAR_QSS = toolbar_qss(DARK)


# --------------------------------------------------------------------------- #
# 应用到 QApplication
# --------------------------------------------------------------------------- #
def apply_theme(app, theme: Theme) -> Theme:  # type: ignore[no-untyped-def]
    """把主题应用到 QApplication（QSS + 调色板 + 字体）。"""
    if not theme.font_family:
        theme = theme.derive(font_family=pick_cjk_font())
    app.setStyle("Fusion")
    app.setStyleSheet(build_qss(theme) + TOOLBAR_QSS)

    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, theme.color("bg"))
    palette.setColor(QPalette.ColorRole.WindowText, theme.color("text"))
    palette.setColor(QPalette.ColorRole.Base, theme.color("surface"))
    palette.setColor(QPalette.ColorRole.AlternateBase, theme.color("elevated"))
    palette.setColor(QPalette.ColorRole.Text, theme.color("text"))
    palette.setColor(QPalette.ColorRole.Button, theme.color("surface"))
    palette.setColor(QPalette.ColorRole.ButtonText, theme.color("text"))
    # 选中态用 accent.solid：白字 4.92:1（v1 用 #0A84FF 只有 3.65:1）
    palette.setColor(QPalette.ColorRole.Highlight, theme.color("accent_solid"))
    palette.setColor(QPalette.ColorRole.HighlightedText, theme.color("accent_on_solid"))
    palette.setColor(QPalette.ColorRole.Link, theme.color("accent"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, theme.color("tooltip_bg"))
    palette.setColor(QPalette.ColorRole.ToolTipText, theme.color("tooltip_text"))
    palette.setColor(QPalette.ColorRole.PlaceholderText, theme.color("text_faint"))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, theme.color("text_disabled"))
    app.setPalette(palette)

    font = QFont()
    families = ([theme.font_family] if theme.font_family else []) + list(
        theme.font_stack.get("sans", ())
    )
    if families:
        font.setFamilies(families)
    font.setPixelSize(theme.font_size)
    font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    app.setFont(font)
    return theme
