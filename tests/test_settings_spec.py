"""设置规格与配置结构的**双向一致性**测试.

设置界面是数据驱动的（``snapforge/ui/settings_spec.py`` 一份声明同时驱动 QML 与
QWidget 两套界面）。数据驱动最大的风险是**漂移**：

* 规格里写了 ``advanced.max_undo_steps``，但配置里根本没有这个字段
  → 用户在设置页改了，什么也没发生，而且没有任何报错（静默失效，最难查）；
* 配置里加了新字段，但忘了加进规格
  → 新能力永远无法从界面打开。

这个文件用两个方向把这两种漂移都钉死。写它的时候就已经抓到 8 个我凭空编出来的键。
"""

from __future__ import annotations

import dataclasses

import pytest

from snapforge.core.config import Settings
from snapforge.ui.settings_spec import (CATEGORIES, INTERNAL_KEYS, SPEC, all_keys, dotted_get,
                                        dotted_set, row_for, spec_for_qml)


@pytest.fixture
def settings() -> Settings:
    return Settings()


# --------------------------------------------------------------------------- #
# 方向一：规格里不能有配置里不存在的键
# --------------------------------------------------------------------------- #
def test_every_spec_key_exists_in_settings(settings):
    missing = []
    for key in sorted(all_keys()):
        if key.startswith("hotkey."):
            continue                     # 快捷键是「动作 → 键位」映射，不走 dotted 路径
        group, _, field = key.partition(".")
        target = getattr(settings, group, None)
        if target is None or not hasattr(target, field):
            missing.append(key)
    assert not missing, (
        "设置规格里有配置中不存在的键（用户改了会毫无反应）：\n  "
        + "\n  ".join(missing))


# --------------------------------------------------------------------------- #
# 方向二：配置里每个可编辑字段都应该能在规格里找到
# --------------------------------------------------------------------------- #
def _editable_fields(settings: Settings) -> set[str]:
    keys: set[str] = set()
    for group_name, group in vars(settings).items():
        if not dataclasses.is_dataclass(group):
            continue
        for field in dataclasses.fields(group):
            key = f"{group_name}.{field.name}"
            if key in INTERNAL_KEYS:
                continue
            value = getattr(group, field.name)
            # 复杂容器（色板、上次工具设置）不作为单行配置暴露
            if isinstance(value, (dict, list)):
                continue
            keys.add(key)
    return keys


def test_every_editable_config_field_is_exposed(settings):
    exposed = all_keys()
    missing = sorted(_editable_fields(settings) - exposed)
    assert not missing, (
        "配置里有字段没在设置界面暴露（新能力将无法开关）：\n  "
        + "\n  ".join(missing)
        + "\n如果它确实不该暴露，请加进 settings_spec.INTERNAL_KEYS 并说明原因。")


def test_internal_keys_really_exist(settings):
    """``INTERNAL_KEYS`` 里不能有拼错的键 —— 否则它会静默失去"豁免"作用。"""
    bad = []
    for key in sorted(INTERNAL_KEYS):
        group, _, field = key.partition(".")
        target = getattr(settings, group, None)
        if target is None or not hasattr(target, field):
            bad.append(key)
    assert not bad, f"INTERNAL_KEYS 里有不存在的键：{bad}"


# --------------------------------------------------------------------------- #
# 行的结构
# --------------------------------------------------------------------------- #
KINDS = {"switch", "combo", "slider", "number", "text", "dir", "file", "color",
         "hotkey", "note"}


def test_every_row_is_well_formed():
    problems = []
    for category, sections in SPEC.items():
        for title, rows in sections:
            assert title, f"{category} 有分组没有标题"
            for row in rows:
                kind = row.get("kind")
                where = f"{category}/{title}/{row.get('key') or row.get('label')}"
                if kind not in KINDS:
                    problems.append(f"{where}: 未知类型 {kind!r}")
                    continue
                if kind == "note":
                    continue
                if not row.get("key"):
                    problems.append(f"{where}: 缺少 key")
                if not row.get("label"):
                    problems.append(f"{where}: 缺少 label")
                if kind == "combo" and not row.get("options"):
                    problems.append(f"{where}: combo 缺少 options")
                if kind in ("slider", "number"):
                    if "low" not in row or "high" not in row:
                        problems.append(f"{where}: {kind} 缺少取值域")
                    elif row["low"] >= row["high"]:
                        problems.append(f"{where}: 取值域反转 {row['low']}..{row['high']}")
    assert not problems, "设置行结构有问题：\n  " + "\n  ".join(problems)


def test_switch_rows_point_at_booleans(settings):
    """``switch`` 必须指向真正的布尔字段 —— 否则控件显示的状态是错的。"""
    bad = []
    for key in all_keys():
        if key.startswith("hotkey."):
            continue
        row = row_for(key)
        if row is None or row.get("kind") != "switch":
            continue
        if not isinstance(dotted_get(settings, key), bool):
            bad.append(f"{key} 不是 bool（实际 {type(dotted_get(settings, key)).__name__}）")
    assert not bad, "开关行指向了非布尔字段：\n  " + "\n  ".join(bad)


def test_combo_default_is_among_options(settings):
    """下拉的默认值必须能在选项里找到，否则界面显示为空。"""
    bad = []
    for key in all_keys():
        if key.startswith("hotkey."):
            continue
        row = row_for(key)
        if row is None or row.get("kind") != "combo":
            continue
        current = dotted_get(settings, key)
        values = [option["value"] for option in row["options"]]
        if current not in values:
            bad.append(f"{key}: 默认 {current!r} 不在 {values}")
    assert not bad, "下拉默认值不在选项里：\n  " + "\n  ".join(bad)


def test_slider_default_is_within_range(settings):
    bad = []
    for key in all_keys():
        if key.startswith("hotkey."):
            continue
        row = row_for(key)
        if row is None or row.get("kind") not in ("slider", "number"):
            continue
        current = dotted_get(settings, key)
        if not isinstance(current, (int, float)):
            continue
        if not (row["low"] <= current <= row["high"]):
            bad.append(f"{key}: 默认 {current} 超出 {row['low']}..{row['high']}")
    assert not bad, "数值默认值超出范围：\n  " + "\n  ".join(bad)


# --------------------------------------------------------------------------- #
# 读写
# --------------------------------------------------------------------------- #
def test_dotted_set_round_trips(settings):
    assert dotted_set(settings, "capture.magnifier_zoom", 12)
    assert dotted_get(settings, "capture.magnifier_zoom") == 12
    assert dotted_set(settings, "general.theme", "light")
    assert dotted_get(settings, "general.theme") == "light"
    assert dotted_set(settings, "capture.esc_cancels", False)
    assert dotted_get(settings, "capture.esc_cancels") is False


def test_dotted_set_coerces_types(settings):
    """QML 传过来的数字可能是浮点，字符串可能是数字 —— 都要按字段类型收敛。"""
    dotted_set(settings, "capture.magnifier_zoom", "16")
    assert dotted_get(settings, "capture.magnifier_zoom") == 16
    dotted_set(settings, "capture.esc_cancels", 1)
    assert dotted_get(settings, "capture.esc_cancels") is True


def test_dotted_set_rejects_unknown_key(settings):
    """不存在的键必须**明确失败**，而不是 setattr 出一个幽灵属性。"""
    assert dotted_set(settings, "advanced.does_not_exist", 1) is False
    assert not hasattr(settings.advanced, "does_not_exist")
    assert dotted_set(settings, "nope.key", 1) is False
    assert dotted_set(settings, "", 1) is False


def test_dotted_get_handles_garbage():
    assert dotted_get(Settings(), "no_such_group.field") is None
    assert dotted_get(Settings(), "nodot") is None


# --------------------------------------------------------------------------- #
# QML 输出
# --------------------------------------------------------------------------- #
def test_spec_for_qml_shape():
    tree = spec_for_qml()
    assert [node["key"] for node in tree] == [key for key, _t, _i in CATEGORIES]
    for node in tree:
        assert node["title"] and node["icon"]
        assert isinstance(node["sections"], list)
        for section in node["sections"]:
            assert section["title"] and isinstance(section["rows"], list)


def test_hotkeys_are_injected_into_the_hotkey_category():
    tree = spec_for_qml(hotkeys=[("capture_region", "区域截图", "Ctrl+Alt+A")])
    node = next(n for n in tree if n["key"] == "hotkeys")
    rows = [row for section in node["sections"] for row in section["rows"]]
    assert any(row["key"] == "hotkey.capture_region" and row["value"] == "Ctrl+Alt+A"
               for row in rows)


def test_spec_for_qml_is_json_serialisable():
    """规格要能过桥到 QML —— 里面有不可序列化的对象就会在运行期静默变空。"""
    import json

    json.dumps(spec_for_qml(hotkeys=[("a", "b", "c")]), ensure_ascii=False)
