"""缺陷修复的「回退验证」工具：把每处修复临时改回旧代码，证明对应测试会失败.

用法（**不是** pytest 用例，文件名刻意不匹配 ``test_*.py``）::

    .venv/bin/python tests/_before_after_probe.py

它把整个仓库复制到临时目录后在那里操作，绝不改动工作区源文件，
因此可以与其它人并行编辑同一批文件。输出形如::

    OK  | 回退后失败 | 恢复后通过 | D1 矩形锚点漂移（拖动中锚点自己往上爬）

这是「每个修复都有一个先失败后通过的测试」这句话的可复现证据：
若某条只显示"回退后意外通过"，说明那条测试并没有真正盯住该缺陷。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = Path(tempfile.mkdtemp(prefix="snapforge-before-after-"))
PRISTINE = WORK / "_pristine"
PYTHON = sys.executable

OVERLAY = "snapforge/ui/overlay/capture_overlay.py"
ANNOTATE = "snapforge/core/annotate.py"

# (名称, 文件, 现状片段, 回退成旧代码的片段, pytest -k 表达式或 nodeid)
CASES: list[tuple[str, str, str, str, str]] = [
    (
        "D1 矩形锚点漂移（拖动中锚点自己往上爬）",
        OVERLAY,
        '''        anchor = getattr(self, "_draw_anchor", None)
        if anchor is None:
            anchor = shape.points[0] if shape.points else point
        rect = normalize_rect(anchor, point)
        if shift:
            side = max(rect.width(), rect.height())
            rect.setWidth(side)
            rect.setHeight(side)
            # 往左上拖时正方形要朝左上扩，而不是从 topLeft 往右下长
            if point.x() < anchor.x():
                rect.moveLeft(anchor.x() - side)
            if point.y() < anchor.y():
                rect.moveTop(anchor.y() - side)
''',
        '''        rect = normalize_rect(shape.points[0] if shape.points else point, point)
        if shift:
            side = max(rect.width(), rect.height())
            rect.setWidth(side)
            rect.setHeight(side)
''',
        "test_geometry_follows_press_and_cursor_in_every_direction and rect",
    ),
    (
        "D2 零拖拽提交退化自由笔迹 / 重复起点",
        OVERLAY,
        '''        if shape.kind in ("pen", "highlight"):
            # 自由笔迹至少要有两个点，并且真的走出了一段距离；
            # 否则「点一下」会往标注列表里塞一个看不见的零长度形状。
            if len(shape.points) < 2:
                return False
            xs = [p.x() for p in shape.points]
            ys = [p.y() for p in shape.points]
            return (max(xs) - min(xs) >= _MIN_SHAPE_EXTENT
                    or max(ys) - min(ys) >= _MIN_SHAPE_EXTENT)
''',
        '''        if shape.kind in ("pen", "highlight"):
            return len(shape.points) >= 2
''',
        "test_tiny_drag_is_not_committed",
    ),
    (
        "D3 自由笔迹起点重复（多出一个重叠手柄）",
        OVERLAY,
        '''        shape = Shape(kind=tool, style=style)
        if tool in ("pen", "highlight", "text", "number"):
            # 自由笔迹只放**一个**起点，之后持续追加；文字/序号是单击落点。
            # 曾经统一放两个相同的点，导致：画笔多出一个重叠手柄、
            # 「点一下」就成为一个零长度的「合法」形状（看不见却进列表）。
            shape.points = [QPointF(point)]
        else:
            # 两点语义（矩形/椭圆/直线/箭头/马赛克/模糊/遮挡/聚光灯）：
            # 先落在锚点上，等第一次移动（或第二次点击）才确定终点。
            shape.points = [QPointF(point), QPointF(point)]''',
        '''        shape = Shape(kind=tool, points=[QPointF(point), QPointF(point)], style=style)
        if tool == "text":
            shape.points = [QPointF(point)]''',
        "test_freehand_handles_are_the_path_points",
    ),
    (
        "D4 文字落点被矩形归一化带着跑",
        OVERLAY,
        '''        if shape.kind == "text":
            # 文字是「单击落点」：落点不能被矩形归一化带着跑 ——
            # 曾经从左下往右上拖会把文字原点平移到左上，落点自己跳了位置。
            return
''',
        "",
        "test_geometry_follows_press_and_cursor_in_every_direction and text",
    ),
    (
        "D5 仅点选标注也留下幽灵撤销步",
        OVERLAY,
        """        selected = self._shape_at(point)
        if selected is not None:
            self.selected_shape = selected
            self._shape_origin = selected.clone()
            handle = self._shape_handle_at(selected, point)
            self._drag""",
        """        selected = self._shape_at(point)
        if selected is not None:
            self.selected_shape = selected
            self._shape_origin = selected.clone()
            handle = self._shape_handle_at(selected, point)
            self._push_undo()
            self._drag""",
        "test_selecting_a_shape_does_not_push_an_undo_step",
    ),
    (
        "D6 Esc 不能清掉待定落点",
        OVERLAY,
        '''            if self.active_shape is not None or self._armed_anchor is not None:
                # 第一次 Esc：放弃「已落点待完成」的形状（工具保留，可以接着画）；
                # 再按一次才退出标注工具，第三次才取消整次截图。
                self._cancel_active_shape()
                return True
''',
        '''            if self.active_shape is not None:
                self.active_shape = None
                self.notify_repaint()
                return True
''',
        "test_escape_cancels_the_armed_anchor_without_cancelling_the_capture",
    ),
    (
        "D7 按下即抬起不是「待定落点」而是直接丢弃（缺 click-move-click）",
        OVERLAY,
        '''            if not self._shape_is_valid(shape):
                if shape.kind in _ANCHOR_TOOLS:
                    # 「按下即抬起」或拖拽幅度太小：**不**提交退化形状，也**不**退出工具。
                    # 落点保持待定，鼠标移动实时拉长，下一次左键才收尾
                    # —— 这正是用户要的「第一个左键是落点，然后拉长线条」。
                    self._arm_active_shape(shape)
                else:
                    # 自由笔迹「点一下没动」：没有内容可留，直接丢弃（不留幽灵撤销步）
                    self._cancel_active_shape()
                return
            self.active_shape = None
            self._commit_shape(shape)
            return''',
        '''            self.active_shape = None
            if self._shape_is_valid(shape):
                self._commit_shape(shape)
            else:
                self._drop_drag_undo()
            return''',
        "test_click_move_click_arms_then_extends_then_commits",
    ),
    (
        "D8 落点后换工具留下半成品",
        OVERLAY,
        '''        if self.active_shape is not None or self._armed_anchor is not None:
            # 换工具时必须清掉「已落点但没画完」的形状：
            # 否则下一次鼠标移动还会去拉长上一个工具的预览，留下半成品。
            self._cancel_active_shape()
''',
        "",
        "test_leaving_the_tool_leaves_no_half_armed_shape",
    ),
    (
        "D9 撤销不及时清掉待定落点",
        OVERLAY,
        '''        if self._armed_anchor is not None or self.active_shape is not None:
            # 还没入库的半成品（正在画 / 已落点待收尾）不进撤销栈，先丢掉它，
            # 否则画布上会留着一个「撤销不掉的落点」。
            self._cancel_active_shape()
        if not self._undo:
            return
''',
        '''        if not self._undo:
            return
''',
        "test_undo_while_armed_clears_the_armed_anchor",
    ),
    (
        "D10 脏矩形不含描边/箭头外扩",
        OVERLAY,
        '''            bounds = shape.bbox()
            if bounds.width() <= 0 and bounds.height() <= 0:
                # 只有一个点（落点预览）：按描边宽度撑开，否则 united() 会把它当空矩形丢掉
                pad = max(2.0, float(shape.style.width))
                bounds = bounds.adjusted(-pad, -pad, pad, pad)''',
        '''            bounds = shape.bounding_rect() if hasattr(shape, "bounding_rect") else None
            if bounds is None:
                try:
                    xs = [p.x() for p in shape.points]
                    ys = [p.y() for p in shape.points]
                    bounds = QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
                except (AttributeError, ValueError):
                    continue''',
        "test_dirty_rect_covers_stroke_and_arrowhead",
    ),
    (
        "D11 色块遮挡是半透明的（遮不住内容）",
        OVERLAY,
        '''        if tool == "redact":
            # 用户手册承诺「一块**不透明**色」，而 Style 默认 fill_opacity=45%
            # 会让底下的内容依然可读 —— 「色块遮挡」就白给了。
            style.fill_opacity = 100
''',
        "",
        "test_rendered_redact_covers_the_content_opaque",
    ),
    (
        "D12 荧光笔 100% 不透明度倒挂（255 哨兵）",
        OVERLAY,
        '''            shape.style.opacity = max(60, min(254, percent * 255 // 100))''',
        '''            shape.style.opacity = max(60, min(255, percent * 255 // 100))''',
        "test_highlight_opacity_setting_is_monotonic",
    ),    (
        "D13 序号计数在放弃形状时被浪费",
        OVERLAY,
        '''        self._last_shape_dirty = None
        self._renumber()
        self.notify_repaint()''',
        '''        self._last_shape_dirty = None
        self.notify_repaint()''',
        "test_number_counter_is_not_wasted_when_the_shape_is_abandoned",
    ),
    (
        "D14 取消文字输入框留下幽灵撤销步",
        OVERLAY,
        '''        # 取消也必须走同一个「放弃」出口，否则那次懒压栈会留成一步空撤销
        popup.cancelled.connect(self._cancel_text_prompt)''',
        '''        popup.cancelled.connect(lambda: self.notify_repaint())''',
        "test_cancelling_the_text_prompt_leaves_no_phantom_undo",
    ),
    (
        "D15 聚光灯没有任何入口",
        OVERLAY,
        '''                # 聚光灯在渲染器/命中测试里早就实现了，但工具栏与快捷键都没有入口，
                # 属于「功能在、用户摸不到」。这里补上键盘入口（工具栏由并行开发负责）。
                Qt.Key.Key_S: "spotlight",
''',
        "",
        "test_spotlight_has_a_keyboard_entry",
    ),
    (
        "D16 序号 plain 样式白字画在白底上（隐形）",
        ANNOTATE,
        '''        if shape.style.number_style == "plain":
            # 纯数字样式没有底色，白字画在浅色截图上等于隐形
            # （实测 200x200 白底整格 0 像素变化）—— 直接用标注色画。
            painter.setPen(QPen(color))
        else:
            painter.setPen(QPen(QColor("#FFFFFF")))''',
        '''        painter.setPen(QPen(QColor("#FFFFFF")))''',
        "test_number_styles_are_all_visible_on_a_light_background and plain",
    ),
    (
        "D17 零长度箭头画出反向「箭头块」",
        ANNOTATE,
        '''        size = shape.arrow_size()
        dx, dy = end.x() - start.x(), end.y() - start.y()
        if math.hypot(dx, dy) < 1e-6:
            # 零长度：angle 会退化成 0，箭头会朝左画出一个莫名其妙的「反向块」。
            # 落点预览（刚按下、还没拖动）正好落在这个分支上，所以必须早退。
            return
        angle = math.atan2(dy, dx)''',
        '''        size = shape.arrow_size()
        angle = math.atan2(end.y() - start.y(), end.x() - start.x())''',
        "test_zero_length_arrow_draws_nothing",
    ),
    (
        "D18 bbox 没算全荧光笔的真实笔触宽度",
        ANNOTATE,
        '''            half = self.style.width * 2.5 if self.kind == "highlight" else self.style.width / 2
            pad = max(2.0, half)''',
        '''            pad = max(2.0, self.style.width * 1.5)''',
        "test_bbox_covers_the_rendered_ink and highlight",
    ),
]


def _restore() -> None:
    shutil.rmtree(WORK / "snapforge")
    shutil.copytree(PRISTINE / "snapforge", WORK / "snapforge")


def _run(selector: str) -> bool:
    cmd = [PYTHON, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-x", "--no-header",
           "-k", selector, "tests/test_annotation_tools.py"]
    if "::" in selector:
        cmd = [PYTHON, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--no-header",
               selector]
    proc = subprocess.run(cmd, cwd=WORK, capture_output=True, text=True,
                          env={"QT_QPA_PLATFORM": "offscreen", "SNAPFORGE_LOG": "ERROR",
                               "PYTHONPATH": str(WORK), "PATH": "/usr/bin:/bin"})
    return proc.returncode == 0


def main() -> int:
    for name in ("snapforge", "tests"):
        shutil.copytree(ROOT / name, WORK / name,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(WORK / "snapforge", PRISTINE / "snapforge")
    failures: list[str] = []
    for name, rel, current, buggy, selector in CASES:
        _restore()
        path = WORK / rel
        text = path.read_text(encoding="utf-8")
        if current not in text:
            print(f"!! 片段不匹配，跳过：{name}")
            failures.append(name)
            continue
        path.write_text(text.replace(current, buggy, 1), encoding="utf-8")
        reverted_pass = _run(selector)
        _restore()
        restored_pass = _run(selector)
        status = "OK " if (not reverted_pass and restored_pass) else "BAD"
        if status == "BAD":
            failures.append(name)
        print(f"{status} | 回退后{'意外通过' if reverted_pass else '失败'} | "
              f"恢复后{'通过' if restored_pass else '失败'} | {name}")
    print()
    print(f"共 {len(CASES)} 个缺陷用例，问题 {len(failures)} 个")
    for name in failures:
        print("  - " + name)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
