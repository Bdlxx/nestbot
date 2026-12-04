#!/bin/bash
# 生成"可审计安装"的发布产物（2026-12-04，对应审查 S2-13）
#
# 背景：README 原来只给一条 `bash <(curl -s …/master/install.sh)`：
#   - 拉的是 master 分支，内容随时变，不可复现；
#   - 没有任何校验和，中间人/仓库被改都发现不了；
#   - 用户没有"先看一眼"的机会。
#
# 这个脚本把 install.sh 固化进 dist/release-<version>/，并生成 `sha256sum -c` 认得的
# 校验文件。发布时把这两个文件一起挂到 GitHub Release：
#
#   gh release create v1.1.0 dist/release-1.1.0/install.sh \
#                          dist/release-1.1.0/install.sh.sha256 \
#                          --title v1.1.0 --notes-file private/docs/CHANGELOG.md
#
# 用法：
#   bash 脚本/release_install.sh            # 版本号取 install.sh 里的 SCRIPT_VERSION
#   bash 脚本/release_install.sh 1.2.0      # 指定版本
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$SCRIPT_DIR")"
SRC="$SCRIPT_DIR/install.sh"

if [ ! -f "$SRC" ]; then
    echo "✗ 找不到 $SRC" >&2
    exit 1
fi

VER="${1:-}"
if [ -z "$VER" ]; then
    VER="$(sed -n 's/^SCRIPT_VERSION="\{0,1\}\([^"]*\)"\{0,1\}.*/\1/p' "$SRC" | head -1)"
fi
if [ -z "$VER" ]; then
    echo "✗ 取不到版本号：请显式传参，或确认 install.sh 里有 SCRIPT_VERSION=\"x.y.z\"" >&2
    exit 1
fi

OUT="$ROOT/dist/release-$VER"
mkdir -p "$OUT"
cp "$SRC" "$OUT/install.sh"
chmod +x "$OUT/install.sh"

# 生成 sha256sum 兼容格式：<hex>  install.sh
( cd "$OUT" && sha256sum install.sh > install.sh.sha256 )

# 立刻自检一次：格式或路径错了现在就要发现
( cd "$OUT" && sha256sum -c install.sh.sha256 )

echo
echo "✅ 发布产物已生成：$OUT"
echo "   版本：$VER"
echo "   文件：install.sh  install.sh.sha256"
echo
echo "下一步（把两个文件一起挂到 Release，README 的审计安装路径依赖它们）："
echo "   gh release create v$VER \"$OUT/install.sh\" \"$OUT/install.sh.sha256\" --title v$VER"
echo
echo "验证用户侧命令（README 已写成这个形状）："
echo "   curl -fsSLO https://github.com/<owner>/<repo>/releases/latest/download/install.sh"
echo "   curl -fsSLO https://github.com/<owner>/<repo>/releases/latest/download/install.sh.sha256"
echo "   sha256sum -c install.sh.sha256"
