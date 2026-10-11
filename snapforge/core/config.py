"""配置模型与持久化.

设计要点：
* 纯 dataclass 树，**不依赖 Qt**，因此 CLI、后台线程、单元测试都能安全使用。
* 未知键忽略、缺失键补默认值 —— 升级版本后旧配置文件永远能读。
* 原子写入（临时文件 + ``os.replace``），避免崩溃时配置文件损坏。
"""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import paths
from .log import get_logger

log = get_logger(__name__)

__all__ = [
    "GeneralConfig",
    "CaptureConfig",
    "SaveConfig",
    "EditorConfig",
    "WatermarkConfig",
    "FrameConfig",
    "PinConfig",
    "RecordConfig",
    "OcrConfig",
    "HistoryConfig",
    "AdvancedConfig",
    "Settings",
    "DEFAULT_HOTKEYS",
    "HOTKEY_ACTIONS",
]

# --------------------------------------------------------------------------- #
# 可选色板（编辑器默认快速取色）
# --------------------------------------------------------------------------- #
#: v2 标注色板 —— 来源 ``design/tokens/annotation.json`` §4.9，**不要手改**：
#: 每个 ``base`` 都被解到 WCAG 相对亮度 [0.10, 0.30]，保证「vs 纯白 ≥3:1」与
#: 「vs 纯黑 ≥3:1」同时成立（最小值 3.10:1 = 芥黄）。v1 的 iOS 霓虹色在真实截图上
#: 不可见（``#FFD60A`` 亮度 0.717 → 白底 1.36:1），故整体替换。
#: 顺序 = §4.9 强制的 5×2 蛇形排列（第 1 行暖→冷，第 2 行冷→暖），中性色排最后。
#: ``tests/test_theme_tokens.py`` 会断言它与 ``annotation.json`` 逐字节一致。
DEFAULT_PALETTE = [
    "#CA312E",  # 1 朱砂 vermilion —— 默认描边/箭头/文字
    "#DA6900",  # 2 琥珀 amber
    "#B58D00",  # 3 芥黄 citron —— 荧光笔默认
    "#108F01",  # 4 苔绿 moss
    "#006A39",  # 5 松绿 pine
    "#DC446F",  # 10 胭脂 rose（第 2 行起，蛇形回折）
    "#B340A7",  # 9 品红 magenta
    "#8671F5",  # 8 紫罗兰 violet
    "#005BBF",  # 7 靛蓝 indigo —— 测量线默认
    "#0097B1",  # 6 青碧 teal
    "#FFFFFF",  # 11 白 —— 深色截图上的文字/描边
    "#C9CBCF",  # 12 灰 —— 辅助尺寸线
    "#0A0B0E",  # 13 墨 —— 浅色截图上的文字、遮挡块
]

#: v1 默认色板（iOS 系统色）。**只用于迁移判定**：用户配置里的色板恰好等于这一份时，
#: 说明他从未改过色板，可以在加载时升级到 :data:`DEFAULT_PALETTE`；只要动过一个色值
#: 或顺序，就原样保留（用户自定义优先）。
LEGACY_DEFAULT_PALETTE = [
    "#FF3B30", "#FF9500", "#FFCC00", "#34C759", "#00C7BE", "#0A84FF",
    "#5E5CE6", "#BF5AF2", "#FF2D55", "#FFFFFF", "#1C1C1E",
]

# --------------------------------------------------------------------------- #
# 快捷键：动作 -> 默认键位（Qt 语法，与 PixPin / Snipaste 习惯对齐）
# --------------------------------------------------------------------------- #
HOTKEY_ACTIONS: dict[str, str] = {
    "capture_region": "截图（区域）",
    "capture_full": "截图（全屏）",
    "capture_window": "截图（窗口）",
    "capture_repeat": "重复上次区域",
    "capture_delayed": "延时截图",
    "record_region": "录屏（区域）",
    "record_full": "录屏（全屏）",
    "record_toggle": "开始 / 停止录制",
    "pin_clipboard": "贴图（剪贴板）",
    "ocr_region": "OCR 取字（区域）",
    "ocr_clipboard": "OCR 取字（剪贴板）",
    "history": "打开历史记录",
    "settings": "打开设置",
    "scroll_capture": "长截图（滚动拼接）",
    "show_all_pins": "显示 / 隐藏全部贴图",
}

DEFAULT_HOTKEYS: dict[str, str] = {
    "capture_region": "Ctrl+Alt+A",
    "capture_full": "Ctrl+Alt+F",
    "capture_window": "Ctrl+Alt+W",
    "capture_repeat": "Ctrl+Alt+R",
    "capture_delayed": "Ctrl+Alt+D",
    "record_region": "Ctrl+Alt+S",
    "record_full": "Ctrl+Alt+Shift+S",
    "record_toggle": "Ctrl+Alt+P",
    "pin_clipboard": "Ctrl+Alt+V",
    "ocr_region": "Ctrl+Alt+O",
    "ocr_clipboard": "Ctrl+Alt+Shift+O",
    "history": "Ctrl+Alt+H",
    "settings": "Ctrl+Alt+Comma",
    "scroll_capture": "Ctrl+Alt+L",
    "show_all_pins": "Ctrl+Alt+X",
}


@dataclass
class GeneralConfig:
    language: str = "zh_CN"  # zh_CN / en_US
    theme: str = "dark"  # dark / light / system
    accent: str = "#0A84FF"  # 主题强调色
    start_minimized: bool = False  # 启动时不弹主窗口
    autostart: bool = False  # 开机自启（写 ~/.config/autostart）
    show_tray_icon: bool = True
    #: 主界面实现：``"qml"``（QtQuick，默认）或 ``"widgets"``（QWidget 回退）
    ui_engine: str = "qml"
    notifications: bool = True  # 桌面通知
    notification_sound: bool = False
    play_animations: bool = True
    first_run_done: bool = False
    exit_on_close: bool = False  # 关闭编辑器是否退出程序（托盘常驻时）


@dataclass
class CaptureConfig:
    include_cursor: bool = False  # 截图是否包含鼠标指针
    auto_detect_window: bool = True  # 选区时自动识别窗口边界
    magnifier: bool = True  # 放大镜
    magnifier_zoom: int = 8
    show_crosshair: bool = True
    show_color_picker: bool = True
    dim_outside: int = 110  # 选区外遮罩不透明度 0-255
    overlay_monitor: str = "all"  # all=全部屏幕 / cursor=光标所在屏 / primary=主屏 / 具体屏幕名
    remember_last_region: bool = True
    remember_last_tool: bool = True
    default_delay: int = 3  # 延时截图默认秒数
    default_action: str = "editor"  # editor / copy / save / pin  —— 截图后默认动作
    show_toolbar: bool = True
    snap_to_edges: bool = True  # 选区边缘吸附窗口/屏幕
    crosshair_snap_px: int = 8
    freeze_screen: bool = True  # 冻结屏幕（先抓图再显示遮罩）
    esc_cancels: bool = True


@dataclass
class SaveConfig:
    directory: str = ""  # 空 = ~/Pictures/SnapForge
    filename_template: str = "SnapForge_{date}_{time}"  # 支持 {date} {time} {datetime} {seq} {app} {type}
    format: str = "png"  # png / jpg / webp / bmp
    jpeg_quality: int = 92
    webp_quality: int = 90
    subfolder_by_date: bool = False  # 按 2025-01-31 分子目录
    copy_path_after_save: bool = True  # 保存后把路径写入剪贴板
    open_folder_after_save: bool = False
    auto_save_after_capture: bool = False  # 截图后直接落盘（不打开编辑器）
    quick_save: bool = True  # Ctrl+S 快速保存


@dataclass
class WatermarkConfig:
    enabled: bool = False
    text: str = "SnapForge"
    image_path: str = ""
    position: str = "bottom-right"  # 九宫格方位
    opacity: int = 70  # 0-100
    font_size: int = 18
    color: str = "#FFFFFF"
    margin: int = 16
    tile: bool = False  # 平铺水印


@dataclass
class FrameConfig:
    """导出美化（圆角 / 阴影 / 内边距 / 背景），对标 iShot / Xnip 的“美化”能力。"""

    enabled: bool = False
    radius: int = 16  # 圆角半径
    padding: int = 48  # 图片四周留白
    shadow: int = 28  # 阴影模糊半径，0 = 无
    shadow_opacity: int = 45  # 0-100
    background: str = "gradient"  # solid / gradient / transparent / wallpaper / blur
    background_color: str = "#1E1E24"
    gradient_from: str = "#3A7BD5"
    gradient_to: str = "#00D2FF"
    wallpaper_path: str = ""
    border_width: int = 0
    border_color: str = "#FFFFFF"
    border_opacity: int = 60


@dataclass
class PinConfig:
    opacity: int = 100  # 贴图初始不透明度
    scale: int = 100  # 初始缩放 %
    always_on_top: bool = True
    border: bool = True
    shadow: bool = True
    click_through: bool = False  # 初始鼠标穿透
    group_pins: bool = True  # 多张贴图自动对齐分组
    auto_save: bool = True  # 关闭贴图时自动存档到历史
    remember_transform: bool = True  # 记住上次缩放/透明度


@dataclass
class RecordConfig:
    directory: str = ""  # 空 = ~/Pictures/SnapForge/录屏
    filename_template: str = "SnapForge_Record_{date}_{time}"
    format: str = "mp4"  # mp4 / mkv / webm / gif
    fps: int = 30
    crf: int = 20  # 质量（x264/x265 为 CRF，数值越小越清晰；屏幕文字建议 18~20）
    preset: str = "veryfast"
    encoder: str = "auto"  # auto / libx264 / libx265 / vaapi / nvenc
    #: 画质快捷档：text=高清文字 / balanced=平衡 / compact=小体积。
    #: 档位只作为「一键改参数」的入口存在，细项（crf/gif_width/…）仍可单独微调。
    quality_preset: str = "balanced"
    capture_cursor: bool = True
    audio_source: str = "none"  # none / system / mic / both
    audio_system_device: str = "default"  # pactl monitor 源
    audio_mic_device: str = "default"
    audio_bitrate: str = "160k"
    countdown: int = 3  # 开始录制前倒计时秒数，0 = 立即
    region_border: bool = True  # 录制时显示选区边框
    region_border_color: str = "#FF453A"
    show_control_bar: bool = True
    minimize_on_start: bool = True
    gif_fps: int = 15
    gif_width: int = 0  # 0 = 保持原始尺寸（缩小是文字发糊的第一原因）
    max_duration: int = 0  # 自动停止（秒），0 = 不限制
    copy_after_stop: bool = True  # 停止后把录制产物（GIF 动图/视频文件）复制到剪贴板
    copy_path_after_stop: bool = True
    extra_args: str = ""  # 高级用户附加 ffmpeg 参数


@dataclass
class OcrConfig:
    backend: str = "auto"  # auto / vlm / rapidocr / tesseract
    languages: str = "chi_sim+eng"
    auto_copy: bool = True
    show_result_window: bool = True
    preprocess: bool = True  # 灰度 + 对比度增强
    detect_layout: bool = True  # 保留换行
    tesseract_cmd: str = "tesseract"
    #: 识别结果输出成 Markdown（只有 VLM 后端能真正理解版面；本地 OCR 会退回纯文本）
    output_markdown: bool = True
    #: 首选 VLM 失败时自动回退到本地 OCR —— 保证"至少能出字"
    vlm_fallback: bool = True

    # ---- 多模态大模型（VLM）----
    #: 服务商：openai（OpenAI 兼容协议，覆盖绝大多数）/ anthropic / ollama / custom
    vlm_provider: str = "openai"
    #: 接口地址。留空则按 provider 取默认值
    vlm_base_url: str = ""
    #: 模型名，如 gpt-4o / qwen-vl-max / claude-sonnet-4 / qwen2.5vl:7b
    vlm_model: str = ""
    #: API Key。**建议用环境变量** SNAPFORGE_VLM_API_KEY，避免明文落盘
    vlm_api_key: str = ""
    #: 发送前把图缩到这个边长以内（大图 base64 会超服务商上限）
    vlm_max_edge: int = 1600
    #: 单次请求超时（秒）。VLM 推理慢，给足时间
    vlm_timeout: int = 120
    #: 采样温度：识别是确定性任务，默认 0
    vlm_temperature: float = 0.0
    #: 自定义提示词；留空则用内置的「还原成 Markdown」提示词
    vlm_prompt: str = ""


@dataclass
class HistoryConfig:
    enabled: bool = True
    max_items: int = 500
    save_files: bool = True  # 是否把原图存到 data_dir/history
    thumbnail_width: int = 320
    keep_days: int = 0  # 0 = 永久
    record_pins: bool = True


@dataclass
class AdvancedConfig:
    native_x11_capture: bool = True  # 使用 ctypes/libX11 快速抓屏，失败回退 Qt
    wayland_fallback: str = "auto"  # auto / portal / grim / off
    enable_global_hotkeys: bool = True
    log_level: str = "INFO"
    single_instance: bool = True
    cache_limit_mb: int = 512
    telemetry: bool = False  # 永远默认关闭；本工具不联网


# 模块名 -> dataclass，供通用序列化使用
_SECTIONS: dict[str, type] = {
    "general": GeneralConfig,
    "capture": CaptureConfig,
    "save": SaveConfig,
    "editor": None,  # 见下方 Settings.editor
    "watermark": WatermarkConfig,
    "frame": FrameConfig,
    "pin": PinConfig,
    "record": RecordConfig,
    "ocr": OcrConfig,
    "history": HistoryConfig,
    "advanced": AdvancedConfig,
}

#: 画质快捷档 → 一组「改完就生效」的录制参数。
#: 放在 config 层让设置页 / CLI / 测试共用一份定义；键是 RecordConfig 的字段名。
#: text 档给足码率并保持原始尺寸（录文档/代码用）；compact 档为聊天窗口优化体积。
#: custom 档不覆盖任何细项 —— 用户手动设置的 CRF / GIF 帧率与宽度原样生效
#:（否则设置页里改 GIF 帧率会被档位悄悄覆盖回 15，用户反馈过）。
QUALITY_PRESETS: dict[str, dict[str, int | str]] = {
    "text": {"crf": 18, "preset": "medium", "gif_fps": 15, "gif_width": 0},
    "balanced": {"crf": 20, "preset": "veryfast", "gif_fps": 15, "gif_width": 0},
    "compact": {"crf": 26, "preset": "veryfast", "gif_fps": 12, "gif_width": 960},
    "custom": {},
}

#: 档位 → 界面文案
QUALITY_PRESET_LABELS: dict[str, str] = {
    "text": "高清文字（crf 18 · 原始尺寸 · 15fps）",
    "balanced": "平衡（crf 20 · 原始尺寸 · 15fps）",
    "compact": "小体积（crf 26 · 960px · 12fps，适合聊天窗口）",
    "custom": "自定义（CRF / GIF 帧率与宽度按下方设置生效）",
}


@dataclass
class EditorConfig:
    default_tool: str = "rect"  # rect / ellipse / arrow / pen / text / mosaic / number / highlight / line
    auto_copy_after_edit: bool = False
    auto_save_after_edit: bool = False
    show_property_bar: bool = True
    show_zoom_bar: bool = True
    palette: list[str] = field(default_factory=lambda: list(DEFAULT_PALETTE))
    stroke_width: int = 3
    font_size: int = 20
    font_family: str = ""  # 空 = 自动挑选 CJK 字体
    text_outline: bool = False
    text_background: bool = False
    arrow_style: str = "solid"  # solid / hollow / double
    highlight_opacity: int = 45
    mosaic_block: int = 12
    blur_radius: int = 12
    number_start: int = 1
    number_style: str = "circle"  # circle / square / plain
    smart_select: bool = True  # 对象级选择/拖动
    magnifier_in_editor: bool = True
    checkerboard: bool = True
    last_tool_settings: dict[str, Any] = field(default_factory=dict)


_SECTIONS["editor"] = EditorConfig


def _from_dict(cls: type, data: Any) -> Any:
    """把 dict 灌进 dataclass：未知键忽略、类型不符回退默认值、嵌套 dict 递归。"""
    if not dataclasses.is_dataclass(cls) or not isinstance(data, dict):
        return cls()
    kwargs: dict[str, Any] = {}
    for f in dataclasses.fields(cls):
        if f.name not in data:
            continue
        value = data[f.name]
        default = f.default if f.default is not dataclasses.MISSING else None
        if f.default_factory is not dataclasses.MISSING:  # type: ignore[misc]
            default = f.default_factory()  # type: ignore[misc]
        try:
            if isinstance(default, bool):
                kwargs[f.name] = bool(value)
            elif isinstance(default, int) and not isinstance(default, bool):
                kwargs[f.name] = int(value)
            elif isinstance(default, float):
                kwargs[f.name] = float(value)
            elif isinstance(default, str):
                kwargs[f.name] = str(value)
            elif isinstance(default, list):
                kwargs[f.name] = list(value) if isinstance(value, (list, tuple)) else default
            elif isinstance(default, dict):
                kwargs[f.name] = dict(value) if isinstance(value, dict) else default
            else:
                kwargs[f.name] = value
        except (TypeError, ValueError):
            continue
    return cls(**kwargs)


class Settings:
    """全局配置对象（线程安全读写 + 变更订阅）。"""

    FILENAME = "config.json"

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else paths.config_dir() / self.FILENAME
        self._lock = threading.RLock()
        self._subscribers: list[Callable[[str], None]] = []

        self.general = GeneralConfig()
        self.capture = CaptureConfig()
        self.save = SaveConfig()
        self.editor = EditorConfig()
        self.watermark = WatermarkConfig()
        self.frame = FrameConfig()
        self.pin = PinConfig()
        self.record = RecordConfig()
        self.ocr = OcrConfig()
        self.history = HistoryConfig()
        self.advanced = AdvancedConfig()
        self.hotkeys: dict[str, str] = dict(DEFAULT_HOTKEYS)
        self.hotkeys_enabled: dict[str, bool] = {key: True for key in DEFAULT_HOTKEYS}
        self.last_region: list[int] = []  # [x, y, w, h]

    # ------------------------------------------------------------------ #
    # 序列化
    # ------------------------------------------------------------------ #
    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            data = {name: dataclasses.asdict(getattr(self, name)) for name in _SECTIONS}
            data["hotkeys"] = dict(self.hotkeys)
            data["hotkeys_enabled"] = dict(self.hotkeys_enabled)
            data["last_region"] = list(self.last_region)
            data["__version__"] = 1
            return data

    def load_dict(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        with self._lock:
            for name, cls in _SECTIONS.items():
                if name in data and cls is not None:
                    setattr(self, name, _from_dict(cls, data[name]))
            self._migrate_palette()
            hotkeys = data.get("hotkeys")
            if isinstance(hotkeys, dict):
                merged = dict(DEFAULT_HOTKEYS)
                merged.update({k: str(v) for k, v in hotkeys.items() if k in DEFAULT_HOTKEYS})
                self.hotkeys = merged
            enabled = data.get("hotkeys_enabled")
            if isinstance(enabled, dict):
                self.hotkeys_enabled = {
                    key: bool(enabled.get(key, True)) for key in DEFAULT_HOTKEYS
                }
            region = data.get("last_region")
            if isinstance(region, (list, tuple)) and len(region) == 4:
                try:
                    self.last_region = [int(v) for v in region]
                except (TypeError, ValueError):
                    self.last_region = []

    def _migrate_palette(self) -> None:
        """把「从未自定义过」的 v1 色板升级到 v2（§4.9）。

        只有在配置里的色板与 :data:`LEGACY_DEFAULT_PALETTE` **完全一致**（同值同序）时
        才替换：任何自定义色值、增删或换序都原样保留，绝不覆盖用户数据。
        """
        editor = getattr(self, "editor", None)
        if editor is None:
            return
        palette = getattr(editor, "palette", None)
        if isinstance(palette, list) and palette == LEGACY_DEFAULT_PALETTE:
            editor.palette = list(DEFAULT_PALETTE)
            log.info("标注色板已从 v1 默认升级到 v2 标注色板（10 色 + 3 中性）")

    # ------------------------------------------------------------------ #
    # 读写
    # ------------------------------------------------------------------ #
    def load(self) -> "Settings":
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            log.info("未找到配置文件，使用默认配置：%s", self.path)
            return self
        except OSError as exc:
            log.warning("读取配置失败（使用默认值）：%s", exc)
            return self
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            log.error("配置文件损坏，已备份并使用默认值：%s", exc)
            self._backup_broken()
            return self
        self.load_dict(data)
        log.info("配置已加载：%s", self.path)
        return self

    def _backup_broken(self) -> None:
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.path.replace(self.path.with_suffix(f".broken-{stamp}.json"))
        except OSError:
            pass

    def save_to_disk(self) -> bool:
        """把配置写入磁盘（原子写入 + 失败回退）。

        注意：不能命名为 ``save``，因为 ``Settings.save`` 是 :class:`SaveConfig` 实例。
        """
        with self._lock:
            data = self.to_dict()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".cfg-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError as exc:
            log.error("保存配置失败：%s", exc)
            return False
        return True

    # ------------------------------------------------------------------ #
    # 变更通知
    # ------------------------------------------------------------------ #
    def subscribe(self, callback: Callable[[str], None]) -> Callable[[], None]:
        """注册配置变更回调，返回取消订阅函数。"""
        self._subscribers.append(callback)

        def unsubscribe() -> None:
            try:
                self._subscribers.remove(callback)
            except ValueError:
                pass

        return unsubscribe

    def notify(self, section: str = "*", *, persist: bool = True) -> None:
        if persist:
            self.save_to_disk()
        for callback in list(self._subscribers):
            try:
                callback(section)
            except Exception:  # noqa: BLE001 - 单个订阅者异常不应影响其它订阅者
                log.exception("配置订阅回调异常：%s", section)

    # ------------------------------------------------------------------ #
    # 派生属性
    # ------------------------------------------------------------------ #
    @property
    def save_dir(self) -> Path:
        if self.save.directory:
            return paths.expand_user_path(self.save.directory)
        return paths.shots_dir()

    @property
    def record_dir(self) -> Path:
        if self.record.directory:
            return paths.expand_user_path(self.record.directory)
        return self.save_dir / "录屏"

    def resolve_save_dir(self) -> Path:
        """真实保存目录（含按日期分子目录）。"""
        base = self.save_dir
        if self.save.subfolder_by_date:
            base = base / datetime.now().strftime("%Y-%m-%d")
        return base

    def render_filename(self, extension: str, *, kind: str = "image", seq: int | None = None) -> str:
        """按模板生成文件名（不含目录）。"""
        template = (self.save.filename_template if kind == "image"
                    else self.record.filename_template) or "SnapForge_{date}_{time}"
        now = datetime.now()
        values = {
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H-%M-%S"),
            "datetime": now.strftime("%Y-%m-%d_%H-%M-%S"),
            "seq": f"{seq:03d}" if seq is not None else "",
            "app": "SnapForge",
            "type": kind,
        }
        name = template
        for key, value in values.items():
            name = name.replace("{" + key + "}", value)
        name = "".join(ch for ch in name if ch not in '\\/:*?"<>|').strip() or "SnapForge"
        return f"{name}.{extension.lstrip('.')}"

    def clone(self) -> "Settings":
        other = Settings(self.path)
        other.load_dict(copy.deepcopy(self.to_dict()))
        return other
