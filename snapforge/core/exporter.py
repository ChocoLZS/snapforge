"""导出：格式推断、质量参数、文件名生成、落盘与剪贴板联动."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtGui import QImage

from .clipboard import notify, set_clipboard_image
from .config import Settings
from .log import get_logger
from .paths import unique_path

log = get_logger(__name__)

__all__ = ["ExportOptions", "FORMATS", "save_image", "export_image", "format_filter",
           "format_from_suffix"]

#: 支持的导出格式：扩展名 -> (显示名, 是否为有损)
FORMATS: dict[str, tuple[str, bool]] = {
    "png": ("PNG 无损（推荐）", False),
    "jpg": ("JPEG 有损（体积小）", True),
    "webp": ("WebP（体积最小）", True),
    "bmp": ("BMP 位图", False),
    "tiff": ("TIFF", False),
}


def format_from_suffix(path: str | Path) -> str:
    suffix = Path(path).suffix.lower().lstrip(".")
    if suffix in ("jpeg", "jpg"):
        return "jpg"
    return suffix if suffix in FORMATS else "png"


def format_filter() -> str:
    """给 QFileDialog 用的过滤器字符串。"""
    parts = ["*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp", "*.tiff"]
    return f"图片 ({' '.join(parts)});;所有文件 (*)"


@dataclass
class ExportOptions:
    """一次导出的全部参数。"""

    format: str = "png"
    quality: int = 92
    directory: Path | None = None
    filename: str = ""          # 不含扩展名；留空则按模板生成
    copy_to_clipboard: bool = True
    open_folder: bool = False
    close_after: bool = False
    extra: dict = field(default_factory=dict)

    def suffix(self) -> str:
        return "jpg" if self.format in ("jpg", "jpeg") else self.format

    def resolve_path(self, settings: Settings | None = None) -> Path:
        directory = Path(self.directory) if self.directory else (
            settings.resolve_save_dir() if settings else Path.home() / "Pictures"
        )
        directory.mkdir(parents=True, exist_ok=True)
        stem = self.filename.strip()
        if not stem:
            stem = settings.render_filename(f".{self.suffix()}") if settings else "SnapForge"
            if stem.endswith(f".{self.suffix()}"):
                stem = stem[: -(len(self.suffix()) + 1)]
        target = directory / f"{stem}.{self.suffix()}"
        return unique_path(target)


def save_image(image: QImage, path: str | Path, *, quality: int = 92) -> bool:
    """按扩展名保存图片；失败返回 ``False`` 并记录原因。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fmt = format_from_suffix(target)
    write_format = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP",
                    "bmp": "BMP", "tiff": "TIFF"}.get(fmt, "PNG")
    payload = image
    if fmt == "jpg" and image.hasAlphaChannel():
        # JPEG 不支持透明：铺白底，避免出现黑块
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QPainter

        payload = QImage(image.size(), QImage.Format.Format_RGB32)
        payload.fill(QColor("#FFFFFF"))
        painter = QPainter(payload)
        painter.drawImage(0, 0, image)
        painter.end()
    try:
        ok = payload.save(str(target), write_format, max(1, min(100, int(quality))))
    except Exception as exc:  # noqa: BLE001 - 保存失败不应崩溃
        log.error("保存图片异常：%s", exc)
        return False
    if not ok:
        log.error("保存图片失败：%s（格式 %s）", target, write_format)
        return False
    log.info("已保存：%s（%d×%d, %.1f KB）", target, image.width(), image.height(),
             target.stat().st_size / 1024 if target.exists() else 0)
    return True


def export_image(image: QImage, options: ExportOptions, settings: Settings | None = None, *,
                 path: str | Path | None = None) -> Path | None:
    """导出图片：落盘 + 可选写剪贴板 + 可选打开目录/通知。"""
    target = Path(path) if path else options.resolve_path(settings)
    if not save_image(image, target, quality=options.quality):
        notify("保存失败", f"无法写入 {target}")
        return None
    if options.copy_to_clipboard:
        set_clipboard_image(image, path=target)
    if options.open_folder:
        from .clipboard import open_folder

        open_folder(target)
    if settings is not None and getattr(settings.general, "notifications", True):
        notify("已保存截图", f"{target.name} · {image.width()}×{image.height()}")
    return target
