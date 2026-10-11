#!/usr/bin/env bash
# 构建 AppImage（便携单文件，双击即用）
#
#   bash packaging/build_appimage.sh
#
# 说明与取舍：
#   AppImage 的“自带所有依赖”理想做法是把 Python 运行时和 PySide6 一起打进去，
#   那会让体积膨胀到 300MB 以上。本脚本采取**折中方案**：把 SnapForge 源码打进
#   AppImage，运行时在宿主上寻找一个可用的 Python（含 PySide6）；找不到时给出
#   明确的中文提示与安装命令。这样单文件仍然便携（约 1MB），也避免重复分发 Qt。
#
#   如需完全自包含，请设置 BUNDLE_PYTHON=1（会用当前解释器所在环境的
#   PySide6 一起打包，体积大但可在没有 Python 的机器上运行，需要 conda/pip 环境）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${VERSION:-$(grep -oP '__version__ = "\K[0-9.]+' "$ROOT/snapforge/__init__.py" | head -1)}"
APPIMAGETOOL="${APPIMAGETOOL:-$HOME/.local/bin/appimagetool}"
BUNDLE_PYTHON="${BUNDLE_PYTHON:-0}"
APPDIR="$ROOT/build/SnapForge.AppDir"
DIST="$ROOT/dist"
PYTHON_BIN="${SNAPFORGE_PYTHON:-$(command -v python3.13 || command -v python3)}"

blue() { printf '\033[1;34m%s\033[0m\n' "$*"; }
green() { printf '\033[1;32m%s\033[0m\n' "$*"; }
die() { printf '\033[1;31m%s\033[0m\n' "$*" >&2; exit 1; }

[[ -x "$APPIMAGETOOL" ]] || die "未找到 appimagetool：$APPIMAGETOOL
可下载：wget -O ~/.local/bin/appimagetool https://github.com/AppImage/AppImageKit/releases/download/continuous/appimagetool-x86_64.AppImage && chmod +x ~/.local/bin/appimagetool"

blue "==> 准备 AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/share/snapforge" "$APPDIR/usr/bin"
for item in snapforge packaging README.md LICENSE pyproject.toml; do
    [[ -e "$ROOT/$item" ]] || continue
    cp -r "$ROOT/$item" "$APPDIR/usr/share/snapforge/"
done
mkdir -p "$APPDIR/usr/share/snapforge/docs"
cp "$ROOT"/docs/*.md "$APPDIR/usr/share/snapforge/docs/" 2>/dev/null || true
find "$APPDIR" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$APPDIR" -name '*.pyc' -delete 2>/dev/null || true

blue "==> 生成图标"
"$PYTHON_BIN" "$APPDIR/usr/share/snapforge/packaging/make_icons.py" \
    "$APPDIR/usr/share/snapforge/packaging/icons" >/dev/null
cp "$APPDIR/usr/share/snapforge/packaging/icons/snapforge.png" "$APPDIR/snapforge.png"
cp "$APPDIR/usr/share/snapforge/packaging/icons/snapforge.png" "$APPDIR/.DirIcon"

if [[ "$BUNDLE_PYTHON" == "1" ]]; then
    blue "==> 打包 Python 运行时（完全自包含，体积较大）"
    PY_ROOT="$("$PYTHON_BIN" -c 'import sys, os; print(os.path.dirname(os.path.dirname(sys.executable)))')"
    SITE="$("$PYTHON_BIN" -c 'import site; print(site.getsitepackages()[0])')"
    mkdir -p "$APPDIR/usr/lib/python" "$APPDIR/usr/lib/site-packages"
    cp -a "$PY_ROOT/bin" "$APPDIR/usr/lib/python/" 2>/dev/null || true
    cp -a "$PY_ROOT/lib" "$APPDIR/usr/lib/python/" 2>/dev/null || true
    for pkg in PySide6 shiboken6 PIL; do
        [[ -d "$SITE/$pkg" ]] && cp -a "$SITE/$pkg" "$APPDIR/usr/lib/site-packages/" || true
    done
    rm -rf "$APPDIR/usr/lib/python/lib/python3"*"/test" 2>/dev/null || true
fi

blue "==> 写入 AppRun"
cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
# SnapForge AppImage 入口：优先用自带的 Python，其次找宿主上带 PySide6 的 Python。
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
APP="$HERE/usr/share/snapforge"

export PYTHONPATH="$APP${PYTHONPATH:+:$PYTHONPATH}"
export SNAPFORGE_INSTALL_DIR="$APP"
export QT_AUTO_SCREEN_SCALE_FACTOR=0

if [[ -x "$HERE/usr/lib/python/bin/python3" ]]; then
    export PYTHONPATH="$HERE/usr/lib/site-packages:$PYTHONPATH"
    exec "$HERE/usr/lib/python/bin/python3" -m snapforge "$@"
fi

if [[ -n "${SNAPFORGE_PYTHON:-}" ]]; then
    exec "$SNAPFORGE_PYTHON" -m snapforge "$@"
fi

for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c "import PySide6" >/dev/null 2>&1; then
        exec "$candidate" -m snapforge "$@"
    fi
done

cat >&2 <<'MSG'
SnapForge 需要 Python3 与 PySide6（Qt6）才能运行，但本机没找到。

任选一种方式：
  1) 用 pip 安装到用户目录：
       python3 -m pip install --user PySide6 Pillow
  2) 用系统包管理器（Ubuntu/Debian）：
       sudo apt install python3-pyside6.qtwidgets python3-pil
  3) 已经装了别处的 Python，可以指定：
       SNAPFORGE_PYTHON=/path/to/python ./SnapForge-x86_64.AppImage

另外可选（缺失只影响对应功能）：
  录屏： sudo apt install ffmpeg
  取字： python3 -m pip install --user rapidocr-onnxruntime
MSG
exit 127
EOF
chmod +x "$APPDIR/AppRun"

cat > "$APPDIR/snapforge.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=SnapForge
Name[zh_CN]=闪构
Comment=Screenshot, annotation, pin, recording and OCR suite
Comment[zh_CN]=截图 · 标注 · 贴图 · 录屏 · 取字一体化工具
Exec=snapforge
Icon=snapforge
Terminal=false
Categories=Graphics;Utility;
EOF

blue "==> 调用 appimagetool 打包"
mkdir -p "$DIST"
OUT="$DIST/SnapForge-${VERSION}-x86_64.AppImage"
cd "$ROOT"
if ARCH=x86_64 "$APPIMAGETOOL" --no-appstream "$APPDIR" "$OUT" 2>/tmp/appimagetool.log; then
    chmod +x "$OUT"
    green "已生成 $OUT（$(du -h "$OUT" | cut -f1)）"
    "$OUT" --help >/dev/null 2>&1 && green "AppImage 自检：可执行 ✓" || true
else
    if grep -qi "fuse" /tmp/appimagetool.log; then
        echo "appimagetool 需要 FUSE，改用解包模式重试…"
        APPIMAGE_EXTRACT_AND_RUN=1 ARCH=x86_64 "$APPIMAGETOOL" --no-appstream "$APPDIR" "$OUT"
        chmod +x "$OUT"
        green "已生成 $OUT（$(du -h "$OUT" | cut -f1)）"
    else
        cat /tmp/appimagetool.log
        die "appimagetool 打包失败"
    fi
fi
echo
echo "运行：./$(basename "$OUT") --help"
