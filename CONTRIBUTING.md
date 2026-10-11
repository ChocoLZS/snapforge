# 参与开发（Contributing）

欢迎 Issue 与 PR！SnapForge 是一个 Linux 桌面截图/标注/贴图/录屏/取字一体化工具，
主体为 Python 3.11+ / PySide6 / QML，算法层只依赖 numpy（cv2 可选加速）。

## 开发环境

```bash
git clone <你的 fork>
cd snapforge
python3 -m pip install --user -e ".[dev,fast,ocr]"

python3 -m pytest tests/ -q   # 默认 offscreen，无显示器也能全量跑
```

环境要求与常见依赖问题见 README 的「系统要求」与「安装」小节。

## 提交前检查

1. **测试全绿**：`python3 -m pytest tests/ -q`；
2. **文档截图**：改了界面后跑 `python3 tools/make_screenshots.py` 重新生成
   `docs/images/`（全部离屏渲染，不会弹出窗口）；
3. **不要提交本机隐私**：截图演示数据一律走 `tools/make_screenshots.py` 的
   合成素材（`demo_image()` / 隔离临时历史库），不要把真实桌面截图或
   绝对路径（`/home/xxx`）写进代码、文档或测试。

## 代码结构约定

* `snapforge/core/` 是与界面无关的领域层 —— **不 import PySide6** 的模块
  （如 `core/scroll/` 的算法半区、`core/recorder.py`）必须保持纯函数化，
  这是它们能在无显示环境被测试的前提；
* `tests/test_scroll_contract.py` 钉住了模块依赖方向；改动架构前先读
  `snapforge/core/` 各包的 docstring 与 `tests/test_scroll_contract.py` 的注释；
* UI 文案与注释使用简体中文，公共 API 与导出符号有英文 docstring。

## 提交信息

沿用 `类型(范围): 摘要` 风格（参考 `git log`）：`feat(编辑器): …`、
`fix(录屏): …`、`refactor(长截图): …`、`docs: …`。一个提交只做一件事；
顺手修的无关问题拆开提。

## 许可证

提交即表示同意代码以 [GPL-3.0-or-later](LICENSE) 随本项目分发。
