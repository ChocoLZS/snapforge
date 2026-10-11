#!/usr/bin/env bash
# 构建 Python 包（wheel + sdist），用于 `pip install` 分发
#
#   bash packaging/build_wheel.sh
#   pip install dist/snapforge-1.0.0-py3-none-any.whl
#
# 这是第三种分发方式：适合已经用 pip/conda 管理环境、或想装进虚拟环境的用户。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
DIST="$ROOT/dist"
mkdir -p "$DIST"
PYTHON_BIN="${SNAPFORGE_PYTHON:-$(command -v python3.13 || command -v python3)}"

blue() { printf '\033[1;34m%s\033[0m\n' "$*"; }
green() { printf '\033[1;32m%s\033[0m\n' "$*"; }

blue "==> 清理旧产物"
rm -rf "$ROOT/build/lib" "$ROOT/build/bdist" "$ROOT"/*.egg-info 2>/dev/null || true

blue "==> 确保 build 工具可用"
"$PYTHON_BIN" -m pip install --quiet --upgrade build 2>/dev/null || true

blue "==> 构建 wheel 与 sdist"
if "$PYTHON_BIN" -m build --outdir "$DIST" 2>/dev/null; then
    green "已生成："
    ls -la "$DIST"/*.whl "$DIST"/*.tar.gz 2>/dev/null | awk '{printf "  %-46s %6.0f KB\n", $9, $5/1024}'
else
    # 没有 build 模块时退回 setuptools 直接打包
    "$PYTHON_BIN" -m pip wheel --no-deps --wheel-dir "$DIST" . 2>&1 | tail -2
    green "已生成（setuptools 回退路径）："
    ls -la "$DIST"/*.whl 2>/dev/null | awk '{printf "  %-46s %6.0f KB\n", $9, $5/1024}'
fi
echo
echo "安装：$PYTHON_BIN -m pip install $DIST/snapforge-*.whl"
