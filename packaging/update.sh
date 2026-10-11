#!/usr/bin/env bash
# SnapForge 本地安装更新脚本
#
#   bash packaging/update.sh               把当前源码同步进本地安装（~/.local）
#   bash packaging/update.sh --restart     更新前先停掉正在运行的实例，完成后重启
#   bash packaging/update.sh --deps        顺便把依赖装进 venv（默认只检查不安装）
#   bash packaging/update.sh --check       只检查，不做任何改动
#
# 与 packaging/install.sh 的分工：install.sh 负责**首次安装**（建 venv、装依赖、
# 生成启动器与桌面项）；update.sh 负责**已有安装的增量更新**——它假设安装
# 已存在，只做三件事：
#   1. 把源码同步进 $APP_DIR（rsync --delete，源码里删掉的文件安装副本也删掉
#      —— cp -r 会留陈旧模块，PYTHONPATH 下旧模块会遮住新代码）；
#   2. 复用现有 venv（不重新下载依赖），缺依赖时按需补装；
#   3. 刷新启动器 / 桌面项 / 图标，并做冒烟验证（版本号 + 关键模块可导入）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"
APP_DIR="$PREFIX/share/snapforge"
BIN_DIR="$PREFIX/bin"
VENV_PY="$ROOT/.venv/bin/python"
#: 与运行中实例匹配的固定模式（pkill/pgrep 只用字面量，不做变量拼接）。
#: 锚定 venv 解释器路径：既避开「调用方 shell 的命令行恰好提到这个字符串」
#: 的自伤，也避开无关进程。
INSTANCE_PATTERN="[.]venv/bin/python -m snapforge"

DO_RESTART=0
DO_DEPS=0
CHECK_ONLY=0
for arg in "$@"; do
    case "$arg" in
        --restart) DO_RESTART=1 ;;
        --deps)    DO_DEPS=1 ;;
        --check)   CHECK_ONLY=1 ;;
        -h|--help)
            echo "用法：bash packaging/update.sh [--restart] [--deps] [--check]"
            echo "  --restart  更新前停止运行中的实例，完成后以托盘模式重启"
            echo "  --deps     venv 缺依赖时用 uv 补装（默认只检查）"
            echo "  --check    只报告差异，不做任何改动"
            exit 0 ;;
        *) printf '\033[1;31m未知参数：%s\033[0m\n' "$arg" >&2; exit 1 ;;
    esac
done

blue() { printf '\033[1;34m%s\033[0m\n' "$*"; }
green() { printf '\033[1;32m%s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m%s\033[0m\n' "$*"; }
die() { printf '\033[1;31m%s\033[0m\n' "$*" >&2; exit 1; }

is_running() {
    pgrep -f "$INSTANCE_PATTERN" >/dev/null 2>&1
}

# ---------------------------------------------------------------- #
# 前置检查
# ---------------------------------------------------------------- #
[[ -f "$ROOT/snapforge/__init__.py" ]] || die "源码不对：$ROOT 里没有 snapforge 包"
[[ -x "$VENV_PY" ]] || die "找不到项目 venv：$VENV_PY（先在源码目录跑 packaging/install.sh）"
if [[ ! -d "$APP_DIR" ]]; then
    die "本地还没有安装（$APP_DIR 不存在）。请先运行：bash $ROOT/packaging/install.sh"
fi
command -v rsync >/dev/null 2>&1 \
    || die "需要 rsync 做增量同步（发行版包管理器安装：apt install rsync）"

if is_running && [[ $CHECK_ONLY -eq 0 && $DO_RESTART -eq 0 ]]; then
    die "SnapForge 正在运行。更新会替换它正在读的文件。请先退出托盘程序，或改用：
    bash packaging/update.sh --restart"
fi

blue "==> 检查源码与安装副本的差异"
# 用 rsync **干跑**统计差异（-n = 不落盘；尊重排除规则，__pycache__ 不算差异）。
# 只统计内容/大小变化与删除：纯时间戳差异（cp 未加 -p 造成的）不算更新内容。
CHANGED=$(rsync -an --delete --itemize-changes \
    --exclude '__pycache__' --exclude '*.pyc' --exclude '.venv' \
    "$ROOT/snapforge/" "$APP_DIR/snapforge/" 2>/dev/null \
    | grep -cE '^(\*deleting|[<>cfh][a-z.]*[sc])' || true)
if [[ "$CHANGED" -eq 0 ]]; then
    green "  安装副本已是最新（无差异）"
    if [[ $CHECK_ONLY -eq 1 ]]; then exit 0; fi
else
    warn "  发现 $CHANGED 处差异"
    if [[ $CHECK_ONLY -eq 1 ]]; then
        rsync -an --delete --itemize-changes \
            --exclude '__pycache__' --exclude '*.pyc' --exclude '.venv' \
            "$ROOT/snapforge/" "$APP_DIR/snapforge/" 2>/dev/null \
            | grep -E '^(\*deleting|[<>cfh][a-z.]*[sc])' | head -20 || true
        exit 0
    fi
fi

# ---------------------------------------------------------------- #
# 1. 停止运行中的实例（--restart）
# ---------------------------------------------------------------- #
if is_running && [[ $DO_RESTART -eq 1 ]]; then
    blue "==> 停止运行中的实例"
    pkill -f "$INSTANCE_PATTERN" 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
        is_running || break
        sleep 0.25
    done
    if is_running; then
        warn "  优雅退出超时，强制结束"
        pkill -9 -f "$INSTANCE_PATTERN" 2>/dev/null || true
        sleep 0.5
    fi
fi

# ---------------------------------------------------------------- #
# 2. 同步源码（rsync --delete 保证删掉的文件在安装副本里也消失）
# ---------------------------------------------------------------- #
blue "==> 同步源码到 $APP_DIR"
rsync -a --delete \
    --exclude '__pycache__' --exclude '*.pyc' --exclude '.venv' \
    "$ROOT/snapforge/" "$APP_DIR/snapforge/"
rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' \
    "$ROOT/packaging/" "$APP_DIR/packaging/"
for item in README.md LICENSE pyproject.toml docs; do
    if [[ -e "$ROOT/$item" ]]; then cp -r "$ROOT/$item" "$APP_DIR/"; fi
done
find "$APP_DIR" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
green "  已同步 $(find "$APP_DIR/snapforge" -name '*.py' | wc -l) 个 Python 文件"

# ---------------------------------------------------------------- #
# 3. 依赖：默认只检查；--deps 时用 uv 补装
# ---------------------------------------------------------------- #
blue "==> 检查依赖"
if ! "$VENV_PY" -c "import PySide6, numpy, PIL" >/dev/null 2>&1; then
    if [[ $DO_DEPS -eq 0 ]]; then
        die "venv 缺少核心依赖（PySide6/numpy/Pillow）。补装：bash $ROOT/packaging/update.sh --deps"
    fi
    if command -v uv >/dev/null 2>&1; then
        blue "  用 uv 补装核心依赖…"
        UV_INDEX="${UV_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"
        uv pip install --python "$VENV_PY" --index-url "$UV_INDEX" \
            "PySide6==6.9.2" "Pillow>=9.0" "numpy>=1.24" "opencv-python-headless>=4.8" \
        || uv pip install --python "$VENV_PY" \
            "PySide6==6.9.2" "Pillow>=9.0" "numpy>=1.24" "opencv-python-headless>=4.8"
    else
        die "需要 uv 来补装依赖（安装方法见 astral.sh/uv 官网），或改用系统 Python 重跑 install.sh"
    fi
else
    green "  核心依赖完整"
fi

# ---------------------------------------------------------------- #
# 4. 刷新启动器 / 桌面项 / 图标（复用 install.sh，它检测到已有 venv 会直接用）
# ---------------------------------------------------------------- #
blue "==> 刷新启动器与桌面项"
export SNAPFORGE_PYTHON="$VENV_PY"
bash "$ROOT/packaging/install.sh" >/dev/null
green "  启动器：$BIN_DIR/snapforge → $APP_DIR"

# ---------------------------------------------------------------- #
# 5. 冒烟验证
# ---------------------------------------------------------------- #
blue "==> 冒烟验证"
VERSION="$("$BIN_DIR/snapforge" --version 2>/dev/null | head -1)"
if [[ -z "$VERSION" ]]; then
    die "启动器无法运行（snapforge --version 无输出）"
fi
green "  $VERSION"
if PYTHONPATH="$APP_DIR" "$VENV_PY" -c "import snapforge.core.scroll.watcher, snapforge.core.scroll.loop, snapforge.core.scroll.session" 2>/dev/null; then
    green "  关键模块可导入（scroll 采集 / 主循环 / 会话）"
else
    die "关键模块导入失败"
fi

# ---------------------------------------------------------------- #
# 6. 重启（--restart）
# ---------------------------------------------------------------- #
if [[ $DO_RESTART -eq 1 ]]; then
    blue "==> 重启 SnapForge（托盘常驻）"
    nohup "$BIN_DIR/snapforge" --tray >/dev/null 2>&1 &
    disown
    sleep 1
    if is_running; then
        green "  已在后台启动"
    else
        warn "  启动似乎没成功，请手动运行：$BIN_DIR/snapforge --tray"
    fi
fi

green ""
green "更新完成 ✅"
echo "  安装目录：$APP_DIR"
echo "  如有正在运行的实例，请重启它以加载新代码（或下次直接用 --restart）"
