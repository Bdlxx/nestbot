#!/usr/bin/env bash
# 停止本地开发环境：面板 → bot（可选 NapCat）
# 用法: bash dev/dev-down.sh              # 停面板 + bot，保留 NapCat（账号登录态不丢）
#       bash dev/dev-down.sh --all        # 连 NapCat 一起停
set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SELF_DIR/.." && pwd)"
ENVF="$ROOT/dev/instance.env"

ok()  { echo -e "\033[32m✓ $*\033[0m"; }
info() { echo -e "\033[36mℹ $*\033[0m"; }

[ -f "$ENVF" ] || { echo "还没初始化：先运行 bash dev/setup.sh"; exit 1; }
# shellcheck disable=SC1090
. "$ENVF"

STOP_NAPCAT=0
[ "${1:-}" = "--all" ] && STOP_NAPCAT=1

# ---------------- 面板 ----------------
if [ -f "$ROOT/logs/panel.pid" ]; then
    pid="$(cat "$ROOT/logs/panel.pid" 2>/dev/null || true)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        kill "$pid" 2>/dev/null || true
        sleep 1
        ok "面板已停止（pid $pid）"
    fi
    rm -f "$ROOT/logs/panel.pid"
fi
pkill -f "web\.api --host 127\.0\.0\.1 --port 8080" 2>/dev/null || true

# ---------------- bot（精确匹配 screen 会话名） ----------------
stopped=0
while read -r sid; do
    [ -n "$sid" ] || continue
    screen -S "$sid" -X quit 2>/dev/null || true
    stopped=1
done < <(screen -ls 2>/dev/null | grep -oE '[0-9]+\.bot\b' || true)
if [ "$stopped" = 1 ]; then
    ok "bot 已停止（screen）"
else
    info "没有正在运行的 bot screen 会话"
fi

# ---------------- NapCat ----------------
if [ "$STOP_NAPCAT" = 1 ]; then
    docker stop "$DEV_CONTAINER" >/dev/null 2>&1 && ok "NapCat 容器已停止" \
        || info "NapCat 容器本来就没运行"
else
    info "NapCat 保持运行（下次启动不用重新扫码）；要一起停用：bash dev/dev-down.sh --all"
fi
