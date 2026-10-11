"""GIF 编辑器：帧时间线 + 播放预览 + 帧操作 + 调色板导出.

布局借鉴 ScreenToGif 的编辑器 —— 它之所以好用，是把「动图 = 帧的序列」
这个心智模型直接画在了界面上：

* **上部预览区**：当前帧 + 播放控制（上一帧/播放/下一帧），播放严格按每帧
  **各自的延时**走（QTimer 每帧重设间隔），而不是固定 fps；
  恒为 **100% 像素视图**（1 图像像素 = 1 物理像素，HiDPI 校准）：看图器
  缩放与 HiDPI 都会骗眼睛，1:1 所见即文件真实画质；超出画布的部分拖拽平移；
  预览上可直接拖框**裁剪**（ScreenToGif 的 Crop：拖出矩形 → Enter 确认）；
* **底部时间线**：横向缩略图条，支持 **Ctrl/Shift 多选**（删一段）；
  缩略图降采样一次生成、按 64 个一批回填，长录屏（上千帧）不再卡死；
* **帧操作**：删除选中、删除重复帧（智能精简）、反转、前移/后移、
  均匀延时、整体变速、缩放、隔帧抽稀 —— 全部走 :mod:`snapforge.core.gifedit`
  的纯函数 + 撤销栈（快照帧列表，QImage 隐式共享，拷贝很便宜）；
* **导出**：质量档（本机有 gifski 时「极致」逐帧调色板；best/good/fast
  文案标明差异）+ 循环次数，后台线程执行避免卡 UI。

载入同样在后台线程（视频抽帧要几秒）。所有线程只碰 numpy/PIL 数据，
QImage 的构造放回主线程 —— QImage 不是线程安全对象。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (QColor, QCursor, QGuiApplication, QImage, QKeySequence,
                           QPainter, QPen, QPixmap, QShortcut)
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
                               QInputDialog, QLabel, QListWidget, QListWidgetItem,
                               QSpinBox, QToolButton, QVBoxLayout, QWidget)

from ..core import gifedit
from ..core.log import get_logger
from .theme import Theme
from .widgets.frameless import FramelessWindow

log = get_logger(__name__)

__all__ = ["GifEditorWindow"]

#: 时间线缩略图尺寸
_THUMB = QSize(96, 64)
#: 时间线缩略图超过这个数量时改用更小的卡片，并降采样（防上千帧卡死）
_THUMB_MANY = QSize(64, 44)
_MANY_THRESHOLD = 300
#: 缩略图回填批大小：一次只花 ~8ms 造缩略图，其余时间还给事件循环
_THUMB_BATCH = 64


class _LoadWorker(QThread):
    """后台载入动画（GIF/视频），结果经信号回主线程。"""

    loaded = Signal(object)            # GifDocument
    failed = Signal(str)

    def __init__(self, path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.path = path

    def run(self) -> None:  # noqa: D102
        try:
            document = gifedit.load_animation(self.path)
            self.loaded.emit(document)
        except Exception as exc:  # noqa: BLE001
            log.exception("GIF 载入失败")
            self.failed.emit(str(exc))


class _ExportWorker(QThread):
    """后台导出 GIF（大 GIF 调色板编码要几秒到几十秒）。"""

    done = Signal(str)                 # 输出路径
    failed = Signal(str)

    def __init__(self, frames, output: Path, *, loop: int, quality: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.frames = frames
        self.output = output
        self.loop = loop
        self.quality = quality

    def run(self) -> None:  # noqa: D102
        try:
            path = gifedit.encode_gif(self.frames, self.output,
                                      loop=self.loop, quality=self.quality)
            self.done.emit(str(path))
        except Exception as exc:  # noqa: BLE001
            log.exception("GIF 导出失败")
            self.failed.emit(str(exc))


class _CropOverlay(QWidget):
    """预览区上的裁剪框选层：拖出矩形，Enter/双击确认，Esc 取消."""

    crop_accepted = Signal(QRect)      # 预览坐标下的裁剪矩形

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._origin = None            # QPoint
        self._current = None           # QRect
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.hide()

    # 拖拽范围限定在本层内
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.position().toPoint()
            self._current = QRect(self._origin, self._origin)
            self.update()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._origin is not None:
            self._current = QRect(self._origin, event.position().toPoint()).normalized()
            self.update()
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._origin is None:
            return
        self._current = QRect(self._origin, event.position().toPoint()).normalized()
        self.update()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.confirm()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.confirm()
        elif event.key() == Qt.Key.Key_Escape:
            self.cancel()

    def confirm(self) -> None:
        rect = self._current
        self.cancel()
        if rect is not None and rect.width() >= 4 and rect.height() >= 4:
            self.crop_accepted.emit(rect)

    def cancel(self) -> None:
        self._origin = None
        self._current = None
        self.hide()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._current is None:
            return
        painter = QPainter(self)
        # 半透明遮罩 + 亮边框（与截图遮罩同一套视觉语言）
        mask = QColor(0, 0, 0, 110)
        painter.fillRect(self.rect(), mask)
        painter.setPen(QPen(QColor("#FF453A"), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(self._current)


class _PreviewCanvas(QWidget):
    """预览画布：恒为 100% 像素视图（HiDPI 校准），拖拽平移.

    为什么不做「适应窗口」缩放：录屏 GIF 是动辄 2000px 宽的原生分辨率，
    缩到画布大小必然插值发糊（HiDPI 屏还会再放大一次），用户会误以为
    「录制糊了」。按 ``devicePixelRatio`` 校准的 1:1 视图（1 图像像素 =
    1 物理像素）所见即文件真实画质 —— 文字永远锐利，超大画幅拖拽平移。
    """

    #: 当前帧（ QImage）由 GifEditorWindow 通过 :meth:`set_frame` 灌入
    def __init__(self, theme: Theme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self._pixmap: QPixmap | None = None
        self._native_size = QSize(0, 0)     # 原始图像尺寸（设备无关像素）
        self._drag_origin: QPoint | None = None
        self._scroll = QPoint(0, 0)         # 平移偏移
        self.setMinimumHeight(300)
        self.setStyleSheet("background:#141418;border-radius:10px;color:#888;")
        self.setTextFallback("载入中…")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    # ------------------------------------------------------------------ #
    def setTextFallback(self, text: str) -> None:  # noqa: N802 (与 QLabel 对齐)
        self._fallback = text
        self.update()

    def set_pixmap(self, pixmap: QPixmap | None, native_size: QSize) -> None:
        self._pixmap = pixmap
        self._native_size = QSize(native_size)
        self.update()

    #: 供裁剪换算：图像在画布里的绘制区域（**逻辑坐标** = 图像尺寸 ÷ dpr）
    def drawn_rect(self) -> QRect:
        if self._pixmap is None or self._native_size.isEmpty():
            return QRect()
        dpr = float(self.devicePixelRatioF() or 1.0)
        width = self._native_size.width() / dpr
        height = self._native_size.height() / dpr
        left = (self.width() - width) / 2 + self._scroll.x()
        top = (self.height() - height) / 2 + self._scroll.y()
        return QRect(int(round(left)), int(round(top)),
                     int(round(width)), int(round(height)))

    # ------------------------------------------------------------------ #
    # 交互：拖拽平移
    # ------------------------------------------------------------------ #
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.position().toPoint() - self._scroll
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_origin is not None:
            self._scroll = event.position().toPoint() - self._drag_origin
            self.update()
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_origin = None
        self.setCursor(Qt.CursorShape.ArrowCursor)

    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        if self._pixmap is None or self._pixmap.isNull():
            painter.setPen(QColor("#888"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._fallback)
            return
        # drawPixmap(QPoint, QPixmap)：按 pixmap 自带 dpr 做 1:1 位块搬运，
        # 不经过任何缩放路径 —— HiDPI 下也恰好 1 图像像素 = 1 物理像素
        target = self.drawn_rect()
        painter.drawPixmap(QPoint(target.left(), target.top()), self._pixmap)


class GifEditorWindow(FramelessWindow):
    """GIF/录屏动图编辑器。"""

    closed = Signal()
    saved = Signal(str)

    def __init__(self, source: str | Path, theme: Theme, *,
                 parent: QWidget | None = None) -> None:
        super().__init__(theme, "SnapForge GIF 编辑器", icon_name="film")
        self.theme = theme
        self.source_path = Path(source)
        self.document: gifedit.GifDocument | None = None
        self.current = 0
        self._playing = False
        self._undo: list[list[gifedit.GifFrame]] = []
        self._redo: list[list[gifedit.GifFrame]] = []
        self._export_worker = None
        self._load_worker = None
        self._thumb_batch: list[tuple[int, QImage]] = []
        self._thumb_timer = QTimer(self)
        self._thumb_timer.setInterval(8)
        self._thumb_timer.timeout.connect(self._fill_thumbs)

        self.setMinimumSize(860, 600)
        width, height = self.fit_size(1180, 760)
        self.resize(width, height)

        screen = (QGuiApplication.screenAt(QCursor.pos())
                  or QGuiApplication.primaryScreen())
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.x() + max(0, (area.width() - width) // 2),
                      area.y() + max(0, (area.height() - height) // 2))
        self.setObjectName("SnapForgeFrameless")

        self._build_ui()
        self._build_shortcuts()
        self._start_load()

    # ------------------------------------------------------------------ #
    # 界面
    # ------------------------------------------------------------------ #
    def _build_ui(self) -> None:
        theme = self.theme
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(12, 8, 12, 10)
        layout.setSpacing(8)

        # ---- 编辑操作条 ------------------------------------------------
        bar = QHBoxLayout()
        bar.setSpacing(4)
        self._add_tool(bar, "undo", "撤销", self.undo, "Ctrl+Z")
        self._add_tool(bar, "redo", "重做", self.redo, "Ctrl+Shift+Z")
        bar.addWidget(self._vline())
        self._add_tool(bar, "trash", "删除选中帧", self.delete_current, "Del")
        self._add_tool(bar, "merge", "删除重复帧", self.remove_duplicates)
        self._add_tool(bar, "layers", "反转", self.reverse)
        self._add_tool(bar, "chevron-left", "前移", lambda: self.move_frame(-1), "Ctrl+Left")
        self._add_tool(bar, "chevron-right", "后移", lambda: self.move_frame(+1), "Ctrl+Right")
        bar.addWidget(self._vline())
        self._add_tool(bar, "crop", "裁剪（预览上拖框）", self.start_crop, "C")
        self._add_tool(bar, "resize", "缩放…", self.resize_dialog)
        self._add_tool(bar, "gauge", "变速…", self.speed_dialog)
        self._add_tool(bar, "timer", "均匀延时…", self.uniform_delay_dialog)
        self._add_tool(bar, "fast-forward", "隔帧抽稀…", self.thin_dialog)
        bar.addStretch(1)
        layout.addLayout(bar)

        # ---- 预览区 ----------------------------------------------------
        self.preview = _PreviewCanvas(theme)
        layout.addWidget(self.preview, 1)
        self.crop_overlay = _CropOverlay(self.preview)
        self.crop_overlay.crop_accepted.connect(self._on_crop_rect)

        # ---- 播放控制条 ------------------------------------------------
        controls = QHBoxLayout()
        self._add_tool(controls, "skip-back", "上一帧", self.step_back, "Left")
        self.play_button = self._add_tool(controls, "play", "播放", self.toggle_play, "Space")
        self._add_tool(controls, "skip-forward", "下一帧", self.step_forward, "Right")
        self.position_label = QLabel("– / –")
        self.position_label.setStyleSheet(f"color:{theme.text_muted};padding:0 10px;")
        controls.addWidget(self.position_label)
        controls.addWidget(QLabel("帧延时"))
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(20, 10_000)
        self.delay_spin.setSuffix(" ms")
        self.delay_spin.setValue(100)
        self.delay_spin.valueChanged.connect(self._on_delay_edited)
        controls.addWidget(self.delay_spin)
        self._add_tool(controls, "check", "当前帧延时应用到全部", self.apply_delay_to_all)
        controls.addStretch(1)
        layout.addLayout(controls)

        # ---- 时间线 ----------------------------------------------------
        self.timeline = QListWidget()
        self.timeline.setViewMode(QListWidget.ViewMode.IconMode)
        self.timeline.setIconSize(_THUMB)
        self.timeline.setFixedHeight(108)
        self.timeline.setMovement(QListWidget.Movement.Static)
        # Ctrl/Shift 多选：删一段不再需要一帧帧来
        self.timeline.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.timeline.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.timeline.setUniformItemSizes(True)
        self.timeline.itemSelectionChanged.connect(self._on_timeline_selected)
        layout.addWidget(self.timeline)

        # ---- 导出条 ----------------------------------------------------
        export_bar = QHBoxLayout()
        export_bar.addWidget(QLabel("质量"))
        # 文案标明真实差异；本机装有 gifski 时多一档「极致」（逐帧调色板）
        self._quality_labels = {
            "gifski": "极致（gifski · 逐帧调色板 · 体积最小）",
            "best": "最佳（256 色 · 全局调色板）",
            "good": "良好（128 色 · 体积更小）",
            "fast": "最快（无损缩略质量，不经调色板）",
        }
        self._quality_keys = (["gifski"] if gifedit.has_gifski() else []) + \
            ["best", "good", "fast"]
        self.quality_combo = QComboBox()
        self.quality_combo.addItems(
            [self._quality_labels[key] for key in self._quality_keys])
        self.quality_combo.setCurrentIndex(self._quality_keys.index("best"))
        export_bar.addWidget(self.quality_combo)
        export_bar.addWidget(QLabel("循环"))
        self.loop_spin = QSpinBox()
        self.loop_spin.setRange(0, 100)
        self.loop_spin.setValue(0)
        self.loop_spin.setSpecialValueText("无限")
        export_bar.addWidget(self.loop_spin)
        self.export_button = self._add_tool(export_bar, "download", "导出 GIF",
                                            self.export_gif, "Ctrl+S")
        self.status_label = QLabel("")
        self.status_label.setStyleSheet(f"color:{theme.text_muted};")
        export_bar.addStretch(1)
        export_bar.addWidget(self.status_label)
        layout.addLayout(export_bar)

        self.body_layout.addWidget(root, 1)

        # 播放定时器：每帧按它自己的延时重设间隔
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._advance_playback)

    def _vline(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setStyleSheet(f"color:{self.theme.border};")
        return line

    def _add_tool(self, layout, icon: str, tip: str, slot, shortcut: str = "") -> QToolButton:
        from . import icons

        button = QToolButton()
        button.setIcon(icons.icon(icon, self.theme.text, 16))
        button.setToolTip(tip + (f"（{shortcut}）" if shortcut else ""))
        button.clicked.connect(slot)
        layout.addWidget(button)
        if shortcut:
            binder = QShortcut(QKeySequence(shortcut), self)
            binder.activated.connect(slot)
        return button

    def _build_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+W"), self).activated.connect(self.close)

    # ------------------------------------------------------------------ #
    # 载入
    # ------------------------------------------------------------------ #
    def _start_load(self) -> None:
        self._load_worker = _LoadWorker(self.source_path, self)
        self._load_worker.loaded.connect(self._on_loaded)
        self._load_worker.failed.connect(self._on_load_failed)
        self._load_worker.start()

    def _on_load_failed(self, message: str) -> None:
        self.preview.setTextFallback(f"载入失败：{message}")
        self._flash(message)

    def _on_loaded(self, document) -> None:
        self.document = document
        if not document.frames:
            self.preview.setTextFallback("没有可编辑的帧")
            return
        self.current = 0
        self._undo.clear()
        self._redo.clear()
        self._pick_default_quality()
        self._rebuild_timeline()
        self._sync_all()

    def _delays_uniform(self) -> bool:
        document = self.document
        return document is not None and len(
            {f.delay_cs for f in document.frames}) <= 1

    def _pick_default_quality(self) -> None:
        """gifski 只接受单一帧率：帧延时均匀才默认「极致」，否则「最佳」。"""
        if "gifski" in self._quality_keys and self._delays_uniform():
            index = self._quality_keys.index("gifski")
        else:
            index = self._quality_keys.index("best")
        self.quality_combo.setCurrentIndex(index)

    # ------------------------------------------------------------------ #
    # 展示同步
    # ------------------------------------------------------------------ #
    def _thumb_size(self) -> QSize:
        """帧多时换小卡片：上千帧也能流畅滚动。"""
        document = self.document
        many = document is not None and len(document.frames) > _MANY_THRESHOLD
        self.timeline.setIconSize(_THUMB_MANY if many else _THUMB)
        return _THUMB_MANY if many else _THUMB

    def _rebuild_timeline(self) -> None:
        document = self.document
        if document is None:
            return
        self._thumb_timer.stop()
        self._thumb_batch.clear()
        self.timeline.blockSignals(True)
        self.timeline.clear()
        thumb_size = self._thumb_size()
        for index, frame in enumerate(document.frames):
            item = QListWidgetItem(f"{index + 1}")
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setSizeHint(QSize(thumb_size.width() + 12, thumb_size.height() + 22))
            item.setToolTip(f"第 {index + 1} 帧 · {frame.delay_cs * 10} ms")
            self.timeline.addItem(item)
        self.timeline.blockSignals(False)
        # 缩略图降采样后分批回填：主线程只做小活，长列表不冻结
        self._thumb_batch = [(index, frame.image)
                             for index, frame in enumerate(document.frames)]
        self._thumb_timer.start()

    def _fill_thumbs(self) -> None:
        """每 8ms 造一批缩略图（先降采样到卡片尺寸的 2 倍再缩放，省 90% 时间）。"""
        if not self._thumb_batch:
            self._thumb_timer.stop()
            return
        target = self.timeline.iconSize()
        double = QSize(target.width() * 2, target.height() * 2)
        for _ in range(_THUMB_BATCH):
            if not self._thumb_batch:
                break
            index, image = self._thumb_batch.pop(0)
            item = self.timeline.item(index)
            if item is None:
                continue
            scaled = image.scaled(
                double, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            item.setData(Qt.ItemDataRole.DecorationRole, QPixmap.fromImage(scaled))
        if not self._thumb_batch:
            self._thumb_timer.stop()

    def _selected_indices(self) -> list[int]:
        """时间线当前多选的帧号（升序）。"""
        return sorted(int(item.data(Qt.ItemDataRole.UserRole))
                      for item in self.timeline.selectedItems())

    def _sync_all(self) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        self.current = max(0, min(self.current, len(document.frames) - 1))
        frame = document.frames[self.current]
        # 恒为 100% 像素视图：原图按 dpr 包成 QPixmap，不做任何重采样
        dpr = max(1.0, float(self.preview.devicePixelRatioF() or 1.0))
        pixmap = QPixmap.fromImage(frame.image)
        pixmap.setDevicePixelRatio(dpr)
        self.preview.set_pixmap(pixmap, frame.image.size())
        width, height = document.size
        self.title_bar.set_subtitle(
            f"{width} × {height} · {len(document.frames)} 帧 · "
            f"{document.duration_cs / 100:.1f} s")
        self.position_label.setText(f"{self.current + 1} / {len(document.frames)}")
        self.delay_spin.blockSignals(True)
        self.delay_spin.setValue(frame.delay_cs * 10)
        self.delay_spin.blockSignals(False)
        self.timeline.blockSignals(True)
        self.timeline.setCurrentRow(self.current)
        self.timeline.blockSignals(False)
        self._flash_status(f"{len(self._undo)} 步可撤销 · ffmpeg "
                           f"{'可用' if gifedit.has_ffmpeg() else '不可用（PIL 兜底导出）'}")

    def _flash_status(self, text: str) -> None:
        self.status_label.setText(text)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.document is not None and self.document.frames:
            self._sync_all()

    # ------------------------------------------------------------------ #
    # 播放
    # ------------------------------------------------------------------ #
    def toggle_play(self) -> None:
        if self.document is None or not self.document.frames:
            return
        self._playing = not self._playing
        if self._playing:
            self.crop_overlay.cancel()
            self._timer.start(self.document.frames[self.current].delay_cs * 10)
            self._flash_status("播放中…")
        else:
            self._timer.stop()
            self._flash_status("已暂停")

    def _advance_playback(self) -> None:
        document = self.document
        if not self._playing or document is None:
            return
        self.current = (self.current + 1) % len(document.frames)
        self._sync_all()
        self._timer.start(document.frames[self.current].delay_cs * 10)

    def step_back(self) -> None:
        self._playing = False
        self._timer.stop()
        if self.document is not None and self.document.frames:
            self.current = (self.current - 1) % len(self.document.frames)
            self._sync_all()

    def step_forward(self) -> None:
        self._playing = False
        self._timer.stop()
        if self.document is not None and self.document.frames:
            self.current = (self.current + 1) % len(self.document.frames)
            self._sync_all()

    # ------------------------------------------------------------------ #
    # 编辑操作（统一走快照撤销栈）
    # ------------------------------------------------------------------ #
    def _push_undo(self) -> None:
        document = self.document
        if document is None:
            return
        self._undo.append([gifedit.GifFrame(f.image, f.delay_cs)
                           for f in document.frames])
        self._redo.clear()
        if len(self._undo) > 40:
            self._undo.pop(0)

    def undo(self) -> None:
        document = self.document
        if document is None or not self._undo:
            return
        self._redo.append([gifedit.GifFrame(f.image, f.delay_cs)
                           for f in document.frames])
        document.frames = self._undo.pop()
        document.touch()
        self.current = 0
        self._rebuild_timeline()
        self._sync_all()

    def redo(self) -> None:
        document = self.document
        if document is None or not self._redo:
            return
        self._undo.append([gifedit.GifFrame(f.image, f.delay_cs)
                           for f in document.frames])
        document.frames = self._redo.pop()
        document.touch()
        self.current = 0
        self._rebuild_timeline()
        self._sync_all()

    def _after_edit(self) -> None:
        document = self.document
        if document is None:
            return
        document.touch()
        self.current = max(0, min(self.current, len(document.frames) - 1))
        self._rebuild_timeline()
        self._sync_all()

    def delete_current(self) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        # 时间线有多选时删整段；否则删当前帧
        indices = self._selected_indices()
        if len(indices) > 1:
            self.delete_indices(indices)
            return
        self._push_undo()
        del document.frames[self.current]
        if not document.frames:
            self._after_edit()
            self.preview.setTextFallback("没有可编辑的帧")
            return
        self._after_edit()

    def delete_indices(self, indices: list[int]) -> None:
        """删除指定帧号集合（时间线多选删段）。"""
        document = self.document
        if document is None or not document.frames or not indices:
            return
        doomed = set(indices)
        kept = [frame for index, frame in enumerate(document.frames)
                if index not in doomed]
        if len(kept) == len(document.frames):
            return
        self._push_undo()
        document.frames = kept
        if not document.frames:
            self._after_edit()
            self.preview.setTextFallback("没有可编辑的帧")
            return
        self._after_edit()
        self._flash_status(f"已删除 {len(doomed)} 帧")

    def remove_duplicates(self) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        merged = gifedit.remove_duplicate_frames(document.frames)
        if len(merged) == len(document.frames):
            self._flash_status("没有发现重复帧")
            return
        saved = len(document.frames) - len(merged)
        self._push_undo()
        document.frames = merged
        self._after_edit()
        self._flash_status(f"已合并 {saved} 帧重复内容（总时长不变）")

    def reverse(self) -> None:
        document = self.document
        if document is None or len(document.frames) < 2:
            return
        self._push_undo()
        document.frames = gifedit.reverse_frames(document.frames)
        self._after_edit()

    def move_frame(self, delta: int) -> None:
        document = self.document
        if document is None or len(document.frames) < 2:
            return
        target = self.current + delta
        if not (0 <= target < len(document.frames)):
            return
        self._push_undo()
        document.frames = gifedit.reorder(document.frames, self.current, target)
        self.current = target
        self._after_edit()

    def change_speed(self, factor: float) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        self._push_undo()
        document.frames = gifedit.scale_delays(document.frames, factor)
        self._after_edit()
        self._flash_status(f"已整体变速 ×{factor:g}")

    def resize_frames(self, width: int) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        if width >= document.size[0]:
            self._flash_status(f"当前宽度已是 {document.size[0]} px，无需放大")
            return
        self._push_undo()
        document.frames = gifedit.resize_frames(document.frames, width)
        self._after_edit()

    # ------------------------------------------------------------------ #
    # 参数化编辑（缩放 / 变速 / 均匀延时 / 隔帧抽稀 / 裁剪）
    # ------------------------------------------------------------------ #
    def resize_dialog(self) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        width, _height = document.size
        candidate, ok = QInputDialog.getInt(
            self, "缩放", f"目标宽度（当前 {width}px，只缩不放）：",
            min(width, 480), 16, width, 16)
        if not ok:
            return
        self.resize_frames(candidate)

    def speed_dialog(self) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        # 0.5×/1×/2×/4×/8× + 自定义：负滚轮也够用，这里给整档位最直观
        items = ("0.25× 加快", "0.5× 加快", "1×（原速）", "2× 放慢", "4× 放慢")
        choice, ok = QInputDialog.getItem(self, "整体变速", "倍速：", items, 2, False)
        if not ok:
            return
        factor = {"0.25× 加快": 0.25, "0.5× 加快": 0.5,
                  "1×（原速）": 1.0, "2× 放慢": 2.0, "4× 放慢": 4.0}[choice]
        if factor == 1.0:
            return
        self.change_speed(factor)

    def uniform_delay_dialog(self) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        delay, ok = QInputDialog.getInt(
            self, "均匀延时", "每帧延时（毫秒，100 = 10fps）：",
            100, gifedit.MIN_DELAY_CS * 10, 10_000, 10)
        if not ok:
            return
        self._push_undo()
        document.frames = gifedit.set_uniform_delay(document.frames, delay // 10)
        self._after_edit()
        self._flash_status(f"已统一每帧延时 {delay} ms")

    def thin_dialog(self) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        keep, ok = QInputDialog.getInt(
            self, "隔帧抽稀", "每 N 帧保留 1 帧（总时长不变）：",
            2, 2, 10, 1)
        if not ok:
            return
        self._push_undo()
        document.frames = gifedit.thin_frames(document.frames, keep)
        self._after_edit()
        self._flash_status(f"已抽稀：每 {keep} 帧保留 1 帧")

    def start_crop(self) -> None:
        """进入裁剪模式：预览区拖框，Enter/双击确认。"""
        document = self.document
        if document is None or not document.frames:
            return
        self._playing = False
        self._timer.stop()
        self.crop_overlay.setGeometry(self.preview.rect())
        self.crop_overlay.show()
        self.crop_overlay.raise_()
        self.crop_overlay.setFocus()
        self._flash_status("在预览图上拖出要保留的区域，Enter/双击确认，Esc 取消")

    def _on_crop_rect(self, rect: QRect) -> None:
        """把预览坐标下的裁剪框换算回原图坐标并执行。"""
        document = self.document
        if document is None or not document.frames:
            return
        frame = document.frames[0]
        # drawn_rect() 是「图像在预览里的落点」（逻辑坐标 = 图像 ÷ dpr）：
        # 恒为 1:1 像素视图，换算只是逻辑 → 图像像素的 dpr 缩放。
        drawn = self.preview.drawn_rect()
        if drawn.isEmpty() or drawn.width() <= 0 or drawn.height() <= 0:
            return
        scale = frame.image.width() / drawn.width()
        x = int(round((rect.left() - drawn.left()) / scale))
        y = int(round((rect.top() - drawn.top()) / scale))
        w = int(round(rect.width() / scale))
        h = int(round(rect.height() / scale))
        x, y = max(0, x), max(0, y)
        w = min(w, frame.image.width() - x)
        h = min(h, frame.image.height() - y)
        if w < 4 or h < 4:
            self._flash_status("裁剪区域太小，已取消")
            return
        self._push_undo()
        document.frames = gifedit.crop_frames(document.frames, x, y, w, h)
        self._after_edit()
        self._flash_status(f"已裁剪到 {w}×{h}")

    def apply_delay_to_all(self) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        delay_cs = document.frames[self.current].delay_cs
        self._push_undo()
        document.frames = gifedit.set_uniform_delay(document.frames, delay_cs)
        self._after_edit()
        self._flash_status(f"已把 {delay_cs * 10} ms 应用到全部帧")

    def _on_delay_edited(self, milliseconds: int) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        frame = document.frames[self.current]
        frame.delay_cs = max(gifedit.MIN_DELAY_CS, int(round(milliseconds / 10)))
        item = self.timeline.item(self.current)
        if item is not None:
            item.setToolTip(f"第 {self.current + 1} 帧 · {frame.delay_cs * 10} ms")

    def _on_timeline_selected(self) -> None:
        items = self.timeline.selectedItems()
        if not items:
            return
        # 单选才跳帧；多选（框选/Shift 段选）保持当前帧不动，等删除
        if len(items) == 1:
            self.current = int(items[0].data(Qt.ItemDataRole.UserRole))
            self._playing = False
            self._timer.stop()
            self._sync_all()

    # ------------------------------------------------------------------ #
    # 导出
    # ------------------------------------------------------------------ #
    def export_gif(self) -> None:
        document = self.document
        if document is None or not document.frames:
            return
        quality = self._quality_keys[self.quality_combo.currentIndex()]
        if quality == "gifski" and not self._delays_uniform():
            # gifski 只接受统一帧率：逐帧延时被编辑过（变速/均匀延时之前）时回退
            quality = "best"
            self._flash_status("帧延时不均匀（gifski 需要统一帧率），已用「最佳」档导出")
        default_name = self.source_path.stem + "-edited.gif"
        target, _filter = QFileDialog.getSaveFileName(
            self, "导出 GIF", str(Path.home() / "Pictures" / default_name),
            "GIF 动图 (*.gif)")
        if not target:
            return
        self.export_button.setEnabled(False)
        self._flash_status("正在导出…（大 GIF 需要几秒到几十秒）")
        self._export_worker = _ExportWorker(
            list(document.frames), Path(target), loop=self.loop_spin.value(),
            quality=quality, parent=self)
        self._export_worker.done.connect(self._on_exported)
        self._export_worker.failed.connect(self._on_export_failed)
        self._export_worker.start()

    def _on_exported(self, path: str) -> None:
        self.export_button.setEnabled(True)
        self._flash_status(f"已导出：{path}")
        self._flash(f"已导出：{Path(path).name}")
        self.saved.emit(path)

    def _on_export_failed(self, message: str) -> None:
        self.export_button.setEnabled(True)
        self._flash_status(f"导出失败：{message}")

    def _flash(self, message: str) -> None:
        self.status_label.setText(message)
        log.info(message)

    # ------------------------------------------------------------------ #
    def closeEvent(self, event) -> None:  # noqa: N802
        self._thumb_timer.stop()
        if self._load_worker is not None and self._load_worker.isRunning():
            self._load_worker.wait(2000)
        if self._export_worker is not None and self._export_worker.isRunning():
            self._export_worker.wait(2000)
        self.closed.emit()
        super().closeEvent(event)
