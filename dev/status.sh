#!/usr/bin/env bash
# 查看本地开发环境状态
# 用法: bash dev/status.sh
set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SELF_DIR/.." && pwd)"
ENVF="$ROOT/dev/instance.env"

[ -f "$ENVF" ] || { echo "还没初始化：先运行 bash dev/setup.sh"; exit 1; }
# shellcheck disable=SC1090
. "$ENVF"

echo "实例: $DEV_NAME（QQ $DEV_QQ）"
echo "目录: $DEV_INST"
echo

printf 'NapCat 容器 : '
if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$DEV_CONTAINER"; then
    echo "运行中"
else
    echo "未运行"
fi

printf 'bot 进程    : '
if pgrep -f -- "--bot-qq $DEV_QQ" >/dev/null 2>&1; then
    echo "运行中（pid $(pgrep -f -- "--bot-qq $DEV_QQ" | head -1)）"
else
    echo "未运行"
fi

printf '面板        : '
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/ 2>/dev/null || true)
if [ "$code" = "200" ]; then
    echo "http://localhost:8080（HTTP 200）"
else
    echo "不可用（HTTP ${code:-000}）"
fi

printf 'NapCat HTTP : '
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/ 2>/dev/null || true)
echo "http://127.0.0.1:3000（HTTP ${code:-000}；403 也算正常，说明端口通）"

echo
echo "最近 bot 日志（$DEV_INST/runtime.log）:"
tail -n 5 "$DEV_INST/runtime.log" 2>/dev/null || echo "  （没有日志）"
