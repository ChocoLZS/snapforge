"""内置矢量图标集（SVG 内联，零外部资源依赖）.

为什么内联：打包体积小、任意颜色/尺寸不失真、不依赖系统图标主题（不同发行版
图标主题差异极大，会让界面观感不可控）。图标风格统一为 24×24 网格、1.7px 描边、
圆角端点 —— 与设计系统一致。
"""

from __future__ import annotations

import functools
from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (QBrush, QColor, QIcon, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap)

__all__ = ["icon", "pixmap", "svg_markup", "available", "LOGO_SVG", "draw_icon",
           "app_icon", "apply_window_icon", "ICON_SIZES"]

# --------------------------------------------------------------------------- #
# 图标定义：内联 SVG（24x24 viewBox）
# --------------------------------------------------------------------------- #
_ICONS: dict[str, str] = {
    # ---- 捕获 ----
    "region": '<path d="M3 8V5.5A2.5 2.5 0 0 1 5.5 3H8M16 3h2.5A2.5 2.5 0 0 1 21 5.5V8'
              'M21 16v2.5a2.5 2.5 0 0 1-2.5 2.5H16M8 21H5.5A2.5 2.5 0 0 1 3 18.5V16"/>'
              '<path d="M8 12h8" opacity=".55"/>',
    "fullscreen": '<rect x="2.5" y="4" width="19" height="13" rx="2"/>'
                  '<path d="M9 20h6M12 17v3"/>',
    "window": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18"/>'
              '<circle cx="6.2" cy="6.5" r=".6" fill="currentColor" stroke="none"/>',
    "delay": '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.6 1.8M9 2h6"/>',
    "repeat": '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 4v5h-5"/>',
    "scrollshot": '<rect x="7" y="2.5" width="10" height="19" rx="2"/>'
                  '<path d="M12 6.5v11M9.6 8.9 12 6.5l2.4 2.4M9.6 15.1 12 17.5l2.4-2.4"/>',
    "magic": '<path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1'
             'M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1"/><circle cx="12" cy="12" r="2.6"/>',
    # ---- 编辑器工具 ----
    "rect": '<rect x="3.5" y="5.5" width="17" height="13" rx="2"/>',
    "ellipse": '<ellipse cx="12" cy="12" rx="8.5" ry="6.5"/>',
    "arrow": '<path d="M5 19 19 5M12 5h7v7"/>',
    "line": '<path d="M4.5 19.5 19.5 4.5"/>',
    "pen": '<path d="M16.5 3.9a2.1 2.1 0 0 1 3 3L8.4 18l-4.1 1.2L5.5 15z"/>',
    "highlight": '<path d="M14.5 4.5 19.5 9.5 10 19H5v-5z"/><path d="M12 7 17 12"/>',
    "text": '<path d="M5 6.5V4.5h14v2M12 4.5V20M9 20h6"/>',
    "number": '<circle cx="12" cy="12" r="9"/><path d="M10.4 9.4 12.5 8v8"/>',
    "mosaic": '<rect x="3.5" y="3.5" width="17" height="17" rx="2"/>'
              '<path d="M3.5 9.2h17M3.5 14.8h17M9.2 3.5v17M14.8 3.5v17" opacity=".8"/>',
    "blur-brush": '<path d="M9 14 19 3a1.4 1.4 0 0 1 2 2L11 17M3 21c4-2 0-6 5-7a3 3 0 0 1 3 4c-1 3-5 3-8 3Z"/>',
    "frosted": '<path d="M12 2v20M3.3 7l17.4 10M3.3 17 20.7 7M9 4l3 3 3-3M9 20l3-3 3 3M4 10l3-1-1-3M18 18l-1-3 3-1M4 14l3 1-1 3M18 6l-1 3 3 1"/>',
    "gel": '<rect x="2" y="5" width="20" height="14" rx="7"/><path d="M6 11q1-3 5-3m3 8q3 0 4-2"/>',
    "redact": '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M5 10h14M5 12h14M5 14h14"/>',
    "spotlight": '<circle cx="12" cy="12" r="6"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2"/>',
    "blur": '<path d="M12 3.2s6 6.4 6 10.3a6 6 0 0 1-12 0C6 9.6 12 3.2 12 3.2z"/>',
    "eraser": '<path d="M8.5 20.5H20M4.3 15.7l5-5a2 2 0 0 1 2.8 0l4.3 4.3a2 2 0 0 1 0 2.8l-3 3'
              'a2 2 0 0 1-1.4.6H8.6l-4.3-4.3a2 2 0 0 1 0-2.4z"/>',
    "crop": '<path d="M6.5 2.5v15h15"/><path d="M2.5 6.5h15v15"/>',
    "rotate": '<path d="M20.5 12a8.5 8.5 0 1 1-2.5-6"/><path d="M20.5 3.5v5h-5"/>',
    "flip": '<path d="M12 3v18"/><path d="M8.5 7.5 3.5 12l5 4.5z"/><path d="M15.5 7.5 20.5 12l-5 4.5z"/>',
    "beautify": '<rect x="2.5" y="6.5" width="19" height="13" rx="2.5"/>'
                '<path d="M12 2.5v2M6 4.5l1.4 1.4M18 4.5l-1.4 1.4" opacity=".7"/>',
    "watermark": '<path d="M4 16.5 8 9l4 7.5"/><circle cx="16.5" cy="9.5" r="3.5"/>'
                 '<path d="M3 20.5h18" opacity=".6"/>',
    "sticker": '<path d="M13.5 3.5H6a2.5 2.5 0 0 0-2.5 2.5v12A2.5 2.5 0 0 0 6 20.5h12a2.5 2.5 0 0 0 2.5-2.5'
               'V10.5z"/><path d="M13.5 3.5v7h7"/>',
    "select": '<path d="M4 3.5 18.5 10l-6 1.8-2.6 5.7z"/><path d="M14 14l5 5" opacity=".7"/>',
    "move": '<path d="M12 3.5v17M3.5 12h17"/><path d="M9 6.5 12 3.5l3 3M9 17.5l3 3 3-3'
            'M6.5 9l-3 3 3 3M17.5 9l3 3-3 3"/>',
    # ---- 动作 ----
    "copy": '<rect x="8.5" y="8.5" width="12" height="12" rx="2.2"/>'
            '<path d="M15.5 5.6V5a2 2 0 0 0-2-2H5.6a2 2 0 0 0-2 2v7.9a2 2 0 0 0 2 2h.6"/>',
    "save": '<path d="M4 5.5A2 2 0 0 1 6 3.5h9.5L20.5 8.5V19a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z"'
            '/><path d="M8 3.5v6h7v-6M8 21v-6h8v6"/>',
    "download": '<path d="M12 3.5v11"/><path d="M8 11l4 3.5 4-3.5"/><path d="M4.5 17v2.5a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1V17"/>',
    "upload": '<path d="M12 20.5v-11"/><path d="M8 13l4-3.5 4 3.5"/><path d="M4.5 7V4.5a1 1 0 0 1 1-1h13a1 1 0 0 1 1 1V7"/>',
    "pin": '<path d="M9 3.5h6l-1 6.2 4 3.3H6l4-3.3z"/><path d="M12 13v7.5"/>',
    "unpin": '<path d="M9 3.5h6l-1 6.2 4 3.3H6l4-3.3z" opacity=".45"/><path d="M12 13v7.5" opacity=".45"/>'
             '<path d="M4 4l16 16"/>',
    "print": '<path d="M7 8.5V3.5h10v5"/><rect x="3.5" y="8.5" width="17" height="8" rx="2"/>'
             '<path d="M7 14h10v6.5H7z"/>',
    "close": '<path d="M18 6 6 18M6 6l12 12"/>',
    "check": '<path d="M4.5 12.5 9.5 17.5 19.5 6.5"/>',
    "undo": '<path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H8"/><path d="M8 5 4 9l4 4"/>',
    "redo": '<path d="M20 9H9.5a5.5 5.5 0 0 0 0 11H16"/><path d="M16 5l4 4-4 4"/>',
    "trash": '<path d="M4.5 6.5h15"/><path d="M9.5 6.5V4.2a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v2.3"/>'
             '<path d="M6.8 6.5 7.6 20a1.4 1.4 0 0 0 1.4 1.3h6a1.4 1.4 0 0 0 1.4-1.3l.8-13.5"/>',
    "share": '<circle cx="17.5" cy="5.5" r="2.8"/><circle cx="6.5" cy="12" r="2.8"/>'
             '<circle cx="17.5" cy="18.5" r="2.8"/><path d="M9 10.6 15 7M9 13.4l6 3.6"/>',
    "record": '<circle cx="12" cy="12" r="6.5" fill="currentColor" stroke="none"/>',
    "record-ring": '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4.2" '
                   'fill="currentColor" stroke="none"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2.4" fill="currentColor" stroke="none"/>',
    "pause": '<rect x="7.5" y="5" width="3.2" height="14" rx="1.4" fill="currentColor" stroke="none"/>'
             '<rect x="13.3" y="5" width="3.2" height="14" rx="1.4" fill="currentColor" stroke="none"/>',
    "play": '<path d="M7.5 5.2 19 12 7.5 18.8z" fill="currentColor" stroke="none"/>',
    "skip-back": '<path d="M18.5 5.5v13L8.5 12z" fill="currentColor" stroke="none"/>'
                 '<path d="M5.5 5.5v13"/>',
    "skip-forward": '<path d="M5.5 5.5v13l10-6.5z" fill="currentColor" stroke="none"/>'
                    '<path d="M18.5 5.5v13"/>',
    "merge": '<path d="M4.5 5.5v2.5a4 4 0 0 0 4 4h11"/>'
             '<path d="M16 8.5l3.5 3.5-3.5 3.5"/>'
             '<path d="M4.5 18.5V16"/>',
    "gauge": '<path d="M4 15.5a8 8 0 1 1 16 0"/>'
             '<path d="M12 15.5 15.5 9"/><path d="M3.5 19h17" opacity=".6"/>',
    "film": '<rect x="2.5" y="4.5" width="19" height="15" rx="2.5"/>'
            '<path d="M7.5 4.5v15M16.5 4.5v15M2.5 12h19M2.5 8.2h5M2.5 15.8h5M16.5 8.2h5M16.5 15.8h5" opacity=".8"/>',
    "gif": '<rect x="2.5" y="5" width="19" height="14" rx="2.5"/>'
           '<path d="M10.5 9.8H8.2A1.7 1.7 0 0 0 6.5 11.5v1a1.7 1.7 0 0 0 1.7 1.7h1.3v-2.1"/>'
           '<path d="M13 9.8v4.4"/><path d="M16 14.2v-4.4h3.2M16 12.2h2.4"/>',
    "mic": '<rect x="9" y="2.8" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0"/>'
           '<path d="M12 18v3.2"/>',
    "volume": '<path d="M4 9.5h3l4-3.5v12l-4-3.5H4z"/><path d="M14.5 9a4 4 0 0 1 0 6"/>'
              '<path d="M17.2 6.5a7.5 7.5 0 0 1 0 11"/>',
    "mute": '<path d="M4 9.5h3l4-3.5v12l-4-3.5H4z"/><path d="M15 9.5l5 5M20 9.5l-5 5"/>',
    # ---- 界面 ----
    "settings": '<circle cx="12" cy="12" r="3.2"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83'
                'l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1 1.55V21a2 2 0 1 1-4 0v-.09'
                'a1.7 1.7 0 0 0-1.1-1.55 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06'
                'a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.55-1H3a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.55-1.1'
                ' 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34H9'
                'a1.7 1.7 0 0 0 1-1.55V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1 1.55 1.7 1.7 0 0 0 1.87-.34'
                'l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87V9a1.7 1.7 0 0 0 1.55 1H21'
                'a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.55 1z"/>',
    "history": '<path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1"/><path d="M3.5 4v5h5"/>'
               '<path d="M12 7.5V12l3 2"/>',
    "folder": '<path d="M3.5 6.5a2 2 0 0 1 2-2h3.3a2 2 0 0 1 1.6.8l.9 1.2h7.2a2 2 0 0 1 2 2v9'
              'a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
    "image": '<rect x="3" y="4.5" width="18" height="15" rx="2.5"/><circle cx="8.5" cy="9.5" r="1.6"/>'
             '<path d="M3.5 17.5 8.8 12.3a1.6 1.6 0 0 1 2.3 0l6 6"/>',
    "keyboard": '<rect x="2.5" y="6" width="19" height="12" rx="2.5"/>'
                '<path d="M6.5 9.5h.01M10 9.5h.01M13.5 9.5h.01M17 9.5h.01M6.5 13h.01M17 13h.01'
                'M9.5 15.5h5" stroke-width="2"/>',
    "palette": '<circle cx="12" cy="12" r="8.8"/>'
               '<circle cx="8.6" cy="10" r="1.25" fill="currentColor" stroke="none"/>'
               '<circle cx="12" cy="7.8" r="1.25" fill="currentColor" stroke="none"/>'
               '<circle cx="15.4" cy="10" r="1.25" fill="currentColor" stroke="none"/>'
               '<circle cx="10.2" cy="15.6" r="1.25" fill="currentColor" stroke="none"/>',
    "sliders": '<path d="M5 21V14M5 10V3M12 21v-9M12 8V3M19 21v-5M19 12V3"/>'
               '<path d="M3 14h4M10 8h4M17 16h4"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/>'
            '<circle cx="12" cy="7.8" r=".9" fill="currentColor" stroke="none"/>',
    "alert": '<path d="M10.3 3.9 2.6 17.1A2 2 0 0 0 4.3 20h15.4a2 2 0 0 0 1.7-2.9L13.7 3.9'
             'a2 2 0 0 0-3.4 0z"/><path d="M12 9v4.5"/>'
             '<circle cx="12" cy="16.6" r=".9" fill="currentColor" stroke="none"/>',
    "shield": '<path d="M12 3 5 6v6c0 4.2 2.9 7.6 7 9 4.1-1.4 7-4.8 7-9V6z"/>',
    "zap": '<path d="M13.5 2.5 5 13.5h5.5L9.5 21.5 19 10h-6z"/>',
    "eye": '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/>'
           '<circle cx="12" cy="12" r="3"/>',
    "eye-off": '<path d="M10.6 6a9.6 9.6 0 0 1 1.4-.1c6 0 9.5 6.1 9.5 6.1a17 17 0 0 1-2.5 3.2'
               'M6.6 6.8A16.7 16.7 0 0 0 2.5 12S6 18.1 12 18.1c1.6 0 3-.4 4.2-1"/>'
               '<path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/><path d="M3.5 3.5l17 17"/>',
    "lock": '<rect x="4.5" y="10" width="15" height="10.5" rx="2.5"/>'
            '<path d="M8 10V7.5a4 4 0 0 1 8 0V10"/>',
    "unlock": '<rect x="4.5" y="10" width="15" height="10.5" rx="2.5"/>'
              '<path d="M8 10V7.5a4 4 0 0 1 7.5-1.9"/>',
    "layers": '<path d="M12 3 3 7.5l9 4.5 9-4.5z"/><path d="M3 12.5 12 17l9-4.5"/>'
              '<path d="M3 17 12 21.5 21 17" opacity=".6"/>',
    "grid": '<rect x="3.5" y="3.5" width="7" height="7" rx="1.6"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.6"/>'
            '<rect x="3.5" y="13.5" width="7" height="7" rx="1.6"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.6"/>',
    "clipboard": '<rect x="5" y="4.5" width="14" height="16.5" rx="2.2"/>'
                 '<path d="M9 4.5V3.8A1.3 1.3 0 0 1 10.3 2.5h3.4A1.3 1.3 0 0 1 15 3.8v.7z"/>',
    "globe": '<circle cx="12" cy="12" r="9"/><path d="M3.2 9.5h17.6M3.2 14.5h17.6"/>'
             '<path d="M12 3a15 15 0 0 1 0 18 15 15 0 0 1 0-18z"/>',
    "bell": '<path d="M18 8.5a6 6 0 1 0-12 0c0 6-2.5 7.5-2.5 7.5h17S18 14.5 18 8.5z"/>'
            '<path d="M13.7 20a2 2 0 0 1-3.4 0"/>',
    "power": '<path d="M12 3v8.5"/><path d="M6.8 6.4a8 8 0 1 0 10.4 0"/>',
    "link": '<path d="M10 13.5a4 4 0 0 0 5.7 0l2.8-2.8a4 4 0 0 0-5.7-5.7l-1.4 1.4"/>'
            '<path d="M14 10.5a4 4 0 0 0-5.7 0L5.5 13.3a4 4 0 0 0 5.7 5.7l1.4-1.4"/>',
    "external": '<path d="M14 4.5h5.5V10"/><path d="M19.5 4.5 11 13"/>'
                '<path d="M17.5 14v4.5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2h4.5"/>',
    "zoom-in": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5 21 21"/>'
               '<path d="M10.5 7.8v5.4M7.8 10.5h5.4"/>',
    "zoom-out": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5 21 21"/><path d="M7.8 10.5h5.4"/>',
    "fit": '<path d="M4 9V4.5h4.5M20 9V4.5h-4.5M4 15v4.5h4.5M20 15v4.5h-4.5"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "chevron-down": '<path d="M6 9.5 12 15.5 18 9.5"/>',
    "chevron-up": '<path d="M6 14.5 12 8.5 18 14.5"/>',
    "chevron-left": '<path d="M14.5 6 8.5 12l6 6"/>',
    "chevron-right": '<path d="M9.5 6l6 6-6 6"/>',
    "more": '<circle cx="5.5" cy="12" r="1.4" fill="currentColor" stroke="none"/>'
            '<circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none"/>'
            '<circle cx="18.5" cy="12" r="1.4" fill="currentColor" stroke="none"/>',
    "sun": '<circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2'
           'M5.2 5.2l1.6 1.6M17.2 17.2l1.6 1.6M18.8 5.2l-1.6 1.6M6.8 17.2l-1.6 1.6"/>',
    "moon": '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/>',
    "star": '<path d="m12 3.5 2.6 5.4 5.9.8-4.3 4.1 1 5.9-5.2-2.8-5.2 2.8 1-5.9L3.5 9.7l5.9-.8z"/>',
    "opacity": '<circle cx="12" cy="12" r="9"/>'
               '<path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor" stroke="none"/>',
    "font": '<path d="M4 20 10.5 4h3L20 20"/><path d="M7 14.5h10"/>',
    "stroke": '<path d="M4 7h16" stroke-width="1.2"/><path d="M4 12h16" stroke-width="2.4"/>'
              '<path d="M4 17.5h16" stroke-width="3.6"/>',
    "shadow": '<rect x="8" y="8" width="13" height="13" rx="2.4" opacity=".45"/>'
              '<rect x="3" y="3" width="13" height="13" rx="2.4"/>',
    "round": '<path d="M4 12A8 8 0 0 1 12 4h8v8a8 8 0 0 1-8 8H4z"/>',
    "border": '<rect x="3.5" y="3.5" width="17" height="17" rx="4"/>'
              '<rect x="7.5" y="7.5" width="9" height="9" rx="2" opacity=".5"/>',
    "gradient": '<rect x="3.5" y="3.5" width="17" height="17" rx="3"/>'
                '<path d="M3.5 17 20.5 7v10a3 3 0 0 1-3 3z" fill="currentColor" stroke="none" opacity=".75"/>',
    "scan-text": '<path d="M3 8V5.5A2.5 2.5 0 0 1 5.5 3H8M16 3h2.5A2.5 2.5 0 0 1 21 5.5V8'
                 'M21 16v2.5a2.5 2.5 0 0 1-2.5 2.5H16M8 21H5.5A2.5 2.5 0 0 1 3 18.5V16"/>'
                 '<path d="M7 9h10M7 12.5h10M7 16h6"/>',
    "hand": '<path d="M8 11.5V5.8a1.6 1.6 0 0 1 3.2 0v5.2"/>'
            '<path d="M11.2 10.5V4.8a1.6 1.6 0 0 1 3.2 0v5.7"/>'
            '<path d="M14.4 11V6.8a1.6 1.6 0 0 1 3.2 0V14a7 7 0 0 1-7 7h-.6a6 6 0 0 1-4.6-2.2'
            'L4 15.6a1.7 1.7 0 0 1 2.4-2.4L8 15"/>',
    "cursor": '<path d="M5 3.5 18 10.5l-5.6 1.6L10.5 18z" fill="currentColor" stroke="none"/>',
    "refresh": '<path d="M20.5 12a8.5 8.5 0 1 1-2.5-6"/><path d="M20.5 3.5v5h-5"/>',
    "help": '<circle cx="12" cy="12" r="9"/><path d="M9.6 9.4a2.5 2.5 0 1 1 3.4 2.3c-.7.3-1 .9-1 1.6v.4"/>'
            '<circle cx="12" cy="17" r=".9" fill="currentColor" stroke="none"/>',
    "flag": '<path d="M5 21V4"/><path d="M5 4.5h11l-1.5 4 1.5 4H5z"/>',
    "tag": '<path d="M11.6 3.5H20v8.4l-8.6 8.6a1.6 1.6 0 0 1-2.3 0L4 15.4a1.6 1.6 0 0 1 0-2.3z"/>'
           '<circle cx="16.2" cy="7.8" r="1.3" fill="currentColor" stroke="none"/>',
    "resize": '<path d="M9 3.5H5.5A2 2 0 0 0 3.5 5.5V9M15 3.5h3.5a2 2 0 0 1 2 2V9'
              'M15 20.5h3.5a2 2 0 0 0 2-2V15M9 20.5H5.5a2 2 0 0 1-2-2V15"/>',
    "crosshair": '<circle cx="12" cy="12" r="8"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/>',
    "monitor": '<rect x="2.5" y="4" width="19" height="13" rx="2"/><path d="M9 20h6M12 17v3"/>',
    "speed": '<path d="M12 20a8 8 0 1 1 8-8"/><path d="M12 12l4.2-3.2"/><circle cx="12" cy="12" r="1.4" '
             'fill="currentColor" stroke="none"/>',
    "timer": '<circle cx="12" cy="13" r="7.5"/><path d="M12 13V9M9.5 2.5h5"/>',
    "fast-forward": '<path d="M3.5 5.5 11 12l-7.5 6.5zM12.5 5.5 20 12l-7.5 6.5z"/>',
    "chip": '<rect x="7" y="7" width="10" height="10" rx="2"/>'
            '<path d="M10.5 3.5v3.5M13.5 3.5v3.5M10.5 17v3.5M13.5 17v3.5M3.5 10.5h3.5M3.5 13.5h3.5'
            'M17 10.5h3.5M17 13.5h3.5"/>',
}

# 同一套实心星标用于 QML 和 QWidget，深色轮廓保证浅色背景下也清晰。
for _name, _fill in (("star-white", "#FFFFFF"), ("star-yellow", "#FFD60A")):
    _ICONS[_name] = (
        f'<g fill="{_fill}" stroke="#423610" stroke-opacity="0.65" stroke-width="1.2">'
        + _ICONS["star"] + "</g>"
    )

LOGO_SVG = """本项目的应用图标（同时也是托盘 / 任务栏 / .desktop 的图标）。

设计含义：圆角方块 + 四角取景框（截图）+ 中央四角火花（"闪"）+ 琥珀色斜划笔触
（标注动作，"构"）。三色体系与界面主题一致：强调蓝 #0A84FF、暖白、琥珀 #FFC24B。
权威源文件是 packaging/snapforge.svg；改图标请先改那里，再同步回本常量（两者必须一致）。

<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" width="48" height="48" role="img" aria-label="SnapForge">
  <title>SnapForge 闪构</title>
  <defs>
    <linearGradient id="sf-bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#4FB0FF"/>
      <stop offset="0.52" stop-color="#0A84FF"/>
      <stop offset="1" stop-color="#0B54B8"/>
    </linearGradient>
    <linearGradient id="sf-gloss" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#FFFFFF" stop-opacity="0.34"/>
      <stop offset="0.55" stop-color="#FFFFFF" stop-opacity="0.06"/>
      <stop offset="1" stop-color="#FFFFFF" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="sf-spark" x1="0.5" y1="0" x2="0.5" y2="1">
      <stop offset="0" stop-color="#FFFFFF"/>
      <stop offset="1" stop-color="#CFE6FF"/>
    </linearGradient>
  </defs>
  <rect x="1.5" y="1.5" width="45" height="45" rx="12.5" fill="url(#sf-bg)"/>
  <rect x="1.5" y="1.5" width="45" height="45" rx="12.5" fill="url(#sf-gloss)"/>
  <g fill="none" stroke="#FFFFFF" stroke-opacity="0.92" stroke-width="2.6"
     stroke-linecap="round" stroke-linejoin="round">
    <path d="M16.4 8.2H13.2C10.4 8.2 8.2 10.4 8.2 13.2V16.4"/>
    <path d="M31.6 8.2H34.8C37.6 8.2 39.8 10.4 39.8 13.2V16.4"/>
    <path d="M8.2 31.6V34.8C8.2 37.6 10.4 39.8 13.2 39.8H16.4"/>
    <path d="M39.8 31.6V34.8C39.8 37.6 37.6 39.8 34.8 39.8H31.6"/>
  </g>
  <path d="M24 12.6C25.5 19.1 28.9 22.5 35.4 24 28.9 25.5 25.5 28.9 24 35.4 22.5 28.9 19.1 25.5 12.6 24 19.1 22.5 22.5 19.1 24 12.6Z"
        fill="url(#sf-spark)"/>
  <path d="M24 19.4C24.6 22 26 23.4 28.6 24 26 24.6 24.6 26 24 28.6 23.4 26 22 24.6 19.4 24 22 23.4 23.4 22 24 19.4Z"
        fill="#FFFFFF"/>
  <path d="M30.9 35.4L38.2 28.1" fill="none" stroke="#FFC24B" stroke-width="3.4"
        stroke-linecap="round"/>
</svg>
"""


def svg_markup(name: str, color: str = "#F2F2F7", size: int = 24, stroke: float = 1.7) -> str:
    """生成一个可直接交给 QSvgRenderer 的 SVG 文本。"""
    inner = _ICONS.get(name)
    if inner is None:
        inner = _ICONS["help"]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="{size}" height="{size}" '
        f'fill="none" stroke="{color}" stroke-width="{stroke}" stroke-linecap="round" '
        f'stroke-linejoin="round" color="{color}">{inner}</svg>'
    )


def available() -> list[str]:
    return sorted(_ICONS)


@functools.lru_cache(maxsize=512)
def pixmap(name: str, color: str = "#F2F2F7", size: int = 20, dpr: float = 1.0,
           stroke: float = 1.7) -> QPixmap:
    """渲染图标为 QPixmap（带 devicePixelRatio，Retina/HiDPI 下依然锐利）。"""
    physical = max(1, int(round(size * max(1.0, dpr))))
    result = QPixmap(physical, physical)
    result.fill(Qt.GlobalColor.transparent)
    try:
        from PySide6.QtSvg import QSvgRenderer

        renderer = QSvgRenderer(QByteArray(svg_markup(name, color, physical, stroke).encode()))
        painter = QPainter(result)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter, QRectF(0, 0, physical, physical))
        painter.end()
    except ImportError:  # pragma: no cover - QtSvg 缺失时降级为纯色方块
        painter = QPainter(result)
        painter.fillRect(result.rect(), QColor(color))
        painter.end()
    result.setDevicePixelRatio(max(1.0, dpr))
    return result


@functools.lru_cache(maxsize=512)
def icon(name: str, color: str = "#F2F2F7", size: int = 20, stroke: float = 1.7) -> QIcon:
    """获取 QIcon（自动适配 HiDPI）。"""
    dpr = 1.0
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            screen = app.primaryScreen()
            if screen is not None:
                dpr = float(screen.devicePixelRatio() or 1.0)
    except Exception:  # noqa: BLE001
        dpr = 1.0
    result = QIcon()
    for scale in {1.0, dpr, 2.0}:
        result.addPixmap(pixmap(name, color, size, scale, stroke))
    return result


def draw_icon(painter: QPainter, name: str, rect: QRectF, color: str = "#F2F2F7",
              stroke: float = 1.7) -> None:
    """直接把图标画到任意 QPainter 上（截图覆盖层需要精确控制）。"""
    try:
        from PySide6.QtSvg import QSvgRenderer

        renderer = QSvgRenderer(QByteArray(svg_markup(name, color, 24, stroke).encode()))
        renderer.render(painter, rect)
    except ImportError:  # pragma: no cover
        painter.fillRect(rect, QColor(color))


#: 尺寸阶梯（应用图标统一用这一套，.desktop/主题/窗口都一致）
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)

#: 随包分发的预渲染 PNG 目录
RESOURCE_DIR = Path(__file__).resolve().parent.parent / "resources" / "icons"


def _draw_logo_fallback(size: int) -> QPixmap:
    """最后的兜底：不依赖任何 SVG 支持，直接用 QPainter 画出图标的关键特征。

    对应 trainerforge-3d 的做法 —— 程序化绘制永远可用，不会因为缺 Qt SVG 插件而白图标。
    """
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    unit = size / 48.0
    # 圆角底
    gradient = QLinearGradient(0, 0, size, size)
    gradient.setColorAt(0.0, QColor("#4FB0FF"))
    gradient.setColorAt(0.52, QColor("#0A84FF"))
    gradient.setColorAt(1.0, QColor("#0B54B8"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(gradient))
    painter.drawRoundedRect(QRectF(1.5 * unit, 1.5 * unit, 45 * unit, 45 * unit),
                            12.5 * unit, 12.5 * unit)
    # 取景框四角
    pen = QPen(QColor(255, 255, 255, 235))
    pen.setWidthF(max(1.0, 2.6 * unit))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    corner = 8.2 * unit
    inner = 16.4 * unit
    length = 8.2 * unit
    far = 39.8 * unit
    painter.drawLine(QPointF(inner, corner), QPointF(corner, corner))
    painter.drawLine(QPointF(corner, corner), QPointF(corner, inner))
    painter.drawLine(QPointF(far - (inner - corner), corner), QPointF(far, corner))
    painter.drawLine(QPointF(far, corner), QPointF(far, inner))
    painter.drawLine(QPointF(corner, far - (inner - corner)), QPointF(corner, far))
    painter.drawLine(QPointF(corner, far), QPointF(inner, far))
    painter.drawLine(QPointF(far - (inner - corner), far), QPointF(far, far))
    painter.drawLine(QPointF(far, far - (inner - corner)), QPointF(far, far))
    # 火花（四角星）
    center = size / 2.0
    spark = QPainterPath()
    radius = 11.4 * unit
    waist = 4.6 * unit
    spark.moveTo(center, center - radius)
    spark.quadTo(center + waist, center - waist, center + radius, center)
    spark.quadTo(center + waist, center + waist, center, center + radius)
    spark.quadTo(center - waist, center + waist, center - radius, center)
    spark.quadTo(center - waist, center - waist, center, center - radius)
    painter.setBrush(QBrush(QColor("#FFFFFF")))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawPath(spark)
    # 琥珀色标注笔触
    pen = QPen(QColor("#FFC24B"))
    pen.setWidthF(max(1.0, 3.4 * unit))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawLine(QPointF(30.9 * unit, 35.4 * unit), QPointF(38.2 * unit, 28.1 * unit))
    painter.end()
    return pixmap


def _render_logo_svg(size: int) -> QPixmap:
    """从内联 SVG 渲染（需要 Qt SVG 插件；不可用时返回空 pixmap）。"""
    try:
        from PySide6.QtSvg import QSvgRenderer

        target = QPixmap(size, size)
        target.fill(Qt.GlobalColor.transparent)
        renderer = QSvgRenderer(QByteArray(LOGO_SVG.encode()))
        if not renderer.isValid():
            return QPixmap()
        painter = QPainter(target)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        return target
    except Exception:  # noqa: BLE001 - 缺 QtSvg 也不该让程序起不来
        return QPixmap()


@functools.lru_cache(maxsize=1)
def app_icon() -> QIcon:
    """程序图标（任务栏 / 窗口 / 托盘 / .desktop 共用）。

    三级来源，逐级兜底，保证任何环境都有图标：
    1. 随包分发的预渲染 PNG（``resources/icons/app-<size>.png``，最快且无插件依赖）；
    2. 从内联 LOGO_SVG 现场渲染（需要 Qt SVG 插件）；
    3. QPainter 程序化绘制（永远可用，对应 trainerforge-3d 的做法）。
    """
    result = QIcon()
    for size in ICON_SIZES:
        pixmap = QPixmap()
        packaged = RESOURCE_DIR / f"app-{size}.png"
        if packaged.exists():
            pixmap = QPixmap(str(packaged))
        if pixmap.isNull():
            pixmap = _render_logo_svg(size)
        if pixmap.isNull():
            pixmap = _draw_logo_fallback(size)
        if not pixmap.isNull():
            result.addPixmap(pixmap)
    return result


def apply_window_icon(window) -> None:  # type: ignore[no-untyped-def]
    """给任意顶层窗口设置图标。

    X11 下任务栏读的是窗口自身的 ``_NET_WM_ICON``：只在 QApplication 上设一次，
    某些窗口管理器仍会显示默认图标；对每个顶层窗口显式设置最稳。
    """
    try:
        window.setWindowIcon(app_icon())
    except Exception:  # noqa: BLE001 - 图标失败绝不能影响窗口创建
        pass


def icon_size(size: int) -> QSize:
    return QSize(size, size)
