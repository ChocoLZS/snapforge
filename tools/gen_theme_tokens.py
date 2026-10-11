#!/usr/bin/env python3.13
"""把 ``design/tokens/*.json`` 生成为 ``snapforge/ui/_tokens.py``（构建期，非运行期）。

为什么要有这个生成器
--------------------
``docs/09-视觉设计规范v2.md`` §0.3 要求"所有颜色 / 圆角 / 时长必须来自
``design/tokens/*.json``"。但 ``design/`` **不随 .deb / AppImage / wheel 发布**，
所以运行期不能去读 JSON —— 否则装完就崩。

因此：JSON 是唯一真相源，生成器在**构建期**把它编译成纯 Python 字面量模块，
提交进仓库。运行期 ``theme.py`` 只 ``import`` 生成物，零 JSON、零文件 IO。

生成物必须可复现
----------------
* 键序保持 JSON 文档顺序（同一份输入 → 同一份输出）；
* 浮点用 ``repr()``，字符串用 ``json.dumps(ensure_ascii=False)``，全部确定性；
* 文件头写入每个源文件的 SHA-256，令牌改了但没重新生成时一眼可见；
* ``--check`` 只校验不写盘，供 CI 守卫使用（``tests/test_theme_tokens.py``
  也会在临时目录重新生成一次并逐字节比对）。

用法::

    python3 tools/gen_theme_tokens.py            # 生成 / 更新 _tokens.py
    python3 tools/gen_theme_tokens.py --check     # 校验是否已同步（不一致退出码 1）
    python3 tools/gen_theme_tokens.py --output /tmp/_tokens.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

#: 仓库根目录（``tools/`` 的上一级）
ROOT = Path(__file__).resolve().parents[1]
#: 令牌 JSON 目录
TOKEN_DIR = ROOT / "design" / "tokens"
#: 生成物路径
OUTPUT = ROOT / "snapforge" / "ui" / "_tokens.py"

#: 参与生成的文件（顺序固定 → 输出确定）
SOURCES: tuple[str, ...] = ("annotation", "dark", "geometry", "light", "motion", "typography")

#: 令牌组常量名：``<NAME>_TOKENS``
_CONST_NAMES = {
    "annotation": "ANNOTATION_TOKENS",
    "dark": "DARK_TOKENS",
    "geometry": "GEOMETRY_TOKENS",
    "light": "LIGHT_TOKENS",
    "motion": "MOTION_TOKENS",
    "typography": "TYPOGRAPHY_TOKENS",
}

#: 单行渲染的最大宽度（超过则折行；纯字符数，确定性）
_INLINE_LIMIT = 96


# --------------------------------------------------------------------------- #
# 读取与渲染
# --------------------------------------------------------------------------- #
def load_raw(name: str, token_dir: Path = TOKEN_DIR) -> dict[str, Any]:
    """读取单个令牌 JSON（UTF-8，保留键序）。"""
    path = token_dir / f"{name}.json"
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} 顶层必须是对象")
    return data


def sha256_of(name: str, token_dir: Path = TOKEN_DIR) -> str:
    """源文件内容的 SHA-256（用于生成物头部与漂移检测）。"""
    return hashlib.sha256((token_dir / f"{name}.json").read_bytes()).hexdigest()


def _scalar(value: Any) -> str:
    """把标量渲染成 Python 字面量。"""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, float)):
        return repr(value)
    raise TypeError(f"不支持的标量类型：{type(value)!r}")


def _all_scalars(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and all(
        isinstance(item, (str, int, float, bool)) for item in value
    )


def render(value: Any, indent: int = 0) -> str:
    """把 JSON 值渲染成确定性的 Python 字面量（4 空格缩进）。"""
    pad = " " * indent
    if isinstance(value, dict):
        if not value:
            return "{}"
        # 全部是标量且不太长 → 单行，便于与 JSON 原文件对照
        if all(isinstance(v, (str, int, float, bool)) for v in value.values()):
            inline = "{" + ", ".join(f"{_scalar(k)}: {_scalar(v)}" for k, v in value.items()) + "}"
            if len(inline) + indent <= _INLINE_LIMIT:
                return inline
        inner = " " * (indent + 4)
        lines = ["{"]
        for key, item in value.items():
            lines.append(f"{inner}{_scalar(key)}: {render(item, indent + 4)},")
        lines.append(f"{pad}}}")
        return "\n".join(lines)
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        if _all_scalars(value):
            return "[" + ", ".join(_scalar(item) for item in value) + "]"
        inner = " " * (indent + 4)
        lines = ["["]
        for item in value:
            lines.append(f"{inner}{render(item, indent + 4)},")
        lines.append(f"{pad}]")
        return "\n".join(lines)
    return _scalar(value)


def generate_source(token_dir: Path = TOKEN_DIR) -> str:
    """生成 ``_tokens.py`` 的完整文本（纯函数：同样的输入 → 同样的字节）。"""
    raw = {name: load_raw(name, token_dir) for name in SOURCES}
    hashes = {name: sha256_of(name, token_dir) for name in SOURCES}
    schema = str(raw["dark"].get("$schema", ""))

    out: list[str] = []
    out.append('"""SnapForge 设计令牌 —— **自动生成，请勿手改**。')
    out.append("")
    out.append("由 ``tools/gen_theme_tokens.py`` 从 ``design/tokens/*.json`` 编译而来；")
    out.append("``design/`` 不随 .deb / AppImage / wheel 发布，所以运行期只读本模块，")
    out.append("对 JSON 与 ``design/`` 目录**零依赖**。")
    out.append("")
    out.append("重新生成 / 校验::")
    out.append("")
    out.append("    python3 tools/gen_theme_tokens.py           # 覆盖本文件")
    out.append("    python3 tools/gen_theme_tokens.py --check    # CI：不一致则退出码 1")
    out.append("")
    out.append("源文件 SHA-256（对不上说明 JSON 已改但没重新生成）:")
    for name in SOURCES:
        out.append(f"    {name}.json  {hashes[name]}")
    out.append('"""')
    out.append("")
    out.append("from __future__ import annotations")
    out.append("")
    out.append("from typing import Any")
    out.append("")
    out.append(f"SCHEMA: str = {_scalar(schema)}")
    out.append("")
    out.append("#: 每个令牌文件的来源与内容哈希")
    out.append("FILES: dict[str, dict[str, str]] = {")
    for name in SOURCES:
        out.append(f"    {_scalar(name)}: {{{_scalar('file')}: {_scalar(name + '.json')}, "
                   f"{_scalar('sha256')}: {_scalar(hashes[name])}}},")
    out.append("}")
    out.append("")
    for name in SOURCES:
        const = _CONST_NAMES[name]
        out.append(f"# --------------------------------------------------------------------------- #")
        out.append(f"# {name}.json")
        out.append(f"# --------------------------------------------------------------------------- #")
        out.append(f"{const}: dict[str, Any] = {render(raw[name])}")
        out.append("")
    out.append("#: 全部令牌（按文件名索引），便于工具遍历")
    out.append("TOKENS: dict[str, dict[str, Any]] = {")
    for name in SOURCES:
        out.append(f"    {_scalar(name)}: {_CONST_NAMES[name]},")
    out.append("}")
    out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 design/tokens/*.json 生成 snapforge/ui/_tokens.py")
    parser.add_argument("--check", action="store_true",
                        help="只校验生成物是否与 JSON 同步（不写盘）")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="输出路径")
    parser.add_argument("--token-dir", type=Path, default=TOKEN_DIR, help="令牌 JSON 目录")
    args = parser.parse_args(argv)

    if not args.token_dir.is_dir():
        print(f"[gen_theme_tokens] 找不到令牌目录：{args.token_dir}", file=sys.stderr)
        return 2

    text = generate_source(args.token_dir)
    target: Path = args.output

    if args.check:
        try:
            current = target.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"[gen_theme_tokens] 无法读取 {target}：{exc}", file=sys.stderr)
            return 2
        if current != text:
            print(f"[gen_theme_tokens] {target} 与 design/tokens/*.json 不同步，"
                  f"请运行 python3 tools/gen_theme_tokens.py", file=sys.stderr)
            return 1
        print(f"[gen_theme_tokens] 已同步：{target}")
        return 0

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    print(f"[gen_theme_tokens] 已写入 {target}（{len(text.splitlines())} 行）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
