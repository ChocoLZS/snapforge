#!/usr/bin/env bash
# 构建 .deb 安装包（本机已有 dpkg-deb，无需 sudo 即可**构建**）
#
#   bash packaging/build_deb.sh            产出 dist/snapforge_1.0.0_all.deb
#   VERSION=1.0.1 bash packaging/build_deb.sh
#
# 说明：deb 只打包程序本体，运行依赖通过 Depends 声明；
#      OCR（rapidocr）与长截图加速（numpy/cv2）是可选增强，放在 Suggests 里，
#      这样在最小系统上也能装上主程序。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${VERSION:-$(grep -oP '__version__ = "\K[0-9.]+' "$ROOT/snapforge/__init__.py" | head -1)}"
ARCH="all"
PKG="snapforge"
BUILD="$ROOT/build/deb/${PKG}_${VERSION}_${ARCH}"
DIST="$ROOT/dist"

blue() { printf '\033[1;34m%s\033[0m\n' "$*"; }
green() { printf '\033[1;32m%s\033[0m\n' "$*"; }
die() { printf '\033[1;31m%s\033[0m\n' "$*" >&2; exit 1; }

command -v dpkg-deb >/dev/null || die "未找到 dpkg-deb（sudo apt install dpkg-dev）"
PYTHON_BIN="${SNAPFORGE_PYTHON:-$(command -v python3.13 || command -v python3)}"
"$PYTHON_BIN" -c "import PySide6" 2>/dev/null || die "$PYTHON_BIN 缺少 PySide6"

blue "==> 清理并准备目录 $BUILD"
rm -rf "$BUILD"
mkdir -p "$BUILD/DEBIAN" "$BUILD/usr/bin" "$BUILD/usr/share/$PKG" \
         "$BUILD/usr/share/applications" "$BUILD/usr/share/doc/$PKG"

blue "==> 复制程序文件"
for item in snapforge packaging README.md LICENSE pyproject.toml; do
    [[ -e "$ROOT/$item" ]] || continue
    cp -r "$ROOT/$item" "$BUILD/usr/share/$PKG/"
done
# 文档只带 Markdown：README 用的 4MB 截图没必要塞进安装包
mkdir -p "$BUILD/usr/share/$PKG/docs"
cp "$ROOT"/docs/*.md "$BUILD/usr/share/$PKG/docs/" 2>/dev/null || true
find "$BUILD/usr/share/$PKG" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$BUILD/usr/share/$PKG" -name '*.pyc' -delete 2>/dev/null || true

blue "==> 生成图标"
"$PYTHON_BIN" "$BUILD/usr/share/$PKG/packaging/make_icons.py" \
    "$BUILD/usr/share/$PKG/packaging/icons" >/dev/null
for size in 16 24 32 48 64 128 256 512; do
    src="$BUILD/usr/share/$PKG/packaging/icons/snapforge-${size}.png"
    [[ -f "$src" ]] || continue
    install -Dm644 "$src" "$BUILD/usr/share/icons/hicolor/${size}x${size}/apps/snapforge.png"
    hires="$BUILD/usr/share/$PKG/packaging/icons/snapforge-${size}@2x.png"
    [[ -f "$hires" ]] && install -Dm644 "$hires" \
        "$BUILD/usr/share/icons/hicolor/${size}x${size}@2/apps/snapforge.png"
done

blue "==> 写入启动器与桌面项"
cat > "$BUILD/usr/bin/$PKG" <<'EOF'
#!/usr/bin/env bash
# SnapForge（deb 安装版）
export PYTHONPATH="/usr/share/snapforge${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m snapforge "$@"
EOF
chmod 755 "$BUILD/usr/bin/$PKG"

sed 's|^Exec=snapforge|Exec=/usr/bin/snapforge|; s|^TryExec=snapforge|TryExec=/usr/bin/snapforge|' \
    "$ROOT/packaging/snapforge.desktop" > "$BUILD/usr/share/applications/$PKG.desktop"
chmod 644 "$BUILD/usr/share/applications/$PKG.desktop"

INSTALLED_SIZE="$(du -sk "$BUILD/usr" | cut -f1)"
blue "==> 生成 DEBIAN/control（安装体积 ${INSTALLED_SIZE} KB）"
cat > "$BUILD/DEBIAN/control" <<EOF
Package: $PKG
Version: $VERSION
Section: graphics
Priority: optional
Architecture: $ARCH
Depends: python3 (>= 3.10), python3-pyside6.qtwidgets | python3-pyside2.qtwidgets | python3-pyqt5, python3-pil
Recommends: ffmpeg, xdotool, libx11-6, libxtst6, libxfixes3
Suggests: tesseract-ocr, tesseract-ocr-chi-sim
Installed-Size: $INSTALLED_SIZE
Maintainer: SnapForge Contributors <dev@snapforge.local>
Homepage: https://github.com/snapforge/snapforge
Description: SnapForge - 截图 / 标注 / 贴图 / 录屏 / OCR 一体化工具
 免费开源的 Linux 截图工具，参考 PixPin / iShot / Snipaste 的成熟能力并集于一体：
  * 区域 / 窗口 / 全屏 / 延时 / 上次区域截图，支持多显示器与单屏限定
  * 就地快速标注（矩形、椭圆、箭头、直线、画笔、荧光笔、文字、序号、
    马赛克、模糊、色块遮挡、聚光灯），支持撤销重做
  * 完整编辑器：裁剪、旋转、翻转、缩放、美化外框、水印、导出多格式
  * 贴图钉屏（可拖动 / 缩放 / 旋转 / 调透明度 / 鼠标穿透 / 自动吸附）
  * 滚动长截图（自动拼接，无需手动对齐）
  * 屏幕录屏（ffmpeg，支持系统音与麦克风、GIF 动图）
  * OCR 取字（离线中英文，识别结果可编辑复制）
  * 截图历史库、全局快捷键、托盘常驻、命令行接口
EOF
cat > "$BUILD/DEBIAN/postinst" <<'EOF'
#!/bin/bash
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
echo "SnapForge 已安装。运行 'snapforge --help' 或从应用菜单启动。"
EOF
cat > "$BUILD/DEBIAN/prerm" <<'EOF'
#!/bin/bash
set -e
exit 0
EOF
chmod 755 "$BUILD/DEBIAN/postinst" "$BUILD/DEBIAN/prerm"

blue "==> 打包"
mkdir -p "$DIST"
OUT="$DIST/${PKG}_${VERSION}_${ARCH}.deb"
dpkg-deb --build --root-owner-group "$BUILD" "$OUT" >/dev/null
green "已生成 $OUT（$(du -h "$OUT" | cut -f1)）"
dpkg-deb --info "$OUT" | head -14
echo
echo "安装：sudo dpkg -i $OUT   （或 sudo apt install ./\$(basename "$OUT") 自动补依赖）"
