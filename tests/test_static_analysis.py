"""静态检查门禁：把「未定义名字」这类致命错误挡在提交之前.

背景：``bc5d450`` 把 ``settings.editor.show_property_bar`` 写成了裸 ``settings``，
在 ``EditorWindow.__init__`` 里抛 ``NameError`` —— 结果是**编辑器在任何入口都打不开**，
历史库右键「在编辑器中打开」、工具条的「编辑」按钮全部静默失效。单元测试全绿、
验收脚本也全绿，因为没有一条用例真的去构造 :class:`EditorWindow`。

``NameError``/``AttributeError`` 这类问题最好的防线是静态分析，所以这里把
``ruff``（或退而求其次 ``pyflakes``）的未定义名字检查接进测试：
只要还有一个 ``F821``，测试就不通过。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TARGETS = ["snapforge", "tools", "tests", "packaging"]

#: 只关心「会直接炸」的规则：未定义名字、重复定义被覆盖、未定义变量
FATAL_RULES = ("F821", "F811", "F823")


def _run(command: list[str]) -> subprocess.CompletedProcess[str] | None:
    if shutil.which(command[0]) is None:
        return None
    return subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True, timeout=180)


def _ruff() -> list[str] | None:
    executable = shutil.which("ruff")
    commands = [[executable]] if executable else []
    commands.append([sys.executable, "-m", "ruff"])
    for command in commands:
        proc = _run(command + ["--version"])
        if proc is not None and proc.returncode == 0:
            return command
    return None


def _pyflakes() -> list[str] | None:
    proc = _run([sys.executable, "-m", "pyflakes", "--version"])
    if proc is not None and proc.returncode == 0:
        return [sys.executable, "-m", "pyflakes"]
    return None


def test_no_undefined_names() -> None:
    """源码里不允许存在未定义名字（F821）等致命问题。"""
    tool = _ruff()
    if tool is not None:
        proc = _run(tool + ["check", "--no-cache", "--select", ",".join(FATAL_RULES),
                            "--output-format", "concise", *TARGETS])
        assert proc is not None
        assert proc.returncode == 0, (
            "静态检查发现致命问题：\n" + (proc.stdout or "") + (proc.stderr or ""))
        return
    tool = _pyflakes()
    if tool is not None:
        proc = _run(tool + TARGETS)
        assert proc is not None
        fatal = [line for line in (proc.stdout or "").splitlines()
                 if "undefined name" in line]
        assert not fatal, "pyflakes 发现未定义名字：\n" + "\n".join(fatal)
        return
    pytest.skip("未安装 ruff / pyflakes，跳过静态检查")


def test_every_module_compiles() -> None:
    """所有模块都能编译（语法级兜底，不依赖外部工具）。"""
    import py_compile

    failures: list[str] = []
    for target in TARGETS:
        for path in (ROOT / target).rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            try:
                py_compile.compile(str(path), doraise=True, cfile=None)
            except py_compile.PyCompileError as exc:  # pragma: no cover - 出错才有意义
                failures.append(f"{path.relative_to(ROOT)}: {exc}")
    assert not failures, "存在无法编译的文件：\n" + "\n".join(failures)
