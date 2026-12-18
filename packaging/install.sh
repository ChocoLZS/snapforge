#!/usr/bin/env bash
# SnapForge 用户级安装脚本（无需 sudo，全部落在 ~/.local 下）
#
#   bash packaging/install.sh              安装（默认前缀 ~/.local）
#   PREFIX=/opt/snapforge bash packaging/install.sh   自定义前缀
#   bash packaging/install.sh --uninstall   卸载（保留用户配置与截图历史）
#
# 安装内容：
#   $PREFIX/share/snapforge/       程序本体（源码 + 图标）
#   $PREFIX/bin/snapforge          启动器（自动挑选可用的 Python）
#   ~/.local/share/applications/snapforge.desktop   桌面菜单项 + 右键动作
#   ~/.local/share/icons/hicolor/*/apps/snapforge.png  各尺寸图标
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"
APP_DIR="$PREFIX/share/snapforge"
BIN_DIR="$PREFIX/bin"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor"

blue() { printf '\033[1;34m%s\033[0m\n' "$*"; }
green() { printf '\033[1;32m%s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m%s\033[0m\n' "$*"; }
die() { printf '\033[1;31m%s\033[0m\n' "$*" >&2; exit 1; }

uninstall() {
    blue "==> 卸载 SnapForge"
    rm -rf "$APP_DIR"
    rm -f "$BIN_DIR/snapforge"
    rm -f "$DESKTOP_DIR/snapforge.desktop"
    for size in 16 24 32 48 64 128 256 512; do
        rm -f "$ICON_ROOT/${size}x${size}/apps/snapforge.png"
    done
    command -v update-desktop-database >/dev/null && update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
    command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -f -t "$ICON_ROOT" 2>/dev/null || true
    green "已卸载程序文件。用户配置与截图历史仍保留在："
    echo "  配置：${XDG_CONFIG_HOME:-$HOME/.config}/snapforge"
    echo "  数据：${XDG_DATA_HOME:-$HOME/.local/share}/snapforge"
    exit 0
}

[[ "${1:-}" == "--uninstall" || "${1:-}" == "-u" ]] && uninstall

blue "==> 准备运行环境"
# 优先使用**项目自带的 uv venv**（$APP_DIR/.venv）。
#
# 为什么不直接用系统/conda 的 Python：实测 conda 环境里 pip 装 PySide6-Addons
# 会与 conda 自带的 Qt6 二进制冲突 —— QtWebEngine 一 import 就段错误，
# 而 conda 的 shiboken6 没有 RECORD 文件，pip 连覆盖都做不到。
# 一个隔离的 venv 是唯一干净的解法，顺带也让「装了什么」完全可复现。
VENV_DIR="$APP_DIR/.venv"
PYTHON_BIN="${SNAPFORGE_PYTHON:-}"

if [[ -z "$PYTHON_BIN" && -x "$VENV_DIR/bin/python" ]]; then
    PYTHON_BIN="$VENV_DIR/bin/python"
    green "  复用已有 venv：$VENV_DIR"
fi

# 从源码目录安装时优先用**项目自己的 venv**（$ROOT/.venv）：
# 这样既不用重新下载近 1GB 依赖，也与「项目自带隔离环境」的约定一致。
if [[ -z "$PYTHON_BIN" && -x "$ROOT/.venv/bin/python" ]] \
   && "$ROOT/.venv/bin/python" -c "import PySide6" >/dev/null 2>&1; then
    PYTHON_BIN="$ROOT/.venv/bin/python"
    green "  复用项目 venv：$ROOT/.venv"
    warn "  注意：该解释器位于源码目录，移动或删除源码目录后需重新运行本脚本"
fi

if [[ -z "$PYTHON_BIN" ]]; then
    # 用 uv 建 venv（uv 自带 Python 下载，不依赖系统装了哪个版本）
    if command -v uv >/dev/null 2>&1; then
        green "  用 uv 创建隔离环境（不使用系统 / conda 的 Python，避免依赖打架）"
        uv venv --python 3.12 "$VENV_DIR" >/dev/null 2>&1 || true
        if [[ -x "$VENV_DIR/bin/python" ]]; then
            blue "  安装依赖（PySide6 / Pillow / numpy / OpenCV）…"
            # 国内镜像更快；失败则回退官方源
            uv pip install --python "$VENV_DIR/bin/python" \
                --index-url "${UV_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}" \
                "PySide6==6.9.2" "Pillow>=9.0" "numpy>=1.24" "opencv-python-headless>=4.8" \
                >/dev/null 2>&1 \
            || uv pip install --python "$VENV_DIR/bin/python" \
                "PySide6==6.9.2" "Pillow>=9.0" "numpy>=1.24" "opencv-python-headless>=4.8" \
                >/dev/null 2>&1 || true
            PYTHON_BIN="$VENV_DIR/bin/python"
        fi
    fi
fi

if [[ -z "$PYTHON_BIN" ]]; then
    warn "没有找到 uv，回退到系统 Python。建议安装 uv 以获得隔离环境："
    warn "  curl -LsSf https://astral.sh/uv/install.sh | sh"
    for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
        if command -v "$candidate" >/dev/null 2>&1 \
           && "$candidate" -c "import PySide6" >/dev/null 2>&1; then
            PYTHON_BIN="$(command -v "$candidate")"
            break
        fi
        [[ -z "${FALLBACK_PY:-}" ]] && FALLBACK_PY="$(command -v "$candidate" 2>/dev/null || true)"
    done
fi

if [[ -z "$PYTHON_BIN" ]]; then
    if [[ -n "${FALLBACK_PY:-}" ]]; then
        die "找到 $FALLBACK_PY 但缺少 PySide6。请先装 uv 后重跑本脚本：curl -LsSf https://astral.sh/uv/install.sh | sh"
    fi
    die "未找到可用的 Python 3。请先安装 uv（推荐）：curl -LsSf https://astral.sh/uv/install.sh | sh"
fi
"$PYTHON_BIN" -c "import PySide6" 2>/dev/null \
    || die "$PYTHON_BIN 缺少 PySide6。若这是系统 Python，请改用 uv venv（重跑本脚本即可）"
green "  使用解释器：$PYTHON_BIN"

# 导入 PySide6 不会加载 Qt 的 xcb 插件，单独检查 X11 运行库。
if ! "$PYTHON_BIN" -c 'import ctypes; ctypes.CDLL("libxcb-cursor.so.0")'; then
    die "Qt 的 X11 插件无法加载 libxcb-cursor.so.0。Debian/Ubuntu 请执行 sudo apt install libxcb-cursor0，其他发行版请安装提供该库的软件包，然后重新运行安装脚本。"
fi

"$PYTHON_BIN" - <<'PY' || true
import importlib.util as u
optional = {
    "numpy": "长截图拼接加速",
    "cv2": "长截图模板匹配（可选）",
    "rapidocr_onnxruntime": "OCR 取字（离线中英文）",
}
for name, why in optional.items():
    mark = "✓" if u.find_spec(name) else "✗"
    print(f"    {mark} {name:22s} {why}")
PY
command -v ffmpeg >/dev/null || warn "  未检测到 ffmpeg —— 录屏功能将不可用（sudo apt install ffmpeg）"

blue "==> 复制程序到 $APP_DIR"
mkdir -p "$APP_DIR" "$BIN_DIR" "$DESKTOP_DIR"
for item in snapforge packaging README.md LICENSE pyproject.toml docs; do
    # -a 保留时间戳：packaging/update.sh 用 rsync 做增量对比，时间戳被刷新
    # 会产生大量「伪差异」（itemize 只有 t 标志），干扰后续更新
    [[ -e "$ROOT/$item" ]] && cp -a "$ROOT/$item" "$APP_DIR/"
done
find "$APP_DIR" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
green "  已复制 $(find "$APP_DIR" -name '*.py' | wc -l) 个 Python 文件"

blue "==> 生成图标"
"$PYTHON_BIN" "$APP_DIR/packaging/make_icons.py" "$APP_DIR/packaging/icons" >/dev/null
for size in 16 24 32 48 64 128 256 512; do
    source_png="$APP_DIR/packaging/icons/snapforge-${size}.png"
    [[ -f "$source_png" ]] || continue
    install -Dm644 "$source_png" "$ICON_ROOT/${size}x${size}/apps/snapforge.png"
    if [[ -f "$APP_DIR/packaging/icons/snapforge-${size}@2x.png" ]]; then
        install -Dm644 "$APP_DIR/packaging/icons/snapforge-${size}@2x.png" \
            "$ICON_ROOT/${size}x${size}@2/apps/snapforge.png"
    fi
done
green "  已安装 $(ls "$ICON_ROOT"/*/apps/snapforge.png 2>/dev/null | wc -l) 个图标尺寸"

blue "==> 安装启动器 $BIN_DIR/snapforge"
cat > "$BIN_DIR/snapforge" <<EOF
#!/usr/bin/env bash
# SnapForge 启动器（由 packaging/install.sh 生成）
export SNAPFORGE_INSTALL_DIR="$APP_DIR"
# 让 python 能找到安装目录里的 snapforge 包（避免污染全局 site-packages）
export PYTHONPATH="$APP_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
cd "\$HOME"
exec "$PYTHON_BIN" -m snapforge "\$@"
EOF
chmod +x "$BIN_DIR/snapforge"

blue "==> 安装桌面菜单项"
install -Dm644 "$APP_DIR/packaging/snapforge.desktop" "$DESKTOP_DIR/snapforge.desktop"
# KDE 的图标目录缓存（icon-cache.kcache）会把"当时有哪些图标"记下来，
# 不清掉的话新装的图标要等重新登录才会被 KIconLoader 看到 —— 这是"任务栏没图标"的常见原因。
rm -f "$HOME/.cache/icon-cache.kcache" 2>/dev/null || true
command -v update-desktop-database >/dev/null && update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -f -t "$ICON_ROOT" 2>/dev/null || true
command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 --noincremental >/dev/null 2>&1 || true
command -v kbuildsycoca5 >/dev/null && kbuildsycoca5 --noincremental >/dev/null 2>&1 || true

if ! echo ":$PATH:" | grep -q ":$BIN_DIR:"; then
    warn "  $BIN_DIR 不在 PATH 中，请把下面这行加入 ~/.bashrc："
    echo "      export PATH=\"$BIN_DIR:\$PATH\""
fi

green ""
green "安装完成！"
echo "  命令行：snapforge --help"
echo "  启动界面：snapforge  （默认打开截图库）"
echo "  托盘常驻：snapforge --tray"
echo "  卸载：bash $APP_DIR/packaging/install.sh --uninstall"
echo ""
echo "首次使用建议："
echo "  1) snapforge info          查看本机能力自检（抓屏/热键/录屏/OCR）"
echo "  2) 按 Ctrl+Alt+A 开始区域截图（可在设置里改快捷键）"
