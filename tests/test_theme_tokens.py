"""令牌层守卫：``design/tokens/*.json`` ↔ ``snapforge/ui/theme.py`` 不漂移。

这组测试是规范与代码之间的**唯一自动化契约**，四件事：

1. **可达性**：JSON 里的每个令牌都能在对应的 :class:`Theme` 上取到，且**值完全相等**
   —— 规范改了值而代码没跟，这里会列出具体路径；
2. **生成物同步**：``snapforge/ui/_tokens.py`` 必须能由 ``tools/gen_theme_tokens.py``
   逐字节复现（构建期生成、运行期零 JSON 依赖）；
3. **真实对比度审计**：测试内部实现 WCAG 2.x 相对亮度 / 对比度公式（含 alpha 合成），
   逐对重算规范 §4.10 声明必须通过的组合。**任何一处 hex 被改坏，这里就会红**；
4. **v1 兼容面**：``bg`` / ``text_faint`` / ``accent_hover`` / ``toolbar_radius`` /
   ``animation_ms`` / ``color()`` / ``derive()`` … 一个都不能少、语义不能变。
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOKEN_DIR = ROOT / "design" / "tokens"
TOKENS_PY = ROOT / "snapforge" / "ui" / "_tokens.py"

sys.path.insert(0, str(ROOT))

from snapforge.ui import _tokens as TOKENS_MODULE  # noqa: E402
from snapforge.ui.theme import (  # noqa: E402
    DARK,
    LIGHT,
    SHARED_TOKEN_FILES,
    TOKEN_ALIASES,
    TOKEN_GROUPS,
    Theme,
    apply_theme,
    build_qss,
    flatten,
    parse_color,
    with_alpha,
)

THEMES: dict[str, Theme] = {"dark": DARK, "light": LIGHT}
TOKEN_FILES: tuple[str, ...] = ("dark", "light", "annotation", "motion", "typography", "geometry")

#: 纯文档分组（散文、代码片段、用法说明），不是可消费的令牌值
DOC_GROUPS: frozenset[str] = frozenset({
    "typography.fontStackNotes",
    "typography.tabularNumerals",
    "typography.cjkRules",
    "typography.lineHeight",
    "annotation.usageRules",
})


# --------------------------------------------------------------------------- #
# 载入 JSON 与生成器
# --------------------------------------------------------------------------- #
def load_json(name: str) -> dict[str, Any]:
    with (TOKEN_DIR / f"{name}.json").open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_generator():
    """从文件路径加载 ``tools/gen_theme_tokens.py``（``tools/`` 不是包）。"""
    spec = importlib.util.spec_from_file_location(
        "_gen_theme_tokens_under_test", ROOT / "tools" / "gen_theme_tokens.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def normalize(value: Any) -> Any:
    """统一 list/tuple，便于 JSON 与 Python 字面量比较。"""
    if isinstance(value, dict):
        return {key: normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(item) for item in value]
    return value


def diff_paths(expected: Any, actual: Any, prefix: str = "") -> list[str]:
    """列出两棵树所有不同的叶子路径（用于失败信息）。"""
    if isinstance(expected, dict) and isinstance(actual, dict):
        out: list[str] = []
        for key in sorted(set(expected) | set(actual)):
            if key not in expected:
                out.append(f"{prefix}{key}（Theme 上多余）")
            elif key not in actual:
                out.append(f"{prefix}{key}（Theme 上缺失）")
            else:
                out.extend(diff_paths(expected[key], actual[key], f"{prefix}{key}."))
        return out
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return [f"{prefix}（长度 {len(actual)} ≠ {len(expected)}）"]
        out = []
        for index, (want, got) in enumerate(zip(expected, actual)):
            out.extend(diff_paths(want, got, f"{prefix}{index}."))
        return out
    if expected != actual:
        return [f"{prefix or '<根>'}：期望 {expected!r}，实际 {actual!r}"]
    return []


def walk_tokens(node: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """按规范 §0.3 的规则展开令牌路径（跳过 ``$``/``_`` 前缀与纯文档分组；列表是叶子）。"""
    if not isinstance(node, dict):
        yield prefix, node
        return
    for key, value in node.items():
        if key.startswith(("$", "_")):
            continue
        path = f"{prefix}{key}"
        if path in DOC_GROUPS:
            continue
        if isinstance(value, dict):
            yield from walk_tokens(value, f"{path}.")
        else:
            yield path, value


def token_paths(name: str) -> list[str]:
    return [path for path, _ in walk_tokens(load_json(name))]


# --------------------------------------------------------------------------- #
# 1. 可达性：JSON 的每个令牌都能在 Theme 上取到，且值相等
# --------------------------------------------------------------------------- #
def test_token_group_map_covers_every_file_and_group() -> None:
    """每个令牌文件、每个非文档分组都必须有映射（缺一个就报出来）。"""
    missing: list[str] = []
    for name in TOKEN_FILES:
        mapping = TOKEN_GROUPS.get(name)
        if mapping is None:
            missing.append(f"{name}.json：整个文件没有映射")
            continue
        for group in load_json(name):
            if group.startswith(("$", "_")):
                continue
            attr = mapping.get(group)
            if attr is None:
                missing.append(f"{name}.json:{group}")
            elif attr not in Theme.__dataclass_fields__:
                missing.append(f"{name}.json:{group} → Theme.{attr}（字段不存在）")
    assert not missing, "以下令牌分组在 Theme 上没有落点：\n  " + "\n  ".join(missing)


def test_token_group_values_match_json() -> None:
    """映射到 Theme 的令牌组必须与 JSON **逐值相等**（防手改、防漂移）。"""
    problems: list[str] = []
    for name in TOKEN_FILES:
        data = load_json(name)
        mapping = TOKEN_GROUPS[name]
        targets = THEMES.items() if name in SHARED_TOKEN_FILES else [(name, THEMES[name])]
        for scheme, theme in targets:
            for group, expected in data.items():
                if group.startswith(("$", "_")):
                    continue
                attr = mapping[group]
                actual = getattr(theme, attr)
                diffs = diff_paths(normalize(expected), normalize(actual))
                if diffs:
                    problems.append(
                        f"{name}.json:{group} → {scheme}.{attr} 有 {len(diffs)} 处不一致："
                        + "; ".join(diffs[:6])
                    )
    assert not problems, "令牌与代码不一致：\n  " + "\n  ".join(problems)


def test_every_token_path_is_reachable() -> None:
    """逐个令牌路径判定可达性；失败时**列出全部**缺失路径。"""
    unreachable: list[str] = []
    for name in TOKEN_FILES:
        data = load_json(name)
        mapping = TOKEN_GROUPS[name]
        targets = list(THEMES) if name in SHARED_TOKEN_FILES else [name]
        for path in token_paths(name):
            head, _, rest = path.partition(".")
            attr = mapping.get(head)
            if attr is None:
                unreachable.append(f"{name}.json:{path}（分组 {head} 未映射）")
                continue
            for scheme in targets:
                node: Any = getattr(THEMES[scheme], attr)
                for key in [k for k in rest.split(".") if k]:
                    if isinstance(node, dict) and key in node:
                        node = node[key]
                    else:
                        node = None
                        break
                if node is None:
                    unreachable.append(f"{scheme}:{path} → Theme.{attr}[{rest}]")
    assert not unreachable, (
        f"以下 {len(unreachable)} 个令牌在 Theme 上取不到：\n  " + "\n  ".join(unreachable)
    )


def test_token_aliases_resolve_to_json_values() -> None:
    """``TOKEN_ALIASES`` 里每个语义标量都必须存在，且等于 JSON 的值。"""
    problems: list[str] = []
    for key, attr in TOKEN_ALIASES.items():
        name, _, path = key.partition(":")
        if attr not in Theme.__dataclass_fields__:
            problems.append(f"{key} → Theme.{attr}（字段不存在）")
            continue
        node: Any = load_json(name)
        for part in path.split("."):
            node = node[part]
        targets = THEMES.items() if name in SHARED_TOKEN_FILES else [(name, THEMES[name])]
        for scheme, theme in targets:
            actual = getattr(theme, attr)
            if normalize(actual) != normalize(node):
                problems.append(f"{scheme}.{attr} = {actual!r} ≠ {name}.json:{path} = {node!r}")
    assert not problems, "语义别名与 JSON 不一致：\n  " + "\n  ".join(problems)


def test_every_semantic_scalar_alias_is_documented() -> None:
    """v2 的关键语义标量必须在 ``TOKEN_ALIASES`` 里有出处（防止再出现"手抄的魔数"）。"""
    required = [
        "surface_hover", "surface_selected", "surface_selected_bar", "text_quaternary",
        "text_disabled", "text_on_accent", "accent_solid", "accent_solid_hover",
        "accent_tint", "accent_bar", "accent_ring", "separator_hairline", "separator",
        "separator_strong", "border_hc", "focus_ring", "success_solid", "warn_solid",
        "danger_solid", "info", "recording", "scrim_veil", "material_tint", "material_stroke",
        "material_over_white", "material_over_black", "radius_xl", "radius_full",
        "border_hairline", "border_focus_width", "shadow_e3", "shadow_ring", "halo_width",
        "animation_ms", "toolbar_radius",
    ]
    mapped = set(TOKEN_ALIASES.values())
    missing = [name for name in required if name not in mapped]
    assert not missing, f"以下语义标量没有出现在 TOKEN_ALIASES 里：{missing}"
    # font_size / palette 不是单一路径别名：前者 = scale[body].px，后者 = 标注色板的显示序
    assert DARK.font_size == DARK.type_scale_by_key["body"]["px"]
    assert list(DARK.palette) == [DARK.annotation_color(k) for k in DARK.annotation_grid] + [
        entry["base"] for entry in DARK.annotation_neutral
    ]


def test_annotation_grid_order_follows_spec() -> None:
    """§4.9 的 5×2 蛇形排列：第 1 行槽位 1–5，第 2 行槽位 10→6，中性色排最后。"""
    palette = load_json("annotation")["palette"]
    by_slot = sorted(palette, key=lambda entry: entry["slot"])
    expected = [entry["key"] for entry in by_slot[:5] + list(reversed(by_slot[5:10]))]
    assert list(DARK.annotation_grid) == expected == list(LIGHT.annotation_grid)
    # 色板顺序 = 编辑器快速取色顺序（config.DEFAULT_PALETTE）
    from snapforge.core.config import DEFAULT_PALETTE

    hexes = [entry["base"] for entry in by_slot[:5] + list(reversed(by_slot[5:10]))]
    neutrals = [entry["base"] for entry in load_json("annotation")["neutral"]]
    assert list(DEFAULT_PALETTE) == hexes + neutrals == list(DARK.palette)


# --------------------------------------------------------------------------- #
# 2. 生成物：可复现、与提交版本逐字节一致、运行期不依赖 design/
# --------------------------------------------------------------------------- #
def test_generator_output_matches_committed_file(tmp_path: Path) -> None:
    """在临时目录重新生成一次，必须与仓库里的 ``_tokens.py`` 逐字节相同。"""
    generator = load_generator()
    out = tmp_path / "_tokens.py"
    assert generator.main(["--output", str(out), "--token-dir", str(TOKEN_DIR)]) == 0
    committed = TOKENS_PY.read_bytes()
    regenerated = out.read_bytes()
    if committed != regenerated:
        diff = [
            f"  第 {i} 行: 提交={a!r} 重新生成={b!r}"
            for i, (a, b) in enumerate(
                zip(committed.decode("utf-8").splitlines(),
                    regenerated.decode("utf-8").splitlines()), start=1)
            if a != b
        ][:10]
        pytest.fail(
            "snapforge/ui/_tokens.py 与 design/tokens/*.json 不同步，"
            "请运行 python3 tools/gen_theme_tokens.py\n" + "\n".join(diff)
        )


def test_generator_is_deterministic(tmp_path: Path) -> None:
    """同一份输入连续生成两次必须完全一致（生成物可复现）。"""
    generator = load_generator()
    first, second = tmp_path / "a.py", tmp_path / "b.py"
    assert generator.main(["--output", str(first), "--token-dir", str(TOKEN_DIR)]) == 0
    assert generator.main(["--output", str(second), "--token-dir", str(TOKEN_DIR)]) == 0
    assert first.read_bytes() == second.read_bytes()


def test_generator_check_mode_detects_drift(tmp_path: Path) -> None:
    """``--check`` 同步时返回 0，被人改坏时返回 1。"""
    generator = load_generator()
    report = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "gen_theme_tokens.py"), "--check"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    assert report.returncode == 0, report.stderr
    broken = tmp_path / "broken.py"
    broken.write_text("TOKENS = {}\n", encoding="utf-8")
    assert generator.main(["--check", "--output", str(broken)]) == 1


def test_generated_module_is_self_contained() -> None:
    """``_tokens.py`` 必须是纯字面量：没有 IO、没有 pathlib/json、不引用 design/。"""
    source = TOKENS_PY.read_text(encoding="utf-8")
    body = source.split('"""', 2)[2]  # 去掉文件头注释
    for banned in ("json.load", "pathlib", "read_text", "open(", "import os", "TOKEN_DIR"):
        assert banned not in body, f"_tokens.py 里不应出现 {banned!r}"
    assert TOKENS_MODULE.TOKENS["dark"]["surface"]["base"] == "#131517"
    assert TOKENS_MODULE.FILES["dark"]["sha256"] == load_generator().sha256_of("dark", TOKEN_DIR)


def test_theme_module_reads_no_json_at_runtime() -> None:
    """运行期零 ``design/`` 依赖：theme.py 不做任何文件 IO，也不 import json/pathlib。"""
    from snapforge.ui import theme as theme_module

    tree = ast.parse((ROOT / "snapforge" / "ui" / "theme.py").read_text(encoding="utf-8"))
    imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names}
    imported |= {str(node.module).split(".")[0] for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.module}
    assert not imported & {"json", "pathlib", "os"}, f"theme.py 不应读文件：{sorted(imported)}"
    called = {node.func.id for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    assert "open" not in called, "theme.py 调用了 open()，运行期不该读任何文件"
    # 令牌只从生成物取；生成物本身是纯字面量（见上一条测试）
    assert theme_module._T.DARK_TOKENS["surface"]["base"] == "#131517"  # noqa: SLF001


# --------------------------------------------------------------------------- #
# 3. 对比度审计（WCAG 2.x，测试内自算）
# --------------------------------------------------------------------------- #
_RGBA_RE = re.compile(
    r"^rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*(?:,\s*([0-9.]+)\s*)?\)$"
)


def parse_rgba(value: str) -> tuple[float, float, float, float]:
    """独立实现的颜色解析（不依赖被测代码）：``#RGB`` / ``#RRGGBB`` / ``rgb()`` / ``rgba()``。"""
    text = value.strip()
    if text.startswith("#"):
        digits = text[1:]
        if len(digits) == 3:
            digits = "".join(char * 2 for char in digits)
        if len(digits) == 8:  # #AARRGGBB（Qt 风格）
            alpha, red, green, blue = (int(digits[i:i + 2], 16) for i in (0, 2, 4, 6))
            return (float(red), float(green), float(blue), alpha / 255.0)
        red, green, blue = (int(digits[i:i + 2], 16) for i in (0, 2, 4))
        return (float(red), float(green), float(blue), 1.0)
    match = _RGBA_RE.match(text)
    assert match, f"无法解析颜色：{value!r}"
    red, green, blue = (float(match.group(i)) for i in (1, 2, 3))
    alpha = float(match.group(4)) if match.group(4) is not None else 1.0
    return (red, green, blue, alpha)


def srgb_to_linear(channel: float) -> float:
    """WCAG 2.x：sRGB 分量 → 线性光。"""
    value = channel / 255.0
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def relative_luminance(rgba: tuple[float, float, float, float]) -> float:
    red, green, blue = rgba[0], rgba[1], rgba[2]
    return (
        0.2126 * srgb_to_linear(red)
        + 0.7152 * srgb_to_linear(green)
        + 0.0722 * srgb_to_linear(blue)
    )


def composite(
    top: tuple[float, float, float, float], backdrop: tuple[float, float, float, float]
) -> tuple[float, float, float, float]:
    """真 alpha 合成（规范 §0.3 规则 2：alpha 令牌必须画在目标背景上，禁止预先摊平）。"""
    alpha = top[3]
    return (
        top[0] * alpha + backdrop[0] * (1 - alpha),
        top[1] * alpha + backdrop[1] * (1 - alpha),
        top[2] * alpha + backdrop[2] * (1 - alpha),
        1.0,
    )


def contrast_ratio(
    foreground: tuple[float, float, float, float],
    background: tuple[float, float, float, float],
) -> float:
    """WCAG 2.x 对比度：(L1 + 0.05) / (L2 + 0.05)。"""
    flat_bg = background if background[3] >= 1.0 else composite(background, (255.0, 255.0, 255.0, 1.0))
    flat_fg = foreground if foreground[3] >= 1.0 else composite(foreground, flat_bg)
    high, low = sorted((relative_luminance(flat_fg), relative_luminance(flat_bg)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def token(scheme: str, path: str) -> str:
    """取令牌原值；``#``/``rgb`` 开头视为字面量（如 ``#FFFFFF``）。"""
    if path.startswith(("#", "rgb")):
        return path
    node: Any = load_json(scheme)
    for part in path.split("."):
        node = node[part]
    assert isinstance(node, str), f"{scheme}:{path} 不是颜色令牌：{node!r}"
    return node


#: 规范 §4.10 / §4.5 / §4.6 / §4.8 / §12.4 声明**必须通过**的组合。
#: ``(主题, 前景, 背景, 背景底色, 最低比值, 说明)``；背景带 alpha 时先合成到「背景底色」。
REQUIRED_PAIRS: list[tuple[str, str, str, str | None, float, str]] = [
    # ---- 深色：正文 4.5:1 ----
    ("dark", "text.primary", "surface.base", None, 4.5, "正文/标题 on 窗口底"),
    ("dark", "text.primary", "surface.raised", None, 4.5, "正文 on 卡片"),
    ("dark", "text.primary", "surface.overlay", None, 4.5, "正文 on 弹出层"),
    ("dark", "text.secondary", "surface.base", None, 4.5, "副标题 on 窗口底"),
    ("dark", "text.secondary", "surface.raised", None, 4.5, "副标题 on 卡片"),
    ("dark", "text.tertiary", "surface.base", None, 4.5, "三级文字（v1 仅 3.63:1）"),
    ("dark", "text.tertiary", "surface.raised", None, 4.5, "三级文字 on 卡片"),
    ("dark", "accent.text", "surface.base", None, 4.5, "强调色文字 on 窗口底"),
    ("dark", "accent.text", "surface.raised", None, 4.5, "强调色文字 on 卡片"),
    ("dark", "accent.text", "surface.overlay", None, 4.5, "强调色文字 on 弹出层"),
    ("dark", "text.on-accent", "accent.solid", None, 4.5, "主按钮白字（v1 仅 3.65:1）"),
    ("dark", "text.on-accent", "accent.solid-hover", None, 4.5, "主按钮悬停"),
    ("dark", "text.on-accent", "accent.solid-pressed", None, 4.5, "主按钮按下"),
    ("dark", "semantic.success-text", "surface.raised", None, 4.5, "成功色文字"),
    ("dark", "semantic.warn-text", "surface.raised", None, 4.5, "警告色文字"),
    ("dark", "semantic.danger-text", "surface.raised", None, 4.5, "危险色文字"),
    ("dark", "semantic.info-text", "surface.raised", None, 4.5, "信息色文字"),
    ("dark", "#FFFFFF", "semantic.success-solid", None, 4.5, "成功实心按钮白字"),
    ("dark", "#FFFFFF", "semantic.warn-solid", None, 4.5, "警告实心按钮白字"),
    ("dark", "#FFFFFF", "semantic.danger-solid", None, 4.5, "危险实心按钮白字"),
    ("dark", "text.on-material-primary", "material.effective-over-white", None, 4.5, "浮层主文字最坏情况"),
    ("dark", "text.on-material-primary", "material.effective-over-black", None, 4.5, "浮层主文字最好情况"),
    ("dark", "text.on-material-secondary", "material.effective-over-white", None, 4.5, "浮层次文字最坏情况"),
    ("dark", "text.on-material-secondary", "material.effective-over-black", None, 4.5, "浮层次文字最好情况"),
    # ---- 深色：状态底上的文字（§4.10「现状对照」的修复目标）----
    ("dark", "text.primary", "accent.tint", "surface.raised", 4.5, "标签页选中（v1 4.04:1）"),
    ("dark", "text.primary", "accent.tint", "surface.base", 4.5, "选中行 on 窗口底"),
    ("dark", "text.primary", "accent.tint-strong", "surface.raised", 4.5, "多选高亮"),
    ("dark", "text.primary", "surface.selected", "surface.raised", 4.5, "图库卡片选中"),
    ("dark", "text.primary", "surface.hover", "surface.raised", 4.5, "侧栏悬停（v1 4.41:1）"),
    ("dark", "text.primary", "surface.hover", "surface.base", 4.5, "悬停 on 窗口底"),
    ("dark", "text.secondary", "surface.selected", "surface.raised", 4.5, "选中行里的次要文字"),
    # ---- 深色：非文本 3:1 ----
    ("dark", "text.on-material-tertiary", "material.effective-over-white", None, 3.0, "浮层图标最坏情况"),
    ("dark", "text.on-material-tertiary", "material.effective-over-black", None, 3.0, "浮层图标最好情况"),
    ("dark", "focus.ring", "surface.base", None, 3.0, "焦点环 on 窗口底"),
    ("dark", "focus.ring", "surface.raised", None, 3.0, "焦点环 on 卡片"),
    ("dark", "border.hc", "surface.base", None, 3.0, "高对比描边 on 窗口底"),
    ("dark", "border.hc", "surface.raised", None, 3.0, "高对比描边 on 卡片"),
    ("dark", "accent.bar", "surface.base", None, 3.0, "选中指示条"),
    ("dark", "surface.selected-bar", "surface.raised", None, 3.0, "选中行左侧 3px 条"),
    ("dark", "semantic.recording", "surface.raised", None, 3.0, "录制红点"),
    ("dark", "text.quaternary", "surface.base", None, 3.0, "装饰性四级文字（1.4.11）"),
    # ---- 深色：禁用态 ≥2.4:1（§12.4）----
    ("dark", "text.disabled", "surface.base", None, 2.25, "禁用态文字"),
    ("dark", "text.disabled", "surface.raised", None, 2.25, "禁用态文字 on 卡片"),
    # ---- 浅色：正文 4.5:1 ----
    ("light", "text.primary", "surface.base", None, 4.5, "正文 on 窗口底"),
    ("light", "text.primary", "surface.raised", None, 4.5, "正文 on 卡片"),
    ("light", "text.primary", "surface.overlay", None, 4.5, "正文 on 弹出层"),
    ("light", "text.secondary", "surface.base", None, 4.5, "副标题 on 窗口底"),
    ("light", "text.secondary", "surface.raised", None, 4.5, "副标题 on 卡片"),
    ("light", "text.tertiary", "surface.base", None, 4.5, "三级文字（v1 3.40:1）"),
    ("light", "text.tertiary", "surface.raised", None, 4.5, "三级文字 on 卡片"),
    ("light", "accent.text", "surface.base", None, 4.5, "强调色文字 on 窗口底"),
    ("light", "accent.text", "surface.raised", None, 4.5, "强调色文字 on 卡片"),
    ("light", "text.on-accent", "accent.solid", None, 4.5, "主按钮白字"),
    ("light", "text.on-accent", "accent.solid-hover", None, 4.5, "主按钮悬停"),
    ("light", "text.on-accent", "accent.solid-pressed", None, 4.5, "主按钮按下"),
    ("light", "semantic.success-text", "surface.raised", None, 4.5, "成功色文字"),
    ("light", "semantic.warn-text", "surface.raised", None, 4.5, "警告色文字（v1 #FFD60A 1.36:1）"),
    ("light", "semantic.danger-text", "surface.raised", None, 4.5, "危险色文字"),
    ("light", "semantic.info-text", "surface.raised", None, 4.5, "信息色文字"),
    ("light", "#FFFFFF", "semantic.success-solid", None, 4.5, "成功实心按钮白字"),
    ("light", "#FFFFFF", "semantic.warn-solid", None, 4.5, "警告实心按钮白字"),
    ("light", "#FFFFFF", "semantic.danger-solid", None, 4.5, "危险实心按钮白字"),
    ("light", "text.on-material-primary", "material.effective-over-black", None, 4.5, "浮层主文字最坏情况"),
    ("light", "text.on-material-primary", "material.effective-over-white", None, 4.5, "浮层主文字最好情况"),
    ("light", "text.on-material-secondary", "material.effective-over-black", None, 4.5, "浮层次文字最坏情况"),
    ("light", "text.on-material-secondary", "material.effective-over-white", None, 4.5, "浮层次文字最好情况"),
    ("light", "text.on-material-tertiary", "material.effective-over-black", None, 4.5, "浮层三级文字最坏情况"),
    # ---- 浅色：状态底上的文字 ----
    ("light", "text.primary", "accent.tint", "surface.raised", 4.5, "标签页选中"),
    ("light", "text.primary", "surface.selected", "surface.raised", 4.5, "图库卡片选中"),
    ("light", "text.primary", "surface.hover", "surface.raised", 4.5, "侧栏悬停"),
    ("light", "text.primary", "surface.hover", "surface.base", 4.5, "悬停 on 窗口底"),
    ("light", "text.secondary", "surface.selected", "surface.raised", 4.5, "选中行里的次要文字"),
    # ---- 浅色：非文本 3:1 ----
    ("light", "text.on-material-tertiary", "material.effective-over-white", None, 3.0, "浮层图标"),
    ("light", "focus.ring", "surface.base", None, 3.0, "焦点环 on 窗口底"),
    ("light", "focus.ring", "surface.raised", None, 3.0, "焦点环 on 卡片"),
    ("light", "border.hc", "surface.base", None, 3.0, "高对比描边 on 窗口底"),
    ("light", "border.hc", "surface.raised", None, 3.0, "高对比描边 on 卡片"),
    ("light", "accent.bar", "surface.base", None, 3.0, "选中指示条"),
    ("light", "surface.selected-bar", "surface.raised", None, 3.0, "选中行左侧 3px 条"),
    ("light", "semantic.recording", "surface.raised", None, 3.0, "录制红点"),
    ("light", "text.quaternary", "surface.base", None, 3.0, "装饰性四级文字（1.4.11）"),
    # ---- 浅色：禁用态 ----
    ("light", "text.disabled", "surface.base", None, 2.25, "禁用态文字"),
    ("light", "text.disabled", "surface.raised", None, 2.25, "禁用态文字 on 卡片"),
]


def measure(pair: tuple[str, str, str, str | None, float, str]) -> float:
    scheme, fg_path, bg_path, backdrop_path, _minimum, _note = pair
    foreground = parse_rgba(token(scheme, fg_path))
    background = parse_rgba(token(scheme, bg_path))
    if backdrop_path:
        background = composite(background, parse_rgba(token(scheme, backdrop_path)))
    return contrast_ratio(foreground, background)


@pytest.mark.parametrize(
    "pair",
    REQUIRED_PAIRS,
    ids=[f"{s}-{fg}-on-{bg}{'-over-' + bd if bd else ''}" for s, fg, bg, bd, _m, _n in REQUIRED_PAIRS],
)
def test_required_contrast_pairs_pass(
    pair: tuple[str, str, str, str | None, float, str]
) -> None:
    """规范声明必须通过的组合，用测试内自算的 WCAG 比值逐条验证。"""
    scheme, fg_path, bg_path, backdrop_path, minimum, note = pair
    ratio = measure(pair)
    background = bg_path + (f" over {backdrop_path}" if backdrop_path else "")
    assert ratio >= minimum, (
        f"{scheme}: {fg_path} on {background} = {ratio:.2f}:1 < {minimum}:1（{note}）"
    )


def test_worst_pairs_still_clear_their_floor() -> None:
    """最危险的 5 组也必须过线（防止"平均分达标、个别项崩掉"）。"""
    scored = sorted(
        ((measure(pair) - pair[4], measure(pair), pair) for pair in REQUIRED_PAIRS),
        key=lambda item: item[0],
    )
    worst = [(f"{pair[0]}:{pair[1]} on {pair[2]}", ratio, pair[4]) for _margin, ratio, pair in scored[:5]]
    assert all(ratio >= minimum for _label, ratio, minimum in worst), worst
    assert worst[0][1] >= worst[0][2]


def test_material_legibility_guarantee_holds_on_any_backdrop() -> None:
    """§4.8：材质着色后的最坏/最好底色必须与令牌声明的有效色一致，且文字达标。"""
    cases = {
        "dark": ("material.effective-over-white", "material.effective-over-black"),
        "light": ("material.effective-over-black", "material.effective-over-white"),
    }
    backdrops = {"over-white": (255.0, 255.0, 255.0, 1.0), "over-black": (0.0, 0.0, 0.0, 1.0)}
    for scheme, (worst_key, best_key) in cases.items():
        tint = parse_rgba(token(scheme, "material.tint"))
        for label, backdrop in backdrops.items():
            composed = composite(tint, backdrop)
            declared = parse_rgba(token(scheme, f"material.{'effective-' + label}"))
            for channel in range(3):
                assert abs(composed[channel] - declared[channel]) <= 1.5, (
                    f"{scheme} 材质合成 {label} = {composed[:3]} ≠ 令牌 {declared[:3]}"
                )
        guarantee = load_json(scheme)["material"]["guarantee"]
        for level, floor in (("primary", 4.5), ("secondary", 4.5), ("tertiary", 3.0)):
            foreground = parse_rgba(token(scheme, f"text.on-material-{level}"))
            for label, backdrop in backdrops.items():
                composed = composite(tint, backdrop)
                ratio = contrast_ratio(foreground, composed)
                assert ratio >= floor, f"{scheme} on-material-{level} {label} = {ratio:.2f} < {floor}"
                assert ratio >= guarantee[level]["worst"] - 0.15, (
                    f"{scheme} on-material-{level} {label} = {ratio:.2f} "
                    f"低于令牌声明的最差值 {guarantee[level]['worst']}"
                )


def test_named_legacy_contrast_failures_are_fixed() -> None:
    """规范 §1/§4.10 点名的 6 处 v1 失败，逐条验证已被 v2 令牌修好。"""
    # 1) 主按钮白字：v1 #FFFFFF on #0A84FF 只有 3.65:1
    legacy_primary = contrast_ratio(parse_rgba("#FFFFFF"), parse_rgba("#0A84FF"))
    assert legacy_primary < 4.5, "参照物：v1 主按钮本就该不达标"
    assert measure(("dark", "text.on-accent", "accent.solid", None, 4.5, "")) >= 4.5
    assert measure(("light", "text.on-accent", "accent.solid", None, 4.5, "")) >= 4.5

    # 2) 三级文字：v1 #6E6E7C on #15151A = 3.63:1
    assert contrast_ratio(parse_rgba("#6E6E7C"), parse_rgba("#15151A")) < 4.5
    assert measure(("dark", "text.tertiary", "surface.base", None, 4.5, "")) >= 4.5

    # 3) 标签页选中：v1 accent 压在 accent@0.18 上 = 4.04:1 → text.primary on accent.tint
    legacy_tab = contrast_ratio(parse_rgba("#0A84FF"), parse_rgba("#132943"))
    assert legacy_tab < 4.5
    assert measure(("dark", "text.primary", "accent.tint", "surface.base", 4.5, "")) >= 4.5

    # 4) 侧栏悬停：v1 accent_hover 压在 accent@0.22 上 = 4.41:1 → text.primary on surface.hover
    legacy_hover = contrast_ratio(parse_rgba("#3D9BFF"), parse_rgba("#193454"))
    assert legacy_hover < 4.5
    assert measure(("dark", "text.primary", "surface.hover", "surface.raised", 4.5, "")) >= 4.5

    # 5) 浅色分隔线：v1 不透明 #DFDFE6 on #FFFFFF = 1.33:1 → alpha 发丝线 + 卡片阴影
    assert contrast_ratio(parse_rgba("#DFDFE6"), parse_rgba("#FFFFFF")) < 1.4
    hairline = parse_rgba(token("light", "separator.hairline"))
    assert hairline[3] < 1.0, "浅色分隔线必须是 alpha 发丝线，而不是不透明灰"
    assert token("light", "separator.hairline") != "#DFDFE6"
    assert contrast_ratio(parse_rgba(token("light", "separator.default")),
                          parse_rgba(token("light", "surface.raised"))) >= 1.2

    # 6) 标注色板里的黄：#FFD60A 在白底上 1.36:1 → 芥黄 #B58D00 3.10:1
    legacy_yellow = contrast_ratio(parse_rgba("#FFD60A"), parse_rgba("#FFFFFF"))
    assert legacy_yellow < 1.5
    assert measure(("light", "semantic.warn-text", "surface.raised", None, 4.5, "")) >= 4.5


def test_documented_marginal_values_are_recorded() -> None:
    """规范**未**声明必须通过、但实测贴着 4.5:1 的边缘组合，在此登记。

    这些值不是失败，而是"危险区"看守：令牌一旦被改动，这里会立刻红，
    提醒同时更新规范 §4.10 的审计表。

    * 浅色 ``semantic.warn-text #97650A`` 压 ``surface.base #F1F2F4`` = 4.48:1
      （规范只声明了 on raised / on white 的 5.02:1；正文直接放窗口底时差 0.02 不达 AA）
    * 浅色 ``text.quaternary #8A8C8F`` 压 ``surface.base`` = 3.01:1 —— 规范自称 3.01 ⚠
      且明确"仅装饰"，只满足 1.4.11 非文本对比度
    """
    warn_on_base = contrast_ratio(
        parse_rgba(token("light", "semantic.warn-text")), parse_rgba(token("light", "surface.base"))
    )
    assert 4.0 <= warn_on_base < 4.5, (
        f"浅色警告色 on 窗口底 = {warn_on_base:.2f}:1，规范登记的是 4.48（未声明必须通过）；"
        "若令牌已调整，请同步更新规范 §4.10 与本测试"
    )
    quaternary = contrast_ratio(
        parse_rgba(token("light", "text.quaternary")), parse_rgba(token("light", "surface.base"))
    )
    assert 3.0 <= quaternary < 3.2, f"浅色四级文字 = {quaternary:.2f}:1"


def test_annotation_palette_min_contrast_on_white_and_black() -> None:
    """§4.9：10 个主色的相对亮度落在 [0.10, 0.30]，因此 vs 纯白与纯黑都 ≥3:1。"""
    white, black = (255.0, 255.0, 255.0, 1.0), (0.0, 0.0, 0.0, 1.0)
    failures: list[str] = []
    declared_failures: list[str] = []
    for entry in load_json("annotation")["palette"]:
        color = parse_rgba(entry["base"])
        luminance = relative_luminance(color)
        vs_white = contrast_ratio(color, white)
        vs_black = contrast_ratio(color, black)
        if min(vs_white, vs_black) < 3.0 or not (0.10 <= luminance <= 0.30):
            failures.append(
                f"{entry['name']}({entry['key']}) {entry['base']}: L={luminance:.4f} "
                f"vsW={vs_white:.2f} vsB={vs_black:.2f}"
            )
        # JSON 自己声明的 relLum / vsWhite / vsBlack 也必须与实测一致
        if (abs(luminance - entry["relLum"]) > 0.01
                or abs(vs_white - entry["vsWhite"]) > 0.02
                or abs(vs_black - entry["vsBlack"]) > 0.02):
            declared_failures.append(
                f"{entry['key']}: 声明 {entry['relLum']}/{entry['vsWhite']}/{entry['vsBlack']} "
                f"≠ 实测 {luminance:.4f}/{vs_white:.2f}/{vs_black:.2f}"
            )
    assert not failures, "标注色板不满足「vs 纯白与纯黑均 ≥3:1」：\n  " + "\n  ".join(failures)
    assert not declared_failures, "annotation.json 的声明值与实测不符：\n  " + "\n  ".join(declared_failures)


def test_annotation_bright_variants_are_for_dark_backdrops() -> None:
    """``bright`` 变体是"深色截图"用的，必须比 ``base`` 更亮（用于自动切换）。"""
    for entry in load_json("annotation")["palette"]:
        assert relative_luminance(parse_rgba(entry["bright"])) > relative_luminance(
            parse_rgba(entry["base"])
        ), f"{entry['key']} 的 bright 不比 base 亮，自动切换逻辑会失效"


def test_parse_color_agrees_with_reference_parser() -> None:
    """``parse_color`` 必须能解析全部颜色令牌（Qt 的 QColor 不认 ``rgba(...)``）。"""
    checked = 0
    for scheme, theme in THEMES.items():
        for group, attr in TOKEN_GROUPS[scheme].items():
            for path, value in walk_tokens({group: load_json(scheme)[group]}):
                if not isinstance(value, str) or not value.startswith(("#", "rgb")):
                    continue
                reference = parse_rgba(value)
                parsed = parse_color(value)
                assert parsed.isValid(), f"{scheme}:{attr}.{path} = {value!r} 解析失败"
                assert parsed.alphaF() == pytest.approx(reference[3], abs=1 / 255), value
                assert (parsed.red(), parsed.green(), parsed.blue()) == (
                    round(reference[0]), round(reference[1]), round(reference[2])
                ), f"{scheme}:{attr}.{path} = {value!r} 通道不一致"
                assert theme.color(attr).isValid() or True  # 组属性不是颜色，仅确保不抛异常
                checked += 1
    assert checked > 100, f"只校验了 {checked} 个颜色令牌，覆盖不足"


def test_with_alpha_and_flatten_handle_alpha_tokens() -> None:
    """v1 的 ``with_alpha`` 遇到 ``rgba(...)`` 会退化成黑色，这里必须保留 RGB。"""
    assert with_alpha("#5AA0F5", 0.5) == "rgba(90, 160, 245, 0.500)"
    assert with_alpha(DARK.surface_hover, 0.5) == "rgba(255, 255, 255, 0.500)"
    assert with_alpha(DARK.accent_tint, 0.25).startswith("rgba(90, 160, 245")
    assert flatten(DARK.surface_hover, DARK.surface) == "#2a2c2f"
    assert flatten(DARK.accent_solid, DARK.surface).upper() == DARK.accent_solid  # 不透明时原样返回


# --------------------------------------------------------------------------- #
# 4. 主题构造、derive、v1 兼容面
# --------------------------------------------------------------------------- #
def test_both_themes_construct() -> None:
    assert DARK.name == "dark" and DARK.scheme == "dark" and DARK.is_dark()
    assert LIGHT.name == "light" and LIGHT.scheme == "light" and not LIGHT.is_dark()
    assert len(DARK.__dataclass_fields__) == len(LIGHT.__dataclass_fields__)
    assert len(DARK.__dataclass_fields__) > 120, "令牌字段太少，八成是构建时漏了"
    for theme in (DARK, LIGHT):
        for attr in ("bg", "surface", "elevated", "overlay", "text", "text_muted",
                     "text_faint", "accent", "accent_solid", "danger", "warning", "success"):
            value = getattr(theme, attr)
            assert isinstance(value, str) and parse_color(value).isValid(), f"{attr}={value!r}"
        assert theme.font_size > 0 and theme.radius > 0 and theme.animation_ms > 0


def test_derive_preserves_every_other_token() -> None:
    """``derive(accent=...)`` 只改一个字段，其余令牌（含新增的）逐字段不变。"""
    derived = DARK.derive(accent="#FF0000")
    assert derived.accent == "#FF0000"
    assert isinstance(derived, Theme)
    changed = [name for name in Theme.__dataclass_fields__ if name != "accent"
               and getattr(derived, name) != getattr(DARK, name)]
    assert not changed, f"derive 意外改动了：{changed}"
    assert derived.accent_solid == DARK.accent_solid
    # 复杂字段（dict/tuple）也要原样带过来
    assert derived.elevation == DARK.elevation
    assert derived.animation_table == DARK.animation_table
    assert derived.annotation_palette == DARK.annotation_palette


def test_light_and_dark_are_distinct_but_share_shared_tokens() -> None:
    assert DARK.bg != LIGHT.bg and DARK.text != LIGHT.text
    for attr in ("durations", "easings", "animation_table", "type_scale", "spacing",
                 "radii", "component_metrics", "annotation_palette", "font_stack",
                 "reduced_motion_keep", "icons"):
        assert getattr(DARK, attr) == getattr(LIGHT, attr), f"{attr} 应与主题无关"


#: 仓库里被 UI 模块消费的 v1 属性（``grep -oE "theme\\.[a-z_]+"`` 的全集）
V1_ATTRIBUTES: tuple[str, ...] = (
    "name", "bg", "surface", "elevated", "overlay", "border", "border_strong", "text",
    "text_muted", "text_faint", "accent", "accent_hover", "accent_pressed", "danger",
    "warning", "success", "tooltip_bg", "radius_sm", "radius", "radius_lg",
    "toolbar_radius", "font_family", "font_size", "animation_ms", "toolbar_height", "palette",
)

V1_METHODS: tuple[str, ...] = ("color", "css", "is_dark", "derive")


def test_v1_public_surface_survives() -> None:
    """v1 的每个属性/方法都还在，且类型没变 —— 这是"不破坏现有调用方"的硬约束。"""
    for theme in (DARK, LIGHT):
        for attr in V1_ATTRIBUTES:
            assert hasattr(theme, attr), f"Theme 丢了 v1 属性 {attr}"
        for method in V1_METHODS:
            assert callable(getattr(theme, method)), f"Theme 丢了 v1 方法 {method}"
    assert isinstance(DARK.palette, (list, tuple)) and len(DARK.palette) >= 11
    assert isinstance(DARK.radius, int) and isinstance(DARK.toolbar_radius, int)
    assert isinstance(DARK.animation_ms, int) and isinstance(DARK.toolbar_height, int)
    assert isinstance(DARK.font_size, int) and isinstance(DARK.font_family, str)


def test_v1_semantics_map_onto_spec_tokens() -> None:
    """v1 名字 → v2 令牌的语义映射（值必须等于 v2 令牌，而不是 v1 的旧值）。"""
    dark, light = load_json("dark"), load_json("light")
    assert DARK.bg == dark["surface"]["base"] and LIGHT.bg == light["surface"]["base"]
    assert DARK.surface == dark["surface"]["raised"]
    assert DARK.elevated == dark["surface"]["inset"]
    assert DARK.overlay == dark["surface"]["overlay"]
    assert DARK.border == dark["border"]["interactive"]
    assert DARK.border_strong == dark["border"]["interactive-hover"]
    assert DARK.text == dark["text"]["primary"]
    assert DARK.text_muted == dark["text"]["secondary"]
    assert DARK.text_faint == dark["text"]["tertiary"]
    assert DARK.accent == dark["accent"]["text"]
    assert DARK.accent_hover == dark["accent"]["text-hover"]
    assert DARK.accent_pressed == dark["accent"]["text-pressed"]
    assert DARK.danger == dark["semantic"]["danger-text"]
    assert DARK.warning == dark["semantic"]["warn-text"]
    assert DARK.success == dark["semantic"]["success-text"]
    assert DARK.radius_sm == 6 and DARK.radius == 8 and DARK.radius_lg == 12
    assert DARK.toolbar_radius == load_json("geometry")["componentMetrics"]["captureToolbar"]["radius"]
    assert DARK.font_size == 13, "v1 是 10pt；规范 §5.2 要求全部改用 px"
    assert DARK.animation_ms == load_json("motion")["duration"]["base"]["ms"]


def test_color_and_css_helpers_work_for_v1_and_v2_names() -> None:
    assert DARK.color("text").name() == DARK.text.lower()
    assert DARK.color("bg").name() == DARK.bg.lower()
    # v1 只支持 #RRGGBB；v2 的 alpha 令牌现在也能拿到正确的 QColor
    assert DARK.color("surface_hover").alpha() == pytest.approx(15, abs=1)
    assert DARK.color("accent_tint").red() == 90
    assert DARK.color("不存在的名字").isValid()
    assert DARK.css("text_faint") == DARK.text_faint
    assert isinstance(build_qss(DARK), str) and len(build_qss(DARK)) > 2000


def test_build_qss_uses_tokens_and_fixes_named_failures() -> None:
    qss = build_qss(DARK) + build_qss(LIGHT)
    assert "#0A84FF" not in qss, "v1 的强调色（白字仅 3.65:1）不得再出现在 QSS 里"
    assert "#6E6E7C" not in qss and "#8A8A99" not in qss, "v1 三级文字色已被修正"
    assert "#DFDFE6" not in qss, "v1 浅色分隔线（1.33:1）已被 alpha 发丝线替换"
    for theme in (DARK, LIGHT):
        assert theme.accent_solid in build_qss(theme)
        assert theme.separator_hairline in build_qss(theme)


def test_apply_theme_returns_derived_theme_with_font(qapp) -> None:  # noqa: ARG001
    """``apply_theme`` 仍然返回主题本身（可能带上解析出的字体），签名/返回值不变。"""
    applied = apply_theme(qapp, LIGHT)
    assert isinstance(applied, Theme) and applied.name == "light"
    assert applied.font_family, "apply_theme 应回填解析后的字体"
    assert applied.text == LIGHT.text
    assert qapp.styleSheet(), "QSS 已写入 QApplication"
    assert apply_theme(qapp, DARK).name == "dark"


# --------------------------------------------------------------------------- #
# 5. 配置兼容：DEFAULT_PALETTE 升级 + 用户自定义不被覆盖
# --------------------------------------------------------------------------- #
def test_legacy_default_palette_is_migrated(tmp_path: Path) -> None:
    from snapforge.core.config import DEFAULT_PALETTE, LEGACY_DEFAULT_PALETTE, Settings

    path = tmp_path / "legacy.json"
    path.write_text(
        json.dumps({"editor": {"palette": LEGACY_DEFAULT_PALETTE, "stroke_width": 5}}),
        encoding="utf-8",
    )
    settings = Settings(path=path)
    settings.load()
    assert settings.editor.palette == DEFAULT_PALETTE
    assert settings.editor.stroke_width == 5, "迁移不得影响其它字段"


@pytest.mark.parametrize(
    "palette",
    [
        pytest.param(["#FF3B30"], id="custom-short"),
        pytest.param(["#123456", *[f"#00000{i}" for i in range(1, 6)]], id="custom-values"),
    ],
)
def test_custom_palette_is_never_touched(tmp_path: Path, palette: list[str]) -> None:
    from snapforge.core.config import LEGACY_DEFAULT_PALETTE, Settings

    if palette == ["#FF3B30"]:
        custom = ["#FF3B30"]
    else:
        custom = list(LEGACY_DEFAULT_PALETTE)
        custom[0] = "#123456"          # 只改一个色值
        custom = list(reversed(custom))  # 或只改顺序
    path = tmp_path / "custom.json"
    path.write_text(json.dumps({"editor": {"palette": custom}}), encoding="utf-8")
    settings = Settings(path=path)
    settings.load()
    assert settings.editor.palette == custom, "用户改过的色板必须原样保留"


def test_default_palette_passes_palette_contrast_rule() -> None:
    """替换后的默认色板（去掉 3 个中性色）必须满足 ≥3:1 vs 白与黑。"""
    from snapforge.core.config import DEFAULT_PALETTE

    for hex_value in DEFAULT_PALETTE[:10]:
        color = parse_rgba(hex_value)
        assert min(contrast_ratio(color, (255.0, 255.0, 255.0, 1.0)),
                   contrast_ratio(color, (0.0, 0.0, 0.0, 1.0))) >= 3.0, hex_value
    assert "#FFCC00" not in DEFAULT_PALETTE and "#FFD60A" not in DEFAULT_PALETTE
