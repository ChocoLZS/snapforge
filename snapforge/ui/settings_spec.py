"""设置界面的**数据驱动规格**.

一份声明同时驱动 QML 设置页与（回退用的）QWidget 设置页，目的有两个：

1. **不可能漂移**：新增一个配置项只需要在这里加一行；忘了加就会有测试报出来
   （``tests/test_settings_spec.py`` 会双向校验：每个 spec 键都在 ``Settings`` 里存在，
   且 ``Settings`` 里每个可编辑字段都在 spec 里出现过）。
2. **QML 不需要懂业务**：QML 只拿到「哪些分类 → 哪些分组 → 哪些行 + 行的类型和取值域」，
   然后按类型渲染控件。要改文案或改顺序，改这一个文件即可。

行的类型（``kind``）：

============  ==========================================================
``switch``    开关
``combo``     下拉（需给 ``options``）
``slider``    滑块（需给 ``low``/``high``/``step``/``suffix``）
``number``    数字输入（同 slider 的取值域）
``text``      单行文本
``dir``       目录选择（带「浏览…」）
``file``      文件选择
``color``     颜色选择
``hotkey``    快捷键录入
``note``      纯说明文字（不可编辑，用来解释一组设置）
============  ==========================================================

``requires`` 字段用来表达「这一行只在这些工具/条件下才有意义」，
QML 侧据此灰掉整行而不是隐藏它 —— 灰掉能让用户知道有这么一个能力，
隐藏则会让设置页看起来"少了一块"。
"""

from __future__ import annotations

from typing import Any

__all__ = ["CATEGORIES", "SPEC", "spec_for_qml", "all_keys", "row_for"]

#: 分类：(键, 标题, 图标)。顺序即左侧导航顺序。
CATEGORIES: list[tuple[str, str, str]] = [
    ("general", "通用", "settings"),
    ("capture", "截图", "region"),
    ("save", "保存与导出", "save"),
    ("editor", "编辑器", "pen"),
    ("pin", "贴图", "pin"),
    ("record", "录屏", "record"),
    ("ocr", "文字识别", "scan-text"),
    ("history", "历史记录", "history"),
    ("hotkeys", "快捷键", "keyboard"),
    ("advanced", "高级", "chip"),
]


def _switch(key: str, label: str, hint: str = "") -> dict:
    return {"key": key, "label": label, "kind": "switch", "hint": hint}


def _combo(key: str, label: str, options: list[tuple[str, str]], hint: str = "") -> dict:
    return {"key": key, "label": label, "kind": "combo", "hint": hint,
            "options": [{"value": v, "label": t} for v, t in options]}


def _slider(key: str, label: str, low: int, high: int, suffix: str = "",
            *, step: int = 1, hint: str = "") -> dict:
    return {"key": key, "label": label, "kind": "slider", "hint": hint,
            "low": low, "high": high, "step": step, "suffix": suffix}


def _number(key: str, label: str, low: int, high: int, suffix: str = "",
            hint: str = "") -> dict:
    return {"key": key, "label": label, "kind": "number", "hint": hint,
            "low": low, "high": high, "suffix": suffix}


def _text(key: str, label: str, hint: str = "") -> dict:
    return {"key": key, "label": label, "kind": "text", "hint": hint}


def _path(key: str, label: str, *, directory: bool = True, hint: str = "") -> dict:
    return {"key": key, "label": label, "kind": "dir" if directory else "file", "hint": hint}


def _color(key: str, label: str, hint: str = "") -> dict:
    return {"key": key, "label": label, "kind": "color", "hint": hint}


def _note(text: str) -> dict:
    return {"key": "", "label": text, "kind": "note", "hint": ""}


def _hotkey(key: str, label: str) -> dict:
    return {"key": key, "label": label, "kind": "hotkey", "hint": ""}


# --------------------------------------------------------------------------- #
# 规格本体
# --------------------------------------------------------------------------- #
SPEC: dict[str, list[tuple[str, list[dict]]]] = {
    "general": [
        ("外观", [
            _combo("general.theme", "主题", [("dark", "深色"), ("light", "浅色"),
                                             ("system", "跟随系统")]),
            _color("general.accent", "强调色"),
            _text("general.language", "界面语言"),
            _combo("general.ui_engine", "主界面实现", [
                ("qml", "QtQuick / QML（推荐）"),
                ("widgets", "QWidget（兼容回退）")],
                hint="QML 界面支持真阴影、渐变与动画；QWidget 界面作为老旧环境的回退。"),
            _switch("general.play_animations", "播放动画"),
        ]),
        ("行为", [
            _switch("general.start_minimized", "启动时最小化到托盘"),
            _switch("general.show_tray_icon", "显示托盘图标"),
            _switch("general.autostart", "开机自动启动"),
            _switch("general.notifications", "显示桌面通知"),
            _switch("general.notification_sound", "通知时播放提示音"),
            _switch("general.exit_on_close", "关闭窗口即退出（不常驻托盘）",
                    hint="默认关闭窗口只是收起，程序仍在托盘里待命。"),
        ]),
    ],
    "capture": [
        ("截图行为", [
            _switch("capture.include_cursor", "抓取鼠标指针"),
            _switch("capture.auto_detect_window", "自动识别窗口边界"),
            _switch("capture.magnifier", "选区时显示放大镜"),
            _switch("capture.show_crosshair", "显示十字辅助线"),
            _switch("capture.show_color_picker", "放大镜显示色值"),
            _switch("capture.remember_last_region", "记住上次选区"),
            _switch("capture.remember_last_tool", "记住上次使用的标注工具"),
            _switch("capture.snap_to_edges", "选区边缘吸附"),
            _switch("capture.freeze_screen", "先冻结屏幕再显示遮罩"),
            _switch("capture.esc_cancels", "Esc 取消截图"),
            _switch("capture.show_toolbar", "选区完成后显示工具条"),
        ]),
        ("细节", [
            _slider("capture.magnifier_zoom", "放大镜倍数", 2, 20, "×"),
            _slider("capture.dim_outside", "遮罩暗度", 0, 220),
            _number("capture.crosshair_snap_px", "吸附距离", 1, 40, "px"),
            _number("capture.default_delay", "延时截图秒数", 0, 60, "秒"),
            _combo("capture.default_action", "截图后默认动作", [
                ("editor", "打开编辑器"), ("copy", "复制到剪贴板"),
                ("save", "直接保存文件"), ("pin", "贴到屏幕")]),
        ]),
    ],
    "save": [
        ("保存位置", [
            _path("save.directory", "保存目录", hint="留空则使用 ~/Pictures/SnapForge"),
            _text("save.filename_template", "文件名模板",
                  hint="可用占位符：{date} {time} {kind} {n}"),
            _switch("save.subfolder_by_date", "按日期创建子文件夹"),
        ]),
        ("格式", [
            _combo("save.format", "默认格式", [("png", "PNG（无损）"), ("jpg", "JPEG"),
                                               ("webp", "WebP")]),
            _slider("save.jpeg_quality", "JPEG 质量", 50, 100, "%"),
            _slider("save.webp_quality", "WebP 质量", 50, 100, "%"),
        ]),
        ("保存后", [
            _switch("save.copy_path_after_save", "复制文件路径"),
            _switch("save.open_folder_after_save", "打开所在文件夹"),
            _switch("save.auto_save_after_capture", "截图后自动保存"),
            _switch("save.quick_save", "快速保存（跳过确认）"),
        ]),
    ],
    "editor": [
        ("默认样式", [
            _combo("editor.default_tool", "默认工具", [
                ("rect", "矩形"), ("ellipse", "椭圆"), ("arrow", "箭头"), ("line", "直线"),
                ("pen", "画笔"), ("highlight", "荧光笔"), ("text", "文字"),
                ("number", "序号"), ("mosaic", "马赛克"), ("blur", "模糊"),
                ("redact", "色块遮挡")]),
            _slider("editor.stroke_width", "默认线宽", 1, 40, "px"),
            _slider("editor.font_size", "默认字号", 8, 96, "px"),
            _text("editor.font_family", "字体（留空跟随系统）"),
            _combo("editor.arrow_style", "箭头样式", [("solid", "实心"), ("hollow", "空心"),
                                                       ("double", "双向")]),
            _combo("editor.number_style", "序号样式", [("circle", "圆形"), ("square", "方形"),
                                                        ("plain", "纯数字")]),
            _number("editor.number_start", "序号起始值", 1, 999),
            _slider("editor.highlight_opacity", "荧光笔不透明度", 5, 100, "%"),
            _slider("editor.mosaic_block", "马赛克块大小", 3, 40, "px"),
            _slider("editor.blur_radius", "模糊强度", 2, 40, "px"),
            _switch("editor.text_outline", "文字描边"),
            _switch("editor.text_background", "文字底色"),
        ]),
        ("视图", [
            _switch("editor.show_property_bar", "显示属性条"),
            _switch("editor.show_zoom_bar", "显示缩放条"),
            _switch("editor.magnifier_in_editor", "编辑器内显示放大镜"),
            _switch("editor.checkerboard", "透明区域显示棋盘格"),
            _switch("editor.smart_select", "智能选择（点击直接选中标注）"),
        ]),
        ("保存与复制", [
            _switch("editor.auto_copy_after_edit", "编辑后自动复制"),
            _switch("editor.auto_save_after_edit", "编辑后自动保存"),
        ]),
        ("美化外框", [
            _switch("frame.enabled", "启用美化外框"),
            _number("frame.radius", "圆角", 0, 80, "px"),
            _number("frame.padding", "留白", 0, 200, "px"),
            _number("frame.shadow", "阴影扩散", 0, 120, "px"),
            _slider("frame.shadow_opacity", "阴影不透明度", 0, 100, "%"),
            _combo("frame.background", "背景类型", [("gradient", "渐变"), ("solid", "纯色"),
                                                     ("wallpaper", "壁纸")]),
            _color("frame.background_color", "纯色背景"),
            _color("frame.gradient_from", "渐变起点"),
            _color("frame.gradient_to", "渐变终点"),
            _path("frame.wallpaper_path", "壁纸图片", directory=False),
            _color("frame.border_color", "描边颜色"),
            _slider("frame.border_opacity", "描边不透明度", 0, 100, "%"),
            _number("frame.border_width", "描边宽度", 0, 20, "px"),
        ]),
        ("水印", [
            _switch("watermark.enabled", "启用水印"),
            _text("watermark.text", "水印文字"),
            _path("watermark.image_path", "水印图片", directory=False),
            _combo("watermark.position", "位置", [
                ("top-left", "左上"), ("top-right", "右上"), ("bottom-left", "左下"),
                ("bottom-right", "右下"), ("center", "居中"), ("tile", "平铺")]),
            _slider("watermark.opacity", "不透明度", 5, 100, "%"),
            _slider("watermark.font_size", "字号", 8, 96, "px"),
            _color("watermark.color", "颜色"),
            _number("watermark.margin", "边距", 0, 120, "px"),
            _switch("watermark.tile", "平铺水印"),
        ]),
    ],
    "pin": [
        ("贴图行为", [
            # 贴图恒为原图不透明：不透明度设置已按需求移除
            _slider("pin.scale", "初始缩放", 10, 400, "%"),
            _switch("pin.always_on_top", "始终置顶"),
            _switch("pin.border", "显示边框"),
            _switch("pin.shadow", "显示阴影"),
            _switch("pin.click_through", "鼠标穿透"),
            _switch("pin.group_pins", "多张贴图自动对齐"),
            _switch("pin.auto_save", "关闭贴图时存入历史"),
            _switch("pin.remember_transform", "退出后恢复贴图位置"),
        ]),
    ],
    "record": [
        ("输出", [
            _path("record.directory", "保存目录", hint="留空则使用 ~/Pictures/SnapForge/录屏"),
            _text("record.filename_template", "文件名模板"),
            _combo("record.format", "格式", [("mp4", "MP4"), ("mkv", "MKV"),
                                             ("webm", "WebM"), ("gif", "GIF 动图")]),
        ]),
        ("画质", [
            _combo("record.quality_preset", "画质档位", [
                ("text", "高清文字（录文档/代码，crf 18 · 原始尺寸）"),
                ("balanced", "平衡（默认，crf 20 · 原始尺寸）"),
                ("compact", "小体积（crf 26 · 960px，适合聊天窗口）")],
                hint="换档会覆盖下面的 CRF / 编码预设 / GIF 帧率与宽度；"
                     "要手动微调请先选好档位再改细项。GIF 宽度 0 = 保持原始尺寸，"
                     "缩小是文字发糊的第一原因。"),
            _slider("record.fps", "帧率", 5, 120, "fps"),
            _slider("record.crf", "CRF 质量（越小越清晰）", 0, 51),
            _combo("record.preset", "编码预设", [
                ("ultrafast", "ultrafast（最省 CPU）"), ("veryfast", "veryfast（推荐）"),
                ("faster", "faster"), ("medium", "medium（体积更小）"), ("slow", "slow")]),
            _slider("record.gif_fps", "GIF 帧率", 5, 30, "fps"),
            _slider("record.gif_width", "GIF 宽度（0 = 原始尺寸）", 0, 1920, "px"),
        ]),
        ("音频", [
            _combo("record.audio_source", "音源", [("none", "不录音"), ("system", "系统声音"),
                                                    ("mic", "麦克风"), ("both", "系统 + 麦克风")]),
            _text("record.audio_bitrate", "音频码率", hint="如 160k"),
        ]),
        ("录制体验", [
            _slider("record.countdown", "开始前倒计时", 0, 10, "秒"),
            _number("record.max_duration", "自动停止（0 为不限）", 0, 7200, "秒"),
            _switch("record.capture_cursor", "录制鼠标指针"),
            _switch("record.region_border", "显示选区边框"),
            _switch("record.show_control_bar", "显示浮动控制条"),
            _switch("record.minimize_on_start", "开始录制后最小化窗口"),
            _switch("record.copy_after_stop", "停止后复制到剪贴板",
                    hint="GIF 会带上动图与首帧，视频以文件形式，可直接粘贴到聊天窗口。"),
            _switch("record.copy_path_after_stop", "停止后复制文件路径"),
        ]),
    ],
    "ocr": [
        ("识别引擎", [
            _combo("ocr.backend", "后端", [
                ("auto", "自动（本地，离线）"),
                ("vlm", "多模态大模型（理解版面，输出 Markdown）"),
                ("rapidocr", "RapidOCR（本地离线）"),
                ("tesseract", "Tesseract（本地，需系统安装）")],
                hint="「自动」只会在本地引擎里挑，不会把截图发到网上。"
                     "要用大模型请显式选「多模态大模型」。"),
            _switch("ocr.output_markdown", "输出 Markdown（还原标题/列表/表格/代码块）",
                    hint="只有多模态大模型能真正理解版面；本地引擎会退回纯文本。"),
            _text("ocr.languages", "语言", hint="Tesseract 格式，如 chi_sim+eng；大模型忽略此项"),
            _text("ocr.tesseract_cmd", "tesseract 可执行文件路径"),
        ]),
        ("多模态大模型", [
            _note("截图会发送到你配置的服务商。想完全不外发，用本地 Ollama"
                  "（ollama pull qwen2.5vl:7b），数据不出本机。"),
            _combo("ocr.vlm_provider", "服务商", [
                ("openai", "OpenAI 兼容（OpenAI / DeepSeek / 通义千问 / 智谱 / Moonshot / vLLM / LM Studio）"),
                ("anthropic", "Anthropic Claude"),
                ("ollama", "Ollama（本地模型）"),
                ("custom", "自定义（OpenAI 兼容协议）")]),
            _text("ocr.vlm_base_url", "接口地址", hint="留空用该服务商的默认地址"),
            _text("ocr.vlm_model", "模型名", hint="如 gpt-4o / qwen-vl-max / claude-sonnet-4 / qwen2.5vl:7b"),
            _text("ocr.vlm_api_key", "API Key",
                  hint="建议改用环境变量 SNAPFORGE_VLM_API_KEY，避免明文保存在配置文件里"),
            _slider("ocr.vlm_max_edge", "发送前缩放到长边", 640, 4096, "px",
                    hint="大图 base64 会撞服务商请求上限，压到 1600 左右通常无损"),
            _number("ocr.vlm_timeout", "单次请求超时", 10, 600, "秒"),
            _slider("ocr.vlm_temperature", "采样温度", 0, 10, "/10",
                    hint="识别是确定性任务，保持 0；调高会让模型更「自由」，可能改写内容"),
            _switch("ocr.vlm_fallback", "大模型失败时回退到本地识别",
                    hint="网络不通/Key 失效时仍能出字，并在结果里说明是本地识别的"),
            _text("ocr.vlm_prompt", "自定义提示词", hint="留空使用内置的「还原成 Markdown」提示词"),
        ]),
        ("识别行为", [
            _switch("ocr.auto_copy", "识别后自动复制文本"),
            _switch("ocr.show_result_window", "显示识别结果窗口"),
            _switch("ocr.preprocess", "图像预处理（灰度 + 对比度增强）",
                    hint="只对本地引擎生效；大模型需要看到原图"),
            _switch("ocr.detect_layout", "保留排版换行"),
        ]),
    ],
    "history": [
        ("历史记录", [
            _switch("history.enabled", "启用历史记录"),
            _switch("history.save_files", "保存原图文件"),
            _number("history.max_items", "最多保留条数", 10, 100000),
            _number("history.keep_days", "最多保留天数（0 为不限）", 0, 3650, "天"),
            _slider("history.thumbnail_width", "缩略图宽度", 120, 640, "px"),
            _switch("history.record_pins", "记录贴图历史"),
        ]),
    ],
    # 快捷键分类由 bridge 动态填充（内容来自 HOTKEY_HANDLERS）
    "hotkeys": [],
    "advanced": [
        ("性能", [
            _switch("advanced.native_x11_capture", "使用原生 X11 抓屏（更快）"),
            _switch("advanced.single_instance", "只允许运行一个实例"),
            _number("advanced.cache_limit_mb", "缓存上限", 64, 8192, "MB"),
        ]),
        ("调试", [
            _switch("advanced.enable_global_hotkeys", "启用全局热键"),
            _combo("advanced.log_level", "日志级别", [("DEBUG", "调试"), ("INFO", "信息"),
                                                      ("WARNING", "警告"), ("ERROR", "错误")]),
            _combo("advanced.wayland_fallback", "Wayland 回退策略", [
                ("auto", "自动"), ("portal", "走 xdg-desktop-portal"), ("off", "关闭")]),
        ]),
    ],
}

#: 与 Settings 字段一一对应、但**刻意不在设置页暴露**的键
#: （内部状态、由别的入口管理、或语义上不该让用户直接改）
INTERNAL_KEYS: frozenset[str] = frozenset({
    "general.first_run_done",
    "editor.palette", "editor.last_tool_settings",
    "capture.overlay_monitor",      # 由命令行 --screen 与遮罩逻辑管理
    "record.encoder",               # 由硬件探测自动决定
    "record.audio_system_device", "record.audio_mic_device", "record.extra_args",
    "record.region_border_color",
    "advanced.telemetry",
    "pin.opacity",                  # 贴图恒为原图不透明：透明度已按需求移除
})


# --------------------------------------------------------------------------- #
# 对外接口
# --------------------------------------------------------------------------- #
def all_keys() -> set[str]:
    """规格里出现过的所有配置键（不含说明行）。"""
    keys: set[str] = set()
    for sections in SPEC.values():
        for _title, rows in sections:
            for row in rows:
                if row.get("key"):
                    keys.add(str(row["key"]))
    return keys


def row_for(key: str) -> dict | None:
    for sections in SPEC.values():
        for _title, rows in sections:
            for row in rows:
                if row.get("key") == key:
                    return row
    return None


def spec_for_qml(*, hotkeys: list[tuple[str, str, str]] | None = None) -> list[dict]:
    """把规格转成 QML 能直接吃的结构。

    ``hotkeys`` 由调用方传入 ``[(动作名, 中文说明, 当前键位)]``，动态补进快捷键页 ——
    快捷键是「动作 → 键位」的映射，形状与普通配置项不同，硬塞进同一套行类型会很别扭。
    """
    out: list[dict] = []
    for key, title, icon in CATEGORIES:
        sections = []
        for section_title, rows in SPEC.get(key, []):
            sections.append({"title": section_title, "rows": [dict(row) for row in rows]})
        if key == "hotkeys" and hotkeys:
            sections.append({
                "title": "全局快捷键",
                "rows": [{"key": f"hotkey.{action}", "label": label, "kind": "hotkey",
                          "hint": "", "value": accelerator}
                         for action, label, accelerator in hotkeys],
            })
        out.append({"key": key, "title": title, "icon": icon, "sections": sections})
    return out


def dotted_get(settings: Any, key: str) -> Any:
    """读取 ``group.field`` 形式的配置值。"""
    if not key or "." not in key:
        return None
    group, _, field = key.partition(".")
    target = getattr(settings, group, None)
    return getattr(target, field, None) if target is not None else None


def dotted_set(settings: Any, key: str, value: Any) -> bool:
    """写入 ``group.field``；键不存在时返回 False（不静默创建新属性）。"""
    if not key or "." not in key:
        return False
    group, _, field = key.partition(".")
    target = getattr(settings, group, None)
    if target is None or not hasattr(target, field):
        return False
    current = getattr(target, field)
    try:
        if isinstance(current, bool):
            value = bool(value)
        elif isinstance(current, int) and not isinstance(value, bool):
            value = int(round(float(value)))
        elif isinstance(current, float):
            value = float(value)
        elif isinstance(current, str):
            value = str(value)
    except (TypeError, ValueError):
        return False
    setattr(target, field, value)
    return True
