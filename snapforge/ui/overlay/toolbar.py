"""截图工具条：**两级结构**（主行 + 随工具变化的属性条）.

## 为什么要两级

改之前是一行 ~20 个扁平按钮：12 个标注工具 + 撤销/复制/保存/贴图/OCR/长图/录屏/关闭
全挤在一起。后果有三个，都是真实体验问题：

1. **同类工具分散**：矩形和椭圆隔了好几个图标，用户要在一条 1000px 长的条子里找；
2. **属性无处安放**：颜色和粗细只能塞两个弹出菜单，而箭头样式、填充、字号、
   马赛克块大小这些**根本没地方放** —— 于是「功能有但不能用」；
3. **主次不分**：截图完成时最该点的「复制/保存」和画图时才用的工具同等显眼。

## 现在的结构

::

    ┌─────────────────────────────────────────────────────────────────────────┐
    │ [▣][◫][⛶][▢][↻][⏱] │ [▭▾][↗▾][✎▾][T][①][▦▾] │ ↶↷🗑 │ ⧉💾▣✎ │ ⬚⛶⏺ │ ✕ │
    └─────────────────────────────────────────────────────────────────────────┘
    ┌─────────────────────────────────────────────────────────────────────────┐
    │ ●●●●●●●●●● │ ● ● ● ● ● ● │ 填充 │ 不透明度 ────○── │        ← 属性条（二级）
    └─────────────────────────────────────────────────────────────────────────┘

* **同类工具收进一个按钮**（矩形/椭圆、箭头/直线、画笔/荧光笔、马赛克/模糊/色块），
  按钮右下角有个小三角表示「还有同族工具」。
* **点击规则**（与 Snipaste / PixPin 一致）：未激活时点一下 = 用当前成员；
  **已激活时再点 = 展开同族选择**。右键也能展开。这样一个图标既能快速用，
  又能挑同族，不必长按、也不必多占一个下拉箭头的位置。
* **属性条随工具变**：矩形给颜色/粗细/填充/不透明度；箭头额外给箭头样式；
  文字给字号/加粗/斜体/底色 —— 只显示当前工具**真正用得上**的属性。

## 与旧接口的兼容

``ANNOTATION_TOOLS`` 与 ``ToolButton`` 仍按原样导出（编辑器工具条在用），
``CaptureToolbar`` 也保留全部旧方法与信号，遮罩层不需要知道自己拿到的是两级版本。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QFontDatabase, QPainter, QPainterPath
from PySide6.QtWidgets import (QColorDialog, QComboBox, QFrame, QHBoxLayout, QLabel, QLayout,
                               QMenu, QPushButton, QSizePolicy, QSlider, QToolButton,
                               QVBoxLayout, QWidget)

from ...core.config import DEFAULT_PALETTE, QUALITY_PRESET_LABELS
from ...core.log import get_logger
from .. import icons
from ..theme import Theme, with_alpha
from ..widgets.tooltip import ToolTipController

log = get_logger(__name__)

__all__ = ["CaptureToolbar", "ToolButton", "ANNOTATION_TOOLS", "MASK_TOOLS", "TOOL_GROUPS", "TOOL_PROPS"]

MASK_TOOLS = [
    ("mosaic", "mosaic", "方块马赛克 (M)"),
    ("blur", "blur", "模糊 (B)"),
    ("blur_brush", "blur-brush", "手绘模糊"),
    ("frosted", "frosted", "磨砂玻璃"),
    ("gel", "gel", "透明凝胶"),
    ("redact", "redact", "色块遮挡 (D)"),
]
_SPOTLIGHT = ("spotlight", "spotlight", "聚光灯 (S)")

#: 编辑器和键盘快捷键使用的完整工具清单。
ANNOTATION_TOOLS: list[tuple[str, str, str]] = [
    ("rect", "rect", "矩形 (R)"),
    ("ellipse", "ellipse", "椭圆 (E)"),
    ("arrow", "arrow", "箭头 (A)"),
    ("line", "line", "直线 (L)"),
    ("pen", "pen", "画笔 (P)"),
    ("highlight", "highlight", "荧光笔 (H)"),
    ("text", "text", "文字 (T)"),
    ("number", "number", "序号 (N)"),
    *MASK_TOOLS,
    _SPOTLIGHT,
]

#: 主行上的工具组：(组名, 默认成员, [(工具名, 图标, 提示)])
TOOL_GROUPS: list[tuple[str, str, list[tuple[str, str, str]]]] = [
    ("shape", "rect", [("rect", "rect", "矩形 (R)"),
                       ("ellipse", "ellipse", "椭圆 (E)")]),
    ("line", "arrow", [("arrow", "arrow", "箭头 (A)"),
                       ("line", "line", "直线 (L)")]),
    ("pen", "pen", [("pen", "pen", "画笔 (P)"),
                    ("highlight", "highlight", "荧光笔 (H)")]),
    ("text", "text", [("text", "text", "文字 (T)")]),
    ("number", "number", [("number", "number", "序号 (N)")]),
    ("mask", "mosaic", [*MASK_TOOLS, _SPOTLIGHT]),
]

#: 每个工具需要哪些属性（顺序即显示顺序）。只列**真正用得上**的。
TOOL_PROPS: dict[str, list[str]] = {
    "rect": ["color", "width", "fill", "fill_opacity", "opacity", "corner_radius"],
    "ellipse": ["color", "width", "fill", "fill_opacity", "opacity"],
    "arrow": ["color", "width", "arrow_style", "opacity"],
    "line": ["color", "width", "opacity"],
    "pen": ["color", "width", "opacity"],
    # 荧光笔的「不透明度」默认只有 45%（它本来就是半透明高亮），
    # 所以这个滑杆对它是**必需**的，不是可选项
    "highlight": ["color", "width", "opacity"],
    "text": ["color", "font_family", "font_size", "bold", "italic", "text_outline",
             "text_background", "text_bg_color"],
    "number": ["color", "font_size", "number_style"],
    "mosaic": ["block"],
    "blur": ["blur_radius"],
    "blur_brush": ["brush_size", "blur_radius"],
    "frosted": ["blur_radius"],
    "gel": ["blur_radius"],
    "redact": ["color", "opacity"],
    "spotlight": ["opacity", "corner_radius"],
}

#: 工具名 → 一句话说明（只进悬停气泡，不进弹出菜单 —— 菜单要保持一行一个）
TOOL_DESCRIPTIONS: dict[str, str] = {
    "rect": "拖动画框，可调粗细、填充与圆角",
    "ellipse": "拖动画椭圆，Shift 约束为正圆",
    "arrow": "拖动从起点拉到终点，可换实心/空心/双向",
    "line": "拖动画直线，Shift 约束 45° 步进",
    "pen": "按住拖动自由绘制",
    "highlight": "半透明高亮笔，压住文字仍可见",
    "text": "拖动框出文字区域后输入，支持字体/字号/描边/底色",
    "number": "点击落一个自动递增的序号",
    "mosaic": "拖动打马赛克，块大小可调",
    "blur": "拖动模糊一片区域，强度可调",
    "blur_brush": "按住鼠标沿路径涂抹，笔刷大小和模糊强度可调",
    "frosted": "框选区域，添加磨砂颗粒和柔和模糊",
    "gel": "框选区域，添加圆润高光和折射效果",
    "redact": "用纯色块盖住敏感内容，颜色可改",
    "spotlight": "拖动框出高亮区，其余部分压暗",
}

#: 属性名 → 悬停说明（比值标签多一句「这个滑杆到底改什么」）
PROP_HINTS: dict[str, str] = {
    "color": "标注颜色，点最右侧彩虹环可自定义",
    "width": "线条粗细（px）",
    "opacity": "整体不透明度：越低越透出底图",
    "fill": "给形状加半透明填充",
    "fill_opacity": "填充色的浓度",
    "corner_radius": "矩形/聚光灯的圆角半径",
    "arrow_style": "箭头画法：实心 / 空心 / 双向",
    "font_size": "字号（px）",
    "bold": "加粗文字",
    "italic": "斜体文字",
    "text_outline": "给文字加描边，浅色底图上更清楚",
    "text_background": "给文字加底色块",
    "text_bg_color": "文字底色块的颜色",
    "font_family": "文字字体（「默认」会按有无中日韩字形自动挑）",
    "number_style": "序号外框：圆 / 方 / 纯数字",
    "block": "马赛克方块大小（px）",
    "brush_size": "手绘模糊笔刷直径（px）",
    "blur_radius": "模糊半径（px）",
    "enabled": "是否套用美化外框",
    "background": "外框背景：渐变 / 纯色 / 毛玻璃 / 透明",
    "gradient": "一键套用预设渐变",
    "padding": "图片四周留白（px）",
    "radius": "外框圆角（px）",
    "shadow": "外框阴影扩散（px）",
    "border_width": "外框描边宽度（px）",
    "border_color": "外框描边颜色",
}

#: 工具名 → 所属组
_TOOL_TO_GROUP: dict[str, str] = {
    tool: group for group, _default, members in TOOL_GROUPS for tool, _i, _t in members
}

#: 属性名 → 中文标签
PROP_LABELS: dict[str, str] = {
    "color": "颜色", "width": "粗细", "opacity": "不透明度", "fill": "填充",
    "arrow_style": "箭头", "font_size": "字号", "bold": "加粗", "italic": "斜体",
    "text_background": "文字底色", "number_style": "序号", "block": "马赛克块",
    "brush_size": "笔刷", "blur_radius": "模糊", "fill_opacity": "填充浓度", "corner_radius": "圆角",
    "text_outline": "描边", "font_family": "字体", "text_bg_color": "底色",
    # 美化外框属性：缺了这几条时属性条会直接显示英文键名（padding / radius …）
    "enabled": "启用", "background": "背景", "gradient": "渐变",
    "padding": "内边距", "radius": "圆角", "shadow": "阴影",
    "border_width": "边框", "border_color": "边框色",
}

#: 字体下拉的候选（系统里实际装了的才会显示）。空字符串 = 「默认」
#: （核心层会按有无 CJK 字形自动挑 UI 字体）。
_FONT_CANDIDATES = (
    "Noto Sans CJK SC", "Noto Serif CJK SC", "Source Han Sans SC",
    "WenQuanYi Micro Hei", "WenQuanYi Zen Hei", "Microsoft YaHei",
    "SimHei", "SimSun", "PingFang SC", "Helvetica", "Arial",
    "DejaVu Sans", "Liberation Sans", "Ubuntu", "monospace",
)

_WIDTH_PRESETS = (1, 2, 3, 5, 8, 12)

#: 美化属性条上的渐变预设（子集，完整 6 色在编辑器侧栏里）
FRAME_PRESETS: list[tuple[str, str, str]] = [
    ("海蓝", "#3A7BD5", "#00D2FF"),
    ("暮橙", "#FF8008", "#FFC837"),
    ("薄荷", "#11998E", "#38EF7D"),
    ("紫罗兰", "#8E2DE2", "#4A00E0"),
]

#: 美化属性条使用的属性键（与标注 Style 的键不相交，据此路由信号）
FRAME_PROP_KEYS = frozenset({
    "enabled", "background", "gradient", "padding", "radius", "shadow",
    "border_width", "border_color",
})


class ToolButton(QToolButton):
    """统一尺寸、带强调色悬停态的图标按钮（编辑器仍在用）。"""

    def __init__(self, icon_name: str, tooltip: str, *, size: int = 30, icon_size: int = 19,
                 checkable: bool = False, color: str = "#E8E8EF",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.icon_name = icon_name
        self._color = color
        self.setIcon(icons.icon(icon_name, color, icon_size))
        self.setIconSize(QSize(icon_size, icon_size))
        self.setFixedSize(size, size)
        self.setToolTip(tooltip)
        self.setCheckable(checkable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoRaise(True)

    def set_icon_color(self, color: str) -> None:
        if color == self._color:
            return
        self._color = color
        self.setIcon(icons.icon(self.icon_name, color, self.iconSize().width()))


class _ToolGroupButton(QToolButton):
    """一个工具组的按钮：显示当前成员图标，右下角小三角表示有同族工具。"""

    def __init__(self, theme: Theme, group: str, members: list[tuple[str, str, str]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.group = group
        self.members = members
        self.current = members[0][0]
        self.setFixedSize(34, 30)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoRaise(True)
        self.setIconSize(QSize(19, 19))
        self._sync()

    def set_current(self, tool: str) -> None:
        for name, _icon, _tip in self.members:
            if name == tool:
                if self.current != tool:
                    self.current = tool
                    self._sync()
                return

    def _sync(self) -> None:
        for name, icon_name, tip in self.members:
            if name == self.current:
                self.setIcon(icons.icon(icon_name, "#E8E8EF", 19))
                description = TOOL_DESCRIPTIONS.get(name, "")
                lines = [tip]
                if description:
                    lines.append(description)
                if len(self.members) > 1:
                    lines.append("再点一次切换同族工具（右键也可展开）")
                self.setToolTip("\n".join(lines))
                break

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().paintEvent(event)
        if len(self.members) < 2:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 右下角小三角：明确告诉用户「这里还有别的同类工具」，
        # 否则「再点一次展开」这个交互是发现不了的
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(232, 232, 239, 165 if self.isChecked() else 100))
        path = QPainterPath()
        path.moveTo(self.width() - 4.5, self.height() - 11.0)
        path.lineTo(self.width() - 4.5, self.height() - 4.5)
        path.lineTo(self.width() - 11.0, self.height() - 4.5)
        path.closeSubpath()
        painter.drawPath(path)


class _Swatch(QWidget):
    """色板上的一个圆点。

    **不用 QPushButton + border-radius**：在 18px 这种尺寸下，QSS 的圆角会因为
    按钮被布局拉伸而画成「上圆下方」的拱形（实测就是这样）。自绘椭圆完全可控，
    而且顺带能画出悬停时的白色描边。

    提示文案按视觉规范给「中文色名 + HEX」：只显示 HEX 时用户还得自己脑补
    ``#CA312E`` 到底是朱砂还是砖红。
    """

    picked = Signal(str)

    def __init__(self, color: str, parent: QWidget | None = None, *, name: str = "") -> None:
        super().__init__(parent)
        self.color = color
        self.hovered = False
        self.setFixedSize(18, 18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{name} {color}" if name else color)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -2, -2)
        painter.setBrush(QColor(self.color))
        painter.setPen(QColor(255, 255, 255, 220 if self.hovered else 90))
        painter.drawEllipse(rect)

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = True
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = False
        self.update()

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.picked.emit(self.color)


class _CustomColorButton(QWidget):
    """「自定义颜色」入口：画一圈彩虹环。

    同样不用 QPushButton —— QSS 的圆角在小尺寸下会因布局拉伸变成拱形。
    彩虹环是这类控件的通行语义，用户一眼就知道是"更多颜色"。
    """

    picked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hovered = False
        self.setFixedSize(20, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("自定义颜色…")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        from PySide6.QtGui import QConicalGradient

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        gradient = QConicalGradient(rect.center(), 90.0)
        for stop, color in ((0.00, "#FF453A"), (0.17, "#FF9F0A"), (0.33, "#FFD60A"),
                            (0.50, "#32D74B"), (0.67, "#0A84FF"), (0.83, "#BF5AF2"),
                            (1.00, "#FF453A")):
            gradient.setColorAt(stop, QColor(color))
        painter.setBrush(gradient)
        painter.setPen(QColor(255, 255, 255, 210 if self.hovered else 90))
        painter.drawEllipse(rect)
        # 中间挖空，让"环"的形状更明确
        painter.setBrush(QColor(20, 21, 26))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(rect.adjusted(5, 5, -5, -5))

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = True
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = False
        self.update()

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.picked.emit()


class _ColorChip(QWidget):
    """显示当前颜色的圆形芯片（文字底色这类单色属性的入口）。"""

    picked = Signal()

    def __init__(self, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.color = color
        self.hovered = False
        self.setFixedSize(18, 18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击更换颜色")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_color(self, color: str) -> None:
        if color != self.color:
            self.color = color
            self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -2, -2)
        painter.setBrush(QColor(self.color))
        painter.setPen(QColor(255, 255, 255, 220 if self.hovered else 110))
        painter.drawEllipse(rect)

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = True
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = False
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.picked.emit()


class _WidthDot(QWidget):
    """粗细预设：画一个直径 = 线宽 × 2 的圆点，直观表达"这根线有多粗"。"""

    picked = Signal(int)

    def __init__(self, value: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.value = value
        self.hovered = False
        self.setFixedSize(20, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"粗细 {value} px")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self.hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 30))
            painter.drawEllipse(self.rect().adjusted(0, 0, -1, -1))
        diameter = min(15, 3 + self.value)
        offset = (20 - diameter) / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#E8E8EF" if self.hovered else "#C9C9D4"))
        painter.drawEllipse(QRectF(offset, offset, diameter, diameter))

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = True
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.hovered = False
        self.update()

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self.picked.emit(self.value)


class _PropertyBar(QWidget):
    """二级属性条：只显示当前工具真正用得上的属性。"""

    changed = Signal(str, object)

    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.setObjectName("PropertyBar")
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(10, 4, 10, 5)
        self._layout.setSpacing(10)
        #: 收窄前的原始间距/边距（窗口变宽时还原回舒适值）
        self._base_spacing = 10
        self._base_margins = (10, 4, 10, 5)
        self._style = None
        self._tool = ""
        self._widgets: dict[str, QWidget] = {}
        #: 控件值 → Style 值的倍率（目前只有不透明度需要换算）
        self._slider_scales: dict[str, float] = {}
        #: 美化模式：属性条改绑 :class:`FrameConfig`（背景/圆角/阴影/边框）
        self._frame = None
        self.setVisible(False)

    # ------------------------------------------------------------------ #
    def update_for(self, tool: str, style) -> None:  # noqa: ANN001
        """按工具重建属性控件；同一工具只刷新取值，不重建（避免闪烁）。"""
        self._tool = tool
        self._style = style
        if self._frame is not None:
            # 美化模式独占属性条，标注工具的属性不重建（退出美化时再恢复）
            return
        keys = TOOL_PROPS.get(tool, [])
        if list(self._widgets) == keys and self._widgets:
            self._refresh_values()
            self.setVisible(bool(keys) and bool(tool))
            return
        self._clear()
        for key in keys:
            widget = self._build(key)
            if widget is None:
                continue
            self._layout.addWidget(widget)
            self._widgets[key] = widget
        self._layout.addStretch(1)
        self.setVisible(bool(keys) and bool(tool))
        self._refresh_values()

    # ------------------------------------------------------------------ #
    # 美化属性条
    # ------------------------------------------------------------------ #
    def update_frame_controls(self, frame) -> None:  # noqa: ANN001
        """属性条切换到美化模式（绑定 FrameConfig）；``frame=None`` 退出。"""
        if frame is None:
            if self._frame is None:
                return
            self._frame = None
            self._widgets = {}
            self._clear()
            self.setVisible(False)
            return
        rebuild = self._frame is None or not self._widgets
        self._frame = frame
        if rebuild:
            self._tool = ""
            self._clear()
            for key in ("enabled", "background", "gradient", "padding", "radius",
                        "shadow", "border_width", "border_color"):
                widget = self._build_frame_widget(key)
                if widget is None:
                    continue
                self._set_hint(widget, key)
                self._layout.addWidget(widget)
                self._widgets[key] = widget
            self._layout.addStretch(1)
        self._refresh_frame_values()
        self.setVisible(True)

    def _build_frame_widget(self, key: str) -> QWidget | None:  # noqa: ANN201
        if key == "enabled":
            return self._build_toggle("enabled", "启用")
        if key == "background":
            return self._build_segment("background", [("gradient", "渐变"),
                                                      ("solid", "纯色"),
                                                      ("blur", "毛玻璃"),
                                                      ("transparent", "透明")])
        if key == "gradient":
            return self._build_gradient_presets()
        if key == "padding":
            return self._build_slider("padding", 0, 200, "px")
        if key == "radius":
            return self._build_slider("radius", 0, 60, "px")
        if key == "shadow":
            return self._build_slider("shadow", 0, 80, "px")
        if key == "border_width":
            return self._build_slider("border_width", 0, 20, "px")
        if key == "border_color":
            return self._build_color_chip("border_color")
        return None

    def _build_gradient_presets(self) -> QWidget:
        holder = QWidget(self)
        holder.setFixedHeight(22)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._label("预设"))
        for name, start, end in FRAME_PRESETS:
            chip = QPushButton(name, holder)
            chip.setFixedHeight(20)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            chip.setToolTip(f"{name}渐变背景")
            chip.setStyleSheet(f"""
                QPushButton {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1,
                                stop:0 {start}, stop:1 {end});
                               border: none; border-radius: 5px; color: #FFFFFF;
                               font-size: 10px; padding: 1px 6px; }}
                QPushButton:hover {{ border: 1px solid #FFFFFF; }}
            """)
            chip.clicked.connect(lambda _=False, a=start, b=end:
                                 self.changed.emit("gradient", (a, b)))
            row.addWidget(chip)
        return holder

    def _refresh_frame_values(self) -> None:
        """把 FrameConfig 的取值反映到美化控件上（阻塞信号避免回环）。"""
        frame = self._frame
        if frame is None:
            return
        sliders = {"padding": int(frame.padding), "radius": int(frame.radius),
                   "shadow": int(frame.shadow), "border_width": int(frame.border_width)}
        for key, value in sliders.items():
            slider = getattr(self, f"_slider_{key}", None)
            if slider is None:
                continue
            slider.blockSignals(True)
            slider.setValue(int(value))
            slider.blockSignals(False)
            label = getattr(self, f"_slidervalue_{key}", None)
            if label is not None:
                label.setText(f"{int(value)}px")
        toggle = getattr(self, "_toggle_enabled", None)
        if toggle is not None:
            toggle.blockSignals(True)
            toggle.setChecked(bool(frame.enabled))
            toggle.blockSignals(False)
        buttons = getattr(self, "_segment_background", None)
        if buttons:
            labels = {"gradient": "渐变", "solid": "纯色", "blur": "毛玻璃",
                      "transparent": "透明"}
            wanted = labels.get(str(frame.background), str(frame.background))
            for button in buttons:
                button.blockSignals(True)
                button.setChecked(button.text() == wanted)
                button.blockSignals(False)
        chip = getattr(self, "_chip_border_color", None)
        if chip is not None:
            chip.set_color(str(frame.border_color))

    def _clear(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._widgets = {}

    def fit_to_width(self, available: int) -> bool:
        """把属性条压进 ``available`` 宽：先收间距，再收边距，最后收滑杆。

        美化属性条（背景 + 预设 + 5 个滑杆 + 描边色）自然宽度会到 1314px，
        在 1280 宽的屏幕上整条工具条右端会跑出屏幕 —— 取消按钮直接点不到。
        这里只在**放不下时**收窄，屏幕够宽时保持原始间距。
        """
        spacing = self._base_spacing
        while self.natural_width() > available and spacing > 2:
            spacing -= 2
            self._layout.setSpacing(spacing)
        if self.natural_width() > available:
            left, top, right, bottom = self._base_margins
            self._layout.setContentsMargins(2, top, 2, bottom)
        return self.natural_width() <= available

    # ------------------------------------------------------------------ #
    def _content_size(self) -> QSize:
        """按布局项自身的 hint 直接算内容尺寸。

        **不能用 ``_layout.sizeHint()``**：刚从构建函数里加进来的子控件在
        Qt 完成一次布局 pass 之前仍被当作 hidden，``QWidgetItem::isEmpty()``
        为真，整个布局的 hint 会缩成只有边距的 20px。工具条据此判断「放得下」
        就会漏掉收窄，属性条（美化模式 1316px）于是把取消按钮顶到屏幕外。
        直接读每个 item 的 sizeHint 不受可见性影响。
        """
        margins = self._layout.contentsMargins()
        spacing = self._layout.spacing()
        widths: list[int] = []
        heights: list[int] = []
        for index in range(self._layout.count()):
            item = self._layout.itemAt(index)
            if item is None:
                continue
            widget = item.widget()
            hint = widget.sizeHint() if widget is not None else item.sizeHint()
            if hint.width() <= 0 and hint.height() <= 0:
                continue  # addStretch 的空白弹簧
            widths.append(max(0, hint.width()))
            heights.append(max(0, hint.height()))
        width = margins.left() + margins.right()
        height = margins.top() + margins.bottom()
        if widths:
            width += sum(widths) + spacing * (len(widths) - 1)
            height += max(heights)
        return QSize(width, height)

    def sizeHint(self) -> QSize:  # noqa: N802
        if self._layout.count() == 0:
            return super().sizeHint()
        return self._content_size()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def natural_width(self) -> int:
        """当前间距/边距下的自然宽度（构造完就能读到真值，不依赖布局 pass）。"""
        return int(self._content_size().width())

    def reset_width(self) -> None:
        """恢复原始间距/边距（窗口换到更宽的屏幕或属性条重建时调用）。"""
        self._layout.setSpacing(self._base_spacing)
        self._layout.setContentsMargins(*self._base_margins)

    # ------------------------------------------------------------------ #
    def _label(self, text: str) -> QLabel:
        label = QLabel(text, self)
        label.setStyleSheet("color:#8E8E9C; font-size:11px; background:transparent;")
        return label

    def _set_hint(self, widget: QWidget, key: str) -> None:
        """给属性控件挂上悬停说明（键有文案才挂，避免空提示）。"""
        hint = PROP_HINTS.get(key, "")
        if hint:
            widget.setToolTip(hint)

    def _build(self, key: str) -> QWidget | None:  # noqa: ANN201
        widget = self._build_property(key)
        if widget is not None:
            self._set_hint(widget, key)
        return widget

    def _build_property(self, key: str) -> QWidget | None:  # noqa: ANN201
        if key == "color":
            return self._build_color()
        if key == "width":
            return self._build_width()
        if key == "opacity":
            # Style.opacity 是 0-255 的 QColor alpha，但用户看得懂的是百分比。
            # 换算只在这一层做，桥接与核心仍然收到 0-255，语义不被污染。
            return self._build_slider("opacity", 5, 100, "%", scale=255 / 100.0)
        if key == "fill_opacity":
            return self._build_slider("fill_opacity", 5, 100, "%", scale=255 / 100.0)
        if key == "corner_radius":
            return self._build_slider("corner_radius", 0, 40, "px")
        if key == "font_size":
            return self._build_slider("font_size", 10, 72, "px")
        if key == "block":
            return self._build_slider("block", 3, 40, "px")
        if key == "brush_size":
            return self._build_slider("brush_size", 4, 160, "px")
        if key == "blur_radius":
            return self._build_slider("blur_radius", 2, 40, "px")
        if key == "fill":
            return self._build_toggle("fill", "填充")
        if key in ("bold", "italic", "text_background", "text_outline"):
            return self._build_toggle(key, PROP_LABELS.get(key, key))
        if key == "font_family":
            return self._build_font_family()
        if key == "text_bg_color":
            return self._build_color_chip("text_bg_color")
        if key == "arrow_style":
            return self._build_segment("arrow_style", [("solid", "实心"),
                                                      ("hollow", "空心"),
                                                      ("double", "双向")])
        if key == "number_style":
            return self._build_segment("number_style", [("circle", "圆"),
                                                        ("square", "方"),
                                                        ("plain", "纯")])
        # 声明了却建不出控件的属性键必须让人听见 —— 曾经 text_outline 就这样
        # 静默消失了几个版本（TOOL_PROPS 里有、_build 返回 None、update_for
        # 直接 continue），测试还只断言「至少一个控件」，谁都发现不了。
        log.warning("属性 %r 没有对应的控件构建器，已在属性条中跳过", key)
        return None

    def _build_color(self) -> QWidget:
        holder = QWidget(self)
        holder.setFixedHeight(22)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        # 用 spec 里那套「对纯白/纯黑都 ≥3:1」的 10 色板，而不是随手挑的颜色
        palette = list(getattr(self.theme, "palette", None) or DEFAULT_PALETTE)[:10]
        #: HEX → 中文色名（提示文案「朱砂 #CA312E」）
        names = {str(entry.get("base", "")).upper(): str(entry.get("name", ""))
                 for entry in getattr(self.theme, "annotation_palette", ())}
        self._swatches: list[_Swatch] = []
        for color in palette:
            swatch = _Swatch(color, holder, name=names.get(color.upper(), ""))
            swatch.picked.connect(lambda c: self.changed.emit("color", c))
            row.addWidget(swatch)
            self._swatches.append(swatch)
        custom = _CustomColorButton(holder)
        custom.picked.connect(self._pick_custom_color)
        row.addWidget(custom)
        return holder

    def _build_font_family(self) -> QWidget:
        holder = QWidget(self)
        holder.setFixedHeight(22)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._label(PROP_LABELS["font_family"]))
        combo = QComboBox(holder)
        combo.setFixedHeight(22)
        combo.setMinimumWidth(110)
        combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        combo.setCursor(Qt.CursorShape.PointingHandCursor)
        combo.setToolTip("选择文字字体")
        combo.setStyleSheet("""
            QComboBox { background: rgba(255,255,255,0.07);
                        border:1px solid rgba(255,255,255,0.14); border-radius:6px;
                        color:#C9C9D4; padding:0 6px; font-size:11px; }
            QComboBox QAbstractItemView { background:#23232B; color:#E8E8EF;
                                          selection-background-color: rgba(80,140,255,0.5); }
        """)
        available = set(QFontDatabase.families())
        # 「默认」永远排第一：交给核心层按内容自动挑（有 CJK 用 CJK 字体）
        families = [""] + [name for name in _FONT_CANDIDATES if name in available]
        for name in families:
            combo.addItem(name or "默认", name)
        combo.currentIndexChanged.connect(
            lambda index: self.changed.emit("font_family", combo.itemData(index) or ""))
        row.addWidget(combo)
        setattr(self, "_font_family_combo", combo)
        return holder

    def _build_color_chip(self, key: str) -> QWidget:
        """单色芯片（文字底色这类单一颜色的属性）：点击弹原生选色对话框。"""
        holder = QWidget(self)
        holder.setFixedHeight(22)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._label(PROP_LABELS.get(key, key)))
        chip = _ColorChip(getattr(self._style, key, "#101014") if self._style else "#101014",
                          holder)
        chip.picked.connect(lambda: self._pick_chip_color(key))
        row.addWidget(chip)
        setattr(self, f"_chip_{key}", chip)
        return holder

    def _pick_chip_color(self, key: str) -> None:
        current = QColor(getattr(self._style, key, "#101014") or "#101014")
        chosen = QColorDialog.getColor(current, self, "选择颜色")
        if chosen.isValid():
            self.changed.emit(key, chosen.name())

    def _pick_custom_color(self) -> None:
        current = QColor(getattr(self._style, "color", "#FF3B30"))
        chosen = QColorDialog.getColor(current, self, "选择标注颜色")
        if chosen.isValid():
            self.changed.emit("color", chosen.name())

    def _build_width(self) -> QWidget:
        holder = QWidget(self)
        holder.setFixedHeight(22)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self._width_buttons: list[_WidthDot] = []
        for value in _WIDTH_PRESETS:
            dot = _WidthDot(value, holder)
            dot.picked.connect(lambda v: self.changed.emit("width", v))
            row.addWidget(dot)
            self._width_buttons.append(dot)
        return holder

    def _build_slider(self, key: str, low: int, high: int, suffix: str,
                      *, scale: float = 1.0) -> QWidget:
        """``scale`` 是「控件值 → Style 值」的倍率（不透明度 0-100 → 0-255）。"""
        holder = QWidget(self)
        holder.setFixedHeight(22)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(self._label(PROP_LABELS.get(key, key)))
        slider = QSlider(Qt.Orientation.Horizontal, holder)
        slider.setRange(low, high)
        slider.setFixedWidth(92)
        slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        slider.setStyleSheet(f"""
            QSlider::groove:horizontal {{ height:3px; background:rgba(255,255,255,0.14);
                                          border-radius:2px; }}
            QSlider::sub-page:horizontal {{ background:{self.theme.accent}; border-radius:2px; }}
            QSlider::handle:horizontal {{ width:12px; margin:-5px 0; border-radius:6px;
                                          background:#FFFFFF; }}
        """)
        value_label = QLabel("", holder)
        value_label.setFixedWidth(34)
        value_label.setStyleSheet("color:#C9C9D4; font-size:11px; background:transparent;")

        def on_change(raw: int) -> None:
            value_label.setText(f"{raw}{suffix}")
            self.changed.emit(key, int(round(raw * scale)) if scale != 1.0 else raw)

        slider.valueChanged.connect(on_change)
        row.addWidget(slider)
        row.addWidget(value_label)
        setattr(self, f"_slider_{key}", slider)
        setattr(self, f"_slidervalue_{key}", value_label)
        self._slider_scales[key] = scale
        return holder

    def _build_toggle(self, key: str, text: str) -> QWidget:
        holder = QWidget(self)
        holder.setFixedHeight(22)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        button = QPushButton(text, holder)
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedHeight(22)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setStyleSheet(f"""
            QPushButton {{ background: transparent; border:1px solid rgba(255,255,255,0.16);
                           border-radius:6px; color:#C9C9D4; padding:0 9px; font-size:11px; }}
            QPushButton:hover {{ border-color: rgba(255,255,255,0.32); color:#FFFFFF; }}
            QPushButton:checked {{ background:{self.theme.accent};
                                   border-color:{self.theme.accent}; color:#FFFFFF;
                                   font-weight:600; }}
        """)
        button.toggled.connect(lambda value, k=key: self.changed.emit(k, bool(value)))
        row.addWidget(button)
        setattr(self, f"_toggle_{key}", button)
        return holder

    def _build_segment(self, key: str, options: list[tuple[str, str]]) -> QWidget:
        holder = QWidget(self)
        holder.setFixedHeight(22)
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        buttons: list[QPushButton] = []
        for index, (value, text) in enumerate(options):
            button = QPushButton(text, holder)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(22)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            left = 6 if index == 0 else 0
            right = 6 if index == len(options) - 1 else 0
            button.setStyleSheet(f"""
                QPushButton {{ background: transparent;
                               border:1px solid rgba(255,255,255,0.16);
                               border-left-width: {1 if index == 0 else 0}px;
                               border-top-left-radius:{left}px;
                               border-bottom-left-radius:{left}px;
                               border-top-right-radius:{right}px;
                               border-bottom-right-radius:{right}px;
                               color:#C9C9D4; padding:0 9px; font-size:11px; }}
                QPushButton:hover {{ color:#FFFFFF; }}
                QPushButton:checked {{ background:{self.theme.accent}; color:#FFFFFF;
                                       border-color:{self.theme.accent}; font-weight:600; }}
            """)
            button.clicked.connect(lambda _=False, v=value: self.changed.emit(key, v))
            row.addWidget(button)
            buttons.append(button)
        setattr(self, f"_segment_{key}", buttons)
        return holder

    # ------------------------------------------------------------------ #
    def _refresh_values(self) -> None:
        """把当前 style 的取值反映到控件上（信号阻塞，避免回环触发 style_changed）。"""
        style = self._style
        if style is None:
            return
        for key in list(self._widgets):
            value = getattr(style, key, None)
            if value is None:
                continue
            slider = getattr(self, f"_slider_{key}", None)
            if slider is not None:
                divisor = self._slider_scales.get(key, 1.0)
                shown = int(round(float(value) / divisor)) if divisor != 1.0 else int(value)
                slider.blockSignals(True)
                slider.setValue(shown)
                slider.blockSignals(False)
                value = shown
                label = getattr(self, f"_slidervalue_{key}", None)
                if label is not None:
                    suffix = {"opacity": "%", "font_size": "px",
                              "block": "px", "brush_size": "px", "blur_radius": "px"}.get(key, "")
                    label.setText(f"{int(value)}{suffix}")
                continue
            toggle = getattr(self, f"_toggle_{key}", None)
            if toggle is not None:
                toggle.blockSignals(True)
                toggle.setChecked(bool(value))
                toggle.blockSignals(False)
                continue
            combo = getattr(self, "_font_family_combo", None) if key == "font_family" else None
            if combo is not None:
                text = str(value)
                index = combo.findData(text)
                if index < 0 and text:
                    # 设置里带了非候选字体：动态补一项，别让显示与实际值脱节
                    combo.blockSignals(True)
                    combo.addItem(text, text)
                    index = combo.count() - 1
                    combo.blockSignals(False)
                combo.blockSignals(True)
                combo.setCurrentIndex(index if index >= 0 else 0)
                combo.blockSignals(False)
                continue
            chip = getattr(self, f"_chip_{key}", None)
            if chip is not None:
                chip.set_color(str(value))
                continue
            buttons = getattr(self, f"_segment_{key}", None)
            if buttons:
                labels = {"solid": "实心", "hollow": "空心", "double": "双向",
                          "circle": "圆", "square": "方", "plain": "纯"}
                wanted = labels.get(str(value), str(value))
                for button in buttons:
                    button.setChecked(button.text() == wanted)


class CaptureToolbar(QWidget):
    """浮动词条：主行（工具 + 动作） + 二级属性条。"""

    mode_requested = Signal(str)
    tool_changed = Signal(str)
    action_requested = Signal(str)
    style_changed = Signal(str, object)
    frame_changed = Signal(str, object)     # 美化属性（键, 值）
    decorate_toggled = Signal(bool)         # 美化模式开关
    undo_requested = Signal()
    redo_requested = Signal()
    delete_requested = Signal()

    def __init__(self, theme: Theme, *, capabilities=None, settings=None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from .. import icons as _icons

        _icons.apply_window_icon(self)
        self.theme = theme
        self.capabilities = capabilities
        #: 传入 settings 时，录屏按钮旁的小箭头提供「格式 / 画质档位 / GIF 帧率」
        #: 快速设置（改完即 notify 持久化）；None 则不显示该能力。
        self.settings = settings
        self.setObjectName("CaptureToolbar")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.BypassWindowManagerHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._groups: dict[str, _ToolGroupButton] = {}
        self._tool_buttons: dict[str, ToolButton] = {}
        self._style = None
        self._tool = ""
        self._decorate = False
        self._frame = None
        #: 最近一次贴靠的屏幕矩形（工具条宽度随属性条变化时用来重新收边）
        self._screen_rect: QRect | None = None
        self._build()
        self.set_state(has_selection=False, tool="")
        self._apply_style()
        #: 截图期间键盘焦点在遮罩窗口上，Qt 不会给未激活窗口派发 ToolTip 事件，
        #: 原生的 setToolTip 在工具条上一条都显示不出来 —— 自己画气泡。
        self.tip_controller = ToolTipController(self, theme,
                                                tip_provider=self._disabled_reason)

    # ------------------------------------------------------------------ #
    def _apply_style(self) -> None:
        t = self.theme
        radius = int(getattr(t, "toolbar_radius", 12))
        solid = getattr(t, "accent_solid", t.accent)
        self.setStyleSheet(f"""
        QWidget#CaptureToolbar {{
            background: {with_alpha(t.tooltip_bg, 0.94)};
            border: 1px solid {with_alpha('#FFFFFF', 0.10)};
            border-radius: {radius}px;
        }}
        QWidget#CaptureToolbar QToolButton {{
            background: transparent; border: none; border-radius: 8px; padding: 2px;
        }}
        QWidget#CaptureToolbar QToolButton:hover {{
            background: {with_alpha('#FFFFFF', 0.14)};
        }}
        QWidget#CaptureToolbar QToolButton:checked {{ background: {solid}; }}
        QWidget#CaptureToolbar QToolButton:pressed {{
            background: {with_alpha('#FFFFFF', 0.22)};
        }}
        QWidget#CaptureToolbar QLabel {{ color: #C9C9D4; background: transparent; }}
        QWidget#PropertyBar {{
            background: {with_alpha('#FFFFFF', 0.045)};
            border-top: 1px solid {with_alpha('#FFFFFF', 0.08)};
            border-bottom-left-radius: {radius}px;
            border-bottom-right-radius: {radius}px;
        }}
        """)

    # ------------------------------------------------------------------ #
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # 尺寸始终跟内容一致：属性条的出现/消失会改变工具条宽高，交给布局
        # 自己收放，比在各处手动 adjustSize 可靠（后者常吃到过期的 hint 缓存，
        # 结果就是属性条已经换行、窗口还留着上一个尺寸）。
        outer.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        tools_layout = QHBoxLayout()
        tools_layout.setContentsMargins(7, 5, 7, 5)
        tools_layout.setSpacing(2)

        # ---- 截图模式 ----
        self.mode_buttons: dict[str, ToolButton] = {}
        for name, icon_name, tip in (
            ("region", "region", "区域截图：拖动框选，Ctrl+A 全选"),
            ("window", "window", "窗口截图：点击窗口（双击直接确认）"),
            ("full", "fullscreen", "全屏截图：选中整块虚拟桌面"),
            ("monitor", "monitor", "当前显示器：只截光标所在的屏幕"),
            ("repeat", "repeat", "重复上次区域：沿用上一次的框选范围"),
            ("delay", "delay", "延时截图：倒计时结束后再抓屏"),
        ):
            button = ToolButton(icon_name, tip, size=32)
            button.clicked.connect(lambda _=False, n=name: self.mode_requested.emit(n))
            tools_layout.addWidget(button)
            self.mode_buttons[name] = button
        tools_layout.addWidget(self._separator())

        # ---- 标注工具组 ----
        for group, _default, members in TOOL_GROUPS:
            button = _ToolGroupButton(self.theme, group, members, self)
            button.clicked.connect(lambda _=False, g=group: self._on_group_clicked(g))
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda _pos, g=group: self._expand_group(g))
            tools_layout.addWidget(button)
            self._groups[group] = button

        # ---- 美化外框（就地编辑，不进独立窗口）----
        self.decorate_button = ToolButton("magic", "美化外框 (F)：背景 / 圆角 / 阴影 / 边框",
                                          size=32, checkable=True)
        self.decorate_button.clicked.connect(
            lambda checked: self.decorate_toggled.emit(checked))
        tools_layout.addWidget(self.decorate_button)

        tools_layout.addWidget(self._separator())

        # ---- 撤销 / 重做 / 删除 ----
        self.undo_button = ToolButton("undo", "撤销 (Ctrl+Z)", size=32)
        self.undo_button.clicked.connect(self.undo_requested.emit)
        tools_layout.addWidget(self.undo_button)
        self.redo_button = ToolButton("redo", "重做 (Ctrl+Shift+Z)", size=32)
        self.redo_button.clicked.connect(self.redo_requested.emit)
        tools_layout.addWidget(self.redo_button)
        self.delete_button = ToolButton("trash", "删除选中标注 (Delete)", size=32)
        self.delete_button.clicked.connect(self.delete_requested.emit)
        tools_layout.addWidget(self.delete_button)
        tools_layout.addWidget(self._separator())

        # ---- 输出动作 ----
        self.copy_button = ToolButton("copy", "复制到剪贴板 (Enter)", size=32)
        self.copy_button.clicked.connect(lambda: self.action_requested.emit("copy"))
        tools_layout.addWidget(self.copy_button)
        self.save_button = ToolButton("save", "保存文件 (Ctrl+S)", size=32)
        self.save_button.clicked.connect(lambda: self.action_requested.emit("save"))
        tools_layout.addWidget(self.save_button)
        self.pin_button = ToolButton("pin", "贴图钉在屏幕上 (Ctrl+T)", size=32)
        self.pin_button.clicked.connect(lambda: self.action_requested.emit("pin"))
        tools_layout.addWidget(self.pin_button)
        self.editor_button = ToolButton("beautify", "在完整编辑器中打开 (Ctrl+E)", size=32)
        self.editor_button.clicked.connect(lambda: self.action_requested.emit("editor"))
        tools_layout.addWidget(self.editor_button)
        tools_layout.addWidget(self._separator())

        # ---- 进阶能力（可能不可用，置灰并说明原因）----
        caps = self.capabilities
        self.ocr_button = ToolButton("scan-text", "OCR 取字 (O)：识别选区里的文字", size=32)
        self.ocr_button.clicked.connect(lambda: self.action_requested.emit("ocr"))
        self.ocr_button.setEnabled(bool(caps is None or getattr(caps, "ocr", False)))
        if not self.ocr_button.isEnabled():
            self.ocr_button.setToolTip("OCR 不可用：请安装 tesseract-ocr 或 rapidocr-onnxruntime")
        tools_layout.addWidget(self.ocr_button)

        self.scroll_button = ToolButton(
            "scrollshot", "滚动长截图 (Ctrl+L)：框选内容区后自己滚动，自动拼接", size=32)
        self.scroll_button.clicked.connect(lambda: self.action_requested.emit("scroll"))
        self.scroll_button.setEnabled(bool(caps is None or getattr(caps, "scroll_capture", False)))
        if not self.scroll_button.isEnabled():
            self.scroll_button.setToolTip("长截图需要 X11 会话（Wayland 下受限）")
        tools_layout.addWidget(self.scroll_button)

        self.record_button = ToolButton(
            "record-ring", "录制所选区域 (Ctrl+R) · 右键：快速设置", size=32)
        self.record_button.clicked.connect(lambda: self.action_requested.emit("record"))
        self.record_button.setEnabled(bool(caps is None or getattr(caps, "recording", False)))
        if not self.record_button.isEnabled():
            self.record_button.setToolTip("录屏不可用：请安装 ffmpeg")
        tools_layout.addWidget(self.record_button)
        #: 录屏快速设置入口：小箭头按钮 / 录屏按钮右键 —— 格式、画质档位、GIF 帧率
        #: 不用进设置页就能换（用户反馈：设置改了找不到地方在工具条上灵活调整）。
        self.record_more_button = ToolButton(
            "chevron-down", "录屏快速设置（输出格式 / 画质档位 / GIF 帧率）", size=32)
        self.record_more_button.clicked.connect(self._show_record_menu)
        self.record_more_button.setEnabled(self.record_button.isEnabled())
        if not self.record_more_button.isEnabled():
            self.record_more_button.setToolTip("录屏不可用：请安装 ffmpeg")
        tools_layout.addWidget(self.record_more_button)
        self.record_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.record_button.customContextMenuRequested.connect(
            lambda _pos: self._show_record_menu())
        tools_layout.addWidget(self._separator())

        self.cancel_button = ToolButton("close", "取消 (Esc)", size=32, color="#FF6B60")
        self.cancel_button.clicked.connect(lambda: self.action_requested.emit("cancel"))
        tools_layout.addWidget(self.cancel_button)

        outer.addLayout(tools_layout)

        # ---- 二级属性条 ----
        self.property_bar = _PropertyBar(self.theme, self)
        self.property_bar.changed.connect(self._on_property_changed)
        outer.addWidget(self.property_bar)

        # ---- 尺寸 / 提示行 ----
        self.info_row = QWidget(self)
        info_layout = QHBoxLayout(self.info_row)
        info_layout.setContentsMargins(10, 0, 10, 6)
        info_layout.setSpacing(8)
        self.size_label = QLabel("0 × 0")
        self.size_label.setStyleSheet("color:#E8E8EF; font-weight:600;")
        self.pos_label = QLabel("")
        self.pos_label.setStyleSheet("color:#8E8E9C;")
        self.hint_label = QLabel("")
        self.hint_label.setStyleSheet("color:#8E8E9C;")
        info_layout.addWidget(self.size_label)
        info_layout.addWidget(self.pos_label)
        info_layout.addStretch(1)
        info_layout.addWidget(self.hint_label)
        outer.addWidget(self.info_row)

    def _separator(self) -> QFrame:
        line = QFrame(self)
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFixedWidth(1)
        line.setFixedHeight(22)
        line.setStyleSheet("background:rgba(255,255,255,0.13); border:none;")
        return line

    def _disabled_reason(self, widget: QWidget) -> str:
        """禁用按钮的悬停补充说明：告诉用户「怎么才能用」。

        没有选区时整排标注/输出按钮都是灰的；只显示各自的功能说明会让用户
        以为按钮坏了。这里按状态给一句可执行的下一步。

        能力缺失（无 OCR / 无 ffmpeg / 非 X11）的按钮自带安装指引，不能再
        盖一句「先框选区域」—— 那会让用户框完发现按钮还是灰的。
        """
        if widget.isEnabled():
            return ""
        if widget in self._capability_blocked():
            return ""
        return "先拖动框选区域，按钮才会启用"

    def _capability_blocked(self) -> tuple[QWidget, ...]:
        """因能力缺失而禁用的按钮（与「还没框选」区分开）。"""
        caps = self.capabilities
        blocked: list[QWidget] = []
        for name, attribute in (("ocr", "ocr"), ("scroll", "scroll_capture"),
                                ("record", "recording")):
            supported = True if caps is None else bool(getattr(caps, attribute, True))
            if not supported:
                blocked.append(getattr(self, f"{name}_button"))
        return tuple(blocked)

    def _new_popup_menu(self) -> QMenu:
        """深色半透明弹出菜单（工具组展开与录屏快速设置共用同一外观）。"""
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        menu.setStyleSheet(f"""
            QMenu {{ background:{with_alpha(self.theme.tooltip_bg, 0.97)};
                     border:1px solid rgba(255,255,255,0.12); border-radius:10px; padding:5px; }}
            QMenu::item {{ padding:6px 16px 6px 8px; border-radius:6px; color:#E8E8EF; }}
            QMenu::item:selected {{ background:{with_alpha(self.theme.accent, 0.30)}; }}
        """)
        return menu

    # ------------------------------------------------------------------ #
    # 录屏快速设置
    # ------------------------------------------------------------------ #
    RECORD_FORMATS: tuple[tuple[str, str], ...] = (
        ("gif", "GIF 动图"), ("mp4", "MP4 视频"), ("mkv", "MKV 视频"), ("webm", "WebM 视频"))
    RECORD_QUALITIES: tuple[tuple[str, str], ...] = tuple(
        (key, QUALITY_PRESET_LABELS.get(key, key))
        for key in ("text", "balanced", "compact", "custom"))
    GIF_FPS_CHOICES: tuple[int, ...] = (10, 15, 20, 24, 30)

    def _build_record_menu(self) -> QMenu | None:
        """录屏快速设置菜单；返回 ``None`` 表示无配置可改（未接 settings）。"""
        record = getattr(self.settings, "record", None) if self.settings is not None else None
        if record is None:
            return None
        menu = self._new_popup_menu()

        # 免框选路径：托盘精简后，全屏录制也要能只靠工具条触达
        fullscreen = QAction(icons.icon("fullscreen", self.theme.text, 16),
                             "立即全屏录制（免框选）", menu)
        fullscreen.triggered.connect(
            lambda: self.action_requested.emit("record-fullscreen"))
        menu.addAction(fullscreen)
        menu.addSeparator()

        def _submenu(title: str, entries, current: str, apply) -> None:
            # 必须显式构造（QMenu(title, menu) 再 addMenu）：PySide 里
            # addMenu(str) 返回的子菜单没有 C++ 父所有权，本函数一返回、
            # Python 引用一消失，C++ 子菜单就被连带删除，悬停时直接失效。
            sub = QMenu(title, menu)
            menu.addMenu(sub)
            sub.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            group = QActionGroup(sub)
            group.setExclusive(True)
            for key, label in entries:
                action = QAction(label, sub, checkable=True)
                action.setChecked(str(key) == current)
                action.triggered.connect(
                    lambda _=False, k=key, a=apply: a(k))  # noqa: B023 - 闭包变量即本次绑定
                group.addAction(action)
                sub.addAction(action)

        def _set_format(value: str) -> None:
            record.format = value
            self.settings.notify("record")

        def _set_quality(value: str) -> None:
            record.quality_preset = value
            self.settings.notify("record")

        def _set_gif_fps(value: str) -> None:
            record.gif_fps = int(value)
            self.settings.notify("record")

        _submenu("输出格式", self.RECORD_FORMATS, str(record.format), _set_format)
        _submenu("画质档位", self.RECORD_QUALITIES, str(record.quality_preset), _set_quality)

        fps_values = list(self.GIF_FPS_CHOICES)
        current_fps = int(record.gif_fps)
        if current_fps not in fps_values:
            fps_values.append(current_fps)
            fps_values.sort()
        _submenu("GIF 帧率", [(str(f), f"{f} fps") for f in fps_values],
                 str(current_fps), _set_gif_fps)

        menu.addSeparator()
        summary = menu.addAction(
            f"当前：{record.format.upper()} · GIF {record.gif_fps} fps · 采集 {record.fps} fps"
            f"{' · 含音频' if record.audio_source != 'none' else ''}")
        summary.setEnabled(False)
        return menu

    def _show_record_menu(self) -> None:
        self.tip_controller.hide()
        menu = self._build_record_menu()
        if menu is None:
            return
        menu.exec(self.record_more_button.mapToGlobal(
            QPoint(0, self.record_more_button.height() + 2)))

    # ------------------------------------------------------------------ #
    # 工具组交互
    # ------------------------------------------------------------------ #
    def _on_group_clicked(self, group: str) -> None:
        """未激活 → 用当前成员；已激活 → 展开同族选择。

        这条规则让「一个图标」同时承担「快速使用」和「挑选同族」两件事，
        既不必长按、也不必额外占一个下拉箭头的位置。
        """
        button = self._groups[group]
        if _TOOL_TO_GROUP.get(self._tool) == group:
            self._expand_group(group)
            return
        self.tool_changed.emit(button.current)

    def _expand_group(self, group: str) -> None:
        button = self._groups[group]
        if len(button.members) < 2:
            self.tool_changed.emit(button.current)
            return
        self.tip_controller.hide()
        menu = self._new_popup_menu()
        for name, icon_name, tip in button.members:
            if name == "spotlight":
                menu.addSeparator()
            action = QAction(icons.icon(icon_name, self.theme.text, 16), tip, menu)
            action.setCheckable(True)
            action.setChecked(name == button.current)
            action.triggered.connect(lambda _=False, n=name, g=group: self._choose_member(g, n))
            menu.addAction(action)
        menu.exec(button.mapToGlobal(QPoint(0, button.height() + 2)))

    def _choose_member(self, group: str, tool: str) -> None:
        self._groups[group].set_current(tool)
        self.tool_changed.emit(tool)

    # ------------------------------------------------------------------ #
    # 状态
    # ------------------------------------------------------------------ #
    def _on_property_changed(self, key: str, value) -> None:  # noqa: ANN001
        """属性条改动按键路由：美化属性 vs 标注样式。"""
        if key in FRAME_PROP_KEYS:
            self.frame_changed.emit(key, value)
        else:
            self.style_changed.emit(key, value)

    def set_state(self, *, has_selection: bool, tool: str = "",
                  region_size: tuple[int, int] | None = None,
                  region_pos: tuple[int, int] | None = None, hint: str = "") -> None:
        self._tool = tool or ""
        for group, button in self._groups.items():
            button.setEnabled(has_selection)
            button.setChecked(has_selection and not self._decorate
                              and _TOOL_TO_GROUP.get(self._tool) == group)
        self.decorate_button.setEnabled(has_selection)
        self.decorate_button.setChecked(self._decorate)
        for name in ("undo", "redo", "delete"):
            getattr(self, f"{name}_button").setEnabled(has_selection)
        caps = self.capabilities
        for name, attribute in (("ocr", "ocr"), ("scroll", "scroll_capture"),
                                ("record", "recording")):
            button = getattr(self, f"{name}_button")
            supported = True if caps is None else bool(getattr(caps, attribute, True))
            button.setEnabled(has_selection and supported)
        for name in ("pin", "copy", "save", "editor"):
            getattr(self, f"{name}_button").setEnabled(has_selection)

        if self._decorate:
            self.property_bar.update_frame_controls(self._frame)
        elif self._style is not None:
            self.property_bar.update_for(self._tool, self._style)
        else:
            self.property_bar.setVisible(False)
        self.info_row.setVisible(has_selection)
        if region_size:
            self.size_label.setText(f"{region_size[0]} × {region_size[1]}")
        if region_pos:
            self.pos_label.setText(f"({region_pos[0]}, {region_pos[1]})")
        self.hint_label.setText(hint)
        self.adjustSize()
        self._reclamp()

    def set_tool(self, tool: str) -> None:
        self._tool = tool or ""
        for group, button in self._groups.items():
            if tool:
                button.set_current(tool)
            button.setChecked(not self._decorate and bool(tool)
                              and _TOOL_TO_GROUP.get(tool) == group)
        if self._decorate:
            self.property_bar.update_frame_controls(self._frame)
        elif self._style is not None:
            self.property_bar.update_for(self._tool, self._style)
        self.adjustSize()
        self._reclamp()

    def set_decorate(self, active: bool, frame) -> None:  # noqa: ANN001
        """切换美化模式；``frame`` 是绑定的 :class:`FrameConfig`。"""
        self._decorate = bool(active)
        self._frame = frame
        self.decorate_button.setChecked(self._decorate)
        for group, button in self._groups.items():
            button.setChecked(False)   # 美化独占时取消工具高亮
        if self._decorate:
            self.property_bar.update_frame_controls(frame)
        else:
            self.property_bar.update_frame_controls(None)
            if self._style is not None:
                self.property_bar.update_for(self._tool, self._style)
        self.adjustSize()
        self._reclamp()

    def set_undo_redo(self, can_undo: bool, can_redo: bool) -> None:
        self.undo_button.setEnabled(can_undo)
        self.redo_button.setEnabled(can_redo)

    def update_style_display(self, style) -> None:  # noqa: ANN001
        self._style = style
        self.property_bar.update_for(self._tool, style)
        self.adjustSize()
        self._reclamp()

    # ------------------------------------------------------------------ #
    # 位置
    # ------------------------------------------------------------------ #
    def reposition(self, anchor, screen_rect, selection=None) -> None:  # type: ignore[no-untyped-def]
        """把工具条贴在锚点下方，并保证完整落在屏幕内。

        ``selection`` 是选区（与 ``screen_rect`` 同一坐标系）。中心的式子只在
        「居中的位置放得下」时成立；工具条比典型选区宽得多（889px 对 1280 屏），
        选区稍偏左时 ``anchor.x - width/2`` 就是负的 —— 旧实现直接夹到屏幕左边缘
        x=6，用户看到的是「明明框在中间，工具条却跑到屏幕左下角」。所以居中出界
        时**先改成与选区对齐**（左半屏对齐左边、右半屏对齐右边），只有连对齐都
        出屏才回退到贴屏幕边：工具条始终贴在选区正下方，而不是飘到屏幕角落。
        """
        self._screen_rect = QRect(screen_rect)
        self.adjustSize()
        width, height = self.width(), self.height()
        left = int(screen_rect.x()) + 6
        right = int(screen_rect.x() + screen_rect.width()) - width - 6
        top = int(screen_rect.y()) + 6
        bottom = int(screen_rect.y() + screen_rect.height()) - height - 6

        y = int(anchor.y() + 10)
        if y > bottom:
            # 下方放不下：翻到**选区上方**。这里不能用 anchor（选区底边）
            # 去减高度 —— 那会让工具条盖住选区下沿，正好是你框选的内容。
            if selection is not None:
                y = int(round(QRectF(selection).top())) - height - 10
            else:
                y = int(anchor.y() - height - 10)
        y = max(top, min(y, bottom))

        x = int(anchor.x() - width / 2)
        if selection is not None:
            sel = QRectF(selection)
            if x < left:
                x = int(round(sel.left()))
            elif x > right:
                x = int(round(sel.right())) - width
        x = max(left, min(x, right))
        self.move(x, y)
        # 首次定位时属性条可能早就建好了（美化模式在会话开始时恢复），
        # 那时还不知道屏幕尺寸；到这里补一次收边。
        self._reclamp()

    def reposition_at_bottom_center(self, screen_rect) -> None:  # type: ignore[no-untyped-def]
        self._screen_rect = QRect(screen_rect)
        self.adjustSize()
        x = screen_rect.x() + (screen_rect.width() - self.width()) // 2
        y = screen_rect.y() + screen_rect.height() - self.height() - 24
        self.move(max(screen_rect.x() + 6, x), y)
        self._reclamp()

    def _reclamp(self) -> None:
        """尺寸变化后重新贴回屏幕内。

        二级属性条只在选中工具后出现，会把工具条撑宽 300–600px。若不重新
        贴边，工具条右半边（保存/贴图/OCR/取消）会整排跑到屏幕外 —— 实测
        1280 宽屏上选中工具后就这样，用户以为那些按钮消失了。

        比屏幕还宽时先收窄属性条（:meth:`_PropertyBar.fit_to_width`）：
        美化属性条的自然宽度 1316px > 1280，不收窄就会顶掉最右侧的取消按钮。
        布局自身是 ``SetFixedSize``，所以调完间距/边距窗口会跟着变；这里只
        需要在宽度确定后把位置收回屏幕内。
        """
        screen = self._screen_rect
        if screen is None:
            return
        available = screen.width() - 12
        self.property_bar.reset_width()
        if self.property_bar.natural_width() > available:
            self.property_bar.fit_to_width(available)
        layout = self.layout()
        if layout is not None:
            layout.activate()
        width, height = self.width(), self.height()
        left = screen.x() + 6
        top = screen.y() + 6
        right = screen.x() + screen.width() - width - 6
        bottom = screen.y() + screen.height() - height - 6
        x = max(left, min(self.x(), right))
        y = max(top, min(self.y(), bottom))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    # ------------------------------------------------------------------ #
    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().showEvent(event)
        self.tip_controller.start()

    def hideEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        # 工具条隐藏后气泡必须一起走，否则会孤零零留在遮罩上
        self.tip_controller.stop()
        super().hideEvent(event)

    def keyPressEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        handler = getattr(self, "key_handler", None)
        if callable(handler) and handler(event):
            event.accept()
            return
        super().keyPressEvent(event)
