#!/usr/bin/env python3
"""从 ``design/tokens/*.json`` 生成 QML 主题单例 ``snapforge/ui/qml/Theme.qml``.

**为什么必须生成而不是手写**：令牌是设计规范的唯一真相源（``docs/09-视觉设计规范v2.md``
§0.3 明确要求）。Python 侧已经有 ``tools/gen_theme_tokens.py`` 生成 ``_tokens.py``；
如果 QML 侧再手抄一份颜色常量，两边就会漂移 —— 这是设计系统最常见的死法。

命名规则：JSON 里的路径 ``surface.base`` → QML 属性 ``surfaceBase``；
``accent.solid-hover`` → ``accentSolidHover``。扁平命名让 QML 里能自动补全。

颜色转换：JSON 用 CSS 的 ``rgba(r, g, b, a)``，QML 的 ``color`` 类型不认这个写法，
但认 ``#AARRGGBB``（alpha 在最前），所以这里做一次转换。

用法::

    python3 tools/gen_qml_tokens.py            # 写入 Theme.qml
    python3 tools/gen_qml_tokens.py --check    # 只校验是否同步（CI 用）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN_DIR = ROOT / "design" / "tokens"
OUTPUT = ROOT / "snapforge" / "ui" / "qml" / "Theme.qml"

TOKEN_FILES = ("dark.json", "light.json", "geometry.json", "motion.json", "typography.json")

_RGBA = re.compile(
    r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?\)")


def to_qml_color(value: str) -> str:
    """把 CSS 颜色转成 QML ``color`` 认的写法。

    QML 的 ``color`` 支持 ``#RGB`` / ``#RRGGBB`` / ``#AARRGGBB`` 与具名色，
    但**不支持** ``rgba(...)`` —— 直接塞进去会在运行期静默变成黑色，
    所以必须在这里转换（alpha 放最前面）。
    """
    text = value.strip()
    match = _RGBA.fullmatch(text)
    if match:
        red, green, blue, alpha = match.groups()
        a = int(round(float(alpha if alpha is not None else 1.0) * 255))
        return f"#{a:02X}{int(red):02X}{int(green):02X}{int(blue):02X}"
    if text.startswith("#"):
        return text.upper()
    return text


def camel(*parts: str) -> str:
    """``surface``, ``base`` → ``surfaceBase``；``on-material-primary`` → ``onMaterialPrimary``。"""
    words: list[str] = []
    for part in parts:
        words.extend(word for word in re.split(r"[-_\s]+", part) if word)
    if not words:
        return ""
    head, *tail = words
    return head[:1].lower() + head[1:] + "".join(w[:1].upper() + w[1:] for w in tail)


def flatten(node, prefix: tuple[str, ...] = ()):  # noqa: ANN001, ANN201
    """把嵌套 JSON 拍平成 ``(属性名, 值)``，跳过 ``_doc`` 之类的说明字段。"""
    out: list[tuple[str, object]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key.startswith("_") or key in ("meta", "$schema", "usageRules",
                                              "fontStackNotes", "cjkRules",
                                              "tabularNumerals", "lineHeight",
                                              "animation", "reducedMotionKeep",
                                              "responsive", "componentMetrics",
                                              "palette", "neutral", "guarantee"):
                continue
            out.extend(flatten(value, prefix + (key,)))
    elif isinstance(node, (int, float, str, bool)):
        name = camel(*prefix)
        if name:
            out.append((name, node))
    return out


def build() -> str:
    dark = json.loads((TOKEN_DIR / "dark.json").read_text(encoding="utf-8"))
    light = json.loads((TOKEN_DIR / "light.json").read_text(encoding="utf-8"))
    geometry = json.loads((TOKEN_DIR / "geometry.json").read_text(encoding="utf-8"))
    motion = json.loads((TOKEN_DIR / "motion.json").read_text(encoding="utf-8"))
    typography = json.loads((TOKEN_DIR / "typography.json").read_text(encoding="utf-8"))

    digest = hashlib.sha256()
    for name in TOKEN_FILES:
        digest.update((TOKEN_DIR / name).read_bytes())
    stamp = digest.hexdigest()[:16]

    lines: list[str] = [
        "// 本文件由 tools/gen_qml_tokens.py 自动生成，请勿手改。",
        "// 真相源：design/tokens/*.json（docs/09-视觉设计规范v2.md §0.3）",
        f"// tokens-sha256: {stamp}",
        "//",
        "// 重新生成：python3 tools/gen_qml_tokens.py",
        "",
        "pragma Singleton",
        "import QtQuick",
        "",
        "QtObject {",
    ]

    def emit(title: str, pairs: list[tuple[str, object]], indent: str = "    ") -> None:
        lines.append(f"{indent}// ---- {title} ----")
        for name, value in pairs:
            if isinstance(value, bool):
                continue
            if isinstance(value, str):
                if value.startswith("#") or value.startswith("rgb"):
                    lines.append(f'{indent}readonly property color {name}: '
                                 f'"{to_qml_color(value)}"')
                else:
                    escaped = value.replace('"', '\\"')
                    lines.append(f'{indent}readonly property string {name}: "{escaped}"')
            elif isinstance(value, int):
                lines.append(f"{indent}readonly property int {name}: {value}")
            else:
                lines.append(f"{indent}readonly property real {name}: {value}")
        lines.append("")

    def dedup(pairs: list[tuple[str, object]]) -> list[tuple[str, object]]:
        seen: dict[str, object] = {}
        for name, value in pairs:
            seen.setdefault(name, value)
        return sorted(seen.items())

    # 颜色令牌**不能**按主题各生成一份 —— 同名属性在同一个 QML 对象里重复定义会
    # 直接报错，而且运行期也没法换主题。做法是一个属性 + isDark 三元绑定：
    # 既保持单一属性名（能自动补全），又能运行期切换。
    dark_pairs = dict(flatten(dark))
    light_pairs = dict(flatten(light))
    lines.append("    //: 运行期切换主题；所有颜色令牌都是对它的三元绑定")
    lines.append("    property bool isDark: true")
    lines.append("")
    lines.append("    // ---- 颜色令牌（design/tokens/dark.json + light.json）----")
    for name in sorted(set(dark_pairs) | set(light_pairs)):
        d = dark_pairs.get(name, light_pairs.get(name))
        l = light_pairs.get(name, dark_pairs.get(name))
        if isinstance(d, bool) or isinstance(l, bool):
            continue
        if isinstance(d, str) and (d.startswith("#") or d.startswith("rgb")):
            lines.append(f'    readonly property color {name}: '
                         f'isDark ? "{to_qml_color(d)}" : "{to_qml_color(l)}"')
        elif isinstance(d, (int, float)):
            kind = "int" if isinstance(d, int) and isinstance(l, int) else "real"
            lines.append(f"    readonly property {kind} {name}: isDark ? {d} : {l}")
        else:
            escaped_d = str(d).replace('"', '\\"')
            escaped_l = str(l).replace('"', '\\"')
            lines.append(f'    readonly property string {name}: '
                         f'isDark ? "{escaped_d}" : "{escaped_l}"')
    lines.append("")

    # 几何：只取间距 / 圆角 / 描边 / 图标，组件度量按需挑
    geo = {
        "spacing": geometry.get("spacing", {}),
        "radius": geometry.get("radius", {}),
        "border": geometry.get("border", {}),
        "icons": geometry.get("icons", {}),
        "elevation": geometry.get("elevation", {}),
    }
    emit("几何 design/tokens/geometry.json", dedup(flatten(geo)))

    # 动效时长：duration 里是 {ms, curve} 结构，取 ms
    durations = []
    for key, spec in (motion.get("duration") or {}).items():
        if isinstance(spec, dict):
            for field, value in spec.items():
                if isinstance(value, (int, float)):
                    durations.append((camel("duration", key, field), value))
        elif isinstance(spec, (int, float)):
            durations.append((camel("duration", key), spec))
    emit("动效时长 design/tokens/motion.json", dedup(durations))

    # 字体：字号阶梯。字段名以 JSON 为准（key / px / linePx / weight / letterSpacingEm）——
    # 生成器**必须**跟着真相源走，不能假设一套自己觉得顺手的名字，
    # 否则会静默生成 0 条令牌（这里踩过一次）。
    scale = []
    for item in typography.get("scale", []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or item.get("token") or item.get("name") or "")
        if not key:
            continue
        for field, alias in (("px", "Px"), ("linePx", "LinePx"),
                             ("weight", "Weight"), ("letterSpacingEm", "LetterSpacing")):
            value = item.get(field)
            if isinstance(value, (int, float)):
                scale.append((camel("type", key) + alias, value))
    emit("排版 design/tokens/typography.json", dedup(scale))

    # 字体族：fontStack 里挑一个能用的中文字体链
    stack = typography.get("fontStack") or {}
    families = []
    for key, value in stack.items():
        if isinstance(value, list) and value:
            families.append((camel("font", key), ", ".join(str(v) for v in value)))
        elif isinstance(value, str):
            families.append((camel("font", key), value))
    if families:
        emit("字体栈 design/tokens/typography.json", families)

    lines.append("}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 QML 主题单例")
    parser.add_argument("--check", action="store_true", help="只校验生成物是否与 JSON 同步")
    args = parser.parse_args()

    content = build()
    if args.check:
        if not OUTPUT.exists():
            print(f"缺少 {OUTPUT.relative_to(ROOT)}，请先运行 tools/gen_qml_tokens.py")
            return 1
        if OUTPUT.read_text(encoding="utf-8") != content:
            print(f"{OUTPUT.relative_to(ROOT)} 与 design/tokens/*.json 不同步")
            return 1
        print(f"{OUTPUT.relative_to(ROOT)} 已同步")
        return 0

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(content, encoding="utf-8")
    count = sum(1 for line in content.splitlines() if "readonly property" in line)
    print(f"已生成 {OUTPUT.relative_to(ROOT)}：{count} 条令牌，{len(content.splitlines())} 行")
    return 0


if __name__ == "__main__":
    sys.exit(main())
