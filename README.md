<div align="center">

<img src="docs/images/00-banner.png" alt="SnapForge 闪构 · 截图 / 标注 / 贴图 / 录屏 / 取字一体化工具" width="100%">

# SnapForge · 闪构

<img src="docs/images/00-logo-256.png" alt="SnapForge 应用图标" width="96">

**免费开源的 Linux 截图 · 标注 · 贴图 · 录屏 · 取字一体化工具**

把 PixPin、iShot、Snipaste 各自的杀手锏合到一个工具里，为 Linux 桌面补齐那块长期缺失的拼图。

[![版本](https://img.shields.io/badge/version-1.0.0-0A84FF)](pyproject.toml)
[![许可证](https://img.shields.io/badge/license-GPL--3.0--or--later-32D74B)](LICENSE)
[![平台](https://img.shields.io/badge/platform-Linux%20%7C%20X11%E4%BC%9A%E8%AF%9D%20%7C%20KDE%2FGNOME%2FXfce-FFD60A)](#系统要求)
[![测试](https://img.shields.io/badge/tests-673%20passed%20%7C%201%20skipped-32D74B)](tests)
[![依赖](https://img.shields.io/badge/%E4%BE%9D%E8%B5%96-%E9%9B%B6%20sudo%20%C2%B7%20%E7%BA%AF%20Python-9C9CAB)](#安装)

简体中文 | [English](#english)

</div>

---

## 目录

- [应用图标](#应用图标)
- [为什么做这个](#为什么做这个)
- [功能一览](#功能一览)
- [界面预览](#界面预览)
- [安装](#安装)
- [5 分钟上手](#5-分钟上手)
- [默认快捷键](#默认快捷键)
- [命令行接口](#命令行接口)
- [系统托盘与常驻](#系统托盘与常驻)
- [多显示器](#多显示器)
- [配置文件与数据目录](#配置文件与数据目录)
- [命令行之外的设计取舍](#命令行之外的设计取舍)
- [设计系统与性能](#设计系统与性能)
- [为什么前端用 QML](#为什么前端用-qml-而不是-electron--flutter)
- [系统要求](#系统要求)
- [常见问题](#常见问题)
- [开发](#开发)
- [许可证](#许可证)

---

## 应用图标

<div align="center">
<img src="docs/images/00-logo-256.png" alt="SnapForge 图标" width="128">
</div>

图标是矢量绘制的：源文件 [`packaging/snapforge.svg`](packaging/snapforge.svg)，
运行时由 `snapforge/ui/icons.py` 的 `LOGO_SVG` 常量渲染（两者同源，改图标先改 SVG）。
桌面菜单、任务栏、Alt+Tab、系统托盘、窗口标题栏用的是同一个图标。

| 元素 | 含义 |
|---|---|
| 圆角方块 + 渐变蓝底 | 应用图标的通用形态，也是全界面的强调色 `#0A84FF` |
| 四角取景框 | **截图** —— 选区四周的括号，截图工具最通用的视觉语言 |
| 中央四角火花 | **闪**（闪构）—— 快门一闪的瞬间，同时是按下截图键的反馈 |
| 琥珀色斜划 | **构** —— 标注的笔触（`#FFC24B`），界面里"正在绘制"的颜色 |

三种颜色与界面令牌一致（强调蓝 / 暖白 / 琥珀），所以图标和软件内部看起来是一套东西。

```bash
# 从 SVG 重新生成各尺寸 PNG（安装脚本与 .deb/.AppImage 构建会自动调用）
python3 packaging/make_icons.py      # → packaging/icons/（16~512px + @2x）
python3 packaging/make_brand_assets.py  # → docs/images/（README 用的图标与横幅）
```

---

## 为什么做这个

Linux 上不缺截图工具，缺的是**一个把事做完的工具**。现状是：

| 工具 | 截图 | 标注 | 贴图钉屏 | 录屏 | OCR | 滚动长截图 | 评价 |
|---|:--:|:--:|:--:|:--:|:--:|:--:|---|
| Flameshot | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | 标注体验好，但没有贴图/录屏/取字 |
| Spectacle (KDE) | ✅ | ⚠️ | ❌ | ⚠️ | ❌ | ❌ | 截图稳，标注弱，无贴图 |
| GNOME Screenshot | ✅ | ❌ | ❌ | ⚠️ | ❌ | ❌ | 太基础 |
| Shutter | ✅ | ✅ | ❌ | ❌ | ⚠️ | ❌ | 维护缓慢，依赖重（Perl + 大量 GTK 模块） |
| Snipaste (Windows/macOS) | ✅ | ✅ | ✅ | ❌ | ⚠️ | ❌ | 贴图是标杆，但 Linux 版缺位 |
| PixPin (Windows) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 功能标杆，闭源且只有 Windows |
| **SnapForge** | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 六项全绿，免费开源，零 sudo 依赖 |

调研结论（102 个竞品功能点、46 张对比表）：
**没有任何一款 Linux 工具能同时把「截图 / 标注 / 贴图 / 录屏 / OCR / 滚动长截图」六件事都做好。**
SnapForge 就是来补这个空缺的 —— 不是又一个截图工具，而是把上述工具的优点**集成于一体**。

---

## 功能一览

### 截图
- **区域截图**：全屏冻结后拖拽选择，带放大镜、像素级取色器、边缘吸附
- **窗口截图**：基于 EWMH `_NET_CLIENT_LIST_STACKING` 枚举窗口，悬停自动高亮，**用 XComposite 抓未被遮挡的窗口内容**（被其他窗口压住也能抓到完整窗口）
- **全屏 / 单屏截图**：多显示器下可一键只截某一块屏
- **延时截图** / **上次区域重截** / **剪贴板导入**
- 多显示器、HiDPI 混合缩放正确处理（内部统一使用虚拟桌面**原生像素**坐标系）

### 就地标注（12 种工具，两级工具条）

工具条是**两级结构**：主行放 6 组工具 + 输出动作，二级**属性条**随当前工具变化，
只显示这个工具真正用得上的属性。

* **同类工具收进一个按钮**（矩形/椭圆、箭头/直线、画笔/荧光笔、马赛克/模糊/色块/聚光灯），
  按钮右下角有小三角提示还有同族工具
* **点击规则**：未激活时点一下 = 用当前成员；**已激活时再点 = 展开同族**（右键也可以）
* **属性条**：矩形给颜色/粗细/填充/填充浓度/不透明度/圆角，箭头额外给箭头样式，
  文字给字号/加粗/斜体/描边/底色 —— 每个工具都有各自该有的属性
* **每个工具记住自己的样式**：矩形用红色粗线、文字用白色细体，互不干扰
  （Flameshot 的 `drawThickness` 被所有工具共用导致「切工具后粗细被重置」，
  社区为此开了多个工单；这里默认就是隔离的）

### 标注工具明细
矩形、椭圆、箭头、直线、画笔、荧光笔、文字、序号、马赛克、模糊、色块遮挡、聚光灯

- 在遮罩上直接画，**不用先开编辑器**；写入后可继续选中、移动、缩放、改色改粗细
- 撤销/重做、单键切换工具（`R`/`E`/`A`/`L`/`P`/`H`/`T`/`N`/`M`/`B`/`D`/`V`）
- 马赛克/模糊从**原图采样**，不会把已画的标注再打码
- 序号自动递增；`Shift` 约束正方形与 45° 直线

### 编辑器
- 裁剪、旋转 90°（连续）、水平/垂直翻转、等比缩放，**全部可撤销**（裁剪的撤销是无损贴回原画布）
- 指针、选框、8 向手柄、悬停高亮、右键层级调整、方向键微调（`Shift` 加速）
- **美化外框**：圆角 / 内边距 / 阴影 / 背景（渐变、纯色、毛玻璃、透明、壁纸），6 套渐变预设
- **水印**：文字或图片、九宫格定位、透明度、描边可读性、平铺防搬运
- 导出 PNG / JPEG / WebP / BMP / TIFF，质量可调，文件名模板支持 `{date} {time} {datetime} {seq} {app} {type}`

<img src="docs/images/04-编辑器-多工具标注.png" alt="编辑器" width="820">

### 贴图钉屏
把截图"钉"在屏幕上当参考：拖动、滚轮缩放、`Ctrl+滚轮`调透明度、`Shift+滚轮`旋转、边缘拉伸手柄、
悬停浮出小工具条、右键菜单（复制/保存/OCR/进编辑器/穿透/置顶/关闭）、
**鼠标穿透**、多张贴图自动吸附对齐、退出后可恢复上次的贴图。

### GIF 编辑器（借鉴 ScreenToGif）
录屏选 **GIF 格式**，停止后**自动进入 GIF 编辑器**；图库里任何 `.gif` 右键
「用 GIF 编辑器打开」也能进入。视频（mp4/mkv/webm）同样可以导入裁成 GIF。

* **帧时间线**：底部横向缩略图条，点选即跳帧，**Ctrl/Shift 多选**后一键删段；缩略图分批异步回填，上千帧的长录屏也不卡（帧多时自动换小卡片）；—— 「动图 = 帧的序列」直接画在界面上；
* **播放**：严格按每帧各自的延时回放（QTimer 逐帧重设间隔），上一帧/下一帧步进；
* **帧操作**（全部可撤销）：删除选中帧 / 多选删段、**删除重复帧**（智能精简：连续相同帧合并成一帧 + 更长的延时，观感不变、体积大降 —— ScreenToGif 的 Reduce Frame Count）、反转、前移/后移、逐帧延时（毫秒，可一键应用到全部）、**变速（0.25×–4×）**、**均匀延时**、**隔帧抽稀**（总时长不变）、**缩放（自定义宽度，只缩不放）**；
* **裁剪**：预览图上直接拖框（快捷键 `C`，Enter/双击确认、Esc 取消）—— 录多了黑边/无关区域随手裁掉；
* **导出**：四档质量（本机装有 [gifski](https://gif.ski) 时默认**极致**：逐帧调色板 + 多线程流水线，实测体积只有全局调色板的 1/4；否则默认最佳 256 色 diff 统计 / 良好 128 色 / 最快 PIL 兜底，文案标明差异），循环次数可调；无 ffmpeg 时自动退化为 PIL 导出。

### 滚动长截图（**你滚，我们拼**）
框选内容区 → **你自己滚动鼠标滚轮** → 实时看到长图长起来 → 点「完成」。
我们**不会**替你合成滚轮事件 —— 那在 Linux 上不可靠（滚动事件的语义随工具包而异，
而且全屏遮罩会抢走目标窗口的焦点）。PixPin 3.5.2.2 专门为此加了默认开启的
「鼠标穿透」，正说明「事件必须送达目标窗口」是必要条件。

因此 SnapForge **不盖全屏遮罩**：只放一个小控制面板，并尽量摆在选区之外。
目标窗口保持焦点、滚轮自然送达、抓帧天然干净 —— 三个问题一次解决。

算法走的是与 ShareX / GoFullPage /
deepin / PixPin 交叉验证后的**观测式静止抓帧**路线：

| 能力 | 说明 |
| --- | --- |
| 抓帧 | **画面静止 0.25s 后才抓**（20fps 巡检抽样）：滚多快都无所谓——快滚只是步进变大，每一帧都是干净的整数偏移帧。撕裂帧/亚像素/模糊帧从物理上不存在 |
| 抓帧通道 | **XShm 共享内存零拷贝**（实测 0.41 ms/帧 vs `XGetImage` 1.91 ms，**4.63×**），自动降级 |
| 位移估计 | 全范围 `TM_CCOEFF_NORMED` 模板匹配 + **模板级联**（140→70→35px，快滚大步进自动换小模板）+ **多峰候选残差仲裁**（选残差最小者，周期内容的同相位假峰骗不过） |
| 固定元素 | 吸顶/吸底自动检测（稳定帧逐行比对），从模板与画布中**裁掉、末尾还原一次**——长图里导航栏只出现一次 |
| 抗错 | 每次拼接前与画布做 **BGR 逐像素一致性验证**（全局唯一对齐，滚动方向反转的假峰被当场识破并转为回滚）；帧间 ±2 灰阶噪声不敏感 |
| 回滚 | 用户往回滚时画布**游标回退**（不拼重），回滚帧内容整帧补齐；停手帧不会被误判成回滚 |
| 缺口 | 连续 3 次匹配失败才插**看得见的橙色缺口带**——宁可让你看见缺失，也不静默少一块 |
| 判停 | 连续 2 帧相同提示"可能到底"（是提示不是终态，继续滚立即恢复） |

![用户驱动滚动长截图](docs/images/15-长截图-用户驱动.png)

控制面板始终摆在**选区之外**，所以目标窗口一直保持可交互；面板里的缩略图是
**实时拼接结果**（降采样，不是全尺寸图），尺寸按物理像素计，三色状态灯
（绿=拼上 / 黄=拼上但不确定 / 红=没对上）让你余光就能看到每一滚的结果。

实测（合成真值页，端到端，`tests/test_scroll_engine.py`）：慢滚/快滚/混合 45 帧/
周期页/回滚/吸顶/吸底/噪声容差等 12 个场景**全部与真值逐像素一致**（平均差 0.000）。

> 自动滚动模式已删除：注入滚轮在 Linux 上不可靠（焦点/语义问题），
> ShareX v16 的同类实现也因"强制滚到底"被大量投诉回退。

### 录屏
ffmpeg 驱动，区域或全屏录制：MP4 / MKV / WebM / **GIF 动图**，
**画质三档（高清文字 / 平衡 / 小体积）**、帧率、CRF 质量、编码预设、
**硬件编码自动探测**（VAAPI / NVENC）、系统声音 + 麦克风混音、鼠标光标、倒计时、
录制中浮动控制条（计时/暂停/停止）、自动停止时长、选区红框。
GIF 走高保真中间流（crf 18 + yuv444p 保文字边缘，NVENC 在场走硬件编码），
收尾自动选 **gifski 逐帧调色板**（装了 gifski：快一倍、体积 1/4，带进度条）
否则 bayer 细点阵两遍法，默认**原始尺寸不缩放** —— 录文档/代码不再糊字。

### OCR 取字（两种模式）

**① 本地引擎（默认，完全离线）** —— RapidOCR 把 PP-OCR 的检测/方向分类/识别三个
ONNX 模型直接打在 wheel 里，共 16MB，**无需联网、无需系统依赖、无需下载模型**；
也支持 Tesseract（含语言包检测与安装提示）。支持图像增强预处理提升小字识别率。

**② 多模态大模型（可选，输出 Markdown）** —— 把截图交给视觉大模型理解，
不只是识别文字，还能还原**版面结构**：标题层级、有序/无序列表、表格、
代码块、引用、加粗斜体、多栏阅读顺序，直接输出规范的 Markdown。

本地 OCR 与它的区别是本质性的：前者做「检测文本框 → 逐个认字」，得到的是一堆
**没有结构的行**；后者看**整张图**，因此知道哪一行是标题、哪几行构成一个表格。

| | 本地引擎 | 多模态大模型 |
|---|---|---|
| 版面结构 | ✗ 只有行 | ✓ 标题/列表/表格/代码块 |
| 输出 | 纯文本 | **Markdown** |
| 联网 | 不需要 | 需要（或用本地 Ollama） |
| 速度 | 0.5~1.4s | 1~30s（取决于模型） |
| 隐私 | 不出本机 | 截图会发给服务商（Ollama 除外） |

支持的服务商：**OpenAI 兼容协议**（OpenAI / DeepSeek / 通义千问 / 智谱 / Moonshot /
vLLM / LM Studio）、**Anthropic Claude**、**Ollama**（本地模型，数据不出本机）。

配置（设置 → 文字识别 → 多模态大模型，或环境变量）::

    export SNAPFORGE_VLM_API_KEY=sk-xxx     # 推荐用环境变量，避免明文落盘
    snapforge settings --set ocr.backend=vlm \
                       --set ocr.vlm_provider=openai \
                       --set ocr.vlm_model=gpt-4o

本地模型（数据不出本机）::

    ollama pull qwen2.5vl:7b
    snapforge settings --set ocr.backend=vlm --set ocr.vlm_provider=ollama \
                       --set ocr.vlm_model=qwen2.5vl:7b

命令行直接出 Markdown::

    snapforge ocr --file report.png --markdown

**安全与降级**：``auto`` 后端**只会在本地引擎里挑**，配了 Key 也不会偷偷把截图发出去——
要用大模型必须显式选择。大模型失败（断网/Key 失效/限流）时会**自动回退到本地识别**，
保证「至少能出字」，并在结果里说明这次是本地识别的、没有 Markdown 结构。

### 截图库 / 托盘 / 命令行
- SQLite 历史库：响应式卡片网格、
  悬停操作条（复制/贴图/编辑/OCR/更多）、右侧详情面板（预览 + 元数据 + OCR 摘要）、
  批量模式与上下文操作条、空库/无结果/加载中/原图丢失四种状态、分段类型筛选、
  全文搜索（含 OCR 文本，带去抖）、收藏、清理策略
- 系统托盘常驻 + 15 个可自定义**全局快捷键**（XGrabKey 实现，不依赖 D-Bus）
- 单实例 + IPC：第二次启动或脚本调用会转发给已运行实例并**取回结果**
- 完整的 CLI 与 `--json` 输出，方便脚本化

---

## 界面预览

> 主界面（截图库、设置）已迁移到 **QtQuick/QML**，见 [技术选型](#为什么前端用-qml-而不是-electron--flutter)。

| 截图遮罩与就地标注 | 截图库 |
|---|---|
| ![遮罩](docs/images/01-截图遮罩与就地标注.png) | ![截图库](docs/images/07-截图库.png) |

| 编辑器 · 美化 | 设置 |
|---|---|
| ![美化](docs/images/05-编辑器-美化面板.png) | ![设置](docs/images/08-设置-通用.png) |

| 贴图钉屏 | OCR 取字 |
|---|---|
| ![贴图](docs/images/09-贴图钉屏.png) | ![OCR](docs/images/10-OCR取字.png) |

> 以上截图由 `python3 tools/make_screenshots.py` 从**真实运行的程序**离屏渲染生成，可随时重新生成。

---

## 安装

四种分发形式，产物都在 `dist/`：

| 形式 | 构建命令 | 产物大小 | 适合 |
|---|---|---|---|
| 用户级安装脚本 | `bash packaging/install.sh` | — | 推荐：零 sudo，装到 `~/.local`，含桌面项+图标 |
| Debian 包 | `bash packaging/build_deb.sh` | ~860 KB | Ubuntu/Debian，`sudo apt install ./snapforge_1.0.0_all.deb` |
| AppImage | `bash packaging/build_appimage.sh` | ~1.3 MB | 便携单文件，拷到哪都能跑 |
| Python 包 | `bash packaging/build_wheel.sh` | ~490 KB | 已有 pip/conda 环境或虚拟环境 |


### 关于运行环境：使用独立的 uv venv，不依赖系统 / conda 的 Python

SnapForge 用一个**隔离的 uv venv** 运行，原因是实测出来的：

* conda 环境里用 pip 装 `PySide6-Addons` 会与 conda 自带的 Qt6 二进制冲突 ——
  QtWebEngine **一 import 就段错误**；
* conda 的 `shiboken6` 没有 `RECORD` 文件，pip 连覆盖都做不到；
* 系统 Python 是否装了 PySide6、装的是哪个版本，完全不可控。

所以安装脚本会（按顺序）：

1. 复用 `~/.local/share/snapforge/.venv`（已存在时）；
2. 复用**项目目录下的 `.venv`**（从源码安装时，省掉近 1GB 重复下载）；
3. 用 `uv venv --python 3.12` 建一个全新隔离环境，并从镜像装依赖。

手工准备（等价于安装脚本做的事）::

    curl -LsSf https://astral.sh/uv/install.sh | sh   # 没装 uv 的话
    uv venv --python 3.12 .venv
    uv pip install --python .venv/bin/python "PySide6==6.9.2" Pillow numpy opencv-python-headless
    uv pip install --python .venv/bin/python rapidocr-onnxruntime   # 可选：离线 OCR

### 方式一：用户级安装脚本（推荐，**不需要 sudo**）

```bash
git clone https://github.com/snapforge/snapforge.git
cd snapforge
bash packaging/install.sh
```

安装到 `~/.local`，包含启动器、桌面菜单项（含 8 个右键动作）与全尺寸图标。

```bash
PREFIX=/opt/snapforge bash packaging/install.sh   # 自定义前缀
bash packaging/install.sh --uninstall             # 卸载（保留配置与历史）
SNAPFORGE_PYTHON=/path/to/python bash packaging/install.sh   # 指定解释器
```

### 方式二：.deb 包（适合 Debian / Ubuntu）

```bash
bash packaging/build_deb.sh        # 产出 dist/snapforge_1.0.0_all.deb
sudo apt install ./dist/snapforge_1.0.0_all.deb   # apt 会自动补依赖
```

### 方式三：AppImage（便携单文件）

```bash
bash packaging/build_appimage.sh   # 产出 dist/SnapForge-1.0.0-x86_64.AppImage
./dist/SnapForge-1.0.0-x86_64.AppImage --help
```

> AppImage 约 650 KB：它打包 SnapForge 本体，运行时使用宿主机上带 PySide6 的 Python；
> 找不到时会打印明确的安装指引。需要完全自包含可加 `BUNDLE_PYTHON=1` 重新构建（体积会到数百 MB）。

### 方式四：Python 包（pip / 虚拟环境）

```bash
bash packaging/build_wheel.sh          # 产出 dist/snapforge-1.0.0-py3-none-any.whl + .tar.gz
python3 -m pip install dist/snapforge-1.0.0-py3-none-any.whl
snapforge --install-desktop            # 装完补一下桌面项与图标
```

### 方式五：从源码运行

```bash
python3 -m pip install --user PySide6 Pillow
python3 -m snapforge --help
```

### 可选增强（缺失只影响对应功能，不影响主流程）

| 能力 | 安装方式 | 缺失后果 |
|---|---|---|
| 录屏 | `sudo apt install ffmpeg` | 录屏功能自动隐藏并提示 |
| 滚动长截图加速 | `python3 -m pip install numpy opencv-python-headless` | 回退到纯 Python 拼接（慢但仍可用） |
| OCR 取字 | `python3 -m pip install rapidocr-onnxruntime` | 提示改用 Tesseract 或安装命令 |
| OCR（系统引擎） | `sudo apt install tesseract-ocr tesseract-ocr-chi-sim` | 同上 |
| 全局快捷键 / 窗口识别 | X11 会话（自带 libX11/libXtst/libXfixes） | Wayland 下降级，见[常见问题](#常见问题) |

安装后可自检：

```bash
snapforge info
```

```
闪构 SnapForge v1.0.0
  会话类型   : x11
  桌面环境   : KDE Plasma
  原生抓屏   : ✓
  窗口识别   : ✓
  全局快捷键 : ✓
  模拟输入   : ✓（长截图需要）
  录屏       : ✓  音频 ✓
  OCR        : ✓（rapidocr=True tesseract=False）
  可用编码器 : libx264, libx265, libvpx-vp9, h264_vaapi, h264_nvenc, hevc_vaapi, hevc_nvenc, gif
```

---

## 5 分钟上手

1. **按 `Ctrl+Alt+A`**（或托盘图标 → 区域截图）：屏幕冻结，出现截图遮罩。
2. **拖拽选择区域**——放大镜会跟随光标显示像素与色值；鼠标悬停时**自动高亮整个窗口**，单击即选中该窗口。
3. **就地标注**：直接点工具条上的工具画就行，画错了 `Ctrl+Z`。
4. **选一个动作**：
   - `Enter` / `Ctrl+C` → 复制到剪贴板（同时把文件路径也写进去，粘到聊天工具是图、粘到终端是路径）
   - `Ctrl+S` → 保存到设置里的目录
   - `Ctrl+D` → 贴到屏幕上
   - `Ctrl+E` → 进编辑器精修（裁剪/美化/水印/导出）
   - `Ctrl+T` → 提取图中文字
   - 双写 `Ctrl+Alt+L` → 滚动长截图
   - `Ctrl+Alt+S` → 区域录屏
5. **`Ctrl+Alt+H`** 打开截图库，找回历史截图。

---

## 默认快捷键

全局快捷键（X11 下由 `XGrabKey` 注册，可在 **设置 → 快捷键** 里逐条修改，留空则不注册）：

| 功能 | 默认组合 | 功能 | 默认组合 |
|---|---|---|---|
| 区域截图 | `Ctrl+Alt+A` | 区域录屏 | `Ctrl+Alt+S` |
| 全屏截图 | `Ctrl+Alt+F` | 全屏录屏 | `Ctrl+Alt+Shift+S` |
| 窗口截图 | `Ctrl+Alt+W` | 开始/停止录制 | `Ctrl+Alt+P` |
| 重复上次区域 | `Ctrl+Alt+R` | 滚动长截图 | `Ctrl+Alt+L` |
| 延时截图 | `Ctrl+Alt+D` | OCR 取字 | `Ctrl+Alt+O` |
| 贴图（剪贴板） | `Ctrl+Alt+V` | OCR（剪贴板） | `Ctrl+Alt+Shift+O` |
| 打开截图库 | `Ctrl+Alt+H` | 打开设置 | `Ctrl+Alt+,` |
| 显示/隐藏全部贴图 | `Ctrl+Alt+X` | | |

> 快捷键与系统或其它程序冲突时会被占用方"抢先"，SnapForge 会把它记为注册失败并写入日志
> （`设置 → 快捷键` 页底部也有冲突提示）。换一个组合即可。

截图遮罩内（无需记忆，工具条上有提示）：

| 按键 | 作用 | 按键 | 作用 |
|---|---|---|---|
| `R` / `E` / `A` / `L` | 矩形 / 椭圆 / 箭头 / 直线 | `Ctrl+C` | 复制到剪贴板 |
| `P` / `H` | 画笔 / 荧光笔 | `Ctrl+S` | 保存 |
| `T` / `N` | 文字 / 序号 | `Ctrl+E` | 进编辑器 |
| `M` / `B` / `D` | 马赛克 / 模糊 / 色块遮挡 | `Ctrl+T` / `Ctrl+P` | 贴到屏幕 |
| `V` | 选择/移动已画标注 | `Ctrl+O` / `O` | 提取文字 (OCR) |
| `Ctrl+A` | 全选当前屏幕 | `Ctrl+R` | 开始录屏 |
| `Ctrl+Z` / `Ctrl+Shift+Z` / `Ctrl+Y` | 撤销 / 重做 | `Ctrl+L` | 滚动长截图 |
| `Tab` | 切换"悬停识别窗口"模式 | `Delete` | 删除选中标注 |
| `Enter` | 确认（默认复制） | `←↑→↓` | 微调选区（`Shift` 加速） |
| `Esc` | 取消截图 | | |

编辑器内：`Ctrl+C/S/Shift+S` 复制/保存/另存为，`Ctrl+Z` / `Ctrl+Y` 撤销重做，
`Ctrl+0` 适应窗口、`Ctrl+1` 实际大小、`Ctrl++/-` 缩放，`Ctrl+B` 显示/隐藏侧栏，`C` 裁剪，`Delete` 删除标注。

贴图内：滚轮缩放、`Ctrl+滚轮` 透明度、`Shift+滚轮` 旋转、`Ctrl+C/S` 复制/保存、`Esc` 关闭、方向键微调。

---

## 命令行接口

```bash
snapforge --help          # 总览
snapforge info            # 环境与能力自检
snapforge version
```

### 截图

```bash
snapforge capture --mode region                 # 交互式区域截图（会转发给托盘实例）
snapforge capture --mode window                 # 当前活动窗口
snapforge capture --mode full -o ~/shot.png     # 全屏并指定输出
snapforge capture --region 100,100,800,600      # 直接抓指定区域（无需交互，适合脚本）
snapforge capture --mode monitor --monitor 1    # 指定显示器
snapforge capture -d 5 --json                   # 延时 5 秒，JSON 输出
snapforge capture --screen HDMI-1-0             # 只在那块屏上选（多显示器，见下）
```

`--json` 输出便于脚本消费：

```json
{"ok": true, "path": "/home/u/Pictures/SnapForge/SnapForge_20240914_120000.png",
 "size": [800, 600], "rect": [100, 100, 800, 600], "kind": "region", "window": null}
```

### 录屏

```bash
snapforge record --pick-region                  # 交互选区域后录制
snapforge record -t 10 -o demo.mp4              # 录 10 秒
snapforge record --region 0,0,1280,720 --fps 60 --audio system
snapforge record --format gif -t 6              # 直接录 GIF
```

### 取字

```bash
snapforge ocr --pick-region                     # 交互选框后识别
snapforge ocr --file screenshot.png --json
snapforge ocr --clipboard                       # 识别剪贴板里的图
snapforge ocr --region 0,0,600,200 --lang chi_sim+eng
```

### 长截图

```bash
snapforge scroll --region-picker                # 交互选区域后滚动拼接
snapforge scroll --region 0,0,900,420 -o long.png
```

CLI 路径会用 XTest 合成滚轮（脚本化场景）；桌面交互走「用户自己滚」的引擎。

### 其它

```bash
snapforge pin --file shot.png                   # 把图片贴到屏幕上
snapforge history --limit 10                    # 看历史
snapforge history --search 发票 --json
snapforge settings --get save.format
snapforge settings --set general.theme=light --set save.format=webp
snapforge --tray                                # 托盘常驻，不弹主窗口
snapforge --settings                            # 直接打开设置
```

---

## 系统托盘与常驻

SnapForge 是**托盘常驻型**工具：关掉所有窗口它依然在后台待命，按快捷键随时可用。

### 图标在哪

启动后图标出现在**任务栏右下角的系统托盘**里。KDE Plasma、GNOME（需 AppIndicator 扩展）、
Xfce、Cinnamon、MATE 都支持；实现走的是现代 **StatusNotifierItem (D-Bus)** 协议，
不是老式的 XEmbed，所以在 Plasma 6 上也能正常显示（已实测：`Id=SnapForge` 注册于
`org.kde.StatusNotifierWatcher`）。

> **没看到图标？** KDE 默认把新出现的托盘图标收进"展开的小箭头"里，
> 点任务栏右下角的 `∧` 箭头就能看到。
> 想让它常驻可见：**右键托盘 → 配置系统托盘 → 条目 → 找到 SnapForge → 可见性改为"始终显示"**。
> 也可以运行 `snapforge settings --set general.show_tray_icon=true` 确认图标开关是开着的。

### 托盘能做什么

| 操作 | 效果 |
|---|---|
| 左键单击 | 直接开始区域截图（和截图工具的习惯一致） |
| 双击 | 打开截图库主窗口 |
| 右键 | 完整菜单：区域/窗口/全屏/上次区域/延时截图、从剪贴板导入、区域录屏、长截图、取字、显示隐藏主窗口、截图库、设置、贴图管理（含穿透开关）、关于、退出 |

### 常驻与自启

```bash
snapforge --tray                        # 只驻留托盘，不弹主窗口
snapforge settings --set general.autostart=true    # 开机自动驻留托盘
```

- 关掉主窗口**不会退出程序**，会提示一次"仍在后台常驻"；想真正退出用托盘菜单的「退出」。
- 开机自启写的是 `~/.config/autostart/snapforge.desktop`（XDG 标准，各桌面通用），
  `Exec` 带 `--tray`；想取消就 `snapforge settings --set general.autostart=false`。
- **万一桌面环境没有托盘**：程序会自动退化成普通窗口应用（关掉窗口即退出），
  并打印一条明确日志，不会出现"进程还在但谁也找不到"的隐身状态。

---

## 多显示器

默认**在所有屏幕上**显示截图遮罩，一条选区可以跨屏。

如果只想在某一屏上操作（例如 3 屏工作台里只想动某一块）：

```bash
snapforge capture --screen HDMI-1-0     # 指定屏幕名（xrandr 里的名字）
snapforge capture --screen 1            # 或按序号
snapforge capture --screen cursor       # 光标所在屏
snapforge capture --screen primary      # 主屏
```

也可以设成默认（写入配置后所有截图流程都生效）：

```bash
snapforge settings --set capture.overlay_monitor=HDMI-1-0
```

限定屏幕后，遮罩只会出现在那块屏上，选区被限制在该屏内（拖到屏幕外会被自动裁住），
全屏截图的含义也变成"只截这块屏"。

---

## 配置文件与数据目录

| 用途 | 路径 | 说明 |
|---|---|---|
| 配置 | `${XDG_CONFIG_HOME:-~/.config}/snapforge/config.json` | 原子写入，损坏时自动备份为 `.broken-*` 并回落默认值 |
| 历史原图 | `${XDG_DATA_HOME:-~/.local/share}/snapforge/history/` | 可用文件管理器直接管理 |
| 历史索引 | `…/snapforge/history.db` | SQLite（WAL 模式） |
| 缩略图 | `${XDG_CACHE_HOME:-~/.cache}/snapforge/thumbs/` | 可安全删除 |
| 日志 | `…/snapforge/logs/snapforge.log` | 轮转日志，`snapforge --log DEBUG` 可开调试 |
| 贴图状态 | `…/snapforge/pins.json` | 退出后在下次启动恢复贴图 |

所有路径都可用环境变量 `SNAPFORGE_HOME` 整体重定向（便于测试与便携部署）。
配置也能直接命令行改：`snapforge settings --set section.field=value`。

---

## 设计取舍

几个值得说明的工程决定：

**为什么用 ctypes 直接调 libX11，而不是 python-xlib / mss？**
抓屏是热点路径。原生 X11 抓一张 2560×1440 约 32 ms、整块 4480×2880 虚拟桌面约 80–130 ms，
比走 Python 层封装快数倍，也避免了额外依赖；代价是要自己处理 Xlib 的内存与错误语义
（`XFree` 必须配对、`XClassHint` 字段必须是 `c_void_p` 而不能是 `c_char_p`，否则会 `munmap_chunk` 崩溃）。

**为什么遮罩和编辑器都自绘，不用 QGraphicsView？**
两者共用同一套 `ShapeRenderer`，保证"遮罩里看到的"和"编辑器里导出的"像素一致（所见即所得）；
自绘也能精确控制 HiDPI 变换与马赛克的原图采样源。

**为什么坚持零 sudo？**
目标用户是桌面用户，不该为装一个截图工具去动系统包管理器。所有能力都通过
ctypes + 可选 pip 依赖实现；缺 ffmpeg / OCR 引擎时**功能优雅降级并给出可操作提示**，而不是崩掉。

**为什么强调坐标系统一？**
Qt 在 X11 上返回的 `QScreen.geometry()` 是"位置为原生像素、尺寸为逻辑像素"的混合坐标系，
多屏 + HiDPI 下极易错位。项目内部一律使用虚拟桌面**原生像素**，
只在绘制时用 `translate/scale` 换算，这个问题在架构上一次性解决。

**为什么录音暂停是"暂停管道"？**
X11 下用 `SIGSTOP/SIGCONT` 暂停 ffmpeg 进程，恢复后 x11grab 会把排队事件当重复帧补进时间轴，
因此**文件时长与界面计时不一致**（暂停期间界面不计时）。这是已知限制。

---

## 设计系统与性能

界面按 [`docs/09-视觉设计规范v2.md`](docs/09-视觉设计规范v2.md) 重建，**令牌是唯一来源**：

```
design/tokens/*.json  ──(构建期生成，确定性，带 SHA-256)──▶  snapforge/ui/_tokens.py  ──▶  theme.py
```

运行期零文件 IO、零 `design/` 依赖（有测试用 AST 断言这一点），
`tools/gen_theme_tokens.py --check` 可验证生成物与 JSON 同步。

- **对比度在测试里自算**：83 对前景/背景的 WCAG 比值必须达标，改错一个色值测试就会红。
  规范点名的问题实测修复：主按钮白字 3.65 → **4.92**、三级文字 3.63 → **5.15**、
  标签页选中 4.04 → **12.90**、侧栏悬停 4.41 → **12.10**。
- **强调色拆两个令牌**：`accent` 只做文字/图标（深色下 6.78:1），
  `accent_solid` 专供实心填充压白字（4.92:1）。一个令牌无法同时满足两种角色 ——
  白字压在 `accent` 上只有 2.70:1。
- **标注色板** 10 色相对亮度全部落在 [0.10, 0.30]，对纯白与纯黑都 ≥ 3:1，
  并通过 Viénot 色盲模拟（相邻色亮度差 ≥ 0.027，单色视觉下仍可分辨）。
- **局部重绘**：遮罩的光标跟随/标注绘制只脏相关矩形，底图也按脏区域给源矩形。
  实测 `tools/bench_overlay_repaint.py`：整屏 7.43 ms → 局部 **2.52 ms（3.0×）**。

---

## 为什么前端用 QML，而不是 Electron / Flutter

这个问题做过专门调研与**本机实测**，
结论不是偏好，而是被截图工具的硬约束逼出来的：

| | Flutter | Electron | **QtQuick/QML** |
|---|---|---|---|
| override-redirect 窗口 | ✗ 无公开 API | ✗ 只能做 managed 窗口 | **✓ 实测 `yes`** |
| 逐像素透明 | ✗ [#66751](https://github.com/flutter/flutter/issues/66751) 2020 开至今 | ✓ | **✓ 实测** |
| 亚帧输入延迟（放大镜跟随） | ? | ✗ IPC + 合成器 | ✓ 场景图直出 |
| 与 Python 核心集成 | ✗ 需 FFI/进程桥 | ✗ 需进程桥 | ✓ 同进程 |
| 打包增量 | SDK 1.5GB | +150~250MB | **0** |

* **override-redirect 不是锦上添花**：截图遮罩必须绕过窗口管理器，
  否则 KWin 会按面板 strut 把窗口压扁 —— 这正是「任务栏截不到」的成因。
* **Flutter 官方明确不管窗口**：issue #66751 里团队成员原话
  *"Flutter doesn't currently control the window in any way, so making the
  application transparent is out of scope"*，该 issue 挂了 5 年仍是 `c: proposal`。
* **Electron 的 overlay 库自己承认做不到**：[electron-overlay-window#48](https://github.com/SnosMe/electron-overlay-window/issues/48)
  原文 *"On Linux/X11 the overlay is currently a managed window"* ——
  一个**专门做 overlay** 的库都拿不到 override-redirect。
* 既然捕捉面（遮罩/贴图/词条）无论如何都必须留在 Qt，静态界面也用 QML 才能
  **一套技术栈、一种观感**；Electron 只会得到两套 UI 互相打架。

设置界面是**数据驱动**的：`snapforge/ui/settings_spec.py` 一份声明同时驱动 QML 与
QWidget 两套实现，`tests/test_settings_spec.py` 双向校验规格与配置结构，
所以新增配置项不可能"加了但界面上没有"。

---

## 系统要求

| 项目 | 要求 |
|---|---|
| 系统 | Linux（Ubuntu 22.04+ / Debian 12+ / 其它现代发行版） |
| 桌面 | **X11 会话**（KDE Plasma / GNOME / Xfce / Cinnamon / MATE / i3 等） |
| Python | 3.10+（已在 3.13 上验证） |
| 图形 | PySide6 ≥ 6.5（Qt 6） |
| 必需库 | libX11 / libXtst / libXfixes（绝大多数桌面发行版自带） |
| 可选 | ffmpeg（录屏）、numpy + opencv（长截图加速）、rapidocr 或 tesseract（取字） |

**Wayland**：应用可以启动，但能力**大幅降级**——全局快捷键、窗口识别、模拟输入、
滚动长截图不可用；截图/录屏走 XWayland，只能拍到 X11 应用（Wayland 原生窗口
抓不到）；`grim` 回退仅适用于 wlroots 系合成器（Sway/Hyprland），GNOME/KDE 的
Wayland 会话上不可用。SnapForge 会在 `snapforge info` 与界面能力提示里如实汇报，
不会假装支持。**追求完整体验请使用 X11 会话**（Ubuntu 登录界面右下角可切换）。

---

## 常见问题

<details>
<summary><b>按快捷键没反应</b></summary>

1. 确认程序在运行：托盘里应有 SnapForge 图标（`snapforge --tray`）。
2. 跑 `snapforge info` 看「全局快捷键」是否为 ✓（Wayland 下会是 ✗）。
3. 组合被别的程序占用了：`snapforge --log DEBUG` 启动，日志里会写哪一条注册失败；
   或在 `设置 → 快捷键` 页底部查看冲突提示，换一个组合。
</details>

<details>
<summary><b>截图没有声音 / 录屏文件播放无声</b></summary>

- `snapforge info` 看「音频」是否为 ✓；需要 PulseAudio 或 PipeWire。
- `设置 → 录屏 → 音源` 选「系统声音」会录 `pactl` 的 monitor 源；麦克风选「麦克风」。
- 带音频录制开头有 0.3~0.5 秒空档（ffmpeg 打开 pulse 设备耗时），属已知行为。
</details>

<details>
<summary><b>长截图拼不上，或者中途就停了</b></summary>

前提是页面能**整体平移**（滚动时内容整体上移）。以下情况会正确判停而不是拼出重影：
固定布局、内部独立滚动容器、视频/聊天流式更新、滚动条到底。

其它检查项：鼠标要能落在可滚动区域上（程序会把指针移到选区中心再滚动）；
滚动步长不能超过单帧高度的 87.5%；页面动画会让匹配失败，等它停一停再试。
</details>

<details>
<summary><b>OCR 不可用 / 识别不准</b></summary>

- 推荐安装离线引擎：`python3 -m pip install rapidocr-onnxruntime`（中英文，无需联网）。
- 或装系统引擎：`sudo apt install tesseract-ocr tesseract-ocr-chi-sim`。
- 小字识别不准：保持 `设置 → 文字识别 → 图像预处理` 开启（灰度 + 对比度增强 + 放大）。
- RapidOCR 内置模型固定为中英文；日/韩/俄等需要 Tesseract 及其语言包。
</details>

<details>
<summary><b>HiDPI / 多屏下位置错位</b></summary>

请反馈 `snapforge info --json` 与 `xrandr --listmonitors` 的输出。
项目内部已统一到原生像素坐标系，若仍有错位属于环境特例，日志（`--log DEBUG`）里会打印每个遮罩窗口的
逻辑/原生偏移与 dpr，便于定位。
</details>

<details>
<summary><b>全屏录屏把控制条录进去了</b></summary>

X11 没有"窗口排除"机制，全屏录制时控制条必然出现在画面里。请改用**区域录屏**，
或在 `设置 → 录屏` 里关闭「显示浮动控制条」（改用快捷键 `Ctrl+Alt+P` 停止录制）。
</details>

<details>
<summary><b>贴图"看不见"了</b></summary>

可能开了**鼠标穿透**。用 `Ctrl+Alt+X` 显示/隐藏全部贴图，或托盘右键 →「贴图管理 → 关闭鼠标穿透」。
</details>

<details>
<summary><b>粘贴到别处没有图片</b></summary>

SnapForge 复制时同时写入图片、文本路径与文件 URI 三种格式；
若目标程序仍拿不到图片，请确认它在 X11 剪贴板可用（部分沙箱应用需要通过文件路径粘贴）。
也可以先保存成文件再粘贴。
</details>

---

## 开发

```bash
git clone https://github.com/snapforge/snapforge.git
cd snapforge
python3 -m pip install --user -e ".[dev,fast,ocr]"

python3 -m pytest tests/ -q            # 673 passed, 1 skipped（默认 offscreen，无需显示器）
DISPLAY=:0 python3 -m pytest tests/ -q # 额外的真机用例（录屏等）会自动启用

# 滚动长截图端到端（真实窗口 + 真实 XTest 滚轮，自动预检滚轮送达）
xvfb-run -a -s "-screen 0 2560x1440x24" \
  python3 tools/e2e_scroll_capture.py --steps 14 --clicks 5      # CI：虚拟显示，零缺口
DISPLAY=:0 python3 tools/e2e_scroll_capture.py --steps 10 --clicks 3 --max-gaps 2  # 真机

# 已安装实例的增量更新（rsync 同步源码 → 复用 venv → 刷新启动器 → 冒烟验证）
bash packaging/update.sh --check     # 只看差异
bash packaging/update.sh --restart   # 停实例 → 更新 → 重启托盘

python3 -m snapforge --log DEBUG       # 调试运行
python3 tools/dev_capture.py --mode region --screen HDMI-1-0   # 只测遮罩抓屏
python3 tools/gui_smoke.py             # 开一遍所有窗口并做像素校验
python3 tools/make_screenshots.py      # 重新生成文档截图
```

### 目录结构

```
snapforge/
├── core/                 # 与界面无关的领域层
│   ├── x11.py            # ctypes 原生 X11：抓屏/窗口枚举/XTest/XFixes/XGrabKey
│   ├── capture/          # 抓屏后端（原生 X11 / Qt / Wayland）与图像工具
│   ├── annotate.py       # 标注数据模型 + 渲染器（遮罩与编辑器共用）
│   ├── decorate.py       # 美化外框与水印
│   ├── exporter.py       # 导出与格式处理
│   ├── recorder.py       # 录屏（ffmpeg 编排）
│   ├── scrollshot.py     # 滚动长截图与拼接算法
│   ├── ocr/              # OCR 后端（rapidocr / tesseract）
│   ├── history.py        # SQLite 历史库
│   ├── ipc.py            # 单实例与进程间通信
│   ├── config.py         # 配置树（11 个分类）+ 原子读写
│   └── platform.py       # 能力探测
├── ui/                   # 界面层
│   ├── overlay/          # 截图遮罩 + 浮动工具条
│   ├── editor/           # 编辑器窗口 / 画布 / 侧栏面板
│   ├── widgets/          # 主题化控件、无边框窗口、气泡、倒计时…
│   ├── theme.py          # 设计令牌与样式表
│   ├── icons.py          # 104 个内联 SVG 图标
│   └── …                 # 贴图、截图库、设置、OCR、录屏界面
├── app.py                # 应用控制器（托盘/热键/流程编排）
├── cli.py                # 命令行
tests/                    # pytest（默认 offscreen 可跑）
tools/                    # 开发与验证脚本
docs/                     # 调研 / PRD / 架构 / UI 规范 / 手册 / 子系统设计
packaging/                # 安装脚本、deb/AppImage 构建、桌面项、图标生成
```

---

## 文档

完整设计文档（竞品调研、PRD、架构设计、UI/视觉规范、录屏与长截图算法等 13 篇）
由作者本机维护，不随本仓库分发。`docs/images/` 保存 README 引用的配图；
界面截图可用 `python3 tools/make_screenshots.py` 离屏重新生成。

---

## 许可证

[GPL-3.0-or-later](LICENSE)。可自由使用、修改、分发；衍生作品需同样开源。

---

<div align="center">

## English

**SnapForge** is a free and open-source screenshot suite for Linux (X11), bringing
screenshot, annotation, pin-to-screen, screen recording, OCR and scrolling capture
into one tool — the combination that no Linux screenshot utility currently offers.

```bash
bash packaging/install.sh          # user-level install, no sudo required
snapforge info                     # capability self-check
snapforge --help                   # CLI overview
```

Everything (including the UI) speaks Chinese; the codebase and CLI are
documented in Chinese with English identifiers. Released under GPL-3.0-or-later.
Issues and PRs are welcome.

</div>
