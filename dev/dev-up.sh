#!/usr/bin/env bash
# 启动本地开发环境：NapCat 容器 → bot → 面板
# 用法: bash dev/dev-up.sh
set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SELF_DIR/.." && pwd)"
ENVF="$ROOT/dev/instance.env"

die()  { echo -e "\033[31m✗ $*\033[0m" >&2; exit 1; }
ok()   { echo -e "\033[32m✓ $*\033[0m"; }
info() { echo -e "\033[36mℹ $*\033[0m"; }

[ -f "$ENVF" ] || die "还没初始化：先运行 bash dev/setup.sh <测试QQ>"
# shellcheck disable=SC1090
. "$ENVF"
[ -x "$ROOT/.venv/bin/python" ] || die "缺少 .venv：先运行 bash dev/setup.sh（或手动 pip install）"

mkdir -p "$ROOT/logs"

# ---------------- 1) NapCat ----------------
info "[1/3] NapCat 容器"
if docker ps --format '{{.Names}}' | grep -qx "$DEV_CONTAINER"; then
    ok "$DEV_CONTAINER 已在运行"
else
    docker start "$DEV_CONTAINER" >/dev/null 2>&1 \
        || die "启动失败：docker start $DEV_CONTAINER（容器不存在就重跑 setup.sh）"
    ok "$DEV_CONTAINER 已启动"
fi

# 等 NapCat 的 HTTP(3000) 端口就绪
for _ in $(seq 1 30); do
    (echo >/dev/tcp/127.0.0.1/3000) 2>/dev/null && break
    sleep 1
done
(echo >/dev/tcp/127.0.0.1/3000) 2>/dev/null \
    || echo -e "\033[33m⚠ 127.0.0.1:3000 还没通——如果你用的是 Docker Desktop，见迁移手册「Docker」一节\033[0m"

# ---------------- 2) bot ----------------
info "[2/3] bot"
if pgrep -f -- "--bot-qq $DEV_QQ" >/dev/null 2>&1; then
    ok "bot（QQ $DEV_QQ）已在运行"
else
    (
        cd "$DEV_INST"
        ASTERCORE_HOME="$ROOT" \
        screen -dmS bot "$ROOT/.venv/bin/python" main.py \
            --bot-name "$DEV_NAME" --bot-qq "$DEV_QQ"
    )
    sleep 2
    if pgrep -f -- "--bot-qq $DEV_QQ" >/dev/null 2>&1; then
        ok "bot 已启动（screen: bot）"
    else
        die "bot 启动失败，看日志：tail -f $DEV_INST/runtime.log"
    fi
fi

# ---------------- 3) 面板 ----------------
info "[3/3] 面板"
if [ -f "$ROOT/logs/panel.pid" ] && kill -0 "$(cat "$ROOT/logs/panel.pid")" 2>/dev/null; then
    ok "面板已在运行（pid $(cat "$ROOT/logs/panel.pid")）"
else
    (
        cd "$ROOT"
        PATH="$ROOT/.venv/bin:$PATH" ASTERCORE_HOME="$ROOT" \
        nohup "$ROOT/.venv/bin/python" -m web.api --host 127.0.0.1 --port 8080 \
            >>"$ROOT/logs/panel.log" 2>&1 &
        echo $! > "$ROOT/logs/panel.pid"
    )
    for _ in $(seq 1 30); do
        code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/ 2>/dev/null || true)
        [ "$code" = "200" ] && break
        sleep 0.5
    done
    code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/ 2>/dev/null || true)
    [ "$code" = "200" ] || die "面板没起来（HTTP $code），看日志：tail -20 $ROOT/logs/panel.log"
    ok "面板已启动"
fi

echo
ok "开发环境已就绪"
echo "  面板      : http://localhost:8080"
echo "  NapCat    : http://localhost:6099"
echo "  实例      : $DEV_INST（QQ $DEV_QQ / $DEV_NAME）"
echo
echo "首次使用：面板登录 → 实例 → 查看二维码 → 测试 QQ 扫码。"
echo "停止：bash dev/dev-down.sh        查看状态：bash dev/status.sh"
